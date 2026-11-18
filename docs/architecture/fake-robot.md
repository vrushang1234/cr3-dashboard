# The fake robot

The fake robot (`backend/sim/`, owned by the tester) pretends to be the CR3's controller on
localhost. It opens the same three TCP ports and speaks the protocol of `protocol.md`. The real
client code connects to it unchanged. It serves three purposes: every automated test runs against
it, the UI is developed against it, and it is the demo mode of the finished product.

It is written **from `protocol.md` only**. It must not import anything from `backend.robot`,
`backend.tools` or any other `backend` package (`README.md` section 3), and the tester does not
read the implementer's client code before writing it. It has its own packet layout table and its
own command parser.

A fake robot can make the client look correct while both are wrong in the same way only if they
share an author or share code. They share neither. They do share this specification, which is why
real captures from Phase 0 are added to the tests as soon as they exist.

**Parts.** Section 3 onward marks each behaviour with the milestone that needs it:

- **[M1] read-only part**: everything the preflight tool can reach. This is what Task T1.2b builds.
- **[M4]** power, enable, alarms, Stop. **[M5]** motion port and the `ServoJ` follower.
  **[M6]** drag mode, Modbus and the gripper. These are specified here at the level needed to keep
  the design from changing; their numeric parameters are fixed in the M4–M6 specifications.

Build the [M1] part so the later parts are additions, not rewrites: one state object, one command
dispatcher keyed by lower-case name, one fault object, one control API class.

## 1. Process and port model

- A fake robot is an object, `FakeRobot`, living in the test process or in its own process
  (`python -m backend.sim`). There is **no extra network control port**. Tests control it through
  the Python API of section 2.
- Each instance listens on three TCP ports of one host: dashboard, motion, feedback. The host
  defaults to `127.0.0.1`. A port number of 0 asks the operating system for a free port; the actual
  numbers are available after `start()`.
- Port numbers are fixed for the life of an instance: closing and reopening a listener
  (`set_listening`) reuses the same number.
- Several instances can run at once in one process. There is no module-level state. Thread names
  include the instance's dashboard port so a stuck thread can be attributed.
- All threads are daemon threads. `stop()` closes every socket and joins every thread within 2 s;
  after it returns no thread of the instance is alive and the ports are free.
- The implementation must work on Windows and Linux. Listening sockets set `SO_REUSEADDR` on POSIX
  only.

### Standalone use

`python -m backend.sim [--host H] [--dashboard-port N] [--motion-port N] [--feedback-port N]`
starts one instance, prints exactly one line of JSON to standard output,

```json
{"host": "127.0.0.1", "dashboard_port": 29999, "motion_port": 30003, "feedback_port": 30004}
```

and runs until interrupted. Defaults for the standalone command are 29999, 30003 and 30004.

## 2. Control API (in-process)

Public names are exported from `backend.sim`. Everything in this section is binding.

```python
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal

from backend.sim.kinematics import EulerConvention, Pose


class TcpModeFault(Enum):
    NONE = "none"                          # normal operation
    CLOSE_ON_CONNECT = "close_on_connect"  # protocol.md 3.7 form A
    ERROR_REPLY = "error_reply"            # form B, complete reply with echo and ';'
    ERROR_REPLY_BARE = "error_reply_bare"  # form B, body only, no echo, no ';'


class MultiClientPolicy(Enum):
    ALLOW = "allow"          # every connection is served
    CLOSE_NEW = "close_new"  # a connection made while another is open is accepted, then closed at once
    DROP_OLD = "drop_old"    # a new connection is served and all older ones on that port are closed


class EchoStyle(Enum):
    EXACT = "exact"            # echo the command text exactly as received
    NORMALISED = "normalised"  # canonical name spelling, decimal numbers re-formatted to six places


class IkFailureMode(Enum):
    ERROR_ONLY = "error_only"            # reply ErrorID -1, nothing else changes
    ERROR_AND_ALARM = "error_and_alarm"  # reply ErrorID -1 and raise controller alarm 17


PortName = Literal["dashboard", "motion", "feedback"]


@dataclass(frozen=True)
class FakeRobotConfig:
    host: str = "127.0.0.1"
    dashboard_port: int = 0
    motion_port: int = 0
    feedback_port: int = 0
    robot_type: int = 3
    feedback_period_s: float = 0.008
    urdf_path: Path | None = None          # None: third_party/dobot/ros-6axis/cr3_robot.urdf
    euler_convention: EulerConvention = EulerConvention.XYZ_FIXED
    initial_joints_deg: tuple[float, float, float, float, float, float] = (
        106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
    initial_powered: bool = True
    initial_enabled: bool = False
    studio_speed_ratio: float = 50.0       # the global speed ratio "set in DobotStudio Pro"
    quaternion_populated: bool = True      # False: both quaternion fields are all zeros
    clock_start_ms: int | None = None      # None: the host's Unix time in ms at start()
    time_scale: float = 1.0                # slow operations take (real duration / time_scale)


@dataclass(frozen=True)
class ReceivedCommand:
    port: Literal["dashboard", "motion"]
    connection_id: int      # 1, 2, 3 ... in order of acceptance, per port
    text: str               # one command exactly as received, surrounding whitespace removed
    name: str               # text before the first '(', lower-cased
    time_ns: int            # time.perf_counter_ns() when the command was complete


@dataclass(frozen=True)
class FakeRobotSnapshot:
    joints_deg: tuple[float, float, float, float, float, float]
    joint_speeds_deg_s: tuple[float, float, float, float, float, float]
    tool_pose: tuple[float, float, float, float, float, float]   # what feedback reports
    robot_mode: int
    powered: bool
    enabled: bool
    dragging: bool
    queue_running: bool
    paused: bool
    controller_alarms: tuple[int, ...]
    servo_alarms: tuple[tuple[int, ...], tuple[int, ...], tuple[int, ...],
                        tuple[int, ...], tuple[int, ...], tuple[int, ...]]
    speed_ratio: float
    digital_inputs: int
    digital_outputs: int
    user_index: int
    tool_index: int
    payload: tuple[float, float, float, float]   # load_kg, center_x_mm, center_y_mm, center_z_mm
    connections_open: Mapping[str, int]          # keys "dashboard", "motion", "feedback"
    connections_total: Mapping[str, int]         # accepted since start(), including closed ones
    packets_sent_total: int
    unmodelled_commands: tuple[str, ...]         # see section 4.3


class Faults:
    """Switches for failure injection. Assign attributes at any time from the test thread;
    the servers read the current value each time they need it. See section 6."""
    def reset(self) -> None: ...   # restore every attribute to its default


class FakeRobot:
    def __init__(self, config: FakeRobotConfig | None = None) -> None: ...
    def start(self) -> None: ...   # returns once all three ports are listening
    def stop(self) -> None: ...    # idempotent
    def __enter__(self) -> "FakeRobot": ...            # calls start()
    def __exit__(self, *exc_info: object) -> None: ... # calls stop()

    @property
    def host(self) -> str: ...
    @property
    def dashboard_port(self) -> int: ...
    @property
    def motion_port(self) -> int: ...
    @property
    def feedback_port(self) -> int: ...
    @property
    def faults(self) -> Faults: ...

    def snapshot(self) -> FakeRobotSnapshot: ...
    def received(self) -> tuple[ReceivedCommand, ...]: ...   # every command since start() or clear_received()
    def clear_received(self) -> None: ...

    # connections
    def set_listening(self, port: PortName, listening: bool) -> None: ...  # False: connections are refused
    def drop_connections(self, port: PortName) -> None: ...                # close every open connection on it
    def drop_connection(self, port: PortName, connection_id: int) -> None: ... # close one open connection on it (in-process only)
    # Faults.reply_trickle_interval_s (default 0.0): above 0, one byte per interval is sent in place of a reply, never a terminator
    # Faults.feedback_first_packet_hold_s (default 0.0): each feedback connection's first write is held until that long after its accept
    # Snapshot.feedback_silences: (connection, seconds, writes before it, "write" or "close") for every feedback silence of 0.1 s or more; newest last, at most 64
    # Faults.follower_ignores_stop_hold: the arm keeps its last joint speeds, and moves past the target, once the servo target has been unchanged for 0.1 s while the arm is still moving, whether commands stopped arriving or keep repeating the same target (a hold; an extension of M5 9.1). Ends only on ResetRobot, DisableRobot, EnableRobot, an alarm or press_estop.

    # state
    def set_joints(self, joints_deg: Sequence[float]) -> None: ...
    def set_joint_speeds(self, speeds_deg_s: Sequence[float]) -> None: ...
    def set_power(self, *, powered: bool, enabled: bool) -> None: ...
    def set_alarms(self, controller: Sequence[int] = (),
                   servo: Mapping[int, Sequence[int]] | None = None) -> None: ...
    def set_digital_inputs(self, mask: int) -> None: ...
    def set_digital_outputs(self, mask: int) -> None: ...
    def define_frame(self, kind: Literal["user", "tool"], index: int, pose: Pose) -> None: ...
    def select_frames(self, *, user_index: int, tool_index: int) -> None: ...
    def set_payload(self, load_kg: float, center_x_mm: float,
                    center_y_mm: float, center_z_mm: float) -> None: ...
    def set_speed_ratio(self, percent: float) -> None: ...
```

Semantics of the setters:

- All are thread-safe and take effect before they return; the next feedback packet shows the change.
- `set_joints` places the arm instantly. Values outside the URDF limits raise `ValueError`.
- `set_joint_speeds` makes the joints drift at constant speeds, as if something else were moving
  the arm. A joint that reaches a URDF limit stops there and its speed becomes zero. All zeros stops
  the drift.
- `set_power(powered=False, enabled=True)` raises `ValueError`.
- `set_alarms` **replaces** both alarm lists. `servo` maps a joint number 1–6 to its ids. Calling it
  with no arguments clears every alarm.
- `define_frame` sets the definition of user or tool frame `index` (0–9). Index 0 of either kind
  may not be redefined (`ValueError`); it is always the base or the flange. Undefined indices are
  identity.
- `select_frames` sets the active (global) indices reported in feedback.
- `set_power`, `set_alarms` and `set_speed_ratio` change state directly, as if it had been done from
  DobotStudio Pro. They are how tests set up a scene and how later milestones simulate an outside
  controller.

## 3. State and how the robot mode is derived

State (one object, one lock): joint angles and speeds; powered, enabled, dragging; queue running
(initially true), paused (initially false); the two alarm lists; speed ratio (initially
`studio_speed_ratio`); payload (initially all zero); DI and DO masks (initially zero); ten user and
ten tool frame definitions and the two active indices (initially 0, 0); the tick counter.

`robot_mode` is derived, never stored. The first rule that applies wins (`protocol.md` section 7):

| Order | Condition | Mode | Part |
|---:|---|---:|---|
| 1 | any alarm in either list | 9 | M1 |
| 2 | not powered | 3 | M1 |
| 3 | powering on | 1 | M4 |
| 4 | dragging | 6 | M6 |
| 5 | not enabled | 4 | M1 |
| 6 | paused | 10 | M4 |
| 7 | enabled and moving | 7 | M1 |
| 8 | otherwise | 5 | M1 |

"Moving" means any joint speed is non-zero (and, from M5, that the arm has not yet reached its
`ServoJ` target).

## 4. Dashboard port [M1]

### 4.1 Reading commands

For each connection the server reads bytes and extracts commands:

- ASCII whitespace before a command is skipped.
- A command runs from its first non-whitespace character to the `)` that closes its first `(`.
  Arguments never contain parentheses.
- If 4,096 bytes arrive without completing a command, the connection is closed.
- Commands are processed strictly in the order received. Several commands in one TCP segment are
  each answered in turn.
- Each completed command is appended to `received()` before anything else happens to it.

Arguments are split on commas at brace depth zero, and whitespace around each is stripped. An
argument of the form `Key=value` is a named argument; keys are matched ignoring case. Command names
are matched ignoring case.

### 4.2 Replies

Unless a fault says otherwise, every command gets exactly one reply:

```
<ErrorID>,{<body>},<echo>;
```

followed by `faults.reply_suffix`. There are no spaces. The echo is the command text exactly as
received with surrounding whitespace removed (`EchoStyle.EXACT`), or, with `EchoStyle.NORMALISED`,
the canonical spelling of the name from `protocol.md` followed by the arguments, where every
argument that is a decimal number containing a `.` is re-formatted with six decimals and every
other argument is unchanged.

Numbers in a body are formatted with six decimals (`format(v, ".6f")`, negative zero written as
`0.000000`), except values that `protocol.md` defines as integers.

Error replies have an empty body:

| Situation | ErrorID |
|---|---:|
| name not known | -10000 |
| wrong number of arguments | -20000 |
| argument *k* (counted from 1 in the order received) cannot be parsed as its type | -(30000 + k) |
| argument *k* is outside its range | -(40000 + k) |

### 4.3 Commands of the read-only part [M1]

| Command | Arguments | Body on success |
|---|---|---|
| `RobotMode` | none | the mode as an integer |
| `GetAngle` | none | the six joint angles |
| `GetPose` | none, or named `User=<0–9>` and/or `Tool=<0–9>` | `fk(joints, tool=T, user=U)` where T and U are the definitions of the named indices, or of the active indices when not named |
| `GetErrorID` | none | `[[c...],[s1...],[s2...],[s3...],[s4...],[s5...],[s6...]]` with ids separated by `,` and no spaces; with `faults.error_id_list_spaces` every comma is followed by one space |
| `PositiveSolution` | six numbers, then user index 0–9, then tool index 0–9 | `fk(those joints, tool=T, user=U)` with `faults.fk_offset_mm` added to x, y, z |
| `InverseSolution` | six numbers, user index, tool index, then optionally `isJointNear` (0 or 1), then optionally `JointNear` as `{j1,j2,j3,j4,j5,j6}` | `ik(pose, seed, tool=T, user=U)`, with `faults.ik_joint_offset_deg` added to J1 |
| `GetTerminal485` | none | `115200,N,1` |

`InverseSolution` details:

- 8, 9 or 10 arguments are accepted; anything else is `-20000`. `isJointNear` = 1 without
  `JointNear` is `-20000`.
- The seed is `JointNear` when `isJointNear` is 1, otherwise the current joint angles.
- If `ik` raises `NoSolution`, or `faults.ik_fail_always` is set, or the call count has reached
  `faults.ik_fail_after_calls`: reply `-1,{},<echo>;`. With `IkFailureMode.ERROR_AND_ALARM` also add
  17 to the controller alarm list (so the mode becomes 9).
- `faults.kinematics_delay_s` is slept before replying to `PositiveSolution` and `InverseSolution`.

Kinematics come from `backend/sim/kinematics.py` (`docs/tasks/kinematics-interface.md`), with the
URDF and Euler convention from the config.

**Commands not yet modelled.** A command that `protocol.md` sections 4.2–4.4 defines but the
current build of the fake robot does not implement is answered with `-10000` and its lower-case
name is added to `snapshot().unmodelled_commands`. Tests assert that this tuple is empty, so product
code that outruns the fake robot is noticed instead of silently "working".

### 4.4 Read-only queries never depend on power state

The seven commands above answer in every state: powered off, disabled, enabled, in alarm.

## 5. Feedback port [M1]

- One ticker thread per instance. Tick *k* (from 0) is due at `t0 + k * feedback_period_s`, measured
  with `time.perf_counter()`. A late tick is sent immediately; ticks are never skipped and never
  bunched deliberately.
- Each tick: advance the state by one period (apply joint drift), build **one** packet, and send it
  to every open feedback connection.
- Sends are non-blocking. If a client's socket buffer is full, that connection is closed (decision;
  what the real controller does with a stalled reader is not known).
- `timestamp_ms` of tick *k* is `clock_start + round(k * feedback_period_s * 1000)`, so with the
  default period consecutive packets differ by exactly 8.
- A new connection first receives `faults.feedback_junk_prefix_bytes` bytes of value `0x55`, then
  packets from the next tick on. It does not receive a backlog.

Packet contents. Padding is zero. Fields not listed are zero (a tuple of zeros for array fields).

| Field | Value |
|---|---|
| `message_size` | 1440 |
| `test_value` | `0x0123456789ABCDEF` |
| `digital_inputs`, `digital_outputs` | the state's masks |
| `robot_mode` | derived (section 3) |
| `timestamp_ms` | see above |
| `speed_scaling` | the speed ratio |
| `v_main`, `v_robot`, `i_robot` | 24.0, 48.0, 1.0 |
| `q_actual_deg`, `q_target_deg` | the joint angles (identical until M5) |
| `qd_actual_deg_s`, `qd_target_deg_s` | the joint speeds |
| `tool_vector_actual`, `tool_vector_target` | `fk(joints, tool=active tool definition, user=active user definition)` |
| `tcp_speed_actual`, `tcp_speed_target` | the change of `tool_vector_actual` since the previous tick divided by the period (angles: the wrapped difference); zeros on tick 0 |
| `motor_temperatures` | 35.0 for each joint |
| `joint_modes` | 8.0 for each joint |
| `v_actual` | 48.0 for each joint |
| `hand_type` | (1, 1, -1, 1) |
| `user_index`, `tool_index` | the active indices |
| `run_queued_cmd`, `pause_cmd_flag` | 1 or 0 from the state |
| `velocity_ratio` … `r_jerk_ratio` (offsets 1016–1024) | 51, 52, 53, 54, 55, 56, 57, 58, 59 in offset order |
| `brake_status` | `0x3F` when enabled or dragging, otherwise `0x00` |
| `enable_status`, `drag_status`, `error_status` | 1 or 0 from the state |
| `running_status` | 1 when enabled and moving, otherwise 0 |
| `jog_status` | 0 |
| `robot_type` | from the config |
| `load_kg`, `center_x_mm`, `center_y_mm`, `center_z_mm` | the payload |
| `user_frame`, `tool_frame` | the six numbers defining the active user and tool frames (zeros for index 0) |
| `target_quaternion`, `actual_quaternion` | `fk_quaternion(joints, tool=..., user=...)` as (w, x, y, z); all zeros if `quaternion_populated` is false |

The nine ratio bytes and `hand_type` deliberately hold distinct, non-zero values (and one negative
value), so a decoder that is off by one byte or reads the wrong signedness is caught.

## 6. Failure injection

`FakeRobot.faults` holds these attributes. Names in sets and dictionary keys are lower-case command
names; the key `"*"` means every command. Faults marked [M1] are part of the read-only build.

### Dashboard [M1]

| Attribute | Type and default | Effect |
|---|---|---|
| `tcp_mode` | `TcpModeFault.NONE` | `CLOSE_ON_CONNECT`: every new dashboard connection is accepted and closed within 50 ms without sending a byte; commands already sent are discarded. `ERROR_REPLY`: every command is answered `-2,{not tcp mode or system is starting},<echo>;`. `ERROR_REPLY_BARE`: every command is answered with exactly `-2,{not tcp mode or system is starting}` and the connection stays open. |
| `reply_delay_s` | `0.0` | wait this long before every reply |
| `reply_delay_by_command` | `{}` (`dict[str, float]`) | extra wait for named commands |
| `silent_commands` | `frozenset()` | these commands are read and never answered |
| `close_on_commands` | `frozenset()` | on receiving one of these the connection is closed without a reply |
| `raw_reply_by_command` | `{}` (`dict[str, bytes]`) | send these bytes instead of the normal reply (for malformed replies) |
| `error_id_by_command` | `{}` (`dict[str, int]`) | answer `<id>,{},<echo>;` instead of executing |
| `echo_style` | `EchoStyle.EXACT` | section 4.2 |
| `reply_suffix` | `b""` | bytes appended after every `;` |
| `error_id_list_spaces` | `False` | section 4.3 |
| `dashboard_multi_client` | `MultiClientPolicy.ALLOW` | what happens when a connection arrives while another is open |
| `ik_failure` | `IkFailureMode.ERROR_ONLY` | section 4.3 |
| `ik_fail_always` | `False` | section 4.3 |
| `ik_fail_after_calls` | `None` (`int | None`) | the n-th `InverseSolution` since the value was set, and every later one, fails |
| `fk_offset_mm` | `(0.0, 0.0, 0.0)` | added to the position `PositiveSolution` returns |
| `ik_joint_offset_deg` | `0.0` | added to J1 of every `InverseSolution` result |
| `kinematics_delay_s` | `0.0` | section 4.3 |

Order of evaluation for one command: record it; `tcp_mode`; `silent_commands`;
`close_on_commands`; the delays; `raw_reply_by_command`; `error_id_by_command`; normal execution.

### Feedback [M1]

| Attribute | Type and default | Effect |
|---|---|---|
| `feedback_silent` | `False` | connections are accepted and nothing is ever sent |
| `feedback_stop_after_packets` | `None` (`int | None`) | each connection receives this many packets, then nothing; it stays open |
| `feedback_junk_prefix_bytes` | `0` | section 5 |
| `feedback_corrupt_every` | `None` (`int | None`) | on each connection, every k-th packet (counting from 1) has its test value replaced by zero |
| `feedback_bad_size_every` | `None` (`int | None`) | on each connection, every k-th packet has `message_size` 1441 |
| `feedback_multi_client` | `MultiClientPolicy.ALLOW` | as for the dashboard |

### Connections [M1]

`set_listening(port, False)` closes the listening socket so new connections are refused;
`set_listening(port, True)` listens again on the same port number. `drop_connections(port)` closes
every open connection on that port, as a cable pull or a controller restart would.

### Later parts

| Attribute or method | Part | Effect |
|---|---|---|
| `power_on_reply_delayed` | M4 | `PowerOn` replies only when powering on has finished, instead of at once |
| `enable_ignored` | M4 | `EnableRobot` replies 0 but the arm never becomes enabled |
| `persistent_alarms` | M4 | ids that `ClearError` cannot clear |
| `press_estop()`, `release_estop()` | M4 | the physical E-stop: power off and controller alarm 116 |
| `servoj_reply` | M5 | `NONE` (the guide) or `OK` (reported): whether `ServoJ` is answered |
| `feedback_pause_s` | M5 | stop sending for this long, then send the missed packets at once (a backlog) |
| `gripper_first_transaction_fails`, `gripper_silent` | M6 | Modbus transactions to the gripper fail once, or always |

## 7. Motion port

**[M1]** The motion port accepts connections and reads commands by the rules of section 4.1. Every
command is recorded in `received()` with `port="motion"`, nothing is ever sent back, and the
command's name is added to `unmodelled_commands`. The preflight tool must never connect to this
port; tests check `connections_total["motion"] == 0`.

**[M5] `ServoJ` follower (outline).** Each `ServoJ` sets a target. On every feedback tick each
joint moves toward its target following a first-order response whose time constant depends on `t`,
so the arm lags the target, catches up when the target stops, and **comes to rest by itself when
targets stop arriving**. A target that would need more than the joint's speed limit raises the
controller's overspeed alarm for that joint (ids 48–53) and puts the robot in mode 9. Crossing a
configured soft limit raises the joint limit alarm (ids 64–75). `ServoJ` is ignored unless the
robot is enabled, has no alarm, has been enabled since the last `ClearError`, and the queue is
running. Whether it is answered follows `faults.servoj_reply`.

## 8. Power, enable, alarms and Stop [M4] (outline)

| Command | Behaviour |
|---|---|
| `PowerOn` | From powered off: becomes "powering on" (mode 1) for `10 s / time_scale`, then powered and disabled (mode 4). Reply sent at once, or at the end with `power_on_reply_delayed`. Already powered: reply 0, no change. |
| `EnableRobot` | 0, 1 or 4 arguments. Refused with `-1` while powered off, powering on, or in alarm. Otherwise: store the payload if given, set the speed ratio back to `studio_speed_ratio`, stop any motion, and become enabled after `1 s / time_scale`. |
| `DisableRobot` | Becomes disabled after `0.3 s / time_scale`. Motion stops. |
| `ClearError` | Removes every alarm not in `persistent_alarms`. A joint limit alarm returns on the next tick while that joint is still beyond its limit. Motion commands are ignored until the next `EnableRobot`. |
| `ResetRobot` | Motion stops where it is; the target becomes the current position. |
| `Continue` | Queue running, not paused. |

`press_estop()` powers the arm off, disables it, and adds controller alarm 116; `ClearError` cannot
remove it until `release_estop()` has been called.

## 9. Drag mode, Modbus and the gripper [M6] (outline)

- `StartDrag` / `StopDrag`: refused with `-1` in alarm or when not enabled; otherwise toggle
  dragging (mode 6). While dragging, `set_joints` and `set_joint_speeds` stand for a hand moving the
  arm.
- `ModbusCreate`: hands out the lowest free index 0–4, or `-1` when all five are taken. Masters
  belong to the controller, not to the connection: they survive the client disconnecting.
  `ModbusClose` frees one.
- `GetHoldRegs` / `SetHoldRegs` on a master address the simulated gripper's registers
  (`protocol.md` section 10): initialisation takes about 1.5 s scaled by `time_scale`; position
  commands are ignored until initialised; the jaws move at a speed that rises with force; a
  configurable object width makes them stop early and report state 2; removing the object afterwards
  reports state 3.
