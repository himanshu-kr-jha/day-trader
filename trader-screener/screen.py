#!/usr/bin/env python3
"""Stock screener for trader-screener. Standard library only.

Checks every NSE company in a metrics file against your rules, says exactly
why each one passes or fails, and ranks the ones that pass.

    python3 screen.py trader/metrics.json --rules rules.example.json
    python3 screen.py trader/metrics.json --rules my-rules.json --prices trader/prices.json
    python3 screen.py trader/metrics.json --industries nifty500 --out trader/shortlist.json
    python3 screen.py companies.csv --rules my-rules.json --json

Metrics: a JSON file ({"companies": [...]} as trader-analyst's facts.py
--metrics writes it, or a plain list of objects) or a CSV with a header row.
Each company needs a "symbol" (or "ticker"; a Yahoo ".NS" suffix is dropped);
every other column is a metric. Numbers in a CSV can carry ₹, Rs, %, "cr"
and Indian or Western digit grouping (1,23,456 or 123,456).

Money in crore. Rupee amounts in the metrics (revenue_ttm, net_income_ttm,
any other *_ttm except EPS) are plain rupees as trader-analyst writes them;
the screener adds the same amount in crore (1 crore = 1e7 rupees) as
<name>_cr, e.g. revenue_ttm_cr, so rules read "revenue_ttm_cr >= 10000".
A file or row that says "units": "crore" is taken as crore already, and a
*_cr or *_crore column is used as it is. A row whose "currency" is not INR
(Yahoo serves some companies' series in USD) gets no crore columns and no P/E.

Field names are matched loosely: revenue_yoy = revenue_growth_yoy,
eps_diluted_ttm = eps_ttm, sector = industry, and so on (ALIASES below).

Industries (optional): --industries nifty500 | nifty50 | FILE joins the
NSE index constituents CSV (Company Name, Industry, Symbol), adding
"industry" (and "sector", the same value) and a missing company name.
nifty500 and nifty50 are fetched from nsearchives.nseindia.com; a FILE is
read from disk (tests use tests/fixtures/nse/ind_nifty500list.csv).

Prices (optional): trader/prices.json ({"prices": {"RELIANCE": 1382.6}}).
With prices, the screener adds:
    price          the price you gave it, in rupees
    pe             price / eps_ttm (only when eps_ttm is above zero)
    earnings_yield 100 * eps_ttm / price, in %

Rules (see rules.example.json):
    {"name": "...",
     "rules": [{"metric": "operating_margin", "op": ">=", "value": 15}, ...],
     "rank":  [{"metric": "operating_margin", "order": "desc", "weight": 2}, ...],
     "missing": "fail",            # or "skip": a rule on a missing metric is ignored
     "top": 10}
    ops: > >= < <= == != between (value [low, high]) in / not in (a list)
    A rule can carry its own "missing": "skip" (Yahoo often lacks the
    year-ago quarter, so a YoY rule may be marked skip on its own).

Ranking: among the companies that pass, each rank metric gives a score from 0
(worst) to 1 (best); the final score is their weighted average. A company
missing a rank metric is scored on the others and the gap is shown.

Exit code 0 when at least one company passes, 1 when none do, 2 on bad input.
A screen is a filter, not a recommendation, and not investment advice.
"""

import argparse
import csv
import http.client
import io
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.request

OPS = (">", ">=", "<", "<=", "==", "!=", "between", "in", "not in")
CRORE = 1e7
# loose field names -> the names trader-analyst writes
ALIASES = {
    "ticker": "symbol", "nse_symbol": "symbol",
    "company": "name", "company_name": "name",
    "eps_diluted_ttm": "eps_ttm", "eps_ttm_diluted": "eps_ttm", "diluted_eps_ttm": "eps_ttm",
    "revenue_yoy": "revenue_growth_yoy",
    "sales_growth_yoy": "revenue_growth_yoy",
    "revenue_qoq": "revenue_growth_qoq",
    "eps_yoy": "eps_growth_yoy", "net_income_yoy": "net_income_growth_yoy",
    "profit_growth_yoy": "net_income_growth_yoy",
    "opm": "operating_margin", "operating_margin_pct": "operating_margin",
    "npm": "net_margin", "net_margin_pct": "net_margin", "gross_margin_pct": "gross_margin",
    "sales_ttm": "revenue_ttm", "profit_ttm": "net_income_ttm",
    "p_e": "pe", "pe_ratio": "pe",
}
NSE_LISTS = {
    "nifty500": "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
    "nifty50": "https://nsearchives.nseindia.com/content/indices/ind_nifty50list.csv",
}
# nsearchives refuses or stalls on a User-Agent that carries a URL
NSE_UA = "day-trader-skill/2.0"
NSE_TIMEOUT = 20


class ScreenError(Exception):
    pass


# ---------------------------------------------------------------- inputs

_UNIT = re.compile(r"^(?:₹|rs\.?|inr)\s*|\s*(?:%|cr\.?|crore|crores)$", re.I)


def to_number(v):
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip()
    if s == "" or s.lower() in ("na", "n/a", "none", "null", "-"):
        return None
    t = s.replace(",", "")
    for _ in range(2):
        t = _UNIT.sub("", t).strip()
    try:
        return float(t)
    except ValueError:
        return s


def norm_symbol(s):
    """" reliance.ns " -> "RELIANCE": plain NSE symbols everywhere."""
    s = str(s or "").strip().upper()
    if s.endswith(".NS"):
        s = s[:-3]
    return s


def _says_crore(d):
    return isinstance(d, dict) and any("crore" in str(d.get(k, "")).lower() for k in ("units", "amounts", "unit"))


def normalise(row, crore=False):
    """Loose names to the analyst's names, symbol cleaned, rupee amounts also in crore."""
    out = {}
    for k, v in row.items():
        key = metric_name(k)
        if key in out and out[key] not in (None, ""):
            continue                      # the analyst's own name wins over an alias
        out[key] = v
    out["symbol"] = norm_symbol(out.get("symbol"))
    crore = crore or _says_crore(row)
    if not is_inr(out):
        return _fill_industry(out)        # a USD series (an ADR's filing) is never turned into crore
    for k in list(out):
        v = out[k]
        if not k.endswith("_ttm") or k.startswith("eps") or k + "_cr" in out:
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out[k + "_cr"] = round(float(v) if crore else v / CRORE, 2)
    return _fill_industry(out)


def is_inr(row):
    cur = str(row.get("currency") or "INR").strip().upper()
    return cur in ("INR", "RUPEES", "₹")


def _fill_industry(out):
    if out.get("industry") in (None, "") and out.get("sector") not in (None, ""):
        out["industry"] = out["sector"]
    if out.get("sector") in (None, "") and out.get("industry") not in (None, ""):
        out["sector"] = out["industry"]
    return out


def load_metrics(path):
    if not os.path.isfile(path):
        raise ScreenError("no such file: %s" % path)
    crore = False
    if path.lower().endswith(".csv"):
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = [{(k or "").strip(): to_number(v) for k, v in r.items()}
                    for r in csv.DictReader(fh)]
    else:
        with open(path, encoding="utf-8") as fh:
            try:
                data = json.load(fh)
            except ValueError as exc:
                raise ScreenError("%s is not valid JSON: %s" % (path, exc))
        rows = data.get("companies", data.get("rows")) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ScreenError("%s: expected a list of companies or {\"companies\": [...]}" % path)
        crore = _says_crore(data)
        rows = [dict(r) for r in rows]
    out = []
    for i, r in enumerate(rows):
        r = normalise(r, crore)
        if not r["symbol"]:
            raise ScreenError("company #%d has no symbol" % (i + 1))
        out.append(r)
    return out


def _connect_ipv4_first(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *args, **kw):
    """socket.create_connection, but IPv4 addresses first. NSE's archive host also
    publishes IPv6 addresses; where IPv6 has no route, trying them first costs a
    full timeout per request before IPv4 gets a turn."""
    host, port = address
    infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    infos.sort(key=lambda i: i[0] != socket.AF_INET)
    err = None
    for family, kind, proto, _, addr in infos:
        sock = socket.socket(family, kind, proto)
        try:
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(addr)
            return sock
        except OSError as exc:
            err = exc
            sock.close()
    raise err or OSError("no address for %s" % host)


class _IPv4FirstHTTPS(http.client.HTTPSConnection):
    def __init__(self, *args, **kw):
        http.client.HTTPSConnection.__init__(self, *args, **kw)
        self._create_connection = _connect_ipv4_first


class _IPv4FirstHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4FirstHTTPS, req, context=self._context)


_urlopen = urllib.request.build_opener(_IPv4FirstHandler()).open   # tests swap this


def fetch_nse(url):
    """GET one file from NSE's public archives: plain UA, IPv4 first, 20 s timeout, one retry."""
    req = urllib.request.Request(url, headers={"User-Agent": NSE_UA, "Accept": "*/*"})
    last = None
    for attempt in range(2):
        try:
            with _urlopen(req, timeout=NSE_TIMEOUT) as resp:
                return resp.read()
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            if attempt == 0:
                time.sleep(2)
    raise ScreenError("NSE archives did not answer for %s (%s); try again later, or pass a saved CSV "
                      "with --industries FILE" % (url, getattr(last, "reason", last)))


def load_industries(source):
    """{SYMBOL: {"name", "industry"}} from an NSE index constituents CSV (a path, nifty500 or nifty50)."""
    key = str(source).strip().lower()
    if key in NSE_LISTS:
        text = fetch_nse(NSE_LISTS[key]).decode("utf-8-sig", "replace")
    elif os.path.isfile(source):
        with open(source, encoding="utf-8-sig") as fh:
            text = fh.read()
    else:
        raise ScreenError("--industries wants nifty500, nifty50 or a CSV file, got %r" % source)
    out = {}
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        sym = norm_symbol(r.get("symbol"))
        if sym:
            out[sym] = {"name": r.get("company name") or r.get("name"), "industry": r.get("industry")}
    if not out:
        raise ScreenError("%s has no Symbol column with rows (expected NSE's Company Name, Industry, Symbol)"
                          % source)
    return out


def add_industries(rows, table):
    """Fill industry/sector and a missing name from the NSE list. Returns the symbols not in it."""
    unmatched = []
    for r in rows:
        hit = table.get(r["symbol"])
        if not hit:
            unmatched.append(r["symbol"])
            continue
        if hit.get("industry") and r.get("industry") in (None, ""):
            r["industry"] = r["sector"] = hit["industry"]
        if hit.get("name") and not r.get("name"):
            r["name"] = hit["name"]
    return unmatched


def add_prices(rows, prices_path):
    with open(prices_path, encoding="utf-8") as fh:
        data = json.load(fh)
    prices = {norm_symbol(k): v for k, v in (data.get("prices", data) or {}).items()}
    for r in rows:
        p = to_number(prices.get(r["symbol"]))
        if not isinstance(p, (int, float)) or isinstance(p, bool) or p <= 0:
            continue
        r["price"] = p
        if not is_inr(r):
            continue                      # EPS in another currency against a rupee price: no P/E
        eps = to_number(r.get("eps_ttm"))
        if isinstance(eps, (int, float)) and not isinstance(eps, bool):
            r["earnings_yield"] = round(100.0 * eps / p, 2)
            if eps > 0:
                r["pe"] = round(p / eps, 1)
    return data.get("as_of")


def load_rules(path):
    with open(path, encoding="utf-8") as fh:
        try:
            spec = json.load(fh)
        except ValueError as exc:
            raise ScreenError("%s is not valid JSON: %s" % (path, exc))
    check_rules(spec)
    return spec


def metric_name(m):
    """A rule's metric under the analyst's name: "OPM" -> operating_margin, "revenue_crore" -> revenue_cr."""
    k = re.sub(r"[^a-z0-9]+", "_", str(m or "").strip().lower()).strip("_")
    k = ALIASES.get(k, k)
    if k.endswith("_crore"):
        k = k[:-len("_crore")] + "_cr"
    return k


def check_rules(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("rules", []), list):
        raise ScreenError("rules must be {\"rules\": [...]}")
    for i, r in enumerate(spec.get("rules", [])):
        if not isinstance(r, dict) or "metric" not in r or "op" not in r or "value" not in r:
            raise ScreenError("rule #%d needs metric, op and value: %r" % (i + 1, r))
        r["metric"] = metric_name(r["metric"])
        if r.get("missing", "fail") not in ("fail", "skip"):
            raise ScreenError("rule #%d: missing must be \"fail\" or \"skip\"" % (i + 1))
        if r["op"] not in OPS:
            raise ScreenError("rule #%d: unknown op %r (use one of %s)" % (i + 1, r["op"],
                                                                          ", ".join(OPS)))
        if r["op"] == "between" and not (isinstance(r["value"], list) and len(r["value"]) == 2):
            raise ScreenError("rule #%d: between needs [low, high]" % (i + 1))
        if r["op"] in ("in", "not in") and not isinstance(r["value"], list):
            raise ScreenError("rule #%d: %s needs a list" % (i + 1, r["op"]))
    for i, k in enumerate(spec.get("rank", [])):
        if isinstance(k, dict) and "metric" in k:
            k["metric"] = metric_name(k["metric"])
        if not isinstance(k, dict) or "metric" not in k or k.get("order", "desc") not in ("asc", "desc"):
            raise ScreenError("rank #%d needs a metric and order asc or desc" % (i + 1))
    if spec.get("missing", "fail") not in ("fail", "skip"):
        raise ScreenError("missing must be \"fail\" or \"skip\"")


# ---------------------------------------------------------------- screening

def _fmt(v):
    if isinstance(v, float):
        return ("%.2f" % v).rstrip("0").rstrip(".")
    if isinstance(v, list):
        return "[%s]" % ", ".join(_fmt(x) for x in v)
    return str(v)


def check(company, rule):
    """(passed, reason). passed is None when the metric is missing."""
    m, op, want = rule["metric"], rule["op"], rule["value"]
    have = company.get(m)
    if have is None or have == "":
        return None, "%s is missing" % m
    if op in ("in", "not in"):
        bag = [str(x).upper() for x in want]
        inside = str(have).upper() in bag
        ok = inside if op == "in" else not inside
        return ok, "%s %s %s %s" % (m, _fmt(have), "is in" if inside else "is not in", _fmt(want))
    if op in ("==", "!=") and not isinstance(have, (int, float)):
        ok = (str(have).upper() == str(want).upper()) == (op == "==")
        return ok, "%s %s %s %s" % (m, _fmt(have), op, _fmt(want))
    if not isinstance(have, (int, float)):
        return False, "%s is %r, not a number" % (m, have)
    if op == "between":
        lo, hi = want
        ok = lo <= have <= hi
        return ok, "%s %s %s %s to %s" % (m, _fmt(have), "is within" if ok else "is outside",
                                          _fmt(lo), _fmt(hi))
    ok = {">": have > want, ">=": have >= want, "<": have < want, "<=": have <= want,
          "==": have == want, "!=": have != want}[op]
    if ok:
        return True, "%s %s %s %s" % (m, _fmt(have), op, _fmt(want))
    return False, "%s %s, needs %s %s" % (m, _fmt(have), op, _fmt(want))


def screen(companies, spec):
    """Every company with pass/fail and reasons; passing ones ranked."""
    rules = spec.get("rules", [])
    missing = spec.get("missing", "fail")
    results = []
    for c in companies:
        fails, passes, gaps = [], [], []
        for r in rules:
            ok, why = check(c, r)
            if ok is None:
                (fails if r.get("missing", missing) == "fail" else gaps).append(why)
            elif ok:
                passes.append(why)
            else:
                fails.append(why)
        results.append({"symbol": c["symbol"], "name": c.get("name"), "passed": not fails,
                        "fails": fails, "passes": passes, "skipped": gaps, "metrics": c})
    rank(results, spec.get("rank", []))
    results.sort(key=lambda r: (not r["passed"], -(r.get("score") or 0), len(r["fails"]),
                                r["symbol"]))
    return results


def rank(results, keys):
    winners = [r for r in results if r["passed"]]
    for r in winners:
        r["score"], r["rank_parts"] = 0.0, {}
    if not keys or not winners:
        for r in winners:
            r["score"] = None
        return
    for k in keys:
        m, desc = k["metric"], k.get("order", "desc") == "desc"
        vals = [(r, r["metrics"].get(m)) for r in winners]
        vals = [(r, v) for r, v in vals if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if not vals:
            continue
        ordered = sorted(v for _, v in vals)
        n = len(ordered)
        for r, v in vals:
            below = sum(1 for x in ordered if x < v)
            equal = sum(1 for x in ordered if x == v)
            pos = (below + (equal - 1) / 2.0) / (n - 1) if n > 1 else 1.0
            r["rank_parts"][m] = round(pos if desc else 1.0 - pos, 3)
    weights = {k["metric"]: float(k.get("weight", 1)) for k in keys}
    for r in winners:
        parts = r["rank_parts"]
        total = sum(weights[m] for m in parts)
        r["score"] = round(sum(parts[m] * weights[m] for m in parts) / total, 3) if total else None
        r["rank_gaps"] = [k["metric"] for k in keys if k["metric"] not in parts]


# ---------------------------------------------------------------- output

def render(results, spec, top=None, prices_as_of=None, unmatched=None):
    name = spec.get("name") or "screen"
    passed = [r for r in results if r["passed"]]
    out = ["%s: %d of %d companies pass." % (name, len(passed), len(results))]
    if prices_as_of:
        out.append("Prices as of %s." % prices_as_of)
    if unmatched:
        out.append("Not in the industry list: %s." % ", ".join(unmatched))
    out.append("")
    shown = passed[:top] if top else passed
    for i, r in enumerate(shown, 1):
        score = "" if r.get("score") is None else "  score %.2f" % r["score"]
        when = r["metrics"].get("period_end")
        out.append("%2d. PASS %-10s %s%s%s" % (i, r["symbol"], (r.get("name") or "")[:36], score,
                                              "  (results to %s)" % when if when else ""))
        for why in r["passes"]:
            out.append("        ok    %s" % why)
        for why in r["skipped"]:
            out.append("        skip  %s" % why)
        if r.get("rank_gaps"):
            out.append("        not ranked on: %s" % ", ".join(r["rank_gaps"]))
    if top and len(passed) > top:
        out.append("    ... %d more pass" % (len(passed) - top))
    failed = [r for r in results if not r["passed"]]
    if failed:
        out.append("")
        for r in failed:
            out.append("    FAIL %-10s %s" % (r["symbol"], "; ".join(r["fails"])))
    out.append("")
    out.append("A screen is a filter on reported numbers, not a recommendation and not investment advice "
               "(consult a SEBI-registered adviser). Read the results (/trader-analyst) before anything goes "
               "near /trader-budget.")
    return "\n".join(out) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("metrics", help="metrics JSON or CSV (trader/metrics.json)")
    ap.add_argument("--rules", default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                    "rules.example.json"))
    ap.add_argument("--prices", help="trader/prices.json, adds price, pe and earnings_yield")
    ap.add_argument("--industries", metavar="nifty500|nifty50|FILE",
                    help="join industry and name from NSE's index constituents CSV")
    ap.add_argument("--top", type=int, help="show only the N best that pass")
    ap.add_argument("--out", help="write the shortlist JSON here (trader/shortlist.json)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        spec = load_rules(args.rules)
        companies = load_metrics(args.metrics)
        unmatched = add_industries(companies, load_industries(args.industries)) if args.industries else None
        prices_as_of = add_prices(companies, args.prices) if args.prices else None
    except (ScreenError, OSError) as exc:
        print("screen: %s" % exc, file=sys.stderr)
        return 2
    results = screen(companies, spec)
    top = args.top or spec.get("top")
    passed = [r for r in results if r["passed"]]
    shortlist = {
        "name": spec.get("name"), "rules": spec.get("rules", []), "rank": spec.get("rank", []),
        "prices_as_of": prices_as_of,
        "industries": args.industries, "not_in_industry_list": unmatched or [],
        "passed": [{"symbol": r["symbol"], "name": r.get("name"), "industry": r["metrics"].get("industry"),
                    "period_end": r["metrics"].get("period_end"), "score": r.get("score"),
                    "why": r["passes"], "skipped": r["skipped"]}
                   for r in (passed[:top] if top else passed)],
        "failed": [{"symbol": r["symbol"], "why": r["fails"]} for r in results if not r["passed"]],
        "note": "A filter on reported numbers, not a recommendation and not investment advice.",
    }
    if args.json:
        print(json.dumps(shortlist, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(results, spec, top, prices_as_of, unmatched))
    if args.out:
        folder = os.path.dirname(args.out)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(shortlist, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        if not args.json:
            print("wrote %s" % args.out)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
