"""
مولّد شارت احترافي (PNG) مطابق لمظهر شارت Forex.com / TradingView لـXAUUSD
— Pillow فقط، بلا أي مكتبة رسم أو خدمة خارجية.

مكوّنات المظهر المطابق:
  • شريط علوي: الرمز XAUUSD · الفريم · اسم المكتب + السعر الحالي في صندوق
  • شريط سعري يمين: أسعار مرجعية بشبكة أفقية وخطّ منقّط لآخر سعر
  • شموع صاعدة/هابطة بألوان TradingView + إبر Wick واضحة
  • متوسطات EMA 9/21/50 + VWAP منقّط
  • مناطق العرض/الطلب كمستطيلات ملوّنة شفافة
  • لوحة RSI أسفل السعر + قيم ATR/RSI في شريط معلومات
  • توقيت UTC + اسم المصدر (شفافية كاملة)
  • مستويات الصفقة (دخول/وقف/هدف) كخطوط أفقية عند طلبها

النص العربي يُرسم مباشرة بفضل RAQM (تشكيل واتجاه صحيحان).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_FONT_DIR = Path(__file__).resolve().parent.parent / "assets" / "fonts"
# ── النص العربي ────────────────────────────────────────────────
# Pillow مع RAQM يرسم العربية صحيحة أصلاً (وصل + اتجاه). نستخدمه أولاً،
# ونلجأ إلى arabic_reshaper فقط إن كان RAQM غائباً — لأن التشكيل اليدوي
# مع RAQM يُنتج حروفاً مقلوبة ومشوّهة (وقعنا في هذا فعلاً).
import PIL.features as _pilfeat

_RAQM = bool(_pilfeat.check("raqm"))
_MANUAL_OK = False
try:
    import arabic_reshaper as _reshaper

    import re as _re
    _MANUAL_OK = True

    _AR_RANGE = r"\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF"
    _RUN_RE = _re.compile(rf"[{_AR_RANGE}]+|[^\s{_AR_RANGE}]+|\s+")

    def _shape(text: str) -> str:
        """
        ترتيب بصري بلا RAQM: نقسّم النص مقاطع (عربي / لاتيني-أرقام / فراغات)
        ثم نُخرجها بترتيب معكوس لأن العربية تُقرأ من اليمين.
        المقطع العربي يُوصَل حروفه ويُعكس، واللاتيني يبقى كما هو
        (يمنع انعكاس الأرقام: 3,692.49 تبقى كما هي).
        """
        try:
            runs = _RUN_RE.findall(str(text))
            out = []
            for run in reversed(runs):
                if _re.match(rf"[{_AR_RANGE}]", run):
                    out.append(_reshaper.reshape(run)[::-1])
                else:
                    out.append(run)
            return "".join(out)
        except Exception:      # noqa: BLE001
            return str(text)

except Exception:              # noqa: BLE001
    def _shape(text: str) -> str:
        return str(text)

# العربية تمرّ بعناية مرة واحدة حسب قدرة البيئة
def ar(text: str) -> str:
    """يهيّئ العربية للرسم: بلا RAQM نشكّلها يدوياً، ومعه نتركها كما هي."""
    if _RAQM:
        return str(text)
    return _shape(text)


def _dir_kwargs() -> dict:
    """وسائط الاتجاه لـ Pillow: تُستخدم فقط عند توفّر RAQM."""
    return {"direction": "rtl", "language": "ar"} if _RAQM else {}


def text_w(d, text: str, font) -> float:
    """عرض النص بعد التهيئة — القياس قبل التشكيل كان يقصّ الوسوم."""
    s = ar(text)
    try:
        return d.textlength(s, font=font, **_dir_kwargs())
    except Exception:          # noqa: BLE001
        return d.textlength(s, font=font)


def draw_text(d, xy, text: str, font, fill, anchor="la") -> None:
    """رسم نص (عربي أو لاتيني) بالاتجاه الصحيح وبلا قصّ."""
    s = ar(text)
    try:
        d.text(xy, s, font=font, fill=fill, anchor=anchor, **_dir_kwargs())
    except Exception:          # noqa: BLE001
        d.text(xy, s, font=font, fill=fill, anchor=anchor)

FONT_CANDIDATES = [
    str(_FONT_DIR / "Tajawal-Bold.ttf"),
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]

# ── لوحة ألوان مطابقة لحِس TradingView الليلي
BG = "#0b1117"
PANEL = "#131c26"
GRID = "#1c2733"
TXT = "#dbe4ee"
DIM = "#8496a8"
UP = "#26a69a"
DOWN = "#ef5350"
GOLD = "#f0b90b"
ACC = "#42a5f5"
SUPPLY = "#ef5350"
DEMAND = "#26a69a"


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
        try:
            return ImageFont.truetype(path, size)
        except (OSError, ValueError):
            continue
    return ImageFont.load_default()


def _fmt(p: float) -> str:
    return f"{p:,.2f}"


def _text_ar(img: Image.Image, xy, text: str, font, fill, anchor="la") -> None:
    """نص عربي صحيح الاتجاه (RAQM) مع تراجع آمن."""
    draw_text(ImageDraw.Draw(img), xy, text, font, fill, anchor)


# ══════════════════════════════════════════════════════════════════
#  المؤشرات (تُحسب داخل الشارت لعرضها بصرياً)
# ══════════════════════════════════════════════════════════════════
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
    gains = losses = 0.0
    for i in range(-period, 0):
        diff = closes[i] - closes[i - 1]
        gains += max(diff, 0.0)
        losses += max(-diff, 0.0)
    n = period
    avg_gain, avg_loss = gains / n, losses / n
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def _atr(candles: list[Candle], period: int = 14) -> float:
    if len(candles) < 2:
        return 0.0
    trs = []
    for i in range(1, len(candles)):
        c, p = candles[i], candles[i - 1]
        trs.append(max(c.h - c.l, abs(c.h - p.c), abs(c.l - p.c)))
    seg = trs[-period:]
    return sum(seg) / len(seg) if seg else 0.0


def _swing_levels(candles: list[Candle], lookback: int | None = None,
                  k: int = 2) -> tuple[list[float], list[float]]:
    """قمم وقيعان التأرجح (fractals) — أساس مناطق البنية."""
    seg = candles[-(lookback or len(candles)):]
    highs, lows = [], []
    for i in range(k, len(seg) - k):
        window = seg[i - k:i + k + 1]
        if seg[i].h == max(c.h for c in window):
            highs.append(round(seg[i].h, 2))
        if seg[i].l == min(c.l for c in window):
            lows.append(round(seg[i].l, 2))
    return highs, lows


# ══════════════════════════════════════════════════════════════════
#  الرسّام
# ══════════════════════════════════════════════════════════════════
def render_chart(
    candles: list[Candle],
    *,
    symbol: str = "XAUUSD",
    timeframe: str = "5m",
    source: str = "",
    zones: dict | None = None,
    title_ar: str = "شارت الذهب",
    price: float | None = None,
    trade: dict | None = None,      # {"entry":..,"sl":..,"tp1":..,"tp2":..,"direction":"BUY"}
    width: int = 1280,
    height: int = 800,
    last_n: int = 110,
) -> bytes:
    """
    يرسم شارتاً بمظهر Forex.com/TradingView ويعيد PNG جاهزاً للإرسال.
    zones: {"demand": [..], "supply": [..], "vwap": float}
    trade: مستويات الصفقة (اختياري) — تُرسم خطوطاً ملوّنة.
    """
    if not candles:
        raise ValueError("لا توجد شموع لرسمها")

    zones = zones or {}
    candles = candles[-last_n:]
    last = candles[-1]
    price = price if price is not None else last.c

    img = Image.new("RGB", (width, height), BG)
    d = ImageDraw.Draw(img)

    # ── الهوامش ───────────────────────────────────────────────────────
    pad_l, pad_r = 16, 104
    top_bar = 62
    price_top = top_bar + 40          # مساحة لسطر مفتاح المؤشرات
    price_h = 420
    price_bot = price_top + price_h
    time_y = price_bot + 8
    rsi_head_y = time_y + 24
    rsi_top = rsi_head_y + 26
    rsi_h = 104
    rsi_bot = rsi_top + rsi_h
    info_bar = 28
    plot_w = width - pad_l - pad_r

    # ══ الشريط العلوي ══════════════════════════════════════════════
    d.rectangle([0, 0, width, top_bar], fill=PANEL)
    d.line([0, top_bar, width, top_bar], fill=GRID, width=1)

    f_sym, f_tag = _font(27), _font(19)
    d.text((pad_l, 13), symbol, font=f_sym, fill=GOLD)
    sym_w = d.textlength(symbol, font=f_sym)
    d.text((pad_l + sym_w + 10, 20), f"· {timeframe.upper()}", font=f_tag, fill=DIM)

    box_w, box_h = 148, 40
    bx0, by0 = width - pad_r - box_w + 6, 11
    # العنوان العربي: نترك له مساحته يمين البطاقة (أو أعلى الصورة إن ضاقت)
    _title_w = text_w(d, title_ar, _font(16))
    _title_x = bx0 - 14
    d.rounded_rectangle([bx0, by0, bx0 + box_w, by0 + box_h], 7,
                        fill=UP if last.c >= last.o else DOWN)
    d.text((bx0 + box_w / 2, by0 + box_h / 2), _fmt(price), font=_font(23),
           fill="#04141a", anchor="mm")
    _text_ar(img, (_title_x, 26), title_ar, _font(16), DIM, anchor="ra")

    # ══ نطاق السعر — من الشموع فقط (مناطق بعيدة تُهمَل) ═══════════
    hi = max(c.h for c in candles)
    lo = min(c.l for c in candles)
    vwap_v = zones.get("vwap") or 0
    if vwap_v and lo <= vwap_v <= hi:
        pass                              # ضمن النطاق أصلاً
    trade_lv = [trade[k] for k in ("entry", "sl", "tp1", "tp2")
                if trade and trade.get(k) and lo - (hi - lo) * 0.5 <= trade[k] <= hi + (hi - lo) * 0.5] if trade else []
    if trade_lv:
        hi, lo = max([hi, *trade_lv]), min([lo, *trade_lv])
    pad_span = max(hi - lo, 0.01) * 0.06
    hi, lo = hi + pad_span, lo - pad_span
    span = hi - lo

    def y_of(p: float) -> float:
        return price_bot - (p - lo) / span * price_h

    def in_plot(p: float) -> bool:
        return lo <= p <= hi

    # ══ الشبكة + شريط الأسعار ══════════════════════════════════════
    grid_n = 6
    for i in range(grid_n + 1):
        p = lo + span * i / grid_n
        y = y_of(p)
        d.line([pad_l, y, pad_l + plot_w, y], fill=GRID, width=1)
        d.text((width - pad_r + 8, y), _fmt(p), font=_font(13), fill=DIM, anchor="lm")

    # ══ مناطق العرض والطلب — فقط القريبة من الحركة الحالية ═════════
    # مستويان فقط: أقرب عرض فوق السعر وأقرب طلب تحته (بلا ازدحام)
    supply_near = sorted(x for x in (zones.get("supply") or []) if x > price and in_plot(x))
    demand_near = sorted((x for x in (zones.get("demand") or []) if x < price and in_plot(x)),
                         reverse=True)
    if supply_near:
        lvl = supply_near[0]
        y = y_of(lvl)
        d.rectangle([pad_l, y - 4, pad_l + plot_w, y + 4], fill="#2a1317")
        d.line([pad_l, y, pad_l + plot_w, y], fill=SUPPLY, width=1)
        _tag = f"عرض {_fmt(lvl)}"
        _tw = text_w(d, _tag, _font(11)) + 10
        d.rectangle([pad_l + 2, y - 9, pad_l + 2 + _tw, y + 2], fill="#2a1317")
        draw_text(d, (pad_l + 2 + _tw / 2, y - 3), _tag, _font(11), "#ff8a8a", anchor="mm")
    if demand_near:
        lvl = demand_near[0]
        y = y_of(lvl)
        d.rectangle([pad_l, y - 4, pad_l + plot_w, y + 4], fill="#0e2622")
        d.line([pad_l, y, pad_l + plot_w, y], fill=DEMAND, width=1)
        _tag = f"طلب {_fmt(lvl)}"
        _tw = text_w(d, _tag, _font(11)) + 10
        d.rectangle([pad_l + 2, y + 3, pad_l + 2 + _tw, y + 14], fill="#0e2622")
        draw_text(d, (pad_l + 2 + _tw / 2, y + 9), _tag, _font(11), "#7fe3d3", anchor="mm")

    # ══ الشموع ═════════════════════════════════════════════════════
    n = len(candles)
    slot = plot_w / max(n, 1)
    body_w = max(2.0, slot * 0.58)
    for i, c in enumerate(candles):
        cx = pad_l + slot * (i + 0.5)
        col = UP if c.c >= c.o else DOWN
        d.line([cx, y_of(c.h), cx, y_of(c.l)], fill=col, width=max(1, int(slot / 11)))
        y1, y2 = y_of(max(c.o, c.c)), y_of(min(c.o, c.c))
        if abs(y2 - y1) < 1.2:
            d.line([cx - body_w / 2, y1, cx + body_w / 2, y1], fill=col, width=2)
        else:
            d.rectangle([cx - body_w / 2, y1, cx + body_w / 2, y2], fill=col)

    # ══ المتوسطات + VWAP ═══════════════════════════════════════════
    closes = [c.c for c in candles]
    ema_vals: dict[int, float] = {}
    for period, colour in ((9, "#ffd54f"), (21, "#4fc3f7"), (50, "#ba68c8")):
        if len(closes) >= period:
            ema = _ema(closes, period)
            ema_vals[period] = ema[-1]
            pts = [(pad_l + slot * (i + 0.5), y_of(v)) for i, v in enumerate(ema)]
            d.line(pts, fill=colour, width=2, joint="curve")

    if vwap_v:
        yv = y_of(vwap_v)
        if price_top < yv < price_bot:
            for x in range(pad_l, pad_l + plot_w, 9):
                d.line([x, yv, x + 4, yv], fill="#90a4ae", width=1)

    # مفتاح المؤشرات — صف أفقي واحد بلا تداخل
    legend_x = pad_l
    for label, colour in (
        *[(f"EMA{p} {_fmt(v)}", c) for (p, v), c in zip(
            sorted(ema_vals.items()), ["#ffd54f", "#4fc3f7", "#ba68c8"])][:3],
        (f"VWAP {_fmt(vwap_v)}", "#b0bec5") if vwap_v else ("", ""),
    ):
        if not label:
            continue
        tw = d.textlength(label, font=_font(13))
        d.text((legend_x, price_top - 22), label, font=_font(13), fill=colour)
        legend_x += tw + 18

    # ══ مستويات الصفقة ═════════════════════════════════════════════
    if trade:
        items = [("tp2", "هدف2", UP), ("tp1", "هدف1", UP),
                 ("entry", "دخول", ACC), ("sl", "وقف", DOWN)]
        placed: list[tuple[float, str, str, float]] = []   # (y, tag, colour, true_y)
        for key, label, colour in items:
            val = trade.get(key)
            if not val or not in_plot(val):
                continue
            y = y_of(val)
            for x in range(pad_l, pad_l + plot_w, 14):     # خط منقّط
                d.line([x, y, x + 7, y], fill=colour, width=2)
            placed.append((y, f"{label} {_fmt(val)}", colour, y))

        # تسلسل عمودي بلا تراكب: نبدأ من الأعلى ونجبر ≥18px بين التسميات
        placed.sort(key=lambda r: r[0])
        last_y = -999.0
        for idx, (y, tag, colour, true_y) in enumerate(placed):
            ty = max(y, last_y + 18)
            ty = min(ty, price_bot - 8)
            last_y = ty
            # صندوق بعرض النص + هامش، ملتصق بالحافة اليمنى للنطاق
            tw = text_w(d, tag, _font(13))
            bw = tw + 14
            bx1 = pad_l + plot_w - 2
            bx0_tag = bx1 - bw
            # خط واصل من السعر الحقيقي إلى التسمية إن أُزحفت
            if abs(ty - true_y) > 2:
                d.line([bx0_tag - 1, true_y, bx0_tag - 1, ty], fill=colour, width=1)
            d.rectangle([bx0_tag, ty - 9, bx1, ty + 9], fill=colour)
            draw_text(d, (bx0_tag + bw / 2, ty), tag, _font(13), "#04141a", anchor="mm")

    # ══ آخر سعر: شارة + خط ═════════════════════════════════════════
    y_last = y_of(price) if in_plot(price) else price_bot
    for x in range(pad_l, pad_l + plot_w, 12):
        d.line([x, y_last, x + 6, y_last], fill=GOLD, width=1)
    d.rectangle([width - pad_r, y_last - 10, width, y_last + 10], fill=GOLD)
    d.text((width - pad_r + 7, y_last), _fmt(price), font=_font(14),
           fill="#101418", anchor="lm")

    # ══ محور الوقت ════════════════════════════════════════════════
    step_n = max(1, n // 6)
    for i in range(step_n, n - step_n // 2, step_n):
        cx = pad_l + slot * (i + 0.5)
        anchor = "ma"
        if cx - pad_l < 28:
            anchor = "la"
        elif pad_l + plot_w - cx < 28:
            anchor = "ra"
        hhmm = datetime.fromtimestamp(candles[i].t, timezone.utc).strftime("%H:%M")
        d.text((cx, time_y), hhmm, font=_font(12), fill=DIM, anchor=anchor)

    # ══ لوحة RSI ═══════════════════════════════════════════════════
    rsi_val = _rsi(closes)
    atr_val = _atr(candles)
    d.text((pad_l, rsi_head_y), f"RSI(14)  {rsi_val:.1f}", font=_font(15), fill=GOLD)
    d.text((pad_l + 140, rsi_head_y), f"ATR(14)  {atr_val:.2f}$", font=_font(15), fill=DIM)
    draw_text(d, (pad_l + 300, rsi_head_y), f"إغلاق {_fmt(last.c)} · افتتاح {_fmt(last.o)}",
              _font(15), DIM)

    d.rectangle([pad_l, rsi_top, pad_l + plot_w, rsi_bot], fill="#0e1620")
    for lvl, colour in ((70, DOWN), (50, GRID), (30, UP)):
        y = rsi_bot - (lvl / 100) * rsi_h
        for x in range(pad_l, pad_l + plot_w, 9):
            d.line([x, y, x + 4, y], fill=colour, width=1)
        d.text((width - pad_r + 8, y), str(lvl), font=_font(11), fill=DIM, anchor="lm")

    series: list[float] = []
    for i in range(15, len(closes) + 1):
        series.append(_rsi(closes[:i]))
    if len(series) >= 2:
        step = plot_w / max(len(series) - 1, 1)
        pts = [(pad_l + step * i, rsi_bot - (v / 100) * rsi_h) for i, v in enumerate(series)]
        d.line(pts, fill=GOLD, width=2, joint="curve")
        y = rsi_bot - (rsi_val / 100) * rsi_h
        d.ellipse([pad_l + plot_w - 4, y - 4, pad_l + plot_w + 4, y + 4], fill=GOLD)

    # ══ الشريط السفلي ══════════════════════════════════════════════
    d.rectangle([0, height - info_bar, width, height], fill=PANEL)
    stamp = datetime.now(timezone.utc).strftime("%H:%M UTC · %d/%m")
    d.text((pad_l, height - info_bar + 7), f"{source}  ·  {stamp}",
           font=_font(13), fill=DIM)
    _text_ar(img, (width - pad_r, height - info_bar + 7),
             "بيانات حقيقية — ليست نصيحة استثمارية", _font(13), DIM, anchor="ra")

    # ══ الترويسة الرأسية للفريمات (محور الوقت) ════════════════════
    for i in range(0, n, max(1, n // 6)):
        c = candles[i]
        hhmm = datetime.fromtimestamp(c.t, timezone.utc).strftime("%H:%M")
        d.text((pad_l + slot * (i + 0.5), price_bot + 6), hhmm,
               font=_font(12), fill=DIM, anchor="ma")

    import io as _io
    buf = _io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
