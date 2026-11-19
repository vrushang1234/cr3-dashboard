"""T5.2 acceptance (4) for ``backend/safety/monitors.py``: the monitors fault after exactly their
tick counts, reset on a good tick, and skip non-positive time differences (motion.md 4, 9.4, 10;
rulings 42 and 45). Each monitor is also run against a counter model written here."""

from __future__ import annotations

import itertools
import math
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from backend.safety.monitors import (
    REST_STEP_DEG,
    REST_TICKS,
    STALL_MIN_TRAVEL_DEG,
    STALL_RATIO,
    STALL_WINDOW_TICKS,
    TOOL_SPEED_FAULT_FACTOR,
    TOOL_SPEED_FAULT_TICKS,
    TRACK_TICKS,
    SettleDetector,
    StallMonitor,
    ToolSpeedMonitor,
    TrackingMonitor,
)

NAN = math.nan
INF = math.inf
Z6 = (0.0,) * 6
TRACK = (1.0, 1.9, 4.6, 8.2, 1.0, 1.0)


def six(value: float, j: int) -> tuple[float, ...]:
    out = [0.0] * 6
    out[j] = value
    return tuple(out)


def test_constants() -> None:
    assert TRACK_TICKS == 3
    assert STALL_WINDOW_TICKS == 20
    assert STALL_MIN_TRAVEL_DEG == 0.3
    assert STALL_RATIO == 0.2
    assert TOOL_SPEED_FAULT_FACTOR == 1.20
    assert TOOL_SPEED_FAULT_TICKS == 2
    assert REST_STEP_DEG == 0.015
    assert REST_TICKS == 7


# -- tracking ------------------------------------------------------------------------------------


@pytest.mark.parametrize("j", range(6))
def test_tracking_faults_on_exactly_the_third_consecutive_tick(j: int) -> None:
    mon = TrackingMonitor(TRACK)
    over = six(TRACK[j] + 0.01, j)
    assert mon.update(over, Z6) is None
    assert mon.update(over, Z6) is None
    assert mon.update(over, Z6) == j
    assert mon.update(over, Z6) == j  # and on every further tick while it lasts


def test_tracking_error_equal_to_the_threshold_is_not_over() -> None:
    mon = TrackingMonitor(TRACK)
    for _ in range(10):
        assert mon.update(six(1.0, 0), Z6) is None  # e == 1.0 == track: not "e > track"
    mon = TrackingMonitor(TRACK)
    just = six(math.nextafter(1.0, INF), 0)
    assert [mon.update(just, Z6) for _ in range(3)] == [None, None, 0]


def test_tracking_measures_the_absolute_difference_in_both_directions() -> None:
    mon = TrackingMonitor(TRACK)
    g = six(5.0, 2)
    m = six(5.0 + 4.7, 2)  # the arm ahead of the target by 4.7 > 4.6
    assert [mon.update(g, m) for _ in range(3)] == [None, None, 2]


def test_a_good_tick_resets_the_tracking_count() -> None:
    mon = TrackingMonitor(TRACK)
    over = six(1.5, 0)
    assert mon.update(over, Z6) is None
    assert mon.update(over, Z6) is None
    assert mon.update(Z6, Z6) is None  # good
    assert mon.update(over, Z6) is None
    assert mon.update(over, Z6) is None
    assert mon.update(over, Z6) == 0
    assert mon.update(Z6, Z6) is None  # a good tick after the fault resets it too
    assert mon.update(over, Z6) is None


def test_tracking_counts_ticks_on_which_any_joint_is_over() -> None:
    # Ruling 45: consecutive ticks on which any joint is over, not per joint.
    mon = TrackingMonitor(TRACK)
    assert mon.update(six(1.5, 0), Z6) is None
    assert mon.update(six(2.0, 1), Z6) is None
    assert mon.update(six(1.5, 5), Z6) == 5


def test_tracking_uses_each_joints_own_threshold() -> None:
    mon = TrackingMonitor(TRACK)
    for _ in range(5):
        assert mon.update(six(8.1, 3), Z6) is None  # under joint 3's 8.2
    mon = TrackingMonitor(TRACK)
    assert [mon.update(six(1.1, 4), Z6) for _ in range(3)] == [None, None, 4]


@pytest.mark.parametrize("ticks", [1, 2, 5])
def test_tracking_tick_count_parameter(ticks: int) -> None:
    mon = TrackingMonitor(TRACK, ticks=ticks)
    over = six(2.0, 0)
    results = [mon.update(over, Z6) for _ in range(ticks + 1)]
    assert results == [None] * (ticks - 1) + [0, 0]


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
@pytest.mark.parametrize("where", ["generated", "measured"])
def test_a_non_finite_value_faults_tracking_at_once(bad: float, where: str) -> None:
    mon = TrackingMonitor(TRACK)
    g, m = (six(bad, 3), Z6) if where == "generated" else (Z6, six(bad, 3))
    assert mon.update(g, m) == 3


@given(
    st.lists(st.tuples(st.integers(0, 5), st.floats(0.0, 3.0)), min_size=1, max_size=60),
    st.integers(1, 5),
)
def test_tracking_matches_a_counter_model(errors: list[tuple[int, float]], ticks: int) -> None:
    window = (1.0,) * 6
    mon = TrackingMonitor(window, ticks=ticks)
    count = 0
    for j, e in errors:
        over = e > 1.0
        count = count + 1 if over else 0
        result = mon.update(six(e, j), Z6)
        if count >= ticks:
            assert result == j
        else:
            assert result is None


# -- stall ---------------------------------------------------------------------------------------


def feed_stall(mon: StallMonitor, pairs: list[tuple[tuple[float, ...], tuple[float, ...]]]):
    return [mon.update(g, m) for g, m in pairs]


def test_stall_decides_nothing_before_the_21st_update_and_faults_on_it() -> None:
    # Ruling 45. The generator moves joint 0 by 0.1 per tick; the arm does not move.
    mon = StallMonitor()
    results = [mon.update(six(0.1 * k, 0), Z6) for k in range(21)]
    assert results[:20] == [None] * 20
    assert results[20] == 0


def test_stall_compares_with_exactly_twenty_updates_earlier() -> None:
    # The command steps from 0 to 1 between updates 1 and 2; the arm follows only at update 22.
    # At update 21 the comparison with update 1 (20 earlier) sees cmd 1, moved 0: a stall. A
    # comparison with update 2 (19 earlier) would see no command at all.
    mon = StallMonitor()
    pairs = [(Z6, Z6)] + [(six(1.0, 0), Z6)] * 20
    results = feed_stall(mon, pairs)
    assert results[:20] == [None] * 20
    assert results[20] == 0


def test_stall_window_of_twenty_not_more() -> None:
    # Same step, but the arm follows at update 21: compared with update 1 it moved fully.
    mon = StallMonitor()
    pairs = [(Z6, Z6)] + [(six(1.0, 0), Z6)] * 19 + [(six(1.0, 0), six(1.0, 0))]
    assert feed_stall(mon, pairs) == [None] * 21


def stall_case(cmd: float, moved: float) -> int | None:
    mon = StallMonitor()
    pairs = [(Z6, Z6)] + [(six(cmd, 1), six(moved, 1))] * 20
    return feed_stall(mon, pairs)[-1]


def test_stall_boundaries() -> None:
    assert stall_case(0.3, 0.0) == 1  # |cmd| == min travel: armed
    assert stall_case(math.nextafter(0.3, 0.0), 0.0) is None  # just below: not armed
    assert 0.2 * 0.5 == 0.1  # precondition: the ratio boundary is exact in floats
    assert stall_case(0.5, 0.1) is None  # moved == ratio * |cmd|: not a stall
    assert stall_case(0.5, math.nextafter(0.1, 0.0)) == 1  # just below: a stall
    assert stall_case(-0.5, -0.1) is None  # negative direction, followed
    assert stall_case(-0.5, -0.09) == 1
    # Ruling 122(a): an arm that moved the wrong way is the tracking monitor's to fault; the stall
    # monitor compares path lengths, and the arm's (0.5) is the command's (0.5).
    assert stall_case(0.5, -0.5) is None
    assert stall_case(-0.5, 0.5) is None
    assert stall_case(0.5, -0.09) == 1  # the wrong way and too little: still a stall


@pytest.mark.parametrize("j", range(6))
@pytest.mark.parametrize("v_lim_deg_s", [0.0, 4.5, 18.0])
def test_tracking_faults_an_arm_that_moves_the_wrong_way_on_the_tick_the_rule_gives(
    j: int, v_lim_deg_s: float
) -> None:
    """Ruling 122(a) hands the wrong-way arm to the tracking monitor (motion.md 10): the target
    moves at the joint's speed, the arm as fast the other way, so ``e`` grows by twice a tick's
    travel per tick. The fault comes on the third consecutive tick with ``e > track``, which the
    expected tick is computed from here; the stall monitor, fed the same ticks, says nothing."""
    track = 1.0 + 0.2 * v_lim_deg_s  # TRACK_MARGIN_DEG + TRACK_LAG_S * v_lim
    step = max(v_lim_deg_s, 1.0) * 0.030  # a joint "not meant to move" is pushed at 1 deg/s
    window = tuple(track if k == j else 1.0 for k in range(6))
    tracking = TrackingMonitor(window)
    stall = StallMonitor()
    first_over = next(n for n in range(1, 1000) if 2 * step * n > track)
    expected = first_over + TRACK_TICKS - 1
    for n in range(40):  # past the stall monitor's first decision (update 20)
        g, m = six(step * n, j), six(-step * n, j)
        result = tracking.update(g, m)
        assert result == (j if n >= expected else None), (n, result)
        assert stall.update(g, m) is None, n
    # 4.5 deg/s, the go-to's usual joint speed: caught after 0.3 s, half the stall window.
    if v_lim_deg_s == 4.5:
        assert expected == 10


def path_length(values: list[float]) -> Fraction:
    """The path length of a series, summed exactly (an independent reference of motion.md 10)."""
    return sum((Fraction(abs(b - a)) for a, b in itertools.pairwise(values)), Fraction(0))


def stall_series(
    g: list[float], m: list[float], j: int = 0, mon: StallMonitor | None = None
) -> list[int | None]:
    """Feed one joint's series (``g`` and ``m`` of equal length, 21 updates fill the window)."""
    mon = mon or StallMonitor()
    return [mon.update(six(a, j), six(b, j)) for a, b in zip(g, m, strict=True)]


def padded(values: list[float]) -> list[float]:
    """``values`` held at their last value to 21 updates (20 changes, one full window)."""
    return values + [values[-1]] * (21 - len(values))


B = 0.3 - 0.25  # exact (Sterbenz): 0.25 + B is exactly the double 0.3
assert 0.25 - B == 0.2  # 0.25 up, then B down, ends on the double 0.2


@pytest.mark.parametrize("j", range(6))
def test_the_minimum_travel_is_a_path_length_exactly_at_and_just_below(j: int) -> None:
    """``cmd >= STALL_MIN_TRAVEL_DEG`` on the path length: up 0.25 and back down to 0.2 is a path
    of exactly the double 0.3 although the net change is only 0.2 (the old rule's net change
    would not have armed). One unit in the last place less and the monitor is not armed."""
    up_down = padded([0.0, 0.25, 0.2])
    assert path_length(up_down) == Fraction(STALL_MIN_TRAVEL_DEG)
    assert stall_series(up_down, [0.0] * 21, j) == [None] * 20 + [j]
    short = padded([0.0, 0.25, math.nextafter(0.2, 1.0)])
    assert path_length(short) < Fraction(STALL_MIN_TRAVEL_DEG)
    assert stall_series(short, [0.0] * 21, j) == [None] * 21


@pytest.mark.parametrize("j", range(6))
def test_the_ratio_compares_path_lengths_exactly_at_and_just_below(j: int) -> None:
    """``moved < STALL_RATIO * cmd`` on path lengths: the target goes up 0.25 and back (path 0.5,
    net 0), the arm up 0.05 and back (path exactly 0.1 = 0.2 x 0.5, net 0): not a stall; one
    unit in the last place less on the arm's way out and back: a stall."""
    g = padded([0.0, 0.25, 0.0])
    assert path_length(g) == Fraction(0.5)
    at = padded([0.0, 0.05, 0.0])
    assert path_length(at) == Fraction(STALL_RATIO) * path_length(g)
    assert stall_series(g, at, j) == [None] * 21
    below = padded([0.0, math.nextafter(0.05, 0.0), 0.0])
    assert path_length(below) < Fraction(STALL_RATIO) * path_length(g)
    assert stall_series(g, below, j) == [None] * 20 + [j]


def test_nothing_is_decided_before_the_window_is_full_even_for_a_long_path() -> None:
    """A target zigzagging 1 deg per tick (path length 20 deg in the window) with the arm still:
    the first 20 updates (19 changes or fewer) decide nothing; the 21st faults."""
    g = [float(k % 2) for k in range(22)]
    results = stall_series(g, [0.0] * 22, 3)
    assert results[:20] == [None] * 20
    assert results[20:] == [3, 3]


def test_each_joint_is_judged_on_its_own_paths() -> None:
    """Joint 1 is stalled by itself; the other joints' travel never counts for it, and joint 4,
    stalled too, is not named while joint 1 is (the first stalled joint is returned)."""
    mon = StallMonitor()
    out = []
    for k in range(21):
        zig = 0.25 * (k % 2)
        g = (zig, zig, 0.0, 0.0, zig, 0.0)  # joints 0, 1 and 4 zigzag
        m = (zig, 0.0, 5.0 * k, 0.0, 0.0, 0.0)  # joint 0 follows, 1 and 4 do not; 2 moves alone
        out.append(mon.update(g, m))
    assert out == [None] * 20 + [1]
    mon = StallMonitor()
    out = []
    for k in range(21):
        zig = 0.25 * (k % 2)
        g = (zig, zig, 0.0, 0.0, zig, 0.0)
        m = (zig, zig, 0.0, 0.0, 0.0, 0.0)  # only joint 4 stalled
        out.append(mon.update(g, m))
    assert out == [None] * 20 + [4]


def test_a_change_leaves_the_window_after_exactly_twenty_more_updates() -> None:
    """One 1 deg step of the target at change 1 and nothing after: it is in the window for the
    updates 20 (the first decision) and not at update 21, so the stall is reported once."""
    g = [0.0] + [1.0] * 22
    assert stall_series(g, [0.0] * 23, 5) == [None] * 20 + [5, None, None]


def test_a_non_finite_value_inside_the_window_as_built() -> None:
    """Not stated by motion.md 10 (the module's own rule, as built): a value that is not finite
    is reported at once; the changes it took part in stay in the window, and the joint is
    reported again at every decision while they do (from update 20, when the window is first
    full, to update 26, after which both changes have left it)."""
    m = [0.0] * 30
    m[6] = math.nan
    results = stall_series([0.0] * 30, m, 2)
    assert results[6] == 2  # at once
    assert results[:6] == [None] * 6
    assert results[7:20] == [None] * 13  # the window is not full yet
    assert results[20:27] == [2] * 7  # changes 6 and 7 are in the window
    assert results[27:] == [None] * 3


def test_a_change_too_large_to_represent_is_reported_while_in_the_window() -> None:
    """As built (not stated by the specification): two finite readings whose difference
    overflows (``1e308`` to ``-1e308``) make a change that is not finite; the joint is reported
    while that change is in a full window, not before."""
    g = [0.0] * 3 + [1e308, -1e308] + [-1e308] * 20
    results = stall_series(g, [0.0] * 25, 0)
    assert results[:20] == [None] * 20
    assert results[20:24] == [0] * 4  # change 4 (1e308 to -1e308) is in the window
    assert results[24] is None


def test_stall_names_the_first_stalled_joint() -> None:
    mon = StallMonitor()
    g = (0.0, 0.0, 1.0, 0.0, 1.0, 0.0)
    pairs = [(Z6, Z6)] + [(g, Z6)] * 20
    assert feed_stall(mon, pairs)[-1] == 2


def test_stall_custom_window() -> None:
    mon = StallMonitor(window_ticks=5, min_travel_deg=1.0, ratio=0.5)
    pairs = [(Z6, Z6)] + [(six(1.0, 0), six(0.49, 0))] * 5
    assert feed_stall(mon, pairs) == [None] * 5 + [0]
    mon = StallMonitor(window_ticks=5, min_travel_deg=1.0, ratio=0.5)
    pairs = [(Z6, Z6)] + [(six(1.0, 0), six(0.5, 0))] * 5
    assert feed_stall(mon, pairs) == [None] * 6


def test_an_arm_that_follows_never_stalls() -> None:
    mon = StallMonitor()
    for k in range(200):
        g = six(0.1 * k, 4)
        m = six(0.1 * k - 0.4, 4)  # lagging by a constant amount
        assert mon.update(g, m) is None


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_a_non_finite_value_faults_the_stall_monitor_at_once(bad: float) -> None:
    mon = StallMonitor()
    assert mon.update(Z6, Z6) is None
    assert mon.update(six(bad, 5), Z6) == 5
    mon = StallMonitor()
    assert mon.update(Z6, six(bad, 2)) == 2


# -- tool speed ----------------------------------------------------------------------------------


def test_the_tool_speed_threshold_is_the_factor_times_the_configured_cap() -> None:
    # Ruling 42: the constructor takes the cap and applies the factor itself.
    assert ToolSpeedMonitor(250.0).threshold_mm_s == pytest.approx(300.0)
    assert ToolSpeedMonitor(100.0).threshold_mm_s == pytest.approx(120.0)


def test_tool_speed_faults_on_exactly_the_second_tick_over() -> None:
    mon = ToolSpeedMonitor(250.0)
    assert mon.last_speed_mm_s == 0.0
    assert mon.update((0.0, 0.0, 0.0), 1000) is None  # reference only
    assert mon.last_speed_mm_s == 0.0
    assert mon.update((301.0, 0.0, 0.0), 2000) is None  # 301 mm/s: first tick over
    assert mon.last_speed_mm_s == pytest.approx(301.0)
    assert mon.update((602.0, 0.0, 0.0), 3000) == pytest.approx(301.0)
    assert mon.update((903.0, 0.0, 0.0), 4000) == pytest.approx(301.0)


def test_tool_speed_equal_to_the_threshold_is_not_over() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    for k in range(1, 6):
        assert mon.update((300.0 * k, 0.0, 0.0), 1000 * k) is None  # exactly 300 mm/s
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    x = math.nextafter(300.0, INF)
    assert mon.update((x, 0.0, 0.0), 1000) is None
    assert mon.update((x + x, 0.0, 0.0), 2000) is not None


def test_tool_speed_is_the_three_dimensional_distance_over_the_controller_time() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((10.0, 20.0, 30.0), 100)
    mon.update((13.0, 24.0, 30.0), 108)  # 5 mm in 8 ms
    assert mon.last_speed_mm_s == pytest.approx(625.0)
    mon.update((13.0, 24.0, 30.0 + 1.2), 116)  # 1.2 mm in 8 ms
    assert mon.last_speed_mm_s == pytest.approx(150.0)


def test_a_good_tick_resets_the_tool_speed_count() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    assert mon.update((400.0, 0.0, 0.0), 1000) is None
    assert mon.update((500.0, 0.0, 0.0), 2000) is None  # 100 mm/s: good
    assert mon.update((900.0, 0.0, 0.0), 3000) is None
    assert mon.update((1300.0, 0.0, 0.0), 4000) == pytest.approx(400.0)
    assert mon.update((1310.0, 0.0, 0.0), 5000) is None


def test_a_zero_time_difference_is_skipped_neither_counting_nor_resetting() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    assert mon.update((400.0, 0.0, 0.0), 1000) is None  # over: count 1
    assert mon.update((400.0, 0.0, 0.0), 1000) is None  # dt == 0: skipped (does not reset)
    assert mon.update((800.0, 0.0, 0.0), 2000) == pytest.approx(400.0)  # count 2

    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    assert mon.update((400.0, 0.0, 0.0), 1000) is None  # count 1
    assert mon.update((400.0, 0.0, 0.0), 1000) is None  # skipped (does not count)
    assert mon.update((410.0, 0.0, 0.0), 2000) is None  # good: reset
    assert mon.update((810.0, 0.0, 0.0), 3000) is None  # count 1 again


def test_a_negative_time_difference_is_skipped() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 1000)
    assert mon.update((400.0, 0.0, 0.0), 2000) is None  # 400 mm/s: count 1
    # The controller's clock steps back: skipped, whatever position it carries.
    assert mon.update((400.0, 0.0, 0.0), 1500) is None
    # Whichever timestamp the skipped tick leaves as the reference (2000 or 1500), the next speed
    # is over the threshold (800 or 533 mm/s), so it is the second tick over: a fault.
    assert mon.update((1200.0, 0.0, 0.0), 3000) is not None


def test_a_skipped_tick_never_faults_by_itself() -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 1000)
    assert mon.update((400.0, 0.0, 0.0), 2000) is None
    assert mon.update((99999.0, 0.0, 0.0), 2000) is None  # dt == 0: no speed can be computed
    assert mon.update((99999.0, 0.0, 0.0), 500) is None  # dt < 0


@pytest.mark.parametrize("bad", [NAN, INF])
def test_a_non_finite_position_counts_as_over(bad: float) -> None:
    mon = ToolSpeedMonitor(250.0)
    mon.update((0.0, 0.0, 0.0), 0)
    assert mon.update((400.0, 0.0, 0.0), 1000) is None
    assert mon.update((bad, 0.0, 0.0), 2000) is not None
    assert mon.last_speed_mm_s == INF


@pytest.mark.parametrize("ticks", [1, 3])
def test_tool_speed_tick_count_parameter(ticks: int) -> None:
    mon = ToolSpeedMonitor(100.0, ticks=ticks)
    mon.update((0.0, 0.0, 0.0), 0)
    results = [mon.update((200.0 * k, 0.0, 0.0), 1000 * k) for k in range(1, ticks + 2)]
    assert [r is not None for r in results] == [False] * (ticks - 1) + [True, True]


@given(
    st.lists(
        st.tuples(st.floats(0.0, 20.0), st.integers(-10, 40)),  # move (mm), dt (ms)
        min_size=1,
        max_size=60,
    )
)
def test_tool_speed_matches_a_counter_model(steps: list[tuple[float, int]]) -> None:
    # Moves along x only, positions and timestamps chosen so the speed is computed the same way
    # whichever sample a skipped tick leaves as the reference: skipped ticks do not move.
    mon = ToolSpeedMonitor(250.0)
    x, t = 0.0, 1_000_000
    mon.update((x, 0.0, 0.0), t)
    count = 0
    for move, dt in steps:
        if dt <= 0:
            result = mon.update((x, 0.0, 0.0), t)  # skipped: same position, same time
            if count < 2:
                assert result is None  # a skipped tick never completes a fault
            continue
        x += move
        t += dt
        speed = move / (dt / 1000.0)
        count = count + 1 if speed > 300.0 else 0
        result = mon.update((x, 0.0, 0.0), t)
        if count >= 2:
            assert result == pytest.approx(speed)
        else:
            assert result is None


# -- settling ------------------------------------------------------------------------------------


def test_settled_after_eight_fresh_still_samples() -> None:
    # Ruling 45: the settle detector needs 8 fresh samples (7 still differences).
    det = SettleDetector()
    results = [det.update(Z6, True) for _ in range(9)]
    assert results == [False] * 7 + [True, True]


def test_a_change_of_exactly_the_step_counts_as_still() -> None:
    det = SettleDetector()
    assert REST_STEP_DEG == 0.015 - 0.0
    values = [0.0, 0.015] * 4
    results = [det.update(six(v, 2), True) for v in values]
    assert results == [False] * 7 + [True]


def test_a_change_just_over_the_step_restarts_the_count() -> None:
    det = SettleDetector()
    for _ in range(6):
        assert det.update(Z6, True) is False
    assert det.update(six(math.nextafter(0.015, 1.0), 4), True) is False  # moved
    # Counting starts again from that sample: 7 more still updates are needed.
    results = [det.update(six(math.nextafter(0.015, 1.0), 4), True) for _ in range(8)]
    assert results == [False] * 6 + [True, True]


def test_the_largest_joint_change_decides() -> None:
    det = SettleDetector()
    det.update(Z6, True)
    for _ in range(6):
        det.update(Z6, True)
    assert det.update((0.0, 0.0, 0.0, 0.0, 0.0, -0.02), True) is False


def test_a_stale_update_starts_the_count_again() -> None:
    det = SettleDetector()
    for _ in range(7):
        assert det.update(Z6, True) is False
    assert det.update(Z6, False) is False  # would have been the 8th: not fresh
    # After the stale tick at least six more fresh still updates are needed (seven or eight,
    # depending on whether the next fresh sample counts against the one before the stale tick;
    # the specification says only "from nothing"), and eight are always enough.
    results = [det.update(Z6, True) for _ in range(8)]
    assert results[:6] == [False] * 6
    assert results[7] is True


def test_settled_is_lost_when_the_arm_moves() -> None:
    det = SettleDetector()
    for _ in range(8):
        det.update(Z6, True)
    assert det.update(Z6, True) is True
    assert det.update(six(0.5, 0), True) is False


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_a_non_finite_sample_is_never_still(bad: float) -> None:
    det = SettleDetector()
    for _ in range(7):
        det.update(Z6, True)
    assert det.update(six(bad, 1), True) is False
    results = [det.update(Z6, True) for _ in range(8)]
    assert results[:6] == [False] * 6
    assert results[7] is True


def test_settle_parameters() -> None:
    det = SettleDetector(step_deg=0.5, ticks=2)
    assert [det.update(six(v, 0), True) for v in (0.0, 0.5, 1.0)] == [False, False, True]
