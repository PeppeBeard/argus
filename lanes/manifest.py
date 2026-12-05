"""MANIFEST REGISTRY - ARCHITECTURE v2 TILE BOARD
Installed lanes = the pool ADD + offers. Enable/disable per lane.
Lanes attached at runtime persist in board_state.json.

Machine lanes switch on by themselves once their machine is in
%APPDATA%\\Argus\\config.json (run `argus setup`, or the board's ADD +).
Lanes the user creates from ADD + (any number, e.g. LINUX BOX) are not
listed here: they live in config.json "lanes" and fleet.py builds them."""
import sys as _sys
from pathlib import Path as _P

if str(_P(__file__).resolve().parent) not in _sys.path:
    _sys.path.insert(0, str(_P(__file__).resolve().parent))
import argus_config as _cfg  # noqa: E402


def _has(role):
    return bool(_cfg.lane_machine(role)["host"])


LANES = [
    "katana",
    "nas",
    "torrentpi",
    "stock",
    "files",
    "gripe",
]
ENABLE_KATANA = True                      # this PC: always on
ENABLE_NAS = _has("nas")
ENABLE_TORRENTPI = _has("torrentpi")
ENABLE_STOCK = True                       # always offer MARKET in ADD+ (empty book = watchlist only)
ENABLE_FILES = ENABLE_NAS or ENABLE_TORRENTPI
ENABLE_GRIPE = True                         # VIRGIL's to-do list (G.R.I.P.E. BOARD)
