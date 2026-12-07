"""Repo hygiene: no hard-coded machine paths in code, and .gitignore keeps data out."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {"venv", ".venv", "__pycache__", "output", "reports", "broker_exports", ".git"}

# Absolute POSIX/Windows locations that only exist on one machine.
HARDCODED = re.compile(r"""(?x)
    (?<![\w./-])(/home/|/Users/|/root/|/mnt/|/tmp/|/var/|/opt/|/srv/|/etc/)[\w.-]
  | (?<![\w])[A-Za-z]:[\\/](?!/)(?!path[\\/]to)[\w.-]
""")


def tracked_text_files():
    """Every text file in the project that would be committed (skips data folders and the venv)."""
    for p in ROOT.rglob("*"):
        if not p.is_file() or SKIP_DIRS & set(p.relative_to(ROOT).parts):
            continue
        if p.suffix in {".py", ".sh", ".ini", ".txt", ".md", ".json"} or p.name in {".env.example", ".gitignore"}:
            yield p


def test_no_hardcoded_paths_anywhere():
    bad = []
    for p in tracked_text_files():
        for n, line in enumerate(p.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            if p.name == "test_repo_hygiene.py":
                continue
            if "://" in line and not HARDCODED.search(line.replace("://", "")):
                continue
            if HARDCODED.search(line):
                bad.append(f"{p.relative_to(ROOT)}:{n}: {line.strip()[:80]}")
    assert not bad, "hard-coded paths:\n" + "\n".join(bad)


def test_config_paths_are_relative_to_project():
    import config
    for name in ("OUTPUT_DIR", "REPORTS_DIR", "CACHE_DB_PATH", "HISTORY_DB_PATH",
                 "DEFAULT_WATCHLIST_PATH", "BROKER_EXPORTS_DIR"):
        path = Path(getattr(config, name))
        assert config.BASE_DIR in path.parents or path == config.BASE_DIR, name


def test_shell_scripts_find_project_from_their_own_location():
    for name in ("run_monthly.sh", "install.sh"):
        text = (ROOT / name).read_text()
        assert "BASH_SOURCE" in text, name


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_gitignore_tracks_only_code(tmp_path):
    repo = tmp_path / "repo"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns("venv", ".git", "__pycache__"))
    # Drop in things that must never be committed.
    for rel in ("data/market_data.db", "cache.db", "output/x.csv", "output/plot.png",
                "reports/run.log", "broker_exports/ISA/orders.csv", ".env", "backup.zip",
                "data/universe_cache_ftse.json", "data/delisted_cache.json", "holdings.xlsx"):
        f = repo / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("secret")
    run = lambda *a: subprocess.run(["git", *a], cwd=repo, capture_output=True, text=True, check=True)
    run("init", "-q")
    run("add", "-A")
    files = set(run("ls-files").stdout.split())
    for forbidden in ("data/market_data.db", "cache.db", "output/x.csv", "output/plot.png",
                      "reports/run.log", "broker_exports/ISA/orders.csv", ".env", "backup.zip",
                      "data/universe_cache_ftse.json", "data/delisted_cache.json", "holdings.xlsx"):
        assert forbidden not in files, forbidden
    for needed in ("main.py", "config.py", ".env.example", ".gitignore", "requirements.txt",
                   "install.sh", "watchlist.json", "tests/conftest.py", "README.md"):
        assert needed in files, needed
    allowed_suffixes = (".py", ".sh", ".md", ".txt", ".ini", ".json", ".yml", ".yaml", ".toml")
    allowed_names = {".gitignore", ".gitattributes", ".coveragerc", ".env.example", "LICENSE"}
    odd = sorted(f for f in files if not f.endswith(allowed_suffixes) and Path(f).name not in allowed_names)
    assert not odd, odd


# ---- works on every OS -------------------------------------------------------

def test_no_posix_only_calls_in_code():
    """Things that exist only on Linux/macOS (or only on Windows) must not creep into the code."""
    banned = re.compile(r"os\.(fork|getuid|geteuid|chmod|symlink|uname|startfile)\b|\bfcntl\b|signal\.SIGALRM"
                        r"|[\"']/bin/|[\"']bash[\"']|os\.system\(")
    bad = []
    for p in tracked_text_files():
        if p.suffix == ".py" and "tests" not in p.relative_to(ROOT).parts:
            for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if banned.search(line):
                    bad.append(f"{p.name}:{n}: {line.strip()}")
    assert not bad, bad


def test_every_text_open_in_code_states_an_encoding():
    """open()/read_text()/write_text() without encoding= use the Windows code page (cp1252)."""
    call = re.compile(r"(?<!\.)\b(open|read_text|write_text)\(([^)]*)\)")
    bad = []
    for p in tracked_text_files():
        if p.suffix != ".py" or "tests" in p.relative_to(ROOT).parts:
            continue
        for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            for m in call.finditer(line):
                args = m.group(2)
                if "encoding" in args or '"rb"' in args or "'rb'" in args or '"wb"' in args:
                    continue
                bad.append(f"{p.name}:{n}: {line.strip()}")
    assert not bad, bad


def test_shell_scripts_are_forced_to_lf():
    attrs = (ROOT / ".gitattributes").read_text()
    assert "*.sh text eol=lf" in attrs
    for sh in ROOT.glob("*.sh"):
        assert b"\r\n" not in sh.read_bytes(), sh.name


def test_license_present_and_named_in_readme():
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert "MIT License" in text and "Permission is hereby granted" in text
    assert "LICENSE" in (ROOT / "README.md").read_text(encoding="utf-8")
