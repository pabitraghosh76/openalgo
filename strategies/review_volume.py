"""Review a day's setups against futures volume (read-only; places no orders).
Usage: OPENALGO_API_KEY=... python review_volume.py NIFTY 2026-11-13 13:45,14:05 25077.70 25106.4
  args: index symbol, date, break-candle start times (comma separated), entry spot, stop spot (optional)"""
import os, sys, math
from datetime import datetime, timedelta, date
import pandas as pd
from zoneinfo import ZoneInfo
from openalgo import api

IST = ZoneInfo("Asia/Kolkata")
sym, day_s, breaks = sys.argv[1], sys.argv[2], [x for x in sys.argv[3].split(",") if x]
entry = float(sys.argv[4]) if len(sys.argv) > 4 else None
stop = float(sys.argv[5]) if len(sys.argv) > 5 else None
day = date.fromisoformat(day_s)
BIN, HVN_RATIO, NEED = 25.0, 0.75, 1.2
c = api(api_key=os.environ["OPENALGO_API_KEY"], host=os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000"))


def hist(symbol, exchange, interval, start, end):
    df = c.history(symbol=symbol, exchange=exchange, interval=interval, start_date=str(start), end_date=str(end))
    if not hasattr(df, "columns"):
        sys.exit(f"history {symbol} {interval} failed (is the broker logged in on OpenAlgo?): {df}")
    idx = pd.DatetimeIndex(df.index)
    df.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    return df


def profile(df):
    base = math.floor(float(df["low"].min()) / BIN) * BIN
    n = int((float(df["high"].max()) - base) // BIN) + 1
    vol = [0.0] * n
    for h, l, v in zip(df["high"].astype(float), df["low"].astype(float), df["volume"].astype(float)):
        a, z = int((l - base) // BIN), int((h - base) // BIN)
        for k in range(a, z + 1):
            vol[k] += v / (z - a + 1)
    top, total = max(vol), sum(vol)
    pi = vol.index(top); lo = hi = pi; acc = vol[pi]
    while acc < 0.7 * total and (lo > 0 or hi < n - 1):
        up = vol[hi + 1] if hi < n - 1 else -1.0
        dn = vol[lo - 1] if lo > 0 else -1.0
        if up >= dn: hi += 1; acc += up
        else: lo -= 1; acc += dn
    mid = lambda k: base + (k + 0.5) * BIN
    hvn = [mid(k) for k in range(n) if vol[k] >= HVN_RATIO * top and vol[k] >= vol[max(k - 1, 0)] and vol[k] >= vol[min(k + 1, n - 1)]]
    return {"poc": mid(pi), "vah": base + (hi + 1) * BIN, "val": base + lo * BIN, "hvn": hvn}


r = c.expiry(symbol=sym, exchange="NFO", instrumenttype="futures")
exps = sorted(datetime.strptime(v, "%d-%b-%y").date() for v in r["data"])
fexp = next(x for x in exps if x >= day)
fut = f"{sym}{fexp:%d%b%y}FUT".upper()
f = hist(fut, "NFO", "1m", day - timedelta(days=5), day)
ix = hist(sym, "NSE_INDEX", "5m", day, day)
f5v = f["volume"].groupby(f.index.floor("5min")).sum()
f5c = f["close"].groupby(f.index.floor("5min")).last()
print(f"{sym} on {day}: futures {fut}, {len(f)} one-minute candles")

print("\n1. Volume on the break candles (the rule needs at least 1.2x the average of the previous 20 candles)")
print("   time   fut vol   avg prev 20   ratio   index close")
tday = [t for t in f5v.index if t.date() == day]
for t in tday:
    hm = f"{t:%H:%M}"
    k = f5v.index.get_loc(t)
    prior = f5v.iloc[max(0, k - 20):k]
    ratio = float(f5v.iloc[k]) / float(prior.mean()) if len(prior) >= 5 and prior.mean() > 0 else float("nan")
    near = any(abs((datetime.strptime(hm, "%H:%M") - datetime.strptime(b, "%H:%M")).total_seconds()) <= 600 for b in breaks)
    if near:
        mark = "  <-- BREAK CANDLE: " + ("PASSES" if ratio >= NEED else "FAILS (setup would be ignored)") if hm in breaks else ""
        ic = f"{float(ix['close'].get(t, float('nan'))):.2f}"
        print(f"   {hm}  {float(f5v.iloc[k]):>8.0f}  {float(prior.mean()):>11.0f}  {ratio:>6.2f}   {ic}{mark}")

print("\n2. High-volume levels (futures volume profile, shifted to the index by the futures premium)")
days = sorted({t.date() for t in f.index})
prev_day = [d for d in days if d < day][-1]
prev = profile(f[[t.date() == prev_day for t in f.index]])
for b in breaks:
    t = pd.Timestamp(f"{day} {b}", tz=IST)
    if t not in f5c.index or t not in ix.index:
        print(f"   {b}: candle not found"); continue
    basis = float(f5c.loc[t]) - float(ix["close"].loc[t])
    upto = f[(f.index >= pd.Timestamp(f"{day} 09:15", tz=IST)) & (f.index < t + pd.Timedelta(minutes=5))]
    tod = profile(upto)
    print(f"   at {b}: futures premium {basis:+.0f} pts")
    print(f"     previous session ({prev_day}): POC {prev['poc']-basis:.0f}, value area {prev['val']-basis:.0f} to {prev['vah']-basis:.0f}, "
          f"other high-volume nodes {[round(x-basis) for x in prev['hvn'] if abs(x-prev['poc'])>1]}")
    print(f"     today up to {b}: POC {tod['poc']-basis:.0f}, value area {tod['val']-basis:.0f} to {tod['vah']-basis:.0f}, "
          f"other high-volume nodes {[round(x-basis) for x in tod['hvn'] if abs(x-tod['poc'])>1]}")
    if entry and stop:
        R = abs(stop - entry); d = 1 if stop < entry else -1
        t1 = entry + d * R
        a = entry + d * 0.2 * R
        lo, hi = (a, t1) if d == 1 else (t1, a)
        pl = [("pPOC", prev["poc"] - basis)] + [("pHVN", x - basis) for x in prev["hvn"] if abs(x - prev["poc"]) > 1]
        tl = [("dPOC", tod["poc"] - basis)] + [("dHVN", x - basis) for x in tod["hvn"] if abs(x - tod["poc"]) > 1]
        pb = [(n, round(x)) for n, x in pl if lo <= x <= hi]
        tb = [(n, round(x)) for n, x in tl if lo <= x <= hi]
        print(f"     room to target for entry {entry:.0f}, stop {stop:.0f} (R {R:.0f}), first target {t1:.0f}: "
              f"previous-session levels in the way {pb or 'none'} -> {'BLOCKED' if pb else 'not blocked'}; "
              f"today's levels in the way (logged only) {tb or 'none'}")
