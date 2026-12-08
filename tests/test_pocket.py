"""ARGUS POCKET: the outgoing snapshot is an allowlist (no IPs, MACs, users,
serials, market data), tiles come only from machine lanes, alarms group like
the rail, the daily write cap holds, the one-time notice behaves, and the
pairing QR encodes the link. No network: the relay is faked."""
import json
import os
import sys
import tempfile
import time
import types
from pathlib import Path

HOME = tempfile.mkdtemp(prefix="argus-pocket-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import argus_config as C          # noqa: E402
import pocket                     # noqa: E402
import pocket_qr                  # noqa: E402

NOW = 1_765_200_000.0
HUD = Path(HOME) / "hud"
CFG = {
    "board_host": {"name": "TESTBOX", "ip": "203.0.113.7"},
    "machines": {
        "nas": {"label": "NAS", "host": "nas.home.lan", "board_user": "watcher",
                "admin_user": "nasowner", "mac": "AA:BB:CC:DD:EE:FF"},
        "torrentpi": {"label": "TORRENTPI", "host": "198.51.100.20",
                      "board_user": "watcher", "admin_user": "tadmin", "mac": ""},
    },
    "known_ssh_users": {"nas": ["backupbot"]},
    "portfolio": [{"name": "Acme Robotics", "sym": "ACMR", "isin": "US0000000001",
                   "kind": "stock", "shares": 3, "cost": 100}],
}
SECRET_BITS = ["203.0.113.7", "nas.home.lan", "watcher", "nasowner", "tadmin",
               "AA:BB:CC:DD:EE:FF", "198.51.100.20", "backupbot", "ACMR",
               "Acme", "WD-WCC4N1234567", "US0000000001", "€", "ssh-ed25519"]


def lane(title, keys):
    return types.SimpleNamespace(TITLE=title, COLLECT_KEYS=keys)


LANES = {
    "katana": lane("TESTBOX", ["cpu", "ram_pct", "disks"]),
    "nas": lane("NAS", ["nas_alive", "nas_uptime", "nas_drives"]),
    "torrentpi": lane("TORRENTPI", ["pi_alive", "pi_vpn", "pi_qbit"]),
    "lx_garage": lane("GARAGE", ["alive", "uptime_s", "host"]),
    "stock": lane("MARKET", ["stock"]),
    "files": lane("FILES", ["files_jobs"]),
}
SNAP = {
    "ts": NOW,
    "katana": {"cpu": 12, "ram_pct": 40, "disks": [{"pct": 50, "serial": "WD-WCC4N1234567"}]},
    "nas": {"nas_alive": True, "nas_uptime": "up 1 week, 2 days, 3 hours",
            "nas_drives": [{"serial": "WD-WCC4N1234567"}], "nas_ip": "203.0.113.7"},
    "torrentpi": {"pi_alive": False},
    "lx_garage": {"_err": "ssh to 198.51.100.20 failed"},
    "stock": {"stock": [{"sym": "ACMR", "price": 123.4}]},
    "files": {"files_jobs": []},
}
LOG = [
    "WARN|ARGUS ROUND|NAS temp >=55C",
    "ERROR|ARGUS ROUND|TorrentPi host UNREACHABLE",
    "ERROR|ARGUS SENTRY|SSH login from 198.51.100.99 as nasowner on nas.home.lan",
    "WARN|ARGUS ROUND|Old alarm from two days ago",
    "DONE|ARGUS ROUND|CLEARED: NAS temp >=55C",
    "WARN|ARGUS ROUND|NAS drive WD-WCC4N1234567 reallocated sectors",
    "INFO|VIRGIL|chat reply about ACMR shares, keep this private",
    "DONE|VIRGIL ALERT|TorrentPi is unreachable; check its power and the switch port.",
    "DONE|KO-FI|Tip 5 EUR from someone",
]
STAMPS = {
    LOG[0]: [NOW - 3600], LOG[1]: [NOW - 600], LOG[2]: [NOW - 300],
    LOG[3]: [NOW - 2 * 86400], LOG[4]: [NOW - 1800], LOG[5]: [NOW - 200],
    LOG[6]: [NOW - 100], LOG[7]: [NOW - 500], LOG[8]: [NOW - 50],
}
ACKS = {"crit|TorrentPi host UNREACHABLE": NOW - 500}


def setup_module(_=None):
    HUD.mkdir(parents=True, exist_ok=True)
    (HUD / "activity.log").write_text("\n".join(LOG) + "\n", encoding="utf-8")
    (HUD / "rail_stamps.json").write_text(json.dumps({"v": 1, "book": STAMPS}), encoding="utf-8")
    (HUD / "rail_state.json").write_text(json.dumps({"acks": ACKS}), encoding="utf-8")
    C.CONFIG_FILE.write_text(json.dumps(CFG), encoding="utf-8")
    pocket._CFG["boot"] = NOW - 7200


def snap():
    return pocket.build(snap=SNAP, lanes=LANES, warn={"nas": "warn"}, now=NOW, hud=HUD, cfg=CFG)


def test_nothing_secret_leaves():
    out = json.dumps(snap(), ensure_ascii=False)
    for bit in SECRET_BITS:
        assert bit.lower() not in out.lower(), bit
    for word in ("price", "stock", "shares", "MARKET", "FILES", "KO-FI"):
        assert word.lower() not in out.lower(), word


def test_tiles_are_machines_only():
    t = {x["id"]: x for x in snap()["tiles"]}
    assert set(t) == {"katana", "nas", "torrentpi", "lx_garage"}
    assert t["nas"]["state"] == "warn"                 # active rulebook alarm
    assert t["nas"]["up_s"] == 7 * 86400 + 2 * 86400 + 3 * 3600
    assert t["torrentpi"]["state"] == "down" and t["torrentpi"]["up_s"] is None
    assert t["lx_garage"]["state"] == "err"
    assert t["katana"]["state"] == "ok"
    assert set(t["nas"]) == {"id", "label", "state", "up_s"}


def test_alarms_group_like_the_rail():
    a = snap()["alarms"]
    texts = [x["text"] for x in a]
    assert "Old alarm from two days ago" not in texts          # 24 h window
    temp = next(x for x in a if x["text"] == "NAS temp >=55C")
    assert temp["cleared"] and temp["sev"] == "warn"
    pi = next(x for x in a if "UNREACHABLE" in x["text"])
    assert pi["acked"] and pi["sev"] == "error"
    sentry = next(x for x in a if x["text"].startswith("SSH login"))
    assert "[ip]" in sentry["text"] and "[redacted]" in sentry["text"]
    drive = next(x for x in a if "reallocated" in x["text"])
    assert "[serial]" in drive["text"]
    assert not a[0]["cleared"] and not a[0]["acked"]           # open alarms first


def test_virgil_is_the_alarm_take_not_chat():
    v = snap()["virgil"]
    assert v["line"].startswith("TorrentPi is unreachable") and v["at"] == int(NOW - 500)


def test_board_block():
    b = snap()["board"]
    assert b["name"] == "TESTBOX" and b["up_s"] == 7200


def test_scrubber():
    terms = pocket.deny_terms(CFG)
    s = pocket.scrub
    assert s("fe80::1ff:fe23:4567:890a down", terms=terms) == "[ip] down"
    assert s("mac 00-11-22-33-44-55", terms=terms) == "mac [mac]"
    assert s(r"log at C:\Users\someone\x.txt", terms=terms) == r"log at C:\Users\[user]\x.txt"
    assert s("mail bob@example.org", terms=terms) == "mail [user@host]"
    assert s("token deadbeefcafe0123 seen", terms=terms) == "token [id] seen"
    assert s("NAS temp >=55C at 19:08", terms=terms) == "NAS temp >=55C at 19:08"
    assert s("Portfolio up 3%", terms=terms) is None
    assert s("ACMR dropped", terms=terms) is None
    assert s("x" * 300, 50, terms=terms).endswith("…")
    assert s("  ", terms=terms) is None


def test_signature_changes_with_alarms():
    a = snap()
    b = json.loads(json.dumps(a))
    b["alarms"][0]["acked"] = True
    assert pocket.signature(a) != pocket.signature(b)


def test_budget_cap():
    pocket.BUDGET.parent.mkdir(parents=True, exist_ok=True)
    pocket._write_json(pocket.BUDGET, {"day": time.strftime("%Y-%m-%d"),
                                       "writes": pocket.DAILY_CAP})
    pocket._write_json(pocket.SECRETS, {"push_token": "x" * 43})
    C.edit(lambda c: c.update(pocket={"enabled": True, "url": "https://t.example.workers.dev"}))
    calls = []
    real = pocket._call
    pocket._call = lambda *a, **k: calls.append(a) or {"ok": True}
    try:
        ok, msg = pocket.push_once()
        assert not ok and "cap" in msg and not calls
        pocket._write_json(pocket.BUDGET, {"day": "2000-01-01", "writes": 999})
        assert pocket.budget_left() == pocket.DAILY_CAP          # new day resets
    finally:
        pocket._call = real
        pocket.BUDGET.unlink()


def test_interval_floor_and_off_by_default():
    C.edit(lambda c: c.update(pocket={"interval_s": 5}))
    assert pocket.settings()["interval_s"] == pocket.MIN_INTERVAL
    assert not pocket.settings()["enabled"]
    C.edit(lambda c: c.pop("pocket", None))
    assert pocket.settings()["interval_s"] == pocket.DEFAULT_INTERVAL
    assert not pocket.active()


def test_notice():
    pocket.SECRETS.unlink(missing_ok=True)
    pocket._CFG["snapshot"] = lambda: {}
    pocket._CFG["lanes"] = lambda: {}
    assert not pocket.notice_due(NOW)                  # no machine tile yet
    pocket._CFG["snapshot"] = lambda: SNAP
    pocket._CFG["lanes"] = lambda: LANES
    assert pocket.notice_due(NOW)
    pocket.notice_choice("later", NOW)
    assert not pocket.notice_due(NOW + 3600)
    assert pocket.notice_due(NOW + pocket.LATER_S + 1)
    pocket.notice_choice("never", NOW)
    assert not pocket.notice_due(NOW + 10 * pocket.LATER_S)


def test_api_methods_are_lock_gated():
    import lock_screen
    names = [n for n in dir(pocket.PocketApi) if not n.startswith("_")]
    assert names and not set(names) & lock_screen.OPEN


def test_pair_sends_only_a_hash():
    pocket._write_json(pocket.SECRETS, {"push_token": "x" * 43})
    C.edit(lambda c: c.update(pocket={"enabled": True, "url": "https://t.example.workers.dev"}))
    sent = []
    real = pocket._call
    pocket._call = lambda path, body, **k: sent.append(body) or {"ok": True, "devices": []}
    try:
        r = pocket.pair("Pixel <script>")
    finally:
        pocket._call = real
    tok = r["link"].split("#t=")[1]
    assert sent[0]["op"] == "add" and sent[0]["name"] == "Pixel script"
    assert tok not in json.dumps(sent) and len(sent[0]["hash"]) == 64
    assert r["qr"].startswith("<svg")


def test_qr_decodes():
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("SKIP qr decode (needs opencv-python + numpy)")
        return
    link = "https://argus-pocket.someone.workers.dev/#t=" + "Ab_-" * 11
    m = pocket_qr.matrix(link)
    q, s = 4, 6
    img = np.full(((len(m) + 2 * q) * s,) * 2, 255, np.uint8)
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v:
                img[(y + q) * s:(y + q + 1) * s, (x + q) * s:(x + q + 1) * s] = 0
    assert cv2.QRCodeDetector().detectAndDecode(img)[0] == link


if __name__ == "__main__":
    setup_module()
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
