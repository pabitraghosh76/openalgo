# options-trader

A personal toolkit of automated index-options strategies that run on [OpenAlgo](https://github.com/marketcalls/openalgo) with the broker Shoonya (Finvasia), hosted on a small always-on Linux server (Oracle Cloud free tier today).

**Status (28 Dec 2026): forward-testing in OpenAlgo Analyzer (sandbox) mode. No real orders have been placed. Nothing here has been backtested; offline checks used model prices on hand-made paths.** This is not investment advice.

Despite the repository name, this is not a copy of OpenAlgo. It is the toolkit that runs on top of it; clone it as `~/options-trader`.

## What is in this folder

| Path | What it is |
|---|---|
| `strategies/` | The strategy programs, the analysis tools and the full rule history (`STRATEGY.md`) |
| `strategies/patches/` | The one local change to OpenAlgo: Shoonya login with password + TOTP, no browser |
| `strategies/archive/` | Older hosted versions kept for reference; not used |
| `oracle/` | Server setup, deployment, health check, scheduled jobs and the morning auto-login |
| `docs/BUILD_AND_DEPLOY.md` | Build the whole thing from nothing on Oracle Cloud, AWS or any Ubuntu server |
| `docs/STRATEGIES.md` | The current rules of each strategy in one place |
| `docs/OPERATIONS.md` | Daily routine, commands, how to update code, how to read the logs |
| `docs/FIXES_AND_LESSONS.md` | Every failure met so far, its cause and its fix |

OpenAlgo itself is not stored here. It is cloned from upstream at a pinned commit and patched (see the build guide).

## Strategies

| Card name on the OpenAlgo Python page | File | Version | What it does |
|---|---|---|---|
| `NIFTY_ST_POSITIONAL` | `nifty_st_positional.py` | 2.6.2 | Sells a hedged credit spread on NIFTY or SENSEX one trading day before weekly expiry, in the direction of the Supertrend; adjusts into a condor or fly |
| `NIFTY_SMC_BUY` | `nifty_smc_buyer.py` | 2.6 | Buys Bank Nifty monthly options intraday on 5-minute structure breaks that agree with the 1-hour bias |
| `IRON_FLY_MONTHLY` | `iron_fly_monthly.py` | 1.2.2 | Monthly iron fly on BANKNIFTY and NIFTY with wide hedges and one hedge adjustment |
| `IRON_FLY_TIGHT` | `iron_fly_tight.py` | 1.0 | Second iron fly with hedges half as wide and an extra opposite-side sale as the adjustment. Written and checked offline; not yet run on the server |
| (stopped) `NIFTY_ST_SPREAD` | `nifty_st_credit_spread.py` | 3.4 | First intraday NIFTY credit spread; no longer run |
| (manual) | `momentum_scanner.py` | 1 | End-of-day stock momentum scanner |
| (manual) | `volume_delta.py` | | Volume profile and estimated delta for an index day; writes an HTML page |

## Safety rules for anyone working on this

1. Secrets live only in `openalgo/.env` and `oracle/.openalgo_login` on the machine that runs OpenAlgo. They are never committed (`.gitignore` blocks them) and never pasted into chats, tickets or documents.
2. Only one machine may be logged in and running strategies at a time.
3. Keep Analyzer mode on until order handling has been verified against the broker.
4. A running strategy keeps its old code until it is stopped and started again.
