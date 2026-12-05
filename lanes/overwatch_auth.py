"""ARGUS AUTH - the board's own accounts (portable: no Windows Hello,
no OS accounts). Used by the composer's lock screen.

Passwords are never stored: users.json keeps a random salt + scrypt hash
(N=2**15, r=8, p=1, 32 bytes) per account. Compare is constant-time.
Accounts are managed ONLY from a terminal with overwatch-user.py, where the
password is typed into getpass - it never passes through the board or chat.

The lock is in the HOST, not just on screen: while locked, the composer
refuses terminal, power, panel and layout calls (lock_screen.gate_api).
Monitoring, sentry and alarms keep running behind the lock.
"""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

USERS_FILE = Path(os.environ.get("ARGUS_HOME") or Path(os.environ.get("APPDATA", Path.home())) / "Argus") / "auth" / "users.json"
IDLE_LOCK_S = 15 * 60          # auto-lock after this much UI inactivity
MAX_FREE_TRIES = 5             # then each failure adds a growing delay
N, R, P, DKLEN = 2 ** 15, 8, 1, 32
_USER_OK = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
               "0123456789._-")

_LOCK = threading.Lock()
_S = {"user": None, "since": 0.0, "touch": 0.0, "fails": 0,
      "wait_until": 0.0, "reason": "boot"}


def _hash(pw, salt):
    return hashlib.scrypt(pw.encode("utf-8"), salt=salt, n=N, r=R, p=P,
                          dklen=DKLEN, maxmem=64 * 1024 * 1024)


def load_users():
    try:
        return json.loads(USERS_FILE.read_text(encoding="utf-8")).get("users", {})
    except FileNotFoundError:
        return {}


_ACC = {"key": None, "val": "none"}


def accounts():
    """'none' (no users.json, or no users in it: the lock is OFF - first
    run must never lock the owner out), 'ok', or 'bad' (unreadable/corrupt:
    fail CLOSED). Cached on the file's mtime+size; cheap to call often."""
    try:
        st = USERS_FILE.stat()
        key = (st.st_mtime_ns, st.st_size)
    except FileNotFoundError:
        return "none"
    except OSError:
        return "bad"
    if key != _ACC["key"]:
        try:
            _ACC["val"] = "ok" if load_users() else "none"
        except Exception:
            _ACC["val"] = "bad"
        _ACC["key"] = key
    return _ACC["val"]


def save_users(users):
    USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = USERS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": "scrypt-v1", "users": users},
                              indent=1), encoding="utf-8")
    os.replace(tmp, USERS_FILE)


def make_record(pw):
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "hash": _hash(pw, salt).hex(),
            "n": N, "r": R, "p": P, "created": time.strftime("%Y-%m-%d %H:%M")}


def valid_username(u):
    return 1 <= len(u) <= 32 and set(u) <= _USER_OK


def _check(user, pw):
    rec = load_users().get(user)
    # unknown user: still burn one hash so timing doesn't reveal accounts
    salt = bytes.fromhex(rec["salt"]) if rec else b"\0" * 16
    got = hashlib.scrypt(pw.encode("utf-8"), salt=salt,
                         n=(rec or {}).get("n", N), r=(rec or {}).get("r", R),
                         p=(rec or {}).get("p", P), dklen=DKLEN,
                         maxmem=64 * 1024 * 1024)
    return bool(rec) and hmac.compare_digest(got.hex(), rec["hash"])


# ------------------------------------------------------------ session ---
def _idle_check():
    if _S["user"] and time.time() - _S["touch"] > IDLE_LOCK_S:
        _S["user"], _S["reason"] = None, "idle"
        return True
    return False


def unlocked():
    """No accounts at all = lock not set up = open (with a loud banner)."""
    acc = accounts()
    with _LOCK:
        _idle_check()
        return _S["user"] is not None or acc == "none"


def state():
    acc = accounts()
    with _LOCK:
        _idle_check()
        return {"unlocked": _S["user"] is not None or acc == "none",
                "user": _S["user"], "accounts": acc,
                "has_accounts": acc != "none", "reason": _S["reason"],
                "wait": max(0, round(_S["wait_until"] - time.time())),
                "idle_lock_s": IDLE_LOCK_S}


def touch():
    with _LOCK:
        if _S["user"] and not _idle_check():
            _S["touch"] = time.time()
            return True
        return False


def lock():
    with _LOCK:
        was, _S["user"] = _S["user"], None
        if was:
            _S["reason"] = "manual"
        return was


def login(user, pw):
    """-> (ok, message). Failures past MAX_FREE_TRIES add a growing wait."""
    user, pw = str(user or "").strip(), str(pw or "")
    with _LOCK:
        now = time.time()
        if now < _S["wait_until"]:
            return False, f"too many tries - wait {round(_S['wait_until'] - now)}s"
    try:
        ok = valid_username(user) and 0 < len(pw) <= 256 and _check(user, pw)
    except Exception:              # corrupt users.json etc: fail closed
        ok = False
    with _LOCK:
        now = time.time()
        if ok:
            _S.update(user=user, since=now, touch=now, fails=0, wait_until=0.0)
            return True, f"welcome, {user}"
        _S["fails"] += 1
        if _S["fails"] > MAX_FREE_TRIES:
            _S["wait_until"] = now + min(300, 15 * 2 ** (_S["fails"] - MAX_FREE_TRIES - 1))
        return False, "wrong username or password"


def fails():
    with _LOCK:
        return _S["fails"]
