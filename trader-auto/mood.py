"""Market mood for the NSE paper bot: a timestamped read of the market's sentiment.

Each run appends one line to trader/auto/sentiment/DATE.jsonl:
  {"at": "09:25", "market": -2..+2, "avoid": [...], "favour": [...], "why": "...", "rules": n, "claude": n|null, ...}

Two readers make the score:
  - rules: a fixed formula on index, volatility, oil and rupee moves (always available, reproducible);
  - Claude: reads a short brief (those quotes, the latest market headlines and the NSE filings of the
    stocks the bot may trade) and returns a score plus stocks to avoid or favour.
Claude's score wins when it answers; the rules score is the fallback.

Nothing here trades. The sentiment-filtered challenger in engine.py reads these lines, and only lines
written before a bar's close can affect a decision on that bar, so the forward test has no hindsight.
Paper only.
"""
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E  # noqa: E402

tm = E.tm
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))

QUOTES = {                      # name -> Yahoo symbol
    "Nifty 50": "^NSEI", "Nifty Bank": "^NSEBANK", "India VIX": "^INDIAVIX",
    "S&P 500 futures": "ES=F", "Nasdaq futures": "NQ=F", "Nikkei 225": "^N225", "Hang Seng": "^HSI",
    "Brent crude": "BZ=F", "USD/INR": "USDINR=X",
}
HEADLINES = ("https://news.google.com/rss/search?q=%28Sensex+OR+Nifty+OR+%22Indian+stock+market%22%29+when%3A1d"
             "&hl=en-IN&gl=IN&ceid=IN:en")
CLAUDE_TIMEOUT = 240


def now_ist():
    return datetime.datetime.now(IST)


# ---------------------------------------------------------------- inputs

def quote(sym):
    """Last price, change % against the previous session's close, and the IST date of the last trade."""
    url = ("https://query2.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=1h"
           % sym.replace("^", "%5E").replace("=", "%3D"))
    return quote_from(json.loads(tm._get(url))["chart"]["result"][0], sym)


def quote_from(res, sym=""):
    """From a Yahoo range=1d chart, whose meta carries the previous session's close."""
    m = res["meta"]
    last, prev = m.get("regularMarketPrice"), m.get("previousClose") or m.get("chartPreviousClose")
    when = datetime.datetime.fromtimestamp(m.get("regularMarketTime") or 0, IST)
    if not last or not prev:
        raise ValueError("no price for %s" % sym)
    return {"last": round(last, 2), "chg_pct": round(100.0 * (last / prev - 1), 2), "date": when.date().isoformat()}


def quotes():
    out = {}
    for name, sym in QUOTES.items():
        try:
            out[name] = quote(sym)
        except Exception as e:  # noqa: BLE001 - one missing quote never stops the read
            out[name] = {"error": str(e)[:120]}
    return out


def headlines(limit=15):
    try:
        root = ET.fromstring(tm._get(HEADLINES))
    except Exception as e:  # noqa: BLE001
        return [{"error": str(e)[:120]}]
    out = []
    for it in root.iter("item"):
        out.append({"title": (it.findtext("title") or "").strip(), "at": (it.findtext("pubDate") or "").strip()})
        if len(out) >= limit:
            break
    return out


def filings(symbols, hours=24):
    """NSE announcements for these symbols from the trader-news skill (read only, no state change)."""
    news = os.path.join(E.SKILLS, "trader-news", "news.py")
    if not symbols or not os.path.exists(news):
        return []
    try:
        r = subprocess.run([sys.executable, news, "--tickers"] + list(symbols)
                           + ["--hours", str(hours), "--all", "--dry-run", "--no-moves", "--json"],
                           capture_output=True, text=True, timeout=240)
        items = json.loads(r.stdout).get("items", [])
    except Exception as e:  # noqa: BLE001
        return [{"error": str(e)[:120]}]
    return [{"sym": i.get("ticker"), "title": i.get("title"), "summary": (i.get("summary") or "")[:240],
             "tags": i.get("tags"), "important": i.get("important")} for i in items if i.get("ticker")][:40]


# ---------------------------------------------------------------- the two readers

def _step(x, lo, hi):
    """+1/-1 beyond the first bound, +2/-2 beyond the second."""
    if x is None:
        return 0
    s = 1 if abs(x) >= lo else 0
    s += 1 if abs(x) >= hi else 0
    return s if x > 0 else -s


def rules_score(q, today):
    """A fixed formula, so the same inputs always give the same score.
    Equities: Nifty's move once it has traded today, else the overnight futures and Asia."""
    def chg(name, fresh=False):
        v = q.get(name) or {}
        if "chg_pct" not in v or (fresh and v.get("date") != today):
            return None
        return v["chg_pct"]

    nifty = chg("Nifty 50", fresh=True)
    if nifty is not None:
        eq = nifty
    else:
        xs = [x for x in (chg("S&P 500 futures"), chg("Nikkei 225"), chg("Hang Seng")) if x is not None]
        eq = sum(xs) / len(xs) if xs else None
    s = _step(eq, 0.4, 1.0)
    vix = chg("India VIX", fresh=True)
    if vix is not None and abs(vix) >= 6:
        s -= 1 if vix > 0 else -1
    oil = chg("Brent crude")
    if oil is not None and oil >= 2.5:
        s -= 1
    inr = chg("USD/INR")
    if inr is not None and inr >= 0.4:
        s -= 1
    return max(-2, min(2, s)), eq


PROMPT = """You score the Indian stock market's mood for a long-only, intraday paper-trading bot on NSE.
It is {now} IST. The bot buys opening-range breakouts between 09:30 and 09:45 and is flat by 15:10.

Use only the brief below. Return ONE JSON object and nothing else:
{{"market": <integer -2..2>, "avoid": [symbols], "favour": [symbols], "why": "<two plain sentences>"}}

- market: -2 strongly negative for buying Indian stocks today, -1 negative, 0 neutral or mixed, +1 positive, +2 strongly positive.
  Be calibrated: most days are -1, 0 or +1. A fixed formula scored this {rules:+d}; disagree only for a clear reason in the brief.
- avoid: symbols from the bot's list with clearly negative company news in the filings (results miss, rating downgrade,
  regulatory action, fraud, key resignation, pledge invocation). favour: clearly positive company news (results beat,
  large order win, upgrade). Leave both empty when unsure. Only symbols from the list.

Bot's list: {focus}

Quotes (change vs the previous close):
{quotes}

Headlines (last 24 hours):
{heads}

NSE filings of the bot's list (last 24 hours):
{files}
"""


def claude_view(brief, focus):
    exe = shutil.which("claude")
    if not exe:
        return None, "claude is not installed"
    try:
        r = subprocess.run([exe, "-p", PROMPT.format(**brief), "--output-format", "text", "--model", "sonnet"],
                           capture_output=True, text=True, timeout=CLAUDE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None, "claude timed out"
    m = re.search(r"\{.*\}", r.stdout or "", re.S)
    if r.returncode != 0 or not m:
        return None, ("claude failed: %s" % (r.stderr or r.stdout or "no output").strip()[-200:])
    try:
        v = json.loads(m.group(0))
        market = int(v["market"])
    except (ValueError, KeyError, TypeError) as e:
        return None, "claude gave no usable score: %s" % e
    allowed = set(focus)
    return {"market": max(-2, min(2, market)),
            "avoid": sorted({s for s in v.get("avoid") or [] if s in allowed}),
            "favour": sorted({s for s in v.get("favour") or [] if s in allowed}),
            "why": str(v.get("why") or "")[:600]}, None


# ---------------------------------------------------------------- record

def path(date):
    return os.path.join("trader", "auto", "sentiment", date + ".jsonl")


def load(date):
    """Every mood line written for this session, oldest first."""
    p = path(date)
    if not os.path.exists(p):
        return []
    out = []
    with open(p, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    return sorted(out, key=lambda m: _minutes(m.get("at", "0:0")))


def _minutes(hhmm):
    h, _, m = str(hhmm).partition(":")
    return int(h) * 60 + int(m or 0)


def record(focus, use_claude=True, now=None):
    now = now or now_ist()
    today = now.date().isoformat()
    q = quotes()
    score, eq = rules_score(q, today)
    entry = {"at": now.strftime("%H:%M"), "ts": now.isoformat(timespec="seconds"), "rules": score, "claude": None,
             "market": score, "avoid": [], "favour": [], "why": "", "quotes": q}
    if use_claude:
        heads = headlines()
        files = filings(focus)
        brief = {"now": now.strftime("%a %d %b %Y %H:%M"), "rules": score, "focus": ", ".join(sorted(focus)),
                 "quotes": "\n".join("  %s: %s" % (k, ("%+.2f%% (last %s, %s)" % (v["chg_pct"], v["last"], v["date"]))
                                                   if "chg_pct" in v else "not available") for k, v in q.items()),
                 "heads": "\n".join("  - %s" % h.get("title") for h in heads if h.get("title")) or "  (none)",
                 "files": "\n".join("  - %s: %s. %s" % (f["sym"], f["title"], f["summary"]) for f in files
                                    if f.get("sym")) or "  (none)"}
        view, err = claude_view(brief, focus)
        entry["headlines"] = [h.get("title") for h in heads if h.get("title")][:15]
        entry["filings"] = [f for f in files if f.get("sym")]
        if view:
            entry.update(view)
            entry["claude"] = view["market"]
        else:
            entry["why"] = "rules only (%s)" % err
    if not entry["why"]:
        entry["why"] = "rules: equities %s, see quotes" % ("n/a" if eq is None else "%+.2f%%" % eq)
    p = path(today)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def describe(entry):
    words = {-2: "strongly negative", -1: "negative", 0: "neutral", 1: "positive", 2: "strongly positive"}
    s = "%s mood %+d (%s; rules %+d%s)" % (entry["at"], entry["market"], words[entry["market"]], entry["rules"],
                                          "" if entry["claude"] is None else ", Claude %+d" % entry["claude"])
    if entry.get("avoid"):
        s += "; avoid " + ", ".join(entry["avoid"])
    if entry.get("favour"):
        s += "; favour " + ", ".join(entry["favour"])
    return s + ". " + entry.get("why", "")
