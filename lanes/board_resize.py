"""BOARD RESIZE - drag-to-resize for the v2 tile board (not a lane).

Three things resize, all with the same "grip" look the dock already uses:
  * TILES  - corner grip (bottom-right of each tile). Drag to set the tile's
             size in grid cells: w columns x h rows. Ghost outline while
             dragging, commit on mouseup (same doctrine as the window
             edge-resize). Double-click the grip = that tile back to 1x1.
  * RAIL   - vertical grip on the LUMO rail's left edge. Drag to set its
             width; double-click = default (300px).
  * DOCK   - unchanged: term_dock.py's #dock-grip owns the height and saves
             it in term_prefs.json. xterm refits through term_dock's own
             ResizeObserver on #td-host, which also catches rail/tile moves.

Persistence: %APPDATA%\\Argus\\state\\board_sizes.json
    {"tiles": {lane_id: {"w": cols, "h": rows}}, "rail": px}
(an old bare-int entry is read as a width). pywebview runs private: no
localStorage. The header gets a RESET SIZES button (two-click confirm, like
the power buttons) that clears tile sizes, rail width AND the dock height.

PACKING (brPack) - the board never shows holes. JS places every tile
explicitly (grid-column / grid-row):
  1. column count = what fits the width (BR_MIN_COL each), but never more
     than the tiles need (4 tiles at 1 column = 4 wide columns, the leftover
     width goes to the tiles - like grid auto-fit);
  2. first-fit placement in board order (like grid-auto-flow:dense: a small
     tile may backfill a hole left by a big one);
  3. hole filling: every tile grows right/down/left/up into free cells until
     nothing changes, so a row stretches to its tallest neighbour and the
     last row fills the width.
Stored sizes are what you ASKED for; the grown/clamped size is display-only,
so a narrow window never rewrites your layout.

Composer wiring (all of it):
    import board_resize
    class HostApi(..., board_resize.ResizeApi)    # gated by lock_screen
    compose():          + "<style>" + board_resize.CSS + "</style>"
    build_static_js():  + board_resize.JS          (self-inits on pywebviewready)
"""
import json
import re
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
import argus_config as _cfg
SIZES_FILE = _cfg.STATE_DIR / "board_sizes.json"
_LOCK = threading.Lock()
_ID_RE = re.compile(r"^[A-Za-z0-9_\-]{1,40}$")
MAX_SPAN = 12
MAX_ROWS = 6                 # keep in step with BR_MAX_H in the JS
RAIL_MIN, RAIL_MAX = 200, 2400


def _read():
    try:
        return json.loads(SIZES_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _clean(raw):
    """Validate whatever the page sent. Garbage is dropped, never stored."""
    out = {"tiles": {}, "rail": 0}
    if not isinstance(raw, dict):
        return out
    def _int(v, hi):
        if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= hi:
            return v
        return 1

    tiles = raw.get("tiles")
    if isinstance(tiles, dict):
        for k, v in tiles.items():
            if not (isinstance(k, str) and _ID_RE.match(k)):
                continue
            if isinstance(v, dict):
                w, h = _int(v.get("w"), MAX_SPAN), _int(v.get("h"), MAX_ROWS)
            else:                            # legacy: bare int = width
                w, h = _int(v, MAX_SPAN), 1
            if w > 1 or h > 1:               # 1x1 = default, not stored
                out["tiles"][k] = {"w": w, "h": h}
    rail = raw.get("rail")
    if isinstance(rail, (int, float)) and not isinstance(rail, bool) \
            and RAIL_MIN <= rail <= RAIL_MAX:
        out["rail"] = int(rail)
    return out


class ResizeApi:
    """Mixed into HostApi. Not in lock_screen.OPEN, so both refuse while
    the board is locked; the page retries the load until unlocked."""

    def board_sizes(self):
        with _LOCK:
            return json.dumps({"ok": True, **_clean(_read())})

    def save_board_sizes(self, sizes_json):
        try:
            data = _clean(json.loads(sizes_json))
        except Exception:
            return json.dumps({"ok": False, "err": "bad json"})
        with _LOCK:
            tmp = SIZES_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(SIZES_FILE)
        return json.dumps({"ok": True})


CSS = r"""
/* ==== BOARD RESIZE (board_resize.py) - grips match #dock-grip ==== */
.tile { position:relative; }
.tile-rz { position:absolute; right:0; bottom:0; width:14px; height:14px;
  cursor:nwse-resize; z-index:5; opacity:.45;
  background:linear-gradient(135deg, transparent 0 55%, rgba(255,0,60,.55) 55% 62%,
    transparent 62% 72%, rgba(255,0,60,.55) 72% 79%, transparent 79%); }
.tile-rz:hover, .tile-rz.drag { opacity:1;
  filter:drop-shadow(0 0 4px rgba(255,0,60,.8)); }
#rail-grip { flex:0 0 5px; cursor:ew-resize; margin:8px 1px 8px 0; }
#rail-grip:hover, #rail-grip.drag { background:linear-gradient(90deg, transparent 1px,
  rgba(255,0,60,.55) 2px, rgba(255,0,60,.55) 3px, transparent 4px); }
#br-ghost { position:fixed; z-index:400; pointer-events:none;
  border:1px dashed var(--red); background:rgba(255,0,60,.06);
  box-shadow:0 0 14px rgba(255,0,60,.3) inset; }
#br-ghost b { position:absolute; right:6px; bottom:4px; color:var(--red);
  font-size:10px; letter-spacing:1px; text-shadow:0 0 6px var(--red); }
body.br-drag, body.br-drag * { user-select:none !important; cursor:ew-resize !important; }
body.br-drag.br-xy, body.br-drag.br-xy * { cursor:nwse-resize !important; }
/* BOTTOM LINE-UP: tile bodies are flex columns, so the footer parts sit on
   the tile floor and every tile ends on the same line (no up/down wave):
   the power row (HALT/REBOOT) and a lane's net graph get margin-top:auto.
   FILES keeps its own layout. Content taller than the tile still scrolls.
   A lane body with INLINE children (status chips, MARKET's FEED/AGE tags)
   is left a normal block: as flex items those spans each became a
   full-width row (seen live 2026-12-05 02:28). Those lanes still get the
   power row on the floor, just not the graph. */
.tile-body { display:flex; flex-direction:column; }
.tile-body > * { flex:0 0 auto; }
.tile-body > .tile-ctrl { margin-top:auto; }
.tile-body > div:first-child:not(#lfiles) { flex:1 0 auto; display:flex; flex-direction:column; }
.tile-body > div:first-child:not(#lfiles) > div:only-child:not(:has(> span, > a, > b, > i, > em, > strong, > small, > button, > label, > img, > code)) {
  flex:1 0 auto; display:flex; flex-direction:column; }
.tile-body > div:first-child:not(#lfiles) > div:only-child:not(:has(> span, > a, > b, > i, > em, > strong, > small, > button, > label, > img, > code)) > .netgraph {
  margin-top:auto; }
/* DARK DATA CARDS (2026-12-05): the window is see-through acrylic, so
   the boxes that hold numbers get a near-opaque dark backing. Tiles, rail
   and page stay translucent - only the data blocks go dark. */
.tile .card, .tile .hero, .tile .netgraph, .tile .jobbox, .tile .rows .rrow {
  background:rgba(6,5,9,.86) !important; }
.tile .card, .tile .netgraph, .tile .jobbox { border-color:rgba(255,0,60,.30) !important; }
.tile .hero { background:rgba(14,3,8,.88) !important; }
.tile .hero.alert { background:rgba(40,0,12,.88) !important; }
.tile .rows .rrow { padding-left:4px; padding-right:4px; }
/* MARKET status tags had no styling (only TorrentPi scoped .tp-tag), so
   they ran together as "FEED OKAGE 48sUSD". Same look as TorrentPi. */
#lstock .tp-tag { display:inline-block; font-size:9px; letter-spacing:1px;
  padding:1px 6px; margin:2px 3px 2px 0; border-radius:1px;
  border:1px solid var(--border); color:var(--dim); background:rgba(6,5,9,.86); }
#lstock .tp-tag.up { color:var(--pink); border-color:var(--pink);
  box-shadow:0 0 5px rgba(255,42,109,.4); }
#v2rz.confirm { color:var(--yellow); border-color:var(--yellow);
  box-shadow:0 0 8px rgba(252,238,12,.35); }
"""

JS = r"""
/* ==== BOARD RESIZE (board_resize.py) ==== */
const BR = { tiles:{}, rail:0, loaded:false, armT:null };
function brApi(){ return window.pywebview.api; }
/* Column count is computed from the canvas width, NOT read from
   gridTemplateColumns: a span wider than the grid adds implicit tracks that
   show up there, so reading it back would lock the span in forever.
   BR_MIN_COL must match minmax(320px,1fr) in the composer's #v2canvas. */
const BR_MIN_COL = 320;
function brCols(){
  const c = document.getElementById('v2canvas');
  if(!c || c.classList.contains('empty')) return 1;
  const cs = getComputedStyle(c), gap = parseFloat(cs.columnGap) || 6;
  const inner = c.clientWidth - (parseFloat(cs.paddingLeft) || 0)
                              - (parseFloat(cs.paddingRight) || 0);
  return Math.max(1, Math.floor((inner + gap) / (BR_MIN_COL + gap)));
}
function brSave(){
  try{ brApi().save_board_sizes(JSON.stringify({ tiles:BR.tiles, rail:BR.rail })); }
  catch(e){ try{ window.__errs.push('brSave ' + e.message); }catch(e2){} }
}
/* ---- tiles: w columns x h rows, packed with no holes ---- */
const BR_MAX_H = 6;          /* keep in step with MAX_ROWS in board_resize.py */
function brSize(id){
  const v = BR.tiles[id];
  if(typeof v === 'number') return { w:Math.max(1, v), h:1 };   /* legacy */
  if(v && typeof v === 'object')
    return { w:Math.max(1, v.w || 1), h:Math.max(1, Math.min(BR_MAX_H, v.h || 1)) };
  return { w:1, h:1 };
}
function brSetSize(id, w, h){
  if(w > 1 || h > 1) BR.tiles[id] = { w:w, h:h }; else delete BR.tiles[id];
}
function brGrip(el){
  if(el.querySelector(':scope > .tile-rz')) return;
  const id = el.getAttribute('data-lane');
  const g = document.createElement('div');
  g.className = 'tile-rz';
  g.title = 'drag to resize this tile: wider / narrower, taller / shorter (double-click: reset)';
  g.addEventListener('mousedown', function(ev){ brTileDown(ev, el); });
  g.addEventListener('dblclick', function(ev){
    ev.stopPropagation(); delete BR.tiles[id]; brPack(); brSave(); });
  el.appendChild(g);
}
function brPack(){
  const c = document.getElementById('v2canvas'); if(!c) return;
  const els = [].slice.call(c.querySelectorAll(':scope > .tile[data-lane]'));
  if(!els.length || c.classList.contains('empty')){ c.style.gridTemplateColumns = ''; return; }
  const wc = brCols();
  const T = els.map(function(el){
    brGrip(el);
    const s = brSize(el.getAttribute('data-lane'));
    return { el:el, w:Math.min(s.w, wc), h:s.h, r:0, c:0 };
  });
  /* 1. never more columns than the tiles need: leftover width -> tiles */
  const cols = Math.max(1, Math.min(wc, T.reduce(function(a, t){ return a + t.w; }, 0)));
  T.forEach(function(t){ t.w = Math.min(t.w, cols); });
  const occ = [];
  let R = Infinity;                       /* row limit: open while placing */
  const free = function(r, x){
    return x >= 0 && x < cols && r >= 0 && r < R && !(occ[r] && occ[r][x]); };
  const fits = function(r, x, w, h){
    for(let y = r; y < r + h; y++) for(let k = x; k < x + w; k++)
      if(!free(y, k)) return false;
    return true; };
  const mark = function(t){
    for(let y = t.r; y < t.r + t.h; y++){
      occ[y] = occ[y] || [];
      for(let k = t.c; k < t.c + t.w; k++) occ[y][k] = t;
    } };
  /* 2. first-fit in board order (dense) */
  T.forEach(function(t){
    for(let r = 0; ; r++){
      let x = 0;
      for(; x + t.w <= cols; x++) if(fits(r, x, t.w, t.h)) break;
      if(x + t.w <= cols){ t.r = r; t.c = x; break; }
    }
    mark(t);
  });
  R = Math.max.apply(null, T.map(function(t){ return t.r + t.h; }));
  /* 3. grow into holes until stable */
  const colFree = function(x, t){
    for(let y = t.r; y < t.r + t.h; y++) if(!free(y, x)) return false; return true; };
  const rowFree = function(y, t){
    for(let k = t.c; k < t.c + t.w; k++) if(!free(y, k)) return false; return true; };
  for(let grew = true, guard = 0; grew && guard < 200; guard++){
    grew = false;
    T.forEach(function(t){
      while(colFree(t.c + t.w, t)){ t.w++; mark(t); grew = true; }
      while(rowFree(t.r + t.h, t)){ t.h++; mark(t); grew = true; }
      while(colFree(t.c - 1, t)){ t.c--; t.w++; mark(t); grew = true; }
      while(rowFree(t.r - 1, t)){ t.r--; t.h++; mark(t); grew = true; }
    });
  }
  c.style.gridTemplateColumns = 'repeat(' + cols + ', minmax(0, 1fr))';
  T.forEach(function(t){
    t.el.style.gridColumn = (t.c + 1) + ' / span ' + t.w;
    t.el.style.gridRow = (t.r + 1) + ' / span ' + t.h;
    t.el.dataset.brW = t.w; t.el.dataset.brH = t.h;
  });
  BR.cols = cols;
}
function brApplyTiles(){ brPack(); }
function brTileDown(ev, el){
  if(ev.button !== 0) return;
  ev.preventDefault(); ev.stopPropagation();
  const id = el.getAttribute('data-lane');
  const c = document.getElementById('v2canvas'), cs = getComputedStyle(c);
  const cols = BR.cols || 1, wc = brCols();
  const gap = parseFloat(cs.columnGap) || 6, rgap = parseFloat(cs.rowGap) || gap;
  const inner = c.clientWidth - (parseFloat(cs.paddingLeft) || 0)
                              - (parseFloat(cs.paddingRight) || 0);
  const colW = (inner - gap * (cols - 1)) / cols;
  const r = el.getBoundingClientRect();
  const hd = Math.max(1, +el.dataset.brH || 1);
  const rowH = Math.max(40, (r.height - (hd - 1) * rgap) / hd);
  const grip = ev.currentTarget;
  const ghost = document.createElement('div');
  ghost.id = 'br-ghost';
  ghost.style.left = r.left + 'px'; ghost.style.top = r.top + 'px';
  ghost.innerHTML = '<b></b>';
  document.body.appendChild(ghost);
  document.body.classList.add('br-drag', 'br-xy'); grip.classList.add('drag');
  /* start from what is on screen, so a tiny drag doesn't jump */
  let w = Math.min(wc, Math.max(1, +el.dataset.brW || 1)), h = hd;
  const show = function(){
    ghost.style.width = (w * colW + (w - 1) * gap) + 'px';
    ghost.style.height = (h * rowH + (h - 1) * rgap) + 'px';
    ghost.firstChild.textContent = w + ' × ' + h;
  };
  show();
  const move = function(e){
    w = Math.max(1, Math.min(wc, Math.round((e.clientX - r.left + gap) / (colW + gap))));
    h = Math.max(1, Math.min(BR_MAX_H, Math.round((e.clientY - r.top + rgap) / (rowH + rgap))));
    show();
  };
  const up = function(){
    document.removeEventListener('mousemove', move);
    document.removeEventListener('mouseup', up);
    ghost.remove(); grip.classList.remove('drag');
    document.body.classList.remove('br-drag', 'br-xy');
    brSetSize(id, w, h);
    brPack(); brSave();
  };
  document.addEventListener('mousemove', move);
  document.addEventListener('mouseup', up);
}
/* ---- LUMO rail width ---- */
function brRailApply(w){
  const rail = document.getElementById('lumo-rail'); if(!rail) return 0;
  if(!w){ rail.style.flexBasis = ''; return 0; }
  const max = Math.max(240, window.innerWidth - 420);
  w = Math.round(Math.max(220, Math.min(max, w)));
  rail.style.flexBasis = w + 'px';
  return w;
}
function brRailInit(){
  const rail = document.getElementById('lumo-rail'); if(!rail) return;
  let g = document.getElementById('rail-grip');
  if(!g){
    g = document.createElement('div'); g.id = 'rail-grip';
    g.title = 'drag to resize the LUMO rail (double-click: reset)';
    rail.parentNode.insertBefore(g, rail);
  }
  let on = false, sx = 0, sw = 0;
  g.addEventListener('mousedown', function(ev){
    if(ev.button !== 0) return;
    on = true; sx = ev.clientX; sw = rail.getBoundingClientRect().width;
    g.classList.add('drag'); document.body.classList.add('br-drag');
    ev.preventDefault(); });
  document.addEventListener('mousemove', function(ev){
    if(on) brRailApply(sw - (ev.clientX - sx)); });
  document.addEventListener('mouseup', function(){
    if(!on) return;
    on = false; g.classList.remove('drag'); document.body.classList.remove('br-drag');
    BR.rail = Math.round(rail.getBoundingClientRect().width);
    brApplyTiles(); brSave(); });
  g.addEventListener('dblclick', function(){
    BR.rail = 0; brRailApply(0); brApplyTiles(); brSave(); });
}
/* ---- RESET SIZES (header, two-click confirm) ---- */
function brResetClick(){
  const b = document.getElementById('v2rz'); if(!b) return;
  if(!b.classList.contains('confirm')){
    b.classList.add('confirm'); b.textContent = 'SURE? RESET';
    clearTimeout(BR.armT);
    BR.armT = setTimeout(function(){
      b.classList.remove('confirm'); b.textContent = 'RESET SIZES'; }, 4000);
    return;
  }
  clearTimeout(BR.armT);
  b.classList.remove('confirm'); b.textContent = 'RESET SIZES';
  BR.tiles = {}; BR.rail = 0;
  brRailApply(0); brApplyTiles(); brSave();
  const d = document.getElementById('dock'); if(d) d.style.flexBasis = '';
  try{ brApi().term_save_prefs(JSON.stringify({ dockHeight:0 })); }catch(e){}
}
function brButton(){
  const lay = document.getElementById('v2lay');
  if(!lay || document.getElementById('v2rz')) return;
  const b = document.createElement('button');
  b.id = 'v2rz'; b.className = 'hbtn'; b.textContent = 'RESET SIZES';
  b.title = 'reset tile widths, LUMO rail width and terminal height';
  b.addEventListener('click', brResetClick);
  lay.parentNode.insertBefore(b, lay);
}
async function brLoad(){
  try{
    const r = JSON.parse(await brApi().board_sizes());
    if(r.locked || !r.ok){ setTimeout(brLoad, 3000); return; }  /* retry after unlock */
    BR.tiles = r.tiles || {}; BR.rail = r.rail || 0; BR.loaded = true;
    brRailApply(BR.rail); brApplyTiles();
  }catch(e){ setTimeout(brLoad, 5000); }
}
function brInit(){
  brButton(); brRailInit(); brLoad();
  const c = document.getElementById('v2canvas');
  if(c){
    /* drawCanvas() rebuilds every tile: re-apply spans + grips after it */
    new MutationObserver(function(){ brApplyTiles(); }).observe(c, { childList:true });
    /* column count follows the canvas width (window, rail): re-clamp spans */
    let rq = 0;
    if(typeof ResizeObserver === 'function'){
      new ResizeObserver(function(){
        clearTimeout(rq); rq = setTimeout(brApplyTiles, 40); }).observe(c);
    }
  }
  window.addEventListener('resize', function(){
    if(BR.rail) brRailApply(BR.rail);
    setTimeout(brApplyTiles, 60); });
  brApplyTiles();
}
window.addEventListener('pywebviewready', brInit);
"""
