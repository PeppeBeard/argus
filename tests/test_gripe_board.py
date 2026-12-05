"""G.R.I.P.E. board: items only from real alarms or the owner's /gripe, same
alarm bumps instead of piling up, DONE/NAH/REOPEN/CLEAR, locked board shows
and does nothing, to-dos never leak into VIRGIL's board_status."""
import json
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="argus-gripe-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import gripe_lane                   # noqa: E402
import gripe_store                  # noqa: E402
import overwatch_auth             # noqa: E402

overwatch_auth.unlocked = lambda: True
ai.rail = lambda *a, **k: None


def test_private_file():
    assert str(gripe_store.FILE).startswith(HOME)


def test_alarm_adds_and_same_alarm_bumps():
    a = gripe_store.add_alarm("WARN", "NAS sdb temp 71C", "Check the NAS fan")
    b = gripe_store.add_alarm("ERROR", "NAS sdb temp 74C", None)
    assert a["id"] == b["id"] and b["seen"] == 2 and b["sev"] == "ERROR"
    assert b["text"] == "Check the NAS fan"           # fallback didn't clobber
    assert b["why"] == "NAS sdb temp 74C"
    c = gripe_store.add_alarm("WARN", "TorrentPi VPN down", None)
    assert c["text"].startswith("look into it:") and c["id"] != a["id"]


def test_owner_gripe_via_virgil_chat():
    ok, why = ai.send("/gripe buy a backup disk")
    assert ok and "G.R.I.P.E." in why
    assert not ai.command("/gripe")[0]
    assert any(i["src"] == "owner" and i["text"] == "buy a backup disk"
               for i in gripe_store.items())


def test_lane_collect_and_buttons():
    d = gripe_lane.collect({})
    its = d["gripe_items"]
    assert not d["gripe_locked"] and its[0]["sev"] == "ERROR"   # worst first
    iid = its[0]["id"]
    assert gripe_lane.command(json.dumps({"op": "done", "id": iid}))["ok"]
    d = gripe_lane.collect({})
    assert d["gripe_items"][-1]["id"] == iid and d["gripe_items"][-1]["state"] == "done"
    assert gripe_lane.command(json.dumps({"op": "reopen", "id": iid}))["ok"]
    assert gripe_lane.command(json.dumps({"op": "dismiss", "id": iid}))["ok"]
    assert not gripe_lane.command(json.dumps({"op": "rm -rf", "id": iid}))["ok"]
    assert not gripe_lane.command("not json")["ok"]
    assert not gripe_lane.command(json.dumps({"op": "done", "id": "nope"}))["ok"]
    r = gripe_lane.command(json.dumps({"op": "clear"}))
    assert r["ok"] and r["msg"] == "cleared 1"
    assert all(i["state"] == "open" for i in gripe_store.items())


def test_locked_board():
    overwatch_auth.unlocked = lambda: False
    try:
        assert gripe_lane.collect({}) == {"gripe_items": [], "gripe_locked": True}
        assert not gripe_lane.command(json.dumps({"op": "clear"}))["ok"]
    finally:
        overwatch_auth.unlocked = lambda: True


def test_take_parses_do_and_feeds_the_board():
    ai.ask = lambda q, **k: ("TAKE: sdb CRC count jumped, likely cable.\n"
                             "DO: Reseat the SATA cable on sdb", [])
    line, do = ai.take("WARN", "NAS sdb CRC 12")
    assert line.startswith("sdb CRC") and do == "Reseat the SATA cable on sdb"
    ai._gripe("WARN", "NAS sdb CRC 12", do)
    assert any(i["text"] == "Reseat the SATA cable on sdb"
               and i["why"] == "NAS sdb CRC 12" for i in gripe_store.items())
    ai.ask = lambda q, **k: ("plain answer with no labels", [])
    assert ai.take("WARN", "x") == ("plain answer with no labels", None)


def test_todos_are_not_board_state():
    ai._CFG["snapshot"] = lambda: {"ts": 1, "nas": {"temp": 40},
                                   "gripe": gripe_lane.collect({})}
    out = ai.t_board_status()
    assert "nas" in out and "gripe" not in out and "backup disk" not in out
    assert "not fleet state" in ai.t_board_status("gripe")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
