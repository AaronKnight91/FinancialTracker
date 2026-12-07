"""data/storage.py: the SQLite history store (prices, snapshots, dividends, macro indicators)."""
import sqlite3
from contextlib import closing

import numpy as np
import pandas as pd
import pytest

import data.storage as storage
from tests.helpers import add_prices, price_frame


def test_init_db_is_idempotent_and_creates_all_tables():
    storage.init_db()
    storage.init_db()
    with closing(sqlite3.connect(storage.HISTORY_DB_PATH)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"prices", "snapshots", "dividends", "macro_indicators"} <= tables


class TestPrices:
    """Storing and reading daily prices."""
    def test_roundtrip(self):
        storage.init_db()
        storage.save_prices("X.L", price_frame([1.0, 2.0, 3.0]))
        h = storage.price_history("X.L")
        assert h["close"].tolist() == [1.0, 2.0, 3.0]
        assert isinstance(h.index, pd.DatetimeIndex) and h.index.is_monotonic_increasing

    def test_same_date_is_upserted_not_duplicated(self):
        add_prices("X.L", [1.0, 2.0])
        add_prices("X.L", [1.0, 9.0])
        h = storage.price_history("X.L")
        assert len(h) == 2 and h["close"].iloc[-1] == 9.0

    def test_nan_stored_as_null(self):
        storage.init_db()
        df = price_frame([1.0, np.nan, 3.0])
        storage.save_prices("X.L", df)
        assert storage.price_history("X.L")["close"].isna().sum() == 1

    @pytest.mark.parametrize("empty", [None, pd.DataFrame()])
    def test_empty_save_is_a_noop(self, empty):
        storage.init_db()
        storage.save_prices("X.L", empty)
        assert storage.price_history("X.L").empty

    def test_tickers_are_separate(self):
        add_prices("A.L", [1.0])
        add_prices("B.L", [2.0])
        assert storage.price_history("A.L")["close"].tolist() == [1.0]
        assert sorted(storage.all_price_tickers()) == ["A.L", "B.L"]

    def test_unknown_ticker_gives_empty_frame(self):
        storage.init_db()
        assert storage.price_history("NOPE.L").empty


class TestSnapshots:
    """Dated fundamentals snapshots and the Graham result stored on them."""
    def test_latest_snapshot_picks_newest_per_ticker(self):
        storage.init_db()
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-10-01", "name": "A", "trailing_pe": 10.0})
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-01", "name": "A", "trailing_pe": 12.0})
        storage.save_snapshot({"ticker": "B.L", "run_date": "2026-09-01", "name": "B", "trailing_pe": 5.0})
        latest = storage.latest_snapshot().set_index("ticker")
        assert latest.loc["A.L", "trailing_pe"] == 12.0
        assert latest.loc["B.L", "run_date"] == "2026-09-01"
        assert len(latest) == 2

    def test_same_ticker_and_date_replaces(self):
        storage.init_db()
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-01", "trailing_pe": 1.0})
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-01", "trailing_pe": 2.0})
        assert storage.latest_snapshot()["trailing_pe"].tolist() == [2.0]

    def test_graham_result_updates_existing_row(self):
        storage.init_db()
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-01"})
        storage.save_graham_result("A.L", "2026-11-01", "7/8", False)
        row = storage.latest_snapshot().iloc[0]
        assert row["graham_score"] == "7/8" and row["passes_graham"] == 0

    def test_graham_result_none_verdict_is_null(self):
        storage.init_db()
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-01"})
        storage.save_graham_result("A.L", "2026-11-01", "2/3", None)
        assert pd.isna(storage.latest_snapshot().iloc[0]["passes_graham"])

    def test_graham_result_for_missing_row_is_harmless(self):
        storage.save_graham_result("GHOST.L", "2026-11-01", "1/1", True)
        assert storage.latest_snapshot().empty


class TestDividends:
    """Storing dividend payments."""
    def test_roundtrip_sorted_and_upserted(self):
        storage.init_db()
        storage.save_dividends("A.L", [{"date": "2025-06-01", "amount": 2.0, "source": "yfinance"},
                                       {"date": "2024-06-01", "amount": 1.0, "source": "yfinance"}])
        storage.save_dividends("A.L", [{"date": "2024-06-01", "amount": 1.5}])
        h = storage.dividend_history("A.L")
        assert h["ex_date"].tolist() == ["2024-06-01", "2025-06-01"]
        assert h["amount"].tolist() == [1.5, 2.0]

    def test_empty_records_noop(self):
        storage.init_db()
        storage.save_dividends("A.L", [])
        assert storage.dividend_history("A.L").empty


class TestMacro:
    """Storing macro indicator history."""
    def _series(self, rows):
        """A date/value frame for the given (date, value) rows."""
        return pd.DataFrame(rows, columns=["date", "value"])

    def test_save_latest_history_roundtrip(self):
        storage.save_macro_series("cpi", self._series([("2026-09-01", 3.0), ("2026-10-01", 3.4)]), source="ONS")
        assert storage.latest_macro_value("cpi") == {"date": "2026-10-01", "value": 3.4}
        h = storage.macro_history("cpi")
        assert h["value"].tolist() == [3.0, 3.4] and set(h["source"]) == {"ONS"}

    def test_resaving_upserts_rather_than_wipes(self):
        storage.save_macro_series("cpi", self._series([("2026-09-01", 3.0)]))
        storage.save_macro_series("cpi", self._series([("2026-09-01", 3.1), ("2026-10-01", 3.2)]))
        h = storage.macro_history("cpi")
        assert h["value"].tolist() == [3.1, 3.2]

    def test_nan_value_stored_as_null(self):
        storage.save_macro_series("cpi", self._series([("2026-09-01", np.nan)]))
        assert pd.isna(storage.latest_macro_value("cpi")["value"])

    def test_unknown_indicator(self):
        assert storage.latest_macro_value("nope") is None
        assert storage.macro_history("nope").empty

    @pytest.mark.parametrize("empty", [None, pd.DataFrame(columns=["date", "value"])])
    def test_empty_series_is_noop(self, empty):
        storage.save_macro_series("cpi", empty)
        assert storage.all_macro_indicators() == []

    def test_all_macro_indicators(self):
        storage.save_macro_series("a", self._series([("2026-01-01", 1.0)]))
        storage.save_macro_series("b", self._series([("2026-01-01", 1.0)]))
        assert sorted(storage.all_macro_indicators()) == ["a", "b"]


class TestFreshDatabaseReadsDontCrash:
    """Reading before anything has been written (e.g. --allocation right after
    --import-portfolio on a brand new install) should give empty results."""

    def test_price_history(self):
        assert storage.price_history("X.L").empty

    def test_all_price_tickers(self):
        assert storage.all_price_tickers() == []

    def test_latest_snapshot(self):
        assert storage.latest_snapshot().empty

    def test_dividend_history(self):
        assert storage.dividend_history("X.L").empty
