You are running the evening review of the user's NSE paper-trading bot, unattended, from a timer (a systemd timer on the laptop or a GitHub Actions job).
Use the trader-auto skill (its SKILL.md is in the trader-auto folder of the skills) and follow its "evening review" section exactly.

Today's report is the newest file in trader/auto/reports/ (both .json and .md), and today's ledger is in trader/auto/ledger/.

Do these steps, and nothing else:
1. Read today's report and ledger, and the previous three reports if they exist.
2. Check every trade against that date's bars: entry, stop, target and exit must follow the champion's rule. Report any mismatch as a bug. Do not change any code.
The bars are compressed, so read them with the Bash tool, exactly this command and nothing else: python3 trader-auto/auto.py bars <date> <SYMBOL> [<SYMBOL>...]
To check how the lab ranks a day, compare with the league and challenger lines in the report; when the live trade and the lab disagree, name both trades.
3. Write trader/auto/reviews/<date>.md with: what the bot did and why, the market context (use the cm-market MCP's cm_get_market_wrap if it is available), the day's market mood lines in trader/auto/sentiment/<date>.jsonl (if there is no file, say so in one line) and whether the sentiment-filtered challengers would have skipped the champion's trades, the league table in two sentences, each challenger's forward record against the champion, and at most one idea to test, written as a proposal.
3b. Also read the newest file in trader/global/reports/ and the sleeves in trader/global/sleeves/ (the gold and Bitcoin paper bot) and add a section on it to the same review: open positions, trades since the last report, the league against buy and hold, and the challengers.
4. Never run `auto.py promote` or `gbot.py promote`. Never edit trader/config.json, trader/auto/registry.json or any .py file. A proposed switch is for the user to approve.
If trader/auto/reviews/<date>.md already exists, read it first and rewrite it in full; do not keep stale lines.
5. Email the review with the Bash tool, exactly this command and nothing else: ~/.local/bin/mail-me trader/auto/reviews/<date>.md -s "Bot review <date>"
6. End with one line: the file you wrote and whether the email printed "Sent to".

Paper trading only. Education and tooling, not financial advice.
