---
name: trader-budget
description: >-
  Budget Manager for NSE day trades. Sizes every position to your budget and
  your max loss per trade, in rupees. Reads the trade plan from trader-exit
  (entry, stop, target), finds the whole shares that fit inside four limits
  (max loss per trade with the estimated round-trip charges included,
  position cap, max order, cash after your buffer), says which limit decided
  it, and writes ONE paper order (MIS, MARKET or LIMIT, stop-loss, target,
  flat-by time, max loss and charges) to trader/orders.json. A stop too far
  away for your max loss is a plain refusal, not a smaller order. Nothing is
  placed. Use when the user says "how many shares", "size this trade", "how
  much should I buy", "I have ₹1 lakh", "I only want to risk ₹500 a trade",
  "what will brokerage and STT cost", "set my rules", "keep 10% in cash",
  or after /trader-exit writes a plan.
argument-hint: "[budget in rupees]"
---

# trader-budget

The Budget Manager turns a plan ("buy INFY at 1149.00, stop 1140.90") into an exact paper order ("buy 53 shares, MIS").
It works inside rules the user sets once.
The stop decides the size: the further away the stop, the fewer shares.
Indian intraday charges (brokerage, STT, exchange charges, SEBI fee, stamp duty, GST) are part of the loss at the stop, so they shrink the size too.
It writes a proposal only.
trader-risk checks it and trader-broker asks the user yes or no, and even then it is a paper trade.
Day trading loses most people money: SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
Sizing to a max loss keeps each loss small; it does not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py"                          # trader/plan.json + trader/config.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --write                  # write trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit --write          # a LIMIT order at the plan's entry
python3 "${CLAUDE_SKILL_DIR}/size.py" --limit 1148.50 --json   # a LIMIT order at 1148.50
python3 "${CLAUDE_SKILL_DIR}/size.py" --price 1151 --write     # size at a fresh LTP if it is above the entry
python3 "${CLAUDE_SKILL_DIR}/size.py" --targets "${CLAUDE_SKILL_DIR}/targets.example.json" --prices trader/prices.json
```

`--now "2026-11-25 09:40"` pins the clock (IST, UTC+05:30).
A plan for another day is refused: make a new one with trader-exit.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/config.json` | the rules (start from `config.example.json` in this folder) |
| `trader/plan.json` | the trade: entry, stop, target, setup, flat-by time (trader-exit writes it) |
| `trader/prices.json` | optional: a fresh price above the plan's entry means a bigger risk (trader-alerts writes it) |
| `trader/portfolio.json` | optional: its paper cash caps the size (trader-broker keeps it) |
| `trader/orders.json` | the one proposed paper order it writes with `--write` |

## Step 1: set the rules once

If `trader/config.json` does not exist, copy `config.example.json` into `trader/config.json`.
Ask the user for each value in plain words:

- **budget**: how many rupees this is for (the example is ₹1,00,000). Only money they can afford to lose.
- **cash_buffer_pct**: how much always stays in cash (default 10).
- **max_loss_per_trade_inr**: the most one trade may lose if the stop fills at the stop, charges included (default ₹500).
- **max_loss_per_trade_pct** and **max_daily_loss_pct**: the same limits as a percent of the account instead, so they grow and shrink with it (for example 2 and 6). When a rupee limit and a percent are both set, the smaller one wins; set the rupee one to `null` to use only the percent.
- **grow_with_account**: true sizes from the paper account as it stands (the cash in `trader/portfolio.json`) instead of the fixed budget, so the position cap and the percent limits follow wins and losses.
- **max_position_pct**, **max_order_inr**, **min_order_inr**: the biggest position (75% of the budget), the biggest order (₹80,000) and the smallest order (₹500).
- The day limits trader-risk enforces: **max_daily_loss_inr** (₹1,500), **max_trades_per_day** (3), **min_reward_risk** (1.0), **require_stop** (true).
- The clock, all IST: **no_entries_before** "09:30", **no_entries_after** "14:30" and **flat_by** "15:10", ahead of the broker's MIS auto square-off (usually 15:15 to 15:25).
- **product**: "MIS" (intraday, the default) or "CNC" (delivery, for a trade held overnight).
- **blocked**: NSE symbols they never want to trade, like `"YESBANK"`.
- **charges**: the MIS rates (below); **charges_cnc**: the delivery rates. Ask the user to check both against their broker's charge sheet.
- **holidays**: extra NSE trading holidays, like `{"2027-01-26": "Republic Day"}`; the 2026 list is built in to trader-risk.
- **tick_size**: a per-symbol tick if NSE has set a different one, like `{"RELIANCE": 0.1}`.
- **paper** stays true: this pack only ever trades on paper.

## Step 2: get a fresh price

Before sizing a MARKET order, call the cm-market MCP's `cm_get_stock_quote` for the symbol.
If its LTP is above the plan's entry, pass it: `size.py --price 1151.00 --write`.
A price that ran up since the plan means a bigger loss at the same stop, so fewer shares.
A lower price never shrinks the risk.

## Step 3: size the trade

```bash
python3 "${CLAUDE_SKILL_DIR}/size.py" --write
```

Whole shares only.
The size is the smallest of four limits:

| limit | shares |
| --- | --- |
| max loss | the most shares whose qty x (entry minus stop) plus the estimated round-trip charges fits `max_loss_per_trade_inr` |
| position cap | budget x `max_position_pct` / entry |
| max order | `max_order_inr` / entry |
| cash | (budget minus the cash buffer) / entry, never more than the paper cash in `trader/portfolio.json` |

The entry it sizes at: the limit price with `--limit`.
For a MARKET order, the plan's entry, or a fresh price (`--price`, or `trader/prices.json` under 15 minutes old) if that is higher.
Prices it sets are rounded to the NSE tick: 0.01 under ₹250, 0.05 to ₹1,000, 0.10 to ₹5,000, 0.50 to ₹10,000, 1.00 to ₹20,000 and 5.00 above.
NSE resets ticks monthly, so a `tick_size` override wins.

The estimated MIS charges (defaults read in November 2026, the user should verify them):

- brokerage: the lower of ₹20 and 0.03% of each executed order;
- STT: 0.025% of the sell side;
- NSE transaction charge: 0.00297% of both sides;
- SEBI fee: 0.0001% of both sides (₹10 a crore);
- stamp duty: 0.003% of the buy side;
- GST: 18% on brokerage plus the transaction charge plus the SEBI fee.

It refuses, and writes no order, when the size is zero shares (the stop is too far for the max loss), the order is under the minimum, reward:risk is under `min_reward_risk`, the stop is not below the entry, the target is not above it (the move already happened), the plan is for another day, the symbol is blocked, or the plan is a short.
Say the reason to the user in one line.

## Step 4: show the user

Show the four limits, which one decided the size, the shares, the rupees, and the max loss at the stop split into the price part and the charges.
Say plainly that a stop is a plan, not a promise: in a fast market it can fill below the stop.
Then hand over to `/trader-risk`.

## The orders.json contract

trader-budget, trader-broker's flatten and the portfolio skills write the same neutral NSE paper-order shape.
Numbers are plain JSON numbers; `qty` is a whole number of shares.

| field | meaning |
| --- | --- |
| `symbol` | the plain NSE symbol, like `INFY`, `M&M`, `BAJAJ-AUTO` |
| `exchange` | always `"NSE"` |
| `side` | `"BUY"` or `"SELL"` |
| `qty` | whole shares |
| `product` | `"MIS"` (intraday) or `"CNC"` (delivery) |
| `order_type` | `"MARKET"` or `"LIMIT"` (trader-risk also knows `"SL"` and `"SL-M"`) |
| `price` | the limit price, LIMIT orders only |
| `stop_loss`, `target` | the exit levels of a day trade |
| `validity` | `"DAY"` (or `"IOC"`) |
| `flat_by` | the IST time the position must be closed by |
| `max_loss`, `est_charges` | notes: the loss at the stop with charges, and the charges alone |
| `source` | notes: `"budget-plan"`, `"budget-weights"`, `"broker-flatten"`, `"rebalance"`, `"tax-harvest"` |
| `why`, `plan` | notes for trader-risk and trader-broker |

The notes are never part of the order's fingerprint, so trader-risk and trader-broker match the order itself.

## Example: INFY on Wednesday 2026-11-25

The opening range (09:15 to 09:30) ran from 1136.20 to 1145.70.
The 09:35 bar closed at 1149.00, above the range: entry 1149.00 at 09:40 IST.
The stop is the opening-range midpoint, 1140.95, rounded down to the 0.10 tick: 1140.90.
The target is 2R: 1165.20.
Risk 8.10 a share.
The example config: ₹1,00,000 budget, 10% cash buffer, ₹500 max loss.

| limit | the math | shares |
| --- | --- | --- |
| max loss | ₹500 / 8.10, charges included | **53 (decides it)** |
| position cap | 75% of ₹1,00,000 = ₹75,000 / 1149.00 | 65 |
| max order | ₹80,000 / 1149.00 | 69 |
| cash | ₹1,00,000 minus ₹10,000 = ₹90,000 / 1149.00 | 78 |

Without charges it would be 61 shares, but 61 shares lose ₹494.10 at the stop plus about ₹71.76 of charges, ₹565.86 in all.
53 shares cost ₹60,897.
Max loss at the stop: 53 x 8.10 = ₹429.30, plus about ₹64.30 of charges = ₹493.60.
It writes:

```json
{"symbol": "INFY", "exchange": "NSE", "side": "BUY", "qty": 53, "product": "MIS", "order_type": "MARKET",
 "stop_loss": 1140.9, "target": 1165.2, "validity": "DAY", "flat_by": "15:10",
 "max_loss": 493.6, "est_charges": 64.3, "source": "budget-plan",
 "why": "opening-range breakout on INFY: 53 shares, bound by your ₹500 max loss per trade (...)",
 "plan": {"entry": 1149.0, "stop": 1140.9, "target": 1165.2, "risk_per_share": 8.1, "max_loss": 493.6,
          "setup": "orb", "entry_time": "09:40", "flat_by": "15:10"}}
```

With the stop at 640.00 instead, one share would lose ₹509.89 with charges, more than the ₹500 max loss: no order.
With a fresh LTP of 1151.00 the same plan sizes to 44 shares (risk 10.10 a share).
At 1158.00 reward:risk falls to 0.42: refused, because the move it was waiting for has mostly happened.
That day the 09:45 bar traded down to 1140.10, so the stop was hit: the honest result of this example is a ₹493.60 loss on paper.

## Weights mode (kept from v1)

`--weights RELIANCE=30,INFY=20` or `--targets FILE` (`targets.example.json` here) splits a budget across a list of NSE stocks by weight.
The cash buffer comes off the top, weights are renormalised to 100, any stock over `max_position_pct` is pinned at the cap and its excess shared out, and slices under the minimum order are dropped.
NSE trades whole shares only, so it needs prices (`--prices trader/prices.json`, or the nse-bhavcopy MCP's `get_bulk_quote` for the last close).
With Friday 2026-11-27's closes the example file buys RELIANCE 20, HDFCBANK 27, INFY 15, TCS 5 and SBIN 8: ₹89,920.95 invested, ₹79.05 left idle.
These are CNC (delivery) portfolio orders with `"source": "budget-weights"` and no stop: trader-risk checks them for the blocked list, order size, position cap and cash buffer, not the day-trade limits.
The example weights are made up; they are not a recommendation.

## Rules

- Proposals only. This skill never places an order and never calls a broker.
- Never size money the user has not said is for this. Ask for the budget and the max loss.
- Every number comes from the config, the plan or the prices. Nothing is guessed.
- No projections: never say what a trade will make. A target is a plan, not a forecast.
- Free Yahoo prices are unofficial and can lag; check them with the cm-market MCP before sizing.
- The charges are estimates. The user's broker contract note is the real figure.

## What it never does

It never places, approves or schedules an order, never raises a limit on its own, never shrinks a stop to fit more shares, and never sizes options, futures, margin, MTF or short positions.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
