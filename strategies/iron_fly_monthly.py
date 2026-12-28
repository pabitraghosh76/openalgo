"""
Monthly IRON FLY with hedge-tightening adjustments (v1.2.2)  -  OpenAlgo hosted strategy
======================================================================================
One campaign per index, both managed by this one script: BANKNIFTY and NIFTY (NFO, NRML, carried overnight).

Entry day
  BANKNIFTY : the LAST trading day of the calendar month, for NEXT month's expiry; and, while no BANKNIFTY
              campaign is open, any trading day up to the BN_ENTRY_UNTIL_DAY (7th) of the month for THAT
              month's expiry (so a missed month-end is caught in the first week).
  NIFTY     : any trading day on which no NIFTY campaign is open, for the first expiry that is at least
              MIN_DAYS_TO_EXPIRY (28) calendar days away (NIFTY_MONTHLY_ONLY=1 restricts that to monthly expiries).
  Not on a day on which that index's campaign was closed (re-entry waits for the next trading day), and an
  expiry that already had a campaign is not entered again.
Entry (between ENTRY_TIME and ENTRY_LATEST)
  - sold strike : the strike (multiple of STRIKE_MULTIPLE) near the money where the CE and PE premiums are
                  closest to each other. Sell 1 CE + 1 PE there.
  - hedges      : buy the CE at strike + W and the PE at strike - W, W = (CE + PE premium) x WING_FACTOR,
                  rounded to the strike multiple (or WING_POINTS_<INDEX> when set). So the hedges sit at
                  about the breakevens of the bare straddle.
  - hedges are bought first, then the two options are sold.

Management every POLL_SECONDS on campaign P&L = booked (closed legs) + open legs at last price:
  1. PROFIT EXIT : P&L >= TARGET_PNL_PER_LOT (7500) x lots on CONFIRM_CHECKS consecutive checks -> close all.
                   After an adjustment the target is the lower of that and TARGET_AFTER_ADJ_PCT (60) % of the
                   structure's new maximum profit, so an adjusted campaign can still book.
                   (sold legs bought back first, then the hedges sold).
  2. BREAKEVEN ADJUSTMENT : the expiry breakevens are sold strike +/- (expiry profit at the sold strike per
                   unit). When the spot stays beyond a breakeven for BREACH_CONFIRM_SECONDS, the hedge on
                   that (challenged) side is moved closer to the sold strike: the new hedge is BOUGHT first,
                   then the old hedge is SOLD. The new strike is the farthest one that makes the expiry payoff
                   on that side >= 0 everywhere ("fully green"), priced at the ask for the buy and the bid for
                   the sale. The other side's hedge is left where it is, to keep the maximum profit (v1.2;
                   OTHER_SIDE_CUT < 1 would also pull it in, as v1.1 did). If no strike makes the side green,
                   ADJ_PARTIAL=1 takes the best strike when it improves the side by ADJ_MIN_IMPROVE_PTS or more.
  3. SECOND BREACH : once a campaign has been adjusted, the next time the spot stays beyond a breakeven (either
                   side) for BREACH_CONFIRM_SECONDS the whole campaign is CLOSED. There is no second adjustment.
  4. EXPIRY : at EXPIRY_SETTLE_TIME on expiry day the open legs are settled at intrinsic value from the index
                   spot (cash settled, no orders) and the campaign closes.
  There is NO stop-loss: the loss is limited by the hedges only (see the worst case on the page).

Page : STATE_DIR/ironfly.html for both indexes: payoff at expiry, breakevens, reward:risk, probability of
       profit, legs with Greeks, net Greeks, margin, option chain, open-interest bars, adjustments.
State: STATE_DIR/<INDEX>.json while open (archived on close, one row per campaign in campaigns.csv).
DRY_RUN=1 prints what it would do and places nothing; with DRY_RUN=1, FORCE_ENTRY=1 ignores the calendar rule.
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

from openalgo import api

IST = ZoneInfo("Asia/Kolkata")
CONFIG = {
    "INDEXES": "BANKNIFTY,NIFTY",
    "PRODUCT": "NRML",
    "LOTS": 1,
    "BN_ENTRY_UNTIL_DAY": 7,        # BANKNIFTY: with no open campaign, also enter up to this day of the month
    "MIN_DAYS_TO_EXPIRY": 28,       # NIFTY: first expiry at least this many calendar days away
    "NIFTY_MONTHLY_ONLY": "0",      # "1" = NIFTY uses monthly expiries only (better liquidity far out)
    "STRIKE_MULTIPLE": 100.0,       # the sold strike is a multiple of this
    "HEDGE_MULTIPLE_BANKNIFTY": 100.0,   # hedge strikes (entry and adjustments) are multiples of this
    "HEDGE_MULTIPLE_NIFTY": 50.0,
    "ATM_WINDOW_PCT": 2.0,          # the sold strike is searched within this % of the spot
    "WING_FACTOR": 1.0,             # hedge distance = (CE + PE premium) x this
    "WING_POINTS_BANKNIFTY": 0.0,   # > 0 = fixed hedge distance in points instead
    "WING_POINTS_NIFTY": 0.0,
    "ENTRY_TIME": "10:15",
    "ENTRY_LATEST": "15:00",
    "TARGET_PNL_PER_LOT": 7500.0,
    "TARGET_AFTER_ADJ_PCT": 60.0,   # after an adjustment: target = lower of the above and this % of the new max profit
    "CONFIRM_CHECKS": 2,            # the profit exit must hold on this many consecutive checks
    "BREACH_CONFIRM_SECONDS": 3600, # spot must stay beyond a breakeven this long before the hedge is moved
    "SECOND_BREACH": "EXIT",        # "EXIT" = a breach after an adjustment closes the campaign; "ADJUST" = adjust again
    "OTHER_SIDE_CUT": 1.0,          # 1.0 = leave the other side's hedge alone; 0.5 = also pull it in to halve that side's worst case
    "ADJ_PARTIAL": "1",             # "1" = if "fully green" is not possible, take the best improvement
    "ADJ_MIN_IMPROVE_PTS": 20.0,    # ... but only if the challenged side's worst case improves by this many points
    "MARKET_OPEN": "09:16",
    "MARKET_CLOSE": "15:29",
    "EXPIRY_SETTLE_TIME": "15:29",
    "POLL_SECONDS": 15,
    "PAGE_REFRESH_SECONDS": 15,
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 45,
    "ANALYTICS_SECONDS": 300,       # Greeks / POP / option chain / OI / margin on the page are refreshed this often
    "CHAIN_TABLE_STRIKES": 8,       # strikes each side of the money in the page's option chain
    "STATE_DIR": str(Path.home() / "options-trader" / "strategies" / "state_ironfly"),
    "TELEGRAM_USER": "pabitra",
    "RECONCILE": "WARN",            # "WARN" = a position-book mismatch is only logged (another strategy may hold the
                                    # same options); "FREEZE" = the campaign is not touched until a person has checked
    "FORCE_ENTRY": "0",             # DRY_RUN only: evaluate the entry today regardless of the calendar rule
    "DRY_RUN": "0",
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

STRATEGY_TAG = os.environ.get("STRATEGY_NAME", "IRON_FLY_MONTHLY")
INDEX_TABLE = {
    "BANKNIFTY": {"index_exchange": "NSE_INDEX", "option_exchange": "NFO", "entry": "MONTH_END", "step": 100.0},
    "NIFTY":     {"index_exchange": "NSE_INDEX", "option_exchange": "NFO", "entry": "ROLLING", "step": 50.0},
}
CSV_COLS = ["underlying", "entered", "closed", "expiry", "strike", "exit_reason", "adjustments", "orders", "final_pnl"]


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------
class Incomplete(Exception):
    """An entry or adjustment stopped half-way: the campaign is frozen until a person has checked the broker."""


def now_ist() -> datetime:
    return datetime.now(IST)


def today_ist() -> date:
    return now_ist().date()


def log(msg: str) -> None:
    print(f"{now_ist():%Y-%m-%d %H:%M:%S} | {msg}", flush=True)


_ONCE: dict = {}


def log_once(key: str, msg: str) -> None:
    """Log a message that would repeat on every check only when its text changes."""
    if _ONCE.get(key) != msg:
        _ONCE[key] = msg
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


def load_campaign(und: str) -> dict | None:
    p = state_dir() / f"{und}.json"
    return json.loads(p.read_text()) if p.exists() else None


def save_campaign(c: dict) -> None:
    c["updated"] = now_ist().isoformat()
    p = state_dir() / f"{c['underlying']}.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(c, indent=2, default=str))
    tmp.replace(p)


def archive_campaign(c: dict) -> None:
    d = state_dir() / "archive"
    d.mkdir(exist_ok=True)
    (d / f"{c['underlying']}_{c['entered'][:10]}_{c['closed'][:16].replace(':', '')}.json").write_text(
        json.dumps(c, indent=2, default=str))
    p = state_dir() / "campaigns.csv"
    new = not p.exists()
    with p.open("a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(CSV_COLS)
        w.writerow([c["underlying"], c["entered"], c["closed"], c["expiry"], f"{c['strike']:.0f}", c.get("exit_reason"),
                    len(c.get("adjustments", [])), c.get("orders", 0), f"{c.get('final_pnl', 0):.0f}"])
    (state_dir() / f"{c['underlying']}.json").unlink(missing_ok=True)


def past_campaigns(und: str) -> list[dict]:
    p = state_dir() / "campaigns.csv"
    if not p.exists():
        return []
    try:
        with p.open() as f:
            return [r for r in csv.DictReader(f) if (r.get("underlying") or "").upper() == und]
    except Exception as e:
        log(f"campaigns.csv could not be read ({e})")
        return []


def intrinsic(side: str, strike: float, spot: float) -> float:
    return max(0.0, spot - strike) if side == "CE" else max(0.0, strike - spot)


def on_hedge_multiple(und: str, strike: float) -> bool:
    m = float(CONFIG.get(f"HEDGE_MULTIPLE_{und}", CONFIG["STRIKE_MULTIPLE"]) or 0)
    return m <= 0 or abs(strike / m - round(strike / m)) < 1e-9


def effective_target(c: dict, pr: dict) -> float:
    """Profit target in rupees: the fixed target, or after an adjustment the lower of it and a share of the
    structure's current maximum profit."""
    tgt = float(CONFIG["TARGET_PNL_PER_LOT"]) * int(CONFIG["LOTS"])
    if tgt > 0 and c.get("adjustments") and pr["peak"] > 0:
        tgt = min(tgt, pr["peak"] * c["qty"] * float(CONFIG["TARGET_AFTER_ADJ_PCT"]) / 100.0)
    return tgt


def on_multiple(strike: float) -> bool:
    m = float(CONFIG["STRIKE_MULTIPLE"])
    return m <= 0 or abs(strike / m - round(strike / m)) < 1e-9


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
        self._holidays: dict = {}

    # ---- calendar ----
    def holidays(self, year: int) -> set:
        if year not in self._holidays:
            r = self.c.holidays(year=year)
            out = set()
            for h in (r["data"] if ok(r) else []):
                if h.get("holiday_type") == "TRADING_HOLIDAY" and "NFO" in h.get("closed_exchanges", []):
                    out.add(datetime.strptime(h["date"], "%Y-%m-%d").date())
            self._holidays[year] = out
        return self._holidays[year]

    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays(d.year)

    def is_last_trading_day_of_month(self, d: date) -> bool:
        if not self.is_trading_day(d):
            return False
        n = d + timedelta(days=1)
        while n.month == d.month:
            if self.is_trading_day(n):
                return False
            n += timedelta(days=1)
        return True

    def expiries(self, und: str) -> list[date]:
        r = self.c.expiry(symbol=und, exchange=INDEX_TABLE[und]["option_exchange"], instrumenttype="options")
        if not ok(r):
            raise RuntimeError(f"expiry lookup failed for {und}: {r}")
        return sorted(datetime.strptime(s, "%d-%b-%y").date() for s in r["data"])

    # ---- market data ----
    def spot(self, und: str) -> float:
        r = self.c.quotes(symbol=und, exchange=INDEX_TABLE[und]["index_exchange"])
        if not ok(r):
            raise RuntimeError(f"index quote failed for {und}: {r}")
        return float(r["data"]["ltp"])

    def chain(self, und: str, expiry: date, greeks: bool = False, count: int | None = None) -> dict:
        """Option chain, `count` strikes each side of the money (default CHAIN_STRIKE_COUNT). Measured on the
        VM: about 0.15 s per strike row without Greeks and 0.25 s with them, so the page asks for few."""
        r = self.c.optionchain(underlying=und, exchange=INDEX_TABLE[und]["index_exchange"],
                               expiry_date=f"{expiry:%d%b%y}".upper(),
                               strike_count=int(count or CONFIG["CHAIN_STRIKE_COUNT"]), with_greeks=greeks)
        if not ok(r):
            raise RuntimeError(f"optionchain failed for {und} {expiry}: {str(r)[:200]}")
        return r

    def ltp(self, und: str, symbol: str) -> float:
        r = self.c.quotes(symbol=symbol, exchange=INDEX_TABLE[und]["option_exchange"])
        if not ok(r):
            raise RuntimeError(f"quotes failed for {symbol}: {r}")
        return float(r["data"]["ltp"])

    # ---- orders ----
    def market_order(self, und: str, symbol: str, action: str, qty: int) -> float:
        """Returns the fill price. Raises if the order is not confirmed filled."""
        if self.dry:
            px = self.ltp(und, symbol)
            log(f"DRY RUN {action} {qty} {symbol} @~{px}")
            return px
        r = self.c.placeorder(strategy=STRATEGY_TAG, symbol=symbol, action=action,
                              exchange=INDEX_TABLE[und]["option_exchange"], price_type="MARKET",
                              product=CONFIG["PRODUCT"], quantity=qty)
        if not ok(r):
            raise RuntimeError(f"placeorder {action} {symbol} failed: {r}")
        oid = str(r["orderid"])
        deadline = time.time() + float(CONFIG["FILL_TIMEOUT_SECONDS"])
        while time.time() < deadline:
            s = self.c.orderstatus(order_id=oid, strategy=STRATEGY_TAG)
            if ok(s):
                status = str(s["data"].get("order_status", "")).lower()
                if status == "complete":
                    px = float(s["data"].get("average_price") or 0)
                    log(f"FILLED {action} {qty} {symbol} @ {px} (order {oid})")
                    return px
                if status in ("rejected", "cancelled"):
                    raise RuntimeError(f"order {oid} {status}: {s['data']}")
            time.sleep(1)
        raise RuntimeError(f"order {oid} not filled within timeout; CHECK BROKER ORDER BOOK")

    def position_qty(self, und: str, symbol: str) -> int | None:
        r = self.c.positionbook()
        if not ok(r):
            return None
        for p in r["data"]:
            if (p.get("symbol") == symbol and p.get("exchange") == INDEX_TABLE[und]["option_exchange"]
                    and str(p.get("product", CONFIG["PRODUCT"])).upper() == CONFIG["PRODUCT"]):
                return int(float(p.get("quantity", 0)))
        return 0

    def margin_required(self, c: dict) -> float | None:
        pos = [{"symbol": l["symbol"], "exchange": INDEX_TABLE[c["underlying"]]["option_exchange"],
                "action": "SELL" if l["role"] == "SHORT" else "BUY", "product": CONFIG["PRODUCT"],
                "pricetype": "MARKET", "quantity": str(c["qty"])}
               for l in sorted(c["legs"], key=lambda x: x["role"] != "SHORT") if l["open"]]
        if not pos:
            return None
        r = self.c.margin(positions=pos)
        return float(r["data"].get("total_margin_required") or 0) if ok(r) else None

    def alert(self, msg: str) -> None:
        log(f"ALERT: {msg}")
        if CONFIG["TELEGRAM_USER"]:
            try:
                self.c.telegram(username=CONFIG["TELEGRAM_USER"], message=f"[{STRATEGY_TAG}] {msg}")
            except Exception as e:
                log(f"telegram failed: {e}")


# --------------------------------------------------------------------------
# Campaign model and payoff
# --------------------------------------------------------------------------
def leg_pnl(leg: dict, price: float, qty: int) -> float:
    return (leg["entry"] - price) * qty if leg["role"] == "SHORT" else (price - leg["entry"]) * qty


def open_leg(c: dict, role: str, side: str) -> dict | None:
    for l in c["legs"]:
        if l["open"] and l["role"] == role and l["side"] == side:
            return l
    return None


def expiry_payoff(c: dict, s: float) -> float:
    """Campaign P&L if the index settles at s: booked legs + every open leg at intrinsic value."""
    total = c.get("booked_pnl", 0.0)
    for l in c["legs"]:
        if l["open"]:
            total += leg_pnl(l, intrinsic(l["side"], l["strike"], s), c["qty"])
    return total


def profile(c: dict) -> dict:
    """Expiry profile in POINTS per unit: profit at the sold strike, the two tails, and the breakevens
    (None when that side cannot lose at expiry)."""
    k, q = c["strike"], c["qty"]
    peak = expiry_payoff(c, k) / q
    up = expiry_payoff(c, k * 3) / q
    down = expiry_payoff(c, 0.0) / q
    hc, hp = open_leg(c, "HEDGE", "CE"), open_leg(c, "HEDGE", "PE")
    out = {"peak": peak, "up_tail": up, "down_tail": down, "upper_be": None, "lower_be": None,
           "worst": min(peak, up, down)}
    if up < 0:
        out["upper_be"] = k + max(peak, 0.0) if hc is None or peak < hc["strike"] - k else None
    if down < 0:
        out["lower_be"] = k - max(peak, 0.0) if hp is None or peak < k - hp["strike"] else None
    return out


def open_pnl(b: Broker, c: dict) -> tuple[float, dict]:
    total, prices = 0.0, {}
    for l in c["legs"]:
        if l["open"]:
            px = b.ltp(c["underlying"], l["symbol"])
            prices[l["symbol"]] = px
            total += leg_pnl(l, px, c["qty"])
    return total, prices


def add_leg(c: dict, role: str, side: str, row: dict, fill: float, why: str) -> dict:
    leg = {"role": role, "side": side, "symbol": row["symbol"], "strike": float(row["strike"]), "entry": fill,
           "opened": now_ist().isoformat(), "open": True, "why": why}
    c["legs"].append(leg)
    c["orders"] = c.get("orders", 0) + 1
    return leg


def close_leg(b: Broker, c: dict, leg: dict, why: str, price: float | None = None) -> None:
    """Close with an order, or (price given) book it at that price without an order (expiry settlement)."""
    if price is None:
        price = b.market_order(c["underlying"], leg["symbol"], "BUY" if leg["role"] == "SHORT" else "SELL", c["qty"])
        c["orders"] = c.get("orders", 0) + 1
    pnl = leg_pnl(leg, price, c["qty"])
    leg.update({"open": False, "exit": price, "closed": now_ist().isoformat(), "pnl": pnl, "close_reason": why})
    c["booked_pnl"] = c.get("booked_pnl", 0.0) + pnl


def finish(b: Broker, c: dict, why: str) -> None:
    c.update({"status": "CLOSED", "closed": now_ist().isoformat(), "exit_reason": why, "final_pnl": c.get("booked_pnl", 0.0)})
    if not b.dry:
        archive_campaign(c)
    b.alert(f"{c['underlying']} IRON FLY CLOSED ({why}): final P&L {c['final_pnl']:+,.0f}, "
            f"{len(c['adjustments'])} adjustment(s), {c.get('orders', 0)} orders")


def close_all(b: Broker, c: dict, why: str) -> None:
    for role in ("SHORT", "HEDGE"):                       # buy the sold legs back first, then sell the hedges
        for l in [x for x in c["legs"] if x["open"] and x["role"] == role]:
            close_leg(b, c, l, why)
            if not b.dry:
                save_campaign(c)
    finish(b, c, why)


def settle_at_expiry(b: Broker, c: dict) -> None:
    spot = b.spot(c["underlying"])
    for l in [x for x in c["legs"] if x["open"]]:
        close_leg(b, c, l, "expiry settlement", price=intrinsic(l["side"], l["strike"], spot))
    log(f"{c['underlying']}: expiry settlement at spot {spot:.2f}: {c['booked_pnl']:+,.0f}")
    finish(b, c, f"expired (settled at spot {spot:.2f})")


# --------------------------------------------------------------------------
# Entry
# --------------------------------------------------------------------------
def chain_rows(chain: dict, side: str) -> dict:
    """{strike: leg dict with symbol / ltp / bid / ask} for strikes that have a last price."""
    out = {}
    for row in chain["chain"]:
        leg = row.get(side.lower())
        if leg and float(leg.get("ltp") or 0) > 0:
            out[float(row["strike"])] = {"strike": float(row["strike"]), **leg}
    return out


def buy_px(row: dict) -> float:
    a = float(row.get("ask") or 0)
    return a if a > 0 else float(row["ltp"])


def sell_px(row: dict) -> float:
    v = float(row.get("bid") or 0)
    return v if v > 0 else float(row["ltp"])


def rr_text(peak: float, worst: float) -> str:
    """Reward:risk two ways: the most the structure can make against the most it can lose, and the profit
    target against the most it can lose."""
    risk = -worst
    if risk <= 0:
        return "Reward:risk: cannot lose at expiry"
    tgt = float(CONFIG["TARGET_PNL_PER_LOT"]) * int(CONFIG["LOTS"])
    out = f"Reward:risk {peak / risk:.2f} : 1 on the maximum profit"
    if tgt > 0:
        out += f"; 1 : {risk / tgt:.2f} on the {tgt:,.0f} target (risking {risk:,.0f} to make {tgt:,.0f})"
    return out


def target_expiry(b: Broker, und: str) -> tuple[date | None, str]:
    """(expiry to enter today, reason). None when today is not an entry day for this index."""
    today, exps = today_ist(), b.expiries(und)
    forced = b.dry and CONFIG["FORCE_ENTRY"] == "1"
    if INDEX_TABLE[und]["entry"] == "MONTH_END":
        if forced or b.is_last_trading_day_of_month(today):
            nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            cands = [d for d in exps if (d.year, d.month) == (nxt.year, nxt.month)]
            if not cands:
                return None, f"no {nxt:%b %Y} expiry listed yet"
            return max(cands), "last trading day of the month"
        if today.day <= int(CONFIG["BN_ENTRY_UNTIL_DAY"]):
            cands = [d for d in exps if (d.year, d.month) == (today.year, today.month) and d > today]
            if not cands:
                return None, f"no {today:%b %Y} expiry left"
            return max(cands), f"no open campaign and it is still the first {CONFIG['BN_ENTRY_UNTIL_DAY']} days of the month"
        return None, (f"not the last trading day of the month, and past the {CONFIG['BN_ENTRY_UNTIL_DAY']}th")
    floor = today + timedelta(days=int(CONFIG["MIN_DAYS_TO_EXPIRY"]))
    cands = [d for d in exps if d >= floor]
    if CONFIG["NIFTY_MONTHLY_ONLY"] == "1":
        cands = [d for d in cands if d == max(x for x in exps if (x.year, x.month) == (d.year, d.month))]
    if not cands:
        return None, f"no expiry at least {CONFIG['MIN_DAYS_TO_EXPIRY']} days away is listed"
    return cands[0], f"no open campaign; first expiry at least {CONFIG['MIN_DAYS_TO_EXPIRY']} days away"


def pick_legs(chain: dict, und: str, spot: float) -> dict:
    ce, pe = chain_rows(chain, "CE"), chain_rows(chain, "PE")
    win = spot * float(CONFIG["ATM_WINDOW_PCT"]) / 100.0
    both = [k for k in ce if k in pe and on_multiple(k) and abs(k - spot) <= win]
    if not both:
        raise RuntimeError("no strike near the money with both CE and PE quotes")
    k = min(both, key=lambda x: (abs(float(ce[x]["ltp"]) - float(pe[x]["ltp"])), abs(x - spot)))
    prem = float(ce[k]["ltp"]) + float(pe[k]["ltp"])
    fixed = float(CONFIG.get(f"WING_POINTS_{und}", 0) or 0)
    m = float(CONFIG.get(f"HEDGE_MULTIPLE_{und}", CONFIG["STRIKE_MULTIPLE"])) or 1.0
    w = fixed if fixed > 0 else max(m, round(prem * float(CONFIG["WING_FACTOR"]) / m) * m)

    def nearest(rows: dict, want: float, beyond) -> dict:
        ks = [x for x in rows if on_hedge_multiple(und, x) and beyond(x)]
        if not ks:
            raise RuntimeError(f"no hedge strike quoted near {want:.0f}")
        return rows[min(ks, key=lambda x: abs(x - want))]
    hc = nearest(ce, k + w, lambda x: x > k)
    hp = nearest(pe, k - w, lambda x: x < k)
    return {"strike": k, "ce": ce[k], "pe": pe[k], "hc": hc, "hp": hp, "premium": prem, "wing": w}


def try_entry(b: Broker, und: str, closed_today: set) -> dict | None:
    if und in closed_today or any((r.get("closed") or "")[:10] == str(today_ist()) for r in past_campaigns(und)):
        log_once(f"entry-{und}", f"{und}: a campaign was closed today; the next entry waits for the next trading day")
        return None
    expiry, why = target_expiry(b, und)
    if expiry is None:
        log_once(f"entry-{und}", f"{und}: no entry today ({why})")
        return None
    if any(r.get("expiry") == str(expiry) for r in past_campaigns(und)):
        log_once(f"entry-{und}", f"{und}: expiry {expiry} already had a campaign: not entered again")
        return None
    now = now_ist()
    if now < today_at(CONFIG["ENTRY_TIME"]) and not b.dry:
        log_once(f"entry-{und}", f"{und}: entry day ({why}); expiry {expiry:%a %d-%b-%Y}; waiting for {CONFIG['ENTRY_TIME']}")
        return None
    if now > today_at(CONFIG["ENTRY_LATEST"]) and not b.dry:
        log_once(f"entry-{und}", f"{und}: entry window closed at {CONFIG['ENTRY_LATEST']}")
        return None
    log(f"{und}: {why}; reading the option chain for {expiry} ...")
    t0 = time.time()
    chain = b.chain(und, expiry)
    spot = float(chain.get("underlying_ltp") or b.spot(und))
    log(f"{und}: option chain read in {time.time() - t0:.0f} s ({len(chain.get('chain', []))} strikes)")
    p = pick_legs(chain, und, spot)
    lot = int(p["ce"].get("lotsize") or 0)
    if lot <= 0:
        raise RuntimeError("lotsize missing in the option chain")
    qty = lot * int(CONFIG["LOTS"])
    log(f"{und}: {why}. Spot {spot:.2f}, expiry {expiry}, sold strike {p['strike']:.0f} "
        f"(CE {p['ce']['ltp']} / PE {p['pe']['ltp']}, together {p['premium']:.2f}), hedges "
        f"{p['hp']['strike']:.0f} PE @{p['hp']['ltp']} and {p['hc']['strike']:.0f} CE @{p['hc']['ltp']}, lot {lot}")
    c = {"status": "OPEN", "underlying": und, "entered": now.isoformat(), "expiry": str(expiry), "strike": p["strike"],
         "lot": lot, "qty": qty, "legs": [], "booked_pnl": 0.0, "adjustments": [], "orders": 0,
         "armed": {"CE": True, "PE": True}}
    for role, side, row, action in (("HEDGE", "CE", p["hc"], "BUY"), ("HEDGE", "PE", p["hp"], "BUY"),
                                    ("SHORT", "CE", p["ce"], "SELL"), ("SHORT", "PE", p["pe"], "SELL")):
        try:
            fill = b.market_order(und, row["symbol"], action, qty)
        except Exception as e:
            if c["legs"] and not b.dry:
                save_campaign(c)
            raise Incomplete(f"{und} entry stopped at {action} {row['symbol']} after {len(c['legs'])} of 4 legs: {e}")
        add_leg(c, role, side, row, fill, "ENTRY")
        if not b.dry:
            save_campaign(c)          # saved after every fill so a failure half-way is visible on restart
    pr = profile(c)
    c["entry_profile"] = {"peak": pr["peak"] * qty, "worst": pr["worst"] * qty, "spot": spot}
    msg = (f"ENTERED {und} iron fly (exp {expiry}): sold {p['strike']:.0f} CE+PE, hedges {p['hp']['strike']:.0f} PE / "
           f"{p['hc']['strike']:.0f} CE, qty {qty}. Max profit {pr['peak'] * qty:+,.0f} at {p['strike']:.0f}, worst case "
           f"{pr['worst'] * qty:+,.0f}, breakevens {pr['lower_be'] or 0:.0f} / {pr['upper_be'] or 0:.0f}, "
           f"target {float(CONFIG['TARGET_PNL_PER_LOT']) * int(CONFIG['LOTS']):+,.0f}. {rr_text(pr['peak'] * qty, pr['worst'] * qty)}")
    if not b.dry:
        save_campaign(c)
    if b.dry:
        log("dry run: " + msg + " (nothing placed, nothing saved)")
        return None
    b.alert(msg)
    return c


# --------------------------------------------------------------------------
# Adjustment: move the challenged side's hedge closer
# --------------------------------------------------------------------------
def plan_adjustment(c: dict, chain: dict, side: str) -> dict | None:
    """Pick the new hedge for the challenged side and (OTHER_SIDE_CUT < 1) for the other side, together.
    Returns None when nothing worthwhile exists. All figures are points per unit at expiry."""
    k = c["strike"]
    other = "PE" if side == "CE" else "CE"
    old, old_o = open_leg(c, "HEDGE", side), open_leg(c, "HEDGE", other)
    if old is None:
        return None
    rows, rows_o = chain_rows(chain, side), chain_rows(chain, other)
    if old["strike"] not in rows:
        raise RuntimeError(f"no quote for the current hedge {old['symbol']}")
    pr = profile(c)
    tail_now = pr["up_tail"] if side == "CE" else pr["down_tail"]
    other_now = pr["down_tail"] if side == "CE" else pr["up_tail"]

    def candidates(rws: dict, leg: dict | None) -> list[dict]:
        if leg is None or leg["strike"] not in rws:
            return []
        sell = sell_px(rws[leg["strike"]])
        lo, hi = sorted((k, leg["strike"]))
        return [{"row": r, "strike": h, "cost": buy_px(r) - sell, "old_sell": sell}
                for h, r in rws.items() if lo < h < hi and on_hedge_multiple(c["underlying"], h)]
    ch = candidates(rows, old)
    if not ch:
        return None
    for x in ch:
        x["tail"] = (pr["peak"] - x["cost"]) - abs(x["strike"] - k)        # challenged side if only it is moved
    green = [x for x in ch if x["tail"] >= 0]
    if not green:                                    # cannot be made green: the challenged side's best strike, alone
        if CONFIG["ADJ_PARTIAL"] != "1":
            return None
        pick = max(ch, key=lambda x: x["tail"])
        if pick["tail"] - tail_now < float(CONFIG["ADJ_MIN_IMPROVE_PTS"]):
            return None
        return {"side": pick, "other": None, "fully_green": False, "tail": pick["tail"], "tail_now": tail_now,
                "other_tail": other_now - pick["cost"], "other_now": other_now, "other_target": None,
                "peak": pr["peak"] - pick["cost"]}
    base = max(green, key=lambda x: abs(x["strike"] - k))                  # the challenged-side-only choice
    base_other = other_now - base["cost"]                                  # the other side after that move alone
    cut = float(CONFIG["OTHER_SIDE_CUT"])
    plan = {"side": base, "other": None, "fully_green": True, "tail": base["tail"], "tail_now": tail_now,
            "other_tail": base_other, "other_now": other_now, "other_target": None, "peak": pr["peak"] - base["cost"]}
    if cut >= 1.0 or base_other >= 0 or old_o is None:
        return plan
    target = base_other * cut
    plan["other_target"] = target
    best, best_effort = None, None
    for x in green:
        for y in candidates(rows_o, old_o):
            peak = pr["peak"] - x["cost"] - y["cost"]
            t_side, t_other = peak - abs(x["strike"] - k), peak - abs(y["strike"] - k)
            if t_side < 0:
                continue
            cand = {"side": x, "other": y, "fully_green": True, "tail": t_side, "tail_now": tail_now,
                    "other_tail": t_other, "other_now": other_now, "other_target": target, "peak": peak,
                    "base_other": base_other}
            if t_other >= target and (best is None or peak > best["peak"]):
                best = cand                                                # meets both: keep the most profit
            if best_effort is None or t_other > best_effort["other_tail"]:
                best_effort = cand                                         # otherwise: the best the other side can get
    if best:
        return best
    if best_effort and best_effort["other_tail"] > base_other:
        return best_effort
    return plan


def swap_hedge(b: Broker, c: dict, side: str, pick: dict, why: str) -> tuple[float, float, float]:
    """Buy the new hedge first, then sell the old one. Returns (old strike, buy fill, sell fill)."""
    und, old = c["underlying"], open_leg(c, "HEDGE", side)
    log(f"{und}: {side} hedge {old['strike']:.0f} -> {pick['strike']:.0f} "
        f"(buy ~{buy_px(pick['row'])}, sell old ~{pick['old_sell']}, debit ~{pick['cost']:.2f} pts)")
    fill = b.market_order(und, pick["row"]["symbol"], "BUY", c["qty"])
    add_leg(c, "HEDGE", side, pick["row"], fill, why)
    save_campaign(c)
    try:
        close_leg(b, c, old, f"{why}: replaced by {pick['strike']:.0f}")
    except Exception as e:
        save_campaign(c)
        raise Incomplete(f"{und} {side} adjustment: new hedge {pick['row']['symbol']} was bought but the old hedge "
                         f"{old['symbol']} was not sold ({e}). Both are held.")
    save_campaign(c)
    return old["strike"], fill, old["exit"]


def adjust(b: Broker, c: dict, side: str, spot: float) -> bool:
    und, q = c["underlying"], c["qty"]
    other = "PE" if side == "CE" else "CE"
    plan = plan_adjustment(c, b.chain(und, date.fromisoformat(c["expiry"])), side)
    c["armed"][side] = False                                # one attempt per breach, whatever the outcome
    if plan is None:
        b.alert(f"{und}: spot {spot:.0f} is beyond the {'upper' if side == 'CE' else 'lower'} breakeven but no hedge "
                f"strike improves the {side} side enough right now; nothing changed")
        save_campaign(c)
        return False
    before = profile(c)
    why = f"ADJ {side}: spot {spot:.0f} beyond breakeven"
    frm, bought, sold = swap_hedge(b, c, side, plan["side"], why)
    moved_other = None
    if plan["other"]:
        o_from, o_bought, o_sold = swap_hedge(b, c, other, plan["other"], why + f" ({other} side cut)")
        moved_other = {"from": o_from, "to": plan["other"]["strike"], "bought": o_bought, "sold": o_sold}
    after = profile(c)
    tail = after["up_tail"] if side == "CE" else after["down_tail"]
    oth = after["down_tail"] if side == "CE" else after["up_tail"]
    oth_before = before["down_tail"] if side == "CE" else before["up_tail"]
    c["adjustments"].append({"time": now_ist().isoformat(), "side": side, "spot": spot, "from": frm,
                             "to": plan["side"]["strike"], "bought": bought, "sold": sold, "other": moved_other,
                             "tail_after_pts": tail, "other_tail_after_pts": oth, "peak_after_pts": after["peak"]})
    save_campaign(c)
    o_txt = (f"; {other} hedge {moved_other['from']:.0f} -> {moved_other['to']:.0f}" if moved_other else f"; {other} hedge not moved")
    b.alert(f"{und} ADJUSTED at spot {spot:.0f}: {side} hedge {frm:.0f} -> {plan['side']['strike']:.0f}{o_txt}. "
            f"{side} side at expiry now {tail * q:+,.0f} ({'fully green' if tail >= 0 else 'still negative, best available'}); "
            f"{other} side {oth * q:+,.0f} (was {oth_before * q:+,.0f}"
            + (f", would have been {plan['base_other'] * q:+,.0f} with only the {side} hedge moved" if moved_other else "")
            + f"); max profit {after['peak'] * q:+,.0f} (was {before['peak'] * q:+,.0f})")
    return True


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------
_PAGE: dict = {}


def years_to_expiry(c: dict) -> float:
    exp = datetime.strptime(c["expiry"], "%Y-%m-%d").replace(hour=15, minute=30, tzinfo=IST)
    return max((exp - now_ist()).total_seconds(), 60.0) / (365.0 * 86400.0)


def probability_of_profit(c: dict, spot: float, iv_pct: float | None) -> float | None:
    """P(campaign P&L at expiry > 0) if the index settles lognormally around the spot with sigma = IV."""
    if not iv_pct or iv_pct <= 0:
        return None
    sig = iv_pct / 100.0 * math.sqrt(years_to_expiry(c))
    mu = math.log(spot) - 0.5 * sig * sig
    n, lo, hi = 801, spot * 0.7, spot * 1.3
    tot = win = 0.0
    for i in range(n):
        x = lo + (hi - lo) * i / (n - 1)
        pdf = math.exp(-((math.log(x) - mu) ** 2) / (2 * sig * sig)) / (x * sig * math.sqrt(2 * math.pi))
        tot += pdf
        if expiry_payoff(c, x) > 0:
            win += pdf
    return win / tot * 100.0 if tot > 0 else None


def _num(v, fmt: str) -> str:
    try:
        return format(float(v), fmt)
    except (TypeError, ValueError):
        return "-"


def chain_table(c: dict, rows: list, spot: float) -> str:
    """Option chain around the money plus the campaign's own strikes: OI, delta and last price on both sides."""
    if not rows:
        return ""
    atm_i = min(range(len(rows)), key=lambda i: abs(float(rows[i]["strike"]) - spot))
    mine = {(l["strike"], l["side"]): l["role"] for l in c["legs"] if l["open"]}
    keep = {k for k, _ in mine}
    n = int(CONFIG["CHAIN_TABLE_STRIKES"])
    show = [r for i, r in enumerate(rows) if abs(i - atm_i) <= n or float(r["strike"]) in keep]
    mx = max([float((r.get(k) or {}).get("oi") or 0) for r in show for k in ("ce", "pe")] + [1.0])

    def oi(v, col, align):
        v = float(v or 0)
        bar = f'<span style="display:inline-block;height:9px;width:{60 * v / mx:.0f}px;background:{col};opacity:.6"></span>'
        txt = f"{v / 1e5:.2f}L"
        return f'<td style="text-align:{align};white-space:nowrap">' + (f"{txt} {bar}" if align == "right" else f"{bar} {txt}") + "</td>"

    def tag(k, side):
        role = mine.get((k, side))
        return "" if not role else (' <b style="color:#c62828">SOLD</b>' if role == "SHORT" else ' <b style="color:#2e7d32">HEDGE</b>')
    body = []
    for i, r in enumerate(rows):
        if r not in show:
            continue
        k, ce, pe = float(r["strike"]), r.get("ce") or {}, r.get("pe") or {}
        st = ' style="background:#fff8e1;font-weight:700"' if i == atm_i else ""
        body.append(f"<tr{st}>" + oi(ce.get("oi"), "#d9534f", "right") + f"<td>{_num(ce.get('delta'), '.2f')}</td>"
                    f"<td>{_num(ce.get('ltp'), '.2f')}{tag(k, 'CE')}</td><td style='text-align:center'><b>{k:.0f}</b></td>"
                    f"<td>{_num(pe.get('ltp'), '.2f')}{tag(k, 'PE')}</td><td>{_num(pe.get('delta'), '.2f')}</td>"
                    + oi(pe.get("oi"), "#5cb85c", "left") + "</tr>")
    return ("<table><tr><th>CE OI</th><th>CE delta</th><th>CE LTP</th><th>Strike</th><th>PE LTP</th><th>PE delta</th>"
            "<th>PE OI</th></tr>" + "".join(body) + "</table>")


def oi_chart(c: dict, rows: list, spot: float) -> str:
    """Open-interest bars per strike (CE red, PE green) with the largest of each marked: resistance / support."""
    data = [(float(r["strike"]), float((r.get("ce") or {}).get("oi") or 0), float((r.get("pe") or {}).get("oi") or 0)) for r in rows]
    data = [d for d in data if on_multiple(d[0])]
    if not data or max(max(d[1], d[2]) for d in data) <= 0:
        return ""
    while len(data) > 44:
        data = data[1:-1]                                    # keep the strikes nearest the money
    mx = max(max(d[1], d[2]) for d in data)
    above = [(ce, k) for k, ce, _ in data if k >= spot]; below = [(pe, k) for k, _, pe in data if k <= spot]
    res = max(above)[1] if above else None; sup = max(below)[1] if below else None
    tce, tpe = sum(d[1] for d in data), sum(d[2] for d in data)
    W, H, ML, MR, MT, MB = 900, 250, 60, 20, 22, 44
    gw = (W - ML - MR) / len(data); bw = gw * 0.38
    Y = lambda v: MT + (1 - v / mx) * (H - MT - MB)
    mine = {(l["strike"], l["side"]): l["role"] for l in c["legs"] if l["open"]}
    g = []
    for i in range(5):
        v = mx * i / 4
        g.append(f'<line x1="{ML}" y1="{Y(v):.1f}" x2="{W-MR}" y2="{Y(v):.1f}" stroke="#eee"/><text x="{ML-6}" y="{Y(v)+4:.1f}" font-size="11" text-anchor="end">{v/1e5:.1f}L</text>')
    for i, (k, ce, pe) in enumerate(data):
        x0 = ML + i * gw + gw / 2
        g.append(f'<rect x="{x0-bw:.1f}" y="{Y(ce):.1f}" width="{bw:.1f}" height="{Y(0)-Y(ce):.1f}" fill="#d9534f" opacity="{1 if k == res else .5}"/>'
                 f'<rect x="{x0:.1f}" y="{Y(pe):.1f}" width="{bw:.1f}" height="{Y(0)-Y(pe):.1f}" fill="#5cb85c" opacity="{1 if k == sup else .5}"/>')
        if i % max(1, len(data) // 14) == 0 or k in (sup, res):
            g.append(f'<text x="{x0:.1f}" y="{H-MB+13}" font-size="10" text-anchor="middle" fill="{"#000" if k in (sup, res) else "#666"}">{k:.0f}</text>')
        for side in ("CE", "PE"):
            if (k, side) in mine:
                g.append(f'<text x="{x0:.1f}" y="{MT-6 + (0 if side == "CE" else 10)}" font-size="9" text-anchor="middle" fill="{"#c62828" if mine[(k, side)] == "SHORT" else "#2e7d32"}">{"S" if mine[(k, side)] == "SHORT" else "H"}{side}</text>')
    if data[-1][0] > data[0][0]:
        xs = ML + (spot - data[0][0]) / (data[-1][0] - data[0][0]) * (W - ML - MR - gw) + gw / 2
        g.append(f'<line x1="{xs:.1f}" y1="{MT}" x2="{xs:.1f}" y2="{H-MB}" stroke="#1565c0" stroke-width="1.5"/>')
    g.append(f'<text x="{ML}" y="{H-8}" font-size="12" fill="#2e7d32" font-weight="700">Support (most PE OI) {sup or 0:.0f}</text>'
             f'<text x="{W/2}" y="{H-8}" font-size="12" text-anchor="middle">PCR {tpe / tce if tce else 0:.2f}</text>'
             f'<text x="{W-MR}" y="{H-8}" font-size="12" fill="#c62828" font-weight="700" text-anchor="end">Resistance (most CE OI) {res or 0:.0f}</text>')
    return f'<svg width="{W}" height="{H}" style="background:#fff;border:1px solid #ddd">{"".join(g)}</svg>'


def analytics(b: Broker, c: dict, spot: float) -> dict:
    """Greeks, IV, probability of profit, option chain, OI bars and margin: one chain call, cached."""
    und = c["underlying"]
    key = tuple(l["symbol"] for l in c["legs"] if l["open"])
    hit = _PAGE.get(und)
    if hit and hit["key"] == key and time.time() - hit["t"] < float(CONFIG["ANALYTICS_SECONDS"]):
        return hit
    out = {"key": key, "t": time.time(), "per": {}, "net": None, "iv": None, "pop": None, "chain": "", "oi": "",
           "margin": None, "read": now_ist()}
    try:
        expiry = date.fromisoformat(c["expiry"])
        step = float(INDEX_TABLE[und].get("step") or 100.0)
        reach = max([abs(l["strike"] - spot) for l in c["legs"] if l["open"]] or [0.0])
        need = min(int(CONFIG["CHAIN_STRIKE_COUNT"]), max(int(CONFIG["CHAIN_TABLE_STRIKES"]) + 2, int(math.ceil(reach / step)) + 3))
        try:
            ch = b.chain(und, expiry, greeks=True, count=need)      # only as far out as the campaign's own strikes
        except Exception as e:
            log_once(f"greeks-{und}", f"{und}: option chain with Greeks failed ({str(e)[:90]}); showing the chain without them")
            ch = b.chain(und, expiry, count=need)
        rows = sorted(ch["chain"], key=lambda r: float(r["strike"]))
        by = {leg["symbol"]: leg for r in rows for leg in (r.get("ce"), r.get("pe")) if leg and leg.get("symbol")}
        net, any_g = {"delta": 0.0, "gamma": 0.0, "theta": 0.0, "vega": 0.0}, False
        for l in c["legs"]:
            if not l["open"]:
                continue
            g = by.get(l["symbol"], {})
            out["per"][l["symbol"]] = g
            for kk in net:
                if g.get(kk) not in (None, ""):
                    net[kk] += (-1.0 if l["role"] == "SHORT" else 1.0) * float(g[kk]) * c["qty"]
                    any_g = True
        out["net"] = net if any_g else None
        ivs = [float(out["per"][l["symbol"]]["implied_volatility"]) for l in c["legs"] if l["open"] and l["role"] == "SHORT"
               and out["per"].get(l["symbol"], {}).get("implied_volatility") not in (None, "", 0)]
        out["iv"] = sum(ivs) / len(ivs) if ivs else None
        out["pop"] = probability_of_profit(c, spot, out["iv"])
        out["chain"], out["oi"] = chain_table(c, rows, spot), oi_chart(c, rows, spot)
    except Exception as e:
        log_once(f"analytics-{und}", f"{und}: page analytics skipped: {str(e)[:120]}")
    try:
        out["margin"] = b.margin_required(c)
    except Exception as e:
        log_once(f"margin-{und}", f"{und}: margin skipped: {str(e)[:100]}")
    _PAGE[und] = out
    return out


def campaign_html(b: Broker, c: dict, spot: float, total: float, prices: dict) -> str:
    q, k, pr = c["qty"], c["strike"], profile(c)
    ks = sorted({l["strike"] for l in c["legs"] if l["open"]} | {k})
    span = max(ks[-1] - ks[0], k * 0.02)
    lo, hi = min(ks[0], spot) - span * 0.35, max(ks[-1], spot) + span * 0.35
    xs = [lo + (hi - lo) * i / 240 for i in range(241)]
    ys = [expiry_payoff(c, x) for x in xs]
    ymin, ymax = min(ys + [0]), max(ys + [0])
    pad = (ymax - ymin) * 0.12 or 1000
    ymin, ymax = ymin - pad, ymax + pad
    W, H, ML, MR, MT, MB = 900, 330, 78, 20, 18, 34
    X = lambda v: ML + (v - lo) / (hi - lo) * (W - ML - MR)
    Y = lambda v: MT + (ymax - v) / (ymax - ymin) * (H - MT - MB)
    g = [f'<rect x="{ML}" y="{MT}" width="{W-ML-MR}" height="{Y(0)-MT:.1f}" fill="#e8f5e9" opacity=".5"/>',
         f'<rect x="{ML}" y="{Y(0):.1f}" width="{W-ML-MR}" height="{H-MB-Y(0):.1f}" fill="#fdecea" opacity=".5"/>',
         f'<line x1="{ML}" y1="{Y(0):.1f}" x2="{W-MR}" y2="{Y(0):.1f}" stroke="#888"/>']
    for i in range(5):
        v = ymin + (ymax - ymin) * i / 4
        g.append(f'<text x="{ML-6}" y="{Y(v)+4:.1f}" font-size="11" text-anchor="end">{v:,.0f}</text>')
    for l in c["legs"]:
        if l["open"]:
            col = "#c62828" if l["role"] == "SHORT" else "#2e7d32"
            g.append(f'<line x1="{X(l["strike"]):.1f}" y1="{MT}" x2="{X(l["strike"]):.1f}" y2="{H-MB}" stroke="{col}" stroke-dasharray="4 3"/>'
                     f'<text x="{X(l["strike"]):.1f}" y="{H-MB+14 + (12 if l["role"] == "SHORT" and l["side"] == "PE" else 0)}" font-size="10" text-anchor="middle" fill="{col}">{l["strike"]:.0f} {"sold" if l["role"] == "SHORT" else "hedge"} {l["side"]}</text>')
    for be in (pr["lower_be"], pr["upper_be"]):
        if be:
            g.append(f'<circle cx="{X(be):.1f}" cy="{Y(0):.1f}" r="4" fill="#ef6c00"/><text x="{X(be):.1f}" y="{Y(0)-8:.1f}" font-size="11" text-anchor="middle" fill="#ef6c00">BE {be:.0f}</text>')
    g.append('<path d="' + " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(zip(xs, ys))) + '" fill="none" stroke="#111" stroke-width="2"/>')
    g.append(f'<line x1="{X(spot):.1f}" y1="{MT}" x2="{X(spot):.1f}" y2="{H-MB}" stroke="#1565c0" stroke-width="1.5"/>'
             f'<text x="{X(spot)+4:.1f}" y="{MT+12}" font-size="11" fill="#1565c0">spot {spot:.0f}</text>')
    an = analytics(b, c, spot)
    gk = lambda l, name, fmt: _num(an["per"].get(l["symbol"], {}).get(name), fmt)
    legs = "".join(f"<tr><td>{'Sold' if l['role'] == 'SHORT' else 'Hedge'}</td><td>{l['side']}</td><td>{l['symbol']}</td>"
                   f"<td>{l['strike']:.0f}</td><td>{l['entry']:.2f}</td><td>{prices.get(l['symbol'], 0):.2f}</td>"
                   f"<td>{leg_pnl(l, prices.get(l['symbol'], l['entry']), q):+,.0f}</td><td>{gk(l, 'implied_volatility', '.1f')}</td>"
                   f"<td>{gk(l, 'delta', '.3f')}</td><td>{gk(l, 'gamma', '.5f')}</td><td>{gk(l, 'theta', '.2f')}</td>"
                   f"<td>{gk(l, 'vega', '.2f')}</td></tr>" for l in c["legs"] if l["open"])
    closed = "".join(f"<tr><td>{'Sold' if l['role'] == 'SHORT' else 'Hedge'}</td><td>{l['side']}</td><td>{l['symbol']}</td>"
                     f"<td>{l['entry']:.2f}</td><td>{l['exit']:.2f}</td><td>{l['pnl']:+,.0f}</td><td>{l.get('close_reason', '')}</td></tr>"
                     for l in c["legs"] if not l["open"])
    adj = "".join(f"<li>{a['time'][:16].replace('T', ' ')}: {a['side']} hedge {a['from']:.0f} &rarr; {a['to']:.0f} at spot {a['spot']:.0f}"
                  + (f", other hedge {a['other']['from']:.0f} &rarr; {a['other']['to']:.0f}" if a.get("other") else "")
                  + f"; that side at expiry {a['tail_after_pts'] * q:+,.0f}, other side {a['other_tail_after_pts'] * q:+,.0f}</li>" for a in c["adjustments"])
    margin, net, ep = an["margin"], an["net"], c.get("entry_profile") or {}
    net_txt = (f"delta {net['delta']:+.1f} &middot; gamma {net['gamma']:+.4f} &middot; theta {net['theta']:+,.0f}/day &middot; vega {net['vega']:+,.0f}"
               if net else "not available")
    pop_txt = f"{an['pop']:.0f}%" if an["pop"] is not None else "n/a"
    iv_txt = f"{an['iv']:.1f}%" if an["iv"] else "n/a"
    tgt = effective_target(c, pr)
    side_txt = lambda v: f"{v * q:+,.0f}" + (" (cannot lose)" if v >= 0 else "")
    return f"""<h2>{c['underlying']} iron fly &middot; expiry {c['expiry']} &middot; sold strike {k:.0f}</h2>
<p style="font-size:15px"><b>P&amp;L {total:+,.0f}</b> (booked {c.get('booked_pnl', 0):+,.0f}) &middot; target {tgt:+,.0f} &middot; spot {spot:.2f}
&middot; breakevens {('%.0f' % pr['lower_be']) if pr['lower_be'] else 'none'} / {('%.0f' % pr['upper_be']) if pr['upper_be'] else 'none'}</p>
<p style="font-size:13px">At expiry: max profit {pr['peak'] * q:+,.0f} at {k:.0f} &middot; below the put hedge {side_txt(pr['down_tail'])}
&middot; above the call hedge {side_txt(pr['up_tail'])} &middot; worst case {pr['worst'] * q:+,.0f}
&middot; margin {('&#8377;%s' % format(margin, ',.0f')) if margin else 'n/a'} &middot; entered {c['entered'][:16].replace('T', ' ')}</p>
<p style="font-size:13px"><b>Probability of profit at expiry {pop_txt}</b> (from IV {iv_txt}) &middot; now: {rr_text(pr['peak'] * q, pr['worst'] * q)}
{('&middot; at entry: ' + rr_text(ep['peak'], ep['worst'])) if ep else ''}</p>
<svg width="{W}" height="{H+16}" style="background:#fff;border:1px solid #ddd">{''.join(g)}</svg>
<h3>Open legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Strike</th><th>Entry</th><th>LTP</th><th>P&amp;L</th><th>IV %</th><th>Delta</th><th>Gamma</th><th>Theta</th><th>Vega</th></tr>{legs}</table>
<p style="font-size:13px"><b>Net position Greeks (x quantity):</b> {net_txt}</p>
<h3>Option chain</h3><p style="font-size:12px;color:#666">Read at {an['read']:%H:%M:%S}, refreshed every {int(CONFIG['ANALYTICS_SECONDS']) // 60} min. Highlighted row = at the money.</p>{an['chain'] or '<p style="color:#888">option chain unavailable</p>'}
<h3>Open interest by strike</h3>{an['oi'] or '<p style="color:#888">open interest unavailable</p>'}
<h3>Adjustments</h3><ul>{adj or '<li>none</li>'}</ul>
{('<h3>Closed legs</h3><table><tr><th>Role</th><th>Side</th><th>Symbol</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>Why</th></tr>' + closed + '</table>') if closed else ''}"""


def write_page(sections: dict) -> None:
    try:
        body = "".join(sections.get(u) or f"<h2>{u}</h2><p style='color:#888'>no open campaign</p>"
                       for u in [x.strip().upper() for x in CONFIG["INDEXES"].split(",") if x.strip()])
        html = f"""<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="refresh" content="{CONFIG['PAGE_REFRESH_SECONDS']}">
<title>{STRATEGY_TAG}</title><style>body{{font-family:-apple-system,Segoe UI,Arial,sans-serif;margin:18px;color:#222}}
table{{border-collapse:collapse;font-size:13px}}td,th{{border:1px solid #ddd;padding:4px 9px;text-align:right}}th{{background:#f5f5f5}}
h2{{margin-top:26px}}</style></head><body><h1>{STRATEGY_TAG}</h1>
<p style="color:#666;font-size:12px">Updated {now_ist():%d-%b %H:%M:%S} IST. Curve = P&amp;L if the index settles at that level at expiry.
Profit exit at {float(CONFIG['TARGET_PNL_PER_LOT']):,.0f} per lot (after an adjustment: the lower of that and {float(CONFIG['TARGET_AFTER_ADJ_PCT']):.0f}% of the new maximum profit).
When the spot stays beyond a breakeven for {int(CONFIG['BREACH_CONFIRM_SECONDS']) // 60} minutes the hedge on that side is moved closer; a second breach closes the campaign.</p>{body}</body></html>"""
        p = state_dir() / "ironfly.html"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(html)
        tmp.replace(p)
    except Exception as e:
        log_once("page", f"page failed: {e}")


# --------------------------------------------------------------------------
# Management
# --------------------------------------------------------------------------
_HITS: dict = {}       # consecutive profit-target checks per index
_LASTLOG: dict = {}    # last status-line time per index
_BREACH: dict = {}     # (index, side) -> time the spot was first seen beyond that breakeven


def reconcile(b: Broker, c: dict) -> bool:
    good = True
    for l in c["legs"]:
        if not l["open"]:
            continue
        want = -c["qty"] if l["role"] == "SHORT" else c["qty"]
        got = b.position_qty(c["underlying"], l["symbol"])
        if got is None:
            log(f"{c['underlying']}: position book unavailable; reconcile skipped")
            return True
        if got != want:
            good = False
            log(f"{c['underlying']}: reconcile MISMATCH {l['symbol']}: broker {got}, expected {want}")
    log(f"{c['underlying']}: reconcile " + ("OK" if good else "MISMATCH"))
    return good


def manage_once(b: Broker, c: dict) -> str | None:
    """One check of an open campaign. Returns its page section, or None once it has closed."""
    und, q = c["underlying"], c["qty"]
    expiry = date.fromisoformat(c["expiry"])
    if today_ist() == expiry and now_ist() >= today_at(CONFIG["EXPIRY_SETTLE_TIME"]):
        settle_at_expiry(b, c)
        return None
    opnl, prices = open_pnl(b, c)
    spot = b.spot(und)
    total = c.get("booked_pnl", 0.0) + opnl
    pr = profile(c)
    if time.time() - _LASTLOG.get(und, 0) >= 900:            # one status line per index every 15 minutes
        _LASTLOG[und] = time.time()
        log(f"{und}: P&L {total:+,.0f} spot {spot:.2f} breakevens {pr['lower_be'] or 0:.0f}/{pr['upper_be'] or 0:.0f} "
            f"adj={len(c['adjustments'])}")
    # 1. profit exit
    target = effective_target(c, pr)
    if target > 0 and total >= target:
        _HITS[und] = _HITS.get(und, 0) + 1
        if _HITS[und] >= max(1, int(CONFIG["CONFIRM_CHECKS"])):
            close_all(b, c, f"target hit P&L {total:+,.0f}")
            return None
    else:
        _HITS[und] = 0
    # 2./3. breakeven breach on either side -> move that side's hedge closer
    for side, be, beyond in (("CE", pr["upper_be"], lambda: spot > pr["upper_be"]),
                             ("PE", pr["lower_be"], lambda: spot < pr["lower_be"])):
        keyb = (und, side)
        if be is None or not beyond():
            _BREACH.pop(keyb, None)
            if not c["armed"].get(side, True):
                c["armed"][side] = True                      # back inside: a later breach may be adjusted again
                save_campaign(c)
            continue
        if not c["armed"].get(side, True):
            continue
        fresh = keyb not in _BREACH
        first = _BREACH.setdefault(keyb, time.time())
        second = bool(c["adjustments"]) and CONFIG["SECOND_BREACH"] == "EXIT"
        wait = float(CONFIG["BREACH_CONFIRM_SECONDS"])
        if time.time() - first < wait:
            if fresh:
                log(f"{und}: spot {spot:.0f} is beyond the {'upper' if side == 'CE' else 'lower'} "
                         f"breakeven {be:.0f}; {'closing the campaign' if second else 'adjusting'} if it stays there for {wait / 60:.0f} minutes")
            continue
        _BREACH.pop(keyb, None)
        if second:
            close_all(b, c, f"second breach: spot {spot:.0f} beyond the {'upper' if side == 'CE' else 'lower'} breakeven {be:.0f} "
                            f"after an adjustment, P&L {total:+,.0f}")
            return None
        try:
            adjust(b, c, side, spot)
        except Incomplete:
            raise
        except Exception as e:
            b.alert(f"{und}: {side} adjustment failed: {e}. Check broker positions; monitoring continues.")
            save_campaign(c)
        opnl, prices = open_pnl(b, c)
        total = c.get("booked_pnl", 0.0) + opnl
        break
    return campaign_html(b, c, spot, total, prices)


def main() -> int:
    log(f"starting {STRATEGY_TAG} | " + ", ".join(f"{k}={v}" for k, v in CONFIG.items() if k != "STATE_DIR"))
    b = Broker()
    indexes = [x.strip().upper() for x in CONFIG["INDEXES"].split(",") if x.strip()]
    for u in indexes:
        if u not in INDEX_TABLE:
            raise SystemExit(f"unknown index {u}; known: {list(INDEX_TABLE)}")
    camps, frozen, closed_today = {}, set(), set()
    for u in indexes:
        c = load_campaign(u)
        if c and c["status"] == "OPEN":
            if date.fromisoformat(c["expiry"]) < today_ist():
                for l in [x for x in c["legs"] if x["open"]]:
                    l.update({"open": False, "exit": l["entry"], "closed": now_ist().isoformat(), "pnl": 0.0,
                              "close_reason": "expired while the script was not running - P&L unknown, check broker"})
                finish(b, c, "expired while not running (P&L from the broker statement)")
                continue
            c.setdefault("armed", {"CE": True, "PE": True})
            log(f"{u}: resuming iron fly from {c['entered'][:16]} (expiry {c['expiry']}, {len(c['adjustments'])} adjustment(s))")
            if len([l for l in c["legs"] if l["open"]]) != 4:
                b.alert(f"{u}: the saved campaign has {len([l for l in c['legs'] if l['open']])} open legs, not 4 "
                        f"(an entry or adjustment did not complete). Not acting on it; check the broker positions.")
                frozen.add(u)
            elif not b.dry and not reconcile(b, c):
                if CONFIG["RECONCILE"] == "FREEZE":
                    b.alert(f"{u}: position mismatch on resume; not acting on this campaign. Fix the positions or delete its state file.")
                    frozen.add(u)
                else:
                    log(f"{u}: the broker's position book differs from this campaign's records (expected when another "
                        f"strategy holds the same options); carrying on from this campaign's own records")
            camps[u] = c
    if not b.dry and not b.is_trading_day(today_ist()):
        log("not a trading day; nothing to do")
        return 0
    poll = int(CONFIG["POLL_SECONDS"])
    alerted: set = set()
    while True:
        now = now_ist()
        if not b.dry:
            if now > today_at(CONFIG["MARKET_CLOSE"]):
                log("market closed; open campaigns stay open overnight: " + (", ".join(camps) or "none"))
                return 0
            if now < today_at(CONFIG["MARKET_OPEN"]):
                time.sleep(min(30, poll))
                continue
        sections = {}
        for u in indexes:
            try:
                if u in frozen:
                    continue
                if u in camps:
                    sec = manage_once(b, camps[u])
                    if sec is None:
                        camps.pop(u, None)
                        closed_today.add(u)
                    else:
                        sections[u] = sec
                else:
                    c = try_entry(b, u, closed_today)
                    if c:
                        camps[u] = c
            except Incomplete as e:
                frozen.add(u)
                b.alert(f"{e} This campaign is FROZEN: the strategy will not touch it. Check the broker positions.")
            except Exception as e:
                msg = str(e)[:300]
                log_once(f"err-{u}", f"{u}: cycle error, retrying: {msg}")
                if "order" in msg.lower() and (u, msg) not in alerted:      # an order problem is worth a message
                    alerted.add((u, msg))
                    b.alert(f"{u}: {msg}")
        write_page(sections)
        if b.dry:
            log("dry run: one pass done")
            return 0
        time.sleep(poll)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        log("interrupted; positions (if any) remain open at the broker; state files kept")
        sys.exit(130)
