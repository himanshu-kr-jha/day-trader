---
name: trader-auto
description: >-
  The self-improving NSE paper-trading bot. Trades the champion strategy on paper by itself
  every session (a separate ₹ paper account in trader/auto/, Dhan charges, whole shares, one
  position at a time, flat by 15:10 IST), archives every session's 5-minute bars, and each
  night re-tests a grid of known intraday strategies (opening-range breakout variants, VWAP
  reclaim, gap-and-go) on a rolling window without lookahead. The best become challengers
  and are judged only on the days after they were picked; a switch is proposed in the
  evening report and happens only after the user's yes. Runs on GitHub Actions (or systemd
  user timers on the laptop), emails the report, reads the market's mood with Claude before
  the open and hourly, forward-tests a mood-filtered challenger, and has an evening Claude
  review. Use when the user says "start the bot", "market mood", "sentiment",
  "automate my trading", "run it on paper by itself", "how did the bot do today", "bot
  status", "show the league table", "should we switch strategy", "promote that strategy",
  "review today's trades", "install the timers", or "improve the strategy".
---

# trader-auto: the self-improving paper bot

The bot is plain Python: its rule decides every trade.
Claude's part is the market-mood read (which only the mood-filtered challengers use), the evening review, the explanations and any code changes the user approves.
Everything here is paper.
There is no broker or order code anywhere in this folder.

## What it reads and writes

- Reads `trader/config.json` (the user's limits and Dhan charges) and `trader/universe.txt` (the NSE list from trader-scanner).
- `trader/auto/bars/DATE.json.gz`: every session's 5-minute bars for the universe, a history that grows every night past Yahoo's 60-day limit.
- `trader/auto/registry.json`: the champion, the challengers with the date each one's forward test began, and the history of switches.
- `trader/auto/account.json`: the bot's own paper account (starts at ₹5,000; separate from `trader/portfolio.json`).
- `trader/auto/ledger/DATE.json`: what the bot did today, event by event.
- `trader/auto/reports/DATE.json` and `.md`: the evening report.
- `trader/auto/sentiment/DATE.jsonl`: the market-mood reads, one line each (time, score from -2 to +2, the fixed-formula score, Claude's score, stocks to avoid or favour, why).
- `trader/auto/logs/`: the bot's log, one file a day, and the review log (on the laptop only; in the cloud the logs are the Actions run logs).

## Where it runs

The bots run on GitHub Actions in the user's public repository (`.github/workflows/`), so the laptop can be off:

- `nse-session.yml`: the session in two halves (08:10 to 12:05 IST, then to the close), because a runner job lasts at most 6 hours, with the mood reads at 08:50, 09:25, 10:30, 11:30, 12:30, 13:30 and 14:30 IST, and the state saved every 5 minutes.
- `nse-nightly.yml`: 16:15 IST, the archive, the lab, the report email and Claude's evening review.
- The state lives on the `state-nse` branch (and the gold and Bitcoin bot's on `state-global`); `ci/state.sh` moves it in and out of a runner.
- The laptop keeps a copy in `trader/` through `ci/laptop-sync.sh pull` (a 5-minute systemd timer), so the live view and a local Claude session see the cloud's state.
  To change a state file by hand (for example a promotion or a new challenger), edit it locally, then `ci/laptop-sync.sh push trader/auto/registry.json`.
- Secrets in the repository: `MAIL_TO`, `MAIL_APP_PASSWORD` (the cloud `ci/mail-me`, which never prints the address because the logs are public) and `CLAUDE_CODE_OAUTH_TOKEN` (the mood reads and the review).
  Without the Claude token the mood falls back to the fixed formula; without the mail secrets the reports are still written to the state branch.
- GitHub may start a scheduled run late, and pauses schedules after 60 days without activity in a public repository; the nightly job re-enables them.

## The market mood

`auto.py mood` scores the market from -2 (strongly negative for buying today) to +2:

1. A fixed formula: the Nifty's move once it has traded today (before the open: the S&P 500 futures, the Nikkei and the Hang Seng), less a point each for India VIX up 6% or more, Brent up 2.5% or more, or the rupee down 0.4% or more.
2. Claude reads that, the last day's market headlines and the NSE filings of the focus list, and returns its score plus stocks to avoid or favour; its answer wins when it gives one.

The `morb` challengers are the champion's rule plus a filter: a breakout is skipped when the latest mood written before its bar closed is below the threshold, or names the stock to avoid.
There is no archive of past news, so the filter cannot be backtested: it is judged only forward, like every challenger, and replaces the champion only after the usual proof and the user's yes.

## Commands

```bash
python3 "${CLAUDE_SKILL_DIR}/auto.py" seed                      # first run: 60 days of bars from Yahoo
python3 "${CLAUDE_SKILL_DIR}/auto.py" status                    # account, champion, today's events
python3 "${CLAUDE_SKILL_DIR}/auto.py" run-day [--until HH:MM]   # trade today (the session workflow does this)
python3 "${CLAUDE_SKILL_DIR}/auto.py" mood [--no-claude]         # read the market's mood now
python3 "${CLAUDE_SKILL_DIR}/auto.py" add-challenger 'ID'        # forward-test a strategy from the next session
python3 "${CLAUDE_SKILL_DIR}/auto.py" review                     # Claude's evening review, headless
python3 "${CLAUDE_SKILL_DIR}/auto.py" nightly --mail            # archive, lab, report, email (16:15 timer)
python3 "${CLAUDE_SKILL_DIR}/auto.py" promote 'ID' --yes        # only after the user says yes
python3 "${CLAUDE_SKILL_DIR}/auto.py" install-timers --enable   # laptop instead of the cloud: systemd user timers
```

## How it improves without fooling itself

1. One engine (`engine.py`) runs both the live bot and every backtest, so a backtest is exactly what the bot would have done.
   A test proves the bot waking every 5 minutes ends the day with the same trades as the backtest.
2. Each morning the focus list (liquid, affordable, volatile) and the breadth pool are rebuilt from the 20 sessions before today only.
3. Each night every strategy in the grid is re-tested on the last 60 sessions, ranked only on the last third, and its average R is shrunk by its sample size.
4. The top three that are not the champion become challengers, and their forward test starts on the next session.
5. A challenger is proposed only when, over at least 20 forward trades and 15 forward sessions, it beat the champion's return on the same days by at least 1 point, with a worst drop of at most 6%.
6. The switch waits for the user's yes.
   Never run `promote ... --yes` unless the user said yes to that switch in this conversation.

The grid is small on purpose: trying thousands of variants finds a lucky one, not a better one.

## The evening review (what Claude does when asked, or at 16:45 by timer)

1. Read today's `trader/auto/reports/DATE.json` and `ledger/DATE.json`, and the last few reports.
2. Check each trade against the bars: was the entry, stop and exit what the rule says?
   A mismatch is a bug: say so and fix the code only with the user's approval.
3. Write `trader/auto/reviews/DATE.md`: what happened, why, the league table in two sentences, the challengers' forward records, and at most one idea to test.
   An idea means a new strategy family or a parameter range to add to the grid, written as a proposal, never applied to the live bot.
4. Use the cm-market MCP's `cm_get_market_wrap` for the day's context and nse-bhavcopy's `get_corporate_actions` for any traded stock with a gap.
5. In an interactive session, when the user asks to update the dashboard: read the artifact named in `trader/auto/dashboard-url.txt`, then republish `trader/auto/dashboard.html` to that URL.
   The unattended 16:45 review has no Artifact tool; the nightly email carries `dashboard.html` as an attachment instead.
6. Email the review with `~/.local/bin/mail-me trader/auto/reviews/DATE.md -s "Bot review DATE"`.

## Later markets

The engine only needs 5-minute bars, a session calendar and a charges block.
Gold can come first through NSE's gold ETFs (for example GOLDBEES) on the same calendar.
USD/INR currency futures, MCX gold and Bitcoin need their own sessions, lot sizes and charges (crypto trades around the clock and India taxes it at 30% plus 1% TDS), so each is a separate, tested step, never a flag.

## Rules

- Paper only. The bot has no way to reach a broker, and nothing in this skill may add one.
- The bot's trades need no yes per trade because they are paper trades the user switched on; a strategy switch always needs a yes.
- Report the strict, no-lookahead numbers. Never quote an in-sample result as what to expect.
- If the bot was not running (a late runner, a sleeping laptop), signals before it first saw the market are counted as missed, never back-filled as trades.
- Run the bots in one place only: the cloud or the laptop's trading timers, never both, or two copies will trade and overwrite each other's state.
- Keep each change small and tested: `python3 -m unittest discover -s tests` must pass before any change is installed.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this bot never sends an order to a broker or an exchange.
- The bot trades its own paper account automatically because the user switched it on; changing its strategy needs the user's explicit yes.
- Long only, NSE cash equities only, no margin or leverage.
- Going live is the user's own decision and is not part of this skill.
