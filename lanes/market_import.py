"""MARKET IMPORT - broker CSV -> holdings, for the MARKET lane (not a lane).

Pure parsing, no network, no config writes: stock_lane.py calls parse()
and does the symbol lookups + the save itself. Loaded lazily by the lane
and reloaded when this file changes (same trick as files_engine.py).

What it reads
  * Holdings exports (one row per position): Avanza "Innehav", Nordnet
    "Innehav"/positions, most English broker exports, any hand-made sheet.
  * Transaction exports (one row per buy/sell): Avanza "Transaktioner",
    Nordnet "Transaktioner och notor". Buys and sells are rolled up into
    a position + average buy price. Dividends, deposits, fees: skipped.
Header names are matched by alias (Swedish, Norwegian, Danish, English),
so a renamed column usually still lands. When it does not, the preview
lets the user pick each column by hand (mapping=...).

Robust to: UTF-8 / UTF-8 BOM / UTF-16 (Nordnet) / cp1252 files, ; , tab |
separators, decimal comma or point, "1 234,56" with (nb)spaces, and
UTF-8 text that was mangled through cp1252 once ("Ã¤" -> "ä").
"""
import csv
import io
import re
import unicodedata

FIELDS = ["name", "ticker", "isin", "shares", "cost", "cost_total",
          "currency", "kind", "txtype", "price", "fee", "date"]

# normalized header text -> field. Matched exact first, then "starts with".
ALIASES = {
    "name": ["namn", "name", "vardepapper", "vardepapper/beskrivning",
             "verdipapir", "vaerdipapirer", "vaerdipapir", "instrument",
             "security", "security name", "holding", "beskrivning",
             "description", "instrumentnamn", "fond", "aktie"],
    "ticker": ["kortnamn", "ticker", "symbol", "kortnavn", "short name",
               "tickersymbol", "kod"],
    "isin": ["isin", "isin-kod", "isin kod", "isin code"],
    "shares": ["antal", "volym", "quantity", "qty", "shares", "units",
               "antall", "andelar", "antal andelar", "number of shares",
               "position", "holding quantity"],
    "cost": ["gav", "anskaffningskurs", "average price", "avg price",
             "avg. price", "average cost", "avg cost", "cost per share",
             "inkopskurs", "snittkurs", "genomsnittlig anskaffningskurs",
             "kjopskurs", "gak", "gennemsnitskurs", "purchase price",
             "unit cost", "average buy price"],
    "cost_total": ["anskaffningsvarde", "inkopsvarde", "indkobsvaerdi",
                   "anskaffelsesverdi", "kostpris", "cost basis",
                   "total cost", "book cost", "invested"],
    "currency": ["valuta", "currency", "handelsvaluta", "ccy",
                 "instrumentvaluta"],
    "kind": ["vardepapperstyp", "instrumenttyp", "instrument type",
             "asset type", "security type", "asset class", "typ", "type"],
    "txtype": ["typ av transaktion", "transaktionstyp", "transaksjonstype",
               "transaction type", "action", "activity", "transaktion"],
    "price": ["kurs", "price", "pris", "share price", "trade price"],
    "fee": ["courtage", "kurtage", "fee", "fees", "commission",
            "avgifter", "totala avgifter", "samlede afgifter",
            "totale avgifter"],
    "date": ["datum", "date", "affarsdag", "handelsdag", "bokforingsdag",
             "trade date", "handelsdato", "bokforingsdato", "bogforingsdag",
             "transaction date"],
}

BUY_WORDS = ("kop", "kopt", "buy", "bought", "kob", "kjop", "kjopt",
             "osto", "purchase", "kop fond", "fondkop")
SELL_WORDS = ("salj", "salt", "sell", "sold", "salg", "myynti", "sale",
              "salj fond", "fondsalj")


def _fold(s):
    """lowercase, strip accents (ä->a, ø->o, æ->ae), squeeze spaces."""
    s = str(s or "").strip().lower()
    s = s.replace("æ", "ae").replace("ø", "o").replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s)


def fix_mojibake(s):
    """'GÃ¶teborg' -> 'Göteborg' (UTF-8 bytes once read as cp1252)."""
    if not s or not any(c in s for c in "ÃÂÅšž"):
        return s
    try:
        t = s.encode("cp1252").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s
    return t if len(t) < len(s) else s


def decode_bytes(raw):
    """bytes -> text. BOMs first, then UTF-16 sniff, UTF-8, cp1252."""
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8", "replace"), "utf-8-sig"
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16", "replace"), "utf-16"
    head = raw[:400]
    if head and head.count(b"\x00") > len(head) // 4:
        # UTF-16 without BOM: zero byte on odd (LE) or even (BE) index
        le = head[1::2].count(b"\x00") > head[0::2].count(b"\x00")
        enc = "utf-16-le" if le else "utf-16-be"
        return raw.decode(enc, "replace"), enc
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace"), "cp1252"


def _delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:15]
    best, score = ",", -1
    for d in (";", "\t", ",", "|"):
        counts = [l.count(d) for l in lines if l.count(d)]
        if not counts:
            continue
        mode = max(set(counts), key=counts.count)   # title lines have none
        same = counts.count(mode)
        s = same * 100 + mode
        if s > score:
            best, score = d, s
    return best


_NUM_RE = re.compile(r"^[+-]?[\d.,]+$")


def _decimal_mark(rows, cols):
    """',' or '.' for the whole file, by voting over numeric cells."""
    comma = point = 0
    for r in rows[:200]:
        for c in cols:
            if c is None or c >= len(r):
                continue
            v = re.sub(r"[\s  ']", "", r[c])
            if not _NUM_RE.match(v):
                continue
            if "," in v and "." in v:
                if v.rfind(",") > v.rfind("."):
                    comma += 1
                else:
                    point += 1
            elif re.search(r",\d{1,2}$|,\d{4,}$", v):
                comma += 1
            elif re.search(r"\.\d{1,2}$|\.\d{4,}$", v):
                point += 1
    return "," if comma > point else "."


def to_num(s, dec="."):
    """'1 234,56' / '1,234.56' / '-12' / '' -> float or None."""
    if s is None:
        return None
    v = re.sub(r"[\s  ']", "", str(s))
    v = re.sub(r"[A-Za-z%]+$", "", v)          # trailing ccy/unit, '12 SEK'
    v = v.replace("−", "-")
    if v in ("", "-", "--", "+"):
        return None
    if "," in v and "." in v:
        dec = "," if v.rfind(",") > v.rfind(".") else "."
    if dec == ",":
        v = v.replace(".", "").replace(",", ".")
    else:
        v = v.replace(",", "")
    try:
        return float(v)
    except ValueError:
        return None


def guess_mapping(header):
    """header cells -> {field: column index}. Exact alias match beats a
    'starts with' match; a column is used once. GAV-in-instrument-currency
    beats 'GAV (SEK)'."""
    norm = [_fold(h) for h in header]
    out = {}
    used = set()
    for exact in (True, False):
        for field in FIELDS:
            if field in out:
                continue
            for alias in ALIASES[field]:
                hit = None
                for i, h in enumerate(norm):
                    if i in used:
                        continue
                    if (h == alias) if exact else (
                            h.startswith(alias + " ") or h.startswith(alias + "(")):
                        hit = i
                        break
                if hit is not None:
                    out[field] = hit
                    used.add(hit)
                    break
    return out


def _find_header(rows):
    """Index of the header row: the first of the top rows that maps a
    name/isin/ticker AND a quantity. Some exports put a title line first."""
    for i, r in enumerate(rows[:10]):
        m = guess_mapping(r)
        if ("shares" in m) and ({"name", "isin", "ticker"} & set(m)):
            return i, m
    # nothing recognised: header = first row as wide as most rows
    widths = [len(r) for r in rows[:50]]
    common = max(set(widths), key=widths.count) if widths else 0
    i = next((n for n, r in enumerate(rows[:10]) if len(r) == common), 0)
    return i, guess_mapping(rows[i] if rows else [])


def _kind(raw):
    k = _fold(raw)
    if not k:
        return ""
    if "etf" in k or "exchange traded" in k or "borshandlad" in k:
        return "etf"
    if "fond" in k or "fund" in k or "rahasto" in k:
        return "fund"
    if any(w in k for w in ("aktie", "stock", "equity", "share", "osake", "aksje")):
        return "stock"
    return ""


def _tx(raw):
    t = _fold(raw)
    t = re.sub(r"[^a-z ]", " ", t).strip()
    words = t.split()
    first = words[0] if words else ""
    if t in BUY_WORDS or first in BUY_WORDS:
        return "buy"
    if t in SELL_WORDS or first in SELL_WORDS:
        return "sell"
    return ""


def parse(raw, mapping=None):
    """bytes (or str) of a CSV -> {
        ok, msg, encoding, delimiter, decimal, mode ('holdings'|'trades'),
        header: [...], mapping: {field: idx}, rows: [holding...],
        skipped: n, sample: first raw rows }
    holding = {name, ticker, isin, shares, cost, currency, kind}
    cost is per unit in the row's currency, or None.
    """
    if isinstance(raw, str):
        text, enc = raw, "text"
    else:
        text, enc = decode_bytes(raw)
    text = text.lstrip("﻿")
    if not text.strip():
        return {"ok": False, "msg": "file is empty"}
    delim = _delimiter(text)
    rows = [r for r in csv.reader(io.StringIO(text), delimiter=delim)
            if any(c.strip() for c in r)]
    if len(rows) < 2:
        return {"ok": False, "msg": "no data rows found"}
    rows = [[fix_mojibake(c.strip()) for c in r] for r in rows]
    hi, auto = _find_header(rows)
    header = rows[hi]
    body = rows[hi + 1:]
    m = {}
    if mapping:
        for f, i in mapping.items():
            if f in FIELDS and i is not None and str(i) != "":
                try:
                    i = int(i)
                except (TypeError, ValueError):
                    continue
                if 0 <= i < len(header):
                    m[f] = i
    else:
        m = auto
    dec = _decimal_mark(body, [m.get(k) for k in
                               ("shares", "cost", "cost_total", "price", "fee")])

    def cell(r, f):
        i = m.get(f)
        return r[i] if i is not None and i < len(r) else ""

    # trades file? a txtype column (or a 'type' column) holding buy/sell words
    tcol = "txtype" if "txtype" in m else None
    if tcol is None and "kind" in m:
        if sum(1 for r in body[:50] if _tx(cell(r, "kind"))) >= 1 \
                and "price" in m:
            m["txtype"] = m.pop("kind")
            tcol = "txtype"
    mode = "trades" if tcol else "holdings"

    if not ({"name", "isin", "ticker"} & set(m)) or "shares" not in m:
        return {"ok": False, "header": header, "mapping": m, "mode": mode,
                "encoding": enc, "delimiter": delim, "decimal": dec,
                "sample": body[:5], "rows": [], "skipped": len(body),
                "msg": "could not find a name/ISIN/ticker column and a "
                       "quantity column - pick them below"}

    out, skipped = [], 0
    if mode == "holdings":
        for r in body:
            name, isin = cell(r, "name"), cell(r, "isin").upper()
            ticker = cell(r, "ticker")
            sh = to_num(cell(r, "shares"), dec)
            if not (name or isin or ticker) or not sh or sh <= 0:
                skipped += 1
                continue
            if _fold(name) in ("totalt", "total", "summa", "sum"):
                skipped += 1
                continue
            cost = to_num(cell(r, "cost"), dec)
            if cost is None:
                tot = to_num(cell(r, "cost_total"), dec)
                cost = (tot / sh) if tot else None
            out.append({"name": name, "ticker": ticker, "isin": isin,
                        "shares": sh, "cost": cost,
                        "currency": cell(r, "currency").upper(),
                        "kind": _kind(cell(r, "kind")),
                        "cost_ccy_hint": header[m["cost"]] if "cost" in m else ""})
    else:
        # roll trades up. Exports are newest-first; replay oldest-first.
        trades = []
        for n, r in enumerate(body):
            t = _tx(cell(r, "txtype"))
            if not t:
                skipped += 1
                continue
            q = to_num(cell(r, "shares"), dec)
            if not q:
                skipped += 1
                continue
            trades.append((cell(r, "date"), n, t, abs(q), r))
        dates = [x[0] for x in trades]
        if dates and all(re.match(r"\d{4}-\d{2}-\d{2}", d or "") for d in dates):
            trades.sort(key=lambda x: (x[0], -x[1]))
        else:
            trades.reverse()
        book = {}
        for _, _, t, q, r in trades:
            isin = cell(r, "isin").upper()
            name = cell(r, "name")
            key = isin or _fold(name) or cell(r, "ticker")
            p = book.setdefault(key, {"name": name, "ticker": cell(r, "ticker"),
                                      "isin": isin, "shares": 0.0, "basis": 0.0,
                                      "currency": cell(r, "currency").upper(),
                                      "kind": "", "priced": True})
            if name and not p["name"]:
                p["name"] = name
            px = to_num(cell(r, "price"), dec)
            fee = abs(to_num(cell(r, "fee"), dec) or 0.0)
            if t == "buy":
                if px is None:
                    p["priced"] = False
                else:
                    p["basis"] += q * px + fee
                p["shares"] += q
            else:
                if p["shares"] > 0:
                    keep = max(0.0, p["shares"] - q) / p["shares"]
                    p["basis"] *= keep
                p["shares"] = max(0.0, p["shares"] - q)
        for p in book.values():
            if p["shares"] <= 1e-9:
                continue
            cost = (p["basis"] / p["shares"]) if (p["priced"] and p["basis"]) else None
            out.append({"name": p["name"], "ticker": p["ticker"],
                        "isin": p["isin"], "shares": round(p["shares"], 6),
                        "cost": cost, "currency": p["currency"],
                        "kind": "", "cost_ccy_hint": ""})
    for o in out:
        if o["cost"] is not None:
            o["cost"] = round(o["cost"], 4)
    return {"ok": bool(out), "encoding": enc, "delimiter": delim,
            "decimal": dec, "mode": mode, "header": header, "mapping": m,
            "rows": out, "skipped": skipped, "sample": body[:5],
            "msg": "" if out else "no positions found in this file"}
