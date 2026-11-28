import datetime
import gzip
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

alerts = load("trader-alerts", "alerts")

QDIR = os.path.join(FIX, "trader-alerts")
PLAN = os.path.join(QDIR, "plan-sbin.json")
DT = datetime.datetime
UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"

# NSE trading holidays 2026, circular NSE/FAOP/71777 dated December 12, 2025 (tests/fixtures/nse/hol2026.pdf)
NSE_2026 = ["2026-01-26", "2026-03-03", "2026-03-26", "2026-03-31", "2026-04-03", "2026-04-14", "2026-05-01",
            "2026-05-28", "2026-06-26", "2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24",
            "2026-12-25"]
CLOSE_TIME = "2026-11-27T09:59:10Z"     # every quote fixture: Friday's last trade, 15:29:10 IST


def ist(text):
    return alerts.parse_now(text)


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(argv)
    return code, out.getvalue(), err.getvalue()


def plan_rules():
    with open(PLAN) as fh:
        return alerts.rules_from_plan(json.load(fh))


class Calendar(unittest.TestCase):
    def setUp(self):
        alerts.EXTRA_HOLIDAYS.clear()
        alerts._warned.clear()

    def tearDown(self):
        alerts.EXTRA_HOLIDAYS.clear()

    def test_holidays_match_the_circular(self):
        self.assertEqual(sorted(alerts.NSE_HOLIDAYS), NSE_2026)
        self.assertEqual(alerts.KNOWN_HOLIDAY_YEARS, {2026})
        for d in alerts.NSE_HOLIDAYS:
            self.assertLess(datetime.date.fromisoformat(d).weekday(), 5, d)
        self.assertFalse(hasattr(alerts, "_nth_sunday"))

    def test_ist_has_no_daylight_saving(self):
        self.assertEqual(ist("2026-11-27 09:15"), DT(2026, 11, 27, 3, 45))
        self.assertEqual(ist("2026-06-01 09:15"), DT(2026, 6, 1, 3, 45))
        self.assertEqual(ist("2026-11-27T09:59:10Z"), DT(2026, 11, 27, 9, 59, 10))
        self.assertEqual(ist("2026-11-27T15:29:10+05:30"), DT(2026, 11, 27, 9, 59, 10))
        self.assertEqual(alerts.to_ist(DT(2026, 11, 27, 10, 0)), DT(2026, 11, 27, 15, 30))
        with self.assertRaises(alerts.AlertError):
            ist("tomorrow")

    def test_market_status(self):
        self.assertFalse(alerts.market_status(ist("2026-11-27 09:14"))["open"])
        self.assertEqual(alerts.market_status(ist("2026-11-27 09:14"))["next_open"], "2026-11-27 09:15")
        st = alerts.market_status(ist("2026-11-27 09:15"))
        self.assertEqual((st["open"], st["opens"], st["closes"], st["now_ist"]),
                         (True, "09:15", "15:30", "2026-11-27 09:15"))
        self.assertTrue(alerts.market_status(ist("2026-11-27 15:29"))["open"])
        after = alerts.market_status(ist("2026-11-27 15:30"))
        self.assertEqual((after["open"], after["reason"], after["next_open"]),
                         (False, "after the close", "2026-11-30 09:15"))
        sat = alerts.market_status(ist("2026-11-28 20:00"))
        self.assertEqual((sat["open"], sat["reason"], sat["next_open"]), (False, "weekend", "2026-11-30 09:15"))
        diwali = alerts.market_status(ist("2026-11-10 18:30"))   # no Muhurat session in this pack
        self.assertEqual((diwali["open"], diwali["reason"]), (False, "NSE holiday: Diwali-Balipratipada"))
        self.assertEqual(diwali["next_open"], "2026-11-11 09:15")
        guru = alerts.market_status(ist("2026-11-24 11:00"))
        self.assertIn("Guru Nanak", guru["reason"])
        self.assertEqual(guru["next_open"], "2026-11-25 09:15")
        xmas = alerts.market_status(ist("2026-12-24 16:00"))
        self.assertEqual(xmas["next_open"], "2026-12-28 09:15")
        self.assertTrue(alerts.market_status(ist("2026-01-26 10:00"))["calendar_known"])

    def test_an_unknown_year_warns_once(self):
        err = io.StringIO()
        with redirect_stderr(err):
            st = alerts.market_status(ist("2027-01-26 10:00"))
            alerts.market_status(ist("2027-01-27 10:00"))
        self.assertTrue(st["open"])                         # weekends only: 2027 is not loaded
        self.assertFalse(st["calendar_known"])
        self.assertEqual(err.getvalue(), "warning: NSE holiday list for 2027 is not loaded; "
                                         "add it to trader/config.json \"holidays\"\n")

    def test_config_holidays(self):
        d = tempfile.mkdtemp()
        try:
            cfg = os.path.join(d, "config.json")
            with open(cfg, "w") as fh:
                json.dump({"holidays": {"2027-01-26": "Republic Day"}}, fh)
            code, text, err = run(["clock", "--now", "2027-01-26 10:00", "--config", cfg])
            self.assertEqual(code, 1)
            self.assertIn("NSE closed, NSE holiday: Republic Day", text)
            self.assertIn("Next open: 2027-01-27 09:15 IST.", text)
            self.assertEqual(err, "")
            with open(cfg, "w") as fh:
                json.dump({"holidays": {"26/01/2027": "x"}}, fh)
            self.assertIn("not a YYYY-MM-DD", run(["clock", "--config", cfg])[2])
        finally:
            shutil.rmtree(d)


class Quotes(unittest.TestCase):
    def test_yahoo_fixtures(self):
        with open(os.path.join(QDIR, "yahoo-SBIN.json")) as fh:
            q = alerts.parse_yahoo(fh.read(), "SBIN")
        self.assertEqual((q["price"], q["prev_close"], q["open"], q["currency"]), (1123.9, 1136.65, 1133.0, "INR"))
        self.assertEqual((q["high"], q["low"], q["time"]), (1147.5, 1123.05, CLOSE_TIME))
        with open(os.path.join(QDIR, "yahoo-M&M.json")) as fh:
            q = alerts.parse_yahoo(fh.read(), "M&M")
        self.assertEqual((q["symbol"], q["price"], q["prev_close"]), ("M&M", 3450.0, 3487.5))

    def test_urls_and_user_agent(self):
        self.assertEqual(alerts.UA, UA)
        self.assertEqual(alerts.yahoo_url("m&m"),
                         "https://query2.finance.yahoo.com/v8/finance/chart/M%26M.NS?range=1d&interval=1d")
        self.assertEqual(alerts.yahoo_symbol("BAJAJ-AUTO"), "BAJAJ-AUTO.NS")
        self.assertIn("//query1.finance.yahoo.com/", alerts.yahoo_url("SBIN", alerts.YAHOO_HOSTS[1]))
        self.assertFalse(hasattr(alerts, "stooq_url"))

    def test_rupees(self):
        self.assertEqual(alerts.inr(1123.9), "₹1,123.90")
        self.assertEqual(alerts.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(alerts.inr(999), "₹999.00")
        self.assertEqual(alerts.inr(12345678.9), "₹1,23,45,678.90")

    def test_offline_quotes_and_errors(self):
        q, errors = alerts.get_quotes(["SBIN", "TCS", "ZZZZQ", "NOPE"], QDIR)
        self.assertEqual(sorted(q), ["SBIN", "TCS"])
        self.assertEqual(q["TCS"]["price"], 2572.5)
        self.assertEqual(len(errors), 2)
        self.assertIn("No data found", errors[0])

    def test_a_price_we_already_have(self):
        given = alerts.given_quotes(["sbin=1124.5"], ["SBIN=1136.65"], ist("2026-11-27 15:20"))
        self.assertEqual(given["SBIN"]["source"], "cm-market")
        self.assertEqual(given["SBIN"]["time"], "2026-11-27T09:50:00Z")
        q, errors = alerts.get_quotes(["SBIN", "TCS"], QDIR, given=given)
        self.assertEqual((q["SBIN"]["price"], q["SBIN"]["prev_close"], q["TCS"]["source"]), (1124.5, 1136.65, "yahoo"))
        with self.assertRaises(alerts.AlertError):
            alerts.given_quotes(["SBIN"], None, ist("2026-11-27 15:20"))

    def test_offline_gz(self):
        d = tempfile.mkdtemp()
        try:
            with open(os.path.join(QDIR, "yahoo-SBIN.json"), "rb") as src:
                with gzip.open(os.path.join(d, "yahoo-SBIN.json.gz"), "wb") as dst:
                    dst.write(src.read())
            q, errors = alerts.get_quotes(["SBIN"], d)
            self.assertEqual((q["SBIN"]["price"], errors), (1123.9, []))
        finally:
            shutil.rmtree(d)


class FakeNet(object):
    """Stands in for urllib: answers each request with the next status code."""

    def __init__(self, codes, body=None):
        self.codes, self.calls, self.sleeps = list(codes), [], []
        with open(os.path.join(QDIR, "yahoo-SBIN.json")) as fh:
            self.body = body or fh.read()

    def urlopen(self, req, timeout=None):
        self.calls.append((req.full_url.split("/")[2], req.get_header("User-agent"), req.full_url))
        code = self.codes.pop(0)
        if code != 200:
            fp = io.BytesIO(b'{"chart":{"result":null,"error":{"code":"Not Found",'
                            b'"description":"No data found, symbol may be delisted"}}}' if code == 404 else b"")
            raise urllib.error.HTTPError(req.full_url, code, "x", {}, fp)
        return io.BytesIO(self.body.encode("utf-8"))


class Network(unittest.TestCase):
    def setUp(self):
        self.saved = (alerts._urlopen, alerts._sleep)

    def tearDown(self):
        alerts._urlopen, alerts._sleep = self.saved

    def net(self, codes):
        f = FakeNet(codes)
        alerts._urlopen = f.urlopen
        alerts._sleep = f.sleeps.append
        return f

    def hosts(self, f):
        return [c[0].split(".")[0] for c in f.calls]

    def test_query2_first_with_the_contract_user_agent(self):
        f = self.net([200])
        q, errors = alerts.get_quotes(["SBIN"])
        self.assertEqual((q["SBIN"]["price"], errors), (1123.9, []))
        self.assertEqual(f.calls, [("query2.finance.yahoo.com", UA,
                                    "https://query2.finance.yahoo.com/v8/finance/chart/SBIN.NS?range=1d&interval=1d")])

    def test_one_retry_with_a_pause_on_429(self):
        f = self.net([429, 200])
        self.assertEqual(alerts.get_quotes(["SBIN"])[0]["SBIN"]["price"], 1123.9)
        self.assertEqual(self.hosts(f), ["query2", "query2"])
        self.assertEqual(f.sleeps, [alerts.BACKOFF])

    def test_falls_back_to_query1_on_429_and_5xx(self):
        f = self.net([429, 429, 200])
        self.assertIn("SBIN", alerts.get_quotes(["SBIN"])[0])
        self.assertEqual(self.hosts(f), ["query2", "query2", "query1"])
        f = self.net([503, 200])
        self.assertIn("SBIN", alerts.get_quotes(["SBIN"])[0])
        self.assertEqual(self.hosts(f), ["query2", "query1"])
        f = self.net([500, 502])
        q, errors = alerts.get_quotes(["SBIN"])
        self.assertEqual(q, {})
        self.assertIn("query1.finance.yahoo.com/v8/finance/chart/SBIN.NS answered HTTP 502", errors[0])

    def test_a_404_is_yahoos_answer_and_a_403_is_not_retried(self):
        f = self.net([404])
        q, errors = alerts.get_quotes(["NOPE"])
        self.assertIn("No data found", errors[0])
        self.assertEqual(self.hosts(f), ["query2"])
        f = self.net([403])
        q, errors = alerts.get_quotes(["SBIN"])
        self.assertIn("HTTP 403", errors[0])
        self.assertEqual(self.hosts(f), ["query2"])

    def test_connections_try_ipv4_first(self):
        import socket
        tried = []

        class FakeSock(object):
            def __init__(self, family, kind, proto):
                self.family = family

            def settimeout(self, t):
                pass

            def connect(self, addr):
                tried.append(addr[0])
                if self.family != socket.AF_INET:
                    raise OSError("no route")

            def close(self):
                pass
        v6 = (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2600::1", 443, 0, 0))
        v4 = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("23.199.67.139", 443))
        saved = (socket.getaddrinfo, socket.socket)
        socket.getaddrinfo, socket.socket = (lambda *a, **k: [v6, v4]), FakeSock
        try:
            alerts._connect_ipv4_first(("example.invalid", 443), 5)
        finally:
            socket.getaddrinfo, socket.socket = saved
        self.assertEqual(tried, ["23.199.67.139"])

    def test_a_pause_between_symbols_and_none_for_a_given_price(self):
        f = self.net([200, 200])
        alerts.get_quotes(["SBIN", "TCS"])
        self.assertEqual(f.sleeps, [alerts.PAUSE])
        f = self.net([200])
        given = alerts.given_quotes(["TCS=2572.5"], None, ist("2026-11-27 15:00"))
        q, _ = alerts.get_quotes(["TCS", "M&M"], given=given)
        self.assertEqual(len(f.calls), 1)                   # only M&M went to Yahoo
        self.assertIn("/M%26M.NS?", f.calls[0][2])


class Rules(unittest.TestCase):
    def setUp(self):
        self.q, _ = alerts.get_quotes(["SBIN", "TCS", "INFY", "M&M", "HDFCBANK"], QDIR)
        self.now = ist("2026-11-27 15:29")
        self.open = alerts.market_status(self.now)

    def at(self, text, rules, state=None, quotes=None):
        now = ist(text)
        return alerts.evaluate(rules, self.q if quotes is None else quotes, alerts.market_status(now),
                               state or {}, now)

    def test_a_target_rings_once(self):
        rules = [{"id": "tcs-2500", "symbol": "TCS", "type": "above", "price": 2500}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertEqual(len(rings), 1)
        self.assertIn("TCS is ₹2,572.50: at or above your alert level ₹2,500.00.", rings[0]["message"])
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])

    def test_stop_and_rearm(self):
        rules = [{"id": "hdfc-stop", "symbol": "HDFCBANK", "type": "stop", "price": 858, "rearm": True}]
        rings, st = alerts.evaluate(rules, self.q, self.open, {}, self.now)
        self.assertIn("HDFCBANK is ₹857.25: at or below your stop ₹858.00", rings[0]["message"])
        self.q["HDFCBANK"]["price"] = 860.0
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(rings, [])
        self.assertNotIn("hdfc-stop", st["rung"])
        self.q["HDFCBANK"]["price"] = 857.0
        rings, st = alerts.evaluate(rules, self.q, self.open, st, self.now)
        self.assertEqual(len(rings), 1)

    def test_pct_move_from_previous_close(self):
        big = [{"id": "tcs-3", "symbol": "TCS", "type": "pct_move", "pct": 3}]
        self.assertEqual(alerts.evaluate(big, self.q, self.open, {}, self.now)[0], [])
        down = [{"id": "tcs-2", "symbol": "TCS", "type": "pct_move", "pct": 2, "direction": "down"}]
        rings, st = alerts.evaluate(down, self.q, self.open, {}, self.now)
        self.assertEqual(rings[0]["message"], "TCS moved -2.57% to ₹2,572.50 (from ₹2,640.30).")
        self.assertEqual(alerts.evaluate(down, self.q, self.open, st, self.now)[0], [])
        up = [{"id": "tcs-up", "symbol": "TCS", "type": "pct_move", "pct": 2, "direction": "up"}]
        self.assertEqual(alerts.evaluate(up, self.q, self.open, {}, self.now)[0], [])
        infy = [{"id": "infy-2.5", "symbol": "INFY", "type": "pct_move", "pct": 2.5}]
        self.assertIn("INFY moved -2.68% to ₹1,151.30 (from ₹1,183.00)", self.at("2026-11-27 15:29", infy)[0][0]["message"])

    def test_opening_bell_once_per_trading_day(self):
        rules = [{"id": "bell", "type": "opening_bell"}]
        pre = ist("2026-11-27 09:05")                       # pre-open is not the bell
        self.assertEqual(alerts.evaluate(rules, {}, alerts.market_status(pre), {}, pre)[0], [])
        rings, st = self.at("2026-11-27 09:15", rules)
        self.assertEqual(rings[0]["message"], "Opening bell: NSE is open (2026-11-27 09:15 IST), the session runs to 15:30.")
        self.assertEqual(self.at("2026-11-27 11:00", rules, st)[0], [])
        self.assertEqual(self.at("2026-11-28 09:15", rules, st)[0], [])      # Saturday
        self.assertEqual(len(self.at("2026-11-30 09:16", rules, st)[0]), 1)

    def test_the_plan_gives_a_stop_a_target_and_flat_by(self):
        rules = plan_rules()
        self.assertEqual([(r["id"], r["type"]) for r in rules],
                         [("sbin-plan-stop", "stop"), ("sbin-plan-target", "target"), ("sbin-flat-by", "time")])
        self.assertEqual((rules[0]["price"], rules[1]["price"]), (1136.6, 1154.3))
        self.assertEqual((rules[2]["at"], rules[2]["label"]), ("15:10", "flat by close"))
        self.assertNotIn("before_close", rules[2])
        self.assertTrue(all(r["date"] == "2026-11-27" for r in rules))
        q = json.loads(json.dumps(self.q))
        q["SBIN"]["price"] = 1142.5                         # the 09:35 entry bar's close
        self.assertEqual(self.at("2026-11-27 09:40", rules, quotes=q)[0], [])
        rings, st = self.at("2026-11-27 15:29", rules[:2])  # Friday's last trade, 1123.90
        self.assertEqual([r["id"] for r in rings], ["sbin-plan-stop"])
        self.assertEqual(rings[0]["message"], "SBIN is ₹1,123.90: at or below your stop ₹1,136.60 "
                                              "(plan stop: opening-range midpoint).")
        q["SBIN"]["price"] = 1154.3
        self.assertEqual([r["id"] for r in self.at("2026-11-27 12:00", rules, st, q)[0]], ["sbin-plan-target"])
        self.assertEqual(alerts.rules_from_plan({"symbol": "SBIN", "stop": 1, "target": 2})[2]["at"], "15:10")

    def test_flat_by_rings_once_per_trading_day(self):
        rules = plan_rules()[2:]
        self.assertEqual(self.at("2026-11-27 15:09", rules)[0], [])
        rings, st = self.at("2026-11-27 15:10", rules)
        self.assertEqual(len(rings), 1)
        self.assertIn("Flat by close: it is 15:10 IST (set for 15:10), the market closes at 15:30.", rings[0]["message"])
        self.assertIn("trader-broker flatten --symbol SBIN", rings[0]["message"])
        self.assertEqual(self.at("2026-11-27 15:20", rules, st)[0], [])
        rings, st2 = self.at("2026-11-27 15:45", rules)
        self.assertIn("the market has closed", rings[0]["message"])
        self.assertEqual(st2["rung"]["sbin-flat-by"], "2026-11-27T10:15:00Z")
        self.assertEqual(self.at("2026-11-30 15:11", rules, st)[0], [])     # plan rules: their day only
        daily = [{"id": "t", "type": "time", "at": "15:10", "label": "check"}]
        self.assertEqual(self.at("2026-11-28 15:11", daily)[0], [])         # Saturday: no session
        self.assertEqual(self.at("2026-11-24 15:11", daily)[0], [])         # Guru Nanak Jayanti
        self.assertEqual(len(self.at("2026-11-25 15:11", daily)[0]), 1)

    def test_the_example_rules_are_valid(self):
        with open(os.path.join(ROOT, "trader-alerts", "alerts.example.json")) as fh:
            rules = json.load(fh)["rules"]
        for r in rules:
            alerts.validate(r)
        self.assertEqual([r for r in rules if r["id"].startswith("sbin-")], plan_rules())

    def test_bad_rules(self):
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "moon"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "above", "symbol": "SBIN"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.evaluate([{"id": "x", "type": "time", "at": "3pm"}], {}, self.open, {}, self.now)
        with self.assertRaises(alerts.AlertError):
            alerts.rules_from_plan({"symbol": "SBIN", "stop": 1136.6})


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.rules = os.path.join(self.d, "alerts.json")
        self.state = os.path.join(self.d, "state", "alerts.json")
        self.prices = os.path.join(self.d, "prices.json")
        self.cfg = os.path.join(self.d, "none.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def check(self, now, *extra):
        return run(["check", "--rules", self.rules, "--state", self.state, "--prices-out", self.prices,
                    "--offline", QDIR, "--now", now, "--config", self.cfg] + list(extra))

    def test_the_sbin_trade_from_the_plan(self):
        code, text, _ = run(["add", "--from-plan", "--plan", PLAN, "--rules", self.rules, "--state", self.state,
                             "--config", self.cfg])
        self.assertEqual(code, 0)
        self.assertIn("Added sbin-flat-by", text)
        self.assertEqual(run(["add", "--rules", self.rules, "--opening-bell"])[0], 0)

        code, text, _ = self.check("2026-11-27 09:40", "--price", "SBIN=1142.5")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = self.check("2026-11-27 09:45", "--price", "SBIN=1143.1", "--prev-close", "SBIN=1136.65")
        self.assertEqual(code, 1)
        self.assertIn("Nothing hit. 4 rule(s) watched today, SBIN ₹1,143.10.", text)
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual((doc["prices"], doc["source"]), ({"SBIN": 1143.1}, "cm-market"))
        self.assertEqual(doc["detail"]["SBIN"], {"prev_close": 1136.65, "time": "2026-11-27T04:15:00Z",
                                                 "source": "cm-market", "fetched": "2026-11-27T04:15:00Z"})

        code, text, _ = self.check("2026-11-27 15:10")
        self.assertEqual(code, 0)
        self.assertIn("NSE OPEN (2026-11-27 15:10 IST, regular session).", text)
        self.assertIn("ALERT SBIN is ₹1,123.90: at or below your stop ₹1,136.60", text)
        self.assertIn("ALERT Flat by close: it is 15:10 IST", text)
        self.assertIn("not an order", text)
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(doc["prices"], {"SBIN": 1123.9})
        self.assertEqual((doc["source"], doc["detail"]["SBIN"]["time"]), ("yahoo", CLOSE_TIME))
        self.assertEqual(self.check("2026-11-27 15:20")[0], 1)
        code, text, _ = self.check("2026-11-30 09:16")
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = self.check("2026-11-30 09:20")
        self.assertIn("Nothing hit. 1 rule(s) watched today.", text)

        # a new plan replaces the plan rules and re-arms them
        run(["add", "--from-plan", "--plan", PLAN, "--rules", self.rules, "--state", self.state, "--config", self.cfg])
        with open(self.rules) as fh:
            ids = [r["id"] for r in json.load(fh)["rules"]]
        self.assertEqual(sorted(ids), ["opening-bell", "sbin-flat-by", "sbin-plan-stop", "sbin-plan-target"])
        with open(self.state) as fh:
            self.assertNotIn("sbin-flat-by", json.load(fh)["rung"])

    def test_the_weekend(self):
        for args in (["--opening-bell"], ["--symbol", "TCS", "--above", "2600"], ["--symbol", "INFY", "--stop", "1100"]):
            self.assertEqual(run(["add", "--rules", self.rules] + args)[0], 0)
        code, _, err = run(["add", "--rules", self.rules, "--symbol", "TCS", "--above", "2600"])
        self.assertEqual(code, 1)
        self.assertIn("already exists", err)
        code, text, _ = self.check("2026-11-28 20:00")
        self.assertEqual(code, 1)
        self.assertIn("NSE closed (2026-11-28 20:00 IST, weekend).", text)
        self.assertIn("Nothing hit. 3 rule(s) watched today, TCS ₹2,572.50, INFY ₹1,151.30.", text)
        with open(self.prices) as fh:
            self.assertEqual(json.load(fh)["prices"], {"TCS": 2572.5, "INFY": 1151.3})
        code, text, _ = self.check("2026-11-30 09:15")
        self.assertEqual(code, 0)
        self.assertIn("ALERT Opening bell", text)
        code, text, _ = run(["list", "--rules", self.rules, "--state", self.state])
        self.assertIn("rang", text)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 0)
        self.assertEqual(run(["reset", "opening-bell", "--state", self.state])[0], 1)

    def test_add_time_and_target(self):
        code, text, _ = run(["add", "--rules", self.rules, "--at", "15:10", "--label", "flat by close",
                             "--symbol", "sbin"])
        self.assertEqual(code, 0)
        code, text, _ = run(["add", "--rules", self.rules, "--symbol", "M&M", "--target", "3500.5",
                             "--date", "2026-11-27"])
        self.assertEqual(code, 0)
        with open(self.rules) as fh:
            rules = json.load(fh)["rules"]
        self.assertEqual(rules[0], {"id": "time-1510", "type": "time", "at": "15:10", "label": "flat by close",
                                    "symbol": "SBIN"})
        self.assertEqual(rules[1], {"id": "m&m-target-3500.5", "symbol": "M&M", "type": "target",
                                    "price": 3500.5, "date": "2026-11-27"})
        self.assertEqual(run(["add", "--rules", self.rules, "--at", "3pm"])[0], 1)
        code, _, err = run(["add", "--rules", self.rules, "--from-plan", "--plan", os.path.join(self.d, "none")])
        self.assertEqual(code, 1)
        self.assertIn("no plan", err)

    def test_quote_write_merges(self):
        code, text, _ = run(["quote", "SBIN", "M&M", "--offline", QDIR, "--write", self.prices,
                             "--now", "2026-11-28T10:00", "--config", self.cfg])
        self.assertEqual(code, 0)
        self.assertIn("SBIN       ₹1,123.90 (-1.12% vs prev close ₹1,136.65)  2026-11-27T09:59:10Z  [yahoo]", text)
        self.assertIn("M&M        ₹3,450.00 (-1.08% vs prev close ₹3,487.50)", text)
        self.assertIn("delayed", text)
        self.assertNotIn("$", text)
        run(["quote", "TCS", "--offline", QDIR, "--write", self.prices, "--price", "INFY=1151.3",
             "--config", self.cfg])
        with open(self.prices) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(doc["prices"]), ["INFY", "M&M", "SBIN", "TCS"])
        self.assertEqual(doc["source"], "cm-market+yahoo")
        self.assertEqual(doc["detail"]["M&M"]["prev_close"], 3487.5)
        self.assertEqual(doc["detail"]["M&M"]["fetched"], "2026-11-28T04:30:00Z")
        self.assertEqual(sorted(doc), ["as_of", "detail", "note", "prices", "source"])

    def test_quote_holdings_from_portfolio_and_plan(self):
        pf = os.path.join(self.d, "portfolio.json")
        with open(pf, "w") as fh:
            json.dump({"cash": 0, "positions": [{"ticker": "TCS", "shares": 1}]}, fh)
        code, text, _ = run(["quote", "--holdings", "--portfolio", pf, "--plan", PLAN, "--offline", QDIR, "--json",
                             "--config", self.cfg])
        self.assertEqual(code, 0)
        self.assertEqual(sorted(json.loads(text)["quotes"]), ["SBIN", "TCS"])

    def test_clock_exit_codes(self):
        self.assertEqual(run(["clock", "--now", "2026-11-27 10:15", "--config", self.cfg])[0], 0)
        code, text, _ = run(["clock", "--now", "2026-12-25T10:00", "--config", self.cfg])
        self.assertEqual(code, 1)
        self.assertIn("NSE holiday: Christmas", text)
        self.assertIn("Next open: 2026-12-28 09:15 IST.", text)
        code, text, _ = run(["clock", "--now", "2026-11-28 20:00", "--config", self.cfg, "--json"])
        self.assertEqual(json.loads(text)["next_open"], "2026-11-30 09:15")

    def test_check_without_rules(self):
        code, _, err = run(["check", "--rules", self.rules, "--offline", QDIR, "--config", self.cfg])
        self.assertEqual(code, 1)
        self.assertIn("no rules", err)


if __name__ == "__main__":
    unittest.main()
