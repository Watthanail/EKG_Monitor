"""Measurement CSV format: writer (used while recording) and reader (File Analysis).

Layout of a file:

    # VitalSense measurement,format 1          <- metadata lines start with '#'
    # file_name,<name>                            (pandas: read_csv(path, comment="#"))
    # ...
    timestamp,elapsed_s,record,hr_bpm,...,raw_hex   <- one header row
    <one row per message received from the monitor>
    # ended_at,...                              <- footer, written when recording stops

Columns are in two groups:
  processed  hr_bpm ... st3_mv - values as decoded from the monitor's packets. The app
             applies no scaling, filtering or correction of its own.
  raw        raw_* - the packet exactly as received: its waveform bytes as integers
             (0-255, 128 = baseline) and the whole packet body in hex. The original
             stream can be rebuilt byte for byte from raw_length + raw_hex.
"""

import bisect
import csv
import hashlib
import json
import os
import statistics
import time
from array import array

from cms6000_protocol import split_ecg

from . import config

FORMAT_VERSION = 1
PROCESSED_COLUMNS = {
    "hr": "hr_bpm", "spo2": "spo2_pct", "pr": "pr_bpm",
    "t1": "t1_c", "t2": "t2_c", "td": "td_c",
    "st1": "st1_mv", "st2": "st2_mv", "st3": "st3_mv",
}
COLUMNS = (["timestamp", "elapsed_s", "record"] + list(PROCESSED_COLUMNS.values())
           + ["alarm_code", "alarm_text", "note", "raw_wave_channel", "raw_wave_samples", "raw_length", "raw_hex"])
RECORD_FOR_SUBTYPE = {"ecg": "ecg", "spo2": "spo2", "temp": "temp", "resp": "resp"}
WAVE_CHANNEL = {"ecg": "ecg_area", "spo2": "pleth", "resp": "resp"}
OWNED = {"ecg": ("hr", "st1", "st2", "st3"), "spo2": ("spo2", "pr"), "temp": ("t1", "t2", "td")}


def _num(value):
    return "" if value is None else value


class Writer:
    """Writes one measurement. Not thread-safe on its own; Session serialises calls."""

    def __init__(self, path, meta):
        self.path = path
        self.rows = 0
        self.started_mono = time.monotonic()
        self.last_sync = self.started_mono
        self.f = open(path, "w", newline="", encoding="utf-8")
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self.csv = csv.writer(self.f)
        self.csv.writerow([f"# {config.APP_NAME} measurement", f"format {FORMAT_VERSION}"])
        for key, value in meta.items():
            self.csv.writerow([f"# {key}", value if not isinstance(value, (dict, list)) else json.dumps(value)])
        self.csv.writerow(["# columns", "processed = values decoded from the monitor (no app-side correction); "
                                        "raw_* = packet bytes exactly as received"])
        self.csv.writerow(COLUMNS)
        self._sync()

    def elapsed(self):
        return round(time.monotonic() - self.started_mono, 3)

    def _row(self, ts, record, values=None, alarm=("", ""), note="", channel="", samples=None, raw=None):
        row = [_iso(ts), self.elapsed(), record]
        row += [_num((values or {}).get(key)) for key in PROCESSED_COLUMNS]
        row += [alarm[0], alarm[1], note, channel, " ".join(map(str, samples)) if samples is not None else ""]
        row += [len(raw), raw.hex()] if raw is not None else ["", ""]
        self.csv.writerow(row)
        self.rows += 1
        self._maybe_sync()

    def message(self, msg, ts, values):
        kind = msg["type"]
        raw = msg.get("raw")
        if kind == "data":
            sub = msg.get("subtype", "")
            record = RECORD_FOR_SUBTYPE.get(sub, f"data_{sub}")
            wave = msg.get("wave")
            self._row(ts, record, values, channel=WAVE_CHANNEL.get(sub, sub) if wave is not None else "",
                      samples=list(wave) if wave is not None else None, raw=raw)
        elif kind == "alarm":
            self._row(ts, "alarm", alarm=(msg["alarm_code"], msg["text"]), raw=raw)
        else:
            self._row(ts, kind, raw=raw)

    def event(self, ts, note):
        self._row(ts, "event", note=note)

    def _maybe_sync(self):
        now = time.monotonic()
        if now - self.last_sync >= config.FSYNC_EVERY_S:
            self._sync()
            self.last_sync = now

    def _sync(self):
        self.f.flush()
        os.fsync(self.f.fileno())

    def close(self, footer):
        for key, value in footer.items():
            self.csv.writerow([f"# {key}", value])
        self._sync()
        self.f.close()


def _iso(ts):
    from .live import iso
    return iso(ts)


def sha256_of(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── reader ──────────────────────────────────────────────────────────────────

class Channel:
    """One waveform channel: samples stored compactly, timed per packet."""

    def __init__(self, name, group):
        self.name, self.group = name, group
        self.ends = array("d")      # elapsed time each packet arrived (end of its samples)
        self.starts = array("I")    # index of the packet's first sample in data
        self.data = bytearray()
        self.span = 1.0             # seconds covered by one packet (median arrival interval)

    def add(self, t, samples):
        self.ends.append(t)
        self.starts.append(len(self.data))
        self.data.extend(samples)

    def finish(self):
        gaps = [b - a for a, b in zip(self.ends, self.ends[1:]) if 0 < b - a < 5]
        self.span = statistics.median(gaps) if gaps else 1.0

    def _packet(self, i):
        lo = self.starts[i]
        hi = self.starts[i + 1] if i + 1 < len(self.starts) else len(self.data)
        return lo, hi

    def window(self, t0, t1, max_points):
        """Samples between t0 and t1. Raw values if they fit in max_points, otherwise a
        min/max envelope so peaks survive decimation (nothing is averaged away)."""
        first = max(0, bisect.bisect_left(self.ends, t0) - 1)
        last = min(len(self.ends), bisect.bisect_right(self.ends, t1 + self.span) + 1)
        packets = range(first, last)
        total = sum(self._packet(i)[1] - self._packet(i)[0] for i in packets)
        if total <= max_points:
            t, v = [], []
            for i in packets:
                lo, hi = self._packet(i)
                n = hi - lo
                for k in range(n):
                    ts = self.ends[i] - self.span + (k + 1) * self.span / n
                    if t0 <= ts <= t1:
                        t.append(round(ts, 4))
                        v.append(self.data[lo + k])
            return {"mode": "raw", "t": t, "v": v}
        # Envelope: split the window into buckets, min/max per bucket.
        buckets = max(1, max_points // 2)
        width = (t1 - t0) / buckets
        lo_v, hi_v = [None] * buckets, [None] * buckets
        per_packet = width >= self.span / 4
        for i in packets:
            lo, hi = self._packet(i)
            n = hi - lo
            if not n:
                continue
            if per_packet:
                mid = self.ends[i] - self.span / 2
                if not (t0 <= mid <= t1):
                    continue
                b = min(buckets - 1, int((mid - t0) / width))
                chunk = self.data[lo:hi]
                pmin, pmax = min(chunk), max(chunk)
                lo_v[b] = pmin if lo_v[b] is None else min(lo_v[b], pmin)
                hi_v[b] = pmax if hi_v[b] is None else max(hi_v[b], pmax)
            else:
                for k in range(n):
                    ts = self.ends[i] - self.span + (k + 1) * self.span / n
                    if t0 <= ts <= t1:
                        b = min(buckets - 1, int((ts - t0) / width))
                        value = self.data[lo + k]
                        lo_v[b] = value if lo_v[b] is None else min(lo_v[b], value)
                        hi_v[b] = value if hi_v[b] is None else max(hi_v[b], value)
        t = [round(t0 + (b + 0.5) * width, 4) for b in range(buckets) if lo_v[b] is not None]
        return {"mode": "envelope", "t": t,
                "min": [x for x in lo_v if x is not None], "max": [x for x in hi_v if x is not None]}


def _float(text):
    try:
        return float(text) if text != "" else None
    except ValueError:
        return None


class Recording:
    """A parsed measurement file, read-only."""

    def __init__(self, path):
        self.meta, self.footer = {}, {}
        self.series = {key: {"t": [], "v": []} for key in PROCESSED_COLUMNS}
        self.channels = {}
        self.alarms, self.events = [], []
        self.duration = 0.0
        layout = config.ECG_LAYOUT
        header = None
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if not row:
                    continue
                if row[0].startswith("#"):
                    key = row[0][1:].strip()
                    value = row[1] if len(row) > 1 else ""
                    (self.footer if header else self.meta)[key] = value
                    if key == "ecg_layout":
                        layout = value or layout
                    continue
                if header is None:
                    header = {name: i for i, name in enumerate(row)}
                    continue
                self._row(row, header, layout)
        for channel in self.channels.values():
            channel.finish()

    def _row(self, row, h, layout):
        get = lambda name: row[h[name]] if name in h and h[name] < len(row) else ""
        t = _float(get("elapsed_s")) or 0.0
        self.duration = max(self.duration, t)
        record = get("record")
        for key in OWNED.get(record, ()):
            # A blank cell is "no value" (e.g. sensor off) and stays a gap, never zero.
            self.series[key]["t"].append(t)
            self.series[key]["v"].append(_float(get(PROCESSED_COLUMNS[key])))
        if record == "alarm":
            self.alarms.append({"t": t, "code": get("alarm_code"), "text": get("alarm_text")})
        elif record == "event":
            self.events.append({"t": t, "note": get("note")})
        samples_text = get("raw_wave_samples")
        if samples_text:
            samples = bytes(int(x) for x in samples_text.split())
            channel = get("raw_wave_channel")
            if channel == "ecg_area":
                leads_code = bytes.fromhex(get("raw_hex"))[920:923] if get("raw_hex") else b"\x01\x02\x07"
                leads, resp = split_ecg(samples, layout, list(leads_code) or [1, 2, 7])
                for name, values in leads:
                    self._channel(f"ECG {name}", "ecg").add(t, values)
                if resp is not None:
                    self._channel("RESP", "resp").add(t, resp)
            else:
                name = {"pleth": "Pleth", "resp": "RESP"}.get(channel, channel)
                group = {"pleth": "spo2", "resp": "resp"}.get(channel, "other")
                self._channel(name, group).add(t, samples)

    def _channel(self, name, group):
        if name not in self.channels:
            self.channels[name] = Channel(name, group)
        return self.channels[name]

    def stats(self):
        out = {}
        for key, s in self.series.items():
            valid = [v for v in s["v"] if v is not None]
            if not s["t"]:
                continue
            out[key] = {
                "count": len(valid), "total": len(s["v"]),
                "coverage_pct": round(100 * len(valid) / len(s["v"]), 1) if s["v"] else 0,
                "min": min(valid) if valid else None, "max": max(valid) if valid else None,
                "mean": round(statistics.fmean(valid), 3) if valid else None,
                "std": round(statistics.pstdev(valid), 3) if len(valid) > 1 else None,
            }
        return out

