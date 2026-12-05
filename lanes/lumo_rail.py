"""LUMO RAIL backend - timestamps, ACKs and safe pruning for the tabbed rail.

Not a lane. A mixin (RailApi) that rides on lumo_uplink.UplinkApi, so it
reaches HostApi without touching the composer. The rail UI itself lives in
lumo_lane.py and sorts activity.log lines into three tabs:

  CHAT    UPLINK / LUMO REPLY / LOCAL AI lines, as bubbles per target
  ALERTS  ARGUS ROUND / SENTRY WARN+ERROR lines, ACK-able
  JOBS    everything else (Lumo's task tree)

activity.log lines carry no time (EVENT|TASK|msg, and several writers and
readers depend on that format), so this module STAMPS them instead: every
line gets the time it was first seen, kept in .lumo-hud\\rail_stamps.json.
Identical lines are told apart by occurrence order. Lines that were already
in the log when stamping started have no time (the rail says so).

ACKs live in .lumo-hud\\rail_state.json (alert key -> ack time). An alert is
acked until it fires again after the ack.

SECURITY: every method is behind the login lock (@lock_screen.gate, and
gate_api() would gate them anyway). Read-only except: acks, and archiving
JOB/ALERT lines to .lumo-hud\\archive (chat lines are never pruned here).
"""
import json
import threading
import time
from pathlib import Path

import lock_screen

import argus_config as _cfg
HUD = _cfg.hud_dir()
ACTIVITY = HUD / "activity.log"
STAMPS = HUD / "rail_stamps.json"
STATE = HUD / "rail_state.json"
ARCHIVE = HUD / "archive" / "activity_archive.log"

FEED_LINES = 1500                 # lines handed to the rail (newest)
CHAT_TASKS = {"UPLINK", "LUMO REPLY", "LOCAL AI", "VIRGIL", "VIRGIL BRIEF"}
ALERT_PREFIX = ("ARGUS ROUND", "ARGUS SENTRY", "VIRGIL ALERT",
                "OVERWATCH ROUND", "OVERWATCH SENTRY")   # old lines still in the log

_LOCK = threading.Lock()
_MEM = {"stamps": None, "state": None}


def _task_of(line):
    p = line.split("|")
    return p[1].strip() if len(p) >= 3 else ""


def is_chat(task):
    return task in CHAT_TASKS


def is_alert(task):
    return task.startswith(ALERT_PREFIX)


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read_lines():
    try:
        with open(ACTIVITY, "r", encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\r\n") for l in f if l.strip()]
    except FileNotFoundError:
        return []


def stamp(lines, now=None):
    """-> list of first-seen times (None = before stamping began), one per
    line. Updates + persists the stamp book. Pure enough to test: pass
    `now`, and point STAMPS somewhere else."""
    now = time.time() if now is None else now
    with _LOCK:
        if _MEM["stamps"] is None:
            book = _read_json(STAMPS, None)
            fresh = book is None
            _MEM["stamps"] = {"book": (book or {}).get("book", {}),
                              "fresh": fresh}
        mem = _MEM["stamps"]
        book = mem["book"]
        first_run = mem["fresh"]
        seen = {}
        out = []
        changed = False
        for l in lines:
            k = seen.get(l, 0)
            seen[l] = k + 1
            lst = book.setdefault(l, [])
            if k >= len(lst):
                lst.append(None if first_run else now)
                changed = True
            out.append(lst[k])
        # lines that left the log (pruned / archived): keep the NEWEST stamps
        for l in list(book):
            n = seen.get(l, 0)
            if n == 0:
                del book[l]
                changed = True
            elif len(book[l]) > n:
                book[l] = book[l][-n:]
                changed = True
        if first_run:
            mem["fresh"] = False
            changed = True
        if changed:
            try:
                _write_json(STAMPS, {"v": 1, "book": book})
            except Exception:
                pass
        return out


def _state():
    if _MEM["state"] is None:
        st = _read_json(STATE, {})
        st.setdefault("acks", {})
        _MEM["state"] = st
    return _MEM["state"]


def ack(keys, now=None):
    now = time.time() if now is None else now
    if isinstance(keys, str):
        keys = [keys]
    with _LOCK:
        st = _state()
        for k in keys or []:
            k = str(k)[:400]
            if k:
                st["acks"][k] = now
        # forget acks for alerts that left the log long ago (30 days)
        cut = now - 30 * 86400
        st["acks"] = {k: v for k, v in st["acks"].items() if v >= cut}
        _write_json(STATE, st)
        return dict(st["acks"])


def acks():
    with _LOCK:
        return dict(_state()["acks"])


def feed():
    lines = _read_lines()
    ts = stamp(lines)
    lines, ts = lines[-FEED_LINES:], ts[-FEED_LINES:]
    return {"ok": True, "lines": lines, "ts": ts, "acks": acks(),
            "now": time.time()}


def archive_lines(predicate, why):
    """Move lines matching predicate(line) out of activity.log into the
    archive. Never touches chat lines."""
    with _LOCK:
        try:
            with open(ACTIVITY, "r", encoding="utf-8", errors="replace") as f:
                raw = f.readlines()
        except FileNotFoundError:
            return 0
        keep, moved = [], []
        for l in raw:
            s = l.rstrip("\r\n")
            if s.strip() and not is_chat(_task_of(s)) and predicate(s):
                moved.append(s + "\n")
            else:
                keep.append(l)
        if not moved:
            return 0
        ARCHIVE.parent.mkdir(parents=True, exist_ok=True)
        with open(ARCHIVE, "a", encoding="utf-8") as f:
            f.write("--- archived " + time.strftime("%Y-%m-%d %H:%M:%S")
                    + f" ({why}) ---\n")
            f.writelines(moved)
        with open(ACTIVITY, "w", encoding="utf-8", newline="") as f:
            f.writelines(keep)
        return len(moved)


def _names(arg):
    if isinstance(arg, str):
        try:
            arg = json.loads(arg)
        except Exception:
            arg = [arg]
    return {str(x).strip() for x in (arg or []) if str(x).strip()}


# ----------------------------------------------------------- js bridge ---
class RailApi:
    """Mixed into HostApi via lumo_uplink.UplinkApi. Gated like the uplink."""

    @lock_screen.gate
    def rail_feed(self, _cur=None):
        try:
            return json.dumps(feed())
        except Exception as e:
            return json.dumps({"ok": False, "err": f"{type(e).__name__}: {e}"})

    @lock_screen.gate
    def rail_ack(self, keys, _cur=None):
        try:
            return json.dumps({"ok": True, "acks": ack(sorted(_names(keys)))})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    @lock_screen.gate
    def rail_drop_jobs(self, names, _cur=None):
        """Archive whole JOB tasks (never chat, never alerts)."""
        try:
            ns = {n for n in _names(names) if not is_chat(n) and not is_alert(n)}
            n = archive_lines(lambda s: _task_of(s) in ns, "jobs cleared")
            return json.dumps({"ok": True, "archived": n})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})

    @lock_screen.gate
    def rail_drop_alert_history(self, texts, _cur=None):
        """Archive alert lines whose message is in `texts` (acked/cleared
        groups the UI chose) plus their CLEARED lines."""
        try:
            want = _names(texts)

            def hit(s):
                p = s.split("|")
                if len(p) < 3 or not is_alert(p[1].strip()):
                    return False
                msg = "|".join(p[2:]).strip()
                if msg.startswith("CLEARED: "):
                    msg = msg[9:].strip()
                return msg in want
            n = archive_lines(hit, "alert history cleared")
            return json.dumps({"ok": True, "archived": n})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)})
