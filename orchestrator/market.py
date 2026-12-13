"""
مصدر بيانات الذهب — شموع OHLC حقيقية + سعر لحظي، مع سلاسل احتياط.

ترتيب المصادر (كلها XAUUSD حقيقي — مطابق لشارت Forex.com):
  1) Yahoo ذهب COMEX (GC=F) — شموع 1m/5m/15m/1h حقيقية  ← الأساس للشموع
  2) Kraken XAUT/USD        — ذهب موثّق 1:1                    ← احتياط للشموع
  3) Gate.io PAXG/USDT      — ذهب موثّق 1:1                    ← احتياط ثانٍ
  4) OKX PAXG/USDT          — احتياط ثالث
  5) TradingView OANDA:XAUUSD — سعر السبوت المطابق للشارت المرجعي
  6) Swissquote XAU/USD     — Bid/Ask من وسيط فوركس حقيقي (سبريد واقعي)
  7) gold-api.com           — مرجع ثالث

⚠️ صدق تقني: سعر الذهب ليس رقماً واحداً عالمياً — سبوت OANDA ووسيطك
   والعقود الآجلة تفترق ببضع دولارات (أساس زمني وتكلفة تمويل). النظام
   يعتمد سعر TradingView/Swissquote كسعر مرجعي للتحليل، ويعرض الانحراف
   عن كل مصدر. عند التنفيذ، اضبط المستويات على سعر منصتك.

تُخزّن الشموع في Redis (أو الذاكرة) عند توفرها، ويُستخدم مصدر HTTP دائماً
لأنه متاح على أي منصة استضافة.
"""
from __future__ import annotations

import asyncio
import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

from .chart import Candle, _atr, _ema, _rsi, _swing_levels

log = logging.getLogger("market")

HDR = {"User-Agent": "Mozilla/5.0 (compatible; GoldDesk/2.0)"}


@dataclass
class MarketSnapshot:
    """لقطة سوق كاملة تُغذّي كل المحللين — أساس النقاش."""
    symbol: str
    source: str
    price: float
    bid: float
    ask: float
    spread: float
    candles_1m: list[Candle]
    candles_5m: list[Candle]
    candles_15m: list[Candle]
    candles_1h: list[Candle]
    atr_5m: float
    atr_1m: float
    rsi_5m: float
    rsi_1m: float
    ema9: float
    ema21: float
    ema50: float
    ema200: float
    vwap: float
    swing_highs: list[float]
    swing_lows: list[float]
    session: str
    trend_1h: str
    live_xau: float | None = None          # سعر TradingView OANDA:XAUUSD
    deviation: float = 0.0                 # انحراف سعر الشموع عن السبوت
    quote_source: str = ""                 # مصدر Bid/Ask
    basis: float = 0.0                     # فرق السلسلة الأصلية عن سعر التداول
    fetched_at: float = field(default_factory=time.time)

    # ── مشتقات مفيدة للمحللين ────────────────────────────────────────
    def range_5m(self, bars: int = 12) -> tuple[float, float]:
        seg = self.candles_5m[-bars:]
        return min(c.l for c in seg), max(c.h for c in seg)

    def momentum(self, bars: int = 6) -> float:
        seg = self.candles_5m[-(bars + 1):]
        if len(seg) < 2:
            return 0.0
        return seg[-1].c - seg[0].c

    def structure(self) -> str:
        """بنية السوق على 5m: صاعد/هابط/عرضي عبر آخر قمتين وقاعين."""
        seg = self.candles_5m[-40:]
        if len(seg) < 10:
            return "غير محددة"
        highs, lows = _swing_levels(seg, lookback=len(seg), k=2)
        if len(highs) >= 2 and len(lows) >= 2:
            hh = highs[-1] > highs[-2]
            hl = lows[-1] > lows[-2]
            lh = highs[-1] < highs[-2]
            ll = lows[-1] < lows[-2]
            if hh and hl:
                return "صاعد (HH/HL)"
            if lh and ll:
                return "هابط (LH/LL)"
        return "عرضي (Range)"

    # ── إعادة حساب لقطة على فريم آخر (قرار المدير بين الفريمات) ────────
    def with_timeframe(self, tf: str) -> "MarketSnapshot":
        """
        يعيد لقطة جديدة تُعامَل فيها شموع الفريم المطلوب كأنها «شموع التحليل»،
        مع إعادة حساب كل المؤشرات عليها. هذا يسمح للمدير باختبار الفريمات
        الثلاثة والاختيار بينها بنفس القواعد، بلا أي كود مكرر.
        """
        series = {"1m": self.candles_1m, "5m": self.candles_5m,
                  "15m": self.candles_15m}[tf]
        if len(series) < 60:
            return self
        closes = [c.c for c in series]
        seg = [c for c in series[-60:] if c.v > 0]
        vwap = (sum(c.c * c.v for c in seg) / sum(c.v for c in seg)) if seg else closes[-1]
        highs, lows = _swing_levels(series)
        closes1h = [c.c for c in self.candles_1h]
        ema50_1h = _ema(closes1h, 50)[-1] if len(closes1h) >= 50 else closes[-1]
        price = series[-1].c
        return MarketSnapshot(
            symbol=self.symbol, source=f"{self.source} · {tf}", price=price,
            bid=self.bid, ask=self.ask, spread=self.spread,
            candles_1m=self.candles_1m, candles_5m=series,
            candles_15m=self.candles_15m, candles_1h=self.candles_1h,
            atr_5m=_atr(series), atr_1m=_atr(series[-30:]),
            rsi_5m=_rsi(closes), rsi_1m=_rsi(closes[-30:]),
            ema9=_ema(closes, 9)[-1], ema21=_ema(closes, 21)[-1],
            ema50=_ema(closes, 50)[-1],
            ema200=_ema(closes, 200)[-1] if len(closes) >= 200 else closes[-1],
            vwap=vwap, swing_highs=highs, swing_lows=lows,
            session=self.session,
            trend_1h=("صاعد" if price > ema50_1h * 1.001
                      else "هابط" if price < ema50_1h * 0.999 else "عرضي"),
            live_xau=self.live_xau,
            deviation=(self.live_xau - price) if self.live_xau else 0.0,
            fetched_at=self.fetched_at,
        )

    def series_for(self, tf: str) -> list[Candle]:
        return {"1m": self.candles_1m, "5m": self.candles_5m,
                "15m": self.candles_15m}[tf]

    def as_prompt_context(self) -> str:
        """سياق نصي مُكثّف يُحقن في برومبت كل محلل (أرقام حقيقية لا تخميناً)."""
        seg5 = self.candles_5m[-14:]
        rows = "\n".join(
            f"  {time.strftime('%H:%M', time.gmtime(c.t))} O={c.o:.2f} H={c.h:.2f} "
            f"L={c.l:.2f} C={c.c:.2f}"
            for c in seg5
        )
        lo, hi = self.range_5m(12)
        return (
            f"الرمز: {self.symbol} | المصدر: {self.source}\n"
            f"السعر: {self.price:,.2f} | Bid {self.bid:,.2f} / Ask {self.ask:,.2f} "
            f"| السبريد {self.spread:.2f}$\n"
            + (f"سعر التداول المرجعي: {self.quote_source} "
               f"| Bid {self.bid:,.2f} / Ask {self.ask:,.2f}\n"
               if self.quote_source else "")
            + (f"تصحيح الأساس: سلسلة {self.source} انزياحت بـ{self.basis:+.2f}$ "
               f"لتطابق سعر التداول\n" if abs(self.basis) > 0.5 else "")
            + f"ATR(14) 5m = {self.atr_5m:.2f}$ | ATR 1m = {self.atr_1m:.2f}$\n"
            f"RSI 5m = {self.rsi_5m:.1f} | RSI 1m = {self.rsi_1m:.1f}\n"
            f"EMA9 {self.ema9:,.2f} | EMA21 {self.ema21:,.2f} | EMA50 {self.ema50:,.2f} "
            f"| EMA200 {self.ema200:,.2f} | VWAP {self.vwap:,.2f}\n"
            f"نطاق آخر ساعة (5m): {lo:,.2f} — {hi:,.2f}\n"
            f"بنية 5m: {self.structure()} | اتجاه 1H: {self.trend_1h}\n"
            f"قمم تأرجح: {', '.join(f'{h:,.2f}' for h in self.swing_highs[-4:])}\n"
            f"قيعان تأرجح: {', '.join(f'{l:,.2f}' for l in self.swing_lows[-4:] )}\n"
            f"زخم آخر 30 دقيقة: {self.momentum(6):+.2f}$ | الجلسة: {self.session}\n\n"
            f"آخر شموع 5m:\n{rows}"
        )


# ══════════════════════════════════════════════════════════════════
#  الجالبون (Fetchers)
# ══════════════════════════════════════════════════════════════════
KRAKEN_INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}

YF_RANGE = {"1m": "5d", "5m": "5d", "15m": "1mo", "1h": "3mo"}
YF_INTERVAL = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "60m"}
YF_HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")


async def _yahoo_gold(c: httpx.AsyncClient, tf: str) -> tuple[list[Candle], float, float]:
    """
    شموع الذهب من COMEX (GC=F) — أقرب تغذية مجانية بلا مفتاح لسلسلة XAUUSD
    التي تظهر على شارت Forex.com/TradingView. حقيقية بفوليوم حقيقي.
    """
    last_exc: Exception | None = None
    for host in YF_HOSTS:
        try:
            r = await c.get(
                f"{host}/v8/finance/chart/GC%3DF",
                params={"interval": YF_INTERVAL[tf], "range": YF_RANGE[tf],
                        "includePrePost": "false"},
                headers={**HDR, "Accept": "application/json"},
            )
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            ts, q = res["timestamp"], res["indicators"]["quote"][0]
            candles: list[Candle] = []
            for i, t in enumerate(ts):
                o, h, l, cl = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
                if None in (o, h, l, cl) or not (h > l > 0):
                    continue
                vol = q["volume"][i] or 0
                candles.append(Candle(int(t), float(o), float(h), float(l),
                                      float(cl), float(vol)))
            # إسقاط الشمعة الجارية (غير مغلقة) حتى لا تُشوّه البنية
            step = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}[tf]
            if candles and time.time() - candles[-1].t < step * 0.95:
                candles = candles[:-1]
            if len(candles) < 40:
                raise ValueError(f"شموع غير كافية: {len(candles)}")
            px = candles[-1].c
            return candles, px - 0.15, px + 0.15
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            continue
    raise last_exc or RuntimeError("Yahoo فشل")


async def _tradingview_xau(c: httpx.AsyncClient) -> dict | None:
    """سعر OANDA:XAUUSD — نفس تغذية الشارت المرجعي."""
    try:
        r = await c.get("https://scanner.tradingview.com/symbol",
                        params={"symbol": "OANDA:XAUUSD",
                                "fields": "close,open,high,low,change"})
        d = r.json()
        return d if isinstance(d, dict) and d.get("close") else None
    except Exception:  # noqa: BLE001
        return None


async def _swissquote_xau(c: httpx.AsyncClient) -> tuple[float, float, float] | None:
    """Bid/Ask ذهب سبوت من وسيط فوركس حقيقي (Swissquote) — سبريد واقعي."""
    try:
        r = await c.get("https://forex-data-feed.swissquote.com/public-quotes/"
                        "bboquotes/instrument/XAU/USD")
        rows = r.json()
        best = None
        for row in rows:
            for p in row.get("spreadProfilePrices", []):
                if p.get("spreadProfile") == "premium" or best is None:
                    best = p
                    if p.get("spreadProfile") == "premium":
                        break
        if best:
            return float(best["bid"]), float(best["ask"]), float(best["ask"]) - float(best["bid"])
    except Exception:  # noqa: BLE001
        pass
    return None


async def _kraken(c: httpx.AsyncClient, tf: str) -> tuple[list[Candle], float, float]:
    r = await c.get("https://api.kraken.com/0/public/OHLC",
                    params={"pair": "XAUTUSD", "interval": KRAKEN_INTERVALS[tf]})
    r.raise_for_status()
    res = r.json()["result"]
    pair = next(k for k in res if k != "last")
    candles = [
        Candle(int(x[0]), float(x[1]), float(x[2]), float(x[3]), float(x[4]), float(x[6]))
        for x in res[pair]
        if float(x[2]) > float(x[3]) > 0
    ]
    t = await c.get("https://api.kraken.com/0/public/Ticker", params={"pair": "XAUTUSD"})
    tk = next(iter(t.json()["result"].values()))
    return candles, float(tk["b"][0]), float(tk["a"][0])


async def _gate(c: httpx.AsyncClient, tf: str) -> tuple[list[Candle], float, float]:
    interval = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1h"}[tf]
    r = await c.get("https://api.gateio.ws/api/v4/spot/candlesticks",
                    params={"currency_pair": "PAXG_USDT", "interval": interval,
                            "limit": 720})
    r.raise_for_status()
    candles = []
    for row in r.json():
        # [t, quote_vol, close, high, low, open, base_vol, closed]
        candles.append(Candle(int(row[0]), float(row[5]), float(row[3]),
                              float(row[4]), float(row[2]), float(row[6])))
    t = await c.get("https://api.gateio.ws/api/v4/spot/tickers",
                    params={"currency_pair": "PAXG_USDT"})
    tk = t.json()[0]
    return [x for x in candles if x.h > x.l > 0], float(tk["highest_bid"]), float(tk["lowest_ask"])


async def _okx(c: httpx.AsyncClient, tf: str) -> tuple[list[Candle], float, float]:
    bar = {"1m": "1m", "5m": "5m", "15m": "15m", "1h": "1H"}[tf]
    r = await c.get("https://www.okx.com/api/v5/market/candles",
                    params={"instId": "PAXG-USDT", "bar": bar, "limit": 300})
    r.raise_for_status()
    data = r.json()["data"]
    candles = [Candle(int(x[0]) // 1000, float(x[1]), float(x[2]),
                      float(x[3]), float(x[4]), float(x[5])) for x in reversed(data)]
    return [x for x in candles if x.h > x.l > 0], 0.0, 0.0


async def _gold_api(c: httpx.AsyncClient) -> float | None:
    try:
        r = await c.get("https://api.gold-api.com/price/XAU")
        return float(r.json()["price"]) if r.status_code == 200 else None
    except Exception:  # noqa: BLE001
        return None


def _session_name(ts: float | None = None) -> str:
    h = time.gmtime(ts).tm_hour if ts else time.gmtime().tm_hour
    if 0 <= h < 7:
        return "آسيا (طوكيو) — سيولة منخفضة، تذبذب ضيق"
    if 7 <= h < 12:
        return "لندن — أعلى سيولة، أفضل توقيت لكسر المستويات"
    if 12 <= h < 16:
        return "تداخل لندن/نيويورك — أعلى تقلب في اليوم"
    if 16 <= h < 21:
        return "نيويورك — تقلب عالٍ وأخبار مؤثرة"
    return "إغلاق نيويورك/انتقال — سيولة تتراجع، تجنّب الدخول"


def rebase_to_spot(candles: list[Candle], spot: float) -> list[Candle]:
    """
    يُزيل فرق «الأساس» بين سلسلة الشموع (عقود/رمز موثّق) وسعر السبوت
    المطابق للشارت المرجعي: انزياح ثابت على آخر 30 شمعة فقط.
    بهذا تتطابق مستويات الدخول/الوقف/الهدف مع السعر المعروض على شارت
    Forex.com/TradingView بدل أن تختلف ببضع دولارات.
    """
    if not candles or not spot:
        return candles
    seg = candles[-30:]
    shift = spot - sum(c.c for c in seg) / len(seg)
    if abs(shift) < 0.01:
        return candles
    return [Candle(c.t, round(c.o + shift, 2), round(c.h + shift, 2),
                   round(c.l + shift, 2), round(c.c + shift, 2), c.v)
            for c in candles]


class GoldDataFeed:
    """
    واجهة واحدة تعيد MarketSnapshot كاملة، مع تراجع تلقائي بين المصادر
    وتخزين مؤقت قصير لمنع إغراق الـAPI.
    """

    def __init__(self, cache_ttl: int = 45):
        self.cache_ttl = cache_ttl
        self._cache: MarketSnapshot | None = None
        self._lock = asyncio.Lock()
        self.last_error = ""

    async def snapshot(self, force: bool = False) -> MarketSnapshot:
        async with self._lock:
            if (not force and self._cache
                    and time.time() - self._cache.fetched_at < self.cache_ttl):
                return self._cache
            snap = await self._fetch()
            self._cache = snap
            return snap

    async def _fetch(self) -> MarketSnapshot:
        async with httpx.AsyncClient(timeout=25, headers=HDR, follow_redirects=True) as c:
            fetch = None
            source = ""
            for name, fn in (("COMEX Gold GC=F (Yahoo)", _yahoo_gold),
                             ("Kraken XAUT/USD", _kraken),
                             ("Gate.io PAXG/USDT", _gate),
                             ("OKX PAXG/USDT", _okx)):
                try:
                    data = {tf: await fn(c, tf) for tf in ("1m", "5m", "15m", "1h")}
                    if len(data["5m"][0]) >= 30:
                        fetch, source = data, name
                        break
                except Exception as exc:  # noqa: BLE001
                    self.last_error = f"{name}: {str(exc)[:80]}"
                    log.warning("مصدر %s فشل: %s", name, str(exc)[:100])
            if fetch is None:
                raise RuntimeError("تعذّر جلب بيانات الذهب من كل المصادر: " + self.last_error)

            # ── سعر التداول المرجعي (مصدر واحد متّسق للسعر وBid/Ask):
            #    Swissquote (وسيط فوركس، سبريد حقيقي) → TradingView → gold-api
            sq = await _swissquote_xau(c)
            tv = await _tradingview_xau(c)
            ga = await _gold_api(c)
            if sq:
                q_bid, q_ask, q_spread = sq
                spot = (q_bid + q_ask) / 2
                quote_source = "Swissquote XAU/USD"
            elif tv:
                spot = float(tv["close"])
                q_spread = 0.60
                q_bid, q_ask = spot - q_spread / 2, spot + q_spread / 2
                quote_source = "TradingView OANDA:XAUUSD"
            elif ga:
                spot = float(ga)
                q_spread = 0.60
                q_bid, q_ask = spot - q_spread / 2, spot + q_spread / 2
                quote_source = "gold-api XAU"
            else:
                spot, q_bid, q_ask, q_spread = None, 0.0, 0.0, 0.0
                quote_source = "—"

        c1, bid, ask = fetch["1m"]
        c5 = fetch["5m"][0]
        c15 = fetch["15m"][0]
        c1h = fetch["1h"][0]

        # مطابقة الشموع مع سعر التداول المرجعي (نفس شارت Forex.com)
        basis = 0.0
        if spot:
            basis = spot - sum(x.c for x in c5[-30:]) / len(c5[-30:])
            c1 = rebase_to_spot(c1, spot)
            c5 = rebase_to_spot(c5, spot)
            c15 = rebase_to_spot(c15, spot)
            c1h = rebase_to_spot(c1h, spot)
            bid, ask, price = q_bid, q_ask, spot
        else:
            price = c5[-1].c
            bid, ask = price - 0.30, price + 0.30
        closes5 = [x.c for x in c5]

        # VWAP على آخر 60 شمعة 5m
        seg = [x for x in c5[-60:] if x.v > 0]
        vwap = (sum(x.c * x.v for x in seg) / sum(x.v for x in seg)) if seg else price

        highs, lows = _swing_levels(c5)

        # اتجاه 1H عبر EMA50
        closes1h = [x.c for x in c1h]
        ema50_1h = _ema(closes1h, 50)[-1] if len(closes1h) >= 50 else price
        trend_1h = ("صاعد" if price > ema50_1h * 1.001 else
                    "هابط" if price < ema50_1h * 0.999 else "عرضي")

        return MarketSnapshot(
            symbol="XAUUSD",
            source=source,
            price=price,
            bid=bid or price,
            ask=ask or price,
            spread=abs((ask or price) - (bid or price)),
            candles_1m=c1, candles_5m=c5, candles_15m=c15, candles_1h=c1h,
            atr_5m=_atr(c5), atr_1m=_atr(c1),
            rsi_5m=_rsi(closes5), rsi_1m=_rsi([x.c for x in c1]),
            ema9=_ema(closes5, 9)[-1] if len(closes5) >= 9 else price,
            ema21=_ema(closes5, 21)[-1] if len(closes5) >= 21 else price,
            ema50=_ema(closes5, 50)[-1] if len(closes5) >= 50 else price,
            ema200=_ema(closes5, 200)[-1] if len(closes5) >= 200 else price,
            vwap=vwap,
            swing_highs=highs, swing_lows=lows,
            session=_session_name(),
            trend_1h=trend_1h,
            live_xau=spot,
            deviation=0.0,
            quote_source=quote_source,
            basis=basis,
        )

    @staticmethod
    def chart_timeframe(snap: MarketSnapshot) -> str:
        """اختيار الفريم الأنسب للشارت حسب تقلب السوق."""
        atr_pct = snap.atr_5m / max(snap.price, 1) * 100
        if atr_pct > 0.05:
            return "5m"
        return "15m"
