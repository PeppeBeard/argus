"""VIRGIL's voice on someone else's PC: nothing installed, nothing downloaded
until the owner types the command, every file checksummed, no account, the
GPU used only when VIRGIL's own model keeps its room, the board fine without
any of it. No network, no pip, no audio. python tests\\test_virgil_speech_setup.py"""
import io
import hashlib
import os
import sys
import tempfile
import time

HOME = tempfile.mkdtemp(prefix="argus-virgil-speech-")
os.environ["ARGUS_HOME"] = HOME
os.environ["ARGUS_MODELS"] = os.path.join(HOME, "models")
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402
import virgil_ears as ve          # noqa: E402
import virgil_speechkit as kit    # noqa: E402

overwatch_auth.unlocked = lambda: True
RAIL, RUNS, URLS = [], [], []
ai.rail = lambda task, ev, msg: RAIL.append((task, ev, msg))
ai._CFG["console"] = None
ai._CFG["snapshot"] = lambda: {}


def fake_run(args, **k):
    RUNS.append(list(args))

    class R:
        returncode, stdout, stderr = 1, "", "no network in tests"
    return R()


def fake_urlopen(req, timeout=None):
    URLS.append(req.full_url)
    raise OSError("no network in tests")


kit._run = fake_run
kit._urlopen = fake_urlopen
REAL_HAVE = kit.have
kit.have = lambda mods: False                      # a fresh install: no speech packages


def wait_setup():
    for _ in range(200):
        if not kit.running():
            return
        time.sleep(0.02)


def test_fresh_install_runs_without_voice():
    assert ai._vcfg()["ears"] is False and ai._vcfg()["voice"] is False
    assert ve.start(ai._vcfg, lambda: True) is False and ve._S["thread"] is None
    assert "off" in ve.status()
    lines = ai._setup_lines()                       # the /setup card still renders
    assert any("/ears on" in l and "no account" in l for l in lines)
    assert RUNS == [] and URLS == []                # nothing fetched by looking


def test_lock_file_is_hash_locked_and_optional():
    txt = open(os.path.join(ROOT, "requirements-voice.txt"), encoding="utf-8").read()
    pkgs = [l for l in txt.splitlines() if l and not l.startswith((" ", "#"))]
    assert pkgs and all("==" in p for p in pkgs)
    assert txt.count("--hash=sha256:") >= len(pkgs)
    for name in ("faster-whisper", "kokoro-onnx", "sounddevice"):
        assert any(p.lower().startswith(name) for p in pkgs), name
    inst = open(os.path.join(ROOT, "install.ps1"), encoding="utf-8").read()
    assert "requirements-voice" not in inst      # never installed unasked


def test_models_need_no_account():
    for f, (url, sha, size) in kit.KOKORO.items():
        assert url.startswith("https://github.com/") and len(sha) == 64 and size > 0
    for name, (rev, sha, size) in kit.WHISPER.items():
        assert len(rev) == 40 and len(sha) == 64 and size > 0
    import inspect
    src = inspect.getsource(kit.fetch_whisper)
    assert "use_auth_token" not in src and "HF_TOKEN" not in src


def test_whisper_size_follows_the_cpu():
    assert kit.pick_whisper(16)[0] == "small.en"
    assert kit.pick_whisper(4)[0] == "base.en"
    assert kit.pick_whisper(2)[0] == "tiny.en"


def test_ears_on_sets_up_in_the_background_and_reports():
    RAIL.clear()
    ok, why = ai.command("/ears on")
    assert ok and "Setting it up" in why and "no account" in why
    wait_setup()
    c = ai._vcfg()
    assert c["ears"] is True and c["ears_model"] in kit.WHISPER
    assert RUNS and "--require-hashes" in RUNS[-1] and RUNS[-1][-1].endswith("requirements-voice.txt")
    steps = [m for t, e, m in RAIL if t == ai.RAIL_CHAT]
    assert any("didn't install" in m for m in steps) and "push-to-talk setup ended" in steps
    assert "not set up" in ve.status()
    assert ai.command("/ears off")[0] and ai._vcfg()["ears"] is False


def test_kokoro_only_when_asked():
    RUNS.clear()
    ai.command("/voice on")
    assert RUNS == []                               # SAPI: no download
    ok, why = ai.command("/voice engine kokoro")
    assert ok and "kokoro" in why
    wait_setup()
    assert RUNS and "--require-hashes" in RUNS[-1]
    assert ai._vcfg()["voice_name"] == "bm_george"
    ai.command("/voice engine sapi")
    ai.command("/voice off")


def test_download_is_checksummed():
    good = b"x" * 3000
    sha = hashlib.sha256(good).hexdigest()
    dest = kit.MODELS / "t" / "f.bin"
    kit._urlopen = lambda req, timeout=None: io.BytesIO(good)
    try:
        notes = []
        assert not kit.fetch("https://x/f", dest, "0" * 64, len(good), notes.append, "f")
        assert not dest.exists() and any("checksum" in n for n in notes)
        assert kit.fetch("https://x/f", dest, sha, len(good), notes.append, "f")
        assert dest.read_bytes() == good
    finally:
        kit._urlopen = fake_urlopen


def test_gpu_only_with_room_to_spare():
    import ctranslate2_stub  # noqa: F401  (registered below)
    c = {"ears_device": "auto"}
    ve._S["gpu_bad"] = ""
    ve._S["room"] = lambda: 400
    assert ve.pick_device(c, "small.en") == "cpu"     # VIRGIL's model keeps its VRAM
    ve._S["room"] = lambda: 4000
    assert ve.pick_device(c, "small.en") == "cuda"
    assert ve.pick_device({"ears_device": "cpu"}, "small.en") == "cpu"
    ve._S["gpu_bad"] = "no cublas"                    # a failed GPU load: CPU from then on
    assert ve.pick_device({"ears_device": "gpu"}, "small.en") == "cpu"
    ve._S["gpu_bad"] = ""


def test_room_subtracts_virgils_cold_model():
    ai._gpu = lambda: {"total": 16000, "used": 2000}
    ai._api = lambda path, body=None, timeout=None: {"models": []}
    ai._need = lambda m, size=None: 13000
    ai._set_vcfg(enabled=True, model="gpt-oss:20b", device="gpu")
    assert ai._ears_room() == 16000 - 2000 - 13000 - 512
    ai._set_vcfg(device="cpu")
    assert ai._ears_room() == 16000 - 2000 - 512
    ai._gpu = lambda: None
    assert ai._ears_room() == 0


def test_voice_tip_once_a_week_and_dismissable():
    RAIL.clear()
    ai._set_vcfg(enabled=True, model="gpt-oss:20b", voice_hint=True, ears=False)
    st = ai._load_state()
    st.pop("voice_hint_at", None)
    ai._save_state(st)
    said = []
    ai._say = lambda lines, head="", done="": said.append(lines)
    assert ai.voice_hint_due()
    ai.voice_hint()
    assert said and any("/ears on" in l for l in said[-1]) and any("nohint" in l for l in said[-1])
    assert not ai.voice_hint_due()                     # not again this week
    assert ai.voice_hint_due(time.time() + ai.VOICE_HINT_EVERY + 1)
    assert ai.command("/voice nohint")[0]
    assert not ai.voice_hint_due(time.time() + ai.VOICE_HINT_EVERY + 1)
    assert RUNS == [] or "--require-hashes" in RUNS[-1]   # the tip itself installs nothing


class _CT2:
    @staticmethod
    def get_cuda_device_count():
        return 1


sys.modules["ctranslate2"] = _CT2
sys.modules["ctranslate2_stub"] = _CT2


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
