"""trader-scanner tests, NSE. Real data only:

tests/fixtures/nse/<SYM>.NS-5m-60d.json   Yahoo v8 5-minute bars, sessions 2026-08-31 .. 2026-11-27
tests/fixtures/nse/<SYM>.NS-1d-1y.json    Yahoo v8 daily bars through Fri 2026-11-27
tests/fixtures/nse/ind_nifty50list.csv, ind_nifty500list.csv, EQUITY_L.csv   NSE's own lists
tests/fixtures/trader-scanner/spark-1d-3mo-nifty-2026-11-28.json   a real spark answer: the first 19
    Nifty 50 symbols plus a made-up ZZZNOTREAL, 3 months of daily closes (fetched Sat 2026-11-28)
tests/fixtures/trader-scanner/spark-5m-5d-nifty-2026-11-28.json    the same 20 asked, 5-minute closes,
    sessions 2026-11-20 .. 2026-11-27
"""

import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX, ROOT

scan = load("trader-scanner", "scan")

NSE = os.path.join(FIX, "nse")
SDIR = os.path.join(FIX, "trader-scanner")
SPARK1D = os.path.join(SDIR, "spark-1d-3mo-nifty-2026-11-28.json")
SPARK5 = os.path.join(SDIR, "spark-5m-5d-nifty-2026-11-28.json")
FIVE = ["HDFCBANK", "INFY", "RELIANCE", "SBIN", "TCS"]
DT = datetime.datetime
D = datetime.date


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scan.main(argv)
    return code, out.getvalue(), err.getvalue()


def ts(ist_text):
    utc = scan.ist_to_utc(DT.strptime(ist_text, "%Y-%m-%d %H:%M"))
    return int((utc - DT(1970, 1, 1)).total_seconds())


def v8(sym, kind="5m-60d"):
    with open(os.path.join(NSE, "%s.NS-%s.json" % (sym, kind)), encoding="utf-8") as fh:
        return scan.parse_chart(fh.read(), sym)


def chart_folder(dest, kind="5m-60d"):
    """The five real v8 files copied as <SYM>.json, the way --offline reads a folder."""
    os.makedirs(dest)
    for s in FIVE:
        shutil.copy(os.path.join(NSE, "%s.NS-%s.json" % (s, kind)), os.path.join(dest, s + ".json"))
    return dest


def bars_series(day, closes, start="09:15"):
    t0 = DT.strptime(day + " " + start, "%Y-%m-%d %H:%M")
    t = [ts((t0 + datetime.timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M")) for i in range(len(closes))]
    return {"t": t, "c": list(closes), "h": [c + 0.1 if c is not None else None for c in closes],
            "l": [c - 0.1 if c is not None else None for c in closes], "o": None,
            "v": [1000] * len(closes), "meta": {}}


class Universe(unittest.TestCase):
    def text(self, name):
        with open(os.path.join(NSE, name), encoding="utf-8") as fh:
            return fh.read()

    def test_nifty_lists(self):
        kept, counts = scan.build_universe(self.text("ind_nifty500list.csv"))
        # 501 rows; three REITs (series RR) and three trade-for-trade BE names are not intraday equities
        self.assertEqual((len(kept), counts["rows"], counts["series RR"], counts["series BE"]), (495, 501, 3, 3))
        names = dict(kept)
        self.assertEqual(names["RELIANCE"], "Reliance Industries Ltd.")
        self.assertIn("M&M", names)                 # & and - are plain NSE symbols
        self.assertIn("BAJAJ-AUTO", names)
        self.assertIn("360ONE", names)              # so is a leading digit
        kept50, _ = scan.build_universe(self.text("ind_nifty50list.csv"))
        self.assertEqual(len(kept50), 50)
        self.assertTrue(set(s for s, _ in kept50) <= set(names))

    def test_equity_l_series(self):
        kept, counts = scan.build_universe(self.text("EQUITY_L.csv"))
        self.assertEqual(counts["rows"], 2636)
        self.assertEqual(len(kept), counts["keep"])
        self.assertNotIn("21STCENMGM", dict(kept))  # series BE: trade-for-trade, out by default
        self.assertEqual(dict(kept)["20MICRONS"], "20 Microns Limited")
        both, c2 = scan.build_universe(self.text("EQUITY_L.csv"), ("EQ", "BE"))
        self.assertIn("21STCENMGM", dict(both))
        self.assertEqual(len(both) - len(kept), counts["series BE"])

    def test_not_an_nse_list(self):
        with self.assertRaises(scan.ScanError):
            scan.build_universe("<html>maintenance</html>\n")

    def test_symbols(self):
        self.assertEqual(scan.yahoo_symbol("M&M"), "M%26M.NS")
        self.assertEqual(scan.yahoo_symbol("bajaj-auto"), "BAJAJ-AUTO.NS")
        self.assertEqual(scan.yahoo_symbol("RELIANCE", encode=False), "RELIANCE.NS")
        self.assertEqual(scan.plain_symbol("M&M.NS"), "M&M")
        self.assertEqual(scan.spark_path(["M&M", "tcs"], "3mo", "1d"),
                         "/v7/finance/spark?symbols=M%26M.NS,TCS.NS&range=3mo&interval=1d")
        self.assertEqual(scan.chart_path("SBIN", "1d", "5m"), "/v8/finance/chart/SBIN.NS?range=1d&interval=5m")


class Calendar(unittest.TestCase):
    def tearDown(self):
        scan.load_holidays({})

    def test_ist_clock(self):
        self.assertEqual(scan.ts_to_ist(1795751100), DT(2026, 11, 27, 9, 15))    # Friday's first bar
        self.assertEqual(scan.parse_now("2026-11-27 10:15"), DT(2026, 11, 27, 4, 45))
        self.assertEqual(scan.parse_now("2026-06-01 10:15"), DT(2026, 6, 1, 4, 45))   # no daylight saving
        self.assertEqual(scan.parse_now("2026-11-27 10:15 IST"), DT(2026, 11, 27, 4, 45))
        self.assertEqual(scan.parse_now("2026-11-27T04:45:00Z"), DT(2026, 11, 27, 4, 45))
        self.assertEqual(scan.clock_label(DT(2026, 11, 27, 15, 25)), "3:25 PM")
        with self.assertRaises(scan.ScanError):
            scan.parse_now("tomorrow")
        with self.assertRaises(scan.ScanError):
            scan.parse_hhmm("25:00")

    def test_nse_holidays_2026(self):
        self.assertEqual(len(scan.NSE_HOLIDAYS), 15)
        self.assertEqual(scan.trading_day(D(2026, 11, 10)), (False, "NSE holiday: Diwali-Balipratipada"))
        self.assertEqual(scan.trading_day(D(2026, 11, 24)),
                         (False, "NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev"))
        self.assertEqual(scan.trading_day(D(2026, 11, 28)), (False, "weekend"))
        self.assertEqual(scan.session(D(2026, 11, 27)), (datetime.time(9, 15), datetime.time(15, 30)))
        # every 2026 holiday that falls inside the 5-minute fixture is missing from Yahoo's bars too
        days = set(scan.ts_to_ist(t).date() for t in v8("SBIN")["t"])
        self.assertEqual(len(days), 60)
        for d in ("2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24"):
            self.assertNotIn(D.fromisoformat(d), days)
        for d in sorted(days):
            self.assertTrue(scan.trading_day(d)[0], d)

    def test_unknown_year_warns_once_and_config_adds_holidays(self):
        scan._WARNED.discard(2027)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertEqual(scan.trading_day(D(2027, 1, 26)), (True, ""))
            scan.trading_day(D(2027, 1, 27))
        self.assertEqual(err.getvalue(), 'warning: NSE holiday list for 2027 is not loaded; '
                                         'add it to trader/config.json "holidays"\n')
        scan.load_holidays({"holidays": {"2027-01-26": "Republic Day"}})
        self.assertEqual(scan.trading_day(D(2027, 1, 26)), (False, "NSE holiday: Republic Day"))
        self.assertIn(2027, scan.KNOWN_YEARS)
        with self.assertRaises(scan.ScanError):
            scan.load_holidays({"holidays": {"26-01-2027": "x"}})

    def test_rupees(self):
        self.assertEqual(scan.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(scan.inr(5000, 0), "₹5,000")
        self.assertEqual(scan.inr(865.8), "₹865.80")
        self.assertEqual(scan.crore(10 * scan.CRORE), "₹10 crore")
        self.assertEqual(scan.count(2636), "2,636")


class Spark(unittest.TestCase):
    def test_a_real_spark_answer(self):
        with open(SPARK1D, encoding="utf-8") as fh:
            data = scan.parse_spark(fh.read())
        self.assertEqual(len(data), 19)            # 20 asked; Yahoo silently drops ZZZNOTREAL
        self.assertNotIn("ZZZNOTREAL", data)
        self.assertIn("BAJAJ-AUTO", data)          # BAJAJ-AUTO.NS comes back as ours
        h = data["HDFCBANK"]
        self.assertIsNone(h["h"])                  # spark is closes only
        self.assertEqual(h["c"][-1], 857.25)
        self.assertEqual(h["meta"]["regularMarketVolume"], 32944475)
        self.assertEqual(h["meta"]["currency"], "INR")
        closes = scan.daily_closes(h, scan.parse_now("2026-11-28 09:00"))
        self.assertEqual(closes[-1], (D(2026, 11, 27), 857.25))
        # the same answer read during Friday's session: Friday's bar is still in progress until 15:30
        self.assertEqual(scan.daily_closes(h, scan.parse_now("2026-11-27 15:29"))[-1][0], D(2026, 11, 26))
        self.assertEqual(scan.daily_closes(h, scan.parse_now("2026-11-27 15:30"))[-1][0], D(2026, 11, 27))

    def test_spark_errors(self):
        too_many = '{"spark":{"result":null,"error":{"code":"Bad Request",' \
                   '"description":"Number of symbols needs to be less than or equal to 20"}}}'
        with self.assertRaises(scan.ScanError) as cm:
            scan.parse_spark(too_many)
        self.assertIn("less than or equal to 20", str(cm.exception))
        self.assertEqual(scan.parse_spark('{"spark":{"result":[],"error":null}}'), {})
        with self.assertRaises(scan.ScanError):
            scan.parse_spark('{"chart":{}}')


class Network(unittest.TestCase):
    """429s and 5xx without the network."""

    def setUp(self):
        self.calls, self.sleeps = [], []
        self._get, self._sleep = scan.http_get, scan.SLEEP
        scan.SLEEP = self.sleeps.append
        with open(SPARK1D, encoding="utf-8") as fh:
            self.body = fh.read()

    def tearDown(self):
        scan.http_get, scan.SLEEP = self._get, self._sleep

    def answers(self, codes):
        codes = list(codes)

        def fake(url, timeout=20, ua=scan.UA):
            self.calls.append(url.split("/v")[0])
            code = codes.pop(0) if codes else 200
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return self.body
        scan.http_get = fake

    def test_429_falls_back_then_waits_once(self):
        self.answers([429, 429, 200])
        self.assertEqual(scan.yahoo_get("/v7/finance/spark?symbols=TCS.NS&range=3mo&interval=1d"), self.body)
        self.assertEqual(self.calls, ["https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com",
                                      "https://query2.finance.yahoo.com"])
        self.assertEqual(self.sleeps, [scan.BACKOFF])

    def test_5xx_goes_to_query1_without_waiting(self):
        self.answers([503, 200])
        scan.yahoo_get("/v8/finance/chart/TCS.NS?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.sleeps, [])

    def test_429_for_good_is_reported_as_partial(self):
        self.answers([200] + [429] * 10)
        with open(SPARK1D, encoding="utf-8") as fh:
            asked = sorted(scan.parse_spark(fh.read())) + ["ZZZNOTREAL"]
        syms = asked + ["X%02d" % i for i in range(20)]
        data, failed = scan.fetch_spark(syms, "3mo", "1d", 0.3)
        self.assertEqual(len(data), 19)
        self.assertEqual(failed["ZZZNOTREAL"], "no data from Yahoo")
        self.assertEqual(len(failed), 21)
        self.assertIn("HTTP 429", failed["X00"])
        self.assertEqual(self.sleeps, [0.3, scan.BACKOFF])
        hits, counts, _ = scan.scan_daily(data, syms, scan.parse_now("2026-11-28 09:00"), 10, 0)
        self.assertEqual((counts["requested"], counts["fetched"]), (40, 19))

    def test_nse_archives_retry_once_then_say_so(self):
        uas = []

        def fake(url, timeout=20, ua=scan.UA):
            uas.append((url, timeout, ua))
            raise urllib.error.URLError("timed out")
        scan.http_get = fake
        with self.assertRaises(scan.ScanError) as cm:
            scan.nse_get("indices/ind_nifty500list.csv", os.path.join(NSE, "ind_nifty500list.csv"))
        self.assertEqual(uas, [("https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv", 20,
                                "day-trader-skill/2.0")] * 2)
        self.assertIn("NSE archives did not answer", str(cm.exception))
        self.assertIn("is still usable", str(cm.exception))
        self.assertEqual(self.sleeps, [2])

    def test_a_404_is_final(self):
        self.answers([404])
        with self.assertRaises(scan.ScanError):
            scan.yahoo_get("/v8/finance/chart/NOPE.NS?range=1d&interval=5m")
        self.assertEqual(len(self.calls), 1)


class Daily(unittest.TestCase):
    NOW = "2026-11-28 09:00"

    def test_five_real_daily_charts(self):
        data = {s: v8(s, "1d-1y") for s in FIVE}
        hits, counts, last = scan.scan_daily(data, FIVE, scan.parse_now(self.NOW), 0, 0)
        self.assertEqual(last, D(2026, 11, 27))
        self.assertEqual(counts, {"requested": 5, "fetched": 5, "illiquid": 0, "too_dear": 0, "short": 0,
                                  "scanned": 5, "hits": 1})
        # SBIN: up 18.08 % over the 10 sessions before the last 5, then a 3.67 % range: a bull flag
        self.assertEqual(hits, [{"symbol": "SBIN", "setups": ["bull_flag"], "price": 1123.9,
                                 "close_date": "2026-11-27", "rsi": 66.0, "volume": 7994315,
                                 "max_move_pct": 2.8, "check_corporate_actions": False}])
        closes = [c for _, c in scan.daily_closes(data["RELIANCE"], scan.parse_now(self.NOW))]
        # RELIANCE closed 1164.90 on Oct 30 and 1300.00 on Nov 2: +11.6 %, big enough to check corporate actions
        self.assertEqual(round(scan.max_move(closes), 1), 11.6)
        tags, nums = scan.find_setups(closes)
        self.assertEqual((tags, round(nums["rsi"], 2), round(nums["high20"], 2)), ([], 67.46, 1396.2))

    def test_the_nifty_spark_answer(self):
        with open(SPARK1D, encoding="utf-8") as fh:
            data = scan.parse_spark(fh.read())
        syms = sorted(data)
        hits, counts, last = scan.scan_daily(data, syms, scan.parse_now(self.NOW), 10, 0, 10 * scan.CRORE)
        self.assertEqual(counts["scanned"], 19)
        self.assertEqual([(h["symbol"], h["setups"], h["price"], h["rsi"]) for h in hits],
                         [("AXISBANK", ["bull_flag"], 1380.1, 59.2), ("BEL", ["breakout_20d"], 411.45, 64.7)])
        # a 150-crore turnover floor drops ASIANPAINT, BAJAJFINSV, CIPLA and GRASIM (114.9 to 144.5 crore)
        _, counts, _ = scan.scan_daily(data, syms, scan.parse_now(self.NOW), 10, 0, 150 * scan.CRORE)
        self.assertEqual((counts["illiquid"], counts["scanned"]), (4, 15))

    def test_a_small_account_leaves_out_shares_it_cannot_buy(self):
        # a ₹1,000 account with a 5 % buffer can pay ₹950 a share: SBIN (₹1,123.90), RELIANCE, TCS
        # and INFY are left out, HDFCBANK (₹857.25) stays
        data = {s: v8(s, "1d-1y") for s in FIVE}
        cfg = {"budget": 1000, "cash_buffer_pct": 5, "max_position_pct": 100, "max_order_inr": 1000}
        self.assertEqual(scan.affordable_price(cfg), 950.0)
        self.assertEqual(scan.affordable_price({"budget": 100000, "cash_buffer_pct": 10,
                                                "max_position_pct": 75, "max_order_inr": 80000}), 75000.0)
        self.assertIsNone(scan.affordable_price({}))
        hits, counts, _ = scan.scan_daily(data, FIVE, scan.parse_now(self.NOW), 0, 0, 0.0, 950.0)
        self.assertEqual((counts["too_dear"], counts["scanned"]), (4, 1))
        self.assertEqual(hits, [])

    def test_the_in_progress_bar_is_dropped(self):
        data = {s: v8(s, "1d-1y") for s in FIVE}
        before = scan.scan_daily(data, FIVE, scan.parse_now("2026-11-27 09:00"), 0, 0)
        during = scan.scan_daily(data, FIVE, scan.parse_now("2026-11-27 12:00"), 0, 0)
        self.assertEqual(before, during)
        self.assertEqual(before[2], D(2026, 11, 26))

    def test_short_and_empty_charts(self):
        s = {"t": [ts("2026-10-%02d 09:15" % d) for d in range(5, 15)], "c": [100.0] * 10,
             "meta": {"regularMarketPrice": 100, "regularMarketVolume": 5000000}}
        hits, counts, last = scan.scan_daily({"X": s, "E": {"t": [], "c": [], "meta": {}}}, ["X", "E", "GONE"],
                                             scan.parse_now("2026-10-16 09:00"), 10, 0, 10 * scan.CRORE)
        self.assertEqual(hits, [])
        self.assertEqual((counts["fetched"], counts["short"], counts["illiquid"], counts["scanned"]), (2, 1, 1, 0))
        self.assertIsNone(last)

    def test_rsi(self):
        self.assertIsNone(scan.rsi([1.0] * 10))
        self.assertEqual(scan.rsi([float(x) for x in range(1, 40)]), 100.0)
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28]
        self.assertAlmostEqual(scan.rsi(closes), 70.46, places=1)  # Wilder's textbook example


class Orb(unittest.TestCase):
    """Fri 2026-11-27, the five real 5-minute charts, scanned at 10:15 AM IST."""

    @classmethod
    def setUpClass(cls):
        cls.data = {s: v8(s) for s in FIVE}

    def scan_at(self, now, syms=None, or_minutes=15, min_price=0):
        day, cutoff = scan.orb_window(scan.parse_now(now), None, or_minutes, datetime.time(14, 30))
        return scan.scan_orb(self.data, syms or FIVE, day, cutoff, or_minutes, min_price, 0)

    def test_friday_at_1015(self):
        hits, counts, failed = self.scan_at("2026-11-27 10:15")
        self.assertEqual((counts["scanned"], counts["candidates"], counts["hits"]), (5, 5, 2))
        # SBIN's range 9:15 to 9:30 is 1131.95 to 1141.35; the 9:35 bar closed 1142.50, at 9:40 AM.
        # HDFCBANK's is 858.00 to 864.45; the 10:05 bar closed 865.80, at 10:10 AM.
        self.assertEqual(hits, [
            {"symbol": "SBIN", "setups": ["orb"], "price": 1142.5, "at": "9:40 AM", "bar_start": "09:35",
             "bar_index": 4, "or_high": 1141.35, "or_low": 1131.95, "pct_over": 0.1, "breadth": 0.8},
            {"symbol": "HDFCBANK", "setups": ["orb"], "price": 865.8, "at": "10:10 AM", "bar_start": "10:05",
             "bar_index": 10, "or_high": 864.45, "or_low": 858.0, "pct_over": 0.16, "breadth": 0.6}])
        # breadth: the share of the five charts above their 9:15 close, bar by bar
        self.assertEqual([counts["breadth"][k] for k in ("09:15", "09:25", "09:30", "09:35", "10:10")],
                         [0.0, 0.2, 0.6, 0.8, 0.6])

    def test_focus_keeps_the_breadth_of_everything(self):
        day, cutoff = scan.orb_window(scan.parse_now("2026-11-27 10:15"), None, 15, datetime.time(14, 30))
        hits, counts, _ = scan.scan_orb(self.data, FIVE, day, cutoff, 15, 0, 0, focus={"HDFCBANK"})
        self.assertEqual([h["symbol"] for h in hits], ["HDFCBANK"])
        self.assertEqual((counts["scanned"], counts["breadth"]["09:35"]), (5, 0.8))

    def test_max_price_drops_sbin_and_keeps_hdfcbank(self):
        day, cutoff = scan.orb_window(scan.parse_now("2026-11-27 10:15"), None, 15, datetime.time(14, 30))
        hits, counts, _ = scan.scan_orb(self.data, FIVE, day, cutoff, 15, 0, 0, max_price=950.0)
        self.assertEqual([h["symbol"] for h in hits], ["HDFCBANK"])
        self.assertEqual((counts["too_dear"], counts["scanned"]), (4, 1))

    def test_other_real_sessions(self):
        hits, _, _ = self.scan_at("2026-11-12 10:15")
        self.assertEqual([(h["symbol"], h["at"], h["price"]) for h in hits],
                         [("INFY", "9:40 AM", 1153.4), ("TCS", "9:40 AM", 2469.4), ("SBIN", "9:50 AM", 1073.75),
                          ("RELIANCE", "9:55 AM", 1341.5), ("HDFCBANK", "10:05 AM", 811.85)])
        hits, _, _ = self.scan_at("2026-11-16 10:15")
        self.assertEqual([(h["symbol"], h["at"], h["or_high"]) for h in hits], [("HDFCBANK", "9:55 AM", 808.6)])

    def test_in_progress_bar(self):
        hits, _, _ = self.scan_at("2026-11-27 10:09", syms=["HDFCBANK"])
        self.assertEqual(hits, [])                         # the 10:05 bar is not done until 10:10
        hits, _, _ = self.scan_at("2026-11-27 10:10", syms=["HDFCBANK"])
        self.assertEqual(hits[0]["at"], "10:10 AM")

    def test_stage_one_is_a_necessary_condition(self):
        for day in sorted(set(scan.ts_to_ist(t).date() for t in self.data["SBIN"]["t"])):
            cut = DT.combine(day, datetime.time(11, 0))
            for sym, s in self.data.items():
                bars = scan.session_bars(s, day, cut)
                if scan.usable(bars, day, cut, 3) and scan.orb_hit(bars, 3):
                    self.assertTrue(scan.orb_candidate(bars, 3), (sym, day))

    def test_yahoo_null_bars_make_a_chart_unusable(self):
        # Yahoo's NSE 5-minute bars come with null closes, at 15:20 every day here and 11:45 to 11:55 on Oct 15
        s = self.data["SBIN"]
        day = D(2026, 10, 15)
        self.assertFalse(scan.usable(scan.session_bars(s, day, DT(2026, 10, 15, 12, 30)), day,
                                     DT(2026, 10, 15, 12, 30), 3))
        self.assertTrue(scan.usable(scan.session_bars(s, day, DT(2026, 10, 15, 11, 45)), day,
                                    DT(2026, 10, 15, 11, 45), 3))
        bars = scan.session_bars(s, D(2026, 11, 27), DT(2026, 11, 27, 15, 30))
        self.assertEqual(len(bars), 74)                    # 75 slots, the 15:20 bar is null
        self.assertEqual(bars[-1]["start"], DT(2026, 11, 27, 15, 25))

    def test_spark_stage_one_then_v8_confirm(self):
        with open(SPARK5, encoding="utf-8") as fh:
            spark = scan.parse_spark(fh.read())
        self.assertEqual(len(spark), 19)
        self.assertIsNone(spark["HDFCBANK"]["h"])
        asked = []

        def confirm(sym):
            asked.append(sym)
            if sym in self.data:
                return self.data[sym]
            raise scan.ScanError("no v8 fixture for %s" % sym)
        day, cut = D(2026, 11, 27), DT(2026, 11, 27, 10, 15)
        # spark leaves out a bar whose close repeats: HDFCBANK's 9:50 bar (861.15 again) is not in it
        raw = scan.session_bars(spark["HDFCBANK"], day, cut)
        self.assertEqual(len(raw), 11)
        filled = scan.fill_closes(raw, day, cut)
        self.assertEqual((len(filled), filled[7]["start"], filled[7]["c"]), (12, DT(2026, 11, 27, 9, 50), 861.15))
        hits, counts, failed = scan.scan_orb(spark, sorted(spark), day, cut, 15, 10, 0, confirm)
        self.assertEqual((counts["scanned"], counts["candidates"]), (19, 11))
        self.assertEqual(counts["candidates"], len(asked))
        self.assertEqual([h["symbol"] for h in hits], ["HDFCBANK"])
        self.assertEqual(hits[0]["price"], 865.8)
        self.assertEqual(set(failed), set(asked) - {"HDFCBANK"})
        # closes alone never make a hit: the range high needs the real highs
        self.assertEqual(scan.scan_orb(spark, sorted(spark), day, cut, 15, 10, 0)[0], [])
        asked[:] = []
        _, capped, _ = scan.scan_orb(spark, sorted(spark), day, cut, 15, 10, 0, confirm, max_confirm=2)
        self.assertEqual((len(asked), capped["unconfirmed"]), (2, 9))
        self.assertIn("HDFCBANK", asked)                   # the most rupees traded by 10:15

    def test_a_missing_bar_makes_a_chart_unusable(self):
        s = bars_series("2026-11-27", [100, 100.2, 100.1, None, 100.5, 100.6, 100.7, 100.8, 100.9])
        bars = scan.session_bars(s, D(2026, 11, 27), DT(2026, 11, 27, 10, 0))
        self.assertFalse(scan.usable(bars, D(2026, 11, 27), DT(2026, 11, 27, 10, 0), 3))

    def test_a_30_minute_range(self):
        # Tue Nov 17: TCS's 15-minute high 2419.60 broke at 9:45; its 30-minute high 2422.00 at 9:50
        hits, _, _ = self.scan_at("2026-11-17 11:00", or_minutes=30, syms=["TCS"])
        self.assertEqual((hits[0]["at"], hits[0]["or_high"], hits[0]["price"], hits[0]["bar_index"]),
                         ("9:50 AM", 2422.0, 2425.1, 6))

    def test_window_messages(self):
        until = datetime.time(14, 30)

        def msg(now, at=None, until=until):
            with self.assertRaises(scan.ScanError) as cm:
                scan.orb_window(scan.parse_now(now), at, 15, until)
            return str(cm.exception)
        self.assertIn("No session on Sat 2026-11-28 (weekend)", msg("2026-11-28 10:15"))
        self.assertIn("Diwali-Balipratipada", msg("2026-11-10 10:15"))
        self.assertIn("runs 9:15 to 9:30 AM", msg("2026-11-27 09:20"))
        self.assertIn("Run orb again after 9:35 AM", msg("2026-11-27 09:34"))
        self.assertIn("expired", msg("2026-11-27 14:45"))
        self.assertIn("expired", msg("2026-11-27 11:30", until=datetime.time(11, 0)))
        self.assertIn("closed at 3:30 PM IST", msg("2026-11-27 16:00"))
        self.assertIn("later than now", msg("2026-11-27 10:00", at=datetime.time(10, 15)))
        self.assertIn("after the 3:30 PM close", msg("2026-11-27 17:00", at=datetime.time(15, 45)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-11-27 16:30"), datetime.time(10, 15), 15, until),
                         (D(2026, 11, 27), DT(2026, 11, 27, 10, 15)))
        self.assertEqual(scan.orb_window(scan.parse_now("2026-11-27 09:35"), None, 15, until)[1],
                         DT(2026, 11, 27, 9, 35))
        with self.assertRaises(scan.ScanError):
            scan.orb_window(scan.parse_now("2026-11-27 10:15"), None, 7, until)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.t = os.path.join(self.d, "trader")
        self.wl = os.path.join(self.t, "watchlist.json")
        self.cfg = os.path.join(self.t, "config.json")

    def tearDown(self):
        shutil.rmtree(self.d)
        scan.load_holidays({})

    def read(self, path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def test_universe_daily_orb_end_to_end(self):
        uni = os.path.join(self.t, "universe.txt")
        code, text, _ = run(["universe", "--universe", "nifty50", "--offline", NSE, "--out", uni])
        self.assertEqual(code, 0)
        self.assertIn("NSE Nifty 50 (ind_nifty50list.csv): 50 rows.", text)
        self.assertIn("Kept 50 symbols (series EQ).", text)
        with open(uni, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        self.assertTrue(lines[0].startswith("# Nifty 50, ind_nifty50list.csv (series EQ), fetched "))
        self.assertEqual(len(lines), 51)
        self.assertIn("M&M|Mahindra & Mahindra Ltd.", lines)
        self.assertIn("M&M", scan.symbols_from_file(uni))

        # daily over that universe with the five daily charts: all five are Nifty 50, so 5 of 50
        charts = chart_folder(os.path.join(self.d, "daily"), "1d-1y")
        code, text, _ = run(["daily", "--universe", uni, "--offline", charts, "--now", "2026-11-28 09:00",
                             "--out", self.wl])
        self.assertEqual(code, 0)
        self.assertIn("Fetched 5 of 50 charts (45 failed or had no data)", text)
        self.assertIn("₹10+ and ₹10 crore+ traded", text)
        self.assertIn("SBIN           ₹1,123.90  RSI  66.0  bull flag", text)
        doc = self.read(self.wl)
        self.assertEqual((doc["mode"], doc["universe"], doc["scanned"], doc["failed"], doc["as_of"]),
                         ("daily", 50, 5, 45, "2026-11-27 close"))
        self.assertEqual(doc["hits"][0]["symbol"], "SBIN")

        # the 10:15 orb scan on Friday's real bars
        charts = chart_folder(os.path.join(self.d, "five"))
        code, text, _ = run(["orb", "--offline", charts, "--now", "2026-11-27 10:15", "--out", self.wl])
        self.assertEqual(code, 0)
        self.assertIn("Opening-range breakout scan, Fri 2026-11-27 10:15 AM IST: 15-minute range (9:15 to 9:30 AM)",
                      text)
        self.assertIn("2 of 5 charts closed above their opening-range high by 10:15 AM", text)
        self.assertIn("   9:40 AM  SBIN           ₹1,142.50  range 1,131.95 to 1,141.35  +0.10% over", text)
        self.assertIn("  10:10 AM  HDFCBANK         ₹865.80  range 858.00 to 864.45  +0.16% over", text)
        self.assertIn("not a list of stocks to buy", text)
        doc = self.read(self.wl)
        self.assertEqual({k: doc[k] for k in ("created_by", "created_at", "mode", "as_of", "universe", "scanned",
                                              "source", "exchange", "currency")},
                         {"created_by": "trader-scanner", "created_at": "2026-11-27T04:45:00Z", "mode": "orb",
                          "as_of": "2026-11-27 10:15 IST", "universe": 5, "scanned": 5, "source": "yahoo",
                          "exchange": "NSE", "currency": "INR"})
        self.assertEqual([h["symbol"] for h in doc["hits"]], ["SBIN", "HDFCBANK"])

        # the hits read back as a watchlist, with --at (the folder's last session) instead of --now
        code, text, _ = run(["orb", "--offline", charts, "--at", "10:15", "--watchlist", self.wl, "--json",
                             "--no-write"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], len(out["hits"]), out["as_of"]),
                         (2, 2, 2, "2026-11-27 10:15 IST"))

    def test_universe_all_and_bad_flags(self):
        code, text, _ = run(["universe", "--universe", "all", "--offline", os.path.join(NSE, "EQUITY_L.csv"),
                             "--no-write", "--json"])
        self.assertEqual(code, 0)
        out = json.loads(text)
        self.assertEqual(out["rows"], 2636)
        self.assertIn("series BE", out["dropped"])
        code, _, err = run(["universe", "--universe", "nifty50", "--series", "BE", "--offline", NSE])
        self.assertEqual(code, 1)
        self.assertIn("--series is for --universe all", err)

    def test_networked_orb_with_a_fake_yahoo(self):
        """The live path: spark for stage 1, v8 for stage 2, answered from the real fixtures."""
        with open(SPARK5, encoding="utf-8") as fh:
            spark_text = fh.read()
        calls = []

        def get(path):
            calls.append(path)
            if path.startswith("/v7/finance/spark"):
                return spark_text
            sym = scan.plain_symbol(path.split("/chart/")[1].split("?")[0])
            with open(os.path.join(NSE, sym + ".NS-5m-60d.json"), encoding="utf-8") as fh:
                return fh.read()
        old_get, old_sleep, real_now = scan.yahoo_get, scan.SLEEP, scan.parse_now
        scan.yahoo_get, scan.SLEEP = get, (lambda s: None)
        scan.parse_now = lambda text: real_now(text or "2026-11-27 10:20")  # the machine clock, pinned
        try:
            code, text, _ = run(["orb", "--symbols", "HDFCBANK", "--now", "2026-11-27 10:15", "--no-write",
                                 "--config", self.cfg])
        finally:
            scan.yahoo_get, scan.SLEEP, scan.parse_now = old_get, old_sleep, real_now
        self.assertEqual(code, 0)
        self.assertIn("1 of 1 charts closed above their opening-range high by 10:15 AM", text)
        self.assertEqual(calls, ["/v7/finance/spark?symbols=HDFCBANK.NS&range=1d&interval=5m",
                                 "/v8/finance/chart/HDFCBANK.NS?range=1d&interval=5m"])

    def test_plain_messages_and_exit_codes(self):
        charts = chart_folder(os.path.join(self.d, "five"))
        code, _, err = run(["orb", "--offline", charts, "--now", "2026-11-28 10:15", "--out", self.wl])
        self.assertEqual(code, 1)
        self.assertIn("No session on Sat 2026-11-28 (weekend): the NSE is closed", err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(os.path.exists(self.wl))
        code, _, err = run(["orb", "--offline", charts, "--now", "2026-11-27 09:30", "--out", self.wl])
        self.assertIn("after 9:35 AM", err)
        os.makedirs(self.t)
        with open(self.cfg, "w") as fh:
            json.dump({"no_entries_after": "10:00"}, fh)
        code, _, err = run(["orb", "--offline", charts, "--now", "2026-11-27 10:15", "--config", self.cfg])
        self.assertEqual(code, 1)
        self.assertIn("expired", err)
        with open(self.cfg, "w") as fh:
            json.dump({"holidays": {"2026-11-27": "test holiday"}}, fh)
        code, _, err = run(["orb", "--offline", charts, "--now", "2026-11-27 10:15", "--config", self.cfg])
        self.assertIn("NSE holiday: test holiday", err)
        code, _, err = run(["orb", "--offline", charts])
        self.assertIn("--at HH:MM", err)
        code, text, _ = run(["orb", "--offline", charts, "--now", "2026-11-27 09:40", "--symbols", "HDFCBANK",
                             "--out", self.wl])
        self.assertEqual(code, 1)                          # no breakout yet, but the empty list is written
        self.assertIn("No chart closed above its opening-range high by 9:40 AM", text)
        self.assertEqual(self.read(self.wl)["hits"], [])
        code, _, err = run(["daily", "--universe", os.path.join(self.d, "nope.txt")])
        self.assertEqual(code, 1)
        self.assertIn("scan.py universe", err)
        code, _, err = run(["daily", "--offline", os.path.join(self.d, "nothing-here")])
        self.assertIn("no offline file", err)
        empty = os.path.join(self.d, "empty.json")
        with open(empty, "w") as fh:
            fh.write("{}")
        code, _, err = run(["daily", "--offline", empty])
        self.assertEqual(code, 1)
        self.assertIn("no symbols to scan", err)

    def test_symbol_lists(self):
        txt = os.path.join(self.d, "list.txt")
        with open(txt, "w") as fh:
            fh.write("# my list\nSBIN|State Bank of India\nm&m\n\nSBIN.NS\n")
        self.assertEqual(scan.symbols_from_file(txt), ["SBIN", "M&M", "SBIN"])
        js = os.path.join(self.d, "wl.json")
        with open(js, "w") as fh:
            json.dump({"hits": [{"symbol": "sbin"}, {"symbol": "TCS"}]}, fh)
        self.assertEqual(scan.symbols_from_file(js), ["SBIN", "TCS"])
        code, text, _ = run(["daily", "--offline", SPARK1D, "--symbols", "HDFCBANK,BEL,AXISBANK",
                             "--now", "2026-11-28 09:00", "--json", "--no-write"])
        out = json.loads(text)
        self.assertEqual((out["universe"], out["scanned"], [h["symbol"] for h in out["hits"]]),
                         (3, 3, ["AXISBANK", "BEL"]))
        code, text, _ = run(["daily", "--offline", SPARK1D, "--limit", "3", "--now", "2026-11-28 09:00", "--json",
                             "--no-write"])
        self.assertEqual(json.loads(text)["universe"], 3)


SAFETY = """## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after \
trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config \
allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to \
"Needs approval", and keep broker keys out of the chat.
"""


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-scanner", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-scanner\n"))
        self.assertGreater(len(text.splitlines()), 60)
        low = " ".join(text.lower().split())
        for must in ("nifty 500", "ist", "cm_get_live_gainers", "cm_get_market_wrap", "india vix",
                     "get_corporate_actions", "get_top_by_volume", "not financial advice", "sebi"):
            self.assertIn(must, low, must)
        for never in ("\u2014", "nyse", "new york", "nasdaq"):
            self.assertNotIn(never, low, never)
        self.assertNotRegex(text, r"\$\d")
        self.assertTrue(text.endswith(SAFETY), "the shared NSE Safety block must end the file")


if __name__ == "__main__":
    unittest.main()
