# LSE Analyzer

**Version 1.0.0** (see `CHANGELOG.md`)

A Python toolkit for pulling and screening financial data on London Stock
Exchange (LSE) listed **companies, ETFs, ETCs, and gilt ETFs**, with
valuation ratios (P/E, P/B, dividend yield, ROE, debt/equity, etc.) and
trailing price returns.

This merges two earlier prototypes: a caching + screening CLI, and a
broader instrument tracker built for scheduled (monthly, Raspberry Pi) runs.

## How it works

- **Primary source:** [yfinance](https://github.com/ranaroussi/yfinance) (unofficial
  Yahoo Finance wrapper). Free, no API key, decent LSE price + basic ratio coverage.
- **Fallback source:** [Financial Modeling Prep](https://financialmodelingprep.com/)
  (optional, free-tier API key). Fills in gaps when Yahoo data is missing —
  UK fundamentals on Yahoo are sometimes thin or stale.
- **Two storage layers:**
  - `cache.db` — short-term TTL cache (default 24h) so repeated runs the
    same day don't re-hit either API.
  - `data/market_data.db` — long-term store. Every run appends a dated
    fundamentals snapshot and upserts price history, so scheduled runs
    build an actual time series you can screen or chart historically.

## What it covers

| Asset class | Notes |
|---|---|
| Companies | FTSE 100 sample in `config.py` — edit freely, or use `--discover` to scan the whole market |
| ETFs | Broad market + sector funds |
| ETCs | Physical gold/silver commodities |
| GILTs | Mostly **gilt ETFs** (e.g. iShares Core UK Gilts), used as a proxy for government bond exposure since they're far more reliably covered than individual gilts; a few individual gilts are also included but with patchy/unreliable price coverage (see the `GILTS` dict's own comments) — `--macro` separately tracks the BoE's 20-year gilt yield curve over time |
| Commodities | Raw USD futures prices (gold, silver, platinum, palladium, copper, oil, gas) via `--asset-class commodity` — see below |
| Investment trusts | Curated starter list of major LSE-listed closed-end funds via `--asset-class investment_trust` — see below |
| Funds (OEICs/unit trusts) | Opt-in: add your own fund's Yahoo code to `FUNDS` in `config.py`, then `--asset-class fund` — see below |
| Indices | FTSE 100/250/All-Share via `--asset-class index` — mainly useful as a `--portfolio-performance` benchmark |
| FX rates | GBP/USD, GBP/EUR via `--asset-class fx` |

LSE tickers use the `.L` suffix, e.g. `VOD.L`, `ULVR.L`, `IGLT.L`.

## Setup

Works the same on Windows, macOS and Linux (Python 3.10+). One command creates `./venv`, installs everything, copies `.env.example` to `.env` and verifies the result:

```bash
python install.py              # minimum versions from requirements.txt
python install.py --lock       # the exact versions the tests passed against (requirements-lock.txt)
python install.py --dev        # also pytest + pytest-cov
python install.py --dry-run    # show what it would do, change nothing
```

(`./install.sh` is a one-line wrapper for the same thing on Linux/macOS.) Then run the tool with the venv's Python:

| | Command |
|---|---|
| Windows | `venv\Scripts\python main.py --all` |
| macOS / Linux | `venv/bin/python main.py --all` |

Or by hand:

```bash
python -m venv venv
source venv/bin/activate   # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env       # Windows: copy .env.example .env
```

### Package checks and auto-install

`main.py` checks its packages (names and minimum versions from `requirements.txt`) before it imports anything else, so a missing package gives a clear message instead of a traceback.

```bash
python main.py --check-deps        # report ok / MISSING / OUTDATED per package; exit code 1 if any problem
python main.py --install-deps      # pip-install whatever is missing or too old
python setup_check.py --install --dev   # same, standalone, incl. test packages
```

At an interactive terminal a normal run asks "Install them now? [y/N]". Unattended runs (cron) never ask: they print the pip command and exit 1. Set `LSE_AUTO_INSTALL=1` (e.g. in `.env`) to let those runs install missing packages themselves, or `LSE_SKIP_DEP_CHECK=1` to skip the check entirely. If the OS blocks pip ("externally-managed-environment"), it tells you to use a venv rather than forcing the install. Needs Python 3.10+.

Get a free Financial Modeling Prep key at https://site.financialmodelingprep.com/developer/docs
(not required — the tool works with yfinance alone, FMP just fills gaps).

## Usage

Edit `watchlist.json` with the tickers you want to track, or use one of the
built-in asset-class universes from `config.py`:

```bash
python main.py                        # your watchlist.json, sorted by P/E
python main.py --asset-class etf      # every configured ETF
python main.py --asset-class gilt     # every configured gilt ETF
python main.py --all                  # everything: companies + ETFs + ETCs + gilts
python main.py --history              # add trailing 1m/3m/6m/1y price returns
python main.py --sort div_yield       # sort by dividend yield, descending
python main.py --refresh              # ignore cache, force fresh fetch
python main.py --screen --max-pe 15 --min-div-yield 3
python main.py --asset-class company --graham
python main.py --asset-class company --graham --graham-only
python main.py --all --graham-top 10   # top 10 most desirable Graham picks, ranked
python main.py --discover              # scan the whole FTSE 100+250 for Graham passers
python main.py --dividends              # full dividend payment history + summary columns
python main.py --import-portfolio my_isa.csv --portfolio-name ISA  # import a broker export
python main.py --list-delisted          # export Wikipedia's formerly-listed LSE companies
```

Every run prints a comparison table and saves a full CSV snapshot to
`output/`, timestamped.

### Choosing where outputs get saved

By default, every CSV this tool produces (comparison snapshots, dividend
history exports, the delisted companies list) goes to `./output`. Change
that either in `.env`:

```bash
OUTPUT_DIR=/path/to/lse-reports
```

or per-run on the command line, which takes priority over `.env`:

```bash
python main.py --output-dir /path/to/lse-reports
python main.py --dividends --output-dir C:\path\to\reports
```

Either way, the directory is created automatically if it doesn't exist yet
(including any missing parent folders). `run_monthly.py`'s scheduled logs have
the same override available via `REPORTS_DIR` in `.env` (no command-line
flag for that one, since the cron script itself isn't interactive).

## Benjamin Graham "defensive investor" screen (`--graham`)

Adds columns evaluating each company against Graham's classic criteria from
*The Intelligent Investor* (ch. 14). Only applies to `asset_class: company`
rows — ETFs, ETCs, and gilt ETFs get `None`/blank in every Graham column,
since the criteria (P/E, dividend record, earnings stability, etc.) don't
make sense for a fund.

| Column | Graham's original criterion | How it's computed here |
|---|---|---|
| `G:Size` | Adequate size of enterprise | Market cap ≥ £100M (adjustable via `--graham-min-market-cap`) — a rough modern proxy for Graham's original sales-based test |
| `G:FinCond` | Strong financial condition | Current ratio ≥ 2, and long-term debt ≤ working capital |
| `G:EarnStable` | Earnings stability | Positive net income in every year of available history |
| `G:DivRecord` | Uninterrupted dividend record | Dividend paid in every year across the available dividend history |
| `G:EarnGrowth` | ≥33% earnings growth | EPS (or net income, if EPS isn't reported) grew ≥33% from the earliest to latest available year |
| `G:PE<=15` | Moderate P/E ratio | Trailing P/E ≤ 15 |
| `G:PB<=1.5` | Moderate price-to-assets | Price-to-book ≤ 1.5 |
| `G:PExPB<=22.5` | Combined shortcut ("Graham Number") | P/E × P/B ≤ 22.5 |

`graham_score` shows criteria passed / criteria evaluable (e.g. `6/8`).
`passes_graham` is `True` only if *every evaluable* criterion passed, `False`
if any evaluable criterion failed, and blank/`None` if fewer than 4 criteria
could be evaluated at all (too little data for a fair verdict either way).

**Important caveat on data depth:** Graham's original test wants 10 years of
earnings history and 20 years of uninterrupted dividends. Free data via
yfinance typically only covers ~4 years of annual financial statements, so
`G:EarnStable`, `G:DivRecord`, and `G:EarnGrowth` are evaluated over a much
shorter window than Graham intended. Treat `--graham` as a useful first-pass
screen, not a faithful reproduction of the original test — always sanity-check
a company's actual 10-year record (e.g. via its annual reports) before acting
on a "pass".

### Ranking passers by desirability (`--graham-top`)

`--graham-only` shows every full passer, but "passing" isn't binary in
practice — some passes rest on more of Graham's checks actually applying
than others, and among full passers some are cheaper than others by
Graham's own valuation logic. `--graham-top N` ranks passers instead of
just listing them, and keeps only the top `N`:

```bash
python main.py --all --graham-top 10           # top 10 most desirable, from your configured universe
python main.py --discover --graham-top 10      # same, but scanning the whole FTSE 100+250 first
```

Ranking order:
1. **More evaluated criteria first** — a pass based on 8/8 checks actually
   applying is more solid than one based on only 4/8, where several
   criteria were simply unavailable.
2. **Graham Number (P/E × P/B), ascending** — the same combined metric from
   the pass/fail check, now used to rank *how far under* the 22.5 threshold
   each passer sits, not just whether it clears it. Lower means more margin
   of safety.
3. **Dividend yield, descending**, as a final tiebreaker.

`--graham-top` implies `--graham` and `--graham-only` — you don't need to
pass either separately. The output CSV is named `graham_top_picks_*.csv`
so it's distinguishable from a plain snapshot.

**On "most up-to-date data":** ranking is only as good as the numbers
behind it. By default this uses the same 24h cache as everything else in
the tool (configurable via `CACHE_TTL_HOURS`), and prints a reminder to
that effect if you haven't passed `--refresh`. For a list you're actually
about to act on, run with `--refresh` to force a fresh fetch first:

```bash
python main.py --all --graham-top 10 --refresh
```

Graham results are also written back into `data/market_data.db` alongside
each snapshot, so pass/fail is tracked historically across scheduled runs,
not just shown for the current run.

## Finding Graham passers without a pre-set watchlist (`--discover`)

`--discover` scans the whole FTSE 100 + FTSE 250 (~350 companies) for Graham
passers by default, instead of relying on `watchlist.json` — and can go
significantly broader:

```bash
python main.py --discover                        # full FTSE 100+250 scan, shows only passers
python main.py --discover --discover-show-all     # show every company scanned, not just passers
python main.py --discover --discover-limit 30     # quick test run on the first 30 companies
python main.py --discover --discover-ftse100-only # FTSE 100 only (faster, ~100 companies)
python main.py --discover --discover-include-smallcap  # also scan FTSE SmallCap (~530 total)
python main.py --discover --discover-refresh-universe  # force re-fetch the constituent list(s)
```

**Getting closer to "all LSE stocks", for free:** `--discover-include-smallcap`
adds the FTSE SmallCap Index (companies ranked 351st–619th by market cap on
the Main Market) on top of the default FTSE 100+250. Combined, that's
essentially the **FTSE All-Share** — around 530 companies, close to the
entire Main Market for free. When this flag is used, an extra `ftse_index`
column (`FTSE Index` in the console table) is added showing which index
each company came from (`FTSE 100`, `FTSE 250`, or `FTSE SmallCap`), so you
can filter or sort on it in the exported CSV.

**What this still doesn't cover:** AIM (the Alternative Investment Market) —
roughly another 700+ smaller, often newer companies — isn't included. Unlike
the FTSE indices, there's no free, structured Wikipedia-style table of AIM's
full constituent list to scrape. `--discover-source fmp` (below) is the
closer-to-complete option if you need AIM coverage too.

**Where the ticker list comes from:** yfinance has no "list every LSE ticker"
endpoint, so `--discover` needs a separate source just to know what to scan.
By default it scrapes the relevant FTSE index page(s) from Wikipedia (free,
no API key). Each index is cached independently for 30 days
(`data/universe_cache_ftse_100.json`, `..._ftse_250.json`,
`..._ftse_smallcap.json`) — Wikipedia is only hit once a month per index,
not every run, and switching between e.g. `--discover-ftse100-only` and the
default never serves stale data cached under a different combination of
flags. If you have an `FMP_API_KEY` set, `--discover-source fmp` uses
Financial Modeling Prep's stock screener instead, which can cover more of
the LSE than the FTSE All-Share (including AIM, in principle) — but doesn't
populate the `ftse_index` column, since it isn't tied to a specific FTSE
index the way the Wikipedia source is.

**Why there's a pre-filter:** the full Graham check needs 3 extra API calls
per company (balance sheet, income statement, dividend history) on top of
the 2 already needed for basic fundamentals. Run that on hundreds of
companies and it adds up. So `--discover` first filters on P/E ≤ 20 and
P/B ≤ 2.5 (using data already fetched for the ratio table) and only runs
the full, slower Graham check on survivors. Companies excluded this way
show up as `excluded by pre-filter` rather than a real fail — widen the
thresholds with `--prefilter-max-pe` / `--prefilter-max-pb` (or set them
very high) if you'd rather run the full check on everything.

**A first full run will be slow** — expect several minutes for the FTSE
350, longer with `--discover-include-smallcap`, mostly the fundamentals
pass. Cached results (24h TTL by default) make repeat runs the same day
much faster. This is well suited to the monthly cron setup below: let it
run overnight once a month rather than interactively.

**Ticker conversion caveat:** LSE tickers are converted to Yahoo's format
with a simple rule (e.g. `BT.A` → `BT-A.L`), which covers the vast majority
of cases but isn't a verified lookup table. A handful of tickers may not
resolve correctly; these will just show up as "no data returned" rather than
break the run.

## Companies formerly listed on the LSE (`--list-delisted`)

```bash
python main.py --list-delisted                # export to output/delisted_companies_<timestamp>.csv
python main.py --list-delisted --no-save      # print to console instead
python main.py --list-delisted --list-delisted-refresh  # force re-fetch, ignoring the ~30 day cache
```

Scrapes Wikipedia's "Companies formerly listed on the London Stock Exchange"
category and exports `name, wikipedia_url` for each one.

**This is deliberately a separate, standalone feature from `--discover` and
`--graham`, not another `--discover-source` option.** Category pages on
Wikipedia carry no ticker or ISIN data at all — just article titles — and
even if they did, most companies delisted years or decades ago have no
fetchable price data via yfinance anyway. Piping this into the ratio/Graham
pipeline would produce a table that looks like real market data but mostly
isn't. So `--list-delisted` just exports names and links for research, and
stops there.

**On completeness — there genuinely isn't a free comprehensive answer here.**
No free source (this one included) gives you every company ever traded on
the LSE, including obscure delisted ones:
- Wikipedia's category only includes companies notable enough to have an
  article — a few hundred, not the many thousands that have delisted since
  the LSE's founding in 1801.
- The FCA maintains the live Official List and publishes individual removal
  notices as they happen, but no single downloadable historical archive of
  every removal.
- Companies House's free bulk data covers currently active UK companies
  (plus a ~6-year rolling window of dissolved ones) — and that's company
  *registration* status, not LSE *listing* status; a company can delist
  from the LSE while remaining a registered (private) company for years.

A genuinely complete, survivorship-bias-free history is really the domain
of paid institutional data: Refinitiv/LSEG Datastream (which has an
"include dead securities" option built for exactly this), Bloomberg, Orbis,
or — the standard academic reference for UK equities specifically — the
London Share Price Database (LSPD) at London Business School, which goes
back to the 1950s. If you need rigor rather than a research starting point,
that's where to look.

## Full dividend payment history (`--dividends`)

```bash
python main.py --dividends                       # your watchlist, with dividend summary columns
python main.py --asset-class etf --dividends       # works for ETFs/ETCs/gilts too, not just companies
python main.py --discover --dividends              # combine with discovery/screening
```

Adds four summary columns to the comparison table:

| Column | Meaning |
|---|---|
| `Div Yrs` | Number of distinct calendar years with at least one payment, in whatever history is available |
| `TTM Div` | Total dividend/distribution amount paid in the trailing 12 months |
| `Last Div Date` | Date of the most recent payment |
| `Last Div Amt` | Amount of the most recent payment |

**Every individual payment is also saved**, not just the summary: each run
writes `output/dividend_history_<timestamp>.csv` with one row per payment
(`ticker, date, amount, source`), and the same data is persisted to
`data/market_data.db`'s `dividends` table so it accumulates across scheduled
runs rather than being overwritten.

**Where the data comes from:** yfinance's dividend history is the default
source, but it's sometimes thin for LSE-listed instruments -- a handful of
years, or occasionally empty for one that clearly does pay a regular
dividend. If `FMP_API_KEY` is set and yfinance's history covers fewer than
5 distinct years, `--dividends` also tries Financial Modeling Prep's
historical dividend endpoint and keeps whichever source actually covers
more years. Without an FMP key, you get yfinance's data as-is.

This also improves the `--graham` "dividend record" criterion for free:
`analysis/graham.py` uses the same fallback-aware fetch, so a company that
looked like it had no dividend history via yfinance alone may now show a
real (if still shorter-than-Graham's-20-years) record if FMP has more.

## UK macro indicators: Bank Rate, inflation and gilt yields (`--macro`)

```bash
python main.py --macro                            # update + show BoE Bank Rate, CPI inflation, gilt yields
python main.py --macro --macro-measure cpih        # use CPIH instead of CPI
python main.py --macro --macro-refresh             # bypass the cache, force a fresh fetch
python main.py --macro --macro-since 2015          # only fetch Bank Rate/gilt yield history from 2015 onwards
python main.py --macro --macro-no-gilt-yields      # Bank Rate + inflation only, skip the gilt yield curve
```

Tracks several UK-wide indicators alongside your watchlist/portfolio data,
all from free official sources with no API key:

| Indicator | Source | Series | What it is |
|---|---|---|---|
| Bank Rate (the "base rate") | Bank of England Interactive Statistical Database (IADB) | `IUDBEDR` | The rate the BoE's Monetary Policy Committee sets; published daily but only actually changes on MPC decision dates |
| CPI inflation | ONS, dataset MM23 | `D7G7` | 12-month CPI inflation rate -- the measure tied to the BoE's 2% inflation target |
| CPIH inflation (`--macro-measure cpih`) | ONS, dataset MM23 | `L55O` | ONS's own preferred headline measure; also includes owner-occupiers' housing costs |
| 20y gilt yield (nominal) | BoE IADB | `IUDLNZC` | Zero-coupon yield on conventional (nominal) 20-year gilts |
| 20y gilt yield (real) | BoE IADB | `IUDLRZC` | Zero-coupon yield on index-linked 20-year gilts -- the inflation-adjusted return |
| 20y implied inflation (breakeven) | BoE IADB | `IUDLIZC` | Nominal minus real yield, roughly the market's implied long-run inflation expectation |

**Why 20-year and not individual gilts or other maturities:** the DMO
stopped publishing its own free daily gilt reference prices in 2017 --
FTSE-Tradeweb administers those now and requires registration, so it's not
a clean free script-friendly feed. The BoE's own yield-curve series is the
practical free alternative, and the three 20-year codes above are the ones
directly confirmed against the Bank's own database search; other maturities
(5y/10y) exist but different sources disagree on the exact series code, so
rather than risk mislabeling data under the wrong code, only the confirmed
20-year point is wired up. `data.macro.fetch_boe_series(code, cache_key)` is
generic, so adding another maturity once you've confirmed its code at
https://www.bankofengland.co.uk/boeapps/database/ is a one-line addition
(see `GILT_YIELD_SERIES` in `data/macro.py`). For actual gilt (ETF)
*holdings* rather than yield-curve data, see `--asset-class gilt` above.

The Bank Rate series is published once per calendar day, repeating the same
value for months between MPC meetings -- fetching it raw would mean storing
(and looking at) thousands of duplicate rows. `--macro` collapses that down
to a change-log: one row per date the rate actually moved. Gilt yields, by
contrast, genuinely move most days, so those are kept as-is (not collapsed).

All series accumulate in `data/market_data.db`'s `macro_indicators` table
(same long-term-store pattern as prices and dividends), so re-running
`--macro` monthly via `run_monthly.py` builds a growing history rather than
overwriting it. Each run also writes one `output/macro_<indicator>_<timestamp>.csv`
per series with the full history to date. A failure fetching one indicator
(e.g. a BoE or ONS outage) doesn't block the others: a stale cached copy is
used as a fallback if a live fetch fails, and if no cache is available
either you get a clear error rather than a crash.

To use this data elsewhere (e.g. to chart it against your portfolio's
performance), query the table directly:

```python
import data.storage as storage
bank_rate_history = storage.macro_history("boe_bank_rate")
cpi_history = storage.macro_history("cpi_inflation")
gilt_yield_history = storage.macro_history("gilt_yield_20y_nominal")
latest = storage.latest_macro_value("boe_bank_rate")  # {"date": ..., "value": ...}
```

## Recent news headlines (`--news`)

```bash
python main.py --news AV.L                 # recent headlines for a single ticker
python main.py --news AV.L --news-count 15 # more than the default 8
```

Pulls recent financial-press headlines for one ticker via Yahoo Finance's
own news aggregation (`data/news.py`) -- same free source as everything
else here, no API key, no new scraping infrastructure. Each headline shows
its title, publisher, publish time (when available), and a link.

**This is not the LSE's Regulatory News Service (RNS)** -- the official
source for company results, trading updates, director dealings, and other
regulated announcements. RNS's own programmatic feed is a paid,
per-device-licensed product, and the only free route (the London Stock
Exchange's own announcement search) has no public API to call against, so
there's no free, reliable way to pull RNS data directly into this project.
For official announcements, use the LSE's own News Explorer
(https://www.londonstockexchange.com/news?tab=news-explorer) or search a
company by ticker/ISIN there directly, or check the company's own investor
relations page (usually has an "RNS"/"Regulatory News" section).

## UK benchmark indices and FX rates (`--asset-class index` / `--asset-class fx`)

```bash
python main.py --asset-class index   # FTSE 100, FTSE 250, FTSE All-Share
python main.py --asset-class fx      # GBP/USD, GBP/EUR
```

Standard Yahoo Finance tickers (`^FTSE`, `^FTMC`, `^FTAS`, `GBPUSD=X`,
`GBPEUR=X`), fetched through the exact same pipeline as every other
instrument -- no special-casing needed. Mainly useful as a yardstick
(`--portfolio-performance` below uses FTSE All-Share, `^FTAS`, by default),
or just to track "the market" alongside individual holdings.

## Portfolio dividend income (`--portfolio-income`)

```bash
python main.py --portfolio-income --portfolio-name ISA
```

Two different views of income, for a portfolio already imported via
`--import-portfolio`:

- **Actually received** -- real dividend payments, read straight from the
  Freetrade export's own `DIVIDEND`/`SPECIAL_DIVIDEND` rows (not estimated),
  totalled by UK tax year (6 Apr -- 5 Apr) and by ticker. Useful for actually
  knowing what income an ISA/GIA has generated, or for self-assessment if
  it's unwrapped.
- **Projected forward annual income** -- a rough estimate per
  currently-held ticker: net quantity held x latest stored price x today's
  trailing dividend yield. This is a projection from today's yield, not a
  promise -- it doesn't know about a dividend cut or raise announced since
  the last fetch, and says nothing about payment currency/withholding tax
  for non-GBP holdings.

Current holdings (net quantity, and net amount invested) are reconstructed
from the portfolio's own BUY/SELL transaction history (`net_holdings()` in
`data/portfolio.py`) -- dividend/interest/top-up rows don't affect share
count, so only `ORDER` rows are used for that part. One caveat: a stock
split would show up as a sudden jump in net quantity unless the broker
export itself already reflects post-split quantities; not accounted for
here.

## Portfolio performance vs a benchmark (`--portfolio-performance`)

```bash
python main.py --portfolio-performance --portfolio-name ISA
python main.py --portfolio-performance --portfolio-name ISA --benchmark ^FTSE  # vs FTSE 100 instead of All-Share
```

Compares this portfolio's return against a benchmark index's return over
the same window, from the portfolio's first-ever transaction to today. The
benchmark defaults to FTSE All-Share (`^FTAS`) and is fetched automatically
the first time if there's no stored price history for it yet.

**This is a simple money-multiple return (current value vs net cash put
in), not a time-weighted return.** It doesn't correct for *when*
contributions happened -- a portfolio built up gradually (regular top-ups
over several years) isn't directly comparable to a lump-sum benchmark
return the way a proper time-weighted calculation would be. Treat it as a
rough steer against "the market", not a precise performance attribution.
Any held ticker with no stored price history is excluded from the current
value and listed explicitly, rather than silently ignored.

## Monthly Buy / Hold / Sell highlights (`--highlights`)

```bash
python main.py --highlights
```

Wired into `run_monthly.py`'s scheduled run. **This is a transparent, rules-based
screen over data already computed elsewhere in this project — it is NOT
investment advice, and NOT a prediction of what anything will do next.**
Every label comes from a deterministic, inspectable rule (`analysis/
signals.py`), and the specific reason(s) a ticker was flagged are printed
alongside it, rather than asking you to trust a label on its own. Always
check the underlying numbers yourself before acting on any of it.

**Buy** — a watchlist ticker you don't currently hold that passes every
evaluable Graham defensive-investor criterion (`--graham`) this run.

**Sell** (for a currently-held ticker) — any of:

| Trigger | What it means |
|---|---|
| No current price available | Couldn't fetch a price at all this run — may be delisted, renamed, suspended, or a ticker typo. This doesn't know which; check manually |
| Fails the Graham screen | No longer passes every evaluable Graham criterion, this run |
| Price down ≥25% vs your cost basis | Current price vs *your own* average cost basis for that ticker (reconstructed from your transaction history) — not a market-wide benchmark |
| Implied dividend rate down ≥25% | Compares `dividend_yield × price` across the two most recent monthly ratio snapshots. This is an approximation of "did the payout rate seemingly drop" — it isn't the literal GBP dividend amount, and it can't tell a real cut apart from, say, a data glitch in one month's fetch. Needs at least two monthly snapshots to fire at all (see below) |

**Hold** — a currently-held ticker with none of the above triggered. This
is the default, not something separately "passed" — Sell only fires on an
explicit, named trigger.

**Both thresholds (25%) are constants at the top of `analysis/signals.py`**
(`PRICE_DRAWDOWN_THRESHOLD_PCT`, `DIVIDEND_DROP_THRESHOLD_PCT`) — edit them
directly if 25% doesn't match how sensitive you want this to be.

**Why the dividend-rate check needs monthly history:** the per-portfolio
`ratios` table only grows a new row when `--import-portfolio` runs —
originally only on actual re-imports. `run_monthly.py` now also calls
`--import-portfolio` with no file arguments every month (re-scanning
`BROKER_EXPORTS_DIR`'s existing portfolio subfolders — new transaction
files aren't required, it just refreshes each portfolio's fundamentals
snapshot for today). Without at least two such monthly snapshots for a
ticker, the dividend-rate-drop check simply doesn't fire for it yet — it
doesn't error, it just has nothing to compare against.

## Asset allocation check (`--allocation`)

How your portfolio splits between **stocks, bonds, cash and gold**, compared with a target, and what it would take to get there:

```bash
python main.py --allocation --portfolio-name ISA                          # vs Graham's 50/50 (default)
python main.py --allocation --portfolio-name ISA --allocation-preset permanent
python main.py --allocation --portfolio-name ISA --monthly-topup 300      # where to point new money, no selling
python main.py --allocation --portfolio-name ISA --target-allocation stocks=70,bonds=25,gold=5
python main.py --allocation --portfolio-name ISA --cash-balance 450 --monthly-expenses 1800
```

Presets (`--allocation-preset`) are well-known rules of thumb, not recommendations:

| Preset | Split | Where it comes from |
|---|---|---|
| `graham` (default) | 50% stocks / 50% bonds+cash; stocks never below 25% or above 75% | Benjamin Graham, *The Intelligent Investor* (defensive investor) |
| `60-40` | 60 / 40 | The classic balanced portfolio |
| `permanent` | 25% each: stocks, bonds, cash, gold | Harry Browne's Permanent Portfolio |
| `all-weather` | about 30 stocks / 55 bonds / 15 gold | Dalio-style All Weather. Published versions differ, so treat as approximate |
| `lifestrategy-20` ... `-100` | 20/80, 40/60, 60/40, 80/20, 100/0 | Vanguard LifeStrategy equity/bond mixes |

For a different split use `--target-allocation stocks=70,bonds=25,cash=5` (must sum to 100).

How holdings are counted: gilts count as bonds, physical gold/silver ETCs as gold, and shares, trusts, ETFs and funds as stocks. Override anything in `config.ALLOCATION_OVERRIDES` (for example a bond ETF, a money-market fund as `cash`, or a mixed fund as `{"stocks": 0.5, "bonds": 0.5}`). `EMHG.L` is already set to bonds. Uninvested cash isn't in the Freetrade export, so pass it with `--cash-balance`.

Values are in pounds (see the note on pence below). Individual gilts, and any holding with no price, are valued at what you paid and flagged. The output also shows the pounds to buy or sell per bucket to hit the target. With `--monthly-topup` it instead shows how to split this month's money across the underweight buckets without selling anything. `--monthly-expenses` prints a 3-6 month emergency-fund range. That money is meant to sit in easy-access cash **outside** the investment split.

`--highlights` also prints a one-line stocks / bonds+cash / gold split against Graham's 25-75% stock band for each portfolio.

These are rules of thumb that ignore your age, goals, tax and dealing costs. Not investment advice.

## ISA projection (`--isa-projection`)

```bash
python main.py --isa-projection --portfolio-name ISA --monthly-topup 200
python main.py --isa-projection --portfolio-name ISA --monthly-topup 200 --years 30 \
    --growth-rates 2,4,6,8 --dividend-growth 2,4
```

Starts from your portfolio's current value (priced holdings) and shows, year
by year, what it could grow to with your monthly top-ups under assumed annual
growth rates (default 3%, 5%, 7%), plus a "top-ups only" line (current value
plus contributions, zero growth) as the floor to compare against. Below that,
projected annual dividend income under assumed dividend growth rates
(default 3%, 5%, 7%), starting from today's projected income (`--portfolio-income`).
Saves a two-panel chart (`output/isa_projection_<name>.png`) and CSVs of both
projections.

### Inflation-adjusted charts

Every run now produces two charts and two sets of tables: nominal, and the
same projection in today's money (`isa_projection_<name>_real.png`). The
inflation rate defaults to the latest ONS CPI stored by `--macro` (falling
back to 2.0% with a message if none is stored); override with
`--inflation 3`. Past CPI isn't a forecast of future inflation -- try a few
values.

### Dividend targets (`--dividend-target`)

```bash
python main.py --isa-projection --portfolio-name ISA --monthly-topup 300 \
    --dividend-target 500,1000,1500 --years 25
```

For each monthly target it shows: the capital needed today
(`target x 12 / yield`, using your portfolio's current yield, or
`--target-yield 4`), how far along you are, whether your current top-ups put
you on track by the horizon (`--target-years`, default `--years`) at each
growth scenario, and **the extra monthly top-up needed if you're not**. The
targets are drawn on both charts (needed-capital lines on the value chart,
target-income lines on the dividend chart) so you can see where the
scenarios cross them. A second table gives the year projected dividend
income first meets each target under each dividend-growth scenario.

Targets are in today's money by default, so the nominal target rises with
inflation; `--targets-nominal` treats them as fixed future pounds. The
capital test holds yield constant and ignores dividend growth (conservative);
the "year reached" test uses dividend growth, so the two can disagree. A
higher-yielding portfolio needs less capital, but very high yields can signal
risk -- don't read the yield assumption as a recommendation.

**It's an illustration, not a forecast.** Real returns are lumpy and can be
negative for years. Assumptions: growth rates are annual *total* return
(dividends reinvested, so they're not added on top of the value lines);
top-ups land at month end; nominal pounds (not inflation-adjusted); no fees;
top-ups are assumed to earn the same starting dividend yield as your current
holdings. The dividend scenarios are independent of the growth scenarios.

## Commodities, investment trusts, and funds

```bash
python main.py --asset-class commodity          # raw futures prices: gold, silver, platinum, palladium, copper, oil, gas
python main.py --asset-class investment_trust   # curated list of major LSE-listed investment trusts
python main.py --asset-class fund               # your own OEICs/unit trusts (see setup below)
python main.py --all --graham                   # --all now includes every asset class, these three included
```

These three new asset classes (added alongside commodities/ETC/fund tracking)
go through the exact same pipeline as everything else in `config.py` --
`get_watchlist_fundamentals` and the Graham/screening/history code don't
know or care that a ticker is a futures contract rather than a company, so
there was no new fetching code needed, just new entries in `config.py`.
Most "fundamentals" columns (P/E, ROE, etc.) will be blank for these, the
same way they already are for gilt ETFs -- that's expected, not a bug.

**Commodities (`COMMODITIES` in `config.py`):** raw USD-denominated futures
prices via Yahoo Finance's `=F` tickers (`GC=F` gold, `SI=F` silver, `PL=F`
platinum, `PA=F` palladium, `HG=F` copper, `CL=F` WTI crude, `BZ=F` Brent
crude, `NG=F` natural gas). This is in addition to, not instead of, the
GBP-priced physical ETCs already tracked under `--asset-class etc`
(`PHAU.L`/`PHAG.L`/`SGLN.L`) -- the ETCs are the more natural choice if
you're actually holding the exposure, since they're GBP-priced and
LSE-listed like everything else here; the futures prices are a broader USD
benchmark that also covers platinum/palladium/energy, which the ETC list
doesn't.

**Investment trusts (`INVESTMENT_TRUSTS` in `config.py`):** these are
closed-end funds that trade as ordinary LSE shares (e.g. Scottish Mortgage,
`SMT.L`), so they work exactly like `COMPANIES` -- including through
`--graham`, though note Graham's criteria (built for operating companies'
balance sheets) aren't really designed for a trust's structure, so take
those results with a pinch of salt for this asset class specifically. The
list shipped here is a curated starter set of large, widely-held trusts
across several AIC sectors, **not exhaustive**: the AIC's own full member
list (theaic.co.uk) is an interactive filterable tool rather than a plain
downloadable file, so there's no `--discover`-style automatic scraper for
the full investment trust universe yet (unlike the FTSE constituent
scraping `--discover` does for ordinary companies). Add more by ticker as
you find them.

**Funds / OEICs / unit trusts (`FUNDS` in `config.py`, empty by default):**
these are open-ended funds, priced once daily via NAV rather than traded
on an exchange, and there's no clean official free API for them -- the
commercial data vendors (FE fundinfo, EDI, etc.) cover this at a
subscription price. The one piece of free access that does exist: Yahoo
Finance itself lists many UK OEICs/unit trusts under Morningstar-style
codes (format `0P` + an alphanumeric ID + `.L`), fetchable through yfinance
the same as everything else here. There's no free way to look up a fund's
code from its name or ISIN programmatically, so this is opt-in and manual:
search for your fund by name at https://uk.finance.yahoo.com/lookup, find
its `0P....L`-style symbol, and add it to `FUNDS` in `config.py`:

```python
FUNDS = {
    "0P0001ABCD.L": "Vanguard LifeStrategy 60% Equity Fund A Acc",
}
```

## Importing your own portfolio (`--import-portfolio`)

Imports a broker transaction history export, tracks it in its own set of
database tables, and calculates ratios for whatever you actually hold —
currently supports **Freetrade's** CSV export format.

```bash
# Export your transaction history from the Freetrade app first
# (Account -> Statements & documents -> Transaction history)

python main.py --import-portfolio freetrade_export.csv --portfolio-name ISA
python main.py --import-portfolio jan.csv feb.csv mar.csv --portfolio-name ISA  # several files at once
python main.py --import-portfolio my_gia_export.csv --portfolio-name GIA        # a separate portfolio
python main.py --import-portfolio ~/Downloads/freetrade --portfolio-name ISA    # a folder: imports every CSV inside
python main.py --import-portfolio --portfolio-name ISA                          # scans BROKER_EXPORTS_DIR/ISA/
python main.py --import-portfolio                                                # no name: imports every portfolio subfolder
python main.py --list-portfolios                                                 # see what's been imported
```

**Known gaps in Freetrade's own export** -- these aren't limitations of this
project, they're things Freetrade's Activity Feed CSV doesn't include at
all, so no amount of parsing logic here can recover them:

- **Transfers in from another broker** (an ISA/SIPP/GIA transfer from a
  previous provider) don't appear as rows at all, so those shares won't show
  up in `net_holdings()`, `--portfolio-income`, or `--portfolio-performance`
  -- they'll look like holdings that came from nowhere, or be missing
  entirely if the transfer brought in the *only* units of a ticker.
- **REIT tax reclaims within an ISA** aren't included either, so
  `--portfolio-income`'s "actually received" total can under-count real
  cash received for portfolios holding REITs (e.g. `SUPR.L`).
- **Queued, not-yet-executed contract notes** can appear in a same-day
  export before they've actually settled -- if you import immediately after
  placing an order, consider re-exporting a day later to avoid counting a
  trade that hasn't gone through yet.
- Freetrade has **no public API** (a long-standing, still-unfulfilled
  community request) and no official downloadable list of every tradeable
  instrument -- only an unofficial, community-maintained spreadsheet that's
  known to lag new additions. That's why `config.py`'s asset-class lists are
  curated by hand rather than scraped from Freetrade itself.

If any of this matters for your numbers (most likely the REIT reclaims or
an old transfer-in), the only fix is manual: add the missing amount/holding
yourself, since there's no export that contains it.

### Setting a default export folder (one subfolder per portfolio)

Rather than typing a file path every time, point `BROKER_EXPORTS_DIR` at a
base folder laid out with one subfolder per portfolio:

```
C:\path\to\raw\ISA\freetrade_export.csv
C:\path\to\raw\GIA\freetrade_export.csv
```

```bash
# in .env -- this is the BASE folder ("raw"), not including the portfolio name
BROKER_EXPORTS_DIR=C:\path\to\raw
```

Then:

```bash
python main.py --import-portfolio --portfolio-name ISA
# -> scans C:\path\to\raw\ISA\*.csv

python main.py --import-portfolio
# -> no name given: finds every subfolder under BROKER_EXPORTS_DIR
#    (ISA, GIA, ...) and imports each one as its own portfolio in a
#    single run -- handy for a periodic "import whatever's new" pass
```

Or override the base folder for a single run without touching `.env`:

```bash
python main.py --import-portfolio --portfolio-name ISA --broker-exports-dir C:\path\to\other_exports
```

With no `BROKER_EXPORTS_DIR` set, it defaults to `./broker_exports` inside
the project (created automatically) — so `./broker_exports/ISA/*.csv` works
out of the box with no configuration. You can also still point
`--import-portfolio` directly at a specific file, or any single folder
(not necessarily under the configured base), and it behaves the same as
before — the base-folder-with-subfolders resolution only kicks in when you
give it a portfolio name (or nothing at all) with no explicit path.

**This folder holds real financial data, so it's excluded from git** —
`.gitignore` covers `broker_exports/*.csv` specifically (the folder itself
stays tracked via a `.gitkeep`, so the project ships ready to use). If you
set `BROKER_EXPORTS_DIR` to somewhere outside the project entirely (as in
the Windows example above), that's never a git concern regardless.

Each run:

1. **Parses the CSV** and validates it actually looks like a Freetrade export
   (checks for the expected columns) before touching anything.
2. **Deduplicates automatically.** Every transaction row is fingerprinted by
   hashing every column's value together; that fingerprint is the row's
   primary key in the database, so re-importing a file you've already
   loaded — or a newer export whose date range overlaps an old one, which
   is the normal case for "last 12 months" broker exports — only inserts
   the transactions that are actually new. You'll never get duplicate rows
   from importing multiple overlapping files, and it's safe to just
   re-import your latest export every so often rather than tracking exactly
   what's new yourself.
3. **Extracts every distinct ticker** ever seen in the portfolio's history
   (buys, sells, and dividend payments all carry a ticker) and adds any that
   aren't already in `watchlist.json`, without touching entries already there.
4. **Fetches ratios and saves them** to a table scoped to that portfolio.

**Multiple portfolios stay completely separate.** Each portfolio gets its
own pair of tables in `data/market_data.db`:

```
portfolio_<name>_transactions   -- every transaction row, deduplicated
portfolio_<name>_ratios         -- latest ratios for tickers held
```

e.g. `--portfolio-name ISA` and `--portfolio-name GIA` produce
`portfolio_isa_transactions` / `portfolio_isa_ratios` and
`portfolio_gia_transactions` / `portfolio_gia_ratios` — importing into one
never reads from or writes to the other.

**A caveat on the dedup mechanism:** `TOP_UP` and `INTEREST_FROM_CASH` rows
in Freetrade's export don't carry a broker-assigned order ID the way trades
do, so their fingerprint is based on timestamp + amount + type instead. Two
genuinely separate interest payments of the same amount at the exact same
timestamp would be indistinguishable — not realistically possible for real
broker data (which timestamps to the second), but worth knowing about if
you ever see a payment count that looks one short.

**Adapting this to a different broker:** `data/portfolio.py`'s dedup,
per-portfolio tables, watchlist sync, and ratio calculation are all broker-
agnostic — only `read_freetrade_csv()` (and the `FREETRADE_COLUMNS` list it
checks against) is specific to Freetrade's export format. Swapping in
another broker's CSV mainly means writing an equivalent parsing function
for its column layout.

## Project structure

```
lse_analyzer/
├── main.py                 # CLI entry point
├── config.py                # settings, env vars, and the asset-class ticker lists
├── watchlist.json            # your list of tickers to track by default
├── run_monthly.sh            # cron wrapper that calls run_monthly.py
├── install.py                # one-step venv + install + verify, any OS (--lock, --dev, --dry-run)
├── install.sh                # wrapper for install.py (Linux/macOS)
├── run_monthly.py            # the monthly job, any OS: steps, backup, failure alert
├── LICENSE                   # MIT
├── version.py                # the version number (python main.py --version); history in CHANGELOG.md
├── ruff.toml                 # linter settings
├── .pre-commit-config.yaml   # optional pre-commit hook that runs the linter
├── monthly_tasks.py          # database backup and failure alerts used by run_monthly.py
├── setup_check.py            # package check and auto-install (stdlib only; --check-deps/--install-deps)
├── broker_exports/            # default drop folder for broker CSVs (see BROKER_EXPORTS_DIR)
├── data/
│   ├── cache.py             # short-term TTL cache (avoids re-hitting APIs same-day)
│   ├── storage.py           # long-term SQLite store: price history, dated snapshots, dividends
│   ├── fetchers.py          # yfinance + FMP fallback fetching, cache-aware
│   ├── universe.py          # discovers LSE tickers to scan for --discover (Wikipedia/FMP)
│   ├── dividends.py         # dividend payment history, yfinance + FMP fallback
│   ├── portfolio.py         # imports broker transaction CSVs into per-portfolio tables
│   └── macro.py              # BoE Bank Rate, ONS inflation, BoE gilt yields (--macro)
├── analysis/
│   ├── ratios.py              # ratio calcs, screening, sorting, trailing returns
│   ├── graham.py              # Benjamin Graham defensive-investor screen (--graham)
│   ├── signals.py             # monthly Buy/Hold/Sell rules (--highlights)
│   ├── projection.py          # ISA growth/dividend scenarios and charts (--isa-projection)
│   ├── targets.py             # dividend-income targets and top-up maths
│   └── allocation.py          # stocks/bonds/cash/gold split vs target presets (--allocation)
├── tests/                   # pytest suite (see Running the tests)
├── output/                  # timestamped CSV snapshots from each run
├── reports/                 # cron run logs (created by run_monthly.py)
├── requirements.txt         # runtime packages, minimum versions
├── requirements-lock.txt    # exact tested versions
├── requirements-dev.txt     # adds pytest + pytest-cov
├── .github/workflows/ci.yml # tests on 3.10-3.13, minimum versions, weekly live check
├── pytest.ini
└── .env.example
```

## Linting

[ruff](https://docs.astral.sh/ruff/) checks the code for unused imports, undefined names, likely bugs and import order (settings in `ruff.toml`).

```bash
ruff check .            # report problems
ruff check --fix .      # fix the ones it can fix itself
pre-commit install      # optional: run it automatically before every commit (needs: pip install pre-commit)
```

It also requires a docstring on every module, class and function. It is part of `pytest` (a test fails if the code has lint errors) and has its own job in CI.

## Running the tests

```bash
pip install -r requirements-dev.txt
pytest                                   # whole suite, about 15 seconds
pytest tests/test_allocation.py          # one module
pytest -k "pence or timezone"            # by name
pytest --cov=. --cov-report=term-missing # with line coverage (currently ~99%)
```

Live smoke tests are separate and opt-in: `pytest -m live` fetches one real ticker, dividend history, an FX rate, Bank Rate, a gilt yield, CPI and the FTSE 100 list, and checks each still has the shape the code expects. They skip (not fail) if a site can't be reached at all. GitHub Actions (`.github/workflows/ci.yml`) runs the suite on Python 3.10 to 3.13, runs it again with the oldest package versions `requirements.txt` allows, and runs the live tests every Monday so a data-source change shows up as a failed run.

The suite is safe to run anywhere. Every test gets its own temporary databases and cache files, `time.sleep` is patched out (so retry paths run instantly), and any attempt to open a network connection raises an error. Yahoo, the Bank of England, the ONS, Wikipedia and FMP are all replaced with in-memory fakes, so it needs no internet and can never touch your real `data/market_data.db`, `output/` or `broker_exports/`.

| File | Covers |
|---|---|
| `test_config.py` | Ticker lists: no duplicates across classes, valid formats, valid allocation overrides, watchlist file |
| `test_ratios.py`, `test_graham.py` | Fundamentals frame, sorting/screening/display, trailing returns; each Graham criterion incl. boundaries and missing data, statement parsing, caching, ranking |
| `test_targets.py`, `test_projection.py` | Compounding, top-up solving (checked by simulating forward), inflation deflation, charts written as real PNGs |
| `test_allocation.py`, `test_signals.py` | Bucket classification, presets, rebalance and top-up maths; Buy/Hold/Sell triggers incl. pence-vs-pound and the dividend-rate check |
| `test_storage.py`, `test_cache.py`, `test_portfolio.py` | SQLite layer, TTL cache, Freetrade CSV import and dedup, holdings, tax years, pence/FX conversion, performance |
| `test_dividends.py`, `test_fetchers.py`, `test_news.py`, `test_macro.py`, `test_universe.py` | Each data source with fake responses: parsing, fallbacks, retries, stale-cache fallback, partial failure |
| `test_setup_check.py` | Requirements parser, version rules, missing/outdated detection, install with a faked pip, prompt/env-var behaviour, `install.py --dry-run`, and checks that every import in the code is declared in `requirements.txt` and the lock file agrees with it |
| `test_monthly_tasks.py` | Backup (copy, integrity check, pruning, no partial files), each alert channel with fakes, and `run_monthly.sh` end to end with a stand-in interpreter: failed step carries on, alerts, exits 1 |
| `test_docs.py` | Every module, class and function in the project has a docstring (test files: modules, classes and helpers), and the docstrings are real sentences |
| `test_release.py` | Version is valid semver and matches the changelog, `--version` works, the code passes ruff, pre-commit and CI lint are configured |
| `test_live.py`, `test_live_marker.py`, `test_ci_config.py` | The opt-in live-source checks; that they never run by default; that the CI workflow's Python matrix and weekly live job match the project |
| `test_main.py` | Every CLI command end to end through `main.main()`, including `--output-dir`, `--no-save` and error messages |

`tests/helpers.py` has the builders (`add_prices`, `ft_order`, `ft_dividend`, `seed_portfolio`, `FakeTicker`, `FakeResponse`). To test a new portfolio feature, seed a portfolio with `seed_portfolio(tmp_path, "ISA", [ft_order(...)], ratios={...})`, add prices with `add_prices`, and call the function or `main.main()`.

## Scheduling the monthly run (cron, Task Scheduler)

The monthly job is `run_monthly.py`, identical on every OS. Schedule it with whatever your system has:

**Linux / macOS / Raspberry Pi (cron)**

1. Copy the project over and run `python install.py`.
2. `chmod +x run_monthly.sh`, then `crontab -e` and add (1st of the month, 07:00):
   ```
   0 7 1 * * /path/to/lse_analyzer/run_monthly.sh
   ```

**Windows (Task Scheduler)**

1. Run `python install.py` in the project folder.
2. In a Command Prompt (adjust the paths):
   ```
   schtasks /Create /TN "lse_analyzer monthly" /SC MONTHLY /D 1 /ST 07:00 /TR "C:\path\to\lse_analyzer\venv\Scripts\python.exe C:\path\to\lse_analyzer\run_monthly.py"
   ```
   Or use the Task Scheduler app: Action = Start a program, Program = the venv's `python.exe`, Arguments = `run_monthly.py`, Start in = the project folder. Tick "Run task as soon as possible after a scheduled start is missed" so a switched-off PC catches up.

3. Each run forces a fresh fetch (`--refresh`) across the full instrument
   universe (`--all`) with trailing returns (`--history`), updates the BoE/
   ONS macro indicators (`--macro`), re-imports every portfolio (refreshing
   each one's monthly ratio snapshot — no new transaction files needed), and
   finishes with `--highlights` (Buy/Hold/Sell, see below). Everything logs
   to `reports/`. The long-term database in `data/market_data.db` accumulates
   across runs — that's what month-over-month analysis (and the highlights'
   dividend-rate-drop check specifically) depends on.
4. **Failure alerts.** Each step runs even if an earlier one fails, and at the end
   the script exits 1 and sends an alert if anything failed (a data source
   changing format, a broken network, a failed backup). Set any of `NTFY_URL`
   (phone push via ntfy.sh), `ALERT_WEBHOOK_URL` (Slack/Discord/Teams) or the
   `SMTP_*` and `ALERT_EMAIL_TO` settings in `.env`; see `.env.example`. With none
   set, the failure is still written to the run log.
5. **Backups.** After each run `data/market_data.db` is copied with SQLite's
   backup API, integrity-checked, and the newest `BACKUP_KEEP` (default 12)
   kept. Set `BACKUP_DIR` to another drive or a synced folder: the default
   `./backups` is on the same disk as the data. Restore by copying a backup
   over `data/market_data.db`. Run one by hand with `python monthly_tasks.py backup`.

## Extending it

- Add more ratios in `analysis/ratios.py` (e.g. PEG ratio, interest cover).
- Add real gilt yield-curve data from the UK Debt Management Office or Bank
  of England, separate from the ETF proxy, for genuine fixed-income analysis.
- Add charting (matplotlib) over `data/storage.py`'s price/snapshot history.
- Add alerting (email/Slack) when a screened instrument's ratio crosses a threshold.
- Swap in a different fallback source in `data/fetchers.py` if you get an
  Alpha Vantage or Finnhub key instead of FMP.

## Notes on data quality

**Pence vs pounds.** Yahoo quotes most LSE-listed instruments in pence (`GBp`), some in pounds and some in dollars or euros. Everything that turns a stored price into pounds (portfolio value, performance, projected income, the cost-basis Sell check, allocation) converts using the currency Yahoo reports, with USD/EUR converted via the stored `GBPUSD=X` / `GBPEUR=X` rates (run `--asset-class fx` once). If the currency is unknown for a `.L` ticker it assumes pence and says so.

Free financial data APIs vary in coverage quality for LSE-listed companies
specifically (most are US-centric), and ETF/ETC fundamentals coverage is
thinner than for individual companies (e.g. no P/E for an ETF). Cross-check
anything you're about to act on against the instrument's own factsheet or
the company's investor relations page / RNS filings before making
investment decisions — this tool is for screening, not a source of truth.

## License

MIT, see `LICENSE`. This is a screening tool, not investment advice: nothing it prints is a recommendation, and you are responsible for your own decisions.
