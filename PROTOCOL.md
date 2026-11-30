# CMS6000 live TCP protocol

Confidence: **confirmed** = holds for every message in `cms6000_raw.bin`; **likely**; **speculative**.

Caveat: in the only capture, every sensor was disconnected (alarms report ECG/RESP lead off, SpO2 and T1/T2 sensor off),
so no real measurements have been seen yet. Field positions for live values need a capture with sensors or a simulator attached.

## Framing (confirmed)

```
[len: uint16 LE][body: len bytes]
body[0] = 0x05   body[1] = message type
```

All 250,524 bytes of the capture parse into 914 messages with no leftover bytes.

## Message types

| Type | Name (likely) | Size | Notes |
|---|---|---|---|
| 0x3C | hello | 5 | First message: `05 3c ff 12 25` |
| 0x43 | ack | 2 | Once, at session start |
| 0x3E | patient_info | 238 | ASCII fields: ID @4, ? @36, name @69, date of birth "YYYY\0MM\0DD" @101, second date @123, second name @139 (speculative offsets) |
| 0x41 | config | 21 | `ff 14 ff 15 ff 16 ff 17` looks like a list of enabled data subtypes |
| 0x45 | status | 6 | `05 45 00 00 64 ff` |
| 0x46 | data | varies | Subtype at body[4], see below |
| 0x47 | keepalive | 2 | Between every data cycle |
| 0x49 | alarm | 33 | body[2] = alarm code, body[3:] = NUL-padded text |

Cycle order (confirmed): `46/14 → 46/17 → 46/15 → 49 → 47`, repeating.

## Data subtypes (0x46)

Values use **9999 as "no value"**, as int16 (`0f 27`) or float32 (`00 3c 1c 46`). This is the same marker as the stored-file format.

**0x14 ECG (989 bytes, likely)**: waveform uint8 @6..902 (896 bytes, 0x80 = baseline), `ff ff ff ff` @902,
3 × float32 @906 (ST1/ST2/ST3, likely), int16 @918 = HR (speculative), three ±0.2 float pairs near the end (ST alarm limits, likely).

- 896 is not divisible by 3. Two layouts fit exactly (speculative; choose with `VITALS_ECG_LAYOUT` in `.env`):
  `block7`/`interleave7` = 7 leads (I, II, III, aVR, aVL, aVF, V) × 128 samples;
  `ecg3resp` = ECG1/ECG2/ECG3 × 256 + RESP × 128. RESP limits sit in this packet, so RESP may share it.
- Alarm limits are int16 triplets (high, low, level): @933 HR 160/62/1, @939 RESP 30/8/2 (likely).
- @920..922 = `01 02 07`: the lead shown as ECG1/ECG2/ECG3, 1-based into the list above = I, II, V (likely).
- @923..925 = `03 03 03`: per-channel setting, probably gain (speculative).
- Every ECG packet in the capture is byte-identical (flat), so none of this is confirmed by signal data.

**0x15 SpO2 (286 bytes, likely)**: waveform uint8 @6..262 (256 samples), `ff ff ff ff` @262,
int16 triplets @266 = 100/90/2 (SpO2 limits, likely), @272 = 160/63/2 (PR limits, likely).
@278..285 are zeros with the sensor off; SpO2 @278 and PR @280 are candidates only (shown when in range).

**0x16 (not seen)**: listed in the config message but never sent. Probably RESP (or NIBP). The decoder
treats the bytes before `ff ff ff ff` as a waveform and the app shows it as RESP.

**0x17 TEMP (56 bytes, likely)**: float32 T1 @6, T2 @10, TD @14; T1 limits 39.0/36.0 @18/@22; T2 limits @28/@32.

## Alarm codes seen

| Code | Text |
|---|---|
| 4 | RESP LEAD OFF |
| 8 | ECG LEAD OFF |
| 30 | T1 SENSOR OFF |
| 31 | T2 SENSOR OFF |
| 40 | SPO2 SENSOR OFF |

## Open questions

- Where HR, SpO2, PR, RESP and NIBP values sit when sensors are connected. The next capture should have sensors (or a simulator) attached, ideally with known values.
- Whether the monitor expects replies (it currently streams with no response from the server).
- Whether 515 is the real CMS6000 port.
