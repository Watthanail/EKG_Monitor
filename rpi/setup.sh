#!/usr/bin/env bash
# Raspberry Pi setup: DS3231 RTC + VitalSense service (+ optional touchscreen kiosk).
#   sudo ./rpi/setup.sh                     # timezone Asia/Bangkok
#   sudo TZ_NAME=Europe/London ./rpi/setup.sh
#   sudo KIOSK=1 ./rpi/setup.sh             # also open the UI full screen at desktop login
#   sudo SET_ETH=1 ./rpi/setup.sh           # also fix Ethernet at 192.168.2.25 (link to the radar Pi 192.168.2.20)
#   sudo SET_ETH=1 ETH_IP=192.168.2.25/24 ETH_GW=192.168.2.1 ./rpi/setup.sh
# Safe to run again (e.g. after git pull). Needs Raspberry Pi OS Bookworm or newer.
set -euo pipefail

if [ "$(id -u)" != 0 ]; then
    echo "Run with sudo: sudo ./rpi/setup.sh"
    exit 1
fi

RPI_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$(dirname "$RPI_DIR")"
APP_USER="${SUDO_USER:-pi}"
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
TZ_NAME="${TZ_NAME:-Asia/Bangkok}"
KIOSK="${KIOSK:-0}"
SET_ETH="${SET_ETH:-0}"
ETH_IP="${ETH_IP:-192.168.2.25/24}"
ETH_GW="${ETH_GW:-}"
CONFIG=/boot/firmware/config.txt
[ -f "$CONFIG" ] || CONFIG=/boot/config.txt   # Bullseye and older
REBOOT=no

echo "== Packages"
apt-get update
apt-get install -y python3 python3-venv i2c-tools curl
apt-get install -y util-linux-extra 2>/dev/null || true   # provides hwclock on Bookworm
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || {
    echo "Python 3.10+ is required (Raspberry Pi OS Bookworm or newer)."; exit 1; }

echo "== Timezone: $TZ_NAME"
timedatectl set-timezone "$TZ_NAME"

if [ "$SET_ETH" = 1 ]; then
    echo "== Ethernet: $ETH_IP (the radar Pi is 192.168.2.20)"
    sed -i 's/\r$//' "$RPI_DIR/setup_ethernet.sh"
    bash "$RPI_DIR/setup_ethernet.sh" "$ETH_IP" $ETH_GW
    echo "   Set the patient monitor's server IP to ${ETH_IP%/*} (port 515)."
fi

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

echo "== Python environment"
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade --quiet pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"
sudo -u "$APP_USER" mkdir -p -m 700 "$APP_DIR/data"
[ -f "$APP_DIR/.env" ] || sudo -u "$APP_USER" cp "$APP_DIR/env.example" "$APP_DIR/.env"

echo "== Network permission for the app (nmcli only)"
sed "s|@USER@|$APP_USER|g" "$RPI_DIR/vitals-sudoers" > /tmp/vitals-sudoers
if visudo -cf /tmp/vitals-sudoers >/dev/null; then
    install -m 440 /tmp/vitals-sudoers /etc/sudoers.d/vitals
else
    echo "WARNING: sudoers rule failed validation; the Network page will be read-only"
fi
rm -f /tmp/vitals-sudoers

echo "== VitalSense service (user $APP_USER, folder $APP_DIR)"
if [ -f /etc/systemd/system/cms6000-monitor.service ]; then   # service from the previous version
    systemctl disable --now cms6000-monitor.service 2>/dev/null || true
    rm -f /etc/systemd/system/cms6000-monitor.service
fi
sed -e "s|@USER@|$APP_USER|g" -e "s|@DIR@|$APP_DIR|g" "$RPI_DIR/vitals.service" > /etc/systemd/system/vitals.service

systemctl daemon-reload
systemctl enable cms6000-rtc.service cms6000-rtc-sync.timer vitals.service
systemctl restart cms6000-rtc-sync.timer vitals.service

if [ "$KIOSK" = 1 ]; then
    echo "== Kiosk (full-screen UI at desktop login)"
    install -o "$APP_USER" -m 755 -D "$RPI_DIR/vitals-kiosk.sh" "$APP_HOME/.local/bin/vitals-kiosk.sh"
    sudo -u "$APP_USER" mkdir -p "$APP_HOME/.config/autostart"
    cat > "$APP_HOME/.config/autostart/vitals-kiosk.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=VitalSense Kiosk
Exec=$APP_HOME/.local/bin/vitals-kiosk.sh
X-GNOME-Autostart-enabled=true
EOF
    chown "$APP_USER": "$APP_HOME/.config/autostart/vitals-kiosk.desktop"
fi

IP="$(hostname -I | awk '{print $1}')"
echo
echo "Done. Open http://${IP:-<pi-ip>}:8000   (first sign-in: admin / admin, then choose a new password)"
echo "Linked radar: Network page -> Linked device -> http://192.168.2.20:8000 and the pairing key (same on the radar)."
echo "Logs: journalctl -u vitals -f     Clock: sudo cms6000-rtc show"
if [ "$REBOOT" = yes ]; then
    echo "Reboot now to load the DS3231 driver: sudo reboot"
    echo "After reboot, with internet: sudo cms6000-rtc sync   (sets the DS3231 the first time)"
fi
