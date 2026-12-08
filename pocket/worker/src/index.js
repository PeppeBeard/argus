// argus-pocket: read-only phone view of an Argus board.
//
// Every Argus user deploys their OWN copy of this Worker to their OWN
// Cloudflare account through the board's guided setup (POCKET -> SET UP).
// Nothing in here names an account, a URL or a person.
//
//   GET  /                   the phone page (static, no data in it)
//   GET  /manifest.webmanifest, /icon.svg
//   GET  /snap               Bearer <device token>. The latest snapshot.
//   POST /push               Bearer PUSH_TOKEN. The board's snapshot.
//   POST /admin/devices      Bearer PUSH_TOKEN. {op:add|revoke|list}
//   GET  /health             {"ok":true}, no data.
//
// READ-ONLY by design: no route here reaches the board. The board pushes,
// the phone reads, nothing flows back down.
//
// KV free tier: 1,000 writes/day, 1,000 list()/day. This Worker NEVER
// calls list(). Two fixed keys:
//   "snap"     one put per board push (the board caps itself at 600/day)
//   "devices"  {sha256(token): {name, at}}, written only on pair/revoke
// Device tokens are never stored, only their SHA-256.

const MAX_PUSH = 32 * 1024;
const MAX_DEVICES = 10;
const STATES = new Set(["ok", "warn", "down", "err", "off"]);
const SEVS = new Set(["warn", "error", "info"]);

function eq(a, b) {
  a = String(a || ""); b = String(b || "");
  if (!a || !b || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

const SEC = {
  "cache-control": "no-store",
  "x-content-type-options": "nosniff",
  "referrer-policy": "no-referrer",
  "x-frame-options": "DENY",
};

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status, headers: Object.assign({ "content-type": "application/json" }, SEC),
  });
}

function bearer(req) {
  const a = req.headers.get("authorization") || "";
  return a.startsWith("Bearer ") ? a.slice(7).trim() : "";
}

async function sha256(s) {
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function str(s, n) {
  s = String(s == null ? "" : s).replace(/[\u0000-\u001f\u007f]+/g, " ").trim();
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

function num(v) {
  if (v === null || v === undefined || v === "" || typeof v === "boolean") return null;
  const n = Number(v);
  return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
}

// Defence in depth: the board already sends only allowlisted fields. The
// Worker rebuilds the object field by field anyway, so a bug on the board
// side can never widen what a phone sees.
function clean(s) {
  if (!s || typeof s !== "object" || s.v !== 1) return null;
  const b = s.board || {};
  const out = {
    v: 1,
    ts: num(s.ts),
    board: { name: str(b.name, 40), up_s: num(b.up_s), version: str(b.version, 30) },
    tiles: [], alarms: [], virgil: null,
  };
  if (!out.ts) return null;
  for (const t of (Array.isArray(s.tiles) ? s.tiles : []).slice(0, 24)) {
    if (!t || typeof t !== "object") continue;
    out.tiles.push({
      id: str(t.id, 32), label: str(t.label, 40),
      state: STATES.has(t.state) ? t.state : "off", up_s: num(t.up_s),
    });
  }
  for (const a of (Array.isArray(s.alarms) ? s.alarms : []).slice(0, 10)) {
    if (!a || typeof a !== "object") continue;
    out.alarms.push({
      sev: SEVS.has(a.sev) ? a.sev : "warn", text: str(a.text, 200), at: num(a.at),
      acked: !!a.acked, cleared: !!a.cleared,
    });
  }
  if (s.virgil && typeof s.virgil === "object" && s.virgil.line) {
    out.virgil = { line: str(s.virgil.line, 280), at: num(s.virgil.at) };
  }
  return out;
}

async function readDevices(env) {
  try { const v = await env.POCKET.get("devices"); return v ? JSON.parse(v) : {}; }
  catch (_) { return {}; }
}

async function push(req, env) {
  if (!eq(bearer(req), env.PUSH_TOKEN)) return json({ ok: false, err: "forbidden" }, 403);
  const body = await req.text();
  if (body.length > MAX_PUSH) return json({ ok: false, err: "too big" }, 413);
  let s;
  try { s = clean(JSON.parse(body)); } catch (_) { s = null; }
  if (!s) return json({ ok: false, err: "bad snapshot" }, 400);
  s.rx = Math.floor(Date.now() / 1000);
  await env.POCKET.put("snap", JSON.stringify(s));
  return json({ ok: true });
}

async function admin(req, env) {
  if (!eq(bearer(req), env.PUSH_TOKEN)) return json({ ok: false, err: "forbidden" }, 403);
  let b;
  try { b = await req.json(); } catch (_) { return json({ ok: false, err: "bad json" }, 400); }
  const devs = await readDevices(env);
  const list = () => Object.entries(devs).map(([h, d]) =>
    ({ id: h.slice(0, 12), name: d.name, at: d.at }));
  if (b.op === "list") return json({ ok: true, devices: list() });
  if (b.op === "add") {
    const h = String(b.hash || "").toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(h)) return json({ ok: false, err: "bad hash" }, 400);
    if (Object.keys(devs).length >= MAX_DEVICES && !devs[h]) {
      return json({ ok: false, err: `at most ${MAX_DEVICES} devices; revoke one first` }, 409);
    }
    devs[h] = { name: str(b.name || "phone", 40), at: Math.floor(Date.now() / 1000) };
  } else if (b.op === "revoke") {
    const id = String(b.id || "").toLowerCase();
    const hit = Object.keys(devs).filter((h) => id.length >= 12 && h.startsWith(id));
    if (!hit.length) return json({ ok: false, err: "no such device" }, 404);
    hit.forEach((h) => delete devs[h]);
  } else if (b.op === "revoke_all") {
    for (const h of Object.keys(devs)) delete devs[h];
  } else {
    return json({ ok: false, err: "bad op" }, 400);
  }
  await env.POCKET.put("devices", JSON.stringify(devs));
  return json({ ok: true, devices: list() });
}

async function snap(req, env) {
  const tok = bearer(req);
  if (!/^[A-Za-z0-9_-]{32,128}$/.test(tok)) return json({ ok: false, err: "forbidden" }, 403);
  const devs = await readDevices(env);
  if (!devs[await sha256(tok)]) return json({ ok: false, err: "forbidden" }, 403);
  let s = null;
  try { const v = await env.POCKET.get("snap"); s = v ? JSON.parse(v) : null; } catch (_) {}
  return json({ ok: true, now: Math.floor(Date.now() / 1000), snap: s });
}

function page(body, type) {
  return new Response(body, {
    headers: Object.assign({
      "content-type": type,
      "content-security-policy":
        "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; " +
        "connect-src 'self'; img-src 'self' data:; manifest-src 'self'; " +
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    }, SEC),
  });
}

export default {
  async fetch(req, env) {
    const url = new URL(req.url);
    const p = url.pathname;
    if (req.method === "GET") {
      if (p === "/" || p === "/index.html") return page(PAGE, "text/html; charset=utf-8");
      if (p === "/manifest.webmanifest") return page(MANIFEST, "application/manifest+json");
      if (p === "/icon.svg") return page(ICON, "image/svg+xml");
      if (p === "/health") return json({ ok: true });
    }
    if (!env.PUSH_TOKEN) return json({ ok: false, err: "not configured" }, 503);
    if (req.method === "GET" && p === "/snap") return snap(req, env);
    if (req.method === "POST" && p === "/push") return push(req, env);
    if (req.method === "POST" && p === "/admin/devices") return admin(req, env);
    return json({ ok: false, err: "not found" }, 404);
  },
};

// ------------------------------------------------------------ phone page ---
const ICON = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">
<rect width="512" height="512" rx="96" fill="#08070c"/>
<circle cx="256" cy="256" r="150" fill="none" stroke="#ff003c" stroke-width="28"/>
<circle cx="256" cy="256" r="58" fill="#fcee0c"/>
<path d="M60 256h80M372 256h80" stroke="#ff003c" stroke-width="20" stroke-linecap="round"/>
</svg>`;

const MANIFEST = JSON.stringify({
  name: "Argus Pocket", short_name: "Argus", start_url: "/", scope: "/",
  display: "standalone", background_color: "#08070c", theme_color: "#08070c",
  icons: [{ src: "/icon.svg", sizes: "any", type: "image/svg+xml", purpose: "any" }],
});

const PAGE = `<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#08070c">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Argus">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/icon.svg">
<link rel="apple-touch-icon" href="/icon.svg">
<title>Argus Pocket</title>
<style>
:root{--bg:#08070c;--panel:#12101a;--line:#2a2433;--text:#e8e6ee;--dim:#8b8597;
--red:#ff003c;--yellow:#fcee0c;--green:#00f0a0;--cyan:#00e5ff;--orange:#ff8a00}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--text);
font:15px/1.45 ui-monospace,SFMono-Regular,Consolas,Menlo,monospace}
body{padding:max(14px,env(safe-area-inset-top)) 16px max(24px,env(safe-area-inset-bottom))}
h1{font-size:15px;letter-spacing:6px;color:var(--red);margin:0;text-shadow:0 0 10px rgba(255,0,60,.6)}
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px}
.top button{background:none;border:1px solid var(--line);color:var(--dim);font:inherit;font-size:12px;
padding:6px 10px;border-radius:6px}
.banner{border:1px solid var(--line);border-left:4px solid var(--dim);background:var(--panel);
padding:12px 14px;border-radius:8px;margin-bottom:14px}
.banner b{letter-spacing:2px}
.banner.live{border-left-color:var(--green)} .banner.live b{color:var(--green)}
.banner.stale{border-left-color:var(--red)} .banner.stale b{color:var(--red)}
.banner small{display:block;color:var(--dim);margin-top:2px}
h2{font-size:11px;letter-spacing:3px;color:var(--dim);margin:18px 0 8px;font-weight:normal}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
.tile{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:10px 12px;min-width:0}
.tile .n{display:flex;align-items:center;gap:8px;font-weight:bold;letter-spacing:1px;
overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile .s{color:var(--dim);font-size:12px;margin-top:3px}
.dot{flex:none;width:10px;height:10px;border-radius:50%;background:var(--dim)}
.ok .dot{background:var(--green);box-shadow:0 0 8px var(--green)}
.warn .dot{background:var(--yellow);box-shadow:0 0 8px var(--yellow)}
.down .dot,.err .dot{background:var(--red);box-shadow:0 0 8px var(--red)}
.alarm{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--yellow);
border-radius:8px;padding:9px 12px;margin-bottom:6px;overflow-wrap:anywhere}
.alarm.error{border-left-color:var(--red)}
.alarm.done{border-left-color:var(--green);opacity:.7}
.alarm .m{color:var(--dim);font-size:12px;margin-top:2px}
.virgil{background:var(--panel);border:1px solid var(--line);border-left:3px solid var(--cyan);
border-radius:8px;padding:10px 12px;overflow-wrap:anywhere}
.virgil .m{color:var(--dim);font-size:12px;margin-top:4px}
.empty{color:var(--dim);font-size:13px}
.gate{max-width:420px;margin:12vh auto;text-align:center;color:var(--dim)}
.gate h1{margin-bottom:18px}
.foot{color:var(--dim);font-size:11px;margin-top:24px;text-align:center}
</style></head>
<body>
<div class="top"><h1>ARGUS</h1><button id="rf" type="button">REFRESH</button></div>
<main id="app"><p class="empty">Loading…</p></main>
<p class="foot">Read-only. Nothing on this page can change your board.</p>
<script>
(function(){
var KEY = 'argus-pocket-token', STALE = 15 * 60;
function store(k, v){ try{ if(v === undefined) return localStorage.getItem(k);
  if(v === null) localStorage.removeItem(k); else localStorage.setItem(k, v); }catch(e){ return null; } }
var m = /[#&]t=([A-Za-z0-9_-]{32,128})/.exec(location.hash);
if(m){ store(KEY, m[1]); history.replaceState(null, '', location.pathname); }
var tok = store(KEY), app = document.getElementById('app'), last = null;
function el(tag, cls, text){ var e = document.createElement(tag);
  if(cls) e.className = cls; if(text != null) e.textContent = text; return e; }
function dur(s){ if(s == null) return '';
  var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), mi = Math.floor(s % 3600 / 60);
  return d ? d + 'd ' + h + 'h' : h ? h + 'h ' + mi + 'm' : mi + 'm'; }
function ago(t, now){ if(!t) return ''; var s = Math.max(0, now - t);
  return s < 90 ? 'just now' : dur(s) + ' ago'; }
var WORD = { ok:'OK', warn:'WARNING', down:'DOWN', err:'NO DATA', off:'OFF' };
function gate(msg){ app.replaceChildren(); var g = el('div', 'gate');
  g.append(el('p', null, msg)); app.append(g); }
function render(r){
  var s = r.snap, now = r.now; app.replaceChildren();
  if(!s){ gate('Paired. Waiting for the board\\'s first push.'); return; }
  var age = now - s.ts, live = age < STALE;
  var b = el('div', 'banner ' + (live ? 'live' : 'stale'));
  b.append(el('b', null, live ? 'BOARD LIVE' : 'BOARD SILENT'));
  b.append(el('small', null, (s.board.name || 'Argus') + ' · last push ' + ago(s.ts, now)
    + (s.board.up_s != null ? ' · board up ' + dur(s.board.up_s) : '')));
  if(!live) b.append(el('small', null, 'No push for ' + dur(age)
    + '. The board, this PC or its internet may be down.'));
  app.append(b);
  app.append(el('h2', null, 'TILES'));
  var g = el('div', 'tiles');
  (s.tiles || []).forEach(function(t){
    var c = el('div', 'tile ' + t.state), n = el('div', 'n');
    n.append(el('span', 'dot'), el('span', null, t.label || t.id)); c.append(n);
    c.append(el('div', 's', WORD[t.state] + (t.up_s != null ? ' · up ' + dur(t.up_s) : '')));
    g.append(c); });
  if(!(s.tiles || []).length) g.append(el('p', 'empty', 'No machine tiles.'));
  app.append(g);
  app.append(el('h2', null, 'ALARMS · 24H'));
  if(!(s.alarms || []).length) app.append(el('p', 'empty', 'No alarms in the last 24 hours.'));
  (s.alarms || []).forEach(function(a){
    var c = el('div', 'alarm ' + a.sev + (a.cleared || a.acked ? ' done' : ''));
    c.append(el('div', null, a.text));
    c.append(el('div', 'm', (a.cleared ? 'CLEARED · ' : a.acked ? 'ACKED · ' : a.sev.toUpperCase() + ' · ')
      + ago(a.at, now)));
    app.append(c); });
  if(s.virgil){ app.append(el('h2', null, 'VIRGIL'));
    var v = el('div', 'virgil'); v.append(el('div', null, s.virgil.line));
    v.append(el('div', 'm', ago(s.virgil.at, now))); app.append(v); }
}
async function load(){
  if(!tok){ gate('Not paired. On the board, open POCKET and press PAIR PHONE, then scan the code.'); return; }
  try{
    var res = await fetch('/snap', { headers:{ authorization:'Bearer ' + tok }, cache:'no-store' });
    if(res.status === 403){ store(KEY, null); tok = null;
      gate('This phone was unpaired. Pair it again from the board.'); return; }
    var r = await res.json(); last = r; render(r);
  }catch(e){ if(!last) gate('Can\\'t reach the relay. Check your connection.'); }
}
document.getElementById('rf').addEventListener('click', load);
document.addEventListener('visibilitychange', function(){ if(!document.hidden) load(); });
setInterval(function(){ if(!document.hidden) load(); }, 60000);
load();
})();
</script>
</body></html>`;
