"""Link to the other device of the system: start and stop measurements together over TCP/IP.

The system is two Raspberry Pis on one Ethernet network, each running its own copy of this app:

    Radar    IWR1843 radar,        Raspberry Pi 5   192.168.2.20
    CMS6000  patient monitor,      Raspberry Pi 4   192.168.2.25

Starting a measurement on either device first starts the same measurement on the other one
(same file name, patient details and duration). If the other device cannot start, nothing is
started, so a linked pair of files is always complete. Stopping early on one device stops the
other. Each device writes its own CSV. Both files carry the same sync_id plus the clock offset
between the two devices measured at the start, so they can be lined up afterwards.

Protocol: HTTP/JSON between the two apps, on the same port as the web page. Every request is
signed with a pairing key that is set on both devices (HMAC-SHA256 over method, path, time,
nonce and body). Requests with a wrong signature, more than SKEW_S away from this device's clock,
or a nonce that was already used are refused. The key itself never travels over the network.

This file is identical in both apps (C:\\CMS6000 and C:\\raspi_mmwave_iwr1843).
"""

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from fastapi import HTTPException, Request

from . import config, db

log = logging.getLogger("vitals.link")

SKEW_S = 300            # refuse requests whose time differs more than this from ours
TIMEOUT_S = 4           # ordinary requests (ping, stop)
START_TIMEOUT_S = 30    # start: the radar may first have to load another radar profile
POLL_S = 5              # status check interval
CLOCK_WARN_S = 2.0      # show a warning when the two clocks differ more than this

# No proxy: the linked device is on the local network.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class PeerError(Exception):
    def __init__(self, message, status=502):
        super().__init__(message)
        self.status = status


# ── settings (Network page; defaults from .env) ─────────────────────────────

def settings():
    rows = {r["key"]: r["value"] for r in db.query("SELECT key, value FROM settings WHERE key LIKE 'peer_%'")}
    enabled = rows.get("peer_enabled")
    return {
        "url": rows.get("peer_url", config.PEER_URL).strip().rstrip("/"),
        "key": rows.get("peer_key", config.PEER_KEY),
        "enabled": (enabled == "1") if enabled is not None else bool(config.PEER_URL and config.PEER_KEY),
    }


def check_url(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "http://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.path not in ("", "/") \
            or parsed.query or parsed.username:
        raise HTTPException(400, "Enter the address as http://<ip-address>:<port>, e.g. http://192.168.2.25:8000")
    return f"{parsed.scheme}://{parsed.netloc}"


def save_settings(url, key, enabled):
    url = check_url(url)
    if key is not None and key != "" and len(key) < 12:
        raise HTTPException(400, "The pairing key must be at least 12 characters.")
    with db.transaction() as conn:
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('peer_url', ?)", (url,))
        conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('peer_enabled', ?)", ("1" if enabled else "0",))
        if key is not None and key != "":      # empty = keep the current key
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('peer_key', ?)", (key,))
    link.reset()


# ── signing ─────────────────────────────────────────────────────────────────

def _sign(key, method, path, ts, nonce, body):
    text = "\n".join([method.upper(), path, ts, nonce, hashlib.sha256(body).hexdigest()])
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()


_nonces = {}
_nonce_lock = threading.Lock()


async def verified(request: Request):
    """FastAPI dependency for the device-to-device endpoints: checks the signature and
    returns the JSON body. Browser sign-in tokens are not accepted here."""
    body = await request.body()
    cfg = settings()
    if not cfg["key"] or not cfg["url"]:
        raise HTTPException(403, f"Linking is not set up on {config.DEVICE_NAME}.")
    if not cfg["enabled"]:
        raise HTTPException(403, f"Linking is turned off on {config.DEVICE_NAME}.")
    host = urlparse(cfg["url"]).hostname or ""
    try:
        expected_ip = str(ipaddress.ip_address(host))
    except ValueError:
        expected_ip = None   # a host name: rely on the signature alone
    client = request.client.host if request.client else ""
    if expected_ip and client != expected_ip:
        raise HTTPException(403, f"{config.DEVICE_NAME} only accepts link requests from {expected_ip}.")
    h = request.headers
    try:
        ts = float(h.get("x-link-time", ""))
    except ValueError:
        raise HTTPException(401, "Unsigned link request.")
    skew = time.time() - ts
    if abs(skew) > SKEW_S:
        raise HTTPException(401, f"The clocks of the two devices differ by {abs(skew):.0f} s. "
                                 "Set the date and time on both devices.")
    nonce = h.get("x-link-nonce", "")
    if not (8 <= len(nonce) <= 64):
        raise HTTPException(401, "Unsigned link request.")
    sig = _sign(cfg["key"], request.method, request.url.path, h.get("x-link-time", ""), nonce, body)
    if not hmac.compare_digest(sig, h.get("x-link-sig", "")):
        raise HTTPException(401, f"The pairing key on {config.DEVICE_NAME} does not match. "
                                 "Enter the same key on both devices.")
    now = time.time()
    with _nonce_lock:
        for old in [n for n, t in _nonces.items() if now - t > 2 * SKEW_S]:
            del _nonces[old]
        if nonce in _nonces:
            raise HTTPException(401, "Repeated link request refused.")
        _nonces[nonce] = now
    try:
        return json.loads(body or b"{}")
    except json.JSONDecodeError:
        raise HTTPException(400, "Bad link request.")


# ── client side ─────────────────────────────────────────────────────────────

def _request(method, path, body=None, timeout=TIMEOUT_S):
    cfg = settings()
    if not cfg["url"] or not cfg["key"]:
        raise PeerError("No linked device is set up (Network page).", 409)
    data = json.dumps(body).encode() if body is not None else b""
    ts, nonce = f"{time.time():.3f}", secrets.token_hex(12)
    req = urllib.request.Request(cfg["url"] + path, data=data if body is not None else None, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Link-Time", ts)
    req.add_header("X-Link-Nonce", nonce)
    req.add_header("X-Link-Sig", _sign(cfg["key"], method, path, ts, nonce, data))
    name = link.peer_name()
    t0 = time.time()
    try:
        with _opener.open(req, timeout=timeout) as r:
            payload = json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}").get("detail") or e.reason
        except (ValueError, AttributeError):
            detail = e.reason
        if isinstance(detail, list):
            detail = "; ".join(d.get("msg", "") for d in detail)
        raise PeerError(f"{name}: {detail}", 409 if e.code in (409, 507) else 502)
    except (urllib.error.URLError, OSError, ValueError) as e:
        reason = getattr(e, "reason", e)
        raise PeerError(f"{name} does not answer at {cfg['url']} ({reason}).")
    return payload, t0, time.time()


class Link:
    def __init__(self):
        self.lock = threading.Lock()
        self.local_status = lambda: {}     # set by main: what this device reports to the other one
        self.publish = None                # set by main: push a status change to the browsers
        self.wake = threading.Event()
        self.state = {}
        self.reset()

    def reset(self):
        with self.lock:
            self.state = {"reachable": None, "device": "", "kind": "", "app": "", "version": "", "ready": False,
                          "session": {}, "clock_offset_s": None, "rtt_ms": None, "checked_at": 0, "error": ""}
        self.wake.set()

    def peer_name(self):
        return self.state.get("device") or urlparse(settings()["url"]).hostname or "The linked device"

    def status(self):
        cfg = settings()
        with self.lock:
            s = dict(self.state)
        off = s["clock_offset_s"]
        return {"configured": bool(cfg["url"] and cfg["key"]), "enabled": cfg["enabled"], "url": cfg["url"],
                "key_set": bool(cfg["key"]), "name": self.peer_name(), **s,
                "clock_warning": off is not None and abs(off) > CLOCK_WARN_S}

    def active(self):
        cfg = settings()
        return bool(cfg["enabled"] and cfg["url"] and cfg["key"])

    def ping(self):
        try:
            p, t0, t1 = _request("GET", "/api/peer/ping")
            update = {"reachable": True, "device": p.get("device", ""), "kind": p.get("kind", ""),
                      "app": p.get("app", ""), "version": p.get("version", ""), "ready": bool(p.get("ready")),
                      "session": p.get("session") or {}, "clock_offset_s": round(p["time"] - (t0 + t1) / 2, 3),
                      "rtt_ms": round((t1 - t0) * 1000, 1), "error": ""}
        except (PeerError, KeyError, TypeError) as e:
            update = {"reachable": False, "ready": False, "session": {}, "error": str(e)}
        update["checked_at"] = time.time()
        with self.lock:
            changed = any(self.state.get(k) != v for k, v in update.items()
                          if k not in ("checked_at", "rtt_ms", "clock_offset_s", "session"))
            changed = changed or self.state.get("session", {}).get("state") != update["session"].get("state")
            self.state.update(update)
        if changed and self.publish:
            self.publish({"t": "peer", **self.status()})
        return self.status()

    def poll_forever(self):
        while True:
            if self.active():
                try:
                    self.ping()
                except Exception:
                    log.exception("link status check")
            self.wake.wait(POLL_S)
            self.wake.clear()

    # ── measurement control ─────────────────────────────────────────────────
    def start_peer(self, file_name, recipe, sync_id, operator):
        """Start the same measurement on the other device. Returns the sync details for the
        file header; raises PeerError if the other device did not start."""
        p, t0, t1 = _request("POST", "/api/peer/start", {
            "sync_id": sync_id, "file_name": file_name, "operator": operator, "recipe": recipe,
            "leader": {"device": config.DEVICE_NAME, "kind": config.DEVICE_KIND},
        }, timeout=START_TIMEOUT_S)
        self.wake.set()
        return {
            "sync_id": sync_id, "sync_role": "leader",
            "linked_device": p.get("device", self.peer_name()), "linked_kind": p.get("kind", ""),
            "linked_address": settings()["url"], "linked_file_name": p.get("file_name", file_name),
            "linked_started_at": p.get("started_at", ""),
            "linked_clock_offset_s": round(p["time"] - (t0 + t1) / 2, 3) if "time" in p else "",
            "linked_rtt_ms": round((t1 - t0) * 1000, 1),
        }

    def notify(self, path, sync_id, note):
        """Best effort, in the background: tell the other device a linked measurement stopped
        (path /api/peer/stop) or something happened (/api/peer/event)."""
        def run():
            try:
                _request("POST", path, {"sync_id": sync_id, "note": note, "device": config.DEVICE_NAME})
            except PeerError as e:
                log.warning("link %s not delivered: %s", path, e)
            self.wake.set()
        threading.Thread(target=run, name="link-notify", daemon=True).start()


link = Link()


def start_poller():
    threading.Thread(target=link.poll_forever, name="link-poll", daemon=True).start()
