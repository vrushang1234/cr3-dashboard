"""M4 extensions of the layering and forbidden-command tests (M4 section 9.1)."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

from tests.unit.test_forbidden_commands import string_literals

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND = REPO_ROOT / "backend"

SIX = ("PowerOn", "EnableRobot", "DisableRobot", "ClearError", "ResetRobot", "Continue")
ALLOWED_FOR_SIX = {
    BACKEND / "robot" / "wire.py",
    BACKEND / "robot" / "dashboard.py",
    BACKEND / "core" / "operations.py",
}
FORBIDDEN_IN_UPPER_LAYERS = (
    "ServoJ",
    "StartDrag",
    "StopDrag",
    "ModbusCreate",
    "ModbusClose",
    "GetHoldRegs",
    "SetHoldRegs",
)
# BOARD.md ruling 118(b): the bare operation names, in the one file that names the commands of the
# operations (as it names the six of Phase 2). Command text stays forbidden there too.
DRAG_OPERATION_NAMES = ("StartDrag", "StopDrag")
BARE_DRAG_NAMES_ALLOWED = {BACKEND / "core" / "operations.py"}


def python_files(*parts: str) -> list[Path]:
    return sorted((BACKEND.joinpath(*parts)).rglob("*.py"))


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module)
    return found


def relative_imports_of(path: Path) -> list[int]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level > 0]


def test_backend_safety_imports_only_the_standard_library_and_itself() -> None:
    # BOARD.md ruling 43: imports inside a layer package are absolute, and the safety package may
    # import its own modules; everything else it imports is the standard library.
    files = python_files("safety")
    assert files
    for path in files:
        assert relative_imports_of(path) == [], path.name
        for name in imports_of(path):
            own = name == "backend.safety" or name.startswith("backend.safety.")
            assert own or name.split(".")[0] in sys.stdlib_module_names, (path.name, name)


def command_literals(path: Path, names: tuple[str, ...]) -> list[str]:
    pattern = re.compile(r"^\s*(?:" + "|".join(names) + r")\s*\(", re.IGNORECASE)
    return [text for text in string_literals(path) if pattern.match(text)]


def bare_name_literals(path: Path, names: tuple[str, ...]) -> list[str]:
    wanted = {n.lower() for n in names}
    return [text for text in string_literals(path) if text.strip().lower() in wanted]


@pytest.mark.parametrize(
    "path",
    [p for p in python_files() if p not in ALLOWED_FOR_SIX and "sim" not in p.parts],
    ids=lambda p: str(p.relative_to(BACKEND)),
)
def test_the_six_power_commands_appear_only_in_wire_dashboard_and_operations(path: Path) -> None:
    assert command_literals(path, SIX) == []
    if path.parts[-3:-1] != ("backend", "tools"):
        assert bare_name_literals(path, SIX) == [], path.name


@pytest.mark.parametrize(
    "path",
    [p for sub in ("core", "session", "api") for p in python_files(sub)],
    ids=lambda p: str(p.relative_to(BACKEND)),
)
def test_servoj_drag_and_modbus_names_appear_nowhere_in_core_session_or_api(path: Path) -> None:
    """No command text in these layers; no bare name either, except ruling 118(b)'s two names in
    ``operations.py``. Every other file, and every command text with parentheses, stays
    forbidden."""
    assert command_literals(path, FORBIDDEN_IN_UPPER_LAYERS) == []
    bare = FORBIDDEN_IN_UPPER_LAYERS
    if path in BARE_DRAG_NAMES_ALLOWED:
        bare = tuple(name for name in bare if name not in DRAG_OPERATION_NAMES)
    assert bare_name_literals(path, bare) == [], path.name


def test_the_drag_exception_is_exactly_operations_and_the_two_operation_names() -> None:
    operations = BACKEND / "core" / "operations.py"
    assert {operations} == BARE_DRAG_NAMES_ALLOWED
    assert DRAG_OPERATION_NAMES == ("StartDrag", "StopDrag")
    assert set(DRAG_OPERATION_NAMES) <= set(FORBIDDEN_IN_UPPER_LAYERS)
    # The two names are there as bare names only, never as command text.
    assert set(bare_name_literals(operations, FORBIDDEN_IN_UPPER_LAYERS)) <= {
        "StartDrag",
        "StopDrag",
    }
    assert command_literals(operations, FORBIDDEN_IN_UPPER_LAYERS) == []


def test_the_motion_port_is_never_opened_by_core_session_or_api() -> None:
    """M4 never opens the motion port: nothing in the upper layers builds a motion client."""
    for sub in ("core", "session", "api"):
        for path in python_files(sub):
            literals = " ".join(string_literals(path))
            assert "30003" not in literals, path.name
