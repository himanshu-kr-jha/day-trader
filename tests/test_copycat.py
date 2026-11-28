import io
import json
import os
import tempfile
import time
import unittest
import urllib.error
import zipfile
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

mf = load("trader-copycat", "mfport")
size = load("trader-budget", "size")
DIR = os.path.join(FIX, "trader-copycat")
EQUITY_L = os.path.join(FIX, "nse", "EQUITY_L.csv")
# Real files from amc.ppfas.com/downloads/portfolio-disclosure/ (Parag Parikh Flexi Cap Fund,
# PPFCF), downloaded 2026-11-28 and kept byte for byte.
SEP = os.path.join(DIR, "PPFCF_PPFAS_Monthly_Portfolio_Report_September_30_2026.xlsx")
OCT = os.path.join(DIR, "PPFCF_PPFAS_Monthly_Portfolio_Report_October_31_2026.xlsx")
# PPFAS's all-schemes file for October 2026: a real .xlsx that PPFAS names ".xls". Trimmed only
# by dropping the logo images and drawings; every worksheet, string and number is the original.
ALL = os.path.join(DIR, "PPFAS_Monthly_Portfolio_Report_October_31_2026.xls")
# Made up to test a second layout (split header, % as 0-100, value in Rs crore, a BSE-only ISIN).
SYN = os.path.join(DIR, "synthetic_other_layout.csv")


def emap():
    with open(EQUITY_L, encoding="utf-8-sig") as fh:
        return mf.parse_equity_list(fh.read())


def positions(path, scheme=None):
    p = mf.load_portfolio(path, scheme)
    return p, mf.resolve(p, emap())


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mf.main(args)
    return code, out.getvalue(), err.getvalue()


OFF = ["--equity-list", EQUITY_L]


class RealOctober(unittest.TestCase):
    def test_header_date_and_net_assets(self):
        p, _ = positions(OCT)
        m = p["meta"]
        self.assertEqual(m["scheme"], "Parag Parikh Flexi Cap Fund")
        self.assertEqual(m["sheet"], "PPFCF")
        self.assertEqual(m["as_of"], "2026-10-31")
        self.assertEqual(m["header_row"], 4)
        self.assertTrue(m["grand_total_found"])
        self.assertTrue(m["pct_stored_as_fraction"])
        self.assertEqual(m["net_assets_lakh"], 14678453.25)  # ₹1,46,784.53 crore
        self.assertEqual(len(p["rows"]), 108)

    def test_where_the_money_is(self):
        _, pos = positions(OCT)
        b = mf.breakdown(pos)
        self.assertEqual(b, {"equity": 75.25, "equity_unmapped": 0.0, "arbitrage": 1.34, "foreign": 10.07,
                             "reit": 5.9, "debt": 3.79, "fund_units": 0.39, "cash": 3.26})
        self.assertAlmostEqual(sum(b.values()), 100.0, places=2)

    def test_stocks_and_symbols(self):
        _, pos = positions(OCT)
        stocks = [p for p in pos if p["kind"] == "equity"]
        self.assertEqual(len(stocks), 33)
        self.assertEqual([(p["symbol"], p["pct_of_nav"]) for p in stocks[:5]],
                         [("HDFCBANK", 7.49), ("POWERGRID", 5.63), ("ITC", 5.49), ("ICICIBANK", 5.48),
                          ("COALINDIA", 4.95)])
        mm = next(p for p in stocks if p["isin"] == "INE101A01026")
        self.assertEqual((mm["symbol"], mm["quantity"], mm["value_lakh"]), ("M&M", 20410025, 579705.94))
        self.assertEqual(stocks[-1]["symbol"], "SWARAJENG")

    def test_what_is_not_copied(self):
        _, pos = positions(OCT)
        foreign = [(p["name"], p["pct_of_nav"]) for p in pos if p["kind"] == "foreign"]
        self.assertEqual(foreign, [("Alphabet Inc A", 3.42), ("Netflix Inc", 3.06), ("Amazon Com Inc", 2.17),
                                   ("Microsoft Corp", 1.42)])
        reits = [p["isin"] for p in pos if p["kind"] == "reit"]
        self.assertEqual(reits, ["INE041025011", "INE1JAR25012", "INE0FDU25010"])
        arb = [p for p in pos if p["kind"] == "arbitrage"]
        self.assertEqual(len(arb), 23)
        self.assertEqual((arb[0]["symbol"], arb[0]["pct_of_nav"]), ("RELIANCE", 0.28))
        # RELIANCE is held only as an arbitrage, so it is never a copy candidate
        self.assertFalse(any(p["symbol"] == "RELIANCE" and p["kind"] == "equity" for p in pos))

    def test_derivatives_after_the_grand_total_are_not_holdings(self):
        p, _ = positions(OCT)
        d = p["meta"]["derivatives"]
        self.assertEqual(len(d), 23)
        self.assertEqual(d[0], {"name": "Reliance Industries Limited November 2026 Future",
                                "underlying": "Reliance Industries Limited", "side": "short",
                                "quantity": 3501000.0, "pct_of_aum": -0.28})
        self.assertEqual(p["meta"]["unmatched_short_futures"], [])

    def test_copy_top_ten_renormalised(self):
        _, pos = positions(OCT)
        w, skipped = mf.copy_weights(pos, top=10)
        self.assertEqual([x["ticker"] for x in w],
                         ["HDFCBANK", "POWERGRID", "ITC", "ICICIBANK", "COALINDIA", "KOTAKBANK", "BAJAJHLDNG",
                          "HCLTECH", "M&M", "INFY"])
        self.assertEqual([x["weight"] for x in w], [14.83, 11.15, 10.87, 10.85, 9.8, 9.63, 9.21, 8.99, 7.82, 6.83])
        self.assertAlmostEqual(sum(x["weight"] for x in w), 100.0, delta=0.05)
        self.assertAlmostEqual(sum(x["pct_of_nav"] for x in w), 50.49, places=2)
        whys = [s["why"] for s in skipped]
        self.assertEqual(sum(1 for y in whys if y == "outside the top 10"), 23)
        self.assertEqual(sum(1 for y in whys if y.startswith("arbitrage")), 23)
        self.assertEqual(sum(1 for y in whys if y.startswith("foreign")), 4)
        self.assertEqual(sum(1 for y in whys if y.startswith("REITs")), 3)

    def test_copy_filters(self):
        _, pos = positions(OCT)
        w, skipped = mf.copy_weights(pos, top=3, exclude=["itc"])
        self.assertEqual([x["ticker"] for x in w], ["HDFCBANK", "POWERGRID", "ICICIBANK"])
        self.assertEqual([x["weight"] for x in w], [40.27, 30.27, 29.46])
        self.assertIn({"name": "ITC Limited", "isin": "INE154A01025", "ticker": "ITC", "pct_of_nav": 5.49,
                       "why": "excluded by you"}, skipped)
        w, _ = mf.copy_weights(pos, min_pct=4.6)
        self.assertEqual(len(w), 7)
        with self.assertRaises(mf.MfError):
            mf.copy_weights(pos, min_pct=50)


class TwoMonths(unittest.TestCase):
    def test_september(self):
        p, pos = positions(SEP)
        self.assertEqual(p["meta"]["as_of"], "2026-09-30")
        self.assertEqual(p["meta"]["net_assets_lakh"], 14507049.75)
        self.assertEqual(mf.breakdown(pos)["equity"], 72.06)
        self.assertEqual(mf.breakdown(pos)["foreign"], 11.9)

    def test_diff_by_isin(self):
        _, cur = positions(OCT)
        _, pri = positions(SEP)
        ch = mf.diff(cur, pri)
        by = {}
        for c in ch:
            by.setdefault(c["status"], []).append(c["ticker"] or c["name"])
        self.assertEqual(by["NEW"], ["Netflix Inc"])
        self.assertEqual(by["SOLD OUT"], ["Meta Platforms Registered Shares A"])
        self.assertEqual(by["TRIMMED"], ["Microsoft Corp"])
        self.assertEqual(by["ADDED"], ["COALINDIA", "BAJAJHLDNG", "M&M", "DLF", "MARUTI", "DRREDDY", "IGL",
                                       "PETRONET", "EIDPARRY", "INDUSTOWER", "MGL", "CIEINDIA", "MAHSCOOTER",
                                       "NESCO"])
        self.assertEqual(len(by["UNCHANGED"]), 21)
        dlf = next(c for c in ch if c["ticker"] == "DLF")
        self.assertEqual((dlf["quantity_before"], dlf["quantity"], dlf["change_pct"]), (52773327, 71346609, 35.19))
        self.assertEqual((dlf["pct_of_nav_before"], dlf["pct_of_nav"]), (2.45, 3.36))

    def test_diff_cli_puts_the_months_in_order(self):
        code, text, err = run(["diff", OCT, SEP] + OFF)  # given the wrong way round
        self.assertEqual(code, 0, err)
        self.assertIn("2026-10-31 vs 2026-09-30", text)
        self.assertIn("NEW (1)", text)
        self.assertIn("SOLD OUT (1)", text)
        self.assertIn("5,27,73,327 -> 7,13,46,609", text)
        self.assertIn("get_corporate_actions", text)


class ManySchemesInOneFile(unittest.TestCase):
    def test_sheets_listing(self):
        code, text, _ = run(["sheets", ALL])
        self.assertEqual(code, 0)
        for s in ("PPFCF", "PPLF", "PPTSF", "PPCHF", "PPAF", "PPDAAF", "PPLCF"):
            self.assertIn(s, text)
        self.assertEqual(text.count("holdings as of 2026-10-31"), 7)

    def test_pick_by_words_matches_the_single_file(self):
        p, pos = positions(ALL, "flexi cap")
        self.assertEqual(p["meta"]["sheet"], "PPFCF")
        _, single = positions(OCT)
        self.assertEqual(mf.copy_weights(pos, top=10)[0], mf.copy_weights(single, top=10)[0])
        # "large cap" is in the Flexi Cap's long title too; the scheme name decides
        self.assertEqual(mf.load_portfolio(ALL, "large cap")["meta"]["sheet"], "PPLCF")
        self.assertEqual(mf.load_portfolio(ALL, "ppaf")["meta"]["scheme"], "Parag Parikh Arbitrage Fund")

    def test_ambiguous_or_missing_scheme(self):
        with self.assertRaises(mf.MfError) as ctx:
            mf.load_portfolio(ALL)
        self.assertIn("7 schemes", str(ctx.exception))
        with self.assertRaises(mf.MfError) as ctx:
            mf.load_portfolio(ALL, "parag parikh")
        self.assertIn("more than one", str(ctx.exception))
        with self.assertRaises(mf.MfError):
            mf.load_portfolio(ALL, "small cap")

    def test_an_arbitrage_fund_has_nothing_to_copy(self):
        _, pos = positions(ALL, "PPAF")
        b = mf.breakdown(pos)
        self.assertEqual((b["equity"], b["arbitrage"]), (0.0, 67.18))
        with self.assertRaises(mf.MfError):
            mf.copy_weights(pos)

    def test_hedges_found_from_the_futures_table(self):
        p, pos = positions(ALL, "PPDAAF")
        b = mf.breakdown(pos)
        self.assertEqual((b["equity"], b["arbitrage"], b["reit"], b["debt"]), (15.06, 7.85, 13.44, 58.74))
        # 20,787 shares against 36,000 short in futures (Nov + Dec): over-hedged, flagged
        self.assertEqual(p["meta"]["unmatched_short_futures"], ["ambuja cements"])
        _, pos = positions(ALL, "PPLCF")
        self.assertEqual(mf.breakdown(pos)["equity"], 99.36)
        self.assertEqual(len([x for x in pos if x["kind"] == "equity"]), 101)

    def test_partly_hedged_holding_is_split(self):
        rows = [{"isin": "INE002A01018", "name": "Reliance Industries Limited", "industry": "", "quantity": 1000.0,
                 "value_lakh": 100.0, "pct_of_nav": 10.0, "kind": "equity", "section": ""}]
        derivs = [{"underlying": "Reliance Industries Ltd", "side": "short", "quantity": 250.0}]
        self.assertEqual(mf.apply_hedges(rows, derivs), [])
        self.assertEqual([(r["kind"], r["quantity"], r["pct_of_nav"]) for r in rows],
                         [("equity", 750.0, 7.5), ("arbitrage", 250.0, 2.5)])


class OtherLayouts(unittest.TestCase):
    def test_synthetic_csv(self):
        p, pos = positions(SYN)
        m = p["meta"]
        self.assertEqual(m["scheme"], "Example Equity Fund")
        self.assertEqual(m["as_of"], "2026-10-31")
        self.assertFalse(m["pct_stored_as_fraction"])
        self.assertEqual(m["net_assets_lakh"], 50000.0)  # ₹500 crore
        self.assertEqual(mf.breakdown(pos), {"equity": 78.33, "equity_unmapped": 5.0, "arbitrage": 0.0,
                                             "foreign": 0.0, "reit": 0.0, "debt": 10.0, "fund_units": 0.0,
                                             "cash": 6.67})
        infy = next(x for x in pos if x["symbol"] == "INFY")
        self.assertEqual((infy["quantity"], infy["pct_of_nav"]), (400000.0, 13.33))
        w, skipped = mf.copy_weights(pos)
        self.assertEqual([(x["ticker"], x["weight"]) for x in w],
                         [("RELIANCE", 38.3), ("HDFCBANK", 25.53), ("M&M", 19.15), ("INFY", 17.02)])
        self.assertTrue(any(s["isin"] == "INE999Z01019" and "EQUITY_L" in s["why"] for s in skipped))

    def test_old_binary_xls_and_web_pages_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            xls = os.path.join(tmp, "old.xls")
            with open(xls, "wb") as fh:
                fh.write(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 504)
            code, _, err = run(["holdings", xls] + OFF)
            self.assertEqual(code, 1)
            self.assertIn("save it as .xlsx or .csv", err)
            html = os.path.join(tmp, "page.xls")
            with open(html, "w") as fh:
                fh.write("<html><body><table><tr><td>ISIN</td></tr></table></body></html>")
            with self.assertRaises(mf.MfError) as ctx:
                mf.read_workbook(html)
            self.assertIn("HTML", str(ctx.exception))

    def test_doctype_in_an_xlsx_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = os.path.join(tmp, "bad.xlsx")
            with zipfile.ZipFile(bad, "w") as z:
                z.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><workbook/>')
            with self.assertRaises(mf.MfError) as ctx:
                mf.read_workbook(bad)
            self.assertIn("DOCTYPE", str(ctx.exception))

    def test_no_header(self):
        with self.assertRaises(mf.MfError) as ctx:
            mf.parse_sheet([["Name", "Qty"], ["A", "1"]])
        self.assertIn("ISIN", str(ctx.exception))

    def test_small_parsers(self):
        self.assertEqual(mf.to_number("1,23,456.70"), (123456.7, False))
        self.assertEqual(mf.to_number("$0.00%"), (0.0, True))
        self.assertEqual(mf.to_number("(12.5)"), (-12.5, False))
        self.assertEqual(mf.to_number("NIL"), (None, False))
        self.assertEqual(mf.parse_date_text("Monthly Portfolio Statement as on October 31, 2026"), "2026-10-31")
        self.assertEqual(mf.parse_date_text("Portfolio as on 30th Sep 2026"), "2026-09-30")
        self.assertEqual(mf.parse_date_text("as on 31.10.2026"), "2026-10-31")
        self.assertEqual(mf.classify_isin("INE040A01034", "equity"), "equity")
        self.assertEqual(mf.classify_isin("INE040A01034", "arbitrage"), "arbitrage")
        self.assertEqual(mf.classify_isin("US02079K3059", "equity"), "foreign")
        self.assertEqual(mf.classify_isin("INE476A16F78", "debt"), "debt")
        self.assertEqual(mf.classify_isin("IN002026Y279", "debt"), "debt")
        self.assertEqual(mf.classify_isin("INF879O01068", "fund_units"), "fund_units")
        self.assertEqual(mf.classify_isin("INE041025011", "reit"), "reit")
        self.assertEqual(mf.value_scale("market/fair value (rs. in lakhs)"), 1.0)
        self.assertEqual(mf.value_scale("market value (rs. crore)"), 100.0)
        self.assertEqual(mf.inr(14678453.25 / 100), "₹1,46,784.53")


class EquityList(unittest.TestCase):
    def test_isin_to_symbol(self):
        m = emap()
        self.assertEqual(len(m), 2636)
        self.assertEqual(m["INE101A01026"]["symbol"], "M&M")
        self.assertEqual(m["INE917I01010"]["symbol"], "BAJAJ-AUTO")
        with self.assertRaises(mf.MfError):
            mf.parse_equity_list("a,b\n1,2\n")

    def test_cache_offline_fetch_and_errors(self):
        with open(EQUITY_L, encoding="utf-8-sig") as fh:
            text = fh.read()
        calls = []
        real_get, real_sleep = mf.http_get, mf.SLEEP
        mf.SLEEP = lambda s: None
        try:
            with tempfile.TemporaryDirectory() as tmp:
                cache = os.path.join(tmp, "trader", "EQUITY_L.csv")
                with self.assertRaises(mf.MfError) as ctx:
                    mf.equity_map(cache=cache, offline=True)
                self.assertIn("--offline", str(ctx.exception))

                def ok(url, timeout=20):
                    calls.append(url)
                    return text
                mf.http_get = ok
                m, src = mf.equity_map(cache=cache)
                self.assertEqual(len(m), 2636)
                self.assertIn("downloaded", src)
                self.assertTrue(os.path.exists(cache))
                m, src = mf.equity_map(cache=cache)  # fresh: no second download
                self.assertEqual((len(calls), src), (1, cache))
                old = time.time() - 8 * 86400
                os.utime(cache, (old, old))

                def down(url, timeout=20):
                    calls.append(url)
                    raise urllib.error.URLError("timed out")
                mf.http_get = down
                with self.assertRaises(mf.MfError) as ctx:
                    mf.equity_map(cache=cache)
                self.assertIn("NSE archives did not answer", str(ctx.exception))
                self.assertIn("still usable", str(ctx.exception))
                self.assertEqual(len(calls), 3)  # one retry
                m, _ = mf.equity_map(cache=cache, offline=True)  # the stale copy still works offline
                self.assertEqual(len(m), 2636)
        finally:
            mf.http_get, mf.SLEEP = real_get, real_sleep

    def test_user_agent_is_plain(self):
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake(req, timeout=None):
            seen["ua"] = req.get_header("User-agent")
            seen["timeout"] = timeout
            return Resp(b"SYMBOL\n")
        real = mf.urllib.request.urlopen
        mf.urllib.request.urlopen = fake
        try:
            mf.http_get(mf.EQUITY_L_URL)
        finally:
            mf.urllib.request.urlopen = real
        self.assertEqual(seen, {"ua": "day-trader-skill/2.0", "timeout": 20})


class Targets(unittest.TestCase):
    def test_copy_cli_writes_what_trader_budget_reads(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "trader", "targets.json")
            code, text, err = run(["copy", OCT, "--top", "10", "--out", out] + OFF)
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                t = json.load(fh)
        self.assertEqual(t["as_of"], "2026-10-31")
        self.assertEqual(t["scheme"], "Parag Parikh Flexi Cap Fund")
        self.assertIn("as on 2026-10-31", t["source"])
        self.assertEqual(t["sha256"], "44c15fc2cfe9e05f0dc297e3ed36ed10737cd889d45962a3bd676c5c3e316695")
        self.assertEqual(t["weights"][0], {"ticker": "HDFCBANK", "name": "HDFC Bank Limited", "weight": 14.83,
                                           "pct_of_nav": 7.49, "isin": "INE040A01034", "industry": "Banks",
                                           "quantity": 158729224.0, "value_lakh": 1099676.06})
        self.assertTrue(any("SEBI-registered" in c for c in t["caveats"]))
        self.assertTrue(any("does not copy its results" in c for c in t["caveats"]))
        rows = size.parse_weights(t)  # the contract: trader-budget's weights mode reads this file
        self.assertEqual([(r["ticker"], r["weight"]) for r in rows][:3],
                         [("HDFCBANK", 14.83), ("POWERGRID", 11.15), ("ITC", 10.87)])
        self.assertIn("M&M", [r["ticker"] for r in rows])
        self.assertIn("Holdings as of 2026-10-31", text)
        self.assertIn("/trader-budget", text)

    def test_bundled_example_is_the_real_output(self):
        with open(os.path.join(os.path.dirname(DIR), "..", "..", "trader-copycat", "targets.example.json"),
                  encoding="utf-8") as fh:
            example = json.load(fh)
        p, pos = positions(OCT)
        fresh = json.loads(json.dumps(mf.build_targets(p, pos, top=10)))
        self.assertEqual(example, fresh)

    def test_holdings_cli_says_how_old_the_data_is(self):
        code, text, err = run(["holdings", OCT, "--top", "5"] + OFF)
        self.assertEqual(code, 0, err)
        self.assertIn("Holdings as of 2026-10-31 (month end)", text)
        self.assertIn("Net assets ₹1,46,784.53 crore", text)
        self.assertIn("23 hedged positions", text)
        self.assertIn("28 more", text)
        self.assertNotIn(chr(0x2014), text)
        code, text, err = run(["holdings", OCT, "--json"] + OFF)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(text)["breakdown"]["equity"], 75.25)

    def test_bad_top(self):
        code, _, err = run(["copy", OCT, "--top", "0"] + OFF)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
