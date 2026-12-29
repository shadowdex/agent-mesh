"""The house rules: 80 columns, and functions that fit on one screen."""

import ast
import re

import pytest

from swarm.config import ROOT

SCREEN = 40
FOLDERS = ("swarm", "tests", "examples", "evals")
SOURCES = sorted(
    path
    for folder in FOLDERS
    for path in (ROOT / folder).rglob("*")
    if path.suffix in {".py", ".js", ".mjs", ".css", ".html"}
)


def name(path):
    return str(path.relative_to(ROOT))


@pytest.mark.parametrize("path", SOURCES, ids=name)
def test_lines_fit_in_80_columns(path):
    lines = path.read_text().splitlines()
    assert [n for n, line in enumerate(lines, 1) if len(line) > 80] == []


PYTHON = [path for path in SOURCES if path.suffix == ".py"]


@pytest.mark.parametrize("path", PYTHON, ids=name)
def test_functions_fit_on_one_screen(path):
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    long = [
        node.name
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, functions)
        and node.end_lineno - node.lineno >= SCREEN
    ]
    assert long == []


SCRIPTS = [path for path in SOURCES if path.suffix in {".js", ".mjs"}]
# A line that opens a function's body: an arrow, a function or a method.
OPENS = re.compile(
    r"^\s*(?!(?:if|for|while|switch|else|try|catch|class)\b).*"
    r"(?:=>|\)) \{$"
)


def script_functions(lines):
    """Yields (first line, length). A body ends where its indent returns."""
    for start, line in enumerate(lines):
        if not OPENS.match(line):
            continue
        indent = len(line) - len(line.lstrip())
        closing = " " * indent + "}"
        for end in range(start + 1, len(lines)):
            if lines[end].startswith(closing):
                yield start + 1, end - start + 1
                break


@pytest.mark.parametrize("path", SCRIPTS, ids=name)
def test_script_functions_fit_on_one_screen(path):
    found = script_functions(path.read_text().splitlines())
    assert [f for f in found if f[1] > SCREEN] == []
