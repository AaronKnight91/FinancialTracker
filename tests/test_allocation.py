"""analysis/allocation.py: presets, classification, valuation, drift against a target and top-up splitting."""
import pytest

import analysis.allocation as alloc
from tests.helpers import add_prices, ft_order, seed_portfolio


class TestPresets:
    """The built-in target allocations are well formed and match their published definitions."""
    @pytest.mark.parametrize("name", sorted(alloc.PRESETS))
    def test_every_preset_sums_to_100_and_uses_known_buckets(self, name):
        target = alloc.PRESETS[name]["target"]
        assert set(target) == set(alloc.BUCKETS)
        assert sum(target.values()) == pytest.approx(100)
        assert alloc.PRESETS[name]["label"]

    def test_graham_is_50_50_with_a_25_75_band_and_merged_cash(self):
        g = alloc.PRESETS["graham"]
        assert g["target"]["stocks"] == 50 and g["target"]["bonds"] == 50
        assert g["stock_range"] == (25, 75) and g["merge_cash_into_bonds"] is True

    def test_lifestrategy_presets(self):
        for eq in (20, 40, 60, 80, 100):
            t = alloc.PRESETS[f"lifestrategy-{eq}"]["target"]
            assert t["stocks"] == eq and t["bonds"] == 100 - eq

    def test_permanent_portfolio_is_equal_quarters(self):
        assert set(alloc.PRESETS["permanent"]["target"].values()) == {25}


class TestParseTarget:
    """Parsing a custom --target-allocation string such as stocks=70,bonds=30."""
    def test_valid(self):
        t = alloc.parse_target("stocks=60, bonds=30,cash=5,gold=5")
        assert t == {"stocks": 60.0, "bonds": 30.0, "cash": 5.0, "gold": 5.0}

    def test_omitted_buckets_default_to_zero(self):
        assert alloc.parse_target("stocks=70,bonds=30")["gold"] == 0.0

    def test_case_and_trailing_comma(self):
        assert alloc.parse_target("STOCKS=50,bonds=50,")["stocks"] == 50

    @pytest.mark.parametrize("bad", ["stocks=60", "stocks=60,bonds=50", "foo=100", "stocks", "stocks=x",
                                     "stocks=110,bonds=-10"])
    def test_invalid(self, bad):
        with pytest.raises(ValueError):
            alloc.parse_target(bad)


class TestClassify:
    """Mapping a ticker to its stocks/bonds/cash/gold weights, including config overrides."""
    @pytest.mark.parametrize("ticker,expected", [
        ("VOD.L", {"stocks": 1.0}), ("SMT.L", {"stocks": 1.0}), ("VWRL.L", {"stocks": 1.0}),
        ("0P0000TKZO.L", {"stocks": 1.0}), ("IGLT.L", {"bonds": 1.0}), ("T53.L", {"bonds": 1.0}),
        ("PHAU.L", {"gold": 1.0}), ("GC=F", {"gold": 1.0}), ("EMHG.L", {"bonds": 1.0}),
        ("UNKNOWN.L", {}), ("^FTSE", {}),
    ])
    def test_defaults_and_config_overrides(self, ticker, expected):
        assert alloc.classify(ticker) == expected

    def test_string_and_mixed_overrides(self, monkeypatch):
        monkeypatch.setattr(alloc, "ALLOCATION_OVERRIDES", {"VOD.L": "cash", "VWRL.L": {"stocks": 0.6, "bonds": 0.4}})
        assert alloc.classify("VOD.L") == {"cash": 1.0}
        assert alloc.classify("VWRL.L") == {"stocks": 0.6, "bonds": 0.4}

    def test_override_dict_is_copied(self, monkeypatch):
        monkeypatch.setattr(alloc, "ALLOCATION_OVERRIDES", {"VOD.L": {"stocks": 0.5, "bonds": 0.5}})
        alloc.classify("VOD.L")["stocks"] = 99
        assert alloc.ALLOCATION_OVERRIDES["VOD.L"]["stocks"] == 0.5

    def test_direct_gilt_vs_gilt_etf(self):
        assert alloc._is_direct_gilt("T53.L") and alloc._is_direct_gilt("TG61.L")
        assert not alloc._is_direct_gilt("IGLT.L") and not alloc._is_direct_gilt("VOD.L")


@pytest.fixture
def portfolio_t(tmp_path):
    """£4,660: stocks 3,660 / bonds 500 (gilt at cost) / gold 500."""
    holdings = [("ULVR", 10, 380, "GBp", 4000), ("VWRL", 20, 1800, "GBp", 10000), ("CSPX", 2, 900, "USD", 600),
                ("PHAU", 10, 450, "GBp", 5000), ("EMHG", 50, 210, "GBP", 4.0), ("0P0000TKZO", 100, 280, "GBP", 3.0)]
    rows = [ft_order(t, q, a) for t, q, a, _, _ in holdings]
    rows += [ft_order("TG61", 5, 300), ft_order("ZZZ", 1, 10)]
    ratios = {f"{t}.L": {"currency": c} for t, _, _, c, _ in holdings}
    ratios["TG61.L"] = {"currency": "GBP"}
    seed_portfolio(tmp_path, "T", rows, ratios=ratios)
    for t, _, _, _, p in holdings:
        add_prices(f"{t}.L", [p])
    add_prices("GBPUSD=X", [1.25])
    return "T"


class TestCurrentAllocation:
    """Valuing holdings in pounds and summing them into allocation buckets."""
    def test_buckets_and_total(self, portfolio_t):
        r = alloc.current_allocation(portfolio_t)
        assert r["totals"]["stocks"] == pytest.approx(3660)
        assert r["totals"]["bonds"] == pytest.approx(500)
        assert r["totals"]["gold"] == pytest.approx(500)
        assert r["totals"]["cash"] == 0
        assert r["total"] == pytest.approx(4660)

    def test_holdings_table_records_valuation_basis(self, portfolio_t):
        h = alloc.current_allocation(portfolio_t)["holdings"].set_index("ticker")
        assert h.loc["TG61.L", "basis"] == "cost" and h.loc["VWRL.L", "basis"] == "market"
        assert h.loc["CSPX.L", "value"] == pytest.approx(960)       # $ converted at 1.25
        assert "ZZZ.L" not in h.index

    def test_notes_flag_gilts_and_unclassifiable_holdings_once(self, portfolio_t):
        notes = alloc.current_allocation(portfolio_t)["notes"]
        assert sum("TG61.L" in n for n in notes) == 1
        assert sum("ZZZ.L" in n for n in notes) == 1

    def test_unpriced_holding_falls_back_to_cost_and_says_so(self, tmp_path):
        seed_portfolio(tmp_path, "P", [ft_order("VOD", 10, 123)], ratios={"VOD.L": {"currency": "GBp"}})
        r = alloc.current_allocation("P")
        assert r["totals"]["stocks"] == pytest.approx(123)
        assert any("no stored price" in n and "paid" in n for n in r["notes"])

    def test_cash_balance_added_to_cash_bucket(self, portfolio_t):
        r = alloc.current_allocation(portfolio_t, cash_balance=1000)
        assert r["totals"]["cash"] == 1000 and r["total"] == pytest.approx(5660)

    def test_mixed_fund_splits_value(self, portfolio_t, monkeypatch):
        monkeypatch.setattr(alloc, "ALLOCATION_OVERRIDES", {"EMHG.L": "bonds", "VWRL.L": {"stocks": 0.5, "bonds": 0.5}})
        r = alloc.current_allocation(portfolio_t)
        assert r["totals"]["bonds"] == pytest.approx(500 + 1000)
        assert r["totals"]["stocks"] == pytest.approx(3660 - 1000)

    def test_sold_out_positions_are_ignored(self, tmp_path):
        seed_portfolio(tmp_path, "P", [ft_order("VOD", 10, 100), ft_order("VOD", 10, 100, side="SELL")])
        assert alloc.current_allocation("P")["total"] == 0

    def test_unknown_portfolio(self):
        r = alloc.current_allocation("nope")
        assert r["total"] == 0 and r["holdings"].empty and all(v == 0 for v in r["totals"].values())

    def test_totals_equal_sum_of_holding_values(self, portfolio_t):
        r = alloc.current_allocation(portfolio_t)
        assert r["holdings"]["value"].sum() == pytest.approx(r["total"])


class TestCompare:
    """Comparing the current split with a target: drift, adjustments, merged cash."""
    TOTALS = {"stocks": 3660.0, "bonds": 500.0, "cash": 0.0, "gold": 500.0}

    def test_merged_cash_graham_case(self):
        c = alloc.compare(self.TOTALS, alloc.PRESETS["graham"]["target"], merge_cash_into_bonds=True)
        adj = dict(zip(c["bucket"], c["adjust_gbp"]))
        assert set(adj) == {"stocks", "bonds+cash", "gold"}
        assert adj["stocks"] == pytest.approx(-1330) and adj["bonds+cash"] == pytest.approx(1830)
        assert adj["gold"] == pytest.approx(-500)
        assert sum(adj.values()) == pytest.approx(0, abs=0.02)

    def test_cash_is_merged_into_bonds_on_both_sides(self):
        totals = {"stocks": 500.0, "bonds": 200.0, "cash": 300.0, "gold": 0.0}
        c = alloc.compare(totals, alloc.PRESETS["graham"]["target"], merge_cash_into_bonds=True)
        assert c.set_index("bucket").loc["bonds+cash", "current_gbp"] == 500
        assert c.set_index("bucket").loc["bonds+cash", "drift_pct"] == 0

    def test_unmerged_keeps_four_buckets(self):
        c = alloc.compare(self.TOTALS, alloc.PRESETS["permanent"]["target"])
        assert c["bucket"].tolist() == ["stocks", "bonds", "cash", "gold"]
        assert c["target_pct"].tolist() == [25, 25, 25, 25]
        assert c["adjust_gbp"].tolist() == pytest.approx([-2495, 665, 1165, 665], abs=0.01)

    def test_percentages_and_drift(self):
        c = alloc.compare(self.TOTALS, alloc.PRESETS["60-40"]["target"]).set_index("bucket")
        assert c.loc["stocks", "current_pct"] == pytest.approx(78.5, abs=0.05)
        assert c.loc["stocks", "drift_pct"] == pytest.approx(78.5 - 60, abs=0.05)
        assert c["current_pct"].sum() == pytest.approx(100, abs=0.2)

    def test_perfectly_on_target_needs_no_adjustment(self):
        totals = {"stocks": 500.0, "bonds": 500.0, "cash": 0.0, "gold": 0.0}
        c = alloc.compare(totals, alloc.PRESETS["graham"]["target"])
        assert (c["adjust_gbp"] == 0).all() and (c["drift_pct"] == 0).all()

    def test_empty_portfolio_does_not_divide_by_zero(self):
        c = alloc.compare({b: 0.0 for b in alloc.BUCKETS}, alloc.PRESETS["graham"]["target"])
        assert (c["current_pct"] == 0).all() and (c["adjust_gbp"] == 0).all()

    def test_does_not_mutate_inputs(self):
        totals, target = dict(self.TOTALS), dict(alloc.PRESETS["graham"]["target"])
        alloc.compare(totals, target, merge_cash_into_bonds=True)
        assert totals == self.TOTALS and target == alloc.PRESETS["graham"]["target"]


class TestSplitTopup:
    """Splitting a monthly top-up between buckets without ever selling."""
    TOTALS = {"stocks": 3660.0, "bonds": 500.0, "cash": 0.0, "gold": 500.0}
    GRAHAM = alloc.PRESETS["graham"]["target"]

    def test_all_money_to_the_underweight_bucket(self):
        s = alloc.split_topup(self.TOTALS, self.GRAHAM, 300, merge_cash_into_bonds=True)
        assert s == {"bonds+cash": 300.0}

    def test_splits_across_several_shortfalls_proportionally(self):
        totals = {"stocks": 100.0, "bonds": 100.0, "cash": 0.0, "gold": 0.0}
        s = alloc.split_topup(totals, alloc.PRESETS["permanent"]["target"], 100)
        assert s == {"cash": 50.0, "gold": 50.0}   # only cash and gold are under their 25% share

    def test_surplus_beyond_shortfall_goes_by_target_weights(self):
        s = alloc.split_topup(self.TOTALS, alloc.PRESETS["permanent"]["target"], 20000)
        assert sum(s.values()) == pytest.approx(20000, abs=0.05)
        assert all(v >= 0 for v in s.values())

    def test_amount_is_conserved(self):
        for amount in (1, 50, 300, 5000):
            s = alloc.split_topup(self.TOTALS, self.GRAHAM, amount, merge_cash_into_bonds=True)
            assert sum(s.values()) == pytest.approx(amount, abs=0.02)

    def test_small_topup_goes_entirely_to_the_most_underweight_bucket(self):
        totals = {"stocks": 500.0, "bonds": 500.0, "cash": 0.0, "gold": 0.0}
        # 60/40 on 1,100 wants stocks 660 / bonds 440: only stocks is short, by 160
        assert alloc.split_topup(totals, alloc.PRESETS["60-40"]["target"], 100) == {"stocks": 100.0}

    def test_large_topup_fills_every_shortfall_exactly(self):
        totals = {"stocks": 500.0, "bonds": 500.0, "cash": 0.0, "gold": 0.0}
        s = alloc.split_topup(totals, alloc.PRESETS["60-40"]["target"], 2000)   # -> 3,000: 1,800 / 1,200
        assert s == {"stocks": 1300.0, "bonds": 700.0}

    def test_never_suggests_selling(self):
        s = alloc.split_topup(self.TOTALS, self.GRAHAM, 10, merge_cash_into_bonds=True)
        assert all(v > 0 for v in s.values())


class TestEmergencyFund:
    """The 3-6 months of essential spending emergency-fund range."""
    def test_three_to_six_months(self):
        assert alloc.emergency_fund_range(1800) == (5400, 10800)


def test_price_with_an_assumption_note_is_kept_and_noted(tmp_path):
    # no currency stored for a .L ticker -> assumed pence, and the note must reach the report
    seed_portfolio(tmp_path, "P", [ft_order("VOD", 10, 100)])
    add_prices("VOD.L", [5000])
    r = alloc.current_allocation("P")
    assert r["totals"]["stocks"] == pytest.approx(500)
    assert any("assumed pence" in n for n in r["notes"])

