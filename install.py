"""
One-step setup on Windows, macOS and Linux: creates ./venv, installs the dependencies, copies
.env.example to .env if there is no .env, and verifies the result.

    python install.py              # minimum versions from requirements.txt
    python install.py --lock       # the exact tested versions (requirements-lock.txt)
    python install.py --dev        # also pytest + pytest-cov
    python install.py --dry-run    # print what it would do, change nothing
"""
import argparse
import shutil
import subprocess
import sys

from setup_check import MIN_PYTHON, PROJECT_DIR, venv_python


def main(argv=None, runner=subprocess.run, out=print) -> int:
    """Create the virtual environment, install the requirements, create .env and verify.

    Returns 0 on success and 1 on failure. `runner` and `out` can be replaced for testing.
    With --dry-run it only prints the commands it would run.
    """
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--lock", action="store_true", help="install exact tested versions")
    parser.add_argument("--dev", action="store_true", help="also install test packages")
    parser.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    args = parser.parse_args(argv)

    if sys.version_info[:2] < MIN_PYTHON:
        out(f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ is required (this is {sys.version_info[0]}.{sys.version_info[1]}).")
        return 1

    req = "requirements-dev.txt" if args.dev else "requirements-lock.txt" if args.lock else "requirements.txt"
    venv = PROJECT_DIR / "venv"
    py = venv_python(PROJECT_DIR)

    def run(cmd):
        """Run one command in the project folder (or just print it under --dry-run); returns its exit code."""
        if args.dry_run:
            out(f"[dry run] {' '.join(str(c) for c in cmd)}")
            return 0
        return runner([str(c) for c in cmd], cwd=str(PROJECT_DIR)).returncode

    if not venv.exists() and run([sys.executable, "-m", "venv", "venv"]) != 0:
        out("Couldn't create the virtual environment.")
        return 1
    if run([py, "-m", "pip", "install", "--disable-pip-version-check", "-r", req]) != 0:
        out("pip install failed.")
        return 1

    env_file, example = PROJECT_DIR / ".env", PROJECT_DIR / ".env.example"
    if not env_file.exists() and example.exists():
        if args.dry_run:
            out("[dry run] copy .env.example to .env")
        else:
            shutil.copy(example, env_file)
            out("Created .env from .env.example (edit it to add keys/paths).")

    check = [py, "setup_check.py"] + (["--dev"] if args.dev else [])
    if run(check) != 0:
        return 1
    if not args.dry_run:
        out(f"Done. Run: {py} main.py --all")
    return 0


if __name__ == "__main__":
    sys.exit(main())
