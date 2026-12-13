"""
توليد الصور الرمزية للبوتات الستة — Pillow فقط، بدون أي اعتماد خارجي.
كل صورة: هوية بصرية مميزة + اسم البوت + استراتيجيته بالعربية والإنجليزية.
تُحفظ في assets/avatars/<role>.png بمقاس 512×512 (مقبول لدى تلغرام).
"""
from __future__ import annotations

import math
import pathlib

from PIL import Image, ImageDraw, ImageFont

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "avatars"
S = 512

FONT_AR = ROOT / "assets" / "fonts" / "Tajawal-Bold.ttf"
FONT_LAT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def F(size: int, latin: bool = False):
    path = FONT_LAT if latin else (FONT_AR if FONT_AR.exists() else FONT_LAT)
    return ImageFont.truetype(str(path), size)


def ar(draw, xy, text, font, fill, anchor="mm"):
    try:
        draw.text(xy, text, font=font, fill=fill, anchor=anchor,
                  direction="rtl", language="ar")
    except Exception:  # noqa: BLE001
        draw.text(xy, text, font=font, fill=fill, anchor=anchor)


def radial(size, inner, outer):
    img = Image.new("RGB", (size, size))
    px = img.load()
    c = (size - 1) / 2
    for y in range(size):
        for x in range(size):
            t = min(1.0, math.hypot(x - c, y - c) / (c * 1.05))
            px[x, y] = tuple(int(inner[i] + (outer[i] - inner[i]) * t) for i in range(3))
    return img


def fit(draw, text, size, max_w, latin=False, start=None):
    """يقلّص حجم الخط حتى يدخل النص داخل عرض الصورة."""
    f = F(start or size, latin)
    while draw.textlength(text, font=f) > max_w and (start or size) > 9:
        size -= 1
        f = F(size, latin)
    return f, size


def candles_icon(d: ImageDraw.ImageDraw, cx, cy, up=(46, 220, 140), dn=(255, 88, 96)):
    """شمعتان صاعدتان وشمعتان هابطتان — رمز التداول الموحّد."""
    for dx, o, c in ((-46, 0.55, 0.80), (-14, 0.78, 0.34), (18, 0.62, 0.28), (50, 0.40, 0.66)):
        col = up if c > o else dn
        top, bot = cy - 78 * (1 - c) + 20, cy + 78 * (1 - o) - 20
        d.rounded_rectangle([cx + dx - 13, min(top, bot), cx + dx + 13, max(top, bot)], 5, fill=col)
        d.line([cx + dx, min(top, bot) - 16, cx + dx, max(top, bot) + 16], fill=col, width=3)


SPECS = [
    # (role, ring color, accent, name_ar, name_en, strategy_ar, strategy_en)
    ("manager", (250, 204, 21), (28, 28, 34), "مدير مكتب الذهب", "GOLD DESK MANAGER",
     "قيادة النقاش والإجماع", "ORCHESTRATES THE DEBATE"),
    ("structure", (56, 189, 248), (10, 30, 52), "محلل البنية", "STRUCTURE",
     "قيعان وقمم · HH/HL", "MARKET STRUCTURE"),
    ("liquidity", (16, 185, 129), (6, 32, 26), "محلل السيولة", "LIQUIDITY",
     "عرض وطلب + VWAP", "SUPPLY · DEMAND · VWAP"),
    ("trend", (168, 130, 255), (24, 16, 46), "محلل الاتجاه", "TREND",
     "EMA 9/21/50 وعبورها", "EMA 9-21-50 PULLBACK"),
    ("momentum", (251, 146, 60), (44, 22, 8), "محلل الزخم", "MOMENTUM",
     "RSI + دايفرجنس", "RSI + DIVERGENCE"),
    ("volatility", (244, 63, 94), (44, 10, 22), "محلل التقلب", "VOLATILITY",
     "ATR وبولينجر والجلسات", "ATR · BOLLINGER BANDS"),
]


def build(role, ring, bg, name_ar, name_en, strat_ar, strat_en):
    img = radial(S, tuple(min(255, int(c * 1.5) + 12) for c in bg), bg).convert("RGBA")
    ov = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    # إطار دائري مزدوج
    d.ellipse([14, 14, S - 14, S - 14], outline=ring + (255,), width=7)
    d.ellipse([30, 30, S - 30, S - 30], outline=ring + (70,), width=2)

    # توهّج خلفي
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([96, 88, S - 96, 300], fill=ring + (34,))
    ov = Image.alpha_composite(ov, glow)
    d = ImageDraw.Draw(ov)

    # شموع في المنتصف العلوي
    candles_icon(d, S // 2, 168)

    # خط فاصل
    d.line([92, 268, S - 92, 268], fill=ring + (110,), width=2)

    # الاسم العربي + الإنجليزي
    MAX_W = 372
    f_ar, _ = fit(d, name_ar, 40, MAX_W)
    ar(d, (S // 2, 305), name_ar, f_ar, (255, 255, 255, 255))
    f_en, _ = fit(d, name_en, 21, MAX_W, latin=True)
    d.text((S // 2, 348), name_en, font=f_en, fill=ring + (255,), anchor="mm")

    # الاستراتيجية
    f_sa, _ = fit(d, strat_ar, 23, MAX_W)
    ar(d, (S // 2, 394), strat_ar, f_sa, (232, 236, 244, 240))
    f_se, _ = fit(d, strat_en, 15, MAX_W, latin=True)
    d.text((S // 2, 428), strat_en, font=f_se,
           fill=(214, 220, 232, 205), anchor="mm")

    # شارة XAUUSD
    d.rounded_rectangle([S // 2 - 74, 448, S // 2 + 74, 486], 19, fill=ring + (235,))
    d.text((S // 2, 467), "XAUUSD", font=F(23, latin=True), fill=bg + (255,), anchor="mm")

    final = Image.alpha_composite(img, ov).convert("RGB")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{role}.png"
    final.save(path, "PNG", optimize=True)
    return path


if __name__ == "__main__":
    for spec in SPECS:
        print("✅", build(*spec))
