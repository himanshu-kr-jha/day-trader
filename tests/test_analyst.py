import datetime as dt
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

facts = load("trader-analyst", "facts")
NSE = os.path.join(FIX, "nse")
OWN = os.path.join(FIX, "trader-analyst")   # quarterly + annual series, captured 2026-11-28


def series(sym="RELIANCE"):
    with open(os.path.join(NSE, "%s.NS-fundamentals.json" % sym)) as fh:
        return facts.parse_timeseries(json.load(fh))


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = facts.main(args)
    return code, out.getvalue(), err.getvalue()


class Reliance(unittest.TestCase):
    def setUp(self):
        s, self.ccy = series()
        self.r = facts.analyse(s, quarters=5, name="Reliance Industries Limited",
                               symbol="RELIANCE", currency=self.ccy)

    def test_latest_quarter(self):
        q = self.r["rows"][0]
        self.assertEqual(self.ccy, "INR")
        self.assertEqual((q["end"], q["fiscal"]), ("2026-09-30", "Q2 FY27"))
        self.assertEqual(q["revenue"], 3306010000000.0)
        self.assertEqual(q["net_income"], 255480000000.0)
        self.assertEqual((q["eps_diluted"], q["eps_basic"]), (18.88, 18.88))
        self.assertEqual(q["revenue_qoq"], 6.8)          # vs 3,09,468 crore in Q1 FY27
        self.assertEqual(q["net_income_qoq"], 22.0)
        self.assertEqual((q["gross_margin"], q["operating_margin"], q["net_margin"]),
                         (27.1, 12.5, 7.7))
        # Yahoo's series skips 2025-09-30, so there is no year-ago quarter: blank, not made up.
        self.assertIsNone(q["year_ago_end"])
        self.assertIsNone(q["revenue_yoy"])

    def test_year_on_year_where_the_year_ago_quarter_exists(self):
        q = self.r["rows"][1]
        self.assertEqual((q["end"], q["year_ago_end"]), ("2026-06-30", "2025-06-30"))
        self.assertEqual(q["revenue_yoy"], 27.0)         # 3,09,468 vs 2,43,632 crore
        self.assertEqual(q["eps_yoy"], -22.4)            # 15.48 vs 19.95
        self.assertEqual(q["net_income_yoy"], -22.4)

    def test_fiscal_labels_and_gap(self):
        self.assertEqual([r["fiscal"] for r in self.r["rows"]],
                         ["Q2 FY27", "Q1 FY27", "Q4 FY26", "Q3 FY26", "Q1 FY26"])
        self.assertEqual(self.r["gaps"], ["2025-09-30"])
        self.assertIsNone(self.r["rows"][3]["revenue_qoq"])   # its quarter before is missing

    def test_trailing_twelve_months(self):
        t = self.r["ttm"]
        self.assertEqual((t["from"], t["to"]), ("2025-12-31", "2026-09-30"))
        self.assertEqual(t["revenue"], 11990330000000.0)
        self.assertEqual(t["net_income"], 821100000000.0)
        self.assertEqual(t["eps_diluted"], 60.68)

    def test_what_changed_in_words(self):
        lines = facts.changes(self.r)
        self.assertEqual(lines[0], "Quarter ending 2026-09-30 (Q2 FY27): revenue ₹3,30,601 crore "
                                   "(+6.8% QoQ; no year-ago quarter in the data), net income "
                                   "₹25,548 crore (+22.0% QoQ), diluted EPS ₹18.88 (+22.0% QoQ).")
        self.assertIn("Operating margin 12.5% (+2.0 points vs the quarter before).", lines)

    def test_results_calendar(self):
        self.assertEqual(facts.next_quarter_end("2026-09-30"), "2026-12-31")
        self.assertEqual(facts.results_due("2026-12-31"), "2027-02-14")   # 45 days
        self.assertEqual(facts.results_due("2027-03-31"), "2027-05-30")   # 60 days, annual
        n = facts.notes(self.r, dt.date(2026, 11, 28))
        self.assertTrue(any("quarter ending 2026-12-31 (Q3 FY27) are due by 2027-02-14" in x
                            for x in n))
        late = facts.notes(self.r, dt.date(2027, 3, 1))
        self.assertTrue(any(x.startswith("STALE: Yahoo's quarterly figures stop at 2026-09-30 "
                                         "(152 days ago), but results for the quarter ending "
                                         "2026-12-31 were due by 2027-02-14")
                            for x in late))

    def test_one_offs_are_flagged(self):
        result = {"currency": "INR", "rows": [
            {"end": "2026-06-30", "fiscal": "Q1 FY27", "prev_end": None, "revenue": 100.0,
             "net_income": 90.0, "operating_income": 30.0, "eps_diluted": 1.0,
             "revenue_yoy": 10.0, "revenue_qoq": None, "net_income_yoy": 200.0,
             "net_income_qoq": None, "eps_yoy": 200.0, "eps_qoq": None, "gross_margin": None,
             "operating_margin": 30.0, "net_margin": 90.0}]}
        self.assertTrue(any("above operating income" in l for l in facts.changes(result)))


def full(sym):
    with open(os.path.join(OWN, "%s.NS-fundamentals.json" % sym)) as fh:
        doc = json.load(fh)
    q, ccy = facts.parse_timeseries(doc)
    a, _ = facts.parse_timeseries(doc, annual=True)
    return facts.analyse(q, symbol=sym, currency=ccy, annual=a)


class WithAnnualFigures(unittest.TestCase):
    def test_skipped_quarter_is_derived_from_the_financial_year(self):
        r = full("RELIANCE")
        self.assertEqual(r["gaps"], [])
        self.assertEqual(r["derived"], {"2025-09-30": ["revenue", "operating_income",
                                                       "net_income"]})
        q2 = r["rows"][4]
        # FY26 10,57,219 crore minus Q1 2,43,632, Q3 2,64,905 and Q4 2,94,059
        self.assertEqual((q2["end"], q2["revenue"], q2["net_income"]),
                         ("2025-09-30", 2546230000000.0, 181650000000.0))
        self.assertIsNone(q2["gross_profit"])     # annual gross profit disagrees with quarters
        self.assertIsNone(q2["eps_diluted"])      # EPS is never derived
        latest = r["rows"][0]
        self.assertEqual((latest["revenue_yoy"], latest["net_income_yoy"]), (29.8, 40.6))
        self.assertTrue(any("is derived from the annual figures" in l for l in facts.changes(r)))

    def test_financial_years(self):
        y = full("RELIANCE")["years"]
        self.assertEqual([(x["fiscal"], x["revenue_growth"], x["net_income_growth"],
                           x["eps_growth"]) for x in y],
                         [("FY26", 9.6, 16.0, 16.0), ("FY25", 7.1, 0.0, 0.0),
                          ("FY24", None, None, None)])

    def test_bank_with_stale_quarters_and_missing_fields(self):
        r = full("HDFCBANK")
        self.assertEqual(r["latest"], "2025-06-30")
        self.assertEqual(r["missing"], ["gross_profit", "operating_income"])
        n = facts.notes(r, dt.date(2026, 11, 28))
        self.assertIn("Yahoo has no gross profit, operating income for the latest quarter (banks "
                      "and NBFCs do not report gross or operating profit).", n)
        self.assertTrue(any(x.startswith("STALE: Yahoo's quarterly figures stop at 2025-06-30 "
                                         "(516 days ago)") for x in n))
        self.assertTrue(any("annual figures run to 2026-03-31 (FY26)" in x for x in n))
        row = facts.metrics_row("HDFCBANK", r, dt.date(2026, 11, 28))
        self.assertIs(row["stale"], True)
        self.assertEqual((row["revenue_growth_fy"], row["net_income_growth_fy"]), (5.2, 4.6))

    def test_usd_reporter_is_labelled_not_converted(self):
        r = full("INFY")
        self.assertEqual(r["currency"], "USD")
        out = facts.render("INFY", r, dt.date(2026, 11, 28))
        self.assertIn("USD millions except EPS (USD)", out)
        self.assertIn("revenue USD 5,145 million (+1.4% YoY, +1.2% QoQ)", out)
        self.assertNotIn("₹", out)
        self.assertEqual(facts.metrics_row("INFY", r)["currency"], "USD")


class Formatting(unittest.TestCase):
    def test_crore_and_rupees(self):
        self.assertEqual(facts.crore(3306010000000), "3,30,601")
        self.assertEqual(facts.crore(123456789), "12.35")
        self.assertEqual(facts.rupees(123456.5), "₹1,23,456.50")
        self.assertEqual(facts.inr_group(-12345678), "-1,23,45,678")

    def test_symbol_for_yahoo(self):
        self.assertEqual(facts.yahoo_symbol("M&M"), "M%26M.NS")
        self.assertEqual(facts.yahoo_symbol("bajaj-auto"), "BAJAJ-AUTO.NS")


class BoardMeetings(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(NSE, "Board_Meetings.xml"), "rb") as fh:
            self.xml = fh.read()

    def test_results_meeting_found_by_symbol_and_by_name(self):
        rows = facts.board_meetings(self.xml, "MONOPHARMA", "Mono Pharmacare Limited")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["meeting"] == "2026-12-15" and r["results"] for r in rows))
        self.assertEqual(rows[0]["company"], "Mono Pharmacare Limited")

    def test_symbol_from_the_file_name_and_non_results_purpose(self):
        rows = facts.board_meetings(self.xml, "NDRINVIT")
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["meeting"], rows[0]["purpose"], rows[0]["results"]),
                         ("2026-11-30", "Other business matters", False))
        self.assertEqual(facts.board_meetings(self.xml, "RELIANCE", "Reliance Industries Limited"),
                         [])


class Cli(unittest.TestCase):
    def test_report_and_board(self):
        code, out, err = run(["RELIANCE", "--offline", NSE, "--today", "2026-11-28", "--board"])
        self.assertEqual(code, 0, err)
        self.assertIn("Reliance Industries Limited (RELIANCE). Rupees crore except EPS", out)
        self.assertIn("2026-09-30  Q2 FY27    3,30,601   +6.8%       -  27.1%  12.5%   7.7%"
                      "    25,548   18.88   18.88       -", out)
        self.assertIn("Last 4 quarters (2025-12-31 to 2026-09-30): revenue ₹11,99,033 crore, "
                      "net income ₹82,110 crore, diluted EPS ₹60.68.", out)
        self.assertIn("NOTE: Yahoo's series has no figures for the quarter(s) ending 2025-09-30.",
                      out)
        self.assertIn("No board meeting for RELIANCE in NSE's Board_Meetings feed", out)
        self.assertNotIn("$", out)
        self.assertNotIn(chr(0x2014), out)

    def test_metrics_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "trader", "metrics.json")
            code, out, err = run(["RELIANCE", "HDFCBANK", "--offline", OWN, "--today",
                                  "2026-11-28", "--metrics", path])
            self.assertEqual(code, 0, err)
            with open(path) as fh:
                data = json.load(fh)
        self.assertEqual(data["as_of"], "2026-11-28")
        self.assertEqual([r["ticker"] for r in data["companies"]], ["HDFCBANK", "RELIANCE"])
        row = data["companies"][1]
        self.assertEqual((row["ticker"], row["yahoo_symbol"], row["currency"]),
                         ("RELIANCE", "RELIANCE.NS", "INR"))
        self.assertEqual((row["revenue_ttm"], row["eps_ttm"]), (11990330000000.0, 60.68))
        self.assertEqual((row["revenue_growth_qoq"], row["revenue_growth_yoy"]), (6.8, 29.8))
        self.assertEqual((row["fiscal_year"], row["revenue_growth_fy"], row["eps_growth_fy"]),
                         ("FY26", 9.6, 16.0))
        self.assertEqual((row["stale"], row["derived_quarters"]), (False, ["2025-09-30"]))
        self.assertEqual(row["next_results_due"], "2027-02-14")
        self.assertNotIn("cik", row)
        self.assertIn("wrote", out)

    def test_unknown_symbol_and_json(self):
        code, _, err = run(["ZZZZ", "--offline", NSE])
        self.assertEqual(code, 2)
        self.assertIn("offline: no file ZZZZ.NS-fundamentals.json", err)
        code, out, err = run(["RELIANCE.NS", "--offline", NSE, "--json", "--quarters", "3"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual(data[0]["symbol"], "RELIANCE")
        self.assertEqual(len(data[0]["result"]["rows"]), 3)


if __name__ == "__main__":
    unittest.main()
