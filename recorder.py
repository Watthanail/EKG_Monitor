"""Records the monitor stream to daily files with timestamps, for offline use on the Raspberry Pi.

    <dir>/YYYY-MM-DD.bin     raw byte stream, same format as cms6000_raw.bin (works with --replay)
    <dir>/YYYY-MM-DD.jsonl   one line per decoded message, with the receive time

Waveforms are left out of the .jsonl (they are in the .bin); each line's "bin_pos" is the
size of the .bin at that moment, so a message can be found in the raw file.
Files rotate at local midnight, but only between messages so no message is split across files.
"""

import json
from datetime import datetime
from pathlib import Path

from clock import clock_status, describe, now_iso

SKIP_FIELDS = {"raw", "wave"}


def _jsonable(value):
    return value.hex(" ") if isinstance(value, bytes) else value


class Recorder:
    def __init__(self, folder, keep_keepalive=False):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.keep_keepalive = keep_keepalive
        self.day = None
        self.raw = self.log = None

    def _open(self):
        self.close()
        self.day = datetime.now().strftime("%Y-%m-%d")
        self.raw = open(self.folder / f"{self.day}.bin", "ab")
        self.log = open(self.folder / f"{self.day}.jsonl", "a", encoding="utf-8")

    def event(self, kind, **fields):
        """Write a non-message line, e.g. connect/disconnect, always with the clock status."""
        if self.log is None:
            self._open()
        status = clock_status()
        self.log.write(json.dumps({"time": status["time"], "event": kind, "clock": status, **fields}) + "\n")
        self.log.flush()
        return describe(status)

    def write(self, data, messages, at_boundary, source=""):
        """data = one recv() chunk, messages = what the parser decoded from it,
        at_boundary = the parser holds no partial message (safe to start a new file)."""
        if self.raw is None or (at_boundary and datetime.now().strftime("%Y-%m-%d") != self.day):
            self._open()
        self.raw.write(data)
        pos = self.raw.tell()
        stamp = now_iso()
        for msg in messages:
            if msg["type"] == "keepalive" and not self.keep_keepalive:
                continue
            record = {"time": stamp, "source": source, "bin_pos": pos}
            record.update({k: _jsonable(v) for k, v in msg.items() if k not in SKIP_FIELDS})
            self.log.write(json.dumps(record, ensure_ascii=False) + "\n")
        self.raw.flush()
        self.log.flush()

    def close(self):
        for f in (self.raw, self.log):
            if f:
                f.close()
        self.raw = self.log = None
