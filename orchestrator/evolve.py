"""
التعلّم الذاتي المتمرد — كل عضو يطوّر نفسه بنفسه، داخل حدوده وبعده.

الفكرة: لكل عضو **مساحة قرار خاصة** (معاملاته الرقمية) + **ذاكرة دروس** يستنتجها
بنفسه من نتائج صفقاته. لا أحد يعطيه الإجابة: هو يحلّل، يستنتج، ويعدّل معاملاته،
ثم يقيس أثر تعديله ويصحّح مساره (حلقة تعلّم حقيقية بلا إشراف).

ما يستطيع كل عضو تعديله (مساحته):
  • SL_ATR      : مضاعف وقف الخسارة على ATR (0.30 – 1.20)
  • TP1_R / TP2_R: أهدافه كنسبة من المخاطرة (R)
  • MIN_RR      : أدنى عائد/خطر يقبله (1.0 – 2.5)
  • MAX_HOLD_MIN: أقصى مدة حمل (10 – 60 دقيقة)

قواعد التمرد المحسوبة (حماية من الانزلاق):
  1. كل تعديل يُقاس: يُسجَّل «قبل/بعد» ويُقارن بعد الصفقات التالية، ويُلغى آلياً
     إذا ساءت النتيجة (انحدار).
  2. سقف خطوة: لا يتغيّر أي معامل أكثر من 25% في مرة واحدة.
  3. حدود صلبة: لا يخرج أي معامل عن نطاقه أبداً.
  4. المدير يملك حق النقض على أي تعديل يخفض الأداء الكلي.

كل درس مكتوب بالعربية ومبني على أرقام فعلية — لا كلام عام.
"""
from __future__ import annotations

import json
import logging
import math
import pathlib
import time
from dataclasses import asdict, dataclass, field

log = logging.getLogger("evolve")

STATE_DIR = pathlib.Path("state")
STATE_DIR.mkdir(exist_ok=True)

# ══════════════════════════════════════════════════════════════════
#  حدود كل معامل (لا يُخترق أبداً)
# ══════════════════════════════════════════════════════════════════
BOUNDS: dict[str, tuple[float, float]] = {
    "SL_ATR": (0.30, 1.20),
    "TP1_R": (0.60, 2.00),
    "TP2_R": (1.00, 3.50),
    "MIN_RR": (1.00, 2.50),
    "MAX_HOLD_MIN": (10.0, 60.0),
}

DEFAULTS: dict[str, float] = {
    "SL_ATR": 0.60, "TP1_R": 1.00, "TP2_R": 1.60,
    "MIN_RR": 1.20, "MAX_HOLD_MIN": 30.0,
}

MIN_TRADES_TO_LEARN = 3      # لا تعديل قبل 3 نتائج حقيقية
MAX_STEP = 0.25              # أقصى تغيير نسبي في مرة واحدة
ROLLBACK_AFTER = 4           # صفقات كافية للحكم على تعديل


@dataclass
class Params:
    """معاملات عضو واحد — نسخة قابلة للتعديل (ليست ثابتة)."""
    SL_ATR: float = DEFAULTS["SL_ATR"]
    TP1_R: float = DEFAULTS["TP1_R"]
    TP2_R: float = DEFAULTS["TP2_R"]
    MIN_RR: float = DEFAULTS["MIN_RR"]
    MAX_HOLD_MIN: float = DEFAULTS["MAX_HOLD_MIN"]

    def clamp(self) -> "Params":
        for k, (lo, hi) in BOUNDS.items():
            v = float(getattr(self, k))
            if math.isnan(v):
                v = DEFAULTS[k]
            setattr(self, k, round(min(hi, max(lo, v)), 4))
        return self

    def dict(self) -> dict[str, float]:
        return {k: round(float(getattr(self, k)), 4) for k in BOUNDS}

    @classmethod
    def from_dict(cls, d: dict | None) -> "Params":
        p = cls()
        if d:
            for k in BOUNDS:
                if k in d:
                    try:
                        setattr(p, k, float(d[k]))
                    except (TypeError, ValueError):
                        pass
        return p.clamp()


@dataclass
class Lesson:
    ts: float
    role: str
    text: str                 # الدرس بالعربية
    metric: str               # الرقم الذي بُني عليه
    change: dict = field(default_factory=dict)   # {param: [قبل, بعد]}
    review_after: int = 0
    verified: str = ""        # "" | "أثبت نفسه" | "أُلغي (انحدار)"

    def line(self) -> str:
        return f"• {self.text}"


@dataclass
class MemberState:
    """ذاكرة تعلّم عضو واحد — تُحفظ على القرص."""
    role: str
    params: Params = field(default_factory=Params)
    trades: int = 0
    wins: int = 0
    losses: int = 0
    breakeven: int = 0
    r_sum: float = 0.0
    lessons: list[Lesson] = field(default_factory=list)
    pending: list[Lesson] = field(default_factory=list)
    version: int = 1
    last_learn: float = 0.0
    blocked: list = field(default_factory=list)   # اتجاهات فشلت (لا تُعاد)
    weights: dict = field(default_factory=dict)   # تعلّم المدير: وزن كل محلل
    history: list[dict] = field(default_factory=list)   # سجل التعديلات

    # ── مقاييس ────────────────────────────────────────────────────
    @property
    def win_rate(self) -> float:
        decided = self.wins + self.losses
        return (self.wins / decided * 100) if decided else 0.0

    @property
    def expectancy(self) -> float:
        """متوسط الربح/الخسارة لكل صفقة بوحدة R — المقياس الأهم."""
        return (self.r_sum / self.trades) if self.trades else 0.0

    def score(self) -> float:
        """درجة مركّبة: التوقّع (وزن 70%) + نسبة النجاح (وزن 30%)."""
        return round(self.expectancy * 70 + (self.win_rate / 100 - 0.5) * 60, 3)


# ══════════════════════════════════════════════════════════════════
#  محرّك التطوّر
# ══════════════════════════════════════════════════════════════════
class Evolver:
    """يدير مساحة القرار وذاكرة الدروس لكل عضو — ويستنتج التعديلات بنفسه."""

    def __init__(self, path: pathlib.Path | None = None):
        self.path = path or (STATE_DIR / "evolution.json")
        self.members: dict[str, MemberState] = {}
        self.store = None            # إن وُجد: الحالة تُحفظ هناك فتبقى بعد إعادة التشغيل
        self.enabled = True          # SELF_EVOLVE=false يوقف التعديل الذاتي
        self.load()

    # ── الحفظ والتحميل ────────────────────────────────────────────
    def load(self) -> None:
        """يقرأ الحالة من القرص — بمسار واحد مشترك مع load_payload
        (كان هناك نسختان: إحداهما تُسقط الأوزان، فتُفقد عند إعادة التشغيل)."""
        if not self.path.exists():
            return
        try:
            self.load_payload(json.loads(self.path.read_text()))
            log.info("🧠 حُمّلت ذاكرة التعلّم: %s", ", ".join(self.members))
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر تحميل ذاكرة التعلّم (%s) — بداية جديدة", str(exc)[:90])

    def save(self) -> None:
        data = self.to_payload()
        try:
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر حفظ ذاكرة التعلّم: %s", str(exc)[:90])
        # حفظ دائم: القرص يُمحى مع كل إعادة تشغيل (GitHub Actions)
        if self.store is not None:
            try:
                self.store.schedule_state("evolution", data)
            except Exception as exc:  # noqa: BLE001
                log.warning("تعذّر جدولة حفظ الذاكرة: %s", str(exc)[:90])

    async def restore(self) -> None:
        """يسترجع الذاكرة من المخزن الدائم عند الإقلاع (يسبق الملف المحلي)."""
        if self.store is None:
            return
        try:
            data = await self.store.load_state("evolution")
        except Exception as exc:  # noqa: BLE001
            log.warning("تعذّر استرجاع الذاكرة: %s", str(exc)[:90])
            return
        if data:
            self.load_payload(data)
            log.info("♻️ استُرعت ذاكرة التعلّم من المخزن الدائم: %s",
                     ", ".join(f"{r}({m.trades})" for r, m in self.members.items()))

    # ── تفريغ/استرجاع كامل (للحفظ في Redis أو أي مخزن) ────────────
    def to_payload(self) -> dict:
        return {
            role: {
                "params": m.params.dict(), "trades": m.trades, "wins": m.wins,
                "losses": m.losses, "breakeven": m.breakeven, "r_sum": round(m.r_sum, 3),
                "version": m.version, "last_learn": m.last_learn,
                "blocked": m.blocked,
                "weights": m.weights,
                "lessons": [asdict(x) for x in m.lessons[-20:]],
                "pending": [asdict(x) for x in m.pending[-5:]],
                "history": m.history[-40:],
            }
            for role, m in self.members.items()
        }

    def load_payload(self, data: dict) -> None:
        """يحلّل قاموس الحالة كما يُقرأ من القرص أو من مخزن دائم."""
        if not isinstance(data, dict):
            return
        for role, m in data.items():
            st = MemberState(role=role,
                             params=Params.from_dict(m.get("params")))
            for k in ("trades", "wins", "losses", "breakeven", "r_sum",
                      "version", "last_learn"):
                setattr(st, k, m.get(k, getattr(st, k)))
            st.lessons = [Lesson(**x) for x in m.get("lessons", [])]
            st.pending = [Lesson(**x) for x in m.get("pending", [])]
            st.blocked = list(m.get("blocked", []))
            st.weights = dict(m.get("weights", {}))
            st.history = m.get("history", [])
            self.members[role] = st

    # ── الوصول ───────────────────────────────────────────────────
    def member(self, role: str) -> MemberState:
        if role not in self.members:
            self.members[role] = MemberState(role=role)
        return self.members[role]

    def params_for(self, role: str) -> Params:
        return self.member(role).params

    # ══════════════════════════════════════════════════════════════
    #  التعلّم: يُستدعى بعد إغلاق كل صفقة
    # ══════════════════════════════════════════════════════════════
    def record_outcome(self, role: str, result: str, r_multiple: float,
                       entry_ctx: dict | None = None) -> list[str]:
        """
        يسجّل نتيجة صفقة عضو ثم يحاول التعلّم منها.
        يعيد قائمة الدروس المُستنتجة (نصوص عربية).
        """
        m = self.member(role)
        m.trades += 1
        if result == "WIN":
            m.wins += 1
        elif result == "LOSS":
            m.losses += 1
        elif result == "BREAKEVEN":
            m.breakeven += 1
        m.r_sum += float(r_multiple or 0.0)

        learned: list[str] = []

        # ① قياس التعديلات المعلّقة: هل أثبتت نفسها؟
        for lesson in list(m.pending):
            lesson.review_after -= 1
            if lesson.review_after <= 0:
                improved = m.expectancy > 0
                if improved:
                    lesson.verified = "أثبت نفسه"
                    m.lessons.append(lesson)
                    learned.append(f"✅ تعديل سابق أثبت نفسه: {lesson.text}")
                else:
                    lesson.verified = "أُلغي (انحدار)"
                    for param, (before, _after) in lesson.change.items():
                        setattr(m.params, param, before)
                        if param not in m.blocked:
                            m.blocked.append(param)
                    m.blocked = m.blocked[-6:]
                    m.params.clamp()
                    m.lessons.append(lesson)
                    learned.append(f"↩️ تراجُع: أعدتُ «{lesson.text}» إلى قيمته السابقة.")
                m.pending.remove(lesson)

        # ② استنتاج جديد بعد توفر بيانات كافية (ويُحترم مفتاح SELF_EVOLVE)
        if self.enabled and m.trades >= MIN_TRADES_TO_LEARN and not m.pending:
            new_lesson = self._infer(m, entry_ctx or {})
            if new_lesson:
                # الدرس يُحفظ فوراً في الذاكرة (حتى لو أُلغي لاحقاً بعد القياس)
                m.lessons.append(new_lesson)
                learned.append(f"🧠 {new_lesson.text}")

        if learned:
            m.version += 1
            m.last_learn = time.time()
            m.history.append({"ts": time.time(), "v": m.version,
                              "params": m.params.dict(),
                              "learned": learned})
        self.save()
        return learned

    # ══════════════════════════════════════════════════════════════
    #  استنتاج التعديل — منطق رياضي مبني على النتائج الفعلية
    # ══════════════════════════════════════════════════════════════
    def _infer(self, m: MemberState, ctx: dict) -> Lesson | None:
        wr, exp = m.win_rate, m.expectancy
        p = m.params

        # (أ) وقف قريب جداً ⇒ يضربه التذبذب ⇒ وسّعه
        if wr < 45 and exp < 0 and "SL_ATR" not in m.blocked:
            new = min(BOUNDS["SL_ATR"][1], p.SL_ATR * (1 + MAX_STEP))
            if new > p.SL_ATR + 0.01:
                lesson = Lesson(
                    ts=time.time(), role=m.role,
                    text=(f"وقف الخسارة يضرب قبل الحركة: نسبة نجاحي {wr:.0f}% "
                          f"وتوقّعي {exp:+.2f}R. وسّعت الوقف من "
                          f"{p.SL_ATR:.2f} إلى {new:.2f}×ATR لأمنح الصفقة مساحة تنفّس."),
                    metric=f"WR {wr:.0f}% · E {exp:+.2f}R",
                    change={"SL_ATR": [p.SL_ATR, new]},
                    review_after=ROLLBACK_AFTER)
                p.SL_ATR = new
                p.clamp()
                m.pending.append(lesson)
                return lesson

        # (ب) نسبة نجاح عالية لكن الأهداف بعيدة ⇒ قرّب الهدف الأول
        if wr >= 60 and exp < 0.15 and "TP1_R" not in m.blocked:
            new1 = max(BOUNDS["TP1_R"][0], p.TP1_R * (1 - MAX_STEP))
            new2 = max(BOUNDS["TP2_R"][0], p.TP2_R * (1 - MAX_STEP))
            lesson = Lesson(
                ts=time.time(), role=m.role,
                text=(f"أصيب الاتجاه لكن الهدف يهرب: نجاح {wr:.0f}% مع توقّع ضعيف "
                      f"{exp:+.2f}R. قرّبت الهدف الأول من {p.TP1_R:.2f}R إلى "
                      f"{new1:.2f}R لأقبض الربح قبل الانعكاس."),
                metric=f"WR {wr:.0f}% · E {exp:+.2f}R",
                change={"TP1_R": [p.TP1_R, new1], "TP2_R": [p.TP2_R, new2]},
                review_after=ROLLBACK_AFTER)
            p.TP1_R, p.TP2_R = new1, new2
            p.clamp()
            m.pending.append(lesson)
            return lesson

        # (ج) توقّع موجب ونسبة نجاح ضعيفة ⇒ كن أكثر انتقاءً
        if exp > 0.2 and wr < 50 and "MIN_RR" not in m.blocked:
            new = min(BOUNDS["MIN_RR"][1], p.MIN_RR * (1 + MAX_STEP))
            lesson = Lesson(
                ts=time.time(), role=m.role,
                text=(f"أربح حين أخسر أكثر: توقّعي {exp:+.2f}R مقابل نجاح {wr:.0f}%. "
                      f"رفعت أدنى عائد/خطر من {p.MIN_RR:.2f} إلى {new:.2f} "
                      f"لأدخل فقط عندما تستحق الصفقة."),
                metric=f"E {exp:+.2f}R · WR {wr:.0f}%",
                change={"MIN_RR": [p.MIN_RR, new]},
                review_after=ROLLBACK_AFTER)
            p.MIN_RR = new
            p.clamp()
            m.pending.append(lesson)
            return lesson

        # (د) كل شيء جيد ⇒ وسّع الأهداف تدريجياً (طمع محسوب)
        if exp > 0.35 and wr >= 50 and "TP2_R" not in m.blocked:
            new = min(BOUNDS["TP2_R"][1], p.TP2_R * (1 + MAX_STEP))
            if new > p.TP2_R + 0.01:
                lesson = Lesson(
                    ts=time.time(), role=m.role,
                    text=(f"أدائي مستقر (توقّع {exp:+.2f}R · نجاح {wr:.0f}%) — "
                          f"أتجرّأ: مدّدت الهدف الثاني إلى {new:.2f}R لألتقط "
                          f"الحركات الأكبر."),
                    metric=f"E {exp:+.2f}R · WR {wr:.0f}%",
                    change={"TP2_R": [p.TP2_R, new]},
                    review_after=ROLLBACK_AFTER)
                p.TP2_R = new
                p.clamp()
                m.pending.append(lesson)
                return lesson

        return None

    # ══════════════════════════════════════════════════════════════
    #  تعلّم المدير من دقّة المحللين (وزن الإجماع)
    # ══════════════════════════════════════════════════════════════
    WEIGHT_RANGE = (0.70, 1.30)

    def record_vote(self, role: str, outcome: str) -> None:
        """
        يسجّل هل كان تصويت المحلل صحيحاً، ويعدّل وزنه في الإجماع.
        الوزن يتحرك ±0.04 لكل نتيجة ناجحة/فاشلة — فتصبح الأصوات المُثبتة
        أثقل من الأصوات المُخمّنة، بلا طرد أحد من الفريق.
        """
        if role == "manager" or not self.enabled:
            return
        mgr = self.member("manager")
        w = float(mgr.weights.get(role, 1.0))
        if outcome == "RIGHT":
            w += 0.04
        elif outcome == "WRONG":
            w -= 0.05
        lo, hi = self.WEIGHT_RANGE
        mgr.weights[role] = round(max(lo, min(hi, w)), 3)
        self.save()

    def weights(self) -> dict:
        """أوزان الإجماع الحالية (1.0 = محايد)."""
        stored = self.member("manager").weights
        return {r: round(float(stored.get(r, 1.0)), 3)
                for r in ("structure", "liquidity", "trend", "momentum",
                          "volatility")}

    def weights_line(self) -> str:
        ws = self.weights()
        return " · ".join(f"{r} {w:.2f}" for r, w in ws.items())

    # ══════════════════════════════════════════════════════════════
    #  تقارير
    # ══════════════════════════════════════════════════════════════
    def summary(self, role: str) -> str:
        m = self.member(role)
        if not m.trades:
            return "لم تُغلق لي صفقة بعد — لا أستطيع التعلّم من لا شيء."
        p = m.params
        head = (f"🧠 <b>ذاكرة {role}</b> · إصدار {m.version}\n"
                f"صفقات {m.trades} · نجاح {m.win_rate:.0f}% · "
                f"توقّع {m.expectancy:+.2f}R\n"
                f"معاملاتي: وقف {p.SL_ATR:.2f}×ATR · هدف1 {p.TP1_R:.2f}R · "
                f"هدف2 {p.TP2_R:.2f}R · أدنى R:R {p.MIN_RR:.2f}")
        if m.lessons:
            head += "\n\n<b>دروسي:</b>\n" + "\n".join(x.line() for x in m.lessons[-4:])
        if m.pending:
            head += ("\n\n<b>قيد التجربة:</b>\n"
                     + "\n".join(x.line() for x in m.pending))
        return head

    def all_summary(self) -> str:
        rows = []
        for role, m in sorted(self.members.items()):
            if not m.trades:
                continue
            rows.append(f"{role}: {m.trades} صفقة · نجاح {m.win_rate:.0f}% · "
                        f"توقّع {m.expectancy:+.2f}R · إصدار {m.version}")
        return "\n".join(rows) if rows else "لا توجد نتائج بعد — التعلّم يبدأ بعد أول صفقة."
