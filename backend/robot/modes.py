"""Names of robot modes and robot types (protocol.md sections 7 and 8)."""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

__all__ = ["ROBOT_MODE_NAMES", "ROBOT_TYPE_NAMES", "robot_mode_name", "robot_type_name"]

ROBOT_MODE_NAMES: Final[Mapping[int, str]] = MappingProxyType(
    {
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
)

ROBOT_TYPE_NAMES: Final[Mapping[int, str]] = MappingProxyType(
    {
        1: "MG400",
        2: "M1 Pro",
        3: "CR3",
        5: "CR5",
        7: "CR7",
        10: "CR10",
        12: "CR12",
        16: "CR16",
        31: "CR3L",
        101: "Nova 2",
        103: "Nova 5",
        113: "CR3V2",
        115: "CR5V2",
        117: "CR7V2",
        120: "CR10V2",
        122: "CR12V2",
        126: "CR16V2",
    }
)


def robot_mode_name(value: int) -> str:
    """The short name of a robot mode, such as ``"disabled"``, or ``"unknown (12)"``."""
    return ROBOT_MODE_NAMES.get(value, f"unknown ({value})")


def robot_type_name(value: int) -> str:
    """The model of a robot type value, such as ``"CR3"``, or ``"unknown (9)"``."""
    return ROBOT_TYPE_NAMES.get(value, f"unknown ({value})")
