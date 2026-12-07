"""data/dividends.py: fetching, merging, caching and summarising dividend history."""
import datetime as dt

import pandas as pd
import pytest

import data.cache as cache
import data.dividends as dividends
from tests.helpers import FakeResponse, FakeTicker


def _series(pairs):
    """A pandas Series of dividends from (date, amount) pairs, like yfinance's `.dividends`."""
    return pd.Series([v for _, v in pairs], index=pd.to_datetime([d for d, _ in pairs]))


def _recs(years, source="yfinance"):
    """Dividend records, one per given year (paid 1 June), as the fetchers return them."""
    return [{"date": f"{y}-06-01", "amount": 1.0, "source": source} for y in years]


class TestYfinanceFetch:
    """Reading dividend history from yfinance, including failures."""
    def test_converts_series_to_records(self, monkeypatch):
        t = FakeTicker(dividends=_series([("2024-03-01", 0.5), ("2025-03-01", 0.6)]))
        monkeypatch.setattr(dividends.yf, "Ticker", lambda s: t)
        assert dividends.fetch_dividends_yfinance("X.L") == [
            {"date": "2024-03-01", "amount": 0.5, "source": "yfinance"},
            {"date": "2025-03-01", "amount": 0.6, "source": "yfinance"},
        ]

    @pytest.mark.parametrize("value", [pd.Series([], dtype=float), None])
    def test_empty_or_none(self, monkeypatch, value):
        monkeypatch.setattr(dividends.yf, "Ticker", lambda s: FakeTicker(dividends=value))
        assert dividends.fetch_dividends_yfinance("X.L") == []

    def test_exception_is_swallowed_with_warning(self, monkeypatch, capsys):
        monkeypatch.setattr(dividends.yf, "Ticker", lambda s: FakeTicker(dividends=RuntimeError("down")))
        assert dividends.fetch_dividends_yfinance("X.L") == []
        assert "unavailable" in capsys.readouterr().out


class TestFmpFetch:
    """Reading dividend history from Financial Modeling Prep (needs an API key)."""
    def test_no_key_means_no_request(self, monkeypatch):
        monkeypatch.setattr(dividends.requests, "get", lambda *a, **k: pytest.fail("must not call FMP"))
        assert dividends.fetch_dividends_fmp("X.L") == []

    def test_parses_sorts_and_prefers_adjusted(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        payload = {"historical": [
            {"date": "2025-01-01", "adjDividend": 0.9, "dividend": 1.0},
            {"date": "2023-01-01", "dividend": 0.5},
            {"date": None, "dividend": 3.0},
            {"date": "2024-01-01"},
        ]}
        monkeypatch.setattr(dividends.requests, "get", lambda *a, **k: FakeResponse(json_data=payload))
        out = dividends.fetch_dividends_fmp("X.L")
        assert [(r["date"], r["amount"]) for r in out] == [("2023-01-01", 0.5), ("2025-01-01", 0.9)]
        assert all(r["source"] == "fmp" for r in out)

    def test_http_error_and_odd_payload(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        monkeypatch.setattr(dividends.requests, "get", lambda *a, **k: FakeResponse(status=500))
        assert dividends.fetch_dividends_fmp("X.L") == []
        monkeypatch.setattr(dividends.requests, "get", lambda *a, **k: FakeResponse(json_data=["unexpected"]))
        assert dividends.fetch_dividends_fmp("X.L") == []


class TestGetDividendHistory:
    """Choosing between yfinance and FMP, plus caching of the result."""
    def test_long_yfinance_history_never_calls_fmp(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: _recs(range(2015, 2025)))
        monkeypatch.setattr(dividends, "fetch_dividends_fmp", lambda t: pytest.fail("not needed"))
        assert len(dividends.get_dividend_history("X.L")) == 10

    def test_short_history_uses_richer_fmp(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: _recs([2023, 2024]))
        monkeypatch.setattr(dividends, "fetch_dividends_fmp", lambda t: _recs(range(2010, 2025), "fmp"))
        out = dividends.get_dividend_history("X.L")
        assert len(out) == 15 and out[0]["source"] == "fmp"

    def test_fmp_that_is_no_richer_is_ignored(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: _recs([2022, 2023, 2024]))
        monkeypatch.setattr(dividends, "fetch_dividends_fmp", lambda t: _recs([2023], "fmp"))
        assert dividends.get_dividend_history("X.L")[0]["source"] == "yfinance"

    def test_without_fmp_key_yfinance_is_all_there_is(self, monkeypatch):
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: _recs([2024]))
        assert len(dividends.get_dividend_history("X.L")) == 1

    def test_result_is_cached_including_empty(self, monkeypatch):
        calls = []
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: calls.append(t) or [])
        dividends.get_dividend_history("X.L")
        dividends.get_dividend_history("X.L")
        assert calls == ["X.L"]
        assert cache.get("dividends:X.L") == []

    def test_use_cache_false_bypasses_and_doesnt_write(self, monkeypatch):
        calls = []
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: calls.append(t) or _recs([2024]))
        dividends.get_dividend_history("X.L", use_cache=False)
        dividends.get_dividend_history("X.L", use_cache=False)
        assert len(calls) == 2 and cache.get("dividends:X.L") is None

    def test_min_years_is_configurable(self, monkeypatch):
        monkeypatch.setattr(dividends, "FMP_API_KEY", "k")
        monkeypatch.setattr(dividends, "fetch_dividends_yfinance", lambda t: _recs([2023, 2024]))
        monkeypatch.setattr(dividends, "fetch_dividends_fmp", lambda t: pytest.fail("min_years=2 is satisfied"))
        dividends.get_dividend_history("X.L", min_years=2)


class TestSummarize:
    """Summary figures: distinct years, trailing-12-month total, latest payment."""
    def test_empty(self):
        assert dividends.summarize([]) == {"dividend_years_count": 0, "ttm_dividend": None,
                                           "last_dividend_date": None, "last_dividend_amount": None}

    def test_ttm_counts_only_the_last_365_days(self):
        today = dt.date.today()
        recs = [
            {"date": (today - dt.timedelta(days=400)).isoformat(), "amount": 5.0},
            {"date": (today - dt.timedelta(days=200)).isoformat(), "amount": 1.0},
            {"date": (today - dt.timedelta(days=20)).isoformat(), "amount": 2.0},
        ]
        s = dividends.summarize(recs)
        assert s["ttm_dividend"] == 3.0
        assert s["last_dividend_amount"] == 2.0
        assert s["last_dividend_date"] == recs[2]["date"]

    def test_year_count_is_distinct_years(self):
        recs = [{"date": "2023-03-01", "amount": 1}, {"date": "2023-09-01", "amount": 1},
                {"date": "2020-03-01", "amount": 1}]
        assert dividends.summarize(recs)["dividend_years_count"] == 2

    def test_old_payments_only_gives_none_ttm(self):
        assert dividends.summarize([{"date": "2001-01-01", "amount": 1.0}])["ttm_dividend"] is None

    def test_latest_is_chosen_by_date_not_position(self):
        recs = [{"date": "2025-01-01", "amount": 9.0}, {"date": "2020-01-01", "amount": 1.0}]
        assert dividends.summarize(recs)["last_dividend_amount"] == 9.0


def test_ttm_window_includes_a_payment_exactly_365_days_ago():
    today = dt.date.today()
    on_boundary = {"date": (today - dt.timedelta(days=365)).isoformat(), "amount": 2.0}
    just_outside = {"date": (today - dt.timedelta(days=366)).isoformat(), "amount": 9.0}
    assert dividends.summarize([on_boundary, just_outside])["ttm_dividend"] == 2.0
