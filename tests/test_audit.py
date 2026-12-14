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
