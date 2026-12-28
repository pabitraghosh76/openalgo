# Local patches to OpenAlgo

## Shoonya direct (TOTP) login  (2026-11-09)
Makes "Login with Shoonya" complete automatically with password + TOTP via Shoonya's QuickAuth
endpoint, falling back to the normal OAuth page if that fails.

Files:
- `direct_login.py` → copy to `openalgo/broker/shoonya/api/direct_login.py` (new file, untracked)
- `brlogin-shoonya-direct-login.patch` → `cd openalgo && git apply ../strategies/patches/brlogin-shoonya-direct-login.patch`
- `.env` keys: SHOONYA_DIRECT_LOGIN='TRUE', SHOONYA_PASSWORD, SHOONYA_TOTP_SECRET, SHOONYA_IMEI

After `git pull` in openalgo/: re-copy direct_login.py and re-apply the patch (it will say
"already applied" or conflict if upstream changed the Shoonya branch - then re-patch by hand).

Test outside the app:
```bash
cd ~/options-trader/openalgo
uv run python -c "from dotenv import load_dotenv; load_dotenv(); from broker.shoonya.api.direct_login import direct_login, totp_now; import os; print('TOTP now:', totp_now(os.environ['SHOONYA_TOTP_SECRET'])); t,e=direct_login(); print('OK token len', len(t)) if t else print('FAILED:', e)"
```
Security: SHOONYA_PASSWORD and SHOONYA_TOTP_SECRET in .env turn 2FA into something stored on this disk.
Keep .env mode 600, never copy the folder elsewhere, and re-enrol TOTP in Shoonya if the secret may have leaked.
