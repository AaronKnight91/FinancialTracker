"""
Recent news headlines per ticker, via yfinance's own news aggregation --
no API key, no new scraping infrastructure, same free source already used
for prices and fundamentals elsewhere in this project.

This is general financial press coverage of a ticker (via Yahoo Finance),
NOT the London Stock Exchange's Regulatory News Service (RNS) -- the
official source for company results, trading updates, and other
LSE-regulated announcements. RNS's own programmatic feed is a paid,
per-device-licensed product (see https://www.lseg.com/en/capital-markets/
regulatory-news-service), and the only free route (londonstockexchange.com's
own announcement search) has no public API to call against -- so there's
no free, reliable way to pull RNS announcements directly here. For official
company announcements, use the LSE's own News Explorer
(https://www.londonstockexchange.com/news?tab=news-explorer) or the
company's own investor relations "RNS"/"Regulatory News" page.
"""
import datetime as dt

import yfinance as yf


def fetch_news(ticker: str, count: int = 8) -> list:
    """Returns [{title, publisher, link, published}, ...], most recent first
    (whatever order yfinance returns -- it doesn't guarantee strict recency
    ordering, but in practice is close to it). Returns [] on any failure
    rather than raising, consistent with how other optional-data fetches in
    this project degrade."""
    t = yf.Ticker(ticker)

    raw = None
    try:
        raw = t.get_news(count=count, tab="news")
    except AttributeError:
        # Older yfinance versions don't have get_news() -- fall back to the
        # plain .news property, which covers the same data.
        try:
            raw = t.news
        except Exception as e:
            print(f"  [warn] news fetch failed for {ticker}: {e}")
            return []
    except Exception as e:
        print(f"  [warn] news fetch failed for {ticker}: {e}")
        return []

    if not raw:
        return []

    items = []
    for entry in raw[:count]:
        # Current yfinance nests the useful fields under "content"; older
        # versions had them at the top level. Handle both shapes.
        content = entry.get("content", entry) if isinstance(entry, dict) else {}
        title = content.get("title")
        if not title:
            continue

        provider = content.get("provider")
        publisher = provider.get("displayName") if isinstance(provider, dict) else content.get("publisher")

        canonical = content.get("canonicalUrl")
        link = canonical.get("url") if isinstance(canonical, dict) else content.get("link")

        published = _normalize_published(content.get("pubDate") or content.get("providerPublishTime"))

        items.append({"title": title, "publisher": publisher, "link": link, "published": published})
    return items


def _normalize_published(raw) -> str | None:
    """Turn Yahoo's publish time into "YYYY-MM-DD HH:MM", or None if it is unusable.

    Yahoo gives either a Unix timestamp (older format) or an ISO string (newer format).
    """
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        try:
            return dt.datetime.fromtimestamp(raw, dt.timezone.utc).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(raw, str):
        return raw[:16].replace("T", " ")
    return None
