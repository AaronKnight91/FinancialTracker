"""The CI workflow stays in step with the project's own settings."""
from pathlib import Path

import pytest
import yaml

import setup_check as sc

ROOT = Path(sc.__file__).resolve().parent
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


@pytest.fixture(scope="module")
def wf():
    """The parsed CI workflow file."""
    return yaml.safe_load(WORKFLOW.read_text())


def test_matrix_starts_at_minimum_python(wf):
    versions = wf["jobs"]["test"]["strategy"]["matrix"]["python-version"]
    assert versions[0] == f"{sc.MIN_PYTHON[0]}.{sc.MIN_PYTHON[1]}"
    assert versions == sorted(versions, key=lambda v: tuple(map(int, v.split("."))))


def test_live_job_runs_weekly_and_on_demand(wf):
    triggers = wf.get("on") or wf[True]   # PyYAML reads the bare key `on` as boolean True
    assert triggers["schedule"][0]["cron"].split()[4] == "1"
    assert "workflow_dispatch" in triggers
    assert "-m live" in str(wf["jobs"]["live"]["steps"])


def test_regular_jobs_do_not_run_on_the_schedule(wf):
    for job in ("test", "minimum-versions"):
        assert "schedule" in wf["jobs"][job]["if"]


def test_workflow_installs_and_runs_from_files_that_exist(wf):
    text = WORKFLOW.read_text()
    for name in ("requirements.txt", "requirements-dev.txt", "install.py"):
        assert name in text and (ROOT / name).exists()


def test_minimum_version_pins_are_exact_lower_bounds():
    for r in sc.parse_requirements(ROOT / "requirements-dev.txt"):
        assert r.specifier.startswith(">="), r.name   # the CI job rewrites >= to ==


def test_suite_runs_on_all_three_operating_systems(wf):
    m = wf["jobs"]["test"]["strategy"]["matrix"]
    oses = set(m["os"]) | {i["os"] for i in m.get("include", [])}
    assert {"ubuntu-latest", "windows-latest", "macos-latest"} <= oses
    assert wf["jobs"]["test"]["runs-on"] == "${{ matrix.os }}"
