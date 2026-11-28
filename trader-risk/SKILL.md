---
name: trader-risk
description: >-
  Risk Manager for NSE paper trades. Checks every order against your limits
  and stops anything over them before it can reach the user for a yes. For a
  day trade: a stop is required, the loss at the stop plus the estimated
  Indian charges (brokerage, STT, exchange, SEBI, stamp, GST) must fit your
  max loss per trade, reward:risk must meet your minimum, the day's total risk
  must fit your daily loss limit, no more than your trades per day, and no new
  entries outside 09:30 to 14:30 IST or when NSE is closed (weekends, NSE
  trading holidays). It also keeps the basics for every order: blocked
  symbols, order size, position cap, cash buffer, margin and MIS leverage,
  short sales, F&O and crypto, products other than MIS and CNC, off-tick
  prices, duplicates and a daily order limit. Getting out is never blocked.
  Prints PASS or BLOCK with the reason and records the verdicts so
  trader-broker only shows an order that passed. Use when the user says
  "check my order", "is this safe", "risk check", "does this break my rules",
  "can I take this trade", "how much have I risked today", "am I over my
  daily loss", or before /trader-broker, always.
argument-hint: "[path to orders.json]"
---

# trader-risk

The Risk Manager is the gate between a proposal and the user's yes.
Every order written by trader-budget, trader-broker's flatten or the portfolio skills passes through it.
A BLOCK is final for that order: it is not shown to the user for a yes and it is not placed, not even on paper.
Most people who day trade lose money: SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
These limits keep each loss and each day's losses small.
They do not make a trade win.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/check.py"                           # trader/ files; writes trader/state/risk.json
python3 "${CLAUDE_SKILL_DIR}/check.py" --price INFY=1151.00      # a fresh LTP from the cm-market MCP
python3 "${CLAUDE_SKILL_DIR}/check.py" --json
python3 "${CLAUDE_SKILL_DIR}/check.py" --no-write                # look without recording
python3 "${CLAUDE_SKILL_DIR}/check.py" --now "2026-11-25 09:40"  # pin the clock (IST)
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed NSE paper orders (the shape is in trader-budget's SKILL.md) |
| `trader/config.json` | the limits, charges and extra holidays (trader-budget ships `config.example.json`) |
| `trader/portfolio.json` | paper cash and holdings; if missing, a fresh account funded with the budget |
| `trader/prices.json` | a fresh price raises the entry it measures risk from; also values holdings |
| `trader/state/broker.json` | trader-broker's paper ledger: what was placed today, max losses, realized P&L |
| `trader/state/risk.json` | the verdicts it writes, with a fingerprint of each exact order |

## Percent limits

`max_loss_per_trade_pct` and `max_daily_loss_pct` in `trader/config.json` set the per-trade and daily loss limits as a percent of the account (cash plus holdings in `trader/portfolio.json`, or the budget when there is no portfolio yet).
They grow and shrink with the account.
When a rupee limit (`max_loss_per_trade_inr`, `max_daily_loss_inr`) is also set, the smaller one wins.

## Entries, exits, day trades and portfolio orders

An **entry** opens or adds to a position: a BUY, or a SELL that would go short.
An **exit** only reduces what you already hold in `trader/portfolio.json`.
Getting out must always be possible, so an exit is checked for format, asset and short sales only.
Every other rule (day limits, entry window, loss, reward:risk, blocked list, size, duplicates) turns into a warning for an exit, never a BLOCK.

A **day trade** is an entry that is MIS, or that carries a `stop_loss`, `target` or `plan`.
A **portfolio order** is a CNC order with none of those (trader-budget's weights mode, rebalancing, tax harvesting).
A portfolio order gets the basics but not the day-trade checks, and it does not count as one of the day's trades.

## The checks

Orders are checked in file order, as if each passed order had filled, so a batch that is fine order by order but breaks a limit together is caught.

| check | blocks when |
| --- | --- |
| format | no symbol, side not BUY or SELL, qty not a whole number of shares (or a rupee amount instead), unknown `order_type` or `validity`, a LIMIT or SL order with no price, an SL or SL-M order with no trigger_price, a price off the NSE tick |
| asset | an exchange other than NSE; an option symbol while `allow_options` is false; futures, crypto or anything that is not an NSE equity symbol; a product other than MIS or CNC (NRML is F&O, MTF is margin) |
| short | a SELL of more than you hold (`allow_short` false) |
| blocked | (entries) the symbol is on the `blocked` list |
| size | (entries) under `min_order_inr` or over `max_order_inr` |
| position | (entries) the stock would be over `max_position_pct` of the account after the fill |
| cash | (entries) the buy would leave less than the cash buffer, or need margin (including the broker's MIS leverage) |
| stop | (day trades) no stop while `require_stop` is true; a stop on the wrong side of the entry |
| loss | (day trades) qty x (entry minus stop) plus the estimated round-trip charges over `max_loss_per_trade_inr` |
| reward:risk | (day trades) (target minus entry) / (entry minus stop) under `min_reward_risk` |
| daily loss | (day trades) the max losses at the stops of today's entries, plus this one, over `max_daily_loss_inr` |
| trades | (day trades) `max_trades_per_day` day-trade entries already placed today |
| window | (day trades) before `no_entries_before` or after `no_entries_after`, or the market is closed |
| duplicate | (entries) the same symbol and side twice in one batch, or already placed today |
| daily limit | (entries) `max_orders_per_day` orders already placed today |

How the numbers work:

- **The entry it measures from**: the limit price for a LIMIT order, the trigger for an SL order.
  For a MARKET order, the HIGHER of the plan's entry and a fresh price (under 15 minutes old) from `trader/prices.json` or `--price SYM=LTP`.
  A plan written at 09:40 cannot understate the risk at 09:45 after the price ran up.
  An older price is not used, and it says so.
- **Charges**: the MIS block `charges` in the config for MIS, the delivery block `charges_cnc` for CNC (STT 0.1% on both sides makes a CNC day trade much dearer).
- **Daily loss** counts the full max loss of every day-trade entry placed today, win or lose, as trader-broker logged it.
  If today's realized loss net of charges is bigger (a stop filled worse than planned), the realized loss counts instead.
  Three full-size trades of ₹493.60 use up most of a ₹1,500 day.
- **The window** is IST, a fixed UTC+05:30 worked out in the tool, never from the computer's clock zone.
  The session is 09:15 to 15:30, Monday to Friday.
  The pre-open (09:00 to 09:08) is not tradable here, and Muhurat trading (the special Diwali evening session) counts as closed.
  The 2026 NSE trading holidays are built in, from NSE circular NSE/FAOP/71777 of December 12, 2025.
  The 2027 list is not published yet: until the user adds it under `"holidays"` in the config, only weekends count as closed in 2027, and the tool says so once on stderr.
  Set both `no_entries_*` to null to switch the window off.

Warnings do not block, but say them to the user: a stop that lives only in the plan and not on the order, a price too old to use, an order's stop that differs from the plan's, a missing holiday list, a portfolio order while the market is closed.

## Steps

1. If the price may have moved since the plan, call the cm-market MCP's `cm_get_stock_quote` for the symbol and pass its LTP: `check.py --price INFY=1151.00`.
   For a daily breakout or a big gap, check the nse-bhavcopy MCP's `get_corporate_actions` first: a bonus or split ex-date can look like a crash.
2. Run `check.py`.
   Exit code 0 means every order passed, 1 means at least one was blocked.
3. Tell the user the result in plain words, order by order: the max loss at the stop with the charges, reward:risk, and how much of today's limits it uses.
   For a BLOCK, give the reason and the fix (fewer shares, a closer stop from trader-exit, wait for the window, or skip the trade).
   Never change a limit yourself.
4. If the order changes in any way, run the check again.
   trader-broker matches each order to its verdict by fingerprint, so an edited order is not ready until it passes again, and a verdict from yesterday does not count today.

## Example: INFY on Wednesday 2026-11-25

The INFY order from trader-budget at 09:40 IST, on a fresh ₹1,00,000 paper account with the example config:

```
PASS  #1 BUY INFY 53 shares, MIS, entry
          entry 1149.00 (the plan's entry), stop 1140.90, target 1165.20: risk 8.10 a share
          max loss ₹493.60 incl. about ₹64.30 charges (limit ₹500), reward:risk 2.00 (min 1)
          today before this: 0 of 3 trades, ₹0 of ₹1,500 daily loss

1 passed, 0 blocked at 2026-11-25 09:40 IST. Cash after the passed orders: ₹39,103 (paper account).
```

One more share and it is blocked:

```
BLOCK #1 BUY INFY 54 shares, MIS, entry
          entry 1149.00 (the plan's entry), stop 1140.90, target 1165.20: risk 8.10 a share
          max loss ₹502.92 incl. about ₹65.52 charges (limit ₹500), reward:risk 2.00 (min 1)
          today before this: 0 of 3 trades, ₹0 of ₹1,500 daily loss
        - loss: 54 shares x 8.10 risk a share = ₹437.40 at the stop, plus about ₹65.52 of charges = ₹502.92, over your ₹500 max loss per trade
```

The same 53 shares checked at 09:45 with a fresh LTP of 1151.00 are blocked: 53 x 10.10 = ₹535.30 at the stop plus ₹64.35 of charges is ₹599.65.
At 09:25 they are blocked by the window (no new entries before 09:30 IST).
On Tuesday 2026-11-24 the market was closed for Prakash Gurpurb Sri Guru Nanak Dev.
The 15:12 SELL that closes the position passes, even though it is after the 14:30 entry cutoff: it is an exit.

## Rules

- A PASS only means the order may be shown to the user. It is not a yes.
- Every number comes from the config, the order, the portfolio, the prices or the paper ledger.
- Free Yahoo prices are unofficial and can lag; the cm-market MCP's live LTP is the better check, and a real stop can fill worse than its price in a fast market.
- The charges are estimates from the config; the user should check them against their broker.

## What it never does

It never places an order, never edits an order to make it pass, never loosens a limit, never blocks a sell that only gets the user out, and never treats a PASS as the user's yes.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
