#!/usr/bin/env python3
"""Mutual fund portfolio reader for trader-copycat. Standard library only.

India has no 13F. What it has is better for copying: SEBI makes every AMC
publish each scheme's full portfolio every month (debt schemes every
fortnight too), on its own website, within about 10 days of the month end.
This tool reads one of those files and rebuilds the scheme's NSE-listed
stock holdings as weights you can copy.

    python3 mfport.py sheets FILE                           # which schemes are in this file
    python3 mfport.py holdings FILE --scheme "flexi cap"    # the portfolio, by % of net assets
    python3 mfport.py diff OLD_FILE NEW_FILE --scheme ppfcf # new / added / trimmed / sold out
    python3 mfport.py copy FILE --scheme ppfcf --top 10 --out trader/targets.json

Files: .xlsx (read with zipfile + xml.etree, no Excel needed) and .csv.
Old binary .xls files are out of scope: open them in Excel, LibreOffice or
Google Sheets and save as .xlsx or .csv. Some AMCs name a real .xlsx file
".xls"; the tool looks at the bytes, not the name, and reads those fine.
A downloaded file is untrusted data: it is only parsed, never run, and
files with a DOCTYPE, or far bigger than any real disclosure, are refused.

How a sheet is read:
  - The header row is the first row with an ISIN column and a "% to NAV" /
    "% of NAV" / "% to Net Assets" / "% to AUM" column. Name, industry,
    quantity and market value columns are found by their header text.
  - Rows without an ISIN are section labels ("Equity & Equity related",
    "Arbitrage", "(b) Reits", "Money Market Instruments", "TREPS"...) or
    totals. Reading stops at the GRAND TOTAL row, so the derivatives table
    that follows it is never read as holdings.
  - % columns stored as fractions (0.0749) are turned into percent (7.49).

What can be copied, and what cannot:
  - Indian equity (ISIN INE...01..., or IN9 partly paid) that NSE lists:
    mapped ISIN -> NSE symbol with NSE's EQUITY_L.csv. These are copied.
  - Indian equity NSE does not list (BSE-only, unlisted, suspended): shown,
    never copied.
  - Arbitrage / hedged equity: the fund owns the share and is short the same
    share in futures, a cash-and-carry trade, not a view on the stock. Shown,
    never copied.
  - Foreign stocks, REITs / InvITs, bonds, CDs, CPs, T-bills, mutual fund
    units, TREPS / repo, cash and net receivables: summed into the breakdown
    so the stock sleeve is honest, never copied.

EQUITY_L.csv comes from https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv
(User-Agent "day-trader-skill/2.0", 20 seconds, one retry) and is cached in
trader/EQUITY_L.csv for 7 days. --equity-list PATH uses a file you have,
--offline never touches the network.

Weights: pct_of_nav is the scheme's own "% to net assets" figure. "copy"
keeps the copyable stocks you pick and scales their pct_of_nav so they sum
to 100, rounded to 2 decimals.

Education and tooling, not investment advice. It never places an order.
"""

import argparse
import csv
import datetime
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
import urllib.request
import zipfile
import xml.etree.ElementTree as ET

NSE_UA = "day-trader-skill/2.0"  # nsearchives refuses a User-Agent that carries a URL
EQUITY_L_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
DEFAULT_CACHE = "trader/EQUITY_L.csv"
CACHE_DAYS = 7
SLEEP = time.sleep  # tests swap this out
MAX_PART = 64 * 1024 * 1024  # bytes of XML we will read from one part of an .xlsx
MAX_CSV = 32 * 1024 * 1024
HEADER_SCAN = 60  # rows to look through for the header
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELNS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKGREL = "{http://schemas.openxmlformats.org/package/2006/relationships}"
ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}

COPYABLE = "equity"
KINDS = [
    ("equity", "NSE-listed Indian stocks (copyable)"),
    ("equity_unmapped", "Indian stocks NSE does not list (BSE-only, unlisted, suspended)"),
    ("arbitrage", "arbitrage / hedged stock (long share, short future)"),
    ("foreign", "foreign stocks"),
    ("reit", "REITs and InvITs"),
    ("debt", "bonds, CDs, CPs, T-bills, G-secs"),
    ("fund_units", "mutual fund units"),
    ("cash", "TREPS / repo, cash, net receivables and other"),
]
KIND_LABEL = dict(KINDS)
SHORT = {"equity": "NSE stock", "equity_unmapped": "not on NSE", "arbitrage": "arbitrage",
         "foreign": "foreign", "reit": "REIT/InvIT", "debt": "debt", "fund_units": "MF units", "cash": "cash"}

CAVEATS = [
    "A monthly portfolio is a snapshot of the last day of the month, published up to 10 days later."
    " The fund may have bought or sold since.",
    "Only the fund's NSE-listed Indian stocks are copied. Its cash, debt, foreign stocks, REITs,"
    " arbitrage and derivatives are left out, so the copy is more concentrated in stocks than the fund.",
    "Copying a fund's holdings does not copy its results: you buy later, at other prices, without its"
    " cash buffer, its trading inside the month, its costs or its taxes.",
    "Education and tooling, not investment advice. Consult a SEBI-registered adviser. Nothing here"
    " places an order.",
]


class MfError(Exception):
    pass


# ---------------------------------------------------------------- formatting

def indian_digits(s):
    """'1234567' -> '12,34,567'."""
    if len(s) <= 3:
        return s
    head, tail = s[:-3], s[-3:]
    groups = []
    while len(head) > 2:
        groups.insert(0, head[-2:])
        head = head[:-2]
    if head:
        groups.insert(0, head)
    return ",".join(groups) + "," + tail


def inr(x, dp=2):
    """1234567.5 -> '₹12,34,567.50'."""
    neg = x < 0
    s = "%.*f" % (dp, abs(x))
    whole, _, frac = s.partition(".")
    return ("-" if neg else "") + "₹" + indian_digits(whole) + ("." + frac if frac else "")


def crore_from_lakh(lakh):
    """Rs lakh -> '₹1,46,784.53 crore'."""
    return inr(lakh / 100.0) + " crore"


def count(n):
    n = float(n)
    if n == int(n):
        return ("-" if n < 0 else "") + indian_digits(str(abs(int(n))))
    return "%.3f" % n


# ---------------------------------------------------------------- reading files

def sniff(path):
    """'xlsx', 'xls' (old binary), 'csv' or raise. By content, not by name."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(2048)
    except OSError as e:
        raise MfError("cannot read %s: %s" % (path, e))
    if head.startswith(b"PK\x03\x04"):
        return "xlsx"
    if head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "xls"
    low = head.lower().lstrip()
    if low.startswith(b"<") and (b"<html" in low or b"<table" in low or b"<!doctype" in low or b"<?xml" in low):
        return "html"
    if b"\x00" in head:
        raise MfError("%s is not a spreadsheet this tool can read (binary content)" % path)
    return "csv"


def _read_part(z, name):
    try:
        info = z.getinfo(name)
    except KeyError:
        return None
    if info.file_size > MAX_PART:
        raise MfError("refusing %s: one part is %d MB, far bigger than any real disclosure"
                      % (name, info.file_size // (1024 * 1024)))
    data = z.read(name)
    if b"<!DOCTYPE" in data[:4096].upper() or b"<!ENTITY" in data.upper():
        raise MfError("refusing %s: it carries a DOCTYPE / ENTITY declaration" % name)
    return data


def col_index(ref):
    """'B12' -> 1, 'AA3' -> 26."""
    n = 0
    for ch in ref:
        if ch.isalpha():
            n = n * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return n - 1


def _cell_text(el, strings):
    t = el.get("t")
    if t == "inlineStr":
        return "".join(x.text or "" for x in el.iter(NS + "t"))
    v = el.find(NS + "v")
    if v is None or v.text is None:
        return ""
    if t == "s":
        try:
            return strings[int(v.text)]
        except (ValueError, IndexError):
            return ""
    if t == "b":
        return "TRUE" if v.text == "1" else "FALSE"
    return v.text  # n, str (formula result), e (error text)


def read_xlsx(path):
    """An .xlsx file -> [(sheet name, rows)], rows a list of lists of strings."""
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise MfError("%s is not a readable .xlsx (%s)" % (path, e))
    with z:
        wb = _read_part(z, "xl/workbook.xml")
        if wb is None:
            raise MfError("%s is a zip file but not an Excel workbook (no xl/workbook.xml)" % path)
        strings = []
        ss = _read_part(z, "xl/sharedStrings.xml")
        if ss is not None:
            for si in ET.fromstring(ss).iter(NS + "si"):
                strings.append("".join(t.text or "" for t in si.iter(NS + "t")))
        targets = {}
        rels = _read_part(z, "xl/_rels/workbook.xml.rels")
        if rels is not None:
            for r in ET.fromstring(rels).iter(PKGREL + "Relationship"):
                tgt = r.get("Target", "")
                tgt = tgt.lstrip("/")
                if not tgt.startswith("xl/"):
                    tgt = "xl/" + tgt
                targets[r.get("Id")] = tgt
        sheets = []
        for i, sh in enumerate(ET.fromstring(wb).iter(NS + "sheet"), 1):
            name = sh.get("name") or "Sheet%d" % i
            part = targets.get(sh.get(RELNS + "id"), "xl/worksheets/sheet%d.xml" % i)
            data = _read_part(z, part)
            if data is None:
                continue
            rows = []
            for row in ET.fromstring(data).iter(NS + "row"):
                cells = {}
                for j, c in enumerate(row.findall(NS + "c")):
                    ref = c.get("r")
                    k = col_index(ref) if ref else j
                    txt = _cell_text(c, strings)
                    if txt != "":
                        cells[k] = txt
                try:
                    r_no = int(row.get("r")) - 1
                except (TypeError, ValueError):
                    r_no = len(rows)
                while len(rows) < r_no:
                    rows.append([])
                width = max(cells) + 1 if cells else 0
                rows.append([cells.get(k, "") for k in range(width)])
            sheets.append((name, rows))
    return sheets


def read_csv(path):
    if os.path.getsize(path) > MAX_CSV:
        raise MfError("refusing %s: far bigger than any real disclosure" % path)
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    rows = [list(r) for r in csv.reader(io.StringIO(text))]
    name = os.path.splitext(os.path.basename(path))[0]
    return [(name, rows)]


def read_workbook(path):
    kind = sniff(path)
    if kind == "xls":
        raise MfError("%s is an old binary Excel .xls file, which this tool does not read."
                      " Open it in Excel, LibreOffice or Google Sheets and save it as .xlsx or .csv,"
                      " then run again." % path)
    if kind == "html":
        raise MfError("%s is an HTML or XML page, not a spreadsheet. Some AMC sites send a web page"
                      " named .xls: open it in a spreadsheet app and save as .xlsx or .csv." % path)
    if kind == "xlsx":
        return read_xlsx(path)
    return read_csv(path)


# ---------------------------------------------------------------- parsing a sheet

def norm(s):
    return " ".join(str(s or "").replace("\xa0", " ").split()).strip()


def to_number(s):
    """'1,23,456.7' -> 123456.7, '(12)' -> -12, '$0.00%' -> 0.0, 'NIL' -> None.

    Returns (value, was_percent_text)."""
    t = norm(s)
    if not t:
        return None, False
    pct = "%" in t
    t = t.replace(",", "").replace("$", "").replace("%", "").replace("₹", "").strip()
    t = t.replace("Rs.", "").replace("Rs", "").strip()
    neg = t.startswith("(") and t.endswith(")")
    if neg:
        t = t[1:-1]
    try:
        v = float(t)
    except ValueError:
        return None, False
    return (-v if neg else v), pct


PCT_KEYS = ("% to nav", "% of nav", "% to net asset", "% of net asset", "% to aum", "% of aum",
            "% to net assets", "% of net assets", "percentage to nav", "% nav", "% to total net assets",
            "% to scheme nav", "% of total nav")


def _is_pct_header(h):
    h = h.lower()
    if any(k in h for k in PCT_KEYS):
        return True
    return ("%" in h or "percent" in h) and ("nav" in h or "net asset" in h or "aum" in h)


def _header_cols(cells):
    """Map column roles from header cells (already lower-cased, normalised)."""
    cols = {}
    for k, h in enumerate(cells):
        if not h:
            continue
        if "isin" in h and "isin" not in cols:
            cols["isin"] = k
        elif _is_pct_header(h) and "pct" not in cols:
            cols["pct"] = k
        elif ("industry" in h or "sector" in h or "rating" in h) and "industry" not in cols:
            cols["industry"] = k
        elif ("quantity" in h or "no. of shares" in h or "no of shares" in h or h == "units"
              or "shares" == h) and "qty" not in cols:
            cols["qty"] = k
        elif ("market" in h or "fair value" in h or "value" in h) and "%" not in h and "value" not in cols:
            cols["value"] = k
            cols["value_header"] = h
        elif ("name" in h or "instrument" in h or "company" in h or "issuer" in h or "security" in h) \
                and "name" not in cols:
            cols["name"] = k
    return cols


def find_header(rows):
    """Return (row index, cols) of the holdings header, or raise."""
    for i, row in enumerate(rows[:HEADER_SCAN]):
        cells = [norm(c).lower() for c in row]
        cols = _header_cols(cells)
        if "isin" not in cols or "pct" not in cols:
            # a header split over two rows: join each column with the next row's text
            if i + 1 < len(rows):
                nxt = [norm(c).lower() for c in rows[i + 1]]
                width = max(len(cells), len(nxt))
                joined = [norm((cells[k] if k < len(cells) else "") + " " + (nxt[k] if k < len(nxt) else ""))
                          for k in range(width)]
                cols = _header_cols(joined)
                if "isin" in cols and "pct" in cols:
                    return i + 1, _fill_name(cols, rows, i + 2)
            continue
        return i, _fill_name(cols, rows, i + 1)
    raise MfError("no holdings header found: no row with both an ISIN column and a"
                  " '%% to NAV' / '%% to Net Assets' column in the first %d rows" % HEADER_SCAN)


def _fill_name(cols, rows, start):
    if "name" in cols:
        return cols
    # the text column left of the ISIN that most often holds words
    best, best_n = None, 0
    for k in range(cols["isin"]):
        n = sum(1 for r in rows[start:start + 80] if k < len(r) and re.search(r"[A-Za-z]{3}", norm(r[k])))
        if n > best_n:
            best, best_n = k, n
    if best is None:
        raise MfError("found the ISIN and % columns but no instrument name column")
    cols["name"] = best
    return cols


def value_scale(header):
    """Multiplier that turns the market value column into Rs lakh."""
    h = (header or "").lower()
    if "crore" in h or " cr" in h or "(cr" in h:
        return 100.0
    if "lakh" in h or "lac" in h:
        return 1.0
    if "000" in h or "thousand" in h:
        return 0.01
    return 1e-5  # plain rupees


def parse_date_text(text):
    """Find the 'as on' date in title text. Returns ISO date or None."""
    t = norm(text)
    m = re.search(r"([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", t)
    if m and m.group(1)[:3].lower() in MONTHS:
        return _iso(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)))
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?[\s\-/.]+([A-Za-z]{3,9})[\s\-/.,]+(\d{2,4})", t)
    if m and m.group(2)[:3].lower() in MONTHS:
        y = int(m.group(3))
        return _iso(y + 2000 if y < 100 else y, MONTHS[m.group(2)[:3].lower()], int(m.group(1)))
    m = re.search(r"(\d{1,2})[\-/.](\d{1,2})[\-/.](\d{4})", t)
    if m:
        return _iso(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
    if m:
        return _iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def _iso(y, mo, d):
    try:
        return datetime.date(y, mo, d).isoformat()
    except ValueError:
        return None


def section_kind(label):
    """What a section label says about the rows under it (None = no change)."""
    s = label.lower()
    if "arbitrage" in s or "hedg" in s:
        return "arbitrage"
    if "foreign" in s or "overseas" in s or "adr" in s.split() or "gdr" in s.split():
        return "foreign"
    if "reit" in s or "invit" in s:
        return "reit"
    if any(k in s for k in ("money market", "debt", "bond", "debenture", "certificate of deposit",
                            "commercial paper", "treasury", "t-bill", "government", "g-sec", "gsec",
                            "state development", "sdl", "securitised", "ptc")):
        return "debt"
    if "mutual fund" in s or "fund units" in s or "units of" in s or "etf" in s.split():
        return "fund_units"
    if any(k in s for k in ("treps", "repo", "cblo", "cash", "net receivable", "net current",
                            "margin", "deposit")):
        return "cash"
    if "equity" in s or "listed" in s or "shares" in s:
        return "equity"
    return None


def classify_isin(isin, section):
    """The kind of one ISIN row before the NSE lookup."""
    if not isin.startswith("IN"):
        return "foreign"
    if section == "arbitrage" and (isin.startswith("INE") or isin.startswith("IN9")):
        return "arbitrage"
    if isin.startswith("INF"):
        return "fund_units"
    if isin[2] in "0123456789" and not isin.startswith("IN9"):
        return "debt"  # G-secs, T-bills, SDLs: IN0..., IN1..., IN2..., IN3...
    if section == "reit":
        return "reit"
    code = isin[7:9]
    if code == "01" or isin.startswith("IN9"):
        return "equity"
    if section in ("debt", "cash", "fund_units", "foreign"):
        return section
    return "debt" if section not in ("equity", None) else "other_in"


def parse_sheet(rows, sheet=""):
    """One sheet -> {'meta', 'rows'} with every ISIN row in %."""
    h, cols = find_header(rows)
    title_lines = [norm(c) for r in rows[:h] for c in r if norm(c)]
    names = [line for line in title_lines
             if re.search(r"[A-Za-z]{3}", line) and "portfolio" not in line.lower()[:40]
             and not re.match(r"^(name of|as on|as of)", line.lower())]
    fundish = [line for line in names if re.search(r"\b(fund|scheme|etf|plan)\b", line, re.I)]
    scheme = (fundish or names or [""])[0]
    scheme = re.split(r"\s*\(", scheme)[0].strip() if scheme else sheet
    as_of = None
    for line in title_lines:
        as_of = parse_date_text(line)
        if as_of:
            break
    vscale = value_scale(cols.get("value_header"))
    out = []
    section = None
    labels = []
    grand = None
    end = len(rows)
    for ri in range(h + 1, len(rows)):
        r = rows[ri]
        cell = lambda k: norm(r[k]) if k is not None and k < len(r) else ""
        name = cell(cols["name"])
        isin = cell(cols["isin"]).upper().replace(" ", "")
        if not ISIN_RE.match(isin):
            text = name or next((norm(c) for c in r if re.search(r"[A-Za-z]{3}", norm(c))), "")
            low = text.lower()
            if "grand total" in low or low in ("net assets", "total net assets"):
                pv, ptxt = to_number(cell(cols["pct"]))
                vv, _ = to_number(cell(cols.get("value")))
                grand = {"pct": pv, "pct_text": ptxt, "value_lakh": vv * vscale if vv is not None else None}
                end = ri + 1
                break
            if text and not low.startswith(("sub total", "subtotal", "total")):
                pv, ptxt = to_number(cell(cols["pct"]))
                k = section_kind(text)
                if k:
                    section = k
                labels.append(text)
                if pv is not None and k == "cash":
                    # a cash line carries its own % (TREPS, Net Receivables): keep it
                    vv, _ = to_number(cell(cols.get("value")))
                    out.append({"isin": "", "name": text, "industry": "", "quantity": None,
                                "value_lakh": vv * vscale if vv is not None else None,
                                "pct_raw": pv, "pct_text": ptxt, "kind": "cash", "section": text})
            continue
        pv, ptxt = to_number(cell(cols["pct"]))
        qv, _ = to_number(cell(cols.get("qty")))
        vv, _ = to_number(cell(cols.get("value")))
        out.append({"isin": isin, "name": name, "industry": cell(cols.get("industry")),
                    "quantity": qv, "value_lakh": vv * vscale if vv is not None else None,
                    "pct_raw": pv, "pct_text": ptxt, "kind": classify_isin(isin, section),
                    "section": labels[-1] if labels else ""})
    # fraction or percent? AMCs that store 7.49 % as 0.0749 let Excel format it.
    numeric = [x["pct_raw"] for x in out if x["pct_raw"] is not None and not x["pct_text"]]
    if grand and grand["pct"] is not None and not grand["pct_text"]:
        fraction = abs(grand["pct"]) <= 1.5
    else:
        fraction = bool(numeric) and sum(abs(v) for v in numeric) <= 1.5
    for x in out:
        v = x.pop("pct_raw")
        t = x.pop("pct_text")
        x["pct_of_nav"] = None if v is None else round(v * 100.0 if (fraction and not t) else v, 4)
    total_lakh = grand["value_lakh"] if grand and grand.get("value_lakh") else None
    if total_lakh is None:
        vals = [x["value_lakh"] for x in out if x["value_lakh"] is not None]
        total_lakh = sum(vals) if vals else None
    for x in out:  # a row without a % gets one from its value
        if x["pct_of_nav"] is None and x["value_lakh"] is not None and total_lakh:
            x["pct_of_nav"] = round(100.0 * x["value_lakh"] / total_lakh, 4)
    derivs = parse_derivatives(rows[end:], fraction) if grand else []
    unmatched = apply_hedges(out, derivs)
    meta = {"scheme": scheme, "sheet": sheet, "as_of": as_of, "header_row": h + 1,
            "derivatives": derivs,
            "unmatched_short_futures": unmatched,
            "net_assets_lakh": round(total_lakh, 2) if total_lakh else None,
            "pct_stored_as_fraction": fraction, "grand_total_found": bool(grand),
            "value_unit": "Rs lakh (from '%s')" % cols.get("value_header", "?")}
    return {"meta": meta, "rows": out}


def name_key(name):
    """'Dr. Reddy's Laboratories Limited' -> 'dr reddys laboratories'."""
    t = re.sub(r"[^a-z0-9& ]", "", name.lower().replace("&", " & "))
    words = [w for w in t.split() if w not in ("limited", "ltd", "the", "co", "company", "corporation",
                                               "corp", "inc", "india", "of")]
    return " ".join(words)


FUT_RE = re.compile(r"^(.*?)\s+(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{4}\s+)?futu?r?e?s?\b",
                    re.I)


def parse_derivatives(rows, fraction):
    """The futures table printed after GRAND TOTAL -> [{'name', 'underlying', 'side', 'quantity', 'pct_of_aum'}]."""
    cols = None
    out = []
    for r in rows:
        cells = [norm(c) for c in r]
        low = [c.lower() for c in cells]
        if cols is None:
            if any("quantity" in c for c in low) and any("long" in c or "short" in c for c in low):
                cols = {"qty": next(k for k, c in enumerate(low) if "quantity" in c),
                        "side": next(k for k, c in enumerate(low) if "long" in c or "short" in c),
                        "pct": next((k for k, c in enumerate(low) if "%" in c), None),
                        "name": next((k for k, c in enumerate(low) if "name" in c or "instrument" in c), None)}
            continue
        text = cells[cols["name"]] if cols["name"] is not None and cols["name"] < len(cells) else ""
        if not text:
            text = next((c for c in cells if re.search(r"[A-Za-z]{3}", c)), "")
        if "future" not in text.lower():
            if low and any(c.startswith(("notes", "# ", "note")) for c in low[:3]) and out:
                break
            continue
        q, _ = to_number(cells[cols["qty"]] if cols["qty"] < len(cells) else "")
        if q is None:
            continue
        side_txt = low[cols["side"]] if cols["side"] < len(low) else ""
        side = "short" if ("short" in side_txt or q < 0) else "long"
        pv, ptxt = to_number(cells[cols["pct"]]) if cols["pct"] is not None and cols["pct"] < len(cells) else (None, False)
        if pv is not None and fraction and not ptxt:
            pv *= 100.0
        m = FUT_RE.match(text)
        under = m.group(1).strip() if m else text
        out.append({"name": text, "underlying": under, "side": side, "quantity": abs(q),
                    "pct_of_aum": round(pv, 4) if pv is not None else None})
    return out


def apply_hedges(rows, derivs):
    """A stock the fund is short in futures is a hedge, not a view: mark it arbitrage.

    Short quantity is used up by rows already in an Arbitrage section first,
    then by direct holdings; a partly hedged holding is split in two."""
    short = {}
    for d in derivs:
        if d["side"] == "short":
            k = name_key(d["underlying"])
            short[k] = short.get(k, 0.0) + d["quantity"]
    if not short:
        return []
    for x in rows:
        if x["kind"] == "arbitrage" and x["quantity"]:
            k = name_key(x["name"])
            if k in short:
                short[k] = max(0.0, short[k] - x["quantity"])
    extra = []
    for x in rows:
        if x["kind"] != "equity" or not x["quantity"]:
            continue
        k = name_key(x["name"])
        left = short.get(k, 0.0)
        if left <= 0:
            continue
        hedged = min(left, x["quantity"])
        short[k] = left - hedged
        if hedged >= x["quantity"] * 0.9999:
            x["kind"] = "arbitrage"
            x["hedged_by"] = "short futures"
            continue
        share = hedged / x["quantity"]
        part = dict(x)
        part.update({"kind": "arbitrage", "hedged_by": "short futures", "quantity": hedged,
                     "value_lakh": round(x["value_lakh"] * share, 2) if x["value_lakh"] is not None else None,
                     "pct_of_nav": round(x["pct_of_nav"] * share, 4) if x["pct_of_nav"] is not None else None})
        x["quantity"] -= hedged
        if x["value_lakh"] is not None:
            x["value_lakh"] = round(x["value_lakh"] - part["value_lakh"], 2)
        if x["pct_of_nav"] is not None:
            x["pct_of_nav"] = round(x["pct_of_nav"] - part["pct_of_nav"], 4)
        extra.append(part)
    rows.extend(extra)
    return sorted(k for k, v in short.items() if v > 0)


def sheet_title(rows):
    """First few words of text on a sheet (its scheme name, usually)."""
    for r in rows[:6]:
        for c in r:
            t = norm(c)
            if re.search(r"[A-Za-z]{3}", t):
                return t
    return ""


def has_holdings(rows):
    try:
        find_header(rows)
        return True
    except MfError:
        return False


def pick_sheet(book, scheme=None):
    """Choose the scheme's sheet: by --scheme text (sheet name or title), or the only one."""
    usable = [(n, r) for n, r in book if has_holdings(r)]
    if not usable:
        raise MfError("no sheet in this file has a holdings table (ISIN and % to NAV columns)")
    if scheme:
        words = [w for w in re.split(r"\s+", scheme.lower()) if w]
        def short(r):
            return re.split(r"\s*\(", sheet_title(r))[0]
        hits = [(n, r) for n, r in usable
                if n.lower() == scheme.lower() or all(w in (n + " " + short(r)).lower() for w in words)]
        exact = [(n, r) for n, r in hits if n.lower() == scheme.lower()]
        if exact:
            return exact[0]
        if len(hits) == 1:
            return hits[0]
        names = "; ".join("%s (%s)" % (n, sheet_title(r)[:60]) for n, r in (hits or usable))
        raise MfError("%s sheet matches --scheme %r: %s" % ("more than one" if hits else "no", scheme, names))
    if len(usable) == 1:
        return usable[0]
    raise MfError("this file holds %d schemes; pick one with --scheme. Run 'sheets' to list them: %s"
                  % (len(usable), "; ".join(n for n, _ in usable)))


def load_portfolio(path, scheme=None):
    book = read_workbook(path)
    name, rows = pick_sheet(book, scheme)
    p = parse_sheet(rows, name)
    p["meta"]["file"] = os.path.basename(path)
    with open(path, "rb") as fh:
        p["meta"]["sha256"] = hashlib.sha256(fh.read()).hexdigest()
    return p


# ---------------------------------------------------------------- ISIN -> NSE symbol

def parse_equity_list(text):
    """EQUITY_L.csv text -> {ISIN: {'symbol', 'name', 'series'}}."""
    out = {}
    reader = csv.reader(io.StringIO(text))
    header = None
    for row in reader:
        cells = [c.strip() for c in row]
        if header is None:
            header = [c.upper() for c in cells]
            continue
        if len(cells) < len(header):
            continue
        rec = dict(zip(header, cells))
        isin = rec.get("ISIN NUMBER", "").upper()
        if ISIN_RE.match(isin):
            out[isin] = {"symbol": rec.get("SYMBOL", ""), "name": rec.get("NAME OF COMPANY", ""),
                         "series": rec.get("SERIES", "")}
    if header is None or "ISIN NUMBER" not in header or "SYMBOL" not in header:
        raise MfError("that is not NSE's EQUITY_L.csv (no SYMBOL / ISIN NUMBER columns)")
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


_urlopen = urllib.request.build_opener(_IPv4FirstHandler()).open   # tests swap this one


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": NSE_UA, "Accept": "*/*"})
    with _urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def fetch_equity_list(cache):
    last = "no answer"
    for attempt in (0, 1):
        if attempt:
            SLEEP(2)
        try:
            return http_get(EQUITY_L_URL)
        except urllib.error.HTTPError as e:
            last = "HTTP %d" % e.code
            e.close()
        except (urllib.error.URLError, OSError) as e:
            last = str(getattr(e, "reason", e))
    raise MfError("NSE archives did not answer (%s for EQUITY_L.csv, twice)%s" % (
        last, ("; the cached %s is still usable with --offline" % cache) if os.path.exists(cache)
        else "; try again in a few minutes, or download it yourself and pass --equity-list"))


def equity_map(path=None, cache=DEFAULT_CACHE, offline=False, refresh=False, now=None):
    """Returns ({ISIN: info}, where it came from)."""
    if path:
        with open(path, encoding="utf-8-sig", errors="replace") as fh:
            return parse_equity_list(fh.read()), path
    now = now or time.time()
    fresh = os.path.exists(cache) and now - os.path.getmtime(cache) < CACHE_DAYS * 86400
    if os.path.exists(cache) and (offline or (fresh and not refresh)):
        with open(cache, encoding="utf-8-sig", errors="replace") as fh:
            return parse_equity_list(fh.read()), cache
    if offline:
        raise MfError("no EQUITY_L.csv: --offline was given and %s does not exist" % cache)
    text = fetch_equity_list(cache)
    m = parse_equity_list(text)
    d = os.path.dirname(cache)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(cache, "w", encoding="utf-8") as fh:
        fh.write(text)
    return m, "%s (downloaded, cached in %s)" % (EQUITY_L_URL, cache)


def resolve(portfolio, emap):
    """Attach NSE symbols; split equity into mapped / unmapped. Returns positions by ISIN."""
    by = {}
    order = []
    for x in portfolio["rows"]:
        kind = x["kind"]
        info = emap.get(x["isin"]) if x["isin"] else None
        if kind in ("equity", "other_in"):
            kind = "equity" if info else ("equity_unmapped" if kind == "equity" else "debt")
        key = (x["isin"] or x["name"], kind)
        if key not in by:
            by[key] = {"isin": x["isin"], "name": x["name"], "industry": x["industry"], "kind": kind,
                       "symbol": info["symbol"] if info and kind in ("equity", "arbitrage") else None,
                       "series": info["series"] if info and kind in ("equity", "arbitrage") else None,
                       "quantity": 0.0, "value_lakh": 0.0, "pct_of_nav": 0.0, "section": x["section"]}
            order.append(key)
        p = by[key]
        p["quantity"] += x["quantity"] or 0.0
        p["value_lakh"] += x["value_lakh"] or 0.0
        p["pct_of_nav"] += x["pct_of_nav"] or 0.0
    out = [by[k] for k in order]
    for p in out:
        p["pct_of_nav"] = round(p["pct_of_nav"], 4)
        p["value_lakh"] = round(p["value_lakh"], 2)
    out.sort(key=lambda p: (-p["pct_of_nav"], p["name"]))
    return out


def breakdown(positions):
    """% of net assets by kind; whatever the rows do not explain is cash and other."""
    b = {k: 0.0 for k, _ in KINDS}
    for p in positions:
        b[p["kind"]] = b.get(p["kind"], 0.0) + p["pct_of_nav"]
    explained = sum(v for k, v in b.items() if k != "cash")
    if b["cash"] < 100.0 - explained - 0.005:
        b["cash"] = 100.0 - explained
    return {k: round(v, 2) for k, v in b.items()}


# ---------------------------------------------------------------- copy and diff

def copy_weights(positions, top=None, min_pct=0.0, exclude=()):
    """Pick the NSE-listed stocks to copy and scale them to 100.

    Returns (weights, skipped). Weights are pct_of_nav scaled to sum to 100,
    rounded to 2 decimals."""
    exclude = {e.upper() for e in exclude}
    chosen, skipped = [], []
    for p in positions:
        why = None
        if p["kind"] == "equity_unmapped":
            why = "not in NSE's EQUITY_L.csv (BSE-only, unlisted or suspended), cannot be bought on NSE"
        elif p["kind"] != COPYABLE:
            why = "%s, not copied" % KIND_LABEL.get(p["kind"], p["kind"])
        elif p["symbol"].upper() in exclude:
            why = "excluded by you"
        elif p["pct_of_nav"] <= 0:
            why = "no weight in the file"
        elif p["pct_of_nav"] < min_pct:
            why = "below --min-pct %.2f" % min_pct
        if why:
            if p["kind"] in (COPYABLE, "equity_unmapped", "arbitrage", "foreign", "reit") or why == "excluded by you":
                skipped.append({"name": p["name"], "isin": p["isin"], "ticker": p.get("symbol"),
                                "pct_of_nav": p["pct_of_nav"], "why": why})
            continue
        chosen.append(p)
    if top:
        for p in chosen[top:]:
            skipped.append({"name": p["name"], "isin": p["isin"], "ticker": p["symbol"],
                            "pct_of_nav": p["pct_of_nav"], "why": "outside the top %d" % top})
        chosen = chosen[:top]
    base = sum(p["pct_of_nav"] for p in chosen)
    if not chosen or base <= 0:
        raise MfError("nothing left to copy: no NSE-listed stocks in this sheet after your filters")
    weights = []
    for p in chosen:
        w = {"ticker": p["symbol"], "name": p["name"], "weight": round(100.0 * p["pct_of_nav"] / base, 2),
             "pct_of_nav": round(p["pct_of_nav"], 2), "isin": p["isin"], "industry": p["industry"],
             "quantity": p["quantity"], "value_lakh": p["value_lakh"]}
        if p.get("series") and p["series"] != "EQ":
            w["series"] = p["series"]
        weights.append(w)
    return weights, skipped


DIRECT = ("equity", "equity_unmapped", "foreign")


def diff(cur, pri):
    """Direct stock holdings (not arbitrage) compared by ISIN and share count."""
    c = {p["isin"]: p for p in cur if p["kind"] in DIRECT and p["isin"]}
    q = {p["isin"]: p for p in pri if p["kind"] in DIRECT and p["isin"]}
    out = []
    for isin in list(c) + [i for i in q if i not in c]:
        a, b = c.get(isin), q.get(isin)
        now_q = a["quantity"] if a else 0.0
        was_q = b["quantity"] if b else 0.0
        if a and not b:
            st = "NEW"
        elif b and not a:
            st = "SOLD OUT"
        elif now_q > was_q:
            st = "ADDED"
        elif now_q < was_q:
            st = "TRIMMED"
        else:
            st = "UNCHANGED"
        p = a or b
        out.append({"status": st, "isin": isin, "ticker": p.get("symbol"), "name": p["name"],
                    "quantity": now_q, "quantity_before": was_q, "change": now_q - was_q,
                    "change_pct": round(100.0 * (now_q - was_q) / was_q, 2) if was_q else None,
                    "pct_of_nav": a["pct_of_nav"] if a else 0.0,
                    "pct_of_nav_before": b["pct_of_nav"] if b else 0.0})
    rank = {"NEW": 0, "ADDED": 1, "TRIMMED": 2, "SOLD OUT": 3, "UNCHANGED": 4}
    out.sort(key=lambda d: (rank[d["status"]], -max(d["pct_of_nav"], d["pct_of_nav_before"])))
    return out


# ---------------------------------------------------------------- text output

def age_line(meta):
    if not meta.get("as_of"):
        return "Holdings date not found in the file: read it off the sheet before using these numbers."
    return ("Holdings as of %s (month end), published up to 10 days later: a snapshot, not today's"
            " portfolio." % meta["as_of"])


def label(p):
    return p.get("symbol") or ("(not NSE)" if p["kind"] == "equity_unmapped" else "-")


def holdings_text(port, positions, top=None, emap_src=""):
    m = port["meta"]
    b = breakdown(positions)
    lines = ["%s - %s, sheet %s" % (m["scheme"] or "?", m["file"], m["sheet"]),
             age_line(m)]
    if m.get("net_assets_lakh"):
        lines.append("Net assets %s (the file's GRAND TOTAL)." % crore_from_lakh(m["net_assets_lakh"])
                     if m["grand_total_found"] else
                     "Net assets about %s (sum of the rows; no GRAND TOTAL row found)."
                     % crore_from_lakh(m["net_assets_lakh"]))
    lines += ["", "Where the money is (% of net assets):"]
    for k, lab in KINDS:
        if b[k] or k == COPYABLE:
            lines.append("  %6.2f  %s" % (b[k], lab))
    stocks = [p for p in positions if p["kind"] in ("equity", "equity_unmapped")]
    lines += ["", "Stocks held directly (%d), by %% of net assets:" % len(stocks)]
    lines.append("  #  %-12s %-44s %7s  %s" % ("symbol", "name", "% NAV", "industry"))
    for i, p in enumerate(stocks[:top] if top else stocks, 1):
        lines.append("%3d  %-12s %-44s %7.2f  %s" % (i, label(p), p["name"][:44], p["pct_of_nav"],
                                                     p["industry"][:30]))
    if top and len(stocks) > top:
        lines.append("     ... %d more (drop --top to see them)" % (len(stocks) - top))
    other = [p for p in positions if p["kind"] in ("foreign", "reit", "equity_unmapped")]
    arb = [p for p in positions if p["kind"] == "arbitrage"]
    if other or arb:
        lines += ["", "Held but not copied:"]
        for p in other:
            lines.append("  %-10s %-44s %6.2f  %s" % (SHORT[p["kind"]], p["name"][:44], p["pct_of_nav"], p["isin"]))
        if arb:
            lines.append("  %-10s %d hedged positions (long share, short future), %.2f%% together: %s"
                         % (SHORT["arbitrage"], len(arb), sum(p["pct_of_nav"] for p in arb),
                            ", ".join(label(p) for p in arb[:8]) + (" ..." if len(arb) > 8 else "")))
    d = m.get("derivatives") or []
    if d:
        shorts = sum(1 for x in d if x["side"] == "short")
        lines += ["", "Derivatives after the GRAND TOTAL (never copied): %d short futures (hedges), %d long futures."
                  % (shorts, len(d) - shorts)]
    if m.get("unmatched_short_futures"):
        lines.append("Short futures bigger than the holding, or matching no holding by name (check by hand): %s"
                     % ", ".join(m["unmatched_short_futures"]))
    if emap_src:
        lines += ["", "NSE symbols from %s." % emap_src]
    return "\n".join(lines)


def diff_text(cm, pm, changes):
    lines = ["%s: %s vs %s (share counts at two month ends, not trades)"
             % (cm["scheme"], cm.get("as_of") or "?", pm.get("as_of") or "?")]
    for st in ("NEW", "ADDED", "TRIMMED", "SOLD OUT"):
        rows = [c for c in changes if c["status"] == st]
        lines += ["", "%s (%d)" % (st, len(rows))]
        for c in rows:
            chg = ("%+.1f%%" % c["change_pct"]) if c["change_pct"] is not None else ""
            lines.append("  %-12s %-40s %14s -> %-14s %8s  %5.2f%% -> %5.2f%% of NAV"
                         % (c["ticker"] or "-", c["name"][:40], count(c["quantity_before"]),
                            count(c["quantity"]), chg, c["pct_of_nav_before"], c["pct_of_nav"]))
        if not rows:
            lines.append("  none")
    n = sum(1 for c in changes if c["status"] == "UNCHANGED")
    lines += ["", "UNCHANGED (%d)" % n,
              "Share counts can also move on a bonus or split: check a big jump with the nse-bhavcopy"
              " MCP's get_corporate_actions before calling it a purchase.",
              "Arbitrage (hedged) positions are left out of this comparison."]
    return "\n".join(lines)


def copy_text(meta, weights, skipped, b):
    lines = [age_line(meta),
             "%s: copying %d NSE-listed stocks; together they are %.2f%% of the fund's net assets"
             % (meta["scheme"], len(weights), sum(w["pct_of_nav"] for w in weights)),
             "(the fund's whole NSE-listed stock sleeve is %.2f%%)." % b[COPYABLE], "",
             "  #  %-12s %-44s %7s %8s" % ("symbol", "name", "% NAV", "weight")]
    for i, w in enumerate(weights, 1):
        lines.append("%3d  %-12s %-44s %7.2f %8.2f" % (i, w["ticker"], w["name"][:44], w["pct_of_nav"], w["weight"]))
    lines.append("     %-12s %-44s %7s %8.2f" % ("", "total", "", sum(w["weight"] for w in weights)))
    not_top = [s for s in skipped if not s["why"].startswith("outside the top")]
    arb = [s for s in not_top if s["why"].startswith("arbitrage")]
    rest = [s for s in not_top if s not in arb]
    if not_top:
        lines += ["", "Held but not copied:"]
        for s in rest:
            lines.append("  %-40s %6.2f  %s" % (s["name"][:40], s["pct_of_nav"], s["why"]))
        if arb:
            lines.append("  %d arbitrage / hedged positions, %.2f%% together (long share, short future), not copied"
                         % (len(arb), sum(s["pct_of_nav"] for s in arb)))
    lines.append("Everything else (debt, cash, mutual fund units) is in the breakdown: %s."
                 % ", ".join("%s %.2f%%" % (SHORT[k], b[k]) for k, _ in KINDS if k != COPYABLE and b[k]))
    return "\n".join(lines)


# ---------------------------------------------------------------- commands

def _emap(a):
    return equity_map(a.equity_list, a.cache, a.offline, a.refresh)


def cmd_sheets(a):
    book = read_workbook(a.file)
    for name, rows in book:
        ok = has_holdings(rows)
        when = None
        if ok:
            try:
                when = parse_sheet(rows, name)["meta"]["as_of"]
            except MfError:
                ok = False
        print("%-12s %-70s %s" % (name, sheet_title(rows)[:70],
                                  ("holdings as of %s" % when) if ok else "no holdings table"))
    return 0


def cmd_holdings(a):
    port = load_portfolio(a.file, a.scheme)
    emap, src = _emap(a)
    positions = resolve(port, emap)
    if a.json:
        print(json.dumps({"meta": port["meta"], "breakdown": breakdown(positions), "positions": positions},
                         indent=2, ensure_ascii=False))
    else:
        print(holdings_text(port, positions, a.top, src))
    return 0


def cmd_diff(a):
    old = load_portfolio(a.old, a.scheme)
    new = load_portfolio(a.new, a.scheme)
    if old["meta"].get("as_of") and new["meta"].get("as_of") and old["meta"]["as_of"] > new["meta"]["as_of"]:
        old, new = new, old
    emap, _ = _emap(a)
    changes = diff(resolve(new, emap), resolve(old, emap))
    if a.json:
        print(json.dumps({"as_of": new["meta"].get("as_of"), "before": old["meta"].get("as_of"),
                          "changes": changes}, indent=2, ensure_ascii=False))
    else:
        print(diff_text(new["meta"], old["meta"], changes))
    return 0


def build_targets(port, positions, top=None, min_pct=0.0, exclude=()):
    m = port["meta"]
    weights, skipped = copy_weights(positions, top, min_pct, exclude)
    b = breakdown(positions)
    method = "%s NSE-listed stock holdings by %% of net assets, pct_of_nav scaled to 100" % (
        ("top %d" % top) if top else "all")
    return {
        "source": "%s monthly portfolio as on %s (%s, sheet %s)" % (m["scheme"], m.get("as_of") or "?",
                                                                  m["file"], m["sheet"]),
        "as_of": m.get("as_of"),
        "scheme": m["scheme"],
        "file": m["file"],
        "sheet": m["sheet"],
        "sha256": m.get("sha256"),
        "net_assets_lakh": m.get("net_assets_lakh"),
        "method": method,
        "breakdown_pct_of_nav": b,
        "weights": weights,
        "skipped": skipped,
        "caveats": CAVEATS,
    }


def cmd_copy(a):
    port = load_portfolio(a.file, a.scheme)
    emap, _ = _emap(a)
    positions = resolve(port, emap)
    t = build_targets(port, positions, a.top, a.min_pct, a.exclude or ())
    print(copy_text(port["meta"], t["weights"], t["skipped"], t["breakdown_pct_of_nav"]))
    if a.out:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(t, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
        print("\nwrote %s (%d weights). Next: /trader-budget weights mode sizes them to your money,"
              " then /trader-risk, then /trader-broker (paper)." % (a.out, len(t["weights"])))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Copy an Indian mutual fund scheme's monthly portfolio (trader-copycat).")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--scheme", help="pick the scheme's sheet by name or title words, e.g. \"flexi cap\"")
    common.add_argument("--equity-list", help="NSE's EQUITY_L.csv you already have")
    common.add_argument("--cache", default=DEFAULT_CACHE, help="where EQUITY_L.csv is cached (default %(default)s)")
    common.add_argument("--offline", action="store_true", help="never touch the network")
    common.add_argument("--refresh", action="store_true", help="download EQUITY_L.csv even if the cache is fresh")
    common.add_argument("--json", action="store_true", help="print JSON")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("sheets", help="list the schemes (sheets) in a file")
    s.add_argument("file")
    s = sub.add_parser("holdings", parents=[common], help="the scheme's portfolio and where its money is")
    s.add_argument("file")
    s.add_argument("--top", type=int, help="show only the N biggest stocks")
    s = sub.add_parser("diff", parents=[common], help="two months compared: new, added, trimmed, sold out")
    s.add_argument("old")
    s.add_argument("new")
    s = sub.add_parser("copy", parents=[common], help="write target weights for trader-budget")
    s.add_argument("file")
    s.add_argument("--top", type=int, help="copy only the N biggest NSE-listed stocks")
    s.add_argument("--min-pct", type=float, default=0.0, help="drop stocks below this %% of net assets")
    s.add_argument("--exclude", action="append", metavar="SYMBOL", help="leave this symbol out (repeatable)")
    s.add_argument("--out", default="trader/targets.json", help="default %(default)s; '' prints only")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    if getattr(a, "top", None) is not None and a.top < 1:
        print("error: --top must be 1 or more", file=sys.stderr)
        return 2
    try:
        return {"sheets": cmd_sheets, "holdings": cmd_holdings, "diff": cmd_diff, "copy": cmd_copy}[a.cmd](a)
    except MfError as e:
        print("error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
