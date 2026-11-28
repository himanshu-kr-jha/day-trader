import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX, ROOT

lots = load("trader-tax", "lots")

TAXFIX = os.path.join(FIX, "trader-tax")
PF_PATH = os.path.join(TAXFIX, "portfolio.json")
PRICES_PATH = os.path.join(TAXFIX, "prices.json")       # NSE closes of Friday 2026-11-27 (tests/fixtures/nse/*-1d-1y)
STATE_PATH = os.path.join(TAXFIX, "tax.json")
LEDGER_PATH = os.path.join(TAXFIX, "broker.json")       # paper ledger, INFY day trades at real 5-minute closes
TODAY = datetime.date(2026, 11, 27)
D = datetime.date


def _j(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def pf():
    return _j(PF_PATH)


def prices():
    return _j(PRICES_PATH)["prices"]


def sales():
    return _j(STATE_PATH)["realized"]


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = lots.main(argv)
    return code, out.getvalue(), err.getvalue()


class Calendar(unittest.TestCase):
    def test_more_than_twelve_months_is_long(self):
        # RELIANCE-1 bought 2025-11-27 at the 1,563.40 close
        self.assertEqual(lots.term(D(2025, 11, 27), D(2026, 11, 27)), "short")
        self.assertEqual(lots.term(D(2025, 11, 27), D(2026, 11, 28)), "long")
        self.assertEqual(lots.long_term_from(D(2025, 11, 27)), D(2026, 11, 28))

    def test_leap_day(self):
        self.assertEqual(lots.term(D(2024, 2, 29), D(2025, 2, 28)), "short")
        self.assertEqual(lots.term(D(2024, 2, 29), D(2025, 3, 1)), "long")

    def test_financial_year_is_april_to_march(self):
        self.assertEqual(lots.fy_of(D(2026, 3, 31)), 2025)
        self.assertEqual(lots.fy_of(D(2026, 4, 1)), 2026)
        self.assertEqual(lots.fy_label(2026), "FY 2026-27")
        self.assertEqual(lots.fy_label(2099), "FY 2099-00")
        # the 2026-03-30 HDFCBANK sale belongs to FY 2025-26, not this year
        self.assertEqual(lots.fy_tax(sales(), 2025)["ltcg"], 52000.0)
        self.assertEqual(lots.fy_tax(sales(), 2026)["sales"], 2)

    def test_inr_grouping(self):
        self.assertEqual(lots.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(lots.inr(5000), "₹5,000")
        self.assertEqual(lots.inr(-19381.02), "-₹19,381.02")
        self.assertEqual(lots.inr(12500000), "₹1,25,00,000")


class Rates(unittest.TestCase):
    def test_the_23_july_2024_switch(self):
        self.assertEqual(lots.stcg_rate(D(2024, 7, 22)), 0.15)
        self.assertEqual(lots.stcg_rate(D(2024, 7, 23)), 0.20)
        self.assertEqual(lots.ltcg_rate(D(2024, 7, 22)), 0.10)
        self.assertEqual(lots.ltcg_rate(D(2024, 7, 23)), 0.125)
        f = lots.fy_tax([{"date": "2024-07-22", "short": 10000, "long": 0},
                         {"date": "2024-07-23", "short": 10000, "long": 0}], 2024)
        self.assertEqual(f["stcg_taxable"], {"15%": 10000.0, "20%": 10000.0})
        self.assertEqual(f["tax"], 3640.0)          # (1,500 + 2,000) + 4% cess

    def test_exemption_by_year_goes_to_the_higher_rate_first(self):
        self.assertEqual(lots.ltcg_exemption(2023), 100000.0)
        self.assertEqual(lots.ltcg_exemption(2024), 125000.0)
        self.assertEqual(lots.ltcg_exemption(2017), 0.0)
        f = lots.fy_tax([{"date": "2024-06-10", "short": 0, "long": 100000},
                         {"date": "2024-08-01", "short": 0, "long": 100000}], 2024)
        self.assertEqual(f["exemption_used"], 125000.0)
        self.assertEqual(f["ltcg_taxable"], {"10%": 75000.0})
        self.assertEqual(f["tax"], 7800.0)
        self.assertEqual(lots.fy_tax([{"date": "2023-10-01", "short": 0, "long": 150000}], 2023)["tax"], 5200.0)

    def test_this_years_headroom(self):
        f = lots.fy_tax(sales(), 2026)
        self.assertEqual(f["ltcg_before_exemption"], 58000.0)
        self.assertEqual(f["ltcg_headroom"], 67000.0)
        self.assertEqual(f["stcg_taxable"], {"20%": 12000.0})
        self.assertEqual(f["tax"], 2496.0)

    def test_surcharge_and_cess_are_configurable(self):
        one = [{"date": "2026-06-01", "short": 40000, "long": 0}]
        self.assertEqual(lots.fy_tax(one, 2026)["tax"], 8320.0)
        self.assertEqual(lots.fy_tax(one, 2026, {"tax": {"surcharge_pct": 15}})["tax"], 9568.0)
        self.assertEqual(lots.fy_tax(one, 2026, {"tax": {"cess_pct": 0}})["tax"], 8000.0)


class SetOff(unittest.TestCase):
    def test_stcl_against_stcg_then_ltcg(self):
        f = lots.fy_tax([{"date": "2026-05-01", "short": -30000, "long": 0},
                         {"date": "2026-06-01", "short": 20000, "long": 0},
                         {"date": "2026-07-01", "short": 0, "long": 200000}], 2026)
        self.assertEqual(f["stcg_taxable"], {})
        self.assertEqual(f["ltcg_before_exemption"], 190000.0)
        self.assertEqual(f["ltcg_taxable"], {"12.5%": 65000.0})
        self.assertEqual(f["tax"], 8450.0)

    def test_ltcl_only_against_ltcg_and_carries_forward(self):
        f = lots.fy_tax([{"date": "2026-05-01", "short": 0, "long": -50000},
                         {"date": "2026-06-01", "short": 40000, "long": 0}], 2026)
        self.assertEqual(f["stcg_taxable"], {"20%": 40000.0})
        self.assertEqual(f["tax"], 8320.0)
        self.assertEqual(f["carry_forward"], {"stcl": 0.0, "ltcl": 50000.0})

    def test_brought_forward_losses_from_config(self):
        one = [{"date": "2026-06-01", "short": 40000, "long": 0}]
        f = lots.fy_tax(one, 2026, {"tax": {"brought_forward": {"stcl": 10000}}})
        self.assertEqual(f["tax"], 6240.0)
        self.assertEqual(f["brought_forward"]["stcl"], 10000.0)


class Lots(unittest.TestCase):
    def test_unrealized_by_lot(self):
        rows, totals, missing = lots.unrealized(pf(), prices(), TODAY)
        self.assertEqual(missing, [])
        by = {r["id"]: r for r in rows}
        self.assertEqual(by["RELIANCE-1"]["term"], "short")
        self.assertEqual(by["RELIANCE-1"]["long_term_on"], "2026-11-28")
        self.assertAlmostEqual(by["RELIANCE-1"]["gain"], -1808.0, places=2)
        self.assertEqual(by["INFY-1"]["term"], "long")
        self.assertAlmostEqual(by["INFY-2"]["gain"], -13389.0, places=2)
        self.assertAlmostEqual(by["TCS-2"]["gain"], 2949.5, places=2)
        self.assertAlmostEqual(by["HDFCBANK-1"]["cost"], 14631.0, places=2)   # cost from qty x price
        tcs = [t for t in totals if t["symbol"] == "TCS"][0]
        self.assertAlmostEqual(tcs["gain"], -1910.5, places=2)

    def test_grandfathering(self):
        lot = lots.lots_of(pf())["SBIN"][0]
        self.assertEqual(lots.cost_per_share(lot, 1123.9), (317.0, True))   # FMV below the sale price
        self.assertEqual(lots.cost_per_share(lot, 300.0), (300.0, True))    # capped at the sale price
        self.assertEqual(lots.cost_per_share(lot, 250.0), (270.0, False))   # actual cost is higher
        rows, _, _ = lots.unrealized(pf(), prices(), TODAY)
        sbin1 = [r for r in rows if r["id"] == "SBIN-1"][0]
        self.assertAlmostEqual(sbin1["gain"], 40345.0, places=2)
        self.assertTrue(sbin1["grandfathered"])
        p = {"positions": [{"symbol": "SBIN", "lots": [{"id": "S", "date": "2017-03-15", "shares": 1, "cost": 270}]}]}
        self.assertTrue(lots.unrealized(p, {"SBIN": 1123.9}, TODAY)[0][0]["pre_2018_no_fmv"])

    def test_fifo_and_specific(self):
        rel = lots.lots_of(pf())["RELIANCE"]
        fifo = lots.simulate_sale(rel, 12, 1382.6, TODAY)
        self.assertEqual([u["id"] for u in fifo["lots"]], ["RELIANCE-1", "RELIANCE-2"])
        self.assertAlmostEqual(fifo["short"], -1808.0 + 2 * (1382.6 - 1369.2), places=2)
        spec = lots.simulate_sale(rel, 1, 1382.6, TODAY, "specific", ["RELIANCE-2"])
        self.assertAlmostEqual(spec["gain"], 13.4, places=2)
        with self.assertRaises(lots.TaxError):
            lots.simulate_sale(rel, 26, 1382.6, TODAY)
        with self.assertRaises(lots.TaxError):
            lots.simulate_sale(rel, 1, 1382.6, TODAY, "specific", ["RELIANCE-9"])
        with self.assertRaises(lots.TaxError):
            lots.simulate_sale(rel, 1, 1382.6, TODAY, "hifo")

    def test_a_day_later_the_loss_is_long_term(self):
        rel = lots.lots_of(pf())["RELIANCE"]
        exp = lots.sale_expenses(10, 1382.6, {})
        self.assertEqual(exp, 16.43)
        a = lots.simulate_sale(rel, 10, 1382.6, TODAY, charges=exp)
        b = lots.simulate_sale(rel, 10, 1382.6, D(2026, 11, 28), charges=exp)
        self.assertEqual((a["short"], a["long"]), (-1824.43, 0.0))
        self.assertEqual((b["short"], b["long"]), (0.0, -1824.43))

    def test_cnc_charges_match_the_pack_and_leave_stt_out(self):
        self.assertEqual(str(lots.side_charges(20, 1382.6, "buy", {})), "32.80")
        self.assertEqual(str(lots.side_charges(20, 1400, "sell", {})), "44.94")
        self.assertEqual(lots.sale_expenses(20, 1400, {}), 16.94)            # 44.94 less 28.00 STT

    def test_lot_shapes(self):
        # broker shape: "symbol", "qty", lots with "price" and no "cost"; MIS lots are not holdings
        p = {"positions": [{"symbol": "INFY", "shares": 53, "lots": [
            {"id": "INFY-1", "date": "2026-11-25", "shares": 53, "price": 1149.0, "cost": 60897.0, "product": "MIS"}]},
            {"ticker": "tcs.ns", "qty": 2, "lots": [{"date": "2026-07-01", "qty": 2, "price": 1982.6, "charges": 3.5}]}]}
        by = lots.lots_of(p)
        self.assertNotIn("INFY", by)
        self.assertEqual(by["TCS"][0]["id"], "TCS-1")
        self.assertAlmostEqual(by["TCS"][0]["cost"], 3968.7, places=2)
        with self.assertRaises(lots.TaxError):
            lots.lots_of({"positions": [{"symbol": "SBIN", "shares": 3}]})

    def test_example_portfolio(self):
        with open(os.path.join(ROOT, "trader-tax", "portfolio.example.json"), encoding="utf-8") as fh:
            ex = json.load(fh)
        by = lots.lots_of(ex)
        self.assertEqual(sorted(by), ["HDFCBANK", "INFY", "RELIANCE", "SBIN", "TCS"])
        for t, ls in by.items():
            for l in ls:
                self.assertEqual(l["shares"], int(l["shares"]), t)


class Intraday(unittest.TestCase):
    def test_speculative_from_the_paper_ledger(self):
        sp = lots.speculative(_j(LEDGER_PATH), 2026)
        self.assertEqual(sp["trades"], 2)
        self.assertEqual(sp["gross"], -199.6)           # -1,123.60 on 25 Nov, +924.00 on 26 Nov
        self.assertEqual(sp["charges"], 113.55)
        self.assertEqual(sp["net"], -313.15)
        self.assertEqual(lots.speculative(_j(LEDGER_PATH), 2025)["trades"], 0)

    def test_delivery_sells_missing_from_the_tax_log(self):
        u = lots.unlogged_delivery_sells(_j(LEDGER_PATH), sales(), 2026)
        self.assertEqual(u, [{"date": "2026-11-26", "symbol": "SBIN", "qty": 5.0, "price": 1135.95}])
        logged = sales() + [{"date": "2026-11-26", "symbol": "SBIN", "shares": 5, "short": 0, "long": 4329.75}]
        self.assertEqual(lots.unlogged_delivery_sells(_j(LEDGER_PATH), logged, 2026), [])


class Harvest(unittest.TestCase):
    def test_losses_headroom_and_gains(self):
        res = lots.harvest(pf(), prices(), TODAY, sales())
        self.assertEqual(res["headroom"], 67000.0)
        self.assertEqual([r["id"] for r in res["loss_lots"]], ["INFY-2", "INFY-1", "TCS-1", "RELIANCE-1"])
        self.assertEqual(res["loss_lots"][3]["days_to_long"], 1)
        infy, tcs, rel = res["losses"]
        self.assertEqual((infy["symbol"], infy["shares"], infy["lots"]), ("INFY", 50, ["INFY-1", "INFY-2"]))
        self.assertEqual(infy["loss"], -19381.02)
        self.assertEqual(infy["tax_change"], -2496.0)    # the 12,000 STCG at 20% + cess
        self.assertEqual(infy["wasted"], 7381.02)        # set against LTCG the exemption covered
        self.assertEqual(tcs["tax_change"], -1014.35)
        self.assertEqual(rel["tax_change"], -379.48)
        self.assertEqual(res["gains"], [{"symbol": "SBIN", "price": 1123.9, "shares": 50, "lots": ["SBIN-1"],
                                         "ltcg": 40327.03, "tax_change": 0.0, "tax_saved_later": 5040.88}])

    def test_orders_match_the_plain_order_shape(self):
        orders = lots.harvest_orders(lots.harvest(pf(), prices(), TODAY, sales()))
        self.assertEqual([(o["symbol"], o["qty"]) for o in orders],
                         [("INFY", 50), ("TCS", 8), ("RELIANCE", 10), ("SBIN", 50)])
        o = orders[0]
        self.assertEqual({k: v for k, v in o.items() if k != "why"},
                         {"symbol": "INFY", "exchange": "NSE", "side": "SELL", "qty": 50, "product": "CNC",
                          "order_type": "MARKET", "validity": "DAY", "source": "tax-harvest"})
        self.assertIn("Not tax advice", o["why"])
        self.assertIn("GAAR", o["why"])
        self.assertNotIn("wash sale", o["why"].lower().replace("wash-sale rule", ""))

    def test_a_loss_that_saves_nothing_is_not_proposed(self):
        # only exempt LTCG booked this year: any loss now just eats into the exemption
        res = lots.harvest(pf(), prices(), TODAY, [sales()[1]])
        self.assertEqual([c["useful"] for c in res["losses"]], [False, False, False])
        names = [o["symbol"] for o in lots.harvest_orders(res)]
        self.assertEqual(names, ["SBIN"])
        self.assertEqual(len(lots.harvest_orders(res, include_all=True)), 4)

    def test_fifo_reaches_a_newer_loser_through_an_older_winner(self):
        p = {"positions": [{"symbol": "TCS", "lots": [
            {"id": "A", "date": "2025-01-10", "shares": 2, "cost": 5000},
            {"id": "B", "date": "2026-01-10", "shares": 10, "cost": 32000}]}]}
        self.assertEqual(lots.fifo_loss_prefix(lots.lots_of(p)["TCS"], 2572.5, TODAY), (2, -6130.0, 12.0))
        res = lots.harvest(p, {"TCS": 2572.5}, TODAY, [{"date": "2026-06-01", "short": 20000, "long": 0}])
        self.assertFalse(res["losses"][0]["only_losers"])
        self.assertIn("older lots", lots.harvest_orders(res)[0]["why"])

    def test_gain_harvest_stops_at_the_headroom(self):
        res = lots.harvest(pf(), prices(), TODAY, [{"date": "2026-06-15", "short": 0, "long": 100000}])
        self.assertEqual(res["headroom"], 25000.0)
        g = res["gains"][0]
        self.assertEqual((g["symbol"], g["shares"]), ("SBIN", 30))   # 30 x 806.90 = 24,207 fits, 31 does not
        self.assertLessEqual(g["ltcg"], 25000.0)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.pf = os.path.join(self.d, "portfolio.json")
        self.state = os.path.join(self.d, "tax.json")
        shutil.copy(PF_PATH, self.pf)
        shutil.copy(STATE_PATH, self.state)

    def tearDown(self):
        shutil.rmtree(self.d)

    def common(self, today="2026-11-27"):
        return ["--portfolio", self.pf, "--prices", PRICES_PATH, "--state", self.state,
                "--config", os.path.join(self.d, "config.json"), "--ledger", LEDGER_PATH, "--today", today]

    def test_report(self):
        code, text, _ = run(["report", "--lots"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("SBIN-1", text)
        self.assertIn("grandfathered cost", text)
        self.assertIn("headroom left ₹67,000", text)
        self.assertIn("speculative business income", text)
        self.assertIn("Unlogged delivery sell", text)
        self.assertIn("Not tax advice", text)

    def test_sell_log_and_record(self):
        code, text, _ = run(["sell", "RELIANCE", "10", "--price", "1382.6"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("STCG -₹1,824.43", text)
        self.assertIn("down ₹379.48", text)
        code, text, _ = run(["sell", "RELIANCE", "10", "--price", "1382.6", "--log"] + self.common("2026-11-28"))
        self.assertEqual(code, 0)
        self.assertEqual(_j(self.pf), pf())                     # --log leaves the lots alone
        last = _j(self.state)["realized"][-1]
        self.assertEqual((last["short"], last["long"]), (0.0, -1824.43))
        code, _, _ = run(["sell", "TCS", "8", "--price", "2572.5", "--record"] + self.common())
        self.assertEqual(code, 0)
        tcs = [p for p in _j(self.pf)["positions"] if p.get("symbol") == "TCS"][0]
        self.assertEqual((tcs["shares"], [l["id"] for l in tcs["lots"]]), (5, ["TCS-2"]))

    def test_harvest_write(self):
        out = os.path.join(self.d, "orders.json")
        code, text, _ = run(["harvest", "--write", out] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("no wash-sale rule", text)
        doc = _j(out)
        self.assertEqual((doc["created_by"], doc["status"], doc["paper"]), ("trader-tax", "proposed", True))
        self.assertRegex(doc["created_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        self.assertEqual([o["symbol"] for o in doc["orders"]], ["INFY", "TCS", "RELIANCE", "SBIN"])
        code, _, _ = run(["harvest", "--min-loss", "100000", "--no-gains"] + self.common())
        self.assertEqual(code, 1)

    def test_fy(self):
        code, text, _ = run(["fy", "--fy", "2025"] + self.common())
        self.assertEqual(code, 0)
        self.assertIn("FY 2025-26", text)
        self.assertIn("Schedule 112A", text)
        code, text, _ = run(["fy", "--json"] + self.common())
        doc = json.loads(text)
        self.assertEqual(doc["capital_gains"]["tax"], 2496.0)
        self.assertEqual(doc["speculative"]["net"], -313.15)

    def test_missing_portfolio(self):
        code, _, err = run(["report", "--portfolio", os.path.join(self.d, "nope.json")])
        self.assertEqual(code, 1)
        self.assertIn("no portfolio", err)


if __name__ == "__main__":
    unittest.main()
