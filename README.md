# VitalSense: vital signs monitoring & recording

> **Setting up the system from scratch (both Raspberry Pis, blank SD card to first linked measurement):** see [docs/SYSTEM_SETUP.md](docs/SYSTEM_SETUP.md).

A touchscreen-friendly web application for a Raspberry Pi that receives live data from a
Contec CMS6000-family patient monitor, shows it in real time, and records measurements as CSV
files with patient details. A DS3231 real-time clock keeps timestamps correct when the device
has no network.

Its architecture follows the reference MUI AI-Nose application (FastAPI, SQLite, signed
sessions, `nmcli` networking, a single-page front end, systemd + kiosk deployment).

## Ethernet static IP (192.168.2.25)

Set this first on the Pi (it stays after a reboot). Wi-Fi keeps the internet connection.

Option 1, with the script in this repository:

```bash
sudo bash rpi/setup_ethernet.sh                    # sets eth0 to 192.168.2.25/24
```

Option 2, the same by hand (before cloning):

```bash
sudo nmcli connection delete vitals-eth 2>/dev/null
sudo nmcli connection add type ethernet ifname eth0 con-name vitals-eth ipv4.method manual ipv4.addresses 192.168.2.25/24 ipv4.never-default yes ipv6.method ignore connection.autoconnect yes connection.autoconnect-priority 100
sudo nmcli connection up vitals-eth
ip -4 addr show eth0                  # expect: inet 192.168.2.25/24
ping 192.168.2.20                          # the other Raspberry Pi
```

With a router on Ethernet: `sudo bash rpi/setup_ethernet.sh 192.168.2.25/24 192.168.2.1` (adds the gateway).
Back to automatic (DHCP): `sudo nmcli connection delete vitals-eth`.
Full guide: [docs/SYSTEM_SETUP.md](docs/SYSTEM_SETUP.md).

## What it does

| Page | Purpose |
|---|---|
| **Overview** | The plasma heart. Choose a recipe, tap the heart, name the file, and a countdown records every parameter, stopping automatically. The heart's colour shows the state: idle, recording, saved, error or no monitor. |
| **Monitor** | Live tiles, waveforms (ECG leads, Pleth, RESP when sent), trends, alarms, sensor contact and link status. Only parameters the monitor actually sends are shown. |
| **File Config** | Measurement recipes: name, patient, weight, height, duration and notes. Create, edit, duplicate and delete them; they are stored on the device. |
| **File Download** | Calendar of recording days, a file list with search and filters, and single CSV or multi-file ZIP download (with a SHA-256 checksum list). |
| **File Analysis** | Opens a recording read-only: patient and configuration details, statistics (min/max/mean/SD/valid %) for any selected time range, and linked, zoomable trend and waveform charts. |
| **Network** | Wi-Fi scan, connect, disconnect and forget; Ethernet DHCP or static IP; the linked radar device. Administrators only. |

### Data protection and integrity

- **Sign-in and roles.** Every page and API needs a sign-in. *Operators* measure and manage files; *administrators* also change network settings and manage users. The first sign-in (`admin` / `admin`) must set a new password.
- **Passwords and sessions.** Passwords are stored as PBKDF2-SHA256 hashes. Five wrong attempts lock the account for 5 minutes. Changing a password ends all other sessions. The browser signs out after 30 minutes of inactivity.
- **Activity log.** Sign-ins, recordings, downloads, and recipe, user and network changes are logged to `data/audit.log` (user menu → Activity log).
- **Private storage.** Patient data stays on the device in `data/`, readable only by the service user. Tokens never appear in URLs, and pages are served with strict security headers.
- **Safe recording.** Recordings are written to `.part` files and `fsync`ed every 5 seconds. They become `.csv` only when complete. A recording cut off by a power loss is recovered at the next start-up and marked *interrupted*.
- **Checksums.** Every finished file gets a SHA-256 checksum. It is verified when the file is downloaded or analysed, and recorded files are never modified.

## Recording together with the radar

The CMS6000 Pi (Raspberry Pi 4, **192.168.2.25**) can be linked to the VitalSense Radar Pi
(Raspberry Pi 5 with the IWR1843 radar, **192.168.2.20**, project `C:\raspi_mmwave_iwr1843`).
Both run their own copy of this app on port 8000 and talk to each other over Ethernet (HTTP/JSON).

- **Start on either device:** the other one starts first, with the same file name, patient details and duration. If it cannot start (offline, already recording, file name taken, no data), **nothing is started** and the reason is shown. Untick "Also record on Radar" in the start dialog to record on this device only.
- **Stop early on either device:** both stop. At the end of the countdown each one stops on its own. If one device fails or shuts down, the other keeps recording and notes it in its file.
- Both CSV files carry the same `sync_id`, the role (`leader` = started there, `follower`), the linked device, and the clock difference between the two devices measured at the start (`linked_clock_offset_s`). Use these to line up the monitor and radar data.
- **Set up:** on the **Network** page, under **Linked device**, enter `http://192.168.2.20:8000` and a pairing key (**Generate key**), then save. On the radar, enter `http://192.168.2.25:8000` and the **same** key. The top bar then shows "Radar ready".
- **Security:** every message is signed with the pairing key (HMAC-SHA256), and the key itself is never sent over the network. Requests from any other address, with a wrong signature, replayed, or with clocks more than 5 minutes apart are refused. Keep the DS3231 set (`sudo cms6000-rtc sync`) and set the time on the radar Pi too.
- **Fixed address:** `sudo SET_ETH=1 ./rpi/setup.sh` (or `sudo bash rpi/setup_ethernet.sh`) sets Ethernet to 192.168.2.25/24. Then set the patient monitor's server IP to 192.168.2.25.
- **Test both apps together on a PC:** `python tests/test_link.py` (needs `C:\raspi_mmwave_iwr1843`).

## CSV format

```
# VitalSense measurement,format 1
# file_name,...  # recipe_name,...  # patient_name,...  # weight_kg,...  # height_cm,...
# duration_planned_s,...  # started_at,...  # operator,...  # clock_source,rtc|ntp  # ecg_layout,...
timestamp,elapsed_s,record,hr_bpm,spo2_pct,pr_bpm,t1_c,t2_c,td_c,st1_mv,st2_mv,st3_mv,alarm_code,alarm_text,note,raw_wave_channel,raw_wave_samples,raw_length,raw_hex
2026-11-30T23:42:01.117+07:00,1.004,ecg,74,,,,,,0.02,0.05,-0.01,,,,ecg_area,128 128 131 ...,989,05 46 00 ...
...
# ended_at,...  # status,completed  # rows,...
```

- **One row per message from the monitor:** `ecg`, `spo2`, `temp`, `alarm`, `event`, `keepalive` and so on.
- **Processed columns** (`hr_bpm` … `st3_mv`) hold the values decoded from the monitor's packets. The app applies no scaling or correction. A blank cell means no value (for example, sensor off).
- **Raw columns** (`raw_*`) hold the waveform bytes exactly as received (0–255, 128 = baseline) and the whole packet in hex. The original byte stream can be rebuilt from them.
- **Reading it:** `pandas.read_csv(path, comment="#")`. Excel shows the `#` lines as the first rows.

## Raspberry Pi setup

Requires Raspberry Pi OS **Bookworm or newer** (Python 3.10+); the 64-bit version is recommended.

### 1. Wire the DS3231 (I2C)

| DS3231 | Pi pin |
|---|---|
| VCC | pin 1 (3.3 V) |
| SDA | pin 3 (GPIO2) |
| SCL | pin 5 (GPIO3) |
| GND | pin 6 |

Put a CR2032 battery in the module. It keeps the time while the Pi is off.

### 2. Install

```bash
sudo apt install -y git
git clone https://github.com/Watthanail/EKG_Monitor.git
cd EKG_Monitor
sudo ./rpi/setup.sh            # add KIOSK=1 for a full-screen touchscreen: sudo KIOSK=1 ./rpi/setup.sh
sudo reboot
sudo cms6000-rtc sync          # once, while online: sets the DS3231
```

`setup.sh` does the following, and is safe to run again after `git pull`:

- **Clock:** enables I2C and the DS3231 overlay, removes `fake-hwclock`, and installs the RTC services. These restore the clock at boot and save network time to the DS3231 every 30 minutes.
- **App:** creates a Python virtual environment, installs `requirements.txt`, and copies `env.example` to `.env`.
- **Network permission:** allows the app to run `nmcli` and nothing else, via `/etc/sudoers.d/vitals`.
- **Service:** installs `vitals.service` and replaces the `cms6000-monitor` service from earlier versions.

Then open `http://<pi-ip>:8000`, sign in as `admin` / `admin`, and choose a new password.

### 3. Connect the monitor

Give the Pi a fixed address on Ethernet (Network page → Ethernet → Static IP). Set that address as the
server IP on the CMS6000. The monitor connects to TCP port 515, and the top bar shows
"Monitor <ip>" when data arrives.

### Day to day

```bash
journalctl -u vitals -f                       # live log
cd ~/EKG_Monitor && git pull && sudo ./rpi/setup.sh   # update
sudo cms6000-rtc show                         # compare system time and DS3231
```

Settings live in `.env` (see `env.example`): product name, data folder, data source, ECG layout, port and
maximum duration. Restart with `sudo systemctl restart vitals` after a change.

## Running on a PC

```bash
pip install -r requirements.txt
VITALS_SOURCE=demo python -m vitals           # synthetic signals, labelled DEMO DATA in the UI
python -m vitals                              # live CMS6000 on TCP 515 (may need admin rights)
```

On Windows PowerShell: `$env:VITALS_SOURCE="demo"; python -m vitals`. Then open http://localhost:8000.

Tests:

```bash
python tests/smoke_test.py      # end-to-end: sign-in, recipes, record, download, analysis, power-loss recovery
python tests/test_network.py    # Wi-Fi / Ethernet logic against a fake nmcli
```

## Project layout

| Path | Contents |
|---|---|
| `vitals/` | Backend. `main.py` (API, WebSocket), `acquisition.py` (CMS6000 / replay / demo sources), `live.py` (live hub), `session.py` (measurement and recovery), `csvfile.py` (CSV writer and reader), `auth.py`, `audit.py`, `network.py`, `db.py`, `config.py` |
| `web/` | Front end. `index.html`, `css/app.css`, `js/` (shell, charts, plasma heart, one module per page) |
| `cms6000_protocol.py` | CMS6000 stream decoder; see `PROTOCOL.md` for which fields are confirmed |
| `clock.py` | Time-source check (NTP / DS3231) recorded in every file |
| `rpi/` | Pi installer, systemd units, RTC helper, sudoers rule, kiosk launcher |
| `tests/` | Automated tests |

## Known limitations

- **Unverified decoding.** The CMS6000 field offsets for HR, SpO₂, PR, temperature and ST are not yet verified against a monitor with sensors attached (see `PROTOCOL.md`). The Monitor page marks these fields with a small amber dot. Raw packets are always recorded, so files can be re-decoded later.
- **ECG byte packing is unconfirmed.** Set `VITALS_ECG_LAYOUT` if the waveforms look like noise.
- **Not a medical device.** This is not a certified medical device: the monitor's own display and alarms remain the reference.
