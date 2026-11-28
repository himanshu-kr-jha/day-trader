#!/usr/bin/env python3
"""Smart-money disclosure tracker for trader-insider. Standard library only.

Reads the public "who bought or sold" disclosures NSE publishes and alerts once
per new item:

  - bulk deals  (a client's trades in one stock in one session adding up to
    more than 0.5% of the company's listed shares)
  - block deals (single trades of at least ₹25 crore in the separate
    block-deal windows; SEBI's 2023 framework)
  - SAST Regulation 29 disclosures (an acquirer reaching 5%, or a 5%+ holder
    whose holding changes by 2% or more)
  - SEBI PIT insider-trading disclosures (promoters, directors, designated
    employees) from NSE's Insider_Trading RSS, read from each item's XBRL file

    python3 insider.py deals                          # today's bulk + block deals
    python3 insider.py deals --side BUY --min-value 50000000
    python3 insider.py deals --client "radhakishan damani" --client jhunjhunwala
    python3 insider.py sast --symbol MEESHO
    python3 insider.py pit --category promoter --side BUY
    python3 insider.py new                            # everything not shown before
    python3 insider.py history --client "old bridge" --since 2026-11-01

Where the data comes from (plain GET, no login, no cookies):
  https://nsearchives.nseindia.com/content/equities/bulk.csv
  https://nsearchives.nseindia.com/content/equities/block.csv
  https://nsearchives.nseindia.com/content/RSS/Sast_Regulation29.xml
  https://nsearchives.nseindia.com/content/RSS/Insider_Trading.xml  (+ its XBRL links)
  https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv     (company name -> symbol)

bulk.csv and block.csv hold ONE session (the latest). Every run merges them into
trader/state/deals-history.json, so repeated runs build a record you can query
with `history`. `new` remembers what it has shown in trader/state/insider.json,
so each item alerts once. A feed whose newest item is old is reported as STALE
(NSE's Insider_Trading RSS stopped updating in May 2026), never as current.

Value is quantity x price in rupees (deals) or the disclosed value (PIT).
These are public disclosures, after the fact. They are not tips and not
inside information. Offline: --offline DIR (repeatable) reads the same file
names from DIR (XBRL files from DIR or DIR/xbrl). The tests use it.
"""

import argparse
import csv
import datetime as _dt
import io
import http.client
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal

BASE = "https://nsearchives.nseindia.com"
URLS = {
    "bulk.csv": BASE + "/content/equities/bulk.csv",
    "block.csv": BASE + "/content/equities/block.csv",
    "Sast_Regulation29.xml": BASE + "/content/RSS/Sast_Regulation29.xml",
    "Insider_Trading.xml": BASE + "/content/RSS/Insider_Trading.xml",
    "EQUITY_L.csv": BASE + "/content/equities/EQUITY_L.csv",
}
UA = "day-trader-skill/2.0"
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
STALE_DAYS = {"bulk": 4, "block": 4, "sast": 4, "pit": 7}
FIRST_RUN_DAYS = 7
KEEP_SEEN_DAYS = 120
SOURCES = ("bulk", "block", "sast", "pit")
LABEL = {"bulk": "BULK", "block": "BLOCK", "sast": "SAST 29", "pit": "INSIDER"}


class InsiderError(Exception):
    pass


def today_ist():
    return _dt.datetime.now(IST).date()


def inr_group(n):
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


def rupees(v, paise=False):
    """₹ with Indian grouping: 123456.5 -> '₹1,23,456.50' (paise=True) or '₹1,23,457'."""
    if v is None:
        return "n/a"
    q = Decimal(str(v)).quantize(Decimal("0.01") if paise else Decimal(1), ROUND_HALF_UP)
    whole, _, frac = (("%.2f" if paise else "%.0f") % abs(q)).partition(".")
    return "%s₹%s%s" % ("-" if q < 0 else "", inr_group(int(whole)), "." + frac if frac else "")


def crore(v):
    """Short form for big values: 1250000000 -> '₹125.0 crore'."""
    if v is None:
        return "n/a"
    c = Decimal(str(v)) / Decimal(10 ** 7)
    if abs(c) < 1:
        return rupees(v)
    q = c.quantize(Decimal("0.1"), ROUND_HALF_UP)
    whole, _, frac = ("%.1f" % abs(q)).partition(".")
    return "%s₹%s.%s crore" % ("-" if q < 0 else "", inr_group(int(whole)), frac)


# ---------------------------------------------------------------- fetching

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
    def __init__(self, offline=None, timeout=20):
        self.offline = list(offline or [])
        self.timeout = timeout

    def get(self, name, url=None):
        if self.offline:
            for d in self.offline:
                for path in (os.path.join(d, name), os.path.join(d, "xbrl", name)):
                    if os.path.isfile(path):
                        with open(path, "rb") as fh:
                            return fh.read()
            raise InsiderError("offline: no file %s in %s" % (name, ", ".join(self.offline)))
        url = url or URLS[name]
        last = None
        for _ in range(2):
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            try:
                with _urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                last = "HTTP %s" % exc.code
                if exc.code == 404:
                    break
            except (urllib.error.URLError, OSError) as exc:
                last = str(getattr(exc, "reason", exc))
        raise InsiderError("NSE archives did not answer for %s (%s). Try again in a minute, "
                           "or save the file from %s in a browser and pass --offline DIR."
                           % (name, last, url))


# ---------------------------------------------------------------- parsing

def _iso_day(s):
    """'27-NOV-2026' or '27-Nov-2026' -> '2026-11-27'."""
    try:
        return _dt.datetime.strptime((s or "").strip().title(), "%d-%b-%Y").date().isoformat()
    except ValueError:
        return None


def _iso_time(s):
    """RSS pubDate '27-Nov-2026 22:39' (IST) -> '2026-11-27T22:39'."""
    s = (s or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            return _dt.datetime.strptime(s, fmt).isoformat(timespec="minutes")
        except ValueError:
            pass
    return None


def _num(s):
    s = (s or "").replace(",", "").strip()
    try:
        return Decimal(s)
    except Exception:
        return None


def _plain(d):
    """Decimal -> int or float for JSON."""
    if d is None:
        return None
    return int(d) if d == d.to_integral_value() else float(d)


def parse_deals(data, kind):
    """Rows of bulk.csv / block.csv. Value = quantity x price, in rupees."""
    text = data.decode("utf-8-sig", "replace") if isinstance(data, bytes) else data
    reader = csv.reader(io.StringIO(text))
    header = next(reader, None)
    if not header:
        return []
    cols = [h.strip().lower() for h in header]

    def col(*names):
        for n in names:
            for i, c in enumerate(cols):
                if c.startswith(n):
                    return i
        return None

    ix = {"date": col("date"), "symbol": col("symbol"), "company": col("security name"),
          "client": col("client name"), "side": col("buy/sell", "buy / sell"),
          "qty": col("quantity"), "price": col("trade price", "price"), "remarks": col("remarks")}
    if ix["symbol"] is None or ix["qty"] is None:
        raise InsiderError("%s.csv has unexpected columns: %s" % (kind, ", ".join(header)))
    out = []
    for rec in reader:
        if not rec or len(rec) <= ix["qty"] or not rec[ix["symbol"]].strip():
            continue
        g = lambda k: rec[ix[k]].strip() if ix[k] is not None and ix[k] < len(rec) else ""
        qty, price = _num(g("qty")), _num(g("price"))
        value = (qty * price).quantize(Decimal("0.01")) if qty is not None and price is not None else None
        remarks = g("remarks")
        row = {"source": kind, "date": _iso_day(g("date")), "symbol": g("symbol").upper(),
               "company": g("company"), "name": " ".join(g("client").split()),
               "side": g("side").upper() or None, "qty": _plain(qty), "price": _plain(price),
               "value": _plain(value), "remarks": None if remarks in ("", "-") else remarks,
               "link": URLS["%s.csv" % kind]}
        row["id"] = "%s|%s|%s|%s|%s|%s|%s" % (kind, row["date"], row["symbol"], row["name"],
                                             row["side"], g("qty"), g("price"))
        out.append(row)
    return out


def drop_block_dupes(rows):
    """A block deal that is also over 0.5% of the company shows in bulk.csv too.
    Keep the block row (marked in_bulk) and drop its bulk copy, so totals count it once."""
    key = lambda r: (r.get("date"), r.get("symbol"), _norm(r.get("name")), r.get("side"),
                     r.get("qty"), r.get("price"))
    blocks = {key(r): r for r in rows if r["source"] == "block"}
    out = []
    for r in rows:
        if r["source"] == "bulk" and key(r) in blocks:
            blocks[key(r)]["in_bulk"] = True
            continue
        out.append(r)
    return out


def _norm(name):
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\blimited\b", "ltd", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def parse_equity_list(data):
    """({normalised company name: symbol}, {symbols}) from EQUITY_L.csv."""
    text = data.decode("utf-8-sig", "replace") if isinstance(data, bytes) else data
    names, symbols = {}, set()
    reader = csv.reader(io.StringIO(text))
    next(reader, None)
    for rec in reader:
        if len(rec) >= 2 and rec[0].strip():
            sym = rec[0].strip().upper()
            symbols.add(sym)
            names.setdefault(_norm(rec[1]), sym)
    return names, symbols


def symbol_for(company, link, names, symbols):
    base = os.path.basename(urllib.parse.urlparse(link or "").path)
    prefix = base.split("_")[0].upper() if "_" in base else ""
    if prefix and prefix in symbols:
        return prefix
    return names.get(_norm(company))


def parse_rss(data):
    """[{title, link, description, published}] with exact duplicates removed."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise InsiderError("RSS is not valid XML: %s" % exc)
    out, seen = [], set()
    for it in root.iter("item"):
        rec = {"title": " ".join((it.findtext("title") or "").split()),
               "link": (it.findtext("link") or "").strip(),
               "description": " ".join((it.findtext("description") or "").split()),
               "published": _iso_time(it.findtext("pubDate"))}
        key = (rec["title"], rec["link"], rec["description"])
        if key in seen:
            continue
        seen.add(key)
        out.append(rec)
    return out


def parse_sast(data, names=None, symbols=None):
    """SAST Regulation 29 items. The feed names the company and the acquirer only;
    quantity and holding are in the linked ZIP (a PDF), so they stay blank here."""
    names, symbols = names or {}, symbols or set()
    out = []
    for it in parse_rss(data):
        m = re.search(r":\s*(.+)$", it["description"])
        acquirer = m.group(1).strip() if m else it["description"]
        row = {"source": "sast", "date": (it["published"] or "")[:10] or None,
               "published": it["published"], "company": it["title"],
               "symbol": symbol_for(it["title"], it["link"], names, symbols),
               "name": acquirer, "side": None, "qty": None, "price": None, "value": None,
               "link": it["link"]}
        row["id"] = "sast|%s|%s" % (it["link"], acquirer)
        out.append(row)
    return out


PIT_FIELDS = {
    "CategoryOfPerson": "category", "NameOfThePerson": "name",
    "TypeOfInstrument": "instrument",
    "SecuritiesAcquiredOrDisposedNumberOfSecurity": "qty",
    "SecuritiesAcquiredOrDisposedValueOfSecurity": "value",
    "ValueInAggregate": "value_aggregate",
    "SecuritiesAcquiredOrDisposedTransactionType": "side",
    "SecuritiesHeldPriorToAcquisitionOrDisposalPercentageOfShareholding": "pct_before",
    "SecuritiesHeldPostAcquistionOrDisposalPercentageOfShareholding": "pct_after",
    "DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyFromDate": "from_date",
    "DateOfAllotmentAdviceOrAcquisitionOfSharesOrSaleOfSharesSpecifyToDate": "to_date",
    "DateOfIntimationToCompany": "intimated",
    "ModeOfAcquisitionOrDisposal": "mode",
    "ExchangeOnWhichTheTradeWasExecuted": "exchange",
}


def parse_pit_xbrl(data, link=None, published=None):
    """Rows of one SEBI PIT disclosure (NSE insider-trading XBRL): one per transaction."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise InsiderError("insider XBRL is not valid XML: %s" % exc)
    top, by = {}, {}
    for el in root:
        tag = el.tag.split("}")[-1]
        ctx = el.get("contextRef")
        if ctx is None:
            continue
        text = (el.text or "").strip()
        if ctx == "OneI":
            top[tag] = text
        else:
            by.setdefault(ctx, {})[tag] = text
    out = []
    for ctx in sorted(by):
        v = {PIT_FIELDS[k]: x for k, x in by[ctx].items() if k in PIT_FIELDS}
        qty = _num(v.get("qty"))
        value = _num(v.get("value")) or _num(v.get("value_aggregate"))
        price = (value / qty).quantize(Decimal("0.01")) if value and qty else None
        side = " ".join((v.get("side") or "").split()).upper() or None
        cat = v.get("category")
        row = {"source": "pit", "date": v.get("to_date") or v.get("from_date"),
               "from_date": v.get("from_date"), "intimated": v.get("intimated"),
               "published": published, "symbol": (top.get("NSESymbol") or "").upper() or None,
               "company": top.get("NameOfTheCompany"), "name": " ".join((v.get("name") or "").split()),
               "category": None if cat in (None, "", "None") else cat,
               "side": side, "qty": _plain(qty), "price": _plain(price), "value": _plain(value),
               "mode": v.get("mode"), "instrument": v.get("instrument"),
               "pct_before": _plain(_num(v.get("pct_before"))),
               "pct_after": _plain(_num(v.get("pct_after"))),
               "regulation": top.get("RegulationOfInsiderTrading"), "link": link}
        row["id"] = "pit|%s|%s" % (link, ctx)
        out.append(row)
    return out


def parse_pit_feed(data, names=None, symbols=None):
    """Insider_Trading RSS items (before reading their XBRL)."""
    names, symbols = names or {}, symbols or set()
    out = []
    for it in parse_rss(data):
        out.append({"source": "pit", "date": (it["published"] or "")[:10] or None,
                    "published": it["published"], "company": it["title"],
                    "symbol": names.get(_norm(it["title"])), "name": None, "side": None,
                    "qty": None, "price": None, "value": None, "link": it["link"],
                    "instrument": re.sub(r"^.*?:\s*", "", it["description"]) or None,
                    "id": "pit|%s|item" % it["link"]})
    return out


def staleness(rows, source, today):
    """(newest date, days old, stale?) for one source."""
    dates = [r["date"] for r in rows if r.get("date")]
    if not dates:
        return None, None, True
    newest = max(dates)
    days = (today - _dt.date.fromisoformat(newest)).days
    return newest, days, days > STALE_DAYS[source]


# ---------------------------------------------------------------- filters

def name_match(name, wanted):
    """Every word of `wanted` appears in `name`, any order, any case."""
    hay = _norm(name)
    words = _norm(wanted).split()
    return bool(words) and all(re.search(r"\b%s" % re.escape(w), hay) for w in words)


def apply_filters(rows, args):
    out, dropped = [], 0
    syms = {s.upper() for s in (args.symbol or [])}
    for r in rows:
        if syms and (r.get("symbol") or "") not in syms:
            continue
        if args.client and not any(name_match(r.get("name"), c) for c in args.client):
            continue
        if args.side:
            if not r.get("side") or r["side"] != args.side.upper():
                if not r.get("side"):
                    dropped += 1
                continue
        if args.min_value:
            if r.get("value") is None:
                dropped += 1
                continue
            if r["value"] < args.min_value:
                continue
        if getattr(args, "category", None) and not any(
                c.lower() in (r.get("category") or "").lower() for c in args.category):
            continue
        if getattr(args, "mode", None) and not any(
                m.lower() in (r.get("mode") or "").lower() for m in args.mode):
            continue
        out.append(r)
    return out, dropped


def load_json(path):
    if path and os.path.isfile(path):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None
    return None


def watch_list(args):
    """{SYMBOL: 'you hold it' | 'on your watchlist' | 'in your plan'}."""
    out = {}
    for s in args.watch or []:
        out[s.upper()] = "on your list"
    wl = load_json(args.watchlist) or {}
    for h in wl.get("hits", []) if isinstance(wl, dict) else []:
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            out.setdefault(sym.upper(), "on your watchlist")
    pl = load_json(args.plan) or {}
    if isinstance(pl, dict) and pl.get("symbol"):
        out[pl["symbol"].upper()] = "in your trade plan"
    pf = load_json(args.portfolio) or {}
    for p in pf.get("positions", []) if isinstance(pf, dict) else []:
        sym = p.get("symbol") or p.get("ticker")
        if sym:
            out[sym.upper()] = "you hold it"
    return out


# ---------------------------------------------------------------- state and history

def save_json(path, data):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    os.replace(tmp, path)


def merge_history(path, rows):
    """Add bulk/block rows to the local record. Returns (added, total)."""
    hist = load_json(path) or {}
    have = {r["id"]: r for r in hist.get("rows", [])}
    added = 0
    for r in rows:
        if r["source"] in ("bulk", "block") and r["id"] not in have:
            have[r["id"]] = r
            added += 1
    keep = sorted(have.values(), key=lambda r: (r.get("date") or "", r["source"], r["symbol"],
                                                r.get("name") or ""))
    days = sorted({r["date"] for r in keep if r.get("date")})
    save_json(path, {"updated": _dt.datetime.now(IST).replace(microsecond=0).isoformat(),
                     "sessions": days, "rows": keep})
    return added, len(keep)


def new_items(rows, state, today, first_days=FIRST_RUN_DAYS):
    """Rows not shown before. First run: only those dated in the last first_days days."""
    seen = state.get("seen") or {}
    if state.get("last_check") is None:
        cutoff = (today - _dt.timedelta(days=first_days)).isoformat()
        return [r for r in rows if (r.get("date") or "") >= cutoff]
    return [r for r in rows if r["id"] not in seen]


def remember(state, rows, today):
    seen = dict(state.get("seen") or {})
    for r in rows:
        seen.setdefault(r["id"], today.isoformat())
    cutoff = (today - _dt.timedelta(days=KEEP_SEEN_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = _dt.datetime.now(IST).replace(microsecond=0).isoformat()
    return state


# ---------------------------------------------------------------- collecting

class Collector(object):
    def __init__(self, fetcher, today, xbrl_dir=None, max_read=25):
        self.f, self.today, self.xbrl_dir, self.max_read = fetcher, today, xbrl_dir, max_read
        self.notes, self.errors = [], []
        self._names = None

    def names(self):
        if self._names is None:
            try:
                self._names = parse_equity_list(self.f.get("EQUITY_L.csv"))
            except InsiderError as exc:
                self.notes.append("Company names were not mapped to symbols (%s)." % exc)
                self._names = ({}, set())
        return self._names

    def deals(self, kind):
        try:
            rows = parse_deals(self.f.get("%s.csv" % kind), kind)
        except InsiderError as exc:
            self.errors.append(str(exc))
            return []
        newest, days, stale = staleness(rows, kind, self.today)
        if not rows:
            self.notes.append("%s.csv has no deals in it right now (NSE replaces it each "
                              "session; it can be empty on a quiet day)." % kind)
        elif stale:
            self.notes.append("STALE: %s.csv is for %s, %d days ago." % (kind, newest, days))
        else:
            self.notes.append("%s.csv: %d %s deals for the session of %s."
                              % (kind, len(rows), kind, newest))
        return rows

    def sast(self):
        try:
            data = self.f.get("Sast_Regulation29.xml")
        except InsiderError as exc:
            self.errors.append(str(exc))
            return []
        names, symbols = self.names()
        rows = parse_sast(data, names, symbols)
        newest, days, stale = staleness(rows, "sast", self.today)
        if stale:
            self.notes.append("STALE: NSE's Sast_Regulation29 feed's newest item is %s (%s days "
                              "old)." % (newest or "none", days if days is not None else "?"))
        else:
            self.notes.append("Sast_Regulation29 feed: %d disclosures, newest %s." % (
                len(rows), max(r["published"] or "" for r in rows)))
        return rows

    def pit(self, read=True):
        try:
            data = self.f.get("Insider_Trading.xml")
        except InsiderError as exc:
            self.errors.append(str(exc))
            return []
        names, symbols = self.names()
        items = parse_pit_feed(data, names, symbols)
        newest, days, stale = staleness(items, "pit", self.today)
        if stale:
            self.notes.append(
                "STALE: NSE's Insider_Trading feed has not updated since %s (%s days ago). It "
                "is NOT a picture of today's insider trades. For current SEBI PIT disclosures "
                "open https://www.nseindia.com/companies-listing/corporate-filings-insider-trading "
                "in a browser." % (newest or "?", days if days is not None else "?"))
        else:
            self.notes.append("Insider_Trading feed: %d disclosures, newest %s." % (len(items),
                                                                                   newest))
        if not read:
            return items
        out, unread = [], 0
        for n, it in enumerate(items):
            if n >= self.max_read or not it["link"].lower().endswith(".xml"):
                out.append(it)
                unread += 1
                continue
            try:
                rows = parse_pit_xbrl(self._xbrl(it["link"]), it["link"], it["published"])
            except InsiderError:
                rows = []
            if rows:
                out.extend(rows)
            else:
                out.append(it)
                unread += 1
        if unread:
            self.notes.append("%d insider disclosure(s) were not read from XBRL; open their "
                              "links." % unread)
        return out

    def _xbrl(self, link):
        name = os.path.basename(urllib.parse.urlparse(link).path)
        if self.xbrl_dir and not self.f.offline:
            path = os.path.join(self.xbrl_dir, name)
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    return fh.read()
            data = self.f.get(name, link)
            os.makedirs(self.xbrl_dir, exist_ok=True)
            with open(path, "wb") as fh:
                fh.write(data)
            return data
        return self.f.get(name, link)


# ---------------------------------------------------------------- output

def describe(r, watch=None):
    who = r.get("name") or "?"
    if r.get("category"):
        who += " (%s)" % r["category"]
    what = r.get("symbol") or ""
    if r.get("company"):
        what = (what + " " + r["company"]).strip()
    if not r.get("symbol"):
        what += " (no NSE symbol found)"
    what = what or "?"
    if r["source"] == "sast":
        line = "%s  %s: %s filed a SAST Reg 29 disclosure" % (
            r.get("published") or r.get("date"), what, who)
    elif r["source"] == "pit" and r.get("qty") is None:
        line = "%s  %s: insider disclosure (%s), not read" % (
            r.get("published") or r.get("date"), what, r.get("instrument") or "?")
    else:
        line = "%s  %s %s %s shares of %s" % (
            r.get("date") or "?", who, (r.get("side") or "?").lower() if r.get("side") else "?",
            inr_group(r["qty"]) if r.get("qty") is not None else "?", what)
        if r.get("price") is not None:
            line += " at %s%s" % ("~" if r["source"] == "pit" else "", rupees(r["price"], True))
        if r.get("value") is not None:
            line += " = %s" % crore(r["value"])
        if r["source"] == "pit":
            extra = [x for x in (r.get("mode"),) if x]
            if r.get("pct_before") is not None and r.get("pct_after") is not None:
                extra.append("holding %s%% -> %s%%" % (r["pct_before"], r["pct_after"]))
            if r.get("intimated"):
                extra.append("told the company %s" % r["intimated"])
            if extra:
                line += " (%s)" % ", ".join(extra)
        else:
            extra = [x for x in (r.get("remarks"),) if x]
            if r.get("in_bulk"):
                extra.append("also in bulk.csv")
            if extra:
                line += " (%s)" % ", ".join(extra)
    line = "%-7s %s" % (LABEL[r["source"]], line)
    if watch and r.get("symbol") in watch:
        line += "  <- %s: %s" % (r["symbol"], watch[r["symbol"]])
    return line


DISCLAIMER = ("Public disclosures, after the fact: not tips, not inside information, not "
              "financial advice. A big buyer can be wrong, hedged, or selling elsewhere.")


def render(rows, notes, watch, dropped=0, title=None, totals=True, limit=None,
           empty="nothing matches."):
    out = []
    if title:
        out.append(title)
    shown = rows if not limit else rows[:limit]
    for r in shown:
        out.append("  " + describe(r, watch))
        if r.get("link") and r["source"] in ("sast", "pit") and (
                r["source"] == "sast" or r.get("qty") is None):
            out.append("          %s" % r["link"])
    if not rows:
        out.append("  " + empty)
    elif len(shown) < len(rows):
        out.append("  ... and %d more (--limit N to show more, --json for all)."
                   % (len(rows) - len(shown)))
    if totals:
        buy = sum(r["value"] for r in rows if r.get("side") == "BUY" and r.get("value"))
        sell = sum(r["value"] for r in rows if r.get("side") == "SELL" and r.get("value"))
        if buy or sell:
            out.append("  Total: bought %s, sold %s." % (crore(buy), crore(sell)))
    held = sorted({r["symbol"] for r in rows if r.get("symbol") in watch})
    if held:
        out.append("  On your list: %s." % ", ".join(held))
    if dropped:
        out.append("  (%d item(s) had no side or value in the disclosure and were left out by "
                   "--side / --min-value.)" % dropped)
    for n in notes:
        out.append(("  NOTE: " if not n.startswith("STALE") else "  ") + n)
    out.append("  " + DISCLAIMER)
    return "\n".join(out) + "\n"


def _sort(rows):
    return sorted(rows, key=lambda r: ((r.get("published") or r.get("date") or ""),
                                       r.get("value") or 0), reverse=True)


# ---------------------------------------------------------------- CLI

def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    def common(p, pit=False):
        p.add_argument("--symbol", action="append", help="NSE symbol; repeat for more")
        p.add_argument("--client", "--name", action="append", dest="client",
                       help="client / acquirer / insider name words, any order; repeat = OR")
        p.add_argument("--side", type=str.upper, choices=("BUY", "SELL"))
        p.add_argument("--min-value", type=float, metavar="RUPEES",
                       help="only items worth at least this (qty x price), e.g. 50000000")
        p.add_argument("--category", action="append",
                       help="insider category words, e.g. promoter, director")
        p.add_argument("--mode", action="append",
                       help="insider mode words, e.g. 'market' (drops ESOP, pledges)")
        p.add_argument("--watch", nargs="*", help="flag items in these symbols")
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--watchlist", default="trader/watchlist.json")
        p.add_argument("--plan", default="trader/plan.json")
        p.add_argument("--history", default="trader/state/deals-history.json")
        p.add_argument("--today", help="YYYY-MM-DD (IST), for reproducible runs")
        p.add_argument("--offline", metavar="DIR", action="append")
        p.add_argument("--json", action="store_true")
        p.add_argument("--limit", type=int, default=40, help="rows to print (0 = all)")

    p = sub.add_parser("deals", help="today's bulk and block deals (and record them)")
    common(p)
    p.add_argument("--only", choices=("bulk", "block"))
    p.add_argument("--no-record", action="store_true", help="do not add them to the history")

    p = sub.add_parser("sast", help="SAST Regulation 29 acquisition disclosures")
    common(p)

    p = sub.add_parser("pit", help="SEBI PIT insider-trading disclosures (staleness-checked)")
    common(p)
    p.add_argument("--no-read", action="store_true", help="list feed items, skip the XBRL")
    p.add_argument("--max-read", type=int, default=25)
    p.add_argument("--xbrl-dir", default="trader/state/insider-xbrl")

    p = sub.add_parser("new", help="every disclosure not shown at the last check")
    common(p)
    p.add_argument("--sources", default="bulk,block,sast,pit")
    p.add_argument("--state", default="trader/state/insider.json")
    p.add_argument("--dry-run", action="store_true", help="do not update state or history")
    p.add_argument("--max-read", type=int, default=25)
    p.add_argument("--xbrl-dir", default="trader/state/insider-xbrl")

    p = sub.add_parser("history", help="bulk/block deals recorded by earlier runs")
    common(p)
    p.add_argument("--since", help="YYYY-MM-DD")
    return ap


def main(argv=None):
    ap = _parser()
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_help()
        return 2
    try:
        return _run(args)
    except (InsiderError, OSError) as exc:
        print("insider: %s" % exc, file=sys.stderr)
        return 2


def _emit(args, rows, notes, watch, dropped, title, errors=(), extra=None,
          empty="nothing matches."):
    if args.json:
        doc = {"rows": rows, "notes": notes, "errors": list(errors), "dropped": dropped,
               "watch": watch}
        doc.update(extra or {})
        print(json.dumps(doc, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(rows, notes, watch, dropped, title, limit=args.limit, empty=empty))
    for e in errors:
        print("insider: %s" % e, file=sys.stderr)


def _run(args):
    today = _dt.date.fromisoformat(args.today) if args.today else today_ist()
    watch = watch_list(args)

    if args.cmd == "history":
        hist = load_json(args.history) or {}
        rows = hist.get("rows", [])
        if not rows:
            print("No history yet: run `insider.py deals` (each run records that session's "
                  "bulk and block deals in %s)." % args.history)
            return 1
        if args.since:
            rows = [r for r in rows if (r.get("date") or "") >= args.since]
        rows, dropped = apply_filters(drop_block_dupes([dict(r) for r in rows]), args)
        rows = _sort(rows)
        sessions = hist.get("sessions", [])
        title = "Recorded bulk/block deals: %d session(s), %s to %s." % (
            len(sessions), sessions[0] if sessions else "?", sessions[-1] if sessions else "?")
        _emit(args, rows, [], watch, dropped, title, extra={"sessions": sessions})
        return 0 if rows else 1

    fetcher = Fetcher(args.offline)
    col = Collector(fetcher, today, getattr(args, "xbrl_dir", None),
                    getattr(args, "max_read", 25))

    if args.cmd == "deals":
        kinds = [args.only] if args.only else ["bulk", "block"]
        rows = []
        for k in kinds:
            rows += col.deals(k)
        if rows and not args.no_record:
            added, total = merge_history(args.history, rows)
            col.notes.append("History: %d new row(s) recorded, %d in %s." % (
                added, total, args.history))
        picked, dropped = apply_filters(drop_block_dupes(rows), args)
        picked = sorted(picked, key=lambda r: (r["source"], -(r.get("value") or 0)))
        _emit(args, picked, col.notes, watch, dropped, "NSE bulk and block deals:", col.errors)
        if col.errors and not rows:
            return 2
        return 0 if picked else 1

    if args.cmd == "sast":
        rows = col.sast()
        picked, dropped = apply_filters(rows, args)
        _emit(args, _sort(picked), col.notes, watch, dropped,
              "SAST Regulation 29 disclosures (NSE):", col.errors)
        if col.errors and not rows:
            return 2
        return 0 if picked else 1

    if args.cmd == "pit":
        rows = col.pit(read=not args.no_read)
        picked, dropped = apply_filters(rows, args)
        _emit(args, _sort(picked), col.notes, watch, dropped,
              "SEBI PIT insider-trading disclosures (NSE):", col.errors)
        if col.errors and not rows:
            return 2
        return 0 if picked else 1

    # new
    wanted = [s.strip() for s in args.sources.split(",") if s.strip()]
    bad = [s for s in wanted if s not in SOURCES]
    if bad:
        raise InsiderError("unknown source(s) %s; use %s" % (", ".join(bad), ",".join(SOURCES)))
    rows = []
    for s in wanted:
        if s in ("bulk", "block"):
            rows += col.deals(s)
        elif s == "sast":
            rows += col.sast()
        else:
            rows += col.pit()
    state = load_json(args.state) or {"seen": {}, "last_check": None}
    if isinstance(state.get("seen"), list):
        state["seen"] = {k: today.isoformat() for k in state["seen"]}
    fresh = new_items(rows, state, today)
    picked, dropped = apply_filters(drop_block_dupes([dict(r) for r in fresh]), args)
    title = "New since %s:" % (state.get("last_check") or "the first check (last %d days)"
                               % FIRST_RUN_DAYS)
    if not args.dry_run:
        if any(r["source"] in ("bulk", "block") for r in rows):
            added, total = merge_history(args.history, rows)
            col.notes.append("History: %d new row(s) recorded, %d in %s." % (
                added, total, args.history))
        save_json(args.state, remember(state, rows, today))
    _emit(args, _sort(picked), col.notes, watch, dropped, title, col.errors,
          extra={"new": len(fresh)},
          empty="nothing new." if not fresh else "nothing new matches the filters.")
    if col.errors and not rows:
        return 2
    return 0 if picked else 1


if __name__ == "__main__":
    sys.exit(main())
