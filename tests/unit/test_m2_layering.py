"""M2 layering (M2 section 1) and the single writer of the phase lock (session.md 8.1)."""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[2] / "backend"
STDLIB = set(sys.stdlib_module_names)


def imports_of(path: Path) -> set[str]:
    """Every module a file imports, including imports inside functions."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module)
            found.update(f"{node.module}.{alias.name}" for alias in node.names)
    return found


def files(package: str) -> list[Path]:
    return sorted((BACKEND / package).rglob("*.py"))


def offenders(package: str, forbidden: tuple[str, ...]) -> list[str]:
    bad = []
    for path in files(package):
        for name in imports_of(path):
            if any(name == f or name.startswith(f + ".") for f in forbidden):
                bad.append(f"{path.relative_to(BACKEND)} imports {name}")
    return bad


def test_core_never_imports_session_or_api() -> None:
    assert offenders("core", ("backend.session", "backend.api")) == []


def test_session_never_imports_api() -> None:
    assert offenders("session", ("backend.api",)) == []


def test_session_is_standard_library_plus_core() -> None:
    bad = []
    for path in files("session"):
        for name in imports_of(path):
            top = name.split(".")[0]
            if top not in STDLIB and top not in ("backend", "__future__"):
                bad.append(f"{path.name} imports {name}")
    assert bad == []


def test_control_never_imports_session_core_or_api() -> None:
    assert offenders("control", ("backend.session", "backend.core", "backend.api")) == []


@pytest.mark.parametrize("package", ["core", "session", "api", "control", "tools", "robot"])
def test_nothing_but_tests_imports_the_fake_robot(package: str) -> None:
    assert offenders(package, ("backend.sim",)) == []


@pytest.mark.parametrize("module", ["setup", "update", "ui_build", "_common"])
def test_setup_update_ui_build_and_common_use_only_the_standard_library_and_each_other(
    module: str,
) -> None:
    path = BACKEND / "tools" / f"{module}.py"
    allowed_backend = {"backend.tools.setup", "backend.tools.update", "backend.tools.ui_build", "backend.tools._common",  # noqa: E501
                       "backend.session.instance_lock", "backend.core.platform_support", "backend.tools", "backend"}  # fmt: skip  # noqa: E501
    for name in imports_of(path):
        top = name.split(".")[0]
        if top == "backend":
            assert name in allowed_backend or any(
                name.startswith(a + ".") for a in allowed_backend
            ), name
        else:
            assert top in STDLIB or top == "__future__", name


def test_only_the_platform_module_uses_msvcrt_fcntl_or_ctypes() -> None:
    bad = []
    for path in sorted(BACKEND.rglob("*.py")):
        if path.name == "platform_support.py":
            continue
        for name in imports_of(path):
            if name.split(".")[0] in ("msvcrt", "fcntl", "ctypes"):
                bad.append(f"{path.relative_to(BACKEND)} imports {name}")
    assert bad == []


def test_write_phase_lock_has_exactly_one_caller() -> None:
    callers = []
    for path in sorted(BACKEND.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else func.attr
                    if isinstance(func, ast.Attribute)
                    else ""
                )
                if name == "write_phase_lock":
                    callers.append(path.relative_to(BACKEND).as_posix())
    assert callers == ["tools/phase.py"]


def test_no_route_or_message_handler_touches_the_phase_lock() -> None:
    bad = []
    for path in files("api"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"phase_lock_path|phase-lock\.json|write_phase_lock", text):
            bad.append(path.name)
    assert bad == []
