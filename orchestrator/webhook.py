"""
استقبال Webhooks من Telegram + توجيه الأوامر.

نقطة النهاية لكل بوت:  POST /webhook/<bot_key>
  - نتحقق من رأس X-Telegram-Bot-Api-Secret-Token
  - نعيد 200 فوراً (تيليجرام يعيد المحاولة إن تأخرنا)
  - ننفّذ المعالجة في الخلفية عبر Queue

الأوامر المدعومة (يكتبها المستخدم في المجموعة أو الخاص):
  /start           تعريف بالنظام
  /idea <موضوع>    إطلاق نقاش جديد  ← الأمر الأساسي
  /status           حالة النقاشات الجارية
  /last             آخر نقاش كامل
  /debates          قائمة النقاشات
  /agents           فريق البوتات
  /stop <id>        إلغاء نقاش
  /help             المساعدة
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request

from .manager import Manager
from .models import MessageType, DebateMessage
from .roles import AGENTS_BY_KEY, DEBATE_ORDER

log = logging.getLogger("webhook")
router = APIRouter()

def _chat_type(update: dict) -> str:
    msg = update.get("message") or {}
    return (msg.get("chat") or {}).get("type", "private")


async def _is_group_admin(manager: "Manager", chat_id: str, user_id: int) -> bool:
    """هل المستخدم مشرف في المجموعة؟ (لتقييد الأوامر الحساسة)"""
    if not manager.help_bot:
        return False
    try:
        m = await manager.help_bot.get_chat_member(chat_id, user_id)
        return m.get("status") in ("administrator", "creator")
    except Exception:  # noqa: BLE001
        return False


async def _welcome(manager: "Manager", chat_id: str, title: str) -> None:
    await manager.help_bot.send_message(
        chat_id,
        f"✅ <b>تم ربط هذه المجموعة بنجاح</b>\n"
        f"➖➖➖➖➖➖➖➖\n"
        f"📌 المجموعة: «{title or '—'}» (<code>{chat_id}</code>)\n\n"
        "أنا <b>المدير</b>، وهؤلاء فريقي:\n"
        "📊 المحلل الاستراتيجي · ✍️ صانع المحتوى · 🛠️ الخبير التقني · "
        "📣 المسوق الرقمي · 💰 المحاسب المالي\n\n"
        "<b>ابدأ الآن:</b>\n"
        "<code>/idea ما رأيكم في الربح من التسويق بالعمولة في 2026؟</code>\n\n"
        "أو اكتب موضوعك مباشرة كرسالة عادية.\n"
        "<i>للفحص: /verify · للمساعدة: /help</i>",
    )


def parse_command(text: str) -> tuple[str, str]:
    """
    يفصل الأمر عن وسيطه بدقة: ``/idea موضوع`` → ("idea", "موضوع").
    يدعم صيغة ``/idea@MyBot`` الشائعة في المجموعات.
    `/id` لا يطابق `/idea` بعد الآن (كان خطأً حقيقياً كشفه الاختبار).
    """
    text = text.strip()
    if not text.startswith("/"):
        return "", text
    head, _, rest = text.partition(" ")
    cmd = head[1:].split("@", 1)[0].lower()
    return cmd, rest.strip()


def _sender(update: dict) -> tuple[int, str]:
    frm = (update.get("message") or {}).get("from") or {}
    return int(frm.get("id", 0)), str(frm.get("first_name", ""))


HELP_TEXT = (
    "🤖 <b>نظام بوتات الربح من الإنترنت</b>\n\n"
    "<b>الأوامر:</b>\n"
    "• <code>/idea موضوع النقاش</code> — يشغّل نقاشاً كاملاً بين الفريق\n"
    "• <code>/status</code> — حالة النقاشات الجارية\n"
    "• <code>/last</code> — آخر نقاش ونتيجته\n"
    "• <code>/agents</code> — أعضاء الفريق\n"
    "• <code>/stop DEBATE-ID</code> — إلغاء نقاش\n\n"
    "<b>مثال:</b>\n<code>/idea ما رأيكم في الربح من التسويق بالعمولة في 2026؟</code>\n\n"
    "أو اكتب سؤالك مباشرة في المجموعة وسيتولى المدير توجيهه للنقاش.\n\n"
    "• <code>/bind</code> — ربط المجموعة يدوياً (يحدث تلقائياً عند إضافة المدير)\n"
    "• <code>/id</code> — يعرض معرّف المحادثة\n"
    "• <code>/verify</code> — فحص جاهزية كل البوتات وصلاحياتها"
)


def _chat_id(update: dict) -> str:
    msg = update.get("message") or update.get("callback_query", {}).get("message") or {}
    chat = msg.get("chat") or {}
    return str(chat.get("id", ""))


def _text(update: dict) -> str:
    msg = update.get("message") or {}
    return (msg.get("text") or "").strip()


async def handle_update(manager: Manager, bot_key: str, update: dict) -> None:
    """تحليل التحديث وتنفيذ الأمر المناسب."""
    if manager.help_bot is None:
        log.error("لا يوجد توكن بوت للرد — تجاهل التحديث (%s)", bot_key)
        return

    # ══ حدث عضوية: أُضيف البوت إلى محادثة → ربط تلقائي ══
    mcm = update.get("my_chat_member")
    if mcm and bot_key == "manager":
        chat = mcm.get("chat") or {}
        if chat.get("type") in ("group", "supergroup"):
            new_status = ((mcm.get("new_chat_member") or {}).get("status"))
            if new_status in ("member", "administrator", "creator"):
                chat_id = str(chat.get("id"))
                is_new = await manager.bind_chat(chat_id, chat.get("title", ""))
                log.info("🎉 أُضيف المدير إلى «%s» — ربط تلقائي (%s)",
                         chat.get("title"), "جديد" if is_new else "محدّث")
                await _welcome(manager, chat_id, chat.get("title", ""))
        return

    text = _text(update)
    chat_id = _chat_id(update)
    chat_type = _chat_type(update)
    sender_id, sender_name = _sender(update)
    if not text:
        return

    is_group = chat_type in ("group", "supergroup")

    # في المجموعة: المدير فقط يستجيب لتجنب تكرار الردود
    if is_group and bot_key != "manager":
        return

    # في الخاص: بوت العضو يردّ فقط برسائل ترحيب/معرّف — لا نقاشات
    if not is_group and bot_key != "manager":
        if parse_command(text)[0] in ("start", "help"):
            from .roles import AGENTS_BY_KEY as _A
            agent = _A.get(bot_key)
            await manager.help_bot.send_message(
                chat_id,
                f"{agent.emoji if agent else '🤖'} <b>{agent.name_ar if agent else bot_key}</b>\n"
                f"{agent.title_ar if agent else ''}\n\n"
                "أنا عضو في فريق نقاش. أضفني إلى مجموعة النقاش مع بقية الفريق، "
                "وسيوجّه لي المدير مهامي تلقائياً.\n\n"
                "للتحكم المباشر، تحدّث مع بوت المدير.",
            )
        elif parse_command(text)[0] in ("id", "chatid"):
            await manager.help_bot.send_message(chat_id, f"🆔 <code>{chat_id}</code>")
        return

    cmd, arg = parse_command(text)

    # ── ربط تلقائي هادئ عند أول رسالة في مجموعة جديدة ─────────────
    if is_group and manager.cfg.auto_bind_chat:
        current = await manager.resolve_chat_id()
        if current != str(chat_id):
            is_new = await manager.bind_chat(chat_id, f"chat {chat_id}")
            if is_new:
                log.info("🔗 ربط تلقائي عبر رسالة في %s", chat_id)
                await _welcome(manager, chat_id, "")

    # ── أدوات الإعداد (تعمل في المجموعة والخاص) ────────────────────
    if cmd in ("id", "chatid"):
        await manager.help_bot.send_message(
            chat_id,
            f"🆔 معرّف هذه المحادثة: <code>{chat_id}</code>\n"
            f"النوع: {chat_type}\n"
            "ضع هذا المعرّف في <code>DEBATE_CHAT_ID</code> ثم أعد تشغيل الخدمة.",
        )
        return

    if cmd == "bind":
        if is_group and not await _is_group_admin(manager, chat_id, sender_id):
            await manager.help_bot.send_message(chat_id, "🔒 للمشرفين فقط.")
            return
        is_new = await manager.bind_chat(chat_id, f"chat {chat_id}")
        await manager.help_bot.send_message(
            chat_id, "🔗 رُبطت هذه المجموعة كوجهة النقاش." if is_new
            else "🔗 هذه المجموعة مربوطة بالفعل.")
        return

    if cmd == "unbind":
        if is_group and not await _is_group_admin(manager, chat_id, sender_id):
            await manager.help_bot.send_message(chat_id, "🔒 للمشرفين فقط.")
            return
        await manager.unbind_chat()
        await manager.help_bot.send_message(chat_id, "🔓 أُلغي الربط.")
        return

    if cmd == "verify":
        report = await manager.self_check(chat_id=chat_id if is_group else None)
        await manager.help_bot.send_message(chat_id, report)
        return

    # ── أوامر النقاش ──────────────────────────────────────────────
    if cmd == "idea":
        if not arg:
            await manager.help_bot.send_message(
                chat_id, "❗ اكتب الموضوع بعد الأمر. مثال:\n"
                         "<code>/idea الربح من التسويق بالعمولة في 2026</code>")
            return
        debate = await manager.start_debate(arg, chat_id=chat_id, requester=sender_name)
        await manager.help_bot.send_message(
            chat_id,
            f"🚀 بدأ النقاش <code>{debate.id}</code>\n"
            f"الفريق يعمل الآن… استخدم <code>/status</code> للمتابعة.",
        )
        return

    if cmd in ("start", "help"):
        await manager.help_bot.send_message(chat_id, HELP_TEXT)
        return

    if cmd == "agents":
        rows = "\n".join(
            f"{a.emoji} <b>{a.name_ar}</b>\n   {a.title_ar}" for a in DEBATE_ORDER
        )
        await manager.help_bot.send_message(chat_id, f"👥 <b>فريق البوتات</b>\n\n{rows}")
        return

    if cmd == "status":
        debates = await manager.store.list_debates(limit=10)
        active = [d for d in debates if d.status in ("queued", "running", "voting")]
        if not active:
            await manager.help_bot.send_message(
                chat_id, "💤 لا توجد نقاشات جارية. ابدأ بـ <code>/idea ...</code>")
            return
        rows = "\n".join(
            f"• <code>{d.id}</code> — {d.status} (جولة {d.round}) — {d.topic[:50]}"
            for d in active
        )
        await manager.help_bot.send_message(chat_id, f"⏳ <b>النقاشات الجارية:</b>\n{rows}")
        return

    if cmd == "debates":
        debates = await manager.store.list_debates(limit=10)
        rows = "\n".join(
            f"• <code>{d.id}</code> — {d.status} — {d.topic[:45]}" for d in debates
        ) or "لا يوجد"
        await manager.help_bot.send_message(chat_id, f"🗂️ <b>آخر النقاشات:</b>\n{rows}")
        return

    if cmd == "last":
        debates = [d for d in await manager.store.list_debates(limit=5)
                   if d.status == "completed"]
        if not debates:
            await manager.help_bot.send_message(chat_id, "لا يوجد نقاش مكتمل بعد.")
            return
        d = debates[0]
        await manager.help_bot.send_message(
            chat_id,
            f"📌 <b>{d.topic}</b>\n\n{d.summary or '—'}\n\n<b>الحكم:</b> {d.verdict or '—'}",
        )
        return

    if cmd == "stop":
        ok = await manager.cancel(arg)
        await manager.help_bot.send_message(
            chat_id, "🛑 أُلغي النقاش." if ok else "لم أجد نقاشاً جارياً بهذا المعرّف.")
        return

    # رسالة حرة في المجموعة → تُعامل كموضوع نقاش (إن كانت جدية بما يكفي)
    if is_group and not text.startswith("/"):
        words = len(text.split())
        if words < 3 and len(text) < 25:
            await manager.help_bot.send_message(
                chat_id,
                "👋 مرحباً! أنا مدير فريق من 5 بوتات متخصصة.\n"
                "اكتب موضوعاً كاملاً للنقاش، أو ابدأ بـ:\n"
                "<code>/idea ما رأيكم في الربح من التسويق بالعمولة في 2026؟</code>",
            )
            return
        debate = await manager.start_debate(text, chat_id=chat_id, requester=sender_name)
        await manager.help_bot.send_message(
            chat_id, f"🚀 اعتبرتها موضوع نقاش <code>{debate.id}</code> — الفريق يعمل الآن.")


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
    if cfg.webhook_secret and x_telegram_bot_api_secret_token != cfg.webhook_secret:
        raise HTTPException(status_code=403, detail="secret token غير صالح")

    update = await request.json()
    manager: Manager = app.state.manager
    background.add_task(handle_update, manager, bot_key, update)
    return {"ok": True}
