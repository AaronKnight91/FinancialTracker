"""
Live smoke tests: the only tests that touch the real internet.

    pytest -m live          # run them (a minute or so)

Everything else in the suite uses fakes, so it can't notice Yahoo, the Bank of
England, the ONS or Wikipedia changing their formats. These check that each
source still returns data in the shape the code expects. A failure here usually
means the source changed (or is down), not that your code is wrong. They are
skipped in normal runs and run weekly in CI (.github/workflows/ci.yml).
"""
import datetime as dt

import pytest
import requests

pytestmark = pytest.mark.live

HOSTS = {"yahoo": "https://query1.finance.yahoo.com", "boe": "https://www.bankofengland.co.uk",
         "ons": "https://www.ons.gov.uk", "wikipedia": "https://en.wikipedia.org"}


def require(site):
    """Skip (not fail) when the machine can't reach the site at all: that's no internet, not a
    format change. Anything else that goes wrong after the site answers is a real failure."""
    try:
        requests.get(HOSTS[site], timeout=10)
    except requests.exceptions.ConnectionError as exc:
        pytest.skip(f"{site} unreachable from here: {type(exc).__name__}")
    except requests.exceptions.Timeout:
        pytest.skip(f"{site} timed out")


def test_yahoo_prices_and_fundamentals():
    require("yahoo")
    import data.fetchers as fetchers
    fundamentals, hist = fetchers._fetch_yfinance("VOD.L")
    assert not hist.empty, "no price history returned"
    assert {"Close", "Volume"} <= set(hist.columns)
    assert hist["Close"].iloc[-1] > 0
    # .L tickers are quoted in pence; the code's pence handling depends on this label.
    assert fundamentals["currency"] in ("GBp", "GBX", "GBP")
    assert any(fundamentals.get(k) for k in ("market_cap", "trailing_pe", "dividend_yield"))


def test_yahoo_dividend_history():
    require("yahoo")
    import data.dividends as dividends
    records = dividends.fetch_dividends_yfinance("VOD.L")
    assert len(records) >= 10
    assert all(r["amount"] > 0 and len(r["date"]) == 10 for r in records)


def test_yahoo_fx_rate():
    require("yahoo")
    import data.fetchers as fetchers
    _, hist = fetchers._fetch_yfinance("GBPUSD=X")
    assert 0.5 < hist["Close"].iloc[-1] < 3


def test_boe_bank_rate():
    require("boe")
    import data.macro as macro
    df = macro.fetch_boe_bank_rate(start_date="01/Jan/2020", use_cache=False)
    assert list(df.columns)[:2] == ["date", "value"]
    assert len(df) >= 5
    assert 0 <= df["value"].iloc[-1] < 20
    assert df["date"].is_monotonic_increasing


def test_boe_gilt_yield():
    require("boe")
    import data.macro as macro
    df = macro.fetch_boe_gilt_yield(start_date="01/Jan/2024", use_cache=False)
    assert len(df) > 100
    assert 0 < df["value"].iloc[-1] < 15
    assert (dt.datetime.now() - df["date"].iloc[-1].to_pydatetime()).days < 30


def test_ons_cpi():
    require("ons")
    import data.macro as macro
    df = macro.fetch_ons_inflation("cpi", use_cache=False)
    assert len(df) > 100
    assert -5 < df["value"].iloc[-1] < 30
    assert (dt.datetime.now() - df["date"].iloc[-1].to_pydatetime()).days < 150


def test_wikipedia_ftse_100_constituents():
    require("wikipedia")
    import data.universe as universe
    tickers, membership = universe.fetch_ftse_universe(include_250=False, use_cache=False)
    assert 90 <= len(tickers) <= 110
    assert all(t.endswith(".L") for t in tickers)
    assert "AZN.L" in tickers
    assert set(membership.values()) == {"FTSE 100"}


def test_end_to_end_fetch_ticker_writes_database(tmp_path):
    require("yahoo")
    import data.fetchers as fetchers
    import data.storage as storage
    record = fetchers.fetch_ticker("VOD.L", "Vodafone", "2026-01-01", use_cache=False, pause=0)
    assert record["currency"]
    assert not storage.price_history("VOD.L").empty
