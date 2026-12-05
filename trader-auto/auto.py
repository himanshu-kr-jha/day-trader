#!/usr/bin/env python3
"""trader-auto: the self-improving paper-trading bot for NSE.

    python3 auto.py seed                    # build the bar archive from Yahoo's last 60 days
    python3 auto.py run-day                 # trade today on paper with the champion strategy
    python3 auto.py nightly                 # archive today, re-test every strategy, write the report
    python3 auto.py status                  # champion, account, open position, challengers
    python3 auto.py promote ID --yes        # make a challenger the champion (only with your yes)
    python3 auto.py install-timers          # systemd user timers: run-day 09:05, nightly 16:15, review 16:45

PAPER ONLY. Nothing here can reach a broker or an exchange: there is no order code at all.
The bot trades a separate paper account in trader/auto/, not the manual one in
trader/portfolio.json. It needs no yes per trade because it never places a real order; the
user's yes is needed only to change the strategy (promote).

How it improves without fooling itself:
  - one engine (engine.py) for live trading and for backtests, so a backtest is the bot;
  - every strategy in the grid is re-tested each night on a rolling window, scored only on
    the last third of the window it was not ranked on, shrunk by sample size;
  - the best few become challengers and are then judged on days AFTER they were picked
    (a forward test); a challenger is proposed only when that forward record beats the
    champion on enough trades and days; the switch waits for the user's yes;
  - the focus list and the breadth pool are rebuilt every morning from the prior 20 sessions
    only, so no future data leaks into a past day.
"""

import argparse
import concurrent.futures as cf
import datetime
import gzip
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import engine as E  # noqa: E402
import mood as M  # noqa: E402

tm, size = E.tm, E.size
scan = E._load("trader-scanner", "scan")

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
STATE = "trader/auto"
WINDOW = 60                  # sessions in the lab's rolling window
FOCUS_RANGE = 3.3            # average day range, %, to be in the focus list
MIN_TURNOVER_CR = 25.0       # average daily turnover, rupees crore, to be in the pool
PROMOTE = {"min_trades": 20, "min_days": 15, "beat_by_pct": 1.0, "max_dd": 0.06}
CHALLENGERS = 3
START_CAPITAL = 5000.0
DEFAULT_CHAMPION = ("orb:entry_by=09:45,min_breadth=0.5,or_bars=3,stop=or_low,target_r=2.0")


class AutoError(Exception):
    pass


# ---------------------------------------------------------------- files

def path(*parts):
    return os.path.join(STATE, *parts)


def read_json(p, default=None):
    if not os.path.exists(p):
        return default
    opener = gzip.open if p.endswith(".gz") else open
    with opener(p, "rt", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(p, doc):
    d = os.path.dirname(p) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(p) + ".", suffix=".tmp", dir=d)
    os.close(fd)
    opener = gzip.open if p.endswith(".gz") else open
    try:
        with opener(tmp, "wt", encoding="utf-8") as fh:
            json.dump(doc, fh, indent=None if p.endswith(".gz") else 1, ensure_ascii=False)
        os.replace(tmp, p)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def config():
    cfg = read_json("trader/config.json", {}) or {}
    return cfg


def now_ist():
    return datetime.datetime.now(IST)


def log(msg):
    line = "%s %s" % (now_ist().strftime("%Y-%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    os.makedirs(path("logs"), exist_ok=True)
    with open(path("logs", now_ist().strftime("%Y-%m-%d") + ".log"), "a", encoding="utf-8") as fh:
        fh.write(line + "\n")


# ---------------------------------------------------------------- the archive

def universe():
    p = "trader/universe.txt"
    if not os.path.exists(p):
        raise AutoError("no trader/universe.txt: run trader-scanner's `scan.py universe` once")
    return [l.split("|")[0].strip() for l in open(p, encoding="utf-8") if l.strip() and not l.startswith("#")]


def fetch_v8(sym, rng):
    url = "https://query2.finance.yahoo.com/v8/finance/chart/%s?range=%s&interval=5m" % (tm.yahoo_symbol(sym), rng)
    last = None
    for attempt in range(3):
        try:
            text = tm._get(url) if hasattr(tm, "_get") else None
            return json.loads(text)["chart"]["result"][0]
        except Exception as e:  # noqa: BLE001 - one bad symbol never stops the bot
            last = e
            time.sleep(1.0 + attempt)
    raise AutoError("%s: %s" % (sym, last))


def sessions_from_result(res, now_utc):
    """Yahoo v8 result -> {date: [72 bars]} for every complete-enough session (gaps filled flat)."""
    _, bars, _ = tm.parse_bars(res, now_utc, None)
    out = {}
    for d, slots in tm.split_sessions(bars).items():
        if 0 not in slots:
            continue
        seq, prev = [], None
        top = max(slots)
        for i in range(top + 1):
            b = slots.get(i)
            if b is None:
                c = prev[3]
                seq.append((c, c, c, c, 0))
            else:
                seq.append((b["o"], b["h"], b["l"], b["c"], b["v"] or 0))
            prev = seq[-1]
        out[d] = seq
    return out


def fetch_many(symbols, rng, now_utc, workers=4):
    got, failed = {}, {}

    def one(s):
        try:
            return s, sessions_from_result(fetch_v8(s, rng), now_utc), None
        except Exception as e:  # noqa: BLE001
            return s, None, str(e)

    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for s, sess, err in ex.map(one, symbols):
            if sess is None:
                failed[s] = err
            else:
                got[s] = sess
    return got, failed


def archive_days():
    d = path("bars")
    if not os.path.isdir(d):
        return []
    return sorted(f[:10] for f in os.listdir(d) if f.endswith(".json.gz"))


def load_day(date):
    doc = read_json(path("bars", date + ".json.gz"))
    doc["bars"] = {s: [tuple(b) for b in v] for s, v in doc["bars"].items()}
    return doc


def store(got, only_complete_before=None):
    """Write each complete session (72 bars) to trader/auto/bars/DATE.json.gz, merging symbols."""
    by_date = {}
    for s, sess in got.items():
        for d, seq in sess.items():
            if len(seq) < E.SLOTS:
                continue
            if only_complete_before and d >= only_complete_before:
                continue
            by_date.setdefault(d, {})[s] = [list(b) for b in seq[:E.SLOTS]]
    written = []
    for d, bars in sorted(by_date.items()):
        p = path("bars", d + ".json.gz")
        old = read_json(p, {"date": d, "bars": {}}) if os.path.exists(p) else {"date": d, "bars": {}}
        old["bars"].update(bars)
        write_json(p, old)
        written.append(d)
    return written


def day_inputs(days_docs, i, account, cfg):
    """The tradable view of day i, built only from sessions before it: the pool (liquid and
    affordable), the focus list (volatile pool stocks), breadth over the pool, previous closes."""
    hist = days_docs[max(0, i - 20):i]
    today = days_docs[i]
    if len(hist) < 10:
        return None
    usable = account * (1 - float(cfg.get("cash_buffer_pct") or 0) / 100.0)
    pool, focus, turnover, prev_close = [], [], {}, {}
    for s in today["bars"]:
        rows = [h["bars"][s] for h in hist if s in h["bars"]]
        if len(rows) < 10:
            continue
        last_close = rows[-1][E.LAST][3]
        turn = sum(sum(b[3] * b[4] for b in D) for D in rows) / len(rows) / 1e7
        rng = sum(100.0 * (max(b[1] for b in D) - min(b[2] for b in D)) / D[0][0] for D in rows) / len(rows)
        prev_close[s] = last_close
        turnover[s] = turn
        if turn >= MIN_TURNOVER_CR and last_close <= usable:
            pool.append(s)
            if rng > FOCUS_RANGE:
                focus.append(s)
    breadth = E.breadth_of({s: today["bars"][s] for s in pool})
    return {"date": today["date"], "bars": {s: today["bars"][s] for s in focus}, "breadth": breadth,
            "prev_close": prev_close, "turnover": turnover, "pool": pool, "focus": focus,
            "mood": M.load(today["date"])}


def all_inputs(dates, account, cfg):
    docs = [load_day(d) for d in dates]
    out = []
    for i in range(len(docs)):
        v = day_inputs(docs, i, account, cfg)
        if v:
            out.append(v)
    return out


# ---------------------------------------------------------------- registry

def registry():
    r = read_json(path("registry.json"))
    if r is None:
        today = now_ist().date().isoformat()
        r = {"champion": DEFAULT_CHAMPION, "since": today, "challengers": {}, "history": [
            {"date": today, "event": "champion", "id": DEFAULT_CHAMPION, "why": "chosen by the 28 Nov 2026 study"}]}
        write_json(path("registry.json"), r)
    return r


def account():
    a = read_json(path("account.json"))
    if a is None:
        a = {"start": START_CAPITAL, "cash": START_CAPITAL, "created": now_ist().date().isoformat(), "paper": True}
        write_json(path("account.json"), a)
    return a


# ---------------------------------------------------------------- live paper trading

def closed_reason(day):
    return tm.closed_reason(day, None)


def live_day_inputs(cfg, acct, now):
    """Today's partial session: focus OHLC bars and pool breadth, from Yahoo, plus yesterday-based lists."""
    dates = archive_days()
    if len(dates) < 10:
        raise AutoError("the archive has %d sessions; run `auto.py seed` first" % len(dates))
    docs = [load_day(d) for d in dates[-20:]]
    today = {"date": now.date().isoformat(), "bars": {s: [] for s in docs[-1]["bars"]}}
    base = day_inputs(docs + [today], len(docs), acct, cfg)
    if base is None:
        raise AutoError("not enough history for today's lists")
    now_utc = now.astimezone(datetime.timezone.utc).replace(tzinfo=None)
    got, failed = fetch_many(sorted(set(base["pool"])), "1d", now_utc)
    d = now.date().isoformat()
    bars = {s: sess.get(d, []) for s, sess in got.items()}
    base["bars"] = {s: bars.get(s, []) for s in base["focus"]}
    base["breadth"] = E.breadth_of({s: bars[s] for s in base["pool"] if bars.get(s)}) if bars else [0.0] * E.SLOTS
    base["failed"] = failed
    base["n_bars"] = max((len(v) for v in bars.values()), default=0)
    return base


def ledger_path(date):
    return path("ledger", date + ".json")


def run_live(once=False, now_fn=now_ist, sleep=time.sleep, until=None):
    """until: an IST time (datetime.time) to stop at, so a session can be split across two jobs
    (a cloud runner has a 6-hour limit); the next run picks the ledger up where this one left it."""
    cfg = config()
    reg = registry()
    strat = E.from_id(reg["champion"])
    started = now_fn()
    day = started.date()
    why = closed_reason(day)
    if why:
        log("NSE is closed today (%s): nothing to do" % why)
        return 0
    led = read_json(ledger_path(day.isoformat())) or {
        "date": day.isoformat(), "strategy": reg["champion"], "started": started.isoformat(), "trades": [],
        "events": [], "paper": True}
    led.setdefault("restarts", []).append(started.isoformat())
    barrier = None
    acct = account()
    log("paper bot up: %s, account ₹%.2f" % (strat.describe(), acct["cash"]))
    while True:
        now = now_fn()
        if now.time() >= datetime.time(15, 20) or (until and now.time() >= until):
            break
        if now.time() < datetime.time(9, 20):
            if once:
                break
            sleep(30)
            continue
        try:
            inp = live_day_inputs(cfg, acct["cash"], now)
        except Exception as e:  # noqa: BLE001
            log("data problem: %s; retrying" % e)
            if once:
                break
            sleep(60)
            continue
        k_now = inp["n_bars"] - 1
        if barrier is None:
            barrier = max(0, k_now)       # bars closed before the bot first saw the market are not traded
            led["barrier"] = barrier
            led["barrier_time"] = E.clock_of(barrier + 1)
            log("first look at the %s bar: breadth %.0f%%, focus %d stocks" % (
                E.clock_of(max(k_now, 0)), 100 * inp["breadth"][max(k_now, 0)], len(inp["focus"])))
        committed = [dict(t, committed=True) for t in led["trades"]]
        r = E.run_day(strat, inp, acct["cash"], cfg, committed=committed, barrier=barrier, turnover=inp["turnover"])
        record(led, r, acct, inp)
        write_json(ledger_path(day.isoformat()), led)
        if once:
            break
        nxt = (now + datetime.timedelta(minutes=5)).replace(second=40, microsecond=0)
        nxt = nxt.replace(minute=(nxt.minute // 5) * 5)
        sleep(max(5, (nxt - now_fn()).total_seconds()))
    write_json(ledger_path(day.isoformat()), led)
    log("paper bot %s: %d trades" % ("paused until the next run" if until and now_fn().time() < datetime.time(15, 20)
                                     else "down for the day", len(led["trades"])))
    return 0


def record(led, r, acct, inp):
    known = {(t["sym"], t["k"]) for t in led["trades"]}
    for t in r["trades"]:
        key = (t["sym"], t["k"])
        if key not in known:
            ev = "BUY %d %s at ₹%.2f (bar %s), stop ₹%.2f, target ₹%.2f, breadth %.0f%%" % (
                t["qty"], t["sym"], t["entry"], t["time"], t["stop"], t["target"], 100 * inp["breadth"][t["k"]])
            led["trades"].append({k: t[k] for k in ("sym", "k", "time", "entry", "stop", "target", "qty")})
            led["events"].append({"at": now_ist().isoformat(), "event": ev})
            log(ev)
        row = next(x for x in led["trades"] if (x["sym"], x["k"]) == key)
        if "net" in t and "net" not in row:
            row.update({k: t[k] for k in ("outcome", "exit_k", "exit_time", "exit", "gross", "charges", "net", "R")})
            acct["cash"] = round(acct["cash"] + t["net"], 2)
            write_json(path("account.json"), acct)
            ev = "SELL %d %s at ₹%.2f (%s, %s): net ₹%.2f after ₹%.2f charges; account ₹%.2f" % (
                t["qty"], t["sym"], t["exit"], t["outcome"], t["exit_time"], t["net"], t["charges"], acct["cash"])
            led["events"].append({"at": now_ist().isoformat(), "event": ev})
            log(ev)
    led["missed"] = r["missed"]


# ---------------------------------------------------------------- the nightly lab

def lab(cfg, dates, start):
    days = all_inputs(dates, start, cfg)
    if len(days) < 15:
        raise AutoError("only %d usable sessions in the archive" % len(days))
    cut = len(days) * 2 // 3
    train, test = days[:cut], days[cut:]
    rows = []
    for s in E.grid():
        a = E.run_days(s, train, start, cfg)
        b = E.run_days(s, test, start, cfg)
        st_a, st_b = E.stats(a["trades"], start), E.stats(b["trades"], start)
        rows.append({"id": s.id, "name": s.describe(), "train": st_a, "test": st_b, "test_dd": b["max_dd"],
                     "score": E.score(st_b) if (st_a["avg_R"] or -1) > -0.05 else -9.0})
    rows.sort(key=lambda r: -r["score"])
    return {"sessions": [d["date"] for d in days], "train": [train[0]["date"], train[-1]["date"]],
            "test": [test[0]["date"], test[-1]["date"]], "rows": rows}, days


def forward(strategy_id, days, since, start, cfg):
    fwd = [d for d in days if d["date"] >= since]
    r = E.run_days(E.from_id(strategy_id), fwd, start, cfg)
    st = E.stats(r["trades"], start)
    st.update({"days": len(fwd), "max_dd": r["max_dd"], "end": r["end"]})
    return st


def nightly(today=None, fetch=True):
    cfg = config()
    reg = registry()
    acct = account()
    if today is None:
        d = now_ist().date()
        if now_ist().time() < datetime.time(15, 30):
            d -= datetime.timedelta(days=1)       # before the close, today is not a finished session
        while tm.closed_reason(d, None):
            d -= datetime.timedelta(days=1)       # a weekend or holiday run reports on the last session
        today = d.isoformat()
    if fetch:
        syms = universe()
        now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        got, failed = fetch_many(syms, "5d", now_utc)
        wrote = store(got)
        log("archived %s (%d symbols, %d failed)" % (", ".join(wrote[-3:]) or "nothing new", len(got), len(failed)))
    dates = archive_days()[-WINDOW:]
    league, days = lab(cfg, dates, START_CAPITAL)
    champ = reg["champion"]
    nxt = next_session(today)
    # challengers: the best scorers that are not the champion; new ones start their forward test tomorrow
    top = [r["id"] for r in league["rows"] if r["id"] != champ and r["score"] > 0][:CHALLENGERS]
    for sid in top:
        reg["challengers"].setdefault(sid, {"added": nxt, "why": "lab rank on %s" % today})
    fwd = {sid: forward(sid, days, v["added"], START_CAPITAL, cfg) for sid, v in reg["challengers"].items()}
    champ_fwd = {sid: forward(champ, days, v["added"], START_CAPITAL, cfg) for sid, v in reg["challengers"].items()}
    proposal = None
    for sid, f in sorted(fwd.items(), key=lambda kv: -(kv[1]["ret_pct"] or 0)):
        c = champ_fwd[sid]
        if (f["n"] >= PROMOTE["min_trades"] and f["days"] >= PROMOTE["min_days"] and f["max_dd"] <= PROMOTE["max_dd"]
                and f["ret_pct"] >= c["ret_pct"] + PROMOTE["beat_by_pct"]):
            proposal = {"id": sid, "name": E.from_id(sid).describe(), "forward": f, "champion_same_days": c}
            break
    write_json(path("registry.json"), reg)
    led = read_json(ledger_path(today)) or {"date": today, "trades": [], "events": [], "note": "the bot did not run"}
    rep = {"date": today, "paper": True, "account": acct, "champion": {"id": champ, "name": E.from_id(champ).describe(),
           "since": reg["since"]}, "today": led, "league": league,
           "challengers": [{"id": sid, "name": E.from_id(sid).describe(), "added": reg["challengers"][sid]["added"],
                            "forward": fwd[sid], "champion_same_days": champ_fwd[sid]} for sid in reg["challengers"]],
           "proposal": proposal, "next_session": nxt, "mood": M.load(today)}
    write_json(path("reports", today + ".json"), rep)
    md = report_text(rep)
    os.makedirs(path("reports"), exist_ok=True)
    with open(path("reports", today + ".md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    log("report written: %s" % path("reports", today + ".md"))
    log("dashboard written: %s" % dashboard(rep))
    return rep


DASH_CSS = """
:root { --bg:#f5f7f6; --panel:#fff; --fg:#16201d; --muted:#5d6965; --line:#dce3e0; --accent:#0f6b5c;
  --soft:#e3f1ed; --up:#127a3e; --down:#b3261e;
  --display:"Space Grotesk","Segoe UI",system-ui,sans-serif; --body:"Instrument Sans","Segoe UI",system-ui,sans-serif;
  --mono:"JetBrains Mono",ui-monospace,Menlo,monospace; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#0f1514; --panel:#161e1c; --fg:#e5ece9;
  --muted:#98a6a1; --line:#26312e; --accent:#4fc2ab; --soft:#15302b; --up:#4cc47e; --down:#ff8a80; color-scheme:dark } }
:root[data-theme="dark"] { --bg:#0f1514; --panel:#161e1c; --fg:#e5ece9; --muted:#98a6a1; --line:#26312e; --accent:#4fc2ab;
  --soft:#15302b; --up:#4cc47e; --down:#ff8a80; color-scheme:dark }
body { background:var(--bg); color:var(--fg); font:15px/1.55 var(--body); }
.wrap { max-width:960px; margin:0 auto; padding-block:24px 56px; padding-left:max(16px, env(safe-area-inset-left, 0px));
  padding-right:max(16px, env(safe-area-inset-right, 0px)); display:grid; gap:22px; }
h1,h2 { font-family:var(--display); margin:0; line-height:1.2; text-wrap:balance; } h1 { font-size:30px; } h2 { font-size:19px; }
p { margin:0; max-width:70ch; } .muted { color:var(--muted); }
.eyebrow { font:600 12px/1 var(--mono); letter-spacing:.08em; text-transform:uppercase; color:var(--accent); }
.panel { background:var(--panel); border:1px solid var(--line); border-radius:10px; padding:16px; min-width:0; }
.stats { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:12px; }
.stats b { display:block; font:600 22px/1.1 var(--mono); font-variant-numeric:tabular-nums; }
.stats span { font-size:13px; color:var(--muted); }
.tw { overflow-x:auto; } table { border-collapse:collapse; width:100%; font-size:14px; }
th,td { text-align:left; padding:7px 9px; border-bottom:1px solid var(--line); white-space:nowrap; }
th { font:600 12px/1.2 var(--mono); text-transform:uppercase; letter-spacing:.04em; color:var(--muted); }
td.r,th.r { text-align:right; font-family:var(--mono); font-variant-numeric:tabular-nums; }
.up { color:var(--up); } .down { color:var(--down); }
.prop { border-left:4px solid var(--accent); background:var(--soft); border-radius:0 10px 10px 0; padding:14px 16px; }
svg text { fill:var(--muted); font:11px var(--mono); }
@media (max-width:700px) { .stats { grid-template-columns:repeat(2,minmax(0,1fr)); } }
"""


def _h(x):
    return (str(x).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _pct(x):
    cls = "up" if x > 0 else "down" if x < 0 else ""
    return '<span class="%s">%+.2f%%</span>' % (cls, x)


def dashboard(rep):
    """A self-contained page: the paper account day by day, today's trades, the league, the challengers."""
    hist = []
    for f in sorted(os.listdir(path("reports"))):
        if f.endswith(".json"):
            r = read_json(path("reports", f))
            hist.append((r["date"], r["account"]["cash"]))
    a = rep["account"]
    pts = [(d, v) for d, v in hist]
    lo = min([v for _, v in pts] + [a["start"]]) * 0.995
    hi = max([v for _, v in pts] + [a["start"]]) * 1.005
    W, H, L, R, T, B = 900, 220, 70, 16, 12, 30

    def X(i):
        return L + (W - L - R) * (i / max(1, len(pts) - 1))

    def Y(v):
        return T + (H - T - B) * (hi - v) / (hi - lo if hi > lo else 1)
    svg = ['<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="Paper account by day">' % (W, H)]
    for v in (a["start"], lo + (hi - lo) * 0.25, lo + (hi - lo) * 0.75):
        svg.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="var(--line)"/>' % (L, W - R, Y(v), Y(v)))
        svg.append('<text x="%d" y="%.1f" text-anchor="end">%s</text>' % (L - 6, Y(v) + 4, _h(inr(round(v)))))
    if len(pts) > 1:
        svg.append('<path d="M%s" fill="none" stroke="var(--accent)" stroke-width="2.2"/>'
                   % " L".join("%.1f,%.1f" % (X(i), Y(v)) for i, (_, v) in enumerate(pts)))
    if pts:
        i, (d, v) = len(pts) - 1, pts[-1]
        svg.append('<circle cx="%.1f" cy="%.1f" r="4" fill="var(--accent)"/>' % (X(i), Y(v)))
        svg.append('<text x="%d" y="%d">%s</text><text x="%d" y="%d" text-anchor="end">%s</text>'
                   % (L, H - 8, _h(pts[0][0]), W - R, H - 8, _h(d)))
    svg.append("</svg>")
    t = rep["today"]
    rows = "".join(
        "<tr><td>%s</td><td class='r'>%d</td><td class='r'>%s</td><td>%s</td><td class='r'>%s</td><td>%s</td>"
        "<td class='r %s'>%s</td></tr>" % (
            _h(x["sym"]), x["qty"], _h(inr(x["entry"])), _h(x["time"]), _h(inr(x.get("exit", 0))) if "exit" in x else "open",
            _h(x.get("outcome", "")), "up" if x.get("net", 0) > 0 else "down", _h(inr(x["net"])) if "net" in x else "")
        for x in t.get("trades", [])) or "<tr><td colspan='7' class='muted'>No trades today.</td></tr>"
    league = "".join("<tr><td>%s</td><td class='r'>%d</td><td class='r'>%s</td><td class='r'>%s</td><td class='r'>%+.3f</td></tr>"
                     % (_h(r["name"]), r["test"]["n"], _pct(r["test"]["ret_pct"]), _pct(r["train"]["ret_pct"]), r["score"])
                     for r in rep["league"]["rows"][:10])
    ch = "".join("<tr><td>%s</td><td>%s</td><td class='r'>%d</td><td class='r'>%d</td><td class='r'>%s</td><td class='r'>%s</td></tr>"
                 % (_h(c["name"]), _h(c["added"]), c["forward"]["days"], c["forward"]["n"], _pct(c["forward"]["ret_pct"]),
                    _pct(c["champion_same_days"]["ret_pct"])) for c in rep["challengers"]) \
        or "<tr><td colspan='6' class='muted'>None yet.</td></tr>"
    p = rep["proposal"]
    prop = ('<div class="prop"><b>Proposed switch:</b> %s. Forward: %d trades over %d sessions, %s against the champion\'s %s. '
            'Nothing changes until you say yes.</div>' % (_h(p["name"]), p["forward"]["n"], p["forward"]["days"],
                                                          _pct(p["forward"]["ret_pct"]), _pct(p["champion_same_days"]["ret_pct"]))
            if p else '<p class="muted">No switch proposed. A challenger needs %d forward trades over %d sessions and must beat '
                      'the champion by %s point on the same days.</p>' % (PROMOTE["min_trades"], PROMOTE["min_days"],
                                                                          _h("%g" % PROMOTE["beat_by_pct"])))
    ret = 100.0 * (a["cash"] / a["start"] - 1)
    html = """<title>NSE Paper Bot</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@500;700&family=Instrument+Sans:wght@400;600&family=JetBrains+Mono:wght@400;600&display=swap">
<style>%s</style>
<div class="wrap">
<header style="display:grid;gap:8px"><div class="eyebrow">Paper only · updated %s</div><h1>NSE paper bot</h1>
<p class="muted">Champion since %s: %s.</p></header>
<section class="panel stats">
<div><b>%s</b><span>paper account</span></div><div><b>%s</b><span>since %s (started %s)</span></div>
<div><b>%d</b><span>trades today</span></div><div><b>%d</b><span>sessions in the archive</span></div></section>
<section class="panel" style="display:grid;gap:8px"><h2>The account, report by report</h2>%s</section>
<section style="display:grid;gap:10px"><h2>Today</h2><div class="panel tw"><table><thead><tr><th>Stock</th><th class="r">Qty</th>
<th class="r">Entry</th><th>At</th><th class="r">Exit</th><th>How</th><th class="r">Net</th></tr></thead><tbody>%s</tbody></table></div></section>
<section style="display:grid;gap:10px"><h2>Strategy league</h2><p class="muted">Tested %s to %s, ranked on %s to %s only, scores shrunk for small samples.</p>
<div class="panel tw"><table><thead><tr><th>Strategy</th><th class="r">Test trades</th><th class="r">Test</th><th class="r">Train</th><th class="r">Score</th></tr></thead><tbody>%s</tbody></table></div></section>
<section style="display:grid;gap:10px"><h2>Challengers, forward test</h2><div class="panel tw"><table><thead><tr><th>Strategy</th><th>Since</th>
<th class="r">Sessions</th><th class="r">Trades</th><th class="r">Return</th><th class="r">Champion, same days</th></tr></thead><tbody>%s</tbody></table></div>%s</section>
<p class="muted">Paper trading only: the bot has no broker connection. Education and tooling, not financial advice.</p>
</div>""" % (DASH_CSS, _h(rep["date"]), _h(rep["champion"]["since"]), _h(rep["champion"]["name"]), _h(inr(a["cash"])),
             _pct(ret), _h(a["created"]), _h(inr(a["start"])), len(t.get("trades", [])), len(archive_days()), "".join(svg),
             rows, _h(rep["league"]["sessions"][0]), _h(rep["league"]["sessions"][-1]), _h(rep["league"]["test"][0]),
             _h(rep["league"]["test"][1]), league, ch, prop)
    with open(path("dashboard.html"), "w", encoding="utf-8") as fh:
        fh.write(html)
    return path("dashboard.html")


def next_session(date_iso):
    d = datetime.date.fromisoformat(date_iso) + datetime.timedelta(days=1)
    while tm.closed_reason(d, None):
        d += datetime.timedelta(days=1)
    return d.isoformat()


def inr(x):
    return size.inr(x) if hasattr(size, "inr") else "₹%.2f" % x


def report_text(rep):
    L = []
    a = rep["account"]
    L.append("Paper bot report, %s (paper only, no real orders)" % rep["date"])
    L.append("")
    L.append("Account: %s (started with %s on %s)." % (inr(a["cash"]), inr(a["start"]), a["created"]))
    L.append("Champion: %s (since %s)." % (rep["champion"]["name"], rep["champion"]["since"]))
    t = rep["today"]
    L.append("")
    L.append("Today:")
    if not t.get("trades"):
        L.append("  No trades. %s" % (t.get("note") or ("Missed signals while the bot was not running: %d."
                                                       % t.get("missed", 0) if t.get("missed") else "No signal met the rule.")))
    for x in t.get("trades", []):
        if "net" in x:
            L.append("  %s: bought %d at %s (%s), sold at %s (%s, %s), net %s after %s charges" % (
                x["sym"], x["qty"], inr(x["entry"]), x["time"], inr(x["exit"]), x["outcome"], x["exit_time"],
                inr(x["net"]), inr(x["charges"])))
        else:
            L.append("  %s: bought %d at %s (%s), still open at the end of the log" % (x["sym"], x["qty"], inr(x["entry"]),
                                                                                      x["time"]))
    moods = rep.get("mood") or []
    if moods:
        L.append("")
        L.append("Market mood (written during the day; the sentiment challengers read it):")
        for m in moods:
            L.append("  " + M.describe(m))
    lg = rep["league"]
    L.append("")
    L.append("Strategy league (tested on %s to %s, scored on %s to %s):" % (lg["sessions"][0], lg["sessions"][-1],
                                                                          lg["test"][0], lg["test"][1]))
    for r in lg["rows"][:8]:
        L.append("  %+.3f  %-62s test %3d trades %+6.2f%%, train %+6.2f%%" % (
            r["score"], r["name"][:62], r["test"]["n"], r["test"]["ret_pct"], r["train"]["ret_pct"]))
    champ_row = next((r for r in lg["rows"] if r["id"] == rep["champion"]["id"]), None)
    if champ_row:
        L.append("  champion: test %d trades %+.2f%%, train %+.2f%%" % (
            champ_row["test"]["n"], champ_row["test"]["ret_pct"], champ_row["train"]["ret_pct"]))
    L.append("")
    L.append("Challengers (forward test: only days after they were picked):")
    if not rep["challengers"]:
        L.append("  none yet")
    for c in rep["challengers"]:
        f, ch = c["forward"], c["champion_same_days"]
        L.append("  %s, since %s: %d days, %d trades, %+.2f%% (champion on the same days %+.2f%%)" % (
            c["name"], c["added"], f["days"], f["n"], f["ret_pct"], ch["ret_pct"]))
    L.append("")
    if rep["proposal"]:
        p = rep["proposal"]
        L.append("PROPOSAL: switch the champion to %s." % p["name"])
        L.append("  Forward: %d trades over %d days, %+.2f%% vs the champion's %+.2f%%, max drawdown %.1f%%." % (
            p["forward"]["n"], p["forward"]["days"], p["forward"]["ret_pct"], p["champion_same_days"]["ret_pct"],
            100 * p["forward"]["max_dd"]))
        L.append("  It changes nothing until you say yes: python3 trader-auto/auto.py promote '%s' --yes" % p["id"])
    else:
        L.append("No switch proposed: no challenger has beaten the champion on at least %d forward trades and %d days."
                 % (PROMOTE["min_trades"], PROMOTE["min_days"]))
    L.append("")
    L.append("Next session: %s. Education and tooling, not financial advice." % rep["next_session"])
    return "\n".join(L) + "\n"


def mail(rep_date):
    md = path("reports", rep_date + ".md")
    exe = os.path.expanduser("~/.local/bin/mail-me")
    if not os.path.exists(exe):
        log("mail-me is not installed; report left at %s" % md)
        return 1
    with open(md, encoding="utf-8") as fh:
        body = fh.read()
    for attempt in range(3):   # a laptop's network can blink; try three times, a minute apart
        try:
            files = [path("dashboard.html")] if os.path.exists(path("dashboard.html")) else []
            r = subprocess.run([exe] + files + ["-s", "Paper bot %s" % rep_date, "-b", body], capture_output=True,
                               text=True, timeout=150)
            out = (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired:
            out = "timed out"
        log("mail-me (try %d): %s" % (attempt + 1, out.splitlines()[-1] if out else "no output"))
        if "Sent to" in out:
            return 0
        time.sleep(60)
    return 1


# ---------------------------------------------------------------- commands

def cmd_seed(a):
    syms = universe()
    now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    src = a.from_dir
    got = {}
    if src:
        for s in syms:
            p = os.path.join(src, s.replace("&", "_") + ".json")
            if os.path.exists(p):
                res = json.load(open(p, encoding="utf-8"))["chart"]["result"][0]
                got[s] = sessions_from_result(res, now_utc)
    else:
        got, failed = fetch_many(syms, "60d", now_utc)
        log("fetched %d, failed %d" % (len(got), len(failed)))
    today = now_ist().date().isoformat()
    wrote = store(got, only_complete_before=today if now_ist().time() < datetime.time(15, 30) else None)
    log("archive: %d sessions (%s to %s)" % (len(archive_days()), wrote[0] if wrote else "-", wrote[-1] if wrote else "-"))
    registry()
    account()
    return 0


def cmd_status(a):
    reg, acct = registry(), account()
    print("PAPER bot. Account %s (started %s on %s)." % (inr(acct["cash"]), inr(acct["start"]), acct["created"]))
    print("Champion: %s, since %s." % (E.from_id(reg["champion"]).describe(), reg["since"]))
    print("Archive: %d sessions." % len(archive_days()))
    today = now_ist().date().isoformat()
    led = read_json(ledger_path(today))
    if led:
        for e in led["events"][-10:]:
            print("  " + e["event"])
    for sid, v in reg["challengers"].items():
        print("Challenger since %s: %s" % (v["added"], E.from_id(sid).describe()))
    return 0


def cmd_promote(a):
    reg = registry()
    if a.id not in reg["challengers"] and a.id not in [s.id for s in E.grid()]:
        raise AutoError("%s is not a known strategy id (see the report or `status`)" % a.id)
    if not a.yes:
        print("Would make %s the champion. Nothing changed: add --yes to do it." % E.from_id(a.id).describe())
        return 1
    old = reg["champion"]
    reg["champion"] = a.id
    reg["since"] = next_session(now_ist().date().isoformat())
    reg["challengers"].pop(a.id, None)
    reg["history"].append({"date": now_ist().date().isoformat(), "event": "promote", "id": a.id, "from": old,
                           "why": a.why or "the user said yes"})
    write_json(path("registry.json"), reg)
    print("Champion is now %s, from %s." % (E.from_id(a.id).describe(), reg["since"]))
    return 0


# What the unattended review may use: read files, write its review, two read-only
# market tools and the mail command. No shell beyond mail-me, so it cannot promote or edit code.
REVIEW_TOOLS = ("Read,Glob,Grep,Write,Edit,mcp__claude_ai_cm-market__cm_get_market_wrap,"
                "mcp__claude_ai_nse-bhavcopy__get_corporate_actions,\"Bash(%(mail)s:*)\",\"Bash(%(bars)s:*)\"")

UNIT = """[Unit]
Description=%(desc)s

[Service]
Type=oneshot
WorkingDirectory=%(cwd)s
ExecStart=%(cmd)s
TimeoutStartSec=%(timeout)s
"""
TIMER = """[Unit]
Description=%(desc)s

[Timer]
%(calendar)s
Persistent=%(persistent)s

[Install]
WantedBy=timers.target
"""


def focus_now(cfg=None):
    """Today's focus list, built from the archive as the live bot builds it."""
    cfg = cfg or config()
    dates = archive_days()
    if len(dates) < 10:
        return []
    docs = [load_day(d) for d in dates[-20:]]
    today = {"date": now_ist().date().isoformat(), "bars": {s: [] for s in docs[-1]["bars"]}}
    base = day_inputs(docs + [today], len(docs), account()["cash"], cfg)
    return base["focus"] if base else []


def cmd_mood(a):
    if closed_reason(now_ist().date()):
        log("NSE is closed today (%s): no mood read" % closed_reason(now_ist().date()))
        return 0
    entry = M.record(focus_now(), use_claude=not a.no_claude)
    log(M.describe(entry))
    return 0


def cmd_add_challenger(a):
    try:
        E.from_id(a.id)                   # refuse an id the engine cannot build
    except (ValueError, KeyError) as e:
        raise AutoError("not a strategy id: %s" % e)
    reg = registry()
    if a.id == reg["champion"]:
        raise AutoError("that is the champion")
    since = next_session(now_ist().date().isoformat())
    reg["challengers"].setdefault(a.id, {"added": since, "why": a.why})
    write_json(path("registry.json"), reg)
    print("challenger from %s: %s" % (reg["challengers"][a.id]["added"], E.from_id(a.id).describe()))
    return 0


def _mtime(p):
    try:
        return os.stat(p).st_mtime_ns
    except OSError:
        return None


def cmd_bars(a):
    """Print one archived session's 5-minute bars for some symbols, read only (for the evening review)."""
    if not os.path.exists(path("bars", a.date + ".json.gz")):
        raise AutoError("no archived bars for %s" % a.date)
    doc = load_day(a.date)
    for sym in a.symbols:
        D = doc["bars"].get(sym.upper())
        if D is None:
            print("%s: not in the archive for %s" % (sym.upper(), a.date))
            continue
        print("%s %s (5-minute bars, IST; time is the bar's start)" % (sym.upper(), a.date))
        print("time   open      high      low       close     volume")
        for k, b in enumerate(D):
            print("%-6s %-9s %-9s %-9s %-9s %s" % (E.clock_of(k), b[0], b[1], b[2], b[3], b[4]))
    return 0


def cmd_review(a):
    """Claude's evening review, headless, with a narrow tool list. The prompt is rendered with this
    machine's absolute mail-me path so the Bash permission rule matches it exactly."""
    claude = shutil.which("claude")
    if not claude:
        log("claude is not installed: no review")
        return 1
    mailer = os.path.expanduser("~/.local/bin/mail-me")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "review-prompt.md"), encoding="utf-8") as fh:
        prompt = fh.read().replace("~/.local/bin/mail-me", mailer)
    bars = "python3 %s bars" % os.path.abspath(__file__)
    prompt = prompt.replace("python3 trader-auto/auto.py bars", bars)
    os.makedirs(path("logs"), exist_ok=True)
    reports = sorted(f for f in os.listdir(path("reports")) if f.endswith(".md")) if os.path.isdir(path("reports")) else []
    want = path("reviews", reports[-1]) if reports else None
    before = _mtime(want) if want else None
    r = subprocess.run([claude, "-p", prompt, "--allowedTools", REVIEW_TOOLS.replace('"', "") % {"mail": mailer, "bars": bars}],
                       capture_output=True, text=True, timeout=1800)
    with open(path("logs", "review.log"), "a", encoding="utf-8") as fh:
        fh.write("\n==== %s\n%s\n%s\n" % (now_ist().isoformat(timespec="seconds"), r.stdout, r.stderr))
    tail = "\n".join((r.stdout.strip() + "\n" + r.stderr.strip()).strip().splitlines()[-40:])
    print(tail)                                   # the review is public in the repo anyway; this shows why it ended
    if r.returncode == 0 and want and _mtime(want) == before:
        log("review finished but did not write %s" % want)
        return 1
    log("review finished (exit %d)" % r.returncode)
    return 0 if r.returncode == 0 else 1


def cmd_install_timers(a):
    d = os.path.expanduser("~/.config/systemd/user")
    os.makedirs(d, exist_ok=True)
    cwd = os.path.abspath(".")
    me = os.path.abspath(__file__)
    py = sys.executable
    jobs = [
        ("trader-auto-day", "trader-auto: paper trading session", "09:05", "true",
         "%s %s run-day" % (py, me), "7h"),
        ("trader-auto-nightly", "trader-auto: archive, lab and report", "16:15", "true",
         "%s %s nightly --mail" % (py, me), "1h"),
        ("trader-auto-review", "trader-auto: Claude's evening review", "16:45", "true",
         "%s %s review" % (py, me), "1h"),
        ("trader-auto-mood", "trader-auto: market mood", "08:50 09:25 10:30 11:30 12:30 13:30 14:30", "false",
         "%s %s mood" % (py, me), "15min"),
    ]
    for name, desc, at, persistent, cmd, timeout in jobs:
        with open(os.path.join(d, name + ".service"), "w") as fh:
            fh.write(UNIT % {"desc": desc, "cwd": cwd, "cmd": cmd, "timeout": timeout})
        with open(os.path.join(d, name + ".timer"), "w") as fh:
            cal = "\n".join("OnCalendar=Mon..Fri %s Asia/Kolkata" % t for t in at.split())
            fh.write(TIMER % {"desc": desc, "calendar": cal, "persistent": persistent})
        print("wrote %s.service and %s.timer (%s IST, Mon to Fri)" % (name, name, at))
    if a.enable:
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        for name, *_ in jobs:
            subprocess.run(["systemctl", "--user", "enable", "--now", name + ".timer"], check=False)
        print("enabled. Check with: systemctl --user list-timers 'trader-auto*'")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="trader-auto: the self-improving NSE paper bot (paper only).")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("seed", help="build the bar archive (Yahoo's last 60 days, or a folder of saved charts)")
    p.add_argument("--from-dir", help="a folder of saved Yahoo v8 chart JSON files named SYMBOL.json")
    p = sub.add_parser("run-day", help="trade today's session on paper with the champion")
    p.add_argument("--once", action="store_true", help="one pass and exit (for testing)")
    p.add_argument("--until", help="stop at this IST time (HH:MM); the next run-day carries on")
    p = sub.add_parser("nightly", help="archive today, re-test the strategies, write the report")
    p.add_argument("--no-fetch", action="store_true")
    p.add_argument("--date", help="report date (default today)")
    p.add_argument("--mail", action="store_true", help="email the report with mail-me")
    sub.add_parser("status", help="the account, the champion and today's events")
    p = sub.add_parser("promote", help="make a strategy the champion (needs --yes)")
    p.add_argument("id")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--why")
    p = sub.add_parser("mood", help="read the market's mood now and append it to trader/auto/sentiment/")
    p.add_argument("--no-claude", action="store_true", help="the fixed formula only")
    p = sub.add_parser("add-challenger", help="forward-test a strategy from the next session")
    p.add_argument("id")
    p.add_argument("--why", default="added by hand")
    sub.add_parser("review", help="run Claude's evening review (headless) and log it")
    p = sub.add_parser("bars", help="print an archived session's 5-minute bars for some symbols (read only)")
    p.add_argument("date")
    p.add_argument("symbols", nargs="+")
    p = sub.add_parser("install-timers", help="write systemd user timers for run-day, nightly and the review")
    p.add_argument("--enable", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        if a.cmd == "seed":
            return cmd_seed(a)
        if a.cmd == "run-day":
            until = datetime.datetime.strptime(a.until, "%H:%M").time() if a.until else None
            return run_live(once=a.once, until=until)
        if a.cmd == "mood":
            return cmd_mood(a)
        if a.cmd == "add-challenger":
            return cmd_add_challenger(a)
        if a.cmd == "bars":
            return cmd_bars(a)
        if a.cmd == "review":
            return cmd_review(a)
        if a.cmd == "nightly":
            rep = nightly(today=a.date, fetch=not a.no_fetch)
            if a.mail:
                mail(rep["date"])
            print(report_text(rep))
            return 0
        if a.cmd == "status":
            return cmd_status(a)
        if a.cmd == "promote":
            return cmd_promote(a)
        if a.cmd == "install-timers":
            return cmd_install_timers(a)
    except AutoError as e:
        print("auto.py: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
