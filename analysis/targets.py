"""
Dividend-income targets: how much would need to be invested to receive a
given monthly dividend, whether the current plan is on track, and how much
extra to put in each month if it isn't.

Same caveat as analysis/projection.py: scenario arithmetic under assumptions
you choose, not a forecast. Specific to this module:
  - "Needed today" = target x 12 / yield, using your portfolio's CURRENT
    yield (or --target-yield). A higher-yielding mix needs less capital, a
    lower-yielding one needs more; yields move, and chasing a high yield
    carries its own risk (a very high yield can signal a dividend cut).
  - Targets are in TODAY's money by default (so the nominal target rises
    with inflation); pass nominal targets to treat them as fixed pounds.
  - The capital test ignores dividend growth (conservative); the
    "year reached" test uses the dividend-growth scenarios instead.
  - Top-up solutions assume end-of-month contributions at the scenario's
    total return, matching analysis/projection.py.
"""
import pandas as pd


def parse_targets(text: str) -> list:
    """Parse a comma-separated list of monthly dividend targets, e.g. "500,1000,1500".

    Raises ValueError if the list is empty or any amount is zero or negative.
    """
    targets = [float(x) for x in text.split(",") if x.strip()]
    if not targets or any(t <= 0 for t in targets):
        raise ValueError("Targets must be positive monthly amounts, e.g. 500,1000,1500")
    return targets


def required_capital(target_monthly: float, yield_pct: float) -> float:
    """Capital that pays target_monthly at the given yield (today's money)."""
    if yield_pct <= 0:
        raise ValueError("Yield must be positive to size a dividend target")
    return target_monthly * 12 / (yield_pct / 100)


def inflation_factor(years: float, inflation_pct: float, targets_nominal: bool) -> float:
    """Multiplier turning a today's-money target into the nominal amount
    needed after `years` (1.0 when the target is already nominal)."""
    return 1.0 if targets_nominal else (1 + inflation_pct / 100) ** years


def topup_needed(current_value: float, required_nominal: float, years: int,
                 annual_rate_pct: float) -> float:
    """Level monthly top-up (end of month) that makes current_value grow to
    required_nominal after `years` at the annual rate. Can be <= 0 if the
    current pot alone would get there."""
    n = years * 12
    r = (1 + annual_rate_pct / 100) ** (1 / 12) - 1
    if r == 0:
        return (required_nominal - current_value) / n
    growth = (1 + r) ** n
    return (required_nominal - current_value * growth) * r / (growth - 1)


def assess_capital(current_value: float, monthly_topup: float, targets: list,
                   yield_pct: float, years: int, growth_rates: list,
                   inflation_pct: float, targets_nominal: bool) -> pd.DataFrame:
    """One row per (target, growth rate): required capital at the horizon,
    projected value, on-track flag, and the TOTAL monthly top-up needed
    (plus the extra over what you currently put in)."""
    rows = []
    for target in targets:
        today_capital = required_capital(target, yield_pct)
        horizon_capital = today_capital * inflation_factor(years, inflation_pct, targets_nominal)
        for rate in growth_rates:
            n = years * 12
            r = (1 + rate / 100) ** (1 / 12) - 1
            projected = current_value
            for _ in range(n):
                projected = projected * (1 + r) + monthly_topup
            needed_total = max(topup_needed(current_value, horizon_capital, years, rate), 0.0)
            rows.append({
                "target_monthly": target,
                "capital_needed_today": today_capital,
                "capital_needed_at_horizon": horizon_capital,
                "growth_pct": rate,
                "projected_value": projected,
                "on_track": projected >= horizon_capital,
                "topup_needed": needed_total,
                "extra_topup": max(needed_total - monthly_topup, 0.0),
            })
    return pd.DataFrame(rows)


def year_target_reached(dividends: pd.DataFrame, targets: list, inflation_pct: float,
                        targets_nominal: bool) -> pd.DataFrame:
    """For each dividend-growth scenario column and each target, the first
    year projected annual income meets the target (inflated unless nominal),
    or None if not within the projected horizon."""
    rows = []
    for target in targets:
        row = {"target_monthly": target}
        for col in dividends.columns:
            reached = None
            for year, income in dividends[col].items():
                needed = target * 12 * inflation_factor(year, inflation_pct, targets_nominal)
                if income >= needed:
                    reached = int(year)
                    break
            row[col] = reached
        rows.append(row)
    return pd.DataFrame(rows)
