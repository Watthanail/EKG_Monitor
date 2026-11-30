"""VitalSense web application: REST API + live WebSocket + the single-page UI.

    python -m vitals                      # live CMS6000 monitor on TCP 515
    VITALS_SOURCE=demo python -m vitals   # synthetic signals (labelled DEMO in the UI)

Architecture follows the reference app (C:\\v3.14): FastAPI, SQLite, signed tokens,
nmcli for networking, one static single-page front end.
"""

import asyncio
import json
import logging
import os
import tempfile
import time
import uuid
import zipfile
from collections import OrderedDict
from contextlib import asynccontextmanager
from datetime import date
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError
from starlette.background import BackgroundTask

from . import acquisition, audit, auth, config, db, network
from .csvfile import Recording, sha256_of
from .link import PeerError, link, save_settings, settings as link_settings, start_poller, verified
from .live import PARAMETERS, SENSORS, hub
from .session import MeasurementError, recover, session

log = logging.getLogger("vitals")


@asynccontextmanager
async def lifespan(app):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    config.RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(config.DATA_DIR, 0o700)
    except OSError:
        pass
    db.connect()
    auth.ensure_default_admin()
    recovered = recover()
    if recovered:
        log.warning("recovered/re-indexed %d recording(s)", recovered)
    hub.loop = asyncio.get_running_loop()
    acquisition.start()
    link.local_status = _local_status
    link.publish = hub.publish
    start_poller()
    ticker = asyncio.create_task(_session_ticker())
    yield
    ticker.cancel()
    if session.state == "recording":
        sync = session.sync
        await asyncio.to_thread(session.stop, "system (shutdown)", False)
        if sync:   # the linked device keeps recording; leave a note in its file
            link.notify("/api/peer/event", sync["sync_id"], f"{config.DEVICE_NAME} was shut down")


async def _session_ticker():
    last = None
    while True:
        await asyncio.sleep(0.25)
        try:
            await asyncio.to_thread(session.tick)
            status = session.status()
            if status["state"] != last:
                last = status["state"]
                hub.publish({"t": "session", **status})
        except Exception:
            log.exception("session ticker")


app = FastAPI(title=config.APP_NAME, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; connect-src 'self' ws: wss:; frame-ancestors 'none'")
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    elif request.url.path.startswith("/static/"):
        # Revalidate (cheap 304 via ETag) so a software update is never hidden by a stale cache.
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.exception_handler(MeasurementError)
async def measurement_error(_request, exc: MeasurementError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


@app.exception_handler(PeerError)
async def peer_error(_request, exc: PeerError):
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


# ── auth & accounts ─────────────────────────────────────────────────────────

class LoginIn(BaseModel):
    username: str = Field(max_length=64)
    password: str = Field(max_length=256)


class PasswordIn(BaseModel):
    current: str = Field(max_length=256)
    new: str = Field(max_length=256)


class UserIn(BaseModel):
    username: str = Field(min_length=3, max_length=32, pattern=r"^[A-Za-z0-9_.-]+$")
    password: str = Field(max_length=256)
    role: str = Field(pattern="^(admin|operator)$")


class ResetIn(BaseModel):
    password: str = Field(max_length=256)


@app.get("/api/public")
def public_info():
    return {"app_name": config.APP_NAME, "version": config.VERSION}


@app.post("/api/auth/login")
def login(body: LoginIn, request: Request):
    try:
        user = auth.login(body.username.strip(), body.password)
    except HTTPException:
        audit.log(body.username.strip()[:64], "login.failed", ip=request.client.host if request.client else "")
        raise
    audit.log(user["username"], "login", ip=request.client.host if request.client else "")
    return {"token": auth.issue_token(user), "user": auth.public(user)}


@app.get("/api/auth/me")
def me(user=Depends(auth.session_user)):
    return auth.public(user)


@app.post("/api/auth/password")
def change_password(body: PasswordIn, user=Depends(auth.session_user)):
    if not auth.verify_password(body.current, user["password_hash"]):
        raise HTTPException(400, "Current password is incorrect.")
    if body.new == body.current:
        raise HTTPException(400, "Choose a password different from the current one.")
    auth.check_password_policy(body.new)
    auth.set_password(user["username"], body.new)
    audit.log(user["username"], "password.change")
    fresh = auth.get_user(user["username"])
    return {"token": auth.issue_token(fresh), "user": auth.public(fresh)}


@app.get("/api/users")
def list_users(_admin=Depends(auth.require_admin)):
    return [auth.public(u) for u in db.query("SELECT * FROM users ORDER BY username")]


@app.post("/api/users")
def create_user(body: UserIn, admin=Depends(auth.require_admin)):
    auth.check_password_policy(body.password)
    if auth.get_user(body.username):
        raise HTTPException(409, "That username already exists.")
    db.execute("INSERT INTO users (username, password_hash, role, must_change, created_at) VALUES (?, ?, ?, 1, ?)",
               (body.username, auth.hash_password(body.password), body.role, db.now_text()))
    audit.log(admin["username"], "user.create", target=body.username, role=body.role)
    return auth.public(auth.get_user(body.username))


@app.post("/api/users/{username}/reset")
def reset_user(username: str, body: ResetIn, admin=Depends(auth.require_admin)):
    if not auth.get_user(username):
        raise HTTPException(404, "User not found.")
    auth.check_password_policy(body.password)
    auth.set_password(username, body.password, must_change=True)
    audit.log(admin["username"], "user.reset_password", target=username)
    return {"ok": True}


@app.delete("/api/users/{username}")
def delete_user(username: str, admin=Depends(auth.require_admin)):
    target = auth.get_user(username)
    if not target:
        raise HTTPException(404, "User not found.")
    if target["username"].lower() == admin["username"].lower():
        raise HTTPException(400, "You cannot delete your own account.")
    if target["role"] == "admin" and len(db.query("SELECT 1 FROM users WHERE role = 'admin'")) <= 1:
        raise HTTPException(400, "At least one administrator must remain.")
    db.execute("DELETE FROM users WHERE username = ?", (username,))
    audit.log(admin["username"], "user.delete", target=username)
    return {"ok": True}


@app.get("/api/audit")
def audit_log(_admin=Depends(auth.require_admin)):
    return list(reversed(audit.tail(300)))


# ── live data & measurement ─────────────────────────────────────────────────

@app.get("/api/info")
def info(_user=Depends(auth.require_user)):
    return {"app_name": config.APP_NAME, "version": config.VERSION, "source": config.SOURCE,
            "device_name": config.DEVICE_NAME, "device_kind": config.DEVICE_KIND,
            "parameters": PARAMETERS, "sensors": {k: v["label"] for k, v in SENSORS.items()},
            "min_duration_s": config.MIN_DURATION_S, "max_duration_s": config.MAX_DURATION_S,
            "ecg_layout": config.ECG_LAYOUT}


@app.get("/api/live")
def live(_user=Depends(auth.require_user)):
    return {**hub.snapshot(), "session": session.status(), "peer": link.status()}


class StartIn(BaseModel):
    recipe_id: int
    file_name: str = Field(max_length=200)
    linked: bool = True     # also start the linked device (if one is set up)


RECIPE_FIELDS = ("name", "patient_name", "weight_kg", "height_cm", "duration_s", "description")


@app.post("/api/measurement/start")
def start_measurement(body: StartIn, user=Depends(auth.require_user)):
    recipe = db.query_one("SELECT * FROM recipes WHERE id = ?", (body.recipe_id,))
    if not recipe:
        raise HTTPException(404, "Recipe not found. It may have been deleted.")
    file_name = session.precheck(recipe, body.file_name)
    sync = None
    if body.linked and link.active():
        # The other device starts first; if it refuses, nothing is started here either.
        sync = link.start_peer(file_name, {k: recipe[k] for k in RECIPE_FIELDS},
                               uuid.uuid4().hex[:12], user["username"])
    try:
        return session.start(recipe, file_name, user["username"], sync)
    except Exception:
        if sync:
            link.notify("/api/peer/stop", sync["sync_id"], f"cancelled: {config.DEVICE_NAME} could not start")
        raise


@app.post("/api/measurement/stop")
def stop_measurement(user=Depends(auth.require_user)):
    return session.stop(user["username"])


@app.post("/api/measurement/ack")
def ack_measurement(_user=Depends(auth.require_user)):
    return session.acknowledge()


@app.websocket("/ws")
async def live_socket(ws: WebSocket):
    await ws.accept()
    try:
        hello = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        user = await asyncio.to_thread(auth.verify_token, hello.get("token", ""))
    except (asyncio.TimeoutError, ValueError, WebSocketDisconnect):
        user = None
    if not user or user["must_change"]:
        await ws.close(code=4401)
        return
    queue = hub.subscribe()
    try:
        last_status = 0.0
        while True:
            now = time.monotonic()
            if now - last_status >= 1:
                last_status = now
                await ws.send_text(json.dumps({"t": "status", **hub.snapshot(), "session": session.status(),
                                               "peer": link.status()}))
            try:
                text = await asyncio.wait_for(queue.get(), timeout=max(0.05, 1 - (time.monotonic() - last_status)))
                await ws.send_text(text)
            except asyncio.TimeoutError:
                pass
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.unsubscribe(queue)


# ── linked device (vitals/link.py) ──────────────────────────────────────────

def _local_status():
    snap = hub.snapshot()
    s = session.status()
    return {"device": config.DEVICE_NAME, "kind": config.DEVICE_KIND, "app": config.APP_NAME,
            "version": config.VERSION,
            "ready": snap["connection"]["state"] == "connected" and snap["link"]["state"] == "ok",
            "session": {"state": s["state"], "file_name": s["file_name"], "remaining_s": s["remaining_s"],
                        "sync_id": (s["sync"] or {}).get("id")}}


class PeerRecipeIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    patient_name: str = Field(default="", max_length=100)
    weight_kg: Optional[float] = Field(default=None, ge=0.5, le=400)
    height_cm: Optional[float] = Field(default=None, ge=20, le=280)
    duration_s: int = Field(ge=config.MIN_DURATION_S, le=config.MAX_DURATION_S)
    description: str = Field(default="", max_length=1000)


class PeerStartIn(BaseModel):
    sync_id: str = Field(pattern=r"^[0-9a-f]{6,32}$")
    file_name: str = Field(max_length=200)
    operator: str = Field(default="", max_length=64)
    recipe: PeerRecipeIn
    leader: dict = Field(default_factory=dict)


class PeerNoteIn(BaseModel):
    sync_id: str = Field(pattern=r"^[0-9a-f]{6,32}$")
    note: str = Field(default="", max_length=300)
    device: str = Field(default="", max_length=60)


def _parse(model, body):
    try:
        return model(**body)
    except (ValidationError, TypeError) as e:
        raise HTTPException(422, f"Bad link request: {e}")


@app.get("/api/peer/ping")
async def peer_ping(_body=Depends(verified)):
    return {**_local_status(), "time": time.time()}


@app.post("/api/peer/start")
async def peer_start(body=Depends(verified)):
    """The linked device started a measurement: record the same one here."""
    req = _parse(PeerStartIn, body)
    leader = str(req.leader.get("device", ""))[:60] or "linked device"
    recipe = req.recipe.model_dump()
    sync = {"sync_id": req.sync_id, "sync_role": "follower", "linked_device": leader,
            "linked_kind": str(req.leader.get("kind", ""))[:20], "linked_address": link_settings()["url"],
            "linked_file_name": req.file_name}
    user = f"{req.operator or '?'}@{leader}"
    status = await asyncio.to_thread(session.start, recipe, req.file_name, user, sync)
    return {**status, "device": config.DEVICE_NAME, "kind": config.DEVICE_KIND,
            "started_at": session.meta.get("started_at", ""), "time": time.time()}


@app.post("/api/peer/stop")
async def peer_stop(body=Depends(verified)):
    req = _parse(PeerNoteIn, body)
    stopped = await asyncio.to_thread(session.stop_linked, req.sync_id, req.note or f"stopped on {req.device}")
    return {"ok": stopped}


@app.post("/api/peer/event")
async def peer_event(body=Depends(verified)):
    req = _parse(PeerNoteIn, body)
    return {"ok": await asyncio.to_thread(session.note_linked, req.sync_id, req.note)}


@app.get("/api/link")
def link_status(_user=Depends(auth.require_user)):
    return link.status()


@app.post("/api/link/test")
def link_test(_user=Depends(auth.require_user)):
    if not link.active():
        raise HTTPException(409, "Linking is not set up or turned off.")
    return link.ping()


class LinkIn(BaseModel):
    url: str = Field(default="", max_length=200)
    key: Optional[str] = Field(default=None, max_length=200)   # None or "" = keep the current key
    enabled: bool = True


@app.put("/api/link")
def link_configure(body: LinkIn, admin=Depends(auth.require_admin)):
    save_settings(body.url, body.key, body.enabled)
    audit.log(admin["username"], "link.configure", url=body.url, enabled=body.enabled,
              key_changed=bool(body.key))
    return link.ping() if link.active() else link.status()


# ── recipes (File Config) ───────────────────────────────────────────────────

class RecipeIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    patient_name: str = Field(default="", max_length=100)
    weight_kg: Optional[float] = Field(default=None, ge=0.5, le=400)
    height_cm: Optional[float] = Field(default=None, ge=20, le=280)
    duration_s: int = Field(ge=config.MIN_DURATION_S, le=config.MAX_DURATION_S)
    description: str = Field(default="", max_length=1000)


def _recipe_args(body: RecipeIn):
    return (body.name.strip(), body.patient_name.strip(), body.weight_kg, body.height_cm,
            body.duration_s, body.description.strip())


def _name_taken(name, exclude_id=None):
    row = db.query_one("SELECT id FROM recipes WHERE name = ?", (name.strip(),))
    return row is not None and row["id"] != exclude_id


@app.get("/api/recipes")
def list_recipes(_user=Depends(auth.require_user)):
    return db.query("SELECT * FROM recipes ORDER BY name COLLATE NOCASE")


@app.post("/api/recipes")
def create_recipe(body: RecipeIn, user=Depends(auth.require_user)):
    if not body.name.strip():
        raise HTTPException(400, "Enter a recipe name.")
    if _name_taken(body.name):
        raise HTTPException(409, "A recipe with this name already exists.")
    now = db.now_text()
    rid, _ = db.execute("INSERT INTO recipes (name, patient_name, weight_kg, height_cm, duration_s, description, "
                        "created_at, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        _recipe_args(body) + (now, now, user["username"]))
    audit.log(user["username"], "recipe.create", recipe=body.name.strip())
    return db.query_one("SELECT * FROM recipes WHERE id = ?", (rid,))


@app.put("/api/recipes/{rid}")
def update_recipe(rid: int, body: RecipeIn, user=Depends(auth.require_user)):
    if not db.query_one("SELECT id FROM recipes WHERE id = ?", (rid,)):
        raise HTTPException(404, "Recipe not found.")
    if _name_taken(body.name, rid):
        raise HTTPException(409, "A recipe with this name already exists.")
    db.execute("UPDATE recipes SET name = ?, patient_name = ?, weight_kg = ?, height_cm = ?, duration_s = ?, "
               "description = ?, updated_at = ?, updated_by = ? WHERE id = ?",
               _recipe_args(body) + (db.now_text(), user["username"], rid))
    audit.log(user["username"], "recipe.update", recipe=body.name.strip())
    return db.query_one("SELECT * FROM recipes WHERE id = ?", (rid,))


@app.post("/api/recipes/{rid}/duplicate")
def duplicate_recipe(rid: int, user=Depends(auth.require_user)):
    src = db.query_one("SELECT * FROM recipes WHERE id = ?", (rid,))
    if not src:
        raise HTTPException(404, "Recipe not found.")
    base = src["name"][:50]
    name, n = f"{base} (copy)", 2
    while _name_taken(name):
        name, n = f"{base} (copy {n})", n + 1
    now = db.now_text()
    new_id, _ = db.execute("INSERT INTO recipes (name, patient_name, weight_kg, height_cm, duration_s, description, "
                           "created_at, updated_at, updated_by) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (name, src["patient_name"], src["weight_kg"], src["height_cm"], src["duration_s"],
                            src["description"], now, now, user["username"]))
    audit.log(user["username"], "recipe.duplicate", recipe=src["name"], copy=name)
    return db.query_one("SELECT * FROM recipes WHERE id = ?", (new_id,))


@app.delete("/api/recipes/{rid}")
def delete_recipe(rid: int, user=Depends(auth.require_user)):
    src = db.query_one("SELECT name FROM recipes WHERE id = ?", (rid,))
    if not src:
        raise HTTPException(404, "Recipe not found.")
    if session.state == "recording" and session.meta.get("recipe_name") == src["name"]:
        raise HTTPException(409, "This recipe is being used by the running measurement.")
    db.execute("DELETE FROM recipes WHERE id = ?", (rid,))
    audit.log(user["username"], "recipe.delete", recipe=src["name"])
    return {"ok": True}


# ── recordings (File Download) ──────────────────────────────────────────────

LIST_COLUMNS = ("id, file_name, day, started_at, ended_at, planned_s, actual_s, recipe_name, patient_name, "
                "rows, size_bytes, status, note, created_by")


def _recording(rid):
    row = db.query_one("SELECT * FROM recordings WHERE id = ?", (rid,))
    if not row:
        raise HTTPException(404, "Recording not found.")
    path = (config.RECORDINGS_DIR / row["rel_path"]).resolve()
    if config.RECORDINGS_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(410, "The file is missing from storage.")
    return row, path


@app.get("/api/recordings/calendar")
def recordings_calendar(month: str = "", _user=Depends(auth.require_user)):
    month = month or date.today().strftime("%Y-%m")
    if len(month) != 7 or month[4] != "-":
        raise HTTPException(400, "month must be YYYY-MM")
    rows = db.query("SELECT day, COUNT(*) AS n FROM recordings WHERE day LIKE ? GROUP BY day", (month + "-%",))
    bounds = db.query_one("SELECT MIN(day) AS first, MAX(day) AS last FROM recordings")
    return {"month": month, "days": {r["day"]: r["n"] for r in rows}, **bounds}


@app.get("/api/recordings")
def list_recordings(day: str = "", q: str = "", date_from: str = "", date_to: str = "", status: str = "",
                    limit: int = 500, _user=Depends(auth.require_user)):
    sql, args = f"SELECT {LIST_COLUMNS} FROM recordings WHERE 1=1", []
    if day:
        sql += " AND day = ?"; args.append(day)
    if date_from:
        sql += " AND day >= ?"; args.append(date_from)
    if date_to:
        sql += " AND day <= ?"; args.append(date_to)
    if status:
        sql += " AND status = ?"; args.append(status)
    if q.strip():
        like = f"%{q.strip()}%"
        sql += " AND (file_name LIKE ? OR recipe_name LIKE ? OR patient_name LIKE ?)"; args += [like, like, like]
    sql += " ORDER BY started_at DESC LIMIT ?"; args.append(max(1, min(limit, 2000)))
    return db.query(sql, args)


@app.get("/api/recordings/{rid}/download")
def download_recording(rid: int, user=Depends(auth.require_user)):
    row, path = _recording(rid)
    ok = sha256_of(path) == row["sha256"]
    audit.log(user["username"], "recording.download", file=row["rel_path"], integrity="ok" if ok else "FAILED")
    return FileResponse(path, media_type="text/csv", filename=path.name,
                        headers={"X-Integrity": "verified" if ok else "failed"})


class ZipIn(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=500)


@app.post("/api/recordings/zip")
def download_zip(body: ZipIn, user=Depends(auth.require_user)):
    fd, tmp = tempfile.mkstemp(suffix=".zip", dir=str(config.DATA_DIR))
    os.close(fd)
    manifest = []
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for rid in dict.fromkeys(body.ids):
                row, path = _recording(rid)
                ok = sha256_of(path) == row["sha256"]
                z.write(path, row["rel_path"])
                manifest.append(f"{row['sha256']}  {row['rel_path']}  integrity={'verified' if ok else 'FAILED'}")
            z.writestr("SHA256SUMS.txt", "\n".join(manifest) + "\n")
    except Exception:
        os.unlink(tmp)
        raise
    audit.log(user["username"], "recording.download_zip", files=len(manifest))
    return FileResponse(tmp, media_type="application/zip", filename=f"measurements-{date.today()}.zip",
                        background=BackgroundTask(os.unlink, tmp))


# ── analysis (File Analysis) ────────────────────────────────────────────────

_cache = OrderedDict()   # id -> (mtime, Recording); parsed files kept for zoom/pan requests


def _parsed(rid):
    row, path = _recording(rid)
    mtime = path.stat().st_mtime
    hit = _cache.get(rid)
    if hit and hit[0] == mtime:
        _cache.move_to_end(rid)
        return row, hit[1], hit[2]
    integrity = sha256_of(path) == row["sha256"]
    rec = Recording(path)
    _cache[rid] = (mtime, rec, integrity)
    while len(_cache) > 3:
        _cache.popitem(last=False)
    return row, rec, integrity


@app.get("/api/analysis/{rid}")
def analysis(rid: int, user=Depends(auth.require_user)):
    row, rec, integrity = _parsed(rid)
    audit.log(user["username"], "recording.open", file=row["rel_path"])
    return {
        "recording": {k: row[k] for k in row if k != "meta_json"},
        "meta": rec.meta, "footer": rec.footer, "integrity": integrity,
        "duration_s": rec.duration,
        "series": {k: s for k, s in rec.series.items() if s["t"]},
        "stats": rec.stats(),
        "channels": {name: {"group": ch.group, "rate": round(len(ch.data) / max(rec.duration, 1), 1)}
                     for name, ch in rec.channels.items()},
        "alarms": rec.alarms, "events": rec.events,
    }


@app.get("/api/analysis/{rid}/wave")
def analysis_wave(rid: int, ch: str, t0: float = 0, t1: float = 0, points: int = 2000,
                  _user=Depends(auth.require_user)):
    _row, rec, _ok = _parsed(rid)
    channel = rec.channels.get(ch)
    if not channel:
        raise HTTPException(404, "No such waveform in this file.")
    t1 = t1 or rec.duration
    return {"ch": ch, "t0": t0, "t1": t1, **channel.window(t0, t1, max(100, min(points, 20000)))}


# ── network ─────────────────────────────────────────────────────────────────

class WifiIn(BaseModel):
    ssid: str = Field(max_length=32)
    password: str = Field(default="", max_length=63)


class EthIn(BaseModel):
    method: str = Field(pattern="^(dhcp|static)$")
    ip: str = ""
    mask: str = ""
    gateway: str = ""
    dns: str = ""


@app.get("/api/network")
def network_status(_user=Depends(auth.require_user)):
    if not network.available():
        return {"available": False}
    return {"available": True, "wifi": network.wifi_status(), "ethernet": network.eth_status(),
            "data_port": f"TCP {config.MONITOR_PORT} (patient monitor)"}


@app.get("/api/network/wifi/scan")
def wifi_scan(_admin=Depends(auth.require_admin)):
    return network.wifi_scan()


@app.post("/api/network/wifi/connect")
def wifi_connect(body: WifiIn, admin=Depends(auth.require_admin)):
    result = network.wifi_connect(body.ssid, body.password)
    audit.log(admin["username"], "wifi.connect", ssid=body.ssid)
    return result


@app.post("/api/network/wifi/disconnect")
def wifi_disconnect(admin=Depends(auth.require_admin)):
    audit.log(admin["username"], "wifi.disconnect")
    return network.wifi_disconnect()


@app.post("/api/network/wifi/forget")
def wifi_forget(body: WifiIn, admin=Depends(auth.require_admin)):
    audit.log(admin["username"], "wifi.forget", ssid=body.ssid)
    return network.wifi_forget(body.ssid)


@app.post("/api/network/ethernet")
def ethernet_configure(body: EthIn, admin=Depends(auth.require_admin)):
    result = network.eth_configure(body.method, body.ip, body.mask, body.gateway, body.dns)
    audit.log(admin["username"], "ethernet.configure", method=body.method, ip=body.ip)
    return result


# ── front end ───────────────────────────────────────────────────────────────

@app.get("/", include_in_schema=False)
def index():
    return FileResponse(config.WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})


app.mount("/static", StaticFiles(directory=str(config.WEB_DIR)), name="static")
