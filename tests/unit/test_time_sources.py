"""Intervals use time.perf_counter: no time.monotonic or time.time anywhere under backend/."""

import ast
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
FORBIDDEN = {"monotonic", "monotonic_ns", "time"}


def uses_forbidden_clock(source: str) -> list[str]:
    tree = ast.parse(source)
    time_aliases = {"time"}
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "time" and alias.asname:
                    time_aliases.add(alias.asname)
        elif isinstance(node, ast.ImportFrom) and node.module == "time":
            problems.extend(f"from time import {a.name}" for a in node.names if a.name in FORBIDDEN)
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in time_aliases
            and node.attr in FORBIDDEN
        ):
            problems.append(f"{node.value.id}.{node.attr} (line {node.lineno})")
    return problems


def test_backend_never_reads_the_wall_clock_or_monotonic_clock() -> None:
    files = sorted(BACKEND.rglob("*.py"))
    assert len(files) > 5
    found = {
        str(path.relative_to(BACKEND)): problems
        for path in files
        if (problems := uses_forbidden_clock(path.read_text(encoding="utf-8")))
    }
    assert found == {}


@pytest.mark.parametrize(
    "source",
    [
        "import time\nx = time.monotonic()\n",
        "import time\nx = time.time()\n",
        "import time as t\nx = t.monotonic_ns()\n",
        "from time import monotonic\n",
        "from time import time\n",
    ],
)
def test_the_checker_catches_each_form(source: str) -> None:
    assert uses_forbidden_clock(source)


def test_the_checker_allows_perf_counter() -> None:
    assert not uses_forbidden_clock("import time\nx = time.perf_counter()\ny = time.sleep(1)\n")
