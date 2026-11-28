import datetime as dt
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

ins = load("trader-insider", "insider")
NSE = os.path.join(FIX, "nse")
OWN = os.path.join(FIX, "trader-insider")
TODAY = dt.date(2026, 11, 28)


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ins.main(args)
    return code, out.getvalue(), err.getvalue()


class Formatting(unittest.TestCase):
    def test_indian_grouping(self):
        self.assertEqual(ins.inr_group(1234567), "12,34,567")
        self.assertEqual(ins.rupees(123456.5, True), "₹1,23,456.50")
        self.assertEqual(ins.rupees(5000), "₹5,000")
        self.assertEqual(ins.crore(1000800000), "₹100.1 crore")
        self.assertEqual(ins.crore(8400000), "₹84,00,000")


class Deals(unittest.TestCase):
    def setUp(self):
        self.bulk = ins.parse_deals(read(os.path.join(NSE, "bulk.csv")), "bulk")
        self.block = ins.parse_deals(read(os.path.join(NSE, "block.csv")), "block")

    def test_parse_real_files(self):
        self.assertEqual((len(self.bulk), len(self.block)), (115, 11))
        r = self.bulk[0]
        self.assertEqual((r["date"], r["symbol"], r["name"], r["side"], r["qty"], r["price"]),
                         ("2026-11-27", "AGIIL", "THAKKAR NILESHKUMAR FARSHURAM HUF", "BUY",
                          1150000, 307.77))
        self.assertEqual(r["value"], 353935500)          # 1,150,000 x 307.77
        ob = next(x for x in self.block if x["name"] == "OLD BRIDGE MUTUAL FUND")
        self.assertEqual(ob["value"], 1000800000)        # 24,00,000 x 417 = 100.08 crore

    def test_block_deals_repeated_in_bulk_are_counted_once(self):
        rows = ins.drop_block_dupes(self.bulk + self.block)
        self.assertEqual(len(rows), 123)                 # 3 bulk copies of block deals dropped
        self.assertEqual(sum(1 for r in rows if r.get("in_bulk")), 3)
        igil = [r for r in rows if r["symbol"] == "IGIL"]
        buy = sum(r["value"] for r in igil if r["side"] == "BUY")
        sell = sum(r["value"] for r in igil if r["side"] == "SELL")
        self.assertEqual((buy, sell), (2800584927, 2800584927))

    def test_name_words_match_in_any_order(self):
        self.assertTrue(ins.name_match("OLD BRIDGE MUTUAL FUND", "mutual old bridge"))
        self.assertTrue(ins.name_match("DAMANI RADHAKISHAN SHIVKISHAN", "Radhakishan Damani"))
        self.assertFalse(ins.name_match("OLD BRIDGE MUTUAL FUND", "bridge capital"))
        self.assertTrue(ins.name_match("QE SECURITIES LLP", "qe sec"))   # word prefixes
        self.assertFalse(ins.name_match("QE SECURITIES LLP", "e securities"))


class Feeds(unittest.TestCase):
    def setUp(self):
        self.names, self.symbols = ins.parse_equity_list(read(os.path.join(NSE, "EQUITY_L.csv")))

    def test_sast_items_and_symbols(self):
        rows = ins.parse_sast(read(os.path.join(NSE, "Sast_Regulation29.xml")),
                              self.names, self.symbols)
        self.assertEqual(len(rows), 19)                  # 20 items, one exact duplicate
        first = rows[0]
        self.assertEqual(first["company"], "Rachana Infrastructure Limited")
        self.assertIsNone(first["symbol"])               # not in EQUITY_L
        self.assertEqual(first["name"], "Girishkumar Ochchhavlal Raval")
        self.assertEqual(first["published"], "2026-11-27T22:39")
        by = {r["company"]: r["symbol"] for r in rows}
        self.assertEqual(by["NCL Industries Limited"], "NCLIND")         # by company name
        self.assertEqual(by["Ahluwalia Contracts (India) Limited"], "AHLUCONT")
        self.assertEqual(by["Meesho Limited"], "MEESHO")

    def test_insider_xbrl_rows(self):
        link = ("https://nsearchives.nseindia.com/corporate/xbrl/"
                "IT_1197866_1662688_30042026102612_WEB.xml")
        rows = ins.parse_pit_xbrl(read(os.path.join(OWN, "xbrl", os.path.basename(link))), link)
        self.assertEqual(len(rows), 2)
        buy, sell = rows
        self.assertEqual((buy["symbol"], buy["name"], buy["category"], buy["side"]),
                         ("BAJAJFINSV", "Bajaj Holdings & Investment Limited", "Promoters", "BUY"))
        self.assertEqual((buy["qty"], buy["value"], buy["price"]), (2090050, 3700224520, 1770.4))
        self.assertEqual((buy["date"], buy["intimated"], buy["mode"]),
                         ("2026-04-27", "2026-04-29", "Market Purchase"))
        self.assertEqual((buy["pct_before"], buy["pct_after"]), (38.28, 38.41))
        self.assertEqual((sell["name"], sell["side"]), ("Bajaj Auto Holdings Limited", "SELL"))

    def test_pledges_are_not_buys(self):
        rows = ins.parse_pit_xbrl(read(os.path.join(
            OWN, "xbrl", "IT_1197858_1662307_30042026055528_WEB.xml")))
        self.assertEqual(rows[0]["side"], "PLEDGE REVOKE")

    def test_stale_insider_feed_is_reported(self):
        col = ins.Collector(ins.Fetcher([NSE, OWN]), TODAY)
        rows = col.pit()
        self.assertEqual(len(rows), 27)                  # 12 disclosures, 27 transactions
        stale = [n for n in col.notes if n.startswith("STALE")]
        self.assertEqual(len(stale), 1)
        self.assertIn("has not updated since 2026-05-02 (210 days ago)", stale[0])
        self.assertIn("NOT a picture of today's insider trades", stale[0])

    def test_fresh_feed_is_not_stale(self):
        col = ins.Collector(ins.Fetcher([NSE, OWN]), dt.date(2026, 5, 4))
        col.pit(read=False)
        self.assertFalse(any(n.startswith("STALE") for n in col.notes))
        col = ins.Collector(ins.Fetcher([NSE, OWN]), dt.date(2026, 12, 7))
        col.deals("bulk")
        self.assertTrue(col.notes[0].startswith("STALE: bulk.csv is for 2026-11-27"))


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.hist = os.path.join(self.tmp, "state", "deals-history.json")
        self.base = ["--offline", NSE, "--offline", OWN, "--today", "2026-11-28",
                     "--history", self.hist, "--portfolio", os.path.join(self.tmp, "pf.json"),
                     "--watchlist", os.path.join(self.tmp, "wl.json"),
                     "--plan", os.path.join(self.tmp, "plan.json")]

    def test_filters_side_value_and_client(self):
        code, out, err = run(["deals"] + self.base + ["--side", "BUY", "--min-value",
                                                      "500000000", "--json"])
        self.assertEqual(code, 0, err)
        rows = json.loads(out)["rows"]
        self.assertEqual([(r["source"], r["name"]) for r in rows],
                         [("block", "OLD BRIDGE MUTUAL FUND"),   # Stallion: 49.98 crore
                          ("bulk", "QE SECURITIES LLP"), ("bulk", "QE SECURITIES LLP"),
                          ("bulk", "ALPHAGREP SECURITIES PRIVATE LIMITED"),
                          ("bulk", "MICROCURVES TRADING PRIVATE LIMITED")])
        code, out, _ = run(["deals"] + self.base + ["--client", "old bridge"])
        self.assertIn("OLD BRIDGE MUTUAL FUND buy 24,00,000 shares of IGIL Intl Gemological "
                      "Inst Ltd at ₹417.00 = ₹100.1 crore (also in bulk.csv)", out)
        self.assertIn("Total: bought ₹100.1 crore, sold ₹0.", out)
        self.assertIn("not tips", out)
        self.assertNotIn(chr(0x2014), out)

    def test_flags_stocks_you_hold_or_watch(self):
        with open(os.path.join(self.tmp, "pf.json"), "w") as fh:
            json.dump({"cash": 50000, "positions": [{"symbol": "INDGN", "shares": 10}]}, fh)
        with open(os.path.join(self.tmp, "wl.json"), "w") as fh:
            json.dump({"hits": [{"symbol": "IGIL", "setups": ["orb"]}]}, fh)
        code, out, err = run(["deals"] + self.base + ["--only", "block"])
        self.assertEqual(code, 0, err)
        self.assertIn("RAJESH BHASKARAN NAIR buy 3,73,150 shares of INDGN Indegene Limited at "
                      "₹670.00 = ₹25.0 crore  <- INDGN: you hold it", out)
        self.assertIn("<- IGIL: on your watchlist", out)
        self.assertIn("On your list: IGIL, INDGN.", out)

    def test_promoter_buying(self):
        code, out, err = run(["pit"] + self.base + ["--category", "promoter", "--side", "BUY",
                                                    "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual([(r["symbol"], r["value"]) for r in doc["rows"]],
                         [("BAJAJFINSV", 3700224520), ("HCLTECH", 220277165),
                          ("HCLTECH", 122655032)])
        self.assertTrue(doc["notes"][0].startswith("STALE"))

    def test_side_filter_counts_sast_items_it_cannot_judge(self):
        code, out, _ = run(["sast"] + self.base + ["--side", "BUY"])
        self.assertEqual(code, 1)
        self.assertIn("nothing matches.", out)
        self.assertIn("(19 item(s) had no side or value", out)

    def test_alerts_once_per_item(self):
        state = os.path.join(self.tmp, "state", "insider.json")
        code, out, err = run(["new"] + self.base + ["--state", state, "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        # First run: the last 7 days only, so the stale insider items stay out.
        self.assertEqual(doc["new"], 145)                # 115 bulk + 11 block + 19 SAST
        self.assertEqual(len(doc["rows"]), 142)          # 3 bulk copies of block deals folded
        self.assertFalse(any(r["source"] == "pit" for r in doc["rows"]))
        code, out, _ = run(["new"] + self.base + ["--state", state])
        self.assertEqual(code, 1)
        self.assertIn("nothing new.", out)
        with open(state) as fh:
            self.assertEqual(len(json.load(fh)["seen"]), 172)   # 145 + 27 insider rows

    def test_history_builds_a_record_across_sessions(self):
        code, _, err = run(["deals"] + self.base)
        self.assertEqual(code, 0, err)
        day2 = os.path.join(self.tmp, "day2")
        os.makedirs(day2)
        with open(os.path.join(NSE, "block.csv"), encoding="utf-8") as fh:
            text = fh.read().replace("27-NOV-2026", "30-NOV-2026")
        with open(os.path.join(day2, "block.csv"), "w", encoding="utf-8") as fh:
            fh.write(text)
        args = [a if a != NSE else day2 for a in self.base]
        code, out, err = run(["deals", "--only", "block"] + args)
        self.assertEqual(code, 0, err)
        self.assertIn("History: 11 new row(s) recorded, 137 in", out)
        code, out, err = run(["history"] + self.base + ["--client", "old bridge mutual",
                                                        "--json"])
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["sessions"], ["2026-11-27", "2026-11-30"])
        self.assertEqual([r["date"] for r in doc["rows"]], ["2026-11-30", "2026-11-27"])

    def test_missing_source_is_a_clear_error(self):
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        code, out, err = run(["deals", "--offline", empty, "--history", self.hist])
        self.assertEqual(code, 2)
        self.assertIn("offline: no file bulk.csv", err)
        code, out, _ = run(["history", "--history", os.path.join(self.tmp, "none.json")])
        self.assertEqual(code, 1)
        self.assertIn("No history yet", out)


if __name__ == "__main__":
    unittest.main()
