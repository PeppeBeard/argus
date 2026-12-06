"""VRAM grading: green < 85% <= amber < 95% <= red, the same helper in the
round, the brief facts, /status and the fact path, with honest attribution
from Ollama's /api/ps. Fake GPU, fake Ollama. python tests\\test_virgil_vram.py"""
import datetime
import json
import os
import sys
import tempfile
import time

HOME = tempfile.mkdtemp(prefix="argus-virgil-vram-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402

M = "gpt-oss:20b"
overwatch_auth.unlocked = lambda: True
RAIL = []
ai.rail = lambda task, ev, msg: RAIL.append((task, ev, msg))
ai._maybe_compact = lambda: None
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: {"ts": time.time(), "katana": {"gpu_temp": 55}}
ai._vcfg = lambda: dict(ai.VCFG_DEFAULT, enabled=True, model=M, device="auto")
TOTAL = 16384
GPU = {"used": 0}
PS = {"models": []}
REPLY = ["GREEN: all systems nominal, GPU included, sir."]
ai._gpu = lambda: {"used": GPU["used"], "total": TOTAL, "util": 3, "temp": "55",
                   "name": "Test GPU"}


def fake_api(path, body=None, timeout=5):
    if path == "/api/ps":
        return PS
    if path == "/api/show":
        return {"capabilities": ["completion", "thinking"]}
    if path == "/api/chat":
        return {"message": {"role": "assistant", "content": REPLY[0]}}
    return {}


ai._api = fake_api


def at(pct, mine_gb=0.0):
    GPU["used"] = int(TOTAL * pct / 100)
    exp = (datetime.datetime.now().astimezone()
           + datetime.timedelta(minutes=4)).isoformat()
    PS["models"] = ([{"name": M, "model": M, "size_vram": int(mine_gb * 2**30),
                      "expires_at": exp}] if mine_gb else [])


def test_grades():
    at(70)
    assert ai.vram_grade()["grade"] == "green"
    at(88)
    assert ai.vram_grade()["grade"] == "amber"
    at(97)
    assert ai.vram_grade()["grade"] == "red"
    at(84.9)
    assert ai.vram_grade()["grade"] == "green"
    assert (ai.VRAM_AMBER, ai.VRAM_RED) == (85, 95)
    assert "/16.0 GB" in ai.vram_grade()["line"]
    assert ai.vram_grade(g=False) is None            # no NVIDIA GPU: no claim


def test_virgil_owns_it():
    at(88, mine_gb=12)
    l = ai.vram_grade()["line"]
    assert "AMBER" in l and "I'm the one hogging it, sir" in l
    assert f"{M} holds 12.0 of 16.0 GB" in l and "unloads in 4 min" in l


def test_other_apps_own_it():
    at(97, mine_gb=2)
    l = ai.vram_grade()["line"]
    assert "RED" in l and "hogging" not in l
    assert "other apps hold 13.5 GB" in l and f"my {M} 2.0 GB" in l
    at(90)
    l = ai.vram_grade()["line"]
    assert "other apps hold 14.4 GB" in l and "I have nothing loaded" in l


def test_round_is_never_green_at_amber_or_red():
    REPLY[0] = "GREEN: all systems nominal, GPU included, sir."
    at(70)
    ev, line = ai.round_report()
    assert ev == "DONE" and line.startswith("GREEN")
    at(88, mine_gb=12)
    ev, line = ai.round_report()
    assert ev == "WARN" and line.startswith("WATCH GPU VRAM") and "AMBER" in line
    at(97)
    ev, line = ai.round_report()
    assert ev == "ERROR" and "RED" in line
    REPLY[0] = "WATCH: TorrentPi VPN down."
    at(88)
    ev, line = ai.round_report()
    assert ev == "WARN" and line.startswith("WATCH: TorrentPi") and "VRAM" in line


def test_round_prompt_carries_the_grade():
    seen = []
    real = ai._chat
    ai._chat = lambda body, retries=2: (seen.append(body) or
                                        {"message": {"content": "GREEN ok"}})
    try:
        at(88, mine_gb=12)
        ai.round_report()
    finally:
        ai._chat = real
    asked = [m["content"] for m in seen[0]["messages"] if m.get("role") == "user"]
    assert "This PC: GPU VRAM" in asked[0] and "AMBER" in asked[0]


def test_fact_path_and_brief_and_status_use_the_same_grade():
    at(88, mine_gb=12)
    want = ai.vram_grade()["line"]
    assert ai._fact_kind("how is the gpu vram") == "drives"
    lines = ai._facts_drives()
    assert "[board] this PC " + want in lines
    assert json.loads(ai.brief_facts())["gpu_vram"] == want
    RAIL.clear()
    ai._preflight = lambda background=False: (True, "warm")
    ok, _ = ai.command("/status")
    assert ok and any(want in m for _, _, m in RAIL)
    assert want in ai.t_katana_pulse()


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
