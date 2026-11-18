"""T5.3 acceptance (1) for ``backend/control/path.py``: the path of motion.md 5.1, the metrics of
5.2, ``path_limits`` equal to 5.3 for literal cases (each term binding in turn, skipped terms,
``D < 1e-6``; ruling 40), and the jog path of 6 and 8.1."""

from __future__ import annotations

import math

import pytest

from backend.control.path import (
    JOINT_ACC_DEG_S2,
    JOINT_JERK_DEG_S3,
    MIN_PATH_DEG,
    STOP_ACC_DEG_S2,
    STOP_JERK_DEG_S3,
    JointPath,
    PathMetrics,
    jog_path,
    path_limits,
    path_metrics,
)
from backend.safety.limits import JointLimits

NAN = math.nan
INF = math.inf
Z6 = (0.0,) * 6
CAPS18 = (18.0,) * 6

LIMITS = JointLimits(
    lower_deg=(-170.0, -120.0, -150.0, -175.0, -100.0, -360.0),
    upper_deg=(171.0, 125.0, 152.0, 176.0, 101.0, 361.0),
    margin_deg=2.0,
)


def test_constants() -> None:
    assert JOINT_ACC_DEG_S2 == 90.0
    assert JOINT_JERK_DEG_S3 == 900.0
    assert STOP_ACC_DEG_S2 == 180.0
    assert STOP_JERK_DEG_S3 == 1800.0
    assert MIN_PATH_DEG == 1e-6


# -- JointPath -------------------------------------------------------------------------------------

Q0 = (0.0, 10.0, -20.0, 30.0, 0.0, 5.0)
Q1 = (2.0, 9.0, -20.0, 30.5, 0.0, 5.0)
Q2 = (3.0, 7.0, -18.0, 30.5, 1.0, 5.0)
PATH = JointPath(samples=(Q0, Q1, Q2))


def lerp(a: tuple[float, ...], b: tuple[float, ...], t: float) -> tuple[float, ...]:
    return tuple(x + t * (y - x) for x, y in zip(a, b, strict=True))


def test_length_is_n_minus_one() -> None:
    assert PATH.length == 2.0
    assert JointPath(samples=(Q0, Q1)).length == 1.0
    assert JointPath(samples=(Q0,) * 7).length == 6.0


def test_at_the_samples_returns_the_samples() -> None:
    assert PATH.at(0.0) == Q0
    assert PATH.at(1.0) == pytest.approx(Q1, abs=1e-12)
    assert PATH.at(2.0) == Q2  # q(s) = q_{N-1} for s >= S, exactly


@pytest.mark.parametrize("s", [0.25, 0.5, 0.999])
def test_at_interpolates_linearly_in_the_first_segment(s: float) -> None:
    assert PATH.at(s) == pytest.approx(lerp(Q0, Q1, s), abs=1e-12)


@pytest.mark.parametrize("s", [1.0, 1.25, 1.5, 1.9999])
def test_at_interpolates_linearly_in_the_last_segment(s: float) -> None:
    assert PATH.at(s) == pytest.approx(lerp(Q1, Q2, s - 1.0), abs=1e-12)


@pytest.mark.parametrize(("s", "expected"), [(-1.0, Q0), (-1e-12, Q0), (2.5, Q2), (1e9, Q2)])
def test_at_clamps_s(s: float, expected: tuple[float, ...]) -> None:
    assert PATH.at(s) == expected


@pytest.mark.parametrize("s", [NAN, INF, -INF])
def test_at_refuses_a_non_finite_s(s: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        PATH.at(s)


@pytest.mark.parametrize(
    "samples",
    [
        (),
        (Q0,),
        (Q0, Q1[:5]),
        (Q0, (*Q1, 1.0)),
        (Q0, (NAN, *Q1[1:])),
        (Q0, (*Q1[:5], INF)),
        ((-INF, *Q0[1:]), Q1),
    ],
)
def test_malformed_paths_are_refused(samples: tuple[tuple[float, ...], ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        JointPath(samples=samples)  # type: ignore[arg-type]


def test_samples_are_stored_as_floats() -> None:
    path = JointPath(samples=((0, 1, 2, 3, 4, 5), (1, 1, 2, 3, 4, 5)))  # type: ignore[arg-type]
    assert all(isinstance(x, float) for q in path.samples for x in q)
    assert isinstance(path.samples, tuple)
    assert all(isinstance(q, tuple) for q in path.samples)


# -- metrics ---------------------------------------------------------------------------------------


def test_metrics_literal() -> None:
    # d per segment: seg0 (2, 1, 0, 0.5, 0, 0), seg1 (1, 2, 2, 0, 1, 0)
    # c (one second difference): (1-2, -2+1, 2-0, 0-0.5, 1-0, 0) -> abs (1, 1, 2, 0.5, 1, 0)
    m = path_metrics(PATH, tool_travel_mm=(3.0, 7.5))
    assert m.dj_deg == pytest.approx((2.0, 2.0, 2.0, 0.5, 1.0, 0.0))
    assert m.d_deg == pytest.approx(2.0)
    assert m.p_mm == pytest.approx(7.5)
    assert m.c_deg == pytest.approx(2.0)


def test_the_second_difference_is_the_largest_over_all_joints_and_samples() -> None:
    path = JointPath(
        samples=(Z6, (1.0, 0, 0, 0, 0, 0), (1.0, 0, 0, 0, 0, 0), (1.0, 0, 0, 0, 0, 3.0))
    )
    m = path_metrics(path, tool_travel_mm=(1.0, 0.0, 2.0))
    # c: [ (0-2*1+... ) ] joint0: |1 - 2 + 0| = 1, |1 - 2 + 1| = 0; joint5: 0, |3 - 0 + 0| = 3
    assert m.c_deg == pytest.approx(3.0)
    assert m.dj_deg == pytest.approx((1.0, 0, 0, 0, 0, 3.0))
    assert m.p_mm == 2.0


def test_a_two_sample_path_has_no_curvature() -> None:
    m = path_metrics(JointPath(samples=(Z6, Q1)), tool_travel_mm=(4.0,))
    assert m.c_deg == 0.0
    assert m.d_deg == pytest.approx(30.5)


@pytest.mark.parametrize(
    "travel",
    [(), (3.0,), (3.0, 4.0, 5.0), (3.0, -0.1), (3.0, NAN), (INF, 1.0)],
)
def test_metrics_need_one_finite_non_negative_travel_per_segment(
    travel: tuple[float, ...],
) -> None:
    with pytest.raises(ValueError, match=r"."):
        path_metrics(PATH, tool_travel_mm=travel)


# -- path_limits (motion.md 5.3) -------------------------------------------------------------------


def metrics(dj: tuple[float, ...], p: float = 0.0, c: float = 0.0) -> PathMetrics:
    return PathMetrics(dj_deg=dj, d_deg=max(dj), p_mm=p, c_deg=c)  # type: ignore[arg-type]


def check_derived(limits, d: float, v_s: float, dj: tuple[float, ...], p: float) -> None:
    assert limits.v_s == pytest.approx(v_s, rel=1e-12)
    assert limits.a_s == pytest.approx(JOINT_ACC_DEG_S2 / d, rel=1e-12)
    assert limits.j_s == pytest.approx(JOINT_JERK_DEG_S3 / d, rel=1e-12)
    assert limits.a_stop_s == pytest.approx(STOP_ACC_DEG_S2 / d, rel=1e-12)
    assert limits.j_stop_s == pytest.approx(STOP_JERK_DEG_S3 / d, rel=1e-12)
    assert limits.v_lim_deg_s == pytest.approx(tuple(v_s * x for x in dj), rel=1e-12)
    assert limits.tool_speed_mm_s == pytest.approx(v_s * p, rel=1e-12)


def test_jog_limits_with_the_tool_term_skipped() -> None:
    dj = (40.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    caps = (14.94, 14.94, 18.0, 18.0, 18.0, 18.0)
    lim = path_limits(
        metrics(dj, p=1e9),
        speed_fraction=0.25,
        joint_caps_deg_s=caps,
        tool_cap_mm_s=None,
        factor=1.0,
    )
    v_s = 0.25 * 14.94 / 40.0
    check_derived(lim, 40.0, v_s, dj, 1e9)
    assert lim.v_lim_deg_s[0] == pytest.approx(0.25 * 14.94)


def test_the_joint_term_binds_on_the_slowest_joint_and_zero_joints_are_skipped() -> None:
    dj = (2.0, 1.0, 0.5, 0.0, 0.0, 0.0)
    caps = (18.0, 4.0, 18.0, 18.0, 18.0, 18.0)  # joint 1: 0.5 * 4 / 1 = 2.0 is the smallest
    lim = path_limits(
        metrics(dj, p=3.0, c=0.1),
        speed_fraction=0.5,
        joint_caps_deg_s=caps,
        tool_cap_mm_s=250.0,
        factor=0.95,
    )
    check_derived(lim, 2.0, 0.95 * 2.0, dj, 3.0)


def test_the_tool_term_binds() -> None:
    dj = (2.0, 1.0, 0.5, 0.0, 0.0, 0.0)
    # joint term 0.5 * 18 / 2 = 4.5; tool 0.5 * 250 / 30 = 4.1667; curvature sqrt(90/0.1) = 30
    lim = path_limits(
        metrics(dj, p=30.0, c=0.1),
        speed_fraction=0.5,
        joint_caps_deg_s=CAPS18,
        tool_cap_mm_s=250.0,
        factor=0.95,
    )
    check_derived(lim, 2.0, 0.95 * 0.5 * 250.0 / 30.0, dj, 30.0)
    assert lim.tool_speed_mm_s <= 0.5 * 250.0


def test_the_curvature_term_binds() -> None:
    dj = (2.0, 1.0, 0.5, 0.0, 0.0, 0.0)
    # curvature sqrt(90 / 10) = 3 < joint 4.5 and tool 41.7
    lim = path_limits(
        metrics(dj, p=3.0, c=10.0),
        speed_fraction=0.5,
        joint_caps_deg_s=CAPS18,
        tool_cap_mm_s=250.0,
        factor=0.95,
    )
    check_derived(lim, 2.0, 0.95 * 3.0, dj, 3.0)


def test_zero_tool_travel_skips_the_tool_term() -> None:
    dj = (1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    lim = path_limits(
        metrics(dj, p=0.0),
        speed_fraction=1.0,
        joint_caps_deg_s=CAPS18,
        tool_cap_mm_s=250.0,
        factor=1.0,
    )
    check_derived(lim, 1.0, 18.0, dj, 0.0)


def test_the_factor_scales_the_one_speed_and_everything_derived_from_it() -> None:
    dj = (1.0, 0.5, 0.0, 0.0, 0.0, 0.0)
    one = path_limits(
        metrics(dj), speed_fraction=1.0, joint_caps_deg_s=CAPS18, tool_cap_mm_s=250.0, factor=1.0
    )
    k = path_limits(
        metrics(dj), speed_fraction=1.0, joint_caps_deg_s=CAPS18, tool_cap_mm_s=250.0, factor=0.95
    )
    assert k.v_s == pytest.approx(0.95 * one.v_s)
    assert k.v_lim_deg_s == pytest.approx(tuple(0.95 * v for v in one.v_lim_deg_s))
    assert (k.a_s, k.j_s, k.a_stop_s, k.j_stop_s) == (one.a_s, one.j_s, one.a_stop_s, one.j_stop_s)


def test_a_path_shorter_than_the_minimum_has_no_limits() -> None:
    # Ruling 40: ValueError for D < MIN_PATH_DEG; the caller ends the motion as arrived.
    with pytest.raises(ValueError, match=r"."):
        path_limits(
            metrics((9.99e-7, 0, 0, 0, 0, 0)),
            speed_fraction=1.0,
            joint_caps_deg_s=CAPS18,
            tool_cap_mm_s=None,
            factor=1.0,
        )
    with pytest.raises(ValueError, match=r"."):
        path_limits(
            metrics(Z6), speed_fraction=1.0, joint_caps_deg_s=CAPS18, tool_cap_mm_s=None, factor=1.0
        )
    # D exactly 1e-6 is not below it.
    lim = path_limits(
        metrics((1e-6, 0, 0, 0, 0, 0)),
        speed_fraction=1.0,
        joint_caps_deg_s=CAPS18,
        tool_cap_mm_s=None,
        factor=1.0,
    )
    assert lim.v_lim_deg_s[0] == pytest.approx(18.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"speed_fraction": 0.0},
        {"speed_fraction": -0.25},
        {"speed_fraction": math.nextafter(1.0, 2.0)},
        {"speed_fraction": NAN},
        {"factor": 0.0},
        {"factor": 1.01},
        {"factor": NAN},
        {"joint_caps_deg_s": (18.0, 18.0, 0.0, 18.0, 18.0, 18.0)},
        {"joint_caps_deg_s": (18.0, 18.0, -1.0, 18.0, 18.0, 18.0)},
        {"joint_caps_deg_s": (18.0, 18.0, 18.0, NAN, 18.0, 18.0)},
        {"joint_caps_deg_s": (INF,) * 6},
        {"joint_caps_deg_s": (18.0,) * 5},
        {"tool_cap_mm_s": 0.0},
        {"tool_cap_mm_s": -250.0},
        {"tool_cap_mm_s": NAN},
        {"tool_cap_mm_s": INF},
    ],
)
def test_path_limits_refuse_bad_arguments(kwargs: dict[str, object]) -> None:
    args: dict[str, object] = {
        "speed_fraction": 0.5,
        "joint_caps_deg_s": CAPS18,
        "tool_cap_mm_s": 250.0,
        "factor": 1.0,
    }
    args.update(kwargs)
    with pytest.raises(ValueError, match=r"."):
        path_limits(metrics((1.0, 0, 0, 0, 0, 0), p=1.0), **args)  # type: ignore[arg-type]


def test_a_cap_of_a_joint_that_does_not_move_still_must_be_valid_and_is_otherwise_ignored() -> None:
    dj = (1.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    lim = path_limits(
        metrics(dj),
        speed_fraction=1.0,
        joint_caps_deg_s=(18.0, 0.001, 0.001, 0.001, 0.001, 0.001),
        tool_cap_mm_s=None,
        factor=1.0,
    )
    assert lim.v_lim_deg_s == pytest.approx((18.0, 0, 0, 0, 0, 0))


# -- jog path --------------------------------------------------------------------------------------

M = (10.0, -20.0, 30.0, -40.0, 50.0, -60.0)


@pytest.mark.parametrize("joint", range(6))
@pytest.mark.parametrize("direction", [1, -1])
def test_jog_path_runs_one_joint_to_its_soft_limit(joint: int, direction: int) -> None:
    path = jog_path(M, joint=joint, direction=direction, limits=LIMITS)
    assert path is not None
    assert len(path.samples) == 2
    assert path.samples[0] == M
    goal = LIMITS.soft_upper(joint) if direction > 0 else LIMITS.soft_lower(joint)
    for j in range(6):
        assert path.samples[1][j] == (goal if j == joint else M[j])


def test_jog_path_at_the_limit_is_none() -> None:
    at = (*M[:2], LIMITS.soft_upper(2), *M[3:])
    assert jog_path(at, joint=2, direction=1, limits=LIMITS) is None
    near = (*M[:2], LIMITS.soft_upper(2) - 0.04, *M[3:])
    assert jog_path(near, joint=2, direction=1, limits=LIMITS) is None
    assert jog_path(near, joint=2, direction=-1, limits=LIMITS) is not None


def test_jog_path_from_outside_a_soft_limit_runs_inward_to_the_far_limit() -> None:
    outside = (*M[:4], LIMITS.soft_upper(4) + 1.5, M[5])
    path = jog_path(outside, joint=4, direction=-1, limits=LIMITS)
    assert path is not None
    assert path.samples[0] == outside
    assert path.samples[1][4] == LIMITS.soft_lower(4)
    assert jog_path(outside, joint=4, direction=1, limits=LIMITS) is None


@pytest.mark.parametrize(("joint", "direction"), [(6, 1), (-1, 1), (0, 0), (0, 2)])
def test_jog_path_refuses_a_bad_joint_or_direction(joint: int, direction: int) -> None:
    with pytest.raises(ValueError, match=r"."):
        jog_path(M, joint=joint, direction=direction, limits=LIMITS)


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize("where", [0, 3])
def test_jog_path_from_a_non_finite_measurement_is_never_a_path(where: int, bad: float) -> None:
    # The module says a non-finite input is an error, and jog_goal says such a joint has no
    # room; either answer refuses the jog. What must never happen is a path.
    measured = (*M[:where], bad, *M[where + 1 :])
    try:
        result = jog_path(measured, joint=0, direction=1, limits=LIMITS)
    except ValueError:
        return
    assert result is None
