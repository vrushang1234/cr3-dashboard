"""Robot models the dashboard knows (``core.md`` 2.2)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final


@dataclass(frozen=True, slots=True)
class RobotModelSpec:
    """Constants of one robot model."""

    model: str
    robot_type: int
    joint_count: int
    limit_ceilings_deg: tuple[tuple[float, float], ...]
    max_payload_kg: float
    ui_model: str | None


ROBOT_MODELS: Final[Mapping[str, RobotModelSpec]] = MappingProxyType(
    {
        "CR3": RobotModelSpec(
            model="CR3",
            robot_type=3,
            joint_count=6,
            limit_ceilings_deg=(
                (-360.0, 360.0),
                (-360.0, 360.0),
                (-155.0, 155.0),
                (-360.0, 360.0),
                (-360.0, 360.0),
                (-360.0, 360.0),
            ),
            max_payload_kg=3.0,
            ui_model="cr3",
        )
    }
)
