"""The fifteen checks of the preflight tool (docs/architecture/preflight.md section 5).

Single-threaded. The only way text reaches the robot is ``ReadOnlyDashboard``, whose allow-list
holds the seven read-only queries. Only the dashboard and feedback ports given are opened.
"""

import itertools
import logging
import math
import platform
import statistics
import struct
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any, Final, TextIO

from backend import __version__
from backend.robot.alarms import AlarmTable
from backend.robot.dashboard import ReadOnlyDashboard
from backend.robot.errors import (
    AlarmTableError,
    CommandRejected,
    ConnectFailed,
    ConnectionClosed,
    MalformedReply,
    NotInTcpMode,
    ReplyTimeout,
    RobotError,
)
from backend.robot.feedback import FeedbackPacket, decode
from backend.robot.modes import robot_mode_name, robot_type_name
from backend.robot.transport import Exchange, PacketStream, ReceivedChunk, TextChannel
from backend.robot.wire import ErrorIds, classify_echo, command_name, parse_reply
from backend.tools.preflight_report import CHECKS, CheckResult, Status
from backend.tools.rotation import (
    euler_to_quaternion,
    quaternion_error,
    rotation_angle_between_deg,
)

__all__ = ["Options", "Preflight"]

_log = logging.getLogger("cr3.tools.preflight")

CONNECT_TIMEOUT_S: Final[float] = 3.0
REPLY_TIMEOUT_S: Final[float] = 2.0
FIRST_BYTE_TIMEOUT_S: Final[float] = 1.0
STALL_S: Final[float] = 0.25
CROSS_CHECK_WINDOW_S: Final[float] = 0.1
SECOND_FEEDBACK_S: Final[float] = 0.5
SECOND_FEEDBACK_SLICE_S: Final[float] = 0.05
SECOND_FEEDBACK_MIN_PACKETS: Final[int] = 10
RATE_MIN_HZ: Final[float] = 112.5
RATE_MAX_HZ: Final[float] = 137.5
NOMINAL_DELTA_MS: Final[int] = 8
CORRUPT_FRACTION: Final[float] = 0.01
MOVING_SPEED_DEG_S: Final[float] = 0.05
QUATERNION_UNIT_TOLERANCE: Final[float] = 0.001
QUATERNION_MATCH: Final[float] = 0.001
# Cross-check tolerances: (joint deg, position mm, angle deg).
REST_TOLERANCES: Final[tuple[float, float, float]] = (0.01, 0.05, 0.01)
MOVING_TOLERANCES: Final[tuple[float, float, float]] = (2.0, 20.0, 2.0)
# Kinematics probe.
KIN_POSITION_MM: Final[float] = 0.05
KIN_ANGLE_DEG: Final[float] = 0.01
KIN_JOINT_DEG: Final[float] = 0.01
KIN_MEDIAN_LIMIT_MS: Final[float] = 10.0
KIN_STEPS_DEG: Final[tuple[float, ...]] = (0.5, 1.0, 2.0, 5.0)
# Conservative joint limits (deg) for J1 to J6; the controller's own limits may be tighter.
KIN_JOINT_LIMITS_DEG: Final[tuple[float, ...]] = (170.0, 125.0, 145.0, 170.0, 170.0, 170.0)
KIN_LIMIT_MARGIN_DEG: Final[float] = 5.0
FRAME_INDEX_MAX: Final[int] = 9
GRIPPER_RS485: Final[tuple[int, str, int]] = (115200, "N", 1)
UNSUPPORTED_COMMAND_ID: Final[int] = -10000
STRAIGHT_LINE_UNAVAILABLE: Final[str] = " Straight-line motion will be unavailable."

NOTE_PROMPTS: Final[tuple[tuple[str, str], ...]] = (
    ("controller_version", "Controller version shown in DobotStudio Pro: "),
    (
        "joint_limits",
        (
            "Joint limits J1 to J6 from DobotStudio Pro "
            "(for example: J1 -360..360, J2 -135..135, ...): "
        ),
    ),
    ("jog_settings", "Jog speed settings in DobotStudio Pro: "),
    ("playback_settings", "Playback speed settings in DobotStudio Pro: "),
    ("other", "Anything else worth recording: "),
)

Six = tuple[float, float, float, float, float, float]


@dataclass(frozen=True, slots=True)
class Options:
    """The command-line options of the preflight tool."""

    host: str
    dashboard_port: int
    feedback_port: int
    capture_s: float
    expect_robot_type: int
    out_dir: Path
    label: str
    notes: bool
    skip_kinematics: bool
    skip_multi_connection: bool


def _num(value: float | None, digits: int = 3) -> str:
    """Format a number for a message; ``n/a`` when it is unknown."""
    if value is None or not math.isfinite(value):
        return "n/a"
    return f"{value:.{digits}f}"


def _detail(exc: BaseException) -> str:
    """An exception message without its final full stop, for use inside a sentence."""
    text = str(exc).strip()
    return text.removesuffix(".") or "no further detail"


def _probe_detail(exc: RobotError) -> str:
    """A short description of a failed kinematics command, for C12's message."""
    if isinstance(exc, CommandRejected):
        return f"ErrorID {exc.error_id}"
    if isinstance(exc, ReplyTimeout):
        return f"no reply within {exc.timeout_s:g} s"
    if isinstance(exc, NotInTcpMode):
        return "an answer that it is not in TCP mode"
    if isinstance(exc, ConnectionClosed):
        return "a closed connection"
    if isinstance(exc, MalformedReply):
        return "a reply that could not be understood"
    return _detail(exc)


def _position_error_mm(a: Sequence[float], b: Sequence[float]) -> float:
    """Straight-line distance between the positions of two poses, mm."""
    return math.sqrt(sum((a[i] - b[i]) ** 2 for i in range(3)))


def _angle_error_deg(a: Sequence[float], b: Sequence[float]) -> float:
    """Angle of the relative rotation between the orientations of two poses, deg."""
    return rotation_angle_between_deg(a[3:6], b[3:6])


def _joint_error_deg(a: Sequence[float], b: Sequence[float]) -> float:
    """Largest absolute difference of six joint angles, deg."""
    return max(abs(a[i] - b[i]) for i in range(6))


def _percentile(sorted_values: Sequence[float], fraction: float) -> float:
    """Nearest-rank percentile of an ascending, non-empty sequence."""
    rank = max(1, math.ceil(fraction * len(sorted_values)))
    return sorted_values[rank - 1]


def _timing(values_ms: Sequence[float]) -> dict[str, Any]:
    """``{"count", "median", "p95", "max"}`` of reply times in ms."""
    if not values_ms:
        return {"count": 0, "median": None, "p95": None, "max": None}
    ordered = sorted(values_ms)
    return {
        "count": len(ordered),
        "median": statistics.median(ordered),
        "p95": _percentile(ordered, 0.95),
        "max": ordered[-1],
    }


def _error_ids_json(ids: ErrorIds | None) -> dict[str, Any] | None:
    """An ``ErrorIds`` as JSON-ready lists."""
    if ids is None:
        return None
    return {"controller": list(ids.controller), "servo": [list(s) for s in ids.servo]}


def _alarm_keys(ids: ErrorIds) -> set[tuple[int, int]]:
    """Every alarm as (joint or 0 for the controller, id)."""
    keys = {(0, alarm_id) for alarm_id in ids.controller}
    for joint, servo_ids in enumerate(ids.servo, start=1):
        keys.update((joint, alarm_id) for alarm_id in servo_ids)
    return keys


def _packet_json(packet: FeedbackPacket) -> dict[str, Any]:
    """Every decoded field of a packet by name; tuples become lists later."""
    return {item.name: getattr(packet, item.name) for item in fields(packet)}


def _is_moving(packet: FeedbackPacket) -> bool:
    """The definition of "moving" of preflight.md C07."""
    return (
        max(abs(value) for value in packet.qd_actual_deg_s) > MOVING_SPEED_DEG_S
        or packet.robot_mode in (7, 11)
        or packet.running_status == 1
        or packet.jog_status == 1
    )


def _six(values: Sequence[float]) -> Six:
    """Narrow six values to a ``Six``."""
    return (values[0], values[1], values[2], values[3], values[4], values[5])


class _ProbeStopped(Exception):
    """Internal: a kinematics probe command failed; the probe sends nothing further."""

    def __init__(self, command: str, detail: str) -> None:
        super().__init__(detail)
        self.command = command
        self.detail = detail


class Preflight:
    """Runs the checks in the order of preflight.md section 6 and keeps everything recorded."""

    def __init__(
        self,
        options: Options,
        *,
        t0_ns: int,
        progress: Callable[[str], None],
        stdin: TextIO | None,
        stdout: TextIO,
    ) -> None:
        """Prepare a run; nothing is opened until :meth:`run`."""
        self.options = options
        self._t0_ns = t0_ns
        self._progress = progress
        self._stdin = stdin
        self._stdout = stdout
        self.results: dict[str, CheckResult] = {}
        self.transcript: list[dict[str, Any]] = []
        self.feedback_raw = bytearray()
        self.feedback_chunks: list[list[int]] = []
        self.notes: dict[str, str] | None = None
        self._exchanges: list[Exchange] = []
        self._dashboard: ReadOnlyDashboard | None = None
        self._dashboard_lost = False
        self._dashboard_count = 0
        self._channels: list[TextChannel] = []
        self._streams: list[PacketStream] = []
        self._feedback: PacketStream | None = None
        self._feedback_connected_s: float = 0.0
        self._newest: FeedbackPacket | None = None
        self._capture_packet: FeedbackPacket | None = None
        self._capture_raw: bytes = b""
        self._cross_packet: FeedbackPacket | None = None
        self._capture_valid = 0
        self._moving = False
        self._alarm_seen = False
        self._alarm_table: AlarmTable | None = None
        self._alarm_table_failed = False

    # -----------------------------------------------------------------------------------------
    # Bookkeeping
    # -----------------------------------------------------------------------------------------

    def _result(self, check_id: str) -> CheckResult:
        """Create the result record of a check and print its progress line."""
        for cid, name, title in CHECKS:
            if cid == check_id:
                result = CheckResult(check_id=cid, name=name, title=title)
                self.results[cid] = result
                self._progress(f"... {cid} {title}")
                return result
        raise KeyError(check_id)

    def _status(self, check_id: str) -> Status | None:
        """The status of a check that has run, or None."""
        result = self.results.get(check_id)
        return None if result is None else result.status

    def _skip_dependency(self, result: CheckResult, dependency: str) -> None:
        """Mark a check skipped because ``dependency`` did not pass."""
        result.add("skipped.dependency", "SKIP", f"Skipped because {dependency} did not pass.")

    @staticmethod
    def _skip_no_dashboard(result: CheckResult) -> None:
        """Mark a check skipped because the dashboard connection was lost."""
        result.add(
            "skipped.no_dashboard", "SKIP", "Skipped because the dashboard connection was lost."
        )

    def _rel_ns(self, t_ns: int) -> int:
        """A perf_counter_ns value relative to the start of the tool."""
        return t_ns - self._t0_ns

    def _observer(self, label: str) -> Callable[[Exchange], None]:
        """Build the transcript observer of one dashboard connection."""

        def observe(exchange: Exchange) -> None:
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
            self._exchanges.append(exchange)
            self.transcript.append(
                {
                    "seq": len(self.transcript) + 1,
                    "connection": label,
                    "t_send_ns": self._rel_ns(exchange.t_send_ns),
                    "t_done_ns": self._rel_ns(exchange.t_done_ns),
                    "command": exchange.command,
                    "outcome": exchange.outcome,
                    "reply": exchange.reply,
                    "stale": exchange.stale,
                    "error_id": error_id,
                    "echo": echo,
                }
            )

        return observe

    def _open_dashboard(self) -> ReadOnlyDashboard:
        """Open a new dashboard connection. Raises ``ConnectFailed``."""
        label = f"dashboard-{self._dashboard_count + 1}"
        channel = TextChannel(
            self.options.host,
            self.options.dashboard_port,
            connect_timeout_s=CONNECT_TIMEOUT_S,
            observer=self._observer(label),
        )
        channel.connect()
        self._dashboard_count += 1
        self._channels.append(channel)
        _log.info("opened %s", label)
        return ReadOnlyDashboard(channel, reply_timeout_s=REPLY_TIMEOUT_S)

    def _ensure_dashboard(self) -> ReadOnlyDashboard | None:
        """The open dashboard, reopened once after a failure; None once it is lost."""
        if self._dashboard_lost:
            return None
        if self._dashboard is not None and self._dashboard.channel.is_connected:
            return self._dashboard
        try:
            self._dashboard = self._open_dashboard()
        except ConnectFailed as exc:
            _log.warning("could not reopen the dashboard connection: %s", exc)
            self._dashboard = None
            self._dashboard_lost = True
            return None
        return self._dashboard

    def _open_stream(self) -> PacketStream:
        """Open a new feedback connection. Raises ``ConnectFailed``."""
        stream = PacketStream(
            self.options.host, self.options.feedback_port, connect_timeout_s=CONNECT_TIMEOUT_S
        )
        stream.connect()
        self._streams.append(stream)
        return stream

    def _close_feedback(self) -> None:
        """Close every feedback connection."""
        for stream in self._streams:
            stream.close()

    def close_all(self) -> None:
        """Close every socket this run opened. Never raises."""
        self._close_feedback()
        for channel in self._channels:
            channel.close()

    def _remember(self, packet_bytes: bytes) -> FeedbackPacket:
        """Decode a valid packet and keep it as the newest seen."""
        packet = decode(packet_bytes)
        self._newest = packet
        return packet

    # -----------------------------------------------------------------------------------------
    # Order of execution (preflight.md section 6)
    # -----------------------------------------------------------------------------------------

    def run(self) -> None:
        """Run every check. Sockets are closed on every path."""
        try:
            self._c01()
            self._c02()
            self._c03()
            self._c04()
            self._c05()
            self._c06()
            self._c07()
            self._c08()
            self._c11()
            self._close_feedback()
            self._c09()
            self._c10()
            self._c12()
            self._c13()
            self._c14()
            for channel in self._channels:
                channel.close()
            self._c15()
        finally:
            self.close_all()

    def decision_32(self) -> str:
        """``usable``, ``not_usable`` or ``unknown``, from the C12 finding codes."""
        result = self.results.get("C12")
        if result is None or result.status == "SKIP":
            return "unknown"
        not_usable = {
            "kinematics.fk_mismatch",
            "kinematics.ik_mismatch",
            "kinematics.roundtrip_mismatch",
            "kinematics.too_slow",
            "kinematics.command_error",
            "kinematics.alarm_raised",
            "kinematics.state_unknown",
        }
        codes = set(result.codes())
        if not_usable.intersection(codes):
            return "not_usable"
        if "kinematics.ok" not in codes:
            # For example skipped near a joint limit: the probe never ran, so nothing is known.
            return "unknown"
        return "usable"

    # -----------------------------------------------------------------------------------------
    # C01 to C04
    # -----------------------------------------------------------------------------------------

    def _c01(self) -> None:
        result = self._result("C01")
        result.add(
            "env.ok",
            "INFO",
            f"Preflight {__version__} on Python {platform.python_version()} "
            f"({platform.platform()}).",
        )

    def _connect_finding(
        self, result: CheckResult, prefix: str, port: int, exc: ConnectFailed
    ) -> None:
        """The FAIL finding of a failed connection (C02, C04)."""
        host = self.options.host
        if exc.reason == "refused":
            result.add(
                f"{prefix}.refused",
                "FAIL",
                f"The robot at {host} refused a connection on port {port}. Check that the robot "
                "is powered on and has finished starting.",
            )
        elif exc.reason == "timeout":
            result.add(
                f"{prefix}.timeout",
                "FAIL",
                f"No answer from {host} on port {port} within 3 seconds. Check the network "
                "cable, that this PC has a 192.168.5.x address, and that the robot is powered on.",
            )
        else:
            cause = exc.__cause__
            reason = "unknown error"
            if isinstance(cause, OSError):
                reason = cause.strerror or str(cause) or reason
            result.add(
                f"{prefix}.unreachable",
                "FAIL",
                f"Could not connect to {host}:{port}: {reason.rstrip('.')}.",
            )

    def _c02(self) -> None:
        result = self._result("C02")
        port = self.options.dashboard_port
        try:
            self._dashboard = self._open_dashboard()
        except ConnectFailed as exc:
            self._connect_finding(result, "dashboard", port, exc)
            return
        result.add("dashboard.connected", "PASS", f"Connected to {self.options.host}:{port}.")

    def _c03(self) -> None:
        result = self._result("C03")
        result.details = {"robot_mode": None}
        if self._status("C02") != "PASS" or self._dashboard is None:
            self._skip_dependency(result, "C02")
            return
        try:
            mode = self._dashboard.robot_mode()
        except NotInTcpMode as exc:
            if exc.form == "closed":
                result.add(
                    "tcp_mode.closed",
                    "FAIL",
                    "The robot accepted the connection and closed it without answering. It is "
                    "not in TCP/IP mode, or another program has control. In DobotStudio Pro "
                    "switch the robot to TCP/IP secondary development mode, close DobotStudio "
                    "Pro, and run this again.",
                )
            else:
                result.add(
                    "tcp_mode.refused_by_controller",
                    "FAIL",
                    "The robot answered that it is not in TCP mode or is still starting. In "
                    "DobotStudio Pro switch the robot to TCP/IP secondary development mode, "
                    "close DobotStudio Pro, and run this again.",
                )
            return
        except ReplyTimeout as exc:
            if not exc.partial:
                result.add(
                    "tcp_mode.no_reply", "FAIL", "The robot did not answer within 2 seconds."
                )
            else:
                result.add(
                    "tcp_mode.bad_reply",
                    "FAIL",
                    "The robot's answer could not be understood: only part of an answer "
                    f"arrived within 2 seconds ({exc.partial.decode('latin-1')!r}).",
                )
            return
        except RobotError as exc:
            result.add(
                "tcp_mode.bad_reply",
                "FAIL",
                f"The robot's answer could not be understood: {_detail(exc)}.",
            )
            return
        result.details["robot_mode"] = mode
        if 1 <= mode <= 11:
            result.add(
                "tcp_mode.ok",
                "PASS",
                f"The robot is in TCP/IP mode. Robot mode {mode} ({robot_mode_name(mode)}).",
            )
        else:
            result.add(
                "tcp_mode.unexpected_value",
                "FAIL",
                f"The robot reported mode {mode}, which is not a known mode.",
            )

    def _c04(self) -> None:
        result = self._result("C04")
        port = self.options.feedback_port
        try:
            self._feedback = self._open_stream()
        except ConnectFailed as exc:
            self._connect_finding(result, "feedback", port, exc)
            return
        self._feedback_connected_s = time.perf_counter()
        result.add("feedback.connected", "PASS", f"Connected to {self.options.host}:{port}.")

    # -----------------------------------------------------------------------------------------
    # C05 Feedback stream
    # -----------------------------------------------------------------------------------------

    def _c05(self) -> None:
        result = self._result("C05")
        stream = self._feedback
        if self._status("C04") != "PASS" or stream is None:
            self._skip_dependency(result, "C04")
            return
        port = self.options.feedback_port
        chunk_times_ns: list[int] = []
        packet_times_ns: list[int] = []
        packets: list[bytes] = []
        closed = False
        stalled = False

        def record(received: tuple[ReceivedChunk, list[bytes]]) -> None:
            chunk, completed = received
            chunk_times_ns.append(chunk.t_ns)
            self.feedback_raw += chunk.data
            self.feedback_chunks.append([self._rel_ns(chunk.t_ns), len(chunk.data)])
            for packet in completed:
                packets.append(packet)
                packet_times_ns.append(chunk.t_ns)

        first_deadline_s = self._feedback_connected_s + FIRST_BYTE_TIMEOUT_S
        got_first = False
        while True:
            remaining_s = first_deadline_s - time.perf_counter()
            if remaining_s <= 0:
                break
            try:
                received = stream.receive(remaining_s)
            except ConnectionClosed:
                closed = True
                break
            if received is not None:
                record(received)
                got_first = True
                break

        if got_first:
            capture_end_s = time.perf_counter() + self.options.capture_s
            while True:
                remaining_s = capture_end_s - time.perf_counter()
                if remaining_s <= 0:
                    break
                wait_s = min(STALL_S, remaining_s)
                try:
                    received = stream.receive(wait_s)
                except ConnectionClosed:
                    closed = True
                    break
                if received is None:
                    if wait_s >= STALL_S:
                        stalled = True
                    break
                record(received)

        resync = stream.resynchroniser
        bytes_received = resync.bytes_received
        valid = len(packets)
        self._capture_valid = valid
        discarded_later = resync.bytes_discarded_later
        discarded_before = resync.bytes_discarded_before_first_packet

        rate_hz: float | None = None
        if valid >= 2:
            span_s = (packet_times_ns[-1] - packet_times_ns[0]) / 1e9
            if span_s > 0:
                rate_hz = (valid - 1) / span_s
        stamps = [struct.unpack_from("<Q", packet, 32)[0] for packet in packets]
        deltas = [later - earlier for earlier, later in itertools.pairwise(stamps)]
        delta_stats: dict[str, Any] = {
            "min": min(deltas) if deltas else None,
            "median": statistics.median(deltas) if deltas else None,
            "max": max(deltas) if deltas else None,
            "count_not_8": sum(1 for d in deltas if d != NOMINAL_DELTA_MS) if deltas else 0,
        }
        gaps_ms = [(later - earlier) / 1e6 for earlier, later in itertools.pairwise(chunk_times_ns)]
        drift_ms: float | None = None
        if valid >= 2:
            host_ms = (packet_times_ns[-1] - packet_times_ns[0]) / 1e6
            drift_ms = host_ms - (stamps[-1] - stamps[0])
        result.details = {
            "bytes_received": bytes_received,
            "chunks": len(chunk_times_ns),
            "packets_valid": valid,
            "bytes_discarded_before_first_packet": discarded_before,
            "bytes_discarded_later": discarded_later,
            "resync_events": resync.resync_events,
            "host_rate_hz": rate_hz,
            "controller_delta_ms": delta_stats,
            "host_gap_ms_max": max(gaps_ms) if gaps_ms else None,
            "clock_drift_ms": drift_ms,
        }

        if packets:
            self._capture_packet = self._remember(packets[-1])
            self._capture_raw = packets[-1]

        silent_msg = (
            f"Port {port} accepted the connection but sent nothing. Close DobotStudio Pro and "
            "any other program connected to the robot, then run this again."
        )
        closed_msg = (
            f"The robot closed the status connection after {valid} packets. Close DobotStudio "
            "Pro and any other program connected to the robot, then run this again."
        )
        if valid == 0:
            if bytes_received == 0:
                result.add("feedback.silent", "FAIL", silent_msg)
            elif closed:
                result.add("feedback.closed", "FAIL", closed_msg)
            elif stalled:
                result.add(
                    "feedback.stalled", "FAIL", f"Status packets stopped after {valid} packets."
                )
            else:
                result.add(
                    "feedback.no_valid_packet",
                    "FAIL",
                    f"Received {bytes_received} bytes but no valid status packet. The packet "
                    "format is not the one this software expects.",
                )
            return

        if closed:
            result.add("feedback.closed", "FAIL", closed_msg)
        if stalled:
            result.add("feedback.stalled", "FAIL", f"Status packets stopped after {valid} packets.")
        if discarded_later > CORRUPT_FRACTION * bytes_received:
            result.add(
                "feedback.corrupt",
                "FAIL",
                f"{discarded_later} bytes of the status stream were not valid packets.",
            )
        elif discarded_later > 0:
            result.add(
                "feedback.resynced",
                "WARN",
                f"The status stream lost alignment {resync.resync_events} time(s) and recovered.",
            )
        if discarded_before > 0:
            result.add(
                "feedback.misaligned_start",
                "WARN",
                f"The status stream started in the middle of a packet ({discarded_before} "
                "bytes skipped).",
            )
        if rate_hz is not None and not RATE_MIN_HZ <= rate_hz <= RATE_MAX_HZ:
            result.add(
                "feedback.rate_off",
                "WARN",
                f"Status packets arrive at {_num(rate_hz, 1)} per second; 125 was expected.",
            )
        median_delta = delta_stats["median"]
        if median_delta is not None and median_delta != NOMINAL_DELTA_MS:
            result.add(
                "feedback.period_off",
                "WARN",
                f"The robot's packet timestamps advance by {median_delta:g} ms; 8 was expected.",
            )
        if not result.findings:
            result.add(
                "feedback.ok",
                "PASS",
                f"{valid} valid status packets at {_num(rate_hz, 1)} per second.",
            )

    def _feedback_dependency(self) -> str | None:
        """The check whose failure leaves no valid packet: C04, C05, or None."""
        if self._status("C04") != "PASS":
            return "C04"
        if self._capture_valid == 0:
            return "C05"
        return None

    # -----------------------------------------------------------------------------------------
    # C06, C07
    # -----------------------------------------------------------------------------------------

    def _c06(self) -> None:
        result = self._result("C06")
        dependency = self._feedback_dependency()
        packet = self._capture_packet
        if dependency is not None or packet is None:
            self._skip_dependency(result, dependency or "C05")
            return
        expected = self.options.expect_robot_type
        value = packet.robot_type
        result.details = {"robot_type": value, "expected": expected}
        if value == expected:
            result.add("robot_type.ok", "PASS", f"Robot type {value} ({robot_type_name(value)}).")
        else:
            result.add(
                "robot_type.unexpected",
                "FAIL",
                f"The robot reports type {value} ({robot_type_name(value)}); {expected} "
                f"({robot_type_name(expected)}) was expected. This software is configured for "
                "a different robot.",
            )

    def _c07(self) -> None:
        result = self._result("C07")
        dependency = self._feedback_dependency()
        packet = self._capture_packet
        if dependency is not None or packet is None:
            self._skip_dependency(result, dependency or "C05")
            return
        status_hex = self._capture_raw[1008:1040].hex()
        moving = _is_moving(packet)
        self._moving = moving
        result.details = {
            "packet": _packet_json(packet),
            "status_bytes_hex": status_hex,
            "moving": moving,
        }
        mode = packet.robot_mode
        result.add(
            "state.snapshot",
            "INFO",
            f"Mode {mode} ({robot_mode_name(mode)}), enabled {packet.enable_status}, alarm "
            f"{packet.error_status}, speed ratio {packet.speed_scaling:g}%.",
            _state_lines(packet, status_hex),
        )
        if packet.error_status == 1 or mode == 9:
            self._alarm_seen = True
            result.add("state.alarm", "WARN", "The robot has an alarm. See check C09.")
        if moving:
            result.add(
                "state.moving",
                "WARN",
                "The robot is moving. Comparisons use loose tolerances and the kinematics probe "
                "is skipped. Run this again with the robot at rest.",
            )
        quaternion = packet.actual_quaternion
        if all(value == 0.0 for value in quaternion):
            result.add(
                "state.quaternion_missing",
                "INFO",
                "This controller does not report the orientation quaternion.",
            )
        else:
            length = math.sqrt(sum(value * value for value in quaternion))
            if not math.isfinite(length) or abs(length - 1.0) > QUATERNION_UNIT_TOLERANCE:
                result.add(
                    "state.quaternion_invalid",
                    "WARN",
                    "The reported orientation quaternion is not a unit quaternion.",
                )
        if packet.user_index != 0 or packet.tool_index != 0:
            result.add(
                "state.frames_nonzero",
                "INFO",
                f"Active user frame {packet.user_index}, tool frame {packet.tool_index}. "
                "Reported poses are in those frames.",
            )

    # -----------------------------------------------------------------------------------------
    # C08 Decoding cross-check
    # -----------------------------------------------------------------------------------------

    def _read_window(self, stream: PacketStream, duration_s: float) -> FeedbackPacket | None:
        """Read the feedback stream for ``duration_s`` and return the newest valid packet."""
        end_s = time.perf_counter() + duration_s
        newest: bytes | None = None
        while stream.is_connected:
            remaining_s = end_s - time.perf_counter()
            if remaining_s <= 0:
                break
            try:
                received = stream.receive(remaining_s)
            except ConnectionClosed:
                break
            if received is None:
                break
            if received[1]:
                newest = received[1][-1]
        if newest is None:
            return None
        return self._remember(newest)

    def _c08(self) -> None:
        result = self._result("C08")
        details: dict[str, Any] = {
            "moving": None,
            "get_angle": None,
            "packet_joints": None,
            "joint_error_deg": None,
            "get_pose": None,
            "packet_pose": None,
            "position_error_mm": None,
            "angle_error_deg": None,
        }
        result.details = details
        if self._status("C02") != "PASS":
            self._skip_dependency(result, "C02")
            return
        if self._status("C03") != "PASS":
            self._skip_dependency(result, "C03")
            return
        dependency = self._feedback_dependency()
        if dependency is not None or self._feedback is None:
            self._skip_dependency(result, dependency or "C05")
            return
        dashboard = self._ensure_dashboard()
        if dashboard is None:
            self._skip_no_dashboard(result)
            return
        stream = self._feedback

        if stream.is_connected:
            try:
                stream.drain()
            except ConnectionClosed:
                _log.warning("the feedback connection closed during the drain")

        try:
            angles = dashboard.get_angle()
        except RobotError as exc:
            result.add(
                "cross_check.query_failed",
                "FAIL",
                f"The robot did not answer GetAngle(): {_detail(exc)}.",
            )
            return
        details["get_angle"] = angles
        angle_packet = self._read_window(stream, CROSS_CHECK_WINDOW_S)

        try:
            pose = dashboard.get_pose()
        except RobotError as exc:
            result.add(
                "cross_check.query_failed",
                "FAIL",
                f"The robot did not answer GetPose(): {_detail(exc)}.",
            )
            return
        details["get_pose"] = pose
        pose_packet = self._read_window(stream, CROSS_CHECK_WINDOW_S)

        moving = self._moving or any(
            _is_moving(p) for p in (angle_packet, pose_packet) if p is not None
        )
        details["moving"] = moving
        if angle_packet is None or pose_packet is None:
            result.add(
                "cross_check.no_packet",
                "FAIL",
                "No status packet arrived to compare with the robot's answer.",
            )
            return
        self._cross_packet = pose_packet

        joint_error = _joint_error_deg(angles, angle_packet.q_actual_deg)
        position_error = _position_error_mm(pose, pose_packet.tool_vector_actual)
        angle_error = _angle_error_deg(pose, pose_packet.tool_vector_actual)
        details.update(
            {
                "packet_joints": angle_packet.q_actual_deg,
                "joint_error_deg": joint_error,
                "packet_pose": pose_packet.tool_vector_actual,
                "position_error_mm": position_error,
                "angle_error_deg": angle_error,
            }
        )
        joint_tol, position_tol, angle_tol = MOVING_TOLERANCES if moving else REST_TOLERANCES
        failed = False
        if not joint_error <= joint_tol:
            failed = True
            result.add(
                "cross_check.joints_differ",
                "FAIL",
                f"Decoded joint angles differ from the robot's own answer by "
                f"{_num(joint_error, 4)} deg. The packet layout is not the one this software "
                "expects. Do not go on to the next phase.",
            )
        if not (position_error <= position_tol and angle_error <= angle_tol):
            failed = True
            result.add(
                "cross_check.pose_differs",
                "FAIL",
                f"The decoded tool pose differs from the robot's own answer by "
                f"{_num(position_error, 4)} mm and {_num(angle_error, 4)} deg. Do not go on to "
                "the next phase.",
            )
        if failed:
            return
        if moving:
            result.add(
                "cross_check.moving",
                "WARN",
                "The robot was moving, so the comparison is only approximate. Run this again "
                "with the robot at rest.",
            )
        else:
            result.add(
                "cross_check.ok",
                "PASS",
                f"The status packets decode correctly: joints agree within "
                f"{_num(joint_error, 4)} deg, pose within {_num(position_error, 4)} mm and "
                f"{_num(angle_error, 4)} deg.",
            )

    # -----------------------------------------------------------------------------------------
    # C09 Alarms
    # -----------------------------------------------------------------------------------------

    def _alarm_lines(self, ids: ErrorIds) -> list[str]:
        """One line per alarm, described with the vendor tables when they could be read."""
        if self._alarm_table is None and not self._alarm_table_failed:
            try:
                self._alarm_table = AlarmTable.load()
            except AlarmTableError as exc:
                _log.warning("alarm tables not available: %s", exc)
                self._alarm_table_failed = True
        table = self._alarm_table
        if table is None:
            lines = [f"controller {alarm_id}" for alarm_id in ids.controller]
            for joint, servo_ids in enumerate(ids.servo, start=1):
                lines.extend(f"joint {joint} servo {alarm_id}" for alarm_id in servo_ids)
            return lines
        lines = []
        for alarm in table.describe(ids):
            line = alarm.summary()
            if alarm.info.solution:
                line = f"{line} -- Solution: {alarm.info.solution}"
            lines.append(line)
        return lines

    def _c09(self) -> None:
        result = self._result("C09")
        result.details = {"controller": None, "servo": None, "error_status": None}
        if self._status("C02") != "PASS":
            self._skip_dependency(result, "C02")
            return
        if self._status("C03") != "PASS":
            self._skip_dependency(result, "C03")
            return
        dashboard = self._ensure_dashboard()
        if dashboard is None:
            self._skip_no_dashboard(result)
            return
        try:
            ids = dashboard.get_error_ids()
        except RobotError as exc:
            result.add(
                "alarms.query_failed",
                "FAIL",
                f"The robot did not answer GetErrorID(): {_detail(exc)}.",
            )
            return
        newest = self._newest
        error_status = None if newest is None else newest.error_status
        result.details = {
            "controller": list(ids.controller),
            "servo": [list(servo) for servo in ids.servo],
            "error_status": error_status,
        }
        if ids.is_empty:
            result.add("alarms.none", "PASS", "No alarms.")
            lines: list[str] = []
        else:
            self._alarm_seen = True
            lines = self._alarm_lines(ids)
            count = len(ids.controller) + sum(len(servo) for servo in ids.servo)
            result.add("alarms.present", "WARN", f"The robot has {count} alarm(s):", lines)
        if error_status is not None and (not ids.is_empty) != (error_status != 0):
            result.add(
                "alarms.flag_mismatch",
                "WARN",
                "The alarm list and the status packet disagree about whether there is an alarm.",
            )
        if self._alarm_table_failed:
            result.add(
                "alarms.table_missing",
                "WARN",
                "The alarm tables could not be read; alarms are shown as numbers only.",
            )

    # -----------------------------------------------------------------------------------------
    # C10 Second dashboard connection
    # -----------------------------------------------------------------------------------------

    def _c10(self) -> None:
        result = self._result("C10")
        details: dict[str, Any] = {
            "second_connected": None,
            "second_answered": None,
            "first_answered_after": None,
            "reconnected": None,
        }
        result.details = details
        if self.options.skip_multi_connection:
            result.add(
                "multi.skipped_by_flag",
                "SKIP",
                "Skipped because --skip-multi-connection was given.",
            )
            return
        if self._status("C02") != "PASS":
            self._skip_dependency(result, "C02")
            return
        if self._status("C03") != "PASS":
            self._skip_dependency(result, "C03")
            return
        first = self._ensure_dashboard()
        if first is None:
            self._skip_no_dashboard(result)
            return

        second: ReadOnlyDashboard | None = None
        try:
            second = self._open_dashboard()
            details["second_connected"] = True
        except ConnectFailed as exc:
            _log.info("second dashboard connection refused: %s", exc)
            details["second_connected"] = False
        second_answered = False
        if second is not None:
            try:
                second.robot_mode()
                second_answered = True
            except RobotError as exc:
                _log.info("second dashboard connection did not answer: %s", exc)
        details["second_answered"] = second_answered
        first_answered = False
        try:
            first.robot_mode()
            first_answered = True
        except RobotError as exc:
            _log.warning("first dashboard connection did not answer afterwards: %s", exc)
        details["first_answered_after"] = first_answered
        if second is not None:
            second.channel.close()

        if first_answered:
            if second_answered:
                result.add(
                    "multi.dashboard.both_work",
                    "INFO",
                    "The robot serves two dashboard connections at once.",
                )
            else:
                result.add(
                    "multi.dashboard.second_rejected",
                    "INFO",
                    "The robot serves only one dashboard connection; a second one is turned away.",
                )
            return

        first.channel.close()
        reconnected = False
        try:
            fresh = self._open_dashboard()
            fresh.robot_mode()
            reconnected = True
            self._dashboard = fresh
        except RobotError as exc:
            _log.warning("a fresh dashboard connection does not work: %s", exc)
        details["reconnected"] = reconnected
        if reconnected:
            result.add(
                "multi.dashboard.first_dropped",
                "WARN",
                "Opening a second dashboard connection made the robot drop the first.",
            )
        else:
            for channel in self._channels:
                channel.close()
            self._dashboard = None
            self._dashboard_lost = True
            result.add(
                "multi.dashboard.lost",
                "FAIL",
                "The dashboard connection was lost and could not be reopened.",
            )

    # -----------------------------------------------------------------------------------------
    # C11 Second feedback connection
    # -----------------------------------------------------------------------------------------

    def _c11(self) -> None:
        result = self._result("C11")
        details: dict[str, Any] = {
            "first_packets": None,
            "second_packets": None,
            "second_connected": None,
        }
        result.details = details
        if self.options.skip_multi_connection:
            result.add(
                "multi.skipped_by_flag",
                "SKIP",
                "Skipped because --skip-multi-connection was given.",
            )
            return
        dependency = self._feedback_dependency()
        first = self._feedback
        if dependency is not None or first is None:
            self._skip_dependency(result, dependency or "C05")
            return
        if not first.is_connected:
            self._skip_dependency(result, "C05" if self._status("C05") == "FAIL" else "C08")
            return

        second: PacketStream | None = None
        try:
            second = self._open_stream()
            details["second_connected"] = True
        except ConnectFailed as exc:
            _log.info("second feedback connection refused: %s", exc)
            details["second_connected"] = False
        first_count = 0
        second_count = 0
        first_closed = False
        second_closed = second is None
        end_s = time.perf_counter() + SECOND_FEEDBACK_S
        while time.perf_counter() < end_s and not (first_closed and second_closed):
            if not first_closed:
                try:
                    received = first.receive(SECOND_FEEDBACK_SLICE_S)
                except ConnectionClosed:
                    first_closed = True
                else:
                    if received is not None:
                        first_count += len(received[1])
                        if received[1]:
                            self._remember(received[1][-1])
            if second is not None and not second_closed:
                try:
                    received = second.receive(SECOND_FEEDBACK_SLICE_S)
                except ConnectionClosed:
                    second_closed = True
                else:
                    if received is not None:
                        second_count += len(received[1])
        if second is not None:
            second.close()
        details["first_packets"] = first_count
        details["second_packets"] = second_count

        if first_closed or first_count < SECOND_FEEDBACK_MIN_PACKETS:
            result.add(
                "multi.feedback.first_dropped",
                "WARN",
                "Opening a second status connection interrupted the first.",
            )
        elif second is None or second_closed or second_count < SECOND_FEEDBACK_MIN_PACKETS:
            result.add(
                "multi.feedback.second_rejected",
                "INFO",
                "The robot serves only one status connection; a second one gets nothing.",
            )
        else:
            result.add(
                "multi.feedback.both_work",
                "INFO",
                "The robot serves two status connections at once.",
            )

    # -----------------------------------------------------------------------------------------
    # C12 Kinematics probe
    # -----------------------------------------------------------------------------------------

    def _probe_call(self, call: Callable[[], Six], command: str, counter: list[int]) -> Six:
        """Send one probe command; any failure stops the probe."""
        counter[0] += 1
        try:
            return call()
        except RobotError as exc:
            raise _ProbeStopped(command, _probe_detail(exc)) from exc
        except ValueError as exc:
            counter[0] -= 1  # the request could not be built, so nothing was sent
            raise _ProbeStopped(command, _detail(exc)) from exc

    def _state_snapshot(self) -> tuple[int | None, ErrorIds | None]:
        """``RobotMode()`` and ``GetErrorID()``, reconnecting once if the connection is closed."""
        dashboard = self._ensure_dashboard()
        if dashboard is None:
            return None, None
        mode: int | None = None
        ids: ErrorIds | None = None
        try:
            mode = dashboard.robot_mode()
        except RobotError as exc:
            _log.warning("RobotMode() failed during the kinematics probe: %s", exc)
            dashboard = self._ensure_dashboard()
        if dashboard is not None:
            try:
                ids = dashboard.get_error_ids()
            except RobotError as exc:
                _log.warning("GetErrorID() failed during the kinematics probe: %s", exc)
        return mode, ids

    def _c12(self) -> None:
        result = self._result("C12")
        options = self.options
        if options.skip_kinematics:
            result.add(
                "kinematics.skipped_by_flag", "SKIP", "Skipped because --skip-kinematics was given."
            )
            return
        for dependency in ("C02", "C03"):
            if self._status(dependency) != "PASS":
                self._skip_dependency(result, dependency)
                return
        if self._status("C08") not in ("PASS", "WARN") or self._cross_packet is None:
            self._skip_dependency(result, "C08")
            return
        if self._dashboard_lost:
            self._skip_no_dashboard(result)
            return
        if self._alarm_seen:
            result.add(
                "kinematics.skipped_alarm", "SKIP", "Skipped because the robot has an alarm."
            )
            return
        if self._moving or bool(self.results["C08"].details.get("moving")):
            result.add("kinematics.skipped_moving", "SKIP", "Skipped because the robot is moving.")
            return
        packet = self._cross_packet
        user = packet.user_index
        tool = packet.tool_index
        if user > FRAME_INDEX_MAX or tool > FRAME_INDEX_MAX:
            result.add(
                "kinematics.skipped_frames",
                "SKIP",
                f"Skipped because the active user frame {user} or tool frame {tool} is above 9.",
            )
            return
        for joint, angle_deg in enumerate(packet.q_actual_deg):
            limit_deg = KIN_JOINT_LIMITS_DEG[joint]
            if abs(angle_deg) + KIN_LIMIT_MARGIN_DEG > limit_deg:
                result.add(
                    "kinematics.skipped_near_limit",
                    "INFO",
                    f"Skipped because joint {joint + 1} is within 5 deg of a conservative limit "
                    f"({_num(limit_deg, 0)} deg). Straight-line motion stays unknown until the "
                    "probe is run from a pose away from the limits.",
                )
                return
        self._run_probe(result, packet)

    def _run_probe(self, result: CheckResult, packet: FeedbackPacket) -> None:
        """Steps 1 to 6 of preflight.md C12 and the findings."""
        q0 = _six(packet.q_actual_deg)
        reported = _six(packet.tool_vector_actual)
        user = packet.user_index
        tool = packet.tool_index
        details: dict[str, Any] = {
            "q0": q0,
            "reported_pose": reported,
            "user_index": user,
            "tool_index": tool,
            "fk_position_error_mm": None,
            "fk_angle_error_deg": None,
            "ik_joint_error_deg": None,
            "neighbours": [],
            "neighbours_skipped": 0,
            "commands_sent": 0,
            "fk_ms": None,
            "ik_ms": None,
            "mode_before": None,
            "mode_after": None,
            "alarms_before": None,
            "alarms_after": None,
            "stopped_early": False,
        }
        result.details = details
        first_exchange = len(self._exchanges)

        mode_before, alarms_before = self._state_snapshot()
        details["mode_before"] = mode_before
        details["alarms_before"] = _error_ids_json(alarms_before)

        counter = [0]
        stopped: _ProbeStopped | None = None
        neighbours: list[dict[str, Any]] = details["neighbours"]
        try:
            if mode_before is None or alarms_before is None:
                raise _ProbeStopped(
                    "RobotMode()" if mode_before is None else "GetErrorID()",
                    "the state before the probe could not be read",
                )
            self._probe_commands(q0, reported, user, tool, counter, details)
        except _ProbeStopped as exc:
            stopped = exc
        details["commands_sent"] = counter[0]
        details["stopped_early"] = stopped is not None

        mode_after, alarms_after = self._state_snapshot()
        details["mode_after"] = mode_after
        details["alarms_after"] = _error_ids_json(alarms_after)

        fk_ms: list[float] = []
        ik_ms: list[float] = []
        for exchange in self._exchanges[first_exchange:]:
            if exchange.outcome != "reply":
                continue
            try:
                name = command_name(exchange.command)
            except ValueError:
                continue
            duration_ms = (exchange.t_done_ns - exchange.t_send_ns) / 1e6
            if name == "positivesolution":
                fk_ms.append(duration_ms)
            elif name == "inversesolution":
                ik_ms.append(duration_ms)
        fk_timing = _timing(fk_ms)
        ik_timing = _timing(ik_ms)
        details["fk_ms"] = fk_timing
        details["ik_ms"] = ik_timing

        fk_errors: tuple[float, float] | None = None
        if details["fk_position_error_mm"] is not None:
            fk_errors = (details["fk_position_error_mm"], details["fk_angle_error_deg"])
        ik_error: float | None = details["ik_joint_error_deg"]

        if fk_errors is not None and (
            fk_errors[0] > KIN_POSITION_MM or fk_errors[1] > KIN_ANGLE_DEG
        ):
            result.add(
                "kinematics.fk_mismatch",
                "WARN",
                f"PositiveSolution for the current joint angles differs from the reported pose by "
                f"{_num(fk_errors[0], 4)} mm and {_num(fk_errors[1], 4)} deg."
                + STRAIGHT_LINE_UNAVAILABLE,
            )
        if ik_error is not None and ik_error > KIN_JOINT_DEG:
            result.add(
                "kinematics.ik_mismatch",
                "WARN",
                f"InverseSolution for the current pose differs from the current joint angles by "
                f"{_num(ik_error, 4)} deg." + STRAIGHT_LINE_UNAVAILABLE,
            )
        bad_roundtrips = [
            n
            for n in neighbours
            if n["roundtrip_position_error_mm"] > KIN_POSITION_MM
            or n["roundtrip_angle_error_deg"] > KIN_ANGLE_DEG
        ]
        if bad_roundtrips:
            worst_p = max(n["roundtrip_position_error_mm"] for n in neighbours)
            worst_a = max(n["roundtrip_angle_error_deg"] for n in neighbours)
            result.add(
                "kinematics.roundtrip_mismatch",
                "WARN",
                f"Inverse then forward kinematics does not return to the same pose: worst error "
                f"{_num(worst_p, 4)} mm and {_num(worst_a, 4)} deg over {len(neighbours)} poses."
                + STRAIGHT_LINE_UNAVAILABLE,
            )
        other_branch = [
            n
            for n in neighbours
            if n not in bad_roundtrips and n["joint_error_deg"] > KIN_JOINT_DEG
        ]
        if other_branch:
            result.add(
                "kinematics.other_branch",
                "WARN",
                f"InverseSolution returned a different arm configuration from the one asked for "
                f"in {len(other_branch)} of {len(neighbours)} cases.",
            )
        fk_median = fk_timing["median"]
        ik_median = ik_timing["median"]
        if (fk_median is not None and fk_median > KIN_MEDIAN_LIMIT_MS) or (
            ik_median is not None and ik_median > KIN_MEDIAN_LIMIT_MS
        ):
            result.add(
                "kinematics.too_slow",
                "WARN",
                f"The kinematics commands are too slow for planning: median {_num(fk_median, 2)} "
                f"ms forward and {_num(ik_median, 2)} ms inverse (10 ms allowed)."
                + STRAIGHT_LINE_UNAVAILABLE,
            )
        if stopped is not None:
            result.add(
                "kinematics.command_error",
                "WARN",
                f"The probe stopped at its first error: {stopped.command} gave {stopped.detail}. "
                f"{counter[0]} commands had been sent." + STRAIGHT_LINE_UNAVAILABLE,
            )
        fk_mismatch = fk_errors is not None and (
            fk_errors[0] > KIN_POSITION_MM or fk_errors[1] > KIN_ANGLE_DEG
        )
        ik_mismatch = ik_error is not None and ik_error > KIN_JOINT_DEG
        too_slow = (fk_median is not None and fk_median > KIN_MEDIAN_LIMIT_MS) or (
            ik_median is not None and ik_median > KIN_MEDIAN_LIMIT_MS
        )
        not_usable = (
            fk_mismatch or ik_mismatch or bool(bad_roundtrips) or too_slow or stopped is not None
        )
        state_unknown = mode_after is None or alarms_after is None
        raised = self._raised_alarms(mode_before, alarms_before, mode_after, alarms_after)
        if state_unknown:
            result.add(
                "kinematics.state_unknown",
                "WARN",
                "The robot's state after the probe could not be read. Check DobotStudio Pro for "
                "alarms. Straight-line motion will be unavailable.",
            )
        if raised is not None:
            result.add(
                "kinematics.alarm_raised",
                "FAIL",
                f"The robot raised an alarm during the probe: {raised}. It has not been cleared, "
                "because this tool never changes the robot.",
            )
        elif not not_usable and not state_unknown:
            worst_position = max(
                [fk_errors[0]] if fk_errors is not None else [],
                default=0.0,
            )
            worst_angle = max([fk_errors[1]] if fk_errors is not None else [], default=0.0)
            for n in neighbours:
                worst_position = max(worst_position, n["roundtrip_position_error_mm"])
                worst_angle = max(worst_angle, n["roundtrip_angle_error_deg"])
            poses = len(neighbours) + (1 if fk_errors is not None else 0)
            result.add(
                "kinematics.ok",
                "PASS",
                f"The robot's kinematics commands agree with its reported pose within "
                f"{_num(worst_position, 4)} mm and {_num(worst_angle, 4)} deg over {poses} poses. "
                f"Median reply time {_num(fk_median, 2)} ms forward, {_num(ik_median, 2)} ms "
                "inverse.",
            )

    def _probe_commands(
        self,
        q0: Six,
        reported: Six,
        user: int,
        tool: int,
        counter: list[int],
        details: dict[str, Any],
    ) -> None:
        """Steps 2 to 4, recorded in ``details``. Raises ``_ProbeStopped`` at the first error."""

        def forward(joints: Sequence[float]) -> Six:
            dashboard = self._dashboard
            if dashboard is None or not dashboard.channel.is_connected:
                raise _ProbeStopped("PositiveSolution", "the dashboard connection was closed")
            return self._probe_call(
                lambda: dashboard.positive_solution(joints, user=user, tool=tool),
                "PositiveSolution",
                counter,
            )

        def inverse(pose: Sequence[float]) -> Six:
            dashboard = self._dashboard
            if dashboard is None or not dashboard.channel.is_connected:
                raise _ProbeStopped("InverseSolution", "the dashboard connection was closed")
            return self._probe_call(
                lambda: dashboard.inverse_solution(pose, user=user, tool=tool, joint_near_deg=q0),
                "InverseSolution",
                counter,
            )

        p0 = forward(q0)
        fk_errors = (_position_error_mm(p0, reported), _angle_error_deg(p0, reported))
        details["fk_position_error_mm"] = fk_errors[0]
        details["fk_angle_error_deg"] = fk_errors[1]
        big_q0 = inverse(p0)
        details["ik_joint_error_deg"] = _joint_error_deg(big_q0, q0)

        neighbours: list[dict[str, Any]] = details["neighbours"]
        for step_deg in KIN_STEPS_DEG:
            for joint in range(6):
                edge_deg = KIN_JOINT_LIMITS_DEG[joint]
                for sign in (1.0, -1.0):
                    q_new = list(q0)
                    q_new[joint] = q0[joint] + sign * step_deg
                    if abs(q_new[joint]) > abs(q0[joint]) and abs(q_new[joint]) > edge_deg:
                        details["neighbours_skipped"] += 1
                        continue
                    p_new = forward(q_new)
                    q_back = inverse(p_new)
                    p_back = forward(q_back)
                    neighbours.append(
                        {
                            "step_deg": step_deg,
                            "joint": joint + 1,
                            "sign": "+" if sign > 0 else "-",
                            "roundtrip_position_error_mm": _position_error_mm(p_back, p_new),
                            "roundtrip_angle_error_deg": _angle_error_deg(p_back, p_new),
                            "joint_error_deg": _joint_error_deg(q_back, q_new),
                            "distance_mm": _position_error_mm(p_new, p0),
                        }
                    )

    def _raised_alarms(
        self,
        mode_before: int | None,
        alarms_before: ErrorIds | None,
        mode_after: int | None,
        alarms_after: ErrorIds | None,
    ) -> str | None:
        """Describe alarms that appeared during the probe, or None if none did."""
        parts: list[str] = []
        if alarms_after is not None and alarms_before is not None:
            new_keys = _alarm_keys(alarms_after) - _alarm_keys(alarms_before)
            if new_keys:
                controller = tuple(alarm_id for joint, alarm_id in sorted(new_keys) if joint == 0)
                servo_lists: list[tuple[int, ...]] = [
                    tuple(alarm_id for joint, alarm_id in sorted(new_keys) if joint == j)
                    for j in range(1, 7)
                ]
                new_ids = ErrorIds(
                    controller=controller,
                    servo=(
                        servo_lists[0],
                        servo_lists[1],
                        servo_lists[2],
                        servo_lists[3],
                        servo_lists[4],
                        servo_lists[5],
                    ),
                )
                parts.extend(line.split(" -- ")[0] for line in self._alarm_lines(new_ids))
        if mode_after == 9 and mode_before is not None and mode_before != 9:
            parts.append("robot mode 9 (error)")
        if not parts:
            return None
        return "; ".join(parts)

    # -----------------------------------------------------------------------------------------
    # C13 Orientation convention
    # -----------------------------------------------------------------------------------------

    def _c13(self) -> None:
        result = self._result("C13")
        result.details = {
            "reported_angles": None,
            "reported_quaternion": None,
            "error_xyz_fixed": None,
            "error_zyx_fixed": None,
        }
        dependency = self._feedback_dependency()
        packet = self._cross_packet or self._capture_packet
        if dependency is not None or packet is None:
            self._skip_dependency(result, dependency or "C05")
            return
        angles = packet.tool_vector_actual[3:6]
        quaternion = packet.actual_quaternion
        result.details["reported_angles"] = angles
        result.details["reported_quaternion"] = quaternion
        if all(value == 0.0 for value in quaternion):
            result.add(
                "orientation.quaternion_missing",
                "INFO",
                "This controller does not report the orientation quaternion, so the angle "
                "convention cannot be checked.",
            )
            return
        try:
            error_xyz = quaternion_error(
                quaternion, euler_to_quaternion(angles[0], angles[1], angles[2], "xyz_fixed")
            )
            error_zyx = quaternion_error(
                quaternion, euler_to_quaternion(angles[0], angles[1], angles[2], "zyx_fixed")
            )
        except ValueError:
            result.add(
                "orientation.none", "WARN", "The reported angles match neither expected convention."
            )
            return
        result.details["error_xyz_fixed"] = error_xyz
        result.details["error_zyx_fixed"] = error_zyx
        xyz = error_xyz <= QUATERNION_MATCH
        zyx = error_zyx <= QUATERNION_MATCH
        if xyz and zyx:
            result.add(
                "orientation.ambiguous",
                "INFO",
                "This pose cannot tell the two angle conventions apart.",
            )
        elif xyz:
            result.add(
                "orientation.xyz_fixed",
                "INFO",
                "The reported angles are consistent with rotations about fixed X, then Y, then Z.",
            )
        elif zyx:
            result.add(
                "orientation.zyx_fixed",
                "INFO",
                "The reported angles are consistent with rotations about fixed Z, then Y, then X.",
            )
        else:
            result.add(
                "orientation.none", "WARN", "The reported angles match neither expected convention."
            )

    # -----------------------------------------------------------------------------------------
    # C14 Flange RS485, C15 Operator notes
    # -----------------------------------------------------------------------------------------

    def _c14(self) -> None:
        result = self._result("C14")
        result.details = {"baud_rate": None, "parity": None, "stop_bits": None}
        if self._status("C02") != "PASS":
            self._skip_dependency(result, "C02")
            return
        if self._status("C03") != "PASS":
            self._skip_dependency(result, "C03")
            return
        dashboard = self._ensure_dashboard()
        if dashboard is None:
            self._skip_no_dashboard(result)
            return
        try:
            settings = dashboard.get_terminal485()
        except CommandRejected as exc:
            if exc.error_id == UNSUPPORTED_COMMAND_ID:
                result.add(
                    "terminal485.unsupported",
                    "INFO",
                    "This controller does not support GetTerminal485 (it needs version 3.5.7).",
                )
            else:
                result.add(
                    "terminal485.query_failed",
                    "WARN",
                    f"The robot did not answer GetTerminal485(): {_detail(exc)}.",
                )
            return
        except RobotError as exc:
            result.add(
                "terminal485.query_failed",
                "WARN",
                f"The robot did not answer GetTerminal485(): {_detail(exc)}.",
            )
            return
        result.details = {
            "baud_rate": settings.baud_rate,
            "parity": settings.parity,
            "stop_bits": settings.stop_bits,
        }
        if (settings.baud_rate, settings.parity.upper(), settings.stop_bits) == GRIPPER_RS485:
            result.add(
                "terminal485.ok",
                "INFO",
                "Flange RS485: 115200 baud, no parity, 1 stop bit, as the gripper expects.",
            )
        else:
            result.add(
                "terminal485.unexpected",
                "WARN",
                f"Flange RS485 is set to {settings.baud_rate} baud, parity {settings.parity}, "
                f"{settings.stop_bits} stop bit(s). The gripper expects 115200, N, 1.",
            )

    def _stdin_is_terminal(self) -> bool:
        """True if standard input is an interactive terminal."""
        stdin = self._stdin
        if stdin is None:
            return False
        try:
            return bool(stdin.isatty())
        except AttributeError, ValueError, OSError:
            return False

    def _c15(self) -> None:
        result = self._result("C15")
        if not self.options.notes or not self._stdin_is_terminal():
            result.add("notes.skipped", "INFO", "No operator notes were asked for.")
            return
        stdin = self._stdin
        if stdin is None:
            return
        out = self._stdout
        out.write("A few values only you can read. Press Enter to skip any of them.\n")
        notes: dict[str, str] = {}
        for key, prompt in NOTE_PROMPTS:
            out.write(prompt)
            out.flush()
            notes[key] = stdin.readline().strip()
        self.notes = notes
        result.add("notes.recorded", "INFO", "Operator notes recorded.")


def _fmt_seq(values: Sequence[float], digits: int = 3) -> str:
    """Comma-separated numbers."""
    return ", ".join(_num(value, digits) for value in values)


def _state_lines(packet: FeedbackPacket, status_hex: str) -> list[str]:
    """The value listing printed under the C07 snapshot."""
    joints = " ".join(
        f"J{index} {_num(value, 3)}" for index, value in enumerate(packet.q_actual_deg, start=1)
    )
    x, y, z, rx, ry, rz = packet.tool_vector_actual
    temperatures = " ".join(
        f"J{index} {_num(value, 1)}"
        for index, value in enumerate(packet.motor_temperatures, start=1)
    )
    pose = (
        f"Tool pose: x {_num(x)} mm, y {_num(y)} mm, z {_num(z)} mm, "
        f"rx {_num(rx)} deg, ry {_num(ry)} deg, rz {_num(rz)} deg"
    )
    payload = (
        f"Payload: {_num(packet.load_kg)} kg, centre ({_num(packet.center_x_mm)}, "
        f"{_num(packet.center_y_mm)}, {_num(packet.center_z_mm)}) mm"
    )
    digital = (
        f"Digital inputs: {packet.digital_inputs:016x}  "
        f"Digital outputs: {packet.digital_outputs:016x}"
    )
    status = (
        f"Status bytes: enable {packet.enable_status}, drag {packet.drag_status}, running "
        f"{packet.running_status}, error {packet.error_status}, jog {packet.jog_status}"
    )
    return [
        f"Joint angles (deg): {joints}",
        pose,
        f"Active user frame {packet.user_index}: ({_fmt_seq(packet.user_frame)})",
        f"Active tool frame {packet.tool_index}: ({_fmt_seq(packet.tool_frame)})",
        payload,
        digital,
        f"Brake byte: 0x{packet.brake_status:02x}",
        status,
        f"Hand type: {', '.join(str(value) for value in packet.hand_type)}",
        f"Queue: running {packet.run_queued_cmd}, paused {packet.pause_cmd_flag}",
        f"Joint temperatures: {temperatures}",
        f"Quaternion (w, x, y, z): ({_fmt_seq(packet.actual_quaternion, 6)})",
        f"Raw bytes 1008-1039: {status_hex}",
    ]
