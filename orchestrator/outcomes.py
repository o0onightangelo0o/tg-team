"""
مراقب النتائج — حلقة مستقلة تعمل كل دقيقة.

ماذا يفعل:
  1. يفحص كل صفقة مفتوحة على شموع الدقيقة الفعلية (وقف/هدف/مدة).
  2. عند الإغلاق: يبني **بطاقة نتيجة** بالعربية ويرسلها للمجموعة:
       النتيجة (ربح/خسارة/تعادل) · عدد R · السعر · المدة · السبب
  3. يُحدّث التثبيت بتذييل النتيجة (الصفقة المثبّتة تبقى كسجل حقيقي).
  4. يُغذّي **تعلّم كل عضو** (Evolver) بنتيجته، ويعلن الدروس المستنتجة.
  5. يُحدّث نتيجة المدير: أوزان المحللين من الأداء الفعلي.

بهذا تُغلق الحلقة: صفقة → نتيجة معلنة → درس → معاملات جديدة → صفقة أفضل.
"""
from __future__ import annotations

import asyncio
import logging
import time

from .config import Settings
from .telegram_client import TelegramError

log = logging.getLogger("outcomes")


class OutcomeWatcher:
    def __init__(self, manager, cfg: Settings):
        self.manager = manager
        self.cfg = cfg
        self.tg = manager.tg
        self.interval = max(30, int(cfg.outcome_interval))
        self._task: asyncio.Task | None = None
        self._running = False
        self.closed = 0
        self.failures = 0
        self.last_scan = 0.0

    async def start(self) -> None:
        if self._running or not self.cfg.watch_outcomes:
            if not self.cfg.watch_outcomes:
                log.info("⏸️ مراقب النتائج معطّل (WATCH_OUTCOMES=false)")
            return
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="outcome-watcher")
        log.info("🎯 مراقب النتائج بدأ — فحص كل %d ثانية", self.interval)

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
        await asyncio.sleep(70)          # بعد استقرار الإقلاع
        while self._running:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.failures += 1
                log.warning("تعذّر فحص النتائج (%d): %s", self.failures, str(exc)[:130])
            await asyncio.sleep(self.interval)

    # ══════════════════════════════════════════════════════════════
    async def tick(self) -> int:
        """يفحص مرة واحدة. يعيد عدد الصفقات التي أُغلقت الآن."""
        tr = self.manager.tracker
        if not any(t.status == "OPEN" for t in tr.trades):
            self.last_scan = time.time()
            return 0

        snap = await self.manager.feed.snapshot(force=True)
        live = snap.price
        # سعر اللحظة من مصدر مستقل: لا نعتمد على سلسلة قد تكون معلّقة
        try:
            px = await self.manager.live_price()
            if px and px > 0:
                live = px
        except Exception:  # noqa: BLE001
            pass
        closed = tr.scan(snap.candles_1m, live_price=live)
        self.last_scan = time.time()
        if not closed:
            return 0

        chat = await self.manager.resolve_chat_id()
        for rec in closed:
            # صفقة أُلغيت لأنها وُلدت متأخرة: لا نتيجة تُعلن ولا تعلّم منها
            if rec.status == "CANCELLED":
                log.warning("🚫 %s أُلغيت قبل التنفيذ — لا بطاقة نتيجة", rec.id[:14])
                if chat and self.tg and self.cfg.broadcast_to_group:
                    await self._announce_cancel(chat, rec)
                continue
            self.closed += 1
            # ① نتيجة العضو: يُغذّي تعلّمه الذاتي
            lessons: list[str] = []
            for role in (rec.contributors or []):
                try:
                    lessons += self.manager.evolver.record_outcome(
                        role, rec.status, rec.r_multiple,
                        {"session": rec.session, "timeframe": rec.timeframe})
                except Exception as exc:  # noqa: BLE001
                    log.warning("تعذّر تعلّم %s: %s", role, str(exc)[:90])
            # ② المدير يتعلّم من الأداء الكلي
            try:
                self.manager.evolver.record_outcome(
                    "manager", rec.status, rec.r_multiple,
                    {"session": rec.session, "timeframe": rec.timeframe})
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر تعلّم المدير: %s", str(exc)[:90])

            # ③ المدير يتعلّم **دقّة كل محلل**: من كان مع الصفقة الرابحة؟
            #    هذا هو جوهر تعلّم المدير — تعديل وزن الأصوات لا جمع رقمه فقط.
            try:
                self._learn_accuracy(rec)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر تحديث أوزان المحللين: %s", str(exc)[:90])

            # ③ أعلن النتيجة في المجموعة
            if chat and self.tg and self.cfg.broadcast_to_group:
                await self._announce(chat, rec, lessons)

        return len(closed)

    def _learn_accuracy(self, rec) -> None:
        """
        كل عضو صوّت مع الاتجاه: أصابت الصفقة ⇒ RIGHT، خسرت ⇒ WRONG.
        من امتنع لا يُحاسب. الأوزان تُحدَّث تدريجياً (0.70–1.30).
        """
        want = "BUY" if rec.direction == "BUY" else "SELL"
        for role, vote in (rec.votes or {}).items():
            if vote == want:
                self.manager.evolver.record_vote(role, "RIGHT" if rec.status == "WIN" else "WRONG")
            elif vote in ("BUY", "SELL"):
                self.manager.evolver.record_vote(role, "WRONG" if rec.status == "WIN" else "RIGHT")

    async def _announce_cancel(self, chat: str, rec) -> None:
        """إعلان صريح بإلغاء صفقة لم تُنفَّذ — الصدق أفضل من نتيجة وهمية."""
        txt = (
            "🚫 <b>أُلغيت صفقة قبل تنفيذها</b>\n"
            "➖➖➖➖➖➖➖➖\n"
            f"{'🟢 شراء' if rec.direction == 'BUY' else '🔴 بيع'} · فريم {rec.timeframe}\n"
            f"كان الدخول <b>{rec.entry:,.2f}</b> · الهدف <b>{rec.tp1:,.2f}</b>\n"
            f"السبب: {rec.reason or 'السعر تجاوز الهدف قبل التنفيذ'}\n"
            "➖➖➖➖➖➖➖➖\n"
            "<i>لم تُحتسب ربحاً ولا خسارة — الصفقة لم تكن موجودة.</i>"
        )
        try:
            await self.tg.send_message(chat, txt)
        except TelegramError as exc:
            log.warning("تعذّر إعلان الإلغاء: %s", str(exc)[:90])

    # ══════════════════════════════════════════════════════════════
    async def _announce(self, chat: str, rec, lessons: list[str]) -> None:
        mark = {"WIN": "🟢", "LOSS": "🔴"}.get(rec.status, "⚪")
        verdict = {"WIN": "ربح", "LOSS": "خسارة"}.get(rec.status, "تعادل/إغلاق زمني")
        held = max(0.0, (rec.closed_ts - rec.ts) / 60)
        card = (
            f"🏁 <b>نتيجة الصفقة — {mark} {verdict}</b>\n"
            f"➖➖➖➖➖➖➖➖\n"
            f"الاتجاه: {'🟢 شراء' if rec.direction == 'BUY' else '🔴 بيع'} · "
            f"فريم {rec.timeframe}\n"
            f"الدخول: <b>{rec.entry:,.2f}</b> → الخروج: <b>{rec.exit_price:,.2f}</b>\n"
            f"النتيجة: <b>{rec.r_multiple:+.2f}R</b> "
            f"({rec.reason})\n"
            f"⏱️ المدة: {held:.0f} دقيقة · الحجم: {rec.risk:.2f}$ للمخاطرة\n"
            f"🗳️ من اتفق: {len(rec.contributors or [])}/5 محللاً\n"
        )
        stats = self.manager.tracker.stats()
        card += (f"➖➖➖➖➖➖➖➖\n"
                 f"📊 السجل: {stats['total']} صفقة · نجاح {stats['win_rate']}% · "
                 f"مجموع {stats['r_sum']:+.2f}R · توقّع {stats['expectancy']:+.2f}R")
        if lessons:
            card += "\n\n🧠 <b>ما تعلّمه الفريق من هذه الصفقة:</b>\n" + "\n".join(
                lessons[:5])

        try:
            await self.tg.send_message(chat, card)
        except TelegramError as exc:
            log.warning("تعذّر إعلان النتيجة: %s", str(exc)[:100])

        # تذييل النتيجة على الصفقة المثبّتة (سجل حقيقي في الأعلى)
        try:
            pin = await self.manager.store.get_binding(f"pin:{chat}")
            if pin:
                await self.tg.edit_caption(
                    chat, int(pin),
                    f"📌 <b>صفقة {time.strftime('%H:%M', time.gmtime(rec.ts))} UTC — "
                    f"{mark} {verdict} ({rec.r_multiple:+.2f}R)</b>\n"
                    f"{'🟢 شراء' if rec.direction == 'BUY' else '🔴 بيع'} · "
                    f"دخول <b>{rec.entry:,.2f}</b> · خروج <b>{rec.exit_price:,.2f}</b>\n"
                    f"وقف كان {rec.sl:,.2f} · هدف {rec.tp1:,.2f} · مدة {held:.0f}د\n"
                    f"📊 السجل: {stats['total']} صفقة · نجاح {stats['win_rate']}% · "
                    f"{stats['r_sum']:+.2f}R")
        except Exception:  # noqa: BLE001
            pass

    def alive(self) -> bool:
        return bool(self._running and self._task and not self._task.done())

    def status(self) -> dict:
        return {"running": self._running, "alive": self.alive(), "closed": self.closed,
                "failures": self.failures, "interval": self.interval,
                "last_scan": (time.strftime("%H:%M:%S", time.gmtime(self.last_scan))
                              if self.last_scan else "—")}
