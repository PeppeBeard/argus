"""VIRGIL on any PC: dormant until set up, model picked by VRAM, the GPU
guard sized from the chosen model, CPU fallback, Ollama missing / down.
Fake Ollama on a local port, fake nvidia-smi. No real GPU or model needed."""
import json
import os
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOME = tempfile.mkdtemp(prefix="argus-virgil-")
os.environ["ARGUS_HOME"] = HOME
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import argus_config as C          # noqa: E402
import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402
import virgil_models as vm        # noqa: E402

overwatch_auth.unlocked = lambda: True

FAKE = {"models": {}, "ps": [], "bodies": [], "caps": {}, "pull_ok": True}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": [{"name": n, "model": n, "size": s}
                                          for n, s in FAKE["models"].items()]})
        if self.path == "/api/ps":
            return self._json({"models": FAKE["ps"]})
        self._json({"error": "nope"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            return self._json({"capabilities": FAKE["caps"].get(
                body["model"], ["completion", "tools", "thinking"])})
        if self.path == "/api/chat":
            FAKE["bodies"].append(body)
            return self._json({"message": {"role": "assistant",
                                           "content": "GREEN all quiet"}})
        if self.path == "/api/pull":
            if not FAKE["pull_ok"]:
                return self._json({"error": "pull model manifest: file does not exist"}, 500)
            self.send_response(200)
            self.end_headers()
            for got in (0, 50, 100):
                self.wfile.write(json.dumps({"status": "pulling", "total": 100,
                                             "completed": got}).encode() + b"\n")
            self.wfile.write(b'{"status":"success"}\n')
            FAKE["models"][body["model"]] = int(5.2e9)
            return
        self._json({"error": "nope"}, 404)


SRV = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{SRV.server_port}"

GPU = {"v": None}
vm.nvidia = lambda: GPU["v"]
ai.vm.windows_vram = lambda: None
ACT = C.hud_dir() / "activity.log"


def setup_function(_):
    C.ensure_dirs()
    C.CONFIG_FILE.write_text(json.dumps({"virgil": {"ollama_url": URL}}))
    os.utime(C.CONFIG_FILE, (time.time() + 1, time.time() + 1))
    FAKE.update(models={}, ps=[], bodies=[], caps={}, pull_ok=True)
    ai._CAPS.clear()
    ai._SCHED.pop("placement", None)
    ai.STATE.unlink(missing_ok=True)
    ACT.parent.mkdir(parents=True, exist_ok=True)
    ACT.write_text("")
    GPU["v"] = None


def cfg(**kw):
    ai._set_vcfg(**kw)


def rail():
    return ACT.read_text(encoding="utf-8")


def card_8gb(free):
    GPU["v"] = {"used": 8188 - free, "total": 8188, "util": 3, "temp": "45",
                "name": "NVIDIA GeForce RTX 4060"}


def test_dormant_until_set_up():
    assert not ai.enabled()
    ok, why = ai._preflight(background=True)
    assert not ok and "asleep" in why
    ok, detail = ai.send("how's the NAS?")
    assert ok and "set up" in detail
    assert "asleep" in rail() and "Suggested: /use" in rail()
    assert FAKE["bodies"] == []


def test_suggestion_by_vram():
    gpu = lambda mib: {"name": "X", "total": mib, "free": mib}
    assert vm.suggest(gpu(16303))[0] == "gpt-oss:20b"
    assert vm.suggest(gpu(12282))[0] == "qwen3:14b"
    assert vm.suggest(gpu(8188))[0] == "qwen3:8b"          # the friend's 4060
    assert vm.suggest(gpu(6144))[0] == "qwen3:4b"
    assert vm.suggest(gpu(2048))[1] == "cpu"
    assert vm.suggest(None) == ("qwen3:4b", "cpu", vm.suggest(None)[2])


def test_use_present_model_enables():
    FAKE["models"]["qwen3:8b"] = int(5.2e9)
    ok, detail = ai.command("/use qwen3:8b")
    assert ok and ai.enabled() and ai._model() == "qwen3:8b"


def test_use_pulls_missing_model():
    ok, detail = ai.command("/use qwen3:8b")
    assert ok and "downloading" in detail
    for _ in range(50):
        if ai.enabled():
            break
        time.sleep(0.1)
    assert ai.enabled() and "qwen3:8b is in" in rail()


def test_use_bad_name_and_failed_pull():
    assert not ai.command("/use ../../etc;rm")[0]
    FAKE["pull_ok"] = False
    ai.command("/use nosuch:1b")
    for _ in range(50):
        if not ai._PULL["model"]:
            break
        time.sleep(0.1)
    assert "file does not exist" in rail() and not ai.enabled()


def test_guard_uses_chosen_model_and_neutral_wording():
    card_8gb(6956)
    FAKE["models"].update({"gpt-oss:20b": int(13.8e9), "qwen3:8b": int(5.2e9)})
    cfg(enabled=True, model="gpt-oss:20b", device="gpu")
    ok, why = ai._preflight()
    assert not ok and "in use by other apps" in why and "game" not in why
    assert "12800" in why
    cfg(device="auto")
    assert ai._preflight() == (True, "cpu")              # chat falls back to CPU
    assert ai._preflight(background=True)[0] is False    # rounds stand down
    cfg(model="qwen3:8b")
    assert ai._preflight() == (True, "cold")             # 5.2 GB fits in 6.9


def test_cpu_placement_and_think_flags():
    card_8gb(1000)
    FAKE["models"]["qwen3:8b"] = int(5.2e9)
    cfg(enabled=True, model="qwen3:8b", device="auto")
    ok, why = ai._preflight()
    assert why == "cpu"
    with ai._GEN:
        ai._run(why, ai.ask, "hi")
    b = FAKE["bodies"][-1]
    assert b["model"] == "qwen3:8b" and b["options"]["num_gpu"] == 0
    assert b["think"] is False and "tools" in b
    FAKE["models"]["gpt-oss:20b"] = int(13.8e9)
    cfg(model="gpt-oss:20b", device="gpu")
    card_8gb(16000)
    GPU["v"]["total"] = 16303
    with ai._GEN:
        ai._run("cold", ai.ask, "hi")
    b = FAKE["bodies"][-1]
    assert b["think"] == "low" and "num_gpu" not in b["options"]


def test_model_without_tools_gets_facts_inline():
    FAKE["models"]["tiny:1b"] = int(1e9)
    FAKE["caps"]["tiny:1b"] = ["completion"]
    cfg(enabled=True, model="tiny:1b", device="cpu")
    with ai._GEN:
        ai._run("cpu", ai.ask, "status?")
    b = FAKE["bodies"][-1]
    assert "tools" not in b and "think" not in b
    assert "Board status now" in b["messages"][-1]["content"]


def test_ollama_missing_and_stopped_hints():
    cfg(enabled=True, model="qwen3:8b", ollama_url="http://127.0.0.1:9")
    vm.ollama_exe = lambda: None
    ok, why = ai._preflight()
    assert not ok and "9" in why   # custom URL: names it
    cfg(ollama_url="")
    real = vm.DEFAULT_URL
    try:
        vm.DEFAULT_URL = "http://127.0.0.1:9"
        assert "ollama.com/download" in vm.not_running_hint("http://127.0.0.1:9")
        vm.ollama_exe = lambda: "C:/x/ollama.exe"
        assert "isn't running" in vm.not_running_hint("http://127.0.0.1:9")
    finally:
        vm.DEFAULT_URL = real


def test_off_on_and_device_commands():
    FAKE["models"]["qwen3:4b"] = int(2.5e9)
    assert not ai.command("/on")[0]                  # nothing picked yet
    ai.command("/use qwen3:4b cpu")
    assert ai._vcfg()["device"] == "cpu" and ai.enabled()
    ai.command("/off")
    assert not ai.enabled()
    ai.command("/on")
    ai.command("/gpu")
    assert ai.enabled() and ai._vcfg()["device"] == "gpu"
    assert not ai.command("/frobnicate")[0]
