"""The robot state machine: derivation, command admission and messages (core.md 7).

The state is derived, never stored (``derive_state``, core.md 7.2). Commands are admitted or
refused by ``check_command`` (core.md 7.3). Both are pure functions of their arguments: no clock,
no I/O, no shared state. The tables below are written out literally so they can be checked
against the specification cell by cell.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Final, Literal

from backend.core.capabilities import Capability
from backend.core.snapshot import LinkState, LinkStatus

__all__ = [
    "COMMAND_CAPABILITY",
    "COMMAND_PHASE",
    "COMMAND_TABLE",
    "CommandKind",
    "GuardFacts",
    "RobotState",
    "StateInputs",
    "Verdict",
    "check_command",
    "derive_state",
    "state_message",
]


class RobotState(Enum):
    """The fifteen states of core.md 7.1."""

    DISCONNECTED = "disconnected"
    NOT_IN_TCP_MODE = "not_in_tcp_mode"
    WRONG_ROBOT = "wrong_robot"
    ERROR = "error"
    EXTERNAL_CONTROL = "external_control"
    POWERED_OFF = "powered_off"
    POWERING_ON = "powering_on"
    DISABLED = "disabled"
    ENABLED_UNCLAIMED = "enabled_unclaimed"
    ENABLED_IDLE = "enabled_idle"
    STREAMING = "streaming"
    QUEUE_MOVE = "queue_move"
    DRAG = "drag"
    PAUSED = "paused"
    STOP_LATCHED = "stop_latched"


class CommandKind(Enum):
    """The twenty-four commands of core.md 7.3."""

    REFRESH_ALARMS = "refresh_alarms"
    STOP = "stop"
    CLEAR_STOP = "clear_stop"
    POWER_ON = "power_on"
    ENABLE = "enable"
    DISABLE = "disable"
    AUTO_DISABLE = "auto_disable"
    CLEAR_ERROR = "clear_error"
    SET_SPEED = "set_speed"
    ACKNOWLEDGE_EXTERNAL = "acknowledge_external"
    HALT = "halt"
    JOG_START = "jog_start"
    PLAN_STEP = "plan_step"
    RUN_PLAN = "run_plan"
    MOTION_HEARTBEAT = "motion_heartbeat"
    MOTION_STOP = "motion_stop"
    PLAN_GOTO = "plan_goto"
    SAVE_POINT = "save_point"
    DRAG_START = "drag_start"
    DRAG_STOP = "drag_stop"
    GRIPPER_HOME = "gripper_home"
    GRIPPER_MOVE = "gripper_move"
    GRIPPER_SET_FORCE = "gripper_set_force"
    GRIPPER_CONNECT = "gripper_connect"


# ---------------------------------------------------------------------------------------------
# Derivation (core.md 7.2)
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StateInputs:
    """Everything ``derive_state`` reads."""

    dashboard: LinkStatus
    feedback_link: LinkStatus
    robot_type_ok: bool
    robot_mode: int
    error_status: int
    run_queued_cmd: int
    session_enabled: bool
    stop_latched: bool
    stop_cause: str | None
    external_latched: bool
    external_reason: str | None
    drag_ours: bool
    stream_active: bool
    queue_move_active: bool
    in_settle_time: bool  # a stream of ours ended and the arm has not settled (BOARD.md ruling 59)
    # BOARD.md F15 (ruling 93): a disable of ours (operator, idle timer or shutdown) is pending,
    # and the arm is at rest by measurement (ruling 4) on fresh feedback.
    disable_ours: bool = False
    at_rest: bool = False
    # M6 (gripper.md 11.1): the newest packet's drag flag; D10 reads it beside the mode.
    drag_status: int = 0
    # BOARD.md ruling 121(a): the settle window opened by the end of OUR drag mode is running (or
    # drag mode is still ours, ruling 121(b)); D12 then does not take the arm's own coming to
    # rest for motion from elsewhere.
    drag_settle: bool = False


_TCP_MODE_REASONS: Final[frozenset[str]] = frozenset({"tcp_mode_closed", "tcp_mode_reply"})

# D10: the derived reason for drag mode this server did not start.
_DRAG_STARTED_ELSEWHERE: Final = "drag_started_elsewhere"

# D8: the reason for a mode this server cannot have caused.
_D8_REASONS: Final[Mapping[int, str]] = MappingProxyType(
    {2: "mode_brake_open", 8: "mode_recording", 11: "mode_jog"}
)


def derive_state(inputs: StateInputs) -> tuple[RobotState, str | None]:
    """The state and its reason: the first rule of core.md 7.2 that applies. Total and pure."""
    mode = inputs.robot_mode
    dashboard = inputs.dashboard
    feedback_link = inputs.feedback_link

    # D1
    if dashboard.state is not LinkState.UP or feedback_link.state is not LinkState.UP:
        state = (
            RobotState.NOT_IN_TCP_MODE
            if dashboard.reason in _TCP_MODE_REASONS
            else RobotState.DISCONNECTED
        )
        reason = dashboard.reason if dashboard.state is not LinkState.UP else feedback_link.reason
        return state, reason
    # D2
    if not inputs.robot_type_ok:
        return RobotState.WRONG_ROBOT, None
    # D3
    if mode == 9 or inputs.error_status == 1:
        return RobotState.ERROR, None
    # D4
    if inputs.external_latched:
        return RobotState.EXTERNAL_CONTROL, inputs.external_reason
    # D5
    if mode == 3:
        return RobotState.POWERED_OFF, None
    # D6
    if mode == 1:
        return RobotState.POWERING_ON, None
    # D7
    if mode == 4:
        return RobotState.DISABLED, None
    # D8
    if mode not in (5, 6, 7, 10):
        return RobotState.EXTERNAL_CONTROL, _D8_REASONS.get(mode, "mode_unknown")
    # D9
    if inputs.stop_latched:
        return RobotState.STOP_LATCHED, inputs.stop_cause
    # D10 (M6: or the drag flag, gripper.md 11.1)
    if mode == 6 or inputs.drag_status == 1:
        if inputs.drag_ours:
            return RobotState.DRAG, None
        return RobotState.EXTERNAL_CONTROL, _DRAG_STARTED_ELSEWHERE
    # D11
    if mode == 10 or (inputs.session_enabled and inputs.run_queued_cmd == 0):
        return RobotState.PAUSED, None
    # D12 (ruling 121(a): the settling after drag mode of ours is not motion from elsewhere)
    if not inputs.session_enabled:
        if mode == 5 or inputs.drag_settle or _running_is_our_disable(inputs):
            return RobotState.ENABLED_UNCLAIMED, None
        return RobotState.EXTERNAL_CONTROL, "moved_elsewhere"
    # D13
    if inputs.stream_active:
        return RobotState.STREAMING, None
    # D14
    if inputs.queue_move_active:
        return RobotState.QUEUE_MOVE, None
    # D15
    if mode == 5:
        return RobotState.ENABLED_IDLE, None
    # D16: mode is 7 here (5, 6 and 10 are handled above)
    if inputs.in_settle_time or _running_is_our_disable(inputs):
        return RobotState.ENABLED_IDLE, None
    return RobotState.EXTERNAL_CONTROL, "moved_elsewhere"


def _running_is_our_disable(inputs: StateInputs) -> bool:
    """BOARD.md F15 (ruling 93): mode 7 that only lingers while a disable of ours is pending.

    After a stream of ours ended (the settle window of ruling 59 still open) or with the arm at
    rest by measurement, a mode still reading "running" while this server's own disable
    (operator, idle timer or shutdown) is pending is that disable's doing, not motion from
    elsewhere: no ``external_control`` state is derived, published or logged for it. A moving
    arm outside the window is still ``moved_elsewhere``.
    """
    return (
        inputs.robot_mode == 7 and inputs.disable_ours and (inputs.in_settle_time or inputs.at_rest)
    )


# ---------------------------------------------------------------------------------------------
# Command admission (core.md 7.3)
# ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class GuardFacts:
    """Everything a guard of core.md 7.3 reads."""

    dashboard_up: bool
    feedback_fresh: bool
    at_rest: bool
    enable_status: int
    stop_latched: bool
    stop_at_rest: bool
    external_latched: bool
    operation_pending: bool
    limits_configured: bool
    gate_ready: bool
    command_late: bool
    confirmation_ok: bool
    plan_ok: bool
    has_end_effector: bool
    end_effector_ok: bool
    gripper_homed: bool
    # G4 in every state (BOARD.md ruling 141(d)): the Stop sequence's DisableRobot() is
    # outstanding (core.md 7.3).
    disable_outstanding: bool = False


@dataclass(frozen=True, slots=True)
class Verdict:
    """The result of command admission."""

    allowed: bool
    code: str | None  # the refusal code; None when allowed


_C = CommandKind
_S = RobotState
_CAP = Capability

COMMAND_CAPABILITY: Final[Mapping[CommandKind, Capability | None]] = MappingProxyType(
    {
        _C.REFRESH_ALARMS: _CAP.MONITOR,
        _C.STOP: None,
        _C.CLEAR_STOP: _CAP.POWER,
        _C.POWER_ON: _CAP.POWER,
        _C.ENABLE: _CAP.POWER,
        _C.DISABLE: _CAP.POWER,
        _C.AUTO_DISABLE: _CAP.POWER,
        _C.CLEAR_ERROR: _CAP.POWER,
        _C.SET_SPEED: _CAP.POWER,
        _C.ACKNOWLEDGE_EXTERNAL: _CAP.POWER,
        _C.HALT: _CAP.POWER,
        _C.JOG_START: _CAP.JOG,
        _C.PLAN_STEP: _CAP.STEP,
        # "step or goto": the caller passes the plan's capability to check_command.
        _C.RUN_PLAN: _CAP.STEP,
        _C.MOTION_HEARTBEAT: None,
        _C.MOTION_STOP: None,
        _C.PLAN_GOTO: _CAP.GOTO,
        _C.SAVE_POINT: _CAP.POINTS,
        _C.DRAG_START: _CAP.DRAG,
        _C.DRAG_STOP: _CAP.DRAG,
        _C.GRIPPER_HOME: _CAP.GRIPPER,
        _C.GRIPPER_MOVE: _CAP.GRIPPER,
        _C.GRIPPER_SET_FORCE: _CAP.GRIPPER,
        _C.GRIPPER_CONNECT: _CAP.GRIPPER,
    }
)

COMMAND_PHASE: Final[Mapping[CommandKind, int]] = MappingProxyType(
    {
        _C.REFRESH_ALARMS: 1,
        _C.STOP: 2,
        _C.CLEAR_STOP: 2,
        _C.POWER_ON: 2,
        _C.ENABLE: 2,
        _C.DISABLE: 2,
        _C.AUTO_DISABLE: 2,
        _C.CLEAR_ERROR: 2,
        _C.SET_SPEED: 2,
        _C.ACKNOWLEDGE_EXTERNAL: 2,
        _C.HALT: 2,
        _C.JOG_START: 3,
        _C.PLAN_STEP: 3,
        _C.RUN_PLAN: 3,
        _C.MOTION_HEARTBEAT: 3,
        _C.MOTION_STOP: 3,
        _C.PLAN_GOTO: 4,
        _C.SAVE_POINT: 4,
        _C.DRAG_START: 4,
        _C.DRAG_STOP: 4,
        _C.GRIPPER_HOME: 4,
        _C.GRIPPER_MOVE: 4,
        _C.GRIPPER_SET_FORCE: 4,
        _C.GRIPPER_CONNECT: 4,
    }
)

# The column order of the table in core.md 7.3.
_COLUMNS: Final[tuple[RobotState, ...]] = (
    _S.DISCONNECTED,  # DISC
    _S.NOT_IN_TCP_MODE,  # NTCP
    _S.WRONG_ROBOT,  # WRONG
    _S.ERROR,  # ERR
    _S.EXTERNAL_CONTROL,  # EXT
    _S.POWERED_OFF,  # POFF
    _S.POWERING_ON,  # PON
    _S.DISABLED,  # DIS
    _S.ENABLED_UNCLAIMED,  # EUNC
    _S.ENABLED_IDLE,  # IDLE
    _S.STREAMING,  # STRM
    _S.QUEUE_MOVE,  # QMOV
    _S.DRAG,  # DRAG
    _S.PAUSED,  # PAUS
    _S.STOP_LATCHED,  # LATCH
)

# core.md 7.3, one row per command, cells in _COLUMNS order:
#   DISC NTCP WRONG ERR EXT POFF PON DIS EUNC IDLE STRM QMOV DRAG PAUS LATCH
_ROWS: Final[Mapping[CommandKind, str]] = MappingProxyType(
    {
        _C.REFRESH_ALARMS: "g - g g g g g g g g g g g g g",
        _C.STOP: "Y Y Y Y Y Y Y Y Y Y Y Y Y Y Y",
        _C.CLEAR_STOP: "- - g g g g g g - - - - - - g",
        _C.POWER_ON: "- - - - - Y - - - - - - - - -",
        _C.ENABLE: "- - - - - - - g g - - - - g g",
        _C.DISABLE: "- - - g g - - - Y Y - - - Y g",
        _C.AUTO_DISABLE: "- - - - - - - - Y Y - - - - g",
        _C.CLEAR_ERROR: "- - - Y - - - - - - - - - - -",
        _C.SET_SPEED: "Y Y Y Y Y Y Y Y Y Y Y Y Y Y Y",
        _C.ACKNOWLEDGE_EXTERNAL: "g g g g g g g g g g g g g g g",
        _C.HALT: "Y Y Y Y Y Y Y Y Y Y Y Y Y Y Y",
        _C.JOG_START: "- - - - - - - - - g - - - - -",
        _C.PLAN_STEP: "- - - - - - - - - g - - - - -",
        _C.RUN_PLAN: "- - - - - - - - - g - - - - -",
        _C.MOTION_HEARTBEAT: "Y Y Y Y Y Y Y Y Y Y Y Y Y Y Y",
        _C.MOTION_STOP: "Y Y Y Y Y Y Y Y Y Y Y Y Y Y Y",
        _C.PLAN_GOTO: "- - - - - - - - - g - - - - -",
        _C.SAVE_POINT: "- - - g g g - g g g - - g g g",
        _C.DRAG_START: "- - - - - - - - - g - - - - -",
        _C.DRAG_STOP: "- - - - - - - - - - - - Y - -",
        _C.GRIPPER_HOME: "- - - - - - - g g g - - g g -",
        _C.GRIPPER_MOVE: "- - - - - - - g g g - - g g -",
        _C.GRIPPER_SET_FORCE: "- - - - - - - g g g - - g g -",
        _C.GRIPPER_CONNECT: "- - - - - - - g g - - - - - -",
    }
)


type _Cell = Literal["Y", "g", "-"]


def _row(cells: str) -> Mapping[RobotState, _Cell]:
    values = cells.split()
    if len(values) != len(_COLUMNS) or not set(values) <= {"Y", "g", "-"}:
        raise ValueError(f"Malformed command table row {cells!r}.")
    row: dict[RobotState, _Cell] = {}
    for state, value in zip(_COLUMNS, values, strict=True):
        row[state] = "Y" if value == "Y" else "g" if value == "g" else "-"
    return MappingProxyType(row)


COMMAND_TABLE: Final[Mapping[CommandKind, Mapping[RobotState, Literal["Y", "g", "-"]]]] = (
    MappingProxyType({kind: _row(cells) for kind, cells in _ROWS.items()})
)

# Rows marked with a dagger in core.md 7.3: a pending operation does not refuse them.
_NOT_BUSY_CHECKED: Final[frozenset[CommandKind]] = frozenset(
    {
        _C.REFRESH_ALARMS,
        _C.STOP,
        _C.SET_SPEED,
        _C.ACKNOWLEDGE_EXTERNAL,
        _C.HALT,
        _C.MOTION_HEARTBEAT,
        _C.MOTION_STOP,
        _C.SAVE_POINT,
    }
)

# T2.2 acceptance criterion 4: refused in every state while the Stop latch is set; the gripper
# commands too, gripper_connect included (core.md 7.3).
_MOTION_STARTING: Final[frozenset[CommandKind]] = frozenset(
    {
        _C.JOG_START,
        _C.RUN_PLAN,
        _C.DRAG_START,
        _C.GRIPPER_HOME,
        _C.GRIPPER_MOVE,
        _C.GRIPPER_SET_FORCE,
        _C.GRIPPER_CONNECT,
    }
)


# Guards: each returns the refusal code of its first failing condition, or None.
type _Guard = Callable[[RobotState, GuardFacts], str | None]


def _g1(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.dashboard_up else "dashboard_down"


def _g2(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.stop_latched:
        return "not_latched"
    if not f.stop_at_rest:
        return "stop_in_progress"
    if not f.feedback_fresh:
        return "feedback_not_fresh"
    return None


def _g3(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.confirmation_ok:
        return "confirmation_void"
    if not f.at_rest:  # at rest already includes "no stream is active" (core.md 4.3)
        return "not_at_rest"
    if f.stop_latched and not f.stop_at_rest:
        # Ruling 141(c): under a latched Stop, the sequence at rest, no DisableRobot() of it
        # outstanding and no restart due (the core folds all three into ``stop_at_rest``).
        return "stop_in_progress"
    return None


def _g4(state: RobotState, f: GuardFacts) -> str | None:
    if state in (_S.ERROR, _S.EXTERNAL_CONTROL):
        if f.enable_status != 1:
            return "state_refused"
        if not f.at_rest:
            return "not_at_rest"
    elif state is _S.STOP_LATCHED:
        if not f.stop_at_rest:
            return "stop_in_progress"
    else:
        # The table marks G4 only in ERR, EXT and LATCH; anywhere else it is not defined.
        return "state_refused"
    # Ruling 141(d): in every state, no DisableRobot() of the Stop sequence outstanding.
    return "stop_in_progress" if f.disable_outstanding else None


def _g5(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.external_latched else "not_external"


def _g6(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.limits_configured:
        return "limits_not_configured"
    if not f.gate_ready:
        return "not_ready"
    if f.command_late:
        return "late"
    return None


def _g7(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.limits_configured:
        return "limits_not_configured"
    if not f.feedback_fresh:
        return "feedback_not_fresh"
    if not f.at_rest:
        return "not_at_rest"
    return None


def _g8(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.plan_ok else "plan_void"


def _g9(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.feedback_fresh:
        return "feedback_not_fresh"
    if not f.at_rest:
        return "not_at_rest"
    return None


def _g10(_state: RobotState, f: GuardFacts) -> str | None:
    if not f.has_end_effector:
        return "no_end_effector"
    if not f.end_effector_ok:
        return "end_effector_down"
    return None


def _g11(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.gripper_homed else "not_homed"


def _g12(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.limits_configured else "limits_not_configured"


def _g13(_state: RobotState, f: GuardFacts) -> str | None:
    return None if f.has_end_effector else "no_end_effector"


# The guard column of core.md 7.3, in the order written there.
_GUARDS: Final[Mapping[CommandKind, tuple[_Guard, ...]]] = MappingProxyType(
    {
        _C.REFRESH_ALARMS: (_g1,),
        _C.STOP: (),
        _C.CLEAR_STOP: (_g2,),
        _C.POWER_ON: (),
        _C.ENABLE: (_g3,),
        _C.DISABLE: (_g4,),
        _C.AUTO_DISABLE: (_g4,),
        _C.CLEAR_ERROR: (),
        _C.SET_SPEED: (),
        _C.ACKNOWLEDGE_EXTERNAL: (_g5,),
        _C.HALT: (),
        _C.JOG_START: (_g6,),
        _C.PLAN_STEP: (_g7,),
        _C.RUN_PLAN: (_g6, _g8),
        _C.MOTION_HEARTBEAT: (),
        _C.MOTION_STOP: (),
        _C.PLAN_GOTO: (_g7,),
        _C.SAVE_POINT: (_g9,),
        _C.DRAG_START: (_g3, _g12),
        _C.DRAG_STOP: (),
        _C.GRIPPER_HOME: (_g10, _g3),
        _C.GRIPPER_MOVE: (_g10, _g11),
        _C.GRIPPER_SET_FORCE: (_g10,),
        _C.GRIPPER_CONNECT: (_g13,),
    }
)

_PLAN_CAPABILITIES: Final[frozenset[Capability]] = frozenset({_CAP.STEP, _CAP.GOTO})


def _capabilities_of(
    kind: CommandKind, plan_capability: Capability | None
) -> tuple[Capability, ...]:
    if kind is _C.RUN_PLAN:
        if plan_capability is None:
            # The plan's kind is not known: require both, which can only refuse more.
            return (_CAP.STEP, _CAP.GOTO)
        if plan_capability not in _PLAN_CAPABILITIES:
            raise ValueError(f"A plan's capability is step or goto, not {plan_capability.value}.")
        return (plan_capability,)
    capability = COMMAND_CAPABILITY[kind]
    return () if capability is None else (capability,)


def check_command(
    kind: CommandKind,
    state: RobotState,
    facts: GuardFacts,
    *,
    implemented: frozenset[Capability],
    granted: frozenset[Capability],
    plan_capability: Capability | None = None,
) -> Verdict:
    """Admit or refuse a command by the four steps of core.md 7.3, in order.

    For ``run_plan`` pass the plan's capability (``step`` or ``goto``) as ``plan_capability``;
    without it both are required. A command whose capability is "none" passes steps 1 and 2.
    """
    capabilities = _capabilities_of(kind, plan_capability)
    # 1. capability implemented
    if any(capability not in implemented for capability in capabilities):
        return Verdict(allowed=False, code="not_implemented")
    # 2. capability granted
    if any(capability not in granted for capability in capabilities):
        return Verdict(allowed=False, code="phase_locked")
    # 3. a pending operation (not for rows marked with a dagger)
    if facts.operation_pending and kind not in _NOT_BUSY_CHECKED:
        return Verdict(allowed=False, code="busy")
    # 4. the table
    cell = COMMAND_TABLE[kind][state]
    if cell == "-":
        if kind is CommandKind.CLEAR_STOP and facts.stop_latched and not facts.stop_at_rest:
            # motion.md 12: while a Stop sequence has not reached at_rest (for example the robot
            # is disconnected and its motion is unknown) the answer says why, in every state.
            return Verdict(allowed=False, code="stop_in_progress")
        return Verdict(allowed=False, code="state_refused")
    if kind in _MOTION_STARTING and facts.stop_latched:
        return Verdict(allowed=False, code="state_refused")
    if kind is _C.POWER_ON and facts.stop_latched and not facts.stop_at_rest:
        # Ruling 141(c): the power_on row has no guard; under a latched Stop it is refused as
        # G3 refuses enable, until the sequence is at rest with nothing of it outstanding.
        return Verdict(allowed=False, code="stop_in_progress")
    if cell == "g":
        for guard in _GUARDS[kind]:
            code = guard(state, facts)
            if code is not None:
                return Verdict(allowed=False, code=code)
    return Verdict(allowed=True, code=None)


# ---------------------------------------------------------------------------------------------
# Messages (core.md 6 and 7.6)
# ---------------------------------------------------------------------------------------------

_FIXED_MESSAGES: Final[Mapping[RobotState, str]] = MappingProxyType(
    {
        _S.POWERED_OFF: "The arm is powered off.",
        _S.POWERING_ON: "The arm is starting up. This takes about 10 seconds.",
        _S.DISABLED: "The arm is disabled; its brakes are on.",
        _S.ENABLED_UNCLAIMED: (
            "The arm is enabled, but not by this dashboard session. Press Enable before moving it."
        ),
        _S.ENABLED_IDLE: "Ready.",
        _S.STREAMING: "Moving.",
        _S.QUEUE_MOVE: "Running a queued move.",
        _S.DRAG: "Drag mode: the arm can be moved by hand.",
        _S.PAUSED: "The robot's command queue is paused. Press Enable to resume it.",
        _S.STOP_LATCHED: "Stopped. Press Clear Stop to allow motion again.",
    }
)

# Reasons that only the latched detection of core.md 6.2 produces.
_LATCHED_ONLY_REASONS: Final[frozenset[str]] = frozenset(
    {
        "disabled_elsewhere",
        "speed_ratio_changed",
        "drag_started_during_session",
        "moved_during_session",
        # Ruling 7 (BOARD.md, rulings after the Phase 1 and 2 review).
        "mode_brake_open_during_session",
        "mode_recording_during_session",
        "mode_jog_during_session",
    }
)


# The message of D10's derived reason (core.md 7.6, M6). Its last sentence says what ends drag
# mode: Stop only where Stop sends StopDrag() (``drag`` available), otherwise the robot itself
# (BOARD.md ruling 167(c)). The page has the same words (frontend/src/panels/points/text.ts).
_DRAG_ELSEWHERE_MESSAGE: Final = (
    "The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag "
    "mode off."
)
_DRAG_ELSEWHERE_AT_ROBOT_MESSAGE: Final = (
    "The arm is in drag mode that this dashboard session did not start. Turn drag mode off at "
    "the robot."
)


def state_message(
    state: RobotState,
    reason: str | None,
    *,
    link_text: str,
    detail: str,
    stop_ends_drag: bool = True,
) -> str:
    """The operator message for a state (core.md 6.1, 6.2 and 7.6).

    ``link_text`` is the link message (``link_message``) used in ``DISCONNECTED`` and
    ``NOT_IN_TCP_MODE``. ``detail`` fills the state's variable part: the alarm count in ``ERROR``;
    in ``EXTERNAL_CONTROL`` the robot mode name, or the observation for a latched reason; in
    ``WRONG_ROBOT`` the text "{value} ({name}), but the configuration says {model}".
    ``stop_ends_drag`` is true when Stop would send ``StopDrag()`` (the robot's ``drag``
    capability available); the message of drag mode started elsewhere offers Stop only then.
    """
    if state in (_S.DISCONNECTED, _S.NOT_IN_TCP_MODE):
        return link_text
    if state is _S.WRONG_ROBOT:
        return (
            f"The robot reports type {detail}. The dashboard stays read-only. "
            "Correct config.yaml and restart."
        )
    if state is _S.ERROR:
        return f"The robot has {detail} alarm(s). See the alarm list."
    if state is _S.EXTERNAL_CONTROL:
        if reason == _DRAG_STARTED_ELSEWHERE:
            return _DRAG_ELSEWHERE_MESSAGE if stop_ends_drag else _DRAG_ELSEWHERE_AT_ROBOT_MESSAGE
        if reason in _LATCHED_ONLY_REASONS:
            return (
                f"Something other than this dashboard changed the robot ({detail}). The dashboard "
                "is read-only until you acknowledge this and enable again."
            )
        return (
            "Something other than this dashboard is controlling the robot "
            f"(robot mode: {detail}). The dashboard is read-only."
        )
    return _FIXED_MESSAGES[state]
