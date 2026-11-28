---
name: trader-timemachine
description: >-
  Time Machine for NSE intraday trades. Replays every possible outcome of a
  trade before you risk a rupee: 10,000 simulated sessions plus every past
  time the setup fired. Takes the plan from trader-exit (entry, stop, target on
  the NSE tick), rebuilds the rest of the day 10,000 times from the stock's own
  5-minute .NS bars over the last 60 days (09:15 to 15:15 IST, holidays and
  gaps left out), and re-runs the same rule on every past session. Prints the
  odds of target first, stop first, or neither by your flat-by time, where the
  price sits then, the average R before charges, the history, and one honest
  verdict, then hands off to /trader-budget. Seeded and reproducible. Use when
  the user says "run the time machine", "replay this trade", "what are the
  odds", "simulate this SBIN trade", "monte carlo", "backtest this ORB",
  "how often does this hit the target", "is this a coin flip", "will my
  target hit before square-off", or after /trader-exit writes a plan, before
  /trader-budget.
argument-hint: "[path to plan.json, or NSE SYMBOL]"
---

# trader-timemachine

The Time Machine sits between the plan and the money.
trader-exit has set the entry, the stop and the target.
Before anything is sized or sent, this skill asks one question: if today plays out like the stock's own last 60 days, how often does this plan hit the target first, the stop first, or neither?
It answers with 10,000 replays and with the real record of the same rule on every past session.
It is a simulation built from the stock's own recent bars, not a prediction.
Day trading loses most people money: SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money, and a good-looking replay does not change that.

It works on NSE cash equities, in IST (UTC+05:30) and in rupees.
Symbols are plain NSE symbols (`SBIN`, `M&M`); the data is Yahoo's `<SYMBOL>.NS` chart.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run                    # trader/plan.json, 10,000 replays, seed 19
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --until 15:10 --write   # end each replay at your flat-by, save it
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --json
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" run --symbol SBIN --date 2026-11-27 \
    --entry 1142.50 --stop 1136.60 --target 1148.40 --entry-time "9:40 AM"
python3 "${CLAUDE_SKILL_DIR}/timemachine.py" chart --from           # ASCII fan chart of the saved run
```

Other flags: `--replays N`, `--seed N` (default 19), `--window N` (default 2 bars), `--offline FILE` (a saved Yahoo chart JSON, `.json` or `.json.gz`, or a folder holding `<SYMBOL>.NS-5m-60d.json`), `--config PATH` (holidays and tick sizes), `--now "2026-11-27 09:45"` (IST) to pin the clock.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/plan.json` | the plan from trader-exit: symbol, date, entry, entry_time / entry_bar, stop, stop_rule, target, target_r, opening range, tick_size, flat_by |
| `trader/config.json` | `holidays` beyond the built-in 2026 NSE list, `tick_size` per symbol when the plan has none |
| Yahoo chart API | one request: 60 days of 5-minute bars of `<SYMBOL>.NS` (`range=60d&interval=5m`), free and unofficial, can lag |
| `trader/timemachine.json` | with `--write`: `{plan, mc, history}` plus the verdict. `mc` holds the odds, percentiles, the fan-chart bands, 160 sample paths and a 24-bin histogram of the price at `--until` |

## How it works

1. **The pool.** The NSE session is 09:15 to 15:30 IST, 75 five-minute bars. Yahoo's NSE feed has no usable last 15 minutes: the 15:15 bar is a near-empty stub, the 15:20 bar is empty every day, and the 15:25 bar is a flat print of the official closing price (a VWAP of the last 30 minutes, not a traded bar). So the replay uses the 72 bars from 09:15 to 15:15 and drops the rest. It keeps only FULL sessions before the plan's date: all 72 bars. Sessions with a gap in the data, weekends, NSE holidays and today are left out, and the report names the ones it skipped. Every bar becomes four ratios to the bar before it: open, high, low and close over the previous close.
2. **One replay.** Start at the entry price. For each bar left in the day, pick a past bar from the same time of day (plus or minus 2 bars) at random, and scale it to the current price. Bar by bar, it checks the stop first, then the target. A bar that touches both counts as the stop.
3. **10,000 replays** give four odds. Target first. Stop first. Neither, which means the trade was still open at `--until` (default 15:15 IST, the end of the last full bar; pass your flat-by, 15:10 by default). Green, which means target first or above the entry at `--until`. R is +1 at a 1R target, -1 at the stop, and otherwise the distance from the entry at `--until` divided by the risk. R is before charges: brokerage, STT, exchange fees, SEBI fee, stamp duty and GST come off every round trip, and trader-budget estimates them. A gap or a circuit through the stop still counts as -1R here. A real fill can be worse.
4. **The history.** The plan's own rule (the same opening range, stop rule and target R, stops and targets on the plan's tick) runs again on every one of those past sessions. That is what really happened, not a simulation.
5. **The verdict** is one line from the numbers. It looks only at the replays that hit one side, and asks how often the target came first. A bigger target needs to win less often to break even: 1 in (1 + R). That is 50 % at 1R, 33 % at 2R, 25 % at 3R. Less than 5 points from break-even: "Close to a coin flip" at 1R, "Close to break-even" at any other R. 5 to 15 points: "Leans toward the target" or "Leans toward the stop". 15 or more: "Strongly toward" one of them.
6. **Below the verdict**, when it applies: a line when more than 40 % of the replays hit neither (the price at `--until` decides those), and the average R when its sign goes against the lean.

**The seed.** The draws come from Python's `random.Random(seed)`, seed 19 by default. Same plan, same data, same seed: the same numbers, on any machine. Say the seed with every result so the user can repeat it.

**5-minute bars only.** Yahoo keeps 60 days of 5-min bars but only about 7 days of 1-min bars, too few sessions for a fair pool. It refuses, in one plain line, when there are fewer than 20 full sessions, when the entry bar is not in the data (wrong date, not closed yet, a future day), when the plan's date is a weekend or an NSE holiday, or when the plan does not make sense (a stop above the entry, an entry off the 5-minute grid, a short). A live in-progress bar is never used. Muhurat trading is not supported: bars on a weekend or holiday never enter the pool.

## Steps

1. Make sure `trader/plan.json` is today's plan from `/trader-exit`. If there is none, run that first, or pass the plan as flags.
2. Check the stock's corporate actions for the 60-day window with the nse-bhavcopy MCP's `get_corporate_actions(symbol, fromDate, toDate)`, from 60 trading days before the plan's date to the plan's date. A bonus, split or big dividend with an ex-date inside the window leaves an unadjusted jump in the bars (a 1:1 bonus looks like a 50 % crash) and poisons the replay pool. If there is one, say so, and treat the result with suspicion or skip the run.
3. During market hours (09:15 to 15:30 IST), cross-check the plan's entry with the cm-market MCP's `cm_get_stock_quote`. If the live price has already moved well past the entry, the plan is stale: go back to `/trader-exit`.
4. Run `timemachine.py run --until <flat_by> --write` (15:10 unless the plan says otherwise), so "neither" means still open at the time you would get out.
5. Tell the user, in this order: the four odds, the median and the 5 to 95 range of the price at `--until`, the average R (before charges), the history line, then the verdict line and any line under it exactly as printed. Say the seed.
6. If the verdict is a coin flip or close to break-even, say so plainly. Do not dress it up. If the history and the replays disagree, say that too.
7. Say once that this is built from the last 60 days and is not a prediction. Results, news, circuit limits and corporate actions can do things those 60 days never did. Check `/trader-news` for the stock before going on.
8. If the user still wants the trade, hand off to `/trader-budget` to size it.

## Example: SBIN on Friday 2026-11-27

The 15-minute opening range is 1,131.95 to 1,141.35.
The 09:35 bar closes above it: entry 1,142.50 at 9:40 AM IST (bar 4), stop 1,136.60 (the midpoint 1,136.65 down to the ₹0.10 tick), target 1,148.40 (1R, risk 5.90 a share).
Run at 09:45 that morning, so only the 58 full sessions before it feed the pool:

```
10,000 replays of the rest of the session, 9:40 AM to 3:15 PM IST (67 five-minute bars), seed 19.
  target first   46.9 %
  stop first     51.1 %
  neither        2.0 %    still open at 3:15 PM
  green          47.9 %   target first, or above the entry at 3:15 PM
  Price at 3:15 PM: median ₹1,141.85, 90 % of replays between ₹1,123.59 and ₹1,160.50.
  Average R: -0.042 (R = the ₹5.90 risk: +1R at the target, -1R at the stop; before charges).
History: the same rule (15-min opening range, stop at the opening-range midpoint, 1R target) on each of
those 58 real sessions fired 36 times: 12 target, 16 stop, 8 neither. Average R -0.063.
Close to a coin flip: target first 46.9 % vs stop first 51.1 %.
Left out 1 short session(s) (gaps in the data): 2026-10-15.
```

A 0.52 % stop on SBIN is tight for its day: almost every replay hits a side by the afternoon.
At 1R the target has to come first in half of the replays that hit one side; it did in 47.9 %.
The real history was slightly worse than even, and charges make a coin flip a small loser.
That is the honest answer for this setup, and it is what the user should hear before `/trader-budget` sizes it.
The same entry and stop with the default 2R target (1,154.30) comes out "Leans toward the stop": target first 23.3 % vs stop first 61.7 %, where 2R needs 33 % of the replays that hit a side and got 27 %.

## Rules

- Every number comes from the run. Never round a coin flip up into an edge.
- The verdict line and the lines under it are printed by the tool. Repeat them, do not rewrite them. Never judge a 2R or 3R plan by target first vs stop first alone: the verdict already weighs the target's R.
- Simulated odds are not predictions and not promises. Say it once, plainly.
- Free Yahoo data is unofficial and can lag. Bars are 5-minute bars, checked bar by bar, never per trade and never live.
- Always say the seed, so any run can be repeated.
- One plan per run. A changed entry, stop, target or date is a new run.
- Not financial advice and not investment advice: consult a SEBI-registered investment adviser.

## What it never does

It never places an order, never sizes a position, never changes the plan, and never calls a result a sure thing.
It never prints a P&L.
It never uses a bar that has not closed yet, never uses Yahoo's 15:15 to 15:30 bars, and never mixes today's bars into the pool.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
