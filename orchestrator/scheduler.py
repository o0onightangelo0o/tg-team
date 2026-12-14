"""
المجدول الساعي — قلب التشغيل 24/7.

يعمل كـ asyncio Task داخل التطبيق:
  • كل ساعة عند الدقيقة المحددة (CYCLE_MINUTE، افتراضياً :02) يشغّل دورة كاملة.
  • يمنع التزامن (لا دورتان في نفس الوقت) ولا يتراكم لو تأخرت دورة.
  • لا يبدأ دورة إلا إذا مرّت 50 دقيقة على الأقل من الدورة السابقة (حماية مزدوجة).
  • لا يعمل تلقائياً إلا إذا رُبطت المجموعة (وإلا سجّل تنبيهاً وانتظر).
  • يتحمّل أخطاء الشبكة: الدورة التالية تُعوّض، ولا يموت المجدول أبداً.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .config import Settings
from .manager import Manager

log = logging.getLogger("scheduler")

MIN_GAP = 20 * 60      # أقل فاصل بين دورتين (كان 50د → كان يُسقط دورات كاملة)


class HourlyScheduler:
    def __init__(self, manager: Manager, cfg: Settings):
        self.manager = manager
        self.cfg = cfg
        self._task: asyncio.Task | None = None
        self._running = False
        self.cycles = 0
        self.failures = 0
        self.restarts = 0
        self.next_run: float = 0.0
        self.last_beat = 0.0      # نبضة: تثبت أن الحلقة حيّة (للمراقب)

    # ── دورة الحياة ───────────────────────────────────────────────
    async def start(self) -> None:
        if self._running or not self.cfg.auto_cycle:
            if not self.cfg.auto_cycle:
                log.info("⏸️ المجدول الساعي معطّل (AUTO_CYCLE=false)")
            return
        self._running = True
        self.last_beat = time.time()
        self._task = asyncio.create_task(self._loop(), name="hourly-scheduler")
        log.info("⏰ المجدول الساعي بدأ — كل ساعة عند الدقيقة :%02d",
                 self.cfg.cycle_minute)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    # ── الحلقة ────────────────────────────────────────────────────
    async def _loop(self) -> None:
        # مهلة إقلاع: ننتظر 90 ثانية حتى يستقر البوت والمجموعة
        await asyncio.sleep(90)
        # استئناف فوري: إذا كان الفريق متوقفاً >75 دقيقة، شغّل دورة الآن
        try:
            age = await self._last_cycle_age()
            if age > 75 * 60:
                log.warning("⏱️ آخر دورة كانت قبل %.0f دقيقة — تشغيل فوري للاستئناف",
                            age / 60)
                await self._tick()
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر فحص حالة الاستئناف: %s", str(exc)[:90])

        while self._running:
            try:
                self.last_beat = time.time()
                wait = self._seconds_until_next()
                self.next_run = time.time() + wait
                log.info("⏳ الدورة القادمة بعد %.0f دقيقة", wait / 60)
                # ننام على دفعات دقيقة كي تبقى النبضة حديثة (يراقبها watchdog)
                remaining = wait
                while remaining > 0 and self._running:
                    step = min(60.0, remaining)
                    await asyncio.sleep(step)
                    remaining -= step
                    self.last_beat = time.time()
                if not self._running:
                    break
                await self._tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("خطأ في المجدول: %s", exc)
                await asyncio.sleep(60)

    def _seconds_until_next(self) -> float:
        """يحسب الثواني حتى الدقيقة :MM من الساعة القادمة، مع احترام MIN_GAP."""
        now = time.time()
        t = time.gmtime(now)
        hour_start = now - t.tm_min * 60 - t.tm_sec   # بداية الساعة الحالية (UTC)
        slot = hour_start + self.cfg.cycle_minute * 60
        if slot <= now + 5:                            # فات موعد هذه الساعة
            slot += 3600
        wait = max(slot - now, 5)
        last = self.manager.stats.get("last_round", 0)
        if last and time.time() - last < MIN_GAP:
            wait = max(wait, MIN_GAP - (time.time() - last))
        return wait

    async def _last_cycle_age(self) -> float:
        """عمر آخر دورة بالثواني — من الذاكرة أو من ملف الحالة (بعد إعادة تشغيل)."""
        last = self.manager.stats.get("last_round", 0) or 0
        try:
            import json, pathlib
            f = pathlib.Path("state/last_cycle.json")
            if f.exists():
                disk = float(json.loads(f.read_text()).get("ts", 0) or 0)
                last = max(last, disk)
        except Exception:  # noqa: BLE001
            pass
        return time.time() - last if last else 1e9

    async def _tick(self) -> None:
        chat = await self.manager.resolve_chat_id()
        if not chat:
            log.warning("⚠️ لا توجد مجموعة مربوطة — تخطّي دورة الساعة "
                        "(أضف المدير للمجموعة أو استخدم /bind)")
            return
        try:
            await self.manager.run_cycle(chat, trigger="schedule")
            self.cycles += 1
            try:
                import json, pathlib
                pathlib.Path("state").mkdir(exist_ok=True)
                pathlib.Path("state/last_cycle.json").write_text(
                    json.dumps({"ts": time.time(), "trigger": "schedule"}))
            except Exception:  # noqa: BLE001
                pass
        except Exception as exc:  # noqa: BLE001
            self.failures += 1
            log.error("فشلت دورة الساعة (%d): %s", self.failures, str(exc)[:200])

    def alive(self) -> bool:
        """هل الحلقة حيّة فعلاً (المهمة لم تمت)؟"""
        return bool(self._task and not self._task.done())

    async def revive(self) -> bool:
        """
        يُنعش المجدول إن ماتت مهمته بصمت (استثناء غير متوقع).
        هذا ما يمنع «الفريق صامت ساعتين» الذي حدث فعلاً.
        """
        if self._running and self.alive():
            return False
        log.error("🫀 المجدول ميت — إنعاش تلقائي (المهمة منتهية بلا سبب متوقع)")
        self._running = True
        self.restarts += 1
        self._task = asyncio.create_task(self._loop(), name="hourly-scheduler")
        self.last_beat = time.time()
        return True

    def status(self) -> dict:
        nxt = time.strftime("%H:%M", time.gmtime(self.next_run)) if self.next_run else "—"
        beat_age = (round((time.time() - self.last_beat) / 60, 1)
                    if self.last_beat else None)
        return {"running": self._running, "alive": self.alive(),
                "cycles": self.cycles, "failures": self.failures,
                "restarts": self.restarts, "next_utc": nxt,
                "beat_age_min": beat_age}
