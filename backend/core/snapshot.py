"""Immutable records published by the per-robot core (core.md sections 4.2 and 5).

Every record is a frozen dataclass of plain values, so a snapshot can cross from a control thread
to the web layer by reference without copying or locking.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, Literal

from backend.robot.alarms import DescribedAlarm
from backend.robot.feedback import FeedbackPacket
from backend.robot.wire import ErrorIds

if TYPE_CHECKING:
    # Imported for annotations only: both modules import this one.
    from backend.core.recording import RecordingInfo
    from backend.core.state_machine import RobotState

__all__ = [
    "AlarmView",
    "ControlView",
    "FeedbackView",
    "HealthCounters",
    "LinkState",
    "LinkStatus",
    "PlotSample",
    "RobotSnapshot",
    "StopPhase",
    "StopView",
    "link_message",
]

Float6 = tuple[float, float, float, float, float, float]


class LinkState(Enum):
    """The state of one port's connection (core.md 4.2)."""

    OFF = "off"
    CONNECTING = "connecting"
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True, slots=True)
class LinkStatus:
    """One port's connection status (core.md 4.2)."""

    port: Literal["dashboard", "feedback", "motion"]
    state: LinkState
    reason: str | None  # a reason of core.md 4.2
    since_ns: int
    attempts: int  # consecutive failures
    next_attempt_ns: int | None


class StopPhase(Enum):
    """How far the stop sequence has got."""

    PLANNED_STOP = "planned_stop"
    RESET_ROBOT = "reset_robot"
    DISABLE_ROBOT = "disable_robot"
    ESTOP_REQUIRED = "estop_required"
    AT_REST = "at_rest"


_TCP_MODE_TEXT: Final[str] = (
    "The robot is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch "
    "the robot to TCP/IP secondary development mode, then close DobotStudio Pro. The dashboard "
    "will connect by itself."
)

# core.md 4.2, the message column; {host} and {port} are filled in by link_message.
_LINK_MESSAGES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "phase_locked": (
            "Phase 0 has not been passed on this robot, so the dashboard will not connect to it. "
            "Run the preflight tool, then mark Phase 0 as passed with the phase command."
        ),
        "not_needed": "",
        "starting": "Connecting to the robot.",
        "refused": (
            "The robot at {host} refused a connection on port {port}. Check that the robot is "
            "powered on and has finished starting."
        ),
        "timeout": (
            "No answer from {host} on port {port}. Check the network cable, that this PC has a "
            "192.168.5.x address, and that the robot is powered on."
        ),
        "unreachable": (
            "Could not connect to {host}:{port}. Check the network cable and this PC's network "
            "settings."
        ),
        "tcp_mode_closed": _TCP_MODE_TEXT,
        "tcp_mode_reply": _TCP_MODE_TEXT,
        "closed_by_robot": (
            "The robot closed the connection on port {port}. Close DobotStudio Pro and any other "
            "program connected to the robot. Reconnecting."
        ),
        "reply_timeout": "The robot stopped answering on port {port}. Reconnecting.",
        "protocol_error": (
            "The robot sent an answer this software does not understand. Reconnecting."
        ),
        "stream_stalled": (
            "Status packets from the robot stopped. Check the network cable. Reconnecting."
        ),
        "stream_invalid": (
            "The robot's status packets are not in the expected format. Reconnecting."
        ),
        "shutdown": "The dashboard is shutting down.",
    }
)


def link_message(reason: str | None, *, host: str, port: int) -> str:
    """The operator message for a link reason of core.md 4.2, with host and port filled in.

    ``None`` (a link with no reason, such as one that is up) gives ``""``, as does
    ``not_needed``, whose message the table leaves empty. An unknown reason raises ``ValueError``.
    """
    if reason is None:
        return ""
    try:
        template = _LINK_MESSAGES[reason]
    except KeyError:
        raise ValueError(f"Unknown link reason {reason!r}.") from None
    return template.format(host=host, port=port)


@dataclass(frozen=True, slots=True)
class FeedbackView:
    """One decoded packet with what the tracker learned about it (core.md 4.3 and 5)."""

    packet: FeedbackPacket
    packet_seq: int  # valid packets of this robot since server start: 1, 2, 3 ...
    connection: int  # feedback connection number: 1, 2, 3 ...
    t_rx_ns: int  # receive time, time.perf_counter_ns()
    lag_ms: float
    controller_dt_ms: int


@dataclass(frozen=True, slots=True)
class AlarmView:
    """The robot's alarms as last read with ``GetErrorID()``."""

    error_ids: ErrorIds | None  # None until the first GetErrorID() of this dashboard connection
    described: tuple[DescribedAlarm, ...]
    t_ns: int | None  # when the reply arrived
    flag_mismatch: bool  # the list and error_status disagree (preflight C09 rule)


@dataclass(frozen=True, slots=True)
class StopView:
    """The Stop latch."""

    latched: bool
    phase: StopPhase | None
    cause: str | None  # "operator", "tracking_error", "stalled", "stale_feedback", ...


@dataclass(frozen=True, slots=True)
class ControlView:
    """The server's own control record as published."""

    session_enabled: bool  # this server session's Enable has succeeded on this connection
    session_epoch: int  # +1 at every session reset; tokens are bound to it
    stop: StopView
    external_latched: bool
    external_reason: str | None
    speed_fraction: float  # 0.25 at server start
    # The two records below are not specified yet (core.md 5 names them only); None until M4/M5.
    operation: object | None  # OperationView: kind, id, t_start_ns, timeout_s
    motion: object | None  # MotionView: motion id, kind, RUNNING or STOPPING
    drag_ours: bool
    at_rest: bool


@dataclass(frozen=True, slots=True)
class HealthCounters:
    """Health counters of one robot (core.md 5)."""

    packets_total: int
    packet_rate_hz: float  # valid packets in the last 1.0 s
    resync_events: int
    bytes_discarded: int
    backlog_events: int
    packets_superseded: int
    timestamp_regressions: int
    clock_steps: int
    lag_ms_max_10s: float
    feedback_connections: int
    dashboard_connections: int
    exchanges_total: int
    exchange_failures: int
    recorder_dropped_rows: int
    plot_samples_dropped: int


@dataclass(frozen=True, slots=True)
class PlotSample:
    """The plotted values of one valid packet (core.md 5, plot samples)."""

    packet_seq: int
    t_rx_ns: int
    q_actual_deg: Float6
    qd_actual_deg_s: Float6
    i_actual: Float6
    motor_temperatures: Float6


@dataclass(frozen=True, slots=True)
class RobotSnapshot:
    """Everything published about one robot at one moment (core.md 5)."""

    robot_id: str
    seq: int
    t_ns: int  # time.perf_counter_ns() at publication
    state: RobotState
    reason: str | None  # core.md 7.2
    message: str  # plain words for the operator, ASCII, never empty
    dashboard: LinkStatus
    feedback_link: LinkStatus
    motion_link: LinkStatus
    feedback: FeedbackView | None  # the newest view; kept after a disconnect
    alarms: AlarmView
    control: ControlView
    # EndEffectorView is not specified yet (core.md 5 names it only). None: none configured.
    end_effector: object | None
    recording: RecordingInfo | None  # the active recording
    health: HealthCounters
