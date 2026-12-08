"""LUMO LANE - v2 pinned lane module (the right rail).

Rail v2 (2026-12-05): three tabs with unread badges.
  CHAT    bubbles (you right, AI left), target switch on top (LUMO /
          VIRGIL a.k.a. local AI), separate history per target, and the
          ONE uplink input box (only on this tab).
  ALERTS  real alarms only (ARGUS ROUND / SENTRY), colour by severity,
          repeats grouped xN, ACK button, critical alerts pull the rail to
          this tab, acked/cleared alarms fade into HISTORY. VIRGIL ALERT
          takes hang under the alarm they answer.
  JOBS    Lumo's task tree, collapsible, finished jobs folded.
Search + filter chips per tab, timestamps on hover.

Routing is by TASK (activity.log stays EVENT|TASK|msg). The backend
(timestamps, acks, safe pruning) is lanes\\lumo_rail.py, reached through
lumo_uplink.UplinkApi. Until the board restarts with that backend the
rail falls back to lumo_feed: no times, acks last until reload.

The JS is written to be HOT-RELOAD safe: only `var` globals with an lr/LR
prefix (the pre-v2 rail left let/const names behind in the page), and the
rail's DOM is built by lrMount(), because a hot reload swaps JS + CSS but
not BODY_HTML."""


LANE_ID = "lumo"
TITLE = "LUMO"
RENDER_FN = "lumoRender"
PINNED = True

COLLECT_KEYS = []
CONSUME_KEYS = []


def collect(_snap):
    # Telemetry comes from the activity log via rail_feed / lumo_feed -
    # the lane contributes nothing to SNAPSHOT.
    return {}


CSS = """
/* ==== LUMO RAIL v2 - CHAT / ALERTS / JOBS ==== */
#lumo-rail { flex:0 0 300px; margin:8px 8px 8px 0;
             border:1px solid var(--border); border-left:3px solid var(--red);
             border-radius:2px; background:rgba(8,10,16,.38);
             display:flex; flex-direction:column; min-height:0; overflow:hidden; }
#lumo-rail.lr-flash { animation:lrflash .6s 4; }
@keyframes lrflash { 50% { box-shadow:0 0 18px rgba(255,0,60,.75) inset; } }
#rail-head { flex:0 0 auto; display:flex; align-items:stretch;
             border-bottom:1px solid rgba(255,0,60,.25); }
.lr-tab { flex:1 1 0; min-width:0; background:none; border:none;
          border-bottom:2px solid transparent; color:var(--dim);
          font-family:inherit; font-size:10px; font-weight:bold;
          letter-spacing:1px; padding:6px 2px 5px 2px; cursor:pointer;
          white-space:nowrap; }
.lr-tab:hover { color:var(--text); }
.lr-tab.on { color:var(--red); border-bottom-color:var(--red);
             text-shadow:0 0 6px rgba(255,0,60,.5); }
.lr-badge { display:none; font-style:normal; font-size:8px; margin-left:4px;
            padding:0 4px; border-radius:6px; line-height:12px;
            vertical-align:1px; color:#050608; background:var(--text); }
.lr-badge.show { display:inline-block; }
.lr-badge.crit { background:var(--red); color:#fff; box-shadow:0 0 6px var(--red);
                 animation:v2flick 2s infinite; }
.lr-badge.warn { background:var(--yellow); }
#lr-tools { flex:0 0 auto; padding:5px 6px 4px 6px; display:flex;
            flex-direction:column; gap:4px; border-bottom:1px solid rgba(255,0,60,.12); }
#lr-row { display:flex; align-items:center; gap:3px; flex-wrap:wrap; }
.lr-chip { background:none; border:1px solid rgba(240,205,211,.22); color:var(--dim);
           font-family:inherit; font-size:9px; letter-spacing:.5px; cursor:pointer;
           padding:1px 6px; border-radius:8px; white-space:nowrap; }
.lr-chip:hover { color:var(--text); border-color:rgba(240,205,211,.5); }
.lr-chip.on { color:var(--red); border-color:var(--red); background:rgba(255,0,60,.08); }
.lr-chip.off { opacity:.45; }
.lr-chip .lr-dot { display:inline-block; width:5px; height:5px; border-radius:50%;
                   background:var(--red); margin-left:4px; vertical-align:1px;
                   box-shadow:0 0 4px var(--red); }
.lr-act { margin-left:auto; background:none; border:none; color:var(--dim);
          font-family:inherit; font-size:9px; letter-spacing:1px; cursor:pointer;
          padding:1px 3px; opacity:.7; white-space:nowrap; }
.lr-act:hover { color:var(--red); opacity:1; text-shadow:0 0 6px var(--red); }
#lr-q { width:100%; box-sizing:border-box; background:rgba(0,0,0,.28);
        border:1px solid rgba(255,0,60,.18); color:var(--text);
        font-family:inherit; font-size:10px; padding:2px 5px; outline:none; }
#lr-q:focus { border-color:rgba(255,0,60,.55); }
#rail-body { flex:1 1 auto; overflow-y:auto; min-height:0; padding:6px 8px; }
.lr-empty { color:var(--dim); font-size:10px; letter-spacing:.5px;
            padding:14px 4px; text-align:center; line-height:1.6; }
.lr-empty.ok { color:rgba(120,230,170,.75); }
.lr-sec { color:var(--dim); font-size:9px; letter-spacing:1px; padding:6px 0 4px 0;
          cursor:pointer; user-select:none; display:flex; justify-content:space-between; }
.lr-sec:hover { color:var(--text); }
/* -- chat -- */
.lr-msg { display:flex; flex-direction:column; margin:0 0 7px 0; max-width:100%; }
.lr-msg.me { align-items:flex-end; }
.lr-msg.ai { align-items:flex-start; }
.lr-who { color:var(--red); font-size:8px; letter-spacing:1px; margin:0 0 2px 2px; }
.lr-bub { max-width:88%; font-size:11px; line-height:1.4; padding:5px 8px;
          white-space:pre-wrap; word-wrap:break-word; overflow-wrap:anywhere;
          border-radius:8px; }
.lr-msg.me .lr-bub { background:rgba(255,0,60,.16); border:1px solid rgba(255,0,60,.38);
                     color:var(--text); border-bottom-right-radius:2px; }
.lr-msg.ai .lr-bub { background:rgba(255,255,255,.045); border:1px solid rgba(240,205,211,.16);
                     color:var(--text); border-bottom-left-radius:2px; }
.lr-msg.err .lr-bub { border-color:var(--purple); color:rgba(240,205,211,.85); }
.lr-msg.brief .lr-bub { border-left:2px solid var(--pink); }
.lr-bub b { color:var(--pink); font-weight:bold; }
/* VIRGIL source tags: [alarm] [gripe]... become chips; untagged = opinion */
.lr-src { display:inline-block; font-size:7.5px; letter-spacing:.8px; line-height:11px;
          text-transform:uppercase; padding:0 4px; margin-right:4px; border-radius:3px;
          border:1px solid var(--dim); color:var(--text); vertical-align:1px; }
.lr-src.alarm { border-color:var(--red); color:var(--red); }
.lr-src.gripe { border-color:var(--pink); color:var(--pink); }
.lr-src.smart, .lr-src.board { border-color:var(--yellow); color:var(--yellow); }
.lr-src.note, .lr-src.memory { border-color:var(--purple); color:var(--purple); }
.lr-op { opacity:.55; font-style:italic; }
.lr-ask { max-width:88%; font-size:11px; line-height:1.4; padding:6px 8px; border-radius:8px;
          background:rgba(255,255,255,.035); border:1px solid rgba(240,205,211,.16); }
.lr-ask.live { border-color:var(--yellow); }
.lr-askh { font-size:8px; letter-spacing:1px; text-transform:uppercase; color:var(--dim); }
.lr-aska { color:var(--text); font-weight:bold; margin:2px 0; }
.lr-aske, .lr-askw, .lr-askr { font-size:10px; margin-top:2px; }
.lr-askr { color:var(--yellow); }
.lr-askb { display:flex; gap:6px; margin-top:5px; }
.lr-askb button { font:inherit; font-size:9px; letter-spacing:1px; padding:2px 8px; cursor:pointer;
                  background:transparent; color:var(--text); border:1px solid var(--dim); border-radius:4px; }
.lr-chip.lr-mute { margin-left:auto; font-size:8px; opacity:.7; }
.lr-askb button.lr-ok { border-color:var(--yellow); color:var(--yellow); }
.lr-unv { color:var(--yellow); }
/* hotfix: message text is selectable/copyable (the rail no longer redraws
   under an active selection, see lrRender) */
.lr-bub, .lr-alt, .lr-vg, .lr-sys { user-select:text; -webkit-user-select:text; cursor:text; }
.lr-bub::selection, .lr-alt::selection, .lr-vg::selection, .lr-bub *::selection { background:rgba(255,0,60,.45); color:#fff; }
.lr-st, .lr-meta { font-size:8px; letter-spacing:.5px; color:var(--dim); margin:2px 3px 0 3px; }
.lr-st.fail { color:var(--yellow); }
.lr-dots i { width:4px; height:4px; border-radius:50%; background:var(--red);
             box-shadow:0 0 5px var(--red); display:inline-block; margin:0 2px;
             animation:v2think 1.2s infinite; }
.lr-sys { text-align:center; color:var(--yellow); font-size:9px; margin:0 0 7px 0; }
/* -- alerts -- */
.lr-al { border:1px solid rgba(255,0,60,.22); border-left:3px solid var(--yellow);
         background:rgba(255,255,255,.025); border-radius:2px; margin-bottom:6px;
         padding:4px 6px 5px 6px; }
.lr-al.crit { border-left-color:var(--red); background:rgba(255,0,60,.07); }
.lr-al.hist { opacity:.5; }
.lr-al.hist:hover { opacity:.9; }
.lr-alh { display:flex; align-items:center; gap:5px; }
.lr-sev { font-size:8px; letter-spacing:1px; padding:0 4px; border:1px solid;
          border-radius:1px; color:var(--yellow); }
.lr-al.crit .lr-sev { color:var(--red); box-shadow:0 0 5px rgba(255,0,60,.45); }
.lr-n { color:var(--text); font-size:9px; font-weight:bold; }
.lr-tag { font-size:8px; letter-spacing:1px; color:var(--dim); }
.lr-ack { margin-left:auto; background:none; border:1px solid rgba(240,205,211,.35);
          color:var(--text); font-family:inherit; font-size:8px; letter-spacing:1px;
          padding:1px 6px; cursor:pointer; border-radius:1px; }
.lr-ack:hover { border-color:var(--red); color:var(--red); box-shadow:0 0 6px rgba(255,0,60,.4); }
.lr-alt { color:var(--text); font-size:10px; line-height:1.4; margin-top:3px;
          overflow-wrap:anywhere; }
.lr-vg { margin-top:4px; padding:3px 6px; border-left:2px solid var(--pink);
         color:rgba(240,205,211,.8); font-size:9px; line-height:1.4;
         background:rgba(255,42,109,.05); }
.lr-vg em { color:var(--pink); font-style:normal; letter-spacing:1px; }
/* -- jobs -- */
.jobbox { border:1px solid rgba(255,0,60,.22); border-radius:2px;
          background:rgba(255,255,255,.02); margin-bottom:5px;
          padding:4px 6px 4px 6px; }
.jobbox.dead { opacity:.62; }
.jobbox.dead:hover { opacity:1; }
.jobhead { display:flex; align-items:center; gap:5px; cursor:pointer; user-select:none; }
.lr-car { color:var(--dim); font-size:9px; width:8px; }
.jobname { color:var(--red); font-size:10px; font-weight:bold; letter-spacing:1px;
           flex:1 1 auto; min-width:0; overflow:hidden; text-overflow:ellipsis;
           white-space:nowrap; }
.lr-cnt { color:var(--dim); font-size:8px; }
.jbadge { font-size:8px; letter-spacing:1px; padding:1px 5px;
          border-radius:1px; border:1px solid; }
.jbadge.TASK { color:var(--red); border-color:var(--red);
               box-shadow:0 0 5px rgba(255,0,60,.45); }
.jbadge.STEP { color:var(--text); border-color:rgba(240,205,211,.5); }
.jbadge.DONE { color:var(--pink); border-color:var(--pink);
               box-shadow:0 0 5px rgba(255,42,109,.4); }
.jbadge.ERROR { color:var(--purple); border-color:var(--purple); }
.jbadge.WARN { color:var(--yellow); border-color:var(--yellow); }
.jobx { background:none; border:none; color:var(--dim); cursor:pointer;
        font-family:inherit; font-size:10px; padding:0 2px; opacity:.5;
        line-height:1; }
.jobx:hover { color:var(--red); opacity:1; text-shadow:0 0 6px var(--red); }
.jobsteps { margin-top:3px; }
.jobstep { color:var(--dim); font-size:9px; line-height:1.5;
           padding:1px 0 1px 8px; border-left:1px solid rgba(255,0,60,.15);
           margin-left:2px; overflow-wrap:anywhere; }
.jobstep b { color:rgba(240,205,211,.8); font-weight:normal; }
.jobstep .lr-n { margin-left:4px; }
.rail-listen { color:var(--dim); font-size:10px; letter-spacing:1px;
               padding:6px 2px 2px 2px; }
.rail-listen i { width:4px; height:4px; border-radius:50%;
                 background:var(--red); box-shadow:0 0 5px var(--red);
                 display:inline-block; margin-left:4px;
                 animation:v2think 1.2s infinite; }
/* -- uplink box (CHAT tab only) -- */
#rail-up { flex:0 0 auto; border-top:1px solid rgba(255,0,60,.18);
           padding:5px 6px 6px 6px; display:flex; flex-direction:column; gap:4px; }
#rail-up[hidden] { display:none; }
#up-row { display:flex; gap:4px; align-items:flex-end; }
#up-in { flex:1 1 auto; min-width:0; background:rgba(0,0,0,.35);
         border:1px solid rgba(255,0,60,.3); color:var(--text); resize:none;
         font-family:inherit; font-size:11px; padding:4px 6px; outline:none;
         line-height:1.35; max-height:90px; border-radius:2px; }
#up-in:focus { border-color:var(--red); box-shadow:0 0 6px rgba(255,0,60,.35); }
#up-go { background:none; border:1px solid rgba(255,0,60,.5); color:var(--red);
         font-family:inherit; font-size:10px; cursor:pointer; padding:4px 7px; }
#up-go:hover { text-shadow:0 0 6px var(--red); border-color:var(--red); }
#up-msg { color:var(--dim); font-size:9px; letter-spacing:.5px; min-height:11px; }
#up-msg.err { color:var(--yellow); }
"""

BODY_HTML = """
<div id="lumo-rail"></div>
"""

RENDER_JS = r"""
/* ==== LUMO RAIL v2 (hot-reload safe: var + lr prefix only) ==== */
var LR = window.LR || {};
window.LR = LR;
if(!LR.tab) LR.tab = 'chat';
if(!LR.lines) LR.lines = [];
if(!LR.acks) LR.acks = {};
if(!LR.seen) LR.seen = {};             /* tab -> {id:1}, null = not seeded */
if(!LR.open) LR.open = {};             /* job name -> true/false (user toggled) */
if(!LR.chip) LR.chip = {alerts:'all', jobs:'all'};
if(LR.q == null) LR.q = '';
/* placeholder until uplink_targets() answers: VIRGIL only. LUMO is listed
   by the host only where Lumo Desktop exists (lumo_uplink.lumo_available). */
if(!LR.targets) LR.targets = [{id:'local', label:'VIRGIL', offline:true}];
if(!LR.tgt){ try{ LR.tgt = localStorage.getItem('upTarget') || 'local'; }catch(e){ LR.tgt = 'local'; } }
LR.TABS = ['chat', 'alerts', 'jobs'];
LR.CHAT_TASKS = {'UPLINK':1, 'LUMO REPLY':1, 'LOCAL AI':1, 'VIRGIL':1, 'VIRGIL BRIEF':1, 'VIRGIL ASK':1};
if(!LR.askClicked) LR.askClicked = {};   /* butler proposals approved in THIS window */
if(!LR.askRan) LR.askRan = {};

function lrApi(){ return (window.pywebview && window.pywebview.api) || null; }
function lrEsc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
  return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
function lrAttr(s){ return lrEsc(s).replace(/\\/g, '&#92;'); }
function lrJs(s){ return lrAttr(JSON.stringify(String(s))); }   /* safe inside onclick="" */
function lrIsAlert(task){ return /^((ARGUS|OVERWATCH) (ROUND|SENTRY)|VIRGIL ALERT)/.test(task); }
function lrIsChat(task){ return !!LR.CHAT_TASKS[task]; }
function lrNow(){ return Date.now() / 1000; }
function lrAgo(ts){
  var d = Math.max(0, lrNow() - ts);
  if(d < 60) return Math.round(d) + 's ago';
  if(d < 3600) return Math.round(d / 60) + 'm ago';
  if(d < 86400) return Math.round(d / 3600) + 'h ago';
  return Math.round(d / 86400) + 'd ago';
}
function lrWhen(ts){
  if(ts == null) return LR.hasStamps ? 'time unknown (logged before timestamps began)'
                                     : 'time unknown (timestamps arrive with the next board restart)';
  var d = new Date(ts * 1000);
  return d.toLocaleDateString() + ' ' + d.toLocaleTimeString() + '  (' + lrAgo(ts) + ')';
}
function lrHm(ts){   /* short stamp under a message: 14:05, or Dec 5 14:05 */
  if(ts == null) return '';
  var d = new Date(ts * 1000), t = d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'});
  return d.toDateString() === new Date().toDateString() ? t
       : d.toLocaleDateString([], {month:'short', day:'numeric'}) + ' ' + t;
}
/* true while the user is selecting (or holds a selection) in the rail body:
   lrRender must not swap innerHTML then, or the selection vanishes */
function lrSelecting(body){
  if(LR.mdown) return true;
  var sel = window.getSelection && window.getSelection();
  return !!(sel && !sel.isCollapsed && sel.rangeCount && body.contains(sel.anchorNode));
}
function lrRange(a, b){
  if(a == null && b == null) return lrWhen(null);
  if(a == null || b == null || Math.abs(b - a) < 1) return lrWhen(b == null ? a : b);
  return 'first ' + lrWhen(a) + '\nlast  ' + lrWhen(b);
}
function lrTargetLabel(id){
  for(var i = 0; i < LR.targets.length; i++) if(LR.targets[i].id === id) return LR.targets[i].label;
  return id === 'local' ? 'VIRGIL' : String(id).toUpperCase();
}
function lrLabelToId(label){
  label = String(label || '').trim().toUpperCase();
  for(var i = 0; i < LR.targets.length; i++)
    if(String(LR.targets[i].label).toUpperCase() === label) return LR.targets[i].id;
  if(label === 'LUMO') return 'lumo';
  if(label === 'LOCAL AI' || label === 'VIRGIL') return 'local';
  return label.toLowerCase();
}

/* ---------- DOM ---------- */
function lrMount(){
  var rail = document.getElementById('lumo-rail');
  if(!rail) return null;
  if(rail.getAttribute('data-lr') === '2') return rail;
  rail.setAttribute('data-lr', '2');
  rail.innerHTML =
    '<div id="rail-head">'
  +   '<button class="lr-tab" data-tab="chat" onclick="lrTab(\'chat\')">CHAT<i class="lr-badge" id="lr-b-chat"></i></button>'
  +   '<button class="lr-tab" data-tab="alerts" onclick="lrTab(\'alerts\')">ALERTS<i class="lr-badge" id="lr-b-alerts"></i></button>'
  +   '<button class="lr-tab" data-tab="jobs" onclick="lrTab(\'jobs\')">JOBS<i class="lr-badge" id="lr-b-jobs"></i></button>'
  + '</div>'
  + '<div id="lr-tools"><div id="lr-row"></div>'
  +   '<input id="lr-q" spellcheck="false" autocomplete="off" placeholder="search" '
  +   'oninput="lrSearch(this.value)" onkeydown="event.stopPropagation()"></div>'
  + '<div id="rail-body"></div>'
  + '<div id="rail-up">'
  +   '<div id="up-row"><textarea id="up-in" rows="1" spellcheck="false" maxlength="4000" '
  +   'placeholder="message LUMO, Enter to send" onkeydown="upKey(event)" oninput="lrGrow(this)"></textarea>'
  +   '<button id="up-go" onclick="upSend()" title="send">&#9654;</button></div>'
  +   '<div id="up-msg"></div>'
  + '</div>';
  var q = document.getElementById('lr-q'); if(q) q.value = LR.q || '';
  return rail;
}
function lrGrow(el){ el.style.height = 'auto'; el.style.height = Math.min(90, el.scrollHeight) + 'px'; }

/* ---------- parse ---------- */
function lrParse(lines){
  var occ = {}, out = [];
  for(var i = 0; i < lines.length; i++){
    var t = lines[i].t, n = occ[t] || 0;
    occ[t] = n + 1;
    var p = t.split('|');
    if(p.length < 3) continue;
    out.push({ ev: p[0].trim().toUpperCase(), task: p[1].trim(),
               msg: p.slice(2).join('|').trim(), ts: lines[i].ts,
               id: t + '#' + n, i: i });
  }
  return out;
}

function lrBuildChat(evs){
  var conv = {}, pend = {}, cur = null, brief = null, asks = {};
  function push(id, m){ (conv[id] = conv[id] || []).push(m); return m; }
  var vid = lrLabelToId('VIRGIL');
  if(!LR.targets.some(function(t){ return t.id === vid; })) vid = lrLabelToId('LOCAL AI');
  for(var k = 0; k < evs.length; k++){
    var e = evs[k];
    if(!lrIsChat(e.task)) continue;
    if(e.task === 'UPLINK'){
      var m = /^->\s*([^:]+?)( FAILED)?:\s?([\s\S]*)$/.exec(e.msg);
      if(!m) continue;
      var tid = lrLabelToId(m[1]);
      if(e.ev === 'TASK'){
        var u = push(tid, {role:'me', text:m[3], ts:e.ts, id:e.id, st:'sending'});
        (pend[tid] = pend[tid] || []).push(u);
      } else {
        var u2 = (pend[tid] || []).shift();
        if(u2){ u2.st = (e.ev === 'DONE') ? 'sent' : 'failed'; u2.detail = m[3]; u2.dts = e.ts; }
        else if(e.ev === 'ERROR') push(tid, {role:'sys', text:m[3], ts:e.ts, id:e.id});
        if(tid === vid && e.ev === 'DONE'){   /* the mute chip follows VIRGIL's last word on it */
          var vm = /^voice (un)?muted/.exec(m[3]);
          if(vm) LR.vmute = !vm[1];
        }
      }
    } else if(e.task === 'LUMO REPLY'){
      push('lumo', {role:'ai', who:'LUMO', text:e.msg, ts:e.ts, id:e.id, err:e.ev === 'ERROR'});
    } else if(e.task === 'VIRGIL ASK'){   /* butler proposal card */
      var am = /^id=([0-9a-f]{4,12})\s+([\s\S]*)$/.exec(e.msg);
      if(!am) continue;
      if(e.ev === 'TASK'){
        var pm = /^act=(\w+) target=([\w-]+) :: ([\s\S]*)$/.exec(am[2]);
        if(!pm) continue;
        var seg = pm[3].split(' :: ');
        asks[am[1]] = push(vid, {role:'ask', id:e.id, aid:am[1], act:pm[1], target:pm[2],
          label:seg[0] || '', evidence:(seg[1] || '').replace(/^evidence: /, ''),
          why:seg[2] || '', ts:e.ts, state:'open'});
      } else if(asks[am[1]]){
        var c = asks[am[1]], gm = /^go call=(\S+)$/.exec(am[2]);
        if(e.ev === 'STEP' && gm){ c.state = 'approved'; lrAskGo(am[1], gm[1]); }
        else if(e.ev === 'DONE'){ c.state = 'closed'; c.result = am[2]; }
      }
    } else if(e.task === 'VIRGIL BRIEF'){
      if(e.ev === 'TASK' || !brief){
        brief = push(vid, {role:'ai', who:'VIRGIL · BRIEF', brief:true, head:'', parts:[],
                           ts:e.ts, id:e.id, busy:true});
      }
      if(e.ev === 'TASK') brief.head = e.msg;
      else if(e.ev === 'DONE'){ brief.busy = false; brief.meta = e.msg; brief = null; }
      else if(e.ev === 'ERROR'){ brief.busy = false; brief.err = true; brief.parts.push(e.msg); brief = null; }
      else brief.parts.push(e.msg);
    } else {   /* VIRGIL / LOCAL AI chat answers */
      if(e.ev === 'TASK' || !cur){
        cur = push(vid, {role:'ai', who:lrTargetLabel(vid), parts:[], tools:'',
                         ts:e.ts, id:e.id, busy:true, vg:true});
        if(e.ev === 'TASK') continue;
      }
      if(e.ev === 'STEP' && /^checked: /.test(e.msg)) cur.tools = e.msg.slice(9);
      else if(e.ev === 'DONE'){ cur.busy = false; cur.meta = e.msg; cur = null; }
      else if(e.ev === 'ERROR'){ cur.busy = false; cur.err = true; cur.parts.push(e.msg); cur = null; }
      else cur.parts.push(e.msg);
    }
  }
  var now = lrNow();
  Object.keys(conv).forEach(function(id){
    conv[id].forEach(function(m){
      if(m.parts){
        m.text = (m.head ? m.head + '\n' : '') + m.parts.join('\n');
        if(m.busy && m.ts != null && now - m.ts > 600){ m.busy = false; m.meta = 'no answer came back'; m.err = true; }
      }
      m.uid = m.id + (m.busy ? '~' : '') + (m.st ? ':' + m.st : '') + (m.role === 'ask' ? ':' + m.state : '');
    });
  });
  return conv;
}

function lrBuildAlerts(evs){
  var g = {}, order = [], takes = [];
  for(var k = 0; k < evs.length; k++){
    var e = evs[k];
    if(!lrIsAlert(e.task)) continue;
    if(/^VIRGIL ALERT/.test(e.task)){ takes.push(e); continue; }
    var cm = /^CLEARED:\s*([\s\S]*)$/.exec(e.msg);
    if(cm){
      ['crit', 'warn'].forEach(function(s){
        var a = g[s + '|' + cm[1].trim()];
        if(a){ a.clearI = e.i; a.clearTs = e.ts; }
      });
      continue;
    }
    if(e.ev !== 'WARN' && e.ev !== 'ERROR') continue;
    var sev = e.ev === 'ERROR' ? 'crit' : 'warn';
    var key = sev + '|' + e.msg;
    var a = g[key];
    if(!a){ a = g[key] = {key:key, sev:sev, text:e.msg, n:0, first:e.ts, last:e.ts, lastI:-1, takes:[]}; order.push(a); }
    a.n++; a.last = e.ts; a.lastI = e.i;
    if(a.first == null) a.first = e.ts;
  }
  var loose = [];
  takes.forEach(function(t){
    var m = /^re:\s?([\s\S]{0,40}?),\s([\s\S]*)$/.exec(t.msg);
    var hit = null;
    if(m){
      var pre = m[1];
      for(var j = order.length - 1; j >= 0; j--){
        if(order[j].text.slice(0, pre.length) === pre && order[j].lastI <= t.i){ hit = order[j]; break; }
      }
    }
    if(hit) hit.takes.push({text:m[2], ts:t.ts});
    else loose.push(t);
  });
  /* a VIRGIL take that matches no alarm shows as its own (warn) card */
  loose.forEach(function(t){
    var key = 'warn|' + t.msg;
    var a = g[key];
    if(!a){ a = g[key] = {key:key, sev:t.ev === 'ERROR' ? 'crit' : 'warn', text:t.msg, n:0, first:t.ts,
                          last:t.ts, lastI:-1, takes:[], virgil:true}; order.push(a); }
    a.n++; a.last = t.ts; a.lastI = t.i;
  });
  order.forEach(function(a){
    a.cleared = a.clearI != null && a.clearI > a.lastI;
    var ak = LR.acks[a.key];
    a.acked = ak != null && (a.last == null || a.last <= ak);
    a.active = !a.cleared && !a.acked;
    a.uid = a.key + '#' + a.n;
  });
  order.sort(function(x, y){
    if(x.sev !== y.sev) return x.sev === 'crit' ? -1 : 1;
    return y.lastI - x.lastI;
  });
  return order;
}

function lrBuildJobs(evs){
  var by = {}, jobs = [];
  for(var k = 0; k < evs.length; k++){
    var e = evs[k];
    if(lrIsChat(e.task) || lrIsAlert(e.task)) continue;
    var j = by[e.task];
    if(!j){ j = by[e.task] = {name:e.task, steps:[], state:e.ev, first:e.ts, last:e.ts, lastI:e.i, lastId:e.id}; jobs.push(j); }
    var prev = j.steps[j.steps.length - 1];
    if(prev && prev.ev === e.ev && prev.msg === e.msg){ prev.n++; prev.ts = e.ts; }
    else j.steps.push({ev:e.ev, msg:e.msg, ts:e.ts, n:1});
    j.state = e.ev; j.last = e.ts; j.lastI = e.i; j.lastId = e.id;
    if(j.first == null) j.first = e.ts;
  }
  jobs.forEach(function(j){
    j.dead = (j.state === 'DONE' || j.state === 'ERROR');
    j.uid = j.name + '@' + j.lastId;
  });
  jobs.sort(function(a, b){
    if(a.dead !== b.dead) return a.dead ? 1 : -1;
    return b.lastI - a.lastI;
  });
  return jobs;
}

/* ---------- state ---------- */
function lrRebuild(){
  var evs = lrParse(LR.lines);
  LR.chat = lrBuildChat(evs);
  LR.alerts = lrBuildAlerts(evs);
  LR.jobs = lrBuildJobs(evs).filter(function(j){ return !(LR.dropped && LR.dropped[j.name] === j.lastId); });
  lrCritCheck();
  lrRender();
}
function lrUnreadIds(tab){
  if(tab === 'chat'){
    var ids = {};
    Object.keys(LR.chat || {}).forEach(function(t){
      (LR.chat[t] || []).forEach(function(m){
        if((m.role === 'ai' && !m.busy) || m.role === 'sys' || m.role === 'ask' || m.st === 'failed') ids[m.uid] = t;
      });
    });
    return ids;
  }
  if(tab === 'jobs'){
    var j = {};
    (LR.jobs || []).forEach(function(x){ j[x.uid] = x.name; });
    return j;
  }
  return {};
}
function lrMarkSeen(tab){
  var ids = lrUnreadIds(tab), s = LR.seen[tab] || (LR.seen[tab] = {});
  if(tab === 'chat'){
    Object.keys(ids).forEach(function(k){ if(ids[k] === LR.tgt) s[k] = 1; });
  } else Object.keys(ids).forEach(function(k){ s[k] = 1; });
}
function lrUnread(tab, filterTarget){
  var ids = lrUnreadIds(tab), s = LR.seen[tab];
  if(!s){ LR.seen[tab] = {}; Object.keys(ids).forEach(function(k){ LR.seen[tab][k] = 1; }); return 0; }
  var n = 0;
  Object.keys(ids).forEach(function(k){
    if(!s[k] && (filterTarget == null || ids[k] === filterTarget)) n++;
  });
  return n;
}
function lrCritCheck(){
  var crit = (LR.alerts || []).filter(function(a){ return a.active && a.sev === 'crit'; });
  var sig = {}, fresh = false;
  crit.forEach(function(a){ sig[a.uid] = 1; if(!LR.critSig || !LR.critSig[a.uid]) fresh = true; });
  LR.critSig = sig;
  if(!fresh) return;
  var rail = document.getElementById('lumo-rail');
  if(rail){ rail.classList.remove('lr-flash'); void rail.offsetWidth; rail.classList.add('lr-flash'); }
  var inp = document.getElementById('up-in');
  var typing = inp && document.activeElement === inp && inp.value.trim();
  if(!typing) LR.tab = 'alerts';
}

/* ---------- render ---------- */
function lrTab(t){
  if(LR.TABS.indexOf(t) < 0) return;
  LR.tab = t;
  lrRender(true);
}
function lrSearch(v){ LR.q = v || ''; lrRender(); }
function lrChip(tab, v){ LR.chip[tab] = v; lrRender(); }
function lrMatch(s){
  var q = (LR.q || '').trim().toLowerCase();
  return !q || String(s || '').toLowerCase().indexOf(q) >= 0;
}
function lrBadge(id, n, cls){
  var b = document.getElementById(id); if(!b) return;
  b.textContent = n > 99 ? '99+' : String(n);
  b.className = 'lr-badge' + (n > 0 ? ' show' : '') + (cls ? ' ' + cls : '');
}
function lrRender(jump){
  var rail = lrMount(); if(!rail) return;
  var body = document.getElementById('rail-body'); if(!body) return;
  var atBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 30;
  lrMarkSeen(LR.tab);
  var tabs = rail.querySelectorAll('.lr-tab');
  for(var i = 0; i < tabs.length; i++)
    tabs[i].className = 'lr-tab' + (tabs[i].getAttribute('data-tab') === LR.tab ? ' on' : '');
  /* badges */
  lrBadge('lr-b-chat', LR.tab === 'chat' ? lrUnread('chat') - lrUnread('chat', LR.tgt) : lrUnread('chat'), '');
  var act = (LR.alerts || []).filter(function(a){ return a.active; });
  var nCrit = act.filter(function(a){ return a.sev === 'crit'; }).length;
  lrBadge('lr-b-alerts', act.length, nCrit ? 'crit' : 'warn');
  lrBadge('lr-b-jobs', LR.tab === 'jobs' ? 0 : lrUnread('jobs'), '');
  var up = document.getElementById('rail-up');
  if(up) up.hidden = (LR.tab !== 'chat');
  var h;
  if(LR.tab === 'chat') h = lrRenderChat();
  else if(LR.tab === 'alerts') h = lrRenderAlerts(act);
  else h = lrRenderJobs();
  if(!jump && body.__lrHtml === h) return;            /* nothing changed */
  if(!jump && lrSelecting(body)){ LR.deferred = true; return; }
  LR.deferred = false;
  body.__lrHtml = h;
  body.innerHTML = h;
  if(LR.tab === 'chat' && (jump || atBottom)) body.scrollTop = body.scrollHeight;
  else if(jump) body.scrollTop = 0;
}
function lrRow(h){ var r = document.getElementById('lr-row'); if(r) r.innerHTML = h; }

function lrRenderChat(){
  var row = '';
  LR.targets.forEach(function(t){
    var n = lrUnread('chat', t.id);
    row += '<button class="lr-chip' + (t.id === LR.tgt ? ' on' : '') + (t.offline ? ' off' : '')
         + '" onclick="lrPick(' + lrJs(t.id) + ')" title="' + lrAttr(t.offline ? t.label + ' is offline' : 'talk to ' + t.label) + '">'
         + lrEsc(t.label) + (n && t.id !== LR.tgt ? '<span class="lr-dot"></span>' : '') + '</button>';
  });
  if(LR.tgt === 'local')   /* VIRGIL's voice: a mute toggle (no-op while voice is off) */
    row += '<button class="lr-chip lr-mute' + (LR.vmute ? ' on' : '') + '" onclick="lrMute()" title="'
         + (LR.vmute ? 'VIRGIL is muted: click to hear him again' : 'mute VIRGIL\'s voice until you click again')
         + '. Hold Right Ctrl to talk to him.">' + (LR.vmute ? 'UNMUTE' : 'MUTE') + '</button>';
  lrRow(row);
  var inp = document.getElementById('up-in');
  if(inp) inp.placeholder = 'message ' + lrTargetLabel(LR.tgt) + ', Enter to send';
  var list = ((LR.chat || {})[LR.tgt] || []).filter(function(m){ return lrMatch(m.text) || lrMatch(m.detail); });
  if(!list.length){
    return '<div class="lr-empty">' + (LR.q ? 'nothing matches "' + lrEsc(LR.q) + '"'
         : 'no messages with ' + lrEsc(lrTargetLabel(LR.tgt)) + ' yet<br>type below to start') + '</div>';
  }
  var h = '', start = Math.max(0, list.length - 150);
  if(start) h += '<div class="lr-empty">' + start + ' older messages hidden (use search)</div>';
  for(var i = start; i < list.length; i++){
    var m = list[i];
    if(m.role === 'sys'){ h += '<div class="lr-sys" title="' + lrAttr(lrWhen(m.ts)) + '">&#9888; ' + lrEsc(m.text) + '</div>'; continue; }
    if(m.role === 'ask'){ h += lrAskCard(m); continue; }
    if(m.role === 'me'){
      var st = m.st === 'sending' ? 'sending...' : m.st === 'sent' ? '&#10003; delivered' : '&#10005; not delivered';
      h += '<div class="lr-msg me" title="' + lrAttr(lrWhen(m.ts) + (m.detail ? '\n' + m.detail : '')) + '">'
         + '<div class="lr-bub">' + lrEsc(m.text) + '</div>'
         + '<div class="lr-st' + (m.st === 'failed' ? ' fail' : '') + '">' + (m.ts != null ? lrHm(m.ts) + ' · ' : '') + st
         + (m.st === 'failed' && m.detail ? ': ' + lrEsc(m.detail) : '') + '</div></div>';
      continue;
    }
    var meta = [];
    if(m.ts != null && !m.busy) meta.push(lrHm(m.ts));
    if(m.tools) meta.push('checked ' + lrEsc(m.tools));
    if(m.meta) meta.push(lrEsc(m.meta));
    var txt = m.busy && !m.text ? '' : lrEsc(m.text || '');
    if(m.vg && m.parts && m.parts.length) txt = m.parts.map(lrVgLine).join('\n');
    if(m.brief && m.head) txt = '<b>' + lrEsc(m.head) + '</b>' + (m.parts.length ? '\n' + lrEsc(m.parts.join('\n')) : '');
    h += '<div class="lr-msg ai' + (m.err ? ' err' : '') + (m.brief ? ' brief' : '') + '" title="' + lrAttr(lrWhen(m.ts)) + '">'
       + '<div class="lr-who">' + lrEsc(m.who || lrTargetLabel(LR.tgt)) + '</div>'
       + '<div class="lr-bub">' + txt
       + (m.busy ? '<span class="lr-dots">' + (txt ? '\n' : '') + '<i></i><i style="animation-delay:.15s"></i><i style="animation-delay:.3s"></i></span>' : '')
       + '</div>' + (meta.length ? '<div class="lr-meta">' + meta.join(' · ') + '</div>' : '') + '</div>';
  }
  var last = list[list.length - 1];
  if(LR.tgt === 'lumo' && last.role === 'me' && last.st === 'sent' && last.ts != null && lrNow() - last.ts < 600)
    h += '<div class="lr-msg ai"><div class="lr-who">LUMO</div><div class="lr-bub"><span class="lr-dots">'
       + '<i></i><i style="animation-delay:.15s"></i><i style="animation-delay:.3s"></i></span></div>'
       + '<div class="lr-meta">answer shows here if Lumo calls board_reply</div></div>';
  return h;
}

/* one VIRGIL answer line: leading [tag] -> source chip; '⚠ unverified'
   or '(dropped ...)' -> warning colour; no tag -> dim italic (his opinion) */
function lrVgLine(s){
  s = String(s == null ? '' : s);
  var m = /^\[(alarm|gripe|smart|board|note|memory)\]\s*/.exec(s);
  var unv = s.indexOf('⚠ unverified') >= 0 || /^\(dropped \d+ unverified/.test(s);
  if(m) return '<span class="lr-src ' + m[1] + '">' + m[1] + '</span>'
             + (unv ? '<span class="lr-unv">' + lrEsc(s.slice(m[0].length)) + '</span>' : lrEsc(s.slice(m[0].length)));
  if(unv) return '<span class="lr-unv">' + lrEsc(s) + '</span>';
  return '<span class="lr-op" title="VIRGIL opinion, no source">' + lrEsc(s.replace(/^\(opinion\) /, '')) + '</span>';
}

/* ---------- butler proposals (virgil_butler.py) ----------
   VIRGIL proposes, the owner approves, the board acts. APPROVE asks VIRGIL
   first ("/butler <id> approve": open + not expired, checked in Python);
   only his "go" line for a card clicked in THIS window runs one of the
   three lock-gated board calls below. Nothing else is reachable from here. */
var LR_ASK_TTL = 1800;
function lrAskCard(m){
  var live = m.state === 'open' && (m.ts == null || lrNow() - m.ts < LR_ASK_TTL);
  var head = m.state === 'open' ? (live ? 'VIRGIL proposes' : 'proposal expired')
           : m.state === 'approved' ? 'approved, running...' : 'proposal';
  var h = '<div class="lr-msg ai"><div class="lr-who">VIRGIL · BUTLER</div>'
        + '<div class="lr-ask' + (live ? ' live' : '') + '" title="' + lrAttr(lrWhen(m.ts)) + '">'
        + '<div class="lr-askh">' + lrEsc(head) + '</div>'
        + '<div class="lr-aska">' + lrEsc(m.label) + '</div>'
        + '<div class="lr-aske"><span class="lr-src alarm">alarm</span>' + lrEsc(m.evidence) + '</div>'
        + (m.why ? '<div class="lr-askw"><span class="lr-op">' + lrEsc(m.why) + '</span></div>' : '');
  if(live) h += '<div class="lr-askb"><button class="lr-ok" onclick="lrAsk(' + lrJs(m.aid) + ',\'approve\')">APPROVE</button>'
             + '<button onclick="lrAsk(' + lrJs(m.aid) + ',\'nah\')">NAH</button></div>';
  if(m.result) h += '<div class="lr-askr">' + lrEsc(m.result) + '</div>';
  return h + '</div></div>';
}
async function lrMute(){
  var a = lrApi(); if(!a || !a.uplink_send) return;
  try{
    var r = JSON.parse(await a.uplink_send('local', '/mute'));
    upNote(r && r.ok ? (LR.vmute ? 'unmuting VIRGIL' : 'muting VIRGIL') : ((r && (r.error || r.msg)) || 'refused'), !(r && r.ok));
  }catch(e){ upNote('mute failed', true); }
  setTimeout(pollRail, 500);
}
async function lrAsk(aid, verb){
  var a = lrApi(); if(!a || !a.uplink_send) return;
  if(verb === 'approve') LR.askClicked[aid] = Date.now();
  try{
    var r = JSON.parse(await a.uplink_send('local', '/butler ' + aid + ' ' + verb));
    if(!(r && r.ok)){ delete LR.askClicked[aid]; upNote((r && (r.error || r.msg)) || 'refused', true); }
  }catch(e){ delete LR.askClicked[aid]; }
  setTimeout(pollRail, 300); setTimeout(pollRail, 2500);
}
function lrAskGo(aid, call){
  var t = LR.askClicked[aid];
  if(!t || LR.askRan[aid] || Date.now() - t > 300000) return;   /* only a fresh click of ours */
  LR.askRan[aid] = 1;
  setTimeout(function(){ lrAskRun(aid, call); }, 0);
}
async function lrAskRun(aid, call){
  var a = lrApi(); if(!a) return;
  var p = String(call).split(':'), r = null, ok = false, msg = '';
  try{
    if(p[0] === 'lane_cmd' && p[1] === 'torrentpi' && p[2] === 'stop_qbit')
      r = JSON.parse(await a.lane_cmd('torrentpi', JSON.stringify({op:'stop_qbit'})));
    else if(p[0] === 'host_power' && p[1] === 'torrentpi' && p[2] === 'restart')
      r = JSON.parse(await a.host_power('torrentpi', 'restart'));
    else if(p[0] === 'lane_action' && (p[1] === 'torrentpi' || p[1] === 'nas') && p[2] === 'start')
      r = JSON.parse(await a.lane_action(p[1], 'start'));
    else r = {ok:false, msg:'not on the butler menu'};
    ok = !!(r && r.ok);
    msg = (r && (r.msg || r.err || (r.sent ? 'sent' : ''))) || '';
  }catch(e){ msg = 'board call failed'; }
  try{ await a.uplink_send('local', '/butler ' + aid + ' done ' + (ok ? 'ok' : 'fail') + ' ' + String(msg).slice(0, 120)); }catch(e){}
  setTimeout(pollRail, 500);
}

function lrAlertCard(a, hist){
  var tag = a.cleared ? 'CLEARED' : a.acked ? 'ACKED' : '';
  var h = '<div class="lr-al ' + a.sev + (hist ? ' hist' : '') + '" title="' + lrAttr(lrRange(a.first, a.last)) + '">'
        + '<div class="lr-alh"><span class="lr-sev">' + (a.sev === 'crit' ? 'CRIT' : 'WARN') + '</span>'
        + (a.n > 1 ? '<span class="lr-n">&times;' + a.n + '</span>' : '')
        + (a.virgil ? '<span class="lr-tag">VIRGIL</span>' : '')
        + (tag ? '<span class="lr-tag">' + tag + '</span>' : '')
        + (hist ? '' : '<button class="lr-ack" onclick="lrAck(' + lrJs(a.key) + ')">ACK</button>')
        + '</div><div class="lr-alt">' + lrEsc(a.text) + '</div>';
  a.takes.slice(-2).forEach(function(t){
    h += '<div class="lr-vg" title="' + lrAttr(lrWhen(t.ts)) + '"><em>VIRGIL</em> ' + lrEsc(t.text) + '</div>';
  });
  return h + '</div>';
}
function lrRenderAlerts(act){
  var chip = LR.chip.alerts, all = LR.alerts || [];
  var nC = act.filter(function(a){ return a.sev === 'crit'; }).length, nW = act.length - nC;
  function ok(a){
    if(chip === 'crit' && a.sev !== 'crit') return false;
    if(chip === 'warn' && a.sev !== 'warn') return false;
    return lrMatch(a.text) || a.takes.some(function(t){ return lrMatch(t.text); });
  }
  var row = '<button class="lr-chip' + (chip === 'all' ? ' on' : '') + '" onclick="lrChip(\'alerts\',\'all\')">ALL</button>'
          + '<button class="lr-chip' + (chip === 'crit' ? ' on' : '') + '" onclick="lrChip(\'alerts\',\'crit\')">CRIT ' + nC + '</button>'
          + '<button class="lr-chip' + (chip === 'warn' ? ' on' : '') + '" onclick="lrChip(\'alerts\',\'warn\')">WARN ' + nW + '</button>';
  var shown = act.filter(ok);
  if(shown.length > 1) row += '<button class="lr-act" onclick="lrAckAll()">ACK ALL</button>';
  lrRow(row);
  var h = '';
  if(!shown.length)
    h += '<div class="lr-empty' + (act.length ? '' : ' ok') + '">' + (act.length ? 'nothing matches this filter'
       : '&#10003; all quiet, no active alarms') + '</div>';
  shown.forEach(function(a){ h += lrAlertCard(a, false); });
  var hist = all.filter(function(a){ return !a.active && ok(a); });
  if(hist.length){
    h += '<div class="lr-sec" onclick="LR.histOpen=!LR.histOpen;lrRender()"><span>'
       + (LR.histOpen ? '&#9662;' : '&#9656;') + ' HISTORY (' + hist.length + ')</span>'
       + (LR.histOpen && lrApi() && lrApi().rail_drop_alert_history
          ? '<span class="lr-act" onclick="event.stopPropagation();lrDropHist()">CLEAR HISTORY</span>' : '')
       + '</div>';
    if(LR.histOpen) hist.forEach(function(a){ h += lrAlertCard(a, true); });
  }
  return h;
}

function lrRenderJobs(){
  var chip = LR.chip.jobs, jobs = (LR.jobs || []);
  var nR = jobs.filter(function(j){ return !j.dead; }).length;
  var nD = jobs.filter(function(j){ return j.state === 'DONE'; }).length;
  var nF = jobs.filter(function(j){ return j.state === 'ERROR'; }).length;
  var row = '';
  [['all', 'ALL'], ['run', 'RUNNING ' + nR], ['done', 'DONE ' + nD], ['fail', 'FAILED ' + nF]].forEach(function(c){
    row += '<button class="lr-chip' + (chip === c[0] ? ' on' : '') + '" onclick="lrChip(\'jobs\',' + lrJs(c[0]) + ')">' + c[1] + '</button>';
  });
  if(nD + nF) row += '<button class="lr-act" onclick="railClearDone()" title="archive finished jobs">CLEAR &#10005;</button>';
  lrRow(row);
  var list = jobs.filter(function(j){
    if(chip === 'run' && j.dead) return false;
    if(chip === 'done' && j.state !== 'DONE') return false;
    if(chip === 'fail' && j.state !== 'ERROR') return false;
    return lrMatch(j.name) || j.steps.some(function(s){ return lrMatch(s.msg); });
  });
  var h = '';
  list.forEach(function(j){
    var open = (LR.open[j.name] != null) ? LR.open[j.name] : !j.dead;
    if(LR.q) open = true;
    h += '<div class="jobbox' + (j.dead ? ' dead' : '') + '">'
       + '<div class="jobhead" onclick="lrToggle(' + lrJs(j.name) + ',' + (open ? 'false' : 'true') + ')" title="'
       + lrAttr(lrRange(j.first, j.last)) + '">'
       + '<span class="lr-car">' + (open ? '&#9662;' : '&#9656;') + '</span>'
       + '<span class="jobname">' + lrEsc(j.name) + '</span>'
       + '<span class="lr-cnt">' + j.steps.length + '</span>'
       + '<span class="jbadge ' + lrAttr(j.state) + '">' + lrEsc(j.state) + '</span>'
       + '<button class="jobx" title="archive this job" onclick="event.stopPropagation();railDismiss(' + lrJs(j.name) + ')">&#10005;</button>'
       + '</div>';
    if(open){
      h += '<div class="jobsteps">';
      j.steps.forEach(function(s){
        if(LR.q && !lrMatch(s.msg) && !lrMatch(j.name)) return;
        h += '<div class="jobstep" title="' + lrAttr(lrWhen(s.ts)) + '"><b>' + lrEsc(s.ev) + '</b> ' + lrEsc(s.msg)
           + (s.n > 1 ? '<span class="lr-n">&times;' + s.n + '</span>' : '') + '</div>';
      });
      h += '</div>';
    }
    h += '</div>';
  });
  if(!list.length && (LR.q || chip !== 'all')) h += '<div class="lr-empty">nothing matches</div>';
  h += '<div class="rail-listen">&gt; listening for ping...'
     + '<i></i><i style="animation-delay:.15s"></i><i style="animation-delay:.30s"></i></div>';
  return h;
}

/* ---------- actions ---------- */
function lrToggle(name, open){ LR.open[name] = open; lrRender(); }
function lrPick(id){
  LR.tgt = id;
  try{ localStorage.setItem('upTarget', id); }catch(e){}
  lrRender(true);
  lrLoadTargets();
}
async function lrAck(key){
  var keys = Array.isArray(key) ? key : [key];
  var t = lrNow() + 1;
  keys.forEach(function(k){ LR.acks[k] = t; });
  lrRebuild();
  var a = lrApi();
  if(a && a.rail_ack){
    try{
      var r = JSON.parse(await a.rail_ack(JSON.stringify(keys)));
      if(r && r.ok && r.acks){ LR.acks = r.acks; lrRebuild(); }
    }catch(e){}
  }
}
function lrAckAll(){
  var chip = LR.chip.alerts;
  lrAck((LR.alerts || []).filter(function(a){
    return a.active && (chip === 'all' || a.sev === chip) && lrMatch(a.text);
  }).map(function(a){ return a.key; }));
}
async function lrDropHist(){
  var a = lrApi(); if(!a || !a.rail_drop_alert_history) return;
  var texts = (LR.alerts || []).filter(function(x){ return !x.active && !x.virgil; }).map(function(x){ return x.text; });
  try{ await a.rail_drop_alert_history(JSON.stringify(texts)); }catch(e){}
  pollRail();
}
async function lrDropJobs(names){
  if(!names.length) return;
  if(!LR.dropped) LR.dropped = {};
  (LR.jobs || []).forEach(function(j){ if(names.indexOf(j.name) >= 0) LR.dropped[j.name] = j.lastId; });
  lrRebuild();
  var a = lrApi();
  try{
    if(a && a.rail_drop_jobs) await a.rail_drop_jobs(JSON.stringify(names));
    else if(a && a.rail_dismiss) for(var i = 0; i < names.length; i++) await a.rail_dismiss(names[i]);
  }catch(e){}
  pollRail();
}
/* names kept from the v1 rail (old onclick markup + composer callers) */
function railDismiss(task){ lrDropJobs([task]); }
function railClearDone(){
  lrDropJobs((LR.jobs || []).filter(function(j){ return j.dead; }).map(function(j){ return j.name; }));
}
function buildRailTree(){}      /* v1 leftovers, replaced by lrRebuild */
function renderRailTree(){ lrRender(); }

/* ---------- feed ---------- */
async function pollRail(){
  if(!lrMount()) return;
  if(LR.polling) return;
  LR.polling = true;
  try{
    var a = lrApi(); if(!a) return;
    var lines = null, ts = [];
    if(a.rail_feed){
      var r = JSON.parse(await a.rail_feed());
      if(r && r.lines){ lines = r.lines; ts = r.ts || []; LR.acks = r.acks || {}; LR.hasStamps = true; }
    }
    if(!lines && a.lumo_feed){
      var r2 = JSON.parse(await a.lumo_feed());
      if(r2 && r2.lines){ lines = r2.lines; ts = []; LR.hasStamps = false; }
    }
    if(!lines) return;
    LR.lines = lines.map(function(t, i){ return {t:t, ts:(ts[i] == null ? null : ts[i])}; });
    lrRebuild();
  }catch(e){
    try{ (window.__errs = window.__errs || []).push('rail: ' + e.message); }catch(e2){}
  }finally{ LR.polling = false; }
}

/* ---------- uplink (one shared box, CHAT tab) ---------- */
function upNote(t, err){
  var m = document.getElementById('up-msg'); if(!m) return;
  m.textContent = t || ''; m.className = err ? 'err' : '';
}
async function lrLoadTargets(){
  var a = lrApi();
  if(a && a.uplink_targets){
    var got = false;
    try{
      var r = JSON.parse(await a.uplink_targets());
      if(r && r.targets && r.targets.length){ LR.targets = r.targets; got = true; }
    }catch(e){}
    /* booted locked: the call is refused, so the chips kept their
       placeholder (VIRGIL "offline") until a click. Retry until it lands. */
    if(!got){ clearTimeout(window.__lrTgtRetry);
      window.__lrTgtRetry = setTimeout(lrLoadTargets, 3000); }
  }
  if(!LR.targets.some(function(t){ return t.id === LR.tgt; })) LR.tgt = LR.targets[0].id;
  lrRender();
}
function upLoadTargets(){ return lrLoadTargets(); }   /* v1 name */
function upCycle(){
  var i = LR.targets.findIndex(function(x){ return x.id === LR.tgt; });
  lrPick(LR.targets[(i + 1) % LR.targets.length].id);
}
function upKey(ev){
  ev.stopPropagation();   /* keep keys away from the dock's shortcuts */
  if(ev.key === 'Enter' && !ev.shiftKey){ ev.preventDefault(); upSend(); }
}
async function upSend(){
  var inp = document.getElementById('up-in'); if(!inp || LR.busy) return;
  var text = inp.value.trim(); if(!text) return;
  var a = lrApi();
  if(!a || !a.uplink_send){ upNote('uplink not wired yet - needs a board restart', true); return; }
  var t = LR.targets.find(function(x){ return x.id === LR.tgt; });
  if(t && t.offline){ upNote(t.label + ' is offline', true); return; }
  LR.busy = true; upNote('sending...');
  try{
    var r = JSON.parse(await a.uplink_send(LR.tgt, text));
    if(r && r.ok){ inp.value = ''; lrGrow(inp); upNote(''); }
    else upNote((r && (r.error || r.msg)) || 'refused', true);
  }catch(e){ upNote('send failed: ' + e, true); }
  LR.busy = false;
  setTimeout(pollRail, 300); setTimeout(pollRail, 2500); setTimeout(pollRail, 7000);
}

/* ---------- boot / re-arm (also runs on hot reload) ---------- */
if(window.__lrTimer) clearInterval(window.__lrTimer);
window.__lrTimer = setInterval(function(){
  if(window.pywebview && window.pywebview.api) pollRail();
}, 4000);
if(window.__lrClock) clearInterval(window.__lrClock);
window.__lrClock = setInterval(function(){ if(LR.chat) lrRender(); }, 30000);   /* refresh "busy" timeouts */
if(!window.__lrSelHooks){   /* once per page, survives hot reload */
  window.__lrSelHooks = true;
  document.addEventListener('mousedown', function(ev){
    var b = document.getElementById('rail-body');
    LR.mdown = !!(b && ev.button === 0 && b.contains(ev.target));
  }, true);
  document.addEventListener('mouseup', function(){ LR.mdown = false; }, true);
  document.addEventListener('selectionchange', function(){
    if(!LR.deferred || LR.mdown) return;
    var b = document.getElementById('rail-body');
    if(b && !lrSelecting(b)) lrRender();
  });
}
lrMount();
setTimeout(lrLoadTargets, 1500);
function lumoRender(d){ /* pinned lane: telemetry arrives via pollRail */ }
"""
