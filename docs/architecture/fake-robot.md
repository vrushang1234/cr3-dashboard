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

and runs until interrupted. Defaults for the standalone command are 29999, 30003 and 30004. The
line also holds `"pid"`, the process id of the instance.

The other options are `--robot-type N` (3), `--time-scale X` (1.0), `--feedback-period-s X`
(0.008), `--studio-speed-ratio X` (50.0), `--initial-enabled`, `--initial-powered-off` (which
wins over `--initial-enabled`) and `--demo-motion` (section 2, `set_demo_motion`).

With **`--control-stdin`** the instance is controlled through its standard input, one JSON request
per line, `{"id": n, "op": "...", "args": {...}}` with an integer `id`, answered by one line
`{"id": n, "ok": true, "result": ...}` or `{"id": n, "ok": false, "error": "..."}`; nothing is
changed by a request that fails. End of file on standard input stops the instance and exits 0. The
operations are the control API of this section, one for one: `snapshot` (the digital masks as 16
hexadecimal digits), `set_joints` (`joints_deg`), `set_joint_speeds` (`speeds_deg_s`), `set_power`
(`powered`, `enabled`), `set_alarms` (`controller`, `servo` keyed `"1"` to `"6"`),
`set_digital_inputs` and `set_digital_outputs` (`mask_hex`), `set_speed_ratio` (`percent`),
`set_payload` (`load_kg`, `center_x_mm`, `center_y_mm`, `center_z_mm`), `select_frames`
(`user_index`, `tool_index`), `define_frame` (`kind`, `index`, `pose`), `press_estop`,
`release_estop`, `set_queue` (`running`, `paused`), `set_listening` (`port`, `listening`),
`drop_connections` (`port`), `set_fault` (`name`, `value`: any attribute of `Faults`; the value is
checked against the type of its default, a set or dictionary is given as an array or an object,
bytes as Latin-1 strings), `reset_faults`, `demo_motion` (`enabled`), `received`,
`feedback_samples` and `clear_received`. `drop_connection` (one connection) is in-process only.

Each entry of the `received` reply has five fields: `port` (`"dashboard"` or `"motion"`),
`connection_id`, `text`, `name`, and `time_ns`, the fake robot's own `perf_counter_ns()` at the
moment the command was complete (`ReceivedCommand.time_ns`). `time_ns` is a reading of that
process's clock: only differences between two entries mean anything (BOARD.md ruling 160(a)).
Each entry of the `feedback_samples` reply has the eight fields of `FeedbackSample` (section 2);
its `sampled_ns` and `released_ns` are readings of the same clock as `time_ns`.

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
    joint_limits_deg: tuple[tuple[float, float], ...] | None = None   # the controller's soft limits for the ServoJ follower; None: the URDF limits
    servo_speed_limit_deg_s: float = 180.0   # ServoJ overspeed limit (section 7)


@dataclass(frozen=True)
class ReceivedCommand:
    port: Literal["dashboard", "motion"]
    connection_id: int      # 1, 2, 3 ... in order of acceptance, per port
    text: str               # one command exactly as received, surrounding whitespace removed
    name: str               # text before the first '(', lower-cased
    time_ns: int            # time.perf_counter_ns() when the command was complete


@dataclass(frozen=True)
class FeedbackSample:       # one feedback tick, as it was read and as it was sent
    tick: int               # 0, 1, 2 ... since start()
    timestamp_ms: int       # the controller timestamp the tick's packet carries
    sampled_ns: int         # time.perf_counter_ns() when the tick read the state
    released_ns: int | None # when the packet was handed to the connections; None: still held
    dragging: bool          # the state read at sampled_ns, as the packet's flags show it
    enabled: bool
    powered: bool
    alarm: bool             # any controller or servo alarm (error_status 1)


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
    feedback_silences: tuple[tuple[int, float, int, str], ...]   # see below
    unmodelled_commands: tuple[str, ...]         # see section 4.3
    servo_target_deg: tuple[float, float, float, float, float, float] | None = None   # the target the follower is chasing; None: none
    servoj_total: int = 0                        # every ServoJ received on the motion port
    last_servoj_ns: int | None = None            # time_ns of the newest ServoJ (as in received()); None before the first
    servoj_accepted_total: int = 0               # ServoJ commands the follower took as its target
    servoj_ignored_total: int = 0                # ServoJ commands that took effect as "ignored" (section 7)
    last_servoj_outcome: str = ""                # "accepted", "ignored", "overspeed", "rejected", "fault_error", or "" before the first
    # [M6] section 9
    modbus_masters: tuple[bool, bool, bool, bool, bool] = (False, False, False, False, False)   # allocated, by index
    gripper_opening_permille: int = 0            # the jaws' physical opening: 0 closed .. 1000 open
    gripper_initialised: bool = False
    gripper_state: int = 1                       # register 513: 0 moving, 1 at reference, 2 caught, 3 dropped
    gripper_force: int = 50
    gripper_reference: int = 0                   # register 259 as last written
    gripper_object_permille: int | None = None   # the width of the object between the jaws; None: none
    gripper_writes_total: int = 0                # SetHoldRegs received for the gripper
    gripper_forbidden_writes: int = 0            # writes to any register but 256 (with 1), 257, 259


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
    def feedback_samples(self) -> tuple[FeedbackSample, ...]: ...   # the last 1024 feedback ticks, oldest first

    # connections
    def set_listening(self, port: PortName, listening: bool) -> None: ...  # False: connections are refused
    def send_unsolicited(self, port: Literal["dashboard", "motion"], data: bytes) -> int: ...  # raw bytes to every open connection of that text port; returns how many got them
    def drop_connections(self, port: PortName) -> None: ...                # close every open connection on it
    def drop_connection(self, port: PortName, connection_id: int) -> None: ... # close one open connection on it (in-process only)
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
    def set_queue(self, *, running: bool, paused: bool) -> None: ...
    def press_estop(self) -> None: ...
    def release_estop(self) -> None: ...
    def set_demo_motion(self, enabled: bool) -> None: ...
    # [M6] section 9
    def set_dragging(self, dragging: bool) -> None: ...              # as if drag mode were switched from elsewhere
    def set_gripper_object(self, width_permille: int | None) -> None: ...   # an object of that width between the jaws; None removes it
    def reset_gripper(self) -> None: ...                             # as after a power cycle of the gripper: not initialised
    def leak_modbus_masters(self, count: int) -> None: ...           # allocate `count` MORE masters (0 to 5, lowest free indexes first) as a crashed client would have; ValueError if more than the free slots (BOARD.md ruling 118(e))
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
  controller. `set_power` also forgets the servo target (section 7).
- `set_queue(running=, paused=)` sets the two command-queue flags directly, as if done from
  DobotStudio Pro (`run_queued_cmd` and `pause_cmd_flag` in feedback; `paused` gives mode 10).
- `press_estop()` is the physical E-stop: powered off, disabled, not dragging, joint speeds zero,
  servo target forgotten, and controller alarm 116 added; `ClearError` cannot remove 116 until
  `release_estop()` has been called. `release_estop()` only clears that hold; the arm stays powered
  off, and the alarm stays until `ClearError`.
- `set_demo_motion(enabled)`: while true, joint *j* drifts so that it follows its angle at the time
  it was switched on plus 5 deg times `sin(2 pi t / T_j)` with `T_j` = 11, 13, 17, 19, 23 and
  29 s for joints 1 to 6 (the drift speed is set at every feedback tick, so a URDF limit still
  stops a joint). `False` stops it and zeroes the joint speeds. The standalone option
  `--demo-motion` switches it on at start.
- `drop_connection(port, connection_id)` closes only the connection of `port` with that number (as
  in `received()`); it is in-process only and has no standalone operation.
- **`feedback_silences`** in the snapshot: one entry `(connection, seconds, writes before it,
  "write" or "close")` for every silence of at least 0.1 s on a feedback connection, newest last,
  at most 64. A silence runs from the accept (or the previous write) to the write that ended it,
  or to the close of the connection by the fake robot, all on the fake robot's own
  `perf_counter`. `connection` is the connection's number as in `connections_total`.
- **`feedback_samples()`**: one entry for each of the last 1024 feedback ticks (about 8 s at the
  default period), oldest first. An entry says what the tick read and when: its packet carries
  `timestamp_ms` and the state read at `sampled_ns`, and it was handed to every open feedback
  connection at `released_ns` (`None` while `feedback_delay_s`, `feedback_jitter_s` or
  `feedback_pause_s` still holds it). The packets of one write share one `released_ns`. With
  `feedback_repeat` the bytes written are a copy of an older packet; the entry still describes the
  tick's own reading. A test uses it to say which state the robot had already shown when the
  server acted (BOARD.md rulings 179 and 181). `clear_received()` does not clear it.
- **`snapshot()` never touches a socket under the state lock.** The state lock is the one the
  feedback tick thread needs every 8 ms, so a snapshot that stalled in a system call under it
  would freeze the simulated arm and its feedback. The look for connections whose client has
  closed (`connections_open`, one `select` and then a one-byte `MSG_PEEK`) is therefore made
  before the state lock is taken. Each connection has a **read lock**, held by the thread that
  serves it around every `recv`; the look takes that lock without waiting and is made only when it
  gets it. When it does not (the connection's own thread is reading and notices a closed client by
  itself), the look reads nothing; if something is waiting on the socket it gives that thread up
  to 0.05 s to take it, so that a caller asking right after a client hung up still gets the answer
  the look would have given. (Found by measurement, BOARD.md ruling 82: the peek once waited for
  the socket's timeout, 0.1 s on the dashboard port, inside `snapshot()` under the state lock, and
  the product rightly reported stale feedback.)

## 3. State and how the robot mode is derived

State (one object, one lock): joint angles and speeds; powered, enabled, dragging; queue running
(initially true), paused (initially false); the two alarm lists; speed ratio (initially
`studio_speed_ratio`); payload (initially all zero); DI and DO masks (initially zero); ten user and
ten tool frame definitions and the two active indices (initially 0, 0); the tick counter; the
timed transitions (powering on, enabling, disabling), the E-stop flag, and the servo target of the
follower (section 7).

`robot_mode` is derived, never stored. The first rule that applies wins (`protocol.md` section 7):

| Order | Condition | Mode | Part |
|---:|---|---:|---|
| 1 | any alarm in either list | 9 | M1 |
| 2 | powering on | 1 | M4 |
| 3 | not powered | 3 | M1 |
| 4 | dragging | 6 | M6 |
| 5 | not enabled | 4 | M1 |
| 6 | paused | 10 | M4 |
| 7 | enabled and moving | 7 | M1 |
| 8 | otherwise | 5 | M1 |

"Moving" means any joint speed is non-zero; the follower (section 7) sets the speeds to zero once
every joint is within 0.0001 deg of its target.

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
| `q_actual_deg`, `q_target_deg` | the joint angles; `q_target_deg` is the follower's servo target while there is one |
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
| `reply_trickle_interval_s` | `0.0` | above 0, one byte (`x`) per interval is sent in place of a reply, and never a terminator, until the connection ends, the fault is cleared or the fake robot stops |
| `silent_commands` | `frozenset()` | these commands are read and never answered |
| `close_on_commands` | `frozenset()` | on receiving one of these the connection is closed without a reply; the command is recorded and **not carried out** (a connection that dies with the command on it) |
| `close_on_commands_count` | `None` (`int | None`) | how many commands in all get the close of `close_on_commands`, counted over every dashboard connection from the moment the value was set; `None` means every one. After that many, the named commands are carried out and answered again. Assigning the attribute restarts the count. With 1, the first `ResetRobot()` closes its connection unexecuted and the same command written again on another connection is carried out (BOARD.md ruling 127; tester, T6.20) |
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
| `ik_other_branch` | `False` | from the second `InverseSolution` on, the solver is first seeded with the elbow-flipped configuration (joint 3 of the seed negated), so it may return the other branch that reaches the same pose |
| `fk_fail_always` | `False` | every `PositiveSolution` is answered `-1,{},<echo>;` |
| `ik_jump_after_calls` | `None` (`int | None`) | the n-th `InverseSolution` since the value was set, and every later one, has `ik_jump_deg` added to joint 4 (a configuration flip) |
| `ik_jump_deg` | `20.0` | the amount `ik_jump_after_calls` adds |
| `ik_other_alarm` | `None` (`int | None`) | with `IkFailureMode.ERROR_AND_ALARM`, the controller alarm added instead of 17 |
| `quaternion_offset_deg` | `0.0` | both quaternions of the feedback packet are turned about the tool's own z axis by this angle (a quaternion that contradicts the angle convention) |

Order of evaluation for one command: record it; `tcp_mode`; `silent_commands`;
`close_on_commands` (while `close_on_commands_count` has not run out); the delays; `reply_trickle_interval_s`; `raw_reply_by_command`;
`error_id_by_command`; normal execution.

### Feedback [M1]

| Attribute | Type and default | Effect |
|---|---|---|
| `feedback_silent` | `False` | connections are accepted and nothing is ever sent |
| `feedback_stop_after_packets` | `None` (`int | None`) | each connection receives this many packets, then nothing; it stays open |
| `feedback_junk_prefix_bytes` | `0` | section 5 |
| `feedback_corrupt_every` | `None` (`int | None`) | on each connection, every k-th packet (counting from 1) has its test value replaced by zero |
| `feedback_bad_size_every` | `None` (`int | None`) | on each connection, every k-th packet has `message_size` 1441 |
| `feedback_multi_client` | `MultiClientPolicy.ALLOW` | as for the dashboard |
| `feedback_pause_s` | `0.0` | when set above 0, packets stop being sent for this long from the next tick; the packets of the pause are then sent at once, in one write (a backlog), and the attribute returns to 0.0 |
| `feedback_delay_s` | `0.0` | every packet is sent this long after its state was read (its tick), in order; the ticks keep their schedule; the packet's content and its controller timestamp are those of the moment the state was read: a feedback latency (BOARD.md rulings 179 and 181). At 0 every packet is sent as soon as it is built. Set before a client connects it is constant from the first packet, which a client cannot tell from a clock offset; set while a client reads the stream it is seen as lag |
| `feedback_jitter_s` | `0.0` | each packet also waits a time drawn uniformly from 0 to this after its state was read, on top of `feedback_delay_s`; a packet never overtakes an earlier one (it is sent no sooner than the one before it). The draws come from a generator with a fixed seed, so every instance draws the same sequence |
| `feedback_first_packet_hold_s` | `0.0` | each feedback connection's first write is held until that long after its accept; the packets of the time between are sent with it |
| `feedback_timestamp_frozen` | `False` | every packet carries the `timestamp_ms` the last packet before the fault carried |
| `feedback_timestamp_jump_ms` | `0` | one-shot: from the next packet on, the controller's timestamps run this many ms ahead for the rest of the instance's life (the packets still arrive on time; only their own clock has a gap); the attribute then returns to 0 |
| `feedback_repeat` | `False` | while true, every feedback packet is a byte-for-byte copy of the last packet built before it was set (the same sequence and time stamp), still sent on time, while the simulated arm goes on moving: a controller that repeats a frozen packet |
| `feedback_field_overrides` | `{}` (`dict[str, object]`) | field name (as in `protocol.md` 6.2) to the value written into every packet instead of the one the state gives |

### Connections [M1]

`set_listening(port, False)` closes the listening socket so new connections are refused;
`set_listening(port, True)` listens again on the same port number. `drop_connections(port)` closes
every open connection on that port, as a cable pull or a controller restart would.

### Later parts

| Attribute or method | Part | Effect |
|---|---|---|
| `power_on_reply_delayed` | M4 | `False`; `PowerOn` replies only when powering on has finished, instead of at once |
| `enable_ignored` | M4 | `False`; `EnableRobot` replies 0 but the arm never becomes enabled |
| `enable_raises_alarms` | M4 | `()` (a tuple of controller alarm ids); `EnableRobot` adds these alarms and replies 0, and the arm does not become enabled |
| `queue_stopped_after_enable` | M4 | `False`; after `EnableRobot` the command queue is not running (`run_queued_cmd` 0) |
| `payload_not_reported` | M4 | `False`; the feedback packet's four payload fields are zero whatever the state holds |
| `disable_ignored` | M4 | `False`; `DisableRobot` replies 0 and nothing happens |
| `disable_closes_connection` | M4 | `False`; `DisableRobot` takes effect and then the connection is closed without a reply (`protocol.md` 4.2) |
| `reset_ignored` | M4 | `False`; `ResetRobot` replies 0 and nothing happens |
| `reset_stops_queue` | M4 | `False`; `ResetRobot` also stops the command queue (`run_queued_cmd` 0) |
| `persistent_alarms` | M4 | `frozenset()`; alarm ids that `ClearError` cannot clear |
| `press_estop()`, `release_estop()` | M4 | the physical E-stop: power off and controller alarm 116 (section 2) |
| `servoj_reply` | M5 | `ServoJReply.NONE` (the guide) or `OK` (reported): whether `ServoJ` is answered |
| `servoj_error_after` | M5 | `None` (`int | None`); the n-th `ServoJ` since the value was set, and every later one, is answered `-1,{},<echo>;` (even with `servoj_reply` `NONE`) and has no other effect |
| `servoj_error_count` | M5 | `None` (`int | None`); how many `ServoJ` in a row get the error of `servoj_error_after`, counted from the first that does; `None` means every later one. After that many, `ServoJ` is accepted again |
| `servoj_error_reply_delay_s` | M5 | `0.0`; an error reply to a `ServoJ` is sent this long after the command, from a thread of its own, while the port goes on reading: a reply that arrives after its stream has ended |
| `follower_tau_factor` | M5 | `1.0`; the follower's time constant is this factor times the `t` of the newest accepted `ServoJ` |
| `follower_delay_s` | M5 | `0.0`; a `ServoJ` takes effect this long after it arrives, in order (it is counted in `servoj_total` when it arrives and in the other counters when it takes effect) |
| `follower_frozen` | M5 | `False`; the arm holds still: joint speeds are zero, the servo target is kept and nothing is raised |
| `follower_ignores_stop_hold` | M5 | `False`; the arm keeps its last joint speeds, and moves past the target, once the servo target has been unchanged for 0.1 s while the arm is still moving, whether commands stopped arriving or keep repeating the same target (a hold; an extension of M5 9.1). It ends only on `ResetRobot`, `DisableRobot`, `EnableRobot`, an alarm or `press_estop` |
| `motion_no_read` | M5 | `False`; the motion port stops reading, so the client's send buffer fills |
| `start_drag_ignored`, `stop_drag_ignored`, `start_drag_delay_s`, `drag_mode_not_reported` | M6 | section 9 |
| `modbus_create_fails`, `gripper_first_transaction_fails`, `gripper_silent`, `gripper_write_ignored`, `gripper_home_stops_at`, `gripper_home_never_finishes`, `gripper_home_instant` | M6 | section 9 |

## 7. Motion port

**[M1]** The motion port accepts connections and reads commands by the rules of section 4.1. Every
command is recorded in `received()` with `port="motion"`, nothing is ever sent back, and the
command's name is added to `unmodelled_commands`. The preflight tool must never connect to this
port; tests check `connections_total["motion"] == 0`.

**[M5] `ServoJ` follower.** `ServoJ` is parsed like a dashboard command: six positional joint
angles, then `t`, `lookahead_time` and `gain`, each optional and given by name (`t=0.1`) or as
argument 7, 8 or 9. A wrong count is `-20000`; an argument that does not parse (or a name given
twice, or an unknown name) is `-(30000 + k)`; a joint angle that is not finite, or `t` outside
0.02-3600, `lookahead_time` outside 20-100 or `gain` outside 200-1000, is `-(40000 + k)`. Defaults:
`t` 0.1, `lookahead_time` 50.0, `gain` 500.0. Every `ServoJ` is recorded in `received()` and
counted in `servoj_total` (the snapshot's counters change together with the record).

A `ServoJ` takes effect as a new target only if the robot is enabled, has no alarm, has been
enabled since the last `ClearError`, the queue is running and it is not dragging; otherwise it is
**ignored** (outcome `ignored`). If any joint would need more than `servo_speed_limit_deg_s`
(the distance to the target divided by `t`) the command raises the controller's overspeed alarm
for that joint (ids 48-53), forgets the servo target, and the robot is in mode 9 (outcome
`overspeed`). Otherwise the target is stored (`accepted`).

On every feedback tick each joint moves toward the target following a first-order response whose
time constant is `follower_tau_factor` times `t`, so the arm lags the target, catches up when the
target stops changing, and **comes to rest by itself when targets stop arriving** (the last target
is kept; a joint within 0.0001 deg of it is placed on it). Crossing a soft limit (`joint_limits_deg`
of the configuration, else the URDF limits) while moving outward stops the joint at the limit,
raises the joint limit alarm (ids 64-75: 64 + 2*(j-1) for the upper limit of joint j, 65 + 2*(j-1)
for the lower) and forgets the target. The target is also forgotten, with the speeds set to zero,
by `ResetRobot`, `DisableRobot`, `EnableRobot`, `set_power`, `press_estop`, and when the robot is
found disabled, dragging or in alarm. While there is a target the joint drift of `set_joint_speeds`
is not applied. Whether `ServoJ` is answered follows `faults.servoj_reply` and
`faults.servoj_error_after`; the reply form is `<ErrorID>,{},<echo>;`. `last_servoj_outcome`
is `rejected` for a command whose arguments failed, `fault_error` for one answered by
`servoj_error_after`.

## 8. Power, enable, alarms and Stop [M4] (outline)

| Command | Behaviour |
|---|---|
| `PowerOn` | From powered off: becomes "powering on" (mode 1) for `10 s / time_scale`, then powered and disabled (mode 4). Reply sent at once, or at the end with `power_on_reply_delayed`. Already powered: reply 0, no change. |
| `EnableRobot` | 0, 1 or 4 arguments. Refused with `-1` while powered off, powering on, or in alarm. Otherwise: store the payload if given, set the speed ratio back to `studio_speed_ratio`, stop any motion, and become enabled after `1 s / time_scale`. |
| `DisableRobot` | Becomes disabled after `0.3 s / time_scale`. Motion stops. |
| `ClearError` | Removes every alarm not in `persistent_alarms`. A joint limit alarm returns on the next tick while that joint is still beyond its limit. Motion commands are ignored until the next `EnableRobot`. |
| `ResetRobot` | Motion stops where it is: the joint speeds become zero and the servo target is forgotten (the arm is held where it is). Unless `reset_ignored` (nothing happens) or `reset_stops_queue` (the queue also stops). |
| `Continue` | Queue running, not paused. |

`EnableRobot` (unless `enable_ignored` or `enable_raises_alarms`) also sets the queue running unless
`queue_stopped_after_enable`. `DisableRobot` zeroes the joint speeds and forgets the servo target
at once (unless `disable_ignored`), and closes the connection afterwards with
`disable_closes_connection`.

`press_estop()` powers the arm off, disables it, and adds controller alarm 116; `ClearError` cannot
remove it until `release_estop()` has been called.

## 9. Drag mode, Modbus and the gripper [M6]

Built by the tester in two packages (`docs/tasks/M6-phase4-points-gripper.md`, T6.4a and T6.4b).
Where the real controller's behaviour is not known (`protocol.md` 4.3, 4.4), the fake robot does
what is written here and can be switched to the other plausible behaviour by a fault, so that the
product is tested against both. `StartDrag`, `StopDrag` and the four Modbus commands leave
`unmodelled_commands`.

### 9.1 Drag mode

| Command | Behaviour |
|---|---|
| `StartDrag()` | `-1` while there is an alarm, while powered off or powering on, and while not enabled. Otherwise, after `start_drag_delay_s`: dragging (mode 6 by the derivation of section 3, `drag_status` 1), the servo target is forgotten and the joint speeds are zero. The reply is sent at once |
| `StopDrag()` | `-1` while there is an alarm. Otherwise not dragging; the joint drift of `set_joint_speeds` is stopped (the arm holds where it is). Not dragging already: reply 0, nothing changes |

- While dragging, `set_joints` and `set_joint_speeds` are the hand moving the arm; `enable_status`
  stays 1 and `brake_status` reads `0x3F` (section 5); a `ServoJ` is ignored (section 7).
- `ResetRobot()` while dragging changes nothing about drag mode (the case the product must
  escalate through). `DisableRobot()` ends drag mode and disables. `EnableRobot` while dragging
  answers `-1`. `press_estop()` ends drag mode. An alarm raised while dragging leaves the drag flag
  as it is: mode 9 wins the derivation, and `drag_status` still reads 1 until `StopDrag()` succeeds
  after `ClearError`, or the arm is disabled.
- `set_dragging(True)` switches drag mode on directly, as something else would; `False` off.
- `set_power` does not end drag mode (BOARD.md ruling 118(e)): it sets the two power fields and
  forgets the servo target (section 2), and the drag flag stays as it was.

| Fault | Default | Effect |
|---|---|---|
| `start_drag_ignored` | `False` | `StartDrag()` answers 0 and nothing changes |
| `stop_drag_ignored` | `False` | `StopDrag()` answers 0 and nothing changes |
| `start_drag_delay_s` | `0.0` | drag mode begins this long after the command (scaled by `time_scale`) |
| `drag_mode_not_reported` | `False` | while dragging, `robot_mode` is derived as if not dragging (5, or 7 while the hand moves the arm); `drag_status` still reads 1 |

### 9.2 Modbus masters

Five slots that belong to the controller, not to a connection: they survive every disconnect and
are freed only by `ModbusClose`, unless the fault `modbus_masters_freed_on_disconnect` is on (the
other behaviour a real controller may have, BOARD.md rulings 117(e) and 129(j)).

| Command | Behaviour |
|---|---|
| `ModbusCreate(ip,port,slave_id[,isRTU])` | 3 or 4 arguments (else `-20000`). `-1` unless the address is `127.0.0.1` or `0.0.0.1` (the vendor guide's two local addresses for the tool's RS-485), the port is 60000 and `isRTU` is given as 1: the fake is no more forgiving than the document (ruling 129(j)). Otherwise the lowest free index as the body; `-1` when all five are taken or with `modbus_create_fails`. The slot remembers `slave_id` and the connection that created it |
| `ModbusClose(index)` | frees the slot; a free or out-of-range index answers 0 and changes nothing |
| `GetHoldRegs(index,addr,count[,type])` | `-1` for a free slot, for a slave id other than `gripper_slave_id`, for a type other than `U16` (or absent), and for an address range that is not wholly inside one of the gripper's register blocks (9.3); `count` outside 1 to 4 is `-40003`; else `count` integers |
| `SetHoldRegs(index,addr,count,{values}[,type])` | the same failures (`count` outside 1 to 4, or not the number of values, is `-40003`); else writes and answers 0 |

A register command's arguments are checked before the slot is looked at: a malformed command is
answered with its argument error (a wrong count of arguments, an argument that cannot be parsed
or is outside its range: section 4.2) also when its index names a free slot, and
`-1` for the free slot comes only after that (BOARD.md ruling 118(e)).

### 9.3 The gripper

`FakeRobotConfig` gains `gripper_open_at_1000: bool = True`, `gripper_init_direction: int = 0`,
`gripper_slave_id: int = 1` and `gripper_initialised: bool = False` (its state at start). The
jaws' physical opening `o` runs from 0 (closed) to 1000 (open); the position registers hold `o`
when `gripper_open_at_1000` is true and `1000 - o` when it is false.

| Register | Behaviour |
|---|---|
| 256 | writing 1 starts initialising: for `1.5 / time_scale` s it reads 1, register 512 reads 0, register 513 reads 0, and the jaws travel to the open end (direction 0) or the closed end (direction 1), dropping any object; then it reads 0, register 512 reads 1 and register 513 reads 1. Writing 165 does the same over `3.0 / time_scale` s through both ends and is counted in `gripper_forbidden_writes`. Any other value answers `-1` |
| 257 | force, 20 to 100, initially 50; any other value answers `-1` |
| 259 | reference position, 0 to 1000 (else `-1`); stored always, obeyed only when initialised |
| 512, 513, 514 | initialised (0 or 1); state (0 to 3); actual position. Read only: a write answers `-1` |
| 768 to 773, 1024, 1026, 1029 to 1040 | readable (769 reads `gripper_init_direction`; the others 0); any write is counted in `gripper_forbidden_writes` and answers 0; after a write of 1 to 768 the gripper answers nothing (every register command `-1` after 0.2 s) for `1.5 / time_scale` s |
| any other address | `-1` |

The register blocks are 256 to 259, 512 to 514, 768 to 773 and 1024 to 1040; register 258 reads 0.

As built and ruled (BOARD.md ruling 120(e)): **a write of several registers is all or nothing**
(if any value is not acceptable for its register the command answers `-1` and no register
changes); a read of an address inside a block that the table does not list gives 0, and a write
there is refused (`-1`) and counted; `gripper_forbidden_writes` counts every register written
other than 256 with the value 1, 257 and 259, whether or not the write was then carried out.
What the real gripper does in these cases is not known and is for the Phase 4 robot test; the
dashboard makes no such write.

The jaws move toward the reference at `(400 + 8 * force) * time_scale` per mille per second, on the
feedback tick: state 0 while moving, 1 on arrival. With an object of width `w` set, jaws closing
through `o == w` stop there in state 2 and stay; if the object is then removed
(`set_gripper_object(None)`) they go on to the reference and report state 3 there. An object set
while the jaws are already narrower than `w` has no effect. A new reference clears state 2 or 3.
The gripper keeps its state when the arm is disabled or powered off (decision: whether the real
flange supply is cut is not known); `reset_gripper()` stands for a power cycle of the gripper.

| Fault | Default | Effect |
|---|---|---|
| `modbus_create_fails` | `False` | `ModbusCreate` answers `-1` |
| `modbus_masters_freed_on_disconnect` | `False` | a dashboard connection that closes, from either side, frees the masters it created; masters leaked from outside (`leak_modbus_masters`) belong to no connection and stay |
| `gripper_first_transaction_fails` | `False` | the first register command after each `ModbusCreate` answers `-1` |
| `gripper_silent` | `"off"` | `"error"`: every register command answers `-1` after `0.2 / time_scale` s. `"timeout"`: register commands are never answered |
| `gripper_write_ignored` | `False` | writes answer 0 and change nothing |
| `gripper_home_stops_at` | `None` (`int | None`) | initialising ends with the jaws at this opening instead of an end |
| `gripper_home_never_finishes` | `False` | register 256 stays 1 |
| `gripper_home_instant` | `False` | initialising finishes at once: register 256 never reads 1 |

The standalone control line (section 1) gains, one for one: `set_dragging` (`dragging`),
`set_gripper_object` (`width_permille`, null to remove), `reset_gripper`, `leak_modbus_masters`
(`count`). The snapshot's new fields are in section 2.
