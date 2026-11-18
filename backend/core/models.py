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
    # motion.md 2: entry j bounds the distance from joint j's axis to the flange centre in any
    # configuration (the sum of the URDF joint-origin offsets of joints j+1 to 6), mm.
    lever_base_mm: tuple[float, float, float, float, float, float]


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
            lever_base_mm=(758.4, 758.4, 484.4, 221.0, 105.0, 0.0),
        )
    }
)
