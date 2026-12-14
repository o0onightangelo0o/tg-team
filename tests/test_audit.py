"""اختبارات الفحص الشامل — كل واحد يقابل عطلاً حقيقياً وُجد في المراجعة."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from orchestrator.chart import ar, text_w, _AR_RANGE  # noqa: F401
from orchestrator.evolve import DEFAULTS, Evolver
from orchestrator.strategies import BUY, SELL, WAIT, Signal, reach_consensus
from orchestrator.tracker import TradeTracker


# ══════════════════════════════════════════════════════════════════
#  ① الإجماع الموزون — تعلّم المدير يغيّر القرار فعلاً
# ══════════════════════════════════════════════════════════════════
def _sig(role: str, direction: str, conf: int = 70) -> Signal:
    s = Signal(role=role, strategy="اختبار")
    s.direction = direction
    s.confidence = conf
    s.bias = direction
    s.entry, s.sl, s.tp1, s.tp2 = 2000.0, 1998.0, 2004.0, 2006.0
    s.rr = 2.0
    s.extra["min_rr"] = 1.2
    s.reasons = ["اختبار"]
    return s


def _book(direction: str = BUY, n: int = 3) -> dict[str, Signal]:
    sigs = {f"r{i}": _sig(f"r{i}", direction) for i in range(n)}
    for i in range(n, 5):
        sigs[f"r{i}"] = _sig(f"r{i}", WAIT, 0)
    return sigs


def test_strong_weights_raise_confidence():
    sigs = _book()
    base = reach_consensus(sigs)
    strong = reach_consensus(sigs, weights={"r0": 1.3, "r1": 1.3, "r2": 1.3})
    assert base.trade and strong.trade
    assert strong.confidence > base.confidence


def test_weak_weights_block_fragile_trade():
    sigs = _book()
    weak = reach_consensus(sigs, weights={"r0": 0.7, "r1": 0.7, "r2": 0.7})
    assert weak.trade is False, "إجماع مبني على أصوات ضعيفة يجب ألا يُنتج صفقة"


def test_weights_cannot_override_explicit_opposition():
    sigs = _book()
    sigs["r3"] = _sig("r3", SELL, 40)
    c = reach_consensus(sigs, weights={"r0": 1.3, "r1": 1.3, "r2": 1.3, "r3": 0.7})
    assert c.trade is False, "المعارضة الصريحة تبقى مانعة مهما كانت الأوزان"


def test_weight_bounds_and_persistence(tmp_path: Path):
    ev = Evolver(tmp_path / "e.json")
    for _ in range(60):
        ev.record_vote("trend", "RIGHT")
    for _ in range(60):
        ev.record_vote("momentum", "WRONG")
    w = ev.weights()
    assert w["trend"] == pytest.approx(1.30)
    assert w["momentum"] == pytest.approx(0.70)
    ev2 = Evolver(tmp_path / "e.json")
    assert ev2.weights()["trend"] == pytest.approx(1.30), "الأوزان تُحفظ"


# ══════════════════════════════════════════════════════════════════
#  ② المراقب الذاتي — يُنعش ما مات
# ══════════════════════════════════════════════════════════════════
class _Dead:
    """مكوّن ميت يحاكي مجدولاً/مراقباً توقّف."""
    def __init__(self):
        self.started = 0

    def alive(self):
        return False

    async def start(self):
        self.started += 1

    async def revive(self):
        self.started += 1
        return True


class _Mgr:
    def __init__(self):
        self.stats = {"last_round": time.time()}
        self._cycle_lock = asyncio.Lock()

    async def resolve_chat_id(self):
        return ""


def test_watchdog_revives_dead_components():
    from orchestrator.config import settings
    from orchestrator.watchdog import Watchdog

    mgr = _Mgr()
    sched, out = _Dead(), _Dead()
    mgr._scheduler = sched
    mgr.outcomes = out
    dog = Watchdog(mgr, settings)
    actions = asyncio.run(dog.check())
    assert sched.started == 1 and out.started == 1
    assert any("المجدول" in a for a in actions)
    assert any("مراقب النتائج" in a for a in actions)


# ══════════════════════════════════════════════════════════════════
#  ③ منع تكديس الصفقات المتعارضة
# ══════════════════════════════════════════════════════════════════
class _Dec:
    def __init__(self, **kw):
        self.id = kw.get("id", "t")
        self.ts = kw.get("ts", time.time())
        self.timeframe = kw.get("timeframe", "5m")
        self.direction = kw.get("direction", "BUY")
        self.entry = kw.get("entry", 2000.0)
        self.sl = kw.get("sl", 1998.0)
        self.tp1 = kw.get("tp1", 2002.0)
        self.tp2 = kw.get("tp2", 2003.0)
        self.rr = 2.0
        self.confidence = 80
        self.session = "London"
        self.source = "test"
        self.votes = {}
        self.hold_min = 30


class _Snap:
    price = 2000.0
    source = "test"
    session = "London"
    atr_pips = 0.0


def test_has_open_blocks_duplicate(tmp_path: Path):
    tr = TradeTracker(tmp_path / "t.json")
    assert tr.has_open() is False
    tr.open_trade(_Dec(id="a"), _Snap(), ["trend"])
    assert tr.has_open("5m", "BUY") is True
    assert tr.has_open("5m", "SELL") is False
    assert tr.has_open("15m", "BUY") is False
    assert len(tr.open_trades()) == 1


# ══════════════════════════════════════════════════════════════════
#  ④ مفتاح التعلّم يُحترم
# ══════════════════════════════════════════════════════════════════
def test_self_evolve_switch(tmp_path: Path):
    ev = Evolver(tmp_path / "e.json")
    ev.enabled = False
    for _ in range(5):
        ev.record_outcome("trend", "LOSS", -1.0)
    assert ev.member("trend").params.SL_ATR == DEFAULTS["SL_ATR"], "معطّل = لا تعديل"
    ev.enabled = True
    for _ in range(2):
        ev.record_outcome("trend", "LOSS", -1.0)
    assert ev.member("trend").params.SL_ATR > DEFAULTS["SL_ATR"]


# ══════════════════════════════════════════════════════════════════
#  ⑤ الأوزان تتعلّم من نتيجة الصفقة
# ══════════════════════════════════════════════════════════════════
def test_accuracy_updates_weights(tmp_path: Path):
    from orchestrator.outcomes import OutcomeWatcher

    class _Evo:
        def __init__(self):
            self.calls = []

        def record_vote(self, role, outcome):
            self.calls.append((role, outcome))

    class _M:
        evolver = _Evo()

    w = OutcomeWatcher.__new__(OutcomeWatcher)
    w.manager = _M()
    rec = type("R", (), {"direction": "BUY", "status": "WIN",
                         "votes": {"trend": "BUY", "momentum": "SELL",
                                   "structure": "WAIT"}})()
    w._learn_accuracy(rec)
    calls = dict(w.manager.evolver.calls)
    assert calls["trend"] == "RIGHT"
    assert calls["momentum"] == "WRONG"
    assert "structure" not in calls, "الامتناع لا يُحاسب"


# ══════════════════════════════════════════════════════════════════
#  ⑥ الشارت: تشكيل واحد + أرقام لا تُقلب
# ══════════════════════════════════════════════════════════════════
def test_arabic_shaping_preserves_numbers():
    import orchestrator.chart as C
    raqm = C._RAQM
    try:
        C._RAQM = False                      # مسار السيرفرات بلا RAQM
        out = C.ar("هدف2 3,692.49")
        assert "3,692.49" in out, "الأرقام لا تُقلب"
        assert "692" in out and "49" in out
        # العربية موصولة (أشكال عرض FE70–FEFF) لا حروفاً مفكّكة
        assert any("\uFE70" <= ch <= "\uFEFF" for ch in out), "يجب وصل الحروف"
    finally:
        C._RAQM = raqm


def test_arabic_shaping_noop_with_raqm():
    import orchestrator.chart as C
    if not C._RAQM:
        pytest.skip("RAQM غير متوفر في هذه البيئة")
    assert C.ar("هدف1 3,689") == "هدف1 3,689", "مع RAQM لا تشكيل يدوي"


def test_chart_renders_with_and_without_raqm():
    from orchestrator.chart import Candle, render_chart
    import orchestrator.chart as C
    t0 = int(time.time()) - 100 * 60
    candles = [Candle(t=t0 + i * 60, o=2000 + i, h=2002 + i, l=1998 + i,
                      c=2001 + i, v=10) for i in range(80)]
    trade = {"entry": 2080.0, "sl": 2075.0, "tp1": 2085.0, "tp2": 2090.0,
             "direction": "BUY"}
    raqm = C._RAQM
    try:
        for flag in (True, False):
            C._RAQM = flag
            png = render_chart(candles, timeframe="5m", source="اختبار",
                               zones={"supply": [2075.0], "demand": [2065.0],
                                      "vwap": 2070.0},
                               title_ar="صفقة اختبار", price=2080.0, trade=trade)
            assert png[:4] == b"\x89PNG" and len(png) > 10_000
    finally:
        C._RAQM = raqm


# ══════════════════════════════════════════════════════════════════
#  ⑦ العطل الأخطر: «ربح وهمي» لصفقة لم تقترب من هدفها
#     السبب: المستويات تُحسب قبل نقاش يستغرق ٥.٥ دقيقة ⇒ «دخول» قديم،
#     فإذا تحرّك السعر فوق الهدف أثناء النقاش أُعلن Victory فوراً.
# ══════════════════════════════════════════════════════════════════
class _Dec2:
    def __init__(self, entry, sl, tp1, ts=None, direction="BUY"):
        self.id = "d"
        self.ts = ts if ts is not None else time.time()
        self.timeframe = "5m"
        self.direction = direction
        self.entry, self.sl, self.tp1, self.tp2 = entry, sl, tp1, tp1
        self.rr = 1.5
        self.confidence = 80
        self.session = "London"
        self.source = "t"
        self.votes = {}
        self.hold_min = 30


def test_open_refuses_trade_whose_target_already_hit(tmp_path):
    """الحارس الثالث: لا تُفتح صفقة هدفها خلف السعر الحقيقي."""
    tr = TradeTracker(tmp_path / "t.json")
    # نُشر على 3670 وهدفه 3673، والسعر الحقيقي عند الفتح 3676 (تجاوز الهدف)
    rec = tr.open_trade(_Dec2(3670, 3667, 3673), _Snap(), ["trend"], live_price=3676)
    assert rec is None, "يجب رفض الصفقة — الفرصة ذهبت"
    assert tr.trades == []


def test_open_refuses_sell_when_target_already_hit(tmp_path):
    tr = TradeTracker(tmp_path / "t.json")
    rec = tr.open_trade(_Dec2(3670, 3673, 3667, direction="SELL"), _Snap(),
                        ["trend"], live_price=3660)
    assert rec is None


def test_open_accepts_when_price_is_between_levels(tmp_path):
    tr = TradeTracker(tmp_path / "t.json")
    rec = tr.open_trade(_Dec2(3670, 3667, 3673), _Snap(), ["trend"], live_price=3671)
    assert rec is not None and rec.status == "OPEN"


def test_first_scan_cancels_fake_win(tmp_path):
    """الحارس الثاني: الفحص الأول لا يحتسب إصابة حدثت قبل الميلاد."""
    from orchestrator.chart import Candle
    tr = TradeTracker(tmp_path / "t.json")
    now = time.time()
    rec = tr.open_trade(_Dec2(3670, 3667, 3673, ts=now - 30), _Snap(),
                        ["trend"], live_price=3670)
    rec.open_price = 3676.0        # السعر لحظة الفتح كان فوق الهدف
    closed = tr.scan([Candle(int(now - 20), 3675, 3677, 3674, 3676, 1)],
                     now=now, live_price=3676)
    assert closed and closed[0].status == "CANCELLED"
    assert closed[0].r_multiple == 0.0, "لا ربح وهمي"
    assert tr.stats()["total"] == 0, "الملغاة لا تدخل الإحصاءات"


def test_legit_fast_win_is_kept(tmp_path):
    """الربح الحقيقي بعد الفتح يبقى ربحاً — الحارس لا يقتل الصفقات الرابحة."""
    from orchestrator.chart import Candle
    tr = TradeTracker(tmp_path / "t.json")
    now = time.time()
    assert tr.open_trade(_Dec2(3670, 3667, 3673, ts=now - 40), _Snap(),
                         ["trend"], live_price=3670)   # فُتحت عند 3670 فعلاً
    closed = tr.scan([Candle(int(now - 20), 3670, 3674, 3669, 3673, 1)],
                     now=now, live_price=3673)        # ثم بلغت الهدف بعده
    assert closed and closed[0].status == "WIN"
    assert closed[0].r_multiple == pytest.approx(1.0)


class _MM:
    """مدير مصغّر لاختبار إعادة التثبيت على السعر اللحظي."""
    def __init__(self, px):
        self._px = px
        self._last_price = 0.0

    async def live_price(self):
        return self._px


def _cons(direction="BUY"):
    from orchestrator.strategies import Consensus
    if direction == "BUY":
        return Consensus(direction="BUY", trade=True, votes={}, agree=["trend"],
                         oppose=[], abstain=[], confidence=80, entry=3670.0,
                         sl=3667.0, tp1=3673.0, tp2=3675.0, rr=1.67, reason="إجماع")
    return Consensus(direction="SELL", trade=True, votes={}, agree=["trend"],
                     oppose=[], abstain=[], confidence=80, entry=3670.0,
                     sl=3673.0, tp1=3667.0, tp2=3665.0, rr=1.67, reason="إجماع")


def test_reanchor_cancels_when_price_passed_target():
    from orchestrator.manager import Manager
    c = _cons("BUY")
    out, _ref, note = asyncio.run(Manager._reanchor(_MM(3676.0), c))
    assert out.trade is False and "أُلغيت" in note


def test_reanchor_cancels_when_stop_broken():
    from orchestrator.manager import Manager
    out, _ref, note = asyncio.run(Manager._reanchor(_MM(3666.0), _cons("BUY")))
    assert out.trade is False


def test_reanchor_shifts_levels_keeping_rr():
    from orchestrator.manager import Manager
    c = _cons("BUY")
    before_risk = c.entry - c.sl
    before_rr = c.rr
    out, _ref, note = asyncio.run(Manager._reanchor(_MM(3671.5), c))
    assert out.trade and out.entry == pytest.approx(3671.5)
    assert (out.entry - out.sl) == pytest.approx(before_risk), "المخاطرة محفوظة"
    assert out.rr == pytest.approx(before_rr), "R:R محفوظ"
    assert abs(out.tp1 - out.entry) == pytest.approx(3.0), "المسافة للهدف محفوظة"


def test_reanchor_sell_passed_target_cancelled():
    from orchestrator.manager import Manager
    out, _ref, note = asyncio.run(Manager._reanchor(_MM(3664.0), _cons("SELL")))
    assert out.trade is False


# ══════════════════════════════════════════════════════════════════
#  ⑧ منقّي HTML — كان يرفض «< س >» فيُفقد رسائل المحللين
# ══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("raw,expect", [
    ("نص <b>عريض</b>", "نص <b>عريض</b>"),
    ("نص < س > ص", "نص &lt; س > ص"),
    ("a < b", "a &lt; b"),
    ("<i>مائل</i> و <code>x</code>", "<i>مائل</i> و <code>x</code>"),
    ("A & B", "A &amp; B"),
    ("&amp; سليم", "&amp; سليم"),
    ("</b>شارد", "شارد"),
])
def test_sanitize_html_whitelist(raw, expect):
    from orchestrator.telegram_client import sanitize_html
    assert sanitize_html(raw) == expect


def test_sanitize_html_closes_open_tags():
    from orchestrator.telegram_client import sanitize_html
    out = sanitize_html("<b>بلا إغلاق")
    assert out.endswith("</b>")


def test_sanitize_html_strips_unknown_tags():
    from orchestrator.telegram_client import sanitize_html
    out = sanitize_html("<script>سيء</script>")
    assert "<script" not in out and "&lt;script" in out
