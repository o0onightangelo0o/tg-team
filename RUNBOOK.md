# 🚀 دليل التشغيل الحقيقي 24/7

هذا الدليل ينقلك من «كود في مجلد» إلى **6 بوتات حقيقية تتحدث في مجموعتك وتعمل دون توقف**.
الوقت المتوقع: **20–30 دقيقة** (معظمه إعداد BotFather).

> **أهم قرار تقني:** استخدم `UPDATE_MODE=polling`. لا يحتاج دوميناً ولا شهادة HTTPS
> ولا فتح منافذ — يعمل على أرخص VPS (2–5$ شهرياً) أو حتى على جهاز في المنزل.
> إن كان لديك دومين وHTTPS، فـ`webhook` أقل ضغطاً على نطاق واسع (انظر القسم 7).

---

## الخطوة 0 — المتطلبات

| العنصر | البديل المجاني | البديل المدفوع |
|---|---|---|
| مكان تشغيل دائم | Oracle Cloud Free Tier · جهاز قديم · Raspberry Pi | VPS 2–5$/شهر (Hetzner/Contabo/DigitalOcean) |
| Redis | `apt install redis-server` | Redis Cloud Free |
| نموذج LLM | Groq/Gemini Free Tier · OpenRouter (نماذج رخيصة) | OpenAI `gpt-4o-mini` |
| حساب تيليجرام | ✅ مجاني | — |

**لماذا لا يعمل على منصة استضافة تتوقف عند عدم الاستخدام (Render Free / Railway Free)؟**
البوتات تحتاج عملية مستمرة. على الخطة المجانية تُنوَّم العملية فتتوقف البوتات.
الحل: VPS، أو خطة مدفوعة، أو `systemd` على جهازك — لكن يجب أن يكون الجهاز يعمل دائماً.

---

## الخطوة 1 — إنشاء البوتات الستة (@BotFather)

1. افتح [@BotFather](https://t.me/BotFather) → `/newbot` **ست مرات**:

| # | الاسم المقترح | Username المقترح |
|---|---|---|
| 1 | مدير الفريق | `MyTeamManager_bot` |
| 2 | المحلل الاستراتيجي | `MyTeamStrategist_bot` |
| 3 | صانع المحتوى | `MyTeamContent_bot` |
| 4 | الخبير التقني | `MyTeamTech_bot` |
| 5 | المسوق الرقمي | `MyTeamMarketer_bot` |
| 6 | المحاسب المالي | `MyTeamFinance_bot` |

2. احتفظ بالتوكنات الستة (شكلها `123456789:AAH...`) — **لا تشاركها مع أحد**.
3 . (اختياري لكن جميل) لكل بوت: `/setdescription` و`/setuserpic` بصورة الشخصية.

> ⚠️ **البوت الأول (المدير) هو الوحيد الذي يستقبل أوامرك ويوجّه النقاش.**
> بقية البوتات تستقبل مهامها داخلياً عبر Redis — لا تحتاج أنت التعامل معها.

---

## الخطوة 2 — إنشاء مجموعة النقاش

1. تيليجرام → **مجموعة جديدة** → سمّها «فريق الربح من الإنترنت».
2. **أضف البوتات الستة** إلى المجموعة (أعضاء).
3. **ارفع المدير مشرفاً** (Administrator) — يُفضَّل تفعيل «Pin messages» و«Delete messages».
   *(باقي البوتات تكفيها العضوية العادية.)*
4. في المجموعة، اكتب:
   ```
   /id
   ```
   سيرد المدير بـ:
   ```
   🆔 معرّف هذه المحادثة: -1001234567890
   ```
   انسخ الرقم (يبدأ بـ `-100`).

> إذا لم يرد المدير: تأكد أنه مضاف للمجموعة وأن الـ`polling` يعمل (انظر الفحص في الخطوة 5).
> بديل: استخدم `@RawDataBot` أو `getUpdates` لمعرفة الـ chat_id.

---

## الخطوة 3 — ضبط الملفات

```bash
cd /opt/tg-orchestrator        # أو مكان المشروع
cp .env.example .env
nano .env
```

املأ هذه القيم فقط:

```env
MANAGER_TOKEN=123456:AAA...
STRATEGIST_TOKEN=...
CONTENT_TOKEN=...
TECH_TOKEN=...
MARKETER_TOKEN=...
FINANCE_TOKEN=...

DEBATE_CHAT_ID=-1001234567890

UPDATE_MODE=polling
OPENAI_API_KEY=sk-...          # أو مفتاح Groq/OpenRouter
OPENAI_MODEL=gpt-4o-mini
REDIS_URL=redis://localhost:6379/0
```

---

## الخطوة 4 — الفحص الذاتي (لا تتجاوزها)

```bash
python verify_setup.py
```

يفحص: صلاحية كل توكن · عدم تكرار توكن · الوصول للمجموعة · وجود البوتات فيها
· إشراف المدير · Redis · المفتاح. عند النجاح:

```
✅ المدير: @MyTeamManager_bot
✅ المجموعة: «فريق الربح من الإنترنت» (supergroup)
   ✅ 📊 المحلل الاستراتيجي عضو
   ...
✅ جاهز للتشغيل 24/7 — شغّل: python run.py
```

---

## الخطوة 5 — التشغيل

### الخيار أ — Docker (الأسهل والأكثر متانة) ⭐

```bash
docker compose up -d --build
docker compose logs -f orchestrator
```

`restart: unless-stopped` يعني: أي عطل أو إعادة إقلاع للسيرفر → البوتات تعود وحدها.

### الخيار ب — VPS بلا Docker (systemd)

```bash
sudo APP_DIR=/opt/tg-orchestrator bash deploy/install-vps.sh
```

### الخيار ج — تجربة محلية (5 دقائق للتأكد)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python verify_setup.py
python run.py
```

اتركها تعمل. للفحص: `curl localhost:8000/ready`

### الخيار د — Fly.io (سحابي، بلا سيرفر تديره)

```bash
fly launch --no-deploy          # يستخدم fly.toml الجاهز (min_machines_running=1)
fly redis create                # ثم انسخ الرابط إلى REDIS_URL
fly secrets set MANAGER_TOKEN=... STRATEGIST_TOKEN=... CONTENT_TOKEN=... \
  TECH_TOKEN=... MARKETER_TOKEN=... FINANCE_TOKEN=... \
  DEBATE_CHAT_ID=-100... OPENAI_API_KEY=... UPDATE_MODE=polling
fly deploy
```
`auto_stop_machines = false` مضبوط مسبقاً حتى لا تُنوَّم الآلة وتتوقف البوتات.

---

## الخطوة 6 — أول نقاش حقيقي 🎬

في المجموعة اكتب:

```
/idea ما رأيكم في الربح من التسويق بالعمولة في 2026؟
```

خلال ثوانٍ سترى:

```
🎛️ المدير — الفريق المشارك… خط سير النقاش…
📊 المحلل الاستراتيجي — تحليل السوق والفجوة…
✍️ صانع المحتوى — زوايا وخطة 4 أسابيع…
🛠️ الخبير التقني — الأدوات والتتبع…
📣 المسوق الرقمي — القنوات وبرامج الأفلييت…
💰 المحاسب المالي — التكاليف والعائد وROI…
🎛️ المدير — ⚠️ خلاف جوهري → جولة ثانية…
🎛️ المدير — 🗳️ التصويت + ⚖️ القرار النهائي
```

كل رسالة تأتي من بوت مختلف باسمه وصورته — هذا هو «الفريق» الحقيقي.

### بقية الأوامر

| الأمر | الوظيفة |
|---|---|
| `/idea <موضوع>` | نقاش كامل بين الفريق |
| `/status` | النقاشات الجارية |
| `/last` | آخر نقاش ونتيجته |
| `/debates` | قائمة النقاشات |
| `/agents` | أعضاء الفريق |
| `/stop <id>` | إلغاء نقاش |
| `/verify` | فحص جاهزية من داخل تيليجرام |
| `/id` | معرّف المحادثة |
| `/help` | المساعدة |

> أي رسالة حرة في المجموعة (غير أمر) تُعامَل كموضوع نقاش جديد.

---

## القسم 7 — نمط Webhook (بديل)

مناسب فقط إذا كان لديك **دومين + HTTPS**:

```env
UPDATE_MODE=webhook
WEBHOOK_BASE_URL=https://bots.example.com
WEBHOOK_SECRET=سر-طويل-عشوائي
```

النظام يسجّل الـWebhooks تلقائياً عند الإقلاع (`AUTO_REGISTER_WEBHOOKS=true`).
أو يدوياً: `curl -X POST https://bots.example.com/admin/register-webhooks`.
Chrome-free HTTPS محلي للتجربة: `cloudflared tunnel --url http://localhost:8000`.

---

## القسم 8 — المراقبة والاستمرارية

| ما | كيف |
|---|---|
| صحة النظام | `curl localhost:8000/ready` (200 = جاهز) |
| السجلات | `docker compose logs -f` أو `journalctl -u telegram-orchestrator -f` أو `logs/orchestrator.log` |
| اللوحة | `http://SERVER_IP:8000/` |
| التصويت والقرار | تُخزَّن في Redis: `debate:<id>` |
| إعادة تشغيل تلقائي | `restart: unless-stopped` (Docker) / `Restart=always` (systemd) |
| استمرار الحالة | Redis مع `--appendonly yes` |
| النسخ الاحتياطي | `docker compose exec redis redis-cli SAVE` ثم انسخ `redisdata` |

### حدود يجب معرفتها (كن واقعياً)
- **تيليجرام**: ~20 رسالة/دقيقة لكل مجموعة. نقاش من 10 مساهمات + افتتاحية + تقرير ≈ 12 رسالة → آمن. النقاشات المتزامنة قد تصطدم بالحد؛ النظام يحترم `retry_after` تلقائياً.
- **تكلفة LLM**: نقاش كامل ≈ 11 استدعاء. بـ`gpt-4o-mini` ≈ 0.01–0.03$ للنقاش. راقب `LLM_MAX_TOKENS`.
- **جودة الأرقام**: النموذج قد يذكر إحصاءات غير مؤكدة — البرومبت يفصل «تقديرات» عن «بيانات»، لكن لا تعتمدها كأساس قرار مالي بلا تحقق.
- **الأمان**: من يملك التوكن يملك البوت. لا ترفع `.env` إلى Git. بدّل التوكن فوراً من BotFather عند أي شك (`/revoke`).

---

## القسم 9 — استكشاف الأعطال

| العرض | السبب المحتمل | الحل |
|---|---|---|
| لا يرد المدير على `/id` | توكن خاطئ / polling متوقف / webhook قديم مفعّل | `python verify_setup.py` ثم أعد التشغيل — النظام يلغي الـwebhook تلقائياً عند polling |
| `Conflict: terminated by other getUpdates` | نسختان تعملان بنفس التوكن | أوقف الثانية (`docker ps` / `systemctl status`) |
| البوتات لا تكتب في المجموعة | غير مضافة، أو `DEBATE_CHAT_ID` خاطئ | `/verify` داخل المجموعة |
| النقاش يبدأ ثم يتوقف | Redis غير متاح أو LLM يفشل | السجلات: ابحث عن `LLM فشل` — يوجد تراجع تلقائي للقوالب |
| ردود قصيرة/قالبية دائماً | `OPENAI_API_KEY` فارغ | اضبط المفتاح وأعد التشغيل (`/verify` يخبرك) |
| `429 Too Many Requests` | تجاوز حد تيليجرام | ينتظر النظام تلقائياً؛ قلّل النقاشات المتزامنة |
| يُفقد كل شيء عند إعادة التشغيل | تستخدم `InMemoryStore` | فعّل Redis واضبط `REDIS_URL` |

---

## القسم 10 — قائمة تحقق نهائية (24/7)

- [ ] 6 توكنات في `.env` (و`.env` ليس في Git)
- [ ] `DEBATE_CHAT_ID` مضبوط (يبدأ بـ `-100`)
- [ ] المدير **مشرف** في المجموعة
- [ ] `python verify_setup.py` → كل الأسطر ✅
- [ ] `UPDATE_MODE=polling` (أو webhook مع HTTPS)
- [ ] Redis يعمل و`REDIS_REQUIRED=true`
- [ ] `OPENAI_API_KEY` مضبوط
- [ ] الخدمة تعمل: `docker compose ps` / `systemctl status`
- [ ] `/idea` يعمل في المجموعة ويرد الفريق الخمسة
- [ ] `/ready` يعيد 200
- [ ] نسخة احتياطية دورية لـ`redisdata` و`.env`
