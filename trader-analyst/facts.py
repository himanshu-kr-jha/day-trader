#!/usr/bin/env python3
"""Earnings reader for trader-analyst. Standard library only.

Pulls an NSE company's reported quarterly numbers from Yahoo Finance's
fundamentals timeseries for <SYMBOL>.NS (INR) and lays out what changed,
quarter by quarter: revenue, gross, operating and net margins, net income,
diluted and basic EPS, growth on the quarter before (QoQ) and on the same
quarter a year earlier (YoY), and the trailing twelve months.

    python3 facts.py RELIANCE
    python3 facts.py TCS INFY --quarters 5
    python3 facts.py RELIANCE --json
    python3 facts.py RELIANCE TCS INFY HDFCBANK --metrics trader/metrics.json
    python3 facts.py RELIANCE --board        # upcoming board meetings (results dates)

Sources (no key, no sign-up):
  https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/<SYM>.NS
      ?type=quarterlyTotalRevenue,quarterlyGrossProfit,quarterlyOperatingIncome,
       quarterlyNetIncome,quarterlyDilutedEPS,quarterlyBasicEPS   (about 5 quarters, INR)
  https://query2.finance.yahoo.com/v8/finance/chart/<SYM>.NS      company name only
  https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml  with --board

How the quarters are read:
  - Indian companies report quarters ending June, September, December and
    March (financial year April to March): June is Q1, March is Q4 of the FY
    named after the year it ends in (quarter ending 2026-09-30 = Q2 FY27).
  - SEBI LODR (Regulation 33): quarterly results within 45 days of the
    quarter end, the annual (Q4) results within 60 days.
  - QoQ compares with the quarter just before (only if it is in the data).
    YoY compares with the quarter ending a year earlier. Yahoo's series often
    skips a quarter; a missing comparison is shown as "-" and named in a NOTE,
    never filled in.
  - TTM sums the latest four quarters only when they are consecutive.
  - Amounts are shown in rupees crore (1 crore = 10,000,000 = 1e7).
    Banks and NBFCs have no gross profit: blank, not zero.

--metrics FILE merges one row per symbol into a JSON file (TTM revenue, net
income and EPS in plain rupees, latest margins and growth). Offline:
--offline DIR (repeatable) reads <SYM>.NS-fundamentals.json, <SYM>.NS-1d-1y.json
and Board_Meetings.xml from DIR instead of the network. The tests use it.

Numbers only: this tool never says whether a stock is a buy.
"""

import argparse
import datetime as _dt
import http.client
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal

FUND_URL = ("https://%s/ws/fundamentals-timeseries/v1/finance/timeseries/%s"
            "?type=%s&period1=%d&period2=%d")
CHART_URL = "https://%s/v8/finance/chart/%s?range=1d&interval=1d"
HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
BOARD_URL = "https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml"
UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
NSE_UA = "day-trader-skill/2.0"
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
CRORE = 1e7

TYPES = {
    "revenue": "quarterlyTotalRevenue",
    "gross_profit": "quarterlyGrossProfit",
    "operating_income": "quarterlyOperatingIncome",
    "net_income": "quarterlyNetIncome",
    "eps_diluted": "quarterlyDilutedEPS",
    "eps_basic": "quarterlyBasicEPS",
}
ANNUAL = {k: "annual" + v[len("quarterly"):] for k, v in TYPES.items()}
FLOWS = ("revenue", "gross_profit", "operating_income", "net_income")
STALE_DAYS = 150


class FactsError(Exception):
    pass


def yahoo_symbol(symbol):
    """RELIANCE -> RELIANCE.NS, M&M -> M%26M.NS (URL-encoded)."""
    return urllib.parse.quote(symbol.strip().upper() + ".NS", safe=".-")


def _connect_ipv4_first(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None, *args, **kw):
    """socket.create_connection, but IPv4 addresses first. Where IPv6 has no route,
    trying a host's IPv6 addresses first costs a full timeout per request."""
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


_urlopen = urllib.request.build_opener(_IPv4FirstHandler()).open


class Fetcher(object):
    def __init__(self, offline=None):
        if isinstance(offline, str):
            offline = [offline]
        self.offline = list(offline or [])

    def _offline(self, name):
        for d in self.offline:
            path = os.path.join(d, name)
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    return fh.read()
        raise FactsError("offline: no file %s in %s" % (name, ", ".join(self.offline)))

    def get(self, urls, name, ua=UA, timeout=20, tries=1):
        if self.offline:
            return self._offline(name)
        last = None
        for url in urls:
            for _ in range(tries):
                req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
                try:
                    with _urlopen(req, timeout=timeout) as resp:
                        return resp.read()
                except urllib.error.HTTPError as exc:
                    last = "HTTP %s for %s" % (exc.code, url)
                    if exc.code == 404:
                        break
                except (urllib.error.URLError, OSError) as exc:
                    last = "could not reach %s: %s" % (url, getattr(exc, "reason", exc))
        raise FactsError(last or "no answer")


# ---------------------------------------------------------------- facts

def _date(s):
    return _dt.date.fromisoformat(s)


def parse_timeseries(data, annual=False):
    """({end: {key: value}}, currency) from a fundamentals-timeseries response.

    Nearly every NSE company reports in INR; a few (Infosys, for one) are
    carried by Yahoo in USD. The currency is returned, never converted.
    annual=True reads the annual (12-month, financial year) series instead."""
    if isinstance(data, (bytes, str)):
        data = json.loads(data)
    ts = (data or {}).get("timeseries") or {}
    if ts.get("error"):
        raise FactsError("Yahoo: %s" % ts["error"])
    back = {v: k for k, v in (ANNUAL if annual else TYPES).items()}
    period = "12M" if annual else "3M"
    out, currency = {}, set()
    for r in ts.get("result") or []:
        t = ((r.get("meta") or {}).get("type") or [None])[0]
        key = back.get(t)
        if not key:
            continue
        for v in r.get(t) or []:
            if not v or v.get("periodType") not in (None, period):
                continue
            raw = (v.get("reportedValue") or {}).get("raw")
            if raw is None or not v.get("asOfDate"):
                continue
            out.setdefault(v["asOfDate"], {})[key] = raw
            if v.get("currencyCode"):
                currency.add(v["currencyCode"])
    if len(currency) > 1:
        raise FactsError("Yahoo mixed currencies (%s) in one series" % ", ".join(sorted(currency)))
    return out, (currency.pop() if currency else "INR")


def fiscal_label(end):
    """Indian FY (April-March): 2026-09-30 -> 'Q2 FY27', 2026-03-31 -> 'Q4 FY26'."""
    d = _date(end)
    q = {6: 1, 9: 2, 12: 3, 3: 4}.get(d.month)
    if not q:
        return ""
    fy = d.year + 1 if d.month >= 4 else d.year
    return "Q%d FY%02d" % (q, fy % 100)


def _month_end(year, month):
    nxt = _dt.date(year + (month == 12), month % 12 + 1, 1)
    return nxt - _dt.timedelta(days=1)


def next_quarter_end(end):
    d = _date(end)
    m = d.month + 3
    y = d.year + (m > 12)
    m = (m - 1) % 12 + 1
    return _month_end(y, m).isoformat()


def results_due(end):
    """SEBI LODR Reg 33: 45 days after a quarter end, 60 after the March year end."""
    d = _date(end)
    return (d + _dt.timedelta(days=60 if d.month == 3 else 45)).isoformat()


def _match(ends, end, days, slack):
    target = _date(end) - _dt.timedelta(days=days)
    best = None
    for e in ends:
        gap = abs((_date(e) - target).days)
        if gap <= slack and (best is None or gap < best[0]):
            best = (gap, e)
    return best[1] if best else None


def pct(a, b):
    if a is None or b in (None, 0):
        return None
    return round(100.0 * (a - b) / abs(b), 1)


def margin(part, whole):
    if part is None or not whole:
        return None
    return round(100.0 * part / whole, 1)


def fy_quarters(fy_end):
    """The four quarter ends inside a financial year ending fy_end, oldest first."""
    q = [fy_end]
    for _ in range(3):
        d = _date(q[0])
        m, y = d.month - 3, d.year
        if m < 1:
            m, y = m + 12, y - 1
        q.insert(0, _month_end(y, m).isoformat())
    return q


def derive_missing(series, annual):
    """Fill a quarter Yahoo skipped as the financial year minus the other three,
    per figure, only when exactly one quarter of that year lacks it. EPS is never
    derived (share counts change). Yahoo's annual and quarterly figures are not
    always defined alike (RELIANCE's annual gross profit is not the sum of its
    quarters), so a derived figure is kept only if it looks like its siblings:
    revenue within 0.6x-1.6x of the other quarters' average, a margin within 5
    points of the other quarters' range. Returns (new series, {end: [keys]})."""
    out = {e: dict(v) for e, v in series.items()}
    derived = {}
    for fy_end, fy in sorted((annual or {}).items()):
        if _date(fy_end).month != 3:
            continue
        qs = fy_quarters(fy_end)
        for key in FLOWS:
            if fy.get(key) is None:
                continue
            missing = [q for q in qs if out.get(q, {}).get(key) is None]
            if len(missing) != 1:
                continue
            others = [q for q in qs if q != missing[0]]
            value = fy[key] - sum(out[q][key] for q in others)
            if key == "revenue":
                avg = sum(out[q][key] for q in others) / 3.0
                if not avg or not 0.6 <= value / avg <= 1.6:
                    continue
            else:
                rev = out.get(missing[0], {}).get("revenue")
                ms = [100.0 * out[q][key] / out[q]["revenue"] for q in others
                      if out[q].get("revenue")]
                if not rev or len(ms) != 3 or not \
                        min(ms) - 5 <= 100.0 * value / rev <= max(ms) + 5:
                    continue
            out.setdefault(missing[0], {})[key] = value
            derived.setdefault(missing[0], []).append(key)
    return out, derived


def financial_years(annual):
    """FY rows newest first, each with growth on the year before."""
    ends = sorted((e for e in (annual or {}) if annual[e].get("revenue") is not None
                   or annual[e].get("net_income") is not None), reverse=True)
    out = []
    for i, end in enumerate(ends):
        v = annual[end]
        p = annual[ends[i + 1]] if i + 1 < len(ends) and \
            330 <= (_date(end) - _date(ends[i + 1])).days <= 400 else {}
        d = _date(end)
        label = "FY%02d" % ((d.year if d.month <= 3 else d.year + 1) % 100)
        out.append({"end": end, "fiscal": label, "revenue": v.get("revenue"),
                    "operating_income": v.get("operating_income"),
                    "net_income": v.get("net_income"), "eps_diluted": v.get("eps_diluted"),
                    "operating_margin": margin(v.get("operating_income"), v.get("revenue")),
                    "net_margin": margin(v.get("net_income"), v.get("revenue")),
                    "revenue_growth": pct(v.get("revenue"), p.get("revenue")),
                    "net_income_growth": pct(v.get("net_income"), p.get("net_income")),
                    "eps_growth": pct(v.get("eps_diluted"), p.get("eps_diluted"))})
    return out


def analyse(series, quarters=5, name=None, symbol=None, currency="INR", annual=None):
    """Every number in the report, as a dict. series is parse_timeseries() output,
    annual the parse_timeseries(..., annual=True) output (optional)."""
    series, derived = derive_missing(series, annual)
    ends_all = sorted((e for e, v in series.items()
                       if v.get("revenue") is not None or v.get("net_income") is not None),
                      reverse=True)
    if not ends_all:
        raise FactsError("no quarterly revenue or net income in Yahoo's fundamentals")
    rows = []
    for end in ends_all[:quarters]:
        v = series[end]
        prev = _match(ends_all, end, 91, 12)
        yago = _match(ends_all, end, 365, 10)
        p, y = series.get(prev, {}), series.get(yago, {})
        r = v.get("revenue")
        rows.append({
            "end": end, "fiscal": fiscal_label(end), "derived": derived.get(end, []),
            "revenue": r, "gross_profit": v.get("gross_profit"),
            "operating_income": v.get("operating_income"), "net_income": v.get("net_income"),
            "eps_diluted": v.get("eps_diluted"), "eps_basic": v.get("eps_basic"),
            "gross_margin": margin(v.get("gross_profit"), r),
            "operating_margin": margin(v.get("operating_income"), r),
            "net_margin": margin(v.get("net_income"), r),
            "prev_end": prev, "year_ago_end": yago,
            "revenue_qoq": pct(r, p.get("revenue")),
            "net_income_qoq": pct(v.get("net_income"), p.get("net_income")),
            "eps_qoq": pct(v.get("eps_diluted"), p.get("eps_diluted")),
            "revenue_yoy": pct(r, y.get("revenue")),
            "net_income_yoy": pct(v.get("net_income"), y.get("net_income")),
            "eps_yoy": pct(v.get("eps_diluted"), y.get("eps_diluted")),
        })
    ttm = {}
    last4 = sorted(ends_all)[-4:]
    consecutive = len(last4) == 4 and all(
        80 <= (_date(b) - _date(a)).days <= 100 for a, b in zip(last4, last4[1:]))
    if consecutive:
        for key in ("revenue", "net_income", "eps_diluted", "eps_basic"):
            vals = [series[e].get(key) for e in last4]
            if all(x is not None for x in vals):
                ttm[key] = round(sum(vals), 2) if key.startswith("eps") else sum(vals)
        ttm["from"], ttm["to"] = last4[0], last4[-1]
    gaps = []
    asc = sorted(ends_all)
    for a, b in zip(asc, asc[1:]):
        e = next_quarter_end(a)
        while e < b:
            gaps.append(e)
            e = next_quarter_end(e)
    latest = series[ends_all[0]]
    missing = [k for k in ("revenue", "gross_profit", "operating_income", "net_income",
                           "eps_diluted") if latest.get(k) is None]
    ttm_derived = sorted(e for e in last4 if e in derived) if consecutive else []
    return {"entity": name, "symbol": symbol, "currency": currency, "rows": rows, "ttm": ttm,
            "gaps": gaps, "latest": ends_all[0], "derived": dict(sorted(derived.items())),
            "ttm_derived": ttm_derived, "missing": missing,
            "years": financial_years(annual)}


def notes(result, today=None):
    """Plain warnings: gaps in Yahoo's series, data that lags the results calendar."""
    today = today or _dt.datetime.now(IST).date()
    out = []
    rows = result["rows"]
    if result.get("gaps"):
        out.append("Yahoo's series has no figures for the quarter(s) ending %s. Comparisons "
                   "that need them are blank; read the company's results filing for them."
                   % ", ".join(result["gaps"]))
    for end, keys in sorted((result.get("derived") or {}).items()):
        out.append("Yahoo has no %s for the quarter ending %s; %s derived as the financial "
                   "year minus the other three quarters (marked 'derived'; EPS is not derived)."
                   % (", ".join(k.replace("_", " ") for k in keys), end,
                      "it is" if len(keys) == 1 else "they are"))
    if result.get("missing"):
        out.append("Yahoo has no %s for the latest quarter%s." % (
            ", ".join(k.replace("_", " ") for k in result["missing"]),
            " (banks and NBFCs do not report gross or operating profit)"
            if set(result["missing"]) <= {"gross_profit", "operating_income"} else ""))
    if rows and rows[0]["year_ago_end"] is None:
        out.append("No year-ago quarter in the data for %s, so its YoY growth is blank."
                   % rows[0]["end"])
    latest = result.get("latest")
    if latest:
        nxt = next_quarter_end(latest)
        due = results_due(nxt)
        age = (today - _date(latest)).days
        if today.isoformat() > due or age > STALE_DAYS:
            out.append("STALE: Yahoo's quarterly figures stop at %s (%d days ago), but results "
                       "for the quarter ending %s were due by %s (SEBI LODR). Read the company's "
                       "results announcement on NSE before relying on this table."
                       % (latest, age, nxt, due))
            years = result.get("years") or []
            if years and years[0]["end"] > latest:
                out.append("Yahoo's annual figures run to %s (%s), later than the quarters: "
                           "use the financial-year lines for the latest picture."
                           % (years[0]["end"], years[0]["fiscal"]))
        else:
            out.append("Next results: those for the quarter ending %s (%s) are due by %s (SEBI LODR: 45 "
                       "days, 60 for the March year end). Check the board meeting date with "
                       "--board." % (nxt, fiscal_label(nxt), due))
    return out


def inr_group(n):
    """Indian digit grouping of an integer: 1234567 -> '12,34,567'."""
    s = str(abs(int(n)))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts + [tail])
    return ("-" if int(n) < 0 else "") + s


def crore(v, places=None):
    """Rupees -> crore text: 3306010000000 -> '3,30,601'; small values keep 2 decimals."""
    if v is None:
        return "-"
    c = Decimal(str(v)) / Decimal(10 ** 7)
    if places is None:
        places = 0 if abs(c) >= 1000 else 2
    q = c.quantize(Decimal(1).scaleb(-places), ROUND_HALF_UP)
    whole, _, frac = ("%.*f" % (places, abs(q))).partition(".")
    return ("-" if q < 0 else "") + inr_group(int(whole)) + ("." + frac if frac else "")


def rupees(v):
    if v is None:
        return "n/a"
    q = Decimal(str(v)).quantize(Decimal("0.01"), ROUND_HALF_UP)
    whole, _, frac = ("%.2f" % abs(q)).partition(".")
    return "%s₹%s.%s" % ("-" if q < 0 else "", inr_group(int(whole)), frac)


def amount(v, currency="INR", places=None):
    """Table figure: rupees crore for INR, millions for any other currency."""
    if v is None:
        return "-"
    if currency == "INR":
        return crore(v, places)
    return "{:,.0f}".format(v / 1e6)


def money(v, currency="INR"):
    if v is None:
        return "n/a"
    if currency == "INR":
        return "₹%s crore" % crore(v)
    return "%s %s million" % (currency, "{:,.0f}".format(v / 1e6))


def per_share(v, currency="INR"):
    if v is None:
        return "n/a"
    return rupees(v) if currency == "INR" else "%s %.2f" % (currency, v)


def changes(result):
    """Plain sentences: what changed in the latest quarter."""
    rows = result["rows"]
    if not rows:
        return []
    cur = rows[0]
    prev = rows[1] if len(rows) > 1 and rows[1]["end"] == cur.get("prev_end") else None
    out = []

    ccy = result.get("currency") or "INR"

    def cr(v):
        return money(v, ccy)

    label = "Quarter ending %s%s" % (cur["end"], " (%s)" % cur["fiscal"] if cur["fiscal"] else "")
    line = "%s: revenue %s" % (label, cr(cur["revenue"]))
    if cur["revenue_yoy"] is not None:
        line += " (%+.1f%% YoY" % cur["revenue_yoy"]
        line += ", %+.1f%% QoQ)" % cur["revenue_qoq"] if cur["revenue_qoq"] is not None else ")"
    elif cur["revenue_qoq"] is not None:
        line += " (%+.1f%% QoQ; no year-ago quarter in the data)" % cur["revenue_qoq"]
    line += ", net income %s" % cr(cur["net_income"])
    if cur["net_income_yoy"] is not None:
        line += " (%+.1f%% YoY)" % cur["net_income_yoy"]
    elif cur["net_income_qoq"] is not None:
        line += " (%+.1f%% QoQ)" % cur["net_income_qoq"]
    if cur["eps_diluted"] is not None:
        line += ", diluted EPS %s" % per_share(cur["eps_diluted"], ccy)
        if cur["eps_yoy"] is not None:
            line += " (%+.1f%% YoY)" % cur["eps_yoy"]
        elif cur["eps_qoq"] is not None:
            line += " (%+.1f%% QoQ)" % cur["eps_qoq"]
    out.append(line + ".")
    if cur.get("year_ago_end") in (result.get("derived") or {}) and cur["revenue_yoy"] is not None:
        out.append("The year-ago quarter (%s) is derived from the annual figures, so treat the "
                   "YoY growth as approximate." % cur["year_ago_end"])
    for key, name in (("gross_margin", "Gross margin"), ("operating_margin", "Operating margin"),
                      ("net_margin", "Net margin")):
        if cur[key] is None:
            continue
        s = "%s %.1f%%" % (name, cur[key])
        if prev and prev[key] is not None:
            s += " (%+.1f points vs the quarter before)" % (cur[key] - prev[key])
        out.append(s + ".")
    if cur["net_income"] is not None and cur["operating_income"] is not None \
            and cur["net_income"] > cur["operating_income"]:
        out.append("Net income is above operating income: it includes other income or gains "
                   "outside the business (investments, tax items, exceptional items). Check the "
                   "results filing before reading it as growth.")
    if cur["revenue_qoq"] is not None:
        out.append("Revenue %+.1f%% vs the quarter before (many businesses are seasonal: "
                   "compare with a year earlier first)." % cur["revenue_qoq"])
    return out


# ---------------------------------------------------------------- board meetings

def _norm(name):
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\blimited\b", "ltd", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def board_meetings(xml_bytes, symbol=None, name=None):
    """Items of NSE's Board_Meetings RSS, for one company if symbol/name given.

    Each: company, symbol (when the item names it), meeting (YYYY-MM-DD),
    purpose, results (True when the purpose mentions financial results),
    link, published."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise FactsError("Board_Meetings feed is not valid XML: %s" % exc)
    out, seen = [], set()
    sym = (symbol or "").upper()
    for it in root.iter("item"):
        title = (it.findtext("title") or "").strip()
        link = (it.findtext("link") or "").strip()
        desc = " ".join((it.findtext("description") or "").split())
        key = (title, link, desc)
        if key in seen:
            continue
        seen.add(key)
        m = re.search(r"\|\s*Meeting Date:\s*(\d{1,2}-[A-Za-z]{3}-\d{4})", desc)
        meeting = None
        if m:
            try:
                meeting = _dt.datetime.strptime(m.group(1), "%d-%b-%Y").date().isoformat()
            except ValueError:
                meeting = None
        purpose = re.sub(r"\s*\|\s*Meeting Date:.*$", "", desc)
        named = None
        pm = re.match(r"^([A-Z0-9&\-]+)\s*:", purpose)
        if pm:
            named = pm.group(1)
        else:
            base = os.path.basename(urllib.parse.urlparse(link).path)
            if "_" in base and re.match(r"^[A-Z0-9&\-]+$", base.split("_")[0]):
                named = base.split("_")[0]
        if sym or name:
            hit = (sym and named == sym) or (name and _norm(title) == _norm(name))
            if not hit:
                continue
        out.append({"company": title, "symbol": named, "meeting": meeting, "purpose": purpose,
                    "results": bool(re.search(r"financial\s+results?", desc, re.I)),
                    "link": link, "published": (it.findtext("pubDate") or "").strip()})
    out.sort(key=lambda r: r["meeting"] or "")
    return out


# ---------------------------------------------------------------- output

def _p(v):
    return "-" if v is None else "%+.1f%%" % v if v else "0.0%"


def _pm(v):
    return "-" if v is None else "%.1f%%" % v


def _eps(v):
    return "-" if v is None else "%.2f" % v


def render(symbol, result, today=None, board=None):
    title = "%s (%s)" % (result["entity"], symbol) if result.get("entity") else symbol
    ccy = result.get("currency") or "INR"
    units = ("Rupees crore except EPS (rupees)" if ccy == "INR" else
             "%s millions except EPS (%s): Yahoo carries this company's figures in %s, "
             "not rupees" % (ccy, ccy, ccy))
    out = ["%s. %s. Source: Yahoo Finance fundamentals for %s."
           % (title, units, yahoo_symbol(symbol).replace("%26", "&")), ""]
    out.append("%-11s %-8s %10s %7s %7s %6s %6s %6s %9s %7s %7s %7s" % (
        "quarter end", "fiscal", "revenue", "QoQ", "YoY", "gross", "oper", "net",
        "net inc", "EPS dil", "EPS bas", "EPS YoY"))
    for r in result["rows"]:
        out.append("%-11s %-8s %10s %7s %7s %6s %6s %6s %9s %7s %7s %7s" % (
            r["end"], r["fiscal"], amount(r["revenue"], ccy, 0), _p(r["revenue_qoq"]),
            _p(r["revenue_yoy"]), _pm(r["gross_margin"]), _pm(r["operating_margin"]),
            _pm(r["net_margin"]), amount(r["net_income"], ccy, 0), _eps(r["eps_diluted"]),
            _eps(r["eps_basic"]), _p(r["eps_yoy"])) + ("  derived" if r.get("derived") else ""))
    if result.get("years"):
        out.append("")
        out.append("%-11s %-8s %10s %7s %6s %6s %9s %7s %7s" % (
            "year end", "fiscal", "revenue", "growth", "oper", "net", "net inc", "EPS dil",
            "EPS gr"))
        for y in result["years"]:
            out.append("%-11s %-8s %10s %7s %6s %6s %9s %7s %7s" % (
                y["end"], y["fiscal"], amount(y["revenue"], ccy, 0), _p(y["revenue_growth"]),
                _pm(y["operating_margin"]), _pm(y["net_margin"]), amount(y["net_income"], ccy, 0),
                _eps(y["eps_diluted"]), _p(y["eps_growth"])))
    t = result["ttm"]
    if t:
        out.append("")
        out.append("Last 4 quarters (%s to %s): revenue %s, net income %s, diluted EPS %s." % (
            t["from"], t["to"],
            money(t.get("revenue"), ccy) if t.get("revenue") is not None else "-",
            money(t.get("net_income"), ccy) if t.get("net_income") is not None else "-",
            per_share(t["eps_diluted"], ccy) if t.get("eps_diluted") is not None else "-")
            + (" Includes derived %s." % ", ".join(result["ttm_derived"])
               if result.get("ttm_derived") else ""))
    elif len(result["rows"]) >= 4:
        out.append("")
        out.append("No trailing twelve months: the latest four quarters are not consecutive.")
    out.append("")
    out.append("What changed:")
    for line in changes(result):
        out.append("  - " + line)
    for n in notes(result, today):
        out.append("")
        out.append(n if n.startswith("STALE") else "NOTE: " + n)
    if board is not None:
        out.append("")
        if board:
            out.append("Board meetings in NSE's Board_Meetings feed:")
            for b in board:
                out.append("  - %s %s: %s%s  %s" % (
                    b["meeting"] or "?", b["company"], b["purpose"][:160],
                    "  [FINANCIAL RESULTS]" if b["results"] else "", b["link"]))
        else:
            out.append("No board meeting for %s in NSE's Board_Meetings feed right now (the feed "
                       "only holds the latest intimations)." % symbol)
    return "\n".join(out) + "\n"


def is_stale(result, today=None):
    today = today or _dt.datetime.now(IST).date()
    latest = result.get("latest")
    if not latest:
        return True
    return (today.isoformat() > results_due(next_quarter_end(latest))
            or (today - _date(latest)).days > STALE_DAYS)


def metrics_row(symbol, result, today=None):
    rows = result["rows"]
    cur = rows[0] if rows else {}
    t = result["ttm"]
    fy = (result.get("years") or [{}])[0]
    return {"ticker": symbol, "name": result.get("entity"), "yahoo_symbol": symbol + ".NS",
            "currency": result.get("currency") or "INR", "period_end": cur.get("end"), "fiscal": cur.get("fiscal"),
            "revenue_ttm": t.get("revenue"), "net_income_ttm": t.get("net_income"),
            "eps_ttm": t.get("eps_diluted"),
            "revenue_growth_yoy": cur.get("revenue_yoy"), "eps_growth_yoy": cur.get("eps_yoy"),
            "net_income_growth_yoy": cur.get("net_income_yoy"),
            "revenue_growth_qoq": cur.get("revenue_qoq"),
            "gross_margin": cur.get("gross_margin"), "operating_margin": cur.get("operating_margin"),
            "net_margin": cur.get("net_margin"),
            "next_results_due": results_due(next_quarter_end(cur["end"])) if cur else None,
            "fy_end": fy.get("end"), "fiscal_year": fy.get("fiscal"),
            "revenue_fy": fy.get("revenue"), "net_income_fy": fy.get("net_income"),
            "eps_fy": fy.get("eps_diluted"), "revenue_growth_fy": fy.get("revenue_growth"),
            "net_income_growth_fy": fy.get("net_income_growth"),
            "eps_growth_fy": fy.get("eps_growth"),
            "stale": is_stale(result, today), "missing": result.get("missing", []),
            "derived_quarters": sorted(result.get("derived") or {}),
            "source": "Yahoo Finance fundamentals timeseries"}


def fetch_series(fetcher, symbol, today=None):
    ysym = yahoo_symbol(symbol)
    now = int(time.time())
    p1 = now - 800 * 86400
    types = ",".join(list(TYPES.values()) + list(ANNUAL.values()))
    urls = [FUND_URL % (h, ysym, types, p1, now) for h in HOSTS]
    data = fetcher.get(urls, "%s.NS-fundamentals.json" % symbol)
    try:
        doc = json.loads(data.decode("utf-8"))
    except ValueError:
        raise FactsError("Yahoo's fundamentals answer was not JSON")
    q, ccy = parse_timeseries(doc)
    a, accy = parse_timeseries(doc, annual=True)
    if q and a and accy != ccy:
        raise FactsError("Yahoo's quarterly (%s) and annual (%s) currencies differ" % (ccy, accy))
    return q, a, (ccy if q else accy)


def fetch_name(fetcher, symbol):
    try:
        data = fetcher.get([CHART_URL % (h, yahoo_symbol(symbol)) for h in HOSTS],
                           "%s.NS-1d-1y.json" % symbol)
        meta = json.loads(data.decode("utf-8"))["chart"]["result"][0]["meta"]
        return meta.get("longName") or meta.get("shortName")
    except (FactsError, ValueError, KeyError, IndexError, TypeError):
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("symbols", nargs="*", help="NSE symbols, e.g. RELIANCE TCS M&M")
    ap.add_argument("--quarters", type=int, default=5)
    ap.add_argument("--board", action="store_true",
                    help="also list the company's board meetings from NSE's Board_Meetings RSS")
    ap.add_argument("--metrics", metavar="FILE", help="merge a row per symbol into this JSON")
    ap.add_argument("--today", help="YYYY-MM-DD (IST), for reproducible notes")
    ap.add_argument("--offline", metavar="DIR", action="append")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if not args.symbols:
        ap.print_help()
        return 2
    today = _dt.date.fromisoformat(args.today) if args.today else None
    fetcher = Fetcher(offline=args.offline)
    board_xml, board_err = None, None
    if args.board:
        try:
            board_xml = fetcher.get([BOARD_URL], "Board_Meetings.xml", ua=NSE_UA, tries=2)
        except FactsError as exc:
            board_err = "NSE archives did not answer for Board_Meetings.xml (%s)" % exc
            print("facts: " + board_err, file=sys.stderr)
    results, rows, failed = [], [], 0
    for s in args.symbols:
        sym = s.strip().upper()
        if sym.endswith(".NS"):
            sym = sym[:-3]
        try:
            series, annual, ccy = fetch_series(fetcher, sym)
            if not series:
                raise FactsError("Yahoo has no quarterly fundamentals for %s.NS (is it an NSE "
                                 "symbol? ETFs and some SME stocks have none)" % sym)
            name = fetch_name(fetcher, sym)
            result = analyse(series, quarters=args.quarters, name=name, symbol=sym, currency=ccy,
                             annual=annual)
            board = None
            if board_xml is not None:
                board = board_meetings(board_xml, sym, name)
        except FactsError as exc:
            print("facts: %s: %s" % (sym, exc), file=sys.stderr)
            failed += 1
            continue
        results.append({"symbol": sym, "result": result, "changes": changes(result),
                        "notes": notes(result, today), "board_meetings": board})
        rows.append(metrics_row(sym, result, today))
        if not args.json:
            sys.stdout.write(render(sym, result, today, board))
            sys.stdout.write("\n")
    if args.json:
        print(json.dumps(results, indent=2, ensure_ascii=False))
    if args.metrics and rows:
        existing = {}
        if os.path.isfile(args.metrics):
            with open(args.metrics, encoding="utf-8") as fh:
                existing = {r["ticker"]: r for r in json.load(fh).get("companies", [])}
        for r in rows:
            existing[r["ticker"]] = r
        folder = os.path.dirname(args.metrics)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.metrics, "w", encoding="utf-8") as fh:
            json.dump({"as_of": (today or _dt.datetime.now(IST).date()).isoformat(),
                       "companies": sorted(existing.values(), key=lambda r: r["ticker"])},
                      fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        if not args.json:
            print("wrote %s (%d companies)" % (args.metrics, len(existing)))
    return 0 if results and not failed else (1 if results else 2)


if __name__ == "__main__":
    sys.exit(main())
