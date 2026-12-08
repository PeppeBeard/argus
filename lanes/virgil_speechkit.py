"""VIRGIL's speech kit: what his voice and ears need, where it lives, and the
one-time, opt-in setup that fetches it. Stateless apart from a busy flag.

NOTHING HERE RUNS UNTIL THE OWNER ASKS. The board works the same without any
of it: Windows' own voice (SAPI) needs no download, and push-to-talk simply
stays off. Setup starts only from the owner's own typed commands in VIRGIL's
chat: `/ears on` (push-to-talk) or `/voice engine kokoro` (natural voice).

NO ACCOUNT, NO LOGIN, NOTHING LEAVES THIS PC:
  packages  requirements-voice.txt, hash-locked (pip --require-hashes), from
            PyPI. Built from requirements-voice.in by scripts/lock-voice.py.
  Kokoro    kokoro-v1.0.onnx + voices-v1.0.bin from the kokoro-onnx GitHub
            release (model Apache-2.0, package MIT), sha256-checked.
  Whisper   Systran/faster-whisper-<size> from Hugging Face (MIT, public,
            not gated: no token), pinned to a commit, model.bin sha256-checked.
Files go to %LOCALAPPDATA%\\Argus\\models (override ARGUS_MODELS), never the
repo and never Roaming AppData.
"""
import hashlib
import importlib
import importlib.util
import os
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements-voice.txt"
MODELS = Path(os.environ.get("ARGUS_MODELS")
              or Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Argus" / "models")
KOKORO_DIR = MODELS / "kokoro"
WHISPER_DIR = MODELS / "whisper"
NO_WINDOW = 0x08000000
PKG_MB = 100                                  # rough download for the packages

_KR = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
KOKORO = {   # file: (url, sha256, bytes)
    "kokoro-v1.0.onnx": (_KR + "kokoro-v1.0.onnx",
                         "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
                         325532387),
    "voices-v1.0.bin": (_KR + "voices-v1.0.bin",
                        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
                        28214398),
}
WHISPER = {  # size: (commit, model.bin sha256, model.bin bytes)
    "tiny.en": ("0d3d19a32d3338f10357c0889762bd8d64bbdeba",
                "1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a", 75537502),
    "base.en": ("3d3d5dee26484f91867d81cb899cfcf72b96be6c",
                "2a166925539a16005f14ff328359f9b9adb9dc4fb631bb3b227526862e93e2ef", 145216508),
    "small.en": ("d1d751a5f8271d482d14ca55d9e2deeebbae577f",
                 "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a", 483545366),
    "base": ("ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
             "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9", 145217532),
    "small": ("536b0662742c02347bc0e980a01041f333bce120",
              "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671", 483546902),
}
EARS_DEPS = ("faster_whisper", "sounddevice", "numpy")
KOKORO_DEPS = ("kokoro_onnx", "sounddevice", "numpy")

_run = subprocess.run                         # tests swap these
_urlopen = urllib.request.urlopen
_S = {"running": None, "last": None}
_LOCK = threading.Lock()


# ---------------------------------------------------------------- state ---
def have(mods):
    return all(importlib.util.find_spec(m) is not None for m in mods)


def mb(n):
    return f"{n / 2**20:.0f} MB"


def kokoro_ready():
    return have(KOKORO_DEPS) and all(
        (KOKORO_DIR / f).is_file() and (KOKORO_DIR / f).stat().st_size == size
        for f, (_, _, size) in KOKORO.items())


def whisper_ready(name):
    d = WHISPER_DIR / name
    spec = WHISPER.get(name)
    return bool(spec and (d / "model.bin").is_file()
                and (d / "model.bin").stat().st_size == spec[2]
                and (d / "config.json").is_file())


def ears_ready(name):
    return have(EARS_DEPS) and whisper_ready(name)


def pick_whisper(cores=None):
    """The Whisper size that suits this PC's CPU (it runs on the CPU unless
    the GPU has room to spare; see virgil_ears). (name, why)."""
    cores = cores or os.cpu_count() or 2
    if cores >= 8:
        return "small.en", f"{cores} CPU threads: small.en, accurate and ~1 s a question"
    if cores >= 4:
        return "base.en", f"{cores} CPU threads: base.en, quick on a mid-range CPU"
    return "tiny.en", f"{cores} CPU threads: tiny.en, the lightest"


def ears_size(name):
    return (0 if have(EARS_DEPS) else PKG_MB * 2**20) + \
        (0 if whisper_ready(name) else WHISPER[name][2])


def kokoro_size():
    return (0 if have(KOKORO_DEPS) else PKG_MB * 2**20) + \
        sum(s for f, (_, _, s) in KOKORO.items()
            if not ((KOKORO_DIR / f).is_file() and (KOKORO_DIR / f).stat().st_size == s))


# ------------------------------------------------------------- fetching ---
def install_deps(progress):
    """pip install --require-hashes -r requirements-voice.txt into the
    board's own venv. True when everything imports afterwards."""
    if have(EARS_DEPS + KOKORO_DEPS):
        return True
    if not LOCK.is_file():
        progress(f"can't find {LOCK.name} next to the app; reinstall or pull the latest")
        return False
    progress(f"installing the speech packages (~{PKG_MB} MB, hash-checked)...")
    r = _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
              "--no-input", "--require-hashes", "-r", str(LOCK)],
             capture_output=True, text=True, timeout=1800, creationflags=NO_WINDOW)
    importlib.invalidate_caches()
    if r.returncode != 0 or not have(EARS_DEPS + KOKORO_DEPS):
        tail = ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1]
        progress(f"the packages didn't install ({tail[:140]})")
        return False
    progress("speech packages installed")
    return True


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def fetch(url, dest, sha, size, progress, label):
    """Download to dest via a .part file; sha256 must match. True/False."""
    if dest.is_file() and dest.stat().st_size == size:
        return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    h, got, step = hashlib.sha256(), 0, 1
    try:
        with _urlopen(urllib.request.Request(url, headers={"User-Agent": "argus-hud"}),
                      timeout=60) as r, open(part, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
                h.update(b)
                got += len(b)
                if got * 4 >= size * step and step < 4:
                    progress(f"{label}: {25 * step}% of {mb(size)}")
                    step += 1
        if h.hexdigest() != sha:
            part.unlink(missing_ok=True)
            progress(f"{label}: checksum mismatch, threw it away")
            return False
        os.replace(part, dest)
        return True
    except Exception as e:
        part.unlink(missing_ok=True)
        progress(f"{label}: download failed ({type(e).__name__}: {str(e)[:100]})")
        return False


def fetch_kokoro(progress):
    return all(fetch(url, KOKORO_DIR / f, sha, size, progress, f"Kokoro {f}")
               for f, (url, sha, size) in KOKORO.items())


def fetch_whisper(name, progress):
    """faster-whisper's own downloader (huggingface_hub, no token) pinned to
    a commit, then model.bin checked against its published sha256."""
    if whisper_ready(name):
        return True
    rev, sha, size = WHISPER[name]
    progress(f"downloading Whisper {name} ({mb(size)}, no account needed)...")
    try:
        from faster_whisper import download_model
        download_model(name, output_dir=str(WHISPER_DIR / name), revision=rev)
    except Exception as e:
        progress(f"Whisper download failed ({type(e).__name__}: {str(e)[:120]})")
        return False
    if not whisper_ready(name) or _sha(WHISPER_DIR / name / "model.bin") != sha:
        try:
            (WHISPER_DIR / name / "model.bin").unlink()
        except OSError:
            pass
        progress("Whisper model failed its checksum, threw it away")
        return False
    return True


# ---------------------------------------------------------------- setup ---
def setup(kind, progress, whisper=None, log=print):
    """Blocking (run it on a thread). kind 'ears' or 'kokoro'. True = ready."""
    with _LOCK:
        if _S["running"]:
            progress(f"{_S['running']} setup is already running")
            return False
        _S["running"] = kind
    try:
        ok = install_deps(progress)
        if ok and kind == "kokoro":
            ok = fetch_kokoro(progress)
        elif ok and kind == "ears":
            ok = fetch_whisper(whisper, progress)
        _S["last"] = (kind, ok)
        return ok
    except Exception as e:
        log(f"virgil: speech setup ({kind}) failed: {e!r}")
        progress(f"setup failed ({type(e).__name__})")
        _S["last"] = (kind, False)
        return False
    finally:
        _S["running"] = None


def running():
    return _S["running"]
