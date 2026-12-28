"""
Monthly IRON FLY, TIGHT hedges, with a credit adjustment (v1.0)  -  OpenAlgo hosted strategy
==============================================================================================
A second iron-fly strategy that runs beside IRON_FLY_MONTHLY for comparison. Same indexes and entry days;
different hedge distance and a different adjustment. One campaign per index: BANKNIFTY and NIFTY (NFO, NRML).

Entry day (unchanged)
  BANKNIFTY : the LAST trading day of the month for NEXT month's expiry; and, with no open campaign, any trading
              day up to the BN_ENTRY_UNTIL_DAY (7th) for THAT month's expiry.
  NIFTY     : any trading day with no open NIFTY campaign, first expiry at least MIN_DAYS_TO_EXPIRY (28) days away.
  Not on a day a campaign was closed; an expiry that already had a campaign is not entered again.
Entry (between ENTRY_TIME and ENTRY_LATEST)
  - sold strike : the strike (multiple of STRIKE_MULTIPLE) near the money where the CE and PE premiums are closest.
  - hedges      : W = the HIGHER of the two sold premiums, rounded to the nearest WING_ROUND (100) points. Buy the
                  CE at strike + W and the PE at strike - W. (CE 340 / PE 360 -> 400 points.) This is about half the
                  distance IRON_FLY_MONTHLY uses, so the worst case is much smaller and the breakevens are closer.
  - hedges are bought first, then the two options are sold.

Management every POLL_SECONDS on campaign P&L = booked (closed legs) + open legs at last price:
  1. PROFIT EXIT : P&L >= TARGET_PNL_PER_LOT (7500) x lots on CONFIRM_CHECKS consecutive checks -> close all,
                   before or after adjustments.
  2. EXTRA SALE  : when the spot stays beyond a breakeven of the fly for BREACH_CONFIRM_SECONDS (60 min) and no
                   extra leg is open, SELL one more lot on the OPPOSITE side (upper breakeven -> a PE, lower -> a CE):
                   the out-of-the-money strike with the highest premium that is <= CAP, where
                   CAP = (worst case at entry, per lot) / ADJ_LOSS_DIVISOR (2) / lot size.
                   It is never the hedge strike and never beyond the sold strike. With a small cap it is a far
                   strike, usually beyond the hedge. It has NO hedge of its own: while it is open that side's loss
                   is not capped below (PE) / above (CE) its strike.
  3. ROLL        : when the extra leg's price falls to EXTRA_HALF_RATIO (0.5) x its sale price, buy it back and sell
                   the highest-premium strike <= CAP that is closer to the sold strike. Repeats until the strike
                   sold IS the sold strike; that one is held and not rolled again.
  4. RETURN      : when the spot comes back EXTRA_CLOSE_RETURN (0.75) of the way from the breached breakeven to the
                   sold strike, the extra leg is bought back and the position is the original iron fly again. A
                   later breach may sell an extra leg again.
  5. EXPIRY      : at EXPIRY_SETTLE_TIME on expiry day the open legs are settled at intrinsic value from the spot.
  There is NO stop-loss.

Page : STATE_DIR/ironfly.html. State: STATE_DIR/<INDEX>.json (archived on close; campaigns.csv).
The broker's position book is shared with IRON_FLY_MONTHLY, which opens the same options, so a position mismatch
on restart is only logged (RECONCILE=WARN): each strategy works from its own records.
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
    "HEDGE_MULTIPLE_BANKNIFTY": 100.0,   # hedge and extra-leg strikes are multiples of this
    "HEDGE_MULTIPLE_NIFTY": 100.0,
    "ATM_WINDOW_PCT": 2.0,          # the sold strike is searched within this % of the spot
    "WING_ROUND": 100.0,            # hedge distance = higher sold premium, rounded to the nearest multiple of this
    "WING_POINTS_BANKNIFTY": 0.0,   # > 0 = fixed hedge distance in points instead
    "WING_POINTS_NIFTY": 0.0,
    "ENTRY_TIME": "10:15",
    "ENTRY_LATEST": "15:00",
    "TARGET_PNL_PER_LOT": 7500.0,
    "CONFIRM_CHECKS": 2,            # the profit exit must hold on this many consecutive checks
    "BREACH_CONFIRM_SECONDS": 3600, # spot must stay beyond a breakeven this long before the extra leg is sold
    "ADJ_LOSS_DIVISOR": 2.0,        # extra leg premium cap = worst case at entry per lot / this / lot size
    "EXTRA_MIN_PREMIUM": 2.0,       # do not sell an extra leg for less than this many points
    "EXTRA_HALF_RATIO": 0.5,        # roll the extra leg when its price is this share of its sale price
    "EXTRA_CLOSE_RETURN": 0.75,     # buy the extra leg back when the spot has come this far back to the sold strike
    "MARKET_OPEN": "09:16",
    "MARKET_CLOSE": "15:29",
    "EXPIRY_SETTLE_TIME": "15:29",
    "POLL_SECONDS": 15,
    "PAGE_REFRESH_SECONDS": 15,
    "FILL_TIMEOUT_SECONDS": 45,
    "CHAIN_STRIKE_COUNT": 45,
    "ANALYTICS_SECONDS": 300,       # Greeks / POP / option chain / OI / margin on the page are refreshed this often
    "CHAIN_TABLE_STRIKES": 8,       # strikes each side of the money in the page's option chain
    "STATE_DIR": str(Path.home() / "options-trader" / "strategies" / "state_ironfly_tight"),
    "TELEGRAM_USER": "pabitra",
    "RECONCILE": "WARN",            # "WARN" = a position-book mismatch is only logged (another strategy may hold the
                                    # same options); "FREEZE" = the campaign is not touched until a person has checked
    "FORCE_ENTRY": "0",             # DRY_RUN only: evaluate the entry today regardless of the calendar rule
    "DRY_RUN": "0",
}
for _k in list(CONFIG):
    if _k in os.environ and os.environ[_k] != "":
        CONFIG[_k] = type(CONFIG[_k])(os.environ[_k]) if not isinstance(CONFIG[_k], str) else os.environ[_k]

STRATEGY_TAG = os.environ.get("STRATEGY_NAME", "IRON_FLY_TIGHT")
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
    return float(CONFIG["TARGET_PNL_PER_LOT"]) * int(CONFIG["LOTS"])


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
    """Expiry profile in POINTS per unit: profit at the sold strike, the breakevens nearest the sold strike on
    each side (None = that side cannot lose), the result far beyond each side's last strike, and whether each
    side is capped (an open extra leg makes its side uncapped)."""
    k, q = c["strike"], c["qty"]
    legs = [l for l in c["legs"] if l["open"]]
    pay = lambda x: expiry_payoff(c, x) / q
    peak = pay(k)
    strikes = sorted({l["strike"] for l in legs} | {k})
    lo_s, hi_s = strikes[0], strikes[-1]
    net = lambda side: sum((1 if l["role"] == "HEDGE" else -1) for l in legs if l["side"] == side)
    capped_up, capped_down = net("CE") >= 0, net("PE") >= 0
    up, down = pay(hi_s), pay(lo_s)                     # the result at the outermost strike on each side

    def crossing(points: list[float]) -> float | None:
        """First place the payoff goes from >= 0 to < 0 walking away from the sold strike through these points."""
        if peak <= 0:
            return k
        prev = k
        for x in points:
            if pay(x) < 0:
                a, b_ = pay(prev), pay(x)
                return prev + (x - prev) * a / (a - b_)
            prev = x
        return None
    ups = [x for x in strikes if x > k] + ([hi_s + 10 * max(abs(peak), 1.0) + 1000] if not capped_up else [])
    downs = [x for x in reversed(strikes) if x < k] + ([max(lo_s - 10 * max(abs(peak), 1.0) - 1000, 1.0)] if not capped_down else [])
    worst_capped = min([pay(x) for x in strikes])
    return {"peak": peak, "up_tail": up, "down_tail": down, "upper_be": crossing(ups), "lower_be": crossing(downs),
            "capped_up": capped_up, "capped_down": capped_down, "worst": worst_capped,
            "uncapped": not (capped_up and capped_down)}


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
    m = float(CONFIG["WING_ROUND"]) or 100.0
    top = max(float(ce[k]["ltp"]), float(pe[k]["ltp"]))                   # the higher of the two sold premiums
    w = fixed if fixed > 0 else max(m, math.floor(top / m + 0.5) * m)     # ... to the nearest 100 (360 -> 400)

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
def extra_leg(c: dict) -> dict | None:
    for l in c["legs"]:
        if l["open"] and l.get("extra"):
            return l
    return None


def premium_cap(c: dict) -> float:
    """Points per unit: worst case at entry per lot / ADJ_LOSS_DIVISOR / lot size."""
    worst = -float((c.get("entry_profile") or {}).get("worst") or 0.0) / max(int(CONFIG["LOTS"]), 1)
    return max(worst, 0.0) / float(CONFIG["ADJ_LOSS_DIVISOR"]) / c["lot"]


def pick_extra(c: dict, chain: dict, side: str, spot: float, closer_than: float | None = None,
               above_price: float = 0.0) -> dict | None:
    """The strike to sell as the extra leg on `side`: out of the money, a hedge-multiple strike, not the hedge
    strike, not beyond the sold strike, premium (at the bid) within [EXTRA_MIN_PREMIUM, cap]; the highest such
    premium wins. With closer_than, only strikes nearer the sold strike than that one."""
    k, und, cap = c["strike"], c["underlying"], premium_cap(c)
    hedge = open_leg(c, "HEDGE", side)
    best = None
    for h, row in chain_rows(chain, side).items():
        if not on_hedge_multiple(und, h) or (hedge and abs(h - hedge["strike"]) < 1e-6):
            continue
        if side == "PE" and not (h <= k and h < spot):
            continue
        if side == "CE" and not (h >= k and h > spot):
            continue
        if closer_than is not None and not abs(h - k) < abs(closer_than - k):
            continue
        px = sell_px(row)
        if px < float(CONFIG["EXTRA_MIN_PREMIUM"]) or px > cap or px <= above_price:
            continue
        if best is None or px > best["px"]:
            best = {"row": row, "strike": h, "px": px}
    return best


def sell_extra(b: Broker, c: dict, side: str, pick: dict, why: str) -> dict:
    fill = b.market_order(c["underlying"], pick["row"]["symbol"], "SELL", c["qty"])
    leg = add_leg(c, "SHORT", side, pick["row"], fill, why)
    leg["extra"] = True
    leg["final"] = abs(pick["strike"] - c["strike"]) < 1e-6        # sold at the fly's own strike: never rolled
    save_campaign(c)
    return leg


def adjust(b: Broker, c: dict, breached: str, spot: float, be: float) -> bool:
    """Spot has stayed beyond the `breached` side's breakeven: sell the extra leg on the opposite side."""
    und, q = c["underlying"], c["qty"]
    side = "PE" if breached == "CE" else "CE"
    c["armed"][breached] = False                                   # one attempt per breach
    pick = pick_extra(c, b.chain(und, date.fromisoformat(c["expiry"])), side, spot)
    if pick is None:
        b.alert(f"{und}: spot {spot:.0f} is beyond the {'upper' if breached == 'CE' else 'lower'} breakeven {be:.0f} but no "
                f"{side} strike has a premium between {CONFIG['EXTRA_MIN_PREMIUM']} and the cap {premium_cap(c):.1f}; nothing sold")
        save_campaign(c)
        return False
    before = profile(c)
    leg = sell_extra(b, c, side, pick, f"EXTRA: spot {spot:.0f} beyond the {breached} breakeven {be:.0f}")
    k = c["strike"]
    c["extra_info"] = {"breached": breached, "be": be, "first_premium": leg["entry"], "cap": premium_cap(c),
                       "close_level": k + (be - k) * (1.0 - float(CONFIG["EXTRA_CLOSE_RETURN"]))}
    after = profile(c)
    c["adjustments"].append({"time": now_ist().isoformat(), "kind": "extra sale", "side": side, "spot": spot,
                             "strike": leg["strike"], "price": leg["entry"]})
    save_campaign(c)
    ch_before = before["up_tail"] if breached == "CE" else before["down_tail"]
    ch_after = after["up_tail"] if breached == "CE" else after["down_tail"]
    b.alert(f"{und} EXTRA SALE at spot {spot:.0f} (beyond the {'upper' if breached == 'CE' else 'lower'} breakeven {be:.0f}): "
            f"sold {leg['symbol']} @{leg['entry']} (cap {premium_cap(c):.1f}), credit {leg['entry'] * q:+,.0f}. "
            f"{breached} side worst case {ch_before * q:+,.0f} -> {ch_after * q:+,.0f}. The {side} side is NOT capped "
            f"{'below' if side == 'PE' else 'above'} {leg['strike']:.0f} while this leg is open. It is bought back if the "
            f"spot returns to {c['extra_info']['close_level']:.0f}.")
    return True


def manage_extra(b: Broker, c: dict, spot: float, prices: dict) -> bool:
    """Rules 3 and 4 for an open extra leg. Returns True if something was done."""
    leg, info = extra_leg(c), c.get("extra_info") or {}
    if leg is None:
        return False
    und, q, k = c["underlying"], c["qty"], c["strike"]
    px = prices.get(leg["symbol"], leg["entry"])
    # 4. the market has come back towards the sold strike: buy the extra leg back, the fly is whole again
    lvl = info.get("close_level")
    if lvl is not None and ((info["breached"] == "CE" and spot <= lvl) or (info["breached"] == "PE" and spot >= lvl)):
        close_leg(b, c, leg, f"RETURN: spot {spot:.0f} back to {lvl:.0f}")
        c["adjustments"].append({"time": now_ist().isoformat(), "kind": "extra leg bought back", "side": leg["side"],
                                 "spot": spot, "strike": leg["strike"], "price": leg["exit"], "pnl": leg["pnl"]})
        c.pop("extra_info", None)
        c["armed"] = {"CE": True, "PE": True}
        save_campaign(c)
        b.alert(f"{und}: spot {spot:.0f} is back towards the sold strike {k:.0f}; extra leg {leg['symbol']} bought back "
                f"@{leg['exit']} ({leg['pnl']:+,.0f}). The position is the original iron fly again.")
        return True
    # 3. the extra leg has halved: roll it closer to the sold strike
    if leg.get("final") or px > leg["entry"] * float(CONFIG["EXTRA_HALF_RATIO"]):
        return False
    pick = pick_extra(c, b.chain(und, date.fromisoformat(c["expiry"])), leg["side"], spot,
                      closer_than=leg["strike"], above_price=px)
    if pick is None:
        log_once(f"roll-{und}", f"{und}: extra leg {leg['symbol']} has fallen to {px} (sold @{leg['entry']}) but no closer "
                 f"strike has a premium within the cap {premium_cap(c):.1f}; holding it")
        return False
    close_leg(b, c, leg, f"ROLL: price {px} is at most half of {leg['entry']}")
    save_campaign(c)
    try:
        new = sell_extra(b, c, leg["side"], pick, f"ROLL from {leg['strike']:.0f}")
    except Exception as e:
        save_campaign(c)
        b.alert(f"{und}: extra leg {leg['symbol']} was bought back for the roll but the new sale failed ({e}). "
                f"The position is the plain iron fly; no extra leg is open.")
        c.pop("extra_info", None)
        c["armed"] = {"CE": True, "PE": True}
        save_campaign(c)
        return True
    c["adjustments"].append({"time": now_ist().isoformat(), "kind": "roll", "side": leg["side"], "spot": spot,
                             "from": leg["strike"], "strike": new["strike"], "price": new["entry"], "pnl": leg["pnl"]})
    save_campaign(c)
    b.alert(f"{und} ROLLED the extra leg at spot {spot:.0f}: bought {leg['symbol']} back @{leg['exit']} ({leg['pnl']:+,.0f}), "
            f"sold {new['symbol']} @{new['entry']}" + (" at the sold strike: held from here, no more rolls" if new.get("final") else ""))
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
                     f'<text x="{X(l["strike"]):.1f}" y="{H-MB+14 + (12 if l["role"] == "SHORT" and l["side"] == "PE" and not l.get("extra") else 0)}" font-size="10" text-anchor="middle" fill="{col}">{l["strike"]:.0f} {"extra" if l.get("extra") else "sold" if l["role"] == "SHORT" else "hedge"} {l["side"]}</text>')
    for be in (pr["lower_be"], pr["upper_be"]):
        if be:
            g.append(f'<circle cx="{X(be):.1f}" cy="{Y(0):.1f}" r="4" fill="#ef6c00"/><text x="{X(be):.1f}" y="{Y(0)-8:.1f}" font-size="11" text-anchor="middle" fill="#ef6c00">BE {be:.0f}</text>')
    g.append('<path d="' + " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(zip(xs, ys))) + '" fill="none" stroke="#111" stroke-width="2"/>')
    g.append(f'<line x1="{X(spot):.1f}" y1="{MT}" x2="{X(spot):.1f}" y2="{H-MB}" stroke="#1565c0" stroke-width="1.5"/>'
             f'<text x="{X(spot)+4:.1f}" y="{MT+12}" font-size="11" fill="#1565c0">spot {spot:.0f}</text>')
    an = analytics(b, c, spot)
    gk = lambda l, name, fmt: _num(an["per"].get(l["symbol"], {}).get(name), fmt)
    legs = "".join(f"<tr><td>{('Extra sold' if l.get('extra') else 'Sold' if l['role'] == 'SHORT' else 'Hedge')}</td><td>{l['side']}</td><td>{l['symbol']}</td>"
                   f"<td>{l['strike']:.0f}</td><td>{l['entry']:.2f}</td><td>{prices.get(l['symbol'], 0):.2f}</td>"
                   f"<td>{leg_pnl(l, prices.get(l['symbol'], l['entry']), q):+,.0f}</td><td>{gk(l, 'implied_volatility', '.1f')}</td>"
                   f"<td>{gk(l, 'delta', '.3f')}</td><td>{gk(l, 'gamma', '.5f')}</td><td>{gk(l, 'theta', '.2f')}</td>"
                   f"<td>{gk(l, 'vega', '.2f')}</td></tr>" for l in c["legs"] if l["open"])
    closed = "".join(f"<tr><td>{('Extra sold' if l.get('extra') else 'Sold' if l['role'] == 'SHORT' else 'Hedge')}</td><td>{l['side']}</td><td>{l['symbol']}</td>"
                     f"<td>{l['entry']:.2f}</td><td>{l['exit']:.2f}</td><td>{l['pnl']:+,.0f}</td><td>{l.get('close_reason', '')}</td></tr>"
                     for l in c["legs"] if not l["open"])
    def adj_line(a: dict) -> str:
        t = a["time"][:16].replace("T", " ")
        if a.get("kind") == "roll":
            return f"<li>{t}: extra {a['side']} rolled {a['from']:.0f} &rarr; {a['strike']:.0f} at spot {a['spot']:.0f}, sold @{a['price']:.2f}; booked {a['pnl']:+,.0f} on the old one</li>"
        if a.get("kind") == "extra leg bought back":
            return f"<li>{t}: extra {a['side']} {a['strike']:.0f} bought back @{a['price']:.2f} at spot {a['spot']:.0f} ({a['pnl']:+,.0f}); plain iron fly again</li>"
        return f"<li>{t}: extra {a['side']} {a['strike']:.0f} sold @{a['price']:.2f} at spot {a['spot']:.0f}</li>"
    adj = "".join(adj_line(a) for a in c["adjustments"])
    margin, net, ep = an["margin"], an["net"], c.get("entry_profile") or {}
    net_txt = (f"delta {net['delta']:+.1f} &middot; gamma {net['gamma']:+.4f} &middot; theta {net['theta']:+,.0f}/day &middot; vega {net['vega']:+,.0f}"
               if net else "not available")
    pop_txt = f"{an['pop']:.0f}%" if an["pop"] is not None else "n/a"
    iv_txt = f"{an['iv']:.1f}%" if an["iv"] else "n/a"
    tgt = effective_target(c, pr)
    side_txt = lambda v, capped: (f"{v * q:+,.0f}" + (" (cannot lose)" if v >= 0 else "")) if capped else "NOT CAPPED while the extra leg is open"
    xl, xi = extra_leg(c), c.get("extra_info") or {}
    extra_txt = (f"<p style='font-size:13px;color:#b71c1c'><b>Extra leg open:</b> {xl['symbol']} sold @{xl['entry']:.2f}, now "
                 f"{prices.get(xl['symbol'], 0):.2f}. Rolled closer at {xl['entry'] * float(CONFIG['EXTRA_HALF_RATIO']):.2f}"
                 f"{' (not rolled: it is at the sold strike)' if xl.get('final') else ''}; bought back if the spot returns to "
                 f"{xi.get('close_level', 0):.0f}. Premium cap {premium_cap(c):.1f}.</p>") if xl else ""
    return f"""<h2>{c['underlying']} iron fly &middot; expiry {c['expiry']} &middot; sold strike {k:.0f}</h2>
<p style="font-size:15px"><b>P&amp;L {total:+,.0f}</b> (booked {c.get('booked_pnl', 0):+,.0f}) &middot; target {tgt:+,.0f} &middot; spot {spot:.2f}
&middot; breakevens {('%.0f' % pr['lower_be']) if pr['lower_be'] else 'none'} / {('%.0f' % pr['upper_be']) if pr['upper_be'] else 'none'}</p>
<p style="font-size:13px">At expiry: max profit {pr['peak'] * q:+,.0f} at {k:.0f} &middot; far below {side_txt(pr['down_tail'], pr['capped_down'])}
&middot; far above {side_txt(pr['up_tail'], pr['capped_up'])} &middot; worst case {('%s' % format(pr['worst'] * q, '+,.0f')) if not pr['uncapped'] else 'not capped'}
&middot; margin {('&#8377;%s' % format(margin, ',.0f')) if margin else 'n/a'} &middot; entered {c['entered'][:16].replace('T', ' ')}</p>
<p style="font-size:13px"><b>Probability of profit at expiry {pop_txt}</b> (from IV {iv_txt}) &middot; now: {rr_text(pr['peak'] * q, pr['worst'] * q)}
{('&middot; at entry: ' + rr_text(ep['peak'], ep['worst'])) if ep else ''}</p>
{extra_txt}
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
Hedges at the higher sold premium, rounded to 100. Profit exit at {float(CONFIG['TARGET_PNL_PER_LOT']):,.0f} per lot. When the spot stays beyond a breakeven for
{int(CONFIG['BREACH_CONFIRM_SECONDS']) // 60} minutes one extra lot is sold on the opposite side (premium up to worst case / {float(CONFIG['ADJ_LOSS_DIVISOR']):g} / lot size); it is rolled closer
when it halves and bought back when the spot returns towards the sold strike.</p>{body}</body></html>"""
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
    # 3./4. an extra leg is open: roll it when it has halved, buy it back when the market returns
    if extra_leg(c) is not None:
        if manage_extra(b, c, spot, prices):
            opnl, prices = open_pnl(b, c)
            total = c.get("booked_pnl", 0.0) + opnl
        return campaign_html(b, c, spot, total, prices)
    # 2. no extra leg: a breakeven breach on either side sells one on the opposite side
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
        wait = float(CONFIG["BREACH_CONFIRM_SECONDS"])
        if time.time() - first < wait:
            if fresh:
                log(f"{und}: spot {spot:.0f} is beyond the {'upper' if side == 'CE' else 'lower'} "
                         f"breakeven {be:.0f}; selling an extra {'PE' if side == 'CE' else 'CE'} if it stays there for {wait / 60:.0f} minutes")
            continue
        _BREACH.pop(keyb, None)
        adjust(b, c, side, spot, be)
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
            n_open = len([l for l in c["legs"] if l["open"]])
            if n_open != (5 if extra_leg(c) else 4):
                b.alert(f"{u}: the saved campaign has {n_open} open legs, not {5 if extra_leg(c) else 4} "
                        f"(an entry did not complete). Not acting on it; check the broker positions.")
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
