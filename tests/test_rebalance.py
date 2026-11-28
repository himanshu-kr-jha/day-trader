import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

rebalance = load("trader-rebalance", "rebalance")
check = load("trader-risk", "check")

D = os.path.join(FIX, "trader-rebalance")
# Monday 2026-11-30 10:30 IST, a trading day
MONDAY = datetime.datetime(2026, 11, 30, 5, 0)


def read(name):
    with open(os.path.join(D, name)) as fh:
        return json.load(fh)


def setup(cash_add=0, prices=None, price_file="prices.json", **cfg_over):
    """The five-stock portfolio bought on 2025-11-27 (a ₹1,00,000 split at that day's closes)."""
    pf = read("portfolio.json")
    pf["cash"] = round(pf["cash"] + cash_add, 2)
    px = dict(read(price_file)["prices"])
    px.update(prices or {})
    cfg = read("config.json")
    cfg.update(cfg_over)
    return pf, px, rebalance.parse_targets(read("targets.json"), cfg.get("blocked")), cfg


def orders(res):
    return [(o["side"], o["symbol"], o["qty"]) for o in res["orders"]]


class OneYearOn(unittest.TestCase):
    def test_on_the_day_it_was_bought_nothing_trades(self):
        res = rebalance.plan(*setup(price_file="prices-2025-11-27.json"))
        self.assertEqual(res["orders"], [])
        self.assertEqual(res["account_value"], 100000)
        self.assertEqual([r["symbol"] for r in res["rows"]], ["RELIANCE", "HDFCBANK", "INFY", "TCS", "SBIN"])
        self.assertEqual(res["rows"][0]["target_pct"], 25.0)     # 30% weight, capped at 25%
        for r in res["rows"]:
            self.assertLess(abs(r["drift"]), 2, r["symbol"])

    def test_a_year_later_everything_is_inside_the_band(self):
        res = rebalance.plan(*setup())
        self.assertEqual(res["account_value"], 87344)
        self.assertEqual(res["orders"], [])
        drift = {r["symbol"]: r["drift"] for r in res["rows"]}
        self.assertEqual(drift, {"RELIANCE": -1.26, "HDFCBANK": -0.64, "INFY": -2.75, "TCS": 0.8, "SBIN": 2.3})

    def test_a_tight_band_sells_sbin_and_buys_infy(self):
        res = rebalance.plan(*setup(), band=2)
        self.assertEqual(orders(res), [("SELL", "SBIN", 1), ("BUY", "INFY", 2)])
        self.assertEqual([o["est_charges"] for o in res["orders"]], [17.09, 2.73])
        self.assertEqual(res["cash_after"], 8896.53)
        self.assertTrue(any("SELL SBIN" in n and "DP charge" in n for n in res["notes"]), res["notes"])

    def test_new_cash_buys_only_what_left_the_band(self):
        res = rebalance.plan(*setup(cash_add=20000))
        self.assertEqual(res["cap"], 26836)
        self.assertEqual(orders(res), [("BUY", "RELIANCE", 4), ("BUY", "INFY", 5)])
        hold = [r["symbol"] for r in res["rows"] if r["action"] == "hold"]
        self.assertEqual(hold, ["HDFCBANK", "TCS", "SBIN"])
        self.assertEqual(res["est_charges"], 13.39)

    def test_orders_are_plain_cnc_portfolio_orders_that_pass_risk(self):
        pf, px, w, cfg = setup(cash_add=50000)
        res = rebalance.plan(pf, px, w, cfg)
        self.assertEqual(orders(res), [("BUY", "RELIANCE", 9), ("BUY", "HDFCBANK", 14), ("BUY", "INFY", 10)])
        for o in rebalance.clean(res["orders"]):
            self.assertEqual((o["exchange"], o["product"], o["order_type"], o["validity"], o["source"]),
                             ("NSE", "CNC", "MARKET", "DAY", "rebalance"))
            self.assertIsInstance(o["qty"], int)
            for k in ("stop_loss", "target", "plan", "notional"):
                self.assertNotIn(k, o)
        self.assertGreaterEqual(res["cash_after"], res["cash_buffer"])
        risk = check.check(rebalance.clean(res["orders"]), cfg, portfolio=pf, prices=px, now=MONDAY)
        self.assertEqual(risk["block"], 0, risk["results"])


class Drift(unittest.TestCase):
    def test_sells_come_before_buys_and_never_more_than_held(self):
        res = rebalance.plan(*setup(prices={"SBIN": 1123.9 * 2}))
        self.assertEqual(res["orders"][0]["side"], "SELL")
        self.assertEqual(res["orders"][0]["symbol"], "SBIN")
        sides = [o["side"] for o in res["orders"]]
        self.assertEqual(sides, sorted(sides, key=lambda s: s != "SELL"))
        self.assertLessEqual(res["orders"][0]["qty"], 9)
        self.assertIn("drifted", res["orders"][0]["why"])
        pf, px, w, cfg = setup(prices={"SBIN": 1123.9 * 2})
        risk = check.check(rebalance.clean(res["orders"]), cfg, portfolio=pf, prices=px, now=MONDAY)
        self.assertEqual(risk["block"], 0, risk["results"])

    def test_band(self):
        self.assertEqual(rebalance.plan(*setup(cash_add=20000), band=6)["orders"], [])
        res = rebalance.plan(*setup(cash_add=20000), band=1)
        self.assertEqual(orders(res), [("BUY", "RELIANCE", 4), ("BUY", "HDFCBANK", 6), ("BUY", "INFY", 5)])
        self.assertTrue(any(n.startswith("TCS buy of ₹2,073.20 does not reach one whole share") for n in res["notes"]))
        self.assertTrue(any("buys scaled to 99%" in n for n in res["notes"]))

    def test_untracked_holdings_are_left_alone_unless_asked(self):
        pf, px, w, cfg = setup()
        pf["positions"].append({"ticker": "M&M", "qty": 2})
        px["M&M"] = 3500.0
        res = rebalance.plan(pf, px, w, cfg)
        mm = [r for r in res["rows"] if r["symbol"] == "M&M"][0]
        self.assertEqual(mm["action"], "untracked, left alone")
        self.assertNotIn("M&M", [o["symbol"] for o in res["orders"]])
        res = rebalance.plan(pf, px, w, cfg, sell_untracked=True)
        self.assertIn(("SELL", "M&M", 2), orders(res))

    def test_yahoo_suffix_and_case_are_normalised(self):
        pf, px, w, cfg = setup()
        px = {k.lower() + ".NS": v for k, v in px.items()}
        self.assertEqual(rebalance.plan(pf, px, w, cfg)["account_value"], 87344)

    def test_missing_price_is_an_error(self):
        pf, px, w, cfg = setup()
        del px["TCS"]
        with self.assertRaises(rebalance.RebalanceError) as e:
            rebalance.plan(pf, px, w, cfg)
        self.assertIn("cm_get_stock_quote", str(e.exception))

    def test_fractional_holdings_are_refused(self):
        pf, px, w, cfg = setup()
        pf["positions"][0]["shares"] = 15.5
        with self.assertRaises(rebalance.RebalanceError):
            rebalance.plan(pf, px, w, cfg)

    def test_max_order_and_scaling(self):
        res = rebalance.plan(*setup(cash_add=500000))
        self.assertTrue(all(o["_inr"] <= 80000 for o in res["orders"]))
        self.assertEqual(sum("max order" in n for n in res["notes"]), 3)
        pf, px, w, cfg = setup(cash_add=50000)
        pf["positions"].append({"symbol": "M&M", "shares": 15})
        px["M&M"] = 3500.0
        res = rebalance.plan(pf, px, w, cfg)
        self.assertTrue(any("buys scaled" in n for n in res["notes"]), res["notes"])
        self.assertGreaterEqual(res["cash_after"], res["cash_buffer"] - 1)

    def test_side_charges_match_the_pack(self):
        self.assertEqual(str(rebalance.side_charges(20, 1382.6, "buy", {}, "CNC")), "32.80")
        self.assertEqual(str(rebalance.side_charges(20, 1400, "sell", {}, "CNC")), "44.94")
        self.assertEqual(rebalance.inr(123456.5), "₹1,23,456.50")


class Cli(unittest.TestCase):
    def test_write_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            doc = read("portfolio.json")
            doc["cash"] += 20000
            with open(pf, "w") as fh:
                json.dump(doc, fh)
            out = os.path.join(d, "orders.json")
            base = ["--prices", os.path.join(D, "prices.json"), "--targets", os.path.join(D, "targets.json"),
                    "--config", os.path.join(D, "config.json")]
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = rebalance.main(["--portfolio", pf, "--write", out] + base)
            self.assertEqual(code, 0)
            text = buf.getvalue()
            self.assertIn("not financial advice", text)
            self.assertIn("SEBI-registered", text)
            self.assertIn("BUY 4 RELIANCE, CNC, MARKET", text)
            self.assertNotIn("$", text)
            self.assertNotIn(chr(0x2014), text)
            with open(out) as fh:
                written = json.load(fh)
            self.assertEqual(written["created_by"], "trader-rebalance")
            self.assertEqual(written["status"], "proposed")
            self.assertIs(written["paper"], True)
            self.assertTrue(written["created_at"].endswith("Z"))
            self.assertTrue(all(not k.startswith("_") for o in written["orders"] for k in o))
            with redirect_stdout(io.StringIO()):
                code = rebalance.main(["--portfolio", os.path.join(D, "portfolio.json")] + base)
            self.assertEqual(code, 1)
            err = io.StringIO()
            with redirect_stderr(err):
                code = rebalance.main(["--portfolio", os.path.join(d, "none.json")] + base)
            self.assertEqual(code, 1)
            self.assertIn("no portfolio", err.getvalue())

    def test_a_sell_points_to_trader_tax(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rebalance.main(["--portfolio", os.path.join(D, "portfolio.json"), "--prices", os.path.join(D, "prices.json"),
                            "--targets", os.path.join(D, "targets.json"), "--config", os.path.join(D, "config.json"),
                            "--band", "2"])
        self.assertIn("/trader-tax", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
