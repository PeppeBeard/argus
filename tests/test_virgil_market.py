"""VIRGIL reads the MARKET lane the way the tile does: the stock lane's own
collect() output in the board snapshot (book + cached quotes + FX), never a
PORTFOLIO constant that no longer exists. No book = 'no data', never 0 SEK.
Fake book, fake quotes, temp ARGUS_HOME. python tests\\test_virgil_market.py"""
import json
import os
import sys
import tempfile

HOME = tempfile.mkdtemp(prefix="argus-virgil-market-")
os.environ["ARGUS_HOME"] = HOME
BOOK = [{"name": "Fake Alpha", "yahoo": "FAKEA.ST", "isin": "", "kind": "stock",
         "shares": 10.0, "cost": 80.0},
        {"name": "Fake Beta", "yahoo": "FAKEB", "isin": "", "kind": "stock",
         "shares": 5.0, "cost": None},
        {"name": "Fake Gamma", "yahoo": "FAKEC.L", "isin": "", "kind": "etf",
         "shares": 2.0, "cost": None}]
with open(os.path.join(HOME, "config.json"), "w", encoding="utf-8") as f:
    json.dump({"portfolio": BOOK}, f)
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))

import local_ai as ai             # noqa: E402
import overwatch_auth             # noqa: E402

overwatch_auth.unlocked = lambda: True
RAIL = []
ai.rail = lambda task, event, msg: RAIL.append((event, task, msg))
ai.enabled = lambda: False        # facts only, no model
ai._maybe_compact = lambda: None
ai._CFG["console"] = None

QUOTES = {"FAKEA.ST": {"price": 100.0, "prev_close": 95.0, "currency": "SEK",
                       "hist": []},
          "FAKEB": {"price": 20.0, "prev_close": 19.0, "currency": "USD",
                    "hist": []},
          "FAKEC.L": {"price": 500.0, "currency": "GBp", "hist": []}}
STOCK = {"quotes": QUOTES, "fx": {"USD": 10.0, "GBP": 13.0}, "fx_base": "SEK",
         "ok_at": 0, "err": "", "swept": True, "book": BOOK, "base": "SEK"}
SNAP = {"stock": STOCK}
ai._CFG["snapshot"] = lambda: SNAP


def answer(q):
    RAIL.clear()
    ai._CHAT_PENDING[0] += 1
    ai._answer(q, None)
    return [m for e, _, m in RAIL if e == "STEP"]


def test_market_read_matches_the_tile_math():
    m = json.loads(ai.t_market_read())
    # 10*100 SEK + 5*20 USD*10 + 2*500 GBp/100*13
    assert m["base"] == "SEK" and m["capital"] == 1000 + 1000 + 130
    assert m["day_pl"] == 50 + 50                    # GBp row has no prev close
    assert m["total_pl"] == 200                      # only rows with a cost
    assert [r["name"] for r in m["holdings"]] == ["Fake Alpha", "Fake Beta",
                                                  "Fake Gamma"]
    assert not m["offline"]


def test_market_question_is_a_grounded_fact():
    assert ai._fact_kind("how's my portfolio doing?") == "market"
    assert ai._fact_kind("what's my capital and p/l") == "market"
    assert ai._fact_kind("are the smb shares up?") == "services"
    steps = answer("how's my portfolio doing?")
    assert steps[0] == "checked: MARKET lane (book, cached quotes)"
    assert "[board] MARKET capital 2 130 SEK" in steps
    assert "[board] day P/L +100 SEK" in steps
    assert any(s.startswith("[board] Fake Alpha: value 1 000 SEK") for s in steps)
    assert ai.market_line().startswith("MARKET: capital 2 130 SEK")


def test_missing_fx_puts_holding_offline_not_zero():
    STOCK["fx"] = {"USD": 10.0}
    try:
        m = json.loads(ai.t_market_read())
        assert m["offline"] == ["Fake Gamma"] and m["capital"] == 2000
    finally:
        STOCK["fx"] = {"USD": 10.0, "GBP": 13.0}


def no_zero(text):
    assert "0 SEK" not in text.replace("1 000", "").replace("2 130", ""), text
    assert '"capital": 0' not in text, text


def test_no_book_says_no_data():
    real = STOCK["book"]
    STOCK["book"] = []
    try:
        t = ai.t_market_read()
        assert t.startswith("no data") and "empty" in t
        no_zero(t)
        steps = answer("how's my portfolio?")
        assert steps[1].startswith("[board] no data")
        for s in steps:
            no_zero(s)
        assert ai.market_line().startswith("MARKET: no data")
    finally:
        STOCK["book"] = real


def test_no_lane_in_snapshot_says_no_data():
    SNAP.pop("stock")
    try:
        t = ai.t_market_read()
        assert t.startswith("no data") and "3 holding(s)" in t
        no_zero(t)
        ai._CFG["snapshot"] = None
        assert ai.t_market_read().startswith("no data")
    finally:
        SNAP["stock"] = STOCK
        ai._CFG["snapshot"] = lambda: SNAP


def test_no_quotes_yet_says_no_data():
    STOCK["quotes"] = {}
    try:
        t = ai.t_market_read()
        assert t.startswith("no data") and "no prices yet" in t
    finally:
        STOCK["quotes"] = QUOTES


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("PASS", name)
