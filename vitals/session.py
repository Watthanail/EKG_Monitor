"""Measurement sessions: the Overview workflow from "start" to a saved, checksummed CSV.

Data integrity:
  * rows go to <name>.csv.part and are fsync'ed every few seconds; the file is renamed to
    <name>.csv only when it is complete, so a half-written file is never mistaken for a
    finished one;
  * a <name>.json sidecar is written at the start, so a recording cut off by a power loss
    is recovered at the next start-up and marked "interrupted" instead of vanishing;
  * the SHA-256 of every finished file is stored (database + <name>.csv.sha256) and
    checked whenever the file is opened for analysis or downloaded;
  * recorded files are never modified after they are finished.
"""

import json
import logging
import os
import re
import shutil
import socket
import threading
import time
from datetime import datetime

from clock import clock_status

from . import audit, config, db
from .csvfile import Writer, sha256_of
from .link import link
from .live import hub, iso, message_values

log = logging.getLogger("vitals.session")

FORBIDDEN = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class MeasurementError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def clean_file_name(name):
    """Validate a user-typed file name. Letters of any language are allowed."""
    name = (name or "").strip()
    if name.lower().endswith(".csv"):
        name = name[:-4].strip()
    if not name:
        raise MeasurementError("Enter a file name.")
    if len(name) > 80:
        raise MeasurementError("File name is too long (80 characters max).")
    if FORBIDDEN.search(name) or name.startswith(".") or name.endswith("."):
        raise MeasurementError('File name cannot contain \\ / : * ? " < > | or start/end with a dot.')
    if name.lower() in RESERVED:
        raise MeasurementError("That file name is reserved. Choose another.")
    return name


def _write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class Session:
    def __init__(self):
        self.lock = threading.RLock()
        self.state = "idle"          # idle | recording | completed | error
        self.writer = None
        self.meta = {}
        self.paths = {}
        self.started_mono = 0.0
        self.duration_s = 0
        self.result = None
        self.error = ""
        self.user = ""
        self.sync = None             # linked measurement: {"sync_id", "sync_role", "linked_device", ...}

    # ── status ──────────────────────────────────────────────────────────────
    def status(self):
        with self.lock:
            elapsed = time.monotonic() - self.started_mono if self.state == "recording" else 0
            return {
                "state": self.state,
                "file_name": self.meta.get("file_name", ""),
                "recipe_name": self.meta.get("recipe_name", ""),
                "patient_name": self.meta.get("patient_name", ""),
                "duration_s": self.duration_s,
                "elapsed_s": round(elapsed, 1),
                "remaining_s": round(max(0.0, self.duration_s - elapsed), 1) if self.state == "recording" else 0,
                "rows": self.writer.rows if self.writer else 0,
                "result": self.result,
                "error": self.error,
                "sync": ({"id": self.sync["sync_id"], "role": self.sync["sync_role"],
                          "device": self.sync["linked_device"]} if self.sync else None),
            }

    # ── start ───────────────────────────────────────────────────────────────
    def precheck(self, recipe, file_name):
        """Everything start() checks, without starting. Run before the linked device is
        started, so that a pair of linked files is not begun when this side would refuse."""
        file_name = clean_file_name(file_name)
        with self.lock:
            self._check(recipe, file_name)
        return file_name

    def _check(self, recipe, file_name):
        if self.state == "recording":
            raise MeasurementError(f"A measurement is already running on {config.DEVICE_NAME}.", 409)
        snap = hub.snapshot()
        if snap["connection"]["state"] != "connected" or snap["link"]["state"] != "ok":
            raise MeasurementError(f"No data from the monitor on {config.DEVICE_NAME}. Check that it is "
                                   "switched on and connected, then try again.", 409)
        duration = int(recipe["duration_s"])
        if not config.MIN_DURATION_S <= duration <= config.MAX_DURATION_S:
            raise MeasurementError("The recipe's measurement duration is out of range.")
        day = datetime.now().strftime("%Y-%m-%d")
        folder = config.RECORDINGS_DIR / day
        folder.mkdir(parents=True, exist_ok=True)
        paths = {"final": folder / f"{file_name}.csv", "part": folder / f"{file_name}.csv.part",
                 "sidecar": folder / f"{file_name}.json", "day": day}
        if paths["final"].exists() or paths["part"].exists() or paths["sidecar"].exists():
            raise MeasurementError(f'A file named "{file_name}" already exists for today on '
                                   f'{config.DEVICE_NAME}. Choose another name.', 409)
        if shutil.disk_usage(folder).free < config.MIN_FREE_BYTES:
            raise MeasurementError(f"Storage is almost full on {config.DEVICE_NAME}. "
                                   "Download and remove old files first.", 507)
        return snap, duration, paths

    def start(self, recipe, file_name, user, sync=None):
        """recipe: dict with name, patient_name, weight_kg, height_cm, duration_s, description.
        sync: details of the linked measurement on the other device (vitals/link.py), or None."""
        file_name = clean_file_name(file_name)
        with self.lock:
            snap, duration, paths = self._check(recipe, file_name)
            final, part, sidecar = paths["final"], paths["part"], paths["sidecar"]

            clock = clock_status()
            self.meta = {
                "file_name": file_name,
                "recipe_name": recipe["name"],
                "patient_name": recipe["patient_name"],
                "weight_kg": recipe["weight_kg"] if recipe["weight_kg"] is not None else "",
                "height_cm": recipe["height_cm"] if recipe["height_cm"] is not None else "",
                "duration_planned_s": duration,
                "description": recipe["description"],
                "started_at": iso(time.time()),
                "operator": user,
                "device": socket.gethostname(),
                "app_version": config.VERSION,
                "data_source": f"{config.SOURCE}:{snap['connection']['peer']}",
                "monitor_patient_id": (snap["monitor_patient"] or {}).get("id", ""),
                "monitor_patient_name": (snap["monitor_patient"] or {}).get("name", ""),
                "clock_source": clock["source"],
                "clock_ok": clock["clock_ok"],
                "ecg_layout": config.ECG_LAYOUT,
                **(sync or {}),
            }
            try:
                _write_json(sidecar, {"meta": self.meta, "status": "recording"})
                self.writer = Writer(part, self.meta)
            except OSError as e:
                for leftover in (sidecar, part):
                    leftover.unlink(missing_ok=True)
                raise MeasurementError(f"Could not create the file: {e.strerror or e}", 500)
            self.paths = paths
            self.duration_s = duration
            self.started_mono = time.monotonic()
            self.result, self.error, self.user, self.sync = None, "", user, sync
            self.state = "recording"
            self.writer.event(time.time(), "measurement started" + (
                f" (linked with {sync['linked_device']}, sync {sync['sync_id']})" if sync else ""))
            if not clock["clock_ok"]:
                self.writer.event(time.time(), "warning: device clock not set; timestamps unreliable")
        hub.listeners.append(self)
        audit.log(user, "measurement.start", file=file_name, recipe=recipe["name"], duration_s=duration,
                  **({"sync": sync["sync_id"], "role": sync["sync_role"]} if sync else {}))
        return self.status()

    # ── hub listener (acquisition thread) ───────────────────────────────────
    def on_message(self, msg, ts):
        with self.lock:
            if self.state != "recording":
                return
            try:
                self.writer.message(msg, ts, message_values(msg))
            except OSError as e:
                self._fail(f"Could not write the file: {e.strerror or e}")

    def on_event(self, kind, detail, ts):
        with self.lock:
            if self.state != "recording":
                return
            try:
                self.writer.event(ts, f"monitor {kind}" + (f" ({detail})" if detail else ""))
            except OSError as e:
                self._fail(f"Could not write the file: {e.strerror or e}")

    # ── stop ────────────────────────────────────────────────────────────────
    def tick(self):
        """Called a few times per second; ends the recording when the countdown reaches zero."""
        with self.lock:
            if self.state == "recording" and time.monotonic() - self.started_mono >= self.duration_s:
                self._finish("completed", "measurement completed")

    def stop(self, user, notify=True):
        with self.lock:
            if self.state != "recording":
                raise MeasurementError("No measurement is running.", 409)
            sync = self.sync
            self._finish("stopped_early", f"stopped by {user}")
        if sync and notify:
            link.notify("/api/peer/stop", sync["sync_id"], f"stopped by {user} on {config.DEVICE_NAME}")
        audit.log(user, "measurement.stop", file=self.meta.get("file_name"))
        return self.status()

    def stop_linked(self, sync_id, note):
        """The linked device stopped its half of this measurement early: stop ours too."""
        with self.lock:
            if self.state != "recording" or not self.sync or self.sync["sync_id"] != sync_id:
                return False
            self._finish("stopped_early", note)
        audit.log("link", "measurement.stop", file=self.meta.get("file_name"), note=note)
        return True

    def note_linked(self, sync_id, note):
        """Write a message from the linked device into the running file (e.g. its error)."""
        with self.lock:
            if self.state != "recording" or not self.sync or self.sync["sync_id"] != sync_id:
                return False
            try:
                self.writer.event(time.time(), note)
            except OSError as e:
                self._fail(f"Could not write the file: {e.strerror or e}")
            return True

    def acknowledge(self):
        with self.lock:
            if self.state in ("completed", "error"):
                self.state, self.result, self.error = "idle", None, ""
        return self.status()

    def _detach(self):
        if self in hub.listeners:
            hub.listeners.remove(self)

    def _finish(self, status, note):
        self._detach()
        writer, self.writer = self.writer, None
        try:
            writer.event(time.time(), note)
            elapsed = writer.elapsed()
            rows = writer.rows
            writer.close({"ended_at": iso(time.time()), "status": status, "rows": rows, "elapsed_s": elapsed})
            self.result = finalize(self.paths, self.meta, status, elapsed, rows, self.user,
                                   "" if status == "completed" else note)
            self.state = "completed"
            log.info("measurement %s: %s", status, self.paths["final"])
        except Exception as e:   # keep the .part file; it is recovered at the next start-up
            log.exception("could not finish measurement")
            self.state, self.error = "error", f"The file could not be saved: {e}"

    def _fail(self, message):
        self._detach()
        writer, self.writer = self.writer, None
        try:
            writer.close({"ended_at": iso(time.time()), "status": "error", "error": message})
            self.result = finalize(self.paths, self.meta, "error", writer.elapsed(), writer.rows, self.user, message)
        except Exception:
            log.exception("could not close failed measurement")
        self.state, self.error = "error", message
        if self.sync:
            link.notify("/api/peer/event", self.sync["sync_id"],
                        f"{config.DEVICE_NAME} stopped with an error: {message}")
        audit.log(self.user, "measurement.error", file=self.meta.get("file_name"), error=message)


def finalize(paths, meta, status, elapsed, rows, user, note=""):
    """Rename .part to .csv, checksum it, write sidecars and index it. Returns the index row."""
    if paths["part"].exists():
        os.replace(paths["part"], paths["final"])
    digest = sha256_of(paths["final"])
    paths["final"].with_suffix(".csv.sha256").write_text(f"{digest}  {paths['final'].name}\n", encoding="utf-8")
    size = paths["final"].stat().st_size
    record = {"meta": meta, "status": status, "rows": rows, "actual_s": round(elapsed, 1),
              "sha256": digest, "ended_at": iso(time.time()), "note": note}
    _write_json(paths["sidecar"], record)
    rel = paths["final"].relative_to(config.RECORDINGS_DIR).as_posix()
    rec_id, _ = db.execute(
        "INSERT OR REPLACE INTO recordings (file_name, rel_path, day, started_at, ended_at, planned_s, actual_s, "
        "recipe_name, patient_name, meta_json, rows, size_bytes, sha256, status, note, created_by) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (meta["file_name"], rel, paths["day"], meta["started_at"], record["ended_at"], meta["duration_planned_s"],
         record["actual_s"], meta["recipe_name"], meta["patient_name"], json.dumps(meta, ensure_ascii=False),
         rows, size, digest, status, note, user))
    return {"id": rec_id, "file_name": meta["file_name"], "status": status, "rows": rows,
            "size_bytes": size, "sha256": digest, "actual_s": record["actual_s"]}


def recover():
    """At start-up: finish recordings cut off by a crash or power loss, and re-index any
    finished file whose database row is missing. Returns the number of files handled."""
    handled = 0
    if not config.RECORDINGS_DIR.exists():
        return 0
    for sidecar in sorted(config.RECORDINGS_DIR.glob("*/*.json")):
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            meta = data["meta"]
            day = sidecar.parent.name
            final = sidecar.with_suffix(".csv")
            part = sidecar.parent / f"{sidecar.stem}.csv.part"
            paths = {"final": final, "part": part, "sidecar": sidecar, "day": day}
            rel = final.relative_to(config.RECORDINGS_DIR).as_posix()
            indexed = db.query_one("SELECT id FROM recordings WHERE rel_path = ?", (rel,))
            if final.exists() and not indexed and data.get("status") == "recording":
                # Crashed after the rename but before indexing: the file is whole, index it now.
                rows, elapsed, status = _scan_part(final)
                finalize(paths, meta, status or "interrupted", elapsed, rows, meta.get("operator", ""))
                handled += 1
            elif part.exists() and not final.exists():
                rows, elapsed, _status = _scan_part(part)
                with open(part, "a", newline="", encoding="utf-8") as f:
                    f.write(f"# status,interrupted\n# rows,{rows}\n")
                finalize(paths, meta, "interrupted", elapsed, rows, meta.get("operator", ""),
                         "recording was interrupted (power loss or restart); data up to that point is kept")
                audit.log("system", "measurement.recovered", file=meta["file_name"])
                handled += 1
            elif final.exists() and not indexed:
                db.execute(
                    "INSERT INTO recordings (file_name, rel_path, day, started_at, ended_at, planned_s, actual_s, "
                    "recipe_name, patient_name, meta_json, rows, size_bytes, sha256, status, note, created_by) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (meta["file_name"], rel, day, meta["started_at"], data.get("ended_at", ""),
                     meta["duration_planned_s"], data.get("actual_s", 0), meta["recipe_name"], meta["patient_name"],
                     json.dumps(meta, ensure_ascii=False), data.get("rows", 0), final.stat().st_size,
                     data.get("sha256", ""), data.get("status", "completed"), data.get("note", ""),
                     meta.get("operator", "")))
                handled += 1
        except Exception:
            log.exception("could not recover %s", sidecar)
    return handled


def _scan_part(path):
    """(data rows, last elapsed_s, footer status or "") of a recording file."""
    rows, elapsed, status = 0, 0.0, ""
    with open(path, encoding="utf-8", errors="replace") as f:
        header_seen = False
        for line in f:
            if line.startswith("#"):
                if header_seen and line.startswith("# status,"):
                    status = line.split(",", 1)[1].strip()
                continue
            if not header_seen:
                header_seen = True
                continue
            rows += 1
            parts = line.split(",", 2)
            try:
                elapsed = float(parts[1])
            except (IndexError, ValueError):
                pass
    return rows, elapsed, status


session = Session()
