"""
NIFTY Supertrend Positional Credit Spread with adjustments  -  OpenAlgo hosted strategy
========================================================================================

A "campaign" starts with the same entry as the intraday strategy (v3.4 rules) but is held
positionally (product NRML) and managed by adjustments instead of a time exit.

Entry (only when no campaign is open), evaluated once at ENTRY_TIME (10:45):
  - Supertrend(10,3) on completed 1D, 1H and 30M bars must agree (BUY -> sell PE, SELL -> sell CE)
  - spot not moved > 0.7 % against the signal vs previous close
  - NIFTY did not gap open > 0.7 % up or down (today's open vs previous close)
  - no completed 5m/15m candle today closed beyond the previous day's low (PE) / high (CE)
  - short strike: dearest OTM strike with premium <= 11 x DTE, or the 0.17-delta strike,
    whichever has the LOWER premium; hedge <= 50 % of the sold premium (dearest qualifying)
  - expiry: nearest with DTE >= 2 (never expiry day)

Management, checked every POLL_SECONDS (60 s) during market hours, on the campaign total
P&L = booked (closed legs) + open legs:
  1. EXIT everything when total P&L >= TARGET_PNL_PER_LOT x lots (0 = disabled: hold to expiry,
     where open legs settle at intrinsic value and the campaign closes itself).
  2. EXIT everything when total P&L <= -MAX_LOSS_PER_LOT (4000) x lots (0 = disabled).
  3. Rule 2 (double): a sold leg's price >= 2 x its reference (price at entry / at the last
     adjustment) AND the opposite side has no sold leg -> sell the opposite side: dearest OTM
     strike with premium <= 55 % of the doubled leg's price, with a hedge <= 50 % of it.
  4. Rule 3 (decayed): both sides sold, a sold leg's price has dropped > 65 % from ITS entry
     and is <= 50 % of the other side's sold price -> close that leg and its hedge (book), sell a
     new leg on the same side: dearest OTM strike with premium <= 80 % of the other side's
     sold price, with a new hedge <= 50 % of it.
  5. After any adjustment every sold leg's reference price resets to its current price.
  6. When both sold strikes are equal (iron fly) no further adjustments; only rules 1-2 apply.
  7. Held through expiry: at EXPIRY_SETTLE_TIME on expiry day open legs are settled at intrinsic
     value from the NIFTY spot (close), the campaign closes with that P&L.
  8. Never more than one sold leg per side; hedges always travel with their sold leg.

State: one JSON per campaign in STATE_DIR (campaign.json while open, archived on close) so a
restart resumes and reconciles against the broker position book before acting.
Credentials: OPENALGO_API_KEY / OPENALGO_HOST from the OpenAlgo host (or exported manually).
DRY_RUN=1 evaluates entry and prints the legs, places nothing, saves nothing.
"""

import csv
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from openalgo import api, ta

IST = ZoneInfo("Asia/Kolkata")

# --------------------------------------------------------------------------
# Configuration (override any key with an environment variable of the same name)
# --------------------------------------------------------------------------
CONFIG = {
    "UNDERLYING": "NIFTY",
    "INDEX_EXCHANGE": "NSE_INDEX",
    "OPTION_EXCHANGE": "NFO",
    "PRODUCT": "NRML",             # positional: carried overnight
    "LOTS": 1,
    # entry signal & filters (same as intraday v3.4)
    "ST_PERIOD": 10,
    "ST_MULTIPLIER": 3.0,
    "CONFIRM_INTERVALS": "1h,30m",
    "HISTORY_DAYS": 120,
    "INTRADAY_HISTORY_DAYS": 20,
    "BREAKOUT_INTERVALS": "5m,15m",
    "MAX_ADVERSE_MOVE_PCT": 0.7,
    "MAX_GAP_PCT": 0.7,            # no entry if |today's open - prev close| > this
    "PREMIUM_PER_DTE": 11.0,
    "TARGET_DELTA": 0.17,
    "MIN_DTE": 2,
    "HEDGE_MAX_RATIO": 0.5,
    "MIN_SHORT_PREMIUM": 5.0,      # never sell a leg cheaper than this
    "ENTRY_TIME": "10:45",
    "ENTRY_LATEST": "11:15",
    # management
    "TARGET_PNL_PER_LOT": 0.0,     # profit target per lot; 0 = no target, hold to expiry (v1.4 default)
    "MAX_LOSS_PER_LOT": 4000.0,    # stop-loss per lot on campaign P&L; 0 = no stop (not recommended)
    "DOUBLE_RATIO": 2.0,           # rule 2 trigger
    "NEW_SIDE_PREMIUM_RATIO": 0.55,# rule 2: new leg premium <= this x doubled leg price
    "DECAY_DROP_PCT": 65.0,        # rule 3 trigger: leg fell > this % from its entry
    "DECAY_VS_OTHER_RATIO": 0.5,   # rule 3 trigger: leg <= this x other side's sold price
    "ROLL_PREMIUM_RATIO": 0.8,     # rule 3: new leg premium <= this x other side's sold price
    "ADJUST_ON_EXPIRY_DAY": "1",   # "0" = freeze adjustments on expiry day (rules 1-2 still apply)
    "MARKET_OPEN": "09:16",
    "MARKET_CLOSE": "15:29",
    "EXPIRY_SETTLE_TIME": "15:29",
    "POLL_SECONDS": 60,
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 40,
    "OI_STRIKES": 12,              # strikes each side of ATM on the payoff page's OI chart
    "EST_COST_PER_ORDER": 25.0,    # rupees, for the running cost estimate only (not used in rules)
    "STATE_DIR": str(Path.home() / "options-trader" / "strategies" / "state_positional"),
    "TELEGRAM_USER": "pabitra",
    "DRY_RUN": "0",
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

STRATEGY_TAG = os.environ.get("STRATEGY_NAME", "NIFTY_ST_POSITIONAL")
INTERVAL_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "1h": 60}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def log(msg: str) -> None:
    print(f"{now_ist():%Y-%m-%d %H:%M:%S} | {msg}", flush=True)


def today_at(s: str) -> datetime:
    h, m = (int(x) for x in s.split(":"))
    return now_ist().replace(hour=h, minute=m, second=0, microsecond=0)


def ok(resp) -> bool:
    return isinstance(resp, dict) and resp.get("status") == "success"


def state_dir() -> Path:
    d = Path(CONFIG["STATE_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    return d


def campaign_path() -> Path:
    return state_dir() / "campaign.json"


def load_campaign() -> dict | None:
    p = campaign_path()
    return json.loads(p.read_text()) if p.exists() else None


def save_campaign(c: dict) -> None:
    c["updated"] = now_ist().isoformat()
    campaign_path().write_text(json.dumps(c, indent=2, default=str))


def archive_campaign(c: dict) -> None:
    """Move a closed campaign to the archive and append a summary row to campaigns.csv."""
    d = state_dir() / "archive"
    d.mkdir(exist_ok=True)
    name = f"{c['entered'][:10]}_{c['closed'][:16].replace(':', '')}.json"
    (d / name).write_text(json.dumps(c, indent=2, default=str))
    p = state_dir() / "campaigns.csv"
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["entered", "closed", "expiry", "signal", "exit_reason", "adjustments", "orders",
                        "booked_pnl", "final_pnl", "est_costs", "iron_fly"])
        w.writerow([c["entered"], c["closed"], c["expiry"], c["signal"], c.get("exit_reason"),
                    len(c.get("adjustments", [])), c.get("orders", 0), f"{c.get('booked_pnl', 0):.0f}",
                    f"{c.get('final_pnl', 0):.0f}", f"{c.get('est_costs', 0):.0f}", c.get("iron_fly", False)])
    campaign_path().unlink(missing_ok=True)


def st_direction(df, period: int, mult: float) -> str:
    _, direction = ta.supertrend(df["high"], df["low"], df["close"], period, mult)
    d = float(direction.iloc[-1] if hasattr(direction, "iloc") else direction[-1])
    if d == -1.0:
        return "BUY"
    if d == 1.0:
        return "SELL"
    raise RuntimeError("Supertrend direction undefined")


def completed_only(df, interval: str):
    if len(df) == 0:
        return df
    last = df.index[-1]
    last = last.to_pydatetime() if hasattr(last, "to_pydatetime") else last
    if last.tzinfo is None:
        last = last.replace(tzinfo=IST)
    if interval == "D":
        return df.iloc[:-1] if last.date() >= today_ist() else df
    if last + timedelta(minutes=INTERVAL_MINUTES.get(interval, 0)) > now_ist():
        return df.iloc[:-1]
    return df


def is_otm(side: str, strike: float, spot: float) -> bool:
    return strike <= spot if side == "PE" else strike >= spot


def intrinsic(side: str, strike: float, spot: float) -> float:
    return max(0.0, spot - strike) if side == "CE" else max(0.0, strike - spot)


# --------------------------------------------------------------------------
# Broker wrapper
# --------------------------------------------------------------------------
class Broker:
    def __init__(self):
        key = os.environ.get("OPENALGO_API_KEY") or os.environ.get("OPENALGO_APIKEY")
        host = os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000")
        if not key:
            raise SystemExit("OPENALGO_API_KEY not set")
        self.c = api(api_key=key, host=host)
        self.dry = CONFIG["DRY_RUN"] == "1"
        self.orders = 0

    # ---- market data ----
    def bars(self, interval: str, days: int):
        end = today_ist()
        start = end - timedelta(days=days)
        df = self.c.history(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                            interval=interval, start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns"):
            raise RuntimeError(f"history {interval} failed: {df}")
        return completed_only(df, interval)

    def daily(self):
        df = self.bars("D", CONFIG["HISTORY_DAYS"])
        if len(df) < CONFIG["ST_PERIOD"] + 5:
            raise RuntimeError(f"only {len(df)} daily bars")
        return df

    def multi_tf_signal(self, daily_df):
        p, m = CONFIG["ST_PERIOD"], CONFIG["ST_MULTIPLIER"]
        dirs = {"D": st_direction(daily_df, p, m)}
        for iv in [x.strip() for x in CONFIG["CONFIRM_INTERVALS"].split(",") if x.strip()]:
            df = self.bars(iv, CONFIG["INTRADAY_HISTORY_DAYS"])
            if len(df) < p + 5:
                raise RuntimeError(f"only {len(df)} {iv} bars")
            dirs[iv] = st_direction(df, p, m)
        return (dirs["D"] if len(set(dirs.values())) == 1 else None), dirs

    def spot_quote(self) -> dict:
        r = self.c.quotes(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"index quote failed: {r}")
        return r["data"]

    def spot(self) -> float:
        return float(self.spot_quote()["ltp"])

    def breakout_today(self, side: str, pdh: float, pdl: float):
        for iv in [x.strip() for x in CONFIG["BREAKOUT_INTERVALS"].split(",") if x.strip()]:
            df = self.bars(iv, 0)
            df = df[[ts.date() == today_ist() for ts in df.index]] if len(df) else df
            for ts, row in df.iterrows():
                c = float(row["close"])
                if side == "PE" and c < pdl:
                    return f"{iv} candle {ts} closed {c:.2f} < prev day low {pdl:.2f}"
                if side == "CE" and c > pdh:
                    return f"{iv} candle {ts} closed {c:.2f} > prev day high {pdh:.2f}"
        return None

    def nearest_expiry(self):
        r = self.c.expiry(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["OPTION_EXCHANGE"], instrumenttype="options")
        if not ok(r):
            raise RuntimeError(f"expiry failed: {r}")
        dates = sorted(datetime.strptime(s, "%d-%b-%y").date() for s in r["data"])
        for d in dates:
            if d < today_ist():
                continue
            dte = self.trading_days_to(d)
            if dte >= int(CONFIG["MIN_DTE"]):
                return d, dte
            log(f"skipping expiry {d} (DTE {dte} < MIN_DTE {CONFIG['MIN_DTE']})")
        raise RuntimeError("no expiry satisfies MIN_DTE")

    def trading_days_to(self, expiry: date) -> int:
        holidays = set()
        for yr in {today_ist().year, expiry.year}:
            r = self.c.holidays(year=yr)
            if ok(r):
                for h in r["data"]:
                    if h.get("holiday_type") == "TRADING_HOLIDAY" and "NFO" in h.get("closed_exchanges", []):
                        holidays.add(datetime.strptime(h["date"], "%Y-%m-%d").date())
        n, d = 0, today_ist()
        while d <= expiry:
            if d.weekday() < 5 and d not in holidays:
                n += 1
            d += timedelta(days=1)
        return max(n, 1)

    def option_chain(self, expiry: date, with_greeks: bool = False) -> dict:
        exp = f"{expiry:%d%b%y}".upper()
        r = self.c.optionchain(underlying=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                               expiry_date=exp, strike_count=CONFIG["CHAIN_STRIKE_COUNT"], with_greeks=with_greeks)
        if not ok(r):
            raise RuntimeError(f"optionchain failed: {r}")
        return r

    def ltp(self, symbol: str) -> float:
        r = self.c.quotes(symbol=symbol, exchange=CONFIG["OPTION_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"quotes failed for {symbol}: {r}")
        return float(r["data"]["ltp"])

    # ---- orders ----
    def market_order(self, symbol: str, action: str, qty: int):
        self.orders += 1
        if self.dry:
            px = self.ltp(symbol)
            log(f"DRY RUN {action} {qty} {symbol} @~{px}")
            return "DRY", px
        r = self.c.placeorder(strategy=STRATEGY_TAG, symbol=symbol, action=action,
                              exchange=CONFIG["OPTION_EXCHANGE"], price_type="MARKET",
                              product=CONFIG["PRODUCT"], quantity=qty)
        if not ok(r):
            raise RuntimeError(f"placeorder {action} {symbol} failed: {r}")
        oid = str(r["orderid"])
        deadline = time.time() + CONFIG["FILL_TIMEOUT_SECONDS"]
        while time.time() < deadline:
            s = self.c.orderstatus(order_id=oid, strategy=STRATEGY_TAG)
            if ok(s):
                status = str(s["data"].get("order_status", "")).lower()
                if status == "complete":
                    px = float(s["data"].get("average_price") or 0)
                    log(f"FILLED {action} {qty} {symbol} @ {px} (order {oid})")
                    return oid, px
                if status in ("rejected", "cancelled"):
                    raise RuntimeError(f"order {oid} {status}: {s['data']}")
            time.sleep(1)
        raise RuntimeError(f"order {oid} not filled within timeout; CHECK BROKER ORDER BOOK")

    def position_qty(self, symbol: str) -> int:
        r = self.c.positionbook()
        if not ok(r):
            return 0
        for p in r["data"]:
            if p.get("symbol") == symbol and p.get("exchange") == CONFIG["OPTION_EXCHANGE"]:
                return int(float(p.get("quantity", 0)))
        return 0

    def alert(self, msg: str) -> None:
        log(f"ALERT: {msg}")
        if CONFIG["TELEGRAM_USER"]:
            try:
                self.c.telegram(username=CONFIG["TELEGRAM_USER"], message=f"[{STRATEGY_TAG}] {msg}")
            except Exception as e:
                log(f"telegram failed: {e}")


# --------------------------------------------------------------------------
# Strike selection
# --------------------------------------------------------------------------
def chain_rows(chain: dict, side: str, spot: float) -> list[dict]:
    key = side.lower()
    rows = []
    for row in chain["chain"]:
        leg = row.get(key)
        if not leg or not leg.get("ltp"):
            continue
        strike = float(row["strike"])
        if is_otm(side, strike, spot):
            rows.append({"strike": strike, **leg})
    if not rows:
        raise RuntimeError(f"no OTM {side} strikes with quotes in chain")
    return rows


def pick_hedge(rows: list[dict], short: dict, side: str) -> dict:
    hi = float(short["ltp"]) * float(CONFIG["HEDGE_MAX_RATIO"])
    further = [r for r in rows if (r["strike"] < short["strike"] if side == "PE" else r["strike"] > short["strike"])]
    cands = [r for r in further if 0 < float(r["ltp"]) <= hi]
    if not cands:
        raise RuntimeError(f"no hedge <= {hi:.2f} beyond strike {short['strike']}")
    return max(cands, key=lambda r: float(r["ltp"]))


def dearest_under_cap(rows: list[dict], cap: float) -> dict:
    cands = [r for r in rows if float(CONFIG["MIN_SHORT_PREMIUM"]) <= float(r["ltp"]) <= cap]
    if not cands:
        raise RuntimeError(f"no strike with premium in [{CONFIG['MIN_SHORT_PREMIUM']}, {cap:.2f}]")
    return max(cands, key=lambda r: float(r["ltp"]))


def entry_legs(chain: dict, side: str, premium_cap: float, spot: float):
    """Entry: candidate (a) dearest <= 11 x DTE, (b) closest to 0.17 delta; lower premium wins."""
    rows = chain_rows(chain, side, spot)
    by_premium = dearest_under_cap(rows, premium_cap)
    short = by_premium
    log(f"candidate by premium (cap {premium_cap:.0f}): {by_premium['symbol']} ltp={by_premium['ltp']} delta={by_premium.get('delta')}")
    tgt = float(CONFIG["TARGET_DELTA"])
    if tgt > 0:
        with_delta = [r for r in rows if r.get("delta") not in (None, "")]
        if with_delta:
            by_delta = min(with_delta, key=lambda r: abs(abs(float(r["delta"])) - tgt))
            log(f"candidate by delta ({tgt}): {by_delta['symbol']} ltp={by_delta['ltp']} delta={by_delta['delta']}")
            if float(by_delta["ltp"]) < float(by_premium["ltp"]) and float(by_delta["ltp"]) >= float(CONFIG["MIN_SHORT_PREMIUM"]):
                short = by_delta
    hedge = pick_hedge(rows, short, side)
    return short, hedge


def side_legs(chain: dict, side: str, premium_cap: float, spot: float):
    """Adjustment legs: dearest OTM strike with premium <= cap, plus its hedge."""
    rows = chain_rows(chain, side, spot)
    short = dearest_under_cap(rows, premium_cap)
    hedge = pick_hedge(rows, short, side)
    return short, hedge


# --------------------------------------------------------------------------
# Campaign model
# --------------------------------------------------------------------------
def open_shorts(c: dict) -> dict:
    """{side: leg} for open sold legs."""
    return {l["side"]: l for l in c["legs"] if l["role"] == "SHORT" and l["open"]}


def open_hedge(c: dict, pair_id: int):
    for l in c["legs"]:
        if l["role"] == "HEDGE" and l["open"] and l["pair_id"] == pair_id:
            return l
    return None


def leg_pnl(leg: dict, price: float, qty: int) -> float:
    return (leg["entry"] - price) * qty if leg["role"] == "SHORT" else (price - leg["entry"]) * qty


def open_pnl(b: Broker, c: dict) -> tuple[float, dict]:
    prices = {}
    total = 0.0
    for l in c["legs"]:
        if l["open"]:
            px = prices.get(l["symbol"])
            if px is None:
                px = b.ltp(l["symbol"])
                prices[l["symbol"]] = px
            total += leg_pnl(l, px, c["qty"])
    return total, prices


def add_pair(b: Broker, c: dict, side: str, short: dict, hedge: dict, why: str) -> int:
    """Buy hedge first, then sell short. Returns pair_id."""
    qty = c["qty"]
    pair_id = c["next_pair_id"]
    c["next_pair_id"] += 1
    h_oid, h_px = b.market_order(hedge["symbol"], "BUY", qty)
    try:
        s_oid, s_px = b.market_order(short["symbol"], "SELL", qty)
    except Exception as e:
        b.alert(f"short leg failed after hedge filled ({why}): {e}. Unwinding hedge.")
        b.market_order(hedge["symbol"], "SELL", qty)
        raise
    ts = now_ist().isoformat()
    c["legs"].append({"id": len(c["legs"]), "pair_id": pair_id, "side": side, "role": "HEDGE",
                      "symbol": hedge["symbol"], "strike": float(hedge["strike"]), "entry": h_px,
                      "orderid": h_oid, "open": True, "opened": ts})
    c["legs"].append({"id": len(c["legs"]), "pair_id": pair_id, "side": side, "role": "SHORT",
                      "symbol": short["symbol"], "strike": float(short["strike"]), "entry": s_px,
                      "ref": s_px, "orderid": s_oid, "open": True, "opened": ts})
    c["orders"] = c.get("orders", 0) + 2
    c["est_costs"] = c.get("est_costs", 0.0) + 2 * float(CONFIG["EST_COST_PER_ORDER"])
    log(f"{why}: sold {short['symbol']} @{s_px}, hedge {hedge['symbol']} @{h_px} (pair {pair_id})")
    return pair_id


def close_pair(b: Broker, c: dict, pair_id: int, why: str) -> float:
    """Close short first (removes risk), then hedge. Returns realized P&L of the pair."""
    qty = c["qty"]
    realized = 0.0
    legs = [l for l in c["legs"] if l["pair_id"] == pair_id and l["open"]]
    for role in ("SHORT", "HEDGE"):
        for l in legs:
            if l["role"] != role:
                continue
            action = "BUY" if role == "SHORT" else "SELL"
            _, px = b.market_order(l["symbol"], action, qty)
            pnl = leg_pnl(l, px, qty)
            l.update({"open": False, "exit": px, "closed": now_ist().isoformat(), "pnl": pnl, "close_reason": why})
            realized += pnl
            c["orders"] = c.get("orders", 0) + 1
            c["est_costs"] = c.get("est_costs", 0.0) + float(CONFIG["EST_COST_PER_ORDER"])
    c["booked_pnl"] = c.get("booked_pnl", 0.0) + realized
    log(f"{why}: closed pair {pair_id}, realized {realized:+.0f}, booked total {c['booked_pnl']:+.0f}")
    return realized


def close_all(b: Broker, c: dict, why: str) -> None:
    """Full exit: buy back ALL sold legs first, then sell ALL hedges (keeps hedges in place while any short is open)."""
    qty = c["qty"]
    realized = 0.0
    for role, action in (("SHORT", "BUY"), ("HEDGE", "SELL")):
        for l in c["legs"]:
            if l["open"] and l["role"] == role:
                _, px = b.market_order(l["symbol"], action, qty)
                pnl = leg_pnl(l, px, qty)
                l.update({"open": False, "exit": px, "closed": now_ist().isoformat(), "pnl": pnl, "close_reason": why})
                realized += pnl
                c["orders"] = c.get("orders", 0) + 1
                c["est_costs"] = c.get("est_costs", 0.0) + float(CONFIG["EST_COST_PER_ORDER"])
    c["booked_pnl"] = c.get("booked_pnl", 0.0) + realized
    log(f"{why}: closed all legs, realized {realized:+.0f}, booked total {c['booked_pnl']:+.0f}")
    finish(c, why, b)


def finish(c: dict, why: str, b: Broker) -> None:
    c.update({"status": "CLOSED", "closed": now_ist().isoformat(), "exit_reason": why,
              "final_pnl": c.get("booked_pnl", 0.0)})
    save_campaign(c)
    try:
        write_payoff(c, b.spot(), c["final_pnl"], note="(closed)")
    except Exception as e:
        log(f"payoff page on close skipped: {e}")
    archive_campaign(c)
    b.alert(f"CAMPAIGN CLOSED ({why}): final P&L {c['final_pnl']:+.0f}, {len(c.get('adjustments', []))} adjustments, "
            f"{c.get('orders', 0)} orders, est. costs {c.get('est_costs', 0):.0f}")


def reset_refs(c: dict, prices: dict) -> None:
    for l in c["legs"]:
        if l["role"] == "SHORT" and l["open"] and l["symbol"] in prices:
            l["ref"] = prices[l["symbol"]]


def check_iron_fly(c: dict) -> None:
    s = open_shorts(c)
    if "PE" in s and "CE" in s and s["PE"]["strike"] == s["CE"]["strike"]:
        if not c.get("iron_fly"):
            c["iron_fly"] = True
            log(f"IRON FLY formed at strike {s['PE']['strike']}: no further adjustments")


def settle_at_expiry(b: Broker, c: dict) -> None:
    """Mark open legs settled at intrinsic value from spot (cash-settled index options)."""
    spot = b.spot()
    realized = 0.0
    for l in c["legs"]:
        if l["open"]:
            px = intrinsic(l["side"], l["strike"], spot)
            pnl = leg_pnl(l, px, c["qty"])
            l.update({"open": False, "exit": px, "closed": now_ist().isoformat(), "pnl": pnl,
                      "close_reason": f"expiry settlement spot {spot:.2f}"})
            realized += pnl
    c["booked_pnl"] = c.get("booked_pnl", 0.0) + realized
    log(f"expiry settlement at spot {spot:.2f}: {realized:+.0f}")
    finish(c, f"expired (settled at spot {spot:.2f})", b)


# --------------------------------------------------------------------------
# Analytics for the page: Greeks, POP, trend chart
# --------------------------------------------------------------------------
def leg_greeks(b: Broker, c: dict) -> tuple[dict, dict]:
    """Per-symbol greeks from the option chain and the net position greeks (sign-adjusted, x qty)."""
    expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()
    chain = b.option_chain(expiry, with_greeks=True)
    by_symbol = {}
    for row in chain["chain"]:
        for k in ("ce", "pe"):
            leg = row.get(k)
            if leg and leg.get("symbol"):
                by_symbol[leg["symbol"]] = leg
    net = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    per = {}
    for l in c["legs"]:
        if not l["open"]:
            continue
        g = by_symbol.get(l["symbol"], {})
        sign = -1.0 if l["role"] == "SHORT" else 1.0
        per[l["symbol"]] = {k: g.get(k) for k in ("implied_volatility", "delta", "gamma", "theta", "vega")}
        for k in net:
            v = g.get(k)
            if v not in (None, ""):
                net[k] += sign * float(v) * c["qty"]
    return per, net


def years_to_expiry(c: dict) -> float:
    exp = datetime.strptime(c["expiry"], "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=IST)
    return max((exp - now_ist()).total_seconds(), 60.0) / (365.0 * 86400.0)


def probability_of_profit(c: dict, spot: float, iv_pct: float) -> float | None:
    """P(campaign P&L at expiry > 0) under a lognormal settle with sigma = IV, zero drift."""
    if not iv_pct or iv_pct <= 0:
        return None
    T = years_to_expiry(c)
    sig = iv_pct / 100.0 * math.sqrt(T)
    mu = math.log(spot) - 0.5 * sig * sig
    n, lo, hi = 801, spot * 0.75, spot * 1.25
    p_total = p_win = 0.0
    for i in range(n):
        x = lo + (hi - lo) * i / (n - 1)
        pdf = math.exp(-((math.log(x) - mu) ** 2) / (2 * sig * sig)) / (x * sig * math.sqrt(2 * math.pi))
        p_total += pdf
        if expiry_payoff(c, x) > 0:
            p_win += pdf
    return p_win / p_total * 100.0 if p_total > 0 else None


def to_4h(df1h: pd.DataFrame) -> pd.DataFrame:
    idx = pd.DatetimeIndex(df1h.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    df = df1h.copy(); df.index = idx
    minutes = idx.hour * 60 + idx.minute
    half = (minutes >= 13 * 60 + 15).astype(int)
    key = pd.Series(idx.date.astype(str), index=idx) + "-" + pd.Series(half, index=idx).astype(str)
    g = df.groupby(key.values, sort=True)
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "start": g.apply(lambda x: x.index.min())})
    out["key"] = out.index
    return out.sort_values("start").set_index("start")


def trend_chart_svg(b: Broker) -> str:
    """NIFTY 1h closes with Supertrend(10,3) on 1H, 4H and daily, as an inline SVG."""
    p, m = int(CONFIG["ST_PERIOD"]), float(CONFIG["ST_MULTIPLIER"])
    full1 = b.bars("1h", 60)
    df1 = full1.iloc[-120:] if len(full1) > 120 else full1
    st1, d1 = ta.supertrend(full1["high"], full1["low"], full1["close"], p, m)
    st1 = pd.Series(st1, index=full1.index) if not hasattr(st1, "iloc") else st1
    d1 = pd.Series(d1, index=full1.index) if not hasattr(d1, "iloc") else d1
    df4 = to_4h(full1)
    st4, d4 = ta.supertrend(df4["high"], df4["low"], df4["close"], p, m)
    st4 = pd.Series(st4, index=df4.index); d4 = pd.Series(d4, index=df4.index)
    key4 = dict(zip(df4["key"], zip(st4, d4)))
    dfd = b.daily()
    std, dd = ta.supertrend(dfd["high"], dfd["low"], dfd["close"], p, m)
    std = pd.Series(std, index=dfd.index); dd = pd.Series(dd, index=dfd.index)
    dmap = {ts.date(): (v, d) for ts, v, d in zip(dfd.index, std, dd)}
    ddates = sorted(dmap)

    idx = pd.DatetimeIndex(df1.index)
    idx = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    closes = df1["close"].to_numpy(dtype=float)
    s1 = [float(st1.loc[t]) if t in st1.index else float("nan") for t in df1.index]
    s4, sd = [], []
    for t in idx:
        half = 1 if (t.hour * 60 + t.minute) >= 13 * 60 + 15 else 0
        v4 = key4.get(f"{t.date()}-{half}")
        s4.append(float(v4[0]) if v4 else float("nan"))
        # daily ST known for this bar = last COMPLETED daily bar before this date
        prev = [d for d in ddates if d < t.date()]
        sd.append(float(dmap[prev[-1]][0]) if prev else float("nan"))
    vals = [v for v in list(closes) + s1 + s4 + sd if v == v]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.05 or 50
    lo, hi = lo - pad, hi + pad
    W, H, ML, MR, MT, MB = 900, 300, 60, 20, 24, 40
    n = len(closes)
    px = lambda i: ML + i / max(n - 1, 1) * (W - ML - MR)
    py = lambda y: MT + (hi - y) / (hi - lo) * (H - MT - MB)

    def path(series):
        out, pen = [], False
        for i, v in enumerate(series):
            if v != v:
                pen = False; continue
            out.append(f"{'L' if pen else 'M'}{px(i):.1f},{py(v):.1f}"); pen = True
        return " ".join(out)
    grid = ""
    for i in range(0, n, max(1, n // 6)):
        grid += f'<line x1="{px(i):.1f}" y1="{MT}" x2="{px(i):.1f}" y2="{H-MB}" stroke="#eee"/><text x="{px(i):.1f}" y="{H-MB+14}" font-size="10" text-anchor="middle">{idx[i]:%d-%b}</text>'
    for k in range(5):
        y = lo + (hi - lo) * k / 4
        grid += f'<line x1="{ML}" y1="{py(y):.1f}" x2="{W-MR}" y2="{py(y):.1f}" stroke="#eee"/><text x="{ML-6}" y="{py(y)+4:.1f}" font-size="10" text-anchor="end">{y:.0f}</text>'
    dirtxt = lambda d: "UP" if float(d) == -1.0 else "DOWN"
    legend = (f'<text x="{ML+6}" y="{MT-8}" font-size="12">'
              f'<tspan fill="#111">NIFTY 1h close</tspan>  <tspan fill="#f0ad4e">ST 1H ({dirtxt(d1.iloc[-1])})</tspan>  '
              f'<tspan fill="#9b59b6">ST 4H ({dirtxt(d4.iloc[-1])})</tspan>  <tspan fill="#0275d8">ST Daily ({dirtxt(dd.iloc[-1])})</tspan></text>')
    return (f'<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">{grid}{legend}'
            f'<path d="{path(closes)}" fill="none" stroke="#111" stroke-width="1.5"/>'
            f'<path d="{path(s1)}" fill="none" stroke="#f0ad4e" stroke-width="1.5"/>'
            f'<path d="{path(s4)}" fill="none" stroke="#9b59b6" stroke-width="1.5"/>'
            f'<path d="{path(sd)}" fill="none" stroke="#0275d8" stroke-width="1.5"/></svg>')


# --------------------------------------------------------------------------
# Payoff page (state_positional/payoff.html, auto-refreshing)
# --------------------------------------------------------------------------
def expiry_payoff(c: dict, spot_at_expiry: float) -> float:
    """Campaign P&L if NIFTY settles at spot_at_expiry: booked + every open leg at intrinsic."""
    total = c.get("booked_pnl", 0.0)
    for l in c["legs"]:
        if l["open"]:
            total += leg_pnl(l, intrinsic(l["side"], l["strike"], spot_at_expiry), c["qty"])
    return total



def oi_chart_svg(b: Broker, c: dict, spot: float) -> tuple[str, str]:
    """Open-interest bars per strike for the campaign expiry. Returns (svg, summary_html).
    Highest PE OI below spot = support, highest CE OI above spot = resistance (where option writers sit)."""
    expiry = date.fromisoformat(c["expiry"])
    r = b.c.optionchain(underlying=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                        expiry_date=f"{expiry:%d%b%y}".upper(), strike_count=int(CONFIG["OI_STRIKES"]))
    if not ok(r):
        raise RuntimeError(f"optionchain failed: {r}")
    rows = []
    for x in r["chain"]:
        k = float(x["strike"])
        ce = float((x.get("ce") or {}).get("oi") or 0); pe = float((x.get("pe") or {}).get("oi") or 0)
        rows.append((k, ce, pe))
    rows.sort()
    if not rows or max(max(ce, pe) for _, ce, pe in rows) <= 0:
        raise RuntimeError("no OI in chain")
    tot_ce, tot_pe = sum(ce for _, ce, _ in rows), sum(pe for _, _, pe in rows)
    pcr = tot_pe / tot_ce if tot_ce else 0
    below = [(pe, k) for k, _, pe in rows if k <= spot]; above = [(ce, k) for k, ce, _ in rows if k >= spot]
    sup = max(below)[1] if below else None; res = max(above)[1] if above else None
    top_pe = sorted(((pe, k) for k, _, pe in rows), reverse=True)[:3]
    top_ce = sorted(((ce, k) for k, ce, _ in rows), reverse=True)[:3]

    W, H, ML, MR, MT, MB = 900, 300, 70, 20, 30, 50
    n = len(rows); gw = (W - ML - MR) / n; bw = gw * 0.38
    mx = max(max(ce, pe) for _, ce, pe in rows)
    def py(v): return MT + (1 - v / mx) * (H - MT - MB)
    g = []
    for i in range(5):
        v = mx * i / 4
        g.append(f'<line x1="{ML}" y1="{py(v):.1f}" x2="{W-MR}" y2="{py(v):.1f}" stroke="#eee"/>'
                 f'<text x="{ML-6}" y="{py(v)+4:.1f}" font-size="11" text-anchor="end">{v/1e5:.1f}L</text>')
    my_strikes = {(l["strike"], l["side"], l["role"]) for l in c["legs"] if l["open"]}
    for i, (k, ce, pe) in enumerate(rows):
        x0 = ML + i * gw + gw / 2
        g.append(f'<rect x="{x0-bw:.1f}" y="{py(ce):.1f}" width="{bw:.1f}" height="{py(0)-py(ce):.1f}" fill="#d9534f" opacity="{1 if k == res else 0.55}"/>')
        g.append(f'<rect x="{x0:.1f}" y="{py(pe):.1f}" width="{bw:.1f}" height="{py(0)-py(pe):.1f}" fill="#5cb85c" opacity="{1 if k == sup else 0.55}"/>')
        if i % max(1, n // 12) == 0 or k in (sup, res):
            g.append(f'<text x="{x0:.1f}" y="{H-MB+14}" font-size="10" text-anchor="middle" fill="{"#000" if k in (sup, res) else "#666"}" font-weight="{"700" if k in (sup, res) else "400"}">{k:.0f}</text>')
        for (ks, side, role) in my_strikes:
            if ks == k:
                g.append(f'<text x="{x0:.1f}" y="{MT-4}" font-size="10" text-anchor="middle" fill="{"#d9534f" if role == "SHORT" else "#5cb85c"}">{role[0]}{side}</text>')
    # spot
    xs = ML + ((spot - rows[0][0]) / (rows[-1][0] - rows[0][0])) * (W - ML - MR - gw) + gw / 2 if rows[-1][0] > rows[0][0] else ML
    g.append(f'<line x1="{xs:.1f}" y1="{MT}" x2="{xs:.1f}" y2="{H-MB}" stroke="#0275d8" stroke-width="1.5"/><text x="{xs+3:.1f}" y="{MT+12}" font-size="11" fill="#0275d8">spot {spot:.0f}</text>')
    if sup is not None:
        g.append(f'<text x="{ML+4}" y="{H-MB+32}" font-size="12" fill="#2e7d32" font-weight="700">Support (max PE OI) {sup:.0f}</text>')
    if res is not None:
        g.append(f'<text x="{W-MR-4}" y="{H-MB+32}" font-size="12" fill="#c62828" font-weight="700" text-anchor="end">Resistance (max CE OI) {res:.0f}</text>')
    g.append(f'<text x="{W/2}" y="{H-MB+32}" font-size="12" text-anchor="middle">PCR {pcr:.2f}</text>')
    svg = f'<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">' + "".join(g) + "</svg>"
    summary = (f"<p style='font-size:13px'>Expiry {c['expiry']} · red = CE OI (resistance / call writers), green = PE OI (support / put writers) · "
               f"top PE OI: {', '.join(f'{k:.0f} ({v/1e5:.1f}L)' for v, k in top_pe)} · top CE OI: {', '.join(f'{k:.0f} ({v/1e5:.1f}L)' for v, k in top_ce)} · "
               f"PCR {pcr:.2f} ({'put-heavy, supportive' if pcr > 1.2 else 'call-heavy, capped' if pcr < 0.8 else 'balanced'})</p>")
    return svg, summary

def write_payoff(c: dict, spot: float, mark_pnl: float | None, prices: dict | None = None, note: str = "",
                 b: "Broker | None" = None) -> None:
    try:
        # --- analytics (each guarded; the page must render even if one fails) ---
        per_g, net_g, pop, chart, iv_used, oi_svg, oi_txt = {}, None, None, "", None, "", ""
        if b is not None and c["status"] == "OPEN":
            try:
                per_g, net_g = leg_greeks(b, c)
                ivs = [float(v["implied_volatility"]) for v in per_g.values() if v.get("implied_volatility") not in (None, "")]
                iv_used = sum(ivs) / len(ivs) if ivs else None
                pop = probability_of_profit(c, spot, iv_used) if iv_used else None
            except Exception as e:
                log(f"greeks/POP skipped: {e}")
            try:
                chart = trend_chart_svg(b)
            except Exception as e:
                log(f"trend chart skipped: {e}")
            try:
                oi_svg, oi_txt = oi_chart_svg(b, c, spot)
            except Exception as e:
                log(f"OI chart skipped: {e}")
        lo, hi = spot * 0.93, spot * 1.07
        xs = [lo + (hi - lo) * i / 200 for i in range(201)]
        ys = [expiry_payoff(c, x) for x in xs]
        ymin, ymax = min(ys), max(ys)
        pad = max(500.0, (ymax - ymin) * 0.12)
        y0, y1 = ymin - pad, ymax + pad
        W, H, ML, MR, MT, MB = 900, 460, 70, 20, 40, 60
        px = lambda x: ML + (x - lo) / (hi - lo) * (W - ML - MR)
        py = lambda y: MT + (y1 - y) / (y1 - y0) * (H - MT - MB)
        path = " ".join(f"{'M' if i == 0 else 'L'}{px(x):.1f},{py(y):.1f}" for i, (x, y) in enumerate(zip(xs, ys)))
        # breakevens
        bes = []
        for i in range(1, len(xs)):
            if (ys[i - 1] < 0 <= ys[i]) or (ys[i - 1] >= 0 > ys[i]):
                x0, x1_, ya, yb = xs[i - 1], xs[i], ys[i - 1], ys[i]
                bes.append(x0 + (x1_ - x0) * (0 - ya) / (yb - ya) if yb != ya else x0)
        # strikes
        marks = ""
        for l in c["legs"]:
            if l["open"]:
                col = "#d9534f" if l["role"] == "SHORT" else "#5cb85c"
                marks += (f'<line x1="{px(l["strike"]):.1f}" y1="{MT}" x2="{px(l["strike"]):.1f}" y2="{H-MB}" '
                          f'stroke="{col}" stroke-dasharray="4 3" opacity="0.7"/>'
                          f'<text x="{px(l["strike"])+3:.1f}" y="{MT+12 if l["role"]=="SHORT" else MT+26}" font-size="11" fill="{col}">'
                          f'{l["role"][0]} {l["side"]} {l["strike"]:.0f}</text>')
        # gridlines / ticks
        grid = ""
        for i in range(7):
            x = lo + (hi - lo) * i / 6
            grid += f'<line x1="{px(x):.1f}" y1="{MT}" x2="{px(x):.1f}" y2="{H-MB}" stroke="#eee"/><text x="{px(x):.1f}" y="{H-MB+16}" font-size="11" text-anchor="middle">{x:.0f}</text>'
        step = max(500, round((y1 - y0) / 6 / 500) * 500)
        yv = (int(y0 // step)) * step
        while yv <= y1:
            if y0 <= yv <= y1:
                grid += f'<line x1="{ML}" y1="{py(yv):.1f}" x2="{W-MR}" y2="{py(yv):.1f}" stroke="#eee"/><text x="{ML-6}" y="{py(yv)+4:.1f}" font-size="11" text-anchor="end">{yv:+.0f}</text>'
            yv += step
        zero = f'<line x1="{ML}" y1="{py(0):.1f}" x2="{W-MR}" y2="{py(0):.1f}" stroke="#333"/>' if y0 <= 0 <= y1 else ""
        spotline = f'<line x1="{px(spot):.1f}" y1="{MT}" x2="{px(spot):.1f}" y2="{H-MB}" stroke="#0275d8" stroke-width="1.5"/><text x="{px(spot)+3:.1f}" y="{H-MB-6}" font-size="11" fill="#0275d8">spot {spot:.0f}</text>'
        bes_txt = ", ".join(f"{x:.0f}" for x in bes) or "none in range"
        def gfmt(sym, k, nd=4):
            v = per_g.get(sym, {}).get(k)
            return "" if v in (None, "") else (f"{float(v):.2f}" if k in ("implied_volatility", "theta", "vega") else f"{float(v):.{nd}f}")
        legs_rows = "".join(
            f"<tr><td>{l['role']}</td><td>{l['side']}</td><td>{l['symbol']}</td><td>{l['strike']:.0f}</td><td>{l['entry']:.2f}</td>"
            f"<td>{(prices or {}).get(l['symbol'], '')}</td><td>{l.get('ref', ''):}</td>"
            f"<td>{gfmt(l['symbol'], 'implied_volatility')}</td><td>{gfmt(l['symbol'], 'delta')}</td><td>{gfmt(l['symbol'], 'gamma', 5)}</td>"
            f"<td>{gfmt(l['symbol'], 'theta')}</td><td>{gfmt(l['symbol'], 'vega')}</td></tr>"
            for l in c["legs"] if l["open"])
        net_txt = ("" if not net_g else
                   f"<p><b>Net position (x qty, sign-adjusted):</b> delta {net_g['delta']:+.1f} &nbsp; gamma {net_g['gamma']:+.4f} &nbsp; "
                   f"theta {net_g['theta']:+.0f}/day &nbsp; vega {net_g['vega']:+.0f}"
                   + (f" &nbsp; | &nbsp; IV used for POP {iv_used:.1f}%" if iv_used else "") + "</p>")
        pop_txt = f"{pop:.0f}%" if pop is not None else "n/a"
        closed_rows = "".join(
            f"<tr><td>{l['role']}</td><td>{l['side']}</td><td>{l['symbol']}</td><td>{l['entry']:.2f}</td><td>{l.get('exit') if l.get('exit') is not None else ''}</td>"
            f"<td>{l.get('pnl', 0):+.0f}</td><td>{str(l.get('closed', ''))[:16]}</td></tr>"
            for l in c["legs"] if not l["open"])
        adj_rows = "".join(f"<li>{a['time'][:16]} rule {a['rule']}: {a}</li>" for a in c.get("adjustments", []))
        mark = f"{mark_pnl:+.0f}" if mark_pnl is not None else "n/a"
        status = c["status"] + (f" ({c.get('exit_reason')})" if c["status"] == "CLOSED" else "")
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<title>{STRATEGY_TAG} payoff</title>
<style>body{{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:20px;color:#222}} table{{border-collapse:collapse;font-size:13px}} td,th{{border:1px solid #ddd;padding:4px 8px}} .k{{display:inline-block;margin-right:28px}} .k b{{font-size:18px}}</style></head>
<body><h2>{STRATEGY_TAG} — campaign payoff at expiry {c['expiry']}</h2>
<div><span class="k">Status<br><b>{status}</b></span><span class="k">Mark-to-market P&amp;L<br><b>{mark}</b></span>
<span class="k">Booked<br><b>{c.get('booked_pnl', 0):+.0f}</b></span><span class="k">Max profit (range)<br><b>{ymax:+.0f}</b></span>
<span class="k">Max loss (range)<br><b>{ymin:+.0f}</b></span><span class="k">Breakevens<br><b>{bes_txt}</b></span>
<span class="k">POP at expiry<br><b>{pop_txt}</b></span>
<span class="k">Adjustments<br><b>{len(c.get('adjustments', []))}{' · IRON FLY' if c.get('iron_fly') else ''}</b></span></div>
<p style="color:#666;font-size:12px">Updated {now_ist():%d-%b %H:%M:%S} IST {note}. Curve = P&amp;L if NIFTY settles at that level at expiry (booked legs included). Target {('+%.0f' % (CONFIG['TARGET_PNL_PER_LOT']*CONFIG['LOTS'])) if CONFIG['TARGET_PNL_PER_LOT'] > 0 else 'none (hold to expiry)'} / stop {('-%.0f' % (CONFIG['MAX_LOSS_PER_LOT']*CONFIG['LOTS'])) if CONFIG['MAX_LOSS_PER_LOT'] > 0 else 'none'}. Page refreshes every minute.</p>
<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">{grid}{zero}{marks}
<path d="{path}" fill="none" stroke="#111" stroke-width="2"/>{spotline}
<text x="{W/2}" y="{H-8}" font-size="12" text-anchor="middle">NIFTY at expiry</text></svg>
<h3>Open legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Strike</th><th>Entry</th><th>LTP</th><th>Ref</th><th>IV %</th><th>Delta</th><th>Gamma</th><th>Theta</th><th>Vega</th></tr>{legs_rows}</table>
{net_txt}
<h3>Open interest by strike — support / resistance</h3>{oi_txt}{oi_svg or '<p style="color:#888">OI unavailable</p>'}
<h3>NIFTY with Supertrend(10,3) on 1H, 4H and daily</h3>{chart or '<p style="color:#888">chart unavailable</p>'}
<h3>Closed legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>Closed</th></tr>{closed_rows or '<tr><td colspan=7>none</td></tr>'}</table>
<h3>Adjustments</h3><ul>{adj_rows or '<li>none</li>'}</ul></body></html>"""
        (state_dir() / "payoff.html").write_text(html)
    except Exception as e:  # the page must never break trading
        log(f"payoff page failed: {e}")


# --------------------------------------------------------------------------
# Entry
# --------------------------------------------------------------------------
def evaluate_entry(b: Broker) -> dict:
    daily = b.daily()
    prev = daily.iloc[-1]
    pdh, pdl, pclose = float(prev["high"]), float(prev["low"]), float(prev["close"])
    log(f"previous day bar {daily.index[-1]}: H={pdh:.2f} L={pdl:.2f} C={pclose:.2f}")

    signal, dirs = b.multi_tf_signal(daily)
    log(f"Supertrend directions: {dirs}")
    if signal is None:
        return {"trade": False, "reason": f"timeframes disagree {dirs}"}
    side = "PE" if signal == "BUY" else "CE"

    q = b.spot_quote()
    spot = float(q["ltp"])
    day_open = float(q.get("open") or spot)
    gap = (day_open - pclose) / pclose * 100.0
    log(f"open {day_open:.2f} vs prev close {pclose:.2f}: gap {gap:+.2f}%")
    if abs(gap) > float(CONFIG["MAX_GAP_PCT"]):
        return {"trade": False, "reason": f"gap open {gap:+.2f}% (> {CONFIG['MAX_GAP_PCT']}%)"}

    move = (spot - pclose) / pclose * 100.0
    against = -move if signal == "BUY" else move
    log(f"spot {spot:.2f}: {move:+.2f}% vs prev close ({'against' if against > 0 else 'with'} signal)")
    if against > float(CONFIG["MAX_ADVERSE_MOVE_PCT"]):
        return {"trade": False, "reason": f"spot moved {against:.2f}% against {signal}"}

    v = b.breakout_today(side, pdh, pdl)
    if v:
        return {"trade": False, "reason": f"breakout filter: {v}"}
    return {"trade": True, "signal": signal, "side": side, "spot": spot, "dirs": dirs}


def enter(b: Broker) -> dict | None:
    ev = evaluate_entry(b)
    if not ev["trade"]:
        log(f"NO ENTRY today: {ev['reason']}")
        b.alert(f"no entry: {ev['reason']}")
        return None
    expiry, dte = b.nearest_expiry()
    cap = CONFIG["PREMIUM_PER_DTE"] * dte
    log(f"signal={ev['signal']} -> sell {ev['side']}; expiry={expiry} DTE={dte} premium cap={cap:.0f}")
    chain = b.option_chain(expiry, with_greeks=float(CONFIG["TARGET_DELTA"]) > 0)
    spot = float(chain.get("underlying_ltp") or ev["spot"])
    short, hedge = entry_legs(chain, ev["side"], cap, spot)
    lot = int(short.get("lotsize") or 0)
    if lot <= 0:
        raise RuntimeError("lotsize missing in chain")
    c = {"status": "OPEN", "entered": now_ist().isoformat(), "expiry": str(expiry), "dte": dte,
         "signal": ev["signal"], "side_initial": ev["side"], "lot": lot, "qty": lot * int(CONFIG["LOTS"]),
         "legs": [], "next_pair_id": 1, "booked_pnl": 0.0, "adjustments": [], "orders": 0,
         "est_costs": 0.0, "iron_fly": False}
    add_pair(b, c, ev["side"], short, hedge, "ENTRY")
    if b.dry:
        log("dry run: campaign not saved")
        return None
    save_campaign(c)
    write_payoff(c, spot, None, note="(entry)", b=b)
    s = open_shorts(c)[ev["side"]]
    h = open_hedge(c, s["pair_id"])
    b.alert(f"ENTERED {ev['signal']} (NRML, exp {expiry}): sold {s['symbol']} @{s['entry']}, hedge {h['symbol']} @{h['entry']}, qty {c['qty']}")
    return c


# --------------------------------------------------------------------------
# Adjustments
# --------------------------------------------------------------------------
def adjust(b: Broker, c: dict, prices: dict) -> bool:
    """Apply at most one adjustment per call. Returns True if something was done."""
    if c.get("iron_fly"):
        return False
    if CONFIG["ADJUST_ON_EXPIRY_DAY"] != "1" and str(today_ist()) == c["expiry"]:
        return False
    shorts = open_shorts(c)
    expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()

    # Rule 2: a sold leg doubled and the other side is empty -> sell the other side
    for side, leg in shorts.items():
        px = prices[leg["symbol"]]
        other = "CE" if side == "PE" else "PE"
        if px >= leg["ref"] * float(CONFIG["DOUBLE_RATIO"]) and other not in shorts:
            cap = px * float(CONFIG["NEW_SIDE_PREMIUM_RATIO"])
            chain = b.option_chain(expiry)
            spot = float(chain.get("underlying_ltp") or b.spot())
            try:
                short, hedge = side_legs(chain, other, cap, spot)
            except RuntimeError as e:
                log(f"rule 2 wanted to sell {other} (cap {cap:.2f}) but: {e}")
                return False
            add_pair(b, c, other, short, hedge, f"ADJ rule2: {leg['symbol']} {px} >= 2x ref {leg['ref']}")
            c["adjustments"].append({"time": now_ist().isoformat(), "rule": 2, "trigger": leg["symbol"],
                                     "trigger_px": px, "ref": leg["ref"], "sold": short["symbol"], "sold_px": short["ltp"],
                                     "hedge": hedge["symbol"]})
            opnl2, prices2 = open_pnl(b, c)
            reset_refs(c, prices2)
            check_iron_fly(c)
            save_campaign(c)
            write_payoff(c, spot, c.get("booked_pnl", 0.0) + opnl2, prices2, note="(after rule 2)", b=b)
            b.alert(f"ADJUSTED (rule 2): {leg['symbol']} doubled to {px}; sold {short['symbol']} @{short['ltp']} with hedge {hedge['symbol']}")
            return True
        if px >= leg["ref"] * float(CONFIG["DOUBLE_RATIO"]) and other in shorts:
            log(f"rule 2 trigger on {leg['symbol']} ({px} >= 2x {leg['ref']}) but {other} side already sold: no action")

    # Rule 3: both sides sold, one leg decayed -> roll it closer
    if "PE" in shorts and "CE" in shorts:
        for side, leg in shorts.items():
            other = "CE" if side == "PE" else "PE"
            px, opx = prices[leg["symbol"]], prices[shorts[other]["symbol"]]
            dropped = (1 - px / leg["entry"]) * 100.0
            if dropped > float(CONFIG["DECAY_DROP_PCT"]) and px <= opx * float(CONFIG["DECAY_VS_OTHER_RATIO"]):
                cap = opx * float(CONFIG["ROLL_PREMIUM_RATIO"])
                chain = b.option_chain(expiry)
                spot = float(chain.get("underlying_ltp") or b.spot())
                try:
                    short, hedge = side_legs(chain, side, cap, spot)
                except RuntimeError as e:
                    log(f"rule 3 wanted to roll {side} (cap {cap:.2f}) but: {e}")
                    return False
                if short["symbol"] == leg["symbol"]:
                    log(f"rule 3: best roll for {side} is the same strike {leg['strike']}; no action")
                    return False
                realized = close_pair(b, c, leg["pair_id"], f"ADJ rule3: {leg['symbol']} {px} fell {dropped:.0f}% and <= half of {other}")
                add_pair(b, c, side, short, hedge, f"ADJ rule3 roll {side}")
                c["adjustments"].append({"time": now_ist().isoformat(), "rule": 3, "closed": leg["symbol"],
                                         "closed_px": px, "realized": realized, "sold": short["symbol"],
                                         "sold_px": short["ltp"], "hedge": hedge["symbol"]})
                opnl2, prices2 = open_pnl(b, c)
                reset_refs(c, prices2)
                check_iron_fly(c)
                save_campaign(c)
                write_payoff(c, spot, c.get("booked_pnl", 0.0) + opnl2, prices2, note="(after rule 3)", b=b)
                b.alert(f"ADJUSTED (rule 3): booked {leg['symbol']} ({realized:+.0f}); sold {short['symbol']} @{short['ltp']} with hedge {hedge['symbol']}"
                        + (" -> IRON FLY, no more adjustments" if c.get("iron_fly") else ""))
                return True
    return False


# --------------------------------------------------------------------------
# Monitoring loop
# --------------------------------------------------------------------------
def reconcile(b: Broker, c: dict) -> bool:
    good = True
    for l in c["legs"]:
        if not l["open"]:
            continue
        q = b.position_qty(l["symbol"])
        want = -c["qty"] if l["role"] == "SHORT" else c["qty"]
        if q != want:
            good = False
            log(f"reconcile MISMATCH {l['symbol']}: broker {q}, expected {want}")
    log("reconcile: " + ("OK" if good else "MISMATCH"))
    return good


def manage(b: Broker, c: dict) -> None:
    """Runs until the campaign closes or the market closes for the day."""
    target = float(CONFIG["TARGET_PNL_PER_LOT"]) * int(CONFIG["LOTS"])
    max_loss = float(CONFIG["MAX_LOSS_PER_LOT"]) * int(CONFIG["LOTS"])
    expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()
    close_t = today_at(CONFIG["MARKET_CLOSE"])
    settle_t = today_at(CONFIG["EXPIRY_SETTLE_TIME"])
    last_log = 0.0
    while c["status"] == "OPEN":
        now = now_ist()
        if now > close_t:
            log("market closed; campaign stays open overnight")
            return
        try:
            opnl, prices = open_pnl(b, c)
        except Exception as e:
            log(f"quote error, retrying: {e}")
            time.sleep(10)
            continue
        total = c.get("booked_pnl", 0.0) + opnl
        if time.time() - last_log > 300:
            legs = ", ".join(f"{l['symbol']}:{prices[l['symbol']]}" for l in c["legs"] if l["open"])
            log(f"P&L {total:+.0f} (booked {c.get('booked_pnl', 0):+.0f}, open {opnl:+.0f}) [{legs}] "
                f"adj={len(c['adjustments'])} fly={c.get('iron_fly', False)}")
            last_log = time.time()
            try:
                write_payoff(c, b.spot(), total, prices, b=b)
            except Exception as e:
                log(f"payoff refresh skipped: {e}")
        if target > 0 and total >= target:
            close_all(b, c, f"target hit P&L {total:+.0f}")
            return
        if max_loss > 0 and total <= -max_loss:
            close_all(b, c, f"max loss hit P&L {total:+.0f}")
            return
        if today_ist() == expiry and now >= settle_t:
            settle_at_expiry(b, c)
            return
        try:
            if adjust(b, c, prices):
                continue
        except Exception as e:
            b.alert(f"adjustment failed: {e}. Check broker positions; monitoring continues.")
            save_campaign(c)
        time.sleep(int(CONFIG["POLL_SECONDS"]))


def main() -> int:
    log(f"starting {STRATEGY_TAG} | " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k != "STATE_DIR"))
    b = Broker()
    c = load_campaign()

    if c and c["status"] == "OPEN":
        expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()
        if today_ist() > expiry:
            # script was not running at settlement time; close the record using the last known prices
            log("campaign expiry has passed while not running; marking settled from last snapshot")
            spot_unknown = True
            for l in c["legs"]:
                if l["open"]:
                    l.update({"open": False, "exit": None, "closed": now_ist().isoformat(), "pnl": 0.0,
                              "close_reason": "expired while script not running - P&L unknown, check broker"})
            finish(c, "expired while not running (P&L from broker statement)", b)
            c = None
        else:
            log(f"resuming campaign from {c['entered']} (expiry {c['expiry']}, {len(c['adjustments'])} adjustments)")
            if not reconcile(b, c):
                b.alert("position mismatch on resume; not acting. Fix positions or delete state_positional/campaign.json.")
                return 2
            manage(b, c)
            return 0

    # flat: wait for entry time, evaluate once
    entry_at, latest = today_at(CONFIG["ENTRY_TIME"]), today_at(CONFIG["ENTRY_LATEST"])
    if now_ist() > latest:
        log(f"past ENTRY_LATEST {CONFIG['ENTRY_LATEST']} and no open campaign; nothing to do today")
        return 0
    while now_ist() < entry_at:
        time.sleep(min(30, max(1, (entry_at - now_ist()).total_seconds())))
    try:
        c = enter(b)
    except Exception as e:
        b.alert(f"entry failed: {e}")
        return 1
    if c is None:
        return 0
    manage(b, c)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("interrupted; positions (if any) remain open at the broker; state file kept")
        sys.exit(130)
