"""monthly_tasks (backup + alerts) and run_monthly.sh's failure handling."""
import os
import shutil
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import monthly_tasks as mt

ROOT = Path(mt.__file__).resolve().parent


def make_db(path, rows=3):
    """Create a small SQLite database (one table, `rows` rows) at `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.executemany("INSERT INTO t VALUES (?)", [(i,) for i in range(rows)])
    con.commit()
    con.close()


# ---- backup -----------------------------------------------------------------

def test_backup_copies_data(tmp_path):
    src, dest = tmp_path / "src.db", tmp_path / "bk"
    make_db(src, 5)
    out = mt.backup_database(src, dest, keep=3)
    assert out.parent == dest and out.name.startswith("market_data_")
    assert sqlite3.connect(out).execute("SELECT COUNT(*) FROM t").fetchone()[0] == 5


def test_backup_prunes_to_newest_n(tmp_path):
    src, dest = tmp_path / "src.db", tmp_path / "bk"
    make_db(src)
    base = datetime(2026, 1, 1)
    made = [mt.backup_database(src, dest, keep=3, now=base + timedelta(days=i)) for i in range(5)]
    left = sorted(p.name for p in dest.glob("*.db"))
    assert left == sorted(p.name for p in made[-3:])


def test_backup_missing_source(tmp_path):
    with pytest.raises(FileNotFoundError):
        mt.backup_database(tmp_path / "nope.db", tmp_path / "bk")


def test_backup_corrupt_source_leaves_no_partial_file(tmp_path):
    src, dest = tmp_path / "bad.db", tmp_path / "bk"
    src.write_bytes(b"this is not a sqlite database" * 50)
    with pytest.raises(Exception):
        mt.backup_database(src, dest)
    assert list(dest.glob("*.db")) == []


def test_backup_integrity_failure_removes_file(tmp_path, monkeypatch):
    src, dest = tmp_path / "src.db", tmp_path / "bk"
    make_db(src)
    real = sqlite3.connect

    class Con:
        def __init__(self, path):
            self.c = real(path)
            self.path = path

        def backup(self, t):
            self.c.backup(t.c)

        def execute(self, sql):
            return SimpleNamespace(fetchone=lambda: ("corrupt",))

        def close(self):
            self.c.close()
    monkeypatch.setattr(mt.sqlite3, "connect", Con)
    with pytest.raises(RuntimeError, match="integrity"):
        mt.backup_database(src, dest)
    assert list(dest.glob("*.db")) == []


def test_backup_defaults_from_config(tmp_path, monkeypatch):
    make_db(tmp_path / "market.db")
    monkeypatch.setattr(mt, "HISTORY_DB_PATH", tmp_path / "market.db")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("BACKUP_KEEP", "2")
    assert mt.backup_database().parent == tmp_path / "elsewhere"


def test_backup_dir_and_keep_settings():
    assert mt.backup_dir({}) == mt.BASE_DIR / "backups"
    assert mt.backup_dir({"BACKUP_DIR": " /x/y "}) == Path("/x/y")
    assert mt.backup_keep({}) == 12
    assert mt.backup_keep({"BACKUP_KEEP": "5"}) == 5
    assert mt.backup_keep({"BACKUP_KEEP": "0"}) == 1
    assert mt.backup_keep({"BACKUP_KEEP": "abc"}) == 12


# ---- alerts -----------------------------------------------------------------

class FakeSMTP:
    """A stand-in for smtplib.SMTP that records what would have been sent."""
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port, self.sent, self.login_args, self.tls = host, port, [], None, False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        """Record that TLS was requested."""
        self.tls = True

    def login(self, u, p):
        """Record the login credentials."""
        self.login_args = (u, p)

    def send_message(self, m):
        """Record the message instead of sending it."""
        self.sent.append(m)


def ok_post(calls):
    """A fake requests.post that records each call in `calls` and always succeeds."""
    def post(url, **kw):
        calls.append((url, kw))
        return SimpleNamespace(raise_for_status=lambda: None)
    return post


def test_alert_nothing_configured_goes_to_stderr(capsys):
    assert mt.send_alert("disk on fire", environ={}) == []
    mt.send_alert("disk on fire", environ={})
    assert "disk on fire" in capsys.readouterr().err


def test_alert_ntfy_and_webhook():
    calls = []
    sent = mt.send_alert("it broke", environ={"NTFY_URL": "https://ntfy.sh/t",
                                              "ALERT_WEBHOOK_URL": "https://hook"},
                         post=ok_post(calls))
    assert sent == ["ntfy", "webhook"]
    assert calls[0][0] == "https://ntfy.sh/t" and calls[0][1]["data"] == b"it broke"
    assert calls[1][1]["json"]["text"].endswith("it broke")


def test_alert_email():
    FakeSMTP.instances.clear()
    env = {"SMTP_HOST": "smtp.x", "ALERT_EMAIL_TO": "me@x", "SMTP_USER": "u", "SMTP_PASSWORD": "p"}
    assert mt.send_alert("hello", environ=env, smtp_factory=FakeSMTP) == ["email"]
    s = FakeSMTP.instances[0]
    assert (s.host, s.port, s.tls, s.login_args) == ("smtp.x", 587, True, ("u", "p"))
    assert s.sent[0]["To"] == "me@x" and s.sent[0]["From"] == "u"
    assert "hello" in s.sent[0].get_content()


def test_alert_email_without_login_and_custom_port():
    FakeSMTP.instances.clear()
    env = {"SMTP_HOST": "h", "SMTP_PORT": "2525", "ALERT_EMAIL_TO": "a@b", "ALERT_EMAIL_FROM": "f@b"}
    mt.send_alert("x", environ=env, smtp_factory=FakeSMTP)
    s = FakeSMTP.instances[0]
    assert s.port == 2525 and s.login_args is None and s.sent[0]["From"] == "f@b"


def test_alert_email_needs_host_and_recipient(capsys):
    assert mt.send_alert("x", environ={"SMTP_HOST": "h"}, smtp_factory=FakeSMTP) == []


def test_alert_one_channel_failing_does_not_stop_others(capsys):
    def post(url, **kw):
        if "ntfy" in url:
            raise OSError("down")
        return SimpleNamespace(raise_for_status=lambda: None)
    sent = mt.send_alert("m", environ={"NTFY_URL": "https://ntfy.sh/t", "ALERT_WEBHOOK_URL": "https://h"},
                         post=post)
    assert sent == ["webhook"]
    assert "ntfy failed" in capsys.readouterr().err


def test_alert_http_error_counts_as_failure(capsys):
    def post(url, **kw):
        def boom():
            raise RuntimeError("HTTP 500")
        return SimpleNamespace(raise_for_status=boom)
    assert mt.send_alert("m", environ={"NTFY_URL": "https://n"}, post=post) == []


# ---- cli --------------------------------------------------------------------

def test_cli_backup_ok_and_failure(tmp_path, monkeypatch, capsys):
    make_db(tmp_path / "m.db")
    monkeypatch.setattr(mt, "HISTORY_DB_PATH", tmp_path / "m.db")
    monkeypatch.setenv("BACKUP_DIR", str(tmp_path / "bk"))
    assert mt.cli(["backup"]) == 0
    assert "Backup written" in capsys.readouterr().out
    monkeypatch.setattr(mt, "HISTORY_DB_PATH", tmp_path / "gone.db")
    assert mt.cli(["backup"]) == 1
    assert "Backup failed" in capsys.readouterr().err


def test_cli_alert_and_usage(monkeypatch, capsys):
    for k in ("NTFY_URL", "ALERT_WEBHOOK_URL", "SMTP_HOST"):
        monkeypatch.delenv(k, raising=False)
    assert mt.cli(["alert", "two", "words"]) == 0
    assert "two words" in capsys.readouterr().err
    assert mt.cli(["alert"]) == 0
    assert mt.cli([]) == 2
    assert "backup" in capsys.readouterr().out


def test_cli_defaults_to_sys_argv(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["monthly_tasks.py"])
    assert mt.cli() == 2


def test_runs_as_script():
    r = subprocess.run([sys.executable, str(ROOT / "monthly_tasks.py")], capture_output=True, text=True)
    assert r.returncode == 2 and "backup" in r.stdout


# ---- run_monthly.py (same on every OS) ---------------------------------------

import run_monthly as rm


class Runner:
    """Stands in for subprocess.run: records each step, fails the ones named in `fail`."""
    def __init__(self, fail=()):
        self.fail, self.calls = set(fail), []

    def __call__(self, cmd, **kw):
        self.calls.append((cmd, kw))
        step_args = cmd[2:]
        bad = any(f in step_args for f in self.fail)
        kw["stdout"].write("some output\n")
        return SimpleNamespace(returncode=3 if bad else 0)


def run_monthly(tmp_path, fail=(), backup=None, **kw):
    """Run run_monthly.main with fakes; returns (exit code, runner, alerts sent, log text)."""
    alerts = []
    runner = Runner(fail)
    code = rm.main(runner=runner, environ={"LSE_PYTHON": "/fake/python"}, reports_dir=tmp_path / "reports",
                   backup=backup or (lambda: tmp_path / "bk.db"), alert=alerts.append,
                   now=datetime(2026, 1, 1, 7, 0, 0), **kw)
    log = (tmp_path / "reports" / "run_2026-01-01_07-00-00.log").read_text(encoding="utf-8")
    return code, runner, alerts, log


def test_monthly_all_steps_run_in_order(tmp_path):
    code, runner, alerts, log = run_monthly(tmp_path)
    assert code == 0 and alerts == []
    flags = [c[0][2] for c in runner.calls]
    assert flags == ["--all", "--macro", "--import-portfolio", "--highlights"]
    assert all(c[0][0] == "/fake/python" and c[0][1].endswith("main.py") for c in runner.calls)
    assert "Backup written" in log and "failed" not in log


def test_monthly_step_output_goes_to_log_with_utf8_env(tmp_path):
    _, runner, _, log = run_monthly(tmp_path)
    assert log.count("some output") == 4
    env = runner.calls[0][1]["env"]
    assert env["PYTHONUTF8"] == "1" and env["PYTHONIOENCODING"] == "utf-8"
    assert runner.calls[0][1]["cwd"] == str(rm.BASE_DIR)


def test_monthly_failed_step_carries_on_alerts_and_returns_1(tmp_path):
    code, runner, alerts, log = run_monthly(tmp_path, fail=["--macro"])
    assert code == 1
    assert len(runner.calls) == 4                       # later steps still ran
    assert "step 'macro' failed (exit 3)" in log
    assert len(alerts) == 1 and "Failed steps: macro" in alerts[0]
    assert "Backup written" in log                       # backup still taken


def test_monthly_backup_failure_is_reported(tmp_path):
    def boom():
        raise FileNotFoundError("no database")
    code, _, alerts, log = run_monthly(tmp_path, backup=boom)
    assert code == 1 and "Backup failed: no database" in log
    assert "Failed steps: backup" in alerts[0]


def test_monthly_several_failures_listed(tmp_path):
    code, _, alerts, _ = run_monthly(tmp_path, fail=["--macro", "--highlights"])
    assert "Failed steps: macro highlights" in alerts[0]


def test_pick_python_order(tmp_path, monkeypatch):
    assert rm.pick_python({"LSE_PYTHON": "/x/py"}) == "/x/py"
    monkeypatch.setattr(rm, "BASE_DIR", tmp_path)
    assert rm.pick_python({}) == sys.executable           # no venv yet
    venv_py = rm.venv_python(tmp_path)
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("")
    assert rm.pick_python({}) == str(venv_py)


def test_pick_python_defaults_to_process_environment(monkeypatch):
    monkeypatch.setenv("LSE_PYTHON", "/from/env")
    assert rm.pick_python() == "/from/env"


def test_venv_python_path_per_os(tmp_path):
    import setup_check
    assert setup_check.venv_python(tmp_path, windows=True).parts[-3:] == ("venv", "Scripts", "python.exe")
    assert setup_check.venv_python(tmp_path, windows=False).parts[-3:] == ("venv", "bin", "python")
    assert setup_check.venv_python().parent.parent.name == "venv"   # default: this project, this OS


def test_monthly_runs_for_real_end_to_end(tmp_path):
    """Real subprocesses, real interpreter, a copy of the project: main.py --check-deps style
    steps are replaced by a tiny stub so nothing touches the network."""
    proj = tmp_path / "proj"
    shutil.copytree(ROOT, proj, ignore=shutil.ignore_patterns(
        "venv", ".git", "__pycache__", "tests", "output", "reports", "backups", "*.db", ".github"))
    (proj / "main.py").write_text("import sys\nsys.exit(3 if '--macro' in sys.argv else 0)\n")
    make_db(proj / "data" / "market_data.db")
    env = {**os.environ, "REPORTS_DIR": str(proj / "reports"), "BACKUP_DIR": str(proj / "bk"),
           "LSE_PYTHON": sys.executable, "LSE_SKIP_DEP_CHECK": "1"}
    for k in ("NTFY_URL", "ALERT_WEBHOOK_URL", "SMTP_HOST"):
        env.pop(k, None)
    r = subprocess.run([sys.executable, str(proj / "run_monthly.py")], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 1, r.stderr
    log = next((proj / "reports").glob("run_*.log")).read_text(encoding="utf-8")
    assert "step 'macro' failed (exit 3)" in log and "Backup written" in log
    assert len(list((proj / "bk").glob("market_data_*.db"))) == 1
    assert "Failed steps: macro" in r.stderr                # alert fell back to stderr


@pytest.mark.skipif(sys.platform == "win32", reason="bash wrapper")
def test_run_monthly_sh_wrapper_hands_over_to_python(tmp_path):
    proj = tmp_path / "proj"
    proj.mkdir()
    shutil.copy(ROOT / "run_monthly.sh", proj / "run_monthly.sh")
    (proj / "run_monthly.py").write_text("import sys\nprint('ran with', sys.argv[1:])\n")
    r = subprocess.run(["bash", str(proj / "run_monthly.sh"), "--x"], cwd=tmp_path,
                       capture_output=True, text=True, env={**os.environ, "PYTHON_FALLBACK": sys.executable})
    assert r.returncode == 0 and "ran with ['--x']" in r.stdout
