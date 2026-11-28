"""trader-entry tests, NSE.

tests/fixtures/nse/HDFCBANK.NS-5m-60d.json  real Yahoo v8 5-minute bars, sessions 2026-08-31 .. 2026-11-27
tests/fixtures/nse/SBIN.NS-5m-60d.json      the same for SBIN
tests/fixtures/trader-entry/DEMO-1m-synthetic.json
    SYNTHETIC one-minute bars (not market data) on one NSE session from 09:15 IST on 2026-11-27:
    a wick above the range high, a close AT the high, a null bar, a live tick.

The live-looking cases (an in-progress bar, Yahoo's live tick, Yahoo lagging) are cut from the real
HDFCBANK file by `live_cut` below: bars after the cut are removed and meta.regularMarketTime is set.
"""

import copy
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

from _load import load, FIX, ROOT

entry = load("trader-entry", "entry")

NSE = os.path.join(FIX, "nse")
HDFC = os.path.join(NSE, "HDFCBANK.NS-5m-60d.json")
SBIN = os.path.join(NSE, "SBIN.NS-5m-60d.json")
DEMO = os.path.join(FIX, "trader-entry", "DEMO-1m-synthetic.json")
DT = datetime.datetime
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


def ist(text):
    return entry.parse_now(text)


def ts(text):
    return entry.ts_of(ist(text))


def doc(path=HDFC):
    with open(path) as fh:
        return json.load(fh)


DOC = doc()


def chart(d=None, sym="HDFCBANK"):
    return entry.parse_chart(json.dumps(d if d is not None else DOC), sym)


CHART = chart()


def at(text, d=None, **kw):
    return entry.evaluate(CHART if d is None else chart(d), ist(text), **kw)


def live_cut(last_bar, data_time, tick=None, d=None):
    """The real file as Yahoo would serve it live: bars starting after `last_bar` (IST) removed,
    meta.regularMarketTime = data_time, and optionally Yahoo's off-grid live tick at `tick`."""
    d = copy.deepcopy(d if d is not None else DOC)
    r = d["chart"]["result"][0]
    keep = [i for i, t in enumerate(r["timestamp"]) if t <= ts(last_bar)]
    r["timestamp"] = [r["timestamp"][i] for i in keep]
    q = r["indicators"]["quote"][0]
    for k in q:
        q[k] = [q[k][i] for i in keep]
    if tick:
        r["timestamp"].append(ts(tick))
        for k in q:
            q[k].append(q[k][-1] if k != "volume" else 0)
    r["meta"]["regularMarketTime"] = ts(data_time)
    return d


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = entry.main(argv)
    return code, out.getvalue(), err.getvalue()


class RealSession(unittest.TestCase):
    """HDFCBANK, Fri 2026-11-27: range 858.00 to 864.45, the 10:05 bar closed 865.80."""

    def test_triggers_at_1010_on_the_1005_bar(self):
        r = at("2026-11-27 10:10")
        self.assertEqual((r["status"], r["phase"]), ("triggered", "open"))
        self.assertEqual(r["opening_range"], {"high": 864.45, "low": 858.0, "minutes": 15, "bars": 3, "of": 3,
                                              "complete": True, "avg_volume": 1023370})
        t = r["trigger"]
        self.assertEqual((t["time"], t["close_time"], t["bar_start"], t["bar_index"]),
                         ("10:10 AM", "10:10", "10:05", 10))
        self.assertEqual((t["price"], t["close"], t["pct_over"], t["volume"]), (865.8, 865.7999877929688, 0.16, 596108))
        self.assertEqual(r["level"], 864.45)
        self.assertEqual(r["prev_close"], 862.0)
        self.assertEqual((r["opens"], r["closes"], r["no_entries_before"], r["no_entries_after"]),
                         ("09:15", "15:30", "09:30", "14:30"))
        text = "\n".join(entry.describe(r))
        self.assertIn("HDFCBANK  Fri 2026-11-27 10:10 IST  opening-range breakout (15-minute range)", text)
        self.assertIn("Opening range 9:15-9:30: high ₹864.45, low ₹858.00 (3 of 3 bars).", text)
        self.assertIn("TRIGGERED 10:10 AM IST at ₹865.80: the 10:05 bar (bar 10) closed above the range high "
                      "₹864.45 (+0.16%).", text)
        self.assertIn("This is the moment to get in", text)

    def test_at_1008_the_1005_bar_is_still_forming(self):
        r = at("2026-11-27 10:08")
        self.assertEqual(r["status"], "waiting")
        self.assertIsNone(r["trigger"])
        self.assertEqual(r["last"], {"bar_start": "10:00", "close": 863.3, "vs_level_pct": -0.13})
        self.assertEqual(r["forming"]["bar_start"], "10:05")
        self.assertEqual(r["reason"], "last close ₹863.30 (10:00 bar), ₹1.15 under the range high "
                                      "₹864.45 (-0.13%)")
        self.assertEqual(at("2026-11-27 10:09:59")["status"], "waiting")

    def test_pre_open_and_while_the_range_forms(self):
        r = at("2026-11-27 09:05")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "pre-open"))
        self.assertIn("9:00-9:08 pre-open auction", r["reason"])
        r = at("2026-11-27 09:20")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "forming"))
        self.assertEqual(r["opening_range"]["bars"], 1)
        self.assertIsNone(r["opening_range"]["avg_volume"])    # Yahoo's 9:15 bar says volume 0
        r = at("2026-11-27 09:31")
        self.assertEqual((r["status"], r["phase"]), ("waiting", "open"))
        self.assertEqual(r["opening_range"]["bars"], 3)

    def test_the_live_tick_and_the_in_progress_bar(self):
        c = chart(live_cut("2026-11-27 10:45", "2026-11-27 10:49:45", tick="2026-11-27 10:49:45"))
        self.assertEqual(c["bars"][-1]["t"] % 300, 285)                # the 10:49:45 tick is in the file
        r = entry.evaluate(c, entry.utc_of(c["data_time"]))           # read as of the file's own time
        self.assertEqual(r["now"], "2026-11-27 10:49:45")
        self.assertEqual(r["_bars"][-1]["slot"], 17)                   # the 10:40 bar
        self.assertEqual(r["forming"]["bar_start"], "10:45")
        self.assertEqual(r["bars_closed"], 18)
        # 10:50: closed by the clock, but Yahoo's last trade (10:49:45) is before its close
        r = entry.evaluate(c, ist("2026-11-27 10:50"))
        self.assertEqual(r["_bars"][-1]["slot"], 17)
        self.assertIn("Yahoo's last trade is 10:49:45", r["lag_note"])
        # a minute later with no newer trade it counts; the tick never becomes a bar
        r = entry.evaluate(c, ist("2026-11-27 10:51"))
        self.assertEqual((r["_bars"][-1]["slot"], r["bars_closed"]), (18, 19))
        self.assertTrue(all(b["t"] % 300 == 0 for b in r["_bars"]))

    def test_after_the_close_it_stays_triggered_and_says_it_is_late(self):
        r = at("2026-11-27 15:45")
        self.assertEqual((r["status"], r["phase"]), ("triggered", "after-close"))
        self.assertEqual(r["trigger"]["time"], "10:10 AM")
        self.assertEqual(r["next_open"], "2026-11-30 09:15")
        text = "\n".join(entry.describe(r))
        self.assertIn("335 minutes ago; the last close is ₹857.25 (15:25 bar)", text)
        self.assertIn("Next NSE open: 2026-11-30 09:15 IST.", text)
        self.assertNotIn("This is the moment", text)

    def test_sbin_the_same_morning(self):
        r = entry.evaluate(chart(doc(SBIN), "SBIN"), ist("2026-11-27 10:15"))
        t = r["trigger"]
        self.assertEqual((r["opening_range"]["high"], r["opening_range"]["low"]), (1141.35, 1131.95))
        self.assertEqual((t["time"], t["bar_index"], t["price"], t["volume_x"]), ("9:40 AM", 4, 1142.5, 2.76))


class Rules(unittest.TestCase):
    def test_volume_confirmation(self):
        # the range's average skips the 9:15 bar's zero: (1,262,762 + 783,978) / 2 = 1,023,370
        r = at("2026-11-27 14:30", min_volume_x=0.5)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["volume_x"]), ("10:10 AM", 0.58))
        r = at("2026-11-27 10:10", min_volume_x=1)
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["reason"], "the 10:05 bar closed above at ₹865.80 but on 0.58x the range's volume, "
                                      "under your 1.00x")
        self.assertEqual(at("2026-11-27 14:30", min_volume_x=1)["status"], "expired")

    def test_level_setup(self):
        r = at("2026-11-27 14:30", setup="level", level=865)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"], r["trigger"]["price"]),
                         ("10:10 AM", 10, 865.8))
        # a level under the open: the first eligible close is the 9:25 bar's, at 9:30 (no_entries_before)
        r = at("2026-11-27 14:30", setup="level", level=850)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"]), ("9:30 AM", 2))
        r = at("2026-11-27 14:30", setup="level", level=866)
        self.assertEqual(r["reason"], "no close above ₹866.00 by 14:30, the last time for a new entry")
        with self.assertRaises(entry.EntryError):
            at("2026-11-27 10:30", setup="level")

    def test_a_real_day_without_a_breakout_expires_at_the_cutoff(self):
        # Mon 2026-11-23: range high 859.50, no 5-minute close above it all day
        r = at("2026-11-23 14:29")
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["opening_range"]["high"], 859.5)
        r = at("2026-11-23 14:30")
        self.assertEqual((r["status"], r["phase"]), ("expired", "after-cutoff"))
        self.assertEqual(r["reason"], "no close above the range high ₹859.50 by 14:30, the last time for a "
                                      "new entry")
        self.assertIn("No entry on this setup today. Nothing was placed.", "\n".join(entry.describe(r)))
        self.assertEqual(at("2026-11-23 15:45")["phase"], "after-close")

    def test_the_bar_closing_at_the_cutoff_still_counts_when_yahoo_lags(self):
        d = live_cut("2026-11-23 10:40", "2026-11-23 10:44:40")
        cfg = {"no_entries_before": "09:30", "no_entries_after": "10:45"}
        r = at("2026-11-23 10:45:10", d, cfg=cfg)                     # the 10:40 bar closed by the clock only
        self.assertEqual(r["status"], "waiting")
        self.assertIn("Yahoo's last trade is 10:44:40", r["lag_note"])
        self.assertEqual(at("2026-11-23 10:46", d, cfg=cfg)["status"], "expired")

    def test_config_window(self):
        r = at("2026-11-27 10:15", cfg={"no_entries_before": "09:30", "no_entries_after": "10:05"})
        self.assertEqual(r["status"], "expired")
        r = at("2026-11-27 11:00", cfg={"no_entries_before": "10:30", "no_entries_after": "14:30"})
        self.assertEqual(r["status"], "waiting")               # the 10:05 close came before 10:30

    def test_bad_inputs(self):
        with self.assertRaises(entry.EntryError):
            at("2026-11-27 10:15", or_minutes=7)
        with self.assertRaises(entry.EntryError):
            at("2026-11-27 10:15", interval="15m")
        with self.assertRaises(entry.EntryError):
            entry.parse_now("tomorrow")
        with self.assertRaises(entry.EntryError):
            entry.parse_hhmm("25:00", "x")
        self.assertEqual(entry.parse_now("2026-11-27 10:15"), DT(2026, 11, 27, 4, 45))
        self.assertEqual(entry.parse_now("2026-06-01 10:15"), DT(2026, 6, 1, 4, 45))    # no daylight saving
        self.assertEqual(entry.parse_now("2026-11-27T04:45:00Z"), DT(2026, 11, 27, 4, 45))
        self.assertEqual(entry.parse_now("2026-11-27 10:15 IST"), DT(2026, 11, 27, 4, 45))

    def test_or_minutes_30(self):
        r = at("2026-11-27 14:30", or_minutes=30)
        self.assertEqual(r["opening_range"], {"high": 864.45, "low": 858.0, "minutes": 30, "bars": 6, "of": 6,
                                              "complete": True, "avg_volume": 737304})
        self.assertEqual(r["trigger"]["time"], "10:10 AM")

    def test_rupees(self):
        self.assertEqual(entry.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(entry.inr(1142.5), "₹1,142.50")


class OneMinute(unittest.TestCase):
    def c(self):
        return entry.parse_chart(json.dumps(doc(DEMO)), "DEMO")

    def test_wick_and_close_at_the_high_do_not_trigger(self):
        c = self.c()
        r = entry.evaluate(c, entry.utc_of(c["data_time"]), interval="1m")
        self.assertEqual(r["now"], "2026-11-27 09:51:30")
        self.assertEqual(r["opening_range"], {"high": 100.5, "low": 99.0, "minutes": 15, "bars": 15, "of": 15,
                                              "complete": True, "avg_volume": 10667})
        t = r["trigger"]
        self.assertEqual((t["time"], t["bar_start"], t["bar_index"], t["price"]), ("9:44 AM", "09:43", 28, 100.62))
        r = entry.evaluate(c, ist("2026-11-27 09:43:59"), interval="1m")
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["forming"]["bar_start"], "09:43")
        self.assertEqual(r["last"]["close"], 100.5)             # the 9:42 bar closed AT the high

    def test_null_bar_tick_and_volume(self):
        c = self.c()
        r = entry.evaluate(c, entry.utc_of(c["data_time"]), interval="1m", min_volume_x=2)
        self.assertEqual((r["trigger"]["time"], r["trigger"]["bar_index"]), ("9:47 AM", 31))
        slots = [b["slot"] for b in r["_bars"]]
        self.assertNotIn(19, slots)                               # 9:34 came as nulls
        self.assertEqual(slots[-1], 35)                           # 9:51 still forming, the 9:51:30 tick dropped
        self.assertEqual(r["forming"]["bar_start"], "09:51")

    def test_the_file_and_the_interval_must_agree(self):
        code, _, err = run(["check", "DEMO", "--offline", DEMO])
        self.assertEqual(code, 1)
        self.assertIn("1m bars, not 5m", err)


class Calendar(unittest.TestCase):
    def tearDown(self):
        entry.load_holidays({})

    def test_weekend_holidays_and_next_open(self):
        r = at("2026-11-28 10:30")
        self.assertEqual((r["status"], r["phase"]), ("no-data", "closed"))
        self.assertEqual(r["reason"], "the NSE is closed today (weekend)")
        self.assertEqual(r["next_open"], "2026-11-30 09:15")
        self.assertIn("Next NSE open: 2026-11-30 09:15 IST.", "\n".join(entry.describe(r)))
        r = at("2026-11-24 10:30")
        self.assertEqual(r["reason"], "the NSE is closed today (NSE holiday: Prakash Gurpurb Sri Guru Nanak Dev)")
        self.assertEqual(r["next_open"], "2026-11-25 09:15")
        self.assertIn("Diwali-Balipratipada", at("2026-11-10 10:30")["reason"])
        self.assertEqual(entry.next_open(datetime.date(2026, 12, 24)), "2026-12-28 09:15")   # Christmas, weekend
        self.assertEqual(entry.next_open(datetime.date(2026, 10, 1)), "2026-10-05 09:15")    # Gandhi Jayanti Fri
        # every session in the real 60-day file is a trading day, and the 2026 holidays inside it are absent
        days = set(entry.to_ist(entry.utc_of(b["t"])).date() for b in CHART["bars"])
        self.assertTrue(all(entry.trading_day(d)[0] for d in days))
        for h in ("2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24"):
            self.assertNotIn(datetime.date.fromisoformat(h), days)

    def test_2027_warns_and_the_config_adds_holidays(self):
        entry._WARNED.discard(2027)
        err = io.StringIO()
        with redirect_stderr(err):
            r = at("2027-01-26 10:30")
        self.assertFalse(r["calendar_known"])
        self.assertEqual(r["status"], "no-data")                   # no 2027 bars in the file
        self.assertEqual(err.getvalue(), 'warning: NSE holiday list for 2027 is not loaded; '
                                         'add it to trader/config.json "holidays"\n')
        self.assertIn('NSE holiday list for 2027 is not loaded', "\n".join(entry.describe(r)))
        entry.load_holidays({"holidays": {"2027-01-26": "Republic Day"}})
        r = at("2027-01-26 10:30")
        self.assertEqual((r["phase"], r["reason"], r["calendar_known"]),
                         ("closed", "the NSE is closed today (NSE holiday: Republic Day)", True))
        self.assertEqual(r["next_open"], "2027-01-27 09:15")

    def test_empty_data(self):
        empty = copy.deepcopy(DOC)
        res = empty["chart"]["result"][0]
        del res["timestamp"]
        res["indicators"] = {"quote": [{}]}
        r = at("2026-11-27 10:15", empty)
        self.assertEqual((r["status"], r["phase"]), ("no-data", "open"))
        r = at("2026-11-30 10:15")                                # Yahoo sent the past sessions only
        self.assertEqual(r["status"], "no-data")

    def test_yahoo_errors(self):
        bad = json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                              "description": "No data found, symbol may be delisted"}}})
        with self.assertRaises(entry.EntryError) as cm:
            entry.parse_chart(bad, "ZZZZ")
        self.assertIn("No data found", str(cm.exception))
        with self.assertRaises(entry.EntryError):
            entry.parse_chart("<html>", "HDFCBANK")


class Network(unittest.TestCase):
    """Yahoo is never called: _open_url and _sleep are swapped for fakes."""

    def setUp(self):
        self.calls, self.sleeps = [], []
        self._open, self._sleep = entry._open_url, entry._sleep
        entry._sleep = lambda s: self.sleeps.append(s)
        with open(HDFC) as fh:
            self.body = fh.read()

    def tearDown(self):
        entry._open_url, entry._sleep = self._open, self._sleep

    def answers(self, *codes):
        seq = list(codes)

        def fake(url, timeout=20):
            self.calls.append(url)
            code = seq.pop(0)
            if code == 200:
                return self.body
            raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b'{"chart":{"result":null,'
                                                                           b'"error":{"description":"No data found"}}}'))
        entry._open_url = fake

    def test_url_and_429_retry_once_after_a_pause(self):
        self.answers(429, 200)
        c = entry.get_chart("HDFCBANK", "5m", datetime.date(2026, 11, 27), today=datetime.date(2026, 11, 27))
        self.assertEqual(len(c["bars"]), 4401)
        self.assertEqual(self.calls, ["https://query2.finance.yahoo.com/v8/finance/chart/HDFCBANK.NS"
                                      "?range=1d&interval=5m"] * 2)
        self.assertEqual(self.sleeps, [entry.BACKOFF])

    def test_429_twice_falls_back_to_query1(self):
        self.answers(429, 429, 200)
        entry.get_chart("HDFCBANK", "5m", datetime.date(2026, 11, 27), today=datetime.date(2026, 11, 27))
        self.assertEqual([u.split("/")[2] for u in self.calls],
                         ["query2.finance.yahoo.com", "query2.finance.yahoo.com", "query1.finance.yahoo.com"])

    def test_5xx_falls_back_without_waiting(self):
        self.answers(503, 200)
        entry.get_chart("HDFCBANK", "5m", datetime.date(2026, 11, 27), today=datetime.date(2026, 11, 27))
        self.assertEqual(self.sleeps, [])
        self.assertIn("query1", self.calls[1])

    def test_still_busy_is_one_plain_error(self):
        self.answers(429, 429, 429, 429)
        code, out, err = run(["check", "HDFCBANK", "--now", "2026-11-27 10:15"])
        self.assertEqual(code, 1)
        self.assertIn("HTTP 429", err)
        self.assertNotIn("Traceback", err)

    def test_a_closed_day_does_not_ask_yahoo(self):
        self.answers()
        code, out, err = run(["check", "HDFCBANK", "--now", "2026-11-28 10:00"])
        self.assertEqual((code, self.calls), (1, []))
        self.assertIn("MARKET CLOSED  the NSE is closed today (weekend).", out)
        self.assertIn("Next NSE open: 2026-11-30 09:15 IST.", out)

    def test_unknown_symbol_404(self):
        self.answers(404)
        with self.assertRaises(entry.EntryError) as cm:
            entry.get_chart("ZZZZ", "5m", datetime.date(2026, 11, 27), today=datetime.date(2026, 11, 27))
        self.assertIn("No data found", str(cm.exception))

    def test_ranges_and_symbols(self):
        today = datetime.date(2026, 11, 27)
        self.assertEqual(entry.chart_range(today, today, "5m"), "1d")
        self.assertEqual(entry.chart_range(datetime.date(2026, 11, 26), today, "5m"), "5d")
        self.assertEqual(entry.chart_range(datetime.date(2026, 11, 2), today, "5m"), "1mo")
        self.assertEqual(entry.chart_range(datetime.date(2026, 10, 1), today, "5m"), "60d")
        with self.assertRaises(entry.EntryError):
            entry.chart_range(datetime.date(2026, 11, 2), today, "1m")
        self.assertIn("/chart/M%26M.NS?", entry.chart_path("m&m", "1d", "5m"))
        self.assertIn("/chart/BAJAJ-AUTO.NS?", entry.chart_path("BAJAJ-AUTO", "1d", "5m"))
        self.assertEqual(entry.plain_symbol("M&M.NS"), "M&M")


def live_provider(d, lag_until=None, calls=None):
    """Bars the way Yahoo serves them at `now`: closed bars final, the in-progress bar
    showing a spike to 865.00 (above the 864.45 high; the bar then closes under it), plus a live tick.
    lag_until: before this UTC time Yahoo's last trade lags 30 seconds behind."""
    base = chart(d)
    lo, hi = ts("2026-11-27 09:15"), ts("2026-11-27 15:30")
    day_bars = [b for b in base["bars"] if lo <= b["t"] < hi]

    def provider(now):
        if calls is not None:
            calls.append(now)
        nts = entry.ts_of(now)
        lagging = lag_until is not None and now < lag_until
        data_ts = nts - 30 if lagging else nts
        bars = []
        for b in day_bars:
            if b["t"] > data_ts:
                continue
            b = dict(b)
            if b["t"] + 300 > data_ts:
                b["c"], b["h"] = 865.00, max(b["h"], 865.00)
            bars.append(b)
        if data_ts % 300:
            bars.append({"t": data_ts, "o": 865.0, "h": 865.0, "l": 865.0, "c": 865.0, "v": 0})
        return {"symbol": "HDFCBANK", "meta": {}, "bars": bars, "prev_close": 862.0, "data_time": data_ts}
    return provider


def shift(d, days):
    """The same session moved by whole days (for a real day without a breakout, see Nov 23)."""
    d = copy.deepcopy(d)
    r = d["chart"]["result"][0]
    r["timestamp"] = [t + days * 86400 for t in r["timestamp"]]
    return d


class Watch(unittest.TestCase):
    OPTS = {"setup": "orb", "or_minutes": 15, "interval": "5m", "level": None, "min_volume_x": None, "cfg": None}

    def loop(self, provider, start, **kw):
        clock = entry.SimClock(ist(start))
        lines, fired = [], []
        code, res = entry.watch_loop(provider, clock.now, clock.sleep, lines.append, dict(self.OPTS),
                                     on_trigger=lambda r, now: fired.append((r, now)), **kw)
        return code, res, lines, fired, clock

    def test_fires_on_the_first_closed_bar_not_the_spike_in_progress(self):
        calls = []
        code, res, lines, fired, clock = self.loop(live_provider(DOC, calls=calls), "2026-11-27 10:02", every=60)
        self.assertEqual(code, 0)
        self.assertEqual(len(fired), 1)
        self.assertEqual((fired[0][0]["trigger"]["time"], fired[0][0]["trigger"]["price"]), ("10:10 AM", 865.8))
        # it looked at 10:02 (the 10:00 bar spiking to 865 in progress) and at 10:05:02 (it closed 863.30)
        self.assertEqual([entry.to_ist(c).strftime("%H:%M:%S") for c in calls], ["10:02:00", "10:05:02", "10:10:02"])
        text = "\n".join(lines)
        self.assertIn("10:00 bar  closed ₹863.30  ₹1.15 under ₹864.45", text)
        self.assertIn("10:05 bar  closed ₹865.80  TRIGGERED", text)
        self.assertEqual(text.count("TRIGGERED"), 1)

    def test_waits_for_yahoo_to_catch_up(self):
        calls = []
        code, res, lines, fired, clock = self.loop(live_provider(DOC, lag_until=ist("2026-11-27 10:10:30"),
                                                                 calls=calls), "2026-11-27 10:07", every=30)
        self.assertEqual(code, 0)
        times = [entry.to_ist(c).strftime("%H:%M:%S") for c in calls]
        self.assertEqual(times, ["10:07:00", "10:10:02", "10:10:32"])   # 10:10:02: Yahoo still at 10:09:32
        self.assertEqual(fired[0][0]["trigger"]["time"], "10:10 AM")

    def test_from_the_pre_open_prints_the_range_bar_by_bar(self):
        code, res, lines, fired, clock = self.loop(live_provider(DOC), "2026-11-27 09:00", every=30)
        self.assertEqual(code, 0)
        text = "\n".join(lines)
        self.assertEqual(lines[0], "09:00 IST  pre-open: watching from the first bar's close at 9:20.")
        self.assertIn(" 9:25 bar  closed ₹861.00  opening range set: high ₹864.45, low ₹858.00", text)
        self.assertEqual(sum(1 for x in lines if " bar  closed " in x), 11)    # 9:15 ... 10:05, one line each

    def test_a_computer_that_dozes_off_catches_up_when_it_wakes(self):
        class Dozing(entry.SimClock):
            naps = 0

            def sleep(self, seconds):
                entry.SimClock.sleep(self, seconds)
                self.naps += 1
                if self.naps == 3:                      # the laptop sleeps for 17 minutes mid-wait
                    self.t += datetime.timedelta(minutes=17)
        clock = Dozing(ist("2026-11-27 09:31"))
        calls, lines = [], []
        code, res = entry.watch_loop(live_provider(DOC, calls=calls), clock.now, clock.sleep, lines.append,
                                     dict(self.OPTS), every=30)
        self.assertEqual(code, 0)
        times = [entry.to_ist(c).strftime("%H:%M:%S") for c in calls]
        self.assertEqual(times[:2], ["09:31:00", "09:49:30"])   # straight after waking, not a long sleep later
        text = "\n".join(lines)
        for start in (" 9:30", " 9:35", " 9:40", " 9:45"):
            self.assertIn(start + " bar  closed", text)          # the bars it slept through, one line each
        self.assertEqual(res["trigger"]["time"], "10:10 AM")

    def test_expires_and_until(self):
        nov23 = shift(DOC, 4)                                     # Mon Nov 23's real bars moved onto Fri Nov 27
        code, res, lines, fired, clock = self.loop(live_provider(nov23), "2026-11-27 14:00", every=300)
        self.assertEqual(code, 1)
        self.assertEqual(res["status"], "expired")
        self.assertEqual(fired, [])
        self.assertEqual(entry.to_ist(clock.now()).strftime("%H:%M"), "14:30")
        code, res, lines, fired, clock = self.loop(live_provider(nov23), "2026-11-27 10:30", every=300,
                                                   until=DT(2026, 11, 27, 11, 0))
        self.assertEqual(code, 1)
        self.assertIn("--until 11:00", lines[-1])

    def test_closed_day_and_repeated_errors(self):
        code, _, lines, _, _ = self.loop(live_provider(DOC), "2026-11-28 10:00")
        self.assertEqual(code, 1)
        self.assertEqual(lines[0], "2026-11-28: the NSE is closed today (weekend). Nothing to watch. "
                                   "Next NSE open: 2026-11-30 09:15 IST.")

        def broken(now):
            raise entry.EntryError("Yahoo did not answer")
        code, _, lines, _, _ = self.loop(broken, "2026-11-27 10:00", every=30)
        self.assertEqual(code, 1)
        self.assertIn("Stopping after 5 failed reads", lines[-1])


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)
        entry.load_holidays({})

    def test_check_write_is_the_contract_shape(self):
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 10:10", "--write"])
        self.assertEqual(code, 0)
        self.assertIn("TRIGGERED 10:10 AM IST at ₹865.80", text)
        self.assertIn("/trader-exit", text)
        with open(os.path.join("trader", "entry.json"), encoding="utf-8") as fh:
            e = json.load(fh)
        self.assertEqual(e, {"created_by": "trader-entry", "symbol": "HDFCBANK", "setup": "orb", "side": "buy",
                             "date": "2026-11-27", "status": "triggered", "time": "10:10 AM", "bar_start": "10:05",
                             "bar_index": 10, "price": 865.8, "level": 864.45, "interval": "5m",
                             "opening_range": {"high": 864.45, "low": 858.0, "minutes": 15}, "source": "yahoo",
                             "exchange": "NSE", "currency": "INR", "checked_at": "2026-11-27T04:40:00Z",
                             "reason": "the 10:05 bar closed above the range high"})

    def test_check_waiting_json_and_exit_codes(self):
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 10:08", "--json"])
        self.assertEqual(code, 1)
        r = json.loads(text)
        self.assertEqual(r["status"], "waiting")
        self.assertNotIn("_bars", r)
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 10:08", "--write",
                             "e.json"])
        with open("e.json") as fh:
            self.assertEqual(json.load(fh)["status"], "waiting")
        self.assertIn("still forming (₹865.80 so far, closes 10:10 AM)", text)

    def test_offline_file_read_as_of_its_own_time(self):
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--json"])
        r = json.loads(text)
        self.assertEqual((r["now"], r["status"], r["phase"]), ("2026-11-27 15:29:10", "triggered", "open"))

    def test_offline_gz_folder_and_mismatch(self):
        os.mkdir("charts")
        with open(HDFC, "rb") as src, gzip.open(os.path.join("charts", "HDFCBANK.json.gz"), "wb") as dst:
            dst.write(src.read())
        code, text, _ = run(["check", "hdfcbank", "--offline", "charts", "--now", "2026-11-27 10:15"])
        self.assertEqual(code, 0)
        code, _, err = run(["check", "SBIN", "--offline", HDFC])
        self.assertEqual(code, 1)
        self.assertIn("holds HDFCBANK, not SBIN", err)

    def test_longs_only_and_flag_errors(self):
        code, _, err = run(["check", "HDFCBANK", "--offline", HDFC, "--side", "short"])
        self.assertEqual(code, 1)
        self.assertIn("longs only", err)
        code, _, err = run(["check", "HDFCBANK", "--offline", HDFC, "--level", "800"])
        self.assertIn("--level is for --setup level", err)
        code, _, err = run(["check", "HDFCBANK", "--offline", HDFC, "--setup", "level"])
        self.assertIn("needs --level", err)

    def test_config_is_read(self):
        os.mkdir("trader")
        with open(os.path.join("trader", "config.json"), "w") as fh:
            json.dump({"no_entries_after": "10:05"}, fh)
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 10:15"])
        self.assertEqual(code, 1)
        self.assertIn("EXPIRED", text)
        with open(os.path.join("trader", "config.json"), "w") as fh:
            json.dump({"holidays": {"2026-11-27": "test holiday"}}, fh)
        code, text, _ = run(["check", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 10:15"])
        self.assertIn("MARKET CLOSED  the NSE is closed today (NSE holiday: test holiday).", text)
        with open(os.path.join("trader", "config.json"), "w") as fh:
            fh.write("{nope")
        code, _, err = run(["check", "HDFCBANK", "--offline", HDFC])
        self.assertIn("not valid JSON", err)

    def test_watch_replays_the_file_and_writes_the_entry(self):
        code, text, _ = run(["watch", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 09:35", "--every", "30"])
        self.assertEqual(code, 0)
        self.assertIn("10:05 bar  closed ₹865.80  TRIGGERED", text)
        with open(os.path.join("trader", "entry.json")) as fh:
            self.assertEqual(json.load(fh)["bar_index"], 10)
        code, text, _ = run(["watch", "HDFCBANK", "--offline", HDFC, "--now", "2026-11-27 09:35", "--until", "09:50",
                             "--out", "x.json"])
        self.assertEqual(code, 1)
        self.assertFalse(os.path.exists("x.json"))

    def test_watchlist(self):
        os.mkdir("charts")
        shutil.copy(HDFC, os.path.join("charts", "HDFCBANK.json"))
        shutil.copy(SBIN, os.path.join("charts", "SBIN.NS.json"))
        shutil.copy(DEMO, os.path.join("charts", "DEMO.json"))
        os.mkdir("trader")
        with open(os.path.join("trader", "watchlist.json"), "w") as fh:
            json.dump({"created_by": "trader-scanner", "hits": [
                {"symbol": "SBIN", "setups": ["orb"]}, {"symbol": "HDFCBANK", "setups": ["orb"]},
                {"symbol": "ZZZZ", "setups": ["orb"]}, {"symbol": "DEMO", "setups": ["orb"]}]}, fh)
        code, text, _ = run(["watchlist", "--offline", "charts", "--now", "2026-11-27 10:15"])
        self.assertEqual(code, 0)
        rows = text.splitlines()
        self.assertEqual(rows[1], "SBIN         triggered  9:40 AM   ₹1,142.50    ₹1,141.35    "
                                  "₹1,140.75    -0.05%")
        self.assertTrue(rows[2].startswith("HDFCBANK     triggered  10:10 AM  ₹865.80      ₹864.45"), rows[2])
        self.assertIn("ZZZZ         error: no offline file", rows[3])
        self.assertIn("DEMO         error: DEMO has 1m bars", rows[4])
        self.assertIn("2 of 4 triggered", text)
        code, text, _ = run(["watchlist", "--offline", "charts", "--now", "2026-11-27 09:36", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(text)[0]["result"]["status"], "waiting")
        code, _, err = run(["watchlist", "--watchlist", "missing.json"])
        self.assertIn("run /trader-scanner first", err)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-entry", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-entry\n"))
        self.assertGreater(len(text.splitlines()), 60)
        self.assertTrue(text.endswith(SAFETY), "the shared NSE Safety block must end the file")
        low = " ".join(text.lower().split())
        for must in ("bar by bar", "can lag", "day trading loses most people money", "/trader-exit", "longs only",
                     "in the background", "/loop", "nothing was placed", "10:10 am", "₹865.80", "bar 10",
                     "ist", "9:15", "cm_get_stock_quote", "nse holiday", "muhurat", "next open"):
            self.assertIn(must, low, must)
        for never in ("\u2014", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york"):
            self.assertNotIn(never, low, never)


if __name__ == "__main__":
    unittest.main()
