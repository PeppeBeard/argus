"""DOCKER - every container on the box, with its health.

No docker group needed if the owner granted the board account these two
exact sudo lines (the TorrentPi setup does):
    /usr/bin/docker ps --format {{.Names}}\\:{{.Status}}
    /usr/bin/docker stats --no-stream --format {{.Name}} {{.NetIO}}
The commands below match those lines character for character; change
one and sudo refuses it.

RECIPES give known containers a meaning (gluetun = the VPN gate, so its
state becomes a VPN tag and a leak alarm). Unknown containers still show
as plain UP / DOWN cards. Add a recipe: one line in RECIPES.
"""
import time

from caps import _sh

ID = "docker"
TITLE = "CONTAINERS"
ORDER = 30

PS = "docker ps --format '{{.Names}}:{{.Status}}'"
STATS = "docker stats --no-stream --format '{{.Name}} {{.NetIO}}'"
STATS_EVERY = 2          # docker stats takes ~2 s: every other poll (10 s)

# name substring -> (role tag, what it is, critical?)
RECIPES = [
    ("gluetun", "VPN", "VPN gate", True),
    ("wireguard", "VPN", "VPN", True),
    ("qbittorrent", "TORRENT", "qBittorrent", False),
    ("transmission", "TORRENT", "Transmission", False),
    ("deluge", "TORRENT", "Deluge", False),
    ("jellyfin", "MEDIA", "Jellyfin", False),
    ("plex", "MEDIA", "Plex", False),
    ("emby", "MEDIA", "Emby", False),
    ("pihole", "DNS", "Pi-hole", True),
    ("adguard", "DNS", "AdGuard", True),
    ("homeassistant", "HOME", "Home Assistant", False),
    ("home-assistant", "HOME", "Home Assistant", False),
    ("nextcloud", "CLOUD", "Nextcloud", False),
    ("sonarr", "ARR", "Sonarr", False),
    ("radarr", "ARR", "Radarr", False),
    ("prowlarr", "ARR", "Prowlarr", False),
    ("lidarr", "ARR", "Lidarr", False),
    ("portainer", "", "Portainer", False),
    ("watchtower", "", "Watchtower", False),
]

DETECT = ("command -v docker >/dev/null || test -x /usr/bin/docker || exit 0; "
          + _sh.try_cmd(PS))


def recipe(name):
    n = name.lower()
    for sub, role, what, crit in RECIPES:
        if sub in n:
            return {"role": role, "what": what, "critical": crit}
    return {"role": "", "what": "", "critical": False}


def state(status):
    """docker ps Status -> UP / UNHEALTHY / DOWN. '(health: starting)' is
    UP (running, first check pending). 'unhealthy' contains 'healthy', so
    check the exact '(unhealthy)' first."""
    status = status.strip()
    if not status.startswith("Up"):
        return "DOWN"
    if "(unhealthy)" in status:
        return "UNHEALTHY"
    return "UP"


def detect(lines):
    via, rest = _sh.split_via(lines)
    if via is None:
        return None                                  # no docker here
    if via == "locked":
        return {"state": "locked",
                "hint": "Argus can't read docker. Either add the board "
                        "account to the docker group (full root, not "
                        "recommended) or grant this exact sudo line: "
                        "/usr/bin/docker ps --format {{.Names}}\\:{{.Status}}"}
    return {"state": "ok", "via": via,
            "seen": sorted(l.split(":", 1)[0] for l in rest if ":" in l)}


def poll(info, tick):
    sh = _sh.run_via(info, PS) + "; echo --stats--"
    if tick % STATS_EVERY == 0:
        sh += "; " + _sh.run_via(info, STATS)
    return sh


def _bytes(tok):
    tok = tok.strip()
    mult = {"kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12, "B": 1,
            "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    for u in sorted(mult, key=len, reverse=True):
        if tok.endswith(u):
            try:
                return float(tok[:-len(u)]) * mult[u]
            except ValueError:
                return None
    return None


def parse(lines, info, prev):
    prev = prev or {}
    boxes, stats, in_stats = {}, None, False
    for l in lines:
        if l.strip() == "--stats--":
            in_stats = True
            continue
        if in_stats:
            f = l.split()
            if len(f) >= 4 and f[2] == "/":
                stats = stats or {}
                stats[f[0]] = (_bytes(f[1]), _bytes(f[3]))
            continue
        if ":" in l:
            name, status = l.split(":", 1)
            boxes[name] = {"status": status.strip()[:60], "state": state(status)}
    # containers discovery saw that are now gone from `docker ps` = DOWN
    for name in info.get("seen", []):
        boxes.setdefault(name, {"status": "not running", "state": "DOWN"})
    if stats is not None:
        now, old, rates = time.time(), prev.get("stats") or {}, {}
        dt = now - prev.get("at", 0)
        for name, (rx, tx) in stats.items():
            o = old.get(name)
            if o and rx is not None and o[0] is not None and 1 < dt < 120:
                rates[name] = (max(0, rx - o[0]) / dt, max(0, tx - o[1]) / dt)
        prev = {"stats": stats, "at": now, "rates": rates}
    for name, b in boxes.items():
        s = (prev.get("stats") or {}).get(name)
        if s and s[0] is not None:
            b["rx"], b["tx"] = s
        r = (prev.get("rates") or {}).get(name)
        if r and b["state"] == "UP":
            b["down_bps"], b["up_bps"] = r
    return {"boxes": boxes}, prev


def _io(b):
    if b.get("down_bps") is not None:
        return f" · ↓{_sh.gb(b['down_bps'])}/s ↑{_sh.gb(b['up_bps'])}/s"
    if b.get("rx") is None:
        return ""
    return f" · ↓{_sh.gb(b['rx'])} ↑{_sh.gb(b['tx'])}"


def view(data, info):
    boxes = data.get("boxes", {})
    up = sum(1 for b in boxes.values() if b["state"] == "UP")
    tags = [(f"DOCKER {up}/{len(boxes)}", up == len(boxes), "running / total")]
    cards = []
    for name in sorted(boxes, key=lambda n: (boxes[n]["state"] == "UP", n)):
        b, r = boxes[name], recipe(name)
        if r["role"] == "VPN":
            tags.append(("VPN " + ("UP" if b["state"] == "UP" else b["state"]),
                         b["state"] == "UP", f"{name}: {b['status']}"))
        elif r["role"] and r["critical"]:
            tags.append((f"{r['role']} {b['state']}", b["state"] == "UP", name))
        cards.append({
            "key": f"docker:{name}",
            "lab": name.upper() + (f" · {r['role']}" if r["role"] else ""),
            "val": b["status"] + _io(b),
            "short": b["state"],
            "hot": b["state"] != "UP",
            "alarm": b["state"] != "UP" and r["critical"],
        })
    # The leak check: a torrent client running while its VPN gate is not
    # (container up, tunnel dead) means traffic may go out unprotected.
    vpn = [n for n in boxes if recipe(n)["role"] == "VPN"]
    tor = [n for n in boxes if recipe(n)["role"] == "TORRENT" and boxes[n]["state"] == "UP"]
    if vpn and tor and not any(boxes[n]["state"] == "UP" for n in vpn):
        tags.insert(0, ("VPN LEAK RISK", False, f"{', '.join(tor)} up, {', '.join(vpn)} not"))
        cards.insert(0, {"key": "docker:_leak", "lab": "VPN LEAK RISK",
                         "val": f"{', '.join(tor)} is up but {', '.join(vpn)} is "
                                f"{boxes[vpn[0]]['state']}", "short": "LEAK", "hot": True,
                         "alarm": True,
                         "why": f"{', '.join(tor)} UP but VPN {', '.join(vpn)} "
                                f"{boxes[vpn[0]]['state']} (tunnel leak)"})
    leak = bool(cards) and cards[0]["key"] == "docker:_leak"
    for c in cards:
        n = c["key"].split(":", 1)[1]
        if leak and n in vpn:
            c["alarm"] = False            # the leak alarm already says it
        if n in boxes and c.get("alarm"):
            c["why"] = f"container {n} is {boxes[n]['state']} ({boxes[n]['status']})"
    for n in tor:                                     # qBit speeds up top
        b = boxes[n]
        if b.get("down_bps") is not None:
            tags.append((f"↓{_sh.gb(b['down_bps'])}/s ↑{_sh.gb(b['up_bps'])}/s", True,
                         f"{n} transfer rate"))
    return {"tags": tags, "cards": cards}
