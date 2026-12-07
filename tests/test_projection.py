"""analysis/projection.py: ISA growth and dividend projections, inflation adjustment and charts."""
import pandas as pd
import pytest

import analysis.projection as projection


class TestParseRates:
    """Parsing the comma-separated growth rates."""
    def test_parses(self):
        assert projection.parse_rates("3, 5,7") == [3.0, 5.0, 7.0]

    @pytest.mark.parametrize("bad", ["", " , "])
    def test_empty_raises(self, bad):
        with pytest.raises(ValueError):
            projection.parse_rates(bad)

    def test_non_numeric_raises(self):
        with pytest.raises(ValueError):
            projection.parse_rates("3,x")


class TestProjectValue:
    """Compounding a portfolio value with monthly top-ups."""
    def test_zero_rate_is_value_plus_topups(self):
        s = projection.project_value(1000, 100, 2, 0)
        assert s.iloc[0] == 1000
        assert s.iloc[-1] == pytest.approx(1000 + 100 * 24)
        assert len(s) == 25

    def test_annual_rate_is_effective_not_nominal(self):
        assert projection.project_value(1000, 0, 1, 12).iloc[-1] == pytest.approx(1120)

    def test_topup_added_after_growth(self):
        s = projection.project_value(1000, 100, 1, 12)
        monthly = 1.12 ** (1 / 12) - 1
        assert s.iloc[1] == pytest.approx(1000 * (1 + monthly) + 100)

    def test_negative_rate_shrinks(self):
        assert projection.project_value(1000, 0, 5, -5).iloc[-1] < 1000

    def test_zero_years_returns_just_today(self):
        s = projection.project_value(500, 50, 0, 5)
        assert s.tolist() == [500]

    def test_monotonic_in_rate(self):
        lo = projection.project_value(1000, 50, 10, 3).iloc[-1]
        hi = projection.project_value(1000, 50, 10, 7).iloc[-1]
        assert hi > lo


class TestProjectDividends:
    """Projecting annual dividend income as the portfolio grows."""
    def test_year_zero_is_current_income(self):
        assert projection.project_dividends(400, 10_000, 100, 5, 3).iloc[0] == 400

    def test_no_topups_grows_at_dividend_growth(self):
        s = projection.project_dividends(400, 10_000, 0, 3, 5)
        assert s.iloc[2] == pytest.approx(400 * 1.05 ** 2)

    def test_topups_earn_the_starting_yield(self):
        s = projection.project_dividends(400, 10_000, 100, 2, 0)  # 4% yield
        assert s.iloc[1] == pytest.approx(400 + 1200 * 0.04)
        assert s.iloc[2] == pytest.approx(400 + 2400 * 0.04)

    def test_zero_starting_value_does_not_divide_by_zero(self):
        s = projection.project_dividends(0, 0, 100, 3, 5)
        assert (s == 0).all()

    def test_index_is_years(self):
        assert projection.project_dividends(1, 1, 0, 4, 0).index.tolist() == [0, 1, 2, 3, 4]


class TestBuildProjection:
    """Assembling the scenario table (labels, shapes, the top-ups-only floor)."""
    def setup_method(self):
        """Build a standard projection used by each test."""
        self.proj = projection.build_projection(10_000, 400, 100, 10, [3, 5, 7], [3, 5])

    def test_column_names(self):
        assert list(self.proj["value"].columns) == ["3% growth", "5% growth", "7% growth", "Top-ups only (0%)"]
        assert list(self.proj["dividends"].columns) == ["3% dividend growth", "5% dividend growth"]

    def test_shapes_and_index_names(self):
        assert len(self.proj["value"]) == 121 and len(self.proj["dividends"]) == 11
        assert self.proj["value"].index.name == "month" and self.proj["dividends"].index.name == "year"

    def test_topups_only_is_the_floor(self):
        v = self.proj["value"]
        assert (v["3% growth"].iloc[1:] > v["Top-ups only (0%)"].iloc[1:]).all()

    def test_fractional_rate_label(self):
        p = projection.build_projection(1, 1, 0, 1, [2.5], [1.5])
        assert "2.5% growth" in p["value"].columns


class TestDeflate:
    """Converting a projection into today's money."""
    def test_value_deflated_by_elapsed_years(self):
        proj = projection.build_projection(10_000, 400, 100, 5, [5], [5])
        real = projection.deflate(proj, 3)
        assert real["value"]["5% growth"].iloc[12] == pytest.approx(proj["value"]["5% growth"].iloc[12] / 1.03)
        assert real["value"]["5% growth"].iloc[0] == proj["value"]["5% growth"].iloc[0]

    def test_dividends_deflated_per_year(self):
        proj = projection.build_projection(10_000, 400, 0, 5, [5], [5])
        real = projection.deflate(proj, 3)
        assert real["dividends"]["5% dividend growth"].iloc[2] == pytest.approx(
            proj["dividends"]["5% dividend growth"].iloc[2] / 1.03 ** 2)

    def test_zero_inflation_is_identity(self):
        proj = projection.build_projection(10_000, 400, 50, 3, [5], [5])
        real = projection.deflate(proj, 0)
        pd.testing.assert_frame_equal(real["value"], proj["value"])

    def test_does_not_mutate_original(self):
        proj = projection.build_projection(10_000, 400, 50, 3, [5], [5])
        before = proj["value"].copy()
        projection.deflate(proj, 5)
        pd.testing.assert_frame_equal(proj["value"], before)


class TestTargetFactor:
    """How dividend-target lines move with inflation on nominal and real charts."""
    def test_nominal_chart_todays_money_target_rises_with_inflation(self):
        assert projection._target_factor(10, 3, real=False, targets_nominal=False) == pytest.approx(1.03 ** 10)

    def test_nominal_chart_nominal_target_is_flat(self):
        assert projection._target_factor(10, 3, real=False, targets_nominal=True) == pytest.approx(1.0)

    def test_real_chart_todays_money_target_is_flat(self):
        assert projection._target_factor(10, 3, real=True, targets_nominal=False) == pytest.approx(1.0)

    def test_real_chart_nominal_target_falls(self):
        assert projection._target_factor(10, 3, real=True, targets_nominal=True) == pytest.approx(1.03 ** -10)


class TestPlot:
    """The chart is written as a real PNG in each combination of options."""
    def _png_ok(self, path):
        """Assert the file exists, is non-trivial in size and starts with the PNG signature."""
        data = path.read_bytes()
        assert data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) > 5_000

    def test_writes_png_with_targets(self, tmp_path):
        proj = projection.build_projection(20_000, 800, 200, 20, [3, 5, 7], [3, 5, 7])
        path = tmp_path / "p.png"
        projection.plot_projection(proj, "ISA", path, 200, inflation_pct=2.5, targets=[500, 1000],
                                   yield_pct=4)
        self._png_ok(path)

    def test_real_chart_and_nominal_targets(self, tmp_path):
        proj = projection.build_projection(20_000, 800, 200, 10, [5], [5])
        path = tmp_path / "r.png"
        projection.plot_projection(projection.deflate(proj, 2.5), "ISA", path, 200, inflation_pct=2.5,
                                   real=True, targets=[500], yield_pct=4, targets_nominal=True)
        self._png_ok(path)

    def test_no_targets(self, tmp_path):
        proj = projection.build_projection(1_000, 40, 50, 5, [5], [5])
        path = tmp_path / "n.png"
        projection.plot_projection(proj, "ISA", path, 50)
        self._png_ok(path)

    def test_targets_without_yield_still_plot_dividend_lines(self, tmp_path):
        proj = projection.build_projection(1_000, 40, 50, 5, [5], [5])
        path = tmp_path / "t.png"
        projection.plot_projection(proj, "ISA", path, 50, targets=[100], yield_pct=None)
        self._png_ok(path)
