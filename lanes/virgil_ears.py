"""VIRGIL's ears: hold a key, ask out loud, let go. Local and private, opt-in.

OFF by default. `/ears on` in VIRGIL's chat turns it on; the first time, it
sets itself up in the background (virgil_speechkit: hash-locked packages and
a Whisper model sized for this PC, no account). Nothing leaves this PC: the
mic opens only while the key is held and the audio never touches disk.
Without the packages the board runs exactly as before.

config.json "virgil" (all changeable from the chat, nothing PC-specific):
  ears        on/off
  ears_key    "rctrl" (default), "ralt", "scrolllock", "pause", "xbutton1",
              "xbutton2" or "f13".."f24". Held ALONE: pressing another key
              while it is down (Ctrl+C...) cancels, so it stays a normal key.
  ears_mic    part of the input device's name; "" = Windows' default mic.
  ears_model  Whisper size (virgil_speechkit.WHISPER); setup picks one for
              the CPU. ".en" models are English only; the others detect.
  ears_device "auto" (default): the GPU only when it has room AFTER
              VIRGIL's own model (room() from local_ai), else the CPU; a GPU
              that fails to load (no CUDA 12 libraries) falls back to the
              CPU. "cpu" never touches the GPU, "gpu" insists (CPU if it
              can't). Whisper is dropped after IDLE_GPU / IDLE_CPU unused.

FLOW: key down -> stop VIRGIL talking (barge-in), short high beep, record.
Key up -> low beep, transcribe, then lumo_uplink.send_to("local", MIC + text),
exactly the path a typed question takes: the rail shows it as your chat
bubble (the transcript, with a mic mark), the lock gate applies, and
local_ai.send() strips the mark. A transcript is NEVER a command: send()
never sees it start with "/", so no /butler, /use, /forget by voice.
Voice adds no action path: VIRGIL stays read-only.

Silent while the board is locked, VIRGIL is asleep, or ears are off.

This module keeps the key-watch thread and the Whisper model, so local_ai
imports it once (it is not hot-reloaded); edits apply on the next board
start. local_ai._wire() calls start() on every (re)load to refresh the
callbacks it holds.
"""
import ctypes
import gc
import os
import queue
import re
import sys
import threading
import time

import virgil_speechkit as kit

MIC = "\U0001F3A4 "                    # marks a spoken question on the rail
RATE = 16000
POLL = 0.025                          # key poll, seconds
MIN_SECS = 0.35                       # shorter hold = a tap, ignored
MAX_SECS = 20                         # longest question
QUIET_RMS = 0.004                     # below this the clip is silence
IDLE_GPU = 5 * 60                     # drop Whisper from VRAM after this idle
IDLE_CPU = 30 * 60                    # ...and from RAM after this
GPU_NEED = {"tiny.en": 400, "base.en": 600, "base": 600, "small.en": 1100,
            "small": 1100}            # MiB with int8_float16, plus margin
DEFAULT_MODEL = "small.en"
DEVICES = ("auto", "cpu", "gpu")
KEYS = {"rctrl": 0xA3, "ralt": 0xA5, "scrolllock": 0x91, "pause": 0x13,
        "xbutton1": 0x05, "xbutton2": 0x06,
        **{f"f{n}": 0x7C + n - 13 for n in range(13, 25)}}
# held alongside the talk key without cancelling it: mouse buttons, and the
# generic/left-right Ctrl/Alt codes the talk key itself reports
_IGNORE = {0x01, 0x02, 0x04, 0x05, 0x06, 0x11, 0x12, 0xA2, 0xA3, 0xA4, 0xA5}
_JUNK = re.compile(r"^\s*(thank you|thanks for watching|you|bye|\.+|okay)[.!]?\s*$", re.I)

_S = {"thread": None, "model": None, "model_key": None, "device": None,
      "used": 0.0, "busy": False, "gpu_bad": "", "cfg": None, "gate": None,
      "room": None, "log": print, "heard": 0, "last_err": "", "last_text": "",
      "last_secs": 0.0}
_JOBS = queue.Queue(maxsize=1)
_MLOCK = threading.Lock()

try:
    _user32 = ctypes.WinDLL("user32")
    _GetAsyncKeyState = _user32.GetAsyncKeyState
    _GetAsyncKeyState.argtypes = [ctypes.c_int]
    _GetAsyncKeyState.restype = ctypes.c_short
except Exception:                     # not Windows: ears never start
    _GetAsyncKeyState = None


def _down(vk):
    return bool(_GetAsyncKeyState(vk) & 0x8000)


def _others_down(vk):
    return any(_down(k) for k in range(0x08, 0xFF) if k != vk and k not in _IGNORE)


# ------------------------------------------------------------- settings ---
def installed():
    return kit.have(kit.EARS_DEPS)


def model_name(c):
    m = str(c.get("ears_model") or DEFAULT_MODEL)
    return m if m in kit.WHISPER else DEFAULT_MODEL


def _cfg():
    try:
        return _S["cfg"]() or {}
    except Exception:
        return {}


def _say_rail(ev, msg):
    """A line in VIRGIL's chat, shaped like the uplink's own (a status
    bubble when it isn't answering a question of yours)."""
    try:
        import lumo_uplink
        lumo_uplink.rail(ev, f"-> VIRGIL{' FAILED' if ev == 'ERROR' else ''}: {msg}")
    except Exception:
        pass


def status():
    c = _cfg()
    m = model_name(c)
    if not c.get("ears"):
        return "push-to-talk is off (/ears on sets it up)"
    if kit.running():
        return f"push-to-talk: {kit.running()} setup running, progress on my tab"
    if not kit.ears_ready(m):
        return f"push-to-talk is on but not set up yet (/ears setup, {kit.mb(kit.ears_size(m))})"
    if _GetAsyncKeyState is None:
        return "push-to-talk needs Windows"
    key = str(c.get("ears_key") or "rctrl")
    t = _S["thread"]
    dev = _S["device"] or ("cpu" if c.get("ears_device") == "cpu" else "picked per question")
    return (f"push-to-talk on: hold {key} alone to talk. Whisper {m} on {dev}"
            + (f" (GPU unavailable: {_S['gpu_bad']})" if _S["gpu_bad"] else "")
            + ("" if t and t.is_alive() else ", key watch not running")
            + (f", mic '{c['ears_mic']}'" if c.get("ears_mic") else ", default mic")
            + (f", heard {_S['heard']}" if _S["heard"] else "")
            + (f", last error: {_S['last_err']}" if _S["last_err"] else ""))


# ------------------------------------------------------------- whisper ---
def pick_device(c, name):
    """'cuda' or 'cpu' for this load. Never takes VRAM VIRGIL's model needs."""
    want = c.get("ears_device") if c.get("ears_device") in DEVICES else "auto"
    if want == "cpu" or _S["gpu_bad"]:
        return "cpu"
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() < 1:
            return "cpu"
    except Exception:
        return "cpu"
    if want == "gpu":
        return "cuda"
    try:
        room = _S["room"]() if _S["room"] else 0
    except Exception:
        room = 0
    return "cuda" if room >= GPU_NEED.get(name, 1100) else "cpu"


def _load(c, name):
    from faster_whisper import WhisperModel
    dev = pick_device(c, name)
    key = (name, dev)
    if _S["model_key"] == key:
        return _S["model"]
    _drop()
    path = str(kit.WHISPER_DIR / name)
    if dev == "cuda":
        try:
            _S["model"] = WhisperModel(path, device="cuda", compute_type="int8_float16")
            _S["model_key"], _S["device"] = key, "GPU"
            return _S["model"]
        except Exception as e:           # no CUDA 12 runtime etc.: CPU from now on
            _S["gpu_bad"] = f"{type(e).__name__}: {e}"[:100]
            _S["log"](f"virgil: Whisper on GPU failed, CPU instead ({_S['gpu_bad']})")
    _S["model"] = WhisperModel(path, device="cpu", compute_type="int8",
                               cpu_threads=max(2, min(8, (os.cpu_count() or 4) - 2)))
    _S["model_key"], _S["device"] = (name, "cpu"), "CPU"
    return _S["model"]


def _drop():
    if _S["model"] is not None:
        _S["model"] = None
        _S["model_key"] = None
        _S["device"] = None
        gc.collect()


def _maybe_drop():
    if _S["model"] is None or _S["busy"]:
        return
    idle = time.time() - _S["used"]
    if idle > (IDLE_GPU if _S["device"] == "GPU" else IDLE_CPU):
        with _MLOCK:
            _drop()


def _vocab():
    """Host labels from config.json, so 'NAS' isn't heard as 'nass'."""
    words = ["VIRGIL", "Argus", "SMART", "VPN", "G.R.I.P.E."]
    try:
        import argus_config
        for k, m in (argus_config.load().get("machines") or {}).items():
            words.append(str((m or {}).get("label") or k))
    except Exception:
        pass
    return ", ".join(dict.fromkeys(w for w in words if w))[:200]


def transcribe(audio, c):
    """float32 mono 16 kHz -> text ('' = nothing usable)."""
    import numpy as np
    if audio.size == 0 or float(np.sqrt(np.mean(audio ** 2))) < QUIET_RMS:
        return ""
    name = model_name(c)
    vocab = _vocab()
    with _MLOCK:
        m = _load(c, name)
        segs, _ = m.transcribe(
            audio, language="en" if name.endswith(".en") else None, beam_size=3,
            vad_filter=True, condition_on_previous_text=False,
            initial_prompt=f"A question to VIRGIL about the home lab: {vocab}.",
            hotwords=vocab)            # host labels win over look-alikes ("news")
        text = " ".join(s.text.strip() for s in segs).strip()
        _S["used"] = time.time()
    return "" if _JUNK.match(text) else text


def clean(text):
    """Transcript -> question text. Never a command: no leading slash."""
    t = " ".join(str(text or "").split())
    t = t.lstrip("/\\ ").strip()
    return t[:300]


# ----------------------------------------------------------- recording ---
def _beep(hz, ms):
    def run():
        try:
            import winsound
            winsound.Beep(hz, ms)
        except Exception:
            pass
    threading.Thread(target=run, daemon=True).start()


def _mic(name):
    if not name:
        return None
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d.get("max_input_channels", 0) > 0 and name.lower() in d["name"].lower():
            return i
    return None


def mics():
    """Input device names, for /ears mic."""
    try:
        import sounddevice as sd
        return list(dict.fromkeys(d["name"] for d in sd.query_devices()
                                  if d.get("max_input_channels", 0) > 0))
    except Exception:
        return []


def _record(vk, mic):
    """Record while vk stays down. (audio, secs) or (None, why)."""
    import numpy as np
    import sounddevice as sd
    chunks = []
    t0 = time.time()
    with sd.InputStream(samplerate=RATE, channels=1, dtype="float32",
                        device=_mic(mic),
                        callback=lambda d, *_: chunks.append(d.copy())):
        while _down(vk):
            if _others_down(vk):
                return None, "combo"
            if time.time() - t0 > MAX_SECS:
                break
            time.sleep(POLL)
    secs = time.time() - t0
    if secs < MIN_SECS:
        return None, "tap"
    audio = np.concatenate(chunks)[:, 0] if chunks else np.zeros(0, "float32")
    return audio, secs


def _stop_voice():
    try:
        vv = sys.modules.get("virgil_voice")
        if vv:
            vv.stop_speaking()
    except Exception:
        pass


def _transcribe_job():
    while True:
        audio, c, secs = _JOBS.get()
        try:
            t0 = time.time()
            text = clean(transcribe(audio, c))
            _S["last_secs"] = time.time() - t0
            if not text:
                _say_rail("ERROR", MIC + "didn't catch that (hold the key while you talk)")
                continue
            _S["heard"] += 1
            _S["last_text"] = text
            import lumo_uplink
            r = lumo_uplink.send_to("local", MIC + text)
            if not r.get("ok"):
                _say_rail("ERROR", MIC + f"{text[:120]} ({r.get('error', 'refused')})")
            _S["log"](f"virgil: heard {secs:.1f}s of speech, transcribed on "
                      f"{_S['device']} in {_S['last_secs']:.1f}s")
        except Exception as e:
            _S["last_err"] = f"{type(e).__name__}: {e}"[:160]
            _say_rail("ERROR", MIC + f"speech-to-text failed: {_S['last_err']}")
        finally:
            _S["busy"] = False


def _loop():
    threading.Thread(target=_transcribe_job, daemon=True, name="virgil-ears-stt").start()
    while True:
        try:
            c = _cfg()
            vk = KEYS.get(str(c.get("ears_key") or "rctrl").lower(), KEYS["rctrl"])
            if not (c.get("ears") and _down(vk)):
                _maybe_drop()
                time.sleep(POLL * 4 if not c.get("ears") else POLL)
                continue
            if _others_down(vk) or _S["busy"] or not _S["gate"]() \
                    or not kit.ears_ready(model_name(c)):
                while _down(vk):            # a combo or not allowed: wait it out
                    time.sleep(POLL)
                continue
            _stop_voice()
            _beep(880, 60)
            audio, secs = _record(vk, str(c.get("ears_mic") or ""))
            if audio is None:
                continue                    # a tap or a key combo: not for us
            _beep(520, 60)
            _S["busy"] = True
            _JOBS.put((audio, c, secs))
        except Exception as e:
            _S["last_err"] = f"{type(e).__name__}: {e}"[:160]
            _S["log"](f"virgil: ears error: {_S['last_err']}")
            time.sleep(2)


def start(cfg, gate, log=print, room=None):
    """cfg() -> the "virgil" config dict; gate() -> may he listen now;
    room() -> MiB of VRAM Whisper may take without squeezing VIRGIL's model.
    Idempotent: a hot reload of local_ai just refreshes the callbacks.
    False (and nothing running) when push-to-talk isn't installed."""
    _S["cfg"], _S["gate"], _S["log"], _S["room"] = cfg, gate, log, room
    if _GetAsyncKeyState is None or not installed():
        return False
    t = _S["thread"]
    if t is None or not t.is_alive():
        t = threading.Thread(target=_loop, daemon=True, name="virgil-ears")
        _S["thread"] = t
        t.start()
    return True
