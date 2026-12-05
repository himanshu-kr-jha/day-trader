# The Day Trader skill for NSE

17 Claude skills for NSE stocks, gold and Bitcoin: day trade with a scanner, entry timer, exit planner and a time machine that replays every outcome, invest by copying a mutual fund, screening and rebalancing, run self-improving paper bots, and never place an order without your yes.

This is a port of Jake Schincariol's [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) and [trader-skill](https://github.com/Jakeschincariol/trader-skill) from US stocks to India's National Stock Exchange (NSE) cash market.
Both packs are merged into one: the day-trading skills and the investing skills share one budget, one risk check and one paper broker.

Free, MIT, no signup, no API key.
The tools are plain Python (standard library only) that read free public data: Yahoo Finance charts for `.NS` symbols, NSE's public archives and RSS feeds, and fund houses' monthly portfolio files.
Claude can add live data from two NSE MCP servers when they are connected (see below).

Nothing in this pack sends an order to a broker.
It is paper trading only, and even a paper order needs your explicit yes in the chat.

## Install

Copy the folders into your Claude skills folder:

```bash
cp -r trader-* ~/.claude/skills/
```

Project-local instead of global: copy the same folders into your repo's `.claude/skills/`.
Restart Claude Code and the commands show up as `/trader-scanner`, `/trader-budget` and so on.
The tools need Python 3.8 or newer and nothing to pip install.

## The seventeen

Day trading (intraday, MIS):

| command | job | what it does |
| --- | --- | --- |
| `/trader-scanner` | Chart Scanner | Scans the Nifty 500 (or Nifty 50, or every NSE EQ stock) for setups: 20-day breakouts, bull flags, oversold bounces before the open, and opening-range breakouts from 09:15 IST. |
| `/trader-news` | News Monitor | Reads NSE corporate announcements, board meetings, corporate actions and SAST disclosures for every stock you watch, tags them and flags what moves a stock. |
| `/trader-entry` | Entry Timer | Watches a setup bar by bar and tells you the moment a 5-minute bar closes above the opening range. |
| `/trader-exit` | Exit Planner | Sets the stop and target before you enter, rounded to the NSE tick size, flat by 15:10 IST. |
| `/trader-timemachine` | Time Machine | Replays the rest of the session 10,000 times from the stock's own last 60 days of 5-minute bars, plus every past day the same setup fired. |
| `/trader-budget` | Budget Manager | Sizes the trade in whole shares so the loss at the stop, including estimated Indian charges, fits your max loss. Also sizes a target portfolio (weights mode). |
| `/trader-risk` | Risk Manager | Checks every order against your limits (stop, max loss, daily loss, trades per day, entry window, position cap, cash, tick size) and blocks anything over them. |
| `/trader-broker` | Paper Executor | Shows the ticket, records your yes word for word, records paper fills and exits, and keeps a ledger with P&L net of charges. Never sends a real order. |
| `/trader-alerts` | Price Alerts | Rings when a stop, a target, a price, a percent move, the 09:15 bell or your flat-by time hits, on the real NSE calendar. |

Research and investing (delivery, CNC):

| command | job | what it does |
| --- | --- | --- |
| `/trader-analyst` | Earnings Analyst | Sums up a company's last five quarters and years in ₹ crore: revenue, margins, net profit, EPS, growth. |
| `/trader-insider` | Deals Tracker | Tracks NSE bulk and block deals, SAST acquisitions and insider (PIT) disclosures, alerts once per new item and flags stocks you hold. |
| `/trader-copycat` | Fund Copycat | Reads a mutual fund scheme's monthly portfolio file and turns its NSE stocks into weights you can copy, with what it bought, added, trimmed and sold since last month. |
| `/trader-screener` | Stock Screener | Screens companies against your own rules (growth, margins, P/E, sector) and ranks what passes. |
| `/trader-rebalance` | Rebalancer | Brings the portfolio back to its target weights in whole shares, only past your drift band, with delivery charges counted. |
| `/trader-auto` | Paper Bot | Trades the champion strategy on paper by itself every session, re-tests a strategy grid every night without lookahead, forward-tests challengers, and proposes a switch only you can approve. |
| `/trader-global` | Gold and BTC Bot | Paper-trades gold (COMEX futures data) and Bitcoin (Binance data) hourly with CFD-style costs, re-tests trend, momentum and mean-reversion strategies daily against buy and hold, and proposes switches only you can approve. Indian residents: XM is on the RBI's Alert List, so paper or demo only. |
| `/trader-tax` | Tax Lots | Tracks FIFO lots, STCG and LTCG under Indian rules, the ₹1.25 lakh LTCG exemption, loss set-off and harvesting, and keeps intraday P&L separate as speculative income. |

## How to use it

Everything lands in a `trader/` folder in your project, and each skill reads what the last one wrote:

```
scanner -> news -> entry -> exit -> timemachine -> budget -> risk -> broker   (one day trade)
alerts: stop, target, flat by 15:10                                           (while it is open)
copycat or analyst -> screener -> budget (weights) -> risk -> broker          (build a portfolio)
rebalance / tax -> risk -> broker                                             (maintain it)
news / insider                                                                (on a schedule)
```

Put your limits in `trader/config.json` (start from `trader-budget/config.example.json`): account size, max loss per trade, daily loss limit, trades per day, entry window, flat-by time, charges, and any extra holidays.

### A day trade, on real data

SBIN, Friday 27 November 2026, from the 5-minute bars in `tests/fixtures/nse`.

1. **`/trader-scanner`** finds the opening-range breakout: range ₹1,131.95 to ₹1,141.35 (the 09:15, 09:20 and 09:25 bars).
2. **`/trader-entry`** triggers when a 5-minute bar closes above the range: entry ₹1,142.50.
3. **`/trader-exit`** puts the stop at the range midpoint, ₹1,136.65, rounded down to the ₹0.10 tick: ₹1,136.60. Risk ₹5.90 a share, 1R target ₹1,148.40, flat by 15:10.
4. **`/trader-timemachine`** (seed 19) replays the rest of the day 10,000 times: target first 46.9 %, stop first 51.1 %. On the 36 real past sessions where the same rule fired: 12 target, 16 stop, 8 neither. Verdict: close to a coin flip.
5. **`/trader-budget`**, **`/trader-risk`** and **`/trader-broker`** then size it, check it and show you the paper ticket.

The budget example in the tests is INFY on 25 November 2026: entry ₹1,149.00, stop ₹1,140.90, ₹500 max loss.
The loss at the stop is ₹8.10 a share plus estimated round-trip charges, so it sizes to 53 shares (₹429.30 + ₹64.30 charges = ₹493.60).
Ignoring charges would have given 61 shares and a loss over the limit.

### Copying a fund, on real data

Parag Parikh Flexi Cap Fund, portfolio as on 31 October 2026 (the fund house's own file): 75.25 % Indian equity, 10.07 % foreign stocks, 5.90 % REITs, 3.79 % debt, 3.26 % cash, 1.34 % arbitrage.
Only the 33 NSE stocks can be copied; the top 10 are 50.49 % of the fund.
Since September it bought Netflix, sold out of Meta and trimmed Microsoft, none of which you can copy on NSE.

## The paper bots in the cloud

Two of the skills are bots that trade paper accounts by themselves: trader-auto (NSE) and trader-global (gold and Bitcoin).
They run on GitHub Actions, so a laptop does not need to be on:

| Workflow | When (IST) | What |
| --- | --- | --- |
| `nse-session.yml` | Mon to Fri, 08:10 to 12:05 and 12:07 to the close | the NSE paper session, market-mood reads, state saved every 5 minutes |
| `nse-nightly.yml` | Mon to Fri, 16:15 | archive, strategy lab, report email, Claude's evening review |
| `global-step.yml` | every 15 minutes | the gold and Bitcoin paper step |
| `global-daily.yml` | daily, 07:15 | the gold and Bitcoin lab and report email |

Each bot's state lives on its own branch (`state-nse`, `state-global`), never on the code branch.
To run them in a fork, add three repository secrets: `MAIL_TO` and `MAIL_APP_PASSWORD` (a Gmail app password; the cloud mailer only ever writes to that one address and never prints it) and `CLAUDE_CODE_OAUTH_TOKEN` (from `claude setup-token`, for the mood reads and the review).
Then create the two state branches from a seeded `trader/` folder.
`ci/laptop-sync.sh pull` keeps a laptop's `trader/` in step with the cloud for the live view.

Both bots trade paper only: there is no broker or exchange order code anywhere in this repository.

## The NSE MCP servers

The Python tools cannot call MCP servers, but Claude can, and the skills tell Claude when to:

- **cm-market** (live, 09:15 to 15:30 IST): `cm_get_stock_quote` for the live price before an entry, a risk check or a paper fill; `cm_get_live_gainers`, `cm_get_live_losers` and `cm_get_market_wrap` for market context; `cm_get_index_quote` for NIFTY 50 and INDIA VIX.
- **nse-bhavcopy** (official daily data): `get_corporate_actions` before trusting a breakout, a gap or a replay window (a 1:1 bonus looks like a 50 % fall in unadjusted data), `get_bulk_quote` for portfolio prices, `get_top_by_volume`, `get_52_week_high_low`, `get_index_valuation`.

Scripts take those values through flags such as `--price SYMBOL=LTP`.

## The tools

```bash
python3 trader-scanner/scan.py universe                          # Nifty 500 -> trader/universe.txt
python3 trader-scanner/scan.py orb --at 10:15                    # opening-range breakouts so far
python3 trader-news/news.py --tickers SBIN TCS --hours 24        # NSE announcements and today's move
python3 trader-entry/entry.py check SBIN --setup orb             # waiting / triggered / expired
python3 trader-exit/exit.py plan --stop or-mid --target 1R --write
python3 trader-timemachine/timemachine.py run --until 15:10 --write
python3 trader-budget/size.py --write                            # -> trader/orders.json
python3 trader-risk/check.py                                     # PASS / BLOCK per order
python3 trader-broker/ticket.py show                             # the paper tickets
python3 trader-alerts/alerts.py clock                            # NSE open or closed, next open
python3 trader-analyst/facts.py TCS                              # quarters, growth, EPS in ₹ crore
python3 trader-insider/insider.py deals --side BUY               # today's bulk and block deals
python3 trader-copycat/mfport.py copy FILE.xlsx --top 10         # -> trader/targets.json
python3 trader-screener/screen.py trader/metrics.json --rules trader/rules.json
python3 trader-rebalance/rebalance.py --band 5
python3 trader-tax/lots.py harvest                               # losses and LTCG headroom this FY
```

```bash
python3 -m unittest discover -s tests -v
```

The tests run offline on real data saved on 28 November 2026: 60 days of 5-minute bars for RELIANCE, TCS, INFY, HDFCBANK and SBIN, a year of daily bars, NSE's index lists, symbol list, RSS feeds and bulk and block deal files, Yahoo fundamentals, and two months of a real mutual fund portfolio.

## Market rules built in

- NSE regular session 09:15 to 15:30 IST, Monday to Friday.
- The 15 trading holidays of 2026 from NSE circular NSE/FAOP/71777 (12 December 2025). NSE has not published 2027 yet: add those days to `trader/config.json` under `"holidays"` when it does, and the scripts warn until you do.
- Muhurat trading is not supported.
- Yahoo's last 15 minutes of an NSE session are not real bars, so replays end at 15:15.
- Tick sizes from NSE's April 2025 slabs (₹0.01 below ₹250 up to ₹5 above ₹20,000). NSE resets them monthly, so `trader/config.json` `"tick_size"` overrides a symbol.
- Estimated intraday (MIS) charges: brokerage up to ₹20 an order, STT 0.025 % on the sell, exchange 0.00297 %, SEBI fee, stamp duty 0.003 % on the buy, GST 18 %. Delivery (CNC) charges: STT 0.1 % each side, stamp duty 0.015 % on the buy, a DP charge on each sell. Check them against your broker's charge sheet and change them in `trader/config.json`.

## Fine print

**Not financial advice.**
This is software that reads public data and does arithmetic.
It does not know your situation and it cannot see the future.
SEBI's study of FY2023 found that about 7 in 10 individual intraday equity traders lost money.
Consult a SEBI-registered investment adviser before you trade.

**Paper trading only.**
No skill sends an order to a broker or an exchange.
A paper order is recorded only after `/trader-risk` passes that exact order and you type yes for it in the chat.
If you ever go live, that is your own decision: wire a broker MCP yourself, set its order tools to "Needs approval", and keep your keys out of the chat.

**Long only.**
No short selling, F&O, options, margin, leverage or crypto unless you turn them on.

**The Time Machine is a simulation, not a prediction.**
It is built from the stock's own last 60 days of 5-minute bars.
Results, a circuit limit, a ban or a headline can do things those 60 days never did.

**A stop is a plan, not a guarantee.**
In a fast market, at a circuit limit or across a gap, a stop can fill well past its price.

**The data is free and unofficial.**
Yahoo Finance's chart and fundamentals endpoints are not official APIs and can lag, change or rate-limit you.
NSE's archives are public but can be slow.
Fund portfolios are as of the month end and published days later.
Check anything that matters against your broker before you act on it.

**Bulk, block and insider deals are public disclosures, not tips.**

**Taxes.**
`/trader-tax` does the arithmetic on lots and the Indian capital-gains rules in force from 23 July 2024.
It is not tax advice; ask a chartered accountant.

## Files

```
trader-scanner/     SKILL.md, scan.py
trader-news/        SKILL.md, news.py
trader-entry/       SKILL.md, entry.py
trader-exit/        SKILL.md, exit.py
trader-timemachine/ SKILL.md, timemachine.py
trader-risk/        SKILL.md, check.py
trader-budget/      SKILL.md, size.py, config.example.json, targets.example.json
trader-broker/      SKILL.md, ticket.py
trader-alerts/      SKILL.md, alerts.py, alerts.example.json
trader-analyst/     SKILL.md, facts.py, metrics.example.json
trader-insider/     SKILL.md, insider.py
trader-copycat/     SKILL.md, mfport.py, targets.example.json
trader-screener/    SKILL.md, screen.py, rules.example.json
trader-rebalance/   SKILL.md, rebalance.py
trader-tax/         SKILL.md, lots.py, portfolio.example.json
trader-auto/        SKILL.md, auto.py, engine.py, review-prompt.md
trader-global/      SKILL.md, gbot.py, gengine.py
tests/              unittest suite + offline fixtures
```

MIT. Original US packs by [Jake Schincariol](https://opusjake.ai).
