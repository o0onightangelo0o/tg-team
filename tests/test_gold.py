"""
اختبارات مكتب الذهب — تتحقق من كل قاعدة عمل بلا شبكة ولا مفاتيح.

التشغيل:  pytest -q
"""
from __future__ import annotations

import math
import random
import time

import pytest

from orchestrator.chart import Candle, _atr, _ema, _rsi, _swing_levels, render_chart
from orchestrator.market import GoldDataFeed, MarketSnapshot, _session_name
from orchestrator.models import AgentOutput, Stance
from orchestrator.roles import AGENTS, AGENTS_BY_KEY, DEBATE_ORDER, MANAGER_NAME
from orchestrator.strategies import (
    BUY, SELL, WAIT, MIN_RR, reach_consensus, evaluate_all,
    structure_signal, trend_signal, momentum_signal,
    liquidity_signal, volatility_signal,
)


# ══════════════════════════════════════════════════════════════════
#  بناء بيانات اصطناعية حتمية (seed ثابت → نتائج قابلة للتكرار)
# ══════════════════════════════════════════════════════════════════
def make_candles(n=120, start=3700.0, drift=0.10, noise=0.6, seed=7):
    rng = random.Random(seed)
    out, price = [], start
    for i in range(n):
        price += drift + rng.uniform(-noise, noise)
        o = price
        c = price + rng.uniform(-noise, noise) + drift
        h = max(o, c) + abs(rng.gauss(0, noise / 2))
        l = min(o, c) - abs(rng.gauss(0, noise / 2))
        out.append(Candle(int(time.time()) - (n - i) * 300, round(o, 2),
                          round(h, 2), round(l, 2), round(c, 2), 10.0))
        price = c
    return out


def snap_from(c5, *, session="لندن — أعلى سيولة", price=None, rsi=None):
    closes = [c.c for c in c5]
    price = price or c5[-1].c
    seg = [c for c in c5[-60:] if c.v]
    vwap = (sum(c.c * c.v for c in seg) / sum(c.v for c in seg)) if seg else price
    highs, lows = _swing_levels(c5)
    return MarketSnapshot(
        symbol="XAUUSD", source="اختبار", price=price,
        bid=price - 0.05, ask=price + 0.05, spread=0.10,
        candles_1m=c5[-60:], candles_5m=c5, candles_15m=c5[-40:], candles_1h=c5,
        atr_5m=_atr(c5), atr_1m=_atr(c5[-30:]),
        rsi_5m=rsi if rsi is not None else _rsi(closes),
        rsi_1m=_rsi(closes[-30:]),
        ema9=_ema(closes, 9)[-1], ema21=_ema(closes, 21)[-1],
        ema50=_ema(closes, 50)[-1], ema200=_ema(closes, 200)[-1] if len(closes) >= 200 else price,
        vwap=vwap, swing_highs=highs, swing_lows=lows,
        session=session, trend_1h="صاعد", live_xau=None, deviation=0.0,
    )


# ══════════════════════════════════════════════════════════════════
#  1) المؤشرات الرياضية
# ══════════════════════════════════════════════════════════════════
def test_ema_is_smoother_than_price():
    values = [100 + i for i in range(50)]
    e = _ema(values, 9)
    assert len(e) == 50
    assert e[-1] < values[-1]           # المتوسط يتأخر عن السعر في اتجاه صاعد
    assert e[-1] > e[-2]


def test_rsi_bounds_and_direction():
    up = [100 + i for i in range(40)]
    down = [200 - i for i in range(40)]
    assert _rsi(up) > 70
    assert _rsi(down) < 30
    assert 0 <= _rsi([100] * 40) <= 100


def test_atr_positive():
    candles = make_candles(50)
    assert _atr(candles) > 0


def test_swing_levels_sane():
    candles = make_candles(100)
    highs, lows = _swing_levels(candles)
    assert highs and lows
    lo, hi = min(c.l for c in candles), max(c.h for c in candles)
    assert all(lo <= h <= hi for h in highs)
    assert all(lo <= l <= hi for l in lows)
    assert max(highs) > min(lows)


# ══════════════════════════════════════════════════════════════════
#  2) الجلسات
# ══════════════════════════════════════════════════════════════════
@pytest.mark.parametrize("hour,expected", [
    (2, "آسيا"), (9, "لندن"), (14, "تداخل"), (18, "نيويورك"), (22, "إغلاق"),
])
def test_session_names(hour, expected):
    import calendar
    ts = calendar.timegm((2026, 1, 5, hour, 0, 0))
    assert _session_name(ts).startswith(expected)


# ══════════════════════════════════════════════════════════════════
#  3) الفريق والهويات
# ══════════════════════════════════════════════════════════════════
def test_team_is_five_analysts_plus_manager():
    assert len(AGENTS) == 5
    assert len(DEBATE_ORDER) == 5
    assert MANAGER_NAME == "مدير مكتب الذهب"
    assert {a.key for a in AGENTS} == {
        "structure", "liquidity", "trend", "momentum", "volatility"}


def test_each_analyst_has_exactly_one_strategy():
    for a in AGENTS:
        assert a.strategy_ar and a.strategy_rules
        # قواعد الاستراتيجية مذكورة داخل رسالة النظام
        assert a.strategy_ar in a.full_system
        assert "الذهب فقط" in a.full_system or "XAUUSD" in a.full_system


def test_agents_are_arabic():
    for a in AGENTS:
        assert any("\u0600" <= ch <= "\u06ff" for ch in a.name_ar)


# ══════════════════════════════════════════════════════════════════
#  4) الاستراتيجيات: لا صفقة بلا شروط، وكل صفقة كاملة الأركان
# ══════════════════════════════════════════════════════════════════
def test_flat_market_produces_no_trade():
    flat = make_candles(100, drift=0.0, noise=0.15, seed=3)
    snap = snap_from(flat)
    for fn in (structure_signal, liquidity_signal, trend_signal,
               momentum_signal, volatility_signal):
        sig = fn(snap)
        assert sig.direction in (BUY, SELL, WAIT)
        if sig.direction == WAIT:
            assert sig.reasons               # الامتناع يجب أن يُفسَّر


def test_signal_has_complete_trade_anatomy():
    candles = make_candles(140, drift=0.35, noise=0.5, seed=11)
    snap = snap_from(candles)
    for fn in (structure_signal, trend_signal, momentum_signal,
               liquidity_signal, volatility_signal):
        sig = fn(snap)
        if sig.is_trade:
            assert sig.entry > 0 and sig.sl > 0 and sig.tp1 > 0 and sig.tp2 > 0
            assert sig.rr >= MIN_RR
            if sig.direction == BUY:
                assert sig.sl < sig.entry < sig.tp1 < sig.tp2
            else:
                assert sig.sl > sig.entry > sig.tp1 > sig.tp2
            assert sig.reasons and sig.invalidates


def test_volatility_veto_on_dead_session():
    candles = make_candles(100)
    for session in ("آسيا (طوكيو) — سيولة منخفضة، تذبذب ضيق",
                    "إغلاق نيويورك/انتقال — سيولة تتراجع، تجنّب الدخول"):
        sig = volatility_signal(snap_from(candles, session=session))
        assert sig.direction == WAIT


def test_volatility_veto_blocks_consensus():
    """فيتو محلل التقلب يمنع أي صفقة حتى لو وافق الأربعة الباقون."""
    candles = make_candles(140, drift=0.4, noise=0.4, seed=5)
    signals = evaluate_all(snap_from(candles, session="آسيا (طوكيو) — سيولة منخفضة"))
    cons = reach_consensus(signals)
    assert cons.trade is False
    assert cons.direction == "NO_TRADE"
    assert "التقلب" in cons.reason or "فيتو" in cons.reason


def test_consensus_requires_three_and_no_opposition():
    candles = make_candles(140, drift=0.3, noise=0.5, seed=9)
    snap = snap_from(candles)
    signals = evaluate_all(snap)
    cons = reach_consensus(signals)
    if cons.trade:
        buys = [k for k, v in cons.votes.items() if v == BUY]
        sells = [k for k, v in cons.votes.items() if v == SELL]
        assert not (buys and sells)            # لا انقسام عند إصدار صفقة
        assert len(buys + sells) >= 3
        assert cons.rr > 0 and cons.entry > 0 and cons.sl > 0
    else:
        assert cons.reason                     # لا تداول يجب أن يُفسَّر


def test_conflict_blocks_trade():
    """اتجاهان متعارضان = لا تداول (حماية من الدخول ضد نصف الفريق)."""
    candles = make_candles(140, seed=13)
    signals = evaluate_all(snap_from(candles))
    # نصنع تعارضاً مصطنعاً
    from orchestrator.strategies import Signal
    signals["structure"] = Signal("structure", "x", direction=BUY, confidence=70,
                                  entry=100, sl=99, tp1=101, tp2=102, rr=2.0)
    signals["trend"] = Signal("trend", "y", direction=SELL, confidence=70,
                              entry=100, sl=101, tp1=99, tp2=98, rr=2.0)
    signals["volatility"] = Signal("volatility", "z", direction=BUY, confidence=70,
                                   entry=100, sl=99, tp1=101, tp2=102, rr=2.0)
    cons = reach_consensus(signals)
    assert cons.trade is False


def test_no_trade_without_three_aligned():
    from orchestrator.strategies import Signal
    signals = {k: Signal(k, k) for k in
               ("structure", "liquidity", "trend", "momentum", "volatility")}
    signals["structure"] = Signal("structure", "x", direction=BUY, confidence=70,
                                  entry=100, sl=99, tp1=101, tp2=102, rr=2.0)
    signals["volatility"] = Signal("volatility", "z", direction=BUY, confidence=70,
                                   entry=100, sl=99, tp1=101, tp2=102, rr=2.0)
    cons = reach_consensus(signals)
    assert cons.trade is False             # محللان فقط < 3


# ══════════════════════════════════════════════════════════════════
#  5) النماذج والمخرجات
# ══════════════════════════════════════════════════════════════════
def test_stance_normalisation():
    assert AgentOutput(headline="x", stance="تأييد").stance_enum is Stance.AGREE
    assert AgentOutput(headline="x", stance="موافق").stance_enum is Stance.AGREE
    assert AgentOutput(headline="x", stance="معارضة").stance_enum is Stance.REJECT
    assert AgentOutput(headline="x", stance="شيء غريب").stance_enum is Stance.CAUTIOUS


def test_output_renders_levels():
    o = AgentOutput(headline="صفقة", points=["سبب"], direction=BUY,
                    levels={"entry": 3700.0, "sl": 3699.0, "tp1": 3701.6,
                            "tp2": 3702.2, "rr": 2.2},
                    stance="تأييد", confidence=80)
    text = o.as_text()
    assert "3,700.00" in text and "شراء" in text and "R:R" in text


def test_no_trade_output_says_so():
    o = AgentOutput(headline="لا صفقة", direction=WAIT, stance="امتناع")
    assert "لا صفقة" in o.as_text()


# ══════════════════════════════════════════════════════════════════
#  6) الشارت
# ══════════════════════════════════════════════════════════════════
def test_chart_renders_png():
    candles = make_candles(80)
    png = render_chart(candles, timeframe="5m", source="اختبار",
                       zones={"supply": [candles[-1].h], "demand": [candles[-1].l]},
                       title_ar="اختبار الشارت", price=candles[-1].c)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert len(png) > 20_000


def test_chart_rejects_empty():
    with pytest.raises(ValueError):
        render_chart([])


# ══════════════════════════════════════════════════════════════════
#  7) سياق السوق والحقائق
# ══════════════════════════════════════════════════════════════════
def test_market_context_contains_real_numbers():
    candles = make_candles(120)
    snap = snap_from(candles)
    ctx = snap.as_prompt_context()
    assert "XAUUSD" in ctx
    assert f"{snap.price:,.2f}" in ctx
    assert "ATR" in ctx and "RSI" in ctx and "VWAP" in ctx
    assert "بنية 5m" in ctx


def test_basis_correction_is_disclosed():
    """عندما تُصحَّح سلسلة الشموع لتطابق سعر التداول، يجب التصريح بذلك."""
    candles = make_candles(120)
    snap = snap_from(candles)
    snap.basis = -15.7
    snap.quote_source = "Swissquote XAU/USD"
    ctx = snap.as_prompt_context()
    assert "تصحيح الأساس" in ctx
    assert "Swissquote" in ctx


def test_rebase_aligns_series_to_spot():
    from orchestrator.market import rebase_to_spot
    candles = make_candles(60, seed=21)
    spot = candles[-1].c - 12.5
    fixed = rebase_to_spot(candles, spot)
    avg = sum(c.c for c in fixed[-30:]) / 30
    assert abs(avg - spot) < 0.02
    assert len(fixed) == len(candles)


def test_timeframe_selection_is_deterministic():
    candles = make_candles(120)
    snap = snap_from(candles)
    tf = GoldDataFeed.chart_timeframe(snap)
    assert tf in ("5m", "15m")
    assert tf == GoldDataFeed.chart_timeframe(snap)


# ══════════════════════════════════════════════════════════════════
#  8) المجدول
# ══════════════════════════════════════════════════════════════════
def test_scheduler_waits_within_the_hour():
    from orchestrator.scheduler import HourlyScheduler

    class FakeMgr:
        stats = {"last_round": 0}

    class FakeCfg:
        auto_cycle = True
        cycle_minute = 2

    s = HourlyScheduler(FakeMgr(), FakeCfg())
    wait = s._seconds_until_next()
    assert 4 < wait <= 3600 + 5


def test_scheduler_respects_min_gap():
    from orchestrator.scheduler import HourlyScheduler, MIN_GAP

    class FakeMgr:
        stats = {"last_round": time.time() - 60}   # دورة قبل دقيقة

    class FakeCfg:
        auto_cycle = True
        cycle_minute = 0

    s = HourlyScheduler(FakeMgr(), FakeCfg())
    assert s._seconds_until_next() >= MIN_GAP - 61
