#!/usr/bin/env python3
"""Rebalancer for trader-rebalance. Standard library only, no network.

Compares what you hold (trader/portfolio.json at trader/prices.json) with
your target weights (trader/targets.json, capped by your rules) and proposes
the NSE delivery (CNC) trades that bring every stock outside the band back
to its target. Whole shares only: NSE cash equities have no fractional shares.

    python3 rebalance.py                      # report only
    python3 rebalance.py --band 5 --write     # write trader/orders.json (paper proposals)
    python3 rebalance.py --sell-untracked     # also sell holdings that are not in the targets
    python3 rebalance.py --json

The rules:
  value         account = cash + every holding at its price
  targets       weights renormalised to 100 over the stock sleeve, which is the
                account minus your cash buffer; no stock over max_position_pct
                of the account (the excess is shared out, like trader-budget)
  drift         current % of the account minus target %, in percentage points
  band          only stocks drifting MORE than the band trade (default 5
                points, or "rebalance_band_pct" in the config); a trade takes
                the stock back to its target, in whole shares
  sells first   sells are listed before buys, so the cash is there
  cash buffer   buys only spend cash above the buffer; if there is not
                enough, every buy is scaled down by the same share
  min / max     trades under min_order_inr are skipped; a trade over
                max_order_inr is cut to the max (run it again after it fills)
  untracked     holdings not in the targets are left alone and listed, unless
                --sell-untracked

Estimated delivery (CNC) charges per order, the same table as trader-budget
and trader-risk; override them under "charges_cnc" in trader/config.json and
check them against your broker: brokerage 0 (many brokers charge none on
delivery; set yours), STT 0.1% of the buy AND the sell, NSE transaction
charge 0.00297% and SEBI fee 0.0001%, stamp duty 0.015% of the buy, GST 18%
on brokerage + transaction + SEBI fee, and a DP charge of about 15.93 rupees
per stock sold (CDSL + broker, GST included).

Every price is in rupees; symbols are plain NSE symbols (RELIANCE, M&M).
Exit code 0 when there are trades to propose, 1 when nothing is outside the band
or on bad input. Education and tooling, not financial advice.
"""

import argparse
import datetime
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_UP

DEFAULTS = {"cash_buffer_pct": 10, "max_position_pct": 25, "max_order_inr": 80000, "min_order_inr": 500,
            "blocked": [], "rebalance_band_pct": 5, "paper": True}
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
EPS = 1e-9
PAISE = Decimal("0.01")


class RebalanceError(Exception):
    pass


def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise RebalanceError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise RebalanceError("%s is not valid JSON: %s" % (path, e))


def D(x):
    return x if isinstance(x, Decimal) else Decimal(str(x))


def norm_symbol(s):
    """" reliance.ns " -> "RELIANCE": plain NSE symbols everywhere."""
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


def parse_targets(doc, blocked=()):
    rows = doc.get("weights", doc) if isinstance(doc, dict) else doc
    out = {}
    if isinstance(rows, dict):
        rows = [{"symbol": k, "weight": v} for k, v in rows.items()]
    blocked = {norm_symbol(b) for b in blocked or []}
    for r in rows or []:
        t = norm_symbol(r.get("symbol") or r.get("ticker"))
        w = float(r.get("weight", r.get("weight_pct", 0)) or 0)
        if t and w > 0 and t not in blocked:
            out[t] = out.get(t, 0.0) + w
    tot = sum(out.values())
    if not tot:
        raise RebalanceError("no target weights (write trader/targets.json, see trader-budget/targets.example.json)")
    return {t: 100.0 * w / tot for t, w in out.items()}


def capped_targets(weights, sleeve, cap):
    """Rupee target per symbol, proportional to weight, none above the cap."""
    alloc, active, money_left = {}, dict(weights), sleeve
    while active:
        wsum = sum(active.values())
        trial = {t: money_left * w / wsum for t, w in active.items()}
        over = [t for t, v in trial.items() if v > cap + EPS]
        if not over:
            alloc.update(trial)
            break
        for t in over:
            alloc[t] = cap
            money_left -= cap
            del active[t]
        if money_left <= EPS:
            for t in active:
                alloc[t] = 0.0
            break
    return alloc


def holdings_of(portfolio):
    out = {}
    for p in (portfolio or {}).get("positions", []):
        t = norm_symbol(p.get("symbol") or p.get("ticker"))
        if not t:
            continue
        n = p.get("shares", p.get("qty"))
        if n is None:
            n = sum(float(l.get("shares", l.get("qty", 0))) for l in p.get("lots", []))
        n = float(n)
        if abs(n - round(n)) > 1e-6:
            raise RebalanceError("%s holds %s shares: NSE holdings are whole shares, fix trader/portfolio.json"
                                 % (t, n))
        out[t] = out.get(t, 0) + int(round(n))
    return out


def plan(portfolio, prices, weights, cfg, band=None, sell_untracked=False):
    """Pure function: the drift table and the proposed trades."""
    c = dict(DEFAULTS)
    c.update(cfg or {})
    band = float(c["rebalance_band_pct"] if band is None else band)
    prices = {norm_symbol(k): float(v) for k, v in (prices or {}).items()}
    cash = float((portfolio or {}).get("cash", 0) or 0)
    held = holdings_of(portfolio)
    need = sorted(set(held) | set(weights), key=lambda t: (-weights.get(t, 0.0), t))
    missing = [t for t in need if not prices.get(t)]
    if missing:
        raise RebalanceError("no price for %s: add to trader/prices.json (trader-alerts: alerts.py quote %s --write, "
                             "or the cm-market MCP's cm_get_stock_quote)" % (", ".join(missing), " ".join(missing)))
    value = {t: held.get(t, 0) * prices[t] for t in need}
    total = cash + sum(value.values())
    if total <= 0:
        raise RebalanceError("the account is empty: nothing to rebalance (trader-budget --weights sizes a first buy)")
    buf = total * float(c["cash_buffer_pct"]) / 100.0
    cap = total * float(c["max_position_pct"]) / 100.0
    target = capped_targets(weights, total - buf, cap)
    min_o = float(c.get("min_order_inr") or 0)
    max_o = float(c.get("max_order_inr") or 0)

    rows, sells, buys, notes = [], [], [], []
    for t in need:
        tracked = t in weights
        tgt = target.get(t, 0.0)
        cur_pct = 100.0 * value[t] / total
        tgt_pct = 100.0 * tgt / total
        drift = cur_pct - tgt_pct
        row = {"symbol": t, "shares": held.get(t, 0), "price": prices[t], "value": round(value[t], 2),
               "current_pct": round(cur_pct, 2), "target_pct": round(tgt_pct, 2),
               "drift": round(drift, 2) if abs(drift) >= 0.005 else 0.0,
               "target_inr": round(tgt, 2), "tracked": tracked, "action": "hold"}
        rows.append(row)
        if not tracked:
            if sell_untracked and held.get(t, 0) > 0:
                sells.append({"symbol": t, "inr": value[t], "qty": held[t], "all": True,
                              "why": "not in your targets; selling the whole position (--sell-untracked)"})
                row["action"] = "sell all"
            else:
                row["action"] = "untracked, left alone"
            continue
        if abs(drift) <= band + EPS:
            continue
        delta = tgt - value[t]
        why = "drifted %+.1f points from its %.1f%% target (band %s)" % (drift, tgt_pct, _n(band))
        if delta < 0:
            sells.append({"symbol": t, "inr": -delta, "qty": None, "all": False, "why": why})
            row["action"] = "sell"
        else:
            buys.append({"symbol": t, "inr": delta, "why": why})
            row["action"] = "buy"

    orders = []
    cash_after = cash
    for s in sells:
        t, p = s["symbol"], prices[s["symbol"]]
        if s["all"]:
            qty = s["qty"]
        else:
            amt = s["inr"]
            if max_o and amt > max_o + EPS:
                notes.append("%s sell cut to your %s max order; run again after it fills" % (t, inr(max_o)))
                amt = max_o
            qty = min(int(math.floor(amt / p + EPS)), held[t])
        if qty < 1 or (qty * p < min_o - EPS and not s["all"]):
            notes.append("%s sell of %s does not reach one whole share or your %s minimum order: skipped"
                         % (t, inr(max(qty, 0) * p), inr(min_o)))
            continue
        ch = side_charges(qty, p, "sell", c, "CNC")
        cash_after += qty * p - float(ch)
        orders.append(_order(t, "SELL", qty, s["why"], round(qty * p, 2), ch))

    spendable = max(cash_after - buf, 0.0)
    want = sum(b["inr"] for b in buys)
    scale = 1.0
    if want > spendable + EPS:
        scale = spendable / want if want else 0.0
        notes.append("buys scaled to %.0f%%: only %s is free above your %s cash buffer"
                     % (100 * scale, inr(spendable), inr(buf)))
    for b in buys:
        t, p = b["symbol"], prices[b["symbol"]]
        amt = b["inr"] * scale
        if max_o and amt > max_o + EPS:
            notes.append("%s buy cut to your %s max order; run again after it fills" % (t, inr(max_o)))
            amt = max_o
        qty = int(math.floor(amt / p + EPS))
        # leave room for the buy's own charges inside the slice
        while qty > 0 and qty * p + float(side_charges(qty, p, "buy", c, "CNC")) > amt + EPS:
            qty -= 1
        if qty < 1 or qty * p < min_o - EPS:
            notes.append("%s buy of %s does not reach one whole share (%s) or your %s minimum order: skipped"
                         % (t, inr(amt), inr(p), inr(min_o)))
            continue
        orders.append(_order(t, "BUY", qty, b["why"], round(qty * p, 2), side_charges(qty, p, "buy", c, "CNC")))

    for o in orders:
        if o["est_charges"] > 0.01 * o["_inr"]:
            notes.append("%s %s: estimated charges %s are %.1f%% of the order (the DP charge is per stock sold); "
                         "a small trade may not be worth it" % (o["side"], o["symbol"], inr(o["est_charges"]),
                                                               100.0 * o["est_charges"] / o["_inr"]))
    spent = sum(o["_inr"] + o["est_charges"] for o in orders if o["side"] == "BUY")
    charges = sum(o["est_charges"] for o in orders)
    return {"account_value": round(total, 2), "cash": round(cash, 2), "cash_buffer": round(buf, 2),
            "cap": round(cap, 2), "band": band, "rows": rows, "orders": orders, "notes": notes,
            "est_charges": round(charges, 2), "cash_after": round(cash_after - spent, 2)}


def _order(sym, side, qty, why, amount, charges):
    """One plain NSE portfolio order, the orders.json shape trader-budget's weights mode writes."""
    return {"symbol": sym, "exchange": "NSE", "side": side, "qty": int(qty), "product": "CNC",
            "order_type": "MARKET", "validity": "DAY", "source": "rebalance", "why": why,
            "est_charges": float(charges), "_inr": amount}


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


def clean(orders):
    return [{k: v for k, v in o.items() if not k.startswith("_")} for o in orders]


def report(res):
    lines = ["Account %s (cash %s, buffer %s, cap %s per stock), band %s points"
             % (inr(res["account_value"]), inr(res["cash"]), inr(res["cash_buffer"]), inr(res["cap"]),
                _n(res["band"])), ""]
    lines.append("%-11s %7s %10s %13s %9s %9s %8s  %s" % ("symbol", "shares", "price", "value", "now %",
                                                         "target %", "drift", "action"))
    for r in res["rows"]:
        lines.append("%-11s %7d %10.2f %13s %8.2f%% %8.2f%% %+8.2f  %s"
                     % (r["symbol"], r["shares"], r["price"], inr(r["value"]),
                        r["current_pct"], r["target_pct"], r["drift"], r["action"]))
    lines.append("")
    if res["orders"]:
        lines.append("Proposed paper orders, sells first (NSE, CNC delivery; nothing has been placed):")
        for o in res["orders"]:
            lines.append("  %s %d %s, %s, %s  (about %s, est. charges %s)"
                         % (o["side"], o["qty"], o["symbol"], o["product"], o["order_type"], inr(o["_inr"]),
                            inr(o["est_charges"])))
        lines.append("Estimated charges in all: about %s (STT 0.1%% each side, DP charge per stock sold; "
                     "check your broker)." % inr(res["est_charges"]))
        lines.append("Cash after, if all of them fill: about %s." % inr(res["cash_after"]))
    else:
        lines.append("Nothing is outside the band. No trades.")
    for n in res["notes"]:
        lines.append("Note: " + n)
    lines.append("")
    if any(o["side"] == "SELL" for o in res["orders"]):
        lines.append("Selling can realize a taxable capital gain (STCG under 12 months, LTCG after): check "
                     "/trader-tax first.")
    lines.append("Next: /trader-risk (check.py) checks every order; then /trader-broker shows each one "
                 "(ticket.py show), records your yes (ticket.py approve) and paper-fills it (ticket.py fill). "
                 "Paper only.")
    lines.append("Education and tooling, not financial advice; consult a SEBI-registered adviser.")
    return "\n".join(lines)


def utc_iso(now_utc=None):
    now_utc = now_utc or datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    return now_utc.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def write_orders(path, orders, source="", prices_as_of=""):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    doc = {"created_by": "trader-rebalance", "created_at": utc_iso(), "status": "proposed", "paper": True,
           "note": ("Paper proposals only, sells first. Nothing is placed, even on paper, until trader-risk "
                    "passes each order and you say yes to it in the chat. This pack never sends an order to "
                    "a broker."),
           "source": source, "prices_as_of": prices_as_of, "orders": clean(orders)}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Bring the NSE portfolio back to its target weights (trader-rebalance).")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--targets", default="trader/targets.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--band", type=float, help="drift band in percentage points (default 5)")
    ap.add_argument("--sell-untracked", action="store_true", help="sell holdings that are not in the targets")
    ap.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                    help="write the proposals (default trader/orders.json)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        cfg = read_json(a.config, "config", required=False) or {}
        portfolio = read_json(a.portfolio, "portfolio (your holdings and cash)")
        pdoc = read_json(a.prices, "prices (trader-alerts: alerts.py quote --holdings --write)")
        prices = {norm_symbol(k): float(v) for k, v in (pdoc.get("prices", pdoc) or {}).items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool)}
        tdoc = read_json(a.targets, "targets")
        weights = parse_targets(tdoc, cfg.get("blocked"))
        res = plan(portfolio, prices, weights, cfg, a.band, a.sell_untracked)
        if a.write and res["orders"]:
            src = tdoc.get("source", "") if isinstance(tdoc, dict) else ""
            write_orders(a.write, res["orders"], src, pdoc.get("as_of", ""))
    except RebalanceError as e:
        print("rebalance.py: %s" % e, file=sys.stderr)
        return 1
    if a.json:
        out = dict(res)
        out["orders"] = clean(res["orders"])
        print(json.dumps(out, indent=2, ensure_ascii=False))
    else:
        print(report(res))
        if a.write and res["orders"]:
            print("Wrote %d proposed paper order(s) to %s." % (len(res["orders"]), a.write))
    return 0 if res["orders"] else 1


if __name__ == "__main__":
    sys.exit(main())
