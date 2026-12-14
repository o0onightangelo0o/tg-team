"""
تطبيق FastAPI: يشغّل المدير + الوكلاء الخمسة كعمليات خلفية،
ويستقبل Webhooks من تيليجرام، ويوفر واجهة REST للتجربة والعرض.
"""
from __future__ import annotations

import asyncio
import logging
import logging.handlers
import os
import sys
from contextlib import asynccontextmanager
from typing import Any

from .env_loader import load_env

load_env(override=False)   # تحميل .env بلا مكتبات خارجية

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from .agent_worker import AgentWorker
from .config import DASHBOARD_DIR, settings
from .llm import LLMClient
from .manager import Manager
from .poller import LongPoller
from .live_chart import LiveChart
from .outcomes import OutcomeWatcher
from .watchdog import Watchdog
from .scheduler import HourlyScheduler
from .roles import AGENTS_BY_KEY, DEBATE_ORDER
from .store import build_store
from .telegram_client import TelegramBot, TelegramError
from .webhook import router as webhook_router

LOG_FORMAT = "%(asctime)s │ %(levelname)-7s │ %(name)-9s │ %(message)s"
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT, datefmt="%H:%M:%S",
                    stream=sys.stdout)


def _setup_file_log(cfg) -> None:
    """سجل دوّار — أساسي للتشغيل 24/7 (تشخيص بلا حدود حجم)."""
    if not cfg.log_file:
        return
    os.makedirs(os.path.dirname(cfg.log_file) or ".", exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        cfg.log_file, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    handler.setFormatter(logging.Formatter(LOG_FORMAT, datefmt="%Y-%m-%d %H:%M:%S"))
    logging.getLogger().addHandler(handler)


log = logging.getLogger("app")


class CycleRequest(BaseModel):
    chat_id: str | None = None
    timeframe: str = Field(default="", pattern="^(|1m|5m|15m)$")


@asynccontextmanager
async def lifespan(app: FastAPI):
    cfg = settings
    _setup_file_log(cfg)
    store = await build_store(cfg)
    llm = LLMClient(cfg)

    workers: dict[str, AgentWorker] = {}
    for agent in DEBATE_ORDER:
        token = cfg.token_for(agent.key)
        tg = TelegramBot(agent.key, token) if token else None
        worker = AgentWorker(agent, store, telegram=tg, llm=llm, cfg=cfg)
        workers[agent.key] = worker
        await worker.start()

    manager_tg = TelegramBot("manager", cfg.manager_token) if cfg.manager_token else None
    manager = Manager(store, workers, telegram=manager_tg, llm=llm, cfg=cfg)

    # ── استرجاع الذاكرة الدائمة: تعلّم الفريق وسجل الصفقات ──────────
    #    (القرص يُمحى مع كل إعادة تشغيل — هذه الخطوة تمنع «فقدان الذاكرة»)
    try:
        await manager.evolver.restore()
        await manager.tracker.restore()
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("app").warning("تعذّر استرجاع الحالة الدائمة: %s", str(exc)[:90])

    # ── المجدول الساعي: دورة تحليل سكالب كل ساعة (قلب التشغيل 24/7) ──
    scheduler = HourlyScheduler(manager, cfg)
    manager._scheduler = scheduler       # للعرض في /verify
    await scheduler.start()

    # ── الشارت الحي: رسالة واحدة تتحدّث في مكانها كل دقيقة ──────────
    live = LiveChart(manager, cfg)
    manager.live = live          # يصل عبر /webhook للأزرار
    await live.start()

    # ── مراقب النتائج: يفحص الصفقات المفتوحة ويعلن النتيجة ويتعلّم ──
    watcher = OutcomeWatcher(manager, cfg)
    manager.outcomes = watcher
    await watcher.start()

    # ── المراقب الذاتي: يُنعش أي مكوّن مات بصمت + يفتح دورة إن طال الصمت ──
    dog = Watchdog(manager, cfg)
    manager.watchdog = dog
    await dog.start()

    # ── استقبال التحديثات ────────────────────────────────────────────
    pollers: dict[str, LongPoller] = {}
    if cfg.update_mode == "polling":
        # المدير فقط يستقبل الأوامر؛ بوتات الأعضاء تتلقى مهامها من Redis Queue
        # (وفّرنا استقصاءها: صفر تكلفة، صفر تعارض، وأوامر أقل على تيليجرام)
        for key in (["manager"] if cfg.poll_manager_only else
                    ["manager", *AGENTS_BY_KEY.keys()]):
            token = cfg.token_for(key)
            if not token:
                continue
            poller = LongPoller(key, TelegramBot(key, token), manager, cfg, store)
            pollers[key] = poller
            await poller.start()
    else:
        if cfg.auto_register_webhooks and cfg.webhook_base_url:
            for key in ("manager", *AGENTS_BY_KEY.keys()):
                token = cfg.token_for(key)
                if not token:
                    continue
                try:
                    await TelegramBot(key, token).set_webhook(
                        f"{cfg.webhook_base_url.rstrip('/')}/webhook/{key}",
                        cfg.webhook_secret)
                    log.info("🔗 سُجّل webhook للبوت %s", key)
                except TelegramError as exc:
                    log.error("❌ فشل webhook للبوت %s: %s", key, exc)
        elif cfg.update_mode == "webhook":
            log.warning("⚠️ UPDATE_MODE=webhook لكن WEBHOOK_BASE_URL فارغ "
                        "— لن تصل التحديثات. استخدم /admin/register-webhooks أو polling")

    app.state.cfg = cfg
    app.state.store = store
    app.state.workers = workers
    app.state.manager = manager
    app.state.llm = llm
    app.state.pollers = pollers
    app.state.scheduler = scheduler
    app.state.live = live
    app.state.outcomes = watcher
    app.state.watchdog = dog

    # ملخص جاهزية عند الإقلاع
    if cfg.missing_tokens:
        log.warning("⚠️ بوتات ناقصة التوكن: %s — ستعمل بالوضع التجريبي فقط",
                    ", ".join(cfg.missing_tokens))
    log.info("🚀 النظام جاهز — LLM: %s · Redis: %s · التحديثات: %s · المجموعة: %s",
             "مفعّل" if cfg.llm_enabled else "وضع تجريبي",
             type(store).__name__, cfg.update_mode,
             cfg.debate_chat_id or "غير مضبوطة")

    try:
        yield
    finally:
        log.info("⏹️ إيقاف نظيف…")
        await dog.stop()
        await watcher.stop()
        await live.stop()
        await scheduler.stop()
        for p in pollers.values():
            await p.stop()
        for w in workers.values():
            await w.stop()
        await llm.close()
        await store.close()


app = FastAPI(
    title="مكتب الذهب — Gold Scalping Desk (XAUUSD)",
    version="2.0.0",
    lifespan=lifespan,
)
app.include_router(webhook_router)


# ══════════════════════════════════════════════════════════════════
#  واجهة REST للتجربة والعرض
# ══════════════════════════════════════════════════════════════════
@app.get("/health")
async def health(request: Request) -> dict[str, Any]:
    mgr: Manager = request.app.state.manager
    pollers = request.app.state.pollers
    return {
        "status": "ok",
        "llm": request.app.state.llm.enabled,
        "llm_detail": request.app.state.llm.status(),
        "store": type(request.app.state.store).__name__,
        "update_mode": settings.update_mode,
        "debate_chat_id": settings.debate_chat_id,
        "missing_tokens": settings.missing_tokens,
        "pollers": {k: p.status() for k, p in pollers.items()},
        "stats": mgr.stats,
        "gold": {"symbol": settings.gold_symbol,
                 "scheduler": request.app.state.scheduler.status(),
                 "live_chart": getattr(request.app.state, "live", None).status()
                 if getattr(request.app.state, "live", None) else None,
                 "outcomes": getattr(request.app.state, "outcomes", None).status()
                 if getattr(request.app.state, "outcomes", None) else None,
                 "watchdog": getattr(request.app.state, "watchdog", None).status()
                 if getattr(request.app.state, "watchdog", None) else None,
                 "trades": request.app.state.manager.tracker.stats(),
                 "learning": {"weights": mgr.evolver.weights(),
                              "members": {r: {"trades": m.trades,
                                              "version": m.version}
                                          for r, m in mgr.evolver.members.items()}}},
        "agents": mgr.roster(),
    }


@app.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """فحص جاهزية للإنتاج (Liveness/Readiness) — يصلح لـ Docker healthcheck."""
    st = request.app.state
    problems: list[str] = []
    if st.cfg.missing_tokens:
        problems.append("توكنات ناقصة: " + ",".join(st.cfg.missing_tokens))
    # غياب Redis ليس عطلاً: الملفات + actions/cache تحفظ التعلّم والصفقات.
    # نُنبّه فقط إن كان Redis مفروضاً صراحةً (REDIS_REQUIRED=true).
    if st.cfg.redis_required and type(st.store).__name__ != "RedisStore":
        problems.append("Redis مفروض لكنه غير متاح")
    if st.cfg.update_mode == "polling" and not any(
            p.status()["running"] for p in st.pollers.values()):
        problems.append("لا مستقصٍ يعمل")
    ok = not problems
    return JSONResponse(
        {"ready": ok, "problems": problems, "mode": st.cfg.update_mode},
        status_code=200 if ok else 503,
    )


@app.get("/api/self-check")
async def self_check(request: Request, chat_id: str | None = Query(default=None)) -> dict:
    return {"report": await request.app.state.manager.self_check(chat_id=chat_id)}


@app.get("/api/agents")
async def agents(request: Request) -> list[dict]:
    return request.app.state.manager.roster()


@app.post("/api/cycle")
async def run_cycle(payload: CycleRequest, request: Request,
                    wait: bool = Query(default=False)) -> dict[str, Any]:
    """
    يشغّل دورة سكالب كاملة الآن.
      wait=false (افتراضي): يبدأها في الخلفية ويعيد فوراً — للوحة والمكالمات السريعة.
      wait=true: ينتظر القرار ويعيده كاملاً (قد يستغرق 4–6 دقائق).
    """
    mgr: Manager = request.app.state.manager
    chat = payload.chat_id or settings.debate_chat_id
    if wait:
        d = await mgr.run_cycle(chat, trigger="api", timeframe=payload.timeframe or "")
        return {**d.as_dict(), "completed": True}

    async def _bg() -> None:
        try:
            await mgr.run_cycle(chat, trigger="api", timeframe=payload.timeframe or "")
        except Exception:  # noqa: BLE001
            pass

    asyncio.create_task(_bg(), name="api-cycle")
    return {"started": True, "chat_id": chat,
            "note": "الدورة تعمل الآن — تابعها عبر /api/decisions"}


@app.get("/api/chart.png")
async def chart_png(request: Request, tf: str = Query(default="5m"),
                    limit: int = Query(default=110, le=200)) -> Response:
    """صورة الشارت الحي — تُولَّد عند كل طلب، فاللوحة تُظهر آخر سعر دائماً."""
    st = request.app.state
    snap = await st.manager.feed.snapshot()
    tf = tf if tf in ("1m", "5m", "15m") else "5m"
    from .chart import render_chart
    png = await asyncio.to_thread(
        render_chart, snap.series_for(tf), timeframe=tf, source=snap.source,
        zones={"supply": snap.swing_highs, "demand": snap.swing_lows,
               "vwap": snap.vwap},
        title_ar="شارت حي", price=snap.price, last_n=limit)
    return Response(content=png, media_type="image/png",
              headers={"Cache-Control": "no-store"})


@app.post("/api/chart/refresh")
async def chart_refresh(request: Request) -> dict[str, Any]:
    """يحدّث الشارت الحي فوراً (في نفس الرسالة)."""
    live = getattr(request.app.state, "live", None)
    if not live:
        raise HTTPException(404, "الشارت الحي غير مفعّل")
    ok = await live.tick(force=True)
    return {"updated": ok, **live.status()}


@app.get("/api/cycle/status")
async def cycle_status(request: Request) -> dict[str, Any]:
    mgr: Manager = request.app.state.manager
    locked = mgr._cycle_lock.locked()  # noqa: SLF001
    return {"running": locked, "stats": mgr.stats,
            "last": mgr.history[-1].as_dict() if mgr.history else None}


@app.get("/api/decisions")
async def decisions(request: Request, limit: int = Query(default=24, le=200)) -> list[dict]:
    mgr: Manager = request.app.state.manager
    return [d.as_dict() for d in mgr.history[-limit:]]


@app.get("/api/decision/last")
async def last_decision(request: Request) -> dict[str, Any]:
    mgr: Manager = request.app.state.manager
    if not mgr.history:
        raise HTTPException(404, "لا توجد دورة بعد")
    return mgr.history[-1].as_dict()


@app.get("/api/results")
async def results(request: Request, limit: int = Query(default=20, le=200)) -> dict:
    """سجل نتائج الصفقات + إحصاءات الأداء (مصدرها المتتبّع الحقيقي)."""
    mgr: Manager = request.app.state.manager
    closed = [t.as_dict() for t in mgr.tracker.trades if t.status != "OPEN"][-limit:]
    return {"stats": mgr.tracker.stats(), "trades": closed,
            "open": [t.as_dict() for t in mgr.tracker.open_trades()]}


@app.get("/api/learning")
async def learning(request: Request) -> dict:
    """ذاكرة التعلّم: معاملات كل عضو وأوزان المدير ودروسه."""
    ev = request.app.state.manager.evolver
    return {
        "weights": ev.weights(),
        "members": {
            r: {"trades": m.trades, "wins": m.wins, "losses": m.losses,
                "win_rate": round(m.win_rate, 1),
                "expectancy": round(m.expectancy, 3),
                "version": m.version, "params": m.params.dict(),
                "blocked": m.blocked,
                "lessons": [x.text for x in m.lessons[-5:]],
                "pending": [x.text for x in m.pending]}
            for r, m in ev.members.items()
        },
    }


@app.get("/api/market")
async def market(request: Request) -> dict[str, Any]:
    """لقطة السوق الحالية + إشارات الاستراتيجيات الخمس (بلا نقاش)."""
    st = request.app.state
    snap = await st.manager.feed.snapshot(force=True)
    from .strategies import evaluate_all, reach_consensus
    mgr: Manager = st.manager
    # نفس ما يستخدمه المدير فعلاً: معاملات كل عضو + أوزانه المتعلَّمة
    params_map = {r: mgr.evolver.params_for(r) for r in
                  ("structure", "liquidity", "trend", "momentum", "volatility")}
    sigs = evaluate_all(snap, params_map)
    cons = reach_consensus(sigs, weights=mgr.evolver.weights())
    return {
        "symbol": snap.symbol, "price": snap.price, "source": snap.source,
        "bid": snap.bid, "ask": snap.ask, "spread": snap.spread,
        "atr_5m": snap.atr_5m, "rsi_5m": snap.rsi_5m,
        "ema9": snap.ema9, "ema21": snap.ema21, "ema50": snap.ema50,
        "vwap": snap.vwap, "structure": snap.structure(),
        "session": snap.session, "trend_1h": snap.trend_1h,
        "signals": {k: {"direction": v.direction, "confidence": v.confidence,
                        "rr": v.rr, "reasons": v.reasons} for k, v in sigs.items()},
        "consensus": {"direction": cons.direction, "trade": cons.trade,
                      "confidence": cons.confidence, "reason": cons.reason},
    }


# ══════════════════════════════════════════════════════════════════
#  لوحة المراقبة (HTML مستقل بدون اعتماديات خارجية)
# ══════════════════════════════════════════════════════════════════
@app.get("/")
async def dashboard() -> FileResponse:
    return FileResponse(DASHBOARD_DIR / "index.html")


# تسجيل Webhooks لكل بوت (يُستدعى مرة واحدة عند النشر)
@app.post("/admin/register-webhooks")
async def register_webhooks() -> dict[str, Any]:
    if not settings.webhook_base_url:
        raise HTTPException(400, "WEBHOOK_BASE_URL غير مضبوط")
    results: dict[str, Any] = {}
    for key in ("manager", *AGENTS_BY_KEY.keys()):
        token = settings.token_for(key)
        if not token:
            results[key] = "لا يوجد توكن — تم التخطي"
            continue
        try:
            await TelegramBot(key, token).set_webhook(
                f"{settings.webhook_base_url.rstrip('/')}/webhook/{key}",
                settings.webhook_secret,
            )
            results[key] = "✅ مسجّل"
        except TelegramError as exc:
            results[key] = f"❌ {exc}"
    return results


@app.get("/admin/webhook-info")
async def webhook_info() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key in ("manager", *AGENTS_BY_KEY.keys()):
        token = settings.token_for(key)
        if not token:
            out[key] = "لا يوجد توكن"
            continue
        try:
            tg = TelegramBot(key, token)
            out[key] = await tg._call("getWebhookInfo")  # noqa: SLF001
        except Exception as exc:  # noqa: BLE001
            out[key] = str(exc)
    return out
