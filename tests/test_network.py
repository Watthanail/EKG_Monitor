"""Network page logic, tested against a fake nmcli (runs on any OS).

    python tests/test_network.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import HTTPException

from vitals import network

calls = []
DEVICE = {
    "wlan0": "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Clinic WiFi\nGENERAL.HWADDR:AA:BB:CC:00:11:22\n"
             "IP4.ADDRESS[1]:192.168.10.42/24\nIP4.GATEWAY:192.168.10.1\nIP4.DNS[1]:8.8.8.8\n",
    "eth0": "GENERAL.STATE:100 (connected)\nGENERAL.CONNECTION:Wired connection 1\nGENERAL.HWADDR:AA:BB:CC:00:11:33\n"
            "IP4.ADDRESS[1]:192.168.1.100/24\nIP4.GATEWAY:\n",
}


def fake_run(args, sudo=False, timeout=20):
    calls.append((tuple(args), sudo))
    if args[:3] == ["-t", "dev", "show"]:
        return DEVICE[args[3]]
    if "IN-USE,SSID,SIGNAL,SECURITY" in args:
        return "*:Clinic WiFi:78:WPA2\n:Guest\\:Net:40:\n:Clinic WiFi:60:WPA2\n:::\n"
    if "IN-USE,SSID,SIGNAL" in args:
        return "*:Clinic WiFi:78\n"
    if args[:2] == ["radio", "wifi"]:
        return "enabled\n"
    if "NAME,TYPE" in args:
        return "Clinic WiFi:802-11-wireless\nWired connection 1:802-3-ethernet\n"
    if args[:2] == ["-g", "802-11-wireless.ssid"]:
        return "Clinic WiFi\n"
    if args[:2] == ["-g", "ipv4.method"]:
        return "manual\n"
    if args[:2] == ["-g", "ipv4.addresses"]:
        return "192.168.1.100/24\n"
    if args[:2] == ["-g", "ipv4.gateway"]:
        return "\n"
    if args[:2] == ["-g", "ipv4.dns"]:
        return "\n"
    return ""


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def refused(fn, *args):
    try:
        fn(*args)
    except HTTPException as e:
        return e.status_code == 400
    return False


def main():
    network.available = lambda: True
    network._run = fake_run

    check(network._terse(r"*:Guest\:Net:40:") == ["*", "Guest:Net", "40", ""], "terse parser handles escaped colons")

    w = network.wifi_status()
    check(w["connected"] and w["ssid"] == "Clinic WiFi" and w["ip"] == "192.168.10.42" and w["signal"] == 78, "Wi-Fi status")

    nets = network.wifi_scan()
    check([n["ssid"] for n in nets] == ["Clinic WiFi", "Guest:Net"], "scan de-duplicates, active network first")
    check(nets[0]["saved"] and nets[0]["secured"] and not nets[1]["secured"], "scan flags saved / secured networks")

    e = network.eth_status()
    check(e["method"] == "static" and e["config_ip"] == "192.168.1.100" and e["config_mask"] == "255.255.255.0", "Ethernet status")

    calls.clear()
    evil = 'x"; rm -rf / #'
    network.wifi_connect("Cafe $(reboot)", evil)
    connect = [c for c in calls if "connect" in c[0]][0]
    check(connect[1] and evil in connect[0] and "Cafe $(reboot)" in connect[0], "SSID/password passed as plain arguments with sudo")

    calls.clear()
    network.wifi_connect("Clinic WiFi", "")
    check(any(c[0][:4] == ("--wait", "30", "con", "up") for c in calls), "saved network reconnects without a password")

    check(refused(network.wifi_connect, "Cafe", "short"), "too-short Wi-Fi password refused")
    check(refused(network.eth_configure, "static", "999.1.1.1", "255.255.255.0"), "invalid IP refused")
    check(refused(network.eth_configure, "static", "192.168.1.50", "255.0.255.0"), "invalid mask refused")
    check(refused(network.eth_configure, "static", "192.168.1.50", "255.255.255.0", "10.0.0.1"), "gateway outside subnet refused")

    calls.clear()
    network.eth_configure("static", "192.168.1.50", "255.255.255.0", "192.168.1.1", "8.8.8.8 1.1.1.1")
    mod = [c[0] for c in calls if c[0][:2] == ("con", "mod")][0]
    check(mod == ("con", "mod", "Wired connection 1", "ipv4.method", "manual", "ipv4.addresses", "192.168.1.50/24",
                  "ipv4.gateway", "192.168.1.1", "ipv4.dns", "8.8.8.8,1.1.1.1"), "static IP applied with prefix and DNS list")

    calls.clear()
    network.eth_configure("dhcp")
    mod = [c[0] for c in calls if c[0][:2] == ("con", "mod")][0]
    check(mod[3:5] == ("ipv4.method", "auto"), "DHCP applied")
    print("\nAll network checks passed.")


if __name__ == "__main__":
    main()
