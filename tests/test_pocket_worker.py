"""ARGUS POCKET end to end against the real Worker code, run locally with
`wrangler dev` (local KV, nothing deployed, no Cloudflare login needed).

The board side (pocket.push_once / pair / revoke) talks to it exactly as it
would to a deployed relay. Skips when wrangler/npx is not installed.

    python tests\\test_pocket_worker.py
"""
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import types
import urllib.error
import urllib.request
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="argus-pocket-w-")
os.environ["ARGUS_HOME"] = HOME
REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "lanes"))

import argus_config as C          # noqa: E402
import pocket                     # noqa: E402
import pocket_setup               # noqa: E402

PUSH = "p" * 43


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def req(method, url, body=None, token=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    r = urllib.request.Request(url, data=data, method=method,
                               headers={"Content-Type": "application/json",
                                        **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, resp.headers, resp.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode()


def main():
    cmd = pocket_setup.wrangler_cmd()
    if not cmd:
        print("SKIP: no wrangler / npx")
        return 0
    work = Path(tempfile.mkdtemp(prefix="argus-pocket-dev-"))
    pocket_setup.WORK = work
    pocket_setup.write_worker("argus-pocket-test", "local0000000000000000000000000000")
    (work / ".dev.vars").write_text(f"PUSH_TOKEN={PUSH}\n", encoding="utf-8")
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    env = dict(os.environ, WRANGLER_SEND_METRICS="false", NO_COLOR="1")
    log = open(work / "dev.log", "w", encoding="utf-8")
    proc = subprocess.Popen(cmd + ["dev", "--port", str(port), "--ip", "127.0.0.1",
                                   "--persist-to", str(work / "state")],
                            cwd=str(work), stdout=log, stderr=subprocess.STDOUT, env=env)
    try:
        for _ in range(60):
            try:
                if req("GET", url + "/health")[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            raise SystemExit("wrangler dev never came up:\n" + (work / "dev.log").read_text()[-2000:])
        print("wrangler dev up on", url)

        # --- the page: static, no data, locked down
        st, h, body = req("GET", url + "/")
        assert st == 200 and "Argus Pocket" in body and "frame-ancestors 'none'" in h["content-security-policy"]
        assert h["cache-control"] == "no-store"
        assert req("GET", url + "/manifest.webmanifest")[0] == 200
        assert req("GET", url + "/icon.svg")[0] == 200
        print("PASS page, manifest, icon")

        # --- auth on every data route
        assert req("GET", url + "/snap")[0] == 403
        assert req("GET", url + "/snap", token="x" * 43)[0] == 403
        assert req("POST", url + "/push", {"v": 1, "ts": 1}, token="wrong")[0] == 403
        assert req("POST", url + "/admin/devices", {"op": "list"}, token="wrong")[0] == 403
        assert req("POST", url + "/push", raw=b"{" + b" " * 40000 + b"}", token=PUSH)[0] == 413
        assert req("POST", url + "/push", {"v": 2, "ts": 1}, token=PUSH)[0] == 400
        assert req("GET", url + "/nope")[0] == 404
        assert req("DELETE", url + "/snap")[0] == 404          # nothing but GET/POST
        print("PASS auth + limits")

        # --- board side, as in the real board (fake telemetry + fake rail)
        hud = Path(HOME) / "hud"
        hud.mkdir(parents=True, exist_ok=True)
        line = "ERROR|ARGUS ROUND|TorrentPi host UNREACHABLE"
        (hud / "activity.log").write_text(line + "\nDONE|VIRGIL ALERT|Check the Pi's power.\n",
                                          encoding="utf-8")
        (hud / "rail_stamps.json").write_text(json.dumps(
            {"book": {line: [time.time() - 60],
                      "DONE|VIRGIL ALERT|Check the Pi's power.": [time.time() - 30]}}),
            encoding="utf-8")
        C.CONFIG_FILE.write_text(json.dumps({
            "board_host": {"name": "TESTBOX", "ip": "203.0.113.3"},
            "machines": {"torrentpi": {"label": "TORRENTPI", "host": "203.0.113.9"}},
            "pocket": {"enabled": True, "url": url}}), encoding="utf-8")
        pocket._write_json(pocket.SECRETS, {"push_token": PUSH})
        lane = types.SimpleNamespace(TITLE="TORRENTPI", COLLECT_KEYS=["pi_alive"])
        pocket.configure(snapshot=lambda: {"torrentpi": {"pi_alive": False, "ip": "203.0.113.9"}},
                         lanes=lambda: {"torrentpi": lane}, active_alarms=lambda: {})
        assert pocket.active()

        r = pocket.pair("Test phone")
        tok = r["link"].split("#t=")[1]
        assert r["link"].startswith(url + "/#t=") and r["qr"].startswith("<svg")
        st, _, body = req("GET", url + "/snap", token=tok)
        assert st == 200 and json.loads(body)["snap"] is None      # paired, no push yet
        print("PASS pair")

        ok, msg = pocket.push_once()
        assert ok, msg
        st, _, body = req("GET", url + "/snap", token=tok)
        s = json.loads(body)["snap"]
        assert st == 200 and s["board"]["name"] == "TESTBOX"
        assert s["tiles"] == [{"id": "torrentpi", "label": "TORRENTPI", "state": "down", "up_s": None}]
        assert s["alarms"][0]["text"] == "TorrentPi host UNREACHABLE" and s["alarms"][0]["sev"] == "error"
        assert s["virgil"]["line"] == "Check the Pi's power."
        assert "203.0.113" not in body
        print("PASS push + read back:", json.dumps(s)[:160], "...")

        # Worker rebuilds the snapshot: extra fields the board might send are dropped
        evil = dict(s, extra="leak", tiles=[dict(s["tiles"][0], host="203.0.113.9", state="pwned")])
        assert req("POST", url + "/push", evil, token=PUSH)[0] == 200
        body = req("GET", url + "/snap", token=tok)[2]
        assert "leak" not in body and "203.0.113.9" not in body and '"state":"off"' in body
        print("PASS worker-side allowlist")

        devs = pocket.devices()
        assert len(devs) == 1 and devs[0]["name"] == "Test phone"
        assert "hash" not in json.dumps(devs) and tok not in json.dumps(devs)
        pocket.revoke(devs[0]["id"])
        assert req("GET", url + "/snap", token=tok)[0] == 403
        print("PASS revoke")

        # cap of 10 devices
        for i in range(10):
            h = hashlib.sha256(f"d{i}".encode()).hexdigest()
            assert req("POST", url + "/admin/devices", {"op": "add", "hash": h, "name": f"d{i}"},
                       token=PUSH)[0] == 200
        h = hashlib.sha256(b"d11").hexdigest()
        assert req("POST", url + "/admin/devices", {"op": "add", "hash": h}, token=PUSH)[0] == 409
        print("PASS device cap")

        assert req("POST", url + "/admin/devices", {"op": "revoke_all"}, token=PUSH)[0] == 200
        # the setup's own self-test against the same relay
        assert pocket_setup.self_test(url, PUSH)
        print("PASS setup self-test")
        print("ALL PASS")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except Exception:
            proc.kill()
        log.close()
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
