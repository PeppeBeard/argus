"""MDADM - Linux software RAID, straight from /proc/mdstat (world
readable, no root): array level, members, [UU_] state, rebuild %."""
import re

ID = "mdadm"
TITLE = "RAID (MDADM)"
ORDER = 55

DETECT = "grep '^md' /proc/mdstat 2>/dev/null"
POLL = "cat /proc/mdstat 2>/dev/null"


def detect(lines):
    arr = [l.split()[0] for l in lines if l.startswith("md")]
    return {"state": "ok", "arrays": arr} if arr else None


def poll(info, tick):
    return POLL


def parse(lines, info, prev):
    arrays, cur = {}, None
    for l in lines:
        m = re.match(r"^(md\w+)\s*:\s*(\S+)\s+(?:\(\S+\)\s+)?(raid\w+|linear)?\s*(.*)", l)
        if m:
            cur = m.group(1)
            arrays[cur] = {"active": m.group(2) == "active", "level": m.group(3) or "?",
                           "members": len(re.findall(r"\[\d+\]", m.group(4))),
                           "failed": len(re.findall(r"\(F\)", m.group(4))),
                           "state": "", "sync": None, "what": ""}
            continue
        if cur is None:
            continue
        s = re.search(r"\[(\d+)/(\d+)\]\s*\[([U_]+)\]", l)
        if s:
            arrays[cur]["state"] = s.group(3)
        p = re.search(r"(recovery|resync|reshape|check)\s*=\s*([\d.]+)%", l)
        if p:
            arrays[cur]["what"], arrays[cur]["sync"] = p.group(1), float(p.group(2))
    for a in info.get("arrays", []):
        arrays.setdefault(a, {"active": False, "level": "?", "members": 0, "failed": 0,
                              "state": "GONE", "sync": None, "what": ""})
    return {"arrays": arrays}, prev


def view(data, info):
    tags, cards = [], []
    for name, a in data.get("arrays", {}).items():
        bad = not a["active"] or "_" in a["state"] or a["failed"] or a["state"] == "GONE"
        word = "DEGRADED" if bad else ("SYNCING" if a["sync"] is not None else "OK")
        tags.append((f"{name.upper()} {word}", not bad, a["level"]))
        val = f"{a['level']} · {a['state'] or '?'}"
        if a["sync"] is not None:
            val += f" · {a['what']} {a['sync']:.1f}%"
        cards.append({"key": f"md:{name}", "lab": f"{name} · {word}", "val": val,
                      "pct": a["sync"], "short": word, "hot": bad, "alarm": bad})
    return {"tags": tags, "cards": cards}
