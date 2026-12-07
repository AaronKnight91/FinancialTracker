"""
UK macroeconomic indicators: the Bank of England's Bank Rate (the "base
rate"), CPI/CPIH inflation, and 20-year gilt yields (nominal, real, and
implied breakeven inflation), so these can be tracked over time alongside
your portfolio and watchlist data -- these all move markets and rates
directly, so having them in the same database makes it easy to line them
up against price/dividend history.

Three free, official, no-API-key sources:

  1. Bank of England Interactive Statistical Database (IADB), series
     IUDBEDR ("Official Bank Rate"). Published as a daily series (same
     value repeated every day between MPC decisions), so this module
     collapses consecutive repeats into "rate changed on this date" rows --
     a change-log, which is what you actually want when "tracking the base
     rate over time", not thousands of duplicate daily rows.
     Endpoint: https://www.bankofengland.co.uk/boeapps/database/_iadb-FromShowColumns.asp
     (documented at https://www.bankofengland.co.uk/boeapps/database/help.asp)

  2. ONS (Office for National Statistics) consumer price inflation time
     series, dataset MM23. Default measure is CPI (series D7G7, "CPI ANNUAL
     RATE 00: ALL ITEMS"), which is the measure tied to the Bank of
     England's inflation target; CPIH (series L55O) is also available --
     that's ONS's own preferred headline measure, and includes owner-
     occupiers' housing costs that CPI excludes.
     Endpoint: https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/{code}/mm23/data

  3. Bank of England gilt yield curve, 20-year point: nominal (series
     IUDLNZC), real/index-linked (IUDLRZC), and the implied breakeven
     inflation rate (IUDLIZC) -- same IADB source as Bank Rate above, these
     three codes confirmed directly against the BoE's own database search.
     Individual gilt prices (as opposed to this curve-level yield data)
     stopped being published free by the DMO in 2017; FTSE-Tradeweb now
     administers those and requires registration, so this yield-curve data
     is the practical free alternative for tracking "gilts" over time
     beyond the gilt ETF prices already tracked via --asset-class gilt.

All three are published under the Open Government Licence.

Caveat on exact response formats: the BoE's CSV column names weren't
directly confirmable from this environment (its robots.txt blocks
automated fetches, including from this tool's own web-fetch access) at the
time this was written -- the parsing below is built defensively against
the documented, independently-confirmed URL/parameter scheme (not a guess),
auto-detects the date and value columns rather than hardcoding exact names,
and raises a clear, actionable error instead of silently misparsing if the
live format doesn't match. The ONS JSON shape (date/value/year/month field
names) *was* directly confirmed against a live response before writing this.
"""
import io
import time

import pandas as pd
import requests

import data.cache as cache
import data.storage as storage

BOE_IADB_URL = "https://www.bankofengland.co.uk/boeapps/database/_iadb-FromShowColumns.asp"
BOE_BANK_RATE_SERIES = "IUDBEDR"  # "Official Bank Rate"

ONS_TIMESERIES_URL = "https://www.ons.gov.uk/economy/inflationandpriceindices/timeseries/{code}/mm23/data"
ONS_MEASURES = {
    "cpi": "d7g7",    # CPI ANNUAL RATE 00: ALL ITEMS -- tied to the BoE's 2% inflation target
    "cpih": "l55o",   # CPIH ANNUAL RATE 00: ALL ITEMS -- ONS's own preferred headline measure
}

# BoE gilt yield curve series (zero-coupon, 20-year point). These three
# specific codes are confirmed directly from the Bank of England's own
# database search ("Yield from British Government Securities, 20 year
# Nominal/Inflation/Real Zero Coupon"), unlike other maturities (5y/10y)
# where different sources disagree on the exact code -- so only the
# confirmed 20-year point is wired up here rather than guessing at others.
# Real = inflation-adjusted yield (index-linked gilts); Nominal - Real is
# roughly the market's implied long-run inflation expectation (breakeven).
GILT_YIELD_SERIES = {
    "20y_nominal": "IUDLNZC",    # conventional gilts
    "20y_real": "IUDLRZC",       # index-linked gilts
    "20y_inflation": "IUDLIZC",  # implied breakeven inflation
}

INDICATOR_LABELS = {
    "boe_bank_rate": "BoE Bank Rate (base rate)",
    "cpi_inflation": "CPI inflation (annual rate)",
    "cpih_inflation": "CPIH inflation (annual rate)",
    "gilt_yield_20y_nominal": "20y Gilt Yield (nominal)",
    "gilt_yield_20y_real": "20y Gilt Yield (real, index-linked)",
    "gilt_yield_20y_inflation": "20y Implied Inflation (breakeven)",
}

_HEADERS = {
    "User-Agent": "lse-analyzer/1.0 (personal finance research script; low request volume) python-requests"
}
_MAX_RETRIES = 3
_RETRY_BACKOFF_SECONDS = [3, 8, 15]


def _get_with_retry(url: str, params: dict = None) -> requests.Response:
    """Shared GET-with-retry for both sources -- a transient failure (rate
    limit, brief outage) shouldn't have to fail the whole --macro run."""
    last_error = None
    for attempt in range(_MAX_RETRIES):
        try:
            resp = requests.get(url, params=params, headers=_HEADERS, timeout=20)
            resp.raise_for_status()
            return resp
        except requests.exceptions.RequestException as e:
            last_error = e
            if attempt < _MAX_RETRIES - 1:
                wait = _RETRY_BACKOFF_SECONDS[attempt]
                print(f"  [warn] Request to {url} failed ({e}), retrying in {wait}s "
                      f"(attempt {attempt + 1}/{_MAX_RETRIES})...")
                time.sleep(wait)
    raise last_error


def _collapse_to_changes(df: pd.DataFrame) -> pd.DataFrame:
    """Keeps only the first row of each run of consecutive identical values
    -- turns a daily series that repeats the same rate for months into a
    clean "date it changed, new value" table."""
    if df.empty:
        return df
    changed = df["value"].ne(df["value"].shift())
    return df[changed].reset_index(drop=True)


def fetch_boe_series(series_code: str, cache_key: str, start_date: str = "01/Jan/1975",
                      use_cache: bool = True, force_refresh: bool = False,
                      collapse_repeats: bool = True) -> pd.DataFrame:
    """Generic fetch for any Bank of England IADB series (daily). Returns a
    DataFrame with columns ['date', 'value']. collapse_repeats=True drops
    consecutive identical values (sensible for Bank Rate and other
    step-changing series; set False for something that moves every day,
    like a market yield, where every value is meaningfully different).

    series_code: the IADB code, e.g. "IUDBEDR" (Bank Rate), "IUDLNZC" (20y
    nominal gilt yield, zero-coupon). Look codes up at
    https://www.bankofengland.co.uk/boeapps/database/ if you want to track
    something not already wired up in this module.
    """
    # The start date is part of the key, so asking for a different history length never returns a mismatched copy.
    full_cache_key = f"macro:boe:{cache_key}:{start_date}"
    if use_cache and not force_refresh:
        cached = cache.get(full_cache_key)
        if cached is not None:
            return pd.DataFrame(cached)

    params = {
        "csv.x": "yes",
        "Datefrom": start_date,
        "Dateto": "now",
        "SeriesCodes": series_code,
        "CSVF": "TT",       # Tabular with titles -- gives a header row, not just raw values
        "UsingCodes": "Y",  # SeriesCodes means series codes, not database column positions
        "VPD": "Y",         # include provisional/latest data, not just confirmed-final figures
        "VFD": "N",
    }

    try:
        resp = _get_with_retry(BOE_IADB_URL, params=params)
        raw = pd.read_csv(io.StringIO(resp.text))
    except Exception as e:
        # The fetch failed. Fall back to a copy saved by an earlier fetch if it has not expired
        # (cache.get returns None once it has); otherwise the error below says what to try.
        stale = cache.get(full_cache_key)
        if stale is not None:
            print(f"  [warn] Couldn't fetch the latest {series_code} data ({e}) -- using a "
                  f"previously cached copy instead (may be out of date).")
            return pd.DataFrame(stale)
        raise RuntimeError(
            f"Couldn't fetch {series_code} history from the Bank of England's database: {e}. "
            f"This is usually a transient network issue or the site's layout having changed, "
            f"not a problem with your setup -- try again shortly, or check "
            f"https://www.bankofengland.co.uk/boeapps/database/ manually."
        ) from e

    if raw.empty or len(raw.columns) < 2:
        raise RuntimeError(
            f"The Bank of England's response for {series_code} didn't look like the expected "
            f"CSV (got columns: {list(raw.columns)}). Their response format may have "
            f"changed since this was written -- check "
            f"https://www.bankofengland.co.uk/boeapps/database/help.asp for the current "
            f"CSV layout and update data/macro.py's column-detection logic if needed."
        )

    # The BoE's CSV header naming is not guaranteed, so find the date and value columns by content, not position.
    raw.columns = [str(c).strip() for c in raw.columns]
    date_col = next((c for c in raw.columns if "date" in c.lower()), raw.columns[0])
    value_col = next(
        (c for c in raw.columns if c.upper() == series_code or series_code in c.upper()),
        None,
    )
    if value_col is None:
        # Fall back to "whichever other column isn't the date column", since the exact
        # header naming wasn't directly confirmable when this was written (see module docstring).
        remaining = [c for c in raw.columns if c != date_col]
        if len(remaining) != 1:
            raise RuntimeError(
                f"Couldn't identify the {series_code} value column in the response "
                f"(columns: {list(raw.columns)}, date column guessed as '{date_col}'). "
                f"Their response format may have changed -- please check "
                f"https://www.bankofengland.co.uk/boeapps/database/help.asp."
            )
        value_col = remaining[0]

    df = pd.DataFrame({
        "date": pd.to_datetime(raw[date_col], dayfirst=True, errors="coerce"),
        "value": pd.to_numeric(raw[value_col], errors="coerce"),
    # dayfirst=True: dates are day-first (UK order), not month-first. Unreadable rows become NaT and are dropped.
    }).dropna().sort_values("date").reset_index(drop=True)

    if df.empty:
        raise RuntimeError(
            f"Parsed the Bank of England's response for {series_code} but got no valid "
            f"(date, value) rows -- the date or value format may have changed from what "
            f"this was written against."
        )

    if collapse_repeats:
        df = _collapse_to_changes(df)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")

    if use_cache:
        cache.set(full_cache_key, df.to_dict(orient="records"))

    return df


def fetch_boe_bank_rate(start_date: str = "01/Jan/1975", use_cache: bool = True,
                         force_refresh: bool = False) -> pd.DataFrame:
    """Returns a DataFrame with columns ['date', 'value'] (value = Bank Rate,
    percent), one row per date the rate actually changed -- not one row per
    calendar day. start_date is dd/Mon/yyyy, matching the IADB's own format."""
    return fetch_boe_series(
        BOE_BANK_RATE_SERIES, cache_key="boe_bank_rate", start_date=start_date,
        use_cache=use_cache, force_refresh=force_refresh, collapse_repeats=True,
    )


def fetch_boe_gilt_yield(tenor: str = "20y_nominal", start_date: str = "01/Jan/1975",
                          use_cache: bool = True, force_refresh: bool = False) -> pd.DataFrame:
    """Returns a DataFrame with columns ['date', 'value'] (value = yield,
    percent) for one of GILT_YIELD_SERIES. Unlike Bank Rate, a market yield
    moves (at least slightly) most days, so this does NOT collapse repeats."""
    if tenor not in GILT_YIELD_SERIES:
        raise ValueError(f"Unknown gilt yield tenor '{tenor}' -- choose from {list(GILT_YIELD_SERIES)}")
    series_code = GILT_YIELD_SERIES[tenor]
    return fetch_boe_series(
        series_code, cache_key=f"gilt_yield_{tenor}", start_date=start_date,
        use_cache=use_cache, force_refresh=force_refresh, collapse_repeats=False,
    )


def fetch_ons_inflation(measure: str = "cpi", use_cache: bool = True,
                         force_refresh: bool = False) -> pd.DataFrame:
    """Returns a DataFrame with columns ['date', 'value'] (value = annual
    inflation rate, percent), one row per month. measure: 'cpi' or 'cpih'."""
    measure = measure.lower()
    if measure not in ONS_MEASURES:
        raise ValueError(f"Unknown inflation measure '{measure}' -- choose from {list(ONS_MEASURES)}")
    code = ONS_MEASURES[measure]

    cache_key = f"macro:ons_{measure}"
    if use_cache and not force_refresh:
        cached = cache.get(cache_key)
        if cached is not None:
            return pd.DataFrame(cached)

    url = ONS_TIMESERIES_URL.format(code=code)
    try:
        resp = _get_with_retry(url)
        payload = resp.json()
    except Exception as e:
        stale = cache.get(cache_key)
        if stale is not None:
            print(f"  [warn] Couldn't fetch the latest {measure.upper()} inflation data ({e}) -- "
                  f"using a previously cached copy instead (may be out of date).")
            return pd.DataFrame(stale)
        raise RuntimeError(
            f"Couldn't fetch {measure.upper()} inflation data from the ONS: {e}. This is "
            f"usually a transient network issue, not a problem with your setup -- try again "
            f"shortly, or check {url} manually."
        ) from e

    # The ONS time-series JSON has a "months" list of {date: "2024 JAN", value: "3.0"} entries.
    months = payload.get("months")
    if not months:
        raise RuntimeError(
            f"The ONS response for {measure.upper()} (series {code.upper()}) didn't contain "
            f"the expected 'months' array -- their response format may have changed since "
            f"this was written. Check {url} manually."
        )

    rows = []
    for entry in months:
        date_str = entry.get("date", "")  # e.g. "1989 JAN"
        try:
            parsed = pd.to_datetime(date_str, format="%Y %b")
        except (ValueError, TypeError):
            continue
        value = pd.to_numeric(entry.get("value"), errors="coerce")
        if pd.notna(value):
            rows.append({"date": parsed, "value": value})

    if not rows:
        raise RuntimeError(
            f"Parsed the ONS response for {measure.upper()} but got no valid (date, rate) "
            f"rows -- the date or value format may have changed from what this was written "
            f"against. Check {url} manually."
        )

    df = pd.DataFrame(rows).sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
    df["date"] = df["date"].dt.strftime("%Y-%m-%d")

    if use_cache:
        cache.set(cache_key, df.to_dict(orient="records"))

    return df


def update_macro_indicators(measure: str = "cpi", use_cache: bool = True, force_refresh: bool = False,
                             boe_start_date: str = "01/Jan/1975", include_gilt_yields: bool = True) -> dict:
    """Fetches Bank Rate, inflation, and (by default) gilt yields, persists
    each to the long-term store, and returns a summary dict for each:
    {indicator: {count, latest_date, latest_value, error}}. A failure in one
    indicator doesn't stop the others from being fetched and reported."""
    # One entry per indicator. Each is fetched inside its own try/except so one source being down never stops the others.
    summary = {}

    print("Fetching Bank of England Bank Rate (base rate) history...")
    try:
        boe_df = fetch_boe_bank_rate(start_date=boe_start_date, use_cache=use_cache, force_refresh=force_refresh)
        storage.save_macro_series("boe_bank_rate", boe_df, source="Bank of England IADB (IUDBEDR)")
        summary["boe_bank_rate"] = {
            "count": len(boe_df), "latest_date": boe_df.iloc[-1]["date"],
            "latest_value": boe_df.iloc[-1]["value"], "error": None,
        }
    except Exception as e:
        print(f"  [error] {e}")
        summary["boe_bank_rate"] = {"count": 0, "latest_date": None, "latest_value": None, "error": str(e)}

    indicator_name = f"{measure}_inflation"
    print(f"Fetching ONS {measure.upper()} inflation history...")
    try:
        ons_df = fetch_ons_inflation(measure=measure, use_cache=use_cache, force_refresh=force_refresh)
        storage.save_macro_series(indicator_name, ons_df, source=f"ONS MM23 ({ONS_MEASURES[measure].upper()})")
        summary[indicator_name] = {
            "count": len(ons_df), "latest_date": ons_df.iloc[-1]["date"],
            "latest_value": ons_df.iloc[-1]["value"], "error": None,
        }
    except Exception as e:
        print(f"  [error] {e}")
        summary[indicator_name] = {"count": 0, "latest_date": None, "latest_value": None, "error": str(e)}

    if include_gilt_yields:
        for tenor, series_code in GILT_YIELD_SERIES.items():
            indicator_name = f"gilt_yield_{tenor}"
            print(f"Fetching BoE {INDICATOR_LABELS[indicator_name]} ({series_code})...")
            try:
                gilt_df = fetch_boe_gilt_yield(
                    tenor=tenor, start_date=boe_start_date, use_cache=use_cache, force_refresh=force_refresh
                )
                storage.save_macro_series(indicator_name, gilt_df, source=f"Bank of England IADB ({series_code})")
                summary[indicator_name] = {
                    "count": len(gilt_df), "latest_date": gilt_df.iloc[-1]["date"],
                    "latest_value": gilt_df.iloc[-1]["value"], "error": None,
                }
            except Exception as e:
                print(f"  [error] {e}")
                summary[indicator_name] = {"count": 0, "latest_date": None, "latest_value": None, "error": str(e)}

    return summary
