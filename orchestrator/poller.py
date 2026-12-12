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

from .config import Settings
from .manager import Manager
from .roles import AGENTS_BY_KEY
from .telegram_client import TelegramBot, TelegramError
from .webhook import handle_update

log = logging.getLogger("poller")


class LongPoller:
    def __init__(self, bot_key: str, telegram: TelegramBot, manager: Manager,
                 cfg: Settings):
        self.bot_key = bot_key
        self.tg = telegram
        self.manager = manager
        self.cfg = cfg
        self._task: asyncio.Task | None = None
        self._running = False
        self._offset: int | None = None
        self.polls = 0
        self.failures = 0

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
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
                    try:
                        await handle_update(self.manager, self.bot_key, upd)
                    except Exception as exc:  # noqa: BLE001
                        log.exception("[%s] خطأ في معالجة تحديث: %s", self.bot_key, exc)
            except asyncio.CancelledError:
                raise
            except TelegramError as exc:
                self.failures += 1
                if self.failures >= self.cfg.poll_retry_max:
                    log.error("[%s] تجاوز %d فشلاً متتالياً — إيقاف الاستقصاء",
                              self.bot_key, self.failures)
                    return
                log.warning("[%s] فشل الاستقصاء (%d): %s — إعادة بعد %.0fث",
                            self.bot_key, self.failures, exc, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
            except Exception as exc:  # noqa: BLE001
                log.exception("[%s] خطأ غير متوقع في الاستقصاء: %s", self.bot_key, exc)
                await asyncio.sleep(5)

    def status(self) -> dict:
        return {
            "bot": self.bot_key,
            "running": self._running,
            "polls": self.polls,
            "failures": self.failures,
            "offset": self._offset,
        }
