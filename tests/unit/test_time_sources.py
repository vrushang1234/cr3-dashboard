"""Intervals use time.perf_counter (`CLAUDE.md`; `M7-hardening.md` 11.1 row 1): no time.monotonic,
time.time (or their `_ns` forms), and no event loop's `.time()` (a monotonic clock) anywhere under
`backend/` or `scripts/`. A wall-clock stamp is `datetime.now(UTC)`, which is not an interval.
There is no allowed exception and no finding on `main`.
"""

import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
SCRIPTS = ROOT / "scripts"
FORBIDDEN = {"monotonic", "monotonic_ns", "time", "time_ns"}
_LOOP_TEXTS = ("loop", "get_running_loop()", "get_event_loop()")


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
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "time"
            and not node.args
            and ast.unparse(node.func.value).endswith(_LOOP_TEXTS)
        ):
            problems.append(f"{ast.unparse(node.func)}() (line {node.lineno})")
    return problems


@pytest.mark.parametrize("root", [BACKEND, SCRIPTS], ids=["backend", "scripts"])
def test_backend_and_scripts_never_read_the_wall_clock_or_monotonic_clock(root: Path) -> None:
    files = sorted(root.rglob("*.py"))
    assert len(files) > 1
    found = {
        str(path.relative_to(ROOT)): problems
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
        "import time\nx = time.time_ns()\n",
        "import asyncio\nx = asyncio.get_running_loop().time()\n",
        "def f(loop):\n    return loop.time()\n",
    ],
)
def test_the_checker_catches_each_form(source: str) -> None:
    assert uses_forbidden_clock(source)


def test_the_checker_allows_perf_counter() -> None:
    assert not uses_forbidden_clock("import time\nx = time.perf_counter()\ny = time.sleep(1)\n")
    assert not uses_forbidden_clock("from datetime import UTC, datetime\nx = datetime.now(UTC)\n")
