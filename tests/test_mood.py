import datetime
import io
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import ROOT

sys.path.insert(0, os.path.join(ROOT, "trader-auto"))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import engine as E  # noqa: E402
import auto as A  # noqa: E402
import mood as M  # noqa: E402
from test_auto import CFG, DATA, FIVE, day  # noqa: E402

CHAMP = A.DEFAULT_CHAMPION
FILTERED = E.MoodORB(**dict(E.from_id(CHAMP).params, min_mood=0)).id


def with_mood(d, *moods):
    d = dict(d)
    d["mood"] = list(moods)
    return d


class Filter(unittest.TestCase):
    """On 27 Nov the champion buys SBIN on the bar that closes at 9:40 (k=4)."""

    def setUp(self):
        self.d = day("2026-11-27")
        self.base = E.from_id(CHAMP).triggers(self.d)
        self.assertEqual((self.base[0]["sym"], self.base[0]["k"]), ("SBIN", 4))

    def trig(self, *moods, sid=FILTERED):
        return E.from_id(sid).triggers(with_mood(self.d, *moods))

    def test_no_mood_trades_like_the_champion(self):
        self.assertEqual(self.trig(), self.base)

    def test_a_negative_mood_blocks_and_a_neutral_one_allows(self):
        self.assertEqual(self.trig({"at": "09:25", "market": -1}), [])
        self.assertEqual(self.trig({"at": "09:25", "market": 0}), self.base)
        self.assertEqual(self.trig({"at": "09:25", "market": -1}, sid=FILTERED.replace("min_mood=0", "min_mood=-1")),
                         self.base)

    def test_only_moods_written_before_the_bar_closed_count(self):
        # written at 9:41, after the 9:40 close: the bot could not have known it
        self.assertEqual(self.trig({"at": "09:41", "market": -2}), self.base)
        self.assertEqual(self.trig({"at": "09:40", "market": -2}), [])
        # the latest line before the close wins
        self.assertEqual(self.trig({"at": "08:50", "market": -2}, {"at": "09:25", "market": 1}), self.base)

    def test_a_stock_to_avoid_is_skipped(self):
        got = self.trig({"at": "09:25", "market": 1, "avoid": ["SBIN"]})
        self.assertNotIn("SBIN", [c["sym"] for c in got])

    def test_ids_round_trip_with_negative_numbers(self):
        for sid in (FILTERED, FILTERED.replace("min_mood=0", "min_mood=-1")):
            self.assertEqual(E.from_id(sid).id, sid)
        self.assertIn("market mood -1 or better", E.from_id(FILTERED.replace("min_mood=0", "min_mood=-1")).describe())

    def test_unknown_families_and_parameters_are_refused(self):
        for bad in ("orb:bogus=1", "nope:x=1", FILTERED + " " + FILTERED):
            with self.assertRaises((ValueError, KeyError)):
                E.from_id(bad)
        self.assertIn("market mood 0 or better", E.from_id(FILTERED).describe())

    def test_never_in_the_lab_grid(self):
        self.assertFalse(any(s.family == "morb" for s in E.grid()))


class Rules(unittest.TestCase):
    T = "2026-12-07"

    def q(self, **chg):
        names = {"nifty": "Nifty 50", "vix": "India VIX", "es": "S&P 500 futures", "nikkei": "Nikkei 225",
                 "hsi": "Hang Seng", "oil": "Brent crude", "inr": "USD/INR"}
        out = {}
        for k, v in chg.items():
            date = self.T
            if isinstance(v, tuple):
                v, date = v
            out[names[k]] = {"last": 1.0, "chg_pct": v, "date": date}
        return out

    def test_in_session_the_nifty_decides(self):
        self.assertEqual(M.rules_score(self.q(nifty=-1.2, es=2.0), self.T)[0], -2)
        self.assertEqual(M.rules_score(self.q(nifty=0.5), self.T)[0], 1)
        self.assertEqual(M.rules_score(self.q(nifty=0.1), self.T)[0], 0)

    def test_before_the_open_futures_and_asia_decide(self):
        stale = (-1.5, "2026-12-04")                 # Friday's Nifty move is not today's
        self.assertEqual(M.rules_score(self.q(nifty=stale, es=0.6, nikkei=0.5, hsi=0.4), self.T)[0], 1)

    def test_oil_rupee_and_volatility_pull_down(self):
        self.assertEqual(M.rules_score(self.q(nifty=0.5, oil=3.0), self.T)[0], 0)
        self.assertEqual(M.rules_score(self.q(nifty=0.5, inr=0.5, vix=8.0), self.T)[0], -1)
        self.assertEqual(M.rules_score(self.q(nifty=-2.0, oil=5.0, inr=1.0), self.T)[0], -2)   # clamped

    def test_quote_reads_the_previous_session_close(self):
        res = {"meta": {"regularMarketPrice": 101.0, "previousClose": 100.0, "regularMarketTime": 1796360400}}
        self.assertEqual(M.quote_from(res), {"last": 101.0, "chg_pct": 1.0, "date": "2026-12-04"})


class Claude(unittest.TestCase):
    def fake(self, stdout, code=0):
        return lambda *a, **k: types.SimpleNamespace(returncode=code, stdout=stdout, stderr="")

    def test_a_good_answer_is_clamped_and_kept_to_the_list(self):
        real_run, real_which = M.subprocess.run, M.shutil.which
        M.shutil.which = lambda name: "/usr/bin/claude"
        try:
            M.subprocess.run = self.fake('Sure.\n{"market": 5, "avoid": ["SBIN", "ZZZ"], "favour": ["TCS"], "why": "x"}')
            v, err = M.claude_view({"now": "", "rules": 0, "focus": "", "quotes": "", "heads": "", "files": ""},
                                   ["SBIN", "TCS"])
            self.assertIsNone(err)
            self.assertEqual(v, {"market": 2, "avoid": ["SBIN"], "favour": ["TCS"], "why": "x"})
            M.subprocess.run = self.fake("I cannot help with that.")
            v, err = M.claude_view({"now": "", "rules": 0, "focus": "", "quotes": "", "heads": "", "files": ""}, [])
            self.assertIsNone(v)
            self.assertIn("claude failed", err)
        finally:
            M.subprocess.run, M.shutil.which = real_run, real_which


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

    def test_record_without_claude_appends_a_line(self):
        real = M.quotes
        M.quotes = lambda: {"Nifty 50": {"last": 1.0, "chg_pct": -0.6, "date": "2026-12-07"}}
        try:
            now = datetime.datetime(2026, 12, 7, 9, 25, tzinfo=M.IST)
            e1 = M.record(["SBIN"], use_claude=False, now=now)
            M.record(["SBIN"], use_claude=False, now=now.replace(hour=8, minute=50))
        finally:
            M.quotes = real
        self.assertEqual((e1["market"], e1["rules"], e1["claude"]), (-1, -1, None))
        self.assertEqual([m["at"] for m in M.load("2026-12-07")], ["08:50", "09:25"])   # sorted by time
        self.assertIn("mood -1 (negative", M.describe(e1))

    def test_add_challenger_starts_next_session(self):
        A.registry()
        code, out, _ = self.run_cli(["add-challenger", FILTERED, "--why", "sentiment filter"])
        self.assertEqual(code, 0)
        c = A.registry()["challengers"][FILTERED]
        self.assertEqual(c["why"], "sentiment filter")
        self.assertGreater(c["added"], datetime.date.today().isoformat())
        code, _, err = self.run_cli(["add-challenger", CHAMP])
        self.assertEqual(code, 1)

    def test_run_day_stops_at_until_and_the_next_run_carries_on(self):
        A.registry()
        A.account()
        calls = []
        real = A.live_day_inputs

        def fake_inputs(cfg, acct, now):
            calls.append(now)
            d = day("2026-11-27", upto=5)
            d.update({"breadth": E.breadth_of(d["bars"]) + [0.0] * (E.SLOTS - 5), "n_bars": 5,
                      "turnover": {}, "mood": [], "focus": list(d["bars"])})
            return d
        A.live_day_inputs = fake_inputs
        clock = iter([datetime.datetime(2026, 11, 27, 9, 25, tzinfo=A.IST)] * 3
                     + [datetime.datetime(2026, 11, 27, 12, 1, tzinfo=A.IST)] * 5)
        try:
            out = io.StringIO()
            with redirect_stdout(out):
                A.run_live(now_fn=lambda: next(clock), sleep=lambda s: None, until=datetime.time(12, 0))
        finally:
            A.live_day_inputs = real
        self.assertEqual(len(calls), 1)
        with open(A.ledger_path("2026-11-27"), encoding="utf-8") as fh:
            led = json.load(fh)
        self.assertEqual(led["trades"][0]["sym"], "SBIN")
        self.assertIn("paused until the next run", out.getvalue())

    def test_the_report_lists_the_day_s_moods(self):
        A.store({s: DATA[s] for s in FIVE})
        os.makedirs("trader/auto/sentiment")
        with open("trader/auto/sentiment/2026-11-27.jsonl", "w") as fh:
            fh.write(json.dumps({"at": "09:25", "market": -1, "rules": -1, "claude": -1, "avoid": ["TCS"],
                                 "favour": [], "why": "Oil up, rupee down."}) + "\n")
        rep = A.nightly(today="2026-11-27", fetch=False)
        text = A.report_text(rep)
        self.assertIn("Market mood", text)
        self.assertIn("09:25 mood -1 (negative; rules -1, Claude -1); avoid TCS. Oil up, rupee down.", text)


if __name__ == "__main__":
    unittest.main()
