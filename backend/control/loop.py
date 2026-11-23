"""The 30 ms motion loop: the only sender of ``ServoJ`` (motion.md 4, 6 to 11, 18).

``MotionLoop`` runs on the motion thread. Each tick decides the one joint target sent to the arm,
in the order of motion.md 4:

| Step | Action |
|---:|---|
| 1 | read the mailbox (start, heartbeats, end requests, abort) and the newest feedback sample |
| 2 | loop stall: more than ``MAX_SEND_GAP_S`` since the stream's last send is ``loop_stalled`` |
| 3 | watchdog; an end request or a fault from the previous tick begins the planned stop |
| 4 | readiness gate: a hard failure aborts the stream (nothing is sent, now or later) |
| 5 | generator: one period of profile, target ``g = q(s)``; in ``HOLDING`` the last target |
| 6 | last-line guard: clamps ``g`` to the window and the limit rule, or aborts |
| 7 | send ``ServoJ(target, t=0.100, lookahead_time=50.0, gain=500.0)``, then ``drain()`` |
| 8 | monitors (tracking, stall, tool speed) on fresh ticks |
| 9 | tick ring; stream state; status to the core when it changed |

Stream states: ``IDLE`` -> ``RUNNING`` -> ``STOPPING`` -> ``HOLDING`` -> ``IDLE``, with
``RUNNING`` -> ``HOLDING`` when the profile arrives and any state -> ``IDLE`` on abort.

Every way a tick can go wrong ends in "send nothing further and stop": a hard gate failure, an
abort result from the guard, the motion link closing, a sample that is missing, a target the
command builder refuses, a planned stop still running ``stop_timeout_s`` after it began
(the fault ``stop_overrun``, ruling 50), an exception from any host or sink call (ruling 57(a)),
or any other unexpected exception (``tick`` never raises). Nothing is sent that did not pass
the gate and the guard on the same tick.

Memory is flat however long a motion lasts (ruling 57(b)): the tick ring and the lag window are
allocated once, and every other figure of the motion record is a running value.

``tick`` reads the clock once (``clock_ns``, at step 1) and takes everything else from the
mailbox, the host and the tick it is given. It does no file, logging, JSON or DNS work and never
waits: the sink's ``send`` and ``drain`` do not block, and the host's methods return at once.
Faults are reported to the host (``LoopHost.fault``, which sets the Stop latch), at most once per
motion; the motion record of motion.md 18 is handed over when the motion ends.
"""

import math
import threading
import time
from array import array
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Final, Literal, Protocol

from backend.control.path import (
    MIN_PATH_DEG,
    JointPath,
    Joints,
    PathLimits,
    PathMetrics,
    jog_path,
    path_limits,
    path_metrics,
)
from backend.control.profile import TICK_PERIOD_S, PathProfile, ProfileState
from backend.control.ticker import PeriodicTicker, Tick
from backend.robot.errors import ConnectionClosed
from backend.robot.wire import Reply, mentions_not_tcp_mode, servoj_command
from backend.safety.gate import GateInputs, check_gate
from backend.safety.guard import (
    Thresholds,
    apply_guard,
    guard_window_deg,
    step_bound_deg,
    track_window_deg,
)
from backend.safety.limits import JointLimits, step_allowed
from backend.safety.monitors import (
    SettleDetector,
    StallMonitor,
    ToolSpeedMonitor,
    TrackingMonitor,
)
from backend.safety.stop import STOP_PLANNED_TIMEOUT_S

if TYPE_CHECKING:
    from backend.control.planner import PlannedPath

__all__ = [
    "HEARTBEAT_TIMEOUT_MS",
    "MAX_SEND_GAP_S",
    "PLAN_SPEED_FACTOR",
    "SERVOJ_GAIN",
    "SERVOJ_LOOKAHEAD",
    "SERVOJ_T_S",
    "SETTLE_TIMEOUT_S",
    "START_TOL_DEG",
    "TICK_RING_SIZE",
    "LoopHost",
    "LoopSample",
    "MotionLoop",
    "MotionRequest",
    "ServoSink",
    "plan_start_refusal",
    "stall_lag_ticks",
]

SERVOJ_T_S: Final = 0.100  # motion.md 2: ``t`` of every ServoJ
SERVOJ_LOOKAHEAD: Final = 50.0
SERVOJ_GAIN: Final = 500.0
MAX_SEND_GAP_S: Final = 0.150  # a longer gap between two sends of one stream is loop_stalled
PLAN_SPEED_FACTOR: Final = 0.95  # planned paths use this share of every cap (factor k, 5.3)
START_TOL_DEG: Final = 0.1  # a planned path must start this close to the measured position
HEARTBEAT_TIMEOUT_MS: Final = 300.0  # provisional (session.md 6)
SETTLE_TIMEOUT_S: Final = 1.0  # provisional; holding longer without settling is not_settled
TICK_RING_SIZE: Final = 2000  # the last 60 s of ticks with a stream active (motion.md 18)

_LATE_TICK_NS: Final = 5_000_000  # a tick that woke more than 5 ms after its due time is late
_IDLE_DRAIN_NS: Final = 1_000_000_000  # drain once per second while idle (motion.md 3)
_MAX_SEND_GAP_NS: Final = round(MAX_SEND_GAP_S * 1e9)
_CRUISE_SHARE: Final = 0.9  # ticks with v >= 0.9 v_s are "at cruise" (motion.md 16)
# lag_s is the 95th percentile of the lag of the last _LAG_WINDOW ticks at cruise (123 s at 30 ms).
# A percentile cannot be computed from running sums, so this one fixed window is kept; it is
# allocated once when a stream starts and never grows (ruling 57(b)).
_LAG_WINDOW: Final = 4096
# The tick ring is preallocated: per row, references to values the loop did not create, and its
# own numbers (s, v, tool speed, generated, sent and tracking error per joint) as doubles.
_RING_REFS: Final = 11
_RING_FLOATS: Final = 21
_RING_HAS_GENERATED: Final = 1
_RING_HAS_SENT: Final = 2
_RING_HAS_TRACKING: Final = 4
_RING_HAS_TOOL_SPEED: Final = 8
_MAILBOX_EVENTS_MAX: Final = 256
_MAILBOX_HEARTBEAT_IDS_MAX: Final = 64
_TEXT_MAX: Final = 120

_KINDS: Final = frozenset({"joint_jog", "cartesian_step", "goto_joint", "goto_linear"})

# Stream states (motion.md 4).
_IDLE: Final = "idle"
_RUNNING: Final = "running"
_STOPPING: Final = "stopping"
_HOLDING: Final = "holding"

# How each gate failure ends a stream: the latch cause, or None where no new latch is set
# (R1 and R4 are session resets, R8 is a latch that is already set).
_GATE_LATCH_CAUSE: Final[Mapping[str, str | None]] = {
    "session": None,
    "wrong_robot": "gate_failed",
    "not_enabled": "gate_failed",
    "alarm": None,
    "mode": "gate_failed",
    "queue_stopped": "gate_failed",
    "motion_link": "motion_link_lost",
    "latched": None,
    "stale_feedback": "stale_feedback",
}


# ------------------------------------------------------------------------------------------------
# Interfaces
# ------------------------------------------------------------------------------------------------


class ServoSink(Protocol):
    """Where the loop's commands go. ``MotionClient`` satisfies it; neither call may block."""

    @property
    def is_connected(self) -> bool: ...

    def send(self, command: str) -> None: ...

    def drain(self) -> tuple[Reply, ...]: ...


@dataclass(frozen=True, slots=True)
class LoopSample:
    """The newest feedback view as the loop needs it; built by the core (a reference read).

    ``t_rx_ns`` is the receive time (``perf_counter_ns``); ``timestamp_ms`` the controller's;
    ``q_actual_deg`` the measured joints (deg); ``tool_xyz_mm`` the position of
    ``tool_vector_actual``; ``tcp_speed_reported`` the packet's own tool speed (recorded only);
    ``gate`` the facts of the readiness gate, with ``fresh`` evaluated at the time of the read.
    """

    packet_seq: int
    t_rx_ns: int
    timestamp_ms: int
    q_actual_deg: Joints
    tool_xyz_mm: tuple[float, float, float]
    tcp_speed_reported: tuple[float, ...]
    gate: GateInputs


@dataclass(frozen=True, slots=True)
class MotionRequest:
    """An admitted motion, handed to the loop by the core (motion.md 6).

    ``effective_ns`` is the server-clock time the tab sent the start; ``speed_fraction`` the
    slider at the start; ``joint_caps_deg_s`` the jog caps for a jog and the joint cap six times
    otherwise, both before the fraction; ``tool_cap_mm_s`` the configured tool cap; ``jog`` the
    joint index (0 to 5) and direction (+1 or -1) of a jog; ``planned`` the plan of the others.
    """

    motion_id: str
    kind: Literal["joint_jog", "cartesian_step", "goto_joint", "goto_linear"]
    owner_client_id: str
    hold: bool
    effective_ns: int
    speed_fraction: float
    joint_caps_deg_s: Joints
    tool_cap_mm_s: float
    jog: tuple[int, int] | None
    planned: PlannedPath | None


class LoopHost(Protocol):
    """Implemented by the core; every method returns at once and does no I/O."""

    def sample(self) -> LoopSample | None: ...

    def stream_status(
        self, motion_id: str | None, status: Literal["running", "stopping"] | None
    ) -> None: ...

    def motion_ended(self, record: Mapping[str, Any]) -> None: ...

    def fault(self, cause: str, detail: Mapping[str, Any]) -> None: ...


# ------------------------------------------------------------------------------------------------
# One stream
# ------------------------------------------------------------------------------------------------


class _Stream:
    """The state of the active motion's stream. Owned by the motion thread."""

    def __init__(self, request: MotionRequest, now_ns: int) -> None:
        self.request = request
        self.motion_id: str = request.motion_id
        self.hold: bool = request.hold is True
        self.state: str = _IDLE
        self.reported: str | None = None  # the status last handed to the core
        self.t_alive_ns: int = request.effective_ns
        self.started_ns = now_ns
        # Set when the path is built.
        self.path: JointPath | None = None
        self.metrics: PathMetrics | None = None
        self.limits: PathLimits | None = None
        self.profile: Any = None
        self.window: Joints | None = None
        self.track: Joints | None = None
        self.tracking: TrackingMonitor | None = None
        self.stall: StallMonitor | None = None
        self.tool: ToolSpeedMonitor | None = None
        self.settle = SettleDetector()
        self.lead = 0
        self.start_deg: Joints | None = None
        # Targets and positions.
        self.prev_sent: Joints | None = None
        self.last_fresh: Joints | None = None
        self.s = 0.0
        self.v = 0.0
        # Ending.
        self.end_reason: str | None = None
        self.fault: str | None = None
        self.fault_detail: Mapping[str, Any] | None = None
        self.aborted = False
        self.latched = False  # this motion has asked the host to latch Stop
        self.stop_begin_ns: int | None = None
        self.stop_begin_deg: Joints | None = None
        self.hold_since_ns: int | None = None
        self.settled_ns: int | None = None
        self.settled_deg: Joints | None = None
        self.ended_ns: int | None = None
        # Counters and measurements.
        self.last_send_ns: int | None = None
        self.longest_send_gap_ns = 0
        self.sends = 0
        self.replies = 0
        self.error_replies = 0
        self.clamps = 0
        self.ticks = 0
        self.late_ticks = 0
        self.skipped_ticks = 0
        self.peak_track_deg = [0.0] * 6
        self.peak_tool_mm_s = 0.0
        # The lag window (allocated with the path), the number of lags ever put in it, and the
        # number of ticks at cruise (cruise_s is that many profile periods).
        self.lag_window: array[float] | None = None
        self.lag_count = 0
        self.cruise_ticks = 0


# ------------------------------------------------------------------------------------------------
# Small helpers
# ------------------------------------------------------------------------------------------------


def _short(text: object) -> str:
    """A bounded one-line text for records and fault details."""
    return " ".join(str(text).split())[:_TEXT_MAX]


def _joints(values: Any) -> Joints:
    """Six floats from a sequence; raises for anything else (the caller treats that as a fault)."""
    a, b, c, d, e, f = (float(v) for v in values)
    return (a, b, c, d, e, f)


def stall_lag_ticks(track_lag_s: float) -> int:
    """``L = ceil(track_lag_s / TICK_PERIOD_S)`` of the stall rule (motion.md 10; ruling 125).

    A lag that is a whole number of ticks gives that number: the quotient of two doubles can land
    a hair above it (0.27 / 0.03 is 9.000000000000002), so a quotient within 1e-9 of its nearest
    whole number (relative; far below a nanosecond of lag) is taken as that whole number, and only
    otherwise rounded up. Raises ``ValueError`` for a lag that is not finite or is negative.
    """
    if (
        isinstance(track_lag_s, bool)
        or not isinstance(track_lag_s, (int, float))
        or not math.isfinite(track_lag_s)
        or track_lag_s < 0.0
    ):
        raise ValueError("track_lag_s must be a finite number, 0 or more.")
    quotient = float(track_lag_s) / TICK_PERIOD_S
    nearest = round(quotient)
    if math.isclose(quotient, nearest, rel_tol=1e-9, abs_tol=0.0):
        return nearest
    return math.ceil(quotient)


def plan_start_refusal(
    limits: JointLimits, first_deg: Joints, measured_deg: Joints
) -> dict[str, Any] | None:
    """Why a planned path whose first sample is ``first_deg`` cannot start from the measured
    position ``measured_deg``, or ``None`` when it can (motion.md 8.1, 8.3; rulings 122(b), 125(b)).

    The one rule for both the core's admission of a run (``plan_void``, reason ``arm_moved``) and
    the loop's first tick (end ``fault``, ``arm_moved``), so that the two cannot disagree. Refused
    when some joint's first sample is more than ``START_TOL_DEG`` from the measured angle (a value
    that is not finite is never within it), or when the first sample lies further beyond a soft
    limit than the measured angle does (the guard's limit rule, the first target following the
    measured position). The result is the refusal's detail.
    """
    off = [abs(first_deg[j] - measured_deg[j]) for j in range(6)]
    if not all(value <= START_TOL_DEG for value in off):
        worst = max(range(6), key=lambda j: off[j] if math.isfinite(off[j]) else math.inf)
        return {"joint": worst + 1, "offset_deg": off[worst], "tolerance_deg": START_TOL_DEG}
    for j in range(6):
        if not step_allowed(limits, j, measured_deg[j], first_deg[j]):
            return {
                "joint": j + 1,
                "offset_deg": off[j],
                "tolerance_deg": START_TOL_DEG,
                "violation_deg": limits.violation(j, first_deg[j]),
                "measured_violation_deg": limits.violation(j, measured_deg[j]),
            }
    return None


def _lag_put(stream: _Stream, lag: float) -> None:
    """Put one lag in the stream's window, overwriting the oldest once the window is full."""
    window = stream.lag_window
    assert window is not None
    window[stream.lag_count % _LAG_WINDOW] = lag
    stream.lag_count += 1


def _lag_95(stream: _Stream) -> float | None:
    """The 95th percentile (nearest rank) of the lags in the window, or ``None`` when none.

    The window is read oldest first, the order in which the lags arrived, and sorted.
    """
    window = stream.lag_window
    count = stream.lag_count
    if window is None or count == 0:
        return None
    if count <= _LAG_WINDOW:
        values = window[:count]
    else:
        oldest = count % _LAG_WINDOW
        values = window[oldest:] + window[:oldest]
    ordered = sorted(values)
    rank = max(1, math.ceil(0.95 * len(ordered)))
    return ordered[rank - 1]


def _stale_detail(failure: str, gate: GateInputs | None) -> dict[str, Any]:
    """The detail of a ``stale_feedback`` fault (BOARD.md F14): which freshness rule failed and
    its figures, from the gate's facts; ``no_sample`` with no figures when there was no sample."""
    if gate is None:
        return {
            "failure": failure,
            "rule": "no_sample",
            "age_ms": None,
            "lag_ms": None,
            "controller_dt_ms": None,
        }
    return {
        "failure": failure,
        "rule": gate.stale_rule,
        "age_ms": gate.age_ms,
        "lag_ms": gate.lag_ms,
        "controller_dt_ms": gate.controller_dt_ms,
    }


def _is_error_reply(reply: Reply) -> bool:
    """A reply with a non-zero ErrorID, or one that mentions "not tcp mode" (motion.md 3)."""
    return reply.error_id != 0 or mentions_not_tcp_mode(reply.frame)


# ------------------------------------------------------------------------------------------------
# The loop
# ------------------------------------------------------------------------------------------------


class MotionLoop:
    """The motion loop of one robot (motion.md 4). ``tick`` is the whole behaviour.

    The mailbox methods (``start``, ``heartbeat``, ``end``, ``abort``) may be called from any
    thread; they never wait for the loop and take effect at the next tick. Everything else is
    called by the motion thread, except ``tick_ring`` and ``statistics``, which return copies.
    """

    def __init__(
        self,
        sink: ServoSink,
        host: LoopHost,
        *,
        limits: JointLimits,
        thresholds: Thresholds,
        heartbeat_timeout_ms: float = HEARTBEAT_TIMEOUT_MS,
        settle_timeout_s: float = SETTLE_TIMEOUT_S,
        stop_timeout_s: float = STOP_PLANNED_TIMEOUT_S,
        clock_ns: Callable[[], int] = time.perf_counter_ns,
        profile_factory: Callable[[float, PathLimits], PathProfile] = PathProfile,
    ) -> None:
        """Raises ``ValueError`` for limits, thresholds or timeouts that are not usable."""
        if not isinstance(limits, JointLimits):
            raise ValueError("limits must be a JointLimits.")
        if not isinstance(thresholds, Thresholds):
            raise ValueError("thresholds must be a Thresholds.")
        for name, value in (
            ("heartbeat_timeout_ms", heartbeat_timeout_ms),
            ("settle_timeout_s", settle_timeout_s),
            ("stop_timeout_s", stop_timeout_s),
        ):
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value <= 0.0
            ):
                raise ValueError(f"{name} must be a finite, positive number.")
        self._sink = sink
        self._host = host
        self._limits = limits
        self._thresholds = thresholds
        # Ruling 91: the largest joint change between consecutive targets the guard lets out.
        self._step_max_deg = step_bound_deg(thresholds.joint_speed_cap_deg_s, TICK_PERIOD_S)
        # Rulings 104(a) and 112(a): a planned path may begin up to the admission's start
        # tolerance from the anchor, and its first target is that first sample moved on by one
        # period of the profile. So the first target of a stream may differ from the anchor by
        # the start tolerance plus one step bound.
        self._first_step_max_deg = START_TOL_DEG + self._step_max_deg
        # Ruling 125(a): the stall monitor's lag allowance, from these thresholds.
        self._stall_lag_ticks = stall_lag_ticks(thresholds.track_lag_s)
        self._heartbeat_timeout_ns = round(float(heartbeat_timeout_ms) * 1e6)
        self._settle_timeout_ns = round(float(settle_timeout_s) * 1e9)
        # Rulings 50 and 63: a stopping phase longer than this ends the stream (stop_overrun).
        self._stop_timeout_ns = round(float(stop_timeout_s) * 1e9)
        self._clock_ns = clock_ns
        self._profile_factory = profile_factory
        # Mailbox, shared with other threads; the lock is held only to append or swap.
        self._mailbox_lock = threading.Lock()
        self._events: list[tuple[Any, ...]] = []
        self._heartbeats: dict[str, int] = {}
        self._mailbox_dropped = 0
        # Motion thread only.
        self._stream: _Stream | None = None
        self._last_idle_drain_ns: int | None = None
        self._previous_woke_ns: int | None = None
        self._last_now_ns = 0  # the clock read of the latest tick
        # The stream that was active when a host or sink call raised during this tick.
        self._failed_stream: _Stream | None = None
        # Tick ring, read by other threads under its own lock.
        self._ring = _TickRing(TICK_RING_SIZE)
        # Statistics since start (plain numbers; read by other threads).
        self._ticks_total = 0
        self._late_ticks = 0
        self._skipped_ticks = 0
        self._max_interval_ns = 0
        self._max_late_ns = 0
        self._streams_total = 0
        self._sends_total = 0
        self._replies_total = 0
        self._error_replies_total = 0
        self._faults_total = 0
        self._internal_errors = 0
        self._longest_send_gap_ns = 0

    # -- mailbox ---------------------------------------------------------------------------------

    def _post(self, event: tuple[Any, ...]) -> None:
        with self._mailbox_lock:
            if event[0] == "abort":
                if not self._events or self._events[-1][0] != "abort":
                    self._events.append(event)  # an abort is never dropped
            elif len(self._events) < _MAILBOX_EVENTS_MAX:
                self._events.append(event)
            else:
                self._mailbox_dropped += 1

    def start(self, request: MotionRequest) -> None:
        """Start ``request`` at the next tick. Never blocks."""
        self._post(("start", request))

    def heartbeat(self, motion_id: str, effective_ns: int) -> None:
        """A heartbeat the tab sent at ``effective_ns`` (server clock). Never blocks.

        Only the greatest effective time per motion is kept; it extends the active motion only
        while that motion is running (motion.md 11).
        """
        if not isinstance(motion_id, str) or isinstance(effective_ns, bool):
            return
        if not isinstance(effective_ns, int):
            return
        with self._mailbox_lock:
            known = self._heartbeats.get(motion_id)
            if known is not None:
                if effective_ns > known:
                    self._heartbeats[motion_id] = effective_ns
            elif len(self._heartbeats) < _MAILBOX_HEARTBEAT_IDS_MAX:
                self._heartbeats[motion_id] = effective_ns
            else:
                self._mailbox_dropped += 1

    def end(self, motion_id: str | None, reason: str) -> None:
        """A planned stop of ``motion_id`` (``None``: whatever is active), with its end reason."""
        self._post(("end", motion_id, reason))

    def abort(self) -> None:
        """End the stream at the next tick without sending anything more. Never blocks."""
        self._post(("abort",))

    def _take_mailbox(self) -> tuple[list[tuple[Any, ...]], dict[str, int]]:
        with self._mailbox_lock:
            events, self._events = self._events, []
            heartbeats, self._heartbeats = self._heartbeats, {}
        return events, heartbeats

    # -- the thread ------------------------------------------------------------------------------

    def run(self, ticker: PeriodicTicker, stop: threading.Event) -> None:
        """Start ``ticker`` and run ``tick(ticker.wait_next())`` until ``stop`` is set.

        On the way out an active stream is ended without sending anything more.
        """
        ticker.start()
        while not stop.is_set():
            self.tick(ticker.wait_next())
        try:
            stream = self._stream
            if stream is not None:
                stream.aborted = True
                self._finish(stream, self._now_or_last())
        except Exception:  # noqa: BLE001 - leaving the thread must never raise; nothing is sent
            self._stream = None
            self._internal_errors += 1

    def tick(self, tick: Tick) -> None:
        """Exactly one tick of motion.md 4. Never raises.

        Ruling 57(a): when a host or sink call raises while a stream is active, nothing more is
        sent on this tick (the check before step 7) and the stream ends at the end of the tick,
        like any other unexpected error.
        """
        self._failed_stream = None
        try:
            self._tick(tick)
        except Exception as exc:  # noqa: BLE001 - tick never raises; the stream ends, nothing more is sent
            if not isinstance(exc, _CallOutFailed):
                self._internal_errors += 1
            self._failed_stream = None
            self._fail_safe()
            return
        failed = self._failed_stream
        self._failed_stream = None
        if failed is not None and failed is self._stream:
            self._fail_safe()

    def _fail_safe(self) -> None:
        """After an unexpected error: end the stream without sending anything more.

        The stream is detached first, so a host call that raises again from here only counts.
        """
        stream = self._stream
        self._stream = None
        if stream is None:
            return
        try:
            stream.aborted = True
            self._fault(stream, "generator_error", {"error": "internal error in the motion loop"})
            self._finish(stream, self._now_or_last())
        except Exception:  # noqa: BLE001 - the stream is already gone; nothing can be sent
            self._internal_errors += 1

    def _now_or_last(self) -> int:
        """The clock now, or the latest tick's reading if the clock itself fails."""
        try:
            return int(self._clock_ns())
        except Exception:  # noqa: BLE001 - a broken clock must not keep the record from the host
            self._internal_errors += 1
            return self._last_now_ns

    def _call_out_failed(self) -> None:
        """A host or sink call raised: count it; the stream active now ends on this tick."""
        self._internal_errors += 1
        if self._stream is not None:
            self._failed_stream = self._stream

    # -- statistics and diagnostics ----------------------------------------------------------------

    @property
    def stream_active(self) -> bool:
        """A stream is active (``RUNNING``, ``STOPPING`` or ``HOLDING``); one attribute read."""
        return self._stream is not None

    @property
    def streams_total(self) -> int:
        """Streams begun since start; one attribute read. It goes up on the motion thread just
        before a stream's first tick, so a sink called by the loop sees a new value at the first
        send of every stream (BOARD.md ruling 112(c))."""
        return self._streams_total

    def tick_ring(self) -> tuple[Mapping[str, Any], ...]:
        """A copy of the last ``TICK_RING_SIZE`` ticks with a stream active (motion.md 18)."""
        return tuple(self._ring.snapshot())

    def tick_rows(self) -> Iterable[Mapping[str, Any]]:
        """``tick_ring`` taken now, its rows made one at a time as they are iterated (T7.12i:
        the diagnostics export writes and drops each before the next is made)."""
        return self._ring.snapshot()

    def statistics(self) -> Mapping[str, Any]:
        """Loop interval statistics since start, and the ``ServoJ`` counters (motion.md 18)."""
        ticks = self._ticks_total
        return {
            "ticks": ticks,
            "late_ticks": self._late_ticks,
            "late_fraction": (self._late_ticks / ticks) if ticks else 0.0,
            "skipped_ticks": self._skipped_ticks,
            "max_interval_s": self._max_interval_ns / 1e9,
            "max_late_s": self._max_late_ns / 1e9,
            "longest_send_interval_s": self._longest_send_gap_ns / 1e9,
            "streams": self._streams_total,
            "sends": self._sends_total,
            "replies": self._replies_total,
            "error_replies": self._error_replies_total,
            "servoj_replies": "seen" if self._replies_total > 0 else "none_seen",
            "faults": self._faults_total,
            "mailbox_dropped": self._mailbox_dropped,
            "internal_errors": self._internal_errors,
            "stream_active": self.stream_active,
        }

    # -- one tick --------------------------------------------------------------------------------

    def _tick(self, tick: Tick) -> None:
        now_ns = self._clock_ns()  # step 1: the one clock read of this tick
        self._last_now_ns = now_ns
        self._count_tick(tick)
        events, heartbeats = self._take_mailbox()

        stream = self._stream
        candidate: MotionRequest | None = None
        for event in events:
            kind = event[0]
            if kind == "start":
                request = event[1]
                if stream is not None or candidate is not None:
                    self._refuse(request, now_ns, "fault", "motion_active")
                else:
                    candidate = request
            elif kind == "end":
                motion_id, reason = event[1], event[2]
                reason_text = reason if isinstance(reason, str) else "stop"
                if stream is not None and (motion_id is None or motion_id == stream.motion_id):
                    self._request_end(stream, reason_text)
                elif candidate is not None and (
                    motion_id is None or motion_id == _motion_id(candidate)
                ):
                    # Ended before it ever moved: nothing to stop, nothing is sent.
                    self._refuse(candidate, now_ns, reason_text, None)
                    candidate = None
            elif kind == "abort":
                if stream is not None:
                    stream.aborted = True
                    self._finish(stream, now_ns)
                    stream = None
                if candidate is not None:
                    self._refuse(candidate, now_ns, "fault", "aborted")
                    candidate = None

        if stream is None and candidate is None:
            self._idle(now_ns)
            return

        sample = self._read_sample()
        if stream is None and candidate is not None:
            stream = self._begin(candidate, sample, now_ns)
            if stream is None:
                self._idle(now_ns)
                return
            self._apply_heartbeats(stream, heartbeats, now_ns)
            self._step(stream, sample, tick, now_ns, first=True)
            return
        if stream is not None:
            self._apply_heartbeats(stream, heartbeats, now_ns)
            self._step(stream, sample, tick, now_ns, first=False)

    def _count_tick(self, tick: Tick) -> None:
        self._ticks_total += 1
        late_ns = tick.woke_ns - tick.due_ns
        if late_ns > _LATE_TICK_NS:
            self._late_ticks += 1
        self._max_late_ns = max(self._max_late_ns, late_ns)
        if tick.skipped > 0:
            self._skipped_ticks += tick.skipped
        previous = self._previous_woke_ns
        if previous is not None:
            self._max_interval_ns = max(self._max_interval_ns, tick.woke_ns - previous)
        self._previous_woke_ns = tick.woke_ns

    def _read_sample(self) -> LoopSample | None:
        try:
            sample = self._host.sample()
        except Exception:  # noqa: BLE001 - a host that cannot give a sample gives none
            self._call_out_failed()
            return None
        return sample if isinstance(sample, LoopSample) else None

    def _idle(self, now_ns: int) -> None:
        """No stream: nothing is sent; drain the motion port once per second."""
        last = self._last_idle_drain_ns
        if last is not None and now_ns - last < _IDLE_DRAIN_NS:
            return
        self._last_idle_drain_ns = now_ns
        try:
            if not self._sink.is_connected:
                return
            replies = self._sink.drain()
        except Exception:  # noqa: BLE001 - a lost link while idle is the core's to see
            return
        for reply in replies:
            self._replies_total += 1
            if _is_error_reply(reply):
                self._error_replies_total += 1

    def _apply_heartbeats(
        self, stream: _Stream, heartbeats: Mapping[str, int], now_ns: int
    ) -> None:
        """Extend a running hold motion with the heartbeats the tab sent (motion.md 11).

        A heartbeat's effective time is taken as no later than ``now_ns`` (BOARD.md ruling 92,
        A15), so a time in the future can never keep a motion alive beyond the timeout.
        """
        effective_ns = heartbeats.get(stream.motion_id)
        if effective_ns is None or stream.state not in (_IDLE, _RUNNING):
            return
        if stream.end_reason is not None or stream.fault is not None:
            return  # the stop has begun: heartbeats are ignored
        stream.t_alive_ns = max(stream.t_alive_ns, min(effective_ns, now_ns))

    # -- starting a stream -----------------------------------------------------------------------

    def _begin(
        self, request: MotionRequest, sample: LoopSample | None, now_ns: int
    ) -> _Stream | None:
        """The stream of ``request``, ready for its first tick; ``None`` when it cannot start.

        A motion that cannot start ends at once and nothing is sent (motion.md 6): too old
        (``heartbeat_lost``), the gate fails, its path cannot be built, a plan that does not
        start at the measured position or starts further beyond a soft limit than the arm is
        (``arm_moved``, ruling 122(b)), or a path that needs no motion (``arrived``).
        """
        if not isinstance(request, MotionRequest) or not isinstance(request.motion_id, str):
            self._internal_errors += 1
            return None
        effective_ns = request.effective_ns
        if isinstance(effective_ns, bool) or not isinstance(effective_ns, int):
            self._refuse(request, now_ns, "fault", "generator_error", latch=True)
            return None
        # Step 3 for the first tick: the start counts as the first heartbeat.
        if now_ns - effective_ns > self._heartbeat_timeout_ns:
            self._refuse(request, now_ns, "heartbeat_lost", None)
            return None
        # Step 4 for the first tick: every row, including the latch.
        if sample is None:
            self._refuse(
                request,
                now_ns,
                "fault",
                "stale_feedback",
                latch=True,
                detail=_stale_detail("no_sample", None),
            )
            return None
        gate = self._gate_inputs(sample)
        verdict = check_gate(gate, starting=True)
        if not verdict.ready:
            failure = verdict.failure or "session"
            cause = _GATE_LATCH_CAUSE.get(failure, "gate_failed")
            self._refuse(
                request,
                now_ns,
                "fault",
                cause or failure,
                latch=cause is not None,
                detail=_stale_detail(failure, gate)
                if failure == "stale_feedback"
                else {"failure": failure},
            )
            return None

        stream = _Stream(request, now_ns)
        # The start counts as the first heartbeat, its time also no later than now (ruling 92).
        stream.t_alive_ns = min(effective_ns, now_ns)
        try:
            measured = _joints(sample.q_actual_deg)
            outcome = self._build_path(stream, measured)
        except Exception as exc:  # noqa: BLE001 - a request that cannot be built never streams
            self._refuse(
                request,
                now_ns,
                "fault",
                "generator_error",
                latch=True,
                detail={"error": _short(exc)},
            )
            return None
        if outcome is not None:
            end_reason, fault, detail = outcome
            self._refuse(request, now_ns, end_reason, fault, detail=detail, stream=stream)
            return None
        # Re-anchoring (motion.md 8.3): the guard's previous target and the monitors start from
        # the measured position.
        stream.prev_sent = measured
        stream.last_fresh = measured
        stream.start_deg = measured
        stream.state = _RUNNING
        self._stream = stream
        self._streams_total += 1
        return stream

    def _build_path(
        self, stream: _Stream, measured: Joints
    ) -> tuple[str, str | None, Mapping[str, Any] | None] | None:
        """Build the path, its limits, profile, windows and monitors into ``stream``.

        Returns ``None`` when the stream can start, or ``(end_reason, fault, detail)`` when the
        motion ends at once without a stream. Raises for a malformed request.
        """
        request = stream.request
        if request.kind not in _KINDS:
            raise ValueError(f"unknown motion kind {request.kind!r}")
        if request.kind == "joint_jog":
            if request.jog is None or request.planned is not None:
                raise ValueError("a joint jog names its joint and direction and has no plan")
            joint, direction = request.jog
            path = jog_path(measured, joint=joint, direction=direction, limits=self._limits)
            if path is None:
                return ("arrived", None, {"at_limit": True})
            metrics = path_metrics(path, tool_travel_mm=[0.0] * (len(path.samples) - 1))
            tool_cap: float | None = None
            factor = 1.0
        else:
            planned = request.planned
            if planned is None or request.jog is not None:
                raise ValueError("a planned motion has a plan and no jog")
            path = planned.path
            metrics = planned.metrics
            if not isinstance(path, JointPath) or not isinstance(metrics, PathMetrics):
                raise ValueError("the plan has no usable path")
            # Rulings 122(b) and 125(b): the same rule as the core's admission; the arm can
            # have moved since then.
            refusal = plan_start_refusal(self._limits, path.samples[0], measured)
            if refusal is not None:
                return ("fault", "arm_moved", refusal)
            tool_cap = float(request.tool_cap_mm_s)
            factor = PLAN_SPEED_FACTOR
        if not metrics.d_deg >= MIN_PATH_DEG:
            return ("arrived", None, None)  # motion.md 5.3: needs no motion
        limits = path_limits(
            metrics,
            speed_fraction=request.speed_fraction,
            joint_caps_deg_s=request.joint_caps_deg_s,
            tool_cap_mm_s=tool_cap,
            factor=factor,
        )
        profile = self._profile_factory(path.length, limits)
        stream.path = path
        stream.metrics = metrics
        stream.limits = limits
        stream.profile = profile
        stream.window = guard_window_deg(limits.v_lim_deg_s, self._thresholds)
        stream.track = track_window_deg(limits.v_lim_deg_s, self._thresholds)
        stream.tracking = TrackingMonitor(stream.track)
        stream.stall = StallMonitor(lag_ticks=self._stall_lag_ticks)
        stream.tool = ToolSpeedMonitor(request.tool_cap_mm_s)
        stream.lead = max(range(6), key=lambda j: metrics.dj_deg[j])
        stream.lag_window = array("d", bytes(8 * _LAG_WINDOW))
        return None

    def _gate_inputs(self, sample: LoopSample) -> GateInputs:
        """The sample's gate facts, with the motion link up only if the sink is connected too."""
        gate = sample.gate
        try:
            connected = self._sink.is_connected is True
        except Exception:  # noqa: BLE001 - a sink that cannot say counts as not connected
            self._call_out_failed()
            connected = False
        if gate.motion_link_up is True and not connected:
            return replace(gate, motion_link_up=False)
        return gate

    # -- one tick of an active stream -----------------------------------------------------------

    def _step(
        self, stream: _Stream, sample: LoopSample | None, tick: Tick, now_ns: int, *, first: bool
    ) -> None:
        """Steps 2 to 9 for the active stream."""
        stream.ticks += 1
        if tick.woke_ns - tick.due_ns > _LATE_TICK_NS:
            stream.late_ticks += 1
        if tick.skipped > 0:
            stream.skipped_ticks += tick.skipped
        row = _Row(tick, now_ns, stream.motion_id)

        # Step 2: loop stall.
        last_send = stream.last_send_ns
        if not first and last_send is not None:
            gap_ns = now_ns - last_send
            if gap_ns > _MAX_SEND_GAP_NS:
                self._fault(
                    stream,
                    "loop_stalled",
                    {"gap_s": gap_ns / 1e9, "limit_s": MAX_SEND_GAP_S},
                )
                _freeze(stream)
                if stream.state != _HOLDING:
                    self._enter_holding(stream, now_ns)

        # Step 3: watchdog; end requests and faults from the previous tick begin the stop.
        if (
            stream.state == _RUNNING
            and stream.hold
            and now_ns - stream.t_alive_ns > self._heartbeat_timeout_ns
        ):
            self._request_end(stream, "heartbeat_lost")
        if stream.state == _RUNNING and (stream.end_reason is not None or stream.fault is not None):
            self._begin_stop(stream, now_ns)
        # Ruling 50: the loop bounds its own stopping, from the tick on which it began.
        if (
            stream.state == _STOPPING
            and stream.stop_begin_ns is not None
            and now_ns - stream.stop_begin_ns > self._stop_timeout_ns
        ):
            # The host is asked to latch also when Stop is already set (BOARD.md ruling 84): a
            # stop that overran during an operator's planned stop is a fault, and the Stop
            # sequence then goes to its reset rung at once instead of waiting out its own time.
            self._fault(
                stream,
                "stop_overrun",
                {
                    "stopping_s": (now_ns - stream.stop_begin_ns) / 1e9,
                    "limit_s": self._stop_timeout_ns / 1e9,
                },
                override=True,
            )
            stream.aborted = True
            self._ring_append(row.done(stream, sample, fresh=False))
            self._finish(stream, now_ns)
            return
        if (
            stream.state == _HOLDING
            and stream.hold_since_ns is not None
            and now_ns - stream.hold_since_ns > self._settle_timeout_ns
        ):
            self._fault(
                stream,
                "not_settled",
                {"timeout_s": self._settle_timeout_ns / 1e9},
            )
            self._ring_append(row.done(stream, sample, fresh=False))
            self._finish(stream, now_ns)
            return

        # Step 4: readiness gate (checked in full for the first tick by _begin).
        fresh = False
        if sample is None:
            self._fault(stream, "stale_feedback", _stale_detail("no_sample", None))
            stream.aborted = True
            self._ring_append(row.done(stream, sample, fresh=False))
            self._finish(stream, now_ns)
            return
        gate = self._gate_inputs(sample)
        verdict = check_gate(gate, starting=False)
        if verdict.ready:
            fresh = True
        elif verdict.hard:
            failure = verdict.failure or "session"
            cause = _GATE_LATCH_CAUSE.get(failure, "gate_failed")
            self._fault(stream, cause or failure, {"failure": failure}, latch=cause is not None)
            stream.aborted = True
            self._ring_append(row.done(stream, sample, fresh=False))
            self._finish(stream, now_ns)
            return
        else:
            # Soft: only freshness fails. The planned stop runs now, guarded against the last
            # fresh position; the stream cannot settle on stale data.
            self._fault(stream, "stale_feedback", _stale_detail("stale_feedback", gate))
            if stream.state == _RUNNING:
                self._begin_stop(stream, now_ns)
        if fresh:
            measured = _joints(sample.q_actual_deg)
            stream.last_fresh = measured

        # Step 5: generator.
        previous = stream.prev_sent
        assert previous is not None
        if stream.state in (_RUNNING, _STOPPING):
            generated, state = self._generate(stream)
            if state is None:
                self._enter_holding(stream, now_ns)
            else:
                stream.s = state.s
                stream.v = state.v
                if state.finished:
                    if stream.state == _RUNNING and stream.end_reason is None:
                        stream.end_reason = "arrived"
                    self._enter_holding(stream, now_ns)
        else:
            generated = previous
        row.generated = generated

        # Step 6: last-line guard.
        reference = stream.last_fresh
        assert reference is not None
        assert stream.window is not None
        step_max_deg = self._first_step_max_deg if stream.sends == 0 else self._step_max_deg
        try:
            result = apply_guard(
                generated,
                measured_deg=reference,
                previous_sent_deg=previous,
                window_deg=stream.window,
                limits=self._limits,
                step_max_deg=step_max_deg,
            )
        except ValueError as exc:
            result = None
            guard_error = _short(exc)
        else:
            guard_error = None
        if result is None or result.abort or result.target_deg is None:
            detail: dict[str, Any] = {"reason": guard_error}
            if result is not None:
                detail = {
                    "reason": result.reason,
                    "joint": None if result.joint is None else result.joint + 1,
                }
                if result.reason == "step":
                    # Ruling 91: a step over the bound is not sent; the stream ends (a fault
                    # latch, through the host).
                    detail["excess_deg"] = result.excess_deg
                    detail["step_limit_deg"] = step_max_deg
            self._fault(stream, "guard_violation", detail)
            stream.aborted = True
            self._ring_append(row.done(stream, sample, fresh=fresh))
            self._finish(stream, now_ns)
            return
        target = result.target_deg
        if result.violated:
            stream.clamps += 1
            row.clamped = True
            joint = result.joint if result.joint is not None else 0
            self._fault(
                stream,
                "guard_violation",
                {
                    "joint": joint + 1,
                    "excess_deg": result.excess_deg,
                    "window_deg": stream.window[joint],
                },
            )

        # Step 7: send, then drain.
        try:
            command = servoj_command(
                target, t_s=SERVOJ_T_S, lookahead=SERVOJ_LOOKAHEAD, gain=SERVOJ_GAIN
            )
        except ValueError as exc:
            self._fault(stream, "generator_error", {"error": _short(exc)})
            stream.aborted = True
            self._ring_append(row.done(stream, sample, fresh=fresh))
            self._finish(stream, now_ns)
            return
        if self._failed_stream is stream:
            raise _CallOutFailed  # ruling 57(a): a host or sink call raised; nothing is sent
        try:
            self._sink.send(command)
        except Exception as exc:  # noqa: BLE001 - any failure to send is the loss of the link
            self._link_lost(stream, exc, sent=isinstance(exc, ConnectionClosed) and exc.sent)
            self._ring_append(row.done(stream, sample, fresh=fresh))
            self._finish(stream, now_ns)
            return
        stream.prev_sent = target
        row.sent = target
        stream.sends += 1
        self._sends_total += 1
        if last_send is not None:
            gap_ns = now_ns - last_send
            stream.longest_send_gap_ns = max(stream.longest_send_gap_ns, gap_ns)
            self._longest_send_gap_ns = max(self._longest_send_gap_ns, gap_ns)
        stream.last_send_ns = now_ns
        try:
            replies = self._sink.drain()
        except Exception as exc:  # noqa: BLE001 - a closed or broken link: nothing more is sent
            self._link_lost(stream, exc, sent=True)
            self._ring_append(row.done(stream, sample, fresh=fresh))
            self._finish(stream, now_ns)
            return
        for reply in replies:
            stream.replies += 1
            self._replies_total += 1
            if _is_error_reply(reply):
                stream.error_replies += 1
                self._error_replies_total += 1
                self._fault(
                    stream,
                    "servoj_rejected",
                    {"error_id": reply.error_id, "reply": _short(reply.frame)},
                )

        # Step 8: monitors, on fresh ticks only.
        if fresh:
            self._monitor(stream, sample, generated, row)
        settled = False
        if stream.state == _HOLDING:
            # Ruling 90: only a new feedback packet counts as another still tick.
            settled = stream.settle.update(
                _joints(sample.q_actual_deg), fresh, packet_seq=sample.packet_seq
            )

        # Step 9: tick ring, state, status.
        self._ring_append(row.done(stream, sample, fresh=fresh))
        if settled:
            stream.settled_ns = now_ns
            stream.settled_deg = stream.last_fresh
            self._finish(stream, now_ns)
            return
        self._report_status(stream)

    def _generate(self, stream: _Stream) -> tuple[Joints, ProfileState | None]:
        """Advance the profile one period: ``(g, state)``, or ``(previous, None)`` on an error."""
        previous = stream.prev_sent
        assert previous is not None
        assert stream.path is not None
        profile = stream.profile
        try:
            state = profile.step()
            error = getattr(profile, "error", None)
            if error is None:
                position = float(state.s)
                if not (math.isfinite(position) and math.isfinite(float(state.v))):
                    error = "the profile returned a non-finite state"
                else:
                    return stream.path.at(position), state
        except Exception as exc:  # noqa: BLE001 - a profile failure is the fault generator_error
            error = f"{type(exc).__name__}: {exc}"
        self._fault(stream, "generator_error", {"error": _short(error)})
        _freeze(stream)
        return previous, None

    def _monitor(self, stream: _Stream, sample: LoopSample, generated: Joints, row: _Row) -> None:
        """Step 8: tracking, stall and tool speed against the measured position (fresh only).

        Also the cruise figures of motion.md 16. A tick is at cruise when, after step 5, the
        stream is running at ``v >= 0.9 v_s`` (every running tick is fresh: a failed freshness
        check begins the stop first). Each tick at cruise advanced the profile one period at
        cruise speed and counts towards ``cruise_s``; it puts ``e[lead] / v_lim[lead]`` in the
        lag window.
        """
        measured = stream.last_fresh
        assert measured is not None
        assert stream.track is not None
        assert stream.limits is not None
        assert stream.tracking is not None
        assert stream.stall is not None
        assert stream.tool is not None
        errors = tuple(abs(generated[j] - measured[j]) for j in range(6))
        row.tracking = errors
        for j in range(6):
            if not errors[j] <= stream.peak_track_deg[j]:
                stream.peak_track_deg[j] = errors[j]
        joint = stream.tracking.update(generated, measured)
        if joint is not None:
            self._fault(
                stream,
                "tracking_error",
                {
                    "joint": joint + 1,
                    "error_deg": errors[joint],
                    "threshold_deg": stream.track[joint],
                },
            )
        joint = stream.stall.update(generated, measured)
        if joint is not None:
            self._fault(stream, "stalled", {"joint": joint + 1})
        xyz = sample.tool_xyz_mm
        speed = stream.tool.update((xyz[0], xyz[1], xyz[2]), sample.timestamp_ms)
        measured_speed = stream.tool.last_speed_mm_s
        row.tool_speed = measured_speed
        if not measured_speed <= stream.peak_tool_mm_s:
            stream.peak_tool_mm_s = measured_speed
        if speed is not None:
            self._fault(
                stream,
                "tool_speed",
                {"speed_mm_s": speed, "limit_mm_s": stream.tool.threshold_mm_s},
            )
        limits = stream.limits
        lead = stream.lead
        if stream.state == _RUNNING and stream.v >= _CRUISE_SHARE * limits.v_s:
            stream.cruise_ticks += 1
            if limits.v_lim_deg_s[lead] > 0.0:
                _lag_put(stream, errors[lead] / limits.v_lim_deg_s[lead])

    # -- state changes ---------------------------------------------------------------------------

    def _request_end(self, stream: _Stream, reason: str) -> None:
        """A planned stop with ``reason``; the first cause of a motion's end is the one kept."""
        if stream.end_reason is None:
            stream.end_reason = _short(reason)

    def _begin_stop(self, stream: _Stream, now_ns: int) -> None:
        """RUNNING -> STOPPING: the profile's planned stop along the same path."""
        if stream.end_reason is None:
            stream.end_reason = "fault"
        try:
            stream.profile.begin_stop()
            error = getattr(stream.profile, "error", None)
        except Exception as exc:  # noqa: BLE001 - a profile failure is the fault generator_error
            error = f"{type(exc).__name__}: {exc}"
        if error is not None:
            self._fault(stream, "generator_error", {"error": _short(error)})
            _freeze(stream)
            self._enter_holding(stream, now_ns)
            return
        stream.state = _STOPPING
        stream.stop_begin_ns = now_ns
        stream.stop_begin_deg = stream.last_fresh

    def _enter_holding(self, stream: _Stream, now_ns: int) -> None:
        """The profile is at rest: repeat the last target until settled."""
        if stream.stop_begin_ns is None:
            stream.stop_begin_ns = now_ns
            stream.stop_begin_deg = stream.last_fresh
        stream.state = _HOLDING
        stream.hold_since_ns = now_ns

    def _fault(
        self,
        stream: _Stream,
        name: str,
        detail: Mapping[str, Any],
        *,
        latch: bool = True,
        override: bool = False,
    ) -> None:
        """Record a fault; the first one of a motion is reported to the host (sets the latch).

        ``override`` (``stop_overrun``) replaces an earlier fault in the record, keeping its name
        as ``previous_fault``; the host is asked to latch only if this motion has not already.
        """
        if stream.fault is not None:
            if not override:
                return
            detail = {**detail, "previous_fault": stream.fault}
        stream.fault = name
        stream.fault_detail = dict(detail)
        if stream.end_reason is None:
            stream.end_reason = "fault"
        if not latch or stream.latched:
            return
        stream.latched = True
        self._faults_total += 1
        try:
            self._host.fault(name, {"motion_id": stream.motion_id, **detail})
        except Exception:  # noqa: BLE001 - the stream ends on this tick (ruling 57(a))
            self._call_out_failed()

    def _link_lost(self, stream: _Stream, exc: Exception, *, sent: bool) -> None:
        stream.aborted = True
        self._fault(
            stream,
            "motion_link_lost",
            {"error": _short(f"{type(exc).__name__}: {exc}"), "sent": sent},
        )

    def _report_status(self, stream: _Stream) -> None:
        status = "running" if stream.state == _RUNNING else "stopping"
        if status != stream.reported:
            stream.reported = status
            try:
                self._host.stream_status(stream.motion_id, status)
            except Exception:  # noqa: BLE001 - the stream ends on this tick (ruling 57(a))
                self._call_out_failed()

    def _finish(self, stream: _Stream, now_ns: int) -> None:
        """The stream ends (``IDLE``): nothing more is sent; the record goes to the host."""
        if self._stream is stream:
            self._stream = None
        stream.state = _IDLE
        stream.ended_ns = now_ns
        if stream.end_reason is None:
            stream.end_reason = "fault"
            if stream.fault is None and stream.aborted:
                stream.fault = "aborted"
        if stream.reported is not None:
            stream.reported = None
            try:
                self._host.stream_status(None, None)
            except Exception:  # noqa: BLE001 - reporting never stops the loop
                self._call_out_failed()
        try:
            self._host.motion_ended(_safe_record(stream))
        except Exception:  # noqa: BLE001 - reporting never stops the loop
            self._call_out_failed()

    def _refuse(
        self,
        request: Any,
        now_ns: int,
        end_reason: str,
        fault: str | None,
        *,
        latch: bool = False,
        detail: Mapping[str, Any] | None = None,
        stream: _Stream | None = None,
    ) -> None:
        """End a motion that never streamed: nothing is sent; the record goes to the host."""
        if not isinstance(request, MotionRequest):
            self._internal_errors += 1
            return
        if stream is None:
            stream = _Stream(request, now_ns)
        stream.end_reason = end_reason
        if fault is not None:
            stream.fault = fault
            stream.fault_detail = dict(detail) if detail is not None else None
            if latch:
                self._faults_total += 1
                try:
                    self._host.fault(fault, {"motion_id": stream.motion_id, **(detail or {})})
                except Exception:  # noqa: BLE001 - the motion ends whatever the host does
                    self._call_out_failed()
        elif detail is not None:
            stream.fault_detail = dict(detail)
        stream.aborted = fault == "aborted"
        if self._stream is stream:
            self._stream = None
        stream.state = _IDLE
        stream.ended_ns = now_ns
        try:
            self._host.motion_ended(_safe_record(stream))
        except Exception:  # noqa: BLE001 - reporting never stops the loop
            self._call_out_failed()

    def _ring_append(self, row: _Row) -> None:
        self._ring.append(row)


class _CallOutFailed(Exception):
    """Raised inside a tick before step 7 when a host or sink call raised on the same tick."""


def _freeze(stream: _Stream) -> None:
    """Freeze the profile; the stream holds its last target whether or not that succeeds."""
    try:
        stream.profile.freeze()
    except Exception:  # noqa: BLE001 - HOLDING repeats the previous target either way
        return


def _motion_id(request: Any) -> object:
    return getattr(request, "motion_id", None)


class _Row:
    """The tick-ring entry being filled during one tick."""

    __slots__ = (
        "clamped",
        "fresh",
        "generated",
        "measured",
        "motion_id",
        "now_ns",
        "packet_seq",
        "s",
        "sent",
        "state",
        "tick",
        "tool_speed",
        "tracking",
        "v",
    )

    def __init__(self, tick: Tick, now_ns: int, motion_id: str) -> None:
        self.tick = tick
        self.now_ns = now_ns
        self.motion_id = motion_id
        self.generated: Joints | None = None
        self.sent: Joints | None = None
        self.tracking: tuple[float, ...] | None = None
        self.tool_speed: float | None = None
        self.clamped = False
        self.state = _IDLE
        self.s = 0.0
        self.v = 0.0
        self.measured: Any = None
        self.packet_seq: Any = None
        self.fresh = False

    def done(self, stream: _Stream, sample: LoopSample | None, *, fresh: bool) -> _Row:
        """Take the end-of-tick facts of ``stream`` and ``sample``; the row is then complete."""
        self.state = stream.state
        self.s = stream.s
        self.v = stream.v
        self.measured = None if sample is None else sample.q_actual_deg
        self.packet_seq = None if sample is None else sample.packet_seq
        self.fresh = fresh
        return self


class _TickRing:
    """The last ``size`` ticks with a stream active, in storage allocated once (ruling 57(b)).

    Each row keeps references to the values the loop did not make (tick fields, the motion id,
    the measured joints and packet sequence of the sample) and copies the numbers it made into
    one array of doubles, so a tick adds no object that outlives it. ``append`` is called by the
    motion thread, ``rows`` by any thread; both hold the lock only while copying.
    """

    __slots__ = ("_count", "_flags", "_floats", "_lock", "_next", "_refs", "_size")

    def __init__(self, size: int) -> None:
        self._size = size
        self._lock = threading.Lock()
        self._refs: list[Any] = [None] * (size * _RING_REFS)
        self._floats: array[float] = array("d", bytes(8 * size * _RING_FLOATS))
        self._flags = bytearray(size)
        self._next = 0
        self._count = 0

    def append(self, row: _Row) -> None:
        tick = row.tick
        flags = 0
        with self._lock:
            slot = self._next
            r = slot * _RING_REFS
            refs = self._refs
            refs[r] = tick.index
            refs[r + 1] = tick.due_ns
            refs[r + 2] = tick.woke_ns
            refs[r + 3] = row.now_ns if row.sent is not None else None
            refs[r + 4] = row.motion_id
            refs[r + 5] = row.state
            refs[r + 6] = row.measured
            refs[r + 7] = row.packet_seq
            refs[r + 8] = row.fresh
            refs[r + 9] = row.clamped
            refs[r + 10] = tick.skipped
            f = slot * _RING_FLOATS
            floats = self._floats
            floats[f] = row.s
            floats[f + 1] = row.v
            if row.tool_speed is not None:
                floats[f + 2] = row.tool_speed
                flags |= _RING_HAS_TOOL_SPEED
            for offset, values, flag in (
                (3, row.generated, _RING_HAS_GENERATED),
                (9, row.sent, _RING_HAS_SENT),
                (15, row.tracking, _RING_HAS_TRACKING),
            ):
                if values is not None:
                    for j in range(6):
                        floats[f + offset + j] = values[j]
                    flags |= flag
            self._flags[slot] = flags
            self._next = (slot + 1) % self._size
            if self._count < self._size:
                self._count += 1

    def snapshot(self) -> _TickRows:
        """The rows as they are now, oldest first. The lock is held only for three flat copies
        of the storage (the motion thread waits for it at its next ``append``: copying row by row
        under it held that thread for 2 to 3 ms, measured in T7.12c); the rows are made from the
        copies, after it is released, as they are iterated."""
        with self._lock:
            count = self._count
            first = (self._next - count) % self._size
            refs = self._refs[:]
            floats = self._floats[:]
            flags = bytes(self._flags)
        return _TickRows(first, count, self._size, refs, floats, flags)


class _TickRows:
    """The tick ring's rows from flat copies, made one at a time; iterable more than once."""

    __slots__ = ("_count", "_first", "_flags", "_floats", "_refs", "_size")

    def __init__(
        self, first: int, count: int, size: int, refs: list[Any], floats: array[float], flags: bytes
    ) -> None:
        self._first = first
        self._count = count
        self._size = size
        self._refs = refs
        self._floats = floats
        self._flags = flags

    def __len__(self) -> int:
        return self._count

    def __iter__(self) -> Iterator[Mapping[str, Any]]:
        refs_all, floats_all, flags_all = self._refs, self._floats, self._flags
        for k in range(self._count):
            s = (self._first + k) % self._size
            ref = refs_all[s * _RING_REFS : (s + 1) * _RING_REFS]
            num = tuple(floats_all[s * _RING_FLOATS : (s + 1) * _RING_FLOATS])
            flag = flags_all[s]
            yield {
                "tick": ref[0],
                "due_ns": ref[1],
                "woke_ns": ref[2],
                "send_ns": ref[3],
                "motion_id": ref[4],
                "state": ref[5],
                "s": num[0],
                "v": num[1],
                "generated_deg": num[3:9] if flag & _RING_HAS_GENERATED else None,
                "sent_deg": num[9:15] if flag & _RING_HAS_SENT else None,
                "measured_deg": ref[6],
                "packet_seq": ref[7],
                "fresh": ref[8],
                "tracking_error_deg": num[15:21] if flag & _RING_HAS_TRACKING else None,
                "tool_speed_mm_s": num[2] if flag & _RING_HAS_TOOL_SPEED else None,
                "clamped": ref[9],
                "skipped": ref[10],
            }


def _safe_record(stream: _Stream) -> dict[str, Any]:
    """The motion record; a minimal one if the full record cannot be built."""
    try:
        return _record(stream)
    except Exception:  # noqa: BLE001 - the host always gets a record of the motion's end
        return {
            "motion_id": stream.motion_id,
            "end_reason": stream.end_reason,
            "fault": stream.fault,
            "aborted": stream.aborted,
            "ended_ns": stream.ended_ns,
            "cruise_s": stream.cruise_ticks * TICK_PERIOD_S,
        }


def _record(stream: _Stream) -> dict[str, Any]:
    """The motion record of motion.md 16 and 18, as plain values."""
    request = stream.request
    limits = stream.limits
    metrics = stream.metrics
    lead = stream.lead
    jog = request.jog if isinstance(request.jog, tuple) else None
    path = stream.path
    stop_time_s = None
    stop_distance_deg = None
    settle_time_s = None
    if stream.settled_ns is not None:
        if stream.stop_begin_ns is not None:
            stop_time_s = (stream.settled_ns - stream.stop_begin_ns) / 1e9
        if stream.hold_since_ns is not None:
            settle_time_s = (stream.settled_ns - stream.hold_since_ns) / 1e9
        if stream.stop_begin_deg is not None and stream.settled_deg is not None:
            stop_distance_deg = abs(stream.settled_deg[lead] - stream.stop_begin_deg[lead])
    return {
        "motion_id": stream.motion_id,
        "kind": request.kind,
        "owner_client_id": request.owner_client_id,
        "hold": stream.hold,
        "request": {
            "joint": None if jog is None else jog[0] + 1,
            "direction": None if jog is None else jog[1],
            "effective_ns": request.effective_ns,
            "joint_caps_deg_s": request.joint_caps_deg_s,
            "tool_cap_mm_s": request.tool_cap_mm_s,
        },
        "speed_fraction": request.speed_fraction,
        "v_s": None if limits is None else limits.v_s,
        "v_lim_deg_s": None if limits is None else limits.v_lim_deg_s,
        "path_tool_speed_mm_s": None if limits is None else limits.tool_speed_mm_s,
        "path": None
        if metrics is None or path is None
        else {
            "samples": len(path.samples),
            "length": path.length,
            "dj_deg": metrics.dj_deg,
            "d_deg": metrics.d_deg,
            "p_mm": metrics.p_mm,
            "c_deg": metrics.c_deg,
        },
        "lead_joint": None if limits is None else lead + 1,
        "start_deg": stream.start_deg,
        "started_ns": stream.started_ns,
        "stop_begin_ns": stream.stop_begin_ns,
        "profile_end_ns": stream.hold_since_ns,
        "settled_ns": stream.settled_ns,
        "ended_ns": stream.ended_ns,
        "end_reason": stream.end_reason,
        "fault": stream.fault,
        "fault_detail": stream.fault_detail,
        "aborted": stream.aborted,
        "final_s": stream.s,
        "lag_s": _lag_95(stream),
        "cruise_s": stream.cruise_ticks * TICK_PERIOD_S,
        "stop_time_s": stop_time_s,
        "stop_distance_deg": stop_distance_deg,
        "settle_time_s": settle_time_s,
        "speed_deg_s": None if limits is None else limits.v_lim_deg_s[lead],
        "peak_tracking_error_deg": tuple(stream.peak_track_deg),
        "peak_tool_speed_mm_s": stream.peak_tool_mm_s,
        "ticks": stream.ticks,
        "late_ticks": stream.late_ticks,
        "skipped_ticks": stream.skipped_ticks,
        "longest_send_interval_s": stream.longest_send_gap_ns / 1e9,
        "sends": stream.sends,
        "guard_clamps": stream.clamps,
        "servoj_replies": stream.replies,
        "servoj_error_replies": stream.error_replies,
    }
