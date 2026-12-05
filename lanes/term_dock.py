"""TERM DOCK - Windows-Terminal-grade terminal for the Argus board.

Backend : one ConPTY (pywinpty) per tab, any number of tabs, profiles for
          local pwsh|powershell|cmd / TorrentPi ssh / NAS ssh. Output kept in a per-session
          ring so every view (dock, popout, a reloaded page) replays history.
          Views long-poll term_poll(): one pending bridge call carries output
          for every tab, so keystroke echo is as fast as the bridge (no 250ms
          tick).
Frontend: xterm.js (vendored, MIT) in lanes\\vendor - real VT
          emulation, 256/truecolor, alt screen (htop, nano, vim), mouse,
          selection, scrollback, fit-to-dock resize.
Keys    : Ctrl+C copies when text is selected, else sends ^C. Ctrl+V and
          Ctrl+Shift+V paste, Ctrl+Shift+C copies, right-click copies the
          selection or pastes. Ctrl+Shift+T new tab, Ctrl+Shift+W close tab,
          Ctrl+Tab / Ctrl+Shift+Tab cycle, Ctrl+= / Ctrl+- / Ctrl+0 font size.

The host (lane_composer_prototype.py) owns the window; it only imports this
module: HostApi/PopoutApi inherit TermApi, compose() inlines head_assets(),
HOST_BODY carries DOCK_TERM_HTML and HOST_JS gets TERM_JS appended.

TERMFIX (2026-12-05) - the four input bugs, and what killed each:
  * Wrong spot / vanishing echo: the local tab spawned at a made-up 120x30 before
    any view existed, then got resized under ConPTY's feet; and dock +
    popout fought over one PTY size. Now a tab spawns only when a view has
    a real fitted size, junk sizes (hidden dock, 0px) are refused, and the
    view you last focused/typed in owns the size.
  * Enter dead: Session.start() had no lock, so two views racing could
    spawn TWO processes and keys went to the orphan nobody read (log:
    "t3 nas spawned" twice in one second). Start is locked now. JS input
    also had no timeout: one lost bridge reply wedged a tab's queue
    forever. Input now carries a seq + view id, retries on timeout, and
    Python drops a seq it already wrote, so a retry can never run a
    command twice.
  * Stray input / repeats: every xterm view (dock, popout, a replay after
    reload) auto-answers terminal queries (cursor-position, DA...) and all
    answers went into the shell. Python now counts the queries the program
    actually asked and forwards exactly one answer per query; replayed
    history never answers at all.
"""
import base64
import ctypes
import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

HERE = Path(__file__).parent
VENDOR = HERE / "vendor"
PREFS_FILE = Path(__import__("os").environ.get("APPDATA", Path.home())) / "Argus" / "state" / "term_prefs.json"
import argus_config as _cfg
WORKDIR = _cfg.terminal_cwd()
RING_CHARS = 2_000_000          # per-session replay history (~ a lot of lines)

_log = print                    # host swaps in blog()


def set_logger(fn):
    global _log
    _log = fn


# ----------------------------------------------------------------- profiles --
def _local_shell():
    """Best local shell this PC has: PowerShell 7 (pwsh), else the Windows
    PowerShell that ships with every Windows (powershell.exe), else cmd.
    0.1.2 hard-coded pwsh, so a stock Windows got "[spawn failed ... pwsh]"."""
    import shutil
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    for name, fallback in (
            ("pwsh", None),
            ("powershell", os.path.join(sysroot, "System32", "WindowsPowerShell",
                                        "v1.0", "powershell.exe"))):
        exe = shutil.which(name) or (fallback if fallback and os.path.isfile(fallback) else None)
        if exe:
            return "ps", exe
    return "cmd", os.environ.get("ComSpec") or os.path.join(sysroot, "System32", "cmd.exe")


def _pwsh_cmd():
    kind, exe = _local_shell()
    if kind == "cmd":
        return [exe, "/K", "echo", "ARGUS TERMINAL READY (cmd: no PowerShell found)"]
    # PredictionSource needs PSReadLine 2.1+; Windows PowerShell 5.1 ships
    # 2.0, so guard it instead of greeting the user with a red error.
    script = ("try { Set-PSReadLineOption -PredictionSource None -ErrorAction Stop } catch {}; "
              "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
              "$OutputEncoding=[Text.Encoding]::UTF8; "
              "Write-Host 'ARGUS TERMINAL READY' "
              "-ForegroundColor Magenta")
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    # a list, not a string: pywinpty splits strings with shlex(posix=False),
    # which keeps the quotes around "C:\Program Files\..." and then can't find it
    return [exe, "-NoLogo", "-NoExit", "-EncodedCommand", enc]


_SSH = r"C:\Windows\System32\OpenSSH\ssh.exe -o ServerAliveInterval=30 -o ServerAliveCountMax=3 "
PROFILES = {"katana": {"title": "LOCAL", "cmd": _pwsh_cmd}}
for _role in ("torrentpi", "nas"):
    _m = _cfg.machine(_role)
    if _m["host"] and _m["admin_user"]:
        PROFILES[_role] = {"title": _m["label"],
                           "cmd": (lambda t=f"{_m['admin_user']}@{_m['host']}": _SSH + t)}
DEFAULT_TABS = tuple(PROFILES)
_BOOT_PROFILES = set(PROFILES)


def refresh_profiles():
    """Machines added from the ADD + chooser get a terminal profile (the
    tab + menu) live. Only the boot machines open a tab by themselves."""
    try:
        ms = _cfg.load().get("machines") or {}
    except Exception:
        return
    for key in ms:
        if key in _BOOT_PROFILES or not key.replace("_", "").isalnum():
            continue
        m = _cfg.machine(key)
        if m["host"] and m["admin_user"]:
            PROFILES[key] = {"title": m["label"],
                             "cmd": (lambda t=f"{m['admin_user']}@{m['host']}": _SSH + t)}
        else:
            PROFILES.pop(key, None)
    for key in [k for k in PROFILES if k not in _BOOT_PROFILES and k not in ms]:
        PROFILES.pop(key, None)


def _pty_env():
    """Environment for every tab: a full-color terminal, like Windows
    Terminal gives. Drop NO_COLOR/TERM=dumb a parent process may carry."""
    env = dict(os.environ)
    for k in ("NO_COLOR", "TERM", "CI"):
        env.pop(k, None)
    env["COLORTERM"] = "truecolor"
    env["TERM_PROGRAM"] = "ArgusHUD"
    return env


# ------------------------------------------------------- terminal queries --
# Sequences a program sends to ASK the terminal something, and the answers
# xterm.js sends back on its own. One answer per question reaches the PTY.
_QUERY_RE = re.compile(
    r"\x1b\[\??[56]n"                 # DSR status / cursor position
    r"|\x1b\[[>=]?0?c"                # DA1 / DA2 / DA3
    r"|\x1b\[\??\d+\$p"               # DECRQM
    r"|\x1b\]\d+;\?(?:\x07|\x1b\\)"   # OSC colour query
    r"|\x1b\[>0?q"                    # XTVERSION
    r"|\x1bP\$q[^\x1b]*\x1b\\")       # DECRQSS
_REPLY_RE = re.compile(
    r"\x1b\[\??\d+(?:;\d+)*R"         # CPR
    r"|\x1b\[\d?n"                    # DSR status ok
    r"|\x1b\[[?>=][\d;]*c"            # DA answers
    r"|\x1b\[\??\d+;\d+\$y"           # DECRQM answer
    r"|\x1b\]\d+;rgb:[0-9a-fA-F/]+(?:\x07|\x1b\\)"
    r"|\x1bP[^\x1b]*\x1b\\")          # DCS answers (XTVERSION, DECRQSS)
_QUERY_TTL = 30.0                     # an unanswered query stops counting
MIN_ROWS, MIN_COLS = 4, 20            # smaller = a hidden/collapsed view


def _sane(rows, cols):
    try:
        return int(rows) >= MIN_ROWS and int(cols) >= MIN_COLS
    except Exception:
        return False


# ------------------------------------------------------------------ sessions --
COND = threading.Condition()     # notified on any output / session-list change
SESSIONS = {}                    # sid -> Session (insertion order = tab order)
_LIST_VER = [0]
_NEXT = [0]


class Session:
    def __init__(self, profile):
        _NEXT[0] += 1
        self.sid = f"t{_NEXT[0]}"
        self.profile = profile
        self.title = PROFILES[profile]["title"]
        self.proc = None
        self.alive = False
        self.started = False
        self.chunks = deque()
        self.kept = 0                 # chars in self.chunks
        self.total = 0                # chars ever produced (monotonic cursor)
        self.size = (30, 120)
        self.sized = False            # a real view has reported its size
        self.size_owner = None        # view id whose size the PTY follows
        self.wlock = threading.Lock()
        self.slock = threading.Lock() # one spawn at a time (double-spawn bug)
        self.gen = 0                  # bumps on restart: stale readers stop
        self.queries = deque()        # times of unanswered terminal queries
        self._qtail = ""
        self.seqs = {}                # view id -> last input seq written
        self._drop_log = 0.0

    # -- terminal queries ---------------------------------------------------
    def _count_queries(self, data):
        s = self._qtail + data
        n = len(_QUERY_RE.findall(s)) - len(_QUERY_RE.findall(self._qtail))
        self._qtail = s[-24:]
        if n > 0:
            now = time.time()
            with COND:
                for _ in range(n):
                    self.queries.append(now)
                while len(self.queries) > 16:
                    self.queries.popleft()

    def _filter_replies(self, data):
        """Keep one answer per open query, drop the rest (2nd view, replay)."""
        out, dropped = [], 0
        now = time.time()
        with COND:
            while self.queries and now - self.queries[0] > _QUERY_TTL:
                self.queries.popleft()
            pos = 0
            for m in _REPLY_RE.finditer(data):
                out.append(data[pos:m.start()])
                pos = m.end()
                if self.queries:
                    self.queries.popleft()
                    out.append(m.group(0))
                else:
                    dropped += 1
            out.append(data[pos:])
        if dropped and now - self._drop_log > 60:
            self._drop_log = now
            _log(f"term: {self.sid} dropped {dropped} unasked terminal reply(s)")
        return "".join(out)

    # -- output ring ------------------------------------------------------
    def _emit(self, data):
        with COND:
            self.chunks.append(data)
            self.kept += len(data)
            self.total += len(data)
            while self.kept > RING_CHARS and len(self.chunks) > 1:
                self.kept -= len(self.chunks.popleft())
            COND.notify_all()

    def read_from(self, cursor):
        """(chunk, new_cursor). Caller holds COND."""
        base = self.total - self.kept
        if cursor < base:
            cursor = base
        if cursor >= self.total:
            return "", self.total
        need = self.total - cursor          # walk back only as far as needed
        parts, got = [], 0
        for ch in reversed(self.chunks):
            parts.append(ch)
            got += len(ch)
            if got >= need:
                break
        joined = "".join(reversed(parts))
        return joined[len(joined) - need:], self.total

    # -- process ------------------------------------------------------------
    def start(self):
        from winpty import PtyProcess
        with self.slock:              # racing views: second caller waits, sees alive
            if self.alive:
                return
            rows, cols = self.size
            cmd = PROFILES[self.profile]["cmd"]()
            self.gen += 1
            gen = self.gen
            with COND:
                self.queries.clear()
                self._qtail = ""
            try:
                proc = PtyProcess.spawn(cmd, cwd=WORKDIR, dimensions=(rows, cols),
                                        env=_pty_env())
            except Exception as e:
                self._emit(f"\r\n\x1b[91m[spawn failed: {e}]\x1b[0m\r\n")
                _log(f"term: {self.sid} {self.profile} spawn FAILED: {e}")
                return
            self.proc = proc
            self.alive = True
            self.started = True
            threading.Thread(target=self._reader, args=(gen, proc), daemon=True,
                             name=f"term-{self.sid}").start()
        _log(f"term: {self.sid} {self.profile} spawned ({cols}x{rows})")
        _bump()

    def _reader(self, gen, proc):
        try:
            while True:
                data = proc.read(65536)
                if not data:
                    if not proc.isalive():
                        break
                    time.sleep(0.01)
                    continue
                if gen != self.gen:
                    return
                self._count_queries(data)
                self._emit(data)
        except Exception:
            pass
        if gen != self.gen:
            return
        code = None
        try:
            code = proc.exitstatus
        except Exception:
            pass
        self.alive = False
        self._emit("\r\n\x1b[90m[process exited"
                   + (f" with code {code}" if code not in (None, 0) else "")
                   + " - press Enter to restart]\x1b[0m\r\n")
        _log(f"term: {self.sid} {self.profile} exited (code {code})")
        _bump()

    def write(self, data, kind="key", view="", seq=0, rows=0, cols=0):
        """Returns 'ok', 'dup' (seq already written: a retry) or 'busy'.
        kind='reply' = xterm's automatic answer to a terminal query."""
        try:
            seq = int(seq or 0)
        except Exception:
            seq = 0
        if not self.wlock.acquire(timeout=3.0):
            return "busy"                 # JS retries the same seq later
        try:
            if view and seq:
                if seq <= self.seqs.get(view, 0):
                    return "dup"          # a retry of input already written
                self.seqs[view] = seq     # mark BEFORE writing: lost > doubled
            if kind == "reply":
                data = self._filter_replies(data)
            if not data:
                return "ok"
            if not self.alive:
                if kind != "reply" and self.sized and ("\r" in data or not self.started):
                    self.start()
                return "ok"
            if view and kind != "reply" and view != self.size_owner and _sane(rows, cols):
                self.size_owner = view    # typing here: the PTY follows this view
                self.resize(rows, cols)
            # big pastes go in slices: one huge ConPTY write can stall/drop
            for i in range(0, len(data), 2048):
                self.proc.write(data[i:i + 2048])
                if len(data) > 2048:
                    time.sleep(0.004)
            return "ok"
        finally:
            self.wlock.release()

    def resize(self, rows, cols):
        if not _sane(rows, cols):
            return False                  # hidden dock / 0px pane: never shrink to it
        rows, cols = int(rows), int(cols)
        self.sized = True
        if (rows, cols) == self.size and self.alive:
            return True
        self.size = (rows, cols)
        if self.alive:
            try:
                self.proc.setwinsize(rows, cols)
            except Exception:
                pass
        return True

    def size_from(self, rows, cols, view="", focused=False):
        """A view reports its fitted size. The focused view (or the one that
        typed last) owns the PTY size; an unfocused view can't steal it."""
        if not _sane(rows, cols):
            return False
        if view:
            if focused or self.size_owner is None:
                self.size_owner = view
            elif self.size_owner != view:
                return False
        return self.resize(rows, cols)

    def close(self):
        self.gen += 1
        self.alive = False
        try:
            if self.proc is not None:
                self.proc.terminate(force=True)
        except Exception:
            pass

    def info(self):
        return {"sid": self.sid, "profile": self.profile, "title": self.title,
                "alive": self.alive, "started": self.started}


def _bump():
    with COND:
        _LIST_VER[0] += 1
        COND.notify_all()


def new_session(profile, start=False):
    if profile not in PROFILES:
        profile = "katana"
    s = Session(profile)
    same = [x for x in SESSIONS.values() if x.profile == profile]
    if same:
        s.title = f"{s.title} {len(same) + 1}"
    with COND:
        SESSIONS[s.sid] = s
    if start:
        s.start()
    _bump()
    return s


_INIT_LOCK = threading.Lock()


def ensure_default():
    """Boot tabs. None spawn here: each spawns when a view shows it at its
    real size (TERMFIX: a 120x30 spawn then resize = wrong-spot input)."""
    with _INIT_LOCK:
        if SESSIONS:
            return
        for p in DEFAULT_TABS:
            new_session(p)


def session_list():
    with COND:
        return [s.info() for s in SESSIONS.values()], _LIST_VER[0]


# ----------------------------------------------------------------- clipboard --
def _clip_get():
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetClipboardData.restype = ctypes.c_void_p
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    for _ in range(10):
        if u.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return ""
    try:
        h = u.GetClipboardData(13)          # CF_UNICODETEXT
        if not h:
            return ""
        p = k.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else ""
        finally:
            k.GlobalUnlock(h)
    finally:
        u.CloseClipboard()


def _clip_set(text):
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    k.GlobalAlloc.restype = ctypes.c_void_p
    k.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
    k.GlobalLock.restype = ctypes.c_void_p
    k.GlobalLock.argtypes = [ctypes.c_void_p]
    k.GlobalUnlock.argtypes = [ctypes.c_void_p]
    u.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
    u.SetClipboardData.restype = ctypes.c_void_p
    data = str(text).replace("\r\n", "\n").replace("\n", "\r\n")
    buf = ctypes.create_unicode_buffer(data)
    size = ctypes.sizeof(buf)
    for _ in range(10):
        if u.OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        return False
    try:
        u.EmptyClipboard()
        h = k.GlobalAlloc(0x0002, size)     # GMEM_MOVEABLE
        p = k.GlobalLock(h)
        ctypes.memmove(p, buf, size)
        k.GlobalUnlock(h)
        return bool(u.SetClipboardData(13, h))
    finally:
        u.CloseClipboard()


# --------------------------------------------------------------------- prefs --
def _prefs():
    try:
        return json.loads(PREFS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ----------------------------------------------------------------------- API --
class TermApi:
    """Mixed into HostApi and PopoutApi (each window keeps its own api
    object - bridge-deadlock doctrine - but they share these sessions)."""

    def term_sessions(self):
        ensure_default()
        refresh_profiles()
        lst, ver = session_list()
        return json.dumps({"sessions": lst, "ver": ver,
                           "profiles": {k: v["title"] for k, v in PROFILES.items()},
                           "prefs": _prefs()})

    def term_poll(self, cursors_json="{}", wait=20):
        """Long-poll: returns as soon as any tab has output past its cursor
        or the tab list changed; else after `wait` seconds."""
        ensure_default()
        try:
            cur = json.loads(cursors_json or "{}")
        except Exception:
            cur = {}
        ver_seen = int(cur.pop("_ver", -1))
        deadline = time.time() + max(0.0, min(float(wait), 25.0))
        with COND:
            while True:
                out = {}
                for sid, s in SESSIONS.items():
                    c = int(cur.get(sid, 0) or 0)
                    if s.total > c:
                        chunk, nc = s.read_from(c)
                        out[sid] = {"d": chunk, "c": nc}
                if out or _LIST_VER[0] != ver_seen:
                    return json.dumps({"out": out, "ver": _LIST_VER[0]})
                left = deadline - time.time()
                if left <= 0:
                    return json.dumps({"out": {}, "ver": _LIST_VER[0]})
                COND.wait(left)

    def term_input(self, sid, data, kind="key", view="", seq=0, rows=0, cols=0):
        s = SESSIONS.get(sid)
        if s is None:
            return json.dumps({"ok": False, "err": "no such tab", "gone": True})
        try:
            r = s.write(str(data), kind, str(view or ""), seq, rows, cols)
            return json.dumps({"ok": r != "busy", "r": r})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    def term_activate(self, sid, rows=0, cols=0, view="", focused=False):
        """A view showed this tab: size it, and spawn it if never started -
        but only once a real size is known."""
        s = SESSIONS.get(sid)
        if s is None:
            return json.dumps({"ok": False})
        s.size_from(rows, cols, str(view or ""), bool(focused))
        if not s.started and s.sized:
            s.start()
        return json.dumps({"ok": True, "started": s.started, "sized": s.sized})

    def term_set_size(self, sid, rows, cols, view="", focused=False):
        s = SESSIONS.get(sid)
        ok = s is not None and s.size_from(rows, cols, str(view or ""), bool(focused))
        return json.dumps({"ok": bool(ok)})

    def term_new(self, profile, rows=0, cols=0, view=""):
        s = new_session(profile)
        if s.size_from(rows, cols, str(view or ""), True):
            s.start()                     # else the first term_activate spawns it
        return json.dumps({"ok": True, "sid": s.sid})

    def term_close(self, sid):
        with COND:
            s = SESSIONS.pop(sid, None)
        if s is not None:
            s.close()
            _log(f"term: {sid} {s.profile} tab closed")
        _bump()
        return json.dumps({"ok": True})

    def term_restart(self, sid):
        s = SESSIONS.get(sid)
        if s is None:
            return json.dumps({"ok": False})
        s.close()
        s._emit("\r\n\x1b[90m[restarting]\x1b[0m\r\n")
        s.start()
        return json.dumps({"ok": True})

    def term_clip_get(self):
        try:
            return json.dumps({"ok": True, "text": _clip_get()})
        except Exception as e:
            return json.dumps({"ok": False, "text": "", "err": str(e)})

    def term_clip_set(self, text):
        try:
            return json.dumps({"ok": _clip_set(text)})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    def term_open_url(self, url):
        url = str(url)
        if url.startswith(("http://", "https://")):
            try:
                os.startfile(url)
                return json.dumps({"ok": True})
            except Exception as e:
                return json.dumps({"ok": False, "err": str(e)})
        return json.dumps({"ok": False, "err": "only http(s) links"})

    def term_save_prefs(self, prefs_json):
        try:
            p = _prefs()
            p.update(json.loads(prefs_json))
            PREFS_FILE.write_text(json.dumps(p), encoding="utf-8")
            return json.dumps({"ok": True})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})


# ------------------------------------------------------------- vendor assets --
VENDOR_FILES_JS = ("xterm.js", "addon-fit.js", "addon-web-links.js")
VENDOR_FILES_CSS = ("xterm.css",)


def head_assets():
    """<style>+<script> blocks for the vendored xterm.js, inlined (the
    board is an html= page, it has no file origin to load from)."""
    css, js, missing = [], [], []
    for f in VENDOR_FILES_CSS:
        p = VENDOR / f
        if p.exists():
            css.append(p.read_text(encoding="utf-8"))
        else:
            missing.append(f)
    for f in VENDOR_FILES_JS:
        p = VENDOR / f
        if p.exists():
            js.append(p.read_text(encoding="utf-8").replace("</script", "<\\/script"))
        else:
            missing.append(f)
    if missing:
        _log(f"term: vendor files missing: {', '.join(missing)}")
    return ("<style>" + "\n".join(css) + "</style>"
            + "".join(f"<script>\n{j}\n</script>" for j in js))


# ------------------------------------------------------------------ frontend --
TERM_CSS = r"""
#td-host { flex:1 1 auto; min-height:0; position:relative; }
.td-pane { position:absolute; inset:2px 0 0 6px; display:none; }
.td-pane.on { display:block; }
.td-pane .xterm { height:100%; }
.td-pane .xterm-viewport { background:transparent !important; }
.td-pane .xterm-viewport::-webkit-scrollbar { width:8px; }
.td-pane .xterm-viewport::-webkit-scrollbar-thumb { background:rgba(255,42,109,.45);
  border-radius:1px; box-shadow:0 0 8px rgba(255,42,109,.65); }
.td-pane .xterm-viewport::-webkit-scrollbar-track { background:rgba(255,0,60,.04); }
#td-missing { color:#FF003C; padding:10px; font-size:11px; }
.td-tabs { display:flex; align-items:center; gap:2px; min-width:0; overflow:hidden; }
.td-tab { display:flex; align-items:center; gap:5px; background:none;
  border:1px solid transparent; color:var(--dim,#8a7a80); font-family:inherit;
  font-size:10px; letter-spacing:1px; padding:2px 4px 2px 8px; cursor:pointer;
  border-radius:1px; white-space:nowrap; user-select:none; }
.td-tab.on { color:var(--red,#FF003C); border-color:var(--border,rgba(255,0,60,.35));
  background:rgba(255,0,60,.10); }
.td-tab:hover:not(.on) { color:var(--text,#F0CDD3); }
.td-tab i { width:5px; height:5px; border-radius:50%; background:#6DFF8C;
  box-shadow:0 0 4px #6DFF8C; }
.td-tab i.off { background:#555; box-shadow:none; }
.td-tab i.idle { background:#FCEE0C; box-shadow:none; opacity:.6; }
.td-tab b { font-weight:normal; opacity:.45; padding:0 3px; }
.td-tab b:hover { opacity:1; color:#fff; }
.td-plus { position:relative; }
.td-menu { position:absolute; top:100%; left:0; z-index:50; min-width:150px;
  background:rgba(8,10,16,.97); border:1px solid rgba(255,0,60,.35);
  box-shadow:0 6px 24px rgba(0,0,0,.6); padding:3px 0; }
.td-menu div { padding:4px 12px; font-size:10px; letter-spacing:1px;
  color:var(--text,#F0CDD3); cursor:pointer; white-space:nowrap; }
.td-menu div:hover { background:rgba(255,0,60,.15); color:#fff; }
.td-menu div small { color:var(--dim,#8a7a80); margin-left:8px; letter-spacing:0; }
#dock.con .td-tab.on { color:var(--dim,#8a7a80); background:none; border-color:transparent; }
#dock-grip { flex:0 0 5px; cursor:ns-resize; margin:0 8px; }
#dock-grip:hover, #dock-grip.drag { background:linear-gradient(transparent 1px,
  rgba(255,0,60,.55) 2px, rgba(255,0,60,.55) 3px, transparent 4px); }
"""

# Markup for the dock's head (tabs) + body (terminal host). The host keeps
# its CONSOLE tab, SAVE LOG and POP OUT buttons around these.
DOCK_TABS_HTML = (
    '<span class="td-tabs" id="td-tabs"></span>'
    '<span class="td-plus"><button class="dtab" id="td-plus" '
    'title="new tab (Ctrl+Shift+T = same profile)" '
    'onclick="tdMenu(event)">+</button>'
    '<div class="td-menu" id="td-menu" hidden></div></span>')
DOCK_HOST_HTML = '<div id="td-host"></div>'

# JS: raw string (lesson 13: escapes must survive into the page as text).
TERM_JS = r"""
/* ==== TERM DOCK: xterm.js views over the shared ConPTY sessions ==== */
const TD = { views:{}, order:[], active:null, cursors:{}, ver:-1, q:{},
             fontSize:12, started:false, visible:true, profiles:{},
             host:null, tabsEl:null, onShow:null,
             /* TERMFIX: this window's id + input seq (Python dedupes retries) */
             viewId:'v' + Math.random().toString(36).slice(2, 10), seq:0 };
/* xterm.js's automatic answers to terminal queries (CPR, DA, DECRQM, OSC
   colour, DCS). Sent as kind 'reply' so Python passes one per question. */
const TD_REPLY_RE = /^(?:\x1b\[\??\d+(?:;\d+)*R|\x1b\[\d?n|\x1b\[[?>=][\d;]*c|\x1b\[\??\d+;\d+\$y|\x1b\]\d+;rgb:[0-9a-fA-F\/]+(?:\x07|\x1b\\)|\x1bP[^\x1b]*\x1b\\)+$/;
const TD_MIN_ROWS = 4, TD_MIN_COLS = 20;
const TD_THEME = {
  background:'rgba(0,0,0,0)', foreground:'#F0CDD3', cursor:'#FF2A6D',
  cursorAccent:'#050608', selectionBackground:'rgba(255,42,109,.38)',
  selectionForeground:'#FFFFFF',
  black:'#0C0C0C', red:'#FF003C', green:'#3DDC84', yellow:'#FCEE0C',
  blue:'#4C8DFF', magenta:'#D44CFF', cyan:'#00E5FF', white:'#D6CDD0',
  brightBlack:'#767676', brightRed:'#FF4D7A', brightGreen:'#7DFFB0',
  brightYellow:'#FFF57A', brightBlue:'#8CB8FF', brightMagenta:'#EE8CFF',
  brightCyan:'#7AEBFF', brightWhite:'#FFFFFF' };
function tdApi(){ return window.pywebview && window.pywebview.api; }
function tdEsc(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;')
  .replace(/"/g,'&quot;'); }
function tdHave(){ return typeof Terminal === 'function'; }

function tdInit(hostId, tabsId){
  if(TD.started) return;
  TD.started = true;
  TD.host = document.getElementById(hostId);
  TD.tabsEl = document.getElementById(tabsId);
  if(!tdHave()){
    TD.host.innerHTML = '<div id="td-missing">xterm.js not vendored '
      + '(lanes\\vendor) - terminal unavailable</div>';
    return;
  }
  if(typeof ResizeObserver === 'function'){
    new ResizeObserver(function(){ tdFitSoon(); }).observe(TD.host);
  }
  window.addEventListener('resize', tdFitSoon);
  /* dock and popout share the PTYs: whichever window gets focus re-asserts
     its own size, so the shell always matches the view being typed in */
  window.addEventListener('focus', function(){
    Object.values(TD.views).forEach(function(v){ v.rows = 0; });
    tdFitSoon();
    /* back from another app / the lock screen: keys go to the terminal
       again instead of nowhere (Enter "not responding") */
    setTimeout(function(){
      const a = document.activeElement, v = TD.views[TD.active];
      if(v && TD.visible && (!a || a === document.body)) v.term.focus();
    }, 0);
  });
  document.addEventListener('mousedown', function(ev){
    const m = document.getElementById('td-menu');
    if(m && !m.hidden && !ev.target.closest('.td-plus')) m.hidden = true;
  });
  tdSync().then(tdPollLoop);
}

async function tdSync(){
  try{
    const r = JSON.parse(await tdApi().term_sessions());
    TD.profiles = r.profiles || {};
    if(r.prefs && r.prefs.fontSize) TD.fontSize = r.prefs.fontSize;
    if(!TD.prefsDone && r.prefs){
      TD.prefsDone = true;
      if(TD.applyDockHeight) TD.applyDockHeight(r.prefs.dockHeight);
    }
    tdApplyList(r.sessions, r.ver);
  }catch(e){ try{ window.__errs && window.__errs.push('tdSync '+e.message); }catch(e2){} }
}

function tdApplyList(list, ver){
  TD.ver = ver;
  const ids = list.map(function(s){ return s.sid; });
  Object.keys(TD.views).forEach(function(sid){
    if(ids.indexOf(sid) < 0){
      try{ TD.views[sid].term.dispose(); }catch(e){}
      TD.views[sid].el.remove();
      delete TD.views[sid]; delete TD.cursors[sid];
    }
  });
  list.forEach(function(s){
    if(!TD.views[s.sid]) tdMakeView(s);
    TD.views[s.sid].info = s;
  });
  TD.order = ids;
  if(!TD.active || ids.indexOf(TD.active) < 0) TD.active = ids[0] || null;
  tdDrawTabs();
  tdShow(TD.active);
}

function tdMakeView(s){
  const el = document.createElement('div');
  el.className = 'td-pane';
  TD.host.appendChild(el);
  const term = new Terminal({
    fontFamily:'"Cascadia Mono", "Cascadia Code", Consolas, monospace',
    fontSize:TD.fontSize, lineHeight:1.1, cursorBlink:true, cursorStyle:'bar',
    scrollback:10000, allowTransparency:true, theme:TD_THEME,
    rightClickSelectsWord:false, macOptionIsMeta:false,
    windowsPty:{ backend:'conpty', buildNumber:26200 },
    minimumContrastRatio:1 });
  const fit = new FitAddon.FitAddon();
  term.loadAddon(fit);
  try{
    term.loadAddon(new WebLinksAddon.WebLinksAddon(function(ev, uri){
      tdApi().term_open_url(uri); }));
  }catch(e){}
  term.open(el);
  const v = { sid:s.sid, el:el, term:term, fit:fit, info:s, rows:0, cols:0,
              backlog:true, replay:false, lastKey:0, tries:0 };
  TD.views[s.sid] = v;
  TD.cursors[s.sid] = TD.cursors[s.sid] || 0;
  term.onData(function(d){ tdOnData(v, d); });
  term.onBinary(function(d){ tdOnData(v, d); });
  term.onResize(function(){ tdPushSize(v); });
  term.onTitleChange(function(t){ v.title = t; tdDrawTabs(); });
  term.attachCustomKeyEventHandler(function(ev){ return tdKey(ev, v); });
  el.addEventListener('contextmenu', function(ev){
    ev.preventDefault();
    if(term.hasSelection()){ tdCopy(term); } else { tdPaste(v); }
  });
  el.addEventListener('wheel', function(ev){
    if(!ev.ctrlKey) return;
    ev.preventDefault();
    tdFont(ev.deltaY < 0 ? 1 : -1);
  }, { passive:false });
  return v;
}

function tdKey(ev, v){
  if(ev.type !== 'keydown') return true;
  v.lastKey = Date.now();
  const k = (ev.key || '').toLowerCase();
  const ctrl = ev.ctrlKey && !ev.altKey && !ev.metaKey;
  const stop = function(){ ev.preventDefault(); ev.stopPropagation(); return false; };
  if(ctrl && !ev.shiftKey && k === 'c' && v.term.hasSelection()){ tdCopy(v.term); return stop(); }
  if(ctrl && ev.shiftKey && k === 'c'){ tdCopy(v.term); return stop(); }
  if(ctrl && k === 'v'){ tdPaste(v); return stop(); }
  if(ctrl && ev.shiftKey && k === 't'){ tdNew(v.info.profile); return stop(); }
  if(ctrl && ev.shiftKey && k === 'w'){ tdClose(v.sid); return stop(); }
  if(ctrl && k === 'tab'){ tdCycle(ev.shiftKey ? -1 : 1); return stop(); }
  if(ctrl && (k === '=' || k === '+')){ tdFont(1); return stop(); }
  if(ctrl && k === '-'){ tdFont(-1); return stop(); }
  if(ctrl && k === '0'){ tdFont(0); return stop(); }
  if(ev.key === 'F5' || ev.key === 'F12'){ return true; }  /* xterm sends them */
  return true;
}

async function tdCopy(term){
  const t = term.getSelection();
  if(!t) return;
  try{ await tdApi().term_clip_set(t); }catch(e){}
  term.clearSelection();
}
async function tdPaste(v){
  try{
    const r = JSON.parse(await tdApi().term_clip_get());
    if(r.text) v.term.paste(r.text);   /* honours bracketed paste */
  }catch(e){}
  v.term.focus();
}

function tdOnData(v, d){
  /* a query answer xterm produced by itself (not a key just pressed) */
  const auto = TD_REPLY_RE.test(d) && (Date.now() - v.lastKey > 40);
  if(auto && v.replay) return;          /* answering replayed history = garbage */
  tdSend(v.sid, d, auto ? 'reply' : 'key');
}
function tdSend(sid, data, kind){
  kind = kind || 'key';
  const q = TD.q[sid] || (TD.q[sid] = { items:[], busy:false });
  const last = q.items[q.items.length - 1];
  if(last && last.kind === kind && !last.seq) last.data += data;
  else q.items.push({ data:data, kind:kind, seq:0 });
  if(!q.busy) tdFlush(sid);
}
function tdCall(p, ms){
  return Promise.race([p, new Promise(function(res){
    setTimeout(function(){ res('{"ok":false,"timeout":true}'); }, ms); })]);
}
async function tdFlush(sid){
  /* one write in flight per tab (bridge calls run on separate Python
     threads, firing blind reorders keys). TERMFIX: each batch has a seq;
     a lost/slow bridge reply times out and is RE-SENT with the same seq -
     Python skips a seq it already wrote, so nothing wedges and nothing
     runs twice. */
  const q = TD.q[sid];
  q.busy = true;
  let fails = 0;
  while(q.items.length){
    const it = q.items[0];
    if(!it.seq) it.seq = ++TD.seq;
    const v = TD.views[sid];
    let r = null;
    try{
      r = JSON.parse(await tdCall(tdApi().term_input(sid, it.data, it.kind,
        TD.viewId, it.seq, v ? v.term.rows : 0, v ? v.term.cols : 0), 4000));
    }catch(e){ r = null; }
    if(r && (r.ok || r.gone)){ q.items.shift(); fails = 0; continue; }
    if(++fails > 8){ q.items.shift(); fails = 0; continue; }   /* give up on this batch */
    await new Promise(function(res){ setTimeout(res, 150 * fails); });
  }
  q.busy = false;
}

async function tdPollLoop(){
  for(;;){
    try{
      const cur = Object.assign({ _ver:TD.ver }, TD.cursors);
      const r = JSON.parse(await tdApi().term_poll(JSON.stringify(cur), 20));
      for(const sid in r.out){
        const v = TD.views[sid], o = r.out[sid];
        if(v && o.d){
          if(v.backlog){                 /* history replay: never answer its queries */
            v.replay = true;
            v.term.write(o.d, function(){ v.replay = false; });
          } else v.term.write(o.d);
        }
        if(v) v.backlog = false;
        TD.cursors[sid] = o.c;
      }
      if(r.ver !== TD.ver) await tdSync();
    }catch(e){
      await new Promise(function(res){ setTimeout(res, 1000); });
    }
  }
}

function tdDrawTabs(){
  if(!TD.tabsEl) return;
  TD.tabsEl.innerHTML = TD.order.map(function(sid){
    const v = TD.views[sid]; if(!v) return '';
    const i = v.info;
    const dot = i.alive ? '' : (i.started ? ' off' : ' idle');
    return '<span class="td-tab' + (sid === TD.active ? ' on' : '') + '" data-sid="'
      + sid + '" title="' + tdEsc(v.title || i.title) + '"><i class="' + dot + '"></i>'
      + tdEsc(i.title) + '<b data-x="1" title="close tab (Ctrl+Shift+W)">&#10005;</b></span>';
  }).join('');
  [].forEach.call(TD.tabsEl.querySelectorAll('.td-tab'), function(el){
    el.addEventListener('mousedown', function(ev){
      const sid = el.getAttribute('data-sid');
      if(ev.button === 1 || ev.target.getAttribute('data-x')){
        ev.preventDefault(); tdClose(sid); return; }
      if(ev.button === 0){ ev.preventDefault(); tdShow(sid); }
    });
  });
}

function tdShow(sid){
  if(!sid || !TD.views[sid]) return;
  TD.active = sid;
  Object.keys(TD.views).forEach(function(id){
    TD.views[id].el.classList.toggle('on', id === sid);
  });
  tdDrawTabs();
  if(typeof TD.onShow === 'function') TD.onShow(sid);
  if(!TD.visible) return;
  const v = TD.views[sid];
  v.tries = 0;
  tdActivate(v);
  setTimeout(function(){ v.term.focus(); }, 0);
}
/* TERMFIX: spawn/size a tab only with a REAL fitted size. A hidden or
   not-yet-laid-out pane fits to junk (or xterm's 80x24 default); spawning
   or resizing ConPTY to that is what put input in the wrong spot. */
function tdActivate(v){
  if(!v || TD.active !== v.sid || !TD.visible) return;
  if(!tdFit(v)){
    if(v.tries++ < 40) setTimeout(function(){ tdActivate(v); }, 150);
    return;
  }
  tdApi().term_activate(v.sid, v.term.rows, v.term.cols, TD.viewId, document.hasFocus());
}
function tdGoodDims(v){
  if(!v.el.offsetParent || v.el.clientHeight < 20 || v.el.clientWidth < 60) return null;
  let d = null;
  try{ d = v.fit.proposeDimensions(); }catch(e){}
  if(!d || !isFinite(d.rows) || !isFinite(d.cols)) return null;
  if(d.rows < TD_MIN_ROWS || d.cols < TD_MIN_COLS) return null;
  return d;
}
function tdPushSize(v){
  const r = v.term.rows, c = v.term.cols;
  if(r < TD_MIN_ROWS || c < TD_MIN_COLS) return;
  if(r === v.rows && c === v.cols) return;
  v.rows = r; v.cols = c;
  try{ tdApi().term_set_size(v.sid, r, c, TD.viewId, document.hasFocus()); }catch(e){}
}
function tdFit(v){
  if(!v || !TD.visible || !v.el.classList.contains('on')) return false;
  if(!tdGoodDims(v)) return false;
  try{ v.fit.fit(); }catch(e){ return false; }
  tdPushSize(v);
  return true;
}
let _tdFitT = null;
function tdFitSoon(){
  clearTimeout(_tdFitT);
  _tdFitT = setTimeout(function(){ tdFit(TD.views[TD.active]); }, 60);
}
function tdSetVisible(on){
  TD.visible = !!on;
  if(on && TD.active) tdShow(TD.active);
}
function tdCycle(dir){
  if(!TD.order.length) return;
  const i = TD.order.indexOf(TD.active);
  tdShow(TD.order[(i + dir + TD.order.length) % TD.order.length]);
}
function tdFont(d){
  TD.fontSize = d === 0 ? 12 : Math.max(8, Math.min(28, TD.fontSize + d));
  Object.values(TD.views).forEach(function(v){ v.term.options.fontSize = TD.fontSize; });
  tdFit(TD.views[TD.active]);
  Object.values(TD.views).forEach(function(v){ v.rows = 0; });
  try{ tdApi().term_save_prefs(JSON.stringify({ fontSize:TD.fontSize })); }catch(e){}
}
async function tdNew(profile){
  const m = document.getElementById('td-menu'); if(m) m.hidden = true;
  const v = TD.views[TD.active];
  const r = JSON.parse(await tdApi().term_new(profile,
    v ? v.term.rows : 0, v ? v.term.cols : 0, TD.viewId));
  await tdSync();
  if(r.sid) tdShow(r.sid);
}
async function tdClose(sid){
  const i = TD.order.indexOf(sid);
  const next = TD.order[i + 1] || TD.order[i - 1] || null;
  await tdApi().term_close(sid);
  if(TD.active === sid) TD.active = next;
  await tdSync();
}
/* dock height: drag the grip above the dock, double-click toggles tall/short.
   Remembered in term_prefs.json (pywebview runs private: no localStorage). */
function dockGripInit(){
  const g = document.getElementById('dock-grip'), d = document.getElementById('dock');
  if(!g || !d) return;
  let sy = 0, sh = 0, on = false;
  const apply = function(h){
    const max = Math.max(140, d.parentElement.clientHeight - 90);
    h = Math.round(Math.max(110, Math.min(max, h)));
    d.style.flexBasis = h + 'px';
    return h;
  };
  const save = function(h){
    try{ tdApi().term_save_prefs(JSON.stringify({ dockHeight:h })); }catch(e){} };
  g.addEventListener('mousedown', function(ev){
    on = true; sy = ev.clientY; sh = d.getBoundingClientRect().height;
    g.classList.add('drag'); ev.preventDefault(); });
  document.addEventListener('mousemove', function(ev){
    if(on) apply(sh - (ev.clientY - sy)); });
  document.addEventListener('mouseup', function(){
    if(!on) return;
    on = false; g.classList.remove('drag');
    save(Math.round(d.getBoundingClientRect().height)); });
  g.addEventListener('dblclick', function(){
    const h = d.getBoundingClientRect().height;
    const tall = Math.round(d.parentElement.clientHeight * 0.62);
    save(apply(h < tall - 20 ? tall : 210)); });
  TD.applyDockHeight = function(h){ if(h) apply(h); };
}
function tdMenu(ev){
  const m = document.getElementById('td-menu');
  if(!m) return;
  m.innerHTML = Object.keys(TD.profiles).map(function(p){
    return '<div onmousedown="tdNew(&quot;' + p + '&quot;)">&#9679; '
      + tdEsc(TD.profiles[p]) + '</div>';
  }).join('');
  m.hidden = !m.hidden;
  ev.stopPropagation();
}
"""
