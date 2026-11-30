#!/bin/bash
# Touchscreen kiosk: wait for the VitalSense UI, then open it full screen.
# Installed by `sudo KIOSK=1 ./rpi/setup.sh` and started at desktop login.
URL="http://localhost:${VITALS_WEB_PORT:-8000}"
for i in $(seq 1 120); do
  curl -s -o /dev/null "$URL" && break
  sleep 1
done
# Hide the "Chromium didn't shut down correctly" bubble after a power cut.
PREF="$HOME/.config/chromium/Default/Preferences"
[ -f "$PREF" ] && sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"[^"]*"/"exit_type":"Normal"/' "$PREF"
exec chromium --kiosk "$URL" --noerrdialogs --disable-infobars --no-first-run \
  --disable-session-crashed-bubble --password-store=basic --overscroll-history-navigation=0
