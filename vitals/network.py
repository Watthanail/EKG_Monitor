"""Wi-Fi and Ethernet configuration through NetworkManager (nmcli).

Adapted from the reference app (C:\\v3.14 app/routers/system.py) with one deliberate
change: every command is an argument list, never a shell string, so an SSID or password
containing quotes or `$(...)` cannot run anything. Write operations go through
`sudo -n nmcli`, allowed by rpi/vitals-sudoers.
"""

import ipaddress
import platform
import shutil
import subprocess

from fastapi import HTTPException

from . import config

NMCLI = shutil.which("nmcli") or "/usr/bin/nmcli"


def available():
    return platform.system() == "Linux" and shutil.which("nmcli") is not None


def _require():
    if not available():
        raise HTTPException(503, "Network settings are only available on the device (NetworkManager not found).")


def _run(args, sudo=False, timeout=20):
    cmd = (["sudo", "-n", NMCLI] if sudo else [NMCLI]) + args
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "The network command timed out.")
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip()
        if "a password is required" in detail or "a terminal is required" in detail:
            detail = "Permission denied: install rpi/vitals-sudoers on the device (see README)."
        raise HTTPException(400, detail[:300] or "Network command failed.")
    return r.stdout


def _terse(line):
    """Split one `nmcli -t` line; fields are ':'-separated with '\\:' escaping."""
    fields, cur, i = [], "", 0
    while i < len(line):
        c = line[i]
        if c == "\\" and i + 1 < len(line):
            cur += line[i + 1]
            i += 2
            continue
        if c == ":":
            fields.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    fields.append(cur)
    return fields


def _device_show(iface):
    info = {}
    try:
        out = _run(["-t", "dev", "show", iface], timeout=5)
    except HTTPException:
        return info
    for line in out.splitlines():
        key, _, value = line.partition(":")
        if key.startswith("IP4.ADDRESS"):
            info.setdefault("addresses", []).append(value)
        elif key.startswith("IP4.DNS"):
            info.setdefault("dns", []).append(value)
        else:
            info[key] = value
    return info


def _iface_summary(iface):
    d = _device_show(iface)
    address = (d.get("addresses") or [""])[0]
    ip, _, prefix = address.partition("/")
    mask = str(ipaddress.IPv4Network(f"0.0.0.0/{prefix}").netmask) if prefix else ""
    state = d.get("GENERAL.STATE", "")
    return {
        "iface": iface,
        "present": bool(d),
        "connected": state.startswith("100"),
        "state": state.partition("(")[2].rstrip(")") or state or "unavailable",
        "connection": d.get("GENERAL.CONNECTION", ""),
        "mac": d.get("GENERAL.HWADDR", ""),
        "ip": ip, "prefix": prefix, "mask": mask,
        "gateway": d.get("IP4.GATEWAY", ""),
        "dns": d.get("dns", []),
    }


# ── Wi-Fi ───────────────────────────────────────────────────────────────────

def wifi_status():
    _require()
    s = _iface_summary(config.WIFI_IFACE)
    s["ssid"], s["signal"] = "", None
    try:
        for line in _run(["-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi", "list", "--rescan", "no"], timeout=8).splitlines():
            inuse, ssid, signal = (_terse(line) + ["", "", ""])[:3]
            if inuse == "*":
                s["ssid"], s["signal"] = ssid, int(signal or 0)
    except HTTPException:
        pass
    try:
        s["radio"] = _run(["radio", "wifi"], timeout=5).strip()
    except HTTPException:
        s["radio"] = "unknown"
    return s


def wifi_scan():
    _require()
    out = _run(["-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "dev", "wifi", "list", "--rescan", "yes"], sudo=True, timeout=25)
    best = {}
    for line in out.splitlines():
        inuse, ssid, signal, security = (_terse(line) + ["", "", "", ""])[:4]
        if not ssid:
            continue   # hidden network
        entry = {"ssid": ssid, "signal": int(signal or 0), "secured": security not in ("", "--"),
                 "security": security, "active": inuse == "*"}
        if ssid not in best or entry["signal"] > best[ssid]["signal"] or entry["active"]:
            best[ssid] = entry
    saved = set(_saved_wifi_profiles().values())
    for entry in best.values():
        entry["saved"] = entry["ssid"] in saved
    return sorted(best.values(), key=lambda e: (not e["active"], -e["signal"]))


def _saved_wifi_profiles():
    """{profile name: ssid} for saved Wi-Fi connections."""
    profiles = {}
    try:
        for line in _run(["-t", "-f", "NAME,TYPE", "con", "show"], sudo=True, timeout=8).splitlines():
            name, typ = (_terse(line) + ["", ""])[:2]
            if typ == "802-11-wireless":
                ssid = _run(["-g", "802-11-wireless.ssid", "con", "show", name], sudo=True, timeout=5).strip()
                profiles[name] = ssid
    except HTTPException:
        pass
    return profiles


def wifi_connect(ssid, password):
    _require()
    if not ssid or len(ssid) > 32:
        raise HTTPException(400, "Choose a network.")
    saved = next((name for name, s in _saved_wifi_profiles().items() if s == ssid), None)
    if saved and not password:
        _run(["--wait", "30", "con", "up", "id", saved], sudo=True, timeout=40)
    else:
        if saved:
            _run(["con", "delete", "id", saved], sudo=True)   # drop an outdated password
        args = ["--wait", "30", "dev", "wifi", "connect", ssid]
        if password:
            if not 8 <= len(password) <= 63:
                raise HTTPException(400, "Wi-Fi passwords are 8 to 63 characters.")
            args += ["password", password]
        _run(args + ["ifname", config.WIFI_IFACE], sudo=True, timeout=40)
    return wifi_status()


def wifi_disconnect():
    _require()
    _run(["dev", "disconnect", config.WIFI_IFACE], sudo=True)
    return wifi_status()


def wifi_forget(ssid):
    _require()
    for name, s in _saved_wifi_profiles().items():
        if s == ssid:
            _run(["con", "delete", "id", name], sudo=True)
    return wifi_status()


# ── Ethernet ────────────────────────────────────────────────────────────────

def _eth_connection_name():
    s = _iface_summary(config.ETH_IFACE)
    if s["connection"]:
        return s["connection"]
    for line in _run(["-t", "-f", "NAME,TYPE,DEVICE", "con", "show"], sudo=True).splitlines():
        name, typ, _dev = (_terse(line) + ["", "", ""])[:3]
        if typ == "802-3-ethernet":
            return name
    raise HTTPException(404, "No Ethernet connection profile found.")


def eth_status():
    _require()
    s = _iface_summary(config.ETH_IFACE)
    s["method"] = ""
    try:
        name = _eth_connection_name()
        s["profile"] = name
        s["method"] = "static" if _run(["-g", "ipv4.method", "con", "show", name], sudo=True).strip() == "manual" else "dhcp"
        if s["method"] == "static":
            addresses = _run(["-g", "ipv4.addresses", "con", "show", name], sudo=True).strip().split(",")[0]
            ip, _, prefix = addresses.partition("/")
            s["config_ip"], s["config_mask"] = ip, str(ipaddress.IPv4Network(f"0.0.0.0/{prefix or 24}").netmask)
            s["config_gateway"] = _run(["-g", "ipv4.gateway", "con", "show", name], sudo=True).strip()
            s["config_dns"] = _run(["-g", "ipv4.dns", "con", "show", name], sudo=True).strip()
    except HTTPException:
        pass
    return s


def _check_ip(value, label):
    try:
        return str(ipaddress.IPv4Address(value.strip()))
    except ValueError:
        raise HTTPException(400, f"{label} is not a valid IPv4 address.")


def eth_configure(method, ip="", mask="", gateway="", dns=""):
    _require()
    name = _eth_connection_name()
    if method == "dhcp":
        args = ["con", "mod", name, "ipv4.method", "auto", "ipv4.addresses", "", "ipv4.gateway", "", "ipv4.dns", ""]
    elif method == "static":
        ip = _check_ip(ip, "IP address")
        try:
            prefix = ipaddress.IPv4Network(f"0.0.0.0/{mask.strip()}").prefixlen
        except ValueError:
            raise HTTPException(400, "Subnet mask is not valid (e.g. 255.255.255.0).")
        if gateway.strip():
            gateway = _check_ip(gateway, "Gateway")
            if ipaddress.IPv4Address(gateway) not in ipaddress.IPv4Network(f"{ip}/{prefix}", strict=False):
                raise HTTPException(400, "The gateway must be in the same subnet as the IP address.")
        servers = [_check_ip(d, "DNS server") for d in dns.replace(";", ",").replace(" ", ",").split(",") if d.strip()]
        args = ["con", "mod", name, "ipv4.method", "manual", "ipv4.addresses", f"{ip}/{prefix}",
                "ipv4.gateway", gateway.strip(), "ipv4.dns", ",".join(servers)]
    else:
        raise HTTPException(400, "Method must be dhcp or static.")
    _run(args, sudo=True)
    _run(["--wait", "20", "con", "up", "id", name], sudo=True, timeout=30)
    return eth_status()
