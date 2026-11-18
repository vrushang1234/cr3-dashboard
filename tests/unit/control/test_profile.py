"""T5.3 acceptance (2) to (5) for ``backend/control/profile.py``: the run, the planned stop (as
amended by ruling 38), the freeze, Ruckig errors, and ``profile_duration_s`` (motion.md 5.4;
ruling 40). The profile reads no clock, so everything here is simulated tick by tick."""

from __future__ import annotations

import math

import pytest

from backend.control.path import (
    JointPath,
    PathLimits,
    path_limits,
    path_metrics,
)
from backend.control.profile import (
    TICK_PERIOD_S,
    PathProfile,
    ProfileState,
    profile_duration_s,
)

T = TICK_PERIOD_S
REL = 1e-6
MAX_TICKS = 100_000


def limits_for(d_deg: float = 1.0, v_s: float = 18.0) -> PathLimits:
    """Limits as path_limits would make them for a path whose leading joint moves d deg/sample."""
    return PathLimits(
        v_s=v_s,
        a_s=90.0 / d_deg,
        j_s=900.0 / d_deg,
        a_stop_s=180.0 / d_deg,
        j_stop_s=1800.0 / d_deg,
        v_lim_deg_s=(v_s * d_deg, 0.0, 0.0, 0.0, 0.0, 0.0),
        tool_speed_mm_s=0.0,
    )


def run(profile: PathProfile, *, stop_at: int | None = None) -> list[ProfileState]:
    states = []
    for tick in range(MAX_TICKS):
        if stop_at is not None and tick == stop_at:
            profile.begin_stop()
        state = profile.step()
        states.append(state)
        if state.finished:
            return states
    raise AssertionError("the profile never finished")


def test_tick_period() -> None:
    assert TICK_PERIOD_S == 0.030


# -- the run ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("length", "d_deg", "v_s"),
    [(1.0, 30.0, 0.6), (10.0, 2.0, 9.0), (4.0, 0.5, 72.0), (1.0, 1e-3, 1000.0), (250.0, 2.0, 18.0)],
)
def test_the_run_rises_monotonically_to_the_end_within_its_limits(
    length: float, d_deg: float, v_s: float
) -> None:
    lim = limits_for(d_deg, v_s)
    states = run(PathProfile(length, lim))
    s_prev = 0.0
    for st in states:
        assert st.s >= s_prev  # never decreases
        assert st.s <= length  # clamped
        assert st.s - s_prev <= lim.v_s * T * (1 + REL)  # at most one period at v_s
        assert abs(st.v) <= lim.v_s * (1 + REL)
        assert abs(st.a) <= lim.a_s * (1 + REL)
        s_prev = st.s
    assert states[-1].finished
    assert states[-1].s == pytest.approx(length, abs=1e-6)
    assert all(not st.finished for st in states[:-1])


def test_a_finished_profile_returns_the_same_s_for_ever() -> None:
    profile = PathProfile(3.0, limits_for(2.0, 9.0))
    end = run(profile)[-1]
    for _ in range(50):
        again = profile.step()
        assert again.s == end.s
        assert (again.v, again.a, again.finished) == (0.0, 0.0, True)
    profile.begin_stop()  # nothing happens once finished
    assert profile.step().s == end.s


def test_a_zero_length_path_is_finished_at_once() -> None:
    # Ruling 40.
    state = PathProfile(0.0, limits_for()).step()
    assert state == ProfileState(s=0.0, v=0.0, a=0.0, finished=True)


@pytest.mark.parametrize("length", [-1e-9, -1.0, math.nan, math.inf])
def test_an_invalid_length_is_refused(length: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        PathProfile(length, limits_for())
    with pytest.raises(ValueError, match=r"."):
        profile_duration_s(length, limits_for())


@pytest.mark.parametrize("field", ["v_s", "a_s", "j_s", "a_stop_s", "j_stop_s"])
@pytest.mark.parametrize("bad", [0.0, -1.0, math.nan, math.inf])
def test_an_invalid_limit_is_refused(field: str, bad: float) -> None:
    values = {
        "v_s": 1.0,
        "a_s": 1.0,
        "j_s": 1.0,
        "a_stop_s": 1.0,
        "j_stop_s": 1.0,
        "v_lim_deg_s": (1.0,) * 6,
        "tool_speed_mm_s": 0.0,
    }
    values[field] = bad
    lim = PathLimits(**values)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match=r"."):
        PathProfile(1.0, lim)
    with pytest.raises(ValueError, match=r"."):
        profile_duration_s(1.0, lim)


@pytest.mark.parametrize("period", [0.0, -0.03, math.nan, math.inf])
def test_an_invalid_period_is_refused(period: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        PathProfile(1.0, limits_for(), period_s=period)


def test_another_period_advances_by_that_period() -> None:
    lim = limits_for(1.0, 10.0)
    fast = run(PathProfile(5.0, lim, period_s=0.010))
    slow = run(PathProfile(5.0, lim, period_s=0.030))
    assert len(fast) * 0.010 == pytest.approx(len(slow) * 0.030, abs=0.031)


# -- duration (acceptance 5) -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("length", "d_deg", "v_s"),
    [(1.0, 30.0, 0.6), (10.0, 2.0, 9.0), (4.0, 0.5, 72.0), (0.01, 1.0, 18.0), (250.0, 2.0, 18.0)],
)
def test_duration_equals_the_simulated_ticks_within_one_period(
    length: float, d_deg: float, v_s: float
) -> None:
    lim = limits_for(d_deg, v_s)
    ticks = len(run(PathProfile(length, lim)))
    assert abs(profile_duration_s(length, lim) - ticks * T) <= T


def test_duration_of_a_cruise_dominated_path() -> None:
    # 100 samples at 10 samples/s with a = 90, j = 900: about 10 s plus ramp time (0.2 s).
    lim = limits_for(1.0, 10.0)
    assert profile_duration_s(100.0, lim) == pytest.approx(
        100.0 / 10.0 + 10.0 / 90.0 + 0.1, abs=0.05
    )


# -- the planned stop (acceptance 3, ruling 38) ----------------------------------------------------


def stop_bounds(state: ProfileState, lim: PathLimits) -> tuple[float, float, float]:
    """The peak speed ruling 38 allows, and the time and distance bounds of acceptance 3 for it.

    A stop begun while accelerating must first bring the acceleration to zero within the stop's
    jerk limit; the speed rises meanwhile by a^2 / (2 j). Criterion 3's bounds are evaluated for
    that peak speed, plus the time and distance of bringing the acceleration to zero.
    """
    a_pos = max(0.0, state.a)
    j = lim.j_stop_s
    a = lim.a_stop_s
    v_peak = min(lim.v_s, state.v + a_pos * a_pos / (2 * j))
    t_ramp = a_pos / j
    time_bound = t_ramp + v_peak / a + a / j + 2 * T
    dist_bound = v_peak * t_ramp + v_peak / 2 * (v_peak / a + a / j) + v_peak * T
    return v_peak, time_bound, dist_bound


def check_stop(length: float, lim: PathLimits, stop_at: int) -> None:
    profile = PathProfile(length, lim)
    before = run_until(profile, stop_at)
    if before.finished:
        return
    profile.begin_stop()
    assert profile.stopping is True
    v_peak, time_bound, dist_bound = stop_bounds(before, lim)
    states = run(profile)
    s_prev = before.s
    for st in states:
        assert st.s >= s_prev
        assert st.s <= length
        assert st.v <= lim.v_s * (1 + REL)  # ruling 38: never above the profile's own limit
        assert st.v <= v_peak * (1 + REL) + 1e-12  # ... nor above what zeroing a requires
        s_prev = st.s
    assert len(states) * T <= time_bound + 1e-9
    assert states[-1].s - before.s <= dist_bound * (1 + REL) + 1e-12
    for _ in range(5):
        assert profile.step().s == states[-1].s


def run_until(profile: PathProfile, ticks: int) -> ProfileState:
    state = ProfileState(s=0.0, v=0.0, a=0.0, finished=False)
    for _ in range(ticks):
        state = profile.step()
        if state.finished:
            break
    return state


def test_a_stop_at_every_tick_finishes_within_the_time_and_distance() -> None:
    # 10 deg/sample path at 18 deg/s: accelerating, cruising and decelerating ticks, every one.
    lim = limits_for(10.0, 1.8)
    ticks = len(run(PathProfile(10.0, lim)))
    assert ticks > 150  # precondition: a long cruise
    for stop_at in range(ticks):
        check_stop(10.0, lim, stop_at)


@pytest.mark.parametrize(("d_deg", "v_s"), [(1.0, 36.0), (2.0, 0.45), (0.25, 4.0), (30.0, 0.03)])
def test_stop_bounds_at_other_speeds(d_deg: float, v_s: float) -> None:
    lim = limits_for(d_deg, v_s)
    length = 3.0
    ticks = len(run(PathProfile(length, lim)))
    # Every tick of the ramps, a sample of the cruise.
    chosen = {*range(min(ticks, 40)), *range(max(0, ticks - 40), ticks), *range(0, ticks, 25)}
    for stop_at in sorted(chosen):
        check_stop(length, lim, stop_at)


def test_a_stop_from_cruise_meets_the_criterion_as_worded() -> None:
    # At cruise (a = 0): within v/a + a/j + 2 periods, within v/2 (v/a + a/j) + v T, and never
    # faster than at begin_stop. From 36 deg/s with a = 180, j = 1800: 0.3 s and 5.4 deg.
    lim = limits_for(1.0, 36.0)
    profile = PathProfile(100.0, lim)
    before = run_until(profile, 40)
    assert before.v == pytest.approx(36.0)
    assert abs(before.a) < 1e-9
    profile.begin_stop()
    states = run(profile)
    assert all(st.v <= before.v * (1 + REL) for st in states)
    assert len(states) * T <= 36.0 / 180.0 + 180.0 / 1800.0 + 2 * T + 1e-9
    assert states[-1].s - before.s <= 5.4 + 36.0 * T + 1e-9


def test_begin_stop_is_idempotent() -> None:
    lim = limits_for(10.0, 1.8)
    once, twice = PathProfile(10.0, lim), PathProfile(10.0, lim)
    run_until(once, 7)
    run_until(twice, 7)
    once.begin_stop()
    twice.begin_stop()
    twice.begin_stop()
    a, b = [], []
    for _ in range(40):
        a.append(once.step())
        twice.begin_stop()
        b.append(twice.step())
    assert a == b


def test_stopping_is_false_until_begin_stop() -> None:
    profile = PathProfile(10.0, limits_for())
    assert profile.stopping is False
    profile.step()
    assert profile.stopping is False
    profile.begin_stop()
    assert profile.stopping is True
    assert profile.error is None


def test_a_stop_near_the_end_never_passes_the_end() -> None:
    length = 2.0
    lim = limits_for(1.0, 36.0)
    for stop_at in range(40):
        profile = PathProfile(length, lim)
        run_until(profile, stop_at)
        profile.begin_stop()
        assert all(st.s <= length for st in run(profile))


# -- freeze ----------------------------------------------------------------------------------------


def test_freeze_holds_the_present_position_for_ever() -> None:
    profile = PathProfile(10.0, limits_for(1.0, 18.0))
    before = run_until(profile, 12)
    assert before.v > 0
    profile.freeze()
    state = profile.step()
    assert state == ProfileState(s=before.s, v=0.0, a=0.0, finished=True)
    for _ in range(10):
        assert profile.step() == state
    profile.begin_stop()
    assert profile.step() == state


def test_freeze_during_a_stop() -> None:
    profile = PathProfile(10.0, limits_for(1.0, 18.0))
    run_until(profile, 30)
    profile.begin_stop()
    mid = profile.step()
    profile.freeze()
    assert profile.step() == ProfileState(s=mid.s, v=0.0, a=0.0, finished=True)


def test_freeze_before_the_first_step() -> None:
    profile = PathProfile(10.0, limits_for())
    profile.freeze()
    assert profile.step() == ProfileState(s=0.0, v=0.0, a=0.0, finished=True)


# -- Ruckig errors (acceptance 4) ------------------------------------------------------------------


def absurd_limits() -> PathLimits:
    # Finite and positive, so the constructor accepts them, but far outside what Ruckig can solve.
    return PathLimits(
        v_s=1e300,
        a_s=1e-300,
        j_s=1e300,
        a_stop_s=1.0,
        j_stop_s=1.0,
        v_lim_deg_s=(1.0,) * 6,
        tool_speed_mm_s=0.0,
    )


def test_a_ruckig_error_never_escapes_step() -> None:
    profile = PathProfile(1.0, absurd_limits())
    state = profile.step()
    assert state.finished is True
    assert (state.v, state.a) == (0.0, 0.0)
    assert profile.error is not None
    assert profile.error != ""
    for _ in range(5):
        assert profile.step() == state
    profile.begin_stop()
    assert profile.step() == state


def test_profile_duration_of_an_unsolvable_profile_raises_value_error() -> None:
    with pytest.raises(ValueError, match=r"."):
        profile_duration_s(1.0, absurd_limits())


def test_an_error_in_the_stop_is_caught_too() -> None:
    lim = PathLimits(
        v_s=10.0,
        a_s=90.0,
        j_s=900.0,
        a_stop_s=1e-300,
        j_stop_s=1e300,
        v_lim_deg_s=(10.0,) * 6,
        tool_speed_mm_s=0.0,
    )
    profile = PathProfile(50.0, lim)
    before = run_until(profile, 20)
    profile.begin_stop()
    states = [profile.step() for _ in range(20)]  # must not raise
    if profile.error is not None:
        assert states[-1].finished
        assert states[-1].s >= before.s
        assert all(st == states[-1] for st in states[states.index(states[-1]) :])


# -- a real jog path's profile ---------------------------------------------------------------------


def test_a_jog_profile_moves_the_joint_at_most_v_lim_per_tick() -> None:
    path = JointPath(samples=((0.0,) * 6, (100.0, 0.0, 0.0, 0.0, 0.0, 0.0)))
    metrics = path_metrics(path, tool_travel_mm=(0.0,))
    lim = path_limits(
        metrics,
        speed_fraction=1.0,
        joint_caps_deg_s=(14.9, 14.9, 18.0, 18.0, 18.0, 18.0),
        tool_cap_mm_s=None,
        factor=1.0,
    )
    assert lim.v_lim_deg_s[0] == pytest.approx(14.9)
    q_prev = path.at(0.0)
    for st in run(PathProfile(path.length, lim)):
        q = path.at(st.s)
        assert abs(q[0] - q_prev[0]) <= lim.v_lim_deg_s[0] * T * (1 + REL)
        assert q[1:] == (0.0,) * 5
        q_prev = q
    assert q_prev[0] == pytest.approx(100.0, abs=1e-6 * 100.0)
