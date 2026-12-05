"""FILES LANE — v2 tile board tenant: SFTP/local file explorer.
UI half only. All file work happens in files_engine.py (same dir), loaded
lazily through _engine() and hot-reloaded when its mtime changes, so the
board never needs a restart for engine edits.

Op contract (JS -> lane_cmd('files', JSON) -> engine.files_op(req) -> dict):
  boxes | list | mkdir | rename | count | delete | pick_upload | pick_folder
  upload | download | jobs | cancel        (every reply: {ok, msg?, ...})
Listings are pulled on demand, never per pulse; collect() only reports the
in-memory transfer job table (files_jobs) so progress rides the pulse.
"""
import importlib.util
import os

LANE_ID = "files"
TITLE = "FILES"
RENDER_FN = "render_files"
COLLECT_KEYS = ["files_jobs"]   # transfer progress rides the 2s pulse
                                # (polling lane_cmd would flood the console)
CONSUME_KEYS = []

_ENGINE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "files_engine.py")
_ENG = {"mod": None, "mtime": None}


def _engine():
    """files_engine.py as a module; cached, reloaded when its mtime moves."""
    # Cached in sys.modules (not just this module) so a hot-reload of THIS
    # lane file keeps the same engine and its running transfer jobs.
    import sys
    mt = os.path.getmtime(_ENGINE_FILE)
    mod = sys.modules.get("files_engine")
    if mod is None or getattr(mod, "_FX_MTIME", None) != mt:
        spec = importlib.util.spec_from_file_location("files_engine", _ENGINE_FILE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod._FX_MTIME = mt
        sys.modules["files_engine"] = mod
    _ENG["mod"], _ENG["mtime"] = mod, mt
    return mod


def collect(ctx=None):
    """Cheap: in-memory job table only. Locked board -> empty list."""
    try:
        r = _engine().files_op({"op": "jobs"})
        return {"files_jobs": r.get("jobs", []) if r.get("ok") else []}
    except Exception:
        return {"files_jobs": []}


def command(cmd, *_):
    import json
    try:
        req = json.loads(cmd)
    except Exception:
        return {"ok": False, "msg": "bad request"}
    if not isinstance(req, dict):
        return {"ok": False, "msg": "bad request"}
    try:
        eng = _engine()
    except FileNotFoundError:
        return {"ok": False, "msg": "files engine missing (files_engine.py)"}
    except Exception as e:
        return {"ok": False, "msg": f"files engine failed to load: {e!r}"[:240]}
    return eng.files_op(req)


CSS = """
/* files lane: SFTP explorer. Everything scoped under #lfiles. */
#lfiles { display:flex; flex-direction:column; height:100%; min-height:0; }
#lfiles .fx-tabs { display:flex; align-items:center; gap:4px; flex:0 0 auto;
  margin-bottom:4px; }
#lfiles .fx-tabs .dtab { padding:2px 8px; }
#lfiles .fx-ro { margin-left:auto; }
#lfiles .np-tag { display:inline-block; font-size:9px; letter-spacing:1px;
  padding:1px 6px; border-radius:1px; border:1px solid var(--border);
  color:var(--dim); }
#lfiles .np-tag.ro { color:var(--yellow); border-color:rgba(252,238,12,.5); }
#lfiles .fx-crumbs { flex:0 0 auto; font-size:10px; color:var(--dim);
  white-space:nowrap; overflow-x:auto; overflow-y:hidden; padding:1px 0 2px;
  scrollbar-width:thin; }
#lfiles .fx-crumbs::-webkit-scrollbar { height:4px; }
#lfiles .fx-crumbs a { color:var(--pink); cursor:pointer; text-decoration:none;
  letter-spacing:.5px; }
#lfiles .fx-crumbs a:hover { color:#fff; text-shadow:0 0 6px rgba(255,42,109,.7); }
#lfiles .fx-crumbs .sep { color:var(--dim); margin:0 3px; }
#lfiles .fx-pathrow { display:flex; gap:4px; flex:0 0 auto; margin:2px 0 4px; }
#lfiles input.fx-in { flex:1; min-width:0; background:rgba(255,0,60,.05);
  border:1px solid rgba(255,0,60,.25); border-radius:1px; color:var(--text);
  font-family:inherit; font-size:11px; padding:2px 6px; outline:none;
  caret-color:var(--red); }
#lfiles input.fx-in:focus { border-color:var(--red);
  box-shadow:0 0 8px rgba(255,0,60,.25); }
#lfiles .tile-ctrl.fx-bar { flex:0 0 auto; flex-wrap:wrap; justify-content:flex-start;
  gap:4px; margin:0 0 4px; padding:3px 6px; }
#lfiles .tile-ctrl button.pwb { padding:2px 7px; }
#lfiles .tile-ctrl button.pwb:disabled { opacity:.32; cursor:default;
  color:var(--dim); border-color:rgba(240,205,211,.35); box-shadow:none; }
#lfiles .fx-edit { flex:0 0 auto; display:flex; align-items:center; gap:4px;
  margin:0 0 4px; padding:3px 6px; border:1px solid var(--border);
  border-left:2px solid var(--pink); background:rgba(255,42,109,.06); }
#lfiles .fx-edit .lab { white-space:nowrap; max-width:40%; overflow:hidden;
  text-overflow:ellipsis; }
#lfiles .fx-list { flex:1 1 auto; min-height:110px; overflow:auto;
  border:1px solid rgba(255,0,60,.22); border-radius:2px;
  background:rgba(255,255,255,.02); user-select:none; outline:none; }
#lfiles .fx-row { display:grid; grid-template-columns:minmax(0,1fr) 72px 112px;
  gap:6px; padding:1px 6px; font-size:11px; line-height:16px; cursor:default;
  border-left:2px solid transparent; white-space:nowrap; }
#lfiles .fx-row > span { overflow:hidden; text-overflow:ellipsis; }
#lfiles .fx-row .sz, #lfiles .fx-row .mt { color:var(--dim); text-align:right;
  font-size:10px; }
#lfiles .fx-row.d .nm { color:var(--pink); }
#lfiles .fx-row .nm i { font-style:normal; color:var(--dim); }
#lfiles .fx-row:hover { background:rgba(255,42,109,.07); }
#lfiles .fx-row.sel { background:rgba(255,0,60,.16); border-left-color:var(--red); }
#lfiles .fx-row.sel .nm { color:#fff; text-shadow:0 0 6px rgba(255,42,109,.55); }
#lfiles .fx-row.sel .sz, #lfiles .fx-row.sel .mt { color:var(--text); }
#lfiles .fx-head { position:sticky; top:0; z-index:1; background:rgba(8,10,16,.92);
  border-bottom:1px solid rgba(255,0,60,.22); color:var(--red); font-size:9px;
  letter-spacing:1px; line-height:16px; }
#lfiles .fx-head:hover { background:rgba(8,10,16,.92); }
#lfiles .fx-head span { cursor:pointer; color:var(--red); font-size:9px; }
#lfiles .fx-head span:hover { text-shadow:0 0 6px var(--red); }
#lfiles .fx-note { color:var(--dim); font-size:10px; padding:4px 6px; }
#lfiles .fx-note i { width:4px; height:4px; border-radius:50%; background:var(--red);
  box-shadow:0 0 5px var(--red); display:inline-block; margin-left:4px;
  animation:v2think 1.2s infinite; }
#lfiles .fx-foot { flex:0 0 auto; display:flex; justify-content:space-between;
  color:var(--dim); font-size:9px; letter-spacing:1px; margin-top:2px; }
#lfiles .fx-jobs:empty { display:none; }
#lfiles .fx-jobs { flex:0 0 auto; margin-top:4px; max-height:110px; overflow-y:auto; }
#lfiles .fx-job { border:1px solid rgba(255,0,60,.22); border-radius:2px;
  background:rgba(255,255,255,.035); padding:3px 6px 4px; margin-bottom:3px; }
#lfiles .fx-job .jh { display:flex; align-items:center; gap:6px; font-size:10px; }
#lfiles .fx-job .jl { flex:1; min-width:0; overflow:hidden; text-overflow:ellipsis;
  white-space:nowrap; color:var(--text); }
#lfiles .fx-job .jk { color:var(--red); font-size:9px; letter-spacing:1px; }
#lfiles .fx-job .jb { color:var(--dim); font-size:9px; white-space:nowrap; }
#lfiles .fx-job .jm { color:var(--dim); font-size:9px; margin-top:2px;
  white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
#lfiles .fx-job.error .jm { color:#B44DFF; }
#lfiles .fx-job.done .jk { color:var(--pink); }
#lfiles .fx-job button.pwb { background:none; border:1px solid rgba(240,205,211,.35);
  color:var(--dim); font-family:inherit; font-size:9px; letter-spacing:1px;
  padding:0 6px; cursor:pointer; border-radius:1px; }
#lfiles .fx-job button.pwb:hover { color:#F0CDD3; border-color:#F0CDD3;
  box-shadow:0 0 6px rgba(240,205,211,.3); }
#lfiles .fx-job button.pwb.busy { color:var(--pink); border-color:var(--pink);
  animation:v2think 1.2s infinite; cursor:wait; }
#lfiles .fx-job .bar { margin-top:3px; }
#lfiles .fx-job.cancelled .bar i { background:var(--dim); box-shadow:none; }
#lfiles .np-msg { flex:0 0 auto; font-size:9px; margin-top:4px; color:var(--pink);
  word-break:break-all; }
#lfiles .np-msg.err { color:#B44DFF; }
#lfiles .np-msg:empty { display:none; }
"""

BODY_HTML = '<div id="lfiles"><div class="fx-note">&gt; files booting...</div></div>'

RENDER_JS = r"""
/* ==== FILES LANE: SFTP explorer. State lives in FX (survives drawCanvas
   re-creating the tile body and hot-reload re-eval); the DOM is a view. ==== */
const FX = window.__fxState || (window.__fxState = {
  inited: false, boxes: null, box: '', paths: {}, list: null, listSeq: 0,
  loading: false, sel: {}, anchor: -1, view: [], sort: { k: 'name', dir: 1 },
  busy: {}, arm: null, edit: null, msg: '', msgErr: false,
  jobs: [], jobMeta: {}, jobHide: {}, jobBusy: {}, jobTimer: 0, jobPolling: false,
  dest: ''
});
const FX_ROW_CAP = 2000;
function fxActive(j){ return j && (j.state === 'running' || j.state === 'queued'); }
const FX_ARM_MS = 6000;
const FX_COLL = (typeof Intl !== 'undefined' && Intl.Collator)
  ? new Intl.Collator(undefined, { numeric: true, sensitivity: 'base' }) : null;

function render_files(d){
  const root = document.getElementById('lfiles');
  if(!root) return;
  if(!FX.inited){ FX.inited = true; fxInit(); }
  if(root.getAttribute('data-fx') !== '1') fxPaint();   /* fresh mount after drawCanvas */
  if(FX.locked) fxUnlockCheck();
  const fj = d && d.files && d.files.files_jobs;
  if(Array.isArray(fj) && !FX.jobPolling){
    const sig = JSON.stringify(fj);
    if(sig !== FX.jobSig){ FX.jobSig = sig; fxJobsApply({ ok: true, jobs: fj }); }
  }
}

/* ---------- helpers ---------- */
function fxEsc(s){
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}
function fxSize(b){
  if(b == null || b === '' || isNaN(b)) return '';
  b = Number(b);
  if(b < 1024) return b + ' B';
  const u = ['KB', 'MB', 'GB', 'TB', 'PB'];
  let i = -1;
  do { b /= 1024; i++; } while(b >= 1024 && i < u.length - 1);
  return (b >= 100 ? Math.round(b) : b.toFixed(1)) + ' ' + u[i];
}
function fxNum(n){ return String(Math.round(Number(n) || 0)).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }
function fxTime(t){
  t = Number(t);
  if(!t) return '';
  const d = new Date(t * 1000);
  const p = function(x){ return (x < 10 ? '0' : '') + x; };
  return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
    + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
}
function fxRoot(){ return document.getElementById('lfiles'); }
function fxQ(sel){ const r = fxRoot(); return r ? r.querySelector(sel) : null; }
function fxBox(){
  return (FX.boxes || []).filter(function(b){ return b.id === FX.box; })[0] || null;
}
function fxIsKatana(){ return FX.box === 'katana'; }
function fxSelNames(){
  const out = [];
  for(const r of FX.view){ if(FX.sel[r.name]) out.push(r.name); }
  return out;
}
function fxSaveLocal(){
  try{
    localStorage.setItem('fx.paths', JSON.stringify(FX.paths));
    localStorage.setItem('fx.box', FX.box);
  }catch(_){}
}
function fxMsg(text, err, soft){
  /* soft = background notice (job done): never buries an error < 6s old */
  if(soft && FX.msgErr && FX.msg && Date.now() - (FX.msgAt || 0) < 6000) return;
  if(!soft || err) FX.msgAt = Date.now();
  FX.msg = String(text || ''); FX.msgErr = !!err;
  fxPaintMsg();
  if(err){ try{ blog('files: ' + FX.msg); }catch(_){} }
}
function fxPaintMsg(){
  const m = fxQ('.np-msg');
  if(m){
    m.className = 'np-msg' + (FX.msgErr ? ' err' : '');
    m.innerHTML = FX.msg ? '&gt; ' + fxEsc(FX.msg) : '';
  }
}
async function fxCall(req){
  let r;
  try{
    if(!window.pywebview || !window.pywebview.api || !window.pywebview.api.lane_cmd)
      throw new Error('board needs a restart to enable file commands');
    const raw = await window.pywebview.api.lane_cmd('files', JSON.stringify(req));
    r = typeof raw === 'string' ? JSON.parse(raw) : raw;
    if(!r || typeof r !== 'object') r = { ok: false, msg: 'empty reply' };
  }catch(e){ r = { ok: false, msg: String(e && e.message || e) }; }
  if(r.locked) FX.locked = true;
  return r;
}
/* hotfix: the lane boots behind the lock screen, so its first calls get
   "board is locked" and nothing ever asked again. Every pulse (render_files)
   checks: once the lock screen says unlocked, reload what failed. */
function fxUnlockCheck(){
  const open = (typeof LK === 'undefined') || LK.unlocked;
  if(!open || FX.busy.boxes || FX.loading) return;
  const now = Date.now();
  if(now - (FX.lockRetryAt || 0) < 3000) return;
  FX.lockRetryAt = now;
  FX.locked = false;                       /* a refusal sets it again */
  if(/board is locked/.test(FX.msg)){ FX.msg = ''; FX.msgErr = false; fxPaintMsg(); }
  if(FX.list && FX.list.failed){
    FX.list = null;
    const b = fxBox();
    if(FX.boxes){ fxGo(FX.paths[FX.box] != null ? FX.paths[FX.box] : ((b && b.home) || '')); }
    else fxLoadBoxes();
  } else fxRefresh();
  fxJobsKick(true);
}
function fxErr(r, what){ return (what ? what + ': ' : '') + (r.msg || 'failed'); }

/* ---------- arm (two-click confirm) ---------- */
function fxArm(key, label, fire){
  if(FX.arm && FX.arm.timer) clearTimeout(FX.arm.timer);
  const a = { key: key, label: label, fire: fire, timer: 0 };
  a.timer = setTimeout(function(){ if(FX.arm === a){ FX.arm = null; fxPaintBar(); fxPaintEdit(); } }, FX_ARM_MS);
  FX.arm = a;
  fxPaintBar(); fxPaintEdit();
}
function fxDisarm(){
  if(!FX.arm) return;
  clearTimeout(FX.arm.timer); FX.arm = null;
  fxPaintBar(); fxPaintEdit();
}
function fxArmed(key){ return FX.arm && FX.arm.key === key; }

/* ---------- boot / navigation ---------- */
async function fxInit(){
  try{
    const p = JSON.parse(localStorage.getItem('fx.paths') || '{}');
    if(p && typeof p === 'object') for(const k in p) if(FX.paths[k] == null) FX.paths[k] = p[k];
    if(!FX.box) FX.box = localStorage.getItem('fx.box') || '';
  }catch(_){}
  await fxLoadBoxes();
  fxJobsKick(true);
}
async function fxLoadBoxes(){
  if(FX.busy.boxes) return;
  FX.busy.boxes = true; fxPaint();
  const r = await fxCall({ op: 'boxes' });
  FX.busy.boxes = false;
  if(!r.ok || !Array.isArray(r.boxes) || !r.boxes.length){
    FX.boxes = null;
    fxMsg(fxErr(r, 'boxes'), true); fxPaint();
    return;
  }
  FX.boxes = r.boxes;
  if(!fxBox()) FX.box = r.boxes[0].id;
  fxPaint();
  fxGo(FX.paths[FX.box] != null ? FX.paths[FX.box] : (fxBox().home || ''));
}
function fxTab(id){
  if(id === FX.box && FX.list) return;
  fxDisarm(); FX.edit = null;
  FX.box = id; FX.list = null; FX.sel = {}; FX.anchor = -1; FX.view = [];
  fxSaveLocal(); fxPaint();
  const b = fxBox();
  fxGo(FX.paths[id] != null ? FX.paths[id] : ((b && b.home) || ''));
}
async function fxGo(path, keepSel){
  if(!FX.boxes) return;
  const box = FX.box;
  const seq = ++FX.listSeq;          /* latest navigation wins */
  FX.loading = true; fxPaintBar(); fxPaintList();
  const r = await fxCall({ op: 'list', box: box, path: path == null ? '' : String(path) });
  if(seq !== FX.listSeq || box !== FX.box) return;
  FX.loading = false;
  if(!r.ok){
    fxMsg(fxErr(r, 'list ' + (path || '/')), true);
    if(!FX.list || FX.list.box !== box){
      FX.list = { box: box, path: String(path || ''), parent: null, sep: '/', writable: false,
                  entries: [], failed: r.msg || 'failed' };
    }
    fxPaint();
    return;
  }
  const changed = !FX.list || FX.list.path !== r.path || FX.list.box !== box;
  FX.list = { box: box, path: r.path == null ? '' : String(r.path),
              parent: r.parent == null ? null : String(r.parent),
              sep: r.sep || '/', writable: !!r.writable,
              entries: Array.isArray(r.entries) ? r.entries : [] };
  FX.paths[box] = FX.list.path; fxSaveLocal();
  if(changed || !keepSel){ FX.sel = {}; FX.anchor = -1; if(changed){ fxDisarm(); FX.edit = null; } }
  fxSortView();
  /* drop selections whose names vanished */
  const live = {};
  for(const e of FX.view) live[e.name] = 1;
  for(const k in FX.sel) if(!live[k]) delete FX.sel[k];
  fxPaint();
  if(changed){ const l = fxQ('.fx-list'); if(l) l.scrollTop = 0; }
}
function fxRefresh(){ if(FX.list) fxGo(FX.list.path, true); else if(!FX.boxes) fxLoadBoxes(); else fxGo(FX.paths[FX.box] || ''); }
function fxUp(){ if(FX.list && FX.list.parent != null) fxGo(FX.list.parent); }
function fxChild(e){
  if(e.path) return String(e.path);
  const L = FX.list, sep = L.sep || '/';
  if(L.path === ''){                                   /* katana drive list */
    if(sep === '\\') return /[\\/]$/.test(e.name) ? e.name : e.name + '\\';
    return sep + e.name;
  }
  return L.path + (L.path.slice(-1) === sep ? '' : sep) + e.name;
}
function fxPathKey(ev){
  if(ev.key === 'Enter'){ ev.preventDefault(); fxGo(ev.target.value.trim()); }
  else if(ev.key === 'Escape'){ ev.target.value = FX.list ? FX.list.path : ''; ev.target.blur(); }
}
function fxCrumbGo(i){
  const c = fxCrumbs()[i];
  if(c) fxGo(c.path);
}
function fxCrumbs(){
  const L = FX.list;
  if(!L) return [];
  const sep = L.sep || '/', p = L.path;
  const out = [];
  if(sep === '\\'){
    out.push({ label: 'PC', path: '' });
    if(!p) return out;
    const parts = p.split(/[\\/]+/).filter(Boolean);
    let acc = '';
    parts.forEach(function(s, i){
      acc = i === 0 ? s + '\\' : acc + (acc.slice(-1) === '\\' ? '' : '\\') + s;
      out.push({ label: s, path: acc });
    });
    return out;
  }
  out.push({ label: '/', path: '/' });
  const parts = p.split('/').filter(Boolean);
  let acc = '';
  for(const s of parts){ acc += '/' + s; out.push({ label: s, path: acc }); }
  return out;
}

/* ---------- sort / select ---------- */
function fxSortView(){
  const L = FX.list;
  const arr = L ? L.entries.slice() : [];
  const k = FX.sort.k, dir = FX.sort.dir;
  const nm = FX_COLL ? FX_COLL.compare : function(a, b){ return a < b ? -1 : a > b ? 1 : 0; };
  arr.sort(function(a, b){
    if(!!a.dir !== !!b.dir) return a.dir ? -1 : 1;    /* dirs first, always */
    let c = 0;
    if(k === 'size') c = (Number(a.size) || 0) - (Number(b.size) || 0);
    else if(k === 'mtime') c = (Number(a.mtime) || 0) - (Number(b.mtime) || 0);
    if(c !== 0) return c * dir;
    c = nm(String(a.name), String(b.name));
    return k === 'name' ? c * dir : c;              /* ties: name A-Z */
  });
  FX.view = arr;
}
function fxSortBy(k){
  if(FX.sort.k === k) FX.sort.dir = -FX.sort.dir;
  else FX.sort = { k: k, dir: k === 'name' ? 1 : -1 };
  fxSortView(); FX.anchor = -1; fxPaintList();
}
function fxRowClick(ev, i){
  const e = FX.view[i];
  if(!e) return;
  const ctrl = ev.ctrlKey || ev.metaKey;
  if(ev.shiftKey && FX.anchor >= 0){
    if(!ctrl) FX.sel = {};
    const a = Math.min(FX.anchor, i), b = Math.max(FX.anchor, i);
    for(let j = a; j <= b; j++) if(FX.view[j]) FX.sel[FX.view[j].name] = 1;
  } else if(ctrl){
    if(FX.sel[e.name]) delete FX.sel[e.name]; else FX.sel[e.name] = 1;
    FX.anchor = i;
  } else {
    FX.sel = {}; FX.sel[e.name] = 1; FX.anchor = i;
  }
  fxSelChanged();
}
function fxRowDbl(i){
  const e = FX.view[i];
  if(e && e.dir) fxGo(fxChild(e));
}
function fxListClick(ev){
  if(ev.target && ev.target.classList && ev.target.classList.contains('fx-list')){
    if(Object.keys(FX.sel).length){ FX.sel = {}; FX.anchor = -1; fxSelChanged(); }
  }
}
function fxListKey(ev){
  if((ev.ctrlKey || ev.metaKey) && (ev.key === 'a' || ev.key === 'A')){
    ev.preventDefault();
    FX.sel = {};
    for(const e of FX.view.slice(0, FX_ROW_CAP)) FX.sel[e.name] = 1;
    fxSelChanged();
  } else if(ev.key === 'Backspace'){ ev.preventDefault(); fxUp(); }
  else if(ev.key === 'Enter'){
    const n = fxSelNames();
    if(n.length === 1){ const i = FX.view.findIndex(function(e){ return e.name === n[0]; }); fxRowDbl(i); }
  } else if(ev.key === 'F5'){ ev.preventDefault(); fxRefresh(); }
}
function fxSelChanged(){
  if(FX.arm && FX.arm.key !== 'editok') fxDisarm();
  const rows = fxRoot() ? fxRoot().querySelectorAll('.fx-row[data-i]') : [];
  for(const r of rows){
    const e = FX.view[+r.getAttribute('data-i')];
    r.classList.toggle('sel', !!(e && FX.sel[e.name]));
  }
  fxPaintBar(); fxPaintFoot();
}

/* ---------- inline edit: NEW FOLDER / RENAME ---------- */
function fxNewFolder(){
  if(!FX.list || !FX.list.writable) return;
  fxDisarm();
  FX.edit = { mode: 'mkdir', old: '', value: '' };
  fxPaintEdit(); fxPaintBar();
}
function fxRenameStart(){
  const n = fxSelNames();
  if(!FX.list || !FX.list.writable || n.length !== 1) return;
  fxDisarm();
  FX.edit = { mode: 'rename', old: n[0], value: n[0] };
  fxPaintEdit(); fxPaintBar();
}
function fxEditCancel(){
  if(fxArmed('editok')) fxDisarm();
  FX.edit = null; fxPaintEdit(); fxPaintBar();
}
function fxEditInput(ev){
  if(!FX.edit) return;
  FX.edit.value = ev.target.value;
  if(fxArmed('editok')) fxDisarm();
}
function fxEditKey(ev){
  if(ev.key === 'Enter'){ ev.preventDefault(); fxEditOk(); }
  else if(ev.key === 'Escape'){ ev.preventDefault(); fxEditCancel(); }
}
async function fxEditOk(){
  const E = FX.edit;
  if(!E || FX.busy.edit) return;
  if(fxArmed('editok')){ const a = FX.arm; FX.arm = null; clearTimeout(a.timer); return a.fire(); }
  const name = String(E.value || '').trim();
  if(!name){ fxMsg('name is empty', true); return; }
  if(/[\\/]/.test(name)){ fxMsg('name cannot contain / or \\', true); return; }
  if(E.mode === 'rename' && name === E.old){ fxEditCancel(); return; }
  return fxEditSend(name, false);
}
async function fxEditSend(name, overwrite){
  const E = FX.edit;
  if(!E || !FX.list) return;
  const box = FX.box, path = FX.list.path;
  FX.busy.edit = true; fxPaintEdit();
  const req = E.mode === 'mkdir'
    ? { op: 'mkdir', box: box, path: path, name: name }
    : { op: 'rename', box: box, path: path, old: E.old, new: name };
  if(overwrite) req.overwrite = true;
  const r = await fxCall(req);
  FX.busy.edit = false;
  if(!r.ok && r.exists && E.mode === 'rename' && !overwrite){
    fxMsg('"' + name + '" already exists here. OVERWRITE 1? to replace it', true);
    fxArm('editok', 'OVERWRITE 1?', function(){ return fxEditSend(name, true); });
    return;
  }
  if(!r.ok){ fxMsg(fxErr(r, E.mode === 'mkdir' ? 'new folder' : 'rename'), true); fxPaintEdit(); return; }
  fxMsg(r.msg || (E.mode === 'mkdir' ? 'created ' + name : 'renamed ' + E.old + ' -> ' + name), false);
  FX.edit = null;
  FX.sel = {}; FX.sel[name] = 1;
  fxPaintEdit();
  if(box === FX.box) fxGo(path, true);
}

/* ---------- delete (count, then arm, then fire) ---------- */
async function fxDelete(){
  if(!FX.list || !FX.list.writable) return;
  if(fxArmed('delete')){ const a = FX.arm; FX.arm = null; clearTimeout(a.timer); return a.fire(); }
  if(FX.busy.delete) return;
  const names = fxSelNames();
  if(!names.length) return;
  const box = FX.box, path = FX.list.path;
  FX.busy.delete = true; fxPaintBar();
  const r = await fxCall({ op: 'count', box: box, path: path, names: names });
  FX.busy.delete = false;
  if(box !== FX.box || !FX.list || FX.list.path !== path){ fxPaintBar(); return; }
  let tail;
  if(r.ok){
    tail = ' (' + fxNum(r.files) + (r.capped ? '+' : '') + ' file' + (r.files == 1 && !r.capped ? '' : 's')
      + (r.dirs ? ', ' + fxNum(r.dirs) + (r.capped ? '+' : '') + ' dir' + (r.dirs == 1 ? '' : 's') : '')
      + ', ' + (r.capped ? '>' : '') + (fxSize(r.bytes) || '0 B') + ')';
  } else {
    tail = ' (size unknown)';
    fxMsg(fxErr(r, 'count'), true);
  }
  const lab = 'SURE? DELETE ' + names.length + ' ITEM' + (names.length === 1 ? '' : 'S') + tail;
  fxArm('delete', lab, function(){ return fxDeleteFire(box, path, names); });
}
async function fxDeleteFire(box, path, names){
  FX.busy.delete = true; fxPaintBar();
  const r = await fxCall({ op: 'delete', box: box, path: path, names: names });
  FX.busy.delete = false;
  if(!r.ok) fxMsg(fxErr(r, 'delete'), true);
  else fxMsg(r.msg || ('deleted ' + names.length + ' item' + (names.length === 1 ? '' : 's')), false);
  fxPaintBar();
  if(box === FX.box && FX.list && FX.list.path === path){ FX.sel = {}; fxGo(path, true); }
}

/* ---------- transfers ---------- */
async function fxUpload(){
  if(fxArmed('upload')){ const a = FX.arm; FX.arm = null; clearTimeout(a.timer); return a.fire(); }
  if(FX.busy.upload || !FX.list || !FX.list.writable || fxIsKatana()) return;
  const box = FX.box, path = FX.list.path;
  FX.busy.upload = true; fxPaintBar();
  const p = await fxCall({ op: 'pick_upload' });
  if(!p.ok || !Array.isArray(p.files) || !p.files.length){
    FX.busy.upload = false; fxPaintBar();
    if(p.cancelled || (p.ok && (!p.files || !p.files.length))) fxMsg('upload cancelled', false);
    else fxMsg(fxErr(p, 'pick files'), true);
    return;
  }
  return fxUploadSend(box, path, p.files, false);
}
async function fxUploadSend(box, path, files, overwrite){
  FX.busy.upload = true; fxPaintBar();
  const req = { op: 'upload', box: box, path: path, files: files };
  if(overwrite) req.overwrite = true;
  const r = await fxCall(req);
  FX.busy.upload = false;
  if(!r.ok && Array.isArray(r.conflicts) && r.conflicts.length && !overwrite){
    fxMsg('already there: ' + r.conflicts.slice(0, 5).join(', ')
      + (r.conflicts.length > 5 ? ' +' + (r.conflicts.length - 5) + ' more' : ''), true);
    fxArm('upload', 'OVERWRITE ' + r.conflicts.length + '?',
          function(){ return fxUploadSend(box, path, files, true); });
    return;
  }
  fxPaintBar();
  if(!r.ok){ fxMsg(fxErr(r, 'upload'), true); return; }
  fxJobStarted(r.job, 'upload', box, path);
  fxMsg(r.msg || ('uploading ' + files.length + ' item' + (files.length === 1 ? '' : 's')), false);
}
async function fxDownload(ev){
  if(fxArmed('download')){ const a = FX.arm; FX.arm = null; clearTimeout(a.timer); return a.fire(); }
  if(FX.busy.download || !FX.list || fxIsKatana()) return;
  const names = fxSelNames();
  if(!names.length) return;
  const box = FX.box, path = FX.list.path;
  FX.busy.download = true; fxPaintBar();
  if(ev && ev.shiftKey){                         /* shift-click: choose destination */
    const f = await fxCall({ op: 'pick_folder' });
    if(!f.ok || !f.folder){
      FX.busy.download = false; fxPaintBar();
      if(f.cancelled || f.ok) fxMsg('download cancelled', false);
      else fxMsg(fxErr(f, 'pick folder'), true);
      return;
    }
    FX.dest = f.folder;
  }
  return fxDownloadSend(box, path, names, FX.dest, false);
}
async function fxDownloadSend(box, path, names, dest, overwrite){
  FX.busy.download = true; fxPaintBar();
  const req = { op: 'download', box: box, path: path, names: names };
  if(dest) req.dest = dest;
  if(overwrite) req.overwrite = true;
  const r = await fxCall(req);
  FX.busy.download = false;
  if(!r.ok && Array.isArray(r.conflicts) && r.conflicts.length && !overwrite){
    fxMsg('already in ' + (dest || 'downloads') + ': ' + r.conflicts.slice(0, 5).join(', ')
      + (r.conflicts.length > 5 ? ' +' + (r.conflicts.length - 5) + ' more' : ''), true);
    fxArm('download', 'OVERWRITE ' + r.conflicts.length + '?',
          function(){ return fxDownloadSend(box, path, names, dest, true); });
    return;
  }
  fxPaintBar();
  if(!r.ok){ fxMsg(fxErr(r, 'download'), true); return; }
  if(r.dest) FX.dest = r.dest;
  fxJobStarted(r.job, 'download', box, path);
  fxMsg(r.msg || ('downloading ' + names.length + ' item' + (names.length === 1 ? '' : 's')
    + (r.dest ? ' -> ' + r.dest : '')), false);
}
function fxJobStarted(id, kind, box, path){
  if(id != null) FX.jobMeta[id] = { kind: kind, box: box, path: path };
  fxJobsKick(true);
}
function fxJobsKick(now){
  if(FX.jobTimer) return;
  FX.jobTimer = setTimeout(fxJobsPoll, now ? 50 : 700);   /* one-shot; the pulse carries progress after that */
}
async function fxJobsPoll(){
  FX.jobTimer = 0;
  if(FX.jobPolling) return;
  FX.jobPolling = true;
  const r = await fxCall({ op: 'jobs' });
  FX.jobPolling = false;
  if(!r.ok){ fxMsg(fxErr(r, 'transfers'), true); return; }
  fxJobsApply(r);
}
function fxJobsApply(r){
  const prev = {};
  for(const j of FX.jobs) prev[j.id] = j.state;
  FX.jobs = Array.isArray(r.jobs) ? r.jobs : [];
  let refresh = false;
  for(const j of FX.jobs){
    const was = prev[j.id];
    if(fxActive(j) || was === j.state || was === undefined && FX.jobMeta[j.id] === undefined) continue;
    const m = FX.jobMeta[j.id] || { kind: j.kind, box: j.box, path: j.kind === 'upload' && j.dest ? j.dest : null };
    if(j.state === 'error') fxMsg((j.kind || 'transfer') + ' failed: ' + (j.msg || j.label || ''), true);
    else if(j.state === 'done') fxMsg((j.kind || 'transfer') + ' done: ' + (j.label || ''), false, true);
    if(m.kind === 'upload' && FX.list && m.box === FX.box
       && (m.path == null || m.path === FX.list.path)) refresh = true;
  }
  fxPaintJobs();
  if(refresh) fxGo(FX.list.path, true);
}
async function fxCancel(id){
  if(FX.jobBusy[id]) return;
  FX.jobBusy[id] = true; fxPaintJobs();
  const r = await fxCall({ op: 'cancel', job: id });
  delete FX.jobBusy[id];
  if(!r.ok) fxMsg(fxErr(r, 'cancel'), true);
  else fxMsg(r.msg || 'cancel requested', false);
  fxPaintJobs();
  fxJobsKick(true);
}
function fxJobsClear(){
  for(const j of FX.jobs) if(!fxActive(j)) FX.jobHide[j.id] = 1;
  fxPaintJobs();
}

/* ---------- paint ---------- */
function fxPaint(){
  const root = fxRoot();
  if(!root) return;
  root.setAttribute('data-fx', '1');
  root.innerHTML = '<div class="fx-tabs"></div>'
    + '<div class="fx-crumbs"></div>'
    + '<div class="fx-pathrow"><input class="fx-in fx-path" spellcheck="false"'
    + ' placeholder="path, Enter to go" onkeydown="fxPathKey(event)"></div>'
    + '<div class="tile-ctrl fx-bar"></div>'
    + '<div class="fx-editwrap"></div>'
    + '<div class="fx-list" tabindex="0" onclick="fxListClick(event)" onkeydown="fxListKey(event)"></div>'
    + '<div class="fx-foot"></div>'
    + '<div class="fx-jobs"></div>'
    + '<div class="np-msg"></div>';
  fxPaintTabs(); fxPaintPath(); fxPaintBar(); fxPaintEdit(); fxPaintList(); fxPaintJobs();
  fxPaintMsg();
}
function fxPaintTabs(){
  const el = fxQ('.fx-tabs');
  if(!el) return;
  let h = '';
  if(!FX.boxes){
    h = FX.busy.boxes ? '<span class="fx-note">&gt; linking<i></i></span>'
      : '<button class="dtab" onclick="fxLoadBoxes()">RETRY</button>';
  } else {
    for(const b of FX.boxes){
      h += '<button class="dtab' + (b.id === FX.box ? ' on' : '') + '" onclick="fxTab(&quot;'
        + fxEsc(b.id) + '&quot;)">' + fxEsc(String(b.label || b.id).toUpperCase()) + '</button>';
    }
  }
  if(FX.list && FX.list.box === FX.box && !FX.list.failed && !FX.list.writable)
    h += '<span class="np-tag ro fx-ro" title="no write access here">READ-ONLY</span>';
  el.innerHTML = h;
}
function fxPaintPath(){
  const c = fxQ('.fx-crumbs'), inp = fxQ('.fx-path');
  if(c){
    const cr = fxCrumbs();
    c.innerHTML = cr.length ? cr.map(function(x, i){
      return (i > 1 || (i === 1 && cr[0].label !== '/') ? '<span class="sep">' + fxEsc(FX.list.sep === '\\' ? '\\' : '/') + '</span>' : '')
        + '<a onclick="fxCrumbGo(' + i + ')" title="' + fxEsc(x.path || 'drives') + '">' + fxEsc(x.label) + '</a>';
    }).join('') : '&nbsp;';
    c.scrollLeft = c.scrollWidth;
  }
  if(inp && document.activeElement !== inp) inp.value = FX.list ? FX.list.path : '';
}
function fxBtn(key, label, fn, enabled, title){
  const busy = !!FX.busy[key], armed = fxArmed(key);
  const cls = busy ? 'busy ' : (armed ? 'confirm ' : '');
  const txt = busy ? label + '...' : (armed ? FX.arm.label : label);
  return '<button class="pwb ' + cls + '" data-k="' + key + '"'
    + ((enabled || armed) && !busy ? '' : (busy ? '' : ' disabled'))
    + (title ? ' title="' + fxEsc(title) + '"' : '')
    + ' onclick="' + fn + '">' + fxEsc(txt) + '</button>';
}
function fxPaintBar(){
  fxPaintTabs();
  const el = fxQ('.fx-bar');
  if(!el) return;
  const L = FX.list && FX.list.box === FX.box ? FX.list : null;
  const w = !!(L && L.writable && !L.failed);
  const n = fxSelNames().length;
  const kat = fxIsKatana();
  let h = fxBtn('up', 'UP', 'fxUp()', !!(L && L.parent != null))
    + fxBtn('list', 'REFRESH', 'fxRefresh()', !!FX.boxes || !FX.busy.boxes);
  h += fxBtn('mkdir', 'NEW FOLDER', 'fxNewFolder()', w && L.path !== '' && !FX.edit);
  if(!kat){
    h += fxBtn('upload', 'UPLOAD', 'fxUpload()', w)
      + fxBtn('download', 'DOWNLOAD', 'fxDownload(event)', !!L && n > 0,
              'shift-click to choose the destination folder' + (FX.dest ? ' (now: ' + FX.dest + ')' : ''));
  }
  h += fxBtn('rename', 'RENAME', 'fxRenameStart()', w && n === 1 && !FX.edit)
    + fxBtn('delete', 'DELETE', 'fxDelete()', w && n > 0);
  el.innerHTML = h;
  const rb = el.querySelector('[data-k="list"]');
  if(rb && FX.loading){ rb.className = 'pwb busy'; rb.textContent = 'LOADING...'; }
}
function fxPaintEdit(){
  const el = fxQ('.fx-editwrap');
  if(!el) return;
  const E = FX.edit;
  if(!E){ el.innerHTML = ''; return; }
  const had = el.querySelector('input');
  const lab = E.mode === 'mkdir' ? 'NEW FOLDER' : 'RENAME ' + E.old;
  const armed = fxArmed('editok'), busy = !!FX.busy.edit;
  const okTxt = busy ? 'WORKING...' : (armed ? FX.arm.label : 'OK');
  const okCls = busy ? 'busy ' : (armed ? 'confirm ' : '');
  const btns = '<button class="pwb ' + okCls + '" onclick="fxEditOk()">' + fxEsc(okTxt) + '</button>'
    + '<button class="pwb" onclick="fxEditCancel()">CANCEL</button>';
  if(had){                                    /* keep focus + caret: only swap the buttons */
    const bw = el.querySelector('.fx-eb');
    if(bw) bw.innerHTML = btns;
    return;
  }
  el.innerHTML = '<div class="fx-edit tile-ctrl"><span class="lab" title="' + fxEsc(lab) + '">' + fxEsc(lab) + '</span>'
    + '<input class="fx-in" spellcheck="false" oninput="fxEditInput(event)" onkeydown="fxEditKey(event)">'
    + '<span class="fx-eb" style="display:flex;gap:4px">' + btns + '</span></div>';
  const inp = el.querySelector('input');
  inp.value = E.value;
  setTimeout(function(){
    try{
      inp.focus();
      const dot = E.mode === 'rename' ? E.value.lastIndexOf('.') : -1;
      if(E.mode === 'rename') inp.setSelectionRange(0, dot > 0 ? dot : E.value.length);
    }catch(_){}
  }, 0);
}
function fxPaintList(){
  const el = fxQ('.fx-list');
  if(!el) return;
  fxPaintPath();
  const L = FX.list && FX.list.box === FX.box ? FX.list : null;
  const arrow = function(k){ return FX.sort.k === k ? (FX.sort.dir > 0 ? ' ▲' : ' ▼') : ''; };
  let h = '<div class="fx-row fx-head"><span onclick="fxSortBy(&quot;name&quot;)">NAME' + arrow('name') + '</span>'
    + '<span class="sz" onclick="fxSortBy(&quot;size&quot;)">SIZE' + arrow('size') + '</span>'
    + '<span class="mt" onclick="fxSortBy(&quot;mtime&quot;)">MODIFIED' + arrow('mtime') + '</span></div>';
  if(!L){
    h += '<div class="fx-note">&gt; ' + (FX.boxes ? 'listing' : (FX.busy.boxes ? 'linking' : 'no boxes')) + '<i></i></div>';
  } else if(L.failed){
    h += '<div class="fx-note">&gt; ' + fxEsc(L.failed) + '</div>';
  } else if(!FX.view.length){
    h += '<div class="fx-note">&gt; empty' + (FX.loading ? '<i></i>' : '') + '</div>';
  } else {
    const parts = [];
    const n = Math.min(FX.view.length, FX_ROW_CAP);
    for(let i = 0; i < n; i++){
      const e = FX.view[i];
      parts.push('<div class="fx-row' + (e.dir ? ' d' : '') + (FX.sel[e.name] ? ' sel' : '')
        + '" data-i="' + i + '" onclick="fxRowClick(event,' + i + ')" ondblclick="fxRowDbl(' + i + ')">'
        + '<span class="nm" title="' + fxEsc(e.name) + '">' + fxEsc(e.name)
        + (e.dir ? '<i>/</i>' : '') + (e.link ? '<i> ⇢</i>' : '') + '</span>'
        + '<span class="sz">' + (e.dir ? '' : fxSize(e.size)) + '</span>'
        + '<span class="mt">' + fxTime(e.mtime) + '</span></div>');
    }
    h += parts.join('');
    if(FX.view.length > n)
      h += '<div class="fx-note">&gt; ' + fxNum(FX.view.length - n) + ' more not shown (type a path to narrow)</div>';
  }
  el.innerHTML = h;
  fxPaintFoot();
}
function fxPaintFoot(){
  const el = fxQ('.fx-foot');
  if(!el) return;
  const L = FX.list && FX.list.box === FX.box ? FX.list : null;
  if(!L || L.failed){ el.innerHTML = ''; return; }
  let nd = 0, nf = 0, sb = 0, ns = 0;
  for(const e of FX.view){
    if(e.dir) nd++; else nf++;
    if(FX.sel[e.name]){ ns++; if(!e.dir) sb += Number(e.size) || 0; }
  }
  el.innerHTML = '<span>' + fxNum(nd) + ' DIRS · ' + fxNum(nf) + ' FILES</span>'
    + '<span>' + (ns ? fxNum(ns) + ' SELECTED' + (sb ? ' · ' + fxSize(sb) : '') : '') + '</span>';
}
function fxPaintJobs(){
  const el = fxQ('.fx-jobs');
  if(!el) return;
  const show = FX.jobs.filter(function(j){ return !FX.jobHide[j.id]; }).slice(-8).reverse();   /* newest on top */
  if(!show.length){ el.innerHTML = ''; return; }
  let h = '<div class="grp" style="margin:2px 0 3px;display:flex;justify-content:space-between">'
    + '<span>TRANSFERS</span>'
    + (show.some(function(j){ return !fxActive(j); })
       ? '<a style="cursor:pointer;color:var(--dim)" onclick="fxJobsClear()">CLEAR</a>' : '')
    + '</div>';
  for(const j of show){
    const tot = Number(j.total_bytes) || 0, done = Number(j.done_bytes) || 0;
    const pct = tot > 0 ? Math.max(0, Math.min(100, done * 100 / tot)) : (j.state === 'done' ? 100 : 0);
    const st = String(j.state || '');
    const kind = (j.kind === 'upload' ? 'UP' : 'DOWN') + ' ' + String(j.box || '').toUpperCase();
    h += '<div class="fx-job ' + fxEsc(st) + '"><div class="jh">'
      + '<span class="jk">' + fxEsc(kind) + '</span>'
      + '<span class="jl" title="' + fxEsc(j.label) + '">' + fxEsc(j.label || '') + '</span>'
      + '<span class="jb">' + fxSize(done) + (tot ? ' / ' + fxSize(tot) + ' · ' + Math.floor(pct) + '%' : '') + '</span>'
      + (fxActive(j)
         ? (st === 'queued' ? '<span class="jk">QUEUED</span>' : '') + '<button class="pwb' + (FX.jobBusy[j.id] ? ' busy' : '') + '" onclick="fxCancel(' + fxEsc(JSON.stringify(j.id)) + ')">'
           + (FX.jobBusy[j.id] ? 'CANCEL...' : 'CANCEL') + '</button>'
         : '<span class="jk">' + fxEsc(st.toUpperCase()) + '</span>')
      + '</div><div class="bar' + (st === 'error' ? ' hot' : '') + '"><i style="width:' + pct.toFixed(1) + '%"></i></div>'
      + (j.msg && !fxActive(j) ? '<div class="jm" title="' + fxEsc(j.msg) + '">' + fxEsc(j.msg) + '</div>' : '')
      + '</div>';
  }
  el.innerHTML = h;
}
"""
