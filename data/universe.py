"""
Builds a universe of LSE-listed company tickers to scan, so --discover
doesn't depend on a hand-maintained watchlist.

Two sources for LIVE, fetchable tickers:
  1. Wikipedia's FTSE 100 + FTSE 250 (+ optionally FTSE SmallCap) constituent
     tables (free, no API key). FTSE 100+250 (~350 companies) is the
     default; adding FTSE SmallCap (~180 more) gets close to the full
     FTSE All-Share -- essentially all Main Market companies, free. This
     does NOT include AIM-listed companies: no free, structured, Wikipedia-
     style table of the ~700+ AIM constituents exists the way it does for
     the FTSE indices, so AIM coverage isn't available through this source.
  2. Financial Modeling Prep's stock screener, filtered to the LSE exchange
     (requires FMP_API_KEY). Broader coverage than the FTSE All-Share
     (including AIM, in principle), and lets us apply some filters (e.g.
     market cap) server-side before fetching anything from yfinance --
     worth using if you have a key.

Either way, the result is a plain {ticker: name} dict in the same shape
`config.ALL_INSTRUMENTS` already uses, so it drops straight into the
existing fetch/analysis pipeline. The Wikipedia source also returns a
{ticker: index_label} membership map (e.g. "FTSE 100"), so callers can tag
each row with which index it came from.

A third, DIFFERENT-SHAPED source for company NAMES only (no tickers):
  3. Wikipedia's "Companies formerly listed on the London Stock Exchange"
     category. This has no ticker/ISIN data at all, and most delisted
     companies have no fetchable price data via yfinance anyway -- so this
     is intentionally NOT plugged into the --discover ratio/Graham pipeline.
     It's a reference export (see main.py's --list-delisted) of company
     names + Wikipedia links, for research purposes, and it's far from a
     complete historical record -- only companies notable enough for a
     Wikipedia article are included. See README for the fuller picture on
     why a truly complete delisted-companies list isn't freely available.
"""
import io
import json
import re
import time
from pathlib import Path

import pandas as pd
import requests

from config import BASE_DIR, FMP_API_KEY, FMP_BASE_URL

UNIVERSE_CACHE_TTL_DAYS = 30  # constituent lists barely change; no need to re-scrape often

DELISTED_CACHE_PATH = BASE_DIR / "data" / "delisted_cache.json"
DELISTED_CACHE_TTL_DAYS = 30

WIKI_FTSE_100_URL = "https://en.wikipedia.org/wiki/FTSE_100_Index"
WIKI_FTSE_250_URL = "https://en.wikipedia.org/wiki/FTSE_250_Index"
WIKI_FTSE_SMALLCAP_URL = "https://en.wikipedia.org/wiki/FTSE_SmallCap_Index"
WIKI_DELISTED_CATEGORY_URL = (
    "https://en.wikipedia.org/wiki/Category:"
    "Companies_formerly_listed_on_the_London_Stock_Exchange"
)

# Each FTSE index is fetched and cached independently (see _fetch_index_table),
# so any combination of include_250/include_smallcap always reflects that
# combination's own data -- never a blob cached under a different combination.
INDEX_SOURCES = {
    "FTSE 100": WIKI_FTSE_100_URL,
    "FTSE 250": WIKI_FTSE_250_URL,
    "FTSE SmallCap": WIKI_FTSE_SMALLCAP_URL,
}

# Wikimedia's bot-detection wants a genuinely descriptive User-Agent (see
# https://meta.wikimedia.org/wiki/User-Agent_policy) -- a browser-spoofing
# string is more likely to get flagged as automated traffic, not less.
_HEADERS = {
    "User-Agent": "lse-analyzer/1.0 (personal finance research script; low request volume) python-requests"
}

# Be gentle: a short pause between the two page fetches, and back off with
# retries if Wikipedia's rate limiter fires (a single 403 doesn't have to
# fail the whole run).
_REQUEST_DELAY_SECONDS = 2
_MAX_RETRIES = 3
_RETRY_BACKOFF_SECONDS = [3, 8, 15]


def to_yahoo_ticker(epic: str) -> str:
    """Normalises an LSE EPIC/ticker code to yfinance's format.
    e.g. 'VOD' -> 'VOD.L', 'BT.A' -> 'BT-A.L', 'SN.' -> 'SN.L'
    This is a heuristic, not a lookup table -- most tickers convert cleanly,
    but a handful of edge cases may not resolve to a valid Yahoo ticker.
    Anything that doesn't will simply show up as a "no data returned"
    ticker later in the pipeline rather than break the run.
    """
    epic = epic.strip().rstrip(".")
    epic = epic.replace(".", "-")
    return f"{epic}.L"


def _read_json_cache(path: Path, ttl_days: float, ignore_ttl: bool = False):
    """Generic version of _read_cache, for caches that aren't the ticker
    universe (keyed under 'data' rather than 'tickers')."""
    if not path.exists():
        return None
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
        if not ignore_ttl:
            age_days = (time.time() - cached["fetched_at"]) / 86400
            if age_days > ttl_days:
                return None
        return cached["data"]
    except Exception:
        return None


def _write_json_cache(path: Path, data) -> None:
    """Save `data` as JSON with the current time, so a later read can judge how old it is."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"fetched_at": time.time(), "data": data}, f)


def _scrape_wikipedia_table(url: str) -> dict:
    """Fetches a Wikipedia constituents page and pulls out the table
    containing a 'Ticker' column. Returns {yahoo_ticker: company_name}.
    Retries with backoff on rate-limit/server errors (Wikipedia's bot
    mitigation can reject an occasional request even at low volume)."""
    last_error = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15)
            resp.raise_for_status()
            break
        except requests.exceptions.HTTPError as e:
            last_error = e
            status = e.response.status_code if e.response is not None else None
            # Retry only errors that tend to be temporary: blocked/rate-limited (403, 429) and server errors (5xx).
            # Anything else (404, ...) is a real problem and is raised straight away.
            if status in (403, 429) or (status is not None and status >= 500):
                if attempt < _MAX_RETRIES - 1:
                    wait = _RETRY_BACKOFF_SECONDS[attempt]
                    print(f"  [warn] Wikipedia returned {status} for {url}, retrying in {wait}s "
                          f"(attempt {attempt + 1}/{_MAX_RETRIES})...")
                    time.sleep(wait)
                    continue
            raise
    else:
        raise last_error

    # Wikipedia pages hold several tables; the constituents one is the table with Ticker and Company columns.
    tables = pd.read_html(io.StringIO(resp.text))
    ticker_table = None
    for table in tables:
        cols = [str(c).strip() for c in table.columns]
        if "Ticker" in cols and ("Company" in cols or "Company " in cols):
            ticker_table = table
            break

    if ticker_table is None:
        raise ValueError(f"Couldn't find a constituents table with 'Ticker'/'Company' columns at {url}")

    ticker_table.columns = [str(c).strip() for c in ticker_table.columns]
    company_col = "Company" if "Company" in ticker_table.columns else "Company "

    result = {}
    for _, row in ticker_table.iterrows():
        epic = str(row["Ticker"]).strip()
        name = str(row[company_col]).strip()
        if not epic or epic.lower() == "nan":
            continue
        result[to_yahoo_ticker(epic)] = name
    return result


def _index_cache_path(label: str) -> Path:
    """Where the cached constituents of one index (e.g. 'FTSE 100') are stored."""
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return BASE_DIR / "data" / f"universe_cache_{slug}.json"


def _fetch_index_table(label: str, use_cache: bool = True, force_refresh: bool = False) -> dict:
    """Fetches (or returns cached) constituents for a single FTSE index.
    Returns {ticker: name}, or {} if it couldn't be fetched and no cache
    exists. Each index is cached under its own file, so requesting a
    different combination of indices (e.g. --discover-ftse100-only one run,
    the default the next) never serves data cached under a different
    combination -- a real bug in the original single-blob cache design."""
    cache_path = _index_cache_path(label)
    if use_cache and not force_refresh:
        cached = _read_json_cache(cache_path, UNIVERSE_CACHE_TTL_DAYS)
        if cached is not None:
            return cached

    print(f"Fetching {label} constituents from Wikipedia...")
    try:
        result = _scrape_wikipedia_table(INDEX_SOURCES[label])
    except Exception as e:
        print(f"  [warn] Couldn't fetch {label} constituents: {e}")
        stale = _read_json_cache(cache_path, UNIVERSE_CACHE_TTL_DAYS, ignore_ttl=True)
        if stale is not None:
            print(f"  Using a previously cached {label} list instead (may be out of date -- "
                  f"rerun with --discover-refresh-universe later to update it).")
            return stale
        return {}

    if use_cache:
        _write_json_cache(cache_path, result)
    return result


def fetch_ftse_universe(include_250: bool = True, include_smallcap: bool = False,
                         use_cache: bool = True, force_refresh: bool = False) -> tuple:
    """FTSE 100 (+ optionally FTSE 250, + optionally FTSE SmallCap) constituents,
    scraped from Wikipedia. Returns (tickers: {ticker: name}, membership:
    {ticker: index_label}) -- e.g. membership['VOD.L'] == 'FTSE 100'.

    Resilient to partial failure: if one index's page fails to fetch, the
    others still come through (each is cached and fetched independently).
    If every requested index fails outright, raises a clear error rather
    than leaving --discover with nothing to scan.
    """
    # Which index pages to read, always FTSE 100 and optionally the two smaller indices.
    labels = ["FTSE 100"]
    if include_250:
        labels.append("FTSE 250")
    if include_smallcap:
        labels.append("FTSE SmallCap")

    tickers = {}
    membership = {}
    any_success = False

    for i, label in enumerate(labels):
        if i > 0:
            time.sleep(_REQUEST_DELAY_SECONDS)  # a small gap between requests, not a burst
        table = _fetch_index_table(label, use_cache=use_cache, force_refresh=force_refresh)
        if table:
            any_success = True
        for ticker, name in table.items():
            tickers[ticker] = name
            membership[ticker] = label  # last-write-wins if ever listed in more than one

    if not any_success:
        raise RuntimeError(
            f"Couldn't fetch any of {', '.join(labels)} from Wikipedia and no cached copy "
            f"exists for any of them. This is usually Wikipedia's rate limiting, not a code "
            f"problem -- wait a few minutes and try again, or in the meantime try "
            f"'--discover --discover-ftse100-only' (fewer pages), or "
            f"'--discover --discover-source fmp' if you have an FMP_API_KEY set."
        )

    return tickers, membership


def fetch_fmp_universe(min_market_cap: float = None, limit: int = None) -> dict:
    """Uses FMP's stock screener to list LSE-listed companies, optionally
    pre-filtered by market cap server-side (cuts down what we need to fetch
    from yfinance afterward). Requires FMP_API_KEY. Returns {} if no key is
    configured or the request fails, so callers can fall back to Wikipedia."""
    if not FMP_API_KEY:
        print("No FMP_API_KEY configured -- skipping FMP universe source.")
        return {}

    params = {
        "exchange": "LSE",
        "isActivelyTrading": "true",
        "apikey": FMP_API_KEY,
    }
    if min_market_cap is not None:
        params["marketCapMoreThan"] = min_market_cap
    if limit is not None:
        params["limit"] = limit

    try:
        resp = requests.get(f"{FMP_BASE_URL}/stock-screener", params=params, timeout=20)
        resp.raise_for_status()
        rows = resp.json()
    except Exception as e:
        print(f"  [warn] FMP screener request failed: {e}")
        return {}

    universe = {}
    for row in rows:
        symbol = row.get("symbol")
        name = row.get("companyName")
        if symbol:
            universe[symbol] = name or symbol
    return universe


def get_universe(source: str = "wikipedia", include_250: bool = True, include_smallcap: bool = False,
                  min_market_cap: float = None, limit: int = None, use_cache: bool = True,
                  force_refresh: bool = False) -> tuple:
    """Single entry point used by main.py. source: 'wikipedia' or 'fmp'.
    Returns (tickers: {ticker: name}, membership: {ticker: index_label}).
    membership is only populated for the 'wikipedia' source -- FMP's
    screener isn't tied to a specific FTSE index, so it comes back empty."""
    if source == "fmp":
        tickers = fetch_fmp_universe(min_market_cap=min_market_cap, limit=limit)
        if tickers:
            return tickers, {}
        print("Falling back to the Wikipedia FTSE universe...")

    tickers, membership = fetch_ftse_universe(
        include_250=include_250, include_smallcap=include_smallcap,
        use_cache=use_cache, force_refresh=force_refresh,
    )
    if limit is not None:
        tickers = dict(list(tickers.items())[:limit])
        membership = {t: membership[t] for t in tickers if t in membership}
    return tickers, membership


def _parse_wikipedia_category_page(html: str) -> tuple:
    """Parses one page of a Wikipedia category listing. Returns
    ({company_name: wikipedia_url}, next_page_url_or_None).

    MediaWiki category pages list member articles as plain <li><a href="/wiki/X"
    title="Y">Z</a></li> entries (no ticker/ISIN -- category pages never carry
    that), grouped alphabetically, with a "next page" link when there are more
    than ~200 entries."""
    entries = {}
    for m in re.finditer(r'<li><a href="(/wiki/[^">]+)"[^>]*title="([^"]+)"[^>]*>', html):
        href, title = m.group(1), m.group(2)
        entries[title] = f"https://en.wikipedia.org{href}"

    next_url = None
    next_match = re.search(r'<a href="([^"]+)"[^>]*>next page</a>', html)
    if next_match:
        next_url = next_match.group(1).replace("&amp;", "&")
        if next_url.startswith("/"):
            next_url = f"https://en.wikipedia.org{next_url}"

    return entries, next_url


def fetch_wikipedia_delisted_companies(use_cache: bool = True, force_refresh: bool = False,
                                        max_pages: int = 10) -> dict:
    """Scrapes Wikipedia's 'Companies formerly listed on the London Stock
    Exchange' category. Returns {company_name: wikipedia_url}.

    NOT a ticker source -- category pages carry no ticker/ISIN data, and most
    delisted companies have no fetchable price data via yfinance regardless.
    This is a reference list for research (main.py's --list-delisted), not
    something fed into --discover's ratio/Graham pipeline. It's also
    inherently incomplete: only companies notable enough for a Wikipedia
    article appear here -- nowhere near a full historical record of every
    company ever delisted from the LSE.
    """
    if use_cache and not force_refresh:
        cached = _read_json_cache(DELISTED_CACHE_PATH, DELISTED_CACHE_TTL_DAYS)
        if cached is not None:
            return cached

    all_entries = {}
    url = WIKI_DELISTED_CATEGORY_URL
    pages_fetched = 0

    while url and pages_fetched < max_pages:
        print(f"Fetching Wikipedia 'formerly listed on the LSE' category, page {pages_fetched + 1}...")
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=15)
            resp.raise_for_status()
        except Exception as e:
            print(f"  [warn] Failed to fetch {url}: {e}")
            break

        entries, next_url = _parse_wikipedia_category_page(resp.text)
        all_entries.update(entries)
        pages_fetched += 1

        if next_url == url:
            break  # safety net against a parsing bug causing an infinite loop
        url = next_url
        if url:
            time.sleep(_REQUEST_DELAY_SECONDS)

    if not all_entries:
        stale = _read_json_cache(DELISTED_CACHE_PATH, DELISTED_CACHE_TTL_DAYS, ignore_ttl=True)
        if stale:
            print("Wikipedia fetch failed completely; using a previously cached list instead "
                  "(may be out of date -- rerun with --list-delisted-refresh later).")
            return stale
        raise RuntimeError(
            "Couldn't fetch the delisted-companies list from Wikipedia and no cached copy "
            "exists. This is usually rate limiting, not a code problem -- wait a few minutes "
            "and try again."
        )

    if use_cache:
        _write_json_cache(DELISTED_CACHE_PATH, all_entries)

    return all_entries
