"""No code path of the client or the preflight tool can emit a command it must never send."""

import ast
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND = REPO_ROOT / "backend"
PROTOCOL_MD = REPO_ROOT / "docs" / "architecture" / "protocol.md"

PHASE_1_PLUS = [
    "PowerOn",
    "EnableRobot",
    "DisableRobot",
    "ClearError",
    "ResetRobot",
    "Continue",
    "StartDrag",
    "StopDrag",
    "ModbusCreate",
    "ModbusClose",
    "SetHoldRegs",
    "GetHoldRegs",
    "ServoJ",
]


def never_sent_names() -> list[str]:
    """The command names of protocol.md section 4.6, read from the specification."""
    text = PROTOCOL_MD.read_text(encoding="utf-8")
    start = text.index("### 4.6 Commands this project never sends")
    end = text.index("## 5. Motion port")
    names = re.findall(r"`([A-Za-z0-9]+)`", text[start:end])
    return [n for n in names if n[0].isupper()]


def string_literals(path: Path) -> list[str]:
    """Every string constant in the file (f-string pieces included), docstrings excluded."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                docstrings.add(id(body[0].value))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]


def offending(paths: list[Path], names: list[str]) -> list[str]:
    pattern = re.compile(r"^\s*(?:" + "|".join(re.escape(n) for n in names) + r")\(", re.I)
    return [
        f"{path.name}: {literal!r}"
        for path in paths
        for literal in string_literals(path)
        if pattern.match(literal)
    ]


def test_the_specification_list_was_read() -> None:
    names = never_sent_names()
    assert len(names) >= 55
    for expected in ("EmergencyStop", "SpeedFactor", "MovJ", "ServoP", "PalletCreate", "RunScript"):
        assert expected in names


def test_no_never_sent_command_in_the_client_or_the_tools() -> None:
    paths = sorted(BACKEND.glob("robot/*.py")) + sorted(BACKEND.glob("tools/*.py"))
    assert paths
    assert offending(paths, never_sent_names()) == []


def test_no_state_changing_command_in_the_preflight_tool_or_the_read_only_dashboard() -> None:
    paths = [*sorted(BACKEND.glob("tools/preflight*.py")), BACKEND / "robot" / "dashboard.py"]
    assert len(paths) >= 2
    assert offending(paths, PHASE_1_PLUS) == []


@pytest.mark.parametrize("name", ["MovJ", "EnableRobot(", "ServoJ("])
def test_the_scanner_itself_finds_a_literal(name: str, tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(f'COMMAND = "{name.rstrip("(")}(1,2)"\nOK = "GetAngle()"\n', encoding="utf-8")
    assert offending([sample], [name.rstrip("(")])
    assert not offending([sample], ["SpeedFactor"])
