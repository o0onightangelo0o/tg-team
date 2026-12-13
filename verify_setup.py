#!/usr/bin/env python3
"""
معالج التحقق والجاهزية — شغّله قبل تشغيل النظام 24/7.

    python verify_setup.py

يفحص بالترتيب:
  1. التوكنات الستة وصلاحيتها الحقيقية (getMe لكل توكن)
  2. عدم استخدام نفس البوت مرتين
  3. إمكانية الوصول إلى مجموعة النقاش (getChat)
  4. عضوية/إشراف كل بوت في المجموعة
  5. نمط التحديث (polling/webhook) وما ينقصه
  6. Redis + مفتاح النموذج (اختياريان لكن موصى بهما للإنتاج)

لا يحتاج تشغيل الخادم. مخرجاته عربية واضحة + رمز خروج ≠ 0 عند وجود خطأ حاسم.
"""
from __future__ import annotations

import asyncio
import os
import re
import sys

import httpx

from orchestrator.env_loader import load_env, mask

load_env(override=False)   # بلا اعتماد على python-dotenv

NAMES = {
    "manager": "🎛️ المدير",
    "strategist": "📊 المحلل الاستراتيجي",
    "content": "✍️ صانع المحتوى",
    "tech": "🛠️ الخبير التقني",
    "marketer": "📣 المسوق الرقمي",
    "finance": "💰 المحاسب المالي",
}
API = "https://api.telegram.org"
OK, BAD, WARN, INFO = "✅", "❌", "⚠️ ", "ℹ️ "

errors: list[str] = []
warnings: list[str] = []


def token(key: str) -> str:
    return os.getenv(f"{key.upper()}_TOKEN", "").strip()


TOKEN_RE = re.compile(r"^\d{6,15}:[A-Za-z0-9_-]{30,}$")


def token_shape_ok(tok: str) -> bool:
    """يكشف أخطاء اللصق: مسافات، نقص أجزاء، رموز غريبة."""
    return bool(TOKEN_RE.match(tok))


async def tg(client: httpx.AsyncClient, tok: str, method: str, payload: dict | None = None):
    r = await client.post(f"{API}/bot{tok}/{method}", json=payload or {})
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(data.get("description", "خطأ غير معروف"))
    return data["result"]


async def main() -> int:
    print("═" * 62)
    print("  فحص جاهزية فريق بوتات تيليجرام — الربح من الإنترنت")
    print("═" * 62)

    # 1) التوكنات
    toks = {k: token(k) for k in NAMES}
    missing = [k for k, v in toks.items() if not v]
    if missing:
        print(f"{BAD} توكنات ناقصة: {', '.join(NAMES[k] for k in missing)}")
        errors.append("توكنات ناقصة")
    else:
        print(f"{OK} كل التوكنات الستة موجودة في البيئة")
        for k, v in toks.items():
            if not token_shape_ok(v):
                print(f"{BAD} {NAMES[k]}: صيغة التوكن غير صحيحة ({mask(v)}) — "
                      "تأكد من نسخه كاملاً من BotFather بلا مسافات")
                errors.append(f"صيغة توكن خاطئة: {k}")

    # 2) getMe لكل توكن + كشف التكرار
    ident: dict[str, str] = {}
    seen: dict[str, str] = {}
    async with httpx.AsyncClient(timeout=20) as client:
        for key, tok in toks.items():
            if not tok:
                continue
            try:
                me = await tg(client, tok, "getMe")
                uname = me.get("username", "?")
                if uname in seen:
                    print(f"{BAD} {NAMES[key]}: نفس البوت مستخدم مرتين ({uname}) "
                          f"مع {NAMES[seen[uname]]}")
                    errors.append(f"توكن مكرر: {key}")
                seen[uname] = key
                ident[key] = uname
                print(f"{OK} {NAMES[key]}: @{uname}")
            except Exception as exc:  # noqa: BLE001
                print(f"{BAD} {NAMES[key]}: التوكن غير صالح — {exc}")
                errors.append(f"توكن غير صالح: {key}")

        # 3) المجموعة
        chat = os.getenv("DEBATE_CHAT_ID", "").strip()
        if not chat:
            print(f"{WARN} DEBATE_CHAT_ID فارغ — لا مشكلة: الربط التلقائي سيعمل "
                  "بمجرد إضافة المدير إلى المجموعة (AUTO_BIND_CHAT=true)")
            warnings.append("لا توجد مجموعة مربوطة بعد")
        elif toks["manager"]:
            try:
                info = await tg(client, toks["manager"], "getChat", {"chat_id": chat})
                print(f"{OK} المجموعة: «{info.get('title', '—')}» ({info.get('type')})")

                # 4) عضوية البوتات الستة
                for key, tok in toks.items():
                    if not tok:
                        continue
                    try:
                        me = await tg(client, tok, "getMe")
                        m = await tg(client, tok, "getChatMember",
                                     {"chat_id": chat, "user_id": me["id"]})
                        status = m.get("status")
                        if status in ("administrator", "creator"):
                            print(f"   {OK} {NAMES[key]} مشرف ({status})")
                        elif status == "member":
                            print(f"   {OK} {NAMES[key]} عضو")
                            if key == "manager":
                                warnings.append("المدير ليس مشرفاً")
                                print(f"      {WARN} يُفضّل ترقية المدير مشرفاً "
                                      "(تثبيت التقرير النهائي وحذف أقل)")
                        else:
                            print(f"   {BAD} {NAMES[key]} غير موجود في المجموعة ({status})")
                            errors.append(f"{key} ليس في المجموعة")
                    except Exception as exc:  # noqa: BLE001
                        print(f"   {BAD} {NAMES[key]}: تعذّر فحص العضوية — {exc}")
                        errors.append(f"عضوية {key}")
            except Exception as exc:  # noqa: BLE001
                print(f"{BAD} تعذّر الوصول للمجموعة: {exc}")
                print("   تأكد أن المدير مضاف للمجموعة وأن المعرّف يبدأ بـ -100")
                errors.append("تعذّر الوصول للمجموعة")

        # 5) نمط التحديث
        mode = os.getenv("UPDATE_MODE", "polling").lower()
        print(f"{INFO} نمط التحديث: {mode}")
        if mode == "webhook":
            base = os.getenv("WEBHOOK_BASE_URL", "").strip()
            if not base:
                print(f"{BAD} WEBHOOK_BASE_URL فارغ — استخدم UPDATE_MODE=polling أو اضبطه")
                errors.append("webhook بلا رابط")
            elif not base.startswith("https://"):
                print(f"{BAD} WEBHOOK_BASE_URL يجب أن يبدأ بـ https://")
                errors.append("webhook غير HTTPS")
            else:
                print(f"{OK} رابط webhook: {base}")
                if toks["manager"]:
                    try:
                        wi = await tg(client, toks["manager"], "getWebhookInfo")
                        print(f"   {INFO} webhook المدير الحالي: {wi.get('url') or 'لا يوجد'}")
                    except Exception:  # noqa: BLE001
                        pass
        else:
            print(f"   {OK} polling لا يحتاج دومين — استخدمه على VPS بلا HTTPS")

        # 6) Redis
        redis_url = os.getenv("REDIS_URL", "")
        try:
            import redis.asyncio as aioredis
            r = aioredis.from_url(redis_url or "redis://localhost:6379/0")
            await r.ping()
            await r.aclose()
            print(f"{OK} Redis متصل — حالة النقاشات ستبقى بعد إعادة التشغيل")
        except Exception as exc:  # noqa: BLE001
            print(f"{WARN} Redis غير متاح ({str(exc)[:60]}) — سيعمل بذاكرة مؤقتة")
            warnings.append("Redis غير متاح")

        # 7) النموذج — سلسلة مزوّدين
        groq = os.getenv("GROQ_API_KEY", "").strip()
        gem = os.getenv("GEMINI_API_KEY", "").strip()
        oai = os.getenv("OPENAI_API_KEY", "").strip()
        keyless = os.getenv("KEYLESS_LLM", "true").lower() in ("1", "true", "yes", "on")
        if groq:
            print(f"{OK} النموذج: Groq ({os.getenv('GROQ_MODEL','llama-3.3-70b-versatile')}) — سريع ومجاني")
        elif gem:
            print(f"{OK} النموذج: Gemini — طبقة مجانية")
        elif oai:
            print(f"{OK} النموذج: OpenAI")
        elif keyless:
            print(f"{WARN} لا يوجد مفتاح → سيُستخدم المزوّد المجاني بلا مفتاح "
                  "(رد كل 45ث، نقاش ~4 دقائق)")
            print("   💡 للحصول على سرعة 20× وجودة أعلى مجاناً: "
                  "https://console.groq.com/keys ثم ضع GROQ_API_KEY في .env")
        else:
            print(f"{WARN} لا يوجد أي مزوّد نموذج — ردود القوالب التجريبية")
            warnings.append("لا يوجد LLM")

    # الخلاصة
    print("─" * 62)
    if errors:
        print(f"{BAD} {len(errors)} خطأ حاسم يمنع العمل: " + " · ".join(errors))
        print("   أصلحها ثم أعد التشغيل. الدليل: RUNBOOK.md")
        return 1
    if warnings:
        print(f"{WARN} {len(warnings)} تنبيه (النظام يعمل لكن ليس مثالياً): "
              + " · ".join(warnings))
    print(f"{OK} جاهز للتشغيل 24/7 — شغّل: python run.py")
    print("   أو: docker compose up -d --build")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
