# NIFTY Supertrend Credit Spread – strategy notes (v3.4, 2026-11-09)

Script: `nifty_st_credit_spread.py`   State files: `state/YYYY-MM-DD.json`

## Rules
1. Trading window 10:45–13:45 IST. Entry is evaluated once at 10:45 (ENTRY_TIME); if the host starts late,
   no entry after ENTRY_LATEST (11:15). Exit both legs at 13:45 or when P&L ≥ ₹310 per lot, whichever first.
2. Signal: Supertrend(10, 3) on COMPLETED bars of 1 Day, 1 Hour and 30 Min must all agree.
   BUY → sell PE (bull put spread). SELL → sell CE (bear call spread). Any disagreement → no trade.
3. Short strike – two candidates, the one with the LOWER premium is sold:
   (a) the dearest OTM strike whose premium is ≤ 11 × DTE (PREMIUM_MODE = MAX);
   (b) the strike whose |delta| is closest to 0.17 (TARGET_DELTA; Greeks from the option chain).
   DTE = trading days to expiry inclusive (expiry day = 1); the expiry used is the nearest with DTE ≥ MIN_DTE
   (2), so on expiry day the NEXT expiry is traded (e.g. Tuesday expiry day → next Tuesday, DTE 6 → cap ₹66).
   Hedge: further-OTM strike priced ≤ half the sold premium (HEDGE_MAX_RATIO = 0.5); the dearest qualifying
   strike is chosen (tightest max loss within the rule). HEDGE_MIN_RATIO optional floor.
4. Breakout filter at entry: no completed 5-min or 15-min candle today may have closed below the previous
   day's low (PE short) or above the previous day's high (CE short). Else no trade.
5. Adverse-move filter: if spot at 10:45 has moved > 0.7 % against the signal versus previous day's close,
   no trade.
6. No adjustments (ADJUST_TRIGGER_RATIO = 0; roll logic retained but inactive). No stop-loss.
7. 1 lot, product MIS. Leg order: entry = hedge BUY then short SELL; exit = short BUY then hedge SELL.

A skipped day is recorded in the state file as SKIPPED with the reason, so a restart does not re-evaluate.

## Worked example
Friday, next expiry Tuesday → DTE 3 (Fri, Mon, Tue) → premium cap ₹33. Daily, 1H and 30M Supertrend all BUY.
Previous day H 25,180 / L 24,960 / C 25,050. At 10:45 spot 25,010 (−0.16 %, within 0.7 %). No 5m/15m
candle closed below 24,960. Chain: 24,800 PE @ ₹36 (over cap), 24,750 PE @ ₹31 → premium candidate.
Delta candidate: 24,700 PE has delta −0.18, 24,650 PE −0.15 → 24,700 PE @ ₹25 is closest to 0.17.
Lower premium wins → sell 24,700 PE @ ₹25, 1 lot (65). Hedge must be ≤ ₹12.5: 24,650 PE @ ₹19, 24,600 PE @ ₹15
(too dear), 24,550 PE @ ₹12 → buy. Credit 13 pts × 65 = ₹845; max loss (150 − 13) × 65 = ₹8,905.
(The original numbers below are kept for the premium-only case.)
Hedge must be ≤ ₹15.5: 24,700 PE @ ₹25 (too dear), 24,650 PE @ ₹19 (too dear), 24,600 PE @ ₹15 → buy.
Credit 16 pts × 65 = ₹1,040; max loss (150 − 16) × 65 = ₹8,710.
12:30: 24,750 PE ₹22, 24,600 PE ₹10 → P&L (31 − 22 + 10 − 15) × 65 = ₹260 → hold.
13:00: 24,750 PE ₹19, 24,600 PE ₹8 → P&L (31 − 19 + 8 − 15) × 65 = ₹325 ≥ 310 → target exit.

## Known trade-offs (see chat discussion 2026-11-09)
- With HEDGE_MAX_RATIO = 0.5 the spread is typically 100–200 points wide: credit ≈ ₹1,000–1,500 per lot, so
  the ₹310 target is reachable on most decay days; max loss ≈ ₹6,000–9,000 (no stop-loss by design).
- 11 × DTE as a cap (not a target) keeps the short strike further OTM than v3's 14 × DTE; credit per lot is
  correspondingly smaller (≈ ₹800–1,200); the ₹310 target is roughly a quarter to a third of the credit.
- Three filters stacked (triple ST agreement, breakout, 0.7 % move) will keep the strategy out of the market
  on many days. That is the intent; track the skip reasons in the state files.
- No event-day filter yet (RBI, Budget, US CPI/FOMC, heavyweight results). Add before going live.

## Running
Standalone dry run (OpenAlgo running, Analyzer Mode on):
```bash
cd ~/options-trader/openalgo
OPENALGO_API_KEY='<key>' DRY_RUN=1 ENTRY_TIME=00:00 ENTRY_LATEST=23:59 \
  uv run python ../strategies/nifty_st_credit_spread.py
```
Hosted: OpenAlgo → Strategies → Python → Add Strategy → upload the .py, schedule Mon–Fri 10:40–14:00 IST,
exchange NFO. Override any CONFIG key via the strategy's environment settings (e.g. TELEGRAM_USER).

## To verify in the first market-hours dry run
- History API returns 1h and 30m bars for NIFTY on NSE_INDEX via Shoonya (rule 2) and 5m/15m bars for
  today (rule 4). Interval names per OpenAlgo: "1h", "30m", "15m", "5m".
- Daily bar date labelling: on 2026-11-09 16:33 the last daily bar was dated 2026-11-08 (a Sunday).
  If the broker labels today's bar with yesterday's date, the "completed bars" filter needs a time-based fix.
- Option chain LTPs populate for ~40 strikes each side; lotsize present (65 on 2026-11-09).
- Fill confirmation (`orderstatus` → complete) works in Analyzer Mode.

---

# Momentum breakout scanner (v1, 2026-11-09)

Script: `momentum_scanner.py`   Universe: `universe_momentum.csv`   Output: `scans/YYYY-MM-DD.csv` + Telegram
Read-only: places no orders.

Universe: Nifty200 Momentum 30 + Nifty Midcap150 Momentum 50 constituents as published by NSE Indices on
2026-11-09 (64 unique symbols, 16 in both). NSE rebalances these semi-annually (June / December): refresh the
CSV after each rebalance (the two official files are ind_nifty200Momentum30_list.csv and
ind_niftymidcap150momentum50_list.csv under niftyindices.com/IndexConstituent/).

Timeframe: 4-hour candles built from OpenAlgo 1-hour bars with NSE session buckets 09:15–13:15 and
13:15–15:30 (TradingView's 4H convention for NSE). Only completed 4h candles are used.

Output has two sections (v1.1, 2026-11-09):
1. Fresh signals (any one qualifies):
   - 4H, within the last 10 completed 4h candles (~1 week): Supertrend(10, 3) turned bullish (down → up), or
     SMMA(11) crossed above SMMA(21) on close (Wilder's smoothed MA, as TradingView's SMMA).
   - Daily, within the last 5 completed daily candles: the same two signals (today's forming candle is
     ignored until 15:30). Tags: ST↑ / SMMA11x21↑ for 4H, D-ST↑ / D-SMMA11x21↑ for daily, each with its date.
2. In uptrend: every stock whose Supertrend is UP on both 4H and daily, newest trend first, with the date each
   trend started ("ST↑ since 4H 02-Nov 09:15 / D 03-Nov") and whether SMMA 11 is above 21 on each timeframe.
   "*" marks names that also appear in section 1. TREND_SECTION=0 turns this section off.
3. Recommendations (v1.2, 2026-11-09), shown first in the message:
   - BUY candidates: fresh signal in the window AND Supertrend UP on both 4H and daily. Each shows
     target = highest high of the daily uptrend before the most recent downtrend (the peak the previous
     reversal started from) with its date and upside %, stop = current daily Supertrend line with downside %,
     and R:R = upside / downside. "at new highs" when price is already above that prior peak. Ranked by upside.
     H = a stock you hold.
   - Trend reversals: 4H Supertrend flipped DOWN, daily Supertrend flipped DOWN, or daily SMMA 11 crossed
     below 21 within the windows. Labelled EXIT for HOLDING stocks, AVOID for the rest.
   Prior-peak sanity check: Shoonya history is NOT adjusted for splits/bonuses. If an overnight gap > 35 %
   (SPLIT_GAP_PCT) occurs between the prior peak and today, the target is shown as "n/a (corporate action)"
   and the stock sorts last (e.g. JLHL on 2026-11-09 showed a pre-bonus peak of 1598 vs price 293).
   Candidates with R:R below 1 (MIN_RR_LABEL) are tagged "weak R:R" and sorted after the others.
   RECO_SECTION=0 turns this off. These are rule outputs, not advice; the prior peak is a reference level.
The CSV carries a `section` column (buy / reversal / fresh / trend), a `reco` column (BUY / EXIT / AVOID),
prior_peak, upside_pct, stop, risk_pct, rr and reversal reasons.
Note: NSE special sessions (e.g. Muhurat trading, Sun 08-Nov-2026) appear as a single short candle; this is
real data and matches TradingView.
Universe also includes the holdings/watchlist stocks added 2026-11-09 (tagged HOLDING / WATCH in the CSV).

Schedule: scans once at start, then at HH:16 every hour until 15:30 (1h candles close at :15).
Host it Mon–Fri 09:20–15:50, exchange NSE. Each run logs the list, appends to the day's CSV and sends a
Telegram message (TELEGRAM_WHEN_EMPTY=0 to stay silent when nothing qualifies).

Test once, outside the host:
```bash
cd ~/options-trader/openalgo
OPENALGO_API_KEY='<key>' RUN_ONCE=1 uv run python ../strategies/momentum_scanner.py
```
Verify on first run: symbols with special characters (GVT&D, NAM-INDIA, 3MINDIA) resolve in OpenAlgo's
NSE symbology; Shoonya returns ~90 days of 1h history (needs ≥ ~26 completed 4h candles).

---

# NIFTY Supertrend Positional Credit Spread with adjustments (v1, 2026-11-11)

Script: `nifty_st_positional.py`   State: `state_positional/campaign.json` (open), `state_positional/archive/`,
`state_positional/campaigns.csv` (one row per closed campaign).   Product: NRML (carried overnight).
Runs alongside the intraday strategy as a separate hosted strategy; the two never share state.

## Entry (only when no campaign is open), evaluated once at 10:45
Same as intraday v3.4 (triple Supertrend agreement, 0.7 % adverse-move filter, 5m/15m breakout filter,
11 × DTE / 0.17-delta short strike with lower premium, hedge ≤ 50 %, nearest expiry with DTE ≥ 2) plus:
- no entry if NIFTY gapped open more than 0.7 % up or down versus the previous close.

## Management, every 60 s during market hours, on campaign P&L = booked legs + open legs
1. Exit everything at P&L ≥ ₹500 per lot.
2. Exit everything at P&L ≤ −₹4,000 per lot (provisional; overnight gaps can overshoot it).
3. Rule 2 – double: a sold leg trades at ≥ 2 × its reference (entry price, or price at the last
   adjustment) and the other side has no sold leg → sell the other side: dearest OTM strike with premium
   ≤ 55 % of the doubled leg's price, hedge ≤ 50 % of it. If the other side is already sold: no action (logged).
4. Rule 3 – decayed: both sides sold, a sold leg has fallen > 65 % from its own entry and is ≤ 50 % of the
   other side's sold price → close that leg and its hedge (book it), sell a new leg on the same side: dearest
   OTM strike with premium ≤ 80 % of the other side's sold price, new hedge ≤ 50 % of it.
5. After any adjustment all sold legs' reference prices reset to their current prices.
6. Iron fly (both sold strikes equal) → no further adjustments; only the exits apply.
7. Held through expiry: at 15:29 on expiry day open legs are settled at intrinsic value from the NIFTY
   spot and the campaign closes. (ADJUST_ON_EXPIRY_DAY=0 freezes adjustments on expiry day.)
8. At most one sold leg per side; a hedge always travels with its sold leg (4 orders per rule-3 roll).
9. Never sells a leg cheaper than ₹5 (MIN_SHORT_PREMIUM).

## Worked example (from the offline simulation, synthetic prices)
Entry: sell 24550 PE @53.45, buy 24250 PE @25.01. NIFTY falls to 24700: PE 113.85 ≥ 2 × 53.45 → rule 2 sells
25100 CE @60.46 with 25400 CE hedge @28.29; references reset to 113.85 / 60.46. Market drifts back to 25000
by expiry morning: PE 10.73 (−80 % from entry, < half of CE 26.04) → rule 3 books the PE pair (+₹1,477) and sells
24800 PE @20.21 with 24500 PE hedge. At 15:29 on expiry day spot 25050: all legs settle at intrinsic (CE/PE
OTM → 0), final P&L +₹4,267 over 2 adjustments and 8 orders (est. costs ₹200).
Whipsaw example: PE doubles → CE sold → market reverses hard → CE exceeds 2 × with PE already sold (no stacking)
→ P&L reaches −₹4,508 → stop closes everything.

## Safety behaviour
- One campaign file; restart resumes it after reconciling every open leg against the broker position book;
  a mismatch alerts and halts (fix positions or delete campaign.json).
- If the script was not running at expiry, the campaign is closed as "expired while not running" with P&L
  unknown (read it from the broker statement).
- An adjustment failure alerts and monitoring continues; a failed short after a filled hedge unwinds the hedge.
- Estimated transaction cost (₹25/order) is tracked per campaign for reporting; it is not used in the rules.
- Margin: NRML overnight margin (~₹30–45k per hedged spread, ~₹60–90k for both sides) is NOT modelled in the
  sandbox; check real-account funds before going live.

## Hold to expiry and parameters (v1.4)
`TARGET_PNL_PER_LOT` now defaults to 0 = no profit target: the campaign is managed by the adjustment rules and the stop only, and on expiry day at 15:29 the open legs are settled at intrinsic value (no orders; cash settlement) and the campaign closes itself. Set it to e.g. 500 to restore the target. `MAX_LOSS_PER_LOT` (4000) stays; 0 would disable the stop.

Every key in `CONFIG` can be overridden without editing the file by setting an environment variable of the same name, e.g. `TARGET_PNL_PER_LOT=500 MAX_LOSS_PER_LOT=3000 DOUBLE_RATIO=1.8 uv run python ../strategies/nifty_st_positional.py`. The hosted Python page has no per-strategy environment UI, so for the hosted run either edit the value in the CONFIG block at the top of the file and re-upload, or add the line to `openalgo/.env` (strategies inherit it). Changes apply from the next (re)start; an open campaign keeps running under the new values, since the rules read CONFIG on every check.

## Open-interest chart (v1.3)
Below the payoff curve the page shows open interest per strike for the campaign expiry (12 strikes each side of ATM): red bars = CE OI, green bars = PE OI, your open strikes tagged above the bars (S = short, H = hedge). The highest PE OI at or below spot is marked as **support** and the highest CE OI at or above spot as **resistance** (where option writers are positioned; these shift during the day as OI builds or unwinds). The line above the chart lists the top three PE and CE OI strikes and the put-call ratio (PCR above ~1.2 = put-heavy/supportive, below ~0.8 = call-heavy/capped). OI is read live from the broker's option chain each minute; if the chain call fails the section says "OI unavailable" and trading is unaffected.

## Payoff page (v1.1)
`state_positional/payoff.html` is rewritten at entry, after every adjustment, every 5 minutes while a campaign is
open, and on close. Open it in a browser and leave it open (it refreshes itself every minute):
```
open ~/options-trader/strategies/state_positional/payoff.html
```
It shows the expiry payoff curve of the current structure (booked legs included), breakevens, max profit /
max loss over ±7 % of spot, the spot line, every open strike, mark-to-market P&L, and tables of open legs
(with entry, LTP and reference price), closed legs and adjustments.
v1.2 additions: per-leg IV, delta, gamma, theta, vega from the option chain and the net position Greeks
(sign-adjusted, × qty); POP at expiry = probability that the campaign P&L at settlement is > 0 under a
lognormal NIFTY with sigma = average IV of the open legs and zero drift (a reference, not a forecast); and a
chart of NIFTY 1-hour closes with Supertrend(10,3) on 1H (orange), 4H (purple) and daily (blue), legend
showing each timeframe's current direction. The daily line uses the last completed daily bar, as the entry
logic does. Analytics are refreshed with the page (every 5 minutes); any failure leaves the rest of the page intact.

## Running
Dry run (evaluates entry, prints legs, places nothing):
```bash
cd ~/options-trader/openalgo
OPENALGO_API_KEY='<key>' DRY_RUN=1 ENTRY_TIME=00:00 ENTRY_LATEST=23:59 uv run python ../strategies/nifty_st_positional.py
```
Hosted: Python page → Add Strategy `NIFTY_ST_POSITIONAL`, schedule Mon–Fri 09:16–15:35, exchange NFO.

---

# NIFTY SMC option BUYER — `nifty_smc_buyer.py` (v1.1, 2026-11-12)

Intraday option buying from market structure. Long CE on bullish setups, long PE on bearish. Only one trade open at a time, max 2 entries a day, everything flat by 15:15. Product MIS.

## Bias (1-hour candles, refreshed hourly)
Fractal pivots (2 candles each side). Uptrend = higher highs and higher lows, downtrend = lower highs and lower lows. A bullish CHoCH on 1H (close above the last lower high) also counts as BULL; mirror for BEAR. Only CE setups are taken when bias is BULL, only PE when BEAR; NONE = no trades.

## Setup (5-minute candles, pivots 3 each side)
1. **Break**: a 5m candle CLOSES beyond the last swing. In a downtrend a close above the last lower high = CHoCH (reversal); in an uptrend a close above the last swing high = BOS (continuation). Mirror for bearish.
2. **Support**: the swing low the breaking leg started from (for a bullish setup) — the stop is built from it.
3. **Zone**: the first bullish FVG inside the impulsive leg (candle1.high < candle3.low, gap ≥ 0.10 % of price). If there is no FVG, the 38–79 % retracement band of the leg. The zone is recomputed each candle while the leg keeps extending.
4. **Retracement**: wait (up to 24 candles ≈ 2 h) for price to come back into the zone. A close beyond the support, or a retrace deeper than 79 %, cancels the setup.
5. **Confirmation**: inside the zone, a 5m candle closes in the setup direction and above the previous candle's high (bullish). Entry is at that close, between 09:30 and 14:30 only.

## Trade
- Option: weekly expiry with DTE ≥ 2, strike with |delta| closest to 0.55 (ATM / 1 ITM).
- Stop (on NIFTY spot): 5m close beyond support ± 0.10 %, plus a hard intrabar stop 0.25 % further.
- Size: lots = floor(₹2,000 ÷ (delta × stop distance × 65)). If even 1 lot risks more than 1.5 × ₹2,000 (= ₹3,000) the setup is skipped. (NIFTY lot 65 at delta 0.55 ≈ ₹36 per point, so ₹2,000 ≈ a 56-point stop; wider structural stops get skipped — raise `MAX_RISK_MULT` or `RISK_PER_TRADE` if too many setups are dropped.)
- R = entry spot − stop spot. T1 = +1R: sell half the lots (or, with 1 lot, just move the stop to breakeven), stop → entry. T2 = +2R: exit all. After T1 the stop trails under each new 5m swing low.
- Also exits on an opposite CHoCH on 5m, and unconditionally at 15:15.

## Filters
No entry on a gap open > 0.7 % until 10:00. `EVENT_DATES` (comma-separated dates) are skipped entirely. Telegram alerts on arm / entry / T1 / exit. State in `state_smc/YYYY-MM-DD.json`.

## Live chart (v1.1)
`state_smc/chart.html` is rewritten every poll (15 s) and the page auto-refreshes every 15 s. It shows the session's 5-minute candles with swing highs/lows (triangles), the CHoCH/BOS level (blue dashed, labelled at the break candle), support/resistance (solid red/green), the pullback zone (shaded, FVG or 38–79 % band), and once in a trade the entry (circle), stop, T1 and T2 lines, plus a table with phase, 1H bias, structure, position, option LTP, realised/open P&L and today's closed trades. Open it with `open ~/options-trader/strategies/state_smc/chart.html`. It is written during ARMED / WAIT_CONFIRM too, so you can watch a setup develop before the entry.

## Running
```bash
cd ~/options-trader/openalgo
OPENALGO_API_KEY='<key>' DRY_RUN=1 uv run python ../strategies/nifty_smc_buyer.py
```
Hosted: Python page → Add Strategy `NIFTY_SMC_BUY`, schedule Mon–Fri 09:20–15:20, exchange NFO. Runs alongside `NIFTY_ST_POSITIONAL` (different symbols/product, so the two do not interfere).

---

# Positional credit spread v2.0 — NIFTY and SENSEX, one day before expiry (2026-11-15)

File: `nifty_st_positional.py` (same hosted card `NIFTY_ST_POSITIONAL`). Replaces the v1.x entry rules; adjustments are as before with the changes listed here.

## Weekly cycle
- NIFTY: enter on the trading day before its weekly expiry (normally Monday), settle at expiry (Tuesday).
- SENSEX: enter on the trading day before its weekly expiry (normally Wednesday), settle at expiry (Thursday).
- Never on an expiry day. Friday is flat. If a holiday means the hold would span a weekend or a holiday (more than 1 calendar day to expiry), that index is skipped that week.
- One campaign at a time across both indexes.

## Entry (10:15 to 14:30, re-checked every 5 seconds)
The first time all filters pass, the position is opened: daily, 1-hour and 30-minute Supertrend(10,3) of that index agree; no gap open over 0.7 %; spot not more than 0.7 % against the signal; no 5m/15m close beyond the previous day's low (PE) or high (CE). Candle history is refetched only when a new 5-minute candle exists; the spot is live.
- Sold strike: the OTM strike with |delta| at or below 0.20, closest to 0.20; premium at least Rs 5 (NIFTY) / Rs 16 (SENSEX).
- Hedge: dearest further-OTM strike priced at or below 50 % of the sold premium. Hedge bought first.
- Orders are attempted once; an order failure is alerted and never retried automatically.

## Management (every 5 seconds)
- Stop: campaign P&L at or below -Rs 4,000 per lot on two consecutive checks (about 5 seconds apart).
- Two-sided profit exit: once any adjustment has happened, exit everything at P&L at or above Rs 325 per lot (`CONDOR_EXIT_PNL_PER_LOT`, optional `CONDOR_EXIT_BUFFER`).
- Rule 2 (sold leg doubled, other side empty): must hold on two consecutive checks; then sell the other side at or below 55 % of the doubled price, with hedge.
- Rule 3 (only when both sides are sold): leg down more than 65 % from entry and at or below half the other side: book it and re-sell closer at or below 80 % of the other side's price. Not after 14:00 on expiry day.
- New in v2.0: a sold strike never crosses the other side's sold strike. The sides can converge only as far as the same strike (iron fly), after which nothing more is adjusted. Without this, a fast move could leave a zone where both spreads lose at once.
- Otherwise held to expiry and settled at intrinsic value at 15:29 (settlement is now checked before the market-close return; in v1.x the two could race at 15:29).

## Page (`state_positional/payoff.html`, refresh 5 s)
Payoff curve (+/-3 % of spot), P&L, breakevens, POP, legs with Greeks, margin (broker calculator for the open legs with hedge benefit, plus blocked margin and available cash from funds), 5-minute candlestick chart with Supertrend of 1H, 4H and daily, sold strikes and live spot, OI support/resistance. Greeks, OI and margin refresh every 60 s; prices and the chart every 5 s.

## Settings (CONFIG block)
`INDEXES`, `TARGET_DELTA` 0.20, `ENTRY_TIME` 10:15, `ENTRY_LATEST` 14:30, `ENTRY_SESSIONS_BEFORE_EXPIRY` 1, `MAX_CALENDAR_DAYS_TO_EXPIRY` 1, `MIN_SHORT_PREMIUM_NIFTY` 5, `MIN_SHORT_PREMIUM_SENSEX` 16, `MAX_LOSS_PER_LOT` 4000, `CONDOR_EXIT_PNL_PER_LOT` 325, `CONDOR_EXIT_BUFFER` 0, `CONFIRM_CHECKS` 2, `ROLL_CUTOFF_EXPIRY_DAY` 14:00, `POLL_SECONDS` 5, `PAGE_REFRESH_SECONDS` 5.

## Testing and deployment
```bash
# dry run of SENSEX data access on the VM (no orders, separate state folder)
ssh -i ~/options-trader/oracle/openalgo_micro_key ubuntu@$VM_IP 'cd ~/options-trader/openalgo && OPENALGO_API_KEY="<key>" DRY_RUN=1 FORCE_INDEX=SENSEX STATE_DIR=/tmp/dry_positional ~/.local/bin/uv run python ../strategies/nifty_st_positional.py'
# push strategy code from the Mac to the VM (master + hosted copies; state untouched)
bash ~/options-trader/oracle/push_strategies.sh
```

---

# Bank Nifty option BUYER v2.0 — `nifty_smc_buyer.py` (2026-11-15)

Replaces the NIFTY version. The file name and the hosted card (`NIFTY_SMC_BUY`) are unchanged so the existing card keeps running it; only the instrument and rules changed.

## Instrument
BANKNIFTY monthly options (the only Bank Nifty expiry), intraday (MIS), flat by 15:15. The contract rolls to the next month when fewer than 5 trading sessions remain (`MIN_DTE`). Strike with delta closest to 0.55. Risk Rs 2,000 per trade; a single lot is allowed up to 1.5x that, otherwise the setup is skipped.

## Signal (unchanged structure rules)
1-hour bias, then on 5-minute candles: CHoCH or BOS (close beyond the last swing), pullback into the fair value gap or the 38-79 % pullback band, a candle closing back in the trend direction beyond the previous candle, stop beyond the support, half off at 1R and stop to breakeven, rest at 2R, exit on an opposite CHoCH.

Dropped after review (no proven record): named candle patterns, Fibonacci grading, IV / PCR / gamma filters.

## Volume checks (new; from Bank Nifty near-month FUTURES candles)
- Break volume: the 5-minute candle that makes the CHoCH / BOS must have futures volume of at least 1.2x the average of the previous 20 candles (`VOL_BREAK_RATIO`). Otherwise the break is ignored.
- Room to target: a volume profile is built for the previous session and for today (after the first hour). High-volume levels (point of control and other high-volume nodes) are shifted to index terms by the futures premium. If one lies between the entry (+0.2R) and the first target, the setup is dropped.
- `VOLUME_FILTERS` "1" = both checks block trades (default); "0" = log only. If futures data is unavailable the checks are skipped and logged; the structure rules still apply.
- These checks are unproven; the records below exist to judge them after the forward test.

## Records
`state_smc/setups.csv`: every setup with its event (armed, ignored_low_volume, cancelled_*, expired_no_pullback, blocked_volume_level, dropped_risk_too_large, entered), break-volume ratio and blocking levels. `state_smc/trades.csv`: every closed trade with exit reason and P&L.

## Checks and page
Spot, targets and stops every 5 seconds; candles are refetched only when a new 5-minute candle exists; the 1-hour bias is recomputed on each new candle. `state_smc/chart.html` refreshes every 5 seconds and shows the high-volume levels (pPOC / pHVN previous session, dPOC / dHVN today, pVAH / pVAL previous value area).

## Dry run on the VM (no orders; separate state folder)
```bash
ssh -i ~/options-trader/oracle/openalgo_micro_key ubuntu@$VM_IP 'cd ~/options-trader/openalgo && OPENALGO_API_KEY="<key>" DRY_RUN=1 TIME_EXIT=23:59 ENTRY_TO=23:59 STATE_DIR=/tmp/dry_bn timeout 60 ~/.local/bin/uv run python ../strategies/nifty_smc_buyer.py'
```

## Bank Nifty option BUYER v2.1 (2026-11-15): changes agreed after reviewing Friday 13 Nov

- Stop: just beyond the pullback's extreme (lowest low for a call, highest high for a put, from the candle that touched the zone to the confirming candle), with a 0.03 % buffer and never closer than 0.06 % to the entry. Exit on touch at the 5-second check; no waiting for a candle close. (v2.0 used the swing the move started from plus 0.10 %, which was 85 points away on Friday.)
- Targets: unchanged, 1R (half off, stop to entry) and 2R (rest).
- Size: 2 lots per trade (`LOTS`, always even) so half can be booked at 1R. A setup is skipped when one lot's estimated loss at the stop (delta x stop distance x lot size) exceeds Rs 1,200 (`MAX_LOSS_PER_LOT`).
- Strike: delta at least 0.60, closest to it (`MIN_DELTA`).
- Trend filter: the 1-hour Supertrend(10,3) must agree with the 1-hour structure bias (calls only when up, puts only when down); otherwise no trades (`TREND_FILTER`).
- Volume levels: previous-session levels (pPOC, pHVN) block a trade when they sit between the entry and the first target. Today's developing levels (dPOC, dHVN) are drawn and recorded but do not block (`VP_TODAY_BLOCKS` "0"), because with close targets today's point of control usually sits where a pullback returns to and would block most setups.

## Bank Nifty option BUYER v2.2 (2026-11-15): orders priced on the option, stop resting at the exchange

- Entry: LIMIT buy at the offer. If not filled in 8 seconds it is re-quoted once (only if the offer moved up by 0.5 % or less), otherwise the setup is abandoned.
- Stop: immediately after the fill a stop-limit SELL for the whole position rests at the exchange. Trigger = entry premium - delta x stop distance (the option price expected at the index stop); limit = trigger - max(1 %, Rs 3). If it triggers without filling, the script re-prices it to the bid on every 5-second check.
- First target: at entry premium + delta x 1R. The resting stop is first reduced to the remaining lot and moved to the entry premium, then one lot is sold with a LIMIT at the target price (rests 20 seconds, then re-priced to the bid, last resort market).
- Second target: at entry premium + delta x 2R. The stop is cancelled and the last lot is sold with a LIMIT at that price.
- Still applied as a second check: the index stop (exit on touch), an opposite CHoCH and the 15:15 time exit. They cancel the resting stop first and exit with a LIMIT at the bid.
- Safety rule: lots covered by a live stop order are never sold a second time. If the stop cannot be cancelled or changed, nothing is sold, a Telegram alert asks for a manual check, and the stop order keeps protecting the position.
- After the first target, the trailing stop moves the resting order's trigger too.
- Shoonya does not accept market or stop-market orders through the API, so every exit is a limit or stop-limit order; OpenAlgo converts a "market" request into a protected limit.
- DRY_RUN uses a built-in paper order engine for the same logic.
- Not yet exercised against the broker or the Analyzer sandbox: placing, modifying and cancelling the stop-limit order. Watch the first Analyzer trade closely.

- v2.3 (2026-11-15): entry is a MARKET buy (`ENTRY_ORDER`, set "LIMIT" for the previous limit-at-offer entry). Exits unchanged from v2.2: the stop rests at the exchange for the whole position; each profit order is a LIMIT at its target price, placed the moment the option reaches it.

- v2.4 (2026-11-15): the chart page (`state_smc/chart.html`) now also shows entry and exit markers with each exit P&L, futures volume bars under the candles with the break candle highlighted, the break-volume ratio, premium paid (capital in use) and account cash. Trading rules unchanged.

## Positional credit spread v2.2 (2026-11-15): fixed hedge gap, 0.26 delta, stop only where needed

- Hedge: always exactly `HEDGE_GAP` beyond the sold strike, for the entry and for every adjustment leg on either side. NIFTY 100 points (x lot 65 = Rs 6,500), SENSEX 300 points (x lot 20 = Rs 6,000). That figure less the credit collected is the most a side can lose. The earlier "hedge at or below 50 % of the sold premium" rule is removed.
- Sold strike at entry: delta at or below 0.26, closest to it, on a strike that is a multiple of 100 (`SELL_STRIKE_MULTIPLE`). Adjustment legs also use multiples of 100.
- Stop: the Rs 4,000 per-lot stop now applies only to a campaign whose worst case at expiry is worse than Rs 6,500 per lot (`STRUCTURAL_MAX_LOSS_PER_LOT`). That covers the campaign opened on 12 Nov with a 250-point gap. Campaigns built with the fixed gap have no stop: the hedges cap the loss and adjustments only add credit.
- Unchanged: Rs 325 exit once two-sided, sold strikes never cross, no rolls after 14:00 on expiry day, settlement at expiry.
- The page shows the worst case at expiry and whether the stop is active.
- Note: with 100-point strikes the sold delta can land anywhere from about 0.10 to 0.26, so the credit varies from week to week.

## Positional credit spread v2.3 (2026-11-15): 1-hour trend only, rule-2 strike rounded towards the money
- Trend: only the 1-hour Supertrend(10,3) picks the side (`TREND_INTERVALS` "1h"). It must have pointed that way for at least 2 completed 1-hour candles (`TREND_MIN_BARS`), so no entry on the candle of a flip; rechecks continue until 14:30. Daily and 4-hour lines are chart-only. `TREND_INTERVALS=D,1h,30m` restores the old three-timeframe rule. (`CONFIRM_INTERVALS` is removed.)
- Rule 2 (opposite side after a leg doubles): the ideal strike is still the dearest one at or below 55% of the doubled leg's price; if that is not a multiple of 100 (or is under the minimum premium) the next multiple-of-100 strike TOWARDS the money is sold. Limits: stays out of the money, never crosses the other sold strike, premium at most 1.0 x the doubled leg (`NEW_SIDE_MAX_RATIO`). If nothing fits it waits.
- Rule 3 rolls unchanged (80% limit). Gap, adverse-move and breakout filters unchanged.

## Bank Nifty option BUYER v2.5 (2026-11-16): range breaks
- A 5-minute close beyond the last swing while the structure is a range (lower high with higher low, or the reverse) used to be dropped without a log line (16 Nov: the close above 61,470 at 11:55). It is now a setup when it agrees with the 1-hour bias (`RANGE_BREAKS` "1"). With `RANGE_BREAKS=0` it is logged and recorded in setups.csv as `ignored_range_break`.
- All later checks are unchanged: break volume, pullback band, confirmation candle, Rs 1,200 per-lot loss limit, 2 setups a day.

## Positional credit spread v2.4 (2026-11-16): three-timeframe trend, profit exits, option chain on the page
- Trend: `TREND_INTERVALS` "1h,30m,15m" must all point the same way; each must have held for its `TREND_MIN_BARS` "2,2,1" completed candles (1H two, 30M two, 15M one = plain agreement at entry). The 1H gives the side. The log names the timeframe holding the entry back.
- Profit exits: one-sided (never adjusted) campaign exits at P&L >= Rs 1,000 per lot (`TARGET_PNL_PER_LOT`); once adjusted (both sides sold) it exits at >= Rs 500 per lot (`CONDOR_EXIT_PNL_PER_LOT`, was 325). A campaign whose credit is below 1,000 per lot cannot reach the first target and is held to expiry.
- Page: new "Option chain" table (10 strikes each side of the money plus the campaign's own strikes; LTP, delta and OI for calls and puts; SOLD / HEDGE tags), refreshed every 5 minutes (`CHAIN_TABLE_SECONDS`).

## Positional credit spread v2.4.1 (2026-11-18): SENSEX daily candles
- On the first SENSEX entry day Shoonya returned only 3 daily candles and the entry stopped with "only 3 daily bars". Daily candles are only needed for the previous day's high / low / close and the chart's daily Supertrend, so when the broker's daily history is short they are now built from the 1-hour candles. If there are still too few for a daily Supertrend the chart omits that line.

## Positional credit spread v2.5 (2026-11-22): daily trend back, SENSEX catch-up entry
- Trend: `TREND_INTERVALS` "D,1h,30m,15m" with `TREND_MIN_BARS` "1,2,2,1". The daily Supertrend must agree with the 1H again (reason: the 18-19 Nov SENSEX call spread was sold on a fresh 1H sell inside a daily uptrend and lost Rs 3,610 on the rebound). 4H stays chart-only.
- Catch-up (`CATCHUP` "1"): on NIFTY's expiry day, when no campaign is open and no NIFTY campaign was taken for that expiry, the coming SENSEX expiry is entered that day if it is at most `CATCHUP_MAX_CALENDAR_DAYS` (3) away. All entry filters apply. If it does not enter, SENSEX's normal day-before entry still applies.
- One campaign per expiry: an index expiry that already has a row in campaigns.csv is not entered again (so a catch-up campaign that closes early at its target is not followed by a second SENSEX entry for the same expiry).
- v2.5.1 (2026-11-22): 30M check dropped. `TREND_INTERVALS` "D,1h,15m", `TREND_MIN_BARS` "1,2,1": daily, 1H and 15M must agree; the 1H must have held for 2 completed candles.
- v2.5.2 (2026-11-22): 1H two-candle holding rule dropped. `TREND_MIN_BARS` "1,1,1": plain agreement of the daily, 1H and 15M Supertrends at the moment of entry.
- v2.5.3 (2026-11-22): sold strike at or below 0.22 delta (`TARGET_DELTA`, was 0.26), still on a multiple of 100; hedge gap unchanged (NIFTY 100, SENSEX 300).
- v2.5.4 (2026-11-22): gap check 0.75% (`MAX_GAP_PCT`, was 0.7); breakout check removed (`BREAKOUT_INTERVALS` "", set to "5m,15m" to restore). Adverse-move check unchanged at 0.7%.

## Bank Nifty option BUYER v2.6 (2026-11-22): 1-hour bias accepts range breaks
- On 19 Nov the 1-hour bias read NONE from 10:15 to the close on a 1,100-point rally with the 1H Supertrend up, because the 1H swings formed a range after the previous day's fall and the bias rule only accepted a break from a clean trend. Three bullish breaks (62,630 / 62,714 / 63,003) were ignored.
- Now a 1H close beyond the last 1H swing out of a range sets the structure bias in its direction (`BIAS_RANGE_BREAKS` "1"; "0" restores the old rule). The 1H Supertrend must still agree.

## Positional credit spread v2.6 (2026-11-22): earlier first adjustment
- Rule 2 now fires when a sold leg reaches 1.6x its reference (`DOUBLE_RATIO`, was 2.0), still on 2 consecutive checks, and sells the opposite leg at about 50% of the losing leg's price (`NEW_SIDE_PREMIUM_RATIO`, was 0.55). Sold strikes still never cross; the decay roll (rule 3) is unchanged.
- Offline comparison, old vs new: Thursday-like SENSEX rally through the sold strike -4,255 vs -4,171; NIFTY fall then recovery +894 vs +950; NIFTY crash -3,034 vs -3,386; quiet weeks unchanged. Mixed, so judge it on forward-test results.
- v2.6.1 (2026-11-22): early adjustment reverted after the mixed offline results. `DOUBLE_RATIO` back to 2.0 and `NEW_SIDE_PREMIUM_RATIO` back to 0.55. Set them to 1.6 / 0.50 to try the earlier adjustment again.

## Monthly iron fly v1.0 (2026-11-28): iron_fly_monthly.py, card IRON_FLY_MONTHLY
- One script, two independent campaigns (BANKNIFTY and NIFTY), NRML, state in `state_ironfly/`, page `state_ironfly/ironfly.html`.
- Entry: BANKNIFTY on the last trading day of the month for next month's expiry; NIFTY whenever it has no open campaign, first expiry at least 28 days away (`MIN_DAYS_TO_EXPIRY`; `NIFTY_MONTHLY_ONLY=1` for monthly expiries only). 10:15 to 15:00. No re-entry on the day a campaign closed; an expiry is entered once.
- Structure: sell CE + PE at the 100-multiple strike where the two premiums are closest; hedges at strike +/- (CE + PE premium), rounded to 100 (`WING_FACTOR`, or fixed `WING_POINTS_<INDEX>`). Hedges bought first.
- Exit: P&L >= Rs 7,500 per lot on 2 consecutive checks; otherwise settled at expiry. No stop-loss.
- Adjustment: spot beyond an expiry breakeven for 5 minutes (`BREACH_CONFIRM_SECONDS`) -> that side's hedge is moved closer (new hedge bought first, old sold) to the farthest strike that makes that side's expiry payoff >= 0. If none can, the best available strike is taken when it improves that side by 20+ points (`ADJ_PARTIAL`, `ADJ_MIN_IMPROVE_PTS`). One adjustment per breach; the other side is handled the same way.
- Checks every 15 s (`POLL_SECONDS`). A half-finished entry or adjustment freezes that campaign with a Telegram alert.
- Offline results (model prices, 1 lot each; BANKNIFTY / NIFTY): quiet month +7,944 / +7,385 (target, about 3 weeks); rally to expiry +581 / +992 (no adjustment: -17,219 / -14,838); whipsaw -9,051 / -11,835 (no adjustment: -17,220 / -14,838); up then back to the strike +7,448 / +4,123 (no adjustment: +7,334 / +7,991). After one adjustment the other side's worst case roughly doubles (about -35,000 to -39,000).
- Dry run: `OPENALGO_API_KEY=<key> DRY_RUN=1 FORCE_ENTRY=1 STATE_DIR=/tmp/dry_fly timeout 90 ~/.local/bin/uv run python ../strategies/iron_fly_monthly.py`

## Monthly iron fly v1.1 (2026-11-28)
- BANKNIFTY entry: last trading day of the month for next month's expiry, and, with no open campaign, any trading day up to the 7th (`BN_ENTRY_UNTIL_DAY`) for that month's expiry. One campaign per expiry.
- Adjustment (2a): on a breakeven breach the challenged hedge is moved closer until that side cannot lose at expiry, and the other hedge is moved closer too so the other side's worst case is at most half (`OTHER_SIDE_CUT` 0.5) of what it would be with only the challenged hedge moved. The two strikes are chosen together, keeping the most profit at the sold strike. `OTHER_SIDE_CUT=1.0` restores v1.0.
- Rs 7,500 per-lot profit exit kept for both indexes.
- Entry alert and page show reward:risk (on the maximum profit and on the 7,500 target). Page adds probability of profit, per-leg and net Greeks, option chain and open-interest bars, refreshed every 2 minutes (`ANALYTICS_SECONDS`).
- Offline (model prices, 1 lot; BANKNIFTY / NIFTY): quiet +7,944 / +7,385; rally to expiry +940 / +1,159; whipsaw -4,987 / -9,790; up then back to the strike +6,266 / +3,452. After the first adjustment the other side's worst case stays near the entry figure (BANKNIFTY about -17,000) but the maximum profit falls sharply (BANKNIFTY 39,780 -> 9,300 to 15,900; NIFTY 30,660 -> about 6,700 to 7,700), so the 7,500 target is often out of reach after an adjustment.

## Monthly iron fly v1.2 (2026-11-28)
- NIFTY hedges on 50-point strikes (`HEDGE_MULTIPLE_NIFTY` 50); Bank Nifty on 100. Sold strike stays on a multiple of 100.
- Profit target after an adjustment: the lower of Rs 7,500 per lot and 60% of the new maximum profit (`TARGET_AFTER_ADJ_PCT`).
- Breach confirmation 60 minutes (`BREACH_CONFIRM_SECONDS` 3600). The timer restarts each morning.
- First adjustment moves the challenged hedge only, until that side cannot lose at expiry; the other hedge is left alone to keep the maximum profit (`OTHER_SIDE_CUT` 1.0; 0.5 restores v1.1).
- Second breach (either side, after an adjustment) closes the whole campaign (`SECOND_BREACH` "EXIT"; "ADJUST" restores a second adjustment). No time exit before expiry.
- Offline (model prices, 1 lot; BANKNIFTY / NIFTY): quiet +7,944 / +7,385; rally to expiry +509 / +807; whipsaw -13,137 / -13,196 (closed at the second breach; v1.1 gave -4,987 / -9,790); up then back to the strike +7,448 / +5,863. Between the first adjustment and a second breach the other side's worst case is about -35,000 (Bank Nifty) and -28,000 to -32,000 (NIFTY).
- v1.2.1 (2026-11-28): page analytics ask only for the strikes that reach the campaign own legs and refresh every 5 minutes (`ANALYTICS_SECONDS` 300); measured on the VM a 45-strike chain takes about 12 s and a 12-strike chain with Greeks about 6 s. The entry logs how long the chain read took.

## Tight iron fly v1.0 (2026-12-01): iron_fly_tight.py, card IRON_FLY_TIGHT
- Runs beside IRON_FLY_MONTHLY for comparison. Same indexes and entry days. State `state_ironfly_tight/`, page `state_ironfly_tight/ironfly.html`.
- Hedges: distance = the higher of the two sold premiums, rounded to the nearest 100 (`WING_ROUND`). About half the distance of IRON_FLY_MONTHLY.
- Exit: Rs 7,500 per lot at any time; otherwise expiry settlement. No stop-loss.
- On a breakeven breach held for 60 minutes: sell one extra lot on the opposite side, the out-of-the-money strike with the highest premium within the cap = worst case at entry per lot / `ADJ_LOSS_DIVISOR` (2) / lot size. Never the hedge strike, never beyond the sold strike; usually far beyond the hedge. It has no hedge of its own.
- When the extra leg falls to half its sale price it is bought back and a closer strike within the cap is sold; this repeats until the strike sold is the fly's own sold strike, which is then held.
- When the spot comes back 75% of the way from the breached breakeven to the sold strike (`EXTRA_CLOSE_RETURN`) the extra leg is bought back and the plain iron fly continues; a later breach can sell one again.
- Offline (model prices, 1 lot; BANKNIFTY / NIFTY): calm month +12,725 / +7,491 (target reached the day before expiry); rally to expiry +811 / +456; up then down through the other side -3,901 / -5,071; up then back to the strike +7,937 / +10,473. Entry worst case about -5,200 / -3,000.
- Both iron fly strategies: a position-book mismatch on restart is logged, not frozen (`RECONCILE` "WARN"), because both open the same options in one sandbox account. IRON_FLY_MONTHLY is v1.2.2 with that change.

## Positional v2.6.2 (2026-12-28)
- Rule 2 opposite-side strike: premium target raised from 55% to 75% of the losing leg current price (`NEW_SIDE_PREMIUM_RATIO` 0.75). Rounding towards the money, the 1.0x ceiling and the no-crossing rule are unchanged.
- All four strategies set the maths libraries to one thread at start: the host caps the account at 256 threads and numpy failed to load from 4 Dec to 28 Dec. Cause was the pages server holding 300 threads; it is now restarted daily at 16:00.
