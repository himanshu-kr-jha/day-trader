#!/usr/bin/env python3
"""trader-global: the self-improving gold and Bitcoin paper bot.

    python3 gbot.py seed                   # two years of hourly bars: Binance BTCUSDT, Yahoo GC=F
    python3 gbot.py lab                    # re-test every strategy, pick challengers (and a first champion)
    python3 gbot.py step                   # the hourly timer: new bars, paper trades
    python3 gbot.py daily --mail           # the 07:15 IST timer: fresh lab, report, email
    python3 gbot.py status
    python3 gbot.py promote GOLD 'ID' --yes
    python3 gbot.py install-timers --enable

PAPER ONLY. There is no broker code. Each asset is a separate paper sleeve in US dollars
(default $1,000 each) with costs modelled on a CFD broker such as XM: a spread on every fill
and a financing charge for each night a position is held. Those costs are estimates in
trader/global/config.json; change them to your broker's numbers.

Indian residents: XM is on the RBI's Alert List of unauthorised forex trading platforms, so this
bot never trades real money there. A demo account there, or this paper account, is practice only.
"""

import argparse
import contextlib
import datetime
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gengine as G  # noqa: E402

STATE = "trader/global"
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0)"
ASSETS = ("GOLD", "BTC")
DEFAULT_CONFIG = {
    "paper": True,
    "currency": "USD",
    "start_capital": 50000.0,     # each sleeve: $100,000 of paper money split between gold and Bitcoin
    "risk_pct": 1.0,              # of the sleeve's equity, lost if the stop fills at the stop
    "max_leverage": 3.0,          # position value at most 3x the sleeve's equity
    "lab_days": 540,              # the rolling window the lab tests on
    "promote": {"min_trades": 10, "min_days": 30, "beat_by_pct": 1.0, "max_dd": 0.10},
    "costs": {
        "GOLD": {"spread_abs": 0.30, "financing_pct_per_night": 0.02, "lot_step": 0.01,
                 "note": "per troy ounce; XM's gold spread is reported near 0.12, 0.30 is a cautious estimate"},
        "BTC": {"spread_pct": 0.05, "financing_pct_per_night": 0.06, "lot_step": 0.0001,
                "note": "crypto CFD financing is often near 20% a year; check your broker's swap"},
    },
}


class BotError(Exception):
    pass


def path(*p):
    return os.path.join(STATE, *p)


def read_json(p, default=None):
    if not os.path.exists(p):
        return default
    with open(p, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(p, doc):
    """Atomic write through a temporary file of its own, so two writers never share one."""
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(p) + ".", suffix=".tmp", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def state_lock():
    """One state-changing run at a time: the 15-minute step and the daily lab both rewrite the
    bars, the sleeves and the registry, and a timer catching up after sleep can start both at once."""
    os.makedirs(STATE, exist_ok=True)
    with open(path(".lock"), "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def config():
    c = read_json(path("config.json"))
    if c is None:
        c = json.loads(json.dumps(DEFAULT_CONFIG))
        os.makedirs(STATE, exist_ok=True)
        with open(path("config.json"), "w", encoding="utf-8") as fh:
            json.dump(c, fh, indent=2, ensure_ascii=False)
    return c


def now_utc():
    return int(time.time())


def log(msg):
    line = "%s %s" % (datetime.datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    os.makedirs(path("logs"), exist_ok=True)
    with open(path("logs", datetime.datetime.now(IST).strftime("%Y-%m-%d") + ".log"), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# ---------------------------------------------------------------- data

def _opener():
    tm = _sibling("trader-timemachine", "timemachine")     # its IPv4-first opener
    return tm._urlopen


_SIB = {}


def _sibling(folder, name):
    if name not in _SIB:
        import importlib.util
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location("g_" + name, os.path.join(here, folder, name + ".py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        _SIB[name] = m
    return _SIB[name]


def get(url, tries=3):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with _opener()(req, timeout=25) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.5 * (k + 1))
    raise BotError("%s: %s" % (url.split("?")[0], last))


def fetch_btc(since, tf=60):
    """Binance's public BTCUSDT klines (1h or 15m) from `since` (epoch seconds), completed bars only."""
    out, t = [], since * 1000
    end = now_utc()
    step = tf * 60
    while True:
        rows = get("https://data-api.binance.vision/api/v3/klines?symbol=BTCUSDT&interval=%s&limit=1000&startTime=%d"
                   % ("1h" if tf == 60 else "15m", t))
        if not rows:
            break
        for r in rows:
            ts = r[0] // 1000
            if ts + step <= end:
                out.append([ts, float(r[1]), float(r[2]), float(r[3]), float(r[4])])
        if len(rows) < 1000:
            break
        t = rows[-1][0] + step * 1000
    return out


def fetch_gold(rng, tf=60):
    """Yahoo's COMEX gold futures (GC=F), 1-hour or 15-minute bars, completed bars only, on the grid.
    Yahoo keeps 15-minute bars for 60 days only; the archive keeps them from then on."""
    step = tf * 60
    doc = get("https://query2.finance.yahoo.com/v8/finance/chart/GC%%3DF?range=%s&interval=%s"
              % (rng, "1h" if tf == 60 else "15m"))
    res = (doc.get("chart") or {}).get("result") or []
    if not res:
        raise BotError("Yahoo has no GC=F data: %s" % (doc.get("chart") or {}).get("error"))
    r = res[0]
    q = r["indicators"]["quote"][0]
    end = now_utc()
    out = []
    for i, ts in enumerate(r.get("timestamp") or []):
        o, h, l, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        if None in (o, h, l, c) or ts % step or ts + step > end:
            continue
        out.append([ts, o, h, l, c])
    return out


def _bars_file(asset, tf):
    return path("bars", asset + (".json" if tf == 60 else "-%dm.json" % tf))


def bars(asset, tf=60):
    return [tuple(b) for b in (read_json(_bars_file(asset, tf)) or [])]


def merge(asset, new, tf=60):
    old = {b[0]: list(b) for b in bars(asset, tf)}
    for b in new:
        old[b[0]] = b
    rows = [old[t] for t in sorted(old)]
    write_json(_bars_file(asset, tf), rows)
    return rows


TIMEFRAMES = (60, 15)


def update(asset, first=False, tf=60):
    first = first or len(bars(asset, tf)) < 100      # a fresh machine (or a lost cache) refetches the history
    if asset == "BTC":
        have = bars("BTC", tf)
        since = (have[-1][0] + tf * 60) if have and not first else now_utc() - 730 * 86400
        return merge("BTC", fetch_btc(since, tf), tf)
    if tf == 60:
        return merge("GOLD", fetch_gold("730d" if first else "5d"), tf)
    return merge("GOLD", fetch_gold("60d" if first or len(bars("GOLD", tf)) < 100 else "5d", tf), tf)


def update_all(asset, first=False):
    out = {}
    for tf in TIMEFRAMES:
        out[tf] = update(asset, first, tf)
    return out


# ---------------------------------------------------------------- lab, champions, sleeves

def costs_for(cfg, asset):
    return G.make_costs(cfg["costs"][asset])


def lab(asset, cfg, now=None):
    rows = [tuple(b) for b in bars(asset)]
    if len(rows) < 2000:
        raise BotError("%s has %d bars; run `gbot.py seed`" % (asset, len(rows)))
    now = now or rows[-1][0] + G.HOUR
    lo = now - cfg["lab_days"] * 86400
    window = [b for b in rows if b[0] >= lo]
    split = window[len(window) * 2 // 3][0]
    costs = costs_for(cfg, asset)
    out = []
    series = {60: window}
    for tf in TIMEFRAMES:
        if tf != 60:
            series[tf] = [b for b in bars(asset, tf) if b[0] >= lo]
    for s in G.grid(asset):
        w = series.get(s.tf) or []
        if len(w) < 500:
            continue      # not enough bars at this size yet (gold's 15-minute history starts at 60 days)
        acct = G.run(s, w, cfg["start_capital"], cfg, costs)
        cut = w[len(w) * 2 // 3][0]   # each bar series splits at its own two-thirds point
        tr = [t for t in acct["trades"] if t["entry_t"] < cut]
        te = [t for t in acct["trades"] if t["entry_t"] >= cut]
        dd_test, dd_train = drawdown(te, cfg["start_capital"]), drawdown(tr, cfg["start_capital"])
        st_tr, st_te = G.stats(tr, cfg["start_capital"]), G.stats(te, cfg["start_capital"])
        out.append({"id": s.id, "name": s.describe(), "tf": s.tf, "test_from": iso(cut), "bars": len(w),
                    "train": st_tr, "test": st_te, "test_dd": dd_test,
                    "train_dd": dd_train, "score": G.score(st_tr, st_te, dd_train, dd_test)})
    out.sort(key=lambda r: -r["score"])
    mid = next(i for i, b in enumerate(window) if b[0] >= split)
    hold = {"train_pct": round(100 * (window[mid][4] / window[0][4] - 1), 2),
            "test_pct": round(100 * (window[-1][4] / window[mid][4] - 1), 2)}
    return {"asset": asset, "window": [iso(window[0][0]), iso(window[-1][0])], "test_from": iso(split), "rows": out,
            "buy_hold": hold}


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")


def drawdown(trades, start):
    eq, peak, dd = start, start, 0.0
    for t in trades:
        eq += t["net"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak if peak else 0)
    return round(dd, 4)


def registry():
    return read_json(path("registry.json"), {"assets": {}})


def sleeve_state(asset):
    return read_json(path("sleeves", asset + ".json"))


def forward(asset, sid, since_t, cfg):
    rows = [tuple(b) for b in bars(asset, G.from_id(sid).tf)]
    lo = rows[-1][0] - cfg["lab_days"] * 86400
    window = [b for b in rows if b[0] >= lo]
    acct = G.run(G.from_id(sid), window, cfg["start_capital"], cfg, costs_for(cfg, asset))
    tr = [t for t in acct["trades"] if t["entry_t"] >= since_t]
    st = G.stats(tr, cfg["start_capital"])
    st.update({"days": max(0, (rows[-1][0] - since_t) // 86400), "max_dd": drawdown(tr, cfg["start_capital"])})
    return st


def refresh(cfg, mail=False):
    reg = registry()
    rep = {"date": datetime.datetime.now(IST).date().isoformat(), "paper": True, "assets": {}}
    for asset in ASSETS:
        lg = lab(asset, cfg)
        a = reg["assets"].setdefault(asset, {})
        now_t = bars(asset)[-1][0] + G.HOUR
        if "champion" not in a:
            best = lg["rows"][0]
            a.update({"champion": best["id"], "since": iso(now_t),
                      "history": [{"date": iso(now_t), "event": "champion", "id": best["id"],
                                   "why": "first lab: best score on the weaker of the two halves"}], "challengers": {}})
        champ = a["champion"]
        for r in [r for r in lg["rows"] if r["id"] != champ and r["score"] > 0][:3]:
            a["challengers"].setdefault(r["id"], {"added_t": now_t, "added": iso(now_t)})
        chal = []
        prop = None
        for sid, v in a["challengers"].items():
            f = forward(asset, sid, v["added_t"], cfg)
            c = forward(asset, champ, v["added_t"], cfg)
            chal.append({"id": sid, "name": G.from_id(sid).describe(), "added": v["added"], "forward": f, "champion_same": c})
            P = cfg["promote"]
            if (not prop and f["n"] >= P["min_trades"] and f["days"] >= P["min_days"] and f["max_dd"] <= P["max_dd"]
                    and f["ret_pct"] >= c["ret_pct"] + P["beat_by_pct"]):
                prop = {"id": sid, "name": G.from_id(sid).describe(), "forward": f, "champion_same": c}
        sl = sleeve_state(asset)
        rep["assets"][asset] = {"champion": {"id": champ, "name": G.from_id(champ).describe(), "since": a["since"]},
                                "league": lg, "challengers": chal, "proposal": prop,
                                "sleeve": {k: sl[k] for k in ("equity", "pos", "max_dd")} if sl else None,
                                "recent": (sl or {}).get("trades", [])[-5:]}
    write_json(path("registry.json"), reg)
    write_json(path("reports", rep["date"] + ".json"), rep)
    text = report_text(rep, cfg)
    with open(path("reports", rep["date"] + ".md"), "w", encoding="utf-8") as fh:
        fh.write(text)
    log("report written: %s" % path("reports", rep["date"] + ".md"))
    if mail:
        send(path("reports", rep["date"] + ".md"), "Gold and BTC paper bot %s" % rep["date"])
    return rep, text


def money(x):
    return "$%s" % format(round(x, 2), ",.2f")


def report_text(rep, cfg):
    L = ["Gold and Bitcoin paper bot, %s (paper only, no real orders)" % rep["date"], ""]
    for asset, r in rep["assets"].items():
        sl = r["sleeve"]
        L.append("%s: %s" % (asset, ("paper sleeve %s (started %s)" % (money(sl["equity"]), money(cfg["start_capital"])))
                             if sl else "the hourly bot has not started yet"))
        L.append("  Champion since %s: %s" % (r["champion"]["since"], r["champion"]["name"]))
        if sl and sl.get("pos"):
            p = sl["pos"]
            L.append("  Open: %s %s units at %s, stop %s" % ("long" if p["side"] > 0 else "short", p["units"],
                                                           money(p["entry"]), money(p["stop"])))
        for t in r["recent"]:
            L.append("  %s %s -> %s, %s, net %s (%+.2fR)" % (t["side"], money(t["entry"]), money(t["exit"]), t["why"],
                                                          money(t["net"]), t["R"]))
        lg = r["league"]
        L.append("  League (%s to %s, test from %s; the score is the weaker half):" % (
            lg["window"][0], lg["window"][1], lg["test_from"]))
        L.append("    buy and hold: train %+.2f%%, test %+.2f%% (no costs, no stop: the bar to beat)" % (
            lg["buy_hold"]["train_pct"], lg["buy_hold"]["test_pct"]))
        for row in lg["rows"][:6]:
            L.append("    %+8.2f  %-60s test %3d trades %+7.2f%%, train %+7.2f%%" % (
                row["score"], row["name"][:60], row["test"]["n"], row["test"]["ret_pct"], row["train"]["ret_pct"]))
        for c in r["challengers"]:
            L.append("  Challenger since %s: %s: %d trades, %+.2f%% (champion same days %+.2f%%)" % (
                c["added"], c["name"], c["forward"]["n"], c["forward"]["ret_pct"], c["champion_same"]["ret_pct"]))
        if r["proposal"]:
            L.append("  PROPOSAL: switch to %s. Nothing changes until you say yes:" % r["proposal"]["name"])
            L.append("    python3 trader-global/gbot.py promote %s '%s' --yes" % (asset, r["proposal"]["id"]))
        L.append("")
    L.append("Costs are estimates of a CFD broker's spread and overnight financing (trader/global/config.json).")
    L.append("Indian residents: XM is on the RBI's Alert List; keep this to paper or a demo account.")
    L.append("Education and tooling, not financial advice.")
    return "\n".join(L) + "\n"


def send(file_path, subject):
    exe = os.path.expanduser("~/.local/bin/mail-me")
    if not os.path.exists(exe):
        log("mail-me not installed")
        return 1
    with open(file_path, encoding="utf-8") as fh:
        body = fh.read()
    for k in range(3):
        try:
            r = subprocess.run([exe, "-s", subject, "-b", body], capture_output=True, text=True, timeout=150)
            out = (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            out = "timed out"
        log("mail-me (try %d): %s" % (k + 1, out.splitlines()[-1] if out else "no output"))
        if "Sent to" in out:
            return 0
        time.sleep(60)
    return 1


def step_all(cfg, now=None):
    reg = registry()
    for asset in ASSETS:
        try:
            allrows = update_all(asset)
        except BotError as e:
            log("%s: data problem, skipped this step: %s" % (asset, e))
            continue
        a = reg["assets"].get(asset)
        if not a:
            log("%s: no champion yet; run `gbot.py lab` or `daily` first" % asset)
            continue
        sl = sleeve_state(asset)
        strat = G.from_id(a["champion"])
        rows = [tuple(b) for b in allrows[strat.tf]]
        strat.prepare(rows)
        if sl is None or sl.get("strategy") != a["champion"]:
            # A new sleeve, or a promoted strategy, never back-trades. It joins the position the strategy
            # holds in its own backtest at this bar (or the change it decided on this bar), filled at the
            # NEXT bar's open with a stop from the current volatility, the same way any new entry is.
            sl = dict(G.new_account(cfg["start_capital"]) if sl is None else sl, strategy=a["champion"],
                      last_t=rows[-1][0], started=iso(rows[-1][0]))
            sl.setdefault("events", [])
            lo = rows[-1][0] - cfg["lab_days"] * 86400
            window = [b for b in rows if b[0] >= lo]
            bt = G.run(G.from_id(a["champion"]), window, cfg["start_capital"], cfg, costs_for(cfg, asset))
            want = bt["pending"]["want"] if bt.get("pending") else (bt["pos"]["side"] if bt.get("pos") else 0)
            cur = sl["pos"]["side"] if sl.get("pos") else 0
            if want != cur:
                sl["pending"] = {"want": want, "stop_dist": strat.stop_dist(len(rows) - 1), "decided_t": rows[-1][0],
                                 "joined": True}
            ev = "%s: paper sleeve of %s on %s; joins the strategy's current stance (%s) at the next bar's open" % (
                asset, money(sl["equity"]), strat.describe(), {1: "long", -1: "short", 0: "flat"}[want])
            sl["events"].append(ev)
            write_json(path("sleeves", asset + ".json"), sl)
            log(ev)
            continue
        idx = {b[0]: i for i, b in enumerate(rows)}
        start_i = idx.get(sl["last_t"], None)
        if start_i is None:
            log("%s: the last processed bar is missing from the data; waiting" % asset)
            continue
        n0 = len(sl["trades"])
        had = sl.get("pos")
        for i in range(start_i + 1, len(rows)):
            G.step(sl, strat, i, cfg, costs_for(cfg, asset))
            sl["last_t"] = rows[i][0]
        for t in sl["trades"][n0:]:
            ev = "%s: closed %s at %s (%s), net %s, sleeve %s" % (asset, t["side"], money(t["exit"]), t["why"],
                                                                money(t["net"]), money(t["equity"]))
            sl["events"].append(ev)
            log(ev)
        if sl.get("pos") and sl["pos"] is not had and (not had or had.get("t") != sl["pos"]["t"]):
            p = sl["pos"]
            ev = "%s: opened %s %s units at %s, stop %s" % (asset, "long" if p["side"] > 0 else "short", p["units"],
                                                            money(p["entry"]), money(p["stop"]))
            sl["events"].append(ev)
            log(ev)
        write_json(path("sleeves", asset + ".json"), sl)
    return 0


UNIT = """[Unit]
Description=%(d)s

[Service]
Type=oneshot
WorkingDirectory=%(cwd)s
ExecStart=%(cmd)s
TimeoutStartSec=30min
"""
TIMER = """[Unit]
Description=%(d)s

[Timer]
OnCalendar=%(cal)s
Persistent=true

[Install]
WantedBy=timers.target
"""


def install_timers(enable):
    d = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(d, exist_ok=True)
    me, py, cwd = os.path.abspath(__file__), sys.executable, os.path.abspath(".")
    jobs = [("trader-global-step", "trader-global: paper step every 15 minutes", "*-*-* *:03,18,33,48:00", "%s %s step" % (py, me)),
            ("trader-global-daily", "trader-global: lab and report", "*-*-* 07:15:00 Asia/Kolkata",
             "%s %s daily --mail" % (py, me))]
    for name, desc, cal, cmd in jobs:
        with open(os.path.join(d, name + ".service"), "w") as fh:
            fh.write(UNIT % {"d": desc, "cwd": cwd, "cmd": cmd})
        with open(os.path.join(d, name + ".timer"), "w") as fh:
            fh.write(TIMER % {"d": desc, "cal": cal})
        print("wrote %s (%s)" % (name, cal))
    if enable:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        for name, *_ in jobs:
            subprocess.run(["systemctl", "--user", "enable", "--now", name + ".timer"], check=False)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="trader-global: gold and Bitcoin paper bot (paper only)")
    sub = ap.add_subparsers(dest="cmd")
    sub.add_parser("seed")
    sub.add_parser("lab")
    sub.add_parser("step")
    p = sub.add_parser("daily")
    p.add_argument("--mail", action="store_true")
    sub.add_parser("status")
    p = sub.add_parser("promote")
    p.add_argument("asset", choices=ASSETS)
    p.add_argument("id")
    p.add_argument("--yes", action="store_true")
    p = sub.add_parser("install-timers")
    p.add_argument("--enable", action="store_true")
    a = ap.parse_args(argv)
    with (state_lock() if a.cmd in MUTATING else contextlib.nullcontext()):
        return _dispatch(a, ap)


MUTATING = ("seed", "lab", "daily", "step", "promote")


def _dispatch(a, ap):
    cfg = config()
    try:
        if a.cmd == "seed":
            for asset in ASSETS:
                for tf, rows in update_all(asset, first=True).items():
                    log("%s: %d bars of %d minutes, %s to %s" % (asset, len(rows), tf, iso(rows[0][0]), iso(rows[-1][0])))
            return 0
        if a.cmd in ("lab", "daily"):
            if a.cmd == "daily":
                for asset in ASSETS:
                    try:
                        update_all(asset)
                    except BotError as e:
                        log("%s: %s" % (asset, e))
            rep, text = refresh(cfg, mail=getattr(a, "mail", False))
            print(text)
            return 0
        if a.cmd == "step":
            return step_all(cfg)
        if a.cmd == "status":
            reg = registry()
            for asset in ASSETS:
                x = reg["assets"].get(asset)
                sl = sleeve_state(asset)
                print("%s: champion %s; sleeve %s" % (asset, G.from_id(x["champion"]).describe() if x else "none",
                                                      money(sl["equity"]) if sl else "not started"))
                for e in (sl or {}).get("events", [])[-5:]:
                    print("   " + e)
            return 0
        if a.cmd == "promote":
            reg = registry()
            x = reg["assets"].get(a.asset)
            if not x:
                raise BotError("no %s registry yet" % a.asset)
            G.from_id(a.id)
            if not a.yes:
                print("Would make %s the %s champion. Nothing changed: add --yes." % (G.from_id(a.id).describe(), a.asset))
                return 1
            x["history"].append({"date": iso(now_utc()), "event": "promote", "id": a.id, "from": x["champion"]})
            x["champion"] = a.id
            x["since"] = iso(now_utc())
            x["challengers"].pop(a.id, None)
            write_json(path("registry.json"), reg)
            print("%s champion is now %s." % (a.asset, G.from_id(a.id).describe()))
            return 0
        if a.cmd == "install-timers":
            return install_timers(a.enable)
    except BotError as e:
        print("gbot.py: %s" % e, file=sys.stderr)
        return 1
    ap.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
