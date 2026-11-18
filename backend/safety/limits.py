"""Soft joint limits and the limit rule (motion.md 8.1; PLAN.md item 13, "no lock-in").

For joint ``j`` with configured limits ``[lower, upper]`` and margin ``m``:
``soft_lower = lower + m`` and ``soft_upper = upper - m``. The **violation** of an angle ``x`` is
``max(0, soft_lower - x, x - soft_upper)``.

**Limit rule.** A target ``y`` following a previous target ``x`` is allowed for joint ``j`` when
``violation(y) == 0`` or ``violation(y) <= violation(x)``. An arm that starts beyond a soft limit
can therefore always be moved inward and never further outward.

Pure functions; standard library only; no clock reads. Joint indices are 0 to 5. A non-finite
angle is never acceptable: its violation is infinite, it is never an allowed target, and as a
previous target it allows only targets inside the soft range.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

__all__ = [
    "JOG_MIN_TRAVEL_DEG",
    "JOINT_COUNT",
    "JointLimits",
    "Joints",
    "check_joint",
    "jog_goal",
    "joints_tuple",
    "nearest_allowed",
    "step_allowed",
]

type Joints = tuple[float, float, float, float, float, float]
"""Six joint values, joint 1 first (Python index 0)."""

JOINT_COUNT: Final[int] = 6
JOG_MIN_TRAVEL_DEG: Final[float] = 0.05  # motion.md 2: less room than this is refused at_limit

# How many representable steps nearest_allowed may move a candidate to absorb rounding.
_NUDGE_STEPS: Final[int] = 64


def joints_tuple(name: str, values: Sequence[float]) -> Joints:
    """``values`` as a six-tuple of floats; ``ValueError`` for any other length or a non-number."""
    if isinstance(values, (str, bytes)) or len(values) != JOINT_COUNT:
        raise ValueError(f"{name} must hold exactly {JOINT_COUNT} joint values.")
    out = tuple(_number(name, value) for value in values)
    return (out[0], out[1], out[2], out[3], out[4], out[5])


def _number(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must hold numbers.")
    return float(value)


def check_joint(joint: int) -> int:
    """``joint`` if it is a Python joint index 0 to 5; ``ValueError`` otherwise."""
    if isinstance(joint, bool) or not isinstance(joint, int) or not 0 <= joint < JOINT_COUNT:
        raise ValueError(f"The joint index must be an integer from 0 to {JOINT_COUNT - 1}.")
    return joint


@dataclass(frozen=True, slots=True)
class JointLimits:
    """The configured joint limits (deg) and the margin the dashboard keeps inside them.

    Refuses (``ValueError``) anything but six finite pairs with ``lower < upper`` and a finite,
    non-negative margin.
    """

    lower_deg: Joints
    upper_deg: Joints
    margin_deg: float

    def __post_init__(self) -> None:
        lower = joints_tuple("lower_deg", self.lower_deg)
        upper = joints_tuple("upper_deg", self.upper_deg)
        margin = _number("margin_deg", self.margin_deg)
        if not all(math.isfinite(v) for v in (*lower, *upper)):
            raise ValueError("Joint limits must be finite numbers of degrees.")
        if not all(lo < hi for lo, hi in zip(lower, upper, strict=True)):
            raise ValueError("Each joint's lower limit must be below its upper limit.")
        if not math.isfinite(margin) or margin < 0.0:
            raise ValueError("The joint limit margin must be a finite, non-negative angle.")
        object.__setattr__(self, "lower_deg", lower)
        object.__setattr__(self, "upper_deg", upper)
        object.__setattr__(self, "margin_deg", margin)

    def soft_lower(self, joint: int) -> float:
        """``lower + margin`` of ``joint`` (0 to 5), deg."""
        return self.lower_deg[check_joint(joint)] + self.margin_deg

    def soft_upper(self, joint: int) -> float:
        """``upper - margin`` of ``joint`` (0 to 5), deg."""
        return self.upper_deg[check_joint(joint)] - self.margin_deg

    def violation(self, joint: int, angle_deg: float) -> float:
        """``max(0, soft_lower - x, x - soft_upper)`` in deg; infinite for a non-finite angle."""
        lower = self.soft_lower(joint)
        upper = self.soft_upper(joint)
        if not math.isfinite(angle_deg):
            return math.inf
        return max(0.0, lower - angle_deg, angle_deg - upper)


def step_allowed(limits: JointLimits, joint: int, previous_deg: float, target_deg: float) -> bool:
    """The limit rule: ``violation(target) == 0`` or ``violation(target) <= violation(previous)``.

    A non-finite target is never allowed. A non-finite previous target carries no violation level
    of its own, so only a target inside the soft range is allowed after it.
    """
    target_violation = limits.violation(joint, target_deg)
    if not math.isfinite(target_violation):
        return False
    if target_violation == 0.0:
        return True
    if not math.isfinite(previous_deg):
        return False
    return target_violation <= limits.violation(joint, previous_deg)


def nearest_allowed(
    limits: JointLimits, joint: int, previous_deg: float, target_deg: float
) -> float:
    """The angle nearest ``target_deg`` that the limit rule allows after ``previous_deg``.

    ``target_deg`` itself when allowed. Otherwise the soft limit, or the previous target's own
    violation level, on the side the target was on. A target that is not a number gives the
    previous target (which is always allowed after itself). ``ValueError`` when there is no
    answer: the previous target is not finite and the soft range is empty or the target is not a
    number.
    """
    if step_allowed(limits, joint, previous_deg, target_deg):
        return target_deg
    lower = limits.soft_lower(joint)
    upper = limits.soft_upper(joint)
    if not math.isfinite(previous_deg):
        if lower > upper:
            raise ValueError("No angle is allowed: the soft range is empty.")
        if math.isnan(target_deg):
            raise ValueError("No nearest angle exists for a target that is not a number.")
        return _settle(limits, joint, previous_deg, min(max(target_deg, lower), upper))
    if math.isnan(target_deg):
        return previous_deg
    level = limits.violation(joint, previous_deg)
    candidate = min(max(target_deg, lower - level), upper + level)
    return _settle(limits, joint, previous_deg, candidate)


def _settle(limits: JointLimits, joint: int, previous_deg: float, candidate: float) -> float:
    """Move ``candidate`` inward by a few representable steps until the rule allows it exactly."""
    lower = limits.soft_lower(joint)
    upper = limits.soft_upper(joint)
    middle = (lower + upper) / 2.0
    value = candidate
    for _ in range(_NUDGE_STEPS):
        if step_allowed(limits, joint, previous_deg, value):
            return value
        value = math.nextafter(value, middle)
    for fallback in (lower if candidate < middle else upper, previous_deg):
        if step_allowed(limits, joint, previous_deg, fallback):
            return fallback
    raise ValueError("No allowed angle could be found.")  # never: the previous target is allowed


def jog_goal(limits: JointLimits, joint: int, direction: int, measured_deg: float) -> float | None:
    """The soft limit of ``joint`` in ``direction`` (+1 up, -1 down), deg.

    ``None`` (``at_limit``) when the room from ``measured_deg`` to that limit is below
    ``JOG_MIN_TRAVEL_DEG``: at or past the limit, or a measured angle that is not finite. A joint
    outside its soft range has room toward the far limit, so it can always be jogged inward.
    """
    if direction not in (1, -1) or isinstance(direction, bool):
        raise ValueError("The jog direction must be +1 or -1.")
    goal = limits.soft_upper(joint) if direction == 1 else limits.soft_lower(joint)
    if not math.isfinite(measured_deg):
        return None
    room_deg = (goal - measured_deg) * direction
    if not room_deg >= JOG_MIN_TRAVEL_DEG:
        return None
    return goal
