#!/usr/bin/env python3
"""Position sizing for trader-budget. Standard library only, no network.

Default mode: sizes ONE NSE day trade from trader/plan.json (written by
trader-exit) to your budget and your max loss per trade, then writes one
paper order (entry, stop-loss, target) to trader/orders.json. It never places
anything: trader-risk checks the order and trader-broker asks you yes or no,
and even then it is a paper trade.

    python3 size.py                                  # trader/plan.json + trader/config.json
    python3 size.py --write                          # write trader/orders.json
    python3 size.py --limit                          # a LIMIT order at the plan's entry
    python3 size.py --limit 1148.50 --write          # a LIMIT order at 1148.50
    python3 size.py --price 1151 --json              # a fresh LTP (e.g. the cm-market MCP)
    python3 size.py --now "2026-11-25 09:40" --json  # pin the clock (IST)

How many shares. Whole shares only (NSE cash equities trade in whole shares).

    shares = the smallest of
      max loss       the most shares whose loss at the stop, qty x (entry - stop)
                     PLUS the estimated round-trip charges, fits max_loss_per_trade_inr
      position cap   budget x max_position_pct / entry
      max order      max_order_inr / entry
      cash           (budget minus the cash buffer) / entry
                     (and no more than the cash in trader/portfolio.json, if you have one)

The entry it sizes at: a limit order's limit price; for a market order the
plan's entry, or a fresh price (--price, or trader/prices.json under 15
minutes old) if that is higher, because a price that ran up since the plan
means a bigger loss at the same stop. Zero shares (the stop is too far away
for your max loss) is a plain refusal: no order is written. So is a
reward:risk under min_reward_risk (the price ran toward the target).

Estimated charges (Indian intraday MIS equity, defaults below, override them
under "charges" in trader/config.json; check them against your broker):
brokerage min(₹20, 0.03%) per executed order, STT 0.025% of the sell side,
NSE transaction charge 0.00297% and SEBI fee 0.0001% of both sides, stamp
duty 0.003% of the buy side, GST 18% on brokerage + transaction + SEBI fee.

Prices this tool sets are rounded to the NSE tick (0.01 under ₹250, 0.05
to ₹1,000, 0.10 to ₹5,000, 0.50 to ₹10,000, 1.00 to ₹20,000, 5.00
above), or to "tick_size": {"SYMBOL": 0.1} in trader/config.json.

Weights mode (kept from v1, no longer the headline): split a budget across a
list of NSE stocks by weight, whole shares, CNC (delivery).

    python3 size.py --weights RELIANCE=30,HDFCBANK=25,INFY=20,TCS=15,SBIN=10 --prices trader/prices.json
    python3 size.py --targets my-weights.json --budget 100000 --write

  1. cash buffer   budget x cash_buffer_pct stays in cash, never invested
  2. weights       renormalised to 100 over the stocks you keep (blocked
                   symbols are dropped first; --top N keeps the N biggest)
  3. cap           no stock gets more than max_position_pct of the budget;
                   anything over the cap is shared out to the others by
                   weight, again and again until nobody is over
  4. min order     a slice under min_order_inr is dropped and its weight
                   shared out
  5. whole shares  each slice is bought in whole shares at its price

Money that cannot be invested is reported as "left idle", never hidden.
Education and tooling, not financial advice.
"""

import argparse
import datetime
import json
import math
import os
import sys
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP

# defaults: the contract's config.example.json. Missing keys fall back to these.
DEFAULTS = {
    "budget": None,
    "cash_buffer_pct": 10,
    "max_position_pct": 75,
    "max_order_inr": 80000,
    "min_order_inr": 500,
    "max_loss_per_trade_inr": 500,
    "max_daily_loss_inr": 1500,
    "max_trades_per_day": 3,
    "max_orders_per_day": 10,
    "min_reward_risk": 1.0,
    "require_stop": True,
    "no_entries_before": "09:30",
    "no_entries_after": "14:30",
    "flat_by": "15:10",
    "product": "MIS",
    "paper": True,
    "blocked": [],
    "allow_options": False,
    "allow_margin": False,
    "allow_short": False,
}
CHARGES = {
    "brokerage_per_order": 20,   # rupees, the cap per executed order
    "brokerage_pct": 0.03,       # % of that order's turnover, if lower than the cap
    "stt_sell_pct": 0.025,       # % of the sell turnover (intraday)
    "exchange_txn_pct": 0.00297,  # % of turnover, both sides (NSE)
    "sebi_pct": 0.0001,          # % of turnover, both sides (₹10 a crore)
    "stamp_buy_pct": 0.003,      # % of the buy turnover
    "gst_pct": 18,               # % on brokerage + exchange charge + SEBI fee
}
CHARGES_CNC = {                  # delivery (CNC); verify with your broker
    "brokerage_per_order": 0, "brokerage_pct": 0, "stt_buy_pct": 0.1, "stt_sell_pct": 0.1,
    "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "gst_pct": 18,
    "dp_charge_per_sell": 15.93,  # rupees per scrip per sell day, GST included
}
TICKS = ((250, "0.01"), (1000, "0.05"), (5000, "0.10"), (10000, "0.50"), (20000, "1.00"))
TOP_TICK = "5.00"
EPS = 1e-9
FRESH_MINUTES = 15
IST = datetime.timedelta(hours=5, minutes=30)
SETUP_WORDS = {"orb": "opening-range breakout", "flag": "flag", "bounce": "oversold bounce",
               "level": "close above a level"}
PAISE = Decimal("0.01")


class SizeError(Exception):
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
        raise SizeError("--now wants a time like \"2026-11-25 09:40\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_utc(text):
    """"2026-11-25T04:11:00Z" -> naive UTC, or None."""
    if not text:
        return None
    try:
        dt = datetime.datetime.fromisoformat(str(text).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is not None:
        dt = (dt - dt.utcoffset()).replace(tzinfo=None)
    return dt


def utc_iso(now_utc=None):
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- inputs

def read_json(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        raise SizeError("no %s at %s" % (what, path))
    except json.JSONDecodeError as e:
        raise SizeError("%s is not valid JSON: %s" % (path, e))


def load_config(path):
    cfg = dict(DEFAULTS)
    if path and os.path.exists(path):
        cfg.update(read_json(path, "config"))
    return cfg


def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def norm_symbol(s):
    """" reliance.ns " -> "RELIANCE": plain NSE symbols everywhere."""
    s = str(s or "").strip().upper()
    if s.endswith(".NS"):
        s = s[:-3]
    return s


def parse_weights(data):
    """Accept a weights file, a {symbol: weight} dict or a list of rows.

    Returns [{"ticker", "name", "weight"}] with weight as a float."""
    if isinstance(data, dict) and "weights" in data:
        data = data["weights"]
    rows = []
    if isinstance(data, dict):
        for t, w in data.items():
            rows.append({"ticker": t, "name": "", "weight": w})
    elif isinstance(data, list):
        for i, r in enumerate(data):
            if not isinstance(r, dict):
                raise SizeError("weights[%d] is not an object" % i)
            t = r.get("symbol") or r.get("ticker")
            w = r.get("weight", r.get("weight_pct", r.get("pct")))
            if not t or w is None:
                raise SizeError("weights[%d] needs a symbol and a weight" % i)
            rows.append({"ticker": t, "name": r.get("name", ""), "weight": w})
    else:
        raise SizeError("weights must be a list or an object")
    out = []
    for r in rows:
        try:
            w = float(r["weight"])
        except (TypeError, ValueError):
            raise SizeError("weight for %s is not a number: %r" % (r["ticker"], r["weight"]))
        out.append({"ticker": norm_symbol(r["ticker"]), "name": r["name"] or "", "weight": w})
    return out


def weights_from_arg(text):
    """RELIANCE=30,M&M=10 -> {symbol: weight}"""
    out = {}
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if "=" not in part:
            raise SizeError("--weights wants SYMBOL=WEIGHT pairs, got %r" % part)
        t, w = part.split("=", 1)
        out[norm_symbol(t)] = w.strip()
    return out


def load_prices(path):
    if not path:
        return {}
    data = read_json(path, "prices")
    prices = data.get("prices", data) if isinstance(data, dict) else {}
    out = {}
    for t, p in prices.items():
        try:
            out[norm_symbol(t)] = float(p)
        except (TypeError, ValueError):
            continue
    return out


def price_time(doc, sym):
    """When this symbol's price is from: the quote's own time (detail[sym].time), else when it
    was fetched (detail[sym].fetched), else the file's as_of."""
    det = ((doc or {}).get("detail") or {}).get(sym) or {}
    for key in ("time", "fetched"):
        t = parse_utc(det.get(key))
        if t:
            return t
    return parse_utc((doc or {}).get("as_of"))


def fresh_price(doc, sym, now_utc, minutes=FRESH_MINUTES):
    """(price, fetched_utc, fresh) for sym from a prices.json doc, or (None, None, False)."""
    if not isinstance(doc, dict):
        return None, None, False
    p = _f((doc.get("prices") or {}).get(sym))
    if p is None or p <= 0:
        return None, None, False
    t = price_time(doc, sym)
    if t is None:
        return p, None, False
    age = (now_utc - t).total_seconds()
    return p, t, -60 <= age <= minutes * 60


# ---------------------------------------------------------------- money, ticks and charges

def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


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
    """Round a price to its tick: nearest (half up), or down."""
    p = D(price)
    t = tick_size(p, symbol, cfg)
    n = (p / t).quantize(Decimal("1"), rounding=ROUND_DOWN if down else ROUND_HALF_UP)
    return float((n * t).quantize(PAISE))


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


def shares_for(amount, per_share):
    """Whole shares that fit in amount at per_share, exact in paise."""
    a, p = D(amount), D(per_share)
    if p <= 0 or a <= 0:
        return 0
    return int(a // p)


def loss_at_stop(qty, entry, stop, cfg, product="MIS"):
    """(total, price part, charges): qty x (entry - stop) plus the round trip's estimated charges."""
    part = (D(qty) * (D(entry) - D(stop))).quantize(PAISE)
    ch = round_trip_charges(qty, entry, stop, cfg, product)
    return part + ch, part, ch


def shares_for_loss(max_loss, entry, stop, cfg, product="MIS"):
    """The most whole shares whose loss at the stop, charges included, fits max_loss."""
    risk = D(entry) - D(stop)
    if risk <= 0 or D(max_loss) <= 0:
        return 0
    q = int(D(max_loss) // risk)
    while q > 0 and loss_at_stop(q, entry, stop, cfg, product)[0] > D(max_loss):
        q -= 1
    return q


def _p(x):
    """1140.9 -> "1140.90"."""
    return "%.2f" % float(x)


def _num(x):
    x = round(float(x), 2)
    if abs(x - round(x)) < 0.005:
        return str(int(round(x)))
    return "%.2f" % x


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


# ---------------------------------------------------------------- plan mode (the default)

def size_trade(plan, cfg, budget=None, limit=None, price=None, cash=None, today=None):
    """Pure function: one plan + your rules -> the sizing (a dict). qty may be 0.

    limit  the limit price for a LIMIT order (None = MARKET)
    price  a FRESH latest price; a market order is sized at the higher of it and the plan's entry
    cash   the cash in trader/portfolio.json, if there is one
    today  IST date (YYYY-MM-DD); a plan for another day is refused"""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    if not isinstance(plan, dict):
        raise SizeError("the plan is not a JSON object")
    sym = norm_symbol(plan.get("symbol"))
    if not sym:
        raise SizeError("the plan has no symbol (run trader-exit)")
    side = str(plan.get("side") or "buy").strip().lower()
    if side != "buy":
        raise SizeError("this pack sizes long (buy) day trades only; the plan says %r" % side)
    if today and plan.get("date") and str(plan["date"]) != today:
        raise SizeError("the plan is for %s and today is %s in IST: make a new plan with trader-exit"
                        % (plan["date"], today))
    entry_plan, stop, target = _f(plan.get("entry")), _f(plan.get("stop")), _f(plan.get("target"))
    for name, v in (("entry", entry_plan), ("stop", stop), ("target", target)):
        if v is None or v <= 0:
            raise SizeError("the plan needs a positive %s (run trader-exit); an order needs entry, "
                            "stop and target" % name)
    blocked = {norm_symbol(b) for b in (c.get("blocked") or [])}
    if sym in blocked:
        raise SizeError("%s is on your blocked list" % sym)
    product = str(c.get("product") or "MIS").upper()
    if product not in ("MIS", "CNC"):
        raise SizeError("\"product\" must be MIS (intraday) or CNC (delivery), got %r" % c.get("product"))

    grow = budget is None and bool(c.get("grow_with_account")) and cash is not None
    budget = float(budget if budget is not None else (c.get("budget") or 0))
    if grow and cash > 0:
        budget = float(cash)  # the paper account as it stands now, so the limits grow with it
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader/config.json")
    buf_pct = float(c.get("cash_buffer_pct") or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")

    plan_ref = to_tick(entry_plan, sym, c)
    if limit is not None:
        ref, ref_from = to_tick(limit, sym, c), "limit"
    elif price is not None and to_tick(price, sym, c) > plan_ref:
        ref, ref_from = to_tick(price, sym, c), "price"
    else:
        ref, ref_from = plan_ref, "plan"
    stop, target = to_tick(stop, sym, c, down=True), to_tick(target, sym, c)
    if stop >= ref:
        raise SizeError("the stop %s is not below the entry %s; a long trade needs its stop underneath"
                        % (_p(stop), _p(ref)))
    if target <= ref:
        raise SizeError("the target %s is not above the entry %s: the move has already happened. "
                        "Skip it or make a new plan with trader-exit" % (_p(target), _p(ref)))
    risk_d = D(ref) - D(stop)
    reward_d = D(target) - D(ref)
    risk = float(risk_d)
    rr = float((reward_d / risk_d).quantize(PAISE, rounding=ROUND_HALF_UP))

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    available = budget - cash_buffer
    cash_note = "budget %s minus the %s cash buffer" % (inr(budget), inr(cash_buffer))
    if cash is not None and cash - cash_buffer < available - 0.005:
        available = cash - cash_buffer
        cash_note = "cash %s in trader/portfolio.json minus the %s buffer" % (inr(cash), inr(cash_buffer))
    available = max(round(available, 2), 0.0)

    limits = []
    max_loss, _ = loss_caps(c, budget)
    if max_loss:
        pct = _f(c.get("max_loss_per_trade_pct"))
        of = (" (%s%% of %s)" % (_num(pct), inr(budget))) if pct and abs(
            max_loss - float((D(budget) * D(pct) / D(100)).quantize(PAISE, rounding=ROUND_DOWN))) < 0.005 else ""
        limits.append({"name": "max loss", "inr": max_loss, "per": risk,
                       "shares": shares_for_loss(max_loss, ref, stop, c, product),
                       "how": "%s max loss%s / %s risk a share, charges included" % (inr(max_loss), of, _p(risk))})
    cap_pct = _f(c.get("max_position_pct"))
    if cap_pct:
        cap = round(budget * cap_pct / 100.0, 2)
        limits.append({"name": "position cap", "inr": cap, "per": ref, "shares": shares_for(cap, ref),
                       "how": "%s%% of %s = %s / %s" % (_num(cap_pct), inr(budget), inr(cap), _p(ref))})
    max_order = _f(c.get("max_order_inr"))
    if max_order:
        limits.append({"name": "max order", "inr": max_order, "per": ref, "shares": shares_for(max_order, ref),
                       "how": "%s / %s" % (inr(max_order), _p(ref))})
    limits.append({"name": "cash", "inr": available, "per": ref, "shares": shares_for(available, ref),
                   "how": "%s = %s / %s" % (cash_note, inr(available), _p(ref))})

    qty = max(0, min(l["shares"] for l in limits))
    bound = [l["name"] for l in limits if l["shares"] == qty]
    for l in limits:
        l["binds"] = l["name"] == bound[0]
    cost = float((D(qty) * D(ref)).quantize(PAISE))
    total, part, charges = loss_at_stop(qty, ref, stop, c, product)
    refusal = None
    if qty == 0:
        if bound[0] == "max loss":
            one, _, one_ch = loss_at_stop(1, ref, stop, c, product)
            refusal = ("one share loses %s at the stop (entry %s minus stop %s, plus about %s of charges), "
                       "more than your %s max loss per trade. No order. Skip this trade, or plan a closer "
                       "stop with trader-exit." % (inr(one), _p(ref), _p(stop), inr(one_ch), inr(max_loss)))
        else:
            refusal = ("one share of %s costs %s, more than your %s limit (%s). No order."
                       % (sym, inr(ref), bound[0], limits[[l["name"] for l in limits].index(bound[0])]["how"]))
    elif _f(c.get("min_reward_risk")) and rr < _f(c["min_reward_risk"]) - EPS:
        refusal = ("reward:risk %.2f (target %s, entry %s, stop %s) is under your minimum %s, so trader-risk "
                   "would block it. No order. Skip it, or make a new plan with trader-exit."
                   % (rr, _p(target), _p(ref), _p(stop), _num(c["min_reward_risk"])))
    elif cost < float(c.get("min_order_inr") or 0) - 0.005:
        refusal = ("%d share%s of %s is %s, under your %s minimum order. No order."
                   % (qty, "" if qty == 1 else "s", sym, inr(cost), inr(c["min_order_inr"])))
    return {
        "symbol": sym, "side": "buy", "setup": plan.get("setup", ""), "date": plan.get("date"),
        "entry_time": plan.get("entry_time", ""), "entry_plan": plan_ref,
        "entry": ref, "entry_from": ref_from, "stop": stop, "target": target,
        "risk_per_share": risk, "reward_risk": rr,
        "stop_label": plan.get("stop_label", ""), "target_label": plan.get("target_label", ""),
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer, "cash_available": available,
        "max_loss_per_trade_inr": max_loss, "limits": limits, "qty": qty, "bound_by": bound[0],
        "cost": cost, "loss_at_stop": float(part), "est_charges": float(charges), "max_loss": float(total),
        "flat_by": plan.get("flat_by") or c.get("flat_by"), "product": product,
        "order_type": "LIMIT" if limit is not None else "MARKET", "refusal": refusal,
    }


def paper_order(s):
    """The one proposed NSE paper order (the orders.json shape), plus why and plan."""
    if s["refusal"] or s["qty"] <= 0:
        return None
    o = {"symbol": s["symbol"], "exchange": "NSE", "side": "BUY", "qty": int(s["qty"]),
         "product": s["product"], "order_type": s["order_type"]}
    if s["order_type"] == "LIMIT":
        o["price"] = s["entry"]
    o.update({"stop_loss": s["stop"], "target": s["target"], "validity": "DAY", "flat_by": s["flat_by"],
              "max_loss": s["max_loss"], "est_charges": s["est_charges"], "source": "budget-plan"})
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "day trade")
    bound = {"max loss": "%s max loss per trade" % inr(s["max_loss_per_trade_inr"] or 0),
             "position cap": "position cap", "max order": "max order",
             "cash": "cash after the buffer"}[s["bound_by"]]
    o["why"] = ("%s on %s: %d shares, bound by your %s (%d x %s = %s at the stop plus about %s of charges "
                "= %s)" % (setup, s["symbol"], s["qty"], bound, s["qty"], _p(s["risk_per_share"]),
                           inr(s["loss_at_stop"]), inr(s["est_charges"]), inr(s["max_loss"])))
    o["plan"] = {"entry": s["entry"], "stop": s["stop"], "target": s["target"],
                 "risk_per_share": s["risk_per_share"], "max_loss": s["max_loss"], "setup": s["setup"],
                 "entry_time": s["entry_time"], "flat_by": s["flat_by"]}
    return o


def plan_report(s, order, notes=()):
    lines = []
    setup = SETUP_WORDS.get(s["setup"], s["setup"] or "setup")
    lines.append("%s buy (NSE, %s), %s, entry %s%s" % (s["symbol"], s["product"], setup, _p(s["entry_plan"]),
                                                     (" at " + s["entry_time"] + " IST") if s["entry_time"] else ""))
    lines.append("Stop %s%s. Target %s%s." % (_p(s["stop"]), (": " + s["stop_label"]) if s["stop_label"] else "",
                                             _p(s["target"]),
                                             (": " + s["target_label"]) if s["target_label"] else ""))
    for n in notes:
        lines.append(n)
    src = {"plan": "the plan's entry", "price": "the latest price, above the plan's entry",
           "limit": "your limit price"}[s["entry_from"]]
    lines.append("Sized at %s (%s). Risk %s a share (entry %s minus stop %s). Reward:risk %.2f."
                 % (_p(s["entry"]), src, _p(s["risk_per_share"]), _p(s["entry"]), _p(s["stop"]),
                    s["reward_risk"]))
    lines.append("")
    lines.append("Limits (whole shares; the smallest one wins):")
    for l in s["limits"]:
        lines.append("  %-13s %-66s %4d shares%s" % (l["name"], l["how"], l["shares"],
                                                      "  <- binds" if l["binds"] else ""))
    lines.append("")
    if order is None:
        lines.append("No order: " + s["refusal"])
        lines.append("Education and tooling, not financial advice.")
        return "\n".join(lines)
    lines.append("Size: %d shares of %s = %s at %s." % (s["qty"], s["symbol"], inr(s["cost"]), _p(s["entry"])))
    lines.append("Max loss at the stop: %d x %s = %s, plus about %s of charges = %s."
                 % (s["qty"], _p(s["risk_per_share"]), inr(s["loss_at_stop"]), inr(s["est_charges"]),
                    inr(s["max_loss"])))
    lines.append("A stop is a plan, not a promise: in a fast market it can fill below %s." % _p(s["stop"]))
    lines.append("")
    lines.append("Proposed paper order (nothing has been placed):")
    how = "LIMIT %s" % _p(order["price"]) if order["order_type"] == "LIMIT" else "MARKET"
    lines.append("  BUY %d %s on NSE, %s, %s, DAY, stop-loss %s, target %s"
                 % (order["qty"], order["symbol"], order["product"], how, _p(order["stop_loss"]),
                    _p(order["target"])))
    if s["flat_by"]:
        lines.append("Flat by %s IST: anything still open then gets closed (trader-alerts rings, "
                     "trader-broker flatten), ahead of the broker's MIS auto square-off." % s["flat_by"])
    lines.append("")
    lines.append("Next: trader-risk checks it, then trader-broker asks you yes or no.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- weights mode (v1)

def normalise(rows, blocked=(), top=None):
    """Drop blocked and non-positive weights, keep the top N, renormalise to 100."""
    blocked = {norm_symbol(b) for b in (blocked or [])}
    dropped, keep, seen = [], [], set()
    for r in rows:
        if r["ticker"] in seen:
            raise SizeError("%s is listed twice in the weights" % r["ticker"])
        seen.add(r["ticker"])
        if r["ticker"] in blocked:
            dropped.append({"ticker": r["ticker"], "reason": "on your blocked list"})
        elif r["weight"] <= 0:
            dropped.append({"ticker": r["ticker"], "reason": "weight is zero or negative"})
        else:
            keep.append(dict(r))
    keep.sort(key=lambda r: -r["weight"])
    if top:
        for r in keep[top:]:
            dropped.append({"ticker": r["ticker"], "reason": "outside the top %d" % top})
        keep = keep[:top]
    total = sum(r["weight"] for r in keep)
    for r in keep:
        r["source_weight"] = r["weight"]
        r["weight"] = 100.0 * r["weight"] / total if total else 0.0
    return keep, dropped


def allocate(rows, investable, cap):
    """Exact (unrounded) rupees per symbol with the cap enforced.

    Proportional to weight; any stock over the cap is pinned at the cap and
    the rest of the money is shared over the others, repeated until no stock
    is over. Returns ({symbol: rupees}, set of capped symbols)."""
    alloc, capped = {}, set()
    active = [r for r in rows]
    money_left = investable
    while active:
        wsum = sum(r["weight"] for r in active)
        trial = {r["ticker"]: money_left * r["weight"] / wsum for r in active}
        over = [r for r in active if trial[r["ticker"]] > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for r in over:
            alloc[r["ticker"]] = cap
            capped.add(r["ticker"])
            money_left -= cap
        active = [r for r in active if r["ticker"] not in capped]
        if money_left <= EPS:
            for r in active:
                alloc[r["ticker"]] = 0.0
            break
    return alloc, capped


def round_to_unit(exact, capped, order, cap, unit):
    """Round to the unit (0.01 = paise) and keep the total.

    The total is the exact total rounded DOWN to the unit, so it never
    spends money you do not have. Each slice is rounded to the nearest unit,
    then the difference goes to the biggest stock that is not capped, then
    the next, never pushing anyone over the cap."""
    def units(x):
        return int(math.floor(x / unit + EPS))

    cap_u = units(cap)
    total_u = units(sum(exact.values()))
    out = {}
    for t, v in exact.items():
        out[t] = cap_u if t in capped else int(math.floor(v / unit + 0.5 + EPS))
    diff = total_u - sum(out.values())
    takers = [t for t in order if t not in capped]
    guard = 0
    while diff != 0 and takers and guard < 100000:
        moved = False
        for t in takers:
            if diff == 0:
                break
            if diff > 0 and out[t] + 1 <= cap_u:
                out[t] += 1
                diff -= 1
                moved = True
            elif diff < 0 and out[t] > 0:
                out[t] -= 1
                diff += 1
                moved = True
        if not moved:
            break
        guard += 1
    return {t: round(u * unit, 2) for t, u in out.items()}


def whole_shares(rupees, prices, order, cap, cash):
    """Whole shares: floor each slice, then buy one more share at a time for the
    stock furthest below its slice while cash lasts and the cap holds."""
    shares = {}
    for t in order:
        shares[t] = int(math.floor(rupees[t] / prices[t] + EPS)) if rupees[t] > 0 else 0
    spent = sum(shares[t] * prices[t] for t in order)
    left = cash - spent
    while True:
        best, gap = None, None
        for t in order:
            p = prices[t]
            if p > left + EPS or (shares[t] + 1) * p > cap + EPS:
                continue
            g = rupees[t] - shares[t] * p
            if best is None or g > gap + EPS:
                best, gap = t, g
        if best is None:
            break
        shares[best] += 1
        left -= prices[best]
    return shares


def size(rows, cfg, budget=None, prices=None, top=None):
    """Weights mode. Pure function: weights + rules + prices -> the full sizing result (a dict)."""
    budget = float(budget if budget is not None else (cfg.get("budget") or 0))
    if budget <= 0:
        raise SizeError("no budget: pass --budget or set \"budget\" in trader/config.json")
    buf_pct = float(cfg.get("cash_buffer_pct", 10))
    cap_pct = float(cfg.get("max_position_pct", 25))
    min_order = float(cfg.get("min_order_inr", 500) or 0)
    if not 0 <= buf_pct < 100:
        raise SizeError("cash_buffer_pct must be between 0 and 100")
    if not 0 < cap_pct <= 100:
        raise SizeError("max_position_pct must be above 0 and at most 100")
    prices = prices or {}

    keep, dropped = normalise(rows, cfg.get("blocked"), top)
    if not keep:
        raise SizeError("nothing to size: no weights left after the blocked list")
    missing = [r["ticker"] for r in keep if not prices.get(r["ticker"])]
    if missing:
        raise SizeError("whole shares need a price for: %s (add them to trader/prices.json, "
                        "e.g. with trader-alerts: alerts.py quote %s --write)"
                        % (", ".join(missing), " ".join(missing)))

    cash_buffer = round(budget * buf_pct / 100.0, 2)
    investable = round(budget - cash_buffer, 2)
    cap = round(budget * cap_pct / 100.0, 2)

    while True:
        live = [dict(r) for r in keep]
        tot = sum(r["source_weight"] for r in live)
        for r in live:
            r["weight"] = 100.0 * r["source_weight"] / tot
        exact, capped = allocate(live, investable, cap)
        order = [r["ticker"] for r in sorted(live, key=lambda r: -exact[r["ticker"]])]
        slices = round_to_unit(exact, capped, order, cap, 0.01)
        shares = whole_shares(slices, prices, order, cap, sum(slices.values()))
        rupees = {t: round(shares[t] * prices[t], 2) for t in order}
        small = [r for r in live if rupees[r["ticker"]] < min_order - EPS]
        if not small:
            break
        worst = min(small, key=lambda r: (r["source_weight"], r["ticker"]))
        if shares[worst["ticker"]] == 0:
            reason = ("one share costs %s, more than its slice; it cannot be bought in whole shares"
                      % inr(prices[worst["ticker"]]))
        else:
            reason = "its slice (%s) is under your %s minimum order" % (inr(rupees[worst["ticker"]]),
                                                                       inr(min_order))
        dropped.append({"ticker": worst["ticker"], "reason": reason})
        keep = [r for r in keep if r["ticker"] != worst["ticker"]]
        if not keep:
            raise SizeError("every slice is under your minimum order; raise the budget or hold fewer stocks")

    positions = []
    for r in sorted(live, key=lambda r: -r["weight"]):
        t = r["ticker"]
        positions.append({"ticker": t, "name": r["name"], "weight": round(r["weight"], 2),
                          "source_weight": r["source_weight"], "rupees": rupees[t], "price": prices[t],
                          "shares": shares[t], "capped": t in capped})
    invested = round(sum(p["rupees"] for p in positions), 2)
    return {
        "budget": budget, "cash_buffer_pct": buf_pct, "cash_buffer": cash_buffer,
        "investable": investable, "max_position_pct": cap_pct, "cap": cap,
        "min_order_inr": min_order, "positions": positions, "invested": invested,
        "idle": round(investable - invested, 2), "dropped": dropped,
    }


def orders_from(result, source=""):
    """Weights mode: proposed CNC (delivery) buys, one per position, in the orders.json shape."""
    out = []
    for p in result["positions"]:
        if p["shares"] <= 0:
            continue
        why = "%.2f%% of the split" % p["weight"]
        if source:
            why = "%s, weights from %s" % (why, source)
        if p["capped"]:
            why += "; capped at %s%% of the %s budget" % (_num(result["max_position_pct"]), inr(result["budget"]))
        out.append({"symbol": p["ticker"], "exchange": "NSE", "side": "BUY", "qty": int(p["shares"]),
                    "product": "CNC", "order_type": "MARKET", "validity": "DAY", "source": "budget-weights",
                    "why": why})
    return out


def report(result, orders, source=""):
    """Weights mode table."""
    r = result
    lines = []
    if source:
        lines.append("Weights from: %s" % source)
    lines.append("Budget %s, cash buffer %s%% = %s, investing %s, cap %s%% = %s per stock"
                 % (inr(r["budget"]), _num(r["cash_buffer_pct"]), inr(r["cash_buffer"]),
                    inr(r["investable"]), _num(r["max_position_pct"]), inr(r["cap"])))
    lines.append("")
    lines.append("%-11s %-22s %8s %13s %11s %7s  note" % ("symbol", "name", "weight", "rupees", "price", "shares"))
    for p in r["positions"]:
        row = "%-11s %-22s %7.2f%% %13s %11s %7d" % (p["ticker"], (p["name"] or "")[:22], p["weight"],
                                                      inr(p["rupees"]), _p(p["price"]), p["shares"])
        if p["capped"]:
            row += "  capped at %s%%" % _num(r["max_position_pct"])
        lines.append(row)
    lines.append("%-11s %-22s %8s %13s" % ("", "invested", "", inr(r["invested"])))
    lines.append("%-11s %-22s %8s %13s" % ("", "cash buffer", "", inr(r["cash_buffer"])))
    lines.append("%-11s %-22s %8s %13s" % ("", "left idle", "", inr(r["idle"])))
    if r["idle"] >= 1:
        lines.append("")
        lines.append("Left idle %s: whole shares do not divide evenly, or every stock is at its cap."
                     % inr(r["idle"]))
    for d in r["dropped"]:
        lines.append("Dropped %s: %s" % (d["ticker"], d["reason"]))
    lines.append("")
    lines.append("Proposed paper orders (nothing has been placed):")
    for o in orders:
        lines.append("  %s %d %s on NSE, %s, %s, %s" % (o["side"], o["qty"], o["symbol"], o["product"],
                                                       o["order_type"], o["validity"]))
    lines.append("")
    lines.append("These are CNC (delivery) portfolio buys with no stop: trader-risk checks them for your blocked "
                 "list, order size, position cap and cash buffer, not the day-trade limits.")
    lines.append("Next: trader-risk checks every order, then trader-broker asks you yes or no for each one.")
    lines.append("Education and tooling, not financial advice.")
    return "\n".join(lines)


# ---------------------------------------------------------------- orders file

def write_orders(path, orders, cfg, source="", now_utc=None):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    doc = {
        "created_by": "trader-budget",
        "created_at": utc_iso(now_utc),
        "status": "proposed",
        "paper": True,
        "note": ("Paper proposals only. Nothing is placed, even on paper, until trader-risk passes each "
                 "order and you say yes to it in the chat. This pack never sends an order to a broker."),
        "source": source,
        "orders": orders,
    }
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


# ---------------------------------------------------------------- main

def run_plan(a, cfg):
    now = parse_now(a.now)
    today = to_ist(now).date().isoformat()
    plan = read_json(a.plan, "plan (run trader-exit first, or use --weights for a split)")
    limit = None
    if a.limit is not None:
        if a.limit == "plan":
            limit = _f((plan or {}).get("entry"))
        else:
            limit = _f(a.limit)
            if limit is None or limit <= 0:
                raise SizeError("--limit wants a price, like --limit 1148.50")
    sym = norm_symbol((plan or {}).get("symbol"))
    notes, price = [], None
    plan_entry = _f((plan or {}).get("entry")) or 0
    if a.price is not None and limit is None:
        price = _f(a.price)
        if price is None or price <= 0:
            raise SizeError("--price wants the latest price, like --price 1151.00")
        if price > plan_entry:
            notes.append("%s last %s (given with --price) is above the plan's entry %s, so the risk is "
                         "bigger: sized at %s." % (sym, _p(price), _p(plan_entry), _p(to_tick(price, sym, cfg))))
    ppath = a.prices or ("trader/prices.json" if os.path.exists("trader/prices.json") else None)
    if ppath and limit is None and a.price is None and sym:
        pdoc = read_json(ppath, "prices")
        p, t, fresh = fresh_price(pdoc, sym, now)
        if p is not None and fresh:
            price = p
            if to_tick(p, sym, cfg) > to_tick(plan_entry or p, sym, cfg):
                notes.append("%s last %s (as of %s IST) is above the plan's entry %s, so the risk "
                             "is bigger: sized at %s." % (sym, _p(p), to_ist(t).strftime("%H:%M"),
                                                          _p(plan_entry), _p(to_tick(p, sym, cfg))))
        elif p is not None:
            notes.append("%s in %s is %s: not used (older than %d minutes). Sized at the plan's entry."
                         % (sym, ppath, ("from " + to_ist(t).strftime("%Y-%m-%d %H:%M") + " IST")
                            if t else "undated", FRESH_MINUTES))
    cash = None
    if a.portfolio and os.path.exists(a.portfolio):
        pf = read_json(a.portfolio, "portfolio")
        cash = _f(pf.get("cash")) if isinstance(pf, dict) else None
    s = size_trade(plan, cfg, a.budget, limit, price, cash, today)
    order = paper_order(s)
    if order and a.write:
        src = "trader/plan.json (%s %s %s)" % (s["symbol"], s["setup"] or "plan", s["date"] or today)
        write_orders(a.write, [order], cfg, src, now)
    if a.json:
        print(json.dumps({"sizing": s, "orders": [order] if order else [], "notes": notes}, indent=2,
                         ensure_ascii=False))
    else:
        print(plan_report(s, order, notes))
        if order and a.write:
            print("Wrote 1 proposed paper order to %s" % a.write)
    return 0 if order else 1


def run_weights(a, cfg):
    source = ""
    if a.weights:
        rows = parse_weights(weights_from_arg(a.weights))
    else:
        data = read_json(a.targets, "weights file")
        rows = parse_weights(data)
        if isinstance(data, dict):
            source = data.get("source", "")
    prices = load_prices(a.prices)
    if not prices and os.path.exists("trader/prices.json") and not a.prices:
        prices = load_prices("trader/prices.json")
    result = size(rows, cfg, a.budget, prices, a.top)
    orders = orders_from(result, source)
    if a.write:
        write_orders(a.write, orders, cfg, source, parse_now(a.now))
    if a.json:
        print(json.dumps({"result": result, "orders": orders}, indent=2, ensure_ascii=False))
    else:
        print(report(result, orders, source))
        if a.write:
            print("Wrote %d proposed paper orders to %s" % (len(orders), a.write))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Size an NSE day trade to your budget and max loss (trader-budget).")
    ap.add_argument("--plan", default="trader/plan.json", help="the trade plan (default trader/plan.json)")
    ap.add_argument("--config", default="trader/config.json", help="rules (default trader/config.json)")
    ap.add_argument("--budget", type=float, help="override the budget in the config (rupees)")
    ap.add_argument("--limit", nargs="?", const="plan", metavar="PRICE",
                    help="a LIMIT order instead of MARKET, at the plan's entry or at PRICE")
    ap.add_argument("--price", help="the latest price (e.g. the cm-market MCP's LTP); used if above the entry")
    ap.add_argument("--prices", help="prices JSON (default trader/prices.json if it exists)")
    ap.add_argument("--portfolio", default="trader/portfolio.json",
                    help="your paper account; its cash caps the size if it exists")
    ap.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-25 09:40\"")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposed order (default trader/orders.json)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of the report")
    g = ap.add_argument_group("weights mode (split a budget across a list, whole shares, CNC)")
    g.add_argument("--weights", help="inline weights: RELIANCE=30,INFY=20")
    g.add_argument("--targets", help="a weights file: {\"weights\": [{\"symbol\", \"weight\"}]}")
    g.add_argument("--top", type=int, help="keep only the N biggest weights")
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a.config)
        if a.weights or a.targets:
            return run_weights(a, cfg)
        if a.top:
            raise SizeError("--top works with --weights or --targets")
        return run_plan(a, cfg)
    except SizeError as e:
        print("size.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
