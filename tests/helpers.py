"""Shared builders for the test suite. Nothing here touches the network."""
import itertools

import pandas as pd

import data.portfolio as portfolio
import data.storage as storage

_order_ids = itertools.count(1)


def add_prices(ticker: str, closes, end: str = "2026-11-27") -> pd.DatetimeIndex:
    """Store one daily close per value in `closes`, ending on `end`."""
    storage.init_db()
    idx = pd.date_range(end=end, periods=len(closes), freq="D")
    closes = list(closes)
    df = pd.DataFrame(
        {"Open": closes, "High": closes, "Low": closes, "Close": closes, "Volume": [1000] * len(closes)},
        index=idx,
    )
    storage.save_prices(ticker, df)
    return idx


def ft_order(ticker, qty, amount, side="BUY", ts="2025-01-02T10:00:00.000Z", title=None):
    """A Freetrade BUY/SELL order row (one dict per CSV row) with the columns the importer expects."""
    row = {c: "" for c in portfolio.FREETRADE_COLUMNS}
    row.update({
        "Title": title or ticker, "Type": "ORDER", "Timestamp": ts, "Account Currency": "GBP",
        "Total Amount": str(amount), "Buy / Sell": side, "Ticker": ticker, "Quantity": str(qty),
        "Order ID": f"ord-{next(_order_ids)}",
    })
    return row


def ft_dividend(ticker, amount, ts, special=False, title=None):
    """A Freetrade dividend row, or a special-dividend row when `special` is true."""
    row = {c: "" for c in portfolio.FREETRADE_COLUMNS}
    row.update({
        "Title": title or ticker, "Type": "SPECIAL_DIVIDEND" if special else "DIVIDEND",
        "Timestamp": ts, "Account Currency": "GBP", "Ticker": ticker,
        "Dividend Net Distribution Amount": str(amount),
    })
    return row


def write_ft_csv(path, rows):
    """Write rows to a CSV in Freetrade's export layout and return the path as a string."""
    pd.DataFrame(rows, columns=portfolio.FREETRADE_COLUMNS).to_csv(path, index=False)
    return str(path)


def seed_portfolio(tmp_path, name, rows, ratios=None, run_date="2026-11-27", filename="export.csv"):
    """Import `rows` (ft_order/ft_dividend dicts) through the real import path.
    `ratios` maps yahoo ticker -> dict of ratios-table fields (e.g. currency)."""
    csv = write_ft_csv(tmp_path / filename, rows)
    portfolio.import_transactions(name, [csv])
    if ratios:
        portfolio.save_portfolio_ratios(
            name, [{"ticker": t, "run_date": run_date, **fields} for t, fields in ratios.items()]
        )
    return csv


class FakeTicker:
    """Stand-in for yfinance.Ticker. Pass attributes as kwargs; a value that is
    an Exception is raised on access, a missing attribute raises AttributeError
    (like an old yfinance version lacking the attribute)."""

    def __init__(self, **attrs):
        self._attrs = attrs

    def __getattr__(self, name):
        """Return the fake value set for an attribute, raising it if the value is an exception."""
        if name.startswith("_") or name not in self._attrs:
            raise AttributeError(name)
        value = self._attrs[name]
        if isinstance(value, BaseException):
            raise value
        return value


class FakeResponse:
    """A minimal stand-in for requests.Response: status code, JSON body and text."""
    def __init__(self, text="", json_data=None, status=200):
        self.text = text
        self._json = json_data
        self.status_code = status

    def json(self):
        """The prepared JSON body."""
        if isinstance(self._json, BaseException):
            raise self._json
        return self._json

    def raise_for_status(self):
        """Raise an HTTPError for 4xx/5xx status codes, like the real thing."""
        if self.status_code >= 400:
            import requests
            resp = requests.Response()
            resp.status_code = self.status_code
            raise requests.exceptions.HTTPError(f"{self.status_code}", response=resp)


def price_frame(closes, end="2026-11-27"):
    """A yfinance-style daily price frame (Open/High/Low/Close/Volume) ending on `end`, one row per close."""
    idx = pd.date_range(end=end, periods=len(closes), freq="D")
    closes = list(closes)
    return pd.DataFrame({"Open": closes, "High": closes, "Low": closes, "Close": closes,
                         "Volume": [1] * len(closes)}, index=idx)
