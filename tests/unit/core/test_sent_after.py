"""`tracker.sent_after` (BOARD.md ruling 179(b), T7.12j): a view settles a command's end only if
the robot sent it after that end. Constructed packets and clocks through `FeedbackTracker.accept`
(as `test_tracker.py` does); no threads, no sockets.

The rule as built: the packet's controller timestamp is put on the host clock with the window's
least offset (`t_rx_ns - lag`), and the view counts as sent after `t_ns` when that is later than
`t_ns` by MORE than `EFFECT_ALLOWANCE_MS + LEAST_DELAY_ALLOWANCE_MS` (8.0 + 2.0 ms).

Proven by breaking the product: `sent_after`'s margin set to 0 made the margin and the
lag tests fail (catalogue).
"""

from __future__ import annotations

import pytest

from backend.core.snapshot import FeedbackView
from backend.core.tracker import (
    EFFECT_ALLOWANCE_MS,
    LEAST_DELAY_ALLOWANCE_MS,
    FeedbackTracker,
    sent_after,
)
from backend.robot.feedback import FeedbackPacket, decode
from tests.support import pack_packet

MS = 1_000_000
OFFSET_MS = 100  # the host clock minus the controller clock, with no delay
PERIOD_MS = 8
MARGIN_NS = 10 * MS  # 8.0 + 2.0 ms


def packet(timestamp_ms: int) -> FeedbackPacket:
    return decode(pack_packet({"timestamp_ms": timestamp_ms, "robot_mode": 5}))


def steady(tracker: FeedbackTracker, count: int = 50, first_ts: int = 5000) -> int:
    """`count` packets at the true offset (no delay); returns the next timestamp."""
    for k in range(count):
        ts = first_ts + k * PERIOD_MS
        tracker.accept(packet(ts), (ts + OFFSET_MS) * MS)
    return first_ts + count * PERIOD_MS


def test_the_constants_and_their_units() -> None:
    """The margin is one feedback period for the controller to show a command's effect plus
    2 ms of least delay (T7.12j; core.md 4.3 does not name them yet: they are checked against
    the values the fix states)."""
    assert EFFECT_ALLOWANCE_MS == 8.0
    assert LEAST_DELAY_ALLOWANCE_MS == 2.0
    assert EFFECT_ALLOWANCE_MS + LEAST_DELAY_ALLOWANCE_MS == MARGIN_NS / MS


@pytest.mark.parametrize("lag_ms", [0.5, 2.0, 8.0, 20.0, 45.0])
def test_a_late_packet_received_9_ms_after_t_is_not_sent_after_t_whatever_its_lag(
    lag_ms: float,
) -> None:
    """A packet delayed `lag_ms` (its lag) and received 9 ms after `t` was sent before `t` or
    at most 9 ms after it: never sent after `t` by more than the margin. It counts as sent after
    `t` only when its controller timestamp is: received `lag_ms` + 10 ms + 1 ns after `t`."""
    tracker = FeedbackTracker()
    ts = steady(tracker)
    rx_ns = round((ts + OFFSET_MS + lag_ms) * MS)
    view = tracker.accept(packet(ts), rx_ns)
    assert view.lag_ms == pytest.approx(lag_ms)
    t_ns = rx_ns - 9 * MS
    assert not sent_after(view, t_ns)
    sent_ns = rx_ns - round(lag_ms * MS)  # the controller timestamp on the host clock
    assert not sent_after(view, sent_ns - MARGIN_NS)
    assert sent_after(view, sent_ns - MARGIN_NS - 1)


def test_a_fresh_connection_counts_from_the_receipt() -> None:
    """With an empty window (the first packet of a connection) the lag is 0 and the time is
    the receipt itself, whatever delay the packet had: received 10 ms + 1 ns after `t` counts."""
    tracker = FeedbackTracker()
    steady(tracker, first_ts=1000)
    tracker.new_connection()
    rx_ns = 777_000 * MS
    view = tracker.accept(packet(90_000), rx_ns)
    assert view.lag_ms == 0.0
    assert sent_after(view, rx_ns - MARGIN_NS - 1)
    assert not sent_after(view, rx_ns - MARGIN_NS)
    assert not sent_after(view, rx_ns - 9 * MS)


def test_packets_sharing_one_cycles_receive_time_are_judged_by_their_own_timestamps() -> None:
    """Three packets completed in one read cycle share its receive time (core.md 4.3); they were
    sent 8 ms apart. Each is judged by its own timestamp: with `t` 10.5 ms before the newest
    was sent, only the newest counts as sent after `t`."""
    tracker = FeedbackTracker()
    ts = steady(tracker)
    rx_ns = (ts + 2 * PERIOD_MS + OFFSET_MS + 3) * MS  # 3 ms after the newest was sent
    views: list[FeedbackView] = [
        tracker.accept(packet(ts + k * PERIOD_MS), rx_ns) for k in range(3)
    ]
    assert [v.t_rx_ns for v in views] == [rx_ns] * 3
    newest_sent_ns = (ts + 2 * PERIOD_MS + OFFSET_MS) * MS
    t_ns = newest_sent_ns - MARGIN_NS - MS // 2
    assert [sent_after(v, t_ns) for v in views] == [False, False, True]
    # and each against its own timestamp
    for k, view in enumerate(views):
        sent_ns = (ts + k * PERIOD_MS + OFFSET_MS) * MS
        assert sent_after(view, sent_ns - MARGIN_NS - 1)
        assert not sent_after(view, sent_ns - MARGIN_NS)


def test_the_margin_is_exactly_10_ms_and_equal_is_not_after() -> None:
    """With no lag: sent exactly 10 ms after `t` is not "after"; 1 ns more is."""
    tracker = FeedbackTracker()
    ts = steady(tracker)
    rx_ns = (ts + OFFSET_MS) * MS
    view = tracker.accept(packet(ts), rx_ns)
    assert view.lag_ms == 0.0
    assert not sent_after(view, rx_ns - MARGIN_NS)
    assert sent_after(view, rx_ns - MARGIN_NS - 1)
    assert not sent_after(view, rx_ns - MARGIN_NS + 1)
    assert not sent_after(view, rx_ns)
