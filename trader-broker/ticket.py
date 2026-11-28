#!/usr/bin/env python3
"""Paper order tickets and the paper ledger for trader-broker. Standard library only.

PAPER ONLY. This tool never talks to a broker, never calls an exchange and
never sends a real order. It does its work around the one moment that
matters, your yes:

  show      renders each proposed NSE paper order as a plain ticket: symbol,
            qty, MIS or CNC, MARKET or LIMIT, stop-loss, target, flat-by time,
            and the max loss at the stop with the estimated charges. An order
            is READY only if trader-risk passed THIS exact order today
            (matched by fingerprint) and nobody has decided on it yet.
  approve   records your explicit yes for ONE order, with your reply word for
            word, and places it on paper (in the ledger only). It refuses
            "yes to all", "sure", "ok", a yes that names a different stock or
            amount, and any order that is not READY.
  decline   records a no.
  fill      records a paper fill at a price you or Claude supply (the LTP from
            the cm-market MCP's cm_get_stock_quote, or the order's limit),
            in trader/portfolio.json and the ledger. A sell logs the realized
            P&L net of the estimated round-trip charges.
  exit      records the paper exit of an open position at its stop-loss or
            target (both were part of the order you said yes to), or at a
            price you give.
  flatten   builds the SELL ticket that closes a symbol's open position by
            flat_by. It still goes through trader-risk and your yes.
  log       prints today's decisions, fills and realized P&L.

    python3 ticket.py show                    # every order, READY or not
    python3 ticket.py show --index 1 --json   # one ticket as JSON
    python3 ticket.py approve --index 1 --reply "yes"
    python3 ticket.py fill --index 1 --price 1149.00
    python3 ticket.py exit --symbol INFY --at stop
    python3 ticket.py flatten --symbol INFY
    python3 ticket.py fill --symbol INFY --side sell --qty 53 --price 1128.50 --reason flat
    python3 ticket.py log

The ledger is trader/state/broker.json (append only). Dates are IST dates;
--now "2026-11-25 09:40" pins the clock (IST).
Education and tooling, not financial advice.
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import sys
from decimal import Decimal, ROUND_HALF_UP

# the order fields that make the order (same tuple in trader-risk/check.py)
ORDER_FIELDS = ("symbol", "exchange", "side", "qty", "product", "order_type", "price", "trigger_price",
                "stop_loss", "target", "validity", "flat_by")
CHARGES = {
    "brokerage_per_order": 20, "brokerage_pct": 0.03, "stt_sell_pct": 0.025, "exchange_txn_pct": 0.00297,
    "sebi_pct": 0.0001, "stamp_buy_pct": 0.003, "gst_pct": 18,
}
CHARGES_CNC = {                  # delivery (CNC); verify with your broker
    "brokerage_per_order": 0, "brokerage_pct": 0, "stt_buy_pct": 0.1, "stt_sell_pct": 0.1,
    "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "gst_pct": 18,
    "dp_charge_per_sell": 15.93,  # rupees per scrip per sell day, GST included
}
VALIDITY_WORDS = {"DAY": "good for today", "IOC": "immediate or cancel"}
PRODUCT_WORDS = {"MIS": "MIS (intraday)", "CNC": "CNC (delivery)"}
YES_WORDS = ("yes", "y")
BATCH_WORDS = {"all", "every", "everything", "rest", "remaining", "them", "both", "batch", "each"}
DOUBT_WORDS = {"no", "not", "dont", "don't", "wait", "cancel", "stop", "but", "maybe", "later",
               "hold", "unless", "if"}
REASONS = ("stop", "target", "flat", "manual")
IST = datetime.timedelta(hours=5, minutes=30)
PAISE = Decimal("0.01")


class TicketError(Exception):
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
        raise TicketError("--now wants a time like \"2026-11-25 09:40\" (IST) or ...Z (UTC)")
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def ist_iso(now_utc):
    """naive UTC -> "2026-11-25T09:40:00+05:30"."""
    return "%s+05:30" % to_ist(now_utc).replace(microsecond=0).isoformat()


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TicketError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise TicketError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def rec_day(rec):
    """The trading day a record belongs to: its "date", else the day of "at"."""
    return str(rec.get("date") or str(rec.get("at", ""))[:10])


# ---------------------------------------------------------------- money and charges

def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def _f(x):
    if isinstance(x, bool):
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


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


def _p(v):
    return "%.2f" % float(v)


def _q(v):
    """53.0 -> "53"."""
    f = float(v)
    return str(int(f)) if f == int(f) else repr(f)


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


def round_trip_charges(qty, buy_price, sell_price, cfg, product="MIS"):
    """Estimated charges for buying qty at buy_price and selling at sell_price, in rupees, rounded to paise."""
    if D(qty) <= 0:
        return Decimal("0.00")
    c = _charges_block(cfg, product)
    total = _side_cost(qty, buy_price, "buy", c) + _side_cost(qty, sell_price, "sell", c)
    return total.quantize(PAISE, rounding=ROUND_HALF_UP)


# ---------------------------------------------------------------- the order

def fingerprint(order):
    """Same function as trader-risk/check.py: identifies the exact order."""
    core = {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}
    blob = json.dumps(core, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def paper_input(order):
    """The paper order itself, the ORDER_FIELDS only. "why", "plan", "max_loss" and
    "est_charges" are notes on the ticket."""
    return {k: order[k] for k in ORDER_FIELDS if k in order and order[k] is not None}


def side_of(order):
    return str(order.get("side", "")).strip().upper()


def max_loss(order, cfg=None):
    """(rupees lost if the stop fills at the stop, charges included, stop) or (None, stop)."""
    plan = order.get("plan") or {}
    stop = _f(order.get("stop_loss")) or _f(plan.get("stop"))
    if _f(order.get("max_loss")) is not None:
        return round(_f(order["max_loss"]), 2), stop
    q = _f(order.get("qty"))
    if not stop or not q:
        return None, stop
    if str(order.get("order_type", "MARKET")).upper() == "LIMIT" and _f(order.get("price")):
        entry = _f(order["price"])
    else:
        entry = _f(plan.get("entry"))
    if not entry:
        return None, stop
    loss = (D(q) * abs(D(entry) - D(stop))).quantize(PAISE) + round_trip_charges(q, entry, stop, cfg,
                                                                                 order.get("product") or "MIS")
    return float(loss), stop


def plain_parts(order, cfg=None):
    """The ticket in plain words, one part per line."""
    side = side_of(order)
    sym = norm_symbol(order.get("symbol")) or "?"
    typ = str(order.get("order_type", "MARKET")).upper()
    validity = VALIDITY_WORDS.get(str(order.get("validity", "DAY")).upper(), order.get("validity"))
    product = str(order.get("product") or "MIS").upper()
    if typ == "LIMIT" and order.get("price") is not None:
        how = "LIMIT %s" % _p(order["price"])
    elif typ in ("SL", "SL-M"):
        how = "%s trigger %s" % (typ, _p(order.get("trigger_price") or 0))
        if typ == "SL" and order.get("price") is not None:
            how += " limit %s" % _p(order["price"])
    else:
        how = typ
    q = _q(order.get("qty") or 0)
    parts = ["%s %s %s on %s, %s, %s, %s" % (side, q, sym, str(order.get("exchange") or "NSE").upper(),
                                             product, how, validity)]
    if order.get("stop_loss") is not None:
        parts.append("stop-loss %s" % _p(order["stop_loss"]))
    if order.get("target") is not None:
        parts.append("target %s" % _p(order["target"]))
    if order.get("flat_by"):
        parts.append("flat by %s IST" % order["flat_by"])
    loss, stop = max_loss(order, cfg)
    if loss is not None and stop:
        ch = _f(order.get("est_charges"))
        parts.append("max loss about %s if the stop fills at %s%s (it can fill worse in a fast market)"
                     % (inr(loss), _p(stop), (", incl. about %s of charges" % inr(ch)) if ch is not None else ""))
    return parts


def plain(order, cfg=None):
    """BUY 53 INFY on NSE, MIS, MARKET, good for today / stop-loss 1140.90 / target 1165.20 / ..."""
    return " / ".join(plain_parts(order, cfg))


def amount_numbers(order):
    nums = []
    for k in ("qty", "price", "trigger_price", "stop_loss", "target", "max_loss"):
        v = _f(order.get(k))
        if v is not None:
            nums.append(v)
    loss, _ = max_loss(order)
    if loss is not None:
        nums.append(loss)
    return nums


def parse_yes(reply, order, batch_symbols=()):
    """Is this reply an explicit yes for THIS one order? Returns (ok, why)."""
    raw = (reply or "").strip()
    if not raw:
        return False, "the reply is empty"
    if "?" in raw:
        return False, "the reply is a question, not a yes"
    words = re.findall(r"[a-z']+", raw.lower())
    if not words or words[0] not in YES_WORDS:
        return False, "only a reply that starts with \"yes\" counts (not ok, sure, haan, go, do it)"
    if BATCH_WORDS & set(words):
        return False, "a yes covers one order at a time, not a batch"
    if DOUBT_WORDS & set(words[1:]):
        return False, "the reply has a condition or a doubt in it; ask again"
    sym = norm_symbol(order.get("symbol"))
    tokens = set(re.findall(r"[A-Z0-9][A-Z0-9&\-]{0,19}", raw.upper()))
    others = {norm_symbol(s) for s in batch_symbols} - {sym}
    named = tokens & others
    if named:
        return False, "the reply names %s, but this order is for %s" % (", ".join(sorted(named)), sym)
    nums = [float(n.replace(",", "")) for n in re.findall(r"\d[\d,]*(?:\.\d+)?", raw)]
    nums = [n for n in nums if str(_q(n)) not in sym]          # a digit inside a symbol is not an amount
    if nums:
        want = amount_numbers(order)
        if not any(abs(n - w) < 0.005 for n in nums for w in want):
            return False, "the reply says %s, but this order is %s" % (
                ", ".join(_q(n) for n in nums), plain(order))
    return True, "explicit yes for %s" % plain(order)


# ---------------------------------------------------------------- state

def load_state(path):
    return read_json(path, "paper ledger", required=False) or {"orders": []}


def latest(state, fp, today, statuses=None):
    """The latest decision recorded today for this fingerprint, or None."""
    found = None
    for rec in state.get("orders", []):
        if rec.get("fingerprint") == fp and rec_day(rec) == today and rec.get("status") != "filled":
            if statuses is None or rec.get("status") in statuses:
                found = rec
    return found


def filled_for(state, fp, today):
    return [r for r in state.get("orders", [])
            if r.get("fingerprint") == fp and rec_day(r) == today and r.get("status") == "filled"]


def risk_verdict(risk, fp, today):
    if not risk:
        return None, "trader-risk has not checked these orders (run check.py)"
    if risk.get("date") != today:
        return None, "the risk check is from %s, not today; run check.py again" % risk.get("date")
    for r in risk.get("results", []):
        if r.get("fingerprint") == fp:
            return r, None
    return None, "this exact order was not in the last risk check (it changed or is new); run check.py again"


def status_of(order, risk, state, today):
    """(ready, label, risk_result)"""
    fp = fingerprint(order)
    rv, why = risk_verdict(risk, fp, today)
    if rv is None:
        return False, "NOT READY: " + why, None
    if rv.get("verdict") != "PASS":
        return False, "BLOCKED by trader-risk: " + "; ".join(rv.get("reasons", [])), rv
    rec = latest(state, fp, today)
    if rec:
        st = rec.get("status")
        if st == "placed":
            fills = filled_for(state, fp, today)
            if fills:
                return False, "DONE: placed on paper at %s, filled at %s" % (rec.get("at"), _p(fills[-1]["price"])), rv
            return False, "DONE: placed on paper at %s, waiting for its paper fill (ticket.py fill)" % rec.get("at"), rv
        return False, "DONE: %s at %s" % (st, rec.get("at")), rv
    return True, "READY: trader-risk PASS, waiting for your yes", rv


def kind_of(order, rv):
    """entry or exit, as trader-risk saw it (without a check: a buy is an entry)."""
    if rv and rv.get("kind"):
        return rv["kind"]
    return "entry" if side_of(order) == "BUY" else "exit"


# ---------------------------------------------------------------- rendering

def render(order, idx, total, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today)
    lines = ["ORDER %d of %d, PAPER (nothing is sent to any broker)" % (idx, total)]
    for part in plain_parts(order, cfg):
        lines.append("  " + part)
    if order.get("why"):
        lines.append("  why: " + order["why"])
    lines.append("  " + label)
    for w in (rv or {}).get("warnings", []):
        lines.append("  note: " + w)
    lines.append("  The paper order, exactly:")
    for l in json.dumps(paper_input(order), indent=2, ensure_ascii=False).splitlines():
        lines.append("    " + l)
    if order.get("stop_loss") is not None or order.get("target") is not None:
        lines.append("  On paper the stop-loss and the target are watched by trader-alerts; when one is hit,")
        lines.append("  ticket.py exit records it. Whatever is still open at the flat-by time gets flattened.")
    if ready:
        lines.append("  Reply \"yes\" to place this one paper order, or \"no\" to skip it.")
    return "\n".join(lines), ready


def ticket_json(order, idx, cfg, risk, state, today):
    ready, label, rv = status_of(order, risk, state, today)
    loss, stop = max_loss(order, cfg)
    return {"index": idx, "ready": ready, "status": label, "plain": plain(order, cfg),
            "fingerprint": fingerprint(order), "paper": True, "order": paper_input(order),
            "why": order.get("why", ""), "max_loss": loss, "est_charges": _f(order.get("est_charges")),
            "stop": stop}


# ---------------------------------------------------------------- fills -> portfolio and ledger

def apply_fill(portfolio_path, cfg, symbol, side, qty, price, date, product="MIS"):
    """Record a paper fill in trader/portfolio.json: cash and shares, with a cost lot per buy
    (oldest lots are relieved first on a sell). A sell pays the round trip's estimated charges.
    Returns (portfolio, realized) where realized is None for a buy, else
    {"gross_pnl", "charges", "realized_pnl", "avg_buy"}."""
    pf = read_json(portfolio_path, "portfolio", required=False)
    if pf is None:
        budget = cfg.get("budget")
        if not budget:
            raise TicketError("no %s yet and no budget in the config to start the paper account from"
                              % portfolio_path)
        pf = {"cash": float(budget), "positions": []}
    symbol = norm_symbol(symbol)
    side = side.lower()
    q, px = _f(qty), _f(price)
    if q is None or px is None or q <= 0 or px <= 0:
        raise TicketError("a fill needs a positive qty and price")
    if abs(q - round(q)) > 1e-9:
        raise TicketError("NSE fills are whole shares, got %s" % qty)
    q = int(round(q))
    cost = D(q) * D(px)
    pos = None
    for p in pf.setdefault("positions", []):
        if norm_symbol(p.get("symbol") or p.get("ticker")) == symbol:
            pos = p
    realized = None
    if side == "buy":
        if pos is None:
            pos = {"symbol": symbol, "shares": 0, "lots": []}
            pf["positions"].append(pos)
        lots = pos.setdefault("lots", [])
        lots.append({"id": "%s-%d" % (symbol, len(lots) + 1), "date": date, "shares": q, "product": product,
                     "price": float(D(px).quantize(PAISE)), "cost": float(cost.quantize(PAISE))})
        pos["shares"] = int(round(float(pos.get("shares", 0)))) + q
        pf["cash"] = float((D(pf.get("cash", 0)) - cost).quantize(PAISE))
    else:
        held = float(pos.get("shares", 0)) if pos else 0
        if pos is None or held + 1e-9 < q:
            raise TicketError("cannot record selling %d %s: the paper portfolio holds %s"
                              % (q, symbol, _q(held)))
        # lots of the sell's own product first (MIS sells MIS lots, CNC sells CNC lots), oldest first;
        # a lot with no product (an older file) counts as either
        prod = str(product or "MIS").upper()
        by_date = sorted(pos.get("lots", []), key=lambda l: l.get("date", ""))
        same = [l for l in by_date if str(l.get("product") or prod).upper() == prod]
        other = [l for l in by_date if l not in same]
        left, basis, used, borrowed = D(q), Decimal("0"), [], 0
        for lot in same + other:
            if left <= 0:
                break
            take = min(left, D(lot["shares"]))
            if take <= 0:
                continue
            per = D(lot["cost"]) / D(lot["shares"]) if D(lot["shares"]) else Decimal("0")
            basis += per * take
            used.append({"id": lot.get("id"), "date": lot.get("date"), "shares": int(take),
                         "price": float((per).quantize(PAISE, rounding=ROUND_HALF_UP)),
                         "product": str(lot.get("product") or prod).upper()})
            if lot in other:
                borrowed += int(take)
            lot["cost"] = float((D(lot["cost"]) - per * take).quantize(PAISE))
            lot["shares"] = int(D(lot["shares"]) - take)
            left -= take
        pos["lots"] = [l for l in pos.get("lots", []) if float(l["shares"]) > 0]
        pos["shares"] = int(round(held)) - q
        if pos["shares"] <= 0:
            pf["positions"].remove(pos)
        avg_buy = (basis / D(q)) if q else Decimal("0")
        charges = round_trip_charges(q, avg_buy, px, cfg, product)
        gross = (cost - basis).quantize(PAISE, rounding=ROUND_HALF_UP)
        net = gross - charges
        pf["cash"] = float((D(pf.get("cash", 0)) + cost - charges).quantize(PAISE))
        realized = {"avg_buy": float(avg_buy.quantize(PAISE, rounding=ROUND_HALF_UP)), "gross_pnl": float(gross),
                    "charges": float(charges), "realized_pnl": float(net), "lots": used}
        if borrowed:
            realized["warning"] = ("only %d of the %d %s shares sold were in %s lots: %d came from other lots "
                                   "(oldest first)" % (q - borrowed, q, symbol, prod, borrowed))
    write_json(portfolio_path, pf)
    return pf, realized


def log_fill(state_path, now, today, symbol, side, qty, price, realized=None, reason=None, fp=None, index=None,
             kind=None):
    """A paper fill in the ledger, with the realized P&L of a sell."""
    state = load_state(state_path)
    sym = norm_symbol(symbol)
    rec = {"at": ist_iso(now), "date": today, "status": "filled", "symbol": sym, "side": side.upper(),
           "qty": int(round(float(qty))), "price": float(price), "paper": True,
           "plain": "%s %s %s at %s on paper" % (side.upper(), _q(qty), sym, _p(price))}
    if fp:
        rec["fingerprint"] = fp
    if index is not None:
        rec["index"] = index
    if kind:
        rec["kind"] = kind
    if reason:
        rec["reason"] = reason
    if realized:
        rec.update(realized)
    state.setdefault("orders", []).append(rec)
    write_json(state_path, state)
    return rec


def held_qty(portfolio_path, sym):
    pf = read_json(portfolio_path, "portfolio", required=False) or {}
    return sum(_f(p.get("shares", p.get("qty"))) or 0 for p in pf.get("positions", [])
               if norm_symbol(p.get("symbol") or p.get("ticker")) == sym)


# ---------------------------------------------------------------- commands

def _clock(a):
    now = parse_now(getattr(a, "now", None))
    today = getattr(a, "today", None) or to_ist(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", today):
        raise TicketError("--today wants a date like 2026-11-25")
    return now, today


def _load(a):
    doc = read_json(a.orders, "orders file (run trader-budget, or ticket.py flatten, first)")
    orders = doc.get("orders", doc) if isinstance(doc, dict) else doc
    if not isinstance(orders, list) or not orders:
        raise TicketError("no orders in %s" % a.orders)
    cfg = read_json(a.config, "config", required=False) or {}
    risk = read_json(a.risk, "risk check", required=False)
    state = load_state(a.state)
    now, today = _clock(a)
    return orders, cfg, risk, state, today, now


def _pick(orders, index):
    if index is None:
        raise TicketError("say which order: --index N")
    if not 1 <= index <= len(orders):
        raise TicketError("there is no order %d (there are %d)" % (index, len(orders)))
    return orders[index - 1]


def cmd_show(a):
    orders, cfg, risk, state, today, now = _load(a)
    picks = [(a.index, _pick(orders, a.index))] if a.index else list(enumerate(orders, 1))
    if a.json:
        out = [ticket_json(o, i, cfg, risk, state, today) for i, o in picks]
        print(json.dumps(out[0] if a.index else out, indent=2, ensure_ascii=False))
        return 0 if any(t["ready"] for t in out) else 1
    blocks, any_ready = [], False
    for i, o in picks:
        text, ready = render(o, i, len(orders), cfg, risk, state, today)
        blocks.append(text)
        any_ready = any_ready or ready
    print("\n\n".join(blocks))
    print("\nOne order at a time: a yes covers one ticket, never the batch. Paper only. Education and "
          "tooling, not financial advice.")
    return 0 if any_ready else 1


def cmd_approve(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    ready, label, rv = status_of(order, risk, state, today)
    if not ready:
        raise TicketError("order %d is not ready: %s" % (a.index, label))
    ok, why = parse_yes(a.reply, order, [o.get("symbol", "") for o in orders])
    if not ok:
        print("Not recorded: %s. Ask the user again with the ticket for order %d." % (why, a.index))
        return 1
    loss, stop = max_loss(order, cfg)
    rec = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": norm_symbol(order.get("symbol")), "side": side_of(order),
           "qty": int(round(_f(order.get("qty")) or 0)), "product": str(order.get("product") or "MIS").upper(),
           "order_type": str(order.get("order_type", "MARKET")).upper(), "price": _f(order.get("price")),
           "kind": kind_of(order, rv), "day_trade": bool((rv or {}).get("day_trade", True)),
           "source": order.get("source"), "max_loss": loss, "est_charges": _f(order.get("est_charges")),
           "stop": stop, "target": _f(order.get("target")), "flat_by": order.get("flat_by"),
           "plain": plain(order, cfg), "status": "placed", "reply": a.reply, "paper": True}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded your yes for order %d, word for word: \"%s\"." % (a.index, a.reply))
    print("Placed on paper: %s. Nothing was sent to any broker." % plain(order, cfg))
    if rec["order_type"] == "LIMIT" and rec["price"]:
        print("When the price reaches the limit, record the paper fill: ticket.py fill --index %d "
              "(at the limit %s, or --price P if it filled better)" % (a.index, _p(rec["price"])))
    else:
        print("Record the paper fill at the price now (the cm-market MCP's cm_get_stock_quote LTP): "
              "ticket.py fill --index %d --price P" % a.index)
    return 0


def cmd_decline(a):
    orders, cfg, risk, state, today, now = _load(a)
    order = _pick(orders, a.index)
    rec = {"at": ist_iso(now), "date": today, "index": a.index, "fingerprint": fingerprint(order),
           "symbol": norm_symbol(order.get("symbol")), "side": side_of(order),
           "plain": plain(order, cfg), "status": "declined", "reply": a.reply or "no", "paper": True}
    state.setdefault("orders", []).append(rec)
    write_json(a.state, state)
    print("Recorded: you said no to order %d (%s). Nothing was placed." % (a.index, plain(order, cfg)))
    return 0


def _print_fill(rec, pf, portfolio):
    print("Recorded the paper fill: %s %d %s at %s on %s%s." % (
        rec["side"], rec["qty"], rec["symbol"], _p(rec["price"]), rec["date"],
        (" (%s)" % rec["reason"]) if rec.get("reason") else ""))
    if rec.get("realized_pnl") is not None:
        print("Realized P&L: %s gross (bought at %s on average), minus about %s of estimated charges = %s net."
              % (inr(rec["gross_pnl"]), _p(rec["avg_buy"]), inr(rec["charges"]), inr(rec["realized_pnl"])))
    if rec.get("lots"):
        print("Lots sold: %s." % ", ".join("%s %d at %s (%s, %s)" % (l["id"], l["shares"], _p(l["price"]),
                                                                    l["product"], l["date"]) for l in rec["lots"]))
    if rec.get("warning"):
        print("WARNING: " + rec["warning"])
    print("Paper cash now %s in %s." % (inr(pf["cash"]), portfolio))


def cmd_fill(a):
    if a.index is not None:
        orders, cfg, risk, state, today, now = _load(a)
        order = _pick(orders, a.index)
        fp = fingerprint(order)
        rec = latest(state, fp, today, ("placed",))
        if not rec:
            raise TicketError("order %d has no yes recorded today; a paper fill can only follow your yes"
                              % a.index)
        if filled_for(state, fp, today):
            raise TicketError("order %d is already filled on paper" % a.index)
        side, qty = rec["side"].lower(), rec["qty"]
        price = _f(a.price) if a.price is not None else None
        limit = _f(order.get("price")) if str(order.get("order_type", "")).upper() == "LIMIT" else None
        if price is None:
            if limit is None:
                raise TicketError("a MARKET order fills at the price now: pass --price P (the LTP from the "
                                  "cm-market MCP's cm_get_stock_quote)")
            price = limit
        if limit is not None and ((side == "buy" and price > limit + 0.005) or
                                  (side == "sell" and price < limit - 0.005)):
            raise TicketError("a %s LIMIT %s cannot fill at %s" % (side.upper(), _p(limit), _p(price)))
        pf, realized = apply_fill(a.portfolio, cfg, rec["symbol"], side, qty, price, today,
                                  rec.get("product") or "MIS")
        out = log_fill(a.state, now, today, rec["symbol"], side, qty, price, realized,
                       a.reason or (None if side == "buy" else "flat"), fp, a.index, rec.get("kind"))
        _print_fill(out, pf, a.portfolio)
        if side == "buy" and rec.get("stop"):
            print("Now watch it: stop-loss %s, target %s, flat by %s IST (trader-alerts: alerts.py add "
                  "--from-plan). When one is hit: ticket.py exit --symbol %s --at stop|target."
                  % (_p(rec["stop"]), _p(rec["target"]) if rec.get("target") else "none",
                     rec.get("flat_by") or cfg.get("flat_by") or "15:10", rec["symbol"]))
        return 0
    if not (a.symbol and a.side and a.qty and a.price):
        raise TicketError("say which fill: --index N, or --symbol, --side, --qty and --price")
    cfg = read_json(a.config, "config", required=False) or {}
    now = parse_now(a.now)
    date = a.date or to_ist(now).date().isoformat()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", date):
        raise TicketError("--date wants a date like 2026-11-25")
    pf, realized = apply_fill(a.portfolio, cfg, a.symbol, a.side, a.qty, a.price, date,
                              (a.product or cfg.get("product") or "MIS").upper())
    out = log_fill(a.state, now, date, a.symbol, a.side, a.qty, a.price, realized, a.reason)
    _print_fill(out, pf, a.portfolio)
    return 0


def _open_entry(state, sym):
    """The latest paper entry placed for this symbol (its stop, target and kind)."""
    found = None
    for r in state.get("orders", []):
        if r.get("status") == "placed" and norm_symbol(r.get("symbol")) == sym and r.get("kind", "entry") == "entry":
            found = r
    return found


def cmd_exit(a):
    cfg = read_json(a.config, "config", required=False) or {}
    sym = norm_symbol(a.symbol)
    now, today = _clock(a)
    state = load_state(a.state)
    held = held_qty(a.portfolio, sym)
    if held <= 0:
        raise TicketError("nothing to exit: no %s shares in %s" % (sym, a.portfolio))
    qty = _f(a.qty) if a.qty is not None else held
    if qty is None or qty <= 0 or qty > held + 1e-9:
        raise TicketError("--qty must be between 1 and the %s shares held" % _q(held))
    entry = _open_entry(state, sym)
    if a.at in ("stop", "target"):
        level = (entry or {}).get(a.at)
        if not level:
            raise TicketError("no %s on record for %s: pass --price P (where it really filled)" % (a.at, sym))
        price = _f(a.price) if a.price is not None else _f(level)
        reason = a.at
    else:
        if a.price is None:
            raise TicketError("say where it filled: --at stop, --at target, or --price P")
        price, reason = _f(a.price), "manual"
    if price is None or price <= 0:
        raise TicketError("--price wants a positive price")
    pf, realized = apply_fill(a.portfolio, cfg, sym, "sell", qty, price, today,
                              (entry or {}).get("product") or cfg.get("product") or "MIS")
    out = log_fill(a.state, now, today, sym, "sell", qty, price, realized, reason, kind="exit")
    _print_fill(out, pf, a.portfolio)
    if reason == "stop":
        print("A stop on paper fills at the stop; a real one can fill worse in a fast market.")
    return 0


def cmd_flatten(a):
    cfg = read_json(a.config, "config", required=False) or {}
    sym = norm_symbol(a.symbol)
    now, today = _clock(a)
    source = "you (--qty)"
    if a.qty is not None:
        qty = _f(a.qty)
        if qty is None or qty <= 0 or abs(qty - round(qty)) > 1e-9:
            raise TicketError("--qty wants the whole number of shares held, like --qty 53")
    else:
        qty = held_qty(a.portfolio, sym)
        source = a.portfolio
        if qty <= 1e-9:
            raise TicketError("nothing to flatten: no %s shares in %s. Pass --qty if you do hold some"
                              % (sym, a.portfolio))
    plan = read_json(a.plan, "plan", required=False) or {}
    flat_by = (plan.get("flat_by") if norm_symbol(plan.get("symbol")) == sym else None) \
        or cfg.get("flat_by") or "15:10"
    order = {"symbol": sym, "exchange": "NSE", "side": "SELL", "qty": int(round(qty)),
             "product": str(cfg.get("product") or "MIS").upper(), "order_type": "MARKET", "validity": "DAY",
             "flat_by": flat_by, "source": "broker-flatten",
             "why": "flat by %s IST: closes the %s day trade before the broker's MIS auto square-off and the "
                    "15:30 close (qty from %s)" % (flat_by, sym, source)}
    old = read_json(a.orders, "orders", required=False)
    replaced = len(old.get("orders", [])) if isinstance(old, dict) else 0
    doc = {"created_by": "trader-broker", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "proposed",
           "paper": True,
           "note": "Flatten ticket, paper only. Nothing is placed until trader-risk passes it and you say yes in "
                   "the chat.",
           "source": "ticket.py flatten %s on %s" % (sym, today), "orders": [order]}
    write_json(a.orders, doc)
    print("Flatten %s: %s." % (sym, plain(order, cfg)))
    print("Wrote it to %s%s." % (a.orders, (" (it replaced %d earlier proposal%s)"
                                             % (replaced, "" if replaced == 1 else "s")) if replaced else ""))
    print("Next:")
    print("  1. trader-risk: check.py. A sell that only closes what you hold is never blocked by the daily")
    print("     limits or the entry window.")
    print("  2. ticket.py show, then the user's yes for this one order (ticket.py approve).")
    print("  3. ticket.py fill --index 1 --price P at the price then (the cm-market MCP's cm_get_stock_quote LTP).")
    return 0


def cmd_log(a):
    state = load_state(a.state)
    now, today = _clock(a)
    rows = [r for r in state.get("orders", []) if a.all or rec_day(r) == today]
    if not rows:
        print("No paper decisions or fills recorded%s." % ("" if a.all else " today"))
        return 1
    for r in rows:
        reply = (' reply "%s"' % r["reply"]) if r.get("reply") and r["status"] in ("placed", "declined") else ""
        loss = (" max loss %s" % inr(r["max_loss"])) if r.get("max_loss") is not None and r["status"] == "placed" else ""
        pnl = ""
        if r.get("realized_pnl") is not None:
            pnl = " P&L %s net (%s gross, %s charges)" % (inr(r["realized_pnl"]), inr(r["gross_pnl"]),
                                                         inr(r["charges"]))
        idx = ("#%s" % r["index"]) if r.get("index") is not None else "  "
        print("%s  %s %-9s %s%s%s%s" % (r.get("at"), idx, r.get("status"), r.get("plain"), reply, loss, pnl))
    placed = [r for r in rows if r.get("status") == "placed"]
    at_risk = sum(_f(r.get("max_loss")) or 0 for r in placed if r.get("kind", "entry") == "entry")
    realized = sum(_f(r.get("realized_pnl")) or 0 for r in rows if r.get("status") == "filled")
    print("%d placed on paper%s, %s max loss at the stops, realized %s net of estimated charges."
          % (len(placed), "" if a.all else " today", inr(at_risk), inr(realized)))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Paper order tickets, your yes and the paper ledger (trader-broker). "
                                             "Never sends an order to a broker.")
    sub = ap.add_subparsers(dest="cmd")

    def clock(p):
        p.add_argument("--now", help="pretend it is this IST time, e.g. \"2026-11-25 09:40\"")
        p.add_argument("--today", help="YYYY-MM-DD (default: today in IST)")

    def common(p):
        p.add_argument("--orders", default="trader/orders.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--risk", default="trader/state/risk.json")
        p.add_argument("--state", default="trader/state/broker.json")
        clock(p)

    p = sub.add_parser("show", help="render the tickets")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("approve", help="record the user's explicit yes for one order and place it on paper")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply", required=True, help="the user's reply, word for word")
    p = sub.add_parser("decline", help="record a no")
    common(p)
    p.add_argument("--index", type=int, required=True)
    p.add_argument("--reply")
    p = sub.add_parser("fill", help="record a paper fill (--index N, or --symbol/--side/--qty/--price)")
    common(p)
    p.add_argument("--index", type=int)
    p.add_argument("--symbol")
    p.add_argument("--side", choices=["buy", "sell"])
    p.add_argument("--qty")
    p.add_argument("--price", help="the fill price: the LTP now, or the order's limit (the default for LIMIT)")
    p.add_argument("--reason", choices=REASONS, help="why a sell happened (stop, target, flat, manual)")
    p.add_argument("--product", choices=["MIS", "CNC", "mis", "cnc"],
                   help="MIS or CNC for the charges (default: the config's product)")
    p.add_argument("--date", help="YYYY-MM-DD (default: today in IST)")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p = sub.add_parser("exit", help="record the paper exit of an open position at its stop, target or a price")
    p.add_argument("--symbol", required=True)
    p.add_argument("--at", choices=["stop", "target"])
    p.add_argument("--price", help="where it filled (default: the stop or the target)")
    p.add_argument("--qty", help="shares to sell (default: all held)")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--state", default="trader/state/broker.json")
    clock(p)
    p = sub.add_parser("flatten", help="a SELL ticket that closes a symbol's position by flat_by")
    p.add_argument("--symbol", required=True)
    p.add_argument("--qty", help="shares held (default: trader/portfolio.json)")
    p.add_argument("--orders", default="trader/orders.json", help="where the ticket is written")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--config", default="trader/config.json")
    clock(p)
    p = sub.add_parser("log", help="today's decisions, fills and realized P&L")
    p.add_argument("--state", default="trader/state/broker.json")
    clock(p)
    p.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"show": cmd_show, "approve": cmd_approve, "decline": cmd_decline, "fill": cmd_fill,
                "exit": cmd_exit, "flatten": cmd_flatten, "log": cmd_log}[a.cmd](a)
    except TicketError as e:
        print("ticket.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
