"""VPN - tunnel interfaces on the host itself (WireGuard, OpenVPN tun,
Tailscale, NordLynx). A VPN in a container (gluetun) is the docker
module's job: its interface lives in the container's namespace."""
ID = "vpn"
TITLE = "VPN"
ORDER = 25
PREFIXES = ("wg", "tun", "tailscale", "nordlynx", "proton", "ppp", "zt")

DETECT = ("for i in /sys/class/net/*; do n=${i##*/}; case $n in "
          + "|".join(p + "*" for p in PREFIXES) + ") echo $n;; esac; done")


def detect(lines):
    ifs = [l.strip() for l in lines if l.strip()]
    return {"state": "ok", "ifs": ifs} if ifs else None


def poll(info, tick):
    return "; ".join(
        f"echo {i} $(cat /sys/class/net/{i}/operstate 2>/dev/null || echo gone) "
        f"$(cat /sys/class/net/{i}/statistics/rx_bytes 2>/dev/null || echo 0) "
        f"$(cat /sys/class/net/{i}/statistics/tx_bytes 2>/dev/null || echo 0)"
        for i in info["ifs"] if i.replace("-", "").replace("_", "").isalnum())


def parse(lines, info, prev):
    out = {}
    for l in lines:
        f = l.split()
        if len(f) == 4:
            # wg/tun report operstate "unknown" while working; only "down"
            # or a vanished interface counts as down.
            up = f[1] in ("up", "unknown")
            out[f[0]] = {"up": up, "oper": f[1],
                         "rx": int(f[2]) if f[2].isdigit() else 0,
                         "tx": int(f[3]) if f[3].isdigit() else 0}
    return {"ifs": out}, prev


def view(data, info):
    from caps import _sh
    tags, cards = [], []
    for name, i in data.get("ifs", {}).items():
        tags.append((f"{name.upper()} {'UP' if i['up'] else 'DOWN'}", i["up"],
                     f"tunnel interface {name}"))
        cards.append({"key": f"vpn:{name}", "lab": f"TUNNEL {name.upper()}",
                      "val": ("UP" if i["up"] else "DOWN")
                      + f" · ↓{_sh.gb(i['rx'])} ↑{_sh.gb(i['tx'])}",
                      "short": "UP" if i["up"] else "DOWN",
                      "hot": not i["up"], "alarm": not i["up"]})
    return {"tags": tags, "cards": cards}
