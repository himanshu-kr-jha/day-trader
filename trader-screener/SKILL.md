---
name: trader-screener
description: >-
  The Stock Screener for NSE companies. Checks a list of Indian stocks
  against the user's own rules (revenue growth, operating and net margins,
  EPS, P/E, earnings yield, TTM revenue in rupees crore, industry, anything
  in the metrics file), says exactly which rule each company passes or fails
  and by how much, and ranks the ones that pass into a shortlist. Reads the
  metrics /trader-analyst writes from Yahoo's .NS fundamentals, or any CSV,
  and can join each stock's industry from NSE's Nifty 500 list. Use when the
  user says "screen Nifty 500 stocks", "find me Indian companies that",
  "filter my watchlist", "which of these pass my rules", "shortlist
  candidates", "rank these NSE stocks", "IT stocks under 25 P/E", "companies
  with operating margin above 15%", or "leave out banks and NBFCs".
argument-hint: "[metrics file] [--rules rules.json] [--industries nifty500]"
---

# trader-screener

A screen turns "I want profitable companies that are still growing and not too expensive" into rules a computer can check, and shows its work.
Every pass and every fail comes with the number and the threshold.
Symbols are plain NSE symbols (`RELIANCE`, `M&M`, `BAJAJ-AUTO`), money is in rupees, and big amounts are in crore (1 crore = 1,00,00,000 rupees).

Tool in this folder (standard library Python; the only network call is the optional NSE list):

```bash
python3 "${CLAUDE_SKILL_DIR}/screen.py" --help
```

## What it reads and writes

- Metrics: `trader/metrics.json` from `/trader-analyst` (`facts.py --metrics`), or any JSON list or CSV with a `symbol` (or `ticker`) column.
  CSV numbers may carry `₹`, `Rs.`, `%`, `cr` and Indian digit grouping (`₹11,99,033 cr`).
- Rupee amounts: the analyst writes TTM revenue and net income in plain rupees; the screener adds each one in crore as `revenue_ttm_cr`, `net_income_ttm_cr`, so a rule reads `revenue_ttm_cr >= 10000`.
- Field names are matched loosely (`OPM` = `operating_margin`, `Revenue YoY` = `revenue_growth_yoy`, `sector` = `industry`, `Profit TTM (crore)` = `profit_ttm_cr`).
- Industries (optional): `--industries nifty500` (or `nifty50`) fetches NSE's index constituents list from nsearchives.nseindia.com and adds each stock's `industry` (also as `sector`) and a missing company name.
  `--industries FILE` reads a saved copy of that CSV instead.
  If NSE's archives do not answer within about 20 seconds (one retry), it says "NSE archives did not answer" and stops; run it again later or use a saved file.
- Prices (optional): `trader/prices.json` (`{"prices": {"RELIANCE": 1382.6}}`, any source; `/trader-alerts` writes it).
  With prices it adds `price`, `pe` (price / trailing EPS, only when EPS is positive) and `earnings_yield`.
- Rules: a JSON file, `rules.example.json` in this folder to start from.
- Writes `trader/shortlist.json` with `--out`: who passed (`symbol`, name, industry, results date, score and why) and who failed and why.

## The rules file

```json
{"name": "Profitable, growing, not priced for perfection (NSE, non-financials)",
 "rules": [{"metric": "industry", "op": "not in", "value": ["Financial Services"]},
           {"metric": "revenue_growth_yoy", "op": ">", "value": 10, "missing": "skip"},
           {"metric": "operating_margin", "op": ">", "value": 15},
           {"metric": "net_margin", "op": ">=", "value": 8},
           {"metric": "revenue_ttm_cr", "op": ">=", "value": 10000},
           {"metric": "eps_ttm", "op": ">", "value": 0},
           {"metric": "pe", "op": "<", "value": 40}],
 "rank":  [{"metric": "operating_margin", "order": "desc", "weight": 2},
           {"metric": "pe", "order": "asc", "weight": 1},
           {"metric": "revenue_growth_yoy", "order": "desc", "weight": 1}],
 "missing": "fail"}
```

Ops: `>`, `>=`, `<`, `<=`, `==`, `!=`, `between` ([low, high]), `in` and `not in` (a list, for symbols or industries to keep or leave out).
`"missing": "fail"` fails a company that lacks a metric a rule needs; `"skip"` ignores that rule for it and says so.
A single rule can carry its own `"missing": "skip"`.
The example does that for YoY growth because Yahoo's quarterly series often skips a quarter, so many companies have no year-ago comparison.
Banks and NBFCs have no operating margin or gross profit in Yahoo's data, so a margin rule fails them; the example leaves "Financial Services" out on purpose.
Ranking scores each passing company 0 to 1 per rank metric and takes the weighted average.

## Steps

1. Turn the user's words into rules. Ask when a threshold is vague ("cheap" means what P/E?). Write them to `trader/rules.json`.
2. Get metrics for the candidates: run `/trader-analyst` on them (`facts.py RELIANCE TCS ITC M&M SUNPHARMA --metrics trader/metrics.json`), or use the user's own CSV.
   Get prices into `trader/prices.json` if P/E matters (`/trader-alerts`: `alerts.py quote RELIANCE TCS --write`).
3. Run the screen:

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/screen.py" trader/metrics.json --rules trader/rules.json \
     --prices trader/prices.json --industries nifty500 --out trader/shortlist.json
   ```

   Exit code 1 means nothing passed: say so and show the closest misses.
4. Optional context Claude can add from the user's NSE MCP servers (the script does not call them):
   - the nse-bhavcopy MCP's `get_price_performance` for each name on the shortlist (1 week to 1 year returns), and `get_52_week_high_low` (how far it sits from its 52-week high and low);
   - the nse-bhavcopy MCP's `get_volatility`, so the user sees how much a shortlisted stock swings before sizing it;
   - the nse-bhavcopy MCP's `get_index_valuation` for NIFTY 50 (its P/E, P/B and dividend yield), so a "P/E under 40" rule is read against what the whole market trades at today.
5. Report the shortlist with the reasons, the misses with the numbers that failed, and the dates the numbers are from (the results quarter per company, the price date).
   Suggest `/trader-analyst` on the top names before anything else.

## Example: eight Nifty names

Metrics from Yahoo's `.NS` fundamentals for RELIANCE, TCS, SBIN, HDFCBANK, M&M, ITC, BHARTIARTL and SUNPHARMA (results to the quarter ending 2026-09-30), prices at the 2026-11-27 NSE close, industries from the Nifty 500 list, and `rules.example.json`:

```
Profitable, growing, not priced for perfection (NSE, non-financials): 2 of 8 companies pass.
 1. PASS ITC        ITC Ltd.  score 0.67  (results to 2026-09-30)
        ok    operating_margin 25.6 > 15
        ok    pe 20.2 < 40
        skip  revenue_growth_yoy is missing
 2. PASS TCS        Tata Consultancy Services Limited  score 0.33  (results to 2026-09-30)
        ok    operating_margin 24 > 15
        ok    pe 18 < 40
    FAIL BHARTIARTL pe 40.7, needs < 40
    FAIL M&M        operating_margin 14.6, needs > 15
    FAIL SUNPHARMA  pe 41.6, needs < 40
    FAIL RELIANCE   operating_margin 12.5, needs > 15; net_margin 7.7, needs >= 8
    FAIL SBIN       industry Financial Services is in [Financial Services]; revenue_growth_yoy 4.6, needs > 10; ...
    FAIL HDFCBANK   ... revenue_ttm_cr is missing; eps_ttm is missing; pe is missing
```

Then the caveats a careful analyst adds: both passes skipped the growth rule because Yahoo has no figures for the quarter ending 2025-09-30, BHARTIARTL and SUNPHARMA miss on P/E by under two points, and Yahoo's HDFCBANK series stops at June 2025, so it cannot be judged at all.

## What it never does

- Never calls a passing company a buy. A screen is a filter on reported numbers, not a recommendation and not investment advice; for advice the user should consult a SEBI-registered investment adviser.
- Never fills in a missing number or guesses a metric: missing means missing.
- Never sends anything to `/trader-budget` or an order path by itself.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
