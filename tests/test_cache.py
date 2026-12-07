"""data/cache.py: the short-term TTL cache (round trips, expiry, clearing)."""
import time

import data.cache as cache


def test_miss_returns_none():
    assert cache.get("nope") is None


def test_roundtrip_preserves_structure():
    payload = {"a": 1, "b": [1, 2, {"c": None}], "d": "x"}
    cache.set("k", payload)
    assert cache.get("k") == payload


def test_set_overwrites():
    cache.set("k", {"v": 1})
    cache.set("k", {"v": 2})
    assert cache.get("k") == {"v": 2}


def test_keys_are_independent():
    cache.set("a", {"v": 1})
    cache.set("b", {"v": 2})
    assert cache.get("a") == {"v": 1} and cache.get("b") == {"v": 2}


def test_entry_expires_after_ttl(monkeypatch):
    cache.set("k", {"v": 1})
    now = time.time()
    monkeypatch.setattr(cache, "CACHE_TTL_HOURS", 24)
    monkeypatch.setattr(time, "time", lambda: now + 23 * 3600)
    assert cache.get("k") == {"v": 1}
    monkeypatch.setattr(time, "time", lambda: now + 25 * 3600)
    assert cache.get("k") is None


def test_list_payloads_are_supported():
    cache.set("l", [{"date": "2025-01-01", "amount": 1.0}])
    assert cache.get("l") == [{"date": "2025-01-01", "amount": 1.0}]


def test_empty_list_is_a_hit_not_a_miss():
    cache.set("e", [])
    assert cache.get("e") == []


def test_clear_removes_everything():
    cache.set("a", {"v": 1})
    cache.set("b", {"v": 2})
    cache.clear()
    assert cache.get("a") is None and cache.get("b") is None
