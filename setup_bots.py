#!/usr/bin/env python3
"""
تهيئة هوية البوتات الستة آلياً عبر Telegram Bot API — بلا أي عمل يدوي.

لكل بوت:
  • الاسم الظاهر (setMyName)
  • الوصف القصير (setMyShortDescription) — يظهر في قائمة الأعضاء
  • الوصف الكامل (setMyDescription) — يظهر قبل /start
  • قائمة الأوامر (setMyCommands) — زر «/» داخل تيليجرام
  • الصورة الرمزية: لا يمكن رفعها عبر Bot API (قيد تيليجرام — تُضبط من BotFather
    بـ /setuserpic إن رغبت؛ النظام يعمل تماماً بدونها).

    python setup_bots.py
"""
from __future__ import annotations

import asyncio
import sys

from orchestrator.env_loader import load_env
from orchestrator.roles import AGENTS, Agent
from orchestrator.telegram_client import TelegramBot, TelegramError

load_env()

MANAGER_PROFILE = {
    "name": "مدير فريق الربح من الإنترنت 🎛️",
    "short": "مدير فريق من 5 بوتات متخصصة تتناقش وتصوّت وتخرج بقرار",
    "description": (
        "أنا مدير فريق متخصص في الربح من الإنترنت.\n\n"
        "أوجّه النقاش بين خمسة بوتات: محلل استراتيجي، صانع محتوى، خبير تقني، "
        "مسوق رقمي، ومحاسب مالي. نتحاور، نصوّت، ثم نسلّمك قراراً قابلاً للتنفيذ.\n\n"
        "ابدأ بـ: /idea موضوعك"
    ),
    "commands": [
        {"command": "idea", "description": "ابدأ نقاشاً كاملاً بموضوع"},
        {"command": "status", "description": "النقاشات الجارية"},
        {"command": "last", "description": "آخر قرار نهائي"},
        {"command": "debates", "description": "قائمة النقاشات"},
        {"command": "agents", "description": "أعضاء الفريق"},
        {"command": "verify", "description": "فحص جاهزية النظام"},
        {"command": "bind", "description": "ربط هذه المجموعة (للمشرفين)"},
        {"command": "id", "description": "معرّف المحادثة"},
        {"command": "stop", "description": "إلغاء نقاش"},
        {"command": "help", "description": "المساعدة"},
    ],
}


def agent_profile(agent: Agent) -> dict:
    specs = {
        "strategist": "أحلل السوق والترندات وأكشف الفجوات — بالأرقام لا بالحماس.",
        "content": "أحوّل التحليل إلى زوايا ومحتوى وسكريبتات قابلة للتنفيذ فوراً.",
        "tech": "أختار الأدوات وأصمم القياس والأتمتة بأقل تكلفة تشغيلية.",
        "marketer": "أبني قنوات النمو والقمع التسويقي وبرامج الأفلييت.",
        "finance": "أحسب التكاليف والعمولات وROI وأحمي الاستدامة المالية.",
    }
    return {
        "name": agent.name_ar,
        "short": agent.title_ar,
        "description": (
            f"{agent.emoji} {agent.name_ar}\n{agent.title_ar}\n\n{specs.get(agent.key, '')}\n\n"
            "أنا عضو في فريق نقاش متكامل. أضفني مع بقية الفريق إلى مجموعة "
            "وسيتولى المدير توجيه مهامي تلقائياً."
        ),
        "commands": [
            {"command": "start", "description": "تعريف بدوري"},
            {"command": "verify", "description": "فحص جاهزية النظام"},
        ],
    }


async def configure(key: str, token: str, prof: dict) -> list[str]:
    bot = TelegramBot(key, token)
    results: list[str] = []
    steps = [
        ("setMyName", {"name": prof["name"]}),
        ("setMyShortDescription", {"short_description": prof["short"]}),
        ("setMyDescription", {"description": prof["description"]}),
        ("setMyCommands", {"commands": prof["commands"]}),
    ]
    for method, payload in steps:
        try:
            await bot._call(method, payload)  # noqa: SLF001
            results.append(f"  ✅ {method}")
        except TelegramError as exc:
            results.append(f"  ⚠️ {method}: {exc}")
    return results


async def main() -> int:
    from orchestrator.config import settings

    print("═" * 60)
    print("  تهيئة هوية البوتات الستة (أسماء · أوصاف · أوامر)")
    print("═" * 60)

    todo: list[tuple[str, str, dict]] = []
    if settings.manager_token:
        todo.append(("manager", settings.manager_token, MANAGER_PROFILE))
    for a in AGENTS:
        tok = settings.token_for(a.key)
        if tok:
            todo.append((a.key, tok, agent_profile(a)))

    failed = 0
    for key, token, prof in todo:
        print(f"\n🤖 {prof['name']}")
        for line in await configure(key, token, prof):
            print(line)
            if "⚠️" in line:
                failed += 1

    print("\n" + "─" * 60)
    if failed:
        print(f"⚠️ {failed} خطوة لم تُنفّذ (غالباً قيود تيليجرام على طول الوصف).")
        print("   الهوية الأساسية تعمل، ويمكنك ضبط الباقي يدوياً في BotFather.")
    else:
        print("✅ اكتملت هوية كل البوتات.")
    print("\n🔗 روابط فتح البوتات مباشرة:")
    from orchestrator.telegram_client import TelegramBot as TB
    for key, token, _ in todo:
        try:
            me = await TB(key, token).get_me()
            print(f"   • {me.get('first_name')}: https://t.me/{me.get('username')}")
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
