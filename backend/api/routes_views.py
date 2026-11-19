"""Conversions from the core's records to the API's models (``api.md`` 5 and 7).

Pure functions of their arguments; nothing here touches a robot, a file or the event loop.
"""

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, Final

from pydantic import BaseModel, TypeAdapter

from backend.api import models
from backend.core.capabilities import CapabilityStatus
from backend.core.config import Config, RobotConfig
from backend.core.drivers import end_effector_driver
from backend.core.events import Event
from backend.core.models import ROBOT_MODELS
from backend.core.recording import RecordingInfo
from backend.core.selftest import SelfTestProgress
from backend.core.selftest import SelfTestResult as CoreSelfTestResult
from backend.core.snapshot import (
    AlarmView,
    ControlView,
    EndEffectorView,
    FeedbackView,
    LinkState,
    LinkStatus,
    RobotSnapshot,
    link_message,
)
from backend.core.tracker import is_fresh
from backend.robot.modes import robot_mode_name
from backend.session.control_lock import ControlLocks, LockView

__all__ = [
    "SPEED_FRACTION_AT_START",
    "SPEED_FRACTION_MIN",
    "StateBuilder",
    "event_model",
    "lock_info",
    "plain",
    "recording_model",
    "robot_descriptor",
    "selftest_result_model",
    "selftest_status_model",
    "utc_text",
]

SPEED_FRACTION_MIN: Final = 0.05
SPEED_FRACTION_AT_START: Final = 0.25
_NS_PER_MS: Final = 1_000_000.0
_EVENT_ADAPTER: Final[TypeAdapter[Any]] = TypeAdapter(models.Event)
_LIMIT_ALARM_FIRST: Final = 64
_LIMIT_ALARM_LAST: Final = 75


def utc_text(moment: datetime) -> str:
    """ISO 8601 UTC with milliseconds and ``Z``."""
    value = moment.astimezone(UTC)
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def plain(value: Any) -> Any:
    """A JSON-ready copy: read-only mappings become dicts, tuples become lists."""
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [plain(item) for item in value]
    return value


# --------------------------------------------------------------------------- descriptors


def _capability_model(status: CapabilityStatus) -> models.CapabilityStatus:
    return models.CapabilityStatus.model_validate(
        {
            "name": status.capability.value,
            "phase": status.phase,
            "implemented": status.implemented,
            "unlocked": status.unlocked,
            "available": status.available,
            "reason": status.reason,
            "message": "" if status.available else status.message,
        }
    )


def robot_descriptor(
    robot: RobotConfig,
    config: Config,
    statuses: Sequence[CapabilityStatus],
    *,
    simulated: bool,
    passed: int | None,
) -> models.RobotDescriptor:
    """The ``RobotDescriptor`` of a configured robot (fixed for the life of the server)."""
    spec = ROBOT_MODELS[robot.model]
    configured = robot.joint_limits_deg is not None
    joints: list[models.JointDescriptor] = []
    for index, (ceiling_lower, ceiling_upper) in enumerate(spec.limit_ceilings_deg):
        lower, upper = robot.joint_limits_deg[index] if robot.joint_limits_deg else (None, None)
        joints.append(
            models.JointDescriptor(
                index=index + 1,
                name=f"J{index + 1}",
                limit_lower_deg=ceiling_lower if lower is None else lower,
                limit_upper_deg=ceiling_upper if upper is None else upper,
                limits_configured=configured,
                margin_deg=robot.joint_limit_margin_deg,
                ceiling_lower_deg=ceiling_lower,
                ceiling_upper_deg=ceiling_upper,
            )
        )
    end_effector: models.EndEffectorDescriptor | None = None
    if robot.end_effector is not None:
        described = end_effector_driver(robot.end_effector.driver).describe(robot.end_effector)
        end_effector = models.EndEffectorDescriptor(
            driver=described.driver,
            kind=described.kind,
            name=described.name,
            features=list(described.features),
            opening_min_permille=described.opening_min_permille,
            opening_max_permille=described.opening_max_permille,
            force_min_percent=described.force_min_percent,
            force_max_percent=described.force_max_percent,
        )
    return models.RobotDescriptor(
        id=robot.id,
        name=robot.name,
        driver=robot.driver,
        model=robot.model,
        ui_model=spec.ui_model,
        simulated=simulated,
        host=robot.address.host,
        joint_count=spec.joint_count,
        joints=joints,
        payload=models.PayloadInfo(
            mass_kg=robot.payload.mass_kg, center_mm=list(robot.payload.center_mm)
        ),
        joint_speed_cap_deg_s=config.limits.joint_speed_cap_deg_s,
        tool_speed_cap_mm_s=config.limits.tool_speed_cap_mm_s,
        digital_input_count=64,
        digital_output_count=64,
        end_effector=end_effector,
        phase=models.PhaseInfo(passed=None if simulated else passed, simulated=simulated),
        capabilities=[_capability_model(status) for status in statuses],
    )


# --------------------------------------------------------------------------- state


def lock_info(
    builder: StateBuilder, view: LockView, viewer_id: str | None = None
) -> models.LockInfo:
    """The API form of a lock (``since_ms`` is server time).

    The holder's client id is a secret: it is given only to the holder (``viewer_id``), and
    everyone else gets null with the holder's label."""
    holds = viewer_id is not None and view.holder_client_id == viewer_id
    return models.LockInfo(
        available=view.available,
        holder_client_id=view.holder_client_id if holds else None,
        holder_label=view.holder_label,
        since_ms=None if view.since_ns is None else builder.server_ms(view.since_ns),
    )


class StateBuilder:
    """Builds ``RobotState`` models from snapshots, with the server's clock and configuration.

    It also fills in what only the web layer knows: the control lock (once the web layer has
    attached its locks) and the start time of the pending operation as server time (the core
    keeps it as raw ``perf_counter`` milliseconds)."""

    def __init__(self, config: Config, *, start_ns: int) -> None:
        self._start_ns = start_ns
        self._locks: ControlLocks | None = None
        self._robots: Mapping[str, RobotConfig] = MappingProxyType(
            {robot.id: robot for robot in config.robots}
        )

    def attach_locks(self, locks: ControlLocks) -> None:
        """Show each robot's control lock in the states this builder makes."""
        self._locks = locks

    def server_ms(self, t_ns: int) -> float:
        """Server time in milliseconds for a ``perf_counter_ns`` reading."""
        return (t_ns - self._start_ns) / _NS_PER_MS

    def _link(self, link: LinkStatus, robot: RobotConfig) -> models.LinkInfo:
        port = getattr(robot.address, f"{link.port}_port")
        try:
            text = link_message(link.reason, host=robot.address.host, port=port)
        except ValueError:
            text = ""
        return models.LinkInfo(
            state=link.state.value,
            reason=link.reason,
            message=text,
            since_ms=self.server_ms(link.since_ns),
            attempts=link.attempts,
        )

    @staticmethod
    def _feedback(view: FeedbackView, snapshot: RobotSnapshot, now_ns: int) -> models.FeedbackInfo:
        packet = view.packet
        quaternion = list(packet.actual_quaternion)
        return models.FeedbackInfo(
            packet_seq=view.packet_seq,
            age_ms=max((now_ns - view.t_rx_ns) / _NS_PER_MS, 0.0),
            # core.md 5: after the stream is lost the kept view is not fresh.
            fresh=snapshot.feedback_link.state is LinkState.UP and is_fresh(view, now_ns),
            lag_ms=view.lag_ms,
            rate_hz=snapshot.health.packet_rate_hz,
            controller_time_ms=packet.timestamp_ms,
            robot_mode=packet.robot_mode,
            robot_mode_name=robot_mode_name(packet.robot_mode),
            robot_type=packet.robot_type,
            joints_deg=list(packet.q_actual_deg),
            joints_target_deg=list(packet.q_target_deg),
            joint_speeds_deg_s=list(packet.qd_actual_deg_s),
            joint_currents=list(packet.i_actual),
            joint_torques=list(packet.m_actual),
            joint_temperatures_c=list(packet.motor_temperatures),
            tcp_pose=list(packet.tool_vector_actual),
            tcp_speed=list(packet.tcp_speed_actual),
            quaternion_wxyz=quaternion if any(quaternion) else None,
            speed_ratio_percent=packet.speed_scaling,
            flags=models.FeedbackFlags(
                enabled=packet.enable_status == 1,
                error=packet.error_status == 1,
                drag=packet.drag_status == 1,
                running=packet.running_status == 1,
                jog=packet.jog_status == 1,
                queue_running=packet.run_queued_cmd == 1,
                queue_paused=packet.pause_cmd_flag == 1,
            ),
            brake_status=packet.brake_status,
            digital_inputs_hex=f"{packet.digital_inputs:016x}",
            digital_outputs_hex=f"{packet.digital_outputs:016x}",
            user_index=packet.user_index,
            tool_index=packet.tool_index,
            user_frame=list(packet.user_frame),
            tool_frame=list(packet.tool_frame),
            # As the controller reports it: not a request, so no range check.
            payload=models.PayloadInfo.model_construct(
                mass_kg=packet.load_kg,
                center_mm=[packet.center_x_mm, packet.center_y_mm, packet.center_z_mm],
            ),
        )

    def _alarms(self, view: AlarmView, now_ns: int) -> models.AlarmsInfo:
        items: list[models.Alarm] = []
        for described in view.described:
            info = described.info
            limit_joint: int | None = None
            limit_side: str | None = None
            if described.joint is None and _LIMIT_ALARM_FIRST <= info.alarm_id <= _LIMIT_ALARM_LAST:
                offset = info.alarm_id - _LIMIT_ALARM_FIRST
                limit_joint = offset // 2 + 1
                limit_side = "positive" if offset % 2 == 0 else "negative"
            items.append(
                models.Alarm.model_validate(
                    {
                        "source": info.source,
                        "joint": described.joint,
                        "id": info.alarm_id,
                        "known": info.known,
                        "level": info.level,
                        "description": info.description,
                        "cause": info.cause,
                        "solution": info.solution,
                        "limit_joint": limit_joint,
                        "limit_side": limit_side,
                    }
                )
            )
        age = None if view.t_ns is None else max((now_ns - view.t_ns) / _NS_PER_MS, 0.0)
        return models.AlarmsInfo(items=items, age_ms=age, flag_mismatch=view.flag_mismatch)

    @staticmethod
    def _end_effector(view: EndEffectorView, now_ns: int) -> models.EndEffectorState:
        """``age_ms`` is the time since the last successful poll (gripper.md 5)."""
        age = None if view.t_poll_ns is None else max((now_ns - view.t_poll_ns) / _NS_PER_MS, 0.0)
        return models.EndEffectorState(
            comms=view.comms,
            homed=view.homed,
            grasp=view.grasp,
            opening_permille=view.opening_permille,
            target_permille=view.target_permille,
            force_percent=view.force_percent,
            age_ms=age,
            reason=view.reason,  # a COMMS_REASONS value or None
            homing=view.homing,
            connecting=view.connecting,
        )

    @staticmethod
    def _control(view: ControlView) -> models.ControlInfo:
        operation = view.operation
        motion = view.motion
        return models.ControlInfo(
            lock=models.LockInfo(
                available=False, holder_client_id=None, holder_label=None, since_ms=None
            ),
            session_enabled=view.session_enabled,
            stop=models.StopInfo(
                latched=view.stop.latched,
                phase=None if view.stop.phase is None else view.stop.phase.value,
                cause=view.stop.cause,
            ),
            external_latched=view.external_latched,
            external_reason=view.external_reason,
            speed_fraction=view.speed_fraction,
            operation=None
            if operation is None
            else models.OperationInfo(
                operation_id=operation.operation_id,
                kind=operation.kind,
                started_ms=operation.started_ms,
                timeout_s=operation.timeout_s,
            ),
            motion=None
            if motion is None
            else models.MotionInfo(
                motion_id=motion.motion_id,
                kind=motion.kind,
                status=motion.status,
                owner_client_id=None,  # a client id is never sent to another client
            ),
            at_rest=view.at_rest,
            jog_caps_deg_s=None if view.jog_caps_deg_s is None else list(view.jog_caps_deg_s),
            tool_reach_mm=view.tool_reach_mm,
            calibration_applied=view.calibration_applied,
        )

    def state_arguments(
        self, snapshot: RobotSnapshot, now_ns: int, *, extra_plot_drops: int = 0
    ) -> dict[str, Any]:
        """The fields of ``RobotState`` (and so of ``StateMessage``) for a snapshot."""
        robot = self._robots[snapshot.robot_id]
        health = dataclasses.asdict(snapshot.health)
        health["plot_samples_dropped"] += extra_plot_drops
        end_effector = snapshot.end_effector
        recording = snapshot.recording
        control = self._control(snapshot.control)
        update: dict[str, Any] = {}
        if self._locks is not None:
            update["lock"] = lock_info(self, self._locks.view(snapshot.robot_id))
        if control.operation is not None:
            started_ns = round(control.operation.started_ms * _NS_PER_MS)
            update["operation"] = control.operation.model_copy(
                update={"started_ms": self.server_ms(started_ns)}
            )
        return {
            "robot_id": snapshot.robot_id,
            "seq": snapshot.seq,
            "t_ms": self.server_ms(snapshot.t_ns),
            "state": snapshot.state.value,
            "reason": snapshot.reason,
            "message": snapshot.message,
            "dashboard": self._link(snapshot.dashboard, robot),
            "feedback_link": self._link(snapshot.feedback_link, robot),
            "motion_link": self._link(snapshot.motion_link, robot),
            "feedback": None
            if snapshot.feedback is None
            else self._feedback(snapshot.feedback, snapshot, now_ns),
            "alarms": self._alarms(snapshot.alarms, now_ns),
            "control": control.model_copy(update=update),
            "end_effector": None
            if end_effector is None
            else self._end_effector(end_effector, now_ns),
            "recording": None if recording is None else recording_model(recording),
            "health": models.HealthInfo(**health),
        }

    def state(
        self, snapshot: RobotSnapshot, now_ns: int, *, extra_plot_drops: int = 0
    ) -> models.RobotState:
        """The ``RobotState`` of a snapshot."""
        return models.RobotState(
            **self.state_arguments(snapshot, now_ns, extra_plot_drops=extra_plot_drops)
        )

    def state_message(
        self, snapshot: RobotSnapshot, now_ns: int, *, extra_plot_drops: int = 0
    ) -> models.StateMessage:
        """The ``state`` WebSocket message of a snapshot."""
        return models.StateMessage(
            type="state",
            **self.state_arguments(snapshot, now_ns, extra_plot_drops=extra_plot_drops),
        )


# --------------------------------------------------------------------------- other records


def recording_model(info: RecordingInfo) -> models.RecordingInfo:
    """The API form of a recording."""
    return models.RecordingInfo.model_validate(info.to_json())


def selftest_result_model(result: CoreSelfTestResult) -> models.SelfTestResult:
    """The API form of a self-test result (the stored form without ``format_version``)."""
    return models.SelfTestResult.model_validate(result.to_json())


def selftest_status_model(
    progress: SelfTestProgress, latest: CoreSelfTestResult | None
) -> models.SelfTestStatus:
    """The API form of the self-test's state."""
    return models.SelfTestStatus(
        running=progress.running,
        test_id=progress.test_id,
        elapsed_s=progress.elapsed_s,
        duration_s=progress.duration_s,
        latest=None if latest is None else selftest_result_model(latest),
    )


def event_model(event: Event, *, start_ns: int) -> BaseModel:
    """The API form of an event. One the model cannot hold becomes a ``notice`` that keeps its
    ``seq`` and message, so the sequence never has a gap."""
    base: dict[str, Any] = {
        "seq": event.seq,
        "t_ms": (event.t_ns - start_ns) / _NS_PER_MS,
        "utc": utc_text(event.utc),
        "robot_id": event.robot_id,
        "level": event.level,
        "message": event.message,
    }
    data = plain(event.data)
    if isinstance(data, dict):  # client ids are secrets: an event goes to every client
        data = {k: (None if k.endswith("client_id") else v) for k, v in data.items()}
    try:
        return _EVENT_ADAPTER.validate_python({**base, "kind": event.kind, "data": data})
    except ValueError:
        return models.NoticeEvent.model_validate(
            {**base, "kind": "notice", "data": {"code": "event_invalid"}}
        )
