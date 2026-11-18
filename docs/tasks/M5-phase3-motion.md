# Milestone 5 — Phase 3: the motion loop, jog, the planner, Cartesian steps

The first milestone that moves the arm: the 30 ms `ServoJ` stream, joint hold-to-move jog, the
planner with its plan check, and Cartesian steps in base and tool axes. Tag when the gate is
green: `phase-3`.

Specification: `docs/architecture/motion.md` (all of it). Also `core.md` 7 (commands `jog_start`,
`plan_step`, `run_plan`, `motion_heartbeat`, `motion_stop`, `halt`), `session.md` 6 and 7,
`api.md` 4 to 7 (the Phase 3 rows), `protocol.md` 5, `fake-robot.md` 7. This file adds work
packages, file ownership, interfaces, acceptance criteria, the fake robot's follower model and the
tests. Where documents seem to disagree, stop and report it.

**What M5 must never do:** send anything on port 30003 but `ServoJ`; send `ServoJ` from anywhere
but `MotionLoop`; send a queue-move, jog or speed command of `protocol.md` 4.6; open the motion
port without a motion capability in the grant; weaken the guard, the gate or the phase lock to
make a test pass.

## 1. Work packages

**safety-critical**: the loop, the safety rules, the profile, the planner, state changes.
**standard**: everything else. Packages in one wave share no file.

| Task | Owner | Difficulty | Wave | Files (nobody else edits these) | Needs |
|---|---|---|---|---|---|
| T5.1 Motion client | implementer | standard | A | `backend/robot/motion.py`, `backend/robot/wire.py` (one addition) | `motion.md` 3 |
| T5.2 Safety rules | implementer | safety-critical | A | `backend/safety/limits.py`, `gate.py`, `guard.py`, `speed.py`, `monitors.py` | `motion.md` 7 to 10 |
| T5.3 Paths, profile, rotation | implementer | safety-critical | A | `backend/control/path.py`, `profile.py`, `rotation.py` | `motion.md` 5, 14.1 |
| T5.4 Motion ownership in the session layer | implementer | safety-critical | A | `backend/session/motions.py` | `session.md` 6 |
| T5.5 Fake robot: follower and kinematics failures | tester | standard | A | `backend/sim/**` | section 9 |
| T5.6 Planner and convention verifier | implementer | safety-critical | B | `backend/control/planner.py`, `orientation.py` | T5.2, T5.3 |
| T5.7 Motion loop | implementer | safety-critical | B | `backend/control/loop.py` | T5.1 to T5.3 |
| T5.8 Characterisation tool | implementer | standard | B | `backend/tools/characterise.py`, `scripts/characterise.bat`, `scripts/characterise.sh` | `motion.md` 16, 18 |
| T5.9 Jog panel | implementer | standard | B | `frontend/src/panels/jog/**`, `frontend/src/live/**`, `frontend/src/app/**`, their unit tests | `api.md`, section 8 |
| T5.10 Core integration | implementer | safety-critical | C | `backend/core/robot_core.py`, `registry.py`, `drivers.py`, `models.py`, `config.py`, `snapshot.py`, `capabilities.py`, `diagnostics.py`, `calibration.py`, `plans.py` | T5.2 to T5.7 |
| T5.11 API: plans, motion messages, joint limits | implementer | standard | D | `backend/api/routes_motion.py`, `ws_control.py`, `app.py`, `models.py`, `openapi.json`; `frontend/src/api/generated/**` (regenerated) | T5.4, T5.10 |
| T5.12 Guides and robot-day Phase 3 | implementer | standard | D | `docs/operator-guide.md`, `docs/troubleshooting.md`, the Phase 3 section of `docs/robot-day.md` | section 10.4 |
| T5.13 Tests | tester | safety-critical for `property/`, `faults/`, the kill test; standard otherwise | A–D | `tests/**` | this file to write; merged packages to run |

The M2 and M4 rules stand. `backend/control` may import `ruckig`; nothing else may. `Joints` below
is `tuple[float, float, float, float, float, float]`; joint indices in Python are 0 to 5, in the
API 1 to 6.

## 2. T5.1 Motion client

```python
# backend/robot/wire.py  (addition)
def servoj_command(joints_deg: Sequence[float], *, t_s: float = 0.1, lookahead: float = 50.0,
                   gain: float = 500.0) -> str: ...
    # "ServoJ(106.075073,2.879166,...,t=0.100,lookahead_time=50.0,gain=500.0)"; ValueError outside the ranges of protocol.md 5

# backend/robot/motion.py
class MotionClient:
    def __init__(self, host: str, port: int, *, connect_timeout_s: float = 1.0) -> None: ...
    @property
    def is_connected(self) -> bool: ...
    @property
    def sends_total(self) -> int: ...
    @property
    def replies_total(self) -> int: ...
    @property
    def error_replies_total(self) -> int: ...
    def connect(self) -> None: ...                # raises ConnectFailed
    def close(self) -> None: ...                  # idempotent, never raises
    def send(self, command: str) -> None: ...     # motion.md 3; never blocks
    def drain(self) -> tuple[Reply, ...]: ...     # motion.md 3; never blocks
```

Acceptance: (1) the builder's text for literal inputs, including `-0.0` and the range errors;
(2) `send` refuses any name but `servoj` before touching the socket; (3) with the peer not reading
and the socket buffer full, `send` returns or raises within 1 ms and then the connection is closed
(never a partial command: the bytes the peer finally reads split into whole commands plus nothing);
(4) `drain` returns within 1 ms with nothing waiting, parses replies split across reads in any
way, and raises as specified; (5) against the fake robot with `servoj_reply` `NONE` and `OK`,
1,000 sends at 30 ms: no error, counters right, no growth of unread data; (6) standard library
only.

## 3. T5.2 Safety rules

Pure functions and small classes; standard library only; no clock reads.

```python
# backend/safety/limits.py
@dataclass(frozen=True, slots=True)
class JointLimits:
    lower_deg: Joints
    upper_deg: Joints
    margin_deg: float
    def soft_lower(self, joint: int) -> float: ...
    def soft_upper(self, joint: int) -> float: ...
    def violation(self, joint: int, angle_deg: float) -> float: ...       # >= 0
def step_allowed(limits: JointLimits, joint: int, previous_deg: float, target_deg: float) -> bool: ...
def nearest_allowed(limits: JointLimits, joint: int, previous_deg: float, target_deg: float) -> float: ...
def jog_goal(limits: JointLimits, joint: int, direction: int, measured_deg: float) -> float | None: ...
    # the soft limit in that direction; None when the room is below JOG_MIN_TRAVEL_DEG (at_limit)

# backend/safety/speed.py
JOINT_SPEED_CEILING_DEG_S: Final = 36.0
TOOL_SPEED_CEILING_MM_S: Final = 250.0
def lever_arms_mm(lever_base_mm: Joints, *, tool_offset_mm: float, reach_mm: float) -> Joints: ...
def jog_caps_deg_s(joint_cap_deg_s: float, tool_cap_mm_s: float, lever_mm: Joints) -> Joints: ...
def tool_travel_bound_mm(delta_deg: Sequence[float], lever_mm: Joints) -> float: ...

# backend/safety/gate.py
@dataclass(frozen=True, slots=True)
class GateInputs:
    links_up: bool; session_ok: bool; robot_type_ok: bool
    enable_status: int; error_status: int; robot_mode: int; run_queued_cmd: int
    motion_link_up: bool; stop_latched: bool; fresh: bool
@dataclass(frozen=True, slots=True)
class GateVerdict:
    ready: bool
    failure: str | None        # the name in motion.md 7, first failing row
    hard: bool
def check_gate(inputs: GateInputs, *, starting: bool) -> GateVerdict: ...

# backend/safety/guard.py
@dataclass(frozen=True, slots=True)
class Thresholds:
    guard_margin_deg: float = 2.0;  guard_lag_s: float = 0.30;  guard_ceiling_deg: float = 10.0
    track_margin_deg: float = 1.0;  track_lag_s: float = 0.20
def guard_window_deg(v_lim_deg_s: Joints, thresholds: Thresholds) -> Joints: ...
def track_window_deg(v_lim_deg_s: Joints, thresholds: Thresholds) -> Joints: ...
@dataclass(frozen=True, slots=True)
class GuardResult:
    target_deg: Joints          # what may be sent
    violated: bool
    joint: int | None           # the first joint changed
    excess_deg: float           # how far the generator's value was outside
def apply_guard(generated_deg: Joints, *, measured_deg: Joints, previous_sent_deg: Joints,
                window_deg: Joints, limits: JointLimits) -> GuardResult: ...

# backend/safety/monitors.py
class TrackingMonitor:
    def __init__(self, window_deg: Joints, *, ticks: int = 3) -> None: ...
    def update(self, generated_deg: Joints, measured_deg: Joints) -> int | None: ...   # the faulting joint
class StallMonitor:
    def __init__(self, *, window_ticks: int = 20, min_travel_deg: float = 0.3, ratio: float = 0.2) -> None: ...
    def update(self, generated_deg: Joints, measured_deg: Joints) -> int | None: ...
class ToolSpeedMonitor:
    def __init__(self, limit_mm_s: float, *, ticks: int = 2) -> None: ...
    def update(self, xyz_mm: Sequence[float], timestamp_ms: int) -> float | None: ...  # the speed, when faulting
    @property
    def last_speed_mm_s(self) -> float: ...
class SettleDetector:
    def __init__(self, *, step_deg: float = 0.015, ticks: int = 7) -> None: ...
    def update(self, measured_deg: Joints, fresh: bool) -> bool: ...                   # settled
```

`Thresholds` refuses (`ValueError`) values outside the bounds of `motion.md` 16 and any
`guard_ceiling_deg` above 10.0.

Acceptance: (1) every formula and table of `motion.md` 7 to 10 with literal numbers, including the
four rows of the table in section 10 and the jog caps 14.9, 14.9, 18, 18, 18, 18; (2)
`apply_guard` returns a target inside the window and allowed by the limit rule for every input
(property test); `violated` is false exactly when the input already was; (3) `check_gate` returns
the first failing row, `hard` as classified, and `latched` only when `starting`; (4) the monitors
fault after exactly their tick counts, reset on a good tick, and skip non-positive time
differences; (5) no module imports anything outside the standard library.

## 4. T5.3 Paths, profile, rotation

```python
# backend/control/path.py
@dataclass(frozen=True, slots=True)
class JointPath:
    samples: tuple[Joints, ...]             # at least two
    @property
    def length(self) -> float: ...          # S = N - 1
    def at(self, s: float) -> Joints: ...   # motion.md 5.1; clamps s
@dataclass(frozen=True, slots=True)
class PathMetrics:
    dj_deg: Joints; d_deg: float; p_mm: float; c_deg: float
def path_metrics(path: JointPath, *, tool_travel_mm: Sequence[float]) -> PathMetrics: ...   # one travel per segment
@dataclass(frozen=True, slots=True)
class PathLimits:
    v_s: float; a_s: float; j_s: float; a_stop_s: float; j_stop_s: float
    v_lim_deg_s: Joints; tool_speed_mm_s: float
def path_limits(metrics: PathMetrics, *, speed_fraction: float, joint_caps_deg_s: Joints,
                tool_cap_mm_s: float | None, factor: float) -> PathLimits: ...    # None: tool term skipped (jog)
def jog_path(measured_deg: Joints, *, joint: int, direction: int, limits: JointLimits) -> JointPath | None: ...

# backend/control/profile.py
@dataclass(frozen=True, slots=True)
class ProfileState:
    s: float; v: float; a: float; finished: bool
class PathProfile:
    def __init__(self, length: float, limits: PathLimits, *, period_s: float = 0.030) -> None: ...
    def step(self) -> ProfileState: ...     # advance one period
    def begin_stop(self) -> None: ...       # idempotent
    def freeze(self) -> None: ...
    @property
    def stopping(self) -> bool: ...
    @property
    def error(self) -> str | None: ...      # set when Ruckig returned an error result; the profile is then frozen
def profile_duration_s(length: float, limits: PathLimits) -> float: ...

# backend/control/rotation.py   (pure Python; angles in degrees; a matrix is three row tuples)
Convention = Literal["xyz_fixed", "zyx_fixed"]
def euler_to_matrix(rx: float, ry: float, rz: float, convention: Convention) -> Matrix: ...
def matrix_to_euler(m: Matrix, convention: Convention) -> tuple[float, float, float]: ...   # motion.md 14.1
def axis_rotation(axis: Literal["x", "y", "z"], angle_deg: float) -> Matrix: ...
def multiply(a: Matrix, b: Matrix) -> Matrix: ...
def transpose(m: Matrix) -> Matrix: ...
def rotate(m: Matrix, v: Sequence[float]) -> tuple[float, float, float]: ...
def angle_between_deg(a: Matrix, b: Matrix) -> float: ...
def interpolate(a: Matrix, b: Matrix, fraction: float) -> Matrix: ...                       # a Exp(fraction Log(a^T b))
def euler_to_quaternion(rx: float, ry: float, rz: float, convention: Convention) -> tuple[float, float, float, float]: ...
def quaternion_distance(a: Sequence[float], b: Sequence[float]) -> float: ...               # preflight.md C13
```

Acceptance: (1) `path_limits` equals `motion.md` 5.3 for literal cases, including skipped terms and
`D < 1e-6`; (2) for random paths and caps (property test), simulating `PathProfile` to the end:
`s` never decreases and ends at `S` within 1e-6; per tick no joint moves more than
`v_lim * 0.030 * (1 + 1e-6)`; `v_lim[j] <= fraction * cap[j]`; the tool travel per tick is at most
`fraction * tool cap * 0.030`; (3) `begin_stop` at any tick: the profile finishes within
`v/a_stop + a_stop/j_stop + 2` periods and within the distance of `motion.md` 5.4 plus one tick of
travel, never exceeding the speed it had, and `step` afterwards returns the same `s` for ever;
(4) a Ruckig error cannot escape as an exception: `step` returns a frozen, finished state and
`PathProfile.error` is set; (5) `profile_duration_s` equals the simulated tick count times the
period within one period; (6) the rotation functions agree with `backend.sim.kinematics` (which the
tests may import) to 1e-9 for 10,000 random rotations in both conventions, and at gimbal lock
reproduce the same matrix; `interpolate` at 0 and 1 returns the ends and its steps are equal
angles.

## 5. T5.4 Motion ownership · T5.6 Planner and verifier

### 5.1 T5.4

```python
# backend/session/motions.py   (event-loop objects; standard library only)
MOTION_START_MAX_AGE_MS: Final = 150.0

def effective_ns(t_rx_ns: int, age_ms: float) -> int: ...      # the server-clock time the tab sent the message

class MotionRegistry:
    def begin(self, robot_id: str, motion_id: str, client_id: str, *, hold: bool) -> str | None: ...
        # None: registered. "motion_active": the robot has one. "bad_message": the id was used before
    def active(self, robot_id: str) -> tuple[str, str, bool] | None: ...     # motion id, owner, hold
    def owned_by(self, client_id: str) -> tuple[tuple[str, str], ...]: ...   # (robot id, motion id)
    def finish(self, robot_id: str, motion_id: str) -> None: ...
```

A `motion_start` is checked in this order, the first failure answering `refused`:
`bad_message` (malformed, or a reused id) · `not_lock_holder` · `not_synced` · `late` (age above
150 ms) · `motion_active` · for a plan, the token (`plan_void` with its reason) · admission by the
core. `motion_heartbeat` and `motion_stop` for a motion the sender does not own are ignored.

Acceptance: (1) the order above as a table test; (2) one motion per robot; an id is never accepted
twice in a server run; (3) `effective_ns` with constructed clocks, and a property test: heartbeats
delivered in a burst after a stall get effective times no later than their true send times;
(4) the registry never holds a finished motion.

### 5.2 T5.6

```python
# backend/control/planner.py
Pose6 = tuple[float, float, float, float, float, float]

class KinematicsFailure(Exception):
    kind: Literal["rejected", "error", "cancelled"]
class Kinematics(Protocol):                    # motion.md 13.1; each call is one dashboard job
    def fk(self, joints_deg: Joints, *, user: int, tool: int) -> Pose6: ...
    def ik(self, pose: Pose6, *, user: int, tool: int, seed_deg: Joints) -> Joints: ...

class PlanRefused(Exception):
    code: str                  # an api.md PlanRefusal code
    message: str
    sample_index: int | None
    joint: int | None          # 1 to 6
    pose: Pose6 | None

@dataclass(frozen=True, slots=True)
class PlanStart:               # from the view taken at admission
    joints_deg: Joints; pose: Pose6; user_index: int; tool_index: int
    user_frame: Pose6; tool_frame: Pose6
@dataclass(frozen=True, slots=True)
class PointTarget:             # a saved point (M6)
    joints_deg: Joints; pose: Pose6; user_index: int; tool_index: int
    user_frame: Pose6; tool_frame: Pose6
@dataclass(frozen=True, slots=True)
class PlannedPath:
    kind: Literal["cartesian_step", "goto_joint", "goto_linear"]
    run_mode: Literal["click", "hold"]
    path: JointPath
    metrics: PathMetrics
    start_joints_deg: Joints
    end_pose: Pose6
    user_index: int; tool_index: int
    tool_travel_mm: float; joint_travel_deg: Joints
    used_convention: Convention | None
    kinematics_calls: int; call_ms_median: float

class Planner:
    def __init__(self, *, limits: JointLimits, lever_mm: Joints, kinematics: Kinematics | None,
                 convention: Callable[[], Convention | None],
                 progress: Callable[[float], None] = ..., ) -> None: ...
    def plan_step(self, start: PlanStart, *, frame: str, axis: str, direction: int, step: float) -> PlannedPath: ...
    def plan_goto_joint(self, start: PlanStart, point: PointTarget) -> PlannedPath: ...
    def plan_goto_linear(self, start: PlanStart, point: PointTarget) -> PlannedPath: ...

# backend/control/orientation.py
class ConventionVerifier:
    def update(self, angles_deg: Sequence[float], quaternion_wxyz: Sequence[float]) -> None: ...
    @property
    def status(self) -> Literal["unavailable", "unverified", "verified", "contradicted"]: ...
    @property
    def convention(self) -> Convention | None: ...          # only when verified
    @property
    def discriminating_poses(self) -> Mapping[str, int]: ...
```

All three planner methods are built and tested now (decision); `plan_goto_*` are first reached
through the API in M6. `kinematics=None` is the mode of `motion.md` 17. The methods raise
`PlanRefused` and nothing else; a `KinematicsFailure` becomes the refusal of `motion.md` 13.1.

Acceptance, with a `Kinematics` built in the tests on `backend.sim.kinematics.ArmModel`:

1. Step paths: for each frame, axis, direction and size, the path's last sample, through the test's
   own forward kinematics, is the start pose moved by exactly the step (0.01 mm, 0.01 deg) in the
   named frame, and every intermediate sample lies on the straight line within 0.01 mm. With a
   tool frame and a user frame defined, "base" still means the robot base.
2. The number of segments, the spacing and each check K1 to K4 of `motion.md` 13.2, each refusal
   carrying its sample index, joint or pose; planning stops at the first failed call (the fake
   counts calls).
3. The self-check refuses `kinematics_mismatch` for a forward offset of 0.1 mm and for an inverse
   offset of 0.05 deg, and passes for half those.
4. Orientation: translation along base axes plans with the convention unverified; the other three
   step kinds and an orientation-changing line are refused `orientation_unverified`; with the
   convention verified they plan, in both conventions (the fake kinematics is switched).
5. Limits: a target beyond a soft limit is refused `joint_limit`; a path starting outside a soft
   limit and moving inward is planned (`PLAN.md` item 13).
6. Joint paths: evenly spaced, at most `JOINT_SAMPLE_DEG` per sample for the largest joint; with
   `kinematics=None` no call is made and tool travel is the lever-arm bound, which is never below
   the travel computed with kinematics for the same path (property test).
7. `PlannedPath` metrics equal `path_metrics`; `PATH_MAX_SAMPLES`, `LINE_MAX_ROTATION_DEG` and
   `PLAN_TIMEOUT_S` refuse as specified.
8. Verifier: every row of the two tables of `motion.md` 15; three poses in three buckets verify,
   three in one bucket do not; a fake reporting the other convention verifies that one; a zero
   quaternion gives `unavailable`; three consecutive mismatches after `verified` give
   `contradicted`, and it never returns to `verified`.

## 6. T5.7 Motion loop

```python
# backend/control/loop.py
class ServoSink(Protocol):                 # MotionClient satisfies it
    @property
    def is_connected(self) -> bool: ...
    def send(self, command: str) -> None: ...
    def drain(self) -> tuple[Reply, ...]: ...

@dataclass(frozen=True, slots=True)
class LoopSample:                          # built by the core from the newest view; a reference read
    packet_seq: int; t_rx_ns: int; timestamp_ms: int
    q_actual_deg: Joints; tool_xyz_mm: tuple[float, float, float]; tcp_speed_reported: tuple[float, ...]
    gate: GateInputs

@dataclass(frozen=True, slots=True)
class MotionRequest:
    motion_id: str
    kind: Literal["joint_jog", "cartesian_step", "goto_joint", "goto_linear"]
    owner_client_id: str
    hold: bool
    effective_ns: int
    speed_fraction: float
    joint_caps_deg_s: Joints               # jog caps for a jog; the joint cap six times otherwise
    tool_cap_mm_s: float                   # the configured cap
    jog: tuple[int, int] | None            # (joint index, direction) for a jog
    planned: PlannedPath | None            # for a plan

class LoopHost(Protocol):                  # implemented by the core; every method returns at once, no I/O
    def sample(self) -> LoopSample | None: ...
    def stream_status(self, motion_id: str | None, status: Literal["running", "stopping"] | None) -> None: ...
    def motion_ended(self, record: Mapping[str, Any]) -> None: ...          # the motion record of motion.md 18
    def fault(self, cause: str, detail: Mapping[str, Any]) -> None: ...     # sets the Stop latch

class MotionLoop:
    def __init__(self, sink: ServoSink, host: LoopHost, *, limits: JointLimits, thresholds: Thresholds,
                 heartbeat_timeout_ms: float = 300.0, settle_timeout_s: float = 1.0,
                 clock_ns: Callable[[], int] = time.perf_counter_ns,
                 profile_factory: Callable[[float, PathLimits], PathProfile] = PathProfile) -> None: ...
    # mailbox: callable from any thread, never blocks, takes effect at the next tick
    def start(self, request: MotionRequest) -> None: ...
    def heartbeat(self, motion_id: str, effective_ns: int) -> None: ...
    def end(self, motion_id: str | None, reason: str) -> None: ...          # planned stop; None: whatever is active
    def abort(self) -> None: ...                                            # nothing more is sent
    # the thread
    def tick(self, tick: Tick) -> None: ...                                 # exactly one tick of motion.md 4
    def run(self, ticker: PeriodicTicker, stop: threading.Event) -> None: ...   # tick(ticker.wait_next()) until stop
    def tick_ring(self) -> tuple[Mapping[str, Any], ...]: ...               # a copy; motion.md 18
    def statistics(self) -> Mapping[str, Any]: ...                          # loop interval statistics
```

`tick` is the whole behaviour and takes its time from `clock_ns`, so tests drive the loop with a
recording sink, a scripted host and a scripted clock, with no thread and no socket.

Acceptance (unit, with scripted parts):

1. The tick order of `motion.md` 4, the stream states, and "one period of profile per sending
   tick": with every second tick skipped, the targets are the same series, later.
2. Jog: targets start at the measured position, move one joint only, never exceed the jog cap per
   tick, and reach the soft limit and stop there (`arrived`).
3. Release (`end`) at any tick: a planned stop along the path, then the last target repeated until
   `SettleDetector` reports settled, then nothing more is sent; the record holds the section 16
   fields.
4. Watchdog: with no heartbeat after the start, the stop begins at the first tick more than 300 ms
   after `effective_ns`; a start already older than that sends nothing; heartbeats with old
   effective times extend nothing; a click motion needs none.
5. Gate: each hard row aborts with no send on that tick or later; the soft row gives
   `stale_feedback`, a stop guarded against the last fresh position, and an end at
   `settle_timeout_s`.
6. Guard: a scripted generator fault (a `profile_factory` whose profile jumps to the far end of a
   30 deg path in one tick) is clamped on the same tick and raises `guard_violation`; the sent
   target is never outside the window.
7. Monitors: a host whose measured position does not move gives `stalled` or `tracking_error`
   within 1.0 s at every speed fraction; one that drifts a still joint by 1.5 deg gives
   `tracking_error` within 3 ticks; scripted tool positions 1.3 times the cap give `tool_speed`
   after 2 ticks.
8. Faults from the sink: `ConnectionClosed` gives `motion_link_lost` and no further send; an error
   reply gives `servoj_rejected` and a planned stop; a clock jump of 0.2 s between ticks gives
   `loop_stalled` and a frozen profile.
9. After `abort`, or with no stream, `tick` sends nothing; `tick` never raises; no call in `tick`
   opens a file, logs through a handler or blocks (patched and asserted).
10. 10,000 ticks with a stream: median `tick` time under 1 ms on this machine, no growth of memory.

## 7. T5.10 Core integration · T5.11 API · T5.8 Characterisation tool

### 7.1 T5.10

```python
# backend/core/models.py       RobotModelSpec gains  lever_base_mm: Joints            (motion.md 2)
# backend/core/config.py       RobotConfig gains     straight_line_motion: bool = True
#                              EndEffectorConfig gains reach_mm: float = 200.0
# backend/core/snapshot.py
@dataclass(frozen=True, slots=True)
class MotionView:
    motion_id: str; kind: str; status: Literal["running", "stopping"]; owner_client_id: str
# backend/core/drivers.py      RobotUnit gains
    def plan(self, plan_id: str) -> Mapping[str, Any] | None: ...     # the api.md Plan as plain values; never blocks
# backend/core/calibration.py
def load_calibration(data_dir: Path, robot: RobotConfig) -> tuple[Thresholds, CalibratedTimes, str]: ...
    # the values in use, clamped to the bounds of motion.md 16, and their source ("provisional" or the file's record)
def write_calibration(data_dir: Path, document: Mapping[str, Any]) -> Path: ...   # called only by backend/tools/characterise.py
```

`Command.params` (M4 section 7.1 convention):

| Kind | `params` |
|---|---|
| `jog_start` | `motion_id`, `joint` (1 to 6), `direction`, `effective_ns`, `late` |
| `run_plan` | `motion_id`, `plan_id`, `effective_ns`, `late`, `plan_ok` |
| `motion_heartbeat` | `motion_id`, `effective_ns` |
| `motion_stop` | `motion_id`, `reason`: `released`, `connection_closed` or `lock_lost` |
| `plan_step` | `plan_id` (chosen by the caller, `secrets.token_urlsafe(24)`), `frame`, `axis`, `direction`, `step`, `client_id` |
| `halt` | — |

The core:

- starts `cr3-motion-<id>` and `cr3-plan-<id>` only when `jog`, `step` or `goto` is granted, manages
  the motion link (`motion.md` 3), and reports `jog` and `step` `implemented`;
- implements `LoopHost`; `fault` sets the latch through the `StopSequencer` and publishes the
  `stop` event; `ABORT_STREAM` calls `MotionLoop.abort`; a session reset calls `abort` and forgets
  every plan; `halt` and shutdown step 2 call `end(None, "halted")`;
- owns the plan records (`plans.py`): status `planning`, `ready`, `refused`, `running`, `done`,
  `void`; one `plan` event per status change, and one per 0.25 s of progress while planning; a
  ready plan turns `void` (`expired`) 60 s after it became ready, (`session_reset`) at a reset,
  (`used`) when its motion ended short of the end, (`other_action`) when the convention it used is
  withdrawn;
- provides the planner's `Kinematics` over `QUERY` jobs, one job per call, each with the 2.0 s
  timeout; watches for an alarm after a rejected `ik` (`motion.md` 13.1);
- runs the `ConventionVerifier` from the supervisor at 5 Hz;
- applies the calibration of `motion.md` 16 at start and publishes `ControlSettings`'
  `heartbeat_timeout_ms` from it;
- adds the diagnostics members of `motion.md` 18 and logs each motion record.

Acceptance (against the fake robot, through `RobotCore`):

1. Jog J1 to J6 in both directions at fractions 0.05, 0.25 and 1.0: the fake arm moves the right
   joint the right way; its measured joint speed never exceeds `fraction * jog_cap` by more than
   2 %; its tool speed never exceeds `fraction * 250 mm/s`; the others stay within 0.01 deg.
2. `motion_stop`: the arm is at rest within 0.6 s plus the profile's stop time; from release on,
   the joint's speed never changes sign and its angle never passes its final value by more than
   0.01 deg (no rebound); the final angle is within the stop distance of `motion.md` 5.4 plus
   `v * 0.15` of the angle at release.
3. Heartbeats stopped: the stop begins 300 to 360 ms after the last heartbeat's effective time,
   `end_reason` `heartbeat_lost`, no latch, and a later heartbeat does not restart it.
4. `stop` during a jog: latched at once, planned stop, `at_rest`, `STOP_LATCHED`; `jog_start` is
   refused until `clear_stop`. With `follower_ignores_stop_hold` (section 9) the escalation rungs
   fire at their times.
5. Every fault of `motion.md` 6, produced by its fault injection, ends the motion with `fault`,
   latches with that cause, and leaves the fake arm at rest; none leaves a thread dead or the loop
   unable to run the next motion after `clear_stop`.
6. A session reset mid-jog (link drop, alarm, external disable, E-stop): the fake robot receives
   no `ServoJ` after the tick that saw it; the motion ends; no latch is added for the reset itself.
7. Steps of 1, 5, 10 mm and 1, 5 deg, base and tool frames, both directions: the fake arm's tool
   ends displaced by the step within 0.05 mm and 0.02 deg in the named frame; every recorded pose
   on the way is within 0.2 mm of the straight line; the plan's `duration_s` is within 15 % of the
   time taken.
8. A step beyond reach is refused `no_solution` with both `IkFailureMode`s; with
   `ERROR_AND_ALARM` the state becomes `ERROR` and the `notice` `ik_failure_raises_alarm` is
   published; exactly one failing `InverseSolution` was sent.
9. A plan is void, and `run_plan` refused `plan_void`, after 60 s, after use, after the arm moved
   0.2 deg, after a session reset; a second `run_plan` of the same plan never starts.
10. `straight_line_motion: false`: no `PositiveSolution` or `InverseSolution` is ever received; a
    step is refused `kinematics_mismatch` with the message of `motion.md` 17; jog works.
11. Limits: `joint_limits_deg: null` refuses every motion command `limits_not_configured`; a jog
    at a soft limit is refused `at_limit`; a jog inward from outside a soft limit runs; no `ServoJ`
    ever names an angle beyond a soft limit that the previous one was inside.
12. Without `jog` and `step` in the grant: no motion thread, the motion port never connected, the
    commands refused `phase_locked`. The motion link is `off` until `enable` succeeds and closes at
    a session reset.
13. `ServoJ` text is exactly `protocol.md` 5 with `t=0.100,lookahead_time=50.0,gain=500.0`;
    intervals between sends in a 30 s jog: none above 45 ms, none below 15 ms, no skipped tick;
    both `servoj_reply` settings give the same motion and `motion_health.json` reports which.
14. Two robots jog at once, independently; Stop stops both.
15. The M2 control-thread rule holds for the motion thread (criterion 13 of T2.7).

### 7.2 T5.11 API

Implements the Phase 3 rows of `api.md` 4, the motion messages of 6.3, the `plan` and `motion`
events. `POST .../plans` with a `cartesian_step` chooses the plan id, submits `plan_step` and
answers `202` with status `planning`; a `goto_point` request still answers `501`. When a plan
becomes `ready` the handler issues its token (`TokenStore.issue(..., token=plan_id, lifetime 60 s)`)
bound as `session.md` 7. `motion_start` follows section 5.1; `motion_state` `started` or `refused`
answers it; `stopping` is sent when the snapshot's motion status first shows it; `ended` when the
`motion` event arrives. A control connection closing, or its client losing the lock, submits
`motion_stop` for each motion it owns before anything else is done with that connection.
`PUT .../config/joint-limits` validates as `core.md` 2.1 and saves.

Acceptance: (1) each route and message as `api.md`; exactly one `started` or `refused` per
`motion_start` and exactly one `ended` per started motion, in every test of 7.1 run through the
socket; (2) the refusal order of 5.1; (3) a heartbeat is passed to the core within 5 ms of receipt
with the event loop under a 30 Hz telemetry load; (4) closing the socket mid-jog ends the motion
with `connection_closed` and the arm stops; (5) with the event loop blocked for 1 s by a test
hook mid-jog, the arm stops by the watchdog and does not move again when the loop resumes;
(6) `openapi.json`, the generated types and `ErrorCode` contain `at_limit`, and
`export_schema --check` passes.

### 7.3 T5.8 Characterisation tool

`motion.md` 16. `report` needs no server and no robot and may run on any machine; `apply` follows
the refusals of the `phase` tool (`tools.md` 6) with the confirmation `{id} calibration`. Exit
codes as `tools.md` 1. Acceptance: (1) from a diagnostics zip made by the test (48 scripted jogs
on the fake robot with `follower_tau_factor` 1.0 and 2.0) the reported `tau` is the fake's time constant plus the
transport delay (between the time constant and the time constant plus 40 ms), the difference
between the two factors is within 10 % of the difference of the time constants (BOARD.md ruling
79), and the derived values follow the table, clamped; (2) incomplete coverage is
reported cell by cell and `apply` refuses it; (3) `apply` writes atomically with a backup, only
after the typed confirmation, never while a server holds the lock; (4) a server started
afterwards reports the calibration's source in `motion_health.json` and uses its values; a
corrupt or out-of-range file gives provisional values and an `error` notice.

## 8. T5.9 Jog panel

Built against `api.md`. `LiveStore` gains `startMotion(robotId, motion)` (returns the new motion
id; one message, never repeated), `motionHeartbeat`, `stopMotion`, and `onMotionState`.

| Element | `data-testid` | Behaviour |
|---|---|---|
| panel | `panel-jog` | shown when `jog` or `step` is implemented; disabled with the capability's message when not available |
| joint jog | `jog-jN-minus`, `jog-jN-plus` | `HoldButton`. Press: `motion_start` with a new id. While held: `motion_heartbeat` every `heartbeat_interval_ms` from the main thread. Release, for any reason of T3.0: one `motion_stop` with that reason. Disabled without the lock, while a motion or operation is active, and unless the state is `enabled_idle` |
| frame | `step-frame` | `SegmentedControl`: Base (default), Gripper |
| step sizes | `step-size-linear`, `step-size-angular` | 1, 5, 10 mm; 1, 5 deg |
| step buttons | `step-x-minus` ... `step-rz-plus` (12) | one click: `POST .../plans`; when that plan is `ready` within 2 s, one `motion_start` for it; otherwise the plan is deleted and the panel says to click again |
| plan result | `plan-status`, `plan-refusal` | status, duration and tool speed of the last plan; a refusal's `message`, `data-code` |
| motion | `motion-status` | `data-status`; the last `end_reason` in words |
| joint limits | `limits-jN-lower`, `limits-jN-upper`, `limits-save`, `limits-note` | shown when limits are not configured or on request; Save sends `PUT .../config/joint-limits`; "Takes effect when the dashboard is restarted." |

A `motion_state` `refused` or `ended` aborts the held button (`abort()`), so a refused jog never
starts later. Opening any dialog and losing the control connection abort it too. The panel never
sends a second `motion_start` for one press and never re-sends anything.

Acceptance: every element and rule above against a fake store, including one `motion_stop` per
press for each release reason; heartbeats stop within one interval of release; no key starts or
keeps a motion; T3.0 and M3/M4 tests still pass.

## 9. T5.5 Fake robot additions (tester)

### 9.1 The `ServoJ` follower

`FakeRobotConfig` gains `joint_limits_deg` (six pairs or `None` for the URDF limits; the
"controller's soft limits") and `servo_speed_limit_deg_s = 180.0`. `ServoJ` leaves
`unmodelled_commands`.

On each `ServoJ` on the motion port:

1. Parse six numbers, then `t`, `lookahead_time`, `gain`, each named or positional, each optional
   with the guide's default. Wrong count `-20000`; unparsable `-3000k`; outside `protocol.md` 5's
   range `-4000k`. Such a command changes nothing.
2. It is **ignored** (no change) unless: enabled, no alarm, enabled since the last `ClearError`,
   queue running, not dragging.
3. **Overspeed:** if for some joint `|target - position| / t > servo_speed_limit_deg_s`, controller
   alarm `48 + (joint - 1)` is raised and the arm stops where it is.
4. Otherwise the command becomes the servo target, with its `t`.
5. Reply: none with `servoj_reply` `NONE`; `0,{},<echo>;` with `OK` (also for ignored commands);
   error replies of step 1 are sent only with `OK`.

On every feedback tick with a servo target, per joint, with `dt` the feedback period and
`tau = follower_tau_factor * t`:

```
position += (target - position) * (1 - exp(-dt / tau))        speed = change / dt
```

A joint within 1e-4 deg of its target snaps to it with speed 0. A joint crossing a configured limit
stops at it and raises `64 + 2 * (joint - 1)` (upper) or one more (lower). The arm is "moving"
while any joint has not reached its target. `q_target_deg` in the packet is the servo target.
**When commands stop arriving the arm finishes its approach to the last target and is then at
rest**; nothing else is needed for it to stop. `ResetRobot`, `DisableRobot`, `EnableRobot`, an
alarm and `press_estop` discard the servo target (the arm stops where it is).

| Fault | Default | Effect |
|---|---|---|
| `servoj_reply` | `NONE` | `NONE` or `OK` |
| `servoj_error_after` | `None` | the n-th `ServoJ` since it was set, and every later one, is answered `-1,{},<echo>;` whatever `servoj_reply` says, and ignored |
| `follower_tau_factor` | `1.0` | scales the time constant |
| `follower_delay_s` | `0.0` | a command takes effect this long after it arrives |
| `follower_frozen` | `False` | commands are accepted and the arm does not move |
| `follower_ignores_stop_hold` | `False` | the arm keeps drifting at its last speed when the target stops changing, until `ResetRobot` or `DisableRobot` takes effect (for the escalation tests, with the M4 faults `reset_ignored` and `disable_ignored`) |
| `motion_no_read` | `False` | the motion port stops reading, so the client's send buffer fills |

`FakeRobotSnapshot` gains `servo_target_deg` (or `None`), `servoj_total` and `last_servoj_ns`.

### 9.2 Kinematics failure modes

Beyond the M1 faults (`ik_failure`, `ik_fail_always`, `ik_fail_after_calls`, `fk_offset_mm`,
`ik_joint_offset_deg`, `kinematics_delay_s`):

| Fault | Default | Effect |
|---|---|---|
| `fk_fail_always` | `False` | `PositiveSolution` answers `-1` |
| `ik_jump_after_calls`, `ik_jump_deg` | `None`, `20.0` | from the n-th `InverseSolution`, J4 of the result is shifted by `ik_jump_deg` (a configuration flip) |
| `ik_other_alarm` | `None` | with `ERROR_AND_ALARM`, raise this controller id instead of 17 (18 and 23 are also plausible) |
| `quaternion_offset_deg` | `0.0` | the reported quaternions are turned about the tool's z axis by this angle |

`FakeRobotConfig.euler_convention` and `quaternion_populated` already exist; both are used by the
verifier tests. Every fault is reachable through `set_fault` on the control line.

Acceptance: each rule and fault with raw sockets; a scripted ramp of targets at 30 ms gives a lag
of `tau * speed` within 5 %; the arm is at rest 1.0 s after the last command; M1 to M4 fake-robot
tests still pass.

## 10. T5.13 Tests

### 10.1 Files

| File | Proves |
|---|---|
| `unit/robot/test_motion_client.py` | T5.1 |
| `unit/safety/test_limits.py`, `test_gate.py`, `test_guard.py`, `test_speed.py`, `test_monitors.py` | T5.2 |
| `unit/control/test_path.py`, `test_profile.py`, `test_rotation.py` | T5.3 |
| `unit/control/test_planner.py`, `test_orientation.py` | T5.6 |
| `unit/control/test_loop.py` | T5.7 |
| `unit/session/test_motions.py` | T5.4 |
| `unit/core/test_lever_arms.py` | `lever_base_mm` recomputed from the URDF with `backend.sim.kinematics`; for 5,000 random poses the true distance from each joint axis to the flange is below it |
| `unit/core/test_calibration.py`, `unit/tools/test_characterise.py` | T5.8, and the loading rules |
| `unit/test_forbidden_commands.py`, `test_layering.py` | extended: `ServoJ` appears only in `backend/robot/wire.py`, `motion.py` and `backend/control/loop.py`; `MotionClient.send` has one caller; `ruckig` is imported only in `backend/control/profile.py`; the queue-move names appear nowhere |
| `integration/test_jog.py` **x2** | T5.10 criteria 1 to 4, 11 to 14 |
| `integration/test_steps.py` | T5.10 criteria 7 to 10 |
| `integration/test_ws_motion.py` **x2** | T5.11 |
| `integration/test_orientation_gate.py` | the verifier through the server: tool-frame steps refused, then allowed after the fake arm has been placed in three varied poses; `quaternion_offset_deg` mid-motion gives `orientation_check` |
| `integration/test_kill_server.py` | section 10.3 |
| `faults/test_motion_faults.py` | T5.10 criteria 5 and 6, one case per fault and per session-reset cause, each at three points of a motion: accelerating, cruising, stopping |
| `faults/test_feedback_during_motion.py` | `feedback_pause_s`, `feedback_delay_s`, `feedback_timestamp_frozen`, a dropped feedback connection, each mid-jog: stop, latch `stale_feedback` (or a session reset), arm at rest |
| `faults/test_web_stall.py` | T5.11 criterion 5 |
| `sim/` | section 9 |
| `e2e/` | section 10.5 |

### 10.2 Property tests for the invariants

Each is a Hypothesis test over generated inputs; the loop is driven through `MotionLoop.tick` with
a recording sink and a scripted host (random measured positions, freshness, gate inputs, heartbeat
times, end requests, clock jitter and skipped ticks).

| File | Invariant of `motion.md` 19 |
|---|---|
| `property/test_guard_invariant.py` | I1 and I2: for any generator output, measured position, previous target, limits and thresholds, every command the sink receives is inside the window and obeys the limit rule; and with the profile replaced by an adversarial one, still |
| `property/test_speed_invariant.py` | I3: for any path, caps and fraction, per-tick joint and tool travel stay inside the caps, also across a stop begun at any tick |
| `property/test_gate_invariant.py` | I4: for any script, no command is sent on or after a tick whose gate fails hard, in `IDLE`, or after `abort` |
| `property/test_anchor_invariant.py` | I5: the first command of every stream is within `START_TOL_DEG` of the measured position, for any history of earlier streams |
| `property/test_stop_invariant.py` | I6 and I7: after any stop cause `s` advances by at most the stop distance, never decreases and the state never returns to `RUNNING`; a held motion never sends a `RUNNING` tick more than timeout + one period after its newest effective heartbeat |
| `property/test_limit_recovery.py` | `PLAN.md` item 13: from any start, inside or outside the soft range, a jog toward the inside is accepted and its targets never increase the violation; a jog toward the outside from outside is refused |
| `property/test_plan_tokens.py` | I8: for any interleaving of plan, move, reset, expiry, take-over and redeem, a plan starts at most one motion and only from the position, epoch and client it was bound to |
| `property/test_no_queue_moves.py` | I9: for any command sequence through the core against a model fake, the multiset of command names sent on 29999 and 30003 contains none of `protocol.md` 4.6 (`PLAN.md` item 14) |
| `property/test_planner_properties.py` | every planned path's samples obey the limit rule, neighbouring samples obey the jump bound, and its limits keep every joint and the tool inside the caps when simulated |

### 10.3 The kill-the-server test (`PLAN.md` item 16)

The fake robot must outlive the server, so it runs **in the test process**; the server is a real
subprocess started without `--sim`, with a configuration naming the fake robot's ports on
`127.0.0.1`, a temporary data directory holding a phase-lock file written by the test with
`passed: 4` for that robot, and `CR3_ROBOT_LOCK_PATH` set to a temporary file.

1. Enable through the API; open `/ws/control`; start a J1+ jog at fraction 0.25; send heartbeats.
2. After 1.0 s of motion, kill the server process outright (`Process.kill()`: `SIGKILL`, or
   `TerminateProcess` on Windows). No shutdown code runs.
3. Assert on the fake robot: the last `ServoJ` arrived before the kill; no command of any kind
   arrives afterwards; the arm is at rest within 1.0 s; its final J1 is within the guard window of
   the last target; the other joints did not move; the arm is still enabled (the known limit of
   `PLAN.md` item 21).

Variants: at fraction 0.05 and 1.0; with the server suspended instead of killed (`SIGSTOP`, POSIX
only) for 2 s and then resumed: the arm stops, and on resume the motion does **not** continue
(`loop_stalled` or `heartbeat_lost`), no `ServoJ` jumps, and Stop is latched or the motion ended.

### 10.4 Robot checklist walked against the fake robot

The orchestrator walks the Phase 3 robot test of `PLAN.md` section 6 in a real browser with
`--sim`, and T5.12 writes it into `docs/robot-day.md` with every command the robot will receive
listed first: set the joint limits read in DobotStudio Pro and restart; at the lowest speed, jog
each joint both ways, release (no rebound), close the tab mid-jog, kill the server process mid-jog;
30 s of continuous jog; the 48-motion characterisation run of `motion.md` 16, `characterise
report`, then `apply`; steps in both frames against a ruler or the reported pose; a step beyond
reach (with the user's go-ahead, `PLAN.md` open question 5), recording whether an alarm was raised;
save diagnostics. Numeric gates read from the diagnostics: loop interval maximum at most 45 ms and
no skipped tick; measured tool speed never above 250 mm/s; `servoj_replies`; the lag and stop
distance table.

### 10.5 Browser tests (added to `tests/e2e/`)

| Id | Scenario | Expected |
|---|---|---|
| E30 | hold `jog-j1-plus` 1 s, release | J1 rose and stopped; one `motion_start`, about ten heartbeats, one `motion_stop` on the socket |
| E31 | while holding: tab hidden; window blur; pointer capture lost; a dialog opened; the control socket aborted | each stops the arm within 0.7 s with one `motion_stop` (or the server's `connection_closed`); nothing restarts on return |
| E32 | hold until the soft limit | `motion-status` `arrived`; the button then refuses with `at_limit` |
| E33 | step +X 10 mm, base | `tcp-x` rose by 10.00 +/- 0.05; one plan, one motion |
| E34 | step in the gripper frame before and after the verifier has seen three poses | refused with the orientation message, then performed |
| E35 | step beyond reach | `plan-refusal` `data-code="no_solution"`; no motion |
| E36 | Stop while jogging | arm at rest, `stop_latched`, jog buttons disabled until Clear Stop |
| E37 | second tab | its jog buttons are disabled; its Stop stops the first tab's jog |
| E38 | 4x CPU throttling, hold a jog 10 s with plots and the 3D view visible | no `heartbeat_lost`; heartbeat gaps at most 250 ms |
| E39 | keys | no key starts, keeps or stops a motion; Space and Enter on a focused jog button do nothing |
| E40 | `slow`: jog back and forth for 10 minutes | no fault, no memory growth above 20 MB, loop interval maximum at most 45 ms |

## 11. Definition of done

The commands of M4 section 11. Milestone 5 is done when: every criterion above is met and has a
test; every invariant of `motion.md` 19 has its property test; the suite, the kill test and the
browser tests pass here and in CI on Windows and Linux (the `SIGSTOP` variant on Linux only), with
one and two fake robots; the walk of 10.4 is complete; the reviewer's findings are resolved. On a
real robot the server refuses every motion command until `phase pass 2` has been typed at the PC
and the joint limits are in `config.yaml`.

## 12. Changes to existing specifications

- `api.md` 2: `ErrorCode` gains `at_limit` (HTTP 409, "the joint is at its limit in that
  direction", `details`: `joint`). No other model, route or message changes.
- `core.md` 2.1: two optional config keys (`motion.md` 2). `core.md` 2.2: `lever_base_mm`.
  `core.md` 5: `MotionView` fields as in 7.1. `core.md` 12: the diagnostics members of
  `motion.md` 18. `RobotUnit` gains `plan`.
- `tools.md`: a sixth tool, `characterise`, with wrappers.
- `fake-robot.md` 7: the follower is specified by section 9 here.
- `session.md` 6: the heartbeat timeout comes from the calibration when one is applied.
