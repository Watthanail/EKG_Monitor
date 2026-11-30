# EKG Monitor (CMS6000)

Receives the live TCP stream from a Contec CMS6000-family patient monitor, shows it in a browser,
and records it with timestamps. Built to run on a Raspberry Pi with a DS3231 real-time clock, so
the timestamps stay correct when the Pi has no Wi-Fi or internet.

| File | What it does |
|---|---|
| `monitor_app.py` | Main app: listens on TCP 515, serves the page on http://&lt;pi-ip&gt;:8080, records with `--record` |
| `cms6000_protocol.py` | Stream decoder (see `PROTOCOL.md` for what is confirmed and what is guesswork) |
| `recorder.py` | Daily files `data/YYYY-MM-DD.bin` (raw) and `.jsonl` (decoded, with receive time) |
| `clock.py` | Reports the time source (NTP / DS3231 / none). Run `python3 clock.py` to check |
| `main.py` | Older console-only receiver |
| `cms6000_file_reader.py` | Reader for the monitor's stored-file format (needs numpy) |
| `rpi/` | Raspberry Pi setup: DS3231 clock and a systemd service that starts the app at boot |

## Raspberry Pi setup

### 1. Wire the DS3231 (I2C)

| DS3231 | Pi pin |
|---|---|
| VCC | pin 1 (3.3 V) |
| SDA | pin 3 (GPIO2) |
| SCL | pin 5 (GPIO3) |
| GND | pin 6 |

Put a CR2032 battery in the module. It keeps the time while the Pi is off.

### 2. Clone and run the setup

```bash
sudo apt install -y git
git clone https://github.com/Watthanail/EKG_Monitor.git    # or git@github.com:... with an SSH key
cd EKG_Monitor
sudo ./rpi/setup.sh            # timezone defaults to Asia/Bangkok; override: sudo TZ_NAME=... ./rpi/setup.sh
sudo reboot
```

`setup.sh` enables I2C, adds `dtoverlay=i2c-rtc,ds3231`, removes `fake-hwclock`, and installs these services:

- `cms6000-rtc.service`: at boot, sets the system clock from the DS3231 before the app starts.
- `cms6000-rtc-sync.timer`: every 30 minutes, when the Pi has internet time, saves it into the DS3231.
- `cms6000-monitor.service`: runs `monitor_app.py --record data`, restarts it if it stops, and lets it use port 515 without root.

### 3. Set the DS3231 once

The DS3231 must get the correct time once, while the Pi is online:

```bash
sudo cms6000-rtc sync     # copies internet time into the DS3231
sudo cms6000-rtc show     # compare system time with the DS3231
i2cdetect -y 1            # the DS3231 shows as UU at 0x68 once the driver has it
```

From then on the Pi keeps correct time offline, and the timer corrects any drift whenever it is online.

### 4. Network for the monitor

The CMS6000 connects to a fixed server IP. Give the Pi that address on the wired port, for example on Bookworm:

```bash
sudo nmcli con mod "Wired connection 1" ipv4.method manual ipv4.addresses 192.168.1.100/24
sudo nmcli con up "Wired connection 1"
```

Then open `http://192.168.1.100:8080` from any computer on that network, or `http://localhost:8080` on the Pi.

## Day-to-day

```bash
journalctl -u cms6000-monitor -f        # live log (shows the clock source at start and on each connection)
sudo systemctl restart cms6000-monitor  # after git pull
ls data/                                # recordings
python3 monitor_app.py --replay data/2026-11-30.bin --web-port 8081   # play back a recorded day
```

Each `.jsonl` file has `connected`/`disconnected` lines with the clock status:
`"source": "ntp"` (internet time), `"rtc"` (DS3231, offline), or `"system"` (neither).
`"clock_ok": false` means the clock was never set and that session's timestamps are wrong.

## Running on a PC

```bash
python monitor_app.py --demo                    # synthetic signals, to check the page
python monitor_app.py --replay cms6000_raw.bin  # play back the sample capture
python monitor_app.py --record data             # live, with recording
```

`cms6000_raw.bin` is a sample capture with all sensors disconnected and test patient names.
