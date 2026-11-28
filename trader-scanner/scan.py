#!/usr/bin/env python3
"""Chart Scanner for trader-scanner: scan hundreds of NSE charts for setups. Standard library only.

    python3 scan.py universe                          # Nifty 500 from NSE -> trader/universe.txt
    python3 scan.py universe --universe nifty50       # or nifty500 (default) or all (EQUITY_L, series EQ)
    python3 scan.py daily                             # before the open: daily setups -> trader/watchlist.json
    python3 scan.py daily --symbols RELIANCE,TCS,M&M  # or --watchlist FILE, or --limit 200
    python3 scan.py orb                               # after 9:35 AM IST: opening-range breakouts so far
    python3 scan.py orb --at 10:15 --or-minutes 15    # cut the clock at 10:15 AM IST
    python3 scan.py orb --offline charts/ --now "2026-11-27 10:15"

universe  Downloads one of NSE's public lists from nsearchives.nseindia.com and
          keeps plain NSE symbols (letters, digits, & and -, like M&M or
          BAJAJ-AUTO):
            nifty500  content/indices/ind_nifty500list.csv (the default)
            nifty50   content/indices/ind_nifty50list.csv
            all       content/equities/EQUITY_L.csv, series EQ (--series EQ,BE
                      adds the trade-for-trade BE series)
          The list is cached in trader/universe.txt (one SYMBOL|Name a line);
          daily and orb read it. Refresh it now and then: the indices are
          rebalanced twice a year.

daily     Pre-market scan of daily CLOSES (Yahoo spark: 20 symbols a request,
          3 months of 1-day bars, closes only, split-adjusted). Liquidity from
          the spark meta: regularMarketPrice >= --min-price (10) and the last
          session's turnover (price x volume) >= --min-turnover crore (10).
          Setups, from closes only:
            breakout_20d     the last close is above every close of the 20 before it
            bull_flag        up more than 10 % over the 10 sessions before the
                             last 5, then the last 5 closes inside a 5 % range
            reclaim_ma20     closed under the 20-day average, then closed above it
            oversold         RSI 14 (Wilder) under 30
            oversold_bounce  RSI 14 was under 30 yesterday and today closed up
          Today's daily bar is dropped until the 3:30 PM IST close. Each hit
          carries max_move_pct, the biggest one-day close-to-close move of the
          last 30 sessions: 10 % or more is flagged for a corporate-action check.

orb       Opening-range breakouts, 5-minute bars. The range is the first
          --or-minutes (15) of the session: the 9:15, 9:20 and 9:25 bars.
          Stage 1: spark closes for every symbol (5-minute bars, 20 a
          request); a chart goes on only if a completed bar after the range
          closed at or above the highest close of the range (a necessary
          condition). Stage 2: each candidate's v8 chart (real highs and lows):
          range high = the highest high of the range bars, a hit = the first
          completed bar to CLOSE above it, at that bar's close time. Stage 2
          fetches at most --max-confirm (200) charts, the most traded
          candidates first (price x volume so far), and says so when it stops
          short. A chart is usable only when every 5-minute bar from 9:15 to
          the cutoff is there. Floors: --min-price 10 (last close),
          --min-volume 0, --min-turnover 0.

Market: NSE cash equities, 9:15 AM to 3:30 PM IST (UTC+05:30, no daylight
saving), Monday to Friday, minus the NSE trading holidays (2026 from NSE
circular NSE/FAOP/71777; more years from trader/config.json "holidays").
The 9:00-9:08 pre-open auction and Muhurat trading are not sessions here.

Bars: null closes are dropped, a bar off the 5-minute grid (the live tick)
is dropped, and a bar counts only once it is complete (start + 5 minutes <=
the clock). Times are IST. --now pins the clock ("2026-11-27 10:15", IST;
...Z for UTC).

Yahoo's endpoints are free, unofficial and can lag. query2 first, query1 on
a 429 or 5xx, one retry after a pause on a 429. A polite pause between
requests (--pause). Partial results are reported as partial.

--offline PATH reads files instead of the network: universe wants the CSV
file or a folder holding it; daily and orb take a folder of v8 chart files
or spark responses, or one file that is a spark response, a v8 chart, or a
bundle {"RELIANCE": <v8 json>, ...}. .json.gz is fine.

A scan is a list of charts that match a rule, not a list of stocks to buy.
Not investment advice. Exit code 0 when the scan found something, 1 when it
did not or could not run.
"""

import argparse
import csv
import datetime
import gzip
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

UA = "Mozilla/5.0 (compatible; day-trader-skill/2.0; +https://github.com/Jakeschincariol/day-trader-skill)"
NSE_UA = "day-trader-skill/2.0"  # nsearchives refuses a User-Agent that carries a URL
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
NSE_ARCHIVES = "https://nsearchives.nseindia.com/content/"
UNIVERSES = {
    "nifty500": ("indices/ind_nifty500list.csv", "Nifty 500"),
    "nifty50": ("indices/ind_nifty50list.csv", "Nifty 50"),
    "all": ("equities/EQUITY_L.csv", "listed equities"),
}
SPARK_MAX = 20      # Yahoo's spark answers 400 above 20 symbols
PAUSE = 0.3         # seconds between requests: be polite to free endpoints
BACKOFF = 5.0       # seconds to wait before the one retry after a 429
SLEEP = time.sleep  # tests swap this out
BAR_MIN = 5
MAX_CONFIRM = 200   # stage-2 v8 charts per orb scan, most traded first
MIN_DAILY_BARS = 30
BIG_MOVE = 10.0     # a one-day close move this big (%) asks for a corporate-action check
CRORE = 10000000
DEFAULT_UNIVERSE = "trader/universe.txt"
DEFAULT_UNTIL = "14:30"
NOTE = "A scan is a list of charts that match a rule, not a list of stocks to buy."

IST = datetime.timedelta(hours=5, minutes=30)
NSE_HOLIDAYS = {  # NSE circular NSE/FAOP/71777, December 12, 2025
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
HOLIDAYS = dict(NSE_HOLIDAYS)
KNOWN_YEARS = set(KNOWN_HOLIDAY_YEARS)
_WARNED = set()
OPEN = datetime.time(9, 15)
CLOSE = datetime.time(15, 30)

SETUPS = [
    ("breakout_20d", "20-day closing-high breakout"),
    ("bull_flag", "bull flag"),
    ("reclaim_ma20", "reclaimed the 20-day average"),
    ("oversold", "oversold (RSI under 30)"),
    ("oversold_bounce", "oversold bounce"),
]
LABEL = dict(SETUPS)


class ScanError(Exception):
    pass


# ---------------------------------------------------------------- time and calendar

def to_ist(utc):
    return utc.replace(tzinfo=None) + IST


def ist_to_utc(local):
    return local.replace(tzinfo=None) - IST


def ts_to_ist(ts):
    """Unix seconds -> naive IST. Never uses the machine's time zone."""
    return datetime.datetime(1970, 1, 1) + datetime.timedelta(seconds=int(ts)) + IST


def parse_now(text):
    """ISO time -> naive UTC. A time without an offset is taken as IST."""
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip()
    if t.upper().endswith(" IST"):
        t = t[:-4].strip()
    t = t.replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ScanError('--now wants a time like "2026-11-27 10:15" (IST) or ...Z (UTC)')
    if dt.tzinfo is None:
        return ist_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def parse_hhmm(text, flag="--at"):
    m = re.match(r"^\s*(\d{1,2}):(\d{2})\s*$", text or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ScanError("%s wants an IST time like 10:15" % flag)
    return datetime.time(int(m.group(1)), int(m.group(2)))


def load_holidays(cfg):
    """The built-in NSE table plus trader/config.json "holidays" {"YYYY-MM-DD": "name"}.
    A year listed in the config counts as known."""
    HOLIDAYS.clear()
    HOLIDAYS.update(NSE_HOLIDAYS)
    KNOWN_YEARS.clear()
    KNOWN_YEARS.update(KNOWN_HOLIDAY_YEARS)
    extra = (cfg or {}).get("holidays") or {}
    if not isinstance(extra, dict):
        raise ScanError('config "holidays" wants {"YYYY-MM-DD": "name", ...}')
    for k, v in extra.items():
        try:
            d = datetime.date.fromisoformat(str(k))
        except ValueError:
            raise ScanError('config "holidays": %r is not a date like 2027-01-26' % k)
        HOLIDAYS[d.isoformat()] = str(v or "NSE holiday")
        KNOWN_YEARS.add(d.year)


def warn_unknown_year(year):
    if year not in KNOWN_YEARS and year not in _WARNED:
        _WARNED.add(year)
        print('warning: NSE holiday list for %d is not loaded; add it to trader/config.json "holidays"' % year,
              file=sys.stderr)


def trading_day(d):
    """(is_trading_day, reason). Weekends and the NSE holiday list."""
    if d.weekday() >= 5:
        return False, "weekend"
    name = HOLIDAYS.get(d.isoformat())
    if name:
        return False, "NSE holiday: " + name
    warn_unknown_year(d.year)
    return True, ""


def session(d):
    """(open_time, close_time) in IST, or None if closed all day."""
    ok, _ = trading_day(d)
    return (OPEN, CLOSE) if ok else None


def clock_label(t):
    """datetime or time -> '10:15 AM'."""
    h = t.hour % 12 or 12
    return "%d:%02d %s" % (h, t.minute, "AM" if t.hour < 12 else "PM")


def day_label(d):
    return "%s %s" % (d.strftime("%a"), d.isoformat())


# ---------------------------------------------------------------- network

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


def http_get(url, timeout=20, ua=UA):
    req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
    with _urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_get(path):
    """GET a Yahoo Finance path. query2 first, query1 on a 429 or 5xx, and one
    more round after BACKOFF seconds if a 429 was seen. 4xx other than 429 is final."""
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            try:
                return http_get(host + path)
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                try:
                    body = e.read().decode("utf-8", "replace") if 400 <= e.code < 500 and e.code != 429 else ""
                except Exception:
                    body = ""
                finally:
                    e.close()
                if e.code == 429:
                    saw_429 = True
                    continue
                if e.code >= 500:
                    continue
                if body.strip().startswith("{"):
                    return body  # Yahoo's JSON error ("No data found"), parsed by the caller
                raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))


def plain_symbol(ysym):
    """RELIANCE.NS -> RELIANCE, M&M.NS -> M&M."""
    s = (ysym or "").strip().upper()
    return s[:-3] if s.endswith(".NS") else s


def yahoo_symbol(sym, encode=True):
    """RELIANCE -> RELIANCE.NS; M&M -> M%26M.NS (URL-encoded for a path or query)."""
    y = plain_symbol(sym) + ".NS"
    return urllib.parse.quote(y, safe="-.") if encode else y


def spark_path(symbols, rng, interval):
    return "/v7/finance/spark?symbols=%s&range=%s&interval=%s" % (
        ",".join(yahoo_symbol(s) for s in symbols), rng, interval)


def chart_path(sym, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (yahoo_symbol(sym), rng, interval)


# ---------------------------------------------------------------- parsing

def series_from_result(res):
    """A Yahoo chart result (v8 or one spark response) -> plain lists."""
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []
    n = len(t)

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (n - len(v)) if isinstance(v, list) else None
    return {"t": list(t), "c": col("close") or [None] * n, "o": col("open"), "h": col("high"),
            "l": col("low"), "v": col("volume"), "meta": res.get("meta") or {}}


def parse_spark(text_or_doc):
    """Spark JSON -> {SYM: series}, plain NSE symbols. Symbols Yahoo does not know
    are simply missing from the answer."""
    doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
    sp = (doc or {}).get("spark") if isinstance(doc, dict) else None
    if not isinstance(sp, dict):
        raise ScanError("Yahoo's spark answer is not the shape this tool knows")
    err = sp.get("error")
    out = {}
    for item in sp.get("result") or []:
        resp = item.get("response") or []
        if not resp:
            continue
        ysym = item.get("symbol") or (resp[0].get("meta") or {}).get("symbol") or ""
        out[plain_symbol(ysym)] = series_from_result(resp[0])
    if err and not out:
        raise ScanError("Yahoo spark: %s" % (err.get("description") or err.get("code") or err))
    return out


def parse_chart(text_or_doc, sym=""):
    """v8 chart JSON -> series. Raises ScanError for Yahoo's 'no data' answers."""
    try:
        doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
        chart = doc["chart"]
    except (ValueError, KeyError, TypeError):
        raise ScanError("Yahoo returned something unexpected for %s" % sym)
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise ScanError("no data for %s: %s" % (sym, err.get("description", "unknown symbol")))
    return series_from_result(res[0])


def _read_maybe_gz(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _stem(name):
    for ext in (".json.gz", ".json"):
        if name.endswith(ext):
            return name[:-len(ext)]
    return name


def _absorb(doc, name_hint, data, errors):
    """One parsed offline JSON doc -> data / errors."""
    if isinstance(doc, dict) and "spark" in doc:
        data.update(parse_spark(doc))
    elif isinstance(doc, dict) and "chart" in doc:
        try:
            sym = (doc["chart"].get("result") or [{}])[0]["meta"]["symbol"]
        except (AttributeError, KeyError, TypeError, IndexError):
            sym = name_hint
        if not sym:
            raise ScanError("an offline v8 chart without a symbol: name the file <SYMBOL>.json")
        sym = plain_symbol(sym)
        try:
            data[sym] = parse_chart(doc, sym)
        except ScanError as e:
            errors[sym] = str(e)
    elif isinstance(doc, dict):
        for k, v in doc.items():
            _absorb(v, k, data, errors)
    else:
        raise ScanError("offline file %s is not a spark answer, a v8 chart or a bundle" % name_hint)


def load_offline(path):
    """A folder of <SYM>.json(.gz) files or one file -> ({SYM: series}, {SYM: error})."""
    data, errors = {}, {}
    if os.path.isdir(path):
        names = sorted(f for f in os.listdir(path) if f.endswith((".json", ".json.gz")))
        if not names:
            raise ScanError("no .json files in %s" % path)
        for f in names:
            try:
                doc = json.loads(_read_maybe_gz(os.path.join(path, f)))
            except ValueError as e:
                raise ScanError("%s is not valid JSON: %s" % (f, e))
            if isinstance(doc, dict) and ("chart" in doc or "spark" in doc):
                _absorb(doc, "" if "spark" in doc else _stem(f), data, errors)
            else:
                _absorb(doc, "", data, errors)
    elif os.path.isfile(path):
        try:
            doc = json.loads(_read_maybe_gz(path))
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        _absorb(doc, "", data, errors)
    else:
        raise ScanError("no offline file or folder at %s" % path)
    return data, errors


# ---------------------------------------------------------------- universe

SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&-]{0,19}$")


def parse_nse_csv(text):
    """An NSE list (index constituents or EQUITY_L) -> rows with stripped keys and values."""
    text = text.lstrip("﻿")
    rows = list(csv.DictReader(io.StringIO(text)))
    out = []
    for r in rows:
        out.append({(k or "").strip().upper(): (v or "").strip() for k, v in r.items()})
    if not out or not ({"SYMBOL"} & set(out[0])):
        raise ScanError("not an NSE symbol list (no Symbol column)")
    return out


def build_universe(text, series=("EQ",)):
    """NSE CSV text -> (kept [(SYM, name)], counts). Index lists carry 'Company Name'
    and 'Series'; EQUITY_L carries 'NAME OF COMPANY' and 'SERIES'."""
    rows = parse_nse_csv(text)
    kept, counts = {}, {"rows": len(rows)}
    want = set(s.upper() for s in series)
    for r in rows:
        sym = r.get("SYMBOL", "").upper()
        ser = r.get("SERIES", "EQ").upper()
        if ser not in want:
            why = "series %s" % (ser or "blank")
        elif not SYMBOL.match(sym):
            why = "not a plain symbol"
        else:
            why = "keep"
            kept[sym] = " ".join((r.get("COMPANY NAME") or r.get("NAME OF COMPANY") or "").split())
        counts[why] = counts.get(why, 0) + 1
    return sorted(kept.items()), counts


# ---------------------------------------------------------------- daily setups

def rsi(closes, n=14):
    """Wilder's RSI on closes."""
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def daily_closes(series, now_utc):
    """[(date, close)] of COMPLETE daily bars: null closes dropped, today's bar dropped
    until the session closes, anything dated after the clock dropped."""
    now = to_ist(now_utc)
    today = now.date()
    s = session(today)
    today_done = s is None or now.time() >= s[1]
    out = {}
    for ts, c in zip(series["t"], series["c"]):
        if c is None:
            continue
        d = ts_to_ist(ts).date()
        if d > today or (d == today and not today_done):
            continue
        out[d] = float(c)  # one bar a day: a late duplicate (the live tick) wins
    return sorted(out.items())


def max_move(closes, n=30):
    """The biggest one-day close-to-close move (%) of the last n sessions, signed."""
    best = 0.0
    c = closes[-(n + 1):]
    for i in range(1, len(c)):
        m = (c[i] / c[i - 1] - 1) * 100 if c[i - 1] else 0.0
        if abs(m) > abs(best):
            best = m
    return best


def find_setups(closes):
    """closes (oldest first, >= 30) -> (setup keys, numbers)."""
    c = closes
    last = c[-1]
    hi20 = max(c[-21:-1])
    ma20 = sum(c[-20:]) / 20.0
    ma20_prev = sum(c[-21:-1]) / 20.0
    run = c[-6] / c[-16] - 1
    rng5 = (max(c[-5:]) - min(c[-5:])) / last
    r = rsi(c)
    r_prev = rsi(c[:-1])
    tags = []
    if last > hi20:
        tags.append("breakout_20d")
    if run > 0.10 and rng5 < 0.05:
        tags.append("bull_flag")
    if c[-2] < ma20_prev and last > ma20:
        tags.append("reclaim_ma20")
    if r is not None and r < 30:
        tags.append("oversold")
    if r_prev is not None and r_prev < 30 and last > c[-2]:
        tags.append("oversold_bounce")
    return tags, {"rsi": r, "rsi_prev": r_prev, "high20": hi20, "ma20": ma20,
                  "run_pct": run * 100, "range5_pct": rng5 * 100}


def scan_daily(data, symbols, now_utc, min_price, min_volume, min_turnover=0.0, max_price=None):
    """Pure. data = {SYM: series}. min_turnover in rupees; max_price (None = no cap) leaves out
    shares the account cannot buy one of. Returns (hits, counts, last_date)."""
    hits, dates = [], {}
    counts = {"requested": len(symbols), "fetched": 0, "illiquid": 0, "too_dear": 0, "short": 0, "scanned": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_closes(s, now_utc)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None and bars:
            price = bars[-1][1]
        vol = meta.get("regularMarketVolume")
        need_vol = min_volume > 0 or min_turnover > 0
        if (price is None or price < min_price or (need_vol and vol is None)
                or (min_volume > 0 and vol < min_volume) or (min_turnover > 0 and price * vol < min_turnover)):
            counts["illiquid"] += 1
            continue
        if max_price and price > max_price:
            counts["too_dear"] += 1
            continue
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        counts["scanned"] += 1
        d_last = bars[-1][0]
        dates[d_last] = dates.get(d_last, 0) + 1
        closes = [c for _, c in bars]
        tags, nums = find_setups(closes)
        if tags:
            mv = round(max_move(closes), 1) + 0.0
            hits.append({"symbol": sym, "setups": tags, "price": round(closes[-1], 2),
                         "close_date": d_last.isoformat(), "rsi": round(nums["rsi"], 1),
                         "volume": int(vol) if vol is not None else None, "max_move_pct": mv,
                         "check_corporate_actions": abs(mv) >= BIG_MOVE})
    hits.sort(key=lambda h: (-(h["price"] * (h["volume"] or 0)), h["symbol"]))  # most rupees traded first
    last_date = max(dates, key=lambda d: (dates[d], d)) if dates else None
    counts["hits"] = len(hits)
    return hits, counts, last_date


# ---------------------------------------------------------------- opening-range breakout

def slot(day, k):
    return datetime.datetime.combine(day, OPEN) + datetime.timedelta(minutes=BAR_MIN * k)


def session_bars(series, day, cutoff):
    """5-minute bars of `day` that are complete at `cutoff` (naive IST),
    on the grid, with a close. Sorted, one per slot."""
    out = {}
    hs, ls = series.get("h"), series.get("l")
    v = series.get("v")
    for i, ts in enumerate(series["t"]):
        c = series["c"][i]
        if c is None:
            continue
        et = ts_to_ist(ts)
        if et.date() != day or et.second or et.minute % BAR_MIN:
            continue  # another day, or the live tick off the grid
        if et.time() < OPEN or et.time() >= CLOSE:
            continue  # pre-open, or a closing print
        if et + datetime.timedelta(minutes=BAR_MIN) > cutoff:
            continue  # still in progress at the cutoff
        out[et] = {"start": et, "c": float(c),
                   "h": None if not hs or hs[i] is None else float(hs[i]),
                   "l": None if not ls or ls[i] is None else float(ls[i]),
                   "v": (v[i] or 0) if v else 0}
    return [out[k] for k in sorted(out)]


def usable(bars, day, cutoff, n_range):
    """Every slot from 9:15 to the cutoff is there, and at least the range."""
    want = int((cutoff - slot(day, 0)).total_seconds() // (BAR_MIN * 60))
    want = min(want, int((datetime.datetime.combine(day, CLOSE) - slot(day, 0)).total_seconds()
                         // (BAR_MIN * 60)))
    if want < n_range or len(bars) != want:
        return False
    return all(b["start"] == slot(day, k) for k, b in enumerate(bars))


def fill_closes(bars, day, cutoff):
    """Yahoo's spark leaves out a 5-minute bar whose close equals the bar before (common on NSE,
    where prices move in 5-paise ticks): carry the last close into each missing slot. Needs the
    9:15 bar; the v8 chart in stage 2 is checked bar for bar."""
    if not bars or bars[0]["start"] != slot(day, 0):
        return bars
    want = int((min(cutoff, datetime.datetime.combine(day, CLOSE)) - slot(day, 0)).total_seconds()
               // (BAR_MIN * 60))
    by = dict((b["start"], b) for b in bars)
    out = []
    for k in range(want):
        b = by.get(slot(day, k))
        if b is None:
            b = {"start": slot(day, k), "c": out[-1]["c"], "h": None, "l": None, "v": 0}
        out.append(b)
    return out


def orb_candidate(bars, n_range):
    """Stage 1, closes only: some completed bar after the range closed at or above
    the highest close of the range. Necessary for a breakout (range high >= any range close)."""
    top = max(b["c"] for b in bars[:n_range])
    return any(b["c"] >= top for b in bars[n_range:])


def orb_hit(bars, n_range):
    """Stage 2, real highs and lows: the first completed bar to CLOSE above the range high."""
    rng = bars[:n_range]
    if any(b["h"] is None or b["l"] is None for b in rng):
        return None
    oh = max(b["h"] for b in rng)
    ol = min(b["l"] for b in rng)
    for k in range(n_range, len(bars)):
        b = bars[k]
        if b["c"] > oh:
            closes_at = b["start"] + datetime.timedelta(minutes=BAR_MIN)
            return {"price": round(b["c"], 2), "at": clock_label(closes_at),
                    "bar_start": b["start"].strftime("%H:%M"), "bar_index": k,
                    "or_high": round(oh, 2), "or_low": round(ol, 2),
                    "pct_over": round((b["c"] / oh - 1) * 100, 2), "_t": closes_at}
    return None


def orb_window(now_utc, at, or_minutes, until, explicit_day=None):
    """-> (day, cutoff naive IST) or raise ScanError with the plain message."""
    now = to_ist(now_utc)
    day = explicit_day or now.date()
    if or_minutes < BAR_MIN or or_minutes % BAR_MIN or or_minutes > 120:
        raise ScanError("--or-minutes wants a multiple of 5 from 5 to 120 (15 is the classic)")
    ok, why = trading_day(day)
    if not ok:
        raise ScanError("No session on %s (%s): the NSE is closed. Run orb on a trading day "
                        "after the opening range, or replay a past day with --offline." % (day_label(day), why))
    range_end = slot(day, or_minutes // BAR_MIN)
    first_close = range_end + datetime.timedelta(minutes=BAR_MIN)
    close_dt = datetime.datetime.combine(day, CLOSE)
    if at is not None:
        cutoff = datetime.datetime.combine(day, at)
        if explicit_day is None and cutoff > now + datetime.timedelta(seconds=59):
            raise ScanError("--at %s is later than now (%s IST)." % (at.strftime("%H:%M"), clock_label(now)))
        if cutoff > close_dt:
            raise ScanError("--at %s is after the %s close on %s." % (at.strftime("%H:%M"), clock_label(close_dt),
                                                                       day_label(day)))
    else:
        cutoff = now.replace(second=0, microsecond=0)
        if cutoff >= close_dt:
            raise ScanError("The NSE closed at %s IST on %s. Replay the session with --at 10:15."
                            % (clock_label(close_dt), day_label(day)))
    if cutoff < first_close:
        raise ScanError("It is %s IST: the %d-minute opening range runs 9:15 to %s and the first bar after it "
                        "closes at %s. Run orb again after %s."
                        % (clock_label(cutoff), or_minutes, clock_label(range_end), clock_label(first_close),
                           clock_label(first_close)))
    if until is not None and cutoff.time() > until:
        raise ScanError("It is %s IST, after %s, your last time for new entries (no_entries_after): an "
                        "opening-range breakout found now is expired. Run orb on the next session after %s, "
                        "or replay today with --at 10:15." % (clock_label(cutoff), until.strftime("%H:%M"),
                                                               clock_label(first_close)))
    return day, cutoff


def scan_orb(stage1, symbols, day, cutoff, or_minutes, min_price=0.0, min_volume=0, confirm=None,
             max_confirm=None, min_turnover=0.0, max_price=None, focus=None):
    """stage1 = {SYM: series} with closes (spark or v8). confirm(sym) -> series with highs/lows
    (None = use the stage-1 series). With confirm and max_confirm, only the max_confirm most
    traded candidates (price x volume so far) are confirmed; the rest are counted as unconfirmed.
    focus: a set of symbols; every scanned chart still counts toward the breadth, but only these
    can be hits. counts["breadth"] = {bar start "HH:MM": share of the scanned charts whose close
    is above their 9:15 bar's close}, and each hit carries the breadth at its trigger bar.
    Returns (hits, counts, failed {sym: why})."""
    n_range = or_minutes // BAR_MIN
    counts = {"requested": len(symbols), "fetched": 0, "unusable": 0, "illiquid": 0, "too_dear": 0,
              "scanned": 0, "candidates": 0, "confirmed": 0, "unconfirmed": 0}
    hits, failed, cands = [], {}, []
    above = {}
    for sym in symbols:
        s = stage1.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = session_bars(s, day, cutoff)
        if s.get("h") is None:
            bars = fill_closes(bars, day, cutoff)  # a spark answer: closes only, unchanged bars left out
        if not usable(bars, day, cutoff, n_range):
            counts["unusable"] += 1
            continue
        vol = sum(b["v"] for b in bars) if s.get("v") else (s.get("meta") or {}).get("regularMarketVolume") or 0
        last = bars[-1]["c"]
        if last < min_price or vol < min_volume or last * vol < min_turnover:
            counts["illiquid"] += 1
            continue
        if max_price and last > max_price:
            counts["too_dear"] += 1
            continue
        counts["scanned"] += 1
        c0 = bars[0]["c"]
        for b in bars:
            k = b["start"].strftime("%H:%M")
            a = above.setdefault(k, [0, 0])
            a[0] += b["c"] > c0
            a[1] += 1
        if focus is not None and sym not in focus:
            continue
        if orb_candidate(bars, n_range):
            cands.append((sym, bars, last * vol))
    counts["candidates"] = len(cands)
    if confirm is not None and max_confirm and len(cands) > max_confirm:
        cands.sort(key=lambda x: -x[2])
        counts["unconfirmed"] = len(cands) - max_confirm
        cands = cands[:max_confirm]
    for sym, bars, _ in cands:
        full = bars
        if confirm is not None:
            try:
                s2 = confirm(sym)
            except ScanError as e:
                failed[sym] = str(e)
                continue
            full = session_bars(s2, day, cutoff)
            if not usable(full, day, cutoff, n_range):
                failed[sym] = "the v8 chart has a missing bar"
                continue
        counts["confirmed"] += 1
        h = orb_hit(full, n_range)
        if h:
            b = above.get(h["bar_start"])
            h["breadth"] = round(b[0] / b[1], 2) if b and b[1] else None
            hits.append(dict({"symbol": sym, "setups": ["orb"]}, **h))
    hits.sort(key=lambda x: (x["_t"], x["symbol"]))
    for h in hits:
        del h["_t"]
    counts["hits"] = len(hits)
    counts["breadth"] = {k: round(a[0] / a[1], 2) for k, a in sorted(above.items()) if a[1]}
    return hits, counts, failed


# ---------------------------------------------------------------- fetching

def progress(a, msg):
    if not getattr(a, "json", False) and not getattr(a, "quiet", False):
        print(msg, file=sys.stderr)


def fetch_spark(symbols, rng, interval, pause, a=None):
    """Batches of 20. -> ({SYM: series}, {SYM: error})."""
    data, failed = {}, {}
    batches = [symbols[i:i + SPARK_MAX] for i in range(0, len(symbols), SPARK_MAX)]
    for k, batch in enumerate(batches):
        if k and pause:
            SLEEP(pause)
        try:
            got = parse_spark(yahoo_get(spark_path(batch, rng, interval)))
        except (ScanError, ValueError) as e:
            for s in batch:
                failed[s] = str(e)
            continue
        for s in batch:
            if s in got:
                data[s] = got[s]
            else:
                failed[s] = "no data from Yahoo"
        if a is not None and len(batches) > 25 and (k + 1) % 50 == 0:
            progress(a, "  spark %d of %d requests" % (k + 1, len(batches)))
    return data, failed


def read_symbols(a, offline_syms=None):
    if a.symbols:
        syms = [plain_symbol(s) for s in re.split(r"[,\s]+", a.symbols.upper()) if s]
    elif a.watchlist:
        syms = symbols_from_file(a.watchlist)
    elif offline_syms is not None and not a.universe:
        syms = sorted(offline_syms)  # offline: every chart in the file, unless a list was given
    else:
        path = a.universe or DEFAULT_UNIVERSE
        if not os.path.exists(path):
            raise ScanError("no %s yet: run `scan.py universe` first (Nifty 500 by default), or pass --symbols"
                            % path)
        syms = symbols_from_file(path)
    out = []
    for s in syms:
        if s not in out:
            out.append(s)
    if a.limit:
        out = out[:a.limit]
    if not out:
        raise ScanError("no symbols to scan")
    return out


def symbols_from_file(path):
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if text.lstrip().startswith(("{", "[")):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        items = doc.get("hits", []) if isinstance(doc, dict) else doc
        return [plain_symbol(str(x.get("symbol") if isinstance(x, dict) else x)) for x in items if x]
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(plain_symbol(ln.split("|")[0]))
    return out


def read_config(path):
    if not path or not os.path.exists(path):
        cfg = {}
    else:
        try:
            with open(path, encoding="utf-8") as fh:
                cfg = json.load(fh)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        cfg = cfg if isinstance(cfg, dict) else {}
    load_holidays(cfg)
    return cfg



def affordable_price(cfg):
    """The most one share can cost and still be bought in this account, from trader/config.json:
    budget minus the cash buffer, then the position cap and the max order. None without a budget."""
    try:
        budget = float(cfg.get("budget") or 0)
    except (TypeError, ValueError):
        return None
    if budget <= 0:
        return None
    cap = budget * (1 - float(cfg.get("cash_buffer_pct") or 0) / 100.0)
    if cfg.get("max_position_pct"):
        cap = min(cap, budget * float(cfg["max_position_pct"]) / 100.0)
    if cfg.get("max_order_inr"):
        cap = min(cap, float(cfg["max_order_inr"]))
    return round(cap, 2)


def max_price_for(a, cfg):
    """--max-price wins (0 = no cap); otherwise what the config's account can afford."""
    if a.max_price is not None:
        return a.max_price or None
    return affordable_price(cfg)

def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def indian_digits(whole):
    """'12345678' -> '1,23,45,678' (Indian grouping)."""
    if len(whole) <= 3:
        return whole
    head, tail = whole[:-3], whole[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups + [tail])


def inr(x, dp=2):
    """1234567.5 -> '₹12,34,567.50'."""
    neg = x < 0
    s = "%.*f" % (dp, abs(x))
    whole, _, frac = s.partition(".")
    return ("-" if neg else "") + "₹" + indian_digits(whole) + ("." + frac if frac else "")


def crore(x):
    """Rupees -> '₹10 crore'."""
    return "₹%s crore" % _n(x / CRORE)


def count(n):
    return indian_digits(str(int(n)))


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


# ---------------------------------------------------------------- commands

def nse_get(rel, cached):
    """GET an NSE archive file: plain UA, 20 seconds, one retry after a short pause."""
    last = "no answer"
    for attempt in (0, 1):
        if attempt:
            SLEEP(2)
        try:
            return http_get(NSE_ARCHIVES + rel, timeout=20, ua=NSE_UA)
        except urllib.error.HTTPError as e:
            last = "HTTP %d" % e.code
            e.close()
        except (urllib.error.URLError, OSError) as e:
            last = str(getattr(e, "reason", e))
    raise ScanError("NSE archives did not answer (%s for %s, twice)%s" % (
        last, rel.split("/")[-1], ("; the cached %s is still usable" % cached) if os.path.exists(cached) else
        "; try again in a few minutes"))


def cmd_universe(a):
    t0 = time.time()
    if a.universe not in UNIVERSES:
        raise ScanError("--universe is nifty50, nifty500 or all")
    rel, title = UNIVERSES[a.universe]
    fname = rel.split("/")[-1]
    series = tuple(s for s in re.split(r"[,\s]+", (a.series or "EQ").upper()) if s)
    if a.universe != "all" and a.series:
        raise ScanError("--series is for --universe all (index lists are series EQ)")
    if a.offline:
        p = os.path.join(a.offline, fname) if os.path.isdir(a.offline) else a.offline
        if not os.path.exists(p):
            raise ScanError("no %s in %s" % (fname, a.offline))
        with open(p, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    else:
        text = nse_get(rel, a.out)
    kept, counts = build_universe(text, series)
    if not a.no_write:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write("# %s, %s (series %s), fetched %s\n" % (
                title, fname, ",".join(series),
                to_ist(parse_now(None)).strftime("%Y-%m-%d %H:%M IST")))
            for sym, name in kept:
                fh.write("%s|%s\n" % (sym, name))
    dropped = {k: v for k, v in counts.items() if k not in ("keep", "rows")}
    if a.json:
        print(json.dumps({"universe": a.universe, "count": len(kept), "rows": counts.get("rows", 0),
                          "series": list(series), "dropped": dropped, "out": None if a.no_write else a.out,
                          "seconds": round(time.time() - t0, 1)}, indent=2))
    else:
        print("NSE %s (%s): %s rows." % (title, fname, count(counts.get("rows", 0))))
        print("Kept %s symbols (series %s)." % (count(len(kept)), ",".join(series)))
        if dropped:
            print("Dropped: " + ", ".join("%s %s" % (count(v), k)
                                          for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])) + ".")
        if not a.no_write:
            print("Wrote %s (one SYMBOL|Name a line)." % a.out)
    return 0 if kept else 1


def cmd_daily(a):
    t0 = time.time()
    max_price = max_price_for(a, read_config(a.config))
    now = parse_now(a.now)
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
    symbols = read_symbols(a, offline_syms)
    if not a.offline:
        progress(a, "Fetching daily closes for %s symbols (%d spark requests)..."
                 % (count(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, "3mo", "1d", a.pause, a)
    min_turnover = a.min_turnover * CRORE
    hits, counts, last_date = scan_daily(data, symbols, now, a.min_price, a.min_volume, min_turnover, max_price)
    nfailed = len(symbols) - counts["fetched"]
    as_of = ("%s close" % last_date.isoformat()) if last_date else None
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "daily",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "source": "yahoo", "exchange": "NSE", "currency": "INR",
           "filters": {"min_price": a.min_price, "min_volume": a.min_volume, "min_turnover_crore": a.min_turnover,
                       "max_price": max_price},
           "note": NOTE, "hits": hits}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2, ensure_ascii=False))
        return 0 if hits else 1
    local = to_ist(now)
    print("Daily scan, %s IST, closes through %s (Yahoo spark, daily closes, split-adjusted)." % (
        local.strftime("%a %Y-%m-%d %H:%M"), last_date.isoformat() if last_date else "nothing"))
    floor = "%s+" % inr(a.min_price, 0 if a.min_price == int(a.min_price) else 2)
    if a.min_turnover:
        floor += " and %s+ traded" % crore(min_turnover)
    if a.min_volume:
        floor += " and %s+ shares" % count(a.min_volume)
    print("Fetched %s of %s charts%s. %s passed the liquidity filter (%s)%s; %s scanned." % (
        count(counts["fetched"]), count(len(symbols)),
        (" (%s failed or had no data)" % count(nfailed)) if nfailed else "",
        count(counts["fetched"] - counts["illiquid"]), floor,
        (", %d had under %d days" % (counts["short"], MIN_DAILY_BARS)) if counts["short"] else "",
        count(counts["scanned"])))
    if counts["too_dear"]:
        print("Left out %s priced over %s, more than one share costs in your account (--max-price 0 shows them)."
              % (count(counts["too_dear"]), inr(max_price)))
    if hits:
        per = [(k, sum(1 for h in hits if k in h["setups"])) for k, _ in SETUPS]
        print("%d chart%s matched a setup: %s." % (len(hits), "" if len(hits) == 1 else "s",
                                                  ", ".join("%d %s" % (n, LABEL[k]) for k, n in per if n)))
        print("Most traded first (price x volume):")
    else:
        print("No setups.")
    for h in hits[:a.show]:
        print("  %-11s %12s  RSI %5.1f  %s%s" % (
            h["symbol"], inr(h["price"]), h["rsi"], ", ".join(LABEL[t] for t in h["setups"]),
            ("  [%+.1f%% day: check corporate actions]" % h["max_move_pct"]) if h["check_corporate_actions"] else ""))
    if len(hits) > a.show:
        print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    if not a.no_write:
        print("Wrote %s (mode daily, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: pick one chart, then /trader-news SYMBOL.")
    return 0 if hits else 1


def cmd_orb(a):
    t0 = time.time()
    cfg = read_config(a.config)
    max_price = max_price_for(a, cfg)
    now = parse_now(a.now)
    at = parse_hhmm(a.at) if a.at else None
    until = parse_hhmm(a.until or cfg.get("no_entries_after") or DEFAULT_UNTIL, "--until")
    data = failed = None
    explicit_day = None
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
        if not a.now:
            days = [ts_to_ist(s["t"][-1]).date() for s in data.values() if s["t"]]
            if days:
                explicit_day = max(days)
                if at is None:
                    raise ScanError("offline replay: give --at HH:MM or --now \"YYYY-MM-DD HH:MM\"")
    day, cutoff = orb_window(now, at, a.or_minutes, until, explicit_day)
    symbols = read_symbols(a, offline_syms)
    confirm = None
    if not a.offline:
        today = to_ist(parse_now(None)).date()
        if (today - day).days > 6:
            raise ScanError("Yahoo's free 5-minute spark history is short: replay %s with --offline"
                            % day.isoformat())
        rng = "1d" if day == today else "5d"
        progress(a, "Stage 1: 5-minute closes for %s symbols (%d spark requests)..."
                 % (count(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
        data, failed = fetch_spark(symbols, rng, "%dm" % BAR_MIN, a.pause, a)
        done = []

        def confirm(sym):
            if a.pause:
                SLEEP(a.pause)
            done.append(sym)
            if len(done) % 50 == 0:
                progress(a, "  stage 2: %d v8 charts so far" % len(done))
            return parse_chart(yahoo_get(chart_path(sym, rng, "%dm" % BAR_MIN)), sym)
    focus = None
    if a.focus:
        focus = {line.split("|")[0].strip().upper() for line in open(a.focus, encoding="utf-8")
                 if line.strip() and not line.startswith("#")}
    hits, counts, failed2 = scan_orb(data, symbols, day, cutoff, a.or_minutes, a.min_price, a.min_volume, confirm,
                                     a.max_confirm, a.min_turnover * CRORE, max_price, focus)
    failed = dict(failed or {})
    failed.update(failed2)
    nfailed = len([s for s in symbols if s in failed])
    as_of = "%s %s IST" % (day.isoformat(), cutoff.strftime("%H:%M"))
    doc = {"created_by": "trader-scanner", "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": "orb",
           "as_of": as_of, "universe": len(symbols), "scanned": counts["scanned"], "failed": nfailed,
           "unconfirmed": counts["unconfirmed"], "source": "yahoo", "exchange": "NSE", "currency": "INR",
           "or_minutes": a.or_minutes, "interval": "%dm" % BAR_MIN,
           "breadth": counts["breadth"], "focus": os.path.basename(a.focus) if a.focus else None,
           "filters": {"min_price": a.min_price, "min_volume": a.min_volume, "min_turnover_crore": a.min_turnover,
                       "max_price": max_price},
           "note": NOTE, "hits": hits}
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2, ensure_ascii=False))
        return 0 if hits else 1
    print("Opening-range breakout scan, %s %s IST: %d-minute range (9:15 to %s), 5-minute bars, Yahoo."
          % (day_label(day), clock_label(cutoff), a.or_minutes, clock_label(slot(day, a.or_minutes // BAR_MIN))))
    print("Fetched %s of %s charts%s; %s usable%s; %s candidates, %s confirmed with real highs and lows."
          % (count(counts["fetched"]), count(len(symbols)),
             (" (%s failed or had no data)" % count(nfailed)) if nfailed else "",
             count(counts["scanned"]),
             (" (%s under the price / volume floor)" % count(counts["illiquid"])) if counts["illiquid"] else "",
             count(counts["candidates"]), count(counts["confirmed"])))
    if counts["too_dear"]:
        print("Left out %s priced over %s, more than one share costs in your account (--max-price 0 shows them)."
              % (count(counts["too_dear"]), inr(max_price)))
    if counts["breadth"]:
        k = max(counts["breadth"])
        print("Market breadth at the %s bar: %.0f%% of %s scanned charts are above their 9:15 close%s."
              % (k, 100 * counts["breadth"][k], count(counts["scanned"]),
                 "" if counts["breadth"][k] > 0.5 else " (under half: a weak tape for breakouts)"))
    if a.focus:
        print("Hits only from the %s focus list." % os.path.basename(a.focus))
    if counts["unconfirmed"]:
        print("PARTIAL: %s more candidates were not checked (only the %s most traded are; --max-confirm 0 "
              "checks all)." % (count(counts["unconfirmed"]), count(a.max_confirm)))
    if hits:
        print("%d of %s charts closed above their opening-range high by %s:"
              % (len(hits), ("the %s checked" % count(counts["confirmed"])) if counts["unconfirmed"]
                 else count(counts["scanned"]), clock_label(cutoff)))
        for h in hits[:a.show]:
            print("  %8s  %-11s %12s  range %s to %s  %+.2f%% over%s" % (
                h["at"], h["symbol"], inr(h["price"]), _p(h["or_low"]), _p(h["or_high"]), h["pct_over"],
                ("  breadth %.0f%%" % (100 * h["breadth"])) if h.get("breadth") is not None else ""))
        if len(hits) > a.show:
            print("  ... and %d more in the watchlist (--show N for more)." % (len(hits) - a.show))
    else:
        print("No chart closed above its opening-range high by %s." % clock_label(cutoff))
    if not a.no_write:
        print("Wrote %s (mode orb, %d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: pick one chart, then /trader-news SYMBOL and /trader-entry SYMBOL.")
    return 0 if hits else 1


def _p(x):
    return inr(x)[1:]


def main(argv=None):
    ap = argparse.ArgumentParser(description="Chart Scanner (trader-scanner): NSE daily setups and "
                                             "opening-range breakouts.")
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("universe", help="download an NSE list -> trader/universe.txt")
    p.add_argument("--universe", default="nifty500", choices=sorted(UNIVERSES),
                   help="nifty500 (default), nifty50, or all (EQUITY_L)")
    p.add_argument("--series", help="with --universe all: series to keep, comma-separated (default EQ; EQ,BE)")
    p.add_argument("--out", default=DEFAULT_UNIVERSE)
    p.add_argument("--offline", metavar="PATH", help="the NSE CSV, or a folder holding it")
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--json", action="store_true")

    def common(p, min_price, min_volume, min_turnover):
        g = p.add_mutually_exclusive_group()
        g.add_argument("--symbols", help="comma-separated NSE symbols instead of the universe")
        g.add_argument("--watchlist", metavar="FILE", help="a watchlist.json (hits) or a text file of symbols")
        p.add_argument("--universe", help="symbol list, one SYMBOL|Name a line (default %s)" % DEFAULT_UNIVERSE)
        p.add_argument("--limit", type=int, help="scan only the first N symbols")
        p.add_argument("--min-price", type=float, default=min_price, help="rupees (default %s)" % _n(min_price))
        p.add_argument("--min-volume", type=int, default=min_volume, help="shares (default %d)" % min_volume)
        p.add_argument("--max-price", type=float, default=None,
                       help="leave out shares above this many rupees (default: what one share can cost in "
                            "the trader/config.json account; 0 = no cap)")
        p.add_argument("--min-turnover", type=float, default=min_turnover,
                       help="price x volume, in rupees crore (default %s)" % _n(min_turnover))
        p.add_argument("--offline", metavar="PATH", help="fixture folder or file instead of the network")
        p.add_argument("--now", help='pretend it is this time ("2026-11-27 10:15" IST, or ...Z)')
        p.add_argument("--out", default="trader/watchlist.json")
        p.add_argument("--no-write", action="store_true")
        p.add_argument("--pause", type=float, default=PAUSE, help="seconds between requests (%.1f)" % PAUSE)
        p.add_argument("--show", type=int, default=50, help="hits to print (all are written)")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--quiet", action="store_true")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="pre-market setups from daily closes")
    common(p, 10.0, 0, 10.0)
    p = sub.add_parser("orb", help="opening-range breakouts so far today")
    common(p, 10.0, 0, 0.0)
    p.add_argument("--or-minutes", type=int, default=15)
    p.add_argument("--max-confirm", type=int, default=MAX_CONFIRM,
                   help="v8 charts to fetch in stage 2, most traded first (%d; 0 = all)" % MAX_CONFIRM)
    p.add_argument("--at", help="cut the clock at this IST time, HH:MM")
    p.add_argument("--focus", metavar="FILE",
                   help="only these symbols can be hits (one SYMBOL a line); the whole universe still sets the breadth")
    p.add_argument("--until", help="no new entries after HH:MM (default: config no_entries_after, %s)"
                   % DEFAULT_UNTIL)
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"universe": cmd_universe, "daily": cmd_daily, "orb": cmd_orb}[a.cmd](a)
    except ScanError as e:
        print("scan.py: %s" % e, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("scan.py: stopped", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
