"""PLAN.md item 13 ("no lock-in") for the pure parts: limits, the jog path, its profile and the
guard (M5 section 10.2, ``test_limit_recovery``).

From any start, inside or outside the soft range, a jog toward the inside is accepted, and the
targets it generates, passed through the guard with the arm following, never increase the
violation and are never changed by the guard's limit rule; a jog toward the outside from outside
is refused. The same is then driven through ``MotionLoop.tick`` (``tests/looputil.py``): every
target the sink receives keeps the violation of every joint from growing, and an outward jog from
outside sends nothing.
"""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.path import jog_path, path_limits, path_metrics
from backend.control.profile import PathProfile
from backend.safety.guard import Thresholds, apply_guard, guard_window_deg
from backend.safety.limits import JOG_MIN_TRAVEL_DEG, JointLimits, jog_goal
from tests.looputil import WIRE_TOL, Event, StartSpec, check_outcome, run_script

TOL = 1e-9


@st.composite
def joint_limits(draw: st.DrawFn) -> JointLimits:
    lower, upper = [], []
    for _ in range(6):
        lo = draw(st.floats(-200.0, 0.0))
        lower.append(lo)
        upper.append(lo + draw(st.floats(20.0, 300.0)))
    margin = draw(st.floats(0.0, 5.0))
    return JointLimits(lower_deg=tuple(lower), upper_deg=tuple(upper), margin_deg=margin)  # type: ignore[arg-type]


@st.composite
def starts(draw: st.DrawFn) -> tuple[JointLimits, tuple[float, ...], int]:
    lim = draw(joint_limits())
    joint = draw(st.integers(0, 5))
    measured = []
    for j in range(6):
        lo, hi = lim.soft_lower(j), lim.soft_upper(j)
        where = draw(st.sampled_from(["inside", "below", "above", "on_lower", "on_upper"]))
        if where == "inside":
            measured.append(draw(st.floats(lo, hi)))
        elif where == "below":
            measured.append(lo - draw(st.floats(1e-6, 60.0)))
        elif where == "above":
            measured.append(hi + draw(st.floats(1e-6, 60.0)))
        else:
            measured.append(lo if where == "on_lower" else hi)
    return lim, tuple(measured), joint


@given(starts())
def test_from_outside_a_jog_inward_is_accepted_and_outward_refused(start) -> None:
    lim, measured, joint = start
    x = measured[joint]
    lo, hi = lim.soft_lower(joint), lim.soft_upper(joint)
    if x > hi:
        assert jog_path(measured, joint=joint, direction=-1, limits=lim) is not None
        assert jog_path(measured, joint=joint, direction=+1, limits=lim) is None
        assert jog_goal(lim, joint, +1, x) is None
    elif x < lo:
        assert jog_path(measured, joint=joint, direction=+1, limits=lim) is not None
        assert jog_path(measured, joint=joint, direction=-1, limits=lim) is None
        assert jog_goal(lim, joint, -1, x) is None
    else:
        for direction, room in ((+1, hi - x), (-1, x - lo)):
            path = jog_path(measured, joint=joint, direction=direction, limits=lim)
            assert (path is not None) is (room >= JOG_MIN_TRAVEL_DEG)


@settings(max_examples=60)
@given(
    start=starts(),
    fraction=st.floats(0.05, 1.0),
    lag=st.floats(0.0, 0.9),
    stop_at=st.one_of(st.none(), st.integers(0, 200)),
)
def test_an_inward_jog_never_increases_the_violation_and_the_guard_never_refuses_it(
    start, fraction, lag, stop_at
) -> None:
    lim, measured, joint = start
    x = measured[joint]
    lo, hi = lim.soft_lower(joint), lim.soft_upper(joint)
    if x > hi:
        direction = -1
    elif x < lo:
        direction = +1
    else:
        direction = -1 if x - lo >= hi - x else +1
    path = jog_path(measured, joint=joint, direction=direction, limits=lim)
    if path is None:
        return  # inside with no room either way is not possible with these limits, but be safe
    caps = (18.0,) * 6
    pl = path_limits(
        path_metrics(path, tool_travel_mm=(0.0,)),
        speed_fraction=fraction,
        joint_caps_deg_s=caps,
        tool_cap_mm_s=None,
        factor=1.0,
    )
    window = guard_window_deg(pl.v_lim_deg_s, Thresholds())
    profile = PathProfile(path.length, pl)
    previous = measured  # the first target follows the measured position
    arm = measured
    violation = lim.violation(joint, x)
    for tick in range(800):
        if stop_at is not None and tick == stop_at:
            profile.begin_stop()
        state = profile.step()
        g = path.at(state.s)
        # The generated targets never increase the violation of any joint.
        for j in range(6):
            assert lim.violation(j, g[j]) <= lim.violation(j, previous[j]) + TOL
        assert lim.violation(joint, g[joint]) <= violation + TOL
        violation = lim.violation(joint, g[joint])
        result = apply_guard(
            g, measured_deg=arm, previous_sent_deg=previous, window_deg=window, limits=lim
        )
        assert not result.abort
        assert result.target_deg is not None
        assert result.violated is False, (tick, g, arm, previous, result)
        previous = result.target_deg
        # The arm follows its target, closing a share (1 - lag) of the gap each tick; its steady
        # error lag * v * T / (1 - lag) stays well inside the guard window.
        arm = tuple(p + lag * (a - p) for a, p in zip(arm, previous, strict=True))
        if state.finished:
            break


# -- the loop-driven half: jogs through MotionLoop.tick --------------------------------------------


@settings(max_examples=60)
@given(start=starts(), fraction=st.sampled_from([0.05, 0.25, 1.0]), ticks=st.integers(1, 120))
def test_through_the_loop_an_inward_jog_runs_and_never_increases_a_violation(
    start, fraction, ticks
) -> None:
    lim, measured, joint = start
    x = measured[joint]
    lo, hi = lim.soft_lower(joint), lim.soft_upper(joint)
    inside_down = lo <= x <= hi and x - lo >= hi - x
    direction = -1 if (x > hi or inside_down) else +1
    script = [
        Event(start=StartSpec(kind="jog", joint=joint, direction=direction, fraction=fraction))
    ]
    script += [Event(heartbeat_age_ms=0.0) for _ in range(ticks)]
    outcome = run_script(script, q0=measured, limits=lim, tail=60)
    assert check_outcome(outcome) == []
    rig = outcome.rig
    assert rig.sends, "an inward jog was refused"
    assert not any(cause == "guard_violation" for _, cause, _ in rig.host.faults)
    previous = measured
    for _, q in rig.sends:
        for j in range(6):
            assert lim.violation(j, q[j]) <= lim.violation(j, previous[j]) + WIRE_TOL
        previous = q


@settings(max_examples=60)
@given(start=starts())
def test_through_the_loop_an_outward_jog_from_outside_sends_nothing(start) -> None:
    lim, measured, joint = start
    x = measured[joint]
    if lim.soft_lower(joint) <= x <= lim.soft_upper(joint):
        return
    direction = +1 if x > lim.soft_upper(joint) else -1
    script = [Event(start=StartSpec(kind="jog", joint=joint, direction=direction))]
    script += [Event(heartbeat_age_ms=0.0) for _ in range(10)]
    outcome = run_script(script, q0=measured, limits=lim, tail=10)
    assert outcome.rig.sink.sent == []
    assert len(outcome.rig.host.records) == 1
