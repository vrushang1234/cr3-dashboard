"""Every request, response, WebSocket message and event of ``docs/architecture/api.md``.

This module is the single definition of the API (``PLAN.md`` item 29). The web UI's TypeScript
types are generated from the schema built from it, so names and field names are binding.
Request models reject unknown fields and out-of-range values; response models ignore extras.
"""

from __future__ import annotations

from typing import Annotated, Final, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, model_validator

__all__ = [
    "ERROR_STATUS",
    "Accepted",
    "Alarm",
    "AlarmRef",
    "AlarmsEvent",
    "AlarmsEventData",
    "AlarmsInfo",
    "Bootstrap",
    "Bye",
    "CapabilityName",
    "CapabilityStatus",
    "CartesianStepRequest",
    "ClientEvent",
    "ClientEventData",
    "ConfigChange",
    "ConfigEvent",
    "ConfigEventData",
    "ConfigView",
    "Confirmation",
    "ConfirmationRequest",
    "Confirmed",
    "ControlClientMessage",
    "ControlHello",
    "ControlInfo",
    "ControlLockEvent",
    "ControlLockEventData",
    "ControlServerMessage",
    "ControlSettings",
    "ControlState",
    "ControlWelcome",
    "DiagnosticsEvent",
    "DiagnosticsEventData",
    "DiagnosticsRequest",
    "EndEffectorDescriptor",
    "EndEffectorEvent",
    "EndEffectorEventData",
    "EndEffectorState",
    "ErrorBody",
    "ErrorCode",
    "ErrorMessage",
    "ErrorResponse",
    "Event",
    "EventBase",
    "EventsMessage",
    "ExchangeEvent",
    "ExchangeEventData",
    "ExternalEvent",
    "ExternalEventData",
    "FeedbackFlags",
    "FeedbackInfo",
    "GotoPointRequest",
    "GripperForce",
    "GripperMove",
    "Health",
    "HealthInfo",
    "JointDescriptor",
    "JointJog",
    "JointLimitsRequest",
    "LinkEvent",
    "LinkEventData",
    "LinkInfo",
    "LockInfo",
    "LockRelease",
    "LockRequest",
    "MotionEvent",
    "MotionEventData",
    "MotionHeartbeat",
    "MotionInfo",
    "MotionStart",
    "MotionState",
    "MotionStop",
    "NoticeEvent",
    "NoticeEventData",
    "OperationAccepted",
    "OperationEvent",
    "OperationEventData",
    "OperationInfo",
    "PayloadInfo",
    "PhaseInfo",
    "Ping",
    "Plan",
    "PlanEvent",
    "PlanEventData",
    "PlanRefusal",
    "PlanRequest",
    "PlanSummary",
    "PlotMessage",
    "Point",
    "PointCreate",
    "PointEvent",
    "PointEventData",
    "PointUpdate",
    "Pong",
    "RecordingEvent",
    "RecordingEventData",
    "RecordingInfo",
    "RecordingList",
    "ReleaseReason",
    "RobotDescriptor",
    "RobotState",
    "RobotStateName",
    "RunPlan",
    "SelfTestCheck",
    "SelfTestCondition",
    "SelfTestReport",
    "SelfTestRequest",
    "SelfTestResult",
    "SelfTestStatus",
    "SelftestEvent",
    "SelftestEventData",
    "ServerEvent",
    "ServerEventData",
    "SimControl",
    "SimResult",
    "SpeedRequest",
    "SpeedSetting",
    "StaleFeedbackInfo",
    "StartRecording",
    "StateEvent",
    "StateEventData",
    "StateMessage",
    "StopEvent",
    "StopEventData",
    "StopInfo",
    "StopRequest",
    "StopResponse",
    "StopRobotResult",
    "StoredFile",
    "TakeOver",
    "TelemetryClientMessage",
    "TelemetryHello",
    "TelemetryServerMessage",
    "TelemetrySettings",
    "TelemetrySubscribe",
    "TelemetryWelcome",
]

# --------------------------------------------------------------------------
# 2. Errors
# --------------------------------------------------------------------------

ErrorCode = Literal[
    "invalid_request",
    "token_missing",
    "token_invalid",
    "bad_host",
    "bad_origin",
    "build_mismatch",
    "not_found",
    "unknown_robot",
    "not_implemented",
    "shutting_down",
    "not_lock_holder",
    "lock_held",
    "halt_failed",
    "phase_locked",
    "state_refused",
    "busy",
    "dashboard_down",
    "feedback_not_fresh",
    "not_at_rest",
    "not_ready",
    "not_latched",
    "stop_in_progress",
    "not_external",
    "limits_not_configured",
    "calibration_inconsistent",
    "no_end_effector",
    "end_effector_down",
    "not_homed",
    "at_limit",
    "confirmation_void",
    "plan_void",
    "late",
    "not_synced",
    "motion_active",
    "bad_message",
    "already_recording",
    "not_recording",
    "disk_low",
    "selftest_running",
    "storage_error",
    "internal",
]

# The HTTP status of each code (api.md 2).
ERROR_STATUS: Final[dict[str, int]] = {
    "invalid_request": 422,
    "token_missing": 401,
    "token_invalid": 401,
    "bad_host": 403,
    "bad_origin": 403,
    "build_mismatch": 409,
    "not_found": 404,
    "unknown_robot": 404,
    "not_implemented": 501,
    "shutting_down": 503,
    "not_lock_holder": 403,
    "lock_held": 409,
    "halt_failed": 409,
    "phase_locked": 403,
    "state_refused": 409,
    "busy": 409,
    "dashboard_down": 409,
    "feedback_not_fresh": 409,
    "not_at_rest": 409,
    "not_ready": 409,
    "not_latched": 409,
    "stop_in_progress": 409,
    "not_external": 409,
    "limits_not_configured": 409,
    "calibration_inconsistent": 409,
    "no_end_effector": 409,
    "end_effector_down": 409,
    "not_homed": 409,
    "at_limit": 409,
    "confirmation_void": 409,
    "plan_void": 409,
    "late": 409,
    "not_synced": 409,
    "motion_active": 409,
    "bad_message": 409,
    "already_recording": 409,
    "not_recording": 409,
    "disk_low": 409,
    "selftest_running": 409,
    "storage_error": 500,
    "internal": 500,
}


class _Request(BaseModel):
    """Base of every request model, REST and WebSocket (ruling 97).

    Unknown fields are rejected, and so is every value of the wrong JSON type: a number is a
    JSON number (no string, no boolean; an integer field takes no fraction), a boolean is a
    boolean, a string is a string, and ``NaN`` and ``Infinity`` are not numbers.
    """

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


def _whole_number(value: object) -> object:
    """Refuse what a ``Literal`` of integers lets through: ``True`` equals 1 and so does 1.0."""
    if type(value) is not int:
        raise ValueError("must be an integer, not a boolean or a fraction")
    return value


Direction = Annotated[Literal[-1, 1], BeforeValidator(_whole_number)]


class ErrorBody(BaseModel):
    code: ErrorCode  # stable, machine-readable
    message: str  # one sentence for the operator, ASCII
    robot_id: str | None
    details: dict[str, JsonValue]  # keys per code; {} when none


class ErrorResponse(BaseModel):
    error: ErrorBody


# --------------------------------------------------------------------------
# 5.1 Server and descriptors (phase 1)
# --------------------------------------------------------------------------

RobotStateName = Literal[
    "disconnected",
    "not_in_tcp_mode",
    "wrong_robot",
    "error",
    "external_control",
    "powered_off",
    "powering_on",
    "disabled",
    "enabled_unclaimed",
    "enabled_idle",
    "streaming",
    "queue_move",
    "drag",
    "paused",
    "stop_latched",
]
CapabilityName = Literal[
    "monitor", "record", "power", "jog", "step", "points", "goto", "drag", "gripper"
]


class Health(BaseModel):
    status: Literal["ok", "stopping"]
    name: Literal["cr3-dashboard"]
    server_version: str
    instance_id: str  # random per server start; not secret
    sim: bool


class TelemetrySettings(BaseModel):
    state_hz: int
    plot_batch_ms: int
    stale_after_ms: int  # 300: no `state` for this long means stale


class ControlSettings(BaseModel):
    ping_interval_ms: int  # 1000
    selftest_ping_interval_ms: int  # 100
    heartbeat_interval_ms: int  # 100
    heartbeat_timeout_ms: int  # 300
    lock_grace_s: float  # 5.0


class CapabilityStatus(BaseModel):
    name: CapabilityName
    phase: int  # the phase that introduces it
    implemented: bool
    unlocked: bool
    available: bool
    reason: (
        Literal[
            "not_implemented",
            "phase_locked",
            "no_end_effector",
            "limits_not_configured",
            "calibration_inconsistent",
            "points_file_unavailable",  # points and goto only (BOARD.md ruling 129(e))
        ]
        | None
    )
    message: str  # "" when available


class JointDescriptor(BaseModel):
    index: int  # 1-based
    name: str  # "J1"
    limit_lower_deg: float  # the configured limit, or the ceiling if not configured
    limit_upper_deg: float
    limits_configured: bool
    margin_deg: float  # the dashboard stops this far inside the limit
    ceiling_lower_deg: float
    ceiling_upper_deg: float


class PayloadInfo(_Request):
    mass_kg: float = Field(ge=0.0)
    center_mm: list[float] = Field(min_length=3, max_length=3)  # [x, y, z]


class EndEffectorDescriptor(BaseModel):
    driver: str
    kind: Literal["gripper"]
    name: str
    features: list[Literal["home", "position", "force", "grasp_status"]]
    opening_min_permille: int  # 0 = fully closed
    opening_max_permille: int  # 1000 = fully open
    force_min_percent: int  # 20
    force_max_percent: int  # 100


class PhaseInfo(BaseModel):
    passed: int | None  # null: none, or a simulated robot
    simulated: bool


class RobotDescriptor(BaseModel):
    id: str
    name: str
    driver: str
    model: str  # "CR3"
    ui_model: str | None  # which 3D model the UI loads: "cr3"; null: no 3D view
    simulated: bool
    host: str
    joint_count: int
    joints: list[JointDescriptor]
    payload: PayloadInfo  # configured
    joint_speed_cap_deg_s: float
    tool_speed_cap_mm_s: float
    digital_input_count: int  # 64
    digital_output_count: int  # 64
    end_effector: EndEffectorDescriptor | None
    phase: PhaseInfo
    capabilities: list[CapabilityStatus]  # all nine, in the order of core.md 3.1


class Bootstrap(BaseModel):
    server_version: str
    instance_id: str
    started_utc: str
    ui_build_id: str
    api_schema_sha256: str
    sim: bool
    telemetry: TelemetrySettings
    control: ControlSettings
    speed_fraction_min: float  # 0.05
    speed_fraction_at_start: float  # 0.25
    robots: list[RobotDescriptor]


# --------------------------------------------------------------------------
# 5.2 Robot state
# --------------------------------------------------------------------------


class LinkInfo(BaseModel):
    state: Literal["off", "connecting", "up", "down"]
    reason: str | None  # core.md 4.2
    message: str
    since_ms: float  # server time of the last change
    attempts: int


class FeedbackFlags(BaseModel):
    enabled: bool
    error: bool
    drag: bool
    running: bool
    jog: bool
    queue_running: bool
    queue_paused: bool


class FeedbackInfo(BaseModel):
    packet_seq: int
    age_ms: float  # at the moment this message was built
    fresh: bool  # core.md 4.3, evaluated at that moment
    lag_ms: float
    rate_hz: float
    controller_time_ms: int
    robot_mode: int
    robot_mode_name: str  # protocol.md 7 short name
    robot_type: int
    joints_deg: list[float]
    joints_target_deg: list[float]
    joint_speeds_deg_s: list[float]
    joint_currents: list[float]  # unit not stated by the vendor
    joint_torques: list[float]  # unit not stated by the vendor
    joint_temperatures_c: list[float]
    tcp_pose: list[float]  # pose of the active tool frame in the active user frame
    tcp_speed: list[float]  # [mm/s x3, deg/s x3]
    quaternion_wxyz: list[float] | None  # null when the controller reports all zeros
    speed_ratio_percent: float
    flags: FeedbackFlags
    brake_status: int  # protocol.md 6.4; display only
    digital_inputs_hex: str
    digital_outputs_hex: str
    user_index: int
    tool_index: int
    user_frame: list[float]
    tool_frame: list[float]
    payload: PayloadInfo  # as the controller reports it


class Alarm(BaseModel):
    source: Literal["controller", "servo"]
    joint: int | None  # 1..6 for a servo alarm
    id: int
    known: bool
    level: int | None
    description: str
    cause: str
    solution: str
    limit_joint: int | None  # for controller ids 64..75: the joint at its limit
    limit_side: Literal["positive", "negative"] | None


class AlarmsInfo(BaseModel):
    items: list[Alarm]
    age_ms: float | None  # since the list was fetched; null: not fetched yet
    flag_mismatch: bool


class LockInfo(BaseModel):  # phase 2; before it: available false, holder null
    available: bool
    holder_client_id: str | None
    holder_label: str | None
    since_ms: float | None


class StopInfo(BaseModel):  # phase 2
    latched: bool
    phase: (
        Literal["planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest"] | None
    )
    cause: str | None


class OperationInfo(BaseModel):  # phase 2
    operation_id: str
    kind: Literal[
        "power_on", "enable", "disable", "clear_error", "clear_stop", "drag_start", "drag_stop"
    ]
    started_ms: float
    timeout_s: float


class MotionInfo(BaseModel):  # phase 3
    motion_id: str
    kind: Literal["joint_jog", "cartesian_step", "goto_joint", "goto_linear"]
    status: Literal["running", "stopping"]
    owner_client_id: str | None  # always null: a client id is never sent to another client


class ControlInfo(BaseModel):
    lock: LockInfo
    session_enabled: bool
    stop: StopInfo
    external_latched: bool
    external_reason: str | None
    speed_fraction: float  # 0.05..1.0
    operation: OperationInfo | None
    motion: MotionInfo | None
    at_rest: bool
    # What is in force (ruling 71): each joint's jog cap in deg/s at the current tool frame, before
    # the Dashboard move speed (null until the first packet), the tool reach in use, and whether
    # the motion calibration is the applied one (false: the provisional one).
    jog_caps_deg_s: list[float] | None
    tool_reach_mm: float
    calibration_applied: bool


class EndEffectorState(BaseModel):  # phase 4; before it every value is null, comms "not_connected"
    comms: Literal["ok", "failed", "not_connected"]
    homed: bool | None
    grasp: Literal["moving", "at_target", "holding", "dropped"] | None
    opening_permille: int | None  # 0 closed .. 1000 open
    target_permille: int | None
    force_percent: int | None
    age_ms: float | None
    # Why comms is failed, or (the last two) why it is not_connected again; null before the first
    # Connect gripper of a server run and while ok (gripper.md 4).
    reason: (
        Literal[
            "no_master",
            "no_answer",
            "rejected",
            "timeout",
            "write_not_verified",
            "connect_timeout",
            "link_lost",
            "powered_off",
        ]
        | None
    ) = None
    homing: bool = False  # a Home is in progress
    connecting: bool = False  # a Connect gripper is in progress


class RecordingInfo(BaseModel):
    name: str  # file name of the CSV
    path: str  # absolute
    robot_id: str
    label: str | None
    status: Literal["recording", "complete", "interrupted"]
    stop_reason: Literal["operator", "max_duration", "disk_low", "shutdown", "error"] | None
    started_utc: str
    stopped_utc: str | None
    duration_s: float | None
    rows: int | None
    dropped_rows: int
    size_bytes: int


class HealthInfo(BaseModel):  # the fields of core.md 5 HealthCounters, same names
    packets_total: int
    packet_rate_hz: float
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


class RobotState(BaseModel):
    robot_id: str
    seq: int  # snapshot number; increases
    t_ms: float
    state: RobotStateName
    reason: str | None
    message: str
    dashboard: LinkInfo
    feedback_link: LinkInfo
    motion_link: LinkInfo
    feedback: FeedbackInfo | None  # last known values; null before the first packet
    alarms: AlarmsInfo
    control: ControlInfo
    end_effector: EndEffectorState | None  # null when none is configured
    recording: RecordingInfo | None  # the active recording
    health: HealthInfo


# --------------------------------------------------------------------------
# 5.3 Phase 1 requests and results
# --------------------------------------------------------------------------


class Accepted(BaseModel):
    accepted: Literal[True]


class StartRecording(_Request):
    label: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,32}$")


class RecordingList(BaseModel):
    active: RecordingInfo | None
    items: list[RecordingInfo]  # newest first, including the active one


class DiagnosticsRequest(_Request):
    note: str | None = Field(default=None, max_length=500)  # stored in manifest.json


class StoredFile(BaseModel):
    name: str
    path: str  # absolute
    size_bytes: int
    created_utc: str


class SelfTestRequest(_Request):
    duration_s: float = Field(default=60.0, ge=10.0, le=600.0)


class SelfTestCheck(BaseModel):
    name: str  # core.md 13.3
    value: float | None  # null: not measured
    limit: float
    unit: str  # "ms", "fraction", "count"
    passed: bool | None
    robot_id: str | None  # the robot that gave the worst value, for per-robot checks


class SelfTestCondition(BaseModel):
    name: str
    met: bool
    detail: str


class SelfTestResult(BaseModel):
    test_id: str
    started_utc: str
    duration_s: float
    verdict: Literal["pass", "fail", "incomplete"]
    checks: list[SelfTestCheck]
    conditions: list[SelfTestCondition]
    path: str  # the stored result file
    process_priority: str  # the server's priority class: normal, above_normal, high, not_applicable


class SelfTestStatus(BaseModel):
    running: bool
    test_id: str | None
    elapsed_s: float | None
    duration_s: float | None
    latest: SelfTestResult | None


class ConfigView(BaseModel):
    path: str  # absolute path of the file in use
    config: dict[str, JsonValue]  # the validated configuration, core.md 2.1
    restart_pending: bool  # a saved change is waiting for a restart


# --------------------------------------------------------------------------
# 5.4 Phase 2 requests and results
# --------------------------------------------------------------------------


class StopRequest(_Request):
    reason: str | None = Field(default=None, max_length=200)  # free text for the log


class StopRobotResult(BaseModel):
    robot_id: str
    latched: bool  # false only for a robot without `power`, which has no Stop latch
    state: RobotStateName
    sent_to_robot: bool  # false when the robot has no `power` capability or is not connected


class StopResponse(BaseModel):
    robots: list[StopRobotResult]  # every configured robot


class ConfirmationRequest(_Request):
    action: Literal["enable", "drag_start", "gripper_home"]


class Confirmation(BaseModel):
    token: str
    action: Literal["enable", "drag_start", "gripper_home"]
    message: str  # the dialog text, session.md 7
    expires_in_s: float


class Confirmed(_Request):
    confirm_token: str


class OperationAccepted(BaseModel):
    operation_id: str
    kind: str  # OperationInfo.kind


class SpeedRequest(_Request):
    fraction: float = Field(ge=0.05, le=1.0)


class SpeedSetting(BaseModel):
    fraction: float
    joint_speed_deg_s: float  # fraction x joint cap
    tool_speed_mm_s: float  # fraction x tool cap


class ConfigChange(BaseModel):
    saved: Literal[True]
    restart_required: Literal[True]
    backup_path: str | None


# --------------------------------------------------------------------------
# 5.5 Phase 3 and 4 requests and results
# --------------------------------------------------------------------------

_LINEAR_STEPS_MM: Final = (1.0, 5.0, 10.0)
_ANGULAR_STEPS_DEG: Final = (1.0, 5.0)


class CartesianStepRequest(_Request):
    kind: Literal["cartesian_step"]
    frame: Literal["base", "tool"]
    axis: Literal["x", "y", "z", "rx", "ry", "rz"]
    direction: Direction
    step: float  # x, y, z: 1, 5 or 10 (mm); rx, ry, rz: 1 or 5 (deg)

    @model_validator(mode="after")
    def _step_allowed_for_axis(self) -> CartesianStepRequest:
        allowed = _LINEAR_STEPS_MM if self.axis in ("x", "y", "z") else _ANGULAR_STEPS_DEG
        if self.step not in allowed:
            raise ValueError(f"step for axis {self.axis} must be one of {list(allowed)}")
        return self


class GotoPointRequest(_Request):  # phase 4
    kind: Literal["goto_point"]
    point_id: str
    path: Literal["joint", "linear"]


PlanRequest = Annotated[CartesianStepRequest | GotoPointRequest, Field(discriminator="kind")]


class PlanRefusal(BaseModel):
    code: Literal[
        "no_solution",
        "joint_limit",
        "singularity",
        "kinematics_mismatch",
        "orientation_unverified",
        "frames_changed",
        "controller_error",
        "cancelled",
    ]
    message: str  # says why and where
    sample_index: int | None
    joint: int | None
    pose: list[float] | None  # the sample that failed


class PlanSummary(BaseModel):
    samples: int
    duration_s: float  # at the present speed fraction
    tool_travel_mm: float
    tool_speed_mm_s: float  # the one speed used for the whole path
    joint_travel_deg: list[float]  # per joint, absolute
    start_joints_deg: list[float]
    end_joints_deg: list[float]
    end_pose: list[float]


class Plan(BaseModel):
    plan_id: str  # also the plan token
    robot_id: str
    kind: Literal["cartesian_step", "goto_joint", "goto_linear"]
    request: PlanRequest
    status: Literal["planning", "ready", "refused", "void", "running", "done"]
    run_mode: Literal["click", "hold"]  # click: completes by itself; hold: runs only while held
    progress: float  # 0..1 of planning
    expires_in_s: float | None  # while ready
    summary: PlanSummary | None  # when ready
    refusal: PlanRefusal | None  # when refused
    void_reason: str | None  # session.md 7 reason, when void


class JointLimitsRequest(_Request):
    # joint_count pairs [lower, upper]; the count is checked against the robot by the server
    joint_limits_deg: list[Annotated[list[float], Field(min_length=2, max_length=2)]]


class Point(BaseModel):  # phase 4
    point_id: str
    robot_id: str
    name: str  # 1..40 characters, unique per robot
    revision: int  # +1 at every change
    joints_deg: list[float]
    pose: list[float]  # as the controller reported it
    user_index: int
    tool_index: int
    user_frame: list[float]
    tool_frame: list[float]
    created_utc: str
    updated_utc: str
    frames_match: bool | None  # do the active frames equal the point's now; null: not known
    # Every joint inside the soft range now configured; null: limits not configured.
    inside_limits: bool | None = None


# A point's name is judged by the points store after the blanks around it are removed (1 to 40
# characters, ruling 120(c)); the model only bounds the raw text.
_POINT_NAME_RAW_MAX: Final = 200


class PointCreate(_Request):
    # the arm's present position is stored
    name: str = Field(min_length=1, max_length=_POINT_NAME_RAW_MAX)


class PointUpdate(_Request):
    name: str | None = Field(default=None, min_length=1, max_length=_POINT_NAME_RAW_MAX)
    reteach: bool = False  # true: replace the position with the arm's present one


class GripperMove(_Request):
    opening_permille: int = Field(ge=0, le=1000)  # 0 closed .. 1000 open
    force_percent: int | None = Field(default=None, ge=20, le=100)  # null: keep present setting


class GripperForce(_Request):
    force_percent: int = Field(ge=20, le=100)


# --------------------------------------------------------------------------
# 7. Events (defined before the WebSocket messages that carry them)
# --------------------------------------------------------------------------


class EventBase(BaseModel):
    seq: int  # 1, 2, 3 ... per server instance
    t_ms: float
    utc: str
    robot_id: str | None
    level: Literal["info", "warning", "error"]
    kind: str  # the discriminator
    message: str  # plain words for the log panel


class AlarmRef(BaseModel):
    source: Literal["controller", "servo"]
    joint: int | None
    id: int


class ServerEventData(BaseModel):
    what: Literal["started", "stopping"]


class NoticeEventData(BaseModel):
    code: str


class LinkEventData(BaseModel):
    port: Literal["dashboard", "feedback", "motion"]
    state: Literal["off", "connecting", "up", "down"]
    reason: str | None


class StateEventData(BaseModel):
    previous: RobotStateName
    current: RobotStateName
    reason: str | None


class AlarmsEventData(BaseModel):
    items: list[Alarm]  # the full present list
    raised: list[AlarmRef]
    cleared: list[AlarmRef]


class ExchangeEventData(BaseModel):
    port: str
    origin: Literal["operator", "server", "poll"]
    command: str
    outcome: Literal["reply", "timeout", "closed", "send_failed"]
    reply: str | None
    error_id: int | None
    duration_ms: float


class RecordingEventData(BaseModel):
    what: Literal["started", "stopped", "dropping", "interrupted"]
    recording: RecordingInfo


class DiagnosticsEventData(BaseModel):
    file: StoredFile


class SelftestEventData(BaseModel):
    what: Literal["started", "finished"]
    test_id: str
    verdict: Literal["pass", "fail", "incomplete"] | None


class ClientEventData(BaseModel):
    what: Literal["connected", "disconnected"]
    client_id: str | None  # always null: a client id is a secret of its tab
    client_label: str
    channel: Literal["telemetry", "control"]


class ControlLockEventData(BaseModel):
    holder_client_id: str | None
    holder_label: str | None
    previous_client_id: str | None
    how: Literal["automatic", "requested", "take_over", "released", "expired"]


class OperationEventData(BaseModel):
    operation_id: str
    op: Literal[
        "power_on", "enable", "disable", "clear_error", "clear_stop", "drag_start", "drag_stop"
    ]
    what: Literal["started", "succeeded", "failed"]
    code: ErrorCode | Literal["timeout", "rejected", "link_lost", "alarm", "stopped"] | None
    client_id: str | None
    origin: Literal["operator", "idle_timer", "shutdown", "server"]  # server: a drag rule's stop


class StaleFeedbackInfo(BaseModel):
    """BOARD.md F14 (ruling 93): why the feedback was not fresh when a `stale_feedback` fault
    was raised. `rule`: `silent` (no packet for 100 ms, or the feedback link lost),
    `frozen_clock` (the controller's timestamp did not advance), `backlog` (packets delivered
    late), `no_sample` (no feedback at all; the figures are then null). `age_ms`: time since the
    newest packet was received; `lag_ms` and `controller_dt_ms` of that packet (core.md 4.3)."""

    rule: Literal["silent", "frozen_clock", "backlog", "no_sample"]
    age_ms: float | None
    lag_ms: float | None
    controller_dt_ms: float | None


class StopEventData(BaseModel):
    what: Literal["latched", "escalated", "at_rest", "cleared"]
    phase: (
        Literal["planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest"] | None
    )
    cause: str | None
    client_id: str | None
    # BOARD.md ruling 84: on `escalated`, the fault that took the planned stop of an operator's
    # Stop to the reset rung at once (the cause stays the first one); otherwise null.
    fault: str | None
    # F14: when the latch's cause (or the `fault` above) is `stale_feedback`; otherwise null.
    stale_feedback: StaleFeedbackInfo | None


class ExternalEventData(BaseModel):
    what: Literal["detected", "acknowledged"]
    reason: str | None


class ConfigEventData(BaseModel):
    what: Literal["saved"]
    section: Literal["payload", "joint_limits"]
    backup_path: str | None


class PlanEventData(BaseModel):
    plan: Plan  # sent at every change of its `status`


# The names the page gives its releases (frontend/src/hold/holdToRun.ts, HOLD_STOP_REASONS).
ReleaseReason = Literal[
    "pointerup",
    "pointercancel",
    "lostpointercapture",
    "left-window",
    "blur",
    "hidden",
    "contextmenu",
    "pagehide",
    "disabled",
    "unmount",
    "aborted",
    "stalled",
    "callback-error",
]


class MotionEventData(BaseModel):
    motion_id: str
    motion_kind: Literal["joint_jog", "cartesian_step", "goto_joint", "goto_linear"]
    what: Literal["started", "ended"]
    end_reason: (
        Literal[
            "released",
            "arrived",
            "heartbeat_lost",
            "connection_closed",
            "lock_lost",
            "stop",
            "fault",
            "halted",
        ]
        | None
    )
    client_id: str | None  # always null in events
    # F14: on `ended`, when the motion's fault is `stale_feedback`; otherwise null.
    stale_feedback: StaleFeedbackInfo | None
    # Ruling 99: on `ended` with `end_reason` `released` by the page, the page's reason for
    # letting go; otherwise null.
    release_reason: ReleaseReason | None
    # Phase 4: on `ended` with `end_reason` `arrived` of a planned motion, the largest joint
    # difference between the settled arm and the path's end (motion.md 6); otherwise null.
    arrival_error_deg: float | None = None
    # Ruling 125(e): on `ended`, the motion record's fault whatever its `end_reason`, else null.
    fault: str | None = None


class PointEventData(BaseModel):
    what: Literal["saved", "updated", "deleted"]
    point_id: str
    name: str
    revision: int


class EndEffectorEventData(BaseModel):
    what: Literal[
        "homing",
        "homed",
        "home_failed",
        "moved",
        "object_caught",
        "object_dropped",
        "comms_failed",
        "comms_restored",
        "connecting",
        "disconnected",
    ]
    state: EndEffectorState
    # For `comms_failed` and `disconnected` a reason of gripper.md 4; for `home_failed` one of
    # direction_not_open, rejected, not_started, timeout, no_end, direction_mismatch, comms.
    reason: str | None = None


class ServerEvent(EventBase):
    kind: Literal["server"]
    data: ServerEventData


class NoticeEvent(EventBase):
    kind: Literal["notice"]
    data: NoticeEventData


class LinkEvent(EventBase):
    kind: Literal["link"]
    data: LinkEventData


class StateEvent(EventBase):
    kind: Literal["state"]
    data: StateEventData


class AlarmsEvent(EventBase):
    kind: Literal["alarms"]
    data: AlarmsEventData


class ExchangeEvent(EventBase):
    kind: Literal["exchange"]
    data: ExchangeEventData


class RecordingEvent(EventBase):
    kind: Literal["recording"]
    data: RecordingEventData


class DiagnosticsEvent(EventBase):
    kind: Literal["diagnostics"]
    data: DiagnosticsEventData


class SelftestEvent(EventBase):
    kind: Literal["selftest"]
    data: SelftestEventData


class ClientEvent(EventBase):
    kind: Literal["client"]
    data: ClientEventData


class ControlLockEvent(EventBase):
    kind: Literal["control_lock"]
    data: ControlLockEventData


class OperationEvent(EventBase):
    kind: Literal["operation"]
    data: OperationEventData


class StopEvent(EventBase):
    kind: Literal["stop"]
    data: StopEventData


class ExternalEvent(EventBase):
    kind: Literal["external"]
    data: ExternalEventData


class ConfigEvent(EventBase):
    kind: Literal["config"]
    data: ConfigEventData


class PlanEvent(EventBase):
    kind: Literal["plan"]
    data: PlanEventData


class MotionEvent(EventBase):
    kind: Literal["motion"]
    data: MotionEventData


class PointEvent(EventBase):
    kind: Literal["point"]
    data: PointEventData


class EndEffectorEvent(EventBase):
    kind: Literal["end_effector"]
    data: EndEffectorEventData


Event = Annotated[
    ServerEvent
    | NoticeEvent
    | LinkEvent
    | StateEvent
    | AlarmsEvent
    | ExchangeEvent
    | RecordingEvent
    | DiagnosticsEvent
    | SelftestEvent
    | ClientEvent
    | ControlLockEvent
    | OperationEvent
    | StopEvent
    | ExternalEvent
    | ConfigEvent
    | PlanEvent
    | MotionEvent
    | PointEvent
    | EndEffectorEvent,
    Field(discriminator="kind"),
]

# --------------------------------------------------------------------------
# 6.2 /ws/telemetry
# --------------------------------------------------------------------------


class TelemetryHello(_Request):
    type: Literal["hello"]
    token: str
    build_id: str | None
    client_id: str
    robots: list[str] | None = None  # null: every robot
    plots: bool = False  # send `plot` messages
    instance_id: str | None = None  # the server instance the client last saw
    last_event_seq: int | None = None  # the last event it has


class TelemetrySubscribe(_Request):  # may be sent again at any time
    type: Literal["subscribe"]
    robots: list[str] | None = None
    plots: bool = False


TelemetryClientMessage = Annotated[TelemetryHello | TelemetrySubscribe, Field(discriminator="type")]


class TelemetryWelcome(BaseModel):
    type: Literal["welcome"]
    instance_id: str
    server_version: str
    ui_build_id: str
    started_utc: str
    t_ms: float
    events_reset: bool  # true: the client's event history cannot be continued; discard it
    next_event_seq: int  # the seq of the first event that will follow
    selftest_running: bool


class StateMessage(RobotState):
    type: Literal["state"]


class PlotMessage(BaseModel):
    type: Literal["plot"]
    robot_id: str
    first_packet_seq: int
    gap_before: bool  # samples were lost between the previous batch and this one
    t_ms: list[float]  # one per sample: server time the packet was received
    joints_deg: list[list[float]]  # one row per sample
    joint_speeds_deg_s: list[list[float]]
    joint_currents: list[list[float]]
    joint_temperatures_c: list[list[float]]


class EventsMessage(BaseModel):
    type: Literal["events"]
    events: list[Event]  # in seq order, no gaps within a connection


class Bye(BaseModel):
    type: Literal["bye"]
    code: ErrorCode | Literal["slow_client", "replaced", "shutdown"]
    message: str


class ErrorMessage(BaseModel):
    type: Literal["error"]
    code: ErrorCode
    message: str
    robot_id: str | None
    details: dict[str, JsonValue]


TelemetryServerMessage = Annotated[
    TelemetryWelcome | StateMessage | PlotMessage | EventsMessage | Bye | ErrorMessage,
    Field(discriminator="type"),
]

# --------------------------------------------------------------------------
# 6.3 /ws/control
# --------------------------------------------------------------------------


class ControlHello(_Request):
    type: Literal["hello"]
    token: str
    build_id: str | None
    client_id: str
    t_ms: float


class Ping(_Request):  # phase 1
    type: Literal["ping"]
    n: int
    t_ms: float


class SelfTestReport(_Request):  # phase 1; sent once a second while a self-test runs
    type: Literal["selftest_report"]
    t_ms: float
    document_visible: bool
    plots_visible: bool
    viewer_visible: bool


class LockRequest(_Request):  # phase 2
    type: Literal["lock_request"]
    robot_id: str
    t_ms: float


class TakeOver(_Request):  # phase 2
    type: Literal["take_over"]
    robot_id: str
    t_ms: float


class LockRelease(_Request):  # phase 2
    type: Literal["lock_release"]
    robot_id: str
    t_ms: float


class JointJog(_Request):
    kind: Literal["joint_jog"]
    joint: int = Field(ge=1)  # 1-based; the upper bound is the robot's joint_count
    direction: Direction


class RunPlan(_Request):
    kind: Literal["plan"]
    plan_id: str


class MotionStart(_Request):  # phase 3 (RunPlan of a go-to: phase 4)
    type: Literal["motion_start"]
    robot_id: str
    motion_id: str  # a UUID chosen by the client, never reused
    t_ms: float
    motion: Annotated[JointJog | RunPlan, Field(discriminator="kind")]


class MotionHeartbeat(_Request):  # phase 3
    type: Literal["motion_heartbeat"]
    robot_id: str
    motion_id: str
    n: int
    t_ms: float


class MotionStop(_Request):  # phase 3
    type: Literal["motion_stop"]
    robot_id: str
    motion_id: str
    t_ms: float
    reason: ReleaseReason  # why the page let go (ruling 99)


ControlClientMessage = Annotated[
    ControlHello
    | Ping
    | SelfTestReport
    | LockRequest
    | TakeOver
    | LockRelease
    | MotionStart
    | MotionHeartbeat
    | MotionStop,
    Field(discriminator="type"),
]


class ControlWelcome(BaseModel):
    type: Literal["welcome"]
    instance_id: str
    client_id: str
    client_label: str
    settings: ControlSettings
    selftest_running: bool


class Pong(BaseModel):
    type: Literal["pong"]
    n: int
    t_ms: float  # the ping's t_ms, echoed
    server_t_ms: float
    age_ms: float  # the age the server computed for that ping
    time_synced: bool


class ControlState(BaseModel):  # sent after welcome and at every change, to every control client
    type: Literal["control_state"]
    robot_id: str
    lock: LockInfo
    you_hold: bool
    code: ErrorCode | None  # set when this answers a refused request of yours
    message: str


class MotionState(BaseModel):  # phase 3; sent to the motion's owner
    type: Literal["motion_state"]
    robot_id: str
    motion_id: str
    status: Literal["started", "refused", "stopping", "ended"]
    code: ErrorCode | None  # when refused
    end_reason: (
        Literal[
            "released",
            "arrived",
            "heartbeat_lost",
            "connection_closed",
            "lock_lost",
            "stop",
            "fault",
            "halted",
        ]
        | None
    )
    message: str
    # M6 section 2: a ``plan_void`` refusal carries its ``reason`` here; null otherwise.
    details: dict[str, JsonValue] | None = None


ControlServerMessage = Annotated[
    ControlWelcome | Pong | ControlState | MotionState | Bye | ErrorMessage,
    Field(discriminator="type"),
]

# --------------------------------------------------------------------------
# 11. Simulator routes
# --------------------------------------------------------------------------


class SimControl(_Request):
    op: str  # an operation of the fake robot's control protocol
    args: dict[str, JsonValue] = Field(default_factory=dict)


class SimResult(BaseModel):
    ok: bool
    result: JsonValue | None
    error: str | None
