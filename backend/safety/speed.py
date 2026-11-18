"""Speed caps: lever arms, the per-joint jog caps and the tool-travel bound (motion.md 9).

Both caps are enforced by the host, because ``ServoJ`` ignores the controller's speed ratio.

```
extent      = max(|xyz of the active tool frame definition|, end_effector.reach_mm or 0)   mm
lever[j]    = lever_base_mm[j] + extent                                                      mm
jog_cap[j]  = min(Vcap, Vt / (lever[j] * pi / 180))                                          deg/s
p           = sum_j |d[j]| * lever[j] * pi / 180                                             mm
```

Pure functions; standard library only; no clock reads. Every input must be a finite number:
anything else raises ``ValueError``, so an unknown geometry or cap is never taken as a fast one.
The caps passed in are never allowed above the built-in ceilings.
"""

import math
from collections.abc import Sequence
from typing import Final

from backend.safety.limits import Joints, joints_tuple

__all__ = [
    "JOINT_SPEED_CEILING_DEG_S",
    "TOOL_SPEED_CEILING_MM_S",
    "jog_caps_deg_s",
    "lever_arms_mm",
    "tool_travel_bound_mm",
]

JOINT_SPEED_CEILING_DEG_S: Final = 36.0  # motion.md 2: built-in ceiling of the joint cap
TOOL_SPEED_CEILING_MM_S: Final = 250.0  # motion.md 2: built-in ceiling of the tool cap

_RAD_PER_DEG: Final[float] = math.pi / 180.0


def _finite_joints(name: str, values: Sequence[float], *, non_negative: bool) -> Joints:
    out = joints_tuple(name, values)
    if not all(math.isfinite(v) for v in out):
        raise ValueError(f"{name} must hold finite numbers.")
    if non_negative and any(v < 0.0 for v in out):
        raise ValueError(f"{name} must not be negative.")
    return out


def _non_negative(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    if not math.isfinite(value) or value < 0.0:
        raise ValueError(f"{name} must be a finite, non-negative number.")
    return float(value)


def _positive(name: str, value: float) -> float:
    if _non_negative(name, value) <= 0.0:
        raise ValueError(f"{name} must be positive.")
    return float(value)


def lever_arms_mm(lever_base_mm: Joints, *, tool_offset_mm: float, reach_mm: float) -> Joints:
    """``lever[j] = lever_base_mm[j] + max(tool_offset_mm, reach_mm)`` (motion.md 9.1), mm.

    ``tool_offset_mm`` is the length of the active tool frame definition's xyz; ``reach_mm`` the
    end effector's reach (0 when none is configured). The result bounds the distance from joint
    ``j``'s axis to the tool centre point and to every point of the end effector, in any pose.
    """
    base = _finite_joints("lever_base_mm", lever_base_mm, non_negative=True)
    extent = max(
        _non_negative("tool_offset_mm", tool_offset_mm), _non_negative("reach_mm", reach_mm)
    )
    out = tuple(b + extent for b in base)
    return (out[0], out[1], out[2], out[3], out[4], out[5])


def jog_caps_deg_s(joint_cap_deg_s: float, tool_cap_mm_s: float, lever_mm: Joints) -> Joints:
    """``jog_cap[j] = min(Vcap, Vt / (lever[j] * pi / 180))`` (motion.md 9.2), deg/s.

    ``Vcap`` and ``Vt`` are the configured caps before the speed fraction, each limited to its
    built-in ceiling. A joint whose lever arm is zero gets ``Vcap``. With the defaults (18 deg/s,
    250 mm/s, reach 200 mm) the CR3 gives about 14.9, 14.9, 18, 18, 18, 18.
    """
    joint_cap = min(_positive("joint_cap_deg_s", joint_cap_deg_s), JOINT_SPEED_CEILING_DEG_S)
    tool_cap = min(_positive("tool_cap_mm_s", tool_cap_mm_s), TOOL_SPEED_CEILING_MM_S)
    lever = _finite_joints("lever_mm", lever_mm, non_negative=True)
    out = tuple(_jog_cap(joint_cap, tool_cap, arm) for arm in lever)
    return (out[0], out[1], out[2], out[3], out[4], out[5])


def _jog_cap(joint_cap: float, tool_cap: float, arm_mm: float) -> float:
    """``min(joint_cap, tool_cap / (arm * pi / 180))`` without dividing by a vanishing arm.

    The tool cap binds only when ``joint_cap * arm * pi / 180 > tool_cap``; otherwise (a zero or
    a vanishingly small lever arm included) the joint cap applies.
    """
    mm_per_deg = arm_mm * _RAD_PER_DEG
    if joint_cap * mm_per_deg <= tool_cap:
        return joint_cap
    return tool_cap / mm_per_deg


def tool_travel_bound_mm(delta_deg: Sequence[float], lever_mm: Joints) -> float:
    """``sum_j |delta_deg[j]| * lever_mm[j] * pi / 180`` (motion.md 9.3), mm.

    An upper bound on the tool's travel for joint changes ``delta_deg``, used when the
    controller's kinematics are not in use.
    """
    delta = _finite_joints("delta_deg", delta_deg, non_negative=False)
    lever = _finite_joints("lever_mm", lever_mm, non_negative=True)
    return math.fsum(abs(d) * arm * _RAD_PER_DEG for d, arm in zip(delta, lever, strict=True))
