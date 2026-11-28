---
name: trader-insider
description: >-
  The Smart Money Tracker for NSE stocks. Reads the public "who bought and who
  sold" disclosures NSE publishes: today's bulk deals and block deals (with a
  local history that grows with every run), SAST Regulation 29 acquisition
  disclosures, and SEBI PIT insider-trading disclosures read from their XBRL
  files (promoters, directors, designated employees). Alerts once per new item,
  filters by symbol, client or insider name, BUY or SELL, minimum value in
  rupees and insider category, flags stocks you hold or watch, and says plainly
  when a feed is stale. Use when the user says "bulk deals today", "block deals",
  "who bought IGIL today", "what are the big investors buying", "what is
  Radhakishan Damani buying", "Jhunjhunwala portfolio buys", "promoter buying",
  "insider trading disclosures", "SAST disclosures", "did any fund buy my stock",
  or "alert me on new bulk deals".
argument-hint: "[deals|sast|pit|new|history] [--symbol X] [--client NAME]"
---

# trader-insider

Big buyers in Indian stocks leave public footprints.
NSE publishes every bulk deal and block deal after each session, every SAST Regulation 29 disclosure when an investor crosses 5% or moves 2% from there, and every SEBI PIT disclosure when a promoter, director or designated employee trades.
This skill reads those files, notices what is new since the last check, and writes each item up in one clean line.

It is fast. It is not early.
Every item here is a public disclosure of a trade that has already happened: the deal files come out after the session, SAST and PIT disclosures up to a few trading days later.
There are no tips and no inside information here, only public filings, read quickly.
Say that every time.

Tool in this folder (standard library Python, no keys, no login):

```bash
python3 "${CLAUDE_SKILL_DIR}/insider.py" --help
```

## What it reads and writes

| Source | What it is | File |
| --- | --- | --- |
| Bulk deals | a client's trades in one stock in one session add up to more than 0.5% of the company's listed shares | `https://nsearchives.nseindia.com/content/equities/bulk.csv` |
| Block deals | single trades of at least ₹25 crore in NSE's separate block-deal windows (SEBI's 2023 framework) | `.../content/equities/block.csv` |
| SAST Reg 29 | an acquirer (with persons acting in concert) reaching 5%, or a 5%+ holder changing by 2% or more | `https://nsearchives.nseindia.com/content/RSS/Sast_Regulation29.xml` |
| SEBI PIT | trades by promoters, promoter group, directors and designated persons (Regulation 7) | `.../content/RSS/Insider_Trading.xml` and each item's XBRL file |

- Company names in the SAST and PIT feeds are mapped to NSE symbols with NSE's `EQUITY_L.csv` (SME-platform companies are not in it, so they show "no NSE symbol found").
- Writes `trader/state/insider.json` (what `new` has already shown, so each item alerts once), `trader/state/deals-history.json` (every bulk and block deal seen by any run) and caches XBRL files in `trader/state/insider-xbrl/`.
- Reads `trader/portfolio.json` (what you hold), `trader/watchlist.json` (the scanner's hits) and `trader/plan.json` (the planned trade) to flag items in your stocks, plus `--watch SYMBOL ...`.

## The rules

- **Quote the disclosure.** Every row comes from NSE's own file, with the link.
  Third-party "superstar portfolio" sites are fine for browsing but lag and guess; the NSE file wins.
- **Bulk and block deals are one session.** NSE replaces `bulk.csv` and `block.csv` every trading day, so the tool records each snapshot in the history file.
  Run it after every session (or with `/loop`) to build a real record; `history` only knows the sessions it has seen.
- **A block deal counted once.** A large block deal also shows up in `bulk.csv`; the tool keeps the block row, marks it "also in bulk.csv" and drops the copy, so totals are not doubled.
- **Value is quantity x price.** For deals it is the shares times the traded (or weighted average) price.
  For PIT it is the value the insider disclosed, and the price shown with "~" is that value divided by the shares.
- **SAST items have no side or size in the feed.** The quantity and holding sit in the linked ZIP (a PDF); open it before saying how much.
  `--side` and `--min-value` cannot judge them, and the tool says how many it left out.
- **Not every insider row is a trade.** ESOP allotments, pledges ("PLEDGE"), pledge revocations, gifts and off-market transfers between promoter entities are disclosed too.
  Use `--mode market` to keep market purchases and sales only.
- **Stale is stale.** If a feed's newest item is old, the tool prints `STALE:` with the date.
  NSE's Insider_Trading RSS stopped updating on 2026-05-02 (still stale on 2026-11-28).
  When it is stale, say so, and point the user to `https://www.nseindia.com/companies-listing/corporate-filings-insider-trading` in their own browser for current disclosures; the tool does not scrape that page.
- **A market maker is not an investor.** Names like QE Securities, AlphaGrep, Microcurves, Junomoneta and NK Securities trade both sides of the same stock all day; their bulk deals are liquidity, not conviction.
  Point out matching buy and sell rows.

## Step 1: today's deals

```bash
python3 "${CLAUDE_SKILL_DIR}/insider.py" deals
python3 "${CLAUDE_SKILL_DIR}/insider.py" deals --side BUY --min-value 100000000     # buys of ₹10 crore+
python3 "${CLAUDE_SKILL_DIR}/insider.py" deals --symbol IGIL
python3 "${CLAUDE_SKILL_DIR}/insider.py" deals --client "radhakishan damani" --client jhunjhunwala
```

`--client` (or `--name`) matches every word, in any order, as the start of a word in the client name; repeat it for "any of these".
Names are spelt as the client is registered, so search the distinctive part.
The late Rakesh Jhunjhunwala's holdings now trade as Rekha Jhunjhunwala, his estate or Rare Enterprises: search `jhunjhunwala` and `rare enterprises`.
On a weekend or holiday the files still hold the last session; the NOTE line says which session it is.

## Step 2: SAST and insider disclosures

```bash
python3 "${CLAUDE_SKILL_DIR}/insider.py" sast --symbol MEESHO
python3 "${CLAUDE_SKILL_DIR}/insider.py" pit --category promoter --side BUY --mode market
```

`pit` reads up to 25 XBRL files per run (`--max-read`), one row per transaction: person, category, BUY, SELL or PLEDGE, shares, value, mode, holding before and after, and the date the insider told the company.
`--no-read` lists the feed items only.

## Step 3: watch for new items

```bash
python3 "${CLAUDE_SKILL_DIR}/insider.py" new
python3 "${CLAUDE_SKILL_DIR}/insider.py" new --sources bulk,block --min-value 250000000
```

Shows only items not seen at the last check (the first run shows the last 7 days), records them, and adds the deals to the history.
Exit code 1 means nothing new.
Bulk and block files appear after the close (usually in the evening, IST), so one check after 18:00 IST on trading days is plenty: run it with `/loop` or a scheduled task.

## Step 4: the record

```bash
python3 "${CLAUDE_SKILL_DIR}/insider.py" history --client "old bridge" --since 2026-11-01
```

Every filter works here too, plus `--since`.
The header says how many sessions are on record.

## Example: a real alert

`deals --symbol IGIL` on 2026-11-28 (the files hold Friday 2026-11-27):

```
BLOCK   2026-11-27  OLD BRIDGE MUTUAL FUND buy 24,00,000 shares of IGIL Intl Gemological Inst Ltd at ₹417.00 = ₹100.1 crore (also in bulk.csv)
BLOCK   2026-11-27  BCP ASIA II TOPCO PTE. LTD. sell 33,58,016 shares of IGIL Intl Gemological Inst Ltd at ₹417.00 = ₹140.0 crore (also in bulk.csv)
Total: bought ₹280.1 crore, sold ₹280.1 crore.
```

Seven buyers (Old Bridge, Stallion, Citigroup, Morgan Stanley, Susquehanna, Ashoka India and WhiteOak) took exactly what BCP Asia sold, at one price: a pre-arranged block sale by a large holder, not a buying spree in the market.
Then: "This is a public disclosure of yesterday's block deal. It says who took BCP Asia's shares at ₹417, not what the stock will do next."

From the PIT feed (stale, April 2026): Bajaj Holdings & Investment (promoter) bought 20,90,050 Bajaj Finserv shares for ₹370.0 crore on 2026-04-27 while Bajaj Auto Holdings (promoter group) sold the same number: a transfer inside the promoter group, not fresh promoter buying.

## When the user wants to act on it

A disclosure is a reason to look at a chart, not a setup.
`/trader-scanner` and `/trader-entry` decide if there is a trade today; then cash equity shares only, sized by `/trader-budget`, checked by `/trader-risk`, and paper-traded by `/trader-broker` only after the user's explicit yes.
Before trusting a big move in a stock with a deal, check the nse-bhavcopy MCP's `get_corporate_actions(symbol, fromDate, toDate)` (a bonus or split ex-date looks like a crash) and the cm-market MCP's `cm_get_stock_quote(symbol)` for the live price.

## When NSE does not answer

The archives sometimes stall or refuse automated requests.
The tool waits about 20 seconds, tries once more, and then prints "NSE archives did not answer" and the URL.
The user can save the file from that URL in their browser into a folder and run the same command with `--offline FOLDER`.

## What it never does

- Never says or implies that anyone in these files has inside information, or that copying a big investor beats the market.
  No return claims.
- Never presents a stale feed as current, or a SAST disclosure as a size it does not state.
- Never calls `www.nseindia.com/api`, logs in, or pretends to be a browser.
- Never places an order.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
