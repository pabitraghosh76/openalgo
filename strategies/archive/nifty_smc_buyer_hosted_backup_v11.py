"""
NIFTY structure-based option BUYING strategy (CHoCH / BOS / FVG / retracement / confirmation)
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

State: state_smc/YYYY-MM-DD.json. Live chart: state_smc/chart.html (5m candles, swings, CHoCH/BOS level,
support/resistance, pullback zone, entry/stop/T1/T2, P&L; auto-refreshes). DRY_RUN=1 places no orders.
"""

import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from openalgo import api

IST = ZoneInfo("Asia/Kolkata")

CONFIG = {
    "UNDERLYING": "NIFTY",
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
    "STOP_BUFFER_PCT": 0.10,       # stop = support -/+ this %
    "HARD_STOP_EXTRA_PCT": 0.25,   # intrabar emergency stop beyond the close-based stop
    "TARGET_DELTA": 0.55,          # option delta to buy (ATM / 1 ITM)
    "MIN_DTE": 2,
    "RISK_PER_TRADE": 2000.0,
    "MAX_RISK_MULT": 1.5,          # allow 1 lot if its risk <= this x RISK_PER_TRADE
    "T1_R": 1.0,
    "T2_R": 2.0,
    "ENTRY_FROM": "09:30",
    "ENTRY_TO": "14:30",
    "TIME_EXIT": "15:15",
    "MAX_SETUPS_PER_DAY": 2,
    "MAX_GAP_PCT": 0.7,
    "GAP_WAIT_UNTIL": "10:00",
    "EVENT_DATES": "",             # comma-separated YYYY-MM-DD to skip (RBI, Budget, results ...)
    "ENTRY_HISTORY_DAYS": 7,
    "BIAS_HISTORY_DAYS": 30,
    "POLL_SECONDS": 15,            # spot/premium checks between candle closes (also chart refresh cadence)
    "CHART_REFRESH_SECONDS": 15,   # browser auto-refresh of state_smc/chart.html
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

TAG = os.environ.get("STRATEGY_NAME", "NIFTY_SMC_BUY")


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
    if brk and brk["kind"] in ("CHoCH", "BOS"):
        return "BULL" if brk["dir"] == "BULL" else "BEAR"
    return "BULL" if s["trend"] == "up" else "BEAR" if s["trend"] == "down" else "NONE"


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

    def bars(self, interval: str, days: int) -> pd.DataFrame:
        end = today_ist(); start = end - timedelta(days=days)
        df = self.c.history(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"], interval=interval,
                            start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns"):
            raise RuntimeError(f"history {interval} failed: {df}")
        idx = pd.DatetimeIndex(df.index)
        df.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
        # completed candles only
        mins = {"5m": 5, "15m": 15, "1h": 60}[interval]
        if len(df) and df.index[-1] + timedelta(minutes=mins) > now_ist():
            df = df.iloc[:-1]
        return df

    def spot_quote(self) -> dict:
        r = self.c.quotes(symbol=CONFIG["UNDERLYING"], exchange=CONFIG["INDEX_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"index quote failed: {r}")
        return r["data"]

    def ltp(self, symbol: str) -> float:
        r = self.c.quotes(symbol=symbol, exchange=CONFIG["OPTION_EXCHANGE"])
        if not ok(r):
            raise RuntimeError(f"quote failed {symbol}: {r}")
        return float(r["data"]["ltp"])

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
        best = min(with_d, key=lambda c: abs(abs(float(c["delta"])) - float(CONFIG["TARGET_DELTA"])))
        best["delta"] = abs(float(best["delta"]))
        return best

    def market_order(self, symbol: str, action: str, qty: int) -> tuple[str, float]:
        if self.dry:
            px = self.ltp(symbol); log(f"DRY RUN {action} {qty} {symbol} @~{px}"); return "DRY", px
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
def on_candle(b: Broker, st: dict, df: pd.DataFrame, bias: str) -> None:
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
                    t["stop"] = new_stop; log(f"trail stop -> {new_stop:.2f}"); save_state(st)
        return

    # ---- look for a new break / manage an armed setup ----
    if phase in ("IDLE", "ARMED", "WAIT_CONFIRM"):
        if phase == "IDLE":
            if st["setups"] >= int(CONFIG["MAX_SETUPS_PER_DAY"]):
                return
            brk = detect_break(df, pv, i)
            if not brk or brk["kind"] not in ("CHoCH", "BOS"):
                return
            if bias != brk["dir"]:
                key = f"{brk['dir']}:{brk['level']}"
                if st.get("last_ignored") != key:
                    log(f"{brk['kind']} {brk['dir']} at {price:.2f} ignored: 1H bias {bias}")
                    st["last_ignored"] = key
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
                           "deadline_i": i + int(CONFIG["SETUP_TIMEOUT_CANDLES"])}
            st["phase"] = "ARMED"
            save_state(st)
            log(f"ARMED {brk['dir']} {brk['kind']} @ {price:.2f}: level {brk['level']:.2f}, support {brk['support']:.2f}, "
                f"zone {zone[0]:.2f}-{zone[1]:.2f} ({'FVG' if fvg else 'retrace band'})")
            b.alert(f"setup armed: {brk['dir']} {brk['kind']} at {price:.2f}; waiting for pullback into {zone[0]:.0f}-{zone[1]:.0f}, support {brk['support']:.0f}")
            return

        # ARMED or WAIT_CONFIRM
        d = 1 if setup["dir"] == "BULL" else -1
        inval = setup["support"] * (1 - d * float(CONFIG["STOP_BUFFER_PCT"]) / 100)
        if (price - inval) * d <= 0:
            log(f"setup cancelled: close {price:.2f} beyond support {setup['support']:.2f}")
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        leg = setup["leg_hi"] - setup["leg_lo"]
        deep = setup["leg_hi"] - leg * float(CONFIG["RETRACE_MAX"]) if d == 1 else setup["leg_lo"] + leg * float(CONFIG["RETRACE_MAX"])
        if (float(c["low"] if d == 1 else c["high"]) - deep) * d < 0:
            log(f"setup cancelled: retracement deeper than {CONFIG['RETRACE_MAX']:.0%}")
            st["phase"], st["setup"] = "IDLE", None; save_state(st); return
        if i > setup["deadline_i"] and phase == "ARMED":
            log("setup expired: no pullback in time")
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
                    st["phase"], st["setup"] = "IDLE", None; save_state(st); return
                enter_trade(b, st, setup, price, i)


def enter_trade(b: Broker, st: dict, setup: dict, spot: float, i: int) -> None:
    d = 1 if setup["dir"] == "BULL" else -1
    side = "CE" if d == 1 else "PE"
    stop = setup["support"] * (1 - d * float(CONFIG["STOP_BUFFER_PCT"]) / 100)
    dist = (spot - stop) * d
    if dist <= 0:
        log("stop distance <= 0; setup dropped"); st["phase"], st["setup"] = "IDLE", None; save_state(st); return
    expiry, dte = b.expiry()
    opt = b.pick_option(side, expiry)
    lot = int(opt.get("lotsize") or 0)
    delta = float(opt["delta"])
    risk_per_lot = delta * dist * lot
    lots = int(float(CONFIG["RISK_PER_TRADE"]) // risk_per_lot) if risk_per_lot > 0 else 0
    if lots == 0:
        if risk_per_lot <= float(CONFIG["RISK_PER_TRADE"]) * float(CONFIG["MAX_RISK_MULT"]):
            lots = 1
        else:
            log(f"1-lot risk {risk_per_lot:.0f} exceeds limit; setup dropped")
            st["phase"], st["setup"] = "IDLE", None; st["setups"] += 1; save_state(st); return
    qty = lots * lot
    _, px = b.market_order(opt["symbol"], "BUY", qty)
    R = dist
    t = {"dir": setup["dir"], "side": side, "symbol": opt["symbol"], "strike": opt["strike"], "delta": delta,
         "expiry": str(expiry), "qty": qty, "qty_open": qty, "lot": lot, "entry_px": px, "entry_spot": spot,
         "entry_i": i, "entry_time": now_ist().isoformat(), "stop": stop, "R": R,
         "t1": spot + d * R * float(CONFIG["T1_R"]), "t2": spot + d * R * float(CONFIG["T2_R"]),
         "t1_done": False, "setup": setup, "realized": 0.0}
    st["trade"], st["phase"], st["setup"] = t, "IN_TRADE", None
    st["setups"] += 1
    save_state(st)
    b.alert(f"ENTERED {side} {opt['symbol']} x{qty} @{px} (delta {delta:.2f}) | spot {spot:.0f} stop {stop:.0f} "
            f"T1 {t['t1']:.0f} T2 {t['t2']:.0f} | {setup['kind']} + {'FVG' if setup['fvg'] else 'retrace'} + confirmation")


def exit_qty(b: Broker, st: dict, qty: int, why: str) -> None:
    t = st["trade"]
    _, px = b.market_order(t["symbol"], "SELL", qty)
    pnl = (px - t["entry_px"]) * qty
    t["realized"] += pnl; t["qty_open"] -= qty
    t.setdefault("exits", []).append({"time": now_ist().isoformat(), "qty": qty, "px": px, "pnl": pnl, "why": why})
    save_state(st)
    log(f"EXIT {qty} @{px} ({why}) pnl {pnl:+.0f}")


def exit_trade(b: Broker, st: dict, why: str) -> None:
    t = st["trade"]
    if t["qty_open"] > 0:
        exit_qty(b, st, t["qty_open"], why)
    t["closed"] = now_ist().isoformat(); t["exit_reason"] = why
    st["trades"].append(t); st["trade"], st["phase"] = None, "IDLE"
    save_state(st)
    b.alert(f"CLOSED ({why}): P&L {t['realized']:+.0f}")


def on_tick(b: Broker, st: dict, spot: float) -> None:
    """Between candle closes: targets and the hard emergency stop on spot."""
    if st["phase"] != "IN_TRADE":
        return
    t = st["trade"]; d = 1 if t["dir"] == "BULL" else -1
    hard = t["stop"] * (1 - d * float(CONFIG["HARD_STOP_EXTRA_PCT"]) / 100)
    if (spot - hard) * d <= 0:
        return exit_trade(b, st, f"hard stop: spot {spot:.2f}")
    if not t["t1_done"] and (spot - t["t1"]) * d >= 0:
        half = (t["qty_open"] // t["lot"]) // 2 * t["lot"]
        if half > 0:
            exit_qty(b, st, half, f"T1 {t['t1']:.0f} reached: half off")
        t["stop"] = t["entry_spot"]; t["t1_done"] = True; save_state(st)
        b.alert(f"T1 reached at spot {spot:.0f}: {'half booked, ' if half else ''}stop moved to breakeven {t['stop']:.0f}")
        return
    if (spot - t["t2"]) * d >= 0:
        return exit_trade(b, st, f"T2 {t['t2']:.0f} reached")



# --------------------------------------------------------------------------
# Live chart page: state_smc/chart.html (auto-refreshes every CHART_REFRESH_SECONDS)
# --------------------------------------------------------------------------
def write_chart(st: dict, df: pd.DataFrame, spot: float, bias: str, opt_ltp: float | None = None) -> None:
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

        W, H, L, R, T, B = 1200, 560, 70, 175, 30, 50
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
        labels.append([Y(spot), "#000", f"Spot {spot:.0f}"])
        labels.sort(key=lambda r: r[0])
        for k in range(1, len(labels)):                      # push downwards
            if labels[k][0] - labels[k - 1][0] < 15: labels[k][0] = labels[k - 1][0] + 15
        for k in range(len(labels) - 2, -1, -1):             # and back up if we ran off the bottom
            if labels[k + 1][0] > T + ph and labels[k + 1][0] - labels[k][0] < 15: labels[k][0] = labels[k + 1][0] - 15
        for y, col, txt in labels:
            if txt.startswith("Spot"): continue
            g.append(f'<text x="{L+pw+6}" y="{y+4:.1f}" font-size="12" fill="{col}" font-weight="600">{txt}</text>')
        # current spot
        g.append(f'<line x1="{L}" x2="{L+pw}" y1="{Y(spot):.1f}" y2="{Y(spot):.1f}" stroke="#000" stroke-width="1" stroke-dasharray="2,3"/>'
                 f'<rect x="{L+pw+2}" y="{Y(spot)-9:.1f}" width="60" height="18" fill="#000"/>'
                 f'<text x="{L+pw+32}" y="{Y(spot)+4:.1f}" font-size="12" text-anchor="middle" fill="#fff">{spot:.0f}</text>')
        if trade and abs(Y(trade["t2"]) - Y(spot)) < 15:   # spot tag would hide the T2 label: shift the tag right
            g[-1] = g[-1].replace(f'x="{L+pw+2}"', f'x="{L+pw+108}"').replace(f'x="{L+pw+32}"', f'x="{L+pw+138}"')
        svg = f'<svg viewBox="0 0 {W} {H}" width="100%" style="max-width:{W}px;background:#fff;border:1px solid #ddd">' + "".join(g) + "</svg>"

        # header / status table
        rows = [("Time", f"{now_ist():%d %b %H:%M:%S}"), ("Phase", phase), ("1H bias", bias), ("NIFTY spot", f"{spot:.2f}"),
                ("5m structure", f'{s["trend"]} (last H {s["last_H"]["price"]:.0f} / last L {s["last_L"]["price"]:.0f})' if s["last_H"] and s["last_L"] else s["trend"]),
                ("Setups today", f'{st.get("setups", 0)} / {CONFIG["MAX_SETUPS_PER_DAY"]}')]
        if ref:
            rows += [(f'{ref["kind"]} level', f'{ref["level"]:.2f} at {str(ref["break_time"])[11:16]}'),
                     ("Support" if ref["dir"] == "BULL" else "Resistance", f'{ref["support"]:.2f}'),
                     ("Zone", f'{ref["zone_lo"]:.2f} – {ref["zone_hi"]:.2f} ({"FVG" if ref.get("fvg") else "38–79% retrace"})')]
        pnl_txt = ""
        if trade:
            unreal = (opt_ltp - trade["entry_px"]) * trade["qty_open"] if opt_ltp is not None else None
            rows += [("Position", f'{trade["side"]} {trade["symbol"]} x{trade["qty_open"]} (of {trade["qty"]}) @ {trade["entry_px"]:.2f}, delta {trade["delta"]:.2f}'),
                     ("Option LTP", f"{opt_ltp:.2f}" if opt_ltp is not None else "—"),
                     ("Entry spot / R", f'{trade["entry_spot"]:.2f} / {trade["R"]:.1f} pts'),
                     ("Stop", f'{trade["stop"]:.2f} ({"breakeven/trailing" if trade.get("t1_done") else "below support"})'),
                     ("T1 / T2", f'{trade["t1"]:.2f} ({"done" if trade.get("t1_done") else "pending"}) / {trade["t2"]:.2f}'),
                     ("P&L", f'realised {trade["realized"]:+.0f}' + (f', open {unreal:+.0f}, total {trade["realized"]+unreal:+.0f}' if unreal is not None else ""))]
            pnl_txt = f'<span style="font-size:22px;font-weight:700;color:{"#188038" if (unreal or 0)+trade["realized"] >= 0 else "#d93025"}">{(unreal or 0)+trade["realized"]:+.0f}</span>'
        done = st.get("trades", [])
        hist = "".join(f'<tr><td>{t["side"]} {t["symbol"]}</td><td>{t["entry_spot"]:.0f}</td><td>{t.get("exit_reason","")}</td><td style="text-align:right">{t["realized"]:+.0f}</td></tr>' for t in done)
        tbl = "".join(f'<tr><td style="color:#666;padding:2px 14px 2px 0">{k}</td><td>{v}</td></tr>' for k, v in rows)
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{CONFIG['CHART_REFRESH_SECONDS']}">
<title>{TAG} live</title><style>body{{font-family:-apple-system,Helvetica,Arial,sans-serif;margin:16px;color:#222}}table{{border-collapse:collapse;font-size:13px}}td{{padding:2px 8px}}</style></head>
<body><h2 style="margin:0 0 6px">{TAG} — NIFTY 5-minute structure {pnl_txt}</h2>
<div style="font-size:12px;color:#666;margin-bottom:8px">Refreshes every {CONFIG['CHART_REFRESH_SECONDS']} s · triangles = swing highs/lows · blue dashed = break level · red/green solid = support/resistance · shaded = pullback zone · black dotted = spot{" · DRY RUN" if CONFIG["DRY_RUN"] == "1" else ""}</div>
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
    bias, bias_at = "NONE", None
    while True:
        now = now_ist()
        if now >= time_exit:
            if st["phase"] == "IN_TRADE":
                exit_trade(b, st, f"time exit {CONFIG['TIME_EXIT']}")
            try:
                df = b.bars(CONFIG["ENTRY_INTERVAL"], int(CONFIG["ENTRY_HISTORY_DAYS"]))
                write_chart(st, df, float(b.spot_quote()["ltp"]), bias)
            except Exception: pass
            log("done for today"); return 0
        try:
            spot = float(b.spot_quote()["ltp"])
            on_tick(b, st, spot)
            # refresh bias hourly
            if bias_at is None or (now - bias_at).total_seconds() > 3600:
                bias = bias_from_1h(b.bars(CONFIG["BIAS_INTERVAL"], int(CONFIG["BIAS_HISTORY_DAYS"])))
                bias_at = now; log(f"1H bias: {bias}")
            df = b.bars(CONFIG["ENTRY_INTERVAL"], int(CONFIG["ENTRY_HISTORY_DAYS"]))
            if len(df) and df.index[-1] != last_candle:
                last_candle = df.index[-1]
                if gap_block_until and now < gap_block_until and st["phase"] != "IN_TRADE":
                    st["phase"], st["setup"] = "IDLE", None
                else:
                    on_candle(b, st, df, bias)
            opt_ltp = None
            if st["phase"] == "IN_TRADE":
                try: opt_ltp = float(b.ltp(st["trade"]["symbol"]))
                except Exception: pass
            write_chart(st, df, spot, bias, opt_ltp)
        except Exception as e:
            log(f"cycle error: {e}")
        time.sleep(int(CONFIG["POLL_SECONDS"]))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
