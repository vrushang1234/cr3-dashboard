"""Property tests of the feedback tracker (core.md 4.3): lag, freshness and late delivery."""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from backend.core.tracker import FeedbackTracker, is_fresh
from backend.robot.feedback import FeedbackPacket, decode
from tests.support import pack_packet

MS = 1_000_000
PERIOD_MS = 8


def packet(timestamp_ms: int) -> FeedbackPacket:
    return decode(pack_packet({"timestamp_ms": timestamp_ms, "robot_mode": 5}))


def run(delays_ms: list[float]) -> list[tuple[float, bool]]:
    """Feed packets with the given extra delivery delays; (lag_ms, fresh at receive) of each."""
    tracker = FeedbackTracker()
    tracker.new_connection()
    out: list[tuple[float, bool]] = []
    for k, delay in enumerate(delays_ms):
        rx_ns = round((1_000.0 + k * PERIOD_MS + delay) * MS)
        view = tracker.accept(packet(5_000 + k * PERIOD_MS), rx_ns)
        out.append((view.lag_ms, is_fresh(view, rx_ns)))
    return out


@given(st.lists(st.floats(0.0, 2_000.0, allow_nan=False), min_size=1, max_size=200))
def test_lag_is_never_negative(delays: list[float]) -> None:
    assert all(lag >= 0.0 for lag, _ in run(delays))


@given(st.integers(2, 300))
def test_a_stream_delivered_on_time_is_always_fresh(count: int) -> None:
    results = run([0.0] * count)
    # the first packet of a connection has no predecessor (F2: controller_dt_ms > 0)
    assert results[0][1] is False
    assert all(fresh for _, fresh in results[1:])
    assert all(lag == 0.0 for lag, _ in results)


@given(
    st.integers(20, 100),
    st.floats(50.5, 900.0, allow_nan=False),  # beyond 1000 ms the tracker sees a clock step
)
def test_a_packet_more_than_50_ms_late_relative_to_on_time_ones_is_not_fresh(
    on_time: int, late_ms: float
) -> None:
    delays = [0.0] * on_time + [late_ms]
    lag, fresh = run(delays)[-1]
    assert lag > 50.0
    assert fresh is False


@given(st.integers(20, 100), st.floats(0.0, 49.5, allow_nan=False))
def test_a_packet_less_than_50_ms_late_stays_fresh(on_time: int, late_ms: float) -> None:
    delays = [0.0] * on_time + [late_ms]
    lag, fresh = run(delays)[-1]
    assert lag <= 50.0
    assert fresh is True


@given(st.integers(2, 50), st.floats(100.5, 5_000.0, allow_nan=False))
def test_a_view_is_not_fresh_after_100_ms_of_silence(count: int, silence_ms: float) -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    view = None
    for k in range(count):
        view = tracker.accept(packet(5_000 + k * PERIOD_MS), round((1_000 + k * PERIOD_MS) * MS))
    assert view is not None
    assert is_fresh(view, view.t_rx_ns) is True
    assert is_fresh(view, view.t_rx_ns + round(silence_ms * MS)) is False


@given(st.lists(st.floats(0.0, 100.0, allow_nan=False), min_size=2, max_size=100))
def test_the_sequence_numbers_count_every_packet_once(delays: list[float]) -> None:
    tracker = FeedbackTracker()
    tracker.new_connection()
    seqs = []
    for k, delay in enumerate(delays):
        view = tracker.accept(
            packet(5_000 + k * PERIOD_MS), round((1_000.0 + k * PERIOD_MS + delay) * MS)
        )
        seqs.append(view.packet_seq)
    assert seqs == list(range(1, len(delays) + 1))
