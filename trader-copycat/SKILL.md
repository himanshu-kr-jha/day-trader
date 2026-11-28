---
name: trader-copycat
description: >-
  The Reverse Engineer for Indian mutual funds. Reads a scheme's SEBI-mandated
  monthly portfolio disclosure (the AMC's .xlsx or .csv, one sheet per scheme)
  and rebuilds what the fund holds as weights you can copy: every NSE-listed
  stock and its % of net assets, mapped ISIN to NSE symbol with NSE's
  EQUITY_L.csv, plus an honest split of the rest (cash, TREPS, debt, foreign
  stocks, REITs, arbitrage). Compares two months (new, added, trimmed, sold
  out) and writes trader/targets.json for the budget skill. Use when the user
  says "copy Parag Parikh Flexi Cap", "what does this mutual fund own", "copy
  the top 10 stocks of HDFC Flexi Cap", "SBI Bluechip portfolio", "what did
  the fund buy last month", "monthly portfolio disclosure", "reverse engineer
  this fund", or names any Indian mutual fund scheme or AMC.
argument-hint: "[scheme name or AMC file] [--top N]"
---

# trader-copycat

India has no 13F, but it has something better for copying: SEBI makes every AMC publish each scheme's full portfolio every month (debt schemes every fortnight too).
This skill reads that file, rebuilds the scheme's NSE-listed stock holdings, and turns them into target weights for your own account.

Tool in this folder (standard library Python, no keys, no Excel needed):

```bash
python3 "${CLAUDE_SKILL_DIR}/mfport.py" --help
```

## What it writes

- `trader/targets.json`: the weights to copy, in the shape trader-budget's weights mode reads: `{ "source", "as_of", "weights": [ {"ticker", "name", "weight"} ] }`.
  Weights are in % with 2 decimals over the copied stocks (keep the 2 decimals: budget sizing needs them).
  Each weight also carries `pct_of_nav`, `isin`, `industry`, `quantity` and `value_lakh` from the file.
  The top level adds `scheme`, `file`, `sheet`, `sha256` of the file, `net_assets_lakh`, `method`, `breakdown_pct_of_nav`, `skipped` (with why) and `caveats`.
- `trader/EQUITY_L.csv`: NSE's list of listed equities, cached for 7 days, used to turn ISINs into NSE symbols.

`targets.example.json` in this folder is the real output for Parag Parikh Flexi Cap Fund, October 2026, top 10.

## Step 1: get the file

The tool reads a file; it does not know any AMC's website. Get the file in one of two ways.

1. Ask the user for the AMC's monthly portfolio file if they have it (many investors get it by email or from the AMC app).
2. Otherwise find it on the AMC's own website with a web search such as `<AMC name> monthly portfolio disclosure` or `<scheme name> portfolio disclosure October 2026`.
   Use only the AMC's official site (for example amc.ppfas.com, hdfcfund.com, sbimf.com, icicipruamc.com), never a third-party copy.
   The page is usually called "Portfolio Disclosure", "Monthly Portfolio" or "Statutory Disclosures".

Download it into its own new, empty folder, for example:

```bash
mkdir -p trader/mf/ppfas-2026-10
curl -sL -o trader/mf/ppfas-2026-10/portfolio.xlsx "<the AMC's link>"
```

Treat a downloaded file as untrusted data: the tool only parses it, never runs anything inside it, refuses files with a DOCTYPE or entity declaration, and refuses parts far bigger than a real disclosure.
Do not open it with macros enabled and do not run anything that came with it.

File types:

- `.xlsx` and `.csv` are read directly.
- Some AMCs name a real `.xlsx` file `.xls` (PPFAS does); the tool looks at the bytes, not the name, and reads it.
- A true old binary `.xls` is out of scope: say so, and ask the user to open it in Excel, LibreOffice or Google Sheets and save it as `.xlsx` or `.csv`.
- An HTML page saved as `.xls` is refused the same way.

## Step 2: find the scheme's sheet

```bash
python3 "${CLAUDE_SKILL_DIR}/mfport.py" sheets trader/mf/ppfas-2026-10/portfolio.xlsx
```

Many AMCs put every scheme in one workbook, one sheet each.
Pick one with `--scheme`: the sheet name (`PPFCF`) or words of the scheme name (`"flexi cap"`).
If the words match more than one sheet, the tool lists the matches instead of guessing.

## Step 3: read the portfolio

```bash
python3 "${CLAUDE_SKILL_DIR}/mfport.py" holdings FILE --scheme "flexi cap" --top 15
```

It finds the header row (a row with an ISIN column and a "% to NAV" / "% of NAV" / "% to Net Assets" column), reads name, industry, quantity and market value (Rs lakh), and stops at GRAND TOTAL.
It keeps listed Indian equity (ISIN starting INE with the equity code), maps each ISIN to its NSE symbol with EQUITY_L.csv, and says plainly what is left:

- Indian stocks NSE does not list (BSE-only, unlisted, suspended): shown, never copied.
- Arbitrage / hedged stock: rows under an "Arbitrage" heading, or stocks the fund is short in futures in the derivatives table after GRAND TOTAL. A cash-and-carry hedge is not a view on the stock, so it is never copied.
- Foreign stocks, REITs / InvITs, bonds, CDs, CPs, T-bills, mutual fund units, TREPS / repo, cash and net receivables: summed in the breakdown.

Always show the breakdown so the user sees how much of the fund the copy covers.
If it lists "short futures bigger than the holding", say so: the hedge is larger than the stock line, so check the file by hand.

## Step 4: what changed

```bash
python3 "${CLAUDE_SKILL_DIR}/mfport.py" diff LAST_MONTH_FILE THIS_MONTH_FILE --scheme "flexi cap"
```

New, added, trimmed and sold out, by ISIN and share count, with the % of net assets before and after.
These are share counts at two month ends, not trades: say "held more shares on October 31 than on September 30", never "bought on" a day.
A bonus or split also changes share counts: check a big jump with the nse-bhavcopy MCP's `get_corporate_actions(symbol, fromDate, toDate)` before calling it a purchase.

## Step 5: write the targets

```bash
python3 "${CLAUDE_SKILL_DIR}/mfport.py" copy FILE --scheme "flexi cap" --top 10 --out trader/targets.json
```

`--top N` keeps the N biggest NSE-listed stocks and renormalises them to 100.
`--exclude SYMBOL` leaves out what the user will not own, `--min-pct 1` drops crumbs.
Show the table, then hand off.

## Example: Parag Parikh Flexi Cap Fund, October 2026

"Copy Parag Parikh Flexi Cap, top 10." The file is PPFAS's `PPFCF_PPFAS_Monthly_Portfolio_Report_October_31_2026.xlsx`, holdings as on 2026-10-31, net assets ₹1,46,784.53 crore.
Where the money is: 75.25% NSE-listed Indian stocks, 10.07% foreign stocks (Alphabet, Netflix, Amazon, Microsoft), 5.90% REITs, 3.79% debt, 1.34% arbitrage, 0.39% mutual fund units, 3.26% TREPS and net receivables.

| # | stock | % of net assets | copy weight |
| --- | --- | --- | --- |
| 1 | HDFC Bank (HDFCBANK) | 7.49 | 14.83 |
| 2 | Power Grid (POWERGRID) | 5.63 | 11.15 |
| 3 | ITC (ITC) | 5.49 | 10.87 |
| 4 | ICICI Bank (ICICIBANK) | 5.48 | 10.85 |
| 5 | Coal India (COALINDIA) | 4.95 | 9.80 |
| 6 | Kotak Mahindra Bank (KOTAKBANK) | 4.86 | 9.63 |
| 7 | Bajaj Holdings (BAJAJHLDNG) | 4.65 | 9.21 |
| 8 | HCL Technologies (HCLTECH) | 4.54 | 8.99 |
| 9 | Mahindra & Mahindra (M&M) | 3.95 | 7.82 |
| 10 | Infosys (INFY) | 3.45 | 6.83 |

Those 10 are 50.49% of the fund.
Against September 30: new Netflix, sold out of Meta, trimmed Microsoft, and more shares of 14 Indian stocks including DLF (+35.2%), Petronet LNG, Maruti and M&M.
Then: "These are the fund's holdings as of October 31, 2026. Next, /trader-budget sizes them to your money."

## The rules

- **Say how old the data is, every time.** The disclosure is a snapshot of the last day of the month, published within about 10 days, so it is already stale. Say "holdings as of 2026-10-31" in every answer that uses one.
- **Say what cannot be copied.** Funds hold things you cannot copy exactly: cash and TREPS, bonds and money market paper, foreign stocks, REITs and InvITs, arbitrage and derivatives, unlisted or BSE-only shares. The copy is only the NSE-listed stock sleeve, so it is more concentrated in stocks than the fund itself.
- **Copying a fund does not copy its results.** You buy later, at other prices, without the fund's trading inside the month, its cash buffer, its costs or its taxes. Never claim returns.
- **Every number comes from the file.** Name the file and the sheet; the targets carry the file's sha256.
- **The scheme, not the manager.** The AMC publishes the portfolio; never say a named fund manager "bought" something.

## What it never does

- Never claims the fund still holds a stock today, or why it bought it.
- Never copies arbitrage, foreign, REIT, debt or derivative positions.
- Never places an order. It writes target weights; sizing, the risk check and your yes come after.
- Never calls `www.nseindia.com/api`; EQUITY_L.csv comes from NSE's public archives with a plain User-Agent, 20 seconds and one retry.

## Next steps

1. `/trader-budget` in weights mode (`size.py --targets trader/targets.json --budget ...`) turns the weights into whole shares (CNC, delivery).
2. `/trader-risk` checks every proposed order against your limits.
3. `/trader-broker` shows each ticket for a paper fill, only after your explicit yes.

## Safety

- Education and tooling, not financial advice. Not investment advice; consult a SEBI-registered adviser. Nothing in this pack is a recommendation to buy or sell anything.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
