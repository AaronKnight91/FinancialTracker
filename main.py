"""
LSE Analyzer CLI.

Usage:
    python main.py
    python main.py --sort div_yield
    python main.py --watchlist my_list.json
    python main.py --asset-class etf
    python main.py --all
    python main.py --refresh
    python main.py --screen --max-pe 15 --min-div-yield 3
    python main.py --history
    python main.py --graham
    python main.py --asset-class company --graham --graham-only
    python main.py --all --graham-top 10            # top 10 most desirable Graham picks, right now
    python main.py --discover --graham-top 10        # same, but scanning the whole FTSE 100+250 first
    python main.py --discover                      # scan the FTSE 100+250 for Graham passers
    python main.py --discover --discover-limit 30   # quick test run on a subset
    python main.py --discover --discover-include-smallcap  # broader: ~530 companies, adds FTSE Index column
    python main.py --dividends                      # full dividend payment history + summary columns
    python main.py --import-portfolio my_isa.csv --portfolio-name ISA
    python main.py --import-portfolio jan.csv feb.csv mar.csv --portfolio-name ISA
    python main.py --import-portfolio --portfolio-name ISA   # scans BROKER_EXPORTS_DIR/ISA/
    python main.py --import-portfolio                        # no name: imports every portfolio subfolder
    python main.py --import-portfolio ~/Downloads/exports --portfolio-name ISA  # scans a specific folder
    python main.py --list-portfolios
    python main.py --list-delisted                   # export Wikipedia's formerly-listed LSE companies
    python main.py --macro                           # update + show BoE Bank Rate, CPI inflation, gilt yields
    python main.py --macro --macro-measure cpih       # use CPIH instead of CPI as the inflation measure
    python main.py --asset-class commodity            # gold/silver/platinum/oil/etc futures (USD)
    python main.py --asset-class investment_trust     # curated list of major LSE-listed investment trusts
    python main.py --asset-class fund                 # OEICs/unit trusts you've added to config.py's FUNDS dict
    python main.py --asset-class index                 # FTSE 100/250/All-Share
    python main.py --asset-class fx                    # GBP/USD, GBP/EUR
    python main.py --news AV.L                        # recent news headlines for a ticker
    python main.py --news AV.L --news-count 15
    python main.py --portfolio-income --portfolio-name ISA     # dividends received + projected forward income
    python main.py --portfolio-performance --portfolio-name ISA               # vs FTSE All-Share (default)
    python main.py --portfolio-performance --portfolio-name ISA --benchmark ^FTSE  # vs FTSE 100 instead
    python main.py --isa-projection --portfolio-name ISA --monthly-topup 200  # growth/dividend scenarios + chart
    python main.py --isa-projection --portfolio-name ISA --monthly-topup 300 --dividend-target 500,1000,1500
    python main.py --highlights                        # monthly Buy/Hold/Sell screen, every imported portfolio
    python main.py --allocation --portfolio-name ISA   # stocks/bonds/cash/gold split vs Graham's 50/50
    python main.py --allocation --portfolio-name ISA --allocation-preset permanent --monthly-topup 300
    python main.py --allocation --portfolio-name ISA --target-allocation stocks=70,bonds=25,gold=5 --monthly-expenses 1800
    python main.py --check-deps                        # are all required Python packages installed?
    python main.py --install-deps                      # ...and pip-install whatever is missing
"""
# Runs first, before pandas/yfinance are imported, so a missing package gives a clear message
# (or an install prompt at a terminal) rather than a ModuleNotFoundError traceback.
from setup_check import bootstrap

bootstrap()

import argparse
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
from tabulate import tabulate

import analysis.allocation as allocation
import analysis.signals as signals
import data.dividends as dividends
import data.macro as macro
import data.news as news
import data.portfolio as portfolio
import data.storage as storage
import data.universe as universe
from analysis.graham import CRITERIA_LABELS, DEFAULT_MIN_MARKET_CAP, graham_screen, rank_desirable
from analysis.ratios import build_dataframe, format_for_display, screen, sort_dataframe, with_trailing_returns
from config import (
    ALL_INSTRUMENTS,
    ASSET_CLASSES,
    BROKER_EXPORTS_DIR,
    CACHE_TTL_HOURS,
    DEFAULT_BENCHMARK,
    DEFAULT_WATCHLIST_PATH,
    OUTPUT_DIR,
    asset_class_for,
)
from data.fetchers import get_watchlist_fundamentals
from version import __version__


def load_watchlist(path) -> dict:
    """Returns {ticker: name}. Falls back to ticker as its own name if the
    JSON only has a flat list (keeps the original watchlist.json format working)."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    tickers = data["watchlist"]
    return {t: ALL_INSTRUMENTS.get(t, t) for t in tickers}


def resolve_csv_paths(paths: list, default_dir: Path) -> list:
    """Expands a mix of file paths and directory paths into a flat list of
    CSV file paths. An empty/missing `paths` falls back to scanning
    `default_dir` (BROKER_EXPORTS_DIR, or --broker-exports-dir override)."""
    if not paths:
        paths = [str(default_dir)]

    resolved = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            found = sorted(p.glob("*.csv"))
            if not found:
                print(f"  [warn] No CSV files found in directory: {p}")
            resolved.extend(str(f) for f in found)
        elif p.is_file():
            resolved.append(str(p))
        else:
            print(f"  [warn] Path not found, skipping: {p}")
    return resolved


def add_missing_to_watchlist(portfolio_tickers: dict, watchlist_path: str) -> list:
    """Adds any ticker from portfolio_tickers not already present in the
    watchlist JSON file, and writes the file back. Returns the tickers
    actually added (empty if everything was already there)."""
    path = Path(watchlist_path)
    if path.exists():
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {"watchlist": []}

    existing = set(data.get("watchlist", []))
    added = [t for t in portfolio_tickers if t not in existing]
    if added:
        data["watchlist"] = data.get("watchlist", []) + added
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    return added


def parse_args():
    """Define every command-line option and return the parsed arguments."""
    parser = argparse.ArgumentParser(description="Screen LSE-listed companies, ETFs, ETCs, and gilt ETFs on valuation ratios.")
    parser.add_argument("--watchlist", default=str(DEFAULT_WATCHLIST_PATH), help="Path to watchlist JSON file")
    parser.add_argument("--asset-class", choices=list(ASSET_CLASSES.keys()), default=None,
                         help="Use the full built-in list for one asset class instead of the watchlist file")
    parser.add_argument("--all", action="store_true", help="Use every configured instrument across all asset classes")
    parser.add_argument("--sort", default="pe", choices=["pe", "pb", "div_yield", "roe", "market_cap"])
    parser.add_argument("--refresh", action="store_true", help="Ignore cache and force fresh data fetch")
    parser.add_argument("--screen", action="store_true", help="Apply screening filters instead of just listing")
    parser.add_argument("--max-pe", type=float, default=None)
    parser.add_argument("--min-div-yield", type=float, default=None, help="Percent, e.g. 3 for 3%%")
    parser.add_argument("--max-pb", type=float, default=None)
    parser.add_argument("--min-roe", type=float, default=None, help="Percent, e.g. 10 for 10%%")
    parser.add_argument("--history", action="store_true", help="Include trailing 1m/3m/6m/1y price returns")
    parser.add_argument("--graham", action="store_true",
                         help="Evaluate each company against Benjamin Graham's defensive-investor criteria (see README for caveats)")
    parser.add_argument("--graham-only", action="store_true",
                         help="With --graham, show only companies that pass every evaluable Graham criterion "
                              "(ranked by desirability -- see --graham-top)")
    parser.add_argument("--graham-top", type=int, default=None, metavar="N",
                         help="Show only the N most desirable Graham passers, ranked by how many criteria "
                              "were actually evaluated, then by Graham Number (P/E x P/B, ascending), then "
                              "dividend yield. Implies --graham and --graham-only")
    parser.add_argument("--graham-min-market-cap", type=float, default=None,
                         help="Override the 'adequate size' market cap floor used by --graham (default £100M)")
    parser.add_argument("--discover", action="store_true",
                         help="Scan the whole FTSE 100+250 universe for Graham passers, instead of a fixed "
                              "watchlist (see --discover-include-smallcap for broader coverage)")
    parser.add_argument("--discover-source", choices=["wikipedia", "fmp"], default="wikipedia",
                         help="Where to source the universe of tickers to scan (fmp requires FMP_API_KEY, falls back to wikipedia)")
    parser.add_argument("--discover-ftse100-only", action="store_true",
                         help="With --discover, scan only the FTSE 100 (faster) instead of FTSE 100+250")
    parser.add_argument("--discover-include-smallcap", action="store_true",
                         help="With --discover, also scan the FTSE SmallCap Index (~180 more companies, "
                              "ranked 351st-619th on the Main Market) -- gets close to the full FTSE "
                              "All-Share for free. Adds a 'FTSE Index'/ftse_index column showing which "
                              "index each company came from. Slower: roughly 50%% more companies to fetch")
    parser.add_argument("--discover-limit", type=int, default=None,
                         help="With --discover, cap the number of companies scanned (useful for a quick test run)")
    parser.add_argument("--discover-refresh-universe", action="store_true",
                         help="Force re-fetching the ticker universe instead of using the local cache (~30 day TTL)")
    parser.add_argument("--discover-show-all", action="store_true",
                         help="With --discover, show every company scanned, not just those that pass Graham's criteria")
    parser.add_argument("--prefilter-max-pe", type=float, default=20.0,
                         help="With --discover, only run full (slow) Graham checks on companies at or below this P/E first (default 20)")
    parser.add_argument("--prefilter-max-pb", type=float, default=2.5,
                         help="With --discover, only run full (slow) Graham checks on companies at or below this P/B first (default 2.5)")
    parser.add_argument("--dividends", action="store_true",
                         help="Fetch full dividend payment history for each instrument (falls back to FMP "
                              "if yfinance's coverage is thin and FMP_API_KEY is set), add summary columns, "
                              "and export the full payment history to output/")
    parser.add_argument("--import-portfolio", nargs="*", metavar="PATH", default=None,
                         help="Import Freetrade transaction history CSV export(s) into a portfolio. Accepts "
                              "explicit file/directory paths, or no paths at all -- with --portfolio-name, "
                              "scans <BROKER_EXPORTS_DIR>/<name>/ for CSVs; with neither, treats "
                              "BROKER_EXPORTS_DIR as containing one subfolder per portfolio and imports all "
                              "of them. Duplicate rows across files are automatically skipped")
    parser.add_argument("--broker-exports-dir", default=None,
                         help=f"Base directory for broker exports, one subfolder per portfolio "
                              f"(default: BROKER_EXPORTS_DIR env var, currently {BROKER_EXPORTS_DIR}) -- "
                              f"e.g. <this>/ISA/*.csv, <this>/GIA/*.csv")
    parser.add_argument("--portfolio-name", default=None,
                         help="Name of the portfolio to import/target (also the subfolder name under "
                              "--broker-exports-dir when no explicit path is given); omit entirely with "
                              "--import-portfolio to batch-import every portfolio subfolder found")
    parser.add_argument("--list-portfolios", action="store_true",
                         help="List portfolios that have been imported so far, then exit")
    parser.add_argument("--list-delisted", action="store_true",
                         help="Export Wikipedia's list of companies formerly listed on the LSE (name + wiki "
                              "link only -- no tickers or market data, and NOT fed into --discover/--graham, "
                              "since delisted companies generally have no fetchable price data). Non-exhaustive: "
                              "only companies notable enough for a Wikipedia article are included")
    parser.add_argument("--list-delisted-refresh", action="store_true",
                         help="With --list-delisted, force re-fetching from Wikipedia instead of using the "
                              "local cache (~30 day TTL)")
    parser.add_argument("--macro", action="store_true",
                         help="Update and show UK macro indicators: the Bank of England's Bank Rate "
                              "(base rate), CPI/CPIH inflation, and 20-year gilt yields (nominal, real, "
                              "and implied breakeven inflation). Fetched from the BoE's and ONS's free "
                              "public databases and accumulated over time in data/market_data.db, same as "
                              "--dividends does for dividend history -- run this monthly (e.g. via "
                              "run_monthly.sh) to build up a track record")
    parser.add_argument("--macro-measure", choices=["cpi", "cpih"], default="cpi",
                         help="Which inflation measure to track: 'cpi' (default, the measure tied to the "
                              "BoE's 2%% inflation target) or 'cpih' (ONS's own preferred headline measure, "
                              "which also includes owner-occupiers' housing costs)")
    parser.add_argument("--macro-refresh", action="store_true",
                         help="With --macro, bypass the cache and re-fetch from the BoE/ONS")
    parser.add_argument("--macro-since", type=int, default=None, metavar="YEAR",
                         help="With --macro, only fetch Bank Rate/gilt yield history from this year onwards "
                              "(default: full history back to 1975). Doesn't affect inflation, which the "
                              "ONS always returns in full")
    parser.add_argument("--macro-no-gilt-yields", action="store_true",
                         help="With --macro, skip the 20-year gilt yield series (fetches Bank Rate and "
                              "inflation only)")
    parser.add_argument("--news", metavar="TICKER", default=None,
                         help="Show recent news headlines for a single ticker (via Yahoo Finance's own news "
                              "aggregation -- general financial press, NOT the LSE's Regulatory News Service/RNS; "
                              "see data/news.py's docstring for why RNS itself isn't fetchable here for free)")
    parser.add_argument("--news-count", type=int, default=8, help="With --news, how many headlines to show (default 8)")
    parser.add_argument("--portfolio-income", action="store_true",
                         help="With --portfolio-name: dividends actually received (from the broker export itself, "
                              "grouped by UK tax year and ticker) plus a rough projected forward annual income "
                              "based on current holdings and yield")
    parser.add_argument("--portfolio-performance", action="store_true",
                         help="With --portfolio-name: compare this portfolio's simple return (current value vs "
                              "net amount invested) against a benchmark index's return over the same period. "
                              "Not a time-weighted return -- see the output's caveat")
    parser.add_argument("--benchmark", default=None, metavar="TICKER",
                         help=f"With --portfolio-performance, which index to compare against "
                              f"(default: {DEFAULT_BENCHMARK}, FTSE All-Share)")
    parser.add_argument("--isa-projection", action="store_true",
                         help="With --portfolio-name: scenario projection of this portfolio's value (current "
                              "value + monthly top-ups at assumed growth rates) and dividend income (at "
                              "assumed dividend growth rates), with a chart. An illustration, not a forecast")
    parser.add_argument("--monthly-topup", type=float, default=0.0, metavar="GBP",
                         help="With --isa-projection: amount added each month (default 0)")
    parser.add_argument("--years", type=int, default=20, help="With --isa-projection: horizon in years (default 20)")
    parser.add_argument("--growth-rates", default="3,5,7", metavar="LIST",
                         help="With --isa-projection: annual total-return scenarios in %%, comma-separated (default 3,5,7)")
    parser.add_argument("--dividend-growth", default="3,5,7", metavar="LIST",
                         help="With --isa-projection: annual dividend growth scenarios in %%, comma-separated (default 3,5,7)")
    parser.add_argument("--inflation", type=float, default=None, metavar="PCT",
                         help="With --isa-projection: assumed annual inflation %% for the inflation-adjusted "
                              "charts (default: latest stored ONS CPI from --macro, else 2.0)")
    parser.add_argument("--dividend-target", default=None, metavar="LIST",
                         help="With --isa-projection: monthly dividend income targets in GBP, comma-separated "
                              "(e.g. 500,1000,1500). Shows capital needed, whether you're on track, and the extra "
                              "monthly top-up needed if not; targets are drawn on the charts")
    parser.add_argument("--target-yield", type=float, default=None, metavar="PCT",
                         help="With --dividend-target: portfolio yield %% to size targets with "
                              "(default: your portfolio's current projected yield)")
    parser.add_argument("--target-years", type=int, default=None,
                         help="With --dividend-target: horizon to hit targets by (default: --years)")
    parser.add_argument("--targets-nominal", action="store_true",
                         help="Treat dividend targets as fixed future pounds instead of today's money "
                              "(default: today's money, so the nominal target rises with inflation)")
    parser.add_argument("--version", action="version", version=f"lse_analyzer {__version__}")
    parser.add_argument("--check-deps", action="store_true",
                         help="Report whether the required Python packages are installed, then exit "
                              "(see requirements.txt; exit code 1 if anything is missing/outdated)")
    parser.add_argument("--install-deps", action="store_true",
                         help="pip-install any missing/outdated required packages, then exit. "
                              "Set LSE_AUTO_INSTALL=1 to do this automatically on any run; "
                              "LSE_SKIP_DEP_CHECK=1 skips the startup check")
    parser.add_argument("--highlights", action="store_true",
                         help="Monthly Buy/Hold/Sell highlights across every imported portfolio: Buy = a "
                              "watchlist ticker you don't hold that passes the Graham screen right now; "
                              "Sell (for a held ticker) = fails Graham now, price down sharply vs your own "
                              "cost basis, an implied dividend-rate drop vs last run, or no longer fetchable "
                              "at all. A transparent rules-based screen, not investment advice -- see "
                              "analysis/signals.py and the README for exactly what triggers each label")
    parser.add_argument("--allocation", action="store_true",
                         help="With --portfolio-name: split the portfolio into stocks / bonds / cash / gold, "
                              "compare to a target (--allocation-preset or --target-allocation), and show what "
                              "to buy/sell -- or, with --monthly-topup, where to point new money without "
                              "selling. Rules of thumb, not advice -- see analysis/allocation.py")
    parser.add_argument("--allocation-preset", default="graham",
                         choices=sorted(allocation.PRESETS),
                         help="With --allocation: target split to compare against (default: graham = 50/50 "
                              "stocks/bonds, allowed 25-75%% stocks)")
    parser.add_argument("--target-allocation", default=None, metavar="SPEC",
                         help="With --allocation: your own target instead of a preset, e.g. "
                              "stocks=60,bonds=30,cash=5,gold=5 (must sum to 100)")
    parser.add_argument("--cash-balance", type=float, default=0.0, metavar="GBP",
                         help="With --allocation: uninvested cash inside the portfolio (the Freetrade export "
                              "doesn't include it), counted in the cash bucket")
    parser.add_argument("--monthly-expenses", type=float, default=None, metavar="GBP",
                         help="With --allocation: your essential monthly spending, to print a 3-6 month "
                              "emergency-fund range (kept OUTSIDE the investment split, in easy-access cash)")
    parser.add_argument("--no-save", action="store_true", help="Don't write a CSV snapshot to output/")
    parser.add_argument("--output-dir", default=None,
                         help=f"Directory to save CSV outputs to (default: OUTPUT_DIR env var, "
                              f"currently {OUTPUT_DIR})")
    return parser.parse_args()


def import_and_process_portfolio(portfolio_name: str, csv_paths: list, args) -> None:
    """Imports transaction CSVs for one portfolio, syncs the watchlist, fetches
    fundamentals, saves ratios, and prints the result. Used both for a single
    --portfolio-name import and for the batch (one-folder-per-portfolio) case."""
    print(f"\n=== Portfolio: {portfolio_name} ===")
    print(f"Importing {len(csv_paths)} file(s):")
    for p in csv_paths:
        print(f"  - {p}")

    summary = portfolio.import_transactions(portfolio_name, csv_paths)
    print(f"  {summary['rows_seen']} transaction rows read: "
          f"{summary['rows_inserted']} new, "
          f"{summary['rows_duplicate']} already present (skipped as duplicates).\n")

    portfolio_tickers = portfolio.get_portfolio_tickers(portfolio_name)
    print(f"{len(portfolio_tickers)} distinct tickers held in this portfolio's history.")

    added = add_missing_to_watchlist(portfolio_tickers, args.watchlist)
    if added:
        print(f"Added {len(added)} new ticker(s) to {args.watchlist}: {', '.join(added)}")
    else:
        print(f"No new tickers to add to {args.watchlist} -- all already present.")

    print(f"\nFetching fundamentals for {len(portfolio_tickers)} portfolio tickers...")
    records = get_watchlist_fundamentals(portfolio_tickers, use_cache=not args.refresh)
    port_df = build_dataframe(records)
    port_df["asset_class"] = port_df["ticker"].apply(asset_class_for)

    missing = port_df[port_df["name"].isna()]["ticker"].tolist() if "name" in port_df.columns else []
    if missing:
        print(f"Warning: no data returned for: {', '.join(missing)} (check ticker or data source availability)\n")

    run_date = datetime.now().strftime("%Y-%m-%d")
    ratio_records = []
    for _, row in port_df.iterrows():
        record = row.to_dict()
        record["run_date"] = run_date
        ratio_records.append(record)
    portfolio.save_portfolio_ratios(portfolio_name, ratio_records)

    ratios_table = portfolio.ratios_table_name(portfolio_name)
    print(f"Saved ratios for {len(ratio_records)} companies to the '{ratios_table}' table "
          f"in data/market_data.db.\n")

    display_df = format_for_display(port_df)
    print(tabulate(display_df, headers="keys", tablefmt="simple", showindex=False))


def main():
    """Entry point: run the command-line request selected by the flags.

    First come the one-off reports, each of which prints its result and returns: --news,
    --portfolio-income, --portfolio-performance, --isa-projection, --allocation, --highlights,
    --list-portfolios, --list-delisted, --macro and --import-portfolio. Otherwise this is a
    normal run: pick the instruments (--discover, --all, --asset-class or the watchlist file),
    fetch their fundamentals, add trailing returns / the Graham screen / dividend history if
    asked, apply --screen filters, sort, print a table and (unless --no-save) save a CSV.
    """
    args = parse_args()
    # --output-dir on the command line beats OUTPUT_DIR from .env, which beats the ./output default.
    output_dir = Path(args.output_dir) if args.output_dir else OUTPUT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    # --graham-top N implies the Graham screen, showing passers only, ranked.
    if args.graham_top is not None:
        args.graham = True
        args.graham_only = True  # --graham-top always means "passers only, ranked"

    # --- Report: recent news headlines for one ticker (then stop) ---
    if args.news:
        ticker = args.news
        print(f"Fetching recent news for {ticker} (via Yahoo Finance)...\n")
        items = news.fetch_news(ticker, count=args.news_count)
        if not items:
            print(f"No news found for {ticker} (or the fetch failed -- see any [warn] above).")
            return
        for item in items:
            when = f" ({item['published']})" if item["published"] else ""
            by = f" -- {item['publisher']}" if item["publisher"] else ""
            print(f"- {item['title']}{by}{when}")
            if item["link"]:
                print(f"    {item['link']}")
        print(f"\n{len(items)} headline(s). This is general financial press coverage via Yahoo Finance, "
              f"not the LSE's official Regulatory News Service (RNS) -- for company results/trading "
              f"updates/director dealings, use the LSE's own News Explorer "
              f"(https://www.londonstockexchange.com/news?tab=news-explorer) or the company's own IR page.")
        return

    # --- Report: dividends received and projected forward income for a portfolio ---
    if args.portfolio_income:
        if not args.portfolio_name:
            print("--portfolio-income needs --portfolio-name <name> (see --list-portfolios for what's available).")
            return
        received = portfolio.dividends_received(args.portfolio_name)
        projected = portfolio.projected_annual_income(args.portfolio_name)

        print(f"=== Dividend income: {args.portfolio_name} ===\n")
        if received.empty:
            print("No dividend payments recorded for this portfolio yet.\n")
        else:
            total = received["amount"].sum()
            print(f"Actually received to date: £{total:,.2f} across {len(received)} payment(s).\n")
            by_tax_year = received.groupby("tax_year")["amount"].sum().reset_index().sort_values("tax_year")
            by_tax_year.columns = ["UK Tax Year", "Total Received"]
            print(tabulate(by_tax_year, headers="keys", tablefmt="simple", showindex=False, floatfmt=".2f"))
            print()
            by_ticker = received.groupby("ticker")["amount"].sum().reset_index().sort_values("amount", ascending=False)
            by_ticker.columns = ["Ticker", "Total Received"]
            print(tabulate(by_ticker, headers="keys", tablefmt="simple", showindex=False, floatfmt=".2f"))
            print()

        if projected.empty or projected["projected_annual_income"].dropna().empty:
            print("No current holdings with both a stored price and a dividend yield to project from.")
        else:
            total_projected = projected["projected_annual_income"].dropna().sum()
            print(f"Projected forward annual income (current holdings x today's yield): "
                  f"~£{total_projected:,.2f}/year\n")
            display = projected.rename(columns={
                "ticker": "Ticker", "net_quantity": "Qty", "price": "Price",
                "dividend_yield_pct": "Yield %", "projected_annual_income": "Proj. Annual Income",
            })
            print(tabulate(display, headers="keys", tablefmt="simple", showindex=False, floatfmt=".2f"))
            print("\nProjection only -- based on today's yield and holdings, not a guarantee; "
                  "dividends can be cut, raised, or paid in a different currency than shown.")
        return

    # --- Report: portfolio return vs a benchmark index ---
    if args.portfolio_performance:
        if not args.portfolio_name:
            print("--portfolio-performance needs --portfolio-name <name> (see --list-portfolios for what's available).")
            return
        benchmark = args.benchmark or DEFAULT_BENCHMARK

        # Make sure the benchmark has stored price history -- fetch it if not,
        # same mechanism (and cache) as any other ticker in this project.
        if storage.price_history(benchmark)["close"].dropna().empty:
            print(f"No stored price history yet for benchmark {benchmark} -- fetching it now...")
            bench_name = ALL_INSTRUMENTS.get(benchmark, benchmark)
            get_watchlist_fundamentals({benchmark: bench_name}, use_cache=not args.refresh)

        result = portfolio.portfolio_performance(args.portfolio_name, benchmark_ticker=benchmark)
        if "error" in result:
            print(result["error"])
            return

        print(f"=== Performance: {result['portfolio_name']} vs {result['benchmark_ticker']} ===\n")
        print(f"Since first transaction ({result['first_transaction_date']}):")
        print(f"  Net invested:    £{result['net_invested']:,.2f}")
        print(f"  Current value:   £{result['current_value']:,.2f}")
        if result["portfolio_return_pct"] is not None:
            print(f"  Portfolio return: {result['portfolio_return_pct']:+.2f}%")
        else:
            print("  Portfolio return: n/a (no net amount invested to compare against)")

        if result["benchmark_return_pct"] is not None:
            print(f"\n{result['benchmark_ticker']} return since {result['benchmark_start_date']}: "
                  f"{result['benchmark_return_pct']:+.2f}%")
        else:
            print(f"\nNo usable {result['benchmark_ticker']} price history over this window -- try "
                  f"re-running (it's fetched above) or check the ticker is right.")

        if result["unpriced_tickers"]:
            print(f"\nNote: no stored price for {', '.join(result['unpriced_tickers'])} -- excluded from "
                  f"current value. Run a normal fetch for this portfolio first (e.g. re-import, or "
                  f"--asset-class/--watchlist covering these tickers) to pick them up.")

        print("\nThis is a simple money-multiple return (current value vs net cash put in), not a "
              "time-weighted return -- it doesn't correct for when contributions happened, so it's a "
              "rough steer against the benchmark, not a precise comparison.")
        return

    # --- Report: growth and dividend projections for a portfolio, with a chart ---
    if args.isa_projection:
        if not args.portfolio_name:
            print("--isa-projection needs --portfolio-name <name> (see --list-portfolios).")
            return
        import analysis.projection as projection
        try:
            growth_rates = projection.parse_rates(args.growth_rates)
            div_rates = projection.parse_rates(args.dividend_growth)
        except ValueError as e:
            print(f"Bad rate list: {e}")
            return

        perf = portfolio.portfolio_performance(args.portfolio_name)
        if "error" in perf:
            print(perf["error"])
            return
        current_value = perf["current_value"]
        if current_value <= 0:
            print("Current value is 0 -- fetch prices for this portfolio first (re-run --import-portfolio).")
            return
        if perf["unpriced_tickers"]:
            print(f"Note: no price for {', '.join(perf['unpriced_tickers'])} -- excluded from starting value.")

        income_df = portfolio.projected_annual_income(args.portfolio_name)
        current_income = float(income_df["projected_annual_income"].dropna().sum()) if not income_df.empty else 0.0

        proj = projection.build_projection(current_value, current_income, args.monthly_topup,
                                           args.years, growth_rates, div_rates)

        inflation = args.inflation
        if inflation is None:
            latest_cpi = storage.latest_macro_value("cpi_inflation")
            if latest_cpi is not None:
                inflation = float(latest_cpi["value"])
                print(f"Inflation assumption: {inflation:g}% (latest stored ONS CPI, {latest_cpi['date']}; "
                      f"override with --inflation)")
            else:
                inflation = 2.0
                print("Inflation assumption: 2.0% (no CPI stored yet -- run --macro, or pass --inflation)")
        else:
            print(f"Inflation assumption: {inflation:g}% (from --inflation)")
        real_proj = projection.deflate(proj, inflation)

        current_yield = current_income / current_value * 100
        print(f"=== Projection: {args.portfolio_name} ===")
        print(f"Starting value \u00a3{current_value:,.2f}, top-ups \u00a3{args.monthly_topup:,.2f}/month, "
              f"projected dividend income today ~\u00a3{current_income:,.2f}/year "
              f"({current_yield:.2f}% yield)\n")

        step = 5 if args.years > 10 else 1
        year_rows = [y for y in range(0, args.years + 1) if y % step == 0 or y == args.years]

        def _show(title, p):
            """Print a projection's value and annual dividend tables at the chosen year steps."""
            vt = p["value"].loc[[y * 12 for y in year_rows]].copy()
            vt.index = [f"Year {y}" for y in year_rows]
            dt = p["dividends"].loc[year_rows].copy()
            dt.index = [f"Year {y}" for y in year_rows]
            print(f"{title} -- projected value:")
            print(tabulate(vt.round(0), headers="keys", tablefmt="simple", floatfmt=",.0f"))
            print(f"\n{title} -- projected annual dividend income:")
            print(tabulate(dt.round(0), headers="keys", tablefmt="simple", floatfmt=",.0f"))
            print()

        _show("NOMINAL", proj)
        _show(f"TODAY'S MONEY ({inflation:g}% inflation)", real_proj)

        targets = None
        target_yield = None
        if args.dividend_target:
            import analysis.targets as targets_mod
            try:
                targets = targets_mod.parse_targets(args.dividend_target)
            except ValueError as e:
                print(f"Bad --dividend-target: {e}")
                return
            target_yield = args.target_yield if args.target_yield is not None else current_yield
            if target_yield <= 0:
                print("Portfolio yield is 0%, so there's nothing to size targets from -- "
                      "pass --target-yield (e.g. 4).")
                return
            horizon = args.target_years or args.years
            if horizon > args.years:
                print(f"--target-years {horizon} exceeds --years {args.years}; raise --years too.")
                return
            tag = "fixed future pounds" if args.targets_nominal else "today's money"
            print(f"=== Dividend targets (in {tag}; sized at {target_yield:.2f}% yield"
                  f"{'' if args.target_yield is not None else ' = your current yield'}; by year {horizon}) ===\n")

            print(f"You have \u00a3{current_value:,.0f} invested, ~\u00a3{current_income / 12:,.0f}/month dividends today.\n")
            cap = targets_mod.assess_capital(current_value, args.monthly_topup, targets, target_yield,
                                             horizon, growth_rates, inflation, args.targets_nominal)
            overview = cap.drop_duplicates("target_monthly")[["target_monthly", "capital_needed_today",
                                                                "capital_needed_at_horizon"]].copy()
            overview["you_have_pct"] = current_value / overview["capital_needed_today"] * 100
            overview.columns = ["Target /month", "Invested needed today", f"Needed in year {horizon} (nominal)",
                                "Today's progress %"]
            print(tabulate(overview, headers="keys", tablefmt="simple", showindex=False,
                           floatfmt=",.0f"))

            print(f"\nOn track by year {horizon} with \u00a3{args.monthly_topup:,.0f}/month top-ups? "
                  f"(extra = additional monthly amount needed)")
            rows = []
            for _, r in cap.iterrows():
                rows.append([f"\u00a3{r['target_monthly']:,.0f}", f"{r['growth_pct']:g}%",
                             f"\u00a3{r['projected_value']:,.0f}",
                             "yes" if r["on_track"] else "NO",
                             "-" if r["on_track"] else f"+\u00a3{r['extra_topup']:,.0f}/month "
                                                       f"(total \u00a3{r['topup_needed']:,.0f})"])
            print(tabulate(rows, headers=["Target", "Growth", "Projected value", "On track", "Extra to put in"],
                           tablefmt="simple"))

            reached = targets_mod.year_target_reached(proj["dividends"].loc[:horizon], targets,
                                                      inflation, args.targets_nominal)
            reached = reached.copy()
            reached["target_monthly"] = reached["target_monthly"].map(lambda t: f"\u00a3{t:,.0f}")
            for c in reached.columns[1:]:
                reached[c] = reached[c].map(lambda y: f"year {int(y)}" if pd.notna(y) else f"not by year {horizon}")
            reached.columns = ["Target"] + list(reached.columns[1:])
            print("\nYear dividend income first meets each target (dividend-growth scenarios, "
                  "the bars on the chart):")
            print(tabulate(reached, headers="keys", tablefmt="simple", showindex=False))
            print("\nCapital test: assumes today's yield stays constant and ignores dividend growth "
                  "(conservative); the 'year reached' test uses dividend growth instead, so the two can "
                  "disagree -- that's the gap between a pure-capital view and a growth view.")

        if not args.no_save:
            output_dir.mkdir(parents=True, exist_ok=True)
            stem = f"isa_projection_{args.portfolio_name}"
            proj["value"].to_csv(output_dir / f"{stem}_value.csv")
            proj["dividends"].to_csv(output_dir / f"{stem}_dividends.csv")
            real_proj["value"].to_csv(output_dir / f"{stem}_real_value.csv")
            real_proj["dividends"].to_csv(output_dir / f"{stem}_real_dividends.csv")
            kw = dict(monthly_topup=args.monthly_topup, inflation_pct=inflation, targets=targets,
                      yield_pct=target_yield, targets_nominal=args.targets_nominal)
            projection.plot_projection(proj, args.portfolio_name, output_dir / f"{stem}.png", real=False, **kw)
            projection.plot_projection(real_proj, args.portfolio_name, output_dir / f"{stem}_real.png", real=True, **kw)
            print(f"\nCharts saved to {output_dir / (stem + '.png')} and {output_dir / (stem + '_real.png')} "
                  f"(inflation-adjusted)")

        print("\nIllustration only, not a forecast: growth rates are assumed annual total returns "
              "(dividends reinvested, so not added on top), no fees. Inflation-adjusted figures deflate by "
              "the assumed inflation rate above.")
        return

    # --- Report: stocks/bonds/cash/gold split vs a target allocation ---
    if args.allocation:
        if not args.portfolio_name:
            print("--allocation needs --portfolio-name <name> (see --list-portfolios).")
            return
        merge = False
        stock_range = None
        if args.target_allocation:
            try:
                target = allocation.parse_target(args.target_allocation)
            except ValueError as e:
                print(f"Bad --target-allocation: {e}")
                return
            label = f"your custom target ({args.target_allocation})"
        else:
            preset = allocation.PRESETS[args.allocation_preset]
            target, label = preset["target"], preset["label"]
            merge = preset.get("merge_cash_into_bonds", False)
            stock_range = preset.get("stock_range")

        alloc = allocation.current_allocation(args.portfolio_name, cash_balance=args.cash_balance)
        if alloc["total"] <= 0:
            print(f"No priced holdings found for '{args.portfolio_name}' -- import it and fetch prices first.")
            return

        print(f"=== Allocation: {args.portfolio_name} vs {label} ===")
        print(f"Total counted: \u00a3{alloc['total']:,.2f}\n")
        hold_cols = ["ticker", "value", "basis", "bucket"]
        print(tabulate(alloc["holdings"][hold_cols].sort_values("value", ascending=False),
                       headers=["Ticker", "Value GBP", "Valued at", "Counts as"], tablefmt="simple",
                       showindex=False, floatfmt=",.2f"))

        cmp_df = allocation.compare(alloc["totals"], target, merge_cash_into_bonds=merge)
        print()
        print(tabulate(cmp_df.rename(columns={
            "bucket": "Bucket", "current_gbp": "Now GBP", "current_pct": "Now %", "target_pct": "Target %",
            "drift_pct": "Drift %", "adjust_gbp": "To reach target GBP (+buy / -sell)"}),
            headers="keys", tablefmt="simple", showindex=False, floatfmt=",.1f"))

        if stock_range:
            stocks_now = float(cmp_df.loc[cmp_df["bucket"] == "stocks", "current_pct"].iloc[0])
            lo, hi = stock_range
            if stocks_now < lo or stocks_now > hi:
                print(f"\nStocks are {stocks_now:.1f}% -- OUTSIDE the {lo}-{hi}% band this rule allows.")
            else:
                print(f"\nStocks are {stocks_now:.1f}% -- inside the {lo}-{hi}% band this rule allows.")
        if merge:
            print("(Cash is counted with bonds under this rule -- it has no separate cash bucket.)")
        if target.get("gold", 0) == 0 and alloc["totals"]["gold"] > 0:
            print("Note: this target has no gold/commodities bucket, so any gold shows as over-target.")

        if args.monthly_topup and args.monthly_topup > 0:
            split = allocation.split_topup(alloc["totals"], target, args.monthly_topup, merge_cash_into_bonds=merge)
            parts = ", ".join(f"\u00a3{v:,.2f} to {b}" for b, v in split.items())
            print(f"\nThis month's \u00a3{args.monthly_topup:,.2f} top-up, no selling: {parts}.")

        if args.monthly_expenses:
            lo_e, hi_e = allocation.emergency_fund_range(args.monthly_expenses)
            print(f"\nEmergency fund (separate from the split above, in easy-access cash): "
                  f"3-6 months of essential spending = \u00a3{lo_e:,.0f}-\u00a3{hi_e:,.0f}.")

        if alloc["notes"]:
            print("\nNotes:")
            for n in alloc["notes"]:
                print(f"  - {n}")

        if not args.no_save:
            output_dir.mkdir(parents=True, exist_ok=True)
            path = output_dir / f"allocation_{args.portfolio_name}.csv"
            cmp_df.to_csv(path, index=False)
            print(f"\nSaved {path}")
        print("\nRules of thumb for illustration, not investment advice: they ignore your age, goals, "
              "tax and the cost of selling. Prices come from Yahoo; individual gilts are valued at cost.")
        return

    # --- Report: monthly rules-based Buy / Hold / Sell highlights for every portfolio ---
    if args.highlights:
        print("=== Monthly highlights: Buy / Hold / Sell ===")
        print("A rules-based screen over data already computed elsewhere in this project -- "
              "NOT investment advice and NOT a prediction. See analysis/signals.py and the "
              "README for exactly what triggers each label; always verify independently.\n")

        watch_tickers = load_watchlist(args.watchlist)
        print(f"Checking {len(watch_tickers)} watchlist ticker(s) for Buy candidates "
              f"(this also supplies each held ticker's current Graham pass/fail, below)...")
        records = get_watchlist_fundamentals(watch_tickers, use_cache=not args.refresh)
        watch_df = build_dataframe(records)
        watch_df["asset_class"] = watch_df["ticker"].apply(asset_class_for)
        watch_df = graham_screen(watch_df, use_cache=not args.refresh)

        portfolio_names = portfolio.list_portfolios()
        all_held = set()
        for name in portfolio_names:
            held_df = portfolio.net_holdings(name)
            all_held |= set(held_df.loc[held_df["net_quantity"] > 1e-9, "ticker"])

        buys = signals.buy_candidates(watch_df, all_held)
        print(f"\n--- Consider BUYING ({len(buys)}) ---")
        if buys.empty:
            print("None of your watchlist's non-held tickers currently pass every evaluable "
                  "Graham criterion.")
        else:
            buy_cols = ["ticker", "name", "graham_score", "dividend_yield", "trailing_pe"]
            buy_cols = [c for c in buy_cols if c in buys.columns]
            print(tabulate(buys[buy_cols], headers="keys", tablefmt="simple", showindex=False))

        if not portfolio_names:
            print("\nNo portfolios imported yet -- nothing to check for Hold/Sell "
                  "(see --import-portfolio).")
            return

        for name in portfolio_names:
            print(f"\n--- Portfolio: {name} ---")
            held_signals = signals.held_ticker_signals(name, graham_screened_df=watch_df)
            if held_signals.empty:
                print("No current holdings.")
                continue

            sells = held_signals[held_signals["signal"] == "Sell"]
            holds = held_signals[held_signals["signal"] == "Hold"]

            print(f"Consider SELLING ({len(sells)}):")
            if sells.empty:
                print("  None.")
            else:
                for _, r in sells.iterrows():
                    print(f"  - {r['ticker']}: {r['reasons']}")

            print(f"Consider HOLDING ({len(holds)}): "
                  f"{', '.join(holds['ticker']) if not holds.empty else 'None.'}")

            try:
                alloc = allocation.current_allocation(name)
                if alloc["total"] > 0:
                    g = allocation.PRESETS["graham"]
                    c = allocation.compare(alloc["totals"], g["target"], merge_cash_into_bonds=True)
                    now = {r["bucket"]: r["current_pct"] for _, r in c.iterrows()}
                    lo, hi = g["stock_range"]
                    verdict = "inside" if lo <= now["stocks"] <= hi else "OUTSIDE"
                    print(f"Allocation: stocks {now['stocks']:.0f}% / bonds+cash {now['bonds+cash']:.0f}% / "
                          f"gold {now['gold']:.0f}% -- stocks {verdict} Graham's {lo}-{hi}% band "
                          f"(see --allocation for detail)")
            except Exception as e:  # never let the allocation line break the monthly run
                print(f"Allocation check skipped: {e}")

        print("\nSell triggers need accumulated history to fire fully (the dividend-rate-drop "
              "check needs at least 2 monthly runs of this portfolio's ratios) -- re-running "
              "--import-portfolio monthly (new transactions aren't required, just the files "
              "being present) is what builds that up. See README.")
        return

    # --- Report: which portfolios have been imported ---
    if args.list_portfolios:
        names = portfolio.list_portfolios()
        if names:
            print("Portfolios imported so far:")
            for name in names:
                print(f"  - {name}")
        else:
            print("No portfolios imported yet. Use --import-portfolio to add one.")
        return

    # --- Report: formerly LSE-listed companies from Wikipedia ---
    if args.list_delisted:
        print("Fetching Wikipedia's 'formerly listed on the LSE' category (names + links only -- "
              "no tickers or market data)...")
        delisted = universe.fetch_wikipedia_delisted_companies(
            use_cache=not args.list_delisted_refresh, force_refresh=args.list_delisted_refresh
        )
        print(f"\nFound {len(delisted)} companies. This is NOT exhaustive -- only companies notable "
              f"enough for a Wikipedia article are included, so treat this as a research starting "
              f"point, not a complete historical record.\n")

        delisted_df = pd.DataFrame(
            [{"name": name, "wikipedia_url": url} for name, url in sorted(delisted.items())]
        )

        if args.no_save:
            print(delisted_df.to_string(index=False))
        else:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            out_path = output_dir / f"delisted_companies_{timestamp}.csv"
            delisted_df.to_csv(out_path, index=False)
            print(f"Saved to {out_path}")
        return

    # --- Report: Bank Rate, inflation and gilt yields (updates the stored history) ---
    if args.macro:
        boe_start_date = f"01/Jan/{args.macro_since}" if args.macro_since else "01/Jan/1975"
        summary = macro.update_macro_indicators(
            measure=args.macro_measure,
            use_cache=not args.macro_refresh,
            force_refresh=args.macro_refresh,
            boe_start_date=boe_start_date,
            include_gilt_yields=not args.macro_no_gilt_yields,
        )
        print()

        inflation_key = f"{args.macro_measure}_inflation"
        indicators_to_show = ["boe_bank_rate", inflation_key]
        if not args.macro_no_gilt_yields:
            indicators_to_show += ["gilt_yield_20y_nominal", "gilt_yield_20y_real", "gilt_yield_20y_inflation"]

        for indicator in indicators_to_show:
            label = macro.INDICATOR_LABELS[indicator]
            info = summary[indicator]
            if info["error"]:
                print(f"{label}: FAILED -- {info['error']}\n")
                continue

            count_label = "change-points" if indicator in ("boe_bank_rate",) else "data points"
            print(f"{label}: latest = {info['latest_value']:.2f}% as of {info['latest_date']} "
                  f"({info['count']} {count_label} on record)")

            hist = storage.macro_history(indicator)
            recent = hist.tail(10)
            print(tabulate(recent[["date", "value"]], headers=["Date", "Value (%)"],
                            tablefmt="simple", showindex=False))

            if not args.no_save:
                timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                out_path = output_dir / f"macro_{indicator}_{timestamp}.csv"
                hist.to_csv(out_path, index=False)
                print(f"Saved full history ({len(hist)} rows) to {out_path}")
            print()
        return

    # --- Import broker CSV exports into the database, then refresh each portfolio's ratios ---
    if args.import_portfolio is not None:
        export_root = Path(args.broker_exports_dir) if args.broker_exports_dir else BROKER_EXPORTS_DIR

        if args.import_portfolio:
            # Explicit file(s) and/or folder(s) given -- single portfolio import.
            csv_paths = resolve_csv_paths(args.import_portfolio, export_root)
            if not csv_paths:
                print(f"No CSV files found to import (looked in: {', '.join(args.import_portfolio)}).")
                return
            portfolio_name = args.portfolio_name or Path(args.import_portfolio[0]).stem
            import_and_process_portfolio(portfolio_name, csv_paths, args)

        elif args.portfolio_name:
            # No paths, but a name given -- scan <export_root>/<portfolio_name>/
            portfolio_dir = export_root / args.portfolio_name
            csv_paths = resolve_csv_paths([str(portfolio_dir)], export_root)
            if not csv_paths:
                print(f"No CSV files found for portfolio '{args.portfolio_name}' "
                      f"(looked in: {portfolio_dir}).")
                return
            import_and_process_portfolio(args.portfolio_name, csv_paths, args)

        else:
            # No paths, no name -- treat export_root as containing one
            # subfolder per portfolio (BROKER_EXPORTS_DIR/<portfolio name>/)
            # and import every one of them in a single run.
            if not export_root.is_dir():
                print(f"{export_root} doesn't exist. Set BROKER_EXPORTS_DIR in .env, pass "
                      f"--broker-exports-dir, or give explicit file/folder paths.")
                return

            subdirs = sorted(p for p in export_root.iterdir() if p.is_dir())
            if not subdirs:
                example = export_root / "<portfolio name>"
                print(f"No portfolio subfolders found in {export_root}. Expected a layout like "
                      f"{example}{os.sep}*.csv -- or pass --portfolio-name to target one folder "
                      f"directly, or explicit file paths.")
                return

            print(f"No --portfolio-name given -- found {len(subdirs)} portfolio folder(s) under "
                  f"{export_root}, importing all of them: {', '.join(p.name for p in subdirs)}")

            for subdir in subdirs:
                csv_paths = resolve_csv_paths([str(subdir)], export_root)
                if not csv_paths:
                    print(f"\n=== Portfolio: {subdir.name} ===\n  [skip] no CSV files found in {subdir}")
                    continue
                import_and_process_portfolio(subdir.name, csv_paths, args)

        return

    # --- Normal run: choose the instruments, fetch them, enrich, screen, print and save ---
    #
    # index_membership maps ticker -> index label (FTSE 100/250/...), filled only by --discover.
    index_membership = {}
    if args.discover:
        print(f"Discovering LSE company universe (source={args.discover_source})...")
        tickers, index_membership = universe.get_universe(
            source=args.discover_source,
            include_250=not args.discover_ftse100_only,
            include_smallcap=args.discover_include_smallcap,
            limit=args.discover_limit,
            force_refresh=args.discover_refresh_universe,
        )
        print(f"Universe: {len(tickers)} companies to scan. This fetches fresh data per "
              f"company, so a full run can take a while the first time -- results "
              f"are cached for next time.\n")
        args.graham = True  # the whole point of --discover is finding Graham passers
    elif args.all:
        tickers = ALL_INSTRUMENTS
    elif args.asset_class:
        tickers = ASSET_CLASSES[args.asset_class]
    else:
        tickers = load_watchlist(args.watchlist)

    print(f"Fetching fundamentals for {len(tickers)} tickers...")
    # --refresh bypasses the short-term cache so every ticker is fetched live.
    records = get_watchlist_fundamentals(tickers, use_cache=not args.refresh)

    df = build_dataframe(records)
    if args.discover:
        # Discovered tickers aren't in config.py's asset-class lists, so tag
        # them explicitly -- we know they're all equities from the source.
        df["asset_class"] = "company"
        if index_membership:
            df["ftse_index"] = df["ticker"].map(index_membership).fillna("Other")

    # Trailing 1m/3m/6m/1y returns come from the stored price history, not a fresh fetch.
    if args.history:
        df = with_trailing_returns(df)

    # Graham screen: needs extra per-company data (balance sheet, income statement, dividends).
    if args.graham:
        non_company = []
        if "asset_class" in df.columns:
            non_company = df.loc[df["asset_class"] != "company", "ticker"].tolist()
        if non_company:
            print(f"Note: Graham criteria only apply to companies -- skipping (N/A): {', '.join(non_company)}\n")

        min_cap = args.graham_min_market_cap if args.graham_min_market_cap is not None else DEFAULT_MIN_MARKET_CAP

        graham_target_df = df
        prefiltered_out = pd.DataFrame()
        if args.discover:
            # Full Graham checks need 3 extra API calls per company (balance sheet,
            # income statement, dividends) -- with hundreds of companies that adds up,
            # so reject the obviously-too-expensive ones first using data we already have.
            pe_ok = df["trailing_pe"].isna() | (df["trailing_pe"] <= args.prefilter_max_pe)
            pb_ok = df["price_to_book"].isna() | (df["price_to_book"] <= args.prefilter_max_pb)
            keep_mask = pe_ok & pb_ok
            graham_target_df = df[keep_mask]
            prefiltered_out = df[~keep_mask].copy()
            print(f"Quick pre-filter (P/E <= {args.prefilter_max_pe}, P/B <= {args.prefilter_max_pb}): "
                  f"{len(graham_target_df)}/{len(df)} companies advance to full Graham checks "
                  f"({len(prefiltered_out)} excluded up front -- widen with --prefilter-max-pe/--prefilter-max-pb "
                  f"if you don't want this shortcut).\n")

        df_screened = graham_screen(graham_target_df, use_cache=not args.refresh, min_market_cap=min_cap)

        if not prefiltered_out.empty:
            prefiltered_out["graham_score"] = "excluded by pre-filter"
            prefiltered_out["passes_graham"] = False
            for col in CRITERIA_LABELS.values():
                prefiltered_out[col] = None
            df = pd.concat([df_screened, prefiltered_out], ignore_index=True, sort=False)
        else:
            df = df_screened

        if args.graham_only or (args.discover and not args.discover_show_all):
            df = rank_desirable(df, top_n=args.graham_top)
            if df.empty:
                print("No companies passed every evaluable Graham criterion.")
                return
            print(f"{len(df)} compan{'y passes' if len(df) == 1 else 'ies pass'} every evaluable "
                  f"Graham criterion, ranked by desirability (most rigorously vetted and cheapest "
                  f"relative to the Graham Number first).")
            if not args.refresh:
                print(f"Note: using cached fundamentals (up to {CACHE_TTL_HOURS:g}h old by default) -- "
                      f"pass --refresh for the most current data before acting on this list.\n")
            else:
                print()

    # Full dividend payment history per ticker, saved to the database and a CSV.
    if args.dividends:
        print(f"Fetching dividend history for {len(df)} tickers "
              f"(falls back to FMP if yfinance's coverage looks thin and FMP_API_KEY is set)...")
        storage.init_db()

        all_payments = []
        years_col, ttm_col, last_date_col, last_amount_col = [], [], [], []
        for _, row in df.iterrows():
            ticker = row["ticker"]
            records = dividends.get_dividend_history(ticker, use_cache=not args.refresh)
            storage.save_dividends(ticker, records)
            all_payments.extend({"ticker": ticker, **r} for r in records)

            summary = dividends.summarize(records)
            years_col.append(summary["dividend_years_count"])
            ttm_col.append(summary["ttm_dividend"])
            last_date_col.append(summary["last_dividend_date"])
            last_amount_col.append(summary["last_dividend_amount"])

        df["dividend_years_count"] = years_col
        df["ttm_dividend"] = ttm_col
        df["last_dividend_date"] = last_date_col
        df["last_dividend_amount"] = last_amount_col

        if all_payments and not args.no_save:
            payments_df = pd.DataFrame(all_payments)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            div_path = output_dir / f"dividend_history_{timestamp}.csv"
            payments_df.to_csv(div_path, index=False)
            print(f"Saved full dividend payment history ({len(payments_df)} payments across "
                  f"{df['ticker'].nunique()} tickers) to {div_path}\n")
        elif not all_payments:
            print("No dividend history found for any ticker in this run.\n")

    # --screen filters are in human units (e.g. --min-div-yield 3 means 3%).
    if args.screen:
        df = screen(
            df,
            max_pe=args.max_pe,
            min_dividend_yield=args.min_div_yield,
            max_pb=args.max_pb,
            min_roe=args.min_roe,
        )
        if df.empty:
            print("No instruments matched the screening criteria.")
            return

    # Everything after this point is presentation: sort, warn about empty rows, build the table.
    df = sort_dataframe(df, sort_by=args.sort)

    missing = df[df["name"].isna()]["ticker"].tolist() if "name" in df.columns else []
    if missing:
        print(f"Warning: no data returned for: {', '.join(missing)} (check ticker or data source availability)\n")

    # display_df is a rounded, renamed copy for the console; df keeps the full-precision data for the CSV.
    display_df = format_for_display(df)
    if "ftse_index" in df.columns:
        display_df.insert(
            min(2, len(display_df.columns)), "FTSE Index", df["ftse_index"]
        )
    if args.history:
        return_cols = [c for c in df.columns if c.startswith("return_")]
        if return_cols:
            display_df[return_cols] = df[return_cols]

    if args.graham:
        graham_cols = ["graham_score", "passes_graham"] + list(CRITERIA_LABELS.values())
        graham_cols = [c for c in graham_cols if c in df.columns]
        for c in graham_cols:
            display_df[c] = df[c]

    if args.dividends:
        div_display = {
            "dividend_years_count": "Div Yrs", "ttm_dividend": "TTM Div",
            "last_dividend_date": "Last Div Date", "last_dividend_amount": "Last Div Amt",
        }
        for col, label in div_display.items():
            if col in df.columns:
                display_df[label] = df[col]

    print(tabulate(display_df, headers="keys", tablefmt="simple", showindex=False))

    if args.graham:
        print(
            "\nGraham criteria are approximated from free data (typically ~4 years of "
            "financial history vs. Graham's original 10-20 year windows). 'None'/blank "
            "means a criterion couldn't be evaluated and isn't counted for or against the "
            "company. See README.md for exactly how each criterion is computed."
        )

    if not args.no_save:
        # The file name says what kind of run produced it, plus a timestamp so runs never overwrite each other.
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        ranked_view = args.graham_only or (args.discover and not args.discover_show_all)
        if ranked_view:
            prefix = "graham_top_picks"
        elif args.discover:
            prefix = "graham_discovery"
        else:
            prefix = "lse_snapshot"
        out_path = output_dir / f"{prefix}_{timestamp}.csv"
        df.to_csv(out_path, index=False)
        label = "ranked Graham picks" if ranked_view else "full snapshot"
        print(f"\nSaved {label} to {out_path}")


def _use_utf8_console() -> None:
    """Windows consoles and redirected output default to a legacy code page that can't print
    every character (or raises). Make output UTF-8 and never crash on an unprintable character."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass  # not a real text stream (e.g. replaced by a test harness)


if __name__ == "__main__":
    _use_utf8_console()
    main()
