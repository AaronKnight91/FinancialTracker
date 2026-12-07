"""config.py: ticker lists have no duplicates or malformed entries, and the default watchlist is valid."""
import json
import re
from collections import Counter

import config


def test_asset_class_for_known_and_unknown():
    assert config.asset_class_for("VOD.L") == "company"
    assert config.asset_class_for("VWRL.L") == "etf"
    assert config.asset_class_for("PHAU.L") == "etc"
    assert config.asset_class_for("IGLT.L") == "gilt"
    assert config.asset_class_for("GC=F") == "commodity"
    assert config.asset_class_for("SMT.L") == "investment_trust"
    assert config.asset_class_for("^FTSE") == "index"
    assert config.asset_class_for("GBPUSD=X") == "fx"
    assert config.asset_class_for("NOPE.L") == "unknown"


def test_every_asset_class_member_is_in_all_instruments():
    for members in config.ASSET_CLASSES.values():
        for ticker in members:
            assert ticker in config.ALL_INSTRUMENTS


def test_no_ticker_is_listed_in_two_asset_classes():
    counts = Counter(t for members in config.ASSET_CLASSES.values() for t in members)
    dupes = [t for t, n in counts.items() if n > 1]
    assert dupes == []


def test_all_instruments_has_a_name_for_everything():
    assert all(isinstance(n, str) and n.strip() for n in config.ALL_INSTRUMENTS.values())


def test_ticker_formats():
    for group in (config.COMPANIES, config.ETFS, config.ETCS, config.GILTS, config.INVESTMENT_TRUSTS):
        for ticker in group:
            assert ticker.endswith(".L"), ticker
    for ticker in config.FUNDS:
        assert re.fullmatch(r"0P[0-9A-Z]+\.L", ticker), ticker
    for ticker in config.COMMODITIES:
        assert ticker.endswith("=F")
    for ticker in config.INDICES:
        assert ticker.startswith("^")
    for ticker in config.FX:
        assert ticker.endswith("=X")


def test_allocation_overrides_are_valid():
    buckets = {"stocks", "bonds", "cash", "gold"}
    for ticker, value in config.ALLOCATION_OVERRIDES.items():
        assert ticker in config.ALL_INSTRUMENTS, f"{ticker} override isn't a known instrument"
        if isinstance(value, str):
            assert value in buckets
        else:
            assert set(value) <= buckets
            assert abs(sum(value.values()) - 1.0) < 1e-9


def test_default_benchmark_is_a_known_index():
    assert config.DEFAULT_BENCHMARK in config.INDICES


def test_default_watchlist_file_is_valid():
    data = json.loads(config.DEFAULT_WATCHLIST_PATH.read_text())
    tickers = data["watchlist"]
    assert tickers and all(isinstance(t, str) for t in tickers)
    assert len(tickers) == len(set(tickers))


def test_env_style_settings_have_sane_types():
    assert config.CACHE_TTL_HOURS > 0
    assert config.PRICE_HISTORY_PERIOD
    assert config.FMP_BASE_URL.startswith("https://")
