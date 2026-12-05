"""The trading engine shared by the live paper bot, the nightly lab and the tests.

One code path for history and for today: a strategy turns a session's 5-minute bars into
candidate entries, each decided only from bars that had closed by then, and the account
simulation takes them one at a time, the way the user trades (one position, a cap on
trades and on the day's loss, Dhan's charges, whole shares, flat by the last bar).

Bars: a session is a list of up to 72 tuples (open, high, low, close, volume), slot 0 is
the 9:15 bar and slot 71 the 15:10 bar (Yahoo's NSE feed has no usable bars after that).
A day is {"date", "bars": {SYM: [...]}, "breadth": [share above the 9:15 close, per slot],
"prev_close": {SYM: x}}. Standard library only, Python 3.8+.
"""

import importlib.util
import math
import os
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
SKILLS = os.path.dirname(HERE)
OPEN_MIN = 9 * 60 + 15
SLOTS = 72                      # 09:15 to 15:10 bar starts
LAST = 70                       # the bar that ends at 15:10: anything still open is closed on it


def _load(folder, name):
    spec = importlib.util.spec_from_file_location("auto_" + name, os.path.join(SKILLS, folder, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


tm = _load("trader-timemachine", "timemachine")   # bars, ticks, calendar
size = _load("trader-budget", "size")             # charges and sizing, the same as trader-budget


def slot_of(hhmm):
    h, m = [int(x) for x in hhmm.split(":")]
    return (h * 60 + m - OPEN_MIN) // 5


def clock_of(slot):
    m = OPEN_MIN + 5 * slot
    return "%d:%02d" % (m // 60, m % 60)


def entry_slot_by(hhmm):
    """The last bar whose CLOSE is at or before hh:mm (an entry at 9:45 is the 9:40 bar)."""
    return slot_of(hhmm) - 1


# ---------------------------------------------------------------- strategies

class Strategy(object):
    """A family plus its parameters. triggers(day) -> candidate entries, each
    {"k", "sym", "entry", "stop", "target"}, where k is the bar whose close is the entry and
    nothing in the candidate depends on a bar after k."""
    family = None
    defaults = {}

    def __init__(self, **params):
        p = dict(self.defaults)
        p.update(params)
        self.params = p

    @property
    def id(self):
        keys = sorted(self.params)
        return self.family + ":" + ",".join("%s=%s" % (k, self.params[k]) for k in keys)

    def describe(self):
        return self.id

    def triggers(self, day):
        raise NotImplementedError


def _tick(sym, price):
    return tm.tick_for(price, sym, None)


def _target(entry, stop, r, sym):
    return tm.tick_round(entry + r * (entry - stop), _tick(sym, entry))


class ORB(Strategy):
    """Opening-range breakout: the first close above the range high, by entry_by."""
    family = "orb"
    defaults = {"or_bars": 3, "entry_by": "09:45", "stop": "or_low", "target_r": 2.0, "min_breadth": 0.5}

    def describe(self):
        p = self.params
        return ("ORB %d-min range, entry by %s, stop at range %s, %sR, breadth > %d%%"
                % (5 * p["or_bars"], p["entry_by"], "low" if p["stop"] == "or_low" else "midpoint",
                   _r(p["target_r"]), round(100 * p["min_breadth"])))

    def triggers(self, day):
        p, out = self.params, []
        n, last_k = p["or_bars"], min(LAST, entry_slot_by(p["entry_by"]))
        for sym, D in day["bars"].items():
            if len(D) <= n:
                continue
            oh = max(b[1] for b in D[:n])
            ol = min(b[2] for b in D[:n])
            for k in range(n, min(last_k, len(D) - 1) + 1):
                if D[k][3] > oh:
                    if day["breadth"][k] > p["min_breadth"]:
                        e = round(D[k][3], 2)
                        stop = tm.rule_stop({"stop_rule": p["stop"]}, oh, ol, e, _tick(sym, e))
                        if stop < e:
                            out.append({"k": k, "sym": sym, "entry": e, "stop": stop,
                                        "target": _target(e, stop, p["target_r"], sym)})
                    break  # only the first close above the range counts, as in the user's rule
        return out


class VWAPReclaim(Strategy):
    """After the first hour: a stock that dipped under its session VWAP closes back above it on a
    green bar while the market is broad. Stop under the dip's low."""
    family = "vwap"
    defaults = {"start": "10:15", "entry_by": "13:00", "lookback": 3, "target_r": 2.0, "min_breadth": 0.55}

    def describe(self):
        p = self.params
        return ("VWAP reclaim %s to %s, %sR, breadth > %d%%"
                % (p["start"], p["entry_by"], _r(p["target_r"]), round(100 * p["min_breadth"])))

    def triggers(self, day):
        p, out = self.params, []
        k0, k1, lb = slot_of(p["start"]), min(LAST, entry_slot_by(p["entry_by"])), p["lookback"]
        for sym, D in day["bars"].items():
            pv = vv = 0.0
            vw = []
            for b in D:
                typ = (b[1] + b[2] + b[3]) / 3.0
                pv += typ * (b[4] or 0)
                vv += b[4] or 0
                vw.append(pv / vv if vv else typ)
            for k in range(max(k0, lb), min(k1, len(D) - 1) + 1):
                b = D[k]
                dipped = any(D[j][3] < vw[j] for j in range(k - lb, k))
                if dipped and b[3] > vw[k] and b[3] > b[0] and day["breadth"][k] > p["min_breadth"]:
                    e = round(b[3], 2)
                    low = min(D[j][2] for j in range(k - lb, k + 1))
                    stop = tm.tick_down(low, _tick(sym, e))
                    if 0 < e - stop <= 0.03 * e:
                        out.append({"k": k, "sym": sym, "entry": e, "stop": stop,
                                    "target": _target(e, stop, p["target_r"], sym)})
                    break
        return out


class GapGo(Strategy):
    """Gap up over the previous close, then a close above the first bar's high. Stop at the first
    bar's low."""
    family = "gap"
    defaults = {"min_gap": 1.0, "entry_by": "10:15", "target_r": 2.0, "min_breadth": 0.0}

    def describe(self):
        p = self.params
        return ("Gap-and-go: gap above %s%%, entry by %s, %sR, breadth > %d%%"
                % (_r(p["min_gap"]), p["entry_by"], _r(p["target_r"]), round(100 * p["min_breadth"])))

    def triggers(self, day):
        p, out = self.params, []
        k1 = min(LAST, entry_slot_by(p["entry_by"]))
        for sym, D in day["bars"].items():
            pc = day.get("prev_close", {}).get(sym)
            if not pc or len(D) < 2 or 100.0 * (D[0][0] / pc - 1) < p["min_gap"]:
                continue
            h0, l0 = D[0][1], D[0][2]
            for k in range(1, min(k1, len(D) - 1) + 1):
                if D[k][3] > h0:
                    if day["breadth"][k] > p["min_breadth"]:
                        e = round(D[k][3], 2)
                        stop = tm.tick_down(l0, _tick(sym, e))
                        if stop < e:
                            out.append({"k": k, "sym": sym, "entry": e, "stop": stop,
                                        "target": _target(e, stop, p["target_r"], sym)})
                    break
        return out


class MoodORB(ORB):
    """The ORB rule with a sentiment filter: a breakout is skipped when the latest market mood
    written before its bar closed is below min_mood, or names the stock under "avoid".
    Moods come from mood.py (day["mood"]); a session without any mood line trades like ORB.
    There is no news archive, so this family is only ever forward-tested, never in the lab grid."""
    family = "morb"
    defaults = dict(ORB.defaults, min_mood=0)

    def describe(self):
        m = self.params["min_mood"]
        return ORB.describe(self) + ", market mood %s or better" % ("%+d" % m if m else "0")

    def triggers(self, day):
        moods = day.get("mood") or []
        out = []
        for c in ORB.triggers(self, day):
            m = mood_at(moods, c["k"])
            if m is not None and (m.get("market", 0) < self.params["min_mood"] or c["sym"] in (m.get("avoid") or ())):
                continue
            out.append(c)
        return out


def mood_at(moods, k):
    """The latest mood line written at or before the close of bar k (decisions are made at that close)."""
    close = OPEN_MIN + 5 * (k + 1)
    best = None
    for m in moods:
        h, _, mm = str(m.get("at", "99:99")).partition(":")
        if int(h) * 60 + int(mm or 0) <= close:
            best = m
    return best


FAMILIES = {c.family: c for c in (ORB, VWAPReclaim, GapGo, MoodORB)}


def _r(x):
    return ("%g" % x)


def from_id(sid):
    fam, _, rest = sid.partition(":")
    params = {}
    for kv in filter(None, rest.split(",")):
        k, _, v = kv.partition("=")
        try:
            params[k] = int(v)
        except ValueError:
            try:
                params[k] = float(v)
            except ValueError:
                params[k] = v
    if fam not in FAMILIES:
        raise ValueError("unknown strategy family %r" % fam)
    if any(c.isspace() for c in sid) or len(params) != len([kv for kv in rest.split(",") if kv]):
        raise ValueError("not one strategy id: %r" % sid)
    defaults = FAMILIES[fam].defaults
    unknown = sorted(set(params) - set(defaults))
    if unknown:
        raise ValueError("unknown parameter(s) for %s: %s" % (fam, ", ".join(unknown)))
    for k, v in params.items():
        if isinstance(defaults[k], (int, float)) and not isinstance(v, (int, float)):
            raise ValueError("%s=%r should be a number" % (k, v))
    return FAMILIES[fam](**params)


def grid():
    """Every configuration the nightly lab tries. Kept small on purpose: a big grid finds a
    lucky winner, not a better strategy."""
    out = []
    for entry_by in ("09:45", "10:15"):
        for stop in ("or_low", "or_mid"):
            for r in (1.5, 2.0, 3.0):
                for b in (0.0, 0.5, 0.6):
                    out.append(ORB(entry_by=entry_by, stop=stop, target_r=r, min_breadth=b))
    for r in (1.5, 2.0):
        for b in (0.5, 0.6):
            out.append(VWAPReclaim(target_r=r, min_breadth=b))
    for g in (1.0, 2.0):
        for b in (0.0, 0.5):
            out.append(GapGo(min_gap=g, min_breadth=b))
    return out


# ---------------------------------------------------------------- the account

def risk_limits(cfg, account):
    per, daily = size.loss_caps(cfg, account)
    return per, daily


def size_it(c, account, cfg):
    usable = account * (1 - float(cfg.get("cash_buffer_pct") or 0) / 100.0)
    per, _ = risk_limits(cfg, account)
    q = int(usable // c["entry"])
    if per:
        q = min(q, size.shares_for_loss(per, c["entry"], c["stop"], cfg, "MIS"))
    return max(q, 0)


def exit_of(D, k, stop, target):
    """Walk the bars after the entry bar k: stop first, then target, else the 15:10 close.
    Returns (outcome, exit_k, price) or None while the position is still open in a partial day."""
    for j in range(k + 1, min(LAST, len(D) - 1) + 1):
        b = D[j]
        if b[2] <= stop:
            return "stop", j, stop
        if b[1] >= target:
            return "target", j, target
    if len(D) - 1 >= LAST:
        return "close", LAST, D[LAST][3]
    return None


def run_day(strategy, day, account, cfg, committed=None, barrier=0, turnover=None):
    """One session for one strategy. committed: trades already recorded live today (their
    entries are kept as they were). barrier: the first bar whose close the bot saw live; signals
    before it are 'missed'. Returns {"trades": [...], "open": position or None, "missed": n,
    "account": end account}."""
    D_all = day["bars"]
    if turnover is None:
        turnover = day.get("turnover")            # ties on one bar go to the most traded stock, live and in the lab
    cands = sorted(strategy.triggers(day), key=lambda c: (c["k"], -(turnover or {}).get(c["sym"], 0), c["sym"]))
    committed = list(committed or [])
    per, daily = risk_limits(cfg, account)
    max_trades = int(cfg.get("max_trades_per_day") or 3)
    trades, open_pos, missed, free_at, lost = [], None, 0, -1, 0.0
    acct = account
    queue = committed + [c for c in cands]
    used = set()
    for c in queue:
        is_committed = bool(c.get("committed"))
        if not is_committed:
            if c["sym"] in used or c["k"] <= free_at or len(trades) >= max_trades:
                continue
            if daily and lost >= daily - 1e-9:
                break
            if c["k"] < barrier:
                missed += 1
                continue
            if committed and c["k"] <= committed[-1]["k"]:
                continue
        q = c.get("qty") or size_it(c, acct, cfg)
        if q <= 0:
            continue
        D = D_all.get(c["sym"]) or []
        ex = exit_of(D, c["k"], c["stop"], c["target"])
        t = {"sym": c["sym"], "k": c["k"], "time": clock_of(c["k"] + 1), "entry": c["entry"], "stop": c["stop"],
             "target": c["target"], "qty": q, "committed": True}
        if ex is None:
            open_pos = t
            trades.append(t)
            used.add(c["sym"])
            break
        outcome, xk, px = ex
        gross = q * (px - c["entry"])
        ch = float(size.round_trip_charges(q, c["entry"], px, cfg, "MIS"))
        net = gross - ch
        acct += net
        lost += max(0.0, -net)
        t.update({"outcome": outcome, "exit_k": xk, "exit_time": clock_of(xk + 1), "exit": round(px, 2),
                  "gross": round(gross, 2), "charges": round(ch, 2), "net": round(net, 2),
                  "R": round(net / (q * (c["entry"] - c["stop"])), 3)})
        trades.append(t)
        used.add(c["sym"])
        free_at = xk
    return {"trades": trades, "open": open_pos, "missed": missed, "account": round(acct, 2)}


def run_days(strategy, days, start, cfg, turnover=None):
    acct, peak, dd, log = start, start, 0.0, []
    for day in days:
        r = run_day(strategy, day, acct, cfg, turnover=turnover)
        for t in r["trades"]:
            if "net" in t:
                acct += t["net"]
                peak = max(peak, acct)
                dd = max(dd, (peak - acct) / peak if peak else 0)
                log.append(dict(t, date=day["date"], account=round(acct, 2)))
    return {"end": round(acct, 2), "trades": log, "max_dd": round(dd, 4)}


def stats(trades, start):
    if not trades:
        return {"n": 0, "net": 0.0, "ret_pct": 0.0, "avg_R": None, "win": None}
    net = sum(t["net"] for t in trades)
    return {"n": len(trades), "net": round(net, 2), "ret_pct": round(100 * net / start, 2),
            "avg_R": round(statistics.mean(t["R"] for t in trades), 3),
            "win": round(sum(1 for t in trades if t["net"] > 0) / len(trades), 3)}


def score(test_stats):
    """Shrink the out-of-sample average R toward zero by its sample size: 10 trades at +0.3R is
    weaker evidence than 60 trades at +0.1R."""
    n, r = test_stats["n"], test_stats["avg_R"]
    if not n or r is None:
        return -9.0
    return round(r * n / (n + 20.0), 4)


def breadth_of(bars_by_sym):
    """Share of symbols whose slot close is above their 9:15 bar's close, per slot."""
    up = [0] * SLOTS
    tot = [0] * SLOTS
    for D in bars_by_sym.values():
        if not D:
            continue
        c0 = D[0][3]
        for i, b in enumerate(D[:SLOTS]):
            tot[i] += 1
            up[i] += b[3] > c0
    return [round(up[i] / tot[i], 4) if tot[i] else 0.0 for i in range(SLOTS)]


def sqrt_safe(x):
    return math.sqrt(x) if x > 0 else 0.0
