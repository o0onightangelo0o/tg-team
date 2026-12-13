#!/usr/bin/env python3
"""
يلتقط معرّف المجموعة تلقائياً ويكتبه في .env — بلا /id ولا نسخ يدوي.

    python grab_chat_id.py            # ينتظر 120 ثانية
    python grab_chat_id.py --timeout 300

كيف تعمل: بعد إضافة المدير إلى المجموعة، يصل حدث my_chat_member فوراً
(حتى لو لم تُكتب أي رسالة). السكربت يصطاده ويكتب DEBATE_CHAT_ID.
"""
from __future__ import annotations

import argparse
import asyncio
import re
import pathlib

from orchestrator.env_loader import load_env, mask
from orchestrator.config import settings
from orchestrator.telegram_client import TelegramBot


def write_env(chat_id: str) -> None:
    p = pathlib.Path(".env")
    s = p.read_text(encoding="utf-8")
    if re.search(r"(?m)^\s*DEBATE_CHAT_ID=", s):
        s = re.sub(r"(?m)^\s*DEBATE_CHAT_ID=.*$", f"DEBATE_CHAT_ID={chat_id}", s, count=1)
    else:
        s += f"\nDEBATE_CHAT_ID={chat_id}\n"
    p.write_text(s, encoding="utf-8")


async def main(timeout: int) -> int:
    load_env()
    bot = TelegramBot("manager", settings.manager_token)
    print("═" * 58)
    print("  التقاط معرّف المجموعة تلقائياً")
    print(f"  التوكن: {mask(settings.manager_token)} · المهلة: {timeout}ث")
    print("═" * 58)
    print("👉 الآن: افتح تيليجرام → أضف @NightManagerv1_bot إلى مجموعتك")
    print("   (أو ارفعه مشرفاً). سألتقط المعرّف فوراً وأكتبه في .env\n")

    offset = None
    found: str | None = None
    import time
    started = time.time()
    while time.time() - started < timeout and not found:
        try:
            updates = await bot.get_updates(offset=offset, timeout=25)
        except Exception as exc:  # noqa: BLE001
            print(f"  ⚠️ {exc} — إعادة…")
            await asyncio.sleep(3)
            continue
        for u in updates:
            offset = int(u["update_id"]) + 1
            mcm = u.get("my_chat_member")
            msg = u.get("message") or {}
            chat = (mcm or {}).get("chat") or (msg.get("chat") or {})
            ctype = chat.get("type")
            if ctype in ("group", "supergroup"):
                found = str(chat.get("id"))
                print(f"  ✅ وُجدت: «{chat.get('title', '—')}» → {found}")
                break
            if ctype == "private":
                print(f"  ℹ️ محادثة خاصة: {chat.get('id')} (ليست مجموعة — أضف المدير لمجموعة)")

    if not found:
        print("\n⏳ لم ألتقط مجموعة. تحقق أنك أضفت @NightManagerv1_bot فعلاً، ثم أعد المحاولة.")
        return 1

    write_env(found)
    print(f"\n✅ كُتب في .env: DEBATE_CHAT_ID={found}")
    print("▶ الخطوة التالية: أعد تشغيل الخدمة (docker compose restart / systemctl restart).")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=int, default=120)
    raise SystemExit(asyncio.run(main(ap.parse_args().timeout)))
