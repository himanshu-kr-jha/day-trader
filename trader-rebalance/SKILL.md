---
name: trader-rebalance
description: >-
  Rebalancer for a long-term NSE portfolio. Brings your holdings back to
  their target weights when they drift: values every holding at current
  prices in rupees, works out each stock's drift from its target in
  percentage points, trades only the stocks outside a band (default 5
  points), keeps the cash buffer and the per-stock cap, uses whole shares
  only, estimates delivery charges (STT 0.1% each side, DP charge per sell),
  lists sells before buys, and writes CNC (delivery) paper proposals to
  trader/orders.json. Use when the user says "rebalance my portfolio",
  "my Nifty stocks drifted", "bring it back to the targets", "I added
  ₹20,000", "I got my bonus, top up my portfolio", "am I overweight on
  Reliance", "my SIP money came in", or on a schedule (monthly or quarterly).
argument-hint: "[band in points]"
---

# trader-rebalance

The Rebalancer keeps a long-term NSE portfolio looking like the plan.
Prices move, new money arrives and the targets change; this skill finds the stocks that drifted too far and proposes the trades that bring them back.
It writes paper proposals only: trader-risk checks them and trader-broker asks the user yes or no for each one.
Nothing is placed without the user's explicit yes, and even then it is a paper trade.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/rebalance.py"                    # the drift table, no files written
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --band 5 --write   # proposals -> trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --sell-untracked   # also sell holdings not in the targets
python3 "${CLAUDE_SKILL_DIR}/rebalance.py" --json
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/portfolio.json` | cash and positions in whole shares (`symbol`, `shares`, `lots`); `ticker` and `qty` are accepted too |
| `trader/prices.json` | a rupee price for every holding and every target (trader-alerts writes it) |
| `trader/targets.json` | the target weights, `{"weights": [{"symbol": "RELIANCE", "weight": 30}, ...]}` (see trader-budget's `targets.example.json`) |
| `trader/config.json` | `cash_buffer_pct`, `max_position_pct` (25 if absent), `min_order_inr`, `max_order_inr`, `rebalance_band_pct`, `blocked`, `charges_cnc` |
| `trader/orders.json` | the proposals it writes with `--write`, sells first |

Each proposed order is a plain NSE portfolio order, the same shape trader-budget's weights mode writes:

```json
{"symbol": "INFY", "exchange": "NSE", "side": "BUY", "qty": 5, "product": "CNC",
 "order_type": "MARKET", "validity": "DAY", "source": "rebalance",
 "why": "drifted -5.7 points from its 18.6% target (band 5)", "est_charges": 6.83}
```

There is no stop-loss and no target on a portfolio order, and `est_charges` is a note, not part of the order.

## How it decides

- **Account value** = cash + every holding at its price.
- **Targets**: the weights renormalised over the stock sleeve (account minus the cash buffer), with no stock above `max_position_pct` of the account.
  The excess is shared out, the same way trader-budget does it, so a capped stock is not bought back over the cap every month.
- **Drift** = current percent of the account minus target percent.
- **Band**: only stocks drifting MORE than the band trade (default 5 points).
  A trade takes the stock back to its target in whole shares.
  A small band means more trades and more charges; a wide band means fewer.
- **Whole shares only.** There are no fractional shares on NSE, so a slice smaller than one share is skipped with a note, and a fractional holding in `portfolio.json` is refused as a data error.
- **Sells first**, then buys. Buys only spend cash above the buffer, after their own estimated charges; if there is not enough, all buys are scaled down by the same share.
- Trades under `min_order_inr` are skipped. A trade over `max_order_inr` is cut to the max with a note to run again after it fills.
- **Untracked** holdings (not in the targets) are left alone and listed, unless the user asks to sell them with `--sell-untracked`.

## Indian costs: why the band matters

Every rebalance trade costs real money, so it only trades past the drift band.

- **Capital-gains tax.** Selling a stock you hold realizes a gain or a loss.
  Held 12 months or less it is short-term (STCG); held longer it is long-term (LTCG, with its yearly exemption).
  Before any SELL, send the user to `/trader-tax` to see what the sale would realize, lot by lot.
- **STT on delivery is 0.1% of the buy AND the sell**, far more than the intraday rate.
- **DP charge on every sell**, about ₹15.93 per stock per day (CDSL plus broker, GST included).
  On a small sell it dominates: selling one SBIN share at ₹1,123.90 costs about ₹17.09 in charges, 1.5% of the trade, and the script says so in a note.
- Stamp duty 0.015% on buys, NSE transaction charge, SEBI fee and GST on top.
  Brokerage is 0 by default (many brokers charge none on delivery); set yours under `"charges_cnc"` in `trader/config.json`.
  These are estimates from public rate cards read in November 2026; the user should check them against their own broker's contract note.

## Steps

1. Refresh prices: trader-alerts `alerts.py quote --holdings --write` (Yahoo `.NS`).
   During market hours (09:15 to 15:30 IST) Claude can cross-check with the cm-market MCP's `cm_get_stock_quote` for each holding, or the nse-bhavcopy MCP's `get_bulk_quote` (up to 50 symbols) for the official last close, and write those prices to `trader/prices.json`.
   Before trusting a big move, check the nse-bhavcopy MCP's `get_corporate_actions`: a bonus or split makes an unadjusted price look like a crash.
2. Run `rebalance.py` and show the drift table in plain words: which stocks are over or under, by how many points, and what it would trade.
3. Before any sell, run `/trader-tax` (`lots.py sell SYMBOL SHARES`) and show the capital gain the sale would realize.
4. Show the estimated charges and ask whether the trades are worth it, especially the small ones.
5. If the user wants the trades: `rebalance.py --write`, then `/trader-risk` (`check.py`), then `/trader-broker`, one yes per order.
   In trader-broker that is `ticket.py show`, then `ticket.py approve --index N --reply "<the user's words>"`, then `ticket.py fill --index N --price <LTP from cm_get_stock_quote>`; `ticket.py log` shows the day.

## Example: one year on

A ₹1,00,000 split bought on 2025-11-27 at that day's NSE closes (targets RELIANCE 30, HDFCBANK 25, INFY 20, TCS 15, SBIN 10, cap 25%): 15 RELIANCE, 23 HDFCBANK, 12 INFY, 5 TCS, 9 SBIN and ₹10,095.05 cash.
Valued at the 2026-11-27 closes the account is ₹87,344.
INFY is 2.75 points under its target and SBIN 2.30 over, but nothing is past the 5-point band, so `rebalance.py` says "Nothing is outside the band" and exits 1.
With `--band 2` it proposes SELL 1 SBIN and BUY 2 INFY, and warns that the SBIN sell's ₹17.09 of charges is 1.5% of the trade.
Add ₹20,000 of cash instead and RELIANCE (-5.68 points) and INFY (-5.70) leave the band: BUY 4 RELIANCE and BUY 5 INFY, about ₹13.39 of charges, with HDFCBANK, TCS and SBIN left to wait inside the band.

## What it never does

It never places an order, never trades inside the band to chase small differences, never sells holdings outside the targets unless asked, never buys a fraction of a share, and never says a rebalance will improve returns.
Long only: it never proposes a sell of more shares than you hold.
A rebalance follows the user's own targets, not a forecast: this is not investment advice, and for advice on a real portfolio the user should consult a SEBI-registered investment adviser.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
