# Strategy rules (current versions, 28 Dec 2026)

This page states the rules as they stand. `strategies/STRATEGY.md` holds the full history of every change and the reason for it, and the docstring at the top of each program repeats its rules. Every number below is a setting in the `CONFIG` block of the program.

Index facts used throughout: NIFTY lot 65, weekly expiry on Tuesday; SENSEX lot 20, weekly expiry on Thursday, options on BFO; Bank Nifty lot 30, monthly expiry only, strikes 100 apart. Check these against the exchange before relying on them; lot sizes and expiry days change.

All four strategies place orders through OpenAlgo, send Telegram alerts through OpenAlgo, keep their state in a `state_*` folder next to the programs, and write an HTML page that the pages server shows on port 8080.

## 1. NIFTY_ST_POSITIONAL (v2.6.2) — weekly credit spread on NIFTY and SENSEX

**Entry**
- Entry day is the trading day before an index's weekly expiry. Skipped if the calendar gap to expiry is more than 1 day.
- Catch-up: on NIFTY's expiry day, with no open campaign and no NIFTY campaign taken for that expiry, enter SENSEX's coming expiry if it is at most 3 calendar days away.
- One campaign per expiry (checked against `campaigns.csv`).
- Window 10:15 to 14:30, re-checked every 5 seconds.
- Trend: Supertrend(10,3) on daily, 1-hour and 15-minute candles must all point the same way. Up: sell a put spread. Down: sell a call spread.
- Skipped if the day's opening gap is more than 0.75% (final for the day), or the index has moved more than 0.7% against the trade.

**Strikes**
- Sold strike: delta at or below 0.22, on a multiple of 100.
- Hedge: 100 points further out on NIFTY, 300 on SENSEX. This caps the loss near Rs 6,500 per lot.
- A Rs 4,000 stop applies only when the worst case at entry is above Rs 6,500 per lot.

**Adjustments**
- Rule 2: when the sold leg reaches 2.0x its reference price on 2 consecutive checks and the other side is empty, sell a hedged spread on the other side. Target premium 75% of the losing leg's current price (55% before v2.6.2), rounded towards the money to the next 100-multiple as long as the premium does not exceed the losing leg's price. Sold strikes never cross.
- Rule 3 (both sides sold): when a sold leg has fallen more than 65% from entry and is worth half or less of the other sold leg, book it and sell a closer strike on the same side with premium up to 80% of the other side. Not after 14:00 on expiry day.

**Exit**
- Never adjusted: Rs 1,000 profit per lot. After an adjustment: Rs 500 per lot. Otherwise settled at expiry (15:29).

**Notes**
- Shoonya returns only 3 daily candles for SENSEX, so daily candles are built from 1-hour candles when the daily history is short.
- Page: `state_positional/payoff.html` (payoff, Greeks, probability of profit, margin, candles with Supertrends, open interest, option chain).

## 2. NIFTY_SMC_BUY (v2.6) — Bank Nifty option buyer, intraday

- Instrument: Bank Nifty monthly options, delta 0.6 or higher.
- Bias: 1-hour market structure, confirmed by the 1-hour Supertrend. A 1-hour close beyond the last swing while structure is a range also sets the bias (`BIAS_RANGE_BREAKS`).
- Setup: 5-minute structure break in the direction of the bias. A 5-minute close beyond the last swing while 5-minute structure is a range counts as a setup when it agrees with the bias (`RANGE_BREAKS`).
- Volume checks use Bank Nifty near-month futures candles.
- Risk: tight stop, at most Rs 1,200 per lot; targets at 1R and 2R.
- Orders: entry at market (Shoonya needs a protected limit price through the API), stop resting at the exchange.
- Page: `state_smc/chart.html`.
- Full detail: sections "Bank Nifty option BUYER v2.0" to "v2.6" in `strategies/STRATEGY.md`.

## 3. IRON_FLY_MONTHLY (v1.2.2) — monthly iron fly, BANKNIFTY and NIFTY

- Entry, BANKNIFTY: last trading day of the month for next month's expiry; or, when flat, up to the 7th of the month for that month's expiry.
- Entry, NIFTY: whenever flat, for the first expiry at least 28 days away.
- One campaign per expiry. Entry window 10:15 to 15:00.
- Sold strike: the 100-multiple where call and put premiums are closest. Sell both.
- Hedges: sold strike plus and minus (call premium + put premium) x 1.0. NIFTY hedges may sit on 50-point strikes.
- Exit: Rs 7,500 profit per lot. After an adjustment, the lower of that and 60% of the new maximum profit.
- Breach: the index beyond an expiry breakeven for 60 minutes.
  - First breach: move only the challenged side's hedge closer until that side cannot lose. Buy the new hedge first, then close the old one.
  - Second breach: close the campaign.
- No stop-loss and no time exit; otherwise settled at expiry.
- Checks every 15 seconds; page analytics every 5 minutes. Page: `state_ironfly/ironfly.html`.
- A half-finished entry or adjustment freezes the campaign and raises an alert rather than guessing.

## 4. IRON_FLY_TIGHT (v1.0) — second iron fly for comparison

- Same indexes and entry days as IRON_FLY_MONTHLY. State in `state_ironfly_tight/`.
- Hedges: distance = the higher of the two sold premiums, rounded to the nearest 100.
- Exit: Rs 7,500 profit per lot at any time; otherwise settled at expiry.
- On a 60-minute breach, with no extra leg open: sell one extra lot on the opposite side, with no hedge of its own. Strike = the out-of-the-money strike with the highest premium within a cap. Cap = worst case at entry per lot / `ADJ_LOSS_DIVISOR` (2) / lot size. Never the hedge strike, never beyond the sold strike.
- When the extra leg falls to half its sale price: buy it back and sell a closer strike within the cap. Repeat until the strike is the fly's own sold strike, then hold.
- When the index comes back 75% of the way from the breached breakeven to the sold strike: buy the extra leg back; the plain fly continues and a later breach can sell again.
- Open point: the owner wrote the divisor as "32"; it was built as 2 and awaits his confirmation.

## Dry runs (no orders, separate state folder)

Run on the server from `~/options-trader/openalgo`, with the OpenAlgo API key in the shell variable `K` (set it with `read -s K` so it never appears on screen):

```bash
OPENALGO_API_KEY=$K DRY_RUN=1 FORCE_ENTRY=1 STATE_DIR=/tmp/dry_fly   timeout 240 ~/.local/bin/uv run python ../strategies/iron_fly_monthly.py
OPENALGO_API_KEY=$K DRY_RUN=1 FORCE_ENTRY=1 STATE_DIR=/tmp/dry_tight timeout 240 ~/.local/bin/uv run python ../strategies/iron_fly_tight.py
OPENALGO_API_KEY=$K DRY_RUN=1 FORCE_INDEX=SENSEX STATE_DIR=/tmp/dry_positional ~/.local/bin/uv run python ../strategies/nifty_st_positional.py
```

## What has and has not been verified

- Verified on the server in Analyzer mode: positional entries, adjustment and expiry settlement (campaigns of 12 Nov, 18 Nov, 30 Nov); iron fly entry on 30 Nov and resume on 28 Dec.
- Not verified: iron fly adjustment and exit orders against the broker; anything in IRON_FLY_TIGHT on the server; positional v2.6.2's 75% setting (not re-run offline); every strategy in Live mode.
- The offline simulators used during development (fake clock, fake broker, Black-Scholes prices) were scratch files and are not in this repository.
