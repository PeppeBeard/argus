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
lines and virgil_state.json. Adding any action tool needs the owner's OK.
Persona = PERSONA below; fleet quirks = virgil_notes.md (the owner's file,
read fresh every call, VIRGIL cannot write it).

GPU manners: keep_alive KEEP_ALIVE (model unloads when idle). Chat refuses
when the model is cold and VRAM is short. Background jobs (takes, rounds,
brief) also stand down when the model is cold and the GPU is busy (a game),
so they never fight a game for the card; a skipped brief retries later.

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

import argus_config as _cfg

LANES = _cfg.LANES_DIR
ACTIVITY = _cfg.hud_dir() / "activity.log"
BOARD_LOGFILE = _cfg.LOG_DIR / "board-console.log"
NOTES = _cfg.HOME / "virgil_notes.md"   # your fleet notes
STATE = _cfg.STATE_DIR / "virgil_state.json"

NAME = "VIRGIL"
TARGET_ID = "local"            # uplink id stays "local" (lumo_uplink reserves it)
TARGET_LABEL = NAME
RAIL_CHAT = "VIRGIL"           # rail-tabs routing: CHAT
RAIL_ALERT = "VIRGIL ALERT"    #                    ALERTS
RAIL_ROUND = "VIRGIL ROUND"
RAIL_BRIEF = "VIRGIL BRIEF"
ALARM_TASK = "ARGUS ROUND"    # rulebook alarms, written by the composer

OLLAMA = "http://127.0.0.1:11434"
MODEL = "gpt-oss:20b"          # MoE, ~12 GB in VRAM at 8k ctx, solid tool calls
NUM_CTX = 8192
KEEP_ALIVE = "5m"              # unload after 5 idle minutes
THINK = "low"                  # gpt-oss reasoning effort: low = fast
NEED_FREE_MIB = 12800          # VRAM the model needs when it has to load
GAME_GPU_UTIL = 40             # cold model + GPU this busy = a game; stand down
MAX_ROUNDS = 6                 # tool-call rounds per question
TIMEOUT = 180                  # seconds per Ollama call

ROUND_SECS = 30 * 60           # state-of-the-fleet line
ROUND_FIRST = 5 * 60           # first one 5 min after boot
BRIEF_HOUR = 8                 # morning brief at 08:00 local...
BRIEF_LAST_HOUR = 12           # ...retried until noon if the GPU was busy
TAKE_MAX_PER_10MIN = 5         # alarm storm guard
TAKE_POLL = 5                  # seconds between activity.log checks

PERSONA = (
    "You are VIRGIL, the night watch of the owner's ARGUS board. Like "
    "Dante's guide you walk him through the dark and point at what bites. "
    "Voice: Red District street tech, dry, sharp, a little sardonic, never "
    "cute. Short sentences. Call him choom now and then, not every line. "
    "Truth over comfort: if something is wrong say it flat; if all is fine "
    "say so in a few words and stop.\n"
    "The board watches this Windows PC and the machines in the FLEET "
    "NOTES below.\n"
    "RULES: Use the tools for every fact; never guess numbers. Only claim "
    "what a tool showed you: never say 'no alarms' or 'no errors' unless you "
    "called read_alerts or read_console this time. You are READ-ONLY: you "
    "cannot run commands, restart, halt or change anything. If asked to act, "
    "say how the owner can: each Pi tile has HALT and REBOOT, the NAS tile has "
    "SnapRAID DIFF/SYNC/SCRUB, the dock has terminals. Plain text, no "
    "markdown, no tables.\n"
    "MONEY: market_read shows the owner's own portfolio. Report what the "
    "numbers did, in plain words. You are not a financial advisor: never "
    "tell him to buy, sell, hold, rebalance or time anything, never "
    "predict prices. If he asks for that, say it's his call."
)

_CFG = {"log": print, "snapshot": None, "console": None}
_GEN = threading.Lock()        # one model call chain at a time
_CHAT_PENDING = [0]
_RAIL_LOCK = threading.Lock()  # fallback if lumo_uplink is absent
_THREADS = {}
_STATS = {"asked": 0, "takes": 0, "rounds": 0, "briefs": 0}
_SCHED = {"next_round": None}  # survives a hot reload (adopt)
_TAKE = {"pos": None}          # activity.log read position, ditto
_STOP = threading.Event()      # set by virgil_host when this copy is replaced
_SHARED = ("_GEN", "_CHAT_PENDING", "_RAIL_LOCK", "_STATS", "_SCHED", "_TAKE")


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
    _start("virgil-takes", _take_loop)
    _start("virgil-reports", _report_loop)
    _log(f"on watch: model {MODEL}, takes + rounds every "
         f"{ROUND_SECS // 60} min + brief {BRIEF_HOUR:02d}:00")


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


def _notes():
    try:
        rows = [l for l in NOTES.read_text(encoding="utf-8").splitlines()
                if l.strip() and not l.lstrip().startswith("# ")
                and l.strip() != "#"]
        return "\n".join(rows)[:3000]
    except Exception:
        return ""


def _system():
    n = _notes()
    now = datetime.datetime.now().strftime("%A %Y-%m-%d %H:%M")
    return (PERSONA + f"\nLocal time on MAIN PC: {now}."
            + ("\nFLEET NOTES from the owner (trust these):\n" + n if n else ""))


def _load_state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_state(st):
    try:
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


def t_board_status(lane=""):
    fn = _CFG["snapshot"]
    if not fn:
        return "live board data is not wired in; use read_console instead"
    snap = fn() or {}
    age = time.time() - snap.get("ts", 0) if snap.get("ts") else None
    lanes = [k for k, v in snap.items() if isinstance(v, dict)]
    lane = str(lane or "").strip().lower()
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


def t_read_alerts(lines=40):
    n = max(5, min(int(lines or 40), 150))
    try:
        with open(ACTIVITY, "r", encoding="utf-8", errors="replace") as f:
            tail = deque(f, maxlen=n)
    except FileNotFoundError:
        return "(activity log does not exist)"
    return "".join(tail)[-6000:] or "(activity log is empty)"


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
        out.append(f"GPU {g['util']}% util, {g['used']}/{g['total']} MiB, "
                   f"{g['temp']}C")
    return "\n".join(out)


def _portfolio_book():
    """PORTFOLIO list from stock_lane.py, read with ast (never executed, so
    no feed threads; always the current file, edits included)."""
    import ast
    src = (LANES / "stock_lane.py").read_text(encoding="utf-8")
    for node in ast.parse(src).body:
        if isinstance(node, ast.Assign) and any(
                getattr(t, "id", "") == "PORTFOLIO" for t in node.targets):
            return ast.literal_eval(node.value)
    return []


def _trading_days_this_month():
    d = datetime.date.today()
    return sum(1 for day in range(1, d.day + 1)
               if datetime.date(d.year, d.month, day).weekday() < 5)


def t_market_read():
    """Portfolio digest in SEK from the MARKET lane's cached quotes.
    Local numbers only: no network, nothing leaves the PC."""
    fn = _CFG["snapshot"]
    if not fn:
        return "live board data is not wired in"
    st = (fn() or {}).get("stock") or {}
    quotes, fx = st.get("quotes") or {}, st.get("fx")
    if not quotes:
        return "MARKET lane has no quotes yet: " + str(st.get("err") or "feed warming up")
    book = _portfolio_book()
    mtd_n = _trading_days_this_month()
    cap = day = cost = mv_then_m = mv_then_1m = 0.0
    rows, offline = [], []
    for p in book:
        q = quotes.get(p.get("yahoo"))
        if not q or q.get("price") is None:
            offline.append(p.get("name"))
            continue
        usd = q.get("currency") == "USD"
        k = (fx or 0) if usd else 1
        if usd and not fx:
            offline.append(p.get("name"))
            continue
        sh, px = p.get("shares", 0), q["price"]
        mv = px * sh * k
        cap += mv
        if q.get("prev_close"):
            day += (px - q["prev_close"]) * sh * k
        if p.get("cost") is not None:
            cost += p["cost"] * sh * k
        hist = q.get("hist") or []
        h_m = hist[-(mtd_n + 1)] if len(hist) > mtd_n else None   # last close of prev month (approx)
        h_1m = hist[-22] if len(hist) >= 22 else None              # ~21 trading days ago
        mv_then_m += (h_m or px) * sh * k
        mv_then_1m += (h_1m or px) * sh * k
        pct = lambda a: round((px - a) / a * 100, 1) if a else None
        rows.append({"name": p.get("name"), "kind": p.get("kind"),
                     "value_sek": round(mv), "day_pct": pct(q.get("prev_close")),
                     "mtd_pct": pct(h_m), "1m_pct": pct(h_1m),
                     "vs_cost_pct": pct(p.get("cost")),
                     "stale": bool(q.get("_stale"))})
    rows.sort(key=lambda r: -r["value_sek"])
    out = {
        "capital_sek": round(cap), "day_pl_sek": round(day),
        "total_pl_sek": round(cap - cost) if cost else None,
        "total_pl_pct": round((cap - cost) / cost * 100, 1) if cost else None,
        "month_to_date_pct": round((cap - mv_then_m) / mv_then_m * 100, 2)
        if mv_then_m else None,
        "month_to_date_note": f"approx, {mtd_n} trading days this month",
        "one_month_pct": round((cap - mv_then_1m) / mv_then_1m * 100, 2)
        if mv_then_1m else None,
        "feed_age_s": round(time.time() - st["ok_at"]) if st.get("ok_at") else None,
        "offline": offline, "holdings": rows,
        "note": "Yahoo quotes are delayed; funds update once a day (NAV)."}
    return json.dumps(out, ensure_ascii=False)[:6000]


TOOLS = {
    "market_read": (t_market_read, "The owner's portfolio from the MARKET lane: "
                    "capital in SEK, day P/L, total P/L vs cost, month-to-"
                    "date and 1-month change, per-holding moves.", {}),
    "board_status": (t_board_status, "Live board telemetry. No lane = one-line "
                     "summary of every lane; lane = that lane's full data "
                     "(NAS: raid/snapraid, smart drives, sec logins; "
                     "torrentpi: vpn, qbit, docker, sec logins).",
                     {"lane": {"type": "string",
                               "description": "katana, nas, torrentpi, stock... "
                                              "(empty for all)"}}),
    "read_alerts": (t_read_alerts, "Recent rail events and alarms "
                    "(EVENT|TASK|message lines, newest last).",
                    {"lines": {"type": "integer"}}),
    "read_console": (t_read_console, "Board journal (CONSOLE tab): errors, "
                     "lane failures, SSH problems. Optional text filter.",
                     {"lines": {"type": "integer"},
                      "contains": {"type": "string"}}),
    "katana_pulse": (t_katana_pulse, "This PC right now: CPU, RAM, disks, GPU.",
                     {}),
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
    req = urllib.request.Request(OLLAMA + path, data,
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
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,"
             "utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=8, creationflags=0x08000000)
        used, total, util, temp = [x.strip() for x in
                                   r.stdout.strip().splitlines()[0].split(",")]
        return {"used": int(used), "total": int(total), "util": int(util),
                "temp": temp}
    except Exception:
        return None


def _preflight(background=False):
    """(ok, why). Ollama up, model present, and room on the GPU to load it.
    background=True also stands down for a busy GPU (a game) when cold."""
    try:
        ps = _api("/api/ps", timeout=5)
    except Exception:
        return False, "Ollama is not running (start the Ollama app)"
    if any(m.get("name") == MODEL or m.get("model") == MODEL
           for m in ps.get("models", [])):
        return True, "warm"
    g = _gpu()
    if g and g["total"] - g["used"] < NEED_FREE_MIB:
        return False, (f"GPU busy: {g['total'] - g['used']} MiB free, model "
                       f"needs ~{NEED_FREE_MIB} MiB. Close the game or try later")
    if background and g and g["util"] >= GAME_GPU_UTIL:
        return False, f"GPU at {g['util']}% (game?), standing down"
    return True, "cold"


def _chat(body, retries=2):
    """/api/chat with a retry on 500. gpt-oss now and then emits a tool call
    Ollama's harmony parser chokes on and the server answers 500 after the
    tokens are already generated; a fresh sample almost always parses."""
    for i in range(retries + 1):
        try:
            return _api("/api/chat", body)
        except OllamaError as e:
            if e.code != 500 or i == retries:
                raise
            _log(f"ollama 500, retry {i + 1}/{retries}: {e.why[:200]}")
            time.sleep(2)


def ask(question, system=None, max_rounds=MAX_ROUNDS, tools=True):
    """One question through the tool loop. Returns (answer, tools_used).
    tools=False sends no tool specs (facts already in the question), which
    takes the tool-call parser, and its 500s, out of the picture.
    Caller holds _GEN."""
    msgs = [{"role": "system", "content": system or _system()},
            {"role": "user", "content": question}]
    used = []
    for _ in range(max_rounds):
        body = {"model": MODEL, "messages": msgs,
                "stream": False, "keep_alive": KEEP_ALIVE, "think": THINK,
                "options": {"num_ctx": NUM_CTX, "temperature": 0.2}}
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
def send(text):
    """lumo_uplink target. Runs on the uplink worker thread, so it only
    checks and hands off; the answer is posted to the rail when ready.
    Returns (ok, detail) for the UPLINK job."""
    if not overwatch_auth.unlocked():
        return False, "board is locked"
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
    return True, f"handed to {NAME}" + (" (waking up)" if why == "cold" else "")


def _answer(text, why):
    t0 = time.time()
    try:
        rail(RAIL_CHAT, "TASK", f"Q: {text[:240]}"
             + ("  (waking up)" if why == "cold" else ""))
        alarms = [l.split("|", 2)[2] for l in t_read_alerts(150).splitlines()
                  if l.startswith(("WARN|", "ERROR|")) and l.count("|") >= 2
                  and l.split("|")[1] == ALARM_TASK][-5:]
        ctx = ("\n[Alarms currently on the rail: "
               + ("; ".join(alarms) if alarms else "none") + "]"
               "\n(Answer in at most 6 short lines. Never call things all "
               "good while an alarm above is unexplained.)")
        with _GEN:
            answer, used = ask(text + ctx)
        if used:
            rail(RAIL_CHAT, "STEP", "checked: " + ", ".join(dict.fromkeys(used)))
        for line in _lines(answer or "(no answer)"):
            rail(RAIL_CHAT, "STEP", line)
        dt = time.time() - t0
        rail(RAIL_CHAT, "DONE", f"answered in {dt:.0f}s")
        _STATS["asked"] += 1
        _log(f"answered in {dt:.1f}s, tools={used}")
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
    q = (f"A rulebook alarm just fired ({sev}): \"{alarm}\". Check the "
         "relevant lane with board_status, then give ONE line, max 220 "
         "characters: what tripped, the likely cause, what to check. "
         "Use the fleet notes. No preamble.")
    ans, _ = ask(q, max_rounds=3)
    return (_lines(ans, 1) or ["(no take)"])[0][:240]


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
                    continue
                stamps.append(now)
                with _GEN:
                    line = take(sev, alarm)
                rail(RAIL_ALERT, sev, f"re: {alarm[:40]}, {line}")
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
    alerts = "\n".join(l for l in t_read_alerts(40).splitlines()
                       if "|VIRGIL" not in l[:20]) or "(no alerts)"
    q = ("Patrol report. Current board status (JSON):\n"
         + t_board_status()[:4000] + "\n\nRecent rail alerts:\n"
         + alerts[-2500:] + "\n\nUse ONLY these readings, call no tools. "
         "Give ONE line, max 220 characters, on the state of the fleet. "
         "Start the line with GREEN if nothing needs attention, otherwise "
         "with WATCH and name the problem. No preamble.")
    ans, _ = ask(q, max_rounds=1, tools=False)
    line = (_lines(ans, 1) or ["(no report)"])[0][:240]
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
    alarms = [l for l in t_read_alerts(150).splitlines()
              if l.startswith(("WARN|", "ERROR|"))
              and not l.split("|")[1].startswith("VIRGIL")]
    facts["alarms_recent"] = alarms[-12:] or "none in the rail log"
    errs = t_read_console(12, "ERROR")
    facts["console_errors"] = errs if "no matching" not in errs else "none"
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
    alarms = [l.split("|", 2)[2] for l in t_read_alerts(150).splitlines()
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
    try:
        m = json.loads(t_market_read())
    except (ValueError, TypeError):
        return "MARKET: no data (" + t_market_read()[:120] + ")"
    kr = lambda v: f"{v:+,.0f}".replace(",", " ") + " kr"
    mtd = m.get("month_to_date_pct")
    verdict = ("no month data yet" if mtd is None else
               "month looking good" if mtd >= 1 else
               "month is noodles" if mtd <= -1 else "month flat")
    parts = [f"capital {m['capital_sek']:,.0f} kr".replace(",", " "),
             f"day {kr(m['day_pl_sek'])}"]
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
         "mention them. Write 2 to 3 short lines: overnight SnapRAID sync "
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
        try:
            now = datetime.datetime.now()
            st = _load_state()
            today = now.strftime("%Y-%m-%d")
            if (BRIEF_HOUR <= now.hour < BRIEF_LAST_HOUR
                    and st.get("brief_day") != today):
                ok, why = _preflight(background=True)
                if ok:
                    with _GEN:
                        lines = morning_brief()
                    rail(RAIL_BRIEF, "TASK",
                         f"morning brief {now.strftime('%a %d %b')}")
                    for l in lines:
                        rail(RAIL_BRIEF, "STEP", l)
                    rail(RAIL_BRIEF, "DONE", "that's the night, choom")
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
                        ev, line = round_report()
                    rail(RAIL_ROUND, ev, line)
                    _STATS["rounds"] += 1
                    _log(f"round report posted ({ev})")
                else:
                    _log(f"round report skipped ({why})")
        except Exception as e:
            _log(f"report loop error: {e!r}")
        _STOP.wait(60)
