"""
Test isolation. Every test gets:
  - its own temporary SQLite databases (market data, cache) and cache files,
  - no network (any socket connect raises), and
  - time.sleep patched out, so retry/backoff paths run instantly.
Nothing a test does can touch your real data/market_data.db or output/.
"""
import os
import socket
import time

import pytest

# main.py runs the dependency check on import; tests don't need it (and test_setup_check
# exercises it explicitly with the variable removed).
os.environ.setdefault("LSE_SKIP_DEP_CHECK", "1")


@pytest.fixture(autouse=True)
def isolated_environment(tmp_path, monkeypatch, request):
    """Give every test its own temporary databases and caches, with no network and no sleeping.

    Applied automatically. Tests marked `live` keep the real network and real sleeps (but still
    use the temporary databases), so they can check the real services.
    """
    import data.cache
    import data.dividends
    import data.fetchers
    import data.portfolio
    import data.storage
    import data.universe
    import main

    db = tmp_path / "market.db"
    monkeypatch.setattr(data.storage, "HISTORY_DB_PATH", db)
    monkeypatch.setattr(data.portfolio, "HISTORY_DB_PATH", db)
    monkeypatch.setattr(data.cache, "CACHE_DB_PATH", tmp_path / "cache.db")
    monkeypatch.setattr(data.universe, "BASE_DIR", tmp_path)
    monkeypatch.setattr(data.universe, "DELISTED_CACHE_PATH", tmp_path / "delisted.json")

    out = tmp_path / "output"
    out.mkdir()
    monkeypatch.setattr(main, "OUTPUT_DIR", out)
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(main, "BROKER_EXPORTS_DIR", exports)

    # No FMP key by default, whatever the developer's .env says.
    for mod in (data.fetchers, data.dividends, data.universe):
        monkeypatch.setattr(mod, "FMP_API_KEY", "")

    # Tests marked `live` (opt-in: pytest -m live) talk to the real services, so they keep the
    # network and real sleeps. They still use the temporary databases above.
    if request.node.get_closest_marker("live") is None:
        monkeypatch.setattr(time, "sleep", lambda s: None)

        def blocked(*args, **kwargs):
            """Replacement for socket connect: any attempt to open a connection fails the test loudly."""
            raise RuntimeError("network access is blocked in tests")

        monkeypatch.setattr(socket.socket, "connect", blocked)
    yield


@pytest.fixture
def out_dir(tmp_path):
    """The temporary output folder that main.OUTPUT_DIR points at during a test."""
    return tmp_path / "output"


@pytest.fixture
def exports_dir(tmp_path):
    """The temporary broker-exports folder that main.BROKER_EXPORTS_DIR points at during a test."""
    return tmp_path / "exports"
