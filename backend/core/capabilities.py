"""Capabilities and their status per robot (``core.md`` 3.1)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final


class Capability(Enum):
    """A named group of functions that the phase lock grants."""

    MONITOR = "monitor"
    RECORD = "record"
    POWER = "power"
    JOG = "jog"
    STEP = "step"
    POINTS = "points"
    GOTO = "goto"
    DRAG = "drag"
    GRIPPER = "gripper"


CAPABILITY_PHASE: Final[Mapping[Capability, int]] = MappingProxyType(
    {
        Capability.MONITOR: 1,
        Capability.RECORD: 1,
        Capability.POWER: 2,
        Capability.JOG: 3,
        Capability.STEP: 3,
        Capability.POINTS: 4,
        Capability.GOTO: 4,
        Capability.DRAG: 4,
        Capability.GRIPPER: 4,
    }
)
ALL_CAPABILITIES: Final[frozenset[Capability]] = frozenset(Capability)

# The motion capabilities: they need the joint limits, and a refused calibration makes them
# unavailable (BOARD.md rulings 61 and 69).
_MOTION: Final = frozenset({Capability.JOG, Capability.STEP, Capability.GOTO})
# M6: drag needs the limits too, for the limit-margin rule of gripper.md 11.3; it streams nothing,
# so the motion calibration does not decide it.
_NEEDS_LIMITS: Final = _MOTION | {Capability.DRAG}


@dataclass(frozen=True, slots=True)
class CapabilityStatus:
    """What a robot can do with one capability, and why not."""

    capability: Capability
    phase: int
    implemented: bool
    unlocked: bool
    available: bool
    reason: str | None
    message: str


def capability_statuses(
    *,
    implemented: frozenset[Capability],
    granted: frozenset[Capability],
    has_end_effector: bool,
    limits_configured: bool,
    passed: int | None,
    simulated: bool,
    motion_refused: bool = False,
) -> tuple[CapabilityStatus, ...]:
    """Return the nine statuses in table order.

    ``motion_refused``: the robot's motion calibration was refused at start (BOARD.md ruling
    61), so its motion capabilities are unavailable with ``calibration_inconsistent`` (ruling 69).
    """
    result: list[CapabilityStatus] = []
    for capability in Capability:
        phase = CAPABILITY_PHASE[capability]
        is_implemented = capability in implemented
        unlocked = simulated or capability in granted
        reason: str | None = None
        if not is_implemented:
            reason = "not_implemented"
            message = "This build does not implement this function."
        elif not unlocked:
            reason = "phase_locked"
            done = "none" if passed is None else str(passed)
            message = (
                f"Locked until phase {phase - 1} has passed on this robot (passed so far: {done})."
            )
        elif capability is Capability.GRIPPER and not has_end_effector:
            reason = "no_end_effector"
            message = "No end effector is configured for this robot."
        elif capability in _NEEDS_LIMITS and not limits_configured:
            reason = "limits_not_configured"
            message = "The joint limits are not configured; set joint_limits_deg in config.yaml."
        elif capability in _MOTION and motion_refused:
            reason = "calibration_inconsistent"
            message = (
                "The motion calibration does not fit the configured joint speed cap; motion is "
                "unavailable until the calibration or the cap is changed and the dashboard is "
                "started again."
            )
        else:
            message = "Available."
        result.append(
            CapabilityStatus(
                capability=capability,
                phase=phase,
                implemented=is_implemented,
                unlocked=unlocked,
                available=reason is None,
                reason=reason,
                message=message,
            )
        )
    return tuple(result)
