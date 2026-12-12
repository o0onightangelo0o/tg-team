"""
تحميل ملف .env دون أي مكتبة خارجية (لا يعتمد على python-dotenv).

السبب: إن غاب python-dotenv تُهمَل متغيرات .env بصمت — عيب خطير يظهر
كأن «التوكنات لم تُقرأ». هذا المُحمّل مضمون ومُختبَر.
"""
from __future__ import annotations

import os
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_env(path: str | Path | None = None, *, override: bool = False) -> dict[str, str]:
    """يقرأ ملف .env ويضبط متغيرات البيئة. يعيد ما تم تحميله."""
    p = Path(path) if path else DEFAULT_PATH
    loaded: dict[str, str] = {}
    if not p.exists():
        return loaded

    raw = p.read_text(encoding="utf-8-sig")  # يتعامل مع BOM من محررات ويندوز
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        # إزالة علامات التنصيص المحيطة (شائعة عند اللصق من محررات)
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        # حذف التعليق في نهاية السطر إن لم يكن داخل تنصيص
        if " #" in value and not value.startswith(("'", '"')):
            value = value.split(" #", 1)[0].strip()
        if not key:
            continue
        loaded[key] = value
        if override or key not in os.environ:
            os.environ[key] = value
    return loaded


def mask(secret: str) -> str:
    """إخفاء آمن للطباعة: 123456789:AAHxyz… → 1234…xyz"""
    if not secret:
        return "—"
    if len(secret) <= 12:
        return secret[:3] + "…"
    return f"{secret[:6]}…{secret[-4:]}"
