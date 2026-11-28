---
name: trader-scanner
description: >-
  Chart Scanner for Indian stocks on the NSE. Scans hundreds of charts for
  setups: opening-range breakouts, bull flags, oversold bounces. Builds the
  universe from NSE's own lists (Nifty 500 by default, Nifty 50, or every
  EQ-series stock in EQUITY_L), runs a pre-market scan of daily closes
  (20-day closing-high breakout, bull flag, reclaimed the 20-day average,
  oversold, oversold bounce) and an intraday opening-range breakout scan on
  5-minute bars from 9:15 AM IST, then writes trader/watchlist.json for
  trader-news and trader-entry. Free Yahoo .NS data, bar by bar, with the
  NSE holiday calendar. Use when the user says "scan the market", "scan
  Nifty 500", "scan the Nifty 50", "find me setups", "what is breaking out
  on NSE", "opening range breakouts", "ORB scan", "scan for bull flags",
  "oversold stocks", "pre-market scan", "build my watchlist", "intraday
  stocks for today", "what should I look at today", or at the start of a
  trading day before /trader-news.
argument-hint: "[universe | daily | orb] [--universe nifty50|nifty500|all] [--at HH:MM]"
---

# trader-scanner

The Chart Scanner is the first step of a day trade on the NSE.
It reads hundreds of free charts and lists the ones that match a rule.
That is all it does.
A scan is a list of charts that match a rule, not a list of stocks to buy, and a setup on a chart is not a prediction.
Most people who day trade lose money; the scanner does not change that.
It only saves you from flipping through 500 charts by hand.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe                         # Nifty 500 -> trader/universe.txt
python3 "${CLAUDE_SKILL_DIR}/scan.py" universe --universe nifty50      # or all (EQUITY_L, series EQ)
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily                            # before the open -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" daily --symbols RELIANCE,SBIN,M&M  # or --watchlist FILE, --limit 200
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb                              # after 9:35 AM IST -> trader/watchlist.json
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --at 10:15                   # cut the clock at 10:15 AM IST
python3 "${CLAUDE_SKILL_DIR}/scan.py" orb --watchlist trader/watchlist.json --json
```

Flags: `--min-price 10` (rupees), `--min-turnover` (price times volume in rupees crore: daily 10, orb 0), `--min-volume` (shares, 0), `--or-minutes 15`, `--max-confirm 200` (orb stage 2), `--now "2026-11-27 10:15"` (IST) to pin the clock, `--offline PATH` to read saved Yahoo files, `--no-write`, `--show N`, `--json`.
Exit code 0 when the scan found something, 1 when it found nothing or could not run (the reason is one plain line).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/universe.txt` | written by `universe`: a `#` header line, then one `SYMBOL\|Name` a line, read by `daily` and `orb` |
| `trader/watchlist.json` | written by `daily` and `orb`: `mode`, `as_of` (IST), `universe`, `scanned`, `failed`, `exchange` "NSE", `currency` "INR", `hits[]`. trader-news and trader-entry read `hits[].symbol` |
| `trader/config.json` | `no_entries_after` (default 14:30, the last time for a new entry) and `holidays` (extra NSE holidays, `{"YYYY-MM-DD": "name"}`) |

Symbols are plain NSE symbols everywhere: `RELIANCE`, `M&M`, `BAJAJ-AUTO`.
The script adds `.NS` (and URL-encodes `&`) only when it asks Yahoo.

## The universe

`universe` downloads one of NSE's public CSV lists from `nsearchives.nseindia.com` (a plain download, no login, no cookies) and caches it in `trader/universe.txt`:

| `--universe` | file | kept on the 2026-11-28 files |
| --- | --- | --- |
| `nifty500` (default) | `content/indices/ind_nifty500list.csv` | 495 of 501 rows |
| `nifty50` | `content/indices/ind_nifty50list.csv` | 50 |
| `all` | `content/equities/EQUITY_L.csv`, series EQ (`--series EQ,BE` adds BE) | every EQ-series listing |

Only series EQ is kept by default.
The Nifty 500 list carries three REITs (series RR) and three BE names (trade-for-trade: delivery only, no intraday square-off), and those six are left out.
A symbol must be plain: letters, digits, `&` and `-`.
Refresh the list now and then; NSE rebalances its indices twice a year.

## The daily scan (before the open)

Yahoo's spark endpoint returns closes for 20 symbols a request, so the Nifty 500 takes 25 requests.
Yahoo's daily bars are split-adjusted.
Liquidity comes from the spark meta: last price at least `--min-price` (₹10) and the last session's turnover (price times volume) at least `--min-turnover` crore (₹10 crore).
Run it before 9:15 AM IST or after 3:30 PM IST: during the session the volume is the day's so far, and today's daily bar is left out until the 3:30 PM close.

The setups are computed from daily closes only (spark has no highs or lows):

| setup | the rule on closes |
| --- | --- |
| `breakout_20d` | the last close is above every close of the 20 sessions before it |
| `bull_flag` | up more than 10 % over the 10 sessions before the last 5, then the last 5 closes inside a 5 % range |
| `reclaim_ma20` | the close before was under its 20-day average, the last close is above it |
| `oversold` | RSI 14 (Wilder) under 30 |
| `oversold_bounce` | RSI 14 was under 30 yesterday and today closed up |

Hits are listed most traded first (price times volume).
Each hit carries `max_move_pct`, the biggest one-day close-to-close move of the last 30 sessions.
At 10 % or more it also says `check_corporate_actions: true` and the printout flags it.

## The opening-range breakout scan (during the session)

The opening range is the first `--or-minutes` (15) of the session: the 9:15, 9:20 and 9:25 five-minute bars.
The 9:00 to 9:08 pre-open auction is not part of it.
A hit is the first completed 5-minute bar to CLOSE above the range high, at that bar's close time.

1. Stage 1, every symbol: spark closes of today's 5-minute bars, 20 a request.
   Spark leaves out a bar whose close repeats the bar before (common on NSE, where prices move in 5-paise ticks), so the scanner carries the last close forward into those slots.
   A chart goes on only if a completed bar after the range closed at or above the highest close of the range.
   That is a necessary condition (the range high is at least every range close), so no breakout is lost.
2. Stage 2, each candidate: the v8 chart with real highs and lows, one request each.
   Range high = the highest high of the range bars, range low = the lowest low.
   Stage 2 checks at most `--max-confirm` (200) candidates, the most traded first, and prints PARTIAL with the count it skipped.
   `--max-confirm 0` checks them all.

A chart is usable in stage 2 only when every 5-minute bar from 9:15 to the cutoff is there; a missing bar means a halt, a thin stock or a Yahoo gap.
Yahoo's NSE 5-minute bars often have a null 3:20 PM bar, which does not matter here because new entries stop at 14:30.
A bar off the 5-minute grid (the live tick) is dropped, and a bar counts only once it is complete (start + 5 minutes).
Before 9:35 AM IST, on a weekend or NSE holiday, after the 3:30 PM close, or after `no_entries_after` (an expired setup) it prints one plain line and writes nothing.

## The user's own strategy

Before any scan, read `trader/config.json`.
If it has a `"strategy"` note, follow it: it is the rule the user chose, and it beats the defaults here.
If `trader/focus.txt` exists, pass `--focus trader/focus.txt` to `orb`: every chart still counts toward the market breadth, but only those symbols can be hits.
Every ORB hit carries `breadth`: the share of all scanned charts above their 9:15 close at that bar.
When the strategy asks for breadth above 50%, a hit at 50% or below is a skip, and say so plainly.
When several hits qualify, take the earliest trigger; on a tie, the most traded stock.

## Small accounts

The scanner leaves out stocks that cost more than one share the account can buy.
It works that price out from `trader/config.json`: the budget minus the cash buffer, capped by `max_position_pct` and `max_order_inr`.
With a ₹1,000 account and a 5% buffer that is ₹950, so SBIN at ₹1,123.90 is left out and HDFCBANK at ₹857.25 stays.
`--max-price 1500` sets the cap by hand and `--max-price 0` turns it off.
The summary line says how many were left out.

## The NSE calendar

- Session: 9:15 AM to 3:30 PM IST (UTC+05:30, no daylight saving), Monday to Friday.
- The 2026 NSE trading holidays are built in, from NSE circular NSE/FAOP/71777 (December 12, 2025): Republic Day, Holi, Shri Ram Navami, Shri Mahavir Jayanti, Good Friday, Dr. Baba Saheb Ambedkar Jayanti, Maharashtra Day, Bakri Id, Muharram, Ganesh Chaturthi, Mahatma Gandhi Jayanti, Dussehra, Diwali-Balipratipada, Prakash Gurpurb Sri Guru Nanak Dev and Christmas.
- The 2027 list is not published yet.
  For a 2027 date the script still knows weekends and prints a one-line warning; add the holidays to `trader/config.json` `"holidays"` once NSE publishes them.
- Muhurat trading (the Diwali evening session) is not supported: the scanner treats that day as closed.

## Market context with the NSE MCP servers

The script reads Yahoo and NSE's archive files only.
Claude can add live NSE context with the user's MCP servers, as separate steps:

- Before or after a scan, the cm-market MCP's `cm_get_index_quote("NIFTY 50")` and `cm_get_index_quote("INDIA VIX")` say what the market is doing; a breakout list on a falling Nifty with a jumping India VIX deserves a sentence of caution.
- During the session, the cm-market MCP's `cm_get_live_gainers` and `cm_get_live_losers` show the day's movers, and `cm_get_market_wrap` gives breadth, sector leaders and the most active stocks; compare them with the scan's hits.
- As a quick liquidity filter, the nse-bhavcopy MCP's `get_top_by_volume` lists the most traded stocks of the last session; pass the ones you want to `--symbols`.
- For any daily hit with a big gap (`check_corporate_actions` true, or a jump you can see), call the nse-bhavcopy MCP's `get_corporate_actions(symbol, fromDate, toDate)` over the last 30 sessions before trusting it.
  A bonus or split ex-date can make a chart jump (a 1:1 bonus looks like -50 % in unadjusted data); Yahoo's daily bars are adjusted, but say so when an action is there.

cm-market data is live only from 9:15 to 3:30 PM IST and stale outside those hours.

## Data and limits

- Yahoo's chart and spark endpoints are free, unofficial and can lag. Bars are 5-minute bars, bar by bar, never tick by tick.
  query2 first, query1 on a 429 or 5xx, one retry after a 5-second wait on a 429.
- Partial results are said as partial: "Fetched 480 of 495 charts (15 failed or had no data)".
  Never round a partial scan up to "the whole market".
- The scanner never calls `www.nseindia.com/api`; it reads NSE's public archive files only.

## Steps

1. Once a week or so: `scan.py universe` (Nifty 500).
2. Before the open: `scan.py daily`.
   Tell the user the counts (fetched, liquid, scanned, hits) and the top few by setup.
   Check corporate actions for any flagged hit.
3. After 9:35 AM IST (10:15 is the classic): `scan.py orb`.
   Tell the user how many usable charts broke their range and when, and that a later hit is closer to the price now.
   Add the Nifty 50 and India VIX in one line.
4. The user picks one chart.
   Hand it on: `/trader-news SYMBOL` (what is moving it), then `/trader-entry SYMBOL` (the entry bar by bar).
   Never pick for them.

## Example: Friday 2026-11-27 at 10:15 AM IST

The five real 5-minute charts in `tests/fixtures/nse` (RELIANCE, TCS, INFY, HDFCBANK, SBIN), scanned at 10:15 AM:

```
python3 scan.py orb --offline charts/ --now "2026-11-27 10:15"
Opening-range breakout scan, Fri 2026-11-27 10:15 AM IST: 15-minute range (9:15 to 9:30 AM), 5-minute bars, Yahoo.
Fetched 5 of 5 charts; 5 usable; 5 candidates, 5 confirmed with real highs and lows.
2 of 5 charts closed above their opening-range high by 10:15 AM:
   9:40 AM  SBIN           ₹1,142.50  range 1,131.95 to 1,141.35  +0.10% over
  10:10 AM  HDFCBANK         ₹865.80  range 858.00 to 864.45  +0.16% over
```

HDFCBANK's range is the 9:15 to 9:25 bars, high 864.45, low 858.00; the 10:05 bar closed at 865.80, 0.16 % over the high, at 10:10 AM.
The user picks HDFCBANK and Claude hands it to `/trader-news HDFCBANK`, then `/trader-entry HDFCBANK`.

The daily scan the next morning (closes through Fri 2026-11-27) tags SBIN a bull flag: up 18.1 % over the 10 sessions before the last 5, then the last 5 closes inside a 3.7 % range.
Over the first 19 Nifty 50 names it tags AXISBANK a bull flag and BEL a 20-day breakout.

## Rules

- Say what was scanned: how many symbols, how many charts came back, how many were usable, and the time of the data in IST.
- Say "matched a rule", never "a buy", "a winner" or "a good trade".
- Never print a P&L, a return or a profit figure.
- A hit is stale once the price has moved on. Re-run before acting on it.

## What it never does

It never places, sizes or checks an order, never says which stock to buy, never calls data live, and never promises that a setup works.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
