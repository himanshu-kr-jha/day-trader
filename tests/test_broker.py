import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")

CFG_PATH = os.path.join(ROOT, "trader-budget", "config.example.json")
ORDERS_PATH = os.path.join(FIX, "trader-risk", "orders-infy.json")
WEIGHTS_PATH = os.path.join(FIX, "trader-risk", "orders-weights.json")
PLAN_PATH = os.path.join(FIX, "trader-budget", "plan-infy.json")
NOW = "2026-11-25 09:40"
TODAY = "2026-11-25"
INFY_PAPER = {"symbol": "INFY", "exchange": "NSE", "side": "BUY", "qty": 53, "product": "MIS",
              "order_type": "MARKET", "stop_loss": 1140.9, "target": 1165.2, "validity": "DAY", "flat_by": "15:10"}
INFY_PLAIN = ("BUY 53 INFY on NSE, MIS, MARKET, good for today / stop-loss 1140.90 / target 1165.20 / "
              "flat by 15:10 IST / max loss about ₹493.60 if the stop fills at 1140.90, incl. about ₹64.30 "
              "of charges (it can fill worse in a fast market)")
CLOSES = {"RELIANCE": 1382.6, "HDFCBANK": 857.25, "INFY": 1151.3, "TCS": 2572.5, "SBIN": 1123.9}


def infy(**over):
    with open(ORDERS_PATH, encoding="utf-8") as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ticket.main(argv)
    return code, out.getvalue(), err.getvalue()


class ExplicitYes(unittest.TestCase):
    def yes(self, reply, order=None, batch=("INFY", "TCS")):
        return ticket.parse_yes(reply, order or infy(), batch)[0]

    def test_plain_yes_counts(self):
        for r in ("yes", "Yes.", "YES", "y", "yes place it", "Yes, buy it", "yes INFY", "yes 53 INFY",
                  "yes 1140.90", "yes max loss 493.60", "yes ₹493.60", "yes target 1165.2"):
            self.assertTrue(self.yes(r), r)

    def test_anything_else_does_not(self):
        for r in ("", "sure", "ok", "okay", "haan", "theek hai", "go", "do it", "yeah", "yep", "send it",
                  "yes to all", "yes, all of them", "yes to the rest", "yes both",
                  "yes TCS", "yes 54", "yes 60 INFY", "yes but make it 40", "yes?", "no", "not yes",
                  "yes, wait", "yes if it is under 1150", "yes, stop 1140.90"):
            self.assertFalse(self.yes(r), r)

    def test_amount_must_match_this_order(self):
        sell = {"symbol": "SBIN", "exchange": "NSE", "side": "SELL", "qty": 8, "product": "CNC",
                "order_type": "MARKET", "validity": "DAY"}
        self.assertTrue(self.yes("yes sell 8 SBIN", sell, ["SBIN"]))
        self.assertFalse(self.yes("yes sell 9", sell, ["SBIN"]))

    def test_symbols_with_ampersands_and_digits(self):
        mm = {"symbol": "M&M", "side": "BUY", "qty": 4, "product": "CNC", "order_type": "MARKET"}
        self.assertTrue(self.yes("yes M&M", mm, ["M&M", "INFY"]))
        self.assertFalse(self.yes("yes INFY", mm, ["M&M", "INFY"]))
        three_m = {"symbol": "3MINDIA", "side": "BUY", "qty": 1, "product": "CNC", "order_type": "MARKET"}
        self.assertTrue(self.yes("yes 3MINDIA", three_m, ["3MINDIA"]))


class TicketShape(unittest.TestCase):
    def test_the_paper_order_leaves_out_the_notes(self):
        self.assertEqual(ticket.paper_input(infy()), INFY_PAPER)
        self.assertEqual(ticket.fingerprint(infy()), ticket.fingerprint(INFY_PAPER))

    def test_plain_words(self):
        self.assertEqual(ticket.plain(infy()), INFY_PLAIN)
        sell = {"symbol": "SBIN", "exchange": "NSE", "side": "SELL", "qty": 8, "product": "CNC",
                "order_type": "LIMIT", "price": 1130.0, "validity": "DAY"}
        self.assertEqual(ticket.plain(sell), "SELL 8 SBIN on NSE, CNC, LIMIT 1130.00, good for today")
        lim = {k: v for k, v in infy(order_type="LIMIT", price=1148.5).items() if k not in ("max_loss", "est_charges")}
        self.assertEqual(ticket.plain(lim).split(" / ")[0], "BUY 53 INFY on NSE, MIS, LIMIT 1148.50, good for today")
        self.assertEqual(ticket.max_loss(lim, {}), (467.09, 1140.9))
        self.assertEqual(ticket.max_loss(INFY_PAPER), (None, 1140.9))

    def test_paper_only(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "trader-broker", "claude_desktop_config.example.json")))
        with open(os.path.join(ROOT, "trader-broker", "ticket.py"), encoding="utf-8") as fh:
            src = fh.read()
        for never in ("urllib", "http.client", "socket", "requests", "place_stock_order", "alpaca"):
            self.assertNotIn(never, src.lower())


class Flow(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.orders = os.path.join(self.d, "orders.json")
        shutil.copy(ORDERS_PATH, self.orders)
        self.cfg = os.path.join(self.d, "config.json")
        shutil.copy(CFG_PATH, self.cfg)
        self.risk = os.path.join(self.d, "state", "risk.json")
        self.state = os.path.join(self.d, "state", "broker.json")
        self.pf = os.path.join(self.d, "portfolio.json")
        self.prices = os.path.join(self.d, "prices.json")
        with open(self.prices, "w") as fh:
            json.dump({"prices": CLOSES}, fh)
        self.none = os.path.join(self.d, "none")

    def tearDown(self):
        shutil.rmtree(self.d)

    def args(self, *extra, **kw):
        return list(extra) + ["--orders", self.orders, "--config", self.cfg, "--risk", self.risk,
                              "--state", self.state, "--now", kw.get("now", NOW)]

    def run_risk(self, now=NOW, prices=None):
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return check.main(["--orders", self.orders, "--config", self.cfg, "--portfolio", self.pf,
                               "--prices", prices or self.none, "--state", self.state, "--now", now,
                               "--out", self.risk])

    def state_doc(self):
        with open(self.state, encoding="utf-8") as fh:
            return json.load(fh)

    def portfolio(self):
        with open(self.pf, encoding="utf-8") as fh:
            return json.load(fh)

    def buy_and_fill(self):
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        return run(self.args("fill", "--index", "1", "--price", "1149.00", "--portfolio", self.pf))

    def test_nothing_is_ready_before_the_risk_check(self):
        code, text, _ = run(self.args("show"))
        self.assertEqual(code, 1)
        self.assertIn("NOT READY", text)
        self.assertNotIn("Reply \"yes\"", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("not ready", err)

    def test_the_full_paper_day_trade(self):
        self.assertEqual(self.run_risk(), 0)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 0)
        self.assertIn("ORDER 1 of 1, PAPER (nothing is sent to any broker)", text)
        for part in INFY_PLAIN.split(" / "):
            self.assertIn("  " + part + "\n", text)
        self.assertIn("READY: trader-risk PASS", text)
        self.assertIn('"product": "MIS"', text)
        self.assertIn('"stop_loss": 1140.9', text)
        for note in ('"plan"', '"why"', '"max_loss"', '"source"'):
            self.assertNotIn(note, text.split("The paper order, exactly:")[1])
        self.assertNotIn("$", text)

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "sure"))
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", text)
        self.assertFalse(os.path.exists(self.state))

        code, text, _ = run(self.args("approve", "--index", "1", "--reply", "Yes, buy it"))
        self.assertEqual(code, 0)
        self.assertIn('word for word: "Yes, buy it"', text)
        self.assertIn("Nothing was sent to any broker", text)
        self.assertIn("cm_get_stock_quote", text)
        code, _, err = run(self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 1)
        self.assertIn("placed on paper", err)
        code, _, err = run(self.args("fill", "--index", "1", "--portfolio", self.pf))
        self.assertEqual(code, 1)
        self.assertIn("pass --price P", err)

        code, text, _ = run(self.args("fill", "--index", "1", "--price", "1149.00", "--portfolio", self.pf))
        self.assertEqual(code, 0)
        self.assertIn("Paper cash now ₹39,103", text)
        self.assertIn("ticket.py exit --symbol INFY --at stop|target", text)
        pf = self.portfolio()
        self.assertEqual(pf["cash"], 39103.0)
        self.assertEqual(pf["positions"], [{"symbol": "INFY", "shares": 53, "lots": [
            {"id": "INFY-1", "date": TODAY, "shares": 53, "product": "MIS", "price": 1149.0, "cost": 60897.0}]}])
        code, _, err = run(self.args("fill", "--index", "1", "--price", "1149.00", "--portfolio", self.pf))
        self.assertIn("already filled", err)
        self.assertIn("filled at 1149.00", run(self.args("show", "--index", "1"))[1])

        # the 09:45 bar trades down to 1140.10: the stop is hit
        code, text, _ = run(["exit", "--symbol", "INFY", "--at", "stop", "--portfolio", self.pf, "--config", self.cfg,
                             "--state", self.state, "--now", "2026-11-25 09:50"])
        self.assertEqual(code, 0)
        self.assertIn("Realized P&L: -₹429.30 gross (bought at 1149.00 on average), minus about ₹64.30 of "
                      "estimated charges = -₹493.60 net.", text)
        self.assertEqual(self.portfolio(), {"cash": 99506.4, "positions": []})
        st = self.state_doc()["orders"]
        self.assertEqual([r["status"] for r in st], ["placed", "filled", "filled"])
        plc, buy, sell = st
        self.assertEqual((plc["reply"], plc["kind"], plc["day_trade"], plc["max_loss"], plc["est_charges"],
                          plc["paper"], plc["at"]),
                         ("Yes, buy it", "entry", True, 493.6, 64.3, True, "2026-11-25T09:40:00+05:30"))
        self.assertEqual((buy["side"], buy["qty"], buy["price"], buy["fingerprint"]),
                         ("BUY", 53, 1149.0, ticket.fingerprint(infy())))
        self.assertEqual((sell["reason"], sell["gross_pnl"], sell["charges"], sell["realized_pnl"]),
                         ("stop", -429.3, 64.3, -493.6))

        code, text, _ = run(["log", "--state", self.state, "--now", "2026-11-25 15:30"])
        self.assertIn('reply "Yes, buy it" max loss ₹493.60', text)
        self.assertIn("P&L -₹493.60 net (-₹429.30 gross, ₹64.30 charges)", text)
        self.assertIn("1 placed on paper today, ₹493.60 max loss at the stops, realized -₹493.60 net", text)

        # trader-risk now counts it: a second INFY buy today is a duplicate, and its max loss is used
        res = check.check([infy()], {"budget": 100000}, state=self.state_doc(), now=check.parse_now("2026-11-25 10:30"))
        self.assertIn("already placed today", " ".join(res["results"][0]["reasons"]))
        self.assertEqual((res["today"]["entries_placed"], res["today"]["loss_at_risk"],
                          res["today"]["realized_pnl"]), (1, 493.6, -493.6))

    def test_flatten_by_the_flat_by_time(self):
        self.buy_and_fill()
        late = "2026-11-25 15:10"
        code, text, _ = run(["flatten", "--symbol", "infy", "--orders", self.orders, "--portfolio", self.pf,
                             "--plan", PLAN_PATH, "--config", self.cfg, "--now", late])
        self.assertEqual(code, 0)
        self.assertIn("SELL 53 INFY on NSE, MIS, MARKET, good for today / flat by 15:10 IST", text)
        self.assertIn("replaced 1 earlier proposal", text)
        with open(self.orders, encoding="utf-8") as fh:
            doc = json.load(fh)
        self.assertEqual(ticket.paper_input(doc["orders"][0]),
                         {"symbol": "INFY", "exchange": "NSE", "side": "SELL", "qty": 53, "product": "MIS",
                          "order_type": "MARKET", "validity": "DAY", "flat_by": "15:10"})
        self.assertEqual(doc["orders"][0]["source"], "broker-flatten")
        self.assertEqual(self.run_risk(now="2026-11-25 15:12"), 0)    # after the 14:30 entry cutoff: an exit passes
        with open(self.risk, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["results"][0]["kind"], "exit")
        code, text, _ = run(self.args("show", now="2026-11-25 15:12"))
        self.assertEqual(code, 0)
        self.assertIn("READY", text)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes sell 53 INFY",
                                       now="2026-11-25 15:12"))[0], 0)
        # the 15:10 bar closed at 1128.50
        code, text, _ = run(self.args("fill", "--index", "1", "--price", "1128.50", "--portfolio", self.pf,
                                      now="2026-11-25 15:13"))
        self.assertEqual(code, 0)
        self.assertIn("= -₹1,150.38 net", text)
        self.assertEqual(self.portfolio(), {"cash": 98849.62, "positions": []})
        last = self.state_doc()["orders"][-1]
        self.assertEqual((last["reason"], last["gross_pnl"], last["charges"], last["kind"]),
                         ("flat", -1086.5, 63.88, "exit"))
        code, _, err = run(["flatten", "--symbol", "INFY", "--orders", self.orders, "--portfolio", self.pf,
                            "--now", late])
        self.assertEqual(code, 1)
        self.assertIn("nothing to flatten", err)

    def test_flatten_with_a_given_qty(self):
        code, text, _ = run(["flatten", "--symbol", "INFY", "--qty", "53", "--orders", self.orders,
                             "--portfolio", self.none, "--plan", self.none, "--config", self.cfg, "--now", NOW])
        self.assertEqual(code, 0)
        self.assertIn("flat by 15:10 IST", text)
        self.assertEqual(run(["flatten", "--symbol", "INFY", "--qty", "0", "--orders", self.orders])[0], 1)
        self.assertEqual(run(["flatten", "--symbol", "INFY", "--qty", "5.5", "--orders", self.orders])[0], 1)

    def test_exit_at_the_target(self):
        self.buy_and_fill()
        code, text, _ = run(["exit", "--symbol", "INFY", "--at", "target", "--portfolio", self.pf, "--config",
                             self.cfg, "--state", self.state, "--now", "2026-11-25 11:00"])
        self.assertEqual(code, 0)
        last = self.state_doc()["orders"][-1]
        self.assertEqual((last["price"], last["gross_pnl"], last["reason"]), (1165.2, 858.6, "target"))
        self.assertEqual(last["realized_pnl"], round(858.6 - last["charges"], 2))
        code, _, err = run(["exit", "--symbol", "INFY", "--at", "stop", "--portfolio", self.pf, "--state", self.state])
        self.assertIn("nothing to exit", err)

    def test_a_limit_order_fills_at_its_limit(self):
        with open(self.orders, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["orders"][0].update({"order_type": "LIMIT", "price": 1148.5})
        with open(self.orders, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        self.run_risk()
        run(self.args("approve", "--index", "1", "--reply", "yes"))
        code, _, err = run(self.args("fill", "--index", "1", "--price", "1149.00", "--portfolio", self.pf))
        self.assertIn("a BUY LIMIT 1148.50 cannot fill at 1149.00", err)
        code, text, _ = run(self.args("fill", "--index", "1", "--portfolio", self.pf))
        self.assertEqual(code, 0)
        self.assertIn("BUY 53 INFY at 1148.50", text)

    def test_an_edited_order_is_not_ready(self):
        self.run_risk()
        with open(self.orders, encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["orders"][0]["qty"] = 54
        with open(self.orders, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertEqual(code, 1)
        self.assertIn("was not in the last risk check", text)

    def test_yesterdays_check_does_not_count(self):
        self.run_risk(now="2026-11-24 09:40")
        code, text, _ = run(self.args("show", "--index", "1"))
        self.assertIn("not today", text)

    def test_blocked_orders_are_never_ready(self):
        self.assertEqual(self.run_risk(now="2026-11-25 09:25"), 1)
        code, text, _ = run(self.args("show", "--index", "1", now="2026-11-25 09:25"))
        self.assertIn("BLOCKED by trader-risk: window: no new entries before 09:30 IST", text)
        code, _, _ = run(self.args("approve", "--index", "1", "--reply", "yes", now="2026-11-25 09:25"))
        self.assertEqual(code, 1)

    def test_fill_needs_a_yes_and_decline_is_logged(self):
        self.run_risk()
        code, _, err = run(self.args("fill", "--index", "1", "--price", "1149", "--portfolio", self.pf))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)
        code, text, _ = run(self.args("decline", "--index", "1", "--reply", "no thanks"))
        self.assertEqual(code, 0)
        self.assertIn("Nothing was placed", text)
        self.assertIn("DONE: declined", run(self.args("show", "--index", "1"))[1])

    def test_a_cnc_portfolio_buy_on_paper(self):
        shutil.copy(WEIGHTS_PATH, self.orders)
        friday = "2026-11-27 10:00"
        self.assertEqual(self.run_risk(now=friday, prices=self.prices), 0)
        self.assertEqual(run(self.args("approve", "--index", "1", "--reply", "yes 20 RELIANCE", now=friday))[0], 0)
        code, text, _ = run(self.args("fill", "--index", "1", "--price", "1382.60", "--portfolio", self.pf,
                                      now=friday))
        self.assertEqual(code, 0)
        self.assertEqual(self.portfolio()["cash"], 72348.0)
        rec = self.state_doc()["orders"][0]
        self.assertEqual((rec["product"], rec["day_trade"], rec["source"], rec["max_loss"]),
                         ("CNC", False, "budget-weights", None))
        code, text, _ = run(["fill", "--symbol", "RELIANCE", "--side", "sell", "--qty", "20", "--price", "1400",
                             "--product", "CNC", "--date", "2026-12-01", "--portfolio", self.pf, "--config", self.cfg,
                             "--state", self.state])
        self.assertEqual(code, 0)
        self.assertIn("₹348 gross", text)
        self.assertIn("₹77.75 of estimated charges = ₹270.25 net", text)

    def test_fifo_lots_on_a_sell(self):
        pf = {"cash": 0, "positions": [{"symbol": "SBIN", "shares": 3, "lots": [
            {"id": "SBIN-2", "date": "2026-11-26", "shares": 1, "price": 1200.0, "cost": 1200.0},
            {"id": "SBIN-1", "date": "2026-06-01", "shares": 2, "price": 1000.0, "cost": 2000.0}]}]}
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "SBIN", "--side", "sell", "--qty", "3", "--price", "1150",
                             "--product", "CNC", "--date", "2026-11-27", "--portfolio", self.pf, "--config", self.cfg,
                             "--state", self.state])
        self.assertEqual(code, 0)
        last = self.state_doc()["orders"][-1]
        self.assertEqual((last["avg_buy"], last["gross_pnl"]), (1066.67, 250.0))
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        run(["fill", "--symbol", "SBIN", "--side", "sell", "--qty", "2", "--price", "1150", "--product", "CNC",
             "--date", "2026-11-27", "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        left = self.portfolio()["positions"][0]
        self.assertEqual((left["shares"], [l["id"] for l in left["lots"]]), (1, ["SBIN-2"]))   # oldest lot first
        self.assertEqual(self.state_doc()["orders"][-1]["gross_pnl"], 300.0)
        code, _, err = run(["fill", "--symbol", "SBIN", "--side", "sell", "--qty", "5", "--price", "1150",
                            "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(code, 1)
        self.assertIn("holds 1", err)
        code, _, err = run(["fill", "--symbol", "SBIN", "--side", "buy", "--qty", "1.5", "--price", "1150",
                            "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertIn("whole shares", err)
        self.assertNotIn("Traceback", err)

    def test_a_sell_relieves_lots_of_its_own_product_first(self):
        pf = {"cash": 0, "positions": [{"symbol": "INFY", "shares": 30, "lots": [
            {"id": "INFY-1", "date": "2026-06-01", "shares": 20, "product": "CNC", "price": 1000.0, "cost": 20000.0},
            {"id": "INFY-2", "date": "2026-11-25", "shares": 10, "product": "MIS", "price": 1149.0, "cost": 11490.0}]}]}
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "INFY", "--side", "sell", "--qty", "10", "--price", "1150",
                             "--product", "MIS", "--date", TODAY, "--portfolio", self.pf, "--config", self.cfg,
                             "--state", self.state])
        self.assertEqual(code, 0)
        self.assertNotIn("WARNING", text)
        last = self.state_doc()["orders"][-1]
        self.assertEqual(last["lots"], [{"id": "INFY-2", "date": TODAY, "shares": 10, "price": 1149.0,
                                         "product": "MIS"}])
        self.assertEqual(last["gross_pnl"], 10.0)
        left = self.portfolio()["positions"][0]
        self.assertEqual((left["shares"], [(l["id"], l["shares"]) for l in left["lots"]]), (20, [("INFY-1", 20)]))

    def test_a_sell_that_needs_other_lots_warns(self):
        pf = {"cash": 0, "positions": [{"symbol": "INFY", "shares": 30, "lots": [
            {"id": "INFY-1", "date": "2026-06-01", "shares": 20, "product": "CNC", "price": 1000.0, "cost": 20000.0},
            {"id": "INFY-2", "date": "2026-11-25", "shares": 10, "product": "MIS", "price": 1149.0, "cost": 11490.0}]}]}
        with open(self.pf, "w") as fh:
            json.dump(pf, fh)
        code, text, _ = run(["fill", "--symbol", "INFY", "--side", "sell", "--qty", "15", "--price", "1150",
                             "--product", "MIS", "--date", TODAY, "--portfolio", self.pf, "--config", self.cfg,
                             "--state", self.state])
        self.assertEqual(code, 0)
        self.assertIn("WARNING: only 10 of the 15 INFY shares sold were in MIS lots: 5 came from other lots", text)
        self.assertIn("Lots sold: INFY-2 10 at 1149.00 (MIS, 2026-11-25), INFY-1 5 at 1000.00 (CNC, 2026-06-01)", text)
        last = self.state_doc()["orders"][-1]
        self.assertEqual([(l["id"], l["shares"], l["product"]) for l in last["lots"]],
                         [("INFY-2", 10, "MIS"), ("INFY-1", 5, "CNC")])
        self.assertEqual(last["gross_pnl"], 760.0)
        self.assertIn("warning", last)
        # a CNC sell of the rest takes the CNC lot
        run(["fill", "--symbol", "INFY", "--side", "sell", "--qty", "15", "--price", "1150", "--product", "CNC",
             "--date", TODAY, "--portfolio", self.pf, "--config", self.cfg, "--state", self.state])
        self.assertEqual(self.state_doc()["orders"][-1]["lots"],
                         [{"id": "INFY-1", "date": "2026-06-01", "shares": 15, "price": 1000.0, "product": "CNC"}])
        self.assertEqual(self.portfolio()["positions"], [])


if __name__ == "__main__":
    unittest.main()
