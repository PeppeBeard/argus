"""G.R.I.P.E. BOARD - "Generally Reasonable Ideas, Please Execute". VIRGIL's to-do list.

Every item is grounded: it comes from a real rulebook alarm (VIRGIL words
the "what to do", the alarm itself is shown as WHY) or from the owner's own
/gripe <text> in VIRGIL's chat. Tick DONE or DISMISS here. Storage and the
grounding rules live in gripe_store.py; the list is private
(%APPDATA%\\Argus\\gripe.json). Locked board = empty tile, buttons refused.
Hot-addable: listed in manifest.py, no composer change.
"""
import importlib
import json

import lane_layout
importlib.reload(lane_layout)
import gripe_store
importlib.reload(gripe_store)

import overwatch_auth

LANE_ID = "gripe"
TITLE = "G.R.I.P.E. BOARD"
RENDER_FN = "render_gripe"
COLLECT_KEYS = ["gripe_items", "gripe_locked"]
CONSUME_KEYS = []


def _unlocked():
    try:
        return bool(overwatch_auth.unlocked())
    except Exception:
        return False


def collect(ctx=None):
    if not _unlocked():
        return {"gripe_items": [], "gripe_locked": True}
    its = gripe_store.items()
    keep = ("id", "src", "sev", "text", "why", "ts", "last", "seen", "state",
            "closed", "resolved")
    its = [{k: i.get(k) for k in keep} for i in its]
    its.sort(key=lambda i: i.get("closed") or i.get("last") or "", reverse=True)
    its.sort(key=lambda i: (i["state"] != "open",
                            {"ERROR": 0, "WARN": 1}.get(i.get("sev"), 2)))
    return {"gripe_items": its[:80], "gripe_locked": False}


def command(cmd, *_):
    """{"op": "done"|"dismiss"|"reopen", "id": "..."} or {"op": "clear"}."""
    if not _unlocked():
        return {"ok": False, "msg": "board is locked"}
    try:
        req = json.loads(cmd)
    except Exception:
        return {"ok": False, "msg": "bad request"}
    if not isinstance(req, dict):
        return {"ok": False, "msg": "bad request"}
    op = req.get("op")
    if op == "clear":
        n = gripe_store.clear_closed()
        return {"ok": True, "msg": f"cleared {n}"}
    state = {"done": "done", "dismiss": "dismissed", "reopen": "open"}.get(op)
    if not state:
        return {"ok": False, "msg": "unknown op"}
    iid = str(req.get("id", ""))[:16]
    if not gripe_store.set_state(iid, state):
        return {"ok": False, "msg": "no such item"}
    return {"ok": True, "msg": state}


CSS = lane_layout.css("#lgripe") + """
#lgripe .gp-empty { color:var(--dim); font-size:11px; padding:6px 2px; }
#lgripe .gp-item { display:flex; gap:8px; align-items:flex-start; padding:6px 8px;
  margin:0 0 5px 0; background:rgba(10,4,8,.78); border:1px solid var(--border);
  border-left:3px solid var(--dim); }
#lgripe .gp-item.ERROR { border-left-color:var(--red); }
#lgripe .gp-item.WARN { border-left-color:var(--yellow); }
#lgripe .gp-item.INFO { border-left-color:var(--purple); }
#lgripe .gp-main { flex:1 1 auto; min-width:0; }
#lgripe .gp-text { font-size:12px; line-height:1.35; }
#lgripe .gp-why { font-size:10px; color:var(--dim); margin-top:2px;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#lgripe .gp-btns { display:flex; gap:4px; flex:0 0 auto; }
#lgripe .gp-btns button { font:inherit; font-size:10px; letter-spacing:1px;
  padding:2px 6px; background:transparent; color:var(--dim);
  border:1px solid var(--border); cursor:pointer; }
#lgripe .gp-btns button:hover { color:var(--red); border-color:var(--red); }
#lgripe .gp-closed .gp-item { opacity:.5; }
#lgripe .gp-closed .gp-text { text-decoration:line-through; }
#lgripe .gp-self { display:inline-block; font-size:8px; letter-spacing:.8px; line-height:11px;
                  text-transform:uppercase; padding:0 4px; margin-right:5px; border-radius:3px;
                  border:1px solid var(--purple); color:var(--purple); vertical-align:1px; }
#lgripe .gp-msg { font-size:10px; color:var(--yellow); min-height:12px; }
"""

BODY_HTML = '<div id="lgripe"><div id="lgripe-body">&gt; VIRGIL is thinking of chores...</div></div>'

RENDER_JS = r"""
const GRIPES = { msg: '', showClosed: false };
function gripeAgo(iso){
  if(!iso) return '';
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if(!(s >= 0)) return '';
  if(s < 90) return 'just now';
  if(s < 5400) return Math.round(s / 60) + 'm ago';
  if(s < 129600) return Math.round(s / 3600) + 'h ago';
  return Math.round(s / 86400) + 'd ago';
}
function gripeItem(i, closed){
  const why = (closed && i.resolved) ? esc(i.resolved)
    : i.src === 'owner' ? 'you added it'
    : 'because: ' + esc(i.why) + (i.seen > 1 ? ' · seen ' + i.seen + 'x' : '');
  const btns = closed
    ? '<button onclick="gripeAct(\'reopen\',\'' + esc(i.id) + '\')">REOPEN</button>'
    : '<button onclick="gripeAct(\'done\',\'' + esc(i.id) + '\')">DONE</button>'
      + '<button onclick="gripeAct(\'dismiss\',\'' + esc(i.id) + '\')">NAH</button>';
  return '<div class="gp-item ' + esc(i.sev || 'INFO') + '"><div class="gp-main">'
    + '<div class="gp-text">' + (i.src === 'self' ? '<span class="gp-self" title="found by the VIRGIL self-check">self</span>' : '')
    + esc(i.text) + '</div>'
    + '<div class="gp-why">' + why + ' · ' + gripeAgo(closed ? i.closed : i.last) + '</div>'
    + '</div><div class="gp-btns">' + btns + '</div></div>';
}
function render_gripe(d){
  const el = document.getElementById('lgripe-body');
  if(!el) return;
  const n = (d && d.gripe) || {};
  if(n._err){ el.innerHTML = '<div class="gp-empty">&gt; lane error: ' + esc(n._err) + '</div>'; return; }
  if(n.gripe_locked){ laneSetHtml(el, '<div class="gp-empty">&gt; locked</div>'); return; }
  const its = n.gripe_items || [];
  const open = its.filter(function(i){ return i.state === 'open'; });
  const closed = its.filter(function(i){ return i.state !== 'open'; });
  const hot = open.filter(function(i){ return i.sev === 'ERROR'; }).length;
  let h = '<div class="hero-row">'
    + heroHtml({ num: String(open.length), lab: 'OPEN', alert: hot > 0 })
    + heroHtml({ num: String(closed.length), lab: 'DONE / NAH (7D)' }) + '</div>';
  h += '<div class="gp-msg">' + esc(GRIPES.msg) + '</div>';
  h += '<div class="grp">GENERALLY REASONABLE IDEAS, PLEASE EXECUTE</div>';
  h += open.length ? open.map(function(i){ return gripeItem(i, false); }).join('')
    : '<div class="gp-empty">&gt; nothing requires your attention, sir. Alarms land here with what to do. /gripe &lt;text&gt; in VIRGIL\'s chat adds your own.</div>';
  if(closed.length){
    h += '<div class="grp" style="cursor:pointer" onclick="GRIPES.showClosed=!GRIPES.showClosed;gripePoke()">'
      + (GRIPES.showClosed ? 'HIDE' : 'SHOW') + ' CLOSED (' + closed.length + ')</div>';
    if(GRIPES.showClosed){
      h += '<div class="gp-closed">' + closed.map(function(i){ return gripeItem(i, true); }).join('')
        + '</div><div class="gp-btns"><button onclick="gripeAct(\'clear\',\'\')">CLEAR CLOSED</button></div>';
    }
  }
  window.__gripeLast = d;
  laneSetHtml(el, h);
}
function gripePoke(){ if(window.__gripeLast) render_gripe(window.__gripeLast); }
async function gripeAct(op, id){
  let r;
  try{
    if(!window.pywebview || !window.pywebview.api || !window.pywebview.api.lane_cmd)
      throw new Error('board needs a restart to enable lane buttons');
    r = JSON.parse(await window.pywebview.api.lane_cmd('gripe', JSON.stringify({op: op, id: id})));
  }catch(e){ r = { ok: false, msg: String(e && e.message || e) }; }
  GRIPES.msg = r.ok ? '' : ('✖ ' + (r.msg || 'failed'));
  if(r.ok && window.__gripeLast){       /* show it now, the 2s pulse confirms */
    const n = window.__gripeLast.gripe || {};
    for(const i of n.gripe_items || []){
      if(i.id === id) i.state = {done:'done', dismiss:'dismissed', reopen:'open'}[op] || i.state;
    }
    if(op === 'clear') n.gripe_items = (n.gripe_items || []).filter(function(i){ return i.state === 'open'; });
  }
  gripePoke();
}
"""
