# Fixes and lessons

Every failure met between 9 Nov and 28 Dec 2026, with its cause and what was changed. Read this before debugging; most surprises have happened once already.

## Platform and server

| When | What was seen | Cause | Fix |
|---|---|---|---|
| 9 Nov | Shoonya login shows "Access Restricted for API Only Users" | The public IP calling Shoonya was not the Primary IP registered on the Shoonya API Key page | Register the machine's public IP and the redirect URL `http://IP:5000/shoonya/callback` |
| 9 Nov | Daily login needs a browser, password and TOTP | Shoonya login is an OAuth page | Local patch `strategies/patches/`: password + TOTP login through Shoonya's QuickAuth, falling back to the OAuth page |
| 12 Nov | OpenAlgo will not start under systemd | Flask-SocketIO refuses its built-in web server without a terminal | `setup_vm.sh` adds `allow_unsafe_werkzeug=True` to `app.py` |
| 12 Nov | Ports 5000 and 8080 unreachable although open in the Oracle console | Oracle's Ubuntu image blocks all ports but 22 inside the operating system | `setup_vm.sh` inserts ACCEPT rules before the REJECT rule and saves them |
| 16 Nov | Swap use climbs about 80 MB an hour during a session on the 1 GB server | OpenAlgo's memory grows through the day | Daily restart of `openalgo` at 16:00 (cron) |
| 4 to 28 Dec | **No strategy ran for three and a half weeks.** Every log was 21 lines ending in `KeyboardInterrupt` while loading numpy, written in the same minute the strategy started. Earlier lines: `OpenBLAS blas_thread_init: pthread_create failed ... RLIMIT_NPROC 256` | OpenAlgo caps strategy processes at 256 threads for the whole user account. The pages server (`python3 -m http.server`) had been up 45 days and held 300 threads, so the account was already over the cap. numpy asks for one worker thread while loading, was refused, and the program died | (1) Every strategy sets `OPENBLAS_NUM_THREADS`, `OMP_NUM_THREADS`, `MKL_NUM_THREADS`, `NUMEXPR_NUM_THREADS` and `NUMBA_NUM_THREADS` to 1 before importing pandas. (2) `openalgo-pages` restarts daily at 16:00. Nobody noticed for weeks because a strategy that never starts sends no alert; the morning Telegram message is the partial answer to that |
| 28 Dec | Page showed Running 0 and Master Contract: Not Ready | The day's Shoonya login had not been done; OpenAlgo does not start scheduled strategies without it | `oracle/auto_login.py` at 08:45 with a Telegram result |
| 28 Dec | First version of `auto_login.py` was redirected back to `/auth/login` | OpenAlgo's sign-in form requires its CSRF token even for the first request | Fetch `/auth/csrf-token` first and send it as `X-CSRFToken` and as the `csrf_token` form field |

## Broker behaviour (Shoonya)

- No true market or stop-market orders through the API: entries use a protected limit price.
- Daily candle history for SENSEX returns only 3 candles. The positional strategy failed with "only 3 daily bars" on 18 Nov; it now builds daily candles from 1-hour candles.
- When the session has expired every quote fails with "Session Expired : Invalid Session Key". On 20 Nov the buyer did nothing all day for this reason and said nothing. A Telegram alert for a dead session inside the strategies is still not built.
- Occasional HTTP 500 on quotes; the strategies retry on the next check.
- Bank Nifty futures traded about 130 points below the index in November; confirmed as a real price difference, not a data fault.

## OpenAlgo behaviour

- The Python page runs only its own hosted copy of an uploaded file, and has no edit button. Update by overwriting the hosted copy (`push_strategies.sh`).
- A running strategy keeps the old code until Stop then Start.
- A scheduled start whose time has passed does not always fire after a late login. Press Stop or Cancel, then Start.
- Measured on the 1 GB server: expiry list 0.4 to 1.5 s; one quote 0.3 s; option chain with 45 strikes a side 12.3 s; chain with Greeks for 12 strikes 6.0 s. The iron fly pages therefore ask only for the strikes they need and refresh every 5 minutes.

## Strategy fixes

| When | Strategy | What was seen | Change |
|---|---|---|---|
| 16 Nov | Buyer | Missed a clear break at 11:55 | Breaks out of a range were dropped silently. v2.5 trades them when they agree with the 1-hour bias and logs when one is ignored |
| 18 Nov | Positional | No SENSEX entry: "only 3 daily bars" | v2.4.1 builds daily candles from 1-hour data |
| 19 Nov | Positional | SENSEX campaign lost Rs 3,610: call spread sold on a fresh 1-hour sell signal inside a daily uptrend | Daily Supertrend agreement restored (v2.5). Final rule: daily, 1-hour and 15-minute must agree |
| 19 Nov | Buyer | 1-hour bias read NONE all day during a 1,100-point rally | v2.6: a 1-hour range break sets the bias |
| 22 Nov | Positional | No position on NIFTY expiry day | Catch-up entry into SENSEX's coming expiry |
| 22 Nov | Positional | Tried triggering the first adjustment at 1.6x instead of 2.0x | Offline results were mixed, so it was reverted in v2.6.1 |
| 28 Nov | Iron fly | Reversal months lost most | v1.2: first breach moves only the challenged hedge; second breach closes |
| 28 Dec | Positional | Opposite-side sale judged too small | v2.6.2: target premium 75% of the losing leg instead of 55% |

## Working practices that came out of this

- Read the log before explaining a missed trade. Two chart-based guesses about 16 Nov were wrong; the log had the answer.
- Offline simulations use model prices on invented paths. They show whether the logic does what was intended, not whether the strategy makes money.
- Compare the md5 that `push_strategies.sh` prints with the local file before assuming the server has the new code.
- Dry-run every new strategy on the server (`DRY_RUN=1`, separate `STATE_DIR`) before uploading its card.
- Never paste a password, TOTP secret or API key into a chat, ticket or document. If one has been, treat it as exposed and change it.

## Open items (28 Dec 2026)

- First real run of the 08:45 auto-login (the Shoonya login step has only been exercised when a session was already live).
- IRON_FLY_TIGHT: push, dry run, upload its card; confirm the cap divisor.
- NIFTY_SMC_BUY has been on Manual Stop since 27 Nov.
- Alert when a scheduled strategy fails to start or the broker session dies during the day.
- Port 8080 is still limited to one home IP in the Oracle security list.
- Memory: four strategies on a 1 GB server has not been observed for a full week.
- Parked ideas: SENSEX entry after an early NIFTY profit exit; minimum-credit check; gap measured on the current price; trendline setups for the buyer; intraday straddle; weekly hedge tightening for the iron fly.
