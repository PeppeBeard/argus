"""VIRGIL's voice: the ARGUS butler, out loud. Local and private, opt-in.

OFF by default. `/voice on` in VIRGIL's chat turns it on; nothing is
installed or downloaded before that, and nothing ever leaves this PC.

ENGINES (config.json "virgil": {"voice", "voice_name", "voice_engine"})
  piper  Piper TTS (OHF-Voice/piper1-gpl, pip package piper-tts, GPL-3.0),
         CPU only. The voice model (.onnx + .onnx.json) lives in
         %APPDATA%\\Argus\\voices, never the repo. Default voice:
         en_GB-alan-medium, a calm British male.
  sapi   Windows' built-in speech (System.Speech via PowerShell): zero
         download. Default: the best en-GB voice installed, a male one
         (Microsoft George) when present.
  kokoro Kokoro-82M via kokoro-onnx (MIT; weights Apache-2.0), CPU only.
         Opt-in: `/voice engine kokoro` fetches the hash-locked packages and
         the model (~440 MB, no account) via virgil_speechkit into
         %LOCALAPPDATA%\\Argus\\models\\kokoro, never the repo. Default voice:
         bm_george (British male); any Kokoro voice name works (/voice
         bf_emma). Plays through sounddevice, so a line can be cut off
         mid-way (mute, or the push-to-talk key in virgil_ears.py).
  auto   Kokoro, else Piper, when installed with their files present, else
         SAPI. Never installs anything.
  DEFAULT is sapi. Piper is opt-in only: `/voice engine piper` sets it up in
  the background (pip install piper-tts, then the voice), progress on
  VIRGIL's tab; SAPI speaks meanwhile, and stays if the setup fails.

WHAT HE SAYS: only ERROR rulebook alarm takes and the answer to a question
the owner just asked (first ~2 sentences, source tags and unverified lines
stripped). Never rounds, briefs, warnings or chatter. One line at a time;
more than 2 waiting = the new one is dropped. Silent while the board is
locked or muted (/mute = 1 hour).

This module keeps the speaker thread, so local_ai imports it once (it is
not hot-reloaded); edits here apply on the next board start.
"""
import importlib.util
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import argus_config as _cfg
import virgil_speechkit as _kit

VOICES = _cfg.HOME / "voices"
PIPER_DEFAULT = "en_GB-alan-medium"
SAPI_PREFER = ("Microsoft George", "Microsoft Hazel Desktop", "Microsoft Hazel",
               "Microsoft Susan")
ENGINES = ("auto", "kokoro", "piper", "sapi")
KOKORO_FILES = tuple(_kit.KOKORO)          # files + checksums: virgil_speechkit
KOKORO_DEFAULT = "bm_george"
KOKORO_RE = re.compile(r"^[abefhijpz][fm]_[a-z]{2,20}$")
MUTE_FILE = _cfg.STATE_DIR / "virgil_voice.json"
MAX_WAITING = 2
SAY_CHARS = 260
MUTE_SECS = 3600
NO_WINDOW = 0x08000000
VOICE_RE = re.compile(r"^[A-Za-z0-9 ._()\-]{1,60}$")

_run = subprocess.run            # tests swap these
_popen = subprocess.Popen
_Q = queue.Queue()
_S = {"thread": None, "muted_until": 0.0, "setup": None, "spoken": 0,
      "dropped": 0, "last_err": ""}
_CUT = threading.Event()          # set = stop the line being spoken now


# ------------------------------------------------------------------ text ---
_TAG = re.compile(r"^\[(alarm|gripe|smart|board|note|memory)\]\s*")


def speakable(text, sentences=2):
    """Rail answer -> what he says: no tags, no unverified/dropped lines, no
    '(opinion)' marker, the first ~2 sentences."""
    keep = []
    for l in str(text or "").splitlines():
        l = l.strip()
        if (not l or "⚠" in l or l.startswith(("(dropped ", "checked:", "(+"))):
            continue
        keep.append(_TAG.sub("", l).replace("(opinion) ", "").strip())
    t = " ".join(keep).replace("G.R.I.P.E.", "Gripe")   # said as a word, not 5 sentences
    t = re.sub(r"[*_`#\[\]{}<>|]", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    parts = re.split(r"(?<=[.!?:])\s+", t)
    out = " ".join(parts[:sentences]).strip()
    return out[:SAY_CHARS]


# --------------------------------------------------------------- engines ---
def _ps():
    """PowerShell 7 when present: its System.Speech also sees the OneCore
    voices (Microsoft George, en-GB male); Windows PowerShell 5.1 only sees
    the old Desktop ones."""
    return shutil.which("pwsh") or "powershell"


def piper_installed():
    return any(importlib.util.find_spec(m) is not None
               for m in ("piper_tts", "piper"))


def kokoro_installed():
    return importlib.util.find_spec("kokoro_onnx") is not None


def kokoro_ready():
    """Packages in and both files at their published size (sha256 is
    checked once, at download: virgil_speechkit)."""
    return _kit.kokoro_ready()


def setup_kokoro(progress, log=print):
    """Background, opt-in only (/voice engine kokoro): hash-locked packages,
    then the two model files. SAPI speaks meanwhile and stays on failure."""
    ok = _kit.setup("kokoro", progress, log=log)
    _S["setup"] = "done" if ok else "failed"
    if ok:
        progress("Kokoro ready. From now on that's my voice, sir.")
    else:
        progress("Kokoro isn't ready; Windows' own voice stays meanwhile")
    return ok


def piper_model(name):
    p = VOICES / f"{name}.onnx"
    return p if p.is_file() and p.with_name(p.name + ".json").is_file() else None


def sapi_voices():
    """Installed System.Speech voices: [(name, culture, gender)]."""
    ps = ("Add-Type -AssemblyName System.Speech; "
          "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "$s.GetInstalledVoices() | Where-Object Enabled | ForEach-Object { "
          "$v = $_.VoiceInfo; \"$($v.Name)|$($v.Culture)|$($v.Gender)\" }")
    try:
        r = _run([_ps(), "-NoProfile", "-NonInteractive", "-Command", ps],
                 capture_output=True, text=True, timeout=20,
                 creationflags=NO_WINDOW)
        return [tuple(l.split("|")) for l in (r.stdout or "").splitlines()
                if l.count("|") == 2]
    except Exception:
        return []


def best_sapi(voices=None):
    voices = sapi_voices() if voices is None else voices
    names = [v[0] for v in voices]
    for want in SAPI_PREFER:
        if want in names:
            return want
    for n, cult, g in voices:
        if cult == "en-GB" and g == "Male":
            return n
    for n, cult, _ in voices:
        if cult == "en-GB":
            return n
    return names[0] if names else ""


def engine_for(vc):
    """('kokoro', voice) / ('piper', model path) / ('sapi', voice name) /
    (None, why)."""
    eng = vc.get("voice_engine") if vc.get("voice_engine") in ENGINES else "sapi"
    name = str(vc.get("voice_name") or "")
    if eng in ("auto", "kokoro") and kokoro_ready():
        return "kokoro", (name if KOKORO_RE.match(name) else KOKORO_DEFAULT)
    if KOKORO_RE.match(name):
        name = ""                      # a Kokoro voice name means nothing to SAPI
    if eng in ("auto", "piper"):
        pname = name if name.startswith(("en_", "de_", "fr_", "es_", "it_", "nl_", "sv_")) \
            else PIPER_DEFAULT
        m = piper_model(pname) if piper_installed() else None
        if m:
            return "piper", m
        # piper not ready (setting up, or it failed): Windows' voice stands in
    if name and not name.startswith("en_"):
        sname = name
    else:
        c = _S.get("sapi_pick")
        if not c or time.time() - c[0] > 600:      # one PowerShell probe per 10 min
            c = _S["sapi_pick"] = (time.time(), best_sapi())
        sname = c[1]
    return ("sapi", sname) if sname else (None, "no Windows voice installed")


def _speak_sapi(voice, text):
    ps = ("Add-Type -AssemblyName System.Speech; "
          "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer; "
          "if ($env:ARGUS_VOICE) { try { $s.SelectVoice($env:ARGUS_VOICE) } catch {} }; "
          "$s.Rate = -1; $s.Speak([Console]::In.ReadToEnd())")
    env = dict(os.environ, ARGUS_VOICE=voice if VOICE_RE.match(voice or "") else "")
    _run([_ps(), "-NoProfile", "-NonInteractive", "-Command", ps],
         input=text, text=True, capture_output=True, timeout=90, env=env,
         creationflags=NO_WINDOW)


def _speak_piper(model, text):
    import wave
    import winsound
    try:
        from piper_tts import PiperVoice, SynthesisConfig
    except ImportError:
        from piper import PiperVoice, SynthesisConfig     # before 1.9.0
    key = str(model)
    if _S.get("piper_key") != key:
        _S["piper"] = PiperVoice.load(key)                 # CPU (no use_cuda)
        _S["piper_key"] = key
    fd, wav = tempfile.mkstemp(suffix=".wav", prefix="virgil-")
    os.close(fd)
    try:
        with wave.open(wav, "wb") as f:
            _S["piper"].synthesize_wav(text, f, syn_config=SynthesisConfig(
                length_scale=1.08, sentence_silence=0.25))
        winsound.PlaySound(wav, winsound.SND_FILENAME)
    finally:
        try:
            os.remove(wav)
        except OSError:
            pass


def _sentences(text):
    parts = [p.strip() for p in re.split(r"(?<=[.!?;:])\s+", text) if p.strip()]
    return parts or [text]


def _speak_kokoro(voice, text):
    """Sentence by sentence: the next one is rendered while this one plays,
    and _CUT stops it within ~30 ms."""
    import sounddevice as sd
    if _S.get("kokoro") is None:
        from kokoro_onnx import Kokoro
        _S["kokoro"] = Kokoro(str(_kit.KOKORO_DIR / KOKORO_FILES[0]),
                              str(_kit.KOKORO_DIR / KOKORO_FILES[1]))
    k = _S["kokoro"]
    lang = "en-gb" if voice[:1] == "b" else "en-us"
    sents = _sentences(text)
    nxt = None
    for i, sent in enumerate(sents):
        if _CUT.is_set():
            break
        audio, sr = nxt if nxt else k.create(sent, voice=voice, speed=1.0, lang=lang)
        nxt = None
        sd.play(audio, sr)
        if i + 1 < len(sents) and not _CUT.is_set():
            nxt = k.create(sents[i + 1], voice=voice, speed=1.0, lang=lang)
        end = time.time() + len(audio) / sr + 2
        while time.time() < end and not _CUT.is_set():
            if not sd.get_stream().active:
                break
            time.sleep(0.03)
        if _CUT.is_set():
            sd.stop()
            break


def stop_speaking():
    """Cut the current line short (Kokoro; SAPI and Piper finish their line)
    and drop the lines waiting behind it."""
    _CUT.set()
    with _Q.mutex:
        _Q.queue.clear()
        _Q.unfinished_tasks = 0
        _Q.all_tasks_done.notify_all()
    sd = sys.modules.get("sounddevice")
    if sd:
        try:
            sd.stop()
        except Exception:
            pass


def speak_now(engine, target, text):
    """Blocking. Overridable in tests."""
    if engine == "kokoro":
        _speak_kokoro(target, text)
    elif engine == "piper":
        _speak_piper(target, text)
    else:
        _speak_sapi(target, text)


# ----------------------------------------------------------------- queue ---
def _worker(vcfg, unlocked, log):
    while True:
        text = _Q.get()
        try:
            if not unlocked() or time.time() < _S["muted_until"]:
                continue                     # locked / muted at play time: silent
            vc = vcfg()
            if not vc.get("voice"):
                continue
            eng, target = engine_for(vc)
            if not eng:
                _S["last_err"] = target
                continue
            _CUT.clear()
            speak_now(eng, target, text)
            _S["spoken"] += 1
        except Exception as e:
            _S["last_err"] = f"{type(e).__name__}: {e}"[:160]
            log(f"voice failed: {_S['last_err']}")
        finally:
            _Q.task_done()


def say(text, vcfg, unlocked, log=print):
    """Queue one line. False when off, muted, locked, empty or full."""
    vc = vcfg()
    if not vc.get("voice") or time.time() < _S["muted_until"] or not unlocked():
        return False
    text = str(text or "").strip()
    if not text:
        return False
    if _Q.qsize() >= MAX_WAITING:
        _S["dropped"] += 1
        return False
    t = _S["thread"]
    if t is None or not t.is_alive():
        t = threading.Thread(target=_worker, args=(vcfg, unlocked, log),
                             daemon=True, name="virgil-voice")
        _S["thread"] = t
        t.start()
    _Q.put(text)
    return True


def _save_mute():
    try:
        import json
        u = _S["muted_until"]
        MUTE_FILE.parent.mkdir(parents=True, exist_ok=True)
        MUTE_FILE.write_text(json.dumps(
            {"muted_until": "forever" if u == float("inf") else u}), encoding="utf-8")
    except Exception:
        pass


def _load_mute():
    try:
        import json
        u = json.loads(MUTE_FILE.read_text(encoding="utf-8")).get("muted_until", 0)
        _S["muted_until"] = float("inf") if u == "forever" else float(u or 0)
    except Exception:
        pass


def mute(secs=MUTE_SECS):
    """secs=None: muted until unmute() (the rail toggle). Survives a restart."""
    _S["muted_until"] = float("inf") if secs is None else time.time() + secs
    _save_mute()
    stop_speaking()


def unmute():
    _S["muted_until"] = 0.0
    _save_mute()


def toggle_mute():
    """The rail's MUTE chip and /mute: flips muted <-> unmuted. True = muted now."""
    if muted():
        unmute()
        return False
    mute(None)
    return True


def muted():
    return time.time() < _S["muted_until"]


_load_mute()


# ------------------------------------------------------- first-time setup ---
def setup_piper(name, progress, log=print):
    """Background: pip install piper-tts (if missing), then download the
    voice into VOICES. progress(line) posts to VIRGIL's tab. Returns ok."""
    if _S["setup"] == "running":
        return False
    _S["setup"] = "running"
    try:
        if not piper_installed():
            progress("installing Piper (pip install piper-tts, CPU only)...")
            r = _run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                      "--no-input", "piper-tts"], capture_output=True, text=True,
                     timeout=900, creationflags=NO_WINDOW)
            importlib.invalidate_caches()
            if r.returncode != 0 or not piper_installed():
                tail = ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1]
                progress(f"Piper didn't install ({tail[:120]}); staying on Windows voices")
                _S["setup"] = "failed"
                return False
            progress("Piper installed")
        if not piper_model(name):
            VOICES.mkdir(parents=True, exist_ok=True)
            progress(f"downloading voice {name} into your ARGUS folder...")
            mod = "piper_tts.download_voices" if importlib.util.find_spec("piper_tts") \
                else "piper.download_voices"
            r = _run([sys.executable, "-m", mod, name, "--data-dir", str(VOICES)],
                     capture_output=True, text=True, timeout=900,
                     creationflags=NO_WINDOW)
            if r.returncode != 0 or not piper_model(name):
                tail = ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1]
                progress(f"voice download failed ({tail[:120]}); staying on Windows voices")
                _S["setup"] = "failed"
                return False
        progress(f"Piper ready: {name}. From now on that's my voice, sir.")
        _S["setup"] = "done"
        return True
    except Exception as e:
        progress(f"Piper setup failed ({type(e).__name__}); staying on Windows voices")
        log(f"voice setup failed: {e!r}")
        _S["setup"] = "failed"
        return False
