#!/usr/bin/env python3
"""Cost-basis lots and Indian capital gains arithmetic for trader-tax. Standard library only, no network.

Not tax advice: it does arithmetic on the lots you give it. A Chartered Accountant (CA)
decides what applies to you.

    python3 lots.py report                              # unrealized gain/loss per stock
    python3 lots.py report --lots                       # every lot, STCG or LTCG, long term from
    python3 lots.py sell RELIANCE 10 --price 1382.6     # what selling 10 would realize (FIFO) and the tax
    python3 lots.py sell RELIANCE 10 --price 1382.6 --record   # it filled: update lots + log the sale
    python3 lots.py sell RELIANCE 10 --price 1382.6 --log      # log the sale only (trader-broker updates lots)
    python3 lots.py harvest                             # losses by lot, LTCG headroom, gains to harvest
    python3 lots.py harvest --write                     # SELL proposals to trader/orders.json
    python3 lots.py fy                                  # this financial year: set-off, exemption, tax
    python3 lots.py fy --fy 2025                        # FY 2025-26

Lots live in trader/portfolio.json (trader-broker's paper fills use the same shape):

    {"cash": 99506.4, "positions": [{"symbol": "INFY", "shares": 53, "lots": [
        {"id": "INFY-1", "date": "2026-11-25", "shares": 53, "price": 1149.0, "cost": 60897.0}]}]}

"cost" is the lot's total cost in rupees (qty x price if it is missing). Optional per lot:
"charges" (brokerage, stamp duty, exchange and SEBI fees, GST, DP charge: added to the cost of
acquisition; STT is NOT deductible from capital gains, so never put STT here) and "fmv_2018"
(per share, the highest price quoted on NSE on 31 Jan 2018, for lots bought before 1 Feb 2018).
Lots with "product": "MIS" are intraday, not delivery holdings, and are left out.

The rules it applies (listed equity shares on NSE, STT paid on buy and sell, resident individual).
Verified 2026-11-28 against incometaxindia.gov.in "Sale of Shares" and the text of section 198 of the
Income-tax Act, 2025 on incometaxindia.gov.in; section renumbering per CBDT/Mint (24 Oct 2026):
  term          long term (LTCG) if held MORE than 12 months, else short term (STCG)
  STCG          s.111A (1961 Act) = s.196 (Income-tax Act, 2025, from 1 Apr 2026):
                15% on sales before 23 Jul 2024, 20% on or after
  LTCG          s.112A (1961 Act) = s.198 (2025 Act): 10% above Rs 1,00,000 a year before
                23 Jul 2024, 12.5% above Rs 1,25,000 a year on or after (FY 2024-25 onwards the
                exemption is Rs 1,25,000 for the whole year)
  grandfather   bought before 1 Feb 2018: cost = higher of actual cost and the lower of the
                31 Jan 2018 FMV and the sale price (s.55(2)(ac) of the 1961 Act)
  set-off       STCL against STCG, then LTCG; LTCL against LTCG only; carry forward 8 years if the
                return is filed on time (s.74 = s.111 of the 2025 Act)
  lot method    FIFO: demat sales are matched first in, first out (CBDT Circular 768, 24 Jun 1998)
  intraday      speculative business income at your slab, not capital gains: losses only against
                speculative income, carried 4 years (s.73 = s.113 of the 2025 Act)
  cess          4% health and education cess on the tax, plus a surcharge that depends on your
                income (capped at 15% on these gains): both configurable, base rate shown
There is no wash-sale rule in India.
"""

import argparse
import datetime
import json
import math
import os
import sys
from decimal import Decimal, ROUND_HALF_UP

EPS = 1e-9
RATE_SWITCH = datetime.date(2024, 7, 23)        # Finance (No. 2) Act, 2024
GRANDFATHER_BEFORE = datetime.date(2018, 2, 1)  # Finance Act, 2018
STCG_OLD, STCG_NEW = 0.15, 0.20
LTCG_OLD, LTCG_NEW = 0.10, 0.125
TAX_DEFAULTS = {"cess_pct": 4.0, "surcharge_pct": 0.0, "slab_pct": None,
                "brought_forward": {"stcl": 0.0, "ltcl": 0.0, "speculative": 0.0}}


# Estimated NSE delivery (CNC) charges, the same table and formula as trader-budget, trader-risk and
# trader-broker (copied, not imported). trader/config.json "charges_cnc" overrides. Read 2026-11:
# verify with your broker's contract note.
CHARGES_CNC = {"brokerage_per_order": 0, "brokerage_pct": 0, "stt_buy_pct": 0.1, "stt_sell_pct": 0.1,
               "exchange_txn_pct": 0.00297, "sebi_pct": 0.0001, "stamp_buy_pct": 0.015, "gst_pct": 18,
               "dp_charge_per_sell": 15.93}
PAISE = Decimal("0.01")


def D(x):
    return Decimal(str(x))


def _charges_block(cfg, product="CNC"):
    c = dict(CHARGES_CNC)
    c.update((cfg or {}).get("charges_cnc") or {})
    return c


def _side_cost(qty, price, side, c, stt=True):
    """One side's estimated charges, unrounded (Decimal). stt=False leaves STT out."""
    q = D(qty)
    if q <= 0:
        return Decimal("0")
    turnover = q * D(price)
    pct = Decimal("0.01")
    sell = str(side).lower() == "sell"
    brokerage = min(D(c.get("brokerage_per_order", 0)), turnover * D(c.get("brokerage_pct", 0)) * pct)
    tax = turnover * D(c.get("stt_sell_pct" if sell else "stt_buy_pct", 0)) * pct if stt else Decimal("0")
    exchange = turnover * D(c.get("exchange_txn_pct", 0)) * pct
    sebi = turnover * D(c.get("sebi_pct", 0)) * pct
    stamp = Decimal("0") if sell else turnover * D(c.get("stamp_buy_pct", 0)) * pct
    gst = (brokerage + exchange + sebi) * D(c.get("gst_pct", 0)) * pct
    dp = D(c.get("dp_charge_per_sell", 0)) if sell else Decimal("0")
    return brokerage + tax + exchange + sebi + stamp + gst + dp


def side_charges(qty, price, side, cfg, product="CNC"):
    """Estimated delivery charges for one side (\"buy\" or \"sell\"), in rupees, rounded to paise."""
    return _side_cost(qty, price, side, _charges_block(cfg, product)).quantize(PAISE, rounding=ROUND_HALF_UP)


def sale_expenses(qty, price, cfg):
    """Deductible selling expenses of a delivery sale: the sell side's charges WITHOUT STT (STT is not
    deductible from capital gains). Rupees, rounded to paise."""
    return float(_side_cost(qty, price, "sell", _charges_block(cfg), stt=False)
                 .quantize(PAISE, rounding=ROUND_HALF_UP))


class TaxError(Exception):
    pass


def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise TaxError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except ValueError as e:
        raise TaxError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        raise TaxError("not a date (YYYY-MM-DD): %r" % s)


def inr(x):
    """Rupees with Indian digit grouping: 123456.5 -> "₹1,23,456.50", 5000 -> "₹5,000"."""
    v = round(float(x), 2)
    neg = v < -0.004
    v = abs(v)
    whole = int(v)
    paise = int(round((v - whole) * 100))
    if paise == 100:
        whole, paise = whole + 1, 0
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
    return "%s₹%s%s" % ("-" if neg else "", s, ".%02d" % paise if paise else "")


def fmt_qty(x):
    s = ("%.6f" % float(x)).rstrip("0").rstrip(".")
    return s or "0"


def norm_symbol(s):
    s = str(s or "").strip().upper()
    return s[:-3] if s.endswith(".NS") else s


def fy_of(d):
    """Indian financial year (April to March) by its starting year: 2026-11-27 -> 2026 (FY 2026-27)."""
    return d.year if d.month >= 4 else d.year - 1


def fy_label(y):
    return "FY %d-%02d" % (y, (y + 1) % 100)


def fy_bounds(y):
    return datetime.date(y, 4, 1), datetime.date(y + 1, 3, 31)


def ltcg_exemption(y):
    """Annual LTCG exemption for FY starting in year y (s.112A / s.198)."""
    if y >= 2024:
        return 125000.0
    if y >= 2018:
        return 100000.0
    return 0.0


def stcg_rate(sold):
    return STCG_NEW if sold >= RATE_SWITCH else STCG_OLD


def ltcg_rate(sold):
    return LTCG_NEW if sold >= RATE_SWITCH else LTCG_OLD


def tax_cfg(cfg):
    t = dict(TAX_DEFAULTS)
    t.update((cfg or {}).get("tax") or {})
    bf = dict(TAX_DEFAULTS["brought_forward"])
    bf.update(t.get("brought_forward") or {})
    t["brought_forward"] = {k: float(v or 0) for k, v in bf.items()}
    return t


# ---------------------------------------------------------------- lots

def lots_of(portfolio):
    """{symbol: [lot, ...]} delivery lots with id, date, shares, cost, per_share, fmv_2018; oldest first."""
    out = {}
    for p in (portfolio or {}).get("positions", []):
        t = norm_symbol(p.get("symbol") or p.get("ticker"))
        if not t:
            continue
        lots = []
        for i, l in enumerate(p.get("lots", []), 1):
            if str(l.get("product", "CNC")).upper() == "MIS":
                continue
            sh = float(l.get("shares", l.get("qty", 0)) or 0)
            if sh <= EPS:
                continue
            if l.get("cost") is not None:
                cost = float(l["cost"])
            elif l.get("price") is not None:
                cost = float(l["price"]) * sh
            else:
                raise TaxError("%s lot %s has no cost or price" % (t, l.get("id") or i))
            cost += float(l.get("charges", 0) or 0)
            fmv = l.get("fmv_2018")
            lots.append({"id": l.get("id") or "%s-%d" % (t, i), "date": day(l.get("date")), "shares": sh,
                         "cost": cost, "per_share": cost / sh,
                         "fmv_2018": float(fmv) if fmv is not None else None})
        held = float(p.get("shares", p.get("qty", 0)) or 0)
        if not lots and held > 0 and not any(str(l.get("product", "")).upper() == "MIS" for l in p.get("lots", [])):
            raise TaxError("%s has shares but no lots; add its lots (date, shares, cost) to "
                           "trader/portfolio.json from your broker's tradebook" % t)
        lots.sort(key=lambda l: (l["date"], l["id"]))
        if lots:
            out[t] = lots
    return out


def anniversary(d):
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def term(acquired, sold):
    """long if held MORE than 12 months (sold after the first anniversary)."""
    return "long" if sold > anniversary(acquired) else "short"


def long_term_from(acquired):
    return anniversary(acquired) + datetime.timedelta(days=1)


def cost_per_share(lot, sale_price):
    """(cost per share, grandfathered?) with the 31 Jan 2018 rule for lots bought before 1 Feb 2018."""
    actual = lot["per_share"]
    if lot["date"] < GRANDFATHER_BEFORE and lot.get("fmv_2018") is not None:
        g = max(actual, min(lot["fmv_2018"], sale_price))
        return g, g > actual + EPS
    return actual, False


def unrealized(portfolio, prices, today):
    rows, totals, missing = [], [], []
    for t, lots in sorted(lots_of(portfolio).items()):
        p = prices.get(t)
        if not p:
            missing.append(t)
            continue
        tot = {"symbol": t, "shares": 0.0, "cost": 0.0, "value": 0.0, "short": 0.0, "long": 0.0}
        for l in lots:
            per, gf = cost_per_share(l, p)
            basis = per * l["shares"]
            value = l["shares"] * p
            g = value - basis
            tm = term(l["date"], today)
            rows.append({"symbol": t, "id": l["id"], "date": l["date"].isoformat(), "shares": l["shares"],
                         "cost": round(basis, 2), "price": p, "value": round(value, 2), "gain": round(g, 2),
                         "term": tm, "grandfathered": gf, "long_term_on": long_term_from(l["date"]).isoformat(),
                         "pre_2018_no_fmv": l["date"] < GRANDFATHER_BEFORE and l.get("fmv_2018") is None})
            tot["shares"] += l["shares"]
            tot["cost"] += basis
            tot["value"] += value
            tot[tm] += g
        tot["gain"] = round(tot["value"] - tot["cost"], 2)
        tot["pct"] = round(100.0 * tot["gain"] / tot["cost"], 2) if tot["cost"] else 0.0
        if abs(tot["pct"]) < 0.005:
            tot["pct"] = 0.0
        for k in ("cost", "value", "short", "long"):
            tot[k] = round(tot[k], 2)
        totals.append(tot)
    return rows, totals, missing


def pick_lots(lots, shares, method="fifo", ids=None):
    """[(lot, shares_taken)] for selling `shares`: FIFO, or named lots (a what-if: demat sells FIFO)."""
    held = sum(l["shares"] for l in lots)
    if shares <= EPS:
        raise TaxError("sell a positive number of shares")
    if shares > held + EPS:
        raise TaxError("selling %s shares but only %s are held" % (fmt_qty(shares), fmt_qty(held)))
    if method == "fifo":
        order = list(lots)
    elif method == "specific":
        if not ids:
            raise TaxError("--method specific needs --lots ID,ID")
        by_id = {l["id"]: l for l in lots}
        unknown = [i for i in ids if i not in by_id]
        if unknown:
            raise TaxError("no such lot: %s (lots: %s)" % (", ".join(unknown), ", ".join(by_id)))
        order = [by_id[i] for i in ids]
        if shares > sum(l["shares"] for l in order) + EPS:
            raise TaxError("the named lots hold fewer than %s shares" % fmt_qty(shares))
    else:
        raise TaxError("unknown method %r (fifo, specific)" % method)
    out, left = [], shares
    for l in order:
        if left <= EPS:
            break
        take = min(left, l["shares"])
        out.append((l, take))
        left -= take
    return out


def simulate_sale(lots, shares, price, sold, method="fifo", ids=None, charges=0.0):
    """What a sale realizes, lot by lot. charges: sale expenses other than STT (cut from proceeds pro rata)."""
    picked = pick_lots(lots, shares, method, ids)
    total = sum(take for _, take in picked)
    used, res = [], {"proceeds": 0.0, "basis": 0.0, "short": 0.0, "long": 0.0, "charges": round(charges, 2)}
    for l, take in picked:
        per, gf = cost_per_share(l, price)
        basis = per * take
        proceeds = price * take - (charges * take / total if total else 0.0)
        tm = term(l["date"], sold)
        used.append({"id": l["id"], "acquired": l["date"].isoformat(), "shares": round(take, 6),
                     "basis": round(basis, 2), "proceeds": round(proceeds, 2),
                     "gain": round(proceeds - basis, 2), "term": tm, "grandfathered": gf,
                     "long_term_on": long_term_from(l["date"]).isoformat()})
        res["proceeds"] += proceeds
        res["basis"] += basis
        res[tm] += proceeds - basis
    res = {k: round(v, 2) for k, v in res.items()}
    res["gain"] = round(res["proceeds"] - res["basis"], 2)
    res["lots"] = used
    res["date"] = sold.isoformat()
    return res


# ---------------------------------------------------------------- financial year

def _take(pool, buckets):
    """Use the loss pool against buckets [[rate, amount], ...] highest rate first. Returns the pool left."""
    for b in sorted(buckets, key=lambda b: -b[0]):
        use = min(pool, b[1])
        b[1] -= use
        pool -= use
    return pool


def fy_tax(sales, y, cfg=None):
    """Set-off, exemption and estimated tax for the sales (realized records) of FY y.

    Each sale: {"date", "short", "long"} or {"date", "lots": [{"term", "gain"}]}. Only sales dated
    inside the FY count. Losses are used where they save the most (highest rate first)."""
    t = tax_cfg(cfg)
    lo, hi = fy_bounds(y)
    st, lt = {}, {}
    st_loss = lt_loss = 0.0
    n = 0
    for s in sales or []:
        d = day(s.get("date"))
        if not lo <= d <= hi:
            continue
        n += 1
        parts = []
        if s.get("lots"):
            for u in s["lots"]:
                parts.append((u.get("term"), float(u.get("gain", 0))))
        else:
            parts = [("short", float(s.get("short", 0) or 0)), ("long", float(s.get("long", 0) or 0))]
        for tm, g in parts:
            if tm == "short":
                if g >= 0:
                    st[stcg_rate(d)] = st.get(stcg_rate(d), 0.0) + g
                else:
                    st_loss -= g
            else:
                if g >= 0:
                    lt[ltcg_rate(d)] = lt.get(ltcg_rate(d), 0.0) + g
                else:
                    lt_loss -= g
    stcg_gross, ltcg_gross = sum(st.values()), sum(lt.values())
    stb = [[r, v] for r, v in st.items()]
    ltb = [[r, v] for r, v in lt.items()]
    bf = t["brought_forward"]
    lt_pool = _take(lt_loss + bf["ltcl"], ltb)          # LTCL only against LTCG
    st_pool = _take(st_loss + bf["stcl"], stb)          # STCL against STCG first
    st_pool = _take(st_pool, ltb)                       # then against LTCG
    ltcg_net = sum(v for _, v in ltb)
    exemption = ltcg_exemption(y)
    exempt_used = min(exemption, ltcg_net)
    left = exempt_used
    for b in sorted(ltb, key=lambda b: -b[0]):          # the exemption goes where the rate is highest
        use = min(left, b[1])
        b[1] -= use
        left -= use
    base = sum(r * v for r, v in stb) + sum(r * v for r, v in ltb)
    surcharge = base * float(t["surcharge_pct"]) / 100.0
    cess = (base + surcharge) * float(t["cess_pct"]) / 100.0
    return {
        "fy": y, "label": fy_label(y), "sales": n,
        "stcg": round(stcg_gross, 2), "stcl": round(st_loss, 2),
        "ltcg": round(ltcg_gross, 2), "ltcl": round(lt_loss, 2),
        "brought_forward": bf,
        "stcg_taxable": {("%g%%" % (r * 100)): round(v, 2) for r, v in sorted(stb) if v > 0.005},
        "ltcg_before_exemption": round(ltcg_net, 2),
        "exemption": exemption, "exemption_used": round(exempt_used, 2),
        "ltcg_headroom": round(max(0.0, exemption - ltcg_net), 2),
        "ltcg_taxable": {("%g%%" % (r * 100)): round(v, 2) for r, v in sorted(ltb) if v > 0.005},
        "tax_base": round(base, 2), "surcharge": round(surcharge, 2), "cess": round(cess, 2),
        "tax": round(base + surcharge + cess, 2),
        "carry_forward": {"stcl": round(st_pool, 2), "ltcl": round(lt_pool, 2)},
    }


def tax_effect(sales, sale, y, cfg=None):
    """Estimated change in this FY's capital gains tax if `sale` is added."""
    before = fy_tax(sales, y, cfg)
    after = fy_tax(list(sales or []) + [sale], y, cfg)
    return before, after, round(after["tax"] - before["tax"], 2)


# ---------------------------------------------------------------- intraday (speculative)

def is_intraday(r):
    return str(r.get("product", "")).upper() == "MIS" or r.get("day_trade") is True


def speculative(ledger, y):
    """Intraday (MIS) round trips in trader-broker's paper ledger for FY y: speculative business income."""
    lo, hi = fy_bounds(y)
    out = {"fy": y, "trades": 0, "gross": 0.0, "charges": 0.0, "net": 0.0, "turnover": 0.0, "unpriced": 0}
    for r in (ledger or {}).get("orders", []):
        if r.get("status") != "filled" or str(r.get("side", "")).upper() != "SELL" or not is_intraday(r):
            continue
        try:
            d = day(r.get("date") or r.get("at"))
        except TaxError:
            continue
        if not lo <= d <= hi:
            continue
        if r.get("gross_pnl") is None:
            out["unpriced"] += 1
            continue
        out["trades"] += 1
        g = float(r["gross_pnl"])
        c = float(r.get("charges", 0) or 0)
        out["gross"] += g
        out["charges"] += c
        out["net"] += float(r["realized_pnl"]) if r.get("realized_pnl") is not None else g - c
        out["turnover"] += abs(g)
    return {k: (round(v, 2) if isinstance(v, float) else v) for k, v in out.items()}


def unlogged_delivery_sells(ledger, sales, y):
    """Filled delivery (CNC) sells in the paper ledger that have no matching sale in trader/state/tax.json."""
    lo, hi = fy_bounds(y)
    logged = {}
    for s in sales or []:
        k = (str(s.get("date", ""))[:10], norm_symbol(s.get("symbol")))
        logged[k] = logged.get(k, 0.0) + float(s.get("shares", 0) or 0)
    out = []
    for r in (ledger or {}).get("orders", []):
        if r.get("status") != "filled" or str(r.get("side", "")).upper() != "SELL" or is_intraday(r):
            continue
        d = str(r.get("date", ""))[:10]
        try:
            if not lo <= day(d) <= hi:
                continue
        except TaxError:
            continue
        k = (d, norm_symbol(r.get("symbol")))
        q = float(r.get("qty", 0) or 0)
        if logged.get(k, 0.0) + EPS >= q:
            logged[k] -= q
        else:
            out.append({"date": d, "symbol": k[1], "qty": q, "price": r.get("price")})
    return out


# ---------------------------------------------------------------- harvest

def fifo_loss_prefix(lots, price, today):
    """The FIFO sale (whole lots from the oldest) that books the biggest loss: demat sells oldest first,
    so a newer losing lot can only be reached by selling the older lots ahead of it."""
    best, cum, shares = None, 0.0, 0.0
    for i, l in enumerate(lots):
        per, _ = cost_per_share(l, price)
        cum += (price - per) * l["shares"]
        shares += l["shares"]
        if cum < -0.005 and (best is None or cum < best[1] - 0.005):
            best = (i + 1, cum, shares)
    return best


def fifo_gain_fill(lots, price, today, headroom):
    """Whole shares from the oldest long-term lots whose LTCG fits inside the headroom."""
    take_sh, cum = 0, 0.0
    for l in lots:
        if term(l["date"], today) != "long":
            break
        per, _ = cost_per_share(l, price)
        g = price - per
        whole = int(math.floor(l["shares"] + EPS))
        if g <= 0:
            take_sh += whole
            cum += g * whole
            if whole < l["shares"] - EPS:
                break
            continue
        n = min(whole, int(math.floor((headroom - cum) / g + EPS)))
        if n <= 0:
            break
        take_sh += n
        cum += g * n
        if n < l["shares"] - EPS:
            break
    return take_sh, cum


def harvest(portfolio, prices, today, sales=None, cfg=None, min_loss=1000.0, min_pct=0.0):
    """Loss candidates (FIFO), the LTCG headroom left this FY and gain-harvest candidates."""
    y = fy_of(today)
    base = fy_tax(sales, y, cfg)
    headroom = base["ltcg_headroom"]
    losses, gains, loss_lots = [], [], []
    held = lots_of(portfolio)
    for t, lots in sorted(held.items()):
        p = prices.get(t)
        if not p:
            continue
        for l in lots:
            per, _ = cost_per_share(l, p)
            g = (p - per) * l["shares"]
            if g < -0.005:
                ltf = long_term_from(l["date"])
                loss_lots.append({"symbol": t, "id": l["id"], "date": l["date"].isoformat(),
                                  "shares": l["shares"], "loss": round(g, 2), "term": term(l["date"], today),
                                  "long_term_on": ltf.isoformat(), "days_to_long": (ltf - today).days})
        best = fifo_loss_prefix(lots, p, today)
        if best:
            k, loss, shares = best
            whole = int(math.floor(shares + EPS))
            cost = sum(cost_per_share(l, p)[0] * l["shares"] for l in lots[:k])
            pct = 100.0 * loss / cost if cost else 0.0
            if whole >= 1 and -loss >= min_loss and -pct >= min_pct:
                sale = simulate_sale(lots, whole, p, today, charges=sale_expenses(whole, p, cfg))
                sale["symbol"] = t
                before, after, delta = tax_effect(sales, sale, y, cfg)
                cf = round(sum(after["carry_forward"].values()) - sum(before["carry_forward"].values()), 2)
                losses.append({"symbol": t, "price": p, "shares": whole, "lots": [u["id"] for u in sale["lots"]],
                               "loss": sale["gain"], "pct": round(pct, 2), "short": sale["short"],
                               "long": sale["long"], "tax_change": delta, "carry_forward_added": cf,
                               "useful": delta < -0.5 or cf > 0.5,
                               "wasted": round(before["exemption_used"] - after["exemption_used"], 2),
                               "only_losers": all(u["gain"] < 0 for u in sale["lots"])})
    left = headroom
    for t, lots in sorted(held.items()):
        p = prices.get(t)
        if not p or left < 1:
            continue
        n, g = fifo_gain_fill(lots, p, today, left)
        if n >= 1 and g > 0.005:
            sale = simulate_sale(lots, n, p, today, charges=sale_expenses(n, p, cfg))
            sale["symbol"] = t
            _, _, delta = tax_effect(sales, sale, y, cfg)
            gains.append({"symbol": t, "price": p, "shares": n, "lots": [u["id"] for u in sale["lots"]],
                          "ltcg": sale["long"], "tax_change": delta,
                          "tax_saved_later": round(sale["long"] * LTCG_NEW, 2)})
            left -= sale["long"]
    losses.sort(key=lambda c: c["loss"])
    loss_lots.sort(key=lambda r: r["loss"])
    return {"fy": base, "headroom": headroom, "loss_lots": loss_lots, "losses": losses, "gains": gains}


def harvest_orders(result, include_gains=True, include_all=False):
    """Plain portfolio SELL orders (orders.json shape), whole shares, CNC, MARKET, good for the day.
    A loss sale that saves no tax this FY and adds nothing to carry forward is not proposed unless include_all."""
    out = []
    for c in result["losses"]:
        if not c["useful"] and not include_all:
            continue
        why = ("tax-loss harvest proposal: sell %d %s (FIFO lots %s) to book a loss of %s (%s short term, %s long "
               "term); estimated %s capital gains tax %s %s, %s added to losses carried forward. No wash-sale "
               "rule in India, but an immediate buy-back can be questioned as a sham or under GAAR. Not tax advice."
               % (c["shares"], c["symbol"], ", ".join(c["lots"]), inr(-c["loss"]), inr(-c["short"]), inr(-c["long"]),
                  fy_label(result["fy"]["fy"]), "down" if c["tax_change"] <= 0 else "up", inr(abs(c["tax_change"])),
                  inr(c["carry_forward_added"])))
        if not c["only_losers"]:
            why += " FIFO also sells older lots that are in profit ahead of the losing lot."
        out.append({"symbol": c["symbol"], "exchange": "NSE", "side": "SELL", "qty": int(c["shares"]),
                    "product": "CNC", "order_type": "MARKET", "validity": "DAY", "source": "tax-harvest",
                    "why": why})
    if include_gains:
        for c in result["gains"]:
            why = ("tax-gain harvest proposal: sell %d %s (FIFO lots %s) to book %s of LTCG inside the %s "
                   "exemption left for %s; estimated tax %s now. Buying back resets your cost. Not tax advice."
                   % (c["shares"], c["symbol"], ", ".join(c["lots"]), inr(c["ltcg"]), inr(result["headroom"]),
                      fy_label(result["fy"]["fy"]), inr(c["tax_change"])))
            out.append({"symbol": c["symbol"], "exchange": "NSE", "side": "SELL", "qty": int(c["shares"]),
                        "product": "CNC", "order_type": "MARKET", "validity": "DAY", "source": "tax-harvest",
                        "why": why})
    return out


# ---------------------------------------------------------------- record a sale

def record_sale(portfolio, symbol, sale, sold, price, state, update_lots=True):
    t = norm_symbol(symbol)
    if update_lots:
        taken = {u["id"]: u for u in sale["lots"]}
        for p in portfolio.get("positions", []):
            if norm_symbol(p.get("symbol") or p.get("ticker")) != t:
                continue
            new = []
            for i, l in enumerate(p.get("lots", []), 1):
                lid = l.get("id") or "%s-%d" % (t, i)
                l["id"] = lid
                key = "shares" if "shares" in l else "qty"
                if lid in taken:
                    sh = float(l[key])
                    take = taken[lid]["shares"]
                    frac = (1 - take / sh) if sh else 0.0
                    if l.get("cost") is not None:
                        l["cost"] = round(float(l["cost"]) * frac, 2)
                    if l.get("charges"):
                        l["charges"] = round(float(l["charges"]) * frac, 2)
                    left = round(sh - take, 6)
                    l[key] = int(left) if float(left).is_integer() else left
                if float(l.get(key, 0)) > EPS:
                    new.append(l)
            p["lots"] = new
            key = "shares" if "shares" in p or "qty" not in p else "qty"
            left = round(float(p.get(key, 0) or 0) - sum(u["shares"] for u in sale["lots"]), 6)
            p[key] = int(left) if float(left).is_integer() else left
        portfolio["positions"] = [p for p in portfolio.get("positions", [])
                                  if float(p.get("shares", p.get("qty", 0)) or 0) > EPS]
        portfolio["cash"] = round(float(portfolio.get("cash", 0)) + sale["proceeds"], 2)
    state.setdefault("realized", []).append({
        "date": sold.isoformat(), "symbol": t, "shares": round(sum(u["shares"] for u in sale["lots"]), 6),
        "price": price, "proceeds": sale["proceeds"], "basis": sale["basis"], "gain": sale["gain"],
        "short": sale["short"], "long": sale["long"], "charges": sale.get("charges", 0.0), "lots": sale["lots"]})
    return portfolio, state


# ---------------------------------------------------------------- CLI

NOT_ADVICE = ("Not tax advice: arithmetic on your lots at the base rates (20% STCG, 12.5% LTCG above "
              "₹1,25,000 a year) plus the cess and surcharge in your config. The exemption and losses are "
              "per person across every broker. Check with a Chartered Accountant before you act.")


def _inputs(a):
    portfolio = read_json(a.portfolio, "portfolio (lots)")
    pdoc = read_json(a.prices, "prices", required=False) or {}
    raw = pdoc.get("prices", pdoc) if isinstance(pdoc, dict) else {}
    prices = {}
    for k, v in (raw or {}).items():
        if isinstance(v, dict):
            v = v.get("price") or v.get("last") or v.get("close")
        if isinstance(v, (int, float)) and v > 0:
            prices[norm_symbol(k)] = float(v)
    state = read_json(a.state, "tax state", required=False) or {"realized": []}
    cfg = read_json(a.config, "config", required=False) or {}
    ledger = read_json(a.ledger, "paper ledger", required=False) or {"orders": []}
    today = day(a.today) if a.today else datetime.date.today()
    return portfolio, prices, state, cfg, ledger, today


def _fy_lines(f, cfg):
    t = tax_cfg(cfg)
    lines = ["%s (1 Apr %d to 31 Mar %d), %d recorded sale(s):" % (f["label"], f["fy"], f["fy"] + 1, f["sales"]),
             "  STCG %s, STCL %s, LTCG %s, LTCL %s" % (inr(f["stcg"]), inr(f["stcl"]), inr(f["ltcg"]), inr(f["ltcl"]))]
    bf = f["brought_forward"]
    if bf["stcl"] or bf["ltcl"]:
        lines.append("  brought forward: STCL %s, LTCL %s (from your config)" % (inr(bf["stcl"]), inr(bf["ltcl"])))
    lines.append("  LTCG after set-off %s, exemption %s used of %s, headroom left %s"
                 % (inr(f["ltcg_before_exemption"]), inr(f["exemption_used"]), inr(f["exemption"]),
                    inr(f["ltcg_headroom"])))
    for k, v in f["stcg_taxable"].items():
        lines.append("  taxable STCG at %s: %s" % (k, inr(v)))
    for k, v in f["ltcg_taxable"].items():
        lines.append("  taxable LTCG at %s: %s" % (k, inr(v)))
    lines.append("  estimated tax %s (base %s + surcharge %s at %g%% + cess %s at %g%%)"
                 % (inr(f["tax"]), inr(f["tax_base"]), inr(f["surcharge"]), float(t["surcharge_pct"]),
                    inr(f["cess"]), float(t["cess_pct"])))
    cf = f["carry_forward"]
    if cf["stcl"] or cf["ltcl"]:
        lines.append("  losses to carry forward (8 years, return filed on time): STCL %s, LTCL %s"
                     % (inr(cf["stcl"]), inr(cf["ltcl"])))
    return lines


def _spec_lines(sp, cfg):
    t = tax_cfg(cfg)
    if not sp["trades"] and not sp["unpriced"]:
        return ["Intraday (MIS) in the paper ledger: none in %s." % fy_label(sp["fy"])]
    lines = ["Intraday (MIS) round trips, speculative business income, NOT capital gains (%s):" % fy_label(sp["fy"]),
             "  %d trade(s): gross %s, charges %s (STT included: deductible as a business expense), net %s"
             % (sp["trades"], inr(sp["gross"]), inr(sp["charges"]), inr(sp["net"]))]
    if sp["net"] < 0:
        lines.append("  A speculative loss only offsets speculative income; carry it forward up to 4 years "
                     "(return filed on time). It cannot offset STCG or LTCG.")
    elif t.get("slab_pct") is not None:
        est = sp["net"] * float(t["slab_pct"]) / 100.0
        est *= (1 + float(t["surcharge_pct"]) / 100.0) * (1 + float(t["cess_pct"]) / 100.0)
        lines.append("  taxed at your slab: at %g%% plus surcharge and cess, about %s"
                     % (float(t["slab_pct"]), inr(est)))
    else:
        lines.append("  taxed at your income slab (set \"tax\": {\"slab_pct\": 30} in trader/config.json for an estimate)")
    if sp["unpriced"]:
        lines.append("  %d intraday sell(s) have no gross_pnl in the ledger and are left out." % sp["unpriced"])
    lines.append("  Report intraday as business income (ITR-3, Schedule BP), separate from delivery trades.")
    return lines


def cmd_report(a):
    portfolio, prices, state, cfg, ledger, today = _inputs(a)
    rows, totals, missing = unrealized(portfolio, prices, today)
    y = fy_of(today)
    f = fy_tax(state.get("realized", []), y, cfg)
    if a.json:
        print(json.dumps({"lots": rows, "positions": totals, "missing_prices": missing, "fy": f,
                          "speculative": speculative(ledger, y)}, indent=2, ensure_ascii=False))
        return 0
    print("%-11s %8s %14s %14s %14s %8s" % ("symbol", "shares", "cost", "value", "gain", "gain %"))
    for t in totals:
        print("%-11s %8s %14s %14s %14s %7.2f%%" % (t["symbol"], fmt_qty(t["shares"]), inr(t["cost"]),
                                                   inr(t["value"]), inr(t["gain"]), t["pct"]))
    if a.lots:
        print("")
        print("%-13s %-11s %7s %13s %13s %-5s %s" % ("lot", "bought", "shares", "cost", "gain", "term",
                                                     "long term (LTCG) from"))
        for r in rows:
            note = " (grandfathered cost)" if r["grandfathered"] else ""
            if r["pre_2018_no_fmv"]:
                note = " (bought before 1 Feb 2018: add fmv_2018 for the grandfathered cost)"
            print("%-13s %-11s %7s %13s %13s %-5s %s%s" % (r["id"], r["date"], fmt_qty(r["shares"]), inr(r["cost"]),
                                                         inr(r["gain"]), "LTCG" if r["term"] == "long" else "STCG",
                                                         r["long_term_on"], note))
    for t in missing:
        print("No price for %s: add it to trader/prices.json (trader-alerts: alerts.py quote %s --write)" % (t, t))
    print("")
    for line in _fy_lines(f, cfg):
        print(line)
    print("")
    for line in _spec_lines(speculative(ledger, y), cfg):
        print(line)
    for u in unlogged_delivery_sells(ledger, state.get("realized", []), y):
        print("Unlogged delivery sell in the paper ledger: %s %s at %s on %s. Log it with lots.py sell ... --log "
              "(before the lots change) or add it to trader/state/tax.json."
              % (fmt_qty(u["qty"]), u["symbol"], inr(u["price"] or 0), u["date"]))
    print(NOT_ADVICE)
    return 0


def cmd_sell(a):
    portfolio, prices, state, cfg, ledger, today = _inputs(a)
    t = norm_symbol(a.symbol)
    lots = lots_of(portfolio).get(t)
    if not lots:
        raise TaxError("no delivery lots for %s in %s" % (t, a.portfolio))
    price = a.price or prices.get(t)
    if not price:
        raise TaxError("no price for %s: pass --price" % t)
    ids = [i.strip() for i in (a.lots or "").split(",") if i.strip()]
    charges = a.charges if a.charges is not None else sale_expenses(float(a.shares), float(price), cfg)
    sale = simulate_sale(lots, float(a.shares), float(price), today, a.method, ids, charges)
    sale["symbol"] = t
    y = fy_of(today)
    before, after, delta = tax_effect(state.get("realized", []), sale, y, cfg)
    if a.json:
        print(json.dumps({"sale": sale, "fy_before": before, "fy_after": after, "tax_change": delta},
                         indent=2, ensure_ascii=False))
    else:
        print("Selling %s %s at %s on %s (%s):" % (fmt_qty(a.shares), t, inr(price), today,
                                                   "FIFO" if a.method == "fifo" else "named lots"))
        for u in sale["lots"]:
            print("  lot %-12s bought %s  %s shares  cost %s  proceeds %s  %s %s%s"
                  % (u["id"], u["acquired"], fmt_qty(u["shares"]), inr(u["basis"]), inr(u["proceeds"]),
                     "LTCG" if u["term"] == "long" else "STCG", inr(u["gain"]),
                     " (grandfathered cost)" if u["grandfathered"] else ""))
        print("Proceeds are after %s of estimated selling expenses (STT left out: it is not deductible)."
              % inr(sale["charges"]))
        print("Total: proceeds %s, cost %s, %s %s (%s short term, %s long term)."
              % (inr(sale["proceeds"]), inr(sale["basis"]), "gain" if sale["gain"] >= 0 else "loss",
                 inr(abs(sale["gain"])), inr(sale["short"]), inr(sale["long"])))
        print("Estimated %s capital gains tax: %s before, %s after: %s." % (
            before["label"], inr(before["tax"]), inr(after["tax"]),
            "no change" if abs(delta) < 0.005 else ("%s %s" % ("up" if delta > 0 else "down", inr(abs(delta))))))
        print("LTCG exemption headroom this year: %s before, %s after." % (inr(before["ltcg_headroom"]),
                                                                          inr(after["ltcg_headroom"])))
        if a.method == "specific" and [u["id"] for u in sale["lots"]] != [l["id"] for l in lots[:len(sale["lots"])]]:
            print("Note: these are not your oldest lots. Demat sales are matched FIFO (CBDT Circular 768), "
                  "so the broker's contract note will show the FIFO result, not this one.")
        soon = [u for u in sale["lots"] if u["term"] == "short" and u["gain"] > 0
                and (day(u["long_term_on"]) - today).days <= 45]
        for u in soon:
            print("Lot %s turns long term on %s (%d days): waiting would move its gain from 20%% STCG to LTCG."
                  % (u["id"], u["long_term_on"], (day(u["long_term_on"]) - today).days))
        print(NOT_ADVICE)
    if a.record or a.log:
        portfolio, state = record_sale(portfolio, t, sale, today, float(price), state, update_lots=a.record)
        if a.record:
            write_json(a.portfolio, portfolio)
        write_json(a.state, state)
        if not a.json:
            print("Recorded: %ssale logged in %s." % ("lots updated in %s, " % a.portfolio if a.record else "",
                                                     a.state))
    return 0


def cmd_harvest(a):
    portfolio, prices, state, cfg, ledger, today = _inputs(a)
    res = harvest(portfolio, prices, today, state.get("realized", []), cfg, a.min_loss, a.min_pct)
    props = harvest_orders(res, include_gains=not a.no_gains, include_all=a.all)
    if a.write and props:
        write_json(a.write, {
            "created_by": "trader-tax",
            "created_at": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
            .strftime("%Y-%m-%dT%H:%M:%SZ"),
            "status": "proposed", "paper": True,
            "note": ("Tax harvesting proposals, not tax advice. Nothing is placed, even on paper, until "
                     "trader-risk passes each order and you say yes to it in the chat."),
            "source": "trader-tax harvest %s" % fy_label(res["fy"]["fy"]),
            "orders": props})
    if a.json:
        print(json.dumps(dict(res, orders=props), indent=2, ensure_ascii=False))
        return 0 if props else 1
    f = res["fy"]
    print("%s so far: LTCG after set-off %s, exemption %s, headroom left %s."
          % (f["label"], inr(f["ltcg_before_exemption"]), inr(f["exemption"]), inr(res["headroom"])))
    print("")
    if res["loss_lots"]:
        print("Unrealized losses by lot:")
        for r in res["loss_lots"]:
            print("  %-13s %-11s bought %s  %s shares  %s (%s)" % (r["id"], r["symbol"], r["date"],
                                                                  fmt_qty(r["shares"]), inr(r["loss"]),
                                                                  "LTCL" if r["term"] == "long" else "STCL"))
            if r["term"] == "short" and r["days_to_long"] <= 45:
                print("    turns long term on %s (%d day%s): a short-term loss offsets STCG and LTCG, a long-term "
                      "loss only LTCG." % (r["long_term_on"], r["days_to_long"], "" if r["days_to_long"] == 1 else "s"))
    else:
        print("No lot is at a loss.")
    print("")
    for c in res["losses"]:
        print("Loss harvest: sell %d %s (FIFO lots %s) at %s: a loss of %s (%s short term, %s long term), "
              "estimated tax this FY %s %s, %s added to carry forward."
              % (c["shares"], c["symbol"], ", ".join(c["lots"]), inr(c["price"]), inr(-c["loss"]), inr(-c["short"]),
                 inr(-c["long"]), "down" if c["tax_change"] <= 0 else "up", inr(abs(c["tax_change"])),
                 inr(c["carry_forward_added"])))
        if not c["useful"]:
            print("  Saves nothing: set-off is not optional, so this loss would be used up against gains that "
                  "the %s exemption already covers. Not proposed%s." % (inr(res["fy"]["exemption"]),
                                                                       "" if a.all else " (--all to propose it)"))
        elif c["wasted"] > 0.5:
            print("  %s of this loss is used up against LTCG the exemption already covers." % inr(c["wasted"]))
        if not c["only_losers"]:
            print("  FIFO sells older lots in profit first: that is the net shown.")
    for c in res["gains"]:
        print("Gain harvest: sell %d %s (FIFO lots %s) at %s to book %s LTCG inside the exemption "
              "(tax now %s; about %s less tax later if you buy back at today's price)."
              % (c["shares"], c["symbol"], ", ".join(c["lots"]), inr(c["price"]), inr(c["ltcg"]), inr(c["tax_change"]),
                 inr(c["tax_saved_later"])))
    if not res["losses"] and not res["gains"]:
        print("Nothing to harvest at a loss of at least %s%s, and no long-term gain fits the headroom."
              % (inr(a.min_loss), (" and %s%%" % a.min_pct) if a.min_pct else ""))
    print("")
    print("India has no wash-sale rule, so a loss can be booked and the stock bought back. Selling and "
          "buying back at once, only to book a loss, can still be questioned as a sham transaction or "
          "under GAAR: a judgement call for you and your CA.")
    if a.write:
        print("Wrote %d proposed SELL order(s) to %s. trader-risk checks them next." % (len(props), a.write)
              if props else "Nothing written: no candidate.")
    if len(res["losses"]) + len(res["gains"]) > 1:
        print("Each candidate is worked out on its own against this FY so far: selling several changes the "
              "set-off between them, so re-run lots.py sell for the combination you choose.")
    print(NOT_ADVICE)
    return 0 if props else 1


def cmd_fy(a):
    portfolio, prices, state, cfg, ledger, today = _inputs(a)
    y = a.fy if a.fy is not None else fy_of(today)
    f = fy_tax(state.get("realized", []), y, cfg)
    sp = speculative(ledger, y)
    unl = unlogged_delivery_sells(ledger, state.get("realized", []), y)
    if a.json:
        print(json.dumps({"capital_gains": f, "speculative": sp, "unlogged_delivery_sells": unl},
                         indent=2, ensure_ascii=False))
        return 0
    for line in _fy_lines(f, cfg):
        print(line)
    print("  For the return: STCG at 20% and LTCG under s.112A (s.198 of the Income-tax Act, 2025) go in "
          "Schedule CG; LTCG on listed shares also needs the scrip-wise Schedule 112A.")
    print("")
    for line in _spec_lines(sp, cfg):
        print(line)
    for u in unl:
        print("Unlogged delivery sell in the paper ledger: %s %s on %s: log it with lots.py sell ... --log."
              % (fmt_qty(u["qty"]), u["symbol"], u["date"]))
    print(NOT_ADVICE)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Cost-basis lots, Indian capital gains (STCG/LTCG), set-off and "
                                             "harvesting (trader-tax). Not tax advice.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--prices", default="trader/prices.json")
        p.add_argument("--state", default="trader/state/tax.json", help="the sales it logs")
        p.add_argument("--config", default="trader/config.json", help='its "tax" block: cess, surcharge, slab')
        p.add_argument("--ledger", default="trader/state/broker.json", help="trader-broker's paper ledger")
        p.add_argument("--today", help="YYYY-MM-DD (default: today)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("report", help="unrealized gains and losses, this FY so far")
    common(p)
    p.add_argument("--lots", action="store_true", help="show every lot")
    p = sub.add_parser("sell", help="what a sale would realize and the tax on it")
    common(p)
    p.add_argument("symbol")
    p.add_argument("shares", type=float)
    p.add_argument("--price", type=float)
    p.add_argument("--method", default="fifo", choices=["fifo", "specific"],
                   help="fifo (what demat does) or specific lots as a what-if")
    p.add_argument("--lots", help="lot ids for --method specific: RELIANCE-1,RELIANCE-2")
    p.add_argument("--charges", type=float,
                   help="sale expenses in rupees other than STT (default: estimated from \"charges_cnc\")")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--record", action="store_true", help="the sale filled: update the lots and log it")
    g.add_argument("--log", action="store_true", help="log the sale only (trader-broker updates the lots)")
    p = sub.add_parser("harvest", help="losses by lot, LTCG headroom, harvest proposals")
    common(p)
    p.add_argument("--min-loss", type=float, default=1000.0, help="rupees (default 1000)")
    p.add_argument("--min-pct", type=float, default=0.0, help="percent of cost (default 0)")
    p.add_argument("--no-gains", action="store_true", help="loss harvesting only")
    p.add_argument("--all", action="store_true", help="also propose loss sales that save nothing this FY")
    p.add_argument("--write", nargs="?", const="trader/orders.json", metavar="PATH",
                   help="write SELL proposals (default trader/orders.json)")
    p = sub.add_parser("fy", help="a financial year: set-off, exemption, estimated tax, intraday")
    common(p)
    p.add_argument("--fy", type=int, help="starting year: 2026 = FY 2026-27 (default: the current FY)")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"report": cmd_report, "sell": cmd_sell, "harvest": cmd_harvest, "fy": cmd_fy}[a.cmd](a)
    except TaxError as e:
        print("lots.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
