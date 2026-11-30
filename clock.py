"""Where the system clock gets its time from: DS3231 RTC (offline) or NTP (online).

On the Raspberry Pi the kernel loads the DS3231 as /dev/rtc0 and sets the system clock from it
at boot (see rpi/setup.sh), so datetime.now() is correct even with no Wi-Fi.
This module only reports the state so recordings can say how far to trust their timestamps.
"""

import shutil
import subprocess
from datetime import datetime
from pathlib import Path

MIN_VALID_YEAR = 2025  # earlier than this means the clock was never set (no RTC, no NTP)


def now_iso():
    """Local time with UTC offset, e.g. 2026-11-30T22:15:03.123+07:00."""
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def rtc_name():
    """Name of the hardware RTC driver (e.g. 'rtc-ds1307' for a DS3231), or None if there is none."""
    name = Path("/sys/class/rtc/rtc0/name")
    try:
        return name.read_text().strip().split()[0]
    except (OSError, IndexError):
        return None


def ntp_synced():
    """True/False from systemd-timesyncd, or None where timedatectl does not exist (e.g. Windows)."""
    if not shutil.which("timedatectl"):
        return None
    try:
        out = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                             capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out == "yes"


def clock_status():
    ntp = ntp_synced()
    rtc = rtc_name()
    ok = datetime.now().year >= MIN_VALID_YEAR
    source = "ntp" if ntp else "rtc" if rtc else "system"
    return {"time": now_iso(), "source": source, "rtc": rtc, "ntp_synced": ntp, "clock_ok": ok}


def describe(status):
    text = f"clock {status['time']} source={status['source']}"
    if status["rtc"]:
        text += f" (RTC {status['rtc']})"
    if not status["clock_ok"]:
        text += "  WARNING: clock not set - no RTC and no network time; timestamps are wrong"
    return text


if __name__ == "__main__":
    print(describe(clock_status()))
