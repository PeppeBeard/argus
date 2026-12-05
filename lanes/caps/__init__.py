"""CAPS - capability modules for the auto-detecting LINUX BOX lane.

Every *.py file in this folder (not starting with _) is one capability:
something a Linux box might run (docker, mdadm, ZFS, SnapRAID...). The
lane asks each module "are you here?" with one cheap, no-sudo SSH probe,
then polls only the ones that answered. Drop a new file here and every
LINUX BOX picks it up on its next rescan, no board restart.

A module is plain data + three small functions:

    ID     = "docker"       # [a-z0-9]+, also the section marker
    TITLE  = "CONTAINERS"   # card group header
    ORDER  = 30             # where its group sits in the tile
    DETECT = "<sh>"         # prints anything -> lines go to detect()
    def detect(lines)       -> None (not here) or an info dict:
                               {"state": "ok"|"locked", "hint": "...", ...}
    def poll(info, tick)    -> "<sh>" run every poll ("" = nothing)
    def parse(lines, info, prev) -> (data, prev)
    def view(data, info)    -> {"tags": [(text, good|None|False, title)],
                               "cards": [card...], "heroes": [hero...]}
       card = {"key": "docker:gluetun", "lab": "...", "val": "...",
               "pct": 0-100 or None, "hot": bool, "short": "UP"}

Shell snippets run as `( snippet ) 2>/dev/null`, so a missing tool is just
an empty answer. NEVER prompt: sudo is only ever `sudo -n` with the exact
command line, so it only works where the owner granted that exact line.

Hot reload: load_all() stats the files on every call and re-imports a
changed one. A broken save is REJECTED (logged in errors()) and the old
copy keeps running.
"""
import importlib.util
import re
from pathlib import Path

DIR = Path(__file__).resolve().parent
ID_RE = re.compile(r"^[a-z][a-z0-9]{0,15}$")
_MODS = {}      # stem -> module
_MTIME = {}     # stem -> mtime loaded (or rejected)
_ERR = {}       # stem -> last load error


def _load(path):
    name = f"argus_cap_{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    for need in ("ID", "TITLE", "DETECT", "detect", "poll", "parse", "view"):
        if not hasattr(mod, need):
            raise ValueError(f"missing {need}")
    if not ID_RE.match(mod.ID):
        raise ValueError(f"bad ID {mod.ID!r}")
    return mod


def load_all():
    """{id: module}, freshest good copy of every capability file."""
    seen = set()
    for p in sorted(DIR.glob("*.py")):
        if p.stem.startswith("_"):
            continue
        seen.add(p.stem)
        try:
            mt = p.stat().st_mtime
        except OSError:
            continue
        if _MTIME.get(p.stem) == mt:
            continue
        _MTIME[p.stem] = mt
        try:
            _MODS[p.stem] = _load(p)
            _ERR.pop(p.stem, None)
        except Exception as e:                      # keep the old copy
            _ERR[p.stem] = f"{p.name} REJECTED: {e!r}"[:200]
    for gone in set(_MODS) - seen:
        _MODS.pop(gone, None)
        _MTIME.pop(gone, None)
    out = {m.ID: m for m in _MODS.values()}
    return dict(sorted(out.items(), key=lambda kv: getattr(kv[1], "ORDER", 50)))


def errors():
    return list(_ERR.values())


def stamp():
    """Changes whenever the set of loaded modules changes (-> rediscover)."""
    return tuple(sorted((k, _MTIME.get(k)) for k in _MODS))
