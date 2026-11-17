# Milestone 1 — Phase 0: protocol layer, fake robot, preflight

Tag when the gate is green: `phase-0`.

Specifications: `docs/architecture/README.md` (conventions), `protocol.md` (the wire),
`fake-robot.md` (the simulator), `preflight.md` (the tool), and `docs/tasks/kinematics-interface.md`.
This file adds the exact Python interfaces, the file ownership, the acceptance criteria and the
test list. Where this file and an architecture document seem to disagree, stop and report it.

## 1. Work packages and ownership

| Task | Owner | Files (nobody else edits these) | Depends on |
|---|---|---|---|
| T1.1 Robot protocol layer, read-only | implementer | `backend/robot/errors.py`, `wire.py`, `feedback.py`, `transport.py`, `dashboard.py`, `alarms.py`, `modes.py`, `backend/robot/__init__.py` | — |
| T1.2a Fake-robot kinematics | tester | `backend/sim/kinematics.py` (in progress; criteria in `BOARD.md`) | — |
| T1.2b Fake robot, read-only part | tester | everything else under `backend/sim/` | T1.2a |
| T1.3 Preflight tool | implementer | `backend/tools/preflight.py`, `preflight_checks.py`, `preflight_report.py`, `rotation.py`, `backend/tools/__init__.py` | T1.1 |
| T1.4 Tests for M1 | tester | everything under `tests/` | specifications only, to write; T1.1–T1.3 to run |

Rules for both agents:

- The implementer does not read `backend/sim/` or `tests/` before submitting T1.1 and T1.3. The
  tester does not read `backend/robot/` or `backend/tools/` before submitting T1.2b and the first
  version of T1.4. Each builds from the specifications. Once the orchestrator has merged a part,
  the other side may **run** it as a black box.
- The implementer commits no files under `tests/`. Checks made while developing are thrown away or
  described in the hand-over report.
- `pyproject.toml`, the lock files and `.github/` belong to task T0.2 (implementer). A new
  dependency is requested from the orchestrator, not added on the side. M1 needs none: T1.1 and
  T1.3 are standard library only; `backend/sim/` uses numpy, which is already in the environment.
- Test layout: `tests/unit/`, `tests/integration/`, `tests/property/`, `tests/faults/`. pytest runs
  with strict markers, warnings as errors, and a 60 s default timeout per test.

## 2. T1.1 Robot protocol layer (implementer)

Standard library only. Not thread-safe; one thread owns each object. Every public name below is
exported from its module's `__all__`. Docstrings state units.

### 2.1 `backend/robot/errors.py`

```python
from typing import Literal

class RobotError(Exception):
    """Base class of every error raised by backend.robot."""

class TransportError(RobotError):
    host: str
    port: int
    def __init__(self, message: str, *, host: str, port: int) -> None: ...

class ConnectFailed(TransportError):
    reason: Literal["refused", "timeout", "unreachable"]
    def __init__(self, message: str, *, host: str, port: int,
                 reason: Literal["refused", "timeout", "unreachable"]) -> None: ...

class ConnectionClosed(TransportError):
    partial: bytes        # bytes received since the last complete frame; b"" if none
    def __init__(self, message: str, *, host: str, port: int, partial: bytes = b"") -> None: ...

class ReplyTimeout(TransportError):
    partial: bytes
    timeout_s: float
    def __init__(self, message: str, *, host: str, port: int,
                 timeout_s: float, partial: bytes = b"") -> None: ...

class StreamStalled(TransportError):
    timeout_s: float
    def __init__(self, message: str, *, host: str, port: int, timeout_s: float) -> None: ...

class ProtocolError(RobotError): ...

class MalformedReply(ProtocolError):
    text: str             # what was received
    def __init__(self, message: str, *, text: str) -> None: ...

class EchoMismatch(ProtocolError):
    sent: str
    echo: str
    def __init__(self, message: str, *, sent: str, echo: str) -> None: ...

class FeedbackFormatError(ProtocolError): ...

class CommandRejected(RobotError):
    error_id: int
    body: str
    command: str
    def __init__(self, message: str, *, error_id: int, body: str, command: str) -> None: ...

class NotInTcpMode(RobotError):
    form: Literal["closed", "error_reply"]     # protocol.md 3.7, form A or B
    text: str                                  # received text; "" for form A
    def __init__(self, message: str, *, form: Literal["closed", "error_reply"], text: str = "") -> None: ...

class CommandNotAllowed(RobotError):
    command: str
    def __init__(self, message: str, *, command: str) -> None: ...

class AlarmTableError(RobotError): ...
```

`ConnectFailed.reason`: `ConnectionRefusedError` gives `"refused"`; `TimeoutError` gives
`"timeout"`; every other `OSError` gives `"unreachable"`.

### 2.2 `backend/robot/wire.py`

Pure functions and records for `protocol.md` section 3 and 4.1. No sockets.

```python
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Final

TERMINATOR: Final[bytes] = b";"
MAX_FRAME_BYTES: Final[int] = 65536

@dataclass(frozen=True, slots=True)
class Reply:
    error_id: int
    body: str        # text between the braces, stripped
    echo: str        # "" when the reply has no echo
    frame: str       # the frame as given to parse_reply

class EchoClass(Enum):
    EXACT = "exact"
    NAME_ONLY = "name_only"
    MISSING = "missing"
    MISMATCH = "mismatch"

@dataclass(frozen=True, slots=True)
class ErrorIds:
    controller: tuple[int, ...]
    servo: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...],
                 tuple[int, ...], tuple[int, ...], tuple[int, ...]]   # J1..J6
    @property
    def is_empty(self) -> bool: ...

@dataclass(frozen=True, slots=True)
class Terminal485:
    baud_rate: int
    parity: str
    stop_bits: int

def format_number(value: float) -> str: ...          # protocol.md 3.4, six decimals
def format_int(value: int) -> str: ...
def build_command(name: str, *args: str) -> str: ...  # f"{name}({','.join(args)})"
def command_name(text: str) -> str: ...               # lower-cased text before the first '('

def parse_reply(frame: str) -> Reply: ...             # protocol.md 3.2; raises MalformedReply
def classify_echo(sent: str, echo: str) -> EchoClass: ...
def split_values(body: str) -> tuple[str, ...]: ...   # depth-zero commas, each part stripped; "" -> ()
def parse_numbers(body: str, count: int) -> tuple[float, ...]: ...
def parse_integer(body: str) -> int: ...              # exactly one value matching -?[0-9]+
def parse_error_ids(body: str) -> ErrorIds: ...       # protocol.md 9.1
def parse_terminal485(body: str) -> Terminal485: ...
def mentions_not_tcp_mode(text: str) -> bool: ...     # contains "not tcp mode", ignoring case

def robot_mode_command() -> str: ...                  # "RobotMode()"
def get_angle_command() -> str: ...                   # "GetAngle()"
def get_pose_command() -> str: ...                    # "GetPose()"
def get_error_id_command() -> str: ...                # "GetErrorID()"
def get_terminal485_command() -> str: ...             # "GetTerminal485()"
def positive_solution_command(joints_deg: Sequence[float], user: int, tool: int) -> str: ...
def inverse_solution_command(pose: Sequence[float], user: int, tool: int,
                             joint_near_deg: Sequence[float]) -> str: ...
```

- `format_number` raises `ValueError` for `nan` and infinities. `format_int` raises `TypeError` for a
  `bool` or a non-integer.
- `command_name` raises `ValueError` if the text has no `(` or nothing before it.
- The two kinematics builders raise `ValueError` unless they get exactly six finite numbers and
  frame indices from 0 to 9.
- Every `parse_*` function raises `MalformedReply` (never `ValueError`, `IndexError` or anything
  else) for input it cannot accept, with the offending text in `text`.

### 2.3 `backend/robot/feedback.py`

```python
from dataclasses import dataclass
from typing import Final, Literal

PACKET_SIZE: Final[int] = 1440
TEST_VALUE: Final[int] = 0x0123456789ABCDEF
TEST_VALUE_OFFSET: Final[int] = 48
TEST_VALUE_BYTES: Final[bytes] = bytes.fromhex("efcdab8967452301")
NOMINAL_PERIOD_MS: Final[int] = 8
STRUCT_FORMAT: Final[str] = "<H6xQQQQ8xQ8xd..."    # the full string of protocol.md 6.2

@dataclass(frozen=True, slots=True)
class FieldSpec:
    name: str                 # FeedbackPacket attribute, or "reserved_NNNN" for padding
    offset: int
    size: int                 # bytes
    kind: Literal["uint16", "uint64", "float64", "int8", "uint8", "pad"]
    count: int                # number of values; for padding, the number of bytes
    guide_name: str
    sdk_name: str | None      # field name in the vendor SDK's MyType

LAYOUT: Final[tuple[FieldSpec, ...]]    # the 76 rows of protocol.md 6.2, in offset order

@dataclass(frozen=True, slots=True)
class FeedbackPacket:
    # the 65 decoded fields of protocol.md 6.2, in table order, under exactly those names
    message_size: int
    digital_inputs: int
    ...
    actual_quaternion: tuple[float, float, float, float]

def is_valid(data: bytes | bytearray | memoryview) -> bool: ...
def decode(data: bytes | bytearray | memoryview) -> FeedbackPacket: ...

class Resynchroniser:
    def __init__(self) -> None: ...
    def feed(self, chunk: bytes | bytearray | memoryview) -> list[bytes]: ...
    @property
    def packets_emitted(self) -> int: ...
    @property
    def bytes_received(self) -> int: ...
    @property
    def bytes_discarded_before_first_packet(self) -> int: ...
    @property
    def bytes_discarded_later(self) -> int: ...
    @property
    def resync_events(self) -> int: ...
    @property
    def buffered(self) -> int: ...

def digital_bit(mask: int, terminal: int) -> bool: ...     # terminal 1..64, protocol.md 6.3
def brake_bit(brake_status: int, joint: int) -> bool: ...  # joint 1..6, protocol.md 6.4
```

- `LAYOUT` rows are contiguous from offset 0 to 1440 with no gap and no overlap.
  `struct.calcsize(STRUCT_FORMAT) == 1440`. `sdk_name` is as in the table's SDK column;
  `message_size` and `reserved_0002` both carry `sdk_name == "len"`.
- `is_valid` is true exactly when the length is 1440 and both conditions of `protocol.md` 6.1 hold.
  It never raises.
- `decode` raises `FeedbackFormatError` when `is_valid` is false. Integer fields decode to `int`,
  float fields to `float`, multi-value fields to tuples. It uses one precompiled `struct.Struct`.
- `Resynchroniser.feed` implements `protocol.md` 6.5 exactly and returns the valid packets completed
  by this chunk, oldest first, each as `bytes` of length 1440.
- `digital_bit` and `brake_bit` raise `ValueError` outside their ranges.

### 2.4 `backend/robot/transport.py`

```python
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from backend.robot.feedback import Resynchroniser

@dataclass(frozen=True, slots=True)
class Exchange:
    seq: int                  # 1, 2, 3 ... per channel object
    command: str
    outcome: Literal["reply", "timeout", "closed", "send_failed"]
    reply: str                # the frame, or whatever had arrived; Latin-1 decoded; no ';'
    stale: str                # bytes discarded before sending; Latin-1 decoded
    t_send_ns: int            # time.perf_counter_ns()
    t_done_ns: int

class TextChannel:
    def __init__(self, host: str, port: int, *, connect_timeout_s: float = 3.0,
                 observer: Callable[[Exchange], None] | None = None) -> None: ...
    @property
    def host(self) -> str: ...
    @property
    def port(self) -> int: ...
    @property
    def is_connected(self) -> bool: ...
    @property
    def requests_sent(self) -> int: ...      # request() calls since the last successful connect()
    def connect(self) -> None: ...           # raises ConnectFailed; no-op if already connected
    def close(self) -> None: ...             # idempotent; never raises
    def request(self, command: str, *, timeout_s: float = 2.0) -> str: ...
    def __enter__(self) -> "TextChannel": ...            # calls connect()
    def __exit__(self, *exc_info: object) -> None: ...   # calls close()

@dataclass(frozen=True, slots=True)
class ReceivedChunk:
    t_ns: int                 # time.perf_counter_ns() when recv returned
    data: bytes

class PacketStream:
    def __init__(self, host: str, port: int, *, connect_timeout_s: float = 3.0) -> None: ...
    @property
    def is_connected(self) -> bool: ...
    @property
    def resynchroniser(self) -> Resynchroniser: ...      # a new one after every connect()
    def connect(self) -> None: ...                       # raises ConnectFailed
    def close(self) -> None: ...                         # idempotent; never raises
    def receive(self, timeout_s: float) -> tuple[ReceivedChunk, list[bytes]] | None: ...
    def drain(self, *, max_s: float = 0.5) -> tuple[list[ReceivedChunk], list[bytes]]: ...
    def __enter__(self) -> "PacketStream": ...
    def __exit__(self, *exc_info: object) -> None: ...
```

`TextChannel.request(command, timeout_s)`:

1. `command` must encode as ASCII, else `ValueError` and nothing is sent. Not connected:
   `ConnectionClosed`.
2. Discard, without blocking, any bytes already waiting on the socket. They go into
   `Exchange.stale`. (A late reply to an earlier request must never be paired with this one.)
3. Send the command bytes with nothing appended. A send error is outcome `send_failed`, raised as
   `ConnectionClosed`.
4. Read until a `;` arrives. ASCII whitespace before the frame is dropped. The deadline is
   `timeout_s` after the send, computed once with `time.perf_counter()`.
5. Return the frame: the text before the `;`, Latin-1 decoded, stripped. Bytes after the `;` stay
   buffered for the next call (where step 2 discards them unless they are part of a reply still in
   flight, which cannot happen because requests are never pipelined).

Failures: the deadline passes: `ReplyTimeout` with the bytes received so far; the peer closes or
resets: `ConnectionClosed` with the bytes received so far; more than `MAX_FRAME_BYTES` without a
`;`: `MalformedReply`. **In all three cases the channel closes itself before raising.** The
observer is called exactly once per `request`, after it has finished either way.

Sockets set `TCP_NODELAY`. `ConnectionResetError`, `ConnectionAbortedError` and `BrokenPipeError`
are all `ConnectionClosed`.

`PacketStream.receive(timeout_s)` performs one `recv` of up to 65,536 bytes. It returns the chunk
and the valid packets that chunk completed (possibly none), or `None` if no byte arrived within
`timeout_s` (the connection stays open). End of stream or a reset raises `ConnectionClosed` after
closing. `drain` reads **without blocking** until no bytes are immediately available (or `max_s`
has passed, as a safety bound) and returns everything it read; an empty result is normal. A
feedback stream is never quiet for long, so "wait until nothing arrives" would never finish;
non-blocking reads are what empties a backlog.

`StreamStalled` is defined in `errors.py` for the server's reader (M2). Nothing in M1 raises it:
`receive` reports a quiet interval by returning `None`, and the preflight decides what a quiet
interval means.

### 2.5 `backend/robot/dashboard.py`

```python
from collections.abc import Sequence
from typing import Final

from backend.robot.transport import TextChannel
from backend.robot.wire import ErrorIds, Reply, Terminal485

READ_ONLY_COMMANDS: Final[frozenset[str]] = frozenset({
    "robotmode", "getangle", "getpose", "geterrorid",
    "positivesolution", "inversesolution", "getterminal485"})

Six = tuple[float, float, float, float, float, float]

class ReadOnlyDashboard:
    def __init__(self, channel: TextChannel, *, reply_timeout_s: float = 2.0) -> None: ...
    @property
    def channel(self) -> TextChannel: ...
    def send(self, command: str) -> Reply: ...
    def robot_mode(self) -> int: ...
    def get_angle(self) -> Six: ...                      # deg
    def get_pose(self) -> Six: ...                       # mm, mm, mm, deg, deg, deg
    def get_error_ids(self) -> ErrorIds: ...
    def positive_solution(self, joints_deg: Sequence[float], *, user: int, tool: int) -> Six: ...
    def inverse_solution(self, pose: Sequence[float], *, user: int, tool: int,
                         joint_near_deg: Sequence[float]) -> Six: ...
    def get_terminal485(self) -> Terminal485: ...
```

`send(command)`, in this order:

1. `command_name(command)` must be in `READ_ONLY_COMMANDS`; otherwise raise `CommandNotAllowed`.
   Nothing has touched the socket.
2. Note whether this is the first request since the channel connected (`requests_sent == 0`).
3. `channel.request(command, timeout_s=reply_timeout_s)`.
   - `ConnectionClosed`: if its bytes mention "not tcp mode", raise `NotInTcpMode("error_reply")`;
     else if this was the first request and no bytes were received, raise `NotInTcpMode("closed")`;
     else let it propagate.
   - `ReplyTimeout`: if its bytes mention "not tcp mode", raise `NotInTcpMode("error_reply")`; else
     let it propagate.
4. If the frame mentions "not tcp mode", raise `NotInTcpMode("error_reply")` (before any other
   parsing; the channel stays open).
5. `parse_reply`. A `MalformedReply` closes the channel and propagates.
6. `classify_echo`: `MISMATCH` closes the channel and raises `EchoMismatch`; `MISSING` with ErrorID
   0 closes the channel and raises `MalformedReply`.
7. A non-zero ErrorID raises `CommandRejected`. The channel stays open.
8. Return the `Reply`.

The typed methods build the command with the `wire` builders, call `send`, and parse the body. A
body with the wrong number or kind of values closes the channel and raises `MalformedReply`.

### 2.6 `backend/robot/alarms.py`

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from backend.robot.wire import ErrorIds

DEFAULT_TABLE_DIR: Final[Path]     # <repository root>/third_party/dobot/python-sdk-v3

@dataclass(frozen=True, slots=True)
class AlarmInfo:
    alarm_id: int
    source: Literal["controller", "servo"]
    known: bool
    level: int | None
    description: str
    cause: str
    solution: str

@dataclass(frozen=True, slots=True)
class DescribedAlarm:
    info: AlarmInfo
    joint: int | None          # 1..6 for a servo alarm, None for a controller alarm
    def summary(self) -> str: ...

class AlarmTable:
    @classmethod
    def load(cls, directory: Path | None = None) -> "AlarmTable": ...
    @property
    def controller_count(self) -> int: ...
    @property
    def servo_count(self) -> int: ...
    def controller(self, alarm_id: int) -> AlarmInfo: ...
    def servo(self, alarm_id: int) -> AlarmInfo: ...
    def describe(self, error_ids: ErrorIds) -> tuple[DescribedAlarm, ...]: ...
```

- `load` reads `alarm_controller.json` and `alarm_servo.json` as UTF-8 and raises `AlarmTableError`
  if either is missing, is not valid JSON, or is not a list of objects with an integer `id` and an
  `en` object. With the shipped files `controller_count` is 569 and `servo_count` is 88.
- A duplicate id keeps its first entry. Text fields have whitespace stripped at both ends and
  inner runs of whitespace reduced to one space.
- Controller id `-2` is `AlarmInfo(known=True, level=None, description="Collision detected",
  cause="", solution="")`; `-3` likewise with "SafeSkin collision detected".
- An id not in its table gives `known=False`, `level=None`,
  `description=f"unknown alarm {alarm_id}"`, and empty cause and solution. Lookups never raise.
- `describe` returns the controller alarms in reply order, then the servo alarms of J1 to J6.
- `summary()` is `"controller {id}: {description}"` or `"joint {j} servo {id}: {description}"`.

### 2.7 `backend/robot/modes.py`

```python
ROBOT_MODE_NAMES: Final[Mapping[int, str]]      # 1: "init" ... 11: "jog" (protocol.md 7, short names)
ROBOT_TYPE_NAMES: Final[Mapping[int, str]]      # 3: "CR3" ... (protocol.md 8)
def robot_mode_name(value: int) -> str: ...     # "disabled", or "unknown (12)"
def robot_type_name(value: int) -> str: ...     # "CR3", or "unknown (9)"
```

### 2.8 Acceptance criteria for T1.1

1. Every interface above exists with exactly these names, signatures and exception behaviour.
2. `backend/robot/` imports only the standard library and itself (README section 3).
3. The four verified replies in `protocol.md` 3.2 parse to the expected `Reply`, and their values
   parse to the numbers shown.
4. `parse_reply` handles an echo that contains braces, whitespace around every element, a missing
   echo, and rejects each malformed shape in `protocol.md` 3.2 with `MalformedReply`.
5. For any text at all, `parse_reply` and every other `parse_*` function either returns or raises
   `MalformedReply`. No other exception type escapes.
6. `format_number` never produces an exponent or `-0.000000`, and `float(format_number(v))` is
   within 5e-7 of `v` for every finite `v` with `|v| <= 1e6`.
7. `LAYOUT` covers 0 to 1440 without gap or overlap and equals the table in `protocol.md` 6.2 row
   for row. Every field of the vendor SDK's `MyType`, read as text from
   `third_party/dobot/python-sdk-v3/dobot_api.py`, has the same offset and size as the `LAYOUT`
   rows carrying its `sdk_name`.
8. `decode` returns the right value for every one of the 65 fields of a packet built
   independently with `struct.pack_into` at the offsets of the guide's table.
9. `Resynchroniser` emits identical packets however a stream is split into chunks; recovers after
   any junk prefix; recovers after a corrupt packet; never emits an invalid packet; and its
   counters match `protocol.md` 6.5.
10. `TextChannel.request` implements section 2.4 including stale-byte discarding, deadline, and
    closing itself on every failure. `PacketStream.receive` returns `None` on a quiet interval and
    keeps the connection.
11. `ReadOnlyDashboard.send` refuses every command name outside `READ_ONLY_COMMANDS` before any
    socket activity, and recognises both not-in-TCP-mode forms, including form B without echo or
    terminator.
12. `AlarmTable.load()` reads the shipped tables with the counts above; lookups never raise.
13. No use of `time.monotonic`, `time.time`, or any module of README section 5's forbidden list.
14. Median `decode` time under 100 microseconds on this machine; `Resynchroniser.feed` processes an
    aligned stream at 5 MB/s or more.
15. `ruff check` and `ruff format --check` pass. Every public function has type hints and a
    docstring.

## 3. T1.2b Fake robot, read-only part (tester)

Build `backend/sim/` to `fake-robot.md`: sections 1 to 5, the [M1] faults of section 6, and the
[M1] motion-port behaviour of section 7. `backend/sim/__init__.py` exports the public names of
`fake-robot.md` section 2. `backend/sim/__main__.py` implements the standalone command.

The internal split into modules is the tester's choice. A suggested one: `state.py` (the state
object and mode derivation), `packet.py` (the fake robot's own layout table and packet builder),
`commands.py` (parsing and the dispatcher), `server.py` (listeners and connections), `faults.py`,
`fake_robot.py` (the public class).

### Acceptance criteria for T1.2b

1. The public API is exactly that of `fake-robot.md` section 2.
2. `backend/sim/` imports only the standard library, numpy and itself.
3. With port numbers 0, two instances start in one process on different ports, serve
   independently, and after `stop()` leave no live thread of theirs and no listening socket. Start
   and stop 50 times in a row without error or leaked threads.
4. A raw socket test (no client code) gets byte-exact replies: sending `RobotMode()` to a fresh
   default instance returns exactly `0,{4},RobotMode();`; `GetErrorID()` returns exactly
   `0,{[[],[],[],[],[],[],[]]},GetErrorID();`; `GetAngle()` returns the configured joints with six
   decimals.
5. Commands are accepted with or without surrounding whitespace and a trailing newline, in any
   letter case, and several in one segment are answered in order.
6. The error replies of `fake-robot.md` 4.2 are produced for an unknown name, a wrong argument
   count, an unparseable argument and an out-of-range frame index.
7. `PositiveSolution` and `InverseSolution` agree with `backend/sim/kinematics.py` called directly,
   honour user and tool frames, and `InverseSolution` uses `JointNear` as its seed when asked.
8. Feedback: packets are exactly 1440 bytes; a raw-socket reader gets 125 +/- 3 packets per second
   averaged over 2 s; consecutive `timestamp_ms` differ by exactly 8; every field has the value of
   `fake-robot.md` section 5, checked by unpacking with offsets written literally in the test.
9. Each [M1] fault in `fake-robot.md` section 6 does what its row says, checked with raw sockets.
10. Each setter of section 2 takes effect in the next packet; invalid arguments raise `ValueError`.
11. The motion port records commands, sends nothing, and reports them in `unmodelled_commands`.
12. `python -m backend.sim` prints the JSON line and serves until interrupted.
13. `InverseSolution` for a pose within 5 deg (in joint space) of its seed answers in under 5 ms
    median over 200 calls on this machine, measured at the socket.
14. `ruff check` and `ruff format --check` pass.

If the default joint angles turn out to be badly conditioned for the URDF (the inverse kinematics
fails or is slow near them), report it; do not change the default silently.

## 4. T1.3 Preflight tool (implementer)

Build to `preflight.md`. Standard library and `backend.robot` only.

### 4.1 Interfaces that are binding

```python
# backend/tools/preflight.py
def main(argv: Sequence[str] | None = None) -> int: ...
# run as: python -m backend.tools.preflight   (the module ends with: raise SystemExit(main()))
```

`main` reads options from `argv` (or `sys.argv[1:]`), writes to `sys.stdout`, reads operator notes
from `sys.stdin`, and returns the exit code of `preflight.md` section 2. It does not call
`sys.exit` itself, except that `argparse` may raise `SystemExit(2)` for invalid options.

```python
# backend/tools/rotation.py   (standard library only)
def euler_to_quaternion(rx_deg: float, ry_deg: float, rz_deg: float,
                        convention: Literal["xyz_fixed", "zyx_fixed"]
                        ) -> tuple[float, float, float, float]: ...   # (w, x, y, z), unit length, w >= 0
def quaternion_error(a: Sequence[float], b: Sequence[float]) -> float: ...
def wrapped_difference_deg(a: float, b: float) -> float: ...          # result in (-180, 180]
```

- `euler_to_quaternion` uses the matrices of `preflight.md` C13.
- `quaternion_error` normalises both arguments and returns the smaller of `|a - b|` and `|a + b|`.
  It raises `ValueError` if either has zero length or is not four finite numbers.

Everything else inside the three preflight modules is the implementer's design. The observable
behaviour (console text, exit codes, the zip and its members) is binding.

### 4.2 Acceptance criteria for T1.3

1. Against a healthy robot: exit code 0; every check has the status `preflight.md` gives; the
   console shows the layout of its section 7; the zip exists under the name of section 8 and holds
   the members listed there.
2. `report.json` has format version 1 and the keys, check names and `details` keys of section 8.
   `checks` has all fifteen checks in id order.
3. `feedback_raw.bin` fed chunk by chunk (sizes from `feedback_chunks.json`) through
   `Resynchroniser` yields exactly the `packets_valid` reported by C05.
4. Every command the tool sends is one of the seven allowed, formatted as `protocol.md` 4.1
   specifies. The tool never connects to any port except the two it was given.
5. Each failure listed in section 5 of this file produces the finding codes stated there, a
   non-empty ASCII message, exit code 1 where a FAIL is expected, and a zip.
6. No output line contains a non-ASCII character. No failure prints a traceback; the word
   `Traceback` never appears on standard output or standard error.
7. The kinematics probe sends at most 146 kinematics commands, sends none after its first error,
   and asks only for poses obtained from `PositiveSolution` of joint vectors that differ from the
   current one in a single joint by at most 5 deg.
8. With a wrong Python version the tool exits 3 before opening any socket.
9. Importing `backend.tools.preflight` loads no module from outside the standard library and
   `backend`.
10. The tool is single-threaded and closes every socket it opened before it returns, on every path.
11. `ruff check` and `ruff format --check` pass.

## 5. T1.4 Tests (tester)

All under `tests/`. Shared fixtures in `tests/conftest.py`: `fake_robot` (a started default
`FakeRobot`, stopped afterwards) and `fake_robot_factory` (builds one from a `FakeRobotConfig`).
Preflight runs use `--capture-seconds 0.5 --no-notes --out <tmp_path>` unless the test is about
those options.

### 5.1 Unit tests (`tests/unit/`)

| File | Proves |
|---|---|
| `robot/test_wire_reply.py` | the four verified replies; brace-in-echo; whitespace tolerance; missing echo; table of malformed shapes |
| `robot/test_wire_values.py` | `split_values`, `parse_numbers`, `parse_integer`, `parse_terminal485` (with and without spaces), rejection of `nan`, `inf`, wrong counts |
| `robot/test_wire_error_ids.py` | empty reply; several ids; negative ids; spaces; wrong list count |
| `robot/test_wire_format.py` | `format_number` rules; builders produce the exact strings of `protocol.md` 4.1; builders reject bad input |
| `robot/test_wire_echo.py` | the four echo classes |
| `robot/test_feedback_layout.py` | contiguity; `STRUCT_FORMAT` size; **agreement with the vendor SDK file** (parse `MyType` as text with a regular expression, skipping its commented-out line; never import or execute the file) |
| `robot/test_feedback_decode.py` | a packet built with literal offsets decodes field by field; signedness of `hand_type`; invalid packets raise |
| `robot/test_feedback_resync.py` | aligned stream; junk prefixes of 1, 47, 48, 55, 56, 1439 and 1447 bytes; a corrupt packet mid-stream; junk containing the test-value bytes with a wrong size field; counters |
| `robot/test_alarms.py` | counts 569 and 88; first-wins for 42688; ids 17, 64, 75; `-2`, `-3`; unknown id; a servo id that also exists in the controller table resolves per source; missing directory raises `AlarmTableError` |
| `robot/test_modes.py` | names and unknown values |
| `robot/test_transport_errors.py` | `socket.create_connection` patched to raise `ConnectionRefusedError`, `TimeoutError`, `OSError`: the three `ConnectFailed.reason` values |
| `tools/test_rotation.py` | `euler_to_quaternion` against `backend.sim.kinematics` for 1,000 random angle triples under both conventions (two independent implementations); `quaternion_error`; `wrapped_difference_deg` |
| `sim/` | the fake robot's own tests for T1.2a and T1.2b acceptance |
| `test_layering.py` | the import rules of README section 3, by parsing every file's imports |
| `test_forbidden_commands.py` | no string literal in `backend/robot/` or `backend/tools/` starts with a name from `protocol.md` 4.6 followed by `(`; the same for `PowerOn`, `EnableRobot`, `DisableRobot`, `ClearError`, `ResetRobot`, `Continue`, `StartDrag`, `StopDrag`, `ModbusCreate`, `ModbusClose`, `SetHoldRegs`, `GetHoldRegs`, `ServoJ` in `backend/tools/preflight*.py` and `backend/robot/dashboard.py` |
| `test_time_sources.py` | no `time.monotonic` or `time.time` attribute access anywhere under `backend/` |
| `test_stdlib_only.py` | in a subprocess started with `-I -S` and the repository root added to `sys.path`, importing `backend.tools.preflight` and each `backend.robot` module succeeds and loads nothing from `site-packages` |

### 5.2 Property-based tests (`tests/property/`, Hypothesis)

| File | Property |
|---|---|
| `test_wire_properties.py` | for arbitrary text, every `parse_*` function returns or raises `MalformedReply`, nothing else; a reply built from an arbitrary ErrorID, list of finite floats and echo parses back to the same parts; `format_number` round trip |
| `test_resync_properties.py` | for any stream of valid packets and any way of cutting it into chunks, the emitted packets are the same; with an arbitrary junk prefix that contains no valid header, every later packet is emitted and no invalid one is |
| `test_fake_parser_properties.py` | the fake robot's command reader, given arbitrary bytes, never crashes its connection thread and answers every well-formed command exactly once |

### 5.3 Integration tests (`tests/integration/`), against the fake robot

| File | Proves |
|---|---|
| `test_text_channel.py` | request and reply; a reply followed by `\r\n` (`reply_suffix`); stale bytes are discarded and recorded; timeout closes the channel and carries the partial bytes; peer close; the observer sees every exchange once |
| `test_packet_stream.py` | packets arrive valid at about 125 per second; `receive` returns `None` when silent; `drain`; peer close |
| `test_read_only_dashboard.py` | every typed method returns the fake robot's state; `CommandRejected` for forced ErrorIDs; echo `NORMALISED` is accepted; a forced wrong echo raises `EchoMismatch` and closes; `GetErrorID` with spaces; `send("EnableRobot()")` raises `CommandNotAllowed` and the fake robot received nothing |
| `test_preflight_healthy.py` | acceptance criteria 1 to 4 and 7 of T1.3; `received()` holds only allowed commands; `connections_total["motion"] == 0`; `unmodelled_commands == ()` |
| `test_preflight_options.py` | `--label`, `--out`, `--skip-kinematics`, `--skip-multi-connection`, `--expect-robot-type`, invalid options exit 2, operator notes with a substituted terminal `stdin` |
| `test_preflight_multi_connection.py` | C10 and C11 report the right code under each `MultiClientPolicy` |
| `test_preflight_moving.py` | with joint drift: `state.moving`, `cross_check.moving`, C12 skipped |
| `test_preflight_frames.py` | with non-zero user and tool frames selected: cross-check and kinematics probe still pass |
| `test_real_captures.py` | every diagnostics zip placed in `tests/fixtures/robot_captures/` is replayed: `feedback_raw.bin` through `Resynchroniser` and `decode`, every transcript reply through `parse_reply`. Skipped while the folder holds none. Add a `README.md` there saying that Phase 0 zips from the real robot go in this folder. |

### 5.4 Fault-injection tests (`tests/faults/`)

Each runs the whole preflight and asserts the finding code, the check status, exit code 1 (unless
noted), an ASCII message, no `Traceback`, and that the zip was written.

| Scenario (how) | Expected |
|---|---|
| dashboard port closed (`set_listening("dashboard", False)`) | C02 FAIL `dashboard.refused` (on Windows `dashboard.timeout` is also accepted); feedback checks still run |
| `TcpModeFault.CLOSE_ON_CONNECT` | C03 FAIL `tcp_mode.closed` |
| `TcpModeFault.ERROR_REPLY` | C03 FAIL `tcp_mode.refused_by_controller` |
| `TcpModeFault.ERROR_REPLY_BARE` | C03 FAIL `tcp_mode.refused_by_controller` |
| `silent_commands = {"robotmode"}` | C03 FAIL `tcp_mode.no_reply` |
| `raw_reply_by_command = {"robotmode": b"hello;"}` | C03 FAIL `tcp_mode.bad_reply` |
| `raw_reply_by_command = {"robotmode": b"0,{42},RobotMode();"}` | C03 FAIL `tcp_mode.unexpected_value` |
| feedback port closed | C04 FAIL; dashboard checks C03, C09, C10, C14 still run |
| `feedback_silent` | C05 FAIL `feedback.silent` |
| `feedback_stop_after_packets = 20` | C05 FAIL `feedback.stalled` |
| `drop_connections("feedback")` during the capture | C05 FAIL `feedback.closed` |
| `feedback_junk_prefix_bytes = 100` | C05 WARN `feedback.misaligned_start`; exit code 0 |
| `feedback_corrupt_every = 2` | C05 FAIL `feedback.corrupt` |
| `feedback_corrupt_every = 200` with a 3 s capture | C05 WARN `feedback.resynced` |
| `feedback_bad_size_every = 1` | C05 FAIL `feedback.no_valid_packet` |
| `FakeRobotConfig(robot_type=5)` | C06 FAIL `robot_type.unexpected` |
| `FakeRobotConfig(quaternion_populated=False)` | C07 INFO `state.quaternion_missing`; C13 `orientation.quaternion_missing`; exit code 0 |
| `set_alarms(controller=[17, -2], servo={3: [10]})` | C07 WARN `state.alarm`; C09 WARN `alarms.present` with three lines; C12 SKIP `kinematics.skipped_alarm`; exit code 0 |
| `raw_reply_by_command = {"getangle": ...}` returning joints off by 1 deg | C08 FAIL `cross_check.joints_differ` |
| `silent_commands = {"getpose"}` | C08 FAIL `cross_check.query_failed`; later dashboard checks run on a new connection |
| `fk_offset_mm = (1.0, 0.0, 0.0)` | C12 FAIL `kinematics.fk_mismatch`; `decision_32` is `not_usable` |
| `ik_joint_offset_deg = 0.5` | C12 FAIL `kinematics.ik_mismatch` |
| `ik_fail_after_calls = 5`, `IkFailureMode.ERROR_ONLY` | C12 FAIL `kinematics.command_error`; no kinematics command received after the failing one; no `kinematics.alarm_raised` |
| the same with `IkFailureMode.ERROR_AND_ALARM` | additionally FAIL `kinematics.alarm_raised`; the fake robot never received `ClearError` |
| `kinematics_delay_s = 0.03` | C12 FAIL `kinematics.too_slow` |
| `error_id_by_command = {"getterminal485": -10000}` | C14 INFO `terminal485.unsupported`; exit code 0 |
| `EchoStyle.NORMALISED`, `reply_suffix = b"\r\n"`, `error_id_list_spaces = True` together | everything passes; exit code 0 |
| Euler convention `ZYX_FIXED` in the fake robot | C13 INFO `orientation.zyx_fixed` (or `ambiguous`); everything else passes |
| output directory that cannot be created (a path under an existing file) | exit code 4; report still printed |
| Python version check (patch `sys.version_info`) | exit code 3; `connections_total` all zero |

## 6. Definition of done for Milestone 1

The orchestrator runs, from the repository root with the shared environment:

```
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m pytest
.venv/bin/python -m backend.sim --dashboard-port 39999 --motion-port 40003 --feedback-port 40004 &
.venv/bin/python -m backend.tools.preflight --host 127.0.0.1 --dashboard-port 39999 --feedback-port 40004 --no-notes
```

Milestone 1 is done when all of these hold:

1. Every acceptance criterion of T1.1, T1.2a, T1.2b and T1.3 is met and has a test in section 5.
2. The full suite passes here and in CI on Windows and Linux.
3. The last command above prints a `PASS` result with decision 32 `usable` and writes a zip.
4. The reviewer's findings on the milestone are resolved.
5. The Phase 0 section of `docs/robot-day.md` exists.
