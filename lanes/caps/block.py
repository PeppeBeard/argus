"""BLOCK - the physical drives (not partitions), with temperatures where
the kernel's drivetemp hwmon exposes them (no root needed).

Discovery remembers how many drives it saw; fewer later = a drive
dropped off the bus (the "lean on parity, fast" alarm)."""
ID = "block"
TITLE = "DRIVES"
ORDER = 50

LSBLK = ("lsblk -d -n -b -P -o NAME,SIZE,MODEL,ROTA,TRAN,TYPE 2>/dev/null "
         "| grep 'TYPE=\"disk\"' | grep -v -e 'NAME=\"zram' -e 'NAME=\"loop'")
TEMPS = ("for h in /sys/class/hwmon/hwmon*; do "
         "[ \"$(cat $h/name 2>/dev/null)\" = drivetemp ] || continue; "
         "for b in $h/device/block/*; do echo T ${b##*/} $(cat $h/temp1_input); done; done")

DETECT = "command -v lsblk >/dev/null && " + LSBLK


def _kv(line):
    import re
    return dict(re.findall(r'(\w+)="([^"]*)"', line))


def detect(lines):
    names = [_kv(l).get("NAME") for l in lines if "NAME=" in l]
    names = [_kv(l).get("NAME") for l in lines
             if "NAME=" in l and int(_kv(l).get("SIZE") or 0) >= 1024**3]
    return {"state": "ok", "count": len(names), "names": names} if names else None


def poll(info, tick):
    return LSBLK + "; " + TEMPS


def parse(lines, info, prev):
    drives, temps = {}, {}
    for l in lines:
        if l.startswith("T "):
            f = l.split()
            if len(f) == 3 and f[2].isdigit():
                temps[f[1]] = int(f[2]) / 1000
        elif "NAME=" in l:
            k = _kv(l)
            if k.get("NAME") and int(k.get("SIZE") or 0) >= 1024**3:
                drives[k["NAME"]] = {
                    "size": int(k.get("SIZE") or 0), "model": k.get("MODEL", "").strip(),
                    "ssd": k.get("ROTA") == "0", "tran": k.get("TRAN", "")}
    for n, t in temps.items():
        if n in drives:
            drives[n]["temp_c"] = t
    return {"drives": drives, "expected": info.get("count", 0)}, prev


def view(data, info):
    from caps import _sh
    drives = data.get("drives", {})
    exp = data.get("expected", 0)
    short = len(drives) < exp
    tags = [(f"{len(drives)}/{exp} DRIVES" if short else f"{len(drives)} DRIVE{'S' if len(drives) != 1 else ''}",
             not short, "drives present / seen at discovery")]
    cards = []
    for n, d in sorted(drives.items()):
        kind = "SD" if n.startswith("mmcblk") else ("NVME" if n.startswith("nvme")
                                                     else "SSD" if d["ssd"] else "HDD")
        t = d.get("temp_c")
        cards.append({"key": f"disk:{n}", "lab": f"{n} · {kind}",
                      "val": " · ".join(x for x in (
                          _sh.gb(d["size"]) if d["size"] else "",
                          d["model"][:24], f"{t:.0f}°C" if t is not None else "") if x),
                      "short": f"{t:.0f}°C" if t is not None else kind,
                      "hot": t is not None and t >= 50})
    if short:
        missing = [n for n in info.get("names", []) if n not in drives]
        cards.insert(0, {"key": "disk:_missing", "lab": "DRIVE MISSING",
                         "val": ", ".join(missing) or f"{exp - len(drives)} gone",
                         "short": "MISSING", "hot": True, "alarm": True})
    return {"tags": tags, "cards": cards}
