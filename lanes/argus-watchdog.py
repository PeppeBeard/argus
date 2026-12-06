"""ARGUS watchdog - ancestry-aware, v5 lineage.

Watches the v2 TILE BOARD (run_prototype.py) instead of the monolith.
Same proven logic as overwatch-watchdog.py v5: shim-pair counting,
ancestor exclusion (no suicide-by-mirror), double-check before respawn,
stderr capture on respawn, progressive backoff on crash-loops.
"""
import os
import subprocess
import time
from pathlib import Path

import psutil

import sys
import argus_config as _cfg

_cfg.ensure_dirs()
LOG = _cfg.LOG_DIR / "watchdog.log"
PYW = str(Path(sys.executable).with_name("pythonw.exe"))   # same venv as us
APP = str(_cfg.LANES_DIR / "run_prototype.py")

APP_TOKEN = "run_prototype.py"
WD_TOKEN = "argus-watchdog.py"
BOOT_GRACE = 10


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def my_ancestors():
    me = psutil.Process(os.getpid())
    ids = {me.pid}
    try:
        for anc in me.parents():
            ids.add(anc.pid)
    except psutil.Error:
        pass
    return ids


def census():
    """Return (app_pair_count, competitor_pid_or_None)."""
    fam = my_ancestors()
    apps = []
    wd_hits = []
    me_ct = psutil.Process(os.getpid()).create_time()
    for p in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            name = (p.info["name"] or "").lower()
            if not name.startswith("python"):
                continue
            cmd = " ".join(p.info["cmdline"] or [])
            if WD_TOKEN in cmd:
                if p.info["pid"] not in fam:
                    wd_hits.append((p.info["pid"], p.info["create_time"]))
            elif APP_TOKEN in cmd:
                apps.append(p.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    competitor = None
    for pid, ct in wd_hits:
        if ct < me_ct:
            try:
                proc = psutil.Process(pid)
                if proc.status() not in (psutil.STATUS_ZOMBIE,
                                         psutil.STATUS_DEAD):
                    competitor = pid
                    break
            except psutil.Error:
                continue
    return (len(apps) + 1) // 2, competitor


CLOSED = _cfg.STATE_DIR / "closed_by_user.json"


def closed_by_user():
    """run_prototype.py writes this when the window is closed normally. It is
    consumed here, so the next start (launcher, task, installer) is watched
    again. A crash or a kill leaves no marker: those are respawned."""
    try:
        CLOSED.unlink()
        return True
    except OSError:
        return False


def main():
    log("watchdog-v2 started (ancestry-aware, watching run_prototype)")
    boot_at = time.time()
    last_zero = False
    respawns = 0
    while True:
        try:
            apps, competitor = census()
            in_grace = (time.time() - boot_at) < BOOT_GRACE
            if competitor and not in_grace:
                log(f"genuine competitor alive (pid {competitor}), yielding")
                return
            if apps == 0 and not in_grace:
                if closed_by_user():
                    log("board closed by the owner (window X) - watchdog standing down")
                    return
                if last_zero:
                    log("board confirmed dead (double-check) - respawning")
                    errf = open(_cfg.LOG_DIR / "app-stderr.log",
                                "ab", buffering=0)
                    errf.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] "
                               f"--- watchdog-v2 respawn ---\n".encode())
                    subprocess.Popen(
                        [PYW, APP], cwd=str(_cfg.APP_DIR),
                        stdout=errf, stderr=errf,
                        creationflags=0x08000000)
                    errf.close()
                    respawns += 1
                    wait = min(30 + respawns * 30, 300)
                    log(f"respawn #{respawns}, next check in {wait}s (backoff)")
                    last_zero = False
                    time.sleep(wait)
                    continue
                last_zero = True
                time.sleep(20)
                continue
            last_zero = False
        except Exception as e:
            log(f"watchdog error: {e}")
        time.sleep(15)


if __name__ == "__main__":
    main()
