import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

news = load("trader-news", "news")
DIR = os.path.join(FIX, "trader-news")
NSE = os.path.join(FIX, "nse")
NOW = "2026-11-28T20:00:00+05:30"   # Saturday evening, after the day's filings
UTC = datetime.timezone.utc


def raw(name, folder=DIR):
    with open(os.path.join(folder, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


def names():
    return news.parse_equity(raw("EQUITY_L.csv", NSE))


def items_for(feed, watch):
    idx = news.name_index(names())
    out = []
    for r in news.parse_nse_rss(raw(feed + ".xml", NSE), feed):
        sym = news.resolve(r, watch, idx)
        if sym:
            out.append(news.nse_item(r, sym))
    return news.tag(out, watch)


class Feeds(unittest.TestCase):
    def test_online_announcements(self):
        raws = news.parse_nse_rss(raw("Online_announcements.xml", NSE), "Online_announcements")
        self.assertEqual(len(raws), 352)
        first = raws[0]
        self.assertEqual(first["company"], "Radiowalla Network Limited")
        self.assertEqual(first["subject"], "General Updates")
        self.assertEqual(first["prefix"], "RADIOWALLA")
        self.assertNotIn("SUBJECT", first["description"])
        # 19:51:23 IST is 14:21:23 UTC
        self.assertEqual(first["time"], datetime.datetime(2026, 11, 28, 14, 21, 23, tzinfo=UTC))

    def test_corporate_action_and_board_meetings(self):
        raws = news.parse_nse_rss(raw("Corporate_action.xml", NSE), "Corporate_action")
        techm = raws[0]
        self.assertEqual((techm["company"], techm["ex_date"]), ("Tech Mahindra Limited", "30-Nov-2026"))
        self.assertEqual(techm["fields"]["PURPOSE"], "BONUS 1:1")
        bm = news.parse_nse_rss(raw("Board_Meetings.xml", NSE), "Board_Meetings")
        self.assertEqual(bm[0]["fields"]["MEETING DATE"], "30-Nov-2026")

    def test_times(self):
        self.assertEqual(news.parse_time("28-Nov-2026 19:51:23").isoformat(), "2026-11-28T14:21:23+00:00")
        self.assertEqual(news.parse_time("28-NOV-2026 12:58").isoformat(), "2026-11-28T07:28:00+00:00")
        self.assertEqual(news.parse_time("Mon, 23 Nov 2026 00:51:18 +0000").hour, 0)
        self.assertEqual(news.parse_time("2026-11-28T09:15").isoformat(), "2026-11-28T03:45:00+00:00")
        self.assertIsNone(news.parse_time("soon"))
        self.assertEqual(news.to_ist(datetime.datetime(2026, 11, 28, 3, 45, tzinfo=UTC)).strftime("%H:%M"), "09:15")
        self.assertEqual(news.to_ist(datetime.datetime(2026, 6, 1, 3, 45)).strftime("%H:%M"), "09:15")  # no DST

    def test_symbols_and_rupees(self):
        self.assertEqual(news.yahoo_symbol("M&M"), "M%26M.NS")
        self.assertEqual(news.yahoo_symbol("bajaj-auto"), "BAJAJ-AUTO.NS")
        self.assertEqual(news.inr(1382.6), "₹1,382.60")
        self.assertEqual(news.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(news.inr(12345678), "₹1,23,45,678.00")

    def test_equity_list(self):
        n = names()
        self.assertEqual(len(n), 2636)
        self.assertEqual(n["M&M"], "Mahindra & Mahindra Limited")
        self.assertEqual(news.norm_name("Dr. Reddy's Laboratories Ltd."), news.norm_name("Dr Reddys Laboratories Limited"))


class Matching(unittest.TestCase):
    def test_name_match_beats_the_link_prefix(self):
        idx = news.name_index(names())
        raws = news.parse_nse_rss(raw("Online_announcements.xml", NSE), "Online_announcements")
        # Reliance Communications (RCOM) is not RELIANCE; the NAV items named "Reliance MF ..." are not either
        self.assertEqual([r for r in raws if news.resolve(r, {"RELIANCE": None}, idx)], [])
        # BPCL's filings carry the uploader id BPCL22, its name still matches
        bpcl = [r for r in raws if news.resolve(r, {"BPCL": None}, idx)]
        self.assertEqual(len(bpcl), 6)
        self.assertIn("BPCL22", {r["prefix"] for r in bpcl})
        # a prefix that is the symbol matches even for a name EQUITY_L spells differently
        r = dict(raws[0], company="Some Other Spelling Ltd", prefix="ONGC")
        self.assertEqual(news.resolve(r, {"ONGC": None}, idx), "ONGC")
        # but a prefix never steals another listed company's filing (Privi's SAST zip starts NSE_)
        r = dict(raws[0], company="Privi Speciality Chemicals Limited", prefix="ONGC")
        self.assertIsNone(news.resolve(r, {"ONGC": None}, idx))

    def test_tags_and_important(self):
        watch = {"ONGC": None, "CRAFTSMAN": None, "BRITANNIA": None, "KEC": None, "RECLTD": None}
        items = news.dedupe(items_for("Online_announcements", watch))
        by = {}
        for i in items:
            by.setdefault(i["ticker"], []).append(i)
        self.assertEqual({k: len(v) for k, v in by.items()},
                         {"ONGC": 2, "CRAFTSMAN": 3, "BRITANNIA": 2, "KEC": 2, "RECLTD": 2})
        acq = [i for i in by["CRAFTSMAN"] if i["title"].startswith("Acquisition")]
        self.assertEqual(len(acq), 1)                   # four XBRL copies, one item
        self.assertTrue(acq[0]["important"])
        self.assertEqual(acq[0]["tags"], ["deal"])
        kmp = [i for i in by["BRITANNIA"] if i["title"].startswith("Resignation")][0]
        self.assertEqual((kmp["tags"], kmp["important"]), (["people"], True))
        kec = [i for i in by["KEC"] if "1,407 crores" in i["summary"]][0]
        self.assertEqual((kec["tags"], kec["important"]), (["order win"], False))
        ongc = {i["title"]: i for i in by["ONGC"]}
        self.assertEqual(ongc["Outcome of Board Meeting"]["tags"], ["board meeting"])
        self.assertEqual(ongc["Action(s) initiated or orders passed"]["tags"], ["regulatory"])
        rec = [i for i in by["RECLTD"] if "to be incorporated" in i["title"]][0]
        self.assertEqual(rec["tags"], ["deal"])
        self.assertFalse(rec["important"])              # a new subsidiary, not a takeover

    def test_bonus_is_an_important_corporate_action(self):
        techm = items_for("Corporate_action", {"TECHM": None})
        self.assertEqual(len(techm), 1)
        self.assertEqual(techm[0]["title"], "BONUS 1:1, ex-date 30-Nov-2026, record date 30-Nov-2026")
        self.assertEqual((techm[0]["tags"], techm[0]["important"]), (["corporate action"], True))
        div = items_for("Corporate_action", {"FUSIONCX": None})[0]
        self.assertEqual(div["title"], "DIVIDEND - RE 0.75 PER SHARE, ex-date 27-Nov-2026, record date 27-Nov-2026")
        self.assertEqual((div["tags"], div["important"]), (["corporate action"], False))
        split = items_for("Corporate_action", {"SPAL": None})[0]
        self.assertTrue(split["important"])             # a split re-prices the stock on the ex-date

    def test_sast_is_insider(self):
        privi = news.dedupe(items_for("Sast_Regulation29", {"PRIVISCL": None}))
        self.assertEqual(len(privi), 1)
        self.assertEqual(privi[0]["tags"], ["insider"])
        self.assertIn("SBI Mutual Fund", privi[0]["summary"])

    def test_results_board_meeting_and_rules(self):
        def one(subject, desc="", feed="Online_announcements"):
            it = {"id": "x", "source": "NSE", "kind": "filing", "feed": feed, "ticker": "TCS",
                  "title": subject, "subject": subject, "summary": desc, "link": "", "time": None}
            return news.tag([it], {"TCS": None})[0]
        bm = one("Board meeting on 09-Jan-2027", "to consider and approve the Unaudited Financial results",
                 "Board_Meetings")
        self.assertEqual((bm["tags"], bm["important"]), (["earnings", "board meeting"], True))
        self.assertEqual(one("Credit Rating", "ICRA downgraded the rating to AA")["important"], True)
        self.assertEqual(one("Credit Rating- Revision", "")["important"], False)
        self.assertEqual(one("Corporate Insolvency Resolution Process")["tags"], ["risk"])
        self.assertTrue(one("Corporate Insolvency Resolution Process")["important"])
        self.assertEqual(one("Spurt in Volume")["tags"], ["price query"])
        self.assertEqual(one("Declaration of NAV")["tags"], [])


class ResultsAreNotVotes(unittest.TestCase):
    """Real NSE texts from 2026-11-28: postal-ballot voting results are not earnings."""

    def test_voting_results_are_not_earnings(self):
        import re
        r = re.compile(news.RESULTS_RE, re.I)
        for text in ("Swiggy Limited has submitted the Exchange a copy Srutinizers report of Postal Ballot. "
                     "Further, the company has informed the Exchange regarding voting results.",
                     "Piramal Finance Limited has submitted Postal Ballot results along with copy of "
                     "Scrutinizer's report", "Results of the e-voting at the AGM"):
            self.assertIsNone(r.search(text), text)
        for text in ("Outcome of Board Meeting - Financial Results for the quarter ended September 30, 2026",
                     "Board meeting to consider and approve the results", "Q2 earnings call"):
            self.assertIsNotNone(r.search(text), text)


class Check(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        none = os.path.join(self.tmp.name, "none.json")
        self.base = ["--offline", DIR, NSE, "--state", self.state, "--now", NOW,
                     "--portfolio", none, "--watchlist", none, "--plan", none]

    def tearDown(self):
        self.tmp.cleanup()

    def at(self, now):
        args = list(self.base)
        args[args.index("--now") + 1] = now
        return args

    def test_new_items_once_newest_first(self):
        code, out, err = run(["--tickers", "ONGC", "TECHM", "CRAFTSMAN", "RELIANCE", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        times = [i["time"] for i in data["items"]]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertEqual([(i["ticker"], i["important"]) for i in data["items"]],
                         [("ONGC", False), ("ONGC", False), ("CRAFTSMAN", True), ("CRAFTSMAN", False),
                          ("CRAFTSMAN", False), ("TECHM", True)])
        self.assertEqual(data["items"][-1]["time"], "2026-11-27T00:41:55+00:00")
        self.assertEqual([m["ticker"] for m in data["moves"]], ["RELIANCE"])
        self.assertEqual((data["moves"][0]["price"], data["moves"][0]["pct"]), (1382.6, -0.97))
        self.assertEqual(data["notes"], [])
        code, out, _ = run(["--tickers", "ONGC", "TECHM", "CRAFTSMAN", "RELIANCE"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)
        with open(self.state) as fh:
            st = json.load(fh)
        self.assertEqual(st["equity"]["names"]["ONGC"], "Oil & Natural Gas Corporation Limited")

    def test_text_output(self):
        code, out, err = run(["--tickers", "TECHM", "CRAFTSMAN", "RELIANCE", "--dry-run"] + self.base)
        self.assertEqual(code, 0, err)
        self.assertIn("! 2026-11-28 18:33 IST  CRAFTSMAN  NSE announcement     "
                      "Acquisition (including agreement to acquire)-XBRL", out)
        self.assertIn("! 2026-11-27 06:11 IST  TECHM      NSE corporate action BONUS 1:1, ex-date 30-Nov-2026", out)
        self.assertIn("RELIANCE   ₹1,382.60 -0.97% vs previous close ₹1,396.20 at 2026-11-27 15:29 IST", out)
        self.assertIn("Checked 2026-11-28 20:00 IST", out)
        self.assertIn("SEBI-registered adviser", out)
        self.assertNotIn(chr(0x2014), out)
        self.assertNotIn("$", out)
        self.assertFalse(os.path.exists(self.state))

    def test_window(self):
        code, out, _ = run(["--tickers", "TECHM", "--hours", "24", "--no-moves"] + self.base)
        self.assertEqual(code, 1)                       # the bonus notice is 38 hours old
        code, out, _ = run(["--tickers", "TECHM", "--all", "--hours", "48", "--no-moves",
                            ] + self.at("2026-11-27T06:00:00+05:30"))
        self.assertIn("Nothing new.", out)              # published at 06:11, after a pinned 06:00 clock

    def test_tickers_from_watchlist_and_plan(self):
        wl = os.path.join(self.tmp.name, "watchlist.json")
        with open(wl, "w") as fh:
            json.dump({"created_by": "trader-scanner", "hits": [{"symbol": "KEC", "setups": ["orb"]}]}, fh)
        plan = os.path.join(self.tmp.name, "plan.json")
        with open(plan, "w") as fh:
            json.dump({"created_by": "trader-exit", "symbol": "BRITANNIA"}, fh)
        self.assertEqual(sorted(news.watch_from_files("/nonexistent.json", wl, plan)), ["BRITANNIA", "KEC"])
        args = list(self.base)
        args[args.index("--watchlist") + 1] = wl
        args[args.index("--plan") + 1] = plan
        code, out, err = run(["--json", "--dry-run"] + args)
        self.assertEqual(code, 0, err)
        self.assertEqual({t for i in json.loads(out)["items"] for t in i["touches"]}, {"KEC", "BRITANNIA"})

    def test_unknown_symbol_and_feed(self):
        code, out, _ = run(["--tickers", "ZZZZQ", "--json", "--dry-run"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("ZZZZQ is not in NSE's EQUITY_L list (check the symbol)", json.loads(out)["notes"])
        code, _, err = run(["--tickers", "TCS", "--feeds", "8-K"] + self.base)
        self.assertEqual(code, 2)
        self.assertIn("unknown feed", err)

    def test_stale_insider_feed_is_said(self):
        code, out, _ = run(["--tickers", "TCS", "--feeds", "Insider_Trading", "--no-moves", "--dry-run"]
                           + self.base)
        self.assertIn("note: NSE Insider_Trading feed looks stale: newest item 2026-05-02", out)
        self.assertIn("best effort only", out)

    def test_yahoo_headlines_are_opt_in(self):
        code, out, _ = run(["--tickers", "TCS", "--json", "--dry-run", "--no-moves", "--hours", "168"] + self.base)
        self.assertEqual(json.loads(out)["items"], [])
        code, out, _ = run(["--tickers", "TCS", "--json", "--dry-run", "--no-moves", "--hours", "168",
                            "--headlines"] + self.base)
        items = json.loads(out)["items"]
        self.assertEqual(len(items), 2)          # a third is 8 days old
        self.assertEqual(items[1]["title"],
                         "CORPWATCH: India's IT giants turn captive tech centres into billion-dollar deals")
        self.assertEqual(items[1]["tags"], ["deal"])
        self.assertFalse(any(i["important"] for i in items))

    def test_no_tickers_is_an_error(self):
        code, _, err = run(self.base)
        self.assertEqual(code, 2)
        self.assertIn("no symbols", err)

    def test_moves(self):
        m = news.parse_chart(raw("chart-M&M.json"), "M&M")
        self.assertEqual((m["price"], m["prev_close"], m["pct"], m["currency"]), (3450.0, 3487.5, -1.08, "INR"))
        self.assertEqual(news.to_ist(m["time"]).strftime("%Y-%m-%d %H:%M"), "2026-11-27 15:29")
        moves = news.collect_moves(news.Fetcher(offline=[DIR]), {"INFY": None, "SBIN": None, "HDFCBANK": None})
        self.assertEqual([(x["ticker"], x["pct"]) for x in moves],
                         [("HDFCBANK", -0.55), ("INFY", -2.68), ("SBIN", -1.12)])
        self.assertNotIn("MOVING", news.render_moves(moves)[1])
        self.assertIn("MOVING", news.render_moves(moves, move_pct=2.5)[1])
        same_day = news.render_moves(moves[:1], now=moves[0]["time"])[0]
        self.assertIn("at 15:29 IST", same_day)
        with self.assertRaises(news.NewsError):
            news.parse_chart(b'{"chart": {"result": null}}', "ZZZZQ")

    def test_nse_archives_get_a_plain_user_agent_and_one_retry(self):
        import urllib.error
        calls, sleeps = [], []

        def fake(req, timeout=None):
            calls.append((req.get_header("User-agent"), timeout))
            raise urllib.error.URLError("timed out")
        saved = (news._urlopen, news._sleep)
        news._urlopen, news._sleep = fake, sleeps.append
        try:
            with self.assertRaises(news.NewsError) as cm:
                news.Fetcher(pause=0).get(news.NSE_RSS % "Online_announcements", "x")
            self.assertIn("NSE archives did not answer (timed out, tried 2 times)", str(cm.exception))
            self.assertEqual(calls, [("day-trader-skill/2.0", 20)] * 2)
            self.assertEqual(sleeps, [news.RETRY_WAIT])
            del calls[:]
            with self.assertRaises(news.NewsError):
                news.Fetcher(pause=0).get(news.CHART % ("query2", "SBIN.NS"), "x", news.BROWSER_UA)
            self.assertEqual(len(calls), 1)               # Yahoo: no retry here, its own query1 fallback
            self.assertIn("day-trader-skill/2.0; +https://", calls[0][0])
        finally:
            news._urlopen, news._sleep = saved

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
            news._connect_ipv4_first(("example.invalid", 443), 5)
        finally:
            socket.getaddrinfo, socket.socket = saved
        self.assertEqual(tried, ["23.199.67.139"])

    def test_state_forgets_after_30_days(self):
        state = {"seen": {"old": "2026-10-01T00:00:00+00:00"}}
        now = news.parse_time(NOW)
        news.remember([], state, now)
        self.assertNotIn("old", state["seen"])
        self.assertEqual(state["last_check"], now.isoformat())


if __name__ == "__main__":
    unittest.main()
