#!/usr/bin/env bash
# One-time Raspberry Pi setup: DS3231 RTC + CMS6000 monitor service.
#   sudo ./rpi/setup.sh                     # timezone Asia/Bangkok
#   sudo TZ_NAME=Europe/London ./rpi/setup.sh
# Safe to run again (e.g. after git pull).
set -euo pipefail

if [ "$(id -u)" != 0 ]; then
    echo "Run with sudo: sudo ./rpi/setup.sh"
    exit 1
fi

RPI_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(dirname "$RPI_DIR")"
APP_USER="${SUDO_USER:-pi}"
TZ_NAME="${TZ_NAME:-Asia/Bangkok}"
CONFIG=/boot/firmware/config.txt
[ -f "$CONFIG" ] || CONFIG=/boot/config.txt   # Bullseye and older
REBOOT=no

echo "== Packages"
apt-get update
apt-get install -y python3 python3-numpy i2c-tools
apt-get install -y util-linux-extra 2>/dev/null || true   # provides hwclock on Bookworm

echo "== Timezone: $TZ_NAME"
timedatectl set-timezone "$TZ_NAME"

echo "== I2C and DS3231 overlay ($CONFIG)"
raspi-config nonint do_i2c 0 || true
if ! grep -q '^dtoverlay=i2c-rtc,ds3231' "$CONFIG"; then
    echo 'dtoverlay=i2c-rtc,ds3231' >> "$CONFIG"
    REBOOT=yes
fi

echo "== Remove fake-hwclock (it would fight the real RTC)"
if dpkg -s fake-hwclock >/dev/null 2>&1; then
    apt-get purge -y fake-hwclock
fi

echo "== RTC services"
install -m 755 "$RPI_DIR/cms6000-rtc" /usr/local/sbin/cms6000-rtc
install -m 644 "$RPI_DIR/cms6000-rtc.service" "$RPI_DIR/cms6000-rtc-sync.service" \
    "$RPI_DIR/cms6000-rtc-sync.timer" /etc/systemd/system/

echo "== Monitor service (user $APP_USER, folder $APP_DIR)"
sed -e "s|@USER@|$APP_USER|g" -e "s|@DIR@|$APP_DIR|g" "$RPI_DIR/cms6000-monitor.service" \
    > /etc/systemd/system/cms6000-monitor.service
sudo -u "$APP_USER" mkdir -p "$APP_DIR/data"

systemctl daemon-reload
systemctl enable cms6000-rtc.service cms6000-rtc-sync.timer cms6000-monitor.service
systemctl restart cms6000-rtc-sync.timer cms6000-monitor.service

echo
echo "Done. Logs: journalctl -u cms6000-monitor -f     Clock: sudo cms6000-rtc show"
if [ "$REBOOT" = yes ]; then
    echo "Reboot now to load the DS3231 driver: sudo reboot"
    echo "After reboot, with internet: sudo cms6000-rtc sync   (sets the DS3231 the first time)"
fi
