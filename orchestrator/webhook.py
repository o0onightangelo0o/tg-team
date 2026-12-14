"""
معالجة تحديثات تيليجرام — أوامر مكتب الذهب.

الأوامر:
  /run            يشغّل دورة سكالب كاملة الآن (شارت + نقاش + قرار)
  /chart          يرسل شارت اللحظة فقط بلا نقاش
  /price          سعر الذهب اللحظي + المؤشرات الأساسية
  /last           آخر قرار صادر
  /perf           أداء المكتب (كم دورة، كم صفقة، كم امتناع)
  /agents         المحللون واستراتيجيات كل واحد
  /verify         فحص جاهزية النظام وبيانات السوق
  /bind /unbind   ربط المجموعة
  /id             معرّف المحادثة
رسالة حرة في المجموعة لا تشغّل شيئاً (لمنع الدورات غير المقصودة).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request

from .manager import Manager
from .roles import AGENTS_BY_KEY, DEBATE_ORDER, MANAGER_NAME

log = logging.getLogger("webhook")
router = APIRouter()

HELP_TEXT = (
    f"🏛️ <b>{MANAGER_NAME}</b>\n"
    "فريق تحليل سكالبينج الذهب XAUUSD — دورة تحليل كل ساعة.\n"
    "➖➖➖➖➖➖➖➖\n"
    "<b>الأوامر:</b>\n"
    "• <code>/run</code> — دورة تحليل كاملة الآن\n"
    "• <code>/chart</code> — شارت اللحظة فقط\n"
    "• <code>/price</code> — السعر والمؤشرات الأساسية\n"
    "• <code>/status</code> — حالة المكتب كاملة (تشغيل · أداء · تعلّم)\n"
    "• <code>/results</code> — سجل نتائج الصفقات (R · نجاح · توقّع)\n"
    "• <code>/learn</code> — ما تعلّمه كل عضو بنفسه\n"
    "• <code>/params</code> — معاملات الأعضاء المطوّرة ذاتياً\n"
    "• <code>/fix</code> — فحص وإصلاح فوري + دورة استئناف\n"
    "• <code>/last</code> — آخر قرار\n"
    "• <code>/perf</code> — أداء المكتب\n"
    "• <code>/agents</code> — المحللون واستراتيجياتهم\n"
    "• <code>/verify</code> — فحص جاهزية النظام\n"
    "• <code>/bind</code> · <code>/unbind</code> · <code>/id</code>\n"
    "➖➖➖➖➖➖➖➖\n"
    "<i>لا يبدأ أي تحليل من رسالة عادية — استخدم /run حتى لا تُستهلك "
    "الحصة بلا داعٍ.</i>"
)


def _chat_type(update: dict) -> str:
    msg = update.get("message") or {}
    return (msg.get("chat") or {}).get("type", "")


def _chat_id(update: dict) -> str:
    msg = (update.get("message")
           or update.get("callback_query", {}).get("message") or {})
    return str((msg.get("chat") or {}).get("id", ""))


def _text(update: dict) -> str:
    return ((update.get("message") or {}).get("text") or "").strip()


def _sender(update: dict) -> tuple[int, str]:
    frm = (update.get("message") or {}).get("from") or {}
    name = frm.get("first_name") or frm.get("username") or "مستخدم"
    return int(frm.get("id", 0)), name


def parse_command(text: str) -> tuple[str, str]:
    if not text.startswith("/"):
        return "", text
    parts = text[1:].split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    return cmd, (parts[1].strip() if len(parts) > 1 else "")


async def _is_group_admin(manager: Manager, chat_id: str, user_id: int) -> bool:
    if not manager.tg:
        return False
    try:
        m = await manager.tg.get_chat_member(chat_id, user_id)
        return m.get("status") in ("administrator", "creator")
    except Exception:  # noqa: BLE001
        return False


async def _welcome(manager: Manager, chat_id: str, title: str) -> None:
    await manager._safe_send(chat_id, (  # noqa: SLF001
        f"🏛️ <b>مرحباً بك في {MANAGER_NAME}</b>"
        + (f" — «{title}»" if title else "") + "\n"
        "➖➖➖➖➖➖➖➖\n"
        "فريق من خمسة محللي سكالبينج على الذهب (XAUUSD):\n"
        "🏗️ محلل البنية · 🌊 محلل السيولة · 📈 محلل الاتجاه · "
        "⚡ محلل الزخم · 🛡️ محلل التقلب\n\n"
        "كل ساعة سأرسل الشارت، أفتح النقاش، ثم أصدر <b>قراراً واحداً</b>: "
        "صفقة سكالب أو «لا تداول» بسبب واضح.\n\n"
        "اكتب <code>/run</code> لتشغيل دورة الآن، أو <code>/verify</code> للفحص."
    ))


async def handle_update(manager: Manager, bot_key: str, update: dict) -> None:
    """تحليل التحديث وتنفيذ الأمر المناسب."""
    if manager.help_bot is None:
        log.error("لا يوجد توكن بوت للرد — تجاهل التحديث (%s)", bot_key)
        return

    # ══ أزرار الشارت الحي ══
    cq = update.get("callback_query")
    if cq and bot_key == "manager":
        data = (cq.get("data") or "").strip()
        live = getattr(manager, "live", None)
        cq_id = cq.get("id")
        try:
            if data == "btn:price" and live:
                txt = await live.now_price(reply=False)
                try:
                    await manager.help_bot._call(  # noqa: SLF001
                        "answerCallbackQuery",
                        {"callback_query_id": cq_id, "text": txt.split("\n")[0]
                         .replace("<b>", "").replace("</b>", ""),
                         "show_alert": True})
                except Exception:  # noqa: BLE001
                    pass
                return
            if data.startswith("chart:") and live:
                arg = data.split(":", 1)[1]
                if arg == "refresh":
                    await live.tick(force=True)
                else:
                    await live.set_timeframe(arg)
                try:
                    await manager.help_bot._call(  # noqa: SLF001
                        "answerCallbackQuery",
                        {"callback_query_id": cq_id, "text": "تم التحديث ✅"})
                except Exception:  # noqa: BLE001
                    pass
        except Exception as exc:  # noqa: BLE001
            log.warning("فشل زر الشارت: %s", str(exc)[:100])
        return

    # ══ حدث عضوية: أُضيف المدير إلى مجموعة → ربط تلقائي ══
    mcm = update.get("my_chat_member")
    if mcm and bot_key == "manager":
        chat = mcm.get("chat") or {}
        if chat.get("type") in ("group", "supergroup"):
            status = ((mcm.get("new_chat_member") or {}).get("status"))
            if status in ("member", "administrator", "creator"):
                chat_id = str(chat.get("id"))
                is_new = await manager.bind_chat(chat_id, chat.get("title", ""))
                if is_new:
                    await _welcome(manager, chat_id, chat.get("title", ""))
        return

    text = _text(update)
    chat_id = _chat_id(update)
    chat_type = _chat_type(update)
    sender_id, sender_name = _sender(update)
    if not text:
        return

    is_group = chat_type in ("group", "supergroup")

    # في الخاص: المحللون يعرّفون عن أنفسهم فقط، والمدير ينفّذ كل الأوامر
    if not is_group and bot_key != "manager":
        cmd, _ = parse_command(text)
        if cmd in ("start", "help"):
            a = AGENTS_BY_KEY.get(bot_key)
            if a:
                await manager.help_bot.send_message(
                    chat_id,
                    f"{a.emoji} <b>{a.name_ar}</b>\n{a.title_ar}\n\n"
                    f"استراتيجيتي الوحيدة:\n«{a.strategy_ar}»\n\n"
                    "أعمل داخل مجموعة الفريق؛ أضفني مع بقية المحللين "
                    "وسيوجّه لي المدير مهامه الساعية.",
                )
        return

    # في المجموعة: المدير وحده يردّ (لا تكرار)
    if is_group and bot_key != "manager":
        return

    cmd, arg = parse_command(text)

    # ── ربط هادئ عند أول رسالة في مجموعة جديدة ─────────────────────
    if is_group and manager.cfg.auto_bind_chat:
        if await manager.resolve_chat_id() != str(chat_id):
            if await manager.bind_chat(chat_id, f"chat {chat_id}"):
                await _welcome(manager, chat_id, "")

    # ── أدوات ────────────────────────────────────────────────────────
    if cmd in ("id", "chatid"):
        await manager.help_bot.send_message(
            chat_id, f"🆔 معرّف المحادثة: <code>{chat_id}</code>\nالنوع: {chat_type}")
        return

    if cmd == "bind":
        if is_group and not await _is_group_admin(manager, chat_id, sender_id):
            await manager.help_bot.send_message(chat_id, "🔒 للمشرفين فقط.")
            return
        new = await manager.bind_chat(chat_id, f"chat {chat_id}")
        await manager.help_bot.send_message(
            chat_id, "🔗 رُبطت المجموعة كوجهة التحليل." if new else "🔗 مربوطة بالفعل.")
        return

    if cmd == "unbind":
        if is_group and not await _is_group_admin(manager, chat_id, sender_id):
            await manager.help_bot.send_message(chat_id, "🔒 للمشرفين فقط.")
            return
        await manager.unbind_chat()
        await manager.help_bot.send_message(chat_id, "🔓 أُلغي الربط.")
        return

    if cmd in ("start", "help"):
        await manager.help_bot.send_message(chat_id, HELP_TEXT)
        return

    if cmd == "agents":
        rows = "\n".join(f"{a.emoji} <b>{a.name_ar}</b>\n   «{a.strategy_ar}»"
                         for a in DEBATE_ORDER)
        await manager.help_bot.send_message(
            chat_id, f"👥 <b>فريق محللي الذهب</b>\n➖➖➖➖➖➖➖➖\n{rows}")
        return

    if cmd in ("status", "حالة"):
        await manager.help_bot.send_message(chat_id, await manager.status_card())
        return

    if cmd == "verify":
        await manager.help_bot.send_message(chat_id, await manager.self_check(chat_id))
        return

    if cmd == "price":
        try:
            snap = await manager.feed.snapshot(force=True)
        except Exception as exc:  # noqa: BLE001
            await manager.help_bot.send_message(
                chat_id, f"⚠️ تعذّر جلب السعر: <code>{str(exc)[:150]}</code>")
            return
        await manager.help_bot.send_message(
            chat_id,
            f"🥇 <b>XAUUSD</b> — {snap.price:,.2f}\n"
            f"Bid {snap.bid:,.2f} · Ask {snap.ask:,.2f} · سبريد {snap.spread:.2f}$\n"
            f"ATR(5m) {snap.atr_5m:.2f}$ · RSI(5m) {snap.rsi_5m:.1f}\n"
            f"EMA9 {snap.ema9:,.2f} · EMA21 {snap.ema21:,.2f} · EMA50 {snap.ema50:,.2f}\n"
            f"VWAP {snap.vwap:,.2f} · بنية 5m: {snap.structure()}\n"
            f"💹 السعر: {snap.quote_source or snap.source}"
            + (f" · شموع {snap.source}" if snap.source != snap.quote_source else "")
            + f"\n{snap.session}",
        )
        return

    if cmd == "chart":
        try:
            snap = await manager.feed.snapshot(force=True)
            from .chart import render_chart
            tf = arg if arg in ("1m", "5m", "15m") else manager.feed.chart_timeframe(snap)
            series = {"1m": snap.candles_1m, "5m": snap.candles_5m,
                      "15m": snap.candles_15m}[tf]
            png = await asyncio.to_thread(
                render_chart, series, timeframe=tf, source=snap.source,
                zones={"supply": snap.swing_highs, "demand": snap.swing_lows},
                title_ar="شارت الذهب عند الطلب", price=snap.price)
            await manager.tg.send_photo(  # type: ignore[union-attr]
                chat_id, png,
                f"📊 <b>XAUUSD · {tf}</b> — {snap.price:,.2f}\n"
                f"ATR {snap.atr_5m:.2f}$ · RSI {snap.rsi_5m:.0f} · {snap.session}")
        except Exception as exc:  # noqa: BLE001
            await manager.help_bot.send_message(
                chat_id, f"⚠️ تعذّر إرسال الشارت: <code>{str(exc)[:200]}</code>")
        return

    if cmd in ("run", "analyze"):
        await manager.help_bot.send_message(
            chat_id,
            "⚙️ <b>بدأت دورة التحليل</b>\n"
            "سأجلب بيانات الذهب، أختار الفريم، أرسم الشارت، ثم يفتح المحللون "
            "الخمسة نقاشهم.\n<i>تستغرق 4–6 دقائق في الوضع المجاني.</i>")
        try:
            decision = await manager.run_cycle(chat_id, trigger="command")
            log.info("دورة يدوية من %s: %s", sender_name, decision.direction)
        except Exception as exc:  # noqa: BLE001
            log.exception("فشل الدورة اليدوية: %s", exc)
        return

    if cmd in ("fix", "resume", "استئناف"):
        await manager.help_bot.send_message(
            chat_id,
            "🛠️ <b>فحص وإصلاح تلقائي</b>\n"
            "سأفحص: بيانات السوق · المجموعة · صلاحية التثبيت · المجدول\n"
            "ثم أُشغّل دورة تحليل كاملة الآن إن كان الفريق متوقفاً.")
        report = await manager.self_check(chat_id)
        await manager.help_bot.send_message(chat_id, report)
        try:
            d = await manager.run_cycle(chat_id, trigger="resume")
            await manager.help_bot.send_message(
                chat_id,
                "✅ اكتملت الدورة الاستئنافية.\n"
                + (f"📌 ثُبّتت صفقة: {'شراء' if d.direction == 'BUY' else 'بيع'} "
                   f"دخول {d.entry:,.2f}" if d.trade
                   else "🚫 لا اتفاق هذه الدورة — لا تثبيت (كما يجب)."))
        except Exception as exc:  # noqa: BLE001
            log.exception("فشل الاستئناف: %s", exc)
            await manager.help_bot.send_message(
                chat_id, f"⚠️ تعذّر إكمال الدورة: <code>{str(exc)[:200]}</code>")
        return

    if cmd in ("results", "trades", "نتائج"):
        await manager.help_bot.send_message(
            chat_id, manager.tracker.performance_card()
            + "\n➖➖➖➖➖➖➖➖\n<b>آخر الصفقات:</b>\n"
            + manager.tracker.last_report(6))
        return

    if cmd in ("learn", "lessons", "تعلم"):
        ev = manager.evolver
        rows = [ev.summary(role) for role in
                ("structure", "liquidity", "trend", "momentum", "volatility", "manager")
                if ev.member(role).trades]
        body = "\n\n".join(rows) if rows else (
            "لا توجد دروس بعد — التعلّم يبدأ بعد أول ٣ صفقات مغلقة لكل عضو.")
        await manager.help_bot.send_message(
            chat_id, "🧠 <b>ذاكرة التعلّم الذاتي</b>\n➖➖➖➖➖➖➖➖\n" + body)
        return

    if cmd in ("params", "معاملات"):
        ev = manager.evolver
        rows = []
        for role in ("structure", "liquidity", "trend", "momentum", "volatility"):
            m = ev.member(role)
            p_ = m.params
            rows.append(f"<b>{role}</b> (v{m.version}): وقف {p_.SL_ATR:.2f}×ATR · "
                        f"هدف1 {p_.TP1_R:.2f}R · هدف2 {p_.TP2_R:.2f}R · "
                        f"R:R≥{p_.MIN_RR:.2f} · مدة {p_.MAX_HOLD_MIN:.0f}د")
        await manager.help_bot.send_message(
            chat_id, "⚙️ <b>معاملات الأعضاء الحالية</b>\n➖➖➖➖➖➖➖➖\n"
            + "\n".join(rows))
        return

    if cmd == "last":
        await manager.help_bot.send_message(chat_id, await manager.last_report())
        return

    if cmd == "perf":
        await manager.help_bot.send_message(chat_id, manager.performance())
        return

    # رسالة حرّة: لا تشغّل تحليلاً تلقائياً — فقط تذكير لطيف
    if is_group and not text.startswith("/"):
        await manager.help_bot.send_message(
            chat_id,
            "🏛️ أنا مدير مكتب الذهب. لبدء تحليل سكالب استخدم <code>/run</code>\n"
            "أو <code>/chart</code> لشارت اللحظة · <code>/help</code> لكل الأوامر.",
        )


# ══════════════════════════════════════════════════════════════════
#  نقطة نهاية Webhook
# ══════════════════════════════════════════════════════════════════
@router.post("/webhook/{bot_key}")
async def telegram_webhook(
    bot_key: str,
    request: Request,
    background: BackgroundTasks,
    x_telegram_bot_api_secret_token: str | None = Header(default=None),
) -> dict[str, Any]:
    app = request.app
    if bot_key not in ("manager", *AGENTS_BY_KEY.keys()):
        raise HTTPException(status_code=404, detail="بوت غير معروف")

    cfg = app.state.cfg
    if cfg.webhook_secret and cfg.webhook_secret != "change-me-secret":
        if x_telegram_bot_api_secret_token != cfg.webhook_secret:
            raise HTTPException(status_code=401, detail="توقيع غير صالح")

    update = await request.json()
    background.add_task(handle_update, app.state.manager, bot_key, update)
    return {"ok": True}
