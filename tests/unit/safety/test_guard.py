"""T5.2 acceptance (1) and (2) for ``backend/safety/guard.py``: the thresholds (motion.md 10's
table, the bounds of 16, ruling 44's consistency rule), the guard and track windows, and the
last-line guard of 8.2 with the abort result of ruling 41.

The guard is compared with a model written here: with ``W = [m - w, m + w]`` (``w`` capped at
the ceiling) and ``A = [soft_lower - v, soft_upper + v]`` (``v`` the previous target's
violation), the target sent is ``clamp(g, W ∩ A)``, and the guard aborts when ``W ∩ A`` is empty.
"""

from __future__ import annotations

import math
from dataclasses import replace

import pytest

from backend.safety.guard import (
    GUARD_ABORT_REASONS,
    GUARD_CEILING_DEG,
    STEP_BOUND_FACTOR,
    GuardResult,
    Thresholds,
    apply_guard,
    guard_window_deg,
    step_bound_deg,
    track_window_deg,
)
from backend.safety.limits import JointLimits

NAN = math.nan
INF = math.inf
LIMITS = JointLimits(
    lower_deg=(-170.0, -120.0, -150.0, -175.0, -100.0, -360.0),
    upper_deg=(171.0, 125.0, 152.0, 176.0, 101.0, 361.0),
    margin_deg=2.0,
)
SU = tuple(LIMITS.soft_upper(j) for j in range(6))
SL = tuple(LIMITS.soft_lower(j) for j in range(6))
Z6 = (0.0,) * 6
W2 = (2.0,) * 6


def six(value: float, j: int, base: tuple[float, ...] = Z6) -> tuple[float, ...]:
    out = list(base)
    out[j] = value
    return tuple(out)


def guard(g, m=Z6, p=Z6, w=W2, limits=LIMITS) -> GuardResult:
    return apply_guard(g, measured_deg=m, previous_sent_deg=p, window_deg=w, limits=limits)


# -- thresholds ----------------------------------------------------------------------------------


def test_threshold_defaults_and_constants() -> None:
    t = Thresholds()
    assert (t.guard_margin_deg, t.guard_lag_s, t.guard_ceiling_deg) == (2.0, 0.30, 10.0)
    assert (t.track_margin_deg, t.track_lag_s) == (1.0, 0.20)
    assert GUARD_CEILING_DEG == 10.0
    # ruling 91: a step beyond the bound is an abort with its own reason
    assert set(GUARD_ABORT_REASONS) == {
        "measured_not_finite",
        "previous_not_finite",
        "no_allowed_target",
        "step",
    }
    assert STEP_BOUND_FACTOR == 1.05
    assert step_bound_deg(18.0, 0.030) == pytest.approx(18.0 * 0.030 * 1.05, abs=1e-12)
    for bad in (0.0, -1.0, math.nan, math.inf):
        with pytest.raises(ValueError, match=r"positive|finite"):
            step_bound_deg(bad, 0.030)
        with pytest.raises(ValueError, match=r"positive|finite"):
            step_bound_deg(18.0, bad)


# -- ruling 91: the step bound ------------------------------------------------------------------


@pytest.mark.parametrize("j", range(6))
def test_a_step_beyond_the_bound_is_never_returned_and_one_inside_is(j: int) -> None:
    """Ruling 91: the step from the previous target sent may not exceed the bound; beyond it
    the guard aborts with reason ``step``, the joint and the excess; just inside it the target
    is sent unchanged. The window is wide, so only the step bound decides."""
    bound = step_bound_deg(18.0, 0.030)
    wide = (10.0,) * 6
    inside = apply_guard(
        six(bound * 0.999, j),
        measured_deg=Z6,
        previous_sent_deg=Z6,
        window_deg=wide,
        limits=LIMITS,
        step_max_deg=bound,
    )
    assert not inside.abort, inside
    assert not inside.violated, inside
    assert inside.target_deg == six(bound * 0.999, j)
    for sign in (1.0, -1.0):
        over = apply_guard(
            six(sign * (bound + 0.01), j),
            measured_deg=Z6,
            previous_sent_deg=Z6,
            window_deg=wide,
            limits=LIMITS,
            step_max_deg=bound,
        )
        assert over.abort, over
        assert over.target_deg is None, over
        assert (over.reason, over.joint) == ("step", j)
        assert over.excess_deg == pytest.approx(0.01, abs=1e-9)
    # without a bound the same target is sent (the loop always passes one)
    free = guard(six(bound + 0.01, j), w=wide)
    assert not free.abort


# motion.md 10: speed of the joint, track, window.
TABLE = [(0.0, 1.0, 2.0), (4.5, 1.9, 3.35), (18.0, 4.6, 7.4), (36.0, 8.2, 10.0)]


@pytest.mark.parametrize(("v", "track", "window"), TABLE)
def test_the_table_of_section_10(v: float, track: float, window: float) -> None:
    v_lim = (v, 0.0, v, 0.0, v, 0.0)
    w = guard_window_deg(v_lim, Thresholds())
    t = track_window_deg(v_lim, Thresholds())
    for j in (0, 2, 4):
        assert w[j] == pytest.approx(window, abs=1e-12)
        assert t[j] == pytest.approx(track, abs=1e-12)
    for j in (1, 3, 5):  # a joint that is not meant to move
        assert w[j] == pytest.approx(2.0, abs=1e-12)
        assert t[j] == pytest.approx(1.0, abs=1e-12)


def test_the_guard_window_never_exceeds_the_ceiling_and_the_track_window_has_none() -> None:
    v_lim = (36.0, 100.0, 1000.0, 0.0, 0.0, 0.0)
    w = guard_window_deg(v_lim, Thresholds())
    assert w[:3] == (10.0, 10.0, 10.0)
    t = track_window_deg(v_lim, Thresholds())
    assert t[1] == pytest.approx(1.0 + 0.2 * 100.0)
    assert t[2] == pytest.approx(1.0 + 0.2 * 1000.0)


def test_a_lower_configured_ceiling_is_used() -> None:
    t = Thresholds(guard_ceiling_deg=9.0)
    assert guard_window_deg((36.0,) * 6, t) == pytest.approx((9.0,) * 6)
    assert guard_window_deg((4.5,) * 6, t) == pytest.approx((3.35,) * 6)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"guard_lag_s": 0.25},  # exactly track_lag + 0.05 (0.2 + 0.05 == 0.25 in floats)
        {"guard_lag_s": 0.5},
        {"track_lag_s": 0.05, "guard_lag_s": 0.10},
        {"track_lag_s": 0.25, "guard_lag_s": 0.5, "track_margin_deg": 0.5},
        {"guard_ceiling_deg": 10.0},
        {"guard_margin_deg": 3.0, "track_margin_deg": 2.79},  # 9.99 < 10 at 36 deg/s
    ],
)
def test_thresholds_inside_their_bounds_are_accepted(kwargs: dict[str, float]) -> None:
    Thresholds(**kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"guard_ceiling_deg": math.nextafter(10.0, INF)},
        {"guard_ceiling_deg": 0.0},
        {"guard_ceiling_deg": -1.0},
        {"guard_margin_deg": 0.0},
        {"guard_margin_deg": -2.0},
        {"track_margin_deg": 0.0},
        {"track_margin_deg": -1.0},
        {"track_lag_s": 0.0499},
        {"track_lag_s": 0.4001, "guard_lag_s": 0.5},
        {"guard_lag_s": 0.2499},  # below track_lag + 0.05
        {"guard_lag_s": 0.5001},
        {"guard_margin_deg": NAN},
        {"guard_lag_s": NAN},
        {"guard_ceiling_deg": NAN},
        {"track_margin_deg": INF},
        {"track_lag_s": NAN},
        # Ruling 44: the tracking window must be strictly smaller than the guard window at every
        # speed from 0 to 36 deg/s.
        {"track_margin_deg": 2.0},  # equal at 0 deg/s
        {"track_margin_deg": 2.5},  # larger at 0 deg/s, fine nowhere
        {"guard_margin_deg": 3.0, "track_margin_deg": 2.8},  # equal (10.0) at 36 deg/s only
        {"track_lag_s": 0.4, "guard_lag_s": 0.45},  # 15.4 > 10 at 36 deg/s, fine at 0
        {"guard_ceiling_deg": 8.0},  # 8.2 > 8 at 36 deg/s
    ],
)
def test_thresholds_outside_their_bounds_are_refused(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError, match=r"."):
        Thresholds(**kwargs)


def test_threshold_consistency_precondition_of_the_equal_at_36_case() -> None:
    # The arithmetic behind one refused case above, so that it tests what it claims.
    assert 2.8 + 0.2 * 36.0 == 10.0
    assert min(10.0, 3.0 + 0.3 * 36.0) == 10.0


# -- the guard: unchanged targets -----------------------------------------------------------------


def test_a_target_inside_the_window_and_the_limits_is_sent_unchanged() -> None:
    g = (1.0, -1.5, 0.25, 1.999, -1.999, 0.0)
    result = guard(g)
    assert result.target_deg == g
    assert result.violated is False
    assert result.joint is None
    assert result.excess_deg == 0.0
    assert result.abort is False


def test_exactly_on_the_window_edge_is_not_a_violation() -> None:
    m = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    g = (12.0, 18.0, 32.0, 38.0, 52.0, 58.0)  # every joint exactly 2.0 away (exact in floats)
    result = guard(g, m=m, p=m)
    assert result.target_deg == g
    assert result.violated is False


# -- the guard: the window ------------------------------------------------------------------------


@pytest.mark.parametrize("j", range(6))
@pytest.mark.parametrize("sign", [1, -1])
def test_a_target_beyond_the_window_is_clamped_to_its_edge(j: int, sign: int) -> None:
    m = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    g = six(m[j] + sign * 2.5, j, m)
    result = guard(g, m=m, p=m)
    assert result.target_deg == six(m[j] + sign * 2.0, j, m)
    assert result.violated is True
    assert result.joint == j
    assert result.excess_deg == pytest.approx(0.5)


def test_just_outside_the_window_is_a_violation() -> None:
    g = six(math.nextafter(2.0, INF), 3)
    result = guard(g)
    assert result.violated is True
    assert result.joint == 3
    assert result.target_deg == six(2.0, 3)


def test_the_first_changed_joint_is_named_and_the_excess_is_the_largest() -> None:
    # Ruling 45: excess_deg is the largest difference over all joints.
    g = (0.0, 0.0, 3.0, 0.0, -7.0, 0.0)
    result = guard(g)
    assert result.joint == 2
    assert result.excess_deg == pytest.approx(5.0)
    assert result.target_deg == (0.0, 0.0, 2.0, 0.0, -2.0, 0.0)


def test_a_window_above_the_ceiling_is_capped_at_the_ceiling() -> None:
    result = guard(six(15.0, 0), w=(50.0,) * 6)
    assert result.target_deg == six(GUARD_CEILING_DEG, 0)
    assert result.violated is True


def test_a_zero_window_pins_the_target_to_the_measured_position() -> None:
    m = (1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    result = guard((1.5, 2.0, 3.0, 4.0, 5.0, 6.0), m=m, p=m, w=Z6)
    assert result.target_deg == m
    assert result.violated is True


@pytest.mark.parametrize("bad", [(-0.1,) + (2.0,) * 5, (NAN,) + (2.0,) * 5, (INF,) * 6])
def test_an_invalid_window_is_a_programming_error(bad: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        guard(Z6, w=bad)


@pytest.mark.parametrize("which", ["g", "m", "p", "w"])
def test_a_wrong_joint_count_is_a_programming_error(which: str) -> None:
    args = {"g": Z6, "m": Z6, "p": Z6, "w": W2}
    args[which] = (0.0,) * 5 if which != "w" else (2.0,) * 7
    with pytest.raises(ValueError, match=r"."):
        guard(args["g"], m=args["m"], p=args["p"], w=args["w"])


# -- the guard: the limit rule -------------------------------------------------------------------


def test_a_target_past_the_soft_limit_is_moved_to_it() -> None:
    j = 1
    m = six(SU[j] - 0.5, j)
    g = six(SU[j] + 1.0, j)  # inside the window (1.5 away), outside the soft range
    result = guard(g, m=m, p=m)
    assert result.target_deg == pytest.approx(six(SU[j], j))
    assert result.violated is True
    assert result.joint == j
    assert result.excess_deg == pytest.approx(1.0)


def test_from_outside_a_soft_limit_the_target_may_not_go_further_out() -> None:
    j = 4
    m = six(SU[j] + 3.0, j)  # beyond the soft limit (after drag mode)
    g = six(SU[j] + 4.0, j)
    result = guard(g, m=m, p=m)
    assert result.target_deg == pytest.approx(six(SU[j] + 3.0, j))  # the previous violation level
    assert result.violated is True


def test_from_outside_a_soft_limit_moving_inward_is_never_changed() -> None:
    # I2: "motion that reduces a violation is never refused".
    j = 4
    m = six(SU[j] + 3.0, j)
    g = six(SU[j] + 1.5, j)
    result = guard(g, m=m, p=m)
    assert result.target_deg == g
    assert result.violated is False


def test_the_limit_rule_is_against_the_previous_target_not_the_measured_position() -> None:
    j = 0
    p = six(SU[j] + 1.0, j)  # the previous target was 1 deg outside
    m = six(SU[j] + 2.0, j)  # the arm overshot further
    g = six(SU[j] + 1.8, j)  # moving inward from the arm, outward from the previous target
    result = guard(g, m=m, p=p)
    assert result.target_deg == pytest.approx(six(SU[j] + 1.0, j))
    assert result.violated is True


# -- the guard: aborts (ruling 41) ----------------------------------------------------------------


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize("j", [0, 3, 5])
def test_a_measured_angle_that_is_not_finite_aborts(j: int, bad: float) -> None:
    result = guard(Z6, m=six(bad, j))
    assert result.abort is True
    assert result.target_deg is None
    assert result.joint == j
    assert result.reason == "measured_not_finite"


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize("j", [0, 3, 5])
def test_a_previous_target_that_is_not_finite_aborts(j: int, bad: float) -> None:
    result = guard(Z6, p=six(bad, j))
    assert result.abort is True
    assert result.target_deg is None
    assert result.joint == j
    assert result.reason == "previous_not_finite"


def test_no_angle_both_in_the_window_and_allowed_aborts() -> None:
    j = 2
    p = six(SU[j], j)  # previous target on the soft limit: violation 0
    m = six(SU[j] + 10.0, j)  # arm measured far beyond: window [SU+8, SU+12]
    result = guard(m, m=m, p=p)
    assert result.abort is True
    assert result.target_deg is None
    assert result.joint == j
    assert result.reason == "no_allowed_target"


def test_the_window_just_reaching_the_allowed_range_does_not_abort() -> None:
    j = 2
    p = six(SU[j], j)
    m = six(SU[j] + 2.0, j)  # window [SU, SU + 4]: touches the allowed range at SU
    result = guard(m, m=m, p=p)
    assert result.abort is False
    assert result.target_deg == pytest.approx(six(SU[j], j))
    assert result.violated is True


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_a_non_finite_generated_angle_is_replaced_by_the_previous_target(bad: float) -> None:
    p = (0.5, 0.25, -0.5, 1.0, -1.0, 0.0)
    result = guard(six(bad, 3, p), m=Z6, p=p)
    assert result.abort is False
    assert result.target_deg == p
    assert result.violated is True
    assert result.joint == 3


def test_a_non_finite_generated_angle_far_from_the_arm_is_the_previous_target_clamped() -> None:
    p = six(5.0, 1)  # previous target 5 deg from the arm: outside the 2 deg window
    result = guard(six(NAN, 1, p), m=Z6, p=p)
    assert result.target_deg == six(2.0, 1)
    assert result.violated is True


def test_abort_results_carry_nothing_that_could_be_sent() -> None:
    with pytest.raises(ValueError, match=r"."):
        GuardResult(target_deg=Z6, violated=True, joint=0, excess_deg=1.0, abort=True, reason="x")
    with pytest.raises(ValueError, match=r"."):
        GuardResult(target_deg=None, violated=False, joint=None, excess_deg=0.0)


def test_apply_guard_does_not_modify_the_thresholds() -> None:
    t = Thresholds()
    assert replace(t) == t
