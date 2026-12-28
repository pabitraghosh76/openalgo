"""
NIFTY Supertrend Credit Spread  -  OpenAlgo hosted strategy
============================================================

Rules (v3, 2026-11-09):
  1. Trading window 10:45 - 13:45 IST. Entry evaluated once at ENTRY_TIME (10:45);
     exit of the whole spread at 13:45 or when P&L >= 310 per lot, whichever first.
  2. Signal: Supertrend(10, 3) on COMPLETED bars of 1 Day, 1 Hour and 30 Min must all
     agree. BUY -> sell PE (bull put spread). SELL -> sell CE (bear call spread).
     Any disagreement = no trade today.
  3. Short strike: two candidates - (a) the dearest OTM strike whose premium is
     <= 11 x DTE (trading days to expiry, expiry day = 1), (b) the strike whose
     |delta| is closest to 0.17 - and the one with the LOWER premium is sold.
     On expiry day (or any day with DTE < MIN_DTE = 2) the NEXT expiry is used.
     Hedge: further-OTM strike priced <= half the sold premium (HEDGE_MAX_RATIO
     = 0.5); dearest qualifying strike.
  4. Breakout filter at entry: no completed 5-min or 15-min candle today may have
     closed below the previous day's LOW (PE short) / above the previous day's HIGH
     (CE short). Else no trade.
  5. Adverse-move filter: if NIFTY spot at entry time has moved more than 0.7 %
     against the Supertrend direction versus the previous day's close, no trade.
  6. No adjustments (ADJUST_TRIGGER_RATIO = 0). No stop-loss (MAX_LOSS_PER_LOT = 0).

Everything that could change lives in CONFIG and can be overridden with an
environment variable of the same name. Credentials come from OPENALGO_API_KEY /
OPENALGO_HOST (supplied by the OpenAlgo strategy host, or exported manually).

Run in OpenAlgo Analyzer Mode until the sandbox results are understood.
"""

import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from openalgo import api, ta

IST = ZoneInfo("Asia/Kolkata")

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
CONFIG = {
    "UNDERLYING": "NIFTY",
    "INDEX_EXCHANGE": "NSE_INDEX",
    "OPTION_EXCHANGE": "NFO",
    "PRODUCT": "MIS",              # intraday; exit is always same day
    "LOTS": 1,
    # signal
    "ST_PERIOD": 10,
    "ST_MULTIPLIER": 3.0,
    "CONFIRM_INTERVALS": "1h,30m", # intraday Supertrends that must agree with daily
    "HISTORY_DAYS": 120,           # calendar days of daily bars
    "INTRADAY_HISTORY_DAYS": 20,   # calendar days of 1h/30m bars (enough for ST warm-up)
    # entry filters
    "BREAKOUT_INTERVALS": "5m,15m",
    "MAX_ADVERSE_MOVE_PCT": 0.7,   # spot vs prev close, against the signal
    # strikes
    "PREMIUM_PER_DTE": 11.0,       # premium cap = 11 x DTE
    "PREMIUM_MODE": "MAX",         # MAX = dearest strike with premium <= cap; NEAREST = closest to cap (either side)
    "TARGET_DELTA": 0.17,          # second candidate: strike with |delta| closest to this; 0 = disabled
    "MIN_DTE": 2,                  # never trade an expiry with fewer trading days left
    "HEDGE_MAX_RATIO": 0.5,        # hedge price <= sold premium x this (0.5 = at most half the sold premium)
    "HEDGE_MIN_RATIO": 0.0,        # optional floor; 0 = none
    # timing
    "ENTRY_TIME": "10:45",
    "ENTRY_LATEST": "11:15",       # if the host starts late, no entry after this
    "EXIT_TIME": "13:45",
    # exits
    "TARGET_PNL_PER_LOT": 310.0,
    "MAX_LOSS_PER_LOT": 0,         # 0 = disabled
    "ADJUST_TRIGGER_RATIO": 0.0,   # 0 = adjustments disabled
    "ADJUST_ACTION": "ROLL",
    "MAX_ADJUSTMENTS": 1,
    # plumbing
    "POLL_SECONDS": 5,
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 40,
    "STATE_DIR": str(Path.home() / "options-trader" / "strategies" / "state"),
    "TELEGRAM_USER": "pabitra",    # OpenAlgo login id; blank = no Telegram alerts
    "DRY_RUN": "0",                # "1" = evaluate everything, place no orders, save no state
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

STRATEGY_TAG = os.environ.get("STRATEGY_NAME", "NIFTY_ST_SPREAD")

INTERVAL_MINUTES = {"1m": 1, "3m": 3, "5m": 5, "10m": 10, "15m": 15, "30m": 30, "1h": 60}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
def now_ist() -> datetime:
    return datetime.now(IST)


def log(msg: str) -> None:
    print(f"{now_ist():%Y-%m-%d %H:%M:%S} | {msg}", flush=True)


def today_at(s: str) -> datetime:
    h, m = (int(x) for x in s.split(":"))
    return now_ist().replace(hour=h, minute=m, second=0, microsecond=0)


def state_path() -> Path:
    d = Path(CONFIG["STATE_DIR"])
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{date.today():%Y-%m-%d}.json"


def load_state() -> dict | None:
    p = state_path()
    return json.loads(p.read_text()) if p.exists() else None


def save_state(state: dict) -> None:
    state["updated"] = now_ist().isoformat()
    state_path().write_text(json.dumps(state, indent=2))


def ok(resp) -> bool:
    return isinstance(resp, dict) and resp.get("status") == "success"


def st_direction(df, period: int, mult: float) -> str:
    """'BUY' (uptrend) or 'SELL' (downtrend) from the last bar of df."""
    _, direction = ta.supertrend(df["high"], df["low"], df["close"], period, mult)
    d = float(direction.iloc[-1] if hasattr(direction, "iloc") else direction[-1])
    if d == -1.0:
        return "BUY"
    if d == 1.0:
        return "SELL"
    raise RuntimeError("Supertrend direction undefined")


def completed_only(df, interval: str):
    """Drop the last bar if it is still forming (bar start + interval > now)."""
    if len(df) == 0:
        return df
    last = df.index[-1]
    last = last.to_pydatetime() if hasattr(last, "to_pydatetime") else last
    if last.tzinfo is None:
        last = last.replace(tzinfo=IST)
    if interval == "D":
        if last.date() >= date.today():
            return df.iloc[:-1]
        return df
    minutes = INTERVAL_MINUTES.get(interval, 0)
    if last + timedelta(minutes=minutes) > now_ist():
        return df.iloc[:-1]
    return df


class Broker:
    """Thin wrapper over the OpenAlgo SDK with the checks we need."""

    def __init__(self):
        key = os.environ.get("OPENALGO_API_KEY") or os.environ.get("OPENALGO_APIKEY")
        host = os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000")
        if not key:
            raise SystemExit("OPENALGO_API_KEY not set (the host supplies it; for standalone runs export it)")
        self.c = api(api_key=key, host=host)
        self.dry = CONFIG["DRY_RUN"] == "1"

    # ---- market data --------------------------------------------------
    def bars(self, interval: str, days: int, end: date | None = None):
        end = end or date.today()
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

    def multi_tf_signal(self, daily_df) -> tuple[str | None, dict]:
        """Returns (signal or None, {interval: direction})."""
        p, m = CONFIG["ST_PERIOD"], CONFIG["ST_MULTIPLIER"]
        dirs = {"D": st_direction(daily_df, p, m)}
        for iv in [x.strip() for x in CONFIG["CONFIRM_INTERVALS"].split(",") if x.strip()]:
            df = self.bars(iv, CONFIG["INTRADAY_HISTORY_DAYS"])
            if len(df) < p + 5:
                raise RuntimeError(f"only {len(df)} {iv} bars")
            dirs[iv] = st_direction(df, p, m)
            log(f"Supertrend {iv}: last bar {df.index[-1]} close={df['close'].iloc[-1]:.2f} -> {dirs[iv]}")
        agree = len(set(dirs.values())) == 1
        return (dirs["D"] if agree else None), dirs

    def spot(self) -> float:
        r = self.c.quotes(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"index quote failed: {r}")
        return float(r["data"]["ltp"])

    def breakout_today(self, side: str, pdh: float, pdl: float) -> str | None:
        """Return a description of the first violating candle, or None if clean."""
        for iv in [x.strip() for x in CONFIG["BREAKOUT_INTERVALS"].split(",") if x.strip()]:
            df = self.bars(iv, 0)                 # start = end = today
            df = df[[ts.date() == date.today() for ts in df.index]] if len(df) else df
            for ts, row in df.iterrows():
                c = float(row["close"])
                if side == "PE" and c < pdl:
                    return f"{iv} candle {ts} closed {c:.2f} < prev day low {pdl:.2f}"
                if side == "CE" and c > pdh:
                    return f"{iv} candle {ts} closed {c:.2f} > prev day high {pdh:.2f}"
            log(f"breakout check {iv}: {len(df)} completed candles today, none violated")
        return None

    def nearest_expiry(self) -> tuple[date, int]:
        r = self.c.expiry(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["OPTION_EXCHANGE"], instrumenttype="options")
        if not ok(r):
            raise RuntimeError(f"expiry failed: {r}")
        dates = sorted(datetime.strptime(s, "%d-%b-%y").date() for s in r["data"])
        for d in dates:
            if d < date.today():
                continue
            dte = self.trading_days_to(d)
            if dte >= int(CONFIG["MIN_DTE"]):
                return d, dte
            log(f"skipping expiry {d} (DTE {dte} < MIN_DTE {CONFIG['MIN_DTE']})")
        raise RuntimeError("no expiry satisfies MIN_DTE")

    def trading_days_to(self, expiry: date) -> int:
        holidays = set()
        for yr in {date.today().year, expiry.year}:
            r = self.c.holidays(year=yr)
            if ok(r):
                for h in r["data"]:
                    if h.get("holiday_type") == "TRADING_HOLIDAY" and "NFO" in h.get("closed_exchanges", []):
                        holidays.add(datetime.strptime(h["date"], "%Y-%m-%d").date())
        n, d = 0, date.today()
        while d <= expiry:
            if d.weekday() < 5 and d not in holidays:
                n += 1
            d += timedelta(days=1)
        return max(n, 1)

    def option_chain(self, expiry: date) -> dict:
        exp = f"{expiry:%d%b%y}".upper()
        r = self.c.optionchain(underlying=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                               expiry_date=exp, strike_count=CONFIG["CHAIN_STRIKE_COUNT"],
                               with_greeks=float(CONFIG["TARGET_DELTA"]) > 0)
        if not ok(r):
            raise RuntimeError(f"optionchain failed: {r}")
        return r

    def ltp(self, symbol: str) -> float:
        r = self.c.quotes(symbol=symbol, exchange=CONFIG["OPTION_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"quotes failed for {symbol}: {r}")
        return float(r["data"]["ltp"])

    # ---- orders -------------------------------------------------------
    def market_order(self, symbol: str, action: str, qty: int) -> tuple[str, float]:
        """Place a MARKET order and wait for the fill. Returns (orderid, avg_price)."""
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
            except Exception as e:  # alerts must never kill the strategy
                log(f"telegram failed: {e}")


# --------------------------------------------------------------------------
# Strategy steps
# --------------------------------------------------------------------------
def select_legs(chain: dict, side: str, target_premium: float) -> tuple[dict, dict]:
    """side = 'PE' or 'CE'. Returns (short_leg, hedge_leg) dicts from the chain."""
    atm = float(chain["atm_strike"])
    key = side.lower()
    rows = []
    for row in chain["chain"]:
        leg = row.get(key)
        if not leg or not leg.get("ltp"):
            continue
        strike = float(row["strike"])
        if (strike <= atm) if side == "PE" else (strike >= atm):
            rows.append({"strike": strike, **leg})
    if not rows:
        raise RuntimeError("no OTM strikes with quotes in chain")

    # candidate (a): premium rule
    if str(CONFIG["PREMIUM_MODE"]).upper() == "MAX":
        under = [r for r in rows if float(r["ltp"]) <= target_premium]
        if not under:
            raise RuntimeError(f"no OTM strike with premium <= {target_premium:.2f}")
        by_premium = max(under, key=lambda r: float(r["ltp"]))
    else:
        by_premium = min(rows, key=lambda r: abs(float(r["ltp"]) - target_premium))
    short = by_premium
    log(f"candidate by premium (cap {target_premium:.0f}): {by_premium['symbol']} ltp={by_premium['ltp']} "
        f"delta={by_premium.get('delta')}")

    # candidate (b): delta rule - whichever candidate has the LOWER premium wins
    tgt_delta = float(CONFIG["TARGET_DELTA"])
    if tgt_delta > 0:
        with_delta = [r for r in rows if r.get("delta") not in (None, "")]
        if with_delta:
            by_delta = min(with_delta, key=lambda r: abs(abs(float(r["delta"])) - tgt_delta))
            log(f"candidate by delta ({tgt_delta}): {by_delta['symbol']} ltp={by_delta['ltp']} delta={by_delta['delta']}")
            if float(by_delta["ltp"]) < float(by_premium["ltp"]):
                short = by_delta
        else:
            log("WARNING: chain has no delta values; using premium candidate only")
    log(f"chosen short: {short['symbol']} ltp={short['ltp']}")
    short_px = float(short["ltp"])
    hi = short_px * float(CONFIG["HEDGE_MAX_RATIO"])
    lo = short_px * float(CONFIG["HEDGE_MIN_RATIO"])

    further = [r for r in rows if (r["strike"] < short["strike"] if side == "PE" else r["strike"] > short["strike"])]
    candidates = [r for r in further if lo <= float(r["ltp"]) <= hi and float(r["ltp"]) < short_px]
    if not candidates:
        raise RuntimeError(f"no hedge priced in [{lo:.2f}, {hi:.2f}] beyond strike {short['strike']}")
    hedge = max(candidates, key=lambda r: float(r["ltp"]))  # dearest allowed = tightest max loss
    return short, hedge


def evaluate_entry(b: Broker) -> dict:
    """Run every filter. Returns a dict with 'trade': bool and the reasons/inputs."""
    daily = b.daily()
    prev = daily.iloc[-1]
    pdh, pdl, pclose = float(prev["high"]), float(prev["low"]), float(prev["close"])
    log(f"previous day bar {daily.index[-1]}: H={pdh:.2f} L={pdl:.2f} C={pclose:.2f}")

    signal, dirs = b.multi_tf_signal(daily)
    log(f"Supertrend directions: {dirs}")
    if signal is None:
        return {"trade": False, "reason": f"timeframes disagree {dirs}", "dirs": dirs}
    side = "PE" if signal == "BUY" else "CE"

    spot = b.spot()
    move_pct = (spot - pclose) / pclose * 100.0
    against = -move_pct if signal == "BUY" else move_pct
    log(f"spot {spot:.2f} vs prev close {pclose:.2f}: {move_pct:+.2f}% ({'against' if against > 0 else 'with'} signal)")
    if against > float(CONFIG["MAX_ADVERSE_MOVE_PCT"]):
        return {"trade": False, "reason": f"spot moved {against:.2f}% against {signal} (> {CONFIG['MAX_ADVERSE_MOVE_PCT']}%)",
                "dirs": dirs, "spot": spot}

    violation = b.breakout_today(side, pdh, pdl)
    if violation:
        return {"trade": False, "reason": f"breakout filter: {violation}", "dirs": dirs, "spot": spot}

    return {"trade": True, "signal": signal, "side": side, "dirs": dirs, "spot": spot,
            "pdh": pdh, "pdl": pdl, "pclose": pclose}


def enter(b: Broker) -> dict | None:
    ev = evaluate_entry(b)
    if not ev["trade"]:
        log(f"NO TRADE today: {ev['reason']}")
        if not b.dry:
            save_state({"date": str(date.today()), "status": "SKIPPED", "reason": ev["reason"], "dirs": ev.get("dirs")})
        b.alert(f"no trade: {ev['reason']}")
        return None
    signal, side = ev["signal"], ev["side"]
    expiry, dte = b.nearest_expiry()
    target = CONFIG["PREMIUM_PER_DTE"] * dte
    log(f"signal={signal} -> sell {side}; expiry={expiry} DTE={dte} premium cap={target:.0f} ({CONFIG['PREMIUM_MODE']})")
    return place_spread(b, signal, side, expiry, dte, target, booked_pnl=0.0, adjustments=0)


def place_spread(b: Broker, signal: str, side: str, expiry: date, dte: int, target: float,
                 booked_pnl: float, adjustments: int) -> dict:
    chain = b.option_chain(expiry)
    log(f"underlying={chain.get('underlying_ltp')} atm={chain.get('atm_strike')}")
    short, hedge = select_legs(chain, side, target)
    lot = int(short.get("lotsize") or 0)
    if lot <= 0:
        raise RuntimeError("lotsize missing in chain")
    qty = lot * int(CONFIG["LOTS"])
    width = abs(float(short["strike"]) - float(hedge["strike"]))
    credit_pts = float(short["ltp"]) - float(hedge["ltp"])
    log(f"SHORT {short['symbol']} ltp={short['ltp']}  HEDGE {hedge['symbol']} ltp={hedge['ltp']}  qty={qty} (lot={lot})  "
        f"width={width:.0f} credit={credit_pts:.2f}pts (~{credit_pts*qty:.0f}) max loss ~{(width-credit_pts)*qty:.0f}")

    # hedge first (never naked), then the short leg
    h_oid, h_px = b.market_order(hedge["symbol"], "BUY", qty)
    try:
        s_oid, s_px = b.market_order(short["symbol"], "SELL", qty)
    except Exception as e:
        b.alert(f"short leg failed after hedge filled: {e}. Unwinding hedge.")
        b.market_order(hedge["symbol"], "SELL", qty)
        raise

    state = {
        "date": str(date.today()), "status": "OPEN", "signal": signal, "side": side,
        "expiry": str(expiry), "dte": dte, "target_premium": target, "qty": qty, "lot": lot,
        "short": {"symbol": short["symbol"], "strike": short["strike"], "entry": s_px, "orderid": s_oid},
        "hedge": {"symbol": hedge["symbol"], "strike": hedge["strike"], "entry": h_px, "orderid": h_oid},
        "entered": now_ist().isoformat(),
        "booked_pnl": booked_pnl, "adjustments": adjustments,
    }
    if b.dry:
        state["status"] = "DRY"
        log("dry run: state not saved")
    else:
        save_state(state)
    b.alert(f"ENTERED {signal}: sold {short['symbol']} @{s_px}, bought {hedge['symbol']} @{h_px}, "
            f"qty {qty}, net credit {(s_px - h_px) * qty:.0f}")
    return state


def spread_pnl(b: Broker, st: dict) -> tuple[float, float, float]:
    s_ltp = b.ltp(st["short"]["symbol"])
    h_ltp = b.ltp(st["hedge"]["symbol"])
    per_unit = (st["short"]["entry"] - s_ltp) + (h_ltp - st["hedge"]["entry"])
    return per_unit * st["lot"], s_ltp, h_ltp


def exit_spread(b: Broker, st: dict, reason: str) -> None:
    qty = st["qty"]
    _, s_px = b.market_order(st["short"]["symbol"], "BUY", qty)     # short first: removes the risk
    _, h_px = b.market_order(st["hedge"]["symbol"], "SELL", qty)
    realized = ((st["short"]["entry"] - s_px) + (h_px - st["hedge"]["entry"])) * qty
    total = float(st.get("booked_pnl", 0.0)) + realized
    st.update({"status": "CLOSED", "exit_reason": reason, "exited": now_ist().isoformat(),
               "short_exit": s_px, "hedge_exit": h_px, "realized_pnl": realized, "day_pnl": total})
    save_state(st)
    b.alert(f"EXITED ({reason}): this spread {realized:+.0f}, day total {total:+.0f} for {qty} qty")


def roll(b: Broker, st: dict, reason: str) -> dict | None:
    """Close the current spread and re-enter the same side further OTM (only if adjustments enabled)."""
    exit_spread(b, st, f"adjustment: {reason}")
    booked = float(st.get("day_pnl", st.get("realized_pnl", 0.0)))
    n = int(st.get("adjustments", 0)) + 1
    expiry = datetime.strptime(st["expiry"], "%Y-%m-%d").date()
    try:
        new_st = place_spread(b, st["signal"], st["side"], expiry, int(st["dte"]),
                              float(st["target_premium"]), booked_pnl=booked, adjustments=n)
    except Exception as e:
        b.alert(f"roll re-entry failed: {e}. Day closed with booked P&L {booked:+.0f}.")
        return None
    new_st["previous_spreads"] = st.get("previous_spreads", []) + [{
        k: st.get(k) for k in ("short", "hedge", "entered", "exited", "exit_reason",
                               "short_exit", "hedge_exit", "realized_pnl")}]
    save_state(new_st)
    b.alert(f"ROLLED ({n}/{CONFIG['MAX_ADJUSTMENTS']}): new short {new_st['short']['symbol']} "
            f"@{new_st['short']['entry']}, hedge {new_st['hedge']['symbol']} @{new_st['hedge']['entry']}")
    return new_st


def monitor(b: Broker, st: dict) -> None:
    exit_at = today_at(CONFIG["EXIT_TIME"])
    target = float(CONFIG["TARGET_PNL_PER_LOT"]) * int(CONFIG["LOTS"])
    max_loss = float(CONFIG["MAX_LOSS_PER_LOT"]) * int(CONFIG["LOTS"])
    trig = float(CONFIG["ADJUST_TRIGGER_RATIO"])
    last_log = 0.0
    while True:
        now = now_ist()
        try:
            per_lot_pnl, s_ltp, h_ltp = spread_pnl(b, st)
            open_pnl = per_lot_pnl * int(CONFIG["LOTS"])
        except Exception as e:
            log(f"quote error, retrying: {e}")
            time.sleep(CONFIG["POLL_SECONDS"])
            continue
        booked = float(st.get("booked_pnl", 0.0))
        pnl = booked + open_pnl
        if time.time() - last_log > 60:
            log(f"day P&L {pnl:+.0f} (open {open_pnl:+.0f}, booked {booked:+.0f}; short {s_ltp}, hedge {h_ltp}); "
                f"exit at {CONFIG['EXIT_TIME']} or P&L >= {target:.0f}")
            last_log = time.time()
        if now >= exit_at:
            return exit_spread(b, st, f"time exit {CONFIG['EXIT_TIME']} P&L {pnl:+.0f}")
        if pnl >= target:
            return exit_spread(b, st, f"target hit P&L {pnl:+.0f}")
        if max_loss > 0 and pnl <= -max_loss:
            return exit_spread(b, st, f"max loss hit P&L {pnl:+.0f}")
        if trig > 0 and s_ltp >= st["short"]["entry"] * trig:
            reason = f"short {st['short']['symbol']} LTP {s_ltp} >= {trig}x entry {st['short']['entry']}"
            if int(st.get("adjustments", 0)) >= int(CONFIG["MAX_ADJUSTMENTS"]) or CONFIG["ADJUST_ACTION"].upper() == "EXIT":
                return exit_spread(b, st, f"adjustment limit/exit: {reason}")
            new_st = roll(b, st, reason)
            if new_st is None:
                return
            st = new_st
            continue
        time.sleep(CONFIG["POLL_SECONDS"])


def reconcile(b: Broker, st: dict) -> bool:
    """On resume, make sure the broker still shows our two legs."""
    s_q = b.position_qty(st["short"]["symbol"])
    h_q = b.position_qty(st["hedge"]["symbol"])
    good = s_q == -st["qty"] and h_q == st["qty"]
    log(f"reconcile: short qty {s_q} (expect {-st['qty']}), hedge qty {h_q} (expect {st['qty']}) -> {'OK' if good else 'MISMATCH'}")
    return good


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main() -> int:
    log(f"starting {STRATEGY_TAG} | config: " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k != "STATE_DIR"))
    b = Broker()
    st = load_state()

    if st and st.get("status") in ("CLOSED", "SKIPPED"):
        log(f"today already {st['status'].lower()} ({st.get('exit_reason') or st.get('reason')}); nothing to do")
        return 0

    if st and st.get("status") == "OPEN":
        log("resuming an open spread from state file")
        if not reconcile(b, st):
            b.alert("position mismatch on resume; not trading automatically. Check broker positions.")
            return 2
        monitor(b, st)
        return 0

    entry_at, latest = today_at(CONFIG["ENTRY_TIME"]), today_at(CONFIG["ENTRY_LATEST"])
    if now_ist() > latest:
        log(f"past ENTRY_LATEST {CONFIG['ENTRY_LATEST']}; no entry today")
        return 0
    while now_ist() < entry_at:
        time.sleep(min(30, max(1, (entry_at - now_ist()).total_seconds())))

    try:
        st = enter(b)
    except Exception as e:
        b.alert(f"entry failed: {e}")
        return 1
    if st is None:
        return 0
    if b.dry:
        log("dry run complete; not monitoring")
        return 0
    monitor(b, st)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("interrupted; positions (if any) are still open at the broker")
        sys.exit(130)
