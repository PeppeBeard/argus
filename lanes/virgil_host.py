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

LAST GOOD COPY (self-check): once the running local_ai passed VIRGIL's
self-check, mark_good() keeps its exact source in
%APPDATA%\\Argus\\state\\virgil-lastgood\\local_ai.py (private, never the repo).
rollback() loads that copy into a fresh module and swaps it in the same
way as a hot reload. The file on disk is never written: the next save of
local_ai.py hot-reloads as usual.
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

_H = {"mod": None, "cfg": None, "mtime": None, "thread": None, "gen": 1,
      "src": None, "rolled_back": None}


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
    try:
        _H["src"] = PATH.read_text(encoding="utf-8")
    except OSError:
        _H["src"] = None
    mod._wire(**_H["cfg"])
    t = _H["thread"]
    if t is None or not t.is_alive():
        t = threading.Thread(target=_watch, daemon=True, name="virgil-reload")
        _H["thread"] = t
        t.start()
        _log("virgil: hot-reload armed (save local_ai.py to swap VIRGIL live)")


def _load_fresh(path=PATH):
    spec = importlib.util.spec_from_file_location("local_ai", path)
    new = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(new)          # raises on any error
    for need in ("_wire", "adopt", "_STOP"):
        if not hasattr(new, need):
            raise RuntimeError(f"local_ai.py has no {need}; not hot-reloadable")
    return new


def reload_now():
    try:
        src = PATH.read_text(encoding="utf-8")
        new = _load_fresh()
    except Exception as e:
        last = traceback.format_exception_only(type(e), e)[-1].strip()
        _log(f"HOT-RELOAD virgil REJECTED, old VIRGIL stays on watch: {last}")
        return False
    if not _swap(new, src):
        return False
    _log(f"HOT-RELOAD virgil applied (live, gen {_H['gen']})")
    return True


def _swap(new, src):
    old = _H["mod"]
    new.adopt(old)
    old._STOP.set()
    sys.modules["local_ai"] = new
    _H["mod"] = new
    _H["src"] = src
    _H["gen"] += 1
    try:
        new._wire(**_H["cfg"])
    except Exception as e:
        _log(f"HOT-RELOAD virgil wired with error: {e!r}")
        return False
    return True


def _lastgood():
    import argus_config
    return argus_config.STATE_DIR / "virgil-lastgood" / "local_ai.py"


def mark_good():
    """The running local_ai passed a self-check: keep its exact source."""
    src = _H.get("src")
    if not src:
        return False
    p = _lastgood()
    try:
        if p.is_file() and p.read_text(encoding="utf-8") == src:
            return True
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(src, encoding="utf-8")
        tmp.replace(p)
        _log("virgil: last-good copy saved")
        return True
    except OSError as e:
        _log(f"virgil: last-good save failed: {e!r}")
        return False


def has_last_good():
    p = _lastgood()
    return p.is_file() and p.read_text(encoding="utf-8") != _H.get("src")


def rollback(reason=""):
    """Swap the last-good copy in, live. Returns True when it ran."""
    p = _lastgood()
    if not p.is_file():
        _log("virgil ROLLBACK skipped: no last-good copy yet")
        return False
    try:
        src = p.read_text(encoding="utf-8")
        if src == _H.get("src"):
            _log("virgil ROLLBACK skipped: already running the last-good copy")
            return False
        new = _load_fresh(p)
    except Exception as e:
        last = traceback.format_exception_only(type(e), e)[-1].strip()
        _log(f"virgil ROLLBACK failed, current VIRGIL stays: {last}")
        return False
    if not _swap(new, src):
        return False
    _H["rolled_back"] = time.time()
    _log(f"virgil ROLLED BACK to the last-good copy (gen {_H['gen']}): {reason}")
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
