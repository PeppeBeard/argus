"""VIRGIL self-check: finds faults, fixes only from the whitelist, files the
rest on G.R.I.P.E. as [self]. Fakes everywhere: no Ollama, no GPU, no
processes. python tests\\test_virgil_selfcheck.py"""
import os
import subprocess
import sys
import tempfile
import time
import types

HOME = tempfile.mkdtemp(prefix="argus-virgil-selfcheck-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import gripe_store                # noqa: E402
import overwatch_auth             # noqa: E402
import virgil_host                # noqa: E402
import virgil_selfcheck as sc     # noqa: E402

overwatch_auth.unlocked = lambda: True
ai.rail = lambda *a, **k: None
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: {}
VCFG = {"enabled": True, "model": "gpt-oss:20b", "device": "auto",
        "ollama_url": "http://127.0.0.1:11434", "learn": True}
ai._vcfg = lambda: dict(VCFG)
ai.enabled = lambda: True
ai._preflight = lambda background=False: (False, "test: not warm")
ai._api = lambda path, body=None, timeout=5: {"models": []}
ai._gpu = lambda: None
FAKE_EXE = r"C:\fake\ollama.exe"
TAGS = {"models": [{"name": "gpt-oss:20b"}, {"name": "qwen3:8b"}]}
OLLAMA_UP = [True]
POPEN = []


def fake_api(path, body=None, url=None, timeout=5):
    if not OLLAMA_UP[0]:
        raise OSError("connection refused")
    return TAGS


sc.vm.api = fake_api
sc.vm.ollama_exe = lambda: FAKE_EXE
sc._sleep = lambda s: None
sc._popen = lambda args, **kw: POPEN.append(list(args))


class FakeHost:
    def __init__(self, can_roll=True):
        self.good, self.rolled, self.can = 0, [], can_roll

    def mark_good(self):
        self.good += 1
        return True

    def rollback(self, reason=""):
        self.rolled.append(reason)
        return self.can


HOST = [None]
ai._host = lambda: HOST[0]


def fresh_log():
    ai.ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
    ai.ACTIVITY.write_text("DONE|VIRGIL ROUND|GREEN\n", encoding="utf-8")


def self_items():
    return {i["key"]: i for i in gripe_store.items()
            if i.get("src") == "self" and i["state"] == "open"}


def test_clean_run_marks_good():
    fresh_log()
    HOST[0] = FakeHost()
    res = sc.run(ai)
    assert res["ok"] and res["trap_ok"], res["lines"]
    assert HOST[0].good == 1 and not self_items()


def test_stale_log_files_a_self_gripe():
    fresh_log()
    old = time.time() - 3 * 3600
    os.utime(ai.ACTIVITY, (old, old))
    res = sc.run(ai)
    assert "rail-stale" in res["problems"]
    it = self_items()["self:rail-stale"]
    assert it["sev"] == "WARN" and "3.0h ago" in it["why"]
    sc.run(ai)                                          # same finding: bumps
    assert self_items()["self:rail-stale"]["seen"] == 2
    fresh_log()


def test_corrupt_chat_moved_aside_and_fresh():
    ai.CHATLOG.write_text("not json\n{broken\n", encoding="utf-8")
    res = sc.run(ai)
    assert any("chat log was corrupt" in h for h in res["healed"])
    assert not ai.CHATLOG.exists()
    assert list(ai.CHATLOG.parent.glob("virgil_chat.jsonl.corrupt-*"))
    ai.log_turn("hi", "Good evening.")                 # starts fresh
    assert len(ai._chat_turns()) == 1


def test_one_torn_chat_line_is_fine():
    ai.CHATLOG.write_text('{"q": "a", "a": "b"}\n{"q": "c", "a": "d"}\n{torn',
                          encoding="utf-8")
    res = sc.run(ai)
    assert not res["healed"] and ai.CHATLOG.exists()


def test_market_mismatch_files_a_self_gripe():
    snap = {"stock": {"book": [{"name": "X", "yahoo": "X"}],
                      "quotes": {"X": {"price": 1.0}}}}
    real_snap, real_read = ai._CFG["snapshot"], ai.t_market_read
    ai._CFG["snapshot"] = lambda: snap
    ai.t_market_read = lambda: "no data: the MARKET book is empty"
    try:
        res = sc.run(ai)
        assert "market" in res["problems"]
        assert "1 holding(s)" in self_items()["self:market"]["why"]
        ai.t_market_read = lambda: '{"capital": 1}'
        assert "market" not in sc.run(ai)["problems"]
    finally:
        ai._CFG["snapshot"], ai.t_market_read = real_snap, real_read


def test_failing_trap_rolls_back_on_the_second_fail():
    HOST[0] = FakeHost()
    real = ai._fact_kind
    ai._fact_kind = lambda t: None                       # a broken build
    try:
        r1 = sc.run(ai)
        assert not r1["trap_ok"] and HOST[0].rolled == []
        r2 = sc.run(ai)
        assert HOST[0].rolled == ["trap check failed twice"]
        assert any("rolled back" in h for h in r2["healed"])
        assert ai._SELF["trap_fails"] == 0 and HOST[0].good == 0
        HOST[0] = FakeHost(can_roll=False)               # no last-good copy
        sc.run(ai)
        sc.run(ai)
        assert "self:trap" in self_items()
    finally:
        ai._fact_kind = real


def test_ollama_down_starts_nothing_and_says_so_once():
    """Ollama down: no process at all (the owner quits it on purpose), one
    deduped [self] gripe, VIRGIL stays asleep."""
    def boom(*a, **k):
        raise AssertionError(f"forbidden process call: {a!r}")
    saved = (subprocess.Popen, subprocess.run, subprocess.call,
             subprocess.check_output, os.system)
    subprocess.Popen = subprocess.run = subprocess.call = boom
    subprocess.check_output = os.system = boom
    POPEN.clear()
    OLLAMA_UP[0] = False
    try:
        res = sc.run(ai)
        assert POPEN == [] and res["healed"] == []
        assert "ollama-down" in res["problems"]
        assert any("Ollama isn't running. VIRGIL is asleep until you start it"
                   in l for l in res["lines"]), res["lines"]
        sc.run(ai)
        items = [i for i in gripe_store.items()
                 if i.get("key") == "self:ollama-down" and i.get("state") == "open"]
        assert len(items) == 1                            # deduped, not one per hour
    finally:
        (subprocess.Popen, subprocess.run, subprocess.call,
         subprocess.check_output, os.system) = saved
        sc.vm.api = fake_api
        OLLAMA_UP[0] = True


def test_remote_ollama_is_never_started():
    POPEN.clear()
    OLLAMA_UP[0] = False
    VCFG["ollama_url"] = "http://ollama.example.invalid:11434"
    real = ai._ollama
    ai._ollama = lambda: VCFG["ollama_url"]
    try:
        assert "ollama-down" in sc.run(ai)["problems"] and POPEN == []
    finally:
        VCFG["ollama_url"] = "http://127.0.0.1:11434"
        ai._ollama = real
        OLLAMA_UP[0] = True


def test_ollama_error_burst_is_a_gripe():
    ai._SELF["err_seen"] = ai._STATS.get("ollama_err", 0)
    ai._STATS["ollama_err"] = ai._SELF["err_seen"] + 6
    assert "ollama-errors" in sc.run(ai)["problems"]
    assert "ollama-errors" not in sc.run(ai)["problems"]   # counted once


def test_vram_short_falls_back_to_smaller_model_then_back():
    ai._gpu = lambda: {"total": 16000, "used": 9000, "util": 90}
    try:
        res = sc.run(ai)
        assert any("using qwen3:8b" in h for h in res["healed"])
        assert ai._model() == "qwen3:8b"
        assert ai._load_state()["selfheal"]["model"] == "qwen3:8b"
        ai._SELF["heal"]["until"] = time.time() - 1
        ai._gpu = lambda: {"total": 16000, "used": 1000, "util": 3}   # game closed
        res = sc.run(ai)
        assert any("back to gpt-oss:20b" in h for h in res["healed"])
        assert ai._model() == "gpt-oss:20b"
    finally:
        ai._gpu = lambda: None
        ai._SELF["heal"] = None


def test_status_line():
    ai._SELF["last"] = {"ts": time.time(), "ok": False, "problems": 2, "healed": 1}
    assert "2 problem(s) on G.R.I.P.E., fixed 1" in ai._selfcheck_line()


def test_host_keeps_last_good_and_rolls_back():
    src = ("import threading\n_STOP = threading.Event()\nWHO = 'last-good'\n"
           "def adopt(old):\n    pass\n"
           "def _wire(**k):\n    pass\n")
    saved = dict(virgil_host._H), sys.modules.get("local_ai")
    old = types.SimpleNamespace(_STOP=__import__("threading").Event(),
                                adopt=lambda o: None)
    try:
        virgil_host._H.update(mod=old, cfg={}, src=src)
        assert virgil_host.mark_good()
        lg = virgil_host._lastgood()
        assert lg.read_text(encoding="utf-8") == src and str(lg).startswith(HOME)
        assert not virgil_host.rollback("same copy")       # already running it
        virgil_host._H["src"] = "# a newer, broken copy\n"
        assert virgil_host.rollback("test")
        assert virgil_host._H["mod"].WHO == "last-good" and old._STOP.is_set()
    finally:
        virgil_host._H.clear()
        virgil_host._H.update(saved[0])
        sys.modules["local_ai"] = saved[1]


def test_self_items_show_in_virgils_gripe_answer():
    assert any("rail" in l or "market" in l or "Ollama" in l
               for l in ai._gripe_lines())


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
