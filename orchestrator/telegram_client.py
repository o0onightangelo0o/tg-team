"""
عميل Telegram Bot API (HTTP خام — بلا اعتماديات ثقيلة).

كل بوت = كائن TelegramBot بتوكنه الخاص. الإرسال يتم بتوكن البوت المرسل
حتى تظهر الرسالة في المجموعة باسمه وشخصيته.
"""
from __future__ import annotations

import asyncio
import logging
import re
import os
import uuid
from typing import Any

import httpx

log = logging.getLogger("telegram")

API_BASE = "https://api.telegram.org"
MAX_LEN = 4000  # هامش أمان تحت حد 4096


class TelegramError(RuntimeError):
    pass


ALLOWED_TAGS = ("b", "strong", "i", "em", "u", "ins", "s", "strike", "del",
                "code", "pre", "a", "blockquote", "tg-spoiler", "span")

_TAG_RE = re.compile(
    r"<(/?)(?:" + "|".join(ALLOWED_TAGS) + r")(?:\s[^<>]*)?>", re.IGNORECASE)


def sanitize_html(text: str) -> str:
    """
    حماية صارمة من رفض تيليجرام للوسوم (العطل الحقيقي: رسائل محللين لم تُرسل).

    كان المنقّي يزيل «<>» و«</>» فقط، لكن تيليجرام يرفض **أي** وسم غير معروف
    مثل «< س >» أو وسم بلا إغلاق. القاعدة الآن (قائمة بيضاء):
      ① كل «<» لا يبدأ وسمًا مسموحًا ⇒ يُهرَّب إلى &lt;
      ② الوسوم المسموحة غير المتوازنة ⇒ تُغلق تلقائياً أو تُزال
      ③ «&» المفردة ⇒ &amp; (بلا إفساد الكيانات الصحيحة)
    """
    if not text:
        return ""

    # ① هرّب كل «<» لا يبدأ وسمًا من القائمة البيضاء
    out: list[str] = []
    i = 0
    tags: list[tuple[str, bool]] = []          # (name, is_close)
    while True:
        j = text.find("<", i)
        if j < 0:
            out.append(text[i:])
            break
        m = _TAG_RE.match(text, j)
        if m:
            raw = m.group(0)
            is_close = bool(m.group(1))
            name = raw.strip("<>/ ").split()[0].lower() if raw.strip("<>/ ") else ""
            if is_close:
                # وسم إغلاق لا يقابل فتحًا ⇒ احذفه
                if any(n == name for n, _ in tags):
                    out.append(text[i:j])
                    out.append(raw)
                    # انزع آخر فتح مطابق
                    for k in range(len(tags) - 1, -1, -1):
                        if tags[k][0] == name:
                            tags.pop(k)
                            break
                else:
                    out.append(text[i:j])       # احذف الإغلاق الشارد
            else:
                out.append(text[i:j])
                out.append(raw)
                if name != "br":
                    tags.append((name, False))
            i = m.end()
        else:
            out.append(text[i:j])
            out.append("&lt;")                   # ليس وسمًا مسموحًا
            i = j + 1
    text = "".join(out)

    # ② أغلق ما بقي مفتوحًا (تيليجرام يرفض الوسم غير المغلق)
    for name, _ in reversed(tags):
        text += f"</{name}>"

    # ③ «&» المفردة ⇒ &amp;
    text = re.sub(r"&(?!(?:amp|lt|gt|quot|apos|#\d+|#x[0-9A-Fa-f]+);)", "&amp;", text)
    return text


def chunk_text(text: str, size: int = MAX_LEN) -> list[str]:
    """تقسيم الرسائل الطويلة عند حدود الأسطر (بدون كسر وسوم HTML)."""
    if len(text) <= size:
        return [text]
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        if len(current) + len(line) + 1 > size:
            if current:
                chunks.append(current.rstrip())
            current = line + "\n"
        else:
            current += line + "\n"
    if current.strip():
        chunks.append(current.rstrip())
    return chunks


# ── مفتاح توجيه عشوائي ثابت لكل تشغيل ──────────────────────────────
# يُمرَّر مع كل طلب حيث يسمح تيليجرام (param عام) فيمنع "terminated by other
# getUpdates" عند تشغيل أكثر من نسخة بنفس التوكن — ضروري عند النشر المجاني
# بلا قرص دائم (كل إعادة تشغيل تبدأ نسخة جديدة).
_ROUTE_KEY = os.getenv("TG_ROUTE_KEY") or uuid.uuid4().hex[:16]


class TelegramBot:
    def __init__(self, bot_key: str, token: str, *, timeout: int = 30):
        self.bot_key = bot_key
        self.token = token
        self.timeout = timeout

    def _route(self, payload: dict[str, Any], method: str) -> dict[str, Any]:
        """يضيف مفتاح توجيه فقط للطرق التي تقبل معاملات إضافية (getUpdates/deleteWebhook)."""
        if method in ("getUpdates", "deleteWebhook"):
            payload = {**payload, "x_route": _ROUTE_KEY}
        return payload

    # ── أدوات HTTP ────────────────────────────────────────────────
    async def _call(
        self, method: str, payload: dict[str, Any] | None = None, *,
        timeout: int | None = None, retries: int = 2,
        files: dict[str, Any] | None = None,
    ) -> dict:
        if not self.token:
            raise TelegramError(f"لا يوجد توكن للبوت {self.bot_key}")
        url = f"{API_BASE}/bot{self.token}/{method}"
        payload = self._route(payload or {}, method)
        last: Exception | None = None
        for attempt in range(retries + 1):
            try:
                async with httpx.AsyncClient(timeout=timeout or self.timeout) as client:
                    if files:
                        # multipart: الحقول النصية + الملف (الشكل الذي يطلبه تيليجرام)
                        import json as _j
                        data = {}
                        for k, v in payload.items():
                            if isinstance(v, str):
                                data[k] = v
                            elif isinstance(v, (dict, list)):
                                data[k] = _j.dumps(v, ensure_ascii=False)
                            else:
                                data[k] = str(v)
                        resp = await client.post(url, data=data, files=files)
                    else:
                        resp = await client.post(url, json=payload)
                try:
                    data = resp.json()
                except ValueError as exc:  # noqa: BLE001
                    raise TelegramError(
                        f"استجابة غير صالحة من تيليجرام: {resp.text[:200]}") from exc
                if data.get("ok"):
                    return data["result"]
                desc = str(data.get("description", ""))
                # 429: تيليجرام يطلب الانتظار — نحترمه بدل حرق الحصة
                if resp.status_code == 429:
                    wait = int(data.get("parameters", {}).get("retry_after", 3))
                    log.warning("[%s] 429 — انتظار %dث", self.bot_key, wait)
                    await asyncio.sleep(wait)
                    last = TelegramError(f"{method}: {desc}")
                    continue
                raise TelegramError(f"{method} فشل: {desc}")
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last = exc
                if attempt < retries:
                    await asyncio.sleep(1.5 * (attempt + 1))
                    continue
                raise TelegramError(f"{method}: خطأ شبكة ({exc})") from exc
        raise TelegramError(f"{method} فشل بعد {retries + 1} محاولات: {last}")

    # ── إرسال رسالة ───────────────────────────────────────────────
    last_chunks: list = []

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to: int | None = None,
        thread_id: int | None = None,
        disable_preview: bool = True,
        buttons: list[list[dict]] | None = None,
    ) -> dict:
        """يعيد رسالة **الأولى** كقاموس {message_id, ...}.
        كان يعيد قائمة، فانفجر كل من ينادي .get على النتيجة (رسائل المحللين
        لم تُرسل ثمناً لذلك). القائمة تبقى متاحة في self.last_chunks."""
        results: list[dict] = []
        for chunk in chunk_text(sanitize_html(text)):
            payload: dict[str, Any] = {
                "chat_id": chat_id,
                "text": chunk,
                "parse_mode": "HTML",
                "link_preview_options": {"is_disabled": disable_preview},
                "disable_notification": False,
            }
            if reply_to:
                payload["reply_to_message_id"] = reply_to
                payload["allow_sending_without_reply"] = True
                reply_to = None  # الرد على الجزء الأول فقط
            if thread_id:
                payload["message_thread_id"] = thread_id
            if buttons:
                payload["reply_markup"] = {"inline_keyboard": buttons}
            try:
                results.append(await self._call("sendMessage", payload))
            except TelegramError as exc:
                # احتياطي: أرسل كنص عادي إن رفض تيليجرام وسوم HTML
                log.warning("HTML مرفوض (%s) — إرسال كنص عادي", exc)
                payload.pop("parse_mode", None)
                results.append(await self._call("sendMessage", payload))
        self.last_chunks = results          # كل الأجزاء (للشفافية)
        return results[0] if results else {}

    # ── إرسال صورة (الشارت) ───────────────────────────────────────
    async def send_photo(self, chat_id: str | int, png: bytes,
                         caption: str = "", *, filename: str = "chart.png",
                         buttons: list[list[dict]] | None = None) -> dict:
        caption = sanitize_html(caption)
        payload: dict[str, Any] = {"chat_id": chat_id, "caption": caption[:1024],
                                   "parse_mode": "HTML"}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        try:
            return await self._call("sendPhoto", payload, files={
                "photo": (filename, png, "image/png")})
        except TelegramError as exc:
            log.warning("فشل إرسال الصورة (%s) — إرسال النص فقط", exc)
            raise

    # ── تعديل وسائط رسالة قائمة (تحديث الشارت الحي في مكانه) ──────
    async def edit_photo(self, chat_id: str | int, message_id: int, png: bytes,
                         caption: str = "", *, filename: str = "chart.png",
                         buttons: list[list[dict]] | None = None) -> dict:
        """
        يستبدل صورة رسالة قائمة بصورة جديدة بنفس المعرّف — لا رسالة جديدة،
        لا إزعاج، والرسالة المثبّتة تبقى في مكانها. هذا ما يجعل الشارت حياً.
        """
        import json as _json
        media: dict[str, Any] = {"type": "photo", "media": "attach://photo_file",
                                 "parse_mode": "HTML", "caption": caption[:1024]}
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id,
                                   "media": _json.dumps(media)}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return await self._call("editMessageMedia", payload,
                                files={"photo_file": (filename, png, "image/png")})

    async def edit_caption(self, chat_id: str | int, message_id: int,
                           caption: str, *, buttons: list[list[dict]] | None = None) -> dict:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id,
                                   "caption": caption[:1024], "parse_mode": "HTML"}
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        return await self._call("editMessageCaption", payload)

    # ── تثبيت الرسائل (صفقة الساعة) ───────────────────────────────
    async def pin_chat_message(self, chat_id: str | int, message_id: int,
                               notify: bool = True) -> dict:
        """يثبّت رسالة في المجموعة — يحتاج أن يكون البوت مشرفاً."""
        return await self._call("pinChatMessage", {
            "chat_id": chat_id, "message_id": message_id,
            "disable_notification": not notify,
        })

    async def unpin_chat_message(self, chat_id: str | int,
                                 message_id: int | None = None) -> dict:
        payload: dict[str, Any] = {"chat_id": chat_id}
        if message_id:
            payload["message_id"] = message_id
        return await self._call("unpinChatMessage", payload)

    async def can_pin(self, chat_id: str | int) -> bool:
        """هل البوت يملك صلاحية التثبيت في هذه المجموعة؟"""
        try:
            me = await self.get_me()
            member = await self.get_chat_member(chat_id, int(me["id"]))
            if member.get("status") == "creator":
                return True
            return bool(member.get("can_pin_messages"))
        except Exception:  # noqa: BLE001
            return False

    # ── تحديث الاسم والصورة الرمزية للبوت ─────────────────────────
    async def set_my_name(self, name: str) -> dict:
        return await self._call("setMyName", {"name": name[:64]})

    async def set_my_description(self, text: str) -> dict:
        """الوصف الطويل (يظهر عند فتح المحادثة)."""
        return await self._call("setMyDescription", {"description": text[:512]})

    async def set_my_short_description(self, text: str) -> dict:
        """الوصف القصير «About» (يظهر في الملف الشخصي وقائمة الأعضاء)."""
        return await self._call("setMyShortDescription",
                                {"short_description": text[:120]})

    async def get_my_short_description(self) -> str:
        r = await self._call("getMyShortDescription")
        return r.get("short_description", "") or ""

    async def set_profile_photo(self, png: bytes, filename: str = "avatar.png") -> dict:
        import json as _json
        return await self._call("setMyProfilePhoto", {
            "photo": _json.dumps({"type": "static", "photo": "attach://photo_file"}),
        }, files={"photo_file": (filename, png, "image/png")})

    # ── استقبال التحديثات (Long Polling) ──────────────────────────
    async def get_updates(self, offset: int | None = None,
                          timeout: int = 50) -> list[dict]:
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": [
                "message", "callback_query", "my_chat_member", "chat_member",
            ],
            "limit": 50,
        }
        if offset is not None:
            payload["offset"] = offset
        # مهلة HTTP يجب أن تزيد على مهلة الاستقصاء
        return await self._call("getUpdates", payload,
                                timeout=timeout + 15, retries=0)

    async def set_my_commands(self, commands: list[dict[str, str]]) -> dict:
        return await self._call("setMyCommands", {"commands": commands})

    async def get_chat(self, chat_id: str | int) -> dict:
        return await self._call("getChat", {"chat_id": chat_id})

    async def get_chat_member(self, chat_id: str | int, user_id: int) -> dict:
        return await self._call("getChatMember", {"chat_id": chat_id, "user_id": user_id})

    # ── إدارة Webhook ─────────────────────────────────────────────
    async def set_webhook(self, url: str, secret: str) -> dict:
        return await self._call("setWebhook", {
            "url": url,
            "secret_token": secret,
            "allowed_updates": [
                "message", "callback_query", "my_chat_member", "chat_member",
            ],
            "drop_pending_updates": True,
        })

    async def delete_webhook(self) -> dict:
        return await self._call("deleteWebhook", {"drop_pending_updates": False})

    async def get_me(self) -> dict:
        return await self._call("getMe")

    # ── أدوات تفاعلية ─────────────────────────────────────────────
    async def send_poll(self, chat_id: str | int, question: str,
                        options: list[str]) -> dict:
        return await self._call("sendPoll", {
            "chat_id": chat_id,
            "question": question[:300],
            "options": options[:10],
            "is_anonymous": True,
            "type": "regular",
        })

    async def send_typing(self, chat_id: str | int) -> None:
        try:
            await self._call("sendChatAction", {
                "chat_id": chat_id, "action": "typing",
            })
        except TelegramError:
            pass
