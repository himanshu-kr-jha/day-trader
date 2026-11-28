import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

check = load("trader-risk", "check")
ticket = load("trader-broker", "ticket")

CFG_PATH = os.path.join(ROOT, "trader-budget", "config.example.json")
INFY_PATH = os.path.join(FIX, "trader-risk", "orders-infy.json")
WEIGHTS_PATH = os.path.join(FIX, "trader-risk", "orders-weights.json")
NOW = "2026-11-25 09:40"
TODAY = "2026-11-25"
FRIDAY = "2026-11-27 10:00"
# closes on Friday 2026-11-27, from tests/fixtures/nse/*.NS-1d-1y.json
CLOSES = {"RELIANCE": 1382.6, "HDFCBANK": 857.25, "INFY": 1151.3, "TCS": 2572.5, "SBIN": 1123.9}
QUOTE_TIME = datetime.datetime(2026, 11, 25, 4, 11, 0)   # an INFY LTP of 1151.00 at 09:41 IST


def at(text):
    return check.parse_now(text)


def cfg(**over):
    with open(CFG_PATH) as fh:
        c = json.load(fh)
    c.update(over)
    return c


def infy(**over):
    with open(INFY_PATH, encoding="utf-8") as fh:
        o = json.load(fh)["orders"][0]
    o.update(over)
    return o


def day_trade(sym, qty, entry, stop, target):
    return {"symbol": sym, "exchange": "NSE", "side": "BUY", "qty": qty, "product": "MIS", "order_type": "MARKET",
            "stop_loss": stop, "target": target, "validity": "DAY", "flat_by": "15:10",
            "plan": {"entry": entry, "stop": stop, "target": target}}


def weights_orders():
    with open(WEIGHTS_PATH, encoding="utf-8") as fh:
        return json.load(fh)["orders"]


def cnc(sym, qty, side="BUY", **over):
    o = {"symbol": sym, "exchange": "NSE", "side": side, "qty": qty, "product": "CNC", "order_type": "MARKET",
         "validity": "DAY", "source": "rebalance"}
    o.update(over)
    return o


def placed(sym, side="BUY", day=TODAY, max_loss=493.6, kind=None, status="placed", **extra):
    r = {"symbol": sym, "side": side, "status": status, "date": day, "at": day + "T09:45:00+05:30"}
    if max_loss is not None:
        r["max_loss"] = max_loss
    if kind:
        r["kind"] = kind
    r.update(extra)
    return r


def verdicts(res):
    return [r["verdict"] for r in res["results"]]


def reasons(res, i=0):
    return " | ".join(res["results"][i]["reasons"])


def warnings(res, i=0):
    return " | ".join(res["results"][i]["warnings"])


def quiet(fn, *a, **kw):
    with redirect_stderr(io.StringIO()):
        return fn(*a, **kw)


class TheExample(unittest.TestCase):
    def test_the_infy_order_passes_every_check(self):
        res = check.check([infy()], cfg(), now=at(NOW))
        r = res["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertEqual((r["reasons"], r["warnings"]), ([], []))
        self.assertEqual((r["kind"], r["day_trade"], r["product"]), ("entry", True, "MIS"))
        self.assertEqual((r["entry_ref"], r["stop"], r["target"]), (1149.0, 1140.9, 1165.2))
        self.assertEqual((r["risk_per_share"], r["est_charges"], r["max_loss"], r["reward_risk"]),
                         (8.1, 64.3, 493.6, 2.0))
        self.assertEqual(r["value_inr"], 60897.0)
        self.assertEqual(res["cash_after"], 39103.0)
        self.assertEqual((res["date"], res["now_ist"]), (TODAY, NOW))
        self.assertIs(res["paper"], True)

    def test_54_shares_is_blocked_by_the_max_loss_with_charges(self):
        res = check.check([infy(qty=54)], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["BLOCK"])
        self.assertEqual(res["results"][0]["reasons"],
                         ["loss: 54 shares x 8.10 risk a share = ₹437.40 at the stop, plus about ₹65.52 of "
                          "charges = ₹502.92, over your ₹500 max loss per trade"])

    def test_fingerprint_is_shared_with_the_broker(self):
        o = infy()
        self.assertEqual(check.fingerprint(o), ticket.fingerprint(o))
        self.assertEqual(check.ORDER_FIELDS, ticket.ORDER_FIELDS)
        notes = dict(o, why="anything", plan={}, max_loss=1, est_charges=2, source="x")
        self.assertEqual(check.fingerprint(notes), check.fingerprint(o))
        self.assertNotEqual(check.fingerprint(dict(o, qty=54)), check.fingerprint(o))
        self.assertNotEqual(check.fingerprint(dict(o, stop_loss=1140.0)), check.fingerprint(o))

    def test_the_same_charges_as_the_budget(self):
        size = load("trader-budget", "size")
        for args in ((53, 1149.0, 1140.9), (7, 2572.5, 2550.0), (100, 857.25, 860.0)):
            self.assertEqual(check.round_trip_charges(*args, cfg=cfg()), size.round_trip_charges(*args, cfg=cfg()))
            self.assertEqual(check.round_trip_charges(*args, cfg=cfg(), product="CNC"),
                             ticket.round_trip_charges(*args, cfg=cfg(), product="CNC"))

    def test_cli(self):
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "state", "risk.json")
            none = os.path.join(d, "none")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(["--orders", INFY_PATH, "--config", CFG_PATH, "--portfolio", none,
                                   "--prices", none, "--state", none, "--now", NOW, "--out", out])
            text = buf.getvalue()
            self.assertEqual(code, 0)
            self.assertIn("PASS  #1 BUY INFY 53 shares, MIS, entry", text)
            self.assertIn("entry 1149.00 (the plan's entry), stop 1140.90, target 1165.20: risk 8.10 a share", text)
            self.assertIn("max loss ₹493.60 incl. about ₹64.30 charges (limit ₹500), reward:risk 2.00 "
                          "(min 1)", text)
            self.assertIn("today before this: 0 of 3 trades, ₹0 of ₹1,500 daily loss", text)
            self.assertIn("1 passed, 0 blocked at 2026-11-25 09:40 IST. Cash after the passed orders: ₹39,103 "
                          "(paper account).", text)
            self.assertIn("not financial advice", text)
            self.assertNotIn("$", text)
            with open(out, encoding="utf-8") as fh:
                rec = json.load(fh)
            self.assertEqual(rec["date"], TODAY)
            self.assertEqual(rec["results"][0]["kind"], "entry")
            self.assertEqual(rec["results"][0]["fingerprint"], check.fingerprint(infy()))


class DayTradeChecks(unittest.TestCase):
    def one(self, order, now=NOW, **over):
        return check.check([order], cfg(**over), now=at(now))

    def test_a_stop_is_required(self):
        o = infy()
        for k in ("stop_loss", "target", "plan"):
            o.pop(k)
        o["plan"] = {"entry": 1149.0}
        res = self.one(o)
        self.assertIn("stop: no stop", reasons(res))
        res = self.one(o, require_stop=False, min_reward_risk=0)
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("no stop", warnings(res))

    def test_an_mis_order_is_a_day_trade_even_bare(self):
        bare = {"symbol": "INFY", "side": "BUY", "qty": 5, "product": "MIS", "order_type": "MARKET"}
        res = check.check([bare], cfg(), prices={"INFY": 1149.0}, now=at(NOW))
        self.assertIn("stop: no stop", reasons(res))

    def test_a_plan_stop_counts_but_warns(self):
        o = infy()
        for k in ("stop_loss", "target"):
            o.pop(k)
        res = self.one(o)
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("in the plan only", warnings(res))
        self.assertEqual(res["results"][0]["max_loss"], 493.6)

    def test_stop_and_target_on_the_right_side(self):
        self.assertIn("must be below the entry 1149.00", reasons(self.one(infy(stop_loss=1150.0))))
        res = self.one(infy(target=1149.0))
        self.assertIn("target: the target 1149.00 must be above the entry 1149.00", reasons(res))

    def test_reward_risk(self):
        res = self.one(infy(target=1157.0))
        self.assertIn("reward:risk: 0.99", reasons(res))
        self.assertEqual(verdicts(self.one(infy(target=1157.0), min_reward_risk=0.5)), ["PASS"])

    def test_a_fresh_higher_price_is_the_entry(self):
        res = check.check([infy()], cfg(), prices={"INFY": 1151.0}, now=at("2026-11-25 09:45"),
                          price_times={"INFY": QUOTE_TIME})
        r = res["results"][0]
        self.assertEqual((r["entry_ref"], r["entry_ref_from"], r["risk_per_share"]), (1151.0, "price", 10.1))
        self.assertIn("loss: 53 shares x 10.10 risk a share = ₹535.30 at the stop, plus about ₹64.35 of charges = ₹599.65",
                      reasons(res))

    def test_a_stale_or_future_price_is_not_used(self):
        for now in ("2026-11-25 10:30", "2026-11-25 09:30"):
            res = check.check([infy()], cfg(), prices={"INFY": 1151.0}, now=at(now), price_times={"INFY": QUOTE_TIME})
            self.assertEqual(verdicts(res), ["PASS"], now)
            self.assertEqual(res["results"][0]["entry_ref"], 1149.0)
            self.assertIn("older than 15 minutes", warnings(res))

    def test_a_lower_price_does_not_shrink_the_risk(self):
        res = check.check([infy()], cfg(), prices={"INFY": 1140.0}, now=at(NOW))
        self.assertEqual(res["results"][0]["entry_ref"], 1149.0)

    def test_a_limit_order_uses_its_limit_price(self):
        o = infy(order_type="LIMIT", price=1148.5)
        res = check.check([o], cfg(), prices={"INFY": 1151.0}, now=at(NOW))
        r = res["results"][0]
        self.assertEqual((r["entry_ref"], r["est_charges"], r["max_loss"], r["verdict"]),
                         (1148.5, 64.29, 467.09, "PASS"))

    def test_daily_loss_and_trades_per_day(self):
        two = {"orders": [placed("TCS"), placed("SBIN")]}
        res = check.check([infy()], cfg(), state=two, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("today before this: 2 of 3 trades, ₹987.20 of ₹1,500 daily loss",
                      res["results"][0]["info"][-1])
        three = {"orders": [placed("TCS"), placed("SBIN"), placed("HDFCBANK")]}
        res = check.check([infy()], cfg(), state=three, now=at(NOW))
        why = reasons(res)
        self.assertIn("trades: 3 entries placed today", why)
        self.assertIn("daily loss: ₹1,480.80 already at risk today plus ₹493.60 for this one = "
                      "₹1,974.40, over your ₹1,500", why)
        yesterday = {"orders": [placed(s, day="2026-11-24") for s in ("TCS", "SBIN", "HDFCBANK")]}
        self.assertEqual(verdicts(check.check([infy()], cfg(), state=yesterday, now=at(NOW))), ["PASS"])

    def test_a_realized_loss_bigger_than_planned_counts(self):
        st = {"orders": [placed("TCS"), placed("TCS", side="SELL", status="filled", max_loss=None,
                                                realized_pnl=-1100.0, kind="exit")]}
        res = check.check([infy()], cfg(), state=st, now=at(NOW))
        self.assertIn("daily loss: ₹1,100 already at risk today", reasons(res))
        self.assertIn("a stop filled worse than planned", " ".join(res["warnings"]))
        self.assertEqual(res["today"]["realized_pnl"], -1100.0)

    def test_exits_declines_and_portfolio_orders_do_not_count_as_trades(self):
        st = {"orders": [placed("TCS"), placed("TCS", side="SELL", kind="exit", max_loss=None),
                         placed("SBIN", status="declined"), placed("RELIANCE", max_loss=None, kind="entry",
                                                                   day_trade=False)]}
        res = check.check([infy()], cfg(), state=st, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertEqual((res["today"]["entries_placed"], res["today"]["orders_placed"]), (1, 3))

    def test_the_batch_counts_toward_the_daily_limits(self):
        orders = [day_trade(s, 4, 500.0, 400.0, 700.0) for s in ("TCS", "SBIN", "HDFCBANK", "RELIANCE")]
        res = check.check(orders, cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS", "PASS", "BLOCK"])
        self.assertEqual(res["results"][0]["max_loss"], 401.86)
        why = reasons(res, 3)
        self.assertIn("trades: 0 entries placed today plus 3 passed earlier", why)
        self.assertIn("daily loss: ₹1,205.58 already at risk today plus ₹401.86 for this one = ₹1,607.44", why)

    def test_entry_window_ist(self):
        cases = [("2026-11-25 09:29", "no new entries before 09:30 IST (it is 09:29)"),
                 ("2026-11-25 14:31", "no new entries after 14:30 IST (it is 14:31)"),
                 ("2026-11-25 09:00", "the market is closed (Wed 2026-11-25 09:00 IST; the session is 09:15 to 15:30)"),
                 ("2026-11-25 15:30", "the market is closed"),
                 ("2026-11-28 10:00", "the market is closed today (weekend"),
                 ("2026-11-24 10:00", "the market is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev"),
                 ("2026-11-10 18:00", "the market is closed today (NSE holiday: Diwali-Balipratipada"),
                 ("2026-11-25T03:55:00Z", "no new entries before 09:30 IST (it is 09:25)")]
        for now, want in cases:
            res = self.one(infy(), now=now)
            self.assertIn("window: " + want, reasons(res), now)
        for now in ("2026-11-25 09:30", "2026-11-25 14:30", "2026-11-25T09:00:00Z"):
            self.assertEqual(verdicts(self.one(infy(), now=now)), ["PASS"], now)
        res = self.one(infy(), now=NOW, holidays={"2026-11-25": "a holiday NSE announced late"})
        self.assertIn("NSE holiday: a holiday NSE announced late", reasons(res))
        res = self.one(infy(), now="2026-11-28 10:00", no_entries_before=None, no_entries_after=None)
        self.assertEqual(verdicts(res), ["PASS"])
        with self.assertRaises(check.RiskError):
            self.one(infy(), no_entries_before="9.30am")

    def test_a_year_without_a_holiday_list_warns(self):
        err = io.StringIO()
        check._WARNED_YEARS.discard(2027)
        with redirect_stderr(err):
            res = self.one(infy(), now="2027-01-04 10:00")
            self.one(infy(), now="2027-01-05 10:00")
        self.assertEqual(err.getvalue().count("warning: NSE holiday list for 2027 is not loaded"), 1)
        self.assertIn('add it to trader/config.json "holidays"', err.getvalue())
        self.assertEqual(verdicts(res), ["PASS"])          # weekends only, so a Monday is open
        self.assertIn("2027 is not loaded", " ".join(res["warnings"]))
        res = self.one(infy(), now="2027-01-26 10:00", holidays={"2027-01-26": "Republic Day"})
        self.assertIn("NSE holiday: Republic Day", reasons(res))
        self.assertNotIn("not loaded", " ".join(res["warnings"]))

    def test_the_window_uses_ist_not_the_machine(self):
        self.assertEqual(check.to_ist(at("2026-11-25 09:40")), datetime.datetime(2026, 11, 25, 9, 40))
        self.assertEqual(at("2026-11-25 09:40"), datetime.datetime(2026, 11, 25, 4, 10))
        self.assertEqual(at("2026-06-01 09:40"), datetime.datetime(2026, 6, 1, 4, 10))   # no daylight saving

    def test_a_short_entry_when_allowed(self):
        short = {"symbol": "INFY", "exchange": "NSE", "side": "SELL", "qty": 53, "product": "MIS",
                 "order_type": "MARKET", "stop_loss": 1157.1, "target": 1132.9, "validity": "DAY",
                 "plan": {"entry": 1149.0}}
        res = self.one(short)
        self.assertIn("short: selling more INFY than you hold", reasons(res))
        res = self.one(short, allow_short=True)
        r = res["results"][0]
        self.assertEqual((r["verdict"], r["kind"], r["max_loss"], r["reward_risk"]), ("PASS", "entry", 494.06, 1.99))
        res = self.one(dict(short, stop_loss=1140.0), allow_short=True)
        self.assertIn("must be above the entry 1149.00 for a SELL", reasons(res))

    def test_format(self):
        self.assertIn("whole number of shares", reasons(self.one(infy(qty="8.5"))))
        self.assertIn("whole number of shares", reasons(self.one(infy(qty=0))))
        self.assertIn("no qty", reasons(self.one(infy(qty=None))))
        self.assertIn("not a rupee amount", reasons(self.one(dict(infy(), notional=60000))))
        self.assertIn("unknown validity 'GTC'", reasons(self.one(infy(validity="GTC"))))
        self.assertEqual(verdicts(self.one(infy(validity="IOC"))), ["PASS"])
        self.assertIn("a LIMIT order needs a price", reasons(self.one(infy(order_type="LIMIT"))))
        self.assertIn("an SL-M order needs a trigger_price", reasons(self.one(infy(order_type="SL-M"))))
        self.assertIn("unknown order_type", reasons(self.one(infy(order_type="bracket"))))
        self.assertIn("stop_loss 1140.93 is not on the NSE tick (0.10 for INFY)",
                      reasons(self.one(infy(stop_loss=1140.93))))
        self.assertEqual(verdicts(self.one(infy(stop_loss=1140.93), tick_size={"INFY": 0.01})), ["PASS"])
        self.assertIn("side must be BUY or SELL", reasons(self.one(infy(side="HOLD"))))
        self.assertEqual(verdicts(self.one(infy(side="buy"))), ["PASS"])

    def test_product_and_exchange(self):
        self.assertIn("product NRML is an F&O product", reasons(self.one(infy(product="NRML"))))
        self.assertIn("product MTF is margin trading", reasons(self.one(infy(product="MTF"))))
        self.assertIn("exchange BSE: this pack trades NSE cash equities only", reasons(self.one(infy(exchange="BSE"))))
        # a CNC order with a stop is checked in full, with the delivery charges (STT 0.1% both sides)
        res = self.one(infy(product="CNC"))
        self.assertEqual(res["results"][0]["reasons"],
                         ["loss: 53 shares x 8.10 risk a share = ₹429.30 at the stop, plus about ₹150.83 of "
                          "charges = ₹580.13, over your ₹500 max loss per trade"])


class PercentLimits(unittest.TestCase):
    """A ₹1,000 paper account risking 2 % a trade, 6 % a day: three ₹20 trades fit, a fourth does not."""
    CFG = dict(budget=1000, cash_buffer_pct=5, max_position_pct=100, max_order_inr=None, min_order_inr=100,
               max_loss_per_trade_pct=2, max_daily_loss_pct=6, max_loss_per_trade_inr=None,
               max_daily_loss_inr=None, max_trades_per_day=3)

    def test_the_cap_is_two_percent_of_the_account(self):
        self.assertEqual(check.loss_caps(self.CFG, 1000.0), (20.0, 60.0))
        ok = day_trade("HDFCBANK", 1, 865.8, 861.2, 870.4)
        res = check.check([ok], cfg(**self.CFG), now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("(limit ₹20)", " | ".join(res["results"][0]["info"]))
        # a stop ₹25 away on one share is over the ₹20 a trade
        far = day_trade("HDFCBANK", 1, 865.8, 840.8, 890.8)
        self.assertIn("over your ₹20 max loss per trade", reasons(check.check([far], cfg(**self.CFG), now=at(FRIDAY))))

    def test_it_grows_with_the_paper_account(self):
        pf = {"cash": 1500.0, "positions": []}
        res = check.check([day_trade("HDFCBANK", 1, 865.8, 840.8, 890.8)], cfg(**self.CFG), portfolio=pf,
                          now=at(FRIDAY))
        # the same ₹25 stop that a ₹1,000 account blocks fits the ₹30 cap of a ₹1,500 one
        self.assertEqual(verdicts(res), ["PASS"])
        self.assertIn("(limit ₹30)", " | ".join(res["results"][0]["info"]))

    def test_the_daily_limit_is_six_percent(self):
        state = {"orders": [placed("SBIN", max_loss=20.0, day="2026-11-27"),
                            placed("ITC", max_loss=20.0, day="2026-11-27")]}
        o = day_trade("HDFCBANK", 1, 865.8, 849.8, 881.8)   # ₹16 risk plus charges, about ₹16.9
        res = check.check([o], cfg(**self.CFG), state=state, now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["PASS"])
        o = day_trade("HDFCBANK", 1, 865.8, 845.8, 885.8)   # ₹20 risk plus charges: ₹60.9 for the day
        self.assertIn("over your ₹60 daily loss limit",
                      reasons(check.check([o], cfg(**self.CFG), state=state, now=at(FRIDAY))))


class Exits(unittest.TestCase):
    PF = {"cash": 39103.0, "positions": [{"symbol": "INFY", "shares": 53,
                                          "lots": [{"date": TODAY, "shares": 53, "price": 1149.0, "cost": 60897.0}]}]}
    SELL = {"symbol": "INFY", "exchange": "NSE", "side": "SELL", "qty": 53, "product": "MIS", "order_type": "MARKET",
            "validity": "DAY", "flat_by": "15:10"}

    def test_getting_out_is_never_blocked_by_the_day_limits(self):
        full = {"orders": [placed("INFY"), placed("TCS"), placed("SBIN")] +
                          [placed("T%d" % i, max_loss=1) for i in range(6)] +
                          [placed("INFY", side="SELL", kind="exit", max_loss=None)]}
        c = cfg(blocked=["INFY"], max_order_inr=1000, max_daily_loss_inr=50)
        res = check.check([self.SELL], c, portfolio=self.PF, state=full, now=at("2026-11-25 15:12"))
        r = res["results"][0]
        self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"), r["reasons"])
        why = warnings(res)
        for word in ("blocked:", "duplicate:", "daily limit:"):
            self.assertIn("exit, not blocked: " + word, why)
        res = quiet(check.check, [self.SELL], cfg(), portfolio=self.PF, now=at("2026-11-28 12:00"))
        self.assertEqual(verdicts(res), ["PASS"])

    def test_a_partial_exit_and_the_rest(self):
        half = dict(self.SELL, qty=26)
        res = check.check([half, half], cfg(), portfolio=self.PF, prices={"INFY": 1150.0}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS"])
        self.assertIn("exit, not blocked: duplicate", warnings(res, 1))
        res = check.check([half, half, half], cfg(), portfolio=self.PF, prices={"INFY": 1150.0}, now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS", "BLOCK"])
        self.assertIn("short:", reasons(res, 2))

    def test_format_asset_and_short_still_apply_to_a_sell(self):
        res = check.check([dict(self.SELL, order_type="LIMIT")], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertIn("needs a price", reasons(res))
        res = check.check([dict(self.SELL, qty=54)], cfg(), portfolio=self.PF, now=at(NOW))
        self.assertIn("short: selling more INFY than you hold (53 shares)", reasons(res))
        res = check.check([self.SELL], cfg(), now=at(NOW))
        self.assertIn("record the paper fill first", reasons(res))

    def test_buy_then_sell_in_one_batch(self):
        res = check.check([infy(), self.SELL], cfg(), now=at(NOW))
        self.assertEqual(verdicts(res), ["PASS", "PASS"])
        self.assertEqual(res["results"][1]["kind"], "exit")


class PortfolioOrders(unittest.TestCase):
    """CNC portfolio orders (budget weights, rebalance, tax harvest): the long-term basics, no day-trade checks."""
    PF = {"cash": 5000.0, "positions": [{"symbol": "SBIN", "shares": 8, "lots": [
        {"date": "2026-11-27", "shares": 8, "price": 1123.9, "cost": 8991.2}]}]}

    def one(self, order, **over):
        return check.check([order], cfg(**over), prices=CLOSES, now=at(FRIDAY))["results"][0]

    def test_the_five_buys_pass_on_a_fresh_paper_account(self):
        res = check.check(weights_orders(), cfg(), prices=CLOSES, now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["PASS"] * 5)
        self.assertEqual(res["cash_after"], 10079.05)
        r = res["results"][0]
        self.assertEqual((r["value_inr"], r["day_trade"], r["max_loss"]), (27652.0, False, None))
        self.assertIn("portfolio order (CNC, no stop or target, from budget-weights)", r["info"][0])
        self.assertEqual(res["today"]["entries_placed"], 0)

    def test_they_do_not_use_the_day_trade_limits(self):
        res = quiet(check.check, weights_orders(), cfg(max_trades_per_day=1), prices=CLOSES,
                    now=at("2026-11-28 11:00"))
        self.assertEqual(verdicts(res), ["PASS"] * 5)
        self.assertIn("the market is closed today (weekend", warnings(res))

    def test_a_sixth_buy_is_blocked(self):
        res = check.check(weights_orders() + [cnc("RELIANCE", 10)], cfg(), prices=CLOSES, now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["PASS"] * 5 + ["BLOCK"])
        why = reasons(res, 5)
        self.assertIn("cash: needs ₹13,826 but only ₹10,079.05 cash; that would be margin", why)
        self.assertIn("duplicate: a second BUY RELIANCE", why)

    def test_position_cap_after_the_fill(self):
        r = self.one(cnc("RELIANCE", 30), max_position_pct=40)
        self.assertIn("position: RELIANCE would be ₹41,478, 41.5% of the ₹1,00,000 account, over your "
                      "40% cap", " ".join(r["reasons"]))

    def test_max_and_min_order(self):
        self.assertIn("₹1,80,075 is over your ₹80,000 max order",
                      " ".join(self.one(cnc("TCS", 70), max_position_pct=100)["reasons"]))
        cheap = check.check([cnc("IDEA", 10)], cfg(), prices={"IDEA": 10.0}, now=at(FRIDAY))["results"][0]
        self.assertIn("₹100 is under your ₹500 minimum order", " ".join(cheap["reasons"]))

    def test_blocked_list(self):
        r = self.one(cnc("SBIN", 1), blocked=["sbin"])
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertIn("blocked list", r["reasons"][0])

    def test_options_futures_crypto(self):
        opt = cnc("RELIANCE26DEC1400CE", 500, order_type="LIMIT", price=12.5)
        r = check.check([opt], cfg(), now=at(FRIDAY))["results"][0]
        self.assertIn("option contract; options are off", " ".join(r["reasons"]))
        r = check.check([opt], cfg(allow_options=True), now=at(FRIDAY))["results"][0]
        self.assertEqual(r["verdict"], "PASS", r["reasons"])
        self.assertIn("options can lose", " ".join(r["warnings"]))
        weekly = check.check([cnc("NIFTY2612024000CE", 75, order_type="LIMIT", price=120.0)], cfg(),
                             now=at(FRIDAY))["results"][0]
        self.assertIn("option contract", " ".join(weekly["reasons"]))
        fut = check.check([cnc("NIFTY26DECFUT", 75, order_type="LIMIT", price=26000.0)], cfg(allow_options=True),
                          now=at(FRIDAY))["results"][0]
        self.assertIn("futures contract", " ".join(fut["reasons"]))
        crypto = check.check([cnc("BTC/INR", 1, order_type="LIMIT", price=5000000.0)], cfg(),
                             now=at(FRIDAY))["results"][0]
        self.assertIn("NSE cash equities only", " ".join(crypto["reasons"]))
        for sym in ("M&M", "BAJAJ-AUTO"):
            r = check.check([cnc(sym, 1, order_type="LIMIT", price=3000.0)], cfg(), now=at(FRIDAY))["results"][0]
            self.assertEqual(r["verdict"], "PASS", (sym, r["reasons"]))

    def test_a_tax_harvest_sell_cannot_exceed_the_holding(self):
        sell = cnc("SBIN", 10, side="SELL", source="tax-harvest")
        r = check.check([sell], cfg(), portfolio=self.PF, prices=CLOSES, now=at(FRIDAY))["results"][0]
        self.assertIn("short: selling more SBIN than you hold (8 shares)", " ".join(r["reasons"]))
        r = check.check([dict(sell, qty=8)], cfg(blocked=["SBIN"]), portfolio=self.PF, prices=CLOSES,
                        now=at("2026-11-27 15:20"))["results"][0]
        self.assertEqual((r["verdict"], r["kind"]), ("PASS", "exit"))

    def test_a_rebalance_sell_frees_cash_for_a_later_buy(self):
        orders = [cnc("SBIN", 8, side="SELL"), cnc("INFY", 10)]
        res = check.check(orders, cfg(max_position_pct=100), portfolio=self.PF, prices=CLOSES, now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["PASS", "PASS"])
        res = check.check([cnc("INFY", 10)], cfg(max_position_pct=100), portfolio=self.PF, prices=CLOSES,
                          now=at(FRIDAY))
        self.assertEqual(verdicts(res), ["BLOCK"])

    def test_daily_limit_and_already_placed_today(self):
        day = "2026-11-27"
        st = {"orders": [placed("T%d" % i, day=day, max_loss=None, day_trade=False) for i in range(10)]}
        res = check.check([cnc("SBIN", 1)], cfg(), prices=CLOSES, state=st, now=at(FRIDAY))
        self.assertIn("daily limit", reasons(res))
        sb = {"orders": [placed("SBIN", day=day, max_loss=None, day_trade=False)]}
        res = check.check([cnc("SBIN", 1)], cfg(), prices=CLOSES, state=sb, now=at(FRIDAY))
        self.assertIn("already placed today", reasons(res))
        declined = {"orders": [placed("SBIN", day=day, status="declined")]}
        self.assertEqual(verdicts(check.check([cnc("SBIN", 1)], cfg(), prices=CLOSES, state=declined,
                                              now=at(FRIDAY))), ["PASS"])

    def test_paper_false_still_paper(self):
        res = check.check([cnc("SBIN", 1)], cfg(paper=False), prices=CLOSES, now=at(FRIDAY))
        self.assertIn("this pack is paper only", res["warnings"][0])
        self.assertIs(res["paper"], True)


class Cli(unittest.TestCase):
    def base(self, d, pp):
        none = os.path.join(d, "none")
        return ["--orders", INFY_PATH, "--config", CFG_PATH, "--portfolio", none, "--prices", pp,
                "--state", none, "--no-write"]

    def test_prices_file_freshness(self):
        with tempfile.TemporaryDirectory() as d:
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump({"as_of": "2026-11-25T04:12:00Z", "prices": {"INFY": 1151.0},
                           "detail": {"INFY": {"time": "2026-11-25T04:11:00Z", "fetched": "2026-11-25T04:12:00Z"}}}, fh)
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(check.main(self.base(d, pp) + ["--now", "2026-11-25 09:45"]), 1)
            self.assertIn("53 shares x 10.10 risk a share = ₹535.30", buf.getvalue())
            with redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(self.base(d, pp) + ["--now", "2026-11-25 10:30"]), 0)

    def test_a_fresh_ltp_from_the_cm_market_mcp(self):
        with tempfile.TemporaryDirectory() as d:
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(self.base(d, os.path.join(d, "none")) + ["--now", NOW, "--price", "INFY=1151"])
            self.assertEqual(code, 1)
            self.assertIn("INFY last 1151.00 is above the plan's entry 1149.00", buf.getvalue())

    def test_portfolio_orders_from_a_file(self):
        with tempfile.TemporaryDirectory() as d:
            none = os.path.join(d, "none")
            pp = os.path.join(d, "prices.json")
            with open(pp, "w") as fh:
                json.dump({"prices": CLOSES}, fh)
            out = os.path.join(d, "state", "risk.json")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = check.main(["--orders", WEIGHTS_PATH, "--config", CFG_PATH, "--portfolio", none, "--prices",
                                   pp, "--state", none, "--now", FRIDAY, "--out", out])
            self.assertEqual(code, 0)
            self.assertIn("5 passed, 0 blocked", buf.getvalue())
            self.assertIn("PASS  #1 BUY RELIANCE 20 shares, CNC, entry", buf.getvalue())
            with open(out, encoding="utf-8") as fh:
                rec = json.load(fh)
            self.assertTrue(all(len(r["fingerprint"]) == 16 for r in rec["results"]))

    def test_errors_are_one_line(self):
        for argv, want in ((["--orders", "/nonexistent.json", "--no-write"], "no orders file"),
                           (["--orders", INFY_PATH, "--now", "noon", "--no-write"], "--now wants"),
                           (["--orders", INFY_PATH, "--today", "monday", "--no-write"], "--today wants"),
                           (["--orders", INFY_PATH, "--price", "INFY", "--no-write"], "--price wants")):
            err = io.StringIO()
            with redirect_stderr(err), redirect_stdout(io.StringIO()):
                self.assertEqual(check.main(argv), 1)
            self.assertIn(want, err.getvalue())
            self.assertNotIn("Traceback", err.getvalue())


if __name__ == "__main__":
    unittest.main()
