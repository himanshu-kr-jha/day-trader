---
name: trader-analyst
description: >-
  The Earnings Analyst for NSE stocks. Reads a company's reported quarterly
  results (Yahoo Finance fundamentals for SYMBOL.NS, in rupees) and sums up
  what changed: revenue, gross, operating and net margins, net income, diluted
  and basic EPS, quarter by quarter, QoQ and against the same quarter a year
  earlier, with the trailing twelve months, all in rupees crore. Knows the
  Indian results calendar (June, September, December, March quarters; SEBI
  LODR 45 days, 60 for Q4) and checks NSE's board meeting intimations for the
  next results date. Reads an earnings call transcript when you paste one. Use
  when the user says "how were Reliance's results", "analyse TCS Q2 results",
  "Q2 FY27 numbers", "what changed this quarter", "is revenue growing", "compare
  margins", "when are Infosys results", "board meeting for results", "sum up the
  concall", or before trading a stock around its results.
argument-hint: "[NSE symbols]"
---

# trader-analyst

Quarterly results move NSE stocks more than anything else on the calendar, and the press release is written to put the best number first.
This skill lines up the numbers the company reported, quarter by quarter, and says plainly what changed.
For a day trader it answers two questions before a trade: what did the last results say, and does the next results date fall inside this trade?

Tool in this folder (standard library Python, no keys, no sign-up):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

## What it reads and writes

- Reads Yahoo Finance's fundamentals timeseries for `<SYMBOL>.NS`: about five quarters of total revenue, gross profit, operating income, net income, diluted EPS and basic EPS, in INR, plus the same figures for the last three financial years.
- Reads the Yahoo chart meta for the company name, and with `--board` NSE's public Board_Meetings RSS (`https://nsearchives.nseindia.com/content/RSS/Board_Meetings.xml`).
- Writes `trader/metrics.json` with `--metrics`: one row per company (TTM revenue, net income and diluted EPS in plain rupees, the latest margins, QoQ and YoY growth, the latest financial year and its growth, the next results deadline, `stale`, `missing` fields and `derived_quarters`) for `/trader-screener`, your notes or a spreadsheet.
  `metrics.example.json` in this folder is a real run.
- Earnings calls: the tool does not fetch transcripts.
  If the user pastes one (or the company's investor relations page has it), read it and sum up what management said changed: guidance, margins, demand, capex, anything they declined to answer.

## The Indian results calendar

- Almost every listed Indian company runs an April to March financial year.
  The quarter ending June is Q1, September Q2, December Q3 and March Q4 of the FY named after the year it ends in: the quarter ending 2026-09-30 is Q2 FY27.
- SEBI LODR (Regulation 33) requires quarterly results within 45 days of the quarter end, and the annual (Q4) results within 60 days.
  So the quarter ending December 31 must report by about February 14, and the March quarter by about May 30.
- The company must tell the exchange about the board meeting that will approve the results in advance.
  `facts.py SYMBOL --board` lists that company's items in NSE's Board_Meetings RSS and marks those whose purpose mentions "Financial Results".
  The feed only holds the latest intimations, so an empty answer means "not announced in the feed right now", not "no meeting".
- When the feed says nothing, check the context the user's MCP servers give: the cm-market MCP's `cm_get_stock_quote` for the price on the day, and the nse-bhavcopy MCP's `get_corporate_actions(symbol, fromDate, toDate)` for dividends, splits and bonuses around the results.
  Say where a results date came from.

## The rules

- **Reported numbers first.** The table comes from the reported quarterly figures.
  Use the company's results filing or press release for context (segments, one-offs, guidance), and say which numbers came from where.
- **Compare like with like.** YoY is against the same quarter a year earlier, the cleanest comparison for a seasonal business.
  QoQ is shown too, but festive-season and monsoon effects make many Indian businesses seasonal.
- **Say what is derived.** Yahoo's quarterly series often skips a quarter (on 2026-11-28 it had no 2025-09-30 figures for RELIANCE, TCS or M&M), which would leave the latest quarter without a year-ago comparison.
  When the financial year and the other three quarters are there, the tool derives the missing revenue, operating income and net income as the year minus the three quarters, marks the row "derived" and says so; EPS is never derived.
  A derived figure that does not look like its sibling quarters is dropped (RELIANCE's annual gross profit is not the sum of its quarters), and a gap that cannot be derived stays blank with a NOTE.
  Treat YoY growth against a derived quarter as approximate, and check the company's results filing when it matters.
- **Say when the data lags.** If the next quarter's results deadline has passed and Yahoo still stops at the older quarter, the tool prints `STALE:` (HDFCBANK's quarters stopped at 2025-06-30, though its FY26 annual figures were there): read the results announcement on NSE before summarising, and lean on the financial-year lines.
- **Flag one-offs.** When net income is above operating income, other income or exceptional gains are inside it.
  The tool says so.
  Banks and NBFCs have no gross profit: blank, not zero.
- **Currency.** Amounts are in rupees crore (1 crore = 10,000,000).
  A few companies (Infosys, for one) are carried by Yahoo in USD; the tool then labels the table "USD millions" and never converts.

## Steps

1. Run it for the companies in question (or the symbols on `trader/watchlist.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE --board
   python3 "${CLAUDE_SKILL_DIR}/facts.py" RELIANCE TCS HDFCBANK SBIN --metrics trader/metrics.json
   ```

   `--quarters 3` shows fewer rows, `--json` everything machine-readable.
   Symbols are plain NSE symbols (`M&M`, `BAJAJ-AUTO`); quote `M&M` in the shell.
2. Open the latest results filing or investor presentation when the numbers need context, and read it.
3. Write the summary: one line on the quarter (revenue, net income, EPS, growth), one on margins, one on anything unusual (a one-off, a missing quarter, data that lags), the next results deadline and the board meeting date if the feed has it.
   Plain words, real numbers, no adjectives the numbers do not support.
4. If the next results fall inside the planned trade (a position held overnight, or results due before the open), say it before `/trader-exit` sets the stop: a stop does not protect against a gap, and the stock can open past it.

## Example: a real run

`facts.py RELIANCE --board` (run 2026-11-28): quarter ending 2026-09-30 (Q2 FY27), revenue ₹3,30,601 crore (+29.8% YoY, +6.8% QoQ), net income ₹25,548 crore (+40.6% YoY), diluted EPS ₹18.88.
The year-ago quarter is derived (Yahoo had no 2025-09-30 figures; FY26 minus the other three quarters gives revenue ₹2,54,623 crore and net income ₹18,165 crore), so the YoY numbers are approximate.
Gross margin 27.1%, operating margin 12.5% (+2.0 points on the quarter before), net margin 7.7%.
Last four quarters: revenue ₹11,99,033 crore, net income ₹82,110 crore, diluted EPS ₹60.68; FY26 revenue ₹10,57,219 crore (+9.6%), diluted EPS ₹59.69 (+16.0%).
The next results (quarter ending 2026-12-31, Q3 FY27) are due by 2027-02-14, and the Board_Meetings feed had no Reliance meeting yet.
So the summary ends: "The next results are about eleven weeks away. A day trade that closes by 15:10 IST is not exposed to them."

## What it never does

- Never says a stock is cheap, expensive, a buy or a sell.
  It reports what the company reported.
- Never invents a number the data does not have, or estimates a missing quarter.
- Never calls NSE's `www.nseindia.com/api` endpoints, and never pretends to be a browser.

## Safety

Education and tooling, not financial advice and not investment advice; consult a SEBI-registered investment adviser before you invest or trade.
This skill only reads published numbers.
Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after `/trader-risk` passed it.
