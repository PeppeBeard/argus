"""NAS LANE — v2 tile board tenant (host: from config, Debian 13, SMB Z:).
Declarative content spec: collect stays deep-SSH; render builds a spec
{pre, heroes, groups} for the HOST layout engine (hybrid/cards/rows).
"""
import importlib
import lane_layout
importlib.reload(lane_layout)   # shared lane look: edits go live on the next lane save
import re
import subprocess
import time

LANE_ID = "nas"
TITLE = "NAS"
RENDER_FN = "render_nas"
import argus_config as _cfg
_M = _cfg.lane_machine("nas")   # bound machine, %APPDATA%\Argus\config.json
NET_HOST = _M["host"]
# Raspberry Pis cannot wake from HALT, so WOL defaults to off.
WOL_OK = bool(_M["wol"])
WOL_MAC = _M["mac"]
SSH_USER = _M["board_user"]  # low-privilege board account, exact-arg sudo only
PORTS = [("SSH", 22), ("HTTP", 80), ("HTTPS", 443), ("SMB", 445)]

COLLECT_KEYS = ["nas_raid", "nas_smart", "nas_smart_at", "nas_smart_err",
                "nas_sec_ok", "nas_sec_err", "nas_sec_at", "nas_sec_events", "nas_sec_peers",
                "nas_alive", "nas_ports", "nas_ssh", "nas_temp_c", "nas_load",
                "nas_ram_pct", "nas_ram_mb", "nas_ram_total_mb",
                "nas_os_disk_pct", "nas_os_disk_free", "nas_drives",
                "nas_shares", "nas_uptime",
                "nas_net_down_bps", "nas_net_up_bps"]
CONSUME_KEYS = []

# ------------------------------------------------------------ NAS PANEL ---
# SnapRAID control. The NAS side is /usr/local/sbin/overwatch-snapraid
# (source: extras/nas-panel/), reached ONLY through the exact sudoers
# line in /etc/sudoers.d/62-overwatch-snapraid. Its state files are
# world-readable, so the per-pulse read below needs no sudo.
RAID_BIN = _M.get("raid_bin", "/usr/local/sbin/argus-snapraid")
RAID_DIR = _M.get("raid_dir", "/var/lib/argus-snapraid")
COMMANDS = ("diff", "sync", "scrub", "stop", "refresh", "force-sync")
RAID_READ = (
    "echo __R1__ ; cat " + RAID_DIR + "/state 2>/dev/null ; "
    "echo __R2__ ; systemctl is-active overwatch-snapraid.service 2>/dev/null ; "
    "test -x " + RAID_BIN + " && echo installed ; "
    "echo __R3__ ; tail -c 2000 " + RAID_DIR + "/current.log 2>/dev/null "
    "| tr '\\r' '\\n' | grep -v '^ *$' | tail -3 ; "
    "echo __R4__ ; grep -iE 'scrubbed|error|DANGER|in progress|not synced|"
    "WARNING' " + RAID_DIR + "/status.txt 2>/dev/null | head -6 ; "
    "echo __R6__ ; stat -c %Y $(awk '/^content /{print $2}' /etc/snapraid.conf)"
    " 2>/dev/null | sort -n | tail -1 ; "
    "echo __R5__ ; for t in sync scrub ; do systemctl show -p "
    "NextElapseUSecRealtime --value overwatch-snapraid-$t.timer 2>/dev/null ;"
    " done ; ")


def _raid_parse(sect):
    st = {}
    for line in sect("__R1__").splitlines():
        k, _, v = line.partition("=")
        if k:
            st[k.strip()] = v.strip()
    r2 = sect("__R2__").split()
    nxt = [x for x in sect("__R5__").splitlines() if x.strip()]
    return {
        "installed": "installed" in r2,
        "running": bool(r2) and r2[0] == "active",
        "state": st,
        "log": [x[:140] for x in sect("__R3__").splitlines()][-3:],
        "status": [x.strip()[:140] for x in sect("__R4__").splitlines()],
        "next_sync": nxt[0] if len(nxt) > 0 else "",
        "next_scrub": nxt[1] if len(nxt) > 1 else "",
        # SnapRAID rewrites its content file at the end of every sync (and
        # scrub): fallback 'last sync' for syncs run outside the panel
        "content_mtime": (sect("__R6__").split() or [""])[-1],
    }


def command(cmd, *_):
    """Board button -> one exact sudo line on the NAS. Never anything else."""
    if cmd not in COMMANDS:
        return {"ok": False, "msg": f"unknown command {cmd!r}"}
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             f"{SSH_USER}@{NET_HOST}", f"sudo -n {RAID_BIN} {cmd}"],
            capture_output=True, text=True, timeout=30,
            creationflags=_CREATE_NO_WINDOW)
        out = ((r.stdout or "") + (r.stderr or "")).strip()
        return {"ok": r.returncode == 0, "msg": out[-240:],
                "refused": "password is required" in out
                           or "not allowed" in out}
    except Exception as e:
        return {"ok": False, "msg": f"transport: {e!r}"}

_CREATE_NO_WINDOW = 0x08000000
_PREV_NET = [0, 0, 0]   # [bytes_rx_total, bytes_tx_total, ts] shadow for rates


def _ssh(cmd, timeout_s=8):
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "StrictHostKeyChecking=accept-new",
             f"{SSH_USER}@{NET_HOST}", cmd],
            capture_output=True, text=True, timeout=timeout_s,
            creationflags=_CREATE_NO_WINDOW)
        if r.returncode == 0:
            return r.stdout.strip()
        return None
    except Exception:
        return None



# ---------------------------------------------------------------- sentry ---
# Login watch for the rulebook (rulebook.py owns the policy: who and which
# IPs are "known"). Every SEC_EVERY s this reads sshd's journal through ONE
# exact sudoers line in /etc/sudoers.d/60-overwatch, plus who is connected
# right now (ss, no sudo). If that sudoers line is missing, sudo refuses,
# <p>_sec_ok goes False and the rulebook's "sentry blind" rule says so.
# CHANGE SEC_CMD's journalctl args => update 60-overwatch too, or sudo refuses.
SEC_EVERY = 60
SEC_GREP = "Accepted|Invalid|Failed|preauth|refused|maximum"
SEC_CMD = ("echo __J__ ; sudo -n /usr/bin/journalctl -u ssh.service "
           "--since -3min -o short-unix --no-pager -q --grep '" + SEC_GREP +
           "' 2>&1 ; echo __S__ ; ss -tnH state established 2>&1 ; echo __E__")
SEC_PORTS = {22, 80, 139, 443, 445, 8080}
SEC_KEEP_S = 900          # events older than this drop out of the snapshot
# The board's own telemetry logins (every pulse) are not news.
BOARD_SELF = (SSH_USER, _cfg.board_self()[1])
_SEC = {"at": 0, "ok": None, "err": "", "events": {}, "peers": []}
_SEC_RX = [
    ("login", re.compile(r"Accepted (?P<how>\S+) for (?P<user>\S+) from (?P<ip>\S+)")),
    ("invalid", re.compile(r"Invalid user (?P<user>\S*) from (?P<ip>\S+)")),
    ("failed", re.compile(r"Failed (?P<how>\S+) for (?:invalid user )?(?P<user>\S+) from (?P<ip>\S+)")),
    ("preauth", re.compile(r"Connection closed by authenticating user (?P<user>\S+) (?P<ip>\S+) port")),
    ("maxauth", re.compile(r"maximum authentication attempts exceeded for (?:invalid user )?(?P<user>\S+) from (?P<ip>\S+)")),
    ("notallowed", re.compile(r"User (?P<user>\S+) from (?P<ip>\S+) not allowed")),
    ("refused", re.compile(r"refused connect from (?:\S+ \()?(?P<ip>[0-9a-fA-F.:]+)")),
]


def _norm_ip(ip):
    ip = ip.strip("[]()")
    return ip[7:] if ip.startswith("::ffff:") else ip


def _sec_parse(out, now):
    def sect(a, b):
        try:
            return out.split(a, 1)[1].split(b, 1)[0]
        except IndexError:
            return ""
    jr = sect("__J__", "__S__")
    sudo_err = [l for l in jr.splitlines() if l.strip().startswith("sudo:")]
    if sudo_err:
        _SEC["ok"] = False
        _SEC["err"] = sudo_err[0].strip()[:160]
    else:
        _SEC["ok"] = True
        _SEC["err"] = ""
        for line in jr.splitlines():
            parts = line.split(None, 2)
            if len(parts) < 3:
                continue
            try:
                ts = float(parts[0])
            except ValueError:
                continue
            msg = parts[2].split(": ", 1)[-1]
            for kind, rx in _SEC_RX:
                m = rx.search(msg)
                if not m:
                    continue
                g = m.groupdict()
                user, ip = g.get("user") or "", _norm_ip(g.get("ip") or "")
                if kind == "login" and (user, ip) == BOARD_SELF:
                    break
                key = f"{ts:.6f}|{kind}|{user}|{ip}"
                _SEC["events"].setdefault(key, {
                    "key": key, "ts": ts, "kind": kind, "user": user,
                    "ip": ip, "how": g.get("how") or "", "msg": msg[:160]})
                break
    for k in [k for k, e in _SEC["events"].items() if now - e["ts"] > SEC_KEEP_S]:
        del _SEC["events"][k]
    peers = []
    for line in sect("__S__", "__E__").splitlines():
        f = line.split()
        if len(f) < 4:
            continue
        loc, peer = f[-2], f[-1]
        try:
            lport = int(loc.rsplit(":", 1)[1])
        except (IndexError, ValueError):
            continue
        if lport in SEC_PORTS:
            ip = _norm_ip(peer.rsplit(":", 1)[0])
            if ip not in ("127.0.0.1", "::1"):
                peers.append({"ip": ip, "port": lport})
    _SEC["peers"] = peers


def _sec_refresh(d, prefix):
    """Fill <prefix>_sec_* from the cache; refresh it every SEC_EVERY s."""
    import time as _t
    now = _t.time()
    if now - _SEC["at"] >= SEC_EVERY:
        _SEC["at"] = now
        out = _ssh(SEC_CMD, timeout_s=15)
        if out is None:
            _SEC["ok"], _SEC["err"] = False, "ssh failed"
        else:
            _sec_parse(out, now)
    d[prefix + "_sec_ok"] = _SEC["ok"]
    d[prefix + "_sec_err"] = _SEC["err"]
    d[prefix + "_sec_at"] = _SEC["at"]
    d[prefix + "_sec_events"] = sorted(_SEC["events"].values(),
                                       key=lambda e: e["ts"])[-50:]
    d[prefix + "_sec_peers"] = _SEC["peers"]



# ----------------------------------------------------------------- SMART ---
# Drive health for the rulebook. Every SMART_EVERY s, one smartctl per array
# drive through EXACT sudoers lines in /etc/sudoers.d/60-overwatch (one line
# per drive below). '-n standby' = never spin up a sleeping drive just to ask.
# CHANGE an arg or a drive id here => update 60-overwatch too, or sudo refuses.
# A replaced drive = new by-id name = new sudoers line.
SMART_EVERY = 600
SMART_IDS = list(_M.get("smart_drives", []))   # /dev/disk/by-id names
SMART_ATTRS = {5: "realloc", 187: "uncorrect", 188: "cmd_timeout",
               197: "pending", 198: "offline_unc", 199: "crc"}
SMART_BASE = _cfg.STATE_DIR / "smart_baseline.json"
_SMART = {"at": 0, "drives": {}}


def _smart_cmd():
    parts = []
    for i in SMART_IDS:
        parts.append(f"echo __D__ {i} $(readlink -f /dev/disk/by-id/{i}) ; "
                     f"sudo -n /usr/sbin/smartctl -n standby -H -A -j "
                     f"/dev/disk/by-id/{i} 2>&1")
    return " ; ".join(parts) + " ; echo __D__ END"


def _smart_parse(out):
    import json as _j
    base = {}
    try:
        base = _j.loads(SMART_BASE.read_text(encoding="utf-8"))
    except Exception:
        pass
    changed = False
    for chunk in out.split("__D__ ")[1:]:
        head, _, body = chunk.partition("\n")
        hp = head.split()
        if not hp or hp[0] == "END":
            continue
        did = hp[0]
        dev = hp[1].rsplit("/", 1)[-1] if len(hp) > 1 else "?"
        prev = _SMART["drives"].get(did, {})
        dr = {"id": did, "dev": dev, "serial": did.rsplit("_", 1)[-1],
              "state": "ok", "err": ""}
        body = body.strip()
        if body.startswith("sudo:"):
            dr["state"], dr["err"] = "refused", body.splitlines()[0][:160]
        else:
            try:
                js = _j.loads(body)
            except Exception:
                js = None
            if js is None:
                dr["state"], dr["err"] = "unreadable", body[:160]
            else:
                es = (js.get("smartctl") or {}).get("exit_status", 0)
                if (es & 2) and "standby" in body.lower():
                    # asleep: keep last known numbers, mark standby
                    dr.update({k: v for k, v in prev.items()
                               if k not in ("state", "err", "dev")})
                    dr["state"] = "standby"
                elif es & 3:
                    msgs = (js.get("smartctl") or {}).get("messages") or []
                    dr["state"] = "unreadable"
                    dr["err"] = (msgs[0].get("string") if msgs else f"exit {es}")[:160]
                else:
                    ss = js.get("smart_status") or {}
                    dr["passed"] = ss.get("passed")
                    dr["temp"] = (js.get("temperature") or {}).get("current")
                    dr["hours"] = (js.get("power_on_time") or {}).get("hours")
                    for a in (js.get("ata_smart_attributes") or {}).get("table", []):
                        name = SMART_ATTRS.get(a.get("id"))
                        if name:
                            dr[name] = (a.get("raw") or {}).get("value")
                    dr["exit_status"] = es
                    sb = base.get(dr["serial"])
                    if sb is None:
                        base[dr["serial"]] = {n: dr.get(n) for n in SMART_ATTRS.values()}
                        changed = True
                        sb = base[dr["serial"]]
                    dr["base"] = sb
        _SMART["drives"][did] = dr
    if changed:
        try:
            SMART_BASE.write_text(_j.dumps(base, indent=1), encoding="utf-8")
        except Exception:
            pass


def _smart_refresh(d):
    import time as _t
    now = _t.time()
    if now - _SMART["at"] >= SMART_EVERY:
        _SMART["at"] = now
        out = _ssh(_smart_cmd(), timeout_s=40)
        if out is not None:
            _smart_parse(out)
        else:
            for did in SMART_IDS:
                _SMART["drives"].setdefault(did, {"id": did})
                _SMART["drives"][did].update(state="unreadable", err="ssh failed")
    roles = {x.get("name"): x.get("role") for x in d.get("nas_drives", [])}
    out = []
    for did in SMART_IDS:
        dr = dict(_SMART["drives"].get(did) or {"id": did, "state": "pending"})
        dr["role"] = roles.get(dr.get("dev"), "?")
        out.append(dr)
    d["nas_smart"] = out
    d["nas_smart_at"] = _SMART["at"]


def collect(ctx):
    import socket
    d = {"nas_alive": False, "nas_ports": {}, "nas_shares": []}
    for name, port in PORTS:
        try:
            s = socket.create_connection((NET_HOST, port), timeout=0.4)
            s.close()
            d["nas_ports"][name] = True
            d["nas_alive"] = True
        except Exception:
            d["nas_ports"][name] = False

    if not d["nas_alive"]:
        _PREV_NET[:] = [0, 0, 0]   # wake reset: no stale counters
        return d

    try:
        import psutil
        _drv = (_cfg.get("nas_share_drive") or "").rstrip(":\\")
        if not _drv:
            raise RuntimeError("no share drive configured")
        u = psutil.disk_usage(_drv + ":\\")
        d["nas_shares"].append({"share": _drv + ":", "pct": u.percent,
                                "free_gb": round(u.free / 1024**3),
                                "total_gb": round(u.total / 1024**3)})
    except Exception:
        pass

    out = _ssh(
        "echo __L1__ ; "
        "cat /sys/class/thermal/thermal_zone0/temp 2>/dev/null ; "
        "echo __L2__ ; "
        "uptime | sed 's/.*load average: //' ; "
        "echo __L3__ ; "
        "free -m | awk 'NR==2{print $2, $3}' ; "
        "echo __L4__ ; "
        "df -h / | awk 'NR==2{print $5, $4}' ; "
        "echo __L7__ ; "
        "lsblk -P -o NAME,UUID,SIZE,MODEL,TYPE,PKNAME 2>/dev/null "
        "| grep -e 'TYPE=\"disk\"' -e 'TYPE=\"part\"' "
        "| grep -v -e loop -e mmcblk -e zram ; "
        "echo __L8__ ; "
        "grep '^data d' /etc/snapraid.conf 2>/dev/null ; "
        "echo __L6__ ; "
        "uptime -p ; "
        "echo __L9__ ; "
        "cat /proc/net/dev | awk '$1 ~ /:/ {print $1, $2, $10}' ; "
        + RAID_READ +
        "echo __END__")
    if out is None:
        d["nas_ssh"] = False
        return d
    d["nas_ssh"] = True

    try:
        def sect(mark):
            try:
                return out.split(mark)[1].split("__")[0].strip()
            except IndexError:
                return ""

        temp_raw = sect("__L1__")
        if temp_raw.isdigit():
            d["nas_temp_c"] = round(int(temp_raw) / 1000, 1)
        d["nas_load"] = sect("__L2__")
        ram = sect("__L3__").split()
        if len(ram) == 2 and ram[0].isdigit():
            total, used = int(ram[0]), int(ram[1])
            d["nas_ram_mb"] = used
            d["nas_ram_total_mb"] = total
            d["nas_ram_pct"] = round(100 * used / total) if total else 0
        df = sect("__L4__").split()
        if len(df) == 2:
            d["nas_os_disk_pct"] = df[0].rstrip("%")
            d["nas_os_disk_free"] = df[1]

        drives = []
        part_uuid_of = {}
        data_uuids = {}
        for l in sect("__L8__").splitlines():
            if "dev-disk-by-uuid-" in l:
                uuid = l.split("dev-disk-by-uuid-")[1].split("/")[0]
                name = l.split()[1] if len(l.split()) > 2 else "?"
                data_uuids[uuid] = name
        lsblk_lines = sect("__L7__").splitlines()

        def kv(line, key):
            mm = re.search(key + r'="([^"]*)"', line)
            return mm.group(1) if mm else ""

        for l in lsblk_lines:
            if kv(l, "TYPE") == "part":
                pk, uuid = kv(l, "PKNAME"), kv(l, "UUID")
                if pk and uuid:
                    part_uuid_of.setdefault(pk, uuid)
        for l in lsblk_lines:
            if kv(l, "TYPE") != "disk":
                continue
            dev, size, model = kv(l, "NAME"), kv(l, "SIZE"), kv(l, "MODEL")
            if not dev:
                continue
            uuid = part_uuid_of.get(dev, "")
            role = ("DATA (" + data_uuids[uuid] + ")") if uuid in data_uuids else "PARITY"
            drives.append({"name": dev, "size": size,
                           "model": model, "role": role})
        if drives:
            d["nas_drives"] = drives
        if "__R1__" in out:
            d["nas_raid"] = _raid_parse(sect)
        upt = sect("__L6__")
        if upt:
            d["nas_uptime"] = upt

        # __L9__: per-interface RX/TX byte counters -> total delta rates
        now_ts = time.time()
        netrx, nettx = 0, 0
        for l in sect("__L9__").splitlines():
            parts = l.split()
            if len(parts) == 3 and ":" in parts[0]:
                iface = parts[0].rstrip(":")
                if iface == "lo":
                    continue
                try:
                    rx, tx = int(parts[1]), int(parts[2])
                    netrx += rx
                    nettx += tx
                except ValueError:
                    pass
        p_rx, p_tx, p_ts = _PREV_NET[0], _PREV_NET[1], _PREV_NET[2]
        dt = now_ts - p_ts if p_ts else 0
        if dt > 0.5:
            d["nas_net_down_bps"] = round(max(0, netrx - p_rx) / dt)
            d["nas_net_up_bps"] = round(max(0, nettx - p_tx) / dt)
        _PREV_NET[:] = [netrx, nettx, now_ts]
    except Exception as e:
        d["nas_parse_err"] = str(e)
    try:
        _smart_refresh(d)
    except Exception as e:
        d["nas_smart_err"] = f"smart: {e}"
    try:
        _sec_refresh(d, "nas")
    except Exception as e:
        d["nas_sec_ok"], d["nas_sec_err"] = False, f"sentry: {e}"
    return d


CSS = lane_layout.css("#lnas") + """
/* nas lane extras (engine owns the uniform classes) */
#lnas .np-tag { display:inline-block; font-size:9px; letter-spacing:1px;
  padding:1px 6px; margin:2px 3px 2px 0; border-radius:1px;
  border:1px solid var(--border); color:var(--dim); }
#lnas .np-log { font-size:9px; line-height:12px; color:var(--dim);
  margin:4px 0; white-space:pre-wrap; word-break:break-all; }
#lnas .np-ctrl { margin-top:6px; justify-content:flex-start; gap:6px; }
#lnas .np-log { border-left:2px solid rgba(255,0,60,.35); background:rgba(6,5,9,.70);
  padding:4px 8px; margin:5px 0 0 0; }
#lnas .np-msg { font-size:9px; margin-top:4px; color:var(--pink); }
#lnas .np-msg.err { color:#B44DFF; }
#lnas .np-tag.up { color:var(--pink); border-color:var(--pink);
  box-shadow:0 0 5px rgba(255,42,109,.4); }
"""

BODY_HTML = (
    '<div id="lnas">'
    '<div id="lnas-body">> probing...</div>'
    '</div>'
)

RENDER_JS = r"""
function render_nas(d){
  const nas = d.nas || {};
  const el = document.getElementById('lnas-body');
  if(!el) return;
  if(!nas.nas_alive){
    el.innerHTML = '<div style="color:var(--dim)">&gt; vault silent. START UPP to wake it.'
      + '<i style="width:4px;height:4px;border-radius:50%;background:var(--red);'
      + 'box-shadow:0 0 5px var(--red);display:inline-block;margin-left:4px;'
      + 'animation:v2think 1.2s infinite;"></i></div>';
    return;
  }
  let pre = '';
  for(const [k, v] of Object.entries(nas.nas_ports || {})){
    pre += '<span class="np-tag' + (v ? ' up' : '') + '">' + esc(k)
      + (v ? ' &#10003;' : '') + '</span>';
  }
  if(!nas.nas_ssh){
    laneSetHtml(el, pre + '<div class="grp" style="color:var(--dim)">'
      + '&gt; alive, but SSH would not speak</div>');
    return;
  }
  // ---- heroes ----
  const heroes = [];
  if(nas.nas_temp_c != null){
    heroes.push({ num: String(Math.round(nas.nas_temp_c)), unit: '\u00B0C',
                  lab: 'TEMP', alert: nas.nas_temp_c >= 55 });
  }
  const zshare = (nas.nas_shares || [])[0];
  if(zshare){
    heroes.push({ num: String(Math.round(zshare.pct)), unit: '%',
                  lab: 'VAULT USED', alert: zshare.pct >= 90 });
  }
  if(nas.nas_uptime){
    const up = String(nas.nas_uptime).replace('up ','');
    /* uptime -p: "up 1 week, 5 days, 4 hours, 31 minutes" (years too) */
    const ut = k => { const m = up.match(new RegExp('(\\d+)\\s*' + k)); return m ? +m[1] : 0; };
    const dd = 365 * ut('y') + 7 * ut('w') + ut('d'), hh = ut('h'), mm = ut('m');
    const upTxt = dd ? (dd + 'd ' + hh + 'h') : (hh ? (hh + 'h ' + mm + 'm')
                : (/\d/.test(up) ? mm + 'm' : esc(up)));
    heroes.push({ num: upTxt, unit: '',
                  lab: 'UPTIME', alert: false });
  }
  // ---- groups ----
  const groups = [];
  const arr = [];
  const smartOf = {};
  for(const sm of nas.nas_smart || []){ if(sm.dev) smartOf[sm.dev] = sm; }
  for(const dr of nas.nas_drives || []){
    const sm = smartOf[dr.name];
    let st = '';
    let hot = false;
    if(sm){
      const bad = sm.passed === false || (sm.pending || 0) > 0
        || (sm.offline_unc || 0) > 0
        || (sm.base && (sm.realloc || 0) > (sm.base.realloc || 0));
      if(sm.state === 'standby') st = ' \u00B7 SMART zz';
      else if(sm.state !== 'ok') st = ' \u00B7 SMART ?';
      else st = ' \u00B7 SMART ' + (bad ? '!!' : 'OK')
        + (sm.temp != null ? ' ' + esc(sm.temp) + '\u00B0C' : '');
      hot = bad;
    }
    arr.push({ lab: esc(dr.role) + ' \u00B7 ' + esc(dr.name),
               val: esc(dr.size) + ' \u00B7 ' + esc(dr.model || '?') + (hot ? nasHot(st) : st) });
  }
  const arrGroup = arr.length ? { t: 'ARRAY \u2014 SNAPRAID', cards: arr } : null;
  const sys = [];
  if(nas.nas_load) sys.push({ lab: 'LOAD 1M',
    val: esc(String(nas.nas_load).split(',')[0]) });
  if(nas.nas_ram_pct != null) sys.push({ lab: 'RAM',
    val: esc(nas.nas_ram_pct + '% \u00B7 ' + nas.nas_ram_mb + '/' + nas.nas_ram_total_mb + ' MB'),
    pct: nas.nas_ram_pct, hot: nas.nas_ram_pct >= 85 });
  if(nas.nas_os_disk_pct) sys.push({ lab: 'OS DISK',
    val: esc(nas.nas_os_disk_pct + '% \u00B7 ' + nas.nas_os_disk_free + ' free'),
    pct: parseInt(nas.nas_os_disk_pct) || 0, hot: parseInt(nas.nas_os_disk_pct) >= 85 });
  if(zshare) sys.push({ lab: 'SHARE Z:',
    val: esc(zshare.pct + '% \u00B7 ' + zshare.free_gb + ' / ' + zshare.total_gb + ' GB'),
    pct: zshare.pct, hot: zshare.pct >= 90 });
  if(sys.length) groups.push({ t: 'SYSTEM', cards: sys });
  if(arrGroup) groups.push(arrGroup);

  /* NET GRAPH: down (solid pink) + up (dotted red) byte-rate trend */
  const graph = {
    label: 'NET \u2014 B/S', canvasId: 'ng-nas',
    series: [
      { name: 'DOWN', color: '#FF2A6D', dotted: false,
        data: nas.nas_net_down_bps || 0 },
      { name: 'UP',   color: '#FF003C', dotted: true,
        data: nas.nas_net_up_bps || 0 } ]
  };
  LANE_GRAPHS.nas = graph;

  window._nasLast = d;
  /* graph goes LAST (after the SnapRAID panel) so every lane ends on its
     net graph - lane_layout revamp 2026-12-05 */
  laneSetHtml(el, laneBodyHtml({ pre: pre, heroes: heroes, groups: groups })
    + nasRaidHtml(nas.nas_raid) + netGraphHtml(graph));
}

/* ==== NAS PANEL: SnapRAID status + controls (two-click confirm) ==== */
const NASR = { arm: '', busy: '', msg: '', msgErr: false, msgAt: 0 };
function nasAge(t){
  t = parseFloat(t || 0); if(!t) return 'never';
  const s = Date.now()/1000 - t;
  if(s < 90) return Math.round(s) + 's ago';
  if(s < 5400) return Math.round(s/60) + 'm ago';
  if(s < 172800) return Math.round(s/3600) + 'h ago';
  return Math.round(s/86400) + 'd ago';
}
function nasWhen(v){
  if(!v) return '';
  const m = String(v).match(/(\d\d:\d\d)/);
  const d = String(v).match(/^(\w{3})/);
  return esc((d ? d[1] + ' ' : '') + (m ? m[1] : v));
}
function nasRaidHtml(r){
  if(!r) return '';
  if(!r.installed){
    return '<div class="grp">SNAPRAID</div>'
      + '<div style="color:var(--dim)">&gt; panel not installed on the NAS yet</div>';
  }
  const st = r.state || {};
  const lastSync = st.last_sync_ok || r.content_mtime || 0;
  const syncAge = (Date.now()/1000 - parseFloat(lastSync)) / 3600;
  const cards = [
    { lab: 'LAST SYNC', val: nasAge(lastSync)
        + (r.next_sync ? ' ' + '·' + ' next ' + nasWhen(r.next_sync) : ''),
      hot: !lastSync || syncAge > 36 },
    { lab: 'LAST SCRUB', val: nasAge(st.last_scrub_ok)
        + (r.next_scrub ? ' ' + '·' + ' next ' + nasWhen(r.next_scrub) : '') },
  ];
  if(st.diff_at){
    cards.push({ lab: 'CHANGES (DIFF ' + nasAge(st.diff_at) + ')',
      val: esc('+' + (st.diff_added || 0) + ' added, ' + (st.diff_updated || 0)
        + ' changed, -' + (st.diff_removed || 0) + ' removed'),
      hot: parseInt(st.diff_removed || 0) > 50 });
  }
  const job = esc(r.running ? ('RUNNING: ' + String(st.job || '?').toUpperCase())
    : (String(st.job || 'none').toUpperCase() + ' ' + '→' + ' ' + (st.job_result || '-')));
  cards.push({ lab: 'JOB', val: job + (r.running ? '' : (st.job_ended ? ' (' + nasAge(st.job_ended) + ')' : '')),
    hot: !r.running && /error|refused/.test(st.job_result || '') });
  for(const c of cards){ if(c.hot) c.val = nasHot(c.val); }
  let h = '<div class="grp">SNAPRAID ' + '—' + ' PARITY GUARD</div>'
    + '<div class="' + (LAYOUT === 'rows' ? 'rows' : 'grid') + '">'
    + cards.map(LAYOUT === 'rows' ? rowHtml : cardHtml).join('') + '</div>';
  const lines = (r.running ? (r.log || []) : []).concat(r.status || []);
  if(lines.length){
    h += '<div class="np-log">' + lines.map(function(x){
      return esc(x); }).join('<br>') + '</div>';
  }
  h += '<div class="tile-start tile-ctrl np-ctrl">';
  const acts = r.running ? ['stop'] : ['diff', 'sync', 'scrub'];
  if(!r.running && /refused/.test(st.job_result || '')) acts.push('force-sync');
  for(const a of acts){
    const lab = a.toUpperCase().replace('-', ' ');
    const cls = NASR.busy === a ? 'busy ' : (NASR.arm === a ? 'confirm ' : '');
    const txt = NASR.busy === a ? lab + '...' : (NASR.arm === a ? 'SURE? ' + lab : lab);
    h += '<button class="pwb ' + cls + '" onclick="nasCmd(&quot;' + a + '&quot;)">' + txt + '</button>';
  }
  h += '</div>';
  if(NASR.msg && Date.now() - NASR.msgAt < 8000){
    h += '<div class="np-msg' + (NASR.msgErr ? ' err' : '') + '">&gt; '
      + esc(NASR.msg) + '</div>';
  }
  return h;
}
function nasHot(v){ return '<span style="color:var(--red);text-shadow:0 0 5px var(--red)">' + v + '</span>'; }
function nasRedraw(){ if(window._nasLast) render_nas(window._nasLast); }
async function nasCmd(a){
  if(NASR.busy) return;
  if(a !== 'diff' && NASR.arm !== a){          /* DIFF only reads: no confirm */
    NASR.arm = a; nasRedraw();
    setTimeout(function(){ if(NASR.arm === a){ NASR.arm = ''; nasRedraw(); } }, 4000);
    return;
  }
  NASR.arm = ''; NASR.busy = a; nasRedraw();
  let r;
  try{
    if(!window.pywebview.api.lane_cmd) throw new Error('board needs a restart to enable panel buttons');
    r = JSON.parse(await window.pywebview.api.lane_cmd('nas', a));
  }catch(e){ r = { ok: false, msg: String(e && e.message || e) }; }
  NASR.busy = '';
  NASR.msgErr = !r.ok;
  NASR.msg = r.refused ? 'SUDO REFUSED: ' + (r.msg || '') : (r.msg || (r.ok ? 'sent' : 'failed'));
  NASR.msgAt = Date.now();
  try{ blog('nas panel ' + a + ' -> ' + (r.ok ? 'OK' : 'FAIL') + ': ' + (r.msg || '')); }catch(_){}
  nasRedraw();
  setTimeout(nasRedraw, 8100);
}
"""
