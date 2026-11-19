"""T5.2 acceptance (4) for ``backend/safety/monitors.py``: the monitors fault after exactly their
tick counts, reset on a good tick, and skip non-positive time differences (motion.md 4, 9.4, 10;
rulings 42 and 45; the stall monitor with the lag allowance of ruling 125(a)). Each monitor is also
run against a counter model written here."""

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
#
# motion.md 10 as it now stands (ruling 125(a)): with ``L`` the robot's tracking lag in ticks and
# ``W = STALL_WINDOW_TICKS + L``, over the last ``W`` changes ``cmd`` is the target's path length
# over the OLDEST 20 of them and ``moved`` the arm's over ALL ``W``; stalled when ``cmd >= 0.3``
# and ``moved < 0.2 * cmd``; nothing is decided before ``W + 1`` updates. Update ``n`` (from 0)
# brings change ``n`` (from update ``n - 1`` to ``n``), so at an update ``n >= W`` the window holds
# the changes ``n - W + 1 .. n`` and ``cmd`` the changes ``n - W + 1 .. n - L``. Every expected
# result below is worked out from that text. The comparison with an independent reference over
# whole motions is in ``tests/property/test_stall_properties.py``.

LAGS = [0, 1, 2, 7, 14]


def span(lag: int) -> int:
    """``W``."""
    return STALL_WINDOW_TICKS + lag


def feed_stall(mon: StallMonitor, pairs: list[tuple[tuple[float, ...], tuple[float, ...]]]):
    return [mon.update(g, m) for g, m in pairs]


def stall_series(
    g: list[float],
    m: list[float],
    j: int = 0,
    lag: int = 7,
    mon: StallMonitor | None = None,
) -> list[int | None]:
    """Feed one joint's series (``g`` and ``m`` of equal length) to a monitor with ``L = lag``."""
    mon = mon or StallMonitor(lag_ticks=lag)
    return [mon.update(six(a, j), six(b, j)) for a, b in zip(g, m, strict=True)]


def path_length(values: list[float]) -> Fraction:
    """The path length of a series, summed exactly (an independent reference of motion.md 10)."""
    return sum((Fraction(abs(b - a)) for a, b in itertools.pairwise(values)), Fraction(0))


def padded(values: list[float], lag: int) -> list[float]:
    """``values`` held at their last value to ``W + 1`` updates (one full window)."""
    return values + [values[-1]] * (span(lag) + 1 - len(values))


def test_without_a_lag_the_monitor_takes_seven_ticks_as_built() -> None:
    """motion.md 10 defines ``L`` only from the robot's thresholds,
    ``ceil(track_lag_s / TICK_PERIOD_S)``, and gives the monitor no default of its own: the loop
    always passes it (``tests/unit/control/test_loop.py`` shows that it does, for several
    thresholds). As built, ``StallMonitor()`` takes 7, the provisional ``TRACK_LAG_S`` (0.20 s) in
    ticks, which is the value motion.md 10 names for the provisional thresholds; pinned so that a
    change shows."""
    g = [0.1 * k for k in range(40)]
    still = [0.0] * 40
    assert stall_series(g, still, mon=StallMonitor()) == stall_series(g, still, lag=7)
    assert stall_series(g, still, mon=StallMonitor()).index(0) == 27


@pytest.mark.parametrize("bad", [-1, 1.5, 7.0, True, False, "7", None])
def test_the_lag_must_be_a_whole_number_from_zero_up(bad: object) -> None:
    with pytest.raises(ValueError, match="lag_ticks"):
        StallMonitor(lag_ticks=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("lag", [0, 1, 14, 100])
def test_any_whole_lag_from_zero_up_is_accepted(lag: int) -> None:
    g = [0.1 * k for k in range(span(lag) + 1)]
    assert stall_series(g, [0.0] * len(g), lag=lag) == [None] * span(lag) + [0]


@pytest.mark.parametrize("lag", LAGS)
def test_nothing_is_decided_before_w_plus_one_updates(lag: int) -> None:
    """Ruling 45 with the window of ruling 125(a). The target moves 0.1 deg per tick, the arm does
    not: the first ``W`` updates decide nothing, update ``W`` faults. The same with a target
    zigzagging 1 deg per tick (a path of up to ``W`` deg) on joint 3."""
    w = span(lag)
    results = stall_series([0.1 * k for k in range(w + 3)], [0.0] * (w + 3), 0, lag)
    assert results == [None] * w + [0] * 3
    zigzag = [float(k % 2) for k in range(w + 2)]
    assert stall_series(zigzag, [0.0] * (w + 2), 3, lag) == [None] * w + [3, 3]


@pytest.mark.parametrize("lag", LAGS)
@pytest.mark.parametrize("j", [0, 5])
def test_a_target_change_counts_towards_cmd_from_l_ticks_old_until_it_leaves_the_window(
    j: int, lag: int
) -> None:
    """One 1 deg step of the target at change ``k = W + 5`` (every update around it decides), the
    arm still: stalled exactly at the updates ``k + L`` to ``k + W - 1``, while the step is among
    the oldest 20 changes of the window; not while it is among the newest ``L``, not once it has
    left."""
    w = span(lag)
    k = w + 5
    total = k + w + 3
    g = [0.0] * k + [1.0] * (total - k)
    expected = [j if k + lag <= n <= k + w - 1 else None for n in range(total)]
    assert stall_series(g, [0.0] * total, j, lag) == expected


@pytest.mark.parametrize("lag", LAGS)
def test_an_arm_change_counts_towards_moved_from_the_update_that_brings_it(lag: int) -> None:
    """The target steps 1 deg at change ``k``; the arm takes the same step ``L`` ticks late, at
    change ``k + L`` (the edge of ruling 125(a)'s allowance): never stalled, because the arm's
    step counts towards ``moved`` from the update that brings it, the very update at which the
    target's enters ``cmd``. One tick later (change ``k + L + 1``) is beyond the allowance:
    stalled at update ``k + L`` only."""
    w = span(lag)
    k = w + 5
    total = k + w + 3
    g = [0.0] * k + [1.0] * (total - k)
    for d, stalled_at in ((lag, None), (lag + 1, k + lag)):
        m = [0.0] * (k + d) + [1.0] * (total - k - d)
        expected = [1 if n == stalled_at else None for n in range(total)]
        assert stall_series(g, m, 1, lag) == expected, d


@pytest.mark.parametrize("lag", LAGS)
def test_moved_spans_all_w_changes_and_no_more(lag: int) -> None:
    """The arm steps 1 deg at change ``k - 1``, one tick BEFORE the target's 1 deg step at change
    ``k``. While both are in the window the arm has moved as far as the target: no stall. At
    update ``k + W - 1`` the arm's step has just left the window and the target's is its oldest
    change, still in ``cmd``: stalled there, and only there."""
    w = span(lag)
    k = w + 5
    total = k + w + 3
    g = [0.0] * k + [1.0] * (total - k)
    m = [0.0] * (k - 1) + [1.0] * (total - k + 1)
    expected = [2 if n == k + w - 1 else None for n in range(total)]
    assert stall_series(g, m, 2, lag) == expected


B = 0.3 - 0.25  # exact (Sterbenz): 0.25 + B is exactly the double 0.3
assert 0.25 - B == 0.2  # 0.25 up, then B down, ends on the double 0.2


@pytest.mark.parametrize("lag", [0, 1, 7, 14])
@pytest.mark.parametrize("j", range(6))
def test_the_minimum_travel_is_a_path_length_exactly_at_and_beside(j: int, lag: int) -> None:
    """``cmd >= STALL_MIN_TRAVEL_DEG`` on the target's path over the oldest 20 changes: up 0.25
    and back down to 0.2 (changes 1 and 2, the oldest at the first decision) is a path of exactly
    the double 0.3 although the net change is only 0.2: armed, and with the arm still a stall at
    update ``W``. One unit in the last place less travel: not armed; one more: armed."""
    w = span(lag)
    at = padded([0.0, 0.25, 0.2], lag)
    assert path_length(at) == Fraction(STALL_MIN_TRAVEL_DEG)
    for second, armed in (
        (0.2, True),
        (math.nextafter(0.2, 1.0), False),
        (math.nextafter(0.2, 0.0), True),
    ):
        g = padded([0.0, 0.25, second], lag)
        assert (path_length(g) >= Fraction(STALL_MIN_TRAVEL_DEG)) is armed
        assert stall_series(g, [0.0] * (w + 1), j, lag) == [None] * w + [j if armed else None]


@pytest.mark.parametrize("lag", [0, 1, 7, 14])
@pytest.mark.parametrize("j", range(6))
def test_the_ratio_compares_path_lengths_exactly_at_and_beside(j: int, lag: int) -> None:
    """``moved < STALL_RATIO * cmd`` on path lengths: the target goes up 0.25 and back (changes 1
    and 2: ``cmd`` 0.5, net 0). The arm goes up 0.05 and back (a path of exactly 0.1 = 0.2 x 0.5,
    net 0), either at the same changes or at the newest two changes of the window at the first
    decision (``moved`` spans all ``W``): not a stall. One unit in the last place less on the
    arm's way out: a stall; one more: not."""
    w = span(lag)
    g = padded([0.0, 0.25, 0.0], lag)
    assert path_length(g) == Fraction(0.5)
    for out, stalled in (
        (0.05, False),
        (math.nextafter(0.05, 0.0), True),
        (math.nextafter(0.05, 1.0), False),
    ):
        early = padded([0.0, out, 0.0], lag)
        late = [0.0] * (w - 1) + [out, 0.0]  # changes W - 1 and W
        for m in (early, late):
            assert (path_length(m) < Fraction(STALL_RATIO) * path_length(g)) is stalled
            assert stall_series(g, m, j, lag) == [None] * w + [j if stalled else None], out


def stall_case(cmd: float, moved: float, lag: int = 7) -> int | None:
    """One change (change 1) of ``cmd`` for the target and ``moved`` for the arm on joint 1; the
    answer at the first decision (update ``W``), where change 1 is the oldest of the window."""
    pairs = [(Z6, Z6)] + [(six(cmd, 1), six(moved, 1))] * span(lag)
    return feed_stall(StallMonitor(lag_ticks=lag), pairs)[-1]


def test_stall_boundaries() -> None:
    assert stall_case(0.3, 0.0) == 1  # cmd == min travel: armed
    assert stall_case(math.nextafter(0.3, 0.0), 0.0) is None  # just below: not armed
    assert 0.2 * 0.5 == 0.1  # precondition: the ratio boundary is exact in floats
    assert stall_case(0.5, 0.1) is None  # moved == ratio * cmd: not a stall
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
    stall = StallMonitor(lag_ticks=7)
    first_over = next(n for n in range(1, 1000) if 2 * step * n > track)
    expected = first_over + TRACK_TICKS - 1
    for n in range(40):  # past the stall monitor's first decision (update 27)
        g, m = six(step * n, j), six(-step * n, j)
        result = tracking.update(g, m)
        assert result == (j if n >= expected else None), (n, result)
        assert stall.update(g, m) is None, n
    # 4.5 deg/s, the go-to's usual joint speed: caught after 0.3 s, half the stall window.
    if v_lim_deg_s == 4.5:
        assert expected == 10


def test_each_joint_is_judged_on_its_own_paths() -> None:
    """Joint 1 is stalled by itself; the other joints' travel never counts for it, and joint 4,
    stalled too, is not named while joint 1 is (the first stalled joint is returned)."""
    w = span(7)
    mon = StallMonitor(lag_ticks=7)
    out = []
    for k in range(w + 1):
        zig = 0.25 * (k % 2)
        g = (zig, zig, 0.0, 0.0, zig, 0.0)  # joints 0, 1 and 4 zigzag
        m = (zig, 0.0, 5.0 * k, 0.0, 0.0, 0.0)  # joint 0 follows, 1 and 4 do not; 2 moves alone
        out.append(mon.update(g, m))
    assert out == [None] * w + [1]
    mon = StallMonitor(lag_ticks=7)
    out = []
    for k in range(w + 1):
        zig = 0.25 * (k % 2)
        g = (zig, zig, 0.0, 0.0, zig, 0.0)
        m = (zig, zig, 0.0, 0.0, 0.0, 0.0)  # only joint 4 stalled
        out.append(mon.update(g, m))
    assert out == [None] * w + [4]


def test_a_non_finite_value_inside_the_window_as_built() -> None:
    """Not stated by motion.md 10 (the module's own rule, as built): a value that is not finite
    is reported at once; the changes it took part in (6 and 7) stay in the window, and the joint
    is reported again at every decision while they do: from update ``W`` (27), when the window is
    first full, to update ``7 + W - 1`` (33), after which both have left it."""
    w = span(7)
    m = [0.0] * (w + 10)
    m[6] = math.nan
    results = stall_series([0.0] * (w + 10), m, 2, 7)
    assert results[6] == 2  # at once
    assert results[:6] == [None] * 6
    assert results[7:w] == [None] * (w - 7)  # the window is not full yet
    assert results[w : w + 7] == [2] * 7  # changes 6 and 7 are in the window
    assert results[w + 7 :] == [None] * 3


def test_a_change_too_large_to_represent_is_reported_while_in_the_window() -> None:
    """As built (not stated by the specification): two finite readings whose difference
    overflows (``1e308`` to ``-1e308``) make a change that is not finite; the joint is reported
    while that change is anywhere in a full window, among its oldest 20 changes or its newest
    ``L``, and not before the window is full. The arm takes the target's finite step to ``1e308``
    so that only the overflowing change can be the reason."""
    w = span(7)
    # the change among the oldest 20 at the first decision: change 4
    g = [0.0] * 3 + [1e308, -1e308] + [-1e308] * w
    m = [0.0] * 3 + [1e308] * (w + 2)
    results = stall_series(g, m, 0, 7)
    assert results[:w] == [None] * w
    assert results[w : w + 4] == [0] * 4  # change 4 is in the window up to update 4 + W - 1
    assert results[w + 4 :] == [None] * (len(g) - w - 4)
    # the change among the newest L at the first decision: change W
    g = [0.0] * (w - 1) + [1e308, -1e308] + [-1e308] * w
    m = [0.0] * (w - 1) + [1e308] * (w + 2)
    results = stall_series(g, m, 0, 7)
    assert results[:w] == [None] * w
    assert results[w : 2 * w] == [0] * w
    assert results[2 * w :] == [None] * (len(g) - 2 * w)


def test_stall_names_the_first_stalled_joint() -> None:
    g = (0.0, 0.0, 1.0, 0.0, 1.0, 0.0)
    pairs = [(Z6, Z6)] + [(g, Z6)] * span(7)
    assert feed_stall(StallMonitor(lag_ticks=7), pairs)[-1] == 2


def test_stall_custom_window() -> None:
    """``window_ticks`` 5, minimum travel 1.0, ratio 0.5, ``L`` 2: ``W = 7``. Change 1 is the only
    one (1.0 for the target, 0.49 or 0.5 for the arm): decided at update 7."""

    def mon() -> StallMonitor:
        return StallMonitor(window_ticks=5, min_travel_deg=1.0, ratio=0.5, lag_ticks=2)

    pairs = [(Z6, Z6)] + [(six(1.0, 0), six(0.49, 0))] * 7
    assert feed_stall(mon(), pairs) == [None] * 7 + [0]
    pairs = [(Z6, Z6)] + [(six(1.0, 0), six(0.5, 0))] * 7
    assert feed_stall(mon(), pairs) == [None] * 8


def test_an_arm_that_follows_never_stalls() -> None:
    mon = StallMonitor(lag_ticks=7)
    for k in range(200):
        g = six(0.1 * k, 4)
        m = six(0.1 * k - 0.4, 4)  # lagging by a constant amount (4 ticks)
        assert mon.update(g, m) is None


@pytest.mark.parametrize("bad", [NAN, INF, -INF])
def test_a_non_finite_value_faults_the_stall_monitor_at_once(bad: float) -> None:
    mon = StallMonitor(lag_ticks=7)
    assert mon.update(Z6, Z6) is None
    assert mon.update(six(bad, 5), Z6) == 5
    mon = StallMonitor(lag_ticks=7)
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
