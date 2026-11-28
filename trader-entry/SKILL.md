---
name: trader-entry
description: >-
  Entry Timer for NSE stocks. Watches a setup bar by bar and tells you the
  moment to get in. Reads free Yahoo .NS 1-minute or 5-minute bars, builds
  the opening range (the 9:15, 9:20 and 9:25 IST bars by default) and calls
  the entry on the first completed bar that CLOSES above the range high, or
  above a level you give it (like a 20-day high from the scanner), with an
  optional volume check. Says pre-open, waiting and how far, triggered with
  the IST time and the rupee price, expired, or closed (weekends and NSE
  holidays, with the next open), and writes trader/entry.json for
  /trader-exit. Long side only. It never places an order. Use when the user
  says "tell me when to get in", "watch HDFCBANK", "watch Reliance", "has it
  broken out", "did it break the opening range", "ORB entry", "entry
  signal", "time my entry", "check my watchlist", "is the NSE open", or
  after /trader-scanner and /trader-news, before /trader-exit.
argument-hint: "[SYMBOL] [--setup orb|level] [--interval 5m|1m]"
---

# trader-entry

The Entry Timer turns a setup into one moment: the bar that confirms it.
It reads bars, 1-minute or 5-minute, and waits for each one to finish.
A price that pokes above the high in the middle of a bar is not an entry.
A bar that CLOSES above it is.
Then it says the time and the price, writes them down for the Exit Planner, and stops.
It never buys anything.
Day trading loses most people money, and a clean signal does not change that.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/entry.py" check HDFCBANK                # 15-minute opening range, 5-minute bars
python3 "${CLAUDE_SKILL_DIR}/entry.py" check HDFCBANK --write        # also save trader/entry.json
python3 "${CLAUDE_SKILL_DIR}/entry.py" check SBIN --setup level --level 1165.10
python3 "${CLAUDE_SKILL_DIR}/entry.py" check RELIANCE --interval 1m --min-volume-x 1.5
python3 "${CLAUDE_SKILL_DIR}/entry.py" watch HDFCBANK --until 14:30  # one line per closed bar, stops on the trigger
python3 "${CLAUDE_SKILL_DIR}/entry.py" watchlist                     # every hit in trader/watchlist.json
```

Symbols are plain NSE symbols (`RELIANCE`, `M&M`, `BAJAJ-AUTO`); the script adds `.NS` for Yahoo.
Other flags: `--or-minutes N` (default 15), `--json`, `--offline FILE` (a saved Yahoo chart JSON, `.json` or `.json.gz`, or a folder of `<SYMBOL>.json`), `--now "2026-11-27 10:15"` (IST) to replay a day.
`watch` with `--now` or `--offline` runs on a simulated clock and replays the day bar by bar without waiting.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/watchlist.json` | the scanner's hits (`hits[].symbol`), for `watchlist` |
| `trader/config.json` | `no_entries_before` (09:30) and `no_entries_after` (14:30), IST, and `holidays` (extra NSE holidays). Optional |
| Yahoo chart API | today's bars, `range=1d&interval=5m` (or `1m`): free, unofficial, can lag |
| `trader/entry.json` | with `check --write`, or when `watch` triggers: symbol, setup, status, time, bar, price, level, opening range, `exchange` "NSE", `currency` "INR" |

## The rule

- **Opening range (orb).** The high and low of the first 15 minutes: the 9:15, 9:20 and 9:25 IST five-minute bars, or fifteen 1-minute bars.
  The level to beat is the range high.
  The 9:00 to 9:08 pre-open auction is not part of the range.
- **Level.** A price you give, in rupees, like a 20-day high from `/trader-scanner`.
- **The trigger** is the first completed bar after the range that CLOSES above the level.
  A wick above is not a trigger.
  A close exactly at the level is not above it.
- **The time** is that bar's close time (the 10:05 bar closes at 10:10 AM IST).
  The price is its close, in rupees.
- **Only closed bars count.** A bar is closed when the clock passes its start plus 5 (or 1) minutes and Yahoo has caught up to that moment (it waits a minute at most).
  Yahoo's live tick is never a bar.
- **Volume, if you want it.** `--min-volume-x 1.5` also needs the trigger bar's volume at 1.5 times the range bars' average.
  Yahoo's NSE 9:15 bar nearly always reports volume 0, so the average is over the range bars that report volume (in practice the 9:20 and 9:25 bars, usually the busiest of the day), and 1.0 is already strict.
- **Time limits.** No entries before 9:30 or after 14:30 IST (config), well ahead of the brokers' intraday (MIS) auto square-off at about 15:15 to 15:25.
- **What it says.**
  Pre-open before 9:15.
  Range forming until 9:30.
  Waiting (and how far the last close is from the level), triggered, or expired after 14:30.
  On a weekend or an NSE holiday: market closed, and the next open.

## The NSE calendar

- Session: 9:15 AM to 3:30 PM IST (UTC+05:30, no daylight saving), Monday to Friday.
- The 2026 NSE trading holidays are built in (NSE circular NSE/FAOP/71777): for example Diwali-Balipratipada on 2026-11-10 and Prakash Gurpurb Sri Guru Nanak Dev on 2026-11-24.
  On those days `check` says the market is closed and gives the next open, without asking Yahoo.
- The 2027 NSE holiday list is not published yet.
  For a 2027 date the script knows weekends only and says so; add the holidays to `trader/config.json` `"holidays"` once NSE publishes them.
- Muhurat trading (the Diwali evening session) is not supported: that day is treated as closed.

## Steps

1. Get the symbol from the user, or run `entry.py watchlist` after `/trader-scanner`.
   Check `/trader-news` for it first.
2. Run `entry.py check SYMBOL`.
   Tell the user the status in one line: waiting and how far, triggered at what time and price, expired, or closed with the next open.
3. To wait for it, Claude can run `entry.py watch SYMBOL --until 14:30` in the background, or `entry.py check SYMBOL --write` on a `/loop` every 5 minutes.
   `watch` wakes just after each bar closes, prints one line per bar, and exits 0 on the trigger (it writes `trader/entry.json`) or 1 when the setup expires.
   Keep the computer awake while it watches: a sleeping laptop pauses it, and it catches up, late, when it wakes.
4. When it triggers, cross-check the price with the cm-market MCP's `cm_get_stock_quote(SYMBOL)` (live LTP, open, high, low and volume, refreshed every minute).
   If the live price has already run well past the trigger price, say so: the entry Yahoo saw is not the price on the screen now.
   Then say the time and the price, and that nothing was placed.
   If the trigger is more than a bar old, say that too: a late entry is a different trade.
5. Hand off to `/trader-exit` to set the stop and the target BEFORE anything is bought.

## Example: HDFCBANK, Friday 2026-11-27

Real Yahoo 5-minute bars (`tests/fixtures/nse/HDFCBANK.NS-5m-60d.json`).
The opening range is ₹858.00 to ₹864.45.
At 10:08 the 10:05 bar is still open, so it waits:

```
WAITING  last close ₹863.30 (10:00 bar), ₹1.15 under the range high ₹864.45 (-0.13%).
The 10:05 bar is still forming (₹865.80 so far, closes 10:10 AM); it does not count until it closes.
```

At 10:10 the bar has closed:

```
HDFCBANK  Fri 2026-11-27 10:10 IST  opening-range breakout (15-minute range) on 5-minute bars (Yahoo, free, can lag)
Opening range 9:15-9:30: high ₹864.45, low ₹858.00 (3 of 3 bars).
TRIGGERED 10:10 AM IST at ₹865.80: the 10:05 bar (bar 10) closed above the range high ₹864.45 (+0.16%).
This is the moment to get in, if you take the trade. Nothing was placed.
Next: set the stop and target BEFORE you buy: /trader-exit (exit.py plan --from trader/entry.json).
```

With `--min-volume-x 1` the 10:05 bar is too thin (0.58x the range's volume) and nothing else qualifies by 14:30, so the setup expires.
SBIN the same morning triggered at 9:40 AM at ₹1,142.50 (range high ₹1,141.35, 2.76x the range's volume).
On Mon 2026-11-23 HDFCBANK never closed above its ₹859.50 range high and the setup expired at 14:30.
On Sat 2026-11-28 `check` says the NSE is closed (weekend) and the next open is 2026-11-30 09:15 IST.

## Rules

- Bar by bar, on free Yahoo 1-minute or 5-minute bars. They are unofficial and can lag. Say so when a minute matters.
- A signal is information, not an order, and not a promise. Nothing here promises winning trades or money.
- Long side only. This pack plans longs only. If the user wants a short, say that.
- One trigger per setup per day: the first close above. Later closes do not reset it.
- Never call an entry early because a bar looks like it will close above.

## What it never does

It never places an order, never sizes a position, never sets the stop (that is `/trader-exit`), never moves the level after the fact, and never counts a bar that has not closed.
It never runs `/trader-broker` from a background watch: nobody is there to say yes.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
