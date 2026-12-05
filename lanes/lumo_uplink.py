"""LUMO UPLINK - the rail's reverse channel (board -> an AI target).

Not a lane. A mixin + a target registry, the same pattern as term_dock.
One shared input box on the LUMO rail sends to whichever TARGET is picked:

  "lumo"   built in. Lumo Desktop (Proton, Tauri) has no API and no
           CLI input; the only push channel is its QUICK-ASK window
           (global shortcut, Ctrl+L by default, read from Lumo's own
           settings.json). We press the shortcut, wait until a
           lumo-desktop window owns the foreground, TYPE the text with
           SendInput KEYEVENTF_UNICODE (no clipboard, so nothing lands in
           Win+V history), press Enter, then hand focus back to the board.
  "local"  reserved for the local-AI thread (Ollama). It registers itself
           with register_target("local", "LOCAL AI", send_fn).

Every send is journaled to .lumo-hud\\board_outbox.jsonl (id, ts, target,
text, status). Anything that FAILS to reach Lumo stays there for the MCP
tool board_inbox (lumo-netwatch-mcp.py), so Lumo can still pick it up.
Status shows on the rail as the UPLINK job (activity.log lines).

SECURITY: Lumo runs with bash + filesystem write enabled. This box is a
remote control for that. Every entry point is behind the login lock:
UplinkApi methods carry @lock_screen.gate, and send_to() refuses when the
board is locked even if called from elsewhere. Never put uplink_* in
lock_screen.OPEN.

Composer wiring (all of it):
    import lumo_uplink
    class HostApi(term_dock.TermApi, lock_screen.AuthApi, lumo_uplink.UplinkApi)
    main(): lumo_uplink.configure(log=blog)
"""
import ctypes
import ctypes.wintypes as wt
import json
import queue
import threading
import time
import uuid
from pathlib import Path

import lock_screen
import lumo_rail
import overwatch_auth

import argus_config as _cfg
HUD = _cfg.hud_dir()
ACTIVITY = HUD / "activity.log"
OUTBOX = HUD / "board_outbox.jsonl"
LUMO_SETTINGS = Path.home() / "AppData" / "Roaming" / "me.proton.lumo-app" / "settings.json"
LUMO_EXE = "lumo-desktop.exe"

TAG = "[ARGUS]"
MAX_LEN = 4000
RAIL_TASK = "UPLINK"

_CFG = {"log": print}
_LOCK = threading.Lock()          # outbox + activity writes
_TARGETS = {}                     # id -> {"label", "send"}


def configure(log=None):
    if log:
        _CFG["log"] = log
    _ensure_worker()


def _log(msg):
    try:
        _CFG["log"]("uplink: " + msg)
    except Exception:
        pass


# ------------------------------------------------------------ registry ---
def register_target(tid, label, send_fn):
    """send_fn(text) -> (ok: bool, detail: str). Runs on the uplink worker
    thread, one message at a time. Re-registering replaces (hot reload)."""
    _TARGETS[tid] = {"label": label, "send": send_fn}
    _log(f"target '{tid}' registered ({label})")


def unregister_target(tid):
    _TARGETS.pop(tid, None)


def lumo_available():
    """The LUMO target is the owner's own setup (Proton Lumo Desktop). Show
    it only where Lumo Desktop is installed, or config.json says
    "lumo_uplink": true. "lumo_uplink": false hides it even then.
    0.1.2 showed a dead LUMO chip on every fresh install."""
    try:
        forced = _cfg.get("lumo_uplink")
    except Exception:
        forced = None
    if isinstance(forced, bool):
        return forced
    try:
        return LUMO_SETTINGS.is_file()
    except OSError:
        return False


def targets():
    out = [{"id": k, "label": v["label"]} for k, v in _TARGETS.items()
           if k != "lumo" or lumo_available()]
    if "local" not in _TARGETS:      # show the slot, greyed, until it lands
        out.append({"id": "local", "label": "VIRGIL", "offline": True})
    return out


# -------------------------------------------------------------- journal ---
def _clean(s, n=MAX_LEN):
    s = " ".join(str(s or "").replace("\r", " ").replace("\n", " ").split())
    return s[:n]


def rail(event, msg):
    """One EVENT|UPLINK|msg line on the rail (same format as lumo-activity)."""
    line = f"{event}|{RAIL_TASK}|{_clean(msg, 300)}\n"
    with _LOCK:
        HUD.mkdir(parents=True, exist_ok=True)
        with open(ACTIVITY, "a", encoding="utf-8") as f:
            f.write(line)


def _outbox(rec):
    with _LOCK:
        HUD.mkdir(parents=True, exist_ok=True)
        with open(OUTBOX, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# --------------------------------------------------------------- worker ---
_Q = queue.Queue()
_W = {"t": None}


def _ensure_worker():
    t = _W["t"]
    if t is None or not t.is_alive():
        t = threading.Thread(target=_worker, daemon=True, name="lumo-uplink")
        _W["t"] = t
        t.start()


def _worker():
    while True:
        rec = _Q.get()
        try:
            tgt = _TARGETS.get(rec["target"])
            if tgt is None:
                ok, detail = False, f"target '{rec['target']}' is offline"
            else:
                ok, detail = tgt["send"](rec["text"])
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        rec = dict(rec, status="sent" if ok else "failed", detail=detail,
                   done_ts=time.time())
        _outbox(rec)
        label = _TARGETS.get(rec["target"], {}).get("label", rec["target"]).upper()
        if ok:
            rail("DONE", f"-> {label}: {detail}")
        else:
            rail("ERROR", f"-> {label} FAILED: {detail}"
                 + (" (kept for board_inbox)" if rec["target"] == "lumo" else ""))
        _log(f"{rec['id']} {rec['status']} - {detail}")


def send_to(target, text):
    """The ONE entry point. Queues; returns at once. Refuses while locked."""
    if not overwatch_auth.unlocked():
        return {"ok": False, "error": "board is locked"}
    text = _clean(text)
    if not text:
        return {"ok": False, "error": "empty message"}
    target = str(target or "lumo")
    if target not in _TARGETS or (target == "lumo" and not lumo_available()):
        return {"ok": False, "error": f"target '{target}' is offline"}
    rec = {"id": uuid.uuid4().hex[:10], "ts": time.time(), "target": target,
           "text": text, "status": "queued"}
    _outbox(rec)
    label = _TARGETS[target]["label"].upper()
    rail("TASK", f"-> {label}: {text[:200]}")
    _ensure_worker()
    _Q.put(rec)
    return {"ok": True, "id": rec["id"], "queued": _Q.qsize()}


def send_to_lumo(text):
    return send_to("lumo", text)


# ------------------------------------------------ Lumo quick-ask driver ---
user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
VK = {"CTRL": 0x11, "CONTROL": 0x11, "SHIFT": 0x10, "ALT": 0x12,
      "SUPER": 0x5B, "WIN": 0x5B, "META": 0x5B, "CMDORCTRL": 0x11,
      "COMMANDORCONTROL": 0x11, "SPACE": 0x20, "ENTER": 0x0D, "RETURN": 0x0D}
VK_RETURN = 0x0D
ULONG_PTR = ctypes.c_size_t


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD),
                ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _U(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wt.DWORD), ("u", _U)]


user32.SendInput.argtypes = (wt.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wt.UINT
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = (wt.HWND, ctypes.POINTER(wt.DWORD))
user32.SetForegroundWindow.argtypes = (wt.HWND,)
user32.IsWindow.argtypes = (wt.HWND,)


def _key(vk=0, scan=0, flags=0):
    i = INPUT(type=INPUT_KEYBOARD)
    i.u.ki = KEYBDINPUT(vk, scan, flags, 0, 0)
    return i


def _send(inputs):
    if not inputs:
        return True
    arr = (INPUT * len(inputs))(*inputs)
    n = user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))
    return n == len(inputs)


def _shortcut():
    """Lumo's quick-ask shortcut, e.g. 'Ctrl+L' -> ([0x11], 0x4C)."""
    raw = "Ctrl+L"
    try:
        cfg = json.loads(LUMO_SETTINGS.read_text(encoding="utf-8"))
        if not cfg.get("search_shortcut_enabled", True):
            raise RuntimeError("Lumo's quick-ask shortcut is turned off in Lumo settings")
        raw = cfg.get("search_shortcut") or raw
    except RuntimeError:
        raise
    except Exception:
        pass
    parts = [p.strip().upper() for p in raw.split("+") if p.strip()]
    mods = [VK[p] for p in parts[:-1] if p in VK]
    last = parts[-1]
    if len(last) == 1 and last.isalnum():
        key = ord(last)
    elif last in VK:
        key = VK[last]
    elif last.startswith("F") and last[1:].isdigit():
        key = 0x70 + int(last[1:]) - 1
    else:
        raise RuntimeError(f"can't press Lumo shortcut '{raw}'")
    return raw, mods, key


def _press_combo(mods, key):
    seq = [_key(m) for m in mods] + [_key(key), _key(key, flags=KEYEVENTF_KEYUP)]
    seq += [_key(m, flags=KEYEVENTF_KEYUP) for m in reversed(mods)]
    return _send(seq)


def _type_unicode(text):
    seq = []
    for ch in text.encode("utf-16-le").decode("utf-16-le"):
        for unit in _utf16_units(ch):
            seq.append(_key(0, unit, KEYEVENTF_UNICODE))
            seq.append(_key(0, unit, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))
    # chunk so a long message can't overrun the input queue
    for i in range(0, len(seq), 200):
        if not _send(seq[i:i + 200]):
            return False
        time.sleep(0.01)
    return True


def _utf16_units(ch):
    b = ch.encode("utf-16-le")
    return [int.from_bytes(b[i:i + 2], "little") for i in range(0, len(b), 2)]


def _lumo_pids():
    import psutil
    return {p.pid for p in psutil.process_iter(["name"])
            if (p.info["name"] or "").lower() == LUMO_EXE}


def _fg_pid():
    hwnd = user32.GetForegroundWindow()
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return hwnd, pid.value


user32.GetWindowTextW.argtypes = (wt.HWND, wt.LPWSTR, ctypes.c_int)
user32.IsWindowVisible.argtypes = (wt.HWND,)
_ENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)


def _quick_ask_hwnd(pids, visible=False):
    """Lumo's quick-ask top-level window (title 'Search'), or None."""
    found = []

    def cb(h, _l):
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        if pid.value in pids:
            b = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(h, b, 64)
            if b.value == "Search" and (not visible or user32.IsWindowVisible(h)):
                found.append(h)
        return True
    user32.EnumWindows(_ENUM(cb), 0)
    return found[0] if found else None


def _restore_focus(hwnd):
    if not hwnd or not user32.IsWindow(hwnd):
        return
    # an ALT tap lifts the foreground lock so SetForegroundWindow sticks
    _send([_key(0x12), _key(0x12, flags=KEYEVENTF_KEYUP)])
    user32.SetForegroundWindow(hwnd)


def lumo_send(text):
    pids = _lumo_pids()
    if not pids:
        return False, "Lumo Desktop isn't running"
    raw, mods, key = _shortcut()
    prev, _ = _fg_pid()
    # The shortcut TOGGLES quick-ask: if it's already up (left open, or
    # shown but never focused), the first press would hide it.
    if _quick_ask_hwnd(pids, visible=True):
        _press_combo(mods, key)
        time.sleep(0.3)
    if not _press_combo(mods, key):
        return False, "Windows refused the keystroke (SendInput blocked)"
    deadline = time.time() + 3.0
    nudged = False
    while time.time() < deadline:
        _, pid = _fg_pid()
        if pid in pids:
            break
        qa = _quick_ask_hwnd(pids, visible=True)
        if qa and not nudged:        # shown but focus-steal guard held it back
            _restore_focus(qa)
            nudged = True
        time.sleep(0.05)
    else:
        return False, f"Lumo quick-ask didn't open on {raw} (signed out, or shortcut taken?)"
    time.sleep(0.35)                 # let the webview focus its field
    _, pid = _fg_pid()
    if pid not in pids:
        return False, "focus left Lumo before typing - aborted, nothing typed"
    ok = _type_unicode(f"{TAG} {text}")
    time.sleep(0.15)
    _, pid = _fg_pid()
    if not ok or pid not in pids:
        return False, "typing was interrupted - check Lumo's quick-ask box"
    _send([_key(VK_RETURN), _key(VK_RETURN, flags=KEYEVENTF_KEYUP)])
    time.sleep(0.4)
    _restore_focus(prev)
    return True, f"typed into quick-ask ({len(text)} chars)"


register_target("lumo", "LUMO", lumo_send)


# ----------------------------------------------------------- js bridge ---
class UplinkApi(lumo_rail.RailApi):
    """Mixed into HostApi. Gated: locked board = no uplink.
    Also carries the tabbed rail's backend (lumo_rail.RailApi: rail_feed,
    rail_ack, rail_drop_jobs, rail_drop_alert_history) so the rail needs
    no composer edit. Same gate, same lock."""

    @lock_screen.gate
    def uplink_targets(self):
        return json.dumps({"targets": targets()})

    @lock_screen.gate
    def uplink_send(self, target, text):
        return json.dumps(send_to(target, text))
