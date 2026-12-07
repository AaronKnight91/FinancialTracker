"""setup_check: requirements parsing, version logic, problem detection, install, bootstrap."""
import ast
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import setup_check as sc

ROOT = Path(sc.__file__).resolve().parent


def write(tmp_path, text, name="req.txt"):
    """Write `text` to a requirements file in tmp_path and return its path."""
    p = tmp_path / name
    p.write_text(text)
    return p


# ---- parsing ----------------------------------------------------------------

def test_parse_basic_and_comments(tmp_path):
    p = write(tmp_path, "# header\n\nrequests>=2.31.0  # inline\npandas\ntabulate == 0.9\n")
    reqs = sc.parse_requirements(p)
    assert [(r.name, r.specifier) for r in reqs] == [
        ("requests", ">=2.31.0"), ("pandas", ""), ("tabulate", "==0.9")]


def test_parse_multiple_clauses_and_extras(tmp_path):
    reqs = sc.parse_requirements(write(tmp_path, "pandas[performance]>=2,<4\n"))
    assert reqs[0].specifier == ">=2,<4"
    assert reqs[0].spec == "pandas>=2,<4"


def test_parse_follows_includes_and_ignores_cycles(tmp_path):
    write(tmp_path, "-r b.txt\nrequests\n", "a.txt")
    write(tmp_path, "-r a.txt\npandas\n", "b.txt")
    names = [r.name for r in sc.parse_requirements(tmp_path / "a.txt")]
    assert names == ["pandas", "requests"]


def test_parse_skips_options_urls_markers_and_exotic(tmp_path):
    p = write(tmp_path, "--index-url https://x\n"
                        "git+https://github.com/a/b.git\n"
                        "pywin32>=1; sys_platform == 'win32'\n"
                        "weird>=1.0 @ foo\n"
                        "!!!\n"
                        "ok>=1\n")
    assert [r.name for r in sc.parse_requirements(p)] == ["ok"]


def test_import_name_mapping():
    assert sc.Requirement("python-dotenv").import_name == "dotenv"
    assert sc.Requirement("Some_Pkg").import_name == "some_pkg"
    assert sc.Requirement("pytest-cov").import_name == "pytest_cov"


# ---- versions ---------------------------------------------------------------

@pytest.mark.parametrize("installed,spec,expected", [
    ("2.0.0", "", True),
    ("2.0.0", ">=2.0.0", True),
    ("1.9.9", ">=2.0.0", False),
    ("2.0", ">=2.0.0", True),              # padding
    ("10.0", ">=9.0", True),               # numeric not string compare
    ("2.0.1rc1", ">=2.0.1", True),         # pre-release suffix ignored
    ("1.2.3+local", "==1.2.3", True),
    ("1.2.3", "==1.2.4", False),
    ("1.2.3", "!=1.2.3", False),
    ("1.2.3", "!=1.2.4", True),
    ("1.2.3", ">1.2.3", False),
    ("1.2.4", ">1.2.3", True),
    ("1.2.3", "<=1.2.3", True),
    ("1.2.3", "<1.2.3", False),
    ("1.2.3", ">=1,<2", True),
    ("2.0.0", ">=1,<2", False),
    ("1.4.2", "~=1.4", True),
    ("1.5.0", "~=1.4", True),
    ("2.0.0", "~=1.4", False),
    ("1.3.9", "~=1.4", False),
    ("1.4.5", "~=1.4.2", True),
    ("1.5.0", "~=1.4.2", False),
    ("1.2.9", "==1.2.*", True),
    ("1.3.0", "==1.2.*", False),
    ("1.3.0", "!=1.2.*", True),
    ("1.2.5", "!=1.2.*", False),
    ("1.2.3", "===1.2.3", True),
    ("1.2.3", "===1.2.4", False),
    ("1.0", "garbage", False),
])
def test_version_satisfies(installed, spec, expected):
    assert sc.version_satisfies(installed, spec) is expected


def test_release_tuple_stops_at_non_numeric():
    assert sc._release_tuple("1.2.dev3") == (1, 2)
    assert sc._release_tuple("abc") == ()


def test_installed_version_known_and_unknown():
    assert sc.installed_version("pytest")
    assert sc.installed_version("definitely-not-a-real-package-xyz") is None


# ---- problem detection ------------------------------------------------------

def test_find_problems_ok_missing_outdated(monkeypatch):
    versions = {"good": "2.0", "old": "1.0", "nomod": "1.0"}
    monkeypatch.setattr(sc, "installed_version", versions.get)
    monkeypatch.setattr(sc.importlib.util, "find_spec",
                        lambda n: None if n == "nomod" else object())
    reqs = [sc.Requirement("good", ">=1"), sc.Requirement("old", ">=2"),
            sc.Requirement("gone", ">=1"), sc.Requirement("nomod")]
    problems = sc.find_problems(reqs)
    assert [(p.requirement.name, p.kind) for p in problems] == [
        ("old", "outdated"), ("gone", "missing"), ("nomod", "missing")]
    assert "1.0 is installed but >=2" in problems[0].describe()
    assert "not installed" in problems[1].describe()


def test_format_report(monkeypatch):
    monkeypatch.setattr(sc, "installed_version", {"a": "1.0", "b": "1.0"}.get)
    monkeypatch.setattr(sc.importlib.util, "find_spec", lambda n: object())
    out = sc.format_report([sc.Requirement("a", ">=1"), sc.Requirement("b", ">=2"),
                            sc.Requirement("c")])
    assert "ok        a 1.0" in out
    assert "OUTDATED  b 1.0" in out
    assert "MISSING   c (needs any)" in out


# ---- install ----------------------------------------------------------------

def _problem(name="foo", spec=">=1"):
    """A 'missing' dependency problem for a made-up package."""
    return sc.Problem(sc.Requirement(name, spec), None, "missing")


def test_pip_command():
    cmd = sc.pip_command([_problem("foo", ">=1"), _problem("bar", "")], python="/py")
    assert cmd[:4] == ["/py", "-m", "pip", "install"]
    assert cmd[-2:] == ["foo>=1", "bar"]


def test_install_nothing_to_do():
    assert sc.install([]) == (True, "")


def test_install_uses_runner_and_reports_failure():
    calls = []

    def runner(cmd):
        calls.append(cmd)
        return SimpleNamespace(returncode=1, stdout="boom", stderr="err")
    ok, out = sc.install([_problem()], runner=runner)
    assert not ok and "boom" in out and "err" in out and calls


def test_stream_runner_runs_real_command(capsys):
    r = sc._stream_runner([sys.executable, "-c", "print('hi'); import sys; sys.exit(3)"])
    assert r.returncode == 3 and "hi" in r.stdout
    assert "hi" in capsys.readouterr().err


# ---- ensure_dependencies ----------------------------------------------------

class Out:
    """A minimal writable stream that collects what was printed to it."""
    def __init__(self):
        self.parts = []

    def write(self, s):
        """Collect the text written to the stream."""
        self.parts.append(s)

    def flush(self):
        """Do nothing (present so it behaves like a file)."""
        pass

    @property
    def text(self):
        """Everything written so far, joined into one string."""
        return "".join(self.parts)


@pytest.fixture
def missing_req(tmp_path, monkeypatch):
    """A requirements file with one package that is never installed, until 'installed' is flipped."""
    path = write(tmp_path, "zz-fake-pkg>=1.0\n")
    state = {"installed": False}
    monkeypatch.setattr(sc, "installed_version", lambda n: "1.5" if state["installed"] else None)
    monkeypatch.setattr(sc.importlib.util, "find_spec",
                        lambda n: object() if state["installed"] else None)
    return path, state


def test_all_present_returns_true_quietly(tmp_path):
    out = Out()
    assert sc.ensure_dependencies(write(tmp_path, "pytest>=1\n"), out=out)
    assert out.text == ""


def test_old_python_rejected(tmp_path):
    out = Out()
    assert not sc.ensure_dependencies(write(tmp_path, "pytest\n"), out=out, python_version=(3, 8))
    assert "3.10 or newer" in out.text


def test_missing_non_interactive_prints_command(missing_req):
    path, _ = missing_req
    out = Out()
    ok = sc.ensure_dependencies(path, out=out, environ={}, isatty=False)
    assert not ok
    assert "zz-fake-pkg is not installed" in out.text
    assert "pip install -r req.txt" in out.text


def test_prompt_no_and_prompt_yes(missing_req):
    path, state = missing_req
    out = Out()
    assert not sc.ensure_dependencies(path, out=out, environ={}, isatty=True, input_fn=lambda _: "n")
    assert "Installing" not in out.text

    def runner(cmd):
        state["installed"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    out = Out()
    assert sc.ensure_dependencies(path, out=out, environ={}, isatty=True,
                                  input_fn=lambda _: "Yes", runner=runner)
    assert "Dependencies installed" in out.text


def test_prompt_disabled_never_installs(missing_req):
    path, _ = missing_req
    calls = []
    assert not sc.ensure_dependencies(path, out=Out(), environ={}, prompt=False, isatty=True,
                                      runner=lambda c: calls.append(c))
    assert calls == []


def test_isatty_defaults_to_stdin(missing_req, monkeypatch):
    path, _ = missing_req
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    assert not sc.ensure_dependencies(path, out=Out(), environ={})


def test_env_var_auto_installs_without_asking(missing_req):
    path, state = missing_req

    def runner(cmd):
        state["installed"] = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")
    assert sc.ensure_dependencies(path, out=Out(), environ={"LSE_AUTO_INSTALL": "1"},
                                  runner=runner,
                                  input_fn=lambda _: pytest.fail("should not prompt"))


def test_auto_install_false_overrides_env(missing_req):
    path, _ = missing_req
    assert not sc.ensure_dependencies(path, auto_install=False, out=Out(),
                                      environ={"LSE_AUTO_INSTALL": "1"},
                                      runner=lambda c: pytest.fail("no install"))


def test_install_failure_generic_and_externally_managed(missing_req):
    path, _ = missing_req
    out = Out()
    bad = lambda c: SimpleNamespace(returncode=1, stdout="network down", stderr="")
    assert not sc.ensure_dependencies(path, auto_install=True, out=out, runner=bad)
    assert "install failed" in out.text and "Try it yourself" in out.text

    out = Out()
    managed = lambda c: SimpleNamespace(returncode=1, stdout="error: externally-managed-environment",
                                        stderr="")
    assert not sc.ensure_dependencies(path, auto_install=True, out=out, runner=managed)
    assert "virtual environment" in out.text


def test_install_ok_but_still_unsatisfied(missing_req):
    path, _ = missing_req
    out = Out()
    ok = sc.ensure_dependencies(path, auto_install=True, out=out,
                                runner=lambda c: SimpleNamespace(returncode=0, stdout="", stderr=""))
    assert not ok and "still not satisfied" in out.text


# ---- bootstrap --------------------------------------------------------------

def test_bootstrap_skip_env_var(monkeypatch):
    monkeypatch.setattr(sc, "ensure_dependencies", lambda **k: pytest.fail("should be skipped"))
    sc.bootstrap(argv=["--check-deps"], environ={"LSE_SKIP_DEP_CHECK": "1"})


def test_bootstrap_normal_ok_and_failure(monkeypatch):
    monkeypatch.setattr(sc, "ensure_dependencies", lambda **k: True)
    sc.bootstrap(argv=[], environ={})
    monkeypatch.setattr(sc, "ensure_dependencies", lambda **k: False)
    with pytest.raises(SystemExit) as e:
        sc.bootstrap(argv=[], environ={}, out=Out())
    assert e.value.code == 1


def test_bootstrap_defaults_to_sys_argv(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["main.py", "--check-deps"])
    monkeypatch.setattr(sc, "ensure_dependencies", lambda **k: True)
    monkeypatch.delenv("LSE_SKIP_DEP_CHECK", raising=False)
    with pytest.raises(SystemExit) as e:
        sc.bootstrap(out=Out())
    assert e.value.code == 0


@pytest.mark.parametrize("flag,expect_install", [("--check-deps", False), ("--install-deps", True)])
def test_bootstrap_flags(monkeypatch, flag, expect_install):
    seen = {}

    def fake(**k):
        seen.update(k)
        return True
    monkeypatch.setattr(sc, "ensure_dependencies", fake)
    out = Out()
    with pytest.raises(SystemExit) as e:
        sc.bootstrap(argv=[flag], environ={}, out=out)
    assert e.value.code == 0
    assert seen["auto_install"] is expect_install
    assert "ok" in out.text


def test_bootstrap_flag_failure_exit_code(monkeypatch):
    monkeypatch.setattr(sc, "ensure_dependencies", lambda **k: False)
    with pytest.raises(SystemExit) as e:
        sc.bootstrap(argv=["--check-deps"], environ={}, out=Out())
    assert e.value.code == 1


# ---- command line -----------------------------------------------------------

def test_cli_ok(capsys):
    assert sc.cli([]) == 0
    assert "pandas" in capsys.readouterr().out


def test_cli_dev_and_file(capsys, tmp_path):
    assert sc.cli(["--dev"]) == 0
    assert "pytest" in capsys.readouterr().out
    assert sc.cli(["--file", str(write(tmp_path, "pytest>=1\n"))]) == 0


def test_cli_missing_returns_1(tmp_path, capsys):
    path = write(tmp_path, "zz-not-installed-pkg>=1\n")
    assert sc.cli(["--file", str(path)]) == 1
    assert "MISSING" in capsys.readouterr().out


def test_cli_install_invokes_pip(tmp_path, monkeypatch):
    path = write(tmp_path, "zz-not-installed-pkg>=1\n")
    monkeypatch.setattr(sc, "_stream_runner",
                        lambda cmd: SimpleNamespace(returncode=1, stdout="", stderr=""))
    assert sc.cli(["--install", "--file", str(path)]) == 1


def test_script_runs_as_main(tmp_path):
    r = subprocess.run([sys.executable, str(ROOT / "setup_check.py"), "--file",
                        str(write(tmp_path, "pytest>=1\n"))], capture_output=True, text=True)
    assert r.returncode == 0 and "ok" in r.stdout


# ---- main.py integration ----------------------------------------------------

def test_main_check_deps_end_to_end():
    env = {k: v for k, v in __import__("os").environ.items() if k != "LSE_SKIP_DEP_CHECK"}
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "--check-deps"],
                       capture_output=True, text=True, cwd=ROOT, env=env)
    assert r.returncode == 0, r.stderr
    assert "yfinance" in r.stderr


def test_main_help_documents_flags():
    r = subprocess.run([sys.executable, str(ROOT / "main.py"), "--help"],
                       capture_output=True, text=True, cwd=ROOT)
    assert "--check-deps" in r.stdout and "--install-deps" in r.stdout


# ---- consistency of the project's own files ----------------------------------

def _third_party_imports():
    """Names of every non-standard-library, non-project package imported by the project's own code."""
    std = sys.stdlib_module_names
    local = {p.stem for p in ROOT.glob("*.py")} | {p.name for p in ROOT.iterdir() if p.is_dir()}
    found = set()
    for f in ROOT.rglob("*.py"):
        parts = f.relative_to(ROOT).parts
        if parts[0] in ("tests", "venv", ".venv"):
            continue
        for node in ast.walk(ast.parse(f.read_text())):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mods = [node.module]
            for m in mods:
                top = m.split(".")[0]
                if top not in std and top not in local:
                    found.add(top)
    return found


def test_every_third_party_import_is_in_requirements():
    declared = {r.import_name for r in sc.parse_requirements(ROOT / "requirements.txt")}
    assert _third_party_imports() <= declared, _third_party_imports() - declared


def test_requirements_has_no_unused_packages():
    declared = {r.import_name for r in sc.parse_requirements(ROOT / "requirements.txt")}
    # lxml is used by pandas.read_html, not imported directly.
    assert declared - _third_party_imports() <= {"lxml"}


def test_lock_file_pins_everything_and_satisfies_requirements():
    reqs = {r.name: r for r in sc.parse_requirements(ROOT / "requirements.txt")}
    lock = {r.name: r for r in sc.parse_requirements(ROOT / "requirements-lock.txt")}
    assert set(reqs) == set(lock)
    for name, pin in lock.items():
        assert pin.specifier.startswith("=="), name
        assert sc.version_satisfies(pin.specifier[2:], reqs[name].specifier), name


def test_dev_requirements_include_runtime():
    names = {r.name for r in sc.parse_requirements(ROOT / "requirements-dev.txt")}
    assert {"pandas", "pytest", "pytest-cov"} <= names


# ---- install.py / install.sh -------------------------------------------------

import install as installer


def test_install_py_dry_run_lock(capsys):
    assert installer.main(["--dry-run", "--lock"]) == 0
    out = capsys.readouterr().out
    assert "-m venv venv" in out and "requirements-lock.txt" in out and "setup_check.py" in out


def test_install_py_dev_flag(capsys):
    assert installer.main(["--dry-run", "--dev"]) == 0
    out = capsys.readouterr().out
    assert "requirements-dev.txt" in out and "setup_check.py --dev" in out


def test_install_py_runs_commands_in_order_and_creates_env(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "PROJECT_DIR", tmp_path)
    (tmp_path / ".env.example").write_text("KEY=\n")
    calls, lines = [], []

    def runner(cmd, cwd):
        calls.append(cmd)
        return SimpleNamespace(returncode=0)
    assert installer.main([], runner=runner, out=lines.append) == 0
    assert calls[0][1:] == ["-m", "venv", "venv"]
    assert calls[1][1:4] == ["-m", "pip", "install"] and calls[1][-1] == "requirements.txt"
    assert calls[2][1] == "setup_check.py"
    assert (tmp_path / ".env").read_text() == "KEY=\n"
    assert any("Created .env" in line for line in lines)


def test_install_py_keeps_existing_venv_and_env(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "PROJECT_DIR", tmp_path)
    (tmp_path / "venv").mkdir()
    (tmp_path / ".env").write_text("MINE=1\n")
    (tmp_path / ".env.example").write_text("KEY=\n")
    calls = []
    installer.main([], runner=lambda cmd, cwd: calls.append(cmd) or SimpleNamespace(returncode=0),
                   out=lambda m: None)
    assert not any("venv" == c[-1] and "-m" in c for c in calls)
    assert (tmp_path / ".env").read_text() == "MINE=1\n"


@pytest.mark.parametrize("failing,message", [(0, "virtual environment"), (1, "pip install failed"),
                                              (2, None)])
def test_install_py_reports_each_failure(tmp_path, monkeypatch, failing, message):
    monkeypatch.setattr(installer, "PROJECT_DIR", tmp_path)
    count = {"n": 0}
    lines = []

    def runner(cmd, cwd):
        n = count["n"]
        count["n"] += 1
        return SimpleNamespace(returncode=1 if n == failing else 0)
    assert installer.main([], runner=runner, out=lines.append) == 1
    if message:
        assert any(message in line for line in lines)


def test_install_py_rejects_old_python(monkeypatch):
    monkeypatch.setattr(installer.sys, "version_info", (3, 8, 0))
    lines = []
    assert installer.main(["--dry-run"], out=lines.append) == 1
    assert "3.10" in lines[0]


def test_install_py_runs_as_script():
    r = subprocess.run([sys.executable, str(ROOT / "install.py"), "--dry-run"], capture_output=True, text=True)
    assert r.returncode == 0 and "[dry run]" in r.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="bash wrapper")
def test_install_sh_wrapper_dry_run_and_missing_python(tmp_path):
    r = subprocess.run(["bash", str(ROOT / "install.sh"), "--dry-run"], cwd=tmp_path,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "-m venv venv" in r.stdout
    r = subprocess.run(["bash", str(ROOT / "install.sh")], cwd=tmp_path, capture_output=True, text=True,
                       env={"PYTHON": "no-such-python", "PATH": "/usr/bin:/bin"})
    assert r.returncode == 1 and "Python 3.10+" in r.stderr
