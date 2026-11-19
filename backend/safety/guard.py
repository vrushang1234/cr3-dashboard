"""The last-line guard and the tracking thresholds (motion.md 8.2, 10, 16).

```
window[j] = min(GUARD_CEILING_DEG, GUARD_MARGIN_DEG + GUARD_LAG_S * v_lim[j])      deg
track[j]  = TRACK_MARGIN_DEG + TRACK_LAG_S * v_lim[j]                              deg
```

The guard is independent of the generator: it knows only the measured position, the previous
target sent, the limits and the window fixed when the motion started. For each joint, in order:

1. ``y = clamp(g[j], measured[j] - window[j], measured[j] + window[j])``
2. if ``y`` breaks the limit rule against the previous target sent, ``y`` is moved to the
   nearest allowed angle.

If any joint was changed the result is ``violated`` (the fault ``guard_violation``) and the changed
target is the one sent. So no target it returns is farther than ``window[j]`` from the measured
position, none breaks the limit rule, and, given a step bound, none is farther than it from the
previous target sent.

Pure functions; standard library only; no clock reads. The generator's output is what the guard
distrusts: a non-finite generated angle is a violation and is replaced by the previous target,
clamped and limited like any other. When no target may be sent at all, ``apply_guard`` returns an
**abort** result with no target (``target_deg is None``), the joint and a reason:

- ``measured_not_finite``: a measured angle is not a finite number;
- ``previous_not_finite``: a previous target is not a finite number;
- ``no_allowed_target``: no angle is both inside the window and allowed by the limit rule
  (possible only when the arm is measured farther than the window beyond the previous target,
  outside the allowed range);
- ``step``: the target it would send moves some joint farther from the previous target sent
  than the step bound (BOARD.md ruling 91): ``joint_speed_cap * tick_period * 1.05``
  (``step_bound_deg``), whatever the generator asked for. The first target of a stream is
  compared with the anchor, which the caller passes as the previous target; for that target the
  caller passes the admission's start tolerance plus the step bound (rulings 104(a) and 112(a)),
  since a planned path may start that far from the measured position and the first target is
  one period along it.

The caller then stops the motion with the guard fault and sends nothing. ``ValueError`` is kept
for programming and configuration errors only: a wrong joint count, a window that is not finite
or negative, invalid thresholds.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from backend.safety.limits import (
    JointLimits,
    Joints,
    joints_tuple,
    nearest_allowed,
    step_allowed,
)
from backend.safety.speed import JOINT_SPEED_CEILING_DEG_S

__all__ = [
    "GUARD_ABORT_REASONS",
    "GUARD_CEILING_DEG",
    "STEP_BOUND_FACTOR",
    "GuardResult",
    "Thresholds",
    "apply_guard",
    "guard_window_deg",
    "step_bound_deg",
    "track_window_deg",
]

GUARD_CEILING_DEG: Final[float] = 10.0  # motion.md 2: the guard window never exceeds this
STEP_BOUND_FACTOR: Final[float] = 1.05  # BOARD.md ruling 91

# Bounds of motion.md 16 for the calibrated values.
TRACK_LAG_BOUNDS_S: Final = (0.05, 0.40)
GUARD_LAG_MIN_ABOVE_TRACK_S: Final[float] = 0.05
GUARD_LAG_MAX_S: Final[float] = 0.50

GUARD_ABORT_REASONS: Final = (
    "measured_not_finite",
    "previous_not_finite",
    "no_allowed_target",
    "step",
)
"""The ``reason`` of an abort ``GuardResult``."""

# Representable steps used to pull a clamped value back inside the window after rounding.
_NUDGE_STEPS: Final[int] = 64


def _finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite.")
    return float(value)


@dataclass(frozen=True, slots=True)
class Thresholds:
    """The guard and tracking thresholds in use (motion.md 2, 10, 16).

    Refuses (``ValueError``) non-finite values, margins and a ceiling that are not positive, a
    ceiling above ``GUARD_CEILING_DEG``, ``track_lag_s`` outside 0.05 to 0.40 s and ``guard_lag_s``
    outside ``track_lag_s + 0.05`` to 0.50 s, a ``joint_speed_cap_deg_s`` that is not above 0 and
    at most ``JOINT_SPEED_CEILING_DEG_S``, and any combination whose tracking window is not
    strictly smaller than its guard window at every joint speed from 0 to
    ``joint_speed_cap_deg_s`` (motion.md 10: a growing error must trip the tracking monitor
    before the guard clamps).

    ``joint_speed_cap_deg_s`` is the robot's configured joint speed cap, the fastest any joint is
    ever commanded (BOARD.md ruling 61, amending ruling 44). It takes part in validation only. Its
    default is the 36 deg/s ceiling, the strictest check, so a plain ``Thresholds()`` is valid for
    every cap; the server passes the configured cap.
    """

    guard_margin_deg: float = 2.0
    guard_lag_s: float = 0.30
    guard_ceiling_deg: float = 10.0
    track_margin_deg: float = 1.0
    track_lag_s: float = 0.20
    joint_speed_cap_deg_s: float = JOINT_SPEED_CEILING_DEG_S

    def __post_init__(self) -> None:
        guard_margin = _finite("guard_margin_deg", self.guard_margin_deg)
        guard_lag = _finite("guard_lag_s", self.guard_lag_s)
        ceiling = _finite("guard_ceiling_deg", self.guard_ceiling_deg)
        track_margin = _finite("track_margin_deg", self.track_margin_deg)
        track_lag = _finite("track_lag_s", self.track_lag_s)
        cap = _finite("joint_speed_cap_deg_s", self.joint_speed_cap_deg_s)
        if not 0.0 < cap <= JOINT_SPEED_CEILING_DEG_S:
            raise ValueError(
                f"joint_speed_cap_deg_s must be above 0 and at most {JOINT_SPEED_CEILING_DEG_S:g} "
                "deg/s."
            )
        if guard_margin <= 0.0 or track_margin <= 0.0:
            raise ValueError("The guard and tracking margins must be positive angles.")
        if not 0.0 < ceiling <= GUARD_CEILING_DEG:
            raise ValueError(
                f"guard_ceiling_deg must be above 0 and at most {GUARD_CEILING_DEG} deg."
            )
        low, high = TRACK_LAG_BOUNDS_S
        if not low <= track_lag <= high:
            raise ValueError(f"track_lag_s must be from {low} to {high} s.")
        if not track_lag + GUARD_LAG_MIN_ABOVE_TRACK_S <= guard_lag <= GUARD_LAG_MAX_S:
            raise ValueError(
                f"guard_lag_s must be from track_lag_s + {GUARD_LAG_MIN_ABOVE_TRACK_S} "
                f"to {GUARD_LAG_MAX_S} s."
            )
        # track(v) is linear and window(v) = min(ceiling, linear) is concave, so their difference
        # is convex in v and largest at an end of the range: checking both ends covers every speed.
        for speed in (0.0, cap):
            track = track_margin + track_lag * speed
            window = min(ceiling, guard_margin + guard_lag * speed)
            if not track < window:
                raise ValueError(
                    f"These thresholds give a tracking window of {track:g} deg against a guard "
                    f"window of {window:g} deg at {speed:g} deg/s. The tracking window must be "
                    f"smaller than the guard window at every speed up to the joint speed cap of "
                    f"{cap:g} deg/s."
                )


def _speeds(v_lim_deg_s: Sequence[float]) -> Joints:
    speeds = joints_tuple("v_lim_deg_s", v_lim_deg_s)
    if not all(math.isfinite(v) and v >= 0.0 for v in speeds):
        raise ValueError("v_lim_deg_s must hold finite, non-negative speeds.")
    return speeds


def guard_window_deg(v_lim_deg_s: Joints, thresholds: Thresholds) -> Joints:
    """``window[j] = min(ceiling, guard_margin + guard_lag * v_lim[j])``, deg."""
    out = tuple(
        min(thresholds.guard_ceiling_deg, thresholds.guard_margin_deg + thresholds.guard_lag_s * v)
        for v in _speeds(v_lim_deg_s)
    )
    return (out[0], out[1], out[2], out[3], out[4], out[5])


def track_window_deg(v_lim_deg_s: Joints, thresholds: Thresholds) -> Joints:
    """``track[j] = track_margin + track_lag * v_lim[j]``, deg (no ceiling)."""
    out = tuple(
        thresholds.track_margin_deg + thresholds.track_lag_s * v for v in _speeds(v_lim_deg_s)
    )
    return (out[0], out[1], out[2], out[3], out[4], out[5])


@dataclass(frozen=True, slots=True)
class GuardResult:
    """What the guard allows to be sent, and whether it had to change the generator's target.

    Either a target (``abort`` false, ``target_deg`` set) or an abort (``abort`` true,
    ``target_deg`` ``None``, ``joint`` and ``reason`` set): an abort has nothing that could be
    sent by accident. ``ValueError`` for any other combination.
    """

    target_deg: Joints | None  # what may be sent; None exactly when abort
    violated: bool
    joint: int | None  # the first joint changed (0 to 5), or the joint that forced the abort
    excess_deg: float  # how far the generator's value was outside (largest over the joints)
    abort: bool = False  # nothing may be sent: stop the motion with the guard fault
    reason: str | None = None  # one of GUARD_ABORT_REASONS when abort

    def __post_init__(self) -> None:
        if self.abort:
            if self.target_deg is not None or self.joint is None or self.reason is None:
                raise ValueError("An abort result has no target and names a joint and a reason.")
            if self.reason not in GUARD_ABORT_REASONS or not self.violated:
                raise ValueError("An abort result is a violation with a known reason.")
        elif self.target_deg is None or self.reason is not None:
            raise ValueError("A result that is not an abort has a target and no reason.")


def _abort(joint: int, reason: str, excess_deg: float = math.inf) -> GuardResult:
    return GuardResult(
        target_deg=None,
        violated=True,
        joint=joint,
        excess_deg=excess_deg,
        abort=True,
        reason=reason,
    )


def step_bound_deg(joint_speed_cap_deg_s: float, tick_period_s: float) -> float:
    """BOARD.md ruling 91: the largest change of any joint between two consecutive targets,
    ``joint_speed_cap * tick_period * STEP_BOUND_FACTOR``, deg.

    ``joint_speed_cap_deg_s`` is the robot's configured joint speed cap (``Thresholds``).
    ``ValueError`` for a cap or a period that is not a positive finite number.
    """
    cap = _finite("joint_speed_cap_deg_s", joint_speed_cap_deg_s)
    period = _finite("tick_period_s", tick_period_s)
    if cap <= 0.0 or period <= 0.0:
        raise ValueError("The joint speed cap and the tick period must be positive.")
    return cap * period * STEP_BOUND_FACTOR


def _in_window(value: float, centre: float, half_width: float) -> bool:
    return centre - half_width <= value <= centre + half_width and abs(value - centre) <= half_width


def _clamp_to_window(value: float, centre: float, half_width: float) -> float:
    """``clamp(value, centre - w, centre + w)``, pulled inward if rounding left it just outside."""
    y = min(max(value, centre - half_width), centre + half_width)
    for _ in range(_NUDGE_STEPS):
        if _in_window(y, centre, half_width):
            return y
        y = math.nextafter(y, centre)
    return centre


def apply_guard(
    generated_deg: Joints,
    *,
    measured_deg: Joints,
    previous_sent_deg: Joints,
    window_deg: Joints,
    limits: JointLimits,
    step_max_deg: float | None = None,
) -> GuardResult:
    """The last-line guard of motion.md 8.2.

    ``window_deg`` is ``guard_window_deg`` of the motion; each entry is also capped at
    ``GUARD_CEILING_DEG`` here. Returns either a target inside the window of ``measured_deg`` that
    obeys the limit rule against ``previous_sent_deg`` (``violated`` false exactly when the
    generated target already did), or an abort result with no target (see the module docstring).

    ``step_max_deg`` is the step bound of BOARD.md ruling 91 (``step_bound_deg``): a target that
    would move any joint farther than this from ``previous_sent_deg`` is never returned; the
    result is then the abort ``step`` for the first such joint, with ``excess_deg`` the amount
    by which the step exceeds the bound. ``None`` applies no step bound (the motion loop always
    passes one: for the first target of a stream the admission's start tolerance plus the step
    bound, rulings 104(a) and 112(a); for every later target the step bound).

    Never raises for any value of the three positions; ``ValueError`` only for a wrong joint
    count, an invalid window or an invalid step bound.
    """
    generated = joints_tuple("generated_deg", generated_deg)
    measured = joints_tuple("measured_deg", measured_deg)
    previous = joints_tuple("previous_sent_deg", previous_sent_deg)
    window = joints_tuple("window_deg", window_deg)
    if not all(math.isfinite(w) and w >= 0.0 for w in window):
        raise ValueError("The guard window must hold finite, non-negative angles.")
    if step_max_deg is not None and not (
        isinstance(step_max_deg, (int, float))
        and not isinstance(step_max_deg, bool)
        and math.isfinite(step_max_deg)
        and step_max_deg > 0.0
    ):
        raise ValueError("The step bound must be a positive, finite angle.")
    for joint in range(len(measured)):
        if not math.isfinite(measured[joint]):
            return _abort(joint, "measured_not_finite")
        if not math.isfinite(previous[joint]):
            return _abort(joint, "previous_not_finite")

    targets: list[float] = []
    first_changed: int | None = None
    excess = 0.0
    for joint in range(len(generated)):
        g = generated[joint]
        y = _guard_joint(
            limits,
            joint,
            g,
            measured[joint],
            previous[joint],
            min(window[joint], GUARD_CEILING_DEG),
        )
        if y is None:
            return _abort(joint, "no_allowed_target")
        if step_max_deg is not None:
            step = abs(y - previous[joint])
            if not step <= step_max_deg:
                return _abort(joint, "step", step - step_max_deg)
        if not math.isfinite(g) or y != g:
            if first_changed is None:
                first_changed = joint
            excess = max(excess, math.inf if not math.isfinite(g) else abs(g - y))
        targets.append(y)

    return GuardResult(
        target_deg=(targets[0], targets[1], targets[2], targets[3], targets[4], targets[5]),
        violated=first_changed is not None,
        joint=first_changed,
        excess_deg=excess,
    )


def _guard_joint(
    limits: JointLimits, joint: int, generated: float, measured: float, previous: float, w: float
) -> float | None:
    """The guarded target of one joint; ``None`` when no angle is both in the window and allowed.

    ``measured`` and ``previous`` are finite here.
    """
    # Step 1: into the window. A generated value that is not finite (NaN or an infinity) is
    # replaced by the previous target: the arm is asked to keep going where it was already sent.
    # An infinity must not be clamped to the window's edge, which would be the largest step.
    source = generated if math.isfinite(generated) else previous
    y = _clamp_to_window(source, measured, w)
    if step_allowed(limits, joint, previous, y):
        return y
    # Step 2: the nearest angle the limit rule allows. It stays inside the window whenever the
    # window and the allowed range overlap.
    y = nearest_allowed(limits, joint, previous, y)
    if _in_window(y, measured, w) and step_allowed(limits, joint, previous, y):
        return y
    y = _clamp_to_window(y, measured, w)
    if step_allowed(limits, joint, previous, y):
        return y
    if _in_window(previous, measured, w):
        return previous  # always allowed after itself; reached only through rounding
    return None
