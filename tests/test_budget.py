import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal

from _load import load, ROOT, FIX

size = load("trader-budget", "size")

CFG = os.path.join(ROOT, "trader-budget", "config.example.json")
PLAN = os.path.join(FIX, "trader-budget", "plan-infy.json")
TARGETS = os.path.join(ROOT, "trader-budget", "targets.example.json")
ORDERS = os.path.join(FIX, "trader-risk", "orders-infy.json")
WEIGHT_ORDERS = os.path.join(FIX, "trader-risk", "orders-weights.json")
NOW = "2026-11-25 09:40"
TODAY = "2026-11-25"
# closes on Friday 2026-11-27, from tests/fixtures/nse/*.NS-1d-1y.json
CLOSES = {"RELIANCE": 1382.6, "HDFCBANK": 857.25, "INFY": 1151.3, "TCS": 2572.5, "SBIN": 1123.9}
CONTRACT_CFG = {
    "budget": 100000, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_inr": 80000, "min_order_inr": 500,
    "max_loss_per_trade_inr": 500, "max_daily_loss_inr": 1500, "max_trades_per_day": 3, "max_orders_per_day": 10,
    "min_reward_risk": 1.0, "require_stop": True,
    "no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:10", "product": "MIS",
    "paper": True, "blocked": [], "allow_options": False, "allow_margin": False, "allow_short": False,
    "charges": {"brokerage_per_order": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025,
                "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18},
    "charges_cnc": {"brokerage_per_order": 0, "brokerage_pct": 0, "stt_buy_pct": 0.1, "stt_sell_pct": 0.1,
                    "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "gst_pct": 18,
                    "dp_charge_per_sell": 15.93},
    "holidays": {}, "tick_size": {},
}


def cfg(**over):
    with open(CFG) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def plan(**over):
    with open(PLAN) as fh:
        p = json.load(fh)
    p.update(over)
    return p


def rows(path):
    with open(path) as fh:
        return size.parse_weights(json.load(fh))


def shares(result):
    return {p["ticker"]: p["shares"] for p in result["positions"]}


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(argv)
    return code, out.getvalue(), err.getvalue()


def prices_doc(price, quote_time="2026-11-25T04:11:00Z"):
    return {"as_of": quote_time, "source": "yahoo", "prices": {"INFY": price},
            "detail": {"INFY": {"prev_close": 1137.4, "time": quote_time, "source": "yahoo"}}}


class SmallAccount(unittest.TestCase):
    """A ₹1,000 account that risks 2 % a trade and 6 % a day, on HDFCBANK's real 2026-11-27 breakout
    (range 858.00 to 864.45, entry 865.80 at 10:10 AM, midpoint stop 861.20 on the ₹0.05 tick, 1R 870.40)."""
    CFG = {"budget": 1000, "grow_with_account": True, "cash_buffer_pct": 5, "max_position_pct": 100,
           "max_order_inr": None, "min_order_inr": 100, "max_loss_per_trade_pct": 2, "max_daily_loss_pct": 6,
           "max_loss_per_trade_inr": None, "max_daily_loss_inr": None,
           "charges": {"brokerage_per_order": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025,
                       "exchange_txn_pct": 0.0030699, "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18}}
    PLAN = {"symbol": "HDFCBANK", "side": "buy", "date": "2026-11-27", "setup": "orb", "entry": 865.8,
            "stop": 861.2, "target": 870.4, "flat_by": "15:10"}

    def test_percent_limits_follow_the_account(self):
        self.assertEqual(size.loss_caps(self.CFG, 1000), (20.0, 60.0))
        self.assertEqual(size.loss_caps(self.CFG, 1234.56), (24.69, 74.07))  # rounded down to the paisa
        # a fixed rupee limit and a percent: the smaller one wins
        self.assertEqual(size.loss_caps({"max_loss_per_trade_inr": 500, "max_loss_per_trade_pct": 2}, 100000),
                         (500.0, None))
        self.assertEqual(size.loss_caps({"max_loss_per_trade_inr": 500, "max_loss_per_trade_pct": 2}, 10000),
                         (200.0, None))
        self.assertEqual(size.loss_caps({}, 1000), (None, None))

    def test_one_share_with_dhan_charges(self):
        s = size.size_trade(self.PLAN, self.CFG, cash=1000.0, today="2026-11-27")
        self.assertEqual((s["qty"], s["bound_by"]), (1, "position cap"))
        self.assertEqual((s["max_loss_per_trade_inr"], s["loss_at_stop"], s["est_charges"], s["max_loss"]),
                         (20.0, 4.6, 0.92, 5.52))

    def test_the_budget_grows_with_the_paper_account(self):
        s = size.size_trade(self.PLAN, self.CFG, cash=1800.0, today="2026-11-27")
        self.assertEqual((s["qty"], s["max_loss_per_trade_inr"]), (1, 36.0))
        s = size.size_trade(self.PLAN, self.CFG, cash=2000.0, today="2026-11-27")
        self.assertEqual((s["qty"], s["max_loss_per_trade_inr"]), (2, 40.0))  # ₹1,900 after the buffer
        fixed = dict(self.CFG, grow_with_account=False)
        self.assertEqual(size.size_trade(self.PLAN, fixed, cash=2000.0, today="2026-11-27")["qty"], 1)


class Money(unittest.TestCase):
    def test_indian_digit_grouping(self):
        self.assertEqual(size.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(size.inr(5000), "₹5,000")
        self.assertEqual(size.inr(1234567.89), "₹12,34,567.89")
        self.assertEqual(size.inr(999), "₹999")
        self.assertEqual(size.inr(-493.6), "-₹493.60")

    def test_nse_tick_slabs(self):
        for price, tick in ((249.99, "0.01"), (250, "0.05"), (999.95, "0.05"), (1000, "0.10"), (4999.9, "0.10"),
                            (5000, "0.50"), (10000, "1.00"), (20000, "5.00")):
            self.assertEqual(size.tick_size(price), Decimal(tick), price)
        self.assertEqual(size.to_tick(1149.03), 1149.0)
        self.assertEqual(size.to_tick(1140.95, down=True), 1140.9)
        self.assertEqual(size.to_tick(857.27), 857.25)
        self.assertEqual(size.to_tick(1149.3, "INFY", {"tick_size": {"INFY": 0.5}}), 1149.5)

    def test_round_trip_charges(self):
        # 53 INFY bought at 1149.00 and sold at the stop 1140.90: brokerage 18.27 + 18.14, STT 15.12,
        # NSE 3.60, SEBI 0.12, stamp 1.83, GST 7.22
        self.assertEqual(size.round_trip_charges(53, 1149.0, 1140.9, cfg()), Decimal("64.30"))
        self.assertEqual(size.round_trip_charges(1, 1149.0, 1140.9, cfg()), Decimal("1.21"))
        # brokerage is capped at 20 an order: 100 shares is 1,14,900 of turnover a side
        self.assertEqual(size.round_trip_charges(100, 1149.0, 1165.2, cfg()), Decimal("88.16"))
        self.assertEqual(size.round_trip_charges(0, 1149.0, 1140.9, cfg()), Decimal("0.00"))
        free = cfg(charges={"brokerage_per_order": 0})
        self.assertEqual(size.round_trip_charges(53, 1149.0, 1140.9, free), Decimal("21.34"))

    def test_delivery_charges(self):
        # CNC: STT 0.1% both sides, stamp 0.015%, no brokerage, a DP charge of 15.93 on the sell day
        self.assertEqual(size.round_trip_charges(20, 1382.6, 1400.0, cfg(), "CNC"), Decimal("77.75"))
        self.assertEqual(size.side_charges(20, 1382.6, "buy", cfg(), "CNC"), Decimal("32.80"))
        self.assertEqual(size.side_charges(20, 1400.0, "sell", cfg(), "CNC"), Decimal("44.94"))
        self.assertEqual(size.side_charges(53, 1149.0, "buy", cfg()), Decimal("25.59"))
        self.assertEqual(size.side_charges(53, 1140.9, "sell", cfg()), Decimal("38.71"))

    def test_symbols(self):
        self.assertEqual(size.norm_symbol(" m&m.ns "), "M&M")
        self.assertEqual(size.weights_from_arg("bajaj-auto=10,M&M=5"), {"BAJAJ-AUTO": "10", "M&M": "5"})


class TheExample(unittest.TestCase):
    """INFY, Wednesday 2026-11-25: opening range 1145.70 / 1136.20, the 09:35 bar closes at 1149.00.
    Rs 1,00,000, 10% buffer, Rs 500 max loss: 53 shares, Rs 429.30 at the stop + Rs 64.30 charges."""

    def test_config_example_is_the_contract(self):
        with open(CFG) as fh:
            self.assertEqual(json.load(fh), CONTRACT_CFG)

    def test_infy_is_53_shares_bound_by_the_max_loss_with_charges(self):
        s = size.size_trade(plan(), cfg(), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (53, "max loss"))
        self.assertEqual((s["entry"], s["stop"], s["target"]), (1149.0, 1140.9, 1165.2))
        self.assertEqual((s["risk_per_share"], s["reward_risk"]), (8.1, 2.0))
        self.assertEqual(s["cost"], 60897.0)
        self.assertEqual((s["loss_at_stop"], s["est_charges"], s["max_loss"]), (429.3, 64.3, 493.6))
        self.assertEqual(s["cash_buffer"], 10000)
        self.assertEqual([(l["name"], l["shares"]) for l in s["limits"]],
                         [("max loss", 53), ("position cap", 65), ("max order", 69), ("cash", 78)])
        self.assertEqual([l["name"] for l in s["limits"] if l["binds"]], ["max loss"])
        self.assertIsNone(s["refusal"])

    def test_without_charges_it_would_be_61_shares(self):
        # 500 / 8.10 = 61, but 61 shares lose 494.10 + 71.76 of charges = 565.86 at the stop
        self.assertEqual(size.loss_at_stop(61, 1149.0, 1140.9, cfg())[0], Decimal("565.86"))
        self.assertEqual(size.loss_at_stop(54, 1149.0, 1140.9, cfg())[0], Decimal("502.92"))
        self.assertEqual(size.shares_for_loss(500, 1149.0, 1140.9, cfg()), 53)

    def test_the_paper_order(self):
        o = size.paper_order(size.size_trade(plan(), cfg(), today=TODAY))
        why = o.pop("why")
        self.assertEqual(o, {
            "symbol": "INFY", "exchange": "NSE", "side": "BUY", "qty": 53, "product": "MIS",
            "order_type": "MARKET", "stop_loss": 1140.9, "target": 1165.2, "validity": "DAY", "flat_by": "15:10",
            "max_loss": 493.6, "est_charges": 64.3, "source": "budget-plan",
            "plan": {"entry": 1149.0, "stop": 1140.9, "target": 1165.2, "risk_per_share": 8.1,
                     "max_loss": 493.6, "setup": "orb", "entry_time": "09:40", "flat_by": "15:10"}})
        self.assertIn("bound by your ₹500 max loss per trade", why)
        self.assertIn("₹429.30 at the stop plus about ₹64.30 of charges = ₹493.60", why)
        self.assertIsInstance(o["qty"], int)

    def test_the_fixture_orders_file_is_what_it_writes(self):
        with open(ORDERS, encoding="utf-8") as fh:
            fixture = json.load(fh)["orders"][0]
        self.assertEqual(size.paper_order(size.size_trade(plan(), cfg(), today=TODAY)), fixture)

    def test_a_limit_order(self):
        o = size.paper_order(size.size_trade(plan(), cfg(), limit=1149.0, today=TODAY))
        self.assertEqual((o["order_type"], o["price"], o["qty"]), ("LIMIT", 1149.0, 53))
        s = size.size_trade(plan(), cfg(), limit=1148.5, today=TODAY)
        self.assertEqual((s["risk_per_share"], s["qty"], s["est_charges"], s["max_loss"]), (7.6, 56, 67.93, 493.53))
        self.assertEqual(size.paper_order(s)["price"], 1148.5)
        self.assertEqual(size.size_trade(plan(), cfg(), limit=1148.53, today=TODAY)["entry"], 1148.5)

    def test_cli_writes_one_paper_order(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("Size: 53 shares of INFY = ₹60,897 at 1149.00", text)
            self.assertIn("53 x 8.10 = ₹429.30, plus about ₹64.30 of charges = ₹493.60", text)
            self.assertIn("75% of ₹1,00,000 = ₹75,000 / 1149.00", text)
            self.assertIn("<- binds", text)
            self.assertIn("BUY 53 INFY on NSE, MIS, MARKET, DAY, stop-loss 1140.90, target 1165.20", text)
            self.assertIn("Flat by 15:10 IST", text)
            self.assertIn("not financial advice", text)
            self.assertNotIn("$", text)
            with open(out, encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertEqual(doc["status"], "proposed")
            self.assertIs(doc["paper"], True)
            self.assertEqual(doc["created_at"], "2026-11-25T04:10:00Z")
            self.assertEqual(len(doc["orders"]), 1)
            self.assertEqual(doc["orders"][0]["max_loss"], 493.6)

    def test_cli_json_and_limit(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--now", NOW,
                             "--limit", "--json"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(out["sizing"]["qty"], 53)
        self.assertEqual(out["orders"][0]["price"], 1149.0)


class PlanRules(unittest.TestCase):
    def test_a_stop_too_far_is_a_plain_refusal(self):
        far = plan(stop=640.0, target=2200.0)
        s = size.size_trade(far, cfg(), today=TODAY)
        self.assertEqual(s["qty"], 0)
        self.assertIn("one share loses ₹509.89 at the stop", s["refusal"])
        self.assertIn("more than your ₹500 max loss per trade", s["refusal"])
        self.assertIsNone(size.paper_order(s))
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(far, fh)
            out = os.path.join(d, "orders.json")
            code, text, _ = run(["--plan", p, "--config", CFG, "--portfolio", os.path.join(d, "none"),
                                 "--now", NOW, "--write", out])
            self.assertEqual(code, 1)
            self.assertIn("No order:", text)
            self.assertFalse(os.path.exists(out))

    def test_each_limit_can_bind(self):
        s = size.size_trade(plan(), cfg(max_order_inr=50000), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (43, "max order"))
        s = size.size_trade(plan(), cfg(max_loss_per_trade_inr=1000), today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"]), (65, "position cap"))
        s = size.size_trade(plan(), cfg(), cash=20000, today=TODAY)
        self.assertEqual((s["qty"], s["bound_by"], s["cash_available"]), (8, "cash", 10000))

    def test_a_fresh_higher_price_means_a_bigger_risk(self):
        s = size.size_trade(plan(), cfg(), price=1151.0, today=TODAY)
        self.assertEqual((s["entry"], s["entry_from"], s["risk_per_share"]), (1151.0, "price", 10.1))
        self.assertEqual((s["qty"], s["max_loss"], s["reward_risk"]), (44, 497.82, 1.41))
        s = size.size_trade(plan(), cfg(), price=1158.0, today=TODAY)
        self.assertIn("reward:risk 0.42 (target 1165.20, entry 1158.00, stop 1140.90) is under your minimum 1",
                      s["refusal"])
        self.assertIsNone(size.paper_order(s))
        lower = size.size_trade(plan(), cfg(), price=1140.0, today=TODAY)
        self.assertEqual((lower["entry"], lower["qty"]), (1149.0, 53))

    def test_prices_file_is_used_only_when_fresh(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump(prices_doc(1151.0), fh)
            base = ["--plan", PLAN, "--config", CFG, "--portfolio", os.path.join(d, "none"), "--prices", pp, "--json"]
            code, text, _ = run(base + ["--now", "2026-11-25 09:45"])
            out = json.loads(text)
            self.assertEqual((code, out["sizing"]["qty"]), (0, 44))
            self.assertIn("above the plan's entry", out["notes"][0])
            self.assertIn("09:41 IST", out["notes"][0])
            out = json.loads(run(base + ["--now", "2026-11-25 10:30"])[1])
            self.assertEqual(out["sizing"]["qty"], 53)
            self.assertIn("not used", out["notes"][0])

    def test_price_flag_from_the_cm_market_ltp(self):
        code, text, _ = run(["--plan", PLAN, "--config", CFG, "--portfolio", "/nonexistent", "--now", NOW,
                             "--price", "1151", "--json"])
        out = json.loads(text)
        self.assertEqual((code, out["sizing"]["qty"], out["sizing"]["entry_from"]), (0, 44, "price"))
        self.assertIn("given with --price", out["notes"][0])

    def test_the_portfolio_cash_caps_the_size(self):
        with tempfile.TemporaryDirectory() as d:
            pf = os.path.join(d, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"cash": 20000, "positions": []}, fh)
            out = json.loads(run(["--plan", PLAN, "--config", CFG, "--portfolio", pf, "--now", NOW, "--json"])[1])
            self.assertEqual((out["sizing"]["qty"], out["sizing"]["bound_by"]), (8, "cash"))

    def test_bad_plans(self):
        for p, word in ((plan(stop=1150.0), "not below the entry"),
                        (plan(target=1140.0), "already happened"),
                        (plan(target=None), "positive target"),
                        (plan(side="sell"), "long (buy) day trades only"),
                        (plan(symbol=""), "no symbol")):
            with self.assertRaises(size.SizeError) as e:
                size.size_trade(p, cfg(), today=TODAY)
            self.assertIn(word, str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), price=1166.0, today=TODAY)
        self.assertIn("already happened", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(blocked=["infy"]), today=TODAY)
        self.assertIn("blocked list", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(), today="2026-11-26")
        self.assertIn("make a new plan", str(e.exception))
        with self.assertRaises(size.SizeError) as e:
            size.size_trade(plan(), cfg(product="NRML"), today=TODAY)
        self.assertIn("MIS (intraday) or CNC", str(e.exception))

    def test_under_the_minimum_order(self):
        cheap = plan(symbol="IDEA", entry=10.0, stop=9.5, target=11.0)
        s = size.size_trade(cheap, cfg(max_loss_per_trade_inr=10), today=TODAY)
        self.assertEqual(s["qty"], 19)
        self.assertIn("under your ₹500 minimum order", s["refusal"])
        self.assertIsNone(size.paper_order(s))

    def test_cnc_product_from_the_config(self):
        o = size.paper_order(size.size_trade(plan(), cfg(product="CNC"), today=TODAY))
        self.assertEqual(o["product"], "CNC")

    def test_missing_plan_and_weights_only_flags(self):
        code, _, err = run(["--plan", "/nonexistent/plan.json", "--config", CFG, "--now", NOW])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", NOW, "--top", "2"])
        self.assertEqual(code, 1)
        self.assertIn("--weights", err)
        code, _, err = run(["--plan", PLAN, "--config", CFG, "--now", "tomorrow"])
        self.assertEqual(code, 1)
        self.assertIn("IST", err)
        self.assertNotIn("Traceback", err)

    def test_ist_clock(self):
        self.assertEqual(str(size.parse_now("2026-11-25 09:40")), "2026-11-25 04:10:00")
        self.assertEqual(str(size.to_ist(size.parse_now("2026-11-25T04:10:00Z"))), "2026-11-25 09:40:00")


class WeightsMode(unittest.TestCase):
    """A long-term split, whole shares, CNC: Rs 1,00,000, 10% cash, Friday 2026-11-27 closes."""

    def test_the_example_split(self):
        r = size.size(rows(TARGETS), cfg(), prices=CLOSES)
        self.assertEqual(shares(r), {"RELIANCE": 20, "HDFCBANK": 27, "INFY": 15, "TCS": 5, "SBIN": 8})
        self.assertEqual({p["ticker"]: p["rupees"] for p in r["positions"]},
                         {"RELIANCE": 27652.0, "HDFCBANK": 23145.75, "INFY": 17269.5, "TCS": 12862.5,
                          "SBIN": 8991.2})
        self.assertEqual((r["cash_buffer"], r["invested"], r["idle"]), (10000, 89920.95, 79.05))

    def test_the_cap_redistributes(self):
        r = size.size(rows(TARGETS), cfg(max_position_pct=25), prices=CLOSES)
        self.assertEqual(shares(r), {"RELIANCE": 18, "HDFCBANK": 27, "INFY": 16, "TCS": 5, "SBIN": 9})
        self.assertEqual([p["ticker"] for p in r["positions"] if p["capped"]], ["RELIANCE"])
        self.assertEqual((r["invested"], r["idle"]), (89430.95, 569.05))
        for p in r["positions"]:
            self.assertLessEqual(p["rupees"], 25000)

    def test_orders_are_cnc_portfolio_orders(self):
        with open(TARGETS) as fh:
            source = json.load(fh)["source"]
        r = size.size(rows(TARGETS), cfg(), prices=CLOSES)
        orders = size.orders_from(r, source)
        with open(WEIGHT_ORDERS, encoding="utf-8") as fh:
            self.assertEqual(orders, json.load(fh)["orders"])
        self.assertEqual({k: v for k, v in orders[0].items() if k != "why"},
                         {"symbol": "RELIANCE", "exchange": "NSE", "side": "BUY", "qty": 20, "product": "CNC",
                          "order_type": "MARKET", "validity": "DAY", "source": "budget-weights"})
        for o in orders:
            self.assertNotIn("stop_loss", o)

    def test_cap_redistributes_until_nobody_is_over(self):
        w = size.parse_weights({"A": 60, "B": 30, "C": 10})
        r = size.size(w, {"budget": 1000, "cash_buffer_pct": 0, "max_position_pct": 40, "min_order_inr": 1},
                      prices={"A": 1, "B": 1, "C": 1})
        self.assertEqual(shares(r), {"A": 400, "B": 400, "C": 200})
        self.assertEqual(sorted(p["ticker"] for p in r["positions"] if p["capped"]), ["A", "B"])

    def test_slices_under_the_minimum_are_dropped_and_shared_out(self):
        w = size.parse_weights({"A": 90, "B": 7, "C": 3})
        r = size.size(w, {"budget": 10000, "cash_buffer_pct": 10, "max_position_pct": 100, "min_order_inr": 500},
                      prices={"A": 10, "B": 10, "C": 10})
        self.assertNotIn("C", shares(r))
        self.assertEqual(r["invested"], 9000)
        self.assertEqual(r["dropped"][0]["ticker"], "C")

    def test_a_share_dearer_than_its_slice(self):
        w = size.parse_weights({"INFY": 95, "MRF": 5})
        r = size.size(w, cfg(budget=20000), prices={"INFY": 1151.3, "MRF": 150000.0})
        self.assertNotIn("MRF", shares(r))
        self.assertIn("cannot be bought in whole shares", r["dropped"][0]["reason"])

    def test_blocked_and_top(self):
        r = size.size(rows(TARGETS), cfg(blocked=["sbin"]), prices=CLOSES)
        self.assertNotIn("SBIN", shares(r))
        self.assertIn("blocked", r["dropped"][0]["reason"])
        r = size.size(rows(TARGETS), cfg(), prices=CLOSES, top=2)
        self.assertEqual(sorted(shares(r)), ["HDFCBANK", "RELIANCE"])

    def test_prices_are_needed(self):
        with self.assertRaises(size.SizeError) as e:
            size.size(rows(TARGETS), cfg())
        self.assertIn("need a price", str(e.exception))

    def test_no_budget_and_duplicates_are_errors(self):
        with self.assertRaises(size.SizeError):
            size.size(rows(TARGETS), {"cash_buffer_pct": 10}, prices=CLOSES)
        with self.assertRaises(size.SizeError):
            size.size([{"ticker": "SBIN", "name": "", "weight": 1}, {"ticker": "SBIN", "name": "", "weight": 2}],
                      cfg(), prices=CLOSES)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump({"prices": CLOSES}, fh)
            out = os.path.join(d, "trader", "orders.json")
            code, text, _ = run(["--targets", TARGETS, "--config", CFG, "--prices", pp, "--write", out])
            self.assertEqual(code, 0)
            self.assertIn("left idle", text)
            self.assertIn("BUY 20 RELIANCE on NSE, CNC, MARKET, DAY", text)
            self.assertIn("not the day-trade limits", text)
            with open(out, encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertEqual([o["symbol"] for o in doc["orders"]], ["RELIANCE", "HDFCBANK", "INFY", "TCS", "SBIN"])
            code, text, _ = run(["--weights", "INFY=50,SBIN=50", "--config", CFG, "--prices", pp, "--json"])
            self.assertEqual(json.loads(text)["result"]["positions"][0]["shares"], 39)
            code, _, err = run(["--targets", "/nonexistent/targets.json", "--config", CFG])
            self.assertEqual(code, 1)
            self.assertIn("no weights file", err)


if __name__ == "__main__":
    unittest.main()
