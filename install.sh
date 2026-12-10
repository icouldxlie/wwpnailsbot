#!/bin/bash
# Установка ботов WWP на сервер Ubuntu. Запускается из папки /opt/wwp,
# куда уже скопированы .env и файлы с записями (bookings.json, team.json, schedule.json).
set -e
cd /opt/wwp
echo "==> Часовой пояс студии: Ташкент"
timedatectl set-timezone Asia/Tashkent || true

echo "==> Устанавливаю Python"
export DEBIAN_FRONTEND=noninteractive
apt_install() {
  apt-get -o DPkg::Lock::Timeout=600 -o Acquire::http::Timeout=20 update -y -q &&
  apt-get -o DPkg::Lock::Timeout=600 -o Acquire::http::Timeout=20 install -y -q python3-venv curl
}
if ! apt_install; then
  echo "==> Зеркало Timeweb недоступно, переключаюсь на официальное зеркало Ubuntu"
  sed -i 's#http://mirror.timeweb.ru/ubuntu#http://archive.ubuntu.com/ubuntu#g' \
    /etc/apt/sources.list.d/*.sources /etc/apt/sources.list 2>/dev/null || true
  apt_install
fi

echo "==> Скачиваю бота"
curl -fsSL https://raw.githubusercontent.com/icouldxlie/wwpnailsbot/main/bot.py -o bot.py
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q aiogram python-dotenv certifi

echo "==> Включаю автозапуск"
cat > /etc/systemd/system/wwp-bot.service <<'UNIT'
[Unit]
Description=WWP nail studio Telegram bots
After=network-online.target
Wants=network-online.target

[Service]
WorkingDirectory=/opt/wwp
ExecStart=/opt/wwp/.venv/bin/python bot.py
Restart=always
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
UNIT

# команда для обновления бота в будущем: wwp-update
cat > /usr/local/bin/wwp-update <<'UPD'
#!/bin/bash
cd /opt/wwp && curl -fsSL https://raw.githubusercontent.com/icouldxlie/wwpnailsbot/main/bot.py -o bot.py && systemctl restart wwp-bot && echo "Бот обновлён ✅"
UPD
chmod +x /usr/local/bin/wwp-update

systemctl daemon-reload
systemctl enable --now wwp-bot
sleep 8
echo
echo "================ ЖУРНАЛ БОТА ================"
journalctl -u wwp-bot -n 15 --no-pager
echo "============================================="
if systemctl is-active --quiet wwp-bot; then
  echo "✅ Готово! Боты WWP работают на сервере круглосуточно."
else
  echo "❌ Бот не запустился — пришлите этот текст в чат."
fi
