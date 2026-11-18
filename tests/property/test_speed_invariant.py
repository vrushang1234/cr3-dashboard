"""I3 of motion.md 19 for paths and their profile (T5.3 acceptance 2; M5 section 10.2).

For random paths, caps, tool travels and speed fractions, ``path_limits`` then ``PathProfile``
simulated to the end (and with a stop begun at a random tick): ``s`` never decreases and ends at
``S`` within 1e-6; per tick no joint moves more than ``v_lim * 0.030 * (1 + 1e-6)``;
``v_lim[j] <= fraction * cap[j]``; the tool travel per tick is at most
``fraction * tool cap * 0.030``. For a jog path with the jog caps of 9.2 the tool speed bound
``v_lim[j] * lever[j] * pi/180 <= f * Vt`` holds.

The loop-driven half drives ``MotionLoop.tick`` (``tests/looputil.py``) with jogs and planned
paths, stops begun at any tick, and late and skipped ticks, and checks every target the sink
received: per sending tick no joint moves more than its ``v_lim * 0.030``.
"""

from __future__ import annotations

import itertools
import math

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.path import JointPath, jog_path, path_limits, path_metrics
from backend.control.profile import TICK_PERIOD_S, PathProfile
from backend.safety.limits import JointLimits
from backend.safety.speed import jog_caps_deg_s, lever_arms_mm
from tests.looputil import WIRE_TOL as WIRE
from tests.looputil import Event, StartSpec, check_outcome, run_script

T = TICK_PERIOD_S
REL = 1e-6
ABS = 1e-9
MAX_TICKS = 40_000
CR3_LEVER_BASE_MM = (758.4, 758.4, 484.4, 221.0, 105.0, 0.0)


@st.composite
def paths(draw: st.DrawFn) -> tuple[JointPath, tuple[float, ...]]:
    n = draw(st.integers(2, 6))
    q = [tuple(draw(st.floats(-50.0, 50.0)) for _ in range(6))]
    for _ in range(n - 1):
        step = [draw(st.one_of(st.just(0.0), st.floats(-3.0, 3.0))) for _ in range(6)]
        q.append(tuple(a + b for a, b in zip(q[-1], step, strict=True)))
    travel = tuple(draw(st.floats(0.0, 20.0)) for _ in range(n - 1))
    return JointPath(samples=tuple(q)), travel  # type: ignore[arg-type]


def tool_travel_between(travel: tuple[float, ...], s0: float, s1: float) -> float:
    """Tool travel from s0 to s1 with travel[i] per unit of s in segment i (linear inside)."""
    total = 0.0
    for i, p in enumerate(travel):
        overlap = max(0.0, min(s1, i + 1.0) - max(s0, float(i)))
        total += overlap * p
    return total


def simulate(profile: PathProfile, stop_at: int | None) -> list[float]:
    positions = [0.0]
    for tick in range(MAX_TICKS):
        if stop_at is not None and tick == stop_at:
            profile.begin_stop()
        state = profile.step()
        positions.append(state.s)
        if state.finished:
            return positions
    raise AssertionError("the profile never finished")


@settings(max_examples=200)
@given(
    data=paths(),
    fraction=st.floats(0.05, 1.0),
    caps=st.tuples(*[st.floats(5.0, 36.0)] * 6),
    tool_cap=st.one_of(st.none(), st.floats(20.0, 250.0)),
    factor=st.sampled_from([1.0, 0.95]),
    stop_at=st.one_of(st.none(), st.integers(0, 400)),
)
def test_every_tick_stays_inside_the_caps(data, fraction, caps, tool_cap, factor, stop_at) -> None:
    path, travel = data
    metrics = path_metrics(path, tool_travel_mm=travel)
    if metrics.d_deg < 1e-6:
        return
    limits = path_limits(
        metrics,
        speed_fraction=fraction,
        joint_caps_deg_s=caps,
        tool_cap_mm_s=tool_cap,
        factor=factor,
    )
    for j in range(6):
        assert limits.v_lim_deg_s[j] <= fraction * caps[j] * (1 + 1e-12)
        assert limits.v_lim_deg_s[j] <= 36.0
    if tool_cap is not None:
        assert limits.tool_speed_mm_s <= fraction * tool_cap * (1 + 1e-12)
    positions = simulate(PathProfile(path.length, limits), stop_at)
    for a, b in itertools.pairwise(positions):
        assert b >= a  # s never decreases
        qa, qb = path.at(a), path.at(b)
        for j in range(6):
            assert abs(qb[j] - qa[j]) <= limits.v_lim_deg_s[j] * T * (1 + REL) + ABS
        if tool_cap is not None:
            assert tool_travel_between(travel, a, b) <= fraction * tool_cap * T * (1 + REL) + ABS
    if stop_at is None:
        assert positions[-1] == path.length or abs(positions[-1] - path.length) <= 1e-6


@settings(max_examples=200)
@given(
    measured=st.tuples(*[st.floats(-160.0, 160.0)] * 6),
    joint=st.integers(0, 5),
    direction=st.sampled_from([1, -1]),
    fraction=st.floats(0.05, 1.0),
    joint_cap=st.floats(1.0, 36.0),
    tool_cap=st.floats(10.0, 250.0),
    reach=st.one_of(st.just(0.0), st.floats(1e-3, 500.0)),  # subnormal: see test_speed.py
    tool_offset=st.one_of(st.just(0.0), st.floats(1e-3, 300.0)),
    stop_at=st.one_of(st.none(), st.integers(0, 300)),
)
def test_a_jog_keeps_the_tool_inside_the_tool_cap(
    measured, joint, direction, fraction, joint_cap, tool_cap, reach, tool_offset, stop_at
) -> None:
    limits = JointLimits(lower_deg=(-170.0,) * 6, upper_deg=(170.0,) * 6, margin_deg=2.0)
    path = jog_path(measured, joint=joint, direction=direction, limits=limits)
    if path is None:
        return
    lever = lever_arms_mm(CR3_LEVER_BASE_MM, tool_offset_mm=tool_offset, reach_mm=reach)
    caps = jog_caps_deg_s(joint_cap, tool_cap, lever)
    metrics = path_metrics(path, tool_travel_mm=(0.0,))
    pl = path_limits(
        metrics, speed_fraction=fraction, joint_caps_deg_s=caps, tool_cap_mm_s=None, factor=1.0
    )
    for j in range(6):
        # I3 for a jog.
        assert pl.v_lim_deg_s[j] * lever[j] * math.pi / 180.0 <= fraction * tool_cap * (1 + 1e-9)
        assert pl.v_lim_deg_s[j] <= fraction * min(joint_cap, 36.0) * (1 + 1e-12)
        if j != joint:
            assert pl.v_lim_deg_s[j] == 0.0
    # Keep the simulation short: the first stretch of a long jog shows the per-tick bound.
    profile = PathProfile(path.length, pl)
    previous = path.at(0.0)
    for tick in range(min(MAX_TICKS, 3000)):
        if stop_at is not None and tick == stop_at:
            profile.begin_stop()
        state = profile.step()
        q = path.at(state.s)
        for j in range(6):
            assert abs(q[j] - previous[j]) <= pl.v_lim_deg_s[j] * T * (1 + REL) + ABS
            if j != joint:
                assert q[j] == measured[j]
        previous = q
        if state.finished:
            break


# -- the loop-driven half: the targets the sink receives from MotionLoop.tick ----------------------


@settings(max_examples=80)
@given(
    joint=st.integers(0, 5),
    direction=st.sampled_from([1, -1]),
    fraction=st.sampled_from([0.05, 0.25, 0.5, 1.0]),
    caps=st.tuples(*[st.floats(5.0, 36.0)] * 6),
    stop_at=st.one_of(st.none(), st.integers(0, 120)),
    dts=st.lists(st.sampled_from([12, 30, 30, 30, 45, 60, 90, 140]), min_size=1, max_size=20),
)
def test_a_jogs_targets_stay_inside_its_caps_per_tick_whatever_the_timing(
    joint, direction, fraction, caps, stop_at, dts
) -> None:
    # I3 for a jog: per sending tick no joint moves more than v_lim * T, v_lim <= f * cap, and
    # only the jogged joint moves; late and skipped ticks do not make a target jump.
    script = [
        Event(start=StartSpec(kind="jog", joint=joint, direction=direction, fraction=fraction))
    ]
    script += [Event(heartbeat_age_ms=0.0, dt_ms=dts[k % len(dts)]) for k in range(150)]
    if stop_at is not None:
        script[stop_at].end = "mine"
    outcome = run_script(script, caps=caps, tail=60)
    assert check_outcome(outcome) == []
    targets = [q for _, q in outcome.rig.sends]
    start = outcome.rig.log[0].sample.q_actual_deg
    v_lim = fraction * caps[joint]
    previous = start
    for q in targets:
        for j in range(6):
            if j != joint:
                assert q[j] == pytest.approx(start[j], abs=WIRE)
        assert abs(q[joint] - previous[joint]) <= v_lim * T * (1 + REL) + 2 * WIRE
        previous = q


@settings(max_examples=60)
@given(
    delta=st.tuples(*[st.floats(-15.0, 15.0)] * 6),
    segments=st.integers(1, 8),
    fraction=st.sampled_from([0.05, 0.25, 0.5, 1.0]),
    cap=st.floats(5.0, 36.0),
    stop_at=st.one_of(st.none(), st.integers(0, 120)),
    dts=st.lists(st.sampled_from([12, 30, 30, 45, 90, 140]), min_size=1, max_size=10),
)
def test_a_plans_targets_stay_inside_its_caps_per_tick(
    delta, segments, fraction, cap, stop_at, dts
) -> None:
    script = [
        Event(
            start=StartSpec(
                kind="plan", hold=False, delta=delta, segments=segments, fraction=fraction
            )
        )
    ]
    script += [Event(dt_ms=dts[k % len(dts)]) for k in range(150)]
    if stop_at is not None:
        script[stop_at].end = "mine"
    outcome = run_script(script, plan_cap=cap, tail=60)
    assert check_outcome(outcome) == []
    targets = [q for _, q in outcome.rig.sends]
    if max(abs(d) for d in delta) < 1e-6:
        assert targets == []
        return
    previous = outcome.rig.log[0].sample.q_actual_deg
    for q in targets:
        for j in range(6):
            # Each joint's share of the one path speed: |delta_j| / max |delta| of f * cap * 0.95.
            v_lim = 0.95 * fraction * cap * abs(delta[j]) / max(abs(d) for d in delta)
            assert v_lim <= fraction * cap
            assert abs(q[j] - previous[j]) <= v_lim * T * (1 + REL) + 2 * WIRE
        previous = q
