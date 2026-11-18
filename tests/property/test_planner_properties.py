"""Planner properties (M5 section 10.2, ``test_planner_properties``; T5.6 criterion 6).

For random starts, steps, goals, limits and conventions: the planner either refuses with a code of
``api.md`` or returns a path whose samples obey the limit rule against their neighbours, whose
neighbouring samples obey the jump bound of K3 (straight lines), and whose limits keep every joint
and the tool inside the caps when the profile is simulated. Without kinematics the tool travel of
a joint path is the lever-arm bound, never below the travel the kinematics give for that path.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable

import numpy as np
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.path import path_limits
from backend.control.planner import (
    LINE_JUMP_MAX_DEG,
    LINE_SAMPLE_DEG,
    LINE_SAMPLE_MM,
    PLAN_REFUSAL_CODES,
    PlannedPath,
    Planner,
    PlanRefused,
)
from backend.control.profile import TICK_PERIOD_S, PathProfile
from backend.safety.limits import JointLimits
from tests.planutil import Q0, TOOL1, ZERO, ArmKinematics, point_at, start_at, tool_matrix

T = TICK_PERIOD_S
LEVER = (958.4, 958.4, 684.4, 421.0, 305.0, 200.0)
WIDE = JointLimits(
    lower_deg=(-355.0, -355.0, -150.0, -355.0, -355.0, -355.0),
    upper_deg=(355.0, 355.0, 150.0, 355.0, 355.0, 355.0),
    margin_deg=2.0,
)


@st.composite
def configurations(draw: st.DrawFn) -> tuple[float, ...]:
    return tuple(q + draw(st.floats(-25.0, 25.0)) for q in Q0)


@st.composite
def limits_around(draw: st.DrawFn, q: tuple[float, ...]) -> JointLimits:
    """Limits that are sometimes tight around ``q``, sometimes with ``q`` outside them."""
    lower, upper = [], []
    tight = draw(st.sets(st.integers(0, 5), max_size=2))
    for j in range(6):
        if j not in tight:
            lower.append(WIDE.lower_deg[j])
            upper.append(WIDE.upper_deg[j])
        else:
            # The soft limit (2 deg inside) from 1 deg beyond q to 6 deg away from it.
            lower.append(q[j] - draw(st.floats(1.0, 8.0)))
            upper.append(q[j] + draw(st.floats(1.0, 8.0)))
    return JointLimits(lower_deg=tuple(lower), upper_deg=tuple(upper), margin_deg=2.0)  # type: ignore[arg-type]


OUTCOMES: dict[str, int] = {}


def attempt(plan: Callable[[], PlannedPath]) -> PlannedPath | None:
    """The plan, or ``None`` when it was refused with a code of ``api.md`` (nothing else)."""
    try:
        result = plan()
    except PlanRefused as refused:
        code = refused.code
        OUTCOMES[code] = OUTCOMES.get(code, 0) + 1
        if code not in PLAN_REFUSAL_CODES:
            raise
        return None
    OUTCOMES["planned"] = OUTCOMES.get("planned", 0) + 1
    return result


def simulate_inside_caps(plan: PlannedPath, fraction: float, cap: float, tool_cap: float) -> None:
    travel = [
        float(np.linalg.norm(tool_matrix(b, TOOL1)[:3, 3] - tool_matrix(a, TOOL1)[:3, 3]))
        for a, b in itertools.pairwise(plan.path.samples)
    ]
    if plan.metrics.d_deg < 1e-6:
        return
    pl = path_limits(
        plan.metrics,
        speed_fraction=fraction,
        joint_caps_deg_s=(cap,) * 6,
        tool_cap_mm_s=tool_cap,
        factor=0.95,
    )
    profile = PathProfile(plan.path.length, pl)
    s_prev = 0.0
    q_prev = plan.path.at(0.0)
    for _ in range(20_000):
        state = profile.step()
        q = plan.path.at(state.s)
        for j in range(6):
            assert pl.v_lim_deg_s[j] <= fraction * cap * (1 + 1e-12)
            assert abs(q[j] - q_prev[j]) <= fraction * cap * T * (1 + 1e-6) + 1e-9
        moved = 0.0
        for i, p in enumerate(travel):
            moved += max(0.0, min(state.s, i + 1.0) - max(s_prev, float(i))) * p
        assert moved <= fraction * tool_cap * T * (1 + 1e-6) + 1e-9
        s_prev, q_prev = state.s, q
        if state.finished:
            return
    raise AssertionError("the profile never finished")


@settings(max_examples=60)
@given(
    q0=configurations(),
    frame=st.sampled_from(["base", "tool"]),
    axis=st.sampled_from(["x", "y", "z", "rx", "ry", "rz"]),
    direction=st.sampled_from([1, -1]),
    share=st.floats(0.01, 1.0),
    convention=st.sampled_from(["xyz_fixed", "zyx_fixed"]),
    data=st.data(),
    fraction=st.sampled_from([0.05, 0.25, 1.0]),
    cap=st.floats(5.0, 36.0),
    tool_cap=st.floats(20.0, 250.0),
)
def test_every_planned_step_obeys_the_limit_rule_the_jump_bound_and_the_caps(
    q0, frame, axis, direction, share, convention, data, fraction, cap, tool_cap
) -> None:
    linear = axis in ("x", "y", "z")
    step = share * (10.0 if linear else 5.0)
    limits = data.draw(limits_around(q0))
    planner = Planner(
        limits=limits,
        lever_mm=LEVER,
        kinematics=ArmKinematics(convention=convention),
        convention=lambda: convention,
    )
    plan = attempt(
        lambda: planner.plan_step(
            start_at(q0, tool_index=1, convention=convention),
            frame=frame,
            axis=axis,
            direction=direction,
            step=step,
        )
    )
    if plan is None:
        return
    samples = plan.path.samples
    m = len(samples) - 1
    spacing = (step / (m * LINE_SAMPLE_MM)) if linear else (step / (m * LINE_SAMPLE_DEG))
    bound = max(0.3, LINE_JUMP_MAX_DEG * spacing)
    for a, b in itertools.pairwise(samples):
        for j in range(6):
            vb, va = limits.violation(j, b[j]), limits.violation(j, a[j])
            assert vb == 0.0 or vb <= va
            assert abs(b[j] - a[j]) <= bound + 1e-9
    simulate_inside_caps(plan, fraction, cap, tool_cap)


@settings(max_examples=40)
@given(
    q0=configurations(),
    goal=configurations(),
    fraction=st.sampled_from([0.05, 0.25, 1.0]),
    cap=st.floats(5.0, 36.0),
)
def test_a_joint_path_without_kinematics_bounds_the_tool_travel_from_above(
    q0, goal, fraction, cap
) -> None:
    with_kin = Planner(
        limits=WIDE, lever_mm=LEVER, kinematics=ArmKinematics(), convention=lambda: None
    )
    without = Planner(limits=WIDE, lever_mm=LEVER, kinematics=None, convention=lambda: None)
    a = attempt(lambda: with_kin.plan_goto_joint(start_at(q0), point_at(goal)))
    if a is None:
        return
    b = without.plan_goto_joint(start_at(q0), point_at(goal))
    assert a.path.samples == b.path.samples
    assert b.kinematics_calls == 0
    assert b.tool_travel_mm >= a.tool_travel_mm - 1e-9
    assert b.metrics.p_mm >= a.metrics.p_mm - 1e-9
    # Each segment's bound is above its true travel (flange, tool frame 0).
    for x, y in itertools.pairwise(b.path.samples):
        true = float(np.linalg.norm(tool_matrix(y, ZERO)[:3, 3] - tool_matrix(x, ZERO)[:3, 3]))
        bound = sum(abs(y[j] - x[j]) * LEVER[j] * math.pi / 180.0 for j in range(6))
        assert true <= bound + 1e-9
    simulate_inside_caps(b, fraction, cap, 250.0)
