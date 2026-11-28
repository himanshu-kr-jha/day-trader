"""trader-timemachine tests on real NSE data: tests/fixtures/nse/<SYM>.NS-5m-60d.json
(Yahoo v8 chart, range=60d interval=5m, sessions 2026-08-31 to 2026-11-27, fetched
after Friday's close). The plan is SBIN's real opening-range breakout of Friday
2026-11-27 as trader-exit writes it: range 1,131.95 to 1,141.35, entry 1,142.50 at
9:40 AM IST (bar 4), stop 1,136.60 (the midpoint 1,136.65 down to the 0.10 tick),
1R target 1,148.40. --now is pinned to 09:45 IST that morning, so the entry day's
later bars are not complete yet and only past sessions feed the pool."""

import hashlib
import io
import json
import os
import random
import shutil
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX, ROOT

tm = load("trader-timemachine", "timemachine")

NSE = os.path.join(FIX, "nse")
SBIN = os.path.join(NSE, "SBIN.NS-5m-60d.json")
RELIANCE = os.path.join(NSE, "RELIANCE.NS-5m-60d.json")
with open(SBIN, encoding="utf-8") as _fh:
    TEXT = _fh.read()
with open(RELIANCE, encoding="utf-8") as _fh:
    REL_TEXT = _fh.read()
NOW = "2026-11-27 09:45"
NOW_UTC = tm.parse_now(NOW)

# trader/plan.json for SBIN 2026-11-27, exactly as trader-exit writes it
PLAN = {"created_by": "trader-exit", "symbol": "SBIN", "side": "buy", "date": "2026-11-27", "setup": "orb",
        "entry": 1142.5, "entry_time": "9:40 AM", "entry_bar": 4, "interval": "5m",
        "opening_range": {"high": 1141.35, "low": 1131.95, "minutes": 15},
        "stop": 1136.6, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
        "target": 1148.4, "target_r": 1.0, "target_label": "1R (one times the risk)",
        "risk_per_share": 5.9, "reward_risk": 1.0, "flat_by": "15:10", "tick_size": 0.1,
        "stop_detail": "(₹1,141.35 + ₹1,131.95) / 2 = ₹1,136.65, rounded down to the ₹0.10 tick",
        "created_at": "2026-11-27T04:11:00Z",
        "note": "A stop is a plan, not a guarantee: a gap or a fast market can fill past it."}

# fingerprints of the seed-19 run on the fixture: any change to the draws, the pool or the rules shows here
BANDS = "ee0f988cf20659d2"
PATHS = "9561a24083980b50"
TRADES = "edfdecfdaa6a3dad"
HIST = {"lo": 1116.11, "hi": 1169.03,
        "bins": [118, 95, 164, 203, 270, 375, 477, 548, 674, 723, 761, 813, 798, 708, 682, 544, 473, 437,
                 323, 236, 174, 119, 86, 50]}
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


def sha(x):
    return hashlib.sha256(json.dumps(x).encode("utf-8")).hexdigest()[:16]


def plan(**kw):
    raw = dict(PLAN)
    raw.update(kw)
    return tm.normalize_plan(raw)


def machine(p=None, text=TEXT, now=NOW_UTC, **kw):
    return tm.time_machine(text, p or plan(), now, **kw)


def edited(fn, text=TEXT):
    """The fixture's chart JSON, changed by fn(result), back as text."""
    doc = json.loads(text)
    fn(doc["chart"]["result"][0])
    return json.dumps(doc)


def keep_bars(result, keep):
    """Keep only the bars where keep(ts) is true."""
    q = result["indicators"]["quote"][0]
    idx = [i for i, ts in enumerate(result["timestamp"]) if keep(ts)]
    result["timestamp"] = [result["timestamp"][i] for i in idx]
    for k in q:
        q[k] = [q[k][i] for i in idx]


def ist(ts):
    return tm.to_ist(tm.utc_of(ts))


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = tm.main(argv)
    return code, out.getvalue(), err.getvalue()


class SbinBreakout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.doc = machine()

    def test_the_odds(self):
        m = self.doc["mc"]
        self.assertEqual((m["replays"], m["seed"], m["window"], m["until"]), (10000, 19, 2, "15:15"))
        self.assertEqual(m["pool_sessions"], 58)                  # 60 sessions less the entry day and 2026-10-15
        self.assertEqual(m["bars_left"], 67)                      # 9:40 AM to 3:15 PM
        self.assertEqual((m["pool_from"], m["pool_to"]), ("2026-08-31", "2026-11-26"))
        self.assertEqual(m["p_target"], 0.469)
        self.assertEqual(m["p_stop"], 0.5107)
        self.assertEqual(m["p_neither"], 0.0203)
        self.assertEqual(m["p_green"], 0.4792)
        self.assertEqual(m["median_close"], 1141.85)
        self.assertEqual(m["p5_close"], 1123.59)
        self.assertEqual(m["p95_close"], 1160.5)
        self.assertEqual(m["avg_R"], -0.042)
        self.assertEqual(m["r_at_target"], 1.0)

    def test_the_seeded_run_is_pinned(self):
        m = self.doc["mc"]
        self.assertEqual(sha(m["bands"]), BANDS)
        self.assertEqual(len(m["sample_paths"]), 160)
        self.assertEqual(sha(m["sample_paths"]), PATHS)
        self.assertEqual(m["hist"], HIST)
        self.assertEqual(m["bands"][-1], [1123.82, 1134.28, 1141.81, 1149.73, 1160.8])

    def test_the_history_replay(self):
        h = self.doc["history"]
        self.assertEqual((h["sessions"], h["triggered"]), (58, 36))
        self.assertEqual((h["target"], h["stop"], h["close"], h["green"]), (12, 16, 8, 18))
        self.assertEqual(h["avg_R"], -0.063)
        self.assertEqual(h["rule"], {"setup": "orb", "or_minutes": 15, "stop_rule": "or_mid", "target_r": 1.0})
        slim = [{"date": t["date"], "entry": t["entry"], "outcome": t["outcome"], "R": t["R"]} for t in h["trades"]]
        self.assertEqual(sha(slim), TRADES)
        first = h["trades"][0]
        self.assertEqual((first["date"], first["time"], first["entry"], first["stop"], first["target"],
                          first["outcome"]), ("2026-08-31", "1:15 PM", 1042.4, 1039.5, 1045.3, "target"))
        for t in h["trades"]:                                     # every stop and target sits on the 0.10 tick
            self.assertAlmostEqual(t["stop"] * 10, round(t["stop"] * 10), places=6)
            self.assertAlmostEqual(t["target"] * 10, round(t["target"] * 10), places=6)

    def test_the_verdict_says_coin_flip(self):
        self.assertEqual(self.doc["verdict"], "Close to a coin flip: target first 46.9 % vs stop first 51.1 %.")
        gap, share, even = tm.lean(self.doc["mc"])
        self.assertEqual((round(share, 3), even), (0.479, 0.5))
        self.assertEqual(self.doc["verdict_notes"], [])

    def test_bands_start_at_the_entry(self):
        m = self.doc["mc"]
        self.assertEqual(m["bands"][0], [1142.5] * 5)
        self.assertEqual(len(m["bands"]), 68)
        self.assertEqual((m["band_times"][0], m["band_times"][-1], len(m["band_times"])), ("09:40", "15:15", 68))
        self.assertTrue(all(p[0] == 1142.5 and len(p) == 68 for p in m["sample_paths"]))

    def test_the_plan_is_carried_through(self):
        p = self.doc["plan"]
        self.assertEqual((p["symbol"], p["entry"], p["stop"], p["target"], p["entry_bar"], p["entry_time"]),
                         ("SBIN", 1142.5, 1136.6, 1148.4, 4, "9:40 AM"))
        self.assertEqual((p["risk_per_share"], p["target_r"], p["flat_by"], p["tick_size"]), (5.9, 1.0, "15:10", 0.1))
        self.assertEqual(self.doc["warnings"], [])
        self.assertEqual(self.doc["data"]["symbol"], "SBIN.NS")
        self.assertEqual(self.doc["data"]["last_bar"], "2026-11-27 09:40 IST")
        self.assertEqual(self.doc["data"]["short_sessions_left_out"], [{"date": "2026-10-15", "bars": 69}])

    def test_the_text_report(self):
        text = "\n".join(tm.report(self.doc))
        for line in ("SBIN buy (NSE), Friday 2026-11-27: entry ₹1,142.50 at 9:40 AM IST (bar 4), stop "
                     "₹1,136.60, target ₹1,148.40 (1R, risk ₹5.90 a share).",
                     "10,000 replays", "9:40 AM to 3:15 PM IST (67 five-minute bars)", "seed 19", "58 full sessions",
                     "target first   46.9 %", "stop first     51.1 %", "neither        2.0 %    still open at 3:15 PM",
                     "green          47.9 %", "median ₹1,141.85, 90 % of replays between ₹1,123.59 and "
                     "₹1,160.50", "Average R: -0.042", "before charges",
                     "fired 36 times: 12 target, 16 stop, 8 neither. Average R -0.063",
                     "Close to a coin flip: target first 46.9 % vs stop first 51.1 %.",
                     "Left out 1 short session(s) (gaps in the data): 2026-10-15.", "not a prediction", "--seed 19"):
            self.assertIn(line, text)
        for word in ("profit", "P&L", "guarantee", "real time", "tick by tick", "$", " ET", "New York"):
            self.assertNotIn(word, text)


class RelianceTwoR(unittest.TestCase):
    def test_replays_and_history_disagree(self):
        # RELIANCE 2026-11-26: range 1,362.00 to 1,373.80, entry 1,374.00 at 10:35 AM (bar 15),
        # stop 1,367.90 (the midpoint, already on the tick), 2R target 1,386.20, replayed the day after
        p = tm.normalize_plan(dict(PLAN, symbol="RELIANCE", date="2026-11-26", entry=1374.0, entry_time="10:35 AM",
                                   entry_bar=15, stop=1367.9, target=1386.2, opening_range={"minutes": 15}))
        doc = machine(p, text=REL_TEXT, now=tm.parse_now("2026-11-28 12:00"), until="15:10")
        m, h = doc["mc"], doc["history"]
        self.assertEqual((m["pool_sessions"], m["bars_left"], m["r_at_target"]), (57, 55, 2.0))
        self.assertEqual((m["p_target"], m["p_stop"], m["p_neither"], m["avg_R"]), (0.2189, 0.6079, 0.1732, -0.08))
        self.assertEqual(doc["verdict"], "Leans toward the stop: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 26 % (target first 21.9 % vs stop "
                                         "first 60.8 %).")
        self.assertEqual((h["triggered"], h["target"], h["stop"], h["close"], h["avg_R"]), (34, 11, 15, 8, 0.227))
        self.assertEqual(h["rule"]["stop_rule"], "or_mid")


class Seeds(unittest.TestCase):
    def test_same_seed_same_numbers(self):
        a = machine(replays=2000, seed=5)["mc"]
        b = machine(replays=2000, seed=5)["mc"]
        self.assertEqual(a, b)

    def test_another_seed_gives_other_numbers(self):
        m = machine(seed=7)["mc"]
        self.assertNotEqual((m["p_target"], m["p_stop"], m["median_close"]), (0.469, 0.5107, 1141.85))
        self.assertAlmostEqual(m["p_target"] + m["p_stop"] + m["p_neither"], 1.0, places=6)
        self.assertNotEqual(sha(m["bands"]), BANDS)

    def test_the_draws_are_stable_across_pythons(self):
        # random.Random(seed), randint and choice are stable since Python 3.2; the pinned numbers above
        # are the real proof, this pins the first draws so a failure points at the RNG
        r = random.Random(19)
        self.assertEqual([r.randint(-2, 2) for _ in range(8)], [-2, 2, -2, 2, -1, 1, 0, 2])
        self.assertEqual(r.choice(range(59)), 18)

    def test_window_and_replays(self):
        a = machine(replays=500, window=0)["mc"]
        self.assertEqual((a["replays"], a["window"]), (500, 0))
        self.assertNotEqual(a["bands"], machine(replays=500)["mc"]["bands"])
        with self.assertRaises(tm.TMError):
            machine(replays=0)
        with self.assertRaises(tm.TMError):
            machine(window=11)


class Bars(unittest.TestCase):
    def setUp(self):
        self.result = tm.chart_result(TEXT, "SBIN")

    def test_what_is_dropped(self):
        meta, bars, dropped = tm.parse_bars(self.result, NOW_UTC)
        # Yahoo's NSE feed: the 15:20 bar is empty every day, so is the 15:25 bar on 28 of the 60 days,
        # plus 3 bars of 2026-10-15 and a few 15:15 bars; the 15:15 and 15:25 bars it does have are dropped
        self.assertEqual(dropped, {"no_price": 101, "off_grid": 0, "not_complete": 66, "outside_hours": 0,
                                   "after_15_15": 82, "closed_day": 0})
        last = bars[-1]
        self.assertEqual((last["date"], last["start"], last["slot"]), ("2026-11-27", "09:40", 5))
        self.assertEqual(max(b["slot"] for b in bars), tm.REPLAY_BARS - 1)
        self.assertEqual({b["start"] for b in bars if b["slot"] == 71}, {"15:10"})
        # with the real clock (any time later) the data's own time ends at the 15:29 close
        self.assertEqual(tm.parse_bars(self.result, tm.parse_now(None))[1][-1]["start"], "15:10")
        entry = [b for b in bars if b["date"] == "2026-11-27" and b["slot"] == 4][0]
        self.assertEqual((entry["start"], entry["c"]), ("09:35", 1142.5))

    def test_now_pins_the_clock(self):
        bars = tm.parse_bars(self.result, tm.parse_now("2026-11-27 09:39"))[1]
        today = [b for b in bars if b["date"] == "2026-11-27"]
        self.assertEqual(len(today), 4)
        with self.assertRaises(tm.TMError) as cm:
            machine(now=tm.parse_now("2026-11-27 09:39"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("09:30 bar", str(cm.exception))
        self.assertEqual(machine(now=tm.parse_now("2026-11-27 09:40"), replays=200)["mc"]["pool_sessions"], 58)

    def test_ist_is_a_fixed_offset(self):
        stamps = [1788146400,   # 2026-08-31 03:20Z = 08:50 IST, before the open
                  1788147900,   # 2026-08-31 03:45Z = 09:15 IST
                  1795751100,   # 2026-11-27 03:45Z = 09:15 IST, no clock change in between
                  1795773300]   # 2026-11-27 09:55Z = 15:25 IST, Yahoo's closing-price print
        res = {"meta": {"symbol": "X.NS"}, "timestamp": stamps,
               "indicators": {"quote": [{"open": [1] * 4, "high": [1] * 4, "low": [1] * 4, "close": [1] * 4,
                                         "volume": [0] * 4}]}}
        meta, bars, dropped = tm.parse_bars(res, tm.parse_now("2026-11-28T00:00Z"))
        self.assertEqual([(b["date"], b["start"], b["slot"]) for b in bars],
                         [("2026-08-31", "09:15", 0), ("2026-11-27", "09:15", 0)])
        self.assertEqual((dropped["outside_hours"], dropped["after_15_15"]), (1, 1))
        self.assertEqual(tm.parse_now("2026-06-01 09:15"), tm.datetime.datetime(2026, 6, 1, 3, 45))
        self.assertEqual(tm.parse_now("2026-12-01 09:15 IST"), tm.datetime.datetime(2026, 12, 1, 3, 45))

    def test_a_gap_is_left_out(self):
        self.assertEqual(machine(replays=200)["data"]["short_sessions_left_out"], [{"date": "2026-10-15", "bars": 69}])

        def hole(res):  # lose SBIN's 12:00 bar of 2026-09-01
            q = res["indicators"]["quote"][0]
            i = [n for n, ts in enumerate(res["timestamp"])
                 if ist(ts).strftime("%Y-%m-%d %H:%M") == "2026-09-01 12:00"][0]
            q["close"][i] = None
        doc = machine(text=edited(hole), replays=300)
        self.assertEqual(doc["mc"]["pool_sessions"], 57)
        self.assertEqual(doc["data"]["short_sessions_left_out"], [{"date": "2026-09-01", "bars": 71},
                                                                  {"date": "2026-10-15", "bars": 69}])
        self.assertEqual(doc["history"]["sessions"], 57)
        self.assertNotIn("2026-09-01", [t["date"] for t in doc["history"]["trades"]])
        self.assertIn("Left out 2 short session", "\n".join(tm.report(doc)))

    def test_weekend_and_holiday_bars_are_dropped(self):
        # a Muhurat-style session on Sunday 2026-11-08 and bars on the Gurpurb holiday never reach the pool
        def extra(res):
            q = res["indicators"]["quote"][0]
            src = [n for n, ts in enumerate(res["timestamp"]) if ist(ts).date().isoformat() == "2026-11-26"]
            for day, shift in (("2026-11-08", 18), ("2026-11-24", 2)):
                for n in src:
                    res["timestamp"].append(res["timestamp"][n] - shift * 86400)
                    for k in q:
                        q[k].append(q[k][n])
        doc = machine(text=edited(extra), replays=200)
        self.assertEqual(doc["mc"]["pool_sessions"], 58)
        self.assertEqual(doc["data"]["dropped"]["closed_day"], 148)      # 2 x the 74 priced bars of 2026-11-26
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-11-24"), replays=10)
        self.assertIn("2026-11-24 is an NSE holiday (Prakash Gurpurb Sri Guru Nanak Dev)", str(cm.exception))
        self.assertIn("Muhurat trading is not supported", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-11-28"), replays=10)
        self.assertIn("a Saturday", str(cm.exception))

    def test_an_unknown_holiday_year_warns_once(self):
        tm._warned.discard(2027)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertIsNone(tm.closed_reason("2027-01-26"))
            tm.closed_reason("2027-02-01")
        self.assertEqual(err.getvalue(), 'warning: NSE holiday list for 2027 is not loaded; add it to '
                                         'trader/config.json "holidays"\n')
        cfg = {"holidays": {"2027-01-26": "Republic Day"}}
        self.assertEqual(tm.closed_reason("2027-01-26", cfg), "an NSE holiday (Republic Day)")
        self.assertEqual(len(tm.NSE_HOLIDAYS), 15)

    def test_empty_and_broken_data(self):
        empty = json.dumps({"chart": {"result": [{"meta": {"symbol": "SBIN.NS"}, "timestamp": [],
                                                  "indicators": {"quote": [{}]}}], "error": None}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=empty)
        self.assertIn("no complete 5-minute bars", str(cm.exception))
        gone = json.dumps({"chart": {"result": None, "error": {"code": "Not Found",
                                                               "description": "No data found, symbol may be delisted"}}})
        with self.assertRaises(tm.TMError) as cm:
            machine(text=gone)
        self.assertIn("No data found", str(cm.exception))
        with self.assertRaises(tm.TMError):
            machine(text="<html>rate limited</html>")

    def test_fewer_than_20_sessions_is_refused(self):
        def trim(res):
            keep_bars(res, lambda ts: ist(ts).date().isoformat() >= "2026-10-29")
        with self.assertRaises(tm.TMError) as cm:
            machine(text=edited(trim))
        self.assertIn("only 19 full session(s)", str(cm.exception))
        self.assertIn("at least 20", str(cm.exception))

        def twenty(res):
            keep_bars(res, lambda ts: ist(ts).date().isoformat() >= "2026-10-28")
        self.assertEqual(machine(text=edited(twenty), replays=200)["mc"]["pool_sessions"], 20)

    def test_the_data_must_be_the_plans_symbol(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(symbol="INFY"))
        self.assertIn("data is for SBIN.NS but the plan is for INFY.NS", str(cm.exception))


class Plans(unittest.TestCase):
    def test_an_entry_not_in_the_data_is_refused(self):
        with self.assertRaises(tm.TMError) as cm:
            machine(plan(date="2026-11-30"))
        self.assertIn("not in the data", str(cm.exception))
        self.assertIn("no bars for that day", str(cm.exception))
        with self.assertRaises(tm.TMError) as cm:      # 09:45 has not closed in this data yet
            machine(plan(entry_time="9:50 AM", entry_bar=None))
        self.assertIn("not in the data", str(cm.exception))

    def test_plan_checks(self):
        cases = [
            (dict(entry_time="9:42 AM", entry_bar=None), "5-minute grid"),
            (dict(entry_time="3:15 PM", entry_bar=None), "between 9:20 AM and 3:10 PM IST"),
            (dict(entry_time="9:15 AM", entry_bar=None), "between 9:20 AM and 3:10 PM IST"),
            (dict(entry_bar=5), "disagrees with itself"),
            (dict(entry_time=None, entry_bar=None), "entry_time"),
            (dict(interval="1m"), "7 days of 1-min bars"),
            (dict(stop=1143.0), "stop < entry < target"),
            (dict(side="sell"), "longs only"),
            (dict(side="short"), "longs only"),
            (dict(symbol=""), "NSE symbol"),
            (dict(symbol="SBIN;X"), "NSE symbol"),
            (dict(entry="abc"), "number for entry"),
            (dict(date="27 Nov"), "date like"),
            (dict(opening_range={"minutes": 7}), "multiple of 5"),
        ]
        for change, words in cases:
            with self.assertRaises(tm.TMError, msg=change) as cm:
                plan(**change)
            self.assertIn(words, str(cm.exception), change)
        self.assertEqual(plan(symbol="m&m")["symbol"], "M&M")
        self.assertEqual(plan(symbol="SBIN.NS")["symbol"], "SBIN")
        self.assertEqual(plan(symbol="BAJAJ-AUTO")["symbol"], "BAJAJ-AUTO")

    def test_entry_bar_or_entry_time_alone(self):
        self.assertEqual(plan(entry_time=None)["entry_time"], "9:40 AM")
        self.assertEqual(plan(entry_bar=None)["entry_bar"], 4)
        self.assertEqual(plan(entry_time="09:40", entry_bar=None)["entry_bar"], 4)
        self.assertEqual(plan(entry_time="9:40am", entry_bar=None)["entry_bar"], 4)
        self.assertEqual(plan(entry_time="3:10", entry_bar=None)["entry_bar"], 70)   # a bare 3 o'clock is p.m.

    def test_until_cuts_the_replay(self):
        doc = machine(until="15:10", replays=500)
        m = doc["mc"]
        self.assertEqual((m["until"], m["bars_left"], m["band_times"][-1]), ("15:10", 66, "15:10"))
        self.assertIn("still open at 3:10 PM", "\n".join(tm.report(doc)))
        self.assertEqual(machine(until="3:10 PM", replays=500)["mc"], m)
        for bad, words in (("9:40 AM", "nothing to replay"), ("15:30", "no later than 3:15 PM IST"),
                           ("15:20", "not real trading bars"), ("15:12", "5-minute grid"), ("noon", "IST time")):
            with self.assertRaises(tm.TMError) as cm:
                machine(until=bad, replays=10)
            self.assertIn(words, str(cm.exception), bad)

    def test_an_entry_outside_its_bar_is_flagged(self):
        doc = machine(plan(entry=1150.0, stop=1144.0, target=1156.0), replays=200)
        self.assertIn("outside that bar's range", doc["warnings"][0])

    def test_stops_and_targets_on_the_tick(self):
        self.assertEqual(tm.tick_down(1136.65, 0.1), 1136.6)
        self.assertEqual(tm.tick_down(1136.6, 0.1), 1136.6)
        self.assertEqual(tm.tick_down(1131.949951171875, 0.1), 1131.9)
        self.assertEqual(tm.tick_down(850.87, 0.05), 850.85)
        self.assertEqual(tm.tick_round(1151.35, 0.1), 1151.4)
        self.assertEqual(tm.tick_round(1148.44, 0.1), 1148.4)
        for price, tick in ((249.99, 0.01), (250, 0.05), (1142.5, 0.1), (5000, 0.5), (12000, 1.0), (30000, 5.0)):
            self.assertEqual(tm.tick_for(price), tick, price)
        self.assertEqual(tm.tick_for(1142.5, "SBIN", {"tick_size": {"SBIN": 0.05}}), 0.05)
        # a plan without tick_size takes the config's, then the slab
        doc = machine(plan(tick_size=None), replays=100, cfg={"tick_size": {"SBIN": 0.05}})
        self.assertEqual(doc["plan"]["tick_size"], 0.05)
        self.assertEqual(machine(plan(tick_size=None), replays=100)["plan"]["tick_size"], 0.1)

    def test_the_stop_rule_is_worked_out_when_not_given(self):
        rule = machine(plan(stop_rule=None), replays=100)["history"]["rule"]
        self.assertEqual(rule["stop_rule"], "or_mid")
        rule = machine(plan(stop_rule=None, stop=1131.9, target=1153.1), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["target_r"]), ("or_low", 1.0))
        rule = machine(plan(stop_rule="atr", stop=1135.0, target=1157.5), replays=100)["history"]["rule"]
        self.assertEqual((rule["stop_rule"], rule["stop_pct"], rule["target_r"]), ("pct", 0.6565, 2.0))

    def test_a_setup_other_than_orb_skips_the_history(self):
        doc = machine(plan(setup="level"), replays=200)
        self.assertIsNone(doc["history"]["rule"])
        self.assertIn("orb", doc["history"]["note"])
        self.assertEqual(doc["mc"]["pool_sessions"], 58)
        self.assertIn("History: skipped", "\n".join(tm.report(doc)))

    def test_the_verdict_thresholds_at_1r(self):
        # 1R: the target's share of the replays that hit one side against 50 %
        self.assertTrue(tm.verdict({"p_target": 0.30, "p_stop": 0.26}).startswith("Close to a coin flip"))
        self.assertTrue(tm.verdict({"p_target": 0.40, "p_stop": 0.30}).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict({"p_target": 0.20, "p_stop": 0.30}).startswith("Leans toward the stop"))
        self.assertTrue(tm.verdict({"p_target": 0.60, "p_stop": 0.30}).startswith("Strongly toward the target"))
        self.assertEqual(tm.verdict({"p_target": 0.10, "p_stop": 0.60, "r_at_target": 1.0}),
                         "Strongly toward the stop: target first 10.0 % vs stop first 60.0 %.")
        self.assertEqual(tm.verdict({"p_target": 0.0, "p_stop": 0.0, "until": "15:10"}),
                         "No replay reached the target or the stop by 3:10 PM: the price at 3:10 PM decides every one.")
        self.assertEqual(tm.verdict_notes({"p_target": 0.30, "p_stop": 0.26, "p_neither": 0.44, "until": "15:10"}),
                         ["44.0 % of the replays hit neither by 3:10 PM; the price at 3:10 PM decides those."])

    def test_a_2r_target_is_judged_against_its_break_even(self):
        mc = {"p_target": 0.241, "p_stop": 0.505, "p_neither": 0.254, "r_at_target": 2.0, "avg_R": 0.095}
        self.assertEqual(tm.verdict(mc), "Close to break-even: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 32 % (target first 24.1 % vs stop "
                                         "first 50.5 %).")
        self.assertEqual(tm.verdict_notes(mc), [])
        lean = dict(mc, p_target=0.15, p_stop=0.55)
        self.assertTrue(tm.verdict(lean).startswith("Leans toward the stop: at 2R the target has to come first in "
                                                    "33 % of the replays that hit one side; it did in 21 %"))
        self.assertEqual(tm.verdict_notes(lean), ["Average R is +0.095 all the same: the replays that hit neither "
                                                  "pull it the other way."])
        self.assertTrue(tm.verdict(dict(mc, p_target=0.30, p_stop=0.40)).startswith("Leans toward the target"))
        self.assertTrue(tm.verdict(dict(mc, p_target=0.40, p_stop=0.40)).startswith("Strongly toward the target"))
        self.assertIn("at 1.5R the target has to come first in 40 %", tm.verdict(dict(mc, r_at_target=1.5)))

    def test_2r_on_the_fixture_leans_toward_the_stop(self):
        # the same SBIN entry and stop with the default 2R target 1,154.30
        doc = machine(plan(target=1154.3))
        m = doc["mc"]
        self.assertEqual((m["r_at_target"], m["p_target"], m["p_stop"], m["p_neither"], m["avg_R"]),
                         (2.0, 0.2329, 0.6169, 0.1502, -0.076))
        self.assertEqual(doc["verdict"], "Leans toward the stop: at 2R the target has to come first in 33 % of the "
                                         "replays that hit one side; it did in 27 % (target first 23.3 % vs stop "
                                         "first 61.7 %).")
        self.assertEqual(doc["verdict_notes"], [])


class Network(unittest.TestCase):
    def setUp(self):
        self.calls, self.sleeps = [], []
        self._get, self._sleep = tm._get, tm._sleep
        tm._sleep = self.sleeps.append

    def tearDown(self):
        tm._get, tm._sleep = self._get, self._sleep

    def answer(self, codes):
        codes = list(codes)

        def fake(url, timeout=20):
            self.calls.append(url.split(".finance")[0].split("//")[1])
            code = codes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(url, code, "x", {}, io.BytesIO(b""))
            return TEXT
        tm._get = fake

    def test_url_and_user_agent(self):
        self.assertEqual(tm.chart_url("sbin"),
                         "https://query2.finance.yahoo.com/v8/finance/chart/SBIN.NS?range=60d&interval=5m")
        self.assertIn("/chart/M%26M.NS?", tm.chart_url("M&M", "query1"))
        self.assertIn("/chart/BAJAJ-AUTO.NS?", tm.chart_url("bajaj-auto"))
        self.assertEqual(tm.UA, "Mozilla/5.0 (compatible; day-trader-skill/2.0; "
                                "+https://github.com/Jakeschincariol/day-trader-skill)")

    def test_429_waits_retries_then_falls_back_to_query1(self):
        self.answer([429, 429, 200])
        self.assertEqual(tm.fetch_chart("SBIN"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2", "query1"])
        self.assertEqual(self.sleeps, [tm.BACKOFF, tm.PAUSE])

    def test_one_429_then_ok(self):
        self.answer([429, 200])
        self.assertEqual(tm.fetch_chart("SBIN"), TEXT)
        self.assertEqual(self.calls, ["query2", "query2"])

    def test_5xx_falls_back(self):
        self.answer([503, 200])
        self.assertEqual(tm.fetch_chart("SBIN"), TEXT)
        self.assertEqual(self.calls, ["query2", "query1"])

    def test_rate_limited_everywhere_is_one_plain_line(self):
        self.answer([429, 429, 429, 429])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("SBIN")
        self.assertIn("rate limiting", str(cm.exception))

    def test_404(self):
        self.answer([404])
        with self.assertRaises(tm.TMError) as cm:
            tm.fetch_chart("ZZZZ")
        self.assertIn("ZZZZ.NS (HTTP 404): check the NSE symbol", str(cm.exception))

    def test_run_over_the_network_path(self):
        self.answer([200])
        d = tempfile.mkdtemp()
        try:
            p = os.path.join(d, "plan.json")
            with open(p, "w") as fh:
                json.dump(PLAN, fh)
            code, text, _ = run(["run", "--plan", p, "--now", NOW, "--replays", "300"])
            self.assertEqual(code, 0)
            self.assertEqual(self.calls, ["query2"])
        finally:
            shutil.rmtree(d)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.plan = os.path.join(self.d, "trader", "plan.json")
        os.makedirs(os.path.dirname(self.plan))
        with open(self.plan, "w", encoding="utf-8") as fh:
            json.dump(PLAN, fh, indent=2, ensure_ascii=False)
        self.out = os.path.join(self.d, "trader", "timemachine.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_run_with_the_plan_end_to_end(self):
        code, text, err = run(["run", "--plan", self.plan, "--offline", SBIN, "--now", NOW, "--write", self.out])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        self.assertIn("target first   46.9 %", text)
        self.assertIn("Close to a coin flip: target first 46.9 % vs stop first 51.1 %.", text)
        self.assertIn("Wrote %s." % self.out, text)
        self.assertIn("/trader-budget", text)
        with open(self.out) as fh:
            doc = json.load(fh)
        self.assertEqual(sorted(k for k in ("plan", "mc", "history") if k in doc), ["history", "mc", "plan"])
        self.assertEqual(doc["created_by"], "trader-timemachine")
        self.assertEqual(doc["source"], "offline")
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["avg_R"]), (0.469, -0.042))
        self.assertEqual(sha(doc["mc"]["sample_paths"]), PATHS)
        self.assertEqual((doc["history"]["triggered"], doc["history"]["avg_R"]), (36, -0.063))
        self.assertEqual(doc["plan"]["from"], self.plan)

    def test_json_output(self):
        code, text, _ = run(["run", "--plan", self.plan, "--offline", SBIN, "--now", NOW, "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(text)
        self.assertEqual(doc["mc"]["p_stop"], 0.5107)
        self.assertNotIn("sample_paths", doc["mc"])
        self.assertEqual(doc["verdict"][:20], "Close to a coin flip")
        self.assertFalse(os.path.exists(self.out))

    def test_the_plan_as_flags_matches_the_file(self):
        code, text, err = run(["run", "--symbol", "sbin", "--date", "2026-11-27", "--entry", "1142.5",
                               "--stop", "1136.6", "--target", "1148.4", "--entry-time", "9:40 AM",
                               "--offline", SBIN, "--now", NOW, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(text)
        self.assertEqual((doc["mc"]["p_target"], doc["mc"]["p_green"]), (0.469, 0.4792))
        self.assertEqual((doc["plan"]["stop_rule"], doc["plan"]["tick_size"]), ("or_mid", 0.1))
        self.assertEqual((doc["history"]["target"], doc["history"]["stop"], doc["history"]["avg_R"]), (12, 16, -0.063))
        code, _, err = run(["run", "--symbol", "SBIN", "--entry", "1142.5", "--offline", SBIN])
        self.assertEqual(code, 1)
        self.assertIn("--stop", err)

    def test_offline_folder_config_and_default_paths(self):
        shutil.copy(SBIN, self.d)
        cwd = os.getcwd()
        os.chdir(self.d)
        try:
            with open(os.path.join("trader", "config.json"), "w") as fh:
                json.dump({"holidays": {"2026-11-26": "test closure"}}, fh)
            code, text, err = run(["run", "--offline", ".", "--now", NOW, "--replays", "500", "--write"])
            self.assertEqual(code, 0, err)
            with open(os.path.join("trader", "timemachine.json")) as fh:
                doc = json.load(fh)
            self.assertEqual((doc["mc"]["replays"], doc["mc"]["pool_sessions"], doc["mc"]["pool_to"]),
                             (500, 57, "2026-11-25"))                 # the config's extra holiday is left out
            code, text, err = run(["chart", "--from"])
            self.assertEqual(code, 0, err)
            self.assertIn("* median", text)
        finally:
            os.chdir(cwd)

    def test_errors_are_one_plain_line(self):
        for argv in (["run", "--plan", os.path.join(self.d, "nope.json")],
                     ["run", "--plan", self.plan, "--offline", os.path.join(self.d, "missing.json.gz")],
                     ["run", "--plan", self.plan, "--offline", self.d],
                     ["run", "--plan", self.plan, "--offline", SBIN, "--until", "9:00"],
                     ["run", "--plan", self.plan, "--offline", SBIN, "--until", "15:30"],
                     ["chart", "--from", os.path.join(self.d, "nope.json")]):
            code, text, err = run(argv)
            self.assertEqual(code, 1, argv)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertTrue(err.startswith("timemachine.py: "), err)
            self.assertNotIn("Traceback", err)
        self.assertEqual(run([])[0], 1)

    def test_chart(self):
        run(["run", "--plan", self.plan, "--offline", SBIN, "--now", NOW, "--write", self.out])
        code, text, _ = run(["chart", "--from", self.out])
        self.assertEqual(code, 0)
        lines = text.splitlines()
        self.assertEqual(lines[0], "SBIN 2026-11-27, 2,000 replay paths from the 9:40 AM IST entry (seed 19)")
        self.assertTrue(any(l.startswith("  1148.40 |") and l.endswith("  target") for l in lines))
        self.assertTrue(any(l.startswith("  1136.60 |") and l.endswith("  stop") for l in lines))
        self.assertTrue(any(l.startswith("  1142.50 |*") and l.endswith("  entry") for l in lines))
        self.assertIn("9:40", text)
        self.assertIn("3:15", text)
        self.assertEqual(lines[-1], "Close to a coin flip: target first 46.9 % vs stop first 51.1 %.")
        code, again, _ = run(["chart", "--plan", self.plan, "--offline", SBIN, "--now", NOW])
        self.assertEqual(again, text)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-timemachine", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-timemachine\n"))
        self.assertGreater(len(text.splitlines()), 60)
        self.assertEqual(text[text.index("## Safety"):], SAFETY)   # the pack's block, as trader-risk ends with it
        low = " ".join(text.lower().split())
        for must in ("not a prediction", "seed", "/trader-budget", "/trader-exit", "get_corporate_actions",
                     "cm_get_stock_quote", "ist", "15:15", "72", "46.9 %", "51.1 %", "not financial advice",
                     "sebi", "before charges"):
            self.assertIn(must, low)
        for never in ("\u2014", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york", "tsla",
                      "dollar"):
            self.assertNotIn(never, low)
        self.assertNotRegex(text, r"\$\d")


if __name__ == "__main__":
    unittest.main()
