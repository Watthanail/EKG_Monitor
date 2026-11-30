"""Reader for the stored CMS6000 data format (fixed-size segments).

This is a different format from the live TCP stream in cms6000_protocol.py.

Segment layout (18820 bytes):
    [start: 4] [ECG: 3 x 6000 uint8 samples] [12 records x 68 bytes]

Record layout (68 bytes), multi-byte values little endian:
    0   start   4 bytes  (dc fe 00 00)
    4   time    uint32   unix seconds
    8   name    20 bytes NUL padded
    28  values  20 x int16, 9999 = no value
        [0] HR (ECG)   [4] SpO2   [5] HR (SpO2 pulse rate)   [6] RESP
"""

import struct
import sys
from datetime import datetime, timezone

import numpy as np

START_SIZE = 4
ECG_LEN = 6000
ECG_LEADS = 3
DATA_SIZE = ECG_LEN * ECG_LEADS
RECORD_LEN = 68
RECORDS_PER_SEGMENT = 12
STOP_SIZE = RECORD_LEN * RECORDS_PER_SEGMENT
SEGMENT_SIZE = START_SIZE + DATA_SIZE + STOP_SIZE

INVALID = 9999
VALUES_OFFSET = 28
VALUE_INDEX = {"HR01": 0, "SPO2": 4, "HR02": 5, "RESP": 6}


def parse_record(rec):
    timestamp = struct.unpack_from("<I", rec, 4)[0]
    values = struct.unpack_from("<20h", rec, VALUES_OFFSET)
    record = {
        "timestamp": datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "name": rec[8:28].split(b"\0")[0].decode("utf-8", errors="ignore"),
    }
    for key, index in VALUE_INDEX.items():
        record[key] = None if values[index] == INVALID else values[index]
    return record


def read_segments(raw):
    data_ecg = np.frombuffer(raw, dtype=np.uint8)
    segments = []

    for i in range(0, len(data_ecg) - SEGMENT_SIZE + 1, SEGMENT_SIZE):
        data = data_ecg[i + START_SIZE:i + START_SIZE + DATA_SIZE].astype(float)
        stop = raw[i + START_SIZE + DATA_SIZE:i + SEGMENT_SIZE]

        leads = [data[n * ECG_LEN:(n + 1) * ECG_LEN] for n in range(ECG_LEADS)]
        records = [parse_record(stop[k:k + RECORD_LEN]) for k in range(0, STOP_SIZE, RECORD_LEN)]

        segments.append({
            "Name": next((r["name"] for r in records if r["name"]), ""),
            "ecg1": leads[0] - leads[0].mean(),
            "ecg2": leads[1] - leads[1].mean(),
            "ecg3": leads[2] - leads[2].mean(),
            "timestamps": [r["timestamp"] for r in records],
            **{key: [r[key] for r in records] for key in VALUE_INDEX},
        })

    leftover = len(raw) % SEGMENT_SIZE
    if leftover:
        print(f"Warning: ignored {leftover} trailing bytes (incomplete segment)")
    return segments


if __name__ == "__main__":
    with open(sys.argv[1], "rb") as f:
        segments = read_segments(f.read())
    print(f"{len(segments)} segments")
    for seg in segments[:3]:
        print(seg["Name"], seg["timestamps"][0], "HR", seg["HR01"][:3], "SpO2", seg["SPO2"][:3], "RESP", seg["RESP"][:3])
