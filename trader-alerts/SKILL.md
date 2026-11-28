---
name: trader-alerts
description: >-
  Price Alerts for NSE stocks. Rings when a price, a stop or the opening bell
  hits. Turns the trade plan into three alerts in one go (the stop, the
  target and "flat by close" at your flat-by time, 15:10 IST by default, ahead
  of the broker's MIS auto square-off), plus above / below / stop / target
  levels in rupees, percent moves from the previous close, any time of day,
  and the 09:15 IST opening bell, each ringing once so you are not spammed.
  Knows NSE hours (09:15 to 15:30 IST) and the 2026 NSE trading holidays,
  works out IST itself, fetches free delayed quotes from Yahoo (SYMBOL.NS) one
  symbol at a time or takes a live cm-market price, and writes
  trader/prices.json for sizing and the risk check. Use when the user says
  "alert me when", "tell me if RELIANCE hits 1,400", "watch my stop", "watch
  my trade", "remind me to square off by 3:10", "is the market open today",
  "is NSE open", "is it a market holiday", "when does the market open", "get
  me a price", "what is SBIN at", or right after /trader-exit writes a plan.
argument-hint: "[symbol] [price]"
---

# trader-alerts

Price Alerts watches the numbers so the user does not have to stare at a chart.
An alert is information, never an order: when a stop alert rings, nothing is sold by this skill.
This pack trades on paper only, so a stop or target alert is the moment to record the paper exit with trader-broker, after trader-risk and the user's yes.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                          # NSE open or closed, next open
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --from-plan                # stop, target, flat by close from trader/plan.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol SBIN --stop 1136.6
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol SBIN --target 1154.3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --at 15:10 --label "flat by close"
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol TCS --pct 3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                          # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check --price SBIN=1124.5      # with a live cm-market price
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote RELIANCE "M&M" --write   # -> trader/prices.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write       # portfolio + plan symbols
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset sbin-plan-stop
```

Symbols are plain NSE symbols (`RELIANCE`, `M&M`, `BAJAJ-AUTO`); quote `M&M` in the shell.
`--now "2026-11-27 15:10"` pins the clock (IST, or add `Z` for UTC); `--offline DIR` reads saved quote files instead of the network.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the trade from trader-exit, for `add --from-plan` |
| `trader/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader/state/alerts.json` | which rules rang and when, so each rings once |
| `trader/prices.json` | the latest quotes in INR, merged in, for trader-budget and trader-risk |
| `trader/portfolio.json` | the symbols held, for `quote --holdings` |
| `trader/config.json` | `flat_by` when the plan has none, and extra `"holidays"` |

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` / `target` | price at or above `price` | after `reset`, or on its own if `"rearm": true` and the price fell back |
| `below` / `stop` | price at or below `price` | same |
| `pct_move` | moved `pct` percent from the previous close (or `ref`), optional `direction` up or down | once per day at most |
| `time` | the IST clock passed `at` ("15:10") on a trading day | once per trading day |
| `opening_bell` | NSE is open (09:15 IST) | once per trading day |

A rule with `"date"` is watched on that IST date only.
`--from-plan` rules carry the plan's date, so yesterday's stop never rings today.
The flat-by time comes from the plan, then `trader/config.json` `flat_by`, then 15:10.
Brokers square off MIS (intraday) positions on their own, usually between 15:15 and 15:25, so 15:10 leaves room to exit on your own terms.

## Quotes

- Yahoo (the default): `query2.finance.yahoo.com/v8/finance/chart/<SYMBOL>.NS`, an unofficial free JSON endpoint in INR, one request per symbol, half a second apart.
  `M&M` is sent as `M%26M.NS`.
  On a 429 it waits and tries once more; on a 429 or a 5xx after that it tries `query1`.
  It identifies itself as `day-trader-skill/2.0`.
- A live price from the cm-market MCP: during market hours, Claude calls the cm-market MCP's `cm_get_stock_quote` (symbol) for each symbol in today's rules.
  It refreshes every minute.
  Pass what it returns with `--price SYMBOL=LTP` (repeatable) and, for a `pct_move` rule, `--prev-close SYMBOL=X`.
  A symbol given this way is not fetched from Yahoo, and `trader/prices.json` records its source as `cm-market`.
- Free Yahoo quotes are unofficial, delayed and can lag.
  They are fine for alerts and for checking a size, not for timing an order.
  Each price in `trader/prices.json` keeps its quote time, and trader-risk only uses one under 15 minutes old.
- Outside 09:15 to 15:30 IST both sources show the last session's price; the check says the market is closed and the price line reads "last", not "is".

`trader/prices.json` keeps its shape: `as_of`, `source`, `note`, `prices` (`{"SBIN": 1123.9}`) and `detail` per symbol (`prev_close`, `time`, `source`, `fetched`).

## The NSE clock

Regular session 09:15 to 15:30 IST, Monday to Friday.
The pre-open call auction (09:00 to 09:08) does not count as open for this pack.
IST is UTC+05:30 all year, with no daylight saving, so the tool needs no time zone files and ignores the computer's own zone.

NSE trading holidays 2026, from NSE circular NSE/FAOP/71777 dated December 12, 2025:
Jan 26 (Republic Day), Mar 3 (Holi), Mar 26 (Shri Ram Navami), Mar 31 (Shri Mahavir Jayanti), Apr 3 (Good Friday), Apr 14 (Dr. Baba Saheb Ambedkar Jayanti), May 1 (Maharashtra Day), May 28 (Bakri Id), Jun 26 (Muharram), Sep 14 (Ganesh Chaturthi), Oct 2 (Mahatma Gandhi Jayanti), Oct 20 (Dussehra), Nov 10 (Diwali-Balipratipada), Nov 24 (Prakash Gurpurb Sri Guru Nanak Dev), Dec 25 (Christmas).

- NSE has no early closes.
- The special Diwali evening Muhurat trading session is not supported: the clock treats that day as closed, and the user should check NSE's own notice for its timing.
- The 2027 list is not published yet (NSE usually publishes it in mid-December).
  Until it is in `trader/config.json` as `"holidays": {"2027-01-26": "Republic Day", ...}`, the clock knows only weekends for 2027 and prints a warning.
  A year listed there counts as known.
- To double-check a day, the cm-market MCP's `cm_get_live_indices` or `cm_get_index_quote` ("NIFTY 50") show whether prices are moving.

## Steps

1. Right after trader-exit writes the plan, run `add --from-plan`.
   Confirm the three alerts back to the user: the stop, the target and the flat-by time, in rupees and IST.
2. Run `check` while the trade is open: every few minutes from a Claude scheduled task or `/loop`.
   Before each run during market hours, read `cm_get_stock_quote` for the plan's symbol and pass it with `--price`.
   Each run fetches only the symbols in today's rules that have no given price, and rings each alert once.
   A price can pass a level between two checks.
3. Tell the user what rang in one line each.
   A stop or target alert means the paper trade should be closed at that level: trader-broker `flatten` builds the sell ticket, then trader-risk, then the user's yes.
   "Flat by close" means close anything still open the same way.
   Never act for them.

## Example: SBIN on Friday 2026-11-27

The opening range (09:15 to 09:25 IST) ran from 1,131.95 to 1,141.35.
The 09:35 bar closed at 1,142.50, above the range: entry 1,142.50, stop at the range midpoint 1,136.60, target 2R at 1,154.30, flat by 15:10.
`add --from-plan` writes `sbin-plan-stop`, `sbin-plan-target` and `sbin-flat-by` for that day.
SBIN never reached the target (the day's high was 1,147.50) and closed at 1,123.90.
A `check` at 15:10 with Yahoo's quote prints:

```
NSE OPEN (2026-11-27 15:10 IST, regular session).
ALERT SBIN is ₹1,123.90: at or below your stop ₹1,136.60 (plan stop: opening-range midpoint).
ALERT Flat by close: it is 15:10 IST (set for 15:10), the market closes at 15:30. If SBIN is still open, close it: trader-broker flatten --symbol SBIN builds the sell ticket, then trader-risk and your yes.
```

Each rings once.
On Saturday 2026-11-28 `clock` says the market is closed for the weekend and opens next on Monday 2026-11-30 at 09:15 IST.
The plan's three alerts are no longer watched; with `add --opening-bell`, the bell rings at 09:15 on Monday.

## Rules

- An alert is a fact about a price or the clock.
  Say it as a fact.
- Never present a Yahoo quote as live.
  It is free, delayed and unofficial; a cm-market price is live to the minute.
- Confirm every new rule back to the user: symbol, type, level in rupees, day.

## What it never does

It never places, cancels or changes an order, never claims a delayed quote is live, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
