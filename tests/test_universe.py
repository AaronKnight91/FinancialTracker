"""data/universe.py: Wikipedia and FMP company universes, JSON caches and delisted companies."""
import json
import time

import pytest
import requests

import data.universe as universe
from tests.helpers import FakeResponse

TABLE_HTML = """
<html><body>
<table><tr><th>Other</th></tr><tr><td>x</td></tr></table>
<table>
 <tr><th>Company</th><th>Ticker</th><th>Sector</th></tr>
 <tr><td>Vodafone Group</td><td>VOD</td><td>Telecoms</td></tr>
 <tr><td>BT Group</td><td>BT.A</td><td>Telecoms</td></tr>
 <tr><td>Smiths News</td><td>SN.</td><td>Media</td></tr>
 <tr><td>Blank</td><td></td><td>x</td></tr>
</table></body></html>
"""

CATEGORY_HTML = """
<ul>
<li><a href="/wiki/Alpha_plc" title="Alpha plc">Alpha plc</a></li>
<li><a href="/wiki/Beta_Ltd" class="x" title="Beta Ltd">Beta</a></li>
</ul>
<a href="/w/index.php?title=Category:X&amp;pagefrom=B" title="next">next page</a>
"""


def _http_error(status):
    """A requests.Response with the given HTTP status, for raising HTTPError in fakes."""
    r = requests.Response()
    r.status_code = status
    r._content = b""
    return r


class TestToYahooTicker:
    """Converting an exchange ticker (EPIC) to Yahoo's .L form."""
    @pytest.mark.parametrize("epic,expected", [
        ("VOD", "VOD.L"), ("BT.A", "BT-A.L"), ("SN.", "SN.L"), (" ULVR ", "ULVR.L"), ("BP..", "BP.L"),
        ("III", "III.L"),
    ])
    def test_conversion(self, epic, expected):
        assert universe.to_yahoo_ticker(epic) == expected


class TestJsonCache:
    """The JSON cache files: round trip, corrupt files, expiry."""
    def test_roundtrip(self, tmp_path):
        p = tmp_path / "sub" / "c.json"
        universe._write_json_cache(p, {"A.L": "A"})
        assert universe._read_json_cache(p, ttl_days=1) == {"A.L": "A"}

    def test_missing_and_corrupt_files_read_as_none(self, tmp_path):
        assert universe._read_json_cache(tmp_path / "nope.json", 1) is None
        bad = tmp_path / "bad.json"
        bad.write_text("{not json")
        assert universe._read_json_cache(bad, 1) is None

    def test_expiry_and_ignore_ttl(self, tmp_path):
        p = tmp_path / "c.json"
        p.write_text(json.dumps({"fetched_at": time.time() - 10 * 86400, "data": {"A.L": "A"}}))
        assert universe._read_json_cache(p, ttl_days=5) is None
        assert universe._read_json_cache(p, ttl_days=5, ignore_ttl=True) == {"A.L": "A"}
        assert universe._read_json_cache(p, ttl_days=30) == {"A.L": "A"}


class TestScrapeWikipediaTable:
    """Reading a constituents table, with retries for temporary HTTP errors."""
    def test_extracts_constituents(self, monkeypatch):
        pytest.importorskip("lxml")
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: FakeResponse(text=TABLE_HTML))
        assert universe._scrape_wikipedia_table("http://x") == {
            "VOD.L": "Vodafone Group", "BT-A.L": "BT Group", "SN.L": "Smiths News"}

    def test_page_without_the_right_table(self, monkeypatch):
        pytest.importorskip("lxml")
        html = "<table><tr><th>A</th></tr><tr><td>1</td></tr></table>"
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: FakeResponse(text=html))
        with pytest.raises(ValueError, match="constituents table"):
            universe._scrape_wikipedia_table("http://x")

    @pytest.mark.parametrize("status", [403, 429, 503])
    def test_retries_retryable_statuses_then_succeeds(self, monkeypatch, status):
        pytest.importorskip("lxml")
        calls = []
        def fake_get(*a, **k):
            calls.append(1)
            return FakeResponse(status=status) if len(calls) < 3 else FakeResponse(text=TABLE_HTML)
        monkeypatch.setattr(universe.requests, "get", fake_get)
        assert "VOD.L" in universe._scrape_wikipedia_table("http://x") and len(calls) == 3

    def test_gives_up_after_max_retries(self, monkeypatch):
        calls = []
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: calls.append(1) or FakeResponse(status=429))
        with pytest.raises(requests.exceptions.HTTPError):
            universe._scrape_wikipedia_table("http://x")
        assert len(calls) == universe._MAX_RETRIES

    def test_non_retryable_status_fails_immediately(self, monkeypatch):
        calls = []
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: calls.append(1) or FakeResponse(status=404))
        with pytest.raises(requests.exceptions.HTTPError):
            universe._scrape_wikipedia_table("http://x")
        assert len(calls) == 1


class TestIndexTable:
    """Per-index fetching, caching and fallback to an expired cache."""
    def test_index_cache_paths_are_per_index(self):
        a, b = universe._index_cache_path("FTSE 100"), universe._index_cache_path("FTSE 250")
        assert a != b and a.name == "universe_cache_ftse_100.json"

    def test_cache_hit_avoids_scrape(self, monkeypatch):
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: {"A.L": "A"})
        assert universe._fetch_index_table("FTSE 100") == {"A.L": "A"}
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: pytest.fail("cached"))
        assert universe._fetch_index_table("FTSE 100") == {"A.L": "A"}

    def test_force_refresh_rescrapes(self, monkeypatch):
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: {"A.L": "A"})
        universe._fetch_index_table("FTSE 100")
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: {"B.L": "B"})
        assert universe._fetch_index_table("FTSE 100", force_refresh=True) == {"B.L": "B"}

    def test_failure_uses_stale_cache_even_if_expired(self, monkeypatch, tmp_path):
        path = universe._index_cache_path("FTSE 100")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"fetched_at": time.time() - 999 * 86400, "data": {"OLD.L": "Old"}}))
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: (_ for _ in ()).throw(RuntimeError("x")))
        assert universe._fetch_index_table("FTSE 100") == {"OLD.L": "Old"}

    def test_failure_without_cache_returns_empty(self, monkeypatch):
        monkeypatch.setattr(universe, "_scrape_wikipedia_table", lambda u: (_ for _ in ()).throw(RuntimeError("x")))
        assert universe._fetch_index_table("FTSE 100") == {}


class TestFtseUniverse:
    """Combining the FTSE indices, with partial and total failure handling."""
    def _tables(self, monkeypatch, tables):
        """Fake the Wikipedia scrape so each index returns the given table (or fails)."""
        monkeypatch.setattr(universe, "_fetch_index_table",
                            lambda label, use_cache=True, force_refresh=False: tables.get(label, {}))

    def test_membership_labels(self, monkeypatch):
        self._tables(monkeypatch, {"FTSE 100": {"A.L": "A"}, "FTSE 250": {"B.L": "B"}})
        tickers, membership = universe.fetch_ftse_universe()
        assert tickers == {"A.L": "A", "B.L": "B"} and membership == {"A.L": "FTSE 100", "B.L": "FTSE 250"}

    def test_250_and_smallcap_are_opt_in_or_out(self, monkeypatch):
        seen = []
        monkeypatch.setattr(universe, "_fetch_index_table",
                            lambda label, **k: seen.append(label) or {f"{label}.L": label})
        universe.fetch_ftse_universe(include_250=False)
        assert seen == ["FTSE 100"]
        seen.clear()
        universe.fetch_ftse_universe(include_250=True, include_smallcap=True)
        assert seen == ["FTSE 100", "FTSE 250", "FTSE SmallCap"]

    def test_partial_failure_still_returns_what_worked(self, monkeypatch):
        self._tables(monkeypatch, {"FTSE 100": {"A.L": "A"}})
        tickers, _ = universe.fetch_ftse_universe()
        assert tickers == {"A.L": "A"}

    def test_total_failure_raises(self, monkeypatch):
        self._tables(monkeypatch, {})
        with pytest.raises(RuntimeError, match="Couldn't fetch any"):
            universe.fetch_ftse_universe()

    def test_ticker_in_two_indices_last_write_wins(self, monkeypatch):
        self._tables(monkeypatch, {"FTSE 100": {"A.L": "A"}, "FTSE 250": {"A.L": "A"}})
        assert universe.fetch_ftse_universe()[1]["A.L"] == "FTSE 250"


class TestFmpUniverse:
    """Listing LSE companies from FMP's screener."""
    def test_no_key(self):
        assert universe.fetch_fmp_universe() == {}

    def test_parses_and_passes_filters(self, monkeypatch):
        monkeypatch.setattr(universe, "FMP_API_KEY", "k")
        seen = {}
        def fake_get(url, params=None, timeout=None):
            seen.update(params)
            return FakeResponse(json_data=[{"symbol": "A.L", "companyName": "A plc"}, {"symbol": "B.L"}, {"companyName": "x"}])
        monkeypatch.setattr(universe.requests, "get", fake_get)
        assert universe.fetch_fmp_universe(min_market_cap=1e8, limit=5) == {"A.L": "A plc", "B.L": "B.L"}
        assert seen["marketCapMoreThan"] == 1e8 and seen["limit"] == 5 and seen["exchange"] == "LSE"

    def test_failure_returns_empty(self, monkeypatch):
        monkeypatch.setattr(universe, "FMP_API_KEY", "k")
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: FakeResponse(status=500))
        assert universe.fetch_fmp_universe() == {}


class TestGetUniverse:
    """Choosing the source and falling back to Wikipedia."""
    def test_wikipedia_default_with_limit(self, monkeypatch):
        monkeypatch.setattr(universe, "fetch_ftse_universe",
                            lambda **k: ({"A.L": "A", "B.L": "B", "C.L": "C"}, {"A.L": "FTSE 100", "B.L": "FTSE 100", "C.L": "FTSE 250"}))
        t, m = universe.get_universe(limit=2)
        assert list(t) == ["A.L", "B.L"] and set(m) == {"A.L", "B.L"}

    def test_fmp_source_has_no_membership(self, monkeypatch):
        monkeypatch.setattr(universe, "fetch_fmp_universe", lambda **k: {"A.L": "A"})
        assert universe.get_universe(source="fmp") == ({"A.L": "A"}, {})

    def test_fmp_falls_back_to_wikipedia(self, monkeypatch):
        monkeypatch.setattr(universe, "fetch_fmp_universe", lambda **k: {})
        monkeypatch.setattr(universe, "fetch_ftse_universe", lambda **k: ({"W.L": "W"}, {"W.L": "FTSE 100"}))
        assert universe.get_universe(source="fmp")[0] == {"W.L": "W"}


class TestDelistedCategory:
    """Reading the Wikipedia category of formerly listed companies, with paging and caching."""
    def test_parse_page(self):
        entries, nxt = universe._parse_wikipedia_category_page(CATEGORY_HTML)
        assert entries == {"Alpha plc": "https://en.wikipedia.org/wiki/Alpha_plc",
                           "Beta Ltd": "https://en.wikipedia.org/wiki/Beta_Ltd"}
        assert nxt == "https://en.wikipedia.org/w/index.php?title=Category:X&pagefrom=B"

    def test_parse_last_page_has_no_next(self):
        assert universe._parse_wikipedia_category_page("<li><a href=\"/wiki/A\" title=\"A\">A</a></li>")[1] is None

    def test_follows_pages_and_caches(self, monkeypatch):
        pages = iter([FakeResponse(text=CATEGORY_HTML), FakeResponse(text='<li><a href="/wiki/Gamma" title="Gamma">G</a></li>')])
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: next(pages))
        out = universe.fetch_wikipedia_delisted_companies()
        assert set(out) == {"Alpha plc", "Beta Ltd", "Gamma"}
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: pytest.fail("cached"))
        assert universe.fetch_wikipedia_delisted_companies() == out

    def test_max_pages_is_respected(self, monkeypatch):
        calls = []
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: calls.append(1) or FakeResponse(text=CATEGORY_HTML.replace("pagefrom=B", f"pagefrom={len(calls)}")))
        universe.fetch_wikipedia_delisted_companies(max_pages=3)
        assert len(calls) == 3

    def test_repeated_next_url_does_not_loop_forever(self, monkeypatch):
        html = '<li><a href="/wiki/A" title="A">A</a></li><a href="' + universe.WIKI_DELISTED_CATEGORY_URL + '">next page</a>'
        calls = []
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: calls.append(1) or FakeResponse(text=html))
        universe.fetch_wikipedia_delisted_companies(max_pages=10)
        assert len(calls) == 1

    def test_failure_uses_stale_cache_else_raises(self, monkeypatch):
        monkeypatch.setattr(universe.requests, "get", lambda *a, **k: FakeResponse(status=500))
        with pytest.raises(RuntimeError, match="Couldn't fetch"):
            universe.fetch_wikipedia_delisted_companies()
        universe._write_json_cache(universe.DELISTED_CACHE_PATH, {"Old": "u"})
        # cache is fresh now, so force a refresh to exercise the fallback path
        assert universe.fetch_wikipedia_delisted_companies(force_refresh=True) == {"Old": "u"}

