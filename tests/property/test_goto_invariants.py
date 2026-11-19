"""Go-to paths run by the motion loop keep the invariants of `motion.md` 19 (I1, I2, I3, I5, I10).

For random starts, saved points, paths (joint or linear), speed fractions, joint speed caps from
1 to 36 deg/s, start errors inside `START_TOL_DEG` and releases: the real planner
(`Planner.plan_goto_joint`, `plan_goto_linear`, with the fake robot's kinematics through
`tests/planutil.ArmKinematics`) makes the path; the real `MotionLoop` runs it in hold mode on the
scripted rig of `tests/looputil.py` (one tick at a time, a first-order arm, heartbeats every tick).

Checked on every `ServoJ` the loop sent: within the guard window of the measured position (I1);
the limit rule against the one before (I2); each step at most `v_lim[j] * TICK_PERIOD_S` with
`v_lim[j] <= f * Vcap` (I3); the first target within `START_TOL_DEG` plus the step bound of the
arm (I5, I10; rulings 91, 104(a), 112(a)), every later step within the step bound (I10); and no
`guard_violation` ever. Of the paths themselves: a joint path's samples keep every joint at the
same share of its travel; a linear path's samples lie on the straight line (the fake's forward
kinematics, within `FK_POS_TOL_MM`); a path that ran to its end arrives at its last sample.

Written from `motion.md` 5, 8, 13, 14 and 19 and M6 section 13.2 (`test_goto_paths`); this file
is the property test of invariants I1, I3, I5 and I10 for go-to (I8 is `test_point_tokens.py`).
Cost (measured): about 1.5 s (150 examples; the loop runs on a scripted clock).
"""

from __future__ import annotations

import itertools

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.loop import MotionRequest
from backend.control.path import path_limits
from backend.control.planner import (
    FK_POS_TOL_MM,
    PLAN_REFUSAL_CODES,
    PlannedPath,
    Planner,
    PlanRefused,
)
from backend.safety.guard import Thresholds, guard_window_deg
from backend.safety.limits import JointLimits
from tests.looputil import PERIOD_S, WIRE_TOL, Rig, check_invariants
from tests.planutil import Q0, ZERO, ArmKinematics, point_at, start_at, tool_matrix

START_TOL_DEG = 0.1
STEP_BOUND_FACTOR = 1.05
LEVER = (958.4, 958.4, 684.4, 421.0, 305.0, 200.0)
WIDE = JointLimits(
    lower_deg=(-170.0, -170.0, -150.0, -170.0, -170.0, -170.0),
    upper_deg=(170.0, 170.0, 150.0, 170.0, 170.0, 170.0),
    margin_deg=2.0,
)
TICKS_MAX = 260  # about 8 s of loop time: the paths are scaled to take less


@st.composite
def starts(draw: st.DrawFn) -> tuple[float, ...]:
    return tuple(q + draw(st.floats(-20.0, 20.0)) for q in Q0)


@st.composite
def limits_near(draw: st.DrawFn, q: tuple[float, ...]) -> JointLimits:
    """Wide limits, or with one joint's soft limit (J2 to J6) up to 1.5 deg on either side of the
    start, so the arm is sometimes beyond it and may only move inward. J1, which carries the start
    error, keeps wide limits: see the note in the test."""
    lower, upper = list(WIDE.lower_deg), list(WIDE.upper_deg)
    if draw(st.booleans()):
        j = draw(st.integers(1, 5))
        edge = q[j] + draw(st.floats(-1.5, 1.5))
        if draw(st.booleans()):
            upper[j] = edge + WIDE.margin_deg
        else:
            lower[j] = edge - WIDE.margin_deg
    return JointLimits(lower_deg=tuple(lower), upper_deg=tuple(upper), margin_deg=2.0)  # type: ignore[arg-type]


def attempt(
    planner: Planner, linear: bool, q0: tuple[float, ...], goal: tuple[float, ...]
) -> PlannedPath | None:
    try:
        if linear:
            return planner.plan_goto_linear(start_at(q0), point_at(goal))
        return planner.plan_goto_joint(start_at(q0), point_at(goal))
    except PlanRefused as refused:
        if refused.code not in PLAN_REFUSAL_CODES:  # a refusal must name a code of api.md
            raise
        return None


def line_problems(plan: PlannedPath, q0: tuple[float, ...], goal: tuple[float, ...]) -> list[str]:
    a = tool_matrix(q0, ZERO)[:3, 3]
    b = tool_matrix(goal, ZERO)[:3, 3]
    ab = b - a
    problems = []
    for i, q in enumerate(plan.path.samples):
        p = tool_matrix(q, ZERO)[:3, 3]
        t = min(1.0, max(0.0, float((p - a) @ ab) / float(ab @ ab))) if float(ab @ ab) else 0.0
        off = float(np.linalg.norm(p - (a + t * ab)))
        if off > FK_POS_TOL_MM:
            problems.append(f"sample {i} is {off:.4f} mm off the line")
    return problems


def proportion_problems(
    plan: PlannedPath, q0: tuple[float, ...], goal: tuple[float, ...]
) -> list[str]:
    travel = [goal[j] - q0[j] for j in range(6)]
    lead = max(range(6), key=lambda j: abs(travel[j]))
    problems: list[str] = []
    if abs(travel[lead]) < 1e-9:
        return problems
    for i, q in enumerate(plan.path.samples):
        share = (q[lead] - q0[lead]) / travel[lead]
        for j in range(6):
            if abs((q[j] - q0[j]) - share * travel[j]) > 1e-9:
                problems.append(f"sample {i}, J{j + 1}")
    return problems


@settings(max_examples=150)
@given(
    q0=starts(),
    shape=st.lists(st.floats(-1.0, 1.0), min_size=6, max_size=6),
    linear=st.booleans(),
    fraction=st.sampled_from([0.05, 0.25, 0.5, 1.0]),
    cap=st.sampled_from([1.0, 2.5, 9.0, 18.0, 36.0]),
    start_error=st.sampled_from([0.0, 0.0, 0.04, -0.07, 0.099]),
    release_at=st.one_of(st.none(), st.integers(1, 120)),
    data=st.data(),
)
def test_a_go_to_run_by_the_loop_keeps_the_invariants(
    q0, shape, linear, fraction, cap, start_error, release_at, data
) -> None:
    # Scale the move so that it takes at most about 6 s at its speed (at most 20 deg a joint).
    span = min(20.0, fraction * cap * 0.95 * 6.0)
    goal = tuple(q + s * span for q, s in zip(q0, shape, strict=True))
    limits = data.draw(limits_near(q0))
    planner = Planner(
        limits=limits,
        lever_mm=LEVER,
        kinematics=ArmKinematics(),
        convention=lambda: "xyz_fixed",
    )
    plan = attempt(planner, linear, q0, goal)
    if plan is None:
        return
    assert plan.run_mode == "hold"
    assert plan.kind == ("goto_linear" if linear else "goto_joint")
    if linear:
        assert line_problems(plan, q0, goal) == []
    else:
        assert proportion_problems(plan, q0, goal) == []
    for a, b in itertools.pairwise(plan.path.samples):  # K2 on the samples (I2 for the plan)
        for j in range(6):
            vb, va = limits.violation(j, b[j]), limits.violation(j, a[j])
            assert vb == 0.0 or vb <= va

    if plan.metrics.d_deg < 1e-6:
        return  # no motion is needed (motion.md 5.3); the loop's own tests cover it
    arm = list(q0)
    # The arm is up to START_TOL_DEG from the plan's first sample (the core admits that much).
    # Only on a joint inside its soft range: beyond a soft limit, an arm that has moved inward
    # since planning gets a first target with more violation than the arm, which the guard's
    # limit rule moves (`guard_violation`); that case is reported by T6.18 A4, not judged here.
    arm[0] += start_error
    rig = Rig(q0=arm, limits=limits, thresholds=Thresholds(joint_speed_cap_deg_s=cap))
    request = MotionRequest(
        motion_id="g1",
        kind=plan.kind,
        owner_client_id="client-a",
        hold=True,
        effective_ns=rig.clock.now_ns,
        speed_fraction=fraction,
        joint_caps_deg_s=(cap,) * 6,
        tool_cap_mm_s=250.0,
        jog=None,
        planned=plan,
    )
    rig.loop.start(request)
    for tick in range(TICKS_MAX):
        if release_at is not None and tick == release_at:
            rig.loop.end("g1", "released")
        rig.heartbeat("g1")
        rig.step()
        if rig.host.records:
            break
    else:
        rig.loop.end("g1", "released")
        rig.run_until_ended(limit=400, heartbeat="g1")
    record = rig.record
    assert "guard_violation" not in rig.fault_causes, rig.host.faults

    pl = path_limits(
        plan.metrics,
        speed_fraction=fraction,
        joint_caps_deg_s=(cap,) * 6,
        tool_cap_mm_s=250.0,
        factor=0.95,
    )
    for v in pl.v_lim_deg_s:
        assert v <= fraction * cap * (1 + 1e-12)
    window = guard_window_deg(pl.v_lim_deg_s, rig.thresholds)
    starts_at = [no for no, m, s in rig.host.statuses if m == "g1" and s is not None][:1]
    end_no = next(no for no, _ in rig.host.records)
    windows = dict.fromkeys(range(starts_at[0], end_no + 1), window) if starts_at else {}
    assert (
        check_invariants(
            rig.log,
            limits=limits,
            windows=windows,
            stream_starts=starts_at,
            start_tol_deg=START_TOL_DEG + cap * PERIOD_S * STEP_BOUND_FACTOR,
        )
        == []
    )

    bound = cap * PERIOD_S * STEP_BOUND_FACTOR
    sends = rig.targets
    first_tick = rig.log[starts_at[0]] if starts_at else None
    anchor = first_tick.sample.q_actual_deg if first_tick and first_tick.sample else tuple(arm)
    previous = anchor
    for i, q in enumerate(sends):
        for j in range(6):
            step = abs(q[j] - previous[j])
            # I10: the step bound; the first target from the anchor, with the start tolerance
            allowed = bound + (START_TOL_DEG if i == 0 else 0.0)
            assert step <= allowed + WIRE_TOL, (i, j, step, allowed)
            # I3: no target moves a joint further than v_lim * T (the generator's own targets)
            if i > 0:
                assert step <= pl.v_lim_deg_s[j] * PERIOD_S * (1 + 1e-6) + 2 * WIRE_TOL, (i, j)
        previous = q
    if record["end_reason"] == "arrived":
        last = plan.path.samples[-1]
        assert max(abs(a - b) for a, b in zip(sends[-1], last, strict=True)) <= WIRE_TOL
    else:
        assert record["end_reason"] in ("released", "fault"), record["end_reason"]
