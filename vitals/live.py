"""Live data hub: decoded monitor messages in, browser events and recorder callbacks out.

The acquisition thread calls hub.on_message(). Everything the browser needs is derived
here in one place, so the Monitor page, the Overview heart and the recorder all agree on
what the hardware currently provides.
"""

import asyncio
import json
import threading
import time
from datetime import datetime

from cms6000_protocol import lead_name, split_ecg

from . import config

# What the CMS6000 stream carries, as far as the decoder knows it (see PROTOCOL.md).
# verified=False marks fields whose byte offsets have not yet been confirmed against a
# monitor with sensors attached; the UI shows a small "unverified" marker for them.
PARAMETERS = {
    "hr":   {"label": "Heart Rate",  "short": "HR",   "unit": "bpm", "decimals": 0, "group": "ecg",  "verified": False},
    "spo2": {"label": "SpO₂",        "short": "SpO₂", "unit": "%",   "decimals": 0, "group": "spo2", "verified": False},
    "pr":   {"label": "Pulse Rate",  "short": "PR",   "unit": "bpm", "decimals": 0, "group": "spo2", "verified": False},
    "t1":   {"label": "Temperature 1", "short": "T1", "unit": "°C",  "decimals": 1, "group": "temp", "verified": False},
    "t2":   {"label": "Temperature 2", "short": "T2", "unit": "°C",  "decimals": 1, "group": "temp", "verified": False},
    "td":   {"label": "Temp. Difference", "short": "TD", "unit": "°C", "decimals": 1, "group": "temp", "verified": False},
    "st1":  {"label": "ST Segment 1", "short": "ST1", "unit": "mV", "decimals": 2, "group": "ecg",  "verified": False},
    "st2":  {"label": "ST Segment 2", "short": "ST2", "unit": "mV", "decimals": 2, "group": "ecg",  "verified": False},
    "st3":  {"label": "ST Segment 3", "short": "ST3", "unit": "mV", "decimals": 2, "group": "ecg",  "verified": False},
}

# Sensor contact status, derived from the monitor's own alarm messages.
SENSORS = {
    "ecg":  {"label": "ECG leads",   "match": ("ECG", "LEAD")},
    "resp": {"label": "RESP leads",  "match": ("RESP", "LEAD")},
    "spo2": {"label": "SpO₂ probe",  "match": ("SPO2",)},
    "t1":   {"label": "T1 probe",    "match": ("T1",)},
    "t2":   {"label": "T2 probe",    "match": ("T2",)},
}
SENSOR_FOR_PARAM = {"hr": "ecg", "st1": "ecg", "st2": "ecg", "st3": "ecg", "spo2": "spo2", "pr": "spo2",
                    "t1": "t1", "t2": "t2", "td": "t1"}
ALARM_HOLD_S = 8          # the monitor cycles through active alarms; hold each this long
STALE_S = 5               # no packet for this long while connected = link stalled


def iso(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(timespec="milliseconds")


def sensor_for_alarm(text):
    upper = text.upper()
    for key, s in SENSORS.items():
        if all(word in upper for word in s["match"]):
            return key
    return None


def message_values(msg):
    """Numeric parameters carried by one decoded message, keyed as in PARAMETERS."""
    sub = msg.get("subtype")
    if sub == "ecg" and "hr" in msg:
        st = msg.get("values") or [None, None, None]
        return {"hr": msg["hr"], "st1": st[0], "st2": st[1], "st3": st[2]}
    if sub == "spo2" and "spo2_limits" in msg:
        return {"spo2": msg.get("spo2_candidate"), "pr": msg.get("pr_candidate")}
    if sub == "temp" and "t1" in msg:
        return {"t1": msg["t1"], "t2": msg["t2"], "td": msg["td"]}
    return {}


def message_waves(msg):
    """[(channel, group, samples)] for one decoded message, ECG split by the configured layout."""
    sub = msg.get("subtype")
    if "wave" not in msg:
        return []
    if sub == "ecg" and "display_leads" in msg:
        leads, resp = split_ecg(msg["wave"], config.ECG_LAYOUT, msg["display_leads"])
        waves = [(f"ECG {name}", "ecg", list(samples)) for name, samples in leads]
        if resp is not None:
            waves.append(("RESP", "resp", list(resp)))
        return waves
    if sub == "spo2":
        return [("Pleth", "spo2", list(msg["wave"]))]
    if sub == "resp":
        return [("RESP", "resp", list(msg["wave"]))]
    return []


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.loop = None
        self.clients = set()
        self.listeners = []          # recorder callbacks, run in the acquisition thread
        self.connection = {"state": "starting", "source": config.SOURCE, "peer": "", "since": iso(time.time())}
        self.values = {}             # key -> {"value", "ts"}
        self.limits = {}
        self.alarms = {}             # code -> {"text", "last"}
        self.patient = None
        self.channels = {}           # wave channel -> {"group", "rate", "last"}
        self.selected_leads = []
        self.last_rx = 0.0
        self.rx_times = []           # arrival times of data packets in the last 10 s
        self.messages = 0

    # ── called from the acquisition thread ─────────────────────────────────
    def set_connection(self, state, peer="", detail=""):
        with self.lock:
            changed = state != self.connection["state"] or peer != self.connection["peer"]
            self.connection = {"state": state, "source": config.SOURCE, "peer": peer,
                               "detail": detail, "since": iso(time.time()) if changed else self.connection["since"]}
        if changed:
            for listener in list(self.listeners):
                listener.on_event(state, peer or detail, time.time())
            self.publish({"t": "connection", **self.connection})

    def on_message(self, msg):
        now = time.time()
        mono = time.monotonic()
        with self.lock:
            self.messages += 1
            self.last_rx = mono
        for listener in list(self.listeners):
            listener.on_message(msg, now)

        kind = msg["type"]
        if kind == "alarm":
            sensor = sensor_for_alarm(msg["text"])
            with self.lock:
                self.alarms[msg["alarm_code"]] = {"text": msg["text"], "last": mono, "sensor": sensor}
            return
        if kind == "patient_info":
            fields = dict(msg["fields"])
            with self.lock:
                self.patient = {"id": fields.get(4, ""), "name": fields.get(69, "")}
            return
        if kind != "data":
            return

        with self.lock:
            self.rx_times = [t for t in self.rx_times if mono - t < 10] + [mono]
        values = message_values(msg)
        if values:
            with self.lock:
                for key, value in values.items():
                    self.values[key] = {"value": value, "ts": now}
                for name in ("hr_limits", "resp_limits", "spo2_limits", "pr_limits", "t1_limits"):
                    if name in msg:
                        self.limits[name.replace("_limits", "")] = list(msg[name])
            self.publish({"t": "vitals", "ts": iso(now), "values": values})

        waves = message_waves(msg)
        if waves:
            with self.lock:
                for channel, group, samples in waves:
                    info = self.channels.setdefault(channel, {"group": group, "rate": len(samples), "last": 0})
                    if info["last"]:
                        dt = mono - info["last"]
                        if 0.05 < dt < 5:
                            info["rate"] = info["rate"] * 0.8 + len(samples) / dt * 0.2
                    info["last"] = mono
                if "display_leads" in msg:
                    self.selected_leads = [f"ECG {lead_name(c)}" for c in msg["display_leads"]]
            self.publish({"t": "waves", "ts": iso(now),
                          "waves": [{"ch": c, "group": g, "samples": s} for c, g, s in waves]})

    # ── snapshots for the browser ──────────────────────────────────────────
    def snapshot(self):
        mono = time.monotonic()
        with self.lock:
            alarms = {code: a for code, a in self.alarms.items() if mono - a["last"] < ALARM_HOLD_S}
            self.alarms = alarms
            off = {a["sensor"] for a in alarms.values() if a["sensor"]}
            connected = self.connection["state"] == "connected"
            age = mono - self.last_rx if self.last_rx else None
            link = "no-data" if age is None else "ok" if age < STALE_S else "stalled"
            seen_groups = {info["group"] for info in self.channels.values()} | \
                          {PARAMETERS[k]["group"] for k in self.values}
            sensors = {key: ("off" if key in off else "ok") for key in SENSORS
                       if key in seen_groups or key in off or (key in ("t1", "t2") and "temp" in seen_groups)}
            return {
                "connection": dict(self.connection),
                "link": {"state": link if connected or config.SOURCE != "cms6000" else "disconnected",
                         "last_rx_age_s": None if age is None else round(age, 1),
                         "packets_per_s": round(len([t for t in self.rx_times if mono - t < 10]) / 10, 1),
                         "messages": self.messages},
                "values": {k: {"value": v["value"], "age_s": round(time.time() - v["ts"], 1),
                               "sensor_off": SENSOR_FOR_PARAM.get(k) in off}
                           for k, v in self.values.items()},
                "limits": dict(self.limits),
                "alarms": [{"code": c, "text": a["text"]} for c, a in sorted(alarms.items())],
                "sensors": sensors,
                "channels": {c: {"group": i["group"], "rate": round(i["rate"], 1)} for c, i in self.channels.items()},
                "selected_leads": list(self.selected_leads),
                "monitor_patient": self.patient,
            }

    # ── asyncio side ───────────────────────────────────────────────────────
    def publish(self, event):
        if self.loop is None:
            return
        text = json.dumps(event, separators=(",", ":"))
        try:
            self.loop.call_soon_threadsafe(self._fanout, text)
        except RuntimeError:
            pass   # loop closed during shutdown

    def _fanout(self, text):
        for queue in list(self.clients):
            if queue.full():
                continue   # slow browser: drop rather than stall the acquisition thread
            queue.put_nowait(text)

    def subscribe(self):
        queue = asyncio.Queue(maxsize=500)
        self.clients.add(queue)
        return queue

    def unsubscribe(self, queue):
        self.clients.discard(queue)


hub = Hub()
