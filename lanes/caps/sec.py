"""SSH WATCH - who logs in, who fails to, and who is connected right now.

Reads sshd's journal for the last 3 minutes. That needs the board account
in the 'adm' or 'systemd-journal' group, or the exact sudo line the Pis
already have:
    /usr/bin/journalctl -u ssh.service --since -3min -o short-unix --no-pager -q --grep '<GREP>'
Who is connected right now comes from `ss`, no rights needed.

The tile shows recent events; the rulebook decides what is an alarm
(unknown accounts / machines, bursts of failures), with the same known
users and machines as the NAS and TorrentPi lanes.
"""
import re
import time

from caps import _sh

ID = "sec"
TITLE = "SSH WATCH"
ORDER = 60
EVERY_TICKS = 12          # 12 x 5 s = once a minute
KEEP_S = 900
GREP = "Accepted|Invalid|Failed|preauth|refused|maximum"
PORTS = {22, 80, 139, 443, 445, 8080}


def _jcmd(unit):
    return (f"journalctl -u {unit} --since -3min -o short-unix --no-pager -q "
            f"--grep '{GREP}'")


_Q = "-u $_u --since -3min -o short-unix --no-pager -q --grep '" + GREP + "'"
# plain read works only if the account may see system logs (adm group):
# otherwise journalctl hints "not seeing messages from other users".
# sudo: only the exact line; a refusal starts with "sudo:".
DETECT = ("_j=$(command -v journalctl) || exit 0; _u=; "
          "for u in ssh.service sshd.service; do "
          "systemctl cat $u >/dev/null 2>&1 && { _u=$u; echo __UNIT $u; break; }; done; "
          "[ -n \"$_u\" ] || exit 0; "
          "_e=$($_j " + _Q + " 2>&1 >/dev/null); "
          "if ! printf '%s' \"$_e\" | grep -qiE 'not seeing|insufficient|permission'; "
          "then echo __VIA plain; "
          "elif sudo -n $_j " + _Q + " 2>&1 >/dev/null | grep -q '^sudo:'; "
          "then echo __VIA locked; else echo __VIA sudo; fi")

RX = [
    ("login", re.compile(r"Accepted (?P<how>\S+) for (?P<user>\S+) from (?P<ip>\S+)")),
    ("invalid", re.compile(r"Invalid user (?P<user>\S*) from (?P<ip>\S+)")),
    ("failed", re.compile(r"Failed (?P<how>\S+) for (?:invalid user )?(?P<user>\S+) from (?P<ip>\S+)")),
    ("preauth", re.compile(r"Connection closed by authenticating user (?P<user>\S+) (?P<ip>\S+) port")),
    ("maxauth", re.compile(r"maximum authentication attempts exceeded for (?:invalid user )?(?P<user>\S+) from (?P<ip>\S+)")),
    ("notallowed", re.compile(r"User (?P<user>\S+) from (?P<ip>\S+) not allowed")),
    ("refused", re.compile(r"refused connect from (?:\S+ \()?(?P<ip>[0-9a-fA-F.:]+)")),
]


def detect(lines):
    unit = next((l.split()[1] for l in lines if l.startswith("__UNIT ")
                 and len(l.split()) > 1), None)
    # the unit name goes back into a shell line on every poll
    if not unit or not re.match(r"^[A-Za-z0-9@._-]+$", unit):
        return None
    via, _ = _sh.split_via(lines)
    if via == "locked" or via is None:
        return {"state": "locked", "unit": unit,
                "hint": "Can't read the SSH login journal. Add the board account to "
                        "the 'adm' group, or grant this exact sudo line: "
                        "/usr/bin/" + _jcmd(unit)}
    return {"state": "ok", "unit": unit, "via": via}


def poll(info, tick):
    sh = ""
    if tick % EVERY_TICKS == 1:
        sh = "echo '##J'; " + _sh.run_via(info, _jcmd(info["unit"])) + " 2>&1; "
    return sh + "echo '##S'; ss -tnH state established 2>/dev/null"


def norm_ip(ip):
    ip = ip.strip("[]()")
    return ip[7:] if ip.startswith("::ffff:") else ip


def parse(lines, info, prev):
    prev = prev or {"events": {}, "peers": [], "ok": None, "err": "", "at": 0}
    events, now = dict(prev["events"]), time.time()
    me, my_ip = info.get("_me", ""), info.get("_me_ip", "")
    part, jl, peers = None, None, []
    for l in lines:
        if l in ("##J", "##S"):
            part = l
            if l == "##J":
                jl = []
            continue
        if part == "##J":
            jl.append(l)
        elif part == "##S":
            f = l.split()
            if len(f) < 4:
                continue
            loc, peer = f[-2], f[-1]
            try:
                lport = int(loc.rsplit(":", 1)[1])
            except (IndexError, ValueError):
                continue
            ip = norm_ip(peer.rsplit(":", 1)[0])
            if lport in PORTS and ip not in ("127.0.0.1", "::1"):
                peers.append({"ip": ip, "port": lport})
    ok, err, at = prev["ok"], prev["err"], prev["at"]
    if jl is not None:
        at = now
        bad = [l for l in jl if l.strip().startswith("sudo:")]
        ok, err = (False, bad[0].strip()[:160]) if bad else (True, "")
        for line in ([] if bad else jl):
            p = line.split(None, 2)
            if len(p) < 3:
                continue
            try:
                ts = float(p[0])
            except ValueError:
                continue
            msg = p[2].split(": ", 1)[-1]
            for kind, rx in RX:
                m = rx.search(msg)
                if not m:
                    continue
                g = m.groupdict()
                user, ip = g.get("user") or "", norm_ip(g.get("ip") or "")
                if kind == "login" and user == me and (not my_ip or ip == my_ip):
                    break                     # the board's own polling
                key = f"{ts:.6f}|{kind}|{user}|{ip}"
                events.setdefault(key, {"key": key, "ts": ts, "kind": kind, "user": user,
                                        "ip": ip, "how": g.get("how") or "",
                                        "msg": msg[:160]})
                break
    for k in [k for k, e in events.items() if now - e["ts"] > KEEP_S]:
        del events[k]
    out = {"events": events, "peers": peers, "ok": ok, "err": err, "at": at}
    return out, out


def view(data, info):
    ev = sorted(data.get("events", {}).values(), key=lambda e: e["ts"])
    fails = sum(1 for e in ev if e["kind"] != "login")
    ok = data.get("ok")
    tags = [("SSH WATCH" + (" BLIND" if ok is False else ""), ok is not False,
             data.get("err") or "login journal, last 15 min")]
    if fails:
        tags.append((f"{fails} FAILED LOGIN{'S' if fails != 1 else ''}", False, "last 15 min"))
    cards = []
    if ok is False:
        cards.append({"key": "sec:blind", "lab": "LOGIN WATCH BLIND",
                      "val": data.get("err") or "journal unreadable", "short": "BLIND",
                      "hot": True})
    for e in ev[-5:][::-1]:
        age = _sh.dur(time.time() - e["ts"])
        cards.append({"key": f"sec:ev:{e['kind']}", "lab": f"{e['kind'].upper()} · {age} ago",
                      "val": f"{e['user'] or '?'} from {e['ip']}", "short": e["kind"].upper(),
                      "hot": e["kind"] != "login"})
    ips = sorted({p["ip"] for p in data.get("peers", [])})
    cards.append({"key": "sec:peers", "lab": "CONNECTED NOW",
                  "val": ", ".join(ips[:4]) + (f" +{len(ips) - 4}" if len(ips) > 4 else "")
                  if ips else "nobody", "short": str(len(ips))})
    return {"tags": tags, "cards": cards}
