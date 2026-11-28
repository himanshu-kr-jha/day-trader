---
name: trader-tax
description: >-
  Tax Optimizer for NSE shares under Indian income tax. Tracks your delivery
  (CNC) lots in rupees, FIFO as demat does, splits every gain into STCG (held
  12 months or less, 20%) and LTCG (more than 12 months, 12.5% above the
  ₹1.25 lakh yearly exemption), applies the 23 July 2024 rate switch, the
  31 Jan 2018 grandfathering, the April to March financial year and the
  loss set-off rules, and keeps intraday (MIS) day trades apart as
  speculative business income. Shows losses by lot, how much LTCG exemption
  is left this FY, the estimated tax on a sale before you sell, and writes
  tax-loss and tax-gain harvest SELLs only as paper proposals. Not tax
  advice. Use when the user says "capital gains", "LTCG", "STCG", "tax loss
  harvesting", "how much tax if I sell", "cost of acquisition", "ITR",
  "Schedule CG / 112A", "intraday tax", "grandfathering", "set off my
  losses", or before selling anything.
argument-hint: "[symbol]"
---

# trader-tax

The Tax Optimizer does the arithmetic on the user's NSE lots so nobody sells blind.
It never decides what is right for the user's taxes.
**This is not tax advice**: a Chartered Accountant (CA) decides what applies to them.
Say that once, early, in every answer that uses this skill.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/lots.py" report --lots                   # every lot, STCG or LTCG, this FY so far
python3 "${CLAUDE_SKILL_DIR}/lots.py" sell RELIANCE 10 --price 1382.6  # what a sale realizes, and the tax change
python3 "${CLAUDE_SKILL_DIR}/lots.py" sell RELIANCE 10 --price 1382.6 --log     # it filled on paper: log it
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest                          # losses by lot, LTCG headroom, candidates
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest --write                  # SELL proposals to trader/orders.json
python3 "${CLAUDE_SKILL_DIR}/lots.py" fy                               # this FY: set-off, exemption, tax, intraday
python3 "${CLAUDE_SKILL_DIR}/lots.py" fy --fy 2025                     # FY 2025-26
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/portfolio.json` | positions with lots `{"id", "date", "shares", "price", "cost"}` in rupees, NSE symbols; shape: `portfolio.example.json` here |
| `trader/prices.json` | current prices (trader-alerts: `alerts.py quote --holdings --write`) |
| `trader/state/tax.json` | `{"realized": [...]}`: the sales it logs, plus any you add by hand |
| `trader/state/broker.json` | trader-broker's paper ledger: intraday (MIS) round trips, unlogged delivery sells |
| `trader/config.json` | optional `"tax"` block and the `"charges_cnc"` table (shared with the pack) |
| `trader/orders.json` | `harvest --write` replaces it with plain SELL proposals |

Lots come from the paper fills trader-broker records, or from the user's broker tradebook (Zerodha Console, Groww, Upstox and others export one).
If a position has shares but no lots, ask for the buy dates and prices.
Never invent a cost of acquisition.
Lots with `"product": "MIS"` are intraday and are not holdings, so they are left out of the capital gains view.
Optional per lot: `"charges"` (brokerage, stamp duty, exchange and SEBI fees, GST, DP charge, added to the cost) and `"fmv_2018"` (see grandfathering).

The `"tax"` block, all optional:

```json
{"tax": {"cess_pct": 4, "surcharge_pct": 0, "slab_pct": 30,
         "brought_forward": {"stcl": 0, "ltcl": 0, "speculative": 0}}}
```

Gains booked at another broker this FY go into `trader/state/tax.json` as `{"date": "2026-06-15", "symbol": "ITC", "short": 0, "long": 58000}`, because the exemption and the set-off are per person, not per account.

## The rules it applies (listed equity shares, STT paid, resident individual)

Verified on 2026-11-28 against the Income Tax Department's "Sale of Shares" page (incometaxindia.gov.in), the text of section 198 of the Income-tax Act, 2025 on incometaxindia.gov.in, the CBDT FAQs on the 2024 capital gains changes (PIB, July 2024), and Mint's 24 Oct 2026 table of old and new section numbers.

- **Term**: long term (LTCG) if held more than 12 months, otherwise short term (STCG).
  `report --lots` shows the day each lot turns long term.
- **STCG**: section 111A of the 1961 Act, now section 196 of the Income-tax Act, 2025 (in force from 1 April 2026).
  15% on sales before 23 July 2024, 20% on or after (Finance (No. 2) Act, 2024).
- **LTCG**: section 112A, now section 198.
  10% above ₹1,00,000 a year on sales before 23 July 2024; 12.5% above ₹1,25,000 a year on or after.
  From FY 2024-25 the exemption is ₹1,25,000 for the whole year; the tool uses it against the higher rate first.
  Neither Budget 2025 nor Budget 2026 changed these rates.
- **Grandfathering**: for shares bought before 1 Feb 2018, cost = the higher of the actual cost and the lower of the fair market value on 31 Jan 2018 (the highest price quoted on NSE that day) and the sale price.
  Put that FMV per share in the lot as `"fmv_2018"`; without it the tool uses the actual cost and says so.
- **Cost and expenses**: cost of acquisition = what you paid plus the lot's `"charges"`.
  Selling expenses are estimated from `"charges_cnc"` (brokerage, exchange, SEBI, GST, DP charge) and cut from the proceeds.
  STT is never deducted: it is not allowed against capital gains.
  The broker's contract note has the real figures; pass them with `--charges`.
- **Set-off**: a short-term loss (STCL) offsets STCG and LTCG; a long-term loss (LTCL) offsets only LTCG.
  Set-off is not optional, so a loss can be used up against LTCG the exemption already covered.
  Unused losses carry forward 8 years if the return is filed by the due date (section 74, now section 111).
- **Lot method**: FIFO.
  Demat holdings are matched first in, first out (CBDT Circular 768, 24 June 1998), so you cannot pick a newer losing lot ahead of older ones.
  `sell --method specific` stays only as a what-if, and the tool says when it differs from FIFO.
- **Intraday (MIS)**: speculative business income, taxed at your income slab, not capital gains.
  A speculative loss offsets only speculative income and carries forward 4 years (section 73, now section 113).
  STT and the other charges are business expenses here.
  It goes in ITR-3 (Schedule BP), while delivery gains go in Schedule CG and LTCG on listed shares also needs the scrip-wise Schedule 112A.
- **Cess and surcharge**: the tool shows the base rate, then adds the 4% health and education cess and your surcharge from the config (on these gains the surcharge is capped at 15%; it depends on your total income).
- **No wash-sale rule**: India has none, so booking a loss and buying the stock back is allowed.
  Selling and buying back at once only to book a loss can still be questioned as a sham transaction or under GAAR: that is a judgement call for the user and their CA, not something this tool decides.

## Steps

1. Refresh prices (trader-alerts, or the cm-market MCP's `cm_get_stock_quote` during 09:15 to 15:30 IST), then `lots.py report --lots`.
   Show gains and losses by stock, which lots are STCG or LTCG, and the FY so far.
2. Before any delivery sell (rebalance, a stop, a change of mind), run `lots.py sell` with the planned shares and show what it would realize and how this FY's estimated tax moves.
   If a lot in profit turns long term within weeks, say so: waiting moves it from 20% to 12.5% with the exemption.
3. For harvesting: `lots.py harvest` (`--min-loss` in rupees, `--min-pct`).
   It lists every losing lot, the FIFO sale that books each loss with the estimated tax change, the part wasted against exempt LTCG, and long-term gains that fit inside the exemption left this FY (gain harvesting resets the cost if the user buys back).
   A loss sale that saves nothing this FY and adds nothing to carry forward is not proposed (`--all` overrides).
   Each candidate is worked out on its own; for a combination re-run `lots.py sell`.
4. Only if the user wants proposals: `harvest --write`, then `/trader-risk`, then `/trader-broker`, one yes per order.
5. When a delivery sell fills on paper, run `lots.py sell SYMBOL QTY --price FILL --log` before trader-broker records the fill (`ticket.py fill` relieves the lots FIFO), so the tax log keeps the lot dates.
   For a sale outside this pack, `--record` updates the lots and logs it in one go.
   `report` and `fy` warn about delivery sells in the paper ledger that were never logged.
6. Near 31 March, run `lots.py fy` and `harvest`: the exemption does not carry over to the next FY.

## Example (Friday 2026-11-27 closes)

With RELIANCE-1 bought on 2025-11-27 at ₹1,563.40 and the close at ₹1,382.60, selling the 10 shares that day books a short-term loss of ₹1,824.43 after selling expenses; a day later the same sale is a long-term loss that can only offset LTCG.
INFY bought at ₹1,450 in June 2024 and ₹1,597.60 in December 2025 is down ₹19,363 at ₹1,151.30, and with ₹12,000 of STCG and ₹58,000 of LTCG booked this FY, selling all 50 cuts the estimated tax by ₹2,496 while ₹7,381.02 of the loss is used up against exempt LTCG.
SBIN bought in 2017 at ₹270 with a 31 Jan 2018 FMV of ₹317 has ₹40,345 of grandfathered LTCG, which fits inside the ₹67,000 exemption left.

## What it never does

It never files anything, never tells the user what they owe as a final figure, never places an order, never invents a cost, and never treats an intraday trade as a capital gain.
Not tax advice: check with a Chartered Accountant before you act.

## Safety

- Education and tooling, not financial advice and not investment advice.
- Consult a SEBI-registered investment adviser before you trade; a PASS is a rules check, not a recommendation.
- SEBI's FY2023 study found about 7 in 10 individual intraday equity traders lost money.
- Paper trading only: this pack never sends an order to a broker or an exchange, and `"paper": true` stays true.
- Nothing is ever placed, even on paper, without the user's explicit yes for that one order in the chat, after trader-risk passed that exact order today.
- Long only, NSE cash equities only: no short selling, F&O, options, margin, leverage or crypto unless the config allows it and the user confirms.
- Going live is the user's own decision: they would wire a broker MCP themselves, set its order tools to "Needs approval", and keep broker keys out of the chat.
