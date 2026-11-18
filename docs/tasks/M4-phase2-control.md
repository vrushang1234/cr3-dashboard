# Milestone 4 — Phase 2: power, enable, Stop, control lock

The first milestone that changes the robot: power on, enable with payload, disable, clear errors,
the speed slider, Stop with its latch and escalation, the control lock and Take Over,
confirmations, disable on idle and on exit, and recovery from the physical E-stop. No motion: the
motion port stays closed. Tag when the gate is green: `phase-2`.

Specifications: `core.md` 3.1, 4.4, 4.5, 6.2, 7 (commands, operations, transitions), `session.md`
5, 7, 9, 10, `api.md` 4 to 7 (the Phase 2 rows), `protocol.md` 4.2, `fake-robot.md` 8,
`motion.md` 12 (the Stop sequence), `gripper.md` 10 (payload). This file adds the work packages,
file ownership, interfaces, the numbers those documents left provisional, acceptance criteria and
tests. Where documents seem to disagree, stop and report it.

**What M4 must never do:** open the motion port; send `ServoJ`, `StartDrag`, `StopDrag` or a
Modbus command; send anything named in `protocol.md` 4.6; connect outside `127.0.0.0/8` in any test
or on the development machine. The six new commands (`PowerOn`, `EnableRobot`, `DisableRobot`,
`ClearError`, `ResetRobot`, `Continue`) reach a socket only when `power` is granted.

## 1. Work packages

Difficulty is **safety-critical** (state changes, Stop, anything that decides whether the robot is
commanded) or **standard**. Packages in one wave share no file and are built in parallel from the
interfaces below.

| Task | Owner | Difficulty | Wave | Files (nobody else edits these) | Needs |
|---|---|---|---|---|---|
| T4.1 Control dashboard client | implementer | standard | A | `backend/robot/dashboard.py`, `backend/robot/wire.py` (additions only) | — |
| T4.2 Stop sequencer | implementer | safety-critical | A | `backend/safety/stop.py` | `motion.md` 12 |
| T4.3 Operations and external-control detection | implementer | safety-critical | A | `backend/core/operations.py`, `backend/core/external.py` | `core.md` 6.2, 7.4 |
| T4.4 Control lock and tokens | implementer | safety-critical | A | `backend/session/control_lock.py`, `backend/session/tokens.py` | `session.md` 5, 7 |
| T4.5 Fake robot: power, enable, alarms, Stop | tester | standard | A | `backend/sim/**` | section 8 |
| T4.6 Core integration | implementer | safety-critical | B | `backend/core/robot_core.py`, `registry.py`, `drivers.py`, `snapshot.py`, `diagnostics.py`, `capabilities.py` | T4.1 to T4.3 |
| T4.7 Phase 2 user interface | implementer | standard | B | `frontend/src/panels/control/**`, `frontend/src/app/**`, `frontend/src/live/**`, `frontend/src/panels/simulator/**`, their unit tests | `api.md`, section 7 |
| T4.8 API routes and control socket | implementer | standard | C | `backend/api/routes_control.py`, `ws_control.py`, `app.py`, `models.py` and `openapi.json` (only if section 10 requires) | T4.4, T4.6 |
| T4.9 Shutdown, exit paths, keep-awake | implementer | safety-critical | C | `backend/api/runtime.py`, `backend/api/__main__.py`, `backend/core/platform_support.py` | T4.6 |
| T4.10 Guides | implementer | standard | C | `docs/operator-guide.md`, `docs/troubleshooting.md`, the Phase 2 section of `docs/robot-day.md` | section 9.3 |
| T4.11 Tests | tester | safety-critical for `property/`, `faults/`; standard otherwise | A–C | `tests/**` | this file to write; merged packages to run |

The orchestrator creates `backend/safety/__init__.py` (a docstring only) before wave A. The M2
rules stand: the implementer does not read `backend/sim/` or `tests/`; the tester does not read
product code before submitting tests; no `fastapi.testclient`; every text file opened with
`encoding="utf-8"`.

## 2. Numbers fixed by this milestone

`core.md` and `session.md` marked these *provisional*; M4 fixes them as written there:

| Number | Value |
|---|---:|
| operation timeouts: `power_on`, `enable`, `disable`, `clear_error`, `clear_stop` | 30, 10, 5, 3, 2 s |
| `enable` must hold its confirmation condition for | 0.2 s |
| `halt` gives up after | 3.0 s |
| lock grace after the holder's connection closes | 5.0 s |
| take-over wait for the arm to be at rest | 3.0 s |
| confirmation lifetime; arm tolerance | 30 s; 0.5 deg |
| Stop rungs (`motion.md` 2) | 1.5, 1.0, 1.5 s |

New in M4 (decisions):

| Number | Value | Meaning |
|---|---:|---|
| `CONTROL_SILENCE_S` | 5.0 s | a control connection that has sent nothing (not even a ping) for this long is closed by the server with `bye` `slow_client` and code 4408; the lock's grace period then starts. This is the Phase 2 heartbeat: a frozen tab cannot keep the lock |
| `EXTERNAL_CONFIRM_MS` | 100 ms | an observation of `core.md` 6.2 latches only if it still holds, with no alarm, this long after it was first seen (an E-stop must read as an alarm, not as "disabled elsewhere") |
| `CONTINUE_AFTER_MS` | 300 ms | during `enable`, `Continue()` is sent once if `enable_status == 1` and `run_queued_cmd == 0` have held this long |

## 3. T4.1 Control dashboard client

```python
# backend/robot/wire.py  (additions)
def power_on_command() -> str: ...        # "PowerOn()"
def enable_robot_command(load_kg: float, center_x_mm: float, center_y_mm: float, center_z_mm: float) -> str: ...
                                          # "EnableRobot(1.300000,0.000000,0.000000,60.000000)"
def disable_robot_command() -> str: ...   # "DisableRobot()"
def clear_error_command() -> str: ...     # "ClearError()"
def reset_robot_command() -> str: ...     # "ResetRobot()"
def continue_command() -> str: ...        # "Continue()"

# backend/robot/dashboard.py  (additions)
POWER_COMMANDS: Final[frozenset[str]] = frozenset(
    {"poweron", "enablerobot", "disablerobot", "clearerror", "resetrobot", "continue"})
DRAG_COMMANDS: Final[frozenset[str]] = frozenset({"startdrag", "stopdrag"})                 # used from M6
MODBUS_COMMANDS: Final[frozenset[str]] = frozenset(
    {"modbuscreate", "modbusclose", "getholdregs", "setholdregs"})                         # used from M6
REPLY_TIMEOUT_S: Final[Mapping[str, float]]     # "poweron": 15.0; the four Modbus names: 1.0; every other name: 2.0

class ControlDashboard(ReadOnlyDashboard):
    def __init__(self, channel: TextChannel, *, extra_commands: frozenset[str]) -> None: ...
    def power_on(self) -> None: ...
    def enable_robot(self, *, load_kg: float, center_mm: Sequence[float]) -> None: ...
    def disable_robot(self) -> Literal["replied", "no_reply"]: ...
    def clear_error(self) -> None: ...
    def reset_robot(self) -> None: ...
    def continue_queue(self) -> None: ...
```

- The allow-list is `READ_ONLY_COMMANDS | extra_commands`. `extra_commands` must be a subset of the
  three sets above (`ValueError` otherwise). `send` is the M1 `send` with that list and the
  per-command timeout; a command off the list raises `CommandNotAllowed` before the socket is
  touched.
- `enable_robot` always sends the four-parameter form. The no-parameter and one-parameter forms are
  never built.
- `disable_robot` returns `"no_reply"` when the request ends in `ConnectionClosed` or
  `ReplyTimeout` (the channel is then closed, as M1 specifies); it does not raise for those. A
  not-in-TCP-mode reply still raises `NotInTcpMode`.

Acceptance: (1) each builder gives exactly the text shown, with `format_number` rules; (2) with
`extra_commands = frozenset()` the class behaves exactly as `ReadOnlyDashboard`; (3) each method
sends one command, checks the echo and ErrorID as M1 does, and uses its timeout from
`REPLY_TIMEOUT_S`; (4) `disable_robot` against a fake robot that closes the connection returns
`"no_reply"` and leaves the channel closed; (5) `backend/robot` still imports only the standard
library.

## 4. T4.2 Stop sequencer

```python
# backend/safety/stop.py   (standard library only; no clock reads)
PHASES: Final = ("planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest")   # the values of StopPhase

class StopAction(Enum):
    ABORT_STREAM = "abort_stream"; SEND_STOP_DRAG = "send_stop_drag"
    SEND_RESET = "send_reset";     SEND_DISABLE = "send_disable"

@dataclass(frozen=True, slots=True)
class StopInputs:
    now_ns: int
    stream_active: bool
    motionless: bool | None        # None: feedback is not fresh
    drag_ours: bool

@dataclass(frozen=True, slots=True)
class StopStatus:
    latched: bool
    phase: str | None              # one of PHASES while latched
    cause: str | None
    armed: bool
    phase_since_ns: int | None

class StopSequencer:
    def __init__(self, *, planned_timeout_s: float = 1.5, reset_timeout_s: float = 1.0,
                 disable_timeout_s: float = 1.5) -> None: ...
    @property
    def status(self) -> StopStatus: ...
    def latch(self, cause: str, inputs: StopInputs) -> tuple[StopAction, ...]: ...
    def advance(self, inputs: StopInputs) -> tuple[StopAction, ...]: ...
    def clear(self) -> None: ...   # ValueError unless the phase is "at_rest"
```

Behaviour is `motion.md` 12 exactly. In addition: a second `latch` while latched changes nothing
(the first cause is kept) and returns no action; `latch` returns `SEND_STOP_DRAG` when
`drag_ours`; every action is returned exactly once per sequence; `advance` on an unlatched
sequencer returns nothing.

Acceptance: (1) the table of `motion.md` 12 as a table-driven test, including armed and unarmed
starts and `motionless` unknown; (2) the worst case reaches `estop_required` exactly 4.0 s after
the latch and never leaves it except to `at_rest`; (3) an unarmed sequence never returns an action
other than at `latch`; (4) no action is ever returned twice; (5) the module imports nothing outside
the standard library and never reads a clock.

## 5. T4.3 Operations and external-control detection

Both are pure: the core feeds them facts and carries out what they return.

```python
# backend/core/operations.py
class OperationKind(Enum): ...      # the seven values of api.md OperationInfo.kind
OPERATION_TIMEOUT_S: Final[Mapping[OperationKind, float]]   # section 2; drag_start, drag_stop: 3.0

@dataclass(frozen=True, slots=True)
class OperationFacts:
    now_ns: int
    fresh: bool
    dashboard_up: bool
    robot_mode: int
    enable_status: int
    error_status: int
    run_queued_cmd: int
    drag_status: int
    replies: tuple[tuple[str, str], ...]   # (command name, "ok" | "rejected" | "no_reply") since the last call

@dataclass(frozen=True, slots=True)
class OperationStep:
    send: tuple[str, ...]           # command names to queue now, in order: "PowerOn", "EnableRobot", "Continue", ...
    done: Literal["succeeded", "failed"] | None
    code: str | None                # when failed: "timeout", "rejected", "link_lost", "alarm"

class Operation:                    # one pending operation; created by the core at admission
    def __init__(self, kind: OperationKind, *, operation_id: str, now_ns: int) -> None: ...
    kind: OperationKind; operation_id: str; t_start_ns: int; timeout_s: float
    def begin(self) -> OperationStep: ...
    def advance(self, facts: OperationFacts) -> OperationStep: ...
```

| Kind | `begin` sends | `advance` | Succeeds when |
|---|---|---|---|
| `power_on` | `PowerOn` | — | fresh feedback shows mode 4 |
| `enable` | `EnableRobot` | sends `Continue` once after `CONTINUE_AFTER_MS` of `enable_status == 1` with `run_queued_cmd == 0` | `enable_status == 1`, mode 5 and `run_queued_cmd == 1` on fresh feedback for 0.2 s without a break |
| `disable` | `DisableRobot` | a `no_reply` is not a failure | fresh feedback shows `enable_status == 0` |
| `clear_error` | `ClearError`, then `GetErrorID` | — | `error_status == 0` and mode not 9 on fresh feedback after the `ClearError` reply |
| `clear_stop` | `Continue`, only if `enable_status == 1` and `run_queued_cmd == 0`; otherwise it succeeds at once | — | `run_queued_cmd == 1` |
| `drag_start`, `drag_stop` | built in M6 (`gripper.md` 11) | | |

An operation fails with `rejected` on a rejected reply to a command it sent, `timeout` at its
timeout (`clear_error` at its timeout fails with `alarm`), `alarm` when an alarm appears during
`power_on` or `enable`, and `link_lost` when the dashboard or feedback link drops, except `disable`,
which keeps waiting through a dashboard reconnect.

```python
# backend/core/external.py
@dataclass(frozen=True, slots=True)
class ExternalFacts:
    now_ns: int
    session_enabled: bool
    robot_mode: int
    enable_status: int
    error_status: int
    drag_status: int
    speed_scaling: float
    recorded_speed_scaling: float | None    # recorded when the enable operation finished
    drag_ours: bool
    stream_active: bool
    in_settle_time: bool
    explaining_operation: OperationKind | None   # the pending operation, if any

class ExternalDetector:
    def update(self, facts: ExternalFacts) -> str | None: ...   # an external_reason of core.md 6.2, once, or None
    def reset(self) -> None: ...                                # at session reset and at acknowledge
```

`update` implements the four rows of `core.md` 6.2 with `EXTERNAL_CONFIRM_MS`. `disable` explains a
disable; `enable` explains a change of the speed ratio; the Stop sequence's `DisableRobot` is
preceded by a session reset and so needs no explaining. Nothing is reported while
`session_enabled` is false or `error_status == 1`.

Acceptance: (1) each row of the table above, driven with constructed facts, including the 0.2 s
hold being restarted by one bad packet and `Continue` being sent at most once; (2) `disable`
survives `no_reply` and a link bounce; (3) every failure code; (4) each `core.md` 6.2 row latches
after 100 ms and not before; an alarm arriving within the 100 ms prevents the latch; a pending
`disable` prevents `disabled_elsewhere`; (5) neither module imports `backend.session` or
`backend.api`, or reads a clock.

## 6. T4.4 Control lock and tokens

```python
# backend/session/control_lock.py   (event-loop objects; time is passed in)
LOCK_GRACE_S: Final = 5.0; TAKE_OVER_TIMEOUT_S: Final = 3.0; CONTROL_SILENCE_S: Final = 5.0

@dataclass(frozen=True, slots=True)
class LockView:
    robot_id: str; available: bool
    holder_client_id: str | None; holder_label: str | None; since_ns: int | None
    in_grace: bool; take_over_by: str | None

@dataclass(frozen=True, slots=True)
class LockChange:
    robot_id: str; how: Literal["automatic", "requested", "take_over", "released", "expired"]
    holder_client_id: str | None; previous_client_id: str | None

@dataclass(frozen=True, slots=True)
class LockResult:
    ok: bool; code: str | None      # "lock_held", "halt_failed", "not_lock_holder", or the capability's reason
    change: LockChange | None

class ControlLocks:
    def __init__(self, availability: Mapping[str, str | None]) -> None: ...   # robot id -> None, or why it has no lock
    def view(self, robot_id: str) -> LockView: ...
    def on_connect(self, client_id: str, label: str, now_ns: int) -> tuple[LockChange, ...]: ...
    def on_disconnect(self, client_id: str, now_ns: int) -> None: ...          # starts the grace period
    def request(self, robot_id: str, client_id: str, now_ns: int) -> LockResult: ...
    def release(self, robot_id: str, client_id: str, now_ns: int) -> LockResult: ...
    def begin_take_over(self, robot_id: str, client_id: str, now_ns: int) -> LockResult: ...
    def poll_take_over(self, robot_id: str, *, at_rest: bool, stream_active: bool,
                       now_ns: int) -> LockResult | None: ...   # None while waiting
    def tick(self, now_ns: int) -> tuple[LockChange, ...]: ...  # expires grace periods
    def holds(self, robot_id: str, client_id: str, *, connected: bool, synced: bool) -> bool: ...

# backend/session/tokens.py
@dataclass(frozen=True, slots=True)
class Binding:
    robot_id: str; client_id: str; action: str; params_digest: str; session_epoch: int
    joints_deg: tuple[float, ...]; point_revision: int | None = None
    frames: tuple[float, ...] | None = None     # user index, tool index, then both definitions (M6)

def params_digest(params: Mapping[str, Any]) -> str: ...   # SHA-256 of json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=True)

class TokenStore:
    def __init__(self, *, max_live_per_client: int = 64) -> None: ...
    def issue(self, binding: Binding, *, lifetime_s: float, now_ns: int, token: str | None = None) -> str: ...
    def redeem(self, token: str, present: Binding, *, arm_tolerance_deg: float, now_ns: int) -> str | None: ...
                                                # None: valid, and now used. Else the void reason of session.md 7
def confirmation_message(action: str, *, payload: PayloadConfig) -> str: ...   # session.md 7 texts
```

Rules beyond `session.md` 5 and 7:

- A lock that becomes free by release or expiry stays free until a `lock_request`; it is not handed
  to another connected tab by itself (decision). Automatic grant happens only at `hello`.
- The holder reconnecting with the same `client_id` inside the grace period keeps the lock.
- `begin_take_over` by the holder, or while another take-over is pending, is refused `lock_held`.
  The caller submits `halt`, then calls `poll_take_over` every 50 ms: at rest with no stream gives
  the change `take_over`; after `TAKE_OVER_TIMEOUT_S` it gives `halt_failed` and the caller
  issues `stop` for that robot.
- `redeem` checks the reasons in the order of the table in `session.md` 7 and consumes the token
  only when it returns `None`.
- The `enable` binding's parameters are `{"mass_kg", "center_mm"}` of the configured payload; the
  other two actions have `{}`.

Acceptance: (1) every row of `session.md` 5 as a table test with an injected clock; (2) grace:
kept at 4.9 s, free at 5.0 s; reconnect inside keeps; (3) the take-over rules, including
`halt_failed` leaving the lock where it was; (4) a robot with no lock refuses every request with
its reason; (5) every void reason of `session.md` 7, each alone and in the documented order;
tokens are `secrets.token_urlsafe(24)`; the 65th live token of a client pushes out the oldest;
(6) the three messages equal `session.md` 7 with the payload filled in; (7) standard library only.

## 7. T4.6 Core integration · T4.8 API · T4.9 Shutdown · T4.7 UI

### 7.1 T4.6 Core

Builds `core.md` 4.4 (priorities, the reserved Stop connection), 4.5, 6.2 (latched), 7.3 to 7.5,
`session.md` 9 (idle) and `motion.md` 12 into `RobotCore`, using T4.1 to T4.3.

```python
# backend/core/drivers.py  (additions)
@dataclass(frozen=True, slots=True)
class CommandResult:                 # gains one field
    accepted: bool; code: str | None; state: RobotState; operation_id: str | None
    data: Mapping[str, Any] | None = None

# backend/core/registry.py  (additions)
class DeviceRegistry:
    def stop_all(self, *, client_id: str | None, reason: str | None) -> tuple[StopResult, ...]: ...
        # submits `stop` to every unit; StopResult: robot_id, state, sent_to_robot
    def any_session_enabled(self) -> bool: ...        # for keep-awake
```

`Command.params` by kind (other kinds take none): `stop` `{"reason"}`; `set_speed` `{"fraction"}`;
`enable` `{"confirmation_ok": bool}`. Session-layer facts always travel in `params` under the keys
`confirmation_ok`, `plan_ok` and `late`; the core copies them into `GuardFacts`.

- The dashboard client is `ControlDashboard` with `POWER_COMMANDS` when `power` is granted, else
  `ReadOnlyDashboard`. `power` is reported `implemented`.
- The supervisor, every 20 ms: advances the pending `Operation` and queues what it sends
  (`COMMAND`; origin from the command); advances the `StopSequencer` and carries out its actions
  (`STOP` jobs; `ABORT_STREAM` has no effect before M5); runs `ExternalDetector`; runs the idle
  timer.
- `stop`: latch with cause `operator`; `sent_to_robot` is true when `power` is granted and the
  dashboard link is up. `clear_stop`: guard G2, then `StopSequencer.clear()`, then the operation.
- `disable` and `auto_disable` perform the session reset before `DisableRobot` is queued.
- When `enable` succeeds: `session_enabled` true, the speed ratio recorded, the payload compared
  (`gripper.md` 10).
- With `reserve_stop_connection`, a second `TextChannel` and thread `cr3-stop-<id>` carry `STOP`
  jobs only. It connects after the main link is up; if it is not connected, `STOP` jobs go to the
  main worker. Its failures never change a `LinkStatus`.
- **Status bytes** (`PLAN.md` section 6, Phase 2): at every change of `enable_status` the packet's
  bytes 1008 to 1039 are kept with the time, `robot_mode` and `enable_status` (the last 20). The
  diagnostics zip gains `robots/<id>/status_bytes.jsonl` and `robots/<id>/operations.jsonl` (the
  last 200 operations: id, kind, origin, start, end, outcome, code).
- Events: `operation`, `stop`, `external`, and the idle `notice`, as `api.md` 7.

Acceptance:

1. From `DISABLED`: `enable` with a valid confirmation sends exactly `EnableRobot(1.300000,
   0.000000,0.000000,60.000000)` (and `Continue()` only if the queue was not running), reaches
   `ENABLED_IDLE`, sets `session_enabled`, and the fake robot's payload equals the configuration.
2. `disable` reaches `DISABLED` whether the fake robot replies, closes the connection, or is slow;
   the dashboard link recovers by itself; `session_epoch` has risen by one.
3. `power_on` from `POWERED_OFF` passes through `POWERING_ON` to `DISABLED` with both reply
   timings; every other command is refused `busy` meanwhile, except those marked † in `core.md` 7.3.
4. **E-stop recovery from the dashboard alone:** `press_estop` gives `ERROR` with alarm 116;
   `clear_error` fails with `alarm` while the button is pressed; after `release_estop`:
   `clear_error`, `power_on`, `enable` end in `ENABLED_IDLE`. No other command is needed.
5. `clear_error` with a persistent alarm fails and lists it; a later `enable` that raises the alarm
   again fails once and is **not** retried (`core.md` 7.4).
6. The command table: for every state reachable with the fake robot and every Phase 2 command, the
   core's verdict equals `check_command`; Phase 3 and 4 commands still answer `not_implemented`.
7. Stop: accepted in every state; latched before `submit` returns; `STOP_LATCHED` when enabled;
   `clear_stop` refused `stop_in_progress` before `at_rest` and `not_latched` when clear. With
   the fake arm made to drift: `ResetRobot()` 1.5 s after the latch; with `reset_ignored`,
   `DisableRobot()` 1.0 s later; with `disable_ignored` as well, `estop_required` 1.5 s later, each
   within +/-0.1 s, each command sent exactly once. With the arm still at latch time nothing is
   sent and the phase is `at_rest` within 0.3 s.
8. A `STOP` job is sent before every queued `COMMAND`, `QUERY` and `POLL` job; with the reserved
   connection it is sent while a 2 s request is in flight on the main one.
9. External control: each row of `core.md` 6.2 (using the fake robot's direct setters) latches
   `EXTERNAL_CONTROL`, resets the session and survives until `acknowledge_external`; pressing the
   fake E-stop does not latch it.
10. Idle: with the attendance clock not touched for `idle_disable_s` (shortened in the test), an
    arm in `ENABLED_IDLE`, `ENABLED_UNCLAIMED` or `STOP_LATCHED` at rest is disabled once with the
    notice; one in `ERROR` or `PAUSED` is not, and is disabled as soon as its state allows.
11. Without `power` in the grant: the client is `ReadOnlyDashboard`, every Phase 2 command is
    refused `phase_locked`, `stop` latches and reports `sent_to_robot` false, and the fake robot
    receives nothing but read-only queries.
12. `set_speed` stores 0.05 to 1.0, is 0.25 after every start, and sends nothing to the robot.
13. No M2 acceptance criterion regresses; `connections_total["motion"] == 0`;
    `unmodelled_commands == ()`.

### 7.2 T4.8 API routes and control socket

Implements the Phase 2 rows of `api.md` 4, the lock messages of 6.3 and the events of 7.

- Order of checks as `session.md` 1. `POST /stop` passes checks 1 to 3 only and answers after
  `stop_all` returns.
- `POST .../confirmations`: `enable` issues a token bound as section 6; `drag_start` and
  `gripper_home` answer `501` (phase 4). `POST .../enable` redeems it (`confirmation_void` with the
  reason in `details`), then submits.
- `PUT .../speed` answers `SpeedSetting` with both products. `PUT .../config/payload` validates
  against the model, saves through `core.md` 9 and publishes `config`.
- Control socket: `on_connect` at `hello`; `lock_request`, `take_over`, `lock_release` as section
  6; `control_state` to every control connection at every change, with `you_hold` per recipient and
  `code` set only for the requester of a refused request; `CONTROL_SILENCE_S`; a lock tick every
  50 ms.
- "Lock" routes need `holds(..., connected, synced)`, else `403 not_lock_holder` with the holder
  in `details`.

Acceptance: (1) every Phase 2 route and message behaves as `api.md` says, through
`httpx.ASGITransport` and a real server; Phase 3 and 4 routes still answer `501`; `openapi.json`
unchanged unless section 10 applies; (2) the check order: a request failing several checks gets
the first; (3) two tabs: the first holds, the second is refused `not_lock_holder` on every lock
route and may always Stop; Take Over moves the lock only at rest; (4) a confirmation is void after
30 s, after use, from another tab, after a session reset and after the arm moved 0.5 deg;
(5) a silent control connection is closed at 5 s and its lock freed 5 s later; (6) no handler
blocks the event loop on robot or file work.

### 7.3 T4.9 Shutdown, exit paths, keep-awake

Adds step 4 of `session.md` 10.1 (steps 2, 3 and 5 are placeholders that return at once until M5
and M6) and the `session_enabled` condition of 10.3.

Acceptance: (1) on `SIGINT` and `SIGTERM`, and on Windows on each of the five console events, an
arm in `ENABLED_IDLE` is disabled (`DisableRobot` seen by the fake robot, `enable_status == 0`)
before the process exits, within 4.0 s, exit code 0 or 130; (2) an arm in `ERROR` or `PAUSED` is
sent no `DisableRobot`; (3) a fake robot that never answers does not hold the exit beyond 4.5 s;
(4) the Windows handler blocks until the sequence has finished; tested in CI on Windows by sending
`CTRL_BREAK_EVENT` to a server in its own process group, and on every platform by calling the
registered handler with each event code; (5) keep-awake is held exactly while a robot is
`session_enabled`, a recording is active or a self-test runs; (6) the `start` tool restarts a
killed server, and the restarted server requires Enable again (the arm is `ENABLED_UNCLAIMED`).

### 7.4 T4.7 User interface

Built against `api.md` only. `data-testid` values are binding. Controls appear only when `power`
is `implemented`; they are disabled, with the capability's `message`, when it is not `available`.

`LiveStore` gains: `getControl(robotId)` returning `{lock, youHold, code, message}` or null;
`requestLock`, `takeOver`, `releaseLock` (each sends one message, never repeated); the topic
`control:<robot id>`.

| Element | `data-testid` | Behaviour |
|---|---|---|
| Stop | `stop-button` | `StopButton` in the Stop region, in every tab, lock or not. One click sends one `POST /stop`. If no answer arrives in 1 s or it fails: `stop-unconfirmed` shows "The server did not confirm Stop. Use the emergency stop button." The button is never disabled or covered |
| Clear Stop | `clear-stop` | shown while `stop.latched`; enabled when `phase` is `at_rest` and this tab holds the lock |
| Stop status | `stop-status` | `data-phase`, `data-cause`; the cause in words |
| E-stop instruction | `estop-overlay` | covers the page except the Stop region while `phase` is `estop_required`, with the text of `motion.md` 12 |
| control holder | `topbar-control` | "You have control", "Controlled by {label}", or "Nobody has control"; `data-you-hold` |
| lock buttons | `lock-request`, `lock-take-over`, `lock-release` | Take control (lock free), Take Over (held by another), Release (held by this tab) |
| Power On | `power-on` | enabled in `powered_off` |
| Enable | `enable` | asks `POST .../confirmations`, shows `ConfirmDialog` `confirm-enable` with the server's `message`; on confirm sends `POST .../enable` once with the token |
| Disable | `disable` | one click, no confirmation |
| Clear Errors | `clear-errors` | enabled in `error` |
| speed slider | `speed-slider`, `speed-readout` | 5 to 100 %; sends `PUT .../speed` on release; shows the two resulting speeds; `data-fraction` |
| operation | `operation-status` | the pending operation's kind and a progress bar to its timeout; the last result with its `code` in words |
| external control | `banner-external`, `external-acknowledge` | the message of `core.md` 6.2 and its button |
| payload | `payload-mass`, `payload-cx`, `payload-cy`, `payload-cz`, `payload-save`, `payload-note` | the configured and the reported payload; Save sends `PUT .../config/payload`; the note "Takes effect when the dashboard is restarted." |
| Simulator additions | `sim-estop-press`, `sim-estop-release`, `sim-external-disable`, `sim-external-speed`, `sim-drift`, `sim-stop-ignored` | `press_estop`, `release_estop`, `set_power`, `set_speed_ratio`, `set_joint_speeds`, the faults `reset_ignored` and `disable_ignored` |

Every lock-requiring control is disabled with the hint "Another tab has control" unless
`youHold`. A refused request shows the server's `message`. Nothing is retried. No control reacts
to a key.

Acceptance: (1) every element exists with its test id and behaves as listed against a fake store;
(2) `stop-button` is reachable by `elementFromPoint` at 1280x720 and 1920x1080 with every dialog
and with `estop-overlay` open; (3) a rejected or unanswered request is never sent again; (4) the
M3 unit and browser tests still pass.

## 8. T4.5 Fake robot additions (tester)

`fake-robot.md` 8 with these numbers and additions. All six commands leave `unmodelled_commands`.

| Command | Exact behaviour |
|---|---|
| `PowerOn()` | powered off: "powering on" (mode 1) for `10.0 / time_scale` s, then powered, disabled. Reply at once, or at the end with `power_on_reply_delayed`. Otherwise reply 0, no change |
| `EnableRobot(...)` | 0, 1 or 4 arguments. `-1` while powered off, powering on, or in alarm. A load outside 0 to 3 or an offset outside +/-500 is `-4000k`. Otherwise: store the payload (4 arguments), speed ratio back to `studio_speed_ratio`, drift speeds to zero, queue running unless `queue_stopped_after_enable`, "enabled since `ClearError`" true, and `enable_status` 1 after `1.0 / time_scale` s |
| `DisableRobot()` | `enable_status` 0 after `0.3 / time_scale` s; drift speeds to zero |
| `ClearError()` | removes every alarm not in `persistent_alarms` and not held by the E-stop; "enabled since `ClearError`" false |
| `ResetRobot()` | drift speeds to zero; with `reset_stops_queue`, queue not running |
| `Continue()` | queue running, not paused |

New API (also as control-line operations of the same names): `press_estop()`, `release_estop()`,
`set_queue(*, running: bool, paused: bool)`. `press_estop` powers off, disables and adds controller
alarm 116, which `ClearError` cannot remove until `release_estop`.

| Fault | Type and default | Effect |
|---|---|---|
| `power_on_reply_delayed` | `False` | as above |
| `enable_ignored` | `False` | `EnableRobot` replies 0 and nothing changes |
| `enable_raises_alarms` | `()` | every `EnableRobot` adds these controller alarms instead of enabling (the joint-limit loop of `PLAN.md` section 3) |
| `queue_stopped_after_enable` | `False` | the queue is not running after enable until `Continue()` |
| `payload_not_reported` | `False` | the payload fields of the packet stay zero |
| `disable_closes_connection` | `False` | `DisableRobot` takes effect and the connection is closed without a reply |
| `disable_ignored`, `reset_ignored` | `False` | the command replies 0 and nothing changes |
| `reset_stops_queue` | `False` | as above |
| `persistent_alarms` | `frozenset()` | ids `ClearError` leaves in place |

Acceptance: each row with raw sockets; mode derivation including mode 1; the M1 and M2 fake-robot
tests still pass; the motion port still answers nothing and records every command as unmodelled.

## 9. T4.11 Tests

### 9.1 Files

| File | Proves |
|---|---|
| `unit/robot/test_control_dashboard.py` | T4.1 |
| `unit/safety/test_stop_sequencer.py` | T4.2 criteria 1 to 5 |
| `unit/core/test_operations.py`, `test_external.py` | T4.3 |
| `unit/session/test_control_lock.py`, `test_tokens.py` | T4.4 |
| `unit/test_forbidden_commands.py`, `test_layering.py` | extended: `backend/safety` imports the standard library only; the six new command names appear only in `backend/robot/wire.py`, `dashboard.py` and `backend/core/operations.py`; `ServoJ`, drag and Modbus names appear nowhere in `backend/core`, `backend/session`, `backend/api` |
| `property/test_stop_properties.py` | for any sequence of inputs: once latched, the phase only moves forward or to `at_rest`; `clear` works only from `at_rest`; no action twice; an unarmed sequence sends nothing |
| `property/test_lock_properties.py` | for any interleaving of connects, disconnects, requests, take-overs and ticks: at most one holder per robot; the lock changes hands by take-over only with `at_rest` true and no stream (`PLAN.md` item 19) |
| `property/test_token_properties.py` | a token redeems at most once; never for another client, action, parameters, epoch or a moved arm (`PLAN.md` item 17) |
| `property/test_command_properties.py` | for any reachable state and any Phase 2 command sequence against a model of the fake robot: nothing but the allow-list is sent; `DisableRobot` from `auto_disable` is never sent from drag, running, paused or error (item 20); no command other than Stop-class is sent while latched |
| `integration/test_power_enable.py` **x2** | T4.6 criteria 1 to 6, 12, 13 |
| `integration/test_stop.py` **x2** | T4.6 criteria 7, 8; `POST /stop` latches every robot when one of two is disconnected |
| `integration/test_external_control.py` | T4.6 criterion 9 |
| `integration/test_idle_disable.py` | T4.6 criterion 10 |
| `integration/test_phase_lock_power.py` | T4.6 criterion 11, with a phase-lock file at levels none, 0 and 1 |
| `integration/test_api_control.py` **x2**, `test_ws_lock.py` | T4.8 |
| `integration/test_shutdown_disable.py` | T4.9, with real server processes |
| `faults/test_control_faults.py` | each fault of section 8 during each operation it can affect: the operation ends `succeeded` or `failed` with the documented code, never hangs past its timeout, and the state equals the derivation afterwards |
| `faults/test_estop_recovery.py` | T4.6 criterion 4, also with the E-stop pressed while enabling and while a Stop sequence runs |
| `sim/` | section 8 |
| `e2e/` | below |

### 9.2 Browser tests (added to `tests/e2e/`)

| Id | Scenario | Expected |
|---|---|---|
| E20 | Enable | dialog text names 1.3 kg and (0, 0, 60); confirm: `topbar-state` `enabled_idle`; Disable: `disabled` |
| E21 | Stop | `stop-status` `data-phase="at_rest"`, `topbar-state` `stop_latched`; Clear Stop, Enable and Disable follow the command table of `core.md` 7.3 and every other lock control is disabled; Clear Stop returns to `enabled_idle` |
| E22 | Stop with drift and both ignore faults | `estop-overlay` appears within 5 s; `stop-button` is still the element at its own centre |
| E23 | two tabs | the second shows "Controlled by tab-xxxx" and its controls disabled; its `stop-button` works; Take Over moves control; the first tab's controls disable |
| E24 | close the holding tab | within 6 s the other tab shows "Nobody has control" and `lock-request` |
| E25 | E-stop recovery with the Simulator panel | the steps of T4.6 criterion 4 using only page controls |
| E26 | external disable | `banner-external`; Acknowledge clears it; Enable is needed again |
| E27 | enable dialog left open 31 s, then confirmed | the server refuses; the page says the confirmation expired; nothing was re-sent |
| E28 | server killed and restarted while enabled | after reload the state is `enabled_unclaimed` and the page asks for Enable |
| E29 | keys and overlays | E15 and E16 of M3 repeated with the Phase 2 controls present |

### 9.3 Robot checklist walked against the fake robot

The orchestrator walks the Phase 2 robot test of `PLAN.md` section 6 in a real browser with
`--sim`, and T4.10 writes the same steps into `docs/robot-day.md`: enable and disable confirmed
from the status panel; save diagnostics disabled and enabled and compare `status_bytes.jsonl`;
Take Over between two tabs; Stop latches and clears; close the server window, Ctrl+C, and kill the
process, noting after each whether the arm is disabled (the kill leaves it enabled: the known
limit); press the E-stop once and recover from the dashboard alone; note whether the payload
fields follow `EnableRobot`, whether `DisableRobot` drops the connection, and whether `Continue()`
was needed. Every command the robot receives in that section is listed there beforehand, so the
user's go-ahead covers exactly those.

## 10. Changes to existing specifications

M4 changes no route, model or message of `api.md`. It adds:

- `CommandResult.data`, `DeviceRegistry.stop_all`, `any_session_enabled`, and the reserved
  `Command.params` keys (section 7.1).
- `backend/safety/stop.py` is built in M4, though `README.md` 3 lists `backend/safety` under M5.
- Diagnostics members `status_bytes.jsonl` and `operations.jsonl`.
- Close code 4408 is reused for a silent control connection (section 2).

If T4.8 finds that `api.md` cannot express something this file requires, it stops and reports; it
does not edit the models by itself.

## 11. Definition of done

The commands of `M2-phase1-server.md` section 11 and of `M3-phase1-ui.md` section 7, plus:

```
.venv/bin/python -m pytest tests/property tests/faults -q
```

Milestone 4 is done when: every criterion above is met and has a test; the suite and the browser
tests pass here and in CI on Windows and Linux, with one and with two fake robots; the walk of
section 9.3 is complete; the Phase 2 section of `docs/robot-day.md` exists; the reviewer's findings
are resolved. The server then refuses every Phase 2 command on a real robot until
`phase pass 1` has been typed at the PC.
