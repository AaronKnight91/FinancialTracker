"""analysis/signals.py: the monthly rules-based Buy / Hold / Sell logic."""
import pandas as pd
import pytest

import analysis.signals as signals
from tests.helpers import add_prices, ft_order, seed_portfolio


class TestBuyCandidates:
    """Buy candidates: Graham passers that are not already held."""
    def _df(self):
        """A screened frame of four tickers: two pass the Graham screen, one fails and one could not be evaluated."""
        return pd.DataFrame({
            "ticker": ["A.L", "B.L", "C.L", "D.L"],
            "passes_graham": [True, True, False, None],
        })

    def test_only_unheld_passers(self):
        out = signals.buy_candidates(self._df(), held_tickers={"A.L"})
        assert out["ticker"].tolist() == ["B.L"]

    def test_failures_and_unevaluable_are_excluded(self):
        assert signals.buy_candidates(self._df(), held_tickers=set())["ticker"].tolist() == ["A.L", "B.L"]

    def test_everything_held_gives_empty(self):
        assert signals.buy_candidates(self._df(), {"A.L", "B.L", "C.L", "D.L"}).empty

    def test_requires_screened_input(self):
        with pytest.raises(ValueError):
            signals.buy_candidates(pd.DataFrame({"ticker": ["A.L"]}), set())

    def test_returns_a_copy(self):
        df = self._df()
        out = signals.buy_candidates(df, set())
        out["x"] = 1
        assert "x" not in df.columns


def _hold(tmp_path, orders, ratios=None, name="ISA"):
    """Seed a portfolio holding the given orders (and optional ratio snapshots)."""
    seed_portfolio(tmp_path, name, orders, ratios=ratios or {})


class TestHeldTickerSignals:
    """Hold or Sell for each holding: drawdown threshold, pence handling, missing prices."""
    def test_healthy_holding_is_hold(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})  # cost £100/sh
        add_prices("VOD.L", [110.0])
        r = signals.held_ticker_signals("ISA").iloc[0]
        assert r["signal"] == "Hold" and r["reasons"] == ""
        assert r["avg_cost"] == 100 and r["price"] == 110

    def test_drawdown_at_exactly_the_threshold_sells(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [75.0])        # -25.0%
        r = signals.held_ticker_signals("ISA").iloc[0]
        assert r["signal"] == "Sell" and "down 25%" in r["reasons"]

    def test_just_inside_threshold_holds(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [75.5])
        assert signals.held_ticker_signals("ISA").iloc[0]["signal"] == "Hold"

    def test_pence_quoted_price_is_compared_in_pounds(self, tmp_path):
        # £38 average cost; quote is 2500p = £25 -> -34%. Compared raw (2500 vs 38) it would look like +6,000%.
        _hold(tmp_path, [ft_order("ULVR", 10, 380)], {"ULVR.L": {"currency": "GBp"}})
        add_prices("ULVR.L", [2500])
        r = signals.held_ticker_signals("ISA").iloc[0]
        assert r["signal"] == "Sell" and r["price"] == 25.0

    def test_pence_quoted_healthy_holding_is_not_falsely_sold(self, tmp_path):
        _hold(tmp_path, [ft_order("ULVR", 10, 380)], {"ULVR.L": {"currency": "GBp"}})
        add_prices("ULVR.L", [4000])
        assert signals.held_ticker_signals("ISA").iloc[0]["signal"] == "Hold"

    def test_no_price_is_a_sell_with_explanation(self, tmp_path):
        _hold(tmp_path, [ft_order("GHOST", 1, 10)])
        r = signals.held_ticker_signals("ISA").iloc[0]
        assert r["signal"] == "Sell" and "No current price" in r["reasons"] and pd.isna(r["price"])

    def test_graham_failure_triggers_sell(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [100.0])
        screened = pd.DataFrame({"ticker": ["VOD.L"], "passes_graham": [False]})
        r = signals.held_ticker_signals("ISA", graham_screened_df=screened).iloc[0]
        assert r["signal"] == "Sell" and "fails the Graham" in r["reasons"]

    @pytest.mark.parametrize("verdict", [True, None])
    def test_graham_pass_or_unknown_does_not_trigger(self, tmp_path, verdict):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [100.0])
        screened = pd.DataFrame({"ticker": ["VOD.L"], "passes_graham": [verdict]})
        assert signals.held_ticker_signals("ISA", screened).iloc[0]["signal"] == "Hold"

    def test_multiple_reasons_are_all_listed(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP"}})
        add_prices("VOD.L", [50.0])
        screened = pd.DataFrame({"ticker": ["VOD.L"], "passes_graham": [False]})
        reasons = signals.held_ticker_signals("ISA", screened).iloc[0]["reasons"]
        assert "down 50%" in reasons and "Graham" in reasons and "; " in reasons

    def test_sold_out_and_empty_portfolios_give_empty_frame_with_columns(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 100), ft_order("VOD", 10, 100, side="SELL")])
        for name in ("ISA", "nope"):
            df = signals.held_ticker_signals(name)
            assert df.empty and "signal" in df.columns

    def test_one_row_per_held_ticker(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 1, 1), ft_order("BP", 1, 1), ft_order("GSK", 1, 1)])
        assert len(signals.held_ticker_signals("ISA")) == 3


class TestDividendRateDrop:
    """Detecting a fall in the implied per-share dividend between monthly snapshots."""
    def _setup(self, tmp_path, yields, prices=None):
        """Seed a holding with two monthly snapshots at the given yields (and optional prices)."""
        _hold(tmp_path, [ft_order("VOD", 10, 1000)])
        import data.portfolio as portfolio
        for date, y in zip(("2026-10-01", "2026-11-01"), yields):
            portfolio.save_portfolio_ratios("ISA", [{"ticker": "VOD.L", "run_date": date, "dividend_yield": y,
                                                     "currency": "GBP"}])
        add_prices("VOD.L", prices or [100.0] * 60)

    def test_large_drop_flags_sell(self, tmp_path):
        self._setup(tmp_path, [0.05, 0.03])    # rate 5.0 -> 3.0 = -40%
        r = signals.held_ticker_signals("ISA").iloc[0]
        assert r["signal"] == "Sell" and "dividend rate down 40%" in r["reasons"]

    def test_small_drop_is_ignored(self, tmp_path):
        self._setup(tmp_path, [0.05, 0.045])
        assert signals.held_ticker_signals("ISA").iloc[0]["signal"] == "Hold"

    def test_rise_is_ignored(self, tmp_path):
        self._setup(tmp_path, [0.03, 0.06])
        assert signals.held_ticker_signals("ISA").iloc[0]["signal"] == "Hold"

    def test_needs_two_snapshots(self, tmp_path):
        _hold(tmp_path, [ft_order("VOD", 10, 1000)], {"VOD.L": {"currency": "GBP", "dividend_yield": 0.05}})
        add_prices("VOD.L", [100.0])
        assert signals._dividend_rate_drop_reason("ISA", "VOD.L") is None

    def test_price_move_alone_with_constant_yield_registers_in_rate(self, tmp_path):
        # same yield but the share price halved -> implied per-share rate halved
        prices = [100.0] * 30 + [50.0] * 30
        self._setup(tmp_path, [0.04, 0.04], prices=prices)
        assert signals._dividend_rate_drop_reason("ISA", "VOD.L") is not None

    def test_missing_yield_is_skipped_safely(self, tmp_path):
        self._setup(tmp_path, [0.05, None])
        assert signals._dividend_rate_drop_reason("ISA", "VOD.L") is None

    def test_zero_previous_rate_does_not_divide_by_zero(self, tmp_path):
        self._setup(tmp_path, [0.0, 0.03])
        assert signals._dividend_rate_drop_reason("ISA", "VOD.L") is None

    def test_unknown_portfolio_or_ticker(self, tmp_path):
        assert signals._dividend_rate_drop_reason("nope", "VOD.L") is None
        self._setup(tmp_path, [0.05, 0.03])
        assert signals._dividend_rate_drop_reason("ISA", "OTHER.L") is None


class TestPriceAsOf:
    """Looking up the last close on or before a date."""
    def test_uses_last_close_on_or_before_the_date(self):
        add_prices("X.L", [1.0, 2.0, 3.0, 4.0], end="2026-11-27")   # 24..27 Nov
        assert signals._price_as_of("X.L", "2026-11-25") == 2.0
        assert signals._price_as_of("X.L", "2026-11-27") == 4.0
        assert signals._price_as_of("X.L", "2030-01-01") == 4.0

    def test_before_any_history_or_no_history(self):
        add_prices("X.L", [1.0, 2.0], end="2026-11-27")
        assert signals._price_as_of("X.L", "2020-01-01") is None
        assert signals._price_as_of("NOPE.L", "2026-11-27") is None
