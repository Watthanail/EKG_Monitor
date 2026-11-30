# System setup: from a blank SD card to the first linked measurement

This guide sets up the complete system: two Raspberry Pis that record a patient
**together**.

| Device | Role | Software (GitHub) | Address |
|---|---|---|---|
| **Raspberry Pi 5** + IWR1843BOOST radar | Contactless radar recording | `Watthanail/raspi_mmwave_iwr1843` → VitalSense Radar | **192.168.2.20** |
| **Raspberry Pi 4** + DS3231 clock | Patient-monitor recording | `Watthanail/EKG_Monitor` → VitalSense | **192.168.2.25** |
| Contec CMS6000 patient monitor | Sends its data to the Pi 4 (TCP 515) | — | e.g. 192.168.2.30 |
| Laptop (optional) | Browser, setup over SSH | — | 192.168.2.10 |

```
                       Ethernet switch (192.168.2.x)
        ┌──────────────────┬───────────────────┬──────────────────┐
        │                  │                   │                  │
  Raspberry Pi 5     Raspberry Pi 4      CMS6000 monitor       Laptop
  192.168.2.20       192.168.2.25        192.168.2.30          192.168.2.10
  :8000 Radar app    :8000 CMS app  ◀─── TCP 515
        │ USB              │ I2C
  IWR1843BOOST         DS3231 RTC

  Pi 5 ◀──── link (HTTP, port 8000, signed with a pairing key) ────▶ Pi 4
  Wi-Fi on both Pis: internet for installing, updates and network time (optional afterwards)
```

Starting a measurement on either Pi starts it on both, with the same file name, patient and
duration. Each Pi saves its own CSV file; the two files share a `sync_id`.

Work through the parts in order. Commands in grey boxes run **on the Pi** unless the step says
**Windows**. Plan for about one to two hours.

---

## Part A. What you need

**Raspberry Pi 5 (radar)**
- Raspberry Pi 5 (4 GB or more), official **27 W USB-C** power supply
- microSD card, 32 GB or more (A2 class recommended)
- Optional but recommended: the official **Pi 5 RTC battery** on the BAT connector, so the clock keeps
  running while the Pi is off
- **IWR1843BOOST** with its **5 V / 2.5 A** power supply and a **USB data cable** (micro-USB;
  charge-only cables do not work)

**Raspberry Pi 4 (CMS6000)**
- Raspberry Pi 4 (2 GB or more), official 15 W USB-C power supply
- microSD card, 32 GB or more
- **DS3231** RTC module with a CR2032 battery, and 4 female–female jumper wires
- The CMS6000 patient monitor

**Network**
- An Ethernet switch (5 ports is enough) and 3–4 Ethernet cables
- A Wi-Fi network with internet for the installation

**Windows PC**
- [Raspberry Pi Imager](https://www.raspberrypi.com/software/)
- TI **UniFlash** and the mmWave SDK 03.06.02.00-LTS (only to flash the radar, Part B)
- Access to the two GitHub repositories (Part D)

Optional: a touchscreen (official 7" or HDMI) on either Pi for kiosk mode (Part K).

---

## Part B. Flash the radar firmware (Windows, one time)

The radar runs TI's **stock** demo firmware; nothing in it is changed.

1. Set the jumpers **SOP0 and SOP2 on** (flashing mode) and power the board with its 5 V supply.
2. Connect the USB cable to the PC and open **UniFlash**. Choose the IWR1843 device and the
   **Application/User UART** COM port.
3. Flash `C:\IWR1843BOOST\packages\ti\demo\xwr18xx\mmw\xwr18xx_mmw_demo.bin` (meta image 1).
4. Power off, **remove SOP2** (SOP0 stays on = functional mode), power on and press **RESET**.

Optional test on the PC: `python target_monitor_web\server.py` and press Start in the page. You
should see a range–azimuth map.

---

## Part C. Install Raspberry Pi OS on both SD cards (Windows)

Do this twice, once per card. Use **Raspberry Pi Imager**:

1. **Device**: Raspberry Pi 5 (or 4 for the second card).
2. **Operating system**: **Raspberry Pi OS (64-bit)**, Bookworm or newer.
   Use the desktop version if you want a touchscreen (kiosk); otherwise *Raspberry Pi OS Lite (64-bit)*
   is enough.
3. **Storage**: the SD card.
4. **Next → Edit settings** (OS customisation):

   | Setting | Pi 5 (radar) | Pi 4 (CMS6000) |
   |---|---|---|
   | Hostname | `vitals-radar` | `vitals-cms` |
   | Username / password | your choice (e.g. `pi` / a strong password) | same |
   | Wi-Fi | your Wi-Fi name and password, country `TH` | same |
   | Locale | Time zone `Asia/Bangkok`, keyboard `us` | same |
   | Services | **Enable SSH**, password authentication | same |

5. **Save → Yes** to write the card. Put the card in the Pi.

> Keep the username and password somewhere safe. They are for SSH and the Pi itself, not for
> the web app (the app has its own accounts, Part H).

---

## Part D. First start and GitHub access (both Pis)

Do this on each Pi. Connect only **power** for now (no Ethernet yet); the Pi joins Wi-Fi.

### D1. Log in

With a screen and keyboard, log in directly. Or from **Windows PowerShell**:

```powershell
ssh pi@vitals-radar.local          # Pi 5   (vitals-cms.local for the Pi 4)
```

If `.local` does not resolve, find the Pi's Wi-Fi address in your router and use `ssh pi@<that-ip>`.

### D2. Update the system

```bash
sudo apt update && sudo apt full-upgrade -y
sudo apt install -y git
sudo reboot
```

Log in again after the reboot.

### D3. Give the Pi read access to its repository (deploy key)

The repositories are private. Each Pi gets its own **read-only key** for the one repository it needs.

```bash
ssh-keygen -t ed25519 -C "$(hostname)" -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
```

Copy the line that starts with `ssh-ed25519`. On github.com, open the repository:

- Pi 5 → `Watthanail/raspi_mmwave_iwr1843`
- Pi 4 → `Watthanail/EKG_Monitor`

then **Settings → Deploy keys → Add deploy key**. Paste the key, give it a title (`vitals-radar`
or `vitals-cms`), leave **Allow write access off**, and press **Add key**.

Test it on the Pi (answer `yes` to the question about github.com):

```bash
ssh -T git@github.com
```

Expected: `Hi Watthanail/<repository>! You've successfully authenticated, but GitHub does not provide shell access.`

### D4. Set the Ethernet address first (optional)

The setup scripts in Parts E and F set the address for you. To set it **before** that (for
example to reach the Pi over the cable straight away), run these commands on the Pi. They use the
same connection names as the setup scripts, so running the scripts later just updates them.

**Pi 5 (radar), 192.168.2.20:**

```bash
nmcli device status                         # the cable port is normally eth0
sudo nmcli connection delete mmwave-eth 2>/dev/null
sudo nmcli connection add type ethernet ifname eth0 con-name mmwave-eth \
     ipv4.method manual ipv4.addresses 192.168.2.20/24 ipv4.never-default yes \
     ipv6.method ignore connection.autoconnect yes connection.autoconnect-priority 100
sudo nmcli connection up mmwave-eth
ip -4 addr show eth0                        # expect: inet 192.168.2.20/24
```

**Pi 4 (CMS6000), 192.168.2.25:**

```bash
sudo nmcli connection delete vitals-eth 2>/dev/null
sudo nmcli connection add type ethernet ifname eth0 con-name vitals-eth \
     ipv4.method manual ipv4.addresses 192.168.2.25/24 ipv4.never-default yes \
     ipv6.method ignore connection.autoconnect yes connection.autoconnect-priority 100
sudo nmcli connection up vitals-eth
ip -4 addr show eth0                        # expect: inet 192.168.2.25/24
```

- `ipv4.never-default yes` = no gateway on Ethernet, so **Wi-Fi stays the internet connection**
  (needed for `git clone`, updates and network time).
- With a router on the Ethernet side, use instead: `ipv4.gateway 192.168.2.1 ipv4.dns 192.168.2.1`
  and leave out `ipv4.never-default yes`.
- `connection up` says *no suitable device* until a cable is plugged in; the address is applied as
  soon as it is.
- Check from the other Pi or the laptop: `ping 192.168.2.20` / `ping 192.168.2.25`.
- To go back to automatic addressing: `sudo nmcli connection delete mmwave-eth` (or `vitals-eth`).

If you did this step, you can skip the Ethernet part of the setup: `sudo SET_ETH=0 bash rpi/setup.sh`
on the Pi 5, and leave out `SET_ETH=1` on the Pi 4. Running it anyway does no harm.

---

## Part E. Raspberry Pi 5: radar

### E1. Get the software

```bash
cd ~
git clone git@github.com:Watthanail/raspi_mmwave_iwr1843.git
cd raspi_mmwave_iwr1843
```

### E2. Connect the hardware

1. Connect the IWR1843BOOST to its **5 V supply** (the Pi's USB alone cannot power it).
2. Connect the board's USB to a **blue USB 3 port** of the Pi.
3. Connect the Pi's **Ethernet** port to the switch.

### E3. Install

```bash
sudo bash rpi/setup.sh                 # with a touchscreen:  sudo KIOSK=1 bash rpi/setup.sh
```

The script takes a few minutes. It:

- sets **Ethernet to 192.168.2.20** (Wi-Fi stays the internet connection);
- creates fixed names for the radar ports: `/dev/mmwave_cli` and `/dev/mmwave_data`;
- installs the app's Python packages in `~/raspi_mmwave_iwr1843/.venv`;
- creates `.env` from `env.example`;
- lets the app change network settings (`nmcli` only);
- installs and starts the **`vitals`** service, which starts at every boot;
- turns off the old `mmwave-monitor` engineering service if it was installed.

If you are connected over SSH **through Ethernet**, the connection drops when the address changes.
Reconnect with `ssh pi@192.168.2.20`.

### E4. Check

```bash
ls -l /dev/mmwave_*              # expect mmwave_cli and mmwave_data
systemctl status vitals          # expect "active (running)"  (q to leave)
journalctl -u vitals -n 30       # expect "radar started: vitals_2tx4rx.cfg (radar)"
```

### E5. Clock

The Pi 5 has a built-in clock. It keeps time while the Pi is off **only with the RTC battery**.
While the Pi is on Wi-Fi with internet, it sets the time automatically.

```bash
timedatectl                      # "System clock synchronized: yes" and the right local time
```

---

## Part F. Raspberry Pi 4: CMS6000

### F1. Wire the DS3231 (Pi switched off)

| DS3231 | Pi 4 pin |
|---|---|
| VCC | pin 1 (3.3 V) |
| SDA | pin 3 (GPIO2) |
| SCL | pin 5 (GPIO3) |
| GND | pin 6 |

Put the CR2032 battery in the module. Connect the Pi's **Ethernet** to the switch, then power on.

### F2. Get the software and install

```bash
cd ~
git clone git@github.com:Watthanail/EKG_Monitor.git
cd EKG_Monitor
sudo SET_ETH=1 bash rpi/setup.sh       # with a touchscreen: sudo SET_ETH=1 KIOSK=1 bash rpi/setup.sh
sudo reboot
```

The script sets **Ethernet to 192.168.2.25**, enables I2C and the DS3231, installs the clock
services, the Python packages, `.env`, and the **`vitals`** service. Over SSH through Ethernet,
reconnect with `ssh pi@192.168.2.25`.

### F3. Set the DS3231 (once, while the Pi has internet)

```bash
timedatectl                      # wait for "System clock synchronized: yes"
sudo cms6000-rtc sync            # copies network time into the DS3231
sudo cms6000-rtc show            # system time and DS3231 time should match
```

From now on the Pi 4 keeps correct time even without internet.

### F4. Connect the patient monitor

In the CMS6000's own network settings (see its manual):

- monitor IP: a free address in the same network, e.g. **192.168.2.30**, mask **255.255.255.0**
- **server IP: 192.168.2.25**, **port 515**

Connect the monitor's Ethernet to the switch.

```bash
systemctl status vitals          # "active (running)"
journalctl -u vitals -f          # data arrives when the monitor connects (Ctrl+C to leave)
```

---

## Part G. Laptop on the device network (Windows, optional)

To open the pages from a laptop on the switch:

1. **Settings → Network & internet → Ethernet → IP assignment → Edit → Manual**, IPv4 on
2. IP **192.168.2.10**, mask **255.255.255.0**, no gateway, no DNS → **Save**
3. Test in PowerShell:

```powershell
ping 192.168.2.20
ping 192.168.2.25
```

Both must answer. (A phone or laptop on the same **Wi-Fi** can also open the pages using each Pi's
Wi-Fi address, `hostname -I` on the Pi.)

---

## Part H. First sign-in (both apps)

Open each app in a browser:

- Radar: **http://192.168.2.20:8000**
- CMS6000: **http://192.168.2.25:8000**

1. Sign in with **admin / admin**. The app asks for a **new password** (at least 8 characters)
   before anything else.
2. Check the top bar: the radar shows **"Radar · 10 fps"** (green); the CMS6000 shows
   **"Monitor 192.168.2.30"** (green).
3. User menu (bottom left) → **Manage users**: add one *Operator* account per person who measures.
   Operators can record, edit recipes, download and analyse; only administrators change network
   settings and users.

---

## Part I. Link the two devices

On the **radar** (http://192.168.2.20:8000) → **Network** → **Linked device**:

1. Address of the CMS6000: `http://192.168.2.25:8000`
2. Press **Generate key** and **write the key down**. Press **Use this key**.
3. **Record together**: on. Press **Save link settings**.

On the **CMS6000** (http://192.168.2.25:8000) → **Network** → **Linked device**:

1. Address of the radar: `http://192.168.2.20:8000`
2. Pairing key: type the **same key**.
3. **Record together**: on. Press **Save link settings**.

Check on both pages:

| Field | Expected |
|---|---|
| Status badge | **Radar ready** / **CMS6000 ready** (also in the top bar) |
| Clock difference | less than **±2 s** (a warning appears above that) |
| Round trip | a few milliseconds |

If it says *pairing key does not match*, type the key again on one side. If it says *does not
answer*, check `ping` (Part G) and that the other app runs.

---

## Part J. First measurement (test)

### J0. Check the radar settings (Pi 5)

Radar → **Radar Setup**:

1. **Connection**: the ports are `/dev/mmwave_cli` and `/dev/mmwave_data` (press **Auto-detect** if not).
   The status shows *connected* and the frame count goes up.
2. **Radar profile**: start from `vitals_2tx4rx.cfg` or `vitals_1tx4rx.cfg`. To change antennas, frame
   rate, range samples, chirps per frame, detection threshold or distance, use the form (or edit the
   `.cfg` text); the check below must say *Profile looks good*. Built-in profiles are read-only: use
   **Save as** (e.g. `ward_20fps.cfg`).
3. **Apply**: **Start / Restart radar**. The Monitor page shows the person within a few seconds.
4. Optional, on the **Monitor** page: with a person straight in front (0°), press **Calibrate RX** once.

A recipe can then use the new profile (File Config → Radar profile).

### J1. Create the recipe on both devices

Use **the same recipe name** on both, so each device uses its own settings whichever side starts.

**Radar → File Config → New recipe**

| Field | Example |
|---|---|
| Recipe name | `Resting 5 min` |
| Patient name / ID, weight, height | the patient |
| Measurement duration | 5 min 0 s |
| Radar profile | `vitals_2tx4rx.cfg` (10 fps, 8 antennas) or `vitals_1tx4rx.cfg` (20 fps, 4 antennas) |
| I/Q saved per frame | the person's range bin ± 3 bins (or all range bins) |

The dialog shows the expected file size.

**CMS6000 → File Config → New recipe**: same name, patient and duration.

### J2. Position the patient

Patient lying or sitting still, **0.5–1.5 m in front of the radar**, chest facing it. On the
radar's **Monitor** page the person should appear on the range–azimuth map with the distance shown
(*Locked on the person*). Use **Find person again** after moving the radar or the patient.

### J3. Record

On either device: **Overview** → choose the recipe → tap the **heart** → check the file name →
leave **Also record on …** ticked → **Start recording**.

- Both devices show the countdown and a red **REC** pill. The other device shows
  *Recording started from …*.
- Tap the heart to stop early: both stop.
- At zero both save their file and show *Recording complete*.

### J4. Check the files

On each device: **File Download** → today's date → the file is listed with its size. Open it in
**File Analysis**: the info panel shows *Linked with* and the same **Sync ID** on both devices.
Download the CSVs (single file or ZIP).

The system is ready.

---

## Part K. Touchscreen kiosk (optional)

With the desktop OS and a screen attached, run the setup with `KIOSK=1` (Parts E3 / F2). After the
next login the app opens full screen. Without a keyboard you can still sign out from the user menu;
the screen signs out after 30 minutes without use (not while recording).

---

## Part L. Daily use and maintenance

**Updating the software** (after changes were pushed to GitHub):

```bash
cd ~/raspi_mmwave_iwr1843 && git pull && sudo bash rpi/setup.sh      # Pi 5
cd ~/EKG_Monitor          && git pull && sudo bash rpi/setup.sh      # Pi 4
```

Recordings, recipes, users and the link settings are kept (they live in `data/` and are never in git).

**Backing up the recordings** (Windows PowerShell):

```powershell
scp -r pi@192.168.2.20:~/raspi_mmwave_iwr1843/data/recordings  D:\backup\radar\
scp -r pi@192.168.2.25:~/EKG_Monitor/data/recordings           D:\backup\cms6000\
```

`data/` holds patient data: store backups encrypted and access-controlled.

**Useful commands**

| What | Command |
|---|---|
| Is the app running? | `systemctl status vitals` |
| Live log | `journalctl -u vitals -f` |
| Restart the app | `sudo systemctl restart vitals` |
| IP addresses | `hostname -I` |
| Radar ports (Pi 5) | `ls -l /dev/mmwave_*` |
| Clock (Pi 4) | `sudo cms6000-rtc show` |
| Clock (both) | `timedatectl` |
| Settings | `nano .env` in the app folder, then restart the app |

**Engineering radar monitor** (Pi 5, for radar debugging): `sudo systemctl stop vitals`, then
`.venv/bin/python target_monitor_web/server.py --host 0.0.0.0 --port 8080 --no-browser` (in `~/raspi_mmwave_iwr1843`) and open
`http://192.168.2.20:8080`. Afterwards `sudo systemctl start vitals`. Both cannot use the radar at
the same time.

---

## Part M. Troubleshooting

| Problem | Check |
|---|---|
| Page does not open | `ping` the Pi (Part G); `systemctl status vitals`; correct port **8000** |
| Radar: *port not found* | Radar powered by its 5 V supply? USB **data** cable? `lsusb \| grep 0451:bef3`; `ls -l /dev/mmwave_*`; rerun `sudo bash raspi/02_setup_usb.sh` |
| Radar: *No answer on the CLI port* | Jumpers: SOP2 must be **off** (functional mode); press RESET on the board |
| Radar: *port is busy* | The engineering monitor is running: `sudo systemctl disable --now mmwave-monitor` |
| Radar: person not found | 0.5–1.5 m in front, chest towards the radar, nothing moving behind; **Find person again** |
| Radar: many *stale frames* | The radar sees nothing: move closer; keep `clutterRemoval` off in the profile |
| CMS6000: *Waiting for monitor* | Monitor's server IP = 192.168.2.25, port 515; same network; `journalctl -u vitals -f` |
| Link: *does not answer* | The other Pi on and on the switch; its address on the Network page; `ping` between the Pis |
| Link: *pairing key does not match* | Type the same key on both devices (Part I) |
| Link: *clocks differ by … s* | Set the time: Wi-Fi with internet on both, then `sudo cms6000-rtc sync` on the Pi 4; fit the RTC battery on the Pi 5 |
| Start refused: *already exists for today* | Choose another file name (names are unique per day on each device) |
| Start refused on one device | The message names the device and the reason; nothing was recorded. Fix it, or untick **Also record on …** to record on one device only |
| Recording cut by power loss | Restart; the file is recovered and marked **Interrupted**, with its data |

---

## Checklist

- [ ] Radar firmware flashed, SOP2 removed (Part B)
- [ ] Both SD cards written with SSH, Wi-Fi, time zone (Part C)
- [ ] Deploy keys added, `ssh -T git@github.com` works on both Pis (Part D)
- [ ] Pi 5: `rpi/setup.sh`, `/dev/mmwave_*` present, `vitals` running (Part E)
- [ ] Pi 4: DS3231 wired, `rpi/setup.sh` with `SET_ETH=1`, `cms6000-rtc sync` done (Part F)
- [ ] Monitor sends to 192.168.2.25:515 (Part F4)
- [ ] `admin` password changed on both apps, operator accounts created (Part H)
- [ ] Linked device: same key, both show *ready*, clock difference < 2 s (Part I)
- [ ] Same recipe name on both, test measurement recorded on both with the same Sync ID (Part J)
