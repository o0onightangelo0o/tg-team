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

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .agent_worker import AgentWorker
from .config import DASHBOARD_DIR, settings
from .llm import LLMClient
from .manager import Manager
from .poller import LongPoller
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


class DebateRequest(BaseModel):
    topic: str = Field(..., min_length=5, max_length=1000)
    chat_id: str | None = None
    requester: str = "API"
    background: bool = True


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
        for p in pollers.values():
            await p.stop()
        for w in workers.values():
            await w.stop()
        await llm.close()
        await store.close()


app = FastAPI(
    title="Telegram Bot Orchestrator — فريق الربح من الإنترنت",
    version="1.0.0",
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
        "agents": mgr.roster(),
    }


@app.get("/ready")
async def ready(request: Request) -> JSONResponse:
    """فحص جاهزية للإنتاج (Liveness/Readiness) — يصلح لـ Docker healthcheck."""
    st = request.app.state
    problems: list[str] = []
    if st.cfg.missing_tokens:
        problems.append("توكنات ناقصة: " + ",".join(st.cfg.missing_tokens))
    if type(st.store).__name__ != "RedisStore":
        problems.append("ليس Redis (حالة مؤقتة)")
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


@app.post("/api/debate")
async def create_debate(payload: DebateRequest, request: Request) -> dict[str, Any]:
    mgr: Manager = request.app.state.manager
    debate = await mgr.start_debate(
        payload.topic, chat_id=payload.chat_id or settings.debate_chat_id,
        requester=payload.requester, background=payload.background,
    )
    if payload.background:
        return {"debate_id": debate.id, "status": "started"}
    return {"debate_id": debate.id, "debate": debate.to_public()}


@app.get("/api/debate/{debate_id}")
async def get_debate(debate_id: str, request: Request) -> dict[str, Any]:
    debate = await request.app.state.store.get_debate(debate_id)
    if not debate:
        raise HTTPException(404, "نقاش غير موجود")
    return debate.to_public()


@app.post("/api/debate/{debate_id}/wait")
async def wait_debate(debate_id: str, request: Request,
                      timeout: int = Query(default=180, le=900)) -> dict[str, Any]:
    debate = await request.app.state.manager.wait(debate_id, timeout=timeout)
    if not debate:
        raise HTTPException(404, "نقاش غير موجود")
    return debate.to_public()


@app.get("/api/debates")
async def list_debates(request: Request, limit: int = Query(default=20, le=100)) -> list[dict]:
    debates = await request.app.state.store.list_debates(limit=limit)
    return [
        {
            "id": d.id, "topic": d.topic, "status": d.status, "round": d.round,
            "created_at": d.created_at,
            "contributions": len(d.contributions),
            "verdict": d.verdict,
        }
        for d in debates
    ]


@app.post("/api/debate/{debate_id}/cancel")
async def cancel_debate(debate_id: str, request: Request) -> dict[str, bool]:
    return {"cancelled": await request.app.state.manager.cancel(debate_id)}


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
