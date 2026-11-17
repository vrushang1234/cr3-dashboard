# Milestone 2 — the Phase 1 server

Monitor-only server: core, state machine, session basics, the API contract for every phase,
recording, diagnostics, self-test, tools. The tag `phase-1` is set after Milestone 3 (the UI).

Specifications: `docs/architecture/core.md`, `session.md`, `api.md`, `tools.md`, and for the wire
`protocol.md`, `fake-robot.md`, `README.md`. This file adds the work packages, file ownership, the
exact Python interfaces between packages, acceptance criteria and the test list. Where this file
and an architecture document seem to disagree, stop and report it.

**What M2 must never do:** send any dashboard command outside `READ_ONLY_COMMANDS`, open the motion
port, or connect to anything but the addresses in the configuration under test. No test and no
agent uses an address outside `127.0.0.0/8`.

## 1. Work packages

Packages in the same wave have no file in common and are built in parallel, each from the
interfaces in this file, not from each other's code.

| Task | Owner | Model | Wave | Files (nobody else edits these) | Needs |
|---|---|---|---|---|---|
| T2.1 Config, models, capabilities, storage | implementer | Opus | A | `backend/core/errors.py`, `config.py`, `models.py`, `capabilities.py`, `storage.py`; `config.example.yaml` | — |
| T2.2 Snapshot records, state machine, feedback tracker | implementer | Fable | A | `backend/core/snapshot.py`, `state_machine.py`, `tracker.py` | M1 `backend/robot` |
| T2.3 Session basics and platform support | implementer | Opus | A | `backend/session/origin.py`, `instance_lock.py`, `phase_lock.py`, `clients.py`; `backend/core/platform_support.py` | T2.1 interfaces |
| T2.4 API models and schema export | implementer | Opus | A | `backend/api/models.py`, `schema.py`, `export_schema.py`, `openapi.json` | — (from `api.md`) |
| T2.5 Periodic ticker | implementer | Fable | A | `backend/control/ticker.py` | — |
| T2.6 Fake robot additions | tester | Opus | A | `backend/sim/**` | section 9 |
| T2.7 Concurrent core | implementer | Fable | B | `backend/core/events.py`, `drivers.py`, `robot_core.py`, `registry.py`, `sim_process.py` | T2.1, T2.2, T2.8 interface |
| T2.8 Recording, logs, diagnostics | implementer | Opus | B | `backend/core/recording.py`, `logs.py`, `diagnostics.py` | T2.1, T2.2 |
| T2.9 Timing self-test | implementer | Fable | B | `backend/core/selftest.py` | T2.5, T2.7 interface |
| T2.10 Tools | implementer | Opus | B | `backend/tools/_common.py`, `setup.py`, `update.py`, `start.py`, `doctor.py`, `phase.py`, `ui_build.py` | T2.1, T2.3 |
| T2.11 API server | implementer | Opus | C | `backend/api/runtime.py`, `app.py`, `middleware.py`, `routes_*.py`, `ws_telemetry.py`, `ws_control.py`, `static.py`, `__main__.py` | all of A and B |
| T2.12 Wrappers and guides | implementer | Sonnet | C | `scripts/*.bat`, `scripts/*.sh`; `docs/setup-guide.md`, `docs/operator-guide.md`, `docs/troubleshooting.md`; the Phase 1 section of `docs/robot-day.md` | T2.10 |
| T2.13 Tests for M2 | tester | Opus (fault and property tests), Sonnet (routine unit tests) | A–C | `tests/**` | specifications to write; merged packages to run |

Rules:

- The orchestrator creates `backend/core/__init__.py`, `backend/session/__init__.py`,
  `backend/api/__init__.py` and `backend/control/__init__.py` before wave A, each holding only a
  docstring. Nobody edits them, and every import names the module
  (`from backend.core.config import load_config`).
- The M1 rule stands: the implementer does not read `backend/sim/` or `tests/`; the tester does
  not read the product code before submitting its tests. Each may run the other's merged work.
- No new Python dependency is needed. Async tests use `asyncio.run` or the pytest plugin that
  ships with `anyio`. REST is tested through `httpx.AsyncClient` with `httpx.ASGITransport`;
  WebSockets against a real server on localhost with the `websockets` client; never
  `fastapi.testclient` (`CLAUDE.md`).
- Every text file is opened with `encoding="utf-8"`.
- Layering (`README.md` 3, `core.md` 1) is extended by: `backend.core` never imports
  `backend.session` or `backend.api`; `backend.session` never imports `backend.api`; nothing but
  `tests` imports `backend.sim`; `backend.tools.setup`, `update`, `ui_build` and `_common` import
  only the standard library and each other. `tests/unit/test_layering.py` is extended to check it.

## 2. T2.1 Config, models, capabilities, storage

```python
# backend/core/errors.py
class CoreError(Exception): ...
class ConfigError(CoreError):
    problems: tuple[str, ...]          # one "{file}: {field}: {problem}" line each; str(e) is the first
class StorageError(CoreError):
    path: Path
class UnknownRobot(CoreError):
    robot_id: str

# backend/core/models.py
@dataclass(frozen=True, slots=True)
class RobotModelSpec:
    model: str
    robot_type: int
    joint_count: int
    limit_ceilings_deg: tuple[tuple[float, float], ...]
    max_payload_kg: float
    ui_model: str | None
ROBOT_MODELS: Final[Mapping[str, RobotModelSpec]]          # core.md 2.2

# backend/core/config.py   (pydantic models, frozen, extra="forbid")
class AddressConfig(BaseModel): host: str; dashboard_port: int; motion_port: int; feedback_port: int
class PayloadConfig(BaseModel): mass_kg: float; center_mm: tuple[float, float, float]
class EndEffectorConfig(BaseModel): driver: str; name: str; slave_id: int
class RobotConfig(BaseModel): ...      # the robots[] fields of core.md 2.1, same names
class ServerConfig(BaseModel): ...
class LimitsConfig(BaseModel): ...
class RecordingConfig(BaseModel): ...
class SimulatorConfig(BaseModel): ...
class Config(BaseModel):
    config_version: int
    server: ServerConfig
    limits: LimitsConfig
    recording: RecordingConfig
    robots: tuple[RobotConfig, ...]
    simulator: SimulatorConfig

def load_config(path: Path) -> Config: ...                 # raises ConfigError
def config_to_json(config: Config) -> dict[str, Any]: ...  # plain JSON values, field names of core.md 2.1
def with_addresses(config: Config, addresses: Mapping[str, AddressConfig]) -> Config: ...   # for --sim
def resolve_data_dir(config: Config, repository_root: Path) -> Path: ...

# backend/core/capabilities.py
class Capability(Enum):
    MONITOR = "monitor"; RECORD = "record"; POWER = "power"; JOG = "jog"; STEP = "step"
    POINTS = "points"; GOTO = "goto"; DRAG = "drag"; GRIPPER = "gripper"
CAPABILITY_PHASE: Final[Mapping[Capability, int]]          # core.md 3.1
ALL_CAPABILITIES: Final[frozenset[Capability]]

@dataclass(frozen=True, slots=True)
class CapabilityStatus:
    capability: Capability
    phase: int
    implemented: bool
    unlocked: bool
    available: bool
    reason: str | None
    message: str

def capability_statuses(*, implemented: frozenset[Capability], granted: frozenset[Capability],
                        has_end_effector: bool, limits_configured: bool,
                        passed: int | None, simulated: bool) -> tuple[CapabilityStatus, ...]: ...

# backend/core/storage.py
def write_atomic(path: Path, data: bytes) -> None: ...
def backup_file(path: Path, *, kind: str, data_dir: Path, keep: int = 10) -> Path | None: ...
def read_versioned(path: Path, *, kind: str, current_version: int, data_dir: Path,
                   fail_closed: bool = False) -> tuple[dict[str, Any] | None, str | None]: ...
        # (document or None if missing, name of the backup used or None); raises StorageError
def write_versioned(path: Path, document: Mapping[str, Any], *, kind: str, data_dir: Path,
                    backup: bool) -> Path | None: ...
```

Acceptance:

1. `config.example.yaml` is byte for byte the text of `core.md` 2.3 and loads without error.
2. Every field, default and range of `core.md` 2.1 holds; each violation, including an unknown
   key, a duplicate YAML key, a wrong type, a host name instead of an IPv4 literal, duplicate robot
   ids and clashing addresses, raises `ConfigError` whose line names the field path as written in
   2.1. Several problems in one file are all reported.
3. Joint limits outside the model's ceiling, `lower >= upper`, the wrong number of pairs, a payload
   above the model's maximum and a tool speed cap above 250 are refused.
4. `load_config` opens no socket and resolves no name.
5. `write_atomic` never leaves a partial file under the final name when interrupted at any point
   (tested by failing the replace), and retries a `PermissionError` from `os.replace` five times.
6. The version and corruption rules of `core.md` 9 hold, including `fail_closed`.
7. `capability_statuses` returns all nine in table order with the reasons of `core.md` 3.1.

## 3. T2.2 Snapshot records, state machine, tracker

`backend/core/snapshot.py` holds the records of `core.md` 5 exactly, plus:

```python
class LinkState(Enum): OFF = "off"; CONNECTING = "connecting"; UP = "up"; DOWN = "down"

@dataclass(frozen=True, slots=True)
class LinkStatus:
    port: Literal["dashboard", "feedback", "motion"]
    state: LinkState
    reason: str | None                 # core.md 4.2
    since_ns: int
    attempts: int
    next_attempt_ns: int | None

class StopPhase(Enum): PLANNED_STOP = "planned_stop"; RESET_ROBOT = "reset_robot"
                       DISABLE_ROBOT = "disable_robot"; ESTOP_REQUIRED = "estop_required"; AT_REST = "at_rest"
def link_message(reason: str | None, *, host: str, port: int) -> str: ...     # core.md 4.2
```

```python
# backend/core/tracker.py
FRESH_MAX_AGE_MS: Final = 100.0; FRESH_MAX_LAG_MS: Final = 50.0; LAG_WINDOW_S: Final = 30.0
REST_SPEED_DEG_S: Final = 0.5;   REST_TIME_MS: Final = 200.0

class FeedbackTracker:                 # one per robot; used by the reader thread only
    def __init__(self) -> None: ...
    def new_connection(self) -> None: ...
    def accept(self, packet: FeedbackPacket, t_rx_ns: int) -> FeedbackView: ...
    @property
    def rest_since_ns(self) -> int | None: ...
    @property
    def counters(self) -> TrackerCounters: ...     # timestamp_regressions, clock_steps, lag_ms_max_10s, packet_rate_hz
def is_fresh(view: FeedbackView | None, now_ns: int) -> bool: ...

# backend/core/state_machine.py
class RobotState(Enum): ...            # the fifteen of core.md 7.1; values are the lower-case names
class CommandKind(Enum): ...           # the twenty-three rows of core.md 7.3; values are the row names

@dataclass(frozen=True, slots=True)
class StateInputs:
    dashboard: LinkStatus
    feedback_link: LinkStatus
    robot_type_ok: bool
    robot_mode: int
    error_status: int
    run_queued_cmd: int
    session_enabled: bool
    stop_latched: bool
    stop_cause: str | None
    external_latched: bool
    external_reason: str | None
    drag_ours: bool
    stream_active: bool
    queue_move_active: bool
    in_settle_time: bool               # within 0.5 s after a stream of ours ended

def derive_state(inputs: StateInputs) -> tuple[RobotState, str | None]: ...   # core.md 7.2; total, pure

@dataclass(frozen=True, slots=True)
class GuardFacts:                      # everything a guard of core.md 7.3 reads
    dashboard_up: bool; feedback_fresh: bool; at_rest: bool; enable_status: int
    stop_latched: bool; stop_at_rest: bool; external_latched: bool; operation_pending: bool
    limits_configured: bool; gate_ready: bool; command_late: bool
    confirmation_ok: bool; plan_ok: bool
    has_end_effector: bool; end_effector_ok: bool; gripper_homed: bool

@dataclass(frozen=True, slots=True)
class Verdict:
    allowed: bool
    code: str | None                   # the refusal code; None when allowed

COMMAND_CAPABILITY: Final[Mapping[CommandKind, Capability | None]]
COMMAND_PHASE: Final[Mapping[CommandKind, int]]
COMMAND_TABLE: Final[Mapping[CommandKind, Mapping[RobotState, Literal["Y", "g", "-"]]]]

def check_command(kind: CommandKind, state: RobotState, facts: GuardFacts, *,
                  implemented: frozenset[Capability], granted: frozenset[Capability]) -> Verdict: ...
def state_message(state: RobotState, reason: str | None, *, link_text: str, detail: str) -> str: ...
```

`check_command` applies the four steps of `core.md` 7.3 in order. For `run_plan` the capability is
`step` or `goto`, passed in by the caller as the plan's kind; the table entry is the same.

Acceptance:

1. `COMMAND_TABLE` equals the table of `core.md` 7.3 cell for cell, and `derive_state` equals 7.2
   rule for rule (a test holds its own literal copy of both).
2. `derive_state` returns for every possible `StateInputs`, with `robot_mode` any integer; it has
   no side effect and reads no clock.
3. `check_command` returns the first failing code in the documented order; with every Phase 2–4
   capability absent from `implemented` each of those commands gives `not_implemented`.
4. `stop`, `halt`, `motion_heartbeat`, `motion_stop` and `set_speed` are allowed in all fifteen
   states for every `GuardFacts`. No motion-starting command (`jog_start`, `run_plan`,
   `drag_start`, `gripper_*`) is allowed in any state while `stop_latched` is true.
5. The tracker implements `core.md` 4.3: lag, the 30 s window, the clock-step reset,
   `controller_dt_ms`, rest time; `is_fresh` is exactly F1 and F2 and F3.
6. `accept` takes under 50 microseconds median on this machine and allocates no growing structure.
7. No message of `state_message` or `link_message` is empty, non-ASCII, or calls Stop a safety
   function; none contains the word "safe".

## 4. T2.3 Session basics and platform support

```python
# backend/core/platform_support.py      (the only module using msvcrt, fcntl, ctypes.windll, signal handlers)
class FileLock:
    def __init__(self, path: Path) -> None: ...
    def acquire(self) -> bool: ...     # False if another process holds it; never waits
    def release(self) -> None: ...
    @property
    def held(self) -> bool: ...
def user_state_dir() -> Path: ...
class KeepAwake:
    def set(self, wanted: bool) -> None: ...       # idempotent; no-op off Windows
    def close(self) -> None: ...
def install_exit_handlers(request_shutdown: Callable[[str], None],
                          wait_done: Callable[[float], bool]) -> None: ...     # session.md 10.2

# backend/session/origin.py
TOKEN_PLACEHOLDER: Final = "__CR3_SESSION_TOKEN__"
def new_token() -> str: ...
def token_matches(expected: str, offered: str | None) -> bool: ...
@dataclass(frozen=True, slots=True)
class OriginVerdict:
    allowed: bool
    code: Literal["bad_host", "bad_origin"] | None
def check_origin(*, method: str, headers: Mapping[str, str], port: int) -> OriginVerdict: ...
def needs_token(*, method: str, path: str) -> bool: ...
def security_headers(*, port: int, is_index: bool, is_hashed_asset: bool) -> Mapping[str, str]: ...

# backend/session/instance_lock.py
class InstanceLocks:
    def __init__(self, data_dir: Path, *, need_robot_lock: bool) -> None: ...
    def acquire(self) -> ServerInfo | None: ...    # None: both taken. Else what server.json says of the holder
    def write_info(self, info: ServerInfo) -> None: ...
    def release(self) -> None: ...                 # also removes server.json
def running_server(data_dir: Path) -> ServerInfo | None: ...     # probe for tools: takes and frees the lock

# backend/session/phase_lock.py
@dataclass(frozen=True, slots=True)
class PhaseLock:
    readable: bool
    problem: str | None
    records: tuple[PhaseRecord, ...]               # robot_id, host, passed, history
def load_phase_lock(data_dir: Path) -> PhaseLock: ...            # never raises, never writes
def passed_level(lock: PhaseLock, robot: RobotConfig) -> int | None: ...
def grant_for(passed: int | None, *, simulated: bool) -> frozenset[Capability]: ...
def write_phase_lock(data_dir: Path, records: Sequence[PhaseRecord]) -> None: ...   # called by backend/tools/phase.py only

# backend/session/clients.py
class ClockOffset:
    def age_ms(self, t_client_ms: float, t_rx_ns: int) -> float: ...   # raises ValueError on a bad t_ms
    @property
    def synced(self) -> bool: ...
class ClientRegistry: ...              # connect, disconnect, replace-by-client-id, counts per channel, labels
```

Acceptance:

1. `check_origin` implements `session.md` 2 for every combination of `Host`, `Origin` and
   `Sec-Fetch-Site`, header names compared without regard to case. `OPTIONS` is always refused.
2. `needs_token` is false only for `GET /api/v1/health` and for paths outside `/api/`.
3. Two processes cannot both hold a `FileLock` on one path, on Linux and on Windows; killing the
   holder frees it; `acquire` never blocks.
4. `InstanceLocks` takes the robot lock only when asked; `CR3_ROBOT_LOCK_PATH` redirects it and
   logs a warning.
5. `grant_for` equals the table of `session.md` 8.2; `passed_level` needs both id and host to
   match; an unreadable, invalid or newer file gives `readable=False` and level none for every
   robot; `load_phase_lock` never modifies the file.
6. `ClockOffset` reproduces `session.md` 4, including rejection of a decreasing `t_ms` and
   `synced` after five messages.
7. `install_exit_handlers` on Windows handles the five console events and blocks as specified; on
   Linux `SIGINT` and `SIGTERM`. Nothing outside `platform_support.py` imports `msvcrt`, `fcntl`
   or `ctypes`.

## 5. T2.4 API models and schema export · T2.5 Periodic ticker

**T2.4.** `backend/api/models.py` holds every model of `api.md` sections 2, 5, 6, 7 and 11 under
exactly those names and field names. `backend/api/schema.py` declares every route of `api.md` 4
and 11 with its models and status codes, without needing a runtime:

```python
def build_openapi() -> dict[str, Any]: ...        # the document of api.md 10; imports no backend.core thread code
def schema_bytes() -> bytes: ...                  # the exact bytes written to openapi.json
def schema_sha256() -> str: ...
ROUTE_PHASE: Final[Mapping[tuple[str, str], int]] # (method, path template) -> phase
# python -m backend.api.export_schema [--check]
```

Acceptance: (1) every route of `api.md` 4 and 11 is in the document with its request model, its
success status and model, and `ErrorResponse` for 4xx and 5xx; (2) the five WebSocket unions are in
`components.schemas` and are discriminated on `type` (`Event` on `kind`); (3) `ErrorCode` contains
exactly the codes of `api.md` 2; (4) `schema_bytes()` is identical on Linux and Windows and from
run to run; (5) `--check` exits 0 on the committed file and 1 after any model change; (6) request
models reject unknown fields and out-of-range values with the ranges of `api.md` 5.

**T2.5.**

```python
# backend/control/ticker.py
@dataclass(frozen=True, slots=True)
class Tick:
    index: int          # the tick number of this deadline
    due_ns: int
    woke_ns: int
    skipped: int        # deadlines passed over since the previous tick
class PeriodicTicker:
    def __init__(self, period_s: float, *, clock_ns: Callable[[], int] = time.perf_counter_ns,
                 sleep: Callable[[float], None] = time.sleep) -> None: ...
    def start(self) -> None: ...
    def wait_next(self) -> Tick: ...
```

Acceptance: (1) `core.md` 13.1 exactly, proven with an injected clock and sleep: deadlines are
absolute, a late wake-up does not shift later deadlines, missed deadlines are skipped and counted
and never produce two ticks closer than half a period; (2) on this machine 2,000 real ticks of
30 ms have no skip and a largest lateness under 5 ms; (3) no busy-waiting: CPU time used over
those ticks is under 2 % of wall time.

## 6. T2.7 Concurrent core · T2.8 Recording, logs, diagnostics · T2.9 Self-test

```python
# backend/core/events.py
@dataclass(frozen=True, slots=True)
class Event:
    seq: int; t_ns: int; utc: datetime; robot_id: str | None
    level: Literal["info", "warning", "error"]; kind: str; message: str; data: Mapping[str, Any]
class EventBus:
    def __init__(self, capacity: int = 5000) -> None: ...
    def publish(self, *, kind: str, message: str, robot_id: str | None = None,
                level: Literal["info", "warning", "error"] = "info",
                data: Mapping[str, Any] | None = None) -> int: ...
    def since(self, after_seq: int, *, limit: int = 1000) -> tuple[tuple[Event, ...], bool]: ...
    @property
    def last_seq(self) -> int: ...
    @property
    def first_seq(self) -> int: ...

# backend/core/drivers.py
@dataclass(frozen=True, slots=True)
class Command:
    robot_id: str
    kind: CommandKind
    params: Mapping[str, Any]
    origin: Literal["operator", "idle_timer", "shutdown", "server"]
    client_id: str | None
@dataclass(frozen=True, slots=True)
class CommandResult:
    accepted: bool
    code: str | None
    state: RobotState
    operation_id: str | None

class RobotUnit(Protocol):
    robot_id: str
    def start(self) -> None: ...
    def stop(self, *, timeout_s: float = 3.0) -> None: ...
    def snapshot(self) -> RobotSnapshot: ...                      # never blocks
    def submit(self, command: Command) -> CommandResult: ...      # never blocks on robot I/O
    def plot_samples(self, after_seq: int, *, limit: int = 500) -> tuple[PlotSample, ...]: ...
    def capability_statuses(self) -> tuple[CapabilityStatus, ...]: ...
    def recorder(self) -> Recorder: ...
    def diagnostics_view(self) -> RobotDiagnostics: ...           # copies of the rings of core.md 12

class RobotDriver(Protocol):
    name: str
    def models(self) -> Mapping[str, RobotModelSpec]: ...
    def implemented(self) -> frozenset[Capability]: ...
    def create(self, robot: RobotConfig, *, config: Config, granted: frozenset[Capability],
               simulated: bool, events: EventBus, data_dir: Path,
               end_effector: "EndEffectorDriver | None") -> RobotUnit: ...

class EndEffectorDriver(Protocol):
    name: str
    kind: Literal["gripper"]
    def implemented(self) -> bool: ...
    def describe(self, config: EndEffectorConfig) -> EndEffectorDescription: ...   # features and ranges of core.md 3.3

def robot_driver(name: str) -> RobotDriver: ...                  # KeyError for an unknown name
def end_effector_driver(name: str) -> EndEffectorDriver: ...

# backend/core/robot_core.py
class RobotCore: ...                   # the dobot_cr_v3 RobotUnit; constructed only by its driver

# backend/core/registry.py
class DeviceRegistry:
    def __init__(self, config: Config, *, grants: Mapping[str, frozenset[Capability]],
                 simulated: frozenset[str], data_dir: Path) -> None: ...
    events: EventBus
    robot_ids: tuple[str, ...]
    def start(self) -> None: ...
    def stop(self, *, timeout_s: float = 3.0) -> None: ...
    def unit(self, robot_id: str) -> RobotUnit: ...               # raises UnknownRobot
    def snapshot(self, robot_id: str) -> RobotSnapshot: ...
    def submit(self, command: Command) -> CommandResult: ...
    def touch_attendance(self) -> None: ...

# backend/core/sim_process.py
class SimProcess:
    def __init__(self, robot_id: str, simulator: SimulatorConfig, *, robot_type: int) -> None: ...
    def start(self, *, timeout_s: float = 10.0) -> AddressConfig: ...
    def control(self, op: str, args: Mapping[str, Any], *, timeout_s: float = 2.0) -> dict[str, Any]: ...
    def stop(self) -> None: ...

# backend/core/recording.py
CSV_COLUMNS: Final[tuple[tuple[str, str], ...]]                   # the 56 (name, unit) pairs of core.md 10.1
def format_row(view: FeedbackView, first_t_rx_ns: int) -> str: ...
class Recorder:
    def __init__(self, robot: RobotConfig, config: RecordingConfig, *, data_dir: Path, events: EventBus) -> None: ...
    def start(self, *, label: str | None = None) -> RecordingInfo: ...   # raises RecordingError(code)
    def stop(self, *, reason: str = "operator") -> RecordingInfo: ...
    def offer(self, view: FeedbackView) -> None: ...              # reader thread; never blocks
    def active(self) -> RecordingInfo | None: ...
    def list(self) -> tuple[RecordingInfo, ...]: ...
    def delete(self, name: str) -> None: ...
    def close(self) -> None: ...                                  # stop with reason "shutdown"

# backend/core/logs.py
def configure_logging(data_dir: Path, *, console_level: str) -> Callable[[], None]: ...   # returns the flush-and-stop function

# backend/core/diagnostics.py
def export_diagnostics(registry: DeviceRegistry, *, data_dir: Path, context: DiagnosticsContext,
                       note: str | None) -> Path: ...             # context: config, ui build, instance id, sim, descriptors as JSON

# backend/core/selftest.py
class SelfTest:
    def __init__(self, registry: DeviceRegistry, *, data_dir: Path) -> None: ...
    def start(self, duration_s: float = 60.0) -> str: ...         # test id; raises if one is running
    def status(self) -> SelfTestProgress: ...
    def finish(self, web: WebProbeResults) -> SelfTestResult: ...  # called by the web layer when the time is up
    def latest(self) -> SelfTestResult | None: ...
```

Acceptance for T2.7:

1. Against a healthy fake robot the snapshot reaches `DISABLED` within 1.0 s of `start()`, with
   both links `up`, decoded values equal to the fake robot's, and `packet_rate_hz` 125 +/- 5.
2. The fake robot receives only `RobotMode()` and `GetErrorID()`, never a command outside
   `READ_ONLY_COMMANDS`; `connections_total["motion"] == 0`; `unmodelled_commands == ()`.
3. Every snapshot is self-consistent: `derive_state` of its own fields equals its `state`; `seq`
   rises by one; `snapshot()` never blocks (called 100,000 times from a second thread while the
   core runs, none taking over 1 ms).
4. Read cycle, drain-to-newest and the counters follow `core.md` 4.3: with `feedback_pause_s` a
   burst counts one `backlog_event`, the published view is the burst's last packet, and the
   recorder was offered every packet.
5. Each link reason of `core.md` 4.2 is produced by its fault and cleared when the fault is; the
   retry delays are 0.2, 0.5, 1.0, 2.0, 2.0 s within +/-0.15 s; the two links recover independently.
6. Both not-in-TCP-mode forms give `NOT_IN_TCP_MODE` within 3 s and recover within 3 s of the
   fault being cleared, whether the fault existed at start or appeared mid-session.
7. A wrong `robot_type` gives `WRONG_ROBOT`; modes 2, 6, 7 (unclaimed), 8, 11 and an unknown mode
   give `EXTERNAL_CONTROL` with the reasons of 7.2 and leave it when the mode returns.
8. Alarms: fetched within 0.5 s of the error flag changing, described through `AlarmTable`,
   refreshed every `alarm_refresh_s`, an `alarms` event per change. A `poll` exchange is an event
   only as `core.md` 4.4 says.
9. The priority queue serves `STOP` before `COMMAND` before `QUERY` before `POLL`, first in first
   out within a class, with the bounds of 4.4 (tested on the queue directly).
10. Every Phase 2–4 `CommandKind` submitted to the core returns `not_implemented` and changes
    nothing; with `granted` lacking `monitor` the unit opens no socket and reports `phase_locked`.
11. `stop()` returns within 3 s in every state, leaves no thread of the unit alive and no socket
    open; 30 start/stop cycles leak nothing.
12. Two cores on two fake robots run side by side with independent state.
13. Control threads never write a file, format JSON or call a logging handler (checked by
    patching `open`, `json.dumps` and the handlers and asserting the calling thread).
14. `SimProcess` starts a fake robot on free ports, relays control operations, and the child
    exits within 2 s of `stop()` or of the parent's death.

Acceptance for T2.8:

1. A 10 s recording against the fake robot has 1250 +/- 15 rows, contiguous `packet_seq`, strictly
   increasing `host_time_s`, `controller_time_ms` rising by 8, the 56 header names of `core.md`
   10.1 in order, and every value equal to the packet's, formatted as specified.
2. With a writer made slow in the test, rows are dropped, counted in `dropped_rows` and in the
   meta file, visible as `packet_seq` gaps, and `offer` still returns in under 100 microseconds.
3. `max_duration`, `disk_low` (patched), `shutdown` and `error` stop reasons; `interrupted` on
   restart; one recording at a time (`already_recording`); labels validated.
4. The log file is valid JSON lines with the fields of `core.md` 11, rotates at 10 MB keeping
   five, and contains every exchange; logging from a control thread does no formatting or I/O on
   that thread.
5. The diagnostics zip has every member of `core.md` 12; `feedback_tail.bin` decodes through
   `Resynchroniser` to the packets listed in `feedback_tail.json`; a member made to fail is
   reported in `manifest.json` and the rest are present; the file appears only under its final
   name.

Acceptance for T2.9:

1. A 10 s run against a fake robot yields every check of `core.md` 13.3 with a value, and the
   verdict rule holds for constructed inputs (`PASS`, `FAIL`, `INCOMPLETE` with the unmet
   condition named).
2. It starts and deletes its own recording; a failed run keeps it; one run at a time.
3. With `feedback_pause_s` injected during a run, `ticks_not_fresh` or `publish_gap_max_ms` fails
   the run.
4. The result file is `format_version` 1 and equals the API's `SelfTestResult`.

## 7. T2.10 Tools

Build to `tools.md`. Binding beyond it:

```python
# backend/tools/_common.py
def check_python() -> int | None: ...                  # None if 3.14, else prints the message and returns 3
Runner = Callable[[Sequence[str], Path | None], int]   # (argv, cwd) -> exit code; tests replace it
# backend/tools/ui_build.py   (standard library only)
def read_current_build(data_dir: Path) -> UiBuild | None: ...
def validate_build(folder: Path) -> UiBuild: ...       # raises UiBuildError(problem)
def build_and_swap(repository_root: Path, data_dir: Path, run: Runner) -> UiBuild: ...
# each of setup, update, start, doctor, phase:
def main(argv: Sequence[str] | None = None, *, run: Runner | None = None) -> int: ...
```

Acceptance:

1. Each tool returns the exit codes of `tools.md` 1 for each situation named there; none prints a
   traceback or a non-ASCII character.
2. `setup` and `update` import nothing outside the standard library (checked in a subprocess
   started with `-I -S`, as in M1).
3. `update` changes nothing and exits 5 while a server holds the checkout lock; exits 1 on a dirty
   checkout; with `--to` checks out detached; on a detached head without `--to` lists the tags;
   then runs `setup` as a new process (seen through the runner).
4. The UI swap: a build that fails at any of steps 1 to 4 of `tools.md` 7 leaves `current.json`
   and the current build untouched; a good build becomes current with the old one as previous;
   older builds and temporary folders are removed; an invalid build is never made current.
5. `start` refuses with 4, 5, 6 and 7 in the situations of T2 to T5; restarts a child that exits
   with a crash code at most five times; does not restart after 0, 130 or a refusal code; with
   `--no-restart` exits 70 after the first crash; opens the browser only on the first launch and
   never with `--no-browser`.
6. `doctor` produces D01 to D14 with the statuses of `tools.md` 5; skips D12 to D14 with
   `--no-robot`, with an invalid config and while a server runs; against a fake robot it sends only
   `RobotMode()` and never touches the motion port; `--json` is valid JSON.
7. `phase pass` enforces every refusal of `tools.md` 6 and writes only after the exact typed
   confirmation; `revoke` only lowers; both keep a backup; `status` explains an unreadable file.
   `write_phase_lock` is called from `backend/tools/phase.py` and nowhere else.

## 8. T2.11 API server · T2.12 Wrappers and guides

```python
# backend/api/runtime.py
@dataclass(frozen=True)
class RuntimeOptions:
    config: Config
    config_path: Path
    data_dir: Path
    port: int
    simulated: frozenset[str]                       # robot ids whose fake robot the caller started
    sim_processes: Mapping[str, SimProcess]         # empty unless --sim
    ui_dir: Path | None                             # None: no UI is served (503 page)
class ServerRuntime:
    def __init__(self, options: RuntimeOptions) -> None: ...     # reads the phase lock; builds the registry; draws token and instance id
    token: str
    instance_id: str
    registry: DeviceRegistry
    def start(self) -> None: ...
    def request_shutdown(self, reason: str) -> None: ...         # idempotent; session.md 10.1
    def wait_shutdown(self, timeout_s: float) -> bool: ...
# backend/api/app.py
def create_app(runtime: ServerRuntime) -> FastAPI: ...           # usable under httpx.ASGITransport without lifespan
# backend/api/__main__.py
def main(argv: Sequence[str] | None = None) -> int: ...          # tools.md 4.2
```

`simulated` is non-empty in exactly two callers: the `--sim` path of `__main__`, and tests. A robot
named in it whose host is not in `127.0.0.0/8` is treated as real (`core.md` 3.5).

Acceptance for T2.11:

1. Every Phase 1 route of `api.md` 4 behaves as specified; every Phase 2–4 route answers
   `501 not_implemented` with its phase after passing origin, token, build and robot-id checks, and
   has no effect. The OpenAPI document the running app serves equals `openapi.json`.
2. The order of checks of `session.md` 1 holds: a request failing several gets the first failure.
   Every error response is an `ErrorResponse`, including validation errors and unknown paths under
   `/api/`.
3. Origin protection: each barrier of `session.md` 2 refuses its case on REST and on both
   WebSocket handshakes; no response carries an `Access-Control-*` header; the security headers
   and the CSP are present; the token appears in the served `index.html` exactly once and nowhere
   else (not in logs, events, diagnostics, `server.json` or any URL).
4. `/ws/telemetry`: `state` at `telemetry_hz` +/- 10 % for each subscribed robot, built once per
   robot per period; latest-wins proven with a client that stops reading (the server's memory for
   it stays bounded and other clients are unaffected); `plot` batches carry every packet once,
   in order, with `gap_before` after an overflow; events arrive in order without gaps; replay after
   reconnect follows the table of `api.md` 6.2; a slow client is closed with 4408.
5. `/ws/control`: `hello`, `welcome`, five-ping sync, `pong` with `age_ms`, `selftest_report`,
   `control_state` with `available` false; every Phase 2–3 message answered `not_implemented`;
   4401, 4409 and 4410 as specified.
6. The handlers never block the event loop on robot, file or zip work (recording start and stop,
   diagnostics and self-test completion run on worker threads); event-loop delay stays under 50 ms
   during a diagnostics export.
7. Version handshake: every row of `api.md` 9.
8. `--sim` starts one fake robot per configured robot, marks them simulated, registers the
   simulator route; without `--sim` that route is 404.
9. Start-up follows `tools.md` 4.2; exit codes 4, 5 and 6; shutdown on `SIGINT`/`SIGTERM` (and the
   console events on Windows) completes within 4 s, stops recordings with `shutdown`, removes
   `server.json`, leaves no fake-robot child, and exits 0 or 130.
10. With two robots configured, routes and both sockets serve both with independent state.

**T2.12.** Wrappers exactly as `tools.md` 8 (ten of `setup`, `update`, `start`, `doctor`, `phase`,
plus `preflight.bat` and `preflight.sh`). Guides in plain language for the operator: setup on the
bench PC from a fresh Windows account; daily operation of Phase 1; a troubleshooting table with
one row per `core.md` 4.2 message, per `doctor` failure and per refusal page of `api.md` 9; the
Phase 1 section of `docs/robot-day.md` following the Phase 1 robot test of `PLAN.md` section 6.
Acceptance: each `.sh` passes `sh -n` and each wrapper returns its tool's exit code (tested on the
matching platform in CI); no guide calls the software Stop a safety function or names any folder
outside this repository.

## 9. T2.6 Fake robot additions (tester)

Additions to `fake-robot.md`; everything there stays as it is.

1. **Brought forward from M5:** `faults.feedback_pause_s` (`float`, default `0.0`). Setting it to
   `d > 0` makes the ticker stop sending for `d` seconds, then send every missed packet at once,
   in order, each with its own `timestamp_ms`; the attribute then returns to `0.0`.
2. **New faults:**

| Attribute | Type and default | Effect |
|---|---|---|
| `feedback_delay_s` | `0.0` | every packet is sent this long after its tick; `timestamp_ms` is unchanged (old data delivered late) |
| `feedback_timestamp_frozen` | `False` | `timestamp_ms` stops advancing while packets continue |

3. **Standalone command.** `python -m backend.sim` gains:

```
--robot-type N  --time-scale X  --feedback-period-s S  --studio-speed-ratio P
--initial-enabled  --initial-powered-off  --demo-motion  --control-stdin
```

   - The JSON line reports the ports **actually bound** (so `0` can be asked for) and adds
     `"pid"`. It is flushed at once.
   - `--demo-motion`: each joint follows `initial + 5 deg * sin(2 pi t / T_j)` with periods
     `T_j` of 11, 13, 17, 19, 23 and 29 s, by updating the joint speeds every tick. It can be
     switched at run time.
   - `--control-stdin`: after the JSON line the process reads one JSON object per line from
     standard input and writes one reply line per request to standard output, flushed. **When
     standard input reaches end of file the process stops the fake robot and exits 0**, so it
     never outlives the server that started it.

4. **Control line protocol.** Request `{"id": <int>, "op": "<name>", "args": {...}}`. Reply
   `{"id": <same>, "ok": true, "result": <value or null>}` or
   `{"id": <same>, "ok": false, "error": "<text>"}`. A line that is not such an object gets
   `{"id": null, "ok": false, "error": "..."}`. Requests are handled in order.

| `op` | `args` | Maps to | `result` |
|---|---|---|---|
| `snapshot` | — | `snapshot()` | the `FakeRobotSnapshot` fields; tuples as arrays; the two masks as 16-digit hex strings |
| `set_joints` | `joints_deg` | `set_joints` | null |
| `set_joint_speeds` | `speeds_deg_s` | `set_joint_speeds` | null |
| `set_power` | `powered`, `enabled` | `set_power` | null |
| `set_alarms` | `controller`: list; `servo`: object keyed `"1"` to `"6"` | `set_alarms` | null |
| `set_digital_inputs`, `set_digital_outputs` | `mask_hex` | the setters | null |
| `set_speed_ratio` | `percent` | `set_speed_ratio` | null |
| `set_payload` | `load_kg`, `center_x_mm`, `center_y_mm`, `center_z_mm` | `set_payload` | null |
| `select_frames` | `user_index`, `tool_index` | `select_frames` | null |
| `define_frame` | `kind`, `index`, `pose` (six numbers) | `define_frame` | null |
| `set_listening` | `port`, `listening` | `set_listening` | null |
| `drop_connections` | `port` | `drop_connections` | null |
| `set_fault` | `name`, `value` | assigns `faults.<name>`; enums by their string value, sets as arrays, bytes as Latin-1 strings, tuples as arrays | null |
| `reset_faults` | — | `faults.reset()` | null |
| `demo_motion` | `enabled` | starts or stops the demo motion (stopping zeroes the speeds) | null |
| `received` | — | `received()` | list of `{port, connection_id, text, name}` |
| `clear_received` | — | `clear_received()` | null |

   A `ValueError` from the API, an unknown `op`, an unknown fault name or a value of the wrong type
   is `ok: false` and changes nothing.

Acceptance: each addition does what its row says, tested with raw sockets and a raw pipe; the
process exits within 1 s of its input closing; the existing M1 fake-robot tests still pass.

## 10. T2.13 Tests

Layout as M1, with `tests/unit/core/`, `tests/unit/session/`, `tests/unit/api/`,
`tests/unit/tools/`. Shared fixtures: `core_factory` (a `RobotCore` on a `fake_robot`, stopped
afterwards); `server` (a real `backend.api` server on a free localhost port, in a thread of the
test process, on in-process fake robots, with a temporary data directory); `server_process` (the
same as a subprocess started with `--sim`). Fixtures taking a `robots` parameter run with one and
with two fake robots; the files marked **x2** below use it (`PLAN.md` item 47).

| File | Proves |
|---|---|
| `unit/core/test_config.py` | T2.1 criteria 1 to 4, one case per field of `core.md` 2.1 |
| `unit/core/test_storage.py` | T2.1 criteria 5 and 6 |
| `unit/core/test_capabilities.py` | T2.1 criterion 7 |
| `unit/core/test_state_table.py` | T2.2 criteria 1, 3, 4, 7 against a literal copy of the tables |
| `unit/core/test_tracker.py` | T2.2 criteria 5 and 6 with constructed packets and clocks |
| `unit/core/test_events.py` | sequence without gaps under four publishing threads; `since` with and without overflow |
| `unit/core/test_priority_queue.py` | T2.7 criterion 9 |
| `unit/core/test_recording_format.py` | `format_row` for a packet with literal values; the 56 columns |
| `unit/control/test_ticker.py` | T2.5 |
| `unit/session/test_origin.py` | T2.3 criteria 1 and 2 as a table of header combinations |
| `unit/session/test_instance_lock.py` | T2.3 criteria 3 and 4, with real child processes |
| `unit/session/test_phase_lock.py` | T2.3 criterion 5; the levels table; fail closed |
| `unit/session/test_clients.py` | T2.3 criterion 6; replacement by `client_id` |
| `unit/api/test_schema.py` | T2.4, including `export_schema --check` and a literal list of every route with its phase |
| `unit/api/test_models.py` | request validation ranges; `RobotState` built from a snapshot round-trips |
| `unit/tools/test_ui_build.py`, `test_setup.py`, `test_update.py`, `test_start.py`, `test_doctor.py`, `test_phase.py` | T2.10, with the runner replaced and temporary repositories |
| `unit/test_layering.py`, `test_time_sources.py`, `test_forbidden_commands.py` | extended to the new packages; the forbidden-command scan now covers `backend/core`, `backend/session`, `backend/api` for every name in `protocol.md` 4.2 to 4.6 and `ServoJ` |
| `unit/test_phase_lock_writers.py` | `write_phase_lock` has one caller; no route or message handler references the phase-lock path |
| `property/test_state_properties.py` | `derive_state` is total and deterministic; any snapshot's state equals its derivation; the invariants of T2.2 criterion 4 over arbitrary `GuardFacts` |
| `property/test_tracker_properties.py` | `lag_ms >= 0`; a stream delivered on time is always fresh; any packet delivered more than 50 ms late relative to an on-time one within the window is not |
| `property/test_event_replay.py` | for any interleaving of publishes and reconnects, a client applying `api.md` 6.2 sees every event once, in order, or is told to reset |
| `property/test_origin_properties.py` | no header combination with a foreign `Host` or `Origin` is allowed |
| `integration/test_core_monitor.py` **x2** | T2.7 criteria 1 to 3, 8, 10 to 12 |
| `integration/test_core_feedback.py` | T2.7 criterion 4; `feedback_delay_s` switched on mid-stream makes the view not fresh; `feedback_timestamp_frozen` likewise |
| `integration/test_recording.py`, `test_logs.py`, `test_diagnostics.py`, `test_selftest.py` | T2.8, T2.9 |
| `integration/test_api_rest.py` **x2** | T2.11 criteria 1, 2, 7, 10 through `httpx.ASGITransport` |
| `integration/test_api_origin.py` | T2.11 criterion 3, REST and both handshakes, against a real server |
| `integration/test_ws_telemetry.py` **x2**, `test_ws_control.py` | T2.11 criteria 4 and 5 against a real server |
| `integration/test_server_process.py` | T2.11 criteria 8 and 9; `start` supervising a real child; two servers on one data directory |
| `integration/test_doctor_robot.py` | T2.10 criterion 6 against a fake robot |
| `integration/test_real_captures.py` | extended: each capture's packets also pass through `FeedbackTracker` and `format_row` |
| `faults/test_core_links.py` | T2.7 criteria 5 to 7: every `core.md` 4.2 reason, by its fault, with recovery |
| `faults/test_server_faults.py` | a fake robot that dies and returns while clients are connected: `state` messages never stop, `fresh` goes false within 150 ms, events and messages name the reason, everything recovers without a restart |
| `sim/` | T2.6 |

A `slow` test runs the server on two fake robots for 10 minutes with a telemetry client, a
recording and two self-tests, and asserts: no thread or file-handle growth, memory growth under
20 MB, zero dropped rows, both self-tests `PASS` or `INCOMPLETE` only for lack of a browser.

## 11. Definition of done

The orchestrator runs, from the repository root with the shared environment:

```
.venv/bin/python -m ruff check .
.venv/bin/python -m ruff format --check .
.venv/bin/python -m pytest
.venv/bin/python -m backend.api.export_schema --check
.venv/bin/python -m backend.tools.doctor --no-robot      # must run and report; D05 and D06 may fail until M3 and a local config exist
.venv/bin/python -m backend.api --sim --port 8137 --data-dir <temporary folder>      # then GET /api/v1/health, Ctrl+C
```

Milestone 2 is done when:

1. Every acceptance criterion above is met and has a test in section 10.
2. The suite passes here and in CI on Windows and Linux; CI also runs the schema check.
3. The last command serves health, bootstrap and state for the simulated robot, and exits 130
   within 4 s of Ctrl+C leaving no child process.
4. The reviewer's findings are resolved.
