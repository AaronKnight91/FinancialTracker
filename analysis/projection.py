"""
Scenario projections for an ISA/portfolio: current value plus monthly
top-ups, compounded at assumed annual growth rates, alongside projected
dividend income growing at assumed dividend growth rates.

These are "what if" illustrations, NOT forecasts. Real returns are
uneven and can be negative for years at a time; the growth rates below
are whatever you choose to assume, nothing more.

Assumptions (also printed on the chart):
  - Growth rates are annual TOTAL return (price growth plus reinvested
    dividends), compounded monthly. Dividends are therefore NOT added on
    top of the value lines -- that would double count.
  - Top-ups are added at the end of each month, after that month's growth.
  - No fees, and no inflation adjustment: figures are nominal pounds,
    so future pounds buy less than today's. (ISAs have no tax on gains
    or dividends, so none is modelled.)
  - Dividend income starts from today's projected annual income (holdings
    x yield) and grows at the assumed dividend growth rate. Money added by
    top-ups is assumed to earn the same starting yield.
"""
import pandas as pd


def parse_rates(text: str) -> list:
    """'3,5,7' -> [3.0, 5.0, 7.0] (percent)."""
    rates = [float(x) for x in text.split(",") if x.strip()]
    if not rates:
        raise ValueError("Need at least one rate, e.g. 3,5,7")
    return rates


def project_value(current_value: float, monthly_topup: float, years: int,
                  annual_rate_pct: float) -> pd.Series:
    """Month-by-month value (index 0 = today, index years*12 = end), with
    the monthly top-up added after each month's growth. A 0% rate gives
    "just the top-ups" -- current value plus contributions, no growth."""
    monthly_rate = (1 + annual_rate_pct / 100) ** (1 / 12) - 1
    values = [float(current_value)]
    for _ in range(years * 12):
        values.append(values[-1] * (1 + monthly_rate) + monthly_topup)
    return pd.Series(values, index=range(years * 12 + 1))


def project_dividends(current_annual_income: float, current_value: float,
                      monthly_topup: float, years: int,
                      dividend_growth_pct: float) -> pd.Series:
    """Annual dividend income for each year 0..years. Year 0 is today's
    projected income. Each later year: (starting income + income from
    cumulative top-ups at the starting yield) grown by the dividend growth
    rate for that many years."""
    start_yield = current_annual_income / current_value if current_value else 0.0
    g = 1 + dividend_growth_pct / 100
    incomes = []
    for year in range(years + 1):
        contributed = monthly_topup * 12 * year
        incomes.append((current_annual_income + contributed * start_yield) * (g ** year))
    return pd.Series(incomes, index=range(years + 1))


def build_projection(current_value: float, current_annual_income: float,
                     monthly_topup: float, years: int,
                     growth_rates: list, dividend_growth_rates: list) -> dict:
    """Returns {'value': DataFrame (monthly, one column per scenario),
    'dividends': DataFrame (yearly, one column per dividend growth rate),
    'contributions_only': Series}."""
    value = pd.DataFrame({
        f"{r:g}% growth": project_value(current_value, monthly_topup, years, r)
        for r in growth_rates
    })
    value["Top-ups only (0%)"] = project_value(current_value, monthly_topup, years, 0.0)
    value.index.name = "month"

    dividends = pd.DataFrame({
        f"{g:g}% dividend growth": project_dividends(
            current_annual_income, current_value, monthly_topup, years, g)
        for g in dividend_growth_rates
    })
    dividends.index.name = "year"
    return {"value": value, "dividends": dividends}


def deflate(projection: dict, inflation_pct: float) -> dict:
    """Same projection in today's money: value by (1+i)^(months/12),
    dividends by (1+i)^years."""
    i = 1 + inflation_pct / 100
    value = projection["value"].div(i ** (projection["value"].index / 12), axis=0)
    dividends = projection["dividends"].div(i ** projection["dividends"].index, axis=0)
    return {"value": value, "dividends": dividends}


def _target_factor(t_years, inflation_pct, real, targets_nominal):
    """How a target line moves over time on a given chart. Targets are in
    today's money unless targets_nominal; a nominal chart shows today's-money
    targets rising with inflation, a real chart shows nominal targets falling."""
    target_growth = 0.0 if targets_nominal else inflation_pct
    chart_deflate = inflation_pct if real else 0.0
    return ((1 + target_growth / 100) / (1 + chart_deflate / 100)) ** t_years


def plot_projection(projection: dict, title: str, path, monthly_topup: float,
                    inflation_pct: float = 0.0, real: bool = False,
                    targets: list = None, yield_pct: float = None,
                    targets_nominal: bool = False) -> None:
    """Draw the two-panel projection chart and save it as a PNG at `path`.

    Top panel: projected portfolio value for each scenario, plus dotted lines for the capital
    needed to reach each dividend target. Bottom panel: projected annual dividend income per
    scenario, with the targets as dotted lines. With `real=True` the chart is deflated by
    `inflation_pct` into today's money; `targets_nominal` keeps target lines flat instead of
    letting them rise with inflation. matplotlib is imported here (with the non-interactive
    Agg backend) so the rest of the program works without a display.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    value, dividends = projection["value"], projection["dividends"]
    # Two stacked panels: portfolio value on top, annual dividend income below.
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(10, 9))
    basis = f"today's money (inflation {inflation_pct:g}%/yr)" if real else "nominal"

    years_axis = value.index / 12
    for col in value.columns:
        # The "... only" scenarios (no new contributions) are drawn dashed grey as a baseline.
        style = {"linestyle": "--", "color": "grey"} if "only" in col else {}
        ax1.plot(years_axis, value[col], label=col, **style)

    target_colors = ["black", "crimson", "darkgoldenrod", "teal", "purple", "saddlebrown"]
    if targets and yield_pct:
        for k, target in enumerate(targets):
            capital = target * 12 / (yield_pct / 100)
            factor = _target_factor(np.asarray(years_axis), inflation_pct, real, targets_nominal)
            ax1.plot(years_axis, capital * factor, linestyle=":", linewidth=1.6,
                     color=target_colors[k % len(target_colors)],
                     label=f"Needed for £{target:,.0f}/month")
    ax1.set_title(f"{title}: projected value, {basis} (£{monthly_topup:,.0f}/month top-ups)")
    ax1.set_xlabel("Years from now")
    ax1.set_ylabel("Value (£)")
    ax1.yaxis.set_major_formatter(lambda x, _: f"£{x:,.0f}")
    ax1.grid(alpha=0.3)
    ax1.legend(fontsize=8)

    # Grouped bars: split the 0.8-wide slot for each year evenly between the scenarios.
    width = 0.8 / max(len(dividends.columns), 1)
    for i, col in enumerate(dividends.columns):
        offsets = dividends.index + i * width - 0.4 + width / 2
        ax2.bar(offsets, dividends[col], width=width, label=col)
    if targets:
        for k, target in enumerate(targets):
            factor = _target_factor(np.asarray(dividends.index, dtype=float), inflation_pct, real, targets_nominal)
            ax2.plot(dividends.index, target * 12 * factor, linestyle=":", linewidth=1.8,
                     color=target_colors[k % len(target_colors)],
                     label=f"£{target:,.0f}/month target")
    ax2.set_title(f"Projected annual dividend income, {basis}")
    ax2.set_xlabel("Years from now")
    ax2.set_ylabel("Income per year (£)")
    ax2.yaxis.set_major_formatter(lambda x, _: f"£{x:,.0f}")
    ax2.grid(alpha=0.3, axis="y")
    ax2.legend(fontsize=8)

    note = ("Illustration only, not a forecast. Growth = annual total return incl. reinvested dividends; no fees. "
            + ("Deflated by assumed inflation." if real else "Not inflation-adjusted.")
            + (" Dotted lines: targets (today's money)." if targets and not targets_nominal else ""))
    fig.text(0.5, 0.005, note, ha="center", fontsize=8, color="grey")
    fig.tight_layout(rect=(0, 0.02, 1, 1))
    fig.savefig(path, dpi=130)
    plt.close(fig)
