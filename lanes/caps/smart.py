"""SMART - drive health, the early-warning system for a dying disk.

smartctl needs root, so this only works where the owner granted the board
account one EXACT sudo line per drive (the NAS setup already has these):
    /usr/sbin/smartctl -n standby -H -A -j /dev/disk/by-id/<drive id>
Discovery finds the drives by id and tries that exact line for each; a
drive without its line shows LOCKED with the line to add. '-n standby'
never spins up a sleeping drive just to ask.

Alarms (handled by the generic auto-lane rule in rulebook.py): failed
health check, pending / offline-uncorrectable sectors, reallocated or
uncorrectable counts rising above the first reading Argus saw (the
baseline survives restarts in the state folder), CRC errors rising
(usually a cable), and heat.
"""
import json
import re
import time

ID = "smart"
TITLE = "DRIVE HEALTH"
ORDER = 51
EVERY_TICKS = 120        # 120 polls x 5 s = every 10 min
HOT_C = 50
ARGS = "-n standby -H -A -j"
# The box hands these names back and poll() pastes them into its next
# shell line: only what udev's by-id names can hold gets through.
_SAFE = re.compile(r"^[A-Za-z0-9#+.:=@_-]+$")
ATTRS = {5: "realloc", 187: "uncorrect", 188: "cmd_timeout", 197: "pending",
         198: "offline_unc", 199: "crc"}
PREFER = ("ata-", "nvme-", "scsi-", "usb-")

# one line per whole drive: "<id> <dev>" (dedupe aliases of the same disk)
_LIST = ("cd /dev/disk/by-id 2>/dev/null || exit 0; for p in "
         + " ".join(p + "*" for p in PREFER)
         + "; do [ -e \"$p\" ] || continue; case $p in *-part*|nvme-eui.*|nvme-nvme.*) continue;; esac; "
         "echo \"$p $(readlink -f $p)\"; done")
DETECT = ("_s=$(command -v smartctl || echo /usr/sbin/smartctl); [ -x \"$_s\" ] || exit 0; "
          + _LIST + " | while read i d; do "
          "if $_s " + ARGS + " /dev/disk/by-id/$i >/dev/null 2>&1; then v=plain; "
          "elif sudo -n $_s " + ARGS + " /dev/disk/by-id/$i >/dev/null 2>&1; then v=sudo; "
          "else rc=$?; sudo -n $_s " + ARGS + " /dev/disk/by-id/$i 2>&1 | grep -q '^sudo:' "
          "&& v=locked || v=sudo; fi; echo \"$i $d $v\"; done")


def _base_file():
    import argus_config as _cfg
    return _cfg.STATE_DIR / "smart_baseline.json"


def detect(lines):
    seen, drives = set(), {}
    for l in lines:
        f = l.split()
        if len(f) != 3 or f[1] in seen or not (_SAFE.match(f[0])
                                               and _SAFE.match(f[1].replace("/", ""))):
            continue
        seen.add(f[1])
        drives[f[0]] = {"dev": f[1].rsplit("/", 1)[-1], "via": f[2]}
    if not drives:
        return None
    if all(d["via"] == "locked" for d in drives.values()):
        first = next(iter(drives))
        return {"state": "locked", "drives": drives,
                "hint": "Drive health needs one exact sudo line per drive for the "
                        "board account, e.g. /usr/sbin/smartctl " + ARGS
                        + " /dev/disk/by-id/" + first}
    return {"state": "ok", "drives": drives}


def poll(info, tick):
    if tick % EVERY_TICKS != 1:          # tick 1 = right after discovery
        return ""
    parts = []
    for i, d in info["drives"].items():
        if d["via"] == "locked":
            continue
        pre = "sudo -n " if d["via"] == "sudo" else ""
        parts.append(f"echo '##D {i}'; {pre}$(command -v smartctl || echo /usr/sbin/smartctl) "
                     f"{ARGS} /dev/disk/by-id/{i} 2>&1")
    return "; ".join(parts)


def _read(body, prev):
    body = body.strip()
    if body.startswith("sudo:"):
        return {"state": "refused", "err": body.splitlines()[0][:120]}
    try:
        js = json.loads(body)
    except ValueError:
        return {"state": "unreadable", "err": body[:120]}
    es = (js.get("smartctl") or {}).get("exit_status", 0)
    if (es & 2) and "standby" in body.lower():
        return dict(prev or {}, state="standby")
    if es & 3:
        msgs = (js.get("smartctl") or {}).get("messages") or []
        return {"state": "unreadable",
                "err": (msgs[0].get("string") if msgs else f"exit {es}")[:120]}
    dr = {"state": "ok", "passed": (js.get("smart_status") or {}).get("passed"),
          "temp": (js.get("temperature") or {}).get("current"),
          "hours": (js.get("power_on_time") or {}).get("hours"),
          "serial": js.get("serial_number") or "",
          "model": js.get("model_name") or ""}
    for a in (js.get("ata_smart_attributes") or {}).get("table", []):
        n = ATTRS.get(a.get("id"))
        if n:
            dr[n] = (a.get("raw") or {}).get("value")
    nv = js.get("nvme_smart_health_information_log") or {}
    if nv:
        dr["uncorrect"] = nv.get("media_errors")
        dr["wear_pct"] = nv.get("percentage_used")
    return dr


def parse(lines, info, prev):
    prev = prev or {"drives": {}, "at": 0}
    if not lines:
        return prev, prev                   # not this tick: keep last reading
    chunks, cur = {}, None
    for l in lines:
        if l.startswith("##D "):
            cur = l[4:].strip()
            chunks[cur] = []
        elif cur:
            chunks[cur].append(l)
    try:
        base = json.loads(_base_file().read_text(encoding="utf-8"))
    except Exception:
        base = {}
    changed, drives = False, dict(prev["drives"])
    for i, body in chunks.items():
        dr = _read("\n".join(body), drives.get(i))
        dr["dev"] = info["drives"].get(i, {}).get("dev", "?")
        ser = dr.get("serial") or i.rsplit("_", 1)[-1]
        if dr["state"] == "ok":
            if ser not in base:
                base[ser] = {n: dr.get(n) for n in ATTRS.values()}
                changed = True
            dr["base"] = base[ser]
        drives[i] = dr
    if changed:
        try:
            _base_file().parent.mkdir(parents=True, exist_ok=True)
            _base_file().write_text(json.dumps(base, indent=1), encoding="utf-8")
        except OSError:
            pass
    out = {"drives": drives, "at": time.time()}
    return out, out


def problems(dr):
    """Plain-language trouble list for one ok drive (also the alarm text)."""
    out, b = [], dr.get("base") or {}
    if dr.get("passed") is False:
        out.append("FAILED its SMART health check")
    for k, what in (("pending", "sectors waiting to be remapped"),
                    ("offline_unc", "unreadable sectors")):
        if (dr.get(k) or 0) > 0:
            out.append(f"{dr[k]} {what}")
    for k, what in (("realloc", "reallocated sectors"),
                    ("uncorrect", "uncorrectable errors")):
        if (dr.get(k) or 0) > (b.get(k) or 0):
            out.append(f"{what} rose {b.get(k) or 0} -> {dr[k]}")
    if (dr.get("crc") or 0) > (b.get("crc") or 0):
        out.append(f"cable/link errors rose {b.get('crc') or 0} -> {dr['crc']} (reseat the cable)")
    if dr.get("temp") is not None and dr["temp"] >= HOT_C:
        out.append(f"running hot {dr['temp']}°C")
    return out


def view(data, info):
    drives = data.get("drives", {})
    cards, bad, blind = [], 0, 0
    for i, meta in sorted(info["drives"].items(), key=lambda kv: kv[1]["dev"]):
        dr = drives.get(i)
        key = f"smart:{meta['dev']}"
        if meta["via"] == "locked":
            blind += 1
            cards.append({"key": key, "lab": f"{meta['dev']} · LOCKED",
                          "val": "needs: /usr/sbin/smartctl " + ARGS + " /dev/disk/by-id/" + i,
                          "short": "LOCKED"})
            continue
        if not dr:
            cards.append({"key": key, "lab": meta["dev"], "val": "first reading pending",
                          "short": "..."})
            continue
        if dr["state"] in ("refused", "unreadable"):
            blind += 1
            cards.append({"key": key, "lab": f"{meta['dev']} · BLIND", "val": dr.get("err", ""),
                          "short": "BLIND", "hot": True})
            continue
        if dr["state"] == "standby" and "passed" not in dr:
            cards.append({"key": key, "lab": meta["dev"], "val": "asleep (not woken to check)",
                          "short": "ZZZ"})
            continue
        p = problems(dr)
        bad += bool(p)
        bits = ["PASSED" if dr.get("passed") else "FAILED" if dr.get("passed") is False else "?"]
        if dr.get("temp") is not None:
            bits.append(f"{dr['temp']}°C")
        if dr.get("hours"):
            bits.append(f"{dr['hours'] // 24}d on")
        if dr["state"] == "standby":
            bits.append("asleep")
        cards.append({"key": key, "lab": f"{meta['dev']} · {(dr.get('model') or '')[:18]}".rstrip(" ·"),
                      "val": "; ".join(p) if p else " · ".join(bits),
                      "short": "TROUBLE" if p else "OK", "hot": bool(p), "alarm": bool(p),
                      **({"why": f"drive {meta['dev']} ({dr.get('serial') or i}): "
                          + "; ".join(p)} if p else {})})
    n = len(info["drives"])
    tag = (f"SMART {bad} BAD" if bad else f"SMART {n - blind}/{n} OK" if blind else f"SMART {n} OK")
    return {"tags": [(tag, not bad and not blind, "drive health")], "cards": cards}
