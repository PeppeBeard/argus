"""COUNTDOWN - days left until the dates you list in config.json.

Sample community lane, scaffolded with scripts/new-lane.py and kept as the
worked example for docs/lanes/AUTHORING.md. Manifest: lanes/countdown.lane.json.

Settings (%APPDATA%\\Argus\\config.json):
    "lane_settings": {"countdown": {
        "events": [{"name": "Trip", "date": "2027-03-01"}],
        "keep_past_days": 7}}

Events are personal, so a locked board shows an empty tile. The SHOW PAST
button goes through lane_cmd('countdown', ...) to command() below; its
state lives in this module, so it resets when the file is saved (hot
reload) or the board restarts. That is fine for a view toggle.
"""
import datetime as _dt
import importlib
import json

import argus_config as _cfg
import lane_layout
importlib.reload(lane_layout)       # shared tile look: edits apply on the next save
import overwatch_auth

LANE_ID = "countdown"
TITLE = "COUNTDOWN"
RENDER_FN = "render_countdown"
COLLECT_KEYS = ["countdown_locked", "countdown_events", "countdown_show_past",
                "countdown_bad"]
CONSUME_KEYS = []

MAX_EVENTS = 40
_STATE = {"show_past": False}


def _unlocked():
    try:
        return bool(overwatch_auth.unlocked())
    except Exception:
        return False


def _settings():
    s = (_cfg.get("lane_settings") or {}).get(LANE_ID) or {}
    return s if isinstance(s, dict) else {}


def _events(today):
    """[(days_left, name, iso_date)] from settings, plus a count of entries
    that could not be read (shown on the tile so a typo is not silent)."""
    s = _settings()
    try:
        keep = max(0, min(365, int(s.get("keep_past_days", 7))))
    except (TypeError, ValueError):
        keep = 7
    out, bad = [], 0
    for e in (s.get("events") or [])[:MAX_EVENTS]:
        try:
            day = _dt.date.fromisoformat(str(e.get("date", ""))[:10])
            name = " ".join(str(e.get("name") or "").split())[:40] or "(unnamed)"
        except (AttributeError, ValueError):
            bad += 1
            continue
        left = (day - today).days
        if left >= -keep:
            out.append({"name": name, "date": day.isoformat(), "days": left})
    out.sort(key=lambda x: x["days"])
    return out, bad


def collect(ctx=None):
    if not _unlocked():
        return {"countdown_locked": True, "countdown_events": [],
                "countdown_show_past": False, "countdown_bad": 0}
    evs, bad = _events(_dt.date.today())
    if not _STATE["show_past"]:
        evs = [e for e in evs if e["days"] >= 0]
    return {"countdown_locked": False, "countdown_events": evs,
            "countdown_show_past": _STATE["show_past"], "countdown_bad": bad}


def command(cmd, *_):
    """{"op": "toggle_past"} - the only op."""
    if not _unlocked():
        return {"ok": False, "msg": "board is locked"}
    try:
        req = json.loads(cmd)
    except ValueError:
        return {"ok": False, "msg": "bad request"}
    if not isinstance(req, dict) or req.get("op") != "toggle_past":
        return {"ok": False, "msg": "unknown op"}
    _STATE["show_past"] = not _STATE["show_past"]
    return {"ok": True, "msg": "", "show_past": _STATE["show_past"]}


CSS = lane_layout.css("#lcountdown") + """
#lcountdown .cd-empty { color:var(--dim); font-size:11px; padding:6px 2px; }
#lcountdown .cd-msg { font-size:10px; color:var(--yellow); min-height:12px; }
#lcountdown .cd-row { display:flex; align-items:baseline; gap:8px; padding:5px 8px;
  margin:0 0 4px 0; background:rgba(10,4,8,.78); border:1px solid var(--border);
  border-left:3px solid var(--purple); }
#lcountdown .cd-row.soon { border-left-color:var(--yellow); }
#lcountdown .cd-row.today { border-left-color:var(--red); }
#lcountdown .cd-row.past { opacity:.5; }
#lcountdown .cd-name { flex:1 1 auto; min-width:0; font-size:12px;
  overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#lcountdown .cd-date { font-size:10px; color:var(--dim); }
#lcountdown .cd-days { font-size:13px; min-width:52px; text-align:right; }
#lcountdown .cd-btns button { font:inherit; font-size:10px; letter-spacing:1px;
  padding:2px 6px; margin-top:4px; background:transparent; color:var(--dim);
  border:1px solid var(--border); cursor:pointer; }
#lcountdown .cd-btns button:hover { color:var(--red); border-color:var(--red); }
"""

BODY_HTML = '<div id="lcountdown">&gt; loading...</div>'

RENDER_JS = r"""
/* COUNTDOWN - every global starts with cd / CD (hot-reload safe). */
var CD = CD || { msg: '', last: null };

function cdMount(){
  var root = document.getElementById('lcountdown');
  if(!root) return null;
  var body = document.getElementById('lcountdown-body');
  if(body) return body;
  root.textContent = '';
  var msg = document.createElement('div');
  msg.className = 'cd-msg';
  msg.id = 'lcountdown-msg';
  body = document.createElement('div');
  body.id = 'lcountdown-body';
  var btns = document.createElement('div');
  btns.className = 'cd-btns';
  var past = document.createElement('button');
  past.id = 'lcountdown-past';
  past.textContent = 'SHOW PAST';
  past.addEventListener('click', function(){ cdAct('toggle_past'); });
  btns.appendChild(past);
  root.appendChild(msg);
  root.appendChild(body);
  root.appendChild(btns);
  return body;
}

function cdDays(n){
  if(n === 0) return 'TODAY';
  if(n === 1) return '1 DAY';
  if(n === -1) return '1 DAY AGO';
  return n > 0 ? n + ' DAYS' : (-n) + ' DAYS AGO';
}

function render_countdown(d){
  var body = cdMount();
  if(!body) return;
  CD.last = d;
  var msg = document.getElementById('lcountdown-msg');
  if(msg) msg.textContent = CD.msg;
  var n = (d && d.countdown) || {};
  if(n._err){
    laneSetHtml(body, '<div class="cd-empty">&gt; lane error: ' + esc(n._err) + '</div>');
    return;
  }
  if(n.countdown_locked){
    laneSetHtml(body, '<div class="cd-empty">&gt; locked</div>');
    return;
  }
  var past = document.getElementById('lcountdown-past');
  if(past) past.textContent = n.countdown_show_past ? 'HIDE PAST' : 'SHOW PAST';
  var evs = n.countdown_events || [];
  var h = '';
  if(n.countdown_bad){
    h += '<div class="cd-msg">' + esc(n.countdown_bad)
      + ' event(s) in lane_settings could not be read (date must be YYYY-MM-DD)</div>';
  }
  var next = null;
  for(var i = 0; i < evs.length; i++){ if(evs[i].days >= 0){ next = evs[i]; break; } }
  h += '<div class="hero-row">'
    + heroHtml({ num: next ? esc(next.days) : '--', unit: next ? 'd' : '',
                 lab: next ? 'NEXT: ' + esc(next.name) : 'NOTHING AHEAD',
                 alert: !!next && next.days <= 1 })
    + heroHtml({ num: esc(evs.filter(function(e){ return e.days >= 0; }).length), lab: 'AHEAD' })
    + '</div>';
  h += '<div class="grp">DATES</div>';
  if(!evs.length){
    h += '<div class="cd-empty">&gt; no dates yet. Add "lane_settings": {"countdown": '
      + '{"events": [{"name": "Trip", "date": "YYYY-MM-DD"}]}} to config.json.</div>';
  }
  for(var j = 0; j < evs.length; j++){
    var e = evs[j];
    var cls = e.days < 0 ? 'past' : e.days === 0 ? 'today' : e.days <= 7 ? 'soon' : '';
    h += '<div class="cd-row ' + cls + '"><span class="cd-name">' + esc(e.name)
      + '</span><span class="cd-date">' + esc(e.date) + '</span>'
      + '<span class="cd-days">' + cdDays(e.days) + '</span></div>';
  }
  laneSetHtml(body, h);
}

async function cdAct(op){
  var r;
  try{
    if(!window.pywebview || !window.pywebview.api || !window.pywebview.api.lane_cmd)
      throw new Error('board needs a restart to enable lane buttons');
    r = JSON.parse(await window.pywebview.api.lane_cmd('countdown', JSON.stringify({op: op})));
  }catch(e){ r = { ok: false, msg: String(e && e.message || e) }; }
  CD.msg = r.ok ? '' : ('✖ ' + (r.msg || 'failed'));
  if(r.ok && CD.last && CD.last.countdown) CD.last.countdown.countdown_show_past = r.show_past;
  if(CD.last) render_countdown(CD.last);
}
"""
