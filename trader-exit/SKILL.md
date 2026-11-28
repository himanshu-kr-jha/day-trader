---
name: trader-exit
description: >-
  Exit Planner for NSE intraday trades. Sets your stop and your target before
  you enter, so you know when to get out. Reads the entry from trader-entry (or
  a rupee price you give), puts the stop at the opening-range midpoint by
  default (or the range low, your price, a percent, or a multiple of the ATR),
  rounds it down to the NSE tick size, and sets the target at 2R (or 1R, or
  your price) on the tick. Refuses a stop at or above the entry, a target at or
  below it, or a stop too tight to survive the spread (under 3 ticks or 0.05%
  of the price), and says why. Flat by 15:10 IST, ahead of the MIS auto
  square-off. Writes trader/plan.json for the Time Machine, the Budget Manager
  and Price Alerts. Long side only. Use when the user says "where's my stop",
  "set my stop and target", "stop loss for SBIN", "plan the exit", "when do I
  get out", "what's my R", "risk reward", "SL kahan lagau", "target and SL",
  "exit before square-off", or right after /trader-entry triggers, before
  /trader-timemachine.
argument-hint: "[--stop or-mid|or-low|price:X|pct:X|atr:K] [--target 2R|1R|price:X]"
---

# trader-exit

The Exit Planner decides how a trade ends before it starts.
The stop is where the setup has failed.
The target is where you take what you came for.
Both are set BEFORE the entry, written down and handed on, so nobody has to decide anything in the middle of a fast move.
A stop is a plan, not a guarantee: a gap, a circuit limit or a fast market can fill past it.
Day trading loses most people money: SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money, and a neat plan does not change that.

It works on NSE cash equities, in IST (UTC+05:30) and in rupees.
Symbols are plain NSE symbols: `SBIN`, `RELIANCE`, `M&M`, `BAJAJ-AUTO`.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan                          # trader/entry.json: midpoint stop, 2R target
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop or-mid --target 1R --write
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --stop atr:1.5           # needs the session's bars (Yahoo or --offline)
python3 "${CLAUDE_SKILL_DIR}/exit.py" plan --symbol SBIN --entry 1142.50 --or-high 1141.35 --or-low 1131.95
python3 "${CLAUDE_SKILL_DIR}/exit.py" show                          # the current trader/plan.json
```

Other flags: `--flat-by 15:10`, `--json`, `--now "2026-11-27 09:41"` (IST), `--entry PRICE` with a waiting entry.json to plan ahead, `--setup level`, `--offline FILE` (a saved Yahoo chart JSON, or a folder with `<SYMBOL>.NS-5m-60d.json`, for an ATR stop), `--config PATH`.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/entry.json` | the trigger from trader-entry: symbol, entry price, time, bar, opening range |
| `trader/config.json` | `flat_by` (15:10), `min_reward_risk` (1.0: a note here, trader-risk enforces it), `tick_size` per symbol (`{"SBIN": 0.05}`), extra `holidays` (`{"2027-01-26": "Republic Day"}`) |
| Yahoo chart API | only for an `atr:K` stop: the session's bars of `<SYMBOL>.NS` up to the entry bar, free and unofficial, can lag |
| `trader/plan.json` | with `--write`: entry, stop and its rule, target and its R, risk a share, reward:risk, flat by, the tick used. trader-timemachine, trader-budget and trader-alerts read it |

## Stops and targets

| stop | where it goes |
| --- | --- |
| `or-mid` | the opening-range midpoint (the default for an opening-range breakout) |
| `or-low` | the opening-range low: wider, so fewer shares for the same max loss |
| `price:X` | your price |
| `pct:X` | X percent under the entry |
| `atr:K` | K times the 14-bar ATR under the entry, on the session's bars up to the entry bar. With fewer than 14 bars by then it averages all of them and says so |

A level setup has no opening range to lean on, so it needs a stop you name.

- **The NSE tick.** Every price the plan sets is on the tick, never just to the paisa. The tick comes from `tick_size` in the config, or else from the entry price's slab (April 2025 revision): under ₹250 it is ₹0.01, ₹250 to under ₹1,000 is ₹0.05, ₹1,000 to under ₹5,000 is ₹0.10, ₹5,000 to under ₹10,000 is ₹0.50, ₹10,000 to under ₹20,000 is ₹1.00, and ₹20,000 and up is ₹5.00. NSE fixes each scrip's tick once a month from the previous month-end close, so the slab is an approximation and the tool says so. Put the real tick in the config when you know it.
- **Rounding.** The stop rounds AWAY from the entry to the tick (down, for a long). Risk = entry minus stop. Target = entry + R x risk, rounded half up to the tick. `2R` by default; `1R`, `1.5R` or `price:X` also work.
- **Refused, with the reason.** A stop at or above the entry. A target at or below it. A risk under the larger of 3 ticks and 0.05% of the price: too tight to survive the spread, normal wiggle would stop you out. An entry.json that has not triggered (unless you give `--entry`). A short: this pack plans longs only.
- **Flat by.** 15:10 IST by default (or `flat_by` in the config). Out by then, win or lose, no overnight hold. It sits ahead of the brokers' MIS auto square-off, which usually runs from 15:15 to 15:25; a later flat-by gets a note, and one at or after the 15:30 close is refused. An entry at or after the flat-by time is refused. NSE has no early closes. Muhurat trading (the special Diwali evening session) is not supported.
- **Trading days.** It knows the 2026 NSE trading holidays (circular NSE/FAOP/71777). The 2027 list is not published yet: for a 2027 date it warns once and asks for the dates in the config's `holidays`.

## Steps

1. Run it right after `/trader-entry` triggers. Before that, `--entry PRICE` plans ahead at the level you expect.
2. Cross-check the entry price with the cm-market MCP's `cm_get_stock_quote` for the symbol during market hours (09:15 to 15:30 IST). Yahoo is free and can lag; if the live LTP is clearly away from the entry, say so and plan from the live price with `--entry`.
3. Use the default stop for an opening-range breakout unless the user names another. A level setup needs one: ask.
4. Run `exit.py plan --write`. Read back the entry, the stop and its rule, the target and its rule, the risk a share (in rupees and in ticks), reward:risk and flat by. Repeat any note it prints, the tick note included.
5. If it refuses, say the reason and the fix (a wider stop, a farther target). Never loosen anything on your own.
6. Say once that the stop is a plan, not a guarantee.
7. Hand off to `/trader-timemachine` to replay the plan, then `/trader-budget` to size it to the max loss per trade and estimate the charges. Offer `/trader-alerts` for the stop, the target and the flat-by time. Claude can keep `entry.py watch` running in the background or on a `/loop` until a setup triggers, then come here.

## Example: SBIN on Friday 2026-11-27

The 15-minute opening range (the 09:15, 09:20 and 09:25 bars) is 1,131.95 to 1,141.35.
The 09:35 bar (bar 4) closes at 1,142.50, above the range: the entry is 1,142.50 at 9:40 AM IST.
`exit.py plan --stop or-mid --target 1R --write`:

```
Exit plan: SBIN long (NSE), Fri 2026-11-27, opening-range breakout on 5-minute bars
  Entry         ₹1,142.50 at 9:40 AM IST (bar 4)
  Stop          ₹1,136.60  opening-range midpoint: (₹1,141.35 + ₹1,131.95) / 2 = ₹1,136.65, rounded down to the ₹0.10 tick
  Target        ₹1,148.40  1R (one times the risk)
  Risk a share  ₹5.90 (0.52% of the entry = 59 ticks of ₹0.10)
  Reward:risk   1.0
  Flat by       15:10 IST, win or lose: no overnight hold (MIS)
```

The midpoint ₹1,136.65 is not on SBIN's ₹0.10 tick, so the stop goes down to ₹1,136.60.
The default 2R target would be 1,142.50 + 2 x 5.90 = ₹1,154.30.
trader-budget then sizes it: a ₹500 max loss per trade buys floor(500 / 5.90) = 84 shares, before charges.

## The plan.json it writes

```json
{"created_by": "trader-exit", "symbol": "SBIN", "side": "buy", "date": "2026-11-27", "setup": "orb",
 "entry": 1142.5, "entry_time": "9:40 AM", "entry_bar": 4, "interval": "5m",
 "opening_range": {"high": 1141.35, "low": 1131.95, "minutes": 15},
 "stop": 1136.6, "stop_rule": "or_mid", "stop_label": "opening-range midpoint",
 "target": 1148.4, "target_r": 1.0, "target_label": "1R (one times the risk)",
 "risk_per_share": 5.9, "reward_risk": 1.0, "flat_by": "15:10", "tick_size": 0.1,
 "stop_detail": "...", "created_at": "2026-11-27T04:11:00Z", "note": "A stop is a plan, not a guarantee: ..."}
```

Prices are plain rupee numbers, `entry_time` is IST, `flat_by` is HH:MM IST.
An ATR stop adds `atr` and `atr_bars`.

## Rules

- The stop and the target are set before the entry, never after.
- Never move a stop further from the entry once the trade is on.
- Plain numbers only: entry, stop, target, risk a share, reward:risk. It never prints a P&L or a return.
- Nothing here promises winning trades or money. A 1R target is not a prediction that the price gets there.
- Long side only. This pack plans longs only.
- Not financial advice and not investment advice: consult a SEBI-registered investment adviser.

## What it never does

It never places an order, never sizes a position, never widens a stop to make a plan pass, and never calls a stop a guarantee.

## Defaults from the config

`trader/config.json` can set `"default_stop"` (for example `"or-low"`) and `"default_target"` (for example `"2R"`).
A plan with no `--stop` or `--target` uses them, so the user's chosen rule is applied every time.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
