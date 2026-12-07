"""analysis/graham.py: the Benjamin Graham defensive-investor screen and the ranking of its passers."""
import numpy as np
import pandas as pd
import pytest

import analysis.graham as graham
import data.storage as storage
from tests.helpers import FakeTicker


def fund(**kw):
    """Fundamentals for a company that passes the size, P/E and P/B tests; override fields with keyword arguments."""
    base = {"market_cap": 2e8, "trailing_pe": 10.0, "price_to_book": 1.0}
    base.update(kw)
    return base


def raw(**kw):
    """Statement data for a model company that passes every Graham test; override fields with keyword arguments."""
    base = {
        "current_ratio": 2.5, "working_capital": 100.0, "long_term_debt": 50.0,
        "net_income_by_year": {"2021": 10.0, "2022": 12.0, "2023": 15.0},
        "eps_by_year": {"2021": 1.0, "2022": 1.2, "2023": 1.5},
        "dividend_years": [2019, 2020, 2021, 2022, 2023],
    }
    base.update(kw)
    return base


class TestEvaluateGraham:
    """Each Graham criterion: pass, fail and not-evaluable, including the exact boundaries."""
    def test_perfect_company_passes_everything(self):
        r = graham.evaluate_graham(fund(), raw())
        assert all(v is True for v in r["criteria"].values())
        assert r["passes_graham"] is True
        assert (r["criteria_passed"], r["criteria_evaluated"]) == (8, 8)

    def test_size_threshold_and_override(self):
        assert graham.evaluate_graham(fund(market_cap=5e7), raw())["criteria"]["adequate_size"] is False
        assert graham.evaluate_graham(fund(market_cap=5e7), raw(), min_market_cap=1e7)["criteria"]["adequate_size"] is True
        assert graham.evaluate_graham(fund(market_cap=1e8), raw())["criteria"]["adequate_size"] is True  # boundary

    def test_missing_market_cap_is_none_not_fail(self):
        for missing in (np.nan, None):
            assert graham.evaluate_graham(fund(market_cap=missing), raw())["criteria"]["adequate_size"] is None

    def test_financial_condition(self):
        c = lambda **k: graham.evaluate_graham(fund(), raw(**k))["criteria"]["strong_financial_condition"]
        assert c(current_ratio=2.0) is True            # boundary
        assert c(current_ratio=1.9) is False
        assert c(long_term_debt=150.0) is False         # debt exceeds working capital
        assert c(long_term_debt=None) is True           # ratio alone decides when debt unknown
        assert c(current_ratio=None) is None

    def test_earnings_stability(self):
        c = lambda ni: graham.evaluate_graham(fund(), raw(net_income_by_year=ni))["criteria"]["earnings_stability"]
        assert c({"2022": 5, "2023": 6}) is True
        assert c({"2022": 5, "2023": -1}) is False
        assert c({"2022": 0, "2023": 6}) is False       # zero is not positive
        assert c({}) is None

    def test_dividend_record(self):
        c = lambda yrs: graham.evaluate_graham(fund(), raw(dividend_years=yrs))["criteria"]["dividend_record"]
        assert c([2020, 2021, 2022]) is True
        assert c([2019, 2021]) is False                  # gap
        assert c([2023]) is True                         # single year, no gap
        assert c([]) is False                            # no dividends at all fails outright

    def test_earnings_growth_uses_eps_and_threshold(self):
        c = lambda eps, ni=None: graham.evaluate_graham(
            fund(), raw(eps_by_year=eps, **({"net_income_by_year": ni} if ni is not None else {}))
        )["criteria"]["earnings_growth"]
        assert c({"2020": 1.0, "2023": 1.34}) is True
        assert c({"2020": 1.0, "2023": 1.20}) is False
        assert c({"2020": 0.0, "2023": 1.0}) is None     # can't compute growth from zero

    def test_earnings_growth_falls_back_to_net_income(self):
        r = graham.evaluate_graham(fund(), raw(eps_by_year={"2023": 1.0},
                                               net_income_by_year={"2020": 10.0, "2023": 20.0}))
        assert r["criteria"]["earnings_growth"] is True

    def test_earnings_growth_none_with_a_single_data_point(self):
        r = graham.evaluate_graham(fund(), raw(eps_by_year={}, net_income_by_year={"2023": 5.0}))
        assert r["criteria"]["earnings_growth"] is None

    def test_pe_pb_and_graham_number(self):
        c = lambda **k: graham.evaluate_graham(fund(**k), raw())["criteria"]
        assert c(trailing_pe=15.0)["moderate_pe"] is True
        assert c(trailing_pe=15.1)["moderate_pe"] is False
        assert c(trailing_pe=-5.0)["moderate_pe"] is False      # loss-making
        assert c(trailing_pe=np.nan)["moderate_pe"] is None
        assert c(price_to_book=1.5)["moderate_pb"] is True
        assert c(price_to_book=1.6)["moderate_pb"] is False
        assert c(trailing_pe=15.0, price_to_book=1.5)["graham_number"] is True   # 22.5 boundary
        assert c(trailing_pe=15.0, price_to_book=1.6)["graham_number"] is False  # 24 > 22.5
        assert c(trailing_pe=14.0, price_to_book=1.6)["graham_number"] is True   # 22.4 <= 22.5
        assert c(trailing_pe=-1.0)["graham_number"] is None
        assert c(price_to_book=np.nan)["graham_number"] is None

    def test_too_little_data_gives_no_verdict(self):
        r = graham.evaluate_graham(fund(market_cap=np.nan, trailing_pe=np.nan, price_to_book=np.nan),
                                   {"net_income_by_year": {}, "dividend_years": []})
        assert r["criteria_evaluated"] < graham.MIN_CRITERIA_FOR_VERDICT
        assert r["passes_graham"] is None

    def test_exactly_minimum_criteria_renders_a_verdict(self):
        r = graham.evaluate_graham(fund(), {"dividend_years": [2022, 2023], "net_income_by_year": {"2023": 1.0}})
        # size, stability, dividend, pe, pb, graham_number evaluated; others None
        assert r["criteria_evaluated"] >= graham.MIN_CRITERIA_FOR_VERDICT
        assert r["passes_graham"] is True

    def test_single_failure_fails_overall(self):
        r = graham.evaluate_graham(fund(trailing_pe=40.0), raw())
        assert r["passes_graham"] is False and r["criteria_passed"] < r["criteria_evaluated"]

    def test_none_criteria_never_count_as_passes(self):
        r = graham.evaluate_graham(fund(), raw(current_ratio=None, net_income_by_year={}, eps_by_year={}))
        assert r["criteria"]["strong_financial_condition"] is None
        assert r["criteria_evaluated"] == 5 and r["criteria_passed"] == 5


def _statement(rows: dict, years):
    """A yfinance-style statement frame: rows are line items, columns are year-end dates."""
    cols = [pd.Timestamp(f"{y}-12-31") for y in years]
    return pd.DataFrame(rows, index=cols).T


class TestFetchGrahamRaw:
    """Extracting balance-sheet, income-statement and dividend data from yfinance statements."""
    def _patch(self, monkeypatch, ticker, div_records=None):
        """Fake yfinance.Ticker (and dividend history) for one test."""
        monkeypatch.setattr(graham.yf, "Ticker", lambda sym: ticker)
        monkeypatch.setattr(graham.dividends, "get_dividend_history", lambda sym: div_records or [])

    def test_extracts_numbers_from_statements(self, monkeypatch):
        bs = _statement({"Current Assets": [300.0, 250.0], "Current Liabilities": [100.0, 90.0],
                         "Long Term Debt": [40.0, 45.0]}, [2023, 2022])
        fin = _statement({"Net Income": [15.0, 12.0], "Basic EPS": [1.5, 1.2]}, [2023, 2022])
        self._patch(monkeypatch, FakeTicker(balance_sheet=bs, financials=fin),
                    [{"date": "2021-03-01"}, {"date": "2021-09-01"}, {"date": "2022-03-01"}])
        r = graham.fetch_graham_raw("X.L")
        assert r["current_ratio"] == pytest.approx(3.0)
        assert r["working_capital"] == pytest.approx(200.0)
        assert r["long_term_debt"] == pytest.approx(40.0)
        assert r["net_income_by_year"] == {"2023": 15.0, "2022": 12.0}
        assert r["eps_by_year"] == {"2023": 1.5, "2022": 1.2}
        assert r["dividend_years"] == [2021, 2022]

    def test_alternative_row_names(self, monkeypatch):
        bs = _statement({"Total Current Assets": [200.0], "Total Current Liabilities": [100.0],
                         "Long Term Debt And Capital Lease Obligation": [10.0]}, [2023])
        fin = _statement({"Net Income Common Stockholders": [5.0], "Diluted EPS": [0.5]}, [2023])
        self._patch(monkeypatch, FakeTicker(balance_sheet=bs, financials=fin))
        r = graham.fetch_graham_raw("X.L")
        assert r["current_ratio"] == 2.0 and r["long_term_debt"] == 10.0
        assert r["net_income_by_year"] == {"2023": 5.0} and r["eps_by_year"] == {"2023": 0.5}

    def test_missing_statements_give_empty_defaults(self, monkeypatch):
        self._patch(monkeypatch, FakeTicker(balance_sheet=pd.DataFrame(), financials=None))
        r = graham.fetch_graham_raw("X.L")
        assert r == {"current_ratio": None, "long_term_debt": None, "working_capital": None,
                     "net_income_by_year": {}, "eps_by_year": {}, "dividend_years": []}

    def test_zero_current_liabilities_does_not_divide_by_zero(self, monkeypatch):
        bs = _statement({"Current Assets": [100.0], "Current Liabilities": [0.0]}, [2023])
        self._patch(monkeypatch, FakeTicker(balance_sheet=bs, financials=None))
        r = graham.fetch_graham_raw("X.L")
        assert r["current_ratio"] is None and r["working_capital"] == 100.0

    def test_each_source_failing_is_isolated(self, monkeypatch, capsys):
        fin = _statement({"Net Income": [5.0]}, [2023])
        self._patch(monkeypatch, FakeTicker(balance_sheet=RuntimeError("boom"), financials=fin))
        monkeypatch.setattr(graham.dividends, "get_dividend_history",
                            lambda s: (_ for _ in ()).throw(RuntimeError("div boom")))
        r = graham.fetch_graham_raw("X.L")
        assert r["net_income_by_year"] == {"2023": 5.0}
        assert r["current_ratio"] is None and r["dividend_years"] == []
        out = capsys.readouterr().out
        assert "balance sheet data unavailable" in out and "dividend history unavailable" in out


class TestGrahamScreen:
    """Adding the Graham columns to a frame: which rows are evaluated, caching and persistence."""
    def _df(self):
        """A small frame of one company and one fund."""
        return pd.DataFrame([
            {"ticker": "A.L", "asset_class": "company", "market_cap": 2e8, "trailing_pe": 10.0,
             "price_to_book": 1.0, "dividend_yield": 0.04, "run_date": "2026-11-27"},
            {"ticker": "E.L", "asset_class": "etf", "market_cap": 1e9, "trailing_pe": 10.0,
             "price_to_book": 1.0, "dividend_yield": 0.02, "run_date": "2026-11-27"},
        ])

    def test_only_companies_are_evaluated(self, monkeypatch):
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: raw())
        out = graham.graham_screen(self._df(), persist=False)
        a, e = out.iloc[0], out.iloc[1]
        assert a["graham_score"] == "8/8" and a["passes_graham"] is True
        assert pd.isna(e["graham_score"]) and pd.isna(e["passes_graham"])
        for label in graham.CRITERIA_LABELS.values():
            assert label in out.columns and pd.isna(e[label])

    def test_does_not_mutate_input(self, monkeypatch):
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: raw())
        df = self._df()
        graham.graham_screen(df, persist=False)
        assert "graham_score" not in df.columns

    def test_raw_data_is_cached_between_runs(self, monkeypatch):
        calls = []
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: calls.append(t) or raw())
        graham.graham_screen(self._df(), persist=False)
        graham.graham_screen(self._df(), persist=False)
        assert calls == ["A.L"]

    def test_use_cache_false_refetches(self, monkeypatch):
        calls = []
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: calls.append(t) or raw())
        graham.graham_screen(self._df(), use_cache=False, persist=False)
        graham.graham_screen(self._df(), use_cache=False, persist=False)
        assert calls == ["A.L", "A.L"]

    def test_results_are_persisted_on_the_snapshot_row(self, monkeypatch):
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: raw())
        storage.init_db()
        storage.save_snapshot({"ticker": "A.L", "run_date": "2026-11-27", "name": "A", "asset_class": "company"})
        graham.graham_screen(self._df())
        snap = storage.latest_snapshot().set_index("ticker").loc["A.L"]
        assert snap["graham_score"] == "8/8" and snap["passes_graham"] == 1

    def test_min_market_cap_is_respected(self, monkeypatch):
        monkeypatch.setattr(graham, "fetch_graham_raw", lambda t: raw())
        out = graham.graham_screen(self._df(), min_market_cap=5e9, persist=False)
        assert out.iloc[0]["passes_graham"] is False


class TestRankDesirable:
    """Ranking the companies that pass by evaluable criteria, Graham Number and yield."""
    def _df(self):
        """A small frame of passing and failing companies in a deliberately mixed order."""
        return pd.DataFrame([
            {"ticker": "A", "passes_graham": True, "graham_score": "8/8", "trailing_pe": 10, "price_to_book": 1.0, "dividend_yield": 0.03},
            {"ticker": "B", "passes_graham": True, "graham_score": "8/8", "trailing_pe": 5, "price_to_book": 1.0, "dividend_yield": 0.03},
            {"ticker": "C", "passes_graham": True, "graham_score": "6/6", "trailing_pe": 1, "price_to_book": 1.0, "dividend_yield": 0.09},
            {"ticker": "D", "passes_graham": False, "graham_score": "8/8", "trailing_pe": 1, "price_to_book": 1.0, "dividend_yield": 0.09},
            {"ticker": "E", "passes_graham": None, "graham_score": None, "trailing_pe": 1, "price_to_book": 1.0, "dividend_yield": 0.09},
        ])

    def test_rank_order_and_exclusions(self):
        out = graham.rank_desirable(self._df())
        assert out["ticker"].tolist() == ["B", "A", "C"]   # more criteria first, then lower Graham number

    def test_dividend_yield_breaks_ties(self):
        df = self._df()
        df.loc[df["ticker"] == "A", ["trailing_pe", "dividend_yield"]] = [5, 0.06]
        assert graham.rank_desirable(df)["ticker"].tolist()[:2] == ["A", "B"]

    def test_top_n(self):
        assert graham.rank_desirable(self._df(), top_n=2)["ticker"].tolist() == ["B", "A"]

    def test_helper_columns_removed(self):
        assert not [c for c in graham.rank_desirable(self._df()).columns if c.startswith("_")]

    def test_no_passers_returns_empty(self):
        df = self._df()
        df["passes_graham"] = False
        assert graham.rank_desirable(df).empty

    def test_requires_screened_input(self):
        with pytest.raises(ValueError):
            graham.rank_desirable(pd.DataFrame({"ticker": ["A"]}))


def test_income_statement_failure_is_isolated(monkeypatch, capsys):
    bs = _statement({"Current Assets": [200.0], "Current Liabilities": [100.0]}, [2023])
    monkeypatch.setattr(graham.yf, "Ticker", lambda s: FakeTicker(balance_sheet=bs, financials=RuntimeError("boom")))
    monkeypatch.setattr(graham.dividends, "get_dividend_history", lambda s: [])
    r = graham.fetch_graham_raw("X.L")
    assert r["current_ratio"] == 2.0 and r["net_income_by_year"] == {}
    assert "income statement data unavailable" in capsys.readouterr().out
