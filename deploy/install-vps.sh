#!/usr/bin/env bash
# ════════════════════════════════════════════════════════════════════
#  تثبيت بنقرة واحدة على Ubuntu 22.04/24.04 (VPS)
#  الاستخدام:  sudo bash deploy/install-vps.sh
#  يفترض أن المشروع موجود في /opt/tg-orchestrator وأن .env مضبوط.
# ════════════════════════════════════════════════════════════════════
set -euo pipefail
APP_DIR="${APP_DIR:-/opt/tg-orchestrator}"
SERVICE_USER="${SERVICE_USER:-$SUDO_USER}"

echo "▶ تثبيت المتطلبات النظامية…"
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip redis-server curl ca-certificates

echo "▶ تفعيل Redis…"
systemctl enable --now redis-server

echo "▶ إنشاء البيئة الافتراضية…"
sudo -u "$SERVICE_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/pip" install -q --upgrade pip
sudo -u "$SERVICE_USER" "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

if [ ! -f "$APP_DIR/.env" ]; then
  echo "❌ لا يوجد $APP_DIR/.env — انسخ .env.example واضبطه أولاً"
  exit 1
fi

echo "▶ فحص الجاهزية…"
( cd "$APP_DIR" && sudo -u "$SERVICE_USER" set -a && . ./.env && set +a && \
  sudo -u "$SERVICE_USER" env $(grep -v '^#' .env | xargs) "$APP_DIR/.venv/bin/python" verify_setup.py ) || {
    echo "⚠️ الفحص أظهر مشاكل — أصلحها ثم أعد المحاولة"; exit 1; }

echo "▶ تثبيت خدمة systemd…"
sed -e "s|User=ubuntu|User=$SERVICE_USER|" -e "s|/opt/tg-orchestrator|$APP_DIR|g" \
    "$APP_DIR/deploy/telegram-orchestrator.service" > /etc/systemd/system/telegram-orchestrator.service
mkdir -p "$APP_DIR/logs" && chown "$SERVICE_USER" "$APP_DIR/logs"
systemctl daemon-reload
systemctl enable --now telegram-orchestrator

sleep 3
systemctl --no-pager --lines=15 status telegram-orchestrator || true
echo
echo "✅ تم — الخدمة تعمل الآن وستعود تلقائياً بعد أي عطل أو إعادة إقلاع."
echo "   السجلات:  journalctl -u telegram-orchestrator -f"
echo "   التوقيف:  sudo systemctl stop telegram-orchestrator"
