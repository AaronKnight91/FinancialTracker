"""
Monthly Buy / Hold / Sell highlights.

This is a transparent, rules-based screen over data already computed
elsewhere in this project (the Graham defensive-investor screen, stored
price history, your own cost basis, and accumulated monthly ratio
snapshots) -- it is NOT investment advice and NOT a prediction of what any
instrument will do next. Every flag is a deterministic, inspectable rule;
the "reasons" each ticker is flagged are printed so you can check the logic
rather than take a label on faith. Always verify independently before
acting on any of it -- see README's "Monthly Buy/Hold/Sell highlights"
section for the full reasoning and caveats behind each rule.

Buy: a watchlist ticker you don't currently hold that passes every
evaluable Graham defensive-investor criterion this run (analysis/graham.py).

Sell (for a currently-held ticker): any of --
  - No price can currently be fetched for it at all (may be delisted,
    renamed, suspended, or a ticker typo -- this doesn't know which; check
    manually).
  - It no longer passes the Graham screen, this run.
  - Price is down more than PRICE_DRAWDOWN_THRESHOLD_PCT from your own
    average cost basis for that ticker (reconstructed from your own
    transaction history -- not a market-wide benchmark).
  - The implied per-share dividend rate (dividend_yield x price, compared
    across the two most recent monthly ratio snapshots) has fallen by more
    than DIVIDEND_DROP_THRESHOLD_PCT. This is an approximation for "did the
    payout rate seemingly drop", not the literal GBP dividend amount, and
    needs at least two separate monthly runs of accumulated ratio history
    to fire at all -- see data/portfolio.py's ratios_history().

Hold: a currently-held ticker with none of the above triggered.
"""
import pandas as pd

import data.portfolio as portfolio
import data.storage as storage

PRICE_DRAWDOWN_THRESHOLD_PCT = 25.0
DIVIDEND_DROP_THRESHOLD_PCT = 25.0


def buy_candidates(graham_screened_df: pd.DataFrame, held_tickers: set) -> pd.DataFrame:
    """Watchlist tickers not currently held that pass every evaluable Graham
    criterion in `graham_screened_df` (the output of
    analysis.graham.graham_screen, run over the full watchlist)."""
    if "passes_graham" not in graham_screened_df.columns:
        raise ValueError("buy_candidates() expects a dataframe already run through graham_screen()")
    not_held = ~graham_screened_df["ticker"].isin(held_tickers)
    passes = graham_screened_df["passes_graham"] == True  # noqa: E712
    return graham_screened_df[not_held & passes].copy()


def _price_as_of(ticker: str, as_of_date) -> float:
    """Latest stored close price on or before as_of_date, or None if there's
    no stored price history at or before that date."""
    hist = storage.price_history(ticker)["close"].dropna()
    if hist.empty:
        return None
    window = hist[hist.index <= pd.Timestamp(as_of_date)]
    if window.empty:
        return None
    return float(window.iloc[-1])


def _dividend_rate_drop_reason(portfolio_name: str, ticker: str) -> str:
    """Compares the two most recent monthly ratio snapshots' implied
    per-share dividend rate. Returns a reason string if it dropped more than
    the threshold, else None (including whenever there are fewer than two
    snapshots to compare, or either snapshot is missing a price/yield)."""
    history = portfolio.ratios_history(portfolio_name)
    if history.empty:
        return None
    ticker_hist = history[history["ticker"] == ticker].sort_values("run_date")
    if len(ticker_hist) < 2:
        return None

    prev, latest = ticker_hist.iloc[-2], ticker_hist.iloc[-1]
    prev_price = _price_as_of(ticker, prev["run_date"])
    latest_price = _price_as_of(ticker, latest["run_date"])
    prev_yield, latest_yield = prev.get("dividend_yield"), latest.get("dividend_yield")

    if prev_price is None or latest_price is None or pd.isna(prev_yield) or pd.isna(latest_yield):
        return None

    # Yield x price gives the dividend per share the yield implies, which is what we compare.
    # A price rise alone lowers the yield but not this figure, so it does not look like a cut.
    prev_rate = prev_yield * prev_price
    latest_rate = latest_yield * latest_price
    if prev_rate <= 0:
        return None

    change_pct = (latest_rate - prev_rate) / prev_rate * 100
    if change_pct <= -DIVIDEND_DROP_THRESHOLD_PCT:
        return (f"Implied per-share dividend rate down {abs(change_pct):.0f}% vs last run "
                f"({prev['run_date']} -> {latest['run_date']}) -- may indicate a dividend cut, "
                f"but this is yield x price, not the literal payment amount")
    return None


def held_ticker_signals(portfolio_name: str, graham_screened_df: pd.DataFrame = None) -> pd.DataFrame:
    """One row per currently-held ticker (net_quantity > 0): a Hold/Sell
    signal and the specific reason(s) if Sell -- Hold is the default,
    Sell fires only on an explicit, named trigger.

    graham_screened_df, when given, supplies each ticker's CURRENT (this
    run's) Graham pass/fail -- pass the same dataframe used for
    buy_candidates() (run over the whole watchlist) to avoid fetching
    fundamentals twice. Without it, the Graham-fail trigger is simply
    skipped (not treated as a fail)."""
    cols = ["ticker", "signal", "reasons", "net_quantity", "avg_cost", "price"]
    holdings = portfolio.net_holdings(portfolio_name)
    held = holdings[holdings["net_quantity"] > 1e-9].copy()
    if held.empty:
        return pd.DataFrame(columns=cols)

    graham_fail_tickers = set()
    if graham_screened_df is not None and "passes_graham" in graham_screened_df.columns:
        graham_fail_tickers = set(
            graham_screened_df.loc[graham_screened_df["passes_graham"] == False, "ticker"]  # noqa: E712
        )

    cur_map = portfolio.currency_map(portfolio_name)
    rows = []
    for _, h in held.iterrows():
        ticker = h["ticker"]
        reasons = []

        # In pounds (Yahoo quotes most .L tickers in pence), so it's comparable
        # with avg_cost, which comes from the broker's GBP amounts.
        price, _price_note = portfolio.latest_price_gbp(ticker, cur_map.get(ticker))
        if price is None:
            reasons.append("No current price available -- may be delisted, renamed, or suspended; check manually")

        avg_cost = (h["net_invested"] / h["net_quantity"]) if h["net_quantity"] else None
        if price is not None and avg_cost and avg_cost > 0:
            drawdown_pct = (price - avg_cost) / avg_cost * 100
            if drawdown_pct <= -PRICE_DRAWDOWN_THRESHOLD_PCT:
                reasons.append(
                    f"Price down {abs(drawdown_pct):.0f}% vs your average cost basis "
                    f"(£{avg_cost:.2f} -> £{price:.2f})"
                )

        if ticker in graham_fail_tickers:
            reasons.append("Currently fails the Graham defensive-investor screen")

        div_reason = _dividend_rate_drop_reason(portfolio_name, ticker)
        if div_reason:
            reasons.append(div_reason)

        rows.append({
            "ticker": ticker,
            "signal": "Sell" if reasons else "Hold",
            "reasons": "; ".join(reasons) if reasons else "",
            "net_quantity": round(h["net_quantity"], 4),
            "avg_cost": round(avg_cost, 4) if avg_cost is not None else None,
            "price": round(price, 4) if price is not None else None,
        })

    return pd.DataFrame(rows, columns=cols)
