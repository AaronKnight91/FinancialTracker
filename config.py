"""
Central configuration for the LSE Analyzer project.

Combines:
  - env-based settings (API keys, cache TTL) from the FMP-fallback version
  - asset-class ticker lists (companies / ETFs / ETCs / GILT ETFs) from
    the broader UK-market-tracker version
"""
import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent

# Explicit path, so .env is found whatever the working directory (cron, Task Scheduler...).
load_dotenv(BASE_DIR / ".env", encoding="utf-8")

# Where CSV outputs (comparison snapshots, dividend history exports, delisted
# companies list) get saved. Override in .env, or per-run with --output-dir.
_output_dir_env = os.getenv("OUTPUT_DIR", "").strip()
OUTPUT_DIR = Path(_output_dir_env) if _output_dir_env else (BASE_DIR / "output")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Where run_monthly.sh writes cron logs. Same override pattern.
_reports_dir_env = os.getenv("REPORTS_DIR", "").strip()
REPORTS_DIR = Path(_reports_dir_env) if _reports_dir_env else (BASE_DIR / "reports")
REPORTS_DIR.mkdir(parents=True, exist_ok=True)

# --- Caching ---
# Short-term cache: avoids re-hitting APIs for repeated runs within CACHE_TTL_HOURS.
CACHE_DB_PATH = BASE_DIR / "cache.db"
CACHE_TTL_HOURS = float(os.getenv("CACHE_TTL_HOURS", "24"))

# Long-term store: accumulates a snapshot + price history every run, forever.
# This is what makes monthly Pi runs build a track record over time.
HISTORY_DB_PATH = BASE_DIR / "data" / "market_data.db"
PRICE_HISTORY_PERIOD = "5y"  # yfinance period string, used on first fetch of a ticker

# --- Fallback data source (fills gaps when Yahoo data is thin, common for UK stocks) ---
FMP_API_KEY = os.getenv("FMP_API_KEY", "").strip()
FMP_BASE_URL = "https://financialmodelingprep.com/api/v3"

# --- Watchlist (used by default unless --asset-class or --watchlist overrides it) ---
DEFAULT_WATCHLIST_PATH = BASE_DIR / "watchlist.json"

# --- Broker export files (for --import-portfolio) ---
# Base directory holding one subfolder per portfolio, e.g.:
#   BROKER_EXPORTS_DIR/ISA/*.csv
#   BROKER_EXPORTS_DIR/GIA/*.csv
# `--import-portfolio --portfolio-name ISA` scans BROKER_EXPORTS_DIR/ISA/ for
# every CSV in it; `--import-portfolio` with no name at all imports every
# subfolder found (batch mode). Override in .env or per-run with
# --broker-exports-dir. Contains real financial data, so it's gitignored.
_broker_exports_env = os.getenv("BROKER_EXPORTS_DIR", "").strip()
BROKER_EXPORTS_DIR = Path(_broker_exports_env) if _broker_exports_env else (BASE_DIR / "broker_exports")
BROKER_EXPORTS_DIR.mkdir(exist_ok=True)

# --- Asset universe ---
# Yahoo Finance tickers for the London Stock Exchange use a ".L" suffix.
# Individual UK Gilts (government bonds) don't trade on retail-accessible
# tickers -- they trade OTC via gilt-edged market makers. The practical
# workaround (used here) is to track GILT ETFs, which hold baskets of real
# gilts and are LSE-listed like any other ETF.

COMPANIES = {
    "AZN.L": "AstraZeneca",
    "SHEL.L": "Shell",
    "HSBA.L": "HSBC Holdings",
    "ULVR.L": "Unilever",
    "BP.L": "BP",
    "GSK.L": "GSK",
    "DGE.L": "Diageo",
    "RIO.L": "Rio Tinto",
    "BATS.L": "British American Tobacco",
    "VOD.L": "Vodafone Group",
    "LLOY.L": "Lloyds Banking Group",
    "BARC.L": "Barclays",
    "NG.L": "National Grid",
    "TSCO.L": "Tesco",
    "RR.L": "Rolls-Royce Holdings",
    # Added from a user's real Freetrade holdings -- tickers confirmed live,
    # not guessed, since a wrong ticker here would silently track the wrong company.
    "AV.L": "Aviva",
    "KGF.L": "Kingfisher",
    "CARD.L": "Card Factory",
    "HFD.L": "Halfords Group",
    "CURY.L": "Currys",
    "DRX.L": "Drax Group",
    "INVP.L": "Investec",
    "VTU.L": "Vertu Motors",
    "ZIG.L": "Zigup",
    "GFTU.L": "Grafton Group",
    "ELM.L": "Elementis",
    "SBRY.L": "J Sainsbury",
    "MICC.L": "The Magnum Ice Cream Company",  # demerged from Unilever, listed 8 Dec 2025
}

ETFS = {
    "VUKE.L": "Vanguard FTSE 100 UCITS ETF",
    "ISF.L": "iShares Core FTSE 100 UCITS ETF",
    "VWRL.L": "Vanguard FTSE All-World UCITS ETF",
    "VMID.L": "Vanguard FTSE 250 UCITS ETF",
    "CSPX.L": "iShares Core S&P 500 UCITS ETF",
    "EMHG.L": "iShares J.P. Morgan $ EM Bond UCITS ETF (GBP)",
    "IAPD.L": "iShares Asia Pacific Dividend UCITS ETF",
}

ETCS = {
    "PHAU.L": "WisdomTree Physical Gold",
    "PHAG.L": "WisdomTree Physical Silver",
    "SGLN.L": "iShares Physical Gold",
}

GILTS = {
    "IGLT.L": "iShares Core UK Gilts UCITS ETF",
    "VGOV.L": "Vanguard UK Gilt UCITS ETF",
    "GLTA.L": "iShares UK Gilts All Stocks UCITS ETF",
    # Individual gilts, added from a user's real holdings -- these trade on the
    # LSE's Order Book for Retail Bonds under their own short tickers (the ones
    # below are confirmed real LSE codes for these specific gilts), but unlike
    # the gilt ETFs above, yfinance's price-history coverage for individual
    # gilts is known to be patchy/unreliable (one user report found Yahoo
    # sourcing a UK gilt's quote from a German exchange instead of the LSE).
    # Expect these rows to come back mostly/entirely blank rather than assume
    # that's a bug -- the DMO stopped publishing free daily gilt prices in
    # 2017 (see the --macro gilt yield section of the README), so there's no
    # equally-reliable free fallback source for individual gilt prices either.
    "T53.L": "3 3/4% Treasury Gilt 2053",
    "TR28.L": "6% Treasury Gilt 2028",
    "TG61.L": "1/2% Treasury Gilt 2061",
    "TG46.L": "7/8% Treasury Gilt 2046",
}

# Raw commodity futures prices (USD, continuous front-month contracts via
# Yahoo Finance's "=F" tickers) -- alongside the GBP-priced physical ETCs
# above (PHAU.L/PHAG.L/SGLN.L), which are the more natural choice for
# actually holding the exposure, but don't cover platinum/palladium/energy.
COMMODITIES = {
    "GC=F": "Gold Futures",
    "SI=F": "Silver Futures",
    "PL=F": "Platinum Futures",
    "PA=F": "Palladium Futures",
    "HG=F": "Copper Futures",
    "CL=F": "WTI Crude Oil Futures",
    "BZ=F": "Brent Crude Oil Futures",
    "NG=F": "Henry Hub Natural Gas Futures",
}

# Investment trusts (closed-end funds) -- these trade as ordinary LSE shares,
# so they fetch exactly like COMPANIES above. This is a curated starter list
# of large/widely-held trusts (by AIC sector, roughly), not an exhaustive
# universe -- the AIC's own full member list (theaic.co.uk) is an
# interactive tool rather than a plain downloadable file, so unlike
# --discover's FTSE scraping there's no equivalent automatic "find every
# investment trust" mode yet. Add more by ticker as needed.
INVESTMENT_TRUSTS = {
    "SMT.L": "Scottish Mortgage Investment Trust",
    "FCIT.L": "F&C Investment Trust",
    "ALW.L": "Alliance Witan",
    "CTY.L": "City of London Investment Trust",
    "III.L": "3i Group",
    "JGGI.L": "JPMorgan Global Growth & Income",
    "BRWM.L": "BlackRock World Mining Trust",
    "PCT.L": "Polar Capital Technology Trust",
    "TMPL.L": "Temple Bar Investment Trust",
    "TRIG.L": "The Renewables Infrastructure Group",
    "UKW.L": "Greencoat UK Wind",
    "SUPR.L": "Supermarket Income REIT",
    "HFEL.L": "Henderson Far East Income",
    "SERE.L": "Schroder European Real Estate Investment Trust",
}

# OEICs/unit trusts (open-ended funds, priced once daily via NAV -- not
# exchange-traded, so no LSE ticker). Yahoo Finance does list many of these
# under Morningstar-style codes (format "0P...." + ".L"), fetchable through
# yfinance the same as everything else here, but there's no free way to look
# up a fund's code from its name/ISIN programmatically -- find yours by
# searching for the fund by name on https://uk.finance.yahoo.com/lookup and
# add it below.
FUNDS = {
    # Confirmed from a user's real holding: investing.com/Morningstar list the
    # "A Acc" share class (ISIN GB00B41XG308) under Morningstar ID 0P0000TKZO,
    # and Yahoo Finance uses the same Morningstar ID scheme for UK funds.
    "0P0000TKZO.L": "Vanguard LifeStrategy 100% Equity Fund A Acc",
    # Not added (ambiguous): several other funds from the same portfolio --
    # the "Dis" share class of the fund above, Aviva Investors Higher Income
    # Plus Fund Inc, abrdn High Yield Bond Fund Inc, and Vanguard Sterling
    # Short-Term Money Market Fund Dis -- each of these has multiple
    # similarly-named share classes (Institutional/Investor/Platform/Fund-1/
    # Fund-2, etc.) with different ISINs, and guessing wrong here would
    # silently track the wrong fund rather than fail loudly. Find your exact
    # holding's ISIN in the Freetrade app (tap the holding), search that ISIN
    # at https://uk.finance.yahoo.com/lookup, and add its code here.
}

# UK benchmark indices and GBP exchange rates -- standard Yahoo Finance
# tickers (confirmed live), fetched through the exact same pipeline as
# everything else here. Useful as a yardstick for --portfolio-performance,
# or just to track "the market" alongside individual holdings.
INDICES = {
    "^FTSE": "FTSE 100",
    "^FTMC": "FTSE 250",
    "^FTAS": "FTSE All-Share",
}

FX = {
    "GBPUSD=X": "GBP/USD",
    "GBPEUR=X": "GBP/EUR",
}

ALL_INSTRUMENTS = {**COMPANIES, **ETFS, **ETCS, **GILTS, **COMMODITIES, **INVESTMENT_TRUSTS, **FUNDS, **INDICES, **FX}

ASSET_CLASSES = {
    "company": COMPANIES,
    "etf": ETFS,
    "etc": ETCS,
    "gilt": GILTS,
    "commodity": COMMODITIES,
    "investment_trust": INVESTMENT_TRUSTS,
    "fund": FUNDS,
    "index": INDICES,
    "fx": FX,
}

# How each holding counts in --allocation. By default: gilts -> bonds,
# ETCs/commodities -> gold, everything else (shares, trusts, ETFs, funds) ->
# stocks. Override a ticker here when that's wrong -- e.g. a bond ETF/fund, a
# money-market fund (cash), or a mixed fund (give weights that sum to 1).
# Buckets: "stocks", "bonds", "cash", "gold".
ALLOCATION_OVERRIDES = {
    "EMHG.L": "bonds",  # iShares JPM $ EM Bond ETF
    # Examples to uncomment once those funds' Yahoo codes are in FUNDS above:
    # "<abrdn High Yield Bond code>.L": "bonds",
    # "<Vanguard Sterling Short-Term Money Market code>.L": "cash",
    # "<Aviva Higher Income Plus code>.L": {"stocks": 0.5, "bonds": 0.5},
}

# Default benchmark for --portfolio-performance.
DEFAULT_BENCHMARK = "^FTAS"


def asset_class_for(ticker: str) -> str:
    """Which asset class (a key of ASSET_CLASSES) a ticker belongs to, or "unknown" if it is in none."""
    for asset_class, members in ASSET_CLASSES.items():
        if ticker in members:
            return asset_class
    return "unknown"
