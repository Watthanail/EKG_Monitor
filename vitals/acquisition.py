"""Data sources. Each runs in its own thread and feeds decoded messages to the hub.

  cms6000  listen on TCP (default 515) for the patient monitor - the real device
  replay   play back a saved raw capture in a loop
  demo     synthetic CMS6000 packets, built byte-for-byte in the monitor's own format
           and decoded by the same parser, so recording and CSV output are exercised
           exactly as with the real monitor. The UI labels this source as demo data.
"""

import logging
import math
import socket
import struct
import threading
import time
from pathlib import Path

from cms6000_protocol import StreamParser, decode

from . import config
from .live import hub

log = logging.getLogger("vitals.acquisition")


def _cms6000_listener(port):
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind(("0.0.0.0", port))
    except OSError as e:
        hub.set_connection("error", detail=f"cannot listen on TCP {port}: {e}")
        log.error("cannot listen on TCP %s: %s", port, e)
        return
    srv.listen(1)
    while True:
        hub.set_connection("waiting", detail=f"TCP port {port}")
        conn, addr = srv.accept()
        conn.settimeout(15)   # keepalives arrive every cycle; 15 s of silence = link lost
        hub.set_connection("connected", peer=addr[0])
        parser = StreamParser()
        try:
            with conn:
                while data := conn.recv(4096):
                    for msg in parser.feed(data):
                        hub.on_message(msg)
        except OSError as e:
            log.warning("monitor connection error: %s", e)
        hub.set_connection("disconnected", peer=addr[0])


def _replay(path, cycle_s=1.0):
    try:
        messages = StreamParser().feed(Path(path).read_bytes())
    except OSError as e:
        hub.set_connection("error", detail=f"replay file: {e}")
        return
    hub.set_connection("connected", peer=f"replay:{Path(path).name}")
    while True:
        for msg in messages:
            hub.on_message(msg)
            if msg["type"] == "keepalive":
                time.sleep(cycle_s)


# ── demo: synthetic packets in the CMS6000 format ───────────────────────────

def _frame(msg_type, payload, size):
    body = bytearray(size)
    body[0], body[1] = 0x05, msg_type
    body[2:2 + len(payload)] = payload
    return body


def _ecg_body(wave, hr, st):
    body = _frame(0x46, b"", 989)
    body[4] = 0x14
    body[6:902] = bytes(wave)
    body[902:906] = b"\xff\xff\xff\xff"
    struct.pack_into("<3f", body, 906, *st)
    struct.pack_into("<h", body, 918, hr)
    body[920:923] = bytes([1, 2, 7])
    body[923:926] = bytes([3, 3, 3])
    struct.pack_into("<3h", body, 933, 160, 50, 1)
    struct.pack_into("<3h", body, 939, 30, 8, 2)
    return bytes(body)


def _spo2_body(wave, spo2, pr):
    body = _frame(0x46, b"", 286)
    body[4] = 0x15
    body[6:262] = bytes(wave)
    body[262:266] = b"\xff\xff\xff\xff"
    struct.pack_into("<3h", body, 266, 100, 90, 2)
    struct.pack_into("<3h", body, 272, 160, 50, 2)
    struct.pack_into("<2h", body, 278, spo2, pr)
    return bytes(body)


def _temp_body(t1, t2):
    body = _frame(0x46, b"", 56)
    body[4] = 0x17
    struct.pack_into("<3f", body, 6, t1, t2, abs(t1 - t2))
    struct.pack_into("<2f", body, 18, 39.0, 36.0)
    struct.pack_into("<2f", body, 28, 39.0, 36.0)
    return bytes(body)


def _patient_body():
    body = _frame(0x3E, b"", 238)
    for offset, text in ((4, "DEMO-0001"), (69, "DEMO PATIENT")):
        body[offset:offset + len(text)] = text.encode()
    return bytes(body)


def _ecg_shape(phase):
    return (0.15 * math.exp(-((phase - 0.2) / 0.03) ** 2) - 0.15 * math.exp(-((phase - 0.36) / 0.008) ** 2)
            + 1.0 * math.exp(-((phase - 0.38) / 0.01) ** 2) - 0.25 * math.exp(-((phase - 0.40) / 0.01) ** 2)
            + 0.3 * math.exp(-((phase - 0.65) / 0.05) ** 2))


def _demo():
    hub.set_connection("connected", peer="demo")
    hub.on_message(decode(_patient_body()))
    t, phase = 0.0, 0.0   # phase is integrated so a changing heart rate never makes beats jump
    lead_gain = [0.6, 0.9, 0.3, -0.75, 0.15, 0.6, -0.8]   # I, II, III, aVR, aVL, aVF, V
    while True:
        hr = 72 + 4 * math.sin(t / 40) + 2 * math.sin(t / 7)
        rr = 15
        ecg_wave = bytearray(896)
        pleth = bytearray(256)
        for i in range(256):            # 256 Hz master clock: pleth every sample, ECG every 2nd
            ts = t + i / 256
            p = (phase + i / 256 * hr / 60) % 1.0
            breath = math.sin(2 * math.pi * rr / 60 * ts)
            pulse = math.exp(-((p - 0.5) / 0.12) ** 2) + 0.35 * math.exp(-((p - 0.75) / 0.08) ** 2)
            pleth[i] = int(40 + 160 * pulse * (1 + 0.1 * breath))
            if i % 2 == 0:
                v = _ecg_shape(p) + 0.04 * breath
                for lead, gain in enumerate(lead_gain):
                    ecg_wave[lead * 128 + i // 2] = max(0, min(255, int(128 + 90 * gain * v)))
        phase = (phase + hr / 60) % 1.0
        spo2 = 97 + round(math.sin(t / 30))
        for body in (_ecg_body(ecg_wave, round(hr), (0.02, 0.05, -0.01)),
                     _temp_body(36.6 + 0.2 * math.sin(t / 120), 36.2 + 0.1 * math.sin(t / 90)),
                     _spo2_body(pleth, spo2, round(hr)), bytes([0x05, 0x47])):
            hub.on_message(decode(body))
        t += 1
        time.sleep(1)


def start():
    if config.SOURCE == "demo":
        target, args = _demo, ()
    elif config.SOURCE == "replay":
        target, args = _replay, (config.REPLAY_FILE,)
    else:
        target, args = _cms6000_listener, (config.MONITOR_PORT,)
    thread = threading.Thread(target=_guarded, args=(target, args), name="acquisition", daemon=True)
    thread.start()
    return thread


def _guarded(target, args):
    """Restart the source after an unexpected error instead of silently going dead."""
    while True:
        try:
            target(*args)
            return
        except Exception:
            log.exception("data source crashed; restarting in 3 s")
            hub.set_connection("error", detail="data source error, restarting")
            time.sleep(3)
