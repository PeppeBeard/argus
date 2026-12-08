"""ARGUS POCKET - read-only phone view of the board (OPTIONAL add-on).

Not a lane. Like board_reboot.py: the composer mixes PocketApi into
HostApi, appends CSS/JS, and calls configure() + start() once from main().

What it does
  The board pushes a small, sanitized status snapshot to the user's OWN
  Cloudflare Worker (pocket\\worker, deployed by pocket_setup.py) every
  few minutes. The phone page on that Worker reads it. No port is opened
  at home, and nothing ever flows from the Worker back to the board.

Optional
  Pocket needs a free Cloudflare account, so it is OFF until the user runs
  the guided setup (POCKET -> SET UP). Without it this module only shows
  the POCKET header button and a one-time notice; the push thread idles.

What leaves this PC (an allowlist, built field by field; build())
  * machine tiles: id, label, state (ok|warn|down|err|off), uptime
  * rulebook alarms from the last 24 h (ARGUS ROUND / ARGUS SENTRY):
    severity, text, time, acked, cleared. At most 10.
  * VIRGIL's latest alarm take (VIRGIL ALERT / VIRGIL ROUND), not chat
  * board name, version and uptime
  Every free-text field goes through scrub(): IPs, MACs, user@host, paths
  under C:\\Users, serial-like tokens and every host/user/MAC value in this
  user's config.json are removed, and any line about money or markets is
  dropped whole. The market lane, the portfolio, drive serials and raw
  metrics are never read into the snapshot at all.

KV budget (Cloudflare free tier: 1,000 writes/day)
  One Worker write per push. Push every interval_s (default 300 = 288/day,
  never below 120), plus one early push when the alarm/tile picture
  changes (at most once a minute). A hard daily cap (DAILY_CAP) counts
  every write this board causes, pair/revoke included. The Worker never
  calls list().

Files
  config.json  "pocket": {"enabled", "url", "interval_s"}
  %APPDATA%\\Argus\\pocket\\secrets.json   {"push_token": ...} (setup writes it)
  state\\pocket-budget.json                 writes today
  state\\notices.json                       one-time notice choices

Lock: no method here is in lock_screen.OPEN, so every PocketApi call
refuses while the board is locked. Never add one to OPEN.
"""
import hashlib
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

import argus_config as _cfg
import pocket_qr

POCKET_DIR = _cfg.HOME / "pocket"
SECRETS = POCKET_DIR / "secrets.json"
BUDGET = _cfg.STATE_DIR / "pocket-budget.json"
NOTICES = _cfg.STATE_DIR / "notices.json"
SETUP_SCRIPT = Path(__file__).resolve().parent / "pocket_setup.py"

DEFAULT_INTERVAL = 300
MIN_INTERVAL = 120
EARLY_GAP = 60              # an alarm change pushes early, at most once a minute
DAILY_CAP = 600             # KV free tier is 1,000 writes/day; keep headroom
TICK = 30
ALARM_WINDOW = 24 * 3600
MAX_ALARMS = 10
TAIL_LINES = 4000
LATER_S = 7 * 86400
ALARM_TASKS = ("ARGUS ROUND", "ARGUS SENTRY", "OVERWATCH ROUND", "OVERWATCH SENTRY")
VIRGIL_TASKS = ("VIRGIL ALERT", "VIRGIL ROUND")
UA = "argus-pocket/1"

_CFG = {"log": print, "snapshot": None, "lanes": None, "active": None,
        "boot": time.time()}
_ST = {"last_try": 0.0, "last_ok": 0.0, "last_err": "", "sig": None,
       "thread": None, "cap_logged": None, "said": ""}
_LOCK = threading.Lock()


def _log(msg):
    try:
        _CFG["log"](f"pocket: {msg}")
    except Exception:
        pass


def _read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


# ------------------------------------------------------------- settings ---
def settings():
    p = _cfg.get("pocket") or {}
    if not isinstance(p, dict):
        p = {}
    try:
        iv = int(p.get("interval_s") or DEFAULT_INTERVAL)
    except (TypeError, ValueError):
        iv = DEFAULT_INTERVAL
    return {"enabled": bool(p.get("enabled")),
            "url": str(p.get("url") or "").rstrip("/"),
            "interval_s": max(MIN_INTERVAL, iv)}


def push_token():
    return str(_read_json(SECRETS, {}).get("push_token") or "")


def url_ok(u):
    return u.startswith("https://") or u.startswith("http://127.0.0.1:")


def set_up():
    """True once the guided setup has finished (URL + token present)."""
    s = settings()
    return url_ok(s["url"]) and bool(push_token())


def active():
    return set_up() and settings()["enabled"]


# ------------------------------------------------------------- scrubber ---
_RX_SUBS = [
    (re.compile(r"(?i)\b[A-Z]:\\Users\\[^\\\s|]+"), r"C:\\Users\\[user]"),
    (re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*"), "[user@host]"),
    (re.compile(r"\b[0-9A-Fa-f]{2}(?:[:-][0-9A-Fa-f]{2}){5}\b"), "[mac]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"), "[ip]"),
    (re.compile(r"(?<![\w:])[0-9A-Fa-f:]*::[0-9A-Fa-f:]*(?![\w:])"), "[ip]"),
    (re.compile(r"\b(?:[0-9A-Fa-f]{1,4}:){3,7}[0-9A-Fa-f]{1,4}\b"), "[ip]"),
    (re.compile(r"\b[0-9A-Fa-f]{12,}\b"), "[id]"),
    # serial-like: 8+ chars of A-Z/0-9/-, at least two digits and two letters
    (re.compile(r"\b(?=[A-Z0-9-]*\d[A-Z0-9-]*\d)(?=[A-Z0-9-]*[A-Z][A-Z0-9-]*[A-Z])"
                r"[A-Z0-9][A-Z0-9-]{7,}\b"), "[serial]"),
]
_MONEY = re.compile(r"[€$£¥₿]|(?i:\b(?:market|markets|portfolio|stocks?|shares?|"
                    r"etfs?|isin|ticker|dividends?|crypto|bitcoin|btc|eth|"
                    r"price|prices|p&l|pnl|profit|loss|eur|usd|gbp)\b)")


def deny_terms(cfg=None):
    """Values from this user's config that must never leave the PC, plus
    portfolio words whose lines are dropped whole. -> (redact, drop)."""
    cfg = cfg if cfg is not None else _cfg.load()
    red, drop = set(), set()
    for m in (cfg.get("machines") or {}).values():
        if isinstance(m, dict):
            for k in ("host", "mac", "board_user", "admin_user"):
                if m.get(k):
                    red.add(str(m[k]))
    bh = cfg.get("board_host") or {}
    if isinstance(bh, dict) and bh.get("ip"):
        red.add(str(bh["ip"]))
    ku = cfg.get("known_ssh_users") or {}
    for v in (ku.values() if isinstance(ku, dict) else [ku]):
        for u in (v if isinstance(v, (list, tuple)) else [v]):
            if isinstance(u, str) and u:
                red.add(u)
    try:
        red.add(os.getlogin())
    except Exception:
        pass
    if os.environ.get("USERNAME"):
        red.add(os.environ["USERNAME"])
    for p in cfg.get("portfolio") or []:
        if isinstance(p, dict):
            for k in ("sym", "isin", "name"):
                if p.get(k):
                    drop.add(str(p[k]))
    return ({t for t in red if len(t) >= 3}, {t for t in drop if len(t) >= 2})


def scrub(text, limit=200, terms=None):
    """Free text -> safe text, or None when the line must not leave at all."""
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    s = re.sub(r"\s+", " ", s)
    if not s:
        return None
    red, drop = terms if terms is not None else deny_terms()
    if _MONEY.search(s):
        return None
    low = s.lower()
    for t in drop:
        if re.search(r"(?<![\w])" + re.escape(t.lower()) + r"(?![\w])", low):
            return None
    for t in sorted(red, key=len, reverse=True):
        s = re.sub(re.escape(t), "[redacted]", s, flags=re.I)
    for rx, rep in _RX_SUBS:
        s = rx.sub(rep, s)
    return s if len(s) <= limit else s[:limit - 1] + "…"


# --------------------------------------------------------------- tiles ---
_UP_RX = re.compile(r"(\d+)\s*(year|week|day|hour|minute)s?")
_UP_S = {"year": 31536000, "week": 604800, "day": 86400, "hour": 3600, "minute": 60}


def _uptime(lid, d):
    if lid == "katana":
        try:
            import psutil
            return int(time.time() - psutil.boot_time())
        except Exception:
            return None
    v = d.get("uptime_s")
    if isinstance(v, (int, float)) and v >= 0:
        return int(v)
    for k, v in d.items():
        if k.endswith("_uptime") and isinstance(v, str):
            n = sum(int(a) * _UP_S[b] for a, b in _UP_RX.findall(v))
            if n:
                return n
    return None


def _alive_key(keys):
    return next((k for k in keys if k == "alive" or k.endswith("_alive")), None)


def tiles(snap, lanes, warn, terms):
    """Machine tiles only: the PC itself ("katana") and every lane that
    reports an *alive* key. Tool lanes (market, files, notes...) are skipped."""
    out = []
    for lid, mod in lanes.items():
        keys = list(getattr(mod, "COLLECT_KEYS", []) or [])
        d = snap.get(lid)
        d = d if isinstance(d, dict) else {}
        ak = _alive_key(keys) or _alive_key(d)
        if lid != "katana" and not ak:
            continue
        if not d:
            state = "off"
        elif d.get("_err"):
            state = "err"
        elif ak and d.get(ak) is False:
            state = "down"
        elif ak and d.get(ak) is None:
            state = "off"
        else:
            state = "ok"
        if state == "ok" and lid in warn:
            state = "warn"
        label = scrub(getattr(mod, "TITLE", lid), 40, terms) or lid.upper()
        out.append({"id": str(lid)[:32], "label": label, "state": state,
                    "up_s": _uptime(lid, d) if state in ("ok", "warn") else None})
    return out[:24]


# -------------------------------------------------------------- alarms ---
def _tail(path, n=TAIL_LINES):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return [l.rstrip("\r\n") for l in deque(f, maxlen=n) if l.strip()]
    except FileNotFoundError:
        return []


def _split(line):
    p = line.split("|", 2)
    if len(p) != 3:
        return None
    return p[0].strip(), p[1].strip(), p[2].strip()


def alarms(lines, stamps, acks, now, terms):
    """Rail alarm groups (same grouping as the rail's ALERTS tab)."""
    def last_ts(line):
        ts = [t for t in (stamps.get(line) or []) if isinstance(t, (int, float))]
        return max(ts) if ts else None
    groups, cleared = {}, {}
    for line in lines:
        p = _split(line)
        if not p or not p[1].startswith(ALARM_TASKS):
            continue
        ev, _task, msg = p
        m = re.match(r"^CLEARED:\s*(.*)$", msg)
        t = last_ts(line)
        if m:
            if t:
                cleared[m.group(1).strip()] = max(t, cleared.get(m.group(1).strip(), 0))
            continue
        if ev not in ("WARN", "ERROR"):
            continue
        sev = "crit" if ev == "ERROR" else "warn"
        key = f"{sev}|{msg}"
        g = groups.setdefault(key, {"sev": sev, "msg": msg, "at": None})
        if t and (g["at"] is None or t > g["at"]):
            g["at"] = t
    out = []
    for key, g in groups.items():
        if not g["at"] or g["at"] < now - ALARM_WINDOW:
            continue
        text = scrub(g["msg"], 200, terms)
        if not text:
            continue
        out.append({"sev": "error" if g["sev"] == "crit" else "warn", "text": text,
                    "at": int(g["at"]),
                    "acked": float(acks.get(key) or 0) >= g["at"],
                    "cleared": cleared.get(g["msg"], 0) >= g["at"]})
    out.sort(key=lambda a: (a["cleared"] or a["acked"], -a["at"]))
    return out[:MAX_ALARMS]


def virgil(lines, stamps, terms):
    for line in reversed(lines):
        p = _split(line)
        if p and p[1] in VIRGIL_TASKS:
            text = scrub(p[2], 280, terms)
            if text:
                ts = [t for t in (stamps.get(line) or []) if isinstance(t, (int, float))]
                return {"line": text, "at": int(max(ts)) if ts else None}
    return None


# ------------------------------------------------------------ snapshot ---
def build(snap=None, lanes=None, warn=None, now=None, hud=None, cfg=None):
    """The whole outgoing snapshot. Every argument can be faked for tests."""
    now = time.time() if now is None else now
    hud = Path(hud) if hud else _cfg.hud_dir()
    terms = deny_terms(cfg)
    snap = snap if snap is not None else ((_CFG["snapshot"] or (lambda: {}))() or {})
    lanes = lanes if lanes is not None else ((_CFG["lanes"] or (lambda: {}))() or {})
    warn = warn if warn is not None else ((_CFG["active"] or (lambda: {}))() or {})
    lines = _tail(hud / "activity.log")
    stamps = (_read_json(hud / "rail_stamps.json", {}) or {}).get("book", {}) or {}
    acks = (_read_json(hud / "rail_state.json", {}) or {}).get("acks", {}) or {}
    name = (cfg or _cfg.load()).get("board_host", {}) or {}
    return {
        "v": 1,
        "ts": int(now),
        "board": {"name": scrub(name.get("name") or "Argus", 40, terms) or "Argus",
                  "up_s": int(max(0, now - _CFG["boot"])),
                  "version": _cfg.version()[:30]},
        "tiles": tiles(snap, lanes, warn, terms),
        "alarms": alarms(lines, stamps, acks, now, terms),
        "virgil": virgil(lines, stamps, terms),
    }


def signature(s):
    return json.dumps([[t["id"], t["state"]] for t in s["tiles"]]
                      + [[a["sev"], a["text"], a["acked"], a["cleared"]] for a in s["alarms"]])


# -------------------------------------------------------------- budget ---
def _budget():
    day = time.strftime("%Y-%m-%d")
    b = _read_json(BUDGET, {})
    if b.get("day") != day:
        b = {"day": day, "writes": 0}
    return b


def budget_left():
    return max(0, DAILY_CAP - int(_budget().get("writes", 0)))


def _spend():
    with _LOCK:
        b = _budget()
        b["writes"] = int(b.get("writes", 0)) + 1
        _write_json(BUDGET, b)


# ---------------------------------------------------------------- http ---
def _call(path, body, token=None, url=None, timeout=20):
    url = (url or settings()["url"]).rstrip("/")
    token = token or push_token()
    if not url_ok(url) or not token:
        raise RuntimeError("Pocket is not set up")
    req = urllib.request.Request(
        url + path, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            err = json.loads(e.read().decode("utf-8")).get("err") or str(e.code)
        except Exception:
            err = str(e.code)
        raise RuntimeError(f"relay said {e.code}: {err}") from None


def push_once():
    """Build + send one snapshot. -> (ok, message)."""
    if not set_up():
        return False, "Pocket is not set up"
    if budget_left() <= 0:
        if _ST["cap_logged"] != time.strftime("%Y-%m-%d"):
            _ST["cap_logged"] = time.strftime("%Y-%m-%d")
            _log(f"daily cap of {DAILY_CAP} writes reached; pushes resume tomorrow")
        return False, "daily write cap reached"
    s = build()
    _ST["last_try"] = time.time()
    try:
        _call("/push", s)
    except Exception as e:
        _ST["last_err"] = str(e)[:200]
        if _ST["said"] != _ST["last_err"]:
            _ST["said"] = _ST["last_err"]
            _log(f"push failed: {_ST['last_err']}")
        return False, _ST["last_err"]
    _spend()
    _ST.update(last_ok=time.time(), last_err="", sig=signature(s))
    if _ST["said"] != "ok":
        _ST["said"] = "ok"
        _log("pushing to the phone relay")
    return True, "pushed"


def _loop():
    while True:
        try:
            if active():
                now = time.time()
                since = now - _ST["last_ok"]
                if _ST["last_err"]:                 # failing: retry every 2 min
                    due = now - _ST["last_try"] >= 120
                else:
                    due = since >= settings()["interval_s"] or (
                        since >= EARLY_GAP and _ST["sig"] is not None
                        and signature(build()) != _ST["sig"])
                if due:
                    push_once()
        except Exception as e:
            _log(f"loop error (survived): {e!r}")
        time.sleep(TICK)


# -------------------------------------------------------------- devices ---
def pair(name):
    name = re.sub(r"[^\w .'-]", "", str(name or "phone"))[:40].strip() or "phone"
    if budget_left() <= 0:
        raise RuntimeError("daily write cap reached; try tomorrow")
    tok = secrets.token_urlsafe(32)
    h = hashlib.sha256(tok.encode()).hexdigest()
    r = _call("/admin/devices", {"op": "add", "hash": h, "name": name})
    _spend()
    if not r.get("ok"):
        raise RuntimeError(r.get("err") or "pairing refused")
    link = f"{settings()['url']}/#t={tok}"
    _log(f"paired a device named {name!r}")
    return {"link": link, "qr": pocket_qr.svg(link), "devices": r.get("devices", [])}


def devices():
    r = _call("/admin/devices", {"op": "list"})
    return r.get("devices", [])


def revoke(dev_id):
    if budget_left() <= 0:
        raise RuntimeError("daily write cap reached; try tomorrow")
    r = _call("/admin/devices", {"op": "revoke", "id": str(dev_id)[:64]})
    _spend()
    _log(f"revoked device {str(dev_id)[:12]}")
    return r.get("devices", [])


# -------------------------------------------------------------- notice ---
def notice_due(now=None):
    """The one-time 'Pocket exists' card: only before setup, only once the
    board shows at least one machine tile, and never after NO THANKS."""
    now = time.time() if now is None else now
    if set_up():
        return False
    n = (_read_json(NOTICES, {}) or {}).get("pocket") or {}
    if n.get("state") == "never":
        return False
    if n.get("state") == "later" and float(n.get("until") or 0) > now:
        return False
    try:
        snap = (_CFG["snapshot"] or (lambda: {}))() or {}
        lanes = (_CFG["lanes"] or (lambda: {}))() or {}
        return bool(tiles(snap, lanes, {}, (set(), set())))
    except Exception:
        return False


def notice_choice(choice, now=None):
    now = time.time() if now is None else now
    data = _read_json(NOTICES, {}) or {}
    if choice == "never":
        data["pocket"] = {"state": "never", "at": int(now)}
    else:
        data["pocket"] = {"state": "later", "until": int(now + LATER_S)}
    _write_json(NOTICES, data)


# ---------------------------------------------------------------- setup ---
def _setup_cmd():
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and exe.with_name("python.exe").exists():
        exe = exe.with_name("python.exe")
    return [str(exe), "-u", str(SETUP_SCRIPT)]


def _register_setup_profile():
    try:
        import term_dock
        term_dock.PROFILES["pocket_setup"] = {"title": "POCKET SETUP", "cmd": _setup_cmd}
        term_dock._BOOT_PROFILES.add("pocket_setup")    # refresh never prunes it
        return True
    except Exception as e:
        _log(f"setup tab unavailable: {e!r}")
        return False


def state():
    s = settings()
    return {"ok": True, "set_up": set_up(), "enabled": s["enabled"], "url": s["url"],
            "interval_s": s["interval_s"], "last_ok": _ST["last_ok"] or None,
            "last_err": _ST["last_err"], "writes_left": budget_left(),
            "cap": DAILY_CAP, "notice": notice_due(), "now": time.time()}


class PocketApi:
    """Mixed into HostApi. None of these are in lock_screen.OPEN."""

    def pocket_state(self):
        return json.dumps(state())

    def pocket_setup(self):
        ok = _register_setup_profile()
        return json.dumps({"ok": ok, "profile": "pocket_setup"})

    def pocket_pair(self, name="phone"):
        try:
            return json.dumps(dict(ok=True, **pair(name)))
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)[:200]})

    def pocket_devices(self):
        try:
            return json.dumps({"ok": True, "devices": devices()})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)[:200]})

    def pocket_revoke(self, dev_id):
        try:
            return json.dumps({"ok": True, "devices": revoke(dev_id)})
        except Exception as e:
            return json.dumps({"ok": False, "err": str(e)[:200]})

    def pocket_push_now(self):
        ok, msg = push_once()
        return json.dumps({"ok": ok, "msg": msg})

    def pocket_enable(self, on):
        on = bool(on) and str(on).lower() not in ("0", "false", "")

        def f(cfg):
            p = cfg.setdefault("pocket", {})
            p["enabled"] = on
        _cfg.edit(f)
        _log("pushing " + ("ON" if on else "OFF"))
        return json.dumps(state())

    def pocket_notice(self, choice):
        notice_choice("never" if choice == "never" else "later")
        return json.dumps({"ok": True})


def configure(log=None, snapshot=None, lanes=None, active_alarms=None, boot_ts=None):
    if log:
        _CFG["log"] = log
    if snapshot:
        _CFG["snapshot"] = snapshot
    if lanes:
        _CFG["lanes"] = lanes
    if active_alarms:
        _CFG["active"] = active_alarms
    if boot_ts:
        _CFG["boot"] = boot_ts


def start():
    """Start the push thread once. It idles until Pocket is set up + on."""
    if _ST["thread"] is None:
        t = threading.Thread(target=_loop, daemon=True, name="pocket-push")
        _ST["thread"] = t
        t.start()
        _log("ready (" + ("set up, pushing " + ("ON" if settings()["enabled"] else "OFF")
                          if set_up() else "not set up") + ")")


# ------------------------------------------------------------------- UI ---
CSS = r"""
/* ==== ARGUS POCKET (pocket.py) ==== */
#pkp { position:fixed; top:46px; right:14px; width:340px; max-height:calc(100vh - 70px);
  overflow:auto; z-index:300; background:rgba(8,10,16,.95); backdrop-filter:blur(14px);
  border:1px solid var(--border); border-left:3px solid var(--red); border-radius:2px;
  box-shadow:0 8px 32px rgba(0,0,0,.6); padding:12px 14px; font-size:11px;
  color:var(--text); letter-spacing:.5px; }
#pkp[hidden], #pkn[hidden] { display:none; }
#pkp h3, #pkn h3 { margin:0 0 6px; color:var(--red); font-size:12px; letter-spacing:3px; }
#pkp p, #pkn p { margin:4px 0 8px; color:#cfc6d6; line-height:1.45; }
#pkp .pk-dim { color:#8b8597; }
#pkp .pk-ok { color:#00f0a0; } #pkp .pk-bad { color:var(--red); }
#pkp .pk-row, #pkn .pk-row { display:flex; gap:6px; flex-wrap:wrap; margin:8px 0; }
#pkp button, #pkn button { background:rgba(255,0,60,.08); color:var(--red); cursor:pointer;
  border:1px solid var(--border); font-family:inherit; font-size:10px; letter-spacing:1px;
  padding:4px 10px; border-radius:2px; }
#pkp button:hover, #pkn button:hover { background:rgba(255,0,60,.25); }
#pkp .pk-qr { background:#fff; padding:8px; width:220px; height:220px; margin:6px auto; }
#pkp .pk-qr svg { width:100%; height:100%; display:block; }
#pkp .pk-link { word-break:break-all; font-size:10px; color:#8b8597; user-select:all; }
#pkp .pk-dev { display:flex; justify-content:space-between; align-items:center;
  border-bottom:1px solid rgba(255,0,60,.12); padding:4px 0; }
#pkp input { background:#0c0b12; border:1px solid var(--border); color:var(--text);
  font-family:inherit; font-size:11px; padding:3px 6px; width:140px; }
#pkn { position:fixed; left:14px; bottom:14px; width:320px; z-index:290;
  background:rgba(8,10,16,.95); border:1px solid var(--border); border-left:3px solid #fcee0c;
  border-radius:2px; box-shadow:0 8px 32px rgba(0,0,0,.6); padding:12px 14px;
  font-size:11px; color:var(--text); }
#pkn h3 { color:#fcee0c; }
"""

JS = r"""
/* ==== ARGUS POCKET (pocket.py): header button, panel, one-time notice ==== */
const PK = { st:null };
function pkApi(){ return window.pywebview && window.pywebview.api; }
function pkEl(tag, cls, text){ const e = document.createElement(tag);
  if(cls) e.className = cls; if(text != null) e.textContent = text; return e; }
function pkBtn(label, fn){ const b = pkEl('button', null, label); b.addEventListener('click', fn); return b; }
function pkAgo(t){ if(!t) return 'never'; const s = Math.max(0, Date.now()/1000 - t);
  return s < 90 ? Math.round(s) + 's ago' : Math.round(s/60) + ' min ago'; }
async function pkCall(name){ const a = pkApi(); if(!a || !a[name]) return null;
  const args = Array.prototype.slice.call(arguments, 1);
  try{ return JSON.parse(await a[name].apply(a, args)); }catch(e){ return null; } }
async function pkSetup(){
  const r = await pkCall('pocket_setup');
  document.getElementById('pkn').hidden = true;
  if(r && r.ok && typeof tdNew === 'function'){ tdNew(r.profile); }
}
function pkClose(){ document.getElementById('pkp').hidden = true; }
async function pkRender(extra){
  const p = document.getElementById('pkp'); const st = await pkCall('pocket_state');
  p.replaceChildren(); PK.st = st;
  p.append(pkEl('h3', null, 'ARGUS POCKET'));
  if(!st || st.locked){ p.append(pkEl('p', null, 'Unlock the board first.')); return; }
  if(!st.set_up){
    p.append(pkEl('p', null, 'See this board\'s health on your phone: tiles, alarms and VIRGIL\'s latest take. '
      + 'Read-only, and no ports are opened at home.'));
    p.append(pkEl('p', 'pk-dim', 'Optional. It needs a free Cloudflare account; the guided setup deploys '
      + 'a small relay to YOUR account (about 5 minutes, needs Node.js).'));
    const r = pkEl('div', 'pk-row'); r.append(pkBtn('SET UP', pkSetup), pkBtn('CLOSE', pkClose)); p.append(r);
    return;
  }
  const line = pkEl('p');
  line.append(pkEl('span', st.enabled ? (st.last_err ? 'pk-bad' : 'pk-ok') : 'pk-dim',
    st.enabled ? (st.last_err ? 'PUSH FAILING' : 'PUSHING') : 'OFF'));
  line.append(pkEl('span', 'pk-dim', ' · last push ' + pkAgo(st.last_ok)
    + ' · every ' + Math.round(st.interval_s/60) + ' min · ' + st.writes_left + '/' + st.cap + ' writes left today'));
  p.append(line);
  if(st.last_err) p.append(pkEl('p', 'pk-bad', st.last_err));
  p.append(pkEl('p', 'pk-link', st.url));
  const r1 = pkEl('div', 'pk-row');
  r1.append(pkBtn(st.enabled ? 'TURN OFF' : 'TURN ON', async function(){
    await pkCall('pocket_enable', !st.enabled); pkRender(); }));
  r1.append(pkBtn('PUSH NOW', async function(){ const x = await pkCall('pocket_push_now'); pkRender(x && !x.ok ? x.msg : ''); }));
  r1.append(pkBtn('RE-RUN SETUP', pkSetup));
  p.append(r1);
  if(extra) p.append(pkEl('p', 'pk-bad', extra));
  p.append(pkEl('h3', null, 'PHONES'));
  const nm = pkEl('input'); nm.placeholder = 'name, e.g. Pixel'; nm.maxLength = 40;
  const r2 = pkEl('div', 'pk-row'); r2.append(nm, pkBtn('PAIR PHONE', async function(){
    const x = await pkCall('pocket_pair', nm.value || 'phone');
    if(!x || !x.ok){ pkRender((x && (x.err || x.msg)) || 'pairing failed'); return; }
    await pkRender();
    const q = pkEl('div', 'pk-qr'); q.innerHTML = x.qr;     /* SVG made by pocket_qr.py */
    const box = document.getElementById('pkp');
    box.append(pkEl('p', null, 'Scan with the phone\'s camera, open the link, then "Add to Home Screen". '
      + 'The code works once per phone; close this panel when done.'), q, pkEl('p', 'pk-link', x.link));
  }));
  p.append(r2);
  const dv = await pkCall('pocket_devices');
  if(dv && dv.ok){
    if(!dv.devices.length) p.append(pkEl('p', 'pk-dim', 'No phones paired yet.'));
    dv.devices.forEach(function(d){
      const row = pkEl('div', 'pk-dev');
      row.append(pkEl('span', null, d.name + ' · ' + new Date(d.at*1000).toLocaleDateString()));
      row.append(pkBtn('REVOKE', async function(){ await pkCall('pocket_revoke', d.id); pkRender(); }));
      p.append(row); });
  } else if(dv) p.append(pkEl('p', 'pk-bad', dv.err || 'device list unavailable'));
  const r3 = pkEl('div', 'pk-row'); r3.append(pkBtn('CLOSE', pkClose)); p.append(r3);
}
function pkToggle(){ const p = document.getElementById('pkp');
  p.hidden = !p.hidden; if(!p.hidden) pkRender(); }
async function pkNotice(){
  const n = document.getElementById('pkn'); const st = await pkCall('pocket_state');
  n.hidden = !(st && st.ok && st.notice);
}
function pkInit(){
  const lay = document.getElementById('v2lay');
  if(lay && !document.getElementById('v2pk')){
    const b = pkEl('button', 'hbtn', 'POCKET'); b.id = 'v2pk';
    b.title = 'Argus Pocket: read-only phone view (optional)';
    b.addEventListener('click', pkToggle); lay.parentNode.insertBefore(b, lay);
  }
  if(!document.getElementById('pkp')){ const p = pkEl('div'); p.id = 'pkp'; p.hidden = true; document.body.append(p); }
  if(!document.getElementById('pkn')){
    const n = pkEl('div'); n.id = 'pkn'; n.hidden = true;
    n.append(pkEl('h3', null, 'NEW: ARGUS POCKET'));
    n.append(pkEl('p', null, 'See your board\'s health on your phone. Read-only, no open ports. '
      + 'Optional: needs a free Cloudflare account.'));
    const r = pkEl('div', 'pk-row');
    r.append(pkBtn('SET UP', pkSetup),
      pkBtn('LATER', async function(){ await pkCall('pocket_notice', 'later'); n.hidden = true; }),
      pkBtn('NO THANKS', async function(){ await pkCall('pocket_notice', 'never'); n.hidden = true; }));
    n.append(r); document.body.append(n);
  }
  setTimeout(pkNotice, 20000);                 /* let the first telemetry land */
  setInterval(pkNotice, 30 * 60 * 1000);
}
window.addEventListener('pywebviewready', pkInit);
"""
