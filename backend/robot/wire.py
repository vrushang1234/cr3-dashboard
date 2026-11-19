"""Text formats of the dashboard and motion ports (protocol.md sections 3 and 4.1).

Pure functions and records: building requests, parsing replies and their values. No sockets.
Every ``parse_*`` function raises :class:`MalformedReply` for input it cannot accept, and nothing
else.
"""

import math
import re
import string
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Final

from backend.robot.errors import MalformedReply

__all__ = [
    "MAX_FRAME_BYTES",
    "TERMINATOR",
    "EchoClass",
    "ErrorIds",
    "Reply",
    "Terminal485",
    "build_command",
    "classify_echo",
    "clear_error_command",
    "command_name",
    "continue_command",
    "disable_robot_command",
    "enable_robot_command",
    "format_int",
    "format_number",
    "get_angle_command",
    "get_error_id_command",
    "get_hold_regs_command",
    "get_pose_command",
    "get_terminal485_command",
    "inverse_solution_command",
    "mentions_not_tcp_mode",
    "modbus_close_command",
    "modbus_create_command",
    "parse_error_ids",
    "parse_integer",
    "parse_integers",
    "parse_numbers",
    "parse_reply",
    "parse_terminal485",
    "positive_solution_command",
    "power_on_command",
    "reset_robot_command",
    "robot_mode_command",
    "servoj_command",
    "set_hold_regs_command",
    "split_values",
    "start_drag_command",
    "stop_drag_command",
]

TERMINATOR: Final[bytes] = b";"
MAX_FRAME_BYTES: Final[int] = 65536

ASCII_WHITESPACE: Final[str] = string.whitespace  # " \t\n\r\x0b\x0c"
_INTEGER_PREFIX: Final[re.Pattern[str]] = re.compile(r"-?[0-9]+")
_INTEGER: Final[re.Pattern[str]] = re.compile(r"-?[0-9]+")
_LETTER: Final[re.Pattern[str]] = re.compile(r"[A-Za-z]")
_OPENERS: Final[dict[str, str]] = {"{": "}", "[": "]"}
_CLOSERS: Final[frozenset[str]] = frozenset("}]")
_NOT_TCP_MODE: Final[str] = "not tcp mode"
_MAX_SHOWN_CHARS: Final[int] = 80
_FRAME_INDEX_MAX: Final[int] = 9


@dataclass(frozen=True, slots=True)
class Reply:
    """A parsed dashboard reply ``ErrorID,{body},Echo``."""

    error_id: int
    body: str  # text between the braces, stripped
    echo: str  # "" when the reply has no echo
    frame: str  # the frame as given to parse_reply


class EchoClass(Enum):
    """How a reply's echo relates to the request (protocol.md section 3.3)."""

    EXACT = "exact"
    NAME_ONLY = "name_only"
    MISSING = "missing"
    MISMATCH = "mismatch"


@dataclass(frozen=True, slots=True)
class ErrorIds:
    """The ``GetErrorID()`` reply: controller alarm ids and the servo alarm ids of J1 to J6."""

    controller: tuple[int, ...]
    servo: tuple[
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
        tuple[int, ...],
    ]  # J1..J6

    @property
    def is_empty(self) -> bool:
        """True when neither the controller nor any servo reports an alarm."""
        return not self.controller and not any(self.servo)


@dataclass(frozen=True, slots=True)
class Terminal485:
    """The flange RS485 settings: baud rate (bit/s), parity letter and stop bits."""

    baud_rate: int
    parity: str
    stop_bits: int


# ---------------------------------------------------------------------------------------------
# Formatting and building requests
# ---------------------------------------------------------------------------------------------


def format_number(value: float) -> str:
    """Format an angle (deg), length (mm) or mass (kg) with exactly six decimals.

    Never uses an exponent; ``-0.000000`` becomes ``0.000000``. Raises ``ValueError`` for
    ``nan`` and infinities.
    """
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"cannot send the non-finite number {number!r}")
    text = format(number, ".6f")
    if text == "-0.000000":
        return "0.000000"
    return text


def format_int(value: int) -> str:
    """Format an integer (index, count, address, flag) in decimal, signed only if negative.

    Raises ``TypeError`` for a ``bool`` or any non-integer.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"expected an integer, got {type(value).__name__}")
    return str(int(value))


def build_command(name: str, *args: str) -> str:
    """Build ``Name(arg1,arg2,...)`` from already formatted arguments."""
    return f"{name}({','.join(args)})"


def command_name(text: str) -> str:
    """Return the lower-cased text before the first ``(``.

    Raises ``ValueError`` if the text has no ``(`` or nothing before it.
    """
    index = text.find("(")
    if index < 0:
        raise ValueError("a command needs an opening bracket")
    name = text[:index]
    if not name.strip(ASCII_WHITESPACE):
        raise ValueError("a command needs a name before its opening bracket")
    return name.lower()


def robot_mode_command() -> str:
    """Return ``RobotMode()``."""
    return build_command("RobotMode")


def get_angle_command() -> str:
    """Return ``GetAngle()``."""
    return build_command("GetAngle")


def get_pose_command() -> str:
    """Return ``GetPose()``."""
    return build_command("GetPose")


def get_error_id_command() -> str:
    """Return ``GetErrorID()``."""
    return build_command("GetErrorID")


def get_terminal485_command() -> str:
    """Return ``GetTerminal485()``."""
    return build_command("GetTerminal485")


def power_on_command() -> str:
    """Return ``PowerOn()``."""
    return build_command("PowerOn")


def enable_robot_command(
    load_kg: float, center_x_mm: float, center_y_mm: float, center_z_mm: float
) -> str:
    """Return ``EnableRobot(load,x,y,z)``: payload mass (kg) and centre of mass (mm)."""
    return build_command(
        "EnableRobot",
        format_number(load_kg),
        format_number(center_x_mm),
        format_number(center_y_mm),
        format_number(center_z_mm),
    )


def disable_robot_command() -> str:
    """Return ``DisableRobot()``."""
    return build_command("DisableRobot")


def clear_error_command() -> str:
    """Return ``ClearError()``."""
    return build_command("ClearError")


def reset_robot_command() -> str:
    """Return ``ResetRobot()``."""
    return build_command("ResetRobot")


def continue_command() -> str:
    """Return ``Continue()``."""
    return build_command("Continue")


def start_drag_command() -> str:
    """Return ``StartDrag()``."""
    return build_command("StartDrag")


def stop_drag_command() -> str:
    """Return ``StopDrag()``."""
    return build_command("StopDrag")


def _int_in_range(value: object, low: int, high: int, what: str) -> str:
    """Format an integer from ``low`` to ``high``; ``ValueError`` for anything else."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} must be an integer from {low} to {high}")
    if not low <= value <= high:
        raise ValueError(f"{what} must be from {low} to {high}, got {value}")
    return format_int(value)


def modbus_create_command(slave_id: int) -> str:
    """Return ``ModbusCreate(127.0.0.1,60000,<slave_id>,1)``; slave 1 to 247, always RTU."""
    return build_command(
        "ModbusCreate", "127.0.0.1", "60000", _int_in_range(slave_id, 1, 247, "slave_id"), "1"
    )


def modbus_close_command(index: int) -> str:
    """Return ``ModbusClose(<index>)``; master index 0 to 4."""
    return build_command("ModbusClose", _int_in_range(index, 0, 4, "index"))


def get_hold_regs_command(index: int, address: int, count: int) -> str:
    """Return ``GetHoldRegs(<index>,<address>,<count>,U16)``; count 1 to 4."""
    return build_command(
        "GetHoldRegs",
        _int_in_range(index, 0, 4, "index"),
        _int_in_range(address, 0, 65535, "address"),
        _int_in_range(count, 1, 4, "count"),
        "U16",
    )


def set_hold_regs_command(index: int, address: int, values: Sequence[int]) -> str:
    """Return ``SetHoldRegs(<index>,<address>,<n>,{v1,...},U16)``; 1 to 4 values of 0 to 65535."""
    if isinstance(values, (str, bytes)):
        raise ValueError("values must be a sequence of integers")
    items = list(values)
    if not 1 <= len(items) <= 4:
        raise ValueError(f"values needs 1 to 4 integers, got {len(items)}")
    texts = [_int_in_range(item, 0, 65535, "value") for item in items]
    return build_command(
        "SetHoldRegs",
        _int_in_range(index, 0, 4, "index"),
        _int_in_range(address, 0, 65535, "address"),
        format_int(len(texts)),
        "{" + ",".join(texts) + "}",
        "U16",
    )


def _six_numbers(values: Sequence[float], what: str) -> tuple[str, ...]:
    """Format exactly six finite numbers, or raise ``ValueError``."""
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{what} must be six numbers")
    items = list(values)
    if len(items) != 6:
        raise ValueError(f"{what} must be six numbers, got {len(items)}")
    formatted: list[str] = []
    for item in items:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            raise ValueError(f"{what} must be six numbers")
        if not math.isfinite(float(item)):
            raise ValueError(f"{what} must be finite")
        formatted.append(format_number(float(item)))
    return tuple(formatted)


def _frame_index(value: int, what: str) -> str:
    """Format a user or tool frame index 0..9, or raise ``ValueError``."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{what} frame index must be an integer from 0 to 9")
    if not 0 <= value <= _FRAME_INDEX_MAX:
        raise ValueError(f"{what} frame index must be from 0 to 9, got {value}")
    return format_int(value)


def positive_solution_command(joints_deg: Sequence[float], user: int, tool: int) -> str:
    """Build ``PositiveSolution(j1,...,j6,user,tool)``; joints in deg, frame indices 0..9."""
    joints = _six_numbers(joints_deg, "joints_deg")
    return build_command(
        "PositiveSolution", *joints, _frame_index(user, "user"), _frame_index(tool, "tool")
    )


def servoj_command(
    joints_deg: Sequence[float],
    *,
    t_s: float = 0.1,
    lookahead: float = 50.0,
    gain: float = 500.0,
) -> str:
    """Build ``ServoJ(j1,...,j6,t=...,lookahead_time=...,gain=...)`` (protocol.md section 5).

    ``joints_deg`` are six finite target angles in deg (six decimals); ``t_s`` is the running
    time of the point in s (0.02 to 3600.0, three decimals); ``lookahead`` is 20.0 to 100.0 and
    ``gain`` is 200.0 to 1000.0 (one decimal each). Raises ``ValueError`` outside those ranges.
    """
    joints = _six_numbers(joints_deg, "joints_deg")
    for name, value, low, high in (
        ("t_s", t_s, 0.02, 3600.0),
        ("lookahead", lookahead, 20.0, 100.0),
        ("gain", gain, 200.0, 1000.0),
    ):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number")
        if not (low <= float(value) <= high):  # also false for nan
            raise ValueError(f"{name} must be from {low:g} to {high:g}, got {value!r}")
    return build_command(
        "ServoJ",
        *joints,
        f"t={format(float(t_s), '.3f')}",
        f"lookahead_time={format(float(lookahead), '.1f')}",
        f"gain={format(float(gain), '.1f')}",
    )


def inverse_solution_command(
    pose: Sequence[float], user: int, tool: int, joint_near_deg: Sequence[float]
) -> str:
    """Build the ten-parameter ``InverseSolution`` with ``isJointNear`` = 1.

    ``pose`` is ``(x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg)``; ``joint_near_deg`` the six seed
    joint angles in deg; frame indices 0..9.
    """
    values = _six_numbers(pose, "pose")
    near = _six_numbers(joint_near_deg, "joint_near_deg")
    return build_command(
        "InverseSolution",
        *values,
        _frame_index(user, "user"),
        _frame_index(tool, "tool"),
        "1",
        "{" + ",".join(near) + "}",
    )


# ---------------------------------------------------------------------------------------------
# Parsing replies
# ---------------------------------------------------------------------------------------------


def _shown(text: str) -> str:
    """A short, ASCII-safe rendering of received text for an error message."""
    if len(text) > _MAX_SHOWN_CHARS:
        text = text[:_MAX_SHOWN_CHARS] + "..."
    return ascii(text)


def _malformed(reason: str, text: str) -> MalformedReply:
    """Build a MalformedReply whose message names the reason and the received text."""
    return MalformedReply(f"The reply {_shown(text)} is malformed: {reason}.", text=text)


def _skip_ws(text: str, pos: int) -> int:
    """Return the first position at or after ``pos`` that is not ASCII whitespace."""
    length = len(text)
    while pos < length and text[pos] in ASCII_WHITESPACE:
        pos += 1
    return pos


def _to_int(digits: str, text: str) -> int:
    """Convert a validated ``-?[0-9]+`` string; very long ones are malformed, not ValueError."""
    try:
        return int(digits)
    except ValueError as exc:
        raise _malformed("an integer is too long", text) from exc


def parse_reply(frame: str) -> Reply:
    """Parse one reply frame (the text before ``;``) as protocol.md section 3.2 specifies.

    Raises ``MalformedReply`` for any deviation.
    """
    if not isinstance(frame, str):
        raise MalformedReply("A reply frame must be text.", text=repr(frame))
    if len(frame) > MAX_FRAME_BYTES:
        raise _malformed(f"it is longer than {MAX_FRAME_BYTES} bytes", frame)
    text = frame.strip(ASCII_WHITESPACE)
    if not text:
        raise _malformed("it is empty", frame)
    match = _INTEGER_PREFIX.match(text)
    if match is None:
        raise _malformed("it does not start with an ErrorID", frame)
    error_id = _to_int(match.group(), frame)
    pos = _skip_ws(text, match.end())
    if pos >= len(text) or text[pos] != ",":
        raise _malformed("the ErrorID is not followed by a comma", frame)
    pos = _skip_ws(text, pos + 1)
    if pos >= len(text) or text[pos] != "{":
        raise _malformed("the values are not in braces", frame)
    depth = 0
    close = -1
    for index in range(pos, len(text)):
        char = text[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                close = index
                break
    if close < 0:
        raise _malformed("the braces are not closed", frame)
    body = text[pos + 1 : close].strip(ASCII_WHITESPACE)
    pos = _skip_ws(text, close + 1)
    if pos >= len(text):
        echo = ""
    else:
        if text[pos] != ",":
            raise _malformed("the values are not followed by a comma", frame)
        echo = text[pos + 1 :].strip(ASCII_WHITESPACE)
    return Reply(error_id=error_id, body=body, echo=echo, frame=frame)


def _without_whitespace(text: str) -> str:
    """Remove every ASCII whitespace character."""
    return "".join(char for char in text if char not in ASCII_WHITESPACE)


def classify_echo(sent: str, echo: str) -> EchoClass:
    """Classify a reply's echo against the request that was sent (protocol.md section 3.3)."""
    if echo.strip(ASCII_WHITESPACE) == "":
        return EchoClass.MISSING
    if _without_whitespace(sent) == _without_whitespace(echo):
        return EchoClass.EXACT
    sent_open = sent.find("(")
    echo_open = echo.find("(")
    if sent_open >= 0 and echo_open >= 0:
        sent_name = sent[:sent_open].strip(ASCII_WHITESPACE).lower()
        echo_name = echo[:echo_open].strip(ASCII_WHITESPACE).lower()
        if sent_name and sent_name == echo_name:
            return EchoClass.NAME_ONLY
    return EchoClass.MISMATCH


def split_values(body: str) -> tuple[str, ...]:
    """Split a reply body on commas at depth zero of both ``{}`` and ``[]``.

    Each part has its whitespace stripped. An empty body gives ``()``. Unbalanced brackets raise
    ``MalformedReply``.
    """
    if not isinstance(body, str):
        raise MalformedReply("A reply body must be text.", text=repr(body))
    if body.strip(ASCII_WHITESPACE) == "":
        return ()
    parts: list[str] = []
    stack: list[str] = []
    start = 0
    for index, char in enumerate(body):
        if char in _OPENERS:
            stack.append(_OPENERS[char])
        elif char in _CLOSERS:
            if not stack or stack.pop() != char:
                raise _malformed("its brackets do not match", body)
        elif char == "," and not stack:
            parts.append(body[start:index].strip(ASCII_WHITESPACE))
            start = index + 1
    if stack:
        raise _malformed("its brackets are not closed", body)
    parts.append(body[start:].strip(ASCII_WHITESPACE))
    return tuple(parts)


def _parse_float(part: str, body: str) -> float:
    """Parse one finite number with ``float()``."""
    try:
        value = float(part)
    except ValueError as exc:
        raise _malformed(f"{_shown(part)} is not a number", body) from exc
    if not math.isfinite(value):
        raise _malformed(f"{_shown(part)} is not a finite number", body)
    return value


def parse_numbers(body: str, count: int) -> tuple[float, ...]:
    """Parse a body of exactly ``count`` finite numbers."""
    parts = split_values(body)
    if len(parts) != count:
        raise _malformed(f"expected {count} values, found {len(parts)}", body)
    return tuple(_parse_float(part, body) for part in parts)


def parse_integer(body: str) -> int:
    """Parse a body of exactly one integer matching ``-?[0-9]+``."""
    parts = split_values(body)
    if len(parts) != 1:
        raise _malformed(f"expected one integer, found {len(parts)} values", body)
    if _INTEGER.fullmatch(parts[0]) is None:
        raise _malformed(f"{_shown(parts[0])} is not an integer", body)
    return _to_int(parts[0], body)


def parse_integers(body: str, count: int) -> tuple[int, ...]:
    """Parse a body of exactly ``count`` integers, each matching ``-?[0-9]+``."""
    parts = split_values(body)
    if len(parts) != count:
        raise _malformed(f"expected {count} integers, found {len(parts)} values", body)
    for part in parts:
        if _INTEGER.fullmatch(part) is None:
            raise _malformed(f"{_shown(part)} is not an integer", body)
    return tuple(_to_int(part, body) for part in parts)


def _tokenise_lists(body: str) -> list[str]:
    """Split a nested integer list into ``[``, ``]``, ``,`` and integer tokens."""
    tokens: list[str] = []
    pos = 0
    length = len(body)
    while True:
        pos = _skip_ws(body, pos)
        if pos >= length:
            return tokens
        char = body[pos]
        if char in "[],":
            tokens.append(char)
            pos += 1
            continue
        match = _INTEGER_PREFIX.match(body, pos)
        if match is None:
            raise _malformed(f"unexpected character {_shown(char)} in the alarm lists", body)
        tokens.append(match.group())
        pos = match.end()


def _parse_int_list(tokens: list[str], pos: int, body: str) -> tuple[tuple[int, ...], int]:
    """Parse ``[i, j, ...]`` starting at token ``pos``; return the ints and the next position."""
    if pos >= len(tokens) or tokens[pos] != "[":
        raise _malformed("an alarm list does not start with '['", body)
    pos += 1
    values: list[int] = []
    if pos < len(tokens) and tokens[pos] == "]":
        return (), pos + 1
    while True:
        if pos >= len(tokens) or tokens[pos] in "[],":
            raise _malformed("an alarm list holds something other than integers", body)
        values.append(_to_int(tokens[pos], body))
        pos += 1
        if pos >= len(tokens):
            raise _malformed("an alarm list is not closed", body)
        if tokens[pos] == "]":
            return tuple(values), pos + 1
        if tokens[pos] != ",":
            raise _malformed("alarm ids are not separated by commas", body)
        pos += 1


def parse_error_ids(body: str) -> ErrorIds:
    """Parse the ``GetErrorID()`` body: one list holding exactly seven lists of integers.

    Whitespace anywhere between elements is ignored (protocol.md section 9.1).
    """
    if not isinstance(body, str):
        raise MalformedReply("A reply body must be text.", text=repr(body))
    tokens = _tokenise_lists(body)
    if not tokens or tokens[0] != "[":
        raise _malformed("the alarm lists are not in an outer list", body)
    pos = 1
    lists: list[tuple[int, ...]] = []
    while True:
        inner, pos = _parse_int_list(tokens, pos, body)
        lists.append(inner)
        if pos >= len(tokens):
            raise _malformed("the outer alarm list is not closed", body)
        if tokens[pos] == "]":
            pos += 1
            break
        if tokens[pos] != ",":
            raise _malformed("the alarm lists are not separated by commas", body)
        pos += 1
    if pos != len(tokens):
        raise _malformed("there is text after the outer alarm list", body)
    if len(lists) != 7:
        raise _malformed(f"expected 7 alarm lists, found {len(lists)}", body)
    servo = (lists[1], lists[2], lists[3], lists[4], lists[5], lists[6])
    return ErrorIds(controller=lists[0], servo=servo)


def parse_terminal485(body: str) -> Terminal485:
    """Parse the ``GetTerminal485()`` body: baud rate, parity letter, stop bits."""
    parts = split_values(body)
    if len(parts) != 3:
        raise _malformed(f"expected 3 values, found {len(parts)}", body)
    baud, parity, stop = parts
    if _INTEGER.fullmatch(baud) is None:
        raise _malformed(f"the baud rate {_shown(baud)} is not an integer", body)
    if _LETTER.fullmatch(parity) is None:
        raise _malformed(f"the parity {_shown(parity)} is not a letter", body)
    if _INTEGER.fullmatch(stop) is None:
        raise _malformed(f"the stop bits {_shown(stop)} is not an integer", body)
    return Terminal485(baud_rate=_to_int(baud, body), parity=parity, stop_bits=_to_int(stop, body))


def mentions_not_tcp_mode(text: str) -> bool:
    """True if ``text`` contains "not tcp mode", ignoring case."""
    return _NOT_TCP_MODE in text.lower()
