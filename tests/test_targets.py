"""analysis/targets.py: dividend-income targets, capital needed and top-up solving."""
import pandas as pd
import pytest

import analysis.targets as targets
from analysis.projection import project_value


class TestParseTargets:
    """Parsing the comma-separated dividend targets."""
    def test_parses_list(self):
        assert targets.parse_targets("500, 1000,1500") == [500.0, 1000.0, 1500.0]

    @pytest.mark.parametrize("bad", ["", " , ", "0", "-5", "100,-1", "abc"])
    def test_rejects_bad_input(self, bad):
        with pytest.raises(ValueError):
            targets.parse_targets(bad)


class TestRequiredCapital:
    """The capital needed to pay a monthly target at a given yield."""
    def test_known_value(self):
        assert targets.required_capital(500, 4) == pytest.approx(150_000)

    def test_scales_inversely_with_yield(self):
        assert targets.required_capital(1000, 2) == pytest.approx(2 * targets.required_capital(1000, 4))

    @pytest.mark.parametrize("y", [0, -1])
    def test_non_positive_yield_raises(self, y):
        with pytest.raises(ValueError):
            targets.required_capital(500, y)


class TestInflationFactor:
    """How much a today's-money target grows by a given year."""
    def test_nominal_targets_unchanged(self):
        assert targets.inflation_factor(10, 3, True) == 1.0

    def test_todays_money_compounds(self):
        assert targets.inflation_factor(10, 3, False) == pytest.approx(1.03 ** 10)

    def test_zero_years_is_one(self):
        assert targets.inflation_factor(0, 5, False) == 1.0


class TestTopupNeeded:
    """The monthly top-up that reaches a target (checked by simulating it forward)."""
    @pytest.mark.parametrize("rate", [0, 3, 5, 7])
    def test_solution_actually_reaches_the_target(self, rate):
        current, required, years = 10_000, 200_000, 20
        t = targets.topup_needed(current, required, years, rate)
        assert project_value(current, t, years, rate).iloc[-1] == pytest.approx(required, rel=1e-9)

    def test_zero_rate_is_linear(self):
        assert targets.topup_needed(0, 24_000, 10, 0) == pytest.approx(200)

    def test_negative_when_the_pot_alone_gets_there(self):
        assert targets.topup_needed(1_000_000, 100_000, 10, 5) < 0

    def test_higher_growth_needs_less(self):
        assert targets.topup_needed(0, 100_000, 15, 7) < targets.topup_needed(0, 100_000, 15, 3)


class TestAssessCapital:
    """The table saying whether each target is on track at each growth rate."""
    def _assess(self, **kw):
        """Run assess_capital with sensible defaults; keyword arguments override them."""
        args = dict(current_value=20_000, monthly_topup=200, targets=[500, 1000], yield_pct=4,
                    years=20, growth_rates=[3, 7], inflation_pct=2.5, targets_nominal=False)
        args.update(kw)
        return targets.assess_capital(**args)

    def test_one_row_per_target_and_rate(self):
        df = self._assess()
        assert len(df) == 4
        assert set(df["target_monthly"]) == {500, 1000}
        assert set(df["growth_pct"]) == {3, 7}

    def test_projected_value_matches_projection_module(self):
        df = self._assess()
        for _, r in df.iterrows():
            expected = project_value(20_000, 200, 20, r["growth_pct"]).iloc[-1]
            assert r["projected_value"] == pytest.approx(expected)

    def test_capital_figures(self):
        row = self._assess().iloc[0]
        assert row["capital_needed_today"] == pytest.approx(150_000)
        assert row["capital_needed_at_horizon"] == pytest.approx(150_000 * 1.025 ** 20)

    def test_nominal_targets_dont_inflate(self):
        row = self._assess(targets_nominal=True).iloc[0]
        assert row["capital_needed_at_horizon"] == pytest.approx(row["capital_needed_today"])

    def test_on_track_flag_agrees_with_numbers(self):
        for _, r in self._assess().iterrows():
            assert r["on_track"] == (r["projected_value"] >= r["capital_needed_at_horizon"])

    def test_extra_topup_is_shortfall_over_current_plan(self):
        for _, r in self._assess().iterrows():
            assert r["extra_topup"] == pytest.approx(max(r["topup_needed"] - 200, 0))

    def test_topup_needed_closes_the_gap(self):
        r = self._assess(targets=[1000], growth_rates=[5]).iloc[0]
        assert not r["on_track"]
        reached = project_value(20_000, r["topup_needed"], 20, 5).iloc[-1]
        assert reached == pytest.approx(r["capital_needed_at_horizon"], rel=1e-9)

    def test_already_on_track_needs_no_extra(self):
        r = self._assess(current_value=1_000_000, targets=[500], growth_rates=[5]).iloc[0]
        assert r["on_track"] and r["extra_topup"] == 0 and r["topup_needed"] == 0


class TestYearTargetReached:
    """The first year projected dividends meet each target."""
    def _dividends(self):
        """A small dividends-by-year table for two scenarios."""
        return pd.DataFrame({"3% dividend growth": [1000, 3000, 7000, 13000],
                             "5% dividend growth": [1000, 4000, 9000, 15000]}, index=range(4))

    def test_first_year_meeting_nominal_target(self):
        out = targets.year_target_reached(self._dividends(), [500], 0, True)  # 6000/yr
        assert out.loc[0, "3% dividend growth"] == 2
        assert out.loc[0, "5% dividend growth"] == 2

    def test_none_when_never_reached(self):
        out = targets.year_target_reached(self._dividends(), [2000], 0, True)  # 24000/yr
        assert out.loc[0, "3% dividend growth"] is None

    def test_inflation_pushes_the_year_later(self):
        flat = targets.year_target_reached(self._dividends(), [500], 0, False)
        inflated = targets.year_target_reached(self._dividends(), [500], 20, False)
        assert (inflated.loc[0, "3% dividend growth"] or 99) >= flat.loc[0, "3% dividend growth"]

    def test_year_zero_can_satisfy_target(self):
        out = targets.year_target_reached(self._dividends(), [50], 0, True)  # 600/yr
        assert out.loc[0, "3% dividend growth"] == 0

    def test_one_row_per_target(self):
        assert len(targets.year_target_reached(self._dividends(), [100, 200, 300], 0, True)) == 3
