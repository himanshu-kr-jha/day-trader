import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import ROOT, FIX

sys.path.insert(0, os.path.join(ROOT, "trader-global"))
import gengine as G  # noqa: E402
import gbot as B  # noqa: E402

CFG = {"start_capital": 1000.0, "risk_pct": 1.0, "max_leverage": 3.0}


def load(asset):
    with open(os.path.join(FIX, "trader-global", asset + "-1h.json")) as fh:
        return [tuple(b) for b in json.load(fh)]


BARS = {a: load(a) for a in ("BTC", "GOLD")}
COSTS = {a: G.make_costs(B.DEFAULT_CONFIG["costs"][a]) for a in ("BTC", "GOLD")}


class NoLookahead(unittest.TestCase):
    """Every strategy decides bar i the same way whether or not later bars exist."""

    def test_every_strategy_in_both_grids(self):
        for asset in ("BTC", "GOLD"):
            bars = BARS[asset]
            for s in G.grid(asset):
                full = G.from_id(s.id)
                full.prepare(bars)
                for cut in (900, 1700, 2500):
                    part = G.from_id(s.id)
                    part.prepare(bars[:cut + 1])
                    for i in range(cut - 60, cut + 1):
                        for pos in (-1, 0, 1):
                            self.assertEqual(full.signal(i, pos), part.signal(i, pos), (asset, s.id, i, pos))
                        self.assertAlmostEqual(full.stop_dist(i), part.stop_dist(i), places=9)


class Account(unittest.TestCase):
    def test_hourly_steps_equal_one_backtest(self):
        """The live bot stepping each new hour ends where one backtest over the same bars ends."""
        for asset, sid in (("BTC", "ema:atr_stop=3.0,fast=48,short=1,slow=240"),
                           ("GOLD", "ema:atr_stop=3.0,fast=12,short=1,slow=72")):
            bars = BARS[asset]
            one = G.run(G.from_id(sid), bars, 1000.0, CFG, COSTS[asset])
            live = G.new_account(1000.0)
            for cut in range(400, len(bars) + 1, 97):     # wake up at irregular hours
                s = G.from_id(sid)
                s.prepare(bars[:cut])
                for i in range(live.get("_next", 0), cut):
                    G.step(live, s, i, CFG, COSTS[asset])
                live["_next"] = cut
            s = G.from_id(sid)
            s.prepare(bars)
            for i in range(live["_next"], len(bars)):
                G.step(live, s, i, CFG, COSTS[asset])
            self.assertEqual([(t["entry_t"], t["exit_t"], t["net"]) for t in live["trades"]],
                             [(t["entry_t"], t["exit_t"], t["net"]) for t in one["trades"]], asset)
            self.assertGreater(len(one["trades"]), 5)

    def test_fills_risk_and_costs(self):
        bars = BARS["BTC"]
        acct = G.run(G.from_id("ema:atr_stop=3.0,fast=48,short=1,slow=240"), bars, 1000.0, CFG, COSTS["BTC"])
        for t in acct["trades"]:
            # a decision at a close fills at a later open: never inside the deciding bar
            self.assertGreater(t["entry_t"], 0)
            self.assertLessEqual(t["entry_t"], t["exit_t"])
            if t["why"] == "stop":
                self.assertLess(t["R"], 0.05)        # a stop costs about 1R plus costs, never a big win
                self.assertGreater(t["R"], -3.0)
        # the position never exceeded 3x the equity at entry
        self.assertTrue(all(t["units"] * t["entry"] <= 3.0 * 1000.0 * 1.6 for t in acct["trades"]))

    def test_rollovers(self):
        day = 86400
        t0 = 20000 * day + 21 * 3600            # 21:00 UTC
        self.assertEqual(G.rollovers(t0, t0 + 3600), 1)        # held through 22:00
        self.assertEqual(G.rollovers(t0, t0 + 600), 0)
        self.assertEqual(G.rollovers(t0 + 2 * 3600, t0 + 2 * 3600 + 3 * day), 3)

    def test_score_needs_both_halves(self):
        good = {"n": 40, "ret_pct": 8.0}
        bad = {"n": 40, "ret_pct": -5.0}
        self.assertLess(G.score(bad, good, 0.02, 0.02), 0)
        self.assertGreater(G.score(good, good, 0.02, 0.02), 0)
        self.assertEqual(G.score({"n": 0, "ret_pct": 0}, good, 0, 0), -99.0)

    def test_ids_round_trip(self):
        for a in ("BTC", "GOLD"):
            for s in G.grid(a):
                self.assertEqual(G.from_id(s.id).id, s.id)


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cwd = os.getcwd()
        os.chdir(self.d)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.d)

    def run_cli(self, argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = B.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_lab_report_and_promote(self):
        cfg = B.config()
        cfg["lab_days"] = 100
        for a in ("BTC", "GOLD"):
            B.write_json(B.path("bars", a + ".json"), [list(b) for b in BARS[a]])
        rep, text = B.refresh(cfg)
        self.assertIn("paper only, no real orders", text)
        self.assertIn("buy and hold", text)
        self.assertIn("RBI's Alert List", text)
        reg = B.registry()
        self.assertEqual(set(reg["assets"]), {"BTC", "GOLD"})
        champ = reg["assets"]["GOLD"]["champion"]
        other = next(s.id for s in G.grid("GOLD") if s.id != champ)
        code, out, _ = self.run_cli(["promote", "GOLD", other])
        self.assertEqual(code, 1)
        self.assertEqual(B.registry()["assets"]["GOLD"]["champion"], champ)
        code, out, _ = self.run_cli(["promote", "GOLD", other, "--yes"])
        self.assertEqual(code, 0)
        self.assertEqual(B.registry()["assets"]["GOLD"]["champion"], other)

    def test_a_new_sleeve_joins_the_backtest_stance_at_the_next_open(self):
        cfg = B.config()
        cfg["lab_days"] = 100
        B.write_json(B.path("bars", "BTC.json"), [list(b) for b in BARS["BTC"][:-1]])
        B.write_json(B.path("bars", "GOLD.json"), [list(b) for b in BARS["GOLD"]])
        B.refresh(cfg)
        champ = B.registry()["assets"]["BTC"]["champion"]
        rows = BARS["BTC"][:-1]
        lo = rows[-1][0] - cfg["lab_days"] * 86400
        bt = G.run(G.from_id(champ), [b for b in rows if b[0] >= lo], cfg["start_capital"], cfg, COSTS["BTC"])
        want = bt["pending"]["want"] if bt.get("pending") else (bt["pos"]["side"] if bt.get("pos") else 0)
        real_update = B.update
        B.update = lambda asset, first=False, tf=60: B.bars(asset, tf)      # no network in tests
        try:
            B.step_all(cfg)
            sl = B.sleeve_state("BTC")
            self.assertEqual(sl["equity"], cfg["start_capital"])
            self.assertIsNone(sl["pos"])                         # nothing fills until the next bar
            self.assertEqual((sl["pending"] or {}).get("want", 0), want)
            B.write_json(B.path("bars", "BTC.json"), [list(b) for b in BARS["BTC"]])
            B.step_all(cfg)
            sl = B.sleeve_state("BTC")
            if want:
                self.assertEqual(sl["pos"]["side"], want)
                self.assertEqual(sl["pos"]["t"], BARS["BTC"][-1][0])   # filled at the new bar's open
        finally:
            B.update = real_update

    def test_concurrent_writers_never_share_a_temp_file(self):
        """The 15-minute step and the daily lab once wrote BTC.json at the same moment and one
        crashed with FileNotFoundError on BTC.json.tmp."""
        import threading
        p = B.path("bars", "BTC.json")
        errors, go = [], threading.Barrier(4)

        def writer(n):
            go.wait()
            try:
                for i in range(150):
                    B.write_json(p, [[n, i]])
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(B.read_json(p)), 1)
        self.assertEqual([f for f in os.listdir(os.path.dirname(p)) if f.endswith(".tmp")], [])

    def test_state_changing_runs_take_turns(self):
        import fcntl
        with B.state_lock():
            with open(B.path(".lock"), "a") as fh:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with open(B.path(".lock"), "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)      # free again once the run ends
            fcntl.flock(fh, fcntl.LOCK_UN)

    def test_paper_only(self):
        for f in ("gbot.py", "gengine.py"):
            with open(os.path.join(ROOT, "trader-global", f), encoding="utf-8") as fh:
                src = fh.read().lower()
            for word in ("metatrader", "order_send", "api_key", "secret", "/api/v3/order"):
                self.assertNotIn(word, src, (f, word))


if __name__ == "__main__":
    unittest.main()
