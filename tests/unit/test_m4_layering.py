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


def test_backend_safety_imports_only_the_standard_library() -> None:
    files = python_files("safety")
    assert files
    for path in files:
        for name in imports_of(path):
            assert name.split(".")[0] in sys.stdlib_module_names, (path.name, name)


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
    assert command_literals(path, FORBIDDEN_IN_UPPER_LAYERS) == []
    assert bare_name_literals(path, FORBIDDEN_IN_UPPER_LAYERS) == [], path.name


def test_the_motion_port_is_never_opened_by_core_session_or_api() -> None:
    """M4 never opens the motion port: nothing in the upper layers builds a motion client."""
    for sub in ("core", "session", "api"):
        for path in python_files(sub):
            literals = " ".join(string_literals(path))
            assert "30003" not in literals, path.name
