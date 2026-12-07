"""analysis/ratios.py: building the fundamentals frame, sorting, screening, display and trailing returns."""
import numpy as np
import pandas as pd
import pytest

import analysis.ratios as ratios
from tests.helpers import add_prices


def _records():
    """Three fundamentals records: a cheap GBp stock, a dearer USD one and one with no data at all."""
    return [
        {"ticker": "A.L", "name": "A", "trailing_pe": 10, "price_to_book": 1.0, "dividend_yield": 0.05,
         "return_on_equity": 0.20, "profit_margin": 0.1, "market_cap": 2.5e9, "currency": "GBp"},
        {"ticker": "B.L", "name": "B", "trailing_pe": 20, "price_to_book": 3.0, "dividend_yield": 0.01,
         "return_on_equity": 0.05, "profit_margin": 0.02, "market_cap": 5e8, "currency": "USD"},
        {"ticker": "C.L", "name": "C", "trailing_pe": None, "price_to_book": None, "dividend_yield": None,
         "return_on_equity": None, "profit_margin": None, "market_cap": None, "currency": "GBP"},
    ]


class TestBuildDataFrame:
    """Building the numeric frame from raw records."""
    def test_adds_percent_columns(self):
        df = ratios.build_dataframe(_records())
        assert df.loc[0, "dividend_yield_pct"] == pytest.approx(5.0)
        assert df.loc[0, "return_on_equity_pct"] == pytest.approx(20.0)
        assert df.loc[0, "profit_margin_pct"] == pytest.approx(10.0)

    def test_coerces_junk_strings_to_nan(self):
        recs = [{"ticker": "X.L", "trailing_pe": "Infinity", "price_to_book": "n/a", "dividend_yield": "0.03"}]
        df = ratios.build_dataframe(recs)
        # the string "Infinity" is valid for to_numeric (inf) -- must not blow up downstream
        assert np.isinf(df.loc[0, "trailing_pe"])
        assert pd.isna(df.loc[0, "price_to_book"])
        assert df.loc[0, "dividend_yield"] == pytest.approx(0.03)
        assert df["dividend_yield"].dtype.kind == "f"

    def test_missing_columns_are_tolerated(self):
        df = ratios.build_dataframe([{"ticker": "X.L"}])
        assert list(df.columns) == ["ticker"]

    def test_none_values_become_nan(self):
        df = ratios.build_dataframe(_records())
        assert pd.isna(df.loc[2, "trailing_pe"])


class TestSort:
    """Sorting by each supported column, with missing values last."""
    def test_pe_ascending_with_nan_last(self):
        out = ratios.sort_dataframe(ratios.build_dataframe(_records()), "pe")
        assert out["ticker"].tolist() == ["A.L", "B.L", "C.L"]

    def test_div_yield_descending(self):
        out = ratios.sort_dataframe(ratios.build_dataframe(_records()), "div_yield")
        assert out["ticker"].tolist()[:2] == ["A.L", "B.L"]
        assert out["ticker"].tolist()[-1] == "C.L"

    def test_market_cap_descending(self):
        out = ratios.sort_dataframe(ratios.build_dataframe(_records()), "market_cap")
        assert out["ticker"].tolist() == ["A.L", "B.L", "C.L"]

    def test_unknown_sort_key_returns_input_unchanged(self):
        df = ratios.build_dataframe(_records())
        assert ratios.sort_dataframe(df, "nonsense").equals(df)

    def test_raw_column_name_is_accepted(self):
        out = ratios.sort_dataframe(ratios.build_dataframe(_records()), "price_to_book")
        assert out["ticker"].iloc[0] == "A.L"

    def test_index_is_reset(self):
        out = ratios.sort_dataframe(ratios.build_dataframe(_records()), "pe")
        assert out.index.tolist() == [0, 1, 2]


class TestScreen:
    """The --screen filters in human units (percent) and how they combine."""
    def setup_method(self):
        """Build the standard frame used by every screening test."""
        self.df = ratios.build_dataframe(_records())

    def test_max_pe_excludes_nan_and_high(self):
        assert ratios.screen(self.df, max_pe=15)["ticker"].tolist() == ["A.L"]

    def test_max_pe_boundary_inclusive(self):
        assert ratios.screen(self.df, max_pe=20)["ticker"].tolist() == ["A.L", "B.L"]

    def test_min_dividend_yield_in_percent_units(self):
        assert ratios.screen(self.df, min_dividend_yield=3)["ticker"].tolist() == ["A.L"]
        assert ratios.screen(self.df, min_dividend_yield=1)["ticker"].tolist() == ["A.L", "B.L"]

    def test_max_pb_and_min_roe(self):
        assert ratios.screen(self.df, max_pb=1.5)["ticker"].tolist() == ["A.L"]
        assert ratios.screen(self.df, min_roe=10)["ticker"].tolist() == ["A.L"]

    def test_filters_combine(self):
        assert ratios.screen(self.df, max_pe=25, min_dividend_yield=3, min_roe=10)["ticker"].tolist() == ["A.L"]
        assert ratios.screen(self.df, max_pe=15, min_dividend_yield=6).empty

    def test_no_filters_returns_everything_including_nan_rows(self):
        assert len(ratios.screen(self.df)) == 3

    def test_missing_column_skips_that_filter(self):
        df = self.df.drop(columns=["trailing_pe"])
        assert len(ratios.screen(df, max_pe=1)) == 3

    def test_does_not_mutate_input(self):
        before = self.df.copy()
        ratios.screen(self.df, max_pe=5)
        assert self.df.equals(before)


class TestFormatForDisplay:
    """The console table: renamed columns, rounded numbers, currency-aware market caps."""
    def test_market_cap_uses_each_rows_currency_and_scale(self):
        df = ratios.build_dataframe(_records())
        out = ratios.format_for_display(df)
        caps = out["Market Cap"].tolist()
        assert caps[:2] == ["£2.5B", "$500M"]
        assert pd.isna(caps[2])

    def test_pence_currency_displays_as_pounds(self):
        df = ratios.build_dataframe([{"ticker": "X.L", "market_cap": 3e9, "currency": "GBp"}])
        assert ratios.format_for_display(df)["Market Cap"].iloc[0] == "£3.0B"

    def test_unknown_currency_has_no_symbol(self):
        df = ratios.build_dataframe([{"ticker": "X.L", "market_cap": 2e9, "currency": "JPY"}])
        assert ratios.format_for_display(df)["Market Cap"].iloc[0] == "2.0B"

    def test_without_currency_column_assumes_pounds(self):
        df = ratios.build_dataframe([{"ticker": "X.L", "market_cap": 2e9}])
        assert ratios.format_for_display(df)["Market Cap"].iloc[0] == "£2.0B"

    def test_rounds_ratios_and_handles_none_in_object_column(self):
        df = pd.DataFrame({"ticker": ["A", "B"], "trailing_pe": [10.126, None], "debt_to_equity": [None, None]})
        out = ratios.format_for_display(df)
        assert out["P/E"].iloc[0] == 10.13
        assert pd.isna(out["P/E"].iloc[1])

    def test_columns_renamed_and_ordered(self):
        out = ratios.format_for_display(ratios.build_dataframe(_records()))
        assert list(out.columns)[:2] == ["ticker", "name"]
        assert "Div Yield %" in out.columns and "ROE %" in out.columns and "Ccy" in out.columns


class TestTrailingReturns:
    """1m/3m/6m/1y returns from stored prices."""
    def test_all_windows_computed_from_stored_history(self):
        closes = [100 + i for i in range(300)]
        add_prices("X.L", closes)
        out = ratios.trailing_returns(["X.L"]).iloc[0]
        for label, days in ratios.RETURN_WINDOWS.items():
            expected = round((closes[-1] / closes[-days - 1] - 1) * 100, 2)
            assert out[f"return_{label}"] == pytest.approx(expected)

    def test_short_history_gives_none_for_long_windows(self):
        add_prices("S.L", [100 + i for i in range(30)])
        out = ratios.trailing_returns(["S.L"]).iloc[0]
        assert out["return_1m"] is not None and not pd.isna(out["return_1m"])
        assert pd.isna(out["return_3m"]) and pd.isna(out["return_1y"])

    def test_ticker_without_prices_is_skipped(self):
        add_prices("X.L", [100] * 50)
        out = ratios.trailing_returns(["X.L", "NOPE.L"])
        assert out["ticker"].tolist() == ["X.L"]

    def test_defaults_to_every_stored_ticker(self):
        add_prices("A.L", [1] * 40)
        add_prices("B.L", [1] * 40)
        assert sorted(ratios.trailing_returns()["ticker"]) == ["A.L", "B.L"]

    def test_with_trailing_returns_merges_by_ticker(self):
        add_prices("A.L", [100 + i for i in range(60)])
        df = pd.DataFrame({"ticker": ["A.L", "Z.L"], "name": ["a", "z"]})
        out = ratios.with_trailing_returns(df)
        assert "return_1m" in out.columns
        assert pd.notna(out.loc[out["ticker"] == "A.L", "return_1m"].iloc[0])
        assert pd.isna(out.loc[out["ticker"] == "Z.L", "return_1m"].iloc[0])

    def test_with_trailing_returns_without_any_history_returns_input(self):
        df = pd.DataFrame({"ticker": ["A.L"]})
        import data.storage as storage
        storage.init_db()
        assert ratios.with_trailing_returns(df).equals(df)
