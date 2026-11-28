---
name: trader-broker
description: >-
  Paper Order Executor for NSE. Paper trading only: it never sends a real
  order to any broker, and nothing is placed, even on paper, without your
  explicit yes. Shows each order as a plain ticket (symbol, qty, MIS or CNC,
  MARKET or LIMIT, stop-loss, target, flat-by time, and the max loss at the
  stop with the estimated brokerage, STT, exchange charges, stamp duty and
  GST), records your yes word for word, records the paper fill at the live
  LTP from the cm-market MCP or at the order's limit, records the paper exit
  at the stop or target, builds the SELL ticket that closes an intraday trade
  by your flat-by time (15:10 IST, ahead of the MIS auto square-off), and
  logs realized P&L net of charges plus each trade's max loss so trader-risk
  can hold the daily limit. Use when the user says "place the order", "buy
  it", "execute", "paper trade it", "record the fill", "my stop got hit",
  "close my position", "square off", "flatten", "get me out", "what did I
  make today", or after /trader-risk passes.
argument-hint: "[order number]"
---

# trader-broker

The Paper Order Executor is the last step of the pack, so it is the strictest.
It is paper only: this pack never sends an order to a broker or an exchange, and there is no broker wiring in it at all.
An order is placed on paper only after two separate gates, every time, for every order:

1. **trader-risk passed this exact order today** (matched by fingerprint).
2. **The user typed an explicit yes for this one order** in the chat.

No PASS, no ticket. No yes, no order, not even on paper.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/ticket.py" show                       # every ticket, READY or not
python3 "${CLAUDE_SKILL_DIR}/ticket.py" approve --index 1 --reply "yes"
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --index 1 --price 1149.00
python3 "${CLAUDE_SKILL_DIR}/ticket.py" exit --symbol INFY --at stop
python3 "${CLAUDE_SKILL_DIR}/ticket.py" flatten --symbol INFY
python3 "${CLAUDE_SKILL_DIR}/ticket.py" fill --symbol INFY --side sell --qty 53 --price 1128.50 --reason flat
python3 "${CLAUDE_SKILL_DIR}/ticket.py" log
```

`ticket.py` makes no network calls.
It renders tickets, checks that a reply is a real yes for that order, keeps the paper ledger and the paper portfolio, and builds the flatten ticket.
`--now "2026-11-25 09:40"` pins the clock (IST).

## What it reads and writes

| file | what |
| --- | --- |
| `trader/orders.json` | the proposed paper orders (trader-budget writes it; `flatten` replaces it) |
| `trader/state/risk.json` | trader-risk's verdicts; only a PASS from today is READY |
| `trader/state/broker.json` | the paper ledger: every yes (word for word), no and fill, each entry's max loss, each exit's realized P&L |
| `trader/portfolio.json` | paper cash and shares, with a lot per buy (sold oldest first) |
| `trader/plan.json` | the flat-by time for `flatten` |

The order shape is in trader-budget's SKILL.md ("The orders.json contract").
The paper portfolio looks like `{"cash": 39103.0, "positions": [{"symbol": "INFY", "shares": 53, "lots": [{"id": "INFY-1", "date": "2026-11-25", "shares": 53, "product": "MIS", "price": 1149.0, "cost": 60897.0}]}]}`.
A buy takes its cost from the paper cash; a sell adds the proceeds minus the round trip's estimated charges.

## Steps: the entry

1. `ticket.py show`.
   Only READY tickets go to the user.
   A ticket that is NOT READY or BLOCKED goes back to `/trader-risk`.
2. Show ONE ticket and ask: "Place this paper order? Reply yes or no."
   One order per question.
   Never offer "yes to all".
3. Run `ticket.py approve --index N --reply "<the user's reply, word for word>"`.
   If it prints "Not recorded", the reply was not an explicit yes for this order (for example "sure", "ok", "haan", "yes to all", or a yes that names a different stock or quantity).
   Ask again.
   Never turn a reply into a yes yourself.
4. Record the paper fill.
   For a MARKET order, call the cm-market MCP's `cm_get_stock_quote` for the symbol and use its LTP: `ticket.py fill --index N --price <LTP>`.
   For a LIMIT order, `ticket.py fill --index N` fills at the limit once the price has reached it (a BUY limit never fills above its limit).
   The cm-market data is live only from 09:15 to 15:30 IST; outside the session there is nothing to fill at.
5. The ledger keeps the entry's max loss for trader-risk's daily limit.

## Steps: while it is open, and out by the flat-by time

- trader-alerts watches the stop, the target and the flat-by time (`alerts.py add --from-plan`).
  On paper nobody else holds the stop-loss and the target, so when one is hit, record it:
  `ticket.py exit --symbol INFY --at stop` (or `--at target`).
  Both levels were part of the order the user said yes to, so this needs no new yes.
  If the price gapped through the stop, pass where it really traded: `--at stop --price 1138.00`.
- By `flat_by` (15:10 IST, ahead of the broker's MIS auto square-off at about 15:15 to 15:25), anything still open gets closed:
  1. `ticket.py flatten --symbol INFY` writes a MARKET SELL of the paper shares to `trader/orders.json`.
  2. `/trader-risk`. A sell that only closes what the user holds is never blocked by the daily limits or the entry window.
  3. `ticket.py show`, then the user's yes for that one order, as above.
  4. `ticket.py fill --index 1 --price <LTP from cm_get_stock_quote>`.
- `ticket.py log` shows the day: every yes, every fill, the max loss at the stops and the realized P&L net of estimated charges.

## Example: INFY on Wednesday 2026-11-25

```
ORDER 1 of 1, PAPER (nothing is sent to any broker)
  BUY 53 INFY on NSE, MIS, MARKET, good for today
  stop-loss 1140.90
  target 1165.20
  flat by 15:10 IST
  max loss about ₹493.60 if the stop fills at 1140.90, incl. about ₹64.30 of charges (it can fill worse in a fast market)
  READY: trader-risk PASS, waiting for your yes
  The paper order, exactly:
    {"symbol": "INFY", "exchange": "NSE", "side": "BUY", "qty": 53, "product": "MIS", "order_type": "MARKET",
     "stop_loss": 1140.9, "target": 1165.2, "validity": "DAY", "flat_by": "15:10"}
  Reply "yes" to place this one paper order, or "no" to skip it.
```

The user replies "yes".
`approve` records it word for word and places the order on paper.
Claude reads the LTP with `cm_get_stock_quote` and records `fill --index 1 --price 1149.00`: paper cash ₹39,103.
The 09:45 bar trades down to 1140.10, so the stop is hit: `exit --symbol INFY --at stop`.

```
Realized P&L: -₹429.30 gross (bought at 1149.00 on average), minus about ₹64.30 of estimated charges = -₹493.60 net.
Paper cash now ₹99,506.40
```

Had it been held to the flat-by time instead, the 15:10 bar's close of 1128.50 would have lost ₹1,086.50 gross and ₹1,150.38 net: the stop did its job.

## Portfolio orders

CNC portfolio orders (trader-budget's weights mode, rebalancing, tax harvesting) go through the same two gates and the same `approve` and `fill --index N` steps.
They carry no stop or target, so there is nothing to `exit`; a later SELL is its own order.
A sell relieves the oldest lots first, the FIFO order demat holdings follow, and its realized P&L uses the delivery charges (`charges_cnc` in the config, with STT on both sides and a DP charge on the sell day).
A manual fill takes `--product CNC` for those charges.

## Going live is not part of this pack

This pack never sends real orders.
If the user later wants to trade real money, that is their own decision and their own setup: they would wire a broker's MCP server into Claude themselves, set its order tools to "Needs approval", and keep their API keys out of the chat.
Do not help route orders from this pack to a broker, and never ask for, read, store or repeat API keys, passwords or OTPs.

## What it never does

- Never places an order, even on paper, without both gates, and never two orders on one yes.
- Never places paper orders from a scheduled or background task: nobody is there to say yes.
- Never sends anything to a broker or an exchange, and never asks for broker credentials.
- Never invents a fill price: it comes from the cm-market MCP's LTP, the order's limit, or the user.
- Never promises a fill: on paper a stop fills at the stop, but a real one can fill worse in a fast market.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
