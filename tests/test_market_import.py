"""market_import parser tests. Fake positions only (never a real book)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lanes"))
import market_import as mi

AVANZA_HOLD = ("Kontonummer;Namn;Kortnamn;Volym;Marknadsvärde;GAV (SEK);GAV;Valuta;Land;ISIN;Marknad;Typ\n"
               "1234567;Volvo B;VOLV B;12;3 456,78;250,10;250,10;SEK;SE;SE0000115446;XSTO;STOCK\n"
               "1234567;Apple Inc;AAPL;3;6 100,00;1 900,00;180,5;USD;US;US0378331005;XNAS;STOCK\n"
               "1234567;Exempelfonden Världen Index;;10,5;5 000;400,2;400,2;SEK;SE;SE0000000001;;FUND\n")

AVANZA_TX = ("Datum;Konto;Typ av transaktion;Värdepapper/beskrivning;Antal;Kurs;Belopp;Courtage;Valuta;ISIN\n"
             "2025-03-01;ISK;Sälj;Volvo B;-5;300,00;1500,00;1,00;SEK;SE0000115446\n"
             "2025-02-01;ISK;Utdelning;Volvo B;10;7,00;70,00;0;SEK;SE0000115446\n"
             "2025-01-15;ISK;Köp;Volvo B;5;260,00;-1300,00;1,00;SEK;SE0000115446\n"
             "2025-01-01;ISK;Köp;Volvo B;10;240,00;-2400,00;1,00;SEK;SE0000115446\n"
             "2025-01-01;ISK;Insättning;;;;10000;;SEK;\n")

NORDNET_TX = ("Id\tBokföringsdag\tAffärsdag\tLikviddag\tDepå\tTransaktionstyp\tVärdepapper\tISIN\tAntal\tKurs\tRänta\tTotala Avgifter\tValuta\tBelopp\n"
              "2\t2025-04-02\t2025-04-01\t2025-04-03\t1\tKÖPT\tSandvik\tSE0000667891\t4\t200,5\t0\t0\tSEK\t-802\n"
              "1\t2025-03-02\t2025-03-01\t2025-03-03\t1\tKÖPT\tSandvik\tSE0000667891\t6\t190\t0\t0\tSEK\t-1140\n")

GENERIC = ("Symbol,Description,Quantity,Average Cost,Currency\n"
           "MSFT,Microsoft Corp,\"1,000\",250.25,USD\n"
           "VTI,Vanguard Total Stock Market ETF,7.5,200,USD\n"
           "Total,,,,\n")


def test_avanza_holdings_cp1252_and_utf8():
    for raw in (AVANZA_HOLD.encode("utf-8-sig"), AVANZA_HOLD.encode("cp1252"),
                AVANZA_HOLD.encode("utf-8")):
        r = mi.parse(raw)
        assert r["ok"], r
        assert r["mode"] == "holdings"
        names = [x["name"] for x in r["rows"]]
        assert "Exempelfonden Världen Index" in names
        v = r["rows"][0]
        assert v["ticker"] == "VOLV B" and v["shares"] == 12 and v["cost"] == 250.10
        a = r["rows"][1]
        assert a["cost"] == 180.5 and a["currency"] == "USD"   # GAV, not GAV (SEK)
        assert r["rows"][2]["shares"] == 10.5 and r["rows"][2]["kind"] == "fund"


def test_mojibake_repaired():
    raw = AVANZA_HOLD.encode("utf-8").decode("cp1252", "replace").encode("utf-8")
    r = mi.parse(raw)
    assert "Exempelfonden Världen Index" in [x["name"] for x in r["rows"]]


def test_avanza_transactions_rollup():
    r = mi.parse(AVANZA_TX.encode("utf-8"))
    assert r["ok"] and r["mode"] == "trades", r
    (p,) = r["rows"]
    assert p["isin"] == "SE0000115446" and p["shares"] == 10
    # bought 10@240+1, 5@260+1 => basis 3702 for 15; sold 5 => 2/3 kept
    assert abs(p["cost"] - 3702 / 15) < 1e-3


def test_nordnet_utf16_tab():
    r = mi.parse(NORDNET_TX.encode("utf-16"))
    assert r["ok"] and r["mode"] == "trades" and r["delimiter"] == "\t", r
    (p,) = r["rows"]
    assert p["shares"] == 10 and abs(p["cost"] - (802 + 1140) / 10) < 1e-3


def test_generic_english_thousands():
    r = mi.parse(GENERIC.encode("utf-8"))
    assert r["ok"], r
    assert [x["ticker"] for x in r["rows"]] == ["MSFT", "VTI"]
    assert r["rows"][0]["shares"] == 1000 and r["rows"][0]["cost"] == 250.25


def test_manual_mapping_and_title_line():
    raw = "My export 2025\nA;B;C\nFoo AB;7;12,5\n".encode("utf-8")
    r = mi.parse(raw)
    assert not r["ok"]
    r = mi.parse(raw, {"name": 0, "shares": 1, "cost": 2})
    assert r["ok"] and r["rows"][0]["shares"] == 7 and r["rows"][0]["cost"] == 12.5


def test_numbers():
    assert mi.to_num("1 234,56", ",") == 1234.56
    assert mi.to_num("1.234,56") == 1234.56
    assert mi.to_num("1,234.56") == 1234.56
    assert mi.to_num("12 SEK", ",") == 12
    assert mi.to_num("") is None and mi.to_num("-") is None


def test_empty_and_junk():
    assert not mi.parse(b"")["ok"]
    assert not mi.parse(b"just one line")["ok"]
