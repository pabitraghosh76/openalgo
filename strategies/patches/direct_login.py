"""
Shoonya direct (TOTP) login for OpenAlgo.

Logs in with user id + password + TOTP through Shoonya's QuickAuth endpoint
instead of the browser OAuth page, so "Login with Shoonya" completes without
any manual step. Enabled only when SHOONYA_DIRECT_LOGIN='TRUE' and both
SHOONYA_PASSWORD and SHOONYA_TOTP_SECRET are present in the environment (.env).

The returned session token is verified against the same Bearer-token API the
rest of the adapter uses; if that check fails the caller falls back to OAuth.
"""

import base64
import hashlib
import hmac
import json
import os
import struct
import time

from utils.httpx_client import get_httpx_client
from utils.logging import get_logger

logger = get_logger(__name__)

BASE = "https://api.shoonya.com/NorenWClientAPI"


def totp_now(secret: str, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 TOTP (SHA-1), same as Google Authenticator; no third-party dependency."""
    key = base64.b32decode(secret.strip().replace(" ", "").upper() + "=" * (-len(secret.strip()) % 8))
    counter = struct.pack(">Q", int(time.time()) // step)
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def direct_login_enabled() -> bool:
    return (
        os.getenv("SHOONYA_DIRECT_LOGIN", "FALSE").strip().upper() == "TRUE"
        and bool(os.getenv("SHOONYA_PASSWORD"))
        and bool(os.getenv("SHOONYA_TOTP_SECRET"))
    )


def _post(client, endpoint: str, payload: dict, token: str | None = None) -> dict:
    headers = {"Content-Type": "text/plain"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    r = client.post(f"{BASE}{endpoint}", content="jData=" + json.dumps(payload), headers=headers)
    try:
        return r.json()
    except Exception:
        return {"stat": "Not_Ok", "emsg": f"HTTP {r.status_code}: {r.text[:200]}"}


def direct_login() -> tuple[str | None, str | None]:
    """Returns (auth_token, None) on success or (None, error_message)."""
    try:
        full_api_key = os.getenv("BROKER_API_KEY", "")
        if ":::" not in full_api_key:
            return None, "BROKER_API_KEY must be in format userid:::client_id"
        uid, vendor_code = full_api_key.split(":::", 1)
        api_secret = os.getenv("BROKER_API_SECRET", "")
        password = os.getenv("SHOONYA_PASSWORD", "")
        secret = os.getenv("SHOONYA_TOTP_SECRET", "")
        imei = os.getenv("SHOONYA_IMEI", "openalgo")

        payload = {
            "source": "API",
            "apkversion": "1.0.0",
            "uid": uid,
            "pwd": hashlib.sha256(password.encode()).hexdigest(),
            "factor2": totp_now(secret),
            "vc": vendor_code,
            "appkey": hashlib.sha256(f"{uid}|{api_secret}".encode()).hexdigest(),
            "imei": imei,
        }
        client = get_httpx_client()
        data = _post(client, "/QuickAuth", payload)
        if data.get("stat") != "Ok" or not data.get("susertoken"):
            return None, f"QuickAuth: {data.get('emsg', data)}"
        token = data["susertoken"]

        # Verify the token works with the Bearer-style calls OpenAlgo makes.
        check = _post(client, "/UserDetails", {"uid": uid, "actid": uid}, token=token)
        if check.get("stat") != "Ok":
            return None, f"token verification failed: {check.get('emsg', check)}"
        logger.info(f"Shoonya direct login OK for {uid} ({check.get('uname', '')})")
        return token, None
    except Exception as e:
        logger.error(f"Shoonya direct login exception: {e}")
        return None, str(e)
