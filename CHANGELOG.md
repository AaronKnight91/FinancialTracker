# Changelog

Versions follow [Semantic Versioning](https://semver.org/). The version lives in `version.py`.

## 1.0.0 - 2026-11-28

First release.

- Fundamentals, price history and dividend history for LSE-listed companies, ETFs, investment trusts, funds, commodities, indices and FX, stored in SQLite (`data/market_data.db`).
- Screening (`--screen`), Benjamin Graham defensive-investor screen (`--graham`, `--graham-top`), and FTSE 100/250 discovery (`--discover`).
- UK macro data: Bank Rate, CPI/CPIH inflation and gilt yields (`--macro`).
- Freetrade portfolio import, holdings, dividend income, performance vs a benchmark, with correct pence-to-pound handling.
- Monthly Buy/Hold/Sell highlights (`--highlights`), asset allocation check against Graham and other presets (`--allocation`), and ISA growth/dividend projection with inflation-adjusted charts and dividend targets (`--isa-projection`).
- Setup that works on Windows, macOS and Linux: `install.py`, package check and auto-install (`--check-deps`, `--install-deps`), requirements and lock files.
- Monthly job (`run_monthly.py`) with database backups and failure alerts (ntfy, webhook, email).
- Test suite (650+ tests, about 99% coverage), opt-in live-source tests, CI on Linux/Windows/macOS, ruff linting.
- Every module, class and function has a docstring, with comments on the non-obvious logic; checked by ruff and by the test suite.
- MIT licence.
