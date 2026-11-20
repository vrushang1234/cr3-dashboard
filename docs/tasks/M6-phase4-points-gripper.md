# Milestone 6 — Phase 4: points, go-to, drag mode, gripper

Saved points; hold-to-run go-to by joint and by linear path; the drag-mode toggle; the DH gripper
and its simulator. With it the dashboard covers a normal work session without DobotStudio Pro
after the mode switch. Tag when the gate is green: `phase-4`.

**This file was rewritten (T6.0b) after Phase 3 was built.** It is written against the product at
commit 1fab81e and the rulings of `docs/tasks/BOARD.md` up to 117 (ruling 117 accepted this
revision with three changes, which are worked in). Where it names a ruling, the ruling is
unchanged. The package numbers of the earlier version of this file are no longer used.

Specifications: `gripper.md` (all of it: the gripper and drag mode), `motion.md` 6, 7, 12, 13, 14
and 18 (go-to as a stream of the existing loop) and 16 (the calibration bound to its setup),
`core.md` 3, 4.4, 5, 6.2, 7 and 9 (commands
`plan_goto`, `save_point`, `drag_*`, `gripper_*`; storage), `session.md` 5, 7, 9 and 10.1,
`api.md` 4 to 8, `protocol.md` 4.3, 4.4 and 10, `fake-robot.md` 9, `tools.md` 12. Where documents
seem to disagree, stop and report it. Where a document and the code on `main` disagree about
something built before M6, the code and the latest ruling win; report the disagreement.

**What M6 must never do:**

- move the arm by any path but the M5 stream: no new sender of `ServoJ`, no queue move, no change
  to the loop, the guard, the monitors or the fence to make a go-to pass;
- start a motion from a key, or without a pointer held on `goto-run` (ruling 48);
- send any Modbus command to a robot before the operator has pressed Connect gripper in this
  server run, or create a Modbus master again by itself after a lost link or a failure (ruling
  117(a));
- write any gripper register but 256 (with 1), 257 and 259; send a gripper write from Stop, `halt`,
  disable, the idle timer or shutdown; start a Modbus exchange during a stream or a Stop sequence;
- put `StartDrag`, `StopDrag` or a Modbus command on the allow-list of a robot whose grant lacks
  `drag` or `gripper`, or weaken the phase lock in any other way;
- describe the software Stop, the limits, the speed caps, hold-to-run or the drag rules as a safety
  function. The physical E-stop is the safety device.

## 1. Work packages

**safety-critical**: anything that starts arm motion, changes the robot's state, or runs at exit.
**standard**: the rest. Packages in one wave share no file. **`backend/core/robot_core.py` is
edited by one package per wave** (T6.8, then T6.9, then T6.11), and each of them only wires in
behaviour that lives in another module.

| Task | Owner | Difficulty | Wave | Files (nobody else edits these in that wave) | Needs |
|---|---|---|---|---|---|
| T6.1 Wire and client: drag and Modbus commands; the gripper's register rules | implementer | standard | A | `backend/robot/wire.py`, `dashboard.py` (additions), `backend/robot/dh_ag145.py` (new) | section 3 |
| T6.2 Points store | implementer | standard | A | `backend/core/points.py` (new) | section 4 |
| T6.3 API models, one new route, schema | implementer | standard | A | `backend/api/models.py`, `backend/api/schema.py`, `backend/api/openapi.json`, `frontend/src/api/generated/**` (regenerated), `frontend/tests/unit/live/fixtures.ts` (only what the new types require) | section 5 |
| T6.4a Fake robot: drag mode and Modbus masters | tester | standard | A | `backend/sim/**` | section 12 |
| T6.5 Drag rules: operations, `DragSupervisor`, state derivation and the command `gripper_connect`, external-control rows, gate | implementer | safety-critical | A | `backend/core/operations.py`, `backend/core/drag.py` (new), `backend/core/state_machine.py`, `backend/core/external.py`, `backend/core/capabilities.py`, `backend/safety/gate.py` | section 6 |
| T6.6 `check_path` tool | implementer | standard | A | `backend/tools/check_path.py` (new), `scripts/check_path.bat`, `scripts/check_path.sh` | `tools.md` 12 |
| T6.8 Core I: `save_point` and go-to plans | implementer | safety-critical | A | `backend/core/robot_core.py`, `backend/core/plans.py` | section 8.1 |
| T6.19 Calibration bound to the payload and the tool reach | implementer | safety-critical | A | `backend/core/calibration.py`, `backend/tools/characterise.py` | section 8.4; `motion.md` 16 |
| T6.4b Fake robot: the gripper simulator | tester | standard | B | `backend/sim/**` | T6.4a, section 12 |
| T6.7 End-effector manager and driver | implementer | safety-critical | B | `backend/core/end_effector.py` (new), `backend/core/drivers.py`, `backend/core/config.py`, `backend/core/snapshot.py`, `backend/api/routes_views.py` (the end-effector mapping only) | T6.1, section 7 |
| T6.9 Core II: drag mode | implementer | safety-critical | B | `backend/core/robot_core.py` | T6.1, T6.5, T6.8, section 8.2 |
| T6.10 API I: points and go-to plans | implementer | standard | B | `backend/api/routes_points.py` (new), `routes_motion.py`, `ws_control.py`, `app.py` | T6.2, T6.3, T6.8, section 9.1 |
| T6.13 Points panel, go-to and the drag toggle | implementer | standard | B | `frontend/src/panels/points/**` (new), `frontend/src/panels/jog/access.ts`, `frontend/src/panels/control/text.ts`, `frontend/src/app/**`, their unit tests | T6.3, section 10 |
| T6.11 Core III: the gripper | implementer | safety-critical | C | `backend/core/robot_core.py`, `backend/core/diagnostics.py`, `backend/core/registry.py`, `backend/core/snapshot.py` (removes `EndEffectorView.age_ms`) | T6.7, T6.9, section 8.3 |
| T6.12 API II and session: drag routes, confirmations, the lock-free rule, Take Over refused in drag mode | implementer | safety-critical | C | `backend/api/routes_control.py`, `ws_control.py`, `app.py`, `backend/session/control_lock.py` | T6.9, T6.10, section 9.2; `session.md` 5 |
| T6.14 Gripper panel and Simulator additions | implementer | standard | C | `frontend/src/panels/gripper/**` (new), `frontend/src/panels/simulator/**`, `frontend/src/app/**`, their unit tests | T6.3, T6.13, section 11 |
| T6.15 API III: end-effector routes, Connect gripper included | implementer | standard | D | `backend/api/routes_end_effector.py` (new), `app.py` | T6.11, T6.12, section 9.3 |
| T6.16 Shutdown steps 3 and 5 | implementer | safety-critical | D | `backend/api/runtime.py` | T6.9, T6.11, section 9.4 |
| T6.17 Guides and robot-day Phase 4 | implementer | standard | D | `docs/operator-guide.md`, `docs/troubleshooting.md`, the Phase 4 section of `docs/robot-day.md` | sections 2, 8.4 (the bench PC's calibration) and 14; the tester changes `tests/unit/test_robot_day_structure.py` in the same merge (section 13.1) |
| T6.18 Tests | tester | safety-critical for `property/`, `faults/` and everything named in section 13.1; standard otherwise | A–D | `tests/**` | this file to write; merged packages to run |

T6.12 is graded safety-critical because it changes who may take control of a robot
(`control_lock.py`); the other API packages are standard, as T4.8 and T5.11 were. T6.19 is graded
safety-critical because it decides which thresholds the guard and the monitors use. No two
packages of wave A share a file: `calibration.py` and `characterise.py` belong to T6.19 alone.

The M2, M4 and M5 rules stand. Sizes: each package is a few hundred lines of product code. What
goes into `robot_core.py`: T6.8 about 150 lines (one admission function each for `plan_goto` and
`save_point`, the planning thread's second branch, one field in the motion record); T6.9 about 250
(the two admissions, the call of `DragSupervisor` in the supervisor, the settle window after drag,
the Stop inputs, the allow-lists); T6.11 about 200 (the register link, the manager's thread, four
admissions, `gripper_connect` included, the view and the guard facts). If a package finds it needs more than twice that in
`robot_core.py`, it stops and reports.

`Joints` and `Pose6` are `tuple[float, float, float, float, float, float]`; joint indices in Python
are 0 to 5, in the API 1 to 6.

## 2. Every way Phase 4 ends, refuses or faults

Each row names its code, what causes it, what it latches and the words the page shows. The page
takes the words from its own tables; tests compare the tables' keys with the server's names
(section 13). Nothing in this table is new for a go-to motion itself: a go-to is a stream, and
every end reason and fault of `motion.md` 6 applies to it unchanged, with the same latch kinds
(rulings 73 to 78, 83 to 86, 114).

| Where | Code | Cause | Latch | Words on the page |
|---|---|---|---|---|
| go-to, `end_reason` | `released`, `arrived`, `heartbeat_lost`, `connection_closed`, `lock_lost`, `halted`, `stop`, `fault` | `motion.md` 6 | as there | `END_REASON_WORDS` (existing) |
| plan refusal (`PlanRefusal.code`) | `frames_changed` | the active user or tool frame is not the one the point was taught in | none | the server's `message`; `data-code` |
| plan refusal | `joint_limit` | the point, or a sample of the path, is outside the soft limits (a point saved beyond a limit can be saved, shown and re-taught, never moved to) | none | the same |
| plan refusal | `orientation_unverified`, `kinematics_mismatch`, `no_solution`, `singularity`, `controller_error`, `cancelled` | `motion.md` 13, 14, 17 | none | the same |
| `plan_void` at `motion_start` (`details.reason`) | `point_changed` | the point was renamed, re-taught or deleted after the plan was made | none | "the point was changed after this path was checked" |
| `plan_void` | `frames_changed` | the active frames changed after the plan was made | none | "the robot's active user or tool frame changed" |
| `plan_void` | `arm_moved`, `tool_changed`, `expired`, `session_reset`, `used`, `other_client`, `other_action`, `unknown` | `session.md` 7 | none | `VOID_REASON_WORDS` (new table, section 10) |
| Stop cause | `drag_speed` | drag rule 1 (`gripper.md` 11.3) | Stop, planned-stop rung: `StopDrag()` first | "the arm was moved by hand faster than drag mode allows" |
| Stop cause | `drag_stop_failed` | a `drag_stop` did not turn drag mode off | Stop, planned-stop rung | "drag mode did not turn off when the dashboard asked" |
| `take_over` refusal | `state_refused` | the robot is in drag mode, ours or not (ruling 117(b)) | none; nothing is sent | the server's message: "drag mode is on: end it in the tab that has control, or press Stop" |
| Stop cause | `not_settled` (existing) | the arm still moves `SETTLE_TIMEOUT_S` after drag mode ended | Stop, fault latch | existing words |
| gate failure detail | `drag` under cause `gate_failed` | feedback shows drag mode during a stream (R10) | Stop, fault latch | existing words of `gate_failed` |
| notice | `drag_ended_limit`, `drag_ended_unattended`, `drag_ended_session` | drag rules 2 to 4 | none | the notice's message (`gripper.md` 11.3) |
| `drag_start` refusal | `confirmation_void`, `not_at_rest`, `limits_not_configured`, `at_limit`, `state_refused`, `busy`, `phase_locked` | `gripper.md` 11.1; `core.md` 7.3 | none | `codeWords` (extended) |
| operation failure (`drag_start`, `drag_stop`) | `timeout`, `rejected`, `link_lost`, `alarm`, `stopped`, `busy` | `core.md` 7.4 | a failed `drag_stop`: `drag_stop_failed`; else none | `codeWords` (existing) |
| `end_effector` event `comms_failed` (`reason`) | `no_master`, `no_answer`, `rejected`, `timeout`, `write_not_verified`, `connect_timeout` | `gripper.md` 3, 4, 6 | none on the arm; gripper commands are refused `end_effector_down`; nothing is tried again until Connect gripper is pressed | `GRIPPER_COMMS_WORDS` (new) |
| `end_effector` event `disconnected` (`reason`) | `link_lost`, `powered_off` | the dashboard link was lost, or the arm was powered off, while the gripper was connected (`gripper.md` 3) | none; `comms` `not_connected` | `GRIPPER_COMMS_WORDS` |
| `gripper_connect` refusal | `no_end_effector`, `state_refused` (any state but `disabled` and `enabled_unclaimed`; also: Stop is set), `busy` (an operation is pending, or a connect or a home is in progress), `phase_locked`, `not_lock_holder` | `gripper.md` 3; `core.md` 7.3 | none | `codeWords` |
| notice at start | `calibration_unusable` (existing code) | the applied calibration was measured with another payload or tool reach than the configuration's, or was made before calibrations recorded them (ruling 117(c)) | none; the provisional values are in use | the notice's message |
| `end_effector` event `home_failed` (`reason`) | `direction_not_open`, `rejected`, `not_started`, `timeout`, `no_end`, `direction_mismatch`, `comms` | `gripper.md` 7; `comms`: the gripper stopped answering during the home | none; `homed` stays false | `HOME_FAILED_WORDS` (new) |
| gripper command refusal | `no_end_effector`, `end_effector_down`, `not_homed`, `busy` (a home or a connect is in progress), `state_refused` (also: Stop is set), `confirmation_void`, `not_at_rest` | `core.md` 7.3 | none | `codeWords` (extended) |
| point routes | `not_found`; `invalid_request` (`fields`: `name` with problem `empty`, `too_long`, `control_character` or `taken`; `points` with problem `too_many`); `storage_error`; `feedback_not_fresh`, `not_at_rest`, `state_refused` | section 4, 9.1 | none | the server's `message` |

A Modbus error is always one of the `comms_failed` reasons. A gripper failure never latches Stop
and never changes the arm's state; the one way it reaches the arm is a timeout, which costs the
dashboard link (`gripper.md` 4).

## 3. T6.1 Wire, client and register rules

```python
# backend/robot/wire.py  (additions)
def start_drag_command() -> str: ...                 # "StartDrag()"
def stop_drag_command() -> str: ...                  # "StopDrag()"
def modbus_create_command(slave_id: int) -> str: ... # "ModbusCreate(127.0.0.1,60000,1,1)"; slave 1 to 247
def modbus_close_command(index: int) -> str: ...     # "ModbusClose(0)"; index 0 to 4
def get_hold_regs_command(index: int, address: int, count: int) -> str: ...            # "GetHoldRegs(0,512,3,U16)"; count 1 to 4; address 0 to 65535
def set_hold_regs_command(index: int, address: int, values: Sequence[int]) -> str: ... # "SetHoldRegs(0,259,1,{500},U16)"; 1 to 4 values, each 0 to 65535
def parse_integers(body: str, count: int) -> tuple[int, ...]: ...                      # MalformedReply unless exactly `count` integers

# backend/robot/dashboard.py  (additions to ControlDashboard; DRAG_COMMANDS and MODBUS_COMMANDS exist)
    def start_drag(self) -> None: ...
    def stop_drag(self) -> None: ...
    def modbus_create(self, slave_id: int) -> int: ...          # the index; MalformedReply unless 0 to 4
    def modbus_close(self, index: int) -> None: ...
    def get_hold_regs(self, index: int, address: int, count: int) -> tuple[int, ...]: ...
    def set_hold_regs(self, index: int, address: int, values: Sequence[int]) -> None: ...

# backend/robot/dh_ag145.py   (pure; standard library only)
REG_INITIALISE: Final = 256;  REG_FORCE: Final = 257;       REG_POSITION: Final = 259
REG_INIT_STATE: Final = 512;  REG_GRIP_STATE: Final = 513;  REG_ACTUAL_POSITION: Final = 514
REG_INIT_DIRECTION: Final = 769
READABLE: Final[frozenset[int]]                      # {256, 257, 259, 512, 513, 514, 769}
WRITABLE: Final[Mapping[int, range]]                 # 256: range(1, 2); 257: range(20, 101); 259: range(0, 1001)
GRASP_NAMES: Final = ("moving", "at_target", "holding", "dropped")      # register 513 values 0 to 3

@dataclass(frozen=True, slots=True)
class GripperStatus:
    initialised: bool
    grasp: Literal["moving", "at_target", "holding", "dropped"]
    opening_permille: int
    register_position: int

def opening_to_register(opening_permille: int, *, open_at_1000: bool) -> int: ...
def register_to_opening(register: int, *, open_at_1000: bool) -> int: ...
def check_read(address: int, count: int) -> None: ...           # ValueError unless every register read is in READABLE
def check_write(address: int, value: int) -> None: ...          # ValueError unless WRITABLE allows it
def decode_status(values: Sequence[int], *, open_at_1000: bool) -> GripperStatus: ...   # the three values of 512..514; ValueError out of range
def direction_finding(register_position: int, *, end_band: int = 50
                      ) -> Literal["open_at_1000", "open_at_0", "no_end"]: ...          # gripper.md 7, after a home that opens
```

The two conversion functions are the only place that knows which way the register runs; a test
scans the code for any other use of `open_at_1000`. The builders add no optional argument beyond
what is shown: `ModbusCreate` always has `isRTU` 1, the register commands always `U16` (vendor:
both are optional parameters; this project always sends them).

Acceptance:

1. Each builder's exact text, and `ValueError` for every argument outside its range, a boolean, a
   float or a non-finite number.
2. The six dashboard methods use the 1.0 s Modbus timeout (2.0 s for the two drag commands) and
   the M1 echo and ErrorID rules; `modbus_create` raises `MalformedReply` for a body that is not
   one integer from 0 to 4; a client built without the command set refuses each with
   `CommandNotAllowed` and writes nothing.
3. `check_write` refuses every address but the three and every value outside its range, including
   165 for register 256 and anything for 768 to 773, 1024, 1026 and 1029 to 1040; `check_read`
   refuses every register outside `READABLE`.
4. The conversion round-trips for both settings and refuses values outside 0 to 1000;
   `decode_status` for every valid value and for each out-of-range value; `direction_finding` at
   0, 50, 51, 949, 950 and 1000.
5. `backend/robot` still imports only the standard library.

## 4. T6.2 Points store

Two files, format version 1, written through `core.md` 9 (atomic, with a backup): `data/points.json`
for real robots and `data/sim/points.json` for simulated robots (decision, after ruling 94(b): a
position taught on the simulator must never be offered for the real arm).

```json
{"format_version": 1,
 "points": [
   {"point_id": "6f1c0f0e-...", "robot_id": "cr3", "host": "192.168.5.11", "name": "above the tray",
    "revision": 3,
    "joints_deg": [106.0751, 2.8792, 68.3261, 16.6514, -96.5459, 78.7070],
    "pose": [209.4410, -304.9003, 382.4431, -172.8071, 0.7216, 117.3231],
    "user_index": 0, "tool_index": 0,
    "user_frame": [0, 0, 0, 0, 0, 0], "tool_frame": [0, 0, 0, 0, 0, 0],
    "created_utc": "2026-11-20T17:05:00Z", "updated_utc": "2026-11-21T09:12:00Z"}
 ]}
```

Numbers are stored as the controller reported them, unrounded.

```python
# backend/core/points.py
MAX_POINTS_PER_ROBOT: Final = 500
POINT_NAME_MAX: Final = 40

@dataclass(frozen=True, slots=True)
class PointCapture:                      # what save_point returns in CommandResult.data, as a record
    joints_deg: Joints; pose: Pose6; user_index: int; tool_index: int
    user_frame: Pose6; tool_frame: Pose6
@dataclass(frozen=True, slots=True)
class StoredPoint:                       # the fields of the JSON above
    ...
class PointError(CoreError):
    code: Literal["not_found", "name_invalid", "name_taken", "too_many"]
    problem: str                         # for name_invalid: "empty", "too_long", "control_character"

def points_path(data_dir: Path, *, simulated: bool) -> Path: ...
def check_name(name: str) -> str: ...    # the stripped name; PointError("name_invalid", ...) otherwise
def capture_from(data: Mapping[str, Any]) -> PointCapture: ...   # from CommandResult.data; ValueError if malformed

class PointStore:                        # one per file; thread-safe
    def __init__(self, path: Path, *, events: EventBus) -> None: ...       # loads by the rules of core.md 9
    def list(self, robot_id: str, host: str) -> tuple[StoredPoint, ...]: ...   # in order of creation
    def get(self, robot_id: str, host: str, point_id: str) -> StoredPoint: ...
    def create(self, robot_id: str, host: str, name: str, capture: PointCapture) -> StoredPoint: ...
    def update(self, robot_id: str, host: str, point_id: str, *, name: str | None = None,
               capture: PointCapture | None = None) -> StoredPoint: ...    # revision + 1
    def delete(self, robot_id: str, host: str, point_id: str) -> None: ...
def frames_match(point: StoredPoint, *, user_index: int, tool_index: int,
                 user_frame: Sequence[float], tool_frame: Sequence[float]) -> bool: ...   # FRAME_TOL of motion.md 2
```

- A name is 1 to 40 characters after stripping, with no control characters, unique per robot
  ignoring case. `point_id` is a UUID version 4. `revision` starts at 1 and rises by one at every
  change, a rename included.
- **A point belongs to a robot id at a host**, as a phase-lock record does (`session.md` 8.1):
  pointing an id at another address shows none of the old points. Points that match no configured
  robot are kept in the file untouched.
- `list` and `get` read memory only and may be called from the event loop. `create`, `update` and
  `delete` write the file and are called from worker threads of the web layer only. Each of the
  three publishes its own `point` event (`saved`, `updated`, `deleted`) after the file is written;
  the web layer does not publish it again (as the recorder does, rulings on M2).
- API mapping: `not_found` is `404 not_found`; the other three are `422 invalid_request` with
  `fields` as in section 2.

Acceptance:

1. Create, rename, re-teach, delete with revisions and timestamps; every write leaves a valid file
   and a backup; a failed write leaves the previous file, changes nothing in memory, publishes no
   event and raises `StorageError`.
2. The name rules, each problem; `too_many` at 501.
3. A corrupt file is set aside and the newest valid backup loaded, with the warning of `core.md`
   9; a newer `format_version` is refused and never overwritten.
4. Two threads creating points at once lose none and never produce two points of one name.
5. `frames_match` at the tolerance (0.4 times and 2 times `FRAME_TOL`, ruling 52).
6. A point of another host or another robot id is never listed, never changed and still in the
   file after every operation; the two paths of `points_path` differ.

## 5. T6.3 API models and schema

One route is added, `POST /api/v1/robots/{id}/end-effector/connect` (phase 4, lock, no body,
`202 Accepted`; ruling 117(a)); it is declared in `backend/api/schema.py` like the other Phase 4
routes and answers `501` until T6.15 implements it. No WebSocket message is added. These fields
are added (`api.md` 5 and 7 show the models in full); the schema and the generated types are
regenerated in the same package. Every
new field has a default (null; false for `homing`), so that the packages of one wave can be merged
in any order:

| Model | Addition |
|---|---|
| `EndEffectorState` | `reason` (one of the eight `COMMS_REASONS` of section 7, or null); `homing: bool`; `connecting: bool` |
| `EndEffectorEventData` | `reason: str \| None` (for `comms_failed`, `disconnected` and `home_failed`); `what` gains `connecting` and `disconnected` |
| `Point` | `inside_limits: bool \| None` (every joint of the point is inside the soft range now configured; null without configured limits) |
| `OperationEventData.origin` | the value `server` (a `drag_stop` of a drag rule) |
| `MotionEventData` | `arrival_error_deg: float \| None` (section 8.1) |

Acceptance: (1) `export_schema --check` and `npm run gen:api -- --check` pass after regeneration;
(2) every request model of Phase 4 (`PointCreate`, `PointUpdate`, `GotoPointRequest`, `Confirmed`,
`GripperMove`, `GripperForce`) refuses, by the strict rules of `api.md` 1 (rulings 97, 103(d)), a
string or boolean for a number, a fraction for an integer, an unknown field, `NaN` and `Infinity`;
(3) the frontend's type check and unit tests pass with the regenerated types.

## 6. T6.5 Drag rules

```python
# backend/core/operations.py   (the two kinds leave _BUILT_LATER)
#   drag_start: begin sends "StartDrag"; succeeds when it was answered and fresh feedback shows
#               drag_status == 1; an alarm fails it with "alarm" (as power_on and enable); 3 s.
#   drag_stop:  begin sends "StopDrag"; succeeds when it was answered and fresh feedback shows
#               drag_status == 0; 3 s.

# backend/core/drag.py    (pure: no clock, no I/O; one owner, the core's state lock)
DRAG_SPEED_LIMIT_FACTOR: Final = 1.20
DRAG_SPEED_SPAN_MS: Final = 40
DRAG_SPEED_EVALUATIONS: Final = 2
DRAG_UNATTENDED_S: Final = 10.0
DRAG_STOP_CAUSES: Final = ("drag_speed", "drag_stop_failed")
DRAG_END_REASONS: Final = ("limit", "unattended", "session", "shutdown")
DRAG_NOTICE_CODES: Final = ("drag_ended_limit", "drag_ended_unattended", "drag_ended_session")

@dataclass(frozen=True, slots=True)
class DragFacts:
    now_ns: int
    fresh: bool                      # the newest view is fresh and the feedback link is up
    drag_status: int                 # of the newest view, fresh or not
    alarm: bool                      # error_status == 1 or robot_mode == 9 on the newest view
    links_up: bool                   # the dashboard and the feedback link are up
    session_enabled: bool
    drag_stop_pending: bool          # a drag_stop operation is pending
    tool_xyz_mm: tuple[float, float, float]
    timestamp_ms: int                # the controller's, of the newest view
    limit_joint: int | None          # 1 to 6: the lowest joint at or beyond a soft limit; None: none
    unattended_s: float              # since the last attendance touch
    tool_speed_cap_mm_s: float

@dataclass(frozen=True, slots=True)
class DragDecision:
    ours: bool                                                  # drag_ours after this update
    ended: bool                                                 # drag mode of ours ended on this update
    end: Literal["limit", "unattended", "session"] | None       # submit drag_stop with origin server
    latch: Literal["drag_speed"] | None
    joint: int | None                                           # with "limit"
    speed_mm_s: float | None                                    # with "drag_speed"

class DragSupervisor:
    @property
    def ours(self) -> bool: ...
    def started(self) -> None: ...                              # a drag_start was accepted
    def start_failed(self, drag_status: int | None) -> None: ...   # ours stays true only if drag_status == 1
    def update(self, facts: DragFacts) -> DragDecision: ...     # every supervisor cycle
```

Rules of `update`, in this order (`gripper.md` 11.1 and 11.3):

1. `alarm`: `ours` false.
2. `fresh` and `drag_status == 0` after `drag_status == 1` had been seen since `started`: `ours`
   false, `ended` true. Before `drag_status == 1` has been seen nothing ends (the start is still
   pending).
3. While `ours`, drag mode has been seen on, and `drag_stop_pending` is false, the first that
   applies: the speed rule (`latch`); `limit_joint` is not None (`end` `limit`);
   `unattended_s >= DRAG_UNATTENDED_S` (`end` `unattended`); `links_up` and not `session_enabled`
   (`end` `session`). The speed rule uses fresh views only and forgets its count when a view is not
   fresh.

```python
# backend/core/state_machine.py
#   StateInputs gains  drag_status: int = 0
#   D10 becomes: mode == 6 or drag_status == 1  ->  DRAG if drag_ours else EXTERNAL_CONTROL (drag_started_elsewhere)
#   the guards of drag_start become (G3, G12); G12: limits configured, else "limits_not_configured"
#   a twenty-fourth command, CommandKind.GRIPPER_CONNECT = "gripper_connect": capability gripper, phase 4;
#     allowed (g) in DISABLED and ENABLED_UNCLAIMED only; guard G13: has_end_effector, else "no_end_effector";
#     refused "state_refused" while the Stop latch is set, like the other gripper commands; busy-checked
#   state_message: the derived reason drag_started_elsewhere gets the text of core.md 7.6
# backend/core/external.py
#   while ExternalFacts.drag_ours is true the rows disabled_elsewhere, speed_ratio_changed and
#   moved_during_session neither start nor hold; the mode row (ruling 7) is unchanged
# backend/core/capabilities.py
#   drag joins jog, step and goto: available only with the joint limits configured
# backend/safety/gate.py
#   GateInputs gains  drag_status: int = 0;  R10: drag_status == 0, failure name "drag", hard
```

The defaults keep every caller of wave A unchanged; T6.9 passes the real values. The existing
`tests/unit/core/test_state_table.py` counts 23 commands; the tester makes it 24, with the row of
`gripper_connect`, in the same merge as this package.

Acceptance:

1. `drag_start` and `drag_stop` as operations: success only after the reply and the feedback
   condition; each failure code (`rejected`, `timeout`, `link_lost`, `alarm`, unsent by ruling 18);
   nothing is sent after the end; `Operation` no longer raises `NotImplementedError`.
2. `DragSupervisor`: each rule alone and in the order above; the speed rule at 0.9 and 1.1 times
   the limit, one evaluation over and then under (no latch), views closer than
   `DRAG_SPEED_SPAN_MS` (no evaluation), a timestamp that does not advance (skipped);
   `start_failed` with 0, 1 and None; nothing is decided before drag mode was seen on; `ours`
   survives `session_enabled` false.
3. Derivation: with `drag_status == 1` and `robot_mode` 5, 6 and 7 the state is `DRAG` when
   `drag_ours` and `EXTERNAL_CONTROL` (`drag_started_elsewhere`) when not; D1 to D9 still come
   first; every earlier state-table test passes unchanged with the default.
4. The gate: R10 fails with `drag` during a stream (hard) and at admission (`not_ready`); with the
   default nothing changes.
5. Capabilities: `drag` is unavailable with reason `limits_not_configured` when the limits are
   null; unchanged otherwise.
6. External control: with `drag_ours` true, a fall of `enable_status`, a changed speed ratio and
   measured motion in mode 7 latch nothing however long they last; modes 2, 8 and 11 still latch;
   with `drag_ours` false every earlier test of the detector passes unchanged.
7. `gripper_connect` in the command table: `not_implemented` and `phase_locked` by steps 1 and 2;
   `busy` with an operation pending; allowed in `DISABLED` and `ENABLED_UNCLAIMED` with an end
   effector, `no_end_effector` without; `state_refused` in each of the thirteen other states and
   whenever the Stop latch is set.

## 7. T6.7 End-effector manager and driver

```python
# backend/core/config.py     EndEffectorConfig gains  open_at_1000: bool = True
# backend/core/snapshot.py   EndEffectorView becomes:
@dataclass(frozen=True, slots=True)
class EndEffectorView:
    comms: Literal["ok", "failed", "not_connected"]
    reason: str | None               # a COMMS_REASONS value, or None
    homed: bool | None
    homing: bool
    grasp: Literal["moving", "at_target", "holding", "dropped"] | None
    opening_permille: int | None     # 0 closed .. 1000 open
    target_permille: int | None
    force_percent: int | None
    t_poll_ns: int | None            # perf_counter_ns of the last successful poll (replaces age_ms)
    connecting: bool                 # a Connect gripper is in progress
# T6.7 adds reason, homing, t_poll_ns and connecting with defaults (None, False, None, False) and leaves the
# unused field age_ms in place, because robot_core.py still builds the view until T6.11, which removes it.
# backend/api/routes_views.py computes age_ms from t_poll_ns when it builds a message.

# backend/core/drivers.py    DhAg145Driver.implemented() returns True; the driver gains pure helpers that
#                            build the exchanges of gripper.md 3 to 8 from backend.robot.dh_ag145 and wire.

# backend/core/end_effector.py
COMMS_REASONS: Final = ("no_master", "no_answer", "rejected", "timeout", "write_not_verified",
                        "connect_timeout", "link_lost", "powered_off")   # the last two with comms not_connected
CONNECT_TIMEOUT_S: Final = 10.0
HOME_FAILURE_REASONS: Final = ("direction_not_open", "rejected", "not_started", "timeout", "no_end",
                               "direction_mismatch", "comms")

@dataclass(frozen=True, slots=True)
class ExchangeOutcome:
    kind: Literal["ok", "rejected", "timeout", "closed", "unsent"]
    body: str = ""                   # the reply body when ok
    error_id: int | None = None      # when rejected

class RegisterLink(Protocol):        # implemented by the core (T6.11); a scripted one in unit tests
    def exchange(self, command: str, *, write: bool,
                 origin: Literal["operator", "server", "poll"]) -> ExchangeOutcome: ...
        # one dashboard job; blocks at most EE_EXCHANGE_WAIT_S; never raises

@dataclass(frozen=True, slots=True)
class EndEffectorFacts:              # read by the manager at the start of every cycle
    link_up: bool                    # the dashboard link is up
    powered: bool                    # fresh feedback shows robot_mode not 1 and not 3
    may_exchange: bool               # gripper.md 4: no stream, no Stop sequence in progress
    stop_latched: bool
    session_enabled: bool
    dashboard_connection: int        # the dashboard connection number; a change means the link was lost

def confirmation_path(data_dir: Path, robot_id: str, *, simulated: bool) -> Path: ...

class EndEffectorManager:
    def __init__(self, driver: EndEffectorDriver, config: EndEffectorConfig, *, robot_id: str,
                 host: str, simulated: bool, data_dir: Path, link: RegisterLink,
                 facts: Callable[[], EndEffectorFacts], publish: Callable[[EndEffectorView], None],
                 events: EventBus, clock_ns: Callable[[], int] = time.perf_counter_ns,
                 sleep: Callable[[float], None] = time.sleep) -> None: ...
    def view(self) -> EndEffectorView: ...                        # a reference read
    def connect(self) -> str | None: ...                          # Connect gripper. None: accepted; else "busy"
    def home(self) -> str | None: ...                             # None: accepted; else "busy", "end_effector_down"
    def move(self, opening_permille: int, force_percent: int | None) -> str | None: ...   # also "not_homed"
    def set_force(self, force_percent: int) -> str | None: ...
    def run(self, stopping: threading.Event) -> None: ...         # the body of cr3-ee-<id>
    def cycle(self) -> int: ...       # the work that is due now; returns the perf_counter_ns at which it wants to run again
    def release(self, timeout_s: float) -> bool: ...              # shutdown step 5; True when no master is held afterwards
    def diagnostics(self) -> Mapping[str, Any]: ...
```

**The manager sends nothing until `connect` has been called** (ruling 117(a)), and after a lost
link, a power-off or a failure it sends nothing until `connect` is called again; the one exception
is the `ModbusClose` of a master it created itself. `connect`, `home`, `move` and `set_force` are
called under the core's state lock: they take the manager's own
lock for a few microseconds, put the request in the mailbox and never wait. `run` calls `cycle`
and sleeps to the time it returns, in steps of at most `EE_WAKE_SLICE_S`, waking early for the
mailbox. The manager publishes its own `end_effector` events and calls `publish` whenever its view
changes. It writes the confirmation file from its own thread (`gripper.md` 5).

Acceptance, with a scripted `RegisterLink`, an injected clock and `cycle` called directly:

1. **Before `connect` no exchange is made**, for any facts and however many cycles run. After
   `connect`: the open procedure of `gripper.md` 3 step by step, with `connecting` true and the
   `connecting` event; stale indices closed first; the cleanup of all five after a rejected
   create, once; both failure reasons; `connect` answers `busy` while connecting or homing, and
   with `comms` `ok` it is accepted and sends nothing; a procedure whose exchanges stay `unsent`
   ends at `CONNECT_TIMEOUT_S` as `failed` with `connect_timeout`.
2. The outcome classes of `gripper.md` 4. **After every failure no exchange is made until
   `connect` is called again** (apart from the one `ModbusClose` of the manager's own master), for
   at least 60 s of injected time; `unsent` counts nothing. With `powered` turning false while
   connected: one `ModbusClose`, `not_connected` with reason `powered_off`, the `disconnected`
   event, and nothing more when `powered` is true again.
3. No exchange is started while `may_exchange` is false, and polling resumes when it is true
   again; a write is never started while `stop_latched`; the waiting move is discarded at the
   latch and is not written after Clear Stop.
4. Polling: the period is counted from the end of a poll; one poll at a time; `grasp` transitions
   publish `object_caught` and `object_dropped` once each; `t_poll_ns` moves only on success.
5. Home: every row and every failure reason of `gripper.md` 7, `busy` while homing; the
   confirmation file is written only after a passed check, with the fields of `gripper.md` 5, and
   removed on `direction_mismatch`.
6. `homed`: true with register 512 at 1 and a matching file (a manager built anew over the same
   data directory needs no Home); false when 512 reads 0, when any of the five bound fields
   differs, when the file is unreadable or newer; a simulated robot's file never counts for a
   real one.
7. Moves: verified writes, force first when it differs, the 0.25 s spacing with latest-wins, no
   repeat after a failed verification (`write_not_verified`).
8. A changed `dashboard_connection` while connected: `not_connected` with reason `link_lost`,
   the `disconnected` event, and no exchange on the new connection; the next `connect` closes the
   stale index before creating. The same during a Connect (`link_up` false or a changed
   `dashboard_connection` before step 5): `not_connected` with reason `link_lost`, an index
   already returned remembered as stale; but a Connect whose own exchange ended `timeout` is
   `failed` with reason `timeout`. A session reset that leaves `dashboard_connection` unchanged
   changes nothing: polling goes on with the same index.
9. `release` sends one `ModbusClose` and returns within its timeout also when the link never
   answers. No method called by the core blocks. No exchange is ever built for a register or a
   value that `check_read` or `check_write` refuses.

## 8. Core integration

### 8.1 T6.8 Core I: `save_point` and go-to plans

`Command.params`:

| Kind | `params` |
|---|---|
| `save_point` | none; the result's `data` is the `PointCapture` as plain values |
| `plan_goto` | `plan_id`, `client_id`, `path` (`joint` or `linear`), `point_id`, `point_revision`, `point` (a mapping with `joints_deg`, `pose`, `user_index`, `tool_index`, `user_frame`, `tool_frame`) |

**A go-to is a stream of the existing motion loop.** What it adds and what it reuses:

| Part | A go-to adds | Reused unchanged |
|---|---|---|
| planner (`backend/control/planner.py`) | nothing: `plan_goto_joint`, `plan_goto_linear` and `PointTarget` were built and unit-tested in M5 | all of it |
| planning thread | a second branch: a `plan_goto` job calls the planner method for its path | the thread, the kinematics port, cancellation, progress events, `PLAN_TIMEOUT_S`, the slow-call notice, the alarm watch after a rejected `ik` |
| plan record (`plans.py`) | `point_id`, `point_revision` (for the diagnostics); `request` is `{"kind": "goto_point", "point_id", "path"}`; `kind` `goto_joint` or `goto_linear`; `run_mode` `hold` | status, expiry (60 s), the recorded tool (`tool_changed`), the recorded convention, `PLANS_KEPT`, forgetting at a session reset |
| admission of the run (`run_plan`) | nothing: the plan's capability is `goto` | the table and G6, G8; `arm_moved` at `START_TOL_DEG`; `tool_changed`; the convention check; the speed fraction read at the start; the fence lifted |
| the loop (`backend/control/loop.py`) | nothing | the profile at `PLAN_SPEED_FACTOR`, hold mode with the watchdog, the planned stop, the guard with its window, limit rule and step bound (rulings 41, 91, 104(a), 112(a)), the monitors, settling, the record |
| thresholds | nothing | checked at the configured joint speed cap (ruling 61); the calibration of Phase 3 |
| ending | `arrival_error_deg` in the record and the `motion` event (below) | every end reason, cause and latch kind of `motion.md` 6 and 12 |
| registry (`MotionRegistry`), heartbeats, release reasons | nothing | one motion per robot; refusal order (ruling 35); `hold` from the plan's `run_mode`; rulings 65, 99, 103(c), 115(f) |

The core:

- reports `points` and `goto` `implemented`;
- `save_point`: under the state lock, after the table and guard G9, copies the admitted view's
  joints, pose, frame indices and frame definitions into `CommandResult.data`. The file is written
  by the caller, never by a thread of the core;
- `plan_goto`: validates its parameters (`invalid_request` for a malformed one), builds a
  `PointTarget`, cancels a plan still being made, records the plan and wakes the planning thread,
  exactly as `plan_step` does;
- **arrival**: a go-to has `arrived` when its profile reached the last sample of the path and the
  arm settled (the loop's rule, `motion.md` 4); the plan is then `done`. When the core ends such a
  motion it sets `arrival_error_deg`: the largest difference, over the six joints, between the
  measured position of the newest fresh view and the path's last sample; null when the view is not
  fresh and for every other end reason. For a joint path the last sample is the point's joints;
  for a linear path it is the controller's inverse solution for the point's pose. A motion that
  ends short of the point for any reason leaves the arm where the planned stop put it; its plan is
  `void` (`used`), and going on needs a new plan from there (`motion.md` 6).

Acceptance (against the fake robot, through `RobotCore`):

1. **Joint go-to** between two saved points, both ways: `end_reason` `arrived`,
   `arrival_error_deg` at most 0.02; every joint covers the same fraction of its travel at every
   recorded instant within 2 % (they start and arrive together); joint and tool speeds stay inside
   both caps times the speed fraction; at joint speed caps of 1.0 and 36.0 deg/s no
   `guard_violation` occurs.
2. **Linear go-to** both ways: the tool arrives within 0.05 mm and 0.02 deg of the point's pose;
   every recorded tool position is within 0.2 mm of the straight line between the ends; the tool
   speed is never above `fraction * 250 mm/s`.
3. **Hold-to-run:** `motion_stop` mid-move stops the arm as in M5 (T5.10 criterion 2); the plan
   becomes `void` (`used`); the arm stays where it stopped (no joint moves more than 0.05 deg in
   the next 2 s); a new plan from there completes the move; heartbeats stopped mid-move give
   `heartbeat_lost` and a stopped arm; a `stop` mid-move latches with cause `operator` and makes
   the planned stop first; a fault injected mid-move (`follower_frozen`) latches as a fault with
   `ResetRobot()` sent at once.
4. Refusals of a plan: `frames_changed` when the active frame index or definition differs from
   the point's (0.4 and 2 times `FRAME_TOL`); `orientation_unverified` for a linear path that
   turns the tool before the verifier is satisfied, while the joint path to the same point is
   planned; `joint_limit` for a point outside the soft limits; `kinematics_mismatch` for a linear
   path with `straight_line_motion: false`, while the joint path is planned with no kinematics
   call; `no_solution` beyond reach.
5. Refusals of a run: `plan_void` with `arm_moved` after the fake arm was displaced 0.2 deg,
   `tool_changed` after the active tool changed, `expired` after 60 s (scaled), `session_reset`
   after a link drop, `used` for a second start.
6. `save_point`: refused `not_at_rest` while the arm moves and `feedback_not_fresh` on stale
   feedback; allowed in every state of its table row, drag mode included once T6.9 is merged; the
   capture equals the fake robot's joints, pose and frames exactly.
7. From a position beyond a soft limit (set with the fake's setters), a joint go-to to a point
   inside the limits is planned and runs, and one to a point further outside is refused
   `joint_limit` (`PLAN.md` item 13).
8. Without `goto` or `points` in the grant, `plan_goto`, `save_point` and the run of a go-to plan
   are refused `phase_locked`, and the fake robot receives no kinematics query for them.
9. The module docstring of `robot_core.py` no longer says that the motion port is never opened in
   this build; it names every thread of `core.md` 4.1 (ruling 117(f)). Checked by the reviewer.

### 8.2 T6.9 Core II: drag mode

`Command.params`: `drag_start`: `confirmation_ok`. `drag_stop`: `reason`, read only when the
command's origin is `server` or `shutdown` (a `DRAG_END_REASONS` value; as `cause` of `stop`,
ruling 114(b)); from any other origin it is ignored.

The core:

- reports `drag` `implemented`; builds its dashboard clients, the reserved Stop connection's
  included, with `DRAG_COMMANDS` on the allow-list only when `drag` is granted;
- `drag_start` (after the table, G3 and G12): refuses `at_limit` with `data` `{"joint": n}` when a
  joint is outside its soft range; else starts the operation and calls
  `DragSupervisor.started()`; when the operation fails, `start_failed` with the newest
  `drag_status`;
- `drag_stop`: starts the operation; with a `reason` of a drag rule it publishes that rule's
  notice. **A `drag_stop` operation that fails latches Stop with cause `drag_stop_failed`**, at
  the planned-stop rung (`_latch_locked(..., fault=False)`);
- each supervisor cycle, after the Stop sequence and before external-control detection, gives
  `DragSupervisor.update` its facts and carries out the decision: `end` submits `drag_stop` with
  origin `server` (a `busy` refusal is tried again next cycle); `latch` latches Stop with cause
  `drag_speed` at the planned-stop rung; `ended` opens the settle window (`gripper.md` 11.2);
- `drag_ours` in the control record is `DragSupervisor.ours`; **a session reset no longer clears
  it**;
- the Stop sequencer's `drag_ours` input is true when drag mode of ours is on, or when the newest
  view shows `drag_status == 1` and `drag` is granted, so that `SEND_STOP_DRAG` is issued for
  both; `SEND_STOP_DRAG` is carried out as a `STOP` job (`stop_drag_command()`), under the rules
  of every other Stop command (rulings 85, 86, 104(b)); the sequencer's `motionless` input is
  false while a `StopDrag()` of the current latch has been issued and fresh feedback still shows
  `drag_status == 1`;
- `ExternalFacts.drag_ours`, `StateInputs.drag_status` and `GateInputs.drag_status` carry the
  real values, so that the rules of T6.5 take effect (`gripper.md` 11.2).

`backend/safety/stop.py` is not edited.

Acceptance (against the fake robot, through `RobotCore`):

1. Start needs the confirmation, `ENABLED_IDLE`, the arm at rest, configured limits and every
   joint inside its soft range (each refusal code, `at_limit` naming the joint); the state becomes
   `DRAG`; `jog_start`, `plan_step`, `plan_goto` and `run_plan` are refused there and the fake
   robot receives no `ServoJ`; `drag_stop` returns to `ENABLED_IDLE`; the next jog starts from
   where the "hand" (the fake's setters) left the arm, with a first target within `START_TOL_DEG`
   plus one step bound of it.
2. While the hand moves the fake arm in drag mode for 5 s (one joint at 5 deg/s), nothing is
   latched and no state but `DRAG` is published; after `drag_stop` with the fake arm still drifting for 0.3 s and
   then still, the state is `ENABLED_IDLE` throughout (the settle window); with the arm drifting
   beyond `SETTLE_TIMEOUT_S`, Stop latches with `not_settled` as a fault.
3. The speed rule: tool speed above 300 mm/s on two evaluations latches Stop with cause
   `drag_speed`; the fake receives `StopDrag()` and, with drag mode then off and the arm still,
   no `ResetRobot()`; the sequence reaches `at_rest`.
4. The limit rule: a joint dragged to its soft limit ends drag mode with the notice
   `drag_ended_limit`, without a latch; a jog inward is then accepted and a jog outward and a new
   `drag_start` are refused `at_limit`.
5. The unattended rule: with the attendance clock untouched for 10 s (scaled) drag mode ends with
   `drag_ended_unattended`; `auto_disable` is never submitted from `DRAG`.
6. The session rule: the dashboard connection dropped during drag mode; the state is
   `DISCONNECTED`, then `DRAG`; the server sends `StopDrag()` once; the state is then
   `ENABLED_UNCLAIMED` and the notice `drag_ended_session` was published. The same for a dropped
   feedback link.
7. Stop in drag mode: `StopDrag()` is the first command the fake receives after the latch; with
   `stop_drag_ignored` the sequence does not reach `at_rest` while the arm is still, the fake
   receives `ResetRobot()` after `STOP_PLANNED_TIMEOUT_S` and `DisableRobot()` after
   `STOP_RESET_TIMEOUT_S` more, and `clear_stop` answers `stop_in_progress` meanwhile.
8. A failed `drag_stop` (`stop_drag_ignored`) latches `drag_stop_failed`, from the operator's
   toggle and from each rule; a failed `drag_start` (`start_drag_ignored`) leaves `ENABLED_IDLE`
   with `drag_ours` false and sends no `StopDrag()`.
9. An alarm, and `press_estop`, in drag mode: `ERROR`, `drag_ours` false, no `StopDrag()` sent.
10. Drag mode that is not ours (set on the fake directly with `set_dragging`): with the session
    not enabled, `EXTERNAL_CONTROL` (`drag_started_elsewhere`) with the message of `core.md` 7.6;
    with the session enabled, the latched `drag_started_during_session` as built in M4. In both,
    Stop sends `StopDrag()`, and after Clear Stop the state follows the derivation. Without `drag`
    in the grant Stop sends no `StopDrag()` and the fake robot receives neither drag command in
    any test of this list (`phase_locked`).
11. With `drag_mode_not_reported` on the fake (mode 5 while `drag_status` is 1): the state is
    still `DRAG`, a jog is refused, and no `ServoJ` is sent.

### 8.3 T6.11 Core III: the gripper

`Command.params`: `gripper_connect`: none. `gripper_home`: `confirmation_ok`. `gripper_move`:
`opening_permille`, `force_percent` or null. `gripper_set_force`: `force_percent`.

The core:

- reports `gripper` `implemented` when the end-effector driver is; adds `MODBUS_COMMANDS` to the
  main dashboard client's allow-list only when `gripper` is granted and an end effector is
  configured (never to the reserved Stop connection's);
- builds one `EndEffectorManager` per robot with an end effector and, when `gripper` is granted,
  starts its thread `cr3-ee-<id>` with the other threads and stops it with them;
- implements `RegisterLink.exchange`: under the state lock it refuses (`unsent`) when the link is
  down, a stream is active, a Stop sequence is in progress, the unit is stopping, or, for a write,
  the latch is set; otherwise it queues one job (`COMMAND` for a write, `ModbusCreate` and
  `ModbusClose`; `QUERY` for a read) and waits for its outcome outside the lock. A reply timeout
  maps to `timeout`; a connection that closed or a malformed reply during the exchange to
  `closed`; a job dropped before it was written to `unsent`;
- `gripper_*` commands pass the table and guards of `core.md` 7.3 (G13 for `gripper_connect`; G10
  from the view's `comms`, G11 from `homed`) and then call the manager (`connect`, `home`, `move`,
  `set_force`); its refusal string is the refusal code. **Nothing but an accepted
  `gripper_connect` makes the server send its first Modbus command** (`gripper.md` 3);
- publishes the manager's view as `RobotSnapshot.end_effector`;
- `RobotUnit` gains `release_end_effector(timeout_s: float) -> bool` (shutdown step 5);
- diagnostics gain `robots/<id>/end_effector.json` (the view, the master index, the stale indices,
  failure counts, whether Connect was pressed in this run, the stored confirmation, the last 100
  gripper exchanges with their durations) and the top-level member `points.json` (a copy of the
  points file in use).

Acceptance (against the fake robot, through `RobotCore`):

1. With 0, 3 and 5 leaked masters on the fake controller, `gripper_connect` brings the gripper to
   `ok` (with 5, through the cleanup); Home with its confirmation ends `homed`; Open, Close and a position move the
   simulated jaws to the value; closing on an object gives `holding` and `object_caught`; removing
   it gives `dropped` and `object_dropped`.
2. `gripper_move` is refused `not_homed` before Home, `end_effector_down` while `failed`,
   `state_refused` in `STREAMING`, `STOP_LATCHED`, `ERROR` and `EXTERNAL_CONTROL`, `busy` while
   homing; it is accepted in `DISABLED`, `ENABLED_IDLE`, `DRAG` and `PAUSED`.
3. **Stop, `halt`, disable, idle disable and shutdown send no `SetHoldRegs`:** with the jaws
   holding an object, after each of them the object is still held and the fake recorded no gripper
   write. A move waiting in the slot when Stop is pressed is never written.
4. **No Modbus exchange during a stream or a Stop sequence:** during a 5 s jog and during a Stop
   sequence held open by `follower_ignores_stop_hold`, the fake receives no Modbus command; polls
   resume within 1 s after each.
5. A restart of the core over the same data directory with the fake gripper still initialised:
   `not_connected` and no Modbus command until `gripper_connect`; after it, `homed` without a Home
   and no write; with `reset_gripper()` in between it shows not homed.
6. A fake gripper inverted relative to the configuration fails Home with `direction_mismatch` and
   Open and Close stay refused; with the configuration changed to match, Home passes and Open
   really opens the simulated jaws. A fake gripper with initialisation direction 1 fails Home with
   `direction_not_open` and receives no write.
7. `gripper_silent` in mode `error` during the polls of an enabled session: `failed` (`rejected`)
   after three polls, one `ModbusClose`, and then no Modbus command for 10 s although the fault
   was cleared; the session is not reset; `gripper_connect` is refused `state_refused` while the
   arm is `enabled_idle` and, after Disable, brings the gripper back to `ok`. In mode `timeout`
   during the polls of an enabled session: the dashboard link drops once and recovers, the state
   is `ENABLED_UNCLAIMED`, the gripper is `failed` with reason `timeout`, and no Modbus command
   follows the reconnect; a `gripper_connect` with the fault still on costs the link again and no
   enabled session.
8. A dashboard reconnect while connected: `not_connected` (`link_lost`), and **no Modbus command
   after the reconnect** until `gripper_connect`, whose first exchange closes the old index: after
   20 rounds of reconnect and Connect the fake controller has exactly one master allocated. A
   session reset with the link up (an alarm, a disable) sends no `ModbusClose` and no
   `ModbusCreate`, and polling goes on. Power-off while connected: one `ModbusClose`,
   `not_connected` (`powered_off`), and nothing after Power on until `gripper_connect`.
9. A `STOP` job queued while a Modbus exchange is in flight (`gripper_silent` `timeout`) is
   written within 1.1 s; with `reserve_stop_connection`, within 0.1 s.
10. Without `gripper` in the grant the fake robot never receives a Modbus command, no manager
    thread runs, no confirmation file is written, and the commands are refused `phase_locked`.
11. **No Modbus command before Connect gripper** (ruling 117(a)): with `gripper` granted, through
    a server start, Power on, Enable, a jog, Disable, three dashboard reconnects and 5 s of idling,
    the fake robot receives no Modbus command of any kind; the first one it ever receives follows
    an accepted `gripper_connect`, and is `ModbusCreate` (no index is stale before the first Connect
    of a run).
12. `gripper_connect`: every refusal of section 2; accepted twice in a row it sends one open
    procedure; with `modbus_create_fails` it ends `failed` (`no_master`) after the cleanup; with
    the gripper silent in mode `error`, `failed` (`no_answer`) and the created master closed; held
    up by a Stop sequence for longer than `CONNECT_TIMEOUT_S` (Stop pressed just after the
    Connect was accepted, with the disabled fake arm drifting by `set_joint_speeds` so that the
    sequence does not reach `at_rest`) it ends `failed` (`connect_timeout`) and the fake robot
    received no Modbus command meanwhile; with the dashboard link dropped during a Connect
    (`drop_connections`) it ends `not_connected` (`link_lost`) and nothing is sent after the
    reconnect.

### 8.4 T6.19 Calibration bound to the payload and the tool reach

Ruling 117(c); `motion.md` 16 is the specification ("A calibration is bound to the payload and the
tool reach it was measured with", "Tool", "Loading"); `gripper.md` 10. Two files, nothing else:
`backend/core/robot_core.py` is not edited, because the core already publishes every entry of
`Calibration.problems` as the `error` notice `calibration_unusable` ("The motion calibration
cannot be used ({problem}); the provisional values are in use.").

```python
# backend/core/calibration.py   (signatures unchanged)
SETUP_MASS_TOL_KG: Final = 0.001
SETUP_LENGTH_TOL_MM: Final = 0.01         # each centre coordinate and the tool reach
def load_calibration(data_dir: Path, robot: RobotConfig, *, joint_speed_cap_deg_s: float) -> Calibration: ...
    # after the cap check and before the values: the setup check below
# backend/tools/characterise.py
#   report: the document's "measured" gains "payload" {"mass_kg": float, "center_mm": [x, y, z]}
#           and "tool_reach_mm": float, copied from the newest selected record (every selected
#           record has the same, _select); the derivation still uses the four numbers only
#   apply:  _validate_document refuses a document without them, or with others than the configuration's
```

**The setup of the configuration** is `robot.payload` (`mass_kg`, `center_mm`) and the tool reach
`robot.end_effector.reach_mm`, or 0.0 for a robot without an end effector (the values the core
writes into every motion record, ruling 94(a)). **A document's setup is usable** when
`measured.payload` is a mapping with `mass_kg` a finite number and `center_mm` a list of exactly
three finite numbers, and `measured.tool_reach_mm` is a finite number (a boolean is not a number).
It **matches** when the mass differs by at most `SETUP_MASS_TOL_KG` and each centre coordinate and
the reach by at most `SETUP_LENGTH_TOL_MM`.

| Where | Document without a usable setup | Setup that does not match |
|---|---|---|
| `load_calibration` | provisional values; `problems` holds "{file} does not record the payload and the tool reach it was measured with (it was made before calibrations recorded them). Run characterise report again on the diagnostics file of the characterisation run, then characterise apply." | provisional values; `problems` holds "{file} was measured with payload {m} kg at ({x}, {y}, {z}) mm and tool reach {r} mm, but the configuration has payload {m'} kg at ({x'}, {y'}, {z'}) mm and tool reach {r'} mm: the arm was measured as another setup. Run the characterisation again." |
| `characterise apply` | refused, exit `EXIT_FAILED`, the same words, then "Nothing was changed."; no confirmation is asked and no file is written | refused in the same way with the words of the cell to the left |
| `characterise report` | — (it always writes the setup) | prints the setup in a line of its own ("Setup: payload {m} kg at ({x}, {y}, {z}) mm, tool reach {r} mm.") and, when it differs from the configuration's, "The records were made with another payload or tool reach than the configuration has: apply will refuse this document."; the document is still written, as for the cap |

Order of the checks: `load_calibration` checks robot id, host, cap, then the setup, then the
values; `_validate_document` checks format, robot and host, coverage, the presence of the
measured and derived values, their numbers, the cap, then the setup, then the derivation. Numbers
in the words are printed with `:g`. `apply` also shows the setup among the values it asks the
operator to confirm. A simulated robot still always uses the provisional values and reads no file.

**On the bench PC** the calibration applied in Phase 3 has no setup, so once this package is
merged the dashboard starts with the provisional values and the notice. The Phase 4 checklist's
Prepare (section 14) has the operator run `characterise report` on the Phase 3 diagnostics zip
(its records carry the setup since ruling 94) and `characterise apply` again; no robot command is
involved.

Acceptance:

1. `report` on records made with one setup writes `measured.payload` and `measured.tool_reach_mm`
   equal to theirs, and the setup line; on records of two setups, the newest one's (the selection
   is unchanged); against a configuration with another mass, the "apply will refuse" line and a
   written document. Derived values are unchanged from before this package for the same records.
2. `apply` refuses, with the words above, exit `EXIT_FAILED` and the stored file untouched: a mass
   0.002 kg off, each centre coordinate 0.02 mm off, the reach 0.02 mm off, a configuration
   without an end effector against a document with reach 200; a document without the two fields;
   and one with a malformed setup (a string, two coordinates, `NaN`, a boolean). It accepts
   differences of 0.0005 kg and 0.005 mm.
3. `load_calibration` with the same documents as criterion 2: the provisional thresholds and
   times and one problem with the words above; a matching document is applied as before. Through
   `RobotCore` on a robot that is not simulated (the fake robot passed to the runtime as a real
   one): an `error` notice `calibration_unusable` whose message names the cause, and the
   bootstrap's heartbeat timeout is the provisional 300 ms.
4. Every earlier test of `calibration.py` and `characterise.py` passes; the tester adds the setup
   to the documents those tests build, in the same merge as this package (they would otherwise
   load as unusable).

## 9. API and shutdown

Every route parses strictly (`api.md` 1); new handlers use the existing helpers (`require_robot`,
`require_lock`, `parse_body`, `refusal_error`). No route answers `501` after T6.15.

### 9.1 T6.10 API I: points and go-to plans

- The runtime builds one `PointStore` per points file its robots use
  (`points_path(data_dir, simulated=...)`; one in every ordinary run, since `--sim` makes every
  robot simulated).
- `GET .../points`: the robot's points, each with `frames_match` against the newest fresh view
  (null without one) and `inside_limits` against the configured soft limits.
- `POST .../points` (lock): `check_name` first; then submit `save_point`; on acceptance
  `PointStore.create` on a worker thread; `201 Point`. `PATCH` (lock) renames and, with `reteach`,
  submits `save_point` and replaces the position; a body that changes nothing is
  `422 invalid_request`. `DELETE` (lock): `204`.
- `POST .../plans` with `goto_point`: load the point (`404 not_found`); submit `plan_goto`. The
  token issued at `ready` is bound, beside what a step's token is bound to, to the point's
  revision and to the active frame indices and definitions of that moment (`Binding.point_revision`
  and `.frames`, which exist). At `motion_start` the handler builds the present binding from the
  store and the newest view, so that the token answers `point_changed` or `frames_changed` before
  the core is asked. The order of refusals of a `motion_start` is unchanged (ruling 35).
- `routes_motion.py` no longer answers `not_implemented` for a `goto_point` request, and its
  `phase_locked` error names the capability of the request (`goto`, phase 4).

Acceptance: (1) every route above as `api.md`, with the error mapping of section 2; (2) point
changes from two tabs: only the lock holder changes points, both see the `point` events; (3) a
renamed, re-taught or deleted point voids its ready plans at `motion_start` (`point_changed`), and
a frame changed on the fake robot voids them with `frames_changed`; (4) a go-to run over
`/ws/control`: `motion_start` with the plan, heartbeats, `motion_stop` with each release reason
recorded as `release_reason`; a malformed `motion_stop` from the owner still stops it (rulings
115(f), 116(e)); (5) `openapi.json` is unchanged by this package; (6) a `phase_locked` refusal of
a plan request names the capability and phase of that request: `step` and 3 for a Cartesian step,
`goto` and 4 for a `goto_point` (ruling 117(f): `routes_motion._refused` named `step` for both).

### 9.2 T6.12 API II and session: drag, confirmations, the lock-free rule, Take Over in drag mode

- `POST .../confirmations` issues tokens for `drag_start` and `gripper_home` (texts: `session.md`
  7), refusing with the capability's reason when it is not available.
- `POST .../drag/start` redeems its confirmation (arm tolerance 0.5 deg) and submits `drag_start`;
  `POST .../drag/stop` submits `drag_stop`. Both answer `202 OperationAccepted`.
- **When a robot's control lock becomes free** (released or expired) while its snapshot shows
  `drag_ours`, the control-socket tick submits `drag_stop` with origin `server` and reason
  `unattended` (`gripper.md` 11.3, rule 3).
- **Take Over is refused while the robot is in drag mode** (ruling 117(b); `session.md` 5).
  `backend/session/control_lock.py`:

  ```python
  DRAG_TAKE_OVER_MESSAGE: Final = "drag mode is on: end it in the tab that has control, or press Stop"
  def begin_take_over(self, robot_id: str, client_id: str, now_ns: int, *, drag_on: bool = False) -> LockResult: ...
        # drag_on: refused with code "state_refused", after the availability check and before lock_held
  def poll_take_over(self, robot_id: str, *, at_rest: bool, stream_active: bool, now_ns: int,
                     drag_on: bool = False) -> LockResult | None: ...
        # drag_on: the pending take-over ends, refused "state_refused"; the lock stays where it was
  ```

  The control socket passes `drag_on` true when the robot's snapshot shows `drag_ours`, or its
  newest feedback view (fresh or not) shows `drag_status == 1` or `robot_mode == 6`, on every
  robot whatever its grant. On the refusal it submits no `halt` and no `stop`, and answers the
  requester with `control_state` carrying the code `state_refused` and `DRAG_TAKE_OVER_MESSAGE`;
  the page already shows that message in `lock-message` (M4), so no page package changes for it.
  The `halt_failed` path of a take-over is unchanged for an arm that is not in drag mode; a
  take-over can no longer reach it in drag mode, because a pending one ends at the next poll
  that sees drag mode.

Acceptance: (1) the three routes with every refusal; a confirmation of one action or robot is
void for another (`other_action`), after 30 s (`expired`) and after the arm moved 0.6 deg
(`arm_moved`); (2) the lock-free rule ends drag mode within 0.5 s of the lock becoming free, for a
release and for an expiry; (3) `take_over` while the fake robot is in drag mode, started by the
holder, and set on the fake directly (`set_dragging`), with the arm at rest and with the hand
moving it: refused at once with `state_refused` and the message, the lock does not move, the fake
receives no command because of it (no `StopDrag()`, no `ResetRobot()`), Stop is not latched, and
drag mode stays on; a take-over that is pending when the holder starts drag mode ends the same
way; (4) after the holder's tab is closed in drag mode, drag mode ends by the lock-free rule and a
`take_over` (or `lock_request`) from the other tab then succeeds; Stop from the tab without the
lock ends drag mode at any time; (5) the unit tests of `ControlLocks` for both new arguments,
with every earlier lock test passing unchanged at the default.

### 9.3 T6.15 API III: end-effector routes

`POST .../end-effector/connect` (lock, no body; submits `gripper_connect`),
`POST .../end-effector/home` (redeems `gripper_home`), `.../end-effector/move`,
`PUT .../end-effector/force`: submit and answer `202 Accepted`.

Acceptance: (1) each route with every refusal of section 2; (2) the slider path: 20
`end-effector/move` requests in one second produce at most five position writes on the fake
gripper and end at the last value; (3) `GET .../state` and the `state` messages carry
`end_effector` with `age_ms` rising between polls, `connecting` true during a Connect, and the
`reason` of section 2; (4) `end-effector/connect` without the lock is `403 not_lock_holder`, with
a body other than none or `{}` `422 invalid_request`, and before it was called no route of the
server makes the fake robot receive a Modbus command.

### 9.4 T6.16 Shutdown steps 3 and 5

`session.md` 10.1. The whole sequence has 4.0 s and that total is the cap on every step, as the
code already does (ruling 117(f)); the step budgets are upper limits within it. Step 3 is started
together with step 2 (a robot is streaming or in drag mode,
never both): `drag_stop` with origin `shutdown` for every robot whose snapshot shows `drag_ours`,
then a wait for `drag_status == 0` of `DRAG_STOP_BUDGET_S`. A robot whose drag mode is still on
gets `stop` with cause `drag_stop_failed` (origin `server`); in step 4 it is treated like a robot
whose halt failed, and its step 4 lasts until 3.5 s after the shutdown was requested instead of
1.5 s, so that the Stop sequence's own `DisableRobot()` (3.0 s after the request with the
provisional times) is carried out. Other robots are not delayed by it. Step 5 calls
`release_end_effector(0.3)` for every robot, in parallel.

Acceptance: (1) a server stopped while in drag mode sends `StopDrag()` then `DisableRobot()`, in
that order, and exits within 4.0 s; (2) with `stop_drag_ignored` Stop is latched with
`drag_stop_failed`, the fake receives `ResetRobot()` and then `DisableRobot()` from the Stop
sequence, and the exit ends within 4.5 s; a second robot that was idle is disabled within its own
1.5 s; (3) after
an orderly exit the fake controller has no master allocated; with `disable_closes_connection` at
most one stays allocated, and the next start still reaches `comms` `ok`; (4) neither step delays the exit
beyond its budget when the fake robot is silent; (5) no gripper write is sent at exit, and an
object held before the exit is still held after it.

## 10. T6.13 Points panel, go-to and the drag toggle

There is no page specification document (follow-up F17); this section and section 11 are the
specification of the two panels. Built against `api.md`; shown per capability (`api.md` 8).

**Layout.** One row directly below the jog and viewer row (ruling 100), above the status panel:
the Points panel in 8 of the 12 columns, the Gripper panel in 4. Without an end effector the
Points panel takes all 12. At 1280 px nothing overlaps and nothing is cut off.

**Access.** The panel uses the rules of the jog panel (`useMotionAccess`, extended to the
capability `goto`): every control that the server would refuse is disabled with the reason shown.
Saving, renaming, re-teaching and deleting need the lock and fresh data, not an enabled arm.

| Element | `data-testid` | Behaviour |
|---|---|---|
| panel | `panel-points` | shown when `points` is implemented; `points-hint` gives the reason when controls are disabled |
| save | `point-name`, `point-save`, `confirm-point-save` | the name box starts empty and nothing is pre-filled (ruling 98). Save opens a `ConfirmDialog` that shows the name and the position that will be stored (the six joint angles and the pose as reported now, to two decimals, and the active user and tool index). Confirm sends `POST .../points`; the row then shows the stored values from the response |
| list | `point-list`; rows `point-item` with `data-point-id`, `data-revision` | name, joints, pose; `point-here` (`Badge` "arm is here") when every measured joint is within 0.1 deg of the point's on fresh data; `point-frames` ("frames differ") when `frames_match` is false; `point-limits` ("outside the joint limits") when `inside_limits` is false. The list is loaded at start and after every `point` event of the robot |
| row actions | `point-rename`, `point-reteach`, `point-delete`, `confirm-point-rename`, `confirm-point-reteach`, `confirm-point-delete` | rename: a box that starts with the present name; re-teach: a dialog showing the stored and the present joints side by side; delete: a dialog naming the point. Each sends one request |
| check a path | `point-plan-joint`, `point-plan-linear` | one `POST .../plans` (`goto_point`). Disabled, with the reason, when `goto` is not available, `frames_match` is false, `inside_limits` is false, or the access rules block. The result is the plan card |
| plan card | `goto-plan` with `data-status`, `data-point-id`, `data-path`; `goto-progress`; `goto-refusal` with `data-code` | while `planning`: the progress from the `plan` events and one `GET .../plans/{id}` every 250 ms; no deadline of the page's own (the server refuses at `PLAN_TIMEOUT_S`). When `ready`: duration, tool travel, tool speed, the largest joint travel, and "valid for {n} s". When `refused`: the server's message. When `void`: the words of `VOID_REASON_WORDS`. One card: a new request replaces it and deletes the plan it showed |
| run | `goto-run` | `HoldButton`, enabled only for a `ready` plan: a pointer press sends one `motion_start` for the plan; heartbeats while held; one `motion_stop` with the release reason on release. The stall limit is the midpoint rule of the jog buttons (ruling 103(b)); with a heartbeat timeout not above the interval the button is disabled with the jog panel's words. A `motion_state` `refused` or `ended` aborts the hold |
| status | `goto-status` with `data-status`, `data-end-reason` | "Moving."; then the `END_REASON_WORDS` of the end. After `arrived`: "Arrived (within {x} deg)." from `arrival_error_deg` of the `motion` event |
| continue | `goto-plan`, `goto-run` | after a go-to ended short of the point with `released`, `heartbeat_lost` or `connection_closed`, and once the arm is at rest and the tab still holds the lock, the panel asks once for a new plan for the same point and path, and the button then reads "Hold to continue". It asks once per ended motion and never again by itself; a refusal is shown and left. A plan request moves nothing; the motion still needs a new press. After `stop`, `fault`, `halted` or `lock_lost` nothing is asked |
| drag | `drag-toggle` with `data-on`, `confirm-drag`, `drag-note` | shown when `drag` is implemented. On: `POST .../confirmations` (`drag_start`), the server's text in a `ConfirmDialog` (warning tone), then `POST .../drag/start`. Off: `POST .../drag/stop`. `data-on` is true while the state is `drag`. While on, `drag-note` reads "Drag mode is on: the arm moves freely under your hand. Stop turns it off." Disabled, with the reason, as `drag_start` would be refused |
| drag not ours | `drag-foreign` | when the state is `external_control` with reason `drag_started_elsewhere`, or with the latched reason `drag_started_during_session` while the feedback's drag flag is still on (BOARD.md ruling 128(a)): "The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off." |

Rules:

- **No key starts a motion or changes the robot** (ruling 48, `PLAN.md` decision 24): `goto-run`,
  `drag-toggle` and the confirm button of `confirm-drag` react to a real pointer press only.
  Enter, Space, any other key, and a click with no pointer press behind it do nothing there. The
  save, rename, re-teach, delete and path-check controls move nothing and keep normal keyboard
  behaviour.
- The page never retries and never queues a request or a motion message. Opening any dialog
  aborts a held `goto-run` (`ConfirmDialog` already does this).
- When the state becomes `drag`, `stop_latched`, `error` or `disconnected`, the plan card is
  cleared.
- New wording tables in `frontend/src/panels/points/text.ts`: `VOID_REASON_WORDS` (keys: the ten
  void reasons of `session.md` 7); `frontend/src/panels/control/text.ts` gains the two Stop causes
  and the refusal codes of section 2 that it lacks (`at_limit`, `limits_not_configured`,
  `plan_void`, `no_end_effector`, `end_effector_down`, `not_homed`). Logic never depends on a
  message's wording.

Acceptance (vitest, against a fake store): every element and rule above; `goto-run` sends exactly
one `motion_stop` per press for each release reason of the hold controller and none without a
`motion_start`; nothing is retried; the pointer-only controls ignore keys and untrusted clicks; the
save form starts empty and sends nothing before its confirmation; the automatic plan request
happens once and only for the three end reasons; earlier UI tests still pass.

## 11. T6.14 Gripper panel and Simulator additions

| Element | `data-testid` | Behaviour |
|---|---|---|
| panel | `panel-gripper` | shown only with an end effector; disabled with the capability's message when `gripper` is not available |
| connect | `gripper-connect`, `gripper-connect-note` | **Connect gripper** (ruling 117(a)). Shown while `comms` is `not_connected` or `failed`; one `POST .../end-effector/connect` per press; while `connecting`: "Connecting to the gripper." and the button disabled. Enabled only for the tab in control, with the arm `disabled` or `enabled_unclaimed`; otherwise disabled with the reason ("Connect the gripper while the arm is disabled, before Enable."). `gripper-connect-note` reads, before the first Connect of a server run: "The gripper is not connected. Nothing is sent to it until Connect gripper is pressed."; after a loss or a failure: the words of `GRIPPER_COMMS_WORDS` for the `reason` |
| status | `gripper-comms` (`data-comms`, `data-reason`, `data-connecting`), `gripper-homed`, `gripper-grasp`, `gripper-opening`, `gripper-target`, `gripper-force-now` | from `end_effector`; the raw values in `data-*`; every value reads "-" while `comms` is not `ok`. Stale style when `age_ms` is above 2,000. While a motion runs: `gripper-paused`, "The gripper is not read while the arm moves." |
| home | `gripper-home`, `confirm-gripper-home` | `POST .../confirmations` (`gripper_home`), the server's text in a `ConfirmDialog` (warning tone), then `POST .../end-effector/home`. While `homing`: "Homing." and every gripper control disabled. A `home_failed` event shows the words of `HOME_FAILED_WORDS` in `gripper-home-result` (`data-reason`) |
| open, close | `gripper-open`, `gripper-close` | `end-effector/move` with 1000 and 0. Disabled unless `homed` |
| position | `gripper-slider` | 0 to 1000; while a pointer drags it, at most four moves a second, and the final value once on release |
| force | `gripper-force`, `gripper-force-apply` | a number box, 20 to 100 %, that shows the value read from the gripper and starts empty when none has been read (ruling 98); Apply sends `PUT .../end-effector/force` |
| note | `gripper-stop-note` | "Stop does not open or stop the gripper. Jaws that are moving finish their stroke." |
| Simulator additions | `sim-gripper-object`, `sim-gripper-remove`, `sim-gripper-reset`, `sim-gripper-silent`, `sim-hand-move`, `sim-hand-fast`, `sim-frame-change` | the fake-robot operations of section 12: place an object of a given width, remove it, power-cycle the gripper, switch `gripper_silent`, drift the arm slowly or fast while in drag mode, change the active tool frame |

Rules: `gripper-home`, the confirm button of `confirm-gripper-home`, `gripper-open`,
`gripper-close`, `gripper-slider`, `gripper-force-apply` and `gripper-connect` react to a real
pointer press only; a
key on the focused slider changes nothing and sends nothing. Every gripper control is disabled,
with the reason, without the lock, while Stop is set, while a motion or an operation is active,
and in every state in which `core.md` 7.3 refuses the command. New tables in
`frontend/src/panels/gripper/text.ts`: `GRIPPER_COMMS_WORDS` (keys: the eight `COMMS_REASONS`),
`HOME_FAILED_WORDS` (keys: `HOME_FAILURE_REASONS`), `GRASP_WORDS` (`moving`: "moving",
`at_target`: "at its target, holding nothing", `holding`: "holding an object", `dropped`: "the
object was lost").

Acceptance (vitest, against a fake store): every element and rule; before Connect the panel
shows the not-connected note and no gripper control but `gripper-connect` is enabled; the page
never sends `end-effector/connect` by itself (not at load, not after a reconnect, not after a
failure); the slider's rate limit and final value; nothing is retried; no control reacts to a key;
the force box starts empty without a value; earlier UI tests still pass.

## 12. T6.4a, T6.4b Fake robot additions (tester)

`fake-robot.md` 9 is the specification; it lists every command, register, control, fault and
snapshot field. T6.4a builds drag mode and the Modbus masters (the register commands then answer
`-1` for every address); T6.4b builds the gripper behind them. After T6.4b, `StartDrag`,
`StopDrag` and the four Modbus commands have left `unmodelled_commands`. New controls a tester
adds beyond that section are reported to the orchestrator, who has them written into
`fake-robot.md` (the practice of rulings 46 and 116(g)).

Connect gripper (ruling 117(a)) needs nothing new from the fake robot: every Modbus command is
recorded by `received()` like any other command, which is how the tests of section 8.3 criteria
11 and 12 find the first one; `modbus_masters` in the snapshot shows what is allocated.

Acceptance: each rule of `fake-robot.md` 9 with raw sockets; masters survive a dropped
connection; every Modbus command appears in `received()` in order; a `ServoJ` is ignored while
dragging; every earlier fake-robot test still passes; the standalone control line accepts each new
operation.

## 13. T6.18 Tests

### 13.1 Rules every test of M6 follows

- **Black-box against the fake robot.** A test drives the product through `RobotCore`, the API or
  the page, and observes the fake robot (`received()`, `snapshot()`). It does not read or replace
  the product's internals. The pure modules (`dh_ag145`, `points`, `drag`, `operations`, the
  manager with a scripted `RegisterLink`) are tested as units through their public signatures in
  this file.
- **Reaching inside the core** is allowed only where ruling 112(d) allows it. M6 adds no case. A
  test that believes it needs one stops and reports it.
- **Every safety-relevant test is proven by breaking the product** (rulings 112(d), 114): for each
  test of the list below the tester shows, once, that it fails when the rule it proves is removed
  from the product (the change is made in a scratch copy and not committed), and says in the
  test's docstring which change made it fail. The list: section 7 criteria 1 and 2 (no exchange
  before `connect`, none again after a failure); 8.1 criteria 3, 5 and 8; 8.2 criteria 1, 3, 4, 6,
  7, 8, 10 and 11; 8.3 criteria 3, 4, 6, 8, 9, 10 and 11; 8.4 criteria 2 and 3; 9.2 criteria 2
  and 3; 9.3 criterion 4; 9.4 criteria 1, 2 and 5; the two property tests on writes and masters;
  `test_phase_lock_phase4.py`.
- **The three changes of ruling 117 each have tests of their own:** Connect gripper (a): section
  7 criteria 1, 2 and 8, section 6 criterion 7, 8.3 criteria 5, 7, 8, 11 and 12, 9.3 criteria 3
  and 4, section 11's acceptance, E54; Take Over refused in drag mode (b): 9.2 criteria 3 to 5,
  E55; the calibration bound to its setup (c): 8.4 criteria 1 to 4.
- **Timing tests are `serial`**: every test with a bound in seconds on the product's reaction
  (8.2 criteria 5 to 7, 8.3 criteria 4, 9, 11 and 12, 9.2 criterion 2, 9.4).
- **An intermittent failure is never called load** unless the stall section of the failing test's
  report shows the stall (ruling 82).
- **The gate is the suite on the development machine** (`python scripts/run_tests.py`, the frontend
  checks, the browser tests in `tests/e2e`), with one and with two fake robots. GitHub Actions is
  started only before the tag (ruling 70).
- Tests never open a connection outside localhost; no `TestClient`; warnings are errors.
- `tests/unit/test_robot_day_structure.py` expects Phases 0 to 3 today; T6.17 adds Phase 4 and
  the tester changes that expectation in the same merge (ruling 117(f)), with the rule that
  Phase 4 never has a tool send a robot command.

### 13.2 Files

| File | Proves |
|---|---|
| `unit/robot/test_modbus_wire.py`, `test_dh_ag145.py` | T6.1 |
| `unit/core/test_points.py` | T6.2 |
| `unit/api/test_models.py`, `test_strict_requests.py` (extended) | T6.3 |
| `unit/core/test_drag.py`, `test_operations.py` (extended), `test_state_table.py` (extended, the row of `gripper_connect` included), `unit/safety/test_gate.py` (extended), `unit/core/test_capabilities.py` (extended), `test_external.py` (extended) | T6.5 |
| `unit/core/test_calibration.py`, `unit/tools/test_characterise.py`, `test_characterise_selection.py` (extended), `integration/test_calibration_core.py` (extended) | T6.19 (section 8.4) |
| `unit/session/test_control_lock.py` (extended) | 9.2 criterion 5 |
| `unit/core/test_end_effector.py` | T6.7 |
| `unit/tools/test_check_path.py`, `integration/test_check_path_recording.py` | T6.6: the pure function on built rows, and on recordings made from the fake robot (a straight go-to passes; a path bent 2 mm fails; a drifting drag recording fails) |
| `unit/test_forbidden_commands.py`, `test_layering.py` | extended: the Modbus and drag command names appear as command text only in `backend/robot`; no literal 768 to 773, 1024, 1026 or 165 reaches a write; `open_at_1000` is read only in `dh_ag145.py`, the config model and the manager's confirmation; `backend/core/drag.py` imports no clock and no I/O |
| `unit/test_page_words.py` | the keys of the page's tables equal the server's names: `VOID_REASON_WORDS` against `VOID_REASONS` plus `tool_changed`; `GRIPPER_COMMS_WORDS` against `COMMS_REASONS`; `HOME_FAILED_WORDS` against `HOME_FAILURE_REASONS`; `STOP_CAUSE_WORDS` contains `DRAG_STOP_CAUSES`; `GRASP_WORDS` against `GRASP_NAMES` |
| `property/test_gripper_writes.py` | for any sequence of gripper commands, faults and robot states: every `SetHoldRegs` the fake receives targets 256, 257 or 259 with an allowed value; every one is followed by its read-back before the next write; none is sent while the Stop latch is set, during a stream or from a Stop-class path |
| `property/test_modbus_masters.py` | for any sequence of link drops, session resets, failures and restarts: at most one master is held by the server; after an orderly shutdown with the dashboard link up, none; and whatever was leaked, a later start reaches `comms` `ok` |
| `property/test_point_tokens.py` | a go-to plan runs at most once and only for the point revision, frames, position, epoch and client it was planned for (`PLAN.md` items 17, 26; invariant I8) |
| `property/test_goto_paths.py` | for random pairs of reachable points and random speed fractions and caps: the joint plan's joints stay proportional; the linear plan's samples lie on the line; a simulated run keeps every cap, never trips the guard's step bound, and starts within `START_TOL_DEG` plus one step bound (invariants I1, I3, I5, I10 for go-to) |
| `property/test_drag_never_streams.py` | for any interleaving of drag, jog, plan and Stop commands: no `ServoJ` is received while the fake reports `drag_status == 1` |
| `integration/test_goto.py` **x2** | 8.1 criteria 1 to 5, 7 |
| `integration/test_points_api.py` | 8.1 criterion 6; 9.1 |
| `integration/test_drag_mode.py` (named so because two test modules may not share a basename) | 8.2 criteria 1 to 5, 8, 10, 11; 9.2 criteria 1 to 4 |
| `integration/test_gripper.py` **x2** | 8.3 criteria 1 to 6, 11 and 12; 9.3 |
| `integration/test_shutdown_phase4.py` | 9.4 |
| `integration/test_phase_lock_phase4.py` | 8.1 criterion 8, 8.2 criterion 10, 8.3 criterion 10, at `passed` 2 and 3 on a robot that is not simulated (the fake robot on localhost, passed to the runtime as a real one, as the Phase 2 and 3 lock tests do) |
| `faults/test_gripper_faults.py` | 8.3 criteria 7 to 9 and every gripper fault of `fake-robot.md` 9 during open, poll, home and move: the gripper ends `ok` or `failed` with the documented reason, nothing hangs, a Stop issued meanwhile is written within 1.1 s |
| `faults/test_drag_faults.py` | 8.2 criteria 6, 7, 9; each drag fault; a link drop, an alarm and the E-stop in drag mode; the server process killed in drag mode and started again (the state, then Stop) |
| `faults/test_goto_faults.py` | each motion fault of `motion.md` 6 provoked during a go-to gives the same cause, latch kind and record as during a jog (a table-driven reuse of the M5 fault cases) |
| `sim/` | section 12 |
| `e2e/` | below |

### 13.3 Browser tests (added to `tests/e2e/`)

| Id | Scenario | Expected |
|---|---|---|
| E41 | save two points; check a joint path and hold `goto-run` from one to the other | the save dialog shows the position; the card shows duration and speeds; the arm arrives; `goto-status` `arrived` with its error; `point-here` on the target row |
| E42 | hold a linear go-to, release half way, hold again | stops; a new plan appears once; "Hold to continue"; arrives; the `tcp-*` readouts stayed on the line within 0.2 mm |
| E43 | re-teach a point while its plan is ready | `goto-run` is refused with the point-changed words |
| E44 | change the active tool frame in the simulator | the point shows "frames differ" and its path buttons are disabled; a plan made before the change is refused `frames_changed` |
| E45 | drag toggle | the confirmation text; `topbar-state` `drag`; jog and go-to disabled; the simulated hand moves the arm; toggle off; a jog then starts from the new position |
| E46 | drag on, close the holding tab | within 6 s the other tab shows drag mode off and the notice |
| E47 | Stop while drag mode is on | `stop_latched`; the toggle shows off; Clear Stop returns to `enabled_idle` |
| E48 | gripper | Connect gripper; "not homed"; Home with its confirmation; Open, Close, slider; an object gives "holding an object"; removing it gives "the object was lost" |
| E49 | Stop while holding an object | `stop_latched`; `gripper-grasp` still `holding`; gripper controls disabled until Clear Stop |
| E50 | gripper silent (`error`) | `gripper-comms` `failed` with the cable words; nothing is sent to the gripper by itself afterwards; with the fault cleared and the arm disabled, Connect gripper brings it back |
| E54 | Connect gripper | at load the panel shows the not-connected note and the fake robot has received no Modbus command; one press connects; after the dashboard connection is dropped in the Simulator panel (`sim-drop-dashboard`) the note says the connection was interrupted and nothing is sent until the button is pressed again |
| E55 | Take Over in drag mode | with drag mode on in tab 1, Take Over in tab 2 shows "drag mode is on: end it in the tab that has control, or press Stop" in `lock-message` and changes nothing; tab 2's Stop ends drag mode; tab 1 closed in drag mode: drag mode ends and tab 2 can take control |
| E51 | keys | with the Phase 4 panels present no key starts a go-to, toggles drag mode or moves the gripper; Space and Enter on the focused controls of section 10 and 11 do nothing; E15 still holds |
| E52 | layout at 1280 and 1920 px | the Points and Gripper panels sit in one row below jog and viewer; nothing overlaps; Stop stays on top of every Phase 4 dialog |
| E53 | a whole session without the Simulator panel's robot controls: power on, enable, jog, save two points, go-to both ways by both paths, drag, re-teach, connect the gripper, home, grasp, move with the object, release, disable | completes; every command the fake robot received is on the allow-lists; `unmodelled_commands` is empty |

### 13.4 The checklist walked against the fake robot

The orchestrator walks the checks of section 14 in a real browser with `--sim` before the phase is
called ready, using the Simulator panel for the hand, the object and the faults.

## 14. T6.17 Guides, and the Phase 4 section of `docs/robot-day.md`

T6.17 writes the Phase 4 section in the form of the Phase 3 section: the rules for the whole
phase, the table of every command the robot receives, Prepare, Run, the numbered checks, the
results sheet, and marking the phase as passed. **Nothing the operator runs is pasted code**
(rulings 106, 107): every figure that decides a check comes from the page or from a tested tool
(`check_path`, `check_speeds`). The operator guide and the troubleshooting tables gain every
message, cause and code of section 2.

**Rules of the phase** (beside those of Phase 3): every go-to starts at 5 % Dashboard move speed;
for every drag check a second person stands at the physical E-stop, because the operator has one
hand on the arm and one on the mouse; nobody's fingers are between the jaws when Home, Open or
Close is pressed; the first object grasped is soft and worthless.

**Prepare** (beside Phase 3's): start the dashboard once with the arm as Phase 3 left it. If the
page shows the notice that the motion calibration cannot be used because it does not record the
payload and the tool reach (a calibration applied before T6.19, section 8.4), stop the dashboard,
run `characterise report` on the diagnostics zip of the Phase 3 characterisation run and then
`characterise apply` on the document it wrote, and start again: the notice is gone. Neither tool
sends anything to the robot. If the notice says that the payload or the reach differs, the
configuration was changed since Phase 3: the characterisation run of Phase 3 is repeated with
the present configuration before the checks of this phase begin.

**Commands the robot receives in this phase,** beside those of Phase 3: `StartDrag()` and
`StopDrag()` (the toggle, the drag rules, Stop, exit); `ModbusCreate(127.0.0.1,60000,1,1)`,
`ModbusClose(n)` and the first `GetHoldRegs(...)` (**only after Connect gripper was pressed**:
until then the Log shows no Modbus command at all, also after Phase 3 was marked as passed);
`GetHoldRegs(n,512,3,U16)` about twice a second once Connect gripper has connected it, without a
further click;
`ModbusClose(n)` at exit; `SetHoldRegs(n,256,1,{1},U16)` (Home), `SetHoldRegs(n,257,1,{f},U16)` (force),
`SetHoldRegs(n,259,1,{p},U16)` (position). `PositiveSolution` and `InverseSolution` now also when
a path to a point is checked. Anything else in the Log is a failure.

**The checks, in this order.** Each names what must be seen; "write down" items go to the results
sheet and are the measurements of section 17.

| # | Check | What must be seen |
|---:|---|---|
| 1 | Start with the arm disabled; read-only | The Points and Gripper panels appear. The Gripper panel reads "The gripper is not connected. Nothing is sent to it until Connect gripper is pressed." **The Log shows no Modbus command**, now and after two minutes. The arm state is unchanged |
| 2 | **Connect gripper**, with the arm disabled: the first Modbus command this robot receives from the dashboard, pressed with the go-ahead of the person leading the test. Then save diagnostics | The Log shows `ModbusCreate(127.0.0.1,60000,1,1)` and the first reads, nothing else. `gripper-comms` reads `ok`; or `failed` with a reason (then stop: the gripper checks cannot pass, and the dashboard sends nothing more to the gripper by itself). The arm state is unchanged; the jaws do not move. Write down: the index returned, whether a cleanup was needed. From `end_effector.json` in the diagnostics: exchange times, median at most 50 ms, none above 200 ms; write down both figures |
| 3 | The first Modbus write, moving nothing: Apply the force already shown | The Log shows one `SetHoldRegs(n,257,...)` and its read-back. The jaws do not move. `gripper-force-now` is unchanged |
| 4 | Save two points with the arm disabled, rename one, delete and save it again | The dialog shows the position; the list shows it; a restart of the dashboard shows the same points. No command to the robot beside the read-only ones |
| 5 | Enable; jog to a first place, save A; jog 20 to 30 deg on two joints, save B | Two rows; "arm is here" on B |
| 6 | Check the joint path to A; read the card | Duration and tool speed are plausible for 5 %. No motion yet |
| 7 | Hold `goto-run` to A at 5 %; release after about 2 s; hold again to the end | The arm stops within the stop distance of Phase 3 and stays; a new plan appears; the second hold arrives; "Arrived (within x deg)". Write down x (pass mark, *provisional*: at most 0.1) |
| 8 | The same back to B; then both ways at 25 % | As check 7. No fault, no `ResetRobot()` in the Log |
| 9 | Every other way a go-to ends: the pointer leaves the window, the window loses focus, Stop during a go-to (a second person presses it) | Each stops the arm; after Stop the planned stop is seen first and the Log shows no `ResetRobot()` |
| 10 | Linear path B to A at 5 %, with a recording running from before the press to after "Arrived" | The path is refused with its reason, or runs. If the orientation is not verified yet, the page says how many poses are missing: do check 14 first, then return here |
| 11 | `check_path line` on that recording | `Result: PASS`: deviation at most 1.0 mm (`PLAN.md` section 6). Write down the figure. Repeat at 25 % |
| 12 | Home the gripper: nothing between the jaws, hands away | The dialog text; the jaws open fully; `gripper-homed`. **Check by eye that the jaws are open** before anything else. Write down: how long it took, the position shown |
| 13 | Open, Close, the slider, without an object | The jaws follow; the opening shown matches what is seen (closed at 0, open at 1000) |
| 14 | The first drag mode: second person at the E-stop; a hand on the arm; a recording running; toggle on, hold the arm still for 5 s, move it slowly by 10 cm, hold still, toggle off | `topbar-state` reads `drag` from the toggle to the toggle and nothing else; the arm does not jump at either toggle; after the toggle it holds. If anything else is shown: press Stop, let go when the arm holds, and report. Save diagnostics. Write down from the recording and the status panel: the robot mode, `drag_status`, `enable_status`, the queue flag and the robot speed ratio before, during (still and moving) and after |
| 15 | Drift: drag mode on, the arm brought to rest, hands off but close, start a recording, wait 12 s, stop the recording, then take the arm again | `check_path drift` on the recording: `Result: PASS` (at most 2 mm and 0.2 deg in 10 s). If it fails: toggle off, and see the payload note below |
| 16 | The drag rules, one at a time: move a joint by hand towards its limit margin; release control in the top bar while drag mode is on. Then, with drag mode on again, press Take Over in a second browser tab | Drag mode turns off with its notice each time; after the first, a jog inward works. The Take Over is refused with "drag mode is on: end it in the tab that has control, or press Stop", drag mode stays on, control stays with the first tab, and the Log shows no command for it |
| 17 | Stop while drag mode is on (the second person presses it) | The arm holds at once; the Log shows `StopDrag()` and no `ResetRobot()`; Clear Stop returns to "Ready." |
| 18 | Save a point in drag mode; toggle off; check a joint path to it from elsewhere and run it | The point is stored where the hand put the arm; the go-to arrives |
| 19 | Grasp an object: Close on it at the lowest force | `gripper-grasp` reads "holding an object"; write down the opening shown |
| 20 | With the object held: a go-to at 5 %; then Stop; Clear Stop; Disable; Enable | The object stays held through all of it; the gripper status is not read during the motion and returns after it; no `SetHoldRegs` in the Log |
| 21 | With the object held: close the dashboard (the window), start it again, press Connect gripper | The object stays held throughout; the Log of the exit shows `ModbusClose`; after the start the panel reads not connected and the Log shows no Modbus command until the press; after it `gripper-homed` is shown without a new Home. Write down the index returned |
| 22 | Open; the object is released | "the object was lost" or "at its target", as the gripper reports; write down which |
| 23 | A normal work session from start to finish without DobotStudio Pro after the mode switch (`PLAN.md` section 6) | Completes. Save diagnostics |
| 24 | Only with the go-ahead of the person leading the test: the server process killed while drag mode is on (a hand on the arm, second person at the E-stop), then started again | The arm stays compliant and held by the controller; after the start the page says the arm is in drag mode this session did not start; Stop turns it off; write down what the arm did meanwhile |
| 25 | Only with the go-ahead, and only if the user chooses: with the arm disabled, the gripper's cable unplugged while it is connected; then Connect gripper pressed once with the cable still out; then the cable back and Connect gripper again | Write down what the Log shows for the Modbus commands and how long each takes; `gripper-comms` `failed` with its reason, and no Modbus command by itself afterwards; if the dashboard reconnects to the robot, write that down; with the cable back, Connect brings `ok` |

**Payload note for check 15.** Drift means the payload's centre of mass or mass is wrong for this
gripper (`PLAN.md` open question 2). The payload is edited in the control panel and takes effect
at the next start. A changed payload or reach makes the Phase 3 calibration a calibration of
another setup: at that start the dashboard says that the motion calibration cannot be used and
that the provisional values are in force (ruling 117(c)), and the characterisation run of Phase 3
is repeated with the new values (`gripper.md` 10, `motion.md` 16). Whether 1.3 kg is the right
mass for this gripper is the owner's to settle (ruling 117(e)); this check is what shows it.

**Passing.** Checks 1 to 23 all pass, or are marked "not done" with a reason the reviewer accepts;
checks 24 and 25 may be left out. Then `phase pass 4`.

## 15. Changes to existing specifications

Made by T6.0b in the documents named; listed here so that each package knows what moved.

- `gripper.md`: rewritten. The manager runs on a thread of its own and makes one exchange per
  dashboard job; no exchange during a stream or a Stop sequence; the master is kept across a
  session reset with the link up; the direction confirmation is stored (rulings on M4-M6); Home
  only for a gripper that opens to home; drag mode's ownership survives a session reset; the
  session rule; `drag_stop_failed`; what Stop does in drag mode.
- `core.md`: 3.1 (`drag` needs limits), 3.3, 4.1 (threads as built, plus `cr3-ee`), 4.3 (the rest
  rule of ruling 4), 4.4 (Modbus jobs; the owed reset), 4.5, 5 (views as built), 6.2 (rulings 7,
  59, 68; drag), 7.2 (D10, D16), 7.3 (G12), 7.4, 7.5 (session reset), 7.6, 9, 12; config key
  `open_at_1000`.
- `motion.md`: 3 (rulings 33, 114(d), 114(f)), 6 (go-to), 7 (R10), 12 (rulings 114(a) to (e),
  116(d), (f); the drag latches), 13 and 14 (go-to as built; rulings 39 and 66), 16 (rulings
  114(g), 115(e)), 18, 19 (I12).
- `session.md`: 5, 7, 9, 10.1. `api.md`: 1, 2, 5, 6.3 (rulings 115(f), 116(e)), 7, 8.
  `protocol.md`: 4.3, 4.4, 10. `fake-robot.md`: 2, 6, 9. `tools.md`: 10 (ruling 116(a)) and 12
  (`check_path`). `README.md` of the architecture: the index names `gripper.md`.

Made by T6.0c for ruling 117, on top of the above:

- (a) Connect gripper. `gripper.md` 2 (`CONNECT_TIMEOUT_S` replaces the two reopen schedules), 3
  (rewritten as "Connect gripper and the Modbus master": the command `gripper_connect`, its
  admission, refusals, time limit, a link lost during it; "how long connected lasts" after a
  session reset, a lost link, a power-off, a failure, shutdown and a restart; leftover masters),
  4 (nothing is tried again by the server; the reasons `connect_timeout`, `link_lost`,
  `powered_off` and the message of each; the note before the first Connect), 5 (polls begin only
  after a Connect), 8 (the first Modbus command of all is Connect's `ModbusCreate`). `core.md` 3.1
  (the `gripper` row of the phase lock), 4.4 (no Modbus job before Connect), 5
  (`EndEffectorView.connecting` replaces `retry_at_ns`), 7.3 (the twenty-fourth command
  `gripper_connect`, guard G13, `busy` during a connect, the Stop-latch refusal), 7.4 (its row),
  7.5 (no new master by itself after a lost link). `api.md` 4 (the route
  `POST .../end-effector/connect` and its note; "four end-effector routes"), 5.2
  (`EndEffectorState.reason` gains three values, `connecting` replaces `retry_in_s`), 7 (the
  `end_effector` event kinds `connecting` and `disconnected`).
- (b) Take Over refused in drag mode. `session.md` 5 (the take-over row split: the refusal with
  `state_refused` and its words, what "in drag mode" means, a pending take-over, every grant;
  the drag-mode clause of the halt row removed); `gripper.md` 11.4 (the Take Over row; the
  fault-latch row no longer names a take-over's `halt_failed`); `api.md` 2 (the `lock_held`,
  `halt_failed` row names the refusal).
- (c) The calibration bound to its setup. `motion.md` 16 (the document records `payload` and
  `tool_reach_mm` in `measured`; tolerances; `report`, `apply` and "Loading"); `core.md` 3.2 (what
  `calibration_unusable` covers); `gripper.md` 10 (the payload bullet).
- (f) `session.md` 10.1: the total of 4.0 s is the cap on every step.
- `fake-robot.md` is not changed: Connect gripper needs no new control (`received()`,
  `drop_connections`, `set_joint_speeds` and the faults of section 9 cover its tests).
- Not changed, because the orchestrator owns them: `PLAN.md` (section 3 still says the mass is
  the datasheet weight; section 4 says "Confirmations: enabling, gripper homing, drag mode",
  which stands; **item 7 says that at a reconnect "the gripper's Modbus master is re-created"**,
  which since ruling 117(a) happens only when the operator presses Connect gripper) and
  `BOARD.md`.

## 16. Definition of done

The commands of M4 section 11. Milestone 6 is done when: every criterion above is met and has a
test; every test of the list in 13.1 was shown to fail on a broken product; the suite, the
frontend checks and the browser tests pass on the development machine with one and two fake
robots, and `scripts\test.bat` on the bench PC; the walk of 13.4 is complete; the Phase 4 section
of `docs/robot-day.md` exists with every check of section 14; the reviewer's findings are
resolved. On a real robot the server refuses every Phase 4 command, and sends no drag and no
Modbus command, until `phase pass 3` has been typed at the PC.

## 17. What the Phase 4 robot test must find out

Facts that are in neither the vendor documents nor `PLAN.md`. Each is written down in the check
named and decides whether a *provisional* value or an assumption of `gripper.md` stands.

| # | Unknown | Check | If it differs from the assumption |
|---:|---|---:|---|
| 1 | Does `ModbusCreate(127.0.0.1,60000,1,1)` reach the gripper on this controller; which index; were masters left by other software | 2 | the open procedure's cleanup already covers leaked masters; a refused create stops the gripper checks |
| 2 | How long a Modbus exchange takes | 2 | the polling periods are revised |
| 3 | What the controller answers, and after how long, when the gripper does not respond | 25 | decides whether the timeout class ever occurs (a Connect or a poll that costs the dashboard link) |
| 4 | Whether a master, the gripper's initialisation and its grip survive: a dashboard reconnect, Disable, the server's exit (`ModbusClose`), a restart | 20, 21 | `gripper.md` 3 and 5 |
| 5 | How register 256 reads during homing and for how long; where the position register ends | 12 | `HOME_START_TIMEOUT_S`, `HOME_TIMEOUT_S`, step 3 of the home; `open_at_1000` |
| 6 | Whether 1000 is open (by eye) | 12, 13 | `open_at_1000: false`, then Home again |
| 7 | What the gripper reports after an object is released by opening, and at which opening it reports `holding` | 19, 22 | wording only |
| 8 | What the feedback reports in drag mode: `robot_mode`, `drag_status`, `enable_status`, the queue flag, the speed ratio, at rest and while moved | 14 | `gripper.md` 11 assumes mode 6, flag 1, enabled 1, nothing else changed; D10 and R10 already hold for another mode; a changed `enable_status` or speed ratio needs a revision before drag mode is used further |
| 9 | Whether `StartDrag()` needs an enabled arm and how long both commands take to show in the feedback; whether the arm jumps at either | 14 | the 3 s of the operations |
| 10 | Drift in drag mode with the configured payload | 15 | the payload; `PLAN.md` open question 2 |
| 11 | What the arm does in drag mode with no server | 24 | the known limit of `session.md` 10.1 |
| 12 | The arrival error and the straightness of a linear path on the real arm; the planning time of a long line | 7, 8, 10, 11 | the provisional pass marks; `PLAN_TIMEOUT_S` |
| 13 | Whether hand-guided poses verify the orientation convention (the quaternion is populated) | 10, 14 | without it linear paths that turn the tool stay refused (rulings on M4-M6) |
| 14 | Which mass is right for this gripper: the 1.3 kg of decision 25 or the 1.2 kg of the maker's AG-145 manual | results sheet | the payload |

Not provoked at the robot, and therefore unknown until they happen: what `ResetRobot()` and
`DisableRobot()` do to an arm in drag mode (the escalation of a Stop whose `StopDrag()` was
ignored), what the controller does on an alarm in drag mode, and whether the reserved Stop
connection is answered while a Modbus exchange is in flight. Each ends, by the rules above, at the
next rung of the Stop sequence or in `ERROR`; the physical E-stop is the safety device.

## 18. Decisions

The record of what was decided for this milestone: the architect's choices of T6.0b, accepted by
ruling 117 except where it changed them, and the ruling's own decisions. Each names the place
that specifies it.

**Choices of the revision that stand** (ruling 117, first sentence).

1. **The gripper manager runs on a thread of its own and makes one exchange per dashboard job**
   (`gripper.md` 1; section 7). A `Job` as built carries one command string; a thread like the
   planning thread keeps the open, home and write procedures sequential and adds about 200 lines
   to `robot_core.py` instead of a reply-routing mechanism.
2. **No Modbus exchange during a stream or a Stop sequence** (`gripper.md` 4). The grasp status
   is not updated during a go-to (a drop is reported when the motion ends); a gripper cable that
   fails while the wrist moves cannot delay a Stop command or cost the dashboard link mid-motion.
   To be revisited only once the robot test has shown the exchange times (section 17, row 2).
3. *Changed by ruling 117(a): see the first item of the next list.*
4. **The master is kept across a session reset while the dashboard link stays up**; it is closed
   at shutdown step 5 (`gripper.md` 3, "How long connected lasts"; `core.md` 7.5).
5. **Home is refused for a gripper set to home by closing** (register 769 = 1; `gripper.md` 7).
   Closing to home drives the jaws shut on whatever is between them, and the maker's default is
   opening.
6. **Home needs register 256 to read 1 at least once** (*provisional*; `gripper.md` 7, step 3).
   The first Home at the robot decides (section 17, row 5).
7. **Drag mode of ours survives a session reset; the server then ends it itself** (rule 4,
   `gripper.md` 11.3) once the links are up.
8. **A `drag_stop` that fails latches Stop (`drag_stop_failed`)**, and the two drag latches start
   at the planned-stop rung (`gripper.md` 11.1, 11.4; `motion.md` 12): there is no `ServoJ`
   target to clear, and `StopDrag()` is the first thing to send. The ladder goes on to
   `ResetRobot()` and `DisableRobot()` if drag mode stays on.
9. **For the Stop sequence an arm still in drag mode is never "at rest"** (`motion.md` 12).
10. **Stop sends `StopDrag()` also for drag mode this session did not start**, when `drag` is
    granted (`gripper.md` 11.4). It is the only way out of that state from the dashboard.
11. **`DRAG` is derived from `drag_status` as well as from mode 6, and the gate gains R10**
    (`core.md` 7.2, `motion.md` 7). The vendor documents do not say what the mode reads while a
    hand moves the arm.
12. **`drag_start` needs configured limits and every joint inside its soft range** (`gripper.md`
    11.1).
13. **No tool for the first `StartDrag()` or the first gripper write**; one new tool,
    `check_path` (`tools.md` 12). The first gripper write is a force write that moves nothing
    (section 14, check 3).
14. **Points of simulated robots live in a file of their own, and a point belongs to a robot id
    at a host** (section 4).
15. **`arrival_error_deg`** in the motion record and event says what "arrived" achieved; the
    server does not judge it (section 8.1).
16. **After a release short of the point the page asks once for a new plan by itself** (section
    10, "continue"). Ruling 117(d): consistent with ruling 48, because a plan moves nothing and
    the motion still needs a held pointer; exactly one automatic request per ended motion.
17. **Gripper controls, the drag toggle, Connect gripper and their confirm buttons are
    pointer-only**, extending ruling 48 to everything that changes the robot's state (sections 10
    and 11).
18. **Shutdown step 3 runs together with step 2**, and a robot whose drag mode did not end is
    handled in step 4 like one whose halt failed (`session.md` 10.1; section 9.4).
19. **API packages are graded standard**, as T4.8 and T5.11 were, except T6.12, which changes who
    may take control (`control_lock.py`) and is safety-critical (section 1).

**Ruling 117's changes and decisions.**

- **(a) The dashboard never creates the Modbus master by itself** (replaces choice 3). The
  Gripper panel's **Connect gripper** (`gripper-connect`) sends `POST .../end-effector/connect`,
  which submits the twenty-fourth command, `gripper_connect` (`core.md` 7.3, 7.4; `gripper.md`
  3): lock holder, capability `gripper`, an end effector configured, only in `DISABLED` and
  `ENABLED_UNCLAIMED`, not while Stop is latched, `busy` during an operation, a connect or a
  home; it runs the open procedure and ends `ok` or `failed` within `CONNECT_TIMEOUT_S`. Until
  it has been pressed in this server run no Modbus command of any kind is sent, and the panel
  says so. After a lost link, a power-off, a gripper failure or a restart the operator presses
  it again; the server tries nothing again by itself; masters left by an earlier run are freed
  by the cleanup of the open procedure. Specified in sections 2, 5, 6, 7, 8.3, 9.3, 11, 13 and
  14 (check 2 is the deliberate first Modbus command at the robot) and in the documents listed in
  section 15.
- **(b) Take Over is refused while drag mode is on**, ours or not, with `state_refused` and "drag
  mode is on: end it in the tab that has control, or press Stop" (`session.md` 5; section 9.2,
  T6.12, which owns `backend/session/control_lock.py`). Stop stays available to every tab and
  ends drag mode; a holder that has gone away is covered by the lock-free rule (rule 3), after
  which Take Over is possible. The `halt_failed` path of a take-over in drag mode no longer
  exists.
- **(c) A calibration is bound to the payload and the tool reach it was measured with**
  (`motion.md` 16; section 8.4, T6.19 in wave A). `apply` refuses a mismatch; the loader treats a
  mismatch, and a document made before the change, as unusable (provisional values, the `error`
  notice `calibration_unusable`), as ruling 95 does for the cap.
- **(d)** Choice 16 stands (above).
- **(e) The gripper's mass** (`PLAN.md` 1.3 kg, the maker's AG-145 manual 1.2 kg) is the
  owner's to settle; the configured value stays, and the drift check of the Phase 4 robot test
  shows whether it is right (section 14, check 15; section 17, rows 10 and 14). **Whether a
  master survives the dashboard connection that made it** stays tagged *assumed* (`gripper.md`
  3, `protocol.md` 4.4) and is recorded by check 21. **The two panels** are specified by sections
  10 and 11 until `ui.md` is written; they move there with follow-up F17.
- **(f) Found in passing, fixed by the packages named:** the module docstring of
  `robot_core.py` (T6.8, section 8.1 criterion 9); `routes_motion._refused` naming `step` for
  every `phase_locked` refusal (T6.10, section 9.1 criterion 6);
  `tests/unit/test_robot_day_structure.py` knowing Phases 0 to 3 only (T6.18 with T6.17, section
  13.1); `session.md` 10.1 now says that the total of 4.0 s is the cap on every step, as the code
  does (T6.0c; T6.16 builds to it, section 9.4).

**Open, for the orchestrator** (owned by it, not settled by this file): `PLAN.md` item 7 still
says that a reconnect re-creates the gripper's Modbus master; since ruling 117(a) that happens only
when the operator presses Connect gripper (section 15).

## 19. T6.20 Stop commands behind an unanswered command

Added after wave D (BOARD.md ruling 127). It corrects how the Stop sequence's commands
(`StopDrag()`, `ResetRobot()`, `DisableRobot()`) are carried over one or two dashboard connections
when the controller does not answer one of them. The binding text is `core.md` 4.4 (the rule),
7.3 (guards G2 and G4, the outstanding `DisableRobot()`) and `motion.md` 12 (times, invariant,
limits); this section gives the finding, the decisions with their reasons, the packages, the
acceptance criteria and the tests. Nothing here makes the software Stop a safety function: the
physical E-stop is the safety device, and the E-stop instruction is still what the sequence ends
in when its commands do nothing.

### 19.1 The finding

Measured on the fake robot by T6.16b. Times in seconds from the latch (the last row: from the
shutdown request); the number in brackets is the fake robot's connection number.

| Case | Commands that arrived | The rungs were due |
|---|---|---|
| operator's Stop in drag mode, `StopDrag()` never answered, one connection | stopdrag(1) 0.0; resetrobot(2) 2.221; disablerobot(2) 2.519 | reset 1.519, disable 2.519 |
| the same, with the reserved Stop connection | stopdrag(2) 0.0; stopdrag(1) 2.003; disablerobot(3) 2.52; `ResetRobot()` never written | reset 1.519, disable 2.519 |
| fault latch, arm moving, `ResetRobot()` never answered, one connection | resetrobot(1) 0.0; disablerobot(2) 2.209 | disable 1.008 |
| the same, with the reserved Stop connection | resetrobot(2) 0.0; resetrobot(1) 2.002; disablerobot(4) 4.221 | disable 1.018, E-stop instruction 2.518 |
| shutdown in drag mode, with the reserved Stop connection | stopdrag(2) 0.502; stopdrag on the main connection 2.503; disablerobot(4) 3.018; `ResetRobot()` never written | reset 2.018, disable 3.018 |

Why, in the code as built to rulings 3, 8, 19, 85 and 86: (1) a Stop job was queued to the
reserved connection whenever that connection was up, also while it waited for the reply to an
earlier Stop command, so the next rung's command waited behind the unanswered one for its 2.0 s;
(2) at that timeout the unanswered command was handed to the main connection, in front of the
waiting rung, written again, not answered again, and the main connection waited another 2.0 s with
the rung's command behind it; (3) the reserved connection, up again 0.2 s later, carried the
following rung on time and overtook the held one; (4) when the main connection was free the
sequence was at rest and the held jobs were dropped, or, in the fault case, `DisableRobot()`
arrived 3.2 s late, after the E-stop instruction, the arm moving all the while. In the fault case
the reserved connection made the disable 2.0 s later than one connection alone. No ruling covered
a job queued behind an unanswered one, or a command written again holding the other connection.

Three passages contradicted what was measured, or each other, and are corrected: `core.md` 4.4 said that with the
reserved connection Stop jobs "never wait"; `gripper.md` 11.4 said the two commands of a fault
latch in drag mode go "on one connection", `motion.md` 12 that they go on the reserved one when it
is up. Ruling 116(d) ("a reset counts as written once it reached the connection") had already been
corrected by 116(f) ("when its exchange has ended"); 116(f) is the one that holds.

### 19.2 The rule and why

The rule is `core.md` 4.4, "Carrying `STOP` jobs". In the order an implementer meets it:

| # | Rule |
|---|---|
| R1 | **One queue.** Every `STOP` job goes into the robot's one Stop queue, with one connection or two, link up or down (ruling 85), carrying the number of its latch. The order is the order of issue. Both workers are woken |
| R2 | **Claim.** A worker claims only the head, only when its connection is up and has no request in flight, and before it takes any other job (the reserved worker also before it starts a poll). One state-lock section: drop the head, with a log line, if Stop is not latched or the job's latch is not the current one (ruling 86), and look at the next; apply R3 and R4; otherwise remove the job, record it as claimed (latch, command, connection) and the connection as busy; for `ResetRobot()` set the fence in the same section (ruling 83). After the section: the fence wait, the second check of ruling 86 (a job no longer wanted is released, dropped and logged), the time of writing recorded, then the transport call |
| R3 | **Which connection.** The table of `core.md` 4.4. The main worker does not claim while the reserved connection is up and has no request in flight; "up" and "in flight" of the reserved connection are kept under the state lock, and a worker that ends an exchange records the end and makes its next claim in the same state-lock section |
| R4 | **Order wait.** The head is not claimed while an earlier job of the same latch is claimed and neither its exchange has ended nor `STOP_ORDER_WAIT_S` (0.1 s) has passed since its time of writing; a claimed job not yet written (the fence wait) holds the next one |
| R5 | **End of the exchange**, one state-lock section, by the transport's outcome: never written (no exchange, `send_failed`): back to the head, not counted. `reply`: done. `timeout`: done, never written again. `closed`: back to the head if this was its first write, else done. The claim is released and the other worker woken |
| R6 | **Going back** to the queue is refused, and the job dropped with a log line, when the sequence has reached `AT_REST` or the job's latch is gone (rulings 8 and 19), except the owed reset. Ruling 8 itself is unchanged: at the main link's reconnect the waiting jobs are dropped at rest, except the owed reset |
| R7 | **Owed reset** (rulings 114(a), 116(f)): owed from its queueing until its exchange has ended with `reply` or `timeout`, or with `closed` on its second write. Never written, or `closed` on its first write: still owed |
| R8 | **Clear Stop** is refused with `stop_in_progress` while a job of the current latch is claimed and its exchange has not ended, and while a `DisableRobot()` of the sequence is outstanding (19.3) |
| R9 | **The reserved connection** carries `STOP` jobs and its own `RobotMode()` (up-check, poll) and nothing else; its allow-list is unchanged |
| R10 | **The sequencer is untouched**: rungs are entered and timed from the latch whatever the commands do |
| R11 | **Waking.** A job put or put back, the end of an exchange, and a connection coming up or going down each wake both workers. A worker that finds the head held only by R4 sleeps with `time.sleep` to that absolute `perf_counter` deadline and tries again; no timed wait paces anything |

Log lines, each once per job, at INFO, with the command and the connection: "a Stop command was
not answered and is not written again"; "a Stop command is written again after its connection
closed"; the existing "a Stop command was no longer wanted and was not sent".

**Decisions.**

1. **A reply timeout is the controller's silence; a closed connection is the connection's
   failure.** After `timeout` the connection stayed open for 2.0 s and TCP took the bytes: the
   command is not written again, because that holds a second connection for 2.0 s for a command
   the controller has shown it does not answer, and the next rung is the remedy by design. After
   `closed` the command may never have arrived, the close is known at once, and writing again
   costs no rung anything: it is written once more. A job is written at most twice.
2. **Order.** First writes of one latch are in the order issued (R2, R4). A later command passes
   an unanswered one after 0.1 s, on the other connection; behind an answered one it follows at
   once. The one case in which an earlier command can reach the controller after a later one is
   the re-write after `closed`, and it is allowed: a late `ResetRobot()` or `StopDrag()` after
   `DisableRobot()` only asks the controller to stop or to hold; none of the three enables the
   arm, releases a brake or starts a motion (`protocol.md` 4.2, 4.3), and an error reply fails
   only that job. What the real controller answers to them on a disabled arm is not known
   (19.9). A rule that forbade it would have to drop an owed reset, which is the worse error.
3. **`DisableRobot()` is treated like the other two.** `protocol.md` 4.2 reports that the
   controller can close the connection in place of an answer. With two connections that makes a
   second `DisableRobot()` on the main connection a few ms later, which closes that one as well:
   exactly what one connection alone gets. In exchange a `DisableRobot()` written into a reserved
   connection that had died unnoticed is not lost.
4. **The reserved connection is preferred when both are free**, as before: an unanswered Stop
   command then costs the reserved connection, not the main link (no session reset, the
   gripper's master kept).
5. **The reply timeout of the Stop commands stays 2.0 s** (`backend/robot/dashboard.py` is not
   changed). With one connection a rung's command therefore waits out an unanswered one: the
   known limit of `motion.md` 12, (a), with its reasons.
6. **"At rest" is about the arm.** An unanswered command does not hold the phase `AT_REST`; it
   holds `clear_stop` until its exchange has ended (R8). This is ruling 116(f) made general: it
   held for the owed reset only.

**Rejected**, one line each:

- Two queues with a job routed to a free connection when it is queued: a job routed to a
  connection that then stalls needs the hand-over back, which is what failed.
- An unanswered command written again, but behind the waiting rungs: it still holds a connection
  for 2.0 s, and with the other one reconnecting the next rung is later than with one connection.
- Claims by both connections with no order wait: two commands of one latch written microseconds
  apart on two sockets, in no defined order.
- The main connection first, the reserved one as overflow: every unanswered Stop command then
  costs the main link, and every existing test of "Stop on the reserved connection" changes, for
  no gain in time.
- A reply timeout of 0.5 s for Stop commands: decision 5.
- Dropping a waiting earlier command when a later rung's is queued: `ResetRobot()` is not known
  to end drag mode, and the ladder's order is the design.
- A second write only when feedback shows no effect: no feedback shows that a reset cleared a
  target, and for the other two the next rung already decides from feedback.
- No second write after `closed` either: a reserved connection that died unnoticed would lose a
  command that the main connection alone delivers.
- Letting `AT_REST` after the disable rung wait for `enable_status == 0`: it changes the
  sequencer and its tests, and an arm that is still but ignored the disable would get the E-stop
  instruction.

### 19.3 The two smaller points

**A second `DisableRobot()` at shutdown** (7 runs of 25 of
`test_a_stop_drag_the_controller_ignores_latches_drag_stop_failed_and_the_arm_ends_disabled`).
The window: the Stop sequence writes its disable rung; the fake robot ends drag mode at once and
reads disabled 0.3 s later; in between the arm is motionless, so the sequence is `AT_REST` while
the state is still `STOP_LATCHED`, guard G4 passes, and step 4's `auto_disable`, tried every
20 ms, is accepted and sends `DisableRobot()` again. A real controller has the same window for as
long as it takes to show `enable_status == 0`. Decision: the core does not send it. It keeps the
record "outstanding" of `core.md` 7.3 (from the sequencer's `SEND_DISABLE` until the job is
dropped unwritten, or a fresh view received after its claim shows `enable_status == 0`, or
`STOP_DISABLE_TIMEOUT_S`, 1.5 s, after its last claim), and while it is set `disable`,
`auto_disable` and `clear_stop` are refused with `stop_in_progress`. The same rule answers the
operator's Disable pressed right after the sequence's disable (refused for at most 1.5 s, then
sent if the arm still reads enabled) and the idle timer (refused, tried again next cycle).
`clear_stop` is included so that the latch cannot be cleared and a `disable` then accepted in
`ENABLED_UNCLAIMED` inside the window. A second `DisableRobot()` for one latch is allowed in three places (`core.md` 7.3 as amended by BOARD.md rulings 134(b) and 137(e); the third is the disable rung of a restarted sequence), of which this section names two: in two
places, and nowhere else: the re-write after `closed` (R5), and a `disable` or `auto_disable`
accepted after the 1.5 s with the arm still reading enabled (the first did not work).

**Nothing after the stop was requested.** As built, a dashboard thread inside `connect()` when
the core is told to stop sends `RobotMode()` when the connect succeeds, and only then looks at
the stopping flag (the main worker in `_serve_dashboard`, the reserved worker in
`_stop_channel_up_check`). Rule (`core.md` 4.4): the flag is read after `connect()` has returned
and immediately before every request; a connection whose connect returns after the request is
closed with nothing written. The check and the write are two steps, so one request per connection
whose check passed before the flag was set may still be written; none after it.

### 19.4 Times

The table of `motion.md` 12 is the specification. In short, with `T` = 2.0 s, `R` = 0.2 s and
`c` about 0.02 s on the fake robot: one connection writes the command after an unanswered one
`T + R + c` after it (a fault's `DisableRobot()` 1.2 s + c late; an operator's `ResetRobot()`
after `StopDrag()` 0.7 s + c late); two connections write it on time, 0.1 s late when both
commands are issued together, and late only when both connections wait for answers (at most
1.2 s + c, a fault latch in drag mode with both commands unanswered; 0.2 s + c for the reset of
the shutdown case). The five cases of 19.1 become:

| Case | Commands that must arrive |
|---|---|
| operator's Stop in drag mode, `StopDrag()` never answered, one connection | stopdrag 0.0; resetrobot about 2.2 (0.7 late); disablerobot 2.5 (as measured) |
| the same, with the reserved connection | stopdrag 0.0 (reserved); resetrobot 1.5 (main); disablerobot 2.5; no second stopdrag |
| fault latch, `ResetRobot()` never answered, one connection | resetrobot 0.0; disablerobot about 2.2 (1.2 late; as measured) |
| the same, with the reserved connection | resetrobot 0.0 (reserved); disablerobot 1.0 (main); no second resetrobot |
| shutdown in drag mode, with the reserved connection (from the request) | stopdrag 0.0 (main, the operation's); stopdrag 0.5 (reserved); resetrobot about 2.2 (main, 0.2 late); disablerobot 3.0; nothing else |

### 19.5 What changes elsewhere

| Where | Sentence revised | New wording |
|---|---|---|
| ruling 3 | "a Stop command that fails on it is re-queued at the front of the main worker" | "a Stop command that could not be written on it, or whose connection was closed before the reply, goes back to the head of the one Stop queue, where either connection claims it; one that was written and not answered within its reply timeout is not written again (ruling 127)" |
| ruling 86 | "A reset written on the reserved connection whose reply did not come may be written once more on the main connection while the sequence still wants it; `ResetRobot()` is idempotent and this is accepted." | "A Stop command that was written and not answered within its reply timeout is not written again, on either connection. One whose connection was closed or reset before the reply is written once more, at once, on whichever connection is free, while the sequence still wants it; the three Stop commands are idempotent and this is accepted (ruling 127)." |
| ruling 86, first sentence | "checked once more just before it is written" | unchanged; the check is made in the claim and, for a reset, once more after the fence wait |
| ruling 19 | "a Stop command handed over from the reserved connection" | reads "a Stop command that goes back to the queue, from either connection" |
| ruling 114(a) | "kept across a reconnect and a hand-over" | reads "kept across a reconnect and a return to the queue" |
| rulings 8, 85, 116(f), 124(b) | none | unchanged; 124(b)'s "1 to 2 ms with the reserved connection" holds while that connection is free |
| ruling 126(d) | "the reset rung's `ResetRobot()` was never written" | it is written, about 2.2 s after the request |

Documents amended by this task, each passage marked "(BOARD.md ruling 127)": `core.md` 4.4 (the
first two bullets, the new "Carrying `STOP` jobs" and "Nothing is written once the core has been
told to stop", the Modbus bullet), 7.3 (G2, G4, the outstanding `DisableRobot()`), 7.4 (the
paragraph after the table), 7.5 (the idle timer); `motion.md` 2 (`STOP_ORDER_WAIT_S`,
`STOP_DISABLE_TIMEOUT_S`) and 12 (Stop commands, the times, the invariant, the limits, the
fence); `session.md` 9 and 10.1; `gripper.md` 11.4 (three rows); `protocol.md` 4.2 (one
sentence); `fake-robot.md` 6 (`close_on_commands`, `close_on_commands_count`). Not amended and to
be looked at by their owners: the operator guide and `docs/troubleshooting.md` where they
describe a Stop that waits (the 1.3 s behind a gripper exchange is unchanged).

### 19.6 Packages

**Implementer (safety-critical; reviewed).** `backend/core/robot_core.py` only, and in it only
what carries Stop commands: `_queue_stop_job_locked`, `_stop_write_ready` and its helpers,
`_carry_out_stop_locked` (the outstanding record), `_reset_owed_locked`, `_owed_reset_job_locked`,
`_note_reset_written`, `_guard_facts_locked` (`stop_at_rest` for `clear_stop`, `disable`,
`auto_disable`), `_run_job` (what the outcome does to a `STOP` job), `_serve_dashboard`,
`_worker_main`, `_stop_worker_main`, `_stop_channel_up_check`, `_serve_stop_channel` (the claim;
the hand-over block is removed; the stopping flag after `connect()`), and the constant
`STOP_ORDER_WAIT_S` (0.1 s). Suggested shape, not required: the one queue is the `STOP` class of
the main `JobQueue`, from which the reserved worker also takes; the reserved worker's own queue
keeps its polls. Not changed: `backend/robot/dashboard.py` and `backend/robot/transport.py` (no
timeout changes, no new hook), `backend/safety/stop.py`, `backend/core/state_machine.py`,
`backend/api/runtime.py`. If the rule cannot be built inside these limits, stop and report.

**Tester.** The fake robot gains `close_on_commands_count` (`fake-robot.md` 6) in
`backend/sim/faults.py` and `backend/sim/server.py`, settable wherever the other faults are, with
its own unit test. Then the tests of 19.8.

### 19.7 Acceptance criteria

"One" is `reserve_stop_connection: false`; "two" is `true` with the reserved connection up (it has
answered a poll) before the scenario starts. Times are seconds from the latch unless said
otherwise, read from the fake robot's record of what arrived, on which connection, when; "± 0.1"
is the suites' rung tolerance; a `ResetRobot()` may arrive up to 0.03 s later than stated (the
fence). "Never answered" is `silent_commands`. Each count is over at least 6.5 s after the latch.

1. **Two; fault latch (`halt_failed`), `ResetRobot()` never answered, the arm kept moving:**
   `resetrobot` once, on the reserved connection, by 0.1; `disablerobot` once, at 1.0 ± 0.1, on
   the main connection; the `stop` event `estop_required` at 2.5 ± 0.1.
2. **One; the same:** `resetrobot` once by 0.1; `disablerobot` once at 2.2 ± 0.15, on a new
   connection (the known limit, pinned).
3. **Two; operator's Stop in drag mode, `StopDrag()` never answered:** `stopdrag` once, on the
   reserved connection, by 0.1; `resetrobot` once at 1.5 ± 0.1, on the main connection;
   `disablerobot` once at 2.5 ± 0.1; the arm ends disabled and out of drag mode.
4. **One; the same:** `stopdrag` once by 0.1; `resetrobot` once at 2.2 ± 0.15; `disablerobot`
   once at 2.5 ± 0.15.
5. **Two; shutdown in drag mode, `StopDrag()` never answered** (seconds from the request): the
   Stop-class and drag commands that arrive are exactly `stopdrag` (main, by 0.1), `stopdrag`
   (reserved, at the latch ± 0.1), `resetrobot` (main, at 2.2 ± 0.15), `disablerobot` (at the
   latch + 2.5 ± 0.1); the arm is disabled and out of drag mode at exit; the exit is inside the
   total.
6. **One; the same:** unchanged from ruling 126(c): `stopdrag` twice, no `resetrobot`, no
   `disablerobot`, the arm left enabled and in drag mode, the `ERROR` log line, the exit inside
   the total.
7. **Order; fault latch in drag mode.** (a) Two, everything answered: `stopdrag` arrives before
   `resetrobot`, both by 0.1. (b) Two, the `StopDrag()` reply delayed by 0.05 s: `resetrobot`
   arrives at least 0.05 s after `stopdrag`, on the reserved connection. (c) Two, `StopDrag()`
   never answered: `resetrobot` arrives on the main connection between 0.1 s and 0.2 s after
   `stopdrag`; `disablerobot` at 1.0 ± 0.1. (d) One, `StopDrag()` never answered: `resetrobot`
   and then `disablerobot` at 2.2 ± 0.15, in that order.
8. **Closed before the reply** (`close_on_commands = {"resetrobot"}`; a fault latch on an arm
   that moves until a reset is carried out, `follower_ignores_stop_hold`). (a) Two,
   `close_on_commands_count = 1`: `resetrobot` twice, first on the reserved connection, second on
   the main connection within 0.1 s of the first; the second is carried out (the arm is at rest
   within 1.0 s and no `disablerobot` arrives). (b) Two, no count: `resetrobot` exactly twice
   (reserved, then main within 0.1 s), never a third; `disablerobot` at 1.0 ± 0.1. (c) One,
   count 1: `resetrobot` twice, the second on a new connection 0.2 s to 0.45 s after the first,
   and carried out.
9. **Never written.** Two; the fake robot drops the reserved connection (`drop_connection`)
   after the reset rung and before the disable rung: `disablerobot` arrives once, on the main
   connection, within 0.1 s of its due time.
10. **The reserved connection's own poll in flight.** Two; `RobotMode()` answered after 1.9 s and
    a poll in flight on the reserved connection: the `resetrobot` of a fault latch arrives on the
    main connection by 0.1, not after the poll.
11. **Both waiting: the first to be free writes.** Two; a fault latch, `ResetRobot()` never
    answered on the reserved connection, the arm kept moving; a slow `GetErrorID()` in flight on
    the main connection since 0.2 s before the disable rung. (a) Its reply comes after 1.0 s:
    `disablerobot` arrives once, on the main connection, within 0.1 s after that reply (about
    1.8). (b) Its reply comes after 1.9 s: `disablerobot` arrives once, on the reserved
    connection, which is up again first, at 2.2 ± 0.15.
12. **Invariant.** For each of these scenarios run once with one connection and once with two,
    every Stop command's first arrival with two is no later than with one plus 0.1 s: everything
    answered; `ResetRobot()` never answered; `StopDrag()` never answered; `ResetRobot()` closed
    once; a slow `GetErrorID()` in flight on the main connection at the latch; the reserved
    connection dropped just before the latch; a slow poll in flight on the reserved connection.
13. **Clear Stop.** Two; operator's Stop on a drifting arm; the escalation's `ResetRobot()`
    never answered; the arm brought to rest after it arrived, so that the sequence is at rest
    before the disable rung. `clear_stop` submitted every 20 ms is refused with
    `stop_in_progress` and no other code until 2.0 ± 0.3 s after the reset arrived, then
    accepted; nothing Stop-class arrives in the 3 s after the acceptance.
14. **One `DisableRobot()`.** (a) The shutdown test named in 19.3 passes 50 times in a row with
    exactly one `DisableRobot()` and the commands `stopdrag, stopdrag, stopdrag, resetrobot,
    disablerobot` (the third `StopDrag()` is the one more that rulings 130(f) and 134(b) order
    when an ANSWERED `StopDrag()` left drag mode on: BOARD.md ruling 137(c)). (b) Operator's Stop in drag mode with
    `stop_drag_ignored`, the fake robot's disable taking 0.3 s: `disable` and `auto_disable`
    submitted every 5 ms from the `stop` event of the disable rung are never accepted while the
    arm reads enabled (`stop_in_progress`), and `disablerobot` arrives exactly once. (c)
    Operator's Stop on a drifting arm with `reset_ignored` and `disable_ignored`, the arm brought
    to rest when `disablerobot` has arrived: `disable` and `clear_stop` are refused with
    `stop_in_progress` until 1.5 ± 0.1 s after that arrival; a `disable` accepted then sends a
    second `disablerobot`. (d) The idle timer falling due inside the window of (b) sends no
    `disablerobot`.
15. **`DisableRobot()` closed.** Operator's Stop on a drifting arm with `reset_ignored` and
    `disable_closes_connection`. Two: `disablerobot` twice, on the reserved and then, within
    0.1 s, on the main connection; never a third; the dashboard link is up again within 1.0 s;
    the arm is disabled. One: at most twice, the second, if any, on the new connection.
16. **Stop requested during a connect.** A dashboard connection, main or reserved, whose
    `connect()` returns after the core's stop was requested carries no command at all; and after
    `stop()` has returned no command arrives on any port for 1.0 s.
17. **The reserved connection** carries only `robotmode`, `stopdrag`, `resetrobot` and
    `disablerobot` in every scenario above (`stopdrag` only with `drag` granted), and never a
    Modbus command.
18. **Nothing else changed.** With every command answered, each existing Stop test of M4 to M6
    passes as it is, apart from those named in 19.8.

### 19.8 Tests

Black box: the fake robot's record (`received()`: name, connection, time), `stop` events and
command results. New file `tests/faults/test_stop_carrying.py` (tester), one test or one
parametrised case per criterion 1 to 17; criterion 16 uses a stand-in channel whose `connect()`
is held until after the stop request, since a connect that is under way cannot be produced over
localhost (as ruling 116(e) did for a write that blocks).

Existing tests that encode the old behaviour and must change:

| Test | Why | Becomes |
|---|---|---|
| `tests/faults/test_motion_fence.py::test_a_reset_unanswered_on_the_reserved_connection_is_written_at_most_once_more` | allows one or two resets (ruling 86's second write) | exactly one `resetrobot`; `disablerobot` on time on the main connection |
| `tests/faults/test_shutdown_phase4.py::test_a_stop_drag_that_is_never_answered_keeps_the_exit_inside_the_total[reserved-stop]` | pins "no `ResetRobot()` is sent" | criterion 5; the one-connection case is unchanged |
| `tests/faults/test_owed_reset.py`: every case that holds the reset with `reserved_slow` (`test_clear_stop_is_refused_until_the_fault_latchs_reset_has_reached_the_robot`, `test_the_owed_reset_is_handed_over_to_the_main_connection_at_rest`, `test_an_old_latchs_reset_is_never_written_under_a_new_latch`) | a slow poll on the reserved connection alone no longer holds a reset: the main connection writes it at once | both connections held (the reserved one's poll and a slow exchange on the main one), or the dashboard link down; "handed over" becomes "written once, by the first connection that is free, at rest" |
| `tests/faults/test_motion_fence.py::test_a_reset_held_behind_a_slow_exchange_holds_clear_stop_until_it_is_written` | the same way of holding | the same |
| `tests/integration/test_review_operations.py::test_a_stop_step_that_fails_in_flight_on_the_reserved_connection_is_sent_again_on_main` | still true (`closed`); it waits for "at least 2" | exactly two, the second within 0.1 s |
| `tests/integration/test_review_unsent.py`, the two tests of ruling 19 | still true (`closed` by `drop_connection`); their names say "handed over" | names only |

To be read again by the tester and kept if they still say what the rule says:
`tests/integration/test_stop.py` (criterion 8 of M4), `tests/faults/test_drag_faults.py` (Stop in
drag mode, the reserved connection, the fault latch in drag mode),
`tests/faults/test_gripper_faults.py::test_a_stop_command_behind_a_gripper_exchange`, the Stop
property tests.

Each of these breaks must make the named criteria's tests fail, and the test's docstring names
the break:

| Break of the product | Must fail |
|---|---|
| a `timeout` treated like `closed` (the job goes back) | criteria 1, 3, 5 |
| the main worker never claims while the reserved connection is up (the old routing) | criteria 1, 10 |
| `STOP_ORDER_WAIT_S` set to 0 | criterion 7(c) |
| the order wait ended only by the end of the exchange, never by time | criteria 1, 3 |
| a `closed` job not put back | criteria 8, 15 |
| a job put back without the limit of two writes | criterion 8(b) |
| Clear Stop not held by a claimed job | criterion 13 |
| the outstanding `DisableRobot()` not kept | criterion 14(b); 14(a) within 50 runs |
| the outstanding record never ended by time | criterion 14(c) |
| the stopping flag not read after `connect()` | criterion 16 |

### 19.9 What only the robot can tell

None of it is known from the vendor documents; the rule is built to hold either way, and the
answers decide two values (`STOP_ORDER_WAIT_S`, the reply timeout of decision 5). They are
reported to the orchestrator for the robot-day list, and by BOARD.md ruling 131(f) they are in
the Phase 4 section of `docs/robot-day.md` and on its results sheet.

1. How long the controller takes to answer `StopDrag()`, `ResetRobot()` and `DisableRobot()`, in
   the states in which the Stop sequence sends them.
2. Whether it can stay silent on one command and answer the next, on the same connection and on
   a second one.
3. Whether it answers `DisableRobot()` with a reply, by closing the connection, or not at all,
   and how long after it `enable_status` reads 0.
4. What it answers to `ResetRobot()` and `StopDrag()` on a disabled arm and to a second
   `DisableRobot()`, and whether any of them raises an alarm.
5. How long a new dashboard connection takes until `RobotMode()` is answered (`c`).
