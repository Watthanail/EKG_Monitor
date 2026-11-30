"""Append-only audit trail: who logged in, recorded, downloaded or changed what.

One JSON object per line in DATA_DIR/audit.log. Patient data itself is never written here,
only file and recipe names, so the log can be shared with support staff.
"""

import json
import os
import threading
import time

from . import config

_lock = threading.Lock()


def log(user, action, **detail):
    entry = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "user": user or "-", "action": action, **detail}
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    with _lock:
        new = not config.AUDIT_LOG.exists()
        with open(config.AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(line)
        if new:
            try:
                os.chmod(config.AUDIT_LOG, 0o600)
            except OSError:
                pass


def tail(lines=200):
    try:
        with open(config.AUDIT_LOG, encoding="utf-8") as f:
            return [json.loads(x) for x in f.readlines()[-lines:]]
    except (OSError, json.JSONDecodeError):
        return []
