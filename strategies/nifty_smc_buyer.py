"""
BANK NIFTY structure-based option BUYING strategy v2.6 (CHoCH / BOS / FVG / retracement / confirmation / volume)
==============================================================================================
Intraday. Long CE on bullish setups, long PE on bearish setups. OpenAlgo hosted strategy.

Definitions (entry timeframe = 5-minute candles, bias timeframe = 1-hour candles):
  Swing high/low : fractal pivot, higher/lower than PIVOT_N candles on each side (confirmed with lag).
  Structure      : uptrend = higher highs & higher lows; downtrend = lower highs & lower lows.
  BOS            : candle CLOSE beyond the last swing high (uptrend) / low (downtrend) - continuation.
  CHoCH          : first CLOSE above the last lower-high in a downtrend (bullish) / below the last
                   higher-low in an uptrend (bearish) - earliest reversal sign.
  Support        : the swing low the breaking leg started from (bullish); mirror for bearish.
  FVG            : 3-candle gap: bullish when candle1.high < candle3.low (zone between), at least
                   FVG_MIN_PCT of price, inside the impulsive leg.
  Retracement    : pullback into the FVG zone, or to 38-79 % of the impulsive leg if no FVG.
                   Deeper than 79 %, or a close beyond the support, cancels the setup.
  Confirmation   : inside the zone, a 5m candle closing in the setup direction beyond the previous
                   candle's high (bullish) / low (bearish).
  Entry          : buy the option at the confirmation close: strike with |delta| closest to
                   TARGET_DELTA (ATM / 1 ITM), weekly expiry with DTE >= MIN_DTE, product MIS.
  Stop           : on the UNDERLYING: 5m close beyond support +/- STOP_BUFFER_PCT; plus a hard stop
                   if spot trades HARD_STOP_EXTRA_PCT beyond that intrabar.
  Sizing         : lots = floor(RISK_PER_TRADE / (delta x stop distance x lot size)), min 1 if the
                   1-lot risk is within MAX_RISK_MULT x RISK_PER_TRADE, else skip.
  Targets        : R = entry spot - stop spot. T1 = +1R: book half (or move stop to breakeven if 1 lot),
                   stop -> breakeven. T2 = +2R: exit. After T1 the stop trails under each new swing low
                   (bullish). Opposite CHoCH on 5m -> exit. Hard time exit at TIME_EXIT (15:15).
  Filters        : 1H bias must agree (uptrend / bullish CHoCH for CE; mirror for PE); entries only
                   between ENTRY_FROM and ENTRY_TO; max MAX_SETUPS_PER_DAY entries; no entry on a gap
                   open > MAX_GAP_PCT until GAP_WAIT_UNTIL; skip dates listed in EVENT_DATES.

v2.6: the 1H structure bias also accepts a range break (BIAS_RANGE_BREAKS=1): a 1H close beyond the last
1H swing while the 1H swings form a range now gives a BULL / BEAR structure bias in its direction. The 1H
Supertrend must still agree. On 19 Nov the bias read NONE from 10:15 to the close on a 1,100-point rally.

v2.5: a close beyond the last swing while the 5m structure is a range (kind "BREAK") is now a setup when it
agrees with the 1H bias (RANGE_BREAKS=1); with RANGE_BREAKS=0 it is logged and ignored. Before v2.5 these
were dropped without a log line. All later checks (volume, pullback, confirmation, loss limit) still apply.

v2.2 order handling (exits rest at / are priced by the exchange, on the OPTION price):
  Entry          : MARKET buy (ENTRY_ORDER; "LIMIT" = at the offer, re-quoted once, else abandoned).
  Stop           : right after the fill, a stop-limit SELL for the whole position rests at the exchange,
                   trigger = entry premium - delta x stop distance (the option price expected at the
                   index stop), limit STOP_LIMIT_GAP below the trigger. If it triggers but does not fill,
                   the script re-prices it to the bid on every check.
  Profit booking : on the option price. At entry premium + delta x 1R the resting stop is first reduced to
                   the remaining lots and moved to the entry premium (breakeven), then half is sold with a
                   LIMIT at the target price. At entry premium + delta x 2R the stop is cancelled and the
                   rest is sold with a LIMIT at that price. An unfilled target order rests TARGET_WAIT
                   seconds, is then re-priced to the bid, and as a last resort is sent at market.
  Second check   : the index stop (exit on touch), opposite CHoCH and the 15:15 time exit still apply;
                   they cancel the resting stop first and exit with a LIMIT at the bid.
  After 1R       : the trailing stop moves the resting order's trigger as well.

v2.1 changes (these override the Stop / Sizing / Entry-strike lines above):
  Stop           : just beyond the PULLBACK's extreme (lowest low for a call / highest high for a put, from
                   the candle that touched the zone to the confirming candle) -/+ STOP_BUFFER_PCT (0.03 %),
                   never closer than MIN_STOP_PCT (0.06 %) to the entry. Exit ON TOUCH: as soon as the spot
                   trades through the stop on a POLL_SECONDS check (no waiting for a candle close).
  Sizing         : LOTS (2, always even) so half can be booked at 1R. The setup is skipped when the
                   estimated loss at the stop for ONE lot (delta x stop distance x lot size) exceeds
                   MAX_LOSS_PER_LOT (1200).
  Strike         : the strike whose |delta| is at least MIN_DELTA (0.60) and closest to it.
  Trend filter   : besides the 1H structure bias, the 1H Supertrend(10,3) must agree: calls only when it
                   is up, puts only when it is down; otherwise no trades (TREND_FILTER "0" disables).

v2.0 (Bank Nifty, monthly options):
  Instrument     : BANKNIFTY monthly options (the only Bank Nifty expiry). The contract rolls to the next
                   month when fewer than MIN_DTE (5) trading sessions remain.
  Break volume   : the 5m candle that makes the CHoCH / BOS must have Bank Nifty FUTURES volume of at
                   least VOL_BREAK_RATIO (1.2) x the average of the previous 20 candles.
  Room to target : no entry if a high-volume level (previous session's or today's point of control or
                   another high-volume node, from the futures volume profile, shifted to the index by
                   the futures premium) lies between the entry (+0.2R) and the first target.
  VOLUME_FILTERS : "1" = both volume checks block trades; "0" = they are only logged. If futures data
                   is unavailable the checks are skipped (logged) and the structure rules still apply.
  Records        : state_smc/setups.csv (every setup: armed / ignored / cancelled / blocked / entered)
                   and state_smc/trades.csv (every closed trade), for judging the filters later.
  Checks         : spot, targets and stops every POLL_SECONDS (5 s); candles are refetched only when a
                   new 5-minute candle exists.

State: state_smc/YYYY-MM-DD.json. Live chart: state_smc/chart.html (5m candles, swings, CHoCH/BOS level,
support/resistance, pullback zone, entry/stop/T1/T2, P&L; auto-refreshes). DRY_RUN=1 places no orders.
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

CONFIG = {
    "UNDERLYING": "BANKNIFTY",
    "INDEX_EXCHANGE": "NSE_INDEX",
    "OPTION_EXCHANGE": "NFO",
    "PRODUCT": "MIS",
    "ENTRY_INTERVAL": "5m",
    "BIAS_INTERVAL": "1h",
    "PIVOT_N": 3,                  # fractal width on the entry timeframe
    "BIAS_PIVOT_N": 2,             # fractal width on the bias timeframe
    "FVG_MIN_PCT": 0.10,           # minimum gap size, % of price
    "RETRACE_MIN": 0.38,           # retracement band when no FVG
    "RETRACE_MAX": 0.79,           # deeper than this cancels the setup
    "SETUP_TIMEOUT_CANDLES": 24,   # cancel an armed setup if no pullback within this many 5m candles
    "SUPPORT_BUFFER_PCT": 0.10,    # an armed setup is cancelled on a close this far beyond its support
    "STOP_BUFFER_PCT": 0.03,       # stop = pullback extreme -/+ this % (also used for the trailing stop)
    "MIN_STOP_PCT": 0.06,          # the stop is never closer to the entry than this %
    "MIN_DELTA": 0.60,             # buy the strike with |delta| >= this, closest to it
    "TREND_FILTER": "1",           # "1" = 1H Supertrend must agree with the 1H structure bias
    "ST_PERIOD": 10,
    "ST_MULTIPLIER": 3.0,
    "MIN_DTE": 5,                  # monthly contract; roll to next month below this many sessions
    "ENTRY_ORDER": "MARKET",       # "MARKET" (default) or "LIMIT" (at the offer, re-quoted once)
    "ENTRY_WAIT": 8,               # LIMIT entries only: seconds to wait at the offer
    "ENTRY_MAX_CHASE_PCT": 0.5,    # re-quote the entry once if the offer moved up by no more than this %
    "STOP_LIMIT_GAP_PCT": 1.0,     # stop-limit price = trigger - max(this % of trigger, STOP_LIMIT_GAP_ABS)
    "STOP_LIMIT_GAP_ABS": 3.0,
    "TARGET_WAIT": 20,             # seconds a target LIMIT rests at the target price before re-pricing
    "EXIT_WAIT": 5,                # seconds per re-price when chasing an exit
    "CHASE_TRIES": 3,
    "LOTS": 2,                     # lots per trade; forced even (minimum 2) so half can be booked at 1R
    "MAX_LOSS_PER_LOT": 1200.0,    # skip the setup if one lot's estimated loss at the stop exceeds this
    "T1_R": 1.0,
    "T2_R": 2.0,
    "ENTRY_FROM": "09:30",
    "ENTRY_TO": "14:30",
    "TIME_EXIT": "15:15",
    "BIAS_RANGE_BREAKS": "1",      # "1" = a 1H range break also sets the 1H structure bias (Supertrend must still agree)
    "RANGE_BREAKS": "1",           # "1" = a break out of a range (no clean up/down trend) is a setup when it agrees
                                   # with the 1H bias; "0" = only CHoCH / BOS, range breaks are logged and ignored
    "MAX_SETUPS_PER_DAY": 2,
    "MAX_GAP_PCT": 0.7,
    "GAP_WAIT_UNTIL": "10:00",
    "EVENT_DATES": "",             # comma-separated YYYY-MM-DD to skip (RBI, Budget, results ...)
    "ENTRY_HISTORY_DAYS": 7,
    "BIAS_HISTORY_DAYS": 30,
    "POLL_SECONDS": 5,             # spot / target / stop checks between candle closes
    "CHART_REFRESH_SECONDS": 5,    # browser auto-refresh of state_smc/chart.html
    "VOLUME_FILTERS": "1",         # "1" = volume checks block trades, "0" = log only
    "VOL_BREAK_RATIO": 1.2,        # break candle futures volume >= this x average of previous 20 candles
    "VP_BIN_POINTS": 25.0,         # volume-profile price bin
    "VP_HVN_RATIO": 0.75,          # a bin is a high-volume node if >= this x the busiest bin (and a local peak)
    "VP_INTERVAL": "1m",           # futures candles used for the profile (falls back to 5m)
    "VP_HISTORY_DAYS": 5,
    "VP_MIN_TODAY_CANDLES": 12,    # today's profile is used once this many 5m candles exist
    "VP_TODAY_BLOCKS": "0",        # "1" = today's developing levels (dPOC/dHVN) also block; "0" = only logged.
                                   # Today's POC usually sits right where a pullback returns to, so with
                                   # close targets it would block most setups; previous-session levels are fixed.
    "VP_ROOM_FROM_R": 0.2,         # levels closer than this x R to the entry are not treated as blockers
    "CHART_CANDLES": 90,           # 5m candles shown on the chart (90 = 7.5 h, a full session)
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 20,
    "STATE_DIR": str(Path.home() / "options-trader" / "strategies" / "state_smc"),
    "TELEGRAM_USER": "pabitra",
    "DRY_RUN": "0",
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

TAG = os.environ.get("STRATEGY_NAME", "BANKNIFTY_SMC_BUY")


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


def log_once(msg: str) -> None:
    if msg != _LAST_ONCE[0]:
        _LAST_ONCE[0] = msg
        log(msg)


def _bucket() -> int:
    """Changes ~10 s after each 5-minute boundary: when the broker has published the closed candle."""
    return int((time.time() - 10) // 300)


SETUP_COLS = ["time", "event", "dir", "kind", "level", "support", "zone_lo", "zone_hi", "fvg", "break_vol_ratio",
              "spot", "stop", "t1", "t2", "vp_blockers", "note"]
TRADE_COLS = ["entered", "closed", "side", "symbol", "qty", "entry_px", "entry_spot", "stop_initial", "t1", "t2",
              "kind", "fvg", "break_vol_ratio", "exit_reason", "realized"]


def _append_csv(name: str, cols: list, row: dict) -> None:
    if CONFIG["DRY_RUN"] == "1":
        return
    try:
        p = Path(CONFIG["STATE_DIR"]); p.mkdir(parents=True, exist_ok=True); p = p / name
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerow(row)
    except Exception as e:
        log(f"record failed: {e}")


def record_setup(event: str, s: dict | None, spot: float | None = None, **extra) -> None:
    s = s or {}
    fmt = lambda v: "" if v is None else (f"{v:.2f}" if isinstance(v, float) else v)
    row = {"time": now_ist().isoformat(timespec="seconds"), "event": event, "dir": s.get("dir"), "kind": s.get("kind"),
           "level": fmt(s.get("level")), "support": fmt(s.get("support")), "zone_lo": fmt(s.get("zone_lo")),
           "zone_hi": fmt(s.get("zone_hi")), "fvg": s.get("fvg"), "break_vol_ratio": fmt(s.get("break_vol_ratio")),
           "spot": fmt(spot)}
    row.update({k: fmt(v) for k, v in extra.items()})
    _append_csv("setups.csv", SETUP_COLS, row)


def tick_up(p: float, tick: float = 0.05) -> float:
    return round(math.ceil(round(p / tick, 6)) * tick, 2)


def tick_down(p: float, tick: float = 0.05) -> float:
    return round(math.floor(round(p / tick, 6)) * tick, 2)


def today_at(s: str) -> datetime:
    h, m = (int(x) for x in s.split(":"))
    return now_ist().replace(hour=h, minute=m, second=0, microsecond=0)


def ok(r) -> bool:
    return isinstance(r, dict) and r.get("status") == "success"


def state_path() -> Path:
    d = Path(CONFIG["STATE_DIR"]); d.mkdir(parents=True, exist_ok=True)
    return d / f"{today_ist():%Y-%m-%d}.json"


def load_state() -> dict:
    p = state_path()
    if p.exists():
        return json.loads(p.read_text())
    return {"date": str(today_ist()), "phase": "IDLE", "setups": 0, "trades": [], "setup": None, "trade": None}


def save_state(st: dict) -> None:
    st["updated"] = now_ist().isoformat()
    state_path().write_text(json.dumps(st, indent=2, default=str))


# --------------------------------------------------------------------------
# Market structure
# --------------------------------------------------------------------------
def pivots(df: pd.DataFrame, n: int) -> list[dict]:
    """Confirmed fractal pivots in time order: {'i', 'type': 'H'|'L', 'price', 'time'}."""
    hi, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
    out = []
    for i in range(n, len(df) - n):
        if hi[i] == max(hi[i - n:i + n + 1]) and (hi[i] > hi[i - n:i]).all():
            out.append({"i": i, "type": "H", "price": float(hi[i]), "time": df.index[i]})
        if lo[i] == min(lo[i - n:i + n + 1]) and (lo[i] < lo[i - n:i]).all():
            out.append({"i": i, "type": "L", "price": float(lo[i]), "time": df.index[i]})
    return out


def structure(pvts: list[dict]) -> dict:
    """Trend from the last two swing highs and lows. Returns {'trend', 'last_H', 'prev_H', 'last_L', 'prev_L'}."""
    hs = [p for p in pvts if p["type"] == "H"]
    ls = [p for p in pvts if p["type"] == "L"]
    out = {"trend": "none", "last_H": hs[-1] if hs else None, "prev_H": hs[-2] if len(hs) > 1 else None,
           "last_L": ls[-1] if ls else None, "prev_L": ls[-2] if len(ls) > 1 else None}
    if len(hs) > 1 and len(ls) > 1:
        hh, hl = hs[-1]["price"] > hs[-2]["price"], ls[-1]["price"] > ls[-2]["price"]
        lh, ll = hs[-1]["price"] < hs[-2]["price"], ls[-1]["price"] < ls[-2]["price"]
        out["trend"] = "up" if (hh and hl) else "down" if (lh and ll) else "range"
    return out


def detect_break(df: pd.DataFrame, pvts: list[dict], i: int) -> dict | None:
    """Did candle i CLOSE beyond the last confirmed swing (as of candle i)? Returns break info or None."""
    past = [p for p in pvts if p["i"] + int(CONFIG["PIVOT_N"]) <= i]   # pivots confirmed by candle i
    if not past:
        return None
    s = structure(past)
    close = float(df["close"].iloc[i])
    if s["last_H"] and close > s["last_H"]["price"]:
        kind = "CHoCH" if s["trend"] == "down" else "BOS" if s["trend"] == "up" else "BREAK"
        # support = last swing low before the broken high
        lows = [p for p in past if p["type"] == "L" and p["i"] < i]
        support = lows[-1] if lows else None
        if support:
            return {"dir": "BULL", "kind": kind, "i": i, "level": s["last_H"]["price"], "support": support["price"],
                    "support_i": support["i"], "time": df.index[i]}
    if s["last_L"] and close < s["last_L"]["price"]:
        kind = "CHoCH" if s["trend"] == "up" else "BOS" if s["trend"] == "down" else "BREAK"
        highs = [p for p in past if p["type"] == "H" and p["i"] < i]
        res = highs[-1] if highs else None
        if res:
            return {"dir": "BEAR", "kind": kind, "i": i, "level": s["last_L"]["price"], "support": res["price"],
                    "support_i": res["i"], "time": df.index[i]}
    return None


def find_fvg(df: pd.DataFrame, start_i: int, end_i: int, direction: str, price: float) -> dict | None:
    """Most recent qualifying 3-candle gap between start_i and end_i (inclusive)."""
    hi, lo = df["high"].to_numpy(float), df["low"].to_numpy(float)
    best = None
    for i in range(max(start_i + 2, 2), min(end_i, len(df) - 1) + 1):
        if direction == "BULL" and hi[i - 2] < lo[i]:
            z = (float(hi[i - 2]), float(lo[i]))
        elif direction == "BEAR" and lo[i - 2] > hi[i]:
            z = (float(hi[i]), float(lo[i - 2]))
        else:
            continue
        if (z[1] - z[0]) / price * 100.0 >= float(CONFIG["FVG_MIN_PCT"]):
            best = {"lo": z[0], "hi": z[1], "i": i}
    return best


def supertrend_dir(df: pd.DataFrame) -> str:
    """'UP' / 'DOWN' of Supertrend on completed candles (TradingView convention: -1 = up)."""
    _, direction = ta.supertrend(df["high"], df["low"], df["close"], int(CONFIG["ST_PERIOD"]), float(CONFIG["ST_MULTIPLIER"]))
    return "UP" if float(list(direction)[-1]) == -1.0 else "DOWN"


def combined_bias(df1h: pd.DataFrame) -> tuple[str, str, str]:
    """(bias used for trading, structure bias, Supertrend direction). Both must agree, else 'NONE'."""
    structure_bias = bias_from_1h(df1h)
    if CONFIG["TREND_FILTER"] != "1":
        return structure_bias, structure_bias, "off"
    try:
        st_dir = supertrend_dir(df1h)
    except Exception as e:
        log_once(f"Supertrend unavailable ({str(e)[:80]}): no trades")
        return "NONE", structure_bias, "n/a"
    agree = (structure_bias == "BULL" and st_dir == "UP") or (structure_bias == "BEAR" and st_dir == "DOWN")
    return (structure_bias if agree else "NONE"), structure_bias, st_dir


def bias_from_1h(df1h: pd.DataFrame) -> str:
    """'BULL' / 'BEAR' / 'NONE' from 1-hour structure (uptrend or bullish CHoCH -> BULL, mirror -> BEAR)."""
    pv = pivots(df1h, int(CONFIG["BIAS_PIVOT_N"]))
    s = structure(pv)
    last = len(df1h) - 1
    brk = None
    for i in range(max(0, last - 12), last + 1):   # any break in the last 12 hourly candles
        b = detect_break(df1h, pv, i)
        if b:
            brk = b
    kinds = ("CHoCH", "BOS", "BREAK") if CONFIG["BIAS_RANGE_BREAKS"] == "1" else ("CHoCH", "BOS")
    if brk and brk["kind"] in kinds:
        # "BREAK" = a 1H close beyond the last swing while the 1H swings form a range (e.g. a sharp fall
        # then a sharp recovery). Without it the bias reads NONE for hours on a trending day (19 Nov).
        return "BULL" if brk["dir"] == "BULL" else "BEAR"
    return "BULL" if s["trend"] == "up" else "BEAR" if s["trend"] == "down" else "NONE"


# --------------------------------------------------------------------------
# Volume: futures volume profile and break-candle volume
# --------------------------------------------------------------------------
def volume_profile(df: pd.DataFrame) -> dict | None:
    """Volume-at-price for one session from candles: each candle's volume is spread evenly over its range."""
    if df is None or len(df) == 0:
        return None
    step = float(CONFIG["VP_BIN_POINTS"])
    base = math.floor(float(df["low"].min()) / step) * step
    n = int((float(df["high"].max()) - base) // step) + 1
    vol = [0.0] * n
    for h, l, v in zip(df["high"].to_numpy(float), df["low"].to_numpy(float), df["volume"].to_numpy(float)):
        a, z = int((l - base) // step), int((h - base) // step)
        share = v / (z - a + 1)
        for k in range(a, z + 1):
            vol[k] += share
    total, top = sum(vol), max(vol)
    if total <= 0:
        return None
    poc_i = vol.index(top)
    lo_i = hi_i = poc_i
    acc = vol[poc_i]
    while acc < 0.7 * total and (lo_i > 0 or hi_i < n - 1):       # value area: 70 % of volume around the POC
        up = vol[hi_i + 1] if hi_i < n - 1 else -1.0
        dn = vol[lo_i - 1] if lo_i > 0 else -1.0
        if up >= dn:
            hi_i += 1; acc += up
        else:
            lo_i -= 1; acc += dn
    mid = lambda k: base + (k + 0.5) * step
    hvn = [mid(k) for k in range(n) if vol[k] >= float(CONFIG["VP_HVN_RATIO"]) * top
           and vol[k] >= vol[max(k - 1, 0)] and vol[k] >= vol[min(k + 1, n - 1)]]
    return {"poc": mid(poc_i), "vah": base + (hi_i + 1) * step, "val": base + lo_i * step, "hvn": hvn}


_VOL = {"bucket": None, "data": None}


def volume_context(b: "Broker", spot: float, idx_df: pd.DataFrame | None = None) -> dict | None:
    """Futures-based volume data, in INDEX terms (shifted by the futures premium). None if unavailable."""
    bucket = _bucket()
    if _VOL["bucket"] == bucket:
        return _VOL["data"]
    data = None
    try:
        f = b.fut_bars()
        # futures premium: futures close minus index close of the SAME 5-minute candle (falls back to the
        # live quote). Comparing a live quote with an older candle would shift every level.
        basis, basis_at = float(f["close"].iloc[-1]) - spot, "latest candle vs live quote"
        if idx_df is not None and len(idx_df):
            f5c = f["close"].groupby(f.index.floor("5min")).last()
            common = f5c.index.intersection(idx_df.index)
            if len(common):
                basis = float(f5c.loc[common[-1]]) - float(idx_df["close"].loc[common[-1]])
                basis_at = f"candle {common[-1]:%d-%b %H:%M}"
        days = sorted({t.date() for t in f.index})
        today = today_ist()
        prev_days = [d for d in days if d < today]
        prev = volume_profile(f[[t.date() == prev_days[-1] for t in f.index]]) if prev_days else None
        tdf = f[[t.date() == today for t in f.index]]
        vol5 = f["volume"].groupby(f.index.floor("5min")).sum()
        tod = volume_profile(tdf) if len(set(tdf.index.floor("5min"))) >= int(CONFIG["VP_MIN_TODAY_CANDLES"]) else None
        levels = []          # (label, index price, blocks trades?)
        if prev:
            levels += [("pPOC", prev["poc"] - basis, True), ("pVAH", prev["vah"] - basis, False), ("pVAL", prev["val"] - basis, False)]
            levels += [("pHVN", x - basis, True) for x in prev["hvn"] if abs(x - prev["poc"]) > 1]
        if tod:
            tb = CONFIG["VP_TODAY_BLOCKS"] == "1"
            levels += [("dPOC", tod["poc"] - basis, tb)]
            levels += [("dHVN", x - basis, tb) for x in tod["hvn"] if abs(x - tod["poc"]) > 1]
        data = {"basis": basis, "vol5": vol5, "levels": levels, "prev": prev, "today": tod}
        if not _VOL.get("announced"):
            _VOL["announced"] = True
            log(f"volume data OK: {b.fut_symbol()}, {len(f)} candles, last {f.index[-1]:%d-%b %H:%M}, "
                f"premium {basis:+.0f} pts ({basis_at}), levels "
                + ", ".join(f"{n} {px:.0f}" for n, px, _ in levels))
    except Exception as e:
        log_once(f"volume data unavailable, volume checks skipped: {str(e)[:140]}")
    _VOL.update(bucket=bucket, data=data)
    return data


def break_volume_ratio(vc: dict | None, candle_time) -> float | None:
    """Futures volume of the 5m candle at candle_time / average of the previous 20 candles."""
    if not vc:
        return None
    v5 = vc["vol5"]
    if candle_time not in v5.index:
        return None
    k = v5.index.get_loc(candle_time)
    prior = v5.iloc[max(0, k - 20):k]
    if len(prior) < 5 or float(prior.mean()) <= 0:
        return None
    return float(v5.iloc[k]) / float(prior.mean())


def levels_in_the_way(vc: dict | None, d: int, entry: float, R: float, t1: float, blocking_only: bool = True) -> list:
    """High-volume levels between the entry (+ a small margin) and the first target."""
    if not vc:
        return []
    a = entry + d * float(CONFIG["VP_ROOM_FROM_R"]) * R
    lo, hi = (a, t1) if d == 1 else (t1, a)
    return [(name, px) for name, px, blocks in vc["levels"]
            if (blocks or not blocking_only) and name not in ("pVAH", "pVAL") and lo <= px <= hi]


# --------------------------------------------------------------------------
# Broker
# --------------------------------------------------------------------------
class Broker:
    def __init__(self):
        key = os.environ.get("OPENALGO_API_KEY") or os.environ.get("OPENALGO_APIKEY")
        host = os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000")
        if not key:
            raise SystemExit("OPENALGO_API_KEY not set")
        self.c = api(api_key=key, host=host)
        self.dry = CONFIG["DRY_RUN"] == "1"
        self._cache = {}
        self._fut = None

    def _history(self, symbol: str, exchange: str, interval: str, days: int) -> pd.DataFrame:
        """Completed candles, cached until the next 5-minute candle is available."""
        key, bucket = (symbol, interval, days), _bucket()
        hit = self._cache.get(key)
        if hit and hit[0] == bucket:
            return hit[1]
        end = today_ist(); start = end - timedelta(days=days)
        df = self.c.history(symbol=symbol, exchange=exchange, interval=interval, start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns"):
            if hit:
                log_once(f"history {symbol} {interval} failed, using cached candles: {str(df)[:120]}")
                return hit[1]
            raise RuntimeError(f"history {symbol} {interval} failed: {df}")
        idx = pd.DatetimeIndex(df.index)
        df.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
        mins = {"1m": 1, "5m": 5, "15m": 15, "1h": 60}[interval]
        if len(df) and df.index[-1] + timedelta(minutes=mins) > now_ist():
            df = df.iloc[:-1]
        self._cache[key] = (bucket, df)
        return df

    def bars(self, interval: str, days: int) -> pd.DataFrame:
        return self._history(CONFIG["UNDERLYING"], CONFIG["INDEX_EXCHANGE"], interval, days)

    def refetch(self, interval: str, days: int) -> None:
        """Forget the cached index candles (used when the just-closed candle was not published yet)."""
        self._cache.pop((CONFIG["UNDERLYING"], interval, days), None)

    def fut_symbol(self) -> str:
        if self._fut and self._fut[0] == today_ist():
            return self._fut[1]
        r = self.c.expiry(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["OPTION_EXCHANGE"], instrumenttype="futures")
        if not ok(r):
            raise RuntimeError(f"futures expiry failed: {r}")
        d = min(x for x in (datetime.strptime(v, "%d-%b-%y").date() for v in r["data"]) if x >= today_ist())
        sym = f"{CONFIG['UNDERLYING']}{d:%d%b%y}FUT".upper()
        self._fut = (today_ist(), sym)
        return sym

    def fut_bars(self) -> pd.DataFrame:
        """Near-month futures candles with volume (1m, or 5m if 1m is not available)."""
        sym, days = self.fut_symbol(), int(CONFIG["VP_HISTORY_DAYS"])
        try:
            df = self._history(sym, CONFIG["OPTION_EXCHANGE"], CONFIG["VP_INTERVAL"], days)
        except Exception as e:
            log_once(f"futures {CONFIG['VP_INTERVAL']} history failed ({str(e)[:80]}); using 5m")
            df = self._history(sym, CONFIG["OPTION_EXCHANGE"], "5m", days)
        if "volume" not in df.columns or float(df["volume"].sum()) <= 0:
            raise RuntimeError("futures candles carry no volume")
        return df

    def spot_quote(self) -> dict:
        r = self.c.quotes(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"index quote failed: {r}")
        return r["data"]

    def opt_quote(self, symbol: str) -> dict:
        r = self.c.quotes(symbol=symbol, exchange=CONFIG["OPTION_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"quote failed {symbol}: {r}")
        d = r["data"]; ltp = float(d["ltp"])
        return {"ltp": ltp, "bid": float(d.get("bid") or 0) or ltp, "ask": float(d.get("ask") or 0) or ltp}

    def ltp(self, symbol: str) -> float:
        return self.opt_quote(symbol)["ltp"]

    # ---- order primitives (DRY_RUN uses a small built-in paper engine) ----
    def _place(self, symbol: str, action: str, qty: int, price_type: str, price: float = 0.0, trigger: float = 0.0) -> str:
        if self.dry:
            self._dry_n = getattr(self, "_dry_n", 0) + 1
            oid = f"DRY{self._dry_n}"
            self._dry_orders = getattr(self, "_dry_orders", {})
            self._dry_orders[oid] = {"symbol": symbol, "action": action, "qty": qty, "type": price_type, "price": price,
                                     "trigger": trigger, "status": "trigger pending" if price_type == "SL" else "open", "avg": 0.0}
            log(f"PAPER {action} {qty} {symbol} {price_type} price {price} trigger {trigger} ({oid})")
            return oid
        r = self.c.placeorder(strategy=TAG, symbol=symbol, action=action, exchange=CONFIG["OPTION_EXCHANGE"],
                              price_type=price_type, product=CONFIG["PRODUCT"], quantity=qty,
                              price=str(price), trigger_price=str(trigger))
        if not ok(r):
            raise RuntimeError(f"placeorder {price_type} {action} {symbol} failed: {r}")
        return str(r["orderid"])

    def _status(self, oid: str) -> tuple[str, float]:
        """(status, average price). status: open / trigger pending / complete / cancelled / rejected / unknown."""
        if self.dry:
            o = self._dry_orders[oid]
            if o["status"] in ("complete", "cancelled"):
                return o["status"], o["avg"]
            q = self.opt_quote(o["symbol"])
            if o["type"] == "SL" and o["status"] == "trigger pending" and q["ltp"] <= o["trigger"]:
                o["status"] = "open"                                   # triggered: now a resting limit order
            if o["status"] == "open":
                fill = None
                if o["type"] == "MARKET":
                    fill = q["ask"] if o["action"] == "BUY" else q["bid"]
                elif o["action"] == "BUY" and q["ask"] <= o["price"]:
                    fill = min(o["price"], q["ask"])
                elif o["action"] == "SELL" and q["bid"] >= o["price"]:
                    fill = min(o["trigger"], q["bid"]) if o["type"] == "SL" else max(o["price"], q["bid"])
                if fill is not None:
                    o["status"], o["avg"] = "complete", float(fill)
                    pos = self._dry_pos = getattr(self, "_dry_pos", {})
                    pos[o["symbol"]] = pos.get(o["symbol"], 0) + (o["qty"] if o["action"] == "BUY" else -o["qty"])
            return o["status"], o["avg"]
        s = self.c.orderstatus(order_id=oid, strategy=TAG)
        if not ok(s):
            return "unknown", 0.0
        return str(s["data"].get("order_status", "")).lower(), float(s["data"].get("average_price") or 0)

    def _modify(self, oid: str, symbol: str, action: str, qty: int, price_type: str, price: float, trigger: float = 0.0) -> bool:
        if self.dry:
            o = self._dry_orders[oid]
            if o["status"] in ("complete", "cancelled"):
                return False
            o.update(qty=qty, price=price)
            if price_type == "SL" and o["status"] == "trigger pending":
                o["trigger"] = trigger
            return True
        r = self.c.modifyorder(order_id=oid, strategy=TAG, symbol=symbol, action=action, exchange=CONFIG["OPTION_EXCHANGE"],
                               price_type=price_type, product=CONFIG["PRODUCT"], quantity=qty, price=str(price),
                               trigger_price=str(trigger))
        if not ok(r):
            log(f"modify {oid} failed: {str(r)[:160]}")
        return ok(r)

    def _cancel(self, oid: str) -> bool:
        if self.dry:
            o = self._dry_orders[oid]
            if o["status"] == "complete":
                return False
            o["status"] = "cancelled"
            return True
        r = self.c.cancelorder(order_id=oid, strategy=TAG)
        return ok(r)

    def cancel_confirmed(self, oid: str) -> tuple[str, float]:
        """Cancel and confirm. Returns the final status: 'cancelled' / 'complete' / 'rejected', or the
        still-live status if the cancel could not be confirmed (the caller must then NOT sell the same lots)."""
        stt, avg = "unknown", 0.0
        for _ in range(3):
            self._cancel(oid)
            time.sleep(1)
            stt, avg = self._status(oid)
            if stt in ("cancelled", "complete", "rejected"):
                break
        return stt, avg

    def _wait(self, oid: str, seconds: int) -> tuple[str, float]:
        stt, avg = self._status(oid)
        for _ in range(max(0, int(seconds))):
            if stt in ("complete", "rejected", "cancelled"):
                break
            time.sleep(1)
            stt, avg = self._status(oid)
        return stt, avg

    def position_qty(self, symbol: str) -> int | None:
        if self.dry:
            return getattr(self, "_dry_pos", {}).get(symbol, 0)
        r = self.c.positionbook()
        if not ok(r):
            return None
        for p_ in r["data"]:
            if p_.get("symbol") == symbol and p_.get("exchange") == CONFIG["OPTION_EXCHANGE"]:
                return int(float(p_.get("quantity", 0)))
        return 0

    # ---- order logic ----
    def buy_entry(self, symbol: str, qty: int) -> tuple[float, int]:
        """Buy at market (default) or with a LIMIT at the offer. Returns (fill price, filled quantity);
        (0, 0) if nothing was filled. Shoonya takes no true market orders through the API: OpenAlgo
        sends a 'market' request as a protected limit just through the offer, so it fills at once."""
        if CONFIG["ENTRY_ORDER"].upper() == "MARKET":
            oid = self._place(symbol, "BUY", qty, "MARKET")
            stt, avg = self._wait(oid, int(CONFIG["FILL_TIMEOUT_SECONDS"]))
            if stt == "rejected":
                raise RuntimeError(f"entry order {oid} rejected")
            if stt != "complete":
                stt, avg = self.cancel_confirmed(oid)
            if stt == "complete":
                log(f"FILLED BUY {qty} {symbol} @ {avg} (market)")
                return float(avg or self.ltp(symbol)), qty
            held = self.position_qty(symbol) or 0
            if held > 0:
                log(f"entry partially filled: holding {held} of {qty} {symbol}")
                return self.ltp(symbol), held
            return 0.0, 0
        price = tick_up(self.opt_quote(symbol)["ask"])
        oid = self._place(symbol, "BUY", qty, "LIMIT", price)
        stt, avg = self._wait(oid, int(CONFIG["ENTRY_WAIT"]))
        if stt == "rejected":
            raise RuntimeError(f"entry order {oid} rejected")
        if stt != "complete":
            p2 = tick_up(self.opt_quote(symbol)["ask"])
            if p2 <= price * (1 + float(CONFIG["ENTRY_MAX_CHASE_PCT"]) / 100) and self._modify(oid, symbol, "BUY", qty, "LIMIT", p2):
                price = p2
                stt, avg = self._wait(oid, int(CONFIG["ENTRY_WAIT"]))
        if stt != "complete":
            self._cancel(oid); time.sleep(1)
            stt, avg = self._status(oid)
        if stt == "complete":
            log(f"FILLED BUY {qty} {symbol} @ {avg or price} (limit {price})")
            return float(avg or price), qty
        held = self.position_qty(symbol) or 0             # a partial fill before the cancel
        if held > 0:
            log(f"entry partially filled: holding {held} of {qty} {symbol}")
            return price, held
        return 0.0, 0

    def stop_prices(self, trigger: float) -> tuple[float, float]:
        trigger = tick_down(max(trigger, 0.10))
        gap = max(trigger * float(CONFIG["STOP_LIMIT_GAP_PCT"]) / 100, float(CONFIG["STOP_LIMIT_GAP_ABS"]))
        return trigger, tick_down(max(trigger - gap, 0.05))

    def place_stop(self, symbol: str, qty: int, trigger: float) -> str:
        trg, lim = self.stop_prices(trigger)
        return self._place(symbol, "SELL", qty, "SL", lim, trg)

    def move_stop(self, oid: str, symbol: str, qty: int, trigger: float) -> bool:
        trg, lim = self.stop_prices(trigger)
        return self._modify(oid, symbol, "SELL", qty, "SL", lim, trg)

    def sell_exit(self, symbol: str, qty: int, limit_price: float | None = None, keep: int = 0) -> float:
        """Sell qty. With limit_price: rest there TARGET_WAIT s; then (or without it) LIMIT at the bid,
        re-priced CHASE_TRIES times; last resort MARKET. `keep` = quantity that must stay in the position."""
        bid = self.opt_quote(symbol)["bid"]
        price = tick_up(limit_price) if limit_price else tick_down(bid)
        oid = self._place(symbol, "SELL", qty, "LIMIT", price)
        stt, avg = self._wait(oid, int(CONFIG["TARGET_WAIT"] if limit_price else CONFIG["EXIT_WAIT"]))
        tries = 0
        while stt not in ("complete", "rejected", "cancelled") and tries < int(CONFIG["CHASE_TRIES"]):
            price = tick_down(self.opt_quote(symbol)["bid"])
            self._modify(oid, symbol, "SELL", qty, "LIMIT", price)
            stt, avg = self._wait(oid, int(CONFIG["EXIT_WAIT"])); tries += 1
        if stt == "complete":
            log(f"FILLED SELL {qty} {symbol} @ {avg or price}")
            return float(avg or price)
        if stt not in ("rejected", "cancelled"):
            self._cancel(oid); time.sleep(1)
            stt, avg = self._status(oid)
            if stt == "complete":
                return float(avg or price)
        held = self.position_qty(symbol)
        rem = qty if held is None else max(0, min(qty, held - keep))     # never sell more than is held
        if rem <= 0:
            return float(avg or price)
        _, px = self.market_order(symbol, "SELL", rem)
        return px

    def expiry(self) -> tuple[date, int]:
        r = self.c.expiry(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["OPTION_EXCHANGE"], instrumenttype="options")
        if not ok(r):
            raise RuntimeError(f"expiry failed: {r}")
        hol = set()
        for yr in {today_ist().year, today_ist().year + 1}:
            h = self.c.holidays(year=yr)
            if ok(h):
                hol |= {datetime.strptime(x["date"], "%Y-%m-%d").date() for x in h["data"]
                        if x.get("holiday_type") == "TRADING_HOLIDAY" and "NFO" in x.get("closed_exchanges", [])}
        for s in sorted(datetime.strptime(x, "%d-%b-%y").date() for x in r["data"]):
            if s < today_ist():
                continue
            n, d = 0, today_ist()
            while d <= s:
                if d.weekday() < 5 and d not in hol:
                    n += 1
                d += timedelta(days=1)
            if n >= int(CONFIG["MIN_DTE"]):
                return s, n
        raise RuntimeError("no expiry with enough DTE")

    def pick_option(self, side: str, expiry: date) -> dict:
        exp = f"{expiry:%d%b%y}".upper()
        r = self.c.optionchain(underlying=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"], expiry_date=exp,
                               strike_count=CONFIG["CHAIN_STRIKE_COUNT"], with_greeks=True)
        if not ok(r):
            raise RuntimeError(f"optionchain failed: {r}")
        key = side.lower()
        cands = [dict(strike=float(row["strike"]), **row[key]) for row in r["chain"] if row.get(key) and row[key].get("ltp")]
        with_d = [c for c in cands if c.get("delta") not in (None, "")]
        if not with_d:
            raise RuntimeError("chain has no deltas")
        floor = float(CONFIG["MIN_DELTA"])
        above = [c for c in with_d if abs(float(c["delta"])) >= floor]
        best = (min(above, key=lambda c: abs(float(c["delta"]))) if above
                else max(with_d, key=lambda c: abs(float(c["delta"]))))
        best["delta"] = abs(float(best["delta"]))
        return best

    def market_order(self, symbol: str, action: str, qty: int) -> tuple[str, float]:
        if self.dry:
            oid = self._place(symbol, action, qty, "MARKET"); stt, px = self._status(oid); return oid, px
        r = self.c.placeorder(strategy=TAG, symbol=symbol, action=action, exchange=CONFIG["OPTION_EXCHANGE"],
                              price_type="MARKET", product=CONFIG["PRODUCT"], quantity=qty)
        if not ok(r):
            raise RuntimeError(f"placeorder {action} {symbol} failed: {r}")
        oid = str(r["orderid"]); deadline = time.time() + CONFIG["FILL_TIMEOUT_SECONDS"]
        while time.time() < deadline:
            s = self.c.orderstatus(order_id=oid, strategy=TAG)
            if ok(s):
                stt = str(s["data"].get("order_status", "")).lower()
                if stt == "complete":
                    px = float(s["data"].get("average_price") or 0); log(f"FILLED {action} {qty} {symbol} @ {px}"); return oid, px
                if stt in ("rejected", "cancelled"):
                    raise RuntimeError(f"order {oid} {stt}: {s['data']}")
            time.sleep(1)
        raise RuntimeError(f"order {oid} not filled in time; CHECK ORDER BOOK")

    def alert(self, msg: str) -> None:
        log(f"ALERT: {msg}")
        if CONFIG["TELEGRAM_USER"]:
            try:
                self.c.telegram(username=CONFIG["TELEGRAM_USER"], message=f"[{TAG}] {msg}")
            except Exception as e:
                log(f"telegram failed: {e}")


# --------------------------------------------------------------------------
# Setup state machine (runs on each completed 5m candle)
# --------------------------------------------------------------------------
def on_candle(b: Broker, st: dict, df: pd.DataFrame, bias: str, vc: dict | None = None) -> None:
    i = len(df) - 1
    c = df.iloc[i]
    price = float(c["close"])
    pv = pivots(df, int(CONFIG["PIVOT_N"]))
    phase = st["phase"]
    setup = st.get("setup")

    # ---- manage an open trade on candle close (structure-based rules) ----
    if phase == "IN_TRADE":
        t = st["trade"]
        d = 1 if t["dir"] == "BULL" else -1
        if (price - t["stop"]) * d <= 0:
            return exit_trade(b, st, f"stop: 5m close {price:.2f} beyond {t['stop']:.2f}")
        opp = detect_break(df, pv, i)
        if opp and opp["dir"] != t["dir"] and opp["kind"] == "CHoCH":
            return exit_trade(b, st, f"opposite CHoCH on 5m at {price:.2f}")
        if t.get("t1_done"):
            # trail under the latest confirmed swing in our favour
            swings = [p for p in pv if p["type"] == ("L" if d == 1 else "H") and p["i"] > t["entry_i"]]
            if swings:
                new_stop = swings[-1]["price"] * (1 - d * float(CONFIG["STOP_BUFFER_PCT"]) / 100)
                if (new_stop - t["stop"]) * d > 0:
                    t["stop"] = new_stop
                    new_px = tick_down(t["entry_px"] + t["delta"] * (new_stop - t["entry_spot"]) * d)
                    if new_px > t.get("stop_px", 0):
                        t["stop_px"] = new_px
                        if t.get("stop_oid") and not b.move_stop(t["stop_oid"], t["symbol"], t["qty_open"], new_px):
                            log("could not move the resting stop while trailing")
                    log(f"trail stop -> index {new_stop:.2f}, option {t.get('stop_px')}"); save_state(st)
        return

    # ---- look for a new break / manage an armed setup ----
    if phase in ("IDLE", "ARMED", "WAIT_CONFIRM"):
        if phase == "IDLE":
            if st["setups"] >= int(CONFIG["MAX_SETUPS_PER_DAY"]):
                return
            brk = detect_break(df, pv, i)
            if not brk:
                return
            if brk["kind"] == "BREAK":
                # close beyond the last swing while structure is a range (lower high + higher low, or the
                # reverse): taken only with RANGE_BREAKS=1 and, like every setup, only with the 1H bias
                key = f"range:{brk['dir']}:{brk['level']}"
                if CONFIG["RANGE_BREAKS"] != "1":
                    if st.get("last_ignored") != key:
                        st["last_ignored"] = key
                        log(f"range BREAK {brk['dir']} at {price:.2f} (level {brk['level']:.2f}) ignored: "
                            f"structure is a range, RANGE_BREAKS is off")
                        record_setup("ignored_range_break", brk, price)
                    return
                if bias == brk["dir"] and st.get("last_range_seen") != key:
                    st["last_range_seen"] = key
                    log(f"range BREAK {brk['dir']} at {price:.2f} (level {brk['level']:.2f}) agrees with the 1H bias: "
                        f"treated as a setup")
            if bias != brk["dir"]:
                key = f"{brk['dir']}:{brk['level']}"
                if st.get("last_ignored") != key:
                    log(f"{brk['kind']} {brk['dir']} at {price:.2f} ignored: 1H bias {bias}")
                    st["last_ignored"] = key
                return
            vr = break_volume_ratio(vc, df.index[i])
            if vr is not None and vr < float(CONFIG["VOL_BREAK_RATIO"]):
                key = f"vol:{brk['dir']}:{brk['level']}"
                if st.get("last_ignored") != key:
                    st["last_ignored"] = key
                    blocking = CONFIG["VOLUME_FILTERS"] == "1"
                    log(f"{brk['kind']} {brk['dir']} at {price:.2f}: break volume only {vr:.2f}x average"
                        + (" -> ignored" if blocking else " (log only)"))
                    record_setup("ignored_low_volume" if blocking else "low_volume_logged",
                                 {**brk, "break_vol_ratio": vr}, price)
                if CONFIG["VOLUME_FILTERS"] == "1":
                    return
            leg_lo, leg_hi = (brk["support"], float(df["high"].iloc[brk["support_i"]:i + 1].max())) if brk["dir"] == "BULL" \
                else (float(df["low"].iloc[brk["support_i"]:i + 1].min()), brk["support"])
            fvg = find_fvg(df, brk["support_i"], i, brk["dir"], price)
            d = 1 if brk["dir"] == "BULL" else -1
            leg = leg_hi - leg_lo
            if fvg:
                zone = (fvg["lo"], fvg["hi"])
            elif brk["dir"] == "BULL":
                zone = (leg_hi - leg * float(CONFIG["RETRACE_MAX"]), leg_hi - leg * float(CONFIG["RETRACE_MIN"]))
            else:
                zone = (leg_lo + leg * float(CONFIG["RETRACE_MIN"]), leg_lo + leg * float(CONFIG["RETRACE_MAX"]))
            st["setup"] = {"dir": brk["dir"], "kind": brk["kind"], "break_i": i, "break_time": str(brk["time"]),
                           "level": brk["level"], "support": brk["support"], "support_i": brk["support_i"],
                           "leg_lo": leg_lo, "leg_hi": leg_hi, "fvg": bool(fvg), "zone_lo": zone[0], "zone_hi": zone[1],
                           "zone_i": fvg["i"] if fvg else i,      # candle that formed the zone; a touch must come later
                           "break_vol_ratio": vr,
                           "deadline_i": i + int(CONFIG["SETUP_TIMEOUT_CANDLES"])}
            st["phase"] = "ARMED"
            save_state(st)
            record_setup("armed", st["setup"], price)
            log(f"ARMED {brk['dir']} {brk['kind']} @ {price:.2f}: level {brk['level']:.2f}, support {brk['support']:.2f}, "
                f"zone {zone[0]:.2f}-{zone[1]:.2f} ({'FVG' if fvg else 'retrace band'})"
                + (f", break volume {vr:.2f}x" if vr is not None else ", break volume n/a"))
            b.alert(f"setup armed: {brk['dir']} {brk['kind']} at {price:.2f}; waiting for pullback into {zone[0]:.0f}-{zone[1]:.0f}, support {brk['support']:.0f}")
            return

        # ARMED or WAIT_CONFIRM
        d = 1 if setup["dir"] == "BULL" else -1
        inval = setup["support"] * (1 - d * float(CONFIG["SUPPORT_BUFFER_PCT"]) / 100)
        if (price - inval) * d <= 0:
            log(f"setup cancelled: close {price:.2f} beyond support {setup['support']:.2f}")
            record_setup("cancelled_support_broken", setup, price)
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        leg = setup["leg_hi"] - setup["leg_lo"]
        deep = setup["leg_hi"] - leg * float(CONFIG["RETRACE_MAX"]) if d == 1 else setup["leg_lo"] + leg * float(CONFIG["RETRACE_MAX"])
        if (float(c["low"] if d == 1 else c["high"]) - deep) * d < 0:
            log(f"setup cancelled: retracement deeper than {CONFIG['RETRACE_MAX']:.0%}")
            record_setup("cancelled_deep_retrace", setup, price)
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        if i > setup["deadline_i"] and phase == "ARMED":
            log("setup expired: no pullback in time")
            record_setup("expired_no_pullback", setup, price)
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        # extend the leg while price keeps going without a pullback; a retrace band follows the leg,
        # and a newly formed FVG inside the extended leg replaces the band
        if phase == "ARMED":
            if d == 1 and float(c["high"]) > setup["leg_hi"]:
                setup["leg_hi"] = float(c["high"])
            if d == -1 and float(c["low"]) < setup["leg_lo"]:
                setup["leg_lo"] = float(c["low"])
            leg = setup["leg_hi"] - setup["leg_lo"]
            fvg = find_fvg(df, setup["support_i"], i, setup["dir"], price)
            if fvg:
                setup["fvg"], setup["zone_lo"], setup["zone_hi"], setup["zone_i"] = True, fvg["lo"], fvg["hi"], fvg["i"]
            elif d == 1:
                setup["zone_lo"], setup["zone_hi"] = setup["leg_hi"] - leg * float(CONFIG["RETRACE_MAX"]), setup["leg_hi"] - leg * float(CONFIG["RETRACE_MIN"])
            else:
                setup["zone_lo"], setup["zone_hi"] = setup["leg_lo"] + leg * float(CONFIG["RETRACE_MIN"]), setup["leg_lo"] + leg * float(CONFIG["RETRACE_MAX"])
        touched = i > setup.get("zone_i", setup["break_i"]) and (
            (float(c["low"]) <= setup["zone_hi"]) if d == 1 else (float(c["high"]) >= setup["zone_lo"]))
        if phase == "ARMED" and touched:
            setup["pull_i"] = i                      # first candle of the pullback: the stop goes beyond its extreme
            st["phase"] = "WAIT_CONFIRM"; save_state(st)
            log(f"pullback into zone at candle {df.index[i]}; waiting for confirmation")
            phase = "WAIT_CONFIRM"
        if phase == "WAIT_CONFIRM":
            prev = df.iloc[i - 1]
            bullish = price > float(c["open"]) and price > float(prev["high"])
            bearish = price < float(c["open"]) and price < float(prev["low"])
            if (d == 1 and bullish) or (d == -1 and bearish):
                now = now_ist()
                if not (today_at(CONFIG["ENTRY_FROM"]) <= now <= today_at(CONFIG["ENTRY_TO"])):
                    log("confirmation outside entry window; setup dropped")
                    record_setup("dropped_outside_window", setup, price)
                    st["phase"], st["setup"] = "IDLE", None; save_state(st); return
                enter_trade(b, st, setup, price, i, vc, df)


def enter_trade(b: Broker, st: dict, setup: dict, spot: float, i: int, vc: dict | None = None,
                df: pd.DataFrame | None = None) -> None:
    d = 1 if setup["dir"] == "BULL" else -1
    side = "CE" if d == 1 else "PE"
    # stop: just beyond the pullback's extreme, never closer than MIN_STOP_PCT to the entry
    if df is not None and len(df):
        seg = df.iloc[max(0, int(setup.get("pull_i", i))):i + 1]
        extreme = float(seg["low"].min()) if d == 1 else float(seg["high"].max())
    else:
        extreme = spot
    stop = extreme * (1 - d * float(CONFIG["STOP_BUFFER_PCT"]) / 100)
    min_dist = spot * float(CONFIG["MIN_STOP_PCT"]) / 100
    if (spot - stop) * d < min_dist:
        stop = spot - d * min_dist
    dist = (spot - stop) * d
    if dist <= 0:
        log("stop distance <= 0; setup dropped"); st["phase"], st["setup"] = "IDLE", None; save_state(st); return
    t1_spot = spot + d * dist * float(CONFIG["T1_R"])
    t2_spot = spot + d * dist * float(CONFIG["T2_R"])
    blockers = levels_in_the_way(vc, d, spot, dist, t1_spot)
    if blockers:
        txt = ", ".join(f"{n} {px:.0f}" for n, px in blockers)
        if CONFIG["VOLUME_FILTERS"] == "1":
            log(f"no room to first target {t1_spot:.0f}: high-volume level(s) in the way ({txt}); setup dropped")
            record_setup("blocked_volume_level", setup, spot, stop=stop, t1=t1_spot, t2=t2_spot, vp_blockers=txt)
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        log(f"high-volume level(s) before first target ({txt}) (log only)")
    blockers = levels_in_the_way(vc, d, spot, dist, t1_spot, blocking_only=False)   # for the record, incl. today's levels
    expiry, dte = b.expiry()
    opt = b.pick_option(side, expiry)
    lot = int(opt.get("lotsize") or 0)
    delta = float(opt["delta"])
    risk_per_lot = delta * dist * lot
    if risk_per_lot > float(CONFIG["MAX_LOSS_PER_LOT"]):
        log(f"estimated loss per lot {risk_per_lot:.0f} (stop {dist:.0f} pts away, delta {delta:.2f}) exceeds "
            f"{CONFIG['MAX_LOSS_PER_LOT']:.0f}; setup dropped")
        record_setup("dropped_risk_too_large", setup, spot, stop=stop, t1=t1_spot, t2=t2_spot,
                     note=f"per-lot loss {risk_per_lot:.0f}, stop {dist:.0f} pts")
        st["phase"], st["setup"] = "IDLE", None; save_state(st); return
    lots = max(2, int(CONFIG["LOTS"]) - int(CONFIG["LOTS"]) % 2)        # always even, minimum 2
    qty = lots * lot
    px, qty = b.buy_entry(opt["symbol"], qty)
    if qty <= 0:
        log("entry order was not filled; setup dropped")
        record_setup("dropped_entry_not_filled", setup, spot, stop=stop, t1=t1_spot, t2=t2_spot)
        st["phase"], st["setup"] = "IDLE", None; save_state(st); return
    lots = qty // lot
    prem_R = delta * dist                                   # option-price move expected for 1R on the index
    stop_px = tick_down(max(px - prem_R, 0.10))
    t1_px, t2_px = tick_up(px + prem_R * float(CONFIG["T1_R"])), tick_up(px + prem_R * float(CONFIG["T2_R"]))
    stop_oid = None
    try:
        stop_oid = b.place_stop(opt["symbol"], qty, stop_px)
    except Exception as e:
        b.alert(f"could NOT place the resting stop order ({str(e)[:120]}); the script's own stops still apply")
    R = dist
    t = {"dir": setup["dir"], "side": side, "symbol": opt["symbol"], "strike": opt["strike"], "delta": delta,
         "expiry": str(expiry), "qty": qty, "qty_open": qty, "lot": lot, "entry_px": px, "entry_spot": spot,
         "entry_i": i, "entry_time": now_ist().isoformat(), "stop": stop, "stop_initial": stop, "R": R,
         "t1": spot + d * R * float(CONFIG["T1_R"]), "t2": spot + d * R * float(CONFIG["T2_R"]),
         "t1_done": False, "setup": setup, "realized": 0.0,
         "stop_px": stop_px, "t1_px": t1_px, "t2_px": t2_px, "stop_oid": stop_oid, "stop_qty": qty if stop_oid else 0}
    st["trade"], st["phase"], st["setup"] = t, "IN_TRADE", None
    st["setups"] += 1
    save_state(st)
    record_setup("entered", setup, spot, stop=stop, t1=t["t1"], t2=t["t2"],
                 vp_blockers=", ".join(f"{n} {px:.0f}" for n, px in blockers), note=f"{opt['symbol']} x{qty} @{px}")
    b.alert(f"ENTERED {side} {opt['symbol']} x{qty} ({lots} lots) @{px} (delta {delta:.2f}) | spot {spot:.0f} stop {stop:.0f} "
            f"({dist:.0f} pts) T1 {t['t1']:.0f} T2 {t['t2']:.0f} | option stop {stop_px} (resting order "
            f"{'placed' if stop_oid else 'NOT placed'}), targets {t1_px} / {t2_px} | est. loss at stop {risk_per_lot * lots:.0f} | "
            f"{setup['kind']} + {'FVG' if setup['fvg'] else 'retrace'} + confirmation")


def _book(st: dict, qty: int, px: float, why: str) -> None:
    t = st["trade"]
    pnl = (px - t["entry_px"]) * qty
    t["realized"] += pnl; t["qty_open"] -= qty
    t.setdefault("exits", []).append({"time": now_ist().isoformat(), "qty": qty, "px": px, "pnl": pnl, "why": why})
    save_state(st)
    log(f"EXIT {qty} @{px} ({why}) pnl {pnl:+.0f}")


def _finish(b: Broker, st: dict, why: str) -> None:
    t = st["trade"]
    t["closed"] = now_ist().isoformat(); t["exit_reason"] = why
    _append_csv("trades.csv", TRADE_COLS, {
        "entered": t.get("entry_time"), "closed": t["closed"], "side": t["side"], "symbol": t["symbol"], "qty": t["qty"],
        "entry_px": t["entry_px"], "entry_spot": f'{t["entry_spot"]:.2f}', "stop_initial": f'{t.get("stop_initial", t["stop"]):.2f}',
        "t1": f'{t["t1"]:.2f}', "t2": f'{t["t2"]:.2f}', "kind": t["setup"].get("kind"), "fvg": t["setup"].get("fvg"),
        "break_vol_ratio": t["setup"].get("break_vol_ratio"), "exit_reason": why, "realized": f'{t["realized"]:.0f}'})
    st["trades"].append(t); st["trade"], st["phase"] = None, "IDLE"
    save_state(st)
    b.alert(f"CLOSED ({why}): P&L {t['realized']:+.0f}")


def _release_stop(b: Broker, st: dict) -> str:
    """Cancel the resting stop before a script exit.
    'released' = safe to sell; 'filled' = the stop already sold the position; 'stuck' = the cancel could
    not be confirmed, so nothing may be sold (selling as well could leave a short position)."""
    t = st["trade"]
    oid = t.get("stop_oid")
    if not oid:
        return "released"
    stt, avg = b.cancel_confirmed(oid)
    if stt == "complete":
        _book(st, t["qty_open"], avg or t["stop_px"], "resting stop order filled")
        t["stop_oid"] = None
        return "filled"
    if stt in ("cancelled", "rejected"):
        t["stop_oid"], t["stop_qty"] = None, 0
        return "released"
    return "stuck"


def exit_trade(b: Broker, st: dict, why: str, limit_price: float | None = None) -> None:
    """Close whatever is open: cancel the resting stop, then sell with a LIMIT (at limit_price or the bid)."""
    t = st["trade"]
    state = _release_stop(b, st)
    if state == "stuck":
        if not t.get("stuck_alerted"):
            t["stuck_alerted"] = True; save_state(st)
            b.alert(f"EXIT NEEDED ({why}) but the resting stop order could not be cancelled, so nothing was sold. "
                    f"The stop order still protects the position. Check the order book and close {t['symbol']} manually.")
        return
    if state == "released" and t["qty_open"] > 0:
        px = b.sell_exit(t["symbol"], t["qty_open"], limit_price)
        _book(st, t["qty_open"], px, why)
    elif state == "filled":
        why = f"resting stop filled (while exiting for: {why})"
    _finish(b, st, why)


def on_tick(b: Broker, st: dict, spot: float) -> None:
    """Every POLL_SECONDS while in a trade: resting stop status, index stop, option-price targets."""
    if st["phase"] != "IN_TRADE":
        return
    t = st["trade"]; d = 1 if t["dir"] == "BULL" else -1
    sym = t["symbol"]
    # 1. the resting stop order at the exchange
    if t.get("stop_oid"):
        stt, avg = b._status(t["stop_oid"])
        if stt == "complete":
            _book(st, t["qty_open"], avg or t["stop_px"], f"resting stop order filled (trigger {t['stop_px']})")
            t["stop_oid"] = None
            return _finish(b, st, "breakeven/trailing stop order filled" if t["t1_done"] else "stop order filled")
        if stt == "open":                                   # triggered but not filled: re-price to the bid
            bid = tick_down(b.opt_quote(sym)["bid"])
            log_once(f"stop triggered but not filled; re-pricing to bid {bid}")
            b._modify(t["stop_oid"], sym, "SELL", t["qty_open"], "LIMIT", bid)
            return
        if stt in ("rejected", "cancelled"):
            b.alert(f"resting stop order is {stt}; the script's own stops still apply. Check the order book.")
            t["stop_oid"], t["stop_qty"] = None, 0; save_state(st)
    # 2. second check on the index: exit on touch
    if (spot - t["stop"]) * d <= 0:
        return exit_trade(b, st, f"index stop touched: spot {spot:.2f} beyond {t['stop']:.2f}")
    # 3. option price: stop (only if no resting order) and profit booking
    ltp = b.opt_quote(sym)["ltp"]
    if not t.get("stop_oid") and ltp <= t.get("stop_px", 0):
        return exit_trade(b, st, f"option stop {t['stop_px']} reached (no resting order)")
    if not t["t1_done"] and ltp >= t.get("t1_px", float("inf")):
        half = (t["qty_open"] // t["lot"]) // 2 * t["lot"]
        rest = t["qty_open"] - half
        t["stop_px"] = tick_down(t["entry_px"])              # breakeven on the option
        if t.get("stop_oid"):                               # shrink + move the resting stop BEFORE selling the half
            if b.move_stop(t["stop_oid"], sym, rest, t["stop_px"]):
                t["stop_qty"] = rest
            else:
                stt, avg = b.cancel_confirmed(t["stop_oid"])
                if stt == "complete":
                    _book(st, t["qty_open"], avg or t["stop_px"], "resting stop order filled")
                    t["stop_oid"] = None
                    return _finish(b, st, "stop order filled")
                if stt not in ("cancelled", "rejected"):
                    log_once("T1 reached but the resting stop could not be changed or cancelled; not selling yet, retrying")
                    return                                  # never sell lots that a live stop order still covers
                t["stop_oid"], t["stop_qty"] = None, 0
                try:
                    t["stop_oid"] = b.place_stop(sym, rest, t["stop_px"]); t["stop_qty"] = rest
                except Exception as e:
                    b.alert(f"could not re-place the stop after T1 ({str(e)[:100]}); script stops apply")
        if half > 0:
            px = b.sell_exit(sym, half, t["t1_px"], keep=rest)
            _book(st, half, px, f"T1 option price {t['t1_px']} reached: half off")
        t["stop"] = t["entry_spot"]; t["t1_done"] = True; save_state(st)
        b.alert(f"T1 reached (option {ltp}): {'half booked, ' if half else ''}stop moved to breakeven "
                f"(option {t['stop_px']}, index {t['stop']:.0f})")
        return
    if t["t1_done"] and ltp >= t.get("t2_px", float("inf")):
        return exit_trade(b, st, f"T2 option price {t['t2_px']} reached", limit_price=t["t2_px"])


# --------------------------------------------------------------------------
# Live chart page: state_smc/chart.html (auto-refreshes every CHART_REFRESH_SECONDS)
# --------------------------------------------------------------------------
_FUNDS = {"t": 0.0, "data": None}


def refresh_funds(b: "Broker") -> None:
    """Account cash for the page, at most once a minute; never raises."""
    if time.time() - _FUNDS["t"] < 60:
        return
    _FUNDS["t"] = time.time()
    try:
        r = b.c.funds()
        _FUNDS["data"] = r["data"] if ok(r) else None
    except Exception:
        _FUNDS["data"] = None


def write_chart(st: dict, df: pd.DataFrame, spot: float, bias: str, opt_ltp: float | None = None, vc: dict | None = None) -> None:
    try:
        n = int(CONFIG["CHART_CANDLES"])
        full = df
        d0 = max(0, len(full) - n)
        v = full.iloc[d0:]
        if len(v) < 5:
            return
        pv = pivots(full, int(CONFIG["PIVOT_N"]))
        s = structure([p for p in pv if p["i"] + int(CONFIG["PIVOT_N"]) <= len(full) - 1])
        setup, trade, phase = st.get("setup"), st.get("trade"), st["phase"]
        ref = (trade or {}).get("setup") if trade else setup

        W, H, L, R, T, B = 1200, 690, 70, 175, 30, 180          # the band under the candles holds the volume bars
        pw, ph = W - L - R, H - T - B
        levels = [float(v["high"].max()), float(v["low"].min()), spot]
        for obj, keys in ((ref, ("level", "support", "zone_lo", "zone_hi")), (trade, ("stop", "t1", "t2", "entry_spot"))):
            if obj:
                levels += [float(obj[k]) for k in keys if obj.get(k) is not None]
        ymin, ymax = min(levels), max(levels)
        pad = (ymax - ymin) * 0.06 or 10
        ymin, ymax = ymin - pad, ymax + pad
        def Y(p): return T + (ymax - float(p)) / (ymax - ymin) * ph
        cw = pw / len(v)
        def X(i): return L + (i - d0 + 0.5) * cw      # i = index in full df

        g = []
        # price grid
        step = max(10, round((ymax - ymin) / 8 / 10) * 10)
        y0 = math.ceil(ymin / step) * step
        while y0 < ymax:
            g.append(f'<line x1="{L}" x2="{L+pw}" y1="{Y(y0):.1f}" y2="{Y(y0):.1f}" stroke="#eee"/>'
                     f'<text x="{L-6}" y="{Y(y0)+4:.1f}" font-size="11" text-anchor="end" fill="#666">{y0:.0f}</text>')
            y0 += step
        # candles + time labels
        for k, (ts, row) in enumerate(v.iterrows()):
            i = d0 + k; x = X(i); up = float(row["close"]) >= float(row["open"])
            col = "#1e8e3e" if up else "#d93025"
            g.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{Y(row["high"]):.1f}" y2="{Y(row["low"]):.1f}" stroke="{col}" stroke-width="1"/>')
            top, bot = Y(max(row["open"], row["close"])), Y(min(row["open"], row["close"]))
            g.append(f'<rect x="{x-cw*0.35:.1f}" y="{top:.1f}" width="{cw*0.7:.1f}" height="{max(1, bot-top):.1f}" fill="{col}"/>')
            if ts.minute == 0 or (ts.minute == 15 and ts.hour == 9):
                g.append(f'<text x="{x:.1f}" y="{H-B+16}" font-size="11" text-anchor="middle" fill="#666">{ts:%H:%M}</text>')
                g.append(f'<line x1="{x:.1f}" x2="{x:.1f}" y1="{T}" y2="{T+ph}" stroke="#f3f3f3"/>')
        # swing points
        for p in pv:
            if p["i"] < d0: continue
            x, y = X(p["i"]), Y(p["price"])
            if p["type"] == "H":
                g.append(f'<polygon points="{x-4:.1f},{y-6:.1f} {x+4:.1f},{y-6:.1f} {x:.1f},{y-1:.1f}" fill="#555"/>'
                         f'<text x="{x:.1f}" y="{y-9:.1f}" font-size="10" text-anchor="middle" fill="#555">{p["price"]:.0f}</text>')
            else:
                g.append(f'<polygon points="{x-4:.1f},{y+6:.1f} {x+4:.1f},{y+6:.1f} {x:.1f},{y+1:.1f}" fill="#555"/>'
                         f'<text x="{x:.1f}" y="{y+17:.1f}" font-size="10" text-anchor="middle" fill="#555">{p["price"]:.0f}</text>')

        labels = []   # (y, colour, text) drawn last, nudged apart so they never overlap
        def hline(price, col, label, dash="", x_from=None, width=1.5):
            y = Y(price); xa = X(x_from) if x_from is not None else L
            g.append(f'<line x1="{xa:.1f}" x2="{L+pw}" y1="{y:.1f}" y2="{y:.1f}" stroke="{col}" stroke-width="{width}" stroke-dasharray="{dash}"/>')
            labels.append([y, col, f"{label} {float(price):.0f}"])

        # structure annotations
        if ref:
            d = 1 if ref["dir"] == "BULL" else -1
            zlo, zhi = Y(ref["zone_hi"]), Y(ref["zone_lo"])
            g.append(f'<rect x="{X(ref.get("zone_i", ref["break_i"])):.1f}" y="{zlo:.1f}" width="{L+pw-X(ref.get("zone_i", ref["break_i"])):.1f}" height="{max(1, zhi-zlo):.1f}" fill="#f9ab00" fill-opacity="0.18"/>')
            labels.append([(zlo + zhi) / 2, "#b06000", f'{"FVG" if ref.get("fvg") else "retrace"} zone {ref["zone_lo"]:.0f}-{ref["zone_hi"]:.0f}'])
            hline(ref["level"], "#1a73e8", f'{ref["kind"]} ({ref["dir"]})', "6,3", ref["support_i"])
            hline(ref["support"], "#c5221f" if d == 1 else "#188038", "Support" if d == 1 else "Resistance", "", ref["support_i"], 2)
            bx, by = X(ref["break_i"]), Y(ref["level"])
            g.append(f'<text x="{bx:.1f}" y="{by - 10*d:.1f}" font-size="12" text-anchor="middle" fill="#1a73e8" font-weight="700">{ref["kind"]}</text>')
        if trade:
            d = 1 if trade["dir"] == "BULL" else -1
            hline(trade["entry_spot"], "#5f6368", "Entry", "2,2", trade["entry_i"])
            hline(trade["stop"], "#d93025", "Stop", "", trade["entry_i"], 2)
            hline(trade["t1"], "#188038", "T1" + (" done" if trade.get("t1_done") else ""), "6,3", trade["entry_i"])
            hline(trade["t2"], "#0b8043", "T2", "", trade["entry_i"], 2)
            ex, ey = X(trade["entry_i"]), Y(trade["entry_spot"])
            g.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="6" fill="none" stroke="#000" stroke-width="2"/>')
        if vc:      # futures volume-profile levels, in index terms
            for name, px, blocks in vc["levels"]:
                if ymin < px < ymax:
                    col = "#6a1b9a" if blocks else "#9575cd"
                    g.append(f'<line x1="{L}" x2="{L+pw}" y1="{Y(px):.1f}" y2="{Y(px):.1f}" stroke="{col}" stroke-width="{1.4 if blocks else 1}" stroke-dasharray="{"8,3" if blocks else "2,4"}" opacity="0.8"/>')
                    labels.append([Y(px), col, f"{name} {px:.0f}"])
        labels.append([Y(spot), "#000", f"Spot {spot:.0f}"])
        labels.sort(key=lambda r: r[0])
        for k in range(1, len(labels)):                      # push downwards
            if labels[k][0] - labels[k - 1][0] < 15: labels[k][0] = labels[k - 1][0] + 15
        for k in range(len(labels) - 2, -1, -1):             # and back up if we ran off the bottom
            if labels[k + 1][0] > T + ph and labels[k + 1][0] - labels[k][0] < 15: labels[k][0] = labels[k + 1][0] - 15
        for y, col, txt in labels:
            if txt.startswith("Spot"): continue
            g.append(f'<text x="{L+pw+6}" y="{y+4:.1f}" font-size="12" fill="{col}" font-weight="600">{txt}</text>')
        # entries and exits of today's trades (closed and open)
        def exit_tag(why: str) -> str:
            w = why.lower()
            return ("T1" if w.startswith("t1") else "T2" if w.startswith("t2") else "SL" if "stop" in w
                    else "15:15" if "time" in w else "EXIT")
        for tr in list(st.get("trades", [])) + ([trade] if trade else []):
            ei = int(tr.get("entry_i", -1))
            if d0 <= ei < len(full):
                ex, ey = X(ei), Y(tr["entry_spot"])
                g.append(f'<circle cx="{ex:.1f}" cy="{ey:.1f}" r="6" fill="#fff" stroke="#000" stroke-width="2"/>'
                         f'<text x="{ex:.1f}" y="{ey+22:.1f}" font-size="11" font-weight="700" text-anchor="middle" fill="#000">BUY {tr["side"]}</text>')
            for xq in tr.get("exits", []):
                try:
                    k = int(full.index.searchsorted(pd.Timestamp(xq["time"]), side="right")) - 1
                except Exception:
                    continue
                if d0 <= k < len(full):
                    xx, yy = X(k), Y(float(full["close"].iloc[k]))
                    win = xq.get("pnl", 0) >= 0
                    g.append(f'<rect x="{xx-5:.1f}" y="{yy-5:.1f}" width="10" height="10" transform="rotate(45 {xx:.1f} {yy:.1f})" fill="{"#188038" if win else "#d93025"}" stroke="#fff" stroke-width="1.5"/>'
                             f'<text x="{xx:.1f}" y="{yy-12:.1f}" font-size="11" font-weight="700" text-anchor="middle" fill="#000">{exit_tag(xq.get("why", ""))} {xq.get("pnl", 0):+.0f}</text>')
        # futures volume bars under the candles (the break candle is highlighted)
        vy0, vh = H - B + 40, 110
        g.append(f'<text x="{L}" y="{vy0-8}" font-size="11" fill="#666">Bank Nifty futures volume per 5-minute candle'
                 + ("" if vc else " — unavailable") + '</text>')
        if vc is not None and "vol5" in vc:
            vols = [float(vc["vol5"].get(ts, 0.0)) for ts in v.index]
            vmax = max(vols) if vols and max(vols) > 0 else 1.0
            bi = ref.get("break_i") if ref else None
            for k, (ts, row) in enumerate(v.iterrows()):
                hgt = vols[k] / vmax * vh
                is_break = bi is not None and d0 + k == int(bi)
                col = "#1a73e8" if is_break else ("#9ad1a8" if float(row["close"]) >= float(row["open"]) else "#f0a8a3")
                g.append(f'<rect x="{X(d0+k)-cw*0.35:.1f}" y="{vy0+vh-hgt:.1f}" width="{cw*0.7:.1f}" height="{max(0.5, hgt):.1f}" fill="{col}"/>')
                if is_break and ref.get("break_vol_ratio") is not None:
                    g.append(f'<text x="{X(d0+k):.1f}" y="{vy0+vh-hgt-4:.1f}" font-size="11" font-weight="700" text-anchor="middle" fill="#1a73e8">break {float(ref["break_vol_ratio"]):.1f}x</text>')
            g.append(f'<line x1="{L}" x2="{L+pw}" y1="{vy0+vh}" y2="{vy0+vh}" stroke="#ccc"/>'
                     f'<text x="{L-6}" y="{vy0+10}" font-size="10" text-anchor="end" fill="#666">{vmax/1000:.0f}k</text>')
        # current spot
        g.append(f'<line x1="{L}" x2="{L+pw}" y1="{Y(spot):.1f}" y2="{Y(spot):.1f}" stroke="#000" stroke-width="1" stroke-dasharray="2,3"/>'
                 f'<rect x="{L+pw+2}" y="{Y(spot)-9:.1f}" width="60" height="18" fill="#000"/>'
                 f'<text x="{L+pw+32}" y="{Y(spot)+4:.1f}" font-size="12" text-anchor="middle" fill="#fff">{spot:.0f}</text>')
        if trade and abs(Y(trade["t2"]) - Y(spot)) < 15:   # spot tag would hide the T2 label: shift the tag right
            g[-1] = g[-1].replace(f'x="{L+pw+2}"', f'x="{L+pw+108}"').replace(f'x="{L+pw+32}"', f'x="{L+pw+138}"')
        svg = f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:{W}px;background:#fff;border:1px solid #ddd">' + "".join(g) + "</svg>"

        # header / status table
        rows = [("Time", f"{now_ist():%d %b %H:%M:%S}"), ("Phase", phase), ("1H bias", f'{bias} ({st.get("bias_note", "")})'), (f"{CONFIG['UNDERLYING']} spot", f"{spot:.2f}"),
                ("5m structure", f'{s["trend"]} (last H {s["last_H"]["price"]:.0f} / last L {s["last_L"]["price"]:.0f})' if s["last_H"] and s["last_L"] else s["trend"]),
                ("Setups today", f'{st.get("setups", 0)} / {CONFIG["MAX_SETUPS_PER_DAY"]}'),
                ("Volume checks", ("futures data unavailable: skipped" if not vc else
                                   ("blocking" if CONFIG["VOLUME_FILTERS"] == "1" else "log only")
                                   + f' · futures premium {vc["basis"]:+.0f} pts'))]
        if ref:
            rows += [(f'{ref["kind"]} level', f'{ref["level"]:.2f} at {str(ref["break_time"])[11:16]}'),
                     ("Support" if ref["dir"] == "BULL" else "Resistance", f'{ref["support"]:.2f}'),
                     ("Zone", f'{ref["zone_lo"]:.2f} – {ref["zone_hi"]:.2f} ({"FVG" if ref.get("fvg") else "38–79% retrace"})'),
                     ("Break volume", (f'{float(ref["break_vol_ratio"]):.2f}x the 20-candle average (needs {CONFIG["VOL_BREAK_RATIO"]}x)'
                                       if ref.get("break_vol_ratio") is not None else "n/a"))]
        pnl_txt = ""
        if trade:
            unreal = (opt_ltp - trade["entry_px"]) * trade["qty_open"] if opt_ltp is not None else None
            rows += [("Position", f'{trade["side"]} {trade["symbol"]} x{trade["qty_open"]} (of {trade["qty"]}) @ {trade["entry_px"]:.2f}, delta {trade["delta"]:.2f}'),
                     ("Option LTP", f"{opt_ltp:.2f}" if opt_ltp is not None else "—"),
                     ("Entry spot / R", f'{trade["entry_spot"]:.2f} / {trade["R"]:.1f} pts'),
                     ("Stop", f'{trade["stop"]:.2f} ({"breakeven/trailing" if trade.get("t1_done") else "beyond the pullback, exit on touch"})'),
                     ("T1 / T2", f'{trade["t1"]:.2f} ({"done" if trade.get("t1_done") else "pending"}) / {trade["t2"]:.2f}'),
                     ("Option stop / targets", f'{trade.get("stop_px", "n/a")} / {trade.get("t1_px", "n/a")} / {trade.get("t2_px", "n/a")}'
                                               f' · resting stop order: {"yes, " + str(trade.get("stop_qty")) + " qty" if trade.get("stop_oid") else "no"}'),
                     ("P&L", f'realised {trade["realized"]:+.0f}' + (f', open {unreal:+.0f}, total {trade["realized"]+unreal:+.0f}' if unreal is not None else "")),
                     ("Capital in use", f'premium paid {trade["entry_px"] * trade["qty_open"]:,.0f} (bought options need no margin)')]
            pnl_txt = f'<span style="font-size:22px;font-weight:700;color:{"#188038" if (unreal or 0)+trade["realized"] >= 0 else "#d93025"}">{(unreal or 0)+trade["realized"]:+.0f}</span>'
        fd = _FUNDS.get("data")
        if fd:
            def money(x):
                try:
                    return f"{float(x):,.0f}"
                except (TypeError, ValueError):
                    return "n/a"
            rows += [("Account", f'available cash {money(fd.get("availablecash"))} · in use {money(fd.get("utiliseddebits"))}'
                                 + " (simulated in Analyzer mode)")]
        done = st.get("trades", [])
        hist = "".join(f'<tr><td>{t["side"]} {t["symbol"]}</td><td>{t["entry_spot"]:.0f}</td><td>{t.get("exit_reason","")}</td><td style="text-align:right">{t["realized"]:+.0f}</td></tr>' for t in done)
        tbl = "".join(f'<tr><td style="color:#666;padding:2px 14px 2px 0">{k}</td><td>{v}</td></tr>' for k, v in rows)
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{CONFIG['CHART_REFRESH_SECONDS']}">
<title>{TAG} live</title><style>body{{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:16px;color:#222}}table{{border-collapse:collapse;font-size:13px}}td{{padding:2px 8px}}</style></head>
<body><h2 style="margin:0 0 6px">{TAG} — {CONFIG["UNDERLYING"]} 5-minute structure {pnl_txt}</h2>
<div style="font-size:12px;color:#666;margin-bottom:8px">Refreshes every {CONFIG['CHART_REFRESH_SECONDS']} s · triangles = swing highs/lows · blue dashed = break level · red/green solid = support/resistance · shaded = pullback zone · circle = entry, diamond = exit with its P&L · bars below = futures volume (blue = the break candle) · purple dashed = high-volume levels from futures (pPOC / pHVN = previous session, dPOC / dHVN = today; pVAH / pVAL = previous value area) · black dotted = spot{" · DRY RUN" if CONFIG["DRY_RUN"] == "1" else ""}</div>
{svg}
<div style="display:flex;gap:40px;margin-top:12px;flex-wrap:wrap"><table>{tbl}</table>
{'<table><tr><th>Closed today</th><th>Entry spot</th><th>Exit</th><th>P&L</th></tr>' + hist + '</table>' if hist else ''}</div>
</body></html>"""
        p = Path(CONFIG["STATE_DIR"]) / "chart.html"
        tmp = p.with_suffix(".tmp"); tmp.write_text(html); tmp.replace(p)
    except Exception as e:
        log(f"chart error: {e}")

# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------
def main() -> int:
    log(f"starting {TAG} | " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k != "STATE_DIR"))
    b = Broker()
    st = load_state()
    if str(today_ist()) in [x.strip() for x in CONFIG["EVENT_DATES"].split(",") if x.strip()]:
        log("event day: no trading"); return 0
    if st["phase"] == "IN_TRADE":
        log("resuming open trade from state"); b.alert("resumed with an open trade; verify positions")
    time_exit = today_at(CONFIG["TIME_EXIT"])
    gap_block_until = None
    try:
        q = b.spot_quote()
        daily = b.c.history(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"], interval="D",
                            start_date=str(today_ist() - timedelta(days=10)), end_date=str(today_ist()))
        prev_close = float(daily[daily.index.map(lambda t: t.date() < today_ist())]["close"].iloc[-1])
        gap = (float(q.get("open") or q["ltp"]) - prev_close) / prev_close * 100
        if abs(gap) > float(CONFIG["MAX_GAP_PCT"]):
            gap_block_until = today_at(CONFIG["GAP_WAIT_UNTIL"]); log(f"gap open {gap:+.2f}%: no entries before {CONFIG['GAP_WAIT_UNTIL']}")
    except Exception as e:
        log(f"gap check skipped: {e}")

    last_candle = None
    bias, vc, df, bias_parts = "NONE", None, None, None
    poll = int(CONFIG["POLL_SECONDS"])
    iv, days = CONFIG["ENTRY_INTERVAL"], int(CONFIG["ENTRY_HISTORY_DAYS"])
    while True:
        now = now_ist()
        if now >= time_exit:
            if st["phase"] == "IN_TRADE":
                exit_trade(b, st, f"time exit {CONFIG['TIME_EXIT']}")
            try:
                spot = float(b.spot_quote()["ltp"])
                write_chart(st, b.bars(iv, days), spot, bias, None, volume_context(b, spot, b.bars(iv, days)))
            except Exception:
                pass
            log("done for today"); return 0
        try:
            spot = float(b.spot_quote()["ltp"])
            on_tick(b, st, spot)                                    # targets and the hard stop, every poll
            df = b.bars(iv, days)                                   # cached: refetched once per 5-minute candle
            if len(df) and df.index[-1] != last_candle:
                last_candle = df.index[-1]
                new_bias, s_bias, st_dir = combined_bias(b.bars(CONFIG["BIAS_INTERVAL"], int(CONFIG["BIAS_HISTORY_DAYS"])))
                if (new_bias, s_bias, st_dir) != bias_parts:
                    log(f"1H bias: {new_bias} (structure {s_bias}, Supertrend {st_dir})")
                bias, bias_parts = new_bias, (new_bias, s_bias, st_dir)
                st["bias_note"] = f"structure {s_bias}, Supertrend {st_dir}"
                vc = volume_context(b, spot, df)
                if gap_block_until and now < gap_block_until and st["phase"] != "IN_TRADE":
                    st["phase"], st["setup"] = "IDLE", None
                else:
                    on_candle(b, st, df, bias, vc)
            elif len(df) and (now - df.index[-1].to_pydatetime()).total_seconds() > 600 + 15 and (time.time() - 10) % 300 < 90:
                b.refetch(iv, days)                                 # the just-closed candle was not published yet: ask again
            opt_ltp = None
            if st["phase"] == "IN_TRADE":
                try:
                    opt_ltp = float(b.ltp(st["trade"]["symbol"]))
                except Exception:
                    pass
            refresh_funds(b)
            write_chart(st, df, spot, bias, opt_ltp, vc)
        except Exception as e:
            log_once(f"cycle error: {str(e)[:200]}")
        time.sleep(poll)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
