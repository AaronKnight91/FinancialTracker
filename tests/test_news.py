"""data/news.py: parsing Yahoo's news payload in both its old and new shapes."""
import pytest

import data.news as news
from tests.helpers import FakeTicker

NESTED = {"content": {
    "title": "Results beat", "provider": {"displayName": "Reuters"},
    "canonicalUrl": {"url": "https://example.com/a"}, "pubDate": "2026-11-27T09:30:00Z"}}
FLAT = {"title": "Old shape", "publisher": "FT", "link": "https://example.com/b", "providerPublishTime": 1700000000}


def _patch(monkeypatch, ticker):
    """Replace yfinance.Ticker with the given fake ticker."""
    monkeypatch.setattr(news.yf, "Ticker", lambda s: ticker)


def test_nested_shape(monkeypatch):
    _patch(monkeypatch, FakeTicker(get_news=lambda count, tab: [NESTED]))
    assert news.fetch_news("X.L") == [{"title": "Results beat", "publisher": "Reuters",
                                       "link": "https://example.com/a", "published": "2026-11-27 09:30"}]


def test_flat_legacy_shape(monkeypatch):
    _patch(monkeypatch, FakeTicker(get_news=lambda count, tab: [FLAT]))
    item = news.fetch_news("X.L")[0]
    assert item["title"] == "Old shape" and item["publisher"] == "FT" and item["link"] == "https://example.com/b"
    assert item["published"] == "2023-11-14 22:13"


def test_count_limits_results_and_is_passed_through(monkeypatch):
    seen = {}
    def get_news(count, tab):
        seen.update(count=count, tab=tab)
        return [NESTED] * 20
    _patch(monkeypatch, FakeTicker(get_news=get_news))
    assert len(news.fetch_news("X.L", count=3)) == 3
    assert seen == {"count": 3, "tab": "news"}


def test_entries_without_title_are_skipped(monkeypatch):
    _patch(monkeypatch, FakeTicker(get_news=lambda count, tab: [{"content": {"title": ""}}, {}, NESTED, "junk"]))
    assert [i["title"] for i in news.fetch_news("X.L")] == ["Results beat"]


def test_missing_optional_fields_become_none(monkeypatch):
    _patch(monkeypatch, FakeTicker(get_news=lambda count, tab: [{"content": {"title": "Bare"}}]))
    assert news.fetch_news("X.L") == [{"title": "Bare", "publisher": None, "link": None, "published": None}]


@pytest.mark.parametrize("raw", [None, []])
def test_empty_results(monkeypatch, raw):
    _patch(monkeypatch, FakeTicker(get_news=lambda count, tab: raw))
    assert news.fetch_news("X.L") == []


def test_old_yfinance_falls_back_to_news_property(monkeypatch):
    _patch(monkeypatch, FakeTicker(news=[FLAT]))          # no get_news attribute at all
    assert news.fetch_news("X.L")[0]["title"] == "Old shape"


def test_old_yfinance_with_failing_news_property(monkeypatch, capsys):
    _patch(monkeypatch, FakeTicker(news=RuntimeError("down")))
    assert news.fetch_news("X.L") == []
    assert "news fetch failed" in capsys.readouterr().out


def test_failure_returns_empty_list_instead_of_raising(monkeypatch, capsys):
    def boom(count, tab):
        raise ConnectionError("no route")
    _patch(monkeypatch, FakeTicker(get_news=boom))
    assert news.fetch_news("X.L") == []
    assert "news fetch failed" in capsys.readouterr().out


class TestNormalizePublished:
    """Normalising Yahoo's publish time (ISO strings and epoch seconds) to a readable string."""
    def test_iso_string(self):
        assert news._normalize_published("2026-11-27T09:30:45Z") == "2026-11-27 09:30"

    def test_epoch_seconds(self):
        assert news._normalize_published(0) == "1970-01-01 00:00"

    def test_float_epoch(self):
        assert news._normalize_published(1700000000.5) == "2023-11-14 22:13"

    @pytest.mark.parametrize("bad", [None, [], {}, object()])
    def test_unusable_types(self, bad):
        assert news._normalize_published(bad) is None

    def test_absurd_epoch_does_not_raise(self):
        assert news._normalize_published(1e30) is None
