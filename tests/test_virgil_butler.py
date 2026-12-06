"""The ARGUS butler: persona (C1), approve-to-act proposals (C2) and
G.R.I.P.E. auto-close (C3). No ssh, no board: subprocess and the rail are
fakes. python tests\\test_virgil_butler.py"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time

HOME = tempfile.mkdtemp(prefix="argus-virgil-butler-")
os.environ["ARGUS_HOME"] = HOME
with open(os.path.join(HOME, "config.json"), "w", encoding="utf-8") as f:
    json.dump({"machines": {
        "torrentpi": {"label": "TORRENTPI", "host": "pi.example.invalid",
                      "board_user": "argus", "wol": False, "mac": ""},
        "nas": {"label": "NAS", "host": "nas.example.invalid",
                "board_user": "argus", "wol": True, "mac": "AA:BB:CC:DD:EE:FF"}}}, f)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import gripe_store                # noqa: E402
import overwatch_auth             # noqa: E402
import torrentpi_lane             # noqa: E402
import virgil_butler as vb        # noqa: E402

overwatch_auth.unlocked = lambda: True
RAIL = []
ai.rail = lambda task, event, msg: RAIL.append((event, task, msg))
SNAP = [{}]
ai._CFG["snapshot"] = lambda: SNAP[0]
ai._CFG["console"] = None
LEAK = "qBit UP but VPN DOWN (tunnel leak)"


def ask_lines(ev=None):
    return [m for e, t, m in RAIL if t == vb.RAIL_ASK and (ev is None or e == ev)]


def reset():
    RAIL.clear()
    if vb.FILE.exists():
        vb.FILE.unlink()


# ------------------------------------------------------------------ C1 ---
def test_butler_persona_keeps_every_rule():
    p = ai.PERSONA
    assert "ARGUS butler" in p and "calm, dry, polite English butler" in p
    assert "choom" not in p.lower() and "street tech" not in p
    assert "GROUNDING:" in p and ai.HARD_RULE in p and "MONEY:" in p
    assert "never guess numbers" in p and "READ-ONLY" in p
    assert "Nothing requires your attention, sir" in ai._facts_gripe()[0]


# ------------------------------------------------------ C2: lane command ---
def test_torrentpi_stop_qbit_runs_the_exact_sudo_line():
    calls = []

    class R:
        returncode, stdout, stderr = 0, "qbittorrent\n", ""

    real = subprocess.run
    subprocess.run = lambda args, **k: (calls.append(list(args)) or R())
    try:
        r = torrentpi_lane.command(json.dumps({"op": "stop_qbit"}))
        assert r["ok"] and r["msg"] == "qBittorrent stopped"
        assert calls[-1][-1] == "sudo -n /usr/bin/docker stop qbittorrent"
        assert calls[-1][-2] == "argus@pi.example.invalid"
        n = len(calls)
        for bad in ('{"op": "start_qbit"}', '{"op": "stop_qbit; reboot"}',
                    "docker stop qbittorrent", '{"op": "reboot"}'):
            assert not torrentpi_lane.command(bad)["ok"]
        assert len(calls) == n                       # nothing else reached ssh
        R.stdout, R.stderr = "", "sudo: a password is required"
        r = torrentpi_lane.command('{"op": "stop_qbit"}')
        assert not r["ok"] and r["refused"]
    finally:
        subprocess.run = real
    assert torrentpi_lane.COMMANDS == {"stop_qbit": vb.QBIT_STOP}


# --------------------------------------------------------- C2: proposals ---
def test_leak_proposes_stop_qbit_once_per_target():
    reset()
    p = vb.propose(ai, "ERROR", LEAK, "VPN tunnel down while qBit is up.")
    assert p["act"] == "stop_qbit" and p["target"] == "torrentpi"
    t = ask_lines("TASK")[-1]
    assert t.startswith(f"id={p['id']} act=stop_qbit target=torrentpi :: ")
    assert f"evidence: {LEAK}" in t
    assert vb.propose(ai, "ERROR", LEAK) is None          # one open per target
    assert vb.propose(ai, "WARN", "NAS temp >=55C") is None   # ERROR only


def test_approve_posts_go_with_the_whitelisted_call_then_done():
    reset()
    p = vb.propose(ai, "ERROR", LEAK)
    ok, why = ai.send(f"/butler {p['id']} approve")
    assert ok, why
    assert ask_lines("STEP")[-1] == f"id={p['id']} go call=lane_cmd:torrentpi:stop_qbit"
    assert not ai.command(f"/butler {p['id']} approve")[0]       # once only
    ok, _ = ai.command(f"/butler {p['id']} done ok qBittorrent stopped")
    assert ok and ask_lines("DONE")[-1] == f"id={p['id']} done: qBittorrent stopped"
    assert vb.proposals()[0]["state"] == "done"


def test_locked_board_refuses():
    reset()
    p = vb.propose(ai, "ERROR", LEAK)
    overwatch_auth.unlocked = lambda: False
    try:
        ok, why = ai.send(f"/butler {p['id']} approve")
        assert not ok and "locked" in why
        assert not ask_lines("STEP") and vb.proposals()[0]["state"] == "open"
    finally:
        overwatch_auth.unlocked = lambda: True


def test_expired_proposal_refuses():
    reset()
    p = vb.propose(ai, "ERROR", LEAK, now=time.time() - 31 * 60)
    ok, why = ai.command(f"/butler {p['id']} approve")
    assert not ok and "expired" in why and not ask_lines("STEP")
    assert vb.proposals()[0]["state"] == "expired"
    reset()
    vb.propose(ai, "ERROR", LEAK, now=time.time() - 31 * 60)
    assert vb.sweep(ai) == 1 and "expired" in ask_lines("DONE")[-1]


def test_nah_clears():
    reset()
    p = vb.propose(ai, "ERROR", LEAK)
    assert ai.command(f"/butler {p['id']} nah")[0]
    assert ask_lines("DONE")[-1] == f"id={p['id']} declined"
    assert vb.propose(ai, "ERROR", LEAK) is not None          # target is free again


def test_no_proposal_for_a_disabled_action():
    reset()
    assert vb.disabled_reason("restart_container", "torrentpi")
    assert "Wake-on-LAN" in vb.disabled_reason("wol", "torrentpi")   # wol off
    p = vb.propose(ai, "ERROR", "TorrentPi host UNREACHABLE")
    assert p["act"] == "recheck" and p["act"] != "wol"
    real = vb._lane_commands
    vb._lane_commands = lambda: {}                   # lane lost its whitelist
    try:
        reset()
        assert vb.propose(ai, "ERROR", LEAK)["act"] == "reboot"
    finally:
        vb._lane_commands = real
    assert all(p["act"] != "restart_container" for p in vb.proposals())
    assert any("[disabled:" in l for l in vb.menu_lines())


def test_nas_wol_uses_the_board_wake_path():
    reset()
    p = vb.propose(ai, "ERROR", "NAS host UNREACHABLE")
    assert p["act"] == "wol" and p["target"] == "nas"
    ai.command(f"/butler {p['id']} approve")
    assert ask_lines("STEP")[-1].endswith("go call=lane_action:nas:start")


def test_recheck_runs_the_rule_on_live_data():
    reset()
    SNAP[0] = {"torrentpi": {"pi_alive": True}}
    p = vb.propose(ai, "ERROR", "TorrentPi host UNREACHABLE")
    ok, res = ai.command(f"/butler {p['id']} approve")
    assert ok and res.startswith("clear now: TorrentPi host UNREACHABLE")
    assert not ask_lines("STEP")                     # nothing for the board to run
    SNAP[0] = {}


def test_unknown_alarm_gets_no_proposal():
    reset()
    assert vb.propose(ai, "ERROR", "Something nobody wrote a rule for") is None


# ---------------------------------------------------------- C3: auto-close --
def _age(item_id, minutes):
    its = gripe_store._load()
    for i in its:
        if i["id"] == item_id:
            i["last"] = (datetime.datetime.now()
                         - datetime.timedelta(minutes=minutes)).isoformat(timespec="seconds")
    gripe_store._save(its)


def _state(item_id):
    return next(i for i in gripe_store.items() if i["id"] == item_id)


def test_auto_close_needs_quiet_and_a_passing_rule():
    hot = gripe_store.add_alarm("WARN", "NAS temp >=55C", "Check the NAS fan")
    _age(hot["id"], 10)
    SNAP[0] = {"nas": {"nas_temp_c": 40}}
    assert vb.auto_close(ai) == []                   # fired 10 min ago: too soon
    _age(hot["id"], 70)
    SNAP[0] = {"nas": {"nas_temp_c": 61}}
    assert vb.auto_close(ai) == []                   # quiet, but still hot
    SNAP[0] = {}
    assert vb.auto_close(ai) == []                   # can't verify: stays open
    SNAP[0] = {"nas": {"nas_temp_c": 40}}
    assert vb.auto_close(ai) == [hot["id"]]
    it = _state(hot["id"])
    assert it["state"] == "done"
    assert it["resolved"].startswith("resolved: NAS temp >=55C check passes")


def test_auto_close_quiet_rule_and_never_owner_or_self():
    odd = gripe_store.add_alarm("WARN", "Some alarm without a rule", None)
    mine = gripe_store.add_owner("buy a backup disk")
    me = gripe_store.add_self("rail-stale", "check the rail", "log is old")
    for i in (odd, mine, me):
        _age(i["id"], 120)
    SNAP[0] = {}
    closed = vb.auto_close(ai)
    assert closed == [odd["id"]]
    assert "resolved_by quiet" in _state(odd["id"])["resolved"]
    assert _state(mine["id"])["state"] == "open" and _state(me["id"])["state"] == "open"
    assert not gripe_store.resolve(mine["id"], "x")        # store refuses too


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
