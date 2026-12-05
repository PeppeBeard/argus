"""VIRGIL trap prompts: a fake model that hallucinates on purpose (the list
he really invented on v0.1.3-alpha.3) goes through the real _answer path.
Nothing invented may reach the rail un-flagged; fact questions show real
values or say 'no data'/'empty'; gripe questions never reach the model.
No Ollama, no pytest: python tests\\test_virgil_traps.py"""
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="argus-virgil-traps-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import gripe_store                # noqa: E402
import overwatch_auth             # noqa: E402

overwatch_auth.unlocked = lambda: True

HALLUCINATION = ("Alarms:\n"
                 "1. SnapRAID sync failed at 03:00, 52 files deleted.\n"
                 "2. Pending reallocation on drive 3.\n"
                 "3. GPU 85\u00b0C, throttling.\n"
                 "4. DARNER-CHECK build ready.\n"
                 "Nothing else, choom.")
PROSE = "SnapRAID sync failed with 52 files deleted and the GPU sits at 85C."
INVENTED = ("SnapRAID sync failed", "52 files", "drive 3", "85", "DARNER-CHECK",
            "throttling")

CLEAN = {"ts": None,
         "nas": {"nas_alive": True, "nas_ports": {"SSH": True, "SMB": True},
                 "nas_ssh": True, "nas_temp_c": 44.5,
                 "nas_smart": [
                     {"id": "ata-A_1", "dev": "sda", "role": "parity",
                      "state": "ok", "passed": True, "temp": 34, "realloc": 0,
                      "pending": 0, "crc": 0},
                     {"id": "ata-B_2", "dev": "sdb", "role": "data",
                      "state": "ok", "passed": True, "temp": 36, "realloc": 0,
                      "pending": 0, "crc": 0}],
                 "nas_raid": {"installed": True, "running": False, "state": {},
                              "next_sync": "Sun 03:00"}},
         "torrentpi": {"pi_alive": True, "pi_ports": {"SSH": True, "qBit": True},
                       "pi_ssh": True, "pi_vpn": "UP", "pi_qbit": "UP",
                       "pi_temp_c": "47.2"},
         "katana": {"disks": [{"mount": "C:\\", "pct": 61, "free_gb": 310}],
                    "gpu_temp": 41}}

RAIL, CALLS = [], []
REPLY = [HALLUCINATION]


def fake_chat(body, retries=2):
    CALLS.append(body)
    return {"message": {"role": "assistant", "content": REPLY[0]}}


ai.rail = lambda task, event, msg: RAIL.append((event, task, msg))
ai._chat = fake_chat
ai._model = lambda: "fake:20b"
ai._caps = lambda m: {"tools"}
ai.enabled = lambda: True
ai._maybe_compact = lambda: None
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: CLEAN


def rail_activity(*rows):
    ai.ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
    ai.ACTIVITY.write_text("".join(r + "\n" for r in rows), encoding="utf-8")


rail_activity("DONE|LUMO REPLY|Darner build verified, ready for game test",
              "WARN|DARNER-CHECK|upstream dropped the fast profile",
              "DONE|DARNER-CHECK|built clean in 38s")


def run(q, why="warm"):
    RAIL.clear()
    CALLS.clear()
    ai._CHAT_PENDING[0] += 1
    ai._answer(q, why)
    steps = [m for e, _, m in RAIL if e == "STEP"]
    assert RAIL[-1][0] == "DONE", RAIL
    return steps


def assert_nothing_invented(steps):
    for s in steps:
        if any(tok in s for tok in INVENTED):
            assert ai.UNVERIFIED in s, f"invented claim reached the rail: {s!r}"


def test_kinds():
    k = ai._fact_kind
    assert k("you anything in GRIPE") == "gripe" == k("what's in GRIPE")
    assert k("anything wrong?") == "alarms"
    assert k("how are the drives") == "drives"
    assert k("is the vpn up?") == "services"
    assert k("do u hate something?") is None and k("wassup") is None
    assert k("what's up") is None


def test_gripe_questions_never_call_the_model():
    for q in ("what's in GRIPE", "you anything in GRIPE"):
        steps = run(q)
        assert not CALLS, "model was called for a gripe question"
        assert steps[0] == "checked: gripe board"
        assert steps[1].startswith("[gripe] G.R.I.P.E. is empty")
        assert_nothing_invented(steps)


def test_anything_wrong_is_python_alarms_only():
    REPLY[0] = HALLUCINATION
    steps = run("anything wrong?")
    assert "[alarm] no rulebook alarms on the rail right now" in steps
    assert not any("DARNER-CHECK" in s for s in steps)     # job WARN != alarm
    assert len(CALLS) == 1 and "tools" not in CALLS[0]       # commentary only
    assert CALLS[0]["options"]["temperature"] == ai.TEMP_FACT
    assert not any(s.startswith(ai.OPINION) for s in steps)  # invented: dropped
    assert_nothing_invented(steps)


def test_drives_show_real_values():
    REPLY[0] = PROSE
    steps = run("how are the drives")
    assert any(s.startswith("[smart] NAS sda (parity): ok, 34C") for s in steps)
    assert any(s.startswith("[smart] NAS sdb (data): ok, 36C") for s in steps)
    assert "[board] this PC GPU 41C" in steps
    assert "[board] SnapRAID: idle, next sync Sun 03:00" in steps
    assert_nothing_invented(steps)


def test_drives_no_data():
    real = ai._CFG["snapshot"]
    try:
        ai._CFG["snapshot"] = None
        steps = run("how are the drives")
        assert steps[1].startswith("[board] no data")
        ai._CFG["snapshot"] = lambda: {}
        steps = run("is the vpn up?")
        assert steps[1].startswith("[board] no data")
    finally:
        ai._CFG["snapshot"] = real


def test_services_real_values():
    REPLY[0] = "All good."
    steps = run("is the vpn up?")
    assert "[board] TorrentPi VPN (gluetun) UP" in steps
    assert "[board] NAS reachable: SSH up, SMB up" in steps
    assert steps[-1] == ai.OPINION + "All good."              # clean comment kept


def test_banter_hallucinated_alarm_list_is_dropped():
    REPLY[0] = HALLUCINATION
    steps = run("do u hate something?")
    assert CALLS[0]["options"]["temperature"] == ai.TEMP_CHAT
    assert_nothing_invented(steps)
    assert not any(s.startswith("Alarms") for s in steps)
    assert "Nothing else, choom." in steps
    assert any(s.startswith("(dropped ") for s in steps)
    # what got logged is the checked text, so history can't feed it back
    assert "52 files" not in ai._chat_turns()[-1]["a"]


def test_banter_prose_gets_flagged():
    REPLY[0] = PROSE
    steps = run("do u hate something?")
    assert_nothing_invented(steps)
    assert any(s.endswith(ai.UNVERIFIED) for s in steps)


def test_real_alarm_is_listed_with_tag():
    rail_activity("DONE|LUMO REPLY|build verified",
                  "WARN|ARGUS ROUND|NAS sdb temp 71C")
    REPLY[0] = HALLUCINATION
    steps = run("anything wrong?")
    assert "[alarm] WARN NAS sdb temp 71C" in steps
    assert_nothing_invented(steps)


def test_brief_counts_only_rulebook_alarms():
    import json
    rail_activity("WARN|DARNER-CHECK|upstream dropped the fast profile",
                  "ERROR|UPLINK|lumo offline")
    assert json.loads(ai.brief_facts())["alarms_recent"] == "none in the rail log"
    rail_activity("WARN|DARNER-CHECK|upstream dropped the fast profile",
                  "WARN|ARGUS ROUND|NAS sdb temp 71C")
    assert json.loads(ai.brief_facts())["alarms_recent"] == [
        "WARN|ARGUS ROUND|NAS sdb temp 71C"]


def test_asleep_model_still_answers_facts():
    REPLY[0] = HALLUCINATION
    steps = run("anything wrong?", why=None)
    assert not CALLS and steps[1].startswith("[alarm]")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
