"""Decoder for the CMS6000 live TCP stream.

Framing (confirmed: parses cms6000_raw.bin end to end with no leftover bytes):

    [len: uint16 LE] [body: len bytes]
    body[0] = 0x05 (constant), body[1] = message type

Field layouts beyond the framing are partly guesswork from a capture where every
sensor was disconnected; see PROTOCOL.md for the confidence of each field.
Run `python cms6000_protocol.py cms6000_raw.bin` to decode a capture offline.
"""

import struct
import sys
from collections import Counter

INVALID = 9999  # "no value" sentinel, seen both as int16 (0f 27) and float32 (00 3c 1c 46)

MSG_TYPES = {
    0x3C: "hello",
    0x3E: "patient_info",
    0x41: "config",
    0x43: "ack",
    0x45: "status",
    0x46: "data",
    0x47: "keepalive",
    0x49: "alarm",
}

DATA_SUBTYPES = {
    0x14: "ecg",
    0x15: "spo2",
    0x16: "resp",  # listed in config between SpO2 and TEMP but never sent in the capture (speculative name)
    0x17: "temp",
}

WAVE_END = b"\xff\xff\xff\xff"  # follows the waveform in both ECG and SpO2 packets

# ECG wave area is 896 bytes. Candidate layouts (none confirmed: the capture has only flat signals):
#   block7      7 leads x 128 samples, one lead after another   (896 = 7 x 128)
#   interleave7 7 leads x 128 samples, sample by sample
#   ecg3resp    ECG1/ECG2/ECG3 x 256 samples + RESP x 128      (896 = 3 x 256 + 128)
ECG_LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V"]
ECG_LAYOUTS = ("block7", "interleave7", "ecg3resp")


def lead_name(code):
    return ECG_LEADS[code - 1] if 1 <= code <= len(ECG_LEADS) else f"?{code}"


def split_ecg(wave, layout="block7", display_leads=(1, 2, 7)):
    """Return ([(lead name, samples)], resp samples or None) for one ECG packet's wave area."""
    if layout == "ecg3resp":
        ecg = [(lead_name(code), list(wave[i * 256:(i + 1) * 256])) for i, code in enumerate(display_leads)]
        return ecg, list(wave[768:896])
    n = len(ECG_LEADS)
    if layout == "interleave7":
        return [(ECG_LEADS[i], list(wave[i::n])) for i in range(n)], None
    size = len(wave) // n
    return [(ECG_LEADS[i], list(wave[i * size:(i + 1) * size])) for i in range(n)], None


def _int16(body, offset):
    return struct.unpack_from("<h", body, offset)[0]


def _plausible(v, lo, hi):
    return v if lo <= v <= hi else None


def _value(v):
    return None if round(v) == INVALID else v


def _floats(body, offset, count):
    return [_value(round(v, 2)) for v in struct.unpack_from(f"<{count}f", body, offset)]


def _ascii_runs(body, min_len=3):
    """Return [(offset, text)] for printable ASCII runs, used for fields not yet mapped."""
    runs, start = [], None
    for i, b in enumerate(body + b"\0"):
        if 0x20 <= b < 0x7F:
            start = i if start is None else start
        else:
            if start is not None and i - start >= min_len:
                runs.append((start, body[start:i].decode("ascii")))
            start = None
    return runs


class StreamParser:
    """Turns arbitrary recv() chunks into complete message bodies."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data):
        self.buf += data
        messages = []
        while len(self.buf) >= 2:
            n = struct.unpack_from("<H", self.buf)[0]
            if len(self.buf) < 2 + n:
                break
            body = bytes(self.buf[2:2 + n])
            del self.buf[:2 + n]
            if n < 2 or body[0] != 0x05:
                # Lost sync: drop one byte and look for the next valid header.
                self.buf[:0] = body[1:]
                messages.append({"type": "unknown", "raw": body})
                continue
            messages.append(decode(body))
        return messages


def decode(body):
    msg_type = body[1]
    msg = {"type": MSG_TYPES.get(msg_type, f"0x{msg_type:02x}"), "raw": body}

    if msg_type == 0x49:
        msg["alarm_code"] = body[2]
        msg["text"] = body[3:].split(b"\0")[0].decode("ascii", "replace")

    elif msg_type == 0x3E:
        msg["fields"] = _ascii_runs(body)

    elif msg_type == 0x46 and len(body) > 6:
        sub = body[4]
        msg["subtype"] = DATA_SUBTYPES.get(sub, f"0x{sub:02x}")
        # Alarm limits come as int16 triplets (high, low, level), e.g. SpO2 100/90/2, PR 160/63/2.
        if sub == 0x14 and len(body) >= 989:
            msg["wave"] = body[6:902]  # uint8 samples, 0x80 = baseline
            msg["values"] = _floats(body, 906, 3)  # ST1/ST2/ST3 (likely)
            msg["hr"] = _value(_int16(body, 918))  # speculative
            # Lead shown as ECG1/ECG2/ECG3, 1-based into ECG_LEADS (capture: 01 02 07 = I, II, V)
            msg["display_leads"] = list(body[920:923])
            msg["gains"] = list(body[923:926])  # 03 03 03, likely gain setting per channel
            msg["hr_limits"] = (_int16(body, 933), _int16(body, 935))    # 160/62 (likely)
            msg["resp_limits"] = (_int16(body, 939), _int16(body, 941))  # 30/8, the usual RESP defaults (likely)
        elif sub == 0x15 and len(body) >= 286:
            msg["wave"] = body[6:262]  # uint8 samples
            msg["spo2_limits"] = (_int16(body, 266), _int16(body, 268))
            msg["pr_limits"] = (_int16(body, 272), _int16(body, 274))
            # Unverified candidates: the only bytes left are zeros at 278..285 while the sensor was off.
            msg["spo2_candidate"] = _plausible(_int16(body, 278), 1, 100)
            msg["pr_candidate"] = _plausible(_int16(body, 280), 20, 300)
        elif sub == 0x17 and len(body) >= 56:
            msg["t1"], msg["t2"], msg["td"] = _floats(body, 6, 3)
            msg["t1_limits"] = tuple(_floats(body, 18, 2))
            msg["t2_limits"] = tuple(_floats(body, 28, 2))
        else:
            # Not seen yet (e.g. 0x16): treat the bytes before ff ff ff ff as a waveform, like ECG and SpO2.
            end = body.find(WAVE_END, 6)
            if end > 6:
                msg["wave"] = body[6:end]

    return msg


def summary(msg):
    """One-line human-readable description of a decoded message."""
    kind = msg["type"]
    if kind == "alarm":
        return f"ALARM {msg['alarm_code']}: {msg['text']}"
    if kind == "patient_info":
        return "PATIENT " + " | ".join(text for _, text in msg["fields"])
    if kind == "data":
        sub = msg["subtype"]
        flat = " (flat)" if len(set(msg.get("wave", b""))) == 1 else ""
        if sub == "ecg" and "hr" in msg:
            leads = "/".join(lead_name(c) for c in msg["display_leads"])
            return (f"ECG {len(msg['wave'])} samples{flat} leads={leads} HR={msg['hr']} ST={msg['values']} "
                    f"HR lim={msg['hr_limits']} RESP lim={msg['resp_limits']}")
        if sub == "spo2" and "spo2_limits" in msg:
            return (f"SPO2 {len(msg['wave'])} samples{flat} SpO2?={msg['spo2_candidate']} PR?={msg['pr_candidate']} "
                    f"limits={msg['spo2_limits']} PR lim={msg['pr_limits']}")
        if sub == "temp" and "t1" in msg:
            return f"TEMP T1={msg['t1']} T2={msg['t2']} TD={msg['td']} limits={msg['t1_limits']}/{msg['t2_limits']}"
        wave = f" wave={len(msg['wave'])} samples{flat}" if "wave" in msg else ""
        return f"DATA {sub} {len(msg['raw'])} bytes{wave} (not decoded)"
    return f"{kind.upper()} {msg['raw'].hex(' ')}" if len(msg["raw"]) <= 24 else f"{kind.upper()} {len(msg['raw'])} bytes"


if __name__ == "__main__":
    parser = StreamParser()
    with open(sys.argv[1] if len(sys.argv) > 1 else "cms6000_raw.bin", "rb") as f:
        messages = parser.feed(f.read())

    counts = Counter(m.get("subtype", m["type"]) for m in messages)
    print(f"{len(messages)} messages, {len(parser.buf)} leftover bytes")
    print(dict(counts))
    for m in messages[:20]:
        print(" ", summary(m))
