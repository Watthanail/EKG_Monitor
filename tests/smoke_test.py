"""End-to-end check of the API against the demo data source.

    python tests/smoke_test.py

Starts the app on a spare port with a throw-away data folder, then walks the operator
workflow: sign in, change the default password, create a recipe, record a 10 s
measurement, download it, and open it for analysis. Needs only the standard library
plus the app's own requirements.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
import io

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def call(method, path, body=None, token=None, raw=False):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
            return (r.status, data, r.headers) if raw else (r.status, json.loads(data or b"null"))
    except urllib.error.HTTPError as e:
        return (e.code, e.read(), {}) if raw else (e.code, json.loads(e.read() or b"null"))


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def main():
    data_dir = tempfile.mkdtemp(prefix="vitals-test-")
    env = dict(os.environ, VITALS_SOURCE="demo", VITALS_DATA_DIR=data_dir, VITALS_WEB_PORT=str(PORT),
               VITALS_WEB_HOST="127.0.0.1")
    def launch():
        p = subprocess.Popen([sys.executable, "-m", "vitals"], cwd=ROOT, env=env)
        for _ in range(60):
            try:
                call("GET", "/api/public")
                break
            except OSError:
                time.sleep(0.5)
        return p

    proc = launch()
    try:

        code, _ = call("GET", "/api/recipes")
        check(code == 401, "API refuses requests without sign-in")
        code, _ = call("POST", "/api/auth/login", {"username": "admin", "password": "wrong"})
        check(code == 401, "wrong password rejected")
        code, r = call("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
        check(code == 200 and r["user"]["must_change"], "default admin must change password")
        token = r["token"]
        code, _ = call("GET", "/api/recipes", token=token)
        check(code == 403, "nothing allowed before the password is changed")
        code, r = call("POST", "/api/auth/password", {"current": "admin", "new": "short"}, token)
        check(code == 400, "short password refused")
        code, r = call("POST", "/api/auth/password", {"current": "admin", "new": "Monitor#2026"}, token)
        check(code == 200, "password changed")
        old_token, token = token, r["token"]
        code, _ = call("GET", "/api/auth/me", token=old_token)
        check(code == 401, "old session invalid after password change")

        recipe = {"name": "Adult rest 10s", "patient_name": "Test Patient", "weight_kg": 70,
                  "height_cm": 172, "duration_s": 10, "description": "smoke test"}
        code, r = call("POST", "/api/recipes", recipe, token)
        check(code == 200, "recipe created")
        rid = r["id"]
        code, _ = call("POST", "/api/recipes", recipe, token)
        check(code == 409, "duplicate recipe name refused")
        code, r = call("POST", f"/api/recipes/{rid}/duplicate", token=token)
        check(code == 200 and r["name"] == "Adult rest 10s (copy)", "recipe duplicated")
        code, _ = call("DELETE", f"/api/recipes/{r['id']}", token=token)
        check(code == 200, "recipe deleted")
        code, _ = call("POST", "/api/recipes", dict(recipe, name="bad", duration_s=1), token)
        check(code == 422, "out-of-range duration refused")

        for _ in range(20):
            code, live = call("GET", "/api/live", token=token)
            if live["link"]["state"] == "ok":
                break
            time.sleep(0.5)
        check(live["link"]["state"] == "ok" and "hr" in live["values"], "live data flowing from demo source")

        code, r = call("POST", "/api/measurement/start", {"recipe_id": rid, "file_name": "bad/name"}, token)
        check(code == 400, "unsafe file name refused")
        code, r = call("POST", "/api/measurement/start", {"recipe_id": rid, "file_name": "ทดสอบ smoke 1"}, token)
        check(code == 200 and r["state"] == "recording", "measurement started (Thai file name)")
        code, _ = call("POST", "/api/measurement/start", {"recipe_id": rid, "file_name": "other"}, token)
        check(code == 409, "second measurement refused while recording")
        time.sleep(11.5)
        code, s = call("GET", "/api/live", token=token)
        check(s["session"]["state"] == "completed" and s["session"]["result"]["status"] == "completed",
              "measurement auto-stopped at zero and saved")
        code, _ = call("POST", "/api/measurement/start", {"recipe_id": rid, "file_name": "ทดสอบ smoke 1"}, token)
        check(code == 409, "same file name refused on the same day")
        call("POST", "/api/measurement/ack", token=token)

        code, cal = call("GET", "/api/recordings/calendar", token=token)
        check(sum(cal["days"].values()) == 1, "calendar shows the recording day")
        code, recs = call("GET", "/api/recordings?q=smoke", token=token)
        check(len(recs) == 1 and recs[0]["recipe_name"] == "Adult rest 10s", "search finds the recording")
        rec_id = recs[0]["id"]

        code, body, headers = call("GET", f"/api/recordings/{rec_id}/download", token=token, raw=True)
        text = body.decode("utf-8")
        check(code == 200 and headers.get("X-Integrity") == "verified", "download with verified checksum")
        lines = [l for l in text.splitlines() if not l.startswith("#")]
        check(lines[0].startswith("timestamp,elapsed_s,record,hr_bpm"), "CSV header row")
        check(any(",ecg," in l for l in lines) and any(",spo2," in l for l in lines), "CSV has ECG and SpO2 rows")
        check("# patient_name,Test Patient" in text and "# status,completed" in text, "CSV metadata and footer")

        code, body, _ = call("POST", "/api/recordings/zip", {"ids": [rec_id]}, token, raw=True)
        names = zipfile.ZipFile(io.BytesIO(body)).namelist()
        check(code == 200 and "SHA256SUMS.txt" in names and len(names) == 2, "multi-file zip download")

        code, a = call("GET", f"/api/analysis/{rec_id}", token=token)
        check(code == 200 and a["integrity"] and a["stats"]["hr"]["count"] >= 8, "analysis: stats computed")
        check("ECG II" in a["channels"] and "Pleth" in a["channels"], "analysis: waveforms reconstructed")
        code, w = call("GET", f"/api/analysis/{rec_id}/wave?ch=ECG%20II&t0=0&t1=3&points=1000", token=token)
        check(code == 200 and w["mode"] == "raw" and len(w["v"]) > 200, "analysis: raw waveform window")
        code, w = call("GET", f"/api/analysis/{rec_id}/wave?ch=ECG%20II&points=200", token=token)
        check(code == 200 and w["mode"] == "envelope", "analysis: decimated envelope for long window")

        code, n = call("GET", "/api/network", token=token)
        check(code == 200, "network status endpoint answers")
        code, _ = call("POST", "/api/users", {"username": "nurse1", "password": "Nurse#2026", "role": "operator"}, token)
        check(code == 200, "operator account created")
        code, r = call("POST", "/api/auth/login", {"username": "nurse1", "password": "Nurse#2026"})
        code, r = call("POST", "/api/auth/password", {"current": "Nurse#2026", "new": "Nurse#2027"}, r["token"])
        code, _ = call("GET", "/api/network/wifi/scan", token=r["token"])
        check(code == 403, "operator cannot change network settings")

        # Power loss in the middle of a recording: hard-kill the server, start it again.
        call("POST", "/api/measurement/ack", token=token)
        code, _ = call("POST", "/api/measurement/start", {"recipe_id": rid, "file_name": "power cut"}, token)
        check(code == 200, "second measurement started")
        time.sleep(4)
        proc.kill()
        proc.wait(10)
        proc = launch()
        code, recs = call("GET", "/api/recordings?q=power", token=token)
        check(len(recs) == 1 and recs[0]["status"] == "interrupted" and recs[0]["rows"] > 5,
              "recording cut by power loss recovered as 'interrupted' with its data")
        code, a = call("GET", f"/api/analysis/{recs[0]['id']}", token=token)
        check(code == 200 and a["integrity"], "recovered file opens and passes the integrity check")
        print("\nAll checks passed.")
    finally:
        proc.terminate()
        proc.wait(10)
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
