"""VRAM manners: background work never keeps gpt-oss resident. A fake Ollama
records every /api/chat and /api/generate body. Self-check and the butler
sweeps make zero chat calls on a cold model; a cold round loads, answers and
unloads (keep_alive "0"); a warm round holds 30 s; the owner's question keeps
the 5 min. python tests\\test_virgil_keepalive.py"""
import inspect
import os
import re
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="argus-virgil-keep-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402
import virgil_butler as vb        # noqa: E402
import virgil_selfcheck as sc     # noqa: E402

M = "gpt-oss:20b"
overwatch_auth.unlocked = lambda: True
ai.rail = lambda *a, **k: None
ai._maybe_compact = lambda: None
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: {}
VC = dict(ai.VCFG_DEFAULT, enabled=True, model=M, device="auto")
ai._vcfg = lambda: dict(VC)
ai._gpu = lambda: None
sc._popen = lambda *a, **k: None
sc._sleep = lambda s: None

OL = {"loaded": False, "chat": [], "gen": [], "tool_first": False}


def fake_api(path, body=None, timeout=5):
    if path == "/api/ps":
        return {"models": [{"name": M, "model": M, "size": 1, "size_vram": 1}]
                if OL["loaded"] else []}
    if path == "/api/tags":
        return {"models": [{"name": M, "model": M, "size": 13 * 2**30}]}
    if path == "/api/show":
        return {"capabilities": ["completion", "tools", "thinking"]}
    if path == "/api/version":
        return {"version": "0.0.0-test"}
    if path == "/api/generate":
        OL["gen"].append(dict(body or {}))
        if str((body or {}).get("keep_alive")) == "0":
            OL["loaded"] = False
        return {"done": True}
    if path == "/api/chat":
        OL["chat"].append(dict(body))
        OL["loaded"] = str(body.get("keep_alive")) != "0"
        if OL["tool_first"]:
            OL["tool_first"] = False
            return {"message": {"role": "assistant", "content": "",
                                "tool_calls": [{"function": {"name": "board_status",
                                                             "arguments": {}}}]}}
        asked = body["messages"][1]["content"] if len(body["messages"]) > 1 else ""
        text = ("TAKE: a fan.\nDO: check it." if "TAKE:" in asked
                else "GREEN: all quiet, sir.")
        return {"message": {"role": "assistant", "content": text}}
    return {}


ai._api = fake_api


def reset(loaded):
    OL.update(loaded=loaded, chat=[], gen=[], tool_first=False)


def keeps():
    return [str(b.get("keep_alive")) for b in OL["chat"]]


def round_like_the_loop():
    """Exactly what _report_loop does for a round."""
    ok, why = ai._preflight(background=True)
    assert ok, why
    with ai._GEN:
        return why, ai._run(why, ai.round_report, bg=True)


def test_selfcheck_and_sweeps_never_touch_a_cold_model():
    reset(False)
    res = sc.run(ai)
    assert any("banter check skipped" in l for l in res["lines"]), res["lines"]
    vb.sweep(ai)
    vb.auto_close(ai)
    assert OL["chat"] == [] and OL["gen"] == []
    assert OL["loaded"] is False


def test_cold_round_loads_and_unloads():
    reset(False)
    why, (ev, line) = round_like_the_loop()
    assert why == "cold" and line.startswith("GREEN")
    assert keeps() == ["0"] and OL["loaded"] is False


def test_warm_round_holds_only_30s():
    reset(True)
    why, _ = round_like_the_loop()
    assert why == "warm" and keeps() == ["30s"]


def test_warm_selfcheck_banter_uses_30s():
    reset(True)
    res = sc.run(ai)
    assert any("banter check: model answered" in l for l in res["lines"]), res["lines"]
    assert keeps() == ["30s"]


def test_cold_take_tool_loop_unloads_once_at_the_end():
    reset(False)
    OL["tool_first"] = True
    ok, why = ai._preflight(background=True)
    with ai._GEN:
        line, do = ai._run(why, ai.take, "WARN", "NAS temp >=55C", bg=True)
    assert line == "a fan." and do == "check it."
    assert keeps() == ["30s", "30s"]                 # no reload between rounds
    assert [str(g.get("keep_alive")) for g in OL["gen"]] == ["0"]
    assert OL["loaded"] is False


def test_cold_brief_unloads():
    reset(False)
    with ai._GEN:
        ai._run("cold", ai.morning_brief, bg=True)
    assert keeps() == ["0"]


def test_owner_question_keeps_five_minutes():
    reset(False)
    ai._CHAT_PENDING[0] += 1
    ai._answer("do you like pineapple on pizza", "cold")
    assert keeps() and set(keeps()) == {ai.KEEP_ALIVE} == {"5m"}
    assert OL["gen"] == [] and OL["loaded"] is True
    assert ai._SCHED["keep"] == "5m"                 # reset after background runs too


def test_every_background_run_is_marked():
    src = inspect.getsource(ai)
    for fn in ("compact", "take", "morning_brief", "round_report"):
        calls = re.findall(r"_run\(why, " + fn + r"\b[^\n]*", src)
        assert calls, fn
        assert all("bg=True" in c for c in calls), (fn, calls)
    assert "bg=True" in inspect.getsource(sc.check_banter)
    assert "/api/chat" not in inspect.getsource(sc).replace(
        inspect.getsource(sc.check_banter), "")
    assert "_api(\"/api/chat\"" not in inspect.getsource(vb)
    assert "-1" not in str(ai.KEEP_ALIVE) and ai.KEEP_BG_COLD == "0"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
