"""Reading dashboard commands from a byte stream and executing the read-only ones."""

from __future__ import annotations

import contextlib
import math
import re
from collections.abc import Callable
from dataclasses import dataclass

from backend.sim.faults import Faults, IkFailureMode
from backend.sim.gripper import MODBUS_SLOTS, Gripper
from backend.sim.kinematics import ArmModel, KinematicsError, Pose
from backend.sim.state import RobotState

__all__ = [
    "CANONICAL_NAMES",
    "UNMODELLED_DASHBOARD",
    "CloseConnection",
    "Dispatcher",
    "ServoJArgs",
    "extract_commands",
    "format_echo",
    "parse_servoj",
    "split_args",
]

MAX_PENDING_BYTES = 4096
_WHITESPACE = b" \t\r\n"

# Canonical spellings (protocol.md sections 4 and 5), keyed by lower-case name.
CANONICAL_NAMES: dict[str, str] = {
    name.lower(): name
    for name in (
        "RobotMode",
        "GetAngle",
        "GetPose",
        "GetErrorID",
        "PositiveSolution",
        "InverseSolution",
        "GetTerminal485",
        "PowerOn",
        "EnableRobot",
        "DisableRobot",
        "ClearError",
        "ResetRobot",
        "Continue",
        "StartDrag",
        "StopDrag",
        "ModbusCreate",
        "ModbusClose",
        "GetHoldRegs",
        "SetHoldRegs",
        "ServoJ",
    )
}

# Defined in protocol.md 4.2 to 4.4 but not implemented by this build of the fake robot.
UNMODELLED_DASHBOARD: frozenset[str] = frozenset()

# ModbusCreate (vendor guide, "ModbusCreate"): the local Modbus slave is reached at 127.0.0.1 or
# 0.0.0.1; the tool's RS485 slave on port 60000 with isRTU 1 (the guide's example).
_LOCAL_SLAVE_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "0.0.0.1"})
_LOCAL_SLAVE_PORT = 60000

_FLOAT = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_INT = re.compile(r"[+-]?\d+")
_DECIMAL = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+)")


def extract_commands(buffer: bytearray) -> tuple[list[str], bool]:
    """Remove every complete command from `buffer` and return their texts.

    A command runs from its first non-whitespace byte to the first ``)`` after the first ``(``.
    The second result is True when the connection must be closed because 4,096 bytes arrived
    without completing a command.
    """
    commands: list[str] = []
    while True:
        start = 0
        while start < len(buffer) and buffer[start] in _WHITESPACE:
            start += 1
        del buffer[:start]
        if not buffer:
            return commands, False
        opening = buffer.find(b"(")
        closing = buffer.find(b")", opening + 1) if opening >= 0 else -1
        if closing < 0:
            return commands, len(buffer) >= MAX_PENDING_BYTES
        commands.append(bytes(buffer[: closing + 1]).decode("latin-1"))
        del buffer[: closing + 1]


def command_name(text: str) -> str:
    """Lower-case text before the first '('."""
    return text.split("(", 1)[0].strip().lower()


def split_args(text: str) -> list[str]:
    """Arguments of a command text: split on commas at brace depth zero, each stripped."""
    inner = text[text.index("(") + 1 : text.rindex(")")]
    if not inner.strip():
        return []
    parts: list[str] = []
    depth = 0
    current: list[str] = []
    for ch in inner:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(ch)
    parts.append("".join(current).strip())
    return parts


def format_echo(text: str, *, normalised: bool) -> str:
    """The echo of a command: exact, or with canonical name and six-decimal numbers."""
    if not normalised or "(" not in text:
        return text
    name = text.split("(", 1)[0].strip()
    canonical = CANONICAL_NAMES.get(name.lower(), name)
    args = [format(float(a), ".6f") if _DECIMAL.fullmatch(a) else a for a in split_args(text)]
    return f"{canonical}({','.join(args)})"


def fmt(value: float) -> str:
    """Six decimals; negative zero is written as zero."""
    text = format(value, ".6f")
    return "0.000000" if text == "-0.000000" else text


def _fmt_list(values: tuple[float, ...] | list[float]) -> str:
    return ",".join(fmt(v) for v in values)


class CloseConnection(Exception):
    """The command takes effect and the connection is closed without a reply."""


class _Reject(Exception):
    """A command fails with this ErrorID and an empty body."""

    def __init__(self, error_id: int) -> None:
        super().__init__(error_id)
        self.error_id = error_id


def _number(arg: str, k: int) -> float:
    if not _FLOAT.fullmatch(arg):
        raise _Reject(-(30000 + k))
    return float(arg)


def _integer(arg: str, k: int) -> int:
    if not _INT.fullmatch(arg):
        raise _Reject(-(30000 + k))
    return int(arg)


def _index(arg: str, k: int) -> int:
    if not _INT.fullmatch(arg):
        raise _Reject(-(30000 + k))
    value = int(arg)
    if not 0 <= value <= 9:
        raise _Reject(-(40000 + k))
    return value


@dataclass(frozen=True)
class ServoJArgs:
    """A parsed ServoJ command."""

    joints_deg: tuple[float, float, float, float, float, float]
    t_s: float
    lookahead: float
    gain: float


# name -> (position, default, lower, upper) of the optional parameters (protocol.md 5)
_SERVOJ_OPTIONAL: dict[str, tuple[int, float, float, float]] = {
    "t": (7, 0.1, 0.02, 3600.0),
    "lookahead_time": (8, 50.0, 20.0, 100.0),
    "gain": (9, 500.0, 200.0, 1000.0),
}


def parse_servoj(args: list[str]) -> ServoJArgs | int:
    """Parse the arguments of a ServoJ: the ServoJArgs, or the negative ErrorID of the first
    failure (wrong count -20000, unparsable argument k -3000k, outside its range -4000k).

    The first six are positional joint angles; `t`, `lookahead_time` and `gain` follow, each
    named (``t=0.1``) or positional (arguments 7, 8, 9), each optional. A parameter given twice,
    or an unknown name, is an unparsable argument.
    """
    if not 6 <= len(args) <= 9:
        return -20000
    joints: list[float] = []
    given: dict[str, float] = {}
    for k, arg in enumerate(args, 1):
        key, sep, value = arg.partition("=")
        if k <= 6:
            if sep or not _FLOAT.fullmatch(arg):
                return -(30000 + k)
            number = float(arg)
            if not math.isfinite(number):
                return -(40000 + k)
            joints.append(number)
            continue
        if sep:
            name, text = key.strip().lower(), value.strip()
        else:
            name = next((n for n, spec in _SERVOJ_OPTIONAL.items() if spec[0] == k), "")
            text = arg
        if name not in _SERVOJ_OPTIONAL or name in given or not _FLOAT.fullmatch(text):
            return -(30000 + k)
        _, _, low, high = _SERVOJ_OPTIONAL[name]
        number = float(text)
        if not low <= number <= high:
            return -(40000 + k)
        given[name] = number
    return ServoJArgs(
        tuple(joints),  # type: ignore[arg-type]
        given.get("t", 0.1),
        given.get("lookahead_time", 50.0),
        given.get("gain", 500.0),
    )


class Dispatcher:
    """Executes the read-only commands against the state (one handler per lower-case name)."""

    def __init__(
        self,
        state: RobotState,
        model: ArmModel,
        faults: Faults,
        sleep: Callable[[float], None],
        *,
        gripper: Gripper,
        time_scale: float = 1.0,
        studio_speed_ratio: float = 50.0,
        stopped: Callable[[], bool] = lambda: False,
    ) -> None:
        self._gripper = gripper
        self._time_scale = time_scale
        self._studio_speed_ratio = studio_speed_ratio
        self._stopped = stopped
        self._state = state
        self._model = model
        self._faults = faults
        self._sleep = sleep
        self._handlers: dict[str, Callable[[list[str]], str]] = {
            "robotmode": self._robot_mode,
            "getangle": self._get_angle,
            "getpose": self._get_pose,
            "geterrorid": self._get_error_id,
            "positivesolution": self._positive_solution,
            "inversesolution": self._inverse_solution,
            "getterminal485": self._get_terminal485,
            "poweron": self._power_on,
            "enablerobot": self._enable_robot,
            "disablerobot": self._disable_robot,
            "clearerror": self._clear_error,
            "resetrobot": self._reset_robot,
            "continue": self._continue,
            "startdrag": self._start_drag,
            "stopdrag": self._stop_drag,
            "modbuscreate": self._modbus_create,  # run by `execute` with the connection id
            "modbusclose": self._modbus_close,
            "getholdregs": self._get_hold_regs,
            "setholdregs": self._set_hold_regs,
        }

    def knows(self, name: str) -> bool:
        return name in self._handlers

    def execute(
        self, name: str, args: list[str], connection_id: int | None = None
    ) -> tuple[int, str]:
        """Run a known command; returns (ErrorID, body). `connection_id`: the dashboard
        connection it arrived on (a Modbus master remembers the connection that made it)."""
        self._state.settle()
        try:
            if name == "modbuscreate":
                return 0, self._modbus_create(args, connection_id)
            return 0, self._handlers[name](args)
        except _Reject as rejection:
            return rejection.error_id, ""

    # -- helpers --------------------------------------------------------------------------

    def _frames(self, user: int, tool: int) -> tuple[Pose, Pose]:
        with self._state.lock:
            return self._state.user_frames[user], self._state.tool_frames[tool]

    @staticmethod
    def _no_args(args: list[str]) -> None:
        if args:
            raise _Reject(-20000)

    # -- handlers --------------------------------------------------------------------------

    def _robot_mode(self, args: list[str]) -> str:
        self._no_args(args)
        return str(self._state.mode(drag_reported=not self._faults.drag_mode_not_reported))

    def _get_angle(self, args: list[str]) -> str:
        self._no_args(args)
        with self._state.lock:
            return _fmt_list(self._state.joints_deg)

    def _get_pose(self, args: list[str]) -> str:
        user_index: int | None = None
        tool_index: int | None = None
        for k, arg in enumerate(args, 1):
            key, sep, value = arg.partition("=")
            if not sep:
                raise _Reject(-20000)
            key = key.strip().lower()
            if key == "user":
                user_index = _index(value.strip(), k)
            elif key == "tool":
                tool_index = _index(value.strip(), k)
            else:
                raise _Reject(-(30000 + k))
        with self._state.lock:
            joints = self._state.joints_deg
            u = self._state.user_index if user_index is None else user_index
            t = self._state.tool_index if tool_index is None else tool_index
            user, tool = self._frames(u, t)
        pose = self._model.fk(joints, tool=tool, user=user)
        return _fmt_list(pose.as_tuple())

    def _get_error_id(self, args: list[str]) -> str:
        self._no_args(args)
        with self._state.lock:
            lists = [self._state.controller_alarms, *self._state.servo_alarms]
        sep = ", " if self._faults.error_id_list_spaces else ","
        return "[" + sep.join("[" + sep.join(str(i) for i in ids) + "]" for ids in lists) + "]"

    def _get_terminal485(self, args: list[str]) -> str:
        self._no_args(args)
        return "115200,N,1"

    def _positive_solution(self, args: list[str]) -> str:
        if len(args) != 8:
            raise _Reject(-20000)
        joints = [_number(a, k) for k, a in enumerate(args[:6], 1)]
        user_index = _index(args[6], 7)
        tool_index = _index(args[7], 8)
        user, tool = self._frames(user_index, tool_index)
        if self._faults.fk_fail_always:
            raise _Reject(-1)
        delay = self._faults.kinematics_delay_s
        pose = self._model.fk(joints, tool=tool, user=user).as_tuple()
        dx, dy, dz = self._faults.fk_offset_mm
        out = (pose[0] + dx, pose[1] + dy, pose[2] + dz, *pose[3:])
        if delay > 0.0:
            self._sleep(delay)
        return _fmt_list(out)

    def _inverse_solution(self, args: list[str]) -> str:
        if len(args) not in (8, 9, 10):
            raise _Reject(-20000)
        values = [_number(a, k) for k, a in enumerate(args[:6], 1)]
        user_index = _index(args[6], 7)
        tool_index = _index(args[7], 8)
        near_flag = 0
        if len(args) >= 9:
            if not _INT.fullmatch(args[8]):
                raise _Reject(-30009)
            near_flag = int(args[8])
            if near_flag not in (0, 1):
                raise _Reject(-40009)
        near: list[float] | None = None
        if len(args) == 10:
            text = args[9]
            if not (text.startswith("{") and text.endswith("}")):
                raise _Reject(-30010)
            parts = [p.strip() for p in text[1:-1].split(",")]
            if len(parts) != 6 or not all(_FLOAT.fullmatch(p) for p in parts):
                raise _Reject(-30010)
            near = [float(p) for p in parts]
        if near_flag == 1 and near is None:
            raise _Reject(-20000)
        if near_flag == 1 and near is not None:
            seed = near
        else:
            with self._state.lock:
                seed = list(self._state.joints_deg)
        user, tool = self._frames(user_index, tool_index)
        call_number = self._faults.next_ik_call_number()
        jump_after = self._faults.ik_jump_after_calls
        jump_number = self._faults.next_ik_jump_call_number()
        fail_after = self._faults.ik_fail_after_calls
        failing = self._faults.ik_fail_always or (
            fail_after is not None and call_number >= fail_after
        )
        solution: tuple[float, ...] | None = None
        if not failing:
            if self._faults.ik_other_branch and call_number >= 2:
                # the elbow-flipped configuration reaches the same pose
                flipped = (seed[0], seed[1], -seed[2], seed[3], seed[4], seed[5])
                with contextlib.suppress(KinematicsError):
                    solution = self._model.ik(Pose(*values), flipped, tool=tool, user=user)
            if solution is None:
                try:
                    solution = self._model.ik(Pose(*values), seed, tool=tool, user=user)
                except KinematicsError:
                    solution = None
        if self._faults.kinematics_delay_s > 0.0:
            self._sleep(self._faults.kinematics_delay_s)
        if solution is None:
            if self._faults.ik_failure is IkFailureMode.ERROR_AND_ALARM:
                other = self._faults.ik_other_alarm
                self._state.add_controller_alarm(17 if other is None else other)
            raise _Reject(-1)
        out = list(solution)
        out[0] += self._faults.ik_joint_offset_deg
        if jump_after is not None and jump_number >= jump_after:
            out[3] += self._faults.ik_jump_deg  # a configuration flip
        return _fmt_list(out)

    # -- power, enable, alarms (fake-robot.md section 8) --------------------------------------

    def _power_on(self, args: list[str]) -> str:
        self._no_args(args)
        if self._state.begin_power_on(10.0 / self._time_scale) and (
            self._faults.power_on_reply_delayed
        ):
            while self._state.powering_on and not self._stopped():
                self._sleep(0.005)
                self._state.settle()
        return ""

    def _enable_robot(self, args: list[str]) -> str:
        if len(args) not in (0, 1, 4):
            raise _Reject(-20000)
        faults = self._faults
        state = self._state
        if faults.enable_ignored:
            return ""
        with state.lock:
            unavailable = (
                not state.powered
                or state.powering_on
                or state.dragging
                or bool(state.controller_alarms or any(state.servo_alarms))
            )
        if unavailable:
            raise _Reject(-1)
        values = [_number(a, k) for k, a in enumerate(args, 1)]
        for k, value in enumerate(values, 1):
            if (k == 1 and not 0.0 <= value <= 3.0) or (k > 1 and not -500.0 <= value <= 500.0):
                raise _Reject(-(40000 + k))
        if faults.enable_raises_alarms:
            for alarm in faults.enable_raises_alarms:
                state.add_controller_alarm(alarm)
            return ""
        with state.lock:
            if len(values) == 4:
                state.payload = (values[0], values[1], values[2], values[3])
            state.speed_ratio = self._studio_speed_ratio
            state.speeds_deg_s = (0.0,) * 6
            state.queue_running = not faults.queue_stopped_after_enable
            state.begin_enable(1.0 / self._time_scale)
        return ""

    def _disable_robot(self, args: list[str]) -> str:
        self._no_args(args)
        if self._faults.disable_ignored:
            return ""
        self._state.begin_disable(0.3 / self._time_scale)
        if self._faults.disable_closes_connection:
            raise CloseConnection
        return ""

    def _clear_error(self, args: list[str]) -> str:
        self._no_args(args)
        self._state.clear_errors(frozenset(self._faults.persistent_alarms))
        return ""

    def _reset_robot(self, args: list[str]) -> str:
        self._no_args(args)
        if self._faults.reset_ignored:
            return ""
        with self._state.lock:
            self._state.speeds_deg_s = (0.0,) * 6
            self._state.discard_servo()
            if self._faults.reset_stops_queue:
                self._state.queue_running = False
        return ""

    def _continue(self, args: list[str]) -> str:
        self._no_args(args)
        self._state.set_queue(running=True, paused=False)
        return ""

    # -- drag mode (fake-robot.md 9.1) --------------------------------------------------------

    def _start_drag(self, args: list[str]) -> str:
        self._no_args(args)
        if self._faults.start_drag_ignored:
            return ""
        if not self._state.begin_drag(self._faults.start_drag_delay_s / self._time_scale):
            raise _Reject(-1)
        return ""

    def _stop_drag(self, args: list[str]) -> str:
        self._no_args(args)
        if self._faults.stop_drag_ignored:
            return ""
        if not self._state.end_drag():
            raise _Reject(-1)
        return ""

    # -- Modbus masters (fake-robot.md 9.2) ---------------------------------------------------

    def _modbus_create(self, args: list[str], connection_id: int | None = None) -> str:
        """`ModbusCreate(ip,port,slave_id[,isRTU])` (fake-robot.md 9.2; BOARD.md ruling 129(j)).
        A master reaches the gripper only through the controller's own slave on the tool's RS485:
        `ip` one of the two local addresses the vendor's guide names (127.0.0.1, 0.0.0.1), `port`
        60000 and `isRTU` 1 (the guide's example). Anything else is a master the fake cannot
        create (no remote slave, no TCP to the local slave): -1, nothing allocated."""
        if len(args) not in (3, 4):
            raise _Reject(-20000)
        port = _integer(args[1], 2)
        slave_id = _integer(args[2], 3)
        is_rtu = _integer(args[3], 4) if len(args) == 4 else 0
        if args[0] not in _LOCAL_SLAVE_HOSTS or port != _LOCAL_SLAVE_PORT or is_rtu != 1:
            raise _Reject(-1)
        if self._faults.modbus_create_fails:
            raise _Reject(-1)
        index = self._state.create_modbus_master(slave_id, connection_id)
        if index is None:
            raise _Reject(-1)
        self._gripper.master_created(index)
        return str(index)

    def _modbus_close(self, args: list[str]) -> str:
        if len(args) != 1:
            raise _Reject(-20000)
        index = _integer(args[0], 1)
        self._state.close_modbus_master(index)
        self._gripper.master_closed(index)
        return ""

    def _master_reaches_gripper(self, index: int, type_arg: str | None) -> bool:
        """The master exists, holds the gripper's slave id, and the register type is U16."""
        with self._state.lock:
            held = self._state.modbus_slaves[index] if 0 <= index < MODBUS_SLOTS else None
        return held == self._gripper.slave_id and type_arg in (None, "U16")

    def _get_hold_regs(self, args: list[str]) -> str:
        if len(args) not in (3, 4):
            raise _Reject(-20000)
        index = _integer(args[0], 1)
        address = _integer(args[1], 2)
        count = _integer(args[2], 3)
        if not 1 <= count <= 4:
            raise _Reject(-40003)
        if not self._master_reaches_gripper(index, args[3] if len(args) == 4 else None):
            raise _Reject(-1)
        values = self._gripper.read(index, address, count, self._sleep)
        if values is None:
            raise _Reject(-1)
        return ",".join(str(v) for v in values)

    def _set_hold_regs(self, args: list[str]) -> str:
        if len(args) not in (4, 5):
            raise _Reject(-20000)
        index = _integer(args[0], 1)
        address = _integer(args[1], 2)
        count = _integer(args[2], 3)
        text = args[3]
        if not (text.startswith("{") and text.endswith("}")):
            raise _Reject(-30004)
        inner = text[1:-1].strip()
        parts = [part.strip() for part in inner.split(",")] if inner else []
        if not all(_INT.fullmatch(v) for v in parts):
            raise _Reject(-30004)
        if not 1 <= count <= 4 or count != len(parts):
            raise _Reject(-40003)
        values = [int(v) for v in parts]
        if not all(0 <= v <= 65535 for v in values):
            raise _Reject(-40004)
        if not self._master_reaches_gripper(index, args[4] if len(args) == 5 else None):
            raise _Reject(-1)
        if not self._gripper.write(index, address, values, self._sleep):
            raise _Reject(-1)
        return ""
