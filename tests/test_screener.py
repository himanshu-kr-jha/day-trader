import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import FIX, ROOT, load

scr = load("trader-screener", "screen")
DIR = os.path.join(FIX, "trader-screener")
# trader-analyst's facts.py --offline on the Yahoo .NS fundamentals in this folder, 2026-11-28
METRICS = os.path.join(DIR, "metrics.json")
PRICES = os.path.join(DIR, "prices.json")                 # NSE closes on 2026-11-27
NIFTY500 = os.path.join(FIX, "nse", "ind_nifty500list.csv")
RULES = os.path.join(ROOT, "trader-screener", "rules.example.json")


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scr.main(args)
    return code, out.getvalue(), err.getvalue()


def companies(prices=True, industries=True):
    rows = scr.load_metrics(METRICS)
    if industries:
        scr.add_industries(rows, scr.load_industries(NIFTY500))
    if prices:
        scr.add_prices(rows, PRICES)
    return rows


class Inputs(unittest.TestCase):
    def test_analyst_rows_get_symbols_and_crore(self):
        by = {c["symbol"]: c for c in companies(prices=False, industries=False)}
        self.assertEqual(sorted(by), ["BHARTIARTL", "HDFCBANK", "ITC", "M&M", "RELIANCE", "SBIN",
                                      "SUNPHARMA", "TCS"])
        self.assertEqual(by["RELIANCE"]["revenue_ttm"], 11990330000000.0)
        self.assertEqual(by["RELIANCE"]["revenue_ttm_cr"], 1199033.0)
        self.assertEqual(by["TCS"]["net_income_ttm_cr"], 51608.0)
        self.assertNotIn("eps_ttm_cr", by["TCS"])
        self.assertIsNone(by["HDFCBANK"]["revenue_ttm"])         # Yahoo's HDFCBANK series stops in 2025
        self.assertNotIn("revenue_ttm_cr", by["HDFCBANK"])

    def test_nifty500_industries_and_names(self):
        rows = scr.load_metrics(METRICS)
        table = scr.load_industries(NIFTY500)
        self.assertEqual(len(table), 501)
        self.assertEqual(table["M&M"], {"name": "Mahindra & Mahindra Ltd.",
                                        "industry": "Automobile and Auto Components"})
        rows.append({"symbol": "NOTLISTED"})
        self.assertEqual(scr.add_industries(rows, table), ["NOTLISTED"])
        by = {c["symbol"]: c for c in rows}
        self.assertEqual(by["ITC"]["name"], "ITC Ltd.")           # filled: the analyst had no name
        self.assertEqual(by["TCS"]["name"], "Tata Consultancy Services Limited")   # kept
        self.assertEqual(by["SBIN"]["industry"], "Financial Services")
        self.assertEqual(by["SBIN"]["sector"], "Financial Services")

    def test_loose_field_names(self):
        rows = [scr.normalise({"Ticker": "infy.ns", "OPM": 21.0, "Revenue YoY": 8.5, "EPS Diluted TTM": 70.1,
                               "Sales TTM": 1.6e12, "Profit TTM (crore)": 26750, "Sector": "IT"})]
        r = rows[0]
        self.assertEqual(r["symbol"], "INFY")
        self.assertEqual((r["operating_margin"], r["revenue_growth_yoy"], r["eps_ttm"]), (21.0, 8.5, 70.1))
        self.assertEqual(r["revenue_ttm_cr"], 160000.0)
        self.assertEqual(r["profit_ttm_cr"], 26750)
        self.assertEqual(r["industry"], "IT")
        crore = scr.normalise({"symbol": "TCS", "revenue_ttm": 283248, "units": "rupees crore"})
        self.assertEqual(crore["revenue_ttm_cr"], 283248.0)
        self.assertEqual(scr.metric_name("Revenue TTM (crore)"), "revenue_ttm_cr")
        self.assertEqual(scr.metric_name("ticker"), "symbol")

    def test_csv_with_rupees_crore_and_indian_grouping(self):
        rows = scr.load_metrics(os.path.join(DIR, "companies.csv"))
        self.assertEqual([r["symbol"] for r in rows], ["RELIANCE", "TCS", "SBIN"])
        self.assertEqual(rows[0]["revenue_ttm_cr"], 1199033.0)        # "₹11,99,033 cr"
        self.assertEqual(rows[1]["eps_ttm"], 142.66)                  # "Rs. 142.66"
        self.assertEqual(rows[0]["operating_margin"], 12.5)           # "12.5%"
        self.assertIsNone(rows[2]["operating_margin"])
        self.assertEqual(rows[2]["industry"], "Financial Services")

    def test_pe_and_earnings_yield(self):
        by = {c["symbol"]: c for c in companies()}
        self.assertEqual(by["TCS"]["pe"], 18.0)          # 2572.50 / 142.66
        self.assertEqual(by["ITC"]["pe"], 20.2)          # 304.70 / 15.07
        self.assertEqual(by["BHARTIARTL"]["pe"], 40.7)   # 2067.90 / 50.78
        self.assertEqual(by["SBIN"]["earnings_yield"], 8.72)
        self.assertEqual(by["M&M"]["price"], 3450.0)
        self.assertNotIn("pe", by["HDFCBANK"])           # no TTM EPS

    def test_a_usd_series_gets_no_crore_and_no_pe(self):
        rows = [scr.normalise({"ticker": "INFY", "currency": "USD", "revenue_ttm": 20366000000.0, "eps_ttm": 0.81})]
        self.assertNotIn("revenue_ttm_cr", rows[0])
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "prices.json")
            with open(p, "w") as fh:
                json.dump({"prices": {"INFY": 1151.3}}, fh)
            scr.add_prices(rows, p)
        self.assertEqual(rows[0]["price"], 1151.3)
        self.assertNotIn("pe", rows[0])
        self.assertNotIn("earnings_yield", rows[0])

    def test_no_pe_for_losses(self):
        rows = [{"symbol": "LOSS", "eps_ttm": -1.0}]
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "prices.json")
            with open(p, "w") as fh:
                json.dump({"prices": {"LOSS.NS": 10}}, fh)
            scr.add_prices(rows, p)
        self.assertNotIn("pe", rows[0])
        self.assertEqual(rows[0]["earnings_yield"], -10.0)


class Screen(unittest.TestCase):
    def setUp(self):
        self.spec = scr.load_rules(RULES)
        self.results = scr.screen(companies(), self.spec)

    def test_the_example_screen(self):
        passed = [(r["symbol"], r["score"]) for r in self.results if r["passed"]]
        self.assertEqual(passed, [("ITC", 0.667), ("TCS", 0.333)])
        by = {r["symbol"]: r for r in self.results}
        self.assertEqual(by["ITC"]["skipped"], ["revenue_growth_yoy is missing"])
        fails = {r["symbol"]: r["fails"] for r in self.results if not r["passed"]}
        self.assertEqual(fails["BHARTIARTL"], ["pe 40.7, needs < 40"])
        self.assertEqual(fails["M&M"], ["operating_margin 14.6, needs > 15"])
        self.assertEqual(fails["RELIANCE"], ["operating_margin 12.5, needs > 15", "net_margin 7.7, needs >= 8"])
        self.assertEqual(fails["SBIN"], ["industry Financial Services is in [Financial Services]",
                                         "revenue_growth_yoy 4.6, needs > 10", "operating_margin is missing"])
        self.assertIn("revenue_ttm_cr is missing", fails["HDFCBANK"])

    def test_missing_can_be_skipped(self):
        spec = scr.load_rules(RULES)
        spec["rules"] = [r for r in spec["rules"] if r["metric"] != "industry"]
        spec["missing"] = "skip"
        res = {r["symbol"]: r for r in scr.screen(companies(), spec)}
        self.assertFalse(res["SBIN"]["passed"])                # its YoY 4.6 is a real fail
        self.assertTrue(res["HDFCBANK"]["passed"])             # every number it lacks is skipped
        self.assertIn("operating_margin is missing", res["HDFCBANK"]["skipped"])
        self.assertIn("operating_margin", res["HDFCBANK"]["rank_gaps"])

    def test_every_op(self):
        c = {"symbol": "ITC", "industry": "Fast Moving Consumer Goods", "pe": 20.2}
        cases = [({"metric": "pe", "op": "between", "value": [10, 30]}, True),
                 ({"metric": "pe", "op": "between", "value": [10, 20]}, False),
                 ({"metric": "pe", "op": "<", "value": 20.2}, False),
                 ({"metric": "pe", "op": "!=", "value": 1}, True),
                 ({"metric": "symbol", "op": "in", "value": ["itc", "hul"]}, True),
                 ({"metric": "symbol", "op": "not in", "value": ["ITC"]}, False),
                 ({"metric": "industry", "op": "==", "value": "fast moving consumer goods"}, True),
                 ({"metric": "industry", "op": ">", "value": 3}, False),
                 ({"metric": "beta", "op": "<", "value": 1}, None)]
        for rule, want in cases:
            self.assertEqual(scr.check(c, rule)[0], want, rule)

    def test_rule_metric_aliases(self):
        spec = {"rules": [{"metric": "OPM", "op": ">", "value": 15}, {"metric": "sector", "op": "in",
                                                                      "value": ["Information Technology"]}]}
        scr.check_rules(spec)
        self.assertEqual(spec["rules"][0]["metric"], "operating_margin")
        res = [r["symbol"] for r in scr.screen(companies(), spec) if r["passed"]]
        self.assertEqual(res, ["TCS"])

    def test_bad_rules_are_refused(self):
        for bad in ({"rules": [{"metric": "pe", "op": "~", "value": 1}]},
                    {"rules": [{"metric": "pe", "op": "between", "value": 3}]},
                    {"rules": [{"metric": "pe", "op": "<"}]},
                    {"rules": [{"metric": "pe", "op": "<", "value": 1, "missing": "maybe"}]},
                    {"rules": [], "rank": [{"metric": "pe", "order": "up"}]},
                    {"rules": [], "missing": "maybe"}):
            with self.assertRaises(scr.ScreenError):
                scr.check_rules(bad)


class NseArchives(unittest.TestCase):
    def test_plain_user_agent_one_retry_then_a_clear_error(self):
        seen = []

        def boom(req, timeout=None):
            seen.append((req.get_header("User-agent"), timeout))
            raise urllib.error.URLError("timed out")

        with mock.patch.object(scr, "_urlopen", boom), mock.patch.object(scr.time, "sleep"):
            with self.assertRaises(scr.ScreenError) as e:
                scr.load_industries("nifty500")
        self.assertEqual(seen, [("day-trader-skill/2.0", 20)] * 2)
        self.assertIn("NSE archives did not answer", str(e.exception))

    def test_a_good_answer_is_parsed(self):
        with open(NIFTY500, "rb") as fh:
            body = fh.read()

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with mock.patch.object(scr, "_urlopen", lambda req, timeout=None: Resp(body)):
            self.assertEqual(scr.load_industries("NIFTY500")["SBIN"]["industry"], "Financial Services")


class Cli(unittest.TestCase):
    def test_text_report_and_shortlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "trader", "shortlist.json")
            code, text, err = run([METRICS, "--rules", RULES, "--prices", PRICES, "--industries", NIFTY500,
                                   "--out", out])
            self.assertEqual(code, 0, err)
            with open(out, encoding="utf-8") as fh:
                sl = json.load(fh)
        self.assertIn("2 of 8 companies pass", text)
        self.assertIn("Prices as of 2026-11-27", text)
        self.assertIn("(results to 2026-09-30)", text)
        self.assertIn("not a recommendation", text)
        self.assertIn("SEBI-registered", text)
        self.assertNotIn(chr(0x2014), text)
        self.assertNotIn("$", text)
        self.assertEqual([p["symbol"] for p in sl["passed"]], ["ITC", "TCS"])
        self.assertEqual(sl["passed"][0]["industry"], "Fast Moving Consumer Goods")
        self.assertEqual(len(sl["failed"]), 6)

    def test_without_industries_the_sector_rule_fails_loudly(self):
        code, text, _ = run([METRICS, "--rules", RULES, "--prices", PRICES])
        self.assertEqual(code, 1)
        self.assertIn("industry is missing", text)

    def test_csv_and_nothing_passing_without_prices(self):
        code, text, _ = run([os.path.join(DIR, "companies.csv"), "--rules", RULES])
        self.assertEqual(code, 1)   # no prices, so no pe: nothing passes
        self.assertIn("pe is missing", text)

    def test_bad_input_exit_2(self):
        code, _, err = run(["/nonexistent.json", "--rules", RULES])
        self.assertEqual(code, 2)
        self.assertIn("no such file", err)
        code, _, err = run([METRICS, "--rules", RULES, "--industries", "nifty9000"])
        self.assertEqual(code, 2)
        self.assertIn("--industries wants", err)

    def test_top_limits_the_shortlist(self):
        code, text, _ = run([METRICS, "--rules", RULES, "--prices", PRICES, "--industries", NIFTY500,
                             "--top", "1", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual([p["symbol"] for p in json.loads(text)["passed"]], ["ITC"])


if __name__ == "__main__":
    unittest.main()
