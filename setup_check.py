"""
Dependency check and optional auto-install, using only the standard library
so it can run before anything else is installed.

    python setup_check.py                 # report what's missing/outdated (exit 1 if anything is)
    python setup_check.py --install       # ...and pip-install it
    python setup_check.py --install --dev # include requirements-dev.txt (pytest etc.)
    python main.py --check-deps           # same report, from the main entry point
    python main.py --install-deps         # same as --install

main.py also calls bootstrap() before importing pandas/yfinance, so a missing
package gives a clear message (or an install prompt at an interactive
terminal) instead of a raw ModuleNotFoundError traceback. Unattended runs
(cron) never prompt; set LSE_AUTO_INSTALL=1 if you want those to install
missing packages by themselves, or LSE_SKIP_DEP_CHECK=1 to skip the check.

What it understands in a requirements file: `name`, `name>=1.0`, `name[extra]`,
comma-separated specifiers (`>=1,<2`, `==1.2.*`, `~=1.4`, `!=`), comments,
blank lines and `-r other.txt`. Lines with environment markers (`; ...`) and
pip options/URLs are left to pip and not checked here.
"""
import importlib
import importlib.metadata as importlib_metadata
import importlib.util
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

MIN_PYTHON = (3, 10)  # the code uses `X | None` annotations

PROJECT_DIR = Path(__file__).resolve().parent
REQUIREMENTS_FILE = PROJECT_DIR / "requirements.txt"
DEV_REQUIREMENTS_FILE = PROJECT_DIR / "requirements-dev.txt"

# Distribution name -> import name, where they differ. Anything else is assumed
# to import as its lowercase name with "-" turned into "_".
IMPORT_NAMES = {
    "python-dotenv": "dotenv",
    "pyyaml": "yaml",
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
    "scikit-learn": "sklearn",
    "pytest-cov": "pytest_cov",
}

TRUE_VALUES = {"1", "true", "yes", "on"}

_NAME_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")
_CLAUSE_RE = re.compile(r"^(===|==|~=|!=|<=|>=|<|>)\s*([0-9][A-Za-z0-9.*+!_-]*)$")


def normalize_name(name: str) -> str:
    """Canonical form of a package name: lower case with runs of "-", "_" and "." as one "-"."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Requirement:
    """One line of a requirements file: the package name and its version constraints.

    `specifier` is the comma-separated constraint text (e.g. ">=2.0,<3") or "" for any version.
    """
    name: str
    specifier: str = ""   # e.g. ">=2.0,<3"; empty means any version
    raw: str = ""

    @property
    def import_name(self) -> str:
        """The name used in `import` statements (e.g. "python-dotenv" is imported as "dotenv")."""
        return IMPORT_NAMES.get(normalize_name(self.name), normalize_name(self.name).replace("-", "_"))

    @property
    def spec(self) -> str:
        """What to hand to `pip install`."""
        return f"{self.name}{self.specifier}"


@dataclass(frozen=True)
class Problem:
    """A requirement that is not satisfied, and why (kind is 'missing' or 'outdated')."""
    requirement: Requirement
    installed: str | None   # None when not installed at all
    kind: str               # "missing" or "outdated"

    def describe(self) -> str:
        """A one-line human-readable explanation of the problem."""
        req = self.requirement
        need = req.specifier or "any version"
        if self.kind == "missing":
            return f"{req.name} is not installed (needs {need})"
        return f"{req.name} {self.installed} is installed but {need} is required"


# --- parsing -----------------------------------------------------------------

def parse_requirements(path, _seen: set | None = None) -> list:
    """Requirement objects from a requirements file, following `-r` includes."""
    path = Path(path)
    seen = _seen if _seen is not None else set()
    resolved = path.resolve()
    if resolved in seen:
        return []
    seen.add(resolved)

    reqs = []
    # One requirement per line; anything pip understands but this checker does not (URLs, options,
    # environment markers) is skipped here and left to pip.
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split(" #")[0].strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith(("-r ", "--requirement ")):
            include = line.split(None, 1)[1].strip()
            reqs.extend(parse_requirements(path.parent / include, seen))
            continue
        if line.startswith("-") or "://" in line or ";" in line:
            continue  # other pip options, URLs and environment-marker lines: pip's job
        m = _NAME_RE.match(line)
        if not m:
            continue
        spec = m.group(3).replace(" ", "")
        clauses = [c for c in spec.split(",") if c]
        if not all(_CLAUSE_RE.match(c) for c in clauses):
            continue  # something exotic; leave it to pip rather than guess
        reqs.append(Requirement(name=m.group(1), specifier=",".join(clauses), raw=raw_line.strip()))
    return reqs


# --- versions ----------------------------------------------------------------

def _release_tuple(version: str, wildcard_ok: bool = False) -> tuple:
    """'2.0.1rc1' -> (2, 0, 1). Pre-release/local suffixes are ignored: good
    enough for 'is the installed version at least X', which is all this needs."""
    parts = []
    for piece in version.split("+")[0].split("."):
        m = re.match(r"^(\d+)", piece)
        if m:
            parts.append(int(m.group(1)))
        elif piece == "*" and wildcard_ok:
            break
        else:
            break
    return tuple(parts)


def _pad(a: tuple, b: tuple) -> tuple:
    """Pad two version tuples with zeros to the same length so they compare correctly (1.0 == 1.0.0)."""
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def version_satisfies(installed: str, specifier: str) -> bool:
    """True if `installed` meets every comma-separated clause of `specifier`."""
    if not specifier:
        return True
    # Compare numeric release parts only: pre-release and local suffixes (rc1, +cpu) are ignored.
    have = _release_tuple(installed)
    for clause in specifier.split(","):
        m = _CLAUSE_RE.match(clause)
        if not m:
            return False
        op, wanted = m.groups()
        if op == "===":
            if installed != wanted:
                return False
            continue
        # Wildcards such as ==1.2.* match any version that starts with 1.2.
        if op in ("==", "!=") and wanted.endswith(".*"):
            prefix = _release_tuple(wanted[:-2])
            matches = have[:len(prefix)] == prefix
            if matches != (op == "=="):
                return False
            continue
        want = _release_tuple(wanted)
        a, b = _pad(have, want)
        # Compatible release: ~=1.4.2 means >=1.4.2 and still in the 1.4 series; ~=1.4 means >=1.4 within 1.x.
        if op == "~=":
            floor_ok = a >= b
            prefix = want[:-1] if len(want) > 1 else want
            if not (floor_ok and have[:len(prefix)] == prefix):
                return False
            continue
        ok = {"==": a == b, "!=": a != b, ">=": a >= b, "<=": a <= b, ">": a > b, "<": a < b}[op]
        if not ok:
            return False
    return True


def installed_version(name: str) -> str | None:
    """The installed version of a package, or None if it is not installed."""
    try:
        return importlib_metadata.version(name)
    except importlib_metadata.PackageNotFoundError:
        return None


def find_problems(requirements) -> list:
    """Missing, broken (metadata present but not importable) and outdated packages."""
    problems = []
    for req in requirements:
        version = installed_version(req.name)
        if version is None or importlib.util.find_spec(req.import_name) is None:
            problems.append(Problem(req, version if version else None, "missing"))
        elif not version_satisfies(version, req.specifier):
            problems.append(Problem(req, version, "outdated"))
    return problems


# --- installing --------------------------------------------------------------

def _stream_runner(cmd: list):
    """Run a command, echoing its output live (installs can take minutes on a
    Raspberry Pi) while also keeping it to inspect afterwards."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    lines = []
    for line in proc.stdout:
        lines.append(line)
        sys.stderr.write(line)
    proc.wait()
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout="".join(lines), stderr="")


def venv_python(project_dir=None, windows: bool | None = None) -> Path:
    """The interpreter inside the project's ./venv on any OS (venv/bin/python or venv\\Scripts\\python.exe)."""
    base = Path(project_dir) if project_dir else PROJECT_DIR
    windows = os.name == "nt" if windows is None else windows
    sub = ("Scripts", "python.exe") if windows else ("bin", "python")
    return base / "venv" / sub[0] / sub[1]


def pip_command(problems, python: str | None = None) -> list:
    """The `pip install` command line that would fix the given problems."""
    return [python or sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            *[p.requirement.spec for p in problems]]


def install(problems, runner=None, python: str | None = None) -> tuple:
    """pip-install the given problems. Returns (ok, output_text)."""
    if not problems:
        return True, ""
    cmd = pip_command(problems, python)
    result = (runner or _stream_runner)(cmd)
    output = (getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or "")
    return result.returncode == 0, output


EXTERNALLY_MANAGED_HINT = (
    "This Python is managed by your operating system, so pip won't install into it. "
    "Use a virtual environment instead:\n"
    "    python3 -m venv venv && source venv/bin/activate   # Windows: venv\\Scripts\\activate\n"
    "    python -m pip install -r requirements.txt"
)


# --- the main entry points ---------------------------------------------------

def _truthy(value) -> bool:
    """True for "1", "true", "yes" or "on" (any case); used for on/off environment variables."""
    return str(value or "").strip().lower() in TRUE_VALUES


def ensure_dependencies(requirements_file=None, *, auto_install: bool | None = None, prompt: bool = True,
                        out=None, runner=None, input_fn=input, environ=None, isatty=None,
                        python_version=None) -> bool:
    """Returns True when everything needed is installed (installing it first
    if allowed). Never raises for a missing package: it explains and returns
    False so the caller can exit cleanly.

    auto_install: True installs without asking; False never installs; None
    (default) installs only if LSE_AUTO_INSTALL is set, or if `prompt` is on
    and stdin is a terminal and you answer yes."""
    out = out or sys.stderr
    environ = os.environ if environ is None else environ
    path = Path(requirements_file) if requirements_file else REQUIREMENTS_FILE

    def say(msg=""):
        """Print a line to the chosen output stream."""
        print(msg, file=out)

    version = python_version or sys.version_info[:2]
    if tuple(version[:2]) < MIN_PYTHON:
        say(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer is required "
            f"(this is {version[0]}.{version[1]}). Please install a newer Python.")
        return False

    # Re-read the requirements fresh each call, so a file edited since the last check is honoured.
    problems = find_problems(parse_requirements(path))
    if not problems:
        return True

    say(f"{len(problems)} dependency problem(s) found:")
    for p in problems:
        say(f"  - {p.describe()}")

    # Decide whether to install: an explicit True/False wins; otherwise LSE_AUTO_INSTALL, then an interactive
    # yes/no question; unattended runs (cron) never prompt.
    if auto_install is None:
        if _truthy(environ.get("LSE_AUTO_INSTALL")):
            auto_install = True
        elif prompt:
            interactive = sys.stdin.isatty() if isatty is None else isatty
            if interactive:
                answer = input_fn("Install them now with pip? [y/N] ")
                auto_install = str(answer).strip().lower() in ("y", "yes")
            else:
                auto_install = False
        else:
            auto_install = False

    manual = f"python -m pip install -r {path.name}"
    if not auto_install:
        say(f"\nInstall with:  {manual}\n(or run: python setup_check.py --install)")
        return False

    say("\nInstalling...")
    ok, output = install(problems, runner=runner)
    if not ok:
        say("\nThe install failed.")
        if "externally-managed-environment" in output:
            say(EXTERNALLY_MANAGED_HINT)
        else:
            say(f"Try it yourself to see the full error:  {manual}")
        return False

    # Python caches what it found on disk; clear that so the freshly installed packages are seen.
    importlib.invalidate_caches()
    remaining = find_problems(parse_requirements(path))
    if remaining:
        say("Installed, but these are still not satisfied:")
        for p in remaining:
            say(f"  - {p.describe()}")
        return False
    say("Dependencies installed.")
    return True


def format_report(requirements) -> str:
    """One line per requirement: ok / missing / outdated, with versions."""
    problems = {p.requirement.name: p for p in find_problems(requirements)}
    lines = []
    for req in requirements:
        need = req.specifier or "any"
        p = problems.get(req.name)
        if p is None:
            lines.append(f"  ok        {req.name} {installed_version(req.name)} (needs {need})")
        elif p.kind == "missing":
            lines.append(f"  MISSING   {req.name} (needs {need})")
        else:
            lines.append(f"  OUTDATED  {req.name} {p.installed} (needs {need})")
    return "\n".join(lines)


def bootstrap(argv=None, environ=None, out=None, **kwargs) -> None:
    """Call at the very top of main.py, before the third-party imports.
    Exits the process if dependencies are missing and weren't installed.

    --check-deps    print a report and exit (0 if all fine, 1 if not)
    --install-deps  install anything missing, print the report and exit
    LSE_SKIP_DEP_CHECK=1 skips everything (used by the test suite)."""
    argv = sys.argv[1:] if argv is None else argv
    environ = os.environ if environ is None else environ
    out = out or sys.stderr

    if _truthy(environ.get("LSE_SKIP_DEP_CHECK")):
        return

    if "--check-deps" in argv or "--install-deps" in argv:
        ok = ensure_dependencies(auto_install=("--install-deps" in argv), prompt=False, out=out,
                                 environ=environ, **kwargs)
        print(format_report(parse_requirements(REQUIREMENTS_FILE)), file=out)
        sys.exit(0 if ok else 1)

    if not ensure_dependencies(out=out, environ=environ, **kwargs):
        sys.exit(1)


def cli(argv=None) -> int:
    """Command-line entry for `python setup_check.py`; returns the process exit code (0 = all fine)."""
    import argparse
    parser = argparse.ArgumentParser(description="Check (and optionally install) this project's Python packages.")
    parser.add_argument("--install", action="store_true", help="pip-install anything missing or outdated")
    parser.add_argument("--dev", action="store_true", help="also check requirements-dev.txt (pytest etc.)")
    parser.add_argument("--file", default=None, help="a different requirements file")
    args = parser.parse_args(argv)

    path = Path(args.file) if args.file else (DEV_REQUIREMENTS_FILE if args.dev else REQUIREMENTS_FILE)
    ok = ensure_dependencies(path, auto_install=args.install, prompt=False, out=sys.stdout)
    print(format_report(parse_requirements(path)))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(cli())
