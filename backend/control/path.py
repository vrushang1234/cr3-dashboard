"""Joint paths, their metrics and the one speed for a whole path (motion.md 5.1 to 5.3, 6, 8.1).

Pure functions and frozen values; no clock reads. Joint vectors are six floats in deg. A path's
parameter ``s`` is in "samples": ``s`` runs from 0 to ``S = N - 1``. Speeds along the path are in
samples/s (``v_s``), accelerations in samples/s^2, jerks in samples/s^3.

Every function raises ``ValueError`` for a non-finite number or a malformed argument: a
non-finite input is an error, never a path.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from backend.safety.limits import JointLimits, jog_goal

__all__ = [
    "JOINT_ACC_DEG_S2",
    "JOINT_JERK_DEG_S3",
    "MIN_PATH_DEG",
    "STOP_ACC_DEG_S2",
    "STOP_JERK_DEG_S3",
    "JointPath",
    "Joints",
    "PathLimits",
    "PathMetrics",
    "jog_path",
    "path_limits",
    "path_metrics",
]

Joints = tuple[float, float, float, float, float, float]

JOINT_ACC_DEG_S2: Final = 90.0
"""Acceleration limit of the leading joint, deg/s^2 (motion.md 2)."""
JOINT_JERK_DEG_S3: Final = 900.0
"""Jerk limit of the leading joint, deg/s^3."""
STOP_ACC_DEG_S2: Final = 180.0
"""Acceleration limit of the leading joint during a planned stop, deg/s^2."""
STOP_JERK_DEG_S3: Final = 1800.0
"""Jerk limit of the leading joint during a planned stop, deg/s^3."""
MIN_PATH_DEG: Final = 1e-6
"""A path whose largest joint change per sample ``D`` is below this needs no motion (5.3)."""

_JOINT_COUNT: Final = 6


def _finite(value: float, name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number, not a bool")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite, got {number!r}")
    return number


def _positive(value: float, name: str) -> float:
    number = _finite(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} must be above 0, got {number!r}")
    return number


def _joints(values: Sequence[float], name: str) -> Joints:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be six numbers")
    try:
        items = list(values)
    except TypeError as exc:
        raise ValueError(f"{name} must be six numbers") from exc
    if len(items) != _JOINT_COUNT:
        raise ValueError(f"{name} must be six numbers, got {len(items)}")
    a, b, c, d, e, f = (_finite(item, name) for item in items)
    return (a, b, c, d, e, f)


# --------------------------------------------------------------------------------------------
# 5.1 Path
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class JointPath:
    """``N >= 2`` joint samples in deg, linear in joint space between neighbours (motion.md 5.1).

    The samples are stored as tuples of floats; anything else, or a non-finite angle, is a
    ``ValueError``.
    """

    samples: tuple[Joints, ...]

    def __post_init__(self) -> None:
        if isinstance(self.samples, (str, bytes)):
            raise ValueError("samples must be a sequence of joint vectors")
        try:
            raw = list(self.samples)
        except TypeError as exc:
            raise ValueError("samples must be a sequence of joint vectors") from exc
        if len(raw) < 2:
            raise ValueError(f"a path needs at least two samples, got {len(raw)}")
        normalised = tuple(_joints(sample, f"sample {i}") for i, sample in enumerate(raw))
        object.__setattr__(self, "samples", normalised)

    @property
    def length(self) -> float:
        """``S = N - 1``, in samples."""
        return float(len(self.samples) - 1)

    def at(self, s: float) -> Joints:
        """The joints in deg at path position ``s`` (clamped to ``[0, S]``)."""
        position = _finite(s, "s")
        samples = self.samples
        last = len(samples) - 1
        if position >= last:
            return samples[last]
        if position <= 0.0:
            return samples[0]
        i = min(math.floor(position), last - 1)
        fraction = position - i
        q0 = samples[i]
        q1 = samples[i + 1]
        a, b, c, d, e, f = (q0[j] + fraction * (q1[j] - q0[j]) for j in range(_JOINT_COUNT))
        return (a, b, c, d, e, f)


# --------------------------------------------------------------------------------------------
# 5.2 Metrics
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PathMetrics:
    """The metrics of motion.md 5.2.

    ``dj_deg[j]``: the largest change of joint ``j`` between neighbouring samples (deg/sample);
    ``d_deg``: the largest of those; ``p_mm``: the largest tool travel of one segment
    (mm/sample); ``c_deg``: the largest second difference of any joint (deg/sample^2).
    """

    dj_deg: Joints
    d_deg: float
    p_mm: float
    c_deg: float


def path_metrics(path: JointPath, *, tool_travel_mm: Sequence[float]) -> PathMetrics:
    """The metrics of ``path`` (motion.md 5.2).

    ``tool_travel_mm`` holds one tool travel per segment, ``N - 1`` values, each finite and at
    least 0 (motion.md 9.3).
    """
    samples = path.samples
    segments = len(samples) - 1
    if isinstance(tool_travel_mm, (str, bytes)):
        raise ValueError("tool_travel_mm must be a sequence of numbers")
    try:
        travel = [_finite(value, "tool_travel_mm") for value in tool_travel_mm]
    except TypeError as exc:
        raise ValueError("tool_travel_mm must be a sequence of numbers") from exc
    if len(travel) != segments:
        raise ValueError(
            f"tool_travel_mm needs {segments} values (one per segment), got {len(travel)}"
        )
    if any(value < 0.0 for value in travel):
        raise ValueError("tool_travel_mm values must be at least 0")
    dj = [0.0] * _JOINT_COUNT
    for i in range(segments):
        q0 = samples[i]
        q1 = samples[i + 1]
        for j in range(_JOINT_COUNT):
            dj[j] = max(dj[j], abs(q1[j] - q0[j]))
    c = 0.0
    for i in range(segments - 1):
        q0 = samples[i]
        q1 = samples[i + 1]
        q2 = samples[i + 2]
        for j in range(_JOINT_COUNT):
            c = max(c, abs(q2[j] - 2.0 * q1[j] + q0[j]))
    for value in (*dj, c):
        if not math.isfinite(value):
            raise ValueError("the path's joint changes are too large to be represented")
    a, b, cc, d, e, f = dj
    return PathMetrics(dj_deg=(a, b, cc, d, e, f), d_deg=max(dj), p_mm=max(travel), c_deg=c)


# --------------------------------------------------------------------------------------------
# 5.3 One speed for the whole path
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PathLimits:
    """The limits of one path's profile (motion.md 5.3).

    ``v_s``, ``a_s``, ``j_s``: speed, acceleration and jerk on ``s`` while running
    (samples/s, /s^2, /s^3); ``a_stop_s``, ``j_stop_s``: the same during a planned stop;
    ``v_lim_deg_s[j]``: joint ``j``'s top speed on this path; ``tool_speed_mm_s``: the path's
    top tool speed.
    """

    v_s: float
    a_s: float
    j_s: float
    a_stop_s: float
    j_stop_s: float
    v_lim_deg_s: Joints
    tool_speed_mm_s: float


def path_limits(
    metrics: PathMetrics,
    *,
    speed_fraction: float,
    joint_caps_deg_s: Joints,
    tool_cap_mm_s: float | None,
    factor: float,
) -> PathLimits:
    """The one speed and the limits for a whole path (motion.md 5.3).

    ``speed_fraction`` (the slider) and ``factor`` (``PLAN_SPEED_FACTOR`` or 1.0) must be in
    (0, 1]; every joint cap and the tool cap must be finite and above 0, all before the fraction
    is applied. ``tool_cap_mm_s`` ``None`` skips the tool term (jog), as does ``P = 0``. Joints
    with ``Dj = 0`` are skipped, and the curvature term is skipped when ``C = 0``.

    Raises ``ValueError`` when ``D < 1e-6``: such a path needs no motion and has no profile.
    """
    f = _positive(speed_fraction, "speed_fraction")
    if f > 1.0:
        raise ValueError(f"speed_fraction must be at most 1, got {f!r}")
    k = _positive(factor, "factor")
    if k > 1.0:
        raise ValueError(f"factor must be at most 1, got {k!r}")
    caps = _joints(joint_caps_deg_s, "joint_caps_deg_s")
    for cap in caps:
        _positive(cap, "joint_caps_deg_s")
    tool_cap = None if tool_cap_mm_s is None else _positive(tool_cap_mm_s, "tool_cap_mm_s")
    dj = _joints(metrics.dj_deg, "metrics.dj_deg")
    d = _finite(metrics.d_deg, "metrics.d_deg")
    p = _finite(metrics.p_mm, "metrics.p_mm")
    c = _finite(metrics.c_deg, "metrics.c_deg")
    if any(value < 0.0 for value in (*dj, d, p, c)):
        raise ValueError("path metrics must be at least 0")
    if d != max(dj):
        raise ValueError("metrics.d_deg must be the largest of metrics.dj_deg")
    if d < MIN_PATH_DEG:
        raise ValueError(f"the path's largest joint change {d!r} deg is below {MIN_PATH_DEG}")

    terms = [f * caps[j] / dj[j] for j in range(_JOINT_COUNT) if dj[j] > 0.0]
    if tool_cap is not None and p > 0.0:
        terms.append(f * tool_cap / p)
    if c > 0.0:
        terms.append(math.sqrt(JOINT_ACC_DEG_S2 / c))
    v_s = k * min(terms)
    va, vb, vc, vd, ve, vf = (v_s * dj[j] for j in range(_JOINT_COUNT))
    limits = PathLimits(
        v_s=v_s,
        a_s=JOINT_ACC_DEG_S2 / d,
        j_s=JOINT_JERK_DEG_S3 / d,
        a_stop_s=STOP_ACC_DEG_S2 / d,
        j_stop_s=STOP_JERK_DEG_S3 / d,
        v_lim_deg_s=(va, vb, vc, vd, ve, vf),
        tool_speed_mm_s=v_s * p,
    )
    for value in (limits.v_s, limits.a_s, limits.j_s, limits.a_stop_s, limits.j_stop_s):
        if not (math.isfinite(value) and value > 0.0):
            raise ValueError("the path's limits are not representable")
    return limits


# --------------------------------------------------------------------------------------------
# 6, 8.1 Jog path
# --------------------------------------------------------------------------------------------


def jog_path(
    measured_deg: Joints, *, joint: int, direction: int, limits: JointLimits
) -> JointPath | None:
    """The path of a joint jog (motion.md 6, 8.1), or ``None`` when the joint is at its limit.

    Two samples: the measured position, and the same with joint ``joint`` (0 to 5) at its soft
    limit in ``direction`` (+1 or -1), every other joint keeping its measured value. ``None``
    when ``backend.safety.limits.jog_goal`` finds less room than ``JOG_MIN_TRAVEL_DEG``
    (``at_limit``).
    """
    measured = _joints(measured_deg, "measured_deg")
    if isinstance(joint, bool) or not isinstance(joint, int) or not 0 <= joint < _JOINT_COUNT:
        raise ValueError(f"joint must be an int from 0 to 5, got {joint!r}")
    if isinstance(direction, bool) or direction not in (1, -1):
        raise ValueError(f"direction must be +1 or -1, got {direction!r}")
    goal = jog_goal(limits, joint, direction, measured[joint])
    if goal is None:
        return None
    goal_deg = _finite(goal, "the jog goal")
    target = list(measured)
    target[joint] = goal_deg
    a, b, c, d, e, f = target
    return JointPath(samples=(measured, (a, b, c, d, e, f)))
