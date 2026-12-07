"""
Asset-allocation check: how your portfolio splits between stocks, bonds,
cash and gold, versus a target split, and what to buy/sell (or where to point
new money) to move toward it.

Targets are well-known rules of thumb, not recommendations -- see PRESETS and
the README for where each comes from. Nothing here knows your age, goals,
tax position or emergency fund; it only does the arithmetic.

Buckets:
  stocks  shares, investment trusts/REITs, equity ETFs and funds (default)
  bonds   gilts and bond ETFs/funds
  cash    money-market funds and any uninvested cash you pass in
  gold    physical gold/silver ETCs and commodities
Override a holding's bucket in config.ALLOCATION_OVERRIDES.
"""
import pandas as pd

import data.portfolio as portfolio
from config import ALL_INSTRUMENTS, ALLOCATION_OVERRIDES, GILTS, asset_class_for

BUCKETS = ["stocks", "bonds", "cash", "gold"]

# merge_cash_into_bonds: Graham's scheme has no separate cash bucket (cash and
# short bonds are on the bond side), so cash is counted with bonds for him.
# stock_range: a (min, max) % band the source says to stay inside.
PRESETS = {
    "graham": {
        "label": "Graham defensive investor (50/50, never below 25% or above 75% stocks)",
        "target": {"stocks": 50, "bonds": 50, "cash": 0, "gold": 0},
        "merge_cash_into_bonds": True,
        "stock_range": (25, 75),
    },
    "60-40": {
        "label": "Classic 60/40",
        "target": {"stocks": 60, "bonds": 40, "cash": 0, "gold": 0},
    },
    "permanent": {
        "label": "Harry Browne Permanent Portfolio (25/25/25/25)",
        "target": {"stocks": 25, "bonds": 25, "cash": 25, "gold": 25},
    },
    "all-weather": {
        "label": "Dalio-style All Weather (approx.; published versions differ)",
        "target": {"stocks": 30, "bonds": 55, "cash": 0, "gold": 15},
    },
}
for _eq in (20, 40, 60, 80, 100):
    PRESETS[f"lifestrategy-{_eq}"] = {
        "label": f"Vanguard LifeStrategy {_eq}% equity mix ({_eq}/{100 - _eq})",
        "target": {"stocks": _eq, "bonds": 100 - _eq, "cash": 0, "gold": 0},
    }


def parse_target(spec: str) -> dict:
    """'stocks=60,bonds=30,cash=5,gold=5' -> {'stocks': 60, ...}. Must sum to 100."""
    out = {b: 0.0 for b in BUCKETS}
    for part in spec.split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise ValueError(f"'{part.strip()}' should look like stocks=60")
        k, v = part.split("=", 1)
        k = k.strip().lower()
        if k not in BUCKETS:
            raise ValueError(f"unknown bucket '{k}' (use {', '.join(BUCKETS)})")
        out[k] = float(v)
    if any(v < 0 for v in out.values()):
        raise ValueError("percentages can't be negative")
    total = sum(out.values())
    if abs(total - 100) > 0.01:
        raise ValueError(f"percentages sum to {total:g}, need 100")
    return out


def classify(ticker: str) -> dict:
    """bucket -> weight (sums to 1), or {} if the ticker can't be classified."""
    override = ALLOCATION_OVERRIDES.get(ticker)
    if isinstance(override, str):
        return {override: 1.0}
    if isinstance(override, dict):
        return dict(override)
    asset_class = asset_class_for(ticker)
    if asset_class == "gilt":
        return {"bonds": 1.0}
    if asset_class in ("etc", "commodity"):
        return {"gold": 1.0}
    if asset_class in ("company", "investment_trust", "etf", "fund"):
        return {"stocks": 1.0}
    return {}


def _is_direct_gilt(ticker: str) -> bool:
    """An individual gilt (not a gilt ETF) -- free price data is unreliable,
    so these are valued at cost instead."""
    name = GILTS.get(ticker)
    return name is not None and "ETF" not in name.upper()


def current_allocation(portfolio_name: str, cash_balance: float = 0.0) -> dict:
    """Value each held ticker in pounds and sum by bucket.

    Returns {"holdings": DataFrame, "totals": {bucket: GBP}, "total": GBP,
    "notes": [str]}. Tickers with no price fall back to what you paid (net
    invested), and are flagged -- better a rough number than silently dropping
    a holding from the split."""
    holdings = portfolio.net_holdings(portfolio_name)
    # Ignore fully sold positions (the tiny threshold absorbs floating-point leftovers).
    held = holdings[holdings["net_quantity"] > 1e-9] if not holdings.empty else holdings
    cur_map = portfolio.currency_map(portfolio_name)

    rows, notes = [], []
    for _, h in held.iterrows():
        ticker = h["ticker"]
        # weights: how much of this holding counts towards each bucket, e.g. {"stocks": 0.6, "bonds": 0.4}.
        weights = classify(ticker)
        if not weights:
            notes.append(f"{ticker}: couldn't classify (not in config lists) -- excluded. "
                         f"Add it to config.ALLOCATION_OVERRIDES.")
            continue
        if _is_direct_gilt(ticker):
            value, basis = float(h["net_invested"]), "cost"
            notes.append(f"{ticker}: individual gilt valued at what you paid (no reliable free price).")
        else:
            price, note = portfolio.latest_price_gbp(ticker, cur_map.get(ticker))
            if price is not None:
                value, basis = price * float(h["net_quantity"]), "market"
                if note:
                    notes.append(f"{ticker}: {note}")
            else:
                value, basis = float(h["net_invested"]), "cost"
                notes.append(f"{ticker}: {note}; valued at what you paid.")
        rows.append({"ticker": ticker, "name": ALL_INSTRUMENTS.get(ticker, ""), "value": value,
                     "basis": basis, "bucket": "+".join(f"{b} {w:.0%}" if w < 1 else b
                                                          for b, w in weights.items()),
                     **{b: value * weights.get(b, 0.0) for b in BUCKETS}})

    df = pd.DataFrame(rows, columns=["ticker", "name", "value", "basis", "bucket", *BUCKETS])
    # Sum each bucket across holdings; spare cash held outside the portfolio is added to "cash".
    totals = {b: float(df[b].sum()) if not df.empty else 0.0 for b in BUCKETS}
    if cash_balance:
        totals["cash"] += float(cash_balance)
    return {"holdings": df, "totals": totals, "total": sum(totals.values()), "notes": notes}


def compare(totals: dict, target: dict, merge_cash_into_bonds: bool = False) -> pd.DataFrame:
    """One row per bucket: current GBP and %, target %, drift, and the GBP to
    add (+) or trim (-) to hit the target exactly."""
    totals, target = dict(totals), dict(target)
    if merge_cash_into_bonds:
        totals["bonds"] += totals.pop("cash", 0.0)
        target["bonds"] += target.pop("cash", 0.0)
    total = sum(totals.values())
    rows = []
    for b in totals:
        cur_pct = totals[b] / total * 100 if total else 0.0
        rows.append({"bucket": "bonds+cash" if (merge_cash_into_bonds and b == "bonds") else b,
                     "current_gbp": round(totals[b], 2), "current_pct": round(cur_pct, 1),
                     "target_pct": round(target[b], 1), "drift_pct": round(cur_pct - target[b], 1),
                     "adjust_gbp": round(target[b] / 100 * total - totals[b], 2)})
    return pd.DataFrame(rows)


def split_topup(totals: dict, target: dict, amount: float, merge_cash_into_bonds: bool = False) -> dict:
    """Where to point new money without selling anything: fill each bucket's
    shortfall (vs the target, measured after the top-up), proportionally if
    the money can't cover them all; any left over goes by target weights."""
    totals, target = dict(totals), dict(target)
    if merge_cash_into_bonds:
        totals["bonds"] += totals.pop("cash", 0.0)
        target["bonds"] += target.pop("cash", 0.0)
    new_total = sum(totals.values()) + amount
    short = {b: max(target[b] / 100 * new_total - totals[b], 0.0) for b in totals}
    need = sum(short.values())
    if need >= amount and need > 0:
        out = {b: amount * short[b] / need for b in totals}
    else:
        left = amount - need
        tsum = sum(target[b] for b in totals) or 1.0
        out = {b: short[b] + left * target[b] / tsum for b in totals}
    return {("bonds+cash" if (merge_cash_into_bonds and b == "bonds") else b): round(v, 2)
            for b, v in out.items() if v > 0.004}


def emergency_fund_range(monthly_essential_spend: float) -> tuple:
    """3-6 months of essential spending, the usual UK guidance."""
    return 3 * monthly_essential_spend, 6 * monthly_essential_spend
