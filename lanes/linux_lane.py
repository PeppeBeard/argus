"""LINUX BOX - the auto-detecting lane: any Linux machine you can SSH into.

It builds itself from what the box runs. One no-sudo DISCOVER probe asks
every capability module in lanes/caps/ "are you here?" (docker, mdadm,
ZFS, SnapRAID, OMV, VPN tunnels, systemd, drives, Raspberry Pi...), and
the tile grows a tag, a card group and alarms for each one that answers.
Discovery re-runs every DISCOVER_S, on RESCAN, and when a caps file
changes, so a new container just shows up. Right-click any detected card:
PIN (to the hero row), HIDE (alarms still fire) or MUTE (alarms off). Prefs live per lane in config.json "caps".

Not a fixed lane. The board's ADD + chooser creates any number of these,
each bound to one machine from config.json, and fleet.py builds one tile
per entry with make(). Nothing to install on the machine: one plain SSH
command reads /proc, df and /sys, no sudo.

Collect never blocks the board: each tile polls its machine on its own
thread every POLL_S seconds and collect() hands back the latest result.
A machine that is off costs a 1-second port check, not an SSH timeout.

Edit this file while the board runs and every LINUX BOX tile hot-reloads.
"""
import importlib
import json
import os
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import lane_layout
importlib.reload(lane_layout)
import argus_config as _cfg
import caps as _caps

TYPE_ID = "linux"
TYPE_TITLE = "LINUX BOX"
TYPE_DESC = ("Any Linux machine over SSH. Finds what it runs by itself: "
             "docker, RAID, ZFS, SnapRAID, VPN, services, drives")
POLL_S = 5
DISCOVER_S = 600          # quiet re-discovery: new containers show up

COLLECT_KEYS = ["alive", "ssh", "err", "at", "os", "hostname", "uptime_s",
                "load", "cores", "cpu", "ram_pct", "ram_used_mb",
                "ram_total_mb", "swap_pct", "temp_c", "disks",
                "net_down_bps", "net_up_bps", "caps", "caps_err",
                "alarms", "sec", "machine"]

_NOWIN = 0x08000000 if os.name == "nt" else 0

# One SSH round trip. Sections split on __X markers; every probe is
# allowed to fail on its own (no /sys thermal on a VM, no os-release...).
_CMD = ("echo __L; cat /proc/loadavg; echo __S; head -1 /proc/stat; "
        "echo __M; grep -E '^(MemTotal|MemAvailable|SwapTotal|SwapFree):' "
        "/proc/meminfo; echo __D; df -P -k -x tmpfs -x devtmpfs -x squashfs "
        "-x overlay -x efivarfs 2>/dev/null | tail -n +2; echo __T; "
        "cat /sys/class/thermal/thermal_zone*/temp 2>/dev/null; echo __N; "
        "tail -n +3 /proc/net/dev; echo __U; cat /proc/uptime; echo __O; "
        "(. /etc/os-release 2>/dev/null; echo \"$PRETTY_NAME\"); nproc; "
        "hostname; echo __END")


def _sections(out):
    sec, cur = {}, None
    for line in out.splitlines():
        if line.startswith("__") and line.strip().isupper():
            cur = line.strip()[2:]
            sec[cur] = []
        elif cur:
            sec[cur].append(line)
    return sec


def parse(out, prev):
    """Raw command output -> lane dict. prev = (cpu_tuple, net_tuple, ts)
    from the last poll, for rates. Returns (dict, new_prev)."""
    s = _sections(out)
    d, now = {}, time.time()
    try:
        la = s.get("L", [""])[0].split()
        d["load"] = [float(x) for x in la[:3]]
    except (ValueError, IndexError):
        pass
    cpu_t = None
    try:
        f = [int(x) for x in s["S"][0].split()[1:]]
        idle = f[3] + (f[4] if len(f) > 4 else 0)
        cpu_t = (sum(f), idle)
        if prev and prev[0]:
            dt, di = cpu_t[0] - prev[0][0], cpu_t[1] - prev[0][1]
            if dt > 0:
                d["cpu"] = round(100.0 * (dt - di) / dt, 1)
    except (KeyError, ValueError, IndexError):
        pass
    mem = {}
    for line in s.get("M", []):
        k, _, v = line.partition(":")
        try:
            mem[k.strip()] = int(v.split()[0])
        except (ValueError, IndexError):
            pass
    if mem.get("MemTotal"):
        tot, av = mem["MemTotal"], mem.get("MemAvailable", 0)
        d["ram_total_mb"] = round(tot / 1024)
        d["ram_used_mb"] = round((tot - av) / 1024)
        d["ram_pct"] = round(100.0 * (tot - av) / tot, 1)
    if mem.get("SwapTotal"):
        d["swap_pct"] = round(100.0 * (mem["SwapTotal"] - mem.get("SwapFree", 0))
                              / mem["SwapTotal"], 1)
    disks, seen = [], set()
    for line in s.get("D", []):
        p = line.split()
        if len(p) < 6 or not p[1].isdigit() or p[0] in seen:
            continue
        seen.add(p[0])
        size, used, avail = int(p[1]), int(p[2]), int(p[3])
        if size < 512 * 1024:          # skip tiny boot/firmware partitions
            continue
        disks.append({"mount": p[5], "pct": round(100.0 * used / size, 1)
                      if size else 0, "free_gb": round(avail / 1024**2, 1),
                      "size_gb": round(size / 1024**2, 1)})
    d["disks"] = disks[:8]
    temps = []
    for line in s.get("T", []):
        try:
            v = int(line.strip())
            if 0 < v < 150000:
                temps.append(v / 1000.0)
        except ValueError:
            pass
    if temps:
        d["temp_c"] = round(max(temps), 1)
    rx = tx = 0
    for line in s.get("N", []):
        name, _, rest = line.partition(":")
        name = name.strip()
        if not rest or name == "lo" or name.startswith(("veth", "docker", "br-")):
            continue
        f = rest.split()
        try:
            rx += int(f[0])
            tx += int(f[8])
        except (ValueError, IndexError):
            pass
    net_t = (rx, tx, now)
    if prev and prev[1]:
        dt = now - prev[1][2]
        if dt > 0.5:
            d["net_down_bps"] = round(max(0, rx - prev[1][0]) / dt)
            d["net_up_bps"] = round(max(0, tx - prev[1][1]) / dt)
    try:
        d["uptime_s"] = int(float(s["U"][0].split()[0]))
    except (KeyError, ValueError, IndexError):
        pass
    o = [x for x in s.get("O", []) if x.strip()]
    if o:
        d["os"] = o[0].strip() if not o[0].strip().isdigit() else ""
        nums = [x for x in o if x.strip().isdigit()]
        if nums:
            d["cores"] = int(nums[0])
        d["hostname"] = o[-1].strip()
    return d, (cpu_t, net_t, now)


def _port_open(host, port=22, timeout=1.0):
    try:
        socket.create_connection((host, port), timeout=timeout).close()
        return True
    except OSError:
        return False


class _Poller:
    """One background poller per tile. collect() never waits on SSH."""

    def __init__(self, machine_key):
        self.key = machine_key
        self.data = {}
        self.prev = None
        self.busy = False
        self.last = 0.0
        self.lock = threading.Lock()
        self.dead = False
        self.info = {}            # cap id -> discovery info (ok / locked)
        self.disc_at = 0.0
        self.disc_stamp = None
        self.rescan = False
        self.tick = 0
        self.cap_prev = {}        # cap id -> parse state (rates...)
        self.views = {}           # cap id -> raw view (prefs applied later)
        self.cap_data = {}        # cap id -> last parsed data
        self.cap_err = []

    def kick(self):
        with self.lock:
            if self.dead or self.busy or time.time() - self.last < POLL_S:
                return
            self.busy, self.last = True, time.time()
        threading.Thread(target=self._run, daemon=True,
                         name=f"linux-poll-{self.key}").start()

    def _run(self):
        try:
            self.data = self._poll()
        except Exception as e:                       # never kill the thread
            self.data = {"alive": None, "err": f"poll error: {e!r}",
                         "at": time.time()}
        finally:
            self.busy = False

    def _ssh(self, user, host, cmd, timeout=15):
        return subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
             "-o", "StrictHostKeyChecking=accept-new",
             f"{user}@{host}", cmd],
            capture_output=True, text=True, timeout=timeout,
            creationflags=_NOWIN)

    def _discover(self, user, host, mods):
        """One SSH call: every module's DETECT. Sets self.info."""
        cmd = "".join(f"echo __D_{cid.upper()}; ( {m.DETECT} ) 2>/dev/null; "
                      for cid, m in mods.items()) + "echo __END"
        r = self._ssh(user, host, cmd, timeout=30)
        if "__END" not in r.stdout:
            return False
        sec = _sections(r.stdout)
        info, errs = {}, []
        for cid, m in mods.items():
            try:
                got = m.detect(sec.get("D_" + cid.upper(), []))
                if got:
                    # who the board is, so modules can skip its own logins
                    got["_me"], got["_me_ip"] = user, _cfg.board_self()[1]
                    info[cid] = got
            except Exception as e:
                errs.append(f"{cid} detect: {e!r}"[:160])
        self.info, self.disc_at, self.cap_err = info, time.time(), errs
        self.cap_prev = {k: v for k, v in self.cap_prev.items() if k in info}
        return True

    def _poll(self):
        m = _cfg.machine(self.key)                   # live: config edits apply
        host, user = m["host"], m["board_user"] or m["admin_user"]
        base = {"at": time.time(), "label": m["label"], "host": host,
                "machine": self.key, "auto": True}
        if not host:
            return dict(base, alive=None, err="machine not in config.json")
        if not _port_open(host):
            self.prev = None
            return dict(base, alive=False, ssh=False, err="port 22 closed")
        mods = _caps.load_all()
        try:
            if (self.rescan or not self.disc_at or self.disc_stamp != _caps.stamp()
                    or time.time() - self.disc_at > DISCOVER_S):
                self.rescan = False
                self.disc_stamp = _caps.stamp()
                if not self._discover(user, host, mods):
                    self.disc_at = time.time() - DISCOVER_S + 60   # retry in 1 min
            self.tick += 1
            live = {cid: mods[cid] for cid, inf in self.info.items()
                    if cid in mods and inf.get("state") == "ok"}
            extra = ""
            for cid, cm in live.items():
                try:
                    sh = cm.poll(self.info[cid], self.tick)
                except Exception:
                    sh = ""
                if sh:
                    extra += f"echo __C_{cid.upper()}; ( {sh} ) 2>/dev/null; "
            r = self._ssh(user, host, _CMD.replace("echo __END", extra + "echo __END"))
        except subprocess.TimeoutExpired:
            return dict(base, alive=True, ssh=False, err="ssh timed out")
        if r.returncode != 0 or "__END" not in r.stdout:
            why = (r.stderr or "").strip().splitlines()
            return dict(base, alive=True, ssh=False,
                        err=(why[-1] if why else f"ssh rc={r.returncode}")[:160])
        d, self.prev = parse(r.stdout, self.prev)
        self.views = self._cap_views(r.stdout, live, mods)
        return dict(base, alive=True, ssh=True, **d)

    def _cap_views(self, out, live, mods):
        sec, views, errs = _sections(out), {}, list(self.cap_err)
        for cid, inf in self.info.items():
            cm = mods.get(cid)
            if cm is None:
                continue
            title = getattr(cm, "TITLE", cid.upper())
            if inf.get("state") == "locked":
                views[cid] = {"title": title, "locked": inf.get("hint", "needs access"),
                              "tags": [(title + " LOCKED", False, inf.get("hint", ""))],
                              "cards": []}
                continue
            if cid not in live:
                continue
            try:
                data, self.cap_prev[cid] = cm.parse(
                    sec.get("C_" + cid.upper(), []), inf, self.cap_prev.get(cid))
                self.cap_data[cid] = data
                v = cm.view(data, inf) or {}
                views[cid] = {"title": title, "tags": list(v.get("tags", [])),
                              "cards": list(v.get("cards", []))}
            except Exception as e:
                errs.append(f"{cid}: {e!r}"[:160])
        self.cap_err_live = errs + _caps.errors()
        return views


_POLLERS = {}   # lane id -> _Poller (survives hot-reload via adopt below)


def _prefs(lid):
    for x in _cfg.user_lanes():
        if x.get("id") == lid:
            c = x.get("caps") or {}
            return (set(c.get("hide") or []), list(c.get("pin") or []),
                    set(c.get("mute") or []))
    return set(), [], set()


def alarms(views, mute):
    """Every card a module flagged as an alarm, hidden or not (hiding is
    for the eyes; only MUTE silences). For the generic rulebook rules."""
    out = []
    for cid, v in views.items():
        if f"mod:{cid}" in mute:
            continue
        for c in v.get("cards", []):
            if c.get("alarm") and c.get("key") not in mute:
                out.append({"key": c["key"], "state": str(c.get("short", "")),
                            "text": c.get("why") or f"{c.get('lab', '')}: {c.get('val', '')}"})
    return out


def apply_prefs(views, hide, pin, mute=()):
    """Raw module views -> what the tile draws: tags strip, pinned heroes,
    one card group per module (hidden items dropped, counted)."""
    tags, groups, pins, hidden = [], [], {}, 0
    for cid, v in views.items():
        if f"mod:{cid}" in hide:
            hidden += 1
            continue
        tags += [{"t": str(t[0]), "ok": t[1], "tip": str(t[2]) if len(t) > 2 else ""}
                 for t in v.get("tags", [])]
        if v.get("locked"):
            groups.append({"id": cid, "t": v["title"] + " · LOCKED", "locked": True,
                           "cards": [{"key": f"mod:{cid}", "lab": "NEEDS ACCESS",
                                      "val": v["locked"]}]})
            continue
        cards = []
        for c in v.get("cards", []):
            k = c.get("key", "")
            if k in hide:
                hidden += 1
                continue
            c = dict(c, mod=cid, muted=k in mute or f"mod:{cid}" in mute)
            if k in pin:
                pins[k] = c
            else:
                cards.append(c)
        if cards:
            groups.append({"id": cid, "t": v["title"], "cards": cards})
    return {"tags": tags, "groups": groups, "hidden": hidden,
            "pins": [pins[k] for k in pin if k in pins]}


def lane_command(lid, cmd):
    """lane_cmd(lid, JSON) from the tile: {"op": pin|unpin|hide|unhide_all|
    rescan, "key": "docker:gluetun"}. Only touches this lane's "caps"."""
    try:
        req = json.loads(cmd)
        op, key = req.get("op"), str(req.get("key", ""))[:120]
    except (ValueError, AttributeError):
        return {"ok": False, "msg": "bad request"}
    if op == "rescan":
        p = _POLLERS.get(lid)
        if p:
            p.rescan, p.last = True, 0
        return {"ok": True, "msg": "rescanning"}
    if op not in ("pin", "unpin", "hide", "unhide_all", "mute", "unmute") or (op != "unhide_all" and not key):
        return {"ok": False, "msg": f"unknown op {op!r}"}

    def fn(cfg):
        for x in cfg.get("lanes") or []:
            if isinstance(x, dict) and x.get("id") == lid:
                c = x.setdefault("caps", {})
                hide, pin = c.setdefault("hide", []), c.setdefault("pin", [])
                mute = c.setdefault("mute", [])
                if op == "mute" and key not in mute:
                    mute.append(key)
                elif op == "unmute" and key in mute:
                    mute.remove(key)
                if op == "pin" and key not in pin:
                    pin.append(key)
                elif op == "unpin" and key in pin:
                    pin.remove(key)
                elif op == "hide":
                    if key not in hide:
                        hide.append(key)
                    if key in pin:
                        pin.remove(key)
                elif op == "unhide_all":
                    hide.clear()
                return
        raise ValueError("lane not in config")
    try:
        _cfg.edit(fn)
    except Exception as e:
        return {"ok": False, "msg": f"could not save: {e}"}
    return {"ok": True, "msg": f"{op} {key}".strip()}

RENDER_JS_SHARED = r"""
function lxDur(s){
  if(s==null) return '?';
  const d=Math.floor(s/86400), h=Math.floor(s%86400/3600), m=Math.floor(s%3600/60);
  return d ? d+'d '+h+'h' : (h ? h+'h '+m+'m' : m+'m');
}
function renderLinuxBox(d, id){
  const x = d[id] || {};
  const el = document.getElementById(id + '-body');
  if(!el) return;
  if(x._err){ el.innerHTML = '<div style="color:var(--purple)">&gt; lane error: '
    + esc(x._err) + '</div>'; return; }
  if(!x.at){ el.innerHTML = '&gt; dialing ' + esc(x.host || 'machine') + '...'; return; }
  let pre = '<div class="lx-tags">'
    + '<span class="lx-tag' + (x.alive ? ' up' : '') + '">' + (x.alive ? 'ONLINE' : 'OFFLINE') + '</span>'
    + '<span class="lx-tag' + (x.ssh ? ' up' : '') + '">SSH</span>'
    + (x.os ? '<span class="lx-tag up">' + esc(x.os) + '</span>' : '')
    + (x.ssh && x.caps ? lxCapTags(x.caps) : '')
    + '</div>';
  if(!x.ssh){
    LANE_GRAPHS[id] = null;
    laneSetHtml(el, pre + '<div class="lx-off">' + esc(x.host || '') + ' &middot; '
      + esc(x.err || 'no data') + '</div>');
    return;
  }
  const heroes = [];
  if(x.cpu != null) heroes.push({num:String(Math.round(x.cpu)), unit:'%',
    lab:'CPU' + (x.cores ? ' · ' + x.cores + ' cores' : ''), alert:x.cpu >= 90});
  if(x.ram_pct != null) heroes.push({num:String(Math.round(x.ram_pct)), unit:'%',
    lab:'RAM · ' + (x.ram_total_mb >= 1024 ? (x.ram_total_mb/1024).toFixed(1) + ' GB'
      : x.ram_total_mb + ' MB'), alert:x.ram_pct >= 90});
  if(x.temp_c != null) heroes.push({num:String(Math.round(x.temp_c)), unit:'°C',
    lab:'TEMP', alert:x.temp_c >= 75});
  else if(x.load) heroes.push({num:x.load[0].toFixed(2), unit:'',
    lab:'LOAD 1M', alert:x.cores && x.load[0] > x.cores});
  const cx = x.caps || {tags:[], groups:[], pins:[], hidden:0};
  for(const c of cx.pins || []) heroes.push({num:esc(c.short || c.val), unit:'',
    lab:esc(c.lab), alert:!!c.hot, key:c.key});
  const groups = [];
  const sys = [
    {lab:'HOST', val:esc(x.hostname || x.host || '?')},
    {lab:'UPTIME', val:lxDur(x.uptime_s)}];
  if(x.load) sys.push({lab:'LOAD 1/5/15', val:x.load.map(function(v){return v.toFixed(2);}).join(' / ')});
  if(x.swap_pct != null) sys.push({lab:'SWAP', val:x.swap_pct.toFixed(0) + '%',
    pct:x.swap_pct, hot:x.swap_pct >= 80});
  groups.push({t:'SYSTEM', cards:sys});
  const drives = (x.disks || []).map(function(k){
    return {lab:'DISK ' + esc(k.mount), val:k.pct.toFixed(0) + '% · ' + k.free_gb + ' GB free',
      pct:k.pct, hot:k.pct >= 85}; });
  if(drives.length) groups.push({t:'STORAGE', cards:drives});
  for(const g of cx.groups || []) groups.push({t:esc(g.t), cards:g.cards.map(function(c){
    return {lab:esc(c.lab), val:esc(c.val), pct:c.pct, hot:!!c.hot,
      attrs:' data-k="' + lxAttr(c.key) + '"' + (g.locked ? ' data-locked="1"' : '')
        + (c.hot ? ' data-hot="1"' : '') + (c.muted ? ' data-muted="1"' : '')}; })});
  for(const e of x.caps_err || []) groups.push({t:'CAPS ERROR', cards:[{lab:'MODULE', val:esc(e)}]});
  const graph = {label:'NET — B/S', canvasId:'ng-' + id, series:[
    {name:'DOWN', color:'#FF2A6D', dotted:false, data:x.net_down_bps || 0},
    {name:'UP', color:'#FF003C', dotted:true, data:x.net_up_bps || 0}]};
  LANE_GRAPHS[id] = graph;
  laneSetHtml(el, laneBodyHtml({pre:pre, heroes:heroes, groups:groups, graph:graph}));
  lxTagHeroes(el, heroes);
  lxWire(id);
}
function lxAttr(s){ return String(s).replace(/&/g,'&amp;').replace(/"/g,'&quot;').replace(/</g,'&lt;'); }
function lxCapTags(cx){
  let h = '';
  for(const t of cx.tags || [])
    h += '<span class="lx-tag' + (t.ok === true ? ' up' : (t.ok === false ? ' bad' : ''))
      + '" title="' + lxAttr(t.tip || '') + '">' + esc(t.t) + '</span>';
  h += '<span class="lx-tag lx-act" data-op="rescan" title="probe the box again for what it runs">RESCAN</span>';
  if(cx.hidden) h += '<span class="lx-tag lx-act" data-op="unhide_all" title="show everything again">'
    + cx.hidden + ' HIDDEN · SHOW</span>';
  return h;
}
function lxTagHeroes(el, heroes){
  const hs = el.querySelectorAll('.hero');
  let i = hs.length - heroes.length;
  for(const h of heroes){ if(h.key && hs[i]) hs[i].setAttribute('data-k', h.key); i++; }
}
async function lxCmd(id, op, key){
  try{
    if(!window.pywebview || !window.pywebview.api || !window.pywebview.api.lane_cmd) return;
    await window.pywebview.api.lane_cmd(id, JSON.stringify({op:op, key:key || ''}));
  }catch(e){}
}
function lxMenuClose(){ const m = document.getElementById('lx-menu'); if(m) m.remove(); }
function lxWire(id){
  const root = document.getElementById(id);
  if(!root || root.__lxWired) return;
  root.__lxWired = true;
  root.addEventListener('click', function(ev){
    const a = ev.target.closest('[data-op]');
    if(a && root.contains(a)){ ev.stopPropagation(); lxCmd(id, a.getAttribute('data-op'));
      a.textContent = '...'; }
  });
  root.addEventListener('contextmenu', function(ev){
    const c = ev.target.closest('[data-k]');
    if(!c || !root.contains(c)) return;
    ev.preventDefault(); ev.stopPropagation(); lxMenuClose();
    const key = c.getAttribute('data-k'), mod = 'mod:' + key.split(':')[0];
    const pinned = c.classList.contains('hero');
    const locked = c.hasAttribute('data-locked');
    const items = locked ? [['hide', key, 'HIDE THIS MODULE']]
      : [[pinned ? 'unpin' : 'pin', key, pinned ? 'UNPIN' : 'PIN TO TOP'],
         ['hide', key, 'HIDE'], ['hide', mod, 'HIDE WHOLE GROUP'],
         c.hasAttribute('data-muted') ? ['unmute', key, 'UNMUTE ALARMS']
           : ['mute', key, 'MUTE ALARMS']];
    const m = document.createElement('div');
    m.id = 'lx-menu';
    m.style.cssText = 'position:fixed;z-index:99999;left:' + ev.clientX + 'px;top:' + ev.clientY
      + 'px;background:rgba(8,6,12,.96);border:1px solid var(--red);font-size:10px;'
      + 'letter-spacing:1px;min-width:140px;box-shadow:0 0 8px rgba(255,0,60,.4)';
    for(const it of items){
      const b = document.createElement('div');
      b.textContent = it[2];
      b.style.cssText = 'padding:5px 10px;cursor:pointer;color:var(--pink)';
      b.onmouseenter = function(){ b.style.background = 'rgba(255,0,60,.18)'; };
      b.onmouseleave = function(){ b.style.background = ''; };
      b.onclick = function(){ lxMenuClose(); lxCmd(id, it[0], it[1]); };
      m.appendChild(b);
    }
    document.body.appendChild(m);
    setTimeout(function(){ document.addEventListener('click', lxMenuClose, {once:true}); }, 0);
  });
}
"""

_EXTRA_CSS = """
{s} .lx-tags {{ margin:0 0 6px 0; }}
{s} .lx-tag {{ display:inline-block; font-size:9px; letter-spacing:1px; margin:0 4px 4px 0;
  padding:1px 6px; border:1px solid rgba(122,122,140,.5); color:var(--dim); }}
{s} .lx-tag.up {{ color:var(--pink); border-color:var(--pink); }}
{s} .lx-tag.bad {{ color:#fff; border-color:var(--red); background:rgba(255,0,60,.35); }}
{s} .lx-tag.lx-act {{ cursor:pointer; border-style:dashed; }}
{s} .lx-tag.lx-act:hover {{ color:var(--pink); border-color:var(--pink); }}
{s} [data-k] {{ cursor:context-menu; }}
{s} [data-hot] .val {{ color:var(--red); }}
{s} [data-muted] .lab::after {{ content:' · MUTED'; color:var(--dim); }}
{s} [data-locked] .val {{ color:var(--dim); font-size:10px; white-space:normal; }}
{s} .lx-off {{ color:var(--dim); font-size:11px; padding:8px 0; }}
"""


def make(lid, machine_key, title):
    """One LINUX BOX tile. lid is a safe slug (fleet.py checks it), so it
    can name the JS render function and the DOM ids."""
    m = _cfg.machine(machine_key)
    poller = _POLLERS.get(lid)
    if poller is None or poller.key != machine_key:
        if poller:
            poller.dead = True
        poller = _POLLERS[lid] = _Poller(machine_key)

    def collect(ctx, _p=poller, _lid=lid):
        _p.kick()
        d = dict(_p.data)
        if d.get("ssh"):
            hide, pin, mute = _prefs(_lid)
            d["caps"] = apply_prefs(_p.views, hide, pin, mute)
            d["alarms"] = alarms(_p.views, mute)
            d["sec"] = {} if "mod:sec" in mute else (_p.cap_data.get("sec") or {})
            d["caps_err"] = getattr(_p, "cap_err_live", [])
        return d

    def command(cmd, *_, _lid=lid):
        return lane_command(_lid, cmd)

    def stop(_p=poller, _lid=lid):
        _p.dead = True
        _POLLERS.pop(_lid, None)

    scope = "#" + lid
    return SimpleNamespace(
        LANE_ID=lid,
        TITLE=(title or m["label"] or machine_key).upper(),
        RENDER_FN="render_" + lid,
        COLLECT_KEYS=list(COLLECT_KEYS) + ["label", "host"],
        CONSUME_KEYS=[],
        NET_HOST=m["host"],
        SSH_USER=m["board_user"] or m["admin_user"],
        WOL_OK=bool(m["wol"]),
        WOL_MAC=m["mac"],
        LANE_TYPE=TYPE_ID,
        MACHINE=machine_key,
        BODY_HTML=f'<div id="{lid}"><div id="{lid}-body">&gt; waking up...</div></div>',
        CSS=lane_layout.css(scope) + _EXTRA_CSS.format(s=scope),
        RENDER_JS=RENDER_JS_SHARED
        + f"\nfunction render_{lid}(d){{ renderLinuxBox(d, '{lid}'); }}\n",
        collect=collect,
        command=command,
        stop=stop,
    )


def adopt(old_module):
    """Hot-reload: keep the running pollers (and their rate history)."""
    for lid, old in list(getattr(old_module, "_POLLERS", {}).items()):
        try:
            new = _Poller(old.key)
            new.data, new.prev, new.last = old.data, old.prev, old.last
            for k in ("info", "disc_at", "disc_stamp", "tick", "cap_prev",
                      "views", "cap_err", "cap_data"):
                setattr(new, k, getattr(old, k, getattr(new, k)))
            old.dead = True
            _POLLERS[lid] = new
        except Exception:
            pass
