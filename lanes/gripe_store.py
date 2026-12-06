"""G.R.I.P.E. store - "Generally Reasonable Ideas, Please Execute". VIRGIL's to-do list for the
owner, shared by local_ai.py (adds) and gripe_lane.py (shows, ticks off).

GROUNDED BY CONSTRUCTION. An item gets in only two ways:
  * add_alarm(): a real rulebook alarm line from activity.log (the take
    loop parses it in Python; the model only words the "what to do" line).
    The alarm text rides along as the item's "why", so every gripe points at
    the reading that caused it.
  * add_owner(): the owner typed /gripe <text> in VIRGIL's chat.
  * add_self(): VIRGIL's hourly self-check found a fault it may not fix
    itself (virgil_selfcheck.py); the evidence is the "why".
Notes, chat summaries and learned memory can never create a gripe.

Private: %APPDATA%\\Argus\\gripe.json (never in the repo). Same alarm firing
again bumps the open item (seen N times, last seen) instead of piling up.
Done / dismissed items stay KEEP_CLOSED_DAYS for the record, then drop.
"""
import datetime
import json
import re
import threading
import uuid

import argus_config as _cfg

FILE = _cfg.HOME / "gripe.json"
MAX_OPEN = 40
KEEP_CLOSED_DAYS = 7
TEXT_MAX = 200
_LOCK = threading.Lock()
STATES = ("open", "done", "dismissed")


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def _clean(s, n=TEXT_MAX):
    s = " ".join(str(s or "").split())
    return "".join(ch for ch in s if ch.isprintable())[:n]


def alarm_key(alarm):
    """Same alarm with other numbers = same gripe ('NAS 71C' == 'NAS 74C')."""
    return re.sub(r"\d+([.,]\d+)?", "#", _clean(alarm).lower())[:160]


def _load():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        items = d.get("items") if isinstance(d, dict) else None
        return [i for i in (items or []) if isinstance(i, dict) and i.get("id")]
    except Exception:
        return []


def _save(items):
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_name(FILE.name + ".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(FILE)


def _prune(items):
    cut = (datetime.datetime.now()
           - datetime.timedelta(days=KEEP_CLOSED_DAYS)).isoformat()
    items = [i for i in items
             if i.get("state") == "open" or i.get("closed", "") >= cut]
    opened = [i for i in items if i.get("state") == "open"]
    if len(opened) > MAX_OPEN:                 # oldest open ones go first
        drop = {i["id"] for i in sorted(opened, key=lambda i: i.get("ts", ""))
                [:len(opened) - MAX_OPEN]}
        items = [i for i in items if i["id"] not in drop]
    return items


def items():
    with _LOCK:
        return _load()


def add_alarm(sev, alarm, do=None):
    """A rulebook alarm fired. Returns the item (new or bumped)."""
    alarm = _clean(alarm)
    if not alarm:
        return None
    key = alarm_key(alarm)
    do = _clean(do) or f"look into it: {alarm[:120]}"
    with _LOCK:
        its = _load()
        for i in its:
            if i.get("key") == key and i.get("state") == "open":
                i["seen"] = int(i.get("seen", 1)) + 1
                i["last"] = _now()
                i["why"] = alarm
                i["sev"] = sev
                if do and not do.startswith("look into it:"):
                    i["text"] = do
                _save(its)
                return i
        it = {"id": uuid.uuid4().hex[:8], "src": "alarm", "sev": sev,
              "key": key, "text": do, "why": alarm, "ts": _now(),
              "last": _now(), "seen": 1, "state": "open"}
        its.append(it)
        _save(_prune(its))
        return it


def add_owner(text):
    text = _clean(text)
    if not text:
        return None
    with _LOCK:
        its = _load()
        for i in its:
            if i.get("state") == "open" and i.get("text", "").lower() == text.lower():
                return i
        it = {"id": uuid.uuid4().hex[:8], "src": "owner", "sev": "INFO",
              "key": "", "text": text, "why": "you added it", "ts": _now(),
              "last": _now(), "seen": 1, "state": "open"}
        its.append(it)
        _save(_prune(its))
        return it


def add_self(check, text, why):
    """VIRGIL's self-check found something it can't fix itself. One open item
    per check id: the same finding again bumps it (seen N, newest evidence)."""
    text, why = _clean(text), _clean(why)
    check = re.sub(r"[^a-z0-9_.-]", "", str(check or "").lower())[:40]
    if not (text and check):
        return None
    key = "self:" + check
    with _LOCK:
        its = _load()
        for i in its:
            if i.get("key") == key and i.get("state") == "open":
                i["seen"] = int(i.get("seen", 1)) + 1
                i["last"] = _now()
                i["why"] = why
                i["text"] = text
                _save(its)
                return i
        it = {"id": uuid.uuid4().hex[:8], "src": "self", "sev": "WARN",
              "key": key, "text": text, "why": why, "ts": _now(),
              "last": _now(), "seen": 1, "state": "open"}
        its.append(it)
        _save(_prune(its))
        return it


def set_state(item_id, state):
    if state not in STATES:
        return False
    with _LOCK:
        its = _load()
        for i in its:
            if i["id"] == str(item_id):
                i["state"] = state
                if state == "open":
                    i.pop("closed", None)
                else:
                    i["closed"] = _now()
                _save(_prune(its))
                return True
    return False


def resolve(item_id, note):
    """Close an OPEN [alarm] item as done with a 'resolved: ...' note (VIRGIL's
    auto-close). Owner and self items are never touched here."""
    with _LOCK:
        its = _load()
        for i in its:
            if (i["id"] == str(item_id) and i.get("state") == "open"
                    and i.get("src") == "alarm"):
                i["state"] = "done"
                i["closed"] = _now()
                i["resolved"] = _clean(note)
                _save(_prune(its))
                return True
    return False


def clear_closed():
    with _LOCK:
        its = _load()
        keep = [i for i in its if i.get("state") == "open"]
        _save(keep)
        return len(its) - len(keep)
