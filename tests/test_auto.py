import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import ROOT, FIX

sys.path.insert(0, os.path.join(ROOT, "trader-auto"))
import engine as E  # noqa: E402
import auto as A  # noqa: E402

CFG = {"cash_buffer_pct": 5, "max_position_pct": 100, "max_loss_per_trade_pct": 2, "max_daily_loss_pct": 6,
       "max_loss_per_trade_inr": None, "max_daily_loss_inr": None, "max_trades_per_day": 3,
       "charges": {"brokerage_per_order": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025,
                   "exchange_txn_pct": 0.0030699, "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18}}
FIVE = ["HDFCBANK", "INFY", "RELIANCE", "SBIN", "TCS"]
NOW = datetime.datetime(2026, 11, 28, 12, 0)


def sessions(sym):
    with open(os.path.join(FIX, "nse", sym + ".NS-5m-60d.json"), encoding="utf-8") as fh:
        res = json.load(fh)["chart"]["result"][0]
    return A.sessions_from_result(res, NOW)


DATA = {s: sessions(s) for s in FIVE}


def day(date, syms=FIVE, upto=None):
    bars = {s: list(DATA[s][date][:upto] if upto else DATA[s][date]) for s in syms if date in DATA[s]}
    return {"date": date, "bars": bars, "breadth": E.breadth_of(bars), "prev_close": {}}


class Bars(unittest.TestCase):
    def test_sessions_are_72_slots_with_gaps_filled(self):
        s = DATA["SBIN"]
        self.assertEqual(len(s["2026-11-27"]), 72)
        self.assertEqual([round(x, 2) for x in s["2026-11-27"][0][:4]], [1133.05, 1141.35, 1131.95, 1138.2])
        # 2026-10-15 has a real gap from 11:45 to 11:55 in Yahoo's data: filled flat, volume 0
        gap = s["2026-10-15"]
        self.assertEqual(len(gap), 72)
        self.assertEqual(gap[E.slot_of("11:50")][4], 0)
        self.assertNotIn("2026-11-24", s)   # Gurpurb holiday

    def test_slots_and_clock(self):
        self.assertEqual((E.slot_of("09:15"), E.slot_of("09:40"), E.entry_slot_by("09:45"), E.clock_of(5)),
                         (0, 5, 5, "9:40"))


class NoLookahead(unittest.TestCase):
    """A strategy's decision at bar k must be the same whether or not bars after k exist."""

    def test_every_family_only_uses_closed_bars(self):
        for strat in E.grid():
            for date in ("2026-11-26", "2026-11-27", "2026-11-12"):
                full = {(c["sym"], c["k"]): c for c in strat.triggers(day(date))}
                for k in range(3, E.LAST + 1, 7):
                    part = day(date, upto=k + 1)
                    part["breadth"] = day(date)["breadth"]   # breadth is per bar, so the same prefix
                    for c in strat.triggers(part):
                        self.assertEqual(c, full[(c["sym"], c["k"])], (strat.id, date, k))
                        self.assertLessEqual(c["k"], k)


class Engine(unittest.TestCase):
    def test_the_champion_on_friday(self):
        champ = E.from_id(A.DEFAULT_CHAMPION)
        cands = champ.triggers(day("2026-11-27"))
        # SBIN's 9:35 bar closed 1142.50 over its 1141.35 range high while 4 of 5 were up: breadth 0.8
        self.assertEqual(cands[0], {"k": 4, "sym": "SBIN", "entry": 1142.5, "stop": 1131.9, "target": 1163.7})
        r = E.run_day(champ, day("2026-11-27"), 5000.0, CFG)
        t = r["trades"][0]
        # with only these five charts, 4 shares fit the 2% risk; the stop at the range low was hit at 10:55
        self.assertEqual((t["sym"], t["qty"], t["outcome"], t["exit_time"], t["net"], t["charges"]),
                         ("SBIN", 4, "stop", "10:55", -47.23, 4.83))
        self.assertEqual(len(r["trades"]), 1)

    def test_ids_round_trip(self):
        for s in E.grid():
            self.assertEqual(E.from_id(s.id).id, s.id)
        self.assertEqual(len({s.id for s in E.grid()}), len(E.grid()))

    def test_one_position_at_a_time_and_three_a_day(self):
        s = E.ORB(min_breadth=0.0, entry_by="14:30", stop="or_mid", target_r=0.5)
        r = E.run_day(s, day("2026-11-12"), 5000.0, CFG)
        self.assertLessEqual(len(r["trades"]), 3)
        for a, b in zip(r["trades"], r["trades"][1:]):
            self.assertGreater(b["k"], a["exit_k"])

    def test_live_bar_by_bar_equals_the_backtest(self):
        """The bot running all day, waking every bar, ends the day where the backtest does."""
        champ = E.ORB(min_breadth=0.0, stop="or_mid", target_r=1.0, entry_by="10:15")
        for date in ("2026-11-27", "2026-11-26", "2026-11-12"):
            full = E.run_day(champ, day(date), 5000.0, CFG)
            committed = []
            for k in range(1, E.SLOTS + 1):
                part = day(date, upto=k)
                part["breadth"] = E.breadth_of(part["bars"]) + [0.0] * (E.SLOTS - k)
                r = E.run_day(champ, part, 5000.0, CFG, committed=[dict(t, committed=True) for t in committed])
                committed = [{x: t[x] for x in ("sym", "k", "entry", "stop", "target", "qty")} for t in r["trades"]]
            self.assertEqual([(t["sym"], t["k"], t["outcome"], t["net"]) for t in r["trades"]],
                             [(t["sym"], t["k"], t["outcome"], t["net"]) for t in full["trades"]], date)

    def test_the_lab_breaks_ties_by_turnover_as_the_live_bot_does(self):
        """Two stocks breaking out on the same bar: the live bot takes the one with the larger daily
        turnover, and the lab (run_days, which is not handed the turnover) must take the same one.
        On 2026-12-04 the lab took AEGISLOG over TDPOWERSYS by name alone."""
        champ = E.ORB(min_breadth=0.0, entry_by="10:15")
        date = next(d for d in ("2026-11-27", "2026-11-26", "2026-11-12")
                    if any(c["sym"] == "RELIANCE" for c in champ.triggers(day(d))))
        bars = {"AAA": list(DATA["RELIANCE"][date]), "ZZZ": list(DATA["RELIANCE"][date])}
        d = {"date": date, "bars": bars, "breadth": E.breadth_of(bars), "prev_close": {},
             "turnover": {"AAA": 30.0, "ZZZ": 900.0}}
        live = E.run_day(champ, d, 5000.0, CFG, turnover=d["turnover"])
        lab = E.run_days(champ, [d], 5000.0, CFG)
        self.assertEqual(live["trades"][0]["sym"], "ZZZ")
        self.assertEqual([t["sym"] for t in lab["trades"]], [t["sym"] for t in live["trades"]])

    def test_a_late_start_misses_earlier_signals(self):
        champ = E.ORB(min_breadth=0.0, entry_by="10:15")
        r = E.run_day(champ, day("2026-11-27"), 5000.0, CFG, barrier=8)
        self.assertGreaterEqual(r["missed"], 1)
        self.assertTrue(all(t["k"] >= 8 for t in r["trades"]))

    def test_score_shrinks_small_samples(self):
        self.assertLess(E.score({"n": 5, "avg_R": 0.4}), E.score({"n": 60, "avg_R": 0.2}))
        self.assertEqual(E.score({"n": 0, "avg_R": None}), -9.0)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)
        os.makedirs("trader")
        with open("trader/config.json", "w") as fh:
            json.dump(CFG, fh)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = A.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_promote_needs_yes_and_a_known_id(self):
        A.registry()
        code, out, _ = self.run_cli(["promote", "gap:entry_by=10:15,min_breadth=0.0,min_gap=1.0,target_r=2.0"])
        self.assertEqual(code, 1)
        self.assertIn("Nothing changed", out)
        self.assertEqual(A.registry()["champion"], A.DEFAULT_CHAMPION)
        code, _, err = self.run_cli(["promote", "orb:nonsense=1", "--yes"])
        self.assertEqual(code, 1)
        code, out, _ = self.run_cli(["promote", "gap:entry_by=10:15,min_breadth=0.0,min_gap=1.0,target_r=2.0", "--yes"])
        self.assertEqual(code, 0)
        reg = A.registry()
        self.assertTrue(reg["champion"].startswith("gap:"))
        self.assertEqual(reg["history"][-1]["event"], "promote")

    def test_nightly_lab_and_report_on_the_fixture_archive(self):
        got = {s: DATA[s] for s in FIVE}
        A.store(got)
        self.assertEqual(len(A.archive_days()), 60)   # 59 full sessions plus 2026-10-15, its gap filled
        rep = A.nightly(today="2026-11-27", fetch=False)
        self.assertTrue(rep["paper"])
        self.assertEqual(len(rep["league"]["rows"]), len(E.grid()))
        with open(os.path.join("trader", "auto", "reports", "2026-11-27.md"), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("paper only, no real orders", text)
        self.assertIn("Strategy league", text)
        self.assertIn("not financial advice", text)
        for c in rep["challengers"]:
            self.assertEqual(c["added"], "2026-11-30")   # the forward test starts on the next session

    def test_the_bot_rests_on_a_holiday(self):
        A.registry()
        code = A.run_live(once=True, now_fn=lambda: datetime.datetime(2026, 11, 24, 10, 0, tzinfo=A.IST))
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(A.ledger_path("2026-11-24")))

    def test_bars_prints_an_archived_session_read_only(self):
        A.store({"RELIANCE": DATA["RELIANCE"]})
        code, out, _ = self.run_cli(["bars", "2026-11-27", "reliance", "NOPE"])
        self.assertEqual(code, 0)
        self.assertIn("RELIANCE 2026-11-27", out)
        self.assertIn("\n9:15 ", out)
        self.assertIn("\n15:10 ", out)
        self.assertIn("NOPE: not in the archive", out)
        code, _, err = self.run_cli(["bars", "2026-01-01", "RELIANCE"])
        self.assertEqual(code, 1)
        self.assertIn("no archived bars", err)

    def fake_claude(self, script):
        bin_dir = os.path.join(self.d, "bin")
        os.makedirs(bin_dir, exist_ok=True)
        with open(os.path.join(bin_dir, "claude"), "w") as fh:
            fh.write("#!/bin/sh\n" + script)
        os.chmod(os.path.join(bin_dir, "claude"), 0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = bin_dir + os.pathsep + old
        self.addCleanup(os.environ.__setitem__, "PATH", old)
        os.makedirs("trader/auto/reports", exist_ok=True)
        with open("trader/auto/reports/2026-12-04.md", "w") as fh:
            fh.write("report")

    def test_a_review_that_writes_nothing_fails_loudly(self):
        self.fake_claude("echo 'I could not do it'\n")
        os.makedirs("trader/auto/reviews")
        with open("trader/auto/reviews/2026-12-04.md", "w") as fh:
            fh.write("an older review")                # an old file does not count as today's review
        code, out, _ = self.run_cli(["review"])
        self.assertEqual(code, 1)
        self.assertIn("I could not do it", out)

    def test_a_review_that_writes_its_file_passes_and_may_read_bars(self):
        self.fake_claude('for a; do last="$a"; done\n'
                         'case "$last" in *"auto.py bars:*"*) ;; *) echo "no bars rule"; exit 3 ;; esac\n'
                         'mkdir -p trader/auto/reviews && echo review > trader/auto/reviews/2026-12-04.md\n'
                         'echo done\n')
        code, out, _ = self.run_cli(["review"])
        self.assertEqual(code, 0, out)
        self.assertTrue(os.path.exists("trader/auto/reviews/2026-12-04.md"))


class NoBrokerCode(unittest.TestCase):
    def test_paper_only(self):
        for f in ("auto.py", "engine.py"):
            with open(os.path.join(ROOT, "trader-auto", f), encoding="utf-8") as fh:
                src = fh.read().lower()
            for word in ("place_order", "placeorder", "kite", "dhanhq", "api_key", "access_token"):
                self.assertNotIn(word, src, (f, word))


if __name__ == "__main__":
    unittest.main()
