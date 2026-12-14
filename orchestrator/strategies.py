"""
محرّك الاستراتيجيات — خمس استراتيجيات سكالبينج، كل واحدة محفوظة بقواعدها
الرياضية الدقيقة. هذا هو «العقل» الذي يمنع النموذج اللغوي من اختراع أرقام.

لكل محلل **استراتيجية واحدة فقط** يطبّقها على أرقام حقيقية من السوق:
  1) structure   : كسر البنية BOS / تغيّر الشخصية CHoCH
  2) liquidity   : مناطق العرض/الطلب + VWAP + كنس السيولة
  3) trend       : EMA 9/21/50 مع ارتداد إلى EMA21
  4) momentum    : RSI(14) + دايفرجنس
  5) volatility  : بولينجر 20/2 + ATR + فلتر الجلسات

كل دالة تُعيد Signal كاملاً (دخول/وقف/هدف/ثقة/أسباب) أو WAIT مع سبب.
النتيجة حتمية (deterministic) — نفس البيانات تعطي نفس القرار دائماً.
هذا ما يجعل «كل محلل يعتمد استراتيجية واحدة يفهمها ويحفظها» قابلاً للإثبات.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .chart import Candle, _atr, _rsi, _swing_levels
from .market import MarketSnapshot

BUY, SELL, WAIT = "BUY", "SELL", "WAIT"

MIN_RR = 1.2          # أدنى نسبة ربح/خطر مقبولة للسكالب
SL_ATR = 0.60         # وقف الخسارة = 0.6 × ATR (سكالب قصير)
TP1_R = 1.0           # الهدف الأول = 1R
TP2_R = 1.6           # الهدف الثاني = 1.6R
MAX_HOLD_MIN = 30     # أقصى مدة حمل للصفقة (سكالب)


@dataclass
class Signal:
    role: str
    strategy: str
    direction: str = WAIT
    confidence: int = 0
    entry: float = 0.0
    sl: float = 0.0
    tp1: float = 0.0
    tp2: float = 0.0
    rr: float = 0.0
    reasons: list[str] = field(default_factory=list)
    invalidates: str = ""
    bias: str = ""          # انحياز المحلل حتى لو لم تكتمل شروط الدخول
    extra: dict = field(default_factory=dict)

    @property
    def is_trade(self) -> bool:
        return (self.direction in (BUY, SELL)
                and self.rr >= float(self.extra.get("min_rr", MIN_RR)))

    @property
    def emoji(self) -> str:
        return {"BUY": "🟢", "SELL": "🔴", "WAIT": "⚪"}[self.direction]

    @property
    def direction_ar(self) -> str:
        return {"BUY": "شراء", "SELL": "بيع", "WAIT": "انتظار"}[self.direction]

    def as_text(self) -> str:
        head = f"{self.emoji} <b>{self.direction_ar}</b> — ثقة {self.confidence}%"
        if self.is_trade:
            head += (f"\nدخول <b>{self.entry:,.2f}</b> · وقف <b>{self.sl:,.2f}</b> · "
                     f"هدف1 <b>{self.tp1:,.2f}</b> · هدف2 <b>{self.tp2:,.2f}</b> "
                     f"· R:R {self.rr:.2f}")
        else:
            head += "\nلا صفقة من هذه الزاوية الآن"
        body = "\n".join(f"• {r}" for r in self.reasons[:4])
        tail = f"\n<i>يُبطل التحليل: {self.invalidates}</i>" if self.invalidates else ""
        return f"{head}\n{body}{tail}"


# ══════════════════════════════════════════════════════════════════
#  أدوات مساعدة
# ══════════════════════════════════════════════════════════════════
def _levels(snap: MarketSnapshot) -> tuple[float, float, float]:
    """(دخول، وقف، محسوب) — الدخول عند أفضل سعر متاح فوراً."""
    entry = snap.ask if snap.direction_buy_hint else snap.bid  # type: ignore[attr-defined]
    return entry, 0.0, 0.0


def _build(sig: Signal, snap: MarketSnapshot, direction: str,
           stop_ref: float, conf: int, reasons: list[str],
           invalidates: str, params=None) -> Signal:
    """
    يبني صفقة كاملة من مرجع الوقف باستخدام **معاملات العضو** (قابلة للتطوّر):
      LONG  : SL = stop_ref − SL_ATR×ATR ، TP1 = +TP1_R ، TP2 = +TP2_R
      SHORT : SL = stop_ref + SL_ATR×ATR
    """
    sl_atr = getattr(params, "SL_ATR", SL_ATR) or SL_ATR
    tp1_r = getattr(params, "TP1_R", TP1_R) or TP1_R
    tp2_r = getattr(params, "TP2_R", TP2_R) or TP2_R
    atr = max(snap.atr_5m, 0.10)
    entry = snap.ask if direction == BUY else snap.bid
    if direction == BUY:
        sl = stop_ref - sl_atr * atr
        risk = entry - sl
        tp1, tp2 = entry + tp1_r * risk, entry + tp2_r * risk
    else:
        sl = stop_ref + sl_atr * atr
        risk = sl - entry
        tp1, tp2 = entry - tp1_r * risk, entry - tp2_r * risk

    if risk <= 0.05:
        sig.direction = WAIT
        sig.reasons = reasons + ["المسافة إلى الوقف صفرية — الصفقة غير قابلة للتنفيذ"]
        sig.invalidates = "تقلّص التقلب إلى حد يمنع وضع وقف منطقي"
        return sig

    rr = abs(tp2 - entry) / risk
    min_rr = getattr(params, "MIN_RR", MIN_RR) or MIN_RR
    sig.extra["min_rr"] = min_rr
    sig.extra["max_hold"] = getattr(params, "MAX_HOLD_MIN", MAX_HOLD_MIN) or MAX_HOLD_MIN
    sig.direction = direction
    sig.entry, sig.sl, sig.tp1, sig.tp2 = entry, sl, tp1, tp2
    sig.rr = round(rr, 2)
    sig.confidence = max(10, min(95, conf))
    sig.reasons = reasons
    sig.invalidates = invalidates
    return sig


def _wait(sig: Signal, why: list[str], invalidation: str = "") -> Signal:
    sig.direction = WAIT
    sig.confidence = 0
    sig.reasons = why
    sig.invalidates = invalidation or "ظهور إشارة صريحة من نفس الاستراتيجية"
    return sig


# ══════════════════════════════════════════════════════════════════
#  1) محلل البنية — BOS / CHoCH
# ══════════════════════════════════════════════════════════════════
def structure_signal(snap: MarketSnapshot, params=None) -> Signal:
    """
    القاعدة المحفوظة:
      • ارسم آخر قمتين وقاعين على 5m (تأرجح k=2).
      • BOS صاعد  : إغلاق شمعة 5m فوق آخر قمة تأرجح  → شراء.
      • BOS هابط  : إغلاق شمعة 5m تحت آخر قاع تأرجح  → بيع.
      • الوقف يوضع خلف القاع/القمة المكسورة (0.6 ATR).
      • إن كان السعر داخل النطاق بين القمة والقاع → لا صفقة (انتظار).
    """
    sig = Signal("structure", "كسر البنية (BOS)")
    c5 = snap.candles_5m
    if len(c5) < 25:
        return _wait(sig, ["بيانات غير كافية لحساب البنية"])

    highs, lows = _swing_levels(c5, k=2)
    highs, lows = highs[-4:], lows[-4:]
    if not highs or not lows:
        return _wait(sig, ["لم تتشكل قمم/قيعان تأرجح واضحة بعد"])

    last_close = c5[-1].c
    last_high, last_low = highs[-1], lows[-1]
    atr = max(snap.atr_5m, 0.1)

    if last_close > last_high and last_close - last_high < 1.6 * atr:
        conf = 60 + min(20, int((last_close - last_high) / atr * 12))
        if snap.ema9 > snap.ema21:
            conf += 6
        return _build(sig, snap, BUY, last_low, conf, reasons=[
            f"إغلاق 5m عند {last_close:,.2f} فوق آخر قمة تأرجح {last_high:,.2f} → كسر بنية صاعد (BOS).",
            f"البنية العامة على 5m: {snap.structure()}.",
            f"الوقف خلف القاع المكسور {last_low:,.2f} بمسافة 0.6×ATR ({0.6 * atr:.2f}$).",
            f"ATR {snap.atr_5m:.2f}$ يجعل مسافة الوقف {abs(snap.ask - (last_low - 0.6 * atr)):.2f}$ — مناسبة لسكالب.",
        ], invalidates=f"إغلاق 5m عائداً تحت {last_high:,.2f} يعني كسراً كاذباً (فشل BOS).",
            params=params)

    if last_close < last_low and last_low - last_close < 1.6 * atr:
        conf = 60 + min(20, int((last_low - last_close) / atr * 12))
        if snap.ema9 < snap.ema21:
            conf += 6
        return _build(sig, snap, SELL, last_high, conf, reasons=[
            f"إغلاق 5m عند {last_close:,.2f} تحت آخر قاع تأرجح {last_low:,.2f} → كسر بنية هابط (BOS).",
            f"البنية العامة على 5m: {snap.structure()}.",
            f"الوقف خلف القمة المكسورة {last_high:,.2f} بمسافة 0.6×ATR ({0.6 * atr:.2f}$).",
            f"RSI 5m عند {snap.rsi_5m:.1f} يدعم استمرار الدفع الهابط.",
        ], invalidates=f"إغلاق 5m عائداً فوق {last_low:,.2f} يلغي الكسر الهابط.",
            params=params)

    sig.bias = (BUY if last_close > (last_high + last_low) / 2 else SELL)
    return _wait(sig, [
        f"السعر {last_close:,.2f} محصور بين قاع {last_low:,.2f} وقمة {last_high:,.2f}.",
        "لا يوجد كسر بنية (BOS) صاعد أو هابط على 5m — الدخول هنا دخول داخل نطاق عشوائي.",
        f"المسافة للقمة {last_high - last_close:,.2f}$ وللقاع {last_close - last_low:,.2f}$.",
    ],
        invalidation="كسر أحد الطرفين بإغلاق 5m صريح.")


# ══════════════════════════════════════════════════════════════════
#  2) محلل السيولة — العرض/الطلب + VWAP + الكنس
# ══════════════════════════════════════════════════════════════════
def liquidity_signal(snap: MarketSnapshot, params=None) -> Signal:
    """
    القاعدة المحفوظة:
      • مناطق الطلب = قيعان التأرجح، مناطق العرض = قمم التأرجح.
      • شراء فقط إذا لامس السعر منطقة طلب (ضمن 0.3×ATR) وأغلق فوقها شمعة 5m.
      • بيع فقط إذا لامس السعر منطقة عرض وأغلق تحتها.
      • VWAP يزيد الثقة إذا كان الدخول في اتجاهه (شراء فوق VWAP / بيع تحته).
      • كنس سيولة: قاع أدنى من قاع سابق ثم إغلاق فوقه = إشارة شراء أقوى.
    """
    sig = Signal("liquidity", "العرض/الطلب + VWAP")
    c5 = snap.candles_5m
    if len(c5) < 20:
        return _wait(sig, ["بيانات غير كافية لرسم مناطق السيولة"])

    atr = max(snap.atr_5m, 0.1)
    tol = 0.30 * atr
    price, prev_close = c5[-1].c, c5[-2].c
    vwap = snap.vwap

    demand = [l for l in snap.swing_lows if l <= price + tol]
    supply = [h for h in snap.swing_highs if h >= price - tol]
    d = max(demand) if demand else None
    s = min(supply) if supply else None

    # كنس سيولة هابط: الشمعة السابقة كسرت قاعاً وأغلقت فوقه
    sweep_low = None
    if len(c5) >= 4 and d:
        if c5[-1].l < d and c5[-1].c > d:
            sweep_low = d

    if d is not None and abs(price - d) <= tol and prev_close > d and sweep_low:
        conf = 72
        if price > vwap:
            conf += 8
        return _build(sig, snap, BUY, d, conf, reasons=[
            f"السعر {price:,.2f} عاد فوق منطقة الطلب {d:,.2f} بعد كنس السيولة تحتها "
            f"(قاع الشمعة {c5[-1].l:,.2f}).",
            f"VWAP عند {vwap:,.2f} — السعر {'فوقه' if price > vwap else 'تحته'} "
            f"({'توافق' if price > vwap else 'تعارض أمام الشراء'}).",
            f"الوقف أسفل المنطقة بمسافة 0.6×ATR ({0.6 * atr:.2f}$) — تجاوزه يعني فشل المنطقة.",
            f"السبريد {snap.spread:.2f}$ لا يستهلك أكثر من "
            f"{(snap.spread / max(snap.atr_5m, .1) * 100):.0f}% من ATR — مقبول للسكالب.",
        ], invalidates=f"إغلاق 5m تحت {d:,.2f} يلغي منطقة الطلب ويحوّلها لمقاومة.",
            params=params)

    if s is not None and abs(price - s) <= tol and prev_close < s:
        conf = 70
        if price < vwap:
            conf += 8
        return _build(sig, snap, SELL, s, conf, reasons=[
            f"السعر {price:,.2f} ارتد من منطقة العرض {s:,.2f} وأغلق تحتها.",
            f"VWAP عند {vwap:,.2f} — السعر {'تحته (توافق للبيع)' if price < vwap else 'فوقه (تعارض)'}.",
            f"الوقف أعلى المنطقة بمسافة 0.6×ATR ({0.6 * atr:.2f}$).",
            f"أقرب منطقة طلب داعمة: "
            f"{min([l for l in snap.swing_lows if l < price], default=price - 3 * atr):,.2f}$.",
        ], invalidates=f"إغلاق 5m فوق {s:,.2f} يلغي منطقة العرض.",
            params=params)

    sig.bias = BUY if price > vwap else SELL
    d_txt = (f"أقرب طلب {d:,.2f}$ (يبعد {price - d:,.2f}$)" if d is not None
             else "لا توجد منطقة طلب تحته")
    s_txt = (f"أقرب عرض {s:,.2f}$ (يبعد {s - price:,.2f}$)" if s is not None
             else "لا توجد منطقة عرض فوقه")
    return _wait(sig, [
        f"السعر {price:,.2f} ليس على حدود منطقة سيولة قابلة للتداول.",
        f"{d_txt} · {s_txt}",
        f"الشرط: لمس المنطقة بمسافة ≤ {tol:,.2f}$ (0.3×ATR) مع إغلاق تأكيدي.",
    ],
        invalidation="وصول السعر لمنطقة مع إغلاق تأكيدي.")


# ══════════════════════════════════════════════════════════════════
#  3) محلل الاتجاه — EMA 9/21/50
# ══════════════════════════════════════════════════════════════════
def trend_signal(snap: MarketSnapshot, params=None) -> Signal:
    """
    القاعدة المحفوظة:
      • الترتيب الصاعد: EMA9 > EMA21 > EMA50  →  نبحث عن شراء فقط.
      • الترتيب الهابط: EMA9 < EMA21 < EMA50  →  نبحث عن بيع فقط.
      • الشرط الثاني: ارتداد السعر إلى EMA21 (ضمن 0.5×ATR) ثم إغلاق في اتجاه الترتيب.
      • لا صفقة إذا كانت الثلاثة متشابكة (سوق عرضي).
    """
    sig = Signal("trend", "EMA 9/21/50 مع ارتداد")
    c5 = snap.candles_5m
    if len(c5) < 55:
        return _wait(sig, ["بيانات أقل من 55 شمعة — لا يمكن حساب EMA50 بثقة"])

    e9, e21, e50 = snap.ema9, snap.ema21, snap.ema50
    atr = max(snap.atr_5m, 0.1)
    price = c5[-1].c
    dist21 = abs(price - e21)

    if e9 > e21 > e50:
        if dist21 <= 0.5 * atr and c5[-1].c > c5[-1].o:
            conf = 74 if price > e50 else 66
            return _build(sig, snap, BUY, min(c5[-1].l, e21), conf, reasons=[
                f"ترتيب صاعد مؤكد: EMA9 {e9:,.2f} > EMA21 {e21:,.2f} > EMA50 {e50:,.2f}.",
                f"السعر {price:,.2f} ارتد إلى EMA21 بمسافة {dist21:,.2f}$ (≤ 0.5×ATR) "
                f"وأغلق شمعة خضراء.",
                "الدخول مع الترند بعد تصحيح — أعلى نسبة نجاح في السكالب.",
                f"اتجاه 1H: {snap.trend_1h}.",
            ], invalidates=f"إغلاق 5m تحت EMA50 ({e50:,.2f}) يقلب الترتيب ويلغي الإشارة.",
                params=params)
        return _wait(sig, [
            f"الترتيب صاعد (EMA9 {e9:,.2f} > EMA21 {e21:,.2f} > EMA50 {e50:,.2f}) لكن السعر "
            f"يبعد {dist21:,.2f}$ عن EMA21 — دخول الآن مطاردة سعرية لا ارتداد.",
            f"ننتظر عودة السعر إلى {e21:,.2f} (منطقة {e21 - 0.5 * atr:,.2f}–{e21 + 0.5 * atr:,.2f}).",
        ],
        invalidation="وصول السعر لمنطقة EMA21 مع إغلاق صاعد.")

    if e9 < e21 < e50:
        if dist21 <= 0.5 * atr and c5[-1].c < c5[-1].o:
            conf = 74 if price < e50 else 66
            return _build(sig, snap, SELL, max(c5[-1].h, e21), conf, reasons=[
                f"ترتيب هابط مؤكد: EMA9 {e9:,.2f} < EMA21 {e21:,.2f} < EMA50 {e50:,.2f}.",
                f"السعر {price:,.2f} ارتد إلى EMA21 بمسافة {dist21:,.2f}$ وأغلق شمعة حمراء.",
                "البيع مع الترند الهابط بعد تصحيح.",
                f"اتجاه 1H: {snap.trend_1h}.",
            ], invalidates=f"إغلاق 5m فوق EMA50 ({e50:,.2f}) يلغي الإشارة.",
                params=params)
        return _wait(sig, [
            f"الترتيب هابط لكن السعر يبعد {dist21:,.2f}$ عن EMA21 — لا ارتداد بعد.",
            f"ننتظر عودة السعر إلى {e21:,.2f}.",
        ],
        invalidation="وصول السعر لمنطقة EMA21 مع إغلاق هابط.")

    sig.bias = BUY if price > e21 else SELL
    return _wait(sig, [
        f"المتوسطات متشابكة: EMA9 {e9:,.2f} / EMA21 {e21:,.2f} / EMA50 {e50:,.2f}.",
        "تشابك المتوسطات = سوق عرضي؛ استراتيجية الاتجاه لا تعمل هنا إطلاقاً.",
    ],
        invalidation="ترتيب واضح للمتوسطات الثلاثة.")


# ══════════════════════════════════════════════════════════════════
#  4) محلل الزخم — RSI + دايفرجنس
# ══════════════════════════════════════════════════════════════════
def _rsi_series(candles: list[Candle], period: int = 14) -> list[float]:
    out: list[float] = []
    for i in range(period, len(candles) + 1):
        out.append(_rsi([c.c for c in candles[:i]], period))
    return out


def momentum_signal(snap: MarketSnapshot, params=None) -> Signal:
    """
    القاعدة المحفوظة:
      • شراء: RSI ≤ 30 ثم يبدأ بالصعود (rsi[-1] > rsi[-2]).
      • بيع  : RSI ≥ 70 ثم يبدأ بالهبوط.
      • دايفرجنس صاعد: قاع سعري أدنى + قاع RSI أعلى → شراء.
      • دايفرجنس هابط: قمة سعرية أعلى + قمة RSI أدنى → بيع.
      • RSI بين 40 و 60 = منطقة صامتة → لا صفقة.
    """
    sig = Signal("momentum", "RSI 14 + دايفرجنس")
    c5 = snap.candles_5m
    if len(c5) < 40:
        return _wait(sig, ["بيانات غير كافية لسلسلة RSI"])

    rsis = _rsi_series(c5[-60:])
    if len(rsis) < 6:
        return _wait(sig, ["سلسلة RSI قصيرة جداً"])

    r, r_prev = rsis[-1], rsis[-2]
    max(snap.atr_5m, 0.1)
    c5[-1].c

    # دايفرجنس بسيط: آخر قاعين سعريين مقابل RSI عند نفس المواضع
    lows_idx: list[int] = []
    seg = c5[-30:]
    for i in range(2, len(seg) - 2):
        if seg[i].l <= seg[i - 1].l and seg[i].l <= seg[i + 1].l:
            lows_idx.append(i)
    bull_div = False
    if len(lows_idx) >= 2:
        a, b = lows_idx[-2], lows_idx[-1]
        off = len(c5) - len(seg)
        ra = _rsi([c.c for c in c5[: off + a + 1]], 14)
        rb = _rsi([c.c for c in c5[: off + b + 1]], 14)
        bull_div = seg[b].l < seg[a].l and rb > ra + 2

    highs_idx: list[int] = []
    for i in range(2, len(seg) - 2):
        if seg[i].h >= seg[i - 1].h and seg[i].h >= seg[i + 1].h:
            highs_idx.append(i)
    bear_div = False
    if len(highs_idx) >= 2:
        a, b = highs_idx[-2], highs_idx[-1]
        off = len(c5) - len(seg)
        ra = _rsi([c.c for c in c5[: off + a + 1]], 14)
        rb = _rsi([c.c for c in c5[: off + b + 1]], 14)
        bear_div = seg[b].h > seg[a].h and rb < ra - 2

    if (r <= 32 and r > r_prev) or bull_div:
        conf = 66 + (10 if r <= 25 else 0) + (10 if bull_div else 0)
        low = min(c5[-3:], key=lambda x: x.l).l
        why = [f"RSI(14) على 5m = {r:.1f} (السابق {r_prev:.1f}) — "
               f"{'تشبع بيعي بدأ بالانعكاس' if r <= 32 else 'منطقة متوسطة'}."]
        if bull_div:
            why.append("دايفرجنس صاعد: قاع سعري أدنى مقابل قاع RSI أعلى — ضعف البائعين.")
        why.append(f"الشمعة الأخيرة: إغلاق {c5[-1].c:,.2f} مقابل افتتاح {c5[-1].o:,.2f}.")
        why.append("الهدف الأول عند 1R — سكالب ارتدادي قصير لا انعكاس ترند.")
        return _build(sig, snap, BUY, low, conf, reasons=why, invalidates=f"هبوط RSI تحت {r_prev:.0f} مرة أخرى مع قاع سعري جديد.",
                      params=params)

    if (r >= 68 and r < r_prev) or bear_div:
        conf = 66 + (10 if r >= 75 else 0) + (10 if bear_div else 0)
        high = max(c5[-3:], key=lambda x: x.h).h
        why = [f"RSI(14) على 5m = {r:.1f} (السابق {r_prev:.1f}) — "
               f"{'تشبع شرائي بدأ بالانعكاس' if r >= 68 else 'منطقة متوسطة'}."]
        if bear_div:
            why.append("دايفرجنس هابط: قمة سعرية أعلى مقابل قمة RSI أدنى — ضعف المشترين.")
        why.append(f"الزخم آخر 30 دقيقة: {snap.momentum(6):+.2f}$.")
        why.append("وقف قريب (0.6×ATR) لأن الارتداد قد يفشل سريعاً.")
        return _build(sig, snap, SELL, high, conf, reasons=why, invalidates=f"صعود RSI فوق {r_prev:.0f} مع قمة سعرية جديدة.",
                      params=params)

    sig.bias = BUY if r > 55 else SELL if r < 45 else ""
    return _wait(sig, [
        f"RSI(14) = {r:.1f} — داخل المنطقة الصامتة (40–60) أو بلا انعكاس مؤكد.",
        f"لا دايفرجنس {'صاعد' if not bull_div else ''}{' ولا هابط' if not bear_div else ''} "
        f"صالح على آخر 30 شمعة.",
        f"الزخم آخر 30 دقيقة {snap.momentum(6):+.2f}$ لا يعطي أفضلية لأي اتجاه.",
    ], invalidation="وصول RSI إلى ≤32 أو ≥68 ثم انعكاسه، أو ظهور دايفرجنس.")


# ══════════════════════════════════════════════════════════════════
#  5) محلل التقلب — بولينجر + ATR + الجلسات
# ══════════════════════════════════════════════════════════════════
def _bollinger(candles: list[Candle], period: int = 20, mult: float = 2.0):
    closes = [c.c for c in candles[-period:]]
    if len(closes) < period:
        return None, None, None
    mid = sum(closes) / period
    var = sum((c - mid) ** 2 for c in closes) / period
    sd = math.sqrt(var)
    return mid - mult * sd, mid, mid + mult * sd


def _session_ok(session: str) -> tuple[bool, str]:
    """فلتر الجلسات: السكالب يحتاج سيولة. آسيا ضيقة، والإغلاق ميت."""
    if session.startswith("آسيا"):
        return False, "جلسة آسيا: سيولة منخفضة ونطاقات ضيقة تزيد الكسر الكاذب."
    if session.startswith("إغلاق"):
        return False, "إغلاق نيويورك: السيولة تتراجع والسبريد يتمدد — لا سكالب."
    return True, f"{session}: سيولة كافية للسكالب."


def volatility_signal(snap: MarketSnapshot, params=None) -> Signal:
    """
    القاعدة المحفوظة:
      • بولينجر 20/2: لمس الحد السفلي + ATR غير متوسّع → شراء ارتداد.
                        لمس الحد العلوي → بيع ارتداد.
      • فلتر 1: إذا كان ATR الحالي > 1.6 × متوسط ATR (آخر 30) → لا صفقة (انفجار تقلب/خبر).
      • فلتر 2: خارج جلسات لندن/نيويورك/التداخل → لا صفقة.
    """
    sig = Signal("volatility", "بولينجر + ATR + الجلسات")
    c5 = snap.candles_5m
    if len(c5) < 30:
        return _wait(sig, ["بيانات غير كافية لحساب بولينجر"])

    lower, mid, upper = _bollinger(c5)
    if lower is None:
        return _wait(sig, ["تعذّر حساب بولينجر"])

    atr_hist = _atr(c5[-30:])
    ratio = snap.atr_5m / max(atr_hist, 0.05)
    ok_session, sess_note = _session_ok(snap.session)
    price = c5[-1].c

    if ratio > 1.6:
        return _wait(sig, [
            f"ATR الحالي {snap.atr_5m:.2f}$ = {ratio:.1f}× متوسط آخر 30 شمعة.",
            "تقلب منفجر (خبر/انزلاق) — السكالب في هذا الوضع خسارة سبريد مضمونة.",
            sess_note,
        ], invalidation="عودة ATR إلى أقل من 1.3× من متوسطه.")

    if not ok_session:
        return _wait(sig, [
            f"النطاق اليومي ضيق: عرض البولينجر {(upper - lower):.2f}$.",
            sess_note,
            f"السعر {price:,.2f} داخل النطاق — لا حافة إحصائية الآن.",
        ], invalidation="دخول جلسة لندن أو نيويورك.")

    if price <= lower + 0.15 * (upper - lower) and c5[-1].c > c5[-1].o:
        conf = 68 if 0.8 <= ratio <= 1.2 else 60
        return _build(sig, snap, BUY, c5[-1].l, conf, reasons=[
            f"السعر {price:,.2f} على الحد السفلي لبولينجر ({lower:,.2f}) مع إغلاق أخضر.",
            f"عرض النطاق {(upper - lower):.2f}$ وATR {snap.atr_5m:.2f}$ — احتواء منطقي للحركة.",
            sess_note,
            "الهدف عند الوسط (Mid) عملياً = 1R+ في معظم الحالات.",
        ], invalidates=f"إغلاق 5m تحت {lower:,.2f} يعني انفجار تقلب لا ارتداد.",
            params=params)

    if price >= upper - 0.15 * (upper - lower) and c5[-1].c < c5[-1].o:
        conf = 68 if 0.8 <= ratio <= 1.2 else 60
        return _build(sig, snap, SELL, c5[-1].h, conf, reasons=[
            f"السعر {price:,.2f} على الحد العلوي لبولينجر ({upper:,.2f}) مع إغلاق أحمر.",
            f"عرض النطاق {(upper - lower):.2f}$ وATR {snap.atr_5m:.2f}$.",
            sess_note,
            f"المتوسط (Mid) عند {mid:,.2f} هو الهدف المنطقي الأول.",
        ], invalidates=f"إغلاق 5m فوق {upper:,.2f} يعني انفجار تقلب صاعد.",
            params=params)

    pos = (price - lower) / max(upper - lower, 1e-9)
    sig.bias = ""       # محلل التقلب لا ينحاز — وظيفته الفيتو والفلترة
    return _wait(sig, [
        f"السعر {price:,.2f} في منتصف بولينجر (الموضع {pos * 100:.0f}% داخل النطاق).",
        f"الحدود: {lower:,.2f} – {upper:,.2f}. لا حافة عند الوسط.",
        sess_note,
    ],
        invalidation="وصول السعر إلى أحد الحدين بإغلاق تأكيدي.")


# ══════════════════════════════════════════════════════════════════
#  الواجهة الموحّدة
# ══════════════════════════════════════════════════════════════════
STRATEGIES = {
    "structure": structure_signal,
    "liquidity": liquidity_signal,
    "trend": trend_signal,
    "momentum": momentum_signal,
    "volatility": volatility_signal,
}


def evaluate_all(snap: MarketSnapshot, params_map: dict | None = None) -> dict[str, Signal]:
    """
    يشغّل الاستراتيجيات الخمس — كل واحدة معزولة تماماً عن الأخرى،
    وبمعاملاتها الخاصة (params_map) التي طوّرها كل عضو بنفسه.
    """
    out: dict[str, Signal] = {}
    params_map = params_map or {}
    for key, fn in STRATEGIES.items():
        try:
            out[key] = fn(snap, params_map.get(key))
        except Exception:  # noqa: BLE001
            sig = Signal(key, key)
            sig.direction = WAIT
            sig.reasons = ["تعذّر تطبيق الاستراتيجية على هذه البيانات — امتناع آمن."]
            out[key] = sig
    return out


@dataclass
class Consensus:
    """نتيجة الإجماع: صفقة واحدة أو قرار صريح بعدم التداول."""
    direction: str
    trade: bool
    votes: dict[str, str]
    agree: list[str]
    oppose: list[str]
    abstain: list[str]
    confidence: int
    entry: float = 0.0
    sl: float = 0.0
    tp1: float = 0.0
    tp2: float = 0.0
    rr: float = 0.0
    reason: str = ""

    def line(self) -> str:
        d = {"BUY": "شراء", "SELL": "بيع", "NO_TRADE": "لا تداول"}[self.direction]
        return (f"{'🟢' if self.direction == 'BUY' else '🔴' if self.direction == 'SELL' else '🚫'}"
                f" <b>{d}</b> — إجماع {len(self.agree)}/5 (ثقة {self.confidence}%)")


def reach_consensus(signals: dict[str, Signal],
                    veto_roles: tuple[str, ...] = ("volatility",),
                    min_bias: int = 3,
                    weights: dict[str, float] | None = None) -> Consensus:
    """
    قاعدة الإجماع الاحترافية (تريغر + توافق + فيتو):

      ① الفيتو: محلل التقلب يملك حق النقض — تقلّب منفجر أو جلسة ميتة ⇒ لا تداول.
      ② التريغر: يجب أن يوجد صفقة كاملة الأركان من محلل واحد على الأقل.
      ③ لا معارضة: أي محلل يعطي إشارة صفقة في الاتجاه المضاد ⇒ لا تداول فوراً.
      ④ التوافق: ≥ ٣ من ٥ محللين انحيازهم مع الاتجاه (حتى لو لم يكتمل تريغرهم).
      ⑤ المستويات: من أفضل صفقة مكتملة (أضيق وقف وأفضل R:R).

    الامتناع بلا معارضة مسموح ومُسجّل — لكن لا صفقة مع خصم صريح أو بلا توافق.

    `weights`: أوزان يتعلّمها المدير من دقّة كل محلل (1.0 = محايد). الصوت المُثبت
    أثقل من الصوت المُخمّن. المطلوب أن يبقى التوافق 3 أصوات بحدّه الأدنى، لكنه
    يُقاس بالوزن لا بالعدد فقط — فلا يستطيع صوت ضعيف واحد حجب إجماع راسخ.
    """
    w = weights or {}
    votes = {k: s.direction for k, s in signals.items()}
    buys = [k for k, v in votes.items() if v == BUY]
    sells = [k for k, v in votes.items() if v == SELL]
    waits = [k for k, v in votes.items() if v == WAIT]

    def no_trade(reason: str, agree=None, oppose=None) -> Consensus:
        return Consensus("NO_TRADE", False, votes, agree or [], oppose or [],
                         waits, 0, reason=reason)

    # ① الفيتو
    for role in veto_roles:
        s = signals.get(role)
        if s and s.direction == WAIT:
            strong = any(("انفجار" in r) or ("إغلاق نيويورك" in r) or ("آسيا" in r)
                         for r in s.reasons)
            if strong:
                return no_trade("محلل التقلب استخدم حق النقض: "
                                + " ".join(s.reasons[:2]), oppose=[role])

    # ③ تعارض التريغر
    if buys and sells:
        return no_trade(
            f"تعارض صريح: {len(buys)} إشارة شراء مقابل {len(sells)} إشارة بيع — "
            "الدخول هنا يعني مخالفة نصف الفريق.", agree=buys, oppose=sells)

    direction = BUY if buys else SELL if sells else WAIT
    if direction == WAIT:
        return no_trade("لا توجد إشارة دخول مكتملة من أي استراتيجية في هذه اللحظة "
                        f"(الامتناع: {len(waits)}/5). الشرط: تريغر واحد على الأقل.")

    # ② تريغر مكتمل الأركان
    trades = [signals[k] for k in (buys if direction == BUY else sells)
              if signals[k].is_trade]
    if not trades:
        return no_trade("الإشارة موجودة لكن أركان الصفقة غير مكتملة "
                        "(وقف/هدف/نسبة عائد-خطر غير مقبولة).")

    # ④ التوافق: الانحياز مع الاتجاه — عدّاً ووزناً
    biased = [k for k, s in signals.items()
              if (s.bias == direction or s.direction == direction)]
    weight_sum = sum(w.get(k, 1.0) for k in biased)
    if len(biased) < min_bias or weight_sum < min_bias * 0.85:
        return no_trade(
            f"التوافق غير كافٍ: {len(biased)}/5 محللاً فقط يميل مع "
            f"{'الشراء' if direction == BUY else 'البيع'} "
            f"(المطلوب {min_bias} · الوزن {weight_sum:.2f}). لا صفقة على توافق هشّ.",
            agree=biased, oppose=[])

    best = min(trades, key=lambda s: abs(s.entry - s.sl))
    conf = int(sum(s.confidence for s in trades) / len(trades))
    conf += 6 if len(biased) == 5 else 3 if len(biased) >= 4 else 0
    conf += int(max(-4, min(4, (weight_sum - len(biased)) * 8)))   # مكافأة الوزن
    agree = sorted(set(biased) | set(buys if direction == BUY else sells))
    reason = (f"توافق {len(agree)}/5 محللاً على "
              f"{'الشراء' if direction == BUY else 'البيع'} "
              f"({len(trades)} بتريغر مكتمل · {len(waits)} بلا تريغر لكن غير معارض"
              + (f" · الوزن {weight_sum:.2f}" if weights else "") + ")")
    return Consensus(direction, True, votes, agree, [], waits,
                     min(95, conf), best.entry, best.sl, best.tp1, best.tp2,
                     best.rr, reason)
