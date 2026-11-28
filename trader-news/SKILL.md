---
name: trader-news
description: >-
  News Monitor for NSE stocks. Tracks what every stock you watch has told the
  exchange and flags what moves it: NSE corporate announcements (financial
  results, board meeting outcomes, acquisitions, order wins, KMP
  resignations, credit ratings, regulatory actions), board meetings called,
  corporate actions (dividend, bonus, split, rights, with the ex-date) and
  SAST Regulation 29 disclosures, straight from NSE's public RSS feeds, plus
  how far each stock is from the previous close. Shows only what is new
  since the last check, newest first, in IST, tags each item and marks the
  important ones, and never repeats one. Use when the user says "any news on
  RELIANCE", "why is TCS moving", "any announcement from HDFC Bank", "is
  there a bonus or split coming", "when are the results", "board meeting
  date", "what's the news on my watchlist", "morning briefing", "pre-market
  news", "closing bell wrap", "monitor the news", "did anything break", "check
  the NSE filings", or after /trader-scanner finds setups.
argument-hint: "[symbols]"
---

# trader-news

A chart can look perfect and still be about to gap on a results day, a bonus ex-date or a regulator's order.
Before a setup becomes a trade, this skill reads what each company on the watchlist has filed with NSE, and tells you only what is new.
It also prints how far each stock is from the previous close, so a filing and a move sit side by side.

Tool in this folder (standard library Python, no keys, no sign-up):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                               # watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers RELIANCE TCS "M&M" --hours 12
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers TECHM --all --hours 72
python3 "${CLAUDE_SKILL_DIR}/news.py" --feeds Online_announcements,Corporate_action --json
python3 "${CLAUDE_SKILL_DIR}/news.py" --headlines                   # also Yahoo Finance headlines
```

Symbols are plain NSE symbols (`RELIANCE`, `M&M`, `BAJAJ-AUTO`); quote `M&M` in the shell.

## What it reads and writes

| file / feed | what |
| --- | --- |
| `--tickers`, else `trader/watchlist.json` | the scanner's hits (trader-scanner) |
| `trader/plan.json` | the trade you are planning (trader-exit) |
| `trader/portfolio.json` | what you hold (trader-broker records paper fills there) |
| NSE `Online_announcements` RSS | every corporate announcement filed today, with its SUBJECT |
| NSE `Board_Meetings` RSS | board meetings called, often the results date |
| NSE `Corporate_action` RSS | dividends, bonus issues, splits, rights, with the ex-date and record date |
| NSE `Sast_Regulation29` RSS | substantial acquisitions of shares (SAST Reg 29) |
| NSE `EQUITY_L.csv` | every listed symbol and company name, to match a filing to a symbol (cached 7 days) |
| Yahoo Finance chart (`SYMBOL.NS`) | the last price against the previous close (unofficial, can lag) |
| `trader/state/news.json` | what has been shown (kept 30 days) and the cached name list |

The feeds are public files at `https://nsearchives.nseindia.com/content/RSS/<Name>.xml`.
One request per feed covers every symbol, so watching 50 symbols costs the same as watching one.
NSE archive requests send the User-Agent `day-trader-skill/2.0`, wait up to 20 seconds and retry once; if NSE still does not answer, the check says "NSE archives did not answer" and carries on with what it has.
The tool never calls `www.nseindia.com/api`, which needs a browser session.

`Online_announcements` holds only the current day's filings (about 350 a day), so run the check during the day and in the evening; yesterday's filings drop off the feed.
`--headlines` adds Yahoo Finance's headline RSS for `SYMBOL.NS`.
On 2026-11-28 it returned items for TCS, INFY, SBIN and M&M (mostly days old, some about US companies) and nothing for RELIANCE or HDFCBANK, so it is off by default and never carries the `!` mark.
`--feeds Insider_Trading` adds NSE's insider trading feed, but it has been stale (its last item was in May 2026), so it is not a default and the check says when a feed looks stale.

## How a filing finds its symbol

- An item belongs to a symbol when its company name matches that symbol's name in `EQUITY_L.csv` (case, "Ltd." or "Limited", "&" and punctuation do not matter).
- Or when the PDF link starts with the symbol (`.../corporate/ONGC_28112026...pdf`) and the name is not another listed company's.
  The link prefix is the uploader's id and is often not the symbol (BPCL files as `BPCL22`), so the name comes first.
- "Reliance Communications Limited" is RCOM, not RELIANCE, and mutual fund NAV notices named "Reliance MF ..." match nothing.
- A symbol that is not in `EQUITY_L.csv` gets a note: check the spelling (SME listings are not in that list).

## Tags and the `!` mark

Each item carries tags from its SUBJECT and text:

| tag | from |
| --- | --- |
| `earnings` | financial results, a board meeting "to consider and approve the financial results" |
| `board meeting` | an outcome of board meeting, a board meeting called |
| `corporate action` | dividend, bonus, split or sub-division, rights, buyback, record date, demerger |
| `deal` | acquisition, amalgamation, merger, scheme of arrangement, sale or disposal, agreements |
| `order win` | bagging or receiving of orders and contracts |
| `insider` | SAST Regulation 29, insider trading, pledges, purchases by insiders |
| `regulatory` | actions initiated or orders passed, fines imposed by the exchanges, penalties |
| `legal` | litigation, disputes, NCLT, arbitration |
| `credit rating` | a rating or a revision |
| `people` | director, KMP or auditor changes, resignations, appointments |
| `capital` | fund raising, allotment of securities, QIP, preferential issue |
| `risk` | insolvency (CIRP), default, fraud, delisting, suspension of trading |
| `price query` | the exchange asked about a spurt in volume or a price movement |
| `analyst` | analyst and institutional investor meets, con. calls, investor presentations |
| `macro` | RBI, repo rate, inflation, GDP, FII flows (mostly in headlines) |

`!` marks the important ones: results, a bonus, split, rights issue, buyback or demerger (the price adjusts on the ex-date: a 1:1 bonus makes the chart look like a 50% fall), an acquisition, merger or open offer, a KMP or director resignation, a credit rating downgrade, and anything tagged `risk`.
Routine filings (newspaper copies, NAV declarations, lost share certificates) show with no tags.

**MOVING** marks a stock 3% or more from the previous close (`--move-pct`).
A move with no filing is worth saying out loud too.

## Live data from the NSE MCP servers

The script reads public files; Claude can add live data from the user's NSE MCP servers:

- For the current move during market hours (09:15 to 15:30 IST), call the cm-market MCP's `cm_get_stock_quote` (symbol) for each symbol in the brief.
  It refreshes every minute, so prefer it to the delayed Yahoo line.
- For a morning briefing or a closing wrap, call the cm-market MCP's `cm_get_market_wrap`: the Nifty 50, sectoral leaders, breadth, top gainers and losers, the most active stocks, new 52-week highs and lows and India VIX.
  Lead the brief with two or three lines from it, then the per-symbol news.
- Before trusting a big gap, check the nse-bhavcopy MCP's `get_corporate_actions` (symbol, fromDate, toDate) for a bonus or split ex-date.

## The rules

- **Filings are leads, not conclusions.** Before telling the user what a filing says, open the PDF or XBRL link and read it.
  The feed only names the subject: "Outcome of Board Meeting" can be results, a dividend or nothing much.
  Quote the source and link it.
- **The exchange filing beats a headline.** If a news story and an NSE filing disagree, the filing is what the company told the exchange.
- **Say what it touches.** Every item lists the symbols it touches and its tags.
- **No predictions.** Report what was filed and how far the price is from the previous close.
  Never say what the stock will do next.

## Steps

1. Run the check: `python3 "${CLAUDE_SKILL_DIR}/news.py"`.
   Exit code 1 means nothing new.
   `--all` shows items already seen, `--json` gives everything machine readable, `--dry-run` leaves the state alone.
2. Read the items that matter: every `!` item, anything tagged earnings, corporate action, deal, regulatory or risk, and every MOVING symbol first.
   Open the filing link for each one you mention.
3. During market hours, read `cm_get_stock_quote` for each symbol you mention; for a morning or closing brief, read `cm_get_market_wrap` first.
4. Write a short brief, per symbol: what was filed, the link, the move, and one line on why it matters to the setup (for example "results are due on the 15th: an overnight gap can jump past any stop").
5. If a filing changes the picture, say so before `/trader-entry` and `/trader-exit`: results inside the trade, a bonus or split ex-date, a regulator's order.
   Never act on a filing alone.

During the session: `/loop 15m /trader-news`, or a scheduled task each morning before 09:15 IST and each evening after 18:00 IST, when most filings land.

## Example: Saturday 2026-11-28

A check at 20:00 IST for TECHM, CRAFTSMAN and RELIANCE (NSE's real feeds that evening):

```
RELIANCE   ₹1,382.60 -0.97% vs previous close ₹1,396.20 at 2026-11-27 15:29 IST

! 2026-11-28 18:33 IST  CRAFTSMAN  NSE announcement     Acquisition (including agreement to acquire)-XBRL
      tags: deal
  2026-11-28 18:32 IST  CRAFTSMAN  NSE announcement     General Updates
      Craftsman Automation Limited Pursuant to Regulation 30 ... approved ... a SPA for acquisition of the 100% ...
  2026-11-28 18:14 IST  CRAFTSMAN  NSE announcement     Outcome of Board Meeting
! 2026-11-27 06:11 IST  TECHM      NSE corporate action BONUS 1:1, ex-date 30-Nov-2026, record date 30-Nov-2026
```

The brief: "Craftsman's board approved buying all of Eata Private Limited (filed Saturday evening, read the outcome PDF before Monday). Tech Mahindra goes ex-bonus 1:1 on Monday 30 November: the price roughly halves at the open, which is the bonus, not a crash. Nothing new from Reliance Industries; it closed Friday at ₹1,382.60, down 0.97%."
Reliance Communications filed an AGM notice that evening; it is a different company and is not shown for RELIANCE.
When a symbol has no news, say so rather than padding the brief.

## What it never does

- Never invents or embellishes a filing, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a filing.
- Never hammers a server: one request per feed, a pause between calls, one retry, and the NSE name list is cached for a week.
- Never calls `www.nseindia.com/api` and never pretends to be a browser.

## Safety

Education and tooling, not financial advice and not investment advice; consult a SEBI-registered investment adviser.
SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
This skill only reads and reports.
Nothing is placed, even on paper, except through `/trader-broker`, after `/trader-risk` passes and the user types an explicit yes for that order.
