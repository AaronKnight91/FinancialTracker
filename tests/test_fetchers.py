"""data/fetchers.py: yfinance and FMP fetching with the cache and the history database, all faked."""
import pytest

import data.cache as cache
import data.fetchers as fetchers
import data.storage as storage
from tests.helpers import FakeResponse, FakeTicker, price_frame

INFO = {"currency": "GBp", "marketCap": 2e9, "trailingPE": 12.0, "forwardPE": 11.0, "priceToBook": 1.4,
        "dividendYield": 0.04, "fiftyTwoWeekHigh": 120.0, "fiftyTwoWeekLow": 80.0, "beta": 0.9,
        "debtToEquity": 55.0, "returnOnEquity": 0.18, "profitMargins": 0.11}


def _yf(monkeypatch, info=INFO, hist=None):
    """Replace yfinance.Ticker with a fake that returns the given info and price history."""
    hist = price_frame([100, 101, 102]) if hist is None else hist
    t = FakeTicker(history=lambda **kw: hist, info=info)
    monkeypatch.setattr(fetchers.yf, "Ticker", lambda s: t)
    return t


class TestFetchYfinance:
    """Reading prices and fundamentals from yfinance and mapping them to our field names."""
    def test_maps_info_keys_to_our_field_names(self, monkeypatch):
        _yf(monkeypatch)
        f, hist = fetchers._fetch_yfinance("X.L")
        assert f == {
            "currency": "GBp", "market_cap": 2e9, "trailing_pe": 12.0, "forward_pe": 11.0, "price_to_book": 1.4,
            "dividend_yield": 0.04, "fifty_two_week_high": 120.0, "fifty_two_week_low": 80.0, "beta": 0.9,
            "debt_to_equity": 55.0, "return_on_equity": 0.18, "profit_margin": 0.11,
        }
        assert len(hist) == 3

    def test_info_failure_still_returns_prices_with_blank_fundamentals(self, monkeypatch, capsys):
        _yf(monkeypatch, info=RuntimeError("rate limited"))
        f, hist = fetchers._fetch_yfinance("X.L")
        assert all(v is None for v in f.values()) and len(hist) == 3
        assert ".info failed" in capsys.readouterr().out

    def test_info_none_is_treated_as_empty(self, monkeypatch):
        _yf(monkeypatch, info=None)
        assert fetchers._fetch_yfinance("X.L")[0]["market_cap"] is None

    def test_history_requested_with_configured_period_unadjusted(self, monkeypatch):
        seen = {}
        t = FakeTicker(history=lambda **kw: seen.update(kw) or price_frame([1]), info={})
        monkeypatch.setattr(fetchers.yf, "Ticker", lambda s: t)
        fetchers._fetch_yfinance("X.L")
        assert seen == {"period": fetchers.PRICE_HISTORY_PERIOD, "auto_adjust": False}


class TestFmpFallback:
    """Filling gaps in the fundamentals from FMP, only when a key is configured."""
    def test_no_key_or_nothing_missing_means_no_request(self, monkeypatch):
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: pytest.fail("no request expected"))
        assert fetchers._fetch_fmp_fallback("X.L", ["market_cap"]) == {}
        monkeypatch.setattr(fetchers, "FMP_API_KEY", "k")
        assert fetchers._fetch_fmp_fallback("X.L", []) == {}

    def test_fills_only_the_missing_fields_it_knows(self, monkeypatch):
        monkeypatch.setattr(fetchers, "FMP_API_KEY", "k")
        row = {"marketCap": 5e8, "pe": 9.0, "yearHigh": 50.0, "yearLow": 30.0}
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: FakeResponse(json_data=[row]))
        out = fetchers._fetch_fmp_fallback("X.L", ["market_cap", "trailing_pe", "beta"])
        assert out == {"market_cap": 5e8, "trailing_pe": 9.0}     # beta isn't in FMP's quote mapping

    def test_empty_response_and_none_values(self, monkeypatch):
        monkeypatch.setattr(fetchers, "FMP_API_KEY", "k")
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: FakeResponse(json_data=[]))
        assert fetchers._fetch_fmp_fallback("X.L", ["market_cap"]) == {}
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: FakeResponse(json_data=[{"marketCap": None}]))
        assert fetchers._fetch_fmp_fallback("X.L", ["market_cap"]) == {}

    def test_failure_is_swallowed(self, monkeypatch, capsys):
        monkeypatch.setattr(fetchers, "FMP_API_KEY", "k")
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: FakeResponse(status=500))
        assert fetchers._fetch_fmp_fallback("X.L", ["market_cap"]) == {}
        assert "FMP fallback failed" in capsys.readouterr().out


class TestFetchTicker:
    """The full per-ticker fetch: cache, database writes and the FMP fallback."""
    def test_fresh_fetch_stores_prices_snapshot_and_caches(self, monkeypatch):
        _yf(monkeypatch)
        rec = fetchers.fetch_ticker("VOD.L", "Vodafone", "2026-11-27")
        assert rec["ticker"] == "VOD.L" and rec["name"] == "Vodafone" and rec["source"] == "yfinance"
        assert rec["asset_class"] == "company" and rec["market_cap"] == 2e9
        assert len(storage.price_history("VOD.L")) == 3
        snap = storage.latest_snapshot().iloc[0]
        assert snap["ticker"] == "VOD.L" and snap["run_date"] == "2026-11-27" and snap["trailing_pe"] == 12.0
        assert cache.get("VOD.L")["market_cap"] == 2e9

    def test_second_call_is_served_from_cache_but_still_snapshots(self, monkeypatch):
        _yf(monkeypatch)
        fetchers.fetch_ticker("VOD.L", "Vodafone", "2026-11-26")
        monkeypatch.setattr(fetchers.yf, "Ticker", lambda s: pytest.fail("cache should have been used"))
        rec = fetchers.fetch_ticker("VOD.L", "Vodafone", "2026-11-27")
        assert rec["run_date"] == "2026-11-27" and rec["market_cap"] == 2e9
        assert sorted(storage.latest_snapshot()["run_date"]) == ["2026-11-27"]

    def test_use_cache_false_refetches(self, monkeypatch):
        calls = []
        t = FakeTicker(history=lambda **kw: calls.append(1) or price_frame([1]), info=INFO)
        monkeypatch.setattr(fetchers.yf, "Ticker", lambda s: t)
        fetchers.fetch_ticker("VOD.L", "V", "2026-11-27")
        fetchers.fetch_ticker("VOD.L", "V", "2026-11-27", use_cache=False)
        assert len(calls) == 2

    def test_fmp_fills_gaps_and_marks_source(self, monkeypatch):
        _yf(monkeypatch, info={**INFO, "marketCap": None})
        monkeypatch.setattr(fetchers, "FMP_API_KEY", "k")
        monkeypatch.setattr(fetchers.requests, "get", lambda *a, **k: FakeResponse(json_data=[{"marketCap": 7e8}]))
        rec = fetchers.fetch_ticker("VOD.L", "V", "2026-11-27")
        assert rec["market_cap"] == 7e8 and rec["source"] == "yfinance+fmp"

    def test_gaps_without_fmp_key_keep_plain_source(self, monkeypatch):
        _yf(monkeypatch, info={**INFO, "marketCap": None})
        rec = fetchers.fetch_ticker("VOD.L", "V", "2026-11-27")
        assert rec["market_cap"] is None and rec["source"] == "yfinance"

    def test_unknown_ticker_gets_unknown_asset_class(self, monkeypatch):
        _yf(monkeypatch)
        assert fetchers.fetch_ticker("ZZZ.L", "Z", "2026-11-27")["asset_class"] == "unknown"


class TestWatchlistFundamentals:
    """Fetching a whole watchlist, where one failing ticker must not stop the rest."""
    def test_one_record_per_ticker_in_order(self, monkeypatch):
        _yf(monkeypatch)
        recs = fetchers.get_watchlist_fundamentals({"VOD.L": "Vodafone", "BP.L": "BP"})
        assert [r["ticker"] for r in recs] == ["VOD.L", "BP.L"]

    def test_failure_on_one_ticker_does_not_stop_the_rest(self, monkeypatch, capsys):
        def factory(sym):
            if sym == "BAD.L":
                raise RuntimeError("bad ticker")
            return FakeTicker(history=lambda **kw: price_frame([1]), info=INFO)
        monkeypatch.setattr(fetchers.yf, "Ticker", factory)
        recs = fetchers.get_watchlist_fundamentals({"BAD.L": "Bad", "VOD.L": "Vodafone"})
        assert recs[0] == {"ticker": "BAD.L", "name": None}
        assert recs[1]["name"] == "Vodafone"
        assert "failed on BAD.L" in capsys.readouterr().out

    def test_empty_watchlist(self):
        assert fetchers.get_watchlist_fundamentals({}) == []

    def test_initialises_the_database(self, monkeypatch):
        _yf(monkeypatch)
        fetchers.get_watchlist_fundamentals({"VOD.L": "V"})
        assert not storage.latest_snapshot().empty
