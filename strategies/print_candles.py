"""Print 5-minute candles for a symbol and date from OpenAlgo (read-only; places no orders).
Usage: OPENALGO_API_KEY=... python print_candles.py NIFTY NSE_INDEX 2026-11-13 13:30 15:30"""
import os, sys
from openalgo import api

sym, exch, day, t_from, t_to = (sys.argv[1:] + ["NIFTY", "NSE_INDEX", "", "09:15", "15:30"])[:5]
c = api(api_key=os.environ["OPENALGO_API_KEY"], host=os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000"))
df = c.history(symbol=sym, exchange=exch, interval="5m", start_date=day, end_date=day)
if not hasattr(df, "columns"):
    sys.exit(f"history failed (is the broker logged in on OpenAlgo today?): {df}")
print(f"{sym} 5m candles on {day} ({len(df)} rows)")
print("time   open      high      low       close")
for ts, r in df.iterrows():
    hm = f"{ts:%H:%M}"
    if t_from <= hm <= t_to:
        print(f"{hm}  {r['open']:<9.2f} {r['high']:<9.2f} {r['low']:<9.2f} {r['close']:<9.2f}")
