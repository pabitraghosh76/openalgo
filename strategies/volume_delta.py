"""Volume profile + estimated delta volume for one session of index FUTURES (read-only; places no orders).

Usage (on the VM, from ~/options-trader/openalgo):
  OPENALGO_API_KEY=... ~/.local/bin/uv run python ../strategies/volume_delta.py [INDEX] [YYYY-MM-DD]
  INDEX defaults to BANKNIFTY, the date to today (the last session if today has no candles yet).

What it prints / draws (also saved as state_smc/volume_delta.html):
  - volume profile of the session from 1-minute futures candles: POC, value area (70 %), high / low volume nodes
  - delta volume = estimated buying volume minus estimated selling volume.
    The broker's candles do NOT say which side was the aggressor, so delta is ESTIMATED from where each
    1-minute candle closed inside its range:  delta = volume x (2 x (close - low) / (high - low) - 1).
    A candle closing on its high counts as all buying, on its low as all selling, in the middle as neutral.
    It is a reasonable guide to pressure, not a true bid/ask footprint.
  - cumulative delta through the day against price, and where the two disagree (divergence)
  - delta at each price level: where volume was heavy but one-sided, and where heavy volume failed to move price
"""
import math
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
from openalgo import api

IST = ZoneInfo("Asia/Kolkata")
SYM = (sys.argv[1] if len(sys.argv) > 1 else "BANKNIFTY").upper()
DAY = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else datetime.now(IST).date()
INDEX_EXCH = "BSE_INDEX" if SYM in ("SENSEX", "BANKEX") else "NSE_INDEX"
FUT_EXCH = "BFO" if SYM in ("SENSEX", "BANKEX") else "NFO"
BIN = float(os.environ.get("BIN", {"NIFTY": 10, "BANKNIFTY": 25, "SENSEX": 50}.get(SYM, 25)))
HVN_RATIO, LVN_RATIO = 0.75, 0.25
c = api(api_key=os.environ["OPENALGO_API_KEY"], host=os.environ.get("OPENALGO_HOST", "http://127.0.0.1:5000"))


def hist(symbol, exchange, interval, start, end):
    df = c.history(symbol=symbol, exchange=exchange, interval=interval, start_date=str(start), end_date=str(end))
    if not hasattr(df, "columns"):
        sys.exit(f"history {symbol} {interval} failed (is the broker logged in on OpenAlgo?): {df}")
    idx = pd.DatetimeIndex(df.index)
    df.index = idx.tz_localize(IST) if idx.tz is None else idx.tz_convert(IST)
    return df.astype({k: float for k in ("open", "high", "low", "close", "volume") if k in df.columns})


def candle_delta(df):
    """Estimated delta per candle from the close location inside the candle's range."""
    rng = (df["high"] - df["low"])
    loc = ((df["close"] - df["low"]) / rng.where(rng > 0)).fillna(0.5)
    flat = rng <= 0
    step = df["close"].diff().fillna(0)
    loc = loc.where(~flat, 0.5 + 0.5 * step.apply(lambda x: (x > 0) - (x < 0)))
    return df["volume"] * (2 * loc - 1)


def build_profile(df):
    """Volume and estimated delta per price bin (each candle spread evenly over the bins it touched)."""
    base = math.floor(float(df["low"].min()) / BIN) * BIN
    n = int((float(df["high"].max()) - base) // BIN) + 1
    vol, dlt = [0.0] * n, [0.0] * n
    for h, l, v, d in zip(df["high"], df["low"], df["volume"], df["delta"]):
        a, z = int((l - base) // BIN), int((h - base) // BIN)
        for k in range(a, z + 1):
            vol[k] += v / (z - a + 1)
            dlt[k] += d / (z - a + 1)
    top, total = max(vol), sum(vol)
    pi = vol.index(top); lo = hi = pi; acc = vol[pi]
    while acc < 0.7 * total and (lo > 0 or hi < n - 1):
        up = vol[hi + 1] if hi < n - 1 else -1.0
        dn = vol[lo - 1] if lo > 0 else -1.0
        if up >= dn:
            hi += 1; acc += up
        else:
            lo -= 1; acc += dn
    mid = lambda k: base + (k + 0.5) * BIN
    peak = lambda k: vol[k] >= vol[max(k - 1, 0)] and vol[k] >= vol[min(k + 1, n - 1)]
    dip = lambda k: vol[k] <= vol[max(k - 1, 0)] and vol[k] <= vol[min(k + 1, n - 1)]
    return {"base": base, "n": n, "vol": vol, "delta": dlt, "poc": mid(pi), "poc_i": pi,
            "vah": base + (hi + 1) * BIN, "val": base + lo * BIN, "mid": mid, "top": top, "total": total,
            "hvn": [mid(k) for k in range(n) if k != pi and vol[k] >= HVN_RATIO * top and peak(k)],
            "lvn": [mid(k) for k in range(1, n - 1) if vol[k] <= LVN_RATIO * top and dip(k) and lo <= k <= hi]}


def lakh(x):
    return f"{x/1e5:+.2f}L" if abs(x) >= 1e5 else f"{x/1e3:+.1f}k"


# ---------------------------------------------------------------- data
r = c.expiry(symbol=SYM, exchange=FUT_EXCH, instrumenttype="futures")
if not isinstance(r, dict) or r.get("status") != "success":
    sys.exit(f"futures expiry lookup failed: {r}")
exps = sorted(datetime.strptime(v, "%d-%b-%y").date() for v in r["data"])
raw = None
for back in range(0, 6):                       # today, else the latest session with candles
    d = DAY - timedelta(days=back)
    fexp = next((x for x in exps if x >= d), None)
    if fexp is None:
        continue
    fut = f"{SYM}{fexp:%d%b%y}FUT".upper()
    f = hist(fut, FUT_EXCH, "1m", d - timedelta(days=6), d)
    if len(f) and any(t.date() == d for t in f.index):
        raw, DAY = f, d
        break
    if len(sys.argv) > 2:
        break
if raw is None:
    sys.exit(f"no 1-minute futures candles found for {SYM} on or before {DAY}")
if float(raw["volume"].sum()) <= 0:
    sys.exit("futures candles carry no volume")
raw["delta"] = candle_delta(raw)
day = raw[[t.date() == DAY for t in raw.index]]
prev_days = sorted({t.date() for t in raw.index if t.date() < DAY})
prev = raw[[t.date() == prev_days[-1] for t in raw.index]] if prev_days else None
P = build_profile(day)
PP = build_profile(prev) if prev is not None and len(prev) else None

o, h, l, cl = day["open"].iloc[0], day["high"].max(), day["low"].min(), day["close"].iloc[-1]
tot_v, tot_d = day["volume"].sum(), day["delta"].sum()
cvd = day["delta"].cumsum()
print(f"{SYM} futures {fut} on {DAY}: {len(day)} one-minute candles, {day.index[0]:%H:%M} to {day.index[-1]:%H:%M}")
print(f"  open {o:.1f}  high {h:.1f}  low {l:.1f}  last {cl:.1f}   change {cl - o:+.1f}")
print(f"  volume {tot_v/1e5:.2f}L   estimated delta {lakh(tot_d)} ({100 * tot_d / tot_v:+.1f}% of volume)")

print("\n1. Volume profile")
print(f"  POC {P['poc']:.0f}   value area {P['val']:.0f} - {P['vah']:.0f} (70% of volume)   price is "
      + ("ABOVE the value area" if cl > P["vah"] else "BELOW the value area" if cl < P["val"] else "inside the value area")
      + f", {cl - P['poc']:+.0f} from POC")
print("  high-volume nodes: " + (", ".join(f"{x:.0f}" for x in P["hvn"]) or "none besides the POC"))
print("  low-volume nodes inside the value area: " + (", ".join(f"{x:.0f}" for x in P["lvn"]) or "none"))
if PP:
    print(f"  previous session ({prev_days[-1]}): POC {PP['poc']:.0f}, value area {PP['val']:.0f} - {PP['vah']:.0f}; "
          f"today's POC is {P['poc'] - PP['poc']:+.0f} from it; today opened "
          + ("above" if o > PP["vah"] else "below" if o < PP["val"] else "inside") + " yesterday's value area")

print("\n2. Profile by price (volume bar, then estimated delta; * = POC, [ ] = value area edge)")
shown = [k for k in range(P["n"]) if P["vol"][k] >= 0.03 * P["top"]]
for k in reversed(shown):
    v, d = P["vol"][k], P["delta"][k]
    mark = "*" if k == P["poc_i"] else "]" if abs(P["base"] + (k + 1) * BIN - P["vah"]) < 1e-6 else "[" if abs(P["base"] + k * BIN - P["val"]) < 1e-6 else " "
    here = " <- last" if P["base"] + k * BIN <= cl < P["base"] + (k + 1) * BIN else ""
    print(f"  {P['mid'](k):8.0f} {mark} {'#' * max(1, round(30 * v / P['top'])):<30} {v/1e3:7.1f}k  delta {d/1e3:+7.1f}k ({100 * d / v:+4.0f}%){here}")

print("\n3. Cumulative delta through the day (30-minute blocks)")
print("   block    price chg   block delta   cum delta   reading")
blk = day.groupby(day.index.floor("30min")).agg(o=("open", "first"), c=("close", "last"), v=("volume", "sum"), d=("delta", "sum"))
run = 0.0
for t, row in blk.iterrows():
    run += row["d"]
    pc, share = row["c"] - row["o"], row["d"] / row["v"] if row["v"] else 0
    if pc > 0 and share < -0.05: note = "price up on net selling (weak rise / absorption of sellers)"
    elif pc < 0 and share > 0.05: note = "price down on net buying (weak fall / absorption of buyers)"
    elif abs(share) >= 0.15: note = "strong " + ("buying" if share > 0 else "selling")
    else: note = ""
    print(f"   {t:%H:%M}   {pc:+8.1f}   {lakh(row['d']):>10}   {lakh(run):>10}   {note}")

half = len(day) // 2
if half > 10:
    p1, p2 = day["close"].iloc[half - 1] - o, cl - day["close"].iloc[half - 1]
    d1, d2 = day["delta"].iloc[:half].sum(), day["delta"].iloc[half:].sum()
    print(f"\n   first half: price {p1:+.1f}, delta {lakh(d1)}   second half: price {p2:+.1f}, delta {lakh(d2)}")
hi_t, lo_t = day["high"].idxmax(), day["low"].idxmin()
print(f"   day high {h:.1f} at {hi_t:%H:%M} with cumulative delta {lakh(cvd.loc[hi_t])}; "
      f"day low {l:.1f} at {lo_t:%H:%M} with cumulative delta {lakh(cvd.loc[lo_t])}; now {lakh(cvd.iloc[-1])}")

print("\n4. Levels where delta stands out (bins with at least 40% of the POC's volume)")
big = [k for k in range(P["n"]) if P["vol"][k] >= 0.4 * P["top"]]
for k in sorted(big, key=lambda k: -abs(P["delta"][k] / P["vol"][k]))[:6]:
    s = P["delta"][k] / P["vol"][k]
    where = "above" if P["mid"](k) > cl else "below"
    print(f"   {P['mid'](k):.0f} ({where} last): {'buyers' if s > 0 else 'sellers'} dominant, delta {100 * s:+.0f}% of {P['vol'][k]/1e3:.0f}k")

# ---------------------------------------------------------------- html
c5 = day.groupby(day.index.floor("5min")).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                               close=("close", "last"), volume=("volume", "sum"), delta=("delta", "sum"))
W, H, ML, PW, MT, CH, DH = 1180, 760, 64, 230, 28, 430, 150
pw = W - ML - PW - 30
lo_p, hi_p = P["base"], P["base"] + P["n"] * BIN
py = lambda p: MT + (hi_p - p) / (hi_p - lo_p) * CH
n5 = len(c5); cw = pw / max(n5, 1)
g = []
for k in range(0, P["n"] + 1, max(1, P["n"] // 10)):
    p = lo_p + k * BIN
    g.append(f'<line x1="{ML}" y1="{py(p):.1f}" x2="{ML + pw}" y2="{py(p):.1f}" stroke="#eee"/><text x="{ML - 6}" y="{py(p) + 4:.1f}" font-size="11" text-anchor="end">{p:.0f}</text>')
g.append(f'<rect x="{ML}" y="{py(P["vah"]):.1f}" width="{pw}" height="{py(P["val"]) - py(P["vah"]):.1f}" fill="#7e57c2" opacity="0.06"/>')
for name, lv, col in (("POC", P["poc"], "#6a1b9a"), ("VAH", P["vah"], "#9575cd"), ("VAL", P["val"], "#9575cd")):
    g.append(f'<line x1="{ML}" y1="{py(lv):.1f}" x2="{ML + pw}" y2="{py(lv):.1f}" stroke="{col}" stroke-dasharray="5,3"/>'
             f'<text x="{ML + 4}" y="{py(lv) - 3:.1f}" font-size="11" fill="{col}">{name} {lv:.0f}</text>')
if PP:
    for name, lv in (("pPOC", PP["poc"]), ("pVAH", PP["vah"]), ("pVAL", PP["val"])):
        if lo_p <= lv <= hi_p:
            g.append(f'<line x1="{ML}" y1="{py(lv):.1f}" x2="{ML + pw}" y2="{py(lv):.1f}" stroke="#bbb" stroke-dasharray="2,4"/>'
                     f'<text x="{ML + pw - 4}" y="{py(lv) - 3:.1f}" font-size="10" fill="#999" text-anchor="end">{name} {lv:.0f}</text>')
for i, (t, r5) in enumerate(c5.iterrows()):
    x = ML + i * cw + cw / 2; col = "#2e7d32" if r5["close"] >= r5["open"] else "#c62828"
    top_, bot_ = py(max(r5["open"], r5["close"])), py(min(r5["open"], r5["close"]))
    g.append(f'<line x1="{x:.1f}" y1="{py(r5["high"]):.1f}" x2="{x:.1f}" y2="{py(r5["low"]):.1f}" stroke="{col}"/>'
             f'<rect x="{x - cw * 0.35:.1f}" y="{top_:.1f}" width="{cw * 0.7:.1f}" height="{max(1, bot_ - top_):.1f}" fill="{col}"/>')
    if t.minute == 15 or i == 0:
        g.append(f'<text x="{x:.1f}" y="{MT + CH + 14}" font-size="10" text-anchor="middle" fill="#666">{t:%H:%M}</text>')
# horizontal profile, split into estimated buy / sell volume
x0 = ML + pw + 14; bh = CH / P["n"]
for k in range(P["n"]):
    v, d = P["vol"][k], P["delta"][k]
    if v <= 0:
        continue
    buy, sell = (v + d) / 2, (v - d) / 2
    y = py(lo_p + (k + 1) * BIN); wb, ws = PW * 0.8 * buy / P["top"], PW * 0.8 * sell / P["top"]
    g.append(f'<rect x="{x0:.1f}" y="{y + 0.5:.1f}" width="{ws:.1f}" height="{max(1, bh - 1):.1f}" fill="#e57373"/>'
             f'<rect x="{x0 + ws:.1f}" y="{y + 0.5:.1f}" width="{wb:.1f}" height="{max(1, bh - 1):.1f}" fill="#81c784"/>')
g.append(f'<text x="{x0}" y="{MT - 8}" font-size="11" fill="#444">volume by price: red = est. selling, green = est. buying</text>')
# 5-minute delta bars + cumulative delta line
y0 = MT + CH + 40; mxd = max(abs(c5["delta"]).max(), 1.0); cv = c5["delta"].cumsum(); lo_c, hi_c = min(cv.min(), 0), max(cv.max(), 0)
span = (hi_c - lo_c) or 1.0
cy = lambda v: y0 + (hi_c - v) / span * DH
g.append(f'<line x1="{ML}" y1="{cy(0):.1f}" x2="{ML + pw}" y2="{cy(0):.1f}" stroke="#bbb"/>'
         f'<text x="{ML}" y="{y0 - 8}" font-size="11" fill="#444">bars = estimated delta per 5-minute candle · line = cumulative delta</text>')
mid_y = y0 + DH / 2
for i, d in enumerate(c5["delta"]):
    x = ML + i * cw + cw * 0.15; hgt = (DH / 2) * abs(d) / mxd
    g.append(f'<rect x="{x:.1f}" y="{(mid_y - hgt) if d >= 0 else mid_y:.1f}" width="{cw * 0.7:.1f}" height="{max(0.5, hgt):.1f}" fill="{"#81c784" if d >= 0 else "#e57373"}" opacity="0.55"/>')
pts = " ".join(f"{ML + i * cw + cw / 2:.1f},{cy(v):.1f}" for i, v in enumerate(cv))
g.append(f'<polyline points="{pts}" fill="none" stroke="#1565c0" stroke-width="2"/>'
         f'<text x="{ML + pw + 6}" y="{cy(cv.iloc[-1]) + 4:.1f}" font-size="11" fill="#1565c0">{lakh(cv.iloc[-1])}</text>')
html = f"""<!doctype html><html><head><meta charset="utf-8"><title>{SYM} volume profile and delta {DAY}</title>
<style>body{{font-family:-apple-system,Segoe UI,Arial,sans-serif;margin:18px;color:#222}}</style></head><body>
<h2>{SYM} futures ({fut}) — volume profile and estimated delta, {DAY:%d %b %Y}</h2>
<p style="font-size:13px;color:#555">Built {datetime.now(IST):%d-%b %H:%M} IST from 1-minute candles. POC {P['poc']:.0f}, value area {P['val']:.0f} - {P['vah']:.0f}.
Volume {tot_v/1e5:.2f}L, estimated delta {lakh(tot_d)} ({100 * tot_d / tot_v:+.1f}%). Delta is estimated from where each candle closed in its range, not from true bid/ask trades.</p>
<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">{''.join(g)}</svg></body></html>"""
out = Path(os.environ.get("OUT_DIR") or Path(__file__).resolve().parent / "state_smc")
try:
    out.mkdir(parents=True, exist_ok=True)
    (out / "volume_delta.html").write_text(html)
    print(f"\npage written: {out / 'volume_delta.html'}  (http://<vm>:8080/state_smc/volume_delta.html)")
except Exception as e:
    print(f"\npage not written: {e}")
