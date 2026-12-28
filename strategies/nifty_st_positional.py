"""
Index Supertrend Positional Credit Spread with adjustments (v2.6.2)  -  OpenAlgo hosted strategy
===============================================================================================
One campaign at a time across NIFTY (weekly expiry, NFO) and SENSEX (weekly expiry, BFO).

Entry day  : the trading day BEFORE an index's weekly expiry (normally Monday for NIFTY, Wednesday
             for SENSEX). Never on an expiry day. Skipped when the hold would span a weekend or a
             holiday (calendar gap to expiry > MAX_CALENDAR_DAYS_TO_EXPIRY). Skipped while any
             campaign is open. Friday is normally flat.
Catch-up   : on NIFTY's expiry day, when no campaign is open and no NIFTY campaign was taken for that
             expiry (its entry day was skipped or its filters never passed), the coming SENSEX expiry is
             entered that same day instead of waiting for the day before it, provided that expiry is at most
             CATCHUP_MAX_CALENDAR_DAYS (3) away. All entry filters apply. One campaign per expiry: an expiry
             that already had a campaign is not entered again.
Entry      : from ENTRY_TIME (10:15) the filters are re-checked every POLL_SECONDS (5 s) until
             ENTRY_LATEST (14:30); the first time they all pass, the position is opened:
  - Supertrend(10,3) on completed 1H bars of THAT index gives the side (BUY -> sell PE, SELL -> sell CE).
    TREND_INTERVALS ("D,1h,15m") must all point the same way, and each must have held its direction
    for at least its TREND_MIN_BARS ("1,1,1") completed candles, i.e. plain agreement of the daily, 1H
    and 15M trends at the moment of entry. The 30M check (v2.5.1) and the 1H two-candle rule (v2.5.2)
    were dropped. The daily trend is back (v2.5)
    so that a 1H move against the daily trend is not traded. The 4H line is chart-only.
  - spot not moved > 0.7 % against the signal vs previous close
  - no gap open > 0.75 % (today's open vs previous close)
  - breakout check (a completed candle today closed beyond the previous day's low (PE) / high (CE)):
    OFF since v2.5.4. Set BREAKOUT_INTERVALS to "5m,15m" to switch it back on.
  - short strike: the OTM strike with |delta| <= TARGET_DELTA (0.22) closest to it, on a strike that is
    a multiple of SELL_STRIKE_MULTIPLE (100), premium >= the index's minimum
  - hedge: ALWAYS the strike exactly HEDGE_GAP further out (NIFTY 100 points, SENSEX 300), for the
    entry and for every adjustment leg on either side. Gap x lot size is the most a side can lose
    (NIFTY 100 x 65 = 6,500; SENSEX 300 x 20 = 6,000), less the credit collected
  - hedge is bought first, then the short is sold (reverse order on exit)

Management, checked every POLL_SECONDS (5 s) on campaign P&L = booked (closed legs) + open legs:
  1. STOP: only for campaigns whose worst case at expiry is worse than STRUCTURAL_MAX_LOSS_PER_LOT
     (6500) x lots (older, wider spreads). For those: P&L <= -MAX_LOSS_PER_LOT (4000) x lots on
     CONFIRM_CHECKS (2) consecutive checks -> exit all. Campaigns built with the fixed hedge gap are
     capped by their structure and have no stop: adjustments only add credit and lower the worst case.
  2. TWO-SIDED PROFIT EXIT: once any adjustment has happened (both sides sold), exit all when
     P&L >= CONDOR_EXIT_PNL_PER_LOT (500) x lots + CONDOR_EXIT_BUFFER.
  3. Rule 2: a sold leg's price >= DOUBLE_RATIO (2.0) x its reference on CONFIRM_CHECKS consecutive checks (1.6 was tried in v2.6 and reverted)
     AND the opposite side has no sold leg -> sell the opposite side with its hedge HEDGE_GAP further
     out. Strike: find the dearest OTM strike with premium <= 75 % of the losing leg's price; if it
     is not a multiple of SELL_STRIKE_MULTIPLE (or is under the minimum premium), round to the next
     such strike TOWARDS the money (higher premium). The rounded strike must stay OTM, must not cross
     the other sold strike, and its premium must be <= NEW_SIDE_MAX_RATIO (1.0) x the doubled leg.
  4. Rule 3 (decayed; only when both sides are sold): a sold leg has dropped > 65 % from its entry
     and is <= 50 % of the other side's sold price -> book it and its hedge, sell a new leg on the
     same side with premium <= 80 % of the other side's sold price, with a new hedge. Not after
     ROLL_CUTOFF_EXPIRY_DAY (14:00) on expiry day.
  5. After any adjustment every sold leg's reference price resets to its current price.
  6. When both sold strikes are equal (iron fly) no further adjustments; rules 1-2 still apply.
  7. Otherwise held to expiry: at EXPIRY_SETTLE_TIME on expiry day open legs are settled at intrinsic
     value from the index spot and the campaign closes (cash-settled, no orders).
  8. Never more than one sold leg per side; hedges always travel with their sold leg.
  9. TARGET_PNL_PER_LOT (1000): un-adjusted (one-sided) campaigns exit all at this P&L per lot; 0 = off.

Page: STATE_DIR/payoff.html (auto-refresh PAGE_REFRESH_SECONDS): payoff curve, P&L, margin (broker
calculator + funds), Greeks, POP, OI support/resistance, 5-minute candles with 1H/4H/daily Supertrend.
State: STATE_DIR/campaign.json while open (archived on close); a restart resumes and reconciles
against the broker position book before acting.
DRY_RUN=1 evaluates and prints, places nothing, saves nothing. With DRY_RUN=1, FORCE_INDEX=SENSEX
(or NIFTY) evaluates that index today regardless of the calendar (for testing data access).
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

# The strategy host allows a limited number of threads for the whole user account.
# Maths libraries start extra threads when loaded and fail if none are free, so
# keep each of them to a single thread. Must be set before pandas/numpy load.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS",
           "NUMEXPR_NUM_THREADS", "NUMBA_NUM_THREADS"):
    os.environ[_v] = "1"

import pandas as pd
from openalgo import api, ta

IST = ZoneInfo("Asia/Kolkata")

# --------------------------------------------------------------------------
# Configuration (override any key with an environment variable of the same name)
# --------------------------------------------------------------------------
CONFIG = {
    "INDEXES": "NIFTY,SENSEX",     # indexes traded, in priority order (see INDEX_TABLE)
    "UNDERLYING": "NIFTY",         # set at run time by use_index()
    "INDEX_EXCHANGE": "NSE_INDEX", # set at run time
    "OPTION_EXCHANGE": "NFO",      # set at run time
    "FORCE_INDEX": "",             # DRY_RUN only: evaluate this index today regardless of the calendar
    "PRODUCT": "NRML",             # positional: carried overnight
    "LOTS": 1,
    # entry signal & filters (same as intraday v3.4)
    "ST_PERIOD": 10,
    "ST_MULTIPLIER": 3.0,
    "TREND_INTERVALS": "D,1h,15m",  # timeframes whose Supertrend must all agree; the first one gives the side
    "TREND_MIN_BARS": "1,1,1",     # completed candles each of those must have held its direction (same order)
    "CATCHUP": "1",                # "1" = on CATCHUP_AFTER's expiry day with no campaign taken for it, enter CATCHUP_INDEX early
    "CATCHUP_AFTER": "NIFTY",
    "CATCHUP_INDEX": "SENSEX",
    "CATCHUP_MAX_CALENDAR_DAYS": 3,   # the early entry is allowed only if that expiry is at most this many days away
    "HISTORY_DAYS": 120,
    "INTRADAY_HISTORY_DAYS": 20,
    "BREAKOUT_INTERVALS": "",      # "" = breakout check off; "5m,15m" = the old check
    "MAX_ADVERSE_MOVE_PCT": 0.7,
    "MAX_GAP_PCT": 0.75,           # no entry if |today's open - prev close| > this
    "TARGET_DELTA": 0.22,          # sell the OTM strike with |delta| <= this, closest to it
    "SELL_STRIKE_MULTIPLE": 100.0, # sold strikes (entry and adjustments) must be a multiple of this
    "ENTRY_SESSIONS_BEFORE_EXPIRY": 1,   # enter only this many trading days before expiry
    "MAX_CALENDAR_DAYS_TO_EXPIRY": 1,    # skip if the hold would span a weekend / holiday
    "HEDGE_GAP": 100.0,            # set at run time from the per-index values below
    "HEDGE_GAP_NIFTY": 100.0,      # hedge strike = sold strike -/+ this, for every leg (x lot 65 = 6,500)
    "HEDGE_GAP_SENSEX": 300.0,     # x lot 20 = 6,000
    "STRUCTURAL_MAX_LOSS_PER_LOT": 6500.0,  # the stop below applies only if the worst case exceeds this
    "MIN_SHORT_PREMIUM": 5.0,      # set at run time from the per-index values below
    "MIN_SHORT_PREMIUM_NIFTY": 5.0,
    "MIN_SHORT_PREMIUM_SENSEX": 16.0,
    "ENTRY_TIME": "10:15",
    "ENTRY_LATEST": "14:30",       # filters are re-checked every POLL_SECONDS between these times
    # management
    "TARGET_PNL_PER_LOT": 1000.0,  # un-adjusted (one-sided) campaigns: exit all at this P&L per lot; 0 = hold to expiry
    "MAX_LOSS_PER_LOT": 4000.0,    # stop per lot, used only when the structure does not cap the loss (see above)
    "CONDOR_EXIT_PNL_PER_LOT": 500.0,  # once adjusted (two-sided): exit all at this P&L per lot; 0 = off
    "CONDOR_EXIT_BUFFER": 0.0,     # extra rupees (total) added to that trigger, to absorb exit slippage
    "CONFIRM_CHECKS": 2,           # stop and rule 2 must hold on this many consecutive checks
    "ROLL_CUTOFF_EXPIRY_DAY": "14:00",  # no rule-3 rolls after this time on expiry day
    "DOUBLE_RATIO": 2.0,           # rule 2 trigger: sold leg >= this x its reference (1.6 = earlier adjustment)
    "NEW_SIDE_PREMIUM_RATIO": 0.75,# rule 2: ideal new leg premium <= this x the losing leg's price
    "NEW_SIDE_MAX_RATIO": 1.0,     # rule 2: after rounding to a strike multiple, premium <= this x doubled leg price
    "DECAY_DROP_PCT": 65.0,        # rule 3 trigger: leg fell > this % from its entry
    "DECAY_VS_OTHER_RATIO": 0.5,   # rule 3 trigger: leg <= this x other side's sold price
    "ROLL_PREMIUM_RATIO": 0.8,     # rule 3: new leg premium <= this x other side's sold price
    "ADJUST_ON_EXPIRY_DAY": "1",   # "0" = freeze adjustments on expiry day (rules 1-2 still apply)
    "MARKET_OPEN": "09:16",
    "MARKET_CLOSE": "15:29",
    "EXPIRY_SETTLE_TIME": "15:29",
    "POLL_SECONDS": 5,             # price / stop / exit / adjustment checks
    "PAGE_REFRESH_SECONDS": 5,     # browser auto-refresh of payoff.html
    "PAGE_HEAVY_SECONDS": 60,      # Greeks / OI / margin on the page are refreshed this often
    "CHART_CANDLES": 150,          # 5-minute candles on the page (150 = two sessions)
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 40,
    "CHAIN_TABLE_SECONDS": 300,    # option chain table on the payoff page is refreshed this often
    "CHAIN_TABLE_STRIKES": 10,     # strikes each side of ATM in that table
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
INDEX_TABLE = {
    "NIFTY":  {"index_exchange": "NSE_INDEX", "option_exchange": "NFO"},
    "SENSEX": {"index_exchange": "BSE_INDEX", "option_exchange": "BFO"},
}


def use_index(name: str) -> None:
    """Point every data / order call at this index."""
    name = name.strip().upper()
    if name not in INDEX_TABLE:
        raise SystemExit(f"unknown index {name}; known: {list(INDEX_TABLE)}")
    CONFIG["UNDERLYING"] = name
    CONFIG["INDEX_EXCHANGE"] = INDEX_TABLE[name]["index_exchange"]
    CONFIG["OPTION_EXCHANGE"] = INDEX_TABLE[name]["option_exchange"]
    CONFIG["MIN_SHORT_PREMIUM"] = float(CONFIG.get(f"MIN_SHORT_PREMIUM_{name}", CONFIG["MIN_SHORT_PREMIUM"]))
    CONFIG["HEDGE_GAP"] = float(CONFIG.get(f"HEDGE_GAP_{name}", CONFIG["HEDGE_GAP"]))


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


_LAST_ONCE = [None]


def log_once(msg: str, key: str | None = None) -> None:
    """Log a message that would otherwise repeat on every 5-second check only when it (or its key) changes."""
    k = key or msg
    if k != _LAST_ONCE[0]:
        _LAST_ONCE[0] = k
        log(msg)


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
                        "booked_pnl", "final_pnl", "est_costs", "iron_fly", "underlying"])
        w.writerow([c["entered"], c["closed"], c["expiry"], c["signal"], c.get("exit_reason"),
                    len(c.get("adjustments", [])), c.get("orders", 0), f"{c.get('booked_pnl', 0):.0f}",
                    f"{c.get('final_pnl', 0):.0f}", f"{c.get('est_costs', 0):.0f}", c.get("iron_fly", False),
                    c.get("underlying", "NIFTY")])
    campaign_path().unlink(missing_ok=True)


_DAILY_NOTED: set = set()      # indexes for which the "daily candles built from 1h" note was logged


def st_direction(df, period: int, mult: float) -> str:
    _, direction = ta.supertrend(df["high"], df["low"], df["close"], period, mult)
    d = float(direction.iloc[-1] if hasattr(direction, "iloc") else direction[-1])
    if d == -1.0:
        return "BUY"
    if d == 1.0:
        return "SELL"
    raise RuntimeError("Supertrend direction undefined")


def st_held(df, period: int, mult: float) -> int:
    """How many of the latest completed candles the Supertrend has pointed the current way."""
    _, direction = ta.supertrend(df["high"], df["low"], df["close"], period, mult)
    vals = [float(x) for x in (direction.values if hasattr(direction, "values") else direction)]
    n = 0
    for v in reversed(vals):
        if v != vals[-1]:
            break
        n += 1
    return n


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
        self._bars_cache = {}
        self._holidays = {}

    # ---- market data ----
    def bars(self, interval: str, days: int):
        """Completed candles. Cached until the next 5-minute boundary (+20 s for the broker to publish),
        so 5-second checks do not hammer the history service: candles cannot change in between."""
        bucket = int((time.time() - 20) // 300)
        key = (CONFIG["UNDERLYING"], interval, days)
        hit = self._bars_cache.get(key)
        if hit and hit[0] == bucket:
            return hit[1]
        end = today_ist()
        start = end - timedelta(days=days)
        df = self.c.history(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                            interval=interval, start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns"):
            if hit:                      # keep serving the last good candles on a broker hiccup
                log(f"history {interval} failed, using cached candles: {str(df)[:120]}")
                return hit[1]
            raise RuntimeError(f"history {interval} failed: {df}")
        df = completed_only(df, interval)
        self._bars_cache[key] = (bucket, df)
        return df

    def daily(self):
        """Completed daily candles (used for the previous day's high / low / close and the chart's daily
        Supertrend). When the broker's daily history is too short (Shoonya returned 3 bars for SENSEX)
        they are built from the 1-hour candles instead."""
        need, und, why = int(CONFIG["ST_PERIOD"]) + 5, CONFIG["UNDERLYING"], ""
        try:
            df = self.bars("D", CONFIG["HISTORY_DAYS"])
        except Exception as e:
            df, why = None, f" ({str(e)[:80]})"
        if df is not None and len(df) >= need:
            return df
        have = 0 if df is None else len(df)
        built = None
        try:
            h = self.bars("1h", 60)
            idx = _ist_index(h)
            keep = [t.date() < today_ist() for t in idx]
            h, days = h[keep], [t.date() for t, k in zip(idx, keep) if k]
            if len(h):
                built = h.groupby(days).agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                built.index = pd.DatetimeIndex([datetime(d.year, d.month, d.day) for d in built.index])
        except Exception as e:
            why += f" (1h fallback failed: {str(e)[:80]})"
        pick = built if built is not None and len(built) > have else df
        if pick is None or len(pick) < 1:
            raise RuntimeError(f"no completed daily candle for {und}: broker daily history gave {have} bars{why}")
        age = (today_ist() - pd.Timestamp(pick.index[-1]).date()).days
        if age > 5:
            raise RuntimeError(f"latest daily candle for {und} is {age} days old ({pick.index[-1]})")
        if pick is built and und not in _DAILY_NOTED:
            _DAILY_NOTED.add(und)
            log(f"{und}: broker daily history has only {have} bars{why}; using {len(built)} daily candles "
                f"built from 1h candles")
        return pick

    def multi_tf_signal(self, daily_df):
        """Direction on every TREND_INTERVALS timeframe. A signal only when they all agree and each has
        held its direction for its TREND_MIN_BARS completed candles. Returns (signal|None, dirs, why)."""
        p, m = CONFIG["ST_PERIOD"], CONFIG["ST_MULTIPLIER"]
        ivs = [x.strip() for x in CONFIG["TREND_INTERVALS"].split(",") if x.strip()] or ["1h"]
        mins = [int(float(x)) for x in str(CONFIG["TREND_MIN_BARS"]).split(",") if x.strip()] or [1]
        mins = (mins + [1] * len(ivs))[:len(ivs)]
        dirs, held = {}, {}
        for iv in ivs:
            df = daily_df if iv.upper() == "D" else self.bars(iv, CONFIG["INTRADAY_HISTORY_DAYS"])
            if len(df) < p + 5:
                raise RuntimeError(f"only {len(df)} {iv} bars")
            dirs[iv] = st_direction(df, p, m)
            held[iv] = st_held(df, p, m)
        main = dirs[ivs[0]]
        against = [iv for iv in ivs[1:] if dirs[iv] != main]
        if against:
            return None, dirs, f"{ivs[0]} Supertrend is {main} but {', '.join(against)} disagree(s)"
        fresh = [f"{iv} turned {main} {held[iv]} candle(s) ago (needs {n})" for iv, n in zip(ivs, mins) if held[iv] < n]
        if fresh:
            return None, dirs, "trend too fresh: " + "; ".join(fresh)
        return main, dirs, "held " + ", ".join(f"{iv} {held[iv]}" for iv in ivs) + " candles"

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
        """(expiry date, trading sessions from today to expiry INCLUSIVE) for the nearest expiry >= today.
        Sessions = 1 on expiry day itself, 2 on the trading day before."""
        r = self.c.expiry(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["OPTION_EXCHANGE"], instrumenttype="options")
        if not ok(r):
            raise RuntimeError(f"expiry failed: {r}")
        dates = sorted(datetime.strptime(s, "%d-%b-%y").date() for s in r["data"])
        for d in dates:
            if d >= today_ist():
                return d, self.trading_days_to(d)
        raise RuntimeError("no upcoming expiry")

    def trading_days_to(self, expiry: date) -> int:
        holidays = set()
        ex = CONFIG["OPTION_EXCHANGE"]
        for yr in {today_ist().year, expiry.year}:
            if yr not in self._holidays:
                r = self.c.holidays(year=yr)
                self._holidays[yr] = r["data"] if ok(r) else []
            for h in self._holidays[yr]:
                if h.get("holiday_type") == "TRADING_HOLIDAY" and ex in h.get("closed_exchanges", []):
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

    def margin_required(self, c: dict) -> float | None:
        """Broker margin calculator for the open legs as one basket (includes the hedge benefit)."""
        pos = [{"symbol": l["symbol"], "exchange": c.get("option_exchange", CONFIG["OPTION_EXCHANGE"]),
                "action": "SELL" if l["role"] == "SHORT" else "BUY", "product": CONFIG["PRODUCT"],
                "pricetype": "MARKET", "quantity": str(c["qty"])}
               for l in sorted(c["legs"], key=lambda x: x["role"] != "SHORT") if l["open"]]
        if not pos:
            return None
        r = self.c.margin(positions=pos)
        if not ok(r):
            raise RuntimeError(f"margin failed: {r}")
        return float(r["data"].get("total_margin_required") or 0)

    def funds(self) -> dict:
        r = self.c.funds()
        if not ok(r):
            raise RuntimeError(f"funds failed: {r}")
        return r["data"]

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


def on_multiple(strike: float) -> bool:
    m = float(CONFIG["SELL_STRIKE_MULTIPLE"])
    return m <= 0 or abs(strike / m - round(strike / m)) < 1e-9


def pick_hedge(rows: list[dict], short: dict, side: str) -> dict:
    """The hedge is always exactly HEDGE_GAP further out than the sold strike."""
    gap = float(CONFIG["HEDGE_GAP"])
    want = short["strike"] - gap if side == "PE" else short["strike"] + gap
    for r in rows:
        if abs(r["strike"] - want) < 1e-6 and float(r["ltp"]) > 0:
            return r
    raise RuntimeError(f"no quote for the hedge strike {want:.0f} ({gap:.0f} beyond {short['strike']:.0f})")


def dearest_under_cap(rows: list[dict], cap: float) -> dict:
    cands = [r for r in rows if on_multiple(r["strike"])
             and float(CONFIG["MIN_SHORT_PREMIUM"]) <= float(r["ltp"]) <= cap]
    if not cands:
        raise RuntimeError(f"no strike (multiple of {CONFIG['SELL_STRIKE_MULTIPLE']:.0f}) with premium in "
                           f"[{CONFIG['MIN_SHORT_PREMIUM']}, {cap:.2f}]")
    return max(cands, key=lambda r: float(r["ltp"]))


def entry_legs(chain: dict, side: str, spot: float):
    """Entry: the OTM strike with |delta| <= TARGET_DELTA closest to it (premium >= minimum), plus its hedge."""
    rows = chain_rows(chain, side, spot)
    tgt = float(CONFIG["TARGET_DELTA"])
    floor = float(CONFIG["MIN_SHORT_PREMIUM"])
    with_delta = [r for r in rows if r.get("delta") not in (None, "")]
    if not with_delta:
        raise RuntimeError("option chain has no deltas")
    cands = [r for r in with_delta if on_multiple(r["strike"])
             and 0 < abs(float(r["delta"])) <= tgt and float(r["ltp"]) >= floor]
    if not cands:
        raise RuntimeError(f"no {side} strike (multiple of {CONFIG['SELL_STRIKE_MULTIPLE']:.0f}) with |delta| <= {tgt} "
                           f"and premium >= {floor}")
    short = max(cands, key=lambda r: abs(float(r["delta"])))
    log(f"short by delta (<= {tgt}): {short['symbol']} ltp={short['ltp']} delta={short['delta']}")
    hedge = pick_hedge(rows, short, side)
    return short, hedge


def rounded_towards_money(rows: list[dict], cap: float, max_premium: float) -> dict:
    """Rule 2 strike. Ideal = dearest strike (any multiple) with premium <= cap. If the ideal is not on
    a SELL_STRIKE_MULTIPLE strike, or is under the minimum premium, take the next allowed strike
    towards the money (the cheapest one whose premium is >= the ideal's), up to max_premium."""
    floor = float(CONFIG["MIN_SHORT_PREMIUM"])
    under = [float(r["ltp"]) for r in rows if 0 < float(r["ltp"]) <= cap]
    ideal = max(under) if under else 0.0
    cands = [r for r in rows if on_multiple(r["strike"])
             and max(floor, ideal) <= float(r["ltp"]) <= max_premium]
    if not cands:
        raise RuntimeError(f"no strike (multiple of {CONFIG['SELL_STRIKE_MULTIPLE']:.0f}) with premium in "
                           f"[{max(floor, ideal):.2f}, {max_premium:.2f}]")
    pick = min(cands, key=lambda r: float(r["ltp"]))
    if float(pick["ltp"]) > cap:
        log(f"rule 2 strike rounded towards the money: {pick['symbol']} ltp={pick['ltp']} "
            f"(ideal premium <= {cap:.2f}, limit {max_premium:.2f})")
    return pick


def side_legs(chain: dict, side: str, premium_cap: float, spot: float, other_short_strike: float | None = None,
              round_up_to: float | None = None):
    """Adjustment legs: dearest OTM strike with premium <= cap, plus its hedge. With round_up_to
    (rule 2) the strike is rounded towards the money to a strike multiple, premium <= round_up_to.
    The new sold strike never crosses the other side's sold strike (a CE is never sold below the
    sold PE strike, a PE never above the sold CE strike): the furthest the sides can converge is the
    same strike, i.e. an iron fly. Crossing would create a zone where both spreads lose together."""
    rows = chain_rows(chain, side, spot)
    if other_short_strike is not None:
        rows = [r for r in rows if (r["strike"] >= other_short_strike if side == "CE" else r["strike"] <= other_short_strike)]
        if not rows:
            raise RuntimeError(f"no {side} strike on the right side of the other sold strike {other_short_strike:.0f}")
    if round_up_to is not None:
        short = rounded_towards_money(rows, premium_cap, max(premium_cap, round_up_to))
    else:
        short = dearest_under_cap(rows, premium_cap)
    hedge = pick_hedge(chain_rows(chain, side, spot), short, side)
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


def _ist_index(df) -> pd.DatetimeIndex:
    idx = pd.DatetimeIndex(df.index)
    return idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)


def _supertrend(df) -> tuple[list, list]:
    st, d = ta.supertrend(df["high"], df["low"], df["close"], int(CONFIG["ST_PERIOD"]), float(CONFIG["ST_MULTIPLIER"]))
    return [float(x) for x in list(st)], [float(x) for x in list(d)]


_CHART = {"key": None, "data": None}


def _chart_data(b: Broker) -> dict:
    """5-minute candles with the 1H / 4H / daily Supertrend value in force at each candle.
    Recomputed only when a new 5-minute candle is available (the bars are cached the same way)."""
    key = (CONFIG["UNDERLYING"], int((time.time() - 20) // 300))
    if _CHART["key"] == key and _CHART["data"]:
        return _CHART["data"]
    f5 = b.bars("5m", 5)
    df5 = f5.iloc[-int(CONFIG["CHART_CANDLES"]):]
    i5 = _ist_index(df5)
    full1 = b.bars("1h", 60)
    i1 = _ist_index(full1)
    st1, d1 = _supertrend(full1)
    df4 = to_4h(full1)
    i4 = pd.DatetimeIndex(df4.index)
    st4, d4 = _supertrend(df4)
    dfd = b.daily()
    if len(dfd) >= int(CONFIG["ST_PERIOD"]) + 2:
        std, dd = _supertrend(dfd)
    else:                                   # too few daily candles for a Supertrend: draw no daily line
        std, dd = [float("nan")] * len(dfd), [float("nan")]
    ddates = [ts.date() for ts in dfd.index]
    s1, s4, sd = [], [], []
    for t in i5:
        k = int(i1.searchsorted(t, side="right")) - 1
        s1.append(st1[k] if k >= 0 else float("nan"))
        k = int(i4.searchsorted(t, side="right")) - 1
        s4.append(st4[k] if k >= 0 else float("nan"))
        k = max([j for j, d in enumerate(ddates) if d < t.date()], default=-1)   # last COMPLETED day
        sd.append(std[k] if k >= 0 else float("nan"))
    data = {"times": list(i5), "o": [float(x) for x in df5["open"]], "h": [float(x) for x in df5["high"]],
            "l": [float(x) for x in df5["low"]], "c": [float(x) for x in df5["close"]],
            "s1": s1, "s4": s4, "sd": sd, "d1": d1[-1], "d4": d4[-1], "dd": dd[-1]}
    _CHART.update(key=key, data=data)
    return data


def candle_chart_svg(b: Broker, spot: float, c: dict | None = None) -> str:
    """5-minute candlesticks of the index with Supertrend(10,3) of 1H, 4H and daily, live spot line,
    and the open short strikes when they are in view."""
    d = _chart_data(b)
    n = len(d["c"])
    if n < 5:
        raise RuntimeError("not enough 5m candles")
    lo, hi = min(d["l"] + [spot]), max(d["h"] + [spot])
    pad = (hi - lo) * 0.25 or 50          # room so nearby Supertrend lines are visible; far ones are clipped
    lo, hi = lo - pad, hi + pad
    W, H, ML, MR, MT, MB = 900, 380, 60, 150, 26, 40
    pw, ph = W - ML - MR, H - MT - MB
    cw = pw / n
    X = lambda i: ML + (i + 0.5) * cw
    Y = lambda v: MT + (hi - v) / (hi - lo) * ph
    g = [f'<defs><clipPath id="cc"><rect x="{ML}" y="{MT}" width="{pw}" height="{ph}"/></clipPath></defs>']
    step = max(10, round((hi - lo) / 6 / 10) * 10)
    y = math.ceil(lo / step) * step
    while y < hi:
        g.append(f'<line x1="{ML}" x2="{ML+pw}" y1="{Y(y):.1f}" y2="{Y(y):.1f}" stroke="#eee"/>'
                 f'<text x="{ML-6}" y="{Y(y)+4:.1f}" font-size="10" text-anchor="end">{y:.0f}</text>')
        y += step
    prev_day = None
    for i, t in enumerate(d["times"]):
        x = X(i)
        if t.date() != prev_day:
            g.append(f'<line x1="{x-cw/2:.1f}" x2="{x-cw/2:.1f}" y1="{MT}" y2="{MT+ph}" stroke="#bbb" stroke-dasharray="3 3"/>'
                     f'<text x="{x-cw/2+3:.1f}" y="{MT+11}" font-size="10" fill="#666">{t:%d-%b}</text>')
            prev_day = t.date()
        elif t.minute == 15 and t.hour in (10, 11, 12, 13, 14, 15):
            g.append(f'<text x="{x:.1f}" y="{H-MB+14}" font-size="10" text-anchor="middle" fill="#666">{t:%H:%M}</text>')
        up = d["c"][i] >= d["o"][i]
        col = "#1e8e3e" if up else "#d93025"
        g.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{Y(d["h"][i]):.1f}" y2="{Y(d["l"][i]):.1f}" stroke="{col}"/>')
        top, bot = Y(max(d["o"][i], d["c"][i])), Y(min(d["o"][i], d["c"][i]))
        g.append(f'<rect x="{x-cw*0.35:.1f}" y="{top:.1f}" width="{max(1.0, cw*0.7):.1f}" height="{max(1.0, bot-top):.1f}" fill="{col}"/>')

    def line(series, col):
        out, pen = [], False
        for i, v in enumerate(series):
            if v != v:
                pen = False; continue
            out.append(f"{'L' if pen else 'M'}{X(i):.1f},{Y(v):.1f}"); pen = True
        return f'<path d="{" ".join(out)}" fill="none" stroke="{col}" stroke-width="1.8" clip-path="url(#cc)"/>'
    g += [line(d["s1"], "#f0ad4e"), line(d["s4"], "#9b59b6"), line(d["sd"], "#0275d8")]
    if c:
        for l in c["legs"]:
            if l["open"] and l["role"] == "SHORT" and lo < l["strike"] < hi:
                g.append(f'<line x1="{ML}" x2="{ML+pw}" y1="{Y(l["strike"]):.1f}" y2="{Y(l["strike"]):.1f}" stroke="#d9534f" stroke-dasharray="6 4" opacity="0.7"/>'
                         f'<text x="{ML+4}" y="{Y(l["strike"])-3:.1f}" font-size="10" fill="#d9534f">short {l["side"]} {l["strike"]:.0f}</text>')
    g.append(f'<line x1="{ML}" x2="{ML+pw}" y1="{Y(spot):.1f}" y2="{Y(spot):.1f}" stroke="#000" stroke-dasharray="2 3"/>'
             f'<rect x="{ML+pw+2}" y="{Y(spot)-9:.1f}" width="56" height="18" fill="#000"/>'
             f'<text x="{ML+pw+30}" y="{Y(spot)+4:.1f}" font-size="11" text-anchor="middle" fill="#fff">{spot:.0f}</text>')
    dirtxt = lambda v: "UP" if v == -1.0 else "DOWN" if v == 1.0 else "n/a"
    last = lambda ser: next((v for v in reversed(ser) if v == v), float("nan"))
    lx, ly = ML + pw + 66, MT + 14
    for k, (name, ser, dv, col) in enumerate((("ST 1H", d["s1"], d["d1"], "#f0ad4e"), ("ST 4H", d["s4"], d["d4"], "#9b59b6"),
                                              ("ST Daily", d["sd"], d["dd"], "#0275d8"))):
        lv = last(ser)
        g.append(f'<text x="{lx}" y="{ly + k*32}" font-size="11" fill="{col}" font-weight="700">{name} {dirtxt(dv)}</text>'
                 f'<text x="{lx}" y="{ly + k*32 + 13}" font-size="11" fill="{col}">{(format(lv, ".0f") if lv == lv else "")}</text>')
    return f'<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">' + "".join(g) + "</svg>"


_HEAVY = {"t": 0.0, "key": None, "data": {}}


def heavy_analytics(b: Broker, c: dict, spot: float) -> dict:
    """Greeks, POP, OI chart, margin: broker-heavy, so refreshed every PAGE_HEAVY_SECONDS (or when legs change)."""
    key = (c.get("underlying", CONFIG["UNDERLYING"]),) + tuple(sorted(l["symbol"] for l in c["legs"] if l["open"]))
    if _HEAVY["key"] == key and time.time() - _HEAVY["t"] < float(CONFIG["PAGE_HEAVY_SECONDS"]):
        return _HEAVY["data"]
    out = {"per_g": {}, "net_g": None, "pop": None, "iv_used": None, "oi_svg": "", "oi_txt": "",
           "margin": None, "funds": None}
    try:
        out["per_g"], out["net_g"] = leg_greeks(b, c)
        ivs = [float(v["implied_volatility"]) for v in out["per_g"].values() if v.get("implied_volatility") not in (None, "")]
        out["iv_used"] = sum(ivs) / len(ivs) if ivs else None
        out["pop"] = probability_of_profit(c, spot, out["iv_used"]) if out["iv_used"] else None
    except Exception as e:
        log(f"greeks/POP skipped: {e}")
    try:
        out["oi_svg"], out["oi_txt"] = oi_chart_svg(b, c, spot)
    except Exception as e:
        log(f"OI chart skipped: {e}")
    try:
        out["margin"] = b.margin_required(c)
    except Exception as e:
        log(f"margin skipped: {e}")
    try:
        out["funds"] = b.funds()
    except Exception as e:
        log(f"funds skipped: {e}")
    _HEAVY.update(t=time.time(), key=key, data=out)
    return out


# --------------------------------------------------------------------------
# Payoff page (state_positional/payoff.html, auto-refreshing)
# --------------------------------------------------------------------------
def worst_case(c: dict) -> float:
    """Lowest possible campaign P&L at expiry (booked legs included). The payoff is piecewise linear,
    so the minimum is at one of the open strikes or beyond the outermost ones."""
    ks = sorted({l["strike"] for l in c["legs"] if l["open"]})
    if not ks:
        return c.get("booked_pnl", 0.0)
    span = (ks[-1] - ks[0]) + 5000.0
    return min(expiry_payoff(c, x) for x in [ks[0] - span] + ks + [ks[-1] + span])


def stop_applies(c: dict) -> bool:
    """The rupee stop is only for campaigns whose structure does not already cap the loss."""
    lots = int(CONFIG["LOTS"])
    return float(CONFIG["MAX_LOSS_PER_LOT"]) > 0 and -worst_case(c) > float(CONFIG["STRUCTURAL_MAX_LOSS_PER_LOT"]) * lots + 1e-6


def expiry_payoff(c: dict, spot_at_expiry: float) -> float:
    """Campaign P&L if the index settles at spot_at_expiry: booked + every open leg at intrinsic."""
    total = c.get("booked_pnl", 0.0)
    for l in c["legs"]:
        if l["open"]:
            total += leg_pnl(l, intrinsic(l["side"], l["strike"], spot_at_expiry), c["qty"])
    return total



_CHAIN = {"t": 0.0, "key": None, "html": ""}


def chain_table_html(b: Broker, c: dict, spot: float) -> str:
    """Option chain around the money for the campaign expiry (LTP, delta, OI both sides), refreshed every
    CHAIN_TABLE_SECONDS. Served from cache in between; a failed refresh keeps the last good table."""
    key = (c.get("underlying", CONFIG["UNDERLYING"]), c["expiry"])
    if _CHAIN["key"] == key and time.time() - _CHAIN["t"] < float(CONFIG["CHAIN_TABLE_SECONDS"]):
        return _CHAIN["html"]
    try:
        expiry = date.fromisoformat(c["expiry"])
        r = b.c.optionchain(underlying=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"],
                            expiry_date=f"{expiry:%d%b%y}".upper(), strike_count=int(CONFIG["CHAIN_TABLE_STRIKES"]),
                            with_greeks=True)
        if not ok(r):
            raise RuntimeError(f"optionchain failed: {str(r)[:120]}")
        rows = sorted(r["chain"], key=lambda x: float(x["strike"]))
        if not rows:
            raise RuntimeError("empty chain")
        und_ltp = float(r.get("underlying_ltp") or spot)
        atm = min(rows, key=lambda x: abs(float(x["strike"]) - und_ltp))["strike"]
        mine = {(l["strike"], l["side"]): l["role"] for l in c["legs"] if l["open"]}
        n, ai = int(CONFIG["CHAIN_TABLE_STRIKES"]), [x["strike"] for x in rows].index(atm)
        keep = {float(k) for (k, _side) in mine}        # always show the campaign's own strikes
        rows = [x for j, x in enumerate(rows) if abs(j - ai) <= n or float(x["strike"]) in keep]
        mx = max([float((x.get(k) or {}).get("oi") or 0) for x in rows for k in ("ce", "pe")] + [1.0])

        def num(v, fmt):
            try:
                return format(float(v), fmt)
            except (TypeError, ValueError):
                return "-"

        def oi_cell(v, colour, align):
            v = float(v or 0)
            w = 60 * v / mx
            bar = f'<span style="display:inline-block;height:9px;width:{w:.0f}px;background:{colour};opacity:.6"></span>'
            txt = f"{v/1e5:.2f}L"
            return f'<td style="text-align:{align};white-space:nowrap">' + (f"{txt} {bar}" if align == "right" else f"{bar} {txt}") + "</td>"

        def tag(strike, side):
            role = mine.get((float(strike), side))
            return "" if not role else (' <b style="color:#c62828">SOLD</b>' if role == "SHORT" else ' <b style="color:#2e7d32">HEDGE</b>')

        body = []
        for x in rows:
            k = float(x["strike"]); ce = x.get("ce") or {}; pe = x.get("pe") or {}
            style = ' style="background:#fff8e1;font-weight:700"' if x["strike"] == atm else ""
            body.append(f"<tr{style}>" + oi_cell(ce.get("oi"), "#d9534f", "right")
                        + f'<td>{num(ce.get("delta"), ".2f")}</td><td>{num(ce.get("ltp"), ".2f")}{tag(k, "CE")}</td>'
                        + f'<td style="text-align:center"><b>{k:.0f}</b></td>'
                        + f'<td>{num(pe.get("ltp"), ".2f")}{tag(k, "PE")}</td><td>{num(pe.get("delta"), ".2f")}</td>'
                        + oi_cell(pe.get("oi"), "#5cb85c", "left") + "</tr>")
        html = (f"<p style='font-size:13px'>Expiry {c['expiry']} · {CONFIG['UNDERLYING']} {und_ltp:.2f} · chain read at "
                f"{now_ist():%H:%M:%S} IST, refreshed every {int(CONFIG['CHAIN_TABLE_SECONDS']) // 60} min · "
                f"highlighted row = at the money</p>"
                "<table><tr><th>CE OI</th><th>CE delta</th><th>CE LTP</th><th>Strike</th><th>PE LTP</th>"
                "<th>PE delta</th><th>PE OI</th></tr>" + "".join(body) + "</table>")
        _CHAIN.update(t=time.time(), key=key, html=html)
    except Exception as e:
        log_once(f"option chain table skipped: {str(e)[:120]}", key="chain-table")
        if _CHAIN["key"] != key:
            _CHAIN.update(key=key, html="")
        _CHAIN["t"] = time.time() - float(CONFIG["CHAIN_TABLE_SECONDS"]) + 60      # retry in a minute
    return _CHAIN["html"]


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
        per_g, net_g, pop, chart, iv_used, oi_svg, oi_txt, margin, funds = {}, None, None, "", None, "", "", None, None
        und = c.get("underlying", CONFIG["UNDERLYING"])
        chain_tbl = ""
        if b is not None and c["status"] == "OPEN":
            hv = heavy_analytics(b, c, spot)
            per_g, net_g, pop, iv_used = hv["per_g"], hv["net_g"], hv["pop"], hv["iv_used"]
            oi_svg, oi_txt, margin, funds = hv["oi_svg"], hv["oi_txt"], hv["margin"], hv["funds"]
            chain_tbl = chain_table_html(b, c, spot)
        if b is not None:
            try:
                chart = candle_chart_svg(b, spot, c if c["status"] == "OPEN" else None)
            except Exception as e:
                log(f"candle chart skipped: {e}")
        def money(v):
            try:
                return f"{float(v):,.0f}"
            except (TypeError, ValueError):
                return "n/a"
        margin_txt = ("<p><b>Margin:</b> required for the open legs (broker calculator, with hedge benefit) "
                      f"<b>&#8377;{money(margin)}</b>"
                      + (f" &nbsp;|&nbsp; blocked in account &#8377;{money(funds.get('utiliseddebits'))}"
                         f" &nbsp;|&nbsp; available cash &#8377;{money(funds.get('availablecash'))}" if funds else "")
                      + "<br><span style='color:#666;font-size:12px'>In Analyzer (sandbox) mode the account figures are simulated; "
                        "the calculator figure is the broker's own.</span></p>") if c["status"] == "OPEN" else ""
        lo, hi = spot * 0.97, spot * 1.03          # one-day holds: +/-3 % is the relevant range
        xs = [lo + (hi - lo) * i / 300 for i in range(301)]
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
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{CONFIG['PAGE_REFRESH_SECONDS']}">
<title>{STRATEGY_TAG} payoff</title>
<style>body{{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:20px;color:#222}} table{{border-collapse:collapse;font-size:13px}} td,th{{border:1px solid #ddd;padding:4px 8px}} .k{{display:inline-block;margin-right:28px}} .k b{{font-size:18px}}</style></head>
<body><h2>{STRATEGY_TAG} — {und} campaign payoff at expiry {c['expiry']}</h2>
<div><span class="k">Status<br><b>{status}</b></span><span class="k">Mark-to-market P&amp;L<br><b>{mark}</b></span>
<span class="k">Booked<br><b>{c.get('booked_pnl', 0):+.0f}</b></span><span class="k">Max profit (range)<br><b>{ymax:+.0f}</b></span>
<span class="k">Max loss (range)<br><b>{ymin:+.0f}</b></span><span class="k">Breakevens<br><b>{bes_txt}</b></span>
<span class="k">POP at expiry<br><b>{pop_txt}</b></span>
<span class="k">Adjustments<br><b>{len(c.get('adjustments', []))}{' · IRON FLY' if c.get('iron_fly') else ''}</b></span></div>
<p style="color:#666;font-size:12px">Updated {now_ist():%d-%b %H:%M:%S} IST {note}. Curve = P&amp;L if {und} settles at that level at expiry (booked legs included). Worst case at expiry {worst_case(c):+,.0f}. Stop: {('-%.0f, because the worst case exceeds %.0f' % (CONFIG['MAX_LOSS_PER_LOT']*CONFIG['LOTS'], CONFIG['STRUCTURAL_MAX_LOSS_PER_LOT']*CONFIG['LOTS'])) if stop_applies(c) else 'none needed, the hedges cap the loss'}; two-sided profit exit {('+%.0f' % (CONFIG['CONDOR_EXIT_PNL_PER_LOT']*CONFIG['LOTS'] + CONFIG['CONDOR_EXIT_BUFFER'])) if CONFIG['CONDOR_EXIT_PNL_PER_LOT'] > 0 else 'off'} ({'armed' if c.get('adjustments') else 'arms after the first adjustment'}); one-sided profit exit {('+%.0f' % (CONFIG['TARGET_PNL_PER_LOT']*CONFIG['LOTS'])) if CONFIG['TARGET_PNL_PER_LOT'] > 0 else 'off'} ({'not used once adjusted' if c.get('adjustments') else 'armed'}); otherwise held to expiry. Prices checked every {CONFIG['POLL_SECONDS']} s; page refreshes every {CONFIG['PAGE_REFRESH_SECONDS']} s.</p>
<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">{grid}{zero}{marks}
<path d="{path}" fill="none" stroke="#111" stroke-width="2"/>{spotline}
<text x="{W/2}" y="{H-8}" font-size="12" text-anchor="middle">{und} at expiry</text></svg>
<h3>Open legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Strike</th><th>Entry</th><th>LTP</th><th>Ref</th><th>IV %</th><th>Delta</th><th>Gamma</th><th>Theta</th><th>Vega</th></tr>{legs_rows}</table>
{net_txt}
{margin_txt}
<h3>{und} 5-minute candles with Supertrend(10,3) of 1H, 4H and daily</h3>{chart or '<p style="color:#888">chart unavailable</p>'}
<h3>Option chain</h3>{chain_tbl or '<p style="color:#888">option chain unavailable</p>'}
<h3>Open interest by strike — support / resistance</h3>{oi_txt}{oi_svg or '<p style="color:#888">OI unavailable</p>'}
<h3>Closed legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>Closed</th></tr>{closed_rows or '<tr><td colspan=7>none</td></tr>'}</table>
<h3>Adjustments</h3><ul>{adj_rows or '<li>none</li>'}</ul></body></html>"""
        page = state_dir() / "payoff.html"
        tmp = page.with_suffix(".tmp")
        tmp.write_text(html)
        tmp.replace(page)                 # atomic: the browser never reads a half-written page
    except Exception as e:  # the page must never break trading
        log(f"payoff page failed: {e}")


# --------------------------------------------------------------------------
# Entry
# --------------------------------------------------------------------------
def evaluate_entry(b: Broker, verbose: bool = True) -> dict:
    """All entry filters for the current index. Cheap to repeat: candles are cached, only the spot is live."""
    say = log if verbose else (lambda *_: None)
    daily = b.daily()
    prev = daily.iloc[-1]
    pdh, pdl, pclose = float(prev["high"]), float(prev["low"]), float(prev["close"])
    say(f"previous day bar {daily.index[-1]}: H={pdh:.2f} L={pdl:.2f} C={pclose:.2f}")

    signal, dirs, why = b.multi_tf_signal(daily)
    say(f"Supertrend directions: {dirs} ({why})")
    if signal is None:
        return {"trade": False, "reason": why}
    side = "PE" if signal == "BUY" else "CE"

    q = b.spot_quote()
    spot = float(q["ltp"])
    day_open = float(q.get("open") or spot)
    gap = (day_open - pclose) / pclose * 100.0
    say(f"open {day_open:.2f} vs prev close {pclose:.2f}: gap {gap:+.2f}%")
    if abs(gap) > float(CONFIG["MAX_GAP_PCT"]):
        return {"trade": False, "final": True, "reason": f"gap open {gap:+.2f}% (> {CONFIG['MAX_GAP_PCT']}%)"}

    move = (spot - pclose) / pclose * 100.0
    against = -move if signal == "BUY" else move
    say(f"spot {spot:.2f}: {move:+.2f}% vs prev close ({'against' if against > 0 else 'with'} signal)")
    if against > float(CONFIG["MAX_ADVERSE_MOVE_PCT"]):
        return {"trade": False, "reason": f"spot moved more than {CONFIG['MAX_ADVERSE_MOVE_PCT']}% against {signal}"}

    v = b.breakout_today(side, pdh, pdl)
    if v:
        return {"trade": False, "reason": f"breakout filter: {v}"}
    return {"trade": True, "signal": signal, "side": side, "spot": spot, "dirs": dirs}


def select_entry(b: Broker, expiry: date, ev: dict):
    """Pick the legs (no orders). Raises RuntimeError when no strike qualifies right now."""
    chain = b.option_chain(expiry, with_greeks=True)
    spot = float(chain.get("underlying_ltp") or ev["spot"])
    short, hedge = entry_legs(chain, ev["side"], spot)
    lot = int(short.get("lotsize") or 0)
    if lot <= 0:
        raise RuntimeError("lotsize missing in chain")
    return short, hedge, lot, spot


def open_campaign(b: Broker, expiry: date, sessions: int, ev: dict, short: dict, hedge: dict, lot: int, spot: float) -> dict | None:
    und = CONFIG["UNDERLYING"]
    c = {"status": "OPEN", "entered": now_ist().isoformat(), "underlying": und,
         "index_exchange": CONFIG["INDEX_EXCHANGE"], "option_exchange": CONFIG["OPTION_EXCHANGE"],
         "expiry": str(expiry), "dte": sessions, "signal": ev["signal"], "side_initial": ev["side"],
         "lot": lot, "qty": lot * int(CONFIG["LOTS"]), "legs": [], "next_pair_id": 1, "booked_pnl": 0.0,
         "adjustments": [], "orders": 0, "est_costs": 0.0, "iron_fly": False}
    log(f"{und}: signal={ev['signal']} -> sell {ev['side']}; expiry={expiry}; lot {lot}")
    add_pair(b, c, ev["side"], short, hedge, "ENTRY")
    if b.dry:
        log("dry run: campaign not saved")
        return None
    save_campaign(c)
    write_payoff(c, spot, None, note="(entry)", b=b)
    s = open_shorts(c)[ev["side"]]
    h = open_hedge(c, s["pair_id"])
    b.alert(f"ENTERED {und} {ev['signal']} (NRML, exp {expiry}): sold {s['symbol']} @{s['entry']}, "
            f"hedge {h['symbol']} @{h['entry']}, qty {c['qty']}")
    return c


def entry_window(b: Broker, expiry: date, sessions: int) -> dict | None:
    """Re-check the filters every POLL_SECONDS from ENTRY_TIME to ENTRY_LATEST; enter the first time they pass."""
    und = CONFIG["UNDERLYING"]
    entry_at, latest = today_at(CONFIG["ENTRY_TIME"]), today_at(CONFIG["ENTRY_LATEST"])
    if b.dry:
        ev = evaluate_entry(b, verbose=True)
        if not ev["trade"]:
            log(f"dry run: no entry now: {ev['reason']}")
            return None
        short, hedge, lot, spot = select_entry(b, expiry, ev)
        return open_campaign(b, expiry, sessions, ev, short, hedge, lot, spot)
    if now_ist() > latest:
        log(f"past ENTRY_LATEST {CONFIG['ENTRY_LATEST']}; no entry today")
        return None
    while now_ist() < entry_at:
        time.sleep(min(30, max(1, (entry_at - now_ist()).total_seconds())))
    last_reason, checks = None, 0
    while now_ist() <= latest:
        try:
            ev = evaluate_entry(b, verbose=(checks == 0))
            if ev["trade"]:
                picked = select_entry(b, expiry, ev)
        except Exception as e:
            ev = {"trade": False, "reason": f"{type(e).__name__}: {str(e)[:160]}"}
        if ev["trade"]:
            # orders are attempted once only: a failure here is alerted by the caller, never retried blindly
            return open_campaign(b, expiry, sessions, ev, *picked)
        if ev["reason"] != last_reason:
            log(f"{und}: no entry yet: {ev['reason']}")
            if last_reason is None:
                b.alert(f"{und} entry day: filters not passing yet ({ev['reason']}); re-checking until {CONFIG['ENTRY_LATEST']}")
            last_reason = ev["reason"]
        if ev.get("final"):
            break
        checks += 1
        time.sleep(int(CONFIG["POLL_SECONDS"]))
    b.alert(f"{und}: no entry today: {last_reason}")
    return None


def had_campaign(name: str, expiry: date) -> bool:
    """True if a campaign for this index and expiry is already in campaigns.csv (one campaign per expiry)."""
    p = state_dir() / "campaigns.csv"
    if not p.exists():
        return False
    try:
        with p.open() as f:
            for row in csv.reader(f):
                if len(row) > 2 and row[2] == str(expiry) and (row[11] if len(row) > 11 else "NIFTY").upper() == name:
                    return True
    except Exception as e:
        log(f"campaigns.csv could not be read ({e}); assuming no earlier campaign")
    return False


def catchup_entry(b: Broker):
    """On CATCHUP_AFTER's expiry day with nothing taken for that expiry: enter CATCHUP_INDEX's coming expiry today."""
    if CONFIG["CATCHUP"] != "1":
        return None
    first, second = CONFIG["CATCHUP_AFTER"].strip().upper(), CONFIG["CATCHUP_INDEX"].strip().upper()
    try:
        use_index(first)
        d1, _ = b.nearest_expiry()
        if d1 != today_ist():
            return None
        if had_campaign(first, d1):
            log(f"catch-up: a {first} campaign was taken for today's expiry, so {second} waits for its own entry day")
            return None
        use_index(second)
        d2, n2 = b.nearest_expiry()
    except Exception as e:
        log(f"catch-up check failed: {e}")
        return None
    gap = (d2 - today_ist()).days
    if d2 == today_ist() or gap > int(CONFIG["CATCHUP_MAX_CALENDAR_DAYS"]):
        log(f"catch-up: {second} expiry {d2:%a %d-%b} is {gap} calendar day(s) away (limit "
            f"{CONFIG['CATCHUP_MAX_CALENDAR_DAYS']}): no early entry")
        return None
    if had_campaign(second, d2):
        log(f"catch-up: {second} expiry {d2:%a %d-%b} already had a campaign: not entered again")
        return None
    log(f"catch-up: {first} expires today with no campaign taken, so {second} expiry {d2:%a %d-%b} "
        f"({n2 - 1} session(s), {gap} calendar days away) is entered today")
    return second, d2, n2


def todays_entry(b: Broker):
    """(index, expiry, sessions) if today is the entry day of one of the indexes, else None."""
    forced = CONFIG["FORCE_INDEX"].strip().upper()
    if forced and b.dry:
        use_index(forced)
        d, n = b.nearest_expiry()
        log(f"FORCE_INDEX={forced} (dry run): next expiry {d}, {n - 1} session(s) before expiry")
        return forced, d, n
    want = int(CONFIG["ENTRY_SESSIONS_BEFORE_EXPIRY"])
    for name in [x.strip().upper() for x in CONFIG["INDEXES"].split(",") if x.strip()]:
        use_index(name)
        try:
            d, n = b.nearest_expiry()
        except Exception as e:
            log(f"{name}: expiry lookup failed: {e}")
            continue
        before, gap = n - 1, (d - today_ist()).days
        if before != want:
            log(f"{name}: next expiry {d:%a %d-%b}, {before} session(s) before expiry: not an entry day")
            continue
        if gap > int(CONFIG["MAX_CALENDAR_DAYS_TO_EXPIRY"]):
            log(f"{name}: next expiry {d:%a %d-%b} is {gap} calendar days away (weekend/holiday hold): skipped this week")
            continue
        if had_campaign(name, d):
            log(f"{name}: next expiry {d:%a %d-%b} already had a campaign: not entered again")
            continue
        log(f"{name}: next expiry {d:%a %d-%b}: today is the entry day")
        return name, d, n
    return catchup_entry(b)


# --------------------------------------------------------------------------
# Adjustments
# --------------------------------------------------------------------------
_CONFIRM: dict = {}     # consecutive-check counters for rule 2


def adjust(b: Broker, c: dict, prices: dict) -> bool:
    """Apply at most one adjustment per call. Returns True if something was done."""
    if c.get("iron_fly"):
        return False
    need = max(1, int(CONFIG["CONFIRM_CHECKS"]))
    if CONFIG["ADJUST_ON_EXPIRY_DAY"] != "1" and str(today_ist()) == c["expiry"]:
        return False
    shorts = open_shorts(c)
    expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()

    # Rule 2: a sold leg doubled and the other side is empty -> sell the other side
    for side, leg in shorts.items():
        px = prices[leg["symbol"]]
        other = "CE" if side == "PE" else "PE"
        doubled = px >= leg["ref"] * float(CONFIG["DOUBLE_RATIO"])
        if not doubled:
            _CONFIRM.pop(leg["symbol"], None)
        if doubled and other not in shorts:
            seen = _CONFIRM.get(leg["symbol"], 0) + 1
            _CONFIRM[leg["symbol"]] = seen
            if seen < need:
                log(f"rule 2 trigger seen {seen}/{need}: {leg['symbol']} {px} >= {CONFIG['DOUBLE_RATIO']}x ref {leg['ref']}; confirming on the next check")
                continue
            cap = px * float(CONFIG["NEW_SIDE_PREMIUM_RATIO"])
            chain = b.option_chain(expiry)
            spot = float(chain.get("underlying_ltp") or b.spot())
            try:
                short, hedge = side_legs(chain, other, cap, spot, other_short_strike=leg["strike"],
                                         round_up_to=px * float(CONFIG["NEW_SIDE_MAX_RATIO"]))
            except RuntimeError as e:
                log_once(f"rule 2 wants to sell {other} (premium cap {cap:.2f}) but nothing qualifies yet: {e}",
                         key=f"r2-none-{leg['symbol']}")
                return False
            _CONFIRM.pop(leg["symbol"], None)
            add_pair(b, c, other, short, hedge, f"ADJ rule2: {leg['symbol']} {px} >= {CONFIG['DOUBLE_RATIO']}x ref {leg['ref']}")
            c["adjustments"].append({"time": now_ist().isoformat(), "rule": 2, "trigger": leg["symbol"],
                                     "trigger_px": px, "ref": leg["ref"], "sold": short["symbol"], "sold_px": short["ltp"],
                                     "hedge": hedge["symbol"]})
            old_ref = leg["ref"]                # the alert below must quote the reference BEFORE it is reset
            opnl2, prices2 = open_pnl(b, c)
            reset_refs(c, prices2)
            check_iron_fly(c)
            save_campaign(c)
            write_payoff(c, spot, c.get("booked_pnl", 0.0) + opnl2, prices2, note="(after rule 2)", b=b)
            b.alert(f"ADJUSTED (rule 2): {leg['symbol']} rose to {px} ({px / old_ref:.2f}x its reference {old_ref}); sold {short['symbol']} @{short['ltp']} with hedge {hedge['symbol']}")
            return True

    # Rule 3: both sides sold, one leg decayed -> roll it closer (not late on expiry day)
    if str(today_ist()) == c["expiry"] and now_ist() >= today_at(CONFIG["ROLL_CUTOFF_EXPIRY_DAY"]):
        return False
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
                    short, hedge = side_legs(chain, side, cap, spot, other_short_strike=shorts[other]["strike"])
                except RuntimeError as e:
                    log_once(f"rule 3 wants to roll {side} but nothing qualifies yet: {e}", key=f"r3-none-{leg['symbol']}")
                    return False
                if short["symbol"] == leg["symbol"]:
                    log_once(f"rule 3: best roll for {side} is the same strike {leg['strike']}; no action")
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
    lots = int(CONFIG["LOTS"])
    target = float(CONFIG["TARGET_PNL_PER_LOT"]) * lots
    max_loss = float(CONFIG["MAX_LOSS_PER_LOT"]) * lots
    condor = float(CONFIG["CONDOR_EXIT_PNL_PER_LOT"]) * lots
    condor_at = condor + float(CONFIG["CONDOR_EXIT_BUFFER"])
    need = max(1, int(CONFIG["CONFIRM_CHECKS"]))
    poll = int(CONFIG["POLL_SECONDS"])
    expiry = datetime.strptime(c["expiry"], "%Y-%m-%d").date()
    close_t = today_at(CONFIG["MARKET_CLOSE"])
    settle_t = today_at(CONFIG["EXPIRY_SETTLE_TIME"])
    last_log, stop_hits, stop_mode = 0.0, 0, None
    while c["status"] == "OPEN":
        now = now_ist()
        if today_ist() == expiry and now >= settle_t:      # must come before the market-close return
            settle_at_expiry(b, c)
            return
        if now > close_t:
            log("market closed; campaign stays open overnight")
            return
        try:
            opnl, prices = open_pnl(b, c)
            spot = b.spot()
        except Exception as e:
            log(f"quote error, retrying: {e}")
            time.sleep(min(10, poll))
            continue
        total = c.get("booked_pnl", 0.0) + opnl
        if time.time() - last_log > 300:
            legs = ", ".join(f"{l['symbol']}:{prices[l['symbol']]}" for l in c["legs"] if l["open"])
            log(f"P&L {total:+.0f} (booked {c.get('booked_pnl', 0):+.0f}, open {opnl:+.0f}) spot {spot:.2f} [{legs}] "
                f"adj={len(c['adjustments'])} fly={c.get('iron_fly', False)}")
            last_log = time.time()
        write_payoff(c, spot, total, prices, b=b)           # guarded inside; never raises
        # 1. stop-loss, confirmed on consecutive checks so one bad print cannot trigger it
        use_stop = stop_applies(c)
        if use_stop != stop_mode:
            stop_mode = use_stop
            log(f"worst case at expiry {worst_case(c):+,.0f}: " + (f"stop at -{max_loss:.0f} is ACTIVE" if use_stop
                else "no stop needed, the hedges cap the loss"))
        if use_stop and total <= -max_loss:
            stop_hits += 1
            if stop_hits >= need:
                close_all(b, c, f"max loss hit P&L {total:+.0f}")
                return
            log(f"stop level seen {stop_hits}/{need}: P&L {total:+.0f}; confirming on the next check")
            time.sleep(poll)
            continue
        stop_hits = 0
        # 2. profit exits
        if condor > 0 and c["adjustments"] and total >= condor_at:
            close_all(b, c, f"two-sided profit exit P&L {total:+.0f} (>= {condor_at:.0f})")
            return
        if target > 0 and not c["adjustments"] and total >= target:
            close_all(b, c, f"target hit P&L {total:+.0f}")
            return
        # 3. adjustments
        try:
            if adjust(b, c, prices):
                continue
        except Exception as e:
            b.alert(f"adjustment failed: {e}. Check broker positions; monitoring continues.")
            save_campaign(c)
        time.sleep(poll)


def main() -> int:
    log(f"starting {STRATEGY_TAG} | " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k != "STATE_DIR"))
    b = Broker()
    c = load_campaign()

    if c and c["status"] == "OPEN":
        use_index(c.get("underlying", "NIFTY"))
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
            log(f"resuming {CONFIG['UNDERLYING']} campaign from {c['entered']} (expiry {c['expiry']}, {len(c['adjustments'])} adjustments)")
            if not reconcile(b, c):
                b.alert("position mismatch on resume; not acting. Fix positions or delete state_positional/campaign.json.")
                return 2
            manage(b, c)
            return 0

    # flat: is today the entry day (trading day before expiry) of one of the indexes?
    plan = todays_entry(b)
    if plan is None:
        log("no entry scheduled today and no open campaign; nothing to do")
        return 0
    name, expiry, sessions = plan
    try:
        c = entry_window(b, expiry, sessions)
    except Exception as e:
        b.alert(f"{name} entry failed: {e}. Check the broker order book / positions.")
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
