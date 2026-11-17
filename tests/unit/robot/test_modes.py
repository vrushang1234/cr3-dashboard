"""Robot mode and robot type names (protocol.md sections 7 and 8)."""

import pytest

from backend.robot import modes

SHORT_NAMES = {
    1: "init",
    2: "brake_open",
    3: "powered_off",
    4: "disabled",
    5: "enabled",
    6: "drag",
    7: "running",
    8: "recording",
    9: "error",
    10: "paused",
    11: "jog",
}

TYPES = {
    3: "CR3",
    31: "CR3L",
    5: "CR5",
    7: "CR7",
    10: "CR10",
    12: "CR12",
    16: "CR16",
    1: "MG400",
    2: "M1 Pro",
    101: "Nova 2",
    103: "Nova 5",
    113: "CR3V2",
    115: "CR5V2",
    117: "CR7V2",
    120: "CR10V2",
    122: "CR12V2",
    126: "CR16V2",
}


def test_mode_table() -> None:
    assert dict(modes.ROBOT_MODE_NAMES) == SHORT_NAMES


@pytest.mark.parametrize(("value", "name"), list(SHORT_NAMES.items()))
def test_robot_mode_name(value: int, name: str) -> None:
    assert modes.robot_mode_name(value) == name


@pytest.mark.parametrize("value", [0, 12, 99, -1])
def test_unknown_mode(value: int) -> None:
    assert modes.robot_mode_name(value) == f"unknown ({value})"


def test_type_table() -> None:
    assert dict(modes.ROBOT_TYPE_NAMES) == TYPES


@pytest.mark.parametrize(("value", "name"), list(TYPES.items()))
def test_robot_type_name(value: int, name: str) -> None:
    assert modes.robot_type_name(value) == name


@pytest.mark.parametrize("value", [0, 4, 9, 255])
def test_unknown_type(value: int) -> None:
    assert modes.robot_type_name(value) == f"unknown ({value})"
