"""T5.6 acceptance (1) to (7) for ``backend/control/planner.py``, with BOARD.md rulings 39, 52, 54
(motion.md 13, 14, 17; M5 section 5.2).

The kinematics are those of ``tests/planutil.py``: ``ArmKinematics`` answers from the fake robot's
own ``ArmModel`` in this process, counts every call and can fail or bend any numbered call;
``WireKinematics`` asks a running fake robot over its dashboard port, so the fake's failure modes
reach the planner as the controller's would. Every check is made with this file's own forward
kinematics (numpy, ``ArmModel.fk_matrix``), never with the planner's rotation helpers.
"""

from __future__ import annotations

import itertools
import math
import time
from collections.abc import Iterator
from typing import Any

import numpy as np
import pytest

from backend.control.path import path_metrics
from backend.control.planner import (
    FK_ANGLE_TOL_DEG,
    FK_POS_TOL_MM,
    FRAME_TOL,
    IK_SELF_TOL_DEG,
    JOINT_SAMPLE_DEG,
    LINE_JUMP_MAX_DEG,
    LINE_MAX_ROTATION_DEG,
    LINE_MIN_SEGMENTS,
    LINE_SAMPLE_DEG,
    LINE_SAMPLE_MM,
    PATH_MAX_SAMPLES,
    PLAN_REFUSAL_CODES,
    PLAN_TIMEOUT_S,
    STRAIGHT_LINE_OFF_MESSAGE,
    KinematicsFailure,
    PlannedPath,
    Planner,
    PlanRefused,
    PlanStart,
    PointTarget,
)
from backend.robot.dashboard import ReadOnlyDashboard
from backend.robot.transport import TextChannel
from backend.safety.limits import JointLimits
from backend.safety.speed import tool_travel_bound_mm
from backend.sim import FakeRobot, FakeRobotConfig, IkFailureMode
from backend.sim.kinematics import Pose
from tests.conftest import FakeRobotFactory
from tests.planutil import (
    Q0,
    TOOL1,
    USER1,
    ZERO,
    ArmKinematics,
    WireKinematics,
    axis_matrix,
    model,
    point_at,
    rotation_angle_deg,
    start_at,
    tool_matrix,
    urdf_limits,
)

LEVER: tuple[float, ...] = (958.4, 958.4, 684.4, 421.0, 305.0, 200.0)
LIMITS = urdf_limits()
AXES = ("x", "y", "z", "rx", "ry", "rz")
LINEAR_STEPS = (1.0, 5.0, 10.0)
ANGULAR_STEPS = (1.0, 5.0)


def make_planner(
    kinematics: Any = None,
    *,
    convention: str | None = "xyz_fixed",
    limits: JointLimits = LIMITS,
    progress: Any = None,
) -> Planner:
    kwargs: dict[str, Any] = {
        "limits": limits,
        "lever_mm": LEVER,
        "kinematics": kinematics,
        "convention": lambda: convention,
    }
    if progress is not None:
        kwargs["progress"] = progress
    return Planner(**kwargs)


def refusal(call: Any) -> PlanRefused:
    with pytest.raises(PlanRefused) as info:
        call()
    assert info.value.code in PLAN_REFUSAL_CODES
    assert info.value.message
    return info.value


def segments_for(distance_mm: float, angle_deg: float) -> int:
    return max(
        LINE_MIN_SEGMENTS,
        math.ceil(distance_mm / LINE_SAMPLE_MM - 1e-12),
        math.ceil(angle_deg / LINE_SAMPLE_DEG - 1e-12),
    )


def test_constants_are_those_of_motion_md() -> None:
    assert JOINT_SAMPLE_DEG == 2.0
    assert LINE_SAMPLE_MM == 2.0
    assert LINE_SAMPLE_DEG == 0.5
    assert LINE_MIN_SEGMENTS == 4
    assert LINE_JUMP_MAX_DEG == 3.0
    assert LINE_MAX_ROTATION_DEG == 170.0
    assert PATH_MAX_SAMPLES == 2000
    assert (FK_POS_TOL_MM, FK_ANGLE_TOL_DEG) == (0.05, 0.01)
    assert IK_SELF_TOL_DEG == 0.02
    assert FRAME_TOL == 0.001
    assert PLAN_TIMEOUT_S == 20.0
    assert set(PLAN_REFUSAL_CODES) == {
        "no_solution",
        "joint_limit",
        "singularity",
        "kinematics_mismatch",
        "orientation_unverified",
        "frames_changed",
        "controller_error",
        "cancelled",
    }


# -- (1) step paths --------------------------------------------------------------------------------


def step_cases() -> Iterator[tuple[str, str, int, float]]:
    for frame, axis, direction in itertools.product(("base", "tool"), AXES, (+1, -1)):
        for size in LINEAR_STEPS if axis in "xyz" else ANGULAR_STEPS:
            yield frame, axis, direction, size


@pytest.mark.parametrize(("frame", "axis", "direction", "size"), list(step_cases()))
@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_a_step_moves_exactly_the_step_in_the_named_frame_along_a_straight_line(
    frame: str, axis: str, direction: int, size: float, convention: str
) -> None:
    # A tool frame and a user frame are both active; "base" still means the robot base.
    kin = ArmKinematics(convention=convention)
    start = start_at(user_index=1, tool_index=1, convention=convention)
    plan = make_planner(kin, convention=convention).plan_step(
        start, frame=frame, axis=axis, direction=direction, step=size
    )
    samples = plan.path.samples
    assert samples[0] == Q0
    t0 = tool_matrix(Q0, TOOL1, convention)
    p0, r0 = t0[:3, 3], t0[:3, :3]
    d = direction * size
    linear = axis in ("x", "y", "z")
    e = np.zeros(3)
    if linear:
        e["xyz".index(axis)] = 1.0
        goal_p = p0 + d * (e if frame == "base" else r0 @ e)
        goal_r = r0
    else:
        rot = axis_matrix(axis[1], d)
        goal_p = p0
        goal_r = rot @ r0 if frame == "base" else r0 @ rot
    t_end = tool_matrix(samples[-1], TOOL1, convention)
    assert np.linalg.norm(t_end[:3, 3] - goal_p) <= 0.01
    assert rotation_angle_deg(goal_r.T @ t_end[:3, :3]) <= 0.01
    # Segments and even spacing (motion.md 14.2).
    m = len(samples) - 1
    assert m == segments_for(size if linear else 0.0, 0.0 if linear else size)
    for i, q in enumerate(samples[1:-1], 1):
        ti = tool_matrix(q, TOOL1, convention)
        lam = i / m
        if linear:
            # On the line within 0.01 mm, at its share of the way, orientation unchanged.
            assert np.linalg.norm(ti[:3, 3] - (p0 + lam * (goal_p - p0))) <= 0.01
            assert rotation_angle_deg(r0.T @ ti[:3, :3]) <= 0.01
        else:
            assert np.linalg.norm(ti[:3, 3] - p0) <= 0.01
            want = axis_matrix(axis[1], lam * d)
            want_r = want @ r0 if frame == "base" else r0 @ want
            assert rotation_angle_deg(want_r.T @ ti[:3, :3]) <= 0.01
    # The result (ruling 54: expressed in user frame 0, the active tool).
    assert isinstance(plan, PlannedPath)
    assert plan.kind == "cartesian_step"
    assert plan.run_mode == "click"
    assert plan.start_joints_deg == Q0
    assert plan.user_index == 0
    assert plan.tool_index == 1
    end = model(convention).fk(samples[-1], tool=_pose(TOOL1)).as_tuple()
    assert all(abs(a - b) <= 1e-6 for a, b in zip(plan.end_pose[:3], end[:3], strict=True))
    assert plan.used_convention == (None if (frame == "base" and linear) else convention)
    # Every call used user frame 0 and the active tool, except the self-check against the view.
    assert all(c.tool == 1 for c in kin.calls)
    assert [c.user for c in kin.calls].count(1) <= 1
    assert plan.kinematics_calls == len(kin.calls)
    assert plan.call_ms_median >= 0.0


def _pose(p: tuple[float, ...]) -> Pose:
    return Pose(*p)


def test_the_metrics_and_travel_of_a_step_are_those_of_its_path() -> None:
    kin = ArmKinematics()
    plan = make_planner(kin).plan_step(
        start_at(tool_index=1), frame="base", axis="y", direction=-1, step=10.0
    )
    samples = plan.path.samples
    positions = [tool_matrix(q, TOOL1)[:3, 3] for q in samples]
    travel = [float(np.linalg.norm(b - a)) for a, b in itertools.pairwise(positions)]
    want = path_metrics(plan.path, tool_travel_mm=travel)
    assert plan.metrics.dj_deg == pytest.approx(want.dj_deg, abs=1e-9)
    assert plan.metrics.d_deg == pytest.approx(want.d_deg, abs=1e-9)
    assert plan.metrics.c_deg == pytest.approx(want.c_deg, abs=1e-9)
    assert plan.metrics.p_mm == pytest.approx(want.p_mm, abs=1e-6)
    assert plan.tool_travel_mm == pytest.approx(sum(travel), abs=1e-6)
    assert plan.tool_travel_mm == pytest.approx(10.0, abs=0.01)
    for j in range(6):
        assert plan.joint_travel_deg[j] == pytest.approx(
            sum(abs(b[j] - a[j]) for a, b in itertools.pairwise(samples)), abs=1e-9
        )


# -- (2) the checks and the call counts ------------------------------------------------------------


def test_the_call_sequence_of_a_step() -> None:
    # Self-check fk in the active user frame, P_0 in user frame 0, ik(P_0, seed q0), then for
    # every sample one ik (K1) and one fk (K4).
    kin = ArmKinematics()
    plan = make_planner(kin).plan_step(
        start_at(user_index=1, tool_index=1), frame="base", axis="x", direction=1, step=10.0
    )
    m = len(plan.path.samples) - 1
    kinds = [(c.kind, c.user) for c in kin.calls]
    assert kinds[:3] == [("fk", 1), ("fk", 0), ("ik", 0)]
    assert kinds[3:] == [("ik", 0), ("fk", 0)] * m
    assert kin.calls[2].joints == Q0  # seeded with q0
    for i in range(1, m + 1):
        ik_call = kin.calls[3 + 2 * (i - 1)]
        assert ik_call.joints == pytest.approx(plan.path.samples[i - 1])  # seed q_{i-1}
    assert plan.kinematics_calls == 3 + 2 * m


def test_with_user_frame_0_the_self_check_answer_is_reused() -> None:
    kin = ArmKinematics()
    plan = make_planner(kin).plan_step(
        start_at(tool_index=1), frame="base", axis="z", direction=1, step=5.0
    )
    m = len(plan.path.samples) - 1
    assert [c.kind for c in kin.calls[:2]] == ["fk", "ik"]
    assert len(kin.calls) == 2 + 2 * m


def _calls_until(sample: int, kind: str, *, user0: bool = True) -> int:
    """The number of the call that is sample ``sample``'s ``kind`` (``ik`` K1 or ``fk`` K4)."""
    base = 2 if user0 else 3
    return base + 2 * (sample - 1) + (1 if kind == "ik" else 2)


@pytest.mark.parametrize("sample", [1, 2, 3, 5])
@pytest.mark.parametrize(
    ("kind", "failure", "code"),
    [
        ("ik", "rejected", "no_solution"),
        ("ik", "error", "controller_error"),
        ("ik", "cancelled", "cancelled"),
        ("fk", "rejected", "controller_error"),
        ("fk", "error", "controller_error"),
        ("fk", "cancelled", "cancelled"),
    ],
)
def test_a_failed_call_refuses_at_its_sample_and_stops_planning(
    sample: int, kind: str, failure: str, code: str
) -> None:
    number = _calls_until(sample, kind)
    kin = ArmKinematics(fail={number: failure})
    planner = make_planner(kin)
    refused = refusal(
        lambda: planner.plan_step(start_at(), frame="base", axis="x", direction=1, step=10.0)
    )
    assert refused.code == code
    assert len(kin.calls) == number  # planning stops at the first failed call
    if code == "no_solution":
        assert refused.sample_index == sample
        # The pose asked for, which is sample i's intended pose: p_0 + (i / M) * 10 mm in x.
        p0 = model().fk(Q0).as_tuple()
        assert refused.pose is not None
        assert refused.pose[0] == pytest.approx(p0[0] + 10.0 * sample / 5, abs=1e-6)
        assert refused.pose[1:3] == pytest.approx(p0[1:3], abs=1e-6)
        assert refused.pose == kin.calls[-1].pose


@pytest.mark.parametrize(("number", "failure"), [(1, "rejected"), (1, "error"), (2, "rejected")])
def test_a_failed_self_check_call_refuses_before_any_sample(number: int, failure: str) -> None:
    kin = ArmKinematics(fail={number: failure})
    planner = make_planner(kin)
    refused = refusal(
        lambda: planner.plan_step(start_at(), frame="base", axis="x", direction=1, step=1.0)
    )
    assert len(kin.calls) == number
    if kin.calls[-1].kind == "fk" or failure == "error":
        assert refused.code == "controller_error"
    else:
        assert refused.code == "no_solution"


def _joint_moving_most(frame: str, axis: str, direction: int, step: float) -> tuple[int, float]:
    plan = make_planner(ArmKinematics()).plan_step(
        start_at(), frame=frame, axis=axis, direction=direction, step=step
    )
    deltas = [plan.path.samples[-1][j] - Q0[j] for j in range(6)]
    j = max(range(6), key=lambda k: abs(deltas[k]))
    return j, deltas[j]


def _limits_around(j: int, lower: float, upper: float) -> JointLimits:
    lo = list(LIMITS.lower_deg)
    hi = list(LIMITS.upper_deg)
    lo[j], hi[j] = lower, upper
    return JointLimits(lower_deg=tuple(lo), upper_deg=tuple(hi), margin_deg=LIMITS.margin_deg)  # type: ignore[arg-type]


def test_k2_a_step_beyond_a_soft_limit_is_refused_joint_limit() -> None:
    j, delta = _joint_moving_most("base", "x", +1, 10.0)
    m = LIMITS.margin_deg
    # The soft limit 0.3 of the step's travel away from q0, in the direction it moves.
    edge = Q0[j] + 0.3 * delta
    limits = (
        _limits_around(j, LIMITS.lower_deg[j], edge + m)
        if delta > 0
        else _limits_around(j, edge - m, LIMITS.upper_deg[j])
    )
    kin = ArmKinematics()
    refused = refusal(
        lambda: make_planner(kin, limits=limits).plan_step(
            start_at(), frame="base", axis="x", direction=+1, step=10.0
        )
    )
    assert refused.code == "joint_limit"
    assert refused.joint == j + 1
    assert refused.sample_index == 2  # 0.3 of the way is crossed between samples 1 and 2 of 5
    # Self-check fk and ik, sample 1's ik and fk, sample 2's ik: nothing after the failed check.
    assert kin.count("fk") == 2
    assert len(kin.calls) == _calls_until(2, "ik")


def test_k2_a_step_starting_outside_a_soft_limit_and_moving_inward_is_planned() -> None:
    j, delta = _joint_moving_most("base", "x", +1, 10.0)
    m = LIMITS.margin_deg
    # The arm starts 1 deg beyond the soft limit behind it; the step moves it inward.
    if delta > 0:
        limits = _limits_around(j, Q0[j] + 1.0 - m, LIMITS.upper_deg[j])
    else:
        limits = _limits_around(j, LIMITS.lower_deg[j], Q0[j] - 1.0 + m)
    assert limits.violation(j, Q0[j]) == pytest.approx(1.0)
    plan = make_planner(ArmKinematics(), limits=limits).plan_step(
        start_at(), frame="base", axis="x", direction=+1, step=10.0
    )
    violations = [limits.violation(j, q[j]) for q in plan.path.samples]
    assert all(b <= a + 1e-12 for a, b in itertools.pairwise(violations))
    # ... and the step the other way, further out, is refused.
    refused = refusal(
        lambda: make_planner(ArmKinematics(), limits=limits).plan_step(
            start_at(), frame="base", axis="x", direction=-1, step=10.0
        )
    )
    assert refused.code == "joint_limit"
    assert refused.joint == j + 1
    assert refused.sample_index == 1


@pytest.mark.parametrize("sample", [1, 3])
@pytest.mark.parametrize("joint", [0, 3, 5])
def test_k3_a_joint_jump_is_refused_singularity(sample: int, joint: int) -> None:
    jump = [0.0] * 6
    jump[joint] = 5.0  # above 3 deg at nominal spacing, inside the soft range
    kin = ArmKinematics(ik_bend={_calls_until(sample, "ik"): tuple(jump)})
    refused = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=10.0
        )
    )
    assert refused.code == "singularity"
    assert refused.sample_index == sample
    assert refused.joint == joint + 1
    assert len(kin.calls) == _calls_until(sample, "ik")  # K4's fk is never asked


def test_k3_the_jump_bound_scales_with_the_spacing_but_never_below_0_3_deg() -> None:
    # A 1 mm step has 4 segments of 0.25 mm: spacing 0.125 of nominal, so the bound is
    # max(0.3, 3 * 0.125) = 0.375 deg. A 0.5 deg jump of J6 on top of the real change is refused;
    # the same jump on a 10 mm step (spacing 1, bound 3 deg) is not refused by K3.
    bend = (0.0, 0.0, 0.0, 0.0, 0.0, 0.5)
    kin = ArmKinematics(ik_bend={_calls_until(2, "ik"): bend})
    refused = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=1.0
        )
    )
    assert refused.code == "singularity"
    assert refused.joint == 6
    kin = ArmKinematics(ik_bend={_calls_until(2, "ik"): bend})
    refused = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=10.0
        )
    )
    assert refused.code == "kinematics_mismatch"  # K4: the bent sample is not the intended pose
    assert refused.sample_index == 2


@pytest.mark.parametrize("sample", [1, 4])
@pytest.mark.parametrize(
    ("bend", "refused"),
    [
        ((0.4 * FK_POS_TOL_MM, 0.0, 0.0, 0.0), False),
        ((0.0, 2.0 * FK_POS_TOL_MM, 0.0, 0.0), True),
        ((0.0, 0.0, 0.0, 0.4 * FK_ANGLE_TOL_DEG), False),
        ((0.0, 0.0, 0.0, 2.0 * FK_ANGLE_TOL_DEG), True),
    ],
)
def test_k4_a_sample_the_controller_places_elsewhere_is_refused_kinematics_mismatch(
    sample: int, bend: tuple[float, float, float, float], refused: bool
) -> None:
    kin = ArmKinematics(fk_bend={_calls_until(sample, "fk"): bend})
    planner = make_planner(kin)

    def plan() -> PlannedPath:
        return planner.plan_step(start_at(), frame="base", axis="x", direction=1, step=10.0)

    if not refused:
        plan()
        return
    result = refusal(plan)
    assert result.code == "kinematics_mismatch"
    assert result.sample_index == sample
    assert len(kin.calls) == _calls_until(sample, "fk")


# -- (3) the self-check (ruling 52: 0.4 and 2 times the tolerance) ---------------------------------


@pytest.mark.parametrize(
    ("fk_bend", "ik_bend", "refused"),
    [
        ((0.4 * FK_POS_TOL_MM, 0.0, 0.0, 0.0), None, False),
        ((2.0 * FK_POS_TOL_MM, 0.0, 0.0, 0.0), None, True),
        ((0.0, 0.0, -2.0 * FK_POS_TOL_MM, 0.0), None, True),
        ((0.0, 0.0, 0.0, 0.4 * FK_ANGLE_TOL_DEG), None, False),
        ((0.0, 0.0, 0.0, 2.0 * FK_ANGLE_TOL_DEG), None, True),
        (None, (0.4 * IK_SELF_TOL_DEG, 0.0, 0.0, 0.0, 0.0, 0.0), False),
        (None, (0.0, 0.0, 0.0, 0.0, 0.0, 2.0 * IK_SELF_TOL_DEG), True),
        (None, (0.0, -2.0 * IK_SELF_TOL_DEG, 0.0, 0.0, 0.0, 0.0), True),
    ],
)
def test_the_self_check_refuses_at_twice_the_tolerance_and_passes_at_0_4_times(
    fk_bend: tuple[float, float, float, float] | None,
    ik_bend: tuple[float, ...] | None,
    refused: bool,
) -> None:
    # Only the self-check's own call is bent: call 1 is fk(q0, 0, t), call 2 is ik(P_0, q0).
    kin = ArmKinematics(
        fk_bend={1: fk_bend} if fk_bend else {}, ik_bend={2: ik_bend} if ik_bend else {}
    )
    planner = make_planner(kin)

    def plan() -> PlannedPath:
        return planner.plan_step(start_at(), frame="base", axis="z", direction=-1, step=5.0)

    if not refused:
        plan()
        return
    result = refusal(plan)
    assert result.code == "kinematics_mismatch"
    assert result.sample_index == 0
    assert len(kin.calls) == (1 if fk_bend else 2)


def test_the_self_check_compares_with_the_view_in_the_active_user_frame() -> None:
    # The view's pose is in user frame 1. A planner that compared it with fk in user frame 0
    # would refuse every plan made with a user frame active.
    kin = ArmKinematics()
    make_planner(kin).plan_step(
        start_at(user_index=1, tool_index=1), frame="base", axis="x", direction=1, step=1.0
    )
    assert (kin.calls[0].kind, kin.calls[0].user, kin.calls[0].tool) == ("fk", 1, 1)
    # A view whose pose does not belong to its joints is refused.
    start = start_at(user_index=1, tool_index=1)
    moved = PlanStart(
        joints_deg=start.joints_deg,
        pose=(start.pose[0] + 0.1, *start.pose[1:]),
        user_index=1,
        tool_index=1,
        user_frame=USER1,
        tool_frame=TOOL1,
    )
    result = refusal(
        lambda: make_planner(ArmKinematics()).plan_step(
            moved, frame="base", axis="x", direction=1, step=1.0
        )
    )
    assert result.code == "kinematics_mismatch"
    assert result.sample_index == 0


# -- (4) orientation -------------------------------------------------------------------------------


@pytest.mark.parametrize("axis", ["x", "y", "z"])
def test_a_base_translation_plans_with_the_convention_unverified(axis: str) -> None:
    plan = make_planner(ArmKinematics(), convention=None).plan_step(
        start_at(tool_index=1), frame="base", axis=axis, direction=-1, step=5.0
    )
    assert plan.used_convention is None


@pytest.mark.parametrize(
    ("frame", "axis"),
    [("tool", "x"), ("tool", "z"), ("base", "rx"), ("base", "rz"), ("tool", "ry"), ("tool", "rz")],
)
def test_the_other_step_kinds_are_refused_while_the_convention_is_unverified(
    frame: str, axis: str
) -> None:
    kin = ArmKinematics()
    result = refusal(
        lambda: make_planner(kin, convention=None).plan_step(
            start_at(tool_index=1), frame=frame, axis=axis, direction=1, step=1.0
        )
    )
    assert result.code == "orientation_unverified"


def test_an_orientation_changing_line_is_refused_while_the_convention_is_unverified() -> None:
    goal = list(Q0)
    goal[5] += 10.0  # turns the tool
    result = refusal(
        lambda: make_planner(ArmKinematics(), convention=None).plan_goto_linear(
            start_at(), point_at(tuple(goal))
        )
    )
    assert result.code == "orientation_unverified"


def test_a_line_that_keeps_the_orientation_plans_with_the_convention_unverified() -> None:
    goal = model().ik(
        _pose(_shifted(model().fk(Q0).as_tuple(), dx=20.0, dz=-10.0)), Q0
    )  # same angles, moved
    plan = make_planner(ArmKinematics(), convention=None).plan_goto_linear(
        start_at(), point_at(goal)
    )
    assert plan.kind == "goto_linear"
    assert plan.used_convention is None
    assert plan.run_mode == "hold"


def _shifted(pose: tuple[float, ...], *, dx: float = 0.0, dz: float = 0.0) -> tuple[float, ...]:
    return (pose[0] + dx, pose[1], pose[2] + dz, *pose[3:])


@pytest.mark.parametrize("convention", ["xyz_fixed", "zyx_fixed"])
def test_with_the_convention_verified_every_kind_plans_in_both_conventions(
    convention: str,
) -> None:
    planner = make_planner(ArmKinematics(convention=convention), convention=convention)
    start = start_at(tool_index=1, convention=convention)
    for frame, axis in [("tool", "y"), ("base", "ry"), ("tool", "rz")]:
        plan = planner.plan_step(start, frame=frame, axis=axis, direction=-1, step=5.0)
        assert plan.used_convention == convention
    goal = list(Q0)
    goal[5] += 8.0
    goal[4] += 3.0
    line = planner.plan_goto_linear(
        start_at(tool_index=1, convention=convention),
        point_at(tuple(goal), tool_index=1, convention=convention),
    )
    assert line.used_convention == convention
    end = tool_matrix(line.path.samples[-1], TOOL1, convention)
    want = tool_matrix(tuple(goal), TOOL1, convention)
    assert np.linalg.norm(end[:3, 3] - want[:3, 3]) <= 0.01
    assert rotation_angle_deg(want[:3, :3].T @ end[:3, :3]) <= 0.01


def test_a_convention_withdrawn_during_planning_refuses_the_plan() -> None:
    # Ruling 54: the planner reads the convention again at the end.
    answers = iter(["xyz_fixed"] + [None] * 1000)
    planner = Planner(
        limits=LIMITS, lever_mm=LEVER, kinematics=ArmKinematics(), convention=lambda: next(answers)
    )
    result = refusal(
        lambda: planner.plan_step(start_at(), frame="tool", axis="x", direction=1, step=5.0)
    )
    assert result.code == "orientation_unverified"


def test_a_convention_that_changes_during_planning_refuses_the_plan() -> None:
    answers = iter(["xyz_fixed"] + ["zyx_fixed"] * 1000)
    planner = Planner(
        limits=LIMITS, lever_mm=LEVER, kinematics=ArmKinematics(), convention=lambda: next(answers)
    )
    with pytest.raises(PlanRefused):
        planner.plan_step(start_at(), frame="base", axis="rz", direction=1, step=1.0)


# -- (5) limits for joint paths --------------------------------------------------------------------


def test_a_joint_goal_beyond_a_soft_limit_is_refused_joint_limit() -> None:
    goal = list(Q0)
    goal[2] = LIMITS.soft_upper(2) + 0.5
    kin = ArmKinematics()
    result = refusal(lambda: make_planner(kin).plan_goto_joint(start_at(), point_at(tuple(goal))))
    assert result.code == "joint_limit"
    assert result.joint == 3


def test_a_joint_path_from_outside_a_soft_limit_inward_is_planned() -> None:
    limits = _limits_around(4, Q0[4] + 3.0 - LIMITS.margin_deg, 150.0)  # q0 is 3 deg below
    goal = list(Q0)
    goal[4] = Q0[4] + 10.0
    plan = make_planner(ArmKinematics(), limits=limits).plan_goto_joint(
        start_at(), point_at(tuple(goal))
    )
    violations = [limits.violation(4, q[4]) for q in plan.path.samples]
    assert violations[0] == pytest.approx(3.0)
    assert violations[-1] == 0.0
    assert all(b <= a for a, b in itertools.pairwise(violations))


# -- (6) joint paths -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "delta",
    [
        (0.5, 0.0, 0.0, 0.0, 0.0, 0.0),
        (2.0, 0.0, 0.0, 0.0, 0.0, 0.0),
        (2.1, -1.0, 0.0, 0.0, 0.0, 0.0),
        (-17.0, 9.0, -30.0, 4.0, 25.0, -60.0),
    ],
)
@pytest.mark.parametrize("with_kinematics", [True, False])
def test_a_joint_path_is_evenly_spaced_at_most_2_deg_per_sample(
    delta: tuple[float, ...], with_kinematics: bool
) -> None:
    goal = tuple(q + d for q, d in zip(Q0, delta, strict=True))
    kin = ArmKinematics() if with_kinematics else None
    plan = make_planner(kin).plan_goto_joint(start_at(), point_at(goal))  # type: ignore[arg-type]
    samples = plan.path.samples
    n = max(1, math.ceil(max(abs(d) for d in delta) / JOINT_SAMPLE_DEG - 1e-12))
    assert len(samples) - 1 == n
    assert samples[0] == Q0
    assert samples[-1] == pytest.approx(goal, abs=1e-9)
    for i, q in enumerate(samples):
        for j in range(6):
            assert q[j] == pytest.approx(Q0[j] + delta[j] * i / n, abs=1e-9)
    assert plan.kind == "goto_joint"
    assert plan.run_mode == "hold"
    if kin is None:
        assert plan.kinematics_calls == 0
        assert plan.call_ms_median == 0.0
        assert plan.end_pose == point_at(goal).pose
        bound = [
            tool_travel_bound_mm([b[j] - a[j] for j in range(6)], LEVER)  # type: ignore[arg-type]
            for a, b in itertools.pairwise(samples)
        ]
        assert plan.tool_travel_mm == pytest.approx(sum(bound), rel=1e-9)
        assert plan.metrics.p_mm == pytest.approx(max(bound), rel=1e-9)
    else:
        # Self-check fk, then one fk per sample (its tool travel; K4 on the last).
        assert kin.count("ik") == 0
        assert kin.count("fk") == 1 + n
        positions = [tool_matrix(q, ZERO)[:3, 3] for q in samples]
        travel = [float(np.linalg.norm(b - a)) for a, b in itertools.pairwise(positions)]
        assert plan.tool_travel_mm == pytest.approx(sum(travel), abs=1e-6)
        assert plan.metrics.p_mm == pytest.approx(max(travel), abs=1e-6)


def test_without_kinematics_no_call_is_made_and_straight_lines_are_refused() -> None:
    planner = make_planner(None)
    result = refusal(
        lambda: planner.plan_step(start_at(), frame="base", axis="x", direction=1, step=1.0)
    )
    assert result.code == "kinematics_mismatch"
    assert result.message == STRAIGHT_LINE_OFF_MESSAGE
    goal = list(Q0)
    goal[0] += 4.0
    result = refusal(lambda: planner.plan_goto_linear(start_at(), point_at(tuple(goal))))
    assert result.code == "kinematics_mismatch"
    assert result.message == STRAIGHT_LINE_OFF_MESSAGE


def test_k4_of_a_joint_path_checks_the_last_sample_against_the_point() -> None:
    goal = list(Q0)
    goal[1] += 6.0
    point = point_at(tuple(goal))
    wrong = PointTarget(
        joints_deg=point.joints_deg,
        pose=(point.pose[0], point.pose[1] + 2.0 * FK_POS_TOL_MM, *point.pose[2:]),
        user_index=0,
        tool_index=0,
        user_frame=ZERO,
        tool_frame=ZERO,
    )
    kin = ArmKinematics()
    result = refusal(lambda: make_planner(kin).plan_goto_joint(start_at(), wrong))
    assert result.code == "kinematics_mismatch"
    assert result.sample_index == 3
    near = PointTarget(
        joints_deg=point.joints_deg,
        pose=(point.pose[0], point.pose[1] + 0.4 * FK_POS_TOL_MM, *point.pose[2:]),
        user_index=0,
        tool_index=0,
        user_frame=ZERO,
        tool_frame=ZERO,
    )
    make_planner(ArmKinematics()).plan_goto_joint(start_at(), near)


@pytest.mark.parametrize("method", ["plan_goto_joint", "plan_goto_linear"])
@pytest.mark.parametrize(
    ("change", "refused"),
    [
        ("same", False),
        ("user_index", True),
        ("tool_index", True),
        ("user_frame_0.4", False),
        ("user_frame_2", True),
        ("tool_frame_0.4", False),
        ("tool_frame_2", True),
    ],
)
def test_the_frames_must_equal_the_points(method: str, change: str, refused: bool) -> None:
    goal = list(Q0)
    goal[0] += 3.0
    users = {0: ZERO, 1: USER1, 2: USER1}
    tools = {0: ZERO, 1: TOOL1, 2: TOOL1}
    start = start_at(user_index=1, tool_index=1, users=users, tools=tools)
    point = point_at(tuple(goal), user_index=1, tool_index=1, users=users, tools=tools)
    fields = {
        "joints_deg": point.joints_deg,
        "pose": point.pose,
        "user_index": point.user_index,
        "tool_index": point.tool_index,
        "user_frame": point.user_frame,
        "tool_frame": point.tool_frame,
    }
    if change == "user_index":
        fields["user_index"] = 2
    elif change == "tool_index":
        fields["tool_index"] = 2
    elif change.startswith(("user_frame", "tool_frame")):
        name, factor = change.rsplit("_", 1)
        frame = list(fields[name])
        frame[2] += float(factor) * FRAME_TOL
        fields[name] = tuple(frame)
    kin = ArmKinematics(users=users, tools=tools)
    planner = make_planner(kin)
    call = getattr(planner, method)
    target = PointTarget(**fields)
    if refused:
        result = refusal(lambda: call(start, target))
        assert result.code == "frames_changed"
        assert kin.calls == []
    else:
        call(start, target)


# -- (7) limits on size and time -------------------------------------------------------------------


def test_a_path_of_more_than_path_max_samples_is_refused() -> None:
    wide = JointLimits(lower_deg=(-9000.0,) * 6, upper_deg=(9000.0,) * 6, margin_deg=0.0)
    planner = make_planner(None, limits=wide)
    ok = list(Q0)
    ok[0] += JOINT_SAMPLE_DEG * (PATH_MAX_SAMPLES - 1) - 1.0  # 2000 samples
    plan = planner.plan_goto_joint(start_at(), point_at_joints(tuple(ok)))
    assert len(plan.path.samples) == PATH_MAX_SAMPLES
    too_many = list(Q0)
    too_many[0] += JOINT_SAMPLE_DEG * PATH_MAX_SAMPLES + 1.0
    result = refusal(lambda: planner.plan_goto_joint(start_at(), point_at_joints(tuple(too_many))))
    assert result.code == "controller_error"


def point_at_joints(q: tuple[float, ...]) -> PointTarget:
    """A point whose stored pose is not consulted (planned without kinematics)."""
    return PointTarget(
        joints_deg=q,  # type: ignore[arg-type]
        pose=model().fk(Q0).as_tuple(),
        user_index=0,
        tool_index=0,
        user_frame=ZERO,
        tool_frame=ZERO,
    )


def test_a_line_turning_the_tool_more_than_170_deg_is_refused_before_any_sample() -> None:
    goal = list(Q0)
    goal[5] += 175.0
    kin = ArmKinematics()
    result = refusal(lambda: make_planner(kin).plan_goto_linear(start_at(), point_at(tuple(goal))))
    assert result.code == "no_solution"
    assert kin.count("ik") <= 1  # at most the self-check: no sample was asked for


class FakeClock:
    """Stands in for ``time.perf_counter``; every kinematics call takes ``per_call_s``."""

    def __init__(self, per_call_s: float) -> None:
        self.now_s = 1000.0
        self.per_call_s = per_call_s

    def perf_counter(self) -> float:
        return self.now_s

    def perf_counter_ns(self) -> int:
        return int(self.now_s * 1e9)

    def advance(self, _call: object) -> None:
        self.now_s += self.per_call_s


@pytest.mark.parametrize(("per_call_s", "refused"), [(0.7, False), (2.0, True)])
def test_a_plan_slower_than_plan_timeout_is_refused_controller_error(
    monkeypatch: pytest.MonkeyPatch, per_call_s: float, refused: bool
) -> None:
    # A 10 mm step makes 12 calls: 8.4 s at 0.7 s a call (planned), 24 s at 2.0 s (refused).
    clock = FakeClock(per_call_s)
    monkeypatch.setattr(time, "perf_counter", clock.perf_counter)
    monkeypatch.setattr(time, "perf_counter_ns", clock.perf_counter_ns)
    kin = ArmKinematics(on_call=clock.advance)
    planner = make_planner(kin)

    def plan() -> PlannedPath:
        return planner.plan_step(start_at(), frame="base", axis="x", direction=1, step=10.0)

    if refused:
        result = refusal(plan)
        assert result.code == "controller_error"
        assert len(kin.calls) <= math.ceil(PLAN_TIMEOUT_S / per_call_s) + 1
    else:
        result_plan = plan()
        assert result_plan.call_ms_median == pytest.approx(per_call_s * 1000.0, rel=0.01)


def test_progress_runs_from_0_to_1() -> None:
    shares: list[float] = []
    plan = make_planner(ArmKinematics(), progress=shares.append).plan_step(
        start_at(), frame="base", axis="x", direction=1, step=10.0
    )
    assert len(shares) >= len(plan.path.samples) - 1
    assert all(0.0 <= s <= 1.0 for s in shares)
    assert all(b >= a for a, b in itertools.pairwise(shares))
    assert shares[-1] == pytest.approx(1.0)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"frame": "user", "axis": "x", "direction": 1, "step": 1.0},
        {"frame": "base", "axis": "w", "direction": 1, "step": 1.0},
        {"frame": "base", "axis": "x", "direction": 0, "step": 1.0},
        {"frame": "base", "axis": "x", "direction": 2, "step": 1.0},
        {"frame": "base", "axis": "x", "direction": 1, "step": 0.0},
        {"frame": "base", "axis": "x", "direction": 1, "step": -1.0},
        {"frame": "base", "axis": "x", "direction": 1, "step": math.nan},
        {"frame": "base", "axis": "x", "direction": 1, "step": 10.5},
        {"frame": "base", "axis": "rx", "direction": 1, "step": 5.5},
    ],
)
def test_a_malformed_step_request_is_a_value_error(kwargs: dict[str, Any]) -> None:
    kin = ArmKinematics()
    with pytest.raises(ValueError, match=r"."):
        make_planner(kin).plan_step(start_at(), **kwargs)
    assert kin.calls == []


@pytest.mark.parametrize(
    "fields",
    [
        {"joints_deg": (math.nan, 0.0, 0.0, 0.0, 0.0, 0.0)},
        {"joints_deg": (0.0,) * 5},
        {"pose": (0.0, 0.0, math.inf, 0.0, 0.0, 0.0)},
        {"user_index": 10},
        {"tool_index": -1},
    ],
)
def test_a_malformed_start_is_a_value_error(fields: dict[str, Any]) -> None:
    values: dict[str, Any] = {
        "joints_deg": Q0,
        "pose": model().fk(Q0).as_tuple(),
        "user_index": 0,
        "tool_index": 0,
        "user_frame": ZERO,
        "tool_frame": ZERO,
    }
    values.update(fields)
    with pytest.raises(ValueError, match=r"."):
        PlanStart(**values)
    with pytest.raises(ValueError, match=r"."):
        PointTarget(**values)


def test_only_plan_refused_escapes_a_plan() -> None:
    class Broken(ArmKinematics):
        def fk(self, joints_deg: Any, *, user: int, tool: int) -> Any:  # noqa: ARG002
            raise KinematicsFailure("error", "the link is down")

    result = refusal(
        lambda: make_planner(Broken()).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=1.0
        )
    )
    assert result.code == "controller_error"


# -- the fake robot's kinematics failure modes, over the wire --------------------------------------


@pytest.fixture
def wire(fake_robot_factory: FakeRobotFactory) -> Iterator[tuple[FakeRobot, WireKinematics]]:
    robot = fake_robot_factory(FakeRobotConfig(initial_joints_deg=Q0))
    channel = TextChannel(robot.host, robot.dashboard_port)
    channel.connect()
    yield robot, WireKinematics(ReadOnlyDashboard(channel))
    channel.close()


def _received(robot: FakeRobot, name: str) -> int:
    return sum(1 for c in robot.received() if c.name == name)


def test_over_the_wire_a_step_plans_and_asks_the_controller_once_per_check(
    wire: tuple[FakeRobot, WireKinematics],
) -> None:
    robot, kin = wire
    plan = make_planner(kin).plan_step(start_at(), frame="base", axis="x", direction=1, step=10.0)
    m = len(plan.path.samples) - 1
    assert _received(robot, "positivesolution") == 1 + m
    assert _received(robot, "inversesolution") == 1 + m
    assert plan.kinematics_calls == 2 + 2 * m


def test_over_the_wire_fk_fail_always_is_a_controller_error(
    wire: tuple[FakeRobot, WireKinematics],
) -> None:
    robot, kin = wire
    robot.faults.fk_fail_always = True
    result = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=5.0
        )
    )
    assert result.code == "controller_error"
    assert _received(robot, "positivesolution") == 1
    assert _received(robot, "inversesolution") == 0


@pytest.mark.parametrize("mode", [IkFailureMode.ERROR_ONLY, IkFailureMode.ERROR_AND_ALARM])
@pytest.mark.parametrize("other_alarm", [None, 18, 23])
@pytest.mark.parametrize("after", [2, 4])
def test_over_the_wire_an_ik_failure_is_no_solution_with_one_failing_request(
    wire: tuple[FakeRobot, WireKinematics],
    mode: IkFailureMode,
    other_alarm: int | None,
    after: int,
) -> None:
    robot, kin = wire
    robot.faults.ik_failure = mode
    robot.faults.ik_other_alarm = other_alarm
    robot.faults.ik_fail_after_calls = after  # the self-check is call 1, sample i is call i + 1
    result = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=10.0
        )
    )
    assert result.code == "no_solution"
    assert result.sample_index == after - 1
    assert result.pose is not None
    assert _received(robot, "inversesolution") == after  # exactly one failing request


def test_over_the_wire_ik_fail_always_refuses_at_the_self_check(
    wire: tuple[FakeRobot, WireKinematics],
) -> None:
    robot, kin = wire
    robot.faults.ik_fail_always = True
    result = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="z", direction=1, step=1.0
        )
    )
    assert result.code == "no_solution"
    assert _received(robot, "inversesolution") == 1


@pytest.mark.parametrize(
    ("after", "code", "sample"), [(1, "kinematics_mismatch", 0), (3, "singularity", 2)]
)
def test_over_the_wire_an_ik_configuration_flip_is_refused(
    wire: tuple[FakeRobot, WireKinematics], after: int, code: str, sample: int
) -> None:
    robot, kin = wire
    robot.faults.ik_jump_after_calls = after
    robot.faults.ik_jump_deg = 20.0
    result = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=10.0
        )
    )
    assert result.code == code
    assert result.sample_index == sample
    if code == "singularity":
        assert result.joint == 4
    assert _received(robot, "inversesolution") == after


def test_over_the_wire_a_small_ik_flip_is_caught_by_k4(
    wire: tuple[FakeRobot, WireKinematics],
) -> None:
    robot, kin = wire
    robot.faults.ik_jump_after_calls = 3
    robot.faults.ik_jump_deg = 0.2  # below the K3 bound, far above the K4 angle tolerance
    result = refusal(
        lambda: make_planner(kin).plan_step(
            start_at(), frame="base", axis="x", direction=1, step=10.0
        )
    )
    assert result.code == "kinematics_mismatch"
    assert result.sample_index == 2


@pytest.mark.parametrize(
    ("fault", "value", "refused"),
    [
        ("fk_offset_mm", (2.0 * FK_POS_TOL_MM, 0.0, 0.0), True),
        ("fk_offset_mm", (0.0, 0.4 * FK_POS_TOL_MM, 0.0), False),
        ("ik_joint_offset_deg", 2.0 * IK_SELF_TOL_DEG, True),
    ],
)
def test_over_the_wire_kinematics_offsets_and_the_self_check(
    wire: tuple[FakeRobot, WireKinematics], fault: str, value: Any, refused: bool
) -> None:
    robot, kin = wire
    setattr(robot.faults, fault, value)
    planner = make_planner(kin)

    def plan() -> PlannedPath:
        return planner.plan_step(start_at(), frame="base", axis="y", direction=1, step=5.0)

    if refused:
        result = refusal(plan)
        assert result.code == "kinematics_mismatch"
        assert result.sample_index == 0
    else:
        plan()


def test_over_the_wire_a_goal_beyond_reach_is_no_solution(
    wire: tuple[FakeRobot, WireKinematics],
) -> None:
    robot, kin = wire
    far = model().fk(Q0).as_tuple()
    far_point = PointTarget(
        joints_deg=Q0,
        pose=(far[0] * 4.0, far[1] * 4.0, far[2], *far[3:]),
        user_index=0,
        tool_index=0,
        user_frame=ZERO,
        tool_frame=ZERO,
    )
    result = refusal(lambda: make_planner(kin).plan_goto_linear(start_at(), far_point))
    # Near the edge of reach the solutions turn sharply before they end (K3 comes first there).
    assert result.code in ("no_solution", "singularity")
    assert result.sample_index is not None
    assert result.sample_index >= 1
    failing = [c for c in robot.received() if c.name == "inversesolution"]
    assert len(failing) == result.sample_index + 1  # the self-check, then up to the failing one
