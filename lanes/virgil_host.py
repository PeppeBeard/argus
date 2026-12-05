"""virgil_host: keeps VIRGIL (local_ai.py) hot-reloadable.

This file is the stable part and should rarely change; it is NOT reloaded.
local_ai.configure() hands itself to boot() once at board start. A watcher
thread then polls local_ai.py. On a save it loads the file into a FRESH
module object (not importlib.reload, which would rewrite the live module's
globals under its running threads):

  1. load fails (syntax error, import error)  -> REJECTED, old VIRGIL keeps
     running untouched
  2. load works -> new.adopt(old) carries the shared state (model lock,
     stats, round schedule, take-loop file position), old._STOP is set so
     its loops exit at their next wait, sys.modules is swapped, and
     new._wire() starts fresh loops and re-registers the uplink target.

Composer needs no change: it still does `import local_ai; local_ai.configure(...)`.
"""
import importlib.util
import sys
import threading
import time
import traceback
from pathlib import Path

PATH = Path(__file__).with_name("local_ai.py")
POLL = 3            # seconds between mtime checks
SETTLE = 1.5        # file must be unchanged this long (editors save in bursts)

_H = {"mod": None, "cfg": None, "mtime": None, "thread": None, "gen": 1}


def _log(msg):
    try:
        (_H["cfg"] or {}).get("log", print)(msg)
    except Exception:
        pass


def _mtime():
    try:
        return PATH.stat().st_mtime
    except OSError:
        return None


def boot(mod, log=None, snapshot=None, console=None):
    """Called once by local_ai.configure(). Later calls just re-wire."""
    _H["cfg"] = {"log": log or print, "snapshot": snapshot, "console": console}
    _H["mod"] = mod
    _H["mtime"] = _mtime()
    mod._wire(**_H["cfg"])
    t = _H["thread"]
    if t is None or not t.is_alive():
        t = threading.Thread(target=_watch, daemon=True, name="virgil-reload")
        _H["thread"] = t
        t.start()
        _log("virgil: hot-reload armed (save local_ai.py to swap VIRGIL live)")


def _load_fresh():
    spec = importlib.util.spec_from_file_location("local_ai", PATH)
    new = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(new)          # raises on any error
    for need in ("_wire", "adopt", "_STOP"):
        if not hasattr(new, need):
            raise RuntimeError(f"local_ai.py has no {need}; not hot-reloadable")
    return new


def reload_now():
    old = _H["mod"]
    try:
        new = _load_fresh()
    except Exception as e:
        last = traceback.format_exception_only(type(e), e)[-1].strip()
        _log(f"HOT-RELOAD virgil REJECTED, old VIRGIL stays on watch: {last}")
        return False
    new.adopt(old)
    old._STOP.set()
    sys.modules["local_ai"] = new
    _H["mod"] = new
    _H["gen"] += 1
    try:
        new._wire(**_H["cfg"])
    except Exception as e:
        _log(f"HOT-RELOAD virgil wired with error: {e!r}")
        return False
    _log(f"HOT-RELOAD virgil applied (live, gen {_H['gen']})")
    return True


def _watch():
    while True:
        time.sleep(POLL)
        try:
            m = _mtime()
            if m is None or m == _H["mtime"]:
                continue
            time.sleep(SETTLE)
            if _mtime() != m:
                continue                  # still being written
            _H["mtime"] = m
            reload_now()
        except Exception as e:
            _log(f"virgil-reload watcher error: {e!r}")
