"""trader-exit tests on real NSE data: SBIN's five-minute bars of Friday
2026-11-27 in tests/fixtures/nse/SBIN.NS-5m-60d.json (Yahoo v8 chart, range=60d,
interval=5m, fetched after the close). The 15-minute opening range (the 09:15,
09:20 and 09:25 bars) is 1,131.95 to 1,141.35; the 09:35 bar (bar 4) closes at
1,142.50 above it, so the entry is 1,142.50 at 9:40 AM IST."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from decimal import Decimal

from _load import load, FIX, ROOT

exitp = load("trader-exit", "exit")

NSE = os.path.join(FIX, "nse")
SBIN = os.path.join(NSE, "SBIN.NS-5m-60d.json")
OH, OL = 1141.3499755859375, 1131.949951171875   # Yahoo's raw floats for the range

# trader/plan.json for the SBIN breakout, exactly as the contract writes it
SBIN_PLAN = {"created_by": "trader-exit", "symbol": "SBIN", "side": "buy", "date": "2026-11-27", "setup": "orb",
             "entry": 1142.5, "entry_time": "9:40 AM", "entry_bar": 4, "interval": "5m",
             "opening_range": {"high": 1141.35, "low": 1131.95, "minutes": 15},
             "stop": 1136.6, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
             "target": 1148.4, "target_r": 1.0, "target_label": "1R (one times the risk)",
             "risk_per_share": 5.9, "reward_risk": 1.0, "flat_by": "15:10", "tick_size": 0.1,
             "stop_detail": "(₹1,141.35 + ₹1,131.95) / 2 = ₹1,136.65, rounded down to the ₹0.10 tick"}
# trader/entry.json as trader-entry writes it for that trigger
SBIN_ENTRY = {"created_by": "trader-entry", "symbol": "SBIN", "setup": "orb", "side": "buy", "date": "2026-11-27",
              "status": "triggered", "time": "9:40 AM", "bar_start": "09:35", "bar_index": 4, "price": 1142.5,
              "level": 1141.35, "interval": "5m", "opening_range": {"high": 1141.35, "low": 1131.95, "minutes": 15},
              "source": "yahoo", "checked_at": "2026-11-27T04:10:00Z"}
TICK_NOTE = ("Tick ₹0.10 is from the price slab; NSE sets SBIN's tick monthly, so put the real one in "
             "trader/config.json \"tick_size\" if it differs.")

# the order-path safety block every SKILL.md on the way to an order ends with, byte for byte (trader-risk's)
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


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


def c(entry_px, stop, target="2R", oh=OH, ol=OL, atr=None, n=None, tick=None):
    sr, sp = exitp.parse_stop(stop)
    tr, tp = exitp.parse_target(target)
    return exitp.compute(entry_px, sr, sp, tr, tp, oh, ol, atr, n, tick)


class Ticks(unittest.TestCase):
    def test_the_nse_slabs(self):
        for price, tick in ((120, "0.01"), (249.99, "0.01"), (250, "0.05"), (857, "0.05"), (999.95, "0.05"),
                            (1000, "0.10"), (1142.5, "0.10"), (4999.9, "0.10"), (5000, "0.50"), (9999.5, "0.50"),
                            (10000, "1.00"), (19999, "1.00"), (20000, "5.00"), (31250, "5.00")):
            self.assertEqual(exitp.tick_for(price), Decimal(tick), price)

    def test_config_overrides_the_slab(self):
        cfg = {"tick_size": {"SBIN": 0.05}}
        self.assertEqual(exitp.tick_for(1142.5, "SBIN", cfg), Decimal("0.05"))
        self.assertEqual(exitp.tick_for(1142.5, "INFY", cfg), Decimal("0.10"))
        p = c(1142.5, "or-mid", "1R", tick=exitp.tick_for(1142.5, "SBIN", cfg))
        self.assertEqual((p["stop"], p["target"]), (Decimal("1136.65"), Decimal("1148.35")))

    def test_rounding_helpers(self):
        t = Decimal("0.10")
        self.assertEqual(exitp.floor_tick(Decimal("1136.65"), t), Decimal("1136.60"))
        self.assertEqual(exitp.floor_tick(Decimal("1136.60"), t), Decimal("1136.60"))
        self.assertEqual(exitp.round_tick(Decimal("1148.45"), t), Decimal("1148.50"))   # half up
        self.assertEqual(exitp.round_tick(Decimal("1148.44"), t), Decimal("1148.40"))
        self.assertEqual(exitp.floor_tick(Decimal("850.87"), Decimal("0.05")), Decimal("850.85"))
        self.assertEqual(exitp.floor_tick(Decimal("24987"), Decimal("5")), Decimal("24985.00"))

    def test_rupees_in_indian_grouping(self):
        self.assertEqual(exitp.inr(123456.5), "₹1,23,456.50")
        self.assertEqual(exitp.inr(5000), "₹5,000.00")
        self.assertEqual(exitp.inr(1142.5), "₹1,142.50")
        self.assertEqual(exitp.inr(12345678.9), "₹1,23,45,678.90")
        self.assertEqual(exitp.inr(0.1), "₹0.10")
        self.assertEqual(exitp.inr_exact(Decimal("1131.075")), "₹1,131.075")
        self.assertEqual(exitp.inr_exact(Decimal("1136.65")), "₹1,136.65")

    def test_yahoo_symbol(self):
        self.assertEqual(exitp.yahoo_symbol("sbin"), "SBIN.NS")
        self.assertEqual(exitp.yahoo_symbol("M&M"), "M%26M.NS")
        self.assertEqual(exitp.yahoo_symbol("BAJAJ-AUTO"), "BAJAJ-AUTO.NS")


class Math(unittest.TestCase):
    def test_sbin_or_mid_1r(self):
        p = c(1142.5, "or-mid", "1R")
        self.assertEqual(p["stop"], Decimal("1136.60"))          # 1136.65 down to the 0.10 tick
        self.assertEqual(p["risk"], Decimal("5.90"))
        self.assertEqual(p["target"], Decimal("1148.40"))
        self.assertEqual(p["reward_risk"], Decimal("1.00"))
        self.assertEqual(p["tick"], Decimal("0.10"))
        self.assertEqual(p["target_label"], "1R (one times the risk)")
        self.assertEqual(p["stop_detail"], SBIN_PLAN["stop_detail"])

    def test_the_default_2r(self):
        p = c(1142.5, "or-mid")
        self.assertEqual(p["target"], Decimal("1154.30"))
        self.assertEqual(p["target_label"], "2R (two times the risk)")

    def test_a_midpoint_on_the_tick_is_not_moved(self):
        # RELIANCE 2026-11-26: range 1,362.00 to 1,373.80, entry 1,374.00 at 10:35 AM
        p = c(1374.0, "or-mid", "2R", 1373.800048828125, 1362.0)
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("1367.90"), Decimal("6.10"), Decimal("1386.20")))
        self.assertNotIn("rounded down", p["stop_detail"])
        # HDFCBANK 2026-11-26 sits in the 0.05 slab: range 845.75 to 855.95, entry 857.00
        p = c(857.0, "or-mid", "2R", 855.9500122070312, 845.75)
        self.assertEqual((p["tick"], p["stop"], p["target"]), (Decimal("0.05"), Decimal("850.85"), Decimal("869.30")))

    def test_other_stops(self):
        p = c(1142.5, "or-low")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("1131.90"), Decimal("10.60"), Decimal("1163.70")))
        p = c(1142.5, "price:1136.68")
        self.assertEqual(p["stop"], Decimal("1136.60"))             # rounds away from the entry
        p = c(1142.5, "pct:1")
        self.assertEqual((p["stop"], p["risk"], p["target"]), (Decimal("1131.00"), Decimal("11.50"), Decimal("1165.50")))
        self.assertIn("₹1,142.50 x (1 - 1%) = ₹1,131.075", p["stop_detail"])
        p = c(1142.5, "atr:1.5", atr=5.2999755859375, n=5)
        self.assertEqual(p["stop"], Decimal("1134.50"))             # 1142.50 - 7.95 = 1134.55, down to 1134.50
        self.assertEqual(p["stop_label"], "1.5 x ATR(5) under the entry")

    def test_target_rounds_half_up_to_the_tick(self):
        p = c(100, "price:99.01", "1.5R", None, None)
        self.assertEqual(p["target"], Decimal("101.49"))            # 100 + 1.485, tick 0.01
        self.assertEqual(p["target_label"], "1.5R (1.5 times the risk)")
        p = c(1142.5, "or-mid", "1.5R")
        self.assertEqual(p["target"], Decimal("1151.40"))           # 1142.50 + 8.85 = 1151.35, half up
        p = c(1142.5, "or-mid", "price:1150.03")
        self.assertEqual(p["target"], Decimal("1150.00"))
        self.assertEqual(p["reward_risk"], Decimal("1.27"))
        self.assertEqual(p["target_label"], "your price (1.27R)")
        self.assertEqual(p["target_r"], Decimal("1.27"))

    def test_refusals_say_why(self):
        cases = [("price:1142.50", "2R", "at or above the entry"),
                 ("price:1143", "2R", "at or above the entry"),
                 ("or-mid", "price:1142.5", "at or below the entry"),
                 ("price:1142.20", "2R", "too tight to survive the spread"),
                 ("pct:0.04", "2R", "too tight to survive the spread")]
        for stop, target, why in cases:
            with self.assertRaises(exitp.PlanError) as cm:
                c(1142.5, stop, target)
            self.assertIn(why, str(cm.exception), stop)
        # the floor is the larger of 3 ticks (0.30) and 0.05% of 1,142.50 (0.57125): 0.60 passes, 0.50 does not
        self.assertEqual(c(1142.5, "price:1141.90")["risk"], Decimal("0.60"))
        with self.assertRaises(exitp.PlanError) as cm:
            c(1142.5, "price:1142.00")
        self.assertEqual(str(cm.exception),
                         "the stop is ₹0.50 (5 ticks of ₹0.10) under the entry, under the ₹0.60 floor "
                         "(6 ticks: the larger of 3 ticks and 0.05% of ₹1,142.50): too tight to survive the "
                         "spread, normal wiggle would stop you out. Widen it.")
        # a cheap stock: 3 ticks of 0.01 beats 0.05% of 40.00 (0.02)
        self.assertEqual(c(40, "price:39.97", "2R", None, None)["risk"], Decimal("0.03"))
        with self.assertRaises(exitp.PlanError):
            c(40, "price:39.98", "2R", None, None)
        # a 20,000+ stock: tick 5, so 3 ticks (15) beat 0.05% of 25,000 (12.50)
        self.assertEqual(c(25000, "price:24985", "2R", None, None)["risk"], Decimal("15.00"))
        with self.assertRaises(exitp.PlanError):
            c(25000, "price:24990", "2R", None, None)
        with self.assertRaises(exitp.PlanError):
            c(1135.00, "or-mid")                                    # the midpoint is above this entry
        for bad in ("mid-ish", "pct:100", "price:0", "atr:-1"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_stop(bad)
        for bad in ("0R", "R", "lots", "price:x"):
            with self.assertRaises(exitp.PlanError):
                exitp.parse_target(bad)
        with self.assertRaises(exitp.PlanError):
            c(1142.5, "or-mid", oh=None, ol=None)
        with self.assertRaises(exitp.PlanError):
            c(1142.5, "or-mid", oh=OL, ol=OH)

    def test_atr_on_the_session_bars(self):
        ch = exitp.load_chart("SBIN", "5m", None, SBIN)
        day = exitp.datetime.date(2026, 11, 27)
        bars = exitp.session_bars(ch, day, "5m", upto_slot=4)
        self.assertEqual(len(bars), 5)                              # 09:15 ... the 09:35 entry bar
        self.assertEqual(exitp.hm(exitp.to_ist(exitp.utc_of(bars[0]["t"])).time()), "09:15")
        # by hand: the true range of each bar, the first one without the overnight gap
        trs, prev = [], None
        for b in bars:
            r = b["h"] - b["l"]
            if prev is not None:
                r = max(r, abs(b["h"] - prev), abs(b["l"] - prev))
            trs.append(r)
            prev = b["c"]
        self.assertAlmostEqual(trs[0], OH - OL, places=6)
        atr, n = exitp.atr_of(bars)
        self.assertEqual(n, 5)
        self.assertAlmostEqual(atr, sum(trs) / 5, places=9)
        self.assertAlmostEqual(atr, 5.3, places=4)
        # later in the day it uses the last 14 bars; Yahoo's empty 15:20 bar never counts
        all_bars = exitp.session_bars(ch, day, "5m")
        self.assertEqual(len(all_bars), 73)                      # 75 slots less the empty 15:20 and one more
        self.assertEqual(exitp.atr_of(all_bars)[1], 14)
        self.assertEqual(exitp.session_bars(ch, exitp.datetime.date(2026, 11, 24), "5m"), [])   # Gurpurb
        with self.assertRaises(exitp.PlanError) as cm:
            exitp.load_chart("INFY", "5m", None, SBIN)
        self.assertIn("holds SBIN.NS, not INFY.NS", str(cm.exception))
        self.assertEqual(len(exitp.load_chart("SBIN", "5m", None, NSE)["bars"]), 4399)  # a folder works too


class Calendar(unittest.TestCase):
    def test_ist_has_no_daylight_saving(self):
        self.assertEqual(exitp.parse_now("2026-11-27 09:15"), exitp.datetime.datetime(2026, 11, 27, 3, 45))
        self.assertEqual(exitp.parse_now("2026-06-01 09:15 IST"), exitp.datetime.datetime(2026, 6, 1, 3, 45))
        self.assertEqual(exitp.parse_now("2026-11-27T03:45:00Z"), exitp.datetime.datetime(2026, 11, 27, 3, 45))
        self.assertEqual(exitp.to_ist(exitp.utc_of(1795750200)), exitp.datetime.datetime(2026, 11, 27, 9, 0))

    def test_nse_holidays_and_weekends(self):
        d = exitp.datetime.date
        self.assertEqual(exitp.session(d(2026, 11, 27)), (exitp.OPEN, exitp.CLOSE))
        self.assertEqual(exitp.hm(exitp.CLOSE), "15:30")
        self.assertIsNone(exitp.session(d(2026, 11, 24)))
        self.assertEqual(exitp.closed_reason(d(2026, 11, 10)), "an NSE holiday (Diwali-Balipratipada)")
        self.assertEqual(exitp.closed_reason(d(2026, 11, 28)), "a Saturday")
        self.assertEqual(len(exitp.NSE_HOLIDAYS), 15)
        self.assertEqual(exitp.KNOWN_HOLIDAY_YEARS, {2026})
        cfg = {"holidays": {"2027-01-26": "Republic Day"}}
        self.assertEqual(exitp.closed_reason(d(2027, 1, 26), cfg), "an NSE holiday (Republic Day)")

    def test_an_unknown_year_warns_once(self):
        exitp._warned.discard(2027)
        err = io.StringIO()
        with redirect_stderr(err):
            self.assertIsNone(exitp.closed_reason(exitp.datetime.date(2027, 1, 26)))
            exitp.closed_reason(exitp.datetime.date(2027, 3, 1))
        self.assertEqual(err.getvalue(), 'warning: NSE holiday list for 2027 is not loaded; add it to '
                                         'trader/config.json "holidays"\n')
        exitp._warned.discard(2027)
        err = io.StringIO()
        with redirect_stderr(err):
            exitp.closed_reason(exitp.datetime.date(2027, 1, 26), {"holidays": {"2027-01-26": "Republic Day"}})
        self.assertEqual(err.getvalue(), "")


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.mkdir("trader")

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def write(self, path, doc):
        with open(path, "w") as fh:
            json.dump(doc, fh)

    def plan(self, *args):
        return run(exitp, ["plan", "--now", "2026-11-27 09:41"] + list(args))

    def read_plan(self):
        with open(os.path.join("trader", "plan.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def test_config_sets_the_default_stop_and_target(self):
        self.write(os.path.join("trader", "entry.json"), SBIN_ENTRY)
        self.write(os.path.join("trader", "config.json"), {"default_stop": "or-low", "default_target": "2R"})
        code, text, err = self.plan("--write")
        self.assertEqual(code, 0, err)
        p = self.read_plan()
        # the range low 1131.95 down to the ₹0.10 tick, then 2 x 10.60 above the entry
        self.assertEqual((p["stop"], p["stop_rule"], p["risk_per_share"], p["target"], p["target_r"]),
                         (1131.9, "or_low", 10.6, 1163.7, 2.0))
        code, text, err = self.plan("--stop", "or-mid", "--target", "1R", "--write")
        self.assertEqual((self.read_plan()["stop"], self.read_plan()["target"]), (1136.6, 1148.4))

    def test_entry_to_plan_end_to_end(self):
        self.write(os.path.join("trader", "entry.json"), SBIN_ENTRY)
        code, text, err = self.plan("--stop", "or-mid", "--target", "1R", "--write")
        self.assertEqual(code, 0, err)
        p = self.read_plan()
        for k, v in SBIN_PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertEqual(p["created_at"], "2026-11-27T04:11:00Z")
        self.assertEqual(sorted(p), sorted(list(SBIN_PLAN) + ["created_at", "note"]))
        self.assertIn("Exit plan: SBIN long (NSE), Fri 2026-11-27, opening-range breakout on 5-minute bars", text)
        self.assertIn("Entry         ₹1,142.50 at 9:40 AM IST (bar 4)", text)
        self.assertIn("Stop          ₹1,136.60  opening-range midpoint: (₹1,141.35 + ₹1,131.95) / 2 = "
                      "₹1,136.65, rounded down to the ₹0.10 tick", text)
        self.assertIn("Target        ₹1,148.40  1R (one times the risk)", text)
        self.assertIn("Risk a share  ₹5.90 (0.52% of the entry = 59 ticks of ₹0.10)", text)
        self.assertIn("Reward:risk   1.0", text)
        self.assertIn("Flat by       15:10 IST", text)
        self.assertIn("not a guarantee", text)
        self.assertIn("Note: " + TICK_NOTE, text)
        self.assertIn("/trader-timemachine", text)
        self.assertIn("Nothing was placed", text)
        for never in ("pro" + "fit", "$", "ET,", "New York"):
            self.assertNotIn(never, text)
        code, text, _ = self.plan("--write")                       # the defaults: or-mid, 2R
        self.assertEqual(self.read_plan()["target"], 1154.3)
        self.assertEqual(self.read_plan()["target_r"], 2.0)
        code, text, _ = run(exitp, ["show", "--now", "2026-11-27 09:45"])
        self.assertEqual(code, 0)
        self.assertIn("₹1,154.30", text)
        self.assertNotIn("not today", text)
        code, text, _ = run(exitp, ["show", "--now", "2026-11-30 09:20"])
        self.assertIn("not today", text)

    def test_manual_flags_and_json(self):
        code, text, _ = self.plan("--symbol", "sbin", "--entry", "1142.5", "--or-high", str(OH), "--or-low", str(OL),
                                  "--time", "9:40", "--entry-bar", "4", "--date", "2026-11-27", "--target", "1R",
                                  "--json")
        self.assertEqual(code, 0)
        p = json.loads(text)
        for k, v in SBIN_PLAN.items():
            self.assertEqual(p[k], v, k)
        self.assertEqual(p["warnings"], [TICK_NOTE])
        self.write(os.path.join("trader", "config.json"), {"tick_size": {"SBIN": 0.05}})
        code, text, _ = self.plan("--symbol", "SBIN.NS", "--entry", "1142.5", "--or-high", "1141.35", "--or-low",
                                  "1131.95", "--date", "2026-11-27", "--json")
        p = json.loads(text)
        self.assertEqual((p["symbol"], p["tick_size"], p["stop"], p["target"], p["warnings"]),
                         ("SBIN", 0.05, 1136.65, 1154.2, []))
        code, _, err = self.plan("--symbol", "SBIN;rm", "--entry", "1142.5", "--stop", "pct:1")
        self.assertIn("not an NSE symbol", err)
        code, text, _ = self.plan("--symbol", "M&M", "--entry", "3210.4", "--stop", "pct:1", "--json")
        self.assertEqual((code, json.loads(text)["symbol"], json.loads(text)["stop"]), (0, "M&M", 3178.2))

    def test_atr_stop_reads_bars(self):
        self.write(os.path.join("trader", "entry.json"), SBIN_ENTRY)
        code, text, err = self.plan("--stop", "atr:1.5", "--offline", SBIN, "--json")
        self.assertEqual(code, 0, err)
        p = json.loads(text)
        self.assertEqual((p["stop"], p["risk_per_share"], p["target"]), (1134.5, 8.0, 1158.5))
        self.assertEqual((p["stop_rule"], p["atr_bars"]), ("atr", 5))
        self.assertAlmostEqual(p["atr"], 5.3, places=4)
        self.assertIn("ATR ₹5.30 over the 5 bars to the entry (fewer than 14 so far)", p["stop_detail"])
        code, _, err = self.plan("--stop", "atr:1.5", "--offline", SBIN, "--entry-bar", "1")
        self.assertEqual(code, 1)
        self.assertIn("at least 3 closed", err)

    def test_refusals_from_the_cli(self):
        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, status="waiting", time=None, price=None,
                                                              bar_index=None, bar_start=None))
        code, _, err = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("SBIN is waiting, not triggered", err)
        code, text, _ = self.plan("--entry", "1141.40", "--json")    # plan ahead at the level
        self.assertEqual(code, 0)
        p = json.loads(text)
        self.assertEqual((p["entry"], p["stop"], p["entry_time"]), (1141.4, 1136.6, None))

        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, setup="level", level=1140.0))
        code, _, err = self.plan()
        self.assertIn("level setup has no opening-range stop", err)
        self.assertEqual(self.plan("--stop", "pct:1")[0], 0)

        code, _, err = self.plan("--side", "sell")
        self.assertIn("longs only", err)
        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, side="sell"))
        code, _, err = self.plan()
        self.assertIn("longs only", err)
        os.remove(os.path.join("trader", "entry.json"))
        code, _, err = self.plan()
        self.assertIn("no entry", err)
        code, _, err = self.plan("--symbol", "SBIN")
        self.assertIn("needs --entry", err)
        code, _, err = self.plan("--symbol", "SBIN", "--from", "x.json", "--entry", "1")
        self.assertIn("not both", err)
        code, _, err = self.plan("--symbol", "SBIN", "--entry", "1142.5", "--or-high", "1141.35")
        self.assertIn("both --or-high and --or-low", err)
        self.assertNotIn("Traceback", err)

    def test_flat_by_config_mis_and_late_entries(self):
        self.write(os.path.join("trader", "entry.json"), SBIN_ENTRY)
        self.write(os.path.join("trader", "config.json"), {"flat_by": "15:00", "min_reward_risk": 1.5})
        code, text, _ = self.plan("--target", "1R", "--json")
        p = json.loads(text)
        self.assertEqual(p["flat_by"], "15:00")
        self.assertIn("under your min_reward_risk 1.5", p["warnings"][0])
        os.remove(os.path.join("trader", "config.json"))

        code, text, _ = self.plan("--flat-by", "15:20")
        self.assertEqual(code, 0)
        self.assertIn("Flat by       15:20 IST", text)
        self.assertIn("square off MIS positions from 15:15 to 15:25 IST", text)
        code, _, err = self.plan("--flat-by", "15:30")
        self.assertEqual(code, 1)
        self.assertIn("after the 3:30 PM NSE close", err)
        self.write(os.path.join("trader", "config.json"), {"flat_by": "15:45"})
        code, _, err = self.plan()
        self.assertIn("flat_by in the config 15:45 is at or after the 3:30 PM NSE close", err)
        os.remove(os.path.join("trader", "config.json"))
        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, time="3:10 PM"))
        code, _, err = self.plan()
        self.assertEqual(code, 1)
        self.assertIn("no time left to hold it", err)

    def test_a_holiday_or_an_unknown_year_is_flagged(self):
        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, date="2026-11-24"))
        code, text, _ = self.plan()
        self.assertEqual(code, 0)
        self.assertIn("2026-11-24 is an NSE holiday (Prakash Gurpurb Sri Guru Nanak Dev): NSE is closed", text)
        exitp._warned.discard(2027)
        self.write(os.path.join("trader", "entry.json"), dict(SBIN_ENTRY, date="2027-01-05"))
        code, _, err = self.plan()
        self.assertEqual(code, 0)
        self.assertIn("NSE holiday list for 2027 is not loaded", err)

    def test_show_without_a_plan(self):
        code, text, _ = run(exitp, ["show"])
        self.assertEqual(code, 1)
        self.assertIn("No plan", text)


class SkillDoc(unittest.TestCase):
    def test_skill_md(self):
        with open(os.path.join(ROOT, "trader-exit", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("---\nname: trader-exit\n"))
        self.assertGreater(len(text.splitlines()), 60)
        self.assertEqual(text[text.index("## Safety"):], SAFETY)   # the pack's block, as trader-risk ends with it
        low = " ".join(text.lower().split())
        for must in ("before the entry", "a stop is a plan, not a guarantee", "/trader-timemachine", "/trader-budget",
                     "longs only", "tick", "ist", "cm_get_stock_quote", "₹1,136.60", "₹1,148.40",
                     "₹5.90", "1,154.30", "too tight to survive the spread", "not financial advice", "sebi"):
            self.assertIn(must, low)
        for never in ("\u2014", "tick " + "by tick", "real " + "time", "pro" + "fit", "nyse", "new york", "tsla",
                      "usd", "dollar"):
            self.assertNotIn(never, low)
        self.assertNotRegex(text, r"\$\d")


if __name__ == "__main__":
    unittest.main()
