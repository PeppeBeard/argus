"""VIRGIL model picker: what this PC can run, and what to suggest.

Shared by local_ai.py (the /setup chat command) and argus_setup.py (the
first-run wizard). No board imports, no network except Ollama on localhost.

The ladder is a suggestion, not a rule: any model in the Ollama library
works with `/use <name>`. Sizes are Ollama's download sizes (Dec 2026);
VRAM need = download + ~0.6 GB for an 8k context, refined from Ollama's
own numbers once the model has been loaded once.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

DEFAULT_URL = "http://127.0.0.1:11434"
DOWNLOAD_URL = "https://ollama.com/download"

# (min VRAM MiB on the card, model, download GB, one-liner). First match wins.
LADDER = [
    (15000, "gpt-oss:20b", 14.0, "MoE, best tool calls; wants a 16 GB card"),
    (11000, "qwen3:14b", 9.3, "solid on 12 GB cards"),
    (7000, "qwen3:8b", 5.2, "the sweet spot for 8 GB cards"),
    (0, "qwen3:4b", 2.5, "small and quick; 4-6 GB cards or CPU"),
]
CPU_PICK = "qwen3:4b"

# VRAM actually used at 8k ctx where we measured it (MiB). Beats the estimate.
KNOWN_NEED = {"gpt-oss:20b": 12800}
CTX_OVERHEAD_MIB = 600

MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9._\-/]{0,80}(:[A-Za-z0-9._\-]{1,40})?$")
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def valid_model(name):
    return bool(MODEL_RE.match(str(name or "")))


def need_mib(model, size_bytes=None, learned=None):
    """VRAM (MiB) the model needs to load fully onto the GPU."""
    if learned:
        return int(learned)
    if model in KNOWN_NEED:
        return KNOWN_NEED[model]
    if size_bytes:
        return int(size_bytes / 2**20) + CTX_OVERHEAD_MIB
    for _, m, gb, _ in LADDER:
        if m == model:
            return int(gb * 1e9 / 2**20) + CTX_OVERHEAD_MIB
    return None


# ------------------------------------------------------------------ GPU ---
def nvidia():
    """{'used','total','util','temp','name'} for the first NVIDIA GPU, or None."""
    exe = shutil.which("nvidia-smi") or "nvidia-smi"
    try:
        r = subprocess.run(
            [exe, "--query-gpu=memory.used,memory.total,utilization.gpu,"
             "temperature.gpu,name", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8, creationflags=_NO_WINDOW)
        used, total, util, temp, name = [x.strip() for x in
                                         r.stdout.strip().splitlines()[0].split(",", 4)]
        return {"used": int(used), "total": int(total), "util": int(util),
                "temp": temp, "name": name}
    except Exception:
        return None


def windows_vram():
    """(name, MiB) of the biggest display adapter from the registry, any
    vendor (AMD/Intel too). WMI's AdapterRAM caps at 4 GB, the registry's
    qwMemorySize doesn't. None off Windows or when unreadable."""
    if sys.platform != "win32":
        return None
    try:
        import winreg
    except ImportError:
        return None
    base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
    best = None
    try:
        root = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, base)
    except OSError:
        return None
    for i in range(32):
        try:
            sub = winreg.EnumKey(root, i)
        except OSError:
            break
        try:
            with winreg.OpenKey(root, sub) as k:
                size, _ = winreg.QueryValueEx(k, "HardwareInformation.qwMemorySize")
                try:
                    name, _ = winreg.QueryValueEx(k, "DriverDesc")
                except OSError:
                    name = "GPU"
        except OSError:
            continue
        mib = int(size) // 2**20
        if best is None or mib > best[1]:
            best = (str(name), mib)
    return best


def gpu_summary():
    """{'name','total','free'|None,'vendor'} or None when no GPU is found."""
    n = nvidia()
    if n:
        return {"name": n["name"], "total": n["total"],
                "free": n["total"] - n["used"], "vendor": "nvidia"}
    w = windows_vram()
    if w and w[1] >= 2048:            # skip tiny iGPU apertures
        return {"name": w[0], "total": w[1], "free": None, "vendor": "other"}
    return None


def suggest(gpu=None):
    """(model, device, why). gpu = gpu_summary() result."""
    if not gpu:
        return CPU_PICK, "cpu", "no usable GPU found, so it runs on the CPU (slower, still useful)"
    for floor, model, gb, blurb in LADDER:
        if gpu["total"] >= floor:
            if floor == 0 and gpu["total"] < 4000:
                return CPU_PICK, "cpu", f"{gpu['total']} MiB of VRAM is too little, CPU it is"
            return model, "auto", f"{gpu['name']} has {gpu['total']} MiB: {model} ({gb:g} GB), {blurb}"
    return CPU_PICK, "cpu", "fallback"


# --------------------------------------------------------------- Ollama ---
def ollama_exe():
    """Path to ollama.exe / ollama, or None when it isn't installed."""
    p = shutil.which("ollama")
    if p:
        return p
    for cand in (Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
                 Path(os.environ.get("ProgramFiles", "")) / "Ollama" / "ollama.exe"):
        if cand.is_file():
            return str(cand)
    return None


def api(path, body=None, url=DEFAULT_URL, timeout=5):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url.rstrip("/") + path, data,
                                 {"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def ollama_state(url=DEFAULT_URL):
    """('running', [models...]) / ('stopped', []) / ('missing', [])."""
    try:
        tags = api("/api/tags", url=url)
        return "running", sorted(m.get("name", "") for m in tags.get("models", []))
    except Exception:
        return ("stopped" if ollama_exe() else "missing"), []


def not_running_hint(url=DEFAULT_URL):
    if url.rstrip("/") != DEFAULT_URL:
        return f"Ollama doesn't answer at {url} (check the ollama_url in config.json)"
    if ollama_exe():
        return ("Ollama isn't running. VIRGIL is asleep until you start it "
                "(tray, or run `ollama serve`)")
    return f"Ollama isn't installed. Get it free at {DOWNLOAD_URL}, start it, then type /setup"
