"""TORRENTPI LANE — v2 tile board tenant (host: from config).
Declarative content spec: collect stays deep-SSH; render builds a spec
{pre, heroes, groups} and the HOST layout engine renders it in the
active uniform (hybrid/cards/rows).
"""
import importlib
import lane_layout
importlib.reload(lane_layout)   # shared lane look: edits go live on the next lane save
import re
import subprocess

LANE_ID = "torrentpi"
TITLE = "TORRENTPI"
RENDER_FN = "render_torrentpi"
import argus_config as _cfg
_M = _cfg.lane_machine("torrentpi")   # bound machine, %APPDATA%\Argus\config.json
NET_HOST = _M["host"]
# Raspberry Pis cannot wake from HALT, so WOL defaults to off.
WOL_OK = bool(_M["wol"])
WOL_MAC = _M["mac"]
SSH_USER = _M["board_user"]  # low-privilege board account, exact-arg sudo only
# NOTE: gluetun publishes NO ports to the LAN by design (1080/8000/8388 are
# container-internal). Tag health = docker parse (pi_vpn), NOT a port probe.
PORTS = [("SSH", 22), ("qBit", 8080)]

COLLECT_KEYS = ["pi_sec_ok", "pi_sec_err", "pi_sec_at", "pi_sec_events", "pi_sec_peers",
                "pi_alive", "pi_ports", "pi_ssh", "pi_load", "pi_temp_c",
                "pi_ram_pct", "pi_ram_mb", "pi_ram_total_mb", "pi_disk_pct",
                "pi_disk_free", "pi_vpn", "pi_qbit", "pi_docker",
                "pi_down_bps", "pi_up_bps", "pi_net_down_bps", "pi_net_up_bps"]
CONSUME_KEYS = []

_CREATE_NO_WINDOW = 0x08000000
_PREV = {}


def _container_state(line):
    """'name:status' from docker ps -> UP/DOWN. UP only when the container
    is running AND not failing its healthcheck. Old check matched the
    substring 'healthy', which 'unhealthy' contains, and any 'Up', so
    gluetun 'Up 2 hours (unhealthy)' (tunnel dead, container alive) read
    UP and the vpn-leak rule could never fire. '(health: starting)' counts
    as UP: container running, first check pending."""
    status = line.split(":", 1)[1].strip() if ":" in line else line
    if not status.startswith("Up"):
        return "DOWN"          # Exited / Restarting / Created / Dead
    if "(unhealthy)" in status:
        return "DOWN"
    return "UP"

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


def _parse_size_gb(tok):
    tok = tok.strip().upper()
    mult = {"TB": 1024**4, "GB": 1024**3, "MB": 1024**2, "KB": 1024, "B": 1}
    for suf, m in mult.items():
        if tok.endswith(suf):
            try:
                return float(tok[:-len(suf)]) * m
            except ValueError:
                return None
    try:
        return float(tok)
    except ValueError:
        return None


def _rate(prev_key, now_bytes, now_ts):
    prev_bytes = _PREV.get(prev_key)
    prev_ts = _PREV.get("ts")
    if prev_bytes is None or prev_ts is None or now_bytes is None:
        return None
    dt = now_ts - prev_ts
    if dt <= 0:
        return None
    return max(0.0, (now_bytes - prev_bytes) / dt)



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


def collect(ctx):
    import socket, time
    d = {"pi_alive": False, "pi_ports": {}}
    for name, port in PORTS:
        try:
            s = socket.create_connection((NET_HOST, port), timeout=0.4)
            s.close()
            d["pi_ports"][name] = True
            d["pi_alive"] = True
        except Exception:
            d["pi_ports"][name] = False

    if not d["pi_alive"]:
        _PREV.clear()
        return d

    out = _ssh(
        "uptime | sed 's/.*load average: //' ; "
        "vcgencmd measure_temp 2>/dev/null | tr -d \"temp=C\" ; "
        "free -m | awk '/Mem:/{print $3, $2}' ; "
        "df -h / | awk 'NR==2{print $5, $4}' ; "
        "sudo -n /usr/bin/docker ps --format '{{.Names}}:{{.Status}}' 2>/dev/null ; "
        "echo __PS_END__ ; "
        "cat /proc/net/dev | awk '/eth0|wg0/{print $1, $2, $10}' ; "
        "echo __NET_END__ ; "
        "sudo -n /usr/bin/docker stats --no-stream --format '{{.Name}} {{.NetIO}}' 2>/dev/null ; "
        "echo __DOCKER_END__")
    if out is None:
        d["pi_ssh"] = False
        return d
    d["pi_ssh"] = True
    now_ts = time.time()

    try:
        lines = out.splitlines()
        d["pi_load"] = lines[0].strip() if len(lines) > 0 else "?"
        if len(lines) > 1 and lines[1].strip():
            d["pi_temp_c"] = lines[1].strip().rstrip("'")
        if len(lines) > 2 and lines[2].strip():
            ram_m = lines[2].split()
            if len(ram_m) == 2:
                used, total = int(ram_m[0]), int(ram_m[1])
                d["pi_ram_mb"] = used
                d["pi_ram_total_mb"] = total
                d["pi_ram_pct"] = round(100 * used / total) if total else 0
        if len(lines) > 3 and lines[3].strip():
            df_parts = lines[3].split()
            if len(df_parts) == 2:
                d["pi_disk_pct"] = df_parts[0].rstrip("%")
                d["pi_disk_free"] = df_parts[1]
        d["pi_docker"] = ""
        d["pi_vpn"], d["pi_qbit"] = None, None
        netrx, nettx = 0, 0
        qbt_rx, qbt_tx = None, None
        sec = "ps"
        for l in lines[4:]:
            l = l.strip()
            if "__PS_END__" in l:
                sec = "net"; continue
            if "__NET_END__" in l:
                sec = "stats"; continue
            if "__DOCKER_END__" in l:
                break
            if not l:
                continue
            if sec == "ps":
                if "gluetun" in l:
                    d["pi_vpn"] = _container_state(l)
                if "qbittorrent" in l:
                    d["pi_qbit"] = _container_state(l)
                d["pi_docker"] += (" " if d["pi_docker"] else "") + l
            elif sec == "net":
                parts = l.split()
                if len(parts) == 3:
                    try:
                        rx, tx = int(parts[1]), int(parts[2])
                        if rx > netrx:
                            netrx, nettx = rx, tx
                    except ValueError:
                        pass
            elif sec == "stats":
                parts = l.split()
                if "qbittorrent" in l and len(parts) >= 4:
                    rx = _parse_size_gb(parts[-3])
                    tx = _parse_size_gb(parts[-1])
                    if rx is not None and tx is not None:
                        qbt_rx, qbt_tx = rx, tx
        d["pi_down_bps"] = _rate("qbt_rx", qbt_rx, now_ts)
        d["pi_up_bps"] = _rate("qbt_tx", qbt_tx, now_ts)
        d["pi_net_down_bps"] = _rate("netrx", netrx, now_ts)
        d["pi_net_up_bps"] = _rate("nettx", nettx, now_ts)
        _PREV.update({"ts": now_ts, "qbt_rx": qbt_rx, "qbt_tx": qbt_tx,
                      "netrx": netrx, "nettx": nettx})
    except Exception as e:
        d["pi_parse_err"] = str(e)
    try:
        _sec_refresh(d, "pi")
    except Exception as e:
        d["pi_sec_ok"], d["pi_sec_err"] = False, f"sentry: {e}"
    return d


# ------------------------------------------------- commands (lane_cmd) ---
# Board buttons and VIRGIL butler approvals land here. Each op runs ONE
# exact sudo line that must match /etc/sudoers.d/60-overwatch on the Pi word
# for word (exact-arg, least privilege). Nothing else is reachable: no
# arguments, no free text. `docker start` is NOT allowed by sudo on the Pi,
# so there is no start op on purpose.
COMMANDS = {
    "stop_qbit": "sudo -n /usr/bin/docker stop qbittorrent",
}


def _ssh_rc(line, timeout_s=30):
    """(returncode, combined output) for one whitelisted line."""
    r = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
         "-o", "StrictHostKeyChecking=accept-new",
         f"{SSH_USER}@{NET_HOST}", line],
        capture_output=True, text=True, timeout=timeout_s,
        creationflags=_CREATE_NO_WINDOW)
    return r.returncode, ((r.stdout or "") + (r.stderr or "")).strip()


def command(cmd, *_):
    """lane_cmd('torrentpi', '{"op": "stop_qbit"}') -> one exact sudo line."""
    import json as _json
    try:
        req = _json.loads(cmd)
        op = req.get("op") if isinstance(req, dict) else None
    except (TypeError, ValueError):
        op = None
    line = COMMANDS.get(op)
    if not line:
        return {"ok": False, "msg": f"unknown command {op!r}"}
    if not NET_HOST:
        return {"ok": False, "msg": "TorrentPi has no host configured"}
    try:
        rc, out = _ssh_rc(line)
    except Exception as e:
        return {"ok": False, "msg": f"transport: {type(e).__name__}"}
    refused = "password is required" in out or "not allowed" in out
    ok = rc == 0 and not refused and "qbittorrent" in out
    return {"ok": ok, "refused": refused,
            "msg": ("qBittorrent stopped" if ok else
                    "sudo refused (check 60-overwatch)" if refused else
                    f"stop failed: {out[-160:]}")}


CSS = lane_layout.css("#ltorrentpi") + """
/* torrentpi lane extras (engine owns the uniform classes) */
#ltorrentpi .tp-tag { display:inline-block; font-size:9px; letter-spacing:1px;
  padding:1px 6px; margin:2px 3px 2px 0; border-radius:1px;
  border:1px solid var(--border); color:var(--dim); }
#ltorrentpi .tp-tag.up { color:var(--pink); border-color:var(--pink);
  box-shadow:0 0 5px rgba(255,42,109,.4); }
"""

BODY_HTML = (
    '<div id="ltorrentpi">'
    '<div id="ltorrentpi-body">> probing...</div>'
    '</div>'
)

RENDER_JS = r"""
function tpFmt(bps){
  if(bps==null) return 'idle';
  if(bps<1) return 'idle';
  const u=['B/s','KB/s','MB/s','GB/s'];
  let i=0, v=bps;
  while(v>=1024 && i<3){ v/=1024; i++; }
  return (v>=100?Math.round(v):v.toFixed(1))+' '+u[i];
}
function render_torrentpi(d){
  const pi = d.torrentpi || {};
  const el = document.getElementById('ltorrentpi-body');
  if(!el) return;
  if(!pi.pi_alive){
    el.innerHTML = '<div style="color:var(--dim)">&gt; host silent. START UPP to wake it.'
      + '<i style="width:4px;height:4px;border-radius:50%;background:var(--red);'
      + 'box-shadow:0 0 5px var(--red);display:inline-block;margin-left:4px;'
      + 'animation:v2think 1.2s infinite;"></i></div>';
    return;
  }
  let pre = '';
  for(const [k, v] of Object.entries(pi.pi_ports || {})){
    pre += '<span class="tp-tag' + (v ? ' up' : '') + '">' + esc(k)
      + (v ? ' &#10003;' : '') + '</span>';
  }
  /* Gluetun tag from DOCKER truth (publishes no LAN ports by design) */
  pre += '<span class="tp-tag' + ((pi.pi_vpn === 'UP') ? ' up' : '') + '">Gluetun'
    + ((pi.pi_vpn === 'UP') ? ' &#10003;' : '') + '</span>';
  if(!pi.pi_ssh){
    laneSetHtml(el, pre + '<div class="grp" style="color:var(--dim)">'
      + '&gt; alive, but SSH would not speak</div>');
    return;
  }
  // ---- heroes ----
  const heroes = [];
  if(pi.pi_temp_c){
    const t = parseFloat(pi.pi_temp_c);
    heroes.push({ num: String(Math.round(t)), unit: '\u00B0C', lab: 'SOC TEMP',
                  alert: t >= 65 });
  }
  /* always 3 heroes: they used to pop in/out at 0 traffic and the row jumped */
  const tpMb = function(b){ const mb = (b || 0) / 1048576;
    return mb >= 100 ? String(Math.round(mb)) : mb.toFixed(1); };
  heroes.push({ num: tpMb(pi.pi_up_bps), unit: ' MB/s', lab: 'TORRENT UP', alert: false });
  heroes.push({ num: tpMb(pi.pi_net_down_bps), unit: ' MB/s', lab: 'NET DOWN', alert: false });
  // ---- groups ----
  const groups = [];
  const sys = [];
  if(pi.pi_load) sys.push({ lab: 'LOAD 1M',
    val: esc(String(pi.pi_load).split(',')[0]) });
  if(pi.pi_ram_pct != null) sys.push({ lab: 'RAM',
    val: esc(pi.pi_ram_pct + '% \u00B7 ' + pi.pi_ram_mb + '/' + pi.pi_ram_total_mb + ' MB'),
    pct: pi.pi_ram_pct, hot: pi.pi_ram_pct >= 85 });
  if(pi.pi_disk_pct) sys.push({ lab: 'SD CARD',
    val: esc(pi.pi_disk_pct + '% \u00B7 ' + pi.pi_disk_free + ' free'),
    pct: parseInt(pi.pi_disk_pct) || 0, hot: parseInt(pi.pi_disk_pct) >= 85 });
  if(sys.length) groups.push({ t: 'SYSTEM', cards: sys });
  groups.push({ t: 'TRAFFIC', cards: [
    { lab: 'TORRENT DOWN', val: tpFmt(pi.pi_down_bps), pct: null },
    { lab: 'TORRENT UP', val: tpFmt(pi.pi_up_bps), pct: null },
    { lab: 'PI NET DOWN', val: tpFmt(pi.pi_net_down_bps), pct: null },
    { lab: 'PI NET UP', val: tpFmt(pi.pi_net_up_bps), pct: null } ] });
  const dock = [];
  if(pi.pi_vpn) dock.push({ lab: 'GLUETUN VPN', val: esc(pi.pi_vpn) });
  if(pi.pi_qbit) dock.push({ lab: 'QBITTORRENT', val: esc(pi.pi_qbit) });
  if(dock.length) groups.push({ t: 'DOCKER', cards: dock });

  /* NET GRAPH: down (solid pink) + up (dotted red) byte-rate trend */
  const graph = {
    label: 'NET \u2014 B/S', canvasId: 'ng-torrentpi',
    series: [
      { name: 'DOWN', color: '#FF2A6D', dotted: false,
        data: pi.pi_net_down_bps || 0 },
      { name: 'UP',   color: '#FF003C', dotted: true,
        data: pi.pi_net_up_bps || 0 } ]
  };
  LANE_GRAPHS.torrentpi = graph;

  laneSetHtml(el, laneBodyHtml({ pre: pre, heroes: heroes, groups: groups,
                                graph: graph }));
}
"""
