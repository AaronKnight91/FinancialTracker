"""data/macro.py: Bank Rate, gilt yields and CPI/CPIH inflation, with every network call faked."""
import pandas as pd
import pytest
import requests

import data.macro as macro
import data.storage as storage
from tests.helpers import FakeResponse

BOE_CSV = "DATE,IUDBEDR\n01 Jan 2024,5.25\n02 Jan 2024,5.25\n03 Jan 2024,5.25\n04 Jan 2024,5.00\n05 Jan 2024,5.00\n"
ONS_JSON = {"months": [
    {"date": "2024 JAN", "value": "4.0"}, {"date": "2024 FEB", "value": "3.4"},
    {"date": "2024 MAR", "value": ""}, {"date": "garbage", "value": "9.9"}, {"date": "2023 DEC", "value": "4.0"},
]}


def _serve(monkeypatch, response=None, exc=None, calls=None):
    """Replace requests.get with a fake returning `response` (or raising `exc`), recording calls in `calls`."""
    def fake_get(url, params=None, headers=None, timeout=None):
        if calls is not None:
            calls.append((url, params))
        if exc is not None:
            raise exc
        return response
    monkeypatch.setattr(macro.requests, "get", fake_get)


class TestHelpers:
    """Collapsing repeated values and the retry-with-backoff HTTP helper."""
    def test_collapse_to_changes(self):
        df = pd.DataFrame({"date": list("abcde"), "value": [1, 1, 2, 2, 1]})
        assert macro._collapse_to_changes(df)["date"].tolist() == ["a", "c", "e"]

    def test_collapse_empty(self):
        assert macro._collapse_to_changes(pd.DataFrame({"date": [], "value": []})).empty

    def test_retry_then_success(self, monkeypatch):
        attempts = []
        def flaky(url, params=None, headers=None, timeout=None):
            attempts.append(1)
            if len(attempts) < 3:
                raise requests.exceptions.ConnectionError("blip")
            return FakeResponse(text="ok")
        monkeypatch.setattr(macro.requests, "get", flaky)
        assert macro._get_with_retry("http://x").text == "ok" and len(attempts) == 3

    def test_gives_up_after_max_retries_and_raises_last_error(self, monkeypatch):
        calls = []
        _serve(monkeypatch, exc=requests.exceptions.ConnectionError("down"), calls=calls)
        with pytest.raises(requests.exceptions.ConnectionError):
            macro._get_with_retry("http://x")
        assert len(calls) == macro._MAX_RETRIES

    def test_http_error_status_is_retried_too(self, monkeypatch):
        calls = []
        _serve(monkeypatch, response=FakeResponse(status=503), calls=calls)
        with pytest.raises(requests.exceptions.HTTPError):
            macro._get_with_retry("http://x")
        assert len(calls) == macro._MAX_RETRIES


class TestBoeSeries:
    """Fetching Bank of England series: parsing, column detection, caching and error messages."""
    def test_collapses_repeats_and_formats_dates(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text=BOE_CSV))
        df = macro.fetch_boe_bank_rate()
        assert df.to_dict("records") == [{"date": "2024-01-01", "value": 5.25}, {"date": "2024-01-04", "value": 5.0}]

    def test_request_parameters(self, monkeypatch):
        calls = []
        _serve(monkeypatch, FakeResponse(text=BOE_CSV), calls=calls)
        macro.fetch_boe_bank_rate(start_date="01/Jan/2020")
        url, params = calls[0]
        assert url == macro.BOE_IADB_URL and params["SeriesCodes"] == "IUDBEDR" and params["Datefrom"] == "01/Jan/2020"

    def test_gilt_yield_keeps_every_day(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text=BOE_CSV.replace("IUDBEDR", "IUDLNZC")))
        assert len(macro.fetch_boe_gilt_yield("20y_nominal")) == 5

    def test_unknown_tenor(self):
        with pytest.raises(ValueError):
            macro.fetch_boe_gilt_yield("5y")

    def test_value_column_found_by_code_inside_header(self, monkeypatch):
        csv = "Date,Something else,IUDBEDR Official Bank Rate\n01 Jan 2024,9,5.25\n"
        _serve(monkeypatch, FakeResponse(text=csv))
        assert macro.fetch_boe_bank_rate()["value"].tolist() == [5.25]

    def test_value_column_falls_back_to_the_only_other_column(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text="Date,Rate\n01 Jan 2024,5.25\n"))
        assert macro.fetch_boe_bank_rate()["value"].tolist() == [5.25]

    def test_ambiguous_columns_raise_clear_error(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text="Date,A,B\n01 Jan 2024,1,2\n"))
        with pytest.raises(RuntimeError, match="Couldn't identify"):
            macro.fetch_boe_bank_rate()

    def test_single_column_response_is_rejected(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text="<html>Access denied</html>\n"))
        with pytest.raises(RuntimeError, match="expected CSV"):
            macro.fetch_boe_bank_rate()

    def test_no_parsable_rows_is_rejected(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text="Date,IUDBEDR\nnot a date,abc\n"))
        with pytest.raises(RuntimeError, match="no valid"):
            macro.fetch_boe_bank_rate()

    def test_cached_result_avoids_second_request(self, monkeypatch):
        calls = []
        _serve(monkeypatch, FakeResponse(text=BOE_CSV), calls=calls)
        first = macro.fetch_boe_bank_rate()
        second = macro.fetch_boe_bank_rate()
        assert len(calls) == 1 and first.equals(second)

    def test_force_refresh_refetches(self, monkeypatch):
        calls = []
        _serve(monkeypatch, FakeResponse(text=BOE_CSV), calls=calls)
        macro.fetch_boe_bank_rate()
        macro.fetch_boe_bank_rate(force_refresh=True)
        assert len(calls) == 2

    def test_network_failure_with_no_cache_raises_actionable_error(self, monkeypatch):
        _serve(monkeypatch, exc=requests.exceptions.ConnectionError("down"))
        with pytest.raises(RuntimeError, match="Bank of England"):
            macro.fetch_boe_bank_rate()

    def test_network_failure_falls_back_to_stale_cache(self, monkeypatch, capsys):
        _serve(monkeypatch, FakeResponse(text=BOE_CSV))
        macro.fetch_boe_bank_rate()
        _serve(monkeypatch, exc=requests.exceptions.ConnectionError("down"))
        df = macro.fetch_boe_bank_rate(force_refresh=True)
        assert len(df) == 2 and "previously cached" in capsys.readouterr().out

    def test_dates_parsed_day_first(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(text="Date,IUDBEDR\n03 Feb 2024,4.0\n"))
        assert macro.fetch_boe_bank_rate()["date"].tolist() == ["2024-02-03"]


class TestOns:
    """Fetching ONS inflation: parsing months, choosing CPI or CPIH, error messages."""
    def test_parses_months_drops_junk_and_sorts(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(json_data=ONS_JSON))
        df = macro.fetch_ons_inflation("cpi")
        assert df.to_dict("records") == [
            {"date": "2023-12-01", "value": 4.0}, {"date": "2024-01-01", "value": 4.0},
            {"date": "2024-02-01", "value": 3.4}]

    def test_measure_selects_series_code(self, monkeypatch):
        calls = []
        _serve(monkeypatch, FakeResponse(json_data=ONS_JSON), calls=calls)
        macro.fetch_ons_inflation("CPIH")
        assert "l55o" in calls[0][0]

    def test_duplicate_months_keep_last(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(json_data={"months": [{"date": "2024 JAN", "value": "1"},
                                                                  {"date": "2024 JAN", "value": "2"}]}))
        assert macro.fetch_ons_inflation()["value"].tolist() == [2.0]

    def test_unknown_measure(self):
        with pytest.raises(ValueError):
            macro.fetch_ons_inflation("rpi")

    @pytest.mark.parametrize("payload", [{}, {"months": []}, {"months": None}])
    def test_missing_months_array(self, monkeypatch, payload):
        _serve(monkeypatch, FakeResponse(json_data=payload))
        with pytest.raises(RuntimeError, match="months"):
            macro.fetch_ons_inflation()

    def test_months_with_no_valid_rows(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(json_data={"months": [{"date": "x", "value": "1"}]}))
        with pytest.raises(RuntimeError, match="no valid"):
            macro.fetch_ons_inflation()

    def test_cache_and_stale_fallback(self, monkeypatch, capsys):
        calls = []
        _serve(monkeypatch, FakeResponse(json_data=ONS_JSON), calls=calls)
        macro.fetch_ons_inflation()
        macro.fetch_ons_inflation()
        assert len(calls) == 1
        _serve(monkeypatch, exc=requests.exceptions.ConnectionError("down"))
        assert len(macro.fetch_ons_inflation(force_refresh=True)) == 3
        assert "previously cached" in capsys.readouterr().out

    def test_failure_without_cache(self, monkeypatch):
        _serve(monkeypatch, exc=requests.exceptions.ConnectionError("down"))
        with pytest.raises(RuntimeError, match="ONS"):
            macro.fetch_ons_inflation()

    def test_bad_json_body(self, monkeypatch):
        _serve(monkeypatch, FakeResponse(json_data=ValueError("not json")))
        with pytest.raises(RuntimeError):
            macro.fetch_ons_inflation()


class TestUpdateMacroIndicators:
    """Updating every indicator: saving, the summary, and one failure not stopping the rest."""
    def _fake_fetchers(self, monkeypatch, fail=()):
        """Replace the three fetchers with fakes; names in `fail` raise errors."""
        def series(value):
            return pd.DataFrame({"date": ["2024-01-01", "2024-02-01"], "value": [value - 1, value]})
        def maybe(name, value):
            def f(*a, **k):
                if name in fail:
                    raise RuntimeError(f"{name} down")
                return series(value)
            return f
        monkeypatch.setattr(macro, "fetch_boe_bank_rate", maybe("bank", 5.0))
        monkeypatch.setattr(macro, "fetch_ons_inflation", maybe("ons", 3.0))
        monkeypatch.setattr(macro, "fetch_boe_gilt_yield", maybe("gilt", 4.5))

    def test_everything_saved_and_summarised(self, monkeypatch):
        self._fake_fetchers(monkeypatch)
        s = macro.update_macro_indicators()
        assert set(s) == {"boe_bank_rate", "cpi_inflation", "gilt_yield_20y_nominal",
                          "gilt_yield_20y_real", "gilt_yield_20y_inflation"}
        assert all(v["error"] is None and v["count"] == 2 for v in s.values())
        assert s["boe_bank_rate"]["latest_value"] == 5.0
        assert storage.latest_macro_value("cpi_inflation")["value"] == 3.0
        assert sorted(storage.all_macro_indicators()) == sorted(s)

    def test_one_failure_does_not_stop_the_others(self, monkeypatch, capsys):
        self._fake_fetchers(monkeypatch, fail={"ons"})
        s = macro.update_macro_indicators()
        assert s["cpi_inflation"]["error"] == "ons down" and s["cpi_inflation"]["count"] == 0
        assert s["boe_bank_rate"]["error"] is None and s["gilt_yield_20y_real"]["error"] is None
        assert storage.latest_macro_value("cpi_inflation") is None

    def test_measure_names_the_indicator(self, monkeypatch):
        self._fake_fetchers(monkeypatch)
        assert "cpih_inflation" in macro.update_macro_indicators(measure="cpih")

    def test_gilt_yields_can_be_skipped(self, monkeypatch):
        self._fake_fetchers(monkeypatch)
        s = macro.update_macro_indicators(include_gilt_yields=False)
        assert set(s) == {"boe_bank_rate", "cpi_inflation"}

    def test_labels_exist_for_every_indicator_main_prints(self):
        for key in ("boe_bank_rate", "cpi_inflation", "cpih_inflation", "gilt_yield_20y_nominal",
                    "gilt_yield_20y_real", "gilt_yield_20y_inflation"):
            assert key in macro.INDICATOR_LABELS


class TestUpdateMacroFailurePaths:
    """Failure of individual indicators is recorded without raising."""
    def test_bank_rate_and_gilt_failures_are_recorded_individually(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("down")
        ok = lambda *a, **k: pd.DataFrame({"date": ["2024-01-01"], "value": [1.0]})
        monkeypatch.setattr(macro, "fetch_boe_bank_rate", boom)
        monkeypatch.setattr(macro, "fetch_ons_inflation", ok)
        monkeypatch.setattr(macro, "fetch_boe_gilt_yield", boom)
        s = macro.update_macro_indicators()
        assert s["boe_bank_rate"]["error"] == "down"
        assert s["cpi_inflation"]["error"] is None
        assert all(s[k]["error"] == "down" for k in s if k.startswith("gilt_yield"))


def test_numeric_boe_dates_are_read_day_first(monkeypatch):
    # 03/02/2024 is 3 February in the UK, not 2 March
    _serve(monkeypatch, FakeResponse(text="Date,IUDBEDR\n03/02/2024,4.0\n"))
    assert macro.fetch_boe_bank_rate()["date"].tolist() == ["2024-02-03"]
