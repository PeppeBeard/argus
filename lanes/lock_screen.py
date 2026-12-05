"""LOCK SCREEN - boot animation + Argus login + the host-side lock.

the owner's spec (2026-12-04): every launch plays a ~2s Red District boot
animation, then a login only Argus's own accounts pass (see
overwatch_auth.py; accounts are added with auth\\argus-user.py, which
the owner runs themself, so no password ever passes through the board or chat.
Exception: the FIRST account can be made in-app with SET UP LOCK while there
are no accounts at all - see overwatch_auth.create_first).
LOCK button in the header + 15-minute idle auto-lock. 5 free tries, then a
growing wait; every failed login raises a rail alarm.

THE LOCK IS IN THE HOST, not just on screen. gate_api(cls) wraps every
public js_api method outside OPEN so it refuses while locked: the terminal
(including SSH tabs that were already open - they stay connected but get
no input and show no output), power buttons, panel buttons, layout, rail
edits, clipboard. Monitoring, the sentry, rounds and alarms are host
threads and never stop; data() stays open so the board keeps rendering
behind the (opaque) overlay and is current the moment you unlock.

Composer wiring (all of it):
    import lock_screen
    class HostApi(term_dock.TermApi, lock_screen.AuthApi): ...
    lock_screen.gate_api(HostApi); lock_screen.gate_api(PopoutApi)
    compose(): + LOCK_CSS / LOCK_BODY / LOCK_JS
    main(): lock_screen.configure(log=blog, report=_round_report,
                                  on_lock=<close the popout>)
"""
import functools
import inspect
import json
import threading
import time

import overwatch_auth

# js_api methods that work while LOCKED. Everything else refuses.
OPEN = {
    # the lock screen itself
    "auth_state", "auth_login", "auth_lock", "auth_touch",
    # first account only; refuses once any account exists
    "auth_create_first",
    # read-only telemetry the board keeps rendering behind the lock
    "data", "board_layout", "lumo_feed", "refresh_now", "js_log", "js_beat",
    # moving/closing windows
    "win_move", "win_move_popout", "pop_in", "shutdown",
}

_CFG = {"log": print, "report": None, "on_lock": None}
_ALARM = {"last": 0.0}
ALARM_MIN_GAP_S = 10          # rail/toast at most this often for failures


def configure(log=None, report=None, on_lock=None):
    """log(msg): journal. report(msg, sev): rail+toast alarm channel.
    on_lock(): called once each time the board goes from unlocked to
    locked (button, idle, anything) - the composer closes the popout."""
    if log:
        _CFG["log"] = log
    _CFG["report"] = report
    _CFG["on_lock"] = on_lock
    threading.Thread(target=_watch, daemon=True, name="lock-watch").start()


def _log(msg):
    try:
        _CFG["log"](msg)
    except Exception:
        pass


def _alarm(msg, sev):
    fn = _CFG["report"]
    if fn is None:
        return
    threading.Thread(target=lambda: fn(msg, sev), daemon=True).start()


_WAS = {"unlocked": False}


def _edge():
    """Fire on_lock on every unlocked -> locked transition."""
    now = overwatch_auth.unlocked()
    was, _WAS["unlocked"] = _WAS["unlocked"], now
    if was and not now:
        why = overwatch_auth.state()["reason"]
        _log("lock: board LOCKED ("
             + ("first account added, lock is on" if why == "boot" else why) + ")")
        cb = _CFG["on_lock"]
        if cb:
            try:
                cb()
            except Exception as e:
                _log(f"lock: on_lock failed - {e}")


def _watch():
    while True:                       # catches the idle auto-lock
        try:
            _edge()
        except Exception:
            pass
        time.sleep(5)


class AuthApi:
    """Mixed into HostApi. These four are in OPEN."""

    def auth_state(self):
        _edge()
        return json.dumps(overwatch_auth.state())

    def auth_login(self, user, pw):
        user = str(user or "").strip()
        n0 = overwatch_auth.fails()
        ok, msg = overwatch_auth.login(user, pw)
        shown = user if overwatch_auth.valid_username(user) else "(invalid name)"
        n = overwatch_auth.fails()
        if ok:
            _WAS["unlocked"] = True
            _log(f"lock: UNLOCKED by {user}"
                 + (f" after {n0} failed tries" if n0 else ""))
        elif n == n0:                     # refused unchecked: still throttled
            _log(f"lock: login as {shown} refused while throttled")
        else:
            _log(f"lock: failed login as {shown} (fail #{n})")
            now = time.time()
            # always on the 1st failure and when the throttle kicks in
            force = n in (1, overwatch_auth.MAX_FREE_TRIES + 1)
            if force or now - _ALARM["last"] >= ALARM_MIN_GAP_S:
                _ALARM["last"] = now
                throttled = n > overwatch_auth.MAX_FREE_TRIES
                _alarm(f"failed board login as {shown} ({n} in a row"
                       + (", throttled)" if throttled else ")"),
                       "error" if throttled else "warn")
        return json.dumps({"ok": ok, "msg": msg})

    def auth_lock(self):
        overwatch_auth.lock()
        _edge()
        return json.dumps({"ok": True})

    def auth_create_first(self, user, pw):
        ok, msg = overwatch_auth.create_first(user, pw)
        if ok:
            _WAS["unlocked"] = True
            _log(f"lock: first account {str(user).strip()} created in-app, lock is ON")
        else:
            _log(f"lock: in-app account setup refused - {msg}")
        return json.dumps({"ok": ok, "msg": msg})

    def auth_touch(self):
        return json.dumps({"ok": overwatch_auth.touch()})


def _refusal(name, args):
    if name == "term_poll":           # long-poll: don't let the JS spin
        time.sleep(5)
        try:
            ver = int(json.loads(args[0] if args else "{}").get("_ver", -1))
        except Exception:
            ver = -1
        return json.dumps({"out": {}, "ver": ver})
    if name == "console_dump":
        return json.dumps({"lines": [], "next": args[0] if args else 0})
    return json.dumps({"ok": False, "locked": True, "msg": "board is locked",
                       "err": "board is locked"})


def gate(fn):
    """Decorator for one method (e.g. a new lane's HostApi method).
    gate_api() does this for every non-OPEN method of a class."""
    name = fn.__name__

    @functools.wraps(fn)
    def gated(self, *a, **k):
        if overwatch_auth.unlocked():
            return fn(self, *a, **k)
        return _refusal(name, a)
    gated.__signature__ = inspect.signature(fn)   # pywebview reads args
    gated._gated = True
    return gated


def gate_api(cls):
    """Wrap every public method (own or inherited) not in OPEN."""
    for name in dir(cls):
        if name.startswith("_") or name in OPEN:
            continue
        fn = getattr(cls, name)
        if not inspect.isfunction(fn) or getattr(fn, "_gated", False):
            continue
        setattr(cls, name, gate(fn))
    return cls


# ------------------------------------------------------------------ UI ---
LOCK_CSS = r"""
#lk { position:fixed; inset:0; z-index:99999; display:flex;
  align-items:center; justify-content:center; background-color:#050608;
  background-image:radial-gradient(ellipse at 50% 40%, rgba(60,0,18,.9), rgba(5,6,8,1) 70%);
  font-family:Consolas,monospace; color:var(--text); }
#lk[hidden] { display:none; }
#lk::after { content:''; position:absolute; inset:0; pointer-events:none;
  background:repeating-linear-gradient(0deg, rgba(255,0,60,.05) 0 1px, transparent 1px 3px);
  animation:lkscan 6s linear infinite; }
@keyframes lkscan { from { background-position:0 0; } to { background-position:0 120px; } }
#lk .lkbox { position:relative; z-index:1; width:300px; text-align:center; }
#lk .lklogo { font-size:22px; letter-spacing:8px; color:var(--red); font-weight:bold;
  text-shadow:0 0 12px rgba(255,0,60,.8); }
#lk .lklogo span { color:var(--text); }
#lk .lksub { font-size:9px; letter-spacing:4px; color:var(--dim); margin:6px 0 18px; }
#lk .lkbar { height:2px; background:rgba(255,0,60,.15); overflow:hidden; margin:0 20px; }
#lk .lkbar i { display:block; height:100%; width:0; background:var(--red);
  box-shadow:0 0 8px var(--red); animation:lkfill 1.8s cubic-bezier(.7,0,.3,1) forwards; }
@keyframes lkfill { to { width:100%; } }
#lk .lkboot { font-size:9px; color:var(--dim); margin-top:10px; height:12px; letter-spacing:1px; }
#lk.splash .lklogo { animation:lkglitch 1.8s steps(1) 1; }
@keyframes lkglitch { 0%{opacity:0} 8%{opacity:1;transform:translateX(-3px)}
  12%{transform:translateX(3px);color:var(--pink)} 16%{transform:none;color:var(--red)}
  55%{opacity:.6} 58%{opacity:1} 100%{opacity:1} }
#lk form { display:none; margin-top:4px; }
#lk.login form { display:block; animation:lkin .35s ease-out; }
#lk.login .lkbar, #lk.login .lkboot { display:none; }
@keyframes lkin { from { opacity:0; transform:translateY(6px); } to { opacity:1; transform:none; } }
#lk input { display:block; width:100%; box-sizing:border-box; margin:0 0 8px;
  background:rgba(255,0,60,.06); border:1px solid var(--border); color:var(--text);
  font-family:inherit; font-size:12px; padding:7px 9px; outline:none; letter-spacing:1px; }
#lk input:focus { border-color:var(--red); box-shadow:0 0 8px rgba(255,0,60,.45); }
#lk button.lkgo { width:100%; background:none; border:1px solid var(--red); color:var(--red);
  font-family:inherit; font-size:11px; letter-spacing:4px; padding:7px; cursor:pointer; }
#lk button.lkgo:hover { color:#fff; background:rgba(255,0,60,.18); box-shadow:0 0 10px rgba(255,0,60,.6); }
#lk .lkmsg { min-height:14px; font-size:10px; margin-top:8px; color:var(--dim); }
#lk .lkmsg.err { color:var(--red); }
#lk.shake .lkbox { animation:lkshake .3s; }
@keyframes lkshake { 25%{transform:translateX(-6px)} 75%{transform:translateX(6px)} }
#lkwarn { position:fixed; left:0; right:0; bottom:0; z-index:99998; padding:5px 10px;
  background:rgba(255,0,60,.92); color:#fff; font:bold 11px Consolas,monospace;
  letter-spacing:1px; text-align:center; animation:lkpulse 1.6s ease-in-out infinite; }
#lkwarn b { font-weight:normal; background:rgba(0,0,0,.35); padding:1px 5px; user-select:text; }
#lkwarn button { font:bold 11px Consolas,monospace; letter-spacing:1px; margin:0 8px;
  background:#fff; color:#b0002a; border:0; padding:2px 8px; cursor:pointer; }
#lkwarn button:hover { background:#000; color:#fff; }
#lksetup { position:fixed; inset:0; z-index:99999; display:flex; align-items:center;
  justify-content:center; background:rgba(5,6,8,.82); font-family:Consolas,monospace; }
#lksetup[hidden] { display:none; }
#lksetup form { width:300px; padding:18px; border:1px solid var(--red);
  background:rgba(12,4,8,.96); box-shadow:0 0 24px rgba(255,0,60,.35); }
#lksetup .lsh { color:var(--red); letter-spacing:4px; font-size:12px; margin-bottom:6px; }
#lksetup .lsn { color:var(--dim); font-size:10px; line-height:14px; margin-bottom:12px; }
#lksetup input { display:block; width:100%; box-sizing:border-box; margin:0 0 8px;
  background:rgba(255,0,60,.06); border:1px solid var(--border); color:var(--text);
  font-family:inherit; font-size:12px; padding:7px 9px; outline:none; }
#lksetup input:focus { border-color:var(--red); }
#lksetup .lsb { display:flex; gap:8px; }
#lksetup .lsb button { flex:1; background:none; border:1px solid var(--red); color:var(--red);
  font-family:inherit; font-size:11px; letter-spacing:3px; padding:7px; cursor:pointer; }
#lksetup .lsb button:hover { color:#fff; background:rgba(255,0,60,.18); }
#lksetup .lsm { min-height:14px; font-size:10px; margin-top:8px; color:var(--red); }
@keyframes lkpulse { 50% { background:rgba(150,0,35,.92); } }
#lk .lknote { font-size:10px; color:var(--yellow); line-height:15px; margin-top:6px; }
"""

LOCK_BODY = r"""
<div id="lk" class="splash">
  <div class="lkbox">
    <div class="lklogo">ARGUS <span>HUD</span></div>
    <div class="lksub">RED DISTRICT &middot; FLEET CONTROL</div>
    <div class="lkbar"><i></i></div>
    <div class="lkboot" id="lkboot">&gt; waking the board</div>
    <form id="lkform" autocomplete="off" onsubmit="lkLogin(event)">
      <input id="lkuser" placeholder="USERNAME" spellcheck="false" maxlength="32">
      <input id="lkpass" type="password" placeholder="PASSWORD" maxlength="256">
      <button class="lkgo" type="submit">UNLOCK</button>
      <div class="lkmsg" id="lkmsg"></div>
    </form>
  </div>
</div>
"""

LOCK_JS = r"""
/* ==== LOCK SCREEN (boot animation + Argus login) - lock_screen.py ==== */
const LK = { unlocked:false, splashDone:false, ready:false, touchAt:0, pendingTd:null };
const _lkTdInit = (typeof tdInit === 'function') ? tdInit : null;
/* the dock terminal starts only once unlocked */
window.tdInit = function(a, b){
  if(!LK.unlocked){ LK.pendingTd = [a, b]; return; }
  if(_lkTdInit) return _lkTdInit(a, b);
};
function lkEl(){ return document.getElementById('lk'); }
/* everything behind the overlay is inert while locked (no Tab-to-button) */
function lkInert(on){
  for(const e of document.body.children){
    if(e.id !== 'lk' && e.tagName !== 'SCRIPT'){ try{ e.inert = on; }catch(x){} }
  }
}
function lkMsg(t, err){ const m = document.getElementById('lkmsg');
  if(m){ m.textContent = t || ''; m.className = 'lkmsg' + (err ? ' err' : ''); } }
function lkShowLogin(note){
  const el = lkEl(); if(!el) return;
  try{ if(document.activeElement) document.activeElement.blur(); }catch(e){}
  lkInert(true);
  el.hidden = false; el.className = 'login';
  const n = document.getElementById('lknote'); if(n) n.remove();
  if(note){ const d = document.createElement('div'); d.id = 'lknote';
    d.className = 'lknote'; d.innerHTML = note;
    document.getElementById('lkform').appendChild(d); }
  setTimeout(function(){ const u = document.getElementById('lkuser');
    if(u && !u.value) u.focus(); else { const p = document.getElementById('lkpass'); if(p) p.focus(); } }, 60);
}
function lkOpen(){
  LK.unlocked = true;
  lkInert(false);
  const el = lkEl(); if(el) el.hidden = true;
  const p = document.getElementById('lkpass'); if(p) p.value = '';
  lkMsg('');
  if(LK.pendingTd && _lkTdInit){ const a = LK.pendingTd; LK.pendingTd = null; _lkTdInit(a[0], a[1]); }
}
function lkNote(s){
  if(s.accounts === 'bad') return '%APPDATA%\\Argus\\auth\\users.json is unreadable, so the board stays locked.<br>'
    + 'Move it aside and run argus-user.py add again.';
  if(s.reason === 'idle') return 'Locked after ' + Math.round(s.idle_lock_s / 60) + ' idle minutes.';
  return '';
}
async function lkSync(){
  if(!LK.ready || !LK.splashDone) return;
  let s;
  try{ s = JSON.parse(await window.pywebview.api.auth_state()); }catch(e){ return; }
  LK.acc = s.accounts;
  lkWarn(s.accounts === 'none');
  if(s.unlocked){ if(!LK.unlocked || !lkEl().hidden) lkOpen(); return; }
  if(LK.unlocked || lkEl().hidden || lkEl().className !== 'login'){
    LK.unlocked = false;
    lkShowLogin(lkNote(s));
  }
  if(s.wait) lkMsg('too many tries - wait ' + s.wait + 's', true);
}
async function lkLogin(ev){
  if(ev) ev.preventDefault();
  const u = document.getElementById('lkuser').value.trim();
  const p = document.getElementById('lkpass').value;
  if(!u || !p){ lkMsg('username and password', true); return; }
  lkMsg('checking...');
  let r;
  try{ r = JSON.parse(await window.pywebview.api.auth_login(u, p)); }
  catch(e){ r = { ok:false, msg:'bridge error' }; }
  if(r.ok){ LK.touchAt = Date.now(); lkOpen(); return; }
  document.getElementById('lkpass').value = '';
  lkMsg(r.msg || 'refused', true);
  const el = lkEl(); el.classList.add('shake');
  setTimeout(function(){ el.classList.remove('shake'); }, 320);
}
/* no accounts yet = lock is OFF: say so loudly instead of locking him out */
function lkWarn(on){
  let w = document.getElementById('lkwarn');
  if(!on){ if(w) w.remove(); return; }
  if(w) return;
  w = document.createElement('div'); w.id = 'lkwarn';
  /* 0.1.2 bug: '\\a' was written '\a' here, JS ate the backslash and the
     banner said "authargus-user.py". */
  w.innerHTML = '&#9888; BOARD LOCK IS OFF: no Argus accounts yet. '
    + '<button type="button" onclick="lkSetupOpen()">SET UP LOCK</button>'
    + 'or in a terminal in the Argus app folder: <b>python auth\\argus-user.py add &lt;name&gt;</b>';
  document.body.appendChild(w);
}
/* first account, in-app (host refuses once any account exists) */
function lkSetupOpen(){
  let m = document.getElementById('lksetup');
  if(!m){
    m = document.createElement('div'); m.id = 'lksetup';
    m.innerHTML = '<form autocomplete="off" onsubmit="lkSetupGo(event)">'
      + '<div class="lsh">SET UP BOARD LOCK</div>'
      + '<div class="lsn">Creates the first Argus account. After this the board asks for it at '
      + 'launch and after 15 idle minutes. More accounts: auth\\argus-user.py.</div>'
      + '<input id="lsuser" placeholder="USERNAME" spellcheck="false" maxlength="32">'
      + '<input id="lspass" type="password" placeholder="PASSWORD (8+)" maxlength="256">'
      + '<input id="lspass2" type="password" placeholder="AGAIN" maxlength="256">'
      + '<div class="lsb"><button type="submit">CREATE</button>'
      + '<button type="button" onclick="lkSetupClose()">CANCEL</button></div>'
      + '<div class="lsm" id="lsmsg"></div></form>';
    document.body.appendChild(m);
  }
  m.hidden = false;
  setTimeout(function(){ const u = document.getElementById('lsuser'); if(u) u.focus(); }, 30);
}
function lkSetupClose(){
  const m = document.getElementById('lksetup'); if(!m) return;
  ['lspass','lspass2'].forEach(function(i){ const e = document.getElementById(i); if(e) e.value = ''; });
  m.hidden = true;
}
async function lkSetupGo(ev){
  if(ev) ev.preventDefault();
  const msg = document.getElementById('lsmsg');
  const u = document.getElementById('lsuser').value.trim();
  const p = document.getElementById('lspass').value;
  if(p !== document.getElementById('lspass2').value){ msg.textContent = "passwords don't match"; return; }
  if(p.length < 8){ msg.textContent = 'at least 8 characters'; return; }
  msg.textContent = 'creating...';
  let r;
  try{ r = JSON.parse(await window.pywebview.api.auth_create_first(u, p)); }
  catch(e){ r = { ok:false, msg:'bridge error' }; }
  if(!r.ok){ msg.textContent = r.msg || 'refused'; return; }
  lkSetupClose();
  LK.acc = 'ok'; LK.unlocked = true; LK.touchAt = Date.now();
  lkWarn(false);
}
async function lkLock(){
  if(LK.acc === 'none'){ lkWarn(false); setTimeout(function(){ lkWarn(true); }, 150); return; }
  try{ await window.pywebview.api.auth_lock(); }catch(e){}
  LK.unlocked = false; lkShowLogin('');
}
function lkTouch(){
  if(!LK.unlocked) return;
  const now = Date.now();
  if(now - LK.touchAt < 30000) return;       /* at most twice a minute */
  LK.touchAt = now;
  try{ window.pywebview.api.auth_touch(); }catch(e){}
}
['mousemove','mousedown','keydown','wheel'].forEach(function(t){
  window.addEventListener(t, lkTouch, { passive:true, capture:true });
});
(function lkBoot(){
  lkInert(true);
  const steps = ['> waking the board', '> sentry on duty', '> lanes reporting', '> identify yourself'];
  steps.forEach(function(t, i){ setTimeout(function(){
    const b = document.getElementById('lkboot'); if(b) b.textContent = t; }, i * 450); });
  setTimeout(function(){ LK.splashDone = true; lkSync(); }, 1900);
  /* LOCK button in the header, beside LAYOUT */
  const hb = document.querySelector('#v2hdr .hbtns');
  if(hb && !document.getElementById('v2lock')){
    const b = document.createElement('button');
    b.id = 'v2lock'; b.className = 'hbtn'; b.textContent = 'LOCK';
    b.title = 'lock the board (monitoring keeps running)';
    b.onclick = lkLock; hb.insertBefore(b, hb.firstChild);
  }
})();
window.addEventListener('pywebviewready', function(){
  LK.ready = true; lkSync();
  setInterval(lkSync, 5000);                 /* catches the idle auto-lock */
});
/* bridge already up before this script ran (rare): don't wait forever */
setTimeout(function(){ if(!LK.ready && window.pywebview && window.pywebview.api
  && window.pywebview.api.auth_state){ LK.ready = true; lkSync(); setInterval(lkSync, 5000); } }, 2500);
"""
