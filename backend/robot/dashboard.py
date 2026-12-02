"""The read-only dashboard client (protocol.md section 4.1, preflight.md section 3).

``ReadOnlyDashboard`` can send only the seven read-only queries. Any other command is refused
with ``CommandNotAllowed`` before the socket is touched.
"""

import logging
import string
from collections.abc import Mapping, Sequence
from typing import Final, Literal

from backend.robot.errors import (
    CommandNotAllowed,
    CommandRejected,
    ConnectionClosed,
    EchoMismatch,
    MalformedReply,
    NotInTcpMode,
    ReplyTimeout,
)
from backend.robot.transport import TextChannel
from backend.robot.wire import (
    EchoClass,
    ErrorIds,
    Reply,
    Terminal485,
    classify_echo,
    clear_error_command,
    command_name,
    continue_command,
    disable_robot_command,
    enable_robot_command,
    get_angle_command,
    get_error_id_command,
    get_hold_regs_command,
    get_pose_command,
    get_terminal485_command,
    inverse_solution_command,
    mentions_not_tcp_mode,
    modbus_close_command,
    modbus_create_command,
    parse_error_ids,
    parse_integer,
    parse_integers,
    parse_numbers,
    parse_reply,
    parse_terminal485,
    positive_solution_command,
    power_on_command,
    reset_robot_command,
    robot_mode_command,
    set_hold_regs_command,
    start_drag_command,
    stop_drag_command,
)

__all__ = [
    "DRAG_COMMANDS",
    "MODBUS_COMMANDS",
    "POWER_COMMANDS",
    "READ_ONLY_COMMANDS",
    "REPLY_TIMEOUT_S",
    "ControlDashboard",
    "ReadOnlyDashboard",
    "Six",
]

_log = logging.getLogger("cr3.robot.dashboard")

READ_ONLY_COMMANDS: Final[frozenset[str]] = frozenset(
    {
        "robotmode",
        "getangle",
        "getpose",
        "geterrorid",
        "positivesolution",
        "inversesolution",
        "getterminal485",
    }
)

POWER_COMMANDS: Final[frozenset[str]] = frozenset(
    {"poweron", "enablerobot", "disablerobot", "clearerror", "resetrobot", "continue"}
)
DRAG_COMMANDS: Final[frozenset[str]] = frozenset({"startdrag", "stopdrag"})
MODBUS_COMMANDS: Final[frozenset[str]] = frozenset(
    {"modbuscreate", "modbusclose", "getholdregs", "setholdregs"}
)

_DEFAULT_REPLY_TIMEOUT_S: Final[float] = 2.0
_MAX_MASTER_INDEX: Final[int] = 4

# Reply timeout in seconds by lower-cased command name; any other name waits 2.0 s.
REPLY_TIMEOUT_S: Final[Mapping[str, float]] = {
    "poweron": 15.0,
    # protocol.md 3.6: the controller answers EnableRobot only once the arm is enabled (seen on
    # the robot: the enable flag 3.8 s after the command, no reply within 2.0 s).
    "enablerobot": 8.0,
    **dict.fromkeys(DRAG_COMMANDS, 2.0),
    **dict.fromkeys(MODBUS_COMMANDS, 1.0),
}

Six = tuple[float, float, float, float, float, float]

# A request is one command: printable ASCII without spaces, one bracket pair, ending at ")".
_PRINTABLE: Final[frozenset[str]] = frozenset(
    char for char in string.printable if char not in string.whitespace
)


def _is_single_request(command: str) -> bool:
    """True if ``command`` is exactly one request with nothing after its closing bracket."""
    return (
        command.endswith(")")
        and command.count("(") == 1
        and command.count(")") == 1
        and ";" not in command
        and all(char in _PRINTABLE for char in command)
    )


def _six(values: tuple[float, ...]) -> Six:
    """Narrow a parsed tuple of six floats to the ``Six`` type."""
    return (values[0], values[1], values[2], values[3], values[4], values[5])


class ReadOnlyDashboard:
    """Sends only the read-only queries of protocol.md section 4.1 on a ``TextChannel``."""

    def __init__(self, channel: TextChannel, *, reply_timeout_s: float = 2.0) -> None:
        """Wrap ``channel``; each reply is awaited for at most ``reply_timeout_s`` seconds."""
        self._channel = channel
        self._reply_timeout_s = reply_timeout_s
        self._allowed: frozenset[str] = READ_ONLY_COMMANDS

    def _timeout_for(self, name: str) -> float:  # noqa: ARG002
        """Seconds to wait for the reply to the command ``name`` (lower-cased)."""
        return self._reply_timeout_s

    @property
    def channel(self) -> TextChannel:
        """The underlying text channel."""
        return self._channel

    def _refuse(self, command: str) -> CommandNotAllowed:
        """Build the refusal for a command outside the allow-list."""
        _log.warning("refused to send %s: not a read-only query", ascii(command))
        return CommandNotAllowed(
            f"{command} is not one of the read-only queries this client may send; "
            "nothing was sent.",
            command=command,
        )

    def send(self, command: str) -> Reply:
        """Send one read-only query and return its parsed reply.

        Raises ``CommandNotAllowed`` (nothing sent), ``NotInTcpMode``, ``CommandRejected``,
        ``EchoMismatch``, ``MalformedReply``, ``ConnectionClosed`` or ``ReplyTimeout``.
        """
        try:
            name = command_name(command)
        except ValueError:
            raise self._refuse(command) from None
        if name not in self._allowed or not _is_single_request(command):
            raise self._refuse(command)

        was_connected = self._channel.is_connected
        first_request = self._channel.requests_sent == 0
        try:
            frame = self._channel.request(command, timeout_s=self._timeout_for(name))
        except ConnectionClosed as exc:
            text = exc.partial.decode("latin-1")
            if mentions_not_tcp_mode(text):
                raise NotInTcpMode(
                    f"{self._address()} answered {command} that it is not in TCP mode.",
                    form="error_reply",
                    text=text,
                ) from exc
            if was_connected and first_request and not exc.partial:
                raise NotInTcpMode(
                    f"{self._address()} closed the connection without answering {command}; "
                    "it is not in TCP/IP mode or another program has control.",
                    form="closed",
                ) from exc
            raise
        except ReplyTimeout as exc:
            text = exc.partial.decode("latin-1")
            if mentions_not_tcp_mode(text):
                raise NotInTcpMode(
                    f"{self._address()} answered {command} that it is not in TCP mode.",
                    form="error_reply",
                    text=text,
                ) from exc
            raise

        if mentions_not_tcp_mode(frame):
            raise NotInTcpMode(
                f"{self._address()} answered {command} that it is not in TCP mode.",
                form="error_reply",
                text=frame,
            )

        try:
            reply = parse_reply(frame)
        except MalformedReply:
            self._channel.close()
            raise

        echo_class = classify_echo(command, reply.echo)
        if echo_class is EchoClass.MISMATCH:
            self._channel.close()
            raise EchoMismatch(
                f"The reply from {self._address()} echoes {reply.echo!a}, "
                f"not the request {command}.",
                sent=command,
                echo=reply.echo,
            )
        if echo_class is EchoClass.MISSING and reply.error_id == 0:
            self._channel.close()
            raise MalformedReply(
                f"The reply from {self._address()} to {command} has no echo.", text=frame
            )
        if reply.error_id != 0:
            raise CommandRejected(
                f"{self._address()} rejected {command} with ErrorID {reply.error_id}.",
                error_id=reply.error_id,
                body=reply.body,
                command=command,
            )
        return reply

    def _address(self) -> str:
        """``host:port`` of the channel, for messages."""
        return f"{self._channel.host}:{self._channel.port}"

    def _body_error(self, command: str, exc: MalformedReply) -> MalformedReply:
        """Close the channel and build the error for a body of the wrong shape."""
        self._channel.close()
        return MalformedReply(
            f"The reply from {self._address()} to {command} has unexpected values: {exc}",
            text=exc.text,
        )

    def _numbers6(self, command: str) -> Six:
        """Send ``command`` and parse a body of six numbers."""
        reply = self.send(command)
        try:
            return _six(parse_numbers(reply.body, 6))
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc

    def robot_mode(self) -> int:
        """``RobotMode()``: the robot mode (protocol.md section 7)."""
        command = robot_mode_command()
        reply = self.send(command)
        try:
            return parse_integer(reply.body)
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc

    def get_angle(self) -> Six:
        """``GetAngle()``: joint angles J1..J6 in deg."""
        return self._numbers6(get_angle_command())

    def get_pose(self) -> Six:
        """``GetPose()``: x, y, z in mm and rx, ry, rz in deg."""
        return self._numbers6(get_pose_command())

    def get_error_ids(self) -> ErrorIds:
        """``GetErrorID()``: controller alarm ids and the servo alarm ids of J1..J6."""
        command = get_error_id_command()
        reply = self.send(command)
        try:
            return parse_error_ids(reply.body)
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc

    def positive_solution(self, joints_deg: Sequence[float], *, user: int, tool: int) -> Six:
        """``PositiveSolution``: the pose (mm, deg) of tool frame ``tool`` in user frame ``user``
        for joint angles ``joints_deg`` (deg). Nothing moves.
        """
        return self._numbers6(positive_solution_command(joints_deg, user, tool))

    def inverse_solution(
        self,
        pose: Sequence[float],
        *,
        user: int,
        tool: int,
        joint_near_deg: Sequence[float],
    ) -> Six:
        """``InverseSolution``: joint angles (deg) for ``pose`` (mm, deg) nearest to
        ``joint_near_deg``. Nothing moves.
        """
        return self._numbers6(inverse_solution_command(pose, user, tool, joint_near_deg))

    def get_terminal485(self) -> Terminal485:
        """``GetTerminal485()``: flange RS485 baud rate, parity and stop bits."""
        command = get_terminal485_command()
        reply = self.send(command)
        try:
            return parse_terminal485(reply.body)
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc


class ControlDashboard(ReadOnlyDashboard):
    """The read-only queries plus the extra commands the caller names (protocol.md section 4.2).

    The allow-list is ``READ_ONLY_COMMANDS | extra_commands``. Each command waits for its reply
    for the time given in ``REPLY_TIMEOUT_S``.
    """

    def __init__(self, channel: TextChannel, *, extra_commands: frozenset[str]) -> None:
        """Wrap ``channel``. ``extra_commands`` must be a subset of the three command sets."""
        allowed_extra = POWER_COMMANDS | DRAG_COMMANDS | MODBUS_COMMANDS
        unknown = frozenset(extra_commands) - allowed_extra
        if unknown:
            raise ValueError(f"not a command this client may be given: {sorted(unknown)}")
        super().__init__(channel)
        self._allowed = READ_ONLY_COMMANDS | frozenset(extra_commands)

    def _timeout_for(self, name: str) -> float:
        """The reply timeout of ``name`` from ``REPLY_TIMEOUT_S``."""
        return REPLY_TIMEOUT_S.get(name, _DEFAULT_REPLY_TIMEOUT_S)

    def power_on(self) -> None:
        """``PowerOn()``: power the arm (it does not enable it)."""
        self.send(power_on_command())

    def enable_robot(self, *, load_kg: float, center_mm: Sequence[float]) -> None:
        """``EnableRobot(load,x,y,z)``: payload ``load_kg`` (kg), centre ``center_mm`` (mm)."""
        if len(center_mm) != 3:
            raise ValueError("center_mm needs three values (x, y, z in mm)")
        self.send(enable_robot_command(load_kg, center_mm[0], center_mm[1], center_mm[2]))

    def disable_robot(self) -> Literal["replied", "no_reply"]:
        """``DisableRobot()``. ``"no_reply"`` if, after the request was written, the connection
        closed or the reply timed out. A request that was never written is not a missing reply:
        its ``ConnectionClosed`` (``sent`` False) is raised (BOARD.md, ruling 17).
        """
        try:
            self.send(disable_robot_command())
        except ConnectionClosed as exc:
            if not exc.sent:
                raise
            return "no_reply"
        except ReplyTimeout:
            return "no_reply"
        return "replied"

    def clear_error(self) -> None:
        """``ClearError()``."""
        self.send(clear_error_command())

    def reset_robot(self) -> None:
        """``ResetRobot()``."""
        self.send(reset_robot_command())

    def continue_queue(self) -> None:
        """``Continue()``: resume the paused command queue."""
        self.send(continue_command())

    def start_drag(self) -> None:
        """``StartDrag()``: enter drag mode."""
        self.send(start_drag_command())

    def stop_drag(self) -> None:
        """``StopDrag()``: leave drag mode."""
        self.send(stop_drag_command())

    def modbus_create(self, slave_id: int) -> int:
        """``ModbusCreate(127.0.0.1,60000,<slave_id>,1)``: the master index, 0 to 4."""
        command = modbus_create_command(slave_id)
        reply = self.send(command)
        try:
            index = parse_integer(reply.body)
            if not 0 <= index <= _MAX_MASTER_INDEX:
                raise MalformedReply(
                    f"master index {index} is not from 0 to {_MAX_MASTER_INDEX}", text=reply.body
                )
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc
        return index

    def modbus_close(self, index: int) -> None:
        """``ModbusClose(<index>)``: release the master."""
        self.send(modbus_close_command(index))

    def get_hold_regs(self, index: int, address: int, count: int) -> tuple[int, ...]:
        """``GetHoldRegs(<index>,<address>,<count>,U16)``: ``count`` register values."""
        command = get_hold_regs_command(index, address, count)
        reply = self.send(command)
        try:
            return parse_integers(reply.body, count)
        except MalformedReply as exc:
            raise self._body_error(command, exc) from exc

    def set_hold_regs(self, index: int, address: int, values: Sequence[int]) -> None:
        """``SetHoldRegs(<index>,<address>,<n>,{...},U16)``: write 1 to 4 registers."""
        self.send(set_hold_regs_command(index, address, values))
