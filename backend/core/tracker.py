"""Feedback lag, freshness and rest tracking (core.md 4.3).

For packet k of a connection, with ``rx_ms = t_rx_ns / 1e6``::

    off(k)  = rx_ms(k) - timestamp_ms(k)
    base(k) = min of off(j) over packets j of this connection received in the 30 s up to rx_ms(k)
    lag_ms(k) = off(k) - base(k)
    controller_dt_ms(k) = timestamp_ms(k) - timestamp_ms(k-1)      # 0 for the first packet

A difference of more than 1000 ms between ``controller_dt_ms`` and the receive interval is a
controller clock step (the window is emptied, ``clock_steps`` counted), except when the
controller's clock moved forward and the receive came later than it says: then the host was late
(a delayed reader), the window is kept, and the late packets show their lag (BOARD.md F5).

Offsets are kept in integer nanoseconds, so no rounding enters the comparison. The 30 s minimum
and the 10 s maximum are sliding-window extrema kept in monotonic deques: each holds at most the
packets of its window, and nothing grows while the stream runs.

**Rest.** The arm is at rest only when every reported joint speed is at most
``REST_SPEED_DEG_S`` AND no joint angle has changed by more than ``REST_ANGLE_DEG`` over the last
``REST_TIME_MS`` (BOARD.md, rulings after the Phase 1 and 2 review, ruling 4): a speed field that
reads zero while the arm moves cannot make it count as still. ``rest_since_ns`` is the later of
the start of the run of low speeds and the oldest packet back to which the angles have stayed
within ``REST_ANGLE_DEG``; the caller compares it with ``REST_TIME_MS``.

The angle window keeps the receive times back to one packet at or before ``REST_TIME_MS`` ago.
The steady run starts at a packet index that never moves back while a connection lasts, so each
joint's minimum and maximum over the run are kept in monotonic deques, and the start moves past
the older of the two extremes whenever they differ by more than ``REST_ANGLE_DEG``: every packet
enters and leaves each deque once, so the cost per packet does not grow with the window.
"""

import math
from collections import deque
from dataclasses import dataclass
from typing import Final, Literal

from backend.core.snapshot import FeedbackView
from backend.robot.feedback import FeedbackPacket

__all__ = [
    "BACKLOG",
    "EFFECT_ALLOWANCE_MS",
    "FRESH_MAX_AGE_MS",
    "FRESH_MAX_LAG_MS",
    "FROZEN_CLOCK",
    "LAG_WINDOW_S",
    "LEAST_DELAY_ALLOWANCE_MS",
    "NO_SAMPLE",
    "REST_ANGLE_DEG",
    "REST_SPEED_DEG_S",
    "REST_TIME_MS",
    "SILENT",
    "FeedbackTracker",
    "Freshness",
    "StaleRule",
    "TrackerCounters",
    "freshness",
    "is_fresh",
    "rest_reached",
    "sent_after",
]

type StaleRule = Literal["silent", "frozen_clock", "backlog", "no_sample"]
"""The freshness rule a view failed (BOARD.md F14): F1, F2, F3 of core.md 4.3, or no view."""

SILENT: Final = "silent"
FROZEN_CLOCK: Final = "frozen_clock"
BACKLOG: Final = "backlog"
NO_SAMPLE: Final = "no_sample"

FRESH_MAX_AGE_MS: Final = 100.0
FRESH_MAX_LAG_MS: Final = 50.0
LAG_WINDOW_S: Final = 30.0
REST_SPEED_DEG_S: Final = 0.5
REST_ANGLE_DEG: Final = 0.05
REST_TIME_MS: Final = 200.0

EFFECT_ALLOWANCE_MS: Final = 8.0
"""How long after the robot has answered a command its feedback may still show the state from
before that command (BOARD.md ruling 179; ``sent_after``). Not known for the real controller
(follow-up F21 measures it: the time from the reply to ``StartDrag()`` and ``StopDrag()`` to the
first packet with the new ``drag_status``); the fake robot carries a command out before it
answers. One nominal feedback period (8 ms): a controller that applies a command at its next
cycle after answering shows it in the packet after next at the latest."""

LEAST_DELAY_ALLOWANCE_MS: Final = 2.0
"""The most the feedback stream's least delay is taken to be: the least time, over the tracker's
30 s window, from the robot sending a packet to the reader stamping its receipt (``sent_after``).
On the bench's direct link a 1440-byte packet takes about 0.1 ms on the wire and the reader is
woken at once. A delay that has been constant for the whole window cannot be told from the
clock offset (core.md 4.3, known limit); this allowance covers it up to this size."""

_NS_PER_MS: Final[int] = 1_000_000
_NS_PER_S: Final[int] = 1_000_000_000
_LAG_WINDOW_NS: Final[int] = round(LAG_WINDOW_S * _NS_PER_S)
_CLOCK_STEP_NS: Final[int] = 1000 * _NS_PER_MS  # |controller dt - receive dt| > 1000 ms
_LAG_MAX_WINDOW_NS: Final[int] = 10 * _NS_PER_S  # lag_ms_max_10s
_RATE_WINDOW_NS: Final[int] = 1 * _NS_PER_S  # packet_rate_hz: valid packets in the last 1.0 s
_FRESH_MAX_AGE_NS: Final[int] = round(FRESH_MAX_AGE_MS * _NS_PER_MS)
_REST_TIME_NS: Final[int] = round(REST_TIME_MS * _NS_PER_MS)
_SENT_AFTER_MARGIN_NS: Final[int] = round(
    (EFFECT_ALLOWANCE_MS + LEAST_DELAY_ALLOWANCE_MS) * _NS_PER_MS
)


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
        self._rest_since_ns: int | None = None  # the run of low speeds
        # t_rx_ns back to one packet at or before REST_TIME_MS ago; the right one is packet
        # number _angle_index (counted per tracker, never reset).
        self._angle_window: deque[int] = deque()
        self._angle_index: int = 0
        # The first packet number of the run of steady angles.
        self._steady_start: int = 1
        # Per joint, (packet number, angle) of the run: highs strictly falling from the left,
        # lows strictly rising, so the left ones are the joint's maximum and minimum.
        self._angle_highs: list[deque[tuple[int, float]]] = []
        self._angle_lows: list[deque[tuple[int, float]]] = []
        self._steady_since_ns: int | None = None  # the run of steady angles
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
        self._angle_window.clear()
        self._steady_start = self._angle_index + 1
        self._clear_angle_extremes()
        self._steady_since_ns = None

    def _clear_angle_extremes(self) -> None:
        for extremes in self._angle_highs:
            extremes.clear()
        for extremes in self._angle_lows:
            extremes.clear()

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
            step_ns = rx_dt_ns - controller_dt_ms * _NS_PER_MS
            # The host was late, not the controller's clock (BOARD.md follow-up F5): the
            # controller's clock moved on normally while the receive came more than a second
            # later. The base window is kept, so the lag of these late packets is seen.
            host_late = controller_dt_ms > 0 and step_ns > _CLOCK_STEP_NS
            if abs(step_ns) > _CLOCK_STEP_NS and not host_late:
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
        self._steady_since_ns = self._steady_angles_since(packet.q_actual_deg, t_rx_ns)

        return FeedbackView(
            packet=packet,
            packet_seq=self._packet_seq,
            connection=self._connection,
            t_rx_ns=t_rx_ns,
            lag_ms=lag_ms,
            controller_dt_ms=controller_dt_ms,
        )

    def _steady_angles_since(self, q_deg: tuple[float, ...], t_rx_ns: int) -> int | None:
        """The receive time of the oldest kept packet back to which every joint angle has stayed
        within ``REST_ANGLE_DEG`` (max minus min), or None if the newest angles are not finite.

        The window keeps one packet at or before ``REST_TIME_MS`` ago, so a steady arm gives a
        time at least ``REST_TIME_MS`` before the newest packet.
        """
        window = self._angle_window
        window.append(t_rx_ns)
        self._angle_index += 1
        index = self._angle_index
        cutoff_ns = t_rx_ns - _REST_TIME_NS
        while len(window) >= 2 and window[1] <= cutoff_ns:
            window.popleft()
        if not all(math.isfinite(q) for q in q_deg):
            # No run reaches back past a packet with an angle that is not finite.
            self._steady_start = index + 1
            self._clear_angle_extremes()
            return None
        highs = self._angle_highs
        lows = self._angle_lows
        if len(highs) != len(q_deg):
            self._angle_highs = highs = [deque() for _ in q_deg]
            self._angle_lows = lows = [deque() for _ in q_deg]
            self._steady_start = max(self._steady_start, index)
        for high, low, q in zip(highs, lows, q_deg, strict=True):
            while high and high[-1][1] <= q:
                high.pop()
            high.append((index, q))
            while low and low[-1][1] >= q:
                low.pop()
            low.append((index, q))
        # The run starts at the oldest kept packet at the earliest; while a joint's extremes over
        # it differ by more than REST_ANGLE_DEG, no run holding the older one can be steady.
        first_index = index - len(window) + 1
        start = max(self._steady_start, first_index)
        moved = True
        while moved:
            moved = False
            for high, low in zip(highs, lows, strict=True):
                while high[0][0] < start:
                    high.popleft()
                while low[0][0] < start:
                    low.popleft()
                high_index, high_q = high[0]
                low_index, low_q = low[0]
                if high_q - low_q > REST_ANGLE_DEG:
                    start = min(high_index, low_index) + 1
                    moved = True
        self._steady_start = start
        return window[start - first_index]

    @property
    def rest_since_ns(self) -> int | None:
        """The time from which the arm counts as motionless, or None (see the module notes).

        Every packet since it had all speeds <= ``REST_SPEED_DEG_S``, and no joint angle has
        changed by more than ``REST_ANGLE_DEG`` between it and the newest packet.
        """
        speed_since = self._rest_since_ns
        steady_since = self._steady_since_ns
        if speed_since is None or steady_since is None:
            return None
        return max(speed_since, steady_since)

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


@dataclass(frozen=True, slots=True)
class Freshness:
    """Which freshness rule of core.md 4.3 failed, and the figures it was judged on (F14).

    ``rule`` is ``None`` when the view is fresh; otherwise the first failing rule: ``silent``
    (F1), ``frozen_clock`` (F2), ``backlog`` (F3), or ``no_sample`` when there is no view (the
    figures are then ``None``). ``age_ms`` is the time since the view was received.
    """

    rule: StaleRule | None
    age_ms: float | None
    lag_ms: float | None
    controller_dt_ms: int | None

    @property
    def fresh(self) -> bool:
        """No rule failed."""
        return self.rule is None


def _failed_rule(view: FeedbackView | None, now_ns: int) -> StaleRule | None:
    """The first of F1, F2, F3 that ``view`` fails at ``now_ns``; ``no_sample`` for ``None``."""
    if view is None:
        return NO_SAMPLE
    if not now_ns - view.t_rx_ns <= _FRESH_MAX_AGE_NS:
        return SILENT  # F1: a silent stream
    if not view.controller_dt_ms > 0:
        return FROZEN_CLOCK  # F2: a controller repeating a frozen packet
    if not view.lag_ms <= FRESH_MAX_LAG_MS:
        return BACKLOG  # F3: old packets delivered late
    return None


def freshness(view: FeedbackView | None, now_ns: int) -> Freshness:
    """The verdict of ``is_fresh`` with the rule that failed and its figures (BOARD.md F14)."""
    rule = _failed_rule(view, now_ns)
    if view is None:
        return Freshness(rule=rule, age_ms=None, lag_ms=None, controller_dt_ms=None)
    return Freshness(
        rule=rule,
        age_ms=(now_ns - view.t_rx_ns) / _NS_PER_MS,
        lag_ms=view.lag_ms,
        controller_dt_ms=view.controller_dt_ms,
    )


def is_fresh(view: FeedbackView | None, now_ns: int) -> bool:
    """F1 and F2 and F3 of core.md 4.3; ``None`` is never fresh. The same rules as
    ``freshness``, without building its record."""
    return _failed_rule(view, now_ns) is None


def sent_after(view: FeedbackView, t_ns: int) -> bool:
    """The robot sent the packet of ``view`` late enough after ``t_ns`` (``perf_counter_ns``) to
    show the effect of a command answered at ``t_ns`` (BOARD.md ruling 179(b)): receipt after
    ``t_ns`` is not enough, because a packet's content is older than its receipt (it was in
    transit, and every packet of a read cycle shares the cycle's receive time).

    The packet's controller timestamp is put on the host clock with the window's least offset:
    ``t_rx_ns - lag``, which is ``timestamp_ms + base``. That is never later than the receipt,
    and later than the moment the robot sent the packet by the stream's least delay over the
    window (``base`` is the clock offset plus that delay); a delay seen as lag, of any size, and
    a packet that shared its cycle's receive time do not move it. True when that time
    is later than ``t_ns`` by more than ``EFFECT_ALLOWANCE_MS`` plus
    ``LEAST_DELAY_ALLOWANCE_MS``. It holds once the robot's clock has run that far past
    ``t_ns`` and a packet arrives; with an empty window (the first packet of a connection, or
    after a clock step) the lag is 0 and the time is the receipt itself.
    """
    sent_by_ns = view.t_rx_ns - round(view.lag_ms * _NS_PER_MS)
    return sent_by_ns - t_ns > _SENT_AFTER_MARGIN_NS


def rest_reached(rest_since_ns: int | None, now_ns: int) -> bool:
    """The last clause of the rest rule: the arm has counted as motionless (``rest_since_ns``,
    from ``FeedbackTracker.rest_since_ns``) for at least ``REST_TIME_MS`` by ``now_ns``.

    The one place this comparison is made: the core and the ``reset_check`` tool both call it.
    """
    return rest_since_ns is not None and now_ns - rest_since_ns >= _REST_TIME_NS
