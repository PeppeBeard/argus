"""The ARGUS butler: VIRGIL proposes, the owner approves, the board acts.

APPROVE-TO-ACT
  VIRGIL never runs anything. For a real ERROR rulebook alarm he may PROPOSE
  one action from the fixed MENU below, built here in Python from the rule
  id (the model only words the "why" line, his take). One open proposal per
  target, 30 minutes to live, never auto-approved.

  The proposal shows on VIRGIL's rail as a card: action, target, evidence,
  APPROVE / NAH. APPROVE sends "/butler <id> approve" through the uplink
  (refused while the board is locked). VIRGIL checks it is still open and
  not expired, then posts a "go" line carrying the call from MENU. Only the
  card that was clicked in this board session acts on it, and only through
  the board's existing, lock-gated host calls:
      lane_cmd('torrentpi', {"op": "stop_qbit"})  -> the lane's own
          whitelist, one exact sudo line (see torrentpi_lane.COMMANDS)
      host_power('torrentpi', 'restart')          -> the tile's REBOOT path
      lane_action(<lane>, 'start')                -> the tile's WOL path
  The rail JS has the same three calls hard-wired; anything else is refused
  there too. The card reports back "/butler <id> done ok|fail <msg>" and the
  result lands on the rail. The journal gets the op name only.
  "Re-check" is VIRGIL's own: the rule's check against live board data.

  Actions with no least-privilege path stay on the menu, disabled, with the
  reason. Nothing is ever proposed for a disabled action.

G.R.I.P.E. AUTO-CLOSE
  An [alarm] item closes itself (state done, "resolved: ...") when its alarm
  has not fired for 2 full rounds AND the rule's own check passes on the
  live snapshot. An alarm with no matching rule closes on the quiet rule
  alone, marked resolved_by quiet. Owner and self items are never touched.

Store: %APPDATA%\\Argus\\butler_proposals.json (private, never the repo).
local_ai reloads this module before use; state lives in the file and in
local_ai._BUTLER, so edits here apply live.
"""
import ast
import datetime
import importlib.util
import json
import re
import time
import uuid

import argus_config as _cfg

FILE = _cfg.HOME / "butler_proposals.json"
TTL = 30 * 60                  # a proposal lives 30 minutes
QUIET_SECS = 2 * 30 * 60       # 2 full 30-minute rounds without the alarm
KEEP_SECS = 2 * 86400          # closed proposals kept for the record
RAIL_ASK = "VIRGIL ASK"
QBIT_STOP = "sudo -n /usr/bin/docker stop qbittorrent"   # 60-overwatch line

MENU = {
    "stop_qbit": {"label": "Stop the qBittorrent container on",
                  "call": "lane_cmd:{t}:stop_qbit"},
    "reboot": {"label": "Reboot", "call": "host_power:{t}:restart"},
    "wol": {"label": "Wake-on-LAN for", "call": "lane_action:{t}:start"},
    "recheck": {"label": "Re-check against live data:", "call": "virgil:recheck"},
    "restart_container": {
        "label": "Restart a container on",
        "disabled": "no least-privilege path: the board account may only run "
                    "`docker stop qbittorrent` on TorrentPi (docker start/"
                    "restart is refused by sudo)"},
}
# rule id -> [(action, target)], best first. Re-check is offered for any
# other ERROR alarm with a known rule.
RULE_MENU = {
    "pi_vpn_leak": [("stop_qbit", "torrentpi"), ("reboot", "torrentpi"),
                    ("restart_container", "torrentpi")],
    "pi_dead": [("wol", "torrentpi")],
    "nas_dead": [("wol", "nas")],
}
ALLOWED_CALLS = {("stop_qbit", "torrentpi"), ("reboot", "torrentpi"),
                 ("wol", "torrentpi"), ("wol", "nas")}


# ------------------------------------------------------------------ store --
def _load():
    try:
        d = json.loads(FILE.read_text(encoding="utf-8"))
        return [p for p in d.get("proposals", []) if isinstance(p, dict)]
    except Exception:
        return []


def _save(ps):
    now = time.time()
    ps = [p for p in ps if p["state"] in ("open", "approved")
          or now - p.get("closed_at", now) < KEEP_SECS]
    FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FILE.with_name(FILE.name + ".tmp")
    tmp.write_text(json.dumps({"proposals": ps}, indent=1), encoding="utf-8")
    tmp.replace(FILE)


def proposals():
    return _load()


# ------------------------------------------------------------- rulebook --
def _rules(ai):
    """rulebook.py loaded fresh into its own module (as the board does),
    cached by mtime in ai._BUTLER. [] when it won't load."""
    path = _cfg.LANES_DIR / "rulebook.py"
    try:
        m = path.stat().st_mtime
    except OSError:
        return []
    c = ai._BUTLER
    if c.get("rules_m") != m:
        try:
            spec = importlib.util.spec_from_file_location("virgil_rulebook", path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            c["rules"] = [r for r in mod.RULES if isinstance(r, dict)]
        except Exception as e:
            ai._log(f"butler: rulebook unreadable: {e!r}")
            c["rules"] = []
        c["rules_m"] = m
    return c.get("rules") or []


def rule_of(ai, alarm):
    """The rule an alarm line came from: label match, longest label first
    (the board writes 'label' or 'label: detail')."""
    msg = " ".join(str(alarm or "").split())
    for r in sorted(_rules(ai), key=lambda r: -len(r.get("label", ""))):
        lab = r.get("label", "")
        if lab and (msg == lab or msg.startswith(lab + ":")
                    or msg.startswith(lab + " ")):
            return r
    return None


# ------------------------------------------------------------------- menu --
def _lane_commands():
    """torrentpi_lane.COMMANDS read with ast (never imported: importing a
    lane module twice in the board process would re-arm its state)."""
    try:
        src = (_cfg.LANES_DIR / "torrentpi_lane.py").read_text(encoding="utf-8")
        for node in ast.parse(src).body:
            if isinstance(node, ast.Assign) and any(
                    getattr(t, "id", "") == "COMMANDS" for t in node.targets):
                return ast.literal_eval(node.value)
    except Exception:
        pass
    return {}


def disabled_reason(act, target):
    """None when the action can be proposed for target, else why not."""
    m = MENU.get(act)
    if not m:
        return "not on the butler menu"
    if m.get("disabled"):
        return m["disabled"]
    if act == "recheck":
        return None
    if (act, target) not in ALLOWED_CALLS:
        return f"{act} is not allowed on {target}"
    mc = _cfg.machine(target)
    if act == "wol":
        mac = "".join(c for c in str(mc.get("mac", "")) if c in "0123456789abcdefABCDEF")
        if not (mc.get("wol") and len(mac) == 12):
            return f"{target} has no Wake-on-LAN (wol is off or no MAC in config)"
        return None
    if not mc.get("host"):
        return f"{target} has no host configured"
    if act == "stop_qbit" and _lane_commands().get("stop_qbit") != QBIT_STOP:
        return ("torrentpi_lane has no whitelisted stop_qbit command "
                "(needs the exact 60-overwatch line)")
    return None


def call_for(act, target):
    return MENU[act]["call"].format(t=target)


def menu_lines():
    out = []
    for rid, acts in RULE_MENU.items():
        for act, t in acts:
            why = disabled_reason(act, t)
            out.append(f"{rid}: {MENU[act]['label']} {t}"
                       + (f"  [disabled: {why}]" if why else ""))
    out.append("any other ERROR alarm with a rule: Re-check against live data")
    return out


def _label(p):
    t = p["target"]
    tl = _cfg.machine(t).get("label") if p["act"] != "recheck" else t
    return f"{MENU[p['act']]['label']} {tl}"


# -------------------------------------------------------------- proposals --
def _expired(p, now):
    return now - p["ts"] > TTL


def _close(ai, p, state, line, now):
    p["state"], p["closed_at"], p["result"] = state, now, line[:160]
    ai.rail(RAIL_ASK, "DONE", f"id={p['id']} {line}")


def sweep(ai, now=None):
    """Expire stale proposals (rail DONE 'expired'). Returns how many."""
    now = now or time.time()
    n = 0
    with ai._BUTLER["lock"]:
        ps = _load()
        for p in ps:
            if p["state"] in ("open", "approved") and _expired(p, now):
                _close(ai, p, "expired", "expired: not approved within 30 min", now)
                n += 1
        if n:
            _save(ps)
    return n


def propose(ai, sev, alarm, why="", now=None):
    """A real rulebook alarm fired. Returns the new proposal or None."""
    if sev != "ERROR":
        return None
    now = now or time.time()
    rule = rule_of(ai, alarm)
    if rule is None:
        return None
    pick = None
    for act, t in RULE_MENU.get(rule["id"], []):
        if disabled_reason(act, t) is None:
            pick = (act, t)
            break
    if pick is None:
        pick = ("recheck", rule["id"])
    act, target = pick
    with ai._BUTLER["lock"]:
        ps = _load()
        for p in ps:
            if p["state"] in ("open", "approved") and _expired(p, now):
                _close(ai, p, "expired", "expired: not approved within 30 min", now)
        if any(p["target"] == target and p["state"] in ("open", "approved")
               for p in ps):
            _save(ps)
            return None
        p = {"id": uuid.uuid4().hex[:6], "act": act, "target": target,
             "rule": rule["id"], "evidence": " ".join(str(alarm).split())[:160],
             "why": " ".join(str(why or "").split())[:120], "ts": now,
             "state": "open"}
        ps.append(p)
        _save(ps)
    line = (f"id={p['id']} act={act} target={target} :: {_label(p)} :: "
            f"evidence: {p['evidence'][:110]}")
    if p["why"]:
        line += f" :: {p['why'][:80]}"
    ai.rail(RAIL_ASK, "TASK", line)
    ai._log(f"butler: proposed {act} {target}")
    return p


def _find(ps, pid):
    return next((p for p in ps if p["id"] == str(pid)), None)


def recheck(ai, p):
    rule = next((r for r in _rules(ai) if r.get("id") == p["rule"]), None)
    if rule is None:
        return "rule is gone from the rulebook"
    snap = ai._snap()
    if not snap:
        return "no live board data to check against"
    try:
        res = rule["check"](snap)
    except Exception as e:
        return f"check crashed: {type(e).__name__}"
    if isinstance(res, list):
        return "event rule: nothing ongoing to re-check"
    if res:
        return f"still tripped: {rule['label']}" + (f": {res}" if isinstance(res, str) else "")
    return f"clear now: {rule['label']} passes on live data"


def act(ai, pid, verb, rest="", now=None):
    """/butler <id> approve|nah|done ok|fail <msg>. Returns (ok, detail)."""
    now = now or time.time()
    verb = (verb or "").lower()
    with ai._BUTLER["lock"]:
        ps = _load()
        p = _find(ps, pid)
        if p is None:
            return False, f"no proposal {pid}"
        if verb == "done":
            if p["state"] != "approved":
                return False, f"proposal {pid} is {p['state']}, not approved"
            ok = rest.split(" ", 1)[0].lower() == "ok"
            msg = rest.split(" ", 1)[1] if " " in rest else ""
            _close(ai, p, "done" if ok else "failed",
                   ("done" if ok else "failed") + (f": {msg}" if msg else ""), now)
            _save(ps)
            ai._log(f"butler: {p['act']} {p['target']} -> {'OK' if ok else 'FAIL'}")
            return True, "recorded"
        if p["state"] != "open":
            return False, f"proposal {pid} is already {p['state']}"
        if _expired(p, now):
            _close(ai, p, "expired", "expired: approve refused, too late", now)
            _save(ps)
            return False, "that proposal expired (30 min)"
        if verb in ("nah", "no", "decline"):
            _close(ai, p, "declined", "declined", now)
            _save(ps)
            ai._log(f"butler: declined {p['act']} {p['target']}")
            return True, "declined"
        if verb != "approve":
            return False, "use /butler <id> approve or /butler <id> nah"
        why = disabled_reason(p["act"], p["target"])
        if why:
            _close(ai, p, "refused", f"refused: {why}", now)
            _save(ps)
            return False, why
        if p["act"] == "recheck":
            res = recheck(ai, p)
            _close(ai, p, "done", f"re-checked: {res}", now)
            _save(ps)
            ai._log(f"butler: recheck {p['rule']}")
            return True, res
        p["state"], p["approved_at"] = "approved", now
        _save(ps)
        call = call_for(p["act"], p["target"])
    ai.rail(RAIL_ASK, "STEP", f"id={p['id']} go call={call}")
    ai._log(f"butler: approved {p['act']} {p['target']}")
    return True, f"approved: {_label(p)}"


def status_lines():
    ps = [p for p in _load() if p["state"] in ("open", "approved")]
    if not ps:
        return ["no open proposals"]
    return [f"{p['id']}: {p['act']} {p['target']} ({p['state']}, "
            f"{max(0, int((TTL - (time.time() - p['ts'])) // 60))} min left)"
            for p in ps]


# ---------------------------------------------------- G.R.I.P.E. auto-close --
def _ts(iso):
    try:
        return datetime.datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def auto_close(ai, now=None):
    """Close [alarm] gripes whose alarm went quiet for 2 rounds and whose
    rule now passes on live data. Returns the closed item ids."""
    now = now or time.time()
    snap = ai._snap()
    closed = []
    for i in ai.gripe_store.items():
        if i.get("state") != "open" or i.get("src") != "alarm":
            continue
        last = _ts(i.get("last") or i.get("ts"))
        if last is None or now - last < QUIET_SECS:
            continue
        rule = rule_of(ai, i.get("why", ""))
        note = None
        if rule is not None:
            if not snap:
                continue                        # can't verify: leave it open
            try:
                res = rule["check"](snap)
            except Exception:
                res = []                        # treated as event/unknown below
            if isinstance(res, list):
                note = (f"resolved: quiet for 2 rounds ({rule['label']} is an "
                        "event rule), resolved_by quiet")
            elif res:
                continue                        # still unhealthy
            else:
                note = (f"resolved: {rule['label']} check passes on live data, "
                        "quiet for 2 rounds")
        else:
            note = "resolved: quiet for 2 rounds (no rule to check), resolved_by quiet"
        if ai.gripe_store.resolve(i["id"], note):
            closed.append(i["id"])
            ai._log(f"G.R.I.P.E. auto-closed {i['id']}: {note[:80]}")
    return closed
