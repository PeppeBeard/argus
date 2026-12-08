"""PROTOTYPE composer for ARCHITECTURE v2 — TILE BOARD + LAYOUT ENGINE + DOCK.

Full-modular board: blank canvas, ATTACH/DETACH tiles, drag order, layout
uniforms (HYBRID/CARDS/ROWS), real WOL. TERMINAL+CONSOLE dock pinned at the
bottom — always present, never a tile, TERM | CONSOLE tabs, live pwsh via
ConPTY tabs rendered by vendored xterm.js (term_dock.py: local pwsh,
TorrentPi + NAS ssh, copy/paste, resize, scrollback, popout).

Launch: launch-prototype.vbs (double-click) or run_prototype.py
"""
import json
import subprocess
import socket
import threading
import time
from collections import deque
from pathlib import Path

import webview

HERE = Path(__file__).parent          # ...\Arguspp\lanes
LANES_DIR = HERE
import sys as _s0
if str(HERE) not in _s0.path:
    _s0.path.insert(0, str(HERE))
import argus_config as _cfg                                   # noqa: E402
_cfg.ensure_dirs()
STATE_FILE = _cfg.STATE_DIR / "board_state.json"
BOARD_LOGFILE = _cfg.LOG_DIR / "board-console.log"

DEFAULT_ADDED = ["katana", "nas"]
LAYOUTS = ("hybrid", "cards", "rows")

_MODULE_FILES = {}   # lane_id -> filename (for the hot-reload watcher)
_PINNED_FILES = {}   # pinned_id -> filename (hot-reload, pinned modules)
PINNED = {}          # pinned_id -> module (rendered in their own slot)
PINNED_MODULES = ("lumo",)   # filenames minus _lane.py
_WIN = None          # live window handle (set in main)

WOL_PORT = 9
LAN_BROADCAST = _cfg.get("lan_broadcast", "255.255.255.255")


# --------------------------------------------------------------- journal ----
BOARD_LOG = deque(maxlen=5000)   # (seq, line) - this session, CONSOLE + SAVE LOG
BOARD_LOCK = threading.Lock()
BOARD_SEQ = [0]                  # monotonic line counter = console cursor
BOOT_TS = time.time()


def blog(msg):
    """Append timestamped line(s) to the console journal (ring + disk).
    Sequence-numbered so the CONSOLE tab never stalls when the ring wraps."""
    stamp = time.strftime("[%H:%M:%S] ")
    lines = [stamp + l for l in str(msg).rstrip("\n").split("\n")]
    with BOARD_LOCK:
        for line in lines:
            BOARD_SEQ[0] += 1
            BOARD_LOG.append((BOARD_SEQ[0], line))
    try:
        BOARD_LOGFILE.parent.mkdir(parents=True, exist_ok=True)
        with open(BOARD_LOGFILE, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception:
        pass


def _cmd_tag(cmd):
    """Loggable name for a lane_cmd: just the op/action of a dict or JSON
    cmd, else the first 60 chars on one line. Never the payload."""
    obj = cmd
    if isinstance(cmd, str) and cmd.lstrip().startswith("{"):
        try:
            obj = json.loads(cmd)
        except Exception:
            obj = None
    if isinstance(obj, dict):
        op = obj.get("op") or obj.get("action") or obj.get("cmd")
        return str(op)[:40] if op else "<cmd>"
    if obj is None:
        return "<cmd>"
    return str(cmd).replace("\n", " ")[:60]


class _JournalStream:
    """stdout/stderr -> journal. pythonw has NO console: before this, every
    print() in the board (lane attach, WOL, collect failures, pywebview
    errors, tracebacks) vanished. Installed by main() only, so gate runs
    and test scripts never write into the real journal."""

    def __init__(self, tag, orig):
        self.tag, self.orig, self.buf = tag, orig, ""

    def write(self, s):
        if self.orig is not None:
            try:
                self.orig.write(s)
            except Exception:
                pass
        self.buf += str(s)
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            if line.strip():
                blog(f"{self.tag} {line.rstrip()}")
        return len(s)

    def flush(self):
        pass


def _install_journal_capture():
    import sys
    import traceback
    sys.stdout = _JournalStream("[out]", sys.stdout)
    sys.stderr = _JournalStream("[ERR]", sys.stderr)

    def _thread_hook(a):
        tb = "".join(traceback.format_exception(
            a.exc_type, a.exc_value, a.exc_traceback))
        name = a.thread.name if a.thread else "?"
        blog(f"ERROR: thread '{name}' died:\n{tb}")
    threading.excepthook = _thread_hook

    def _main_hook(t, v, tb):
        blog("ERROR: uncaught:\n" + "".join(
            traceback.format_exception(t, v, tb)))
    sys.excepthook = _main_hook


# ----------------------------------------------------------------- ConPTY ---
# Terminal backend + xterm.js front end live in term_dock.py (multi-tab
# ConPTY, long-poll output, clipboard). The host only wires it in.
import sys as _sys                                           # noqa: E402
if str(HERE) not in _sys.path:
    _sys.path.insert(0, str(HERE))
import term_dock                                             # noqa: E402
import lock_screen      # boot animation + login lock          # noqa: E402
import lumo_uplink      # rail uplink: board -> Lumo / local AI # noqa: E402
import board_resize     # drag-to-resize tiles / rail (+ reset)  # noqa: E402
import board_reboot     # header REBOOT BOARD (via boot task)     # noqa: E402
import pocket           # POCKET: optional phone view, off until set up # noqa: E402
import fleet            # ADD + chooser: machines + user lanes      # noqa: E402
import argus_taskbar    # taskbar eye: AUMID + window icon + relaunch # noqa: E402


# -------------------------------------------------------------------- WOL ---
def wol_send(mac):
    """Classic magic packet: 6x FF + 16x MAC, UDP broadcast."""
    mac = "".join(c for c in mac if c in "0123456789abcdefABCDEF")
    if len(mac) != 12:
        return False, "bad MAC"
    pkt = bytes.fromhex("FF" * 6 + mac * 16)
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        s.sendto(pkt, (LAN_BROADCAST, WOL_PORT))
        s.close()
        return True, "magic packet sent"
    except Exception as e:
        return False, str(e)


def tcp_alive(ip, port=22, timeout=0.6):
    try:
        s = socket.create_connection((ip, port), timeout=timeout)
        s.close()
        return True
    except Exception:
        return False


# ---------------------------------------------------------------- manifest --
def load_installed():
    """Import every ENABLED lane module in the registry (the install pool)."""
    import importlib.util
    manifest_mod = importlib.util.spec_from_file_location(
        "manifest", LANES_DIR / "manifest.py")
    mm = importlib.util.module_from_spec(manifest_mod)
    manifest_mod.loader.exec_module(mm)

    lanes = {}
    for name in mm.LANES:
        if not getattr(mm, "ENABLE_" + name.upper(), True):
            print(f"[manifest] lane '{name}' disabled, skipping")
            continue
        lane_file = LANES_DIR / f"{name}_lane.py"
        if not lane_file.exists():
            print(f"[manifest] registry lists '{name}' but module missing")
            continue
        spec = importlib.util.spec_from_file_location(name + "_lane", lane_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for attr in ("LANE_ID", "TITLE", "RENDER_FN", "BODY_HTML",
                     "RENDER_JS", "CSS", "collect"):
            if not hasattr(mod, attr):
                raise SystemExit(f"lane '{name}' missing required attr {attr}")
        lanes[mod.LANE_ID] = mod
        _MODULE_FILES[mod.LANE_ID] = f"{name}_lane.py"
        print(f"[manifest] installed lane: {mod.LANE_ID} ({mod.TITLE})")
    # PINNED lane modules: loaded outside the manifest pool (never in
    # the ADD+ picker, rendered in their own slot by compose()).
    for name in PINNED_MODULES:
        lane_file = LANES_DIR / f"{name}_lane.py"
        if not lane_file.exists():
            print(f"[manifest] pinned module '{name}' missing, skipping")
            continue
        spec = importlib.util.spec_from_file_location(name + "_lane", lane_file)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for attr in ("LANE_ID", "TITLE", "RENDER_FN", "BODY_HTML",
                     "RENDER_JS", "CSS", "collect"):
            if not hasattr(mod, attr):
                raise SystemExit(f"pinned '{name}' missing required attr {attr}")
        if not getattr(mod, "PINNED", False):
            raise SystemExit(f"pinned '{name}' must set PINNED=True")
        PINNED[mod.LANE_ID] = mod
        _PINNED_FILES[mod.LANE_ID] = f"{name}_lane.py"
        print(f"[manifest] installed pinned lane: {mod.LANE_ID} ({mod.TITLE})")
    return lanes


def verify_contracts(installed):
    producers = {"host"}
    for lane in installed.values():
        for k in getattr(lane, "COLLECT_KEYS", []):
            assert "." not in k, f"lane {lane.LANE_ID}: bad key {k!r}"
            producers.add(k)
    orphans = [f"{l.LANE_ID} consumes '{k}' — no producer"
               for l in installed.values()
               for k in getattr(l, "CONSUME_KEYS", [])
               if k not in producers]
    if orphans:
        raise SystemExit("CONTRACT FAILURE:\n  " + "\n  ".join(orphans))
    print("[contracts] all consume-keys satisfied")


# ------------------------------------------------------------------- state ---
def _read_state():
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def load_state(installed):
    st = _read_state()
    added = [x for x in st.get("added", []) if x in installed]
    if not added and not STATE_FILE.exists():
        added = list(DEFAULT_ADDED)
    return added


def load_layout():
    lay = _read_state().get("layout", "hybrid")
    return lay if lay in LAYOUTS else "hybrid"


def save_state(added, layout=None):
    st = _read_state()
    st["added"] = added
    if layout is not None:
        st["layout"] = layout
    STATE_FILE.write_text(json.dumps(st), encoding="utf-8")


# ------------------------------------------------------------------ compose --
HOST_CSS = """
:root { --red:#FF003C; --pink:#FF2A6D; --yellow:#FCEE0C; --purple:#9D00FF;
        --bg:#050608; --panel:rgba(8,10,16,.62);
        --border:rgba(255,0,60,.35); --text:#F0CDD3; --dim:#7A7A8C; }
html, body { height:100%; }
body { background:var(--bg); color:var(--text); font-family:Consolas,monospace;
       font-size:12px; margin:0; overflow:hidden;
       display:flex; flex-direction:column; }
#v2main { display:flex; flex:1 1 auto; min-height:0; }
#v2left { display:flex; flex-direction:column; flex:1 1 auto; min-width:0; }
::-webkit-scrollbar { width:8px; height:8px; }
::-webkit-scrollbar-track { background:rgba(255,0,60,.05);
                           border-left:1px solid rgba(255,0,60,.15); }
::-webkit-scrollbar-thumb { background:rgba(255,42,109,.45);
                           border-radius:1px; box-shadow:0 0 5px rgba(255,42,109,.5); }
::-webkit-scrollbar-thumb:hover { background:var(--red);
                                 box-shadow:0 0 8px var(--red); }
::-webkit-scrollbar-corner { background:rgba(255,0,60,.05); }
#v2hdr { position:relative; z-index:500; flex:0 0 30px; padding:7px 12px 6px;
         background:linear-gradient(90deg,rgba(5,6,8,.70),rgba(8,10,16,.60));
         border-bottom:1px solid var(--border); font-size:10px; color:var(--dim);
         display:flex; align-items:center; justify-content:space-between; }
/* ==== ADD+ picker dropdown (anchored under the header button) ==== */
#v2picker { position:absolute; top:calc(100% + 6px); right:10px; min-width:280px;
            max-width:340px; background:rgba(8,10,16,.92); backdrop-filter:blur(14px);
            border:1px solid var(--border); border-left:3px solid var(--red);
            border-radius:2px; box-shadow:0 8px 32px rgba(0,0,0,.55),
                         0 0 18px rgba(255,0,60,.15); z-index:200;
            padding:6px; }
#v2picker[hidden] { display:none; }
#v2picker .pk-row { display:flex; align-items:center; justify-content:space-between;
            gap:10px; padding:6px 8px; border-bottom:1px solid rgba(255,0,60,.12); }
#v2picker .pk-row:last-child { border-bottom:none; }
#v2picker .pk-t { color:#F0CDD3; font-size:11px; letter-spacing:1px; }
#v2picker button { background:none; border:1px solid rgba(255,42,109,.45);
            color:var(--pink); font-family:inherit; font-size:10px;
            letter-spacing:1px; padding:3px 10px; cursor:pointer; border-radius:1px; }
#v2picker button:hover { background:rgba(255,42,109,.15);
            box-shadow:0 0 8px rgba(255,42,109,.4); color:#fff; }

#v2hdr .hl { color:var(--red); font-size:12px; letter-spacing:2px;
             font-weight:bold; }
#v2hdr .hbtns { display:flex; gap:6px; }
@keyframes v2flick { 0%,93%,97%,100%{opacity:1;} 95%{opacity:.55;} }
.hbtn { background:rgba(255,0,60,.08); color:var(--red); cursor:pointer;
        border:1px solid var(--border); font-family:inherit; font-size:10px;
        letter-spacing:1px; padding:3px 12px; border-radius:2px; }
.hbtn:hover { background:rgba(255,0,60,.25); box-shadow:0 0 8px rgba(255,0,60,.35); }
#v2canvas { flex:1 1 auto; min-height:0; overflow-y:auto;
            display:grid; grid-template-columns:repeat(auto-fill,minmax(320px,1fr));
            grid-auto-rows:minmax(220px,1fr); gap:6px; padding:8px;
            align-content:start; }
#v2canvas.empty { display:flex; align-items:center; justify-content:center; }
#v2empty { color:var(--dim); letter-spacing:1px; font-size:11px; }
#v2empty b { color:rgba(255,0,60,.55); display:block; font-size:12px;
             letter-spacing:2px; margin-bottom:6px; }
#v2empty i { width:4px; height:4px; border-radius:50%; background:var(--red);
             box-shadow:0 0 5px var(--red); display:inline-block; margin-left:4px;
             animation:v2think 1.2s infinite; }
@keyframes v2think { 0%,60%,100%{opacity:.15;} 30%{opacity:1;} }
.tile { border:1px solid var(--border); border-left:3px solid var(--red);
        border-radius:2px; background:var(--panel);
        display:flex; flex-direction:column; min-height:0; overflow:hidden; }
.tile-head { flex:0 0 auto; display:flex; align-items:center;
             justify-content:space-between; padding:4px 8px;
             border-bottom:1px solid rgba(255,0,60,.18); font-size:11px; }
.tile-title { color:var(--red); font-weight:bold; letter-spacing:1px;
              animation:v2flick 9s infinite; }
.tile-x { background:none; border:none; color:var(--dim); cursor:pointer;
          font-size:9px; letter-spacing:1px; padding:2px 4px;
          font-family:inherit; opacity:.5; }
.tile-x:hover { color:var(--red); opacity:1; text-shadow:0 0 6px var(--red); }
.tile-body { flex:1 1 auto; overflow-y:auto; min-height:0; padding:6px 8px; }
.tile-start { margin:6px 0; text-align:center; }
.tile-start button { background:rgba(255,0,60,.08); color:var(--red); cursor:pointer;
        border:1px solid var(--border); font-family:inherit; font-size:10px;
        letter-spacing:1px; padding:4px 14px; border-radius:2px; }
.tile-start button:hover { background:rgba(255,0,60,.25);
        box-shadow:0 0 8px rgba(255,0,60,.35); }
.tile-start button.waking { color:var(--yellow); border-color:var(--yellow);
        animation:v2think 1.2s infinite; cursor:wait; }
.tile-start button.alive { color:var(--pink); border-color:var(--pink); }
.tile-pwr { display:flex; gap:6px; margin:2px 0 2px; }
.wol-na { border:1px dashed rgba(157,0,255,.4); color:rgba(157,0,255,.75);
        background:rgba(157,0,255,.07); font-size:9px; letter-spacing:1px;
        padding:3px 8px; margin:2px 0; display:inline-block; }
.tile-ctrl { display:flex; align-items:center; justify-content:space-between;
        gap:8px; border:1px solid var(--border); background:rgba(255,0,60,.05);
        padding:4px 8px; border-radius:2px; margin:6px 0; }
.tile-ctrl .wol-na { margin:0; }
.ctrl-online { color:var(--pink); font-size:10px; letter-spacing:1px;
        text-shadow:0 0 6px rgba(255,42,109,.6); }
.tile-pwr button, .tile-ctrl button.pwb { background:none; border:1px solid rgba(240,205,211,.35);
        color:var(--dim); font-family:inherit; font-size:9px;
        letter-spacing:1px; padding:2px 10px; cursor:pointer; border-radius:1px; }
.tile-pwr button, .tile-ctrl button.pwb:hover { color:#F0CDD3; border-color:#F0CDD3;
        box-shadow:0 0 6px rgba(240,205,211,.3); }
.tile-pwr button, .tile-ctrl button.pwb.confirm { color:var(--yellow); border-color:var(--yellow);
        box-shadow:0 0 8px rgba(252,238,12,.35); }
.tile-pwr button, .tile-ctrl button.pwb.err { color:var(--purple); border-color:var(--purple);
        box-shadow:0 0 8px rgba(157,0,255,.4); cursor:not-allowed; }
.tile-pwr button, .tile-ctrl button.pwb.busy { color:var(--pink); border-color:var(--pink);
        animation:v2think 1.2s infinite; cursor:wait; }
.tile-start button.alive-celeb { color:var(--pink); border-color:var(--pink);
        animation:suCelib 1.8s ease-out 1 forwards; }
@keyframes suCelib {
  0%   { box-shadow:0 0 0 rgba(255,42,109,0); transform:scale(1); }
  25%  { box-shadow:0 0 22px rgba(255,42,109,.85); transform:scale(1.06); }
  60%  { box-shadow:0 0 12px rgba(255,42,109,.5); transform:scale(1.02); }
  100% { box-shadow:0 0 8px rgba(255,42,109,.4); transform:scale(1); } }
.tile-start button.failed { color:var(--purple); border-color:var(--purple); }
#v2canvas.dragging { cursor:grabbing; }
.tile.drag-src { opacity:.35; }
.tile.drag-over { outline:1px dashed var(--red); outline-offset:-1px;
                  box-shadow:0 0 12px rgba(255,0,60,.3) inset; }
.tile-grab { cursor:grab; }
#v2foot { flex:0 0 16px; text-align:right; padding:0 10px 4px;
          color:var(--dim); font-size:9px; letter-spacing:1px; }

/* ==== LAYOUT ENGINE — shared uniforms ==== */
.hero-row { display:flex; gap:6px; margin-bottom:4px; }
.hero { flex:1; border:1px solid rgba(255,0,60,.25); border-radius:2px;
        background:rgba(255,0,60,.04); padding:8px 8px 7px 8px;
        text-align:center; }
.hero .num { color:var(--pink); font-size:20px; font-weight:bold; line-height:1;
             text-shadow:0 0 10px rgba(255,42,109,.55); }
.hero .num small { font-size:9px; color:var(--dim); font-weight:normal; }
.hero .lab { color:var(--dim); font-size:8px; letter-spacing:1px; margin-top:3px; }
.hero.alert .num { color:var(--red); text-shadow:0 0 12px var(--red); }
.hero.alert { border-color:var(--red);
              box-shadow:0 0 10px rgba(255,0,60,.25) inset; }
.grp { color:var(--red); font-size:9px; letter-spacing:1px;
      margin:9px 0 4px 0; border-bottom:1px solid rgba(255,0,60,.15);
      padding-bottom:2px; }
.grid { display:grid; grid-template-columns:1fr 1fr; gap:5px; }
.card { border:1px solid rgba(255,0,60,.22); border-radius:2px;
        background:rgba(255,255,255,.02); padding:4px 7px 5px 7px; }
.lab { color:var(--dim); font-size:9px; letter-spacing:1px; }
.val { color:var(--text); font-size:11px; }
.ok { color:var(--pink); }
.bar { height:5px; background:rgba(255,0,60,.07); border-radius:1px;
       margin-top:4px; overflow:hidden; }
.bar i { display:block; height:100%;
  background:repeating-linear-gradient(90deg,var(--pink) 0 5px,rgba(255,42,109,.45) 5px 7px);
  box-shadow:0 0 6px rgba(255,42,109,.5); }
.bar.hot i { background:repeating-linear-gradient(90deg,var(--red) 0 5px,rgba(255,0,60,.5) 5px 7px);
  box-shadow:0 0 8px var(--red); }
.rows .rrow { display:flex; align-items:center; padding:2px 0;
              border-bottom:1px solid rgba(255,0,60,.08); font-size:11px; }
.rows .rrow:last-child { border-bottom:none; }
.rows .rlab { color:var(--dim); width:40%; font-size:10px; letter-spacing:1px; }
.rows .rval { width:30%; color:var(--text); }
.rows .rbar { flex:1; height:6px; background:rgba(255,0,60,.07);
              border-radius:1px; overflow:hidden; margin-left:8px; }
.rows .rbar i { display:block; height:100%; background:var(--pink);
                box-shadow:0 0 6px rgba(255,42,109,.6); }
.rows .rbar.hot i { background:var(--red); box-shadow:0 0 8px var(--red); }

/* ==== NET GRAPH — pure-canvas multi-line trend (user sketch style) ==== */
.netgraph { border:1px solid rgba(255,0,60,.22); border-radius:2px;
            background:rgba(255,0,60,.03); margin:8px 0 4px 0; padding:5px 8px 6px 8px; }
.netgraph .ng-head { display:flex; align-items:baseline; gap:8px; margin-bottom:3px; }
.netgraph .ng-title { color:var(--red); font-size:9px; letter-spacing:1px; }
.netgraph .ng-leg { color:var(--dim); font-size:8px; letter-spacing:1px; }
.netgraph .ng-leg i { display:inline-block; width:10px; height:0;
                      border-top:2px solid var(--pink); margin-right:3px;
                      vertical-align:middle; }
.netgraph .ng-leg i.dot { border-top:2px dotted var(--red); }
.netgraph .ng-leg b { color:var(--pink); font-weight:normal; font-size:9px;
                      margin-left:2px; }
.netgraph canvas { width:100%; height:64px; display:block; }

/* ==== TERMINAL+CONSOLE DOCK — always pinned, never a tile ==== */
#dock { flex:0 0 210px; margin:0 8px 4px 8px;
        border:1px solid var(--border); border-left:3px solid var(--red);
        border-radius:2px; background:rgba(5,6,8,.85);
        display:flex; flex-direction:column; min-height:0; overflow:hidden; }
#dock-head { flex:0 0 auto; display:flex; align-items:center;
             padding:4px 8px; gap:4px;
             border-bottom:1px solid rgba(255,0,60,.18); }
#dock-title { color:var(--red); font-size:11px; font-weight:bold;
              letter-spacing:1px; margin-right:8px;
              animation:v2flick 9s infinite; }
.dtab { background:none; border:1px solid transparent; color:var(--dim);
        font-family:inherit; font-size:10px; letter-spacing:1px;
        padding:2px 10px; cursor:pointer; border-radius:1px; }
.dtab.on { color:var(--red); border-color:var(--border);
           background:rgba(255,0,60,.10); }
.dtab:hover:not(.on) { color:var(--text); }
#dock-body { flex:1 1 auto; min-height:0; overflow-y:auto; padding:6px 8px;
             font-size:11px; line-height:1.35; white-space:pre-wrap;
             word-break:break-all; }
#dock.out { white-space:pre-wrap; }
#dock-input-row { flex:0 0 auto; display:flex; align-items:center;
                  padding:3px 8px 5px; border-top:1px solid rgba(255,0,60,.15); }

#dock-prompt { color:var(--pink); margin-right:6px; font-size:11px; }
#dock-input { flex:1; background:rgba(255,0,60,.05);
              border:1px solid rgba(255,0,60,.25); border-radius:1px;
              color:var(--text); font-family:inherit; font-size:11px;
              padding:3px 6px; outline:none; caret-color:var(--red); }
#dock-input:focus { border-color:var(--red);
                    box-shadow:0 0 8px rgba(255,0,60,.25); }
.conline { color:var(--dim); }
.conline.hl { color:var(--pink); }
.conline.err { color:#FF003C; font-weight:bold; }
.conline.warn { color:#FCEE0C; }

/* ==== FROSTED GLASS PASS — internal acrylic over layered glow ==== */
body { background:
  radial-gradient(ellipse 90% 55% at 18% -8%, rgba(255,0,60,.10), transparent 55%),
  radial-gradient(ellipse 70% 45% at 88% 108%, rgba(255,42,109,.08), transparent 50%),
  radial-gradient(ellipse 50% 35% at 55% 45%, rgba(157,0,255,.04), transparent 60%),
  linear-gradient(160deg, #050608 0%, #08070c 55%, #050608 100%);
  background-attachment: fixed; }
#v2hdr { background:rgba(5,6,8,.45); backdrop-filter:blur(18px) saturate(1.3); }
.tile { background:rgba(8,10,16,.42);
        backdrop-filter:blur(18px) saturate(1.2);
        box-shadow:inset 0 1px 0 rgba(255,255,255,.05),
                   0 4px 24px rgba(0,0,0,.45); }
/* 0.1.1: no backdrop-filter on anything INSIDE a tile. The tile already
   blurs; dozens of nested blur layers (cards are near-opaque since the dark
   cards change anyway) were re-made every 2s poll = whole-window flicker. */
.tile-head { background:rgba(5,6,8,.35); }
#dock { background:rgba(5,6,8,.55); backdrop-filter:blur(20px) saturate(1.25); }
#lumo-rail { background:rgba(8,10,16,.38); backdrop-filter:blur(20px) saturate(1.25); }
#rail-head, #dock-head { background:rgba(5,6,8,.30); backdrop-filter:blur(6px); }
.hero { background:rgba(255,0,60,.05);
        box-shadow:inset 0 1px 0 rgba(255,255,255,.04); }
.card { background:rgba(255,255,255,.035); }
.netgraph { background:rgba(255,0,60,.04); }
.jobbox { background:rgba(255,255,255,.03); }
#v2canvas::-webkit-scrollbar-thumb, #rail-body::-webkit-scrollbar-thumb,
#dock-body::-webkit-scrollbar-thumb {
  box-shadow:0 0 8px rgba(255,42,109,.65); }

/* ==== ACRYLIC TINT PASS - page must be see-through ==== */
html { background:transparent !important; }
body { background:
  radial-gradient(ellipse 90% 55% at 18% -8%, rgba(255,0,60,.16), transparent 55%),
  radial-gradient(ellipse 70% 45% at 88% 108%, rgba(255,42,109,.12), transparent 50%),
  linear-gradient(160deg, rgba(5,6,8,.38) 0%, rgba(14,4,10,.46) 100%) !important;
  background-attachment:fixed; }
#v2hdr { background:rgba(5,6,8,.30) !important; backdrop-filter:none !important; }
.tile  { background:rgba(8,10,16,.34) !important; backdrop-filter:none !important; }
#dock  { background:rgba(5,6,8,.50) !important; backdrop-filter:none !important; }
#lumo-rail { background:rgba(8,10,16,.34) !important; backdrop-filter:none !important; }
.card, .hero, .netgraph, .jobbox { backdrop-filter:none !important; }
"""

HOST_BODY = """
<div id="v2hdr">
  <span class="hl">&#9679; ARGUS <span id="v2ver" style="color:var(--dim)">__ARGUS_VERSION__</span></span>
  <span class="hbtns">
    <button id="v2lay" class="hbtn" onclick="cycleLayout()">LAYOUT: HYBRID</button>
    <button id="v2add" class="hbtn" onclick="togglePicker()">ADD +</button>
  </span>
  <div id="v2picker" hidden></div>
</div>
<div id="v2main">
  <div id="v2left">
    <div id="v2canvas"></div>
    <div id="dock-grip" title="drag to resize the terminal (double-click: tall / short)"></div>
    <div id="dock">
      <div id="dock-head">
        <span id="dock-title" onclick="dockTab('term')" style="cursor:pointer">&#9679; TERMINAL</span>
        """ + term_dock.DOCK_TABS_HTML + """
        <button class="dtab" id="tab-console" onclick="dockTab('console')">CONSOLE</button>
        <button class="dtab" id="tab-savelog" onclick="saveLog()" style="margin-left:auto"
                title="save the full console debug log to the Argus logs folder">SAVE LOG</button>
        <button class="dtab" id="tab-pop" onclick="termPopout()">POP OUT</button>
      </div>
      """ + term_dock.DOCK_HOST_HTML + """
      <div id="dock-body" class="out" style="display:none"></div>
    </div>
  </div>
  <!-- pin:lumo -->
</div>
<div id="v2foot">ARCH_v2 TILE_BOARD + DOCK + RAIL</div>
"""
HOST_JS = r"""
window.__errs=[];
window.onerror=function(m,s,l,c){window.__errs.push(m+' @'+l+':'+c);return false;};
let TILES={}, ADDED=[], AVAIL=[], WAKES={}, DRAGID=null, LAYOUT='hybrid';
/* text AND attribute safe: every lane uses this for remote data */
function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }

/* ==== LAYOUT ENGINE ==== */
function heroHtml(h){
  return '<div class="hero'+(h.alert?' alert':'')+'"><div class="num">'
    + h.num + (h.unit?'<small>'+h.unit+'</small>':'')
    + '</div><div class="lab">'+h.lab+'</div></div>';
}
function cardHtml(c){
  /* c.attrs (optional): raw data-* attrs for lane features like right-click
     identity menus. No attrs -> renders exactly as before. (stock lane 2026-12-04) */
  return '<div class="card"' + (c.attrs || '') + '><div class="lab">'+c.lab+'</div><div class="val">'
    + c.val + '</div>'
    + (c.pct!=null ? '<div class="bar'+(c.hot?' hot':'')+'"><i style="width:'
       + Math.max(0,Math.min(100,c.pct)) + '%"></i></div>' : '')
    + '</div>';
}
function rowHtml(c){
  /* c.attrs (optional): same data-* passthrough as cardHtml. (2026-12-04) */
  return '<div class="rrow"' + (c.attrs || '') + '><span class="rlab">'+c.lab+'</span>'
    + '<span class="rval">'+c.val+'</span>'
    + (c.pct!=null ? '<span class="rbar'+(c.hot?' hot':'')+'"><i style="width:'
       + Math.max(0,Math.min(100,c.pct)) + '%"></i></span>' : '')
    + '</div>';
}
/* ==== LANE BODY PATCHER (0.1.1) ====
   Lanes used to do el.innerHTML = <whole body> every 2s poll: every card,
   hero and the net-graph <canvas> was thrown away and rebuilt, so the GPU
   re-composited the whole (transparent) window each poll = the flicker.
   laneSetHtml() diffs the new markup against the live DOM and only touches
   the text/attributes that changed. Elements (and the canvas) survive. */
function lshSame(a, b){ return a.nodeType === b.nodeType && a.nodeName === b.nodeName; }
function lshNode(a, b){
  if(a.nodeType === 3 || a.nodeType === 8){
    if(a.nodeValue !== b.nodeValue) a.nodeValue = b.nodeValue;
    return;
  }
  if(a.nodeType !== 1) return;
  if(a.nodeName === 'CANVAS') return;   /* drawNetGraph owns its size + pixels */
  const aa = a.attributes, ba = b.attributes;
  for(let i = aa.length - 1; i >= 0; i--){
    const n = aa[i].name; if(!b.hasAttribute(n)) a.removeAttribute(n);
  }
  for(let i = 0; i < ba.length; i++){
    const n = ba[i].name, v = ba[i].value;
    if(a.getAttribute(n) !== v) a.setAttribute(n, v);
  }
  lshKids(a, b);
}
function lshKids(a, b){
  const nb = Array.from(b.childNodes);
  for(let i = 0; i < nb.length; i++){
    const x = a.childNodes[i], y = nb[i];
    if(!x) a.appendChild(y);
    else if(lshSame(x, y)) lshNode(x, y);
    else a.replaceChild(y, x);
  }
  while(a.childNodes.length > nb.length) a.removeChild(a.lastChild);
}
function laneSetHtml(el, html){
  if(!el) return;
  try{
    const t = document.createElement('template');
    t.innerHTML = html;
    lshKids(el, t.content);
  }catch(e){ el.innerHTML = html; }   /* never leave a tile blank */
}
function laneBodyHtml(spec){
  window.__lastSpec = spec;
  let h = spec.pre || '';
  if(LAYOUT==='hybrid' && spec.heroes && spec.heroes.length){
    h += '<div class="hero-row">' + spec.heroes.map(heroHtml).join('') + '</div>';
  }
  if(LAYOUT==='cards' && spec.heroes && spec.heroes.length){
    h += '<div class="grp">CORE</div><div class="grid">'
      + spec.heroes.map(function(x){
          return '<div class="card"><div class="lab">'+x.lab+'</div>'
            + '<div class="val">'+x.num+(x.unit?' '+x.unit:'')+'</div></div>';
        }).join('') + '</div>';
  }
  for(const g of spec.groups || []){
    h += '<div class="grp">'+g.t+'</div>';
    if(LAYOUT==='rows'){
      h += '<div class="rows">' + g.cards.map(rowHtml).join('') + '</div>';
    } else {
      h += '<div class="grid">' + g.cards.map(cardHtml).join('') + '</div>';
    }
  }
  h += netGraphHtml(spec.graph);
  return h;
}

/* ==== NET GRAPH — pure-canvas multi-line trend (user sketch style) ==== */
const NG_HIST = {};   /* laneId -> {seriesName -> [values]} */
function ngHist(laneId){
  if(!NG_HIST[laneId]) NG_HIST[laneId] = {};
  return NG_HIST[laneId];
}
function ngPush(laneId, graph){
  if(!graph) return;
  const h = ngHist(laneId);
  for(const s of graph.series){
    if(!h[s.name]) h[s.name] = [];
    h[s.name].push(Number(s.data) || 0);
    if(h[s.name].length > 60) h[s.name].shift();
  }
}
function ngFmt(bps){
  if(bps==null) return '--';
  if(bps<1) return '0';
  const u=['B/s','KB/s','MB/s','GB/s'];
  let i=0, v=bps;
  while(v>=1024 && i<3){ v/=1024; i++; }
  return (v>=100?Math.round(v):v.toFixed(1))+' '+u[i];
}
function netGraphHtml(graph){
  if(!graph) return '';
  let leg = '';
  for(const s of graph.series){
    leg += '<span class="ng-leg"><i' + (s.dotted ? ' class="dot"' : '')
      + '></i>' + s.name + ' <b id="ngv-' + (graph.canvasId||'ng') + '-' + s.name + '">'
      + ngFmt(s.data) + '</b></span>';
  }
  /* MAX/AVG live in the header, not on the canvas - no more label clipping */
  leg += '<span class="ng-leg"><i style="border-top:1px dashed rgba(122,122,140,.6)"></i>MAX '
    + '<b id="ngm-' + (graph.canvasId||'ng') + '">--</b></span>';
  leg += '<span class="ng-leg"><i style="border-top:1px dotted rgba(255,0,60,.5)"></i>AVG '
    + '<b id="nga-' + (graph.canvasId||'ng') + '">--</b></span>';
  return '<div class="netgraph"><div class="ng-head">'
    + '<span class="ng-title">' + (graph.label || 'NET') + '</span>' + leg
    + '</div><canvas id="' + (graph.canvasId || 'ng-canvas') + '"></canvas></div>';
}
function drawNetGraph(laneId, graph){
  if(!graph) return;
  const cv = document.getElementById(graph.canvasId);
  if(!cv) return;
  const h = ngHist(laneId);
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, hgt = 64;
  if(cv.width !== w*dpr || cv.height !== hgt*dpr){
    cv.width = w*dpr; cv.height = hgt*dpr;
  }
  const ctx = cv.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, hgt);
  const maxPts = 60;
  let peak = 1;
  for(const s of graph.series){
    const arr = h[s.name] || [];
    for(const v of arr) if(v > peak) peak = v;
  }
  const yOf = function(v){ return hgt - 2 - (v / peak) * (hgt - 8); };
  /* thin baseline across the bottom */
  ctx.strokeStyle = 'rgba(255,0,60,.25)';
  ctx.lineWidth = 1;
  ctx.beginPath(); ctx.moveTo(0, hgt - 2); ctx.lineTo(w, hgt - 2); ctx.stroke();

  /* MIN/MAX reference values computed for the HEADER readouts only -
     the canvas stays clean: baseline + trend lines, no in-chart labels */
  let highest = 0, tot = 0, cnt = 0;
  for(const s of graph.series){
    const arr = h[s.name] || [];
    for(const v of arr){ if(v > highest) highest = v; tot += v; cnt++; }
  }
  /* reference lines (thin, unlabeled) + header readouts */
  if(cnt > 0 && highest > 0){
    ctx.strokeStyle = 'rgba(122,122,140,.30)';
    ctx.lineWidth = 1;
    ctx.setLineDash([1, 3]);
    ctx.beginPath(); ctx.moveTo(0, yOf(highest)); ctx.lineTo(w, yOf(highest)); ctx.stroke();
    ctx.setLineDash([]);
    const avg = tot / cnt;
    ctx.strokeStyle = 'rgba(255,0,60,.20)';
    ctx.setLineDash([1, 5]);
    ctx.beginPath(); ctx.moveTo(0, yOf(avg)); ctx.lineTo(w, yOf(avg)); ctx.stroke();
    ctx.setLineDash([]);
    const m = document.getElementById('ngm-' + graph.canvasId);
    const a = document.getElementById('nga-' + graph.canvasId);
    if(m) m.textContent = ngFmt(highest);
    if(a) a.textContent = ngFmt(avg);
  }

  /* the trend lines — right-aligned fixed slots: newest sample pinned to
     the right edge, history grows leftward. Prevents the fresh-boot wall
     where a handful of samples got crushed into the far-left 8%. */
  const slot = w / (maxPts - 1);
  for(const s of graph.series){
    const arr = h[s.name] || [];
    if(arr.length < 2) continue;
    ctx.strokeStyle = s.color;
    ctx.lineWidth = s.dotted ? 1 : 1.5;
    if(s.dotted) ctx.setLineDash([2, 4]);
    ctx.beginPath();
    for(let i = 0; i < arr.length; i++){
      const x = w - (arr.length - 1 - i) * slot;
      const y = yOf(arr[i]);
      if(i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    }
    ctx.stroke();
    ctx.setLineDash([]);
  }

  /* live value readouts in the legend (now) */
  for(const s of graph.series){
    const span = document.getElementById('ngv-' + graph.canvasId + '-' + s.name);
    if(span) span.textContent = ngFmt(s.data);
  }
}

/* ==== HOT-RELOAD — lane swap without board restart ==== */
function applyHotReload(p){
  try{ (0,eval)(p.renderJs); }
  catch(e){ window.__errs.push('hot-reload ' + p.laneId + ': ' + e.message); }
  if(!TILES[p.laneId]) TILES[p.laneId] = {};
  TILES[p.laneId].body = p.bodyHtml;
  TILES[p.laneId].title = p.title;
  if(typeof p.css === 'string'){
    var st = document.getElementById('style-' + p.laneId);
    if(st) st.textContent = p.css;
  }
  drawCanvas();
}

/* ==== HOT-ADD — a lane registered in manifest.py while the board runs ====
   Arrives in the ADD+ picker (same as any installed-but-unattached lane);
   render() walks LIVE_RENDER_FNS so it paints once attached. */
const LIVE_RENDER_FNS = [];
function addLaneLive(p){
  try{ (0,eval)(p.renderJs); }
  catch(e){ window.__errs.push('hot-add ' + p.laneId + ': ' + e.message); return; }
  if(LIVE_RENDER_FNS.indexOf(p.renderFn) < 0) LIVE_RENDER_FNS.push(p.renderFn);
  if(!document.getElementById('style-' + p.laneId)){
    var st = document.createElement('style');
    st.id = 'style-' + p.laneId;
    document.head.appendChild(st);
  }
  document.getElementById('style-' + p.laneId).textContent = p.css || '';
  TILES[p.laneId] = {title:p.title, body:p.bodyHtml,
                     net_host:!!p.netHost, wol_ok:!!p.wolOk};
  if(ADDED.indexOf(p.laneId) < 0
     && !AVAIL.some(function(a){ return a.id === p.laneId; })){
    AVAIL.push({id:p.laneId, title:p.title});
  }
  drawPicker();
  if(ADDED.indexOf(p.laneId) >= 0) drawCanvas();
}

/* ==== board plumbing ==== */
async function boardLoad(){
  const L=JSON.parse(await window.pywebview.api.board_layout());
  TILES=L.tiles; ADDED=L.added; AVAIL=L.available; WAKES=L.wakes;
  LAYOUT=L.layout||'hybrid';
  document.getElementById('v2lay').textContent='LAYOUT: '+LAYOUT.toUpperCase();
  drawCanvas(); drawPicker();
}
async function cycleLayout(){
  const order=['hybrid','cards','rows'];
  LAYOUT=order[(order.indexOf(LAYOUT)+1)%order.length];
  document.getElementById('v2lay').textContent='LAYOUT: '+LAYOUT.toUpperCase();
  await window.pywebview.api.set_layout(LAYOUT);
  pollData();
}
function startSlotHtml(id, t){   /* center of the power trio */
  const w=WAKES[id]||{};
  /* live telemetry wins: if the lane's own collect says the host is up,
     the button reflects reality, not wake-history folklore */
  const liveUp = t.alive === true || t.pi_alive === true || t.nas_alive === true;
  /* honest hardware labeling: no WOL support + host down = badge, not a
     button that promises a wake the silicon can't deliver */
  if(!t.wol_ok && !liveUp){
    return '<span class="wol-na">WOL: NOT SUPPORTED &#9888;</span>';
  }
  if(!t.wol_ok && liveUp){
    return '<span class="ctrl-online">&#9679; ONLINE</span>';
  }
  let cls='', txt='START UPP', dis='';
  if(w.state==='waking' && !liveUp){
    cls=' waking'; txt='WAKING '+w.since; dis=' disabled';
  } else if(w.state==='waking' && liveUp){
    WAKES[id]={state:'alive', since:w.since};
    cls=' alive-celeb'; txt='ONLINE'; dis=' disabled';
  } else if(w.state==='alive' || liveUp){
    cls=' alive'; txt='ONLINE'; dis=' disabled';
  } else if(w.state==='failed' && !liveUp){
    txt='NO ANSWER - RETRY';
  }
  return '<button class="su'+cls+'"'+dis
    +' onclick="laneAction(&quot;'+id+'&quot;,&quot;start&quot;)">'+txt+'</button>';
}
/* ==== POWER CONTROLS (soft halt / reboot) - confirm-first UX ==== */
const PWR = {};   /* laneId -> {stop:'idle'|'confirm'|'busy', restart:...} */
function pwrState(id){ if(!PWR[id]) PWR[id]={stop:'idle', restart:'idle'}; return PWR[id]; }
function pwrWhy(p, a){
  const w = p[a+'_why'] || '';
  if(/password is required|sudoers|tty present/i.test(w)) return 'SUDO REFUSED';
  return 'FAILED';
}
function pwrCls(s){ return s==='confirm'?'confirm ':(s==='busy'?'busy ':(s==='err'?'err ':'')); }
function pwrStopHtml(id){
  const p = pwrState(id);
  const stopTxt = p.stop==='confirm' ? 'SURE? HALT' :
                  p.stop==='busy'    ? 'HALTING...' :
                  p.stop==='err'     ? pwrWhy(p,'stop') : 'HALT';
  return '<button class="pwb '+pwrCls(p.stop)+'"'
    + ' onclick="pwrAct(&quot;'+id+'&quot;,&quot;stop&quot;)">'+stopTxt+'</button>';
}
function pwrRstHtml(id){
  const p = pwrState(id);
  const rstTxt  = p.restart==='confirm' ? 'SURE? REBOOT' :
                  p.restart==='busy'    ? 'REBOOTING...' :
                  p.restart==='err'     ? pwrWhy(p,'restart') : 'REBOOT';
  return '<button class="pwb '+pwrCls(p.restart)+'"'
    + ' onclick="pwrAct(&quot;'+id+'&quot;,&quot;restart&quot;)">'+rstTxt+'</button>';
}
function ctrlRowHtml(id, t){
  if(!t.net_host) return '';
  return '<div class="tile-start tile-ctrl">'
    + pwrStopHtml(id) + startSlotHtml(id, t) + pwrRstHtml(id)
    + '</div>';
}
async function pwrAct(id, act){
  const p = pwrState(id);
  if(p[act]==='busy') return;
  if(p[act]==='idle'){ p[act]='confirm'; drawCanvas();
    setTimeout(function(){ if(PWR[id] && PWR[id][act]==='confirm'){ PWR[id][act]='idle'; drawCanvas(); } }, 4000);
    return; }
  /* confirm -> fire */
  p[act]='busy'; drawCanvas();
  let refused = false, errMsg = '';
  try{
    const r = JSON.parse(await window.pywebview.api.host_power(id, act));
    refused = !!r.refused || !r.ok;
    errMsg = r.err || r.out || '';
    blog('power ' + act + ' ' + id + ' -> ' + (r.ok ? 'SENT' : ('REFUSED: ' + errMsg)));
  }catch(e){ refused = true; errMsg = String(e); }
  p[act] = refused ? 'err' : 'idle';
  p[act+'_why'] = refused ? (errMsg || 'unknown error') : '';
  drawCanvas();
  if(refused){
    setTimeout(function(){
      if(PWR[id] && PWR[id][act]==='err'){ PWR[id][act]='idle'; drawCanvas(); }
    }, 4000);
  }
  /* the host's death/revival shows up via telemetry within pulses; no
     further UI state needed - the tile reflects reality */
}

function drawCanvas(){
  const c=document.getElementById('v2canvas');
  if(!ADDED.length){
    c.className='empty';
    c.innerHTML='<div id="v2empty"><b>EMPTY</b>waiting for LANE...'
      +'<i></i><i style="animation-delay:.15s"></i><i style="animation-delay:.30s"></i></div>';
    return;
  }
  c.className='';
  c.innerHTML=ADDED.map(function(id){
    const t=TILES[id]; if(!t) return '';
    return '<div class="tile" data-lane="'+id+'">'
      +'<div class="tile-head">'
      +'<span class="tile-title tile-grab" draggable="true"'
      +' ondragstart="dragStart(event,&quot;'+id+'&quot;)"'
      +' ondragend="dragEnd()" title="drag to rearrange">&#9679; '+esc(t.title)+'</span>'
      +'<button class="tile-x" onclick="detachLane(&quot;'+id+'&quot;)">DETACH &minus;</button></div>'
      +'<div class="tile-body">'+t.body+ctrlRowHtml(id,t)+'</div></div>';
  }).join('');
  [].forEach.call(c.querySelectorAll('.tile'), function(el){
    el.addEventListener('dragover', function(ev){
      if(!DRAGID) return; ev.preventDefault();
      el.classList.add('drag-over');
    });
    el.addEventListener('dragleave', function(){ el.classList.remove('drag-over'); });
    el.addEventListener('drop', function(ev){ dropOn(ev, el); });
  });
  pollData();
}
/* drawPicker / togglePicker: the ADD + chooser lives in fleet.py (fleet.JS) */
async function attachLane(id){
  await window.pywebview.api.add_lane(id);
  await boardLoad();
}
async function detachLane(id){
  await window.pywebview.api.remove_lane(id);
  await boardLoad();
}
async function termPopout(){
  try{ await window.pywebview.api.term_popout(); }catch(e){}
}
async function laneAction(id,act){
  const r=JSON.parse(await window.pywebview.api.lane_action(id,act));
  await boardLoad();
  const el=document.querySelector('.tile[data-lane="'+id+'"] .tile-body');
  if(el&&r.msg) el.insertAdjacentHTML('afterbegin','<div style="color:var(--dim);font-size:10px">&gt; '+esc(r.msg)+'</div>');
}
function dragStart(ev,id){
  DRAGID=id;
  ev.dataTransfer.setData('text/plain', id);
  ev.dataTransfer.effectAllowed='move';
  const src=document.querySelector('.tile[data-lane="'+id+'"]');
  if(src) src.classList.add('drag-src');
  document.getElementById('v2canvas').classList.add('dragging');
}
function dragEnd(){
  DRAGID=null;
  const src=document.querySelector('.drag-src');
  if(src) src.classList.remove('drag-src');
  [].forEach.call(document.querySelectorAll('.drag-over'),
    function(el){ el.classList.remove('drag-over'); });
  document.getElementById('v2canvas').classList.remove('dragging');
}
async function dropOn(ev, el){
  ev.preventDefault();
  const from=DRAGID||ev.dataTransfer.getData('text/plain');
  const to=el.getAttribute('data-lane');
  if(from===to||!to||!from){ dragEnd(); return; }
  const fi=ADDED.indexOf(from), ti=ADDED.indexOf(to);
  if(fi<0||ti<0){ dragEnd(); return; }
  ADDED.splice(ti, 0, ADDED.splice(fi, 1)[0]);
  drawCanvas();
  await window.pywebview.api.reorder_lanes(JSON.stringify(ADDED));
}
const LANE_GRAPHS = {};   /* laneId -> graph spec (updated by lanes) */
let __pdBeat = 0;
async function pollData(){
  try{
    const d = JSON.parse(await window.pywebview.api.data());
    render(d);
    for(const id of ADDED){
      const g = LANE_GRAPHS[id];
      if(g){ ngPush(id, g); drawNetGraph(id, g); }
    }
    __pdBeat++;
    if(__pdBeat % 150 === 1){   /* ~5min heartbeat (was 30s: drowned the console) */
      try{ window.pywebview.api.js_beat('poll ' + __pdBeat
        + ' errs=' + JSON.stringify(window.__errs.slice(0,5))); }catch(e2){}
    }
  }catch(e){
    try{ window.pywebview.api.js_beat('POLL FAIL: ' + e.message
      + ' pv=' + (typeof window.pywebview)); }catch(e2){}
  }
}

/* ==== TERMINAL + CONSOLE DOCK (terminal = xterm.js, see term_dock.py) ==== */
let dockTabName='term', conSeen=0, conBusy=false;
const conEl=document.getElementById('dock-body');
function dockTab(which){
  dockTabName=which;
  document.getElementById('tab-console').className='dtab'+(which==='console'?' on':'');
  document.getElementById('dock-title').innerHTML=
    '&#9679; '+(which==='term'?'TERMINAL':'CONSOLE');
  document.getElementById('dock').classList.toggle('con', which==='console');
  document.getElementById('td-host').style.display=(which==='term')?'block':'none';
  conEl.style.display=(which==='console')?'block':'none';
  conEl.innerHTML='';
  if(which==='term'){ tdSetVisible(true); }
  else { tdSetVisible(false); conSeen=0; pollCon(); }
}
async function pollCon(){
  if(dockTabName!=='console'||conBusy) return;
  conBusy=true;
  try{
    const r=JSON.parse(await window.pywebview.api.console_dump(conSeen));
    if(r.lines && r.lines.length){
      const stick = conEl.scrollTop + conEl.clientHeight >= conEl.scrollHeight - 30;
      r.lines.forEach(function(l){
        const d=document.createElement('div');
        d.className='conline'+conLevel(l);
        d.textContent=l;
        conEl.appendChild(d);
      });
      while(conEl.childNodes.length>2000) conEl.removeChild(conEl.firstChild);
      if(stick) conEl.scrollTop = conEl.scrollHeight;   /* don't yank while reading */
    }
    if(r.next!=null) conSeen = r.next;
  }catch(e){}
  conBusy=false;
}
function conLevel(l){
  if(/ERROR|Traceback|\[ERR\]|FAIL|REJECTED|REFUSED|WINDOW ERROR/i.test(l)) return ' err';
  if(/WARN|slow|survived|ALERT|timeout|unreachable/i.test(l)) return ' warn';
  if(/DONE|READY|UP after|applied|recovered|installed|saved|pulse 1 /i.test(l)) return ' hl';
  return '';
}
async function saveLog(){
  const b=document.getElementById('tab-savelog');
  b.textContent='SAVING...';
  try{
    const r=JSON.parse(await window.pywebview.api.save_console_log());
    b.textContent = r.ok ? 'SAVED ✓ ' + r.lines + ' LINES' : 'SAVE FAILED';
    b.title = r.ok ? r.path : (r.err||'');
  }catch(e){ b.textContent='SAVE FAILED'; }
  pollCon();
  setTimeout(function(){ b.textContent='SAVE LOG'; }, 3500);
}
/* ==== PINNED SLOT HOT-RELOAD ==== */
function pinHotReload(p){
  try{ (0,eval)(p.renderJs); }
  catch(e){ window.__errs.push('pin reload ' + p.laneId + ': ' + e.message); }
  var st = document.getElementById('style-' + p.laneId);
  if(st) st.textContent = p.css;
  pollRail();   /* re-arm: re-evaluated module redefines its own fns */
}

async function wakePoll(){
  const waking = Object.values(WAKES||{}).some(w => w && w.state==='waking');
  const failed = Object.values(WAKES||{}).some(w => w && w.state==='failed');
  if(!waking && !failed) return;   /* poll fast only while needed */
  try{
    const L=JSON.parse(await window.pywebview.api.board_layout());
    WAKES=L.wakes||{};
    if(waking) drawCanvas();       /* re-render button transitions live */
  }catch(e){}
}
window.addEventListener('pywebviewready', ()=>{
  try{
    const need=['boardLoad','pollData','pollRail','drawCanvas','render'];
    const missing = need.filter(f => typeof globalThis[f] !== 'function');
    if(missing.length) window.pywebview.api.js_beat('BOOT missing fns: '
      + missing.join(','));
    else window.pywebview.api.js_beat('BOOT all fns present');
  }catch(e){ try{ window.pywebview.api.js_beat('BOOT check failed: '
      + e.message);}catch(e2){} }
  boardLoad();
  TD.onShow=function(){ if(dockTabName!=='term') dockTab('term'); };
  tdInit('td-host','td-tabs');
  dockGripInit();
  pollRail();
  setInterval(pollData, 2000);
  setInterval(pollRail, 15000);
  setInterval(wakePoll, 3000);
  setInterval(pollCon, 250);
});
window.addEventListener('error', function(ev){
  try{ window.pywebview.api.js_beat('WINDOW ERROR: ' + ev.message
    + ' @' + (ev.filename||'?') + ':' + ev.lineno);}catch(e){}
});
"""

def build_static_js(lanes):
    parts = [HOST_JS, term_dock.TERM_JS, board_resize.JS, board_reboot.JS,
             pocket.JS, fleet.JS]
    for lane in lanes.values():
        parts.append(lane.RENDER_JS)
    dispatch = "".join(
        f"try{{ {lane.RENDER_FN}(d); }}catch(e){{}}" for lane in lanes.values())
    # LIVE_RENDER_FNS: lanes hot-ADDED after boot (addLaneLive) are not in
    # the static dispatch above, so render() also walks this list.
    live = ("for(const fn of LIVE_RENDER_FNS){try{ window[fn](d); }"
            "catch(e){}}")
    return "\n".join(parts) + f"\nfunction render(d){{{dispatch}{live}}}\n"


def compose(lanes):
    css = ("<style>" + HOST_CSS + "</style>"
           + "<style>" + term_dock.TERM_CSS + "</style>"
           + "<style>" + board_resize.CSS + "</style>"
           + "<style>" + board_reboot.CSS + "</style>"
           + "<style>" + pocket.CSS + "</style>"
           + "<style>" + fleet.CSS + "</style>"
           + term_dock.head_assets()
           + "".join(f'<style id="style-{lid}">{l.CSS}</style>'
                     for lid, l in lanes.items())
           + "".join(f'<style id="style-{lid}">{l.CSS}</style>'
                     for lid, l in PINNED.items()))
    js = build_static_js(dict(list(lanes.items()) + list(PINNED.items())))
    # pinned BODY_HTML splices in AFTER #v2main closes: each pinned
    # module owns a fragment that replaces its mount marker.
    body = HOST_BODY.replace("__ARGUS_VERSION__", _cfg.version_label())
    for lid, lane in PINNED.items():
        marker = f"<!-- pin:{lid} -->"
        if marker not in body:
            raise SystemExit(f"compose: pin mount '{marker}' missing from HOST_BODY")
        body = body.replace(marker, lane.BODY_HTML)
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            + css + "<style>" + lock_screen.LOCK_CSS + "</style>"
            + "</head><body>" + body + lock_screen.LOCK_BODY
            + "<script>\n" + js + "\n" + lock_screen.LOCK_JS
            + "</script></body></html>")


# ---------------------------------------------------------------- snapshot ---
SNAPSHOT = {"ts": 0}
LOCK = threading.Lock()
INSTALLED = {}
WAKE_STATES = {}     # lane_id -> {"state": waking|alive|failed, "since": s}


# ------------------------------------------------------- overwatch round ---
ROUND_SECS = 30 * 60          # patrol interval (user-set: 30 min)
ROUND_COOLDOWN = 2            # a tripped rule re-alarms after N quiet rounds

# RULEBOOK v1 - generic thresholds. TODO(an-kan): tailored rulebook per
# fleet reality. Fields verified against actual lane collect keys.
RULEBOOK = [
    # (rule_id, lane, label, check_fn(snapshot)->bool, severity)
    ("kat_cpu",  "katana", "MAIN PC CPU pegged >=95%",
     lambda s: (s.get("katana", {}).get("cpu") or 0) >= 95, "warn"),
    ("kat_ram",  "katana", "MAIN PC RAM >=90%",
     lambda s: (s.get("katana", {}).get("ram_pct") or 0) >= 90, "warn"),
    ("kat_gpu_temp", "katana", "MAIN PC GPU temp >=85C",
     lambda s: (s.get("katana", {}).get("gpu_temp") or 0) >= 85, "warn"),
    ("kat_disk", "katana", "MAIN PC disk >=90% used",
     lambda s: any((x.get("pct") or 0) >= 90
                   for x in s.get("katana", {}).get("disks", [])), "warn"),
    ("nas_dead", "nas", "NAS host UNREACHABLE",
     lambda s: s.get("nas", {}).get("nas_alive") is False, "error"),
    ("nas_temp", "nas", "NAS temp >=55C",
     lambda s: (s.get("nas", {}).get("nas_temp_c") or 0) >= 55, "warn"),
    ("nas_share", "nas", "NAS vault share >=90% used",
     lambda s: any((x.get("pct") or 0) >= 90
                   for x in s.get("nas", {}).get("nas_shares", [])), "warn"),
    ("nas_drive_drop", "nas", "NAS array drive count changed",
     lambda s: len(s.get("nas", {}).get("nas_drives", [])) > 0
              and len(s["nas"]["nas_drives"]) != 4, "error"),
    ("pi_dead", "torrentpi", "TorrentPi host UNREACHABLE",
     lambda s: s.get("torrentpi", {}).get("pi_alive") is False, "error"),
    ("pi_soc", "torrentpi", "Pi SoC temp >=70C",
     lambda s: (s.get("torrentpi", {}).get("pi_temp_c") or 0) >= 70, "warn"),
    ("pi_sd", "torrentpi", "Pi SD card >=85% used",
     lambda s: (s.get("torrentpi", {}).get("pi_disk_pct") or 0) >= 85, "warn"),
    ("pi_vpn_leak", "torrentpi", "qBit UP but VPN DOWN (tunnel leak)",
     lambda s: (s.get("torrentpi", {}).get("pi_qbit") == "UP"
               and s.get("torrentpi", {}).get("pi_vpn") == "DOWN"), "error"),
]

_round_state = {"active": {}, "cool": {}, "seen": {}, "err": {}}

# RULEBOOK v2 (2026-12-04): the live rules are lanes\rulebook.py, the owner's
# file. Re-read whenever its mtime changes (no restart); a bad edit is
# REJECTED and the previous rules keep running. The RULEBOOK list above is
# only the fallback if rulebook.py is missing or broken at boot.
RULEBOOK_FILE = LANES_DIR / "rulebook.py"
SENTRY_SECS = 60              # security + drive-health rules (every="sentry")
ROUND_MAX_ALERTS = 5          # per pass; the rest are summarised in one line
_RB = {"mtime": None, "rules": None, "src": "built-in"}


def _legacy_rules():
    return [dict(id=r, lane=l, label=lab, check=fn, sev=sev, every="round")
            for r, l, lab, fn, sev in RULEBOOK]


def _rules():
    """Current rules. Reloads rulebook.py when its mtime changes."""
    try:
        mt = RULEBOOK_FILE.stat().st_mtime
    except OSError:
        mt = None
    if _RB["rules"] is not None and mt == _RB["mtime"]:
        return _RB["rules"]
    _RB["mtime"] = mt
    if mt is None:
        _RB["rules"], _RB["src"] = _legacy_rules(), "built-in"
        _rlog("rulebook: rulebook.py MISSING - running built-in rules")
        return _RB["rules"]
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("ow_rulebook",
                                                      str(RULEBOOK_FILE))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rules, ids = list(mod.RULES), set()
        for r in rules:
            for k in ("id", "lane", "label", "sev", "every", "check"):
                if k not in r:
                    raise ValueError(f"rule {r.get('id', '?')} has no '{k}'")
            if r["sev"] not in ("warn", "error"):
                raise ValueError(f"rule {r['id']}: sev must be warn/error")
            if r["every"] not in ("round", "sentry"):
                raise ValueError(f"rule {r['id']}: every must be round/sentry")
            if not callable(r["check"]):
                raise ValueError(f"rule {r['id']}: check is not a function")
            if r["id"] in ids:
                raise ValueError(f"duplicate rule id {r['id']}")
            ids.add(r["id"])
        _RB["rules"], _RB["src"] = rules, "rulebook.py"
        _rlog(f"rulebook: loaded {len(rules)} rules from rulebook.py "
              f"({sum(r['every'] == 'sentry' for r in rules)} sentry)")
    except Exception as e:
        _rlog(f"rulebook: ERROR - rulebook.py edit REJECTED, previous rules "
              f"keep running: {e!r}")
        if _RB["rules"] is None:
            _RB["rules"], _RB["src"] = _legacy_rules(), "built-in"
    return _RB["rules"]

# Only the real board (main()) flips this. Any other process that imports
# the composer and calls overwatch_round() (live-fire tests, scratch
# scripts) is a TEST: its alerts go to logs/round-test.log tagged [TEST],
# never to the board journal, rail or toast. The 2026-12-04 19:08 "VPN
# leak + NAS dead" scare was a test harness writing into the real journal.
_LIVE_BOARD = False
ROUND_TEST_LOG = _cfg.LOG_DIR / "round-test.log"


def _rlog(msg):
    if _LIVE_BOARD:
        blog(msg)
        return
    try:
        ROUND_TEST_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(ROUND_TEST_LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("[%Y-%m-%d %H:%M:%S] [TEST] ") + str(msg) + "\n")
    except Exception:
        pass

_PULSE_PATH = str(_cfg.SCRIPTS_DIR / "argus-activity.ps1")
_TOAST_PATH = str(_cfg.SCRIPTS_DIR / "argus-notify.ps1")


def _round_report(msg, sev):
    """Alarm channel: HUD activity log + toast. Outbound only, existing
    channels, no new surfaces. Tests never reach the rail or toast."""
    import subprocess
    if not _LIVE_BOARD:
        _rlog(f"(would report {sev}) {msg}")
        return
    ev = {"error": "ERROR", "warn": "WARN", "done": "DONE"}.get(sev, "WARN")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy",
                        "Bypass", "-File", _PULSE_PATH,
                        "-Event", ev, "-Task", "ARGUS ROUND",
                        "-Msg", msg],
                       capture_output=True, timeout=20,
                       creationflags=0x08000000)
    except Exception as e:
        blog(f"round: HUD write failed: {e}")
    # RAIL v2 (2026-12-05): toasts are for CRITICAL alarms only. Warnings
    # and CLEARED notes live on the rail's ALERTS tab (badge + history).
    if sev != "error":
        return
    try:
        lvl = {"warn": "warn", "error": "error",
               "done": "info"}.get(sev, "info")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy",
                        "Bypass", "-File", _TOAST_PATH,
                        "-Title", "ARGUS ROUND", "-Message", msg,
                        "-Level", lvl],
                       capture_output=True, timeout=20,
                       creationflags=0x08000000)
    except Exception as e:
        blog(f"round: toast failed: {e}")


def overwatch_round(snapshot=None, every="round"):
    """One patrol pass over the rules with this `every` ("round" = 30-min
    patrol, "sentry" = 60s). Quiet unless a rule trips. Tests may pass a
    fake snapshot; outside the live board everything logs to
    round-test.log. Returns the alerts that fired this pass."""
    import copy
    if snapshot is not None:
        snap = copy.deepcopy(snapshot)
    else:
        with LOCK:
            snap = copy.deepcopy(SNAPSHOT)
    if not snap.get("ts"):
        return []                       # no telemetry yet: judge nothing
    fired = []
    now = time.time()
    seen = _round_state["seen"]
    for k in [k for k, t in seen.items() if now - t > 7 * 86400]:
        del seen[k]
    for r in _rules():
        if r["every"] != every:
            continue
        rid, label, sev = r["id"], r["label"], r["sev"]
        try:
            res = r["check"](snap)
            _round_state["err"].pop(rid, None)
        except Exception as e:
            res = False
            if _round_state["err"].get(rid) != repr(e):
                _round_state["err"][rid] = repr(e)
                _rlog(f"rulebook: rule {rid} crashed (treated as quiet): {e!r}")
        if isinstance(res, list):        # EVENTS: each new key alarms once
            for key, text in res:
                k = f"{rid}|{key}"
                if k in seen:
                    continue
                seen[k] = now
                msg = f"{label}: {text}"
                fired.append((rid, msg, sev))
                _rlog(f"round ALERT: {msg}")
            continue
        tripped = bool(res)
        if tripped and isinstance(res, str):
            label = f"{label}: {res}"
        was = _round_state["active"].get(rid)
        cd = _round_state["cool"]
        if tripped:
            cd[rid] = ROUND_COOLDOWN
            if not was:
                _round_state["active"][rid] = label
                fired.append((rid, label, sev))
                _rlog(f"round ALERT: {label}")
            elif every == "round":
                _rlog(f"round (ongoing): {label}")
        else:
            if was and cd.get(rid, 0) <= 0:
                _round_state["active"].pop(rid, None)
                _round_report(f"CLEARED: {was}", "done")
                _rlog(f"round CLEARED: {was}")
            elif was:
                cd[rid] = cd.get(rid, 0) - 1
    shown = (fired if len(fired) <= ROUND_MAX_ALERTS
             else fired[:ROUND_MAX_ALERTS - 1])
    for rid, label, sev in shown:
        _round_report(label, sev)
    if len(fired) > ROUND_MAX_ALERTS:
        rest = fired[ROUND_MAX_ALERTS - 1:]
        worst = "error" if any(x[2] == "error" for x in rest) else "warn"
        _round_report(f"+{len(rest)} more alerts - see the board CONSOLE",
                      worst)
    return fired


def _round_loop():
    time.sleep(60)                     # let the board boot fully first
    while True:
        try:
            overwatch_round()
        except Exception as e:
            blog(f"round pass failed: {e}")
        time.sleep(ROUND_SECS)


def _sentry_loop():
    """Fast lane of the rulebook: security + drive health every 60s."""
    time.sleep(90)                     # lanes need a first full collect
    blog(f"sentry: on duty every {SENTRY_SECS}s")
    while True:
        try:
            overwatch_round(every="sentry")
        except Exception as e:
            blog(f"sentry pass failed: {e!r}")
        time.sleep(SENTRY_SECS)


# ---------------------------------------------------------------- popout ---
_POPOUT_STATE = {"win": None}


def _hwnd_of(native):
    """Resolve HWND from .NET IntPtr/int/wrapped Handle (lesson #12:
    int(IntPtr) raises TypeError - use ToInt64/ToInt32 fallback).
    Module-level so BOTH HostApi and PopoutApi can use it."""
    try:
        h = getattr(native, "Handle", None)
        if h is None:
            return None
        try:
            return int(h)
        except TypeError:
            pass
        for meth in ("ToInt64", "ToInt32"):
            if hasattr(h, meth):
                try:
                    return int(getattr(h, meth)())
                except Exception:
                    pass
    except Exception:
        pass
    return None

# POPOUT: standalone terminal window - same xterm.js views, same sessions.
POPOUT_CHROME = r"""
html,body { margin:0; height:100%; background:rgba(5,6,8,.97);
            font-family:Consolas,monospace; overflow:hidden; color:#F0CDD3; }
body { display:flex; flex-direction:column; }
#ptop { flex:0 0 auto; display:flex; align-items:center; gap:6px;
        padding:4px 8px; background:rgba(255,0,60,.06);
        border-bottom:1px solid rgba(255,0,60,.3); user-select:none; }
#ptop .t { color:#FF003C; font-size:11px; letter-spacing:2px; font-weight:bold;
           margin-right:6px; white-space:nowrap; }
#ptop .btns { margin-left:auto; white-space:nowrap; }
#ptop button { background:none; border:1px solid rgba(255,42,109,.4);
        color:#F0CDD3; font-family:inherit; font-size:9px; letter-spacing:1px;
        padding:2px 8px; cursor:pointer; border-radius:1px; }
#ptop button:hover { color:#fff; box-shadow:0 0 6px rgba(255,42,109,.5); }
#td-host { margin:2px 0 4px 0; }
"""
POPOUT_JS = r"""
window.addEventListener('pywebviewready', function(){ tdInit('td-host','td-tabs'); });
function popIn(){ try{ window.pywebview.api.pop_in(); }catch(e){} }
function popClose(){ try{ window.pywebview.api.shutdown(); }catch(e){} }
let _mv={active:false,sx:0,sy:0};
document.getElementById('ptop').addEventListener('mousedown', function(ev){
  if(ev.target.closest('button,.td-tab,.td-plus')) return;
  _mv.active=true; _mv.sx=ev.screenX; _mv.sy=ev.screenY; ev.preventDefault();
});
document.addEventListener('mousemove', function(ev){
  if(!_mv.active) return;
  window.pywebview.api.win_move(ev.screenX-_mv.sx, ev.screenY-_mv.sy);
  _mv.sx=ev.screenX; _mv.sy=ev.screenY;
});
document.addEventListener('mouseup', function(){ _mv.active=false; });
"""


def build_popout_html():
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
            + "<style>" + term_dock.TERM_CSS + POPOUT_CHROME + "</style>"
            + term_dock.head_assets() + "</head><body>"
            + '<div id="ptop"><span class="t">&#9679; ARGUS TERMINAL</span>'
            + term_dock.DOCK_TABS_HTML.replace('class="dtab"', '')
            + '<span class="btns"><button onclick="popIn()">POP IN</button> '
            + '<button onclick="popClose()">&#10005;</button></span></div>'
            + term_dock.DOCK_HOST_HTML
            + "<script>\n" + term_dock.TERM_JS + POPOUT_JS + "</script></body></html>")


def _spawn_popout():
    """Runs on its own Python thread (Timer) - the supported post-start
    pattern. Show-if-hidden on repeat clicks. Never from a callback."""
    w = _POPOUT_STATE.get("win")
    if w is not None:
        try:
            w.show()
            return
        except Exception:
            _POPOUT_STATE["win"] = None
    try:
        w2 = webview.create_window(
            "ARGUS TERMINAL " + _cfg.version_label(), html=build_popout_html(), js_api=PopoutApi(),
            width=900, height=520, background_color="#050608",
            frameless=True, easy_drag=False)
        _POPOUT_STATE["win"] = w2
        w2.show()
        blog("popout: terminal window spawned")
    except Exception as e:
        blog(f"popout: spawn FAILED - {e}")


class PopoutApi(term_dock.TermApi):
    """Distinct js_api for the popout window (bridge-deadlock doctrine).
    Shares the SAME terminal sessions (term_dock) as the main board."""

    def win_move(self, dx, dy):
        return HostApi.win_move_popout(self, dx, dy)

    def pop_in(self):
        """Close the popout window (terminal returns to the dock)."""
        threading.Timer(0.05, _close_popout).start()
        return json.dumps({"ok": True})

    def shutdown(self):
        threading.Timer(0.05, _close_popout).start()
        return json.dumps({"ok": True})


def _close_popout():
    w = _POPOUT_STATE.get("win")
    if w is not None:
        try:
            _POPOUT_STATE["win"] = None
            w.destroy()
        except Exception:
            pass
        blog("popout: closed")


class HostApi(term_dock.TermApi, lock_screen.AuthApi, lumo_uplink.UplinkApi,
              board_resize.ResizeApi, board_reboot.RebootApi, fleet.FleetApi,
              pocket.PocketApi):
    def win_move_popout(self, dx, dy):
        """Move the popout window by physical pixel delta (JS-delta drag)."""
        import ctypes
        w = _POPOUT_STATE.get("win")
        if w is None:
            return json.dumps({"ok": False})
        try:
            class RECT(ctypes.Structure):
                _fields_ = [("L", ctypes.c_long), ("T", ctypes.c_long),
                            ("R", ctypes.c_long), ("B", ctypes.c_long)]
            r = RECT()
            u = ctypes.windll.user32
            hwnd = _hwnd_of(w.native)
            if hwnd is None:
                return json.dumps({"ok": False, "err": "hwnd unresolved"})
            if not u.GetWindowRect(hwnd, ctypes.byref(r)):
                return json.dumps({"ok": False})
            SWP_NOSIZE, SWP_NOZORDER, SWP_NOACTIVATE = 0x0001, 0x0004, 0x0010
            u.SetWindowPos(hwnd, 0, r.L + int(float(dx)), r.T + int(float(dy)),
                           0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE)
            return json.dumps({"ok": True})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    def term_popout(self):
        """Dock POP OUT button: spawn/show the floating terminal window."""
        threading.Timer(0.05, _spawn_popout).start()
        return json.dumps({"ok": True})

    # ---- tile board state ----
    def board_layout(self):
        added = load_state(INSTALLED)
        tiles = {}
        inst = list(INSTALLED.items())   # COPY: watcher may hot-add lanes
        for lid, lane in inst:
            tiles[lid] = {
                "title": lane.TITLE,
                "body": lane.BODY_HTML,
                "net_host": bool(getattr(lane, "NET_HOST", False)),
                "wol_ok": bool(getattr(lane, "WOL_OK", False)),
            }
        available = [{"id": lid, "title": l.TITLE}
                     for lid, l in inst if lid not in added]
        return json.dumps({"tiles": tiles, "added": added,
                           "available": available,
                           "wakes": WAKE_STATES,
                           "layout": load_layout()})

    def add_lane(self, lid):
        if lid not in INSTALLED:
            return json.dumps({"ok": False, "err": "unknown lane"})
        added = load_state(INSTALLED)
        if lid not in added:
            added.append(lid)
            save_state(added, load_layout())
            print(f"[board] lane attached: {lid}")
        return json.dumps({"ok": True})

    def remove_lane(self, lid):
        added = load_state(INSTALLED)
        if lid in added:
            added.remove(lid)
            save_state(added, load_layout())
            WAKE_STATES.pop(lid, None)
            print(f"[board] lane detached: {lid}")
        return json.dumps({"ok": True})

    def reorder_lanes(self, order_json):
        """Persist a new tile order (drag-and-drop result)."""
        try:
            order = json.loads(order_json)
        except Exception:
            return json.dumps({"ok": False, "err": "bad json"})
        installed = set(list(INSTALLED))
        order = [x for x in order if x in installed]
        for lid in load_state(INSTALLED):
            if lid not in order:
                order.append(lid)
        save_state(order, load_layout())
        return json.dumps({"ok": True})

    def set_layout(self, name):
        """Switch the board uniform on the fly. Persists."""
        if name not in LAYOUTS:
            return json.dumps({"ok": False, "err": f"unknown layout {name}"})
        save_state(load_state(INSTALLED), name)
        print(f"[board] layout -> {name}")
        return json.dumps({"ok": True})

    def host_power(self, lid, act):
        """Soft shutdown (-h) or reboot (-r) a net lane's host over SSH.
        Soft halt = WOL-safe (rails stay up, NIC still listening)."""
        lane = INSTALLED.get(lid)
        if not lane:
            return json.dumps({"ok": False, "err": "unknown lane"})
        host = getattr(lane, "NET_HOST", None)
        user = getattr(lane, "SSH_USER", None)
        if not (host and user):
            return json.dumps({"ok": False, "err": "lane has no SSH host"})
        cmd = {"stop": "sudo -n shutdown -h now",
               "restart": "sudo -n shutdown -r now"}.get(act)
        if not cmd:
            return json.dumps({"ok": False, "err": f"unknown power act {act}"})
        try:
            r = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
                 f"{user}@{host}", cmd + " 2>&1 || true"],
                capture_output=True, text=True, timeout=20,
                creationflags=0x08000000)
            out = (r.stdout or r.stderr or "").strip()[:200]
            blog(f"power {act} -> {lid}: rc={r.returncode} out={out}")
            # sudo refusal = common failure; surface it, never swallow
            if "password is required" in out or "no tty present" in out \
               or "not in the sudoers" in out:
                return json.dumps({"ok": False, "err": out, "refused": True})
            # shutdown kills our ssh fast; rc is usually 255/1 regardless.
            # Success signal = the host going TCP-silent shortly after.
            return json.dumps({"ok": True, "sent": True, "out": out})
        except Exception as e:
            blog(f"power {act} -> {lid} FAILED: {e}")
            return json.dumps({"ok": False, "err": str(e)})

    def lane_action(self, lid, act):
        """START UPP: broadcast the magic packet, arm the wake watcher."""
        lane = INSTALLED.get(lid)
        if not lane:
            return json.dumps({"ok": False, "err": "unknown lane"})
        host = getattr(lane, "NET_HOST", None)
        mac = getattr(lane, "WOL_MAC", None)
        wol_ok = bool(getattr(lane, "WOL_OK", False))
        if not (host and mac):
            return json.dumps({"ok": False,
                               "err": "lane has no WOL capability declared"})
        if not wol_ok:
            blog(f"START UPP {lid} refused: hardware has no WOL support")
            return json.dumps({"ok": False,
                               "err": "hardware does not support WOL"})
        if act == "start":
            ok, msg = wol_send(mac)
            if ok:
                WAKE_STATES[lid] = {"state": "waking", "since": "0s"}
                threading.Thread(target=_wake_watch, args=(lid, host),
                                 daemon=True).start()
                print(f"[board] START UPP {lid}: magic packet -> {host}")
                return json.dumps({"ok": True,
                                   "msg": f"magic packet broadcast for {host}"})
            print(f"[board] START UPP {lid} FAILED: {msg}")
            return json.dumps({"ok": False, "msg": f"WOL send failed: {msg}"})
        return json.dumps({"ok": False, "err": f"unknown action {act}"})

    def lane_cmd(self, lid, cmd, *_):
        """Panel buttons (NAS panel, later qBit etc): route to the lane's own
        command(cmd), which keeps its own whitelist. Lane edits hot-reload,
        so new panels never need a host restart. Every call is journaled."""
        lane = INSTALLED.get(lid)
        fn = getattr(lane, "command", None) if lane else None
        if not callable(fn):
            return json.dumps({"ok": False, "msg": f"lane {lid} has no commands"})
        # Log only the op name: cmd/result can carry portfolio rows, CSV text
        # or FILES paths, which must not land in the board log / SAVE LOG.
        tag = _cmd_tag(cmd)
        blog(f"panel: {lid} {tag} requested")
        try:
            r = fn(str(cmd))
            if not isinstance(r, dict):
                r = {"ok": False, "msg": f"lane returned {type(r).__name__}"}
        except Exception as e:
            r = {"ok": False, "msg": f"lane error: {e!r}"}
        blog(f"panel: {lid} {tag} -> {'OK' if r.get('ok') else 'FAIL'}: "
             f"{str(r.get('msg', ''))[:60]}")
        return json.dumps(r)

    # ---- dock ----
    def console_dump(self, cursor=0):
        """Console tab feed: journal lines with seq > cursor (the JS keeps
        the cursor; 0 = everything still in the session ring). The old
        char-offset cursor froze once the 300-line ring wrapped, and a tab
        switch showed nothing because the server had already 'consumed' it."""
        try:
            cursor = int(cursor or 0)
        except (TypeError, ValueError):
            cursor = 0
        with BOARD_LOCK:
            items = [(s, l) for s, l in BOARD_LOG if s > cursor]
            nxt = BOARD_SEQ[0]
        return json.dumps({"lines": [l for _, l in items[-1500:]],
                           "next": nxt})

    def save_console_log(self):
        """SAVE LOG button: full session console + a state header, written
        to %APPDATA%\\Argus\\logs\\console-YYYYMMDD-HHMMSS.log."""
        import os
        import platform
        try:
            with BOARD_LOCK:
                items = list(BOARD_LOG)
                total = BOARD_SEQ[0]
            with LOCK:
                snap = dict(SNAPSHOT)
            up = int(time.time() - BOOT_TS)
            hdr = [
                "ARGUS HUD " + _cfg.version_label() + " - console debug log",
                f"saved      : {time.strftime('%Y-%m-%d %H:%M:%S')}",
                f"board pid  : {os.getpid()}  python {platform.python_version()}",
                f"booted     : {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(BOOT_TS))}"
                f"  (up {up // 3600}h {up % 3600 // 60}m {up % 60}s)",
                f"lanes      : {', '.join(list(INSTALLED))}  | pinned: {', '.join(list(PINNED))}",
                f"attached   : {', '.join(load_state(INSTALLED))}",
                f"snapshot age: {time.time() - snap.get('ts', 0):.1f}s"
                if snap.get("ts") else "snapshot age: NEVER (host_loop has not published!)",
            ]
            for lid in list(INSTALLED):
                d = snap.get(lid)
                if d is None:
                    hdr.append(f"  {lid:<10} no data yet")
                elif isinstance(d, dict) and d.get("_err"):
                    hdr.append(f"  {lid:<10} ERROR {d['_err']}")
                else:
                    hdr.append(f"  {lid:<10} ok ({len(d)} keys)")
            hdr.append(f"wake states: {json.dumps(WAKE_STATES)}")
            if total > len(items):
                hdr.append(f"NOTE: {total - len(items)} oldest lines rotated out "
                           f"of the session ring; full history in {BOARD_LOGFILE.name}")
            hdr.append("-" * 72)
            out_dir = _cfg.LOG_DIR
            out_dir.mkdir(parents=True, exist_ok=True)
            path = out_dir / time.strftime("console-%Y%m%d-%H%M%S.log")
            path.write_text("\n".join(hdr + [l for _, l in items]) + "\n",
                            encoding="utf-8")
            blog(f"console: saved {len(items)} lines -> {path}")
            return json.dumps({"ok": True, "path": str(path),
                               "lines": len(items)})
        except Exception as e:
            blog(f"console: SAVE LOG FAILED: {e!r}")
            return json.dumps({"ok": False, "err": str(e)})

    # ---- lumo rail ----
    _rail_cursor = [0]

    def lumo_feed(self, _cur=None):
        """Activity-log tail for the LUMO rail (EVENT|TASK|MSG lines)."""
        import itertools
        path = _cfg.hud_dir() / "activity.log"
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = deque(f, maxlen=400)
            fresh = self._rail_cursor[0] != len(tuple(lines)) or True
            self._rail_cursor[0] = len(tuple(lines))
            return json.dumps({"lines": [l.rstrip("\n") for l in lines],
                               "fresh": True})
        except FileNotFoundError:
            return json.dumps({"lines": [], "fresh": False})

    def _rail_prune(self, names):
        """Move the named tasks' lines from activity.log to the ARCHIVE.
        Dismissal becomes permanent - lines leave the live log, history
        is preserved in .lumo-hud/archive/ for the record."""
        base = _cfg.hud_dir()
        arch_dir = base / "archive"
        arch_dir.mkdir(parents=True, exist_ok=True)
        arch = arch_dir / "activity_archive.log"
        path = base / "activity.log"
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
        except FileNotFoundError:
            return json.dumps({"ok": True, "archived": 0})
        keep, moved = [], []
        for l in lines:
            parts = l.rstrip("\n").split("|")
            if len(parts) >= 2 and parts[1].strip() in names:
                moved.append(l if l.endswith("\n") else l + "\n")
            else:
                keep.append(l)
        if moved:
            with open(arch, "a", encoding="utf-8") as f:
                f.write("--- archived " + time.strftime("%Y-%m-%d %H:%M:%S")
                        + " ---\n")
                f.writelines(moved)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.writelines(keep)
            blog(f"rail: archived {len(moved)} lines "
                 f"({len(names)} task(s))")
        return json.dumps({"ok": True, "archived": len(moved)})

    def rail_dismiss(self, task, _cur=None):
        try:
            return self._rail_prune({task.strip()})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    def rail_clear_done(self, _cur=None):
        """Archive every job whose latest state is DONE/ERROR."""
        path = _cfg.hud_dir() / "activity.log"
        latest = {}
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for l in f:
                    parts = l.rstrip("\n").split("|")
                    if len(parts) >= 2:
                        latest[parts[1].strip()] = parts[0].strip().upper()
        except FileNotFoundError:
            return json.dumps({"ok": True, "archived": 0})
        done = {t for t, ev in latest.items() if ev in ("DONE", "ERROR")}
        try:
            return self._rail_prune(done)
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    # ---- telemetry ----
    def data(self):
        with LOCK:
            return json.dumps(SNAPSHOT)

    def refresh_now(self):
        return self.data()

    def js_log(self, msg):
        print("[js]", str(msg).encode("ascii", "replace").decode())
        return json.dumps({"ok": True})

    def js_beat(self, msg):
        """Diagnostic beacon from the live viewport (heartbeat/errors)."""
        blog("jsbeat: " + str(msg)[:200])
        return json.dumps({"ok": True})


# LOCK: every js_api method outside lock_screen.OPEN refuses while locked
lock_screen.gate_api(HostApi)
lock_screen.gate_api(PopoutApi)


_HOT_ADD = {"manifest_m": None, "names": [], "tried": {}}
_HOT_ADD_LOCK = threading.Lock()
_HOT_LAST = {}       # lane id -> mtime the hot-reload watcher last applied


def _hot_add_lanes(st, last, inject=True):
    """HOT-ADD: a lane newly listed + enabled in manifest.py (file present)
    is imported, contract-checked, registered and injected into the live
    window - no board restart. It lands in the ADD+ picker. Retries a
    failed lane only when its file changes again (no error spam).
    The manifest is re-read when it OR config.json changes, so a machine
    added from the ADD + chooser (or `argus setup`) switches its lane on
    live. inject=False (API thread): no evaluate_js, the caller's page
    gets the payloads back. Returns {lane id: payload} of lanes added."""
    with _HOT_ADD_LOCK:
        return _hot_add_locked(st, last, inject)


def _hot_add_locked(st, last, inject):
    import importlib.util
    added = {}
    mf = LANES_DIR / "manifest.py"
    try:
        cm = _cfg.CONFIG_FILE.stat().st_mtime
    except OSError:
        cm = None
    m = (mf.stat().st_mtime, cm)
    if m != st["manifest_m"]:
        spec = importlib.util.spec_from_file_location("manifest_hot", mf)
        mm = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mm)
        st["names"] = [n for n in mm.LANES
                       if getattr(mm, "ENABLE_" + n.upper(), True)]
        st["manifest_m"] = m
    known = set(_MODULE_FILES.values()) | set(_PINNED_FILES.values())
    for name in st["names"]:
        fname = f"{name}_lane.py"
        if fname in known:
            continue
        f = LANES_DIR / fname
        if not f.exists():
            continue
        fm = f.stat().st_mtime
        if st["tried"].get(name) == fm:
            continue                      # failed before, file unchanged
        st["tried"][name] = fm
        try:
            spec = importlib.util.spec_from_file_location(name + "_lane", f)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            for attr in ("LANE_ID", "TITLE", "RENDER_FN", "BODY_HTML",
                         "RENDER_JS", "CSS", "collect"):
                if not hasattr(mod, attr):
                    raise RuntimeError(f"missing required attr {attr}")
            lid = mod.LANE_ID
            if lid in INSTALLED or lid in PINNED:
                raise RuntimeError(f"LANE_ID '{lid}' already in use")
            cand = dict(INSTALLED)
            cand[lid] = mod
            try:
                verify_contracts(cand)
            except SystemExit as e:
                raise RuntimeError(f"contract: {e}")
            INSTALLED[lid] = mod
            _MODULE_FILES[lid] = fname
            last[lid] = fm
            added[lid] = fleet._payload(mod)
            if inject and _WIN is not None:
                _WIN.evaluate_js(f"addLaneLive({json.dumps(added[lid])})")
            blog(f"HOT-ADD {lid} installed live (in ADD+ picker)")
        except Exception as e:
            blog(f"HOT-ADD {name} REJECTED: {e}")
    return added


def _fleet_rescan(lid):
    """ADD + bound a one-of-a-kind lane to a machine: import it now (not in
    2s) so the page can attach it. Returns its payload or None."""
    _HOT_ADD["manifest_m"] = None
    _HOT_ADD["tried"].pop(lid, None)
    return _hot_add_lanes(_HOT_ADD, _HOT_LAST, inject=False).get(lid)


def _fleet_forget(lid):
    """A lane left the board for good: let hot-add bring it back later."""
    _MODULE_FILES.pop(lid, None)
    _HOT_ADD["tried"].pop(lid, None)
    _HOT_ADD["manifest_m"] = None


def watch_lanes():
    """Hot-reload watcher: a changed lane file re-imports, re-verifies its
    contract, and gets injected into the LIVE window. Bad edits are
    rejected and the old lane keeps running — the board never dies."""
    import importlib.util
    # Seed with boot-time mtimes: lanes were just loaded by main(), so the
    # first sighting is NOT a change. (Unseeded, every lane "hot-reloaded"
    # ~1s after boot - and that reload storm is what raced host_loop.)
    last = _HOT_LAST
    for lid, fname in list(_MODULE_FILES.items()) + \
            list(_PINNED_FILES.items()):
        try:
            last[lid] = (LANES_DIR / fname).stat().st_mtime
        except Exception:
            pass
    hot_add = _HOT_ADD
    while True:
        time.sleep(2)
        try:
            _hot_add_lanes(hot_add, last)
        except Exception as e:
            blog(f"HOT-ADD scan error (survived): {e!r}")
        try:
            fleet.watch_types()
        except Exception as e:
            blog(f"fleet type watch error (survived): {e!r}")
        for lid, fname in list(_MODULE_FILES.items()) + \
                list(_PINNED_FILES.items()):
            try:
                f = LANES_DIR / fname
                m = f.stat().st_mtime
            except Exception:
                continue
            if lid in last and m <= last[lid]:
                continue
            last[lid] = m
            try:
                spec = importlib.util.spec_from_file_location(
                    lid + "_lane_hot", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                for attr in ("LANE_ID", "TITLE", "RENDER_FN", "BODY_HTML",
                             "RENDER_JS", "CSS", "collect"):
                    if not hasattr(mod, attr):
                        raise RuntimeError(f"missing required attr {attr}")
                cand = dict(INSTALLED)
                cand[lid] = mod
                try:
                    verify_contracts(cand)
                except SystemExit as e:
                    blog(f"HOT-RELOAD {lid} REJECTED (contract): {e}")
                    continue
                is_pinned = lid in PINNED
                if is_pinned:
                    # pinned lanes are host chrome: they live in PINNED only,
                    # NEVER in INSTALLED (host_loop iterates INSTALLED)
                    if getattr(mod, "PINNED", False):
                        PINNED[lid] = mod
                    else:
                        blog(f"HOT-RELOAD {lid} REJECTED (pinned flag lost)")
                        continue
                else:
                    INSTALLED[lid] = mod
                payload = json.dumps({
                    "laneId": lid, "renderJs": mod.RENDER_JS,
                    "bodyHtml": mod.BODY_HTML, "title": mod.TITLE,
                    "css": mod.CSS})
                if _WIN is not None:
                    try:
                        fn = "pinHotReload" if is_pinned else "applyHotReload"
                        _WIN.evaluate_js(f"{fn}({payload})")
                        blog(f"HOT-RELOAD {lid} applied (live)")
                    except Exception as e:
                        blog(f"HOT-RELOAD {lid} JS inject failed: {e}")
                print(f"[hot-reload] {lid} applied")
            except Exception as e:
                blog(f"HOT-RELOAD {lid} REJECTED: {e}")
                print(f"[hot-reload] {lid} rejected: {e}")


def _wake_watch(lid, host, timeout=90):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if tcp_alive(host):
            WAKE_STATES[lid] = {"state": "alive",
                                "since": f"{int(time.time()-t0)}s"}
            print(f"[board] {lid} host {host} is UP after "
                  f"{int(time.time()-t0)}s")
            return
        time.sleep(3)
    WAKE_STATES[lid] = {"state": "failed", "since": f">{timeout}s"}
    print(f"[board] {lid} host {host} never answered in {timeout}s")


def host_loop():
    """Telemetry pump. MUST NOT die: if it does, SNAPSHOT stays {"ts":0},
    data() still answers, render() runs on empty lanes and every tile
    sits at its boot placeholder with zero errors anywhere (2026-12-04
    root cause: watch_lanes inserted a key into INSTALLED mid-iteration
    -> 'dictionary changed size during iteration' killed this thread
    silently under pythonw)."""
    beat = 0
    last_err = {}      # lid -> last error text (log on CHANGE, not every 2s)
    slow_at = {}       # lid -> last time a slow collect was logged
    while True:
        try:
            snap = {"ts": time.time()}
            # iterate a COPY - watch_lanes mutates INSTALLED concurrently
            for lid, lane in list(INSTALLED.items()):
                t0 = time.time()
                try:
                    snap[lid] = lane.collect({})
                    if last_err.pop(lid, None) is not None:
                        blog(f"host: lane {lid} collect recovered")
                except Exception as e:
                    snap[lid] = {"_err": str(e)}
                    if last_err.get(lid) != str(e):
                        last_err[lid] = str(e)
                        blog(f"host: lane {lid} collect FAILED: {e!r}")
                dt = time.time() - t0
                if dt > 4 and time.time() - slow_at.get(lid, 0) > 300:
                    slow_at[lid] = time.time()
                    blog(f"host: WARN lane {lid} collect slow ({dt:.1f}s) "
                         "- tile data lags; check host/SSH")
            with LOCK:
                SNAPSHOT.update(snap)
            beat += 1
            if beat == 1 or beat % 150 == 0:     # first pass + ~every 5min
                blog(f"host: pulse {beat} lanes="
                     + ",".join(k for k in snap if k != "ts"))
        except Exception as e:
            blog(f"host: loop error (survived): {e!r}")
        time.sleep(2)


class _GlassNotReady(Exception):
    """The WinForms form exists but pywebview has not parented its WebView2
    control yet. Retry, don't give up (0.1.0 gave up here = no glass)."""


_GLASS = {"mode": None, "env": None}
_OPAQUE_BG = (255, 8, 7, 12)       # the theme's near-black, not DWM's grey


def _glass_env():
    """What decides whether DWM can draw acrylic at all on THIS PC.
    0.1.2 assumed the owner's Windows: on a PC with Transparency effects
    off (or energy saver on) DWM accepts the backdrop and then paints its
    solid grey fallback, so the board looked flat grey, no error anywhere."""
    import sys as _s
    env = {"build": 0, "transparency": None, "saver": None}
    try:
        env["build"] = _s.getwindowsversion().build
    except Exception:
        pass
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            env["transparency"] = bool(winreg.QueryValueEx(k, "EnableTransparency")[0])
    except FileNotFoundError:
        env["transparency"] = True          # never set = Windows default (on)
    except Exception:
        pass
    try:
        import ctypes

        class SPS(ctypes.Structure):
            _fields_ = [("ac", ctypes.c_ubyte), ("bat", ctypes.c_ubyte),
                        ("pct", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                        ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
        ps = SPS()
        if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(ps)):
            env["saver"] = bool(ps.saver & 1)
    except Exception:
        pass
    env["ok"] = env["transparency"] is not False and not env["saver"]
    return env


def _glass_watch():
    """Re-apply when the user flips Transparency effects / energy saver,
    so the fix the WARN line suggests works without a restart."""
    while True:
        time.sleep(30)
        try:
            if _GLASS["mode"] is None or _WIN is None:
                continue
            env = _glass_env()
            if env["ok"] != (_GLASS["env"] or {}).get("ok"):
                blog("glass: Windows transparency setting changed, re-applying")
                _apply_glass(_WIN)
        except Exception as e:
            blog(f"glass: watch error (survived): {e!r}")


def _apply_glass(win):
    """Acrylic desktop blur: WebView2 transparent + DWM backdrop.
    Win11 22H2+: DWMWA_SYSTEMBACKDROP_TYPE=3 (acrylic).
    Older: SetWindowCompositionAttribute acrylic fallback.
    No WS_EX_LAYERED - it fights DWM backdrops."""
    import clr
    import ctypes
    from ctypes import wintypes
    try:
        clr.AddReference("System.Drawing")
        from System.Drawing import Color
        from System import Action

        def find_wv2(ctrl, found):
            if "WebView2" in (ctrl.GetType().FullName or ""):
                found.append(ctrl)
                return
            try:
                for c in ctrl.Controls:
                    find_wv2(c, found)
            except Exception:
                pass

        found = []
        find_wv2(win.native, found)
        if not found:
            raise _GlassNotReady("no WebView2 control yet")
        wv = found[0]

        env = _glass_env()
        first = _GLASS["env"] is None
        _GLASS["env"] = env
        if first:
            blog(f"glass: Windows build {env['build'] or '?'}, transparency effects "
                 + {True: "ON", False: "OFF", None: "unknown"}[env["transparency"]]
                 + ", energy saver " + {True: "ON", False: "off", None: "unknown"}[env["saver"]])
        if not env["ok"]:
            # DWM would only paint its flat grey fallback: go solid dark
            # on purpose instead, and say how to get the glass.
            def ui_opaque():
                wv.DefaultBackgroundColor = Color.FromArgb(*_OPAQUE_BG)
                win.native.BackColor = Color.FromArgb(*_OPAQUE_BG)
            wv.Invoke(Action(ui_opaque))
            why = ("Transparency effects are OFF (Settings > Personalization > "
                   "Colors > Transparency effects)" if env["transparency"] is False
                   else "energy saver is ON (it turns Windows transparency off)")
            blog(f"glass: WARN no acrylic - Windows {why}. Solid dark background "
                 "instead; flip it and the glass comes back within 30s.")
            _GLASS["mode"] = "opaque"
            return

        def ui():
            wv.DefaultBackgroundColor = Color.FromArgb(0, 0, 0, 0)
            win.native.BackColor = Color.Black   # black = glass under DWM
        wv.Invoke(Action(ui))

        hwnd = wintypes.HWND(win.native.Handle.ToInt64())
        u, dwm = ctypes.windll.user32, ctypes.windll.dwmapi

        # strip the old layered flag if a previous run set it
        GWL_EXSTYLE, WS_EX_LAYERED = -20, 0x00080000
        st = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u.SetWindowLongW(hwnd, GWL_EXSTYLE, st & ~WS_EX_LAYERED)

        class MARGINS(ctypes.Structure):
            _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int),
                        ("t", ctypes.c_int), ("b", ctypes.c_int)]
        dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(MARGINS(-1, -1, -1, -1)))

        dark = ctypes.c_int(1)
        # dark title bar: attribute 20 from build 18985, 19 before that
        dwm.DwmSetWindowAttribute(hwnd, 20 if env["build"] >= 18985 else 19,
                                  ctypes.byref(dark), 4)
        bd = ctypes.c_int(3)                                         # 3 = acrylic
        hr = dwm.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(bd), 4)

        how = "DWM system backdrop"
        if hr != 0:   # pre-22H2 fallback: legacy acrylic accent
            how = "legacy accent (pre-22H2)"
            class ACCENT(ctypes.Structure):
                _fields_ = [("state", ctypes.c_int), ("flags", ctypes.c_int),
                            ("color", ctypes.c_uint), ("anim", ctypes.c_int)]
            class WCAD(ctypes.Structure):
                _fields_ = [("attr", ctypes.c_int), ("data", ctypes.c_void_p),
                            ("size", ctypes.c_size_t)]
            # GradientColor is ABGR: 0x99 alpha, near-black with a red lean
            acc = ACCENT(4, 2, 0x990806 | (0x99 << 24), 0)
            d = WCAD(19, ctypes.cast(ctypes.pointer(acc), ctypes.c_void_p),
                     ctypes.sizeof(acc))
            ok2 = u.SetWindowCompositionAttribute(hwnd, ctypes.byref(d))
            if not ok2:
                how += " FAILED too - window stays opaque"
        _GLASS["mode"] = "glass"
        blog(f"glass: acrylic applied via {how} (dwm hr={hr & 0xFFFFFFFF:08X})")
    except _GlassNotReady:
        raise   # quiet: the retry loop polls again in 0.5s
    except Exception as e:
        blog(f"glass: attempt failed: {e}")
        raise   # let the retry loop decide - do NOT eat this


def _focus_watch(get_hwnd):
    """0.1.1 diagnostics: log FOCUS STEAL when the board loses the foreground
    and gets it back within 2s, i.e. something flashed in front of it (a
    console window, a toast, a helper). Names the process + window, so the
    thief shows up in CONSOLE. Normal alt-tabbing (gone >2s) is not logged."""
    import ctypes
    from ctypes import wintypes as wt
    u, k = ctypes.windll.user32, ctypes.windll.kernel32
    u.GetForegroundWindow.restype = wt.HWND
    u.GetAncestor.restype = wt.HWND
    u.GetAncestor.argtypes = (wt.HWND, ctypes.c_uint)
    k.OpenProcess.restype = wt.HANDLE

    def who(h):
        pid = wt.DWORD(0)
        u.GetWindowThreadProcessId(h, ctypes.byref(pid))
        name = "?"
        hp = k.OpenProcess(0x1000, False, pid.value)   # QUERY_LIMITED_INFO
        if hp:
            buf = ctypes.create_unicode_buffer(520)
            n = wt.DWORD(520)
            if k.QueryFullProcessImageNameW(hp, 0, buf, ctypes.byref(n)):
                name = buf.value.rsplit("\\", 1)[-1]
            k.CloseHandle(hp)
        t = ctypes.create_unicode_buffer(80)
        u.GetWindowTextW(h, t, 80)
        c = ctypes.create_unicode_buffer(80)
        u.GetClassNameW(h, c, 80)
        return f"{name} pid={pid.value} class={c.value!r} title={t.value!r}"

    board = None
    for _ in range(120):
        board = get_hwnd()
        if board:
            break
        time.sleep(0.5)
    if not board:
        return
    had, away, thief, n = False, None, None, 0
    while True:
        try:
            fg = u.GetForegroundWindow()
            mine = bool(fg) and (u.GetAncestor(fg, 2) or fg) == board  # GA_ROOT
            now = time.time()
            if mine:
                if away is not None and now - away <= 2.0 and n < 200:
                    n += 1
                    blog(f"FOCUS STEAL ({now - away:.2f}s): {thief}")
                had, away, thief = True, None, None
            elif had and away is None:
                away = now
                thief = who(fg) if fg else "nothing (desktop)"
            elif away is not None and now - away > 2.0:
                had, away, thief = False, None, None   # user switched away
        except Exception:
            pass
        time.sleep(0.1)


def _start_pocket():
    """ARGUS POCKET (optional phone view). Its thread idles until the user
    runs POCKET -> SET UP; a failure here never stops the board."""
    def snap():
        with LOCK:
            return dict(SNAPSHOT)

    def warn():          # lane -> sev of the rulebook alarms active right now
        rules = {r["id"]: r for r in _rules()}
        out = {}
        for rid in list(_round_state["active"]):
            r = rules.get(rid)
            if r:
                out[r["lane"]] = ("error" if "error" in (r["sev"], out.get(r["lane"]))
                                  else "warn")
        return out
    try:
        pocket.configure(log=blog, snapshot=snap, lanes=lambda: dict(INSTALLED),
                         active_alarms=warn, boot_ts=BOOT_TS)
        pocket.start()
    except Exception as e:
        blog(f"pocket: NOT started: {e!r}")


def main():
    global INSTALLED, _LIVE_BOARD
    _LIVE_BOARD = True     # real board: rounds journal + rail + toast
    _install_journal_capture()   # print()/tracebacks -> CONSOLE (pythonw has no stdout)
    term_dock.set_logger(blog)
    lock_screen.configure(log=blog, report=_round_report,
                          on_lock=lambda: threading.Timer(0.05, _close_popout).start())
    lumo_uplink.configure(log=blog)
    try:   # LOCAL AI (Ollama) = uplink target "local"; read-only, see local_ai.py
        import local_ai

        def _ai_snap():
            with LOCK:
                return dict(SNAPSHOT)

        def _ai_console(n):
            with BOARD_LOCK:
                return [l for _, l in list(BOARD_LOG)[-n:]]
        local_ai.configure(log=blog, snapshot=_ai_snap, console=_ai_console)
    except Exception as e:
        blog(f"local-ai: NOT wired: {e!r}")
    blog(f"board: boot pid={__import__('os').getpid()}")
    board_reboot.on_boot(log=blog)   # closes the rail job a REBOOT BOARD opened
    INSTALLED = load_installed()
    fleet.boot_lanes(INSTALLED)        # ADD + lanes from config.json
    verify_contracts(INSTALLED)
    fleet.configure(installed=lambda: INSTALLED, load_state=load_state,
                    save_state=save_state, load_layout=load_layout,
                    verify=verify_contracts, log=blog, win=lambda: _WIN,
                    rescan=_fleet_rescan, forget_module=_fleet_forget)
    html = compose(INSTALLED)

    threading.Thread(target=host_loop, daemon=True).start()
    threading.Thread(target=_round_loop, daemon=True).start()
    threading.Thread(target=_sentry_loop, daemon=True).start()
    _start_pocket()

    api = HostApi()
    global _WIN
    _WIN = webview.create_window(
        "ARGUS HUD " + _cfg.version_label(), html=html, js_api=api,
        width=1190, height=760, background_color="#000000")
    threading.Thread(target=watch_lanes, daemon=True).start()
    blog("hot-reload watcher armed")

    def _glass_when_ready():
        # retry until the REAL WinForms handle exists (native is not
        # enough - IsHandleCreated is the true readiness signal)
        # 0.1.1: _apply_glass RAISES until the WebView2 child exists (it
        # used to log "no WebView2 control found" and return, so this loop
        # thought it was done and the window stayed opaque all session).
        last = None
        for i in range(60):
            try:
                if _WIN is not None and _WIN.native is not None:
                    try:
                        if _WIN.native.IsHandleCreated:
                            _apply_glass(_WIN)
                            return
                    except AttributeError:
                        pass   # not a WinForms native - try anyway
                    _apply_glass(_WIN)
                    return
            except Exception as e:
                last = e
            time.sleep(0.5)
        blog(f"glass: GAVE UP after 30s, window stays opaque - last: {last!r}")

    threading.Thread(target=_glass_when_ready, daemon=True).start()
    threading.Thread(target=_glass_watch, daemon=True, name="glass-watch").start()

    def _board_hwnd():
        try:
            if _WIN is not None and _WIN.native is not None \
                    and _WIN.native.IsHandleCreated:
                return int(_WIN.native.Handle.ToInt64())
        except Exception:
            return None
        return None
    threading.Thread(target=_focus_watch, args=(_board_hwnd,),
                     daemon=True).start()

    def _taskbar_when_ready():
        # stamp the Argus identity onto the real window once it exists
        for _ in range(60):
            h = _board_hwnd()
            if h:
                bad = argus_taskbar.stamp_window(
                    h, _cfg.ICON, _cfg.SCRIPTS_DIR / "launch-argus.ps1")
                blog("taskbar: identity stamped" if not bad
                     else f"taskbar: partial - {bad}")
                return
            time.sleep(0.5)
        blog("taskbar: GAVE UP, no window handle after 30s")
    threading.Thread(target=_taskbar_when_ready, daemon=True,
                     name="taskbar-id").start()
    argus_taskbar.set_process_aumid()   # before the window is created
    webview.start(icon=str(_cfg.ICON))
    print("prototype window closed")


if __name__ == "__main__":
    main()
