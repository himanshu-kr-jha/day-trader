---
name: trader-global
description: >-
  The self-improving gold and Bitcoin paper bot, outside NSE. Trades a champion strategy on
  paper for each asset (separate US-dollar sleeves, default $1,000 each) on hourly bars, long
  and short, with CFD-style costs modelled on a broker such as XM (a spread on every fill,
  overnight financing for each night held). Bitcoin bars come from Binance's public data
  (BTCUSDT), gold from Yahoo's COMEX gold futures (GC=F). Every day it re-tests a grid of
  well-known strategies (Donchian breakouts, EMA trend following, time-series momentum, RSI(2)
  mean reversion, the London breakout for gold) on a rolling 540-day window, ranks them on the
  weaker of the two halves against buy and hold, forward-tests challengers and proposes a
  switch that happens only after the user's yes. Use when the user says "gold bot", "bitcoin
  bot", "BTC paper trading", "XAUUSD", "trade gold on paper", "how is the gold bot doing",
  "crypto strategy", "XM demo", or "promote the gold strategy".
---

# trader-global: gold and Bitcoin on paper

A plain Python bot, no AI in the loop while it trades.
It steps every 15 minutes on GitHub Actions (`global-step.yml`, and `global-daily.yml` at 07:15 IST), because gold trades almost around the clock on weekdays and Bitcoin never stops.
Its state is on the `state-global` branch and its price bars in the Actions cache; the laptop keeps a copy through `ci/laptop-sync.sh pull` (see trader-auto's "Where it runs").
`install-timers` is the laptop alternative: use one or the other, never both.
Everything here is paper; there is no broker code.

## Indian residents: read this first

XM is on the RBI's Alert List of entities not authorised to deal in forex or run forex trading platforms under FEMA.
Do not fund a live XM account or move real money to it.
An XM demo account, or this bot's own paper sleeves, is practice only.
Legal routes for real money later: gold through NSE gold ETFs (for example GOLDBEES) or MCX gold; Bitcoin through an Indian exchange registered with FIU-IND, taxed at 30% on gains plus 1% TDS on transfers.

## What it reads and writes

- `trader/global/config.json`: sleeve size, risk per trade (1%), leverage cap (3x), lab window, promotion rules, and the cost estimates for each asset.
  The costs are estimates: gold $0.30 spread per ounce and 0.02% financing a night; Bitcoin 0.05% spread and 0.06% financing a night.
  Ask the user for their broker's numbers and put them there.
- `trader/global/bars/GOLD.json`, `BTC.json`: hourly bars, two years; `GOLD-15m.json`, `BTC-15m.json`: 15-minute bars (Bitcoin two years, gold from 60 days back, as Yahoo keeps no more). All extended every 15 minutes.
- The grid includes six faster strategies on 15-minute bars (5-hour to 1-day breakouts, 5h/20h and 10h/40h EMA trends, RSI(2) dips).
  On 28 Nov 2026 all six lost over two years of Bitcoin after costs, and on gold they lost from September to early November and won in November, so none qualified; they stay in the lab and earn a challenger slot only by holding up in both halves.
  If the user asks for scalping, explain with numbers: a typical 1-minute Bitcoin move (about 0.03%) is smaller than one round trip's spread (0.05%), and 1-minute scalping rules lost 75% to 97% in a 30-day test after costs.
- `trader/global/registry.json`: each asset's champion, challengers and switch history.
- `trader/global/sleeves/ASSET.json`: each paper sleeve: equity, open position, trades, events.
- `trader/global/reports/DATE.md`: the daily report, emailed at 07:15 IST.

## Commands

```bash
python3 "${CLAUDE_SKILL_DIR}/gbot.py" seed                       # two years of bars, first time only
python3 "${CLAUDE_SKILL_DIR}/gbot.py" daily --mail               # lab, report, email
python3 "${CLAUDE_SKILL_DIR}/gbot.py" step                       # one hourly step (the timer does it)
python3 "${CLAUDE_SKILL_DIR}/gbot.py" status
python3 "${CLAUDE_SKILL_DIR}/gbot.py" promote GOLD 'ID' --yes     # only after the user's yes
python3 "${CLAUDE_SKILL_DIR}/gbot.py" install-timers --enable
```

## The live view

`live.py` serves a page at http://127.0.0.1:8765 (this machine only) that refreshes every 15 seconds: both paper bots, open positions marked to the latest Bitcoin and gold prices, open P&L, distance to the stop, and the bots' events.
It reads the bots' files and changes nothing.
It runs as the systemd user service `trader-live.service`; if the user asks to see the bots live, give them that address.

## How it trades and how it is judged

- A decision is made at an hourly close and filled at the next hour's open plus half the spread.
- The stop is set from the ATR at entry; a bar that opens through the stop fills at its open.
- Size: the loss at the stop is 1% of the sleeve, and the position is never worth more than 3x the sleeve.
- The lab runs every strategy over the last 540 days, splits the trades at the two-thirds mark, and scores each half by return shrunk for its trade count minus half its drawdown.
  The score is the weaker half, so a strategy has to work in both.
- Buy and hold is printed next to the league as the bar to beat.
- Challengers are judged only on hours after they were picked: at least 10 forward trades and 30 days, beating the champion by a point, with a worst drop of 10% or less.
- A switch is proposed in the report and needs the user's yes.
  Never run `promote ... --yes` unless the user said yes to that switch in this conversation.

## Using the XM demo account

The bot cannot drive MetaTrader.
If the user wants to mirror it on the XM demo account, read them the open position from `status` (side, size, entry, stop) and let them place it by hand on the demo.
Note that XM's contract sizes differ (a standard gold lot is 100 ounces), so convert units to lots for them.

## Rules

- Paper only. Nothing in this skill may connect to a broker or exchange account.
- Report the costs as estimates and the league against buy and hold.
- A promoted strategy starts trading from the next hour; it never back-trades.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Leveraged gold and crypto trading can lose money fast; most retail CFD accounts lose money.
- Paper trading only: this bot never sends an order anywhere.
- The bot trades its own paper sleeves automatically because the user switched it on; changing a strategy needs the user's explicit yes.
- Indian residents: no real money on platforms on the RBI's Alert List.
