"""REBOOT BOARD - header button that restarts the v2 board app itself.

Not a lane (like board_resize.py). The composer mixes RebootApi into
HostApi, appends CSS/JS, and calls on_boot() once from main().

How it restarts (no new restart path - it reuses the proven one):
  reboot_board() -> schtasks /run ARGUS_BOOT
  -> launch-argus.ps1, which sweeps the
  old watchdog + this board (both shim pairs), spawns ONE board + ONE
  watchdog and verifies by process scan. The task runs under Task
  Scheduler, so it is not our child and survives our death (lesson #9).
  We never spawn the board ourselves while the watchdog lives (lesson #21).
  Force-killing the board takes its WebView2 / ConPTY children down with
  it (checked 2026-12-05: zero orphans after earlier task restarts).

Lock: reboot_board is NOT in lock_screen.OPEN, so gate_api() makes it
refuse while the board is locked. Never add it to OPEN.

Rail: writes TASK|BOARD REBOOT|requested by <user> to activity.log (JOBS
tab); the new board's on_boot() closes it with DONE|BOARD REBOOT|back up.
"""
import json
import subprocess
import threading
import time
from pathlib import Path

import overwatch_auth

import argus_config as _cfg

ACTIVITY = _cfg.hud_dir() / "activity.log"
MARKER = _cfg.STATE_DIR / "board-reboot-pending.json"
TASK_NAME = "ARGUS_BOOT"
RAIL_TASK = "BOARD REBOOT"
MARKER_MAX_AGE_S = 600       # an older marker is not "our" reboot anymore

_CFG = {"log": print}
_BUSY = {"on": False}
_LOCK = threading.Lock()


def _log(msg):
    try:
        _CFG["log"](msg)
    except Exception:
        pass


def _rail(event, msg):
    """One activity.log line (same format lumo-activity.ps1 writes)."""
    msg = str(msg).replace("\r", " ").replace("\n", " ").replace("|", "/")
    try:
        ACTIVITY.parent.mkdir(parents=True, exist_ok=True)
        with open(ACTIVITY, "a", encoding="utf-8") as f:
            f.write(f"{event}|{RAIL_TASK}|{msg}\n")
    except Exception as e:
        _log(f"reboot: rail write failed - {e}")


def _who():
    st = overwatch_auth.state()
    if st.get("user"):
        return st["user"]
    return "nobody signed in (lock off)" if st.get("accounts") == "none" \
        else "unknown"


def _fire(who):
    """Deferred: let the click's reply reach the page, then hand off."""
    time.sleep(0.4)
    try:
        r = subprocess.run(["schtasks", "/run", "/tn", TASK_NAME],
                           capture_output=True, text=True, timeout=20,
                           creationflags=0x08000000)
        ok = r.returncode == 0
        why = (r.stderr or r.stdout or "").strip()
    except Exception as e:
        ok, why = False, repr(e)
    if ok:
        _log(f"reboot: {TASK_NAME} started - launcher will sweep this "
             "board + watchdog and spawn fresh ones")
        return                 # the launcher kills us within a few seconds
    _log(f"reboot: FAILED to start {TASK_NAME}: {why}")
    _rail("ERROR", f"could not start {TASK_NAME} ({why[:80]}); board "
                   f"stays up. Requested by {who}")
    try:
        MARKER.unlink()
    except Exception:
        pass
    with _LOCK:
        _BUSY["on"] = False


class RebootApi:
    """Mixed into HostApi. Not in lock_screen.OPEN: refuses while locked."""

    def reboot_board(self):
        with _LOCK:
            if _BUSY["on"]:
                return json.dumps({"ok": True, "already": True})
            _BUSY["on"] = True
        who = _who()
        stamp = time.strftime("%H:%M:%S")
        try:
            MARKER.parent.mkdir(parents=True, exist_ok=True)
            MARKER.write_text(json.dumps({"who": who, "at": time.time(),
                                          "pid": __import__("os").getpid()}),
                              encoding="utf-8")
        except Exception as e:
            _log(f"reboot: marker write failed - {e}")
        _log(f"reboot: BOARD REBOOT requested by {who}")
        _rail("TASK", f"requested by {who} at {stamp} from the board header")
        threading.Thread(target=_fire, args=(who,), daemon=True,
                         name="board-reboot").start()
        return json.dumps({"ok": True, "who": who})


def on_boot(log=None):
    """Called once from main(): close the rail job a reboot opened."""
    if log:
        _CFG["log"] = log
    try:
        if not MARKER.exists():
            return
        m = json.loads(MARKER.read_text(encoding="utf-8"))
        MARKER.unlink()
    except Exception as e:
        _log(f"reboot: marker unreadable - {e}")
        try:
            MARKER.unlink()
        except Exception:
            pass
        return
    took = time.time() - float(m.get("at", 0))
    if took > MARKER_MAX_AGE_S:
        _log("reboot: stale reboot marker dropped")
        return
    pid = __import__("os").getpid()
    _log(f"reboot: back up as pid {pid}, {took:.0f}s after "
         f"{m.get('who', '?')}'s request")
    _rail("DONE", f"board back up (pid {pid}) {took:.0f}s after "
                  f"{m.get('who', '?')}'s request")


CSS = r"""
/* ==== REBOOT BOARD (board_reboot.py) ==== */
#v2rb.confirm { color:var(--yellow); border-color:var(--yellow);
  box-shadow:0 0 8px rgba(252,238,12,.35); }
#v2rb.busy { opacity:.6; cursor:wait; }
"""

JS = r"""
/* ==== REBOOT BOARD (board_reboot.py): two-click confirm ==== */
const RB = { armT:null, busy:false };
function rbSet(b, txt, cls){
  b.classList.remove('confirm', 'busy'); if(cls) b.classList.add(cls);
  b.textContent = txt;
}
async function rbClick(){
  const b = document.getElementById('v2rb'); if(!b || RB.busy) return;
  if(!b.classList.contains('confirm')){
    rbSet(b, 'SURE? REBOOT', 'confirm');
    clearTimeout(RB.armT);
    RB.armT = setTimeout(function(){ rbSet(b, 'REBOOT BOARD'); }, 4000);
    return;
  }
  clearTimeout(RB.armT);
  RB.busy = true; rbSet(b, 'REBOOTING...', 'busy');
  let r = null;
  try{ r = JSON.parse(await window.pywebview.api.reboot_board()); }catch(e){}
  if(r && r.ok) return;            /* launcher replaces this window shortly */
  RB.busy = false;
  rbSet(b, (r && r.locked) ? 'LOCKED' : 'REBOOT FAILED');
  RB.armT = setTimeout(function(){ rbSet(b, 'REBOOT BOARD'); }, 3000);
}
function rbButton(){
  const lay = document.getElementById('v2lay');
  if(!lay || document.getElementById('v2rb')) return;
  const b = document.createElement('button');
  b.id = 'v2rb'; b.className = 'hbtn'; b.textContent = 'REBOOT BOARD';
  b.title = 'restart the board app (one board + one watchdog, via the boot task)';
  b.addEventListener('click', rbClick);
  lay.parentNode.insertBefore(b, lay);
}
window.addEventListener('pywebviewready', rbButton);
"""
