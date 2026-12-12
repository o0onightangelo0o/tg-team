#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════════
#  املأ .env تلقائياً — ألصق التوكنات الستة (أو مررها كوسائط)
#
#  الطريقة 1 — تفاعلي (الأسهل):
#      bash fill_tokens.sh
#      ثم ألصق كل توكن عند الطلب (Enter بعد كل واحد)
#
#  الطريقة 2 — وسائط مباشرة بالترتيب:
#      bash fill_tokens.sh 111:AAA 222:BBB 333:CCC 444:DDD 555:EEE 666:FFF
#
#  الطريقة 3 — مفتاح النموذج أيضاً:
#      OPENAI_API_KEY=sk-... bash fill_tokens.sh
# ════════════════════════════════════════════════════════════════════
set -euo pipefail
cd "$(dirname "$0")"

KEYS=(MANAGER_TOKEN STRATEGIST_TOKEN CONTENT_TOKEN TECH_TOKEN MARKETER_TOKEN FINANCE_TOKEN)
NAMES=("🎛️ المدير" "📊 المحلل الاستراتيجي" "✍️ صانع المحتوى" "🛠️ الخبير التقني" "📣 المسوق الرقمي" "💰 المحاسب المالي")

# أنشئ .env من القالب إن لم يوجد
[ -f .env ] || { cp .env.example .env; echo "📄 أُنشئ .env من القالب"; }

# نسخة احتياطية
cp .env ".env.bak.$(date +%Y%m%d-%H%M%S)"

# دالة كتابة/تحديث مفتاح
set_kv () {
  local k="$1" v="$2"
  [ -z "$v" ] && return 0
  if grep -qE "^[[:space:]]*${k}=" .env; then
    # استخدم بايثون لتفادي مشاكل / في sed
    python3 - "$k" "$v" <<'PY'
import sys, re, pathlib
k, v = sys.argv[1], sys.argv[2]
p = pathlib.Path(".env"); s = p.read_text()
s = re.sub(rf"(?m)^[ \t]*{re.escape(k)}=.*$", f"{k}={v}", s, count=1)
p.write_text(s)
PY
  else
    printf '\n%s=%s\n' "$k" "$v" >> .env
  fi
}

echo "════════════════════════════════════════════════════════"
echo " إعداد توكنات فريق البوتات"
echo " (ألصق التوكن — يبدأ بأرقام ثم نقطتان — ثم Enter)"
echo " للتخطي: اضغط Enter مباشرة"
echo "════════════════════════════════════════════════════════"

if [ "$#" -ge 1 ]; then
  for i in 0 1 2 3 4 5; do
    if [ "$#" -gt 0 ]; then
      set_kv "${KEYS[$i]}" "$1"
      shift
    fi
  done
else
  for i in 0 1 2 3 4 5; do
    printf '%s: ' "${NAMES[$i]}"
    read -r tok || true
    if [ -n "${tok:-}" ]; then
      set_kv "${KEYS[$i]}" "$tok"
      echo "   ✅ حُفظ"
    else
      echo "   ⏭️  تخطي"
    fi
  done
fi

# مفتاح النموذج
if [ -n "${OPENAI_API_KEY:-}" ]; then
  set_kv OPENAI_API_KEY "$OPENAI_API_KEY"; echo "✅ مفتاح النموذج حُفظ"
elif [ -t 0 ]; then
  printf '🔑 OPENAI_API_KEY (Enter للتخطي — سيعمل بالوضع التجريبي): '
  read -r okey || true
  [ -n "${okey:-}" ] && set_kv OPENAI_API_KEY "$okey" && echo "   ✅ حُفظ"
fi

echo "────────────────────────────────────────────"
echo "🔒 تأكد أن .env لا يُرفع إلى Git:"
grep -q '^.env$' .gitignore 2>/dev/null || echo ".env" >> .gitignore
echo "   (أُضيف إلى .gitignore)"
echo
echo "▶ الخطوة التالية — الفحص الذاتي:"
echo "   python verify_setup.py"
