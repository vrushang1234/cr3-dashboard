"""I3 of motion.md 19 for paths and their profile (T5.3 acceptance 2; M5 section 10.2).

For random paths, caps, tool travels and speed fractions, ``path_limits`` then ``PathProfile``
simulated to the end (and with a stop begun at a random tick): ``s`` never decreases and ends at
``S`` within 1e-6; per tick no joint moves more than ``v_lim * 0.030 * (1 + 1e-6)``;
``v_lim[j] <= fraction * cap[j]``; the tool travel per tick is at most
``fraction * tool cap * 0.030``. For a jog path with the jog caps of 9.2 the tool speed bound
``v_lim[j] * lever[j] * pi/180 <= f * Vt`` holds.

The loop-driven half (targets the sink receives) needs T5.7 and is added with it.
"""

from __future__ import annotations

import itertools
import math

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.control.path import JointPath, jog_path, path_limits, path_metrics
from backend.control.profile import TICK_PERIOD_S, PathProfile
from backend.safety.limits import JointLimits
from backend.safety.speed import jog_caps_deg_s, lever_arms_mm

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
