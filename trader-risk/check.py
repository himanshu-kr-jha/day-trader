#!/usr/bin/env python3
"""Pre-trade risk check for trader-risk. Standard library only, no network.

Reads the proposed NSE paper orders (trader/orders.json) and checks every one
against your rules (trader/config.json), your paper account
(trader/portfolio.json), prices (trader/prices.json) and what was placed
today (trader/state/broker.json). Each order gets PASS or BLOCK with the
reasons. Orders are checked in file order as if each PASS had filled, so buys
that are fine one by one but break a limit together are caught.

    python3 check.py                                 # the trader/ files, writes trader/state/risk.json
    python3 check.py --now "2026-11-25 09:40"        # pin the clock (IST)
    python3 check.py --orders trader/orders.json --json
    python3 check.py --no-write                      # check without recording the verdicts

Entries and exits. An ENTRY opens or adds to a position (a buy, or a sell
that would go short). An EXIT only reduces what you hold. Getting out must
always be possible: an exit is checked for format, asset and short sales
only; every other rule turns into a warning for it.

What blocks an order (every order):

  format        missing symbol or side, qty not a whole number of shares (or a
                rupee amount instead of qty), unknown order_type, product or
                validity, a LIMIT or SL order without a price, an SL or SL-M
                order without a trigger_price, a price off the NSE tick
  asset         an exchange other than NSE; options unless "allow_options":
                true; futures, crypto and anything that is not an NSE equity
                symbol; products other than MIS and CNC (NRML is F&O, MTF is
                margin)
  short         selling more than you hold, unless "allow_short": true

A DAY TRADE is an entry that is MIS, or carries a stop_loss, target or plan.
A PORTFOLIO ORDER is a CNC order with none of those (trader-budget's weights
mode, rebalancing, tax harvesting): it gets the basics below but not the
day-trade checks (stop, loss, reward:risk, daily loss, trades, window).

What blocks an entry (on top):

  blocked       a symbol on your "blocked" list
  size          under min_order_inr, over max_order_inr
  position      the stock would be over max_position_pct of the account
  cash          the buy would dip into your cash buffer, or need margin
  duplicate     the same symbol and side twice in this batch, or already
                placed today (trader/state/broker.json)
  daily limit   max_orders_per_day orders placed today
  and, for a day trade:
  stop          no stop_loss while "require_stop": true (the order's stop_loss
                or its plan stop); a stop on the wrong side of the entry
  loss          qty x (entry - stop) PLUS the estimated round-trip charges
                over max_loss_per_trade_inr. The entry is the limit price for
                a LIMIT order, the trigger for an SL order, else the HIGHER of
                the plan's entry and a fresh price (under 15 minutes old), so
                a stale plan cannot understate the risk
  reward:risk   (target - entry) / (entry - stop) under min_reward_risk
  daily loss    the max losses at the stops of today's entries plus this one
                over max_daily_loss_inr (win or lose, each counts in full; a
                bigger realized loss today counts instead)
  trades        max_trades_per_day entries already placed today
  window        before no_entries_before or after no_entries_after (IST), or
                the market is closed (weekend, NSE trading holiday, outside
                09:15 to 15:30; Muhurat trading counts as closed)

Exit code 0 when every order passes, 1 when any order is blocked.
The verdicts go to trader/state/risk.json with a fingerprint of each order,
so trader-broker only shows an order as ready if THIS exact order passed today.
Education and tooling, not financial advice.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

DEFAULTS = {
    "budget": None, "cash_buffer_pct": 10, "max_position_pct": 75, "max_order_inr": 80000,
    "min_order_inr": 500, "max_loss_per_trade_inr": 500, "max_daily_loss_inr": 1500, "max_trades_per_day": 3,
    "max_orders_per_day": 10, "min_reward_risk": 1.0, "require_stop": True,
    "no_entries_before": "09:30", "no_entries_after": "14:30", "flat_by": "15:10", "product": "MIS",
    "paper": True, "blocked": [], "allow_options": False, "allow_margin": False, "allow_short": False,
}
CHARGES = {
    "brokerage_per_order": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "exchange_txn_pct": 0.00297,
    "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18,
}
CHARGES_CNC = {                  # delivery (CNC); verify with your broker
    "brokerage_per_order": 0, "brokerage_pct": 0, "stt_buy_pct": 0.1, "stt_sell_pct": 0.1,
    "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "gst_pct": 18,
    "dp_charge_per_sell": 15.93,  # rupees per scrip per sell day, GST included
}
# the order fields that make the order (same tuple in trader-broker/ticket.py); why, plan,
# max_loss and est_charges are notes and are left out of the fingerprint
ORDER_FIELDS = ("symbol", "exchange", "side", "qty", "product", "order_type", "price", "trigger_price",
                "stop_loss", "target", "validity", "flat_by")
PRICE_FIELDS = ("price", "trigger_price", "stop_loss", "target")
TYPES = {"MARKET", "LIMIT", "SL", "SL-M"}
VALIDITIES = {"DAY", "IOC"}
PRODUCTS = {"MIS", "CNC"}
OPTION = re.compile(r"^[A-Z][A-Z0-9&\-]*?\d{2}[A-Z0-9]{1,3}?\d+(\.\d+)?(CE|PE)$")
FUTURE = re.compile(r"^[A-Z][A-Z0-9&\-]*?\d{2}[A-Z]{3}FUT$")
SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
HHMM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
PAISE = Decimal("0.01")
CENT = 0.005
FRESH_MINUTES = 15
IST = datetime.timedelta(hours=5, minutes=30)
TICKS = ((250, "0.01"), (1000, "0.05"), (5000, "0.10"), (10000, "0.50"), (20000, "1.00"))
TOP_TICK = "5.00"
REF_WORDS = {"plan": "the plan's entry", "price": "the latest price", "limit": "the limit price",
             "trigger": "the trigger price", "stale price": "an old price"}

# NSE trading holidays 2026: NSE circular NSE/FAOP/71777, December 12, 2025
NSE_HOLIDAYS = {
    "2026-01-26": "Republic Day",
    "2026-03-03": "Holi",
    "2026-03-26": "Shri Ram Navami",
    "2026-03-31": "Shri Mahavir Jayanti",
    "2026-04-03": "Good Friday",
    "2026-04-14": "Dr. Baba Saheb Ambedkar Jayanti",
    "2026-05-01": "Maharashtra Day",
    "2026-05-28": "Bakri Id",
    "2026-06-26": "Muharram",
    "2026-09-14": "Ganesh Chaturthi",
    "2026-10-02": "Mahatma Gandhi Jayanti",
    "2026-10-20": "Dussehra",
    "2026-11-10": "Diwali-Balipratipada",
    "2026-11-24": "Prakash Gurpurb Sri Guru Nanak Dev",
    "2026-12-25": "Christmas",
}
KNOWN_HOLIDAY_YEARS = {2026}
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)
_WARNED_YEARS = set()


class RiskError(Exception):
    pass


# ---------------------------------------------------------------- time (IST, fixed UTC+05:30)

def to_ist(utc):
    return utc.replace(tzinfo=None) + IST


def ist_to_utc(local):
    return local.replace(tzinfo=None) - IST


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as IST."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise RiskError("--now wants a time like \"2026-11-25 09:40\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_utc(text):
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def holidays(cfg=None):
    """(the NSE holiday table, the years it covers): the built-in list plus "holidays" in the config."""
    table = dict(NSE_HOLIDAYS)
    years = set(KNOWN_HOLIDAY_YEARS)
    for d, name in ((cfg or {}).get("holidays") or {}).items():
        table[str(d)] = str(name)
        try:
            years.add(int(str(d)[:4]))
        except ValueError:
            pass
    return table, years


def trading_day(d, cfg=None):
    """(is_trading_day, reason). Weekends and the NSE trading holidays."""
    table, years = holidays(cfg)
    if d.year not in years and d.year not in _WARNED_YEARS:
        _WARNED_YEARS.add(d.year)
        print("warning: NSE holiday list for %d is not loaded; add it to trader/config.json \"holidays\""
              % d.year, file=sys.stderr)
    if d.weekday() >= 5:
        return False, "weekend"
    name = table.get(d.isoformat())
    if name:
        return False, "NSE holiday: " + name
    return True, ""


def hhmm(value, key):
    """"09:30" -> time(9, 30); None or "" -> None (that bound is off)."""
    if value in (None, "", False):
        return None
    m = HHMM.match(str(value).strip())
    if not m:
        raise RiskError("%s must be an IST time like \"09:30\", got %r" % (key, value))
    return datetime.time(int(m.group(1)), int(m.group(2)))


def window_check(now_ist, c):
    """(reasons, warnings) for an entry now (IST). No reasons when the window is off."""
    before = hhmm(c.get("no_entries_before"), "no_entries_before")
    after = hhmm(c.get("no_entries_after"), "no_entries_after")
    if before is None and after is None:
        return [], []
    warns = []
    d, t = now_ist.date(), now_ist.time().replace(second=0, microsecond=0)
    _, years = holidays(c)
    if d.year not in years:
        warns.append("the NSE holiday list for %d is not loaded: only weekends count as closed; add it to "
                     "trader/config.json \"holidays\"" % d.year)
    ok, why = trading_day(d, c)
    stamp = now_ist.strftime("%a %Y-%m-%d %H:%M")
    if not ok:
        return ["window: the market is closed today (%s, %s IST)" % (why, stamp)], warns
    if t < OPEN or now_ist.time() >= CLOSE:
        return ["window: the market is closed (%s IST; the session is %s to %s)"
                % (stamp, OPEN.strftime("%H:%M"), CLOSE.strftime("%H:%M"))], warns
    if before is not None and t < before:
        return ["window: no new entries before %s IST (it is %s)" % (before.strftime("%H:%M"),
                                                                    t.strftime("%H:%M"))], warns
    if after is not None and t > after:
        return ["window: no new entries after %s IST (it is %s)" % (after.strftime("%H:%M"),
                                                                   t.strftime("%H:%M"))], warns
    return [], warns


# ---------------------------------------------------------------- files and helpers

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RiskError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RiskError("%s is not valid JSON: %s" % (path, e))


def fingerprint(order):
    """Same function in trader-broker/ticket.py: the exact order that was checked."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _f(x):
    if isinstance(x, bool):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def norm_symbol(s):
    s = str(s or "").strip().upper()
    if s.endswith(".NS"):
        s = s[:-3]
    return s


def inr(x):
    """Rupees with Indian digit grouping: 123456.5 -> "₹1,23,456.50", 5000 -> "₹5,000"."""
    v = D(x).quantize(PAISE, rounding=ROUND_HALF_UP)
    neg = v < 0
    v = abs(v)
    whole, paise = divmod(int(v * 100), 100)
    s = str(whole)
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        s = ",".join(groups) + "," + tail
    out = "₹" + s + ("" if paise == 0 else ".%02d" % paise)
    return ("-" if neg else "") + out


def _p(x):
    return "%.2f" % float(x)


def tick_size(price, symbol=None, cfg=None):
    """The NSE tick for this price (April 2025 slabs), or the config's per-symbol override."""
    over = ((cfg or {}).get("tick_size") or {}).get(norm_symbol(symbol)) if symbol else None
    if over:
        return D(over)
    p = D(price)
    for upto, tick in TICKS:
        if p < upto:
            return D(tick)
    return D(TOP_TICK)


def to_tick(price, symbol=None, cfg=None, down=False):
    p = D(price)
    t = tick_size(p, symbol, cfg)
    n = (p / t).quantize(Decimal("1"), rounding=ROUND_DOWN if down else ROUND_HALF_UP)
    return float((n * t).quantize(PAISE))


def on_tick(price, symbol=None, cfg=None):
    p = D(price)
    return (p % tick_size(p, symbol, cfg)) == 0


def _charges_block(cfg, product):
    """The charges table for this product: "charges" (MIS) or "charges_cnc" (CNC), over the defaults."""
    if str(product or "MIS").upper() == "CNC":
        c = dict(CHARGES_CNC)
        c.update((cfg or {}).get("charges_cnc") or {})
    else:
        c = dict(CHARGES)
        c.update((cfg or {}).get("charges") or {})
    return c


def _side_cost(qty, price, side, c):
    """One side's estimated charges, unrounded (Decimal)."""
    q = D(qty)
    if q <= 0:
        return Decimal("0")
    turnover = q * D(price)
    pct = Decimal("0.01")
    sell = str(side).lower() == "sell"
    brokerage = min(D(c.get("brokerage_per_order", 0)), turnover * D(c.get("brokerage_pct", 0)) * pct)
    stt = turnover * D(c.get("stt_sell_pct" if sell else "stt_buy_pct", 0)) * pct
    exchange = turnover * D(c.get("exchange_txn_pct", 0)) * pct
    sebi = turnover * D(c.get("sebi_pct", 0)) * pct
    stamp = Decimal("0") if sell else turnover * D(c.get("stamp_buy_pct", 0)) * pct
    gst = (brokerage + exchange + sebi) * D(c.get("gst_pct", 0)) * pct
    dp = D(c.get("dp_charge_per_sell", 0)) if sell else Decimal("0")
    return brokerage + stt + exchange + sebi + stamp + gst + dp


def side_charges(qty, price, side, cfg, product="MIS"):
    """Estimated charges for one side only (side "buy" or "sell"), in rupees, rounded to paise."""
    return _side_cost(qty, price, side, _charges_block(cfg, product)).quantize(PAISE, rounding=ROUND_HALF_UP)



def loss_caps(c, account_value):
    """Per-trade and daily loss limits in rupees: the smaller of the fixed rupee limit
    (max_loss_per_trade_inr / max_daily_loss_inr) and the percent of the account
    (max_loss_per_trade_pct / max_daily_loss_pct), whichever are set. None = no limit.
    Percent limits grow and shrink with the account, rounded down to the paisa."""
    out = []
    for inr_key, pct_key in (("max_loss_per_trade_inr", "max_loss_per_trade_pct"),
                             ("max_daily_loss_inr", "max_daily_loss_pct")):
        caps = []
        fixed = _f(c.get(inr_key))
        if fixed:
            caps.append(fixed)
        pct = _f(c.get(pct_key))
        if pct and account_value and account_value > 0:
            caps.append(float((D(account_value) * D(pct) / D(100)).quantize(PAISE, rounding=ROUND_DOWN)))
        out.append(min(caps) if caps else None)
    return out[0], out[1]

def round_trip_charges(qty, buy_price, sell_price, cfg, product="MIS"):
    """Estimated charges for buying qty at buy_price and selling at sell_price, in rupees, rounded to paise."""
    if D(qty) <= 0:
        return Decimal("0.00")
    c = _charges_block(cfg, product)
    total = _side_cost(qty, buy_price, "buy", c) + _side_cost(qty, sell_price, "sell", c)
    return total.quantize(PAISE, rounding=ROUND_HALF_UP)


def account(cfg, portfolio, prices):
    """Starting account: cash and position values. No portfolio = a fresh
    paper account funded with the budget."""
    warnings = []
    if portfolio is None:
        budget = _f(cfg.get("budget"))
        if not budget:
            raise RiskError("no trader/portfolio.json and no budget in the config: "
                            "nothing to check the orders against")
        return {"cash": budget, "shares": {}, "values": {}}, warnings
    cash = _f(portfolio.get("cash"))
    if cash is None:
        raise RiskError("portfolio.json needs a \"cash\" number")
    shares, values = {}, {}
    for p in portfolio.get("positions", []):
        t = norm_symbol(p.get("symbol") or p.get("ticker"))
        if not t:
            continue
        n = _f(p.get("shares", p.get("qty")))
        if n is None:
            n = sum(_f(l.get("shares")) or 0 for l in p.get("lots", []))
        shares[t] = shares.get(t, 0) + n
        if prices.get(t):
            values[t] = shares[t] * prices[t]
        else:
            basis = sum(_f(l.get("cost")) or 0 for l in p.get("lots", []))
            values[t] = basis
            warnings.append("no price for %s: valued at its cost %s" % (t, inr(basis)))
    return {"cash": cash, "shares": shares, "values": values}, warnings


def rec_day(rec):
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


def rec_is_entry(rec):
    """trader-broker logs the kind trader-risk gave; without one, a buy is an entry."""
    k = rec.get("kind")
    if k:
        return k == "entry"
    return str(rec.get("side", "")).lower() == "buy"


def placed_today(state, today):
    """Paper orders recorded as placed (said yes to) today by trader-broker."""
    return [r for r in (state or {}).get("orders", []) if r.get("status") == "placed" and rec_day(r) == today]


def realized_today(state, today):
    """Net realized P&L of today's paper exits (after estimated charges), as trader-broker logged it."""
    total = 0.0
    for r in (state or {}).get("orders", []):
        if r.get("status") == "filled" and rec_day(r) == today and _f(r.get("realized_pnl")) is not None:
            total += _f(r["realized_pnl"])
    return round(total, 2)


def _num(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.4f" % x).rstrip("0")


def _pct(x):
    x = float(x)
    return str(int(x)) if x == int(x) else ("%.2f" % x)


# ---------------------------------------------------------------- the check

def check(orders, cfg, portfolio=None, prices=None, state=None, today=None, now=None, price_times=None):
    """Pure function. Returns {"results": [...], "pass": n, "block": n, "warnings": [...]}.

    now          naive UTC (default: the real clock); its IST date is "today"
    price_times  {SYM: naive UTC time of that price}; None = every price counts as fresh"""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    prices = {norm_symbol(k): float(v) for k, v in (prices or {}).items() if _f(v)}
    now_utc = now or parse_now(None)
    now_ist = to_ist(now_utc)
    today = today or now_ist.date().isoformat()
    acct, top_warn = account(c, portfolio, prices)
    trade_cap, daily_cap = loss_caps(c, acct["cash"] + sum(acct["values"].values()))
    blocked = {norm_symbol(b) for b in c.get("blocked") or []}
    done_today = placed_today(state, today)
    count_today = len(done_today)
    entries_today = [r for r in done_today if rec_is_entry(r) and r.get("day_trade", True) is not False]
    loss_today = 0.0
    for r in entries_today:
        ml = _f(r.get("max_loss"))
        if ml is None:
            top_warn.append("an entry placed today (%s %s) has no max loss in the log; not counted in "
                            "the daily loss" % (r.get("side"), r.get("symbol")))
        else:
            loss_today += ml
    realized = realized_today(state, today)
    if -realized > loss_today + CENT:
        top_warn.append("today's realized loss %s is bigger than the max losses planned at the stops (%s): "
                        "a stop filled worse than planned, so the realized loss counts"
                        % (inr(-realized), inr(loss_today)))
        loss_today = -realized
    placed_keys = {(norm_symbol(r.get("symbol")), str(r.get("side", "")).lower()) for r in done_today}
    win_reasons, win_warns = window_check(now_ist, c)
    seen = set()
    results = []
    batch_entries, batch_loss = 0, 0.0
    if c.get("paper") is False:
        top_warn.append("\"paper\" is false, but this pack is paper only: nothing is ever sent to a broker")
    top_warn.extend(win_warns)

    def fresh(sym):
        if sym not in prices:
            return None
        if price_times is None:
            return prices[sym]
        t = price_times.get(sym)
        if t is None:
            return None
        age = (now_utc - t).total_seconds()
        return prices[sym] if -60 <= age <= FRESH_MINUTES * 60 else None

    for i, o in enumerate(orders, 1):
        reasons, warns, info = [], [], []
        later = []                       # entry-only reasons, turned into warnings for an exit
        sym = norm_symbol(o.get("symbol"))
        side = str(o.get("side", "")).strip().lower()
        typ = str(o.get("order_type", "MARKET")).strip().upper()
        validity = str(o.get("validity", "DAY")).strip().upper()
        product = str(o.get("product") or c.get("product") or "MIS").strip().upper()
        exchange = str(o.get("exchange") or "NSE").strip().upper()
        qty = o.get("qty")
        plan = o.get("plan") if isinstance(o.get("plan"), dict) else {}
        value = None

        # format
        if not sym:
            reasons.append("format: no symbol")
        if side not in ("buy", "sell"):
            reasons.append("format: side must be BUY or SELL, got %r" % o.get("side"))
        q = _f(qty)
        if o.get("notional") is not None or o.get("amount") is not None:
            reasons.append("format: NSE orders are whole shares: give qty, not a rupee amount")
        if qty is None:
            reasons.append("format: no qty (whole shares)")
            q = None
        elif q is None or q <= 0 or abs(q - round(q)) > 1e-9:
            reasons.append("format: qty must be a whole number of shares, got %r" % qty)
            q = None
        for k in PRICE_FIELDS:
            if o.get(k) is not None:
                v = _f(o.get(k))
                if v is None or v <= 0:
                    reasons.append("format: %s must be a positive number, got %r" % (k, o.get(k)))
                elif not on_tick(v, sym, c):
                    reasons.append("format: %s %s is not on the NSE tick (%s for %s)"
                                   % (k, o.get(k), tick_size(v, sym, c), sym or "this price"))
        if typ not in TYPES:
            reasons.append("format: unknown order_type %r (MARKET, LIMIT, SL or SL-M)" % o.get("order_type"))
        if validity not in VALIDITIES:
            reasons.append("format: unknown validity %r (DAY or IOC)" % o.get("validity"))
        if typ in ("LIMIT", "SL") and o.get("price") is None:
            reasons.append("format: a %s order needs a price" % typ)
        if typ in ("SL", "SL-M") and o.get("trigger_price") is None:
            reasons.append("format: an %s order needs a trigger_price" % typ)

        # asset
        compact = sym.replace(" ", "")
        if exchange != "NSE":
            reasons.append("asset: exchange %s: this pack trades NSE cash equities only" % exchange)
        if sym and OPTION.match(compact):
            if not c.get("allow_options"):
                reasons.append("asset: %s is an option contract; options are off "
                               "(\"allow_options\": false)" % sym)
            else:
                warns.append("option order: options can lose 100%% of what you pay")
        elif sym and FUTURE.match(compact):
            reasons.append("asset: %s is a futures contract; this pack trades NSE cash equities only" % sym)
        elif sym and ("/" in sym or not SYMBOL.match(sym)):
            reasons.append("asset: %s does not look like an NSE equity symbol; "
                           "this pack trades NSE cash equities only" % sym)
        if product not in PRODUCTS:
            what = {"NRML": "an F&O product", "MTF": "margin trading (borrowed money)"}.get(product, "unknown")
            reasons.append("asset: product %s is %s; this pack uses MIS (intraday) or CNC (delivery)"
                           % (product, what))

        # the reference price: what one share costs to get in
        plan_entry = _f(plan.get("entry"))
        live = fresh(sym)
        ref, ref_from = None, None
        if typ == "LIMIT":
            ref, ref_from = _f(o.get("price")), "limit"
        elif typ in ("SL", "SL-M"):
            ref, ref_from = _f(o.get("trigger_price")), "trigger"
            if typ == "SL" and _f(o.get("price")) and ref and _f(o.get("price")) > ref:
                ref, ref_from = _f(o.get("price")), "limit"
        if ref is None:
            cands = [(p, w) for p, w in ((plan_entry, "plan"), (live, "price")) if p]
            if cands:
                ref, ref_from = max(cands, key=lambda x: x[0])
                ref = to_tick(ref, sym, c)
                if live and ref_from == "price" and plan_entry and live > plan_entry + CENT:
                    info.append("%s last %s is above the plan's entry %s: the risk is measured from %s"
                                % (sym, _p(live), _p(plan_entry), _p(ref)))
            elif sym in prices:
                ref, ref_from = prices[sym], "stale price"
        if plan_entry and live is None and sym in prices and price_times is not None and typ == "MARKET":
            warns.append("the %s price in trader/prices.json is older than %d minutes: not used"
                         % (sym, FRESH_MINUTES))
        if q and ref:
            value = q * ref

        # entry or exit
        held = acct["shares"].get(sym, 0.0)
        held_value = acct["values"].get(sym, 0.0)
        exiting = False
        if side == "sell" and held > 1e-9 and q is not None:
            exiting = q <= held + 1e-9
        elif side == "buy" and held < -1e-9 and q is not None:
            exiting = q <= -held + 1e-9
        kind = "exit" if exiting else "entry"
        if kind == "entry" and value is None and q:
            later.append("price: no price for %s to value a %s-share order; add it to trader/prices.json "
                         "(trader-alerts: alerts.py quote %s --write) or the plan" % (sym, _num(q), sym))

        # blocked list and size
        if sym in blocked:
            later.append("blocked: %s is on your blocked list" % sym)
        if value is not None:
            if value < float(c.get("min_order_inr") or 0) - CENT:
                later.append("size: %s is under your %s minimum order"
                             % (inr(value), inr(c["min_order_inr"])))
            if c.get("max_order_inr") and value > float(c["max_order_inr"]) + CENT:
                later.append("size: %s is over your %s max order"
                             % (inr(value), inr(c["max_order_inr"])))

        # account effects, simulated in order
        cash = acct["cash"]
        total = cash + sum(acct["values"].values())
        buffer_inr = total * float(c.get("cash_buffer_pct") or 0) / 100.0
        if value is not None and side == "buy" and kind == "entry":
            after_cash = cash - value
            if after_cash < -CENT and not c.get("allow_margin"):
                later.append("cash: needs %s but only %s cash; that would be margin (borrowed money, "
                             "including the broker's MIS leverage)" % (inr(value), inr(cash)))
            elif after_cash < buffer_inr - CENT:
                later.append("cash: leaves %s cash, under your %s%% buffer of %s"
                             % (inr(max(after_cash, 0)), _pct(c["cash_buffer_pct"]), inr(buffer_inr)))
            pos_after = held_value + value
            limit = total * float(c.get("max_position_pct") or 100) / 100.0
            if total > 0 and pos_after > limit + CENT:
                later.append("position: %s would be %s, %.1f%% of the %s account, over your %s%% cap"
                             % (sym, inr(pos_after), 100.0 * pos_after / total, inr(total),
                                _pct(c["max_position_pct"])))
        if side == "sell" and sym and kind == "entry":
            over = (q > held + 1e-9) if q is not None else held <= 0
            if over and not c.get("allow_short"):
                reasons.append("short: selling more %s than you hold (%s shares); short selling is off. "
                               "If you bought it, record the paper fill first (ticket.py fill)"
                               % (sym, _num(held)))

        # day-trade checks: stop, loss, reward:risk, daily loss, trades, window
        max_loss = risk_ps = rr = stop = target = charges = None
        day_trade = product == "MIS" or any(o.get(k) is not None for k in ("stop_loss", "target")) or bool(plan)
        if kind == "entry" and side in ("buy", "sell") and not day_trade:
            info.append("portfolio order (%s, no stop or target%s): the day-trade checks do not apply"
                        % (product, (", from " + str(o["source"])) if o.get("source") else ""))
            if win_reasons and "closed" in win_reasons[0]:
                warns.append(win_reasons[0].replace("window: ", "") + ": on paper it is recorded at the next "
                             "session's price")
        if kind == "entry" and side in ("buy", "sell") and day_trade:
            long = side == "buy"
            leg_stop, plan_stop = _f(o.get("stop_loss")), _f(plan.get("stop"))
            stop = leg_stop if leg_stop else plan_stop
            target = _f(o.get("target")) or _f(plan.get("target"))
            if leg_stop and plan_stop and abs(leg_stop - plan_stop) > CENT:
                warns.append("the order's stop_loss %s differs from the plan's stop %s: the order's is the "
                             "one that counts" % (_p(leg_stop), _p(plan_stop)))
            if stop and not leg_stop:
                warns.append("the stop %s is in the plan only, not on the order: set a stop alert "
                             "(trader-alerts: alerts.py add --from-plan)" % _p(stop))
            if not stop:
                if c.get("require_stop", True):
                    later.append("stop: no stop. Every entry needs one (\"require_stop\": true): a stop_loss "
                                 "on the order, from trader-exit and trader-budget")
                else:
                    warns.append("no stop: the max loss is not capped, so it is not counted in the daily loss")
            elif ref:
                if (long and stop >= ref - CENT) or (not long and stop <= ref + CENT):
                    later.append("stop: the stop %s must be %s the entry %s for a %s"
                                 % (_p(stop), "below" if long else "above", _p(ref), side.upper()))
                else:
                    risk_d = abs(D(ref) - D(stop))
                    risk_ps = float(risk_d)
                    shares = q or 0
                    part = (D(shares) * risk_d).quantize(PAISE)
                    if long:
                        ch = round_trip_charges(shares, ref, stop, c, product)
                    else:
                        ch = round_trip_charges(shares, stop, ref, c, product)
                    charges = float(ch)
                    max_loss = float(part + ch)
                    cap = trade_cap
                    if cap and max_loss > cap + CENT:
                        later.append("loss: %s shares x %s risk a share = %s at the stop, plus about %s of "
                                     "charges = %s, over your %s max loss per trade"
                                     % (_num(shares), _p(risk_ps), inr(part), inr(ch), inr(max_loss), inr(cap)))
                    min_rr = _f(c.get("min_reward_risk"))
                    if target:
                        if (long and target <= ref + CENT) or (not long and target >= ref - CENT):
                            later.append("target: the target %s must be %s the entry %s"
                                         % (_p(target), "above" if long else "below", _p(ref)))
                        else:
                            rr = float((abs(D(target) - D(ref)) / risk_d).quantize(PAISE, rounding=ROUND_HALF_UP))
                            if min_rr and rr < min_rr - 1e-9:
                                later.append("reward:risk: %.2f (target %s, entry %s, stop %s) is under your "
                                             "minimum %s" % (rr, _p(target), _p(ref), _p(stop), _num(min_rr)))
                    elif min_rr:
                        later.append("reward:risk: no target to measure it against (min_reward_risk %s)"
                                     % _num(min_rr))
            daily = daily_cap
            if daily and max_loss is not None:
                used = loss_today + batch_loss
                if used + max_loss > daily + CENT:
                    later.append("daily loss: %s already at risk today plus %s for this one = %s, over your %s "
                                 "daily loss limit" % (inr(used), inr(max_loss), inr(used + max_loss), inr(daily)))
            cap_t = int(c.get("max_trades_per_day") or 0)
            if cap_t and len(entries_today) + batch_entries >= cap_t:
                later.append("trades: %d entries placed today plus %d passed earlier in this batch, your limit "
                             "is %d a day" % (len(entries_today), batch_entries, cap_t))
            later.extend(win_reasons)
            if stop and ref and risk_ps:
                info.append("entry %s (%s), stop %s, target %s: risk %s a share"
                            % (_p(ref), REF_WORDS.get(ref_from, ref_from), _p(stop),
                               _p(target) if target else "none", _p(risk_ps)))
                info.append("max loss %s incl. about %s charges%s, reward:risk %s%s"
                            % (inr(max_loss), inr(charges), (" (limit %s)" % inr(trade_cap))
                               if trade_cap else "",
                               ("%.2f" % rr) if rr is not None else "n/a",
                               (" (min %s)" % _num(c["min_reward_risk"])) if _f(c.get("min_reward_risk")) else ""))
            if daily or cap_t:
                info.append("today before this: %d of %s trades, %s of %s daily loss"
                            % (len(entries_today) + batch_entries, cap_t or "unlimited",
                               inr(loss_today + batch_loss), inr(daily) if daily else "no limit on"))

        # duplicates and the daily order limit
        key = (sym, side)
        if key in seen:
            later.append("duplicate: a second %s %s in this batch" % (side.upper(), sym))
        if key in placed_keys:
            later.append("duplicate: a %s %s was already placed today" % (side.upper(), sym))
        passed_so_far = sum(1 for r in results if r["verdict"] == "PASS")
        cap_n = int(c.get("max_orders_per_day") or 0)
        if cap_n and count_today + passed_so_far >= cap_n:
            later.append("daily limit: %d placed today plus %d passed earlier in this batch, "
                         "your limit is %d a day" % (count_today, passed_so_far, cap_n))
        seen.add(key)

        if kind == "entry":
            reasons.extend(later)
        else:
            warns.extend("exit, not blocked: " + x for x in later)

        verdict = "BLOCK" if reasons else "PASS"
        if verdict == "PASS":
            if kind == "entry" and side in ("buy", "sell") and day_trade:
                batch_entries += 1
                batch_loss += max_loss or 0.0
            if q is not None:
                if side == "buy":
                    if value is not None:
                        acct["cash"] -= value
                        acct["values"][sym] = acct["values"].get(sym, 0.0) + value
                    acct["shares"][sym] = held + q
                elif side == "sell":
                    if value is not None:
                        acct["cash"] += value
                        acct["values"][sym] = max(acct["values"].get(sym, 0.0) - value, 0.0)
                    acct["shares"][sym] = held - q
        results.append({
            "index": i, "symbol": sym, "side": side, "kind": kind, "product": product, "day_trade": day_trade,
            "amount": "%s shares" % (_num(q) if q is not None else qty),
            "value_inr": round(value, 2) if value is not None else None,
            "entry_ref": round(ref, 2) if ref else None, "entry_ref_from": ref_from,
            "stop": stop, "target": target, "risk_per_share": risk_ps, "est_charges": charges,
            "max_loss": max_loss, "reward_risk": rr, "fingerprint": fingerprint(o), "verdict": verdict,
            "reasons": reasons, "warnings": warns, "info": info,
        })

    return {
        "date": today,
        "now_ist": now_ist.strftime("%Y-%m-%d %H:%M"),
        "paper": True,
        "results": results,
        "pass": sum(1 for r in results if r["verdict"] == "PASS"),
        "block": sum(1 for r in results if r["verdict"] == "BLOCK"),
        "warnings": top_warn,
        "cash_after": round(acct["cash"], 2),
        "today": {"orders_placed": count_today, "entries_placed": len(entries_today),
                  "loss_at_risk": round(loss_today, 2), "realized_pnl": realized},
    }


def report(res):
    lines = []
    for w in res["warnings"]:
        lines.append("WARNING: " + w)
    if res["warnings"]:
        lines.append("")
    for r in res["results"]:
        lines.append("%-5s #%d %s %s %s, %s, %s" % (r["verdict"], r["index"], r["side"].upper(), r["symbol"],
                                                    r["amount"], r["product"], r["kind"]))
        for x in r.get("info", []):
            lines.append("          " + x)
        for x in r["reasons"]:
            lines.append("        - " + x)
        for x in r["warnings"]:
            lines.append("        ~ " + x)
    lines.append("")
    lines.append("%d passed, %d blocked at %s IST. Cash after the passed orders: %s (paper account)."
                 % (res["pass"], res["block"], res["now_ist"], inr(res["cash_after"])))
    if res["block"]:
        lines.append("Blocked orders never reach the user for a yes. Fix the order or your rules, then check again.")
    else:
        lines.append("Every order passed. trader-broker still asks you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


def load_prices(pdoc):
    """prices.json -> ({SYM: price}, {SYM: price time as naive UTC or None}).

    The price time is the quote's own time (detail.time), else when it was fetched
    (detail.fetched), else the file's as_of."""
    if not isinstance(pdoc, dict):
        return {}, {}
    prices = pdoc.get("prices", pdoc)
    if not isinstance(prices, dict):
        return {}, {}
    out, times = {}, {}
    as_of = parse_utc(pdoc.get("as_of"))
    detail = pdoc.get("detail") or {}
    for s, p in prices.items():
        if _f(p) is None:
            continue
        s = norm_symbol(s)
        out[s] = float(p)
        d = detail.get(s) or {}
        times[s] = parse_utc(d.get("time")) or parse_utc(d.get("fetched")) or as_of
    return out, times


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check proposed NSE paper orders against your limits (trader-risk).")
    ap.add_argument("--orders", default="trader/orders.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your paper account; if missing, a fresh account funded with the budget")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--price", action="append", default=[], metavar="SYM=LTP",
                    help="a fresh price you just fetched (e.g. the cm-market MCP), counted as of now")
    ap.add_argument("--state", default="trader/state/broker.json", help="what trader-broker placed today")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-25 09:40\"")
    ap.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")
    ap.add_argument("--out", default="trader/state/risk.json", help="where the verdicts are recorded")
    ap.add_argument("--no-write", action="store_true", help="do not record the verdicts")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        now = parse_now(a.now)
        if a.today and not re.match(r"^\d{4}-\d{2}-\d{2}$", a.today):
            raise RiskError("--today wants a date like 2026-11-25")
        doc = read_json(a.orders, "orders file (run trader-budget first)")
        orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
        if not isinstance(orders, list) or not orders:
            raise RiskError("no orders in %s" % a.orders)
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio", required=False)
        pdoc = read_json(a.prices, "prices", required=False) or {}
        prices, times = load_prices(pdoc)
        for item in a.price:
            sym, _, val = item.partition("=")
            if not sym or _f(val) is None or _f(val) <= 0:
                raise RiskError("--price wants SYMBOL=PRICE, like --price INFY=1151.00")
            prices[norm_symbol(sym)] = _f(val)
            times[norm_symbol(sym)] = now
        state = read_json(a.state, "broker state", required=False)
        res = check(orders, cfg, portfolio, prices, state, a.today, now, times)
        if pdoc.get("as_of"):
            res["prices_as_of"] = pdoc["as_of"]
        if not a.no_write:
            d = os.path.dirname(a.out)
            if d:
                os.makedirs(d, exist_ok=True)
            rec = dict(res)
            rec["checked_at"] = datetime.datetime.now(datetime.timezone.utc).replace(
                microsecond=0, tzinfo=None).strftime("%Y-%m-%dT%H:%M:%SZ")
            rec["orders_file"] = a.orders
            tmp = a.out + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(rec, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, a.out)
    except RiskError as e:
        print("check.py: %s" % e, file=sys.stderr)
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False) if a.json else report(res))
    return 1 if res["block"] else 0


if __name__ == "__main__":
    sys.exit(main())
