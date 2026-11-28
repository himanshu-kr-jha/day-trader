#!/usr/bin/env python3
"""News monitor for trader-news (NSE). Standard library only.

Watches NSE corporate announcements for the stocks you watch or hold and
prints only what is new since the last check, newest first, in IST, with how
far each stock has moved against the previous close and a flag on anything
that matters (results, a bonus or split, a deal, a KMP resignation...).

    python3 news.py                                  # watchlist + plan + portfolio symbols
    python3 news.py --tickers RELIANCE TCS M&M
    python3 news.py --tickers TECHM --all --hours 72 # everything in the last 3 days, seen or not
    python3 news.py --feeds Online_announcements     # one feed only
    python3 news.py --headlines                      # also Yahoo Finance headlines (sparse for NSE)
    python3 news.py --no-moves                       # skip the price line per symbol

Your symbols, when --tickers is not given: every hit in trader/watchlist.json
(trader-scanner), the symbol in trader/plan.json (trader-exit) and the
positions in trader/portfolio.json. Symbols are plain NSE symbols (RELIANCE,
M&M, BAJAJ-AUTO).

Sources (plain public files, one request per feed, not per symbol):
  - NSE RSS feeds, https://nsearchives.nseindia.com/content/RSS/<Name>.xml:
      Online_announcements  every corporate announcement filed today
                            (results, board outcomes, deals, orders, KMP changes...)
      Board_Meetings        board meetings called (often the results date)
      Corporate_action      dividends, bonus issues, splits, rights, with the ex-date
      Sast_Regulation29     substantial acquisitions of shares (SAST Reg 29)
      Insider_Trading       optional (--feeds); it has been stale, so it is not a default
    An item belongs to a symbol when its company name matches the name in
    NSE's EQUITY_L.csv list (https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv,
    cached for 7 days in the state file), or when the PDF link starts with the
    symbol and the company name is not another listed company.
    NSE archive requests send the User-Agent "day-trader-skill/2.0" (the
    archive refuses one with a URL in it), wait 20 seconds, retry once, then
    say "NSE archives did not answer".
  - The move: Yahoo Finance's chart endpoint for <SYMBOL>.NS (unofficial, can
    lag), the last price against the previous close:
    https://query2.finance.yahoo.com/v8/finance/chart/<SYMBOL>.NS?range=1d&interval=5m
  - --headlines: Yahoo Finance headline RSS for <SYMBOL>.NS. It returns items
    for some large NSE names (TCS, INFY, SBIN, M&M) and nothing for others
    (RELIANCE, HDFCBANK): best effort only.

Times print in IST (UTC+05:30). State: trader/state/news.json remembers what
you have seen (30 days), so an item shows once. Offline: --offline DIR [DIR...]
reads <Feed>.xml, EQUITY_L.csv, chart-<SYMBOL>.json and yahoo-<SYMBOL>.xml from
the first folder that has the file. The tests use it.

Announcements are leads, not facts: open the filing before acting. Not
financial advice and not investment advice; consult a SEBI-registered adviser.
"""

import argparse
import csv
import datetime as _dt
import email.utils
import gzip
import hashlib
import http.client
import io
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

NSE_RSS = "https://nsearchives.nseindia.com/content/RSS/%s.xml"
EQUITY_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
YAHOO = "https://feeds.finance.yahoo.com/rss/2.0/headline?s=%s&region=US&lang=en-US"
CHART = "https://%s.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
NSE_UA = "day-trader-skill/2.0"   # nsearchives rejects a User-Agent with a URL in it
TIMEOUT = 20
RETRY_WAIT = 2.0
BROWSER_UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30), "IST")
KEEP_DAYS = 30
EQUITY_DAYS = 7     # refresh the cached EQUITY_L name list after this many days
STALE_DAYS = 7      # a feed whose newest item is older than this is called stale
MOVE_PCT = 3.0      # a stock this far from the previous close is flagged as moving

FEEDS = ("Online_announcements", "Board_Meetings", "Corporate_action", "Sast_Regulation29")
KNOWN_FEEDS = FEEDS + ("Insider_Trading",)
SOURCE = {"Online_announcements": "NSE announcement", "Board_Meetings": "NSE board meeting",
          "Corporate_action": "NSE corporate action", "Sast_Regulation29": "NSE SAST Reg 29",
          "Insider_Trading": "NSE insider trading"}

RESULTS_RE = (r"financial results?|\bearnings\b|"
              r"(?<!voting )(?<!ballot )(?<!e-voting )\bresults\b"
              r"(?! of (?:the )?(?:postal ballot|e-?voting|remote e-?voting|voting|AGM|EGM|annual general))")

# (tag, what it matches in the subject + description, what makes it important or None)
RULES = [
    # "results" alone is earnings, but not postal-ballot / e-voting / AGM voting results
    ("earnings", RESULTS_RE, RESULTS_RE),
    ("board meeting", r"board meeting|outcome of board|meeting of the board", None),
    ("corporate action", r"\bdividend|\bbonus\b|\bsplit\b|sub-division|\brights? (?:issue|basis|entitlement)|"
                         r"buy ?back|record date|\bex-date|consolidation of (?:shares|face value)|demerger",
     r"\bbonus\b|\bsplit\b|sub-division|\brights? (?:issue|entitlement)|buy ?back|consolidation of|demerger"),
    ("deal", r"\bacqui(?:re|res|red|sition)\b|amalgamation|\bmerger\b|scheme of arrangement|sale or disposal|"
             r"\bagreements?\b|\bMOU\b|joint venture|takeover|open offer",
     r"acquisition \(including|agreement to acquire|amalgamation|\bmerger\b|scheme of arrangement|"
     r"takeover|open offer|sale or disposal"),
    ("order win", r"bagging|receiving of orders|awarding of order|wins? (?:new )?orders?|order inflow", None),
    ("insider", r"\bSAST\b|regulation 29|acquirer|insider trading|\bpledge|purchase of equity shares by", None),
    ("regulatory", r"actions? (?:initiated|taken)|orders? passed|imposition of fines?|\bfines?\b|\bpenalty\b|"
                   r"show cause|enforcement", None),
    ("legal", r"litigation|dispute|\bcourt\b|tribunal|\bNCLT\b|arbitration|lawsuit", None),
    ("credit rating", r"credit rating", r"downgrad"),
    ("people", r"directors?/KMP|\bKMP\b|resignation|appointment|cessation|change in management|"
               r"\bCEO\b|\bCFO\b|managing director",
     r"resignation of (?:director/)?KMP|resign\w*\b.*\b(?:CEO|CFO|managing director|auditor|chairman)\b"),
    ("capital", r"fund ?raising|alteration of capital|allotment of securities|\bQIP\b|preferential issue|"
                r"qualified institutions|issue proceeds", None),
    ("risk", r"insolvency|\bCIRP\b|\bdefault(?:ed|s)?\b|\bfraud|delist|suspension of trading|winding up|"
             r"liquidation|cyber", r".+"),
    ("price query", r"spurt in volume|price movement|significant (?:increase|movement) in (?:volume|price)", None),
    ("analyst", r"\banalysts?\b|institutional investors?|investor meet|con\. call|conference call|"
                r"investor presentation|\bupgrade[sd]?\b|\bdowngrade[sd]? to\b|price target", None),
    ("macro", r"\bRBI\b|repo rate|\bMPC\b|\bCPI\b|\binflation\b|\bGDP\b|union budget|\bFIIs?\b|\bFPIs?\b|"
              r"\bcrude\b|\bNifty\b|\bSensex\b", None),
]


class NewsError(Exception):
    pass


# ---------------------------------------------------------------- time

def to_ist(utc):
    """Aware or naive UTC -> naive IST wall-clock time (UTC+05:30, no DST)."""
    if utc.tzinfo is not None:
        utc = utc.astimezone(_dt.timezone.utc)
    return utc.replace(tzinfo=None) + _dt.timedelta(hours=5, minutes=30)


def parse_time(value):
    """RFC 822, ISO 8601 or NSE's "28-Nov-2026 19:51:23" (IST) -> aware UTC, or None."""
    value = (value or "").strip()
    if not value:
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            d = _dt.datetime.strptime(value, fmt).replace(tzinfo=IST)
            return d.astimezone(_dt.timezone.utc)
        except ValueError:
            pass
    try:
        d = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        d = None
    if d is None:
        try:
            d = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        if d.tzinfo is None:   # a --now without an offset is IST
            d = d.replace(tzinfo=IST)
    if d.tzinfo is None:
        d = d.replace(tzinfo=_dt.timezone.utc)
    return d.astimezone(_dt.timezone.utc)


# ---------------------------------------------------------------- inputs

def load_json(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def watch_from_files(portfolio="trader/portfolio.json", watchlist="trader/watchlist.json",
                     plan="trader/plan.json"):
    """{symbol: name or None}: the scanner's hits, the planned trade and your holdings."""
    out = {}
    wl = load_json(watchlist) or {}
    for h in wl.get("hits", []):
        sym = h.get("symbol") or h.get("ticker")
        if sym:
            out[sym.upper()] = h.get("name")
    pl = load_json(plan) or {}
    if pl.get("symbol"):
        out.setdefault(pl["symbol"].upper(), pl.get("name"))
    pf = load_json(portfolio) or {}
    for p in pf.get("positions", []):
        sym = p.get("ticker") or p.get("symbol")
        if sym:
            out[sym.upper()] = p.get("name") or out.get(sym.upper())
    return out


# ---------------------------------------------------------------- fetching

class Fetcher(object):
    def __init__(self, offline=None, pause=0.3):
        if isinstance(offline, str):
            offline = [offline]
        self.offline = list(offline or [])
        self.pause = pause
        self._last = 0.0

    def get(self, url, name, ua=NSE_UA):
        if self.offline:
            for folder in self.offline:
                path = os.path.join(folder, name)
                if os.path.isfile(path):
                    with open(path, "rb") as fh:
                        return fh.read()
            raise NewsError("offline: no file %s" % name)
        nse = "nsearchives.nseindia.com" in url
        tries = 2 if nse else 1        # NSE archives: one retry, then a clear error
        last = None
        for attempt in range(tries):
            gap = time.time() - self._last
            if gap < self.pause:
                time.sleep(self.pause - gap)
            self._last = time.time()
            req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept-Encoding": "gzip"})
            try:
                with _urlopen(req, timeout=TIMEOUT) as resp:
                    data = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        data = gzip.decompress(data)
                    return data
            except urllib.error.HTTPError as exc:
                last = "HTTP %s" % exc.code
                if not nse or (exc.code < 500 and exc.code != 429):
                    break
            except (urllib.error.URLError, OSError) as exc:
                last = str(getattr(exc, "reason", exc))
            if attempt + 1 < tries:
                _sleep(RETRY_WAIT)
        if nse:
            raise NewsError("NSE archives did not answer (%s, tried %d times): %s" % (last, tries, url))
        raise NewsError("%s for %s" % (last, url) if last.startswith("HTTP") else
                        "could not reach %s: %s" % (url, last))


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


_urlopen = urllib.request.build_opener(_IPv4FirstHandler()).open   # tests swap these two
_sleep = time.sleep


def yahoo_symbol(sym):
    """NSE symbol -> Yahoo's, URL-encoded: M&M -> M%26M.NS."""
    return urllib.parse.quote(sym.upper() + ".NS", safe=".-")


def norm_name(name):
    """A company name in one spelling: case, Ltd./Limited, & and punctuation do not matter."""
    s = re.sub(r"['\u2019]", "", (name or "").lower()).replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\blimited\b", "ltd", s)
    return " ".join(s.split())


def parse_equity(data):
    """NSE EQUITY_L.csv -> {SYMBOL: company name}, every series."""
    text = data.decode("utf-8-sig", "replace") if isinstance(data, bytes) else data
    out = {}
    for row in csv.DictReader(io.StringIO(text)):
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        sym, name = row.get("SYMBOL"), row.get("NAME OF COMPANY")
        if sym and name:
            out[sym.upper()] = name
    if not out:
        raise NewsError("EQUITY_L.csv has no rows")
    return out


def equity_names(fetcher, state, now):
    """{SYMBOL: name} from EQUITY_L.csv, cached in the state for EQUITY_DAYS days."""
    cached = state.get("equity") or {}
    try:
        age = now - _dt.datetime.fromisoformat(cached.get("fetched", ""))
    except ValueError:
        age = None
    if cached.get("names") and age is not None and age < _dt.timedelta(days=EQUITY_DAYS) and not fetcher.offline:
        return cached["names"]
    names = parse_equity(fetcher.get(EQUITY_URL, "EQUITY_L.csv"))
    state["equity"] = {"fetched": now.isoformat(), "names": names}
    return names


# ---------------------------------------------------------------- parsing

def _local(tag):
    return tag.rsplit("}", 1)[-1]


def _text(el, name):
    for c in el.iter():
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return ""


def _clean(s):
    return " ".join((s or "").split())


def parse_nse_rss(data, feed):
    """One NSE RSS feed -> raw items: {feed, company, link, prefix, description, subject, time, ...}."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("NSE %s feed is not valid XML: %s" % (feed, exc))
    out = []
    for it in root.iter("item"):
        title = _clean(_text(it, "title"))
        desc = _clean(_text(it, "description"))
        link = _text(it, "link")
        ex_date = None
        m = re.match(r"^(.*?)\s+-\s+Ex-Date:\s*(\S+)\s*$", title)
        if m:
            title, ex_date = m.group(1).strip(), m.group(2)
        subject = ""
        m = re.search(r"\|\s*SUBJECT:\s*(.*)$", desc)
        if m:
            subject = m.group(1).strip()
            desc = desc[:m.start()].strip()
        fields = {}
        if feed in ("Corporate_action", "Board_Meetings"):
            for part in desc.split("|"):
                k, sep, v = part.partition(":")
                if sep:
                    fields[k.strip().upper()] = v.strip()
        pm = re.search(r"/corporate/([^/_]+)_", link)
        out.append({"feed": feed, "company": title, "link": link, "prefix": pm.group(1).upper() if pm else "",
                    "description": desc, "subject": subject, "fields": fields, "ex_date": ex_date,
                    "time": parse_time(_text(it, "pubDate"))})
    return out


def name_index(names):
    """norm(company name) -> symbol."""
    idx = {}
    for sym, name in names.items():
        idx.setdefault(norm_name(name), sym)
    return idx


def resolve(raw, watch, idx):
    """The watched symbol a feed item belongs to, or None.
    1. Its company name is the EQUITY_L name of a watched symbol.
    2. Its link starts with a watched symbol and the name is no other listed company's.
    (The link prefix is the uploader's id: often the symbol, sometimes not, e.g. BPCL22.)"""
    by_name = idx.get(norm_name(raw["company"]))
    if by_name in watch:
        return by_name
    if raw["prefix"] in watch and by_name in (None, raw["prefix"]):
        return raw["prefix"]
    return None


def nse_item(raw, sym):
    """A raw NSE feed item for a symbol -> a display item."""
    feed, f = raw["feed"], raw["fields"]
    if feed == "Corporate_action":
        title = f.get("PURPOSE") or raw["description"]
        if raw["ex_date"]:
            title += ", ex-date " + raw["ex_date"]
        if f.get("RECORD DATE") and f["RECORD DATE"] != "-":
            title += ", record date " + f["RECORD DATE"]
        summary = raw["company"]
    elif feed == "Board_Meetings":
        when = f.get("MEETING DATE")
        purpose = re.sub(r"\|\s*Meeting Date:.*$", "", raw["description"]).strip()
        title = "Board meeting" + ((" on " + when) if when else "")
        summary = purpose
    elif feed == "Sast_Regulation29":
        title = "SAST Reg 29 disclosure"
        summary = raw["description"]
    elif feed == "Insider_Trading":
        title = "Insider trading disclosure"
        summary = raw["description"]
    else:
        title = raw["subject"] or "Announcement"
        summary = raw["description"]
    key = "|".join([feed, raw["link"], raw["company"], raw["description"], raw["subject"],
                    raw["time"].isoformat() if raw["time"] else ""])
    return {"id": "nse:" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:20], "source": SOURCE.get(feed, "NSE"),
            "kind": "filing", "feed": feed, "ticker": sym, "company": raw["company"], "title": title,
            "subject": raw["subject"], "summary": summary, "link": raw["link"], "time": raw["time"]}


def parse_rss(data, ticker):
    """Yahoo headline RSS -> items."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise NewsError("RSS for %s is not valid XML: %s" % (ticker, exc))
    out = []
    for it in root.iter("item"):
        link = _text(it, "link")
        guid = _text(it, "guid") or link
        out.append({"id": "rss:" + guid, "source": "Yahoo Finance", "kind": "headline",
                    "ticker": ticker, "title": _clean(_text(it, "title")), "summary": _clean(_text(it, "description")),
                    "link": link, "time": parse_time(_text(it, "pubDate"))})
    return out


def parse_chart(data, ticker):
    """Yahoo chart JSON -> {"ticker", "price", "prev_close", "pct", "time", "currency"} or raise."""
    try:
        doc = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        meta = doc["chart"]["result"][0]["meta"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise NewsError("chart for %s is not usable" % ticker)
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not price or not prev:
        raise NewsError("chart for %s has no price" % ticker)
    when = meta.get("regularMarketTime")
    return {"ticker": ticker, "price": round(float(price), 2), "prev_close": round(float(prev), 2),
            "pct": round((float(price) / float(prev) - 1) * 100, 2), "currency": meta.get("currency"),
            "time": _dt.datetime.fromtimestamp(when, _dt.timezone.utc) if when else None}


def collect_moves(fetcher, watch, errors=None):
    errors = [] if errors is None else errors
    out = []
    for t in sorted(watch):
        name = "chart-%s.json" % t
        try:
            try:
                data = fetcher.get(CHART % ("query2", yahoo_symbol(t)), name, BROWSER_UA)
            except NewsError as exc:
                if fetcher.offline or not re.search(r"HTTP (429|5\d\d)", str(exc)):
                    raise
                data = fetcher.get(CHART % ("query1", yahoo_symbol(t)), name, BROWSER_UA)
            out.append(parse_chart(data, t))
        except NewsError as exc:
            if not (fetcher.offline and "no file" in str(exc)):
                errors.append("price for %s: %s" % (t, exc))
    return out


# ---------------------------------------------------------------- tagging

def mention_patterns(watch):
    pats = {}
    for t, name in watch.items():
        alts = [r"\(%s\)" % re.escape(t), r"\b(?:NSE|BSE)\s*:\s*%s\b" % re.escape(t)]
        core = re.sub(r"\s+(?:limited|ltd\.?)\s*$", "", name or "", flags=re.I).strip()
        if len(core) >= 6:
            alts.append(r"\b%s\b" % re.escape(core).replace(r"\ ", r"[\s-]"))
        pats[t] = re.compile("|".join(alts), re.I)
    return pats


def classify(it):
    """(tags, important) from the subject, title and summary."""
    hay = " ".join([it.get("subject") or "", it["title"], it.get("summary") or ""])
    tags, important = [], False
    for label, rx, imp in RULES:
        if re.search(rx, hay, re.I):
            tags.append(label)
            if imp and re.search(imp, hay, re.I):
                important = True
    feed = it.get("feed")
    if feed == "Corporate_action" and "corporate action" not in tags:
        tags.insert(0, "corporate action")
    if feed == "Board_Meetings" and "board meeting" not in tags:
        tags.insert(0, "board meeting")
    if feed in ("Sast_Regulation29", "Insider_Trading") and "insider" not in tags:
        tags.insert(0, "insider")
    if "deal" in tags and re.search(r"to be incorporated", hay, re.I) and not re.search(
            r"amalgamation|merger|scheme of arrangement|takeover|open offer", hay, re.I):
        important = "earnings" in tags                 # a new subsidiary, not a deal
    if it["kind"] == "headline":
        important = False                              # headlines are leads; filings carry the flag
    return tags, important


def tag(items, watch):
    """Which of your symbols each item touches, its tags and whether it is important."""
    pats = mention_patterns(watch)
    for it in items:
        hay = "%s %s" % (it["title"], it.get("summary") or "")
        touches = {it["ticker"]} if it["ticker"] in watch else set()
        for t, rx in pats.items():
            if rx.search(hay):
                touches.add(t)
        it["touches"] = sorted(touches)
        it["tags"], it["important"] = classify(it)
    return items


def dedupe(items):
    """One item per story: same id, same link, or same title the same day
    (for a filing: the same symbol, title and day; NSE often files a PDF and an XBRL copy)."""
    seen, out = {}, []
    for it in items:
        day = to_ist(it["time"]).date() if it["time"] else ""
        title = re.sub(r"\W+", " ", it["title"].lower()).strip()
        keys = [it["id"]]
        if it["kind"] == "filing":
            keys.append("%s|%s|%s" % (it["ticker"], title, day))
            if it["link"] and "/corporate/" in it["link"]:
                keys.append(it["link"])
        else:
            keys += [it["link"], "%s|%s" % (title, day)]
        hit = next((seen[k] for k in keys if k and k in seen), None)
        if hit is not None:
            for t in it.get("touches", []):
                if t not in hit["touches"]:
                    hit["touches"].append(t)
            hit["touches"].sort()
            hit["important"] = hit.get("important") or it.get("important")
            continue
        for k in keys:
            if k:
                seen[k] = it
        out.append(it)
    return out


def fingerprint(it):
    return hashlib.sha1(it["id"].encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- the check

def collect(fetcher, watch, state, now, feeds=FEEDS, headlines=False, errors=None):
    errors = [] if errors is None else errors
    items = []
    try:
        names = equity_names(fetcher, state, now)
    except NewsError as exc:
        errors.append("NSE EQUITY_L list: %s (matching by link prefix only)" % exc)
        names = {}
    for t in watch:
        if not watch[t] and names.get(t):
            watch[t] = names[t]
        elif names and t not in names:
            errors.append("%s is not in NSE's EQUITY_L list (check the symbol)" % t)
    idx = name_index(names)
    for feed in feeds:
        try:
            raws = parse_nse_rss(fetcher.get(NSE_RSS % feed, "%s.xml" % feed), feed)
        except NewsError as exc:
            errors.append("NSE %s feed: %s" % (feed, exc))
            continue
        newest = max((r["time"] for r in raws if r["time"]), default=None)
        if newest is None or now - newest > _dt.timedelta(days=STALE_DAYS):
            errors.append("NSE %s feed looks stale: newest item %s" % (
                feed, to_ist(newest).strftime("%Y-%m-%d") if newest else "none"))
        for r in raws:
            sym = resolve(r, watch, idx)
            if sym:
                items.append(nse_item(r, sym))
    if headlines:
        for t in sorted(watch):
            try:
                items += parse_rss(fetcher.get(YAHOO % yahoo_symbol(t), "yahoo-%s.xml" % t, BROWSER_UA), t)
            except NewsError as exc:
                if not (fetcher.offline and "no file" in str(exc)):
                    errors.append("headlines for %s: %s" % (t, exc))
    return items


def select(items, state, now, hours=48, show_all=False):
    """Items within the window; only unseen ones unless show_all."""
    seen = state.setdefault("seen", {})
    cutoff = now - _dt.timedelta(hours=hours)
    ahead = now + _dt.timedelta(minutes=10)  # a pinned --now: nothing from after it
    out = []
    for it in items:
        if it["time"] is not None and (it["time"] < cutoff or it["time"] > ahead):
            continue
        fp = fingerprint(it)
        it["new"] = fp not in seen
        if it["new"] or show_all:
            out.append(it)
    out.sort(key=lambda i: (i["time"] or now), reverse=True)
    return out


def remember(items, state, now):
    seen = state.setdefault("seen", {})
    stamp = now.isoformat()
    for it in items:
        seen.setdefault(fingerprint(it), stamp)
    cutoff = (now - _dt.timedelta(days=KEEP_DAYS)).isoformat()
    state["seen"] = {k: v for k, v in seen.items() if v >= cutoff}
    state["last_check"] = stamp


def inr(x):
    """1234567.5 -> "₹12,34,567.50" (Indian digit grouping)."""
    neg = x < 0
    whole, frac = ("%.2f" % abs(x)).split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    return ("-" if neg else "") + "₹" + whole + "." + frac


def render_moves(moves, move_pct=MOVE_PCT, now=None):
    out = []
    today = to_ist(now).date() if now else None
    for m in moves:
        flag = "MOVING" if abs(m["pct"]) >= move_pct else ""
        when = ""
        if m.get("time"):
            local = to_ist(m["time"])
            when = " at %s IST" % (local.strftime("%H:%M") if local.date() == today else local.strftime("%Y-%m-%d %H:%M"))
        out.append("%-10s %s %+.2f%% vs previous close %s%s  %s" % (
            m["ticker"], inr(m["price"]), m["pct"], inr(m["prev_close"]), when, flag))
    return out


def _short(text, n=160):
    text = text or ""
    return text if len(text) <= n else text[:n - 3].rstrip() + "..."


def render(items, errors, now, moves=None, move_pct=MOVE_PCT):
    out = render_moves(moves or [], move_pct, now)
    if out:
        out.append("")
    if not items:
        out.append("Nothing new.")
    for it in items:
        when = to_ist(it["time"]).strftime("%Y-%m-%d %H:%M IST") if it["time"] else "time unknown"
        mark = "!" if it.get("important") else " "
        who = ",".join(it["touches"]) or it["ticker"]
        out.append("%s %s  %-10s %-20s %s" % (mark, when, who, it["source"], it["title"]))
        if it.get("summary") and it["summary"] != it["title"]:
            out.append("      " + _short(it["summary"]))
        extra = []
        if it["tags"]:
            extra.append("tags: " + ", ".join(it["tags"]))
        if it["link"]:
            extra.append(it["link"])
        if extra:
            out.append("      " + "  ".join(extra))
    for e in errors:
        out.append("note: %s" % e)
    out.append("Checked %s. Announcements are leads, not facts; open the filing before acting. "
               "Not financial advice; consult a SEBI-registered adviser." % to_ist(now).strftime("%Y-%m-%d %H:%M IST"))
    return "\n".join(out) + "\n"


def _json_ready(items):
    out = []
    for it in items:
        d = dict(it)
        d["time"] = it["time"].isoformat() if it["time"] else None
        out.append(d)
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--tickers", nargs="*", help="NSE symbols; default: watchlist + plan + portfolio")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--watchlist", default="trader/watchlist.json")
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--state", default="trader/state/news.json")
    ap.add_argument("--hours", type=float, default=48, help="ignore items older than this")
    ap.add_argument("--all", action="store_true", help="show seen items too")
    ap.add_argument("--feeds", default=",".join(FEEDS),
                    help="NSE RSS feeds, comma separated (also: Insider_Trading)")
    ap.add_argument("--headlines", action="store_true", help="also Yahoo Finance headlines for <SYMBOL>.NS")
    ap.add_argument("--no-moves", action="store_true", help="skip the price line per symbol")
    ap.add_argument("--move-pct", type=float, default=MOVE_PCT, help="flag a move this big (percent)")
    ap.add_argument("--offline", nargs="+", metavar="DIR", help="read saved files from these folders")
    ap.add_argument("--now", help="ISO time, for reproducible runs (no offset = IST)")
    ap.add_argument("--dry-run", action="store_true", help="do not update the state file")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    if args.tickers:
        watch = {t.upper(): None for t in args.tickers}
        known = watch_from_files(args.portfolio, args.watchlist, args.plan)
        watch.update({t: known[t] for t in watch if known.get(t)})
    else:
        watch = watch_from_files(args.portfolio, args.watchlist, args.plan)
    if not watch:
        print("news: no symbols. Pass --tickers, or run /trader-scanner first (it writes "
              "trader/watchlist.json).", file=sys.stderr)
        return 2
    feeds = [f.strip() for f in args.feeds.split(",") if f.strip()]
    bad = [f for f in feeds if f not in KNOWN_FEEDS]
    if bad:
        print("news: unknown feed %s (choose from %s)" % (", ".join(bad), ", ".join(KNOWN_FEEDS)), file=sys.stderr)
        return 2
    now = parse_time(args.now) if args.now else _dt.datetime.now(_dt.timezone.utc)
    if now is None:
        print("news: --now wants an ISO time like 2026-11-28T09:00 (IST)", file=sys.stderr)
        return 2
    state = load_json(args.state) or {}
    errors = []
    if "Insider_Trading" in feeds:
        errors.append("the NSE Insider_Trading feed has been stale (last item May 2026): best effort only")
    fetcher = Fetcher(offline=args.offline)
    items = collect(fetcher, watch, state, now, feeds=feeds, headlines=args.headlines, errors=errors)
    items = dedupe(tag(items, watch))
    shown = select(items, state, now, hours=args.hours, show_all=args.all)
    moves = [] if args.no_moves else collect_moves(fetcher, watch, errors)
    if args.json:
        mv = [dict(m, time=m["time"].isoformat() if m.get("time") else None,
                   moving=abs(m["pct"]) >= args.move_pct) for m in moves]
        print(json.dumps({"checked": now.isoformat(), "moves": mv, "items": _json_ready(shown),
                          "notes": errors}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(shown, errors, now, moves, args.move_pct))
    if not args.dry_run:
        remember(items, state, now)
        folder = os.path.dirname(args.state)
        if folder:
            os.makedirs(folder, exist_ok=True)
        with open(args.state, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    return 0 if any(i["new"] for i in shown) else 1


if __name__ == "__main__":
    sys.exit(main())
