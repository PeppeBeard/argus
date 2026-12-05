"""ZFS - pool health and fill. `zpool list` works without root on most
distros (it reads /dev/zfs, which is world-accessible for reads)."""
ID = "zfs"
TITLE = "ZFS POOLS"
ORDER = 56

LIST = "zpool list -H -p -o name,size,alloc,free,cap,health 2>/dev/null"
DETECT = "command -v zpool >/dev/null && " + LIST


def detect(lines):
    pools = [l.split("\t")[0] for l in lines if "\t" in l]
    return {"state": "ok", "pools": pools} if pools else None


def poll(info, tick):
    return LIST


def parse(lines, info, prev):
    pools = {}
    for l in lines:
        f = l.split("\t")
        if len(f) >= 6:
            try:
                pools[f[0]] = {"size": int(f[1]), "alloc": int(f[2]),
                               "cap": float(f[4]), "health": f[5]}
            except ValueError:
                pass
    for p in info.get("pools", []):
        pools.setdefault(p, {"size": 0, "alloc": 0, "cap": 0, "health": "GONE"})
    return {"pools": pools}, prev


def view(data, info):
    from caps import _sh
    tags, cards = [], []
    for name, p in data.get("pools", {}).items():
        ok = p["health"] == "ONLINE"
        tags.append((f"ZFS {name.upper()} {p['health']}", ok, "pool health"))
        cards.append({"key": f"pool:{name}", "lab": f"POOL {name} · {p['health']}",
                      "val": f"{p['cap']:.0f}% · {_sh.gb(p['alloc'])} of {_sh.gb(p['size'])}",
                      "pct": p["cap"], "short": p["health"],
                      "hot": not ok or p["cap"] >= 85, "alarm": not ok})
    return {"tags": tags, "cards": cards}
