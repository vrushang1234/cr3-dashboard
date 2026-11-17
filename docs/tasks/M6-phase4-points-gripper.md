# Milestone 6 — Phase 4: points, go-to, drag mode, gripper

Saved points; hold-to-run go-to by joint and by linear path; the drag-mode toggle; the DH gripper
and its simulator. With it the dashboard covers a normal work session without DobotStudio Pro
after the mode switch. Tag when the gate is green: `phase-4`.

Specifications: `motion.md` 13 and 14 (the go-to plans, built and unit-tested in M5), `gripper.md`
(all of it), `core.md` 3.3, 7 (commands `plan_goto`, `save_point`, `drag_*`, `gripper_*`), 9
(storage), `session.md` 7 and 10.1, `api.md` 4 to 7 (the Phase 4 rows), `protocol.md` 4.3, 4.4, 10,
`fake-robot.md` 9. Where documents seem to disagree, stop and report it.

**What M6 must never do:** write gripper register 768, 769 or 1026, or 165 to register 256; send a
gripper write from Stop, `halt`, disable, the idle timer or shutdown; move the arm by any path but
the M5 stream; put `StartDrag`, `StopDrag` or a Modbus command on the allow-list of a robot whose
grant lacks `drag` or `gripper`.

## 1. Work packages

**safety-critical**: anything that starts arm motion, changes the robot's state, or runs at exit.
**standard**: the rest. Packages in one wave share no file.

| Task | Owner | Difficulty | Wave | Files (nobody else edits these) | Needs |
|---|---|---|---|---|---|
| T6.1 Modbus commands and the gripper's register rules | implementer | standard | A | `backend/robot/wire.py`, `dashboard.py` (additions), `backend/robot/modbus.py`, `dh_ag145.py` | `gripper.md` 3 to 8 |
| T6.2 Points store | implementer | standard | A | `backend/core/points.py` | section 3 |
| T6.3 Fake robot: drag mode, Modbus, gripper simulator | tester | standard | A | `backend/sim/**` | section 8 |
| T6.4 Points and Gripper panels | implementer | standard | A | `frontend/src/panels/points/**`, `panels/gripper/**`, `panels/simulator/**`, `frontend/src/app/**`, `frontend/src/live/**`, their unit tests | `api.md`, section 7 |
| T6.5 End-effector manager | implementer | standard | B | `backend/core/end_effector.py` | T6.1 |
| T6.6 Core integration: go-to, drag mode, gripper, save point | implementer | safety-critical | C | `backend/core/robot_core.py`, `registry.py`, `drivers.py`, `config.py`, `operations.py`, `plans.py`, `snapshot.py`, `capabilities.py`, `diagnostics.py` | T6.1, T6.2, T6.5 |
| T6.7 API: points, go-to plans, drag, end effector | implementer | standard | D | `backend/api/routes_points.py`, `routes_end_effector.py`, `routes_motion.py`, `routes_control.py`, `ws_control.py`, `app.py` | T6.6 |
| T6.8 Shutdown steps 3 and 5 | implementer | safety-critical | D | `backend/api/runtime.py` | T6.6 |
| T6.9 Guides and robot-day Phase 4 | implementer | standard | D | `docs/operator-guide.md`, `docs/troubleshooting.md`, the Phase 4 section of `docs/robot-day.md` | section 9.3 |
| T6.10 Tests | tester | safety-critical for `property/`, `faults/`; standard otherwise | A–D | `tests/**` | this file to write; merged packages to run |

The M2, M4 and M5 rules stand.

## 2. T6.1 Modbus commands and register rules

```python
# backend/robot/wire.py  (additions)
def start_drag_command() -> str: ...                 # "StartDrag()"
def stop_drag_command() -> str: ...                  # "StopDrag()"
def modbus_create_command(slave_id: int) -> str: ... # "ModbusCreate(127.0.0.1,60000,1,1)"; slave 1 to 247
def modbus_close_command(index: int) -> str: ...     # "ModbusClose(0)"; index 0 to 4
def get_hold_regs_command(index: int, address: int, count: int) -> str: ...            # "GetHoldRegs(0,512,3,U16)"; count 1 to 4
def set_hold_regs_command(index: int, address: int, values: Sequence[int]) -> str: ... # "SetHoldRegs(0,259,1,{500},U16)"; 1 to 4 values, each 0 to 65535
def parse_integers(body: str, count: int) -> tuple[int, ...]: ...                      # MalformedReply otherwise

# backend/robot/dashboard.py  (additions to ControlDashboard)
    def start_drag(self) -> None: ...
    def stop_drag(self) -> None: ...
    def modbus_create(self, slave_id: int) -> int: ...          # the index; MalformedReply unless 0 to 4
    def modbus_close(self, index: int) -> None: ...
    def get_hold_regs(self, index: int, address: int, count: int) -> tuple[int, ...]: ...
    def set_hold_regs(self, index: int, address: int, values: Sequence[int]) -> None: ...

# backend/robot/modbus.py
class RegisterPort(Protocol):
    def read(self, address: int, count: int) -> tuple[int, ...]: ...
    def write(self, address: int, value: int) -> None: ...
class ModbusPort:                                    # a RegisterPort on one master of one ControlDashboard
    def __init__(self, dashboard: ControlDashboard, index: int) -> None: ...

# backend/robot/dh_ag145.py   (pure)
REG_INITIALISE: Final = 256;  REG_FORCE: Final = 257;       REG_POSITION: Final = 259
REG_INIT_STATE: Final = 512;  REG_GRIP_STATE: Final = 513;  REG_ACTUAL_POSITION: Final = 514
REG_INIT_DIRECTION: Final = 769
WRITABLE: Final[Mapping[int, range]]                 # 256: range(1, 2); 257: range(20, 101); 259: range(0, 1001)

@dataclass(frozen=True, slots=True)
class GripperStatus:
    initialised: bool
    grasp: Literal["moving", "at_target", "holding", "dropped"]
    opening_permille: int
    register_position: int

def opening_to_register(opening_permille: int, *, open_at_1000: bool) -> int: ...
def register_to_opening(register: int, *, open_at_1000: bool) -> int: ...
def check_write(address: int, value: int) -> None: ...          # ValueError unless WRITABLE allows it
def decode_status(values: Sequence[int], *, open_at_1000: bool) -> GripperStatus: ...   # the three values of 512..514; ValueError out of range
def direction_finding(direction: int, register_position: int, *, end_band: int = 50
                      ) -> Literal["open_at_1000", "open_at_0", "no_end"]: ...          # gripper.md 7
def verified_write(port: RegisterPort, address: int, value: int) -> None: ...
        # check_write, write, read back; raises WriteNotVerified(address, wrote, read)
```

The two conversion functions are the only place that knows which way the register runs; a test
scans the code for any other use of `open_at_1000`.

Acceptance: (1) each builder's exact text and its range errors; (2) the dashboard methods use the
1.0 s timeout and the M1 echo and ErrorID rules; (3) `check_write` refuses every address but the
three and every value outside its range, including 165 for register 256 and anything for 768, 769,
1026; (4) the conversion round-trips for both settings; `decode_status` for every value and every
out-of-range value; `direction_finding` for the six cells of `gripper.md` 7; (5) `verified_write`
against a scripted port: success, mismatch, and no second write ever; (6) `backend/robot` imports
only the standard library.

## 3. T6.2 Points store

`data/points.json`, format version 1, written through `core.md` 9 (atomic, with a backup):

```json
{"format_version": 1,
 "points": [
   {"point_id": "6f1c0f0e-...", "robot_id": "cr3", "name": "above the tray", "revision": 3,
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

@dataclass(frozen=True, slots=True)
class PointCapture:                      # what save_point returns in CommandResult.data
    joints_deg: Joints; pose: Pose6; user_index: int; tool_index: int
    user_frame: Pose6; tool_frame: Pose6
@dataclass(frozen=True, slots=True)
class StoredPoint:                       # the fields of the JSON above
    ...
class PointError(CoreError):
    code: Literal["not_found", "name_taken", "name_invalid", "too_many"]

class PointStore:                        # thread-safe; called only from worker threads of the web layer
    def __init__(self, data_dir: Path) -> None: ...            # loads by the rules of core.md 9
    def list(self, robot_id: str) -> tuple[StoredPoint, ...]: ...   # in order of creation
    def get(self, robot_id: str, point_id: str) -> StoredPoint: ...
    def create(self, robot_id: str, name: str, capture: PointCapture) -> StoredPoint: ...
    def update(self, robot_id: str, point_id: str, *, name: str | None = None,
               capture: PointCapture | None = None) -> StoredPoint: ...   # revision + 1
    def delete(self, robot_id: str, point_id: str) -> None: ...
def frames_match(point: StoredPoint, *, user_index: int, tool_index: int,
                 user_frame: Sequence[float], tool_frame: Sequence[float]) -> bool: ...   # FRAME_TOL of motion.md 2
```

- A name is 1 to 40 characters after stripping, with no control characters, unique per robot
  ignoring case. `point_id` is a UUID version 4. `revision` starts at 1.
- Points of a robot id that is no longer configured are kept in the file untouched.
- API mapping: `not_found` is `404 not_found`; the other three are `422 invalid_request` with
  `fields` naming `name` (or `points` for `too_many`).

Acceptance: (1) create, rename, re-teach, delete with revisions and timestamps; every write leaves
a valid file and a backup; a failed write leaves the previous file and raises `StorageError`;
(2) the name rules; (3) a corrupt file is set aside and the newest valid backup loaded, with the
warning of `core.md` 9; a newer `format_version` is refused and never overwritten; (4) two threads
creating points at once lose none; (5) `frames_match` at the tolerance.

## 4. T6.5 End-effector manager

```python
# backend/core/drivers.py   EndEffectorDriver gains (dh_ag145 implements them with T6.1's functions)
    def read_status(self, port: RegisterPort, config: EndEffectorConfig) -> GripperStatus: ...
    def read_settings(self, port: RegisterPort, config: EndEffectorConfig) -> tuple[int, int, int]: ...
            # force percent, target opening per mille, initialisation direction
    def start_home(self, port: RegisterPort) -> None: ...
    def homing(self, port: RegisterPort) -> bool: ...          # register 256 reads 1
    def move(self, port: RegisterPort, config: EndEffectorConfig, opening_permille: int) -> None: ...
    def set_force(self, port: RegisterPort, force_percent: int) -> None: ...
    def direction_after_home(self, port: RegisterPort) -> Literal["open_at_1000", "open_at_0", "no_end"]: ...

# backend/core/end_effector.py
@dataclass(frozen=True, slots=True)
class EndEffectorView:                   # RobotSnapshot.end_effector; the fields of api.md EndEffectorState
    comms: Literal["ok", "failed", "not_connected"]; reason: str | None
    homed: bool | None; grasp: str | None; opening_permille: int | None
    target_permille: int | None; force_percent: int | None; t_poll_ns: int | None
    homing: bool; master_index: int | None

class EndEffectorManager:
    def __init__(self, driver: EndEffectorDriver, config: EndEffectorConfig, *, robot_id: str,
                 events: EventBus) -> None: ...
    def view(self) -> EndEffectorView: ...
    def advance(self, now_ns: int, *, wanted: bool, session_enabled: bool) -> tuple[Job, ...]: ...
            # called by the supervisor; returns the jobs to queue now (open procedure, polls, pending move)
    def on_result(self, job: Job, result: JobResult, now_ns: int) -> None: ...   # called when a job has run
    def home(self, now_ns: int) -> str | None: ...             # None accepted; else "busy", "end_effector_down"
    def move(self, opening_permille: int, force_percent: int | None, now_ns: int) -> str | None: ...
    def set_force(self, force_percent: int, now_ns: int) -> str | None: ...
    def mark_stale(self) -> None: ...                           # session reset, link loss
    def release_job(self) -> Job | None: ...                    # ModbusClose for shutdown
```

`Job` and `JobResult` are the core's dashboard-worker job types; a job's callable receives the
`ControlDashboard` and runs on the worker thread. The manager holds no socket and blocks on
nothing.

Acceptance, with a scripted worker and clock: (1) the open procedure of `gripper.md` 3 step by
step, including stale indices closed first, the cleanup of all five after a rejected create, and
both failure reasons; (2) the failure classes and both back-off series of `gripper.md` 4; after a
timeout-class failure no job is returned while `session_enabled` is true; (3) the polling periods
and "one poll outstanding"; `grasp` transitions publish `object_caught` and `object_dropped`
once each; (4) the home procedure: every row and every failure text of `gripper.md` 7, `busy`
while homing, `homed` only after a passed direction check, false again when register 512 reads 0;
(5) moves: verified writes, force first when it differs, the 0.25 s spacing with latest-wins, no
repeat after a failed verification; (6) `mark_stale` then `advance` closes the stale index before
creating; (7) no method blocks; no job is created for a register or value `check_write` refuses.

## 5. T6.6 Core integration

`Command.params`:

| Kind | `params` |
|---|---|
| `plan_goto` | `plan_id`, `client_id`, `path` (`joint` or `linear`), `point` (the stored point's fields), `point_revision` |
| `save_point` | — ; the result's `data` is a `PointCapture` as plain values |
| `drag_start` | `confirmation_ok` |
| `gripper_home` | `confirmation_ok` |
| `gripper_move` | `opening_permille`, `force_percent` or null |
| `gripper_set_force` | `force_percent` |

The core:

- reports `points`, `goto`, `drag` and `gripper` `implemented`; adds `DRAG_COMMANDS` to the
  dashboard allow-list when `drag` is granted, and `MODBUS_COMMANDS` when `gripper` is granted and
  an end effector is configured (`core.md` 3.1);
- `plan_goto`: plans with `Planner.plan_goto_joint` or `plan_goto_linear` on the planning thread,
  exactly like `plan_step`; the plan record carries the point id, its revision and the frames it
  was planned in; `run_mode` is `hold`;
- `save_point`: under the state lock, with guard G9, copies the admitted view's joints, pose, frame
  indices and frame definitions into `CommandResult.data`. The file is written by the caller, never
  by the core's threads;
- drag mode: the two operations (`operations.py` gains their rows: `StartDrag` then
  `drag_status == 1`; `StopDrag` then `drag_status == 0`; 3 s each), `drag_ours`, and the three
  rules of `gripper.md` 11 in the supervisor; `SEND_STOP_DRAG` of the Stop sequencer is a `STOP`
  job;
- the gripper: one `EndEffectorManager` per robot with an end effector, advanced by the
  supervisor; `gripper_*` commands pass the table and guards of `core.md` 7.3 and then call the
  manager; a session reset and a dashboard link loss call `mark_stale`;
- `RobotConfig.end_effector` gains `open_at_1000: bool = True` (`gripper.md` 2);
- diagnostics gain `robots/<id>/end_effector.json` (the view, master index, stale indices, failure
  counts, the last 100 gripper transactions) and `points.json` (a copy of the store's file).

Acceptance (against the fake robot, through `RobotCore`):

1. **Joint go-to** between two saved points, both ways: the arm arrives within 0.02 deg per joint;
   every joint covers the same fraction of its travel at every recorded instant within 2 % (they
   start and arrive together); speeds stay inside both caps.
2. **Linear go-to** both ways: the tool arrives within 0.05 mm and 0.02 deg; every recorded tool
   position is within 0.2 mm of the straight line between the ends; tool speed never above
   `fraction * 250 mm/s`.
3. **Hold-to-run:** `motion_stop` mid-move stops the arm as in M5 (T5.10 criterion 2); the plan
   becomes `void` (`used`); a new plan from where the arm stopped completes the move; heartbeats
   stopped mid-move give `heartbeat_lost` and a stopped arm.
4. A go-to plan is refused `frames_changed` when the active frame index or definition differs from
   the point's; `orientation_unverified` for a linear path that turns the tool before the verifier
   is satisfied, while the joint path to the same point is planned; `joint_limit` for a point
   outside the soft limits; `kinematics_mismatch` for a linear path with
   `straight_line_motion: false`, while the joint path is planned with no kinematics call.
5. `save_point` is refused `not_at_rest` while the arm moves and `feedback_not_fresh` on stale
   feedback; the capture equals the fake robot's joints, pose and frames exactly.
6. **Drag mode:** start needs the confirmation and `ENABLED_IDLE`; the state becomes `DRAG`;
   `jog_start` and `run_plan` are refused there and the fake robot receives no `ServoJ`; stop
   returns to `ENABLED_IDLE`; the next jog starts from where the "hand" (the fake's setters) left
   the arm with a first target within 0.1 deg of it.
7. The three drag rules: tool speed above 300 mm/s on two evaluations latches Stop with cause
   `drag_speed` and sends `StopDrag()` as a `STOP` job; a joint dragged to its soft limit ends drag
   mode without a latch, and a jog inward is then accepted; with the attendance clock untouched
   for 10 s drag mode ends. Each publishes its notice.
8. Stop in drag mode: `StopDrag()`, latch, armed sequence. An alarm in drag mode: `ERROR`,
   `drag_ours` false, no `StopDrag` sent. `auto_disable` is never submitted from `DRAG`.
9. **Gripper:** with 0, 3 and 5 leaked masters on the fake controller the gripper reaches `ok`
   (with 5, through the cleanup); home with its confirmation ends `homed`; Open, Close and a
   position move the simulated jaws to the value; closing on an object gives `holding` and
   `object_caught`; removing it gives `dropped`.
10. `gripper_move` is refused `not_homed` before Home, `end_effector_down` while `failed`,
    `state_refused` in `STREAMING`, `STOP_LATCHED` and `ERROR`, `busy` while homing.
11. **Stop, `halt`, disable, idle disable and shutdown send no `SetHoldRegs`:** with the jaws
    holding an object, after each of them the object is still held and the fake recorded no
    gripper write.
12. A fake gripper inverted relative to the configuration fails Home with the direction message
    and Open and Close stay refused; with the configuration changed to match, Home passes and
    Open really opens the simulated jaws.
13. `gripper_silent` in mode `error`: `failed` after three polls, re-opened with the back-off, and
    recovered when the fault clears; the session is not reset. In mode `timeout`: the dashboard
    link drops once and recovers, the gripper is `failed` with reason `timeout`, no further
    attempt is made while the arm is enabled, and one is made 30 s (scaled in the test) after it
    is disabled.
14. A session reset and a dashboard reconnect each close the old master before creating a new one:
    after 20 reconnects the fake controller has exactly one master allocated.
15. Without `drag` or `gripper` in the grant the fake robot never receives `StartDrag`, `StopDrag`
    or a Modbus command, and the commands are refused `phase_locked`.

## 6. T6.7 API · T6.8 Shutdown

**T6.7.** The Phase 4 rows of `api.md` 4, `goto_point` plan requests, the confirmations
`drag_start` and `gripper_home`, and the `point` and `end_effector` events.

- `POST .../points`: submit `save_point`; on acceptance `PointStore.create` on a worker thread;
  `201 Point`; `point` event. `PATCH` renames and, with `reteach`, submits `save_point` and
  replaces the position. `GET` computes `frames_match` against the newest fresh view (null without
  one).
- `POST .../plans` with `goto_point`: load the point (`404`), submit `plan_goto`. The token issued
  at `ready` is also bound to the point's revision and the frames; at `motion_start` the handler
  compares both with the present ones (`point_changed`, `frames_changed`) before the core is asked.
- `POST .../drag/start` and `.../end-effector/home` redeem their confirmations first.
- When a robot's control lock becomes free (released or expired) while its snapshot shows
  `drag_ours`, the handler submits `drag_stop` with origin `server` (`gripper.md` 11).

Acceptance: (1) every Phase 4 route as `api.md`, with the error mapping of section 3; no route
answers `501` any more; `openapi.json` unchanged; (2) point CRUD from two tabs: only the lock
holder changes points, both see `point` events; (3) a re-taught or deleted point voids its ready
plans (`point_changed`); (4) the lock-free rule ends drag mode within 0.5 s of the lock expiring;
(5) the slider path: 20 `end-effector/move` requests in one second produce at most five position
writes on the fake gripper and end at the last value.

**T6.8.** Shutdown steps 3 (`StopDrag()`, wait for `drag_status == 0`, 0.5 s) and 5 (`ModbusClose`
of the held master, 0.3 s). Acceptance: (1) a server stopped while in drag mode sends `StopDrag()`
then `DisableRobot()`, in that order, and exits within 4.0 s; (2) after any orderly exit the fake
controller has no master allocated; (3) neither step delays the exit beyond its budget when the
fake robot is silent; (4) no gripper write is sent at exit.

## 7. T6.4 Points and Gripper panels

Built against `api.md`. Shown per capability (`api.md` 8).

| Element | `data-testid` | Behaviour |
|---|---|---|
| points panel | `panel-points` | |
| save | `point-name`, `point-save` | stores the arm's present position under the name |
| list | `point-list`, rows `point-item` with `data-point-id`, `data-revision` | name, joints, pose, a `Badge` "frames differ" when `frames_match` is false |
| row actions | `point-rename`, `point-reteach`, `point-delete` | re-teach and delete behind a `ConfirmDialog` |
| plan | `point-plan-joint`, `point-plan-linear` | `POST .../plans`; the result in `goto-plan`: `data-status`, duration, tool travel, tool speed, or the refusal's message and `data-code` |
| run | `goto-run` | `HoldButton`, enabled only for a `ready` plan: press sends `motion_start` for the plan, heartbeats while held, one `motion_stop` on release |
| continue | `goto-plan` | after a release short of the point the panel asks for a new plan for the same point and path once the arm is at rest, and the button reads "Hold to continue". A plan request is not a motion command; the motion still needs a new press |
| drag | `drag-toggle`, `confirm-drag` | on: `POST .../confirmations`, the server's text in a `ConfirmDialog`, then `POST .../drag/start`; off: `POST .../drag/stop`. `data-on` |
| gripper panel | `panel-gripper` | only with an end effector |
| status | `gripper-comms`, `gripper-homed`, `gripper-grasp`, `gripper-opening` | from `end_effector`; `data-*` hold the raw values; stale style when `age_ms` is above 2,000 |
| home | `gripper-home`, `confirm-gripper-home` | confirmation, then `POST .../end-effector/home` |
| open, close | `gripper-open`, `gripper-close` | `end-effector/move` with 1000 and 0 |
| position | `gripper-slider` | sends at most four moves a second while dragged, and the final value on release |
| force | `gripper-force` | 20 to 100 %; `PUT .../end-effector/force` on release |
| Simulator additions | `sim-gripper-object`, `sim-gripper-remove`, `sim-gripper-silent`, `sim-hand-move`, `sim-frame-change` | the fake-robot operations of section 8 |

Acceptance: every element and rule against a fake store; `goto-run` obeys every T3.0 release
reason; nothing is retried; no control reacts to a key; earlier UI tests still pass.

## 8. T6.3 Fake robot additions (tester)

`fake-robot.md` 9, with these rules. `StartDrag`, `StopDrag` and the four Modbus commands leave
`unmodelled_commands`.

**Drag mode.** `StartDrag()`: `-1` in alarm or when not enabled; otherwise dragging (mode 6,
`drag_status` 1), and any servo target is discarded. `StopDrag()`: `-1` in alarm; otherwise not
dragging. While dragging, `set_joints` and `set_joint_speeds` are the hand. Faults
`start_drag_ignored`, `stop_drag_ignored` (reply 0, nothing changes).

**Modbus masters.** Five slots that belong to the controller and survive every disconnect.

| Command | Behaviour |
|---|---|
| `ModbusCreate(ip,port,slave_id[,isRTU])` | the lowest free index; `-1` when all five are taken or with `modbus_create_fails`. The slot remembers `slave_id` |
| `ModbusClose(index)` | frees the slot; a free or out-of-range index answers 0 and changes nothing |
| `GetHoldRegs(index,addr,count[,type])` | `-1` for a free slot, a slave id other than `gripper_slave_id` (config, default 1), a type other than `U16`, or an address the gripper does not have; `count` outside 1 to 4 is `-40003`; else the values |
| `SetHoldRegs(index,addr,count,{values}[,type])` | the same failures; else writes |

**The gripper** (`FakeRobotConfig`: `gripper_open_at_1000 = True`, `gripper_init_direction = 0`,
`gripper_slave_id = 1`). Its physical opening `o` runs from 0 (closed) to 1000 (open); the
position registers hold `o` or `1000 - o` according to `gripper_open_at_1000`.

| Register | Behaviour |
|---|---|
| 256 | writing 1 starts initialising: for `1.5 / time_scale` s it reads 1 and the jaws travel to the open end (direction 0) or the closed end (direction 1); then it reads 0 and register 512 reads 1. Writing 165 does the same over 3.0 s and is counted in `gripper_forbidden_writes` |
| 257 | force, 20 to 100, initially 50; any other value is `-1` |
| 259 | reference position, 0 to 1000; stored always, obeyed only when initialised |
| 512, 513, 514 | initialised; state 0 to 3; actual position |
| 768, 769, 1026 | 769 reads the direction; any write to the three is counted in `gripper_forbidden_writes` (and after a write to 768 the gripper answers nothing for 1.5 s) |

The jaws move toward the reference at `(400 + 8 * force) * time_scale` per mille per second; state
0 while moving, 1 on arrival. With an object of width `w` set, jaws closing through `o == w` stop
there in state 2; if the object is then removed they go on to the reference and report state 3.

New API (also on the control line): `set_gripper_object(width_permille: int | None)`,
`reset_gripper()` (as after a power cycle: not initialised), `leak_modbus_masters(count: int)`.
`FakeRobotSnapshot` gains `modbus_masters` (five booleans), `gripper_opening_permille`,
`gripper_initialised`, `gripper_state`, `gripper_force`, `gripper_reference`,
`gripper_writes_total`, `gripper_forbidden_writes`.

| Fault | Default | Effect |
|---|---|---|
| `gripper_first_transaction_fails` | `False` | the first register command after each `ModbusCreate` answers `-1` |
| `gripper_silent` | `"off"` | `"error"`: every register command answers `-1` after 0.2 s. `"timeout"`: register commands are never answered |
| `gripper_write_ignored` | `False` | writes answer 0 and change nothing |
| `modbus_create_fails` | `False` | as above |
| `gripper_home_stops_at` | `None` | initialising ends with the jaws at this opening instead of an end |
| `gripper_home_never_finishes` | `False` | register 256 stays 1 |

Acceptance: each rule with raw sockets; masters survive a dropped connection; earlier fake-robot
tests still pass.

## 9. T6.10 Tests

### 9.1 Files

| File | Proves |
|---|---|
| `unit/robot/test_modbus_wire.py`, `test_dh_ag145.py` | T6.1 |
| `unit/core/test_points.py` | T6.2 |
| `unit/core/test_end_effector.py` | T6.5 |
| `unit/test_forbidden_commands.py`, `test_layering.py` | extended: the Modbus and drag names appear only in `backend/robot`; no literal 768, 769, 1026 or 165 is passed to a write anywhere; `open_at_1000` is read only in `dh_ag145.py` and the config model |
| `property/test_gripper_writes.py` | for any sequence of gripper commands, faults and robot states: every `SetHoldRegs` the fake receives targets 256, 257 or 259 with an allowed value; every one is followed by its read-back; none is sent while the Stop latch is set or from a Stop-class path |
| `property/test_modbus_masters.py` | for any sequence of link drops, session resets, failures and restarts of the manager: at most one master is held by the server, and after an orderly shutdown none |
| `property/test_point_tokens.py` | a go-to plan runs at most once and only for the point revision, frames, position, epoch and client it was planned for (`PLAN.md` items 17, 26) |
| `property/test_goto_paths.py` | for random pairs of reachable points: the joint plan's joints stay proportional; the linear plan's samples lie on the line; both keep every cap when simulated |
| `integration/test_goto.py` **x2** | T6.6 criteria 1 to 4 |
| `integration/test_points_api.py` | T6.6 criterion 5; T6.7 criteria 1 to 3 |
| `integration/test_drag.py` | T6.6 criteria 6 to 8; T6.7 criterion 4 |
| `integration/test_gripper.py` **x2** | T6.6 criteria 9 to 12; T6.7 criterion 5 |
| `integration/test_shutdown_phase4.py` | T6.8 |
| `faults/test_gripper_faults.py` | T6.6 criteria 13, 14 and every fault of section 8 during open, poll, home and move: the gripper ends `ok` or `failed` with the documented reason, nothing hangs, a Stop issued meanwhile is sent within 1.1 s |
| `faults/test_drag_faults.py` | each drag fault; a link drop, an alarm and the E-stop in drag mode |
| `integration/test_phase_lock_phase4.py` | T6.6 criterion 15 at levels 2 and 3 |
| `sim/` | section 8 |
| `e2e/` | below |

### 9.2 Browser tests (added to `tests/e2e/`)

| Id | Scenario | Expected |
|---|---|---|
| E41 | save two points; plan and hold a joint go-to from one to the other | the plan shows its duration and speeds; the arm arrives; `motion-status` `arrived` |
| E42 | hold a linear go-to, release half way, hold again | stops; "Hold to continue" with a new plan; arrives; the `tcp-*` readouts stayed on the line within 0.2 mm |
| E43 | re-teach a point while its plan is ready | `goto-run` refuses with the point-changed message |
| E44 | change the active tool frame in the simulator | the point shows "frames differ"; its plan is refused `frames_changed` |
| E45 | drag toggle | the confirmation text; `topbar-state` `drag`; jog and go-to disabled; the simulated hand moves the arm; toggle off; a jog then starts from the new position |
| E46 | drag on, close the holding tab | within 6 s the other tab shows drag mode off and the notice |
| E47 | gripper | "not homed"; Home with its confirmation; Open, Close, slider; an object gives "holding"; removing it gives "dropped" |
| E48 | Stop while holding an object | `stop_latched`; `gripper-grasp` still `holding`; gripper controls disabled until Clear Stop |
| E49 | gripper silent (`error`) | `gripper-comms` `failed` with the cable message; recovers by itself |
| E50 | a whole session without the Simulator panel's robot controls: power on, enable, jog, save two points, go-to both ways by both paths, drag, re-teach, home, grasp, disable | completes; every command the fake robot received is on the allow-lists; `unmodelled_commands` is empty |

### 9.3 Robot checklist walked against the fake robot

The orchestrator walks the Phase 4 robot test of `PLAN.md` section 6 in a real browser with
`--sim`, and T6.9 writes it into `docs/robot-day.md` with every command the robot will receive
listed first: move between two saved points both ways by joint and by linear path; release
mid-move; record a linear move and check its straightness from the CSV (gate: within 1 mm);
drag mode with hands near the arm, then the 10 s hands-off drift check of `gripper.md` 11 from a
recording; home the gripper and **check by eye that the jaws are open** before anything else;
Open and Close without an object; grasp an object; Stop while holding it; note what the
controller does when the gripper is unplugged (only if the user chooses to test it); a normal
work session start to finish; save diagnostics.

## 10. Changes to existing specifications

- `core.md` 2.1: optional key `robots[].end_effector.open_at_1000`. `core.md` 12: diagnostics
  members `end_effector.json` and `points.json`. `EndEffectorDriver` gains the methods of section 4.
- `gripper.md` 11 adds three rules that end drag mode by the server's own action; `core.md` 7.5
  does not list them.
- No route, model or message of `api.md` changes.

## 11. Definition of done

The commands of M4 section 11. Milestone 6 is done when: every criterion above is met and has a
test; the suite and the browser tests pass here and in CI on Windows and Linux, with one and two
fake robots; the walk of 9.3 is complete; the Phase 4 section of `docs/robot-day.md` exists; the
reviewer's findings are resolved. On a real robot the server refuses every Phase 4 command until
`phase pass 3` has been typed at the PC.
