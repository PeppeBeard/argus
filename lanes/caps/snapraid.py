"""SNAPRAID - parity protection. Reads /etc/snapraid.conf (world
readable) for data/parity drives and the content file's mtime, which
SnapRAID rewrites at the end of every sync: 'last sync' with no root.
If the Argus NAS panel helper is installed (extras/nas-panel), its
world-readable state file adds last sync/scrub results and the job
that is running now."""
import time

ID = "snapraid"
TITLE = "SNAPRAID"
ORDER = 57
STATE_DIR = "/var/lib/argus-snapraid"
STALE_H = 48          # no sync for this long = warn

DETECT = "test -r /etc/snapraid.conf && grep -E '^(data|[0-9-]*parity|content) ' /etc/snapraid.conf"


def detect(lines):
    data = [l.split()[1] for l in lines if l.startswith("data ")]
    parity = [l.split()[0] for l in lines if "parity " in l and not l.startswith("data")]
    if not data:
        return None
    return {"state": "ok", "data": data, "parity": len(parity)}


def poll(info, tick):
    return ("echo M $(stat -c %Y $(awk '/^content /{print $2}' /etc/snapraid.conf) "
            "2>/dev/null | tr ' ' '\\n' | sort -n | tail -1); "
            f"cat {STATE_DIR}/state 2>/dev/null")


def parse(lines, info, prev):
    d = {"state": {}}
    for l in lines:
        if l.startswith("M "):
            v = l[2:].strip()
            d["content_mtime"] = int(v) if v.isdigit() else None
        elif "=" in l:
            k, _, v = l.partition("=")
            d["state"][k.strip()] = v.strip()
    return d, prev


def view(data, info):
    from caps import _sh
    st = data.get("state", {})
    mt = data.get("content_mtime")
    if st.get("last_sync_ok", "").isdigit():       # panel helper knows better
        mt = max(mt or 0, int(st["last_sync_ok"]))
    age = time.time() - mt if mt else None
    stale = age is not None and age > STALE_H * 3600
    job = st.get("job", "")
    tags = [(f"SNAPRAID {len(info['data'])}+{info['parity']}", not stale,
             "data drives + parity")]
    js, je = st.get("job_started", ""), st.get("job_ended", "")
    if job and js.isdigit() and (not je.isdigit() or int(js) > int(je)):
        tags.append((f"SNAPRAID {job.upper()}", True, "job running"))
    cards = [{"key": "snapraid:sync", "lab": "LAST SYNC",
              "val": (_sh.dur(age) + " ago") if age is not None else "never / unreadable",
              "short": _sh.dur(age) if age is not None else "?",
              "hot": stale or age is None, "alarm": stale}]
    scrub = st.get("last_scrub_ok", "")
    if scrub.isdigit():
        sa = time.time() - int(scrub)
        cards.append({"key": "snapraid:scrub", "lab": "LAST SCRUB",
                      "val": _sh.dur(sa) + " ago", "short": _sh.dur(sa),
                      "hot": sa > 14 * 86400})
    if st.get("job_result"):
        r = st["job_result"]
        cards.append({"key": "snapraid:result", "lab": "LAST JOB",
                      "val": r[:60], "short": r[:10],
                      "hot": any(w in r.lower() for w in ("fail", "error", "danger"))})
    cards.append({"key": "snapraid:drives", "lab": "PROTECTED",
                  "val": ", ".join(info["data"]) + f" · {info['parity']} parity",
                  "short": f"{len(info['data'])}+{info['parity']}"})
    return {"tags": tags, "cards": cards}
