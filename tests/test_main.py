"""CLI-level tests: argument handling and each command's end-to-end flow,
with data fetching replaced by in-memory fakes."""
import json
import sys

import pandas as pd
import pytest

import analysis.graham as graham
import data.portfolio as portfolio
import data.storage as storage
import main
from config import asset_class_for
from tests.helpers import add_prices, ft_dividend, ft_order, seed_portfolio, write_ft_csv


def run(monkeypatch, capsys, *args):
    """Run main.main() with the given command-line arguments and return what it printed."""
    monkeypatch.setattr(sys, "argv", ["main.py", *args])
    main.main()
    return capsys.readouterr().out


def rec(ticker, name=None, **kw):
    """A complete fundamentals record for one ticker; override fields with keyword arguments."""
    base = {"ticker": ticker, "name": name or ticker, "currency": "GBp", "market_cap": 5e9, "trailing_pe": 10.0,
            "forward_pe": 9.0, "price_to_book": 1.0, "dividend_yield": 0.04, "return_on_equity": 0.15,
            "profit_margin": 0.1, "debt_to_equity": 40.0, "beta": 1.0, "fifty_two_week_high": 2.0,
            "fifty_two_week_low": 1.0, "source": "yfinance", "run_date": "2026-11-27"}
    base.update(kw)
    return base


@pytest.fixture
def fake_fetch(monkeypatch):
    """Replace main's fundamentals fetcher; returns the list of calls made."""
    calls = []
    overrides = {}

    def fake(tickers, use_cache=True):
        calls.append({"tickers": dict(tickers), "use_cache": use_cache})
        # like the real fetcher, records carry the asset class
        return [rec(t, n if n != t else None, asset_class=asset_class_for(t), **overrides.get(t, {}))
                for t, n in tickers.items()]

    monkeypatch.setattr(main, "get_watchlist_fundamentals", fake)
    fake.calls, fake.overrides = calls, overrides
    return fake


@pytest.fixture
def good_graham(monkeypatch):
    """Make every company's raw Graham data pass, so the screen outcome depends only on the test's fundamentals."""
    monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: {
        "current_ratio": 3.0, "working_capital": 100.0, "long_term_debt": 10.0,
        "net_income_by_year": {"2021": 1.0, "2022": 2.0, "2023": 3.0},
        "eps_by_year": {"2021": 1.0, "2023": 3.0}, "dividend_years": [2021, 2022, 2023]})


class TestHelpers:
    """Watchlist loading and CSV path resolution helpers."""
    def test_load_watchlist_uses_config_names_and_falls_back_to_ticker(self, tmp_path):
        p = tmp_path / "w.json"
        p.write_text(json.dumps({"watchlist": ["VOD.L", "MYSTERY.L"]}))
        out = main.load_watchlist(p)
        assert out["VOD.L"] != "VOD.L" and out["MYSTERY.L"] == "MYSTERY.L"

    def test_resolve_csv_paths_mixes_files_and_dirs_sorted(self, tmp_path, capsys):
        d = tmp_path / "d"
        d.mkdir()
        (d / "b.csv").write_text("x")
        (d / "a.csv").write_text("x")
        (d / "notes.txt").write_text("x")
        f = tmp_path / "solo.csv"
        f.write_text("x")
        out = main.resolve_csv_paths([str(d), str(f), str(tmp_path / "ghost.csv")], tmp_path)
        assert [p.rsplit("/", 1)[1] for p in out] == ["a.csv", "b.csv", "solo.csv"]
        assert "Path not found" in capsys.readouterr().out

    def test_resolve_csv_paths_defaults_to_the_given_directory(self, tmp_path):
        (tmp_path / "x.csv").write_text("x")
        assert len(main.resolve_csv_paths([], tmp_path)) == 1

    def test_resolve_csv_paths_warns_about_empty_directories(self, tmp_path, capsys):
        assert main.resolve_csv_paths([str(tmp_path)], tmp_path) == []
        assert "No CSV files" in capsys.readouterr().out

    def test_add_missing_to_watchlist(self, tmp_path):
        p = tmp_path / "w.json"
        p.write_text(json.dumps({"watchlist": ["A.L"]}))
        assert main.add_missing_to_watchlist({"A.L": "A", "B.L": "B"}, str(p)) == ["B.L"]
        assert json.loads(p.read_text())["watchlist"] == ["A.L", "B.L"]
        assert main.add_missing_to_watchlist({"A.L": "A", "B.L": "B"}, str(p)) == []

    def test_add_missing_creates_the_file(self, tmp_path):
        p = tmp_path / "new.json"
        assert main.add_missing_to_watchlist({"A.L": "A"}, str(p)) == ["A.L"]
        assert json.loads(p.read_text()) == {"watchlist": ["A.L"]}


class TestArguments:
    """Command-line parsing: unknown flags, invalid choices, defaults."""
    def test_unknown_flag_exits(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["main.py", "--nope"])
        with pytest.raises(SystemExit):
            main.parse_args()

    def test_invalid_choices_exit(self, monkeypatch):
        for argv in (["--allocation-preset", "bogus"], ["--asset-class", "bogus"], ["--sort", "bogus"]):
            monkeypatch.setattr(sys, "argv", ["main.py", *argv])
            with pytest.raises(SystemExit):
                main.parse_args()

    def test_defaults(self, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["main.py"])
        a = main.parse_args()
        assert a.allocation_preset == "graham" and a.years == 20 and a.growth_rates == "3,5,7"
        assert a.import_portfolio is None and a.monthly_topup == 0.0

    def test_graham_top_implies_graham_only(self, monkeypatch, capsys, fake_fetch, good_graham):
        out = run(monkeypatch, capsys, "--graham-top", "1", "--no-save", "--asset-class", "etf")
        assert "No companies passed" in out


class TestListAndNews:
    """The --list-portfolios and --news commands."""
    def test_list_portfolios(self, monkeypatch, capsys, tmp_path):
        assert "No portfolios imported" in run(monkeypatch, capsys, "--list-portfolios")
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 1, 1)])
        out = run(monkeypatch, capsys, "--list-portfolios")
        assert "isa" in out

    def test_news_prints_headlines_and_rns_disclaimer(self, monkeypatch, capsys):
        items = [{"title": "Big news", "publisher": "FT", "link": "http://l", "published": "2026-11-27 09:00"},
                 {"title": "Bare", "publisher": None, "link": None, "published": None}]
        monkeypatch.setattr(main.news, "fetch_news", lambda t, count: items[:count])
        out = run(monkeypatch, capsys, "--news", "VOD.L", "--news-count", "2")
        assert "- Big news -- FT (2026-11-27 09:00)" in out and "http://l" in out
        assert "- Bare\n" in out and "2 headline(s)" in out and "RNS" in out

    def test_news_none_found(self, monkeypatch, capsys):
        monkeypatch.setattr(main.news, "fetch_news", lambda t, count: [])
        assert "No news found for VOD.L" in run(monkeypatch, capsys, "--news", "VOD.L")


class TestMacroCommand:
    """The --macro command: output, CSV files and option pass-through."""
    def _summary(self, **errors):
        """A fake summary of macro results; keyword arguments name the indicators that failed."""
        keys = ["boe_bank_rate", "cpi_inflation", "gilt_yield_20y_nominal", "gilt_yield_20y_real",
                "gilt_yield_20y_inflation"]
        return {k: ({"count": 0, "latest_date": None, "latest_value": None, "error": errors[k]} if k in errors else
                    {"count": 2, "latest_date": "2026-11-01", "latest_value": 4.5, "error": None}) for k in keys}

    def _seed(self):
        """Store a little macro history so the report has numbers to print."""
        for k in ("boe_bank_rate", "cpi_inflation", "gilt_yield_20y_nominal", "gilt_yield_20y_real",
                  "gilt_yield_20y_inflation"):
            storage.save_macro_series(k, pd.DataFrame({"date": ["2026-10-01", "2026-11-01"], "value": [4.0, 4.5]}))

    def test_prints_every_indicator_and_saves_csvs(self, monkeypatch, capsys, out_dir):
        self._seed()
        monkeypatch.setattr(main.macro, "update_macro_indicators", lambda **k: self._summary())
        out = run(monkeypatch, capsys, "--macro")
        assert "BoE Bank Rate (base rate): latest = 4.50% as of 2026-11-01 (2 change-points" in out
        assert "20y Gilt Yield (real, index-linked)" in out
        assert len(list(out_dir.glob("macro_*.csv"))) == 5

    def test_failed_indicator_is_reported_not_fatal(self, monkeypatch, capsys):
        self._seed()
        monkeypatch.setattr(main.macro, "update_macro_indicators",
                            lambda **k: self._summary(cpi_inflation="ONS down"))
        out = run(monkeypatch, capsys, "--macro", "--no-save")
        assert "CPI inflation (annual rate): FAILED -- ONS down" in out and "BoE Bank Rate" in out

    def test_options_are_passed_through(self, monkeypatch, capsys):
        self._seed()
        storage.save_macro_series("cpih_inflation", pd.DataFrame({"date": ["2026-11-01"], "value": [3.0]}))
        seen = {}
        summary = {"boe_bank_rate": self._summary()["boe_bank_rate"],
                   "cpih_inflation": self._summary()["cpi_inflation"]}
        monkeypatch.setattr(main.macro, "update_macro_indicators", lambda **k: seen.update(k) or summary)
        run(monkeypatch, capsys, "--macro", "--macro-measure", "cpih", "--macro-since", "2015",
            "--macro-refresh", "--macro-no-gilt-yields", "--no-save")
        assert seen == {"measure": "cpih", "use_cache": False, "force_refresh": True,
                        "boe_start_date": "01/Jan/2015", "include_gilt_yields": False}

    def test_no_gilt_yields_hides_gilt_rows(self, monkeypatch, capsys):
        self._seed()
        s = {k: v for k, v in self._summary().items() if not k.startswith("gilt")}
        monkeypatch.setattr(main.macro, "update_macro_indicators", lambda **k: s)
        out = run(monkeypatch, capsys, "--macro", "--macro-no-gilt-yields", "--no-save")
        assert "Gilt Yield" not in out


class TestImportPortfolio:
    """The --import-portfolio command: explicit files, folder scanning, dedup and watchlist sync."""
    def _csv(self, tmp_path, name="export.csv", extra=()):
        """Write a one-order Freetrade export into tmp_path (plus any extra rows) and return its path."""
        return write_ft_csv(tmp_path / name, [ft_order("VOD", 10, 100, title="Vodafone"),
                                              ft_order("BP", 5, 50, title="BP plc"), *extra])

    def test_explicit_file_imports_syncs_watchlist_and_saves_ratios(self, monkeypatch, capsys, tmp_path, fake_fetch):
        wl = tmp_path / "wl.json"
        wl.write_text(json.dumps({"watchlist": ["VOD.L"]}))
        out = run(monkeypatch, capsys, "--import-portfolio", self._csv(tmp_path), "--portfolio-name", "ISA",
                  "--watchlist", str(wl))
        assert "2 transaction rows read: 2 new, 0 already present" in out
        assert "Added 1 new ticker(s)" in out and "BP.L" in out
        assert json.loads(wl.read_text())["watchlist"] == ["VOD.L", "BP.L"]
        ratios = portfolio.portfolio_ratios("ISA").set_index("ticker")
        assert set(ratios.index) == {"VOD.L", "BP.L"} and ratios.loc["VOD.L", "currency"] == "GBp"
        assert set(fake_fetch.calls[0]["tickers"]) == {"VOD.L", "BP.L"}

    def test_reimport_skips_duplicates(self, monkeypatch, capsys, tmp_path, fake_fetch):
        csv = self._csv(tmp_path)
        args = ("--import-portfolio", csv, "--portfolio-name", "ISA", "--watchlist", str(tmp_path / "w.json"))
        run(monkeypatch, capsys, *args)
        out = run(monkeypatch, capsys, *args)
        assert "0 new, 2 already present" in out and "No new tickers to add" in out

    def test_portfolio_name_defaults_to_file_stem(self, monkeypatch, capsys, tmp_path, fake_fetch):
        run(monkeypatch, capsys, "--import-portfolio", self._csv(tmp_path, "my_isa.csv"),
            "--watchlist", str(tmp_path / "w.json"))
        assert portfolio.list_portfolios() == ["my_isa"]

    def test_name_only_scans_the_exports_folder(self, monkeypatch, capsys, tmp_path, exports_dir, fake_fetch):
        (exports_dir / "ISA").mkdir()
        write_ft_csv(exports_dir / "ISA" / "a.csv", [ft_order("VOD", 1, 1)])
        out = run(monkeypatch, capsys, "--import-portfolio", "--portfolio-name", "ISA",
                  "--watchlist", str(tmp_path / "w.json"))
        assert "=== Portfolio: ISA ===" in out and portfolio.list_portfolios() == ["isa"]

    def test_name_only_with_missing_folder(self, monkeypatch, capsys):
        out = run(monkeypatch, capsys, "--import-portfolio", "--portfolio-name", "ISA")
        assert "No CSV files found for portfolio 'ISA'" in out

    def test_batch_mode_imports_every_subfolder_and_skips_empty_ones(self, monkeypatch, capsys, tmp_path,
                                                                     exports_dir, fake_fetch):
        for name in ("ISA", "GIA", "EMPTY"):
            (exports_dir / name).mkdir()
        write_ft_csv(exports_dir / "ISA" / "a.csv", [ft_order("VOD", 1, 1)])
        write_ft_csv(exports_dir / "GIA" / "a.csv", [ft_order("BP", 1, 1)])
        out = run(monkeypatch, capsys, "--import-portfolio", "--watchlist", str(tmp_path / "w.json"))
        assert "found 3 portfolio folder(s)" in out and "[skip] no CSV files found" in out
        assert portfolio.list_portfolios() == ["gia", "isa"]

    def test_batch_mode_without_subfolders(self, monkeypatch, capsys):
        assert "No portfolio subfolders found" in run(monkeypatch, capsys, "--import-portfolio")

    def test_batch_mode_without_exports_dir(self, monkeypatch, capsys, tmp_path):
        out = run(monkeypatch, capsys, "--import-portfolio", "--broker-exports-dir", str(tmp_path / "nope"))
        assert "doesn't exist" in out

    def test_explicit_path_with_no_csvs(self, monkeypatch, capsys, tmp_path):
        out = run(monkeypatch, capsys, "--import-portfolio", str(tmp_path / "ghost.csv"))
        assert "No CSV files found to import" in out

    def test_tickers_with_no_data_are_warned_about(self, monkeypatch, capsys, tmp_path, fake_fetch):
        monkeypatch.setattr(main, "get_watchlist_fundamentals",
                            lambda t, use_cache=True: [rec("VOD.L"), {"ticker": "BP.L", "name": None}])
        out = run(monkeypatch, capsys, "--import-portfolio", self._csv(tmp_path), "--portfolio-name", "ISA",
                  "--watchlist", str(tmp_path / "w.json"))
        assert "no data returned for: BP.L" in out

    def test_refresh_flag_disables_cache(self, monkeypatch, capsys, tmp_path, fake_fetch):
        run(monkeypatch, capsys, "--import-portfolio", self._csv(tmp_path), "--portfolio-name", "ISA",
            "--watchlist", str(tmp_path / "w.json"), "--refresh")
        assert fake_fetch.calls[0]["use_cache"] is False


@pytest.fixture
def isa(tmp_path):
    """£100 paid for 100 x VOD (now 150p = £150) plus a dividend history."""
    seed_portfolio(tmp_path, "ISA", [
        ft_order("VOD", 100, 100, ts="2025-01-02T10:00:00.000Z"),
        ft_dividend("VOD", 3.5, "2025-04-05T10:00:00.000Z"), ft_dividend("VOD", 4.0, "2025-04-06T10:00:00.000Z"),
    ], ratios={"VOD.L": {"currency": "GBp", "dividend_yield": 0.05}})
    add_prices("VOD.L", [100.0] * 5 + [150.0])
    add_prices("^FTAS", [100.0] * 5 + [110.0])
    return "ISA"


class TestPortfolioReports:
    """The --portfolio-income and --portfolio-performance commands."""
    def test_income(self, monkeypatch, capsys, isa):
        out = run(monkeypatch, capsys, "--portfolio-income", "--portfolio-name", isa)
        assert "Actually received to date: £7.50 across 2 payment(s)" in out
        assert "2024/25" in out and "2025/26" in out
        assert "~£7.50/year" in out      # 100 shares x £1.50 x 5%

    def test_income_with_nothing_recorded(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 1, 1)])
        out = run(monkeypatch, capsys, "--portfolio-income", "--portfolio-name", "ISA")
        assert "No dividend payments recorded" in out and "No current holdings with both" in out

    @pytest.mark.parametrize("flag", ["--portfolio-income", "--portfolio-performance", "--isa-projection",
                                      "--allocation"])
    def test_portfolio_commands_need_a_name(self, monkeypatch, capsys, flag):
        assert "needs --portfolio-name" in run(monkeypatch, capsys, flag)

    def test_performance(self, monkeypatch, capsys, isa):
        out = run(monkeypatch, capsys, "--portfolio-performance", "--portfolio-name", isa)
        assert "Net invested:    £100.00" in out and "Current value:   £150.00" in out
        assert "Portfolio return: +50.00%" in out and "^FTAS return since" in out and "+10.00%" in out

    def test_performance_fetches_a_missing_benchmark(self, monkeypatch, capsys, isa, fake_fetch):
        out = run(monkeypatch, capsys, "--portfolio-performance", "--portfolio-name", isa, "--benchmark", "^FTSE")
        assert "No stored price history yet for benchmark ^FTSE" in out
        assert "^FTSE" in fake_fetch.calls[0]["tickers"]

    def test_performance_unknown_portfolio(self, monkeypatch, capsys):
        assert "No transactions found" in run(monkeypatch, capsys, "--portfolio-performance",
                                              "--portfolio-name", "nope", "--benchmark", "^FTAS")

    def test_performance_flags_unpriced_tickers(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("GHOST", 1, 1)])
        add_prices("^FTAS", [1.0, 2.0])
        out = run(monkeypatch, capsys, "--portfolio-performance", "--portfolio-name", "ISA")
        assert "no stored price for GHOST.L" in out


class TestIsaProjectionCommand:
    """The --isa-projection command: tables, charts, CSVs and option validation."""
    def test_tables_charts_and_csvs(self, monkeypatch, capsys, isa, out_dir):
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--monthly-topup", "100",
                  "--years", "10", "--inflation", "2.5")
        assert "Inflation assumption: 2.5% (from --inflation)" in out
        assert "Starting value £150.00" in out and "NOMINAL -- projected value" in out
        assert "TODAY'S MONEY (2.5% inflation)" in out and "Charts saved to" in out
        names = {p.name for p in out_dir.iterdir()}
        assert {"isa_projection_ISA.png", "isa_projection_ISA_real.png", "isa_projection_ISA_value.csv",
                "isa_projection_ISA_dividends.csv", "isa_projection_ISA_real_value.csv",
                "isa_projection_ISA_real_dividends.csv"} <= names

    def test_honours_output_dir_flag(self, monkeypatch, capsys, isa, tmp_path, out_dir):
        dest = tmp_path / "elsewhere"
        run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--years", "3",
            "--output-dir", str(dest))
        assert (dest / "isa_projection_ISA.png").exists()
        assert not list(out_dir.glob("isa_projection*"))

    def test_no_save_writes_nothing(self, monkeypatch, capsys, isa, out_dir):
        run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--years", "3", "--no-save")
        assert list(out_dir.iterdir()) == []

    def test_inflation_defaults_to_stored_cpi_then_to_2(self, monkeypatch, capsys, isa):
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--years", "2", "--no-save")
        assert "Inflation assumption: 2.0% (no CPI stored yet" in out
        storage.save_macro_series("cpi_inflation", pd.DataFrame({"date": ["2026-10-01"], "value": [3.4]}))
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--years", "2", "--no-save")
        assert "3.4% (latest stored ONS CPI, 2026-10-01" in out

    def test_bad_rates(self, monkeypatch, capsys, isa):
        assert "Bad rate list" in run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa,
                                      "--growth-rates", "3,x")

    def test_dividend_targets_section(self, monkeypatch, capsys, isa):
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", isa, "--years", "10",
                  "--monthly-topup", "50", "--dividend-target", "500,1000", "--target-yield", "4", "--no-save")
        assert "Dividend targets (in today's money; sized at 4.00% yield" in out
        assert "Target /month" in out

    def test_bad_targets_and_horizon(self, monkeypatch, capsys, isa):
        base = ("--isa-projection", "--portfolio-name", isa, "--years", "5", "--no-save")
        assert "Bad --dividend-target" in run(monkeypatch, capsys, *base, "--dividend-target", "0")
        assert "exceeds --years" in run(monkeypatch, capsys, *base, "--dividend-target", "500",
                                        "--target-years", "9", "--target-yield", "4")

    def test_empty_portfolio_messages(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("GHOST", 1, 1)])
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", "ISA")
        assert "Current value is 0" in out


class TestAllocationCommand:
    """The --allocation command: reports, presets, custom targets, top-ups."""
    @pytest.fixture
    def alloc_portfolio(self, tmp_path):
        """Seed portfolio "T" with a share holding (VOD), a gold ETC (PHAU) and a bond fund (EMHG), with prices, and return its name."""
        seed_portfolio(tmp_path, "T", [ft_order("VOD", 100, 100), ft_order("PHAU", 10, 450),
                                       ft_order("EMHG", 50, 210)],
                       ratios={"VOD.L": {"currency": "GBp"}, "PHAU.L": {"currency": "GBp"},
                               "EMHG.L": {"currency": "GBP"}})
        add_prices("VOD.L", [8000])       # £80 x 100 = £8,000
        add_prices("PHAU.L", [5000])      # £500
        add_prices("EMHG.L", [4.0])       # £200
        return "T"

    def test_default_graham_report(self, monkeypatch, capsys, alloc_portfolio, out_dir):
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio)
        assert "vs Graham defensive investor" in out and "Total counted: £8,700.00" in out
        assert "OUTSIDE the 25-75% band" in out and "bonds+cash" in out
        assert "no gold/commodities bucket" in out
        assert (out_dir / "allocation_T.csv").exists()

    def test_inside_the_band(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "T", [ft_order("VOD", 1, 1), ft_order("EMHG", 1, 1)],
                       ratios={"VOD.L": {"currency": "GBP"}, "EMHG.L": {"currency": "GBP"}})
        add_prices("VOD.L", [100.0])
        add_prices("EMHG.L", [100.0])
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", "T", "--no-save")
        assert "inside the 25-75% band" in out

    def test_topup_cash_and_emergency_fund(self, monkeypatch, capsys, alloc_portfolio):
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio, "--monthly-topup", "300",
                  "--monthly-expenses", "1800", "--cash-balance", "1000", "--no-save")
        assert "Total counted: £9,700.00" in out
        assert "This month's £300.00 top-up, no selling: £300.00 to bonds+cash" in out
        assert "£5,400-£10,800" in out

    def test_preset_and_custom_target(self, monkeypatch, capsys, alloc_portfolio):
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio,
                  "--allocation-preset", "permanent", "--no-save")
        assert "Permanent Portfolio" in out and "Stocks are" not in out
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio,
                  "--target-allocation", "stocks=80,bonds=20", "--no-save")
        assert "your custom target (stocks=80,bonds=20)" in out

    def test_bad_custom_target(self, monkeypatch, capsys, alloc_portfolio):
        assert "Bad --target-allocation" in run(monkeypatch, capsys, "--allocation", "--portfolio-name",
                                                alloc_portfolio, "--target-allocation", "stocks=10")

    def test_nothing_to_value(self, monkeypatch, capsys):
        assert "No priced holdings" in run(monkeypatch, capsys, "--allocation", "--portfolio-name", "nope")

    def test_no_save_and_output_dir(self, monkeypatch, capsys, alloc_portfolio, out_dir, tmp_path):
        run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio, "--no-save")
        assert list(out_dir.iterdir()) == []
        dest = tmp_path / "x"
        run(monkeypatch, capsys, "--allocation", "--portfolio-name", alloc_portfolio, "--output-dir", str(dest))
        assert (dest / "allocation_T.csv").exists()


class TestHighlightsCommand:
    """The --highlights command: Buy/Hold/Sell sections and allocation lines."""
    @pytest.fixture
    def setup(self, monkeypatch, tmp_path, fake_fetch, good_graham):
        """Seed portfolio ISA holding ULVR (made to fail Graham) and BP, fake the fetchers, and return the --highlights arguments."""
        wl = tmp_path / "wl.json"
        wl.write_text(json.dumps({"watchlist": ["VOD.L", "ULVR.L", "BP.L"]}))
        # held: ULVR (will fail Graham) and BP (healthy); not held: VOD (passes -> Buy)
        seed_portfolio(tmp_path, "ISA", [ft_order("ULVR", 10, 380), ft_order("BP", 10, 100)],
                       ratios={"ULVR.L": {"currency": "GBp"}, "BP.L": {"currency": "GBp"}})
        add_prices("ULVR.L", [4000])
        add_prices("BP.L", [1000])
        fake_fetch.overrides["ULVR.L"] = {"trailing_pe": 40.0}
        return ["--highlights", "--watchlist", str(wl)]

    def test_buy_hold_sell_sections(self, monkeypatch, capsys, setup):
        out = run(monkeypatch, capsys, *setup)
        buy_section = out.split("Consider BUYING")[1].split("--- Portfolio")[0]
        assert "Consider BUYING (1)" in out and "VOD.L" in buy_section and "BP.L" not in buy_section
        assert "Consider SELLING (1)" in out and "ULVR.L: Currently fails the Graham" in out
        assert "Consider HOLDING (1): BP.L" in out

    def test_allocation_line_for_each_portfolio(self, monkeypatch, capsys, setup):
        out = run(monkeypatch, capsys, *setup)
        assert "Allocation: stocks 100% / bonds+cash 0% / gold 0%" in out and "OUTSIDE Graham's 25-75% band" in out

    def test_no_portfolios_still_lists_buys(self, monkeypatch, capsys, tmp_path, fake_fetch, good_graham):
        wl = tmp_path / "wl.json"
        wl.write_text(json.dumps({"watchlist": ["VOD.L"]}))
        out = run(monkeypatch, capsys, "--highlights", "--watchlist", str(wl))
        assert "Consider BUYING (1)" in out and "No portfolios imported yet" in out

    def test_allocation_failure_never_breaks_the_run(self, monkeypatch, capsys, setup):
        monkeypatch.setattr(main.allocation, "current_allocation", lambda n: (_ for _ in ()).throw(RuntimeError("x")))
        out = run(monkeypatch, capsys, *setup)
        assert "Allocation check skipped" in out and "Consider HOLDING" in out


class TestDefaultPipeline:
    """The ordinary fetch, screen, sort, print and save pipeline."""
    def test_uses_watchlist_by_default_and_prints_table(self, monkeypatch, capsys, tmp_path, fake_fetch):
        wl = tmp_path / "wl.json"
        wl.write_text(json.dumps({"watchlist": ["VOD.L", "BP.L"]}))
        out = run(monkeypatch, capsys, "--watchlist", str(wl), "--no-save")
        assert set(fake_fetch.calls[0]["tickers"]) == {"VOD.L", "BP.L"}
        assert "Fetching fundamentals for 2 tickers" in out and "VOD.L" in out and "P/E" in out

    def test_asset_class_and_all(self, monkeypatch, capsys, fake_fetch):
        import config
        run(monkeypatch, capsys, "--asset-class", "gilt", "--no-save")
        assert set(fake_fetch.calls[-1]["tickers"]) == set(config.GILTS)
        run(monkeypatch, capsys, "--all", "--no-save")
        assert set(fake_fetch.calls[-1]["tickers"]) == set(config.ALL_INSTRUMENTS)

    def test_saves_timestamped_csv(self, monkeypatch, capsys, fake_fetch, out_dir):
        out = run(monkeypatch, capsys, "--asset-class", "etc")
        files = list(out_dir.glob("lse_snapshot_*.csv"))
        assert len(files) == 1 and "Saved full snapshot" in out
        assert "PHAU.L" in files[0].read_text()

    def test_output_dir_flag(self, monkeypatch, capsys, fake_fetch, tmp_path):
        dest = tmp_path / "custom"
        run(monkeypatch, capsys, "--asset-class", "etc", "--output-dir", str(dest))
        assert len(list(dest.glob("lse_snapshot_*.csv"))) == 1

    def test_screen_filters_and_reports_empty(self, monkeypatch, capsys, fake_fetch):
        fake_fetch.overrides["VOD.L"] = {"trailing_pe": 5.0}
        fake_fetch.overrides["BP.L"] = {"trailing_pe": 50.0}
        import config
        monkeypatch.setattr(config, "COMPANIES", config.COMPANIES)
        out = run(monkeypatch, capsys, "--asset-class", "company", "--screen", "--max-pe", "10", "--no-save")
        assert "VOD.L" in out and "BP.L" not in out
        out = run(monkeypatch, capsys, "--asset-class", "company", "--screen", "--max-pe", "0.1", "--no-save")
        assert "No instruments matched" in out

    def test_sort_option(self, monkeypatch, capsys, fake_fetch):
        fake_fetch.overrides["VOD.L"] = {"trailing_pe": 30.0}
        fake_fetch.overrides["BP.L"] = {"trailing_pe": 3.0}
        out = run(monkeypatch, capsys, "--asset-class", "company", "--sort", "pe", "--no-save")
        assert out.index("BP.L") < out.index("VOD.L")

    def test_missing_data_is_warned_about(self, monkeypatch, capsys):
        monkeypatch.setattr(main, "get_watchlist_fundamentals",
                            lambda t, use_cache=True: [rec("VOD.L"), {"ticker": "BP.L", "name": None}])
        out = run(monkeypatch, capsys, "--asset-class", "company", "--no-save")
        assert "no data returned for: BP.L" in out

    def test_graham_columns_and_ranked_view(self, monkeypatch, capsys, fake_fetch, good_graham, out_dir):
        out = run(monkeypatch, capsys, "--asset-class", "company", "--graham", "--graham-only")
        assert "pass every evaluable Graham criterion" in out or "passes every evaluable" in out
        assert "G:PE<=15" in out and "8/8" in out
        assert len(list(out_dir.glob("graham_top_picks_*.csv"))) == 1

    def test_graham_skips_non_companies_with_a_note(self, monkeypatch, capsys, fake_fetch, good_graham):
        out = run(monkeypatch, capsys, "--asset-class", "etf", "--graham", "--no-save")
        assert "Graham criteria only apply to companies" in out and "approximated from free data" in out

    def test_history_adds_trailing_return_columns(self, monkeypatch, capsys, fake_fetch):
        add_prices("PHAU.L", [100 + i for i in range(60)])
        out = run(monkeypatch, capsys, "--asset-class", "etc", "--history", "--no-save")
        assert "return_1m" in out

    def test_dividends_flag_saves_history(self, monkeypatch, capsys, fake_fetch, out_dir):
        import data.dividends as dividends
        monkeypatch.setattr(dividends, "get_dividend_history",
                            lambda t, use_cache=True: [{"date": "2025-06-01", "amount": 1.5, "source": "yfinance"}])
        out = run(monkeypatch, capsys, "--asset-class", "etc", "--dividends")
        assert "Div Yrs" in out and "Last Div Amt" in out
        assert len(list(out_dir.glob("dividend_history_*.csv"))) == 1
        assert len(storage.dividend_history("PHAU.L")) == 1

    def test_discover_uses_universe_and_prefilter(self, monkeypatch, capsys, fake_fetch, good_graham):
        monkeypatch.setattr(main.universe, "get_universe", lambda **k: ({"VOD.L": "Vodafone", "BP.L": "BP"},
                                                                         {"VOD.L": "FTSE 100", "BP.L": "FTSE 250"}))
        fake_fetch.overrides["BP.L"] = {"trailing_pe": 99.0}      # filtered out by the P/E pre-filter
        out = run(monkeypatch, capsys, "--discover", "--no-save")
        assert "Universe: 2 companies" in out and "1/2 companies advance to full Graham checks" in out
        assert "FTSE 100" in out

    def test_list_delisted(self, monkeypatch, capsys, out_dir):
        monkeypatch.setattr(main.universe, "fetch_wikipedia_delisted_companies",
                            lambda **k: {"Beta Ltd": "http://b", "Alpha plc": "http://a"})
        out = run(monkeypatch, capsys, "--list-delisted")
        assert "Found 2 companies" in out
        saved = next(out_dir.glob("delisted_companies_*.csv")).read_text()
        assert saved.index("Alpha plc") < saved.index("Beta Ltd")
        out = run(monkeypatch, capsys, "--list-delisted", "--no-save")
        assert "Alpha plc" in out


class TestRemainingMessages:
    """Less common messages and branches that the other classes do not reach."""
    def test_performance_with_nothing_net_invested(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100), ft_order("VOD", 10, 100, side="SELL")],
                       ratios={"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [1.0])
        add_prices("^FTAS", [1.0, 2.0])
        out = run(monkeypatch, capsys, "--portfolio-performance", "--portfolio-name", "ISA")
        assert "n/a (no net amount invested" in out

    def test_projection_notes_unpriced_holdings_and_zero_yield(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 100, 100), ft_order("GHOST", 1, 1)],
                       ratios={"VOD.L": {"currency": "GBP"}})          # priced, but no dividend yield
        add_prices("VOD.L", [1.5])
        out = run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", "ISA", "--years", "2",
                  "--dividend-target", "500", "--no-save")
        assert "no price for GHOST.L" in out
        assert "Portfolio yield is 0%" in out

    def test_allocation_prints_notes_section(self, monkeypatch, capsys, tmp_path):
        seed_portfolio(tmp_path, "T", [ft_order("TG61", 1, 100)])
        out = run(monkeypatch, capsys, "--allocation", "--portfolio-name", "T", "--no-save")
        assert "Notes:" in out and "individual gilt valued at what you paid" in out

    def test_highlights_with_no_buys_no_holdings_and_no_sells(self, monkeypatch, capsys, tmp_path, fake_fetch, good_graham):
        wl = tmp_path / "wl.json"
        wl.write_text(json.dumps({"watchlist": ["PHAU.L"]}))          # not a company: never a Buy
        seed_portfolio(tmp_path, "EMPTY", [ft_order("VOD", 1, 1), ft_order("VOD", 1, 1, side="SELL")])
        seed_portfolio(tmp_path, "OK", [ft_order("PHAU", 1, 450)], ratios={"PHAU.L": {"currency": "GBp"}},
                       filename="ok.csv")
        add_prices("PHAU.L", [45000])
        out = run(monkeypatch, capsys, "--highlights", "--watchlist", str(wl))
        assert "None of your watchlist's non-held tickers" in out
        assert "No current holdings." in out
        assert "Consider SELLING (0):\n  None." in out

    def test_dividends_flag_with_no_history_anywhere(self, monkeypatch, capsys, fake_fetch):
        import data.dividends as dividends
        monkeypatch.setattr(dividends, "get_dividend_history", lambda t, use_cache=True: [])
        out = run(monkeypatch, capsys, "--asset-class", "etc", "--dividends", "--no-save")
        assert "No dividend history found for any ticker" in out

    def test_discover_show_all_saves_discovery_file(self, monkeypatch, capsys, fake_fetch, good_graham, out_dir):
        monkeypatch.setattr(main.universe, "get_universe", lambda **k: ({"VOD.L": "Vodafone"}, {"VOD.L": "FTSE 100"}))
        out = run(monkeypatch, capsys, "--discover", "--discover-show-all")
        assert len(list(out_dir.glob("graham_discovery_*.csv"))) == 1 and "Saved full snapshot" in out

    def test_graham_ranked_view_notes_cache_use_unless_refreshing(self, monkeypatch, capsys, fake_fetch, good_graham):
        out = run(monkeypatch, capsys, "--asset-class", "company", "--graham-top", "1", "--no-save")
        assert "using cached fundamentals" in out
        out = run(monkeypatch, capsys, "--asset-class", "company", "--graham-top", "1", "--no-save", "--refresh")
        assert "using cached fundamentals" not in out

    def test_projection_for_unknown_portfolio(self, monkeypatch, capsys):
        assert "No transactions found" in run(monkeypatch, capsys, "--isa-projection", "--portfolio-name", "nope")
