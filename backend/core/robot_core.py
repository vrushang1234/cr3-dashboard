"""The per-robot core of the ``dobot_cr_v3`` driver (core.md section 4).

Threads of one unit and what each owns (core.md 4.1):

==========================  ===================================================================
``cr3-fb-<id>``             the feedback ``PacketStream`` (port 30004); read cycles, tracker
``cr3-dash-<id>``           the dashboard ``TextChannel`` (port 29999); the job queue's worker
``cr3-sup-<id>``            no socket; schedules link attempts and polls, republishes
``cr3-recinfo-<id>``        no socket; refreshes the active recording's figures (file stat)
==========================  ===================================================================

The recorder's own writer thread (``cr3-rec-<id>``) belongs to ``Recorder``. A socket is
connected, used and closed only by its owning thread. Every other thread reaches the unit through
the state lock (held for microseconds, never across I/O, logging or a blocking call), the job
queue's lock, or the rings lock. Lock order: state lock, then job-queue lock or rings lock; no
thread takes the state lock while holding another of them. Control threads (the first three) do
no file, JSON or logging-handler work; events are handed to the event bus after the state lock is
released, in publication order.
"""

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from enum import IntEnum
from itertools import islice
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

from backend.core.capabilities import (
    CAPABILITY_PHASE,
    Capability,
    CapabilityStatus,
    capability_statuses,
)
from backend.core.config import Config, RobotConfig
from backend.core.diagnostics import RawPacketRecord, RobotDiagnostics
from backend.core.drivers import (
    Command,
    CommandResult,
    EndEffectorDescription,
    EndEffectorDriver,
)
from backend.core.events import EventBus, EventLevel
from backend.core.models import ROBOT_MODELS, RobotModelSpec
from backend.core.recording import Recorder, RecordingInfo
from backend.core.snapshot import (
    AlarmView,
    ControlView,
    EndEffectorView,
    FeedbackView,
    HealthCounters,
    LinkState,
    LinkStatus,
    MotionView,
    OperationView,
    PlotSample,
    RobotSnapshot,
    StopPhase,
    StopView,
    link_message,
)
from backend.core.state_machine import (
    CommandKind,
    GuardFacts,
    RobotState,
    StateInputs,
    check_command,
    derive_state,
    state_message,
)
from backend.core.tracker import (
    REST_TIME_MS,
    FeedbackTracker,
    TrackerCounters,
    is_fresh,
)
from backend.robot.alarms import AlarmTable, DescribedAlarm
from backend.robot.dashboard import ReadOnlyDashboard
from backend.robot.errors import (
    AlarmTableError,
    CommandRejected,
    ConnectFailed,
    ConnectionClosed,
    FeedbackFormatError,
    MalformedReply,
    NotInTcpMode,
    ProtocolError,
    ReplyTimeout,
    TransportError,
)
from backend.robot.feedback import decode
from backend.robot.modes import robot_mode_name, robot_type_name
from backend.robot.transport import Exchange, PacketStream, TextChannel
from backend.robot.wire import (
    ErrorIds,
    classify_echo,
    get_error_id_command,
    parse_reply,
)

__all__ = [
    "COMMAND_BOUND",
    "DOBOT_CR_V3_DRIVER",
    "QUERY_BOUND",
    "RETRY_DELAYS_S",
    "DobotCrV3Driver",
    "ExchangeOrigin",
    "ExchangeRecord",
    "Job",
    "JobClass",
    "JobPutResult",
    "JobQueue",
    "RobotCore",
]

_log = logging.getLogger("cr3.core.robot_core")
_exchange_log = logging.getLogger("cr3.core.exchange")

# --- timing (core.md 4.2 to 4.5) ---------------------------------------------------------------
RETRY_DELAYS_S: Final[tuple[float, ...]] = (0.2, 0.5, 1.0, 2.0)  # then 2.0 for ever
TCP_MODE_RETRY_S: Final[float] = 2.0
CONNECT_TIMEOUT_S: Final[float] = 3.0  # protocol.md 3.6
REPLY_TIMEOUT_S: Final[float] = 2.0
SUPERVISOR_PERIOD_S: Final[float] = 0.02
REPUBLISH_AFTER_S: Final[float] = 0.1
RECORDING_REFRESH_S: Final[float] = 0.25

_NS_PER_S: Final[int] = 1_000_000_000
_NS_PER_MS: Final[int] = 1_000_000
_FIRST_BYTE_NS: Final[int] = 1 * _NS_PER_S
_BYTE_GAP_NS: Final[int] = 250 * _NS_PER_MS
_INVALID_NS: Final[int] = 1 * _NS_PER_S
_DRAIN_MAX_S: Final[float] = 0.02
_RECEIVE_SLICE_S: Final[float] = 0.1  # the byte deadline is checked between slices
_WAIT_SLICE_S: Final[float] = 0.1
_REST_TIME_NS: Final[int] = round(REST_TIME_MS * _NS_PER_MS)
_RATE_WINDOW_NS: Final[int] = 1 * _NS_PER_S

# --- rings (core.md 4.3, 4.4, 5, 12) -----------------------------------------------------------
PLOT_RING: Final[int] = 1250
RAW_RING: Final[int] = 250
EXCHANGE_RING: Final[int] = 2000
HISTORY_RING: Final[int] = 500

# --- job queue bounds (core.md 4.4) ------------------------------------------------------------
QUERY_BOUND: Final[int] = 64
COMMAND_BOUND: Final[int] = 16

# Lag histogram for the timing statistics: 0.1 ms bins up to 200 ms, then one overflow bin.
_LAG_BIN_MS: Final[float] = 0.1
_LAG_BINS: Final[int] = 2000

_TCP_MODE_REASONS: Final[frozenset[str]] = frozenset({"tcp_mode_closed", "tcp_mode_reply"})
_ALWAYS_ACCEPTED: Final[frozenset[CommandKind]] = frozenset(
    {CommandKind.STOP, CommandKind.MOTION_HEARTBEAT, CommandKind.MOTION_STOP}
)
_WARNING_STATES: Final[frozenset[RobotState]] = frozenset(
    {
        RobotState.DISCONNECTED,
        RobotState.NOT_IN_TCP_MODE,
        RobotState.WRONG_ROBOT,
        RobotState.ERROR,
        RobotState.EXTERNAL_CONTROL,
    }
)

ExchangeOrigin = Literal["operator", "server", "poll"]
Port = Literal["dashboard", "feedback", "motion"]


def _now_ns() -> int:
    return time.perf_counter_ns()


# ===============================================================================================
# The priority job queue of the dashboard worker (core.md 4.4)
# ===============================================================================================


class JobClass(IntEnum):
    """Priority classes; a lower value is served first."""

    STOP = 0
    COMMAND = 1
    QUERY = 2
    POLL = 3


@dataclass(frozen=True, slots=True)
class Job:
    """One request for the dashboard worker."""

    job_class: JobClass
    command: str  # the request exactly as it will be sent
    origin: ExchangeOrigin


JobPutResult = Literal["queued", "merged", "dropped", "busy"]


class JobQueue:
    """Four FIFO classes served in priority order: ``STOP``, ``COMMAND``, ``QUERY``, ``POLL``.

    Bounds: one pending ``POLL`` job per command (a second is ``dropped``); ``QUERY`` 64 and
    ``COMMAND`` 16 (a full class answers ``busy``); ``STOP`` is never refused and a duplicate of a
    pending one is ``merged``. Thread-safe.
    """

    def __init__(
        self, *, query_bound: int = QUERY_BOUND, command_bound: int = COMMAND_BOUND
    ) -> None:
        """Create an empty queue with the given class bounds."""
        self._condition = threading.Condition(threading.Lock())
        self._classes: tuple[deque[Job], ...] = tuple(deque() for _ in JobClass)
        self._bounds: Mapping[JobClass, int] = MappingProxyType(
            {JobClass.QUERY: query_bound, JobClass.COMMAND: command_bound}
        )

    def put(self, job: Job) -> JobPutResult:
        """Queue ``job`` and say what happened to it."""
        with self._condition:
            pending = self._classes[job.job_class]
            if job.job_class is JobClass.STOP:
                if job in pending:
                    return "merged"
            elif job.job_class is JobClass.POLL:
                if any(other.command == job.command for other in pending):
                    return "dropped"
            elif len(pending) >= self._bounds[job.job_class]:
                return "busy"
            pending.append(job)
            self._condition.notify()
            return "queued"

    def get(self, timeout_s: float) -> Job | None:
        """The next job, waiting at most ``timeout_s``; ``None`` if none came or on ``wake``."""
        with self._condition:
            job = self._take_locked()
            if job is None:
                self._condition.wait(max(timeout_s, 0.0))
                job = self._take_locked()
            return job

    def _take_locked(self) -> Job | None:
        for pending in self._classes:
            if pending:
                return pending.popleft()
        return None

    def wake(self) -> None:
        """Wake every thread waiting in ``get``."""
        with self._condition:
            self._condition.notify_all()

    def clear(self, *, keep_stop: bool = True) -> tuple[Job, ...]:
        """Remove and return the pending jobs (except ``STOP`` jobs if ``keep_stop``)."""
        with self._condition:
            removed: list[Job] = []
            for job_class, pending in zip(JobClass, self._classes, strict=True):
                if keep_stop and job_class is JobClass.STOP:
                    continue
                removed.extend(pending)
                pending.clear()
            return tuple(removed)

    def pending(self) -> tuple[Job, ...]:
        """The pending jobs in the order they will be served."""
        with self._condition:
            return tuple(job for pending in self._classes for job in pending)

    def __len__(self) -> int:
        """The number of pending jobs."""
        with self._condition:
            return sum(len(pending) for pending in self._classes)


# ===============================================================================================
# Records
# ===============================================================================================


@dataclass(frozen=True, slots=True)
class ExchangeRecord:
    """One dashboard exchange with what the core knows about it (core.md 4.4)."""

    seq: int  # 1, 2, 3 ... per robot over the server's life
    robot_id: str
    port: Literal["dashboard", "motion"]
    connection: int  # the dashboard connection number: 1, 2, 3 ...
    origin: ExchangeOrigin
    exchange: Exchange
    error_id: int | None  # the parsed ErrorID; None if the reply could not be parsed
    echo: str | None  # EchoClass value; None if the reply could not be parsed

    @property
    def failed(self) -> bool:
        """True unless a reply arrived and its ErrorID is 0."""
        return self.exchange.outcome != "reply" or self.error_id != 0

    def to_json(self) -> dict[str, Any]:
        """The keys of the preflight's ``transcript.jsonl`` plus ``origin`` and ``port``."""
        exchange = self.exchange
        return {
            "seq": self.seq,
            "connection": f"{self.port}-{self.connection}",
            "t_send_ns": exchange.t_send_ns,
            "t_done_ns": exchange.t_done_ns,
            "command": exchange.command,
            "outcome": exchange.outcome,
            "reply": exchange.reply,
            "stale": exchange.stale,
            "error_id": self.error_id,
            "echo": self.echo,
            "origin": self.origin,
            "port": self.port,
        }


_NO_STOP: Final[StopView] = StopView(latched=False, phase=None, cause=None)


@dataclass(frozen=True, slots=True)
class _ControlRecord:
    """Every input of the state machine other than the feedback packet (core.md 4.6)."""

    session_enabled: bool = False
    session_epoch: int = 0
    stop: StopView = _NO_STOP
    external_latched: bool = False
    external_reason: str | None = None
    speed_fraction: float = 0.25
    operation: OperationView | None = None
    motion: MotionView | None = None
    drag_ours: bool = False


@dataclass(frozen=True, slots=True)
class _PendingEvent:
    kind: str
    level: EventLevel
    message: str
    data: Mapping[str, Any]


class _CoreRecorder(Recorder):
    """The unit's recorder; tells the core at once when a recording starts or stops."""

    on_change: Callable[[], None] | None = None

    def start(self, *, label: str | None = None) -> RecordingInfo:
        """Start a recording (``Recorder.start``), then refresh the core's snapshot."""
        info = super().start(label=label)
        self._changed()
        return info

    def stop(self, *, reason: str = "operator") -> RecordingInfo:
        """Stop the recording (``Recorder.stop``), then refresh the core's snapshot."""
        info = super().stop(reason=reason)
        self._changed()
        return info

    def _changed(self) -> None:
        callback = self.on_change
        if callback is not None:
            callback()


def _alarm_json(alarm: DescribedAlarm) -> dict[str, Any]:
    """An alarm as the API's ``Alarm`` (api.md 5.2)."""
    info = alarm.info
    limit_joint: int | None = None
    limit_side: str | None = None
    if alarm.joint is None and 64 <= info.alarm_id <= 75:
        offset = info.alarm_id - 64
        limit_joint = offset // 2 + 1
        limit_side = "positive" if offset % 2 == 0 else "negative"
    return {
        "source": info.source,
        "joint": alarm.joint,
        "id": info.alarm_id,
        "known": info.known,
        "level": info.level,
        "description": info.description,
        "cause": info.cause,
        "solution": info.solution,
        "limit_joint": limit_joint,
        "limit_side": limit_side,
    }


def _alarm_key(alarm: DescribedAlarm) -> tuple[str, int | None, int]:
    return (alarm.info.source, alarm.joint, alarm.info.alarm_id)


def _transport_reason(exc: TransportError | ProtocolError) -> str:
    """The link reason of core.md 4.2 for a failed exchange or read."""
    if isinstance(exc, ConnectFailed):
        return exc.reason
    if isinstance(exc, ReplyTimeout):
        return "reply_timeout"
    if isinstance(exc, ProtocolError):
        return "protocol_error"
    return "closed_by_robot"


def _retry_delay_s(attempts: int, reason: str) -> float:
    if reason in _TCP_MODE_REASONS:
        return TCP_MODE_RETRY_S
    return RETRY_DELAYS_S[min(attempts, len(RETRY_DELAYS_S)) - 1]


# ===============================================================================================
# The robot core
# ===============================================================================================


class RobotCore:
    """The ``dobot_cr_v3`` robot unit (core.md 3.2 and 4). Constructed only by its driver."""

    def __init__(
        self,
        robot: RobotConfig,
        *,
        spec: RobotModelSpec,
        implemented: frozenset[Capability],
        granted: frozenset[Capability],
        simulated: bool,
        events: EventBus,
        recorder: Recorder,
        alarm_table: AlarmTable,
        end_effector: EndEffectorDescription | None,
        poll_period_s: float,
    ) -> None:
        """Build the unit; nothing is started and no socket is opened."""
        self.robot_id: str = robot.id
        self._robot = robot
        self._spec = spec
        self._implemented = implemented
        self._granted = granted
        self._simulated = simulated
        self._events = events
        self._recorder = recorder
        self._alarm_table = alarm_table
        self._end_effector = end_effector
        self._poll_period_ns = round(poll_period_s * _NS_PER_S)
        self._monitor = Capability.MONITOR in granted
        self._host = robot.address.host
        self._ports: Mapping[Port, int] = MappingProxyType(
            {
                "dashboard": robot.address.dashboard_port,
                "feedback": robot.address.feedback_port,
                "motion": robot.address.motion_port,
            }
        )
        self._capability_statuses = self._build_capability_statuses()
        if isinstance(recorder, _CoreRecorder):
            recorder.on_change = self._refresh_recording

        # Locks, thread control.
        self._state_lock = threading.Lock()
        self._rings_lock = threading.Lock()
        self._emit_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stopping = threading.Event()
        self._dashboard_go = threading.Event()
        self._feedback_go = threading.Event()
        self._threads: tuple[threading.Thread, ...] = ()
        self._jobs = JobQueue()
        self._outbox: deque[_PendingEvent] = deque()

        # State read by publication (written under the state lock).
        now_ns = _now_ns()
        initial_reason = "starting" if self._monitor else "phase_locked"
        self._links: dict[Port, LinkStatus] = {
            "dashboard": LinkStatus("dashboard", LinkState.OFF, initial_reason, now_ns, 0, None),
            "feedback": LinkStatus("feedback", LinkState.OFF, initial_reason, now_ns, 0, None),
            "motion": LinkStatus("motion", LinkState.OFF, "not_needed", now_ns, 0, None),
        }
        self._control = _ControlRecord()
        self._view: FeedbackView | None = None
        self._rest_since_ns: int | None = None
        self._tracker_counters = TrackerCounters(0, 0, 0.0, 0.0)
        self._error_ids: ErrorIds | None = None
        self._described: tuple[DescribedAlarm, ...] = ()
        self._alarms_t_ns: int | None = None
        self._alarm_view = AlarmView(error_ids=None, described=(), t_ns=None, flag_mismatch=False)
        self._control_view: ControlView | None = None
        self._recording_info: RecordingInfo | None = None
        self._recorder_dropped_done = 0
        self._recording_seen: tuple[str, int] | None = None  # (name, dropped rows)
        self._end_effector_view = (
            None
            if end_effector is None
            else EndEffectorView(
                comms="not_connected",
                homed=None,
                grasp=None,
                opening_permille=None,
                target_permille=None,
                force_percent=None,
                age_ms=None,
            )
        )
        self._prev_up: dict[Port, bool] = {"dashboard": False, "feedback": False}
        self._last_publish_ns = now_ns
        self._next_poll_ns: int | None = None

        # Counters, each written by one thread only.
        self._packets_total = 0
        self._resync_events = 0
        self._bytes_discarded = 0
        self._backlog_events = 0
        self._packets_superseded = 0
        self._feedback_connections = 0
        self._dashboard_connections = 0
        self._exchanges_total = 0
        self._exchange_failures = 0
        self._exchange_seq = 0
        self._last_replies: dict[str, str] = {}
        self._captured_exchange: Exchange | None = None
        self._alarm_flag: tuple[int, bool] | None = None
        self._last_cycle_rx_ns: int | None = None
        self._publish_gap_max_ns = 0
        self._lag_max_ms = 0.0
        self._lag_histogram = [0] * (_LAG_BINS + 1)

        # Rings (rings lock).
        self._plot_ring: deque[PlotSample] = deque(maxlen=PLOT_RING)
        self._raw_ring: deque[RawPacketRecord] = deque(maxlen=RAW_RING)
        self._exchange_ring: deque[ExchangeRecord] = deque(maxlen=EXCHANGE_RING)
        self._history_ring: deque[Mapping[str, Any]] = deque(maxlen=HISTORY_RING)

        self._snapshot: RobotSnapshot | None = None
        with self._state_lock:
            self._publish_locked(now_ns)
        self._outbox.clear()  # the first snapshot is not a change

    # ------------------------------------------------------------------ RobotUnit

    def start(self) -> None:
        """Start the threads. Without ``monitor`` in the grant nothing is started."""
        with self._lifecycle_lock:
            if not self._monitor or any(thread.is_alive() for thread in self._threads):
                return
            self._stopping.clear()
            self._jobs.clear(keep_stop=False)
            now_ns = _now_ns()
            with self._state_lock:
                for port in ("dashboard", "feedback"):
                    self._set_link_locked(
                        port, LinkState.CONNECTING, "starting", now_ns, attempts=0, next_ns=None
                    )
                self._publish_locked(now_ns)
            self._flush_events()
            self._dashboard_go.set()
            self._feedback_go.set()
            rid = self.robot_id
            self._threads = (
                threading.Thread(target=self._reader_main, name=f"cr3-fb-{rid}", daemon=True),
                threading.Thread(target=self._worker_main, name=f"cr3-dash-{rid}", daemon=True),
                threading.Thread(target=self._supervisor_main, name=f"cr3-sup-{rid}", daemon=True),
                threading.Thread(
                    target=self._recording_main, name=f"cr3-recinfo-{rid}", daemon=True
                ),
            )
            for thread in self._threads:
                thread.start()

    def stop(self, *, timeout_s: float = 3.0) -> None:
        """Stop every thread and close every socket; returns within ``timeout_s``."""
        deadline = time.perf_counter() + timeout_s
        with self._lifecycle_lock:
            self._stopping.set()
            self._dashboard_go.set()
            self._feedback_go.set()
            self._jobs.wake()
            reader = self._threads[0] if self._threads else None
            if reader is not None:
                reader.join(max(deadline - time.perf_counter(), 0.0))
            self._recorder.close()
            for thread in self._threads:
                thread.join(max(deadline - time.perf_counter(), 0.0))
            alive = [thread.name for thread in self._threads if thread.is_alive()]
            if alive:
                _log.warning(
                    "threads of robot %s did not stop in time: %s",
                    self.robot_id,
                    ", ".join(alive),
                    extra={"robot_id": self.robot_id},
                )
            if self._monitor:
                now_ns = _now_ns()
                with self._state_lock:
                    for port in ("dashboard", "feedback"):
                        self._set_link_locked(
                            port, LinkState.OFF, "shutdown", now_ns, attempts=0, next_ns=None
                        )
                    self._publish_locked(now_ns)
                self._flush_events()

    def snapshot(self) -> RobotSnapshot:
        """The newest snapshot: a plain reference read."""
        snapshot = self._snapshot
        assert snapshot is not None  # set in __init__
        return snapshot

    def submit(self, command: Command) -> CommandResult:
        """Admit or refuse ``command`` (core.md 7.3); never waits for the robot."""
        if command.robot_id != self.robot_id:
            raise ValueError(
                f"The command is for robot {command.robot_id!r}, not {self.robot_id!r}."
            )
        kind = command.kind
        now_ns = _now_ns()
        with self._state_lock:
            snapshot = self.snapshot()
            state = snapshot.state
            verdict = check_command(
                kind,
                state,
                self._guard_facts_locked(now_ns),
                implemented=self._implemented,
                granted=self._granted,
            )
            if not verdict.allowed:
                return CommandResult(False, verdict.code, state, None)
            if kind is CommandKind.REFRESH_ALARMS:
                outcome = self._jobs.put(Job(JobClass.QUERY, get_error_id_command(), "operator"))
                if outcome == "busy":
                    return CommandResult(False, "busy", state, None)
                return CommandResult(True, None, state, None)
            if kind not in _ALWAYS_ACCEPTED:
                # check_command refuses every command whose capability this build lacks;
                # anything else reaching here has no effect built yet.
                return CommandResult(False, "not_implemented", state, None)
            if kind is CommandKind.STOP and not self._control.stop.latched:
                self._control = replace(
                    self._control,
                    stop=StopView(latched=True, phase=StopPhase.PLANNED_STOP, cause="operator"),
                )
                self._publish_locked(now_ns)
            # motion_heartbeat and motion_stop act only on the active motion; there is none.
            state = self.snapshot().state
        self._flush_events()
        return CommandResult(True, None, state, None)

    def plot_samples(self, after_seq: int, *, limit: int = 500) -> tuple[PlotSample, ...]:
        """The samples with ``packet_seq > after_seq``, oldest first, at most ``limit``."""
        if limit < 1:
            return ()
        with self._rings_lock:
            ring = self._plot_ring
            if not ring or ring[-1].packet_seq <= after_seq:
                return ()
            newer = ring[-1].packet_seq - after_seq
            start = max(len(ring) - newer, 0)
            # packet_seq is contiguous within the ring except across the start of the server.
            while start > 0 and ring[start - 1].packet_seq > after_seq:
                start -= 1
            while start < len(ring) and ring[start].packet_seq <= after_seq:
                start += 1
            return tuple(islice(ring, start, start + limit))

    def capability_statuses(self) -> tuple[CapabilityStatus, ...]:
        """All nine capability statuses (fixed for the life of the unit)."""
        return self._capability_statuses

    def recorder(self) -> Recorder:
        """The unit's recorder; safe to use from any thread."""
        return self._recorder

    def diagnostics_view(self) -> RobotDiagnostics:
        """Copies of the rings of core.md 12, JSON-ready; ``_ns`` values are raw perf_counter_ns."""
        with self._rings_lock:
            exchanges = tuple(record.to_json() for record in self._exchange_ring)
            history = tuple(dict(row) for row in self._history_ring)
            raw = tuple(self._raw_ring)
        return RobotDiagnostics(
            exchanges=exchanges,
            state_history=history,
            feedback_ring=raw,
            timing=self._timing_json(),
        )

    # ------------------------------------------------------------------ helpers for the API

    @property
    def simulated(self) -> bool:
        """Whether this robot is simulated (core.md 3.5)."""
        return self._simulated

    @property
    def granted(self) -> frozenset[Capability]:
        """The capabilities granted to this robot."""
        return self._granted

    @property
    def end_effector(self) -> EndEffectorDescription | None:
        """The configured end effector's description, if any."""
        return self._end_effector

    @property
    def model(self) -> RobotModelSpec:
        """The robot model."""
        return self._spec

    @property
    def job_queue(self) -> JobQueue:
        """The dashboard worker's job queue (for inspection)."""
        return self._jobs

    # ------------------------------------------------------------------ capabilities

    def _build_capability_statuses(self) -> tuple[CapabilityStatus, ...]:
        passed: int | None = None
        if not self._simulated and self._granted:
            # The grant is a function of the passed level (session.md 8); invert it.
            passed = max(CAPABILITY_PHASE[c] for c in self._granted) - 1
        return capability_statuses(
            implemented=self._implemented,
            granted=self._granted,
            has_end_effector=self._end_effector is not None,
            limits_configured=self._robot.joint_limits_deg is not None,
            passed=passed,
            simulated=self._simulated,
        )

    # ------------------------------------------------------------------ publication

    def _set_link_locked(
        self,
        port: Port,
        state: LinkState,
        reason: str | None,
        now_ns: int,
        *,
        attempts: int,
        next_ns: int | None,
    ) -> None:
        old = self._links[port]
        changed = old.state is not state or old.reason != reason
        self._links[port] = LinkStatus(
            port=port,
            state=state,
            reason=reason,
            since_ns=now_ns if changed else old.since_ns,
            attempts=attempts,
            next_attempt_ns=next_ns,
        )
        if changed:
            level: EventLevel = (
                "info" if state in (LinkState.UP, LinkState.CONNECTING) else "warning"
            )
            if reason == "shutdown":
                level = "info"
            words = f"The {port} link is {state.value}"
            self._outbox.append(
                _PendingEvent(
                    kind="link",
                    level=level,
                    message=f"{words} ({reason})." if reason else f"{words}.",
                    data={"port": port, "state": state.value, "reason": reason},
                )
            )

    def _at_rest_locked(
        self, view: FeedbackView | None, control: _ControlRecord, now_ns: int
    ) -> bool:
        rest_since = self._rest_since_ns
        return (
            is_fresh(view, now_ns)
            and control.motion is None
            and rest_since is not None
            and now_ns - rest_since >= _REST_TIME_NS
        )

    def _inputs_locked(self, control: _ControlRecord) -> StateInputs:
        view = self._view
        packet = view.packet if view is not None else None
        return StateInputs(
            dashboard=self._links["dashboard"],
            feedback_link=self._links["feedback"],
            robot_type_ok=packet is None or packet.robot_type == self._spec.robot_type,
            robot_mode=packet.robot_mode if packet is not None else 0,
            error_status=packet.error_status if packet is not None else 0,
            run_queued_cmd=packet.run_queued_cmd if packet is not None else 0,
            session_enabled=control.session_enabled,
            stop_latched=control.stop.latched,
            stop_cause=control.stop.cause,
            external_latched=control.external_latched,
            external_reason=control.external_reason,
            drag_ours=control.drag_ours,
            stream_active=control.motion is not None,
            queue_move_active=False,
            in_settle_time=False,
        )

    def _session_reset_locked(self, control: _ControlRecord) -> _ControlRecord:
        """core.md 7.5: the latch and ``external_latched`` survive."""
        return replace(
            control,
            session_enabled=False,
            drag_ours=False,
            session_epoch=control.session_epoch + 1,
            operation=None,
            motion=None,
        )

    def _publish_locked(self, now_ns: int) -> None:
        """Derive, apply the automatic transitions, build and swap the snapshot (core.md 4.6)."""
        previous = self._snapshot
        control = self._control
        state, reason = derive_state(self._inputs_locked(control))

        # Automatic transitions (core.md 7.5).
        reset = False
        for port in ("dashboard", "feedback"):
            up = self._links[port].state is LinkState.UP
            if self._prev_up[port] and not up:
                reset = True
            self._prev_up[port] = up
        if previous is not None and state is RobotState.ERROR and previous.state is not state:
            reset = True
        if reset:
            control = self._session_reset_locked(control)
        view = self._view
        at_rest = self._at_rest_locked(view, control, now_ns)
        if control.stop.latched and control.stop.phase is StopPhase.PLANNED_STOP and at_rest:
            control = replace(control, stop=replace(control.stop, phase=StopPhase.AT_REST))
        if control is not self._control:
            self._control = control
            state, reason = derive_state(self._inputs_locked(control))

        control_view = self._control_view
        if (
            control_view is None
            or control_view.at_rest is not at_rest
            or control_view.session_enabled is not control.session_enabled
            or control_view.session_epoch != control.session_epoch
            or control_view.stop is not control.stop
            or control_view.external_latched is not control.external_latched
            or control_view.external_reason != control.external_reason
            or control_view.speed_fraction != control.speed_fraction
            or control_view.operation is not control.operation
            or control_view.motion is not control.motion
            or control_view.drag_ours is not control.drag_ours
        ):
            control_view = ControlView(
                session_enabled=control.session_enabled,
                session_epoch=control.session_epoch,
                stop=control.stop,
                external_latched=control.external_latched,
                external_reason=control.external_reason,
                speed_fraction=control.speed_fraction,
                operation=control.operation,
                motion=control.motion,
                drag_ours=control.drag_ours,
                at_rest=at_rest,
            )
            self._control_view = control_view

        alarm_view = self._alarm_view
        mismatch = (
            self._error_ids is not None
            and view is not None
            and (not self._error_ids.is_empty) != (view.packet.error_status == 1)
        )
        if (
            alarm_view.error_ids is not self._error_ids
            or alarm_view.t_ns != self._alarms_t_ns
            or alarm_view.flag_mismatch is not mismatch
        ):
            alarm_view = AlarmView(
                error_ids=self._error_ids,
                described=self._described,
                t_ns=self._alarms_t_ns,
                flag_mismatch=mismatch,
            )
            self._alarm_view = alarm_view

        snapshot = RobotSnapshot(
            robot_id=self.robot_id,
            seq=1 if previous is None else previous.seq + 1,
            t_ns=now_ns,
            state=state,
            reason=reason,
            message=self._message_locked(state, reason),
            dashboard=self._links["dashboard"],
            feedback_link=self._links["feedback"],
            motion_link=self._links["motion"],
            feedback=view,
            alarms=alarm_view,
            control=control_view,
            end_effector=self._end_effector_view,
            recording=self._recording_info,
            health=self._health_locked(view, now_ns),
        )
        self._snapshot = snapshot
        self._last_publish_ns = now_ns
        if previous is not None and previous.state is not state:
            row = MappingProxyType(
                {"t_ns": now_ns, "from": previous.state.value, "to": state.value, "reason": reason}
            )
            with self._rings_lock:
                self._history_ring.append(row)
            text = f"State {previous.state.value} -> {state.value}"
            self._outbox.append(
                _PendingEvent(
                    kind="state",
                    level="warning"
                    if state in _WARNING_STATES and reason != "shutdown"
                    else "info",
                    message=f"{text} ({reason})." if reason else f"{text}.",
                    data={
                        "previous": previous.state.value,
                        "current": state.value,
                        "reason": reason,
                    },
                )
            )

    def _message_locked(self, state: RobotState, reason: str | None) -> str:
        dashboard = self._links["dashboard"]
        feedback = self._links["feedback"]
        link_text = ""
        detail = ""
        if state in (RobotState.DISCONNECTED, RobotState.NOT_IN_TCP_MODE):
            link = dashboard if dashboard.state is not LinkState.UP else feedback
            link_text = link_message(
                link.reason or "starting", host=self._host, port=self._ports[link.port]
            )
        else:
            view = self._view
            packet = view.packet if view is not None else None
            if state is RobotState.ERROR:
                detail = str(len(self._described))
            elif state is RobotState.WRONG_ROBOT and packet is not None:
                value = packet.robot_type
                detail = (
                    f"{value} ({robot_type_name(value)}), but the configuration says "
                    f"{self._spec.model}"
                )
            elif state is RobotState.EXTERNAL_CONTROL:
                detail = robot_mode_name(packet.robot_mode) if packet is not None else "unknown"
                if self._control.external_latched:
                    detail = (reason or "unknown").replace("_", " ")
        return state_message(state, reason, link_text=link_text, detail=detail)

    def _health_locked(self, view: FeedbackView | None, now_ns: int) -> HealthCounters:
        counters = self._tracker_counters
        rate = counters.packet_rate_hz
        if view is None or now_ns - view.t_rx_ns > _RATE_WINDOW_NS:
            rate = 0.0
        active = self._recording_info
        return HealthCounters(
            packets_total=self._packets_total,
            packet_rate_hz=rate,
            resync_events=self._resync_events,
            bytes_discarded=self._bytes_discarded,
            backlog_events=self._backlog_events,
            packets_superseded=self._packets_superseded,
            timestamp_regressions=counters.timestamp_regressions,
            clock_steps=counters.clock_steps,
            lag_ms_max_10s=counters.lag_ms_max_10s,
            feedback_connections=self._feedback_connections,
            dashboard_connections=self._dashboard_connections,
            exchanges_total=self._exchanges_total,
            exchange_failures=self._exchange_failures,
            recorder_dropped_rows=self._recorder_dropped_done
            + (active.dropped_rows if active is not None else 0),
            plot_samples_dropped=0,
        )

    def _guard_facts_locked(self, now_ns: int) -> GuardFacts:
        view = self._view
        control = self._control
        return GuardFacts(
            dashboard_up=self._links["dashboard"].state is LinkState.UP,
            feedback_fresh=is_fresh(view, now_ns),
            at_rest=self._at_rest_locked(view, control, now_ns),
            enable_status=view.packet.enable_status if view is not None else 0,
            stop_latched=control.stop.latched,
            stop_at_rest=control.stop.phase is StopPhase.AT_REST,
            external_latched=control.external_latched,
            operation_pending=control.operation is not None,
            limits_configured=self._robot.joint_limits_deg is not None,
            gate_ready=False,
            command_late=False,
            confirmation_ok=False,
            plan_ok=False,
            has_end_effector=self._end_effector is not None,
            end_effector_ok=False,
            gripper_homed=False,
        )

    def _publish(self) -> None:
        with self._state_lock:
            self._publish_locked(_now_ns())
        self._flush_events()

    def _flush_events(self) -> None:
        """Hand queued events to the bus in order; never waits for another thread."""
        outbox = self._outbox
        while outbox:
            if not self._emit_lock.acquire(blocking=False):
                return  # the holder drains what we queued
            try:
                while True:
                    try:
                        item = outbox.popleft()
                    except IndexError:
                        break
                    self._events.publish(
                        kind=item.kind,
                        message=item.message,
                        robot_id=self.robot_id,
                        level=item.level,
                        data=item.data,
                    )
            finally:
                self._emit_lock.release()

    def _timing_json(self) -> dict[str, Any]:
        histogram = list(self._lag_histogram)
        count = sum(histogram)
        p99: float | None = None
        if count:
            rank = max(1, -(-99 * count // 100))
            running = 0
            for index, value in enumerate(histogram):
                running += value
                if running >= rank:
                    p99 = (index + 1) * _LAG_BIN_MS if index < _LAG_BINS else self._lag_max_ms
                    break
        return {
            "packets": self._packets_total,
            "publish_gap_max_ms": self._publish_gap_max_ns / _NS_PER_MS,
            "feedback_lag_max_ms": self._lag_max_ms,
            "feedback_lag_p99_ms": p99,
            "backlog_events": self._backlog_events,
            "lag_histogram_bin_ms": _LAG_BIN_MS,
            "lag_histogram": histogram,
        }

    # ------------------------------------------------------------------ thread helpers

    def _wait_go(self, go: threading.Event) -> bool:
        """Wait until the supervisor schedules an attempt; False when stopping."""
        while not self._stopping.is_set():
            if go.wait(_WAIT_SLICE_S):
                go.clear()
                return not self._stopping.is_set()
        return False

    def _link_attempt(self, port: Port) -> None:
        now_ns = _now_ns()
        with self._state_lock:
            old = self._links[port]
            self._set_link_locked(
                port, LinkState.CONNECTING, old.reason, now_ns, attempts=old.attempts, next_ns=None
            )
            self._publish_locked(now_ns)
        self._flush_events()

    def _link_failed(self, port: Port, reason: str) -> None:
        now_ns = _now_ns()
        with self._state_lock:
            attempts = self._links[port].attempts + 1
            next_ns = now_ns + round(_retry_delay_s(attempts, reason) * _NS_PER_S)
            self._set_link_locked(
                port, LinkState.DOWN, reason, now_ns, attempts=attempts, next_ns=next_ns
            )
            if port == "dashboard":
                self._next_poll_ns = None
            self._publish_locked(now_ns)
        self._flush_events()

    # ------------------------------------------------------------------ feedback reader

    def _reader_main(self) -> None:
        tracker = FeedbackTracker()
        while self._wait_go(self._feedback_go):
            stream = PacketStream(
                self._host, self._ports["feedback"], connect_timeout_s=CONNECT_TIMEOUT_S
            )
            self._link_attempt("feedback")
            try:
                stream.connect()
            except ConnectFailed as exc:
                self._link_failed("feedback", exc.reason)
                continue
            self._feedback_connections += 1
            tracker.new_connection()
            resync_before = self._resync_events
            discarded_before = self._bytes_discarded
            reason: str | None
            try:
                reason = self._read_connection(stream, tracker, resync_before, discarded_before)
            except ConnectionClosed:
                reason = "closed_by_robot"
            except FeedbackFormatError:
                reason = "stream_invalid"
            except Exception:  # noqa: BLE001 - logged; the link is retried, the thread lives
                _log.exception(
                    "the feedback reader of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
                reason = "protocol_error"
            finally:
                stream.close()
            if reason is None or self._stopping.is_set():
                break
            self._link_failed("feedback", reason)

    def _read_connection(
        self,
        stream: PacketStream,
        tracker: FeedbackTracker,
        resync_before: int,
        discarded_before: int,
    ) -> str | None:
        """Read cycles (core.md 4.3) until the connection fails (its reason) or stop (None)."""
        connected_ns = _now_ns()
        byte_deadline_ns = connected_ns + _FIRST_BYTE_NS
        last_valid_ns: int | None = None
        resynchroniser = stream.resynchroniser
        while not self._stopping.is_set():
            remaining_ns = byte_deadline_ns - _now_ns()
            if remaining_ns <= 0:
                return "stream_stalled"
            received = stream.receive(min(remaining_ns / _NS_PER_S, _RECEIVE_SLICE_S))
            if received is None:
                continue
            chunk, packets = received
            more_chunks, more_packets = stream.drain(max_s=_DRAIN_MAX_S)
            t_rx_ns = more_chunks[-1].t_ns if more_chunks else chunk.t_ns
            byte_deadline_ns = t_rx_ns + _BYTE_GAP_NS
            packets.extend(more_packets)
            self._resync_events = resync_before + resynchroniser.resync_events
            self._bytes_discarded = (
                discarded_before
                + resynchroniser.bytes_discarded_before_first_packet
                + resynchroniser.bytes_discarded_later
            )
            if not packets:
                since_ns = last_valid_ns if last_valid_ns is not None else connected_ns
                if _now_ns() - since_ns > _INVALID_NS:
                    return "stream_invalid"
                continue
            last_valid_ns = t_rx_ns
            self._accept_cycle(packets, t_rx_ns, tracker)
        return None

    def _accept_cycle(self, packets: list[bytes], t_rx_ns: int, tracker: FeedbackTracker) -> None:
        """Steps 5 and 6 of the read cycle: hand every packet on, publish the newest."""
        recorder = self._recorder
        histogram = self._lag_histogram
        fetch_alarms = False
        views: list[FeedbackView] = []
        samples: list[PlotSample] = []
        raws: list[RawPacketRecord] = []
        for raw in packets:
            packet = decode(raw)
            view = tracker.accept(packet, t_rx_ns)
            recorder.offer(view)
            views.append(view)
            samples.append(
                PlotSample(
                    packet_seq=view.packet_seq,
                    t_rx_ns=t_rx_ns,
                    q_actual_deg=packet.q_actual_deg,
                    qd_actual_deg_s=packet.qd_actual_deg_s,
                    i_actual=packet.i_actual,
                    motor_temperatures=packet.motor_temperatures,
                )
            )
            raws.append(RawPacketRecord(view.packet_seq, t_rx_ns, view.lag_ms, raw))
            flag = (packet.error_status, packet.robot_mode == 9)
            if flag != self._alarm_flag:
                fetch_alarms = fetch_alarms or self._alarm_flag is not None
                self._alarm_flag = flag
            lag_ms = view.lag_ms
            histogram[min(max(int(lag_ms / _LAG_BIN_MS), 0), _LAG_BINS)] += 1
            if lag_ms > self._lag_max_ms:
                self._lag_max_ms = lag_ms
        with self._rings_lock:
            self._plot_ring.extend(samples)
            self._raw_ring.extend(raws)
        count = len(views)
        self._packets_total += count
        if count >= 3:
            self._backlog_events += 1
        self._packets_superseded += count - 1
        if self._last_cycle_rx_ns is not None:
            gap_ns = t_rx_ns - self._last_cycle_rx_ns
            if gap_ns > self._publish_gap_max_ns:
                self._publish_gap_max_ns = gap_ns
        self._last_cycle_rx_ns = t_rx_ns
        counters = tracker.counters
        rest_since_ns = tracker.rest_since_ns
        now_ns = _now_ns()
        with self._state_lock:
            self._view = views[-1]
            self._rest_since_ns = rest_since_ns
            self._tracker_counters = counters
            link = self._links["feedback"]
            if link.state is not LinkState.UP:
                self._set_link_locked(
                    "feedback", LinkState.UP, None, now_ns, attempts=0, next_ns=None
                )
            if fetch_alarms and self._links["dashboard"].state is LinkState.UP:
                self._jobs.put(Job(JobClass.QUERY, get_error_id_command(), "server"))
            self._publish_locked(now_ns)
        self._flush_events()

    # ------------------------------------------------------------------ dashboard worker

    def _worker_main(self) -> None:
        while self._wait_go(self._dashboard_go):
            channel = TextChannel(
                self._host,
                self._ports["dashboard"],
                connect_timeout_s=CONNECT_TIMEOUT_S,
                observer=self._capture_exchange,
            )
            self._link_attempt("dashboard")
            try:
                channel.connect()
            except ConnectFailed as exc:
                self._link_failed("dashboard", exc.reason)
                continue
            self._dashboard_connections += 1
            reason: str | None
            try:
                reason = self._serve_dashboard(
                    ReadOnlyDashboard(channel, reply_timeout_s=REPLY_TIMEOUT_S)
                )
            except Exception:  # noqa: BLE001 - logged; the link is retried, the thread lives
                _log.exception(
                    "the dashboard worker of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
                reason = "protocol_error"
            finally:
                channel.close()
                self._jobs.clear(keep_stop=True)
            if reason is None or self._stopping.is_set():
                break
            self._link_failed("dashboard", reason)

    def _serve_dashboard(self, client: ReadOnlyDashboard) -> str | None:
        """Bring the link up with ``RobotMode()``, then serve jobs. Returns the failure reason."""
        with self._state_lock:
            # AlarmView.error_ids is None until the first GetErrorID() of this connection.
            self._error_ids = None
            self._described = ()
            self._alarms_t_ns = None
        try:
            self._exchange(client.robot_mode, "server")
        except NotInTcpMode as exc:
            return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
        except CommandRejected:
            return "protocol_error"  # the link is up only after ErrorID 0 (core.md 4.2)
        except (TransportError, ProtocolError) as exc:
            return _transport_reason(exc)
        if self._stopping.is_set():
            return None
        now_ns = _now_ns()
        with self._state_lock:
            self._set_link_locked("dashboard", LinkState.UP, None, now_ns, attempts=0, next_ns=None)
            self._jobs.put(Job(JobClass.QUERY, get_error_id_command(), "server"))
            self._next_poll_ns = now_ns + self._poll_period_ns
            self._publish_locked(now_ns)
        self._flush_events()
        while not self._stopping.is_set():
            job = self._jobs.get(_WAIT_SLICE_S)
            if job is None:
                continue
            try:
                self._run_job(client, job)
            except NotInTcpMode as exc:
                return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
            except CommandRejected:
                continue  # fails only this job; the link stays up
            except (TransportError, ProtocolError) as exc:
                return _transport_reason(exc)
        return None

    def _run_job(self, client: ReadOnlyDashboard, job: Job) -> None:
        if job.command == get_error_id_command():
            error_ids = self._exchange(client.get_error_ids, job.origin)
            self._apply_alarms(error_ids)
        else:
            self._exchange(lambda: client.send(job.command), job.origin)

    def _capture_exchange(self, exchange: Exchange) -> None:
        """``TextChannel`` observer; runs on the worker thread inside ``request``."""
        self._captured_exchange = exchange

    def _exchange[T](self, call: Callable[[], T], origin: ExchangeOrigin) -> T:
        """Run one dashboard request and record its exchange (core.md 4.4)."""
        self._captured_exchange = None
        try:
            return call()
        finally:
            exchange = self._captured_exchange
            self._captured_exchange = None
            if exchange is not None:
                self._record_exchange(exchange, origin)

    def _record_exchange(self, exchange: Exchange, origin: ExchangeOrigin) -> None:
        error_id: int | None = None
        echo: str | None = None
        if exchange.outcome == "reply":
            try:
                reply = parse_reply(exchange.reply)
            except MalformedReply:
                pass
            else:
                error_id = reply.error_id
                echo = classify_echo(exchange.command, reply.echo).value
        self._exchange_seq += 1
        record = ExchangeRecord(
            seq=self._exchange_seq,
            robot_id=self.robot_id,
            port="dashboard",
            connection=self._dashboard_connections,
            origin=origin,
            exchange=exchange,
            error_id=error_id,
            echo=echo,
        )
        failed = record.failed
        self._exchanges_total += 1
        if failed:
            self._exchange_failures += 1
        with self._rings_lock:
            self._exchange_ring.append(record)
        duration_ms = (exchange.t_done_ns - exchange.t_send_ns) / _NS_PER_MS
        _exchange_log.debug(
            "%s -> %s",
            exchange.command,
            exchange.outcome,
            extra={
                "robot_id": self.robot_id,
                "data": {
                    "port": "dashboard",
                    "connection": record.connection,
                    "seq": record.seq,
                    "origin": origin,
                    "command": exchange.command,
                    "outcome": exchange.outcome,
                    "reply": exchange.reply,
                    "stale": exchange.stale,
                    "error_id": error_id,
                    "echo": echo,
                    "duration_ms": duration_ms,
                },
            },
        )
        previous_reply = self._last_replies.get(exchange.command)
        self._last_replies[exchange.command] = exchange.reply
        if origin == "poll" and not failed and previous_reply == exchange.reply:
            return
        self._outbox.append(
            _PendingEvent(
                kind="exchange",
                level="warning" if failed else "info",
                message=f"{exchange.command} -> {exchange.outcome}: {exchange.reply}",
                data={
                    "port": "dashboard",
                    "origin": origin,
                    "command": exchange.command,
                    "outcome": exchange.outcome,
                    "reply": exchange.reply,
                    "error_id": error_id,
                    "duration_ms": duration_ms,
                },
            )
        )
        self._flush_events()

    def _apply_alarms(self, error_ids: ErrorIds) -> None:
        described = self._alarm_table.describe(error_ids)
        now_ns = _now_ns()
        with self._state_lock:
            before = self._described
            self._error_ids = error_ids
            self._described = described
            self._alarms_t_ns = now_ns
            old_keys = [_alarm_key(alarm) for alarm in before]
            new_keys = [_alarm_key(alarm) for alarm in described]
            if old_keys != new_keys:
                raised = [key for key in new_keys if key not in old_keys]
                cleared = [key for key in old_keys if key not in new_keys]
                if described:
                    summary = "; ".join(alarm.summary() for alarm in described)
                    message = f"The robot has {len(described)} alarm(s): {summary}"
                else:
                    message = "The robot's alarms have cleared."
                self._outbox.append(
                    _PendingEvent(
                        kind="alarms",
                        level="warning" if described else "info",
                        message=message,
                        data={
                            "items": [_alarm_json(alarm) for alarm in described],
                            "raised": [{"source": s, "joint": j, "id": i} for s, j, i in raised],
                            "cleared": [{"source": s, "joint": j, "id": i} for s, j, i in cleared],
                        },
                    )
                )
            self._publish_locked(now_ns)
        self._flush_events()

    # ------------------------------------------------------------------ supervisor

    def _supervisor_main(self) -> None:
        go_events: Mapping[Port, threading.Event] = {
            "dashboard": self._dashboard_go,
            "feedback": self._feedback_go,
        }
        while not self._stopping.wait(SUPERVISOR_PERIOD_S):
            now_ns = _now_ns()
            with self._state_lock:
                for port, go in go_events.items():
                    link = self._links[port]
                    due = link.next_attempt_ns
                    if link.state is LinkState.DOWN and due is not None and now_ns >= due:
                        self._set_link_locked(
                            port,
                            LinkState.DOWN,
                            link.reason,
                            now_ns,
                            attempts=link.attempts,
                            next_ns=None,
                        )
                        go.set()
                poll_ns = self._next_poll_ns
                if (
                    poll_ns is not None
                    and now_ns >= poll_ns
                    and self._links["dashboard"].state is LinkState.UP
                ):
                    self._jobs.put(Job(JobClass.POLL, get_error_id_command(), "poll"))
                    self._next_poll_ns = now_ns + self._poll_period_ns
                if now_ns - self._last_publish_ns >= REPUBLISH_AFTER_S * _NS_PER_S:
                    self._publish_locked(now_ns)
            self._flush_events()

    # ------------------------------------------------------------------ recording figures

    def _recording_main(self) -> None:
        while not self._stopping.wait(RECORDING_REFRESH_S):
            self._refresh_recording(publish=False)

    def _refresh_recording(self, publish: bool = True) -> None:
        """Read the active recording's figures (a file stat; never on a control thread)."""
        info = self._recorder.active()
        with self._state_lock:
            seen = self._recording_seen
            current = None if info is None else (info.name, info.dropped_rows)
            if seen is not None and (current is None or current[0] != seen[0]):
                self._recorder_dropped_done += seen[1]
            self._recording_seen = current
            self._recording_info = info
            if publish:
                self._publish_locked(_now_ns())
        self._flush_events()


# ===============================================================================================
# The driver
# ===============================================================================================


class DobotCrV3Driver:
    """The ``dobot_cr_v3`` robot driver (core.md 3.2)."""

    name: str = "dobot_cr_v3"

    def models(self) -> Mapping[str, RobotModelSpec]:
        """The supported models: the CR3."""
        return MappingProxyType({"CR3": ROBOT_MODELS["CR3"]})

    def implemented(self) -> frozenset[Capability]:
        """Monitoring and recording; the other capabilities arrive with Phases 2 to 4."""
        return frozenset({Capability.MONITOR, Capability.RECORD})

    def create(
        self,
        robot: RobotConfig,
        *,
        config: Config,
        granted: frozenset[Capability],
        simulated: bool,
        events: EventBus,
        data_dir: Path,
        end_effector: EndEffectorDriver | None,
    ) -> RobotCore:
        """Build the robot's core. Reads the alarm tables; opens no socket."""
        try:
            spec = self.models()[robot.model]
        except KeyError:
            raise ValueError(f"The {self.name} driver has no model {robot.model!r}.") from None
        try:
            alarm_table = AlarmTable.load()
        except AlarmTableError:
            alarm_table = AlarmTable({}, {})
            events.publish(
                kind="notice",
                level="warning",
                robot_id=robot.id,
                message="The alarm tables could not be read; alarms are shown as numbers only.",
                data={"code": "alarm_tables_missing"},
            )
        implemented = self.implemented()
        description: EndEffectorDescription | None = None
        if robot.end_effector is not None and end_effector is not None:
            description = end_effector.describe(robot.end_effector)
            if not end_effector.implemented():
                implemented = implemented - {Capability.GRIPPER}
        recorder = _CoreRecorder(robot, config.recording, data_dir=data_dir, events=events)
        return RobotCore(
            robot,
            spec=spec,
            implemented=implemented,
            granted=granted,
            simulated=simulated,
            events=events,
            recorder=recorder,
            alarm_table=alarm_table,
            end_effector=description,
            poll_period_s=robot.alarm_refresh_s,
        )


DOBOT_CR_V3_DRIVER: Final[DobotCrV3Driver] = DobotCrV3Driver()
