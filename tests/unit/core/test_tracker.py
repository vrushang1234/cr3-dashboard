"""T2.2 criteria 5 and 6: the feedback tracker of core.md 4.3 with constructed packets and clocks."""  # noqa: E501

from __future__ import annotations

import dataclasses
import statistics
import time
import tracemalloc

import pytest

from backend.core.snapshot import FeedbackView
from backend.core.tracker import (
    FRESH_MAX_AGE_MS,
    FRESH_MAX_LAG_MS,
    LAG_WINDOW_S,
    REST_SPEED_DEG_S,
    REST_TIME_MS,
    FeedbackTracker,
    is_fresh,
)
from backend.robot.feedback import FeedbackPacket, decode
from tests.support import pack_packet

MS = 1_000_000
S = 1_000_000_000


def packet(timestamp_ms: int, qd: tuple[float, ...] = (0.0,) * 6) -> FeedbackPacket:
    return decode(
        pack_packet({"timestamp_ms": timestamp_ms, "qd_actual_deg_s": qd, "robot_mode": 5})
    )


def feed(
    tracker: FeedbackTracker,
    count: int,
    *,
    start_rx_ms: float = 1000.0,
    period_ms: float = 8.0,
    offset_ms: float = 100.0,  # noqa: ARG001
    first_ts: int = 5000,
) -> list[FeedbackView]:
    """`count` packets, controller clock running at host speed, constant offset."""
    views = []
    for k in range(count):
        rx_ms = start_rx_ms + k * period_ms
        views.append(tracker.accept(packet(first_ts + round(k * period_ms)), round(rx_ms * MS)))
    return views


def test_the_constants() -> None:
    assert FRESH_MAX_AGE_MS == 100.0
    assert FRESH_MAX_LAG_MS == 50.0
    assert LAG_WINDOW_S == 30.0
    assert REST_SPEED_DEG_S == 0.5
    assert REST_TIME_MS == 200.0


def test_sequence_connection_and_first_packet() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    views = feed(tracker, 3)
    assert [v.packet_seq for v in views] == [1, 2, 3]
    assert {v.connection for v in views} == {1}
    assert views[0].controller_dt_ms == 0
    assert views[0].lag_ms == 0.0
    assert [v.controller_dt_ms for v in views[1:]] == [8, 8]
    assert views[0].t_rx_ns == 1000 * MS
    assert views[2].packet.timestamp_ms == 5016
    tracker.new_connection()
    after = feed(tracker, 2, start_rx_ms=2000.0, first_ts=9000)
    assert [v.packet_seq for v in after] == [4, 5]  # packets since server start
    assert {v.connection for v in after} == {2}
    assert after[0].controller_dt_ms == 0  # first packet of a connection


def test_steady_stream_has_zero_lag() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    assert all(v.lag_ms == 0.0 for v in feed(tracker, 200))


def test_lag_is_the_offset_above_the_window_minimum() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(1000), 1100 * MS)  # off = 100
    v = tracker.accept(packet(1008), 1128 * MS)  # off = 120: 20 ms late
    assert v.lag_ms == pytest.approx(20.0)
    assert v.controller_dt_ms == 8
    v = tracker.accept(packet(1016), 1136 * MS)  # off = 120 again
    assert v.lag_ms == pytest.approx(20.0)
    v = tracker.accept(packet(1024), 1124 * MS + 0)  # off = 100: baseline again
    assert v.lag_ms == pytest.approx(0.0)
    v = tracker.accept(packet(1032), 1120 * MS)  # off = 88: a new minimum
    assert v.lag_ms == 0.0
    v = tracker.accept(packet(1040), 1140 * MS)  # off = 100: 12 above the new minimum
    assert v.lag_ms == pytest.approx(12.0)


def test_lag_is_never_negative() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    for k, jitter in enumerate([0, 5, -3, 12, -9, 0, 40, -40, 7]):
        v = tracker.accept(packet(1000 + 8 * k), (1100 + 8 * k + jitter + 100) * MS)
        assert v.lag_ms >= 0.0


def test_the_baseline_forgets_after_thirty_seconds() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(0), 1000 * MS)  # off = 1000 (the minimum)
    # Afterwards every packet is 20 ms later than that, steadily, one every 100 ms.
    lags: dict[float, float] = {}
    for k in range(1, 400):
        rx_ms = 1000 + 100 * k + 20
        v = tracker.accept(packet(100 * k), rx_ms * MS)
        lags[(rx_ms - 1000) / 1000.0] = v.lag_ms
    assert lags[10.02] == pytest.approx(20.0)
    assert lags[29.52] == pytest.approx(20.0)  # the first packet is still inside the window
    assert lags[31.02] == pytest.approx(0.0)  # it has left it
    assert lags[39.02] == pytest.approx(0.0)


def test_a_new_connection_starts_with_an_empty_window() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(0), 1000 * MS)
    tracker.accept(packet(8), 1008 * MS)
    tracker.new_connection()
    v = tracker.accept(packet(50_000), 1500 * MS)  # offset very different, but a new connection
    assert v.lag_ms == 0.0
    assert v.controller_dt_ms == 0
    v = tracker.accept(packet(50_030), 1538 * MS)  # 8 ms later than it should be
    assert v.lag_ms == pytest.approx(8.0)


def test_a_clock_step_empties_the_window_and_is_counted() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    feed(tracker, 10)
    before = tracker.counters.clock_steps
    # The controller clock jumps forward by an hour between two packets 8 ms apart.
    v = tracker.accept(packet(5072 + 3_600_000), round((1000 + 80) * MS))
    assert tracker.counters.clock_steps == before + 1
    assert v.lag_ms == 0.0
    assert v.controller_dt_ms == 3_600_000
    # A normal packet after the step measures lag against the new baseline.
    v = tracker.accept(packet(5072 + 3_600_000 + 8), (1080 + 8 + 15) * MS)
    assert v.lag_ms == pytest.approx(15.0)
    assert tracker.counters.clock_steps == before + 1


def test_a_step_backwards_is_also_a_clock_step() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    feed(tracker, 5)
    tracker.accept(packet(100), 1100 * MS)
    assert tracker.counters.clock_steps == 1
    assert tracker.counters.timestamp_regressions == 1


def test_a_difference_of_exactly_one_second_is_not_a_step() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(0), 1000 * MS)
    tracker.accept(packet(1000 + 8), 1008 * MS)  # |1008 - 8| = 1000, not above
    assert tracker.counters.clock_steps == 0
    tracker.accept(packet(2016 + 1), 1016 * MS)  # |1009 - 8| = 1001 > 1000
    assert tracker.counters.clock_steps == 1


def test_timestamp_regressions_are_counted() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(100), 1000 * MS)
    tracker.accept(packet(108), 1008 * MS)
    assert tracker.counters.timestamp_regressions == 0
    v = tracker.accept(packet(108), 1016 * MS)  # repeated: dt 0
    assert v.controller_dt_ms == 0
    assert tracker.counters.timestamp_regressions == 1
    v = tracker.accept(packet(104), 1024 * MS)  # backwards
    assert v.controller_dt_ms == -4
    assert tracker.counters.timestamp_regressions == 2
    # the first packet of a connection has dt 0 and is not a regression
    tracker.new_connection()
    tracker.accept(packet(5), 2000 * MS)
    assert tracker.counters.timestamp_regressions == 2


def test_packet_rate_over_the_last_second() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    assert tracker.counters.packet_rate_hz == 0.0
    feed(tracker, 500)  # 4 s at 125 Hz
    assert tracker.counters.packet_rate_hz == pytest.approx(125.0, abs=2.0)
    # a slower stretch lowers it
    start = 1000 + 500 * 8
    for k in range(1, 11):
        tracker.accept(packet(5000 + 500 * 8 + 100 * k), round((start + 100 * k) * MS))
    assert tracker.counters.packet_rate_hz == pytest.approx(10.0, abs=1.5)


def test_lag_max_over_ten_seconds() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    for k in range(10):  # offset 100 ms, steady
        tracker.accept(packet(1000 + 8 * k), (1100 + 8 * k) * MS)
    assert tracker.counters.lag_ms_max_10s == 0.0
    tracker.accept(packet(1080), (1180 + 30) * MS)  # 30 ms late
    assert tracker.counters.lag_ms_max_10s == pytest.approx(30.0)
    tracker.accept(packet(1088 + 9000), (1188 + 9000) * MS)  # nine seconds on, steady
    assert tracker.counters.lag_ms_max_10s == pytest.approx(30.0)
    tracker.accept(packet(1096 + 12_000), (1196 + 12_000) * MS)  # twelve seconds on
    assert tracker.counters.lag_ms_max_10s == pytest.approx(0.0)


def test_rest_since() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    assert tracker.rest_since_ns is None
    tracker.accept(packet(0, (0.0,) * 6), 1000 * MS)
    assert tracker.rest_since_ns == 1000 * MS
    tracker.accept(packet(8, (0.5, -0.5, 0, 0, 0, 0)), 1008 * MS)  # exactly the limit still counts
    assert tracker.rest_since_ns == 1000 * MS
    tracker.accept(packet(16, (0, 0, 0, 0, -0.51, 0)), 1016 * MS)  # moving
    assert tracker.rest_since_ns is None
    tracker.accept(packet(24, (0, 0, 0.7, 0, 0, 0)), 1024 * MS)
    assert tracker.rest_since_ns is None
    tracker.accept(packet(32, (0,) * 6), 1032 * MS)
    assert tracker.rest_since_ns == 1032 * MS
    tracker.accept(packet(40, (0.1,) * 6), 1040 * MS)
    assert tracker.rest_since_ns == 1032 * MS  # the oldest packet since which all were at rest


def test_rest_resets_on_a_new_connection() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    tracker.accept(packet(0), 1000 * MS)
    tracker.new_connection()
    assert tracker.rest_since_ns is None


# -- is_fresh: exactly F1 and F2 and F3 -----------------------------------------------------------


def view(*, t_rx_ns: int = 0, lag_ms: float = 0.0, dt: int = 8) -> FeedbackView:
    return FeedbackView(packet(1), 1, 1, t_rx_ns, lag_ms, dt)


def test_is_fresh_none_is_false() -> None:
    assert is_fresh(None, 5 * S) is False


@pytest.mark.parametrize(
    ("age_ns", "expected"),
    [(0, True), (99 * MS, True), (100 * MS, True), (100 * MS + 1, False), (500 * MS, False)],
)
def test_f1_age(age_ns: int, expected: bool) -> None:
    assert is_fresh(view(t_rx_ns=10 * S), 10 * S + age_ns) is expected


@pytest.mark.parametrize(
    ("dt", "expected"), [(8, True), (1, True), (0, False), (-1, False), (-5000, False)]
)
def test_f2_controller_dt(dt: int, expected: bool) -> None:
    assert is_fresh(view(dt=dt), 0) is expected


@pytest.mark.parametrize(
    ("lag", "expected"), [(0.0, True), (49.9, True), (50.0, True), (50.01, False), (400.0, False)]
)
def test_f3_lag(lag: float, expected: bool) -> None:
    assert is_fresh(view(lag_ms=lag), 0) is expected


def test_is_fresh_needs_all_three() -> None:
    assert is_fresh(view(t_rx_ns=0, lag_ms=0, dt=8), 50 * MS)
    assert not is_fresh(view(t_rx_ns=0, lag_ms=60, dt=8), 50 * MS)
    assert not is_fresh(view(t_rx_ns=0, lag_ms=0, dt=0), 50 * MS)
    assert not is_fresh(view(t_rx_ns=0, lag_ms=0, dt=8), 150 * MS)


def test_a_backlog_burst_ends_fresh_but_a_stream_delayed_throughout_does_not() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    feed(tracker, 100)
    # 25 packets generated over 200 ms arrive together: the oldest is 192 ms late, the newest on time  # noqa: E501
    last_ts = 5000 + 99 * 8
    rx_ns = round((1000 + 99 * 8 + 200) * MS)
    burst = [tracker.accept(packet(last_ts + 8 * (i + 1)), rx_ns) for i in range(25)]
    assert burst[0].lag_ms == pytest.approx(192.0)
    assert not is_fresh(burst[0], rx_ns)
    assert burst[-1].lag_ms == pytest.approx(0.0)
    assert is_fresh(burst[-1], rx_ns)
    # now every packet arrives 200 ms after it was made
    ts = last_ts + 8 * 25
    rx_ms = 1000 + 99 * 8 + 200
    views = []
    for i in range(1, 20):
        views.append(tracker.accept(packet(ts + 8 * i), round((rx_ms + 8 * i + 200) * MS)))
    assert all(v.lag_ms == pytest.approx(200.0, abs=1.0) for v in views)
    assert not any(is_fresh(v, v.t_rx_ns) for v in views)


# -- criterion 6 ----------------------------------------------------------------------------------


@pytest.mark.serial  # a: accept under 50 microseconds at the median
def test_accept_takes_under_50_microseconds_median() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    template = packet(0, (0.0,) * 6)
    durations = []
    for k in range(20_000):
        p = dataclasses.replace(template, timestamp_ms=8 * k)
        t0 = time.perf_counter_ns()
        tracker.accept(p, (1000 + 8 * k) * MS)
        durations.append(time.perf_counter_ns() - t0)
    assert statistics.median(durations) < 50_000


def test_accept_allocates_no_growing_structure() -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    template = packet(0, (0.0,) * 6)
    k = 0

    def run(count: int) -> None:
        nonlocal k
        for _ in range(count):
            p = dataclasses.replace(template, timestamp_ms=8 * k)
            tracker.accept(p, (1000 + 8 * k) * MS)
            k += 1

    run(10_000)  # 80 s: the 30 s window has been filled and has slid
    tracemalloc.start()
    try:
        run(2_000)
        baseline, _ = tracemalloc.get_traced_memory()
        run(20_000)
        later, _ = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert later - baseline < 200_000
