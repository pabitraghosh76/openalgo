"""
Momentum breakout scanner  -  OpenAlgo hosted strategy (read-only, places no orders)
=====================================================================================

Universe : Nifty200 Momentum 30 + Nifty Midcap150 Momentum 50 (strategies/universe_momentum.csv)
Timeframe: 4-hour candles built from OpenAlgo 1-hour bars using NSE session buckets
           09:15-13:15 and 13:15-15:30 (same as TradingView's 4H on NSE).
Signals  : (a) Supertrend(10,3) turned bullish (direction flipped down -> up)
           (b) SMMA(11) crossed above SMMA(21) on close  (SMMA = Wilder's smoothed MA)
           either within the last LOOKBACK_CANDLES (10) completed 4h candles,
           and the same two signals on completed DAILY candles within the last
           DAILY_LOOKBACK (5) days. A stock is listed if any of the four fires.
           Section 2 ("in trend"): stocks whose Supertrend is UP on BOTH 4H and daily,
           with the date each trend started, so older breakouts stay visible.
Schedule : runs once at start, then at HH:16 every hour during market hours
           (1h candles close at HH:15), lists qualifying stocks to the log, a dated CSV
           under strategies/scans/, and Telegram.

Config keys can be overridden with environment variables of the same name.
RUN_ONCE=1 runs a single scan and exits (use for testing).
"""

import csv
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from openalgo import api, ta

IST = ZoneInfo("Asia/Kolkata")
HERE = Path(__file__).resolve().parent
BASE = Path.home() / "options-trader" / "strategies"

CONFIG = {
    "EXCHANGE": "NSE",
    "UNIVERSE_FILE": str(BASE / "universe_momentum.csv"),
    "SCAN_DIR": str(BASE / "scans"),
    "SOURCE_INTERVAL": "1h",
    "HISTORY_DAYS": 120,           # calendar days of 1h bars (~160 4h candles; enough SMMA seed, ~4 min scan)
    "SPLIT_GAP_PCT": 35.0,         # an overnight gap larger than this = likely split/bonus; prior peak then unreliable
    "MIN_RR_LABEL": 1.0,           # buy candidates with R:R below this are tagged 'weak R:R' and sorted last
    "ST_PERIOD": 10,
    "ST_MULTIPLIER": 3.0,
    "SMMA_FAST": 11,
    "SMMA_SLOW": 21,
    "LOOKBACK_CANDLES": 10,        # 4h: fresh signal within the last N completed 4h candles (~1 week)
    "DAILY_LOOKBACK": 5,           # daily: fresh signal within the last N completed daily candles (0 = off)
    "TREND_SECTION": "1",          # "1" = also list stocks with Supertrend UP on both 4H and daily (with start dates)
    "RECO_SECTION": "1",           # "1" = BUY candidates (with upside to prior peak) and EXIT/AVOID (trend reversals)
    "MAX_TELEGRAM_LINES": 25,      # per section, to stay within Telegram's message limit
    "DAILY_HISTORY_DAYS": 200,     # calendar days of daily bars
    "RUN_MINUTE": 16,              # minute past the hour to scan (1h bars close at :15)
    "MARKET_OPEN": "09:15",
    "MARKET_CLOSE": "15:30",
    "REQUEST_GAP_SECONDS": 0.25,   # politeness gap between history calls
    "TELEGRAM_USER": "pabitra",    # OpenAlgo login id; blank = no Telegram
    "TELEGRAM_WHEN_EMPTY": "1",    # "1" = also send a short 'no signals' message each run
    "RUN_ONCE": "0",
    "VALIDATE_ONLY": "0",          # "1" = just check every universe symbol resolves in OpenAlgo, then exit
    "DEBUG_SYMBOL": "",            # e.g. GRSE: print recent 4H and daily candles with SMMA/Supertrend, then exit
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

TAG = os.environ.get("STRATEGY_NAME", "MOMENTUM_SCAN")


def now_ist() -> datetime:
    return datetime.now(IST)


def log(msg: str) -> None:
    print(f"{now_ist():%Y-%m-%d %H:%M:%S} | {msg}", flush=True)


def today_at(hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return now_ist().replace(hour=h, minute=m, second=0, microsecond=0)


def ok(r) -> bool:
    return isinstance(r, dict) and r.get("status") == "success"


# --------------------------------------------------------------------------
# Indicators
# --------------------------------------------------------------------------
def smma(series: pd.Series, n: int) -> pd.Series:
    """Wilder's smoothed moving average (TradingView 'SMMA'/'RMA'), seeded with SMA(n)."""
    vals = series.to_numpy(dtype=float)
    out = [float("nan")] * len(vals)
    if len(vals) < n:
        return pd.Series(out, index=series.index)
    prev = vals[:n].mean()
    out[n - 1] = prev
    for i in range(n, len(vals)):
        prev = (prev * (n - 1) + vals[i]) / n
        out[i] = prev
    return pd.Series(out, index=series.index)


def to_4h(df1h: pd.DataFrame) -> pd.DataFrame:
    """Aggregate 1h bars into NSE-session 4h candles: [09:15,13:15) and [13:15,15:30]."""
    if len(df1h) == 0:
        return df1h
    idx = pd.DatetimeIndex(df1h.index)
    if idx.tz is None:
        idx = idx.tz_localize(IST)
    else:
        idx = idx.tz_convert(IST)
    df = df1h.copy()
    df.index = idx
    minutes = idx.hour * 60 + idx.minute
    half = (minutes >= 13 * 60 + 15).astype(int)          # 0 = morning bucket, 1 = afternoon bucket
    key = pd.Series(idx.date.astype(str), index=idx) + "-" + pd.Series(half, index=idx).astype(str)
    g = df.groupby(key.values, sort=True)
    out = pd.DataFrame({
        "open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
        "close": g["close"].last(), "volume": g["volume"].sum() if "volume" in df else 0,
        "start": g.apply(lambda x: x.index.min()),
    })
    out = out.sort_values("start").set_index("start")
    return out


def drop_forming(df4h: pd.DataFrame) -> pd.DataFrame:
    """Remove the last 4h candle if its session bucket has not closed yet."""
    if len(df4h) == 0:
        return df4h
    last = df4h.index[-1]
    end = last.replace(hour=13, minute=15) if (last.hour * 60 + last.minute) < 13 * 60 + 15 else last.replace(hour=15, minute=30)
    return df4h.iloc[:-1] if now_ist() < end else df4h


def signals(df4h: pd.DataFrame, n: int | None = None) -> dict | None:
    """Return a dict describing qualifying signals on the given candles, or None.
    n = how many most-recent completed candles may contain the signal."""
    n = int(CONFIG["LOOKBACK_CANDLES"]) if n is None else int(n)
    need = max(int(CONFIG["SMMA_SLOW"]), int(CONFIG["ST_PERIOD"])) + n + 2
    if len(df4h) < need:
        return None
    st_line, direction = ta.supertrend(df4h["high"], df4h["low"], df4h["close"],
                                       int(CONFIG["ST_PERIOD"]), float(CONFIG["ST_MULTIPLIER"]))
    direction = pd.Series(direction, index=df4h.index) if not hasattr(direction, "iloc") else direction
    st_line = pd.Series(st_line, index=df4h.index) if not hasattr(st_line, "iloc") else st_line
    fast = smma(df4h["close"], int(CONFIG["SMMA_FAST"]))
    slow = smma(df4h["close"], int(CONFIG["SMMA_SLOW"]))

    # when did the current Supertrend regime start?
    st_since = df4h.index[-1]
    for i in range(len(df4h) - 1, 0, -1):
        if direction.iloc[i - 1] != direction.iloc[-1]:
            st_since = df4h.index[i]
            break
    st_flip = None
    smma_cross = None
    st_flip_down = None
    smma_cross_down = None
    for i in range(len(df4h) - n, len(df4h)):
        if i <= 0:
            continue
        if direction.iloc[i - 1] == 1.0 and direction.iloc[i] == -1.0:
            st_flip = df4h.index[i]
        if direction.iloc[i - 1] == -1.0 and direction.iloc[i] == 1.0:
            st_flip_down = df4h.index[i]
        if fast.iloc[i - 1] <= slow.iloc[i - 1] and fast.iloc[i] > slow.iloc[i]:
            smma_cross = df4h.index[i]
        if fast.iloc[i - 1] >= slow.iloc[i - 1] and fast.iloc[i] < slow.iloc[i]:
            smma_cross_down = df4h.index[i]
    return {
        "fresh": st_flip is not None or smma_cross is not None,
        "close": float(df4h["close"].iloc[-1]),
        "st_dir": "UP" if direction.iloc[-1] == -1.0 else "DOWN",
        "st_since": st_since,
        "st_flip": st_flip, "smma_cross": smma_cross,
        "st_flip_down": st_flip_down, "smma_cross_down": smma_cross_down,
        "st_line": float(st_line.iloc[-1]),
        "smma_fast": float(fast.iloc[-1]), "smma_slow": float(slow.iloc[-1]),
        "smma_bull": bool(fast.iloc[-1] > slow.iloc[-1]),
        "last_candle": df4h.index[-1],
        "prior_peak": prior_peak(df4h, direction),
    }


def prior_peak(df: pd.DataFrame, direction: pd.Series):
    """Highest high of the uptrend BEFORE the most recent downtrend, i.e. the peak from which the
    previous reversal happened. Returns (price, date) or (None, None)."""
    d = direction.to_numpy()
    i = len(d) - 1
    cur = d[i]
    while i >= 0 and d[i] == cur:          # back through the current regime
        i -= 1
    if cur == -1.0:                         # currently UP: skip the preceding DOWN regime too
        while i >= 0 and d[i] == 1.0:
            i -= 1
    # now i is the last bar of the previous UP regime (or -1)
    j = i
    while j >= 0 and d[j] == -1.0:
        j -= 1
    if i < 0:
        return None, None
    seg = df.iloc[j + 1:i + 1]
    # include the first bars of the following down regime (the top often prints there)
    tail = df.iloc[i + 1:min(i + 3, len(df))]
    seg = pd.concat([seg, tail])
    k = seg["high"].idxmax()
    peak = float(seg.loc[k, "high"])
    # corporate-action check: unadjusted data shows a huge overnight gap between the peak and today
    after = df.loc[k:]
    if len(after) > 1:
        gaps = (after["open"].to_numpy()[1:] / after["close"].to_numpy()[:-1] - 1) * 100
        if (abs(gaps) > float(CONFIG["SPLIT_GAP_PCT"])).any():
            return None, k            # peak exists but is not comparable to today's price scale
    return peak, k


# --------------------------------------------------------------------------
# Scanner
# --------------------------------------------------------------------------
class Scanner:
    def __init__(self):
        key = os.environ.get("OPENALGO_API_KEY") or os.environ.get("OPENALGO_APIKEY")
        host = os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000")
        if not key:
            raise SystemExit("OPENALGO_API_KEY not set")
        self.c = api(api_key=key, host=host)
        self.universe = self.load_universe()

    def load_universe(self) -> list[dict]:
        p = Path(CONFIG["UNIVERSE_FILE"])
        rows, seen = [], set()
        with p.open() as f:
            for r in csv.DictReader(f):
                s = r["symbol"].strip()
                if s and s not in seen:
                    seen.add(s)
                    rows.append({"symbol": s, "name": r.get("name", ""), "index": r.get("index", "")})
        log(f"universe: {len(rows)} symbols from {p.name}")
        return rows

    def bars_1h(self, symbol: str) -> pd.DataFrame | None:
        end = date.today()
        start = end - timedelta(days=int(CONFIG["HISTORY_DAYS"]))
        df = self.c.history(symbol=symbol, exchange=CONFIG["EXCHANGE"], interval=CONFIG["SOURCE_INTERVAL"],
                            start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns"):
            log(f"  {symbol}: history failed: {df}")
            return None
        return df

    def bars_daily(self, symbol: str) -> pd.DataFrame | None:
        end = date.today()
        start = end - timedelta(days=int(CONFIG["DAILY_HISTORY_DAYS"]))
        df = self.c.history(symbol=symbol, exchange=CONFIG["EXCHANGE"], interval="D",
                            start_date=str(start), end_date=str(end))
        if not hasattr(df, "columns") or len(df) == 0:
            return None
        # completed daily candles only: drop today's bar while the session is open
        idx = pd.DatetimeIndex(df.index)
        last = idx[-1].to_pydatetime()
        if last.date() >= date.today() and now_ist() < today_at(CONFIG["MARKET_CLOSE"]):
            df = df.iloc[:-1]
        return df

    def scan(self) -> tuple[list[dict], list[dict]]:
        """Returns (fresh_signal_hits, in_trend_rows)."""
        hits, trend, buys, sells, errors = [], [], [], [], 0
        t0 = time.time()
        for row in self.universe:
            sym = row["symbol"]
            try:
                df1 = self.bars_1h(sym)
                if df1 is None or len(df1) == 0:
                    errors += 1
                    continue
                df4 = drop_forming(to_4h(df1))
                sig4 = signals(df4)
                sigd = None
                if int(CONFIG["DAILY_LOOKBACK"]) > 0:
                    dfd = self.bars_daily(sym)
                    if dfd is not None:
                        sigd = signals(dfd, int(CONFIG["DAILY_LOOKBACK"]))
                    time.sleep(float(CONFIG["REQUEST_GAP_SECONDS"]))
                if sig4 is None and sigd is None:
                    continue
                base = dict(sig4) if sig4 else {"fresh": False, "close": float(df4["close"].iloc[-1]) if len(df4) else float("nan"),
                                                "st_dir": "", "st_since": None, "st_flip": None, "smma_cross": None,
                                                "smma_fast": float("nan"), "smma_slow": float("nan"), "smma_bull": False,
                                                "last_candle": df4.index[-1] if len(df4) else None}
                base["d_st_dir"] = sigd["st_dir"] if sigd else ""
                base["d_st_since"] = sigd["st_since"] if sigd else None
                base["d_st_flip"] = sigd["st_flip"] if sigd else None
                base["d_smma_cross"] = sigd["smma_cross"] if sigd else None
                base["d_smma_bull"] = sigd["smma_bull"] if sigd else False
                base["d_close"] = sigd["close"] if sigd else None
                base["d_st_flip_down"] = sigd["st_flip_down"] if sigd else None
                base["d_smma_cross_down"] = sigd["smma_cross_down"] if sigd else None
                base["d_st_line"] = sigd["st_line"] if sigd else None
                base["d_prior_peak"], base["d_prior_peak_date"] = (sigd["prior_peak"] if sigd else (None, None))
                base.update(row)
                fresh = (sig4 is not None and sig4["fresh"]) or (sigd is not None and sigd["fresh"])
                if fresh:
                    hits.append(base)
                if CONFIG["TREND_SECTION"] == "1" and base["st_dir"] == "UP" and base["d_st_dir"] == "UP":
                    trend.append(base)
                # --- recommendations ---
                reversal = []
                if base["st_flip_down"] is not None:
                    reversal.append(f"4H ST↓ {base['st_flip_down']:%d-%b %H:%M}")
                if base["d_st_flip_down"] is not None:
                    reversal.append(f"D ST↓ {base['d_st_flip_down']:%d-%b}")
                if base["d_smma_cross_down"] is not None:
                    reversal.append(f"D SMMA11x21↓ {base['d_smma_cross_down']:%d-%b}")
                if reversal:
                    base["reversal"] = reversal
                    sells.append(base)
                elif fresh and base["st_dir"] == "UP" and base["d_st_dir"] == "UP":
                    peak, pdate = base["d_prior_peak"], base["d_prior_peak_date"]
                    close = base["close"]
                    stop = base["d_st_line"] if base["d_st_line"] else base["st_line"]
                    base["upside_pct"] = (peak / close - 1) * 100 if peak else None
                    base["risk_pct"] = (1 - stop / close) * 100 if stop else None
                    base["rr"] = (base["upside_pct"] / base["risk_pct"]) if (base["upside_pct"] and base["risk_pct"] and base["risk_pct"] > 0) else None
                    base["stop"] = stop
                    buys.append(base)
            except Exception as e:
                errors += 1
                log(f"  {sym}: error {e}")
            time.sleep(float(CONFIG["REQUEST_GAP_SECONDS"]))
        log(f"scan done: {len(self.universe)} symbols, {len(hits)} fresh signals, {len(trend)} in uptrend (4H+D), "
            f"{len(buys)} buy candidates, {len(sells)} reversals, {errors} errors, {time.time()-t0:.0f}s")
        return hits, trend, buys, sells

    def report(self, result) -> None:
        hits, trend, buys, sells = result
        ts = now_ist()
        maxl = int(CONFIG["MAX_TELEGRAM_LINES"])

        # --- BUY candidates, ranked by upside to prior peak (unknown upside last) ---
        buy_lines = []
        min_rr = float(CONFIG["MIN_RR_LABEL"])
        def buy_key(x):
            suspect = x["upside_pct"] is None and x.get("d_prior_peak_date") is not None
            weak = x["rr"] is not None and x["rr"] < min_rr
            return (suspect, weak or (x["upside_pct"] is not None and x["upside_pct"] <= 0), -(x["upside_pct"] or 0))
        for b in sorted(buys, key=buy_key):
            if b["upside_pct"] is None and b.get("d_prior_peak_date") is not None:
                tgt = f"target n/a (corporate action after {b['d_prior_peak_date']:%d-%b-%y}; check adjusted chart)"
            elif b["upside_pct"] is None:
                tgt = "at new highs (no prior peak above)"
            elif b["upside_pct"] <= 0:
                tgt = f"above prior peak {b['d_prior_peak']:.0f} ({b['d_prior_peak_date']:%d-%b-%y})"
            else:
                tgt = f"target {b['d_prior_peak']:.0f} ({b['d_prior_peak_date']:%d-%b-%y}) +{b['upside_pct']:.1f}%"
            risk = f"stop {b['stop']:.0f} -{b['risk_pct']:.1f}%" if b["risk_pct"] is not None else ""
            rr = (f"R:R {b['rr']:.1f}" + (" weak R:R" if b["rr"] < min_rr else "")) if b["rr"] else ""
            tag = "H" if "HOLDING" in b["index"] else " "
            buy_lines.append(f"{tag}{b['symbol']:<12} {b['close']:>9.2f}  {tgt}  {risk}  {rr}".rstrip())
        buy_header = f"BUY candidates (fresh signal + ST UP on 4H & daily), by upside to prior peak: {len(buys)}  (H = holding)"

        # --- EXIT / AVOID on trend reversal ---
        sell_lines = []
        for x in sorted(sells, key=lambda x: ("HOLDING" not in x["index"], x["symbol"])):
            label = "EXIT " if "HOLDING" in x["index"] else "AVOID"
            sell_lines.append(f"{label} {x['symbol']:<12} {x['close']:>9.2f}  {' | '.join(x['reversal'])}")
        sell_header = f"Trend reversals (EXIT = you hold it, AVOID = watchlist/index): {len(sells)}"

        if CONFIG["RECO_SECTION"] == "1":
            log(buy_header)
            for ln in buy_lines:
                log("  " + ln)
            log(sell_header)
            for ln in sell_lines:
                log("  " + ln)
        lines = []
        for h in sorted(hits, key=lambda x: x["symbol"]):
            tags = []
            if h["st_flip"] is not None:
                tags.append(f"ST↑ {h['st_flip']:%d-%b %H:%M}")
            if h["smma_cross"] is not None:
                tags.append(f"SMMA11x21↑ {h['smma_cross']:%d-%b %H:%M}")
            if h.get("d_st_flip") is not None:
                tags.append(f"D-ST↑ {h['d_st_flip']:%d-%b}")
            if h.get("d_smma_cross") is not None:
                tags.append(f"D-SMMA11x21↑ {h['d_smma_cross']:%d-%b}")
            lines.append(f"{h['symbol']:<12} {h['close']:>9.2f}  {' | '.join(tags)}")
        header = (f"{TAG} {ts:%d-%b %H:%M} IST — {len(hits)} fresh signal(s): 4H (last {CONFIG['LOOKBACK_CANDLES']} candles) "
                  f"+ Daily (last {CONFIG['DAILY_LOOKBACK']} days)")
        log(header)
        for ln in lines:
            log("  " + ln)
        trend_lines = []
        fresh_syms = {h["symbol"] for h in hits}
        for t in sorted(trend, key=lambda x: (x["d_st_since"] or ts), reverse=True):
            mark = "*" if t["symbol"] in fresh_syms else " "
            smma_tag = ("4H✓" if t["smma_bull"] else "4H✗") + ("D✓" if t["d_smma_bull"] else "D✗")
            trend_lines.append(f"{mark}{t['symbol']:<12} {t['close']:>9.2f}  ST↑ since 4H {t['st_since']:%d-%b %H:%M} / D {t['d_st_since']:%d-%b}  SMMA {smma_tag}")
        trend_header = f"In uptrend (Supertrend UP on 4H and daily): {len(trend)}   (* = also in fresh list; SMMA ✓ = 11 above 21)"
        if CONFIG["TREND_SECTION"] == "1":
            log(trend_header)
            for ln in trend_lines:
                log("  " + ln)

        # CSV
        d = Path(CONFIG["SCAN_DIR"]); d.mkdir(parents=True, exist_ok=True)
        p = d / f"{ts:%Y-%m-%d}.csv"
        new = not p.exists()
        with p.open("a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["scan_time", "section", "symbol", "name", "index", "close", "st_dir_4h", "st_since_4h",
                            "st_flip_4h", "smma_cross_4h", "smma11_4h", "smma21_4h", "last_4h_candle",
                            "st_dir_daily", "st_since_daily", "st_flip_daily", "smma_cross_daily",
                            "reco", "prior_peak", "prior_peak_date", "upside_pct", "stop", "risk_pct", "rr", "reversal"])
            seen = set()
            buy_syms = {b["symbol"] for b in buys}
            sell_syms = {x["symbol"] for x in sells}
            for h in buys + sells + hits + trend:
                section = "buy" if h["symbol"] in buy_syms else "reversal" if h["symbol"] in sell_syms else "fresh" if h["symbol"] in fresh_syms else "trend"
                if (h["symbol"], section) in seen:
                    continue
                seen.add((h["symbol"], section))
                w.writerow([ts.strftime("%Y-%m-%d %H:%M"), section, h["symbol"], h["name"], h["index"], f"{h['close']:.2f}",
                            h["st_dir"], h["st_since"].strftime("%Y-%m-%d %H:%M") if h.get("st_since") is not None else "",
                            h["st_flip"].strftime("%Y-%m-%d %H:%M") if h["st_flip"] is not None else "",
                            h["smma_cross"].strftime("%Y-%m-%d %H:%M") if h["smma_cross"] is not None else "",
                            f"{h['smma_fast']:.2f}", f"{h['smma_slow']:.2f}",
                            h["last_candle"].strftime("%Y-%m-%d %H:%M") if h["last_candle"] is not None else "",
                            h.get("d_st_dir", ""), h["d_st_since"].strftime("%Y-%m-%d") if h.get("d_st_since") is not None else "",
                            h["d_st_flip"].strftime("%Y-%m-%d") if h.get("d_st_flip") is not None else "",
                            h["d_smma_cross"].strftime("%Y-%m-%d") if h.get("d_smma_cross") is not None else "",
                            ("BUY" if section == "buy" else ("EXIT" if section == "reversal" and "HOLDING" in h["index"] else "AVOID" if section == "reversal" else "")),
                            f"{h['d_prior_peak']:.2f}" if h.get("d_prior_peak") else "",
                            h["d_prior_peak_date"].strftime("%Y-%m-%d") if h.get("d_prior_peak_date") is not None else "",
                            f"{h['upside_pct']:.1f}" if h.get("upside_pct") is not None else "",
                            f"{h['stop']:.2f}" if h.get("stop") else "",
                            f"{h['risk_pct']:.1f}" if h.get("risk_pct") is not None else "",
                            f"{h['rr']:.2f}" if h.get("rr") else "",
                            " | ".join(h.get("reversal", []))])

        # Telegram
        if CONFIG["TELEGRAM_USER"] and (hits or trend or buys or sells or CONFIG["TELEGRAM_WHEN_EMPTY"] == "1"):
            def sect(h, ls):
                body = "\n".join(ls[:maxl]) + (f"\n… {len(ls) - maxl} more in CSV" if len(ls) > maxl else "")
                return h + ("\n" + body if ls else "\nNone.")
            msg = f"{TAG} {ts:%d-%b %H:%M} IST\n"
            if CONFIG["RECO_SECTION"] == "1":
                msg += "\n" + sect(buy_header, buy_lines) + "\n\n" + sect(sell_header, sell_lines) + "\n\n"
            msg += sect(header, lines)
            if CONFIG["TREND_SECTION"] == "1":
                msg += "\n\n" + sect(trend_header, trend_lines)
            msg += "\n\nRule-based output, not advice."
            try:
                self.c.telegram(username=CONFIG["TELEGRAM_USER"], message=msg[:3900])
            except Exception as e:
                log(f"telegram failed: {e}")


def next_run_time() -> datetime:
    """Next HH:RUN_MINUTE inside market hours, or tomorrow's first run."""
    now = now_ist()
    m = int(CONFIG["RUN_MINUTE"])
    open_, close_ = today_at(CONFIG["MARKET_OPEN"]), today_at(CONFIG["MARKET_CLOSE"])
    cand = now.replace(minute=m, second=0, microsecond=0)
    if cand <= now:
        cand += timedelta(hours=1)
    if cand < open_:
        cand = open_.replace(minute=m) + (timedelta(hours=1) if open_.minute > m else timedelta())
    if cand > close_ + timedelta(minutes=20):
        return None
    return cand


def validate(s: "Scanner") -> int:
    probe = s.c.symbol(symbol="RELIANCE", exchange=CONFIG["EXCHANGE"])
    if not ok(probe):
        log(f"API check failed before validating symbols: {probe}")
        log("Most likely an invalid/placeholder OPENALGO_API_KEY or OpenAlgo not running. Fix that and rerun.")
        return 1
    bad = []
    for row in s.universe:
        r = s.c.symbol(symbol=row["symbol"], exchange=CONFIG["EXCHANGE"])
        if ok(r):
            log(f"  OK   {row['symbol']:<12} {r.get('data', r).get('name', '') if isinstance(r.get('data', r), dict) else ''}")
        else:
            bad.append(row["symbol"])
            hint = s.c.search(query=row["name"].split("(")[0].strip()[:20] or row["symbol"], exchange=CONFIG["EXCHANGE"])
            cands = [d.get("symbol") for d in (hint.get("data") or [])[:5]] if ok(hint) else []
            log(f"  FAIL {row['symbol']:<12} {row['name']}  -> candidates: {cands}")
        time.sleep(float(CONFIG["REQUEST_GAP_SECONDS"]))
    log(f"validation done: {len(s.universe) - len(bad)} ok, {len(bad)} unresolved: {bad}")
    return 0


def debug_symbol(s: "Scanner", sym: str) -> int:
    pd.set_option("display.width", 160)
    p, m = int(CONFIG["ST_PERIOD"]), float(CONFIG["ST_MULTIPLIER"])

    def table(df, label):
        _, direction = ta.supertrend(df["high"], df["low"], df["close"], p, m)
        direction = pd.Series(direction, index=df.index) if not hasattr(direction, "iloc") else direction
        out = pd.DataFrame({
            "open": df["open"], "high": df["high"], "low": df["low"], "close": df["close"],
            f"smma{CONFIG['SMMA_FAST']}": smma(df["close"], int(CONFIG["SMMA_FAST"])),
            f"smma{CONFIG['SMMA_SLOW']}": smma(df["close"], int(CONFIG["SMMA_SLOW"])),
            "ST": direction.map({-1.0: "UP", 1.0: "DOWN"}),
        })
        log(f"{sym} {label}: {len(df)} completed candles; last 12:")
        print(out.tail(12).round(2).to_string(), flush=True)

    df1 = s.bars_1h(sym)
    if df1 is not None:
        table(drop_forming(to_4h(df1)), "4H")
    dfd = s.bars_daily(sym)
    if dfd is not None:
        table(dfd, "DAILY")
    return 0


def main() -> int:
    log(f"starting {TAG} | " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k not in ("UNIVERSE_FILE", "SCAN_DIR")))
    s = Scanner()
    if CONFIG["VALIDATE_ONLY"] == "1":
        return validate(s)
    if CONFIG["DEBUG_SYMBOL"]:
        return debug_symbol(s, CONFIG["DEBUG_SYMBOL"].strip().upper())
    probe = s.c.symbol(symbol="RELIANCE", exchange=CONFIG["EXCHANGE"])
    if not ok(probe):
        log(f"API check failed: {probe}. Check OPENALGO_API_KEY / that OpenAlgo is running. Exiting.")
        return 1
    s.report(s.scan())
    if CONFIG["RUN_ONCE"] == "1":
        return 0
    while True:
        nxt = next_run_time()
        if nxt is None:
            log("market closed for today; exiting (host restarts tomorrow)")
            return 0
        log(f"next scan at {nxt:%H:%M}")
        while now_ist() < nxt:
            time.sleep(min(30, max(1, (nxt - now_ist()).total_seconds())))
        s.report(s.scan())


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
