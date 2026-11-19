"""The monitors of a stream: tracking, stall, measured tool speed, settling (motion.md 4, 9.4, 10).

Small state machines, one instance per stream, fed one tick at a time by the motion loop. They
never read a clock; time enters only as the controller's timestamps. Standard library only.

- **Tracking** (``TrackingMonitor``): ``e[j] = |g[j] - measured[j]|``; a fault when on
  ``ticks`` consecutive updates some joint has ``e[j] > track[j]``.
- **Stall** (``StallMonitor``): over the last ``W = window_ticks + lag_ticks`` changes, per
  joint, two path lengths: ``cmd`` is the sum of ``|g[k] - g[k-1]|`` over the oldest
  ``window_ticks`` of them and ``moved`` the same sum for the measured angle over all ``W``; a
  fault when ``cmd >= min_travel_deg`` and ``moved < ratio * cmd`` (BOARD.md rulings 122, 125).
- **Tool speed** (``ToolSpeedMonitor``): ``|xyz_now - xyz_prev| / dt`` from the controller's
  timestamps; a fault when above ``TOOL_SPEED_FAULT_FACTOR * cap_mm_s`` on ``ticks``
  consecutive updates. An update whose timestamp difference is not positive is skipped.
- **Settling** (``SettleDetector``): settled after ``ticks`` consecutive fresh updates, each from
  a new packet, whose largest joint change from the previous one is at most ``step_deg``.

The tracking and stall monitors are fed on fresh ticks only (the caller's rule). A value that is
not finite is never acceptable: it faults the tracking and stall monitors at once, counts as over
the limit for the tool-speed monitor, and as not still for the settle detector.
"""

import math
from collections import deque
from collections.abc import Sequence
from typing import Final

from backend.safety.limits import JOINT_COUNT, Joints, joints_tuple

__all__ = [
    "REST_STEP_DEG",
    "REST_TICKS",
    "STALL_MIN_TRAVEL_DEG",
    "STALL_RATIO",
    "STALL_WINDOW_TICKS",
    "TOOL_SPEED_FAULT_FACTOR",
    "TOOL_SPEED_FAULT_TICKS",
    "TRACK_TICKS",
    "SettleDetector",
    "StallMonitor",
    "ToolSpeedMonitor",
    "TrackingMonitor",
]

TRACK_TICKS: Final[int] = 3  # motion.md 2
STALL_WINDOW_TICKS: Final[int] = 20  # 0.6 s
STALL_MIN_TRAVEL_DEG: Final[float] = 0.3
STALL_RATIO: Final[float] = 0.2
TOOL_SPEED_FAULT_FACTOR: Final[float] = 1.20  # measured tool speed above factor x cap is a fault
TOOL_SPEED_FAULT_TICKS: Final[int] = 2
REST_STEP_DEG: Final[float] = 0.015  # 0.5 deg/s at 30 ms
REST_TICKS: Final[int] = 7  # 210 ms
# The stall monitor's lag allowance when none is given: ceil(0.20 s / 0.030 s), the provisional
# TRACK_LAG_S in ticks (motion.md 10). The loop always passes the one of its own thresholds.
_PROVISIONAL_LAG_TICKS: Final[int] = 7


def _count(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive whole number.")
    return value


def _whole(name: str, value: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a whole number, 0 or more.")
    return value


def _positive(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a number.")
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be a finite, positive number.")
    return float(value)


_EXACT_SHIFT: Final[int] = 1074  # 2**-1074 is the smallest positive double


def _exact(value: float) -> int:
    """A finite, non-negative double as the whole number of units of ``2**-1074`` it is, exactly."""
    numerator, denominator = value.as_integer_ratio()  # the denominator is a power of two
    return numerator << (_EXACT_SHIFT + 1 - denominator.bit_length())


def _first_non_finite(*vectors: Sequence[float]) -> int | None:
    for joint in range(JOINT_COUNT):
        if not all(math.isfinite(vector[joint]) for vector in vectors):
            return joint
    return None


class TrackingMonitor:
    """Fault ``tracking_error`` (motion.md 10): the generator's target and the arm drift apart.

    ``window_deg`` holds ``track[j]`` (``track_window_deg``). ``update`` returns the faulting joint
    (0 to 5) once some joint has exceeded its threshold on ``ticks`` consecutive updates, and on
    every further update while that lasts; a good update resets the count.
    """

    def __init__(self, window_deg: Joints, *, ticks: int = TRACK_TICKS) -> None:
        window = joints_tuple("window_deg", window_deg)
        if not all(math.isfinite(w) and w >= 0.0 for w in window):
            raise ValueError("window_deg must hold finite, non-negative angles.")
        self._window: Final[Joints] = window
        self._ticks: Final[int] = _count("ticks", ticks)
        self._run = 0

    def update(self, generated_deg: Joints, measured_deg: Joints) -> int | None:
        """One fresh tick; the faulting joint, or ``None``."""
        generated = joints_tuple("generated_deg", generated_deg)
        measured = joints_tuple("measured_deg", measured_deg)
        bad = _first_non_finite(generated, measured)
        if bad is not None:
            self._run = max(self._run, self._ticks)
            return bad
        over = [
            joint
            for joint in range(JOINT_COUNT)
            if not abs(generated[joint] - measured[joint]) <= self._window[joint]
        ]
        if not over:
            self._run = 0
            return None
        self._run += 1
        if self._run >= self._ticks:
            return over[0]
        return None


class StallMonitor:
    """Fault ``stalled`` (motion.md 10): the arm ignores the stream.

    The window is the last ``W = window_ticks + lag_ticks`` tick-to-tick changes (so it decides
    nothing until ``W + 1`` updates have been seen). Per joint: ``cmd`` is the path length of the
    generated target, the sum of ``|g[k] - g[k-1]|``, over the OLDEST ``window_ticks`` changes of
    the window, and ``moved`` the same sum for the measured angle over ALL ``W`` changes. A joint
    is stalled when ``cmd >= min_travel_deg`` and ``moved < ratio * cmd``. ``lag_ticks`` is the
    robot's tracking lag in ticks (``L`` of motion.md 10): the target's travel in the newest ``L``
    ticks is travel a healthy arm, trailing by up to that lag, may not have begun, so it is left
    out of ``cmd`` (BOARD.md ruling 125). With ``lag_ticks == 0`` the rule is that of ruling 122.
    Path lengths, not net changes, so that a joint turning back inside the window is not taken
    for a stall (BOARD.md ruling 122); an arm moving the wrong way is the tracking monitor's to
    fault. Returns the first stalled joint (0 to 5).

    The two sums are running sums, exact and so free of drift however long the motion: every
    finite double is a whole multiple of ``2**-1074``, so each term ``|a - b|`` (as computed in
    floats) is held as that whole multiple, a Python integer. Adding the newest term and
    subtracting the one leaving the window is then exact integer arithmetic, and the comparisons
    with ``min_travel_deg`` and ``ratio`` are exact as well. A term that is not finite (a value
    that is not finite, or a difference that overflows) is counted, not summed: once the window
    is full, while any of its ``W`` changes holds one for a joint (whether among the oldest
    ``window_ticks`` or the newest ``lag_ticks``), that joint is reported; a non-finite value is
    reported at once, full window or not. Memory is bounded: the window keeps ``W`` changes.
    """

    def __init__(
        self,
        *,
        window_ticks: int = STALL_WINDOW_TICKS,
        min_travel_deg: float = STALL_MIN_TRAVEL_DEG,
        ratio: float = STALL_RATIO,
        lag_ticks: int = _PROVISIONAL_LAG_TICKS,
    ) -> None:
        self._window_ticks: Final[int] = _count("window_ticks", window_ticks)
        self._lag_ticks: Final[int] = _whole("lag_ticks", lag_ticks)
        self._span: Final[int] = self._window_ticks + self._lag_ticks  # W
        self._min_travel: Final[int] = _exact(_positive("min_travel_deg", min_travel_deg))
        ratio_num, ratio_den = _positive("ratio", ratio).as_integer_ratio()
        self._ratio_num: Final[int] = ratio_num
        self._ratio_den: Final[int] = ratio_den
        self._previous: tuple[Joints, Joints] | None = None
        # One entry per tick-to-tick change in the window, oldest first: (cmd terms, moved terms,
        # bad joints). ``_cmd`` sums the cmd terms of all but the newest ``lag_ticks`` entries,
        # ``_moved`` the moved terms of all of them.
        self._terms: deque[tuple[tuple[int, ...], tuple[int, ...], int]] = deque()
        self._cmd = [0] * JOINT_COUNT
        self._moved = [0] * JOINT_COUNT
        self._bad = [0] * JOINT_COUNT  # terms in the window that are not finite, per joint

    def update(self, generated_deg: Joints, measured_deg: Joints) -> int | None:
        """One fresh tick; the stalled joint, or ``None``."""
        generated = joints_tuple("generated_deg", generated_deg)
        measured = joints_tuple("measured_deg", measured_deg)
        previous = self._previous
        self._previous = (generated, measured)
        if previous is not None:
            self._push(previous, generated, measured)
        bad = _first_non_finite(generated, measured)
        if bad is not None:
            return bad
        if len(self._terms) < self._span:
            return None
        for joint in range(JOINT_COUNT):
            if self._bad[joint]:
                return joint
        for joint in range(JOINT_COUNT):
            cmd = self._cmd[joint]
            if cmd < self._min_travel:
                continue
            if self._moved[joint] * self._ratio_den < self._ratio_num * cmd:
                return joint
        return None

    def _push(self, previous: tuple[Joints, Joints], generated: Joints, measured: Joints) -> None:
        """Add the change from ``previous`` to the window; drop the oldest once it is full. The
        entry that thereby becomes ``lag_ticks`` old enters ``cmd``."""
        g_then, m_then = previous
        cmd_terms: list[int] = []
        moved_terms: list[int] = []
        bad_mask = 0
        for joint in range(JOINT_COUNT):
            d_cmd = abs(generated[joint] - g_then[joint])
            d_moved = abs(measured[joint] - m_then[joint])
            if math.isfinite(d_cmd) and math.isfinite(d_moved):
                cmd_terms.append(_exact(d_cmd))
                moved_terms.append(_exact(d_moved))
            else:
                cmd_terms.append(0)
                moved_terms.append(0)
                bad_mask |= 1 << joint
        if len(self._terms) == self._span:
            # The oldest entry is always inside cmd's span: span - lag_ticks >= 1.
            old_cmd, old_moved, old_bad = self._terms.popleft()
            for joint in range(JOINT_COUNT):
                self._cmd[joint] -= old_cmd[joint]
                self._moved[joint] -= old_moved[joint]
                if old_bad >> joint & 1:
                    self._bad[joint] -= 1
        self._terms.append((tuple(cmd_terms), tuple(moved_terms), bad_mask))
        for joint in range(JOINT_COUNT):
            self._moved[joint] += moved_terms[joint]
            if bad_mask >> joint & 1:
                self._bad[joint] += 1
        entering = len(self._terms) - 1 - self._lag_ticks  # the entry now lag_ticks old
        if entering >= 0:
            entering_cmd = self._terms[entering][0]
            for joint in range(JOINT_COUNT):
                self._cmd[joint] += entering_cmd[joint]


class ToolSpeedMonitor:
    """Fault ``tool_speed`` (motion.md 9.4): the measured tool speed is above the limit.

    ``cap_mm_s`` is the configured tool cap ``Vt`` itself: not the cap times the slider, and not
    already multiplied by ``TOOL_SPEED_FAULT_FACTOR``, which the monitor applies itself. The fault
    threshold is ``TOOL_SPEED_FAULT_FACTOR * cap_mm_s``. ``update`` takes the tool position
    (mm) and the controller's timestamp (ms) of a fresh view and returns the measured speed once it
    has been above the threshold on ``ticks`` consecutive updates (and on every further update
    while that lasts). The first update and any update whose timestamp difference is not positive
    only take the reference position; they neither count nor reset.
    """

    def __init__(self, cap_mm_s: float, *, ticks: int = TOOL_SPEED_FAULT_TICKS) -> None:
        self._threshold_mm_s: Final[float] = TOOL_SPEED_FAULT_FACTOR * _positive(
            "cap_mm_s", cap_mm_s
        )
        self._ticks: Final[int] = _count("ticks", ticks)
        self._run = 0
        self._previous: tuple[tuple[float, float, float], int] | None = None
        self._last_speed_mm_s = 0.0

    @property
    def threshold_mm_s(self) -> float:
        """The speed above which an update counts: ``TOOL_SPEED_FAULT_FACTOR * cap_mm_s``."""
        return self._threshold_mm_s

    @property
    def last_speed_mm_s(self) -> float:
        """The last speed measured (mm/s); 0.0 before the first; infinite for unusable data."""
        return self._last_speed_mm_s

    def update(self, xyz_mm: Sequence[float], timestamp_ms: int) -> float | None:
        """One fresh tick; the speed (mm/s) when faulting, or ``None``."""
        if isinstance(xyz_mm, (str, bytes)) or len(xyz_mm) != 3:
            raise ValueError("xyz_mm must hold three numbers.")
        xyz = (float(xyz_mm[0]), float(xyz_mm[1]), float(xyz_mm[2]))
        if isinstance(timestamp_ms, bool) or not isinstance(timestamp_ms, int):
            raise ValueError("timestamp_ms must be a whole number of milliseconds.")
        previous = self._previous
        self._previous = (xyz, timestamp_ms)
        if previous is None:
            return None
        previous_xyz, previous_ms = previous
        dt_ms = timestamp_ms - previous_ms
        if dt_ms <= 0:
            return None  # skipped: neither counts nor resets
        distance_mm = math.dist(xyz, previous_xyz)
        speed = distance_mm / (dt_ms / 1000.0)
        if not math.isfinite(speed):
            speed = math.inf
        self._last_speed_mm_s = speed
        if speed <= self._threshold_mm_s:
            self._run = 0
            return None
        self._run += 1
        if self._run >= self._ticks:
            return speed
        return None


class SettleDetector:
    """Whether the arm has settled (motion.md 4, "Ending").

    Settled once ``ticks`` consecutive fresh updates each changed no joint by more than
    ``step_deg`` from the previous fresh update. An update that is not fresh, or holds a value that
    is not finite, starts the count again from nothing.

    BOARD.md ruling 90: only a new feedback packet counts. An update that carries the same
    ``packet_seq`` as the previous one (the loop ticks faster than packets may arrive) neither
    counts as another still tick nor starts the count again. Without ``packet_seq`` every update
    counts as a new packet.
    """

    def __init__(self, *, step_deg: float = REST_STEP_DEG, ticks: int = REST_TICKS) -> None:
        self._step_deg: Final[float] = _positive("step_deg", step_deg)
        self._ticks: Final[int] = _count("ticks", ticks)
        self._previous: Joints | None = None
        self._previous_seq: int | None = None
        self._run = 0

    def update(self, measured_deg: Joints, fresh: bool, *, packet_seq: int | None = None) -> bool:
        """One tick; true when settled. ``packet_seq``: the sequence number of the packet."""
        measured = joints_tuple("measured_deg", measured_deg)
        if fresh is not True or _first_non_finite(measured) is not None:
            self._previous = None
            self._previous_seq = None
            self._run = 0
            return False
        if packet_seq is not None and packet_seq == self._previous_seq:
            return False  # the same packet again: no new evidence either way
        self._previous_seq = packet_seq
        previous = self._previous
        self._previous = measured
        if previous is None:
            self._run = 0
            return False
        largest = max(abs(now - then) for now, then in zip(measured, previous, strict=True))
        if largest <= self._step_deg:
            self._run += 1
        else:
            self._run = 0
        return self._run >= self._ticks
