"""CMS6000 live monitor: receives the monitor's TCP stream and shows it in a browser.

    python monitor_app.py                            # wait for the real monitor on port 515
    python monitor_app.py --replay cms6000_raw.bin   # play back a saved capture
    python monitor_app.py --demo                     # synthetic waveforms, to test the screen only
    python monitor_app.py --record data              # also keep daily timestamped files in data/

Then open http://localhost:8080 (or http://<this-pc-ip>:8080 from another computer).
Uses only the Python standard library.
"""

import argparse
import json
import math
import queue
import socket
import threading
import time
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from clock import clock_status, describe
from cms6000_protocol import ECG_LAYOUTS, StreamParser, lead_name, split_ecg
from recorder import Recorder

PAGE = Path(__file__).with_name("monitor.html")
ECG_LAYOUT = "block7"  # set from --ecg-layout


class Hub:
    """Fans events out to every open browser. Keeps the latest value events for new viewers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.clients = set()
        self.state = {}

    def publish(self, event, key=None):
        data = json.dumps(event)
        with self.lock:
            if key:
                self.state[key] = data
            for q in self.clients:
                try:
                    q.put_nowait(data)
                except queue.Full:
                    pass  # slow viewer: drop rather than block the receiver

    def subscribe(self):
        q = queue.Queue(maxsize=1000)
        with self.lock:
            for data in self.state.values():
                q.put_nowait(data)
            self.clients.add(q)
        return q

    def unsubscribe(self, q):
        with self.lock:
            self.clients.discard(q)


def publish_message(hub, msg):
    """Turn one decoded CMS6000 message into browser events."""
    kind = msg["type"]
    if kind == "patient_info":
        fields = dict(msg["fields"])  # offset -> text; offsets from PROTOCOL.md (speculative)
        hub.publish({"t": "patient", "id": fields.get(4, ""), "name": fields.get(69, ""),
                     "fields": [text for _, text in msg["fields"]]}, "patient")
    elif kind == "alarm":
        hub.publish({"t": "alarm", "code": msg["alarm_code"], "text": msg["text"]})
    elif kind == "data":
        sub = msg.get("subtype")
        if sub == "ecg" and "hr" in msg:
            channels, resp = split_ecg(msg["wave"], ECG_LAYOUT, msg["display_leads"])
            hub.publish({"t": "ecg", "channels": [{"name": n, "wave": w} for n, w in channels],
                         "selected": [lead_name(c) for c in msg["display_leads"]]})
            if resp is not None:
                hub.publish({"t": "resp", "wave": resp})
            hub.publish({"t": "hr", "value": msg["hr"], "st": msg["values"],
                         "limits": msg["hr_limits"]}, "hr")
            hub.publish({"t": "resplim", "limits": msg["resp_limits"]}, "resplim")
        elif sub == "spo2" and "spo2_limits" in msg:
            hub.publish({"t": "spo2", "wave": list(msg["wave"])})
            hub.publish({"t": "spo2val", "spo2": msg["spo2_candidate"], "pr": msg["pr_candidate"],
                         "limits": msg["spo2_limits"], "pr_limits": msg["pr_limits"]}, "spo2val")
        elif sub == "temp" and "t1" in msg:
            hub.publish({"t": "temp", "t1": msg["t1"], "t2": msg["t2"], "td": msg["td"],
                         "limits": msg["t1_limits"]}, "temp")
        else:
            if sub == "resp" and "wave" in msg:
                hub.publish({"t": "resp", "wave": list(msg["wave"])})
            hub.publish({"t": "undecoded", "subtype": sub, "len": len(msg["raw"])})


def print_raw(msg, mode, count):
    """Print one message's raw bytes (body after the 2-byte length) to the terminal."""
    if mode == "off" or "raw" not in msg:
        return
    raw = msg["raw"]
    kind = msg.get("subtype", msg["type"])
    stamp = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
    head = f"[{stamp}] #{count:<5} len={len(raw):<4} {kind:<12}"
    if mode == "short":
        more = f" ... (+{len(raw) - 32} bytes)" if len(raw) > 32 else ""
        print(f"{head} {raw[:32].hex(' ')}{more}")
    else:
        print(head)
        for i in range(0, len(raw), 32):
            print(f"    {i:04x}  {raw[i:i + 32].hex(' ')}")


def set_status(hub, status, detail=""):
    hub.publish({"t": "conn", "status": status, "detail": detail}, "conn")
    print(f"[{time.strftime('%H:%M:%S')}] {status} {detail}")


def run_listener(hub, port, save_path, raw_mode, recorder=None):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(1)
    while True:
        set_status(hub, "waiting", f"for monitor on TCP port {port}")
        conn, addr = srv.accept()
        conn.settimeout(15)  # keepalives arrive every cycle; silence means the link is gone
        set_status(hub, "connected", addr[0])
        if recorder:
            print(recorder.event("connected", source=addr[0]))
        parser = StreamParser()
        count = 0
        try:
            with conn, (open(save_path, "ab") if save_path else nullcontext()) as raw:
                while data := conn.recv(4096):
                    if raw:
                        raw.write(data)
                    messages = parser.feed(data)
                    if recorder:
                        recorder.write(data, messages, not parser.buf, addr[0])
                    for msg in messages:
                        count += 1
                        print_raw(msg, raw_mode, count)
                        publish_message(hub, msg)
        except OSError as e:
            print(f"Connection error: {e}")
        set_status(hub, "disconnected", addr[0])
        if recorder:
            recorder.event("disconnected", source=addr[0], partial_bytes=len(parser.buf))


def run_replay(hub, path, cycle_seconds, raw_mode):
    messages = StreamParser().feed(Path(path).read_bytes())
    while True:
        set_status(hub, "replay", Path(path).name)
        for count, msg in enumerate(messages, 1):
            print_raw(msg, raw_mode, count)
            publish_message(hub, msg)
            if msg["type"] == "keepalive":  # one keepalive per data cycle
                time.sleep(cycle_seconds)


def run_demo(hub):
    """Synthetic signals so the screen can be checked without a monitor. Not real data."""
    set_status(hub, "demo", "synthetic signals - NOT patient data")
    publish_message(hub, {"type": "patient_info", "fields": [(4, "DEMO-0001"), (69, "DEMO PATIENT")]})
    rate, t, hr = 128, 0.0, 72
    while True:
        ecg, pleth = [], []
        for _ in range(rate):
            phase = (t * hr / 60) % 1.0
            v = 0.15 * math.exp(-((phase - 0.2) / 0.03) ** 2)        # P
            v -= 0.15 * math.exp(-((phase - 0.36) / 0.008) ** 2)     # Q
            v += 1.0 * math.exp(-((phase - 0.38) / 0.01) ** 2)       # R
            v -= 0.25 * math.exp(-((phase - 0.40) / 0.01) ** 2)      # S
            v += 0.3 * math.exp(-((phase - 0.65) / 0.05) ** 2)       # T
            ecg.append(v)
            p = math.exp(-((phase - 0.5) / 0.12) ** 2) + 0.35 * math.exp(-((phase - 0.75) / 0.08) ** 2)
            pleth.append(int(30 + 180 * p))
            t += 1 / rate
        # Einthoven/Goldberger relations from leads I and II; V is a scaled, inverted copy.
        lead_i, lead_ii = [0.6 * v for v in ecg], [0.9 * v for v in ecg]
        derived = {
            "I": lead_i, "II": lead_ii,
            "III": [b - a for a, b in zip(lead_i, lead_ii)],
            "aVR": [-(a + b) / 2 for a, b in zip(lead_i, lead_ii)],
            "aVL": [a - b / 2 for a, b in zip(lead_i, lead_ii)],
            "aVF": [b - a / 2 for a, b in zip(lead_i, lead_ii)],
            "V": [-0.8 * v for v in ecg],
        }
        channels = [{"name": n, "wave": [max(0, min(255, int(128 + 100 * v))) for v in w]}
                    for n, w in derived.items()]
        resp = [int(128 + 60 * math.sin(2 * math.pi * 15 / 60 * (t - 1 + i / rate))) for i in range(rate)]
        hub.publish({"t": "ecg", "channels": channels, "selected": ["I", "II", "V"]})
        hub.publish({"t": "resp", "wave": resp})
        hub.publish({"t": "hr", "value": hr, "st": [0.0, 0.0, 0.0], "limits": [160, 62]}, "hr")
        hub.publish({"t": "resplim", "limits": [30, 8]}, "resplim")
        hub.publish({"t": "respval", "value": 15}, "respval")
        hub.publish({"t": "spo2", "wave": list(pleth)})
        hub.publish({"t": "spo2val", "spo2": 98, "pr": hr, "limits": [100, 90], "pr_limits": [160, 63]}, "spo2val")
        hub.publish({"t": "temp", "t1": 36.8, "t2": 36.5, "td": 0.3, "limits": [39.0, 36.0]}, "temp")
        time.sleep(1)


def make_handler(hub):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path in ("/", "/index.html"):
                body = PAGE.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/events":
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                q = hub.subscribe()
                try:
                    while True:
                        try:
                            chunk = f"data: {q.get(timeout=15)}\n\n"
                        except queue.Empty:
                            chunk = ": ping\n\n"
                        self.wfile.write(chunk.encode())
                        self.wfile.flush()
                except OSError:
                    pass  # browser closed
                finally:
                    hub.unsubscribe(q)
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    return Handler


def main():
    ap = argparse.ArgumentParser(description="CMS6000 live monitor (browser UI)")
    ap.add_argument("--port", type=int, default=515, help="TCP port the monitor connects to (default 515)")
    ap.add_argument("--web-port", type=int, default=8080, help="port for the browser page (default 8080)")
    ap.add_argument("--save", metavar="FILE", help="also append the raw stream to FILE")
    ap.add_argument("--record", metavar="DIR",
                    help="keep daily files DIR/YYYY-MM-DD.bin (raw) and .jsonl (decoded, with receive time)")
    ap.add_argument("--replay", metavar="FILE", help="play back a saved capture instead of listening")
    ap.add_argument("--cycle", type=float, default=1.0, help="replay: seconds per data cycle (default 1.0)")
    ap.add_argument("--demo", action="store_true", help="show synthetic signals (not patient data)")
    ap.add_argument("--raw", choices=["short", "full", "off"], default="short",
                    help="print raw bytes of each message in the terminal: short = first 32 bytes "
                         "(default), full = every byte, off = none")
    ap.add_argument("--ecg-layout", choices=ECG_LAYOUTS, default="block7",
                    help="how the ECG wave bytes are packed (unconfirmed): block7 = 7 leads one after "
                         "another (default), interleave7 = 7 leads sample by sample, ecg3resp = "
                         "ECG1-3 x 256 + RESP x 128. Try another if waves look like noise")
    args = ap.parse_args()

    global ECG_LAYOUT
    ECG_LAYOUT = args.ecg_layout
    hub = Hub()
    print(describe(clock_status()))
    recorder = Recorder(args.record) if args.record else None
    if args.demo:
        source = threading.Thread(target=run_demo, args=(hub,), daemon=True)
    elif args.replay:
        source = threading.Thread(target=run_replay, args=(hub, args.replay, args.cycle, args.raw), daemon=True)
    else:
        source = threading.Thread(target=run_listener, args=(hub, args.port, args.save, args.raw, recorder),
                                  daemon=True)
    source.start()

    if recorder and (args.demo or args.replay):
        print("Note: --record only records the live monitor, not --demo or --replay")

    web = ThreadingHTTPServer(("0.0.0.0", args.web_port), make_handler(hub))
    web.daemon_threads = True
    print(f"Monitor page: http://localhost:{args.web_port}   (Ctrl+C to stop)")
    try:
        web.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
