"""Feedback lag, freshness and rest tracking (core.md 4.3).

For packet k of a connection, with ``rx_ms = t_rx_ns / 1e6``::

    off(k)  = rx_ms(k) - timestamp_ms(k)
    base(k) = min of off(j) over packets j of this connection received in the 30 s up to rx_ms(k)
    lag_ms(k) = off(k) - base(k)
    controller_dt_ms(k) = timestamp_ms(k) - timestamp_ms(k-1)      # 0 for the first packet

Offsets are kept in integer nanoseconds, so no rounding enters the comparison. The 30 s minimum
and the 10 s maximum are sliding-window extrema kept in monotonic deques: each holds at most the
packets of its window, and nothing grows while the stream runs.
"""

from collections import deque
from dataclasses import dataclass
from typing import Final

from backend.core.snapshot import FeedbackView
from backend.robot.feedback import FeedbackPacket

__all__ = [
    "FRESH_MAX_AGE_MS",
    "FRESH_MAX_LAG_MS",
    "LAG_WINDOW_S",
    "REST_SPEED_DEG_S",
    "REST_TIME_MS",
    "FeedbackTracker",
    "TrackerCounters",
    "is_fresh",
]

FRESH_MAX_AGE_MS: Final = 100.0
FRESH_MAX_LAG_MS: Final = 50.0
LAG_WINDOW_S: Final = 30.0
REST_SPEED_DEG_S: Final = 0.5
REST_TIME_MS: Final = 200.0

_NS_PER_MS: Final[int] = 1_000_000
_NS_PER_S: Final[int] = 1_000_000_000
_LAG_WINDOW_NS: Final[int] = round(LAG_WINDOW_S * _NS_PER_S)
_CLOCK_STEP_NS: Final[int] = 1000 * _NS_PER_MS  # |controller dt - receive dt| > 1000 ms
_LAG_MAX_WINDOW_NS: Final[int] = 10 * _NS_PER_S  # lag_ms_max_10s
_RATE_WINDOW_NS: Final[int] = 1 * _NS_PER_S  # packet_rate_hz: valid packets in the last 1.0 s
_FRESH_MAX_AGE_NS: Final[int] = round(FRESH_MAX_AGE_MS * _NS_PER_MS)


@dataclass(frozen=True, slots=True)
class TrackerCounters:
    """The tracker's health counters (core.md 5, ``HealthCounters``).

    ``lag_ms_max_10s`` and ``packet_rate_hz`` are as of the last accepted packet.
    """

    timestamp_regressions: int
    clock_steps: int
    lag_ms_max_10s: float
    packet_rate_hz: float


class FeedbackTracker:
    """Lag, controller dt and rest time of one robot's feedback; used by the reader thread only."""

    def __init__(self) -> None:
        self._packet_seq: int = 0
        self._connection: int = 0
        self._prev_timestamp_ms: int | None = None
        self._prev_rx_ns: int | None = None
        # (t_rx_ns, off_ns) with off_ns strictly rising from the left: the left one is base.
        self._base_window: deque[tuple[int, int]] = deque()
        # (t_rx_ns, lag_ms) with lag_ms strictly falling from the left: the left one is the max.
        self._lag_window: deque[tuple[int, float]] = deque()
        self._rate_window: deque[int] = deque()
        self._rest_since_ns: int | None = None
        self._timestamp_regressions: int = 0
        self._clock_steps: int = 0

    def new_connection(self) -> None:
        """Start a new feedback connection: its number rises by one and its window starts empty.

        The rest time also starts again, because packets between the connections were not seen.
        """
        self._connection += 1
        self._prev_timestamp_ms = None
        self._prev_rx_ns = None
        self._base_window.clear()
        self._rest_since_ns = None

    def accept(self, packet: FeedbackPacket, t_rx_ns: int) -> FeedbackView:
        """Account for one valid packet received at ``t_rx_ns`` and return its view.

        A packet accepted before any ``new_connection()`` belongs to connection 1.
        """
        if self._connection == 0:
            self.new_connection()
        self._packet_seq += 1
        timestamp_ms = packet.timestamp_ms
        off_ns = t_rx_ns - timestamp_ms * _NS_PER_MS

        base_window = self._base_window
        if self._prev_timestamp_ms is None or self._prev_rx_ns is None:
            controller_dt_ms = 0
        else:
            controller_dt_ms = timestamp_ms - self._prev_timestamp_ms
            rx_dt_ns = t_rx_ns - self._prev_rx_ns
            if abs(controller_dt_ms * _NS_PER_MS - rx_dt_ns) > _CLOCK_STEP_NS:
                base_window.clear()
                self._clock_steps += 1
            if controller_dt_ms <= 0:
                self._timestamp_regressions += 1
        self._prev_timestamp_ms = timestamp_ms
        self._prev_rx_ns = t_rx_ns

        base_cutoff_ns = t_rx_ns - _LAG_WINDOW_NS
        while base_window and base_window[0][0] < base_cutoff_ns:
            base_window.popleft()
        while base_window and base_window[-1][1] >= off_ns:
            base_window.pop()
        base_window.append((t_rx_ns, off_ns))
        lag_ms = (off_ns - base_window[0][1]) / _NS_PER_MS

        lag_window = self._lag_window
        lag_cutoff_ns = t_rx_ns - _LAG_MAX_WINDOW_NS
        while lag_window and lag_window[0][0] < lag_cutoff_ns:
            lag_window.popleft()
        while lag_window and lag_window[-1][1] <= lag_ms:
            lag_window.pop()
        lag_window.append((t_rx_ns, lag_ms))

        rate_window = self._rate_window
        rate_cutoff_ns = t_rx_ns - _RATE_WINDOW_NS
        while rate_window and rate_window[0] <= rate_cutoff_ns:
            rate_window.popleft()
        rate_window.append(t_rx_ns)

        # NaN compares false, so a NaN speed never counts as at rest.
        if all(abs(speed) <= REST_SPEED_DEG_S for speed in packet.qd_actual_deg_s):
            if self._rest_since_ns is None:
                self._rest_since_ns = t_rx_ns
        else:
            self._rest_since_ns = None

        return FeedbackView(
            packet=packet,
            packet_seq=self._packet_seq,
            connection=self._connection,
            t_rx_ns=t_rx_ns,
            lag_ms=lag_ms,
            controller_dt_ms=controller_dt_ms,
        )

    @property
    def rest_since_ns(self) -> int | None:
        """Receive time of the oldest packet since which every packet had all speeds <= 0.5."""
        return self._rest_since_ns

    @property
    def counters(self) -> TrackerCounters:
        """The counters as of the last accepted packet."""
        lag_window = self._lag_window
        return TrackerCounters(
            timestamp_regressions=self._timestamp_regressions,
            clock_steps=self._clock_steps,
            lag_ms_max_10s=lag_window[0][1] if lag_window else 0.0,
            packet_rate_hz=len(self._rate_window) * _NS_PER_S / _RATE_WINDOW_NS,
        )


def is_fresh(view: FeedbackView | None, now_ns: int) -> bool:
    """F1 and F2 and F3 of core.md 4.3; ``None`` is never fresh."""
    if view is None:
        return False
    return (
        now_ns - view.t_rx_ns <= _FRESH_MAX_AGE_NS  # F1: a silent stream
        and view.controller_dt_ms > 0  # F2: a controller repeating a frozen packet
        and view.lag_ms <= FRESH_MAX_LAG_MS  # F3: old packets delivered late
    )
