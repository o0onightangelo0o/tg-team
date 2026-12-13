# 🌐 الاستضافة المجانية الدائمة — ما أمكن فعله وما بقي عليك

## 🔴 الخلاصة الصريحة أولاً

**لا توجد استضافة مجانية «تعمل 24/7 بلا أي تدخل منك» أستطيع تفعيلها نيابةً عنك.** السبب مزدوج:

1. **حساب مطلوب**: كل منصة (Oracle/Koyeb/Fly) تتطلب **حسابك وبطاقتك للتحقق من الهوية** — لا يمكنني إنشاء حساب باسمك.
2. **بيئتي ليست سيرفراً دائماً**: تعمل بجلسات، فأي عملية أشغّلها تتوقف عند انتهاء الجلسة (وقد رأيت هذا عملياً: الخدمة توقفت فلم ترد البوتات).

لذلك جهّزت **كل شيء آخر** بحيث يصبح النشر عندك أقصر ما يمكن، مع تجهيزات تقنية تحلّ مشاكل الاستضافة المجانية تحديداً.

## 📊 أفضل الخيارات المجانية (بحث محدّث 2026)

| المنصة | مجاني | تنام؟ | بطاقة | مناسب لبوت طويل الاتصال؟ |
|---|---|---|---|---|
| **Oracle Cloud Always Free** ⭐ | VM بلا انتهاء (2 OCPU ARM + 12GB) | قد تستعيد VM خاملة بعد 7 أيام | ✅ للتحقق فقط | ✅ **الأفضل** |
| **Fly.io** | ليست مجانية تماماً ($2.19/شهر 256MB) | لا تنام | ✅ | ✅ ممتاز |
| **Render Free** | 750 ساعة/شهر | ✅ تنام بعد 15 دقيقة ← **يكسر البوت** | ❌ | ⚠️ فقط مع مُبقٍ (pinger) |
| **Koyeb Free** | خدمة واحدة 512MB | نعم تنام (1 ساعة) + بطاقة $29 | ✅ | ⚠️ |
| **Railway** | $1 رصيد | تنام 5-10 د | ❌ | ❌ |
| **Workers/CloudRun** | سخي | لا (لكن request-only) | ❌ | ❌ لا يصلح لـpolling |

> **مهم:** بوت الاستقصاء (polling) عملية **طويلة الأمد** — أي منصة تُنيم التطبيق عند الخمول
> تقتله. لهذا Render/Koyeb/Railway غير مناسبة بلا حيلة.

## 🛠️ ما جهّزته لجعل الاستضافة المجانية تعمل فعلاً

### أ) الحيلة التي أنقذت Render/Koyeb: مُبقٍ + فحص صحي
```bash
python keep_alive.py --url https://YOUR-APP.onrender.com/health --interval 600
```
- يضرب `/health` كل 10 دقائق → يمنع النوم (Render ينام بعد 15 د).
- **كما يقلّل استهلاك ساعات Render المجانية** (750 ساعة/شهر = خدمة واحدة فقط).
- شغّله على GitHub Actions مجاناً (cron) — انظر القسم التالي.

### ب) مفاتيح موزّعة للنسخ المتعددة (Multi-instance safety)
حلّ لثلاث مشاكل حقيقية في الاستضافة المجانية:
1. **`terminated by other getUpdates`**: عند إعادة تشغيل المنصة قد تعمل نسختان بنفس التوكن.
   الحل: `x_route` عشوائي + **قفل موزّع في Redis** يضمن نسخة واحدة تستقبل فقط.
2. **فقدان التحديثات**: `offset` محفوظ في Redis → إعادة التشغيل لا تُعيد/تُسقط رسائل.
3. **لا قرص دائم**: كل شيء (الربط، النقاشات، الأصوات) في Redis لا في الملفات.

### ج) `.github/workflows/keep-alive.yml` (مجاني تماماً)
GitHub Actions يضرب تطبيقك كل 10 دقائق → يبقى مستيقظاً 24/7 دون VPS.

## 🚀 خيارات النشر (اختر واحداً — 5 دقائق)

### الخيار 1: Oracle Cloud Always Free ⭐ (الدائم الحقيقي)
```bash
# بعد إنشاء VM (Ubuntu 22.04، وحدة ARM أو AMD micro):
ssh ubuntu@VM_IP
sudo apt update && sudo apt install -y python3-venv redis-server unzip
sudo systemctl enable --now redis-server
cd /opt && sudo unzip ~/tg-orchestrator-kit.zip
cd /opt/tg-orchestrator
bash fill_tokens.sh                        # ألصق التوكنات (أو انسخ .env)
sudo bash deploy/install-vps.sh            # systemd + Restart=always + إقلاع تلقائي
```
✅ لا تنام، لا تُحاسب، تعود بعد كل عطل وإعادة إقلاع.

### الخيار 2: Render Free + مُبقٍ (أسهل، بلا بطاقة)
1. Fork للمشروع على GitHub.
2. Render → New → **Web Service** → اختر المستودع (Dockerfile جاهز).
3. أضف المتغيرات: التوكنات الستة + `DEBATE_CHAT_ID` + `REDIS_URL` (من Render Redis Free).
4. شغّل `keep_alive.py` من GitHub Actions (الملف جاهز) → يمنع النوم.

### الخيار 3: Fly.io (رخيص وموثوق)
```bash
fly launch --no-deploy      # fly.toml جاهز (min_machines_running=1)
fly redis create
fly secrets set MANAGER_TOKEN=... STRATEGIST_TOKEN=... CONTENT_TOKEN=... \
  TECH_TOKEN=... MARKETER_TOKEN=... FINANCE_TOKEN=... DEBATE_CHAT_ID=-1005959131495
fly deploy
```

### الخيار 4: Docker على أي جهاز يبقى يعمل
```bash
cp .env.example .env && nano .env     # ألصق التوكنات
docker compose up -d --build          # restart: unless-stopped + Redis AOF
```

## 📋 قائمة تحقق النشر الدائم
- [ ] `.env` فيه التوكنات الستة + `DEBATE_CHAT_ID=-1005959131495`
- [ ] `REDIS_URL` يشير لـ Redis حقيقي (لا InMemory) → الحالة تبقى بعد إعادة التشغيل
- [ ] `OPENAI_API_KEY` أو `GROQ_API_KEY` (وإلا فالمزوّد المجاني البطيء)
- [ ] `UPDATE_MODE=polling`
- [ ] `restart: unless-stopped` (Docker) / `Restart=always` (systemd) / `min_machines_running=1` (Fly)
- [ ] فحص: `curl https://YOUR-APP/ready` → 200
- [ ] `/verify` في المجموعة → كل شيء ✅

## 💡 تنبيه مهم عن مجموعة تيليجرام
`DEBATE_CHAT_ID=-1005959131495` محفوظ في `.env` عندي — **انسخه معك** إلى `.env` في السيرفر.
وإن نسيته: الربط التلقائي (`AUTO_BIND_CHAT=true`) سيعيد الربط من أول رسالة في المجموعة.
