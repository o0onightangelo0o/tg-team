"""
مستقبِل التحديثات بنمط Long Polling — الطريقة الموصى بها للتشغيل 24/7.

الفرق عن Webhooks:
  • لا يحتاج دومين ولا شهادة HTTPS ولا فتح منفذ عام.
  • مناسب لـ VPS صغير (2$ شهرياً) أو جهاز في المنزل أو حاوية Docker.
  • تيليجرام تحتفظ بالتحديثات حتى 24 ساعة إن انقطع الاتصال → لا تفقد أوامر
    طالما أن البوت يعود خلال اليوم.

التنفيذ:
  لكل بوت Task مستقل يستدعي getUpdates(offset=آخر+1) بمهلة طويلة (50ث).
  المدير فقط يستقبل أوامر المستخدمين ويعالجها؛ بوتات الأعضاء لا تحتاج استقصاءً
  إطلاقاً (تتلقى مهامها من Redis Queue) — لكن نُشغّل استقصاءً خفيفاً لها أيضاً
  حتى تستجيب لو أرسل لها أحد رسالة خاصة (مثل /start) دون إرباك النقاش.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .config import Settings
from .manager import Manager
from .telegram_client import TelegramBot, TelegramError
from .webhook import handle_update

log = logging.getLogger("poller")


class LongPoller:
    def __init__(self, bot_key: str, telegram: TelegramBot, manager: Manager,
                 cfg: Settings, store=None):
        self.store = store or manager.store
        self.bot_key = bot_key
        self.tg = telegram
        self.manager = manager
        self.cfg = cfg
        self._task: asyncio.Task | None = None
        self._running = False
        self._offset: int | None = None
        self.polls = 0
        self.failures = 0
        self._started_at = time.time()
        self._conflict_streak = 0
        self.last_error = ""

    async def start(self) -> None:
        if self._running:
            return
        # عند تعدّد النسخ: نسخة واحدة فقط تستقبل التحديثات لكل بوت
        if not await self.store.acquire_lock(f"poller:{self.bot_key}", ttl=90):
            log.warning("[%s] نسخة أخرى تستقبل التحديثات — هذا المستقصي لن يبدأ",
                        self.bot_key)
            return
        self._running = True
        # استئناف من آخر offset محفوظ (إعادة التشغيل لا تُعيد معالجة القديم)
        saved = await self.store.get_offset(self.bot_key)
        if saved is not None:
            self._offset = saved
        # لا يمكن استخدام getUpdates مع webhook مفعّل — نلغيه أولاً
        try:
            await self.tg.delete_webhook()
        except TelegramError as exc:
            log.warning("[%s] تعذّر إلغاء webhook: %s", self.bot_key, exc)
        self._task = asyncio.create_task(self._loop(), name=f"poll-{self.bot_key}")
        log.info("📡 %s يستقبل التحديثات (long polling)", self.bot_key)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        backoff = 1.0
        while self._running:
            try:
                updates = await self.tg.get_updates(
                    offset=self._offset, timeout=self.cfg.poll_timeout,
                )
                self.polls += 1
                backoff = 1.0  # نجاح → إعادة ضبط التأخير التصاعدي
                for upd in updates:
                    self._offset = int(upd["update_id"]) + 1
                    await self.store.set_offset(self.bot_key, self._offset)
                    # تحديث قديم (قبل تشغيل الخدمة بأكثر من دقيقتين) → تجاهله،
                    # لكن نبقى نلتقط أحداث العضوية لربط المجموعة
                    msg_date = ((upd.get("message") or {}).get("date")
                                or (upd.get("my_chat_member") or {}).get("date") or 0)
                    is_membership = "my_chat_member" in upd or "chat_member" in upd
                    if (msg_date and self._started_at - msg_date > 120
                            and not is_membership):
                        log.info("[%s] تجاهل تحديث قديم (%s)",
                                 self.bot_key, (upd.get("message") or {}).get("text", "")[:30])
                        continue
                    try:
                        await handle_update(self.manager, self.bot_key, upd)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("[%s] خطأ في معالجة تحديث: %s", self.bot_key, exc)
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                self.failures += 1
                if "terminated by other" in str(exc) or "Conflict" in str(exc):
                    self._conflict_streak += 1
                    wait = min(10 * self._conflict_streak, 120)
                    log.warning("[%s] تعارض نسخ (%d) — انتظار %dث",
                                self.bot_key, self._conflict_streak, wait)
                    await asyncio.sleep(wait)
                    continue
                self._conflict_streak = 0
                # لا نُوقف الاستقصاء أبداً: التوقّف = فريق أخرس بلا إشارة.
                # نُبطئ فقط (حتى دقيقتين) ونُعلن الحالة في /health.
                if self.failures in (self.cfg.poll_retry_max, 10, 50, 100):
                    log.error("[%s] %d فشلاً — الاستقصاء مستمر بمعدّل أبطأ "
                              "(لا إيقاف: الصمت أسوأ من الإبطاء)",
                              self.bot_key, self.failures)
                else:
                    log.warning("[%s] فشل الاستقصاء (%d): %s — إعادة بعد %.0fث",
                                self.bot_key, self.failures, exc, backoff)
                self.last_error = str(exc)[:160]
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)
            except Exception as exc:  # noqa: BLE001
                log.exception("[%s] خطأ غير متوقع في الاستقصاء: %s", self.bot_key, exc)
                await asyncio.sleep(5)

    def status(self) -> dict:
        return {
            "bot": self.bot_key,
            "running": self._running,
            "alive": bool(self._task and not self._task.done()),
            "polls": self.polls,
            "failures": self.failures,
            "offset": self._offset,
            "last_error": self.last_error,
            "uptime_min": round((time.time() - self._started_at) / 60, 1),
        }
