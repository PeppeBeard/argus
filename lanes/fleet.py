"""FLEET - the board's ADD + chooser: your machines and the lanes on them.

Press ADD + and pick:
  * NEW MACHINE  name, IP, SSH user. TEST checks port 22 and a key login;
                 COPY MY KEY opens a console where ssh itself asks the
                 machine's password once. Argus never sees or keeps a
                 password, only your PUBLIC key goes over.
  * NEW LANE     a lane type (LINUX BOX, NAS, DOWNLOAD BOX) on one of your
                 machines. LINUX BOX can be added any number of times.
  * the lanes you detached, to attach again, or REMOVE for good.

Everything is stored in %APPDATA%\\Argus\\config.json ("machines", "lanes",
"roles"), never in the app folder, and goes live without a board restart.

The composer mixes FleetApi into HostApi (so the login lock gates it) and
calls configure() once in main(). Lane types are tiny dicts in TYPES:
"multi" types are built by a factory (linux_lane.make), one-of-a-kind
types are the manifest lanes bound through config "roles".
"""
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

import argus_config as _cfg

_H = {}                 # composer hooks, set by configure()
USER = {}               # lane id -> spec dict, user-created (multi) lanes
_TYPE_MODS = {}         # type id -> loaded factory module
_TYPE_MTIME = {}        # type id -> factory file mtime (hot-reload)

SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{0,23}$")
HOST_RE = _cfg.HOST_RE          # one rule set, shared with setup + config
USER_RE = _cfg.USER_RE
RESERVED = {"katana", "nas", "torrentpi", "stock", "files", "lumo", "host",
            "ts", "main", "local"}
_NOWIN = 0x08000000 if os.name == "nt" else 0
_NEWCON = 0x00000010 if os.name == "nt" else 0

# Lane types the chooser offers. file: factory module for multi types.
TYPES = {
    "linux": {"title": "LINUX BOX", "multi": True, "file": "linux_lane.py",
              "desc": "Any Linux machine over SSH: CPU, RAM, disks, temp, "
                      "network. Add as many as you like."},
    "nas": {"title": "NAS", "multi": False, "lane": "nas",
            "desc": "Deep NAS lane: shares, drives, SMART, SnapRAID, "
                    "SSH security. One per board."},
    "torrentpi": {"title": "DOWNLOAD BOX", "multi": False, "lane": "torrentpi",
                  "desc": "Docker + qBittorrent behind a gluetun VPN, with "
                          "the leak check. One per board."},
}


def configure(**hooks):
    """installed(), load_state(), save_state(added, layout), load_layout(),
    verify(dict), log(msg), win(), rescan() - from the composer."""
    _H.update(hooks)


def _log(msg):
    (_H.get("log") or print)(f"fleet: {msg}")


# ------------------------------------------------------------ lane types --
def _type_mod(tid):
    """Factory module for a multi type, re-imported when its file changes
    (returns (module, reloaded?))."""
    f = _cfg.LANES_DIR / TYPES[tid]["file"]
    mt = f.stat().st_mtime
    if tid in _TYPE_MODS and _TYPE_MTIME.get(tid) == mt:
        return _TYPE_MODS[tid], False
    spec = importlib.util.spec_from_file_location(f"{tid}_type", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    old = _TYPE_MODS.get(tid)
    if old is not None and hasattr(mod, "adopt"):
        mod.adopt(old)
    _TYPE_MODS[tid], _TYPE_MTIME[tid] = mod, mt
    return mod, old is not None


def build(spec):
    t = TYPES.get(spec.get("type"))
    if not t or not t["multi"]:
        raise ValueError(f"unknown lane type {spec.get('type')!r}")
    if not SLUG_RE.match(spec.get("id", "")):
        raise ValueError(f"bad lane id {spec.get('id')!r}")
    mod, _ = _type_mod(spec["type"])
    return mod.make(spec["id"], spec["machine"], spec.get("title", ""))


def boot_lanes(installed):
    """main(): add the user's lanes to the install pool before compose(),
    so they are part of the page from the first paint. A broken entry is
    logged and skipped, never fatal."""
    for spec in _cfg.user_lanes():
        try:
            lane = build(spec)
            if lane.LANE_ID in installed:
                raise ValueError("id already used by a built-in lane")
            installed[lane.LANE_ID] = lane
            USER[lane.LANE_ID] = spec
        except Exception as e:
            _log(f"lane {spec.get('id')} skipped: {e}")
    if USER:
        _log(f"{len(USER)} user lane(s) installed: {', '.join(USER)}")


def _payload(lane):
    return {"laneId": lane.LANE_ID, "renderJs": lane.RENDER_JS,
            "renderFn": lane.RENDER_FN, "bodyHtml": lane.BODY_HTML,
            "title": lane.TITLE, "css": lane.CSS,
            "netHost": bool(getattr(lane, "NET_HOST", False)),
            "wolOk": bool(getattr(lane, "WOL_OK", False))}


def watch_types():
    """Called from the composer's watcher loop every 2s: a saved factory
    file (linux_lane.py) rebuilds every tile of that type, live. A broken
    save is REJECTED and the running tiles stay as they are."""
    for tid, t in TYPES.items():
        if not t["multi"] or tid not in _TYPE_MODS:
            continue
        try:
            mt = (_cfg.LANES_DIR / t["file"]).stat().st_mtime
        except OSError:
            continue
        if _TYPE_MTIME.get(tid) == mt:
            continue
        try:
            _type_mod(tid)
            inst = _H["installed"]()
            for lid, spec in list(USER.items()):
                if spec["type"] != tid:
                    continue
                lane = build(spec)
                inst[lid] = lane
                w = _H["win"]()
                if w is not None:
                    w.evaluate_js(f"applyHotReload({json.dumps(_payload(lane))})")
            _log(f"HOT-RELOAD type {tid}: {t['file']} applied to its tiles")
        except Exception as e:
            _TYPE_MTIME[tid] = mt          # don't retry until saved again
            _log(f"HOT-RELOAD type {tid} REJECTED, old tiles keep running: {e!r}")


# ------------------------------------------------------------------ ssh ---
def _ssh_bin():
    return shutil.which("ssh") or r"C:\Windows\System32\OpenSSH\ssh.exe"


def _pubkey():
    d = Path.home() / ".ssh"
    for n in ("id_ed25519.pub", "id_ecdsa.pub", "id_rsa.pub"):
        if (d / n).exists():
            return d / n
    return None


def _port_open(host, port=22, timeout=3):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


def _key_login(user, host):
    try:
        r = subprocess.run(
            [_ssh_bin(), "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
             "-o", "StrictHostKeyChecking=accept-new", f"{user}@{host}",
             "echo argus-ok; uname -sr"],
            capture_output=True, text=True, timeout=20, creationflags=_NOWIN)
    except Exception as e:
        return False, str(e)
    if r.returncode == 0 and "argus-ok" in r.stdout:
        return True, r.stdout.replace("argus-ok", "").strip()
    err = (r.stderr or "").strip().splitlines()
    return False, (err[-1] if err else f"ssh rc={r.returncode}")[:200]


def _clean_machine(m):
    """Validate a machine form from the page. Raises ValueError."""
    host = str(m.get("host", "")).strip()
    admin = str(m.get("admin_user", "")).strip()
    board = str(m.get("board_user", "")).strip() or admin
    label = re.sub(r"\s+", " ", str(m.get("label", "")).strip())[:24].upper()
    if not HOST_RE.match(host):
        raise ValueError("IP / hostname: letters, digits, dots, dashes only")
    for u in (admin, board):
        if not USER_RE.match(u):
            raise ValueError(f"SSH user {u!r} doesn't look like a Linux user name")
    return {"label": label or host.upper(), "host": host,
            "admin_user": admin, "board_user": board}


def _slug(text, taken):
    base = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:20] or "box"
    if not base[0].isalpha():
        base = "m_" + base
    if base in RESERVED:
        base += "_box"
    out, n = base, 2
    while out in taken:
        out, n = f"{base}_{n}", n + 1
    return out


# ------------------------------------------------------------ the page ---
def _fleet_state():
    cfg = _cfg.load()
    inst = _H["installed"]() if _H else {}
    added = _H["load_state"](inst) if _H else []
    machines = []
    for key, m in (cfg.get("machines") or {}).items():
        mm = _cfg.machine(key)
        machines.append({"key": key, "label": mm["label"], "host": mm["host"],
                         "admin_user": mm["admin_user"],
                         "board_user": mm["board_user"]})
    lanes = []
    for lid, lane in list(inst.items()):
        spec = USER.get(lid)
        ltype = spec["type"] if spec else next(
            (t for t, v in TYPES.items() if v.get("lane") == lid), "")
        mkey = spec["machine"] if spec else (
            _cfg.lane_binding(ltype) if ltype else "")
        lanes.append({"id": lid, "title": lane.TITLE, "type": ltype,
                      "machine": mkey, "attached": lid in added,
                      "removable": bool(spec or ltype)})
    types = [{"id": t, "title": v["title"], "desc": v["desc"],
              "multi": v["multi"],
              "taken": (not v["multi"]) and bool(_cfg.lane_binding(t))
              and v["lane"] in inst}
             for t, v in TYPES.items()]
    pub = _pubkey()
    return {"ok": True, "machines": machines, "lanes": lanes, "types": types,
            "pubkey": str(pub) if pub else ""}


def _attach(lid):
    inst = _H["installed"]()
    added = _H["load_state"](inst)
    if lid not in added:
        added.append(lid)
        _H["save_state"](added, _H["load_layout"]())


def _unattach(lid):
    inst = _H["installed"]()
    added = _H["load_state"](inst)
    if lid in added:
        added.remove(lid)
        _H["save_state"](added, _H["load_layout"]())


def _drop_lane(lid):
    """Take a lane out of the running board (both kinds)."""
    _unattach(lid)
    inst = _H["installed"]()
    lane = inst.pop(lid, None)
    stop = getattr(lane, "stop", None)
    if callable(stop):
        try:
            stop()
        except Exception:
            pass
    USER.pop(lid, None)
    forget = _H.get("forget_module")
    if forget:
        forget(lid)


def _rebind(key):
    """A machine changed: rebuild the lanes watching it so host, user and
    power buttons follow. Returns page work: tiles to hot-reload, and
    one-of-a-kind lanes that were re-imported (drop + add)."""
    inst = _H["installed"]()
    out = {"reload": [], "readd": []}
    for lid, spec in list(USER.items()):
        if spec["machine"] == key:
            try:
                lane = build(spec)
                inst[lid] = lane
                out["reload"].append(_payload(lane))
            except Exception as e:
                _log(f"lane {lid} rebuild failed: {e!r}")
    added = _H["load_state"](inst)
    for tid, t in TYPES.items():
        lid = t.get("lane")
        if t["multi"] or lid not in inst or _cfg.lane_binding(tid) != key:
            continue
        was_on = lid in added
        _drop_lane(lid)
        payload = _H["rescan"](lid)
        if payload:
            if was_on:
                _attach(lid)
            out["readd"].append(payload)
    return out


def _ok(**kw):
    return json.dumps(dict(ok=True, **kw))


def _err(msg):
    return json.dumps({"ok": False, "err": str(msg)})


class FleetApi:
    """Mixed into HostApi. Not in lock_screen.OPEN: all refuse while locked."""

    def fleet_state(self):
        try:
            return json.dumps(_fleet_state())
        except Exception as e:
            return _err(e)

    def fleet_test(self, form_json):
        """Port 22 + key login for the form's user(s). Never a password."""
        try:
            m = _clean_machine(json.loads(form_json))
        except Exception as e:
            return _err(e)
        res = {"host": m["host"], "port22": _port_open(m["host"]), "users": {}}
        if res["port22"]:
            for u in sorted({m["admin_user"], m["board_user"]}):
                ok, info = _key_login(u, m["host"])
                res["users"][u] = {"ok": ok, "info": info}
        res["pubkey"] = str(_pubkey() or "")
        _log(f"test {m['host']}: port22={res['port22']} "
             + " ".join(f"{u}={'key OK' if v['ok'] else 'no key'}"
                        for u, v in res["users"].items()))
        return _ok(**res)

    def fleet_make_key(self):
        """No SSH key yet: make ~/.ssh/id_ed25519 (no passphrase, so the
        board can poll unattended; same as `argus setup`)."""
        if _pubkey():
            return _ok(pubkey=str(_pubkey()))
        key = Path.home() / ".ssh" / "id_ed25519"
        try:
            key.parent.mkdir(parents=True, exist_ok=True)
            kg = shutil.which("ssh-keygen") or r"C:\Windows\System32\OpenSSH\ssh-keygen.exe"
            subprocess.run([kg, "-t", "ed25519", "-f", str(key), "-N", "",
                            "-C", f"argus@{socket.gethostname()}"],
                           check=True, capture_output=True, timeout=30,
                           creationflags=_NOWIN)
            _log(f"made SSH key {key}.pub")
            return _ok(pubkey=str(key) + ".pub")
        except Exception as e:
            return _err(f"ssh-keygen failed: {e}")

    def fleet_copy_key(self, host, user):
        """Open a console window that appends our PUBLIC key to the
        machine's authorized_keys. ssh asks the password in that window;
        the board never sees it. Click TEST again when it says done."""
        host, user = str(host).strip(), str(user).strip()
        if not HOST_RE.match(host) or not USER_RE.match(user):
            return _err("bad host or user")
        pub = _pubkey()
        if not pub:
            return _err("no SSH key yet: press MAKE KEY first")
        script = _cfg.STATE_DIR / "copy-key.ps1"
        script.write_text(r"""param([string]$Target, [string]$Pub)
$Host.UI.RawUI.WindowTitle = "ARGUS - copy SSH key to $Target"
Write-Host "ARGUS: copying your PUBLIC key to $Target" -ForegroundColor Red
Write-Host "ssh asks for that machine's password once. Argus never sees it.`n"
$remote = 'umask 077; mkdir -p ~/.ssh && touch ~/.ssh/authorized_keys && k=$(cat) && (grep -qxF "$k" ~/.ssh/authorized_keys || echo "$k" >> ~/.ssh/authorized_keys) && echo ARGUS-KEY-OK'
Get-Content -Raw $Pub | & ssh -o StrictHostKeyChecking=accept-new $Target $remote
if ($LASTEXITCODE -eq 0) { Write-Host "`nDone. Go back to Argus and press TEST." -ForegroundColor Green }
else { Write-Host "`nThat didn't work (exit $LASTEXITCODE). Check the user name and password." -ForegroundColor Yellow }
Read-Host "Press Enter to close"
""", encoding="utf-8")
        try:
            subprocess.Popen(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                 "-File", str(script), "-Target", f"{user}@{host}",
                 "-Pub", str(pub)], creationflags=_NEWCON)
            _log(f"copy-key window opened for {user}@{host}")
            return _ok()
        except Exception as e:
            return _err(e)

    def fleet_save_machine(self, form_json):
        """Add (no key) or update (key given) a machine."""
        try:
            form = json.loads(form_json)
            m = _clean_machine(form)
        except Exception as e:
            return _err(e)
        want = str(form.get("key") or "")
        box = {}

        def fn(cfg):
            ms = cfg.setdefault("machines", {})
            key = want if want in ms else _slug(m["label"], set(ms) | RESERVED)
            cur = dict(ms.get(key) or {})
            cur.update(m)
            cur.setdefault("mac", "")
            cur.setdefault("wol", False)
            ms[key] = cur
            box["key"] = key
        try:
            _cfg.edit(fn)
        except Exception as e:
            return _err(f"config.json not saved: {e}")
        _log(f"machine {box['key']} saved ({m['label']} {m['host']})")
        return _ok(key=box["key"], **_rebind(box["key"]))

    def fleet_remove_machine(self, key):
        """Forget a machine and every lane watching it."""
        key = str(key)
        inst = _H["installed"]()
        gone = [lid for lid, s in USER.items() if s["machine"] == key]
        gone += [t["lane"] for tid, t in TYPES.items()
                 if not t["multi"] and _cfg.lane_binding(tid) == key
                 and t["lane"] in inst]

        def fn(cfg):
            (cfg.get("machines") or {}).pop(key, None)
            cfg["lanes"] = [x for x in cfg.get("lanes") or []
                            if x.get("machine") != key]
            roles = cfg.setdefault("roles", {})
            for tid, t in TYPES.items():
                if not t["multi"] and (roles.get(tid) == key
                                       or (tid not in roles and tid == key)):
                    roles[tid] = None
        try:
            _cfg.edit(fn)
        except Exception as e:
            return _err(f"config.json not saved: {e}")
        for lid in gone:
            _drop_lane(lid)
        _log(f"machine {key} removed (lanes gone: {', '.join(gone) or 'none'})")
        return _ok(removed=gone)

    def fleet_add_lane(self, type_id, machine_key, title=""):
        """New lane of a type on a machine. Attached right away."""
        t = TYPES.get(str(type_id))
        machine_key = str(machine_key)
        if not t:
            return _err("unknown lane type")
        if not _cfg.machine(machine_key)["host"] or machine_key not in (
                _cfg.load().get("machines") or {}):
            return _err("pick one of your machines first")
        title = re.sub(r"\s+", " ", str(title or "").strip())[:24].upper()
        inst = _H["installed"]()
        if t["multi"]:
            lid = _slug("lx_" + (title or machine_key),
                        set(inst) | set(USER) | RESERVED)
            spec = {"id": lid, "type": type_id, "machine": machine_key,
                    "title": title or _cfg.machine(machine_key)["label"]}
            try:
                lane = build(spec)
                cand = dict(inst)
                cand[lid] = lane
                _H["verify"](cand)
                _cfg.edit(lambda c: c.setdefault("lanes", []).append(spec))
            except BaseException as e:      # verify raises SystemExit
                return _err(f"lane not added: {e}")
            inst[lid] = lane
            USER[lid] = spec
            _attach(lid)
            _log(f"lane {lid} ({t['title']}) added on {machine_key}")
            return _ok(lane=_payload(lane))
        # one-of-a-kind: bind the type to this machine, hot-add picks it up
        lid = t["lane"]
        if lid in inst:
            return _err(f"{t['title']} is already on the board. REMOVE it "
                        "first to move it to another machine.")
        try:
            _cfg.edit(lambda c: c.setdefault("roles", {}).__setitem__(
                type_id, machine_key))
        except Exception as e:
            return _err(f"config.json not saved: {e}")
        payload = _H["rescan"](lid)
        if not payload:
            return _err(f"{t['title']} binding saved, but the lane didn't "
                        "load: see CONSOLE for why")
        _attach(lid)
        _log(f"lane {lid} bound to {machine_key} and attached")
        return _ok(lane=payload)

    def fleet_remove_lane(self, lid):
        """Remove a lane for good (DETACH only hides it). User lanes leave
        config.json; a one-of-a-kind lane is unbound from its machine."""
        lid = str(lid)
        if lid in USER:
            try:
                _cfg.edit(lambda c: c.__setitem__("lanes", [
                    x for x in c.get("lanes") or [] if x.get("id") != lid]))
            except Exception as e:
                return _err(f"config.json not saved: {e}")
        else:
            tid = next((t for t, v in TYPES.items() if v.get("lane") == lid), None)
            if not tid:
                return _err("built-in lane: DETACH hides it, it can't be removed")
            try:
                _cfg.edit(lambda c: c.setdefault("roles", {}).__setitem__(tid, None))
            except Exception as e:
                return _err(f"config.json not saved: {e}")
        _drop_lane(lid)
        _log(f"lane {lid} removed")
        return _ok()


# -------------------------------------------------------------------- UI ---
CSS = r"""
#v2picker { min-width:360px; max-width:420px; max-height:72vh; overflow-y:auto; padding:0; }
#v2picker .fl-tabs { display:flex; border-bottom:1px solid rgba(255,0,60,.25); }
#v2picker .fl-tab { flex:1 1 0; border:none !important; border-radius:0 !important;
  padding:8px 4px !important; color:var(--dim) !important; background:none !important;
  box-shadow:none !important; border-bottom:2px solid transparent !important; }
#v2picker .fl-tab.on { color:var(--red) !important; border-bottom-color:var(--red) !important; }
#v2picker .fl-pane { padding:6px; }
#v2picker .fl-h { color:var(--red); font-size:9px; letter-spacing:1.5px; margin:8px 8px 4px; }
#v2picker .pk-sub { color:var(--dim); font-size:9px; letter-spacing:.5px; display:block; }
#v2picker .pk-btns { display:flex; gap:4px; flex:0 0 auto; }
#v2picker button.danger { border-color:rgba(157,0,255,.55); color:#C78BFF; }
#v2picker button.danger.armed { background:rgba(157,0,255,.25); color:#fff; }
#v2picker button[disabled] { opacity:.4; cursor:default; }
#v2picker .fl-form { display:grid; grid-template-columns:96px 1fr; gap:6px 8px;
  align-items:center; padding:6px 8px; }
#v2picker .fl-form label { color:var(--dim); font-size:9px; letter-spacing:1px; }
#v2picker input, #v2picker select { background:rgba(5,6,8,.85); color:var(--text);
  border:1px solid rgba(255,0,60,.30); font-family:inherit; font-size:11px;
  padding:4px 6px; outline:none; min-width:0; }
#v2picker input:focus, #v2picker select:focus { border-color:var(--pink);
  box-shadow:0 0 6px rgba(255,42,109,.35); }
#v2picker .fl-act { display:flex; gap:6px; justify-content:flex-end; padding:4px 8px 8px;
  flex-wrap:wrap; }
#v2picker .fl-note { color:var(--dim); font-size:10px; line-height:1.45; padding:2px 8px 6px; }
#v2picker .fl-res { font-size:10px; line-height:1.5; padding:4px 8px; }
#v2picker .fl-res .ok { color:#3DFFB0; } #v2picker .fl-res .no { color:var(--pink); }
#v2picker .fl-type { display:block; width:100%; text-align:left; margin:0 0 6px;
  padding:7px 9px !important; }
#v2picker .fl-type.on { border-color:var(--red) !important; background:rgba(255,0,60,.12) !important; }
#v2picker .fl-type b { color:#F0CDD3; font-weight:normal; letter-spacing:1px; }
#v2picker .fl-type span { display:block; color:var(--dim); font-size:9px; margin-top:2px;
  letter-spacing:.3px; text-transform:none; }
"""

JS = r"""
/* ==== ADD + chooser (fleet.py): LANES | NEW LANE | MACHINES ==== */
let FL = {tab:'lanes', st:null, type:'linux', form:{}, test:null, msg:'', arm:'', lm:''};
function flEsc(s){ return esc(s==null?'':s).replace(/"/g,'&quot;'); }
async function flLoad(){
  try{ FL.st = JSON.parse(await window.pywebview.api.fleet_state()); }
  catch(e){ FL.st = {ok:false, err:String(e)}; }
  drawPicker();
}
function flTab(t){ FL.tab=t; FL.msg=''; FL.arm=''; drawPicker(); }
function flMsg(m){ FL.msg=m; drawPicker(); }
function flMachLabel(k){
  const m=(FL.st&&FL.st.machines||[]).find(function(x){return x.key===k;});
  return m ? m.label : (k || '');
}
function drawPicker(){
  const p=document.getElementById('v2picker');
  if(!p) return;
  const tabs=[['lanes','LANES'],['newlane','NEW LANE'],['machines','MACHINES']];
  let h='<div class="fl-tabs">'+tabs.map(function(t){
    return '<button class="fl-tab'+(FL.tab===t[0]?' on':'')+'" onclick="flTab(\''+t[0]+'\')">'+t[1]+'</button>';
  }).join('')+'</div><div class="fl-pane">';
  if(!FL.st){ h+='<div class="fl-note">loading...</div></div>'; p.innerHTML=h; flLoad(); return; }
  if(!FL.st.ok){ h+='<div class="fl-note">'+flEsc(FL.st.err||'fleet offline')+'</div></div>'; p.innerHTML=h; return; }
  if(FL.tab==='lanes') h+=flLanesHtml();
  else if(FL.tab==='newlane') h+=flNewLaneHtml();
  else h+=flMachinesHtml();
  if(FL.msg) h+='<div class="fl-res">'+FL.msg+'</div>';
  p.innerHTML=h+'</div>';
}
function flLanesHtml(){
  const off=AVAIL.map(function(a){ return a.id; });
  const lanes=(FL.st.lanes||[]).filter(function(l){ return off.indexOf(l.id)>=0; });
  const on=(FL.st.lanes||[]).filter(function(l){ return off.indexOf(l.id)<0; });
  let h='<div class="fl-h">DETACHED</div>';
  if(!lanes.length) h+='<div class="fl-note">Nothing detached. NEW LANE adds one.</div>';
  for(const l of lanes) h+=flLaneRow(l, false);
  if(on.length){ h+='<div class="fl-h">ON THE BOARD</div>';
    for(const l of on) h+=flLaneRow(l, true); }
  return h;
}
function flLaneRow(l, onBoard){
  const sub=(l.machine?flMachLabel(l.machine)+' \u00B7 ':'')+(l.type?l.type.toUpperCase():'BUILT-IN');
  let b='';
  if(!onBoard) b+='<button onclick="attachLane(\''+l.id+'\')">ATTACH +</button>';
  if(l.removable){
    const armed=FL.arm==='lane:'+l.id;
    b+='<button class="danger'+(armed?' armed':'')+'" onclick="flRemoveLane(\''+l.id+'\')">'
      +(armed?'SURE? REMOVE':'REMOVE')+'</button>';
  }
  return '<div class="pk-row"><span class="pk-t">&#9679; '+flEsc(l.title)
    +'<span class="pk-sub">'+flEsc(sub)+'</span></span><span class="pk-btns">'+b+'</span></div>';
}
function flNewLaneHtml(){
  const ms=FL.st.machines||[];
  let h='<div class="fl-h">1 \u00B7 LANE TYPE</div><div style="padding:0 8px">';
  for(const t of FL.st.types){
    h+='<button class="fl-type'+(FL.type===t.id?' on':'')+'"'+(t.taken?' disabled':'')
      +' onclick="FL.type=\''+t.id+'\';drawPicker()"><b>'+flEsc(t.title)+'</b>'
      +'<span>'+flEsc(t.taken?'already on the board (REMOVE it to move it)':t.desc)+'</span></button>';
  }
  h+='</div><div class="fl-h">2 \u00B7 WHICH MACHINE</div>';
  if(!ms.length){
    return h+'<div class="fl-note">No machines yet. Add one under MACHINES first.</div>'
      +'<div class="fl-act"><button onclick="flTab(\'machines\')">+ NEW MACHINE</button></div>';
  }
  h+='<div class="fl-form"><label>MACHINE</label><select id="fl-lm" onchange="FL.lm=this.value">'
    +ms.map(function(m){ return '<option value="'+flEsc(m.key)+'"'+(m.key===FL.lm?' selected':'')+'>'+flEsc(m.label)+' \u00B7 '+flEsc(m.host)+'</option>'; }).join('')
    +'</select><label>TILE NAME</label><input id="fl-lt" maxlength="24" placeholder="(machine name)"></div>'
    +'<div class="fl-act"><button onclick="flAddLane()">ADD LANE +</button></div>';
  return h;
}
function flMachinesHtml(){
  const ms=FL.st.machines||[];
  let h='<div class="fl-h">YOUR MACHINES</div>';
  if(!ms.length) h+='<div class="fl-note">None yet.</div>';
  for(const m of ms){
    const armed=FL.arm==='m:'+m.key;
    h+='<div class="pk-row"><span class="pk-t">&#9679; '+flEsc(m.label)
      +'<span class="pk-sub">'+flEsc((m.admin_user||'?')+'@'+m.host)+'</span></span><span class="pk-btns">'
      +'<button onclick="flEdit(\''+m.key+'\')">EDIT</button>'
      +'<button class="danger'+(armed?' armed':'')+'" onclick="flRemoveMachine(\''+m.key+'\')">'
      +(armed?'SURE? FORGET':'FORGET')+'</button></span></div>';
  }
  const f=FL.form;
  h+='<div class="fl-h">'+(f.key?'EDIT '+flEsc(flMachLabel(f.key)):'+ NEW MACHINE')+'</div>'
    +'<div class="fl-form">'
    +'<label>NAME</label><input id="fl-ml" maxlength="24" placeholder="e.g. HOMESERVER" value="'+flEsc(f.label||'')+'">'
    +'<label>IP / HOST</label><input id="fl-mh" placeholder="IP or hostname" value="'+flEsc(f.host||'')+'">'
    +'<label>YOUR SSH USER</label><input id="fl-ma" placeholder="pi" value="'+flEsc(f.admin_user||'')+'">'
    +'<label>BOARD USER</label><input id="fl-mb" placeholder="(same as yours)" value="'+flEsc(f.board_user||'')+'">'
    +'</div><div class="fl-note">Key login only. The board polls as BOARD USER (a low-privilege '
    +'account is best). Argus never asks for or stores a password.</div>';
  if(!FL.st.pubkey){
    h+='<div class="fl-note">No SSH key on this PC yet.</div>'
      +'<div class="fl-act"><button onclick="flMakeKey()">MAKE KEY</button></div>';
  }
  h+='<div class="fl-act">'
    +(f.key?'<button onclick="FL.form={};FL.test=null;FL.msg=\'\';drawPicker()">CANCEL</button>':'')
    +'<button onclick="flTest()">TEST</button>'
    +'<button onclick="flSaveMachine()">SAVE MACHINE</button></div>';
  if(FL.test) h+=flTestHtml(FL.test);
  return h;
}
function flTestHtml(r){
  if(!r.ok) return '<div class="fl-res"><span class="no">'+flEsc(r.err)+'</span></div>';
  let h='<div class="fl-res">';
  h+=(r.port22?'<span class="ok">&#10003; '+flEsc(r.host)+':22 answers</span>'
               :'<span class="no">&#10007; '+flEsc(r.host)+':22 doesn\'t answer. Is it on, with SSH enabled?</span>')+'<br>';
  for(const u in (r.users||{})){
    const x=r.users[u];
    if(x.ok){ h+='<span class="ok">&#10003; key login as '+flEsc(u)+'</span> <span style="color:var(--dim)">'+flEsc(x.info)+'</span><br>'; }
    else{
      h+='<span class="no">&#10007; no key login as '+flEsc(u)+'</span> <span style="color:var(--dim)">'+flEsc(x.info)+'</span>';
      if(r.pubkey) h+=' <button onclick="flCopyKey(\''+flEsc(u)+'\')">COPY MY KEY</button>';
      h+='<br>';
    }
  }
  return h+'</div>';
}
function flReadForm(){
  const v=function(id){ const e=document.getElementById(id); return e?e.value.trim():''; };
  FL.form={key:FL.form.key||'', label:v('fl-ml'), host:v('fl-mh'),
           admin_user:v('fl-ma'), board_user:v('fl-mb')};
  return FL.form;
}
function flEdit(k){
  const m=(FL.st.machines||[]).find(function(x){return x.key===k;});
  if(!m) return;
  FL.form={key:m.key, label:m.label, host:m.host, admin_user:m.admin_user,
           board_user:m.board_user===m.admin_user?'':m.board_user};
  FL.test=null; FL.msg=''; drawPicker();
}
async function flTest(){
  const f=flReadForm();
  FL.test=null; flMsg('testing '+flEsc(f.host)+' ...');
  FL.test=JSON.parse(await window.pywebview.api.fleet_test(JSON.stringify(f)));
  FL.msg=''; drawPicker();
}
async function flCopyKey(u){
  const f=flReadForm();
  const r=JSON.parse(await window.pywebview.api.fleet_copy_key(f.host, u));
  flMsg(r.ok?'A console window opened: type the password for '+flEsc(u)+'@'+flEsc(f.host)
    +' there, then press TEST again.':'<span class="no">'+flEsc(r.err)+'</span>');
}
async function flMakeKey(){
  const r=JSON.parse(await window.pywebview.api.fleet_make_key());
  await flLoad();
  flMsg(r.ok?'<span class="ok">key ready: '+flEsc(r.pubkey)+'</span>':'<span class="no">'+flEsc(r.err)+'</span>');
}
async function flSaveMachine(){
  const f=flReadForm();
  const r=JSON.parse(await window.pywebview.api.fleet_save_machine(JSON.stringify(f)));
  if(!r.ok){ flMsg('<span class="no">'+flEsc(r.err)+'</span>'); return; }
  const lab=f.label||f.host;
  for(const p of (r.reload||[])) applyHotReload(p);
  for(const p of (r.readd||[])){ removeLaneLive(p.laneId); addLaneLive(p); }
  if((r.readd||[]).length) await boardLoad();
  FL.form={}; FL.test=null; FL.lm=r.key;
  await flLoad();
  flMsg('<span class="ok">&#10003; '+flEsc(lab.toUpperCase())+' saved.</span> '
    +'<button onclick="FL.type=\'linux\';flTab(\'newlane\')">ADD A LANE FOR IT +</button>');
}
async function flRemoveMachine(k){
  if(FL.arm!=='m:'+k){ FL.arm='m:'+k; drawPicker();
    setTimeout(function(){ if(FL.arm==='m:'+k){ FL.arm=''; drawPicker(); } }, 4000); return; }
  FL.arm='';
  const r=JSON.parse(await window.pywebview.api.fleet_remove_machine(k));
  for(const id of (r.removed||[])) removeLaneLive(id);
  await boardLoad(); await flLoad();
  flMsg(r.ok?'machine forgotten'+((r.removed||[]).length?', lanes removed: '+flEsc(r.removed.join(', ')):'')
            :'<span class="no">'+flEsc(r.err)+'</span>');
}
async function flAddLane(){
  const m=document.getElementById('fl-lm'), t=document.getElementById('fl-lt');
  const r=JSON.parse(await window.pywebview.api.fleet_add_lane(FL.type, m?m.value:'', t?t.value:''));
  if(!r.ok){ flMsg('<span class="no">'+flEsc(r.err)+'</span>'); return; }
  if(r.lane) addLaneLive(r.lane);
  await boardLoad(); await flLoad();
  flMsg('<span class="ok">&#10003; '+flEsc(r.lane.title)+' is on the board.</span>');
}
async function flRemoveLane(id){
  if(FL.arm!=='lane:'+id){ FL.arm='lane:'+id; drawPicker();
    setTimeout(function(){ if(FL.arm==='lane:'+id){ FL.arm=''; drawPicker(); } }, 4000); return; }
  FL.arm='';
  const r=JSON.parse(await window.pywebview.api.fleet_remove_lane(id));
  if(r.ok) removeLaneLive(id);
  await boardLoad(); await flLoad();
  if(!r.ok) flMsg('<span class="no">'+flEsc(r.err)+'</span>');
}
function removeLaneLive(id){
  delete TILES[id]; delete LANE_GRAPHS[id];
  ADDED=ADDED.filter(function(x){ return x!==id; });
  AVAIL=AVAIL.filter(function(a){ return a.id!==id; });
  const fn='render_'+id, i=LIVE_RENDER_FNS.indexOf(fn);
  if(i>=0) LIVE_RENDER_FNS.splice(i,1);
  if(typeof window[fn]==='function') window[fn]=function(){};
  const st=document.getElementById('style-'+id); if(st) st.remove();
  drawCanvas();
}
document.addEventListener('mousedown', function(ev){
  const p=document.getElementById('v2picker');
  if(!p || p.hidden || ev.target.closest('#v2picker,#v2add')) return;
  p.hidden=true;                       /* click outside closes the chooser */
});
function togglePicker(){
  const p=document.getElementById('v2picker');
  p.hidden=!p.hidden;
  if(!p.hidden){ FL.msg=''; FL.arm=''; flLoad(); }
}
"""
