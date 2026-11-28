"""The engine of the gold and Bitcoin paper bot: hourly bars, long and short, CFD-style costs.

One step function moves an account through one completed bar. The live bot calls it on each
new bar; a backtest calls it on every bar of history. So the backtest is the bot.

Bars: lists of (t, open, high, low, close) with t the bar's start in UTC epoch seconds, oldest
first, one hour each. Decisions are made at a bar's close and filled at the NEXT bar's open,
plus half the spread. A stop is checked against each later bar's high and low; a bar that opens
through the stop fills at its open (a gap). Financing is charged for each 22:00 UTC rollover a
position is held through. Standard library only.
"""

import math

HOUR = 3600


# ---------------------------------------------------------------- indicators (past-only)

def ema(xs, n):
    out, k, e = [], 2.0 / (n + 1), None
    for x in xs:
        e = x if e is None else e + k * (x - e)
        out.append(e)
    return out


def atr(bars, n=14):
    out, a, prev = [], None, None
    for b in bars:
        tr = b[2] - b[3] if prev is None else max(b[2] - b[3], abs(b[2] - prev), abs(b[3] - prev))
        a = tr if a is None else a + (tr - a) / n
        out.append(a)
        prev = b[4]
    return out


def rsi(closes, n=2):
    out, up, dn = [], None, None
    for i, c in enumerate(closes):
        if i == 0:
            out.append(50.0)
            continue
        d = c - closes[i - 1]
        u, w = max(d, 0.0), max(-d, 0.0)
        up = u if up is None else up + (u - up) / n
        dn = w if dn is None else dn + (w - dn) / n
        out.append(100.0 if dn == 0 else 100.0 - 100.0 / (1 + up / dn))
    return out


def channel(bars, n):
    """Highest high and lowest low of the n bars BEFORE each bar (not including it)."""
    hi, lo = [None] * len(bars), [None] * len(bars)
    for i in range(n, len(bars)):
        w = bars[i - n:i]
        hi[i] = max(b[2] for b in w)
        lo[i] = min(b[3] for b in w)
    return hi, lo


# ---------------------------------------------------------------- strategies

class Strategy(object):
    """signal(i) -> +1 (want long), -1 (want short), 0 (want flat), or None (no opinion: hold).
    stop_dist(i) -> how far the protective stop sits from the entry. Both may use bars[:i+1] only."""
    family = None
    defaults = {}

    def __init__(self, **params):
        p = dict(self.defaults)
        p.update(params)
        self.params = p

    @property
    def id(self):
        return self.family + ":" + ",".join("%s=%s" % (k, self.params[k]) for k in sorted(self.params))

    def prepare(self, bars):
        self.bars = bars
        self.closes = [b[4] for b in bars]
        self.atr = atr(bars, 14)

    def stop_dist(self, i):
        return self.params.get("atr_stop", 2.0) * self.atr[i]

    @property
    def tf(self):
        """Bar size in minutes: 60 (hourly, the default, not written into the id) or 15."""
        return int(self.params.get("tf", 60))

    def span(self, n):
        """n bars as a duration: 96 fifteen-minute bars is '24h'."""
        mins = n * self.tf
        return ("%gh" % (mins / 60.0)) if mins >= 60 else ("%dmin" % mins)

    def bars_note(self):
        return "" if self.tf == 60 else " (%d-min bars)" % self.tf

    def describe(self):
        return self.id


class Donchian(Strategy):
    """The turtle rule: a close above the highest high of the last N bars goes long, below the
    lowest low goes short; exit on the opposite M-bar channel."""
    family = "donchian"
    defaults = {"n": 120, "m": 60, "atr_stop": 3.0, "short": 1}

    def describe(self):
        p = self.params
        return "Donchian %s breakout, %s exit, %gx ATR stop%s%s" % (
            self.span(p["n"]), self.span(p["m"]), p["atr_stop"], "" if p["short"] else ", long only", self.bars_note())

    def prepare(self, bars):
        Strategy.prepare(self, bars)
        self.hi, self.lo = channel(bars, self.params["n"])
        self.xhi, self.xlo = channel(bars, self.params["m"])

    def signal(self, i, pos):
        c = self.closes[i]
        if self.hi[i] is None:
            return None
        if c > self.hi[i]:
            return 1
        if c < self.lo[i]:
            return -1 if self.params["short"] else 0
        if pos > 0 and self.xlo[i] is not None and c < self.xlo[i]:
            return 0
        if pos < 0 and self.xhi[i] is not None and c > self.xhi[i]:
            return 0
        return None


class EMACross(Strategy):
    """Trend following: long while the fast EMA is above the slow one, short (or flat) below."""
    family = "ema"
    defaults = {"fast": 24, "slow": 120, "atr_stop": 3.0, "short": 1}

    def describe(self):
        p = self.params
        return "EMA %s/%s trend, %gx ATR stop%s%s" % (
            self.span(p["fast"]), self.span(p["slow"]), p["atr_stop"], "" if p["short"] else ", long only",
            self.bars_note())

    def prepare(self, bars):
        Strategy.prepare(self, bars)
        self.f = ema(self.closes, self.params["fast"])
        self.s = ema(self.closes, self.params["slow"])

    def signal(self, i, pos):
        if i < self.params["slow"]:
            return None
        up = self.f[i] > self.s[i]
        was = self.f[i - 1] > self.s[i - 1]
        if up and not was:
            return 1
        if not up and was:
            return -1 if self.params["short"] else 0
        return None


class Momentum(Strategy):
    """Time-series momentum: the sign of the last L hours' return, checked once a day."""
    family = "tsmom"
    defaults = {"lookback": 720, "atr_stop": 4.0, "short": 1}

    def describe(self):
        p = self.params
        return "Momentum: %d-day return sign, daily check, %gx ATR stop%s" % (
            p["lookback"] // 24, p["atr_stop"], "" if p["short"] else ", long only")

    def signal(self, i, pos):
        L = self.params["lookback"]
        if i < L or (self.bars[i][0] // HOUR) % 24 != 23:   # decide on the bar that ends at 00:00 UTC
            return None
        r = self.closes[i] / self.closes[i - L] - 1
        if r > 0:
            return 1
        return -1 if self.params["short"] else 0


class RSI2(Strategy):
    """Connors-style mean reversion: buy a 2-period RSI dip in an uptrend (price over its
    200-bar EMA), sell when RSI recovers. Short the mirror image if allowed."""
    family = "rsi2"
    defaults = {"buy_below": 10, "exit_above": 70, "trend": 200, "atr_stop": 3.0, "short": 0}

    def describe(self):
        p = self.params
        return "RSI(2) dip under %d in an uptrend, exit over %d, %gx ATR stop%s%s" % (
            p["buy_below"], p["exit_above"], p["atr_stop"], ", shorts too" if p["short"] else "", self.bars_note())

    def prepare(self, bars):
        Strategy.prepare(self, bars)
        self.r = rsi(self.closes, 2)
        self.t = ema(self.closes, self.params["trend"])

    def signal(self, i, pos):
        p = self.params
        if i < p["trend"]:
            return None
        up = self.closes[i] > self.t[i]
        if pos > 0 and self.r[i] > p["exit_above"]:
            return 0
        if pos < 0 and self.r[i] < 100 - p["exit_above"]:
            return 0
        if pos == 0 and up and self.r[i] < p["buy_below"]:
            return 1
        if pos == 0 and p["short"] and not up and self.r[i] > 100 - p["buy_below"]:
            return -1
        return None


class LondonBreakout(Strategy):
    """Gold's classic: the Asian-session range (00:00 to 07:00 UTC); a close above it between
    07:00 and 12:00 UTC goes long, below it short; flat at 16:00 UTC."""
    family = "london"
    defaults = {"atr_stop": 1.5, "short": 1, "flat_utc": 16}

    def describe(self):
        return "London breakout of the Asian range, flat by %d:00 UTC%s" % (
            self.params["flat_utc"], "" if self.params["short"] else ", long only")

    def prepare(self, bars):
        Strategy.prepare(self, bars)
        self.rng = {}
        day = {}
        for b in bars:
            d, h = b[0] // 86400, (b[0] // HOUR) % 24
            if h < 7:
                lo_hi = day.setdefault(d, [b[3], b[2]])
                lo_hi[0], lo_hi[1] = min(lo_hi[0], b[3]), max(lo_hi[1], b[2])
        self.rng = day

    def stop_dist(self, i):
        d = self.bars[i][0] // 86400
        lo, hi = self.rng.get(d, (None, None))
        width = (hi - lo) if lo is not None else self.atr[i]
        return max(width * 0.5, self.params["atr_stop"] * self.atr[i])

    def signal(self, i, pos):
        t = self.bars[i][0]
        d, h = t // 86400, (t // HOUR) % 24
        if h + 1 >= self.params["flat_utc"]:
            return 0 if pos else None
        if not 7 <= h < 12 or d not in self.rng or pos:
            return None
        lo, hi = self.rng[d]
        c = self.closes[i]
        if c > hi:
            return 1
        if c < lo and self.params["short"]:
            return -1
        return None


FAMILIES = {c.family: c for c in (Donchian, EMACross, Momentum, RSI2, LondonBreakout)}


def from_id(sid):
    fam, _, rest = sid.partition(":")
    params = {}
    for kv in filter(None, rest.split(",")):
        k, _, v = kv.partition("=")
        params[k] = float(v) if "." in v else int(v)
    return FAMILIES[fam](**params)


def grid(asset):
    out = []
    for n, m in ((120, 60), (240, 120), (480, 240)):
        for s in (1, 0):
            out.append(Donchian(n=n, m=m, atr_stop=3.0, short=s))
    for f, s in ((24, 120), (48, 240), (12, 72)):
        for sh in (1, 0):
            out.append(EMACross(fast=f, slow=s, atr_stop=3.0, short=sh))
    for L in (480, 720, 1440):
        for sh in (1, 0):
            out.append(Momentum(lookback=L, atr_stop=4.0, short=sh))
    for b, x in ((10, 70), (5, 60)):
        out.append(RSI2(buy_below=b, exit_above=x, short=0))
    if asset == "GOLD":
        for sh in (1, 0):
            out.append(LondonBreakout(short=sh))
    # the faster challengers, on 15-minute bars: short-term breakouts and trends, and RSI(2) dips.
    # Same costs and the same judging as everything else.
    for n, m in ((20, 10), (60, 30), (96, 48)):
        out.append(Donchian(n=n, m=m, atr_stop=2.0, short=1, tf=15))
    for f, sl in ((20, 80), (40, 160)):
        out.append(EMACross(fast=f, slow=sl, atr_stop=2.0, short=1, tf=15))
    out.append(RSI2(buy_below=10, exit_above=70, trend=200, atr_stop=2.0, short=0, tf=15))
    return out


# ---------------------------------------------------------------- the account

def rollovers(t0, t1):
    """22:00 UTC rollovers strictly after t0 and at or before t1."""
    first = (t0 // 86400) * 86400 + 22 * HOUR
    if first <= t0:
        first += 86400
    return 0 if t1 < first else int((t1 - first) // 86400) + 1


def new_account(start):
    return {"equity": float(start), "pos": None, "pending": None, "trades": [], "peak": float(start), "max_dd": 0.0}


def _close(acct, price, t, why, costs):
    p = acct["pos"]
    side = p["side"]
    fill = price - side * costs["spread"](price) / 2.0
    gross = side * (fill - p["entry"]) * p["units"]
    nights = rollovers(p["t"], t)
    fin = nights * costs["financing_day"] * abs(p["units"]) * p["entry"]
    net = gross - fin
    acct["equity"] += net
    acct["peak"] = max(acct["peak"], acct["equity"])
    acct["max_dd"] = max(acct["max_dd"], (acct["peak"] - acct["equity"]) / acct["peak"])
    risk = p["risk"] or 1e-9
    acct["trades"].append({"side": "long" if side > 0 else "short", "entry_t": p["t"], "entry": round(p["entry"], 4),
                           "exit_t": t, "exit": round(fill, 4), "units": p["units"], "why": why,
                           "gross": round(gross, 2), "financing": round(fin, 2), "net": round(net, 2),
                           "R": round(net / risk, 3), "nights": nights, "equity": round(acct["equity"], 2)})
    acct["pos"] = None


def step(acct, strat, i, cfg, costs):
    """Advance the account through bar i (already completed). Order of events inside the bar:
    1) a pending order from bar i-1's decision fills at bar i's open;
    2) the stop is checked against bar i's range (an open through the stop fills at the open);
    3) at bar i's close the strategy decides; a change is queued for bar i+1's open."""
    b = strat.bars[i]
    t, o, h, l = b[0], b[1], b[2], b[3]
    pend = acct.get("pending")
    if pend is not None:
        acct["pending"] = None
        want = pend["want"]
        if acct["pos"] is not None and want != acct["pos"]["side"]:
            _close(acct, o, t, "signal", costs)
        if want != 0 and acct["pos"] is None:
            sd = pend["stop_dist"]
            fill = o + want * costs["spread"](o) / 2.0
            risk_cash = acct["equity"] * cfg["risk_pct"] / 100.0
            units = risk_cash / sd if sd > 0 else 0.0
            units = min(units, cfg["max_leverage"] * acct["equity"] / fill)
            units = math.floor(units / costs["lot_step"]) * costs["lot_step"]
            if units > 0:
                acct["pos"] = {"side": want, "entry": fill, "t": t, "units": round(units, 6),
                               "stop": fill - want * sd, "risk": units * sd}
    p = acct["pos"]
    if p is not None:
        if p["side"] > 0 and l <= p["stop"]:
            _close(acct, min(o, p["stop"]), t, "stop", costs)
        elif p["side"] < 0 and h >= p["stop"]:
            _close(acct, max(o, p["stop"]), t, "stop", costs)
    cur = acct["pos"]["side"] if acct["pos"] else 0
    s = strat.signal(i, cur)
    if s is not None and s != cur:
        acct["pending"] = {"want": s, "stop_dist": strat.stop_dist(i), "decided_t": t}
    return acct


def run(strat, bars, start, cfg, costs, i0=None, i1=None):
    strat.prepare(bars)
    acct = new_account(start)
    for i in range(i0 or 0, len(bars) if i1 is None else i1):
        step(acct, strat, i, cfg, costs)
    return acct


def stats(trades, start):
    if not trades:
        return {"n": 0, "ret_pct": 0.0, "avg_R": None, "win": None, "net": 0.0}
    net = sum(t["net"] for t in trades)
    return {"n": len(trades), "ret_pct": round(100.0 * net / start, 2), "net": round(net, 2),
            "avg_R": round(sum(t["R"] for t in trades) / len(trades), 3),
            "win": round(sum(1 for t in trades if t["net"] > 0) / len(trades), 3)}


def half_score(st, dd):
    """One half's return, shrunk by its trade count and penalised for its drawdown."""
    if not st["n"]:
        return -99.0
    return st["ret_pct"] * st["n"] / (st["n"] + 10.0) - 0.5 * 100 * dd


def score(train, test, dd_train, dd_test):
    """The weaker of the two halves: a strategy has to work in both to rank, so one that fits
    only the last few months (or only the first year) cannot win on that alone."""
    return round(min(half_score(train, dd_train), half_score(test, dd_test)), 3)


def make_costs(c):
    spread_abs, spread_pct = c.get("spread_abs"), c.get("spread_pct")
    if spread_abs is not None:
        def spread(price):
            return float(spread_abs)
    else:
        def spread(price):
            return price * float(spread_pct) / 100.0
    return {"spread": spread, "financing_day": float(c.get("financing_pct_per_night", 0.0)) / 100.0,
            "lot_step": float(c.get("lot_step", 0.0001))}
