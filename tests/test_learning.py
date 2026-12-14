"""اختبارات التتبّع والتعلّم الذاتي — Gold Scalping Desk.

تغطي:
  ① Tracker.scan: WIN / LOSS / TIME + قاعدة «الوقف أولاً»
  ② Evolver._infer: الفروع الأربعة + الحدود + التراجع
  ③ استمرار الحالة على القرص
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from orchestrator.chart import Candle
from orchestrator.evolve import BOUNDS, DEFAULTS, MAX_STEP, Evolver, Params
from orchestrator.tracker import TradeRecord, TradeTracker


# ══════════════════════════════════════════════════════════════════
#  Tracker
# ══════════════════════════════════════════════════════════════════
class _Snap:
    """بديل مبسّط عن MarketSnapshot."""
    def __init__(self, price=2000.0):
        self.price = price
        self.source = "test"
        self.session = "London"
        self.atr_pips = 0.0


class _Decision:
    def __init__(self, **kw):
        self.id = kw.get("id", "t1")
        self.ts = kw.get("ts", time.time() - 120)
        self.timeframe = "5m"
        self.price = kw.get("price", 2000.0)
        self.source = "test"
        self.direction = kw.get("direction", "BUY")
        self.trade = True
        self.entry = self.price
        self.sl = kw["sl"]
        self.tp1 = kw["tp1"]
        self.tp2 = kw.get("tp2", kw["tp1"])
        self.rr = 2.0
        self.confidence = 80
        self.reason = "اختبار"
        self.session = "London"
        self.votes = {}
        self.hold_min = kw.get("hold_min", 30)


def _c(t, o, h, l, c):
    return Candle(t=int(t), o=o, h=h, l=l, c=c, v=1.0)


@pytest.fixture()
def tracker(tmp_path: Path) -> TradeTracker:
    return TradeTracker(tmp_path / "trades.json")


def test_scan_win_when_tp1_hit(tracker):
    d = _Decision(price=2000.0, sl=1998.0, tp1=2002.0)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    now = time.time()
    closed = tracker.scan([_c(now - 60, 2000, 2002.5, 1999.5, 2002.2)])
    assert len(closed) == 1
    assert closed[0].status == "WIN"
    assert closed[0].r_multiple == pytest.approx(1.0)


def test_scan_loss_when_sl_hit(tracker):
    d = _Decision(price=2000.0, sl=1998.0, tp1=2002.0)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    now = time.time()
    closed = tracker.scan([_c(now - 60, 2000, 2000.2, 1997.5, 1997.8)])
    assert closed[0].status == "LOSS"
    assert closed[0].r_multiple == pytest.approx(-1.0)


def test_sell_direction_inverts_targets(tracker):
    d = _Decision(price=2000.0, sl=2002.0, tp1=1998.0, direction="SELL")
    tracker.open_trade(d, _Snap(2000.0), ["structure"])
    now = time.time()
    closed = tracker.scan([_c(now - 60, 2000, 2000.5, 1997.6, 1998.0)])
    assert closed[0].status == "WIN"


def test_stop_checked_before_target(tracker):
    """شمعة واحدة لمست الوقف والهدف معاً ⇒ تُحسب خسارة (أسوأ حالة)."""
    d = _Decision(price=2000.0, sl=1998.0, tp1=2002.0)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    now = time.time()
    closed = tracker.scan([_c(now - 60, 2000, 2002.5, 1997.5, 2001.0)])
    assert closed[0].status == "LOSS", "الوقف يُفحص قبل الهدف — لا تفاؤل"


def test_timeout_closes_at_market(tracker):
    d = _Decision(price=2000.0, sl=1990.0, tp1=2020.0, hold_min=30)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    rec = tracker.trades[0]
    now = time.time()
    rec.ts = now - 60 * 60                  # صفقة عمرها ساعة، لم تلمس وقفاً ولا هدفاً
    closed = tracker.scan([_c(now - 30, 2000, 2000.5, 1999.5, 2000.2)])
    assert closed[0].status == "TIME", "انتهت المدة بلا وقف ولا هدف ⇒ إغلاق بالسوق"
    assert closed[0].r_multiple == pytest.approx(0.02, abs=0.05)


def test_stats_and_open_count(tracker):
    tracker.open_trade(_Decision(id="a", price=2000, sl=1998, tp1=2002), _Snap(), ["trend"])
    tracker.open_trade(_Decision(id="b", price=2000, sl=1998, tp1=2002), _Snap(), ["trend"])
    s = tracker.stats()
    assert s["total"] == 0 and s["open"] == 2, "المفتوحة لا تُحسب منجزة"


def test_records_persist(tmp_path):
    path = tmp_path / "trades.json"
    t1 = TradeTracker(path)
    t1.open_trade(_Decision(id="x", price=2000, sl=1998, tp1=2002), _Snap(), ["trend"])
    t2 = TradeTracker(path)
    assert len(t2.trades) == 1 and t2.trades[0].id == "x"


# ══════════════════════════════════════════════════════════════════
#  Evolver
# ══════════════════════════════════════════════════════════════════
@pytest.fixture()
def evolver(tmp_path: Path) -> Evolver:
    return Evolver(tmp_path / "evolution.json")


def _feed(ev: Evolver, role: str, results: list[tuple[str, float]]):
    out = []
    for res, r in results:
        out.append(ev.record_outcome(role, res, r))
    return out


def test_params_clamp_respects_bounds():
    p = Params(SL_ATR=99.0, TP1_R=-5.0, MIN_RR=0.1, MAX_HOLD_MIN=9999)
    p.clamp()
    assert BOUNDS["SL_ATR"][0] <= p.SL_ATR <= BOUNDS["SL_ATR"][1]
    assert p.TP1_R == BOUNDS["TP1_R"][0]
    assert p.MAX_HOLD_MIN == BOUNDS["MAX_HOLD_MIN"][1]


def test_no_learning_before_min_trades(evolver):
    learned = _feed(evolver, "trend", [("LOSS", -1.0), ("LOSS", -1.0)])
    assert all(x == [] for x in learned), "لا تعديل قبل ٣ صفقات"
    assert evolver.member("trend").params.dict() == DEFAULTS


def test_branch_a_low_winrate_widens_sl(evolver):
    _feed(evolver, "sl_wide", [("LOSS", -1.0)] * 3)
    evolver.record_outcome("sl_wide", "LOSS", -1.0)
    m = evolver.member("sl_wide")
    assert m.params.SL_ATR > DEFAULTS['SL_ATR'] and m.params.SL_ATR <= DEFAULTS['SL_ATR'] + MAX_STEP + 1e-9
    # التعديل يُسجّل درساً وينتظر القياس
    assert len(m.pending) == 1 and m.lessons


def test_branch_b_high_winrate_weak_edge_tightens_targets(evolver):
    _feed(evolver, "tp_tight", [("WIN", 0.05)] * 3)
    evolver.record_outcome("tp_tight", "WIN", 0.05)
    m = evolver.member("tp_tight")
    assert m.params.TP1_R < DEFAULTS['TP1_R']
    assert m.params.TP2_R < DEFAULTS['TP2_R']


def test_branch_c_positive_edge_low_winrate_raises_min_rr(evolver):
    # ربح كبير نادر مقابل خسائر صغيرة ⇒ توقّع موجب ونجاح < 50%
    _feed(evolver, "rr_up", [("WIN", 5.0), ("LOSS", -1.0), ("LOSS", -1.0), ("LOSS", -1.0)])
    m = evolver.member("rr_up")
    assert m.expectancy > 0.2 and m.win_rate < 50
    assert m.params.MIN_RR > DEFAULTS['MIN_RR']


def test_branch_d_strong_edge_extends_tp2(evolver):
    _feed(evolver, "tp_wide", [("WIN", 1.0)] * 4)
    evolver.record_outcome("tp_wide", "WIN", 1.0)
    m = evolver.member("tp_wide")
    assert m.expectancy > 0.35 and m.win_rate >= 50
    assert m.params.TP2_R > DEFAULTS['TP2_R']


def test_rollback_when_expectancy_stays_negative(evolver):
    _feed(evolver, "roll", [("LOSS", -1.0)] * 3)
    evolver.record_outcome("roll", "LOSS", -1.0)          # يولّد تعديلاً معلّقاً
    m = evolver.member("roll")
    changed = m.params.SL_ATR
    assert changed > DEFAULTS['SL_ATR']
    for _ in range(4):
        evolver.record_outcome("roll", "LOSS", -1.0)      # مراجعة بعد ٤ صفقات
    assert m.params.SL_ATR == pytest.approx(DEFAULTS['SL_ATR']), "يجب التراجع عند الفشل"
    assert any(x.verified == "أُلغي (انحدار)" for x in m.lessons)
    assert "SL_ATR" in m.blocked, "الاتجاه الذي فشل يُحجب — لا تكرار لنفس الخطأ"


def test_no_oscillation_after_rollback(evolver):
    _feed(evolver, "osc", [("LOSS", -1.0)] * 3)
    evolver.record_outcome("osc", "LOSS", -1.0)
    for _ in range(12):
        evolver.record_outcome("osc", "LOSS", -1.0)
    m = evolver.member("osc")
    assert m.params.SL_ATR == pytest.approx(DEFAULTS["SL_ATR"]), "لا يتذبذب بين قيمتين"
    assert "SL_ATR" in m.blocked


def test_version_and_history_grow(evolver):
    _feed(evolver, "v", [("LOSS", -1.0)] * 3)
    evolver.record_outcome("v", "LOSS", -1.0)
    m = evolver.member("v")
    assert m.version >= 2 and m.history


def test_state_survives_reload(tmp_path):
    path = tmp_path / "evolution.json"
    e1 = Evolver(path)
    _feed(e1, "persist", [("LOSS", -1.0)] * 3)
    e1.record_outcome("persist", "LOSS", -1.0)
    e2 = Evolver(path)
    assert e2.member("persist").trades == 4
    assert e2.member("persist").params.SL_ATR > DEFAULTS['SL_ATR']


def test_members_are_independent(evolver):
    _feed(evolver, "a", [("LOSS", -1.0)] * 4)
    assert evolver.member("a").params.SL_ATR > DEFAULTS['SL_ATR']
    assert evolver.member("b").params.SL_ATR == DEFAULTS['SL_ATR'], "كل عضو مستقل"


def test_summary_mentions_params(evolver):
    _feed(evolver, "s", [("WIN", 1.0)] * 3)
    text = evolver.summary("s")
    assert "ذاكرة" in text and "صفقات" in text


def test_manager_can_learn_too(evolver):
    _feed(evolver, "manager", [("WIN", 1.0)] * 3)
    evolver.record_outcome("manager", "WIN", 1.0)
    assert evolver.member("manager").trades == 4


def test_scan_closes_with_live_price_beyond_stale_candles(tracker):
    """عطل حقيقي: شموع المصدر متأخرة ~10 دقائق ⇒ صفقة حديثة لا تُغلق أبداً.
    الحل: شمعة لحظية من السعر الحالي تُضاف في نهاية السلسلة."""
    now = time.time()
    d = _Decision(price=2000.0, sl=1998.0, tp1=2002.0, hold_min=30)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    tracker.trades[0].ts = now - 30
    stale = [_c(now - 600, 2000, 2000.1, 1999.9, 2000.0)]   # آخر شمعة قبل الفتح
    assert tracker.scan(stale, now=now) == [], "بلا سعر لحظي لا شيء يُفحص"
    closed = tracker.scan(stale, now=now, live_price=2002.6)
    assert len(closed) == 1 and closed[0].status == "WIN", "السعر اللحظي يجب أن يُغلقها"


def test_live_price_triggers_timeout(tracker):
    now = time.time()
    d = _Decision(price=2000.0, sl=1990.0, tp1=2020.0, hold_min=30)
    tracker.open_trade(d, _Snap(2000.0), ["trend"])
    tracker.trades[0].ts = now - 60 * 60
    stale = [_c(now - 600, 2000, 2000.1, 1999.9, 2000.5)]
    closed = tracker.scan(stale, now=now, live_price=2000.5)
    assert closed and closed[0].status == "TIME"


# ══════════════════════════════════════════════════════════════════
#  الاستمرارية عبر المخزن (القرص يُمحى بين التشغيلات)
# ══════════════════════════════════════════════════════════════════
class _FakeStore:
    """مخزن دائم في الذاكرة يحاكي Redis."""
    def __init__(self):
        self.data: dict = {}
        self.pending: list = []

    async def save_state(self, name, payload):
        import json
        self.data[name] = json.loads(json.dumps(payload))

    async def load_state(self, name):
        return self.data.get(name)

    def schedule_state(self, name, payload):
        self.pending.append((name, payload))
        self.data[name] = payload          # جدولة فورية للاختبار


def test_evolver_restores_from_store(tmp_path):
    store = _FakeStore()
    e1 = Evolver(tmp_path / "a.json")
    e1.store = store
    _feed(e1, "trend", [("LOSS", -1.0)] * 3)
    e1.record_outcome("trend", "LOSS", -1.0)
    learned_sl = e1.member("trend").params.SL_ATR
    assert learned_sl > DEFAULTS["SL_ATR"]

    # محاكاة إعادة تشغيل على قرص فارغ
    e2 = Evolver(tmp_path / "fresh.json")
    assert e2.member("trend").trades == 0, "بلا مخزن يبدأ من الصفر"
    import asyncio
    e2.store = store
    asyncio.run(e2.restore())
    m = e2.member("trend")
    assert m.trades == 4, "الصفقات تُستعاد"
    assert m.params.SL_ATR == pytest.approx(learned_sl), "التعلّم يبقى بعد إعادة التشغيل"
    assert m.blocked == e1.member("trend").blocked


def test_tracker_restores_from_store(tmp_path):
    import asyncio
    store = _FakeStore()
    t1 = TradeTracker(tmp_path / "t.json")
    t1.store = store
    t1.open_trade(_Decision(id="keep", price=2000, sl=1998, tp1=2002), _Snap(), ["trend"])

    t2 = TradeTracker(tmp_path / "fresh.json")
    assert t2.trades == []
    t2.store = store
    asyncio.run(t2.restore())
    assert len(t2.trades) == 1 and t2.trades[0].id == "keep"
    assert t2.stats()["open"] == 1
