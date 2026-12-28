#!/usr/bin/env python3
"""
Morning auto-login for OpenAlgo + Shoonya (runs on the VM, standard library only).

  1. signs in to OpenAlgo with the username/password kept in ~/options-trader/oracle/.openalgo_login
  2. starts the Shoonya broker login (the direct TOTP login patch completes it without a browser)
  3. waits until the master contract is Ready
  4. sends the result on Telegram and writes it to auto_login.log

Credentials file (mode 600, created by you on the VM, never copied anywhere):
  line 1 OpenAlgo username, line 2 OpenAlgo password, line 3 OpenAlgo API key (only for the Telegram message)

Usage:  python3 auto_login.py            (cron runs this at 08:45 on weekdays)
"""
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = "http://127.0.0.1:5000"
BROKER = "shoonya"
CREDS = Path.home() / "options-trader/oracle/.openalgo_login"
ATTEMPTS = 4                 # login attempts
RETRY_WAIT = 300             # seconds between attempts
READY_WAIT = 420             # seconds to wait for the master contract
TELEGRAM_USER = "pabitra"


def log(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} | {msg}", flush=True)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def make_opener():
    jar = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar), NoRedirect())


def call(op, path, data=None, as_json=False, headers=None, timeout=90):
    """Returns (status, parsed json or {}, Location header). Never follows redirects."""
    url = path if path.startswith("http") else BASE + path
    h = {"User-Agent": "openalgo-auto-login", "Accept": "application/json"}
    h.update(headers or {})
    body = None
    if data is not None:
        if as_json:
            body = json.dumps(data).encode()
            h["Content-Type"] = "application/json"
        else:
            body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers=h)
    try:
        r = op.open(req, timeout=timeout)
        status, raw, loc = r.status, r.read(), r.headers.get("Location", "")
    except urllib.error.HTTPError as e:
        status, raw, loc = e.code, e.read(), e.headers.get("Location", "")
    try:
        js = json.loads(raw.decode() or "{}")
    except Exception:
        js = {}
    return status, js if isinstance(js, dict) else {}, loc


def broker_connected(op):
    st, js, _ = call(op, "/auth/dashboard-data")
    if st == 404:      # older OpenAlgo: no dashboard-data route
        st, js, _ = call(op, "/auth/session-status")
        return st == 200 and bool(js.get("logged_in")) and bool(js.get("broker"))
    return st == 200 and js.get("status") != "error"


def login_once(user, password):
    """Returns (opener, None) when OpenAlgo and the broker are connected, else (None, reason)."""
    op = make_opener()
    # The sign-in form needs the page's security (CSRF) token, like the browser sends.
    st, js, _ = call(op, "/auth/csrf-token")
    token = js.get("csrf_token", "")
    st, js, loc = call(op, "/auth/login", {"username": user, "password": password, "csrf_token": token},
                       headers={"X-CSRFToken": token})
    if st == 401:
        return None, "OpenAlgo rejected the username or password in the credentials file"
    if st == 429:
        return None, "OpenAlgo login rate limit reached"
    if st in (301, 302, 303):
        # Some OpenAlgo versions answer a good sign-in with a redirect instead of JSON.
        log(f"sign-in answered with a redirect to {loc or '(none)'}")
        if "setup" in loc or loc.rstrip("/").endswith("/login"):
            return None, f"OpenAlgo did not accept the sign-in (redirected to {loc})"
    elif st != 200:
        return None, f"OpenAlgo login returned HTTP {st}: {js.get('message', '')}"
    if js.get("status") == "totp_required":
        return None, "OpenAlgo login asks for a 2FA code; auto-login cannot continue"

    if broker_connected(op):
        log("broker session was still valid; nothing to log in")
        return op, None

    st, js, _ = call(op, "/auth/csrf-token")
    token = js.get("csrf_token", "")
    log(f"broker not connected yet; csrf-token HTTP {st}")
    st, js, _ = call(op, "/auth/broker/login", {"broker": BROKER}, as_json=True,
                     headers={"X-CSRFToken": token})
    log(f"start broker login: HTTP {st} url={js.get('url', '')[:60]}")
    if st not in (200, 404):
        return None, f"could not start the broker login (HTTP {st}): {js.get('message', '')}"
    start = js.get("url", "") if st == 200 else ""
    # The direct TOTP login runs inside OpenAlgo's own callback; never go to the broker's web page.
    path = start if start.startswith("/") else f"/{BROKER}/callback"
    st, js, loc = call(op, path, timeout=180)
    log(f"broker login step: HTTP {st} {('-> ' + loc) if loc else ''} {js.get('message', '')}".rstrip())
    if "shoonya.com" in loc:
        return None, "direct Shoonya login failed and OpenAlgo fell back to the browser login page"

    for _ in range(6):
        if broker_connected(op):
            return op, None
        time.sleep(5)
    return None, "broker login did not complete (see the OpenAlgo log for the Shoonya error)"


def wait_ready(op):
    end = time.time() + READY_WAIT
    while time.time() < end:
        st, js, _ = call(op, "/api/master-contract/ready")
        if st == 200 and js.get("ready"):
            return True
        time.sleep(10)
    return False


def telegram(apikey, msg):
    if not apikey:
        return
    op = make_opener()
    st, js, _ = call(op, "/api/v1/telegram/notify",
                     {"apikey": apikey, "username": TELEGRAM_USER, "message": f"[AUTO_LOGIN] {msg}"},
                     as_json=True)
    if st != 200:
        log(f"telegram message not sent (HTTP {st} {js.get('message', '')})")


def main():
    try:
        lines = [x.strip() for x in CREDS.read_text().splitlines()]
        user, password = lines[0], lines[1]
        apikey = lines[2] if len(lines) > 2 else ""
        assert user and password
    except Exception:
        log(f"credentials file {CREDS} is missing or incomplete; nothing done")
        return 2

    reason = "not attempted"
    for n in range(1, ATTEMPTS + 1):
        try:
            op, reason = login_once(user, password)
        except Exception as e:
            op, reason = None, f"{type(e).__name__}: {e}"
        if op:
            ready = wait_ready(op)
            msg = ("logged in to Shoonya; master contract Ready" if ready else
                   "logged in to Shoonya but the master contract is NOT ready yet; check the OpenAlgo page")
            log(msg)
            telegram(apikey, msg)
            return 0 if ready else 1
        log(f"attempt {n}/{ATTEMPTS} failed: {reason}")
        if "rejected the username" in reason or "2FA" in reason:
            break
        if n < ATTEMPTS:
            time.sleep(RETRY_WAIT)
    msg = f"LOGIN FAILED: {reason}. Log in by hand before 09:00."
    log(msg)
    # no session, so Telegram goes through the API key only
    telegram(apikey, msg)
    return 1


if __name__ == "__main__":
    sys.exit(main())
