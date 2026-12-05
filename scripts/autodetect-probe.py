"""Dry run of LINUX BOX auto-detect against one machine from your config.

    python scripts\\autodetect-probe.py <machine key> [<machine key> ...]

Runs exactly what the lane runs (one DISCOVER call, then two polls 11 s
apart, so rates fill in) and prints what the tile would show.
Read-only: the same no-sudo / exact `sudo -n` commands as the board,
nothing is changed on the box or in config.json. The board itself does
not need to be running, or stopped.
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lanes"))
import linux_lane as L  # noqa: E402


def probe(key):
    p = L._Poller(key)
    t0 = time.time()
    first = p._poll()
    t1 = time.time()
    time.sleep(11)           # docker stats runs every other poll: rates
    p.last = 0
    data = p._poll()
    out = {
        "machine": key,
        "ssh": data.get("ssh"), "err": data.get("err"),
        "os": data.get("os"),
        "discover+poll_s": round(t1 - t0, 1),
        "discovered": {k: {kk: vv for kk, vv in v.items() if kk != "seen"}
                       for k, v in p.info.items()},
        "view": L.apply_prefs(p.views, set(), []),
        "alarms": L.alarms(p.views, set()),
        "errors": getattr(p, "cap_err_live", []),
    }
    if not first.get("ssh"):
        out["first_poll_err"] = first.get("err")
    return out


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for k in sys.argv[1:]:
        print(json.dumps(probe(k), indent=1, ensure_ascii=False, default=str))
