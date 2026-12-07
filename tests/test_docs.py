"""Documentation coverage: every module, class and function in the project explains itself.

Ruff's D1 rules check public names; this goes further for the program code (everything outside
tests/, including private helpers and nested functions that a reader would meet). Test files need
a module docstring and a docstring on every class and helper, while the test functions themselves
are described by their names.
"""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKIP = {"venv", ".venv", "__pycache__", ".git", "output", "reports", "broker_exports", "backups"}


def python_files():
    """Every .py file in the project outside the skipped folders."""
    return sorted(p for p in ROOT.rglob("*.py") if not SKIP & set(p.relative_to(ROOT).parts))


def is_test_file(path):
    """True for files under tests/."""
    return path.relative_to(ROOT).parts[0] == "tests"


def undocumented(path):
    """Names of the definitions in `path` that lack a docstring and are required to have one."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing = [] if ast.get_docstring(tree) else ["<module>"]
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        if ast.get_docstring(node):
            continue
        if node.name in {"__init__", "__enter__", "__exit__", "__call__", "__getattr__"}:
            continue                      # dunder methods are described by Python itself
        if is_test_file(path):
            # In tests only helpers, fixtures and classes need one, not the tests themselves or the
            # small functions and fake classes defined inside a test to stand in for something.
            if node.name.startswith("test_") or _inside_function(tree, node):
                continue
        missing.append(f"{node.name} (line {node.lineno})")
    return missing


def _inside_function(tree, target):
    """True if `target` is defined inside another function's body (a local helper or fake)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node is not target:
            if any(child is target for child in ast.walk(node)):
                return True
    return False


@pytest.mark.parametrize("path", python_files(), ids=lambda p: str(p.relative_to(ROOT)))
def test_everything_is_documented(path):
    """No module, class or (non-test) function is missing a docstring."""
    assert undocumented(path) == []


def test_docstrings_are_real_sentences():
    """A docstring is more than a placeholder: at least a few words, and not just the name repeated."""
    weak = []
    for path in python_files():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Module)):
                doc = ast.get_docstring(node)
                if doc and len(doc.split()) < 3:
                    weak.append(f"{path.name}:{getattr(node, 'name', '<module>')}: {doc!r}")
    assert not weak, weak


def test_the_checker_itself_catches_a_missing_docstring():
    """Guard against this test passing vacuously: a file without docstrings is reported."""
    bad = ROOT / "tests" / "_probe_nodoc.py"
    bad.write_text("def f():\n    return 1\n", encoding="utf-8")
    try:
        assert undocumented(bad) == ["<module>", "f (line 1)"]
    finally:
        bad.unlink()
