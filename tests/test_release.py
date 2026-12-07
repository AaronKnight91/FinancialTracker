"""Version, changelog and lint setup stay consistent."""
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import version

ROOT = Path(version.__file__).resolve().parent


def test_version_is_semver():
    assert re.fullmatch(r"\d+\.\d+\.\d+", version.__version__)


def test_changelog_top_entry_matches_version():
    first = re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M)
    assert first and first.group(1) == version.__version__


def test_main_reports_version(capsys):
    import main
    with pytest.raises(SystemExit) as e:
        sys.argv = ["main.py", "--version"]
        main.parse_args()
    assert e.value.code == 0
    assert f"lse_analyzer {version.__version__}" in capsys.readouterr().out


def test_version_flag_works_from_the_command_line():
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "--version"], capture_output=True, text=True)
    assert r.returncode == 0 and version.__version__ in r.stdout


def test_ruff_config_and_dev_requirement_present():
    assert (ROOT / "ruff.toml").exists()
    assert "ruff" in (ROOT / "requirements-dev.txt").read_text()


def test_pre_commit_config_is_valid_and_runs_ruff():
    cfg = yaml.safe_load((ROOT / ".pre-commit-config.yaml").read_text())
    ids = [h["id"] for repo in cfg["repos"] for h in repo["hooks"]]
    assert "ruff" in ids
    assert all(repo["rev"].startswith("v") for repo in cfg["repos"])     # pinned, not floating


def test_ci_has_a_lint_job():
    wf = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    assert "ruff check" in str(wf["jobs"]["lint"]["steps"])


@pytest.mark.skipif(shutil.which("ruff") is None and
                    subprocess.run([sys.executable, "-m", "ruff", "--version"], capture_output=True).returncode != 0,
                    reason="ruff not installed")
def test_code_passes_the_linter():
    r = subprocess.run([sys.executable, "-m", "ruff", "check", str(ROOT)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
