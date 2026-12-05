"""STOCK LANE - MARKET BOOK (your portfolio).
Feed: Yahoo Finance (v8 chart + v1 search), pure stdlib urllib, no key, no
account, nothing sent but the ticker symbols being looked up.
Prices are cached by a background refresher thread (REFRESH_SECS);
collect() (host pulse every 2s) only reads the cache -> never blocks the
board on HTTP.

THE BOOK lives in %APPDATA%\\Argus\\config.json -> "portfolio" and is edited
from the tile itself (0.1.1):
  * empty book -> "NO HOLDINGS YET" with ADD HOLDING / IMPORT CSV
  * ADD: search by name, ticker or ISIN (Yahoo search), pick a hit, enter
    shares + average buy price, SAVE
  * BOOK: every position with EDIT / DEL, plus the base currency the
    totals are shown in
  * IMPORT CSV: Avanza / Nordnet / generic broker exports, holdings or
    transactions (market_import.py does the parsing), preview, fix any
    symbol it could not find, then MERGE or REPLACE
  * right-click a card: EDIT / REMOVE next to the copy buttons
Edits go through lane_cmd('stock', json) -> command() -> argus_config.edit()
(atomic temp-file swap). collect() reads the config every pulse (cached by
mtime), so a save shows up on the next 2s pulse: no restart, no reload.
First write of a session leaves config.json.bak-market-<stamp> beside it.

Entry: {"name", "yahoo", "isin", "kind": stock|fund|etf, "shares",
        "cost": avg buy price per unit in the instrument's quote currency
        (null = unknown, TOTAL P/L then skips that row)}
Optional: "market": {"base": "SEK"} = currency the totals are shown in.

NOTE (honest fine print, do not delete):
- Yahoo quote is delayed (US ~15min, Stockholm exchange realtime-ish but
  funds are once-a-day NAV). Good for a cockpit glance, not for scalping.
- Mutual fund NAVs update once per day -> charts stair-step. Normal.
- Feed failures degrade gracefully: tile shows last good price + AGE,
  symbol reads OFFLINE; portfolio sums skip dead feeds and say so.
"""
import importlib
import lane_layout
importlib.reload(lane_layout)   # shared lane look: edits go live on the next lane save
import base64
import json
import os
import sys
import threading
import time
import types
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import argus_config as _cfg

LANE_ID = "stock"
TITLE = "MARKET"
RENDER_FN = "render_stock"
COLLECT_KEYS = ["stock"]
CONSUME_KEYS = []

HISTORY_DAYS = "3mo"              # chart history range for sparklines
REFRESH_SECS = 120               # feed cache lifetime
HTTP_TIMEOUT = 12
DEFAULT_BASE = "SEK"
BASES = ["SEK", "NOK", "DKK", "EUR", "USD", "GBP", "CHF", "CAD", "AUD", "JPY"]
MAX_HOLDINGS = 200
# quote currencies Yahoo gives in minor units: (major, divisor)
MINOR = {"GBp": ("GBP", 100.0), "GBX": ("GBP", 100.0),
         "ZAc": ("ZAR", 100.0), "ILA": ("ILS", 100.0)}

_UA = {"User-Agent": "Mozilla/5.0"}

# ---- state that survives a hot-reload of this file ------------------------
# The board swaps this module on every save. Cache, lock and the refresher
# live in one shared object, so a reload keeps the prices on screen and the
# old refresher thread retires itself (generation check) instead of piling up.
_S = sys.modules.get("_argus_stock_state")
if _S is None:
    _S = types.SimpleNamespace(
        cache={"quotes": {}, "fx": {}, "err": "", "ok_at": 0},
        lock=threading.Lock(), wake=threading.Event(), gen=0,
        thread=None, backed_up=False, imp=None)
    sys.modules["_argus_stock_state"] = _S
_S.gen += 1
_MY_GEN = _S.gen
_S.thread = None            # this module's refresher starts on first collect
_S.wake.set()               # wake the old one so it notices and exits


# ------------------------------------------------------------------ book ---
def _book():
    """The portfolio as saved, cleaned: every row has every key."""
    out = []
    for p in (_cfg.get("portfolio") or []):
        if not isinstance(p, dict):
            continue
        sym = str(p.get("yahoo") or p.get("sym") or "").strip()
        if not sym:
            continue
        out.append({
            "name": str(p.get("name") or sym),
            "yahoo": sym,
            "isin": str(p.get("isin") or ""),
            "kind": p.get("kind") if p.get("kind") in ("stock", "fund", "etf")
            else "stock",
            "shares": _f(p.get("shares")) or 0.0,
            "cost": _f(p.get("cost")),
        })
    return out


def _base():
    b = str(((_cfg.get("market") or {}).get("base")) or DEFAULT_BASE).upper()
    return b if b.isalpha() and len(b) == 3 else DEFAULT_BASE


def _f(v):
    try:
        if v is None or v == "":
            return None
        x = float(v)
        return x if x == x and abs(x) < 1e15 else None
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ feed ---
def _get(url, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, headers=_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _prev_close(meta, stamps, closes, rng):
    """Yesterday's close, for the day change. NOT meta.chartPreviousClose:
    that is the close before the START of the requested range, so with
    range=3mo the "day" % was really a 3-month % (0.1.2 bug: NVIDIA showed
    -39.74% on a normal day). Take the last daily bar from an earlier
    exchange-local day than the latest quote."""
    try:
        off = int(meta.get("gmtoffset") or 0)
        last = meta.get("regularMarketTime") or (stamps[-1] if stamps else None)
        if last is not None:
            today = (int(last) + off) // 86400
            for t, c in zip(reversed(stamps), reversed(closes)):
                if c and (int(t) + off) // 86400 < today:
                    return c
    except (TypeError, ValueError):
        pass
    if meta.get("previousClose"):
        return meta["previousClose"]
    return meta.get("chartPreviousClose") if rng == "1d" else None


def _fetch_symbol(sym, rng):
    """One Yahoo v8 chart call -> {price, prev_close, currency, hist[], ts}.
    Raises on any HTTP/JSON problem; caller caches or flags."""
    url = ("https://query1.finance.yahoo.com/v8/finance/chart/"
           + urllib.parse.quote(sym, safe="")
           + "?range=" + rng + "&interval=1d")
    j = json.loads(_get(url))
    res = j["chart"]["result"][0]
    meta = res["meta"]
    raw = res["indicators"]["quote"][0]["close"]
    closes = [c for c in raw if c]
    return {"price": meta.get("regularMarketPrice"),
            "prev_close": _prev_close(meta, res.get("timestamp") or [], raw, rng),
            "currency": meta.get("currency"),
            "name": meta.get("longName") or meta.get("shortName") or "",
            "type": meta.get("instrumentType") or "",
            "hist": closes[-90:],
            "ts": time.time()}


def _search(q, n=8):
    """Yahoo search (name, ticker or ISIN) -> [{symbol,name,type,exch}]."""
    url = ("https://query1.finance.yahoo.com/v1/finance/search?q="
           + urllib.parse.quote(q) + "&quotesCount=" + str(n)
           + "&newsCount=0&listsCount=0")
    j = json.loads(_get(url, timeout=8))
    out = []
    for x in j.get("quotes") or []:
        sym = x.get("symbol")
        if not sym or x.get("quoteType") in (None, "OPTION", "FUTURE",
                                              "CRYPTOCURRENCY", "CURRENCY",
                                              "INDEX"):
            continue
        name = x.get("longname") or x.get("shortname") or sym
        if name == sym and x.get("shortname"):
            name = x.get("shortname")
        out.append({"symbol": sym, "name": name,
                    "type": x.get("quoteType") or "",
                    "exch": x.get("exchDisp") or x.get("exchange") or ""})
    return out


def _kind_of(qtype):
    q = (qtype or "").upper()
    return "fund" if q == "MUTUALFUND" else "etf" if q == "ETF" else "stock"


def _major(cur):
    m = MINOR.get(cur or "")
    return (m[0], m[1]) if m else ((cur or "").upper(), 1.0)


def _refresh_once():
    book = _book()
    base = _base()
    quotes, err = {}, ""
    for sym in dict.fromkeys(p["yahoo"] for p in book):
        if _S.gen != _MY_GEN:
            return
        try:
            quotes[sym] = _fetch_symbol(sym, HISTORY_DAYS)
        except Exception as e:
            with _S.lock:
                old = _S.cache["quotes"].get(sym)
            if old is None:
                err += sym + ":" + repr(e)[:80] + "; "
            else:
                quotes[sym] = dict(old, _stale=True)
    # FX for every quote currency that is not the base: 1 CCY = x BASE
    fx = {}
    for cur in {_major(q.get("currency"))[0] for q in quotes.values()}:
        if not cur or cur == base:
            continue
        try:
            fx[cur] = _fetch_symbol(cur + base + "=X", "5d")["price"]
        except Exception:
            with _S.lock:
                if cur in _S.cache["fx"]:
                    fx[cur] = _S.cache["fx"][cur]
    with _S.lock:
        if _S.gen != _MY_GEN:
            return
        live = set(p["yahoo"] for p in book)
        for sym in list(_S.cache["quotes"]):
            if sym not in live:
                _S.cache["quotes"].pop(sym, None)   # removed holding
        _S.cache["quotes"].update(quotes)
        _S.cache["fx"] = fx
        _S.cache["fx_base"] = base
        _S.cache["err"] = err[:400]
        if quotes or not book:
            _S.cache["ok_at"] = time.time()
        _S.cache["swept"] = True


def _refresher(gen):
    while _S.gen == gen:
        try:
            _refresh_once()
        except Exception as e:
            with _S.lock:
                _S.cache["err"] = repr(e)[:200]
        _S.wake.wait(REFRESH_SECS)
        if _S.gen == gen:
            _S.wake.clear()


def _ensure_thread():
    t = _S.thread
    if t is None or not t.is_alive():
        t = threading.Thread(target=_refresher, args=(_MY_GEN,), daemon=True,
                             name="argus-market")
        _S.thread = t
        t.start()


def collect(ctx):
    """Host pulse (every 2s) reads ONLY the cache + the (mtime-cached)
    config. Thread starts lazily, so imports never touch the network."""
    _ensure_thread()
    book = _book()
    with _S.lock:
        c = _S.cache
        quotes = {k: dict(v) for k, v in c["quotes"].items()}
        return {"quotes": quotes, "fx": dict(c["fx"]),
                "fx_base": c.get("fx_base"), "ok_at": c["ok_at"],
                "err": c["err"], "swept": bool(c.get("swept")),
                "book": book, "base": _base(), "bases": BASES}


# ------------------------------------------------------- edits (lane_cmd) --
def _backup_once():
    if _S.backed_up:
        return
    try:
        if _cfg.CONFIG_FILE.exists():
            dst = _cfg.CONFIG_FILE.with_name(
                "config.json.bak-market-" + time.strftime("%Y%m%d-%H%M%S"))
            dst.write_bytes(_cfg.CONFIG_FILE.read_bytes())
        _S.backed_up = True
    except Exception as e:
        print(f"[stock] config backup failed: {e!r}")


def _clean_holding(h):
    """UI dict -> saved entry, or raise ValueError with a human message."""
    sym = str(h.get("yahoo") or "").strip().upper()
    if not sym or len(sym) > 32 or any(c.isspace() for c in sym):
        raise ValueError("pick a feed symbol (search, then click a hit)")
    sh = _f(h.get("shares"))
    if sh is None or sh <= 0:
        raise ValueError("shares must be a number above 0")
    cost = _f(h.get("cost"))
    if cost is not None and cost < 0:
        raise ValueError("buy price can't be negative")
    kind = h.get("kind") if h.get("kind") in ("stock", "fund", "etf") else "stock"
    name = " ".join(str(h.get("name") or sym).split())[:60] or sym
    isin = str(h.get("isin") or "").strip().upper()[:12]
    return {"name": name, "yahoo": sym, "isin": isin, "kind": kind,
            "shares": round(sh, 6),
            "cost": None if cost is None else round(cost, 4)}


def _same(a, b):
    """Same position? ISIN when both have one, else the feed symbol."""
    if a.get("isin") and b.get("isin"):
        return a["isin"].upper() == b["isin"].upper()
    return str(a.get("yahoo", "")).upper() == str(b.get("yahoo", "")).upper()


def _save(fn):
    _backup_once()
    out = _cfg.edit(fn)
    _S.wake.set()                       # price the new book right away
    return out


def _op_save(req):
    h = _clean_holding(req.get("holding") or {})
    idx = req.get("index")
    was = str(req.get("was") or "")

    def fn(cfg):
        pf = cfg.setdefault("portfolio", [])
        if idx is None:
            for p in pf:
                if _same(p, h):
                    raise ValueError(f"{p.get('name')} is already in the book "
                                     "- use EDIT on it")
            if len(pf) >= MAX_HOLDINGS:
                raise ValueError("book is full")
            pf.append(h)
        else:
            i = int(idx)
            if not (0 <= i < len(pf)) or str(pf[i].get("yahoo")) != was:
                raise ValueError("book changed under you - reopen and retry")
            pf[i] = h
    _save(fn)
    return {"ok": True, "msg": ("saved " if idx is not None else "added ")
            + h["name"]}


def _op_delete(req):
    i, was = int(req.get("index")), str(req.get("was") or "")
    gone = {}

    def fn(cfg):
        pf = cfg.get("portfolio") or []
        if not (0 <= i < len(pf)) or str(pf[i].get("yahoo")) != was:
            raise ValueError("book changed under you - reopen and retry")
        gone["name"] = pf.pop(i).get("name")
        cfg["portfolio"] = pf
    _save(fn)
    return {"ok": True, "msg": f"removed {gone.get('name')}"}


def _op_base(req):
    b = str(req.get("base") or "").upper()
    if not (b.isalpha() and len(b) == 3):
        raise ValueError("bad currency")

    def fn(cfg):
        cfg.setdefault("market", {})["base"] = b
    _save(fn)
    with _S.lock:
        _S.cache["fx"] = {}
    return {"ok": True, "msg": f"totals in {b}"}


def _op_search(req):
    q = " ".join(str(req.get("q") or "").split())[:60]
    if len(q) < 2:
        return {"ok": True, "hits": []}
    try:
        return {"ok": True, "hits": _search(q)}
    except Exception as e:
        return {"ok": False, "msg": f"search failed: {e!r}"[:160], "hits": []}


def _op_check(req):
    """Live quote for one symbol, so the form can show price + currency."""
    sym = str(req.get("symbol") or "").strip().upper()
    if not sym:
        return {"ok": False, "msg": "no symbol"}
    try:
        q = _fetch_symbol(sym, "5d")
    except Exception as e:
        return {"ok": False, "msg": f"{sym}: no quote ({e!r})"[:160]}
    if q.get("price") is None:
        return {"ok": False, "msg": f"{sym}: feed has no price"}
    return {"ok": True, "price": q["price"], "currency": q["currency"],
            "name": q["name"], "kind": _kind_of(q["type"])}


# ---- CSV import ----
_IMP_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "market_import.py")


def _importer():
    """market_import.py, reloaded when its mtime moves (hot like a lane)."""
    import importlib.util
    mt = os.path.getmtime(_IMP_FILE)
    mod = sys.modules.get("market_import")
    if mod is None or getattr(mod, "_MK_MTIME", None) != mt:
        spec = importlib.util.spec_from_file_location("market_import", _IMP_FILE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod._MK_MTIME = mt
        sys.modules["market_import"] = mod
    return mod


def _guess_symbol(row):
    """Best Yahoo symbol for an imported row: ISIN search first (exact),
    then ticker/name search, preferring the row's exchange by currency."""
    suffix = {"SEK": ".ST", "NOK": ".OL", "DKK": ".CO", "EUR": "",
              "USD": "", "GBP": ".L", "CAD": ".TO", "CHF": ".SW"}
    cur = (row.get("currency") or "").upper()
    tries = []
    if row.get("isin"):
        tries.append(row["isin"])
    if row.get("ticker"):
        tries.append(row["ticker"])
    if row.get("name"):
        tries.append(row["name"])
    want = None
    if row.get("ticker"):
        want = row["ticker"].upper().replace(" ", "-") + suffix.get(cur, "")
    for q in tries:
        try:
            hits = _search(q, 6)
        except Exception:
            continue
        if not hits:
            continue
        for h in hits:
            if want and h["symbol"].upper() == want:
                return h
        if cur in suffix and suffix[cur]:
            for h in hits:
                if h["symbol"].upper().endswith(suffix[cur]):
                    return h
        return hits[0]
    return None


def _op_import_parse(req):
    """Parse an uploaded file (base64) or re-parse the last one with a
    hand-picked column mapping. Then look up every row's feed symbol."""
    mk = _importer()
    if req.get("b64"):
        raw = base64.b64decode(req["b64"])
        if len(raw) > 5_000_000:
            return {"ok": False, "msg": "file is over 5 MB - is that a CSV?"}
        _S.imp = raw
    elif req.get("text"):
        _S.imp = str(req["text"]).encode("utf-8")
    if not _S.imp:
        return {"ok": False, "msg": "no file"}
    res = mk.parse(_S.imp, req.get("mapping"))
    rows = res.get("rows") or []
    if len(rows) > MAX_HOLDINGS:
        return {"ok": False, "msg": f"{len(rows)} positions? that's not a "
                                    "portfolio, that's an index fund"}
    base = _base()
    with _S.lock:
        fx = dict(_S.cache["fx"])

    def resolve(r):
        h = _guess_symbol(r)
        r["yahoo"] = h["symbol"] if h else ""
        r["feed_name"] = h["name"] if h else ""
        r["kind"] = r.get("kind") or (_kind_of(h["type"]) if h else "stock")
        if not r.get("name"):
            r["name"] = r["feed_name"] or r.get("ticker") or r.get("isin")
        # 'GAV (SEK)' on a USD stock: cost is in base ccy, quote is not
        hint = (r.pop("cost_ccy_hint", "") or "").upper()
        cur = (r.get("currency") or "").upper()
        if r.get("cost") is not None and base in hint and cur and cur != base:
            rate = fx.get(cur)
            r["cost"] = round(r["cost"] / rate, 4) if rate else None
        # cost is kept in the QUOTE's unit: a London line quotes pence
        # (GBp) while the broker shows the buy price in pounds
        r["quote_ccy"] = ""
        if h:
            try:
                qc = _fetch_symbol(h["symbol"], "5d").get("currency") or ""
            except Exception:
                qc = ""
            r["quote_ccy"] = qc
            maj, div = _major(qc)
            if div != 1 and r.get("cost") is not None and cur == maj:
                r["cost"] = round(r["cost"] * div, 4)
                r["currency"] = qc
        return r
    if rows:
        with ThreadPoolExecutor(max_workers=6) as ex:
            rows = list(ex.map(resolve, rows))
    res["rows"] = rows
    res["fields"] = mk.FIELDS
    return res


def _op_import_commit(req):
    mode = req.get("mode")
    rows = [_clean_holding(r) for r in (req.get("rows") or [])]
    if not rows:
        raise ValueError("nothing ticked to import")
    stats = {"add": 0, "upd": 0}

    def fn(cfg):
        pf = [] if mode == "replace" else list(cfg.get("portfolio") or [])
        for h in rows:
            for i, p in enumerate(pf):
                if _same(p, h):
                    pf[i] = h
                    stats["upd"] += 1
                    break
            else:
                pf.append(h)
                stats["add"] += 1
        cfg["portfolio"] = pf[:MAX_HOLDINGS]
    _save(fn)
    _S.imp = None
    return {"ok": True, "msg": f"imported: {stats['add']} new, "
                               f"{stats['upd']} updated"
            + (" (book replaced)" if mode == "replace" else "")}


_OPS = {"save": _op_save, "delete": _op_delete, "base": _op_base,
        "search": _op_search, "check": _op_check,
        "import_parse": _op_import_parse, "import_commit": _op_import_commit}


def command(cmd, *_):
    """lane_cmd('stock', json) from the tile. Only the ops above; the only
    file it ever writes is config.json (via argus_config.edit)."""
    try:
        req = json.loads(cmd)
        fn = _OPS.get(req.get("op"))
        if fn is None:
            return {"ok": False, "msg": "unknown op"}
        return fn(req)
    except ValueError as e:
        return {"ok": False, "msg": str(e)}
    except Exception as e:
        return {"ok": False, "msg": f"market error: {e!r}"[:200]}


# -------------------------------------------------------------------- UI ---
CSS = lane_layout.css("#lstock") + """
/* stock lane extras (engine owns the uniform classes) */
#lstock { --cyan:#00E5FF; }
#lstock .spk { vertical-align:middle; opacity:.9; }
/* POSITIVE = CYAN (gain), NEGATIVE = RED (loss): opposite families, and
   colorblind-safe (unlike red/green). --cyan is local to this lane. */
#lstock .pos-num, #mk-modal .pos-num { color: var(--cyan,#00E5FF); text-shadow: 0 0 6px rgba(0,229,255,.45); }
#lstock .neg-num, #mk-modal .neg-num { color: var(--red);   text-shadow: 0 0 6px rgba(255,0,60,.4); }
#lstock .dim-note { color: var(--dim); font-size: 9px; }
#lstock .mk-bar { display:flex; gap:5px; margin:0 0 6px 0; flex-wrap:wrap; }
.mk-btn { background:rgba(255,0,60,.08); border:1px solid var(--border);
  color:var(--text); font:inherit; font-size:9px; letter-spacing:1px;
  padding:3px 8px; cursor:pointer; border-radius:2px; }
.mk-btn:hover { background:rgba(255,42,109,.18); color:var(--pink); }
.mk-btn.pri { border-color:var(--red); color:var(--red); }
.mk-btn.pri:hover { background:rgba(255,0,60,.22); color:#fff; }
.mk-btn:disabled { opacity:.4; cursor:default; }
#lstock .mk-empty { text-align:center; padding:18px 8px 12px; }
#lstock .mk-empty .big { color:var(--pink); font-size:13px; letter-spacing:2px;
  margin-bottom:6px; }
#lstock .mk-empty .sub { color:var(--dim); font-size:10px; margin:6px 0 12px;
  line-height:1.5; }
#lstock .mk-empty .mk-btn { font-size:10px; padding:6px 14px; margin:0 3px; }

/* ==== EDITOR MODAL (mounted on body, survives the 2s re-render) ==== */
#mk-modal { position:fixed; inset:0; z-index:9000; display:none;
  align-items:center; justify-content:center; background:rgba(0,0,0,.55);
  font-size:10px; color:var(--text); }
#mk-modal.on { display:flex; }
#mk-modal .mk-box { width:min(760px, 94vw); max-height:86vh; overflow:auto;
  background:rgba(8,10,16,.98); border:1px solid var(--border);
  box-shadow:0 0 24px rgba(255,0,60,.25); padding:12px 14px; border-radius:2px; }
#mk-modal h3 { margin:0 0 10px; color:var(--pink); font-size:11px;
  letter-spacing:2px; font-weight:bold; display:flex; align-items:center; }
#mk-modal h3 .x { margin-left:auto; }
#mk-modal label { display:block; color:var(--dim); font-size:9px;
  letter-spacing:1px; margin:8px 0 3px; }
#mk-modal input, #mk-modal select { background:rgba(0,0,0,.5);
  border:1px solid var(--border); color:var(--text); font:inherit;
  font-size:11px; padding:5px 7px; width:100%; box-sizing:border-box;
  border-radius:2px; outline:none; }
#mk-modal input:focus, #mk-modal select:focus { border-color:var(--pink); }
#mk-modal .row2 { display:grid; grid-template-columns:1fr 1fr; gap:10px; }
#mk-modal .row3 { display:grid; grid-template-columns:2fr 1fr 1fr; gap:10px; }
#mk-modal .hits { margin-top:4px; border:1px solid var(--border);
  max-height:180px; overflow:auto; }
#mk-modal .hit { padding:5px 8px; cursor:pointer; display:flex; gap:8px; }
#mk-modal .hit:hover, #mk-modal .hit.sel { background:rgba(255,42,109,.14); }
#mk-modal .hit b { color:var(--pink); font-weight:normal; min-width:110px; }
#mk-modal .hit i { color:var(--dim); font-style:normal; margin-left:auto; }
#mk-modal .msg { margin-top:8px; min-height:13px; color:var(--dim); }
#mk-modal .msg.err { color:var(--red); }
#mk-modal .msg.ok { color:var(--cyan,#00E5FF); }
#mk-modal .foot { display:flex; gap:6px; margin-top:12px; align-items:center; }
#mk-modal .foot .sp { flex:1; }
#mk-modal table { width:100%; border-collapse:collapse; margin-top:6px; }
#mk-modal th { text-align:left; color:var(--dim); font-weight:normal;
  font-size:9px; letter-spacing:1px; padding:3px 5px;
  border-bottom:1px solid var(--border); }
#mk-modal td { padding:3px 5px; border-bottom:1px solid rgba(255,0,60,.12);
  vertical-align:middle; }
#mk-modal td input { padding:2px 4px; font-size:10px; }
#mk-modal td.num { text-align:right; white-space:nowrap; }
#mk-modal tr.bad td { color:var(--red); }
#mk-modal .dim { color:var(--dim); }
#mk-modal .drop { border:1px dashed var(--border); padding:18px; text-align:center;
  color:var(--dim); cursor:pointer; margin-top:6px; }
#mk-modal .drop.over { border-color:var(--pink); color:var(--pink); }
#mk-modal textarea { width:100%; box-sizing:border-box; min-height:70px;
  background:rgba(0,0,0,.5); border:1px solid var(--border); color:var(--text);
  font:inherit; font-size:10px; padding:5px; }
#mk-modal .maps { display:grid; grid-template-columns:repeat(4,1fr); gap:6px; }

/* ==== RIGHT-CLICK IDENTITY MENU ==== */
#lstock .card[data-ctx] { cursor: context-menu; }
#ctx-stock { position:fixed; z-index:999; display:none;
  min-width:210px; padding:6px 0;
  background:rgba(8,10,16,.97); border:1px solid var(--border);
  border-radius:2px; font-size:10px; }
#ctx-stock .ctx-name { padding:5px 12px 4px 12px; color:var(--pink);
  font-weight:bold; letter-spacing:1px; border-bottom:1px solid var(--border); }
#ctx-stock .ctx-info { padding:4px 12px; color:var(--dim); }
#ctx-stock .ctx-info b { color:var(--text); font-weight:normal; }
#ctx-stock button { display:block; width:100%; text-align:left;
  background:none; border:none; color:var(--text); font-size:10px;
  padding:5px 12px; cursor:pointer; font-family:inherit; }
#ctx-stock button:hover { background:rgba(255,42,109,.14);
  color:var(--pink); }
#ctx-stock .ctx-sep { border-top:1px solid var(--border); margin:3px 0; }
#ctx-stock .ctx-hint { padding:4px 12px; color:var(--dim); font-size:9px;
  border-top:1px solid var(--border); }
"""

BODY_HTML = (
    '<div id="lstock">'
    '<div class="mk-bar">'
    '<button class="mk-btn" onclick="__mk.add()">+ ADD</button>'
    '<button class="mk-btn" onclick="__mk.book()">BOOK</button>'
    '<button class="mk-btn" onclick="__mk.imp()">IMPORT CSV</button>'
    '</div>'
    '<div id="lstock-body">&gt; dialing the exchange...</div>'
    '</div>'
)

RENDER_JS = r"""
/* attribute-safe escape (host esc() only does & and <) */
function mkA(s){ return String(s == null ? '' : s).replace(/&/g,'&amp;')
  .replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;')
  .replace(/'/g,'&#39;'); }
function spkSpark(hist, w, h){
  if(!hist || hist.length < 2) return '';
  const mn = Math.min.apply(null, hist), mx = Math.max.apply(null, hist);
  const span = (mx - mn) || 1;
  const pts = hist.map(function(v, i){
    const x = (i / (hist.length - 1)) * (w - 2) + 1;
    const y = (h - 2) - ((v - mn) / span) * (h - 4);
    return x.toFixed(1) + ',' + y.toFixed(1);
  }).join(' ');
  const up = hist[hist.length - 1] >= hist[0];
  const col = up ? '#00E5FF' : '#FF003C';
  return '<svg class="spk" width="' + w + '" height="' + h
    + '"><polyline fill="none" stroke="' + col
    + '" stroke-width="1.5" points="' + pts + '"/></svg>';
}
function spkMoney(v, cur){
  if(v == null || !isFinite(v)) return '--';
  const s = Math.abs(v) >= 1000
    ? (Math.round(v).toLocaleString('sv-SE')) : v.toFixed(2);
  return s + (cur ? ' ' + esc(cur) : '');
}
function mkCurLabel(c){ return c === 'SEK' ? 'kr' : c; }
/* quote currency -> [major ccy, divisor]: GBp (pence) etc */
function mkMajor(cur){
  const M = {GBp:['GBP',100], GBX:['GBP',100], ZAc:['ZAR',100], ILA:['ILS',100]};
  return M[cur] || [String(cur || '').toUpperCase(), 1];
}

function render_stock(d){
  const st = d.stock || {};
  const el = document.getElementById('lstock-body');
  if(!el) return;
  window.__mkLast = st;
  const set = (typeof laneSetHtml === 'function')
    ? laneSetHtml : function(e, h){ e.innerHTML = h; };
  const book = st.book || [];
  const base = st.base || 'SEK';
  const fx = (st.fx_base === base) ? (st.fx || {}) : {};
  const Q = st.quotes || {};
  const age = st.ok_at ? Math.round((Date.now()/1000) - st.ok_at) : null;

  if(!book.length){
    set(el, '<div class="mk-empty"><div class="big">NO HOLDINGS YET</div>'
      + '<div class="sub">Add what you own and MARKET tracks value, day move and'
      + ' P/L.<br>Search by name, ticker or ISIN, or import your broker\'s CSV'
      + ' (Avanza, Nordnet, most others).<br>Stays in your private config on'
      + ' this PC. Prices: Yahoo Finance, no account.</div>'
      + '<button class="mk-btn pri" onclick="__mk.add()">ADD HOLDING</button>'
      + '<button class="mk-btn" onclick="__mk.imp()">IMPORT CSV</button></div>');
    return;
  }
  if(!Object.keys(Q).length){
    set(el, '<div style="color:var(--dim)">&gt; '
      + (st.err ? 'feed down: ' + esc(st.err.slice(0,120))
                : 'pricing ' + book.length + ' holding'
                  + (book.length > 1 ? 's' : '') + '...') + '</div>');
    return;
  }

  /* ---------- portfolio math (base currency) ---------- */
  let cap = 0, dayPL = 0, pl = null, costSum = 0;
  const offline = [], rows = [];
  book.forEach(function(p, idx){
    const q = Q[p.yahoo];
    if(!q || q.price == null){ offline.push(p.name); return; }
    const mj = mkMajor(q.currency);
    const rate = (mj[0] === base) ? 1 : fx[mj[0]];
    if(!rate){ offline.push(p.name); return; }
    const k = rate / mj[1];                 /* quote unit -> base */
    const mv = q.price * p.shares * k;
    cap += mv;
    const dpct = q.prev_close
      ? ((q.price - q.prev_close) / q.prev_close) * 100 : null;
    if(dpct != null) dayPL += (q.price - q.prev_close) * p.shares * k;
    let rpl = null;
    if(p.cost != null){
      rpl = (q.price - p.cost) * p.shares * k;
      pl = (pl || 0) + rpl;
      costSum += p.cost * p.shares * k;
    }
    rows.push({ p: p, idx: idx, q: q, mv: mv, dpct: dpct, pl: rpl,
                cur: q.currency });
  });
  const B = mkCurLabel(base);

  const heroes = [{ num: spkMoney(cap, B), unit: '',
                    lab: 'CAPITAL · ' + base, alert: false }];
  if(Math.abs(dayPL) > 0.005){
    heroes.push({ num: (dayPL >= 0 ? '+' : '') + spkMoney(dayPL, ''),
      unit: '', lab: 'DAY P/L', alert: dayPL < -0.01 * cap });
  }
  if(pl != null){
    heroes.push({ num: (pl >= 0 ? '+' : '') + spkMoney(pl, ''),
      unit: '', lab: 'TOTAL P/L', alert: pl < -0.01 * (costSum || 1) });
  }

  const mkRow = function(r){
    const up = r.dpct != null && r.dpct >= 0;
    const chg = r.dpct == null ? '' :
      ' <span class="' + (up ? 'pos-num' : 'neg-num') + '">'
      + (up ? '+' : '') + r.dpct.toFixed(2) + '%</span>';
    let pls = '';
    if(r.pl != null){
      const pu = r.pl >= 0;
      pls = ' <span class="' + (pu ? 'pos-num' : 'neg-num')
        + '">(basis ' + (pu ? '+' : '') + spkMoney(r.pl, '') + ')</span>';
    }
    return { lab: esc(r.p.name), val:
      spkMoney(r.q.price, r.cur) + chg + pls + ' '
      + spkSpark(r.q.hist, 70, 16),
      pct: cap > 0 ? (100 * r.mv / cap) : 0, hot: false,
      attrs: ' data-ctx="pos" data-idx="' + r.idx + '"'
        + ' data-name="' + mkA(r.p.name) + '"'
        + ' data-isin="' + mkA(r.p.isin || '') + '"'
        + ' data-yahoo="' + mkA(r.p.yahoo || '') + '"' };
  };
  const groups = [];
  const stocks = rows.filter(r => r.p.kind === 'stock');
  const funds  = rows.filter(r => r.p.kind !== 'stock');
  if(stocks.length) groups.push({ t: 'STOCKS', cards: stocks.map(mkRow) });
  if(funds.length)  groups.push({ t: funds.some(r => r.p.kind === 'etf')
                                     ? 'FUNDS / ETF' : 'FUNDS',
                                  cards: funds.map(mkRow) });
  const mvCards = rows.map(r => ({ lab: esc(r.p.name), val: spkMoney(r.mv, B),
    pct: cap > 0 ? (100 * r.mv / cap) : 0 }));
  if(mvCards.length) groups.push({ t: 'MARKET VALUE (' + base + ')', cards: mvCards });

  let pre = '<span class="tp-tag' + (st.err ? '' : ' up')
    + '">FEED ' + (st.err ? 'PARTIAL' : 'OK') + '</span>';
  if(age != null) pre += '<span class="tp-tag">AGE '
    + (age < 90 ? age + 's' : Math.round(age / 60) + 'm') + '</span>';
  Object.keys(fx).sort().forEach(function(c){
    pre += '<span class="tp-tag">' + esc(c) + ' ' + fx[c].toFixed(2) + ' ' + esc(B) + '</span>';
  });
  if(offline.length) pre += '<span class="tp-tag">'
    + esc(offline.length + ' OFFLINE') + '</span>';

  let body = laneBodyHtml({ pre: pre, heroes: heroes, groups: groups, graph: null });
  if(offline.length){
    body += '<div class="dim-note">&gt; no quote: ' + esc(offline.join(', '))
      + ' — capital sum skips them</div>';
  }
  if(st.err) body += '<div class="dim-note">&gt; feed errors: '
    + esc(st.err.slice(0, 160)) + '</div>';
  set(el, body);
}

/* ==== BOOK EDITOR (2026-12-05) ====
   All behavior hangs off window.__mk and is redefined on every module eval
   (hot-reload), and buttons call it by name at click time, so a lane save
   updates the editor live. The modal is mounted on body, outside the tile,
   so the 2s re-render never touches what you are typing. */
window.__mk = (function(){
  const M = {};
  let view = null, form = null, imp = null, seq = 0;

  async function call(req){
    if(!window.pywebview || !window.pywebview.api || !window.pywebview.api.lane_cmd)
      return {ok:false, msg:'board bridge not ready'};
    try{ return JSON.parse(await window.pywebview.api.lane_cmd('stock', JSON.stringify(req))); }
    catch(e){ return {ok:false, msg:String(e && e.message || e)}; }
  }
  function modal(){
    let m = document.getElementById('mk-modal');
    if(!m){
      m = document.createElement('div');
      m.id = 'mk-modal';
      m.addEventListener('mousedown', function(ev){ if(ev.target === m) M.close(); });
      document.body.appendChild(m);
    }
    return m;
  }
  function show(html){ const m = modal(); m.innerHTML = '<div class="mk-box">' + html + '</div>';
    m.classList.add('on'); }
  function msg(t, kind){ const e = document.querySelector('#mk-modal .msg:not(#mk-live)');
    if(e){ e.textContent = t || ''; e.className = 'msg' + (kind ? ' ' + kind : ''); } }
  function head(t){ return '<h3>' + t + '<button class="mk-btn x" onclick="__mk.close()">ESC</button></h3>'; }
  function st(){ return window.__mkLast || {}; }
  function num(v){ if(v == null) return null; const s = String(v).replace(/[\s ]/g,'').replace(',', '.');
    if(s === '') return null; const x = Number(s); return isFinite(x) ? x : NaN; }
  function fmt(v){ return v == null ? '' : String(+(+v).toFixed(6)); }
  M.close = function(){ const m = document.getElementById('mk-modal');
    if(m){ m.classList.remove('on'); m.innerHTML = ''; } view = null; };

  /* ---------- ADD / EDIT ---------- */
  M.add = function(){ M.form(null); };
  M.form = function(idx){
    const b = st().book || [];
    const p = (idx != null) ? b[idx] : null;
    form = { idx: idx, was: p ? p.yahoo : '', sym: p ? p.yahoo : '',
             name: p ? p.name : '', isin: p ? p.isin : '',
             kind: p ? p.kind : 'stock', cur: '', hits: [] };
    view = 'form';
    show(head(p ? 'EDIT HOLDING' : 'ADD HOLDING')
      + (p ? '' : '<label>SEARCH: NAME, TICKER OR ISIN</label>'
        + '<input id="mk-q" placeholder="e.g. Volvo, AAPL, US0378331005" autocomplete="off"'
        + ' oninput="__mk.search(this.value)" onkeydown="__mk.qkey(event)">'
        + '<div class="hits" id="mk-hits" style="display:none"></div>')
      + '<div class="row3"><div><label>NAME (YOUR LABEL)</label>'
      + '<input id="mk-name" value="' + mkA(form.name) + '"></div>'
      + '<div><label>FEED SYMBOL</label><input id="mk-sym" value="' + mkA(form.sym)
      + '" onchange="__mk.symTyped(this.value)" placeholder="pick a hit"></div>'
      + '<div><label>TYPE</label><select id="mk-kind">'
      + ['stock','fund','etf'].map(function(k){ return '<option value="' + k + '"'
          + (form.kind === k ? ' selected' : '') + '>' + k.toUpperCase() + '</option>'; }).join('')
      + '</select></div></div>'
      + '<div class="row2"><div><label>SHARES / UNITS</label>'
      + '<input id="mk-sh" inputmode="decimal" value="' + mkA(p ? fmt(p.shares) : '') + '"></div>'
      + '<div><label>AVG BUY PRICE <span id="mk-cur"></span> (OPTIONAL)</label>'
      + '<input id="mk-cost" inputmode="decimal" value="' + mkA(p && p.cost != null ? fmt(p.cost) : '')
      + '" placeholder="per share, in the quote currency"></div></div>'
      + '<div class="msg" id="mk-live"></div><div class="msg" id="mk-err"></div>'
      + '<div class="foot">' + (p ? '<button class="mk-btn" onclick="__mk.del(' + idx + ')">DELETE</button>' : '')
      + '<span class="sp"></span><button class="mk-btn" onclick="__mk.close()">CANCEL</button>'
      + '<button class="mk-btn pri" onclick="__mk.save()">SAVE</button></div>');
    const f = document.getElementById(p ? 'mk-sh' : 'mk-q'); if(f) f.focus();
    if(p) M.check(p.yahoo);
  };
  let qT = null;
  M.search = function(q){
    clearTimeout(qT);
    const box = document.getElementById('mk-hits');
    if(!q || q.trim().length < 2){ if(box) box.style.display = 'none'; return; }
    qT = setTimeout(async function(){
      const my = ++seq;
      if(box){ box.style.display = 'block'; box.innerHTML = '<div class="hit dim">searching...</div>'; }
      const r = await call({op:'search', q:q});
      if(my !== seq || view !== 'form') return;
      form.hits = r.hits || [];
      if(!box) return;
      if(!r.ok){ box.innerHTML = '<div class="hit" style="color:var(--red)">' + esc(r.msg || 'search failed')
        + ' - you can type the feed symbol by hand</div>'; return; }
      box.innerHTML = form.hits.length ? form.hits.map(function(h, i){
        return '<div class="hit" onclick="__mk.pick(' + i + ')"><b>' + esc(h.symbol) + '</b>'
          + '<span>' + esc(h.name) + '</span><i>' + esc((h.type || '').replace('MUTUALFUND','FUND'))
          + ' · ' + esc(h.exch) + '</i></div>'; }).join('')
        : '<div class="hit dim">no match - try the ISIN or the exact ticker</div>';
    }, 300);
  };
  M.qkey = function(ev){
    if(ev.key === 'Enter' && form && form.hits.length){ ev.preventDefault(); M.pick(0); }
  };
  M.pick = function(i){
    const h = form.hits[i]; if(!h) return;
    form.sym = h.symbol;
    document.getElementById('mk-sym').value = h.symbol;
    const n = document.getElementById('mk-name');
    if(n && !n.value.trim()) n.value = h.name;
    const k = document.getElementById('mk-kind');
    if(k) k.value = h.type === 'MUTUALFUND' ? 'fund' : h.type === 'ETF' ? 'etf' : 'stock';
    const q = document.getElementById('mk-q');
    if(q && /^[A-Z]{2}[A-Z0-9]{9}\d$/.test(q.value.trim().toUpperCase())) form.isin = q.value.trim().toUpperCase();
    document.getElementById('mk-hits').style.display = 'none';
    M.check(h.symbol);
    const s = document.getElementById('mk-sh'); if(s) s.focus();
  };
  M.symTyped = function(v){ form.sym = v.trim().toUpperCase(); if(form.sym) M.check(form.sym); };
  M.check = async function(sym){
    const live = document.getElementById('mk-live');
    if(live){ live.className = 'msg'; live.textContent = 'checking ' + sym + '...'; }
    const r = await call({op:'check', symbol:sym});
    if(view !== 'form' || form.sym !== sym) return;
    if(!live) return;
    if(r.ok){
      form.cur = r.currency || '';
      live.className = 'msg ok';
      live.textContent = 'LIVE ' + sym + ': ' + r.price + ' ' + (r.currency || '')
        + (r.name ? '  ·  ' + r.name : '');
      const c = document.getElementById('mk-cur'); if(c) c.textContent = r.currency ? '(' + r.currency + ')' : '';
      const n = document.getElementById('mk-name'); if(n && !n.value.trim() && r.name) n.value = r.name;
    } else { live.className = 'msg err'; live.textContent = r.msg || 'no quote for ' + sym; }
  };
  M.save = async function(){
    const sh = num(document.getElementById('mk-sh').value);
    const cost = num(document.getElementById('mk-cost').value);
    if(sh == null || isNaN(sh) || sh <= 0){ msg('shares must be a number above 0', 'err'); return; }
    if(isNaN(cost)){ msg('buy price is not a number', 'err'); return; }
    const h = { name: document.getElementById('mk-name').value.trim(),
      yahoo: (document.getElementById('mk-sym').value || '').trim().toUpperCase(),
      isin: form.isin || '', kind: document.getElementById('mk-kind').value,
      shares: sh, cost: cost };
    if(!h.yahoo){ msg('search and pick a hit first (or type the feed symbol)', 'err'); return; }
    msg('saving...');
    const r = await call({op:'save', index: form.idx, was: form.was, holding: h});
    if(!r.ok){ msg(r.msg || 'save failed', 'err'); return; }
    M.toast(r.msg); M.close();
  };
  M.del = async function(idx){
    const b = st().book || []; const p = b[idx]; if(!p) return;
    const btn = event && event.target;
    if(btn && btn.dataset.armed !== '1'){ btn.dataset.armed = '1'; btn.textContent = 'SURE? CLICK AGAIN';
      setTimeout(function(){ if(btn){ btn.dataset.armed = ''; btn.textContent = btn.dataset.lab || 'DELETE'; } }, 3000);
      return; }
    const r = await call({op:'delete', index: idx, was: p.yahoo});
    if(!r.ok){ msg(r.msg || 'delete failed', 'err'); M.toast(r.msg || 'delete failed'); return; }
    M.toast(r.msg);
    if(view === 'book') setTimeout(M.book, 300); else M.close();
  };

  /* ---------- BOOK (list + base currency) ---------- */
  M.book = function(){
    view = 'book';
    const s = st(), b = s.book || [], Q = s.quotes || {};
    const rows = b.map(function(p, i){
      const q = Q[p.yahoo];
      return '<tr><td>' + esc(p.name) + '</td><td class="dim">' + esc(p.yahoo) + '</td>'
        + '<td class="dim">' + esc(p.isin || '') + '</td><td class="dim">' + esc(p.kind.toUpperCase()) + '</td>'
        + '<td class="num">' + esc(fmt(p.shares)) + '</td>'
        + '<td class="num">' + (p.cost != null ? esc(fmt(p.cost)) : '<span class="dim">--</span>')
        + (q && q.currency ? ' <span class="dim">' + esc(q.currency) + '</span>' : '') + '</td>'
        + '<td class="num"><button class="mk-btn" onclick="__mk.form(' + i + ')">EDIT</button> '
        + '<button class="mk-btn" data-lab="DEL" onclick="__mk.del(' + i + ')">DEL</button></td></tr>';
    }).join('');
    const bases = s.bases || ['SEK'];
    show(head('BOOK · ' + b.length + ' HOLDING' + (b.length === 1 ? '' : 'S'))
      + (b.length ? '<table><tr><th>NAME</th><th>FEED</th><th>ISIN</th><th>TYPE</th>'
        + '<th style="text-align:right">SHARES</th><th style="text-align:right">AVG BUY</th><th></th></tr>'
        + rows + '</table>' : '<div class="dim" style="padding:10px 0">empty book</div>')
      + '<div class="foot"><span class="dim">TOTALS IN</span>'
      + '<select style="width:auto" onchange="__mk.base(this.value)">'
      + bases.map(function(c){ return '<option' + (c === s.base ? ' selected' : '') + '>' + c + '</option>'; }).join('')
      + '</select><span class="sp"></span>'
      + '<button class="mk-btn" onclick="__mk.imp()">IMPORT CSV</button>'
      + '<button class="mk-btn pri" onclick="__mk.add()">+ ADD</button></div>'
      + '<div class="msg"></div>');
  };
  M.base = async function(c){
    const r = await call({op:'base', base:c});
    msg(r.ok ? r.msg + ' (prices refresh in a moment)' : (r.msg || 'failed'), r.ok ? 'ok' : 'err');
  };

  /* ---------- IMPORT CSV ---------- */
  M.imp = function(){
    view = 'imp'; imp = null;
    show(head('IMPORT FROM YOUR BROKER')
      + '<div class="dim" style="line-height:1.5">Export your holdings (or your transactions) as CSV'
      + ' and drop the file here. Avanza: Min ekonomi → Innehav → Exportera.'
      + ' Nordnet: Portfölj → Innehav (or Transaktioner) → Exportera. Other brokers: any CSV'
      + ' with a name/ISIN/ticker column and a quantity column. The file is read on this PC only;'
      + ' only the ISIN/ticker goes to Yahoo to find the price feed.</div>'
      + '<div class="drop" id="mk-drop" onclick="document.getElementById(\'mk-file\').click()">'
      + 'DROP CSV HERE OR CLICK TO PICK</div>'
      + '<input type="file" id="mk-file" accept=".csv,.txt,.tsv,text/csv" style="display:none"'
      + ' onchange="__mk.file(this.files[0])">'
      + '<label>...OR PASTE THE ROWS (HEADER LINE FIRST)</label>'
      + '<textarea id="mk-paste" placeholder="Name;ISIN;Quantity;Average price"></textarea>'
      + '<div class="foot"><span class="sp"></span><button class="mk-btn" onclick="__mk.paste()">READ PASTED</button></div>'
      + '<div class="msg"></div><div id="mk-prev"></div>');
    const d = document.getElementById('mk-drop');
    d.addEventListener('dragover', function(ev){ ev.preventDefault(); d.classList.add('over'); });
    d.addEventListener('dragleave', function(){ d.classList.remove('over'); });
    d.addEventListener('drop', function(ev){ ev.preventDefault(); d.classList.remove('over');
      if(ev.dataTransfer.files[0]) M.file(ev.dataTransfer.files[0]); });
  };
  M.file = function(f){
    if(!f) return;
    if(f.size > 5e6){ msg('that file is over 5 MB - is it a CSV?', 'err'); return; }
    const rd = new FileReader();
    rd.onload = function(){
      const u8 = new Uint8Array(rd.result); let bin = '';
      for(let i = 0; i < u8.length; i += 0x8000) bin += String.fromCharCode.apply(null, u8.subarray(i, i + 0x8000));
      M.parse({op:'import_parse', b64: btoa(bin)}, f.name);
    };
    rd.readAsArrayBuffer(f);
  };
  M.paste = function(){
    const t = document.getElementById('mk-paste').value;
    if(!t.trim()){ msg('paste something first', 'err'); return; }
    M.parse({op:'import_parse', text: t}, 'pasted rows');
  };
  M.remap = function(){
    const mp = {};
    document.querySelectorAll('#mk-modal select[data-f]').forEach(function(s){
      if(s.value !== '') mp[s.dataset.f] = +s.value; });
    M.parse({op:'import_parse', mapping: mp}, imp ? imp.src : 'file');
  };
  M.parse = async function(req, src){
    msg('reading ' + src + ' and looking up price feeds...');
    const r = await call(req);
    if(view !== 'imp') return;
    imp = r; imp.src = src;
    M.preview();
  };
  M.preview = function(){
    const r = imp, P = document.getElementById('mk-prev');
    if(!P) return;
    const hdr = r.header || [];
    const FL = {name:'NAME', ticker:'TICKER', isin:'ISIN', shares:'QUANTITY', cost:'AVG PRICE',
      cost_total:'TOTAL COST', currency:'CURRENCY', kind:'TYPE', txtype:'BUY/SELL', price:'TRADE PRICE',
      fee:'FEE', date:'DATE'};
    const maps = (r.fields || Object.keys(FL)).map(function(f){
      const cur = (r.mapping || {})[f];
      return '<div><label>' + FL[f] + '</label><select data-f="' + f + '"><option value="">--</option>'
        + hdr.map(function(h, i){ return '<option value="' + i + '"' + (cur === i ? ' selected' : '')
          + '>' + esc(h || ('col ' + (i + 1))) + '</option>'; }).join('') + '</select></div>';
    }).join('');
    const mapBox = hdr.length ? '<details' + (r.ok ? '' : ' open') + '><summary class="dim" style="cursor:pointer;margin-top:8px">'
      + 'COLUMNS (' + esc(r.mode === 'trades' ? 'transactions file, rolled up' : 'holdings file')
      + ' · ' + esc(r.encoding || '') + ' · sep ' + esc(r.delimiter === '\t' ? 'TAB' : (r.delimiter || ''))
      + ' · decimal ' + esc(r.decimal || '') + ')</summary><div class="maps">' + maps + '</div>'
      + '<div class="foot"><span class="sp"></span><button class="mk-btn" onclick="__mk.remap()">RE-READ WITH THESE COLUMNS</button></div></details>' : '';
    if(!r.rows || !r.rows.length){
      msg(r.msg || 'nothing found', 'err'); P.innerHTML = mapBox; return;
    }
    const bad = r.rows.filter(function(x){ return !x.yahoo; }).length;
    msg(r.rows.length + ' position' + (r.rows.length > 1 ? 's' : '') + ' found'
      + (r.skipped ? ', ' + r.skipped + ' row(s) skipped' : '')
      + (bad ? ' · ' + bad + ' without a price feed: type a symbol or untick' : ''), bad ? 'err' : 'ok');
    const rows = r.rows.map(function(x, i){
      return '<tr' + (x.yahoo ? '' : ' class="bad"') + '><td><input type="checkbox" data-i="' + i + '"'
        + (x.yahoo ? ' checked' : '') + '></td>'
        + '<td><input data-k="name" data-i="' + i + '" value="' + mkA(x.name) + '"></td>'
        + '<td class="dim">' + esc(x.isin || x.ticker || '') + '</td>'
        + '<td><input data-k="yahoo" data-i="' + i + '" value="' + mkA(x.yahoo) + '" placeholder="symbol?"'
        + ' title="' + mkA(x.feed_name || '') + '"></td>'
        + '<td class="num">' + esc(fmt(x.shares)) + '</td>'
        + '<td class="num">' + (x.cost != null ? esc(fmt(x.cost)) : '<span class="dim">--</span>')
        + ' <span class="dim">' + esc(x.currency || '') + '</span></td></tr>';
    }).join('');
    P.innerHTML = '<table><tr><th></th><th>NAME</th><th>ISIN / TICKER</th><th>FEED</th>'
      + '<th style="text-align:right">QTY</th><th style="text-align:right">AVG BUY</th></tr>' + rows + '</table>'
      + mapBox
      + '<div class="foot"><span class="dim">MERGE keeps what you have and updates matches. '
      + 'REPLACE wipes the book first.</span><span class="sp"></span>'
      + '<button class="mk-btn" data-lab="REPLACE BOOK" onclick="__mk.commit(\'replace\')">REPLACE BOOK</button>'
      + '<button class="mk-btn pri" onclick="__mk.commit(\'merge\')">MERGE INTO BOOK</button></div>';
  };
  M.commit = async function(mode){
    const btn = event && event.target;
    if(mode === 'replace' && btn && btn.dataset.armed !== '1'){
      btn.dataset.armed = '1'; btn.textContent = 'WIPES CURRENT BOOK - CLICK AGAIN';
      setTimeout(function(){ if(btn){ btn.dataset.armed = ''; btn.textContent = 'REPLACE BOOK'; } }, 3000);
      return;
    }
    const out = [];
    imp.rows.forEach(function(x, i){
      const cb = document.querySelector('#mk-modal input[type=checkbox][data-i="' + i + '"]');
      if(!cb || !cb.checked) return;
      const g = function(k){ const e = document.querySelector('#mk-modal input[data-k="' + k + '"][data-i="' + i + '"]');
        return e ? e.value.trim() : ''; };
      out.push({ name: g('name') || x.name, yahoo: g('yahoo').toUpperCase(), isin: x.isin,
                 kind: x.kind, shares: x.shares, cost: x.cost });
    });
    if(!out.length){ msg('nothing ticked', 'err'); return; }
    const miss = out.filter(function(x){ return !x.yahoo; });
    if(miss.length){ msg(miss.length + ' ticked row(s) have no feed symbol', 'err'); return; }
    msg('saving...');
    const r = await call({op:'import_commit', mode: mode, rows: out});
    if(!r.ok){ msg(r.msg || 'import failed', 'err'); return; }
    M.toast(r.msg); M.close();
  };

  M.toast = function(t){
    const el = document.getElementById('lstock-body');
    if(!el || !t) return;
    let n = document.getElementById('mk-toast');
    if(!n){ n = document.createElement('div'); n.id = 'mk-toast'; n.className = 'dim-note';
      n.style.cssText = 'color:var(--cyan,#00E5FF);margin:0 0 4px'; el.parentNode.insertBefore(n, el); }
    n.textContent = '> ' + t;
    clearTimeout(M._tt); M._tt = setTimeout(function(){ if(n.parentNode) n.remove(); }, 6000);
  };
  M.key = function(ev){ if(ev.key === 'Escape' && view) M.close(); };
  return M;
})();
if(window.__mkKey) document.removeEventListener('keydown', window.__mkKey);
window.__mkKey = function(ev){ if(window.__mk) window.__mk.key(ev); };
document.addEventListener('keydown', window.__mkKey);

/* ==== RIGHT-CLICK IDENTITY MENU, v5 (2026-12-05: + EDIT / REMOVE) ====
   BEHAVIOR (window.__stockCtxBuild) is redefined by every module eval;
   BINDING tears down this module's previous listeners and binds fresh. */
window.__stockCtxBuild = function(menu, card, ev){
  const name  = card.dataset.name  || '?';
  const isin  = card.dataset.isin  || '';
  const yahoo = card.dataset.yahoo || '';
  const idx   = card.dataset.idx;
  /* links verified 2026-12-05: stocks -> finance.yahoo.com/quote/<sym>;
     funds (0P... symbols) 404 there, use the ISIN lookup instead */
  const isFund = (yahoo.indexOf('0P') === 0);
  const urlLink = (isFund && isin)
    ? 'https://finance.yahoo.com/lookup/?s=' + encodeURIComponent(isin)
    : 'https://finance.yahoo.com/quote/' + encodeURIComponent(yahoo);
  menu.innerHTML =
    '<div class="ctx-name">' + esc(name) + '</div>'
    + (isin ? '<div class="ctx-info">ISIN <b>' + esc(isin) + '</b></div>' : '')
    + '<div class="ctx-info">FEED SYM <b>' + esc(yahoo) + '</b></div>'
    + (idx != null ? '<button data-mk="edit" data-idx="' + mkA(idx) + '">EDIT HOLDING</button>'
      + '<button data-mk="del" data-idx="' + mkA(idx) + '">REMOVE FROM BOOK</button>'
      + '<div class="ctx-sep"></div>' : '')
    + (isin ? '<button data-copy="' + mkA(isin) + '">COPY ISIN</button>' : '')
    + '<button data-copy="' + mkA(yahoo) + '">COPY FEED SYMBOL</button>'
    + '<button data-copy="' + mkA(urlLink) + '">COPY YAHOO FINANCE LINK</button>'
    + '<div class="ctx-hint">paste into any browser / app</div>';
  menu.style.display = 'block';
  const mw = menu.offsetWidth, mh = menu.offsetHeight;
  menu.style.left = Math.min(ev.clientX, window.innerWidth - mw - 8) + 'px';
  menu.style.top  = Math.min(ev.clientY, window.innerHeight - mh - 8) + 'px';
};
(function(){
  if(window.__stockCtxCleanup){
    try{ window.__stockCtxCleanup(); }catch(e){}
  }
  const regs = [];
  function on(type, fn){ document.addEventListener(type, fn); regs.push([type, fn]); }
  window.__stockCtxCleanup = function(){
    for(const [type, fn] of regs){ try{ document.removeEventListener(type, fn); }catch(e){} }
    regs.length = 0;
  };
  function getMenu(){
    let m = document.getElementById('ctx-stock');
    if(!m){ m = document.createElement('div'); m.id = 'ctx-stock'; document.body.appendChild(m); }
    return m;
  }
  on('contextmenu', function(ev){
    const card = ev.target.closest('#lstock [data-ctx="pos"]');
    if(!card) return;
    ev.preventDefault();
    if(typeof window.__stockCtxBuild !== 'function') return;
    window.__stockCtxBuild(getMenu(), card, ev);
  });
  on('mousedown', function(ev){
    const m = document.getElementById('ctx-stock');
    if(m && !m.contains(ev.target)) m.style.display = 'none';
  });
  on('click', function(ev){
    const menu = document.getElementById('ctx-stock');
    if(!menu || !menu.contains(ev.target)) return;
    const a = ev.target.closest('button[data-mk]');
    if(a){
      const i = +a.dataset.idx;
      if(a.dataset.mk === 'edit'){ menu.style.display = 'none'; window.__mk.form(i); return; }
      if(a.dataset.armed !== '1'){ a.dataset.armed = '1'; a.textContent = 'SURE? CLICK AGAIN'; return; }
      menu.style.display = 'none';
      const p = ((window.__mkLast || {}).book || [])[i];
      if(p) window.pywebview.api.lane_cmd('stock', JSON.stringify({op:'delete', index:i, was:p.yahoo}))
        .then(function(r){ try{ window.__mk.toast(JSON.parse(r).msg); }catch(e){} });
      return;
    }
    const b = ev.target.closest('button[data-copy]');
    if(!b) return;
    const txt = b.getAttribute('data-copy');
    try{
      if(navigator.clipboard && navigator.clipboard.writeText){
        navigator.clipboard.writeText(txt);
      } else {
        const ta = document.createElement('textarea');
        ta.value = txt; document.body.appendChild(ta);
        ta.select(); document.execCommand('copy'); ta.remove();
      }
      b.textContent = 'COPIED ✓';
      setTimeout(function(){ menu.style.display = 'none'; }, 500);
    }catch(e){ b.textContent = 'COPY FAILED'; }
  });
  on('keydown', function(ev){
    if(ev.key === 'Escape'){
      const m = document.getElementById('ctx-stock');
      if(m) m.style.display = 'none';
    }
  });
})();
"""
