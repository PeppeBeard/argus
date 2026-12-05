"""ARGUS RULEBOOK - your fleet rules. A living file: edit, save, done.

The board re-reads this file on the next check after you save it (no
restart). A broken edit is rejected and the previous rules keep running;
the CONSOLE tab says why.

Each rule is a dict:
  id     unique name (also the anti-spam key)
  lane   which tile it is about (katana / nas / torrentpi)
  label  what the alarm says
  sev    "warn" or "error"
  every  "round"  = checked by the 30-minute patrol
         "sentry" = checked every 60 seconds (security + drive health)
  check  function(snapshot) returning one of:
           False/None      quiet
           True or a text  TRIPPED (a state: alarms once, then CLEARED
                           after 2 quiet checks). A text is added to label.
           a list of (key, text) EVENTS: each new key alarms once.
                           Put a value in the key and a change re-alarms.

snapshot = the board's live data, e.g. s["nas"]["nas_temp_c"].
Rules added 2026-12-04 from the owner's brief: "anything new trying to connect
to the Pis that isn't an added user" + "an eye on the drives so we know if
a drive starts to fail, so we can lean on the parity drive fast".
"""
import time

import argus_config as _cfg

# ----------------------------------------------------------- who is known ---
# Accounts allowed to log in over SSH, per box. Anyone else = alarm.
def _known_users():
    out = {}
    for role, m in (_cfg.get("machines") or {}).items():
        mm = _cfg.machine(role)
        out[role] = {u for u in (mm["board_user"], mm["admin_user"]) if u}
    for role, users in (_cfg.get("known_ssh_users") or {}).items():
        out.setdefault(role, set()).update(users)
    return out


KNOWN_USERS = _known_users()
# Machines allowed to connect (SSH / SMB / web UI). Anyone else = alarm.
def _known_ips():
    out = {}
    name, ip = _cfg.board_self()
    if ip:
        out[ip] = name
    for role in (_cfg.get("machines") or {}):
        m = _cfg.machine(role)
        if m["host"]:
            out[m["host"]] = m["label"]
    return out


KNOWN_IPS = _known_ips()
# ---------------------------------------------------------- drive health ---
DRIVE_HOT_C = 50          # WD Red Plus rated to 65C; 50 means airflow trouble
PARITY_HINT = ("SnapRAID parity can rebuild it: back up what you can, "
               "replace the drive, then 'snapraid fix'")

FAIL_KINDS = {"invalid": "unknown user", "failed": "failed login",
              "preauth": "rejected key", "maxauth": "too many tries",
              "notallowed": "user not allowed in", "refused": "refused"}


def _num(v):
    """Lanes send some numbers as text ('48.2', '37%'). None if not a number."""
    try:
        return float(str(v).strip().rstrip("%'C"))
    except (TypeError, ValueError):
        return None


def _ge(v, limit):
    n = _num(v)
    return n is not None and n >= limit


def _host(s, lane):
    return s.get(lane) or {}


def _visitors(lane, prefix):
    """Unknown accounts/machines logging in, and failed attempts per IP."""
    def check(s):
        h = _host(s, lane)
        out = []
        fails = {}
        for e in h.get(prefix + "_sec_events") or []:
            user, ip, kind = e.get("user", ""), e.get("ip", ""), e.get("kind")
            if kind == "login":
                who = []
                if user not in KNOWN_USERS.get(lane, set()):
                    who.append(f"unknown account '{user}'")
                if ip not in KNOWN_IPS:
                    who.append(f"unknown machine {ip}")
                if who:
                    out.append((e["key"], f"LOGIN by {' from '.join(who)}"
                                f" (as {user} from {ip}, {e.get('how', '')})"))
            elif kind in FAIL_KINDS:
                bucket = int(e.get("ts", 0) // 600)        # 10-min window
                f = fails.setdefault((ip, bucket), {"n": 0, "users": set(),
                                                    "kinds": set()})
                f["n"] += 1
                f["users"].add(user or "?")
                f["kinds"].add(FAIL_KINDS[kind])
        for (ip, bucket), f in fails.items():
            where = KNOWN_IPS.get(ip, "unknown machine")
            out.append((f"fail|{ip}|{bucket}|{f['n'] >= 5}",
                        f"{f['n']} bad login attempt(s) from {ip} ({where}):"
                        f" {', '.join(sorted(f['kinds']))};"
                        f" accounts tried: {', '.join(sorted(f['users']))}"))
        return out
    return check


def _strangers(lane, prefix):
    """Machines connected right now that aren't on KNOWN_IPS."""
    def check(s):
        hour = int(time.time() // 3600)
        port_name = {22: "SSH", 80: "web UI", 443: "web UI", 139: "SMB",
                     445: "SMB", 8080: "qBit UI"}
        return [(f"{p['ip']}|{p['port']}|{hour}",
                 f"unknown machine {p['ip']} connected to"
                 f" {port_name.get(p['port'], p['port'])}")
                for p in _host(s, lane).get(prefix + "_sec_peers") or []
                if p.get("ip") not in KNOWN_IPS]
    return check


def _blind(lane, prefix, alive_key):
    """The watch itself is broken (usually the sudoers line is missing)."""
    def check(s):
        h = _host(s, lane)
        if h.get(alive_key) and h.get(prefix + "_ssh") \
                and h.get(prefix + "_sec_ok") is False:
            return h.get(prefix + "_sec_err") or "login log unreadable"
        return False
    return check


def _drive_trouble(s):
    out = []
    for d in _host(s, "nas").get("nas_smart") or []:
        if d.get("state") != "ok":
            continue
        name = f"{d.get('role', '?')} drive {d.get('dev', '?')} ({d.get('serial', '?')})"
        base = d.get("base") or {}
        if d.get("passed") is False:
            out.append((f"fail|{d['serial']}", f"{name} FAILED its SMART health"
                        f" check. {PARITY_HINT}"))
        for attr, what in (("pending", "sectors waiting to be remapped"),
                           ("offline_unc", "unreadable sectors")):
            v = d.get(attr) or 0
            if v > 0:
                out.append((f"{attr}|{d['serial']}|{v}",
                            f"{name}: {v} {what}. Early failure sign. {PARITY_HINT}"))
        for attr, what in (("realloc", "reallocated sectors"),
                           ("uncorrect", "uncorrectable errors")):
            v, b = d.get(attr) or 0, base.get(attr) or 0
            if v > b:
                out.append((f"{attr}|{d['serial']}|{v}",
                            f"{name}: {what} rose {b} -> {v}. The drive is"
                            f" wearing out. {PARITY_HINT}"))
        v, b = d.get("crc") or 0, base.get("crc") or 0
        if v > b:
            out.append((f"crc|{d['serial']}|{v}",
                        f"{name}: cable/link errors rose {b} -> {v}. Reseat"
                        f" the SATA cable; the drive itself may be fine"))
        t = d.get("temp")
        if t is not None and t >= DRIVE_HOT_C:
            out.append((f"temp|{d['serial']}|{time.strftime('%Y%m%d')}",
                        f"{name} running hot: {t}C (limit {DRIVE_HOT_C}C)"))
    return out


def _drive_blind(s):
    h = _host(s, "nas")
    if not (h.get("nas_alive") and h.get("nas_ssh")):
        return False
    bad = [f"{d.get('dev', '?')}: {d.get('err') or d.get('state')}"
           for d in h.get("nas_smart") or []
           if d.get("state") in ("refused", "unreadable")]
    return "; ".join(bad) if bad else False


SYNC_OVERDUE_H = 36       # nightly sync at 03:00; 36h = one missed night


def _raid(s):
    r = _host(s, "nas").get("nas_raid") or {}
    return r if r.get("installed") else None


def _sync_overdue(s):
    r = _raid(s)
    if not r or r.get("running"):
        return False
    last = (_num((r.get("state") or {}).get("last_sync_ok"))
            or _num(r.get("content_mtime")))   # manual syncs outside the panel
    if not last:
        return "no successful sync recorded yet"
    h = (time.time() - last) / 3600
    return f"last good sync {h:.0f}h ago" if h > SYNC_OVERDUE_H else False


def _raid_job(s):
    """A finished SnapRAID job that errored or refused (one alarm per job)."""
    r = _raid(s)
    if not r or r.get("running"):
        return []
    st = r.get("state") or {}
    res = st.get("job_result", "")
    if res.startswith("error") or res.startswith("refused"):
        hint = (" Files were deleted since the last sync: if that was on"
                " purpose press FORCE SYNC, if not restore them first."
                if res.startswith("refused") else
                " See the NAS tile log or /var/lib/overwatch-snapraid/current.log.")
        return [(f"{st.get('job')}|{st.get('job_ended')}",
                 f"{str(st.get('job', '?')).upper()} {res}.{hint}")]
    return []


def _raid_danger(s):
    r = _raid(s)
    if not r:
        return False
    bad = [x for x in r.get("status") or []
           if "DANGER" in x or ("error" in x.lower() and "no error" not in x.lower())]
    return "; ".join(bad)[:200] if bad else False


# ------------------------------------------------ auto-detect lanes ---
# LINUX BOX lanes build themselves from lanes/caps/ modules. Each module
# flags its own alarm cards (container down, VPN leak, RAID degraded, SMART
# trouble, drive missing...), so these few rules cover any box, any number
# of them, with no per-machine code. Right-click a card > MUTE ALARMS to
# silence one; HIDE only hides it from the tile.
AUTO_CONFIRM = 2          # an alarm must hold for 2 sentry checks (no flaps)
_AUTO = {"streak": {}, "inc": {}}


# Until the old NAS / TORRENTPI lanes retire, a box can be watched twice.
# For a machine still bound to one of those roles, the auto rules stay
# quiet on what the old lane's rules already cover (SSH, SMART, SnapRAID,
# drive count, leak, dead, vitals); alarms only auto lanes know (other
# containers, failed services, mdadm, ZFS, OMV, tunnels) still fire.
LEGACY_ROLES = ("nas", "torrentpi")
LEGACY_COVERED = ("smart:", "snapraid:", "disk:", "docker:_leak")


def _legacy():
    return {_cfg.lane_binding(r) for r in LEGACY_ROLES} - {""}


def _auto(s, skip_legacy=False):
    old = _legacy() if skip_legacy else set()
    return [(lid, d) for lid, d in s.items()
            if isinstance(d, dict) and d.get("auto") and d.get("machine") not in old]


def _auto_name(lid, d):
    return str(d.get("label") or lid).upper()


def _auto_alarms(s):
    """EVENTS: one alarm per incident. When it clears and comes back later
    it is a new incident and alarms again."""
    now_keys, out, old = set(), [], _legacy()
    for lid, d in _auto(s):
        if not d.get("ssh"):
            continue
        for a in d.get("alarms") or []:
            if d.get("machine") in old and a["key"].startswith(LEGACY_COVERED):
                continue
            k = f"{lid}|{a['key']}"
            now_keys.add(k)
            n = _AUTO["streak"][k] = _AUTO["streak"].get(k, 0) + 1
            if n >= AUTO_CONFIRM:
                inc = _AUTO["inc"].get(k, 0)
                out.append((f"{k}|{a.get('state')}|{inc}",
                            f"{_auto_name(lid, d)}: {a.get('text', '')}"))
    for k in [k for k in _AUTO["streak"] if k not in now_keys]:
        del _AUTO["streak"][k]
        _AUTO["inc"][k] = _AUTO["inc"].get(k, 0) + 1
    return out


def _auto_sec(s):
    """Same visitor policy as the NAS/TorrentPi lanes, for every auto lane
    whose SSH WATCH module is on. Known users are per machine."""
    out = []
    for lid, d in _auto(s, skip_legacy=True):
        sec = d.get("sec") or {}
        fake = {lid: {"x_sec_events": sorted((sec.get("events") or {}).values(),
                                             key=lambda e: e["ts"])}}
        KNOWN_USERS.setdefault(lid, KNOWN_USERS.get(d.get("machine"), set()))
        for key, text in _visitors(lid, "x")(fake):
            out.append((f"{lid}|{key}", f"{_auto_name(lid, d)} SSH: {text}"))
    return out


def _auto_strangers(s):
    out = []
    for lid, d in _auto(s, skip_legacy=True):
        fake = {lid: {"x_sec_peers": (d.get("sec") or {}).get("peers") or []}}
        for key, text in _strangers(lid, "x")(fake):
            out.append((f"{lid}|{key}", f"{_auto_name(lid, d)}: {text}"))
    return out


def _auto_blind(s):
    return [(f"{lid}|{(d.get('sec') or {}).get('err')}",
             f"{_auto_name(lid, d)} login watch is BLIND: "
             f"{(d.get('sec') or {}).get('err') or 'journal unreadable'}")
            for lid, d in _auto(s, skip_legacy=True)
            if d.get("ssh") and (d.get("sec") or {}).get("ok") is False]


def _auto_dead(s):
    dead = [_auto_name(lid, d) for lid, d in _auto(s, skip_legacy=True) if d.get("alive") is False]
    return ", ".join(dead) if dead else False


def _auto_vitals(s):
    bad = []
    for lid, d in _auto(s, skip_legacy=True):
        n = _auto_name(lid, d)
        if _ge(d.get("temp_c"), 75):
            bad.append(f"{n} {d['temp_c']:.0f}C")
        if _ge(d.get("ram_pct"), 95):
            bad.append(f"{n} RAM {d['ram_pct']:.0f}%")
        for k in d.get("disks") or []:
            if _ge(k.get("pct"), 90):
                bad.append(f"{n} {k.get('mount')} {k['pct']:.0f}% full")
    return "; ".join(bad) if bad else False


def _katana(s):
    return s.get("katana", {})


RULES = [
    # ------------------------------------------------ security (sentry) ---
    dict(id="pi_visitors", lane="torrentpi", sev="error", every="sentry",
         label="TorrentPi SSH", check=_visitors("torrentpi", "pi")),
    dict(id="nas_visitors", lane="nas", sev="error", every="sentry",
         label="NAS SSH", check=_visitors("nas", "nas")),
    dict(id="pi_strangers", lane="torrentpi", sev="warn", every="sentry",
         label="TorrentPi", check=_strangers("torrentpi", "pi")),
    dict(id="nas_strangers", lane="nas", sev="warn", every="sentry",
         label="NAS", check=_strangers("nas", "nas")),
    dict(id="pi_sentry_blind", lane="torrentpi", sev="warn", every="sentry",
         label="TorrentPi login watch is BLIND",
         check=_blind("torrentpi", "pi", "pi_alive")),
    dict(id="nas_sentry_blind", lane="nas", sev="warn", every="sentry",
         label="NAS login watch is BLIND",
         check=_blind("nas", "nas", "nas_alive")),
    # --------------------------------------------- drive health (sentry) ---
    dict(id="nas_drive_trouble", lane="nas", sev="error", every="sentry",
         label="NAS DRIVE", check=_drive_trouble),
    dict(id="nas_drive_blind", lane="nas", sev="warn", every="sentry",
         label="NAS drive health is BLIND", check=_drive_blind),
    dict(id="nas_drive_drop", lane="nas", sev="error", every="sentry",
         label="NAS array drive count changed (expected 4)",
         check=lambda s: len(_host(s, "nas").get("nas_drives") or []) > 0
         and len(s["nas"]["nas_drives"]) != 4),
    # ------------------------------------------------ SnapRAID (sentry) ---
    dict(id="raid_sync_overdue", lane="nas", sev="warn", every="sentry",
         label="SnapRAID parity is STALE", check=_sync_overdue),
    dict(id="raid_job_failed", lane="nas", sev="error", every="sentry",
         label="SnapRAID", check=_raid_job),
    dict(id="raid_danger", lane="nas", sev="error", every="sentry",
         label="SnapRAID reports errors", check=_raid_danger),
    # ------------------------------------- auto-detect lanes (sentry) ---
    dict(id="auto_alarms", lane="auto", sev="error", every="sentry",
         label="ALARM", check=_auto_alarms),
    dict(id="auto_visitors", lane="auto", sev="error", every="sentry",
         label="SSH", check=_auto_sec),
    dict(id="auto_strangers", lane="auto", sev="warn", every="sentry",
         label="UNKNOWN MACHINE", check=_auto_strangers),
    dict(id="auto_sentry_blind", lane="auto", sev="warn", every="sentry",
         label="WATCH", check=_auto_blind),
    dict(id="auto_dead", lane="auto", sev="error", every="round",
         label="UNREACHABLE", check=_auto_dead),
    dict(id="auto_vitals", lane="auto", sev="warn", every="round",
         label="RUNNING HOT / FULL", check=_auto_vitals),
    # ---------------------------------------------- vitals (30-min round) ---
    dict(id="kat_cpu", lane="katana", sev="warn", every="round",
         label="MAIN PC CPU pegged >=95%",
         check=lambda s: _ge(_katana(s).get("cpu"), 95)),
    dict(id="kat_ram", lane="katana", sev="warn", every="round",
         label="MAIN PC RAM >=90%",
         check=lambda s: _ge(_katana(s).get("ram_pct"), 90)),
    dict(id="kat_gpu_temp", lane="katana", sev="warn", every="round",
         label="MAIN PC GPU temp >=85C",
         check=lambda s: _ge(_katana(s).get("gpu_temp"), 85)),
    dict(id="kat_disk", lane="katana", sev="warn", every="round",
         label="MAIN PC disk >=90% used",
         check=lambda s: any(_ge(x.get("pct"), 90)
                             for x in _katana(s).get("disks", []))),
    dict(id="nas_dead", lane="nas", sev="error", every="round",
         label="NAS host UNREACHABLE",
         check=lambda s: _host(s, "nas").get("nas_alive") is False),
    dict(id="nas_temp", lane="nas", sev="warn", every="round",
         label="NAS temp >=55C",
         check=lambda s: _ge(_host(s, "nas").get("nas_temp_c"), 55)),
    dict(id="nas_share", lane="nas", sev="warn", every="round",
         label="NAS vault share >=90% used",
         check=lambda s: any(_ge(x.get("pct"), 90)
                             for x in _host(s, "nas").get("nas_shares", []))),
    dict(id="pi_dead", lane="torrentpi", sev="error", every="round",
         label="TorrentPi host UNREACHABLE",
         check=lambda s: _host(s, "torrentpi").get("pi_alive") is False),
    dict(id="pi_soc", lane="torrentpi", sev="warn", every="round",
         label="Pi SoC temp >=70C",
         check=lambda s: _ge(_host(s, "torrentpi").get("pi_temp_c"), 70)),
    dict(id="pi_sd", lane="torrentpi", sev="warn", every="round",
         label="Pi SD card >=85% used",
         check=lambda s: _ge(_host(s, "torrentpi").get("pi_disk_pct"), 85)),
    dict(id="pi_vpn_leak", lane="torrentpi", sev="error", every="round",
         label="qBit UP but VPN DOWN (tunnel leak)",
         check=lambda s: (_host(s, "torrentpi").get("pi_qbit") == "UP"
                          and _host(s, "torrentpi").get("pi_vpn") == "DOWN")),
]
