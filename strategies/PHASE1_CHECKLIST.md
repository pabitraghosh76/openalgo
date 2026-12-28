# Phase 1 – Plumbing checklist

Do steps 6 onward during market hours (09:15–15:30 IST).

## 1. Shoonya API credentials
- [x] Log in to Shoonya Prism (trade.shoonya.com) → profile dropdown → API Key
- [x] Note Vendor/Client ID (userid_U) and secret code (already generated; ⊕ regenerates – avoid)
- [x] URL field = http://127.0.0.1:5000/shoonya/callback (OAuth redirect – REQUIRED)
- [x] Primary IP Address = current public IPv4 (`curl -4 ifconfig.me`) – REQUIRED, else
      Shoonya OAuth shows "Access Restricted for API Only Users". Re-update when the
      network/IP changes (home broadband, hotspot, office).
- [x] TOTP (app-based 2FA) enabled on the account

## 2. Install OpenAlgo  (done 2026-11-09: uv 0.13.7 via brew, uv-managed Python 3.12.16)
```bash
cd ~/options-trader
python3 --version            # need 3.12+ ; if older: brew install python@3.12
git clone --filter=blob:none https://github.com/marketcalls/openalgo.git
cd openalgo
pip3 install uv
cp .sample.env .env
```

## 3. Configure openalgo/.env
```
BROKER_API_KEY='YOUR_SHOONYA_USERID:::YOUR_CLIENT_ID'
BROKER_API_SECRET='YOUR_SECRET_CODE'
REDIRECT_URL='http://127.0.0.1:5000/shoonya/callback'
```
Leave APP_KEY / API_KEY_PEPPER blank – generated on first start.

## 4. First run
```bash
cd ~/options-trader/openalgo && caffeinate -dis uv run app.py   # caffeinate keeps the Mac awake while the app runs
```
Daily routine (trading days, before 10:40 IST): start the app with the command above (if not running),
open http://127.0.0.1:5000 → Login with Shoonya (password + TOTP), check the Python strategy card says
Scheduled. Keep the lid open and the Mac on power until after 13:45. If Shoonya shows "Access Restricted
for API Only Users", the public IP changed: `curl -4 ifconfig.me` → update Primary IP on the Shoonya API Key page.
- [x] Open http://127.0.0.1:5000
- [x] Create OpenAlgo admin user (app login, not Shoonya)
- [x] Login with Shoonya (OAuth) → dashboard, master contract Ready (~182k symbols)

## 5. Analyzer Mode
- [ ] Toggle Live → Analyzer in the top bar (stays on for all of Phase 2)

## 6. Verify data plumbing (market hours)
- [ ] Quotes: NIFTY on NSE_INDEX and a current-week NIFTY option on NFO show live LTP
- [ ] Option chain: Tools → Option Chain → NIFTY: strikes, premiums, Greeks populate
- [ ] WebSocket: subscribe to one NIFTY option, ticks arrive
- [ ] Sandbox order: MARKET sell 1 lot far-OTM NIFTY option in Analyzer → appears in positions → square off
- [ ] Settings → API Key: generate and store the key (used by Phase 2 script)

## 7. Telegram (optional now, required before live)
- [ ] Create bot via BotFather, paste token in OpenAlgo Telegram page, link chat

## Notes / findings
- 2026-11-09: Shoonya login is OAuth (api.shoonya.com/OAuthlogin → callback with code → GenAcsTok). Needs URL + IP whitelist on Shoonya side.
- 2026-11-09: Phase 2 script drafted: strategies/nifty_st_credit_spread.py (see STRATEGY.md)
- 2026-11-09: Dashboard showed Available Balance 0.00 after login (market closed) – confirm funds display during market hours / after adding funds.
(record what the option chain and WebSocket pages actually showed – strike spacing, expiry format, symbol format, Greek availability)

