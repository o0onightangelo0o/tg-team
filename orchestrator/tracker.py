"""
متتبّع نتائج الصفقات — كل صفقة تُغلق وتُنشر نتيجتها، ثم يتعلّم منها الفريق.

دورة حياة الصفقة:
  OPEN  ──(لمس الهدف)──►  WIN (TP1 أو TP2)
        ──(لمس الوقف)───►  LOSS
        ──(انتهت المدة)──►  TIME (إغلاق بسعر السوق: ربح/خسارة/تعادل)

النتيجة تُقاس بـ **R** (مضاعفات المخاطرة) وهي المقياس الاحترافي:
  +1.0R = ربح بمقدار المخاطرة · −1.0R = خسارة الوقف كاملاً · 0R = تعادل
ثم يُغذّى كل عضو بنتيجة صفقته الخاصة → `Evolver.record_outcome` ليستنتج.

المدير (المساحة السادسة) يتعلّم من الأداء الكلي: أي محلل يستحق وزن أعلى في
الإجماع، وأي جلسة/فريم هو الأنسب — ويُطبِّق ذلك على قراراته التالية.
"""
from __future__ import annotations

import json
import logging
import pathlib
import time
from dataclasses import asdict, dataclass, field

from .chart import Candle

log = logging.getLogger("tracker")
STATE_DIR = pathlib.Path("state")
STATE_DIR.mkdir(exist_ok=True)


@dataclass
class TradeRecord:
    id: str
    ts: float                     # لحظة الفتح
    timeframe: str
    direction: str                # BUY | SELL
    entry: float
    sl: float
    tp1: float
    tp2: float
    rr: float
    confidence: int
    session: str
    source: str
    votes: dict = field(default_factory=dict)
    contributors: list = field(default_factory=list)   # المحللون المتفقون
    hold_min: float = 30.0

    # ── حالة الإغلاق ──────────────────────────────────────────────
    status: str = "OPEN"          # OPEN | WIN | LOSS | TIME | CANCELLED
    first_scan_done: bool = False  # حارس الفحص الأول (منع ربح وهمي)
    open_price: float = 0.0        # السعر اللحظي لحظة الفتح (مرجع الحارس)
    closed_ts: float = 0.0
    exit_price: float = 0.0
    r_multiple: float = 0.0
    reason: str = ""
    result_posted: bool = False

    @property
    def risk(self) -> float:
        return abs(self.entry - self.sl)

    def as_dict(self) -> dict:
        return asdict(self)


class TradeTracker:
    """يخزّن الصفقات المفتوحة، يفحصها كل دقيقة، ويعلن النتيجة عند الإغلاق."""

    def __init__(self, path: pathlib.Path | None = None):
        self.path = path or (STATE_DIR / "trades.json")
        self.trades: list[TradeRecord] = []
        self.store = None            # إن وُجد: السجل يبقى بعد إعادة التشغيل
        self.load()

    # ── الحفظ ────────────────────────────────────────────────────
    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text())
            self.trades = [TradeRecord(**t) for t in data]
            log.info("📚 حُملت %d صفقة من السجل", len(self.trades))
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر تحميل سجل الصفقات: %s", str(exc)[:90])

    def save(self) -> None:
        payload = [t.as_dict() for t in self.trades[-200:]]
        try:
            self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر حفظ سجل الصفقات: %s", str(exc)[:90])
        if self.store is not None:
            try:
                self.store.schedule_state("trades", payload)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر جدولة حفظ السجل: %s", str(exc)[:90])

    async def restore(self) -> None:
        """يسترجع السجل من المخزن الدائم — شرط استمرار التعلّم بين التشغيلات."""
        if self.store is None:
            return
        try:
            data = await self.store.load_state("trades")
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر استرجاع السجل: %s", str(exc)[:90])
            return
        if data:
            try:
                self.trades = [TradeRecord(**t) for t in data]
                log.info("♻️ استُرجع سجل الصفقات: %d صفقة (منها %d مفتوحة)",
                         len(self.trades),
                         len([t for t in self.trades if t.status == "OPEN"]))
            except Exception as exc:  # noqa: BLE001
                log.warning("سجل دائم تالف: %s", str(exc)[:90])

    # ── الفتح ────────────────────────────────────────────────────
    @staticmethod
    def already_resolved(direction: str, entry: float, sl: float, tp1: float,
                         price: float) -> str:
        """
        هل السعر الحالي تجاوز الهدف أو كسر الوقف **قبل** أن تُفتح الصفقة؟
        إن كان كذلك فهي فرصة فائتة — لا تُفتح، ولا تُحتسب ربحاً لم يحدث.
        """
        if not price or not entry:
            return ""
        if direction == "BUY":
            if price >= tp1:
                return "الهدف مُحقَّق أصلاً قبل الفتح — الفرصة ذهبت"
            if price <= sl:
                return "الوقف مكسور أصلاً قبل الفتح"
        else:
            if price <= tp1:
                return "الهدف مُحقَّق أصلاً قبل الفتح — الفرصة ذهبت"
            if price >= sl:
                return "الوقف مكسور أصلاً قبل الفتح"
        return ""

    def open_trade(self, decision, snap, contributors: list[str],
                   live_price: float = 0.0) -> TradeRecord | None:
        # ── حارس أخير: لا تفتح صفقة أهدافها خلف السعر الحالي ──
        # (هذا بالضبط ما أنتج «ربحاً» فورياً لصفقة لم تقترب من هدفها)
        px = live_price or getattr(decision, "entry", 0.0)
        reason = self.already_resolved(decision.direction, decision.entry,
                                       decision.sl, decision.tp1, px)
        if reason:
            log.warning("🚫 رُفض فتح الصفقة: %s (سعر %.2f · هدف %.2f)",
                        reason, px, decision.tp1)
            return None

        rec = TradeRecord(
            id=decision.id, ts=decision.ts, timeframe=decision.timeframe,
            direction=decision.direction, entry=decision.entry, sl=decision.sl,
            tp1=decision.tp1, tp2=decision.tp2, rr=decision.rr,
            confidence=decision.confidence, session=decision.session,
            source=decision.source, votes=dict(decision.votes or {}),
            contributors=list(contributors),
            hold_min=float(getattr(decision, "hold_min", 30) or 30),
            open_price=float(px or 0.0),
        )
        self.trades.append(rec)
        self.save()
        log.info("🆕 فتحتُ صفقة %s %s @ %.2f (وقف %.2f)",
                 rec.direction, rec.timeframe, rec.entry, rec.sl)
        return rec

    def has_open(self, timeframe: str = "", direction: str = "") -> bool:
        """هل توجد صفقة حيّة (بالفريم والاتجاه إن حُدّدا)؟ يمنع تكديس الصفقات."""
        for t in self.trades:
            if t.status != "OPEN":
                continue
            if timeframe and t.timeframe != timeframe:
                continue
            if direction and t.direction != direction:
                continue
            return True
        return False

    def open_trades(self) -> list[TradeRecord]:
        return [t for t in self.trades if t.status == "OPEN"]

    # ── الفحص ────────────────────────────────────────────────────
    def scan(self, candles_1m: list[Candle], now: float | None = None,
             live_price: float = 0.0) -> list[TradeRecord]:
        """
        يفحص كل صفقة مفتوحة:
          • لمس الوقف أولاً ⇒ LOSS (الأسوأ أولاً — لا نُجمّل النتيجة)
          • لمس TP1   ⇒ WIN بـ +1R (نُغلق عند الهدف الأول — سياسة السكالب)
          • انتهت المدة ⇒ TIME بسعر السوق

        ⚠️ مهم: بيانات شموع الدقيقة من المصدر المجاني **متأخرة ~10 دقائق**.
        لذلك نحقن «شمعة لحظية» من السعر الحالي (live_price) في نهاية السلسلة،
        وإلا بقيت الصفقات الحديثة بلا فحص إطلاقاً (عطل حقيقي = صفقة لا تُغلق أبداً).
        """
        now = now or time.time()
        closed: list[TradeRecord] = []

        for t in self.trades:
            if t.status != "OPEN":
                continue
            after = [c for c in candles_1m if c.t >= t.ts]
            # شمعة لحظية من السعر الحالي — تغطي الفجوة المتأخرة للمصدر
            if live_price:
                after = list(after) + [Candle(t=int(now), o=live_price,
                                              h=live_price, l=live_price,
                                              c=live_price, v=0.0)]
            if not after:
                continue

            # ── حارس الفحص الأول ──────────────────────────────────────
            # إن كان السعر اللحظي قد بلغ الوقف/الهدف قبل لحظة الفتح، فهذا ليس
            # «إصابة» بل صفقة دخلت متأخرة. نُهملها ولا نُعلن ربحاً وهمياً.
            if live_price and not t.first_scan_done:
                t.first_scan_done = True
                # المرجع هو السعر لحظة الفتح: إن كانت الأهداف قد بلغت **عند
                # الميلاد** فالربح وهمي؛ أما إن بلغها السعر بعد الفتح فهو ربح
                # حقيقي نُبقي عليه.
                if t.open_price and self.already_resolved(
                        t.direction, t.entry, t.sl, t.tp1, t.open_price):
                    t.status = "CANCELLED"
                    t.reason = "أُلغيت: السعر كان قد بلغ الهدف/الوقف قبل الفتح"
                    t.closed_ts = now
                    t.exit_price = round(t.open_price, 2)
                    t.r_multiple = 0.0
                    t.result_posted = True        # لا إعلان ربح وهمي
                    self.save()
                    closed.append(t)          # ليُعلن الإلغاء صراحةً (بلا نتيجة)
                    log.warning("🚫 %s: %s (دخول %.2f · سعر الفتح %.2f)",
                                t.id[:14], t.reason, t.entry, t.open_price)
                    continue

            hit = None
            for c in after:
                if t.direction == "BUY":
                    if c.l <= t.sl:
                        hit = ("LOSS", t.sl, -1.0, "ضُرب الوقف")
                        break
                    if c.h >= t.tp1:
                        hit = ("WIN", t.tp1, round(abs(t.tp1 - t.entry) / max(t.risk, 1e-9), 2),
                               "أصاب الهدف الأول")
                        break
                else:
                    if c.h >= t.sl:
                        hit = ("LOSS", t.sl, -1.0, "ضُرب الوقف")
                        break
                    if c.l <= t.tp1:
                        hit = ("WIN", t.tp1, round(abs(t.entry - t.tp1) / max(t.risk, 1e-9), 2),
                               "أصاب الهدف الأول")
                        break

            if not hit:
                elapsed_min = (now - t.ts) / 60
                if elapsed_min >= t.hold_min:
                    px = after[-1].c
                    signed = (px - t.entry) if t.direction == "BUY" else (t.entry - px)
                    r = round(signed / max(t.risk, 1e-9), 2)
                    status = "WIN" if r > 0.05 else "LOSS" if r < -0.05 else "TIME"
                    label = ("انتهت المدة بربح" if r > 0.05 else
                             "انتهت المدة بخسارة" if r < -0.05 else "انتهت المدة بتعادل")
                    hit = (status if status != "TIME" else "TIME", px, r, label)
                else:
                    continue

            status, px, r, why = hit
            t.status = status
            t.exit_price = round(px, 2)
            t.r_multiple = r
            t.reason = why
            t.closed_ts = now
            self.save()
            closed.append(t)
            log.info("🏁 أُغلقت %s: %s بـ %+.2fR (%s)", t.id, status, r, why)

        return closed

    # ── الإحصاءات ────────────────────────────────────────────────
    def stats(self) -> dict:
        closed = [t for t in self.trades
                  if t.status not in ("OPEN", "CANCELLED")]
        if not closed:
            return {"total": 0, "open": len([t for t in self.trades if t.status == "OPEN"]),
                    "wins": 0, "losses": 0, "win_rate": 0.0, "r_sum": 0.0,
                    "expectancy": 0.0, "best": 0.0, "worst": 0.0}
        wins = [t for t in closed if t.r_multiple > 0]
        losses = [t for t in closed if t.r_multiple < 0]
        r_sum = sum(t.r_multiple for t in closed)
        return {
            "total": len(closed),
            "open": len([t for t in self.trades if t.status == "OPEN"]),
            "wins": len(wins), "losses": len(losses),
            "win_rate": round(len(wins) / len(closed) * 100, 1),
            "r_sum": round(r_sum, 2),
            "expectancy": round(r_sum / len(closed), 3),
            "best": round(max(t.r_multiple for t in closed), 2),
            "worst": round(min(t.r_multiple for t in closed), 2),
        }

    def per_role_stats(self, role: str) -> dict:
        """أداء صفقة كل عضو — أساس تعلّمه."""
        mine = [t for t in self.trades
                if t.status != "OPEN" and role in (t.contributors or [])]
        if not mine:
            return {"trades": 0, "wins": 0, "losses": 0, "r_sum": 0.0}
        return {
            "trades": len(mine),
            "wins": len([t for t in mine if t.r_multiple > 0]),
            "losses": len([t for t in mine if t.r_multiple < 0]),
            "r_sum": round(sum(t.r_multiple for t in mine), 2),
        }

    def last_report(self, n: int = 5) -> str:
        closed = [t for t in self.trades if t.status != "OPEN"][-n:]
        if not closed:
            return "لا توجد صفقات مغلقة بعد."
        lines = []
        for t in reversed(closed):
            mark = "🟢" if t.r_multiple > 0 else "🔴" if t.r_multiple < 0 else "⚪"
            when = time.strftime("%H:%M", time.gmtime(t.ts))
            lines.append(f"{mark} {when} {t.direction} · {t.entry:,.2f} → "
                         f"{t.exit_price:,.2f} · <b>{t.r_multiple:+.2f}R</b> "
                         f"({t.reason})")
        return "\n".join(lines)

    def performance_card(self) -> str:
        s = self.stats()
        if not s["total"]:
            return ("📊 <b>سجل الأداء</b>\nلا توجد صفقات مغلقة بعد.\n"
                    f"صفقات مفتوحة الآن: {s['open']}")
        return (
            f"📊 <b>سجل أداء المكتب</b>\n"
            f"ملخّص: {s['total']} صفقة مغلقة · {s['open']} مفتوحة\n"
            f"نجاح: <b>{s['win_rate']}%</b> ({s['wins']}W / {s['losses']}L)\n"
            f"مجموع R: <b>{s['r_sum']:+.2f}R</b> · التوقّع: <b>{s['expectancy']:+.2f}R</b>/صفقة\n"
            f"أفضل: {s['best']:+.2f}R · أسوأ: {s['worst']:+.2f}R"
        )
