"""OMV - OpenMediaVault. A tag with its version, and a heads-up when the
OMV engine is not running (shares then stop applying config changes)."""
ID = "omv"
TITLE = "OPENMEDIAVAULT"
ORDER = 15

DETECT = ("test -d /etc/openmediavault || exit 0; "
          "dpkg-query -W -f='${Version}\\n' openmediavault 2>/dev/null || echo ?")


def detect(lines):
    v = next((l.strip() for l in lines if l.strip()), "")
    return {"state": "ok", "version": v} if v else None


def poll(info, tick):
    return "systemctl is-active openmediavault-engined 2>/dev/null"


def parse(lines, info, prev):
    return {"engine": (lines[0].strip() if lines else "") or "?"}, prev


def view(data, info):
    v = info.get("version", "?").split("-")[0]
    ok = data.get("engine") == "active"
    return {"tags": [(f"OMV {v}", ok, "engine " + data.get("engine", "?"))],
            "cards": [] if ok else [{"key": "omv:engine", "lab": "OMV ENGINE",
                                     "val": data.get("engine", "?").upper(),
                                     "short": "DOWN", "hot": True}]}
