"""End-to-end check of the linked recording between the radar app and the CMS6000 app.

    python tests/test_link.py

Runs both apps on this computer with demo data (radar on port 8781, CMS6000 on 8782), links
them the way the Network page does on the two Raspberry Pis (192.168.2.20 <-> 192.168.2.25),
and checks: pairing key, start from either side, stop from either side, refusal when the
other side cannot record, and that both files carry the same sync id.

Folders: RADAR_DIR (default C:\\raspi_mmwave_iwr1843) and CMS6000_DIR (default C:\\CMS6000).
This file is identical in both projects.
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

RADAR_DIR = os.environ.get("RADAR_DIR", r"C:\raspi_mmwave_iwr1843")
CMS_DIR = os.environ.get("CMS6000_DIR", r"C:\CMS6000")
KEY = "test-pairing-key-2026"


class App:
    def __init__(self, name, folder, port):
        self.name, self.folder, self.port = name, folder, port
        self.base = f"http://127.0.0.1:{port}"
        self.data = tempfile.mkdtemp(prefix=f"link-{name}-")
        self.token = None
        self.proc = None

    def launch(self):
        env = dict(os.environ, VITALS_SOURCE="demo", VITALS_DATA_DIR=self.data, VITALS_WEB_PORT=str(self.port),
                   VITALS_WEB_HOST="127.0.0.1", VITALS_PEER_URL="", VITALS_PEER_KEY="")
        self.proc = subprocess.Popen([sys.executable, "-m", "vitals"], cwd=self.folder, env=env,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(60):
            try:
                self.call("GET", "/api/public")
                return
            except OSError:
                time.sleep(0.5)
        raise SystemExit(f"{self.name} did not start")

    def call(self, method, path, body=None, raw=False):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None)
        req.add_header("Content-Type", "application/json")
        if self.token:
            req.add_header("Authorization", f"Bearer {self.token}")
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                data = r.read()
                return (r.status, data.decode("utf-8")) if raw else (r.status, json.loads(data or b"null"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"null")

    def sign_in(self):
        _, r = self.call("POST", "/api/auth/login", {"username": "admin", "password": "admin"})
        self.token = r["token"]
        _, r = self.call("POST", "/api/auth/password", {"current": "admin", "new": "Link#2026x"})
        self.token = r["token"]

    def session(self):
        return self.call("GET", "/api/live")[1]["session"]

    def wait(self, cond, seconds=20):
        s = None
        for _ in range(seconds * 4):
            s = self.session()
            if cond(s):
                return s
            time.sleep(0.25)
        return s

    def header(self, file_name):
        _, recs = self.call("GET", f"/api/recordings?q={urllib.request.quote(file_name)}")
        rec = [r for r in recs if r["file_name"] == file_name][0]
        _, text = self.call("GET", f"/api/recordings/{rec['id']}/download", raw=True)
        meta = {}
        for line in text.splitlines():
            if line.startswith("# ") and "," in line:
                k, v = line[2:].split(",", 1)
                meta.setdefault(k, v)
        return rec, meta

    def stop(self):
        if self.proc:
            self.proc.terminate()
            self.proc.wait(10)
        shutil.rmtree(self.data, ignore_errors=True)


def check(cond, what):
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def main():
    radar, cms = App("radar", RADAR_DIR, 8781), App("cms6000", CMS_DIR, 8782)
    try:
        radar.launch()
        cms.launch()
        radar.sign_in()
        cms.sign_in()

        # Pairing, as on the Network page of each device.
        code, r = radar.call("PUT", "/api/link", {"url": "127.0.0.1:8782", "key": KEY, "enabled": True})
        check(code == 200 and r["url"] == "http://127.0.0.1:8782", "radar: link address saved (http:// added)")
        code, r = cms.call("PUT", "/api/link", {"url": "http://127.0.0.1:8781", "key": "a-different-key-123", "enabled": True})
        code, r = radar.call("POST", "/api/link/test")
        check(r["reachable"] is False and "pairing key" in r["error"], "different pairing keys refused")
        code, r = cms.call("PUT", "/api/link", {"url": "http://127.0.0.1:8781", "key": KEY, "enabled": True})
        check(code == 200 and r["reachable"] and r["device"] == "Radar" and r["kind"] == "radar", "CMS6000 reaches the radar")
        code, r = radar.call("POST", "/api/link/test")
        check(r["reachable"] and r["device"] == "CMS6000" and abs(r["clock_offset_s"]) < 1, "radar reaches the CMS6000")
        code, r = radar.call("GET", "/api/link")
        check("key" not in r and r["key_set"], "pairing key is never sent to the browser")
        code, r = radar.call("PUT", "/api/link", {"url": "http://127.0.0.1:8782", "key": "", "enabled": True})
        check(code == 200 and r["reachable"], "saving with an empty key keeps the current key")
        code, _ = radar.call("PUT", "/api/link", {"url": "http://127.0.0.1:8782", "key": "short", "enabled": True})
        check(code == 400, "too short pairing key refused")

        # A device-to-device request without the right signature is refused.
        req = urllib.request.Request(cms.base + "/api/peer/start", method="POST", data=b"{}")
        try:
            urllib.request.urlopen(req, timeout=5)
            ok = False
        except urllib.error.HTTPError as e:
            ok = e.code == 401
        check(ok, "unsigned start request refused")

        base = {"patient_name": "Linked Patient", "weight_kg": 65, "height_cm": 168, "duration_s": 10, "description": "link test"}
        _, rr = radar.call("POST", "/api/recipes", dict(base, name="Joint 10s", radar_profile="vitals_2tx4rx.cfg",
                                                        iq_mode="target", iq_bins=1))
        _, rc = cms.call("POST", "/api/recipes", dict(base, name="Joint 10s"))
        radar.wait(lambda s: True)
        for _ in range(40):
            if cms.call("GET", "/api/live")[1]["link"]["state"] == "ok" and radar.call("GET", "/api/live")[1]["link"]["state"] == "ok":
                break
            time.sleep(0.5)

        # 1. Start on the radar: the CMS6000 records the same measurement.
        code, s = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "joint one"})
        check(code == 200 and s["state"] == "recording" and s["sync"]["role"] == "leader", "radar started as leader")
        c = cms.session()
        check(c["state"] == "recording" and c["file_name"] == "joint one" and c["sync"]["role"] == "follower"
              and c["sync"]["id"] == s["sync"]["id"] and c["patient_name"] == "Linked Patient",
              "CMS6000 records the same file, patient and sync id")
        check(c["duration_s"] == 10, "CMS6000 uses the leader's duration")
        sr = radar.wait(lambda x: x["state"] == "completed", 16)
        sc = cms.wait(lambda x: x["state"] == "completed", 6)
        check(sr["result"]["status"] == "completed" and sc["result"]["status"] == "completed", "both completed at the countdown")
        _, hr = radar.header("joint one")
        _, hc = cms.header("joint one")
        check(hr["sync_id"] == hc["sync_id"] and hr["sync_role"] == "leader" and hc["sync_role"] == "follower",
              "both files carry the same sync id (leader / follower)")
        check(hr["linked_device"] == "CMS6000" and hc["linked_device"] == "Radar" and hr["linked_clock_offset_s"] != "",
              "files name the linked device and the clock offset")
        check(abs(float(hr["duration_planned_s"]) - float(hc["duration_planned_s"])) < 1e-9, "same planned duration")
        radar.call("POST", "/api/measurement/ack")
        cms.call("POST", "/api/measurement/ack")

        # 2. Start on the CMS6000: the radar follows, with its own recipe of the same name.
        radar.call("POST", "/api/radar/profile", {"profile": "vitals_1tx4rx.cfg"})
        time.sleep(2)
        code, s = cms.call("POST", "/api/measurement/start", {"recipe_id": rc["id"], "file_name": "joint two"})
        check(code == 200 and s["sync"]["role"] == "leader", "CMS6000 started as leader")
        r = radar.session()
        check(r["state"] == "recording" and r["sync"]["role"] == "follower" and r["file_name"] == "joint two",
              "radar follows the CMS6000")
        live = radar.call("GET", "/api/live")[1]
        check(live["radar"]["profile"] == "vitals_2tx4rx.cfg", "radar loaded the profile of its same-name recipe")
        time.sleep(2)
        code, _ = cms.call("POST", "/api/measurement/stop")
        check(code == 200, "stopped early on the CMS6000")
        r = radar.wait(lambda x: x["state"] != "recording", 8)
        check(r["state"] == "completed" and r["result"]["status"] == "stopped_early", "radar stopped too")
        rec, _ = radar.header("joint two")
        check("CMS6000" in rec["note"], f"radar file notes who stopped it ({rec['note']})")
        radar.call("POST", "/api/measurement/ack")
        cms.call("POST", "/api/measurement/ack")

        # 3. Stop early on the radar stops the CMS6000.
        code, s = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "joint three"})
        check(code == 200, "third linked measurement started")
        time.sleep(2)
        radar.call("POST", "/api/measurement/stop")
        c = cms.wait(lambda x: x["state"] != "recording", 8)
        check(c["result"]["status"] == "stopped_early", "CMS6000 stopped when the radar stopped")
        radar.call("POST", "/api/measurement/ack")
        cms.call("POST", "/api/measurement/ack")

        # 4. The other device cannot record: nothing starts on either side.
        code, _ = cms.call("POST", "/api/measurement/start", {"recipe_id": rc["id"], "file_name": "cms alone", "linked": False})
        check(code == 200 and radar.session()["state"] != "recording", "unlinked start records on one device only")
        code, r = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "refused"})
        check(code == 409 and "CMS6000" in r["detail"] and radar.session()["state"] != "recording",
              f"refused when the CMS6000 is busy, radar did not start ({r['detail']})")
        cms.call("POST", "/api/measurement/stop")
        cms.call("POST", "/api/measurement/ack")
        code, r = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "joint one"})
        check(code == 409 and radar.session()["state"] != "recording" and cms.session()["state"] != "recording",
              "existing file name refused before anything starts")

        # 5. The other device is off: a clear error, nothing recorded.
        cms.proc.terminate()
        cms.proc.wait(10)
        code, r = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "peer off"})
        check(code == 502 and "does not answer" in r["detail"] and radar.session()["state"] != "recording",
              "linked device off: start refused with a clear message")
        code, r = radar.call("POST", "/api/measurement/start", {"recipe_id": rr["id"], "file_name": "peer off", "linked": False})
        check(code == 200, "can still record alone by unticking the link")
        radar.call("POST", "/api/measurement/stop")
        print("\nAll link checks passed.")
    finally:
        radar.stop()
        cms.stop()


if __name__ == "__main__":
    main()
