"""
The monthly job, for cron (Linux/macOS), Task Scheduler (Windows) or anything else.
Same on every operating system:

    python run_monthly.py

Runs the monthly steps in order, appending output to REPORTS_DIR/run_<timestamp>.log. A failing
step is recorded and the run carries on. Then it backs up the database and, if anything failed,
sends an alert (see monthly_tasks.py / .env.example) and exits 1.

Interpreter used for the steps: $LSE_PYTHON if set, else ./venv's Python if it exists, else the
one running this script.
"""
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import monthly_tasks
from config import BASE_DIR, REPORTS_DIR
from setup_check import venv_python

# (name, main.py arguments). Order matters: --highlights needs the --import-portfolio refresh
# from just before it.
STEPS = [
    # Full universe with history, forcing a fresh fetch (the cache is for same-day re-runs).
    ("prices", ["--all", "--history", "--refresh"]),
    # --macro exits early and doesn't combine with --all: Bank Rate and CPI history.
    ("macro", ["--macro", "--macro-refresh"]),
    # Refreshes each portfolio's fundamentals/ratios snapshot for today (no new CSVs needed);
    # a no-op if there are no portfolio folders yet.
    ("import-portfolio", ["--import-portfolio"]),
    # Rules-based Buy/Hold/Sell screen (README: "Monthly Buy/Hold/Sell highlights").
    ("highlights", ["--highlights", "--refresh"]),
]


def pick_python(environ=None) -> str:
    """The interpreter for the monthly steps: $LSE_PYTHON, else the project's venv, else the current one."""
    environ = os.environ if environ is None else environ
    if environ.get("LSE_PYTHON"):
        return environ["LSE_PYTHON"]
    candidate = venv_python(BASE_DIR)
    return str(candidate) if candidate.exists() else sys.executable


def run_step(python, name, args, log, runner=subprocess.run, environ=None) -> bool:
    """Run one main.py step with its output appended to the log; True if it exited with 0.

    A failure is written to the log as "!! step '<name>' failed (exit N)". UTF-8 is forced in the
    child so its output looks the same on every operating system.
    """
    env = dict(os.environ if environ is None else environ)
    # The child inherits our environment, plus forced UTF-8 so the log reads the same on every OS.
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8")   # same output on every OS / code page
    result = runner([python, str(BASE_DIR / "main.py"), *args], stdout=log, stderr=subprocess.STDOUT,
                    cwd=str(BASE_DIR), env=env)
    log.flush()
    if result.returncode != 0:
        log.write(f"!! step '{name}' failed (exit {result.returncode})\n")
        log.flush()
        return False
    return True


def main(runner=subprocess.run, environ=None, reports_dir=None, backup=None, alert=None, now=None) -> int:
    """Run every monthly step, back up the database and alert on any failure.

    Returns 0 if everything worked and 1 otherwise. All the collaborators (`runner`, `backup`,
    `alert`, `now`, ...) can be replaced for testing.
    """
    reports_dir = Path(reports_dir or REPORTS_DIR)
    reports_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y-%m-%d_%H-%M-%S")
    log_path = reports_dir / f"run_{stamp}.log"
    backup = backup or monthly_tasks.backup_database
    alert = alert or monthly_tasks.send_alert
    python = pick_python(environ)
    failed = []

    with open(log_path, "a", encoding="utf-8") as log:
        for name, args in STEPS:
            # A failed step is recorded but never stops the run: later steps and the backup still happen.
            if not run_step(python, name, args, log, runner, environ):
                failed.append(name)
        try:
            log.write(f"Backup written: {backup()}\n")
        except Exception as exc:
            log.write(f"Backup failed: {exc}\n")
            failed.append("backup")
        log.flush()

    if failed:
        tail = "\n".join(log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-15:])
        alert(f"Failed steps: {' '.join(failed)}. Log: {log_path}\n{tail}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
