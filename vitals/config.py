"""Settings, read from environment variables (systemd loads them from .env on the Pi).

Every value has a default that works on a development PC with no .env at all.
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = BASE_DIR / "web"


def _env(name, default):
    return os.environ.get(name, default)


APP_NAME = _env("VITALS_APP_NAME", "VitalSense")
DEVICE_KIND = "cms6000"
DEVICE_NAME = _env("VITALS_DEVICE_NAME", "CMS6000")   # how the linked radar device names this one
VERSION = (BASE_DIR / "VERSION").read_text().strip() if (BASE_DIR / "VERSION").exists() else "dev"

# Storage. Everything the device produces lives under DATA_DIR so one folder holds all
# patient data (easy to back up, to protect, and to wipe).
DATA_DIR = Path(_env("VITALS_DATA_DIR", str(BASE_DIR / "data"))).resolve()
DB_PATH = DATA_DIR / "vitals.db"
RECORDINGS_DIR = DATA_DIR / "recordings"
AUDIT_LOG = DATA_DIR / "audit.log"
SECRET_FILE = DATA_DIR / "session_secret"

# Data source: cms6000 = live monitor over TCP, replay = play back a capture file,
# demo = synthetic signals for showroom / testing (clearly labelled in the UI).
SOURCE = _env("VITALS_SOURCE", "cms6000")
MONITOR_PORT = int(_env("VITALS_MONITOR_PORT", "515"))
REPLAY_FILE = _env("VITALS_REPLAY_FILE", "")
ECG_LAYOUT = _env("VITALS_ECG_LAYOUT", "block7")  # see cms6000_protocol.ECG_LAYOUTS

WEB_HOST = _env("VITALS_WEB_HOST", "0.0.0.0")
WEB_PORT = int(_env("VITALS_WEB_PORT", "8000"))

# Measurements
MIN_DURATION_S = 10
MAX_DURATION_S = int(_env("VITALS_MAX_DURATION_S", str(4 * 3600)))
MIN_FREE_BYTES = 200 * 1024 * 1024   # refuse to start a recording with less free space than this
FSYNC_EVERY_S = 5                    # flush recorded rows to the SD card at least this often

# Security
TOKEN_TTL_S = int(_env("VITALS_TOKEN_TTL_S", str(12 * 3600)))
MAX_LOGIN_FAILURES = 5
LOCKOUT_S = 300
MIN_PASSWORD_LEN = 8

# Linked device (vitals/link.py): the radar Raspberry Pi that records together with this one.
# These are defaults; an administrator can change them on the Network page.
PEER_URL = _env("VITALS_PEER_URL", "")      # e.g. http://192.168.2.20:8000
PEER_KEY = _env("VITALS_PEER_KEY", "")      # same pairing key on both devices

# Network page. "eth0"/"wlan0" are the Raspberry Pi defaults.
WIFI_IFACE = _env("VITALS_WIFI_IFACE", "wlan0")
ETH_IFACE = _env("VITALS_ETH_IFACE", "eth0")
