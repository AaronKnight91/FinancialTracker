"""
Turns raw fundamentals records into a DataFrame, adds derived columns,
and provides sorting/screening/display helpers used by main.py.
"""
import pandas as pd

import data.storage as storage

SORT_COLUMNS = {
    "pe": "trailing_pe",
    "pb": "price_to_book",
    "div_yield": "dividend_yield",
    "roe": "return_on_equity",
    "market_cap": "market_cap",
}

# Ascending makes sense for "cheapness" metrics; descending for "bigger is better" ones.
SORT_ASCENDING = {
    "pe": True,
    "pb": True,
    "div_yield": False,
    "roe": False,
    "market_cap": False,
}

# Every fundamentals field that should behave as a plain number. yfinance/FMP
# occasionally hand back a stray non-numeric value for an edge-case ticker
# (e.g. a string like "Infinity" for a company with near-zero earnings) --
# coercing these to numeric at the DataFrame boundary means every downstream
# comparison, sort, screen, and Graham check gets a clean float/NaN column
# instead of tripping over one bad value hiding in an "object" dtype column.
NUMERIC_FUNDAMENTAL_COLUMNS = [
    "market_cap", "trailing_pe", "forward_pe", "price_to_book", "dividend_yield",
    "fifty_two_week_high", "fifty_two_week_low", "beta", "debt_to_equity",
    "return_on_equity", "profit_margin",
]


def build_dataframe(records: list) -> pd.DataFrame:
    """Turn a list of fundamentals records into a frame with clean numeric columns.

    Values that cannot be read as numbers become NaN, and percentage versions (`*_pct`) of the
    fraction-valued columns (dividend yield, ROE, profit margin) are added for display.
    """
    df = pd.DataFrame(records)

    for col in NUMERIC_FUNDAMENTAL_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    # dividend_yield and return_on_equity come back from yfinance as fractions (0.03 = 3%)
    for pct_col in ["dividend_yield", "return_on_equity", "profit_margin"]:
        if pct_col in df.columns:
            df[pct_col + "_pct"] = df[pct_col] * 100  # already numeric from the coercion above
    return df


def sort_dataframe(df: pd.DataFrame, sort_by: str = "pe") -> pd.DataFrame:
    """Sort by a named column (see SORT_COLUMNS); unknown names are treated as column names.

    Missing values always go last. If the column is absent the frame is returned unchanged.
    """
    col = SORT_COLUMNS.get(sort_by, sort_by)
    if col not in df.columns:
        return df
    ascending = SORT_ASCENDING.get(sort_by, True)
    return df.sort_values(col, ascending=ascending, na_position="last").reset_index(drop=True)


def screen(df: pd.DataFrame, max_pe=None, min_dividend_yield=None, max_pb=None, min_roe=None) -> pd.DataFrame:
    """Filters expressed in human units: dividend yield / ROE as percent, e.g. 3 for 3%."""
    out = df.copy()
    if max_pe is not None and "trailing_pe" in out.columns:
        out = out[out["trailing_pe"].notna() & (out["trailing_pe"] <= max_pe)]
    if max_pb is not None and "price_to_book" in out.columns:
        out = out[out["price_to_book"].notna() & (out["price_to_book"] <= max_pb)]
    if min_dividend_yield is not None and "dividend_yield" in out.columns:
        out = out[out["dividend_yield"].notna() & (out["dividend_yield"] * 100 >= min_dividend_yield)]
    if min_roe is not None and "return_on_equity" in out.columns:
        out = out[out["return_on_equity"].notna() & (out["return_on_equity"] * 100 >= min_roe)]
    return out.reset_index(drop=True)


# Symbols for the asset classes added alongside commodities/funds, which
# aren't always GBP like the original LSE-only instrument lists.
_CURRENCY_SYMBOLS = {"GBP": "£", "GBp": "£", "USD": "$", "EUR": "€"}


def format_for_display(df: pd.DataFrame) -> pd.DataFrame:
    """Human-friendly subset/formatting for console output (tabulate)."""
    cols_order = [
        "ticker", "name", "asset_class", "trailing_pe", "forward_pe",
        "price_to_book", "dividend_yield_pct", "return_on_equity_pct",
        "debt_to_equity", "market_cap", "currency", "source",
    ]
    cols = [c for c in cols_order if c in df.columns]
    display_df = df[cols].copy()

    rename = {
        "trailing_pe": "P/E", "forward_pe": "Fwd P/E", "price_to_book": "P/B",
        "dividend_yield_pct": "Div Yield %", "return_on_equity_pct": "ROE %",
        "debt_to_equity": "D/E", "market_cap": "Market Cap", "asset_class": "Class",
        "currency": "Ccy",
    }
    display_df = display_df.rename(columns=rename)

    for col in ["P/E", "Fwd P/E", "P/B", "Div Yield %", "ROE %", "D/E"]:
        if col in display_df.columns:
            # to_numeric first: a column that's a mix of floats and Python None (rather
            # than NaN) stays object dtype, and .round() on an object Series calls
            # round() on each raw value -- which throws on None. Coercing to numeric
            # turns None into NaN, which .round() handles fine.
            display_df[col] = pd.to_numeric(display_df[col], errors="coerce").round(2)
    if "Market Cap" in display_df.columns:
        # Most instruments here are GBP-listed (LSE), but commodity futures and
        # some funds report in USD/EUR -- use each row's own currency rather
        # than assuming £ for everything.
        ccy_col = display_df["Ccy"] if "Ccy" in display_df.columns else None

        def _fmt_cap(row_idx):
            """Format one row's market cap as e.g. "£1.2B" or "£350M", using that row's own currency symbol."""
            x = display_df.loc[row_idx, "Market Cap"]
            if pd.isna(x):
                return None
            symbol = _CURRENCY_SYMBOLS.get(ccy_col.loc[row_idx], "") if ccy_col is not None else "£"
            return f"{symbol}{x/1e9:.1f}B" if x >= 1e9 else f"{symbol}{x/1e6:.0f}M"

        display_df["Market Cap"] = [_fmt_cap(i) for i in display_df.index]
    return display_df


# --- Trailing returns, computed from the long-term price history store ---

RETURN_WINDOWS = {"1m": 21, "3m": 63, "6m": 126, "1y": 252}  # approx trading days


def trailing_returns(tickers: list = None) -> pd.DataFrame:
    """Percentage price change over 1, 3, 6 and 12 months, from the stored price history.

    One row per ticker (all stored tickers when `tickers` is None) with columns return_1m,
    return_3m, return_6m and return_1y. A window is None if there are not enough stored
    trading days to cover it. Windows are counted in trading days (see RETURN_WINDOWS).
    """
    tickers = tickers or storage.all_price_tickers()
    rows = []
    for ticker in tickers:
        hist = storage.price_history(ticker)["close"].dropna()
        if hist.empty:
            continue
        row = {"ticker": ticker}
        latest_price = hist.iloc[-1]
        for label, days in RETURN_WINDOWS.items():
            if len(hist) > days:
                past_price = hist.iloc[-days - 1]
                row[f"return_{label}"] = round((latest_price / past_price - 1) * 100, 2)
            else:
                row[f"return_{label}"] = None
        rows.append(row)
    return pd.DataFrame(rows)


def with_trailing_returns(df: pd.DataFrame) -> pd.DataFrame:
    """Left-merge trailing returns onto a fundamentals dataframe by ticker."""
    returns = trailing_returns(df["ticker"].tolist() if "ticker" in df.columns else None)
    if returns.empty:
        return df
    return df.merge(returns, on="ticker", how="left")
