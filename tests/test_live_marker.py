"""Live tests must never run (or touch the network) in a normal `pytest`."""
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def collect(*extra):
    """Run pytest in collect-only mode with the given arguments and return the completed process."""
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "--collect-only", "-q", *extra],
                          cwd=ROOT, capture_output=True, text=True)


def test_live_tests_exist_but_are_deselected_by_default():
    assert "test_live.py" not in collect("tests/test_live.py").stdout
    m = re.search(r"test_live\.py: (\d+)", collect("tests/test_live.py", "-m", "live").stdout)
    assert m and int(m.group(1)) >= 5


def test_markers_are_strict_and_registered():
    ini = (ROOT / "pytest.ini").read_text()
    assert "--strict-markers" in ini and "live:" in ini and 'not live' in ini
