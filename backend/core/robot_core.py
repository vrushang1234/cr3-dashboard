"""The per-robot core of the ``dobot_cr_v3`` driver (core.md section 4).

Threads of one unit and what each owns (core.md 4.1):

==========================  ===================================================================
``cr3-fb-<id>``             the feedback ``PacketStream`` (port 30004); read cycles, tracker
``cr3-dash-<id>``           the dashboard ``TextChannel`` (port 29999); the job queue's worker
``cr3-sup-<id>``            no socket; schedules link attempts and polls, advances the pending
                            operation and the Stop sequence, applies the drag rules (M6),
                            detects external control, runs the idle timer, republishes
``cr3-stop-<id>``           with ``reserve_stop_connection`` and ``power``: a second dashboard
                            ``TextChannel`` that carries ``STOP`` jobs only (M4 section 7.1)
``cr3-recinfo-<id>``        no socket; refreshes the active recording's figures (file stat)
``cr3-motion-<id>``         the motion channel (port 30003); the motion loop (motion.md 4)
``cr3-plan-<id>``           no socket; makes plans, steps and go-to (motion.md 13); waits on
                            ``QUERY`` jobs of the dashboard worker
``cr3-mrec-<id>``           the motion-records file; appends each finished motion's record
``cr3-ee-<id>``             no socket; the gripper's manager (gripper.md 1), only with
                            ``gripper`` granted and an end effector configured (M6, T6.11)
==========================  ===================================================================

The recorder's own writer thread (``cr3-rec-<id>``) belongs to ``Recorder``. The motion, planner
and motion-records threads exist only when a motion capability (``jog``, ``step``, ``goto``) is
granted and implemented, ``power`` is too, the joint limits are configured and the calibration
was not refused; otherwise the motion port is never opened. A socket is
connected, used and closed only by its owning thread. Every other thread reaches the unit through
the state lock (held for microseconds, never across I/O, logging or a blocking call), the job
queues' locks, the exchange lock, the rings lock or the motion sink's lock (held for one
non-blocking write). Lock order: state lock, then a job-queue lock, the exchange lock, the rings
lock, the motion sink's lock, the end-effector manager's lock (its ``connect``, ``home``, ``move``
and ``set_force``, which never wait) or a gripper exchange's waiter lock; no thread takes the
state lock while holding another of them.
Control threads do no file, JSON or logging-handler work; events are handed to the event bus after
the state lock is released, in publication order.

The pure decision objects of Phase 2, ``Operation``, ``StopSequencer`` and ``ExternalDetector``,
each have one owner; here that owner is the state lock: every call to them is made while holding
it. Robot-changing commands reach a dashboard client only as jobs queued by admission (core.md
7.3, which applies the phase lock) or by those objects, and the client itself carries the phase
lock's allow-list (core.md 3.1). The arm moves only by the motion loop's ``ServoJ`` stream on
the motion port: a joint jog, a Cartesian step or a go-to (motion.md 6), each admitted under the
state lock after the table of core.md 7.3, which applies the phase lock. In drag mode (M6,
gripper.md 11) the arm is moved by hand and the dashboard commands no motion: ``DragSupervisor``
(one owner, the state lock) keeps ``drag_ours`` and decides when the server ends drag mode by
itself; the drag commands are on a client's allow-list only when ``drag`` is granted.

The gripper (M6, gripper.md 1 to 9) is run by ``EndEffectorManager`` on ``cr3-ee-<id>``. Every
Modbus exchange is one job of the main dashboard worker, queued by ``_register_exchange`` under
the state lock and checked once more just before it is written: none is started during a stream
or a Stop sequence, no write while the Stop latch is set, and none ever goes to the reserved Stop
connection, whose allow-list never holds the Modbus commands. The manager sends nothing before an
accepted ``gripper_connect``; Stop, ``halt``, disable, the idle timer and shutdown never ask it
for a write.
"""

import logging
import math
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, datetime
from enum import IntEnum
from itertools import chain, islice
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal

from backend.control.loop import (
    MAX_SEND_GAP_S,
    PLAN_SPEED_FACTOR,
    LoopSample,
    MotionLoop,
    MotionRequest,
    plan_start_refusal,
)
from backend.control.orientation import ConventionVerifier
from backend.control.path import MIN_PATH_DEG, path_limits
from backend.control.planner import (
    STEP_MAX_DEG,
    STEP_MAX_MM,
    KinematicsFailure,
    PlannedPath,
    Planner,
    PlanRefused,
    PlanStart,
    PointTarget,
    Pose6,
)
from backend.control.profile import TICK_PERIOD_S, profile_duration_s
from backend.control.ticker import PeriodicTicker, Tick
from backend.core.calibration import (
    PROVISIONAL,
    CalibratedTimes,
    Calibration,
    load_calibration,
)
from backend.core.capabilities import (
    CAPABILITY_PHASE,
    Capability,
    CapabilityStatus,
    capability_statuses,
)
from backend.core.config import Config, RobotConfig
from backend.core.diagnostics import RawPacketRecord, RobotDiagnostics, RobotDiagnosticsRows, Rows
from backend.core.drag import (
    DRAG_END_REASONS,
    DRAG_SPEED_LIMIT_FACTOR,
    DragFacts,
    DragSupervisor,
)
from backend.core.drivers import (
    Command,
    CommandResult,
    EndEffectorDescription,
    EndEffectorDriver,
)
from backend.core.end_effector import (
    EE_EXCHANGE_WAIT_S,
    EndEffectorFacts,
    EndEffectorManager,
    ExchangeOutcome,
)
from backend.core.events import EventBus, EventLevel
from backend.core.external import ExternalDetector, ExternalFacts
from backend.core.models import ROBOT_MODELS, RobotModelSpec
from backend.core.motion_records import MotionRecordStore, motion_records_path, record_key
from backend.core.operations import (
    OPERATION_TIMEOUT_S,
    Operation,
    OperationFacts,
    OperationKind,
)
from backend.core.plans import PROGRESS_EVENT_S, PlanBook, PlanRecord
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
    COMMAND_CAPABILITY,
    CommandKind,
    GuardFacts,
    RobotState,
    StateInputs,
    check_command,
    derive_state,
    state_message,
)
from backend.core.tracker import (
    SILENT,
    FeedbackTracker,
    TrackerCounters,
    freshness,
    is_fresh,
    rest_reached,
    sent_after,
)
from backend.robot.alarms import AlarmTable, DescribedAlarm
from backend.robot.dashboard import (
    DRAG_COMMANDS,
    MODBUS_COMMANDS,
    POWER_COMMANDS,
    ControlDashboard,
    ReadOnlyDashboard,
)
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
from backend.robot.motion import MotionClient
from backend.robot.transport import Exchange, PacketStream, TextChannel
from backend.robot.wire import (
    ErrorIds,
    Reply,
    classify_echo,
    clear_error_command,
    command_name,
    continue_command,
    disable_robot_command,
    enable_robot_command,
    get_error_id_command,
    inverse_solution_command,
    mentions_not_tcp_mode,
    parse_numbers,
    parse_reply,
    positive_solution_command,
    power_on_command,
    reset_robot_command,
    robot_mode_command,
    start_drag_command,
    stop_drag_command,
)
from backend.safety.gate import GateInputs, check_gate
from backend.safety.guard import Thresholds
from backend.safety.limits import JointLimits, jog_goal
from backend.safety.speed import jog_caps_deg_s, lever_arms_mm
from backend.safety.stop import (
    STOP_DISABLE_TIMEOUT_S,
    StopAction,
    StopInputs,
    StopSequencer,
)

__all__ = [
    "COMMAND_BOUND",
    "DOBOT_CR_V3_DRIVER",
    "QUERY_BOUND",
    "RETRY_DELAYS_S",
    "STOP_ORDER_WAIT_S",
    "DobotCrV3Driver",
    "ExchangeOrigin",
    "ExchangeRecord",
    "Job",
    "JobClass",
    "JobPutResult",
    "JobQueue",
    "QueryWaiter",
    "RobotCore",
]

_log = logging.getLogger("cr3.core.robot_core")
_exchange_log = logging.getLogger("cr3.core.exchange")
_motion_log = logging.getLogger("cr3.control.motion")

# --- timing (core.md 4.2 to 4.5) ---------------------------------------------------------------
RETRY_DELAYS_S: Final[tuple[float, ...]] = (0.2, 0.5, 1.0, 2.0)  # then 2.0 for ever
TCP_MODE_RETRY_S: Final[float] = 2.0
CONNECT_TIMEOUT_S: Final[float] = 3.0  # protocol.md 3.6
REPLY_TIMEOUT_S: Final[float] = 2.0
# motion.md 2 (provisional; BOARD.md ruling 127): a later Stop command of the same latch is
# claimed no sooner than this after an earlier one that is claimed and still unanswered.
STOP_ORDER_WAIT_S: Final[float] = 0.1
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
# Ruling 141(e): the reserved worker's timed waits look at the stopping flag this often.
_STOPPING_SLICE_S: Final[float] = SUPERVISOR_PERIOD_S
# Ruling 77: ResetRobot() is written no earlier than one tick period after the last ServoJ.
_RESET_AFTER_SERVOJ_NS: Final[int] = round(TICK_PERIOD_S * _NS_PER_S)
_STOP_ORDER_WAIT_NS: Final[int] = round(STOP_ORDER_WAIT_S * _NS_PER_S)
_STOP_DISABLE_TIMEOUT_NS: Final[int] = round(STOP_DISABLE_TIMEOUT_S * _NS_PER_S)
# Ruling 145(a): an interrupted StartDrag() written and not answered holds Clear Stop this long
# from its write: the drag-start operation's own confirmation time.
_DRAG_START_HOLD_NS: Final[int] = round(OPERATION_TIMEOUT_S[OperationKind.DRAG_START] * _NS_PER_S)
_RATE_WINDOW_NS: Final[int] = 1 * _NS_PER_S
# Ruling 89 (A8): two supervisor cycles in a row with a motion shown and no stream in the loop,
# counted only from two tick periods after the motion was admitted.
_RECONCILE_CYCLES: Final[int] = 2
_RECONCILE_GRACE_NS: Final[int] = 2 * round(TICK_PERIOD_S * _NS_PER_S)
# Ruling 114(e): the supervisor's watch on the motion thread. An active stream that has written
# nothing for longer than the loop's own limit for a gap between sends plus two supervisor
# cycles is ``loop_stalled``.
_LOOP_WATCH_NS: Final[int] = round((MAX_SEND_GAP_S + 2 * SUPERVISOR_PERIOD_S) * _NS_PER_S)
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

# --- Phase 3 (motion.md 3, 4, 13, 15; M5 section 7.1) -----------------------------------------
MOTION_CONNECT_TIMEOUT_S: Final[float] = 1.0  # motion.md 3: the only blocking call
KINEMATICS_REPLY_TIMEOUT_S: Final[float] = 2.0  # M5 7.1: each planner call, one QUERY job
IK_ALARM_WATCH_S: Final[float] = 0.5  # motion.md 13.1: an alarm this soon after a rejected ik
_MODE_RUNNING: Final[int] = 7  # ruling 68 (a): the settle window also waits for this to end
VERIFIER_EVERY_CYCLES: Final[int] = 10  # motion.md 15: five times a second at 20 ms
MOTION_RECORDS_KEPT: Final[int] = 200  # motion.md 18
SLOW_KINEMATICS_MS: Final[float] = 10.0  # motion.md 17: a slower median call publishes a notice
_KINEMATICS_WAIT_S: Final[float] = 2.0 * KINEMATICS_REPLY_TIMEOUT_S + 0.5  # in flight + own
_MOTION_STOP_REASONS: Final[frozenset[str]] = frozenset(
    {"released", "connection_closed", "lock_lost"}
)
_RELEASE_REASON_MAX_CHARS: Final[int] = 32  # the API checks the page's names (ruling 103(c))
_STEP_FRAMES: Final[frozenset[str]] = frozenset({"base", "tool"})
_STEP_LINEAR_AXES: Final[frozenset[str]] = frozenset({"x", "y", "z"})
_STEP_ROTATION_AXES: Final[frozenset[str]] = frozenset({"rx", "ry", "rz"})
_MOTION_CAPABILITIES: Final[frozenset[Capability]] = frozenset(
    {Capability.JOG, Capability.STEP, Capability.GOTO}
)
_IK_ALARM_TEXT: Final[str] = (
    "The robot raised an alarm when it was asked for a pose it cannot reach. Straight-line "
    "motion (Cartesian steps) is switched off for this robot until the dashboard is restarted; "
    "set straight_line_motion: false for it in config.yaml. Joint jog still works."
)
_LATE_REPLY_TEXT_MAX: Final[int] = 120  # characters of a late reply quoted in its notice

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
# BOARD.md ruling 73: when the core ends a stream of ours, Stop latches with a cause that names
# the event, in the vocabulary of the gate and the loop, and the motion record's fault says the
# same. The words of each cause's ``stop`` event.
_STREAM_END_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {
        "dashboard_down": "the dashboard link was lost during a motion",
        "stale_feedback": "the feedback link was lost during a motion",
        "alarm": "the robot raised an alarm, or the emergency stop was pressed, during a motion",
        "gate_failed": "the arm was disabled or changed during a motion",
    }
)
# Rulings 100 (N3), 101 (N7) and 105: a ``stop`` the server asks for because the arm did not stop
# when asked (a take-over's halt, the halt at shutdown) latches as a FAULT with this cause; the
# words of its ``stop`` event. Only the server sets ``cause`` on a ``stop`` command.
_STOP_FAULT_WORDS: Final[Mapping[str, str]] = MappingProxyType(
    {"halt_failed": "the arm did not stop when it was asked to"}
)
# M6 (gripper.md 11.4): the Stop causes of drag mode, latched at the planned-stop rung like the
# operator's Stop; the words of their ``stop`` event (M6 section 2).
_DRAG_STOP_FAILED_TEXT: Final[str] = (
    "Stop latched: drag mode did not turn off when the dashboard asked (drag_stop_failed)."
)
# gripper.md 11.3, rules 2 to 4: the notice a drag_stop of that rule publishes, (code, text).
_DRAG_NOTICES: Final[Mapping[str, tuple[str, str]]] = MappingProxyType(
    {
        "limit": (
            "drag_ended_limit",
            (
                "Drag mode was turned off because J{joint} reached its limit margin. Jog it back "
                "inward."
            ),
        ),
        "unattended": (
            "drag_ended_unattended",
            "Drag mode was turned off because no browser tab holds control.",
        ),
        "session": (
            "drag_ended_session",
            (
                "Drag mode was turned off because the connection to the robot was interrupted. "
                "Press Enable before moving the arm."
            ),
        ),
    }
)
# M6 section 8.3: the four commands handed to the end-effector manager after the table and guards.
_GRIPPER_COMMANDS: Final[frozenset[CommandKind]] = frozenset(
    {
        CommandKind.GRIPPER_CONNECT,
        CommandKind.GRIPPER_HOME,
        CommandKind.GRIPPER_MOVE,
        CommandKind.GRIPPER_SET_FORCE,
    }
)
# BOARD.md rulings 129(a) and 137(f): the commands the shutdown's flag never refuses, whatever
# their origin: a command that only stops is always accepted (a heartbeat may be refused: the
# motion then ends as a lost heartbeat, a planned stop).
_NEVER_REFUSED_AT_SHUTDOWN: Final[frozenset[CommandKind]] = frozenset(
    {CommandKind.STOP, CommandKind.MOTION_STOP}
)
_IDLE_STATES: Final[frozenset[RobotState]] = frozenset(
    {RobotState.ENABLED_IDLE, RobotState.ENABLED_UNCLAIMED, RobotState.STOP_LATCHED}
)
# BOARD.md ruling 134: drag mode on under a latched Stop.
_DRAG_RESTARTS_MAX: Final = 3
_DRAG_RESTART_TEXT: Final = "Drag mode came on while Stop was set; the Stop sequence runs again."
_DRAG_ON_UNDER_STOP_TEXT: Final = (
    "Drag mode is on although Stop is set and the dashboard could not turn it off. "
    "Use the physical E-stop."
)
_STOP_ESTOP_TEXT: Final[str] = (
    "The arm has not stopped. Press the emergency stop button now. The dashboard's Stop did not "
    "stop it."
)


def _now_ns() -> int:
    return time.perf_counter_ns()


def _exchange_json(record: ExchangeRecord) -> Mapping[str, Any]:
    return record.to_json()


_STALE_KEYS: Final = ("rule", "age_ms", "lag_ms", "controller_dt_ms")


def _stale_info(fault: object, detail: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """F14 (BOARD.md ruling 93): the ``stale_feedback`` figures of an event's data, taken from a
    fault's detail, or None for any other fault or a detail that does not carry them."""
    if fault != "stale_feedback" or not detail or detail.get("rule") is None:
        return None
    return {key: detail.get(key) for key in _STALE_KEYS}


def _sleep_until_ns(deadline_ns: int) -> None:
    """Sleep with ``time.sleep`` to the absolute ``perf_counter_ns`` deadline ``deadline_ns``."""
    remaining_ns = deadline_ns - time.perf_counter_ns()
    if remaining_ns > 0:
        time.sleep(remaining_ns / _NS_PER_S)


# ===============================================================================================
# The priority job queue of the dashboard worker (core.md 4.4)
# ===============================================================================================


class JobClass(IntEnum):
    """Priority classes; a lower value is served first."""

    STOP = 0
    COMMAND = 1
    QUERY = 2
    POLL = 3


class QueryWaiter:
    """Where the dashboard worker hands the answer of one planner query (M5 section 7.1).

    ``done`` is called once by the worker (or by whoever drops the job unsent); the planning
    thread waits in ``wait``. A waiter whose caller gave up is ``cancelled``: its job is not sent.
    """

    __slots__ = ("_event", "_result", "cancelled")

    def __init__(self) -> None:
        self._event = threading.Event()
        self._result: tuple[str, Any] | None = None
        self.cancelled = False

    def done(self, kind: Literal["ok", "rejected", "error"], value: Any) -> None:
        """Record the outcome (the first one counts) and wake the waiting thread."""
        if self._result is None:
            self._result = (kind, value)
        self._event.set()

    def wait(self, timeout_s: float) -> tuple[str, Any] | None:
        """The outcome, or None if none came within ``timeout_s`` (the job is then cancelled)."""
        if not self._event.wait(timeout_s):
            self.cancelled = True
        return self._result


_UNSENT: Final[ExchangeOutcome] = ExchangeOutcome("unsent")
# A gripper exchange is written only if the worker takes it this soon after it was queued, so
# that its reply (MODBUS_REPLY_TIMEOUT_S, 1.0 s) is in before the manager gives up: the 2.0 s of a
# request in flight before it plus 0.25 s of EE_EXCHANGE_WAIT_S's spare (gripper.md 2).
_REGISTER_CLAIM_S: Final[float] = 2.25
# The manager's wait ends this much before EE_EXCHANGE_WAIT_S, for the coarse timer of Windows.
_REGISTER_WAIT_MARGIN_S: Final[float] = 0.05


class _RegisterWaiter:
    """Where the dashboard worker hands the outcome of one gripper exchange (M6 section 8.3).

    The end-effector thread waits in ``wait``; the worker ``claim``s the job just before it
    writes it. A job that is not claimed by ``claim_by_ns``, or whose waiter gave up first, is
    never written: claiming and giving up exclude each other under the waiter's lock, so an
    exchange reported ``unsent`` was never sent.
    """

    __slots__ = ("_event", "_lock", "_outcome", "_state", "claim_by_ns", "write")

    def __init__(self, *, write: bool, claim_by_ns: int) -> None:
        self.write = write
        self.claim_by_ns = claim_by_ns
        self._lock = threading.Lock()
        self._event = threading.Event()
        self._state: Literal["queued", "claimed", "cancelled"] = "queued"
        self._outcome: ExchangeOutcome | None = None

    def claim(self, now_ns: int) -> bool:
        """True when the job may be written now; False once it was given up or is too late."""
        with self._lock:
            if self._state != "queued" or now_ns > self.claim_by_ns:
                return False
            self._state = "claimed"
            return True

    def done(self, outcome: ExchangeOutcome) -> None:
        """Record the outcome (the first one counts) and wake the waiting thread."""
        with self._lock:
            if self._outcome is None:
                self._outcome = outcome
        self._event.set()

    def wait(self, deadline_ns: int) -> ExchangeOutcome:
        """The outcome by ``deadline_ns``; ``unsent`` (and never written) if the job was not
        taken by then. A job in flight past the deadline, which its reply timeout rules out,
        counts as ``timeout``."""
        remaining_ns = deadline_ns - time.perf_counter_ns()
        if remaining_ns > 0:
            self._event.wait(remaining_ns / _NS_PER_S)
        with self._lock:
            if self._outcome is not None:
                return self._outcome
            if self._state == "queued":
                self._state = "cancelled"
                return _UNSENT
            return ExchangeOutcome("timeout")


@dataclass(frozen=True, slots=True)
class Job:
    """One request for the dashboard worker.

    A job queued for an operation carries its ``operation_id``; it is dropped unsent once that
    operation has ended, and its reply is reported to that operation only. A planner query
    (M5) carries its ``waiter``, which receives the reply instead. A ``STOP`` job carries the
    number of the Stop latch whose sequence queued it (``stop_latch``, BOARD.md ruling 86), its
    place in the order of issue (``stop_seq``) and how often it has been written
    (``stop_writes``, at most twice, BOARD.md ruling 127). A gripper exchange (M6) carries its
    ``register`` waiter. An operation's command carries the Stop latch number of the moment it
    was queued (``queued_latch``, BOARD.md ruling 130(f)). A gripper exchange carries the Stop
    latch, dashboard connection and stream numbers of the facts the manager last read
    (``queued_latch``, ``queued_connection``, ``queued_stream``), checked when the job is put and
    again just before it is written (rulings 130(a) and 134).
    """

    job_class: JobClass
    command: str  # the request exactly as it will be sent
    origin: ExchangeOrigin
    operation_id: str | None = None
    waiter: QueryWaiter | None = field(default=None, compare=False)
    stop_latch: int | None = None
    register: _RegisterWaiter | None = field(default=None, compare=False)
    stop_seq: int = field(default=0, compare=False)
    stop_writes: int = field(default=0, compare=False)
    queued_latch: int | None = field(default=None, compare=False)
    queued_connection: int | None = field(default=None, compare=False)
    queued_stream: int | None = field(default=None, compare=False)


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
        self._kicked = False  # set by ``kick``; the next ``get`` returns None at once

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

    def get(self, timeout_s: float, *, skip_stop: bool = False) -> Job | None:
        """The next job, waiting at most ``timeout_s``; ``None`` if none came, on ``wake``, or
        when ``kick`` was called since the last ``get`` (also before this call, so a kick is
        never lost). With ``skip_stop`` a ``STOP`` job is never taken: those are claimed under
        the state lock (core.md 4.4, BOARD.md ruling 127)."""
        with self._condition:
            if self._kicked:
                self._kicked = False
                return None
            job = self._take_locked(skip_stop)
            if job is None:
                self._condition.wait(max(timeout_s, 0.0))
                if self._kicked:
                    self._kicked = False
                    return None
                job = self._take_locked(skip_stop)
            return job

    def kick(self) -> None:
        """Make the waiting ``get``, or the next one, return None at once: something the
        worker decides under the state lock may have changed (a ``STOP`` job queued or put
        back, an exchange ended, a connection up, down or busy)."""
        with self._condition:
            self._kicked = True
            self._condition.notify_all()

    def put_front(self, job: Job) -> None:
        """Queue ``job`` first in its class."""
        with self._condition:
            self._classes[job.job_class].appendleft(job)
            self._condition.notify()

    def put_stop_back(self, job: Job) -> None:
        """Put a ``STOP`` job back at the head of the Stop queue, before every pending job
        issued after it (``stop_seq``), so that the order of issue is kept (ruling 127)."""
        with self._condition:
            pending = self._classes[JobClass.STOP]
            index = 0
            while index < len(pending) and pending[index].stop_seq < job.stop_seq:
                index += 1
            pending.insert(index, job)
            self._condition.notify()

    def stop_head(self) -> Job | None:
        """The first pending ``STOP`` job, left in the queue."""
        with self._condition:
            pending = self._classes[JobClass.STOP]
            return pending[0] if pending else None

    def take_stop_head(self) -> Job | None:
        """Remove and return the first pending ``STOP`` job."""
        with self._condition:
            pending = self._classes[JobClass.STOP]
            return pending.popleft() if pending else None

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

    def _take_locked(self, skip_stop: bool = False) -> Job | None:
        for job_class, pending in zip(JobClass, self._classes, strict=True):
            if skip_stop and job_class is JobClass.STOP:
                continue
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
    origin: Literal["operator", "idle_timer", "shutdown", "server"]
    exchange_origin: ExchangeOrigin
    client_id: str | None


@dataclass(frozen=True, slots=True)
class _Admission:
    """What admission did with an allowed command."""

    accepted: bool
    code: str | None = None
    operation_id: str | None = None
    data: Mapping[str, Any] | None = None


@dataclass(slots=True)
class _StopClaim:
    """A ``STOP`` job taken by one connection, from its claim to the end of its exchange
    (core.md 4.4, BOARD.md ruling 127). Created, changed and ended under the state lock only;
    only the worker that claimed it writes its job."""

    job: Job
    channel: DashboardChannel
    fenced: bool  # a ResetRobot() whose fence was set in the claim (ruling 83)
    write_after_ns: int | None  # the end of the fence wait; None: no wait
    written_ns: int | None  # the time of writing; None while not yet written


@dataclass(slots=True)
class _DragUnderStop:
    """What one latch has done about drag mode seen on under it (BOARD.md ruling 134)."""

    latch: int
    restarts: int = 0  # how often the sequence was started again from at rest
    reissued: bool = False  # the present run of the sequence has sent StopDrag() once more
    given_up: bool = False  # the drag_on_under_stop notice is out; nothing more is sent


@dataclass(slots=True)
class _OutstandingDisable:
    """The Stop sequence's ``DisableRobot()`` of one latch (core.md 7.3, ruling 127(g)).

    Invariant (BOARD.md ruling 141(a)): a record with no claim (``first_claim_ns`` None) exists
    only while a ``DisableRobot()`` of its latch is queued or claimed; when none is any more, the
    record ends, whatever the write count of the job that left. A record with a claim ends by
    core.md 7.3: a fresh view sent after its first claim (``sent_after``, ruling 179(b)) shows
    ``enable_status == 0``;
    ``STOP_DISABLE_TIMEOUT_S`` since its last claim; its job dropped unwritten. Every record ends
    when its latch is gone. A disable rung whose job merged into a pending one keeps the record
    there is; it never replaces it.

    Made or replaced only by the disable rung (``_carry_out_stop_locked``); its claim times are
    set only in ``_register_claim_locked``; ended in ``_disable_outstanding_locked`` and
    ``_drop_stop_job_locked``; read only through ``_disable_outstanding_locked``, by
    ``_guard_facts_locked`` (G2, G3, G4 and the ``power_on`` row) and every supervisor cycle by
    ``_carry_out_stop_locked``.
    """

    latch: int
    first_claim_ns: int | None = None
    last_claim_ns: int | None = None


@dataclass(slots=True)
class _OperationExchange:
    """An operation's command on the main dashboard connection (BOARD.md ruling 143(a)), from
    the state-lock section that lets it be written (``_operation_job_wanted_locked``, in
    ``_run_job``) to the end of its exchange in any way: a reply of any kind, the reply timeout,
    a closed connection, never written, or anything raised (``_run_job``'s ``finally``).

    Made in ``_run_job`` (``_operation_exchange``, the main worker's one command in flight) and
    ended there; marked by ``_latch_locked`` when a latch is set while it is open, and then kept
    as the command that latch interrupted (``_interrupted``); read only through
    ``_interrupted_command_unsettled_locked`` (guard G2). Every field under the state lock.

    Ruling 145(a): a ``StartDrag()`` that was written and whose exchange ended in any way other
    than a reply (a close, its reply timeout, anything raised) may still be carried out by the
    controller; ``hold_until_ns`` is then ``written_ns`` plus the drag-start operation's
    confirmation time, set in ``_run_job``'s ``finally``, and G2 refuses until it has passed.
    """

    command: str
    written_ns: int  # taken in the section that lets it be written, as a Stop claim's written_ns
    interrupted_latch: int | None = None  # the latch set while it was in flight
    ended_ns: int | None = None  # the end of its exchange; None while it is open
    hold_until_ns: int | None = None  # ruling 145(a); None: nothing held after its end


# What a worker's claim attempt found: the claim, or the time to sleep to (the order wait).
type _ClaimAttempt = tuple[_StopClaim | None, int | None]
_NO_CLAIM: Final[_ClaimAttempt] = (None, None)


def _ascii(text: str) -> str:
    """``text`` with every character outside printable ASCII replaced by ``?``."""
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def _operation_origin(origin: str) -> Literal["operator", "idle_timer", "shutdown", "server"]:
    """The ``operation`` event's origin (api.md 7) for a command origin; ``server`` (M6) is a
    ``drag_stop`` the server built itself for a drag rule."""
    if origin == "idle_timer":
        return "idle_timer"
    if origin == "shutdown":
        return "shutdown"
    if origin == "server":
        return "server"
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


@dataclass(frozen=True, slots=True)
class _PlanJob:
    """One plan request for the planning thread (M5 section 7.1; M6 section 8.1).

    A Cartesian step has ``frame``, ``axis``, ``direction`` and ``step``; a go-to has ``point``
    and ``path`` (``joint`` or ``linear``) instead.
    """

    plan_id: str
    generation: int  # the request counter at admission; a newer request cancels this one
    epoch: int  # the session epoch at admission
    start: PlanStart
    lever_mm: tuple[float, float, float, float, float, float]
    frame: str = ""
    axis: str = ""
    direction: int = 0
    step: float = 0.0
    point: PointTarget | None = None
    path: Literal["joint", "linear"] | None = None


class _LoopHost:
    """The core's side of ``MotionLoop`` (``LoopHost``); every method returns at once, no I/O."""

    __slots__ = ("_core",)

    def __init__(self, core: RobotCore) -> None:
        self._core = core

    def sample(self) -> LoopSample | None:
        """The newest feedback view as the loop needs it: one reference read of the snapshot."""
        return self._core._loop_sample()

    def stream_status(
        self, motion_id: str | None, status: Literal["running", "stopping"] | None
    ) -> None:
        """The stream's state changed (one short state-lock section)."""
        self._core._on_stream_status(motion_id, status)

    def motion_ended(self, record: Mapping[str, Any]) -> None:
        """The motion is over: its record of motion.md 18."""
        self._core._on_motion_ended(record)

    def fault(self, cause: str, detail: Mapping[str, Any]) -> None:
        """A fault of the loop: sets the Stop latch with ``cause``."""
        self._core._on_loop_fault(cause, detail)


class _CoreRegisterLink:
    """The ``RegisterLink`` the end-effector manager is given (M6 section 8.3)."""

    __slots__ = ("_core",)

    def __init__(self, core: RobotCore) -> None:
        self._core = core

    def exchange(self, command: str, *, write: bool, origin: ExchangeOrigin) -> ExchangeOutcome:
        """One dashboard job; blocks at most ``EE_EXCHANGE_WAIT_S``; never raises."""
        return self._core._register_exchange(command, write=write, origin=origin)


class _StampedSink:
    """The loop's ``ServoSink``: the motion client, its fence, and the time of the last send.

    BOARD.md ruling 83: the sink has a lock and a ``fenced`` flag. A send checks the flag, writes
    and stamps the time all under the lock, and writes nothing while fenced. Before a
    ``ResetRobot()`` is written the core sets the fence and reads the stamp under the same lock
    (``fence``, in the same state-lock section as the check of ruling 86), then sleeps to one
    tick period after the stamp: a tick that stalled between reading its mailbox and sending
    can therefore not write after the reset. The fence is lifted only when the next stream is
    admitted (``lift_fence``), and the loop's stream count is noted then: until the loop has
    begun a stream after that count nothing is written either (ruling 114(d)), so a tick of an
    old stream that stalled through a whole Stop and Clear Stop never writes into the new
    admission, however long it stalled. Every send refused this way is counted
    (``fenced_sends``).

    The socket is non-blocking (``MotionClient``), so the lock is held for one buffered write
    at most. Lock order: the state lock, then this lock; the motion thread takes no other lock
    while holding it.

    ``last_send_ns`` is ``time.perf_counter_ns()`` taken right after a send returned, so it is
    the moment the last ``ServoJ`` went out (ruling 59: window (b) runs from there; ruling
    114(e): the supervisor's watch on the motion thread measures from it). It is written under
    the lock by the motion thread only; other threads may read it without the lock (one
    attribute read) and never wait for the motion thread. A send that raised (a partial command
    is never executed, ruling 33) or was refused does not count.

    Ruling 112(c): replies on the motion port are not paired with the commands they answer, so
    a reply that is waiting when a stream begins belongs to no stream. At the first send of
    every stream, before the write, the sink reads what is waiting (one ``MotionClient.drain``,
    which never waits and reads at most 16 x 4,096 bytes) and discards it. This runs on the
    motion thread inside the loop's own call, so it is ordered before the stream's first write
    and its first drain by program order; it is done before the lock is taken (the fence and
    its stamp do not touch the socket), so the lock is still held for one write at most. The
    replies a drain returns while the loop has no stream (the idle drain) are late too. Both are
    counted (``late_replies``, ``late_error_replies``), and a late error reply is handed to
    ``on_late_error``, which only queues a notice; they never fault or refuse a stream. Replies
    read during a stream are returned to the loop as before.
    """

    __slots__ = (
        "_client",
        "_discarded_for",
        "_fenced",
        "_lifted_at",
        "_lock",
        "_loop",
        "_on_late_error",
        "fenced_sends",
        "last_send_ns",
        "late_error_replies",
        "late_replies",
    )

    def __init__(self, client: MotionClient, on_late_error: Callable[[Reply, int], None]) -> None:
        self._client = client
        self._lock = threading.Lock()
        self._fenced = False
        # Under the lock: the loop's stream count when the fence was last lifted (ruling 114(d)).
        self._lifted_at: int | None = None
        self._loop: MotionLoop | None = None
        self._discarded_for = 0  # the loop's stream count at the last discard (motion thread)
        self._on_late_error = on_late_error
        self.last_send_ns: int | None = None
        self.fenced_sends = 0  # sends refused by the fence (diagnostics)
        # Ruling 112(c), motion thread only (other threads read them, one attribute each).
        self.late_replies = 0  # replies that arrived with no stream to answer
        self.late_error_replies = 0  # those of them that are error replies (motion.md 3)

    def serve(self, loop: MotionLoop) -> None:
        """The loop this sink serves: its stream count and whether a stream is active."""
        self._loop = loop

    @property
    def is_connected(self) -> bool:
        """``MotionClient.is_connected``."""
        return self._client.is_connected

    @property
    def fenced(self) -> bool:
        """The fence is set: nothing is written to the motion connection."""
        return self._fenced

    def send(self, command: str) -> None:
        """Under the lock: nothing if fenced, or if the loop has not begun a stream since the
        fence was last lifted (ruling 114(d)); else ``MotionClient.send`` and the time stamp.

        At the first send of a stream, before the lock: what is waiting on the port is read and
        discarded (ruling 112(c)). A connection that fails during that read is closed by the
        client and raised as not sent. The discarded replies are counted after the write.
        """
        late: tuple[Reply, ...] = ()
        loop = self._loop
        streams: int | None = None
        if loop is not None:
            streams = loop.streams_total
            if streams != self._discarded_for:
                self._discarded_for = streams
                if self._client.is_connected:
                    try:
                        late = self._client.drain()
                    except ConnectionClosed as exc:
                        # Nothing of this command was written: the loop records it as not sent.
                        raise ConnectionClosed(
                            str(exc), host=exc.host, port=exc.port, partial=exc.partial, sent=False
                        ) from exc
        try:
            with self._lock:
                lifted = self._lifted_at
                # ``streams`` is current: only this thread (the motion thread) changes it.
                if self._fenced or (
                    lifted is not None and streams is not None and streams <= lifted
                ):
                    self.fenced_sends += 1
                    return
                self._client.send(command)
                self.last_send_ns = time.perf_counter_ns()
        finally:
            if late:
                self._late(late)

    def drain(self) -> tuple[Reply, ...]:
        """``MotionClient.drain``; replies read while the loop has no stream are also counted as
        late (ruling 112(c)). Every reply is returned to the loop as before."""
        replies = self._client.drain()
        if replies:
            loop = self._loop
            if loop is not None and not loop.stream_active:
                self._late(replies)
        return replies

    def _late(self, replies: tuple[Reply, ...]) -> None:
        """Count replies that belong to no stream; hand the first error reply on, with how many
        error replies there were (one notice per read, however many arrived together)."""
        self.late_replies += len(replies)
        first: Reply | None = None
        errors = 0
        for reply in replies:
            if reply.error_id != 0 or mentions_not_tcp_mode(reply.frame):
                errors += 1
                if first is None:
                    first = reply
        if first is not None:
            self.late_error_replies += errors
            self._on_late_error(first, errors)

    def fence(self) -> int | None:
        """Set the fence and return the stamp of the last ``ServoJ`` written, under the lock.

        Once this returns, no ``ServoJ`` is written until ``lift_fence``; the caller then sleeps
        to one tick period after the stamp before it writes ``ResetRobot()`` (ruling 77).
        """
        with self._lock:
            self._fenced = True
            return self.last_send_ns

    def lift_fence(self) -> None:
        """Allow sends again: called when the next stream is admitted, never before.

        The loop's stream count is noted, and nothing is written until the loop has begun a
        stream after it (ruling 114(d)): a tick of an old stream that was stalled through a
        whole Stop and Clear Stop can never write into the new admission. The loop raises its
        count before the first send of a stream, so that send goes out.
        """
        loop = self._loop
        with self._lock:
            self._fenced = False
            self._lifted_at = None if loop is None else loop.streams_total


class _MotionTicker:
    """The loop's ticker, with the motion link served between ticks while no stream is active.

    ``MotionLoop.run`` calls ``wait_next`` between ticks; before sleeping to the next due time
    the motion thread connects or closes the motion link as the supervisor scheduled it
    (motion.md 3). After a connection attempt, which may block for up to 1.0 s, the ticker starts
    again, so the time spent connecting is never counted as skipped ticks.
    """

    __slots__ = ("_core", "_ticker")

    def __init__(self, core: RobotCore) -> None:
        self._core = core
        self._ticker = PeriodicTicker(TICK_PERIOD_S)

    def start(self) -> None:
        """Take ``t0`` (``PeriodicTicker.start``)."""
        self._ticker.start()

    def wait_next(self) -> Tick:
        """Serve the motion link if due, then sleep until the next tick."""
        try:
            attempted = self._core._serve_motion_link()
        except Exception:  # noqa: BLE001 - logged; the loop must keep ticking
            _log.exception("serving the motion link failed")
            attempted = False
        if attempted:
            self._ticker.start()
        return self._ticker.wait_next()


class _CoreKinematics:
    """The planner's ``Kinematics`` over ``QUERY`` jobs of the dashboard worker (motion.md 13.1).

    Each call is one job; the planning thread waits for its answer. A newer plan request or a
    session reset turns the next call into ``cancelled``.
    """

    __slots__ = ("_core", "_job")

    def __init__(self, core: RobotCore, job: _PlanJob) -> None:
        self._core = core
        self._job = job

    def fk(self, joints_deg: tuple[float, ...], *, user: int, tool: int) -> Pose6:
        """``PositiveSolution(j1..j6, user, tool)``."""
        command = positive_solution_command(joints_deg, user, tool)
        return self._core._kinematics_call(self._job, command, inverse=False)

    def ik(
        self, pose: Pose6, *, user: int, tool: int, seed_deg: tuple[float, ...]
    ) -> tuple[float, float, float, float, float, float]:
        """``InverseSolution(x, y, z, rx, ry, rz, user, tool, 1, {seed})``."""
        command = inverse_solution_command(pose, user, tool, seed_deg)
        return self._core._kinematics_call(self._job, command, inverse=True)


def _is_int(value: object) -> bool:
    """An ``int`` that is not a ``bool``."""
    return isinstance(value, int) and not isinstance(value, bool)


def _plan_void(reason: str) -> _Admission:
    """``plan_void`` with its session.md 7 reason (motion.md 6)."""
    return _Admission(False, "plan_void", data={"reason": reason})


def _shown_value(value: object) -> str:
    """A fault detail's value in a message: numbers to four significant digits."""
    if isinstance(value, float):
        return f"{value:.4g}"
    return str(value)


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
        joint_speed_cap_deg_s: float = 18.0,
        tool_speed_cap_mm_s: float = 250.0,
        thresholds: Thresholds | None = None,
        calibrated: CalibratedTimes | None = None,
        calibration_source: str = PROVISIONAL,
        motion_refused: bool = False,
        motion_records_path: Path | None = None,
        server_instance_id: str | None = None,
        end_effector_driver: EndEffectorDriver | None = None,
        data_dir: Path | None = None,
    ) -> None:
        """Build the unit; nothing is started and no socket is opened.

        ``attendance`` returns the ``perf_counter_ns`` of the last attendance touch (the
        registry's clock, session.md 9); without it the unit counts from its construction.
        ``joint_speed_cap_deg_s`` and ``tool_speed_cap_mm_s`` are the configured caps (core.md
        2.1); ``thresholds``, ``calibrated`` and ``calibration_source`` the calibration in use
        (motion.md 16), provisional (checked at the joint speed cap) when not given.
        ``motion_refused``: the calibration was refused at start (BOARD.md ruling 61), so motion
        stays unavailable: no motion thread is started and the motion port is never opened.
        Its motion capabilities report, and its motion commands answer, ``calibration_inconsistent``
        (BOARD.md ruling 69, F8).
        ``server_instance_id`` is the server run's instance id; every motion record carries it
        with the robot's host, the simulated flag, the joint speed cap, the tool reach and the
        payload in force (BOARD.md ruling 94(a)). ``None`` outside a server.
        ``end_effector_driver`` and ``data_dir``: with an end effector configured, the unit builds
        its ``EndEffectorManager`` (M6 section 8.3), whose thread runs only with ``gripper``
        granted; the manager sends nothing before an accepted ``gripper_connect``.
        """
        self.robot_id: str = robot.id
        self._robot = robot
        self._spec = spec
        self._motion_refused = motion_refused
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
        # M6 section 8.2: the drag commands are on a client's allow-list, and the Stop sequence
        # sends StopDrag() for drag mode that is not ours, only with ``drag`` granted.
        self._drag = self._power and Capability.DRAG in granted and Capability.DRAG in implemented
        payload = robot.payload
        # Ruling 94(a): what every motion record says about the robot, the run and the setup. The
        # payload in force is the configured one, which is sent with every Enable (gripper.md 10).
        self._record_setup: Mapping[str, Any] = MappingProxyType(
            {
                "host": robot.address.host,
                "simulated": simulated,
                "server_instance_id": server_instance_id,
                "joint_speed_cap_deg_s": float(joint_speed_cap_deg_s),
                "tool_reach_mm": (
                    float(robot.end_effector.reach_mm) if robot.end_effector is not None else 0.0
                ),
                "payload": {
                    "mass_kg": float(payload.mass_kg),
                    "center_mm": [float(value) for value in payload.center_mm],
                },
            }
        )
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
                    start_drag_command(),
                    stop_drag_command(),
                )
            }
        )
        self._disable_name = command_name(disable_robot_command())
        self._reset_name = command_name(reset_robot_command())
        self._stop_drag_name = command_name(stop_drag_command())
        self._start_drag_name = command_name(start_drag_command())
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
        self._shutting_down = False  # state lock: ruling 129(a), refuse_commands_for_shutdown
        self._rings_lock = threading.Lock()
        self._emit_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stopping = threading.Event()
        self._dashboard_go = threading.Event()
        self._feedback_go = threading.Event()
        self._threads: tuple[threading.Thread, ...] = ()
        # The main worker's queue. Its STOP class is the robot's one Stop queue, claimed by
        # either connection under the state lock (core.md 4.4, BOARD.md ruling 127).
        self._jobs = JobQueue()
        self._stop_jobs = JobQueue()  # the reserved Stop connection's own polls only
        self._stop_channel_up = False  # written under the state lock
        self._stop_channel_busy = False  # state lock: the reserved connection has a request out
        # State lock (ruling 137(d)): the reserved worker is asleep in an order wait; it is not
        # free for the main worker's give-way rule until its next claim attempt.
        self._stop_channel_order_wait = False
        self._stop_claims: list[_StopClaim] = []  # state lock: claimed, exchange not ended
        self._stop_issued = 0  # state lock: +1 per STOP job queued (its ``stop_seq``)
        self._next_stop_poll_ns: int | None = None  # state lock; set while the channel is up
        self._outbox: deque[_PendingEvent] = deque()
        self._exchange_lock = threading.Lock()
        self._local = threading.local()  # the exchange captured by each worker thread

        # Phase 2 decision objects; every call to them is made under the state lock.
        self._thresholds = (
            thresholds
            if thresholds is not None
            else Thresholds(joint_speed_cap_deg_s=float(joint_speed_cap_deg_s))
        )
        self._times = calibrated if calibrated is not None else CalibratedTimes()
        self._calibration_source = calibration_source
        self._stop_sequencer = StopSequencer(planned_timeout_s=self._times.stop_planned_timeout_s)
        self._stop_latches = 0  # state lock: +1 per Stop latch set (ruling 86)
        self._streams_admitted = 0  # state lock: +1 per admitted stream (ruling 130(c))
        # State lock (ruling 134): the (latch, connection, stream) numbers of the facts last given
        # to the end-effector manager; its register jobs are built on them.
        self._ee_numbers: tuple[int, int, int] | None = None
        # State lock (rulings 130(f), 134 and 137(b)): drag mode under a latched Stop. The time
        # of the present latch; (latch, stop_seq) of the latch's last StopDrag() issued; (latch,
        # stop_seq, time) of the latest-issued StopDrag() of the latch that was answered or
        # dropped unwritten (``settled``: the one more StopDrag() while the sequence is in
        # progress, ruling 135(a)); (latch, stop_seq, time) of the latest-issued one whose
        # exchange ended in any way or that was dropped (``ended``: the restart from rest and
        # Clear Stop's guard); what has been done about it for the latch. Ruling 141(d), FS-N2:
        # whether the last one issued has ended is decided by the order of issue (``stop_seq``),
        # never by comparing the clock read for the issue with the clock read for an end.
        self._latch_ns: int | None = None
        self._stop_drag_issued: tuple[int, int] | None = None
        self._stop_drag_settled: tuple[int, int, int] | None = None
        self._stop_drag_ended: tuple[int, int, int] | None = None
        self._drag_under_stop: _DragUnderStop | None = None
        # State lock: the number of the latch whose fault ResetRobot() is queued and not yet
        # written (ruling 114(a)); owed only while that latch is the current one.
        self._reset_owed_latch: int | None = None
        # State lock: the sequence's DisableRobot() while it is outstanding (core.md 7.3).
        self._disable_outstanding: _OutstandingDisable | None = None
        # State lock (ruling 143(a)): the operation's command the main worker is writing or
        # waiting on; and the one that was in flight when the present latch was set.
        self._operation_exchange: _OperationExchange | None = None
        self._interrupted: _OperationExchange | None = None
        self._external = ExternalDetector()
        # M6 (gripper.md 11): drag_ours and the drag rules; every call under the state lock.
        self._drag_sup = DragSupervisor()
        # State lock: the number of the latch whose sequence queued StopDrag(); while it is the
        # current latch and fresh feedback still shows drag mode, the arm is not motionless for
        # the Stop sequence (motion.md 12, gripper.md 11.4).
        self._stop_drag_latch: int | None = None
        self._drag_end_joint: int | None = None  # state lock: the joint of the last limit rule
        self._pending: _PendingOperation | None = None
        self._live_operation_id: str | None = None  # state lock: the pending operation's id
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
            )
        )
        # M6 section 8.3: one manager per robot with an end effector. Its thread runs, and the
        # Modbus commands are on the main dashboard client's allow-list (never the reserved Stop
        # connection's), only with ``gripper`` granted (the phase lock, core.md 3.1).
        self._ee_manager: EndEffectorManager | None = None
        if (
            end_effector is not None
            and end_effector_driver is not None
            and robot.end_effector is not None
            and data_dir is not None
        ):
            self._ee_manager = EndEffectorManager(
                end_effector_driver,
                robot.end_effector,
                robot_id=robot.id,
                host=robot.address.host,
                simulated=simulated,
                data_dir=data_dir,
                link=_CoreRegisterLink(self),
                facts=self._end_effector_facts,
                publish=self._publish_end_effector,
                events=events,
            )
        self._ee_driver = end_effector_driver if self._ee_manager is not None else None
        self._gripper = (
            self._power
            and self._ee_manager is not None
            and Capability.GRIPPER in granted
            and Capability.GRIPPER in implemented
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

        # Phase 3 (motion.md; M5 section 7.1). The motion threads exist only when a motion
        # capability is granted and implemented, ``power`` is too, and the joint limits are
        # configured: otherwise the motion port is never opened (core.md 3.1).
        self._joint_cap_deg_s = float(joint_speed_cap_deg_s)
        self._tool_cap_mm_s = float(tool_speed_cap_mm_s)
        limits_deg = robot.joint_limits_deg
        self._joint_limits: JointLimits | None = (
            None
            if limits_deg is None
            else JointLimits(
                lower_deg=tuple(pair[0] for pair in limits_deg),  # type: ignore[arg-type]
                upper_deg=tuple(pair[1] for pair in limits_deg),  # type: ignore[arg-type]
                margin_deg=robot.joint_limit_margin_deg,
            )
        )
        self._motion_enabled = (
            self._monitor
            and self._power
            and bool(_MOTION_CAPABILITIES & granted & implemented)
            and self._joint_limits is not None
            and not motion_refused
        )
        self._motion_client: MotionClient | None = None
        self._servo_sink: _StampedSink | None = None
        self._loop: MotionLoop | None = None
        if self._motion_enabled and self._joint_limits is not None:
            self._motion_client = MotionClient(
                self._host, self._ports["motion"], connect_timeout_s=MOTION_CONNECT_TIMEOUT_S
            )
            self._servo_sink = _StampedSink(self._motion_client, self._on_late_error_reply)
            self._loop = MotionLoop(
                self._servo_sink,
                _LoopHost(self),
                limits=self._joint_limits,
                thresholds=self._thresholds,
                heartbeat_timeout_ms=self._times.heartbeat_timeout_ms,
                settle_timeout_s=self._times.settle_timeout_s,
                # Ruling 63: the same calibrated value as the Stop sequencer's planned rung.
                stop_timeout_s=self._times.stop_planned_timeout_s,
            )
            self._servo_sink.serve(self._loop)
        self._motion_go = False  # state lock: the supervisor scheduled a motion link attempt
        self._motion_epoch = -1  # the session epoch the active motion was admitted in
        self._motion_plan: tuple[str, str] | None = None  # state lock: (motion id, plan id)
        self._streaming_id: str | None = None  # state lock: the motion the loop reports
        # State lock: (motion id, cause) of the stream the core last aborted for an event; the
        # motion's record then names that cause as its fault (ruling 73).
        # The third item is the cause's detail for the record (F14: a lost feedback link's
        # freshness figures), or None.
        self._abort_cause: tuple[str, str, Mapping[str, Any] | None] | None = None
        # Ruling 89 (A8): the supervisor's check that the loop runs the motion the core shows.
        self._motion_admitted_ns: int | None = None  # state lock: when the motion was admitted
        self._no_stream_cycles = 0  # supervisor: cycles in a row with a motion but no stream
        self._core_ended_id: str | None = None  # state lock: a motion the core ended itself
        # Written under the state lock; the motion thread reads it (one attribute read) for the
        # wording of a late error reply's notice (ruling 114(f)).
        self._last_ended_fault: str | None = None
        # State lock: the page's reason for releasing the active motion, (motion_id, reason), the
        # first one given (ruling 99); recorded as ``release_reason`` when it ends ``released``.
        self._release_reason: tuple[str, str] | None = None
        # Ruling 59, attribution window (b): after a stream of ours ended, until the arm is at
        # rest by measurement and the mode no longer says running (ruling 68 a), or until
        # SETTLE_TIMEOUT_S has passed since its last ServoJ. All under the state lock.
        self._settle_timeout_ns = round(self._times.settle_timeout_s * _NS_PER_S)
        self._settle_from_ns: int | None = None  # the open window's last ServoJ; None: closed
        # State lock: the open window was opened by the end of drag mode of ours (ruling 121(a)).
        self._settle_after_drag = False
        self._settle_opened_for_ns: int | None = None  # the last-send time already windowed
        self._straight_lines = robot.straight_line_motion  # may be switched off (rulings on M4-M6)
        self._verifier = ConventionVerifier()
        self._verifier_status = self._verifier.status
        self._verifier_cycle = 0
        self._plans = PlanBook()
        self._plan_generation = 0  # state lock: +1 per plan request and per session reset
        self._plan_request: _PlanJob | None = None  # state lock: waiting for the planning thread
        self._plan_wake = threading.Event()
        self._plan_progress_ns: dict[str, int] = {}  # planning thread: last progress event
        self._ik_watch_until_ns: int | None = None  # state lock: motion.md 13.1
        self._ik_alarms = 0
        self._kin_calls = 0  # planning thread only
        self._kin_rejected = 0
        self._kin_errors = 0
        self._kin_ms_total = 0.0
        self._kin_ms_max = 0.0
        self._motion_records: deque[Mapping[str, Any]] = deque(maxlen=MOTION_RECORDS_KEPT)
        # F13 (ruling 71): the records are also written to disk, by their own thread.
        self._record_store = (
            MotionRecordStore(motion_records_path) if motion_records_path is not None else None
        )
        self._record_queue: deque[Mapping[str, Any]] = deque()
        self._record_wake = threading.Event()
        if self._record_store is not None:
            for old in self._record_store.read_all()[-MOTION_RECORDS_KEPT:]:
                self._motion_records.append(MappingProxyType(old))
        self._pending_logs: deque[tuple[int, str, Mapping[str, Any]]] = deque()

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
            if self._motion_enabled:
                threads.append(
                    threading.Thread(
                        target=self._motion_main, name=f"cr3-motion-{rid}", daemon=True
                    )
                )
                threads.append(
                    threading.Thread(target=self._plan_main, name=f"cr3-plan-{rid}", daemon=True)
                )
                if self._record_store is not None:
                    threads.append(
                        threading.Thread(
                            target=self._record_writer_main, name=f"cr3-mrec-{rid}", daemon=True
                        )
                    )
            if self._gripper and self._ee_manager is not None:
                # M6 section 8.3: only with ``gripper`` granted; stopped with the others.
                threads.append(
                    threading.Thread(
                        target=self._ee_manager.run,
                        args=(self._stopping,),
                        name=f"cr3-ee-{rid}",
                        daemon=True,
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
            self._plan_wake.set()
            self._record_wake.set()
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
                    ports: tuple[Port, ...] = ("dashboard", "feedback")
                    if self._motion_enabled:
                        ports += ("motion",)
                    for port in ports:
                        self._set_link_locked(
                            port, LinkState.OFF, "shutdown", now_ns, attempts=0, next_ns=None
                        )
                    self._motion_go = False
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
            if (
                self._shutting_down
                and kind not in _NEVER_REFUSED_AT_SHUTDOWN
                and command.origin not in ("shutdown", "server")
            ):
                return CommandResult(False, "shutting_down", state, None)  # ruling 129(a)
            plan_capability = self._plan_capability_locked(kind, command.params)
            capability = (
                plan_capability if plan_capability is not None else COMMAND_CAPABILITY.get(kind)
            )
            if (
                self._motion_refused
                and capability in _MOTION_CAPABILITIES
                and capability in self._implemented
                and capability in self._granted
            ):
                # Ruling 69 F8: after steps 1 and 2 of core.md 7.3, the refused calibration.
                return CommandResult(False, "calibration_inconsistent", state, None)
            verdict = check_command(
                kind,
                state,
                self._guard_facts_locked(now_ns, command.params, kind),
                implemented=self._implemented,
                granted=self._granted,
                plan_capability=plan_capability,
            )
            if not verdict.allowed:
                code = verdict.code
                refusal_data: Mapping[str, Any] | None = None
                if code == "not_homed":
                    # gripper.md 7, ruling 125(c): a home in progress is checked before G11.
                    manager = self._ee_manager
                    if manager is not None and manager.view().homing:
                        code = "busy"
                elif code == "busy" and self._pending is None:
                    # Ruling 130(b): busy because the gripper is connecting; the name of what
                    # is in progress, as a pending operation's kind names it.
                    refusal_data = MappingProxyType({"operation": "gripper_connect"})
                return CommandResult(False, code, state, None, refusal_data)
            control_before = self._control
            ee_before = self._end_effector_view
            admission = self._admit_locked(command, now_ns)
            if (
                self._control is not control_before
                or self._outbox
                or self._end_effector_view is not ee_before
            ):
                self._publish_locked(now_ns)
            state = self.snapshot().state
        self._flush_events()
        data = None if admission.data is None else MappingProxyType(dict(admission.data))
        return CommandResult(
            admission.accepted, admission.code, state, admission.operation_id, data
        )

    def refuse_commands_for_shutdown(self) -> None:
        """Shutdown step 1 (BOARD.md ruling 129(a)): from the return of this call ``submit``
        refuses every command but ``stop``, ``motion_stop`` (ruling 137(f): a command that only
        stops is always accepted) and those of origin ``shutdown`` or ``server`` with
        ``shutting_down``. Set under the state lock, under which ``submit`` admits: a command
        admitted before it is already in the state the sequence then reads.

        The recorder is told at the same moment: no recording is started from then on, so none is
        left marked ``recording`` by the shutdown (BOARD.md ruling 187(b))."""
        with self._state_lock:
            self._shutting_down = True
        self._recorder.refuse_starts()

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
        if kind is CommandKind.MOTION_HEARTBEAT:
            self._heartbeat_locked(params)
            return _Admission(True)
        if kind is CommandKind.MOTION_STOP:
            self._motion_stop_locked(params)
            return _Admission(True)
        if kind is CommandKind.HALT:
            # core.md 7.4: the planned stop of any stream, no latch (take over, shutdown step 2).
            if self._loop is not None and self._control.motion is not None:
                self._loop.end(None, "halted")
            return _Admission(True)
        if kind is CommandKind.JOG_START:
            return self._jog_start_locked(command, now_ns)
        if kind is CommandKind.PLAN_STEP:
            return self._plan_step_locked(command, now_ns)
        if kind is CommandKind.RUN_PLAN:
            return self._run_plan_locked(command, now_ns)
        if kind is CommandKind.PLAN_GOTO:
            return self._plan_goto_locked(command, now_ns)
        if kind is CommandKind.SAVE_POINT:
            return self._save_point_locked(now_ns)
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
        if kind is CommandKind.DRAG_START:
            return self._drag_start_locked(command, now_ns)
        if kind is CommandKind.DRAG_STOP:
            return self._drag_stop_locked(command, now_ns)
        if kind in _GRIPPER_COMMANDS:
            return self._gripper_locked(command)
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
                {
                    "what": "cleared",
                    "phase": None,
                    "cause": cause,
                    "client_id": command.client_id,
                    "fault": None,
                    "stale_feedback": None,
                },
            )
        elif operation_kind is OperationKind.DISABLE:
            # disable and auto_disable reset the session before the disable is queued.
            # Ruling 73: a stream of ours cannot run on a disabled arm (the gate's R3).
            self._control = self._session_reset_locked(
                self._control, now_ns, "link_lost", stream_cause="gate_failed"
            )
        return self._start_operation_locked(operation_kind, command, now_ns)

    def _stop_locked(self, command: Command, now_ns: int) -> _Admission:
        """``stop``: latch now, before ``submit`` returns (core.md 7.4, motion.md 12).

        With ``cause`` ``halt_failed`` in its parameters and origin ``server`` (a command the
        server built itself: a take-over or the shutdown's halt that did not stop the arm,
        rulings 100 N3, 101 N7, 105 and 114(b)) the latch is a FAULT with that cause: the stream
        is aborted and ``ResetRobot()`` sent at once (ruling 74). A ``cause`` from any other
        origin is ignored. With ``cause`` ``drag_stop_failed`` and origin ``server`` (M6: the
        shutdown's ``drag_stop`` that did not end drag mode, core.md 7.4) the latch has that
        cause at the planned-stop rung. Otherwise it is the operator's Stop, cause ``operator``,
        planned stop first.

        Without ``power`` (not implemented or not granted) the robot has no Stop latch (BOARD.md
        ruling 167): the command is accepted and does nothing: no latch, no sequence, no ``stop``
        event, nothing sent, the state and message unchanged; ``latched`` and ``sent_to_robot``
        are false. A latched Stop therefore implies ``power``.
        """
        if not self._power:
            return _Admission(True, data={"latched": False, "sent_to_robot": False})
        reason = command.params.get("reason")
        cause = command.params.get("cause") if command.origin == "server" else None
        if isinstance(cause, str) and cause in _STOP_FAULT_WORDS:
            words = f"Stop latched: {_STOP_FAULT_WORDS[cause]} ({cause})"
            if isinstance(reason, str) and reason:
                words += f": {_ascii(reason[:200])}"
            self._latch_locked(cause, f"{words}.", now_ns, client_id=command.client_id, fault=True)
        elif cause == "drag_stop_failed":
            self._latch_locked(
                cause, _DRAG_STOP_FAILED_TEXT, now_ns, client_id=command.client_id, fault=False
            )
        else:
            words = "Stop latched"
            if isinstance(reason, str) and reason:
                words += f" ({_ascii(reason[:200])})"
            self._latch_locked(
                "operator", f"{words}.", now_ns, client_id=command.client_id, fault=False
            )
            # A planned stop of any stream (core.md 7.4), whose end reason is ``stop``.
            if self._loop is not None and self._control.motion is not None:
                self._loop.end(None, "stop")
        # api.md 5.4: false when the robot is not connected. Connected is both links up
        # (core.md 7.2, D1); the dashboard link alone can still read up for a while after the
        # robot has gone, because a closed idle connection is noticed only on the next exchange
        # (M4 section 7.1: ``power`` and the dashboard link up).
        sent = (
            self._links["dashboard"].state is LinkState.UP
            and self._links["feedback"].state is LinkState.UP
        )
        return _Admission(
            True, data={"latched": self._stop_sequencer.status.latched, "sent_to_robot": sent}
        )

    def _latch_locked(
        self,
        cause: str,
        message: str,
        now_ns: int,
        *,
        client_id: str | None,
        fault: bool,
        detail: Mapping[str, Any] | None = None,
    ) -> bool:
        """Set the Stop latch with ``cause`` (core.md 7.5); True if it was not set before.

        The first latch publishes the ``stop`` event ``latched`` with ``message`` and starts the
        sequence. ``fault`` is false only for the Stop the operator pressed (Take Over included),
        whose sequence makes its planned stop first; a latch for a motion fault or for a stream
        the core ended starts at the reset rung: the stream is aborted and ``ResetRobot()`` is
        sent at once (BOARD.md ruling 74).

        Stop ends a pending operation at once: none of its queued commands, and no Continue() it
        would have sent, reaches the robot (BOARD.md, rulings after the Phase 1 and 2 review,
        ruling 1). Only an operation started after this latch may send while latched. A pending
        disable (operator, idle timer or exit) is the exception: disabling is the safe
        direction and the Stop sequence's own last rung, so it continues and ends by its own rules
        (ruling 11).

        A fault latch while the planned stop of an operator's Stop (or a Take Over's) is running
        takes the sequence to the reset rung at once (BOARD.md ruling 84): the stream is aborted,
        ``ResetRobot()`` is queued, the cause shown stays the first one, and the ``stop`` event
        ``escalated`` names the fault in ``fault``; the aborted motion's record names it too.

        ``detail`` is the fault's detail; for ``stale_feedback`` its rule and figures go in the
        ``stop`` event's ``stale_feedback`` (F14, ruling 93).
        """
        control = self._control
        before = self._stop_sequencer.status
        first = not before.latched
        if first:
            self._stop_latches += 1  # ruling 86: the number of this latch's sequence
            self._latch_ns = now_ns  # ruling 134: drag mode on after this is watched
            # Ruling 143(a): the operation's command in flight now, if any, is what this latch
            # interrupted; Clear Stop waits for its end and one view after it.
            exchange = self._operation_exchange
            if exchange is not None:
                exchange.interrupted_latch = self._stop_latches
            self._interrupted = exchange
        actions = self._stop_sequencer.latch(
            cause, self._stop_inputs_locked(control, now_ns), fault=fault
        )
        if first:
            self._sync_stop_view_locked()
            self._event(
                "stop",
                "warning",
                _ascii(message),
                {
                    "what": "latched",
                    "phase": self._control.stop.phase.value if self._control.stop.phase else None,
                    "cause": self._control.stop.cause,
                    "client_id": client_id,
                    "fault": None,
                    "stale_feedback": _stale_info(cause, detail),
                },
            )
        elif self._stop_sequencer.status.phase != before.phase:
            # Ruling 84: a fault during the planned stop of an operator's Stop.
            after = self._stop_sequencer.status
            self._sync_stop_view_locked()
            self._event(
                "stop",
                "warning",
                _ascii(
                    f"Stop escalated to {after.phase}: a fault ({cause}) during the planned stop."
                ),
                {
                    "what": "escalated",
                    "phase": after.phase,
                    "cause": after.cause,
                    "client_id": None,
                    "fault": cause,
                    "stale_feedback": _stale_info(cause, detail),
                },
            )
        self._carry_out_stop_locked(actions, now_ns, abort_cause=cause if fault else None)
        pending = self._pending
        if pending is not None and pending.operation.kind is not OperationKind.DISABLE:
            self._finish_operation_locked(pending, "failed", "stopped", now_ns)
            self._control = replace(self._control, operation=None)
            self._jobs.drop_operation(pending.operation.operation_id)
        return first

    # ------------------------------------------------------------------ Phase 4: drag mode

    def _drag_start_locked(self, command: Command, now_ns: int) -> _Admission:
        """``drag_start`` after the table, G3 and G12 (gripper.md 11.1; M6 section 8.2):
        ``at_limit`` with the joint when a joint is not inside its soft range; else the
        operation, and drag mode is ours from now on (``DragSupervisor.started``). A failure of
        the operation calls ``start_failed`` (``_finish_operation_locked``)."""
        joint = self._limit_joint_locked(self._view)
        if joint is not None:
            return _Admission(False, "at_limit", data={"joint": joint})
        self._drag_sup.started()
        self._sync_drag_ours_locked()
        return self._start_operation_locked(OperationKind.DRAG_START, command, now_ns)

    def _drag_stop_locked(self, command: Command, now_ns: int) -> _Admission:
        """``drag_stop`` (gripper.md 11.1, 11.3; M6 section 8.2): the operation. Its ``reason``
        is read only from origin ``server`` or ``shutdown`` (ruling 114(b)); the reason of a drag
        rule publishes that rule's notice."""
        reason = command.params.get("reason")
        if command.origin not in ("server", "shutdown") or reason not in DRAG_END_REASONS:
            reason = None
        admission = self._start_operation_locked(OperationKind.DRAG_STOP, command, now_ns)
        notice = _DRAG_NOTICES.get(reason) if isinstance(reason, str) else None
        if notice is not None:
            code, text = notice
            if reason == "limit":
                joint = self._drag_end_joint
                if joint is None:
                    joint = self._limit_joint_locked(self._view)
                text = text.format(joint=joint if joint is not None else "?")
            self._event("notice", "warning", text, {"code": code})
        return admission

    def _limit_joint_locked(self, view: FeedbackView | None) -> int | None:
        """The lowest joint (1 to 6) of ``view`` at or beyond a soft limit (motion.md 8.1), a
        joint that is not a finite number included; ``None`` when every joint is inside its soft
        range, or without limits or a view."""
        limits = self._joint_limits
        if limits is None or view is None:
            return None
        for index, angle in enumerate(view.packet.q_actual_deg):
            if not limits.soft_lower(index) < angle < limits.soft_upper(index):
                return index + 1
        return None

    def _sync_drag_ours_locked(self) -> None:
        """The control record's ``drag_ours`` is ``DragSupervisor.ours`` (M6 section 8.2)."""
        ours = self._drag_sup.ours
        if self._control.drag_ours is not ours:
            self._control = replace(self._control, drag_ours=ours)

    def _supervise_drag_locked(self, now_ns: int) -> str | None:
        """One supervisor cycle of the drag rules (gripper.md 11.3; core.md 4.5): the facts to
        ``DragSupervisor.update`` and its decision carried out. ``ended`` opens the settle
        window (gripper.md 11.2) from the view that first showed drag mode off; ``latch`` latches
        Stop with cause ``drag_speed`` at the planned-stop rung, once (it repeats while the speed
        stays over). Returns the ``end`` reason, for which the caller submits ``drag_stop`` with
        origin ``server`` once the state lock is released."""
        view = self._view
        packet = view.packet if view is not None else None
        control = self._control
        pending = self._pending
        tool = packet.tool_vector_actual if packet is not None else (0.0, 0.0, 0.0)
        decision = self._drag_sup.update(
            DragFacts(
                now_ns=now_ns,
                fresh=self._fresh_locked(view, now_ns),
                drag_status=packet.drag_status if packet is not None else 0,
                alarm=packet is not None and (packet.error_status == 1 or packet.robot_mode == 9),
                links_up=self._links["dashboard"].state is LinkState.UP
                and self._links["feedback"].state is LinkState.UP,
                session_enabled=control.session_enabled,
                drag_stop_pending=pending is not None
                and pending.operation.kind is OperationKind.DRAG_STOP,
                tool_xyz_mm=(tool[0], tool[1], tool[2]),
                timestamp_ms=packet.timestamp_ms if packet is not None else 0,
                limit_joint=self._limit_joint_locked(view),
                unattended_s=(now_ns - self._attendance()) / _NS_PER_S,
                tool_speed_cap_mm_s=self._tool_cap_mm_s,
            )
        )
        self._sync_drag_ours_locked()
        if decision.ended:
            # gripper.md 11.2: window (b) of core.md 6.2, from the first view showing it off.
            self._settle_from_ns = view.t_rx_ns if view is not None else now_ns
            self._settle_after_drag = True
        if decision.latch is not None and not self._stop_sequencer.status.latched:
            limit_mm_s = DRAG_SPEED_LIMIT_FACTOR * self._tool_cap_mm_s
            self._pending_logs.append(
                (
                    logging.WARNING,
                    "the arm was moved by hand faster than drag mode allows (drag_speed)",
                    {"speed_mm_s": decision.speed_mm_s, "limit_mm_s": limit_mm_s},
                )
            )
            self._latch_locked(
                "drag_speed",
                f"Stop latched: the arm was moved by hand faster than {limit_mm_s:g} mm/s "
                "(drag_speed).",
                now_ns,
                client_id=None,
                fault=False,
            )
        if decision.end == "limit":
            self._drag_end_joint = decision.joint
        return decision.end

    def _submit_drag_end(self, reason: str) -> None:
        """Rules 2 to 4 of gripper.md 11.3: ``drag_stop`` with origin ``server``. Not under the
        state lock. A refusal is not logged: ``busy`` is tried again next cycle while the rule
        holds, and while Stop is latched the Stop sequence ends drag mode."""
        self.submit(
            Command(
                robot_id=self.robot_id,
                kind=CommandKind.DRAG_STOP,
                params=MappingProxyType({"reason": reason}),
                origin="server",
                client_id=None,
            )
        )

    # ------------------------------------------------------------------ Phase 4: the gripper

    def _gripper_locked(self, command: Command) -> _Admission:
        """``gripper_connect``, ``gripper_home``, ``gripper_move``, ``gripper_set_force`` after
        the table and the guards (M6 section 8.3; core.md 7.3): the manager's call, whose refusal
        string is the refusal code. A value that is not an integer, or is outside its range,
        answers ``invalid_request``. The manager's calls take its own lock for microseconds and
        never wait; the view they leave (``connecting``, ``homing``) is published at once."""
        manager = self._ee_manager
        if manager is None:
            return _Admission(False, "not_implemented")
        kind = command.kind
        params = command.params
        try:
            if kind is CommandKind.GRIPPER_CONNECT:
                code = manager.connect()
            elif kind is CommandKind.GRIPPER_HOME:
                code = manager.home()
            elif kind is CommandKind.GRIPPER_MOVE:
                opening = params.get("opening_permille")
                force = params.get("force_percent")
                if not _is_int(opening) or (force is not None and not _is_int(force)):
                    return _Admission(False, "invalid_request")
                code = manager.move(opening, force)
            else:
                force = params.get("force_percent")
                if not _is_int(force):
                    return _Admission(False, "invalid_request")
                code = manager.set_force(force)
        except ValueError:
            return _Admission(False, "invalid_request")
        self._end_effector_view = manager.view()
        return _Admission(code is None, code)

    def release_end_effector(self, timeout_s: float) -> bool:
        """Shutdown step 5 (session.md 10.1; M6 section 8.3): the manager's one release
        exchange, within ``timeout_s``; True when no master is held afterwards. Writes no
        register; True at once without an end effector."""
        manager = self._ee_manager
        if manager is None:
            return True
        return manager.release(timeout_s)

    def _end_effector_facts(self) -> EndEffectorFacts:
        """What the manager reads at the start of every cycle (its own thread, never under its
        lock; one short state-lock section). ``powered`` is false only when FRESH feedback shows
        mode 1 or 3: stale feedback keeps the master (BOARD.md ruling 120(b)). The dashboard
        connection number changes at every reconnect. ``may_exchange`` is false during a Stop
        sequence and true once it is at rest, latched or not: a read (the read-back of a write
        that went out before the latch, ruling 123(b)) may then go; a write may not. The number
        of admitted streams and the shutdown's first act are given as the latch number is
        (ruling 130(c))."""
        now_ns = _now_ns()
        with self._state_lock:
            control = self._control
            view = self._view
            fresh = self._fresh_locked(view, now_ns)
            self._ee_numbers = (
                self._stop_latches,
                self._dashboard_connections,
                self._streams_admitted,
            )
            return EndEffectorFacts(
                link_up=self._links["dashboard"].state is LinkState.UP,
                powered=not (fresh and view is not None and view.packet.robot_mode in (1, 3)),
                may_exchange=self._register_refusal_locked(write=False) is None,
                stop_latched=control.stop.latched,
                session_enabled=control.session_enabled,
                dashboard_connection=self._dashboard_connections,
                # Ruling 123(c): rises with every new latch, never repeats (Job.stop_latch), so
                # a Stop set and cleared between two manager cycles is still seen.
                stop_latch_number=self._stop_latches,
                # Ruling 130(c): rises with every admitted stream, for the same reason.
                stream_number=self._streams_admitted,
                shutting_down=self._shutting_down,
            )

    def _publish_end_effector(self, view: EndEffectorView) -> None:
        """The manager's view becomes ``RobotSnapshot.end_effector`` (its thread, never under
        its lock)."""
        now_ns = _now_ns()
        with self._state_lock:
            self._end_effector_view = view
            self._publish_locked(now_ns)
        self._flush_events()

    def _register_refusal_locked(self, *, write: bool) -> str | None:
        """Why no gripper exchange may start now (gripper.md 4; core.md 4.4), or None: the
        dashboard link is down, a stream of ours is active, a Stop sequence is in progress
        (latched and not at rest), the unit is stopping, or, for a write, Stop is latched or the
        shutdown has begun (BOARD.md ruling 137(a): the manager learns of the shutdown only at
        its next cycle and cannot cut a write whose exchange its own thread waits in; reads and
        the shutdown's own ``ModbusClose`` are not writes and still go)."""
        control = self._control
        if self._links["dashboard"].state is not LinkState.UP:
            return "link_down"
        if control.motion is not None:
            return "stream"
        if self._stop_jobs_wanted_locked():
            return "stop_sequence"
        if self._stopping.is_set():
            return "stopping"
        if write and control.stop.latched:
            return "stop_latched"
        if write and self._shutting_down:
            return "shutting_down"
        return None

    def _register_exchange(
        self, command: str, *, write: bool, origin: ExchangeOrigin
    ) -> ExchangeOutcome:
        """``RegisterLink.exchange`` (M6 section 8.3): one dashboard job, ``COMMAND`` for a write,
        a create or a close and ``QUERY`` for a read, so that a ``STOP`` job never waits behind
        more than the one exchange already being written. Refused ``unsent`` under the state
        lock when ``_register_refusal_locked`` says so or the class is full; otherwise queued,
        and the outcome is awaited outside the lock. The job carries the Stop latch, dashboard
        connection and stream numbers of the facts the manager last read, and is refused
        ``unsent`` when they no longer hold (``_register_numbers_hold_locked``, rulings 130(a)
        and 134). The worker checks the same conditions and numbers once more just before it
        writes the job (``_run_register_job``). Blocks at most ``EE_EXCHANGE_WAIT_S``; never
        raises (an unexpected error is logged, ``unsent``)."""
        try:
            driver = self._ee_driver
            if driver is None:
                return _UNSENT
            job_class = JobClass.QUERY if driver.is_register_read(command) else JobClass.COMMAND
            queued_ns = _now_ns()
            waiter = _RegisterWaiter(
                write=write, claim_by_ns=queued_ns + round(_REGISTER_CLAIM_S * _NS_PER_S)
            )
            with self._state_lock:
                if self._register_refusal_locked(write=write) is not None:
                    return _UNSENT
                numbers = self._ee_numbers
                if numbers is None:  # no facts read yet: the present ones
                    numbers = (
                        self._stop_latches,
                        self._dashboard_connections,
                        self._streams_admitted,
                    )
                job = Job(
                    job_class,
                    command,
                    origin,
                    register=waiter,
                    queued_latch=numbers[0],
                    queued_connection=numbers[1],
                    queued_stream=numbers[2],
                )
                if not self._register_numbers_hold_locked(job, write=write):
                    return _UNSENT  # built on facts that are no longer true (ruling 134)
                if self._jobs.put(job) != "queued":
                    return _UNSENT
            return waiter.wait(
                queued_ns + round((EE_EXCHANGE_WAIT_S - _REGISTER_WAIT_MARGIN_S) * _NS_PER_S)
            )
        except Exception:  # noqa: BLE001 - the manager's thread must always get an outcome
            _log.exception(
                "a gripper exchange of robot %s failed",
                self.robot_id,
                extra={"robot_id": self.robot_id},
            )
            return _UNSENT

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
        return self.diagnostics_rows().materialised()

    def diagnostics_rows(self) -> RobotDiagnosticsRows:
        """``diagnostics_view`` with its long fields made a row at a time as they are read.

        The rings lock is held only to copy the rings' references (the feedback reader takes it
        every cycle); their entries are immutable, so each is turned into a plain mapping only
        when the export reaches it, and dropped once written (T7.12i). The motion records on
        disk are read a line at a time the same way.
        """
        with self._rings_lock:
            exchange_ring = tuple(self._exchange_ring)
            history_ring = tuple(self._history_ring)
            raw = tuple(self._raw_ring)
            status_ring = tuple(self._status_ring)
            operation_ring = tuple(self._operation_ring)
            record_ring = tuple(self._motion_records)
        store = self._record_store
        records: Rows
        if store is None:
            records = Rows(lambda: record_ring)
        else:
            # On disk plus anything newer in memory, no duplicates; memory's copy wins (it keeps
            # this run's raw *_ns values, which the exporter makes relative).
            kept = {record_key(row) for row in record_ring}
            records = Rows(
                lambda: chain(
                    (row for row in store.iter_records() if record_key(row) not in kept),
                    record_ring,
                )
            )
        common: dict[str, Any] = {
            "exchanges": Rows(lambda: exchange_ring, _exchange_json),
            "state_history": Rows(lambda: history_ring),
            "feedback_ring": raw,
            "timing": self._timing_json(),
            "status_bytes": Rows(lambda: status_ring),
            "operations": Rows(lambda: operation_ring),
            "end_effector": self._end_effector_diagnostics(),
        }
        loop = self._loop
        if loop is None:
            return RobotDiagnosticsRows(**common)
        kept_plans = self._plans.records()
        plans = [record.to_diagnostics() for record in kept_plans]
        refused = self._plans.last_refused
        if refused is not None and all(r.plan_id != refused.plan_id for r in kept_plans):
            plans.append(refused.to_diagnostics())
        return RobotDiagnosticsRows(
            **common,
            motion_tail=loop.tick_rows(),
            motion_records=records,
            motion_health=self._motion_health(loop),
            plans=tuple(plans),
        )

    def _end_effector_diagnostics(self) -> Mapping[str, Any] | None:
        """``robots/<id>/end_effector.json`` (M6 section 8.3): the manager's view, master index,
        stale indices, failure counts, whether Connect was pressed, the stored confirmation and
        the last 100 exchanges with their durations; whether its thread runs. None without an
        end effector."""
        manager = self._ee_manager
        if manager is None:
            view = self._end_effector_view
            if view is None:
                return None
            return {"view": asdict(view), "thread_running": False}
        result = dict(manager.diagnostics())
        result["thread_running"] = any(
            thread.name == f"cr3-ee-{self.robot_id}" and thread.is_alive()
            for thread in self._threads
        )
        return result

    def plan(self, plan_id: str) -> Mapping[str, Any] | None:
        """The plan ``plan_id`` as the api.md ``Plan`` in plain values, or None; never blocks.

        A plan is kept until ``PLANS_KEPT`` newer ones exist or the session is reset.
        """
        record = self._plans.get(plan_id)
        if record is None:
            return None
        return MappingProxyType(record.to_api(_now_ns()))

    def delete_plan(self, plan_id: str) -> bool:
        """``DELETE /robots/{id}/plans/{plan_id}`` (api.md; BOARD.md ruling 65).

        The plan turns ``void`` with ``other_action`` and its ``plan`` event is published; one
        still being made is cancelled (its planner's next query is refused). Returns False, and
        changes nothing, for an unknown or already void plan. Never blocks. A motion already
        started from the plan is not stopped by this; only the record changes.
        """
        now_ns = _now_ns()
        with self._state_lock:
            record = self._plans.get(plan_id)
            if record is None or record.status == "void":
                return False
            if record.status == "planning":
                request = self._plan_request
                if request is not None and request.plan_id == plan_id:
                    self._plan_request = None
                self._plan_generation += 1  # the planning thread's next query is cancelled
            self._void_plan_locked(record, "other_action", now_ns)
        self._flush_events()
        return True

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
            motion_refused=self._motion_refused,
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
        return (
            self._fresh_locked(view, now_ns)
            and control.motion is None
            and rest_reached(self._rest_since_ns, now_ns)
        )

    def _in_settle_time_locked(self) -> bool:
        """Attribution window (b) of BOARD.md ruling 59 is open (core.md 7.2 D16, 6.2).

        From the last ``ServoJ`` of a stream of ours that has ended, until the arm is at rest by
        measurement and the mode no longer says running (ruling 68 a), or the calibrated
        ``SETTLE_TIMEOUT_S`` has passed since that ``ServoJ``. Only the supervisor
        closes it (``_supervise_settle_locked``), so a settle time that runs out is judged, and
        ``not_settled`` latched, before anything else may read the window as closed.
        """
        return self._settle_from_ns is not None

    def _open_settle_window_locked(self) -> None:
        """Open window (b) for the stream that last sent a ``ServoJ``, once per stream.

        The time is the one ``_StampedSink`` took on the motion thread when that ``ServoJ`` was
        sent; reading it is one attribute read and never waits for the motion thread.
        """
        sink = self._servo_sink
        sent_ns = None if sink is None else sink.last_send_ns
        if sent_ns is None or sent_ns == self._settle_opened_for_ns:
            return
        self._settle_opened_for_ns = sent_ns
        self._settle_from_ns = sent_ns
        self._settle_after_drag = False

    def _supervise_settle_locked(self, now_ns: int) -> None:
        """One supervisor cycle of window (b) (BOARD.md rulings 59 and 68).

        While no stream of ours is active, the window closes once the arm is at rest by
        measurement (the rest rule of ruling 4, on fresh feedback) AND the robot's mode no longer
        says running (ruling 68 a). When ``SETTLE_TIMEOUT_S`` has passed since the last
        ``ServoJ`` first (ruling 68 b): an arm at rest whose mode alone still says running closes
        the window with nothing latched, and the mode is then judged as outside any window (the
        derived, unlatched state of D16; "moved" latches only on measured motion). An arm that is
        moving, or not known to be at rest because the feedback is stale or missing, is our
        fault ``not_settled``: Stop latches and the Stop sequence takes over, unless Stop is
        already latched (its sequence is then in charge). Stale feedback never closes the window
        early: it is neither at rest nor settled.
        """
        if self._control.motion is not None:
            return  # window (a): a stream of ours is active
        self._open_settle_window_locked()
        start = self._settle_from_ns
        if start is None:
            return
        at_rest = self._motionless_locked(now_ns) is True  # None (stale) is never at rest
        view = self._view
        if at_rest and view is not None and view.packet.robot_mode != _MODE_RUNNING:
            self._settle_from_ns = None  # at rest and the mode agrees: the window closes
            return
        if now_ns - start < self._settle_timeout_ns:
            return
        self._settle_from_ns = None
        timeout_s = self._times.settle_timeout_s
        if at_rest:
            # Ruling 68 (b): only the mode still says running; nothing latches, nothing faults.
            self._pending_logs.append(
                (
                    logging.INFO,
                    "the settle time ran out with the arm at rest and the mode still running",
                    {"timeout_s": timeout_s},
                )
            )
            return
        self._pending_logs.append(
            (
                logging.WARNING,
                "the arm did not settle after the motion ended (not_settled)",
                {
                    "timeout_s": timeout_s,
                    "stop_latched": self._control.stop.latched,
                    "feedback_fresh": self._fresh_locked(view, now_ns),
                },
            )
        )
        if not self._control.stop.latched:
            self._latch_locked(
                "not_settled",
                f"Stop latched: the arm was still moving {timeout_s:g} s after the motion "
                "ended (not_settled).",
                now_ns,
                client_id=None,
                fault=True,
            )

    def _inputs_locked(self, control: _ControlRecord, now_ns: int) -> StateInputs:
        view = self._view
        packet = view.packet if view is not None else None
        pending = self._pending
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
            # gripper.md 11.2: motion while drag mode is ours is the hand's, also on the views
            # between the first one showing drag mode off and the supervisor cycle that ends it.
            in_settle_time=self._in_settle_time_locked() or control.drag_ours,
            # F15 (ruling 93): a disable of ours (operator, idle timer or shutdown) is pending,
            # and the arm is at rest by measurement on fresh feedback.
            disable_ours=pending is not None and pending.operation.kind is OperationKind.DISABLE,
            at_rest=self._motionless_locked(now_ns) is True,
            drag_status=packet.drag_status if packet is not None else 0,
            # Ruling 121(a): the window opened by the end of drag mode of ours, as D16's clause
            # above (held open while drag mode is ours, ruling 121(b)), also for D12.
            drag_settle=(self._settle_after_drag and self._in_settle_time_locked())
            or control.drag_ours,
        )

    def _lost_feedback_detail(self, now_ns: int) -> dict[str, Any]:
        """F14: the ``stale_feedback`` detail when the feedback link itself was lost: the rule
        is ``silent`` (nothing more arrives), with the figures of the last view."""
        verdict = freshness(self._view, now_ns)
        return {
            "failure": "feedback_link_lost",
            "rule": SILENT if self._view is not None else verdict.rule,
            "age_ms": verdict.age_ms,
            "lag_ms": verdict.lag_ms,
            "controller_dt_ms": verdict.controller_dt_ms,
        }

    def _session_reset_locked(
        self,
        control: _ControlRecord,
        now_ns: int,
        code: Literal["link_lost", "alarm"],
        *,
        stream_cause: str | None,
        stream_detail: Mapping[str, Any] | None = None,
    ) -> _ControlRecord:
        """core.md 7.5 "session reset"; returns the new record (the caller stores it).

        The pending operation fails with ``code`` unless it is ``disable``; the latch,
        ``external_latched`` and (M6, gripper.md 11.1) ``drag_ours`` survive; the
        external-control detector starts again.

        A motion of ours that was admitted or streaming is aborted (nothing more is sent). When
        ``stream_cause`` names the event (ruling 73), Stop is latched at once with that cause as
        a fault latch (ruling 74), the record returned is then also ``self._control``, and the
        motion's record names the cause as its fault (and ``stream_detail`` as its fault
        detail, F14). ``stream_cause`` is ``None`` only for the Stop sequence's own disable
        rung, whose latch is already set.
        """
        operation = control.operation
        pending = self._pending
        if pending is not None and pending.operation.kind is not OperationKind.DISABLE:
            self._finish_operation_locked(pending, "failed", code, now_ns)
            operation = None
            # M6: a failed drag_start or drag_stop changes drag_ours or latches Stop there.
            control = replace(control, stop=self._control.stop, drag_ours=self._control.drag_ours)
        self._external.reset()
        self._recorded_speed_scaling = None
        motion = control.motion
        self._motion_reset_locked(now_ns, stream_cause, motion, stream_detail)
        reset = replace(
            control,
            session_enabled=False,
            session_epoch=control.session_epoch + 1,
            operation=operation,
            motion=None,
        )
        if stream_cause is None or motion is None:
            return reset
        self._control = reset
        words = _STREAM_END_WORDS.get(stream_cause, "the motion was ended")
        self._latch_locked(
            stream_cause,
            f"Stop latched: {words} ({stream_cause}).",
            now_ns,
            client_id=None,
            fault=True,
            detail=stream_detail,
        )
        return self._control

    def _publish_locked(self, now_ns: int) -> None:
        """Derive, apply the automatic transitions, build and swap the snapshot (core.md 4.6)."""
        previous = self._snapshot
        control = self._control
        previous_control = control
        state, reason = derive_state(self._inputs_locked(control, now_ns))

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
            # Ruling 73: a stream of ours ends with the link that was lost.
            cause = "dashboard_down" if "dashboard" in lost else "stale_feedback"
            detail = None if cause == "dashboard_down" else self._lost_feedback_detail(now_ns)
            control = self._session_reset_locked(
                control, now_ns, "link_lost", stream_cause=cause, stream_detail=detail
            )
        elif alarm:
            control = self._session_reset_locked(control, now_ns, "alarm", stream_cause="alarm")
        view = self._view
        at_rest = self._at_rest_locked(view, control, now_ns)
        if control is not previous_control:
            # A reset (and, ruling 73, the latch it may set) changed the record.
            self._control = control
            state, reason = derive_state(self._inputs_locked(control, now_ns))

        jog_caps = self._jog_caps_view(view)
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
            or control_view.jog_caps_deg_s != jog_caps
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
                heartbeat_timeout_ms=self._times.heartbeat_timeout_ms,
                jog_caps_deg_s=jog_caps,
                tool_reach_mm=self._tool_reach_mm(),
                calibration_applied=self._calibration_source != PROVISIONAL,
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
        # Ruling 167(c): Stop sends StopDrag() for drag mode not ours only with ``drag``.
        return state_message(
            state, reason, link_text=link_text, detail=detail, stop_ends_drag=self._drag
        )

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

    def _guard_facts_locked(
        self, now_ns: int, params: Mapping[str, Any], kind: CommandKind | None = None
    ) -> GuardFacts:
        """The guard facts; the session layer's facts travel in ``params`` (M4 section 7.1).

        ``gate_ready`` is the readiness gate of motion.md 7 at admission (every row, R8
        included); it is evaluated only for the commands that start a motion.
        """
        view = self._view
        control = self._control
        gate_ready = False
        if kind in (CommandKind.JOG_START, CommandKind.RUN_PLAN):
            gate = self._gate_inputs_locked(now_ns)
            gate_ready = gate is not None and check_gate(gate, starting=True).ready
        # M6 section 8.3: G10 from the manager's view's ``comms``, G11 from its ``homed``.
        manager = self._ee_manager
        ee_view = manager.view() if manager is not None else None
        stop_at_rest = control.stop.phase is StopPhase.AT_REST
        disable_outstanding = False
        if kind is CommandKind.CLEAR_STOP:
            # Guard G2 (rulings 114(a), 127 and 143(a)): a fault's reset still owed, a Stop
            # command of the current latch queued or claimed with its exchange not ended, the
            # operation's command the latch interrupted not yet settled, or the sequence's
            # DisableRobot() outstanding.
            stop_at_rest = (
                stop_at_rest
                and not self._reset_owed_locked()
                and not self._stop_claimed_locked()
                and not self._stop_queued_locked()
                and not self._interrupted_command_unsettled_locked(now_ns)
                and not self._disable_outstanding_locked(now_ns)
                # Ruling 134: drag mode on under the latch is acted on before Stop clears.
                and not self._drag_restart_due_locked(now_ns)
            )
        elif kind in (CommandKind.DISABLE, CommandKind.AUTO_DISABLE):
            # Guard G4 in LATCH (ruling 127(g)): the sequence's DisableRobot() outstanding; and
            # in every state (ruling 141(d)), so also in ERR and EXT.
            disable_outstanding = self._disable_outstanding_locked(now_ns)
            stop_at_rest = stop_at_rest and not disable_outstanding
        elif kind in (CommandKind.ENABLE, CommandKind.POWER_ON):
            # Guard G3 and the power_on row under a latched Stop (ruling 141(c)): an Enable must
            # not undo the disable rung. The sequence at rest, no DisableRobot() of it
            # outstanding and no restart due (ruling 134; the fact of G2, ruling 137(i)).
            stop_at_rest = (
                stop_at_rest
                and not self._disable_outstanding_locked(now_ns)
                and not self._drag_restart_due_locked(now_ns)
            )
        operation_pending = self._pending is not None
        if kind in (CommandKind.ENABLE, CommandKind.POWER_ON) and ee_view is not None:
            # Ruling 130(b): a Connect gripper in progress answers ``busy`` (step 3 of core.md
            # 7.3), as a pending operation does: an exchange of its open procedure that times
            # out drops the dashboard link and would cost the session just enabled.
            operation_pending = operation_pending or ee_view.connecting
        return GuardFacts(
            dashboard_up=self._links["dashboard"].state is LinkState.UP,
            feedback_fresh=self._fresh_locked(view, now_ns),
            at_rest=self._at_rest_locked(view, control, now_ns),
            enable_status=view.packet.enable_status if view is not None else 0,
            stop_latched=control.stop.latched,
            stop_at_rest=stop_at_rest,
            disable_outstanding=disable_outstanding,
            external_latched=control.external_latched,
            operation_pending=operation_pending,
            limits_configured=self._robot.joint_limits_deg is not None,
            gate_ready=gate_ready,
            command_late=params.get("late") is True,
            confirmation_ok=params.get("confirmation_ok") is True,
            plan_ok=params.get("plan_ok") is True,
            has_end_effector=self._end_effector is not None,
            end_effector_ok=ee_view is not None and ee_view.comms == "ok",
            gripper_homed=ee_view is not None and ee_view.homed is True,
        )

    def _publish(self) -> None:
        with self._state_lock:
            self._publish_locked(_now_ns())
        self._flush_events()

    def _flush_events(self) -> None:
        """Hand queued events to the bus in order, then the queued log lines (motion.md 18);
        never waits for another thread."""
        logs = self._pending_logs
        while logs:
            try:
                level, text, data = logs.popleft()
            except IndexError:
                break
            _motion_log.log(level, "%s", text, extra={"robot_id": self.robot_id, "data": data})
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
        return rest_reached(self._rest_since_ns, now_ns)

    def _stop_inputs_locked(self, control: _ControlRecord, now_ns: int) -> StopInputs:
        """The Stop sequencer's inputs (motion.md 12). ``drag_ours`` is true when drag mode of
        ours is on, or the newest view shows drag mode and ``drag`` is granted, so that
        ``StopDrag()`` is sent for both; ``motionless`` is false while a ``StopDrag()`` of the
        current latch has been issued and fresh feedback still shows drag mode on an arm that
        reads enabled (gripper.md 11.4, M6 section 8.2; ruling 141(b): a disabled arm is on its
        brakes, and a drag flag that stays on would otherwise hold the sequence for ever)."""
        view = self._view
        drag_on = view is not None and view.packet.drag_status == 1
        motionless = self._motionless_locked(now_ns)
        if (
            motionless is True
            and drag_on
            and view is not None
            and view.packet.enable_status == 1
            and self._stop_drag_latch == self._stop_latches
        ):
            motionless = False
        return StopInputs(
            now_ns=now_ns,
            stream_active=control.motion is not None,
            motionless=motionless,
            drag_ours=self._drag_sup.ours or (self._drag and drag_on),
        )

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

    def _queue_stop_job_locked(self, command: str) -> tuple[JobPutResult, int] | None:
        """A ``STOP`` job at the tail of the robot's one Stop queue, in the order of issue,
        with one connection or two (core.md 4.4, BOARD.md ruling 127); both workers are woken
        and the first that may claims it.

        Queued whenever ``power`` is granted, also while the dashboard link is known to be down
        (BOARD.md ruling 85): whether it is still written at the reconnect is decided there
        (rulings 8 and 19: dropped once the sequence is at rest, except a fault's reset that is
        still owed, ruling 114(a)), and again in the claim (ruling 86). Without ``power``
        nothing is queued.

        Returns what the put did and the order of issue (``stop_seq``) of the job that carries
        the command: the new job's, or, when it merged into an equal pending job of the same
        latch, that job's (BOARD.md ruling 141(a) and (d)); None without ``power``.
        """
        if not self._power:
            return None
        self._stop_issued += 1
        job = Job(
            JobClass.STOP,
            command,
            "server",
            stop_latch=self._stop_latches,
            stop_seq=self._stop_issued,
        )
        result = self._jobs.put(job)
        seq = job.stop_seq
        if result == "merged":
            seq = next((other.stop_seq for other in self._jobs.pending() if other == job), seq)
        self._wake_stop_workers()
        return result, seq

    def _carry_out_stop_locked(
        self, actions: tuple[StopAction, ...], now_ns: int, *, abort_cause: str | None = None
    ) -> None:
        """Carry out the Stop sequencer's actions (motion.md 12).

        ``abort_cause`` is the cause of a fault latch (ruling 74), whose ``ABORT_STREAM`` comes
        with the latch: the aborted motion's record names it as its fault. ``None`` for the
        escalation of the operator's Stop. The ``ResetRobot()`` queued for a fault (a fault latch,
        or a fault during an operator's planned stop, ruling 84) is owed until it has been
        written (ruling 114(a)); without ``power`` nothing is queued and nothing is owed.

        Called every supervisor cycle (20 ms) while latched (``_advance_stop_locked``), so the
        record of an outstanding ``DisableRobot()`` (core.md 7.3) is checked against the newest
        view each cycle: a view that shows the arm disabled ends it even when the arm is
        enabled again before any guard looks.
        """
        if self._disable_outstanding is not None:
            self._disable_outstanding_locked(now_ns)
        for action in actions:
            if action is StopAction.SEND_RESET:
                self._queue_stop_job_locked(reset_robot_command())
                if abort_cause is not None and self._power:
                    # Ruling 114(a): a fault's reset is owed until it has been written.
                    self._reset_owed_latch = self._stop_latches
            elif action is StopAction.SEND_DISABLE:
                # The disable rung is also a session reset (motion.md 12); the latch is set.
                self._control = self._session_reset_locked(
                    self._control, now_ns, "link_lost", stream_cause=None
                )
                queued = self._queue_stop_job_locked(disable_robot_command())
                record = self._disable_outstanding
                if queued is not None and not (
                    queued[0] == "merged"
                    and record is not None
                    and record.latch == self._stop_latches
                ):
                    # core.md 7.3 (ruling 127(g)): outstanding from its queueing. Ruling 141(a):
                    # a job that merged into a pending one keeps the record there is (the
                    # pending job may have been written already, and its claim times count).
                    self._disable_outstanding = _OutstandingDisable(latch=self._stop_latches)
            elif action is StopAction.ABORT_STREAM:
                # Rung 2 (motion.md 12): the stream ends at once; nothing more is sent.
                self._abort_stream_locked(abort_cause, self._control.motion)
            elif action is StopAction.SEND_STOP_DRAG:
                # gripper.md 11.4: a STOP job under the rules of every Stop command (rulings 85,
                # 86, 104(b)); the sequencer returns it before a fault latch's reset, so both go
                # to the same queue in that order.
                queued = self._queue_stop_job_locked(stop_drag_command())
                if queued is not None:
                    self._stop_drag_latch = self._stop_latches
                    # Rulings 134 and 141(d): its place in the order of issue, not a time.
                    self._stop_drag_issued = (self._stop_latches, queued[1])

    def _advance_stop_locked(self, now_ns: int) -> None:
        """One supervisor cycle of the Stop sequence."""
        sequencer = self._stop_sequencer
        before = sequencer.status
        if not before.latched:
            return
        actions = sequencer.advance(self._stop_inputs_locked(self._control, now_ns))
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
                {
                    "what": what,
                    "phase": after.phase,
                    "cause": after.cause,
                    "client_id": None,
                    "fault": None,
                    "stale_feedback": None,
                },
            )
        self._supervise_drag_under_stop_locked(now_ns)

    def _drag_on_under_stop_locked(self, now_ns: int, *, answered: bool) -> bool:
        """BOARD.md rulings 134 and 137(b): under a latched Stop, on a robot with ``drag``
        granted, a fresh view of an arm that reads enabled shows drag mode on, received after the
        latch's last ``StopDrag()`` was answered or dropped unwritten (``answered``: what decides
        the one more ``StopDrag()`` while the sequence is in progress, ruling 135(a)), or after
        its exchange ended in any way or it was dropped (not ``answered``: what decides the
        restart from rest and Clear Stop's guard); or after the latch when it has sent none.
        False while the last ``StopDrag()`` is still queued, or claimed with its exchange
        open.

        After a ``StopDrag()``, "after" means a view the robot SENT after that end
        (``sent_after``, ruling 179(b)): a packet sampled before the ``StopDrag()`` took effect,
        received after its reply, still shows drag mode on and would spend a restart on an arm
        whose drag mode has ended. After the latch, receipt is enough: a latch that sent no
        ``StopDrag()`` decided so on a view received before it that did not show drag mode on,
        and every view received later was sent later in the same stream."""
        if not (self._control.stop.latched and self._drag and self._power):
            return False
        view = self._view
        if (
            view is None
            or view.packet.drag_status != 1
            or view.packet.enable_status != 1
            or not self._fresh_locked(view, now_ns)
        ):
            return False
        latch = self._stop_latches
        issued = self._stop_drag_issued
        if issued is None or issued[0] != latch:
            since = self._latch_ns
            return since is not None and view.t_rx_ns > since
        settled = self._stop_drag_settled if answered else self._stop_drag_ended
        # Ruling 141(d), FS-N2: the last one issued has ended when an end is recorded for it or a
        # later one, by the order of issue.
        if settled is None or settled[0] != latch or settled[1] < issued[1]:
            return False
        return sent_after(view, settled[2])

    def _drag_restart_due_locked(self, now_ns: int) -> bool:
        """Clear Stop's guard G2 for drag mode (rulings 134 and 137(i)): under the latched Stop,
        on a robot with ``drag`` granted, the newest fresh view shows drag mode on with the arm
        reading enabled, whatever the state of the latch's ``StopDrag()`` (queued, claimed,
        answered or not), until the dashboard has given up on it for this latch. When to send
        one more ``StopDrag()`` or to restart is decided apart (``_drag_on_under_stop_locked``,
        ruling 137(b)); a view from just before an answer must still hold Clear Stop back."""
        record = self._drag_under_stop
        if record is not None and record.latch == self._stop_latches and record.given_up:
            return False
        if not (self._control.stop.latched and self._drag and self._power):
            return False
        view = self._view
        return (
            view is not None
            and view.packet.drag_status == 1
            and view.packet.enable_status == 1
            and self._fresh_locked(view, now_ns)
        )

    def _supervise_drag_under_stop_locked(self, now_ns: int) -> None:
        """BOARD.md rulings 130(f) and 134, one supervisor cycle after the Stop sequence's own
        step: drag mode on under the latched Stop (``_drag_on_under_stop_locked``) is never left
        alone. While the sequence is in progress, ``StopDrag()`` is queued once more, once per
        run of the sequence; the escalation goes on as it does (drag mode on is not motionless).
        At rest, the sequence of the same latch is started again from its first rung
        (``StopSequencer.restart``: same number, cause and origin; ``StopDrag()`` first, then
        ``ResetRobot()`` and ``DisableRobot()`` at the usual times), at most three times per
        latch, with a ``warning`` notice; seen on again after the third has come to rest, an
        ``error`` notice ``drag_on_under_stop`` and nothing more is sent for the latch.

        Ruling 137(b): in progress, only after the last ``StopDrag()`` was answered (or dropped
        unwritten): after one that was not answered nothing more is sent and the escalation
        ends in the disable. At rest, after the last one ended in any way (or was dropped)."""
        sequencer = self._stop_sequencer
        in_progress = sequencer.status.phase != StopPhase.AT_REST.value
        if not self._drag_on_under_stop_locked(now_ns, answered=in_progress):
            return
        latch = self._stop_latches
        record = self._drag_under_stop
        if record is None or record.latch != latch:
            record = _DragUnderStop(latch=latch)
            self._drag_under_stop = record
        if record.given_up:
            return
        if in_progress:
            if record.reissued:
                return
            record.reissued = True
            self._pending_logs.append(
                (
                    logging.WARNING,
                    (
                        "drag mode was on under Stop after the sequence's StopDrag(); "
                        "StopDrag() is sent once more"
                    ),
                    {"latch": latch},
                )
            )
            self._carry_out_stop_locked((StopAction.SEND_STOP_DRAG,), now_ns)
            return
        if record.restarts >= _DRAG_RESTARTS_MAX:
            record.given_up = True
            self._pending_logs.append(
                (
                    logging.ERROR,
                    "drag mode is on under Stop and could not be ended",
                    {"latch": latch},
                )
            )
            self._event("notice", "error", _DRAG_ON_UNDER_STOP_TEXT, {"code": "drag_on_under_stop"})
            return
        record.restarts += 1
        record.reissued = False
        actions = sequencer.restart(now_ns)
        self._sync_stop_view_locked()
        # Ruling 137(e), RR-A-N1: a change of phase (at rest to the first rung) publishes a
        # ``stop`` event like every other (motion.md 12): ``escalated``, the one of the event's
        # values that is true here (the latch is the same one, so not ``latched``).
        status = sequencer.status
        self._event(
            "stop",
            "warning",
            f"Drag mode came on while Stop was set; Stop escalated to {status.phase}.",
            {
                "what": "escalated",
                "phase": status.phase,
                "cause": status.cause,
                "client_id": None,
                "fault": None,
                "stale_feedback": None,
            },
        )
        self._event("notice", "warning", _DRAG_RESTART_TEXT, {"code": "stop_sequence_restarted"})
        self._carry_out_stop_locked(actions, now_ns)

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
        """Queue an operation's commands as ``COMMAND`` jobs, with the Stop latch number of now
        (ruling 130(f)); False if the queue is full."""
        operation_id = pending.operation.operation_id
        for name in names:
            text = self._operation_commands[name.lower()]
            job = Job(
                JobClass.COMMAND,
                text,
                pending.exchange_origin,
                operation_id,
                queued_latch=self._stop_latches,
            )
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
        if pending.origin == "idle_timer" and outcome == "succeeded":
            # BOARD.md follow-up F4: the notice is given when the disable has succeeded, once
            # per period of absence.
            fired_for = self._idle_fired_for_ns
            if fired_for is not None and self._idle_notice_for_ns != fired_for:
                self._idle_notice_for_ns = fired_for
                minutes = self._idle_disable_ns / _NS_PER_S / 60.0
                self._event(
                    "notice",
                    "warning",
                    f"No browser has been connected for {minutes:g} minutes. "
                    "The arm has been disabled.",
                    {"code": "idle_disable"},
                )
        if outcome == "failed" and operation.kind is OperationKind.DRAG_START:
            # gripper.md 11.1: ours stays only if the newest view shows drag mode on.
            view = self._view
            self._drag_sup.start_failed(view.packet.drag_status if view is not None else None)
            self._sync_drag_ours_locked()
        elif (
            outcome == "failed"
            and operation.kind is OperationKind.DRAG_STOP
            and not self._stop_sequencer.status.latched
        ):
            # gripper.md 11.1: whoever asked for it; a Stop already latched keeps its cause.
            self._latch_locked(
                "drag_stop_failed", _DRAG_STOP_FAILED_TEXT, now_ns, client_id=None, fault=False
            )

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
                in_settle_time=self._in_settle_time_locked(),
                explaining_operation=None if pending is None else pending.operation.kind,
                stop_in_progress=control.stop.latched
                and control.stop.phase is not StopPhase.AT_REST,
                at_rest=self._motionless_locked(now_ns) is True,  # ruling 68 (c)
            )
        )
        if reason is None:
            return
        latched = _LATCHED_REASON.get(reason, reason)
        # A planned stop of any stream (none before M5), a session reset, and the latch.
        # Ruling 73: a stream of ours ended by something done elsewhere is a gate failure.
        control = self._session_reset_locked(
            control, now_ns, "link_lost", stream_cause="gate_failed"
        )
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
        """Submit ``auto_disable`` (origin ``idle_timer``). The notice is published when that
        disable succeeds, once per attendance time (BOARD.md follow-up F4). A failed idle
        disable, whatever its code, clears ``_idle_fired_for_ns`` so the timer starts a new one
        while its condition holds, no sooner than ``IDLE_RETRY_AFTER_S`` after the failure
        (BOARD.md, rulings 17 and 26)."""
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

    # ------------------------------------------------------------------ Phase 3: admission

    def _gate_inputs_locked(self, now_ns: int) -> GateInputs | None:
        """The facts of the readiness gate (motion.md 7) at admission; None without a view."""
        view = self._view
        if view is None:
            return None
        packet = view.packet
        control = self._control
        links = self._links
        client = self._motion_client
        return GateInputs(
            links_up=links["dashboard"].state is LinkState.UP
            and links["feedback"].state is LinkState.UP,
            session_ok=control.session_enabled,
            robot_type_ok=packet.robot_type == self._spec.robot_type,
            enable_status=packet.enable_status,
            error_status=packet.error_status,
            robot_mode=packet.robot_mode,
            run_queued_cmd=packet.run_queued_cmd,
            motion_link_up=links["motion"].state is LinkState.UP
            and client is not None
            and client.is_connected,
            stop_latched=control.stop.latched,
            fresh=self._fresh_locked(view, now_ns),
            drag_status=packet.drag_status,
        )

    def _plan_capability_locked(
        self, kind: CommandKind, params: Mapping[str, Any]
    ) -> Capability | None:
        """For ``run_plan``: the capability of the plan it names (``step`` or ``goto``).

        A plan this core does not know (never made, forgotten at a reset) is taken as a step, so
        that its refusal is ``plan_void``. A go-to plan can only have been made with ``goto``
        granted and implemented, so its run is checked against ``goto`` (phase 4).
        """
        if kind is not CommandKind.RUN_PLAN:
            return None
        plan_id = params.get("plan_id")
        record = self._plans.get(plan_id) if isinstance(plan_id, str) else None
        if record is None or record.kind == "cartesian_step":
            return Capability.STEP
        return Capability.GOTO

    def _lever_mm(self, packet: FeedbackPacket) -> tuple[float, float, float, float, float, float]:
        """motion.md 9.1: the lever arms with the active tool frame and the end effector's reach.

        Raises ``ValueError`` for a tool frame that is not finite.
        """
        tool = packet.tool_frame
        offset = math.sqrt(tool[0] * tool[0] + tool[1] * tool[1] + tool[2] * tool[2])
        end_effector = self._robot.end_effector
        reach = end_effector.reach_mm if end_effector is not None else 0.0
        return lever_arms_mm(self._spec.lever_base_mm, tool_offset_mm=offset, reach_mm=reach)

    def _tool_reach_mm(self) -> float:
        end_effector = self._robot.end_effector
        return float(end_effector.reach_mm) if end_effector is not None else 0.0

    def _jog_caps_view(
        self, view: FeedbackView | None
    ) -> tuple[float, float, float, float, float, float] | None:
        """The per-joint jog caps at the latest packet's tool frame, for the page (ruling 71)."""
        if view is None:
            return None
        try:
            return jog_caps_deg_s(
                self._joint_cap_deg_s, self._tool_cap_mm_s, self._lever_mm(view.packet)
            )
        except ValueError:
            return None

    def _heartbeat_locked(self, params: Mapping[str, Any]) -> None:
        """``motion_heartbeat``: hands the active motion its effective time (session.md 6)."""
        motion = self._control.motion
        motion_id = params.get("motion_id")
        effective = params.get("effective_ns")
        if self._loop is None or motion is None or motion_id != motion.motion_id:
            return
        if _is_int(effective):
            self._loop.heartbeat(motion.motion_id, effective)

    def _motion_stop_locked(self, params: Mapping[str, Any]) -> None:
        """``motion_stop``: the planned stop of the active motion it names (motion.md 6).

        A page's release (reason ``released``) may carry ``release_reason``, the page's reason
        for letting go, validated by the API (rulings 99, 103(c)); the first one given for the
        motion is kept and recorded when the motion ends ``released``.
        """
        motion = self._control.motion
        if self._loop is None or motion is None or params.get("motion_id") != motion.motion_id:
            return
        reason = params.get("reason")
        if reason not in _MOTION_STOP_REASONS:
            reason = "released"
        release_reason = params.get("release_reason")
        if (
            reason == "released"
            and isinstance(release_reason, str)
            and 0 < len(release_reason) <= _RELEASE_REASON_MAX_CHARS
            and release_reason.isascii()
            and (self._release_reason is None or self._release_reason[0] != motion.motion_id)
        ):
            self._release_reason = (motion.motion_id, release_reason)
        self._loop.end(motion.motion_id, str(reason))

    def _jog_start_locked(self, command: Command, now_ns: int) -> _Admission:
        """``jog_start`` after the table and guards (motion.md 6): ``at_limit``, then start."""
        loop = self._loop
        limits = self._joint_limits
        view = self._view
        if loop is None or limits is None or view is None:
            return _Admission(False, "not_implemented")
        params = command.params
        motion_id = params.get("motion_id")
        joint = params.get("joint")
        direction = params.get("direction")
        effective = params.get("effective_ns")
        if (
            not isinstance(motion_id, str)
            or not motion_id
            or not _is_int(joint)
            or not 1 <= joint <= 6
            or not _is_int(direction)
            or direction not in (1, -1)
            or not _is_int(effective)
        ):
            return _Admission(False, "invalid_request")
        packet = view.packet
        if jog_goal(limits, joint - 1, direction, packet.q_actual_deg[joint - 1]) is None:
            return _Admission(False, "at_limit", data={"joint": joint})
        try:
            lever = self._lever_mm(packet)
            caps = jog_caps_deg_s(self._joint_cap_deg_s, self._tool_cap_mm_s, lever)
        except ValueError:
            return _Admission(False, "not_ready")
        request = MotionRequest(
            motion_id=motion_id,
            kind="joint_jog",
            owner_client_id=command.client_id or "",
            hold=True,
            effective_ns=effective,
            speed_fraction=self._control.speed_fraction,
            joint_caps_deg_s=caps,
            tool_cap_mm_s=self._tool_cap_mm_s,
            jog=(joint - 1, direction),
            planned=None,
        )
        self._start_motion_locked(request, None, now_ns)
        return _Admission(True, data={"motion_id": motion_id})

    def _start_motion_locked(
        self, request: MotionRequest, plan_id: str | None, now_ns: int
    ) -> None:
        """An admitted motion: the snapshot shows it at once; the loop starts it next tick."""
        loop = self._loop
        assert loop is not None
        self._motion_epoch = self._control.session_epoch
        self._motion_admitted_ns = now_ns
        self._streams_admitted += 1  # ruling 130(c): the end-effector manager's fact
        self._motion_plan = None if plan_id is None else (request.motion_id, plan_id)
        self._control = replace(
            self._control,
            motion=MotionView(
                motion_id=request.motion_id,
                kind=request.kind,
                status="running",
                owner_client_id=request.owner_client_id,
            ),
        )
        self._event(
            "motion",
            "info",
            f"Motion started ({request.kind.replace('_', ' ')}).",
            {
                "motion_id": request.motion_id,
                "motion_kind": request.kind,
                "what": "started",
                "end_reason": None,
                "release_reason": None,
                "client_id": request.owner_client_id,
                "stale_feedback": None,
                "arrival_error_deg": None,
            },
        )
        jog = request.jog
        self._pending_logs.append(
            (
                logging.INFO,
                f"motion {request.motion_id} started: {request.kind}",
                {
                    "motion_id": request.motion_id,
                    "kind": request.kind,
                    "joint": None if jog is None else jog[0] + 1,
                    "direction": None if jog is None else jog[1],
                    "plan_id": plan_id,
                    "speed_fraction": request.speed_fraction,
                    "joint_caps_deg_s": list(request.joint_caps_deg_s),
                    "t_ns": now_ns,
                },
            )
        )
        if self._servo_sink is not None:
            # Ruling 83: the fence set before a ResetRobot() is lifted by the next admitted
            # stream, before the loop can take its start.
            self._servo_sink.lift_fence()
        loop.start(request)

    def _plan_step_locked(self, command: Command, now_ns: int) -> _Admission:
        """``plan_step`` (motion.md 13, 14.3): take the view, record the plan, wake the planner.

        A plan still being made is cancelled (``refused``, ``cancelled``).
        """
        view = self._view
        if self._loop is None or self._joint_limits is None or view is None:
            return _Admission(False, "not_implemented")
        params = command.params
        plan_id = params.get("plan_id")
        frame = params.get("frame")
        axis = params.get("axis")
        direction = params.get("direction")
        step = params.get("step")
        rotation = axis in _STEP_ROTATION_AXES
        bound = STEP_MAX_DEG if rotation else STEP_MAX_MM
        if (
            not isinstance(plan_id, str)
            or not plan_id
            or self._plans.get(plan_id) is not None
            or frame not in _STEP_FRAMES
            or not (rotation or axis in _STEP_LINEAR_AXES)
            or not _is_int(direction)
            or direction not in (1, -1)
            or isinstance(step, bool)
            or not isinstance(step, int | float)
            or not math.isfinite(step)
            or not 0.0 < step <= bound
        ):
            return _Admission(False, "invalid_request")
        packet = view.packet
        try:
            start = PlanStart(
                joints_deg=packet.q_actual_deg,
                pose=packet.tool_vector_actual,
                user_index=packet.user_index,
                tool_index=packet.tool_index,
                user_frame=packet.user_frame,
                tool_frame=packet.tool_frame,
            )
            lever = self._lever_mm(packet)
        except ValueError:
            return _Admission(False, "not_ready")
        client_id = params.get("client_id")
        if not isinstance(client_id, str):
            client_id = command.client_id
        self._cancel_planning_locked(now_ns)
        epoch = self._control.session_epoch
        record = PlanRecord(
            plan_id=plan_id,
            robot_id=self.robot_id,
            kind="cartesian_step",
            request=MappingProxyType(
                {
                    "kind": "cartesian_step",
                    "frame": frame,
                    "axis": axis,
                    "direction": direction,
                    "step": step,
                }
            ),
            status="planning",
            run_mode="click",
            progress=0.0,
            client_id=client_id,
            epoch=epoch,
            created_ns=now_ns,
            tool_index=start.tool_index,
            tool_frame=tuple(start.tool_frame),
        )
        self._put_plan_locked(record, now_ns)
        self._plan_request = _PlanJob(
            plan_id=plan_id,
            generation=self._plan_generation,
            epoch=epoch,
            start=start,
            frame=str(frame),
            axis=str(axis),
            direction=direction,
            step=float(step),
            lever_mm=lever,
        )
        self._plan_wake.set()
        return _Admission(True, data={"plan_id": plan_id})

    def _cancel_planning_locked(self, now_ns: int) -> None:
        """A new plan request: a plan still being made is refused ``cancelled``, and the
        planning thread's next query for it is cancelled (motion.md 13)."""
        for record in self._plans.records():
            if record.status == "planning":
                self._refuse_plan_locked(
                    record,
                    {
                        "code": "cancelled",
                        "message": "Planning was cancelled by a newer request.",
                        "sample_index": None,
                        "joint": None,
                        "pose": None,
                    },
                    now_ns,
                )
        self._plan_generation += 1

    def _plan_goto_locked(self, command: Command, now_ns: int) -> _Admission:
        """``plan_goto`` (motion.md 13.3, 14.4; M6 section 8.1), the sibling of ``plan_step``:
        validate the parameters, take the view, build the ``PointTarget``, record the plan and
        wake the planner. A plan still being made is cancelled (``refused``, ``cancelled``).

        The point's fields arrive in ``params`` (the caller read them from the points store);
        the core never reads the points file.
        """
        view = self._view
        if self._loop is None or self._joint_limits is None or view is None:
            return _Admission(False, "not_implemented")
        params = command.params
        plan_id = params.get("plan_id")
        path = params.get("path")
        point_id = params.get("point_id")
        revision = params.get("point_revision")
        point = params.get("point")
        if (
            not isinstance(plan_id, str)
            or not plan_id
            or self._plans.get(plan_id) is not None
            or path not in ("joint", "linear")
            or not isinstance(point_id, str)
            or not point_id
            or not _is_int(revision)
            or revision < 1
            or not isinstance(point, Mapping)
        ):
            return _Admission(False, "invalid_request")
        try:
            target = PointTarget(
                joints_deg=point["joints_deg"],
                pose=point["pose"],
                user_index=point["user_index"],
                tool_index=point["tool_index"],
                user_frame=point["user_frame"],
                tool_frame=point["tool_frame"],
            )
        except KeyError, TypeError, ValueError:
            return _Admission(False, "invalid_request")
        packet = view.packet
        try:
            start = PlanStart(
                joints_deg=packet.q_actual_deg,
                pose=packet.tool_vector_actual,
                user_index=packet.user_index,
                tool_index=packet.tool_index,
                user_frame=packet.user_frame,
                tool_frame=packet.tool_frame,
            )
            lever = self._lever_mm(packet)
        except ValueError:
            return _Admission(False, "not_ready")
        client_id = params.get("client_id")
        if not isinstance(client_id, str):
            client_id = command.client_id
        self._cancel_planning_locked(now_ns)
        epoch = self._control.session_epoch
        record = PlanRecord(
            plan_id=plan_id,
            robot_id=self.robot_id,
            kind="goto_joint" if path == "joint" else "goto_linear",
            request=MappingProxyType({"kind": "goto_point", "point_id": point_id, "path": path}),
            status="planning",
            run_mode="hold",
            progress=0.0,
            client_id=client_id,
            epoch=epoch,
            created_ns=now_ns,
            tool_index=start.tool_index,
            tool_frame=tuple(start.tool_frame),
            point_id=point_id,
            point_revision=revision,
        )
        self._put_plan_locked(record, now_ns)
        self._plan_request = _PlanJob(
            plan_id=plan_id,
            generation=self._plan_generation,
            epoch=epoch,
            start=start,
            lever_mm=lever,
            point=target,
            path="joint" if path == "joint" else "linear",
        )
        self._plan_wake.set()
        return _Admission(True, data={"plan_id": plan_id})

    def _save_point_locked(self, now_ns: int) -> _Admission:
        """``save_point`` after the table and guard G9 (core.md 7.4; M6 section 8.1): the
        admitted view's joints, pose, frame indices and frame definitions, as plain values (the
        ``PointCapture`` of ``backend.core.points``). The caller writes the file."""
        view = self._view
        if view is None or not self._fresh_locked(view, now_ns):
            return _Admission(False, "feedback_not_fresh")  # G9 has passed; never reached
        packet = view.packet
        return _Admission(
            True,
            data={
                "joints_deg": list(packet.q_actual_deg),
                "pose": list(packet.tool_vector_actual),
                "user_index": packet.user_index,
                "tool_index": packet.tool_index,
                "user_frame": list(packet.user_frame),
                "tool_frame": list(packet.tool_frame),
            },
        )

    def _run_plan_locked(self, command: Command, now_ns: int) -> _Admission:
        """``run_plan`` after the table and guards (motion.md 6): the plan's own checks, then
        the start. Refusals are ``plan_void`` with a session.md 7 reason in ``data``."""
        loop = self._loop
        view = self._view
        limits = self._joint_limits  # the loop's own limits (it was built with them)
        if loop is None or view is None or limits is None:
            return _Admission(False, "not_implemented")
        params = command.params
        motion_id = params.get("motion_id")
        plan_id = params.get("plan_id")
        effective = params.get("effective_ns")
        if (
            not isinstance(motion_id, str)
            or not motion_id
            or not isinstance(plan_id, str)
            or not _is_int(effective)
        ):
            return _Admission(False, "invalid_request")
        record = self._plans.get(plan_id)
        if record is None:
            return _plan_void("unknown")
        if record.status in ("running", "done"):
            return _plan_void("used")
        if record.status == "void":
            return _plan_void(record.void_reason or "unknown")
        planned = record.planned
        if record.status != "ready" or planned is None:
            return _plan_void("unknown")
        reason: str | None = None
        if record.expired(now_ns):
            reason = "expired"
        elif record.epoch != self._control.session_epoch:
            reason = "session_reset"
        else:
            packet = view.packet
            # Rulings 122(b) and 125(b): the loop's own first-tick rule, on the same two values.
            if plan_start_refusal(limits, planned.path.samples[0], packet.q_actual_deg) is not None:
                reason = "arm_moved"
            elif not record.tool_matches(
                packet.tool_index, tuple(float(v) for v in packet.tool_frame)
            ):
                reason = "tool_changed"  # ruling 92 (A14)
            elif (
                record.used_convention is not None
                and self._verifier.convention != record.used_convention
            ):
                reason = "other_action"
        if reason is not None:
            self._void_plan_locked(record, reason, now_ns)
            return _plan_void(reason)
        cap = self._joint_cap_deg_s
        request = MotionRequest(
            motion_id=motion_id,
            kind=record.kind,
            owner_client_id=command.client_id or "",
            hold=record.run_mode == "hold",
            effective_ns=effective,
            speed_fraction=self._control.speed_fraction,
            joint_caps_deg_s=(cap, cap, cap, cap, cap, cap),
            tool_cap_mm_s=self._tool_cap_mm_s,
            jog=None,
            planned=planned,
        )
        self._put_plan_locked(record.with_status("running", motion_id=motion_id), now_ns)
        self._start_motion_locked(request, plan_id, now_ns)
        return _Admission(True, data={"motion_id": motion_id})

    # ------------------------------------------------------------------ Phase 3: plan records

    def _plan_event_locked(self, record: PlanRecord, now_ns: int) -> None:
        """One ``plan`` event (api.md 7) carrying the plan."""
        level: EventLevel = "info"
        message = f"Plan {record.status}."
        if record.status == "refused" and record.refusal is not None:
            level = "warning"
            message = f"Plan refused: {record.refusal.get('message')}"
        elif record.status == "void":
            message = f"Plan void ({record.void_reason})."
        elif record.status == "planning" and record.progress > 0.0:
            message = f"Planning: {100.0 * record.progress:.0f} %."
        self._event("plan", level, _ascii(message), {"plan": record.to_api(now_ns)})

    def _put_plan_locked(self, record: PlanRecord, now_ns: int, *, event: bool = True) -> None:
        self._plans.put(record)
        if event:
            self._plan_event_locked(record, now_ns)

    def _void_plan_locked(self, record: PlanRecord, reason: str, now_ns: int) -> None:
        self._put_plan_locked(record.with_status("void", void_reason=reason, planned=None), now_ns)

    def _refuse_plan_locked(
        self, record: PlanRecord, refusal: Mapping[str, Any], now_ns: int
    ) -> None:
        self._put_plan_locked(
            record.with_status("refused", refusal=MappingProxyType(dict(refusal))), now_ns
        )

    # ------------------------------------------------------------------ Phase 3: supervision

    def _abort_stream_locked(
        self,
        cause: str | None,
        motion: MotionView | None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """End the stream at the loop's next tick, sending nothing more (``MotionLoop.abort``).

        With ``cause``, the core ended ``motion`` for that event (ruling 73): unless an earlier
        abort already named a cause for the same motion, its record will carry ``cause`` as its
        fault, and ``detail`` (if any) as its fault detail (``_motion_ended_locked``).
        """
        if self._loop is None:
            return
        if cause is not None and motion is not None:
            known = self._abort_cause
            if known is None or known[0] != motion.motion_id:
                self._abort_cause = (motion.motion_id, cause, detail)
        self._loop.abort()

    def _motion_reset_locked(
        self,
        now_ns: int,
        cause: str | None,
        motion: MotionView | None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        """The motion part of a session reset (M5 section 7.1): the loop sends nothing more,
        the motion link closes, and every plan is forgotten (a ready plan turns ``void`` with
        ``session_reset``; one being made is refused ``cancelled``). ``cause``, ``motion`` and
        ``detail`` are those of ``_abort_stream_locked``."""
        if not self._motion_enabled:
            return
        self._abort_stream_locked(cause, motion, detail)
        self._motion_go = False
        link = self._links["motion"]
        if link.state is not LinkState.OFF or link.reason != "not_needed":
            self._set_link_locked(
                "motion", LinkState.OFF, "not_needed", now_ns, attempts=0, next_ns=None
            )
        self._plan_generation += 1
        self._plan_request = None
        for record in self._plans.forget_all():
            if record.status == "planning":
                refused = record.with_status(
                    "refused",
                    refusal=MappingProxyType(
                        {
                            "code": "cancelled",
                            "message": "Planning was cancelled: the session was reset.",
                            "sample_index": None,
                            "joint": None,
                            "pose": None,
                        }
                    ),
                )
                self._plan_event_locked(refused, now_ns)
            elif record.status in ("ready", "running"):
                void = record.with_status("void", void_reason="session_reset", planned=None)
                self._plan_event_locked(void, now_ns)

    def _supervise_motion_locked(self, now_ns: int) -> None:
        """One supervisor cycle of Phase 3: schedule the motion link (motion.md 3), expire
        ready plans, and watch for an alarm after a rejected ``ik`` (motion.md 13.1)."""
        link = self._links["motion"]
        wanted = self._control.session_enabled and not self._stopping.is_set()
        if not wanted:
            if link.state is not LinkState.OFF or link.reason != "not_needed":
                self._set_link_locked(
                    "motion", LinkState.OFF, "not_needed", now_ns, attempts=0, next_ns=None
                )
            self._motion_go = False
        elif link.state is LinkState.OFF:
            self._set_link_locked(
                "motion", LinkState.CONNECTING, "starting", now_ns, attempts=0, next_ns=None
            )
            self._motion_go = True
        elif (
            link.state is LinkState.DOWN
            and link.next_attempt_ns is not None
            and now_ns >= link.next_attempt_ns
        ):
            self._set_link_locked(
                "motion",
                LinkState.DOWN,
                link.reason,
                now_ns,
                attempts=link.attempts,
                next_ns=None,
            )
            self._motion_go = True
        for record in self._plans.records():
            if record.expired(now_ns):
                self._void_plan_locked(record, "expired", now_ns)
        until = self._ik_watch_until_ns
        if until is not None:
            view = self._view
            packet = view.packet if view is not None else None
            if packet is not None and (packet.error_status == 1 or packet.robot_mode == 9):
                self._ik_watch_until_ns = None
                self._ik_alarms += 1
                self._straight_lines = False
                self._event(
                    "notice", "warning", _IK_ALARM_TEXT, {"code": "ik_failure_raises_alarm"}
                )
            elif now_ns > until:
                self._ik_watch_until_ns = None

    # ------------------------------------------------------------------ Phase 3: motion thread

    def _motion_main(self) -> None:
        """``cr3-motion-<id>``: the motion loop (motion.md 4); owns the motion port's socket."""
        loop = self._loop
        client = self._motion_client
        if loop is None or client is None:
            return
        try:
            loop.run(_MotionTicker(self), self._stopping)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - logged; the socket is closed below
            _log.exception(
                "the motion loop of robot %s failed",
                self.robot_id,
                extra={"robot_id": self.robot_id},
            )
        finally:
            client.close()

    def _serve_motion_link(self) -> bool:
        """Between ticks: connect or close the motion link (motion.md 3). Motion thread only.

        Connects only when the supervisor scheduled an attempt and no stream is active; closes
        the socket once the link is not wanted (session reset, not enabled, stopping). Returns
        True when a connection attempt was made.
        """
        client = self._motion_client
        loop = self._loop
        if client is None or loop is None:
            return False
        wanted = self._control.session_enabled and not self._stopping.is_set()
        link = self._links["motion"]
        if not wanted:
            if client.is_connected:
                client.close()
            return False
        if client.is_connected:
            if link.state is not LinkState.UP:
                client.close()  # opened for a session that has since been reset
            return False
        if link.state is LinkState.UP:
            # Lost by a send or a drain of the loop (the client closed itself).
            now_ns = _now_ns()
            with self._state_lock:
                old = self._links["motion"]
                if old.state is LinkState.UP:
                    attempts = old.attempts + 1
                    delay_s = _retry_delay_s(attempts, "closed_by_robot")
                    self._set_link_locked(
                        "motion",
                        LinkState.DOWN,
                        "closed_by_robot",
                        now_ns,
                        attempts=attempts,
                        next_ns=now_ns + round(delay_s * _NS_PER_S),
                    )
                    self._publish_locked(now_ns)
            self._flush_events()
            return False
        if not self._motion_go or loop.statistics().get("stream_active"):
            return False
        now_ns = _now_ns()
        with self._state_lock:
            if not self._motion_go or not self._control.session_enabled:
                return False
            self._motion_go = False
            epoch = self._control.session_epoch
            old = self._links["motion"]
            self._set_link_locked(
                "motion",
                LinkState.CONNECTING,
                old.reason or "starting",
                now_ns,
                attempts=old.attempts,
                next_ns=None,
            )
            self._publish_locked(now_ns)
        self._flush_events()
        failure: str | None = None
        try:
            client.connect()
        except ConnectFailed as exc:
            failure = exc.reason
        except Exception:  # noqa: BLE001 - logged; the attempt failed and is retried
            _log.exception(
                "robot %s: the motion link attempt failed",
                self.robot_id,
                extra={"robot_id": self.robot_id},
            )
            failure = "protocol_error"
        now_ns = _now_ns()
        keep = False
        with self._state_lock:
            control = self._control
            current = self._links["motion"]
            if current.state is LinkState.CONNECTING:
                if failure is not None:
                    attempts = current.attempts + 1
                    delay_s = _retry_delay_s(attempts, failure)
                    self._set_link_locked(
                        "motion",
                        LinkState.DOWN,
                        failure,
                        now_ns,
                        attempts=attempts,
                        next_ns=now_ns + round(delay_s * _NS_PER_S),
                    )
                elif control.session_enabled and control.session_epoch == epoch:
                    keep = True
                    self._set_link_locked(
                        "motion", LinkState.UP, None, now_ns, attempts=0, next_ns=None
                    )
            self._publish_locked(now_ns)
        self._flush_events()
        if failure is None and not keep:
            client.close()
        return True

    # ------------------------------------------------------------------ Phase 3: LoopHost

    def _loop_sample(self) -> LoopSample | None:
        """The loop's sample: one reference read of the published snapshot, which is always
        self-consistent; freshness is evaluated now. Never waits for the reader."""
        snapshot = self._snapshot
        if snapshot is None:
            return None
        view = snapshot.feedback
        if view is None:
            return None
        now_ns = _now_ns()
        packet = view.packet
        control = snapshot.control
        feedback_up = snapshot.feedback_link.state is LinkState.UP
        tool = packet.tool_vector_actual
        # F14: the rule that failed and its figures travel with the gate's facts. A feedback
        # link that is down is silent whatever the last view says (``_fresh_locked``).
        verdict = freshness(view, now_ns)
        fresh = feedback_up and verdict.fresh
        stale_rule = None if fresh else (verdict.rule or SILENT)
        return LoopSample(
            packet_seq=view.packet_seq,
            t_rx_ns=view.t_rx_ns,
            timestamp_ms=packet.timestamp_ms,
            q_actual_deg=packet.q_actual_deg,
            tool_xyz_mm=(tool[0], tool[1], tool[2]),
            tcp_speed_reported=packet.tcp_speed_actual,
            gate=GateInputs(
                links_up=feedback_up and snapshot.dashboard.state is LinkState.UP,
                session_ok=control.session_enabled and control.session_epoch == self._motion_epoch,
                robot_type_ok=packet.robot_type == self._spec.robot_type,
                enable_status=packet.enable_status,
                error_status=packet.error_status,
                robot_mode=packet.robot_mode,
                run_queued_cmd=packet.run_queued_cmd,
                motion_link_up=snapshot.motion_link.state is LinkState.UP,
                stop_latched=control.stop.latched,
                fresh=fresh,
                stale_rule=stale_rule,
                age_ms=verdict.age_ms,
                lag_ms=verdict.lag_ms,
                controller_dt_ms=verdict.controller_dt_ms,
                drag_status=packet.drag_status,
            ),
        )

    def _on_stream_status(
        self, motion_id: str | None, status: Literal["running", "stopping"] | None
    ) -> None:
        """The stream's status changed (motion thread): the snapshot's ``MotionView``."""
        now_ns = _now_ns()
        with self._state_lock:
            control = self._control
            motion = control.motion
            if status is None:
                streaming = self._streaming_id
                self._streaming_id = None
                self._open_settle_window_locked()  # ruling 59 (b), from the last ServoJ
                if motion is None or motion.motion_id != streaming:
                    return
                self._control = replace(control, motion=None)
            else:
                self._streaming_id = motion_id
                if motion is None or motion.motion_id != motion_id or motion.status == status:
                    return
                self._control = replace(control, motion=replace(motion, status=status))
            self._publish_locked(now_ns)
        self._flush_events()

    def _on_motion_ended(self, record: Mapping[str, Any]) -> None:
        """A motion is over (motion thread): its record, the ``motion`` event, its plan."""
        now_ns = _now_ns()
        row = dict(record)
        row["robot_id"] = self.robot_id  # cruise_s is the loop's own (ruling 64)
        row["recorded_utc"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        with self._state_lock:
            if row.get("motion_id") == self._core_ended_id:
                # Rulings 89 (A8) and 114(e): the core already ended this motion (fault
                # ``internal`` or ``loop_stalled``) and published its end; the loop's late
                # record is kept, nothing else happens.
                self._core_ended_id = None
                row["superseded_by_core"] = True
            else:
                self._motion_ended_locked(row, now_ns)
                self._publish_locked(now_ns)
        self._keep_motion_record(row)
        self._flush_events()

    def _keep_motion_record(self, row: dict[str, Any]) -> None:
        """Append a finished motion's record to the ring and hand it to the record writer.

        The record gets the robot, run and setup fields of ruling 94(a) here (a few small
        copies; nothing slow).
        """
        row.setdefault("release_reason", None)  # a late record the core superseded (ruling 89)
        row.setdefault("arrival_error_deg", None)
        setup = self._record_setup
        row.update(setup)
        row["payload"] = {
            "mass_kg": setup["payload"]["mass_kg"],
            "center_mm": list(setup["payload"]["center_mm"]),
        }
        with self._rings_lock:
            self._motion_records.append(MappingProxyType(row))
        if self._record_store is not None:
            self._record_queue.append(row)  # written by cr3-mrec, never by this thread
            self._record_wake.set()

    def _motion_ended_locked(self, row: dict[str, Any], now_ns: int) -> None:
        """The end of a motion under the state lock: the cause the core aborted it for, its
        plan, the ``MotionView``, the settle window, the ``motion`` event and the log line.
        ``row`` (the motion record) is completed in place."""
        motion_id = row.get("motion_id")
        end_reason = row.get("end_reason")
        # Ruling 99: the page's reason, only for a motion that ended by a page release.
        released = self._release_reason
        if released is not None and released[0] == motion_id:
            self._release_reason = None
        release_reason = (
            released[1]
            if released is not None and released[0] == motion_id and end_reason == "released"
            else None
        )
        row["release_reason"] = release_reason
        aborted_for = self._abort_cause
        if aborted_for is not None and aborted_for[0] == motion_id:
            self._abort_cause = None
            # Ruling 73: a stream the core aborted for an event names that event as its fault,
            # also after a release (ruling 57c: end_reason still says why it began to end). A
            # fault the loop found first is kept, except the gate's ``session``: the loop saw
            # the reset the core made for that event, so the core's cause names it (ruling 88).
            fault = row.get("fault")
            if fault == "session" or (row.get("aborted") and fault in (None, "aborted")):
                row["fault"] = aborted_for[1]
                if aborted_for[2] is not None:
                    row["fault_detail"] = dict(aborted_for[2])  # F14: the core's figures
        plan = self._motion_plan
        plan_id = plan[1] if plan is not None and plan[0] == motion_id else None
        row["plan_id"] = plan_id
        arrival_error_deg: float | None = None
        if plan_id is not None:
            self._motion_plan = None
            kept = self._plans.get(plan_id)
            if kept is not None and kept.status == "running" and kept.motion_id == motion_id:
                if end_reason == "arrived" and not row.get("fault") and kept.planned is not None:
                    arrival_error_deg = self._arrival_error_locked(
                        kept.planned.path.samples[-1], now_ns
                    )
                if end_reason == "arrived" and not row.get("fault"):
                    self._put_plan_locked(kept.with_status("done", planned=None), now_ns)
                elif row.get("fault") == "arm_moved":
                    # Ruling 125(b): the loop refused the plan at its first tick (nothing was
                    # sent): the arm moved after admission.
                    self._void_plan_locked(kept, "arm_moved", now_ns)
                else:
                    self._void_plan_locked(kept, "used", now_ns)
        row["arrival_error_deg"] = arrival_error_deg
        control = self._control
        if control.motion is not None and control.motion.motion_id == motion_id:
            self._control = replace(control, motion=None)
        if self._streaming_id == motion_id:
            self._streaming_id = None
        self._open_settle_window_locked()  # ruling 59 (b), from the last ServoJ
        fault = row.get("fault")
        self._last_ended_fault = fault if isinstance(fault, str) else None
        words = str(end_reason).replace("_", " ")
        if fault:
            words += f": {fault}"
        self._event(
            "motion",
            "warning" if end_reason == "fault" or fault else "info",  # ruling 125(e)
            _ascii(f"Motion ended ({words})."),
            {
                "motion_id": motion_id,
                "motion_kind": row.get("kind"),
                "what": "ended",
                "end_reason": end_reason,
                "release_reason": release_reason,
                "client_id": row.get("owner_client_id"),
                "stale_feedback": _stale_info(fault, row.get("fault_detail")),
                "arrival_error_deg": arrival_error_deg,
                "fault": fault if isinstance(fault, str) else None,  # ruling 125(e)
            },
        )
        self._pending_logs.append((logging.INFO, f"motion {motion_id} ended: {end_reason}", row))

    def _arrival_error_locked(self, last_sample: tuple[float, ...], now_ns: int) -> float | None:
        """motion.md 6 and 18: the largest joint difference between the measured position of
        the newest view and ``last_sample`` (the path's last sample), deg; None when that view
        is not fresh. Six subtractions under the state lock."""
        view = self._view
        if view is None or not self._fresh_locked(view, now_ns):
            return None
        measured = view.packet.q_actual_deg
        return max(abs(measured[j] - last_sample[j]) for j in range(6))

    def _on_loop_fault(self, cause: str, detail: Mapping[str, Any]) -> None:
        """A fault of the loop (motion thread): the latch with that cause (motion.md 6)."""
        now_ns = _now_ns()
        shown = ", ".join(
            f"{key} {_shown_value(value)}" for key, value in detail.items() if key != "motion_id"
        )
        message = f"Stop latched by the motion loop: {cause}" + (f" ({shown})." if shown else ".")
        with self._state_lock:
            self._latch_locked(cause, message, now_ns, client_id=None, fault=True, detail=detail)
            self._pending_logs.append(
                (logging.WARNING, f"motion fault {cause}", {"cause": cause, **dict(detail)})
            )
            self._publish_locked(now_ns)
        self._flush_events()

    def _on_late_error_reply(self, reply: Reply, errors: int) -> None:
        """An error reply that arrived with no stream to answer (motion thread; ruling 112(c)).

        The controller refused a command of a motion that had already ended. Only a notice is
        queued (no lock, no I/O); the supervisor's next cycle publishes it. Nothing is faulted,
        refused or latched. When the motion that ended just before was ended by
        ``servoj_rejected``, the notice says so instead of saying that no motion was stopped
        (ruling 114(f)).
        """
        frame = reply.frame
        text = _ascii(frame[:_LATE_REPLY_TEXT_MAX]) + (
            "..." if len(frame) > _LATE_REPLY_TEXT_MAX else ""
        )
        more = (
            f" ({errors} error replies arrived together; this is the first.)" if errors > 1 else ""
        )
        if self._last_ended_fault == "servoj_rejected":
            # Ruling 114(f): replies carry no number, so a reply of an earlier motion that came
            # after the next motion's first send is taken for that motion's and ends it
            # (known limit, follow-up F18). Do not claim that no motion was stopped.
            tail = (
                " The motion that ended just before was itself ended by a refused motion command "
                "(servoj_rejected). Replies on the motion port are not numbered, so that refusal "
                "and this one may belong to that motion or to an earlier one."
            )
        else:
            tail = " No motion was stopped for it."
        self._event(
            "notice",
            "warning",
            "The robot refused a motion command of a motion that had already ended; its reply "
            f"arrived after that motion was over: {text}.{more}{tail}",
            {"code": "motion_late_reply"},
        )

    # ------------------------------------------------------------------ Phase 3: planning thread

    def _record_writer_main(self) -> None:
        """``cr3-mrec-<id>``: appends each finished motion's record to the robot's file."""
        store = self._record_store
        assert store is not None
        while True:
            stopping = self._stopping.is_set()
            self._record_wake.clear()
            while self._record_queue:
                store.append(self._record_queue.popleft())
            if stopping:
                return
            self._record_wake.wait(_WAIT_SLICE_S)

    def _plan_main(self) -> None:
        """``cr3-plan-<id>``: makes one plan at a time (motion.md 13); may be slow."""
        while not self._stopping.is_set():
            if not self._plan_wake.wait(_WAIT_SLICE_S):
                continue
            self._plan_wake.clear()
            with self._state_lock:
                job = self._plan_request
                self._plan_request = None
            if job is None or self._stopping.is_set():
                continue
            try:
                self._make_plan(job)
            except Exception:  # noqa: BLE001 - logged; the plan is refused, the thread lives
                _log.exception(
                    "the planner of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
                self._plan_refused(
                    job, "controller_error", "Planning failed with an internal error."
                )

    def _make_plan(self, job: _PlanJob) -> None:
        limits = self._joint_limits
        assert limits is not None
        kinematics = _CoreKinematics(self, job) if self._straight_lines else None
        planner = Planner(
            limits=limits,
            lever_mm=job.lever_mm,
            kinematics=kinematics,
            convention=lambda: self._verifier.convention,
            progress=lambda fraction: self._plan_progress(job, fraction),
        )
        try:
            point = job.point
            if point is None:
                planned = planner.plan_step(
                    job.start,
                    frame=job.frame,
                    axis=job.axis,
                    direction=job.direction,
                    step=job.step,
                )
            elif job.path == "joint":
                planned = planner.plan_goto_joint(job.start, point)  # M6 section 8.1
            else:
                planned = planner.plan_goto_linear(job.start, point)
        except PlanRefused as exc:
            self._plan_refused(
                job,
                exc.code,
                exc.message,
                sample_index=exc.sample_index,
                joint=exc.joint,
                pose=exc.pose,
            )
            return
        except ValueError as exc:
            self._plan_refused(job, "controller_error", f"The request cannot be planned: {exc}.")
            return
        self._plan_ready(job, planned)

    def _plan_progress(self, job: _PlanJob, fraction: float) -> None:
        now_ns = _now_ns()
        with self._state_lock:
            record = self._plans.get(job.plan_id)
            if record is None or record.status != "planning":
                return
            record = replace(record, progress=min(max(float(fraction), 0.0), 1.0))
            last = self._plan_progress_ns.get(job.plan_id, record.created_ns)
            due = now_ns - last >= PROGRESS_EVENT_S * _NS_PER_S
            if due:
                self._plan_progress_ns = {job.plan_id: now_ns}
            self._put_plan_locked(record, now_ns, event=due)
        if due:
            self._flush_events()

    def _plan_refused(
        self,
        job: _PlanJob,
        code: str,
        message: str,
        *,
        sample_index: int | None = None,
        joint: int | None = None,
        pose: Pose6 | None = None,
    ) -> None:
        if code == "orientation_unverified":
            message = f"{message} {self._orientation_words()}"
        elif (
            code == "kinematics_mismatch"
            and self._robot.straight_line_motion
            and not self._straight_lines
        ):
            message = (
                "Straight-line motion was switched off for this robot because it raised an alarm "
                "for a pose it cannot reach. Joint jog still works."
            )
        refusal = {
            "code": code,
            "message": _ascii(message.strip()),
            "sample_index": sample_index,
            "joint": joint,
            "pose": None if pose is None else list(pose),
        }
        now_ns = _now_ns()
        with self._state_lock:
            record = self._plans.get(job.plan_id)
            if record is None or record.status != "planning":
                return
            self._refuse_plan_locked(record, refusal, now_ns)
        self._flush_events()

    def _plan_ready(self, job: _PlanJob, planned: PlannedPath) -> None:
        summary = self._plan_summary(planned)
        if planned.call_ms_median > SLOW_KINEMATICS_MS:
            self._events.publish(
                kind="notice",
                level="warning",
                robot_id=self.robot_id,
                message=(
                    f"The robot's kinematics queries took {planned.call_ms_median:.1f} ms each "
                    f"(median) while planning; above {SLOW_KINEMATICS_MS:g} ms planning is slow."
                ),
                data={"code": "kinematics_slow"},
            )
        now_ns = _now_ns()
        with self._state_lock:
            record = self._plans.get(job.plan_id)
            if record is None or record.status != "planning":
                return
            if self._control.session_epoch != job.epoch:
                return
            self._put_plan_locked(
                record.with_status(
                    "ready",
                    ready_ns=now_ns,
                    summary=MappingProxyType(summary),
                    planned=planned,
                    used_convention=planned.used_convention,
                    progress=1.0,
                ),
                now_ns,
            )
        self._flush_events()

    def _plan_summary(self, planned: PlannedPath) -> dict[str, Any]:
        """The api.md ``PlanSummary``, for the speed fraction in force now (motion.md 13.4)."""
        path = planned.path
        duration_s = 0.0
        tool_speed = 0.0
        if planned.metrics.d_deg >= MIN_PATH_DEG:
            cap = self._joint_cap_deg_s
            limits = path_limits(
                planned.metrics,
                speed_fraction=self._control.speed_fraction,
                joint_caps_deg_s=(cap, cap, cap, cap, cap, cap),
                tool_cap_mm_s=self._tool_cap_mm_s,
                factor=PLAN_SPEED_FACTOR,
            )
            duration_s = profile_duration_s(path.length, limits)
            tool_speed = limits.tool_speed_mm_s
        return {
            "samples": len(path.samples),
            "duration_s": duration_s,
            "tool_travel_mm": planned.tool_travel_mm,
            "tool_speed_mm_s": tool_speed,
            "joint_travel_deg": list(planned.joint_travel_deg),
            "start_joints_deg": list(planned.start_joints_deg),
            "end_joints_deg": list(path.samples[-1]),
            "end_pose": list(planned.end_pose),
        }

    def _kinematics_call(
        self, job: _PlanJob, command: str, *, inverse: bool
    ) -> tuple[float, float, float, float, float, float]:
        """One planner query as one ``QUERY`` job (motion.md 13.1). Planning thread only."""
        waiter = QueryWaiter()
        with self._state_lock:
            if (
                job.generation != self._plan_generation
                or job.epoch != self._control.session_epoch
                or self._stopping.is_set()
            ):
                raise KinematicsFailure("cancelled")
            if self._links["dashboard"].state is not LinkState.UP:
                raise KinematicsFailure("error", "the dashboard link is down")
            if self._jobs.put(Job(JobClass.QUERY, command, "operator", waiter=waiter)) == "busy":
                raise KinematicsFailure("error", "the dashboard's command queue is full")
        began = time.perf_counter()
        result = waiter.wait(_KINEMATICS_WAIT_S)
        elapsed_ms = (time.perf_counter() - began) * 1000.0
        self._kin_calls += 1
        self._kin_ms_total += elapsed_ms
        self._kin_ms_max = max(self._kin_ms_max, elapsed_ms)
        if result is None:
            self._kin_errors += 1
            raise KinematicsFailure("error", "no answer in time")
        kind, value = result
        if kind == "rejected":
            self._kin_rejected += 1
            if inverse:
                with self._state_lock:
                    self._ik_watch_until_ns = _now_ns() + round(IK_ALARM_WATCH_S * _NS_PER_S)
            raise KinematicsFailure("rejected", f"ErrorID {value}")
        if kind != "ok":
            self._kin_errors += 1
            raise KinematicsFailure("error", str(value))
        try:
            a, b, c, d, e, f = parse_numbers(str(value), 6)
        except MalformedReply:
            self._kin_errors += 1
            raise KinematicsFailure("error", "the answer is not six numbers") from None
        return (a, b, c, d, e, f)

    # ------------------------------------------------------------------ Phase 3: orientation

    def _orientation_words(self) -> str:
        """What an ``orientation_unverified`` refusal tells the operator (BOARD.md ruling 53)."""
        verifier = self._verifier
        status = verifier.status
        if status == "unavailable":
            return (
                "The controller has not reported a usable orientation quaternion in this run, so "
                "the convention cannot be verified."
            )
        if status == "contradicted":
            return (
                "The controller's quaternion matches neither angle convention, so these moves "
                "stay refused until the dashboard is restarted."
            )
        needed = verifier.poses_needed
        if needed <= 0:
            return ""
        noun = "orientation is" if needed == 1 else "orientations are"
        return f"{needed} more clearly different tool {noun} needed."

    def _run_verifier(self) -> None:
        """motion.md 15, five times a second on the newest fresh view (supervisor thread)."""
        snapshot = self._snapshot
        view = snapshot.feedback if snapshot is not None else None
        if (
            snapshot is None
            or view is None
            or snapshot.feedback_link.state is not LinkState.UP
            or not is_fresh(view, _now_ns())
        ):
            return
        packet = view.packet
        verifier = self._verifier
        verifier.update(packet.tool_vector_actual[3:], packet.actual_quaternion)
        status = verifier.status
        previous = self._verifier_status
        if status == previous:
            return
        self._verifier_status = status
        convention = verifier.convention
        now_ns = _now_ns()
        with self._state_lock:
            if status == "verified":
                words = f"The robot's angle convention is verified: {convention}."
            elif status == "contradicted":
                words = (
                    "The robot's orientation quaternion contradicts the angle convention; steps "
                    "that turn the tool or follow its axes are refused for this run."
                )
            else:
                words = f"The robot's angle convention is {status}. {self._orientation_words()}"
            self._event(
                "notice",
                "warning" if status == "contradicted" else "info",
                _ascii(words.strip()),
                {"code": "orientation_convention", "status": status},
            )
            if previous == "verified":
                for record in self._plans.records():
                    if record.status == "ready" and record.used_convention is not None:
                        self._void_plan_locked(record, "other_action", now_ns)
                plan = self._motion_plan
                motion = self._control.motion
                kept = self._plans.get(plan[1]) if plan is not None else None
                if (
                    plan is not None
                    and motion is not None
                    and motion.motion_id == plan[0]
                    and kept is not None
                    and kept.used_convention is not None
                ):
                    self._latch_locked(
                        "orientation_check",
                        "Stop latched: the orientation convention the running move relied on is "
                        "no longer verified (orientation_check).",
                        now_ns,
                        client_id=None,
                        fault=True,
                    )
                    if self._loop is not None:
                        self._loop.end(motion.motion_id, "fault")
            self._publish_locked(now_ns)
        self._flush_events()

    # ------------------------------------------------------------------ Phase 3: health

    def _motion_health(self, loop: MotionLoop) -> dict[str, Any]:
        """The motion health record of motion.md 18 (``motion_health.json``)."""
        statistics = dict(loop.statistics())
        verifier = self._verifier
        thresholds = self._thresholds
        times = self._times
        calls = self._kin_calls
        client = self._motion_client
        return {
            "format_version": 1,
            "loop": statistics,
            "servoj_replies": statistics.get("servoj_replies"),
            "calibration": {
                "source": self._calibration_source,
                "provisional": self._calibration_source == PROVISIONAL,
                "values": {
                    "TRACK_LAG_S": thresholds.track_lag_s,
                    "GUARD_LAG_S": thresholds.guard_lag_s,
                    "SETTLE_TIMEOUT_S": times.settle_timeout_s,
                    "STOP_PLANNED_TIMEOUT_S": times.stop_planned_timeout_s,
                    "HEARTBEAT_TIMEOUT_MS": times.heartbeat_timeout_ms,
                },
            },
            "orientation": {
                "status": verifier.status,
                "convention": verifier.convention,
                "discriminating_poses": dict(verifier.discriminating_poses),
                "poses_needed": verifier.poses_needed,
            },
            "kinematics": {
                "straight_line_motion_configured": self._robot.straight_line_motion,
                "straight_line_motion": self._straight_lines,
                "calls": calls,
                "rejected": self._kin_rejected,
                "errors": self._kin_errors,
                "call_ms_mean": self._kin_ms_total / calls if calls else None,
                "call_ms_max": self._kin_ms_max if calls else None,
            },
            "ik_failure_raises_alarm": self._ik_alarms,
            "motion_port": {
                "sends_total": None if client is None else client.sends_total,
                "replies_total": None if client is None else client.replies_total,
                "error_replies_total": None if client is None else client.error_replies_total,
                # Ruling 83: ServoJ commands the fence kept off the connection.
                "fenced_sends": None if self._servo_sink is None else self._servo_sink.fenced_sends,
                # Ruling 112(c): replies that arrived with no stream to answer (discarded when a
                # stream began, or read by the idle drain), and the error replies among them.
                "late_replies": None if self._servo_sink is None else self._servo_sink.late_replies,
                "late_error_replies": (
                    None if self._servo_sink is None else self._servo_sink.late_error_replies
                ),
            },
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
            if job.register is not None:  # a gripper exchange: never written
                job.register.done(_UNSENT)
                continue
            if job.waiter is not None:
                job.waiter.done("error", "the dashboard link was lost before it was sent")
                continue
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

    def _reset_owed_locked(self) -> bool:
        """Rulings 114(a), 116(f) and 127: the ``ResetRobot()`` of the current fault latch is
        still owed.

        It is owed from the moment it is queued (only with ``power``) until its exchange has
        ended with a reply, or with the wait for the reply run out, or with a closed connection
        on its second write, or refused by the client's allow-list (ruling 141(e))
        (``_end_stop_exchange_locked``); one never written, or whose
        connection closed on its first write, stays owed. It stays owed only while its latch is
        the current one.
        """
        owed = self._reset_owed_latch
        return owed is not None and self._control.stop.latched and owed == self._stop_latches

    def _owed_reset_job_locked(self, job: Job) -> bool:
        """``job`` is the owed ``ResetRobot()`` (ruling 114(a)): kept across a reconnect and a
        return to the queue, at rest or not; rulings 8 and 19 apply to every other Stop job."""
        return (
            job.job_class is JobClass.STOP
            and job.stop_latch == self._reset_owed_latch
            and command_name(job.command) == self._reset_name
            and self._reset_owed_locked()
        )

    def _stop_write_wanted_locked(self, job: Job) -> bool:
        """Ruling 86: the sequence that queued ``job`` still wants it: the Stop latch that
        queued it is still set (not cleared by Clear Stop, and no later latch since).

        Reaching ``at_rest`` does not withdraw it here: a fault latch's ``ResetRobot()`` clears
        a target the controller may still hold for an arm that is held back (ruling 74), and a
        frozen arm reads at rest within one supervisor cycle. Only a stream admitted after Clear
        Stop must never receive it, and admission needs the latch clear.
        """
        return self._control.stop.latched and job.stop_latch == self._stop_latches

    def _stop_claimed_locked(self) -> bool:
        """Ruling 127(f): a ``STOP`` job of the current latch is claimed and its exchange has
        not ended (guard G2)."""
        latch = self._stop_latches
        return self._control.stop.latched and any(
            claim.job.stop_latch == latch for claim in self._stop_claims
        )

    def _stop_queued_locked(self) -> bool:
        """Ruling 143(a): a ``STOP`` job of the current latch is queued (guard G2). It leaves the
        queue by a claim (whichever connection is up and free claims the head whatever the
        phase, ``_claim_stop_locked``), or dropped unwritten: at the head when its latch is
        gone, at a main reconnect at rest, when it goes back at rest."""
        latch = self._stop_latches
        return self._control.stop.latched and any(
            job.job_class is JobClass.STOP and job.stop_latch == latch
            for job in self._jobs.pending()
        )

    def _interrupted_command_unsettled_locked(self, now_ns: int) -> bool:
        """Ruling 143(a) (guard G2): the operation's command that was in flight when the current
        latch was set (``_interrupted``) has not ended, or it has and no view that the robot SENT
        after its end has come yet (ruling 179(b), ``sent_after``: receipt after the end is not
        enough, a packet sent before the command took effect can be received after its reply).
        Its exchange always ends (a reply, its reply timeout, a closed connection, never
        written, or anything raised: ``_run_job``'s ``finally``); the first view sent more than
        the allowances of ``sent_after`` after the end ends the rest. Whether that view is fresh
        is G2's own check. Ruling 145(a): a ``StartDrag()`` written and ended without a reply
        (``hold_until_ns``) is unsettled until ``now_ns`` reaches that time; time alone ends it.
        A record whose latch is gone (cleared, or replaced by a new latch's in
        ``_latch_locked``), or that has been settled, is forgotten."""
        record = self._interrupted
        if record is None:
            return False
        if not self._control.stop.latched or record.interrupted_latch != self._stop_latches:
            self._interrupted = None
            return False
        ended_ns = record.ended_ns
        if ended_ns is None:
            return True
        if record.hold_until_ns is not None and now_ns < record.hold_until_ns:
            return True
        view = self._view
        if view is not None and sent_after(view, ended_ns):
            self._interrupted = None
            return False
        return True

    def _disable_outstanding_locked(self, now_ns: int) -> bool:
        """core.md 7.3 (ruling 127(g)): the Stop sequence's ``DisableRobot()`` of the current
        latch is outstanding, from its queueing until the first of: it is dropped unwritten
        (``_drop_stop_job_locked``); a fresh view that the robot sent after its first claim
        (``sent_after``, ruling 179(b)) shows ``enable_status == 0``;
        ``STOP_DISABLE_TIMEOUT_S`` has passed since its last claim. A record that has ended, or
        whose latch is gone, is forgotten. A record with no claim ends as soon as no
        ``DisableRobot()`` of its latch is queued or claimed (ruling 141(a), the invariant of
        ``_OutstandingDisable``)."""
        record = self._disable_outstanding
        if record is None:
            return False
        if not self._control.stop.latched or record.latch != self._stop_latches:
            self._disable_outstanding = None
            return False
        first_ns = record.first_claim_ns
        last_ns = record.last_claim_ns
        if first_ns is None or last_ns is None:
            if self._disable_job_live_locked(record.latch):
                return True  # queued and not yet claimed
            self._disable_outstanding = None
            return False
        view = self._view
        if (
            view is not None
            and sent_after(view, first_ns)
            and view.packet.enable_status == 0
            and self._fresh_locked(view, now_ns)
        ) or now_ns - last_ns >= _STOP_DISABLE_TIMEOUT_NS:
            self._disable_outstanding = None
            return False
        return True

    def _disable_job_live_locked(self, latch: int) -> bool:
        """A ``DisableRobot()`` of ``latch`` is queued or claimed (ruling 141(a))."""
        name = self._disable_name
        if any(
            claim.job.stop_latch == latch and command_name(claim.job.command) == name
            for claim in self._stop_claims
        ):
            return True
        return any(
            job.job_class is JobClass.STOP
            and job.stop_latch == latch
            and command_name(job.command) == name
            for job in self._jobs.pending()
        )

    def _wake_stop_workers(self) -> None:
        """R11 of ruling 127: wake both workers to try a claim. A kick is never lost: one made
        before a worker waits ends its next wait at once (``JobQueue.get``)."""
        self._jobs.kick()
        self._stop_jobs.kick()

    def _claim_stop_locked(self, channel: DashboardChannel, now_ns: int) -> _ClaimAttempt:
        """One claim attempt by ``channel``'s worker, which is up and has no request in flight
        (core.md 4.4, BOARD.md ruling 127, R2 to R4). Under the state lock.

        The head of the one Stop queue is dropped, with ruling 86's log line, while its latch
        is gone (and the next looked at). The main worker leaves the head to the reserved
        connection while that one is up and free. The head is held while an earlier job of the
        same latch is claimed, its exchange not ended, and less than ``STOP_ORDER_WAIT_S`` has
        passed since it was written (a claimed job not yet written holds it too): then the
        time to sleep to is returned. Otherwise the job is taken from the queue and claimed.
        Nothing is claimed once the core has been told to stop.

        Ruling 137(d): a reserved worker that this returns an order-wait hold to sleeps it out
        and is not free for the main worker's give-way rule until its next claim attempt, so
        that the head never waits for a reserved connection that is up, has nothing in flight,
        and sleeps.
        """
        if channel == "stop":
            self._stop_channel_order_wait = False  # its next claim attempt: awake
        if self._stopping.is_set() or (channel == "stop" and not self._stop_channel_up):
            return _NO_CLAIM
        jobs = self._jobs
        while True:
            head = jobs.stop_head()
            if head is None:
                return _NO_CLAIM
            if self._stop_write_wanted_locked(head):
                break
            jobs.take_stop_head()
            self._drop_stop_job_locked(head, channel)
        if (
            channel == "main"
            and self._stop_channel_up
            and not self._stop_channel_busy
            and not self._stop_channel_order_wait
        ):
            return _NO_CLAIM  # the reserved connection is up and free: it claims at once
        hold_ns: int | None = None
        for claim in self._stop_claims:
            earlier = claim.job
            if earlier.stop_latch != head.stop_latch or earlier.stop_seq >= head.stop_seq:
                continue
            if claim.written_ns is not None:
                until_ns = claim.written_ns + _STOP_ORDER_WAIT_NS
            else:
                # Not yet written (its fence wait): held at least until the order wait after
                # the earliest it can be written; tried again then.
                after_ns = claim.write_after_ns if claim.write_after_ns is not None else now_ns
                until_ns = max(after_ns, now_ns) + _STOP_ORDER_WAIT_NS
            if now_ns < until_ns:
                hold_ns = until_ns if hold_ns is None else max(hold_ns, until_ns)
        if hold_ns is not None:
            if channel == "stop":
                self._stop_channel_order_wait = True  # until its next claim attempt
            return None, hold_ns
        jobs.take_stop_head()
        return self._register_claim_locked(head, channel, now_ns), None

    def _claim_job_locked(
        self, job: Job, channel: DashboardChannel, now_ns: int
    ) -> _StopClaim | None:
        """Claim ``job`` as it is, a ``STOP`` job handed to ``_run_job`` directly rather than
        taken from the queue: ruling 86's check, then the claim; None when it is dropped."""
        if self._stopping.is_set():
            return None
        if not self._stop_write_wanted_locked(job):
            self._drop_stop_job_locked(job, channel)
            return None
        return self._register_claim_locked(job, channel, now_ns)

    def _register_claim_locked(
        self, job: Job, channel: DashboardChannel, now_ns: int
    ) -> _StopClaim:
        """Record ``job`` as claimed by ``channel`` (the same state-lock section as ruling 86's
        check). For ``ResetRobot()`` the motion sink's fence is set here (rulings 77 and 83):
        from now on no ``ServoJ`` is written, and the reset is written one tick period after the
        last one at the earliest. Any other job counts as written from its claim, which its
        write follows at once."""
        sink = self._servo_sink
        fenced = sink is not None and command_name(job.command) == self._reset_name
        write_after_ns: int | None = None
        if fenced and sink is not None:
            last_ns = sink.fence()
            if last_ns is not None:
                write_after_ns = last_ns + _RESET_AFTER_SERVOJ_NS
        claim = _StopClaim(
            job=job,
            channel=channel,
            fenced=fenced,
            write_after_ns=write_after_ns,
            written_ns=None if fenced else now_ns,
        )
        self._stop_claims.append(claim)
        if channel == "stop":
            self._stop_channel_busy = True
            self._wake_stop_workers()  # the main worker may now claim the next head
        record = self._disable_outstanding
        if (
            record is not None
            and record.latch == job.stop_latch
            and command_name(job.command) == self._disable_name
        ):
            if record.first_claim_ns is None:
                record.first_claim_ns = now_ns
            record.last_claim_ns = now_ns
        return claim

    def _end_stop_exchange_locked(self, claim: _StopClaim, ended: str | None) -> None:
        """The end of a claimed job's exchange (ruling 127, R5 to R7), by how it ended: never
        written (``None``, ``send_failed``): back to the head, not counted as a write;
        ``unwanted`` (ruling 86's second check): dropped; ``reply`` (of any kind) or
        ``not_allowed``: done; ``timeout``: done, never written again; ``closed``: back to the
        head once if this was its first write, else done. The claim is released and both
        workers are woken. The owed reset is no longer owed once its exchange ended with
        ``reply`` or ``timeout``, or ``closed`` on its second write, or ``not_allowed`` (logged
        at ERROR, ruling 141(e))."""
        self._stop_claims.remove(claim)
        if claim.channel == "stop":
            self._stop_channel_busy = False
        job = claim.job
        channel = claim.channel
        if ended is None or ended == "send_failed":
            self._stop_job_back_locked(job, channel, rewrite=False)
        elif ended == "unwanted":
            self._drop_stop_job_locked(job, channel)
        elif ended == "closed" and job.stop_writes == 0:
            self._stop_job_back_locked(replace(job, stop_writes=1), channel, rewrite=True)
        else:
            if ended == "timeout":
                self._note_stop_log_locked(
                    "a Stop command was not answered and is not written again", job, channel
                )
            # Ruling 135(a): only an ANSWERED ``StopDrag()`` is followed by another while the
            # sequence is in progress. One that was not answered is not written again in any
            # form (ruling 127(b)): a second one would hold the connection for another reply
            # timeout and delay the rungs behind it; the next rung is the remedy. Ruling 137(b):
            # its end in any way still counts for the restart from rest and Clear Stop's guard.
            self._note_stop_drag_settled_locked(job, answered=ended == "reply")
            if (
                ended in ("reply", "timeout", "closed", "not_allowed")
                and command_name(job.command) == self._reset_name
                and job.stop_latch is not None
                and job.stop_latch == self._reset_owed_latch
            ):
                if ended == "not_allowed":
                    # Ruling 141(e): the allow-list will refuse it every time; owed for ever
                    # would refuse Clear Stop for ever. Not sent, and said so at ERROR.
                    self._pending_logs.append(
                        (
                            logging.ERROR,
                            (
                                "the owed ResetRobot() was refused by the dashboard client's "
                                "allow-list and was not sent; it is no longer owed"
                            ),
                            {"command": job.command, "channel": channel},
                        )
                    )
                self._reset_owed_latch = None
        self._wake_stop_workers()

    def _stop_job_back_locked(self, job: Job, channel: DashboardChannel, *, rewrite: bool) -> None:
        """R6 of ruling 127: ``job`` goes back to the head of the one Stop queue, unless the
        sequence has reached at rest or its latch is gone (rulings 8, 19 and 86); the owed
        reset goes back whatever the phase while its latch is current (ruling 114(a))."""
        if (
            self._stop_jobs_wanted_locked() and self._stop_write_wanted_locked(job)
        ) or self._owed_reset_job_locked(job):
            self._jobs.put_stop_back(job)
            if rewrite:
                self._note_stop_log_locked(
                    "a Stop command is written again after its connection closed", job, channel
                )
            return
        self._drop_stop_job_locked(job, channel)

    def _drop_stop_job_locked(self, job: Job, channel: DashboardChannel) -> None:
        """A ``STOP`` job leaves without being written (again): ruling 86's log line; for the
        sequence's ``DisableRobot()`` never written, its outstanding record ends (core.md 7.3);
        a record with no claim ends when the last ``DisableRobot()`` of its latch leaves,
        whatever that job's write count (ruling 141(a))."""
        self._note_stop_unwanted_locked(job, channel)
        self._note_stop_drag_settled_locked(job, answered=True)
        record = self._disable_outstanding
        if (
            record is not None
            and record.latch == job.stop_latch
            and command_name(job.command) == self._disable_name
            and (
                job.stop_writes == 0
                or (
                    record.first_claim_ns is None
                    and not self._disable_job_live_locked(record.latch)
                )
            )
        ):
            self._disable_outstanding = None

    def _note_stop_drag_settled_locked(self, job: Job, *, answered: bool) -> None:
        """Rulings 134, 135(a) and 137(b): a ``StopDrag()`` of the present latch whose exchange
        ended, or that was dropped: fresh feedback after now that shows drag mode on is drag mode
        that came on after it (``_drag_on_under_stop_locked``). Every end is recorded as
        ``ended`` (the restart from rest, Clear Stop's guard); only one that was answered, or
        dropped (``answered``), as ``settled`` too (the one more while in progress): one that
        was written and not answered (a reply timeout, or closed on its second write) is not.
        Ruling 141(d), FS-N2: each record names the job by its order of issue (``stop_seq``) and
        keeps the latest-issued one of the latch, so that an earlier job ending late never
        hides the end of a later one."""
        if (
            job.stop_latch is not None
            and job.stop_latch == self._stop_latches
            and command_name(job.command) == self._stop_drag_name
        ):
            mark = (job.stop_latch, job.stop_seq, _now_ns())
            ended = self._stop_drag_ended
            if ended is None or ended[0] != job.stop_latch or ended[1] <= job.stop_seq:
                self._stop_drag_ended = mark
            settled = self._stop_drag_settled
            if answered and (
                settled is None or settled[0] != job.stop_latch or settled[1] <= job.stop_seq
            ):
                self._stop_drag_settled = mark

    def _note_stop_unwanted_locked(self, job: Job, channel: DashboardChannel) -> None:
        """Log (after the lock is released) a Stop job dropped by ruling 86."""
        self._note_stop_log_locked(
            "a Stop command was no longer wanted and was not sent", job, channel
        )

    def _note_stop_log_locked(self, text: str, job: Job, channel: DashboardChannel) -> None:
        """Queue one INFO line about a Stop job; it is logged after the state lock is released."""
        self._pending_logs.append(
            (logging.INFO, text, {"command": job.command, "channel": channel})
        )

    def _release_unwritten(self, attempt: _ClaimAttempt | None) -> None:
        """A claim this worker will not write (the core is stopping): ended as never written."""
        if attempt is None or attempt[0] is None:
            return
        with self._state_lock:
            self._end_stop_exchange_locked(attempt[0], None)
        self._flush_events()

    def _carry_stop_job(
        self,
        client: ReadOnlyDashboard,
        claim: _StopClaim,
        channel: DashboardChannel,
        *,
        claim_next: bool = True,
    ) -> tuple[str | None, _ClaimAttempt]:
        """Write one claimed ``STOP`` job and end its exchange (core.md 4.4, ruling 127).

        After the claim: for ``ResetRobot()`` the fence wait and ruling 86's second check (with
        the stopping flag) and its time of writing; then the transport call. No lock is held
        across the wait or the call. The end of the exchange is recorded by the transport's
        outcome, in one state-lock section that also makes this worker's next claim when its
        connection is still usable (``claim_next``), or marks the reserved connection not up
        when it is not. Returns (a link reason when a ``DisableRobot()`` got no reply and the
        connection is gone, else None; the next claim attempt). Raises ``NotInTcpMode``,
        ``TransportError`` or ``ProtocolError`` when the connection failed, after the end of
        the exchange has been recorded.
        """
        job = claim.job
        if claim.fenced:
            if claim.write_after_ns is not None:
                _sleep_until_ns(claim.write_after_ns)
            with self._state_lock:
                if self._stopping.is_set():
                    self._end_stop_exchange_locked(claim, None)
                    return None, _NO_CLAIM
                if not self._stop_write_wanted_locked(job):
                    self._end_stop_exchange_locked(claim, "unwanted")
                    attempt = (
                        self._claim_stop_locked(channel, _now_ns()) if claim_next else _NO_CLAIM
                    )
                    return None, attempt
                claim.written_ns = _now_ns()
        local = self._local
        local.last_outcome = None
        ended: str | None = None
        usable = False
        lost: str | None = None
        attempt = _NO_CLAIM
        try:
            if command_name(job.command) == self._disable_name and isinstance(
                client, ControlDashboard
            ):
                if self._exchange(client.disable_robot, job.origin, channel) == "no_reply":
                    # The channel is closed now (protocol.md 4.2); confirmed from feedback.
                    if channel == "main":
                        self._disable_closed_link = True
                    ended = getattr(local, "last_outcome", None)
                    lost = "reply_timeout" if ended == "timeout" else "closed_by_robot"
                else:
                    ended = "reply"
                    usable = True
            else:
                self._exchange(lambda: client.send(job.command), job.origin, channel)
                ended = "reply"
                usable = True
        except CommandRejected:
            ended = "reply"  # a rejection fails only this job
            usable = True
        except CommandNotAllowed:
            # Never sent: the client's allow-list (the phase lock at the socket) refused it.
            _log.warning(
                "robot %s: the dashboard client refused %s; nothing was sent",
                self.robot_id,
                job.command,
                extra={"robot_id": self.robot_id},
            )
            ended = "not_allowed"
            usable = True
        finally:
            if ended is None:
                ended = getattr(local, "last_outcome", None)
            with self._state_lock:
                self._end_stop_exchange_locked(claim, ended)
                if usable and claim_next:
                    attempt = self._claim_stop_locked(channel, _now_ns())
                elif not usable and channel == "stop":
                    self._stop_channel_up = False  # this connection is gone
        return lost, attempt

    def _fence_before_reset(self) -> None:
        """Rulings 77 and 83, on the thread about to write ``ResetRobot()``; never under the
        state lock: set the motion sink's fence and read the stamp of the last ``ServoJ`` under
        the sink's lock, then sleep to one tick period after it (at once if none was written).
        Nothing reaches the motion connection after the fence is set, so the wait is at most one
        tick period whatever the motion thread does meanwhile."""
        sink = self._servo_sink
        if sink is None:
            return
        last_ns = sink.fence()
        if last_ns is not None:
            _sleep_until_ns(last_ns + _RESET_AFTER_SERVOJ_NS)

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
        """``ControlDashboard`` with the power commands when ``power`` is granted (and the drag
        commands when ``drag`` is too, and the Modbus commands when ``gripper`` is and an end
        effector is configured, M6), else the read-only client: the phase lock enforced at the
        socket (core.md 3.1). The Modbus commands are on this main client's list only, never on
        the reserved Stop connection's (M6 section 8.3)."""
        if self._power:
            commands = self._control_commands()
            if self._gripper:
                commands |= MODBUS_COMMANDS
            return ControlDashboard(channel, extra_commands=commands)
        return ReadOnlyDashboard(channel, reply_timeout_s=REPLY_TIMEOUT_S)

    def _control_commands(self) -> frozenset[str]:
        """The allow-list beyond the read-only commands: ``DRAG_COMMANDS`` only with ``drag``
        granted (M6 section 8.2), for the main and the reserved Stop connection alike."""
        return POWER_COMMANDS | DRAG_COMMANDS if self._drag else POWER_COMMANDS

    def _serve_dashboard(self, client: ReadOnlyDashboard) -> str | None:
        """Bring the link up with ``RobotMode()``, then serve jobs. Returns the failure reason.

        Nothing is written once the core has been told to stop, not even this connection's
        ``RobotMode()``: the flag is read after ``connect()`` has returned and immediately
        before every request (core.md 4.4, BOARD.md ruling 127(h)). ``STOP`` jobs are taken
        only by a claim (``_claim_stop_locked``), before any other job.
        """
        if self._stopping.is_set():
            return None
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
            # reached at rest (BOARD.md, rulings after the Phase 1 and 2 review, ruling 8),
            # except the owed reset of the current fault latch (ruling 114(a)).
            if not self._stop_jobs_wanted_locked():
                for job in self._jobs.drop_class(JobClass.STOP):
                    if self._owed_reset_job_locked(job):
                        self._jobs.put(job)  # the class was just emptied: order is kept
                    else:
                        self._drop_stop_job_locked(job, "main")
            self._set_link_locked("dashboard", LinkState.UP, None, now_ns, attempts=0, next_ns=None)
            self._jobs.put(Job(JobClass.QUERY, get_error_id_command(), "server"))
            self._next_poll_ns = now_ns + self._poll_period_ns
            self._publish_locked(now_ns)
            self._wake_stop_workers()
        self._flush_events()
        attempt: _ClaimAttempt | None = None
        try:
            while True:
                if self._stopping.is_set():
                    return None  # a claim held in ``attempt`` is released below
                try:
                    if attempt is None:
                        with self._state_lock:
                            attempt = self._claim_stop_locked("main", _now_ns())
                    claim, hold_ns = attempt
                    attempt = None
                    if claim is not None:
                        lost, attempt = self._carry_stop_job(client, claim, "main")
                        self._flush_events()
                        if lost is not None:
                            return lost
                        continue
                    if hold_ns is not None:
                        _sleep_until_ns(hold_ns)  # the order wait (ruling 127, R4 and R11)
                        continue
                    job = self._jobs.get(_WAIT_SLICE_S, skip_stop=True)
                    if job is None:
                        continue  # woken (a kick) or nothing came: try a claim first
                    if self._stopping.is_set():
                        self._jobs.put_front(job)  # reported unsent at the exit
                        return None
                    lost = self._run_job(client, job, "main")
                except NotInTcpMode as exc:
                    return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
                except (TransportError, ProtocolError) as exc:
                    return _transport_reason(exc)
                if lost is not None:
                    return lost
        finally:
            # Ruling 137(f): a claim made in an end-of-exchange section and not yet carried is
            # released on every way out, also when a log handler or the event bus raised in
            # ``_flush_events`` (else Clear Stop would be refused for ever).
            self._release_unwritten(attempt)

    def _run_job(
        self, client: ReadOnlyDashboard, job: Job, channel: DashboardChannel
    ) -> str | None:
        """Send one job and report its reply to its operation.

        Returns a link reason when the request ended the connection without raising (a disable
        that got no reply); raises ``NotInTcpMode``, ``TransportError`` or ``ProtocolError``
        when the connection failed. A rejected or refused command fails only this job. A job
        whose request was never written is unsent, not unanswered: on the main connection it
        goes back to the front of the queue, where the link loss that follows decides its fate
        under the state lock (``_drop_unsent_locked``; BOARD.md, rulings after the second
        Phase 2 review, ruling 17). A ``STOP`` job handed in here is claimed as it is and
        carried as a claimed job (``_carry_stop_job``); the workers take ``STOP`` jobs only by
        a claim from the queue (BOARD.md ruling 127). An operation's command is checked under
        the state lock just before it is written (``_operation_job_wanted_locked``); from that
        section to the end of its exchange it is the command in flight that a Stop latch may
        interrupt (``_operation_exchange``, BOARD.md ruling 143(a)).
        """
        if job.operation_id is not None:
            with self._state_lock:
                if not self._operation_job_wanted_locked(job):
                    return None  # its operation has ended, or Stop: nothing is sent for it
                exchange = _OperationExchange(job.command, written_ns=_now_ns())
                self._operation_exchange = exchange
            replied = False
            try:
                lost = self._send_command_job(client, job, channel)
                replied = getattr(self._local, "last_outcome", None) == "reply"
                return lost
            finally:
                # Ruling 143(a): the end of its exchange in any way, raised errors included.
                # Ruling 145(a): the transport's outcome tells written (anything but none and
                # send_failed) from not; ``replied`` (returned with a reply) from the rest.
                outcome = getattr(self._local, "last_outcome", None)
                with self._state_lock:
                    exchange.ended_ns = _now_ns()
                    if (
                        not replied
                        and outcome not in (None, "send_failed")
                        and command_name(job.command) == self._start_drag_name
                    ):
                        exchange.hold_until_ns = exchange.written_ns + _DRAG_START_HOLD_NS
                    if self._operation_exchange is exchange:
                        self._operation_exchange = None
        if job.register is not None:
            self._run_register_job(client, job, channel)
            return None
        if job.waiter is not None:
            return self._run_query_job(client, job, channel)
        if job.job_class is JobClass.STOP:
            with self._state_lock:
                claim = self._claim_job_locked(job, channel, _now_ns())
            if claim is None:
                self._flush_events()
                return None  # ruling 86: the sequence no longer wants it; nothing is written
            lost, _ = self._carry_stop_job(client, claim, channel, claim_next=False)
            self._flush_events()
            return lost
        return self._send_command_job(client, job, channel)

    def _send_command_job(
        self, client: ReadOnlyDashboard, job: Job, channel: DashboardChannel
    ) -> str | None:
        """``_run_job`` for a plain command (an operation's, a query of the server's, a poll):
        send it and report its reply; the returns and raises of ``_run_job``."""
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
                if name == self._reset_name:
                    # Rulings 77 and 83 (a Stop job's reset is fenced in its claim).
                    self._fence_before_reset()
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

    def _operation_job_wanted_locked(self, job: Job) -> bool:
        """An operation's command may be written now (BOARD.md ruling 130(f)), under the state
        lock just before it is written: its operation is still the pending one, and, unless that
        is a disable, no Stop has been latched since the command was queued. A Stop latch ends
        every pending operation but a disable (``_latch_locked``: failed, ``stopped``), whose
        ``DisableRobot()`` the table allows under a latched Stop (guard G4) and which continues
        through a latch (ruling 11); a held-back command is simply not written, its operation
        having ended there."""
        pending = self._pending
        if pending is None or job.operation_id != pending.operation.operation_id:
            return False
        if pending.operation.kind is OperationKind.DISABLE:
            return True
        return job.queued_latch == self._stop_latches

    def _run_query_job(
        self, client: ReadOnlyDashboard, job: Job, channel: DashboardChannel
    ) -> str | None:
        """A planner query (M5 section 7.1): send it and hand the reply body to its waiter.

        A waiter that has given up is not sent. A link failure is handed to the waiter as an
        error and raised for the worker, which marks the link down; the query is not re-queued.
        """
        waiter = job.waiter
        assert waiter is not None
        if waiter.cancelled:
            return None
        try:
            reply = self._exchange(lambda: client.send(job.command), job.origin, channel)
        except CommandRejected as exc:
            waiter.done("rejected", exc.error_id)
            return None
        except CommandNotAllowed:
            waiter.done("error", "the dashboard client refused the query")
            return None
        except (NotInTcpMode, TransportError, ProtocolError) as exc:
            waiter.done("error", type(exc).__name__)
            raise
        waiter.done("ok", reply.body)
        return None

    def _register_numbers_hold_locked(self, job: Job, *, write: bool) -> bool:
        """The numbers a gripper exchange was built on are still the present ones (BOARD.md
        rulings 130(a), 130(c) and 134): the dashboard connection for any exchange (an index is
        never used on another connection than the one that made it); for a write also the Stop
        latch number (no latch set, and perhaps cleared, since) and the stream number (no stream
        admitted, and perhaps ended, since)."""
        if job.queued_connection != self._dashboard_connections:
            return False
        return not write or (
            job.queued_latch == self._stop_latches and job.queued_stream == self._streams_admitted
        )

    def _run_register_job(
        self, client: ReadOnlyDashboard, job: Job, channel: DashboardChannel
    ) -> None:
        """A gripper exchange (M6 section 8.3), checked once more just before it is written:
        under the state lock the conditions of ``_register_refusal_locked``, the numbers the job
        was built on (``_register_numbers_hold_locked``) and the waiter's claim, so that no
        exchange queued before a stream was admitted or Stop was pressed is started during or
        after it, and none the manager gave up on is sent. The outcome is handed to the waiter
        (ruling 130(g)): ErrorID other than 0 ``rejected``; the connection closed under it
        ``closed``; no reply in time or an unusable reply ``timeout``; never written
        ``unsent``. A link failure is raised for the worker, which marks the link down; the job
        is not queued again."""
        waiter = job.register
        assert waiter is not None
        with self._state_lock:
            claimed = (
                self._register_refusal_locked(write=waiter.write) is None
                and self._register_numbers_hold_locked(job, write=waiter.write)
                and waiter.claim(_now_ns())
            )
        if not claimed:
            waiter.done(_UNSENT)
            return
        self._local.last_outcome = None
        try:
            reply = self._exchange(lambda: client.send(job.command), job.origin, channel)
        except CommandRejected as exc:
            waiter.done(ExchangeOutcome("rejected", error_id=exc.error_id))
            return
        except CommandNotAllowed:
            # Never sent: the client's allow-list (the phase lock at the socket) refused it.
            _log.warning(
                "robot %s: the dashboard client refused %s; nothing was sent",
                self.robot_id,
                job.command,
                extra={"robot_id": self.robot_id},
            )
            waiter.done(_UNSENT)
            return
        except NotInTcpMode, TransportError, ProtocolError:
            # Ruling 130(g), by the transport's outcome alone, never by timing: ``closed`` (the
            # peer closed or reset the connection after the write, before a reply; the channel
            # is closed by then) is the lost link and is reported ``closed``; ``timeout`` (no
            # reply within the reply timeout on a connection open until then; the transport
            # closes it afterwards, as a consequence) and a reply that came but could not be
            # used (``reply``: malformed, or not in TCP mode) are the exchange's own failure
            # and are reported ``timeout`` (gripper.md 4's class); never written ``unsent``.
            outcome = getattr(self._local, "last_outcome", None)
            if outcome in (None, "send_failed"):
                waiter.done(_UNSENT)
            elif outcome == "closed":
                waiter.done(ExchangeOutcome("closed"))
            else:
                waiter.done(ExchangeOutcome("timeout"))
            raise
        except BaseException:
            waiter.done(ExchangeOutcome("timeout"))  # an unexpected error: not a lost link
            raise
        waiter.done(ExchangeOutcome("ok", body=reply.body))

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
            # Ruling 89 (A7): the Stop sequence first, in its own guarded step, so that an
            # exception anywhere else in the cycle can never hold back its escalation.
            try:
                self._supervise_stop()
            except Exception:  # noqa: BLE001 - logged; the supervisor must keep running
                _log.exception(
                    "the Stop sequence of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )
            try:
                self._supervise()
            except Exception:  # noqa: BLE001 - logged; the supervisor must keep running
                _log.exception(
                    "the supervisor of robot %s failed",
                    self.robot_id,
                    extra={"robot_id": self.robot_id},
                )

    def _supervise_stop(self) -> None:
        """One supervisor cycle of the Stop sequence (motion.md 12), published at once."""
        now_ns = _now_ns()
        with self._state_lock:
            control_before = self._control
            self._advance_stop_locked(now_ns)
            if self._control is not control_before or self._outbox:
                self._publish_locked(now_ns)
        self._flush_events()

    def _reconcile_motion_locked(
        self, now_ns: int, loop_streaming: bool, records: list[dict[str, Any]]
    ) -> None:
        """Ruling 89 (A8): the core's record of a running motion agrees with the loop.

        A cycle counts when the core shows a motion, the loop has no stream, and the motion was
        admitted at least ``_RECONCILE_GRACE_NS`` ago (the loop takes a start at its next tick,
        up to one tick period later, so a cycle before that proves nothing). After two such
        cycles in a row the motion is ended with fault ``internal`` (its ``motion`` event and a
        record of it, appended to ``records`` for the caller to keep), Stop is latched as a
        fault and an ``error`` notice is published.
        """
        motion = self._control.motion
        admitted_ns = self._motion_admitted_ns
        if (
            motion is None
            or loop_streaming
            or admitted_ns is None
            or now_ns - admitted_ns < _RECONCILE_GRACE_NS
        ):
            self._no_stream_cycles = 0
            return
        self._no_stream_cycles += 1
        if self._no_stream_cycles < _RECONCILE_CYCLES:
            return
        self._no_stream_cycles = 0
        self._core_ended_id = motion.motion_id
        self._abort_stream_locked("internal", motion)  # a start still in the mailbox is refused
        row: dict[str, Any] = {
            "motion_id": motion.motion_id,
            "kind": motion.kind,
            "owner_client_id": motion.owner_client_id,
            "end_reason": "fault",
            "fault": "internal",
            "fault_detail": {"reason": "the motion loop had no stream for this motion"},
            "aborted": True,
            "ended_ns": now_ns,
            "robot_id": self.robot_id,
            "recorded_by": "core",
        }
        self._motion_ended_locked(row, now_ns)
        records.append(row)
        self._latch_locked(
            "internal",
            "Stop latched: the server showed a motion that the motion loop was not running "
            "(internal).",
            now_ns,
            client_id=None,
            fault=True,
        )
        self._event(
            "notice",
            "error",
            "Internal error: the server showed a motion that the motion loop was not running. "
            "The motion was ended and Stop was set.",
            {"code": "motion_state_mismatch"},
        )

    def _watch_motion_thread_locked(
        self, now_ns: int, loop_streaming: bool, records: list[dict[str, Any]]
    ) -> None:
        """Ruling 114(e): the motion thread watched from outside.

        The loop finds its own lateness only when it runs again. If the loop has an active
        stream, the motion sink is not fenced (a fenced sink writes nothing by design: a Stop is
        already in hand), the core shows a motion, and nothing was written to the motion
        connection for longer than ``_LOOP_WATCH_NS`` (measured from the sink's stamp of the
        last ``ServoJ``, or from the admission for a stream that has not sent yet), the motion
        is ended in the core as the reconciliation ends one (ruling 89), with fault
        ``loop_stalled``, and Stop is latched as a fault with that cause (the fence, then
        ``ResetRobot()``). The loop's own report, when it runs again, is the late record of that
        motion (``superseded_by_core``). Attribute reads only; never waits for the motion thread.
        """
        loop = self._loop
        sink = self._servo_sink
        motion = self._control.motion
        admitted_ns = self._motion_admitted_ns
        if (
            not loop_streaming
            or loop is None
            or not loop.stream_active  # a stream the loop has ended since the cycle began
            or sink is None
            or sink.fenced
            or motion is None
            or admitted_ns is None
        ):
            return
        sent_ns = sink.last_send_ns
        since_ns = admitted_ns if sent_ns is None or sent_ns < admitted_ns else sent_ns
        gap_ns = now_ns - since_ns
        if gap_ns <= _LOOP_WATCH_NS:
            return
        self._core_ended_id = motion.motion_id
        self._abort_stream_locked("loop_stalled", motion)  # a start still in the mailbox too
        detail: dict[str, Any] = {
            "reason": "the motion loop wrote nothing to the motion connection",
            "gap_s": gap_ns / _NS_PER_S,
            "limit_s": _LOOP_WATCH_NS / _NS_PER_S,
        }
        row: dict[str, Any] = {
            "motion_id": motion.motion_id,
            "kind": motion.kind,
            "owner_client_id": motion.owner_client_id,
            "end_reason": "fault",
            "fault": "loop_stalled",
            "fault_detail": detail,
            "aborted": True,
            "ended_ns": now_ns,
            "robot_id": self.robot_id,
            "recorded_by": "core",
        }
        self._motion_ended_locked(row, now_ns)
        records.append(row)
        self._latch_locked(
            "loop_stalled",
            "Stop latched: the motion loop wrote nothing to the robot for longer than its limit "
            "(loop_stalled).",
            now_ns,
            client_id=None,
            fault=True,
        )
        self._pending_logs.append(
            (logging.WARNING, "motion fault loop_stalled", {"cause": "loop_stalled", **detail})
        )

    def _supervise(self) -> None:
        """One supervisor cycle after the Stop sequence's own guarded step (``_supervise_stop``,
        ruling 89 A7): links, polls, the operation; with motion, the reconciliation of the
        core's motion with the loop (ruling 89 A8), the watch on the motion thread (ruling
        114(e)); the settle window; the drag rules (M6; a ``drag_stop`` they ask for is
        submitted once the state lock is released); external control; the motion link and plans;
        publication; idle; the orientation verifier. The records of motions the core ended are
        kept after the state lock is released, also when a later step raised (ruling 114(c))."""
        go_events: Mapping[Port, threading.Event] = {
            "dashboard": self._dashboard_go,
            "feedback": self._feedback_go,
        }
        loop = self._loop
        # Read before the state lock: the loop's own attribute, never waits for the motion thread.
        loop_streaming = loop is not None and loop.stream_active
        now_ns = _now_ns()
        idle_for: int | None = None
        drag_end: str | None = None
        records: list[dict[str, Any]] = []
        try:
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
                    # The reserved Stop connection is polled like the main link (ruling 3), so a
                    # dead connection is found before a Stop needs it.
                    self._stop_jobs.put(Job(JobClass.POLL, robot_mode_command(), "poll"))
                    self._next_stop_poll_ns = now_ns + self._poll_period_ns
                control_before = self._control
                self._advance_operation_locked(now_ns)
                if self._motion_enabled:
                    self._reconcile_motion_locked(now_ns, loop_streaming, records)
                    self._watch_motion_thread_locked(now_ns, loop_streaming, records)
                # Before external control: a settle time that ran out is our fault (ruling 59).
                # Also without motion: drag mode of ours opens the window too (gripper.md 11.2).
                self._supervise_settle_locked(now_ns)
                # M6 (gripper.md 11.3): the drag rules, before external control.
                drag_end = self._supervise_drag_locked(now_ns)
                self._detect_external_locked(now_ns)
                if self._motion_enabled:
                    self._supervise_motion_locked(now_ns)
                if (
                    self._control is not control_before
                    or self._outbox
                    or self._at_rest_locked(self._view, self._control, now_ns)
                    is not (self._control_view is not None and self._control_view.at_rest)
                    or now_ns - self._last_publish_ns >= REPUBLISH_AFTER_S * _NS_PER_S
                ):
                    self._publish_locked(now_ns)
                idle_for = self._idle_due_locked(now_ns)
        finally:
            # Ruling 114(c): a record made in this cycle is kept also when a later step of
            # the cycle raised; outside the state lock (it is handed to the record writer).
            for row in records:
                self._keep_motion_record(row)
        self._flush_events()
        if drag_end is not None:
            self._submit_drag_end(drag_end)
        if idle_for is not None:
            self._idle_disable(idle_for)
        if self._motion_enabled:
            self._verifier_cycle += 1
            if self._verifier_cycle >= VERIFIER_EVERY_CYCLES:
                self._verifier_cycle = 0
                self._run_verifier()

    # ------------------------------------------------------------------ reserved Stop connection

    def _stop_worker_main(self) -> None:
        """``reserve_stop_connection`` (M4 section 7.1): a second channel for ``STOP`` jobs only.

        It connects only while the main dashboard link is up, and counts as up only after a
        ``RobotMode()`` answer; while up it is polled like the main link (BOARD.md, rulings
        after the Phase 1 and 2 review, ruling 3). It claims ``STOP`` jobs from the robot's one
        Stop queue, which the main worker claims from too (core.md 4.4, BOARD.md ruling 127);
        nothing is handed from one connection to the other. "Up" and "a request in flight" are
        kept under the state lock. Its failures never change a ``LinkStatus``.
        """
        failures = 0
        while not self._stopping.is_set():
            if self._links["dashboard"].state is not LinkState.UP:
                self._sleep_unless_stopping(_WAIT_SLICE_S)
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
                self._sleep_unless_stopping(_retry_delay_s(failures, exc.reason))
                continue
            if self._stopping.is_set():
                # Ruling 127(h): a connect that returns after the stop was requested is closed
                # with nothing written.
                channel.close()
                break
            self._stop_connections += 1
            client = ControlDashboard(channel, extra_commands=self._control_commands())
            reason: str | None = None
            came_up = False
            try:
                reason = self._stop_channel_up_check(client)
                if reason is None and not self._stopping.is_set():
                    came_up = True
                    with self._state_lock:
                        self._stop_channel_up = True
                        self._stop_channel_busy = False
                        self._stop_channel_order_wait = False
                        self._next_stop_poll_ns = _now_ns() + self._poll_period_ns
                        self._wake_stop_workers()
                    reason = self._serve_stop_channel(client)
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
                    # Not up from here on: the main worker claims the head (ruling 127). This
                    # connection's polls are dropped.
                    self._stop_channel_up = False
                    self._stop_channel_busy = False
                    self._stop_channel_order_wait = False
                    self._next_stop_poll_ns = None
                    self._stop_jobs.clear(keep_stop=False)
                    self._wake_stop_workers()
                self._flush_events()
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
            self._sleep_unless_stopping(_retry_delay_s(failures, reason))

    def _sleep_unless_stopping(self, delay_s: float) -> None:
        """Sleep ``delay_s`` to an absolute ``perf_counter_ns`` deadline with ``time.sleep``, in
        slices of at most ``_STOPPING_SLICE_S``, returning early once the core is told to stop
        (BOARD.md ruling 141(e); never ``Event.wait(timeout)``, which rounds to about 15 ms on
        Windows). The slice is the supervisor's period, 20 ms: the flag is seen within one
        supervisor cycle, the reserved worker's exit adds at most that to ``stop()`` (whose
        budget is 3 s), and the length of the delay is unchanged."""
        deadline_ns = _now_ns() + round(delay_s * _NS_PER_S)
        while not self._stopping.is_set():
            remaining_ns = deadline_ns - _now_ns()
            if remaining_ns <= 0:
                return
            time.sleep(min(remaining_ns / _NS_PER_S, _STOPPING_SLICE_S))

    def _stop_channel_up_check(self, client: ControlDashboard) -> str | None:
        """``RobotMode()`` on the fresh reserved channel; None when answered with ErrorID 0.
        Nothing is written once the core has been told to stop (ruling 127(h)): None then, and
        the caller does not bring the channel up."""
        if self._stopping.is_set():
            return None
        try:
            self._exchange(client.robot_mode, "server", "stop")
        except NotInTcpMode as exc:
            return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
        except CommandRejected:
            return "protocol_error"
        except (TransportError, ProtocolError) as exc:
            return _transport_reason(exc)
        return None

    def _serve_stop_channel(self, client: ControlDashboard) -> str | None:
        """Claim and write ``STOP`` jobs, and write this connection's own polls, until the
        channel fails (its reason) or the unit stops (None).

        A claim is tried before every poll (ruling 127, R2); a poll is started in the same
        state-lock section that found nothing to claim, with the connection marked as having a
        request in flight, so that the main worker claims meanwhile. This connection carries
        nothing else (R9).
        """
        attempt: _ClaimAttempt | None = None
        try:
            while True:
                if self._stopping.is_set():
                    return None  # a claim held in ``attempt`` is released below
                try:
                    if attempt is None:
                        with self._state_lock:
                            attempt = self._claim_stop_locked("stop", _now_ns())
                    claim, hold_ns = attempt
                    attempt = None
                    if claim is not None:
                        lost, attempt = self._carry_stop_job(client, claim, "stop")
                        self._flush_events()
                        if lost is not None:
                            # A disable that was written and got no reply: not a failure
                            # (protocol.md 4.2); the Stop sequence confirms it from feedback.
                            # This channel reconnects.
                            return lost
                        continue
                    if hold_ns is not None:
                        _sleep_until_ns(hold_ns)  # the order wait (ruling 127, R4 and R11)
                        continue
                    job = self._stop_jobs.get(_WAIT_SLICE_S)
                    if job is None:
                        continue  # woken (a kick) or nothing came: try a claim first
                    with self._state_lock:
                        attempt = self._claim_stop_locked("stop", _now_ns())
                        start_poll = attempt == _NO_CLAIM and not self._stopping.is_set()
                        if start_poll:
                            self._stop_channel_busy = True
                            self._wake_stop_workers()  # the main worker claims meanwhile
                    if not start_poll:
                        self._stop_jobs.put_front(job)  # a Stop job first; the poll after it
                        continue
                    lost, attempt = self._run_stop_poll(client, job)
                    if lost is not None:
                        return lost
                except NotInTcpMode as exc:
                    return "tcp_mode_closed" if exc.form == "closed" else "tcp_mode_reply"
                except (TransportError, ProtocolError) as exc:
                    return _transport_reason(exc)
        finally:
            # Ruling 137(f): as in ``_serve_dashboard``, a claim not yet carried is released
            # on every way out.
            self._release_unwritten(attempt)

    def _run_stop_poll(
        self, client: ControlDashboard, job: Job
    ) -> tuple[str | None, _ClaimAttempt]:
        """One poll of the reserved connection (``RobotMode()``). Its end is recorded in one
        state-lock section with the next claim (ruling 127, R3 and R11); a poll that failed
        marks the connection not up there, and its error is raised."""
        ok = False
        lost: str | None = None
        attempt = _NO_CLAIM
        try:
            lost = self._run_job(client, job, "stop")
            ok = lost is None
        finally:
            with self._state_lock:
                self._stop_channel_busy = False
                if ok:
                    attempt = self._claim_stop_locked("stop", _now_ns())
                else:
                    self._stop_channel_up = False
                self._wake_stop_workers()
        return lost, attempt

    # ------------------------------------------------------------------ recording figures

    def _recording_main(self) -> None:
        # Ruling 150(d): sleeps to an absolute deadline, in slices that see the stopping flag
        # (at most ``_STOPPING_SLICE_S``, 20 ms, after ``stop()`` sets it); never Event.wait.
        while True:
            self._sleep_unless_stopping(RECORDING_REFRESH_S)
            if self._stopping.is_set():
                return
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
        """Monitoring, recording, power, joint jog, Cartesian steps, saved points, go-to, drag
        mode and the gripper (for a robot, ``create`` takes ``gripper`` away when its configured
        end-effector driver does not implement it, M6 section 8.3)."""
        return frozenset(
            {
                Capability.MONITOR,
                Capability.RECORD,
                Capability.POWER,
                Capability.JOG,
                Capability.STEP,
                Capability.POINTS,
                Capability.GOTO,
                Capability.DRAG,
                Capability.GRIPPER,
            }
        )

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
        server_instance_id: str | None = None,
    ) -> RobotCore:
        """Build the robot's core. Reads the alarm tables and the motion calibration (motion.md
        16; a simulated robot always uses the provisional values); opens no socket.

        ``server_instance_id`` is the server run's id, carried by every motion record (ruling
        94(a)). A simulated robot's records file is kept apart from a real robot's (ruling
        94(b), ``motion_records_path``)."""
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
        cap_deg_s = config.limits.joint_speed_cap_deg_s
        calibration = Calibration(
            Thresholds(joint_speed_cap_deg_s=cap_deg_s), CalibratedTimes(), PROVISIONAL
        )
        if not simulated and _MOTION_CAPABILITIES & granted & implemented:
            # Only this robot's own file is read (BOARD.md ruling 62), and its thresholds are
            # checked at the configured joint speed cap (ruling 61).
            calibration = load_calibration(data_dir, robot, joint_speed_cap_deg_s=cap_deg_s)
            for problem in calibration.problems:
                events.publish(
                    kind="notice",
                    level="error",
                    robot_id=robot.id,
                    message=_ascii(
                        f"The motion calibration cannot be used ({problem}); the provisional "
                        "values are in use."
                    ),
                    data={"code": "calibration_unusable"},
                )
            if calibration.refusal is not None:
                events.publish(
                    kind="notice",
                    level="error",
                    robot_id=robot.id,
                    message=_ascii(
                        f"The motion calibration of robot {robot.id} does not fit the configured "
                        f"joint speed cap of {cap_deg_s:g} deg/s ({calibration.refusal}). Motion "
                        "is unavailable for this robot until the calibration or the cap in "
                        "config.yaml is changed and the dashboard is started again."
                    ),
                    data={"code": "calibration_inconsistent"},
                )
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
            joint_speed_cap_deg_s=cap_deg_s,
            tool_speed_cap_mm_s=config.limits.tool_speed_cap_mm_s,
            thresholds=calibration.thresholds,
            calibrated=calibration.times,
            calibration_source=calibration.source,
            motion_refused=calibration.refusal is not None,
            motion_records_path=motion_records_path(data_dir, robot.id, simulated=simulated),
            server_instance_id=server_instance_id,
            end_effector_driver=end_effector if description is not None else None,
            data_dir=data_dir,
        )


DOBOT_CR_V3_DRIVER: Final[DobotCrV3Driver] = DobotCrV3Driver()
