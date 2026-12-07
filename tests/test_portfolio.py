"""data/portfolio.py: importing Freetrade exports, holdings, income, tax years and performance."""
import pandas as pd
import pytest

import data.portfolio as portfolio
from tests.helpers import add_prices, ft_dividend, ft_order, seed_portfolio, write_ft_csv


class TestNaming:
    """Safe table names from portfolio names (including injection-shaped input) and column names."""
    @pytest.mark.parametrize("raw,expected", [
        ("ISA", "isa"), (" My ISA! ", "my_isa"), ("a--b", "a_b"), ("GIA_2024", "gia_2024"),
    ])
    def test_sanitize(self, raw, expected):
        assert portfolio.sanitize_table_name(raw) == expected

    @pytest.mark.parametrize("bad", ["", "   ", "!!!", "---"])
    def test_sanitize_rejects_unusable_names(self, bad):
        with pytest.raises(ValueError):
            portfolio.sanitize_table_name(bad)

    def test_sql_injection_shaped_names_are_neutralised(self):
        name = portfolio.sanitize_table_name('x"; DROP TABLE prices; --')
        assert name.replace("_", "").isalnum()

    def test_table_names(self):
        assert portfolio.transactions_table_name("ISA") == "portfolio_isa_transactions"
        assert portfolio.ratios_table_name("ISA") == "portfolio_isa_ratios"

    def test_snake_case(self):
        assert portfolio._snake_case("Buy / Sell") == "buy_sell"
        assert portfolio._snake_case("FX Fee (BPS)") == "fx_fee_bps"
        assert portfolio._snake_case(" Price per Share in Account Currency ") == "price_per_share_in_account_currency"


class TestReadCsv:
    """Reading and validating a Freetrade export, with row hashes for deduplication."""
    def test_valid_file_gets_hash_and_source(self, tmp_path):
        path = write_ft_csv(tmp_path / "jan.csv", [ft_order("VOD", 10, 100)])
        df = portfolio.read_freetrade_csv(path)
        assert df["source_file"].iloc[0] == "jan.csv"
        assert len(df["row_hash"].iloc[0]) == 64
        assert "buy_sell" in df.columns

    def test_missing_columns_rejected_with_names(self, tmp_path):
        p = tmp_path / "bad.csv"
        pd.DataFrame({"Ticker": ["X"], "Quantity": [1]}).to_csv(p, index=False)
        with pytest.raises(ValueError, match="doesn't look like a Freetrade"):
            portfolio.read_freetrade_csv(str(p))

    def test_identical_rows_hash_identically_different_rows_differ(self, tmp_path):
        row = ft_order("VOD", 10, 100)
        other = dict(row, **{"Total Amount": "101"})
        df = portfolio.read_freetrade_csv(write_ft_csv(tmp_path / "a.csv", [row, dict(row), other]))
        assert df["row_hash"].iloc[0] == df["row_hash"].iloc[1] != df["row_hash"].iloc[2]


class TestImport:
    """Importing exports: counts, idempotence, overlap and isolation between portfolios."""
    def test_counts_and_idempotence(self, tmp_path):
        csv = write_ft_csv(tmp_path / "a.csv", [ft_order("VOD", 10, 100), ft_order("BP", 5, 50)])
        first = portfolio.import_transactions("ISA", [csv])
        assert first == {"rows_seen": 2, "rows_inserted": 2, "rows_duplicate": 0}
        again = portfolio.import_transactions("ISA", [csv])
        assert again == {"rows_seen": 2, "rows_inserted": 0, "rows_duplicate": 2}

    def test_overlapping_exports_dedupe(self, tmp_path):
        a, b, c = ft_order("VOD", 10, 100), ft_order("BP", 5, 50), ft_order("GSK", 1, 20)
        f1 = write_ft_csv(tmp_path / "1.csv", [a, b])
        f2 = write_ft_csv(tmp_path / "2.csv", [b, c])
        s = portfolio.import_transactions("ISA", [f1, f2])
        assert s == {"rows_seen": 4, "rows_inserted": 3, "rows_duplicate": 1}

    def test_portfolios_are_isolated(self, tmp_path):
        csv = write_ft_csv(tmp_path / "a.csv", [ft_order("VOD", 10, 100)])
        portfolio.import_transactions("ISA", [csv])
        portfolio.import_transactions("GIA", [csv])
        assert portfolio.list_portfolios() == ["gia", "isa"]
        assert len(portfolio.net_holdings("ISA")) == 1 and len(portfolio.net_holdings("GIA")) == 1

    def test_bad_file_raises_before_inserting(self, tmp_path):
        bad = tmp_path / "bad.csv"
        pd.DataFrame({"x": [1]}).to_csv(bad, index=False)
        with pytest.raises(ValueError):
            portfolio.import_transactions("ISA", [str(bad)])

    def test_tickers_with_title(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100, title="Vodafone"),
                                         ft_order("BT.A", 1, 2, title="BT Group")])
        assert portfolio.get_portfolio_tickers("ISA") == {"VOD.L": "Vodafone", "BT-A.L": "BT Group"}

    def test_get_tickers_for_unknown_portfolio(self):
        assert portfolio.get_portfolio_tickers("nothing") == {}

    def test_dividend_rows_with_blank_ticker_are_ignored(self, tmp_path):
        row = ft_order("", 1, 1)
        row["Type"] = "TOP_UP"
        seed_portfolio(tmp_path, "ISA", [row, ft_order("VOD", 1, 1)])
        assert list(portfolio.get_portfolio_tickers("ISA")) == ["VOD.L"]


class TestNetHoldings:
    """Net quantity and cost basis from buy and sell orders."""
    def test_buys_and_sells_net_off(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [
            ft_order("VOD", 10, 100), ft_order("VOD", 5, 60), ft_order("VOD", 4, 50, side="SELL"),
        ])
        h = portfolio.net_holdings("ISA").set_index("ticker").loc["VOD.L"]
        assert h["net_quantity"] == 11
        assert h["net_invested"] == pytest.approx(100 + 60 - 50)

    def test_fully_sold_position_nets_to_zero(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100), ft_order("VOD", 10, 120, side="SELL")])
        assert portfolio.net_holdings("ISA").iloc[0]["net_quantity"] == 0

    def test_dividends_and_other_rows_do_not_change_quantity(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100),
                                         ft_dividend("VOD", 3.5, "2025-06-01T00:00:00.000Z")])
        assert portfolio.net_holdings("ISA").iloc[0]["net_quantity"] == 10

    def test_fractional_shares(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 0.25, 10), ft_order("VOD", 0.5, 20)])
        assert portfolio.net_holdings("ISA").iloc[0]["net_quantity"] == pytest.approx(0.75)

    def test_first_transaction_is_earliest(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 1, 1, ts="2025-03-01T09:00:00.000Z"),
                                         ft_order("VOD", 1, 1, ts="2024-02-01T09:00:00.000Z")])
        assert portfolio.net_holdings("ISA").iloc[0]["first_transaction"].year == 2024

    def test_unknown_portfolio_is_empty_with_columns(self):
        df = portfolio.net_holdings("nope")
        assert df.empty and list(df.columns) == ["ticker", "net_quantity", "net_invested", "first_transaction"]

    def test_garbage_numbers_count_as_zero(self, tmp_path):
        row = ft_order("VOD", 10, 100)
        row["Quantity"] = "n/a"
        seed_portfolio(tmp_path, "ISA", [row])
        assert portfolio.net_holdings("ISA").iloc[0]["net_quantity"] == 0

    def test_parse_float(self):
        assert portfolio._parse_float("1.5") == 1.5
        assert portfolio._parse_float(None) == 0.0
        assert portfolio._parse_float("x") == 0.0
        assert portfolio._parse_float(float("nan")) != portfolio._parse_float(float("nan"))  # NaN passes through


class TestTaxYearAndDividends:
    """UK tax-year boundaries and dividends received."""
    @pytest.mark.parametrize("date,expected", [
        ("2025-04-05", "2024/25"), ("2025-04-06", "2025/26"), ("2025-01-01", "2024/25"),
        ("2025-12-31", "2025/26"), ("2099-04-06", "2099/00"),
    ])
    def test_uk_tax_year_boundaries(self, date, expected):
        assert portfolio._uk_tax_year(pd.Timestamp(date)) == expected

    def test_dividends_received(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [
            ft_order("VOD", 10, 100),
            ft_dividend("VOD", 3.5, "2025-04-05T10:00:00.000Z"),
            ft_dividend("VOD", 4.0, "2025-04-06T10:00:00.000Z"),
            ft_dividend("BP", 10.0, "2025-08-01T10:00:00.000Z", special=True),
        ])
        d = portfolio.dividends_received("ISA")
        assert d["amount"].tolist() == [3.5, 4.0, 10.0]
        assert d["tax_year"].tolist() == ["2024/25", "2025/26", "2025/26"]
        assert d["ticker"].tolist() == ["VOD.L", "VOD.L", "BP.L"]

    def test_no_dividends_or_portfolio(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100)])
        assert portfolio.dividends_received("ISA").empty
        assert portfolio.dividends_received("nope").empty


class TestRatiosTables:
    """Saving and reading each portfolio's dated ratio snapshots."""
    def test_latest_per_ticker_and_history(self):
        portfolio.save_portfolio_ratios("ISA", [
            {"ticker": "A.L", "run_date": "2026-10-01", "dividend_yield": 0.05},
            {"ticker": "A.L", "run_date": "2026-11-01", "dividend_yield": 0.04},
            {"ticker": "B.L", "run_date": "2026-10-01", "dividend_yield": 0.01},
        ])
        latest = portfolio.portfolio_ratios("ISA").set_index("ticker")
        assert latest.loc["A.L", "dividend_yield"] == 0.04 and len(latest) == 2
        assert len(portfolio.ratios_history("ISA")) == 3

    def test_extra_keys_in_records_are_ignored(self):
        portfolio.save_portfolio_ratios("ISA", [{"ticker": "A.L", "run_date": "2026-10-01", "junk": 1}])
        assert "junk" not in portfolio.portfolio_ratios("ISA").columns

    def test_empty_record_list_is_noop(self):
        portfolio.save_portfolio_ratios("ISA", [])
        assert portfolio.portfolio_ratios("ISA").empty

    def test_unknown_portfolio_gives_empty(self):
        assert portfolio.portfolio_ratios("nope").empty and portfolio.ratios_history("nope").empty

    def test_resaving_same_day_replaces(self):
        for y in (0.01, 0.02):
            portfolio.save_portfolio_ratios("ISA", [{"ticker": "A.L", "run_date": "2026-10-01", "dividend_yield": y}])
        assert portfolio.ratios_history("ISA")["dividend_yield"].tolist() == [0.02]

    def test_currency_map(self):
        portfolio.save_portfolio_ratios("ISA", [
            {"ticker": "A.L", "run_date": "2026-10-01", "currency": "GBp"},
            {"ticker": "B.L", "run_date": "2026-10-01", "currency": None},
            {"ticker": "C.L", "run_date": "2026-10-01", "currency": "  "},
        ])
        assert portfolio.currency_map("ISA") == {"A.L": "GBp"}
        assert portfolio.currency_map("nope") == {}


class TestLatestPriceGbp:
    """Converting stored prices to pounds: pence, pounds and foreign currencies."""
    def test_pence_to_pounds(self):
        add_prices("A.L", [4000])
        for code in ("GBp", "GBX", "GBx"):
            assert portfolio.latest_price_gbp("A.L", code) == (40.0, None)

    def test_pounds_unchanged(self):
        add_prices("A.L", [3.5])
        assert portfolio.latest_price_gbp("A.L", "GBP") == (3.5, None)

    def test_usd_and_eur_use_stored_fx(self):
        add_prices("A.L", [500])
        add_prices("GBPUSD=X", [1.25])
        add_prices("GBPEUR=X", [1.10])
        assert portfolio.latest_price_gbp("A.L", "USD")[0] == pytest.approx(400)
        assert portfolio.latest_price_gbp("A.L", "EUR")[0] == pytest.approx(500 / 1.10)

    def test_foreign_price_without_fx_rate(self):
        add_prices("A.L", [500])
        price, note = portfolio.latest_price_gbp("A.L", "USD")
        assert price is None and "GBPUSD=X" in note

    def test_no_price_stored(self):
        assert portfolio.latest_price_gbp("A.L", "GBP") == (None, "no stored price")

    def test_unknown_currency_on_lse_ticker_assumes_pence_and_says_so(self):
        add_prices("A.L", [4000])
        for cur in (None, "", "  "):
            price, note = portfolio.latest_price_gbp("A.L", cur)
            assert price == 40.0 and "assumed pence" in note

    def test_unknown_currency_on_non_lse_ticker_is_not_guessed(self):
        add_prices("GC=F", [2000])
        price, note = portfolio.latest_price_gbp("GC=F", None)
        assert price is None and "currency unknown" in note

    def test_unsupported_currency(self):
        add_prices("A.L", [1])
        price, note = portfolio.latest_price_gbp("A.L", "JPY")
        assert price is None and "JPY" in note

    def test_uses_the_most_recent_non_null_close(self):
        add_prices("A.L", [100, float("nan")])
        assert portfolio.latest_price_gbp("A.L", "GBP")[0] == 100


class TestProjectedIncome:
    """Forward dividend income from holdings, prices and yields."""
    def test_quantity_times_pound_price_times_yield(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 100, 100)],
                       ratios={"VOD.L": {"currency": "GBp", "dividend_yield": 0.05}})
        add_prices("VOD.L", [80])  # 80p
        row = portfolio.projected_annual_income("ISA").iloc[0]
        assert row["price"] == pytest.approx(0.80)
        assert row["projected_annual_income"] == pytest.approx(100 * 0.80 * 0.05)
        assert row["dividend_yield_pct"] == pytest.approx(5.0)

    def test_missing_yield_or_price_gives_none_not_a_crash(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 10), ft_order("BP", 10, 10)],
                       ratios={"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [1.0])
        out = portfolio.projected_annual_income("ISA").set_index("ticker")
        assert pd.isna(out.loc["VOD.L", "projected_annual_income"])
        assert pd.isna(out.loc["BP.L", "price"])

    def test_sold_out_positions_excluded_and_empty_portfolio(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 10), ft_order("VOD", 10, 12, side="SELL")])
        assert portfolio.projected_annual_income("ISA").empty
        assert portfolio.projected_annual_income("nope").empty


class TestPerformance:
    """Portfolio value and return in pounds against a benchmark over the same window."""
    def _setup(self, tmp_path, ts="2025-01-02T15:30:00.000Z"):
        """Seed a portfolio with one purchase and its prices, then return portfolio_performance against ^FTAS."""
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 100, 100, ts=ts)],
                       ratios={"VOD.L": {"currency": "GBp"}})
        add_prices("VOD.L", [100] * 5 + [150])   # 150p x 100 = £150 vs £100 paid
        return portfolio.portfolio_performance("ISA", "^FTAS")

    def test_value_in_pounds_and_return(self, tmp_path):
        r = self._setup(tmp_path)
        assert r["current_value"] == pytest.approx(150.0)
        assert r["net_invested"] == pytest.approx(100.0)
        assert r["portfolio_return_pct"] == pytest.approx(50.0)
        assert r["unpriced_tickers"] == []

    def test_benchmark_return_over_the_same_window(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 1, 1, ts="2026-11-23T15:30:00.000Z")],
                       ratios={"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [1.0] * 6)
        add_prices("^FTAS", [100, 101, 102, 103, 104, 110])  # 22 Nov .. 27 Nov
        r = portfolio.portfolio_performance("ISA", "^FTAS")
        # first transaction 23 Nov mid-afternoon; its own day's close (101) must be included
        assert r["benchmark_start_date"] == "2026-11-23"
        assert r["benchmark_return_pct"] == pytest.approx((110 / 101 - 1) * 100, abs=0.01)

    def test_missing_benchmark_history(self, tmp_path):
        r = self._setup(tmp_path)
        assert r["benchmark_return_pct"] is None and r["benchmark_start_date"] is None

    def test_unpriced_holdings_are_reported_not_hidden(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 1, 1), ft_order("GHOST", 1, 1)],
                       ratios={"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [2.0])
        r = portfolio.portfolio_performance("ISA")
        assert r["unpriced_tickers"] == ["GHOST.L"] and r["current_value"] == pytest.approx(2.0)

    def test_no_transactions(self):
        assert "error" in portfolio.portfolio_performance("nope")

    def test_sells_reduce_net_invested(self, tmp_path):
        seed_portfolio(tmp_path, "ISA", [ft_order("VOD", 10, 100), ft_order("VOD", 5, 80, side="SELL")],
                       ratios={"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [10.0])
        r = portfolio.portfolio_performance("ISA")
        assert r["net_invested"] == pytest.approx(20.0) and r["current_value"] == pytest.approx(50.0)


def test_net_holdings_with_a_table_but_no_order_rows(tmp_path):
    seed_portfolio(tmp_path, "ISA", [ft_dividend("VOD", 1.0, "2025-01-01T00:00:00.000Z")])
    df = portfolio.net_holdings("ISA")
    assert df.empty and list(df.columns) == ["ticker", "net_quantity", "net_invested", "first_transaction"]


# ---- text encodings from other operating systems ----------------------------

class TestCsvEncodings:
    """Exports saved with a BOM or in the older Windows encoding still import."""
    def _write(self, tmp_path, encoding):
        """Write a one-order export in the given text encoding and return its path."""
        from tests.helpers import ft_order
        df = pd.DataFrame([ft_order("VOD.L", 10, 100.0, title="Vodafone £ plc")],
                          columns=portfolio.FREETRADE_COLUMNS)
        path = tmp_path / "ft.csv"
        path.write_bytes(df.to_csv(index=False).encode(encoding))
        return path

    def test_utf8_with_bom_from_excel(self, tmp_path):
        df = portfolio.read_freetrade_csv(self._write(tmp_path, "utf-8-sig"))
        assert "\ufeff" not in "".join(df.columns)         # no BOM stuck to the first header
        assert df.loc[0, "title"] == "Vodafone £ plc"

    def test_cp1252_resave_from_windows_excel(self, tmp_path):
        df = portfolio.read_freetrade_csv(self._write(tmp_path, "cp1252"))
        assert df.loc[0, "title"] == "Vodafone £ plc"
