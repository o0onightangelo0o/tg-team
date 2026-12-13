"""
مولّد شارتات احترافي (PNG) بلا أي مكتبة رسم خارجية — Pillow فقط.

يُستخدم لإرسال شارت كل ساعة إلى المجموعة مع: شموع OHLC حقيقية، متوسطات،
مستويات السيولة، VWAP، RSI، ومستويات الطلب/العرض التي حسبها الفريق.

النص العربي يُرسم مباشرة بفضل دعم RAQM في Pillow (تشكيل واتجاه صحيحان)،
مع تراجع آمن إلى النص اللاتيني إن غاب الخط.
"""
from __future__ import annotations

import io
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "assets/fonts/Tajawal-Bold.ttf",
    str(Path(__file__).resolve().parent.parent / "assets/fonts/Tajawal-Bold.ttf"),
]

BG = "#070b14"
PANEL = "#0d1526"
GRID = "#16203a"
UP = "#22c55e"
DOWN = "#ef4444"
GOLD = "#fbbf24"
TXT = "#e2e8f0"
DIM = "#94a3b8"
ACC = "#38bdf8"


@dataclass
class Candle:
    t: int
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0


def _font(size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except OSError:
                continue
    return ImageFont.load_default()


def _fmt(price: float) -> str:
    return f"{price:,.2f}"


def _text_ar(img: Image.Image, xy, text: str, font, fill, anchor="la") -> None:
    """نص عربي صحيح الاتجاه (RAQM) مع تراجع آمن."""
    d = ImageDraw.Draw(img)
    try:
        d.text(xy, text, font=font, fill=fill, anchor=anchor,
               direction="rtl", language="ar")
    except Exception:  # noqa: BLE001
        d.text(xy, text, font=font, fill=fill, anchor=anchor)


def _ema(values: list[float], period: int) -> list[float]:
    if not values:
        return []
    k = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = 0.0, 0.0
    for i in range(-period, 0):
        delta = closes[i] - closes[i - 1]
        gains += max(delta, 0)
        losses += max(-delta, 0)
    if losses == 0:
        return 100.0
    rs = (gains / period) / (losses / period)
    return 100 - (100 / (1 + rs))


def _atr(candles: list[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs: list[float] = []
    for i in range(1, len(candles)):
        h, l, pc = candles[i].h, candles[i].l, candles[i - 1].c
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    window = trs[-period:]
    return sum(window) / len(window) if window else 0.0


def _swing_levels(candles: list[Candle], lookback: int = 60, k: int = 2) -> tuple[list[float], list[float]]:
    """قمم/قيعان تأرجح — أساس مستويات الطلب والعرض."""
    seg = candles[-lookback:]
    highs, lows = [], []
    for i in range(k, len(seg) - k):
        window = seg[i - k:i + k + 1]
        if seg[i].h >= max(c.h for c in window):
            highs.append(seg[i].h)
        if seg[i].l <= min(c.l for c in window):
            lows.append(seg[i].l)
    return highs[-4:], lows[-4:]


def render_chart(
    candles: list[Candle],
    *,
    symbol: str = "XAUUSD",
    timeframe: str = "5m",
    source: str = "",
    zones: dict | None = None,
    title_ar: str = "شارت الذهب",
    price: float | None = None,
    width: int = 1280,
    height: int = 760,
) -> bytes:
    """
    يرسم الشارت ويعيد PNG bytes جاهزة للإرسال.
    zones: {"demand": [..], "supply": [..], "poc": float, "vwap": float}
    """
    if not candles:
        raise ValueError("لا توجد شموع لرسمها")

    zones = zones or {}
    candles = candles[-120:]
    if price is None:
        price = candles[-1].c
    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)

    # ── الهوامش والمساحات ────────────────────────────────────────────
    pad_l, pad_r, pad_t = 18, 96, 118
    price_h = 452
    rsi_h = 130
    price_top, price_bot = pad_t, pad_t + price_h
    rsi_top = price_bot + 52
    rsi_bot = rsi_top + rsi_h
    plot_w = width - pad_l - pad_r

    # ── العنوان ─────────────────────────────────────────────────────
    d.text((pad_l, 16), f"{symbol}  ·  {timeframe.upper()}  ·  Gold Scalping Desk",
           font=_font(30), fill=GOLD)
    _text_ar(img, (pad_l + plot_w, 78), title_ar, _font(19), DIM, anchor="ra")
    last = candles[-1]
    d.text((width - pad_r - 6, 16), _fmt(last.c), font=_font(34), fill=TXT, anchor="ra")
    src_line = f"{source} · {datetime.now(timezone.utc).strftime('%H:%M UTC')}"
    d.text((width - pad_r - 6, 104), src_line, font=_font(14), fill=DIM, anchor="ra")

    # ── نطاق السعر ──────────────────────────────────────────────────
    hi = max(c.h for c in candles)
    lo = min(c.l for c in candles)
    for key in ("demand", "supply"):
        for lvl in zones.get(key, []) or []:
            hi, lo = max(hi, lvl), min(lo, lvl)
    for key in ("poc", "vwap"):
        if zones.get(key):
            hi, lo = max(hi, zones[key]), min(lo, zones[key])
    span = max(hi - lo, 0.01)
    hi += span * 0.06
    lo -= span * 0.06
    span = hi - lo

    def y_of(price: float) -> float:
        return price_bot - (price - lo) / span * (price_bot - price_top)

    # ── شبكة + محور سعر ─────────────────────────────────────────────
    d.rectangle([pad_l, price_top, pad_l + plot_w, price_bot], fill=PANEL)
    for i in range(7):
        price = lo + span * i / 6
        y = y_of(price)
        d.line([(pad_l, y), (pad_l + plot_w, y)], fill=GRID)
        d.text((pad_l + plot_w + 8, y), _fmt(price), font=_font(15), fill=DIM, anchor="lm")

    for i in range(9):
        x = pad_l + plot_w * i / 8
        d.line([(x, price_top), (x, price_bot)], fill=GRID)

    # ── مناطق الطلب/العرض ───────────────────────────────────────────
    for lvl in zones.get("supply", []) or []:
        y = y_of(lvl)
        if price_top < y < price_bot:
            d.rectangle([pad_l, y - 12, pad_l + plot_w, y + 12], fill="#3b1116")
            d.line([(pad_l, y), (pad_l + plot_w, y)], fill=DOWN, width=2)
            d.text((pad_l + plot_w - 8, y - 20), f"SUPPLY {_fmt(lvl)}",
                   font=_font(14), fill=DOWN, anchor="ra")
    for lvl in zones.get("demand", []) or []:
        y = y_of(lvl)
        if price_top < y < price_bot:
            d.rectangle([pad_l, y - 12, pad_l + plot_w, y + 12], fill="#0f2e1e")
            d.line([(pad_l, y), (pad_l + plot_w, y)], fill=UP, width=2)
            d.text((pad_l + plot_w - 8, y + 6), f"DEMAND {_fmt(lvl)}",
                   font=_font(14), fill=UP, anchor="ra")

    # ── الشموع ──────────────────────────────────────────────────────
    n = len(candles)
    step = plot_w / n
    body_w = max(2, step * 0.62)
    for i, c in enumerate(candles):
        x = pad_l + step * i + step / 2
        col = UP if c.c >= c.o else DOWN
        d.line([(x, y_of(c.h)), (x, y_of(c.l))], fill=col, width=2)
        y1, y2 = y_of(max(c.o, c.c)), y_of(min(c.o, c.c))
        if abs(y2 - y1) < 2:
            y2 = y1 + 2
        d.rectangle([x - body_w / 2, y1, x + body_w / 2, y2], fill=col)

    # ── المتوسطات + VWAP ────────────────────────────────────────────
    closes = [c.c for c in candles]
    for period, color in ((9, ACC), (21, GOLD), (50, "#a78bfa")):
        if len(closes) >= period:
            ema = _ema(closes, period)[-n:]
            pts = [(pad_l + step * i + step / 2, y_of(v)) for i, v in enumerate(ema)]
            d.line(pts, fill=color, width=2)
            d.text((pad_l + plot_w - 4, y_of(ema[-1]) - 16),
                   f"EMA{period}", font=_font(13), fill=color, anchor="ra")
    vwap = zones.get("vwap")
    if vwap:
        y = y_of(vwap)
        if price_top < y < price_bot:
            for x in range(pad_l, pad_l + plot_w, 14):
                d.line([(x, y), (x + 7, y)], fill=ACC, width=2)
            d.text((pad_l + plot_w - 4, y + 6), "VWAP", font=_font(13), fill=ACC, anchor="ra")

    # ── سعر اللحظة ──────────────────────────────────────────────────
    yl = y_of(last.c)
    d.line([(pad_l, yl), (pad_l + plot_w, yl)], fill=GOLD, width=1)
    d.rectangle([pad_l + plot_w + 2, yl - 11, width - 8, yl + 11], fill=GOLD)
    d.text((pad_l + plot_w + 10, yl), _fmt(last.c), font=_font(15), fill="#0b1020", anchor="lm")

    # ── RSI ─────────────────────────────────────────────────────────
    d.rectangle([pad_l, rsi_top, pad_l + plot_w, rsi_bot], fill=PANEL)
    for lvl, label in ((70, "70"), (50, "50"), (30, "30")):
        y = rsi_bot - (lvl / 100) * rsi_h
        d.line([(pad_l, y), (pad_l + plot_w, y)],
               fill=(GRID if lvl == 50 else "#334155"))
        d.text((pad_l + plot_w + 8, y), label, font=_font(13), fill=DIM, anchor="lm")
    rsi_series = []
    for i in range(14, n):
        rsi_series.append(_rsi(closes[:i + 1]))
    if rsi_series:
        pts = [(pad_l + step * (i + 14) + step / 2,
                rsi_bot - (v / 100) * rsi_h) for i, v in enumerate(rsi_series)]
        d.line(pts, fill="#c084fc", width=2)
    rsi_now = _rsi(closes)
    d.text((pad_l, rsi_top - 30),
           f"RSI(14) = {rsi_now:.1f}", font=_font(18),
           fill=(DOWN if rsi_now > 70 else UP if rsi_now < 30 else TXT))
    atr = _atr(candles)
    d.text((pad_l + 220, rsi_top - 30),
           f"ATR(14) = {atr:.2f}$", font=_font(18), fill=TXT)

    # ── تذييل ───────────────────────────────────────────────────────
    _text_ar(img, (pad_l + plot_w, height - 30),
             "بيانات من أسواق الذهب الموثّق (XAUT/PAXG) — ليست نصيحة استثمارية",
             _font(14), DIM, anchor="ra")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
