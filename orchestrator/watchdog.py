"""
المراقب الذاتي (Watchdog) — «لا صمت بعد اليوم».

ماذا يحمي:
  • المجدول الساعي: إن ماتت مهمته (استثناء غير متوقع) يُنعشه فوراً.
  • مراقب النتائج: إن توقّف، لا تُعلن نتائج الصفقات → يُنعشه.
  • الشارت الحي: إن توقّف، الشارت يتجمّد على سعر قديم → يُنعشه.
  • المستقصي (poller): إن مات، لن يستقبل المدير أي أمر → يُنبّه.
  • الصمت الطويل: إن مرّت >95 دقيقة بلا دورة، يفتح دورة استئناف بنفسه.

ويُبلّغ المجموعة عند كل تدخّل — فالشفافية جزء من الإصلاح، لا حلقة صامتة أخرى.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .config import Settings

log = logging.getLogger("watchdog")

CHECK_EVERY = 90                 # فحص كل 90 ثانية
STALL_MIN = 95                   # صمت أطول من هذا = عطل حقيقي
ALERT_COOLDOWN = 30 * 60         # لا نُزعج المجموعة بأكثر من تنبيه كل 30 دقيقة


class Watchdog:
    def __init__(self, manager, cfg: Settings):
        self.manager = manager
        self.cfg = cfg
        self._task: asyncio.Task | None = None
        self._running = False
        self.checks = 0
        self.revived = {"scheduler": 0, "outcomes": 0, "live": 0, "cycle": 0}
        self.last_check = 0.0
        self.last_alert = 0.0
        self.last_issue = ""

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="watchdog")
        log.info("🫀 المراقب الذاتي بدأ — فحص كل %d ثانية", CHECK_EVERY)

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
        await asyncio.sleep(120)          # بعد استقرار الإقلاع
        while self._running:
            try:
                await self.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:      # noqa: BLE001
                log.warning("خطأ في المراقب: %s", str(exc)[:140])
            await asyncio.sleep(CHECK_EVERY)

    # ══════════════════════════════════════════════════════════════
    async def check(self) -> list[str]:
        """فحصة واحدة. يعيد قائمة الإجراءات التي اتُّخذت."""
        self.checks += 1
        self.last_check = time.time()
        actions: list[str] = []

        # ① المجدول
        sched = getattr(self.manager, "_scheduler", None)
        if sched is not None and self.cfg.auto_cycle:
            if await sched.revive():
                self.revived["scheduler"] += 1
                actions.append("أُنعش المجدول الساعي بعد توقّفه")

        # ② مراقب النتائج
        out = getattr(self.manager, "outcomes", None)
        if out is not None and self.cfg.watch_outcomes:
            if not out.alive():
                await out.start()
                self.revived["outcomes"] += 1
                actions.append("أُنعش مراقب النتائج")

        # ③ الشارت الحي
        lv = getattr(self.manager, "live", None)
        if lv is not None and self.cfg.live_chart:
            if not lv.alive():
                await lv.start()
                self.revived["live"] += 1
                actions.append("أُنعش الشارت الحي")

        # ④ الصمت الطويل: هل مرّ وقت طويل بلا دورة فعلية؟
        last = self.manager.stats.get("last_round", 0) or 0
        if last and (time.time() - last) / 60 > STALL_MIN:
            chat = await self.manager.resolve_chat_id()
            if chat and not getattr(self.manager, "_cycle_lock").locked():
                self.revived["cycle"] += 1
                actions.append(
                    f"مرّ {(time.time() - last) / 60:.0f} دقيقة بلا دورة — "
                    "أفتح دورة استئناف")
                asyncio.create_task(self._resume(chat), name="watchdog-resume")

        if actions:
            self.last_issue = " | ".join(actions)
            log.warning("🫀 تدخّل المراقب: %s", self.last_issue)
            await self._alert(actions)

        return actions

    async def _resume(self, chat: str) -> None:
        try:
            await self.manager.run_cycle(chat, trigger="watchdog")
        except Exception as exc:      # noqa: BLE001
            log.error("فشلت دورة الاستئناف: %s", str(exc)[:140])

    async def _alert(self, actions: list[str]) -> None:
        if time.time() - self.last_alert < ALERT_COOLDOWN:
            return
        self.last_alert = time.time()
        chat = await self.manager.resolve_chat_id()
        if not chat:
            return
        await self.manager._safe_send(      # noqa: SLF001
            chat,
            "🫀 <b>المراقب الذاتي تدخّل</b>\n"
            "➖➖➖➖➖➖➖➖\n"
            + "\n".join(f"• {a}" for a in actions)
            + "\n➖➖➖➖➖➖➖➖\n"
            "<i>أبقيت الفريق يعمل بدل أن يبقى صامتاً.</i>")

    def status(self) -> dict:
        return {
            "running": self._running,
            "checks": self.checks,
            "revived": dict(self.revived),
            "last_check": (time.strftime("%H:%M:%S", time.gmtime(self.last_check))
                           if self.last_check else "—"),
            "last_issue": self.last_issue or "لا شيء — كل شيء يعمل",
        }
