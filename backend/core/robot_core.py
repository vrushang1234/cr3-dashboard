"""The per-robot core of the ``dobot_cr_v3`` driver (core.md section 4).

Threads of one unit and what each owns (core.md 4.1):

==========================  ===================================================================
``cr3-fb-<id>``             the feedback ``PacketStream`` (port 30004); read cycles, tracker
``cr3-dash-<id>``           the dashboard ``TextChannel`` (port 29999); the job queue's worker
``cr3-sup-<id>``            no socket; schedules link attempts and polls, advances the pending
                            operation and the Stop sequence, detects external control, runs the
                            idle timer, republishes
``cr3-stop-<id>``           with ``reserve_stop_connection`` and ``power``: a second dashboard
                            ``TextChannel`` that carries ``STOP`` jobs only (M4 section 7.1)
``cr3-recinfo-<id>``        no socket; refreshes the active recording's figures (file stat)
==========================  ===================================================================

The recorder's own writer thread (``cr3-rec-<id>``) belongs to ``Recorder``. A socket is
connected, used and closed only by its owning thread. Every other thread reaches the unit through
the state lock (held for microseconds, never across I/O, logging or a blocking call), the job
queues' locks, the exchange lock or the rings lock. Lock order: state lock, then a job-queue lock,
the exchange lock or the rings lock; no thread takes the state lock while holding another of them.
Control threads do no file, JSON or logging-handler work; events are handed to the event bus after
the state lock is released, in publication order.

The pure decision objects of Phase 2, ``Operation``, ``StopSequencer`` and ``ExternalDetector``,
each have one owner; here that owner is the state lock: every call to them is made while holding
it. Robot-changing commands reach a dashboard client only as jobs queued by admission (core.md
7.3, which applies the phase lock) or by those objects, and the client itself carries the phase
lock's allow-list (core.md 3.1). The motion port is never opened in this build.
"""

import logging
import math
import threading
import time
import uuid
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
from backend.core.external import ExternalDetector, ExternalFacts
from backend.core.models import ROBOT_MODELS, RobotModelSpec
from backend.core.operations import Operation, OperationFacts, OperationKind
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
from backend.robot.dashboard import POWER_COMMANDS, ControlDashboard, ReadOnlyDashboard
from backend.robot.errors import (
    AlarmTableError,
    CommandNotAllowed,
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
from backend.robot.feedback import FeedbackPacket, decode
from backend.robot.modes import robot_mode_name, robot_type_name
from backend.robot.transport import Exchange, PacketStream, TextChannel
from backend.robot.wire import (
    ErrorIds,
    classify_echo,
    clear_error_command,
    command_name,
    continue_command,
    disable_robot_command,
    enable_robot_command,
    get_error_id_command,
    parse_reply,
    power_on_command,
    reset_robot_command,
    robot_mode_command,
)
from backend.safety.stop import StopAction, StopInputs, StopSequencer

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
IDLE_RETRY_AFTER_S: Final[float] = 30.0  # BOARD.md ruling 26: after a failed idle disable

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
_IDLE_RETRY_AFTER_NS: Final[int] = round(IDLE_RETRY_AFTER_S * _NS_PER_S)

# --- rings (core.md 4.3, 4.4, 5, 12) -----------------------------------------------------------
PLOT_RING: Final[int] = 1250
RAW_RING: Final[int] = 250
EXCHANGE_RING: Final[int] = 2000
HISTORY_RING: Final[int] = 500
OPERATION_RING: Final[int] = 200  # M4 section 7.1
STATUS_BYTES_RING: Final[int] = 20  # M4 section 7.1

# --- Phase 2 (core.md 2.1, 7.4; motion.md 2) -----------------------------------------------
SPEED_FRACTION_MIN: Final[float] = 0.05
SPEED_FRACTION_MAX: Final[float] = 1.0
SPEED_FRACTION_AT_START: Final[float] = 0.25
PAYLOAD_MASS_TOL_KG: Final[float] = 0.01  # gripper.md 10
PAYLOAD_CENTER_TOL_MM: Final[float] = 0.1
_STATUS_BYTES: Final = slice(1008, 1040)  # PLAN.md section 6, Phase 2

# --- job queue bounds (core.md 4.4) ------------------------------------------------------------
QUERY_BOUND: Final[int] = 64
COMMAND_BOUND: Final[int] = 16

# Lag histogram for the timing statistics: 0.1 ms bins up to 200 ms, then one overflow bin.
_LAG_BIN_MS: Final[float] = 0.1
_LAG_BINS: Final[int] = 2000

_TCP_MODE_REASONS: Final[frozenset[str]] = frozenset({"tcp_mode_closed", "tcp_mode_reply"})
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
DashboardChannel = Literal["main", "stop"]
ReplyResult = Literal["ok", "rejected", "no_reply", "unsent"]

# Command kinds that start an operation, and the operation each starts (core.md 7.4).
_OPERATION_OF: Final[Mapping[CommandKind, OperationKind]] = MappingProxyType(
    {
        CommandKind.POWER_ON: OperationKind.POWER_ON,
        CommandKind.ENABLE: OperationKind.ENABLE,
        CommandKind.DISABLE: OperationKind.DISABLE,
        CommandKind.AUTO_DISABLE: OperationKind.DISABLE,
        CommandKind.CLEAR_ERROR: OperationKind.CLEAR_ERROR,
        CommandKind.CLEAR_STOP: OperationKind.CLEAR_STOP,
    }
)
_OPERATION_WORDS: Final[Mapping[OperationKind, str]] = MappingProxyType(
    {
        OperationKind.POWER_ON: "Power on",
        OperationKind.ENABLE: "Enable",
        OperationKind.DISABLE: "Disable",
        OperationKind.CLEAR_ERROR: "Clear errors",
        OperationKind.CLEAR_STOP: "Clear Stop",
        OperationKind.DRAG_START: "Drag start",
        OperationKind.DRAG_STOP: "Drag stop",
    }
)
_FAILURE_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "timeout": "it was not confirmed in time",
        "rejected": "the robot rejected a command",
        "link_lost": "the connection to the robot was lost or the session was reset",
        "alarm": "the robot has an alarm",
        "busy": "the dashboard's command queue is full",
        "stopped": "Stop was pressed",
    }
)
# Latched external-control reasons that differ from the derived ones (BOARD.md rulings on M4).
_LATCHED_REASON: Final[Mapping[str, str]] = MappingProxyType(
    {
        "drag_started_elsewhere": "drag_started_during_session",
        "moved_elsewhere": "moved_during_session",
    }
)
_IDLE_STATES: Final[frozenset[RobotState]] = frozenset(
    {RobotState.ENABLED_IDLE, RobotState.ENABLED_UNCLAIMED, RobotState.STOP_LATCHED}
)
_STOP_ESTOP_TEXT: Final[str] = (
    "The arm has not stopped. Press the emergency stop button now. The dashboard's Stop did not "
    "stop it."
)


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
    """One request for the dashboard worker.

    A job queued for an operation carries its ``operation_id``; it is dropped unsent once that
    operation has ended, and its reply is reported to that operation only.
    """

    job_class: JobClass
    command: str  # the request exactly as it will be sent
    origin: ExchangeOrigin
    operation_id: str | None = None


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

    def put_front(self, job: Job) -> None:
        """Queue ``job`` first in its class (a Stop job re-queued after it failed elsewhere)."""
        with self._condition:
            self._classes[job.job_class].appendleft(job)
            self._condition.notify()

    def drop_operation(self, operation_id: str) -> tuple[Job, ...]:
        """Remove and return the pending jobs queued for ``operation_id``."""
        with self._condition:
            removed: list[Job] = []
            for pending in self._classes:
                kept = [job for job in pending if job.operation_id != operation_id]
                removed.extend(job for job in pending if job.operation_id == operation_id)
                pending.clear()
                pending.extend(kept)
            return tuple(removed)

    def drop_class(self, job_class: JobClass) -> tuple[Job, ...]:
        """Remove and return the pending jobs of one class."""
        with self._condition:
            pending = self._classes[job_class]
            removed = tuple(pending)
            pending.clear()
            return removed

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
    channel: DashboardChannel = "main"  # "stop": the reserved Stop connection (M4)

    @property
    def failed(self) -> bool:
        """True unless a reply arrived and its ErrorID is 0."""
        return self.exchange.outcome != "reply" or self.error_id != 0

    def to_json(self) -> dict[str, Any]:
        """The keys of the preflight's ``transcript.jsonl`` plus ``origin`` and ``port``."""
        exchange = self.exchange
        prefix = self.port if self.channel == "main" else f"{self.port}-stop"
        return {
            "seq": self.seq,
            "connection": f"{prefix}-{self.connection}",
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
    speed_fraction: float = SPEED_FRACTION_AT_START
    operation: OperationView | None = None
    motion: MotionView | None = None
    drag_ours: bool = False


@dataclass(frozen=True, slots=True)
class _PendingEvent:
    kind: str
    level: EventLevel
    message: str
    data: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class _PendingOperation:
    """The pending operation and who asked for it."""

    operation: Operation
    origin: Literal["operator", "idle_timer", "shutdown"]
    exchange_origin: ExchangeOrigin
    client_id: str | None


@dataclass(frozen=True, slots=True)
class _Admission:
    """What admission did with an allowed command."""

    accepted: bool
    code: str | None = None
    operation_id: str | None = None
    data: Mapping[str, Any] | None = None


def _ascii(text: str) -> str:
    """``text`` with every character outside printable ASCII replaced by ``?``."""
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def _operation_origin(origin: str) -> Literal["operator", "idle_timer", "shutdown"]:
    """The ``operation`` event's origin (api.md 7) for a command origin."""
    if origin == "idle_timer":
        return "idle_timer"
    if origin == "shutdown":
        return "shutdown"
    return "operator"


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
        idle_disable_s: float = 600.0,
        attendance: Callable[[], int] | None = None,
    ) -> None:
        """Build the unit; nothing is started and no socket is opened.

        ``attendance`` returns the ``perf_counter_ns`` of the last attendance touch (the
        registry's clock, session.md 9); without it the unit counts from its construction.
        """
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
        # The phase lock at the socket (core.md 3.1): without ``power`` in the grant the dashboard
        # client is built with the read-only allow-list and nothing else is ever queued.
        self._power = Capability.POWER in granted and Capability.POWER in implemented
        self._reserve_stop = self._power and robot.reserve_stop_connection
        payload = robot.payload
        enable_text = enable_robot_command(
            payload.mass_kg, payload.center_mm[0], payload.center_mm[1], payload.center_mm[2]
        )
        # The operations name their commands; each name maps to the exact request text.
        self._operation_commands: Mapping[str, str] = MappingProxyType(
            {
                command_name(text): text
                for text in (
                    power_on_command(),
                    enable_text,
                    disable_robot_command(),
                    clear_error_command(),
                    continue_command(),
                    get_error_id_command(),
                )
            }
        )
        self._disable_name = command_name(disable_robot_command())
        self._error_id_name = command_name(get_error_id_command())
        created_ns = _now_ns()
        self._attendance: Callable[[], int] = (
            attendance if attendance is not None else (lambda: created_ns)
        )
        self._idle_disable_ns = round(idle_disable_s * _NS_PER_S)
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
        self._stop_jobs = JobQueue()  # served by the reserved Stop connection only
        self._stop_channel_up = False  # written under the state lock
        self._next_stop_poll_ns: int | None = None  # state lock; set while the channel is up
        self._outbox: deque[_PendingEvent] = deque()
        self._exchange_lock = threading.Lock()
        self._local = threading.local()  # the exchange captured by each worker thread

        # Phase 2 decision objects; every call to them is made under the state lock.
        self._stop_sequencer = StopSequencer()
        self._external = ExternalDetector()
        self._pending: _PendingOperation | None = None
        self._live_operation_id: str | None = None  # read by the workers without the lock
        self._recorded_speed_scaling: float | None = None
        self._replies: deque[tuple[str, str, ReplyResult]] = deque()  # (operation id, name, result)
        self._idle_fired_for_ns: int | None = None  # the attendance time the idle timer acted on
        self._idle_notice_for_ns: int | None = None  # the attendance time its notice was given for
        # (attendance time, perf_counter_ns) before which a failed idle disable is not retried
        self._idle_retry_after: tuple[int, int] | None = None
        self._disable_closed_link = False  # the main link ended on a disable's missing reply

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
        self._stop_connections = 0
        self._last_enable_status: int | None = None
        self._exchanges_total = 0
        self._exchange_failures = 0
        self._exchange_seq = 0
        self._last_replies: dict[str, str] = {}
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
        self._operation_ring: deque[Mapping[str, Any]] = deque(maxlen=OPERATION_RING)
        self._status_ring: deque[Mapping[str, Any]] = deque(maxlen=STATUS_BYTES_RING)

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
            self._stop_jobs.clear(keep_stop=False)
            now_ns = _now_ns()
            with self._state_lock:
                for port in ("dashboard", "feedback"):
                    self._set_link_locked(
                        port, LinkState.CONNECTING, "starting", now_ns, attempts=0, next_ns=None
                    )
                # The speed slider starts at 25 % after every start (M4 T4.6 criterion 12).
                self._control = replace(self._control, speed_fraction=SPEED_FRACTION_AT_START)
                self._publish_locked(now_ns)
            self._flush_events()
            self._dashboard_go.set()
            self._feedback_go.set()
            rid = self.robot_id
            threads = [
                threading.Thread(target=self._reader_main, name=f"cr3-fb-{rid}", daemon=True),
                threading.Thread(target=self._worker_main, name=f"cr3-dash-{rid}", daemon=True),
                threading.Thread(target=self._supervisor_main, name=f"cr3-sup-{rid}", daemon=True),
                threading.Thread(
                    target=self._recording_main, name=f"cr3-recinfo-{rid}", daemon=True
                ),
            ]
            if self._reserve_stop:
                threads.append(
                    threading.Thread(
                        target=self._stop_worker_main, name=f"cr3-stop-{rid}", daemon=True
                    )
                )
            self._threads = tuple(threads)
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
            self._stop_jobs.wake()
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
            state = self.snapshot().state
            verdict = check_command(
                kind,
                state,
                self._guard_facts_locked(now_ns, command.params),
                implemented=self._implemented,
                granted=self._granted,
            )
            if not verdict.allowed:
                return CommandResult(False, verdict.code, state, None)
            control_before = self._control
            admission = self._admit_locked(command, now_ns)
            if self._control is not control_before or self._outbox:
                self._publish_locked(now_ns)
            state = self.snapshot().state
        self._flush_events()
        data = None if admission.data is None else MappingProxyType(dict(admission.data))
        return CommandResult(
            admission.accepted, admission.code, state, admission.operation_id, data
        )

    def _admit_locked(self, command: Command, now_ns: int) -> _Admission:
        """Carry out an allowed command (core.md 7.4). Under the state lock; never blocks."""
        kind = command.kind
        params = command.params
        if kind is CommandKind.REFRESH_ALARMS:
            outcome = self._jobs.put(Job(JobClass.QUERY, get_error_id_command(), "operator"))
            if outcome == "busy":
                return _Admission(False, "busy")
            return _Admission(True)
        if kind is CommandKind.STOP:
            return self._stop_locked(command, now_ns)
        if kind in (CommandKind.MOTION_HEARTBEAT, CommandKind.MOTION_STOP, CommandKind.HALT):
            # They act only on the active motion (and halt makes its planned stop); in this
            # build no motion ever exists, so they have nothing to do.
            return _Admission(True)
        if kind is CommandKind.SET_SPEED:
            fraction = params.get("fraction")
            if (
                isinstance(fraction, bool)
                or not isinstance(fraction, int | float)
                or not math.isfinite(fraction)
                or not SPEED_FRACTION_MIN <= fraction <= SPEED_FRACTION_MAX
            ):
                return _Admission(False, "invalid_request")
            value = float(fraction)
            self._control = replace(self._control, speed_fraction=value)
            return _Admission(True, data={"fraction": value})
        if kind is CommandKind.ACKNOWLEDGE_EXTERNAL:
            reason = self._control.external_reason
            self._control = replace(self._control, external_latched=False, external_reason=None)
            self._external.reset()
            self._event(
                "external",
                "info",
                "External control acknowledged; enable again to use the arm.",
                {"what": "acknowledged", "reason": reason},
            )
            return _Admission(True)
        operation_kind = _OPERATION_OF.get(kind)
        if operation_kind is None:
            # check_command refuses every command whose capability this build lacks;
            # anything else reaching here has no effect built yet.
            return _Admission(False, "not_implemented")
        if kind is CommandKind.CLEAR_STOP:
            # Guard G2 has passed: the sequence is at rest. Clear the latch, then the operation.
            cause = self._stop_sequencer.status.cause
            self._stop_sequencer.clear()
            self._control = replace(self._control, stop=_NO_STOP)
            self._event(
                "stop",
                "info",
                "Stop cleared.",
                {"what": "cleared", "phase": None, "cause": cause, "client_id": command.client_id},
            )
        elif operation_kind is OperationKind.DISABLE:
            # disable and auto_disable reset the session before the disable is queued.
            self._control = self._session_reset_locked(self._control, now_ns, "link_lost")
        return self._start_operation_locked(operation_kind, command, now_ns)

    def _stop_locked(self, command: Command, now_ns: int) -> _Admission:
        """``stop``: latch now, before ``submit`` returns (core.md 7.4, motion.md 12)."""
        control = self._control
        first = not self._stop_sequencer.status.latched
        actions = self._stop_sequencer.latch(
            "operator",
            StopInputs(
                now_ns=now_ns,
                stream_active=control.motion is not None,
                motionless=self._motionless_locked(now_ns),
                drag_ours=control.drag_ours,
            ),
        )
        if first:
            self._sync_stop_view_locked()
            reason = command.params.get("reason")
            words = "Stop latched"
            if isinstance(reason, str) and reason:
                words += f" ({_ascii(reason[:200])})"
            self._event(
                "stop",
                "warning",
                f"{words}.",
                {
                    "what": "latched",
                    "phase": self._control.stop.phase.value if self._control.stop.phase else None,
                    "cause": self._control.stop.cause,
                    "client_id": command.client_id,
                },
            )
        self._carry_out_stop_locked(actions, now_ns)
        # Stop ends a pending operation at once: none of its queued commands, and no Continue()
        # it would have sent, reaches the robot (BOARD.md, rulings after the Phase 1 and 2 review,
        # ruling 1). Only an operation started after this Stop may send while latched. A pending
        # disable (operator, idle timer or exit) is the exception: disabling is the safe direction
        # and the Stop sequence's own last rung, so it continues and ends by its own rules
        # (orchestrator's amendment to ruling 1).
        pending = self._pending
        if pending is not None and pending.operation.kind is not OperationKind.DISABLE:
            self._finish_operation_locked(pending, "failed", "stopped", now_ns)
            self._control = replace(self._control, operation=None)
            self._jobs.drop_operation(pending.operation.operation_id)
        # api.md 5.4: false without ``power`` or when the robot is not connected. Connected is
        # both links up (core.md 7.2, D1); the dashboard link alone can still read up for a
        # while after the robot has gone, because a closed idle connection is noticed only on
        # the next exchange (M4 section 7.1: ``power`` and the dashboard link up).
        sent = (
            self._power
            and self._links["dashboard"].state is LinkState.UP
            and self._links["feedback"].state is LinkState.UP
        )
        return _Admission(True, data={"sent_to_robot": sent})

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
            status_bytes = tuple(dict(row) for row in self._status_ring)
            operations = tuple(dict(row) for row in self._operation_ring)
        return RobotDiagnostics(
            exchanges=exchanges,
            state_history=history,
            feedback_ring=raw,
            timing=self._timing_json(),
            status_bytes=status_bytes,
            operations=operations,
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

    def _fresh_locked(self, view: FeedbackView | None, now_ns: int) -> bool:
        """``is_fresh`` while the feedback stream is up; false once it is lost (core.md 5).

        The last view is kept after the stream is lost so the operator still sees it, but no
        decision may be taken on it: for up to 100 ms after a loss F1 alone would still pass.
        """
        return self._links["feedback"].state is LinkState.UP and is_fresh(view, now_ns)

    def _at_rest_locked(
        self, view: FeedbackView | None, control: _ControlRecord, now_ns: int
    ) -> bool:
        rest_since = self._rest_since_ns
        return (
            self._fresh_locked(view, now_ns)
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

    def _session_reset_locked(
        self, control: _ControlRecord, now_ns: int, code: Literal["link_lost", "alarm"]
    ) -> _ControlRecord:
        """core.md 7.5 "session reset"; returns the new record (the caller stores it).

        The pending operation fails with ``code`` unless it is ``disable``; the latch and
        ``external_latched`` survive; the external-control detector starts again.
        """
        operation = control.operation
        pending = self._pending
        if pending is not None and pending.operation.kind is not OperationKind.DISABLE:
            self._finish_operation_locked(pending, "failed", code, now_ns)
            operation = None
        self._external.reset()
        self._recorded_speed_scaling = None
        return replace(
            control,
            session_enabled=False,
            drag_ours=False,
            session_epoch=control.session_epoch + 1,
            operation=operation,
            motion=None,
        )

    def _publish_locked(self, now_ns: int) -> None:
        """Derive, apply the automatic transitions, build and swap the snapshot (core.md 4.6)."""
        previous = self._snapshot
        control = self._control
        state, reason = derive_state(self._inputs_locked(control))

        # Automatic transitions (core.md 7.5).
        lost: list[Port] = []
        for port in ("dashboard", "feedback"):
            up = self._links[port].state is LinkState.UP
            if self._prev_up[port] and not up:
                lost.append(port)
            self._prev_up[port] = up
        alarm = previous is not None and state is RobotState.ERROR and previous.state is not state
        disable_closed = self._disable_closed_link
        if "dashboard" in lost:
            self._disable_closed_link = False
        if lost == ["dashboard"] and disable_closed and not control.session_enabled:
            # The disable reset the session when it was accepted, and the controller may close
            # the connection on it or not answer it (protocol.md 4.2): this loss is that
            # request's own outcome, not a new event. Counting it as a second reset would only
            # raise the epoch again (M4 T4.6 criterion 2: the epoch rises by one).
            pass
        elif lost:
            control = self._session_reset_locked(control, now_ns, "link_lost")
        elif alarm:
            control = self._session_reset_locked(control, now_ns, "alarm")
        view = self._view
        at_rest = self._at_rest_locked(view, control, now_ns)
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

    def _guard_facts_locked(self, now_ns: int, params: Mapping[str, Any]) -> GuardFacts:
        """The guard facts; the session layer's facts travel in ``params`` (M4 section 7.1)."""
        view = self._view
        control = self._control
        return GuardFacts(
            dashboard_up=self._links["dashboard"].state is LinkState.UP,
            feedback_fresh=self._fresh_locked(view, now_ns),
            at_rest=self._at_rest_locked(view, control, now_ns),
            enable_status=view.packet.enable_status if view is not None else 0,
            stop_latched=control.stop.latched,
            stop_at_rest=control.stop.phase is StopPhase.AT_REST,
            external_latched=control.external_latched,
            operation_pending=self._pending is not None,
            limits_configured=self._robot.joint_limits_deg is not None,
            gate_ready=False,
            command_late=params.get("late") is True,
            confirmation_ok=params.get("confirmation_ok") is True,
            plan_ok=params.get("plan_ok") is True,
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

    # ------------------------------------------------------------------ Phase 2 (core.md 7.4, 7.5)

    def _event(self, kind: str, level: EventLevel, message: str, data: Mapping[str, Any]) -> None:
        """Queue an event; it reaches the bus after the state lock is released."""
        self._outbox.append(
            _PendingEvent(kind=kind, level=level, message=message, data=MappingProxyType(data))
        )

    def _motionless_locked(self, now_ns: int) -> bool | None:
        """The reader's rest rule without its "no stream" clause; ``None``: feedback not fresh."""
        if not self._fresh_locked(self._view, now_ns):
            return None
        rest_since = self._rest_since_ns
        return rest_since is not None and now_ns - rest_since >= _REST_TIME_NS

    def _sync_stop_view_locked(self) -> None:
        """Publish the sequencer's status as the control record's ``StopView``."""
        status = self._stop_sequencer.status
        if not status.latched:
            view = _NO_STOP
        else:
            view = StopView(
                latched=True,
                phase=None if status.phase is None else StopPhase(status.phase),
                cause=status.cause,
            )
        if view != self._control.stop:
            self._control = replace(self._control, stop=view)

    def _can_send_stop_locked(self) -> bool:
        """A Stop rung's command can be sent: ``power`` and a dashboard connection up."""
        return self._power and (
            self._links["dashboard"].state is LinkState.UP or self._stop_channel_up
        )

    def _queue_stop_job_locked(self, command: str) -> None:
        """A ``STOP`` job: on the reserved connection when it is up, else on the main worker."""
        job = Job(JobClass.STOP, command, "server")
        if self._stop_channel_up:
            self._stop_jobs.put(job)
        else:
            self._jobs.put(job)

    def _carry_out_stop_locked(self, actions: tuple[StopAction, ...], now_ns: int) -> None:
        """Carry out the Stop sequencer's actions (motion.md 12)."""
        for action in actions:
            if action is StopAction.SEND_RESET:
                if self._can_send_stop_locked():
                    self._queue_stop_job_locked(reset_robot_command())
            elif action is StopAction.SEND_DISABLE:
                # The disable rung is also a session reset (motion.md 12).
                self._control = self._session_reset_locked(self._control, now_ns, "link_lost")
                if self._can_send_stop_locked():
                    self._queue_stop_job_locked(disable_robot_command())
            # ABORT_STREAM: no stream exists before M5. SEND_STOP_DRAG: drag mode is never
            # started by this build (M6), so drag_ours is always false and it is never returned.

    def _advance_stop_locked(self, now_ns: int) -> None:
        """One supervisor cycle of the Stop sequence."""
        sequencer = self._stop_sequencer
        before = sequencer.status
        if not before.latched:
            return
        control = self._control
        actions = sequencer.advance(
            StopInputs(
                now_ns=now_ns,
                stream_active=control.motion is not None,
                motionless=self._motionless_locked(now_ns),
                drag_ours=control.drag_ours,
            )
        )
        self._carry_out_stop_locked(actions, now_ns)
        after = sequencer.status
        if after.phase != before.phase:
            self._sync_stop_view_locked()
            if after.phase == StopPhase.AT_REST.value:
                what, level, message = "at_rest", "info", "The arm is at rest after Stop."
            elif after.phase == StopPhase.ESTOP_REQUIRED.value:
                what, level, message = "escalated", "error", _STOP_ESTOP_TEXT
            else:
                what, level = "escalated", "warning"
                message = f"The arm did not stop; Stop escalated to {after.phase}."
            self._event(
                "stop",
                level,
                message,
                {"what": what, "phase": after.phase, "cause": after.cause, "client_id": None},
            )
        if not self._power and after.phase == StopPhase.AT_REST.value:
            # Without ``power`` nothing can clear the latch, so the server clears it itself once
            # the arm is at rest (BOARD.md, rulings on M4-M6).
            sequencer.clear()
            self._sync_stop_view_locked()
            self._event(
                "stop",
                "info",
                "Stop cleared: the arm is at rest.",
                {"what": "cleared", "phase": None, "cause": after.cause, "client_id": None},
            )

    def _start_operation_locked(
        self, kind: OperationKind, command: Command, now_ns: int
    ) -> _Admission:
        operation_id = uuid.uuid4().hex
        operation = Operation(kind, operation_id=operation_id, now_ns=now_ns)
        step = operation.begin()
        origin = _operation_origin(command.origin)
        pending = _PendingOperation(
            operation=operation,
            origin=origin,
            exchange_origin="operator" if origin == "operator" else "server",
            client_id=command.client_id,
        )
        self._pending = pending
        self._live_operation_id = operation_id
        self._control = replace(
            self._control,
            operation=OperationView(
                operation_id=operation_id,
                kind=kind.value,
                started_ms=now_ns / _NS_PER_MS,
                timeout_s=operation.timeout_s,
            ),
        )
        self._operation_event_locked(pending, "started", None)
        if not self._queue_operation_commands_locked(pending, step.send):
            self._finish_operation_locked(pending, "failed", "busy", now_ns)
            self._control = replace(self._control, operation=None)
        return _Admission(True, operation_id=operation_id)

    def _queue_operation_commands_locked(
        self, pending: _PendingOperation, names: tuple[str, ...]
    ) -> bool:
        """Queue an operation's commands as ``COMMAND`` jobs; False if the queue is full."""
        operation_id = pending.operation.operation_id
        for name in names:
            text = self._operation_commands[name.lower()]
            job = Job(JobClass.COMMAND, text, pending.exchange_origin, operation_id)
            if self._jobs.put(job) == "busy":
                return False
        return True

    def _operation_event_locked(
        self, pending: _PendingOperation, what: str, code: str | None
    ) -> None:
        operation = pending.operation
        words = _OPERATION_WORDS[operation.kind]
        level: EventLevel = "info"
        if what == "started":
            message = f"{words} started."
        elif what == "succeeded":
            message = f"{words} succeeded."
        else:
            level = "warning"
            message = f"{words} failed: {_FAILURE_WORDS.get(code or '', code or 'unknown')}."
            if operation.kind is OperationKind.CLEAR_ERROR and self._described:
                remaining = "; ".join(alarm.summary() for alarm in self._described)
                message += f" Alarms still present: {remaining}"
        self._event(
            "operation",
            level,
            _ascii(message),
            {
                "operation_id": operation.operation_id,
                "op": operation.kind.value,
                "what": what,
                "code": code,
                "client_id": pending.client_id,
                "origin": pending.origin,
            },
        )

    def _finish_operation_locked(
        self,
        pending: _PendingOperation,
        outcome: Literal["succeeded", "failed"],
        code: str | None,
        now_ns: int,
    ) -> None:
        """End the pending operation: event and ring. The caller clears ``control.operation``."""
        operation = pending.operation
        self._pending = None
        self._live_operation_id = None
        if pending.origin == "idle_timer" and outcome == "failed":
            # Whatever the code (rulings 17 and 26): the idle timer starts a new disable while its
            # condition still holds, no sooner than IDLE_RETRY_AFTER_S after this failed attempt.
            fired_for = self._idle_fired_for_ns
            if fired_for is not None:
                self._idle_retry_after = (fired_for, now_ns + _IDLE_RETRY_AFTER_NS)
            self._idle_fired_for_ns = None
        row = MappingProxyType(
            {
                "id": operation.operation_id,
                "kind": operation.kind.value,
                "origin": pending.origin,
                "client_id": pending.client_id,
                "start_ns": operation.t_start_ns,
                "end_ns": now_ns,
                "outcome": outcome,
                "code": code,
            }
        )
        with self._rings_lock:
            self._operation_ring.append(row)
        self._operation_event_locked(pending, outcome, code)

    def _advance_operation_locked(self, now_ns: int) -> None:
        """One supervisor cycle of the pending operation (core.md 7.4)."""
        pending = self._pending
        replies: list[tuple[str, str]] = []
        while True:
            try:
                operation_id, name, result = self._replies.popleft()
            except IndexError:
                break
            if pending is not None and operation_id == pending.operation.operation_id:
                replies.append((name, result))
        if pending is None:
            return
        view = self._view
        packet = view.packet if view is not None else None
        step = pending.operation.advance(
            OperationFacts(
                now_ns=now_ns,
                fresh=self._fresh_locked(view, now_ns),
                dashboard_up=self._links["dashboard"].state is LinkState.UP,
                robot_mode=packet.robot_mode if packet is not None else 0,
                enable_status=packet.enable_status if packet is not None else 0,
                error_status=packet.error_status if packet is not None else 0,
                run_queued_cmd=packet.run_queued_cmd if packet is not None else 0,
                drag_status=packet.drag_status if packet is not None else 0,
                replies=tuple(replies),
            )
        )
        if step.done is None:
            if step.send and not self._queue_operation_commands_locked(pending, step.send):
                self._finish_operation_locked(pending, "failed", "busy", now_ns)
                self._control = replace(self._control, operation=None)
            return
        self._finish_operation_locked(pending, step.done, step.code, now_ns)
        control = replace(self._control, operation=None)
        if step.done == "succeeded" and pending.operation.kind is OperationKind.ENABLE:
            control = replace(control, session_enabled=True)
            if packet is not None:
                self._recorded_speed_scaling = packet.speed_scaling
                self._check_payload_locked(packet)
        self._control = control

    def _check_payload_locked(self, packet: FeedbackPacket) -> None:
        """gripper.md 10: compare the reported payload with what was sent; warn on a difference."""
        payload = self._robot.payload
        load_kg = packet.load_kg
        sent_center = payload.center_mm
        reported_center = (packet.center_x_mm, packet.center_y_mm, packet.center_z_mm)
        if abs(load_kg - payload.mass_kg) <= PAYLOAD_MASS_TOL_KG and all(
            abs(reported - sent) <= PAYLOAD_CENTER_TOL_MM
            for reported, sent in zip(reported_center, sent_center, strict=True)
        ):
            return
        self._event(
            "notice",
            "warning",
            _ascii(
                f"The robot reports a payload of {load_kg:.3f} kg at ({reported_center[0]:.1f}, "
                f"{reported_center[1]:.1f}, {reported_center[2]:.1f}) mm, but "
                f"{payload.mass_kg:.3f} kg at ({sent_center[0]:.1f}, {sent_center[1]:.1f}, "
                f"{sent_center[2]:.1f}) mm was sent with Enable."
            ),
            {"code": "payload_mismatch"},
        )

    def _detect_external_locked(self, now_ns: int) -> None:
        """Latched external control (core.md 6.2), judged on fresh feedback only."""
        view = self._view
        if view is None or not self._fresh_locked(view, now_ns):
            return
        packet = view.packet
        control = self._control
        pending = self._pending
        reason = self._external.update(
            ExternalFacts(
                now_ns=now_ns,
                session_enabled=control.session_enabled,
                robot_mode=packet.robot_mode,
                enable_status=packet.enable_status,
                error_status=packet.error_status,
                drag_status=packet.drag_status,
                speed_scaling=packet.speed_scaling,
                recorded_speed_scaling=self._recorded_speed_scaling,
                drag_ours=control.drag_ours,
                stream_active=control.motion is not None,
                in_settle_time=False,
                explaining_operation=None if pending is None else pending.operation.kind,
            )
        )
        if reason is None:
            return
        latched = _LATCHED_REASON.get(reason, reason)
        # A planned stop of any stream (none before M5), a session reset, and the latch.
        control = self._session_reset_locked(control, now_ns, "link_lost")
        self._control = replace(control, external_latched=True, external_reason=latched)
        detail = latched.replace("_", " ")
        self._event(
            "external",
            "warning",
            "Something other than this dashboard changed the robot "
            f"({detail}). The dashboard is read-only until you acknowledge this and enable again.",
            {"what": "detected", "reason": latched},
        )

    def _idle_due_locked(self, now_ns: int) -> int | None:
        """session.md 9: the attendance time to act on if ``auto_disable`` is due, else None."""
        if not self._power:
            return None
        attended_ns = self._attendance()
        if self._idle_fired_for_ns == attended_ns:
            return None
        if now_ns - attended_ns < self._idle_disable_ns:
            return None
        retry = self._idle_retry_after
        if retry is not None and retry[0] == attended_ns and now_ns < retry[1]:
            return None  # ruling 26: a retry in this period of absence waits its interval
        if self.snapshot().state not in _IDLE_STATES:
            return None
        return attended_ns

    def _idle_disable(self, attended_ns: int) -> None:
        """Submit ``auto_disable`` (origin ``idle_timer``); on acceptance, the notice (once per
        attendance time). A failed idle disable, whatever its code, clears ``_idle_fired_for_ns``
        so the timer starts a new one while its condition holds, no sooner than
        ``IDLE_RETRY_AFTER_S`` after the failure (BOARD.md, rulings 17 and 26)."""
        previous = self._idle_fired_for_ns
        # Set before submit: an operation that fails inside submit must be able to clear it.
        self._idle_fired_for_ns = attended_ns
        result = self.submit(
            Command(
                robot_id=self.robot_id,
                kind=CommandKind.AUTO_DISABLE,
                params=MappingProxyType({}),
                origin="idle_timer",
                client_id=None,
            )
        )
        if not result.accepted:
            self._idle_fired_for_ns = previous
            return  # refused in this state (or busy): checked again next cycle
        if self._idle_notice_for_ns == attended_ns:
            return
        self._idle_notice_for_ns = attended_ns
        minutes = self._idle_disable_ns / _NS_PER_S / 60.0
        self._events.publish(
            kind="notice",
            level="warning",
            robot_id=self.robot_id,
            message=(
                f"No browser has been connected for {minutes:g} minutes. The arm has been disabled."
            ),
            data={"code": "idle_disable"},
        )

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
                self._drop_unsent_locked()
            self._publish_locked(now_ns)
        self._flush_events()

    def _drop_unsent_locked(self) -> None:
        """Drop the main queue's jobs except ``STOP``; an operation's job is reported ``unsent``.

        Under the state lock, together with the link going down, so the operation sees both on
        the same cycle (ruling 2: a job is never dropped silently). The ``DisableRobot`` of a
        pending ``disable`` is kept for the reconnect instead, unless the unit is stopping
        (BOARD.md, rulings after the second Phase 2 review, ruling 17).
        """
        pending = self._pending
        keep_id: str | None = None
        if (
            pending is not None
            and pending.operation.kind is OperationKind.DISABLE
            and not self._stopping.is_set()
        ):
            keep_id = pending.operation.operation_id
        for job in self._jobs.clear(keep_stop=True):
            if job.operation_id is None:
                continue
            if job.operation_id == keep_id:
                self._jobs.put(job)  # the class was just emptied: it is first again
                continue
            name = job.command.split("(", 1)[0]  # as _run_job reports it
            self._replies.append((job.operation_id, name, "unsent"))

    def _stop_jobs_wanted_locked(self) -> bool:
        """A Stop command may still be sent: latched and not yet at rest (rulings 8 and 19)."""
        stop = self._control.stop
        return stop.latched and stop.phase is not StopPhase.AT_REST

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
        """Read cycles (core.md 4.3) until the connection fails (its reason) or stop (None).

        The byte limits measure the robot's silence, not this thread's own delay (BOARD.md
        ruling 28): once the deadline has passed, one receive that does not wait is made, and
        only if it finds nothing is the stream declared stalled. Bytes that were waiting are
        processed as a normal cycle and the deadline starts again from that receive.
        """
        connected_ns = _now_ns()
        byte_deadline_ns = connected_ns + _FIRST_BYTE_NS
        last_valid_ns: int | None = None
        resynchroniser = stream.resynchroniser
        while not self._stopping.is_set():
            remaining_ns = byte_deadline_ns - _now_ns()
            if remaining_ns <= 0:
                received = stream.receive(0.0)  # does not wait
                if received is None:
                    return "stream_stalled"
            else:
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
                if t_rx_ns - since_ns > _INVALID_NS:  # at the receive, not after a delay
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
        status_rows: list[Mapping[str, Any]] = []
        for raw in packets:
            packet = decode(raw)
            view = tracker.accept(packet, t_rx_ns)
            recorder.offer(view)
            views.append(view)
            if packet.enable_status != self._last_enable_status:
                # PLAN.md section 6, Phase 2: the status bytes at every change of enable_status.
                self._last_enable_status = packet.enable_status
                status_rows.append(
                    MappingProxyType(
                        {
                            "t_ns": t_rx_ns,
                            "packet_seq": view.packet_seq,
                            "robot_mode": packet.robot_mode,
                            "enable_status": packet.enable_status,
                            "status_bytes_hex": raw[_STATUS_BYTES].hex(),
                        }
                    )
                )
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
            self._status_ring.extend(status_rows)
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
                reason = self._serve_dashboard(self._dashboard_client(channel))
            except Exception:  # noqa: BLE001 - logged; the link is retried, the thread lives
                _log.exception(
                    "the dashboard worker of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
                reason = "protocol_error"
            finally:
                channel.close()
            if reason is None or self._stopping.is_set():
                with self._state_lock:
                    self._drop_unsent_locked()
                break
            self._link_failed("dashboard", reason)

    def _dashboard_client(self, channel: TextChannel) -> ReadOnlyDashboard:
        """``ControlDashboard`` with the power commands when ``power`` is granted, else the
        read-only client: the phase lock enforced at the socket (core.md 3.1)."""
        if self._power:
            return ControlDashboard(channel, extra_commands=POWER_COMMANDS)
        return ReadOnlyDashboard(channel, reply_timeout_s=REPLY_TIMEOUT_S)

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
            # Stop jobs kept through the reconnect are sent only if the Stop sequence has not
            # reached at rest (BOARD.md, rulings after the Phase 1 and 2 review, ruling 8).
            if not self._stop_jobs_wanted_locked():
                self._jobs.drop_class(JobClass.STOP)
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
                lost = self._run_job(client, job, "main")
            except NotInTcpMode as exc:
                return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
            except (TransportError, ProtocolError) as exc:
                return _transport_reason(exc)
            if lost is not None:
                return lost
        return None

    def _run_job(
        self, client: ReadOnlyDashboard, job: Job, channel: DashboardChannel
    ) -> str | None:
        """Send one job and report its reply to its operation.

        Returns a link reason when the request ended the connection without raising (a disable
        that got no reply); raises ``NotInTcpMode``, ``TransportError`` or ``ProtocolError``
        when the connection failed. A rejected or refused command fails only this job. A job
        whose request was never written is unsent, not unanswered: on the main connection it
        goes back to the front of the queue, where the link loss that follows decides its fate
        under the state lock (``_drop_unsent_locked``); on the reserved connection the caller
        hands it over (BOARD.md, rulings after the second Phase 2 review, ruling 17).
        """
        if job.operation_id is not None and job.operation_id != self._live_operation_id:
            return None  # its operation has ended: nothing more is sent for it
        name = command_name(job.command)
        reply_name = job.command.split("(", 1)[0]
        self._local.last_outcome = None
        try:
            if name == self._error_id_name:
                error_ids = self._exchange(client.get_error_ids, job.origin, channel)
                self._apply_alarms(error_ids)
            elif name == self._disable_name and isinstance(client, ControlDashboard):
                if self._exchange(client.disable_robot, job.origin, channel) == "no_reply":
                    # The channel is closed now (protocol.md 4.2); confirmed from feedback.
                    if channel == "main":
                        self._disable_closed_link = True
                    self._report_reply(job, reply_name, "no_reply")
                    outcome = getattr(self._local, "last_outcome", None)
                    return "reply_timeout" if outcome == "timeout" else "closed_by_robot"
            else:
                self._exchange(lambda: client.send(job.command), job.origin, channel)
        except CommandRejected:
            self._report_reply(job, reply_name, "rejected")
            return None
        except CommandNotAllowed:
            # Never sent: the client's allow-list (the phase lock at the socket) refused it.
            _log.warning(
                "robot %s: the dashboard client refused %s; nothing was sent",
                self.robot_id,
                job.command,
                extra={"robot_id": self.robot_id},
            )
            self._report_reply(job, reply_name, "rejected")
            return None
        except NotInTcpMode, TransportError, ProtocolError:
            if getattr(self._local, "last_outcome", None) in (None, "send_failed"):
                if channel == "main":
                    self._jobs.put_front(job)
            else:
                self._report_reply(job, reply_name, "no_reply")
            raise
        self._report_reply(job, reply_name, "ok")
        return None

    def _report_reply(self, job: Job, name: str, result: ReplyResult) -> None:
        if job.operation_id is not None:
            self._replies.append((job.operation_id, name, result))

    def _capture_exchange(self, exchange: Exchange) -> None:
        """``TextChannel`` observer; runs on the requesting worker thread inside ``request``."""
        self._local.captured = exchange

    def _exchange[T](
        self, call: Callable[[], T], origin: ExchangeOrigin, channel: DashboardChannel = "main"
    ) -> T:
        """Run one dashboard request and record its exchange (core.md 4.4)."""
        local = self._local
        local.captured = None
        try:
            return call()
        finally:
            exchange: Exchange | None = getattr(local, "captured", None)
            local.captured = None
            if exchange is not None:
                local.last_outcome = exchange.outcome
                self._record_exchange(exchange, origin, channel)

    def _record_exchange(
        self, exchange: Exchange, origin: ExchangeOrigin, channel: DashboardChannel = "main"
    ) -> None:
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
        with self._exchange_lock:
            self._exchange_seq += 1
            record = ExchangeRecord(
                seq=self._exchange_seq,
                robot_id=self.robot_id,
                port="dashboard",
                connection=(
                    self._dashboard_connections if channel == "main" else self._stop_connections
                ),
                origin=origin,
                exchange=exchange,
                error_id=error_id,
                echo=echo,
                channel=channel,
            )
            failed = record.failed
            self._exchanges_total += 1
            if failed:
                self._exchange_failures += 1
            previous_reply = self._last_replies.get(exchange.command)
            self._last_replies[exchange.command] = exchange.reply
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
        """Every 20 ms (core.md 4.5), paced by ``time.sleep`` to absolute deadlines."""
        period_ns = round(SUPERVISOR_PERIOD_S * _NS_PER_S)
        next_ns = _now_ns() + period_ns
        while not self._stopping.is_set():
            now_ns = _now_ns()
            if now_ns < next_ns:
                time.sleep((next_ns - now_ns) / _NS_PER_S)
                continue
            # Missed deadlines are skipped, never run in a burst.
            next_ns += period_ns
            if next_ns <= now_ns:
                next_ns = now_ns + period_ns
            if self._stopping.is_set():
                break
            try:
                self._supervise()
            except Exception:  # noqa: BLE001 - logged; the supervisor must keep running
                _log.exception(
                    "the supervisor of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )

    def _supervise(self) -> None:
        """One supervisor cycle: links, polls, the operation, Stop, external control, idle."""
        go_events: Mapping[Port, threading.Event] = {
            "dashboard": self._dashboard_go,
            "feedback": self._feedback_go,
        }
        now_ns = _now_ns()
        idle_for: int | None = None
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
            stop_poll_ns = self._next_stop_poll_ns
            if self._stop_channel_up and stop_poll_ns is not None and now_ns >= stop_poll_ns:
                # The reserved Stop connection is polled like the main link (ruling 3), so a dead
                # connection is found before a Stop needs it.
                self._stop_jobs.put(Job(JobClass.POLL, robot_mode_command(), "poll"))
                self._next_stop_poll_ns = now_ns + self._poll_period_ns
            control_before = self._control
            self._advance_operation_locked(now_ns)
            self._advance_stop_locked(now_ns)
            self._detect_external_locked(now_ns)
            if (
                self._control is not control_before
                or self._outbox
                or self._at_rest_locked(self._view, self._control, now_ns)
                is not (self._control_view is not None and self._control_view.at_rest)
                or now_ns - self._last_publish_ns >= REPUBLISH_AFTER_S * _NS_PER_S
            ):
                self._publish_locked(now_ns)
            idle_for = self._idle_due_locked(now_ns)
        self._flush_events()
        if idle_for is not None:
            self._idle_disable(idle_for)

    # ------------------------------------------------------------------ reserved Stop connection

    def _stop_worker_main(self) -> None:
        """``reserve_stop_connection`` (M4 section 7.1): a second channel for ``STOP`` jobs only.

        It connects only while the main dashboard link is up, and counts as up only after a
        ``RobotMode()`` answer; while up it is polled like the main link, and a Stop job that fails
        on it is re-queued at the front of the main worker (BOARD.md, rulings after the Phase 1
        and 2 review, ruling 3). While it is not up, Stop jobs go to the main worker. Its failures
        never change a ``LinkStatus``.
        """
        failures = 0
        while not self._stopping.is_set():
            if self._links["dashboard"].state is not LinkState.UP:
                self._stopping.wait(_WAIT_SLICE_S)
                continue
            channel = TextChannel(
                self._host,
                self._ports["dashboard"],
                connect_timeout_s=CONNECT_TIMEOUT_S,
                observer=self._capture_exchange,
            )
            try:
                channel.connect()
            except ConnectFailed as exc:
                failures += 1
                _log.info(
                    "robot %s: the reserved Stop connection could not connect (%s)",
                    self.robot_id,
                    exc.reason,
                    extra={"robot_id": self.robot_id},
                )
                self._stopping.wait(_retry_delay_s(failures, exc.reason))
                continue
            self._stop_connections += 1
            client = ControlDashboard(channel, extra_commands=POWER_COMMANDS)
            failed: list[Job] = []
            reason: str | None = None
            came_up = False
            try:
                reason = self._stop_channel_up_check(client)
                if reason is None and not self._stopping.is_set():
                    came_up = True
                    with self._state_lock:
                        self._stop_channel_up = True
                        self._next_stop_poll_ns = _now_ns() + self._poll_period_ns
                    reason = self._serve_stop_channel(client, failed)
            except Exception:  # noqa: BLE001 - logged; the channel is retried, the thread lives
                _log.exception(
                    "the reserved Stop connection of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
                reason = "protocol_error"
            finally:
                channel.close()
                with self._state_lock:
                    # Under the state lock, so no Stop job is queued here after this point. The
                    # failed job goes first, then the ones that were waiting; polls are dropped.
                    # None is handed over once the sequence is at rest or the latch is clear
                    # (BOARD.md, rulings after the second Phase 2 review, ruling 19).
                    self._stop_channel_up = False
                    self._next_stop_poll_ns = None
                    waiting = self._stop_jobs.clear(keep_stop=False)
                    if self._stop_jobs_wanted_locked():
                        for job in waiting:
                            if job.job_class is JobClass.STOP:
                                self._jobs.put(job)
                        for job in reversed(failed):
                            self._jobs.put_front(job)
            if reason is None or self._stopping.is_set():
                break
            # The back-off grows while the channel never comes up (no RobotMode() answer).
            failures = 1 if came_up else failures + 1
            _log.info(
                "robot %s: the reserved Stop connection closed (%s); reconnecting",
                self.robot_id,
                reason,
                extra={"robot_id": self.robot_id},
            )
            self._stopping.wait(_retry_delay_s(failures, reason))

    def _stop_channel_up_check(self, client: ControlDashboard) -> str | None:
        """``RobotMode()`` on the fresh reserved channel; None when answered with ErrorID 0."""
        try:
            self._exchange(client.robot_mode, "server", "stop")
        except NotInTcpMode as exc:
            return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
        except CommandRejected:
            return "protocol_error"
        except (TransportError, ProtocolError) as exc:
            return _transport_reason(exc)
        return None

    def _serve_stop_channel(self, client: ControlDashboard, failed: list[Job]) -> str | None:
        """Serve ``STOP`` jobs and polls until the channel fails (its reason) or the unit stops.

        A ``STOP`` job whose request failed on this channel is appended to ``failed``.
        """
        while not self._stopping.is_set():
            job = self._stop_jobs.get(_WAIT_SLICE_S)
            if job is None:
                continue
            try:
                lost = self._run_job(client, job, "stop")
            except NotInTcpMode as exc:
                if job.job_class is JobClass.STOP:
                    failed.append(job)
                return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
            except (TransportError, ProtocolError) as exc:
                if job.job_class is JobClass.STOP:
                    failed.append(job)
                return _transport_reason(exc)
            if lost is not None:
                # A disable that was written and got no reply: not a failure (protocol.md 4.2);
                # the Stop sequence confirms it from feedback. This channel reconnects. One that
                # was never written raised above and is handed over (ruling 17).
                return lost
        return None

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
        """Monitoring, recording and power; the other capabilities arrive with Phases 3 and 4."""
        return frozenset({Capability.MONITOR, Capability.RECORD, Capability.POWER})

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
        attendance: Callable[[], int] | None = None,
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
            idle_disable_s=config.server.idle_disable_s,
            attendance=attendance,
        )


DOBOT_CR_V3_DRIVER: Final[DobotCrV3Driver] = DobotCrV3Driver()
