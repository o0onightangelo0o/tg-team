#!/usr/bin/env python3
"""
تطبيق هوية مكتب الذهب على البوتات الستة في تيليجرام:
  • الاسم الظاهر (setMyName)
  • الوصف المختصر (setMyDescription)
  • الصورة الرمزية (setMyProfilePhoto)
  • أوامر المدير (setMyCommands)

التشغيل:
    python set_identity.py            # يطبّق كل شيء
    python set_identity.py --check    # يعرض الحالة فقط بلا تغيير
"""
from __future__ import annotations

import asyncio
import json
import pathlib
import sys

from orchestrator.config import settings
from orchestrator.roles import AGENTS, MANAGER_NAME
from orchestrator.telegram_client import TelegramBot, TelegramError

ROOT = pathlib.Path(__file__).resolve().parent
AVATARS = ROOT / "assets" / "avatars"

MANAGER_DESC = (
    "مكتب تحليل سكالبينج الذهب XAUUSD — كل ساعة: شارت، نقاش خمسة محللين، "
    "ثم قرار واحد: صفقة سكالب كاملة أو لا تداول."
)
MANAGER_SHORT = "مكتب سكالبينج الذهب XAUUSD — قرار واحد كل ساعة"

COMMANDS = [
    {"command": "run", "description": "دورة تحليل كاملة الآن"},
    {"command": "chart", "description": "شارت الذهب اللحظي"},
    {"command": "price", "description": "السعر والمؤشرات"},
    {"command": "last", "description": "آخر قرار صادر"},
    {"command": "perf", "description": "أداء المكتب"},
    {"command": "agents", "description": "المحللون واستراتيجياتهم"},
    {"command": "verify", "description": "فحص جاهزية النظام"},
    {"command": "help", "description": "المساعدة"},
]


async def apply(check_only: bool = False) -> int:
    bots = [(("manager", f"{MANAGER_NAME} 🏛️", MANAGER_DESC,
              MANAGER_SHORT, "manager.png"))]
    for a in AGENTS:
        bots.append((a.key, f"{a.name_ar} {a.emoji}",
                     f"{a.title_ar} — استراتيجية: {a.strategy_ar}",
                     # الوصف القصير «About» — يُحدَّث بدالة منفصلة في تيليجرام
                     f"{a.emoji} {a.strategy_ar} على الذهب",
                     f"{a.avatar}.png"))

    failures = 0
    for key, name, desc, short, avatar in bots:
        token = settings.token_for(key)
        if not token:
            print(f"⛔ {key}: لا يوجد توكن")
            failures += 1
            continue
        tg = TelegramBot(key, token)
        try:
            me = await tg.get_me()
            old_short = await tg.get_my_short_description()
            print(f"\n▸ {key} @{me.get('username')}  (الحالي: {me.get('first_name')})")
            if old_short:
                print(f"  ℹ️ About القديم: {old_short[:60]}")
            if check_only:
                continue
            r = await tg.set_my_name(name)
            print(f"  ✅ الاسم: {name}  ({r})")
            if desc:
                await tg.set_my_description(desc)
                print(f"  ✅ الوصف الطويل: {desc[:55]}…")
            if short:
                await tg.set_my_short_description(short)
                print(f"  ✅ الوصف القصير (About): {short}")
            png_path = AVATARS / avatar
            if png_path.exists():
                await tg.set_profile_photo(png_path.read_bytes(), avatar)
                print(f"  ✅ الصورة الرمزية: {avatar}")
            else:
                print(f"  ⚠️ لا توجد صورة: {png_path}")
            if key == "manager":
                await tg.set_my_commands(COMMANDS)
                print(f"  ✅ الأوامر: {len(COMMANDS)}")
            await asyncio.sleep(1.5)   # احترام حدود تيليجرام
        except TelegramError as exc:
            print(f"  ❌ {str(exc)[:160]}")
            failures += 1
    return failures


async def main() -> None:
    check = "--check" in sys.argv
    print("═══ هوية مكتب الذهب ═══" + (" (فحص فقط)" if check else ""))
    fails = await apply(check_only=check)
    print("\n" + ("✅ اكتمل تطبيق الهوية على كل البوتات." if not fails
                  else f"⚠️ فشل {fails} بوتاً — راجع الرسائل أعلاه."))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    asyncio.run(main())
