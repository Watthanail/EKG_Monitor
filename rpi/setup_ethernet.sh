#!/usr/bin/env bash
# Give the CMS6000 Pi's Ethernet port a fixed IP (default 192.168.2.25/24; the radar Pi is 192.168.2.20).
#   sudo ./setup_ethernet.sh                    -> 192.168.2.25/24, no gateway
#   sudo ./setup_ethernet.sh 192.168.2.25/24 192.168.2.1   -> with a gateway/router
# With no gateway, Wi-Fi keeps being the internet route; Ethernet is the link to the radar Pi and the patient monitor.
# WARNING: if you are connected over SSH *through Ethernet* right now, you will be
# disconnected - reconnect with  ssh <user>@192.168.2.25
set -euo pipefail
IP="${1:-192.168.2.25/24}"
GATEWAY="${2:-}"
IFACE="${IFACE:-eth0}"
[ "$(id -u)" -eq 0 ] || { echo "Please run with sudo"; exit 1; }

if command -v nmcli >/dev/null && systemctl is-active --quiet NetworkManager; then
  echo "NetworkManager detected (Raspberry Pi OS Bookworm or newer)"
  nmcli connection delete vitals-eth >/dev/null 2>&1 || true
  nmcli connection add type ethernet ifname "$IFACE" con-name vitals-eth \
      ipv4.method manual ipv4.addresses "$IP" ipv6.method ignore \
      connection.autoconnect yes connection.autoconnect-priority 100 >/dev/null
  if [ -n "$GATEWAY" ]; then
    nmcli connection modify vitals-eth ipv4.gateway "$GATEWAY"
  else
    nmcli connection modify vitals-eth ipv4.never-default yes
  fi
  nmcli connection up vitals-eth >/dev/null 2>&1 \
    || echo "(Ethernet cable not connected yet - the address is applied as soon as you plug it in)"
else
  echo "dhcpcd detected (Raspberry Pi OS Bullseye or older)"
  sed -i '/# >>> mmwave/,/# <<< mmwave/d' /etc/dhcpcd.conf
  {
    echo "# >>> mmwave"
    echo "interface $IFACE"
    echo "static ip_address=$IP"
    [ -n "$GATEWAY" ] && echo "static routers=$GATEWAY"
    echo "# <<< mmwave"
  } >> /etc/dhcpcd.conf
  systemctl restart dhcpcd
fi

sleep 2
echo; ip -4 addr show "$IFACE" | grep inet || true
echo "Done. Ethernet = $IP"
