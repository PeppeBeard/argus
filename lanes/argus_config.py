"""ARGUS CONFIG - the one place machine-specific facts live.

Nothing about *your* network belongs in the code. Hosts, SSH users, MACs,
the portfolio and VIRGIL's fleet notes are read from a per-user config file
that never goes into git:

    %APPDATA%\\Argus\\config.json      (override the folder with ARGUS_HOME)

`config.example.json` at the repo root shows every key. Missing keys fall
back to the defaults below, and a missing machine simply means its lane
shows OFFLINE / NOT CONFIGURED instead of crashing.

Runtime data (logs, board state, login file, HUD feed) lives next to the
config, so the app folder itself stays read-only and disposable.
"""
import json
import os
import re
import threading
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent      # repo / install root
LANES_DIR = APP_DIR / "lanes"
SCRIPTS_DIR = APP_DIR / "scripts"
ASSETS_DIR = APP_DIR / "assets"
ICON = ASSETS_DIR / "argus.ico"

HOME = Path(os.environ.get("ARGUS_HOME")
            or Path(os.environ.get("APPDATA", Path.home())) / "Argus")
CONFIG_FILE = HOME / "config.json"
LOG_DIR = HOME / "logs"
STATE_DIR = HOME / "state"
AUTH_DIR = HOME / "auth"

DEFAULTS = {
    # This PC, as the Pis see it (used to label the board's own SSH logins).
    "board_host": {"name": "MAIN-PC", "ip": ""},
    # Wake-on-LAN broadcast address, e.g. 192.168.1.255.
    "lan_broadcast": "255.255.255.255",
    # Remote machines by role. Lanes look up their own role.
    #   host        IP or DNS name
    #   board_user  low-privilege account the board polls with (key auth)
    #   admin_user  your own account, used by terminal tabs + FILES lane
    #   mac         for Wake-on-LAN ("" = none); wol: does the box support it
    "machines": {},
    # Extra SSH accounts that are expected on each machine (not alarms).
    "known_ssh_users": {},
    # Windows drive letter the NAS share is mapped to ("" = none).
    "nas_share_drive": "",
    # MARKET lane: [{"name","sym","isin","kind","shares","cost"}, ...]
    "portfolio": [],
    # HUD activity feed folder (shared with external tools that write to it).
    "hud_dir": "",
    # Starting folder for local terminal tabs ("" = your user profile).
    "terminal_cwd": "",
    # Lanes added from the board's ADD + chooser: [{"id","type","machine",
    # "title"}, ...]. Each one is a tile of that type watching that machine.
    "lanes": [],
    # Which machine each one-of-a-kind lane type watches, e.g.
    # {"nas": "garage_pi"}. A type with no entry falls back to the machine
    # whose key equals the type (what `argus setup` writes); null = off.
    "roles": {},
    # VIRGIL, the optional local AI (Ollama). Asleep until a model is set:
    # {"enabled": true, "model": "qwen3:8b", "device": "auto"|"gpu"|"cpu",
    #  "ollama_url": ""}. Type /setup in his chat, or run argus_setup.py.
    "virgil": {},
}

_LOCK = threading.Lock()
_CACHE = {"mtime": None, "data": None}


def _merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    """Current config (defaults + file). Re-read when the file changes, so
    edits apply without a restart. A broken file keeps the last good copy."""
    with _LOCK:
        try:
            mt = CONFIG_FILE.stat().st_mtime
        except OSError:
            mt = None
        if _CACHE["data"] is not None and mt == _CACHE["mtime"]:
            return _CACHE["data"]
        data = dict(DEFAULTS)
        if mt is not None:
            try:
                data = _merge(DEFAULTS, json.loads(
                    CONFIG_FILE.read_text(encoding="utf-8-sig")))
            except Exception as e:
                print(f"[argus_config] {CONFIG_FILE} unreadable ({e}); "
                      "keeping previous settings")
                if _CACHE["data"] is not None:
                    return _CACHE["data"]
        _CACHE.update(mtime=mt, data=data)
        return data


def get(key, default=None):
    return load().get(key, default)


# One rule set for every place a host or SSH user is typed (ADD +, setup
# wizard, hand-edited config.json). Both end up as `user@host` on an ssh
# command line: no leading '-', no spaces, no shell characters.
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]{0,252}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]{0,31}$")


def valid_host(h):
    return bool(HOST_RE.match(str(h or "")))


def valid_user(u):
    return bool(USER_RE.match(str(u or "")))


def machine(role):
    """Machine dict for a role ('nas', 'torrentpi', ...) with every field
    present. host == "" means not configured. A host or user that breaks
    HOST_RE / USER_RE (hand-edited config) reads as not set, so it never
    reaches an ssh command line."""
    m = dict(load().get("machines", {}).get(role) or {})
    m.setdefault("label", role.upper())
    m.setdefault("host", "")
    m.setdefault("board_user", "argus")
    m.setdefault("admin_user", "")
    m.setdefault("mac", "")
    m.setdefault("wol", False)
    if m["host"] and not valid_host(m["host"]):
        m["host"] = ""
    for k in ("board_user", "admin_user"):
        if m[k] and not valid_user(m[k]):
            m[k] = ""
    return m


def lane_binding(lane_type):
    """Machine key a one-of-a-kind lane type (nas, torrentpi) watches, or
    "" when it watches nothing. roles[] wins; else the machine named like
    the type (the setup wizard's layout)."""
    cfg = load()
    roles = cfg.get("roles") or {}
    if lane_type in roles:
        return roles.get(lane_type) or ""
    return lane_type if lane_type in (cfg.get("machines") or {}) else ""


def lane_machine(lane_type):
    """machine() of whatever a one-of-a-kind lane type is bound to.
    host == "" means the lane is not bound to anything."""
    key = lane_binding(lane_type)
    m = machine(key or lane_type)
    if not key:
        m["host"] = ""
    m["key"] = key
    return m


def user_lanes():
    return [dict(x) for x in (load().get("lanes") or [])
            if isinstance(x, dict) and x.get("id") and x.get("type")]


def read_raw():
    """The config file as written (no defaults merged), for editing."""
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}


_WRITE_LOCK = threading.Lock()


def edit(fn):
    """Read-modify-write the config file safely: fn(cfg) changes the dict
    in place (or returns a new one). Written to a temp file and swapped in,
    so a crash mid-write never leaves a half file. A broken file is never
    overwritten: the edit raises instead."""
    with _WRITE_LOCK:
        ensure_dirs()
        cfg = read_raw()
        out = fn(cfg)
        if out is not None:
            cfg = out
        tmp = CONFIG_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_FILE)
        with _LOCK:              # two edits inside one mtime tick: re-read
            _CACHE["data"] = None
        return cfg


def board_self():
    """(board_user-ish name, ip) of this PC, for labelling its own logins."""
    b = load().get("board_host") or {}
    return b.get("name", "MAIN-PC"), b.get("ip", "")


def hud_dir():
    h = load().get("hud_dir")
    return Path(os.path.expandvars(h)) if h else HOME / "hud"


def terminal_cwd():
    c = load().get("terminal_cwd")
    return os.path.expandvars(c) if c else str(Path.home())


def ensure_dirs():
    for d in (HOME, LOG_DIR, STATE_DIR, AUTH_DIR):
        d.mkdir(parents=True, exist_ok=True)


def version():
    """'0.1.0-alpha' from the VERSION file the release script bumps."""
    try:
        return (APP_DIR / "VERSION").read_text(encoding="utf-8").strip() or "0.0.0"
    except OSError:
        return "0.0.0"


def version_label():
    """'v0.1.0-alpha', or 'v0.1.0-alpha (dev)' when this install's config sets
    "dev_build": true (your own build; the public default never does)."""
    v = version()
    # "0.1.3-alpha.2" is hotfix 2 of v0.1.3-alpha (release.ps1 -Hotfix)
    m = re.match(r"^(\d+\.\d+\.\d+-(?:alpha|beta))\.(\d+)$", v)
    if m:
        v = f"{m.group(1)} hotfix {m.group(2)}"
    return "v" + v + (" (dev)" if load().get("dev_build") else "")
