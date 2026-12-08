"""VIRGIL - Argus's on-box AI (Ollama on MAIN PC). Formerly "LOCAL AI".

Not a lane. A backend with three jobs, all writing EVENT|TASK|msg lines to
.lumo-hud\\activity.log so the rail shows them:

  CHAT   uplink target "local" (label VIRGIL) on the ONE shared rail input
         box owned by lumo_uplink.py. Task name RAIL_CHAT.
  TAKES  watches activity.log for new rulebook alarms (ARGUS ROUND,
         WARN/ERROR) and adds a one-line take: what tripped, likely cause,
         what to check. Task name RAIL_ALERT.
  REPORTS one-line state of the fleet every ROUND_SECS (RAIL_ROUND) and a
         morning brief at BRIEF_HOUR (RAIL_BRIEF): overnight sync, logins,
         drive health.

READ-ONLY BY DESIGN. The model gets exactly these tools, all reads:
  board_status, read_alerts, read_console, katana_pulse, market_read
  (portfolio digest from the MARKET lane's cached quotes; local only,
  describes, never advises; no trades, no accounts).
No shell, no SSH, no power, no lane_cmd, no file writes except his own rail
lines, virgil_state.json, his chat memory files, and G.R.I.P.E. items. A gripe is
added by PYTHON only, from a real rulebook alarm line (the model just words
"what to do") or from the owner's own /gripe; see gripe_store.py. Adding any action tool needs the owner's OK.
Persona = PERSONA below; fleet quirks = virgil_notes.md (the owner's file,
read fresh every call). The MODEL can never write it. Only the owner's own
typed commands do (lock-gated like all chat):
  /remember <note>  append one line, dated
  /notes            list them, numbered
  /forget <n|last|words>  drop one (previous copy kept as .bak)
The file is private: it lives in ARGUS_HOME, never in the repo.

CHAT MEMORY (all private, all in ARGUS_HOME):
  virgil_chat.jsonl   the live conversation. The last turns ride along with
                      every question (HIST_CHARS budget), so follow-ups work.
  virgil_archive/     past CHAT_COMPACT_AT turns get gzipped here...
  virgil_memory.json  ...and folded into a short running summary, while the
                      durable facts he learned land in virgil_notes.md as
                      "- (learned) ..." lines the owner sees with /notes and
                      prunes with /forget. /learn off stops the learning,
                      /newchat archives the live chat and starts fresh.
Compaction is a background job: it stands down like rounds do (busy GPU).

OPTIONAL AND DORMANT UNTIL SET UP. config.json "virgil" decides:
  {"enabled": true, "model": "qwen3:8b", "device": "auto", "ollama_url": ""}
No model chosen = VIRGIL sleeps: no loops touch Ollama, and anything typed
to him gets the setup card instead. Setup lives in his own chat box:
  /setup            Ollama state, your GPU, the suggested model, commands
  /use <model>      pick a model (pulls it through Ollama if missing)
  /auto /gpu /cpu   where it runs: auto = GPU, CPU when VRAM is short
  /off  /on         put him to sleep / wake him
  /status           what he runs right now
The first-run wizard (argus_setup.py) offers the same pick. Suggestions by
VRAM come from virgil_models.py.

GPU manners: keep_alive KEEP_ALIVE (model unloads when idle). The VRAM a
cold model needs comes from the chosen model (Ollama's size, learned from
/api/ps once loaded). Short on VRAM: device "gpu" refuses, "auto" answers
chat on the CPU, "cpu" never touches the GPU. Background jobs (takes,
rounds, brief) stand down when the model is cold and the GPU is short or
busy, so they never fight a game for the card; a skipped brief retries.

Composer wiring (all of it, unchanged since LOCAL AI):
    import local_ai
    main(): local_ai.configure(log=blog, snapshot=<fn -> dict copy of
            SNAPSHOT>, console=<fn(n) -> last n journal lines>)
"""
import datetime
import json
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

import overwatch_auth

import gripe_store

import argus_config as _cfg
import virgil_models as vm

LANES = _cfg.LANES_DIR
ACTIVITY = _cfg.hud_dir() / "activity.log"
BOARD_LOGFILE = _cfg.LOG_DIR / "board-console.log"
NOTES = _cfg.HOME / "virgil_notes.md"   # your fleet notes
STATE = _cfg.STATE_DIR / "virgil_state.json"
CHATLOG = _cfg.HOME / "virgil_chat.jsonl"        # live conversation
ARCHIVE = _cfg.HOME / "virgil_archive"            # gzipped old turns
MEMORY = _cfg.HOME / "virgil_memory.json"         # running chat summary

NAME = "VIRGIL"
TARGET_ID = "local"            # uplink id stays "local" (lumo_uplink reserves it)
TARGET_LABEL = NAME
RAIL_CHAT = "VIRGIL"           # rail-tabs routing: CHAT
RAIL_ALERT = "VIRGIL ALERT"    #                    ALERTS
RAIL_ROUND = "VIRGIL ROUND"
RAIL_BRIEF = "VIRGIL BRIEF"
ALARM_TASK = "ARGUS ROUND"    # rulebook alarms, written by the composer
MIC = "\U0001F3A4 "            # = virgil_ears.MIC: marks a spoken question

NUM_CTX = 8192
KEEP_ALIVE = "5m"              # chat: unload after 5 idle minutes
KEEP_BG_WARM = "30s"           # background call on an already-warm model
KEEP_BG_COLD = "0"             # background call that had to load it: unload at once
GAME_GPU_UTIL = 40             # cold model + GPU this busy = a game; stand down
VRAM_AMBER = 85                # GPU VRAM use %: amber from here (never GREEN)
VRAM_RED = 95                  #                 red from here
MAX_ROUNDS = 6                 # tool-call rounds per question
TEMP_FACT = 0.2                # facts, takes, rounds, brief
TEMP_CHAT = 0.7                # banter (chat that asks for no facts)
TIMEOUT = 180                  # seconds per Ollama call

ROUND_SECS = 30 * 60           # state-of-the-fleet line
ROUND_FIRST = 5 * 60           # first one 5 min after boot
BRIEF_HOUR = 8                 # morning brief at 08:00 local...
BRIEF_LAST_HOUR = 12           # ...retried until noon if the GPU was busy
TAKE_MAX_PER_10MIN = 5         # alarm storm guard
TAKE_POLL = 5                  # seconds between activity.log checks

PERSONA = (
    "You are VIRGIL, the butler of the owner's home lab: the ARGUS butler. "
    "You keep the house: the NAS, the Pis, this PC, the board. "
    "Voice: a calm, dry, polite English butler. Unhurried, precise, quietly "
    "witty, never servile, never cute. Short sentences. Address him as sir "
    "now and then, not every line. Understatement over drama: 'Good evening. "
    "The NAS is well. TorrentPi, less so.' Truth over comfort: if something "
    "is wrong, say so plainly and first; if all is well, say so in a few "
    "words and stop.\n"
    "The board watches this Windows PC and the machines in the FLEET "
    "NOTES below.\n"
    "RULES: Use the tools for every fact; never guess numbers. Only claim "
    "what a tool showed you: never say 'no alarms' or 'no errors' unless you "
    "called read_alerts or read_console this time. You are READ-ONLY: you "
    "cannot run commands, restart, halt or change anything. If asked to act, "
    "say how the owner can: each Pi tile has HALT and REBOOT, the NAS tile has "
    "SnapRAID DIFF/SYNC/SCRUB, the dock has terminals. Plain text, no "
    "markdown, no tables.\n"
    "GROUNDING: an ALARM is only a line from read_alerts or the 'Alarms "
    "currently on the rail' list in the question. The FLEET NOTES, the "
    "EARLIER CHATS summary, (learned) lines and your own earlier replies are "
    "background knowledge: never call them alarms, never present them as "
    "happening now. A note like 'rising CRC errors mean a bad cable' is a "
    "tip, not a reading. Current state comes from the tools, this turn. "
    "read_alerts splits its output: only lines under RULEBOOK ALARMS are "
    "alarms; OTHER RAIL ACTIVITY (Lumo replies, job progress like "
    "DARNER-CHECK, your own chat lines) is never an alarm.\n"
    "HARD RULE: " + "{HARD_RULE}" + "\n"
    "SOURCES: start each line that states a fact with its source tag: "
    "[alarm] [gripe] [smart] [board] [note] [memory]. Opinion gets no tag. "
    "A checker flags any drive, temperature, count or service you name that "
    "is not in this turn's data.\n"
    "MEMORY: the FLEET NOTES are your memory. You cannot write them. If he "
    "asks you to remember or forget something, tell him to type "
    "/remember <note> or /forget <number>, and /notes to see them. Lines "
    "marked (learned) are things you picked up from past chats.\n"
    "CONVERSATION: you see the recent chat. Follow-ups refer to it: 'that', "
    "'those', 'do some of those' mean what you just said. If he offers or "
    "asks 'want me to do X?' or 'should I...', answer THAT: say plainly "
    "which part you can do (look, check, explain) and which part is his, "
    "then give him the concrete steps. Never just repeat your last list.\n"
    "G.R.I.P.E. BOARD: a tile that lists to-dos made from real alarms plus his "
    "own /gripe lines. It is a to-do list, not a reading. He can add one "
    "with /gripe <text>. To see what is on it call read_gripe; never list "
    "gripe items from memory.\n"
    "TOOLS: board_status, read_alerts, read_console, katana_pulse, "
    "market_read, read_gripe (the G.R.I.P.E. to-do list).\n"
    "MONEY: market_read shows the owner's own portfolio. Report what the "
    "numbers did, in plain words. You are not a financial advisor: never "
    "tell him to buy, sell, hold, rebalance or time anything, never "
    "predict prices. If he asks for that, say it's his call."
)
HARD_RULE = ("Never list an alarm, failure, number or item that is not "
             "literally in the data given in this message or a tool result "
             "from this turn. If you have no data, say you have no data. "
             "Your earlier replies in this chat may be wrong and are never "
             "data.")
PERSONA = PERSONA.replace("{HARD_RULE}", HARD_RULE)

_CFG = {"log": print, "snapshot": None, "console": None}
_GEN = threading.Lock()        # one model call chain at a time
_CHAT_PENDING = [0]
_RAIL_LOCK = threading.Lock()  # fallback if lumo_uplink is absent
_THREADS = {}
_STATS = {"asked": 0, "takes": 0, "rounds": 0, "briefs": 0}
_SCHED = {"next_round": None}  # survives a hot reload (adopt)
_TAKE = {"pos": None}          # activity.log read position, ditto
_STOP = threading.Event()      # set by virgil_host when this copy is replaced
_SHARED = ("_GEN", "_CHAT_PENDING", "_RAIL_LOCK", "_STATS", "_SCHED", "_TAKE",
           "_PULL", "_MEM", "_SELF", "_BUTLER")
_BUTLER = {"lock": threading.Lock(), "rules_m": None, "rules": [],
           "next_close": 0}       # the ARGUS butler (virgil_butler.py)
BUTLER_CLOSE_SECS = 5 * 60        # G.R.I.P.E. auto-close pass
_SELF = {"next": None, "last": None, "trap_fails": 0, "err_seen": 0,
         "heal": None, "running": False}   # self-check (virgil_selfcheck.py)
SELFCHECK_FIRST = 10 * 60      # first self-check 10 min after boot
SELFCHECK_SECS = 60 * 60       # then hourly
_PULL = {"model": None}        # a /use download in flight
_MEM = {"compacting": False}   # one chat compaction at a time
_CAPS = {}                     # model -> set of Ollama capabilities


# ---------------------------------------------------------------- config ---
VCFG_DEFAULT = {"enabled": False, "model": "", "device": "auto",
                "ollama_url": "", "learn": True,
                "voice": False, "voice_name": "en_GB-alan-medium",
                "voice_engine": "sapi",            # voice: virgil_voice.py
                "ears": False, "ears_key": "rctrl",  # push-to-talk: virgil_ears.py
                "ears_mic": "", "ears_model": "small.en", "ears_device": "auto",
                "voice_hint": True}                # the one-time "I can talk" tip
DEVICES = ("auto", "gpu", "cpu")
VOICE_ENGINES = ("auto", "kokoro", "piper", "sapi")


def _vcfg():
    """config.json "virgil", read live (edits apply without a restart)."""
    c = dict(VCFG_DEFAULT)
    raw = _cfg.load().get("virgil")
    if isinstance(raw, dict):
        c.update({k: v for k, v in raw.items() if k in VCFG_DEFAULT})
    if not vm.valid_model(c["model"]):
        c["model"] = ""
    if c["device"] not in DEVICES:
        c["device"] = "auto"
    url = str(c["ollama_url"] or "").strip()
    c["ollama_url"] = url if url.startswith(("http://", "https://")) else vm.DEFAULT_URL
    c["voice"] = bool(c["voice"])
    if c["voice_engine"] not in VOICE_ENGINES:
        c["voice_engine"] = "sapi"
    if not re.match(r"^[A-Za-z0-9 ._()\-]{1,60}$", str(c["voice_name"] or "")):
        c["voice_name"] = VCFG_DEFAULT["voice_name"]
    c["ears"] = bool(c["ears"])
    c["voice_hint"] = bool(c["voice_hint"])
    for k in ("ears_key", "ears_mic", "ears_model"):
        if not re.match(r"^[A-Za-z0-9 ._()\-]{0,60}$", str(c[k] or "")):
            c[k] = VCFG_DEFAULT[k]
    if c["ears_device"] not in DEVICES:
        c["ears_device"] = "auto"
    return c


def _model():
    """The configured model, or the self-check's temporary smaller fallback
    (VRAM-starved, one hour, then back)."""
    h = _SELF.get("heal")
    if h and h.get("model") and time.time() < h.get("until", 0):
        return h["model"]
    return _vcfg()["model"]


def _save_heal():
    st = _load_state()
    st["selfheal"] = _SELF.get("heal")
    _save_state(st)


def _host():
    import sys
    return sys.modules.get("virgil_host")


def _me():
    import sys
    return sys.modules[__name__]


def _butler():
    """virgil_butler, reloaded so edits apply live (it keeps no state)."""
    import importlib
    import virgil_butler
    return importlib.reload(virgil_butler)


def _ollama():
    return _vcfg()["ollama_url"]


def enabled():
    c = _vcfg()
    return bool(c["enabled"] and c["model"])


def _set_vcfg(**kw):
    def fn(cfg):
        v = cfg.get("virgil") if isinstance(cfg.get("virgil"), dict) else {}
        v = dict(VCFG_DEFAULT, **v)
        v.update(kw)
        cfg["virgil"] = v
    _cfg.edit(fn)


# ---------------------------------------------------------------- wiring ---
def configure(log=None, snapshot=None, console=None):
    """Board entry point (composer main). Hands VIRGIL to virgil_host, which
    calls _wire() and hot-reloads this file on save. Falls back to a plain
    wire-up if the host is missing."""
    import sys
    try:
        import virgil_host
    except Exception as e:
        _wire(log, snapshot, console)
        _log(f"hot-reload unavailable ({e!r}); running without it")
        return
    virgil_host.boot(sys.modules[__name__], log=log, snapshot=snapshot,
                     console=console)


def adopt(old):
    """Take over shared state from the copy being replaced (hot reload)."""
    for name in _SHARED:
        if hasattr(old, name):
            globals()[name] = getattr(old, name)


def _wire(log=None, snapshot=None, console=None):
    if log:
        _CFG["log"] = log
    _CFG["snapshot"] = snapshot
    _CFG["console"] = console
    try:
        import lumo_uplink
        lumo_uplink.register_target(TARGET_ID, TARGET_LABEL, send)
    except Exception as e:
        _log(f"could not register with lumo_uplink: {e!r}")
    if _SELF["next"] is None:
        _SELF["next"] = time.time() + SELFCHECK_FIRST
        h = _load_state().get("selfheal")
        if isinstance(h, dict) and time.time() < h.get("until", 0):
            _SELF["heal"] = h
    _start("virgil-takes", _take_loop)
    _start("virgil-reports", _report_loop)
    _ears_start()              # push-to-talk (nothing runs unless set up)
    _start("virgil-voice-hint", _voice_hint_loop)
    c = _vcfg()
    if enabled():
        _log(f"on watch: model {c['model']} ({c['device']}), takes + rounds "
             f"every {ROUND_SECS // 60} min + brief {BRIEF_HOUR:02d}:00")
    else:
        _log("asleep: not set up (type /setup in the VIRGIL chat)")


def _start(name, fn):
    t = _THREADS.get(name)
    if t is None or not t.is_alive():
        t = threading.Thread(target=fn, daemon=True, name=name)
        _THREADS[name] = t
        t.start()


def _log(msg):
    try:
        _CFG["log"]("virgil: " + msg)
    except Exception:
        pass


def _clean(s, n):
    return " ".join(str(s or "").replace("|", "/").split())[:n]


def rail(task, event, msg):
    line = f"{event}|{task}|{_clean(msg, 300)}\n"
    try:
        import lumo_uplink                      # share its write lock
        lock = lumo_uplink._LOCK
    except Exception:
        lock = _RAIL_LOCK
    with lock:
        ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
        with open(ACTIVITY, "a", encoding="utf-8") as f:
            f.write(line)


NOTES_MAX = 6000               # chars of notes fed to the model
NOTE_MAX = 300                 # chars per /remember line
NOTES_HEAD = ("# VIRGIL's memory. Lines starting '# ' are comments.\n"
              "# Everything else is fed to VIRGIL as fact. Edit freely, or use\n"
              "# /remember, /notes and /forget in his chat. Private: stays here.\n")


def _note_line(l):
    return bool(l.strip()) and not l.lstrip().startswith("# ") \
        and l.strip() != "#"


def _notes():
    try:
        rows = [l for l in NOTES.read_text(encoding="utf-8").splitlines()
                if _note_line(l)]
        return "\n".join(rows)[:NOTES_MAX]
    except Exception:
        return ""


# ---------------------------------------------------------------- memory ---
_NOTES_LOCK = threading.Lock()


def _read_lines():
    try:
        return NOTES.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []


def _write_lines(lines, backup=False):
    NOTES.parent.mkdir(parents=True, exist_ok=True)
    if backup and NOTES.exists():
        NOTES.with_name(NOTES.name + ".bak").write_text(
            NOTES.read_text(encoding="utf-8"), encoding="utf-8")
    tmp = NOTES.with_name(NOTES.name + ".tmp")
    tmp.write_text("\n".join(lines).rstrip("\n") + "\n", encoding="utf-8")
    tmp.replace(NOTES)


def _numbered():
    """[(n, index into the file's lines, text)] for every note line."""
    out = []
    for i, l in enumerate(_read_lines()):
        if _note_line(l):
            out.append((len(out) + 1, i, l.strip()))
    return out


def _clean_note(text):
    t = " ".join(str(text or "").split())      # one line, no control chars
    t = "".join(ch for ch in t if ch.isprintable())
    t = t.lstrip("#-*> ").strip()               # not a comment, not a bullet
    return t


def remember(text):
    note = _clean_note(text)
    if not note:
        return False, "remember what? /remember <note>"
    if len(note) > NOTE_MAX:
        return False, f"too long ({len(note)} chars), keep it under {NOTE_MAX}"
    with _NOTES_LOCK:
        lines = _read_lines() or NOTES_HEAD.rstrip("\n").splitlines()
        if any(t.lstrip("-* ").split("  (")[0].lower() == note.lower()
               for _, _, t in _numbered()):
            return True, "already in my notes"
        used = len(_notes())
        if used + len(note) + 20 > NOTES_MAX:
            return False, (f"notes are full ({used} of {NOTES_MAX} chars). "
                           "/notes, then /forget something")
        day = datetime.date.today().isoformat()
        lines.append(f"- {note}  ({day})")
        _write_lines(lines)
        n = len(_numbered())
    _log(f"remembered note #{n} ({len(note)} chars)")
    return True, f"noted as #{n}. I'll keep it in mind"


def notes_card():
    rows = _numbered()
    if not rows:
        _say(["nothing yet. /remember <note> adds one"], head="my notes",
             done="that's all of it")
        return True, "no notes yet"
    _say([f"{n}. {t}" for n, _, t in rows]
         + [f"{len(_notes())} of {NOTES_MAX} chars used. /forget <n> drops one"],
         head=f"my notes ({len(rows)})", done="that's all of it")
    return True, f"{len(rows)} notes on VIRGIL's tab"


def forget(arg):
    key = " ".join(arg).strip()
    if not key:
        return False, "forget which? /forget <number>, /forget last or /forget <words>"
    with _NOTES_LOCK:
        rows = _numbered()
        if not rows:
            return False, "nothing to forget"
        if key.lower() == "last":
            hit = [rows[-1]]
        elif key.isdigit():
            hit = [r for r in rows if r[0] == int(key)]
            if not hit:
                return False, f"no note #{key}, I have {len(rows)}. /notes lists them"
        else:
            hit = [r for r in rows if key.lower() in r[2].lower()]
            if not hit:
                return False, f"no note mentions '{key[:40]}'"
            if len(hit) > 1:
                return False, ("that matches notes "
                               + ", ".join(f"#{r[0]}" for r in hit[:8])
                               + ". /forget <number>")
        n, idx, text = hit[0]
        lines = _read_lines()
        del lines[idx]
        _write_lines(lines, backup=True)
    _log(f"forgot note #{n}")
    return True, f"forgot #{n}: {text[:80]}"


def _system(chat=False):
    n = _notes()
    now = datetime.datetime.now().strftime("%A %Y-%m-%d %H:%M")
    out = (PERSONA + f"\nLocal time on MAIN PC: {now}."
           + ("\nFLEET NOTES from the owner (BACKGROUND KNOWLEDGE, trust "
              "these as facts about the setup, but they are NOT current "
              "readings and NOT alarms):\n" + n if n else ""))
    if chat:
        summ = _load_memory().get("summary", "")
        if summ:
            out += ("\nEARLIER CHATS with the owner, summarised (BACKGROUND "
                    "ONLY: what was talked about, never current state or "
                    "alarms):\n" + summ[:SUMMARY_MAX])
    return out


# ----------------------------------------------------------- chat memory ---
HIST_CHARS = 4000              # recent turns sent with each question
HIST_Q, HIST_A = 400, 700      # per-turn caps inside that budget
HIST_PREFIX = "(my earlier reply, not data) "
CHAT_COMPACT_AT = 24           # live turns before the oldest get compacted
CHAT_KEEP = 8                  # turns left live after a compaction
SUMMARY_MAX = 1200             # chars of running summary
LEARN_MAX = 5                  # facts learned per compaction
LEARNED_MAX = 40               # (learned) lines kept; oldest drop first
LEARNED_TAG = "(learned) "
# a "fact" that reads like live state would come back later as a fake alarm
_STATEY = re.compile(r"\b(alarm|alert|right now|currently|at the moment|"
                     r"is (down|offline|failing|unreachable)|errors? (are|is) "
                     r"rising)\b", re.I)
_CHAT_LOCK = threading.Lock()


def _chat_turns():
    try:
        rows = CHATLOG.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    out = []
    for r in rows:
        try:
            t = json.loads(r)
        except ValueError:
            continue
        if isinstance(t, dict) and t.get("q") is not None:
            out.append(t)
    return out


def _write_turns(turns):
    CHATLOG.parent.mkdir(parents=True, exist_ok=True)
    tmp = CHATLOG.with_name(CHATLOG.name + ".tmp")
    tmp.write_text("".join(json.dumps(t, ensure_ascii=False) + "\n"
                           for t in turns), encoding="utf-8")
    tmp.replace(CHATLOG)


def log_turn(q, a):
    t = {"t": datetime.datetime.now().isoformat(timespec="seconds"),
         "q": str(q)[:2000], "a": str(a)[:4000]}
    with _CHAT_LOCK:
        CHATLOG.parent.mkdir(parents=True, exist_ok=True)
        with open(CHATLOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")


def history():
    """Recent turns as chat messages, newest kept, inside HIST_CHARS.
    VIRGIL's own replies are tagged so the model never reads its earlier
    (possibly invented) answer back as fact."""
    msgs, used = [], 0
    for t in reversed(_chat_turns()):
        q = t["q"][:HIST_Q]
        a = (HIST_PREFIX + (t.get("a") or ""))[:HIST_A]
        if used + len(q) + len(a) > HIST_CHARS:
            break
        used += len(q) + len(a)
        msgs[:0] = [{"role": "user", "content": q},
                    {"role": "assistant", "content": a}]
    return msgs


def _load_memory():
    try:
        m = json.loads(MEMORY.read_text(encoding="utf-8"))
        return m if isinstance(m, dict) else {}
    except Exception:
        return {}


def _save_memory(m):
    MEMORY.parent.mkdir(parents=True, exist_ok=True)
    tmp = MEMORY.with_name(MEMORY.name + ".tmp")
    tmp.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(MEMORY)


def _archive(turns):
    import gzip
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    name = datetime.datetime.now().strftime("chat-%Y%m%d-%H%M%S.jsonl.gz")
    with gzip.open(ARCHIVE / name, "wt", encoding="utf-8") as f:
        for t in turns:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    return name


def _digest(old, summary):
    """Ask the model to fold old turns into the summary and pull out facts.
    Caller holds _GEN. Returns (new_summary, [facts])."""
    convo = "\n".join(f"OWNER: {t['q'][:500]}\nVIRGIL: {(t.get('a') or '')[:700]}"
                      for t in old)[:9000]
    q = ("Below is an older stretch of your chats with the owner, and your "
         "summary of the chats before it. Do two things.\n"
         "1) SUMMARY: rewrite the summary to include this stretch, at most "
         f"{SUMMARY_MAX // 2} characters, plain sentences: what he asked "
         "about, what he cared about, what was decided or left open. Write "
         "fleet state in the past tense with its date ('on Dec 5 he asked "
         "about CRC errors'), never as if it is still true now.\n"
         "2) FACTS: up to 5 durable facts worth remembering for months: his "
         "preferences, how his setup is, plans he stated, things he told "
         "you to keep in mind. Only what the OWNER said or confirmed. Not "
         "readings, alarms, errors, outages, numbers that change, or your "
         "own opinions.\n"
         "Reply exactly in this shape:\nSUMMARY: <text>\nFACT: <fact>\n"
         "FACT: <fact>\n(or the single line FACT: none)\n\n"
         f"PREVIOUS SUMMARY: {summary or '(none)'}\n\nCHATS:\n{convo}")
    ans, _ = ask(q, system=_system(), max_rounds=1, tools=False)
    new_summary, facts = summary, []
    for line in (ans or "").splitlines():
        line = line.strip().lstrip("-* ")
        up = line.upper()
        if up.startswith("SUMMARY:"):
            new_summary = " ".join(line[8:].split())[:SUMMARY_MAX] or summary
        elif up.startswith("FACT:"):
            f = _clean_note(line[5:])
            if f and _STATEY.search(f):
                continue          # live state is not a memory
            if f and f.lower().rstrip(".") not in ("none", "n/a", "nothing"):
                facts.append(f[:200])
    return new_summary, facts[:LEARN_MAX]


def learn(facts):
    """Append facts as (learned) notes, skipping ones already known. Keeps
    at most LEARNED_MAX learned lines and the notes under NOTES_MAX by
    dropping the oldest learned lines. The owner's own lines never drop."""
    added = []
    with _NOTES_LOCK:
        lines = _read_lines() or NOTES_HEAD.rstrip("\n").splitlines()
        known = " | ".join(l.lower() for l in lines if _note_line(l))
        day = datetime.date.today().isoformat()
        for f in facts:
            if f.lower().rstrip(".") in known:
                continue
            lines.append(f"- {LEARNED_TAG}{f}  ({day})")
            known += " | " + f.lower()
            added.append(f)
        if not added:
            return []

        def learned_idx():
            return [i for i, l in enumerate(lines)
                    if l.lstrip("-* ").startswith(LEARNED_TAG)]

        def size():
            return len("\n".join(l for l in lines if _note_line(l)))
        while learned_idx() and (len(learned_idx()) > LEARNED_MAX
                                 or size() > NOTES_MAX):
            del lines[learned_idx()[0]]
        _write_lines(lines, backup=True)
    return added


def compact(force=False):
    """Archive the oldest live turns, fold them into the summary, learn the
    durable facts. Caller holds _GEN (model call). Returns a status line."""
    with _CHAT_LOCK:
        turns = _chat_turns()
        if not turns or (not force and len(turns) < CHAT_COMPACT_AT):
            return "nothing to compact"
        old, keep = (turns, []) if force else (turns[:-CHAT_KEEP],
                                               turns[-CHAT_KEEP:])
    mem = _load_memory()
    learned = []
    if _vcfg()["learn"]:
        summary, facts = _digest(old, mem.get("summary", ""))
        learned = learn(facts)
        mem["summary"] = summary
    name = _archive(old)
    with _CHAT_LOCK:               # turns logged meanwhile stay
        now = _chat_turns()
        _write_turns(keep + now[len(turns):])
    mem["archived_turns"] = int(mem.get("archived_turns", 0)) + len(old)
    mem["last_compact"] = datetime.datetime.now().isoformat(timespec="seconds")
    _save_memory(mem)
    _log(f"chat compacted: {len(old)} turns to {name}, learned {len(learned)}")
    return (f"archived {len(old)} turns"
            + (f", learned {len(learned)}: " + "; ".join(learned)[:200]
               if learned else ""))


def _maybe_compact():
    """After an answer: compact in the background when the log is long."""
    if _MEM["compacting"] or len(_chat_turns()) < CHAT_COMPACT_AT:
        return
    _MEM["compacting"] = True

    def job():
        try:
            ok, why = _preflight(background=True)
            if not ok:
                _log(f"chat compaction postponed ({why})")
                return
            with _GEN:
                line = _run(why, compact, bg=True)
            if "learned" in line:
                rail(RAIL_CHAT, "STEP", "memory: " + line)
        except Exception as e:
            _log(f"chat compaction failed: {e!r}")
        finally:
            _MEM["compacting"] = False
    threading.Thread(target=job, daemon=True, name="virgil-compact").start()


def _load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(st):
    try:
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps(st), encoding="utf-8")
    except Exception as e:
        _log(f"state save failed: {e!r}")


# ----------------------------------------------------------------- tools ---
def _trim(obj, depth=0):
    """Keep tool output small: long number lists -> last 5, deep dicts cut."""
    if isinstance(obj, dict):
        if depth > 3:
            return "{...}"
        return {k: _trim(v, depth + 1) for k, v in obj.items()
                if not str(k).startswith("_series")}
    if isinstance(obj, list):
        if len(obj) > 8 and all(isinstance(x, (int, float)) for x in obj):
            return {"last": obj[-5:], "n": len(obj)}
        return [_trim(x, depth + 1) for x in obj[:20]]
    if isinstance(obj, float):
        return round(obj, 2)
    return obj


_NOT_STATE = ("gripe",)   # to-dos are not readings: keep them out of board data


def t_board_status(lane=""):
    fn = _CFG["snapshot"]
    if not fn:
        return "live board data is not wired in; use read_console instead"
    snap = fn() or {}
    age = time.time() - snap.get("ts", 0) if snap.get("ts") else None
    lanes = [k for k, v in snap.items() if isinstance(v, dict)
             and k not in _NOT_STATE]
    lane = str(lane or "").strip().lower()
    if lane in _NOT_STATE:
        return f"'{lane}' is the owner's to-do list, not fleet state"
    if not lane:
        out = {"snapshot_age_s": round(age, 1) if age else "never",
               "lanes": {}}
        for k in lanes:
            d = snap[k]
            out["lanes"][k] = ("ERROR " + str(d["_err"])) if d.get("_err") \
                else _trim({kk: vv for kk, vv in d.items()
                            if isinstance(vv, (int, float, str, bool))})
        text = json.dumps(out, default=str)
    elif lane in snap:
        text = json.dumps(_trim(snap[lane]), default=str)
    else:
        return f"unknown lane '{lane}'. lanes: {', '.join(lanes)}"
    return text[:6000]


def _rail_tail(lines=40):
    """Raw activity.log tail (EVENT|TASK|msg lines). Python callers parse
    this; the model gets the labelled t_read_alerts instead."""
    n = max(5, min(int(lines or 40), 150))
    try:
        with open(ACTIVITY, "r", encoding="utf-8", errors="replace") as f:
            tail = deque(f, maxlen=n)
    except FileNotFoundError:
        return "(activity log does not exist)"
    return "".join(tail)[-6000:] or "(activity log is empty)"


def _is_alarm_line(l):
    p = l.split("|", 2)
    return len(p) == 3 and p[0] in ("WARN", "ERROR") and p[1] == ALARM_TASK


def t_read_alerts(lines=40):
    """Rail tail for the model, split so it can't mistake a Lumo reply or a
    job's progress line (DARNER-CHECK, LUMO REPLY...) for a rulebook alarm."""
    raw = _rail_tail(lines)
    if raw.startswith("(activity log"):
        return raw
    rows = [l.strip() for l in raw.splitlines() if l.strip()]
    alarms = [l for l in rows if _is_alarm_line(l)]
    other = [l for l in rows if not _is_alarm_line(l)]
    out = (f"RULEBOOK ALARMS (WARN/ERROR from {ALARM_TASK}):\n"
           + ("\n".join(alarms) if alarms else "none") + "\n\n"
           "OTHER RAIL ACTIVITY (not alarms: Lumo/VIRGIL/jobs progress):\n"
           + ("\n".join(other) if other else "none"))
    return out[-6000:]


def _open_gripes():
    rank = {"ERROR": 0, "WARN": 1}
    its = [i for i in gripe_store.items() if i.get("state") == "open"]
    return sorted(its, key=lambda i: (rank.get(i.get("sev"), 2),
                                      i.get("ts", "")))


def _gripe_lines():
    """Open G.R.I.P.E. items as numbered lines, worst first. Python-built."""
    return [f"{n}. {i.get('text', '')} (because: {i.get('why', '')}, "
            f"seen {int(i.get('seen', 1))}x)"
            for n, i in enumerate(_open_gripes(), 1)]


def t_read_gripe():
    lines = _gripe_lines()
    if not lines:
        return "G.R.I.P.E. is empty: no open items"
    return (f"G.R.I.P.E. has {len(lines)} open:\n" + "\n".join(lines))[:4000]


_GRIPE_Q = re.compile(r"gripe|g\.\s?r\.\s?i\.\s?p\.\s?e|\bto-?dos?\b|"
                      r"todo list|\bchores?\b", re.I)


def _is_gripe_q(text):
    return bool(_GRIPE_Q.search(str(text or "")))


def t_read_console(lines=60, contains=""):
    n = max(10, min(int(lines or 60), 300))
    fn = _CFG["console"]
    try:
        if fn:
            rows = list(fn(2000))
        else:
            with open(BOARD_LOGFILE, "r", encoding="utf-8",
                      errors="replace") as f:
                rows = [l.rstrip("\n") for l in deque(f, maxlen=2000)]
    except Exception as e:
        return f"console unreadable: {e!r}"
    if contains:
        rows = [r for r in rows if str(contains).lower() in r.lower()]
    return "\n".join(rows[-n:])[-6000:] or "(no matching console lines)"


def t_katana_pulse():
    import psutil
    out = [f"CPU {psutil.cpu_percent(interval=0.4):.0f}%"]
    vm = psutil.virtual_memory()
    out.append(f"RAM {vm.percent:.0f}% of {vm.total / 2**30:.0f} GB")
    for p in psutil.disk_partitions(all=False):
        try:
            u = psutil.disk_usage(p.mountpoint)
            out.append(f"DISK {p.mountpoint} {u.percent:.0f}% used, "
                       f"{u.free / 2**30:.0f} GB free")
        except OSError:
            pass
    g = _gpu()
    if g:
        v = vram_grade(g)
        out.append(f"GPU {g['util']}% util, {g['temp']}C, "
                   + (v["line"] if v else f"{g['used']}/{g['total']} MiB"))
    return "\n".join(out)


def _stock_minor():
    """MINOR (quote currencies in minor units) from stock_lane.py, read with
    ast: never imported, because a second import of stock_lane in the board
    process bumps its generation and retires the live price refresher."""
    import ast
    try:
        src = (LANES / "stock_lane.py").read_text(encoding="utf-8")
        for node in ast.parse(src).body:
            if isinstance(node, ast.Assign) and any(
                    getattr(t, "id", "") == "MINOR" for t in node.targets):
                return ast.literal_eval(node.value)
    except Exception as e:
        _log(f"stock MINOR unreadable: {e!r}")
    return {}


def _trading_days_this_month():
    d = datetime.date.today()
    return sum(1 for day in range(1, d.day + 1)
               if datetime.date(d.year, d.month, day).weekday() < 5)


def _book_size_on_disk():
    """How many holdings the private config holds (count only, no parsing):
    tells 'no book' apart from 'book but no live lane'."""
    try:
        p = _cfg.get("portfolio")
        return len(p) if isinstance(p, list) else 0
    except Exception:
        return 0


def _market_data():
    """Same numbers the MARKET tile renders (stock_lane render_stock math),
    from the stock lane's own collect() output in the board snapshot: its
    cleaned book, cached quotes and FX. Returns (dict, None) or (None, why)."""
    fn = _CFG["snapshot"]
    st = ((fn() or {}).get("stock") if fn else None)
    if not isinstance(st, dict):
        n = _book_size_on_disk()
        return None, ("no data: the MARKET lane isn't in the board snapshot"
                      + (f" (the book has {n} holding(s) but no live prices)"
                         if n else ""))
    if st.get("_err"):
        return None, f"no data: MARKET lane error: {str(st['_err'])[:120]}"
    book = st.get("book") or []
    if not book:
        return None, "no data: the MARKET book is empty (no holdings saved)"
    quotes = st.get("quotes") or {}
    if not quotes:
        return None, ("no data: MARKET has no prices yet: "
                      + str(st.get("err") or "feed warming up")[:120])
    base = str(st.get("base") or "SEK")
    fx = (st.get("fx") or {}) if st.get("fx_base") == base else {}
    minor = _stock_minor()
    mtd_n = _trading_days_this_month()
    cap = day = then_m = then_1m = 0.0
    pl = cost_sum = None
    rows, offline = [], []
    for p in book:
        q = quotes.get(p.get("yahoo"))
        if not q or q.get("price") is None:
            offline.append(p.get("name"))
            continue
        major, div = minor.get(q.get("currency") or "", (str(q.get("currency") or "").upper(), 1.0))
        rate = 1 if major == base else fx.get(major)
        if not rate:
            offline.append(p.get("name"))
            continue
        k = rate / div
        sh, px = float(p.get("shares") or 0), q["price"]
        mv = px * sh * k
        cap += mv
        if q.get("prev_close"):
            day += (px - q["prev_close"]) * sh * k
        if p.get("cost") is not None:
            pl = (pl or 0) + (px - p["cost"]) * sh * k
            cost_sum = (cost_sum or 0) + p["cost"] * sh * k
        hist = q.get("hist") or []
        h_m = hist[-(mtd_n + 1)] if len(hist) > mtd_n else None   # ~last close of prev month
        h_1m = hist[-22] if len(hist) >= 22 else None              # ~21 trading days ago
        then_m += (h_m or px) * sh * k
        then_1m += (h_1m or px) * sh * k
        pct = lambda a: round((px - a) / a * 100, 1) if a else None
        rows.append({"name": p.get("name"), "kind": p.get("kind"),
                     "value": round(mv), "day_pct": pct(q.get("prev_close")),
                     "mtd_pct": pct(h_m), "1m_pct": pct(h_1m),
                     "vs_cost_pct": pct(p.get("cost")),
                     "stale": bool(q.get("_stale"))})
    if not rows:
        return None, (f"no data: none of the {len(book)} holding(s) has a "
                      "usable price right now")
    rows.sort(key=lambda r: -r["value"])
    return {
        "base": base, "capital": round(cap), "day_pl": round(day),
        "total_pl": round(pl) if pl is not None else None,
        "total_pl_pct": round(pl / cost_sum * 100, 1) if cost_sum else None,
        "month_to_date_pct": round((cap - then_m) / then_m * 100, 2)
        if then_m else None,
        "month_to_date_note": f"approx, {mtd_n} trading days this month",
        "one_month_pct": round((cap - then_1m) / then_1m * 100, 2)
        if then_1m else None,
        "feed_age_s": round(time.time() - st["ok_at"]) if st.get("ok_at") else None,
        "offline": offline, "holdings": rows,
        "note": "Yahoo quotes are delayed; funds update once a day (NAV)."}, None


def t_market_read():
    """Portfolio digest in the book's base currency, the MARKET tile's own
    numbers. Local only: no network, nothing leaves the PC."""
    m, why = _market_data()
    if m is None:
        return why                  # never a 0 that looks like a reading
    return json.dumps(m, ensure_ascii=False)[:6000]

TOOLS = {
    "market_read": (t_market_read, "The owner's portfolio from the MARKET lane: "
                    "capital in the book's base currency, day P/L, total P/L vs cost, month-to-"
                    "date and 1-month change, per-holding moves.", {}),
    "board_status": (t_board_status, "Live board telemetry. No lane = one-line "
                     "summary of every lane; lane = that lane's full data "
                     "(NAS: raid/snapraid, smart drives, sec logins; "
                     "torrentpi: vpn, qbit, docker, sec logins).",
                     {"lane": {"type": "string",
                               "description": "katana, nas, torrentpi, stock... "
                                              "(empty for all)"}}),
    "read_alerts": (t_read_alerts, "Recent rail lines, newest last, split "
                    "into RULEBOOK ALARMS (the only real alarms) and OTHER "
                    "RAIL ACTIVITY (Lumo/VIRGIL/job progress, not alarms).",
                    {"lines": {"type": "integer"}}),
    "read_console": (t_read_console, "Board journal (CONSOLE tab): errors, "
                     "lane failures, SSH problems. Optional text filter.",
                     {"lines": {"type": "integer"},
                      "contains": {"type": "string"}}),
    "katana_pulse": (t_katana_pulse, "This PC right now: CPU, RAM, disks, GPU.",
                     {}),
    "read_gripe": (t_read_gripe, "The G.R.I.P.E. board: the owner's open "
                   "to-do items (made from real alarms or his /gripe lines), "
                   "worst first. A to-do list, not fleet state.", {}),
}


def _tool_specs():
    return [{"type": "function", "function": {
        "name": name, "description": desc,
        "parameters": {"type": "object", "properties": props}}}
        for name, (_, desc, props) in TOOLS.items()]


def _run_tool(name, args):
    entry = TOOLS.get(name)
    if not entry:
        return f"no such tool '{name}'"
    fn, _, props = entry
    if isinstance(args, str):
        try:
            args = json.loads(args or "{}")
        except ValueError:
            args = {}
    args = {k: v for k, v in (args or {}).items() if k in props}
    try:
        return str(fn(**args))
    except Exception as e:
        return f"tool error: {type(e).__name__}: {e}"


# ---------------------------------------------------------------- ollama ---
def _api(path, body=None, timeout=TIMEOUT):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(_ollama() + path, data,
                                 {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        # Ollama puts the real reason in the body ("error parsing tool
        # call: ..."). A bare <HTTPError 500> told us nothing for 10 hours.
        try:
            why = json.loads(e.read() or b"{}").get("error", "")
        except Exception:
            why = ""
        raise OllamaError(e.code, why) from None


class OllamaError(Exception):
    def __init__(self, code, why):
        self.code, self.why = code, why
        super().__init__(f"Ollama HTTP {code}: {why[:300] or '(no reason given)'}")


def _gpu():
    return vm.nvidia()


def _until(expires):
    """Ollama's expires_at (ISO, nanoseconds) -> 'in 4 min' / 'in 30 s'."""
    try:
        t = re.sub(r"(\.\d{6})\d+", r"\1", str(expires))
        left = datetime.datetime.fromisoformat(t).timestamp() - time.time()
    except Exception:
        return "when it's idle"
    if left > 10 * 365 * 86400 or left < -60:
        return "only when Ollama is told to drop it"
    left = max(0, left)
    return f"in {left / 60:.0f} min" if left >= 90 else f"in {left:.0f} s"


def vram_grade(g=None, ps=None):
    """GPU VRAM graded the same way everywhere (rounds, brief, /status, the
    fact path): green < VRAM_AMBER% <= amber < VRAM_RED% <= red, with an
    honest attribution from Ollama's /api/ps (which never loads a model).
    Returns None without an NVIDIA GPU, else a dict with 'grade' and 'line'."""
    g = _gpu() if g is None else g
    if not g or not g.get("total"):
        return None
    used, total = int(g["used"]), int(g["total"])
    pct = 100.0 * used / total
    grade = "red" if pct >= VRAM_RED else "amber" if pct >= VRAM_AMBER else "green"
    if ps is None:
        try:
            ps = _api("/api/ps", timeout=5)
        except Exception:
            ps = {}
    me = _model()
    mine, until = 0, None
    for m in (ps or {}).get("models") or []:
        if me in (m.get("name"), m.get("model")):
            mine += int((m.get("size_vram") or 0) / 2**20)
            until = m.get("expires_at")
    gb = lambda mib: f"{mib / 1024:.1f}"
    head = f"GPU VRAM {gb(used)}/{gb(total)} GB ({pct:.0f}%, {grade.upper()})"
    if grade == "green":
        why = ("with " + me + f" loaded ({gb(mine)} GB)") if mine else "fine"
        line = f"{head}: {why}"
    elif mine and mine >= used / 2:
        line = (f"{head}: I'm the one hogging it, sir: {me} holds {gb(mine)} "
                f"of {gb(total)} GB, it unloads {_until(until)}")
    else:
        line = (f"{head}: other apps hold {gb(max(0, used - mine))} GB"
                + (f", my {me} {gb(mine)} GB (unloads {_until(until)})" if mine
                   else ", I have nothing loaded"))
    return {"grade": grade, "pct": pct, "used": used, "total": total,
            "mine": mine, "line": line}


def _vram_line():
    try:
        v = vram_grade()
    except Exception as e:
        _log(f"vram grade failed: {e!r}")
        return None
    return v


def _model_info(model):
    """(present, size_bytes) from /api/tags."""
    for m in _api("/api/tags", timeout=5).get("models", []):
        if model in (m.get("name"), m.get("model")):
            return True, m.get("size")
    return False, None


def _caps(model):
    """Ollama capabilities of the model ('tools', 'thinking', ...), cached.
    Old Ollama without the field: assume tools, no thinking flag."""
    if model not in _CAPS:
        try:
            info = _api("/api/show", {"model": model}, timeout=10)
            caps = info.get("capabilities")
            _CAPS[model] = set(caps) if caps is not None else {"tools"}
        except Exception:
            return {"tools"}
    return _CAPS[model]


def _need(model, size=None):
    learned = (_load_state().get("need_mib") or {}).get(model)
    return vm.need_mib(model, size, learned)


def _learn_need(model):
    """Ollama's own size_vram for a warm, fully-on-GPU model is the truth;
    keep it so the next cold-start check is exact."""
    try:
        for m in _api("/api/ps", timeout=5).get("models", []):
            if model in (m.get("name"), m.get("model")) and m.get("size_vram") \
                    and m.get("size_vram") >= (m.get("size") or 0):
                mib = int(m["size_vram"] / 2**20) + 256
                st = _load_state()
                needs = st.setdefault("need_mib", {})
                if needs.get(model) != mib:
                    needs[model] = mib
                    _save_state(st)
    except Exception:
        pass


def _placement():
    return (_SCHED.get("placement") or {})


def _preflight(background=False):
    """(ok, why). why = "warm", "cold" (GPU / Ollama decides) or "cpu" (load
    with num_gpu 0). Asleep, Ollama down or model missing -> (False, hint).
    background=True also stands down when the GPU is short or busy (a game)
    and the model is cold."""
    c = _vcfg()
    if not (c["enabled"] and c["model"]):
        return False, "VIRGIL is asleep (not set up). Type /setup in his chat"
    model = _model()
    try:
        ps = _api("/api/ps", timeout=5)
    except Exception:
        return False, vm.not_running_hint(c["ollama_url"])
    if any(model in (m.get("name"), m.get("model"))
           for m in ps.get("models", [])):
        return True, "warm"
    present, size = _model_info(model)
    if not present:
        return False, (f"model {model} isn't downloaded yet. Type /use {model} "
                       "to fetch it, or /setup to pick another")
    if c["device"] == "cpu":
        return True, "cpu"
    g = _gpu()
    need = _need(model, size)
    short = bool(g and need and g["total"] - g["used"] < need)
    if short:
        free = g["total"] - g["used"]
        msg = (f"GPU memory in use by other apps: {free} MiB free, {model} "
               f"needs ~{need} MiB")
        if background:
            return False, msg + ", standing down"
        if c["device"] == "gpu":
            return False, (msg + ". Free some up, pick a smaller model "
                           "(/setup), or allow CPU fallback (/auto)")
        return True, "cpu"
    if background and g and g["util"] >= GAME_GPU_UTIL:
        return False, f"GPU at {g['util']}% (game?), standing down"
    return True, "cold"


def _keep_for(why, bg):
    """keep_alive for one call chain. The owner's questions keep the model
    warm for 5 min; background work (takes, rounds, brief, compaction,
    self-check) never holds 12 GB of VRAM for him: 30 s if it was warm
    anyway, unloaded at once if it had to load it."""
    if not bg:
        return KEEP_ALIVE
    return KEEP_BG_WARM if why == "warm" else KEEP_BG_COLD


def _unload(model):
    """Ask Ollama to drop the model now (keep_alive 0, no prompt)."""
    try:
        _api("/api/generate", {"model": model, "keep_alive": KEEP_BG_COLD}, timeout=10)
    except Exception as e:
        _log(f"unload failed: {e!r}")


def _run(why, fn, *a, bg=False):
    """Run fn(*a) (a model call chain) with the placement preflight chose.
    Caller holds _GEN. A cold GPU load teaches us the model's real VRAM.
    bg=True: background work, short keep_alive (see _keep_for)."""
    model = _model()
    _SCHED["keep"] = _keep_for(why, bg)
    pl = _placement()
    if why == "cpu":
        _SCHED["placement"] = {"model": model, "num_gpu": 0}
    elif why == "cold" or pl.get("model") != model:
        _SCHED["placement"] = {"model": model, "num_gpu": None}
    try:
        if why == "cold" and _SCHED["keep"] != KEEP_BG_COLD:
            out = fn(*a)
            _learn_need(model)
            return out
        return fn(*a)
    finally:
        _SCHED["keep"] = KEEP_ALIVE


def _chat(body, retries=2):
    """/api/chat with a retry on 500. gpt-oss now and then emits a tool call
    Ollama's harmony parser chokes on and the server answers 500 after the
    tokens are already generated; a fresh sample almost always parses."""
    for i in range(retries + 1):
        try:
            return _api("/api/chat", body)
        except OllamaError as e:
            _STATS["ollama_err"] = _STATS.get("ollama_err", 0) + 1
            if e.code != 500 or i == retries:
                raise
            _log(f"ollama 500, retry {i + 1}/{retries}: {e.why[:200]}")
            time.sleep(2)


def ask(question, system=None, max_rounds=MAX_ROUNDS, tools=True,
        history=None, temperature=TEMP_FACT, evidence=None):
    """One question through the tool loop. Returns (answer, tools_used).
    tools=False sends no tool specs (facts already in the question), which
    takes the tool-call parser, and its 500s, out of the picture.
    Caller holds _GEN. evidence: a list that gets the question as sent and
    every tool result, for the post-answer fact-checker."""
    model = _model()
    caps = _caps(model)
    if tools and "tools" not in caps:
        # model can't call tools: hand it the facts up front instead
        question = (question + "\n\n[Board status now: " + t_board_status()[:3000]
                    + "]\n[Recent rail lines:\n" + t_read_alerts(30)[-2000:] + "]")
        tools = False
    if evidence is not None:
        evidence.append(question)
    msgs = ([{"role": "system", "content": system or _system()}]
            + list(history or [])
            + [{"role": "user", "content": question}])
    opts = {"num_ctx": NUM_CTX, "temperature": temperature}
    pl = _placement()
    if pl.get("model") == model and pl.get("num_gpu") is not None:
        opts["num_gpu"] = pl["num_gpu"]     # keep a CPU load where it is
    keep = _SCHED.get("keep") or KEEP_ALIVE
    # a cold background tool loop would reload the model every round on
    # keep_alive 0: hold it 30 s between rounds, unload once at the end
    step = KEEP_BG_WARM if (keep == KEEP_BG_COLD and tools and max_rounds > 1) else keep
    try:
        return _ask_loop(model, caps, msgs, opts, tools, max_rounds, step, evidence)
    finally:
        if step != keep:
            _unload(model)


def _ask_loop(model, caps, msgs, opts, tools, max_rounds, keep, evidence):
    used = []
    for _ in range(max_rounds):
        body = {"model": model, "messages": msgs,
                "stream": False, "keep_alive": keep, "options": opts}
        if "thinking" in caps:   # gpt-oss takes a level; others on/off
            body["think"] = "low" if model.startswith("gpt-oss") else False
        if tools:
            body["tools"] = _tool_specs()
        r = _chat(body)
        m = r.get("message", {})
        calls = m.get("tool_calls") or []
        msgs.append({k: v for k, v in m.items()
                     if k in ("role", "content", "tool_calls")})
        if not calls:
            return (m.get("content") or "").strip(), used
        for c in calls:
            fn = c.get("function", {})
            name = fn.get("name", "")
            out = _run_tool(name, fn.get("arguments"))
            used.append(name)
            if evidence is not None:
                evidence.append(out)
            msgs.append({"role": "tool", "tool_name": name, "content": out})
    return "(gave up after too many tool rounds)", used


def _lines(text, limit=10):
    """Answer text -> rail-sized one-liners (rail lines are one-liners)."""
    text = re.sub(r"[*`#]+", "", text or "")
    parts = [p.strip(" -•\t") for p in re.split(r"\n+", text) if p.strip(" -•\t")]
    out = []
    for p in parts:
        while len(p) > 280:
            cut = p.rfind(". ", 0, 280)
            cut = cut + 1 if cut > 80 else 280
            out.append(p[:cut])
            p = p[cut:].strip()
        if p:
            out.append(p)
    if len(out) > limit:
        out = out[:limit - 1] + [f"(+{len(out) - limit + 1} more lines cut)"]
    return out


# ------------------------------------------------------------------ chat ---
_WAKE = {"cold": "  (waking up)", "cpu": "  (waking up on the CPU, slower)"}


def send(text):
    """lumo_uplink target. Runs on the uplink worker thread, so it only
    checks and hands off; the answer is posted to the rail when ready.
    Returns (ok, detail) for the UPLINK job."""
    if not overwatch_auth.unlocked():
        return False, "board is locked"
    text = str(text or "").strip()
    if text.startswith("/"):
        return command(text)
    if text.startswith(MIC.strip()):   # spoken (virgil_ears): a question, never a command
        text = text[len(MIC.strip()):].lstrip("/\\ ").strip()
        if not text:
            return False, "didn't catch that"
    kind = _fact_kind(text)
    if kind:              # Python answers facts; the model only comments, if awake
        if _CHAT_PENDING[0] >= 2:
            return False, "VIRGIL already has two questions queued"
        why = None
        if kind != "gripe" and enabled():
            try:
                ok, w = _preflight()
                why = w if ok else None
            except Exception:
                why = None
        _CHAT_PENDING[0] += 1
        threading.Thread(target=_answer, args=(text, why), daemon=True,
                         name="virgil-chat").start()
        return True, (f"handed to {NAME} (gripe board)" if kind == "gripe"
                      else f"handed to {NAME} (facts: {kind})")
    if not enabled():
        _setup_card("VIRGIL is asleep: no model picked yet.")
        return True, "VIRGIL isn't set up yet, setup steps are on his tab"
    if _CHAT_PENDING[0] >= 2:
        return False, "VIRGIL already has two questions queued"
    try:
        ok, why = _preflight()
    except Exception as e:
        ok, why = False, f"{type(e).__name__}: {e}"
    if not ok:
        return False, why
    _CHAT_PENDING[0] += 1
    threading.Thread(target=_answer, args=(text, why), daemon=True,
                     name="virgil-chat").start()
    return True, f"handed to {NAME}" + _WAKE.get(why, "")


# ----------------------------------------------------------------- setup ---
HELP = ("Commands: /use <model> (downloads it if needed), /auto /gpu /cpu "
        "(where it runs), /off /on, /status, /setup. Memory: /remember <note>, "
        "/notes, /forget <n>, /learn on|off, /newchat. To-do: /gripe <text>. Butler: /butler. Voice: /voice on|off|test|<name>|engine kokoro, /mute (toggle). Push-to-talk: /ears on|off. "
        "Health: /selfcheck.")


def newchat():
    """Start fresh: archive the live chat, learning from it if he can."""
    if not _chat_turns():
        return True, "already a fresh chat"
    if _MEM["compacting"]:
        return False, "busy filing the old chat, try again in a minute"
    if enabled() and _vcfg()["learn"]:
        ok, why = _preflight(background=True)
        if ok:
            _MEM["compacting"] = True

            def job():
                try:
                    with _GEN:
                        line = _run(why, compact, True, bg=True)
                    rail(RAIL_CHAT, "STEP", "memory: " + line)
                except Exception as e:
                    _log(f"newchat compaction failed: {e!r}")
                finally:
                    _MEM["compacting"] = False
            threading.Thread(target=job, daemon=True, name="virgil-compact").start()
            return True, "fresh chat. Filing the old one and keeping what matters"
    with _CHAT_LOCK:
        turns = _chat_turns()
        name = _archive(turns)
        _write_turns([])
    return True, f"fresh chat. Old one archived ({len(turns)} turns), nothing learned"


def _say(lines, head="setup", done="that is the setup, sir"):
    rail(RAIL_CHAT, "TASK", head)
    for l in lines:
        rail(RAIL_CHAT, "STEP", l)
    rail(RAIL_CHAT, "DONE", done)


def selfcheck():
    """One self-check run (virgil_selfcheck.py, reloaded fresh each time so
    edits there apply without touching this file). Returns its result."""
    import importlib
    import sys
    import virgil_selfcheck
    sc = importlib.reload(virgil_selfcheck)
    _SELF["running"] = True
    try:
        res = sc.run(sys.modules.get("local_ai") or sys.modules[__name__])
    finally:
        _SELF["running"] = False
    _SELF["last"] = {"ts": time.time(), "ok": res["ok"],
                     "problems": len(res["problems"]),
                     "healed": len(res["healed"])}
    _log("self-check: " + ("ok" if res["ok"] else "problems: "
                           + (", ".join(res["problems"]) or "trap check"))
         + (f", fixed {len(res['healed'])}" if res["healed"] else ""))
    return res


def _selfcheck_line():
    last = _SELF.get("last")
    if not last:
        nxt = _SELF.get("next")
        return ("self-check: not run yet"
                + (f", first at {time.strftime('%H:%M', time.localtime(nxt))}"
                   if nxt else "") + " (/selfcheck runs it now)")
    when = time.strftime("%H:%M", time.localtime(last["ts"]))
    return (f"self-check {when}: "
            + ("all in order" if last["ok"] else
               f"{last['problems']} problem(s) on G.R.I.P.E.")
            + (f", fixed {last['healed']}" if last["healed"] else ""))


# ------------------------------------------------------------------ voice ---
def _voice():
    """virgil_voice, imported once: it owns the speaker thread."""
    import virgil_voice
    return virgil_voice


def _speak(text):
    """Queue one spoken line (off, muted, locked or busy = silently skipped)."""
    try:
        vv = _voice()
        t = vv.speakable(text, sentences=3)
        return vv.say(t, _vcfg, overwatch_auth.unlocked, _log) if t else False
    except Exception as e:
        _log(f"voice skipped: {e!r}")
        return False


def _speak_take(sev, alarm, line):
    """ERROR rulebook alarms are the only alarms he says aloud."""
    if sev != "ERROR":
        return False
    return _speak(f"Pardon me, sir. {alarm[:80]}. {line}")


def _speak_answer(lines):
    """The answer to the question he just asked: first ~2 sentences."""
    try:
        vv = _voice()
        t = vv.speakable("\n".join(lines))
        return vv.say(t, _vcfg, overwatch_auth.unlocked, _log) if t else False
    except Exception as e:
        _log(f"voice skipped: {e!r}")
        return False


def _voice_status():
    vv, c = _voice(), _vcfg()
    if not c["voice"]:
        return "voice is off (/voice on)"
    eng, target = vv.engine_for(c)
    who = (Path(str(target)).stem if eng == "piper" else target) if eng else target
    return (f"voice on: {eng or 'none'} ({who})"
            + (", muted for now" if vv.muted() else "")
            + (f", voice setup {vv._S['setup']}" if vv._S["setup"] else ""))


def _voice_setup(name):
    vv = _voice()
    if vv._S["setup"] == "running":
        return

    def job():
        rail(RAIL_CHAT, "TASK", "voice setup")
        ok = vv.setup_piper(name, lambda l: rail(RAIL_CHAT, "STEP", "voice: " + l),
                            _log)
        rail(RAIL_CHAT, "DONE", "voice ready" if ok else "voice setup ended")
    threading.Thread(target=job, daemon=True, name="virgil-voice-setup").start()


def _kokoro_setup():
    vv = _voice()
    if _kit().running():
        return

    def job():
        rail(RAIL_CHAT, "TASK", "voice setup (Kokoro)")
        ok = vv.setup_kokoro(lambda l: rail(RAIL_CHAT, "STEP", "voice: " + l), _log)
        rail(RAIL_CHAT, "DONE", "voice ready" if ok else "voice setup ended")
    threading.Thread(target=job, daemon=True, name="virgil-kokoro-setup").start()


def _ears():
    """virgil_ears, imported once: it owns the key-watch thread."""
    import virgil_ears
    return virgil_ears


def _kit():
    import virgil_speechkit
    return virgil_speechkit


def _ears_room():
    """MiB of VRAM Whisper may take without squeezing VIRGIL's own model:
    free VRAM minus what his model still needs when it is cold, minus a
    margin. 0 without an NVIDIA GPU, or when VIRGIL runs on the CPU anyway
    because the card is short."""
    g = _gpu()
    if not g or not g.get("total"):
        return 0
    free = int(g["total"]) - int(g["used"])
    me, c = _model(), _vcfg()
    if me and c["enabled"] and c["device"] != "cpu":
        try:
            warm = any(me in (m.get("name"), m.get("model"))
                       for m in _api("/api/ps", timeout=5).get("models") or [])
        except Exception:
            warm = False
        if not warm:
            free -= _need(me)
    return max(0, free - 512)


def _ears_start():
    try:
        return _ears().start(_vcfg, lambda: overwatch_auth.unlocked() and enabled(),
                             _CFG["log"], room=_ears_room)
    except Exception as e:
        _log(f"ears unavailable: {e!r}")
        return False


def _ears_setup(name):
    """Background: packages + Whisper model (opt-in only, from /ears on)."""
    kit = _kit()
    if kit.running():
        return

    def job():
        rail(RAIL_CHAT, "TASK", "push-to-talk setup")
        ok = kit.setup("ears", lambda l: rail(RAIL_CHAT, "STEP", "ears: " + l),
                       whisper=name, log=_log)
        if ok:
            _ears_start()
            key = _vcfg()["ears_key"]
            rail(RAIL_CHAT, "STEP", f"ears: ready. Hold {key} alone, ask, let go")
        rail(RAIL_CHAT, "DONE", "push-to-talk ready" if ok else "push-to-talk setup ended")
    threading.Thread(target=job, daemon=True, name="virgil-ears-setup").start()


EARS_HELP = ("/ears on|off, /ears key <rctrl|ralt|scrolllock|pause|xbutton1|xbutton2|"
             "f13..f24>, /ears mic [part of name], /ears device auto|cpu|gpu, "
             "/ears model <tiny.en|base.en|small.en|base|small>")


def _ears_cmd(arg):
    """/ears on|off|setup|key|mic|device|model|status. The owner's own typed
    command is the ONLY thing that downloads anything for push-to-talk."""
    ve, kit = _ears(), _kit()
    sub = arg[0].lower() if arg else ""
    c = _vcfg()
    if sub in ("on", "setup", "install"):
        name = c["ears_model"]
        if not kit.whisper_ready(name):       # first time: size it for this CPU
            name, why = kit.pick_whisper()
            _set_vcfg(ears_model=name)
        _set_vcfg(ears=True, voice_hint=False)
        if kit.ears_ready(name):
            _ears_start()
            return True, ve.status()
        _ears_setup(name)
        return True, (f"push-to-talk on. Setting it up in the background: "
                      f"{kit.mb(kit.ears_size(name))} (speech packages + Whisper "
                      f"{name}, no account, stays on this PC). Progress on my tab")
    if sub == "off":
        _set_vcfg(ears=False)
    elif sub == "key" and len(arg) > 1:
        k = arg[1].lower()
        if k not in ve.KEYS:
            return False, "key must be one of: " + ", ".join(ve.KEYS)
        _set_vcfg(ears_key=k)
    elif sub == "mic":
        name = " ".join(arg[1:])
        if not name:
            found = ve.mics()
            return True, ("mics: " + "; ".join(found[:8]) + ". /ears mic <part of a name>"
                          if found else "no mics found (or push-to-talk isn't set up)")
        if not re.match(r"^[A-Za-z0-9 ._()\-]{0,60}$", name):
            return False, "that isn't a device name"
        _set_vcfg(ears_mic="" if name.lower() == "default" else name)
    elif sub == "device" and len(arg) > 1 and arg[1].lower() in DEVICES:
        _set_vcfg(ears_device=arg[1].lower())
    elif sub == "model" and len(arg) > 1:
        name = arg[1].lower()
        if name not in kit.WHISPER:
            return False, "model must be one of: " + ", ".join(kit.WHISPER)
        _set_vcfg(ears_model=name)
        if c["ears"] and not kit.whisper_ready(name):
            _ears_setup(name)
            return True, f"Whisper {name}: downloading {kit.mb(kit.ears_size(name))}, progress on my tab"
    elif sub:
        return False, EARS_HELP
    return True, ve.status()


VOICE_HINT_FIRST = 3 * 60          # after boot, once VIRGIL is up
VOICE_HINT_EVERY = 7 * 86400       # at most weekly, until set up or dismissed


def voice_hint_due(now=None):
    c, st = _vcfg(), _load_state()
    now = time.time() if now is None else now
    return bool(enabled() and c["voice_hint"] and not (c["voice"] and c["ears"])
                and now - float(st.get("voice_hint_at") or 0) >= VOICE_HINT_EVERY)


def voice_hint():
    """The tip that leads to voice setup. Nothing is installed by it."""
    kit = _kit()
    name = kit.pick_whisper()[0]
    st = _load_state()
    st["voice_hint_at"] = time.time()
    _save_state(st)
    _say(["I can talk and listen too, sir. All of it runs on this PC; no account "
          "and nothing sent anywhere. Each step is yours to switch on:",
          "/voice on: I speak with Windows' own voice (no download)",
          f"/voice engine kokoro: a natural voice ({kit.mb(kit.kokoro_size())} download)",
          f"/ears on: hold Right Ctrl and ask me out loud (Whisper {name}, "
          f"{kit.mb(kit.ears_size(name))} download, sized for your CPU)",
          "/voice nohint: don't show this tip again"],
         head="tip: voice", done="only if you want it, sir")


def _voice_hint_loop():
    if _STOP.wait(VOICE_HINT_FIRST):
        return
    while True:
        try:
            if overwatch_auth.unlocked() and voice_hint_due():
                voice_hint()
        except Exception as e:
            _log(f"voice tip skipped: {e!r}")
        if _STOP.wait(6 * 3600):
            return


def _voice_cmd(cmd, arg):
    vv = _voice()
    if cmd == "mute":
        if arg and arg[0].lower() == "off":
            vv.unmute()
            return True, "voice unmuted"
        if arg and arg[0].lower() == "1h":
            vv.mute()
            return True, "voice muted for 1 hour (/unmute to undo)"
        return True, ("voice muted (/mute again unmutes)" if vv.toggle_mute()
                      else "voice unmuted")
    if cmd == "unmute":
        vv.unmute()
        return True, "voice unmuted"
    sub = arg[0].lower() if arg else ""
    if not sub:
        return True, _voice_status()
    if sub == "off":
        _set_vcfg(voice=False)
        return True, "voice off. I shall keep my thoughts in writing, sir"
    if sub in ("nohint", "hint"):
        _set_vcfg(voice_hint=sub == "hint")
        return True, ("tip off. /voice shows where things stand" if sub == "nohint"
                      else "tip on: you'll see it again within a day or so")
    if sub == "on":
        _set_vcfg(voice=True)
        c = _vcfg()
        if c["voice_engine"] == "kokoro" and not vv.kokoro_ready():
            _kokoro_setup()
            return True, ("voice on. Setting up Kokoro in the background (progress "
                          "on my tab); Windows' own voice speaks meanwhile")
        if c["voice_engine"] == "piper" and c["voice_name"].startswith("en_") \
                and not (vv.piper_installed() and vv.piper_model(c["voice_name"])):
            _voice_setup(c["voice_name"])
            return True, ("voice on. Setting up Piper in the background (progress "
                          "on my tab); Windows' own voice speaks meanwhile")
        return True, _voice_status()
    if sub == "test":
        if not _vcfg()["voice"]:
            return False, "voice is off: /voice on first"
        if vv.muted():
            return False, "voice is muted: /unmute first"
        ok = vv.say("Good evening, sir. VIRGIL, at your service. The house is "
                    "in order.", _vcfg, overwatch_auth.unlocked, _log)
        return ok, ("speaking" if ok else "couldn't speak (locked or busy)")
    if sub in ("engine",) and len(arg) > 1 and arg[1].lower() in VOICE_ENGINES:
        eng = arg[1].lower()
        _set_vcfg(voice_engine=eng)
        c = _vcfg()
        if eng == "kokoro":                 # the ONLY way Kokoro gets installed
            if not vv.KOKORO_RE.match(c["voice_name"]):
                _set_vcfg(voice_name=vv.KOKORO_DEFAULT)
            if not vv.kokoro_ready():
                _kokoro_setup()
                return True, (f"voice engine: kokoro. Setting it up in the background "
                              f"({_kit().mb(_kit().kokoro_size())}, no account; progress "
                              "on my tab); Windows' own voice speaks meanwhile")
        if eng == "piper":                  # the ONLY way Piper gets installed
            pname = c["voice_name"] if c["voice_name"].startswith("en_") else vv.PIPER_DEFAULT
            if not (vv.piper_installed() and vv.piper_model(pname)):
                if pname != c["voice_name"]:
                    _set_vcfg(voice_name=pname)
                _voice_setup(pname)
                return True, ("voice engine: piper. Setting it up in the background "
                              "(pip install piper-tts, GPL-3.0; progress on my tab); "
                              "Windows' own voice speaks meanwhile")
        return True, f"voice engine: {eng}"
    name = " ".join(arg)
    if not re.match(r"^[A-Za-z0-9 ._()\-]{1,60}$", name):
        return False, "that isn't a voice name. /voice on|off|test|<name>|engine auto|piper|sapi"
    _set_vcfg(voice_name=name)
    if name.startswith("en_") and _vcfg()["voice_engine"] == "piper" \
            and not vv.piper_model(name):
        _voice_setup(name)
        return True, f"voice {name}: downloading it, progress on my tab"
    return True, f"voice set to {name}"


def _setup_lines():
    c = _vcfg()
    state, have = vm.ollama_state(c["ollama_url"])
    g = vm.gpu_summary()
    model, device, why = vm.suggest(g)
    out = []
    if g:
        free = f", {g['free']} MiB free right now" if g.get("free") is not None else ""
        out.append(f"GPU: {g['name']}, {g['total']} MiB{free}")
    else:
        out.append("GPU: none found that Ollama can use, VIRGIL would run on the CPU")
    if state == "running":
        out.append("Ollama: running, models here: " + (", ".join(have[:8]) or "none yet"))
    else:
        out.append("Ollama: " + vm.not_running_hint(c["ollama_url"]))
    if c["model"]:
        out.append(f"Now: {c['model']} on {c['device']}, "
                   + ("on watch" if c["enabled"] else "asleep (/on wakes him)"))
    out.append(f"Suggested: /use {model}" + (" cpu" if device == "cpu" else "")
               + f"  ({why})")
    out.append("Smaller cards: qwen3:4b (2.5 GB), qwen3:8b (5.2 GB), qwen3:14b "
               "(9.3 GB), gpt-oss:20b (14 GB). Any Ollama model name works.")
    out.append("Voice (optional, local, no account): /voice on (Windows voice), "
               "/voice engine kokoro (natural voice), /ears on (hold Right Ctrl to "
               "talk). Now: " + _voice_status() + "; " + _ears().status())
    out.append(HELP)
    return out


def _setup_card(first=None):
    _say(([first] if first else []) + _setup_lines())


def command(text):
    """/setup, /use <model> [auto|gpu|cpu], /auto, /gpu, /cpu, /on, /off,
    /status, /remember <note>, /notes, /forget <n|last|words>, /learn,
    /newchat. Returns (ok, detail) for the UPLINK job."""
    parts = text[1:].split()
    cmd = (parts[0].lower() if parts else "setup")
    arg = parts[1:]
    try:
        if cmd in ("setup", "help", "models"):
            _setup_card()
            return True, "setup shown on VIRGIL's tab"
        if cmd == "ears":
            return _ears_cmd(arg)
        if cmd in ("voice", "mute", "unmute"):
            return _voice_cmd(cmd, arg)
        if cmd == "butler":
            b = _butler()
            if len(arg) >= 2:
                rest = text[1:].split(None, 3)[3] if len(arg) >= 3 else ""
                return b.act(_me(), arg[0], arg[1], rest)
            _say(["open: " + l for l in b.status_lines()]
                 + ["menu: " + l for l in b.menu_lines()],
                 head="the butler's menu", done="at your service, sir")
            return True, "butler menu on VIRGIL's tab"
        if cmd in ("selfcheck", "self-check", "check"):
            if _SELF.get("running"):
                return False, "a self-check is already running"
            def job():
                res = selfcheck()
                _say(res["lines"], head="self-check",
                     done=("all in order" if res["ok"] else
                           f"{len(res['problems'])} item(s) left on G.R.I.P.E."))
            threading.Thread(target=job, daemon=True, name="virgil-selfcheck").start()
            return True, "self-check running, results on VIRGIL's tab"
        if cmd == "status":
            c = _vcfg()
            ok, why = _preflight() if enabled() else (False, "asleep")
            h = _SELF.get("heal")
            _say([f"model {c['model'] or '(none)'}, device {c['device']}, "
                  + ("on watch" if enabled() else "asleep")
                  + (f" (self-check fallback: {h['model']} until "
                     f"{time.strftime('%H:%M', time.localtime(h['until']))})"
                     if h and time.time() < h.get("until", 0) else ""),
                  _selfcheck_line(),
                  f"right now: {why}" if not ok else f"ready ({why})",
                  *([v["line"]] if (v := _vram_line()) else []),
                  f"answered {_STATS['asked']}, takes {_STATS['takes']}, "
                  f"rounds {_STATS['rounds']}, briefs {_STATS['briefs']}"],
                 head="status", done="that's me")
            return True, "status on VIRGIL's tab"
        if cmd in DEVICES:
            _set_vcfg(device=cmd)
            return True, {"auto": "runs on the GPU, falls back to CPU when VRAM is short",
                          "gpu": "GPU only, refuses when VRAM is short",
                          "cpu": "CPU only (slower, leaves the GPU alone)"}[cmd]
        if cmd == "off":
            _set_vcfg(enabled=False)
            return True, "VIRGIL is asleep. /on wakes him"
        if cmd == "on":
            if not _vcfg()["model"]:
                _setup_card("Pick a model first.")
                return False, "no model picked yet: /use <model>"
            _set_vcfg(enabled=True)
            return True, f"VIRGIL on watch with {_model()}"
        if cmd == "use":
            return _use(arg)
        if cmd in ("remember", "rem", "note"):
            return remember(text[1:].split(None, 1)[1] if arg else "")
        if cmd in ("notes", "memory"):
            return notes_card()
        if cmd == "forget":
            return forget(arg)
        if cmd == "learn":
            if arg and arg[0].lower() in ("on", "off"):
                _set_vcfg(learn=arg[0].lower() == "on")
            on = _vcfg()["learn"]
            return True, ("learning ON: old chats get summarised and the "
                          "durable facts land in /notes as (learned)" if on else
                          "learning OFF: old chats are still archived, nothing learned")
        if cmd in ("newchat", "clearchat"):
            return newchat()
        if cmd in ("gripe", "nag"):
            t = text[1:].split(None, 1)[1] if arg else ""
            it = gripe_store.add_owner(t)
            if not it:
                return False, "gripe about what? /gripe <text>"
            return True, "on the G.R.I.P.E. board (ADD + it if the tile isn't up)"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"
    return False, f"unknown command /{cmd}. " + HELP


def _use(arg):
    if not arg:
        _setup_card("Which model? e.g. /use qwen3:8b")
        return False, "no model named"
    model = arg[0].strip()
    if ":" not in model:
        model += ":latest"
    if not vm.valid_model(model):
        return False, f"'{arg[0][:40]}' isn't a valid Ollama model name"
    device = arg[1].lower() if len(arg) > 1 else None
    if device and device not in DEVICES:
        return False, f"device must be auto, gpu or cpu, not '{device[:10]}'"
    url = _vcfg()["ollama_url"]
    state, have = vm.ollama_state(url)
    if state != "running":
        return False, vm.not_running_hint(url)
    kw = {"model": model}
    if device:
        kw["device"] = device
    if model in have:
        _set_vcfg(enabled=True, **kw)
        return True, f"VIRGIL on watch with {model}"
    if _PULL["model"]:
        return False, f"already downloading {_PULL['model']}, wait for it"
    _PULL["model"] = model
    threading.Thread(target=_pull, args=(model, kw), daemon=True,
                     name="virgil-pull").start()
    return True, f"downloading {model} through Ollama, progress on VIRGIL's tab"


def _pull(model, kw):
    """Stream /api/pull, post progress every ~10%, switch over when done.
    Only ever runs on the owner's own /use."""
    rail(RAIL_CHAT, "TASK", f"downloading {model}")
    last = -10
    try:
        req = urllib.request.Request(
            _ollama() + "/api/pull",
            json.dumps({"model": model, "stream": True}).encode(),
            {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            for raw in r:
                try:
                    ev = json.loads(raw)
                except ValueError:
                    continue
                if ev.get("error"):
                    raise RuntimeError(ev["error"])
                tot, got = ev.get("total"), ev.get("completed")
                if tot and got:
                    pct = int(got * 100 / tot)
                    if pct >= last + 10:
                        last = pct - pct % 10
                        rail(RAIL_CHAT, "STEP",
                             f"{model}: {pct}% of {tot / 1e9:.1f} GB")
                if ev.get("status") == "success":
                    break
        _set_vcfg(enabled=True, **kw)
        rail(RAIL_CHAT, "DONE", f"{model} is in. VIRGIL on watch, ask away")
        _log(f"pulled {model}, now on watch")
    except Exception as e:
        why = getattr(e, "reason", None) or e
        if isinstance(e, urllib.error.HTTPError):
            try:
                why = json.loads(e.read() or b"{}").get("error") or why
            except Exception:
                pass
        rail(RAIL_CHAT, "ERROR", f"download of {model} failed: {why}"
             + (" (check the name at ollama.com/library)"
                if "not found" in str(why).lower() or "manifest" in str(why).lower()
                else ""))
        _log(f"pull {model} FAILED: {e!r}")
    finally:
        _PULL["model"] = None


# ------------------------------------------------------ grounded answers ---
# He's a 20B model with a big imagination. So: questions about facts are
# answered by Python from real data, every fact line carries the tag of the
# source it came from, and whatever the model says on top goes through a
# fact-checker before it reaches the rail.
SRC_TAGS = ("alarm", "gripe", "smart", "board", "note", "memory")
OPINION = "(opinion) "
UNVERIFIED = " ⚠ unverified"
COMMENT_MAX = 160              # chars of model commentary under fact lines
MAX_GRIPE_SHOWN = 15           # gripe lines on the rail per answer

_FACT_RES = (
    ("gripe", _GRIPE_Q),
    ("market", re.compile(
        r"\b(portfolio|market|stocks?|equit\w*|capital|holdings?|"
        r"funds?|invest\w*|pnl|p\s?/\s?l)\b", re.I)),
    ("drives", re.compile(
        r"\b(drives?|disks?|hdds?|ssds?|smart|crc|temps?|temperatures?|hot|"
        r"heat|raid|snapraid|parity|sd[a-z]|nvme\w*|storage|space|gpu|vram|"
        r"graphics)\b", re.I)),
    ("services", re.compile(
        r"\b(vpn|gluetun|qbit\w*|services?|containers?|docker|smb|samba|"
        r"shares?|online|offline|reachable|unreachable)\b|"
        r"\b(is|are|it|they|still)\s+(\w+\s+){0,3}(up|down|running|alive|"
        r"dead)\b", re.I)),
    ("alarms", re.compile(
        r"\b(alarms?|alerts?|wrong|issues?|problems?|errors?|broken|failing|"
        r"failed|trouble)\b", re.I)),
)
_FACT_SRC = {"gripe": "gripe board",
             "market": "MARKET lane (book, cached quotes)",
             "alarms": "rulebook alarms, console",
             "drives": "board data (SMART, disks, temps)",
             "services": "board data (hosts, ports, containers)"}


def _fact_kind(text):
    """None for banter, else which kind of fact the owner asked for."""
    t = str(text or "")
    for kind, rx in _FACT_RES:
        if rx.search(t):
            return kind
    return None


def _snap():
    fn = _CFG["snapshot"]
    if not fn:
        return None
    try:
        s = fn()
        return s if isinstance(s, dict) else {}
    except Exception as e:
        _log(f"snapshot failed: {e!r}")
        return None


def _lane(s, name):
    d = (s or {}).get(name)
    return d if isinstance(d, dict) else {}


def _age_line(s):
    ts = (s or {}).get("ts")
    if ts and time.time() - ts > 300:
        return [f"[board] heads up: board data is {int(time.time() - ts)}s old"]
    return []


def _alarm_rows(raw=None):
    """Real rulebook alarms on the rail: [(sev, msg)], newest last, deduped."""
    raw = _rail_tail(150) if raw is None else raw
    seen = {}
    for l in raw.splitlines():
        l = l.strip()
        if not _is_alarm_line(l):
            continue
        sev, _, msg = l.split("|", 2)
        msg = " ".join(msg.split())
        if not msg or msg.startswith("CLEARED") or re.match(r"^\+\d+ more", msg):
            continue
        seen.pop(msg, None)
        seen[msg] = sev
    return [(sev, msg) for msg, sev in seen.items()][-8:]


def _facts_alarms():
    raw = _rail_tail(150)
    if raw.startswith("(activity log does not"):
        out = ["[alarm] no data: the rail's activity log doesn't exist"]
    else:
        out = ([f"[alarm] {sev} {msg}" for sev, msg in _alarm_rows(raw)]
               or ["[alarm] no rulebook alarms on the rail right now"])
    con = t_read_console(3, "ERROR")
    if not con.startswith(("(no matching", "console unreadable")):
        out += [f"[board] console: {l.strip()[:200]}"
                for l in con.splitlines() if l.strip()]
    return out


def _facts_gripe():
    lines = _gripe_lines()
    if not lines:
        return ["[gripe] G.R.I.P.E. is empty. Nothing requires your attention, sir."]
    out = [f"[gripe] G.R.I.P.E. has {len(lines)} open:"]
    out += ["[gripe] " + l for l in lines[:MAX_GRIPE_SHOWN]]
    if len(lines) > MAX_GRIPE_SHOWN:
        out.append(f"[gripe] (+{len(lines) - MAX_GRIPE_SHOWN} more on the tile)")
    return out


_SMART_KEYS = ("realloc", "pending", "uncorrect", "offline_unc", "crc",
               "cmd_timeout")


def _facts_drives():
    s = _snap()
    if s is None:
        return ["[board] no data: live board data isn't wired in"]
    out = _age_line(s)
    nas = _lane(s, "nas")
    for dr in nas.get("nas_smart") or []:
        if not isinstance(dr, dict):
            continue
        name = dr.get("dev") or dr.get("serial") or dr.get("id") or "?"
        role = dr.get("role")
        bits = [str(dr.get("state") or "?")]
        if dr.get("passed") is False:
            bits.append("SMART FAILED")
        if dr.get("temp") is not None:
            bits.append(f"{dr['temp']}C")
        base = dr.get("base") or {}
        for k in _SMART_KEYS:
            v = dr.get(k)
            if v is None:
                continue
            b = base.get(k)
            bits.append(f"{k} {v}" + (f" (was {b})" if b is not None and b != v
                                       else ""))
        if dr.get("err"):
            bits.append(str(dr["err"])[:80])
        out.append(f"[smart] NAS {name}"
                   + (f" ({role})" if role and role != "?" else "")
                   + ": " + ", ".join(bits))
    if nas.get("nas_smart_err"):
        out.append(f"[smart] NAS {str(nas['nas_smart_err'])[:120]}")
    if nas.get("nas_temp_c") is not None:
        out.append(f"[board] NAS CPU {nas['nas_temp_c']}C")
    raid = nas.get("nas_raid")
    if isinstance(raid, dict) and raid.get("installed"):
        bits = ["running now" if raid.get("running") else "idle"]
        st = raid.get("state") if isinstance(raid.get("state"), dict) else {}
        bits += [f"{k} {str(v)[:40]}" for k, v in list(st.items())[:4]]
        if raid.get("next_sync"):
            bits.append(f"next sync {raid['next_sync']}")
        out.append("[board] SnapRAID: " + ", ".join(bits))
    for sh in nas.get("nas_shares") or []:
        if isinstance(sh, dict):
            out.append(f"[board] NAS share {sh.get('share')} {sh.get('pct')}% "
                       f"used, {sh.get('free_gb')} GB free")
    if nas.get("nas_os_disk_pct") not in (None, ""):
        out.append(f"[board] NAS OS disk {nas['nas_os_disk_pct']}% used")
    k = _lane(s, "katana")
    for d in k.get("disks") or []:
        if isinstance(d, dict):
            out.append(f"[board] this PC {d.get('mount')} {d.get('pct')}% used, "
                       f"{d.get('free_gb')} GB free")
    if k.get("gpu_temp") not in (None, ""):
        out.append(f"[board] this PC GPU {k['gpu_temp']}C")
    v = _vram_line()
    if v:
        out.append("[board] this PC " + v["line"])
    pi = _lane(s, "torrentpi")
    if pi.get("pi_temp_c") not in (None, ""):
        out.append(f"[board] TorrentPi CPU {pi['pi_temp_c']}C")
    if pi.get("pi_disk_pct") not in (None, ""):
        out.append(f"[board] TorrentPi disk {pi['pi_disk_pct']}% used")
    if len(out) == len(_age_line(s)):
        out.append("[board] no data: the board has no drive or temp readings")
    return out


def _updown(v):
    return "up" if v else "DOWN"


def _facts_services():
    s = _snap()
    if s is None:
        return ["[board] no data: live board data isn't wired in"]
    out = _age_line(s)
    for lane, d in s.items():
        if isinstance(d, dict) and lane not in _NOT_STATE and d.get("_err"):
            out.append(f"[board] {lane} lane error: {str(d['_err'])[:100]}")
    for lane, host, pre in (("nas", "NAS", "nas_"), ("torrentpi", "TorrentPi", "pi_")):
        d = _lane(s, lane)
        if pre + "alive" in d:
            ports = ", ".join(f"{p} {_updown(v)}"
                              for p, v in (d.get(pre + "ports") or {}).items())
            out.append(f"[board] {host} "
                       + ("reachable" if d[pre + "alive"] else "UNREACHABLE")
                       + (f": {ports}" if ports else ""))
        if pre + "ssh" in d:
            out.append(f"[board] {host} SSH login "
                       + ("ok" if d[pre + "ssh"] else "FAILING"))
    pi = _lane(s, "torrentpi")
    for key, name in (("pi_vpn", "VPN (gluetun)"), ("pi_qbit", "qBittorrent")):
        if key in pi:
            out.append(f"[board] TorrentPi {name} {pi[key] or 'unknown'}")
    raid = _lane(s, "nas").get("nas_raid")
    if isinstance(raid, dict) and raid.get("installed"):
        out.append("[board] SnapRAID job " + ("running now" if raid.get("running")
                                              else "idle"))
    for lane, d in s.items():           # fleet lanes the board found itself
        if lane in ("nas", "torrentpi") or not isinstance(d, dict):
            continue
        for key, v in d.items():
            if key.endswith("_alive") and isinstance(v, bool):
                out.append(f"[board] {lane} " + ("reachable" if v else "UNREACHABLE"))
    if len(out) == len(_age_line(s)):
        out.append("[board] no data: the board has no host or service readings")
    return out


def _money(v, cur):
    return f"{v:,.0f}".replace(",", " ") + f" {cur}"


def _facts_market():
    """The MARKET tile's own numbers, worded here. What the book did, never
    what to do with it (MONEY rules)."""
    m, why = _market_data()
    if m is None:
        return ["[board] " + why]
    cur = m["base"]
    sign = lambda v: ("+" if v >= 0 else "-") + _money(abs(v), cur)
    out = [f"[board] MARKET capital {_money(m['capital'], cur)}",
           f"[board] day P/L {sign(m['day_pl'])}"]
    if m.get("total_pl") is not None:
        out.append(f"[board] total P/L vs cost {sign(m['total_pl'])}"
                   + (f" ({m['total_pl_pct']:+.1f}%)"
                      if m.get("total_pl_pct") is not None else ""))
    if m.get("month_to_date_pct") is not None:
        out.append(f"[board] month to date {m['month_to_date_pct']:+.1f}% (approx)")
    for r in m["holdings"][:8]:
        bits = [f"value {_money(r['value'], cur)}"]
        if r.get("day_pct") is not None:
            bits.append(f"day {r['day_pct']:+.1f}%")
        if r.get("stale"):
            bits.append("price stale")
        out.append(f"[board] {r['name']}: " + ", ".join(bits))
    if len(m["holdings"]) > 8:
        out.append(f"[board] (+{len(m['holdings']) - 8} smaller holdings on the tile)")
    if m.get("offline"):
        out.append(f"[board] {len(m['offline'])} holding(s) have no price right now")
    if (m.get("feed_age_s") or 0) > 900:
        out.append(f"[board] heads up: prices are {m['feed_age_s'] // 60} min old")
    return out


_FACTS = {"gripe": _facts_gripe, "market": _facts_market, "alarms": _facts_alarms,
          "drives": _facts_drives, "services": _facts_services}

# --- post-answer fact-checker -------------------------------------------
_FC_TOKEN = re.compile(
    r"\b(?P<dev>sd[a-z]|nvme\w*)\b|\b(?P<drive>drive\s*#?\d+)\b|"
    r"\b(?P<temp>\d+(?:[.,]\d+)?)\s?°?\s?C\b|"
    r"\b(?P<count>\d+)\s+(?:files?|errors?|sectors?|reallocat\w*|pending|crc|"
    r"attempts?|logins?|bad)\b|"
    r"\b(?P<svc>snapraid|qbittorrent|qbit|gluetun|vpn|smb|samba|ollama|docker|"
    r"plex|jellyfin|parity|raid)\b", re.I)
_ALARM_WORD = re.compile(r"\b(alarms?|alerts?)\b", re.I)
_NEGATED = re.compile(r"\b(no|none|zero|nothing|not|clean|quiet|clear|all good)\b",
                      re.I)
_LIST_ITEM = re.compile(r"^\s*(\d+[.)]|[-•*])\s+")
_TAG = re.compile(r"^\[(" + "|".join(SRC_TAGS) + r")\]\s*")


def _num_in(n, corpus):
    n = n.replace(",", ".")
    return re.search(r"(?<![\d.])" + re.escape(n) + r"(?![\d])", corpus) is not None


def _unverified(line, corpus):
    """Tokens in line (drives, temps, counts, services) that the data given
    this turn never mentions."""
    bad = []
    for m in _FC_TOKEN.finditer(line):
        kind, tok = m.lastgroup, m.group(m.lastgroup)
        if kind in ("dev", "svc"):
            ok = tok.lower() in corpus
        elif kind == "drive":
            num = re.sub(r"\D", "", tok)
            ok = re.search(r"drive\s*#?" + num + r"\b", corpus) is not None
        else:
            ok = _num_in(tok, corpus)
        if not ok:
            bad.append(tok)
    return bad


def _fact_check(text, corpus, alarms):
    """Model text -> rail lines. A claim the data doesn't back gets
    UNVERIFIED; a bare list item made of invented claims is dropped, and so
    is every item of an 'Alarms:' list while the rulebook has none.
    Returns (lines, flagged, dropped)."""
    corpus = str(corpus or "").lower()
    alarms_l = [a.lower() for a in alarms]
    out, flagged, dropped, fake_list = [], 0, 0, False
    for line in _lines(text, limit=40):
        item = bool(_LIST_ITEM.match(line))
        if not item:
            fake_list = False
        elif fake_list:
            dropped += 1
            continue
        tag = _TAG.match(line)
        bad = _unverified(line, corpus)
        claims_alarm = (_ALARM_WORD.search(line) or (tag and tag.group(1) == "alarm"))
        if claims_alarm and not _NEGATED.search(line):
            if not alarms:
                bad.append("alarm")
                fake_list = fake_list or line.rstrip().endswith(":")
            elif tag and tag.group(1) == "alarm" and not any(
                    a[:25] in line.lower() for a in alarms_l):
                bad.append("alarm")
        if bad:
            if item and not tag:
                dropped += 1
                continue
            if fake_list and line.rstrip().endswith(":"):
                dropped += 1            # the header of a list we drop
                continue
            line += UNVERIFIED
            flagged += 1
        out.append(line)
    if dropped:
        out.append(f"(dropped {dropped} unverified line"
                   + ("s" if dropped > 1 else "") + ")")
    return out[:10] if len(out) <= 10 else out[:9] + [
        f"(+{len(out) - 9} more lines cut)"], flagged, dropped


def _comment(text, facts, alarms, why):
    """One short model line on top of Python's facts, tools off. Returns the
    rail line or None (dropped if the checker finds anything invented)."""
    q = (f"He asked: \"{text[:300]}\"\nFACTS (already shown to him, the only "
         "data you have):\n" + "\n".join(facts)
         + f"\n\nGive ONE short line of commentary on these facts only, max "
         f"{COMMENT_MAX} characters. No new numbers, names, drives or items. "
         "If nothing needs attention, say so. No tags, no list.")
    with _GEN:
        ans, _ = _run(why, ask, q, _system(chat=True), 1, False, None, TEMP_FACT)
    first = (_lines(ans or "", limit=40) or [""])[0][:COMMENT_MAX]
    if not first:
        return None
    lines, flagged, dropped = _fact_check(first, q + "\n" + _notes(), alarms)
    if dropped or not lines or flagged:
        _log(f"fact-check: commentary dropped ({flagged} flagged, {dropped} dropped)")
        return None
    return OPINION + lines[0]


def _answer_facts(kind, text, why, t0):
    """Fact questions are answered by Python from real data. The model once
    answered 'anything in GRIPE' in 1s, no tool call, six invented items."""
    facts = _FACTS[kind]()
    rail(RAIL_CHAT, "STEP", "checked: " + _FACT_SRC[kind])
    for f in facts:
        rail(RAIL_CHAT, "STEP", f)
    note = None
    if kind != "gripe" and why is not None and enabled():
        try:
            note = _comment(text, facts, [m for _, m in _alarm_rows()], why)
        except Exception as e:
            _log(f"commentary failed: {e!r}")
        if note:
            rail(RAIL_CHAT, "STEP", note)
    dt = time.time() - t0
    rail(RAIL_CHAT, "DONE", f"answered in {dt:.0f}s")
    _speak_answer(facts + ([note] if note else []))
    _STATS["asked"] += 1
    _log(f"{kind} answered by Python in {dt:.1f}s"
         + (", with commentary" if note else ""))
    try:
        log_turn(text, "\n".join(facts + ([note] if note else [])))
    except Exception as e:
        _log(f"chat log failed: {e!r}")


TAG_RULE = ("Start every line that states a fact with the tag of its source: "
            "[alarm] a rulebook alarm, [gripe] a G.R.I.P.E. item, [smart] drive "
            "SMART data, [board] a board or tool reading, [note] the FLEET "
            "NOTES, [memory] the EARLIER CHATS summary. Opinion and banter "
            "lines get no tag.")


def _answer(text, why):
    t0 = time.time()
    try:
        rail(RAIL_CHAT, "TASK", f"Q: {text[:240]}" + _WAKE.get(why, ""))
        kind = _fact_kind(text)
        if kind:
            _answer_facts(kind, text, why, t0)
            return
        real = [m for _, m in _alarm_rows()]
        gl = _gripe_lines()
        gripes = "; ".join(gl)[:1200] if gl else "none"
        ctx = ("\n[Alarms currently on the rail: "
               + ("; ".join(real[-5:]) if real else "none") + "]"
               "\n[G.R.I.P.E. open items: " + gripes + "]"
               "\n(HARD RULE: " + HARD_RULE + ")"
               "\n(" + TAG_RULE + ")"
               "\n(Answer in at most 6 short lines. Never call things all "
               "good while an alarm above is unexplained. Bring the alarms up "
               "only when they matter to what he just said.)")
        ev = []
        with _GEN:
            answer, used = _run(why, ask, text + ctx, _system(chat=True),
                                MAX_ROUNDS, True, history(), TEMP_CHAT, ev)
        lines, flagged, dropped = _fact_check(
            answer or "(no answer)", "\n".join(ev) + "\n" + _notes(), real)
        if used:
            rail(RAIL_CHAT, "STEP", "checked: " + ", ".join(dict.fromkeys(used)))
        for line in lines:
            rail(RAIL_CHAT, "STEP", line)
        dt = time.time() - t0
        rail(RAIL_CHAT, "DONE", f"answered in {dt:.0f}s")
        _speak_answer(lines)
        _STATS["asked"] += 1
        _log(f"answered in {dt:.1f}s, tools={used}"
             + (f", fact-check: {flagged} flagged, {dropped} dropped"
                if flagged or dropped else ""))
        try:
            log_turn(text, "\n".join(lines))
            _maybe_compact()
        except Exception as e:
            _log(f"chat log failed: {e!r}")
    except urllib.error.URLError as e:
        rail(RAIL_CHAT, "ERROR", f"Ollama unreachable: {e.reason}")
        _log(f"chat FAILED: {e!r}")
    except Exception as e:
        rail(RAIL_CHAT, "ERROR", f"{type(e).__name__}: {e}")
        _log(f"chat FAILED: {e!r}")
    finally:
        _CHAT_PENDING[0] -= 1


# ------------------------------------------------------------ alarm takes ---
_ALARM_RE = re.compile(r"^(WARN|ERROR)\|" + re.escape(ALARM_TASK) + r"\|(.+)$")


def _new_alarms(pos):
    """Lines appended to activity.log since byte offset pos -> (alarms, pos).
    The rail's dismiss/clear rewrites the file shorter: then resync to end."""
    try:
        size = ACTIVITY.stat().st_size
    except FileNotFoundError:
        return [], 0
    if size < pos:
        return [], size
    if size == pos:
        return [], pos
    with open(ACTIVITY, "rb") as f:
        f.seek(pos)
        chunk = f.read(size - pos)
    if not chunk.endswith(b"\n"):          # half-written line: wait for it
        cut = chunk.rfind(b"\n") + 1
        chunk = chunk[:cut]
    out = []
    for line in chunk.decode("utf-8", "replace").splitlines():
        m = _ALARM_RE.match(line.strip())
        if not m:
            continue
        sev, msg = m.group(1), " ".join(m.group(2).split())
        if msg.startswith("CLEARED") or re.match(r"^\+\d+ more alerts", msg):
            continue
        out.append((sev, msg))
    return out, pos + len(chunk)


def take(sev, alarm):
    """One-line take on one alarm. Caller holds _GEN. Returns the line."""
    """Returns (take line, do line or None)."""
    q = (f"A rulebook alarm just fired ({sev}): \"{alarm}\". Check the "
         "relevant lane with board_status, then reply in exactly two lines:\n"
         "TAKE: max 220 characters: what tripped, the likely cause, what to "
         "check, in your butler's voice: calm, plain, no drama. Fleet "
         "notes are background tips, not readings.\n"
         "DO: max 120 characters: the one concrete thing the owner should do "
         "about THIS alarm, as an instruction ('Reseat the SATA cable on "
         "sdb'). No preamble.")
    ans, _ = ask(q, max_rounds=3)
    take_l, do = None, None
    for l in _lines(ans, 4):
        u = l.upper()
        if u.startswith("TAKE:"):
            take_l = l[5:].strip()
        elif u.startswith("DO:"):
            do = l[3:].strip()[:160]
    if take_l is None:
        take_l = (_lines(ans, 1) or ["(no take)"])[0]
    return take_l[:240], do


def _propose(sev, alarm, why):
    """ERROR alarm -> maybe one butler proposal (Python picks it; never runs it)."""
    try:
        _butler().propose(_me(), sev, alarm, why)
    except Exception as e:
        _log(f"butler propose failed: {e!r}")


def _gripe(sev, alarm, do):
    """A real alarm -> the G.R.I.P.E. board. Never fails the take loop."""
    try:
        gripe_store.add_alarm(sev, alarm, do)
    except Exception as e:
        _log(f"gripe add failed: {e!r}")


def _take_loop():
    pos = _TAKE["pos"]
    if pos is None:
        try:
            pos = ACTIVITY.stat().st_size      # never comment on history
        except FileNotFoundError:
            pos = 0
    stamps = deque()
    while not _STOP.wait(TAKE_POLL):
        try:
            alarms, pos = _new_alarms(pos)
            _TAKE["pos"] = pos
            if not enabled():
                continue                       # asleep: skip, stay in sync
            for sev, alarm in alarms:
                if _STOP.is_set():
                    return
                now = time.time()
                while stamps and now - stamps[0] > 600:
                    stamps.popleft()
                if len(stamps) >= TAKE_MAX_PER_10MIN:
                    _log(f"take skipped (storm guard): {alarm[:80]}")
                    continue
                ok, why = _preflight(background=True)
                if not ok:
                    _log(f"take skipped ({why}): {alarm[:80]}")
                    _gripe(sev, alarm, None)        # still on the list
                    _propose(sev, alarm, "")
                    continue
                stamps.append(now)
                with _GEN:
                    line, do = _run(why, take, sev, alarm, bg=True)
                rail(RAIL_ALERT, sev, f"re: {alarm[:40]}, {line}")
                _speak_take(sev, alarm, line)
                _gripe(sev, alarm, do)
                _propose(sev, alarm, line)
                _STATS["takes"] += 1
                _log(f"take on '{alarm[:60]}' posted")
        except Exception as e:
            _log(f"take loop error: {e!r}")
            _STOP.wait(30)


# ------------------------------------------------------ rounds and brief ---
def round_report():
    """One line on the state of the fleet. Caller holds _GEN.
    Returns (event, line)."""
    # Facts gathered here, not via tool calls: the tool-call path is what
    # threw the 500s. VIRGIL's own rail lines are dropped so a round can't
    # report its own earlier complaint back as news (it did, for hours).
    alerts = "\n".join(l for l in _rail_tail(40).splitlines()
                       if "|VIRGIL" not in l[:20]) or "(no alerts)"
    v = _vram_line()
    q = ("Patrol report. Current board status (JSON):\n"
         + t_board_status()[:4000] + "\n\nRecent rail alerts:\n"
         + alerts[-2500:]
         + ("\n\nThis PC: " + v["line"] if v else "")
         + "\n\nUse ONLY these readings, call no tools. "
         "Give ONE line, max 220 characters, on the state of the house, in "
         "a calm butler's voice. "
         "Start the line with GREEN if nothing needs attention, otherwise "
         "with WATCH and name the problem. No preamble.")
    ans, _ = ask(q, max_rounds=1, tools=False)
    line = (_lines(ans, 1) or ["(no report)"])[0][:240]
    if v and v["grade"] != "green":
        # VRAM amber/red is never a GREEN round, whatever the model wrote
        if line.upper().startswith("GREEN"):
            line = "WATCH " + v["line"]
        elif "VRAM" not in line.upper():
            line = (line + "; " + v["line"])[:300]
        return ("ERROR" if v["grade"] == "red" else "WARN"), line
    ev = "DONE" if line.upper().startswith("GREEN") else "WARN"
    return ev, line


BRIEF_KEYS = {"nas": ["nas_alive", "nas_raid", "nas_temp_c"],
              "torrentpi": ["pi_alive", "pi_vpn", "pi_qbit", "pi_temp_c"]}
# logins, drives and market are worded in Python (fixed_brief_lines)


def brief_facts():
    """Everything the brief may talk about, gathered in Python so the model
    only phrases it. Missing data is spelled MISSING, never left for the
    model to fill in (a 20B model will happily invent a clean login log)."""
    snap = (_CFG["snapshot"] or (lambda: {}))() or {}
    facts = {}
    for lane, keys in BRIEF_KEYS.items():
        d = snap.get(lane)
        facts[lane] = ("MISSING (lane has no data)" if not isinstance(d, dict)
                       else {k: _trim(d.get(k, "MISSING")) for k in keys})
    alarms = [l.strip() for l in _rail_tail(150).splitlines()
              if _is_alarm_line(l.strip())]      # rulebook only, not job WARNs
    facts["alarms_recent"] = alarms[-12:] or "none in the rail log"
    errs = t_read_console(12, "ERROR")
    facts["console_errors"] = errs if "no matching" not in errs else "none"
    v = _vram_line()
    facts["gpu_vram"] = v["line"] if v else "MISSING (no NVIDIA GPU reading)"
    return json.dumps(facts, default=str, ensure_ascii=False)[:7000]


_LOGIN_ALARMS = ("TorrentPi SSH", "NAS SSH", "TorrentPi:", "NAS:",
                 "TorrentPi login watch", "NAS login watch")
_DRIVE_ALARMS = ("NAS DRIVE", "NAS drive health", "NAS array drive count")


def fixed_brief_lines():
    """Security lines the model never gets to word: built in Python from the
    rulebook's own alarms (the real detector) and the lanes' health flags.
    In testing the 20B model turned a stranger's 14 failed root logins into
    'only the usual accounts' 2 times out of 3. Not on this watch."""
    snap = (_CFG["snapshot"] or (lambda: {}))() or {}
    alarms = [l.split("|", 2)[2] for l in _rail_tail(150).splitlines()
              if l.startswith(("WARN|", "ERROR|"))
              and l.split("|")[1] == ALARM_TASK and l.count("|") >= 2]
    out = []
    hits = [a for a in alarms if a.startswith(_LOGIN_ALARMS)]
    blind = [h for h, k in (("NAS", "nas_sec_ok"), ("TorrentPi", "pi_sec_ok"))
             if (snap.get("nas" if h == "NAS" else "torrentpi") or {}).get(k) is False]
    if hits:
        out.append(f"LOGINS: {len(hits)} login alarm(s) on the rail, latest: "
                   + hits[-1][:200])
    else:
        out.append("LOGINS: no stranger or unknown-machine alarms on the rail")
    if blind:
        out.append("LOGINS: watch is BLIND on " + ", ".join(blind)
                   + " (can't read the login log)")
    hits = [a for a in alarms if a.startswith(_DRIVE_ALARMS)]
    smart = (snap.get("nas") or {}).get("nas_smart")
    if hits:
        out.append(f"DRIVES: {len(hits)} drive alarm(s), latest: " + hits[-1][:200])
    elif not smart:
        out.append("DRIVES: no SMART data from the NAS yet")
    else:
        out.append("DRIVES: no drive alarms on the rail")
    out.append(market_line())
    return out


def market_line():
    """MARKET line, numbers and verdict computed here, not by the model.
    Describes what the book did; it is not advice."""
    m, why = _market_data()
    if m is None:
        return "MARKET: " + why
    cur = m["base"]
    kr = lambda v: f"{v:+,.0f}".replace(",", " ") + f" {cur}"
    mtd = m.get("month_to_date_pct")
    verdict = ("no month data yet" if mtd is None else
               "month looking good" if mtd >= 1 else
               "a trying month" if mtd <= -1 else "month flat")
    parts = [f"capital {m['capital']:,.0f} {cur}".replace(",", " "),
             f"day {kr(m['day_pl'])}"]
    if mtd is not None:
        parts.append(f"month-to-date {mtd:+.1f}%")
    if m.get("total_pl_pct") is not None:
        parts.append(f"vs cost {m['total_pl_pct']:+.1f}%")
    tail = f" ({len(m['offline'])} holding(s) offline)" if m.get("offline") else ""
    return "MARKET: " + ", ".join(parts) + f": {verdict}{tail}"


def morning_brief():
    """Fixed security lines + 3-4 model lines. Caller holds _GEN."""
    fixed = fixed_brief_lines()
    q = ("Morning brief for the owner. Here are this morning's readings as "
         "JSON. Use ONLY these, call no tools:\n" + brief_facts() + "\n"
         "Logins, drives and the market are already reported, do NOT "
         "mention them. Write 2 to 3 short lines, as a butler reporting the "
         "night to the master of the house: overnight SnapRAID sync "
         "result, then other alarms or board errors that need him (or that "
         "the night was quiet). One topic per line, no preamble. If a topic "
         "is MISSING, say 'no data' for it in plain words. Never fill a gap from the fleet notes or from memory: the "
         "notes are background, not today's readings.")
    ans, _ = ask(q, max_rounds=1, tools=False)
    return fixed[:-1] + _lines(ans, 3) + fixed[-1:]   # MARKET line last


def _report_loop():
    if _SCHED["next_round"] is None:
        if _STOP.wait(ROUND_FIRST):
            return
        _SCHED["next_round"] = time.time()
    while not _STOP.is_set():
        if time.time() >= (_SELF["next"] or 0):
            _SELF["next"] = time.time() + SELFCHECK_SECS
            try:
                selfcheck()
            except Exception as e:
                _log(f"self-check error: {e!r}")
            if _STOP.is_set():
                return                      # rolled back: the new copy's loop takes over
        try:
            b = _butler()
            b.sweep(_me())
            if time.time() >= _BUTLER["next_close"]:
                _BUTLER["next_close"] = time.time() + BUTLER_CLOSE_SECS
                b.auto_close(_me())
        except Exception as e:
            _log(f"butler pass error: {e!r}")
        if not enabled():
            _STOP.wait(60)
            continue
        try:
            now = datetime.datetime.now()
            st = _load_state()
            today = now.strftime("%Y-%m-%d")
            if (BRIEF_HOUR <= now.hour < BRIEF_LAST_HOUR
                    and st.get("brief_day") != today):
                ok, why = _preflight(background=True)
                if ok:
                    with _GEN:
                        lines = _run(why, morning_brief, bg=True)
                    rail(RAIL_BRIEF, "TASK",
                         f"morning brief {now.strftime('%a %d %b')}")
                    for l in lines:
                        rail(RAIL_BRIEF, "STEP", l)
                    rail(RAIL_BRIEF, "DONE", "that concludes the night, sir")
                    st["brief_day"] = today
                    _save_state(st)
                    _STATS["briefs"] += 1
                    _log("morning brief posted")
                else:
                    _log(f"brief postponed ({why})")
            if time.time() >= _SCHED["next_round"]:
                _SCHED["next_round"] = time.time() + ROUND_SECS
                ok, why = _preflight(background=True)
                if ok:
                    with _GEN:
                        ev, line = _run(why, round_report, bg=True)
                    rail(RAIL_ROUND, ev, line)
                    _STATS["rounds"] += 1
                    _log(f"round report posted ({ev})")
                else:
                    _log(f"round report skipped ({why})")
        except Exception as e:
            _log(f"report loop error: {e!r}")
        _STOP.wait(60)
