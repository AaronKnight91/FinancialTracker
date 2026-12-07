"""
Imports broker transaction history exports into per-portfolio SQLite tables.

Currently supports Freetrade's transaction history CSV export format
(Title, Type, Timestamp, Ticker, ISIN, ... -- ORDER/DIVIDEND/TOP_UP/
INTEREST_FROM_CASH/CAPITAL/SPECIAL_DIVIDEND rows). If you use a different
broker, adapt `read_freetrade_csv` -- everything downstream (dedup, per-
portfolio tables, watchlist sync, ratio calculation) is broker-agnostic.

Each portfolio gets two tables of its own in data/market_data.db:
  - portfolio_<name>_transactions -- every transaction row, deduplicated
  - portfolio_<name>_ratios       -- latest fetched ratios for tickers held

Multiple portfolios (e.g. separate ISA/GIA accounts) stay fully separate --
importing into one never touches another's tables.

Deduplication: every transaction row is fingerprinted by hashing every
column's value together. Re-importing a file you've already loaded, or a
new export whose date range overlaps a previous one (the normal case for
"last 12 months" broker exports), inserts nothing new for the rows already
seen -- `row_hash` is the table's primary key, so SQLite's INSERT OR IGNORE
enforces this rather than relying on manual comparison logic.

Caveat: TOP_UP and INTEREST_FROM_CASH rows don't carry a broker-assigned
order ID, so their fingerprint is based on timestamp + amount + type. Two
genuinely separate interest payments of the same amount at the exact same
timestamp (not realistically possible for real broker data, which timestamps
to the second) would be indistinguishable and treated as one -- an inherent
limit of the export format, not something dedup logic can work around.
"""
import hashlib
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

import data.storage as storage
from config import DEFAULT_BENCHMARK, HISTORY_DB_PATH
from data.universe import to_yahoo_ticker

# The columns Freetrade's transaction history export uses. Order doesn't
# matter for parsing (pandas reads by header name), but this is also used
# to build the transactions table schema and to validate an uploaded file
# actually looks like a Freetrade export before we try to process it.
FREETRADE_COLUMNS = [
    "Title", "Type", "Timestamp", "Account Currency", "Total Amount", "Buy / Sell",
    "Ticker", "ISIN", "Price per Share in Account Currency", "Stamp Duty", "Quantity",
    "Venue", "Order ID", "Order Type", "Instrument Currency", "Total Shares Amount",
    "Price per Share", "FX Rate", "Base FX Rate", "FX Fee (BPS)", "FX Fee Amount",
    "Dividend Ex Date", "Dividend Pay Date", "Dividend Eligible Quantity",
    "Dividend Amount Per Share", "Dividend Gross Distribution Amount",
    "Dividend Net Distribution Amount", "Dividend Withheld Tax Percentage",
    "Dividend Withheld Tax Amount",
]

RATIOS_TABLE_COLUMNS = [
    "ticker", "run_date", "name", "asset_class", "currency", "market_cap",
    "trailing_pe", "forward_pe", "price_to_book", "dividend_yield", "beta",
    "debt_to_equity", "return_on_equity", "profit_margin", "source",
]


def _snake_case(col: str) -> str:
    """Convert a CSV column title such as "Buy / Sell" into a SQL-friendly name like "buy_sell"."""
    col = col.strip().lower()
    col = re.sub(r"[^a-z0-9]+", "_", col)
    return col.strip("_")


def sanitize_table_name(name: str) -> str:
    """Turns a free-text portfolio name into a safe SQL table name fragment.
    Table names can't be parameterised like values can, so this is the only
    thing standing between a portfolio name and a SQL-injection-shaped bug --
    keep it strict (alphanumeric + underscore only)."""
    slug = re.sub(r"[^a-zA-Z0-9_]+", "_", name.strip()).strip("_").lower()
    if not slug:
        raise ValueError(f"'{name}' doesn't contain any usable characters for a portfolio/table name")
    return slug


def transactions_table_name(portfolio_name: str) -> str:
    """Name of the SQLite table holding a portfolio's imported transactions."""
    return f"portfolio_{sanitize_table_name(portfolio_name)}_transactions"


def ratios_table_name(portfolio_name: str) -> str:
    """Name of the SQLite table holding a portfolio's dated ratio snapshots."""
    return f"portfolio_{sanitize_table_name(portfolio_name)}_ratios"


@contextmanager
def _connect():
    """Open the history database (creating its folder if needed), commit on success and always close it."""
    Path(HISTORY_DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(HISTORY_DB_PATH)
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _row_hash(row: pd.Series) -> str:
    """A stable fingerprint of every field in the row -- two rows with
    identical values everywhere (the normal case when the same transaction
    appears in two overlapping export files) hash to the same value."""
    raw = "|".join("" if pd.isna(v) else str(v) for v in row.values)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def read_freetrade_csv(path: str) -> pd.DataFrame:
    """Reads and validates a Freetrade transaction export, adding row_hash
    (for dedup) and source_file (for traceability) columns."""
    try:
        df = pd.read_csv(path, encoding="utf-8-sig")   # utf-8-sig also drops the BOM Excel adds
    except UnicodeDecodeError:
        df = pd.read_csv(path, encoding="cp1252")      # a CSV re-saved by older Excel on Windows

    missing = [c for c in FREETRADE_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(
            f"{path} doesn't look like a Freetrade transaction export -- "
            f"missing expected column(s): {', '.join(missing)}"
        )

    df.columns = [_snake_case(c) for c in df.columns]
    df["row_hash"] = df.apply(_row_hash, axis=1)
    df["source_file"] = Path(path).name
    return df


def init_portfolio_tables(portfolio_name: str) -> None:
    """Create a portfolio's transactions and ratios tables if they do not exist yet.

    The transactions table has one TEXT column per Freetrade export column plus row_hash
    (primary key, used to skip duplicate rows) and source_file.
    """
    tx_table = transactions_table_name(portfolio_name)
    ratios_table = ratios_table_name(portfolio_name)
    with _connect() as conn:
        cols_sql = ", ".join(f'"{_snake_case(c)}" TEXT' for c in FREETRADE_COLUMNS)
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS "{tx_table}" (
                row_hash TEXT PRIMARY KEY,
                source_file TEXT,
                {cols_sql}
            )
        """)
        conn.execute(f"""
            CREATE TABLE IF NOT EXISTS "{ratios_table}" (
                ticker TEXT NOT NULL,
                run_date TEXT NOT NULL,
                name TEXT,
                asset_class TEXT,
                currency TEXT,
                market_cap REAL,
                trailing_pe REAL,
                forward_pe REAL,
                price_to_book REAL,
                dividend_yield REAL,
                beta REAL,
                debt_to_equity REAL,
                return_on_equity REAL,
                profit_margin REAL,
                source TEXT,
                PRIMARY KEY (ticker, run_date)
            )
        """)


def import_transactions(portfolio_name: str, csv_paths: list) -> dict:
    """Imports one or more Freetrade CSV exports into a portfolio's
    transactions table. Safe to call repeatedly, including with files whose
    date ranges overlap previous imports -- exact-duplicate rows are
    silently skipped via row_hash. Returns a summary dict, including every
    distinct ticker seen (across this call's files AND everything already
    stored for this portfolio from earlier imports)."""
    init_portfolio_tables(portfolio_name)
    tx_table = transactions_table_name(portfolio_name)

    total_rows = 0
    inserted = 0
    # Every table column, in order; row_hash is the primary key that makes re-imports idempotent.
    all_cols = ["row_hash", "source_file"] + [_snake_case(c) for c in FREETRADE_COLUMNS]
    col_list = ", ".join(f'"{c}"' for c in all_cols)
    placeholders = ", ".join("?" for _ in all_cols)

    with _connect() as conn:
        for path in csv_paths:
            df = read_freetrade_csv(path)
            total_rows += len(df)
            for _, row in df.iterrows():
                values = [row.get(c) for c in all_cols]
                # INSERT OR IGNORE: a row whose hash already exists is skipped (rowcount 0) instead of failing.
                cur = conn.execute(
                    f'INSERT OR IGNORE INTO "{tx_table}" ({col_list}) VALUES ({placeholders})',
                    values,
                )
                if cur.rowcount:
                    inserted += 1

    return {
        "rows_seen": total_rows,
        "rows_inserted": inserted,
        "rows_duplicate": total_rows - inserted,
    }


def get_portfolio_tickers(portfolio_name: str) -> dict:
    """Returns {yahoo_ticker: company_name} for every distinct ticker ever
    recorded in this portfolio's transaction history (across all imports)."""
    tx_table = transactions_table_name(portfolio_name)
    with _connect() as conn:
        try:
            df = pd.read_sql_query(
                f'SELECT DISTINCT ticker, title FROM "{tx_table}" '
                f'WHERE ticker IS NOT NULL AND TRIM(ticker) != \'\'',
                conn,
            )
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            return {}  # portfolio hasn't been created yet

    result = {}
    for _, row in df.iterrows():
        yahoo_ticker = to_yahoo_ticker(str(row["ticker"]))
        result[yahoo_ticker] = str(row["title"]) if pd.notna(row["title"]) else yahoo_ticker
    return result


def save_portfolio_ratios(portfolio_name: str, records: list) -> None:
    """Upsert dated ratio snapshots for a portfolio, keyed by (ticker, run_date).

    Only the columns in RATIOS_TABLE_COLUMNS are kept; anything else in a record is ignored.
    """
    init_portfolio_tables(portfolio_name)
    ratios_table = ratios_table_name(portfolio_name)
    if not records:
        return
    with _connect() as conn:
        for record in records:
            clean = {k: record.get(k) for k in RATIOS_TABLE_COLUMNS if k in record}
            cols = ", ".join(f'"{k}"' for k in clean)
            placeholders = ", ".join("?" for _ in clean)
            conn.execute(
                f'INSERT OR REPLACE INTO "{ratios_table}" ({cols}) VALUES ({placeholders})',
                list(clean.values()),
            )


def portfolio_ratios(portfolio_name: str) -> pd.DataFrame:
    """Latest ratios snapshot for every ticker in a portfolio."""
    ratios_table = ratios_table_name(portfolio_name)
    query = f"""
        SELECT r.*
        FROM "{ratios_table}" r
        INNER JOIN (
            SELECT ticker, MAX(run_date) AS max_date FROM "{ratios_table}" GROUP BY ticker
        ) latest ON r.ticker = latest.ticker AND r.run_date = latest.max_date
    """
    with _connect() as conn:
        try:
            return pd.read_sql_query(query, conn)
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            return pd.DataFrame()


def ratios_history(portfolio_name: str) -> pd.DataFrame:
    """Every stored ratios snapshot for this portfolio (not just the latest
    per ticker) -- used to compare how a holding's fundamentals have moved
    between runs (see analysis/signals.py). Needs at least two separate
    run_dates per ticker to be useful for that; one-off imports only ever
    produce one. Re-running --import-portfolio monthly (even pointed at the
    same, already-imported export files -- new transaction rows aren't
    required, just the ratios refresh at the end of that command) is what
    actually builds this history up over time."""
    ratios_table = ratios_table_name(portfolio_name)
    with _connect() as conn:
        try:
            return pd.read_sql_query(f'SELECT * FROM "{ratios_table}" ORDER BY ticker, run_date', conn)
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            return pd.DataFrame()


def _parse_float(x) -> float:
    """Read a value as a float, treating anything unreadable (blank, None, text) as 0.0."""
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def net_holdings(portfolio_name: str) -> pd.DataFrame:
    """Net quantity currently held per ticker, reconstructed from this
    portfolio's own BUY/SELL order rows (quantity signed by the 'Buy / Sell'
    column). Dividend/interest/top-up rows don't change share count, so
    they're excluded here. Also returns net_invested (sum of buy amounts
    minus sell proceeds -- a simple cost basis, not adjusted for FX or
    stamp duty) and each ticker's first transaction date.

    Caveat: a stock split would show up as a sudden, spurious jump in net
    quantity unless the broker export itself reflects the post-split
    quantity retroactively -- not accounted for here."""
    tx_table = transactions_table_name(portfolio_name)
    empty = pd.DataFrame(columns=["ticker", "net_quantity", "net_invested", "first_transaction"])
    with _connect() as conn:
        try:
            df = pd.read_sql_query(
                f'SELECT "ticker", "buy_sell", "quantity", "total_amount", "timestamp" '
                f'FROM "{tx_table}" WHERE "type" = \'ORDER\' '
                f"AND ticker IS NOT NULL AND TRIM(ticker) != ''",
                conn,
            )
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            return empty

    if df.empty:
        return empty

    df["quantity"] = df["quantity"].apply(_parse_float)
    df["total_amount"] = df["total_amount"].apply(_parse_float)
    # Buys add, sells subtract; anything else (blank or unknown) is ignored.
    sign = df["buy_sell"].fillna("").str.upper().map({"BUY": 1, "SELL": -1}).fillna(0)
    df["signed_quantity"] = df["quantity"] * sign
    df["signed_amount"] = df["total_amount"] * sign  # net cash committed: +buys, -sell proceeds
    df["yahoo_ticker"] = df["ticker"].apply(to_yahoo_ticker)

    grouped = df.groupby("yahoo_ticker").agg(
        net_quantity=("signed_quantity", "sum"),
        net_invested=("signed_amount", "sum"),
        first_transaction=("timestamp", "min"),
    ).reset_index().rename(columns={"yahoo_ticker": "ticker"})
    grouped["first_transaction"] = pd.to_datetime(grouped["first_transaction"], errors="coerce")
    return grouped


_UK_TAX_YEAR_START = (4, 6)  # 6 April


def _uk_tax_year(date: pd.Timestamp) -> str:
    """e.g. '2024/25' for the UK tax year (6 Apr - 5 Apr) a date falls in."""
    if (date.month, date.day) < _UK_TAX_YEAR_START:
        start_year = date.year - 1
    else:
        start_year = date.year
    return f"{start_year}/{str(start_year + 1)[-2:]}"


def dividends_received(portfolio_name: str) -> pd.DataFrame:
    """Actual dividend payments received into this portfolio, straight from
    Freetrade's own DIVIDEND/SPECIAL_DIVIDEND export rows -- this is real
    money paid in, not a generic per-share estimate (that's
    projected_annual_income, below, which is a forward-looking guess)."""
    tx_table = transactions_table_name(portfolio_name)
    cols = ["ticker", "title", "timestamp", "amount", "tax_year"]
    with _connect() as conn:
        try:
            df = pd.read_sql_query(
                f'SELECT "ticker", "title", "timestamp", '
                f'"dividend_net_distribution_amount" AS amount '
                f'FROM "{tx_table}" WHERE "type" IN (\'DIVIDEND\', \'SPECIAL_DIVIDEND\')',
                conn,
            )
        except (sqlite3.OperationalError, pd.errors.DatabaseError):
            return pd.DataFrame(columns=cols)

    if df.empty:
        return pd.DataFrame(columns=cols)

    df["amount"] = df["amount"].apply(_parse_float)
    df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")
    df["tax_year"] = df["timestamp"].apply(lambda d: _uk_tax_year(d) if pd.notna(d) else None)
    df["ticker"] = df["ticker"].apply(to_yahoo_ticker)
    return df.sort_values("timestamp").reset_index(drop=True)


# Yahoo Finance quotes most LSE-listed instruments in pence ("GBp"), not
# pounds -- so a raw close multiplied by a share count overstates the value
# by 100x for those. Everything that turns a stored price into pounds goes
# through latest_price_gbp() below so that's handled in one place.
_PENCE_CODES = {"GBP": None, "GBp": 100.0, "GBX": 100.0, "GBx": 100.0}
_FX_FOR = {"USD": "GBPUSD=X", "EUR": "GBPEUR=X"}


def currency_map(portfolio_name: str) -> dict:
    """ticker -> Yahoo's reported currency code (e.g. 'GBp', 'GBP', 'USD'),
    from this portfolio's own stored ratios snapshots."""
    ratios = portfolio_ratios(portfolio_name)
    if ratios.empty or "currency" not in ratios.columns:
        return {}
    return {t: c for t, c in zip(ratios["ticker"], ratios["currency"], strict=True) if isinstance(c, str) and c.strip()}


def latest_price_gbp(ticker: str, currency: str = None):
    """Latest stored close converted to pounds per unit. Returns (price, note):
    price is None when it can't be determined; note explains any assumption
    or failure (None when there was nothing to flag)."""
    hist = storage.price_history(ticker)["close"].dropna()
    if hist.empty:
        return None, "no stored price"
    price = float(hist.iloc[-1])
    cur = (currency or "").strip()
    if cur in ("GBp", "GBX", "GBx"):
        return price / 100.0, None
    if cur == "GBP":
        return price, None
    if cur in _FX_FOR:
        fx = storage.price_history(_FX_FOR[cur])["close"].dropna()
        if fx.empty:
            return None, f"priced in {cur} but no stored {_FX_FOR[cur]} rate (fetch --asset-class fx)"
        return price / float(fx.iloc[-1]), None
    if not cur:
        if ticker.endswith(".L"):
            return price / 100.0, "currency unknown -- assumed pence (Yahoo's usual for .L)"
        return None, "currency unknown"
    return None, f"unsupported currency {cur}"


def projected_annual_income(portfolio_name: str) -> pd.DataFrame:
    """Rough forward estimate per currently-held ticker: net quantity x
    latest stored close price x current trailing dividend yield. This is a
    projection from today's yield, not a promise -- yields and dividend
    policies change, and it doesn't know about a cut/raise announced since
    the last fetch. Compare against dividends_received() for what was
    actually paid historically."""
    cols = ["ticker", "net_quantity", "price", "dividend_yield_pct", "projected_annual_income"]
    holdings = net_holdings(portfolio_name)
    holdings = holdings[holdings["net_quantity"] > 1e-9]
    if holdings.empty:
        return pd.DataFrame(columns=cols)

    ratios = portfolio_ratios(portfolio_name)
    yield_map = dict(zip(ratios["ticker"], ratios["dividend_yield"], strict=True)) if not ratios.empty else {}

    rows = []
    cur_map = currency_map(portfolio_name)
    for _, h in holdings.iterrows():
        ticker = h["ticker"]
        # Price in pounds (Yahoo quotes London shares in pence); None when no price is stored.
        price, _note = latest_price_gbp(ticker, cur_map.get(ticker))
        div_yield = yield_map.get(ticker)  # fraction, e.g. 0.045
        projected = h["net_quantity"] * price * div_yield if price is not None and div_yield is not None else None
        rows.append({
            "ticker": ticker,
            "net_quantity": round(h["net_quantity"], 4),
            "price": round(price, 4) if price is not None else None,
            "dividend_yield_pct": round(div_yield * 100, 2) if div_yield is not None else None,
            "projected_annual_income": round(projected, 2) if projected is not None else None,
        })
    return pd.DataFrame(rows)


def portfolio_performance(portfolio_name: str, benchmark_ticker: str = DEFAULT_BENCHMARK) -> dict:
    """Compares this portfolio's simple return (current value vs net amount
    invested) against a benchmark index's price return over the same
    window, from this portfolio's first-ever transaction to today.

    This is a money-multiple, NOT a time-weighted return: it doesn't correct
    for *when* money went in, so a portfolio built up gradually (regular
    top-ups) isn't directly comparable to a lump-sum benchmark return the
    way a proper time-weighted calculation would be. Treat it as a rough
    steer, not a precise performance attribution.

    Requires price history already in data/market_data.db for both the held
    tickers (populated by the normal watchlist/portfolio fetch) and the
    benchmark (populated by fetching it at least once, e.g.
    `--asset-class index`) -- tickers missing this are reported back rather
    than silently dropped."""
    holdings = net_holdings(portfolio_name)
    if holdings.empty:
        return {"error": f"No transactions found for portfolio '{portfolio_name}'."}

    held = holdings[holdings["net_quantity"] > 1e-9]
    current_value = 0.0
    unpriced_tickers = []
    cur_map = currency_map(portfolio_name)
    for _, h in held.iterrows():
        price, _note = latest_price_gbp(h["ticker"], cur_map.get(h["ticker"]))
        if price is None:
            unpriced_tickers.append(h["ticker"])
            continue
        current_value += price * h["net_quantity"]

    net_invested = holdings["net_invested"].sum()
    first_date = holdings["first_transaction"].min()

    bench_hist = storage.price_history(benchmark_ticker)["close"].dropna()
    bench_return, bench_start_date = None, None
    if not bench_hist.empty and pd.notna(first_date):
        # Transaction timestamps carry a time-of-day; daily price history is
        # indexed at midnight. Normalize both to calendar dates before
        # comparing, or a transaction made any time after 00:00 on its own
        # first day would wrongly exclude that day's price point.
        # Freetrade timestamps end in "Z" (timezone-aware) while the stored
        # price index is timezone-naive; comparing the two raises a TypeError,
        # so drop the timezone (keeping UTC wall-clock time) first.
        first_ts = pd.Timestamp(first_date)
        if first_ts.tzinfo is not None:
            first_ts = first_ts.tz_convert("UTC").tz_localize(None)
        first_date_normalized = first_ts.normalize()
        bench_window = bench_hist[bench_hist.index >= first_date_normalized]
        if not bench_window.empty:
            bench_return = (bench_hist.iloc[-1] / bench_window.iloc[0] - 1) * 100
            bench_start_date = bench_window.index[0].strftime("%Y-%m-%d")

    portfolio_return = (current_value / net_invested - 1) * 100 if net_invested else None

    return {
        "portfolio_name": portfolio_name,
        "first_transaction_date": first_date.strftime("%Y-%m-%d") if pd.notna(first_date) else None,
        "net_invested": round(net_invested, 2),
        "current_value": round(current_value, 2),
        "portfolio_return_pct": round(portfolio_return, 2) if portfolio_return is not None else None,
        "benchmark_ticker": benchmark_ticker,
        "benchmark_return_pct": round(bench_return, 2) if bench_return is not None else None,
        "benchmark_start_date": bench_start_date,
        "unpriced_tickers": unpriced_tickers,
    }


def list_portfolios() -> list:
    """Portfolio names discovered from the tables that actually exist."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'portfolio_%_transactions'"
        ).fetchall()
    names = []
    for (table_name,) in rows:
        if table_name.startswith("portfolio_") and table_name.endswith("_transactions"):
            names.append(table_name[len("portfolio_"):-len("_transactions")])
    return sorted(names)
