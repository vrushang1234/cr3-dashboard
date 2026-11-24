# The API contract

The complete REST and WebSocket contract between the server and its clients for **Phases 1 to 4**.
The UI is built against this document now. Each route and message is marked with the phase that
implements it; a build that does not implement it yet still declares it and answers
`not_implemented` (section 3).

Behaviour behind the routes is specified in `core.md` (state machine, recording, diagnostics,
self-test) and `session.md` (origin protection, lock, tokens, phase lock). Where a later
milestone's specification refines a Phase 2–4 behaviour it may add fields to these models; it may
not rename or remove any.

Contents: 1 conventions · 2 errors · 3 not available yet · 4 routes · 5 models · 6 WebSockets ·
7 events · 8 capability descriptors · 9 version handshake · 10 one definition, generated types ·
11 simulator routes

## 1. Conventions

- REST base path `/api/v1`. WebSockets at `/ws/telemetry` and `/ws/control`. Everything else is
  the built UI. The application serves no schema document of its own (`/openapi.json`, `/docs`
  and `/redoc` are `404 not_found`); the tool of section 10 builds the document itself (BOARD.md
  ruling 187(g)).
- **A request body is at most 64 KiB** (65,536 bytes), and so is a WebSocket frame from a client.
  A longer body is answered `422 invalid_request` (`path` `body`, `problem` `too_large`) without
  being parsed, where the route reads its body, so after the robot, lock and phase checks of
  `session.md` 1 (a body no route reads is not judged: a `GET`'s, a static file's); a longer
  frame closes the socket with 4400 and the `bye` text "A frame was longer than 64 KiB.". The web
  server itself takes no frame longer than 128 KiB (131,072 bytes) and closes with 1009, so that
  what the server spends on a frame is bounded before any token is judged (ruling 191(c)). A
  client that drops its connection while its body is read ends the request quietly: one line at
  INFO, no error and no answer (ruling 191(d)).
  `POST /stop` is the exception: its body is never read, whatever its length (ruling 187(d)).
- **A route that takes no body accepts no body or `{}`** and answers anything else with
  `422 invalid_request`: `clear-stop`, `power-on`, `disable`, `clear-errors`,
  `external-control/acknowledge`, `alarms/refresh`, `recordings/stop`, `drag/stop`,
  `end-effector/connect` and every `DELETE`. `POST /stop` is the exception again (ruling 187(c)).
- Bodies are JSON, UTF-8. WebSocket frames are text frames holding one JSON object with a `type`.
- **Every route and message names a robot id**, in the path or as `robot_id`. The exceptions are
  server-wide: health, bootstrap, diagnostics, self-test, config, and **Stop, which needs none and
  stops every robot the dashboard has command of** (every robot whose `power` is available; a
  robot without it is listed and left alone: section 5.4, BOARD.md ruling 167).
- Field names are `snake_case` and carry their unit: `_deg`, `_deg_s`, `_mm`, `_mm_s`, `_s`, `_ms`,
  `_kg`, `_percent`, `_permille`, `_hz`, `_bytes`.
- `t_ms` is **server time**: milliseconds since server start on the server's `perf_counter`, as a
  number. `*_utc` is wall-clock time, ISO 8601 with `Z`, for labels only.
- Joint arrays have `joint_count` numbers, J1 first. A pose is six numbers
  `[x_mm, y_mm, z_mm, rx_deg, ry_deg, rz_deg]`. A frame definition is a pose.
- 64-bit masks are strings of 16 lower-case hexadecimal digits (JSON numbers cannot hold them).
- Enumerations are lower-case strings. Robot states are the names of `core.md` 7.1 in lower case.
- **Requests are parsed strictly**, every request model, REST and WebSocket (BOARD.md rulings 97 and 108).
  Unknown fields are rejected. A number must be a JSON number of the right kind: no string, no
  boolean, and an integer field takes no fraction. A boolean must be a boolean and a string a
  string. `NaN`, `Infinity` and `-Infinity` are not numbers. Each transport answers in its own
  vocabulary:
  - REST: `422 invalid_request`, with the field in `details.fields` (`path`, `problem`).
  - WebSocket: a message that fails parsing is answered with an `error` message (`bad_message`)
    and otherwise ignored; a `motion_start` that fails parsing but names a robot and a motion is
    answered with a `motion_state` `refused` (`bad_message`) (section 6.3). A `motion_stop` that
    fails parsing still stops the motion when its sender owns it (section 6.3; BOARD.md rulings
    115(f) and 116(e)). A frame that contains `NaN` or `Infinity`, or a number too large for a
    float (`1e400`), is not JSON at all and closes the socket with 4400 (`bad_message`), as any
    other frame that is not a JSON object does.
  - `POST /stop` takes no body and reads none: the latch is set whatever is sent with it (on each
    robot that can have one, section 5.4). Nothing is logged from a body (BOARD.md ruling 189(b)).

  Clients ignore unknown fields in responses and unknown message `type`s and event `kinds` (the
  version handshake, section 9, makes that a formality).
- Request headers:

| Header | Sent on | Meaning |
|---|---|---|
| `X-CR3-Token` | every `/api/` request except `GET /api/v1/health` | the per-start token (`session.md` 2) |
| `X-CR3-Client` | every `/api/` request from a tab | the `client_id` (`session.md` 4); required on routes marked "lock" |
| `X-CR3-Build` | every `/api/` request from the UI | the UI's build id (section 9); optional for other clients |

## 2. Errors

Every response with a status of 400 or above has this body, including validation failures (the
framework's default validation body is replaced):

```python
class ErrorBody(BaseModel):
    code: ErrorCode                 # stable, machine-readable
    message: str                    # one sentence for the operator, ASCII
    robot_id: str | None
    details: dict[str, JsonValue]   # keys per code, below; {} when none

class ErrorResponse(BaseModel):
    error: ErrorBody
```

`ErrorCode` is a closed set. WebSocket `error`, `motion_state` and `control_state` messages use the
same codes.

| Code | HTTP | Meaning | `details` |
|---|---:|---|---|
| `invalid_request` | 422 | the body, a parameter or a header is malformed or out of range, or breaks the strict rules of section 1 (an unknown field, a value of the wrong JSON type, a fraction in an integer field, `NaN`, `Infinity`); `PUT .../config/joint-limits` also answers it for a joint whose soft range is empty (section 5.5) | `fields`: list of `{path, problem}` |
| `token_missing`, `token_invalid` | 401 | `session.md` 2 | |
| `bad_host`, `bad_origin` | 403 | `session.md` 2 | |
| `build_mismatch` | 409 | section 9 | `server_ui_build_id`, `client_build_id` |
| `not_found` | 404 | no such route, recording, point, plan or file | |
| `unknown_robot` | 404 | no robot with that id | |
| `not_implemented` | 501 | section 3 | `phase` |
| `shutting_down` | 503 | the server is stopping. From the shutdown's first act every unit refuses every command with it except `stop`, `motion_stop` and the sequence's own (`session.md` 10.1, BOARD.md ruling 129(a)); a request that races the shutdown may be answered `not_lock_holder` instead, because the shutdown closes the tabs (ruling 133(b)). The units that start something that lasts refuse with it too: a recording, a self-test and a diagnostics file are not started once the shutdown has begun, also by a request that had passed the web layer before it (ruling 187(b)) | |
| `not_lock_holder` | 403 | `session.md` 5 | `holder_client_id`, `holder_label` |
| `lock_held`, `halt_failed` | 409 | `session.md` 5. Since M6 a `take_over` while the robot is in drag mode (on every robot, whatever its grant) is answered `state_refused` with the message "drag mode is on: end it in the tab that has control, or press Stop" where `power` and `drag` are both implemented and unlocked, and "drag mode is on: turn it off at the robot" on every other robot (BOARD.md rulings 117(b) and 167(c); the rule is `session.md` 5) | `holder_client_id` |
| `phase_locked` | 403 | the capability is not unlocked on this robot | `capability`, `passed`, `needs_passed` |
| `state_refused` | 409 | the state machine does not allow this command in this state | `state`, `command` |
| `busy` | 409 | an operation is pending, a job queue is full, or (phase 4) a gripper home or a Connect gripper is in progress. While a Connect gripper is in progress `enable` and `power_on` answer it too, with `operation` `gripper_connect` and the message "The gripper is connecting. Try again when it has finished." (BOARD.md rulings 130(b) and 134(f)) | `operation` |
| `dashboard_down`, `feedback_not_fresh`, `not_at_rest`, `not_ready`, `not_latched`, `stop_in_progress`, `not_external`, `limits_not_configured`, `calibration_inconsistent`, `at_limit`, `no_end_effector`, `end_effector_down`, `not_homed` | 409 | a guard of `core.md` 7.3; `at_limit` (a jog outward from a soft limit; from phase 4 also a `drag_start` with a joint outside its soft range; `details` then holds `joint`) and `calibration_inconsistent` (the applied motion calibration does not fit the configured speed cap) were added with Phase 3 (BOARD.md rulings 61 and 69) | `state`, `command` |
| `confirmation_void`, `plan_void` | 409 | `session.md` 7; for a go-to plan `reason` may be `point_changed` or `frames_changed`; a go-to token is never issued for a plan whose point binding is no longer held (`plan_void`, `unknown`; BOARD.md ruling 129(f)). On `/ws/control` a `motion_start` refused `plan_void` carries the reason as data: `MotionState.details` is `{"reason": ...}` for that refusal and null otherwise (rulings 120(c) and 124(d)) | `reason` |
| `late`, `not_synced`, `motion_active`, `bad_message` | 409 | `session.md` 4 and 6; `bad_message` is also the answer of a WebSocket message that fails strict parsing (section 1) | |
| `already_recording`, `not_recording`, `disk_low`, `selftest_running` | 409 | | |
| `storage_error` | 500 | a file could not be read or written. With a points file that cannot be used (`points_file_unavailable`, section 5.1) every changing route of the points answers it, and so does the list of points: an empty list would be a false statement (BOARD.md rulings 129(e) and 133(b)) | `path` |
| `internal` | 500 | an unexpected error; the traceback is in the log, never in the response | |

## 3. Not available yet

A route whose phase is later than the build implements is still registered, still appears in the
schema, and still passes the checks 1 to 4 of `session.md` 1. It then answers:

```
HTTP 501
{"error": {"code": "not_implemented", "message": "This function arrives with Phase 2.",
           "robot_id": "cr3", "details": {"phase": 2}}}
```

A WebSocket message of a later phase is answered with an `error` message of the same code and
`details`. The request has no other effect. The UI does not probe for this: it decides what to
show from the capability descriptors (section 8), where the same fact is `implemented: false`.

## 4. Routes

"Lock" means the caller must hold the robot's control lock. "Ph" is the phase that implements the
route. Paths are relative to `/api/v1`; `{id}` is a robot id. `202` means the command was admitted
and its outcome follows as events and state; it does not mean the robot has done it.

| Ph | Method and path | Lock | Request body | Success |
|---:|---|---|---|---|
| 1 | `GET /health` | | | `200 Health` (no token needed) |
| 1 | `GET /bootstrap` | | | `200 Bootstrap` |
| 1 | `GET /robots` | | | `200 list[RobotDescriptor]` |
| 1 | `GET /robots/{id}` | | | `200 RobotDescriptor` |
| 1 | `GET /robots/{id}/state` | | | `200 RobotState` |
| 1 | `POST /robots/{id}/alarms/refresh` | | | `202 Accepted` |
| 1 | `GET /robots/{id}/recordings` | | | `200 RecordingList` |
| 1 | `POST /robots/{id}/recordings` | | `StartRecording` | `201 RecordingInfo` |
| 1 | `POST /robots/{id}/recordings/stop` | | | `200 RecordingInfo` |
| 1 | `DELETE /robots/{id}/recordings/{name}` | | | `204` (not the active one: `already_recording`) |
| 1 | `GET /diagnostics` | | | `200 list[StoredFile]` |
| 1 | `POST /diagnostics` | | `DiagnosticsRequest` | `201 StoredFile` |
| 1 | `GET /selftest` | | | `200 SelfTestStatus` |
| 1 | `POST /selftest` | | `SelfTestRequest` | `202 SelfTestStatus` |
| 1 | `GET /config` | | | `200 ConfigView` |
| 2 | `POST /stop` | | | `200 StopResponse` |
| 2 | `POST /robots/{id}/clear-stop` | yes | | `202 Accepted` |
| 2 | `POST /robots/{id}/confirmations` | yes | `ConfirmationRequest` | `201 Confirmation` |
| 2 | `POST /robots/{id}/power-on` | yes | | `202 OperationAccepted` |
| 2 | `POST /robots/{id}/enable` | yes | `Confirmed` | `202 OperationAccepted` |
| 2 | `POST /robots/{id}/disable` | yes | | `202 OperationAccepted` |
| 2 | `POST /robots/{id}/clear-errors` | yes | | `202 OperationAccepted` |
| 2 | `PUT /robots/{id}/speed` | yes | `SpeedRequest` | `200 SpeedSetting` |
| 2 | `POST /robots/{id}/external-control/acknowledge` | yes | | `202 Accepted` |
| 2 | `PUT /robots/{id}/config/payload` | yes | `PayloadInfo` | `200 ConfigChange` |
| 3 | `POST /robots/{id}/plans` | yes | `PlanRequest` | `202 Plan` (`goto_point` requests: phase 4) |
| 3 | `GET /robots/{id}/plans/{plan_id}` | | | `200 Plan` |
| 3 | `DELETE /robots/{id}/plans/{plan_id}` | yes | | `204` |
| 3 | `PUT /robots/{id}/config/joint-limits` | yes | `JointLimitsRequest` | `200 ConfigChange` |
| 4 | `GET /robots/{id}/points` | | | `200 list[Point]` |
| 4 | `POST /robots/{id}/points` | yes | `PointCreate` | `201 Point` |
| 4 | `PATCH /robots/{id}/points/{point_id}` | yes | `PointUpdate` | `200 Point` |
| 4 | `DELETE /robots/{id}/points/{point_id}` | yes | | `204` |
| 4 | `POST /robots/{id}/drag/start` | yes | `Confirmed` | `202 OperationAccepted` |
| 4 | `POST /robots/{id}/drag/stop` | yes | | `202 OperationAccepted` |
| 4 | `POST /robots/{id}/end-effector/connect` | yes | | `202 Accepted` (added by M6, BOARD.md ruling 117(a)) |
| 4 | `POST /robots/{id}/end-effector/home` | yes | `Confirmed` | `202 Accepted` |
| 4 | `POST /robots/{id}/end-effector/move` | yes | `GripperMove` | `202 Accepted` |
| 4 | `PUT /robots/{id}/end-effector/force` | yes | `GripperForce` | `202 Accepted` |

Notes:

- **Motion is never started over REST.** Joint jog and the running of a plan go through
  `/ws/control` (section 6.3), so that losing that connection releases every held control.
- Files are not downloaded through the API (decision). The browser runs on the PC that holds
  them; recordings, diagnostics and self-test results are reported by absolute `path`, which the UI
  shows for the operator to upload by hand.
- **Connect gripper (phase 4).** The server sends no Modbus command to a robot until
  `end-effector/connect` has been accepted in this server run; the route starts the open
  procedure of `gripper.md` 3 (`ModbusCreate` and the first reads) and is accepted only with the
  arm `disabled` or `enabled_unclaimed`. After a lost dashboard link, a power-off or a gripper
  failure it must be called again; nothing is retried by the server. The route takes no body or
  `{}`, and nothing in the API layer calls Connect by itself (BOARD.md ruling 126(a)).
- **Order of checks on the gripper and drag routes** (BOARD.md rulings 126(a) and 129(h)): the
  robot, the control lock, the capability's phase lock (before the body is read), the body, and
  then the confirmation (`gripper_home`, `drag_start`). `drag/stop` takes no body or `{}`.
- **The control lock is checked again after the body** (BOARD.md ruling 129(c); `session.md` 1):
  every changing route checks the lock once more after the body has been read and immediately
  before it submits, with no await in between, and `motion_start` after its last await.
- Open and Close of the gripper are `end-effector/move` with `opening_permille` 1000 and 0. The
  four end-effector routes answer `202` when the request was handed to the gripper's manager;
  what the gripper did follows as `end_effector` events and in `RobotState.end_effector`
  (`gripper.md` 7 and 8).
- **Points (phase 4).** `POST .../points` stores the arm's present position under the name:
  the server asks the core for the position (`save_point`: fresh feedback, at rest) and writes the
  points file. `PATCH` renames, and with `reteach` replaces the position; a body that changes
  nothing is `invalid_request`. A point's `revision` rises at every change. Name problems are
  `422 invalid_request` with `fields` `[{path: "name", problem}]`, `problem` one of `empty`,
  `too_long`, `control_character`, `taken`; the 501st point of a robot is `invalid_request` with
  path `points` and problem `too_many`. A name is judged by the store after the blanks around it
  are removed and it is normalised to NFC: 40 characters at most after trimming (the request
  model bounds the raw name at 200 characters), a format character (Unicode category Cf) is a
  `control_character`, and `taken` compares the normalised, case-folded names (BOARD.md rulings
  124(d), 128(b) and 129(g); `core.md` 9). The list of points is readable without the lock and
  while phase-locked; every change is not (ruling 120(c)). Points of a simulated robot and of a real robot are kept
  apart and never mixed.
- **Go-to (phase 4).** A `goto_point` plan request names a stored point and a path; an unknown
  point is `404 not_found`. The plan is run like a step's, by `motion_start` on `/ws/control`, but
  its `run_mode` is `hold`: it moves only while heartbeats arrive.
- **Drag mode (phase 4).** `drag/start` needs a `drag_start` confirmation; both drag routes start
  an operation and answer `202 OperationAccepted`. Both check the phase lock before the body
  (above).
- `PUT .../config/*` stores the value in `config.yaml` (`core.md` 2.4); it takes effect at the
  next server start, and the response says so. It needs the control lock (so `power`) and no
  further capability: the joint limits and the payload are set before the phases that use them,
  and nothing is sent to the robot (BOARD.md ruling 187(i)).
- Recording, diagnostics, self-test and alarm refresh change nothing on the robot and need no lock.
- `POST /stop` is accepted in every state, from any client, with or without a lock, and is
  **never refused** for a robot's capability, phase lock, state or lock: only checks 1 to 3 of
  `session.md` 1 (host and origin, token, build id) can refuse it, as they refuse every request.
  **While the server shuts down** a Stop that reaches the server while it still listens is
  carried out and answered: one in flight when the shutdown began, and one that arrives in the
  at most 1.0 s the web server goes on listening while the goodbyes are sent (`session.md` 10.1
  step 1). After that the server no longer listens, so a new request cannot be made at all (the
  connection is refused), and the shutdown itself halts and disables every robot
  (`session.md` 10.1). The page then says that the server cannot be reached and names the physical
  E-stop (`ui.md`; BOARD.md ruling 187(a)). It is answered
  after the latch is set on every robot whose `power` is available, not after the arms have
  stopped; a robot without `power` is listed in the answer, not latched and sent nothing
  (section 5.4; BOARD.md ruling 167, which amends ruling 20 so far: ruling 20's "the latch is set
  before the body is read" holds for every robot that has a latch).

## 5. Models

Pydantic models in `backend/api/models.py`. Request models forbid extra fields. Comments give
units and meaning; `JsonValue` is any JSON value.

### 5.1 Server and descriptors (phase 1)

```python
RobotStateName = Literal[
    "disconnected", "not_in_tcp_mode", "wrong_robot", "error", "external_control", "powered_off",
    "powering_on", "disabled", "enabled_unclaimed", "enabled_idle", "streaming", "queue_move",
    "drag", "paused", "stop_latched"]
CapabilityName = Literal["monitor", "record", "power", "jog", "step", "points", "goto", "drag", "gripper"]

class Health(BaseModel):
    status: Literal["ok", "stopping"]
    name: Literal["cr3-dashboard"]
    server_version: str
    instance_id: str                  # random per server start; not secret
    sim: bool

class TelemetrySettings(BaseModel):
    state_hz: int
    plot_batch_ms: int
    stale_after_ms: int               # 300: no `state` for this long means stale (M3)

class ControlSettings(BaseModel):
    ping_interval_ms: int             # 1000
    selftest_ping_interval_ms: int    # 100
    heartbeat_interval_ms: int        # 100
    heartbeat_timeout_ms: int         # this robot's, 200 to 300 (300 until a calibration is applied)
    lock_grace_s: float               # 5.0

class Bootstrap(BaseModel):
    server_version: str
    instance_id: str
    started_utc: str
    ui_build_id: str
    api_schema_sha256: str
    sim: bool
    telemetry: TelemetrySettings
    control: ControlSettings
    speed_fraction_min: float         # 0.05
    speed_fraction_at_start: float    # 0.25
    robots: list[RobotDescriptor]

class CapabilityStatus(BaseModel):
    name: CapabilityName
    phase: int                        # the phase that introduces it
    implemented: bool
    unlocked: bool
    available: bool
    reason: Literal["not_implemented", "phase_locked", "no_end_effector", "limits_not_configured", "calibration_inconsistent", "points_file_unavailable"] | None
    # points_file_unavailable: the points file cannot be used (written by a newer version, or unreadable): `points` and `goto` only; BOARD.md ruling 129(e)
    message: str                      # "" when available

class JointDescriptor(BaseModel):
    index: int                        # 1-based
    name: str                         # "J1"
    limit_lower_deg: float            # the configured limit, or the ceiling if not configured (a display value for travel only)
    limit_upper_deg: float
    limits_configured: bool           # false: the two numbers above are the ceilings and nothing is pre-filled from them
    margin_deg: float                 # the dashboard stops this far inside the limit
    ceiling_lower_deg: float
    ceiling_upper_deg: float

class PayloadInfo(BaseModel):
    mass_kg: float
    center_mm: list[float]            # [x, y, z]

class EndEffectorDescriptor(BaseModel):
    driver: str
    kind: Literal["gripper"]
    name: str
    features: list[Literal["home", "position", "force", "grasp_status"]]
    opening_min_permille: int         # 0 = fully closed
    opening_max_permille: int         # 1000 = fully open
    force_min_percent: int            # 20
    force_max_percent: int            # 100

class PhaseInfo(BaseModel):
    passed: int | None                # null: none, or a simulated robot
    simulated: bool

class RobotDescriptor(BaseModel):
    id: str
    name: str
    driver: str
    model: str                        # "CR3"
    ui_model: str | None              # which 3D model the UI loads: "cr3"; null: no 3D view
    simulated: bool
    host: str
    joint_count: int
    joints: list[JointDescriptor]
    payload: PayloadInfo              # configured
    joint_speed_cap_deg_s: float
    tool_speed_cap_mm_s: float
    digital_input_count: int          # 64
    digital_output_count: int         # 64
    end_effector: EndEffectorDescriptor | None
    phase: PhaseInfo
    capabilities: list[CapabilityStatus]   # all nine, in the order of core.md 3.1
```

### 5.2 Robot state (phase 1; parts marked by phase)

```python
class LinkInfo(BaseModel):
    state: Literal["off", "connecting", "up", "down"]
    reason: str | None                # core.md 4.2
    message: str
    since_ms: float                   # server time of the last change
    attempts: int

class FeedbackFlags(BaseModel):
    enabled: bool
    error: bool
    drag: bool
    running: bool
    jog: bool
    queue_running: bool
    queue_paused: bool

class FeedbackInfo(BaseModel):
    packet_seq: int
    age_ms: float                     # at the moment this message was built
    fresh: bool                       # core.md 4.3, evaluated at that moment
    lag_ms: float
    rate_hz: float
    controller_time_ms: int
    robot_mode: int
    robot_mode_name: str              # protocol.md 7 short name
    robot_type: int
    joints_deg: list[float]
    joints_target_deg: list[float]
    joint_speeds_deg_s: list[float]
    joint_currents: list[float]       # unit not stated by the vendor
    joint_torques: list[float]        # unit not stated by the vendor
    joint_temperatures_c: list[float]
    tcp_pose: list[float]             # pose of the active tool frame in the active user frame
    tcp_speed: list[float]            # [mm/s x3, deg/s x3]
    quaternion_wxyz: list[float] | None    # null when the controller reports all zeros
    speed_ratio_percent: float
    flags: FeedbackFlags
    brake_status: int                 # protocol.md 6.4; display only
    digital_inputs_hex: str
    digital_outputs_hex: str
    user_index: int
    tool_index: int
    user_frame: list[float]
    tool_frame: list[float]
    payload: PayloadInfo              # as the controller reports it

class Alarm(BaseModel):
    source: Literal["controller", "servo"]
    joint: int | None                 # 1..6 for a servo alarm
    id: int
    known: bool
    level: int | None
    description: str
    cause: str
    solution: str
    limit_joint: int | None           # for controller ids 64..75: the joint at its limit
    limit_side: Literal["positive", "negative"] | None

class AlarmsInfo(BaseModel):
    items: list[Alarm]
    age_ms: float | None              # since the list was fetched; null: not fetched yet
    flag_mismatch: bool

class LockInfo(BaseModel):            # phase 2; before it: available false, holder null
    available: bool
    holder_client_id: str | None
    holder_label: str | None
    since_ms: float | None

class StopInfo(BaseModel):            # phase 2
    latched: bool                     # always false, and phase null, on a robot whose `power` is not available (ruling 167)
    phase: Literal["planned_stop", "reset_robot", "disable_robot", "estop_required", "at_rest"] | None
    cause: str | None

class OperationInfo(BaseModel):       # phase 2
    operation_id: str
    kind: Literal["power_on", "enable", "disable", "clear_error", "clear_stop", "drag_start", "drag_stop"]
    started_ms: float
    timeout_s: float

class MotionInfo(BaseModel):          # phase 3
    motion_id: str
    kind: Literal["joint_jog", "cartesian_step", "goto_joint", "goto_linear"]
    status: Literal["running", "stopping"]
    owner_client_id: str | None       # always null: a client id is never sent to another client (ruling 5)

class ControlInfo(BaseModel):
    lock: LockInfo
    session_enabled: bool
    stop: StopInfo
    external_latched: bool
    external_reason: str | None
    speed_fraction: float             # 0.05..1.0
    operation: OperationInfo | None
    motion: MotionInfo | None
    at_rest: bool
    jog_caps_deg_s: list[float] | None    # each joint's jog cap at the present tool frame; null before the first packet (ruling 71)
    tool_reach_mm: float              # the end effector's reach in force (ruling 71)
    calibration_applied: bool         # false: the provisional motion calibration is in use (ruling 71)

class EndEffectorState(BaseModel):    # phase 4; before it every value is null and comms "not_connected"
    comms: Literal["ok", "failed", "not_connected"]
    homed: bool | None                # initialised, and the direction confirmed (gripper.md 5)
    grasp: Literal["moving", "at_target", "holding", "dropped"] | None
    opening_permille: int | None      # 0 closed .. 1000 open
    target_permille: int | None
    force_percent: int | None
    age_ms: float | None              # since the last successful poll; it rises while the arm moves (no poll during a stream)
    reason: Literal["no_master", "no_answer", "rejected", "timeout", "write_not_verified",
                    "connect_timeout", "link_lost", "powered_off"] | None = None
                                      # why comms is failed, or (the last two) why it is not_connected again;
                                      # null before the first Connect of a server run and while ok (M6)
    homing: bool = False              # a Home is in progress (M6): true from the moment a Home is accepted (BOARD.md ruling 126(a))
    connecting: bool = False          # a Connect gripper is in progress (M6)

class RecordingInfo(BaseModel):
    name: str                         # file name of the CSV
    path: str                         # absolute
    robot_id: str
    label: str | None
    status: Literal["recording", "complete", "interrupted"]
    stop_reason: Literal["operator", "max_duration", "disk_low", "shutdown", "error"] | None
    started_utc: str
    stopped_utc: str | None
    duration_s: float | None
    rows: int | None
    dropped_rows: int
    size_bytes: int

class HealthInfo(BaseModel):          # the fields of core.md 5 HealthCounters, same names
    packets_total: int
    packet_rate_hz: float
    resync_events: int
    bytes_discarded: int
    backlog_events: int
    packets_superseded: int
    timestamp_regressions: int
    clock_steps: int
    lag_ms_max_10s: float
    feedback_connections: int
    dashboard_connections: int
    exchanges_total: int
    exchange_failures: int
    recorder_dropped_rows: int
    plot_samples_dropped: int

class RobotState(BaseModel):
    robot_id: str
    seq: int                          # snapshot number; increases
    t_ms: float
    state: RobotStateName
    reason: str | None
    message: str
    dashboard: LinkInfo
    feedback_link: LinkInfo
    motion_link: LinkInfo
    feedback: FeedbackInfo | None     # last known values; null before the first packet
    alarms: AlarmsInfo
    control: ControlInfo
    end_effector: EndEffectorState | None   # null when none is configured
    recording: RecordingInfo | None   # the active recording
    health: HealthInfo
```

### 5.3 Phase 1 requests and results

```python
class Accepted(BaseModel):
    accepted: Literal[True]

class StartRecording(BaseModel):
    label: str | None = None          # [A-Za-z0-9_-]{1,32}

class RecordingList(BaseModel):
    active: RecordingInfo | None
    items: list[RecordingInfo]        # newest first, including the active one

class DiagnosticsRequest(BaseModel):
    note: str | None = None           # at most 500 characters; stored in manifest.json

class StoredFile(BaseModel):
    name: str
    path: str                         # absolute
    size_bytes: int
    created_utc: str

class SelfTestRequest(BaseModel):
    duration_s: float = 60.0          # 10..600

class SelfTestCheck(BaseModel):
    name: str                         # core.md 13.3
    value: float | None               # null: not measured
    limit: float
    unit: str                         # "ms", "fraction", "count"
    passed: bool | None
    robot_id: str | None              # the robot that gave the worst value, for per-robot checks

class SelfTestCondition(BaseModel):
    name: str
    met: bool
    detail: str

class SelfTestResult(BaseModel):
    test_id: str
    started_utc: str
    duration_s: float
    verdict: Literal["pass", "fail", "incomplete"]
    checks: list[SelfTestCheck]
    conditions: list[SelfTestCondition]
    path: str                         # the stored result file

class SelfTestStatus(BaseModel):
    running: bool
    test_id: str | None
    elapsed_s: float | None
    duration_s: float | None
    latest: SelfTestResult | None

class ConfigView(BaseModel):
    path: str                         # absolute path of the file in use
    config: dict[str, JsonValue]      # the validated configuration, core.md 2.1
    restart_pending: bool             # a saved change is waiting for a restart
```

### 5.4 Phase 2 requests and results

```python
class StopRobotResult(BaseModel):
    robot_id: str
    latched: bool                     # true exactly when the robot's `power` is available (table below)
    state: RobotStateName             # the state after the stop was submitted
    sent_to_robot: bool               # false when the robot has no `power` capability or is not connected

class StopResponse(BaseModel):
    robots: list[StopRobotResult]     # every configured robot, in configuration order

class ConfirmationRequest(BaseModel):
    action: Literal["enable", "drag_start", "gripper_home"]

class Confirmation(BaseModel):
    token: str
    action: Literal["enable", "drag_start", "gripper_home"]
    message: str                      # the dialog text, session.md 7
    expires_in_s: float

class Confirmed(BaseModel):
    confirm_token: str

class OperationAccepted(BaseModel):
    operation_id: str
    kind: str                         # OperationInfo.kind

class SpeedRequest(BaseModel):
    fraction: float                   # 0.05..1.0

class SpeedSetting(BaseModel):
    fraction: float
    joint_speed_deg_s: float          # fraction x joint cap
    tool_speed_mm_s: float            # fraction x tool cap

class ConfigChange(BaseModel):
    saved: Literal[True]
    restart_required: Literal[True]
    backup_path: str | None
```

**`POST /stop`, per robot** (BOARD.md ruling 167(a); `core.md` 3.1 and 7.3). The answer is always
`200 StopResponse`; Stop is never refused (section 4, notes). Each configured robot has one entry:

| The robot | `latched` | `sent_to_robot` | What happened |
|---|---|---|---|
| `power` not available (not implemented, or not unlocked: no phase passed, or only Phase 0) | `false` | `false` | nothing: no latch, no Stop sequence, no `stop` event, nothing sent to the robot; `state` is the state it had, and its message is unchanged |
| `power` available, the dashboard link and the feedback link both up | `true` | `true` | the latch is set and the Stop sequence runs as `core.md` 7.4 and `motion.md` 12 say (a latch already set keeps its first cause); its commands can reach the robot. `true` does not say that a command was written: an unarmed Stop of an arm at rest writes none (`motion.md` 12) |
| `power` available, the dashboard link or the feedback link not up | `true` | `false` | the latch is set and the sequence runs; nothing can reach the robot until the links return (`motion.md` 12: a `STOP` job is still queued) |

A simulated robot always has `power` available. No `stop` event of any kind is ever published for
a robot of the first row; for the others the events are those of section 7.

### 5.5 Phase 3 and 4 requests and results

```python
class CartesianStepRequest(BaseModel):
    kind: Literal["cartesian_step"]
    frame: Literal["base", "tool"]
    axis: Literal["x", "y", "z", "rx", "ry", "rz"]
    direction: Literal[-1, 1]
    step: float                       # x, y, z: 1, 5 or 10 (mm); rx, ry, rz: 1 or 5 (deg)

class GotoPointRequest(BaseModel):    # phase 4
    kind: Literal["goto_point"]
    point_id: str
    path: Literal["joint", "linear"]

PlanRequest = Annotated[CartesianStepRequest | GotoPointRequest, Field(discriminator="kind")]

class PlanRefusal(BaseModel):
    code: Literal["no_solution", "joint_limit", "singularity", "kinematics_mismatch",
                  "orientation_unverified", "frames_changed", "controller_error", "cancelled"]
    message: str                      # says why and where
    sample_index: int | None
    joint: int | None
    pose: list[float] | None          # the sample that failed

class PlanSummary(BaseModel):
    samples: int
    duration_s: float                 # at the present speed fraction
    tool_travel_mm: float
    tool_speed_mm_s: float            # the one speed used for the whole path
    joint_travel_deg: list[float]     # per joint, absolute
    start_joints_deg: list[float]
    end_joints_deg: list[float]
    end_pose: list[float]

class Plan(BaseModel):
    plan_id: str                      # also the plan token
    robot_id: str
    kind: Literal["cartesian_step", "goto_joint", "goto_linear"]
    request: PlanRequest
    status: Literal["planning", "ready", "refused", "void", "running", "done"]
    run_mode: Literal["click", "hold"]    # click: a step completes by itself; hold: runs only while held
    progress: float                   # 0..1 of planning
    expires_in_s: float | None        # while ready
    summary: PlanSummary | None       # when ready
    refusal: PlanRefusal | None       # when refused
    void_reason: str | None           # session.md 7 reason, when void; `tool_changed`: the active tool is no longer the one the plan was made with

class JointLimitsRequest(BaseModel):
    joint_limits_deg: list[list[float]]   # joint_count pairs [lower, upper]; each must leave room inside the margin

class Point(BaseModel):               # phase 4
    point_id: str
    robot_id: str
    name: str                         # 1..40 characters after trimming, NFC; unique per robot without regard to case (BOARD.md ruling 129(g))
    revision: int                     # +1 at every change
    joints_deg: list[float]
    pose: list[float]                 # as the controller reported it
    user_index: int
    tool_index: int
    user_frame: list[float]
    tool_frame: list[float]
    created_utc: str
    updated_utc: str
    frames_match: bool | None         # do the active frames equal the point's now; null: not known
    inside_limits: bool | None = None # every joint inside the soft range now configured; null: limits not configured (M6)

class PointCreate(BaseModel):
    name: str                         # the arm's present position is stored

class PointUpdate(BaseModel):
    name: str | None = None
    reteach: bool = False             # true: replace the position with the arm's present one

class GripperMove(BaseModel):
    opening_permille: int             # 0 closed .. 1000 open
    force_percent: int | None = None  # 20..100; null: keep the present setting

class GripperForce(BaseModel):
    force_percent: int                # 20..100
```

## 6. WebSockets

### 6.1 Common rules

- The handshake passes the Host and Origin barriers before the connection is accepted
  (`session.md` 2); a refused handshake is an HTTP 403.
- The client's first message must be `hello`, within 2.0 s. The server answers `welcome`.
- Messages are discriminated unions on `type`. A frame that is not a JSON object closes the
  connection with 4400 (also a frame that holds `NaN` or `Infinity`, section 1). A well-formed
  message of unknown `type` or with invalid fields is answered with `error` (`bad_message`) and
  otherwise ignored; a `motion_start` that names a robot and a motion is answered with `motion_state`
  `refused` instead (section 6.3).
- Before closing deliberately the server sends `bye` with the reason.

| Close code | Meaning | What the client does |
|---:|---|---|
| 1001 | the server is shutting down (the server closes every socket with `bye` and 1001 before it asks the web server to stop, `session.md` 10.1 step 1) | show "server stopped"; retry with back-off |
| 1012 | the web server closed the socket itself while stopping (a close the server's own 1001 did not reach first) | as 1001 |
| 1009 | the web server refused a frame longer than 128 KiB before the application saw it (a frame between 64 KiB and that closes 4400); a client still sending a much longer frame may see the connection reset before it reads the close | a defect; reconnect |
| 4400 | malformed frame | a defect; reconnect |
| 4401 | no `hello` in time, or a `hello` whose token is missing, not a string or wrong (the token is judged before the rest of the message) | reload the page (the server was restarted) |
| 4408 | the client was too slow to take its messages | reconnect and resume |
| 4409 | build mismatch (section 9) | show the reload message; do not reconnect |
| 4410 | replaced by a newer connection with the same `client_id` | draw a new `client_id`, reconnect |

Clients reconnect after 0.5, 1, 2, 2, ... seconds. A reconnect never re-sends a command.

### 6.2 `/ws/telemetry` (phase 1)

Server to client only, apart from the handshake and subscriptions.

```python
# client to server
class TelemetryHello(BaseModel):
    type: Literal["hello"]
    token: str
    build_id: str | None
    client_id: str
    robots: list[str] | None = None       # null: every robot
    plots: bool = False                   # send `plot` messages
    instance_id: str | None = None        # the server instance the client last saw
    last_event_seq: int | None = None     # the last event it has

class TelemetrySubscribe(BaseModel):      # may be sent again at any time
    type: Literal["subscribe"]
    robots: list[str] | None = None
    plots: bool = False

TelemetryClientMessage = Annotated[TelemetryHello | TelemetrySubscribe, Field(discriminator="type")]

# server to client
class TelemetryWelcome(BaseModel):
    type: Literal["welcome"]
    instance_id: str
    server_version: str
    ui_build_id: str
    started_utc: str
    t_ms: float
    events_reset: bool                    # true: the client's event history cannot be continued; discard it
    next_event_seq: int                   # the seq of the first event that will follow
    selftest_running: bool

class StateMessage(RobotState):
    type: Literal["state"]

class PlotMessage(BaseModel):
    type: Literal["plot"]
    robot_id: str
    first_packet_seq: int
    gap_before: bool                      # samples were lost between the previous batch and this one
    t_ms: list[float]                     # one per sample: server time the packet was received
    joints_deg: list[list[float]]         # one row per sample
    joint_speeds_deg_s: list[list[float]]
    joint_currents: list[list[float]]
    joint_temperatures_c: list[list[float]]

class EventsMessage(BaseModel):
    type: Literal["events"]
    events: list[Event]                   # in seq order, no gaps within a connection

class Bye(BaseModel):
    type: Literal["bye"]
    code: ErrorCode | Literal["slow_client", "replaced", "shutdown"]
    message: str

class ErrorMessage(BaseModel):
    type: Literal["error"]
    code: ErrorCode
    message: str
    robot_id: str | None
    details: dict[str, JsonValue]

TelemetryServerMessage = Annotated[
    TelemetryWelcome | StateMessage | PlotMessage | EventsMessage | Bye | ErrorMessage,
    Field(discriminator="type")]
```

**State: latest wins.** Every `1 / state_hz` seconds the server builds one `state` message per
robot from the newest snapshot, serialises it once, and offers it to every subscribed client. Each
client has one slot per robot; a message not yet sent when the next arrives is replaced. A `state`
is sent every period whether or not anything changed, also while the robot is disconnected, so the
client can tell "the robot's data is stale" (`fresh` false) from "the server is gone" (no `state`).

**Plots: full rate, in batches.** Every `plot_batch_ms` the server sends each plot subscriber all
samples since its previous batch (about 12 at 125 packets per second). Each client may have at most
250 samples (2 s) waiting per robot; beyond that the oldest are dropped, `plot_samples_dropped` is
counted, and the next batch has `gap_before` true. A client also detects a gap itself when
`first_packet_seq` is not the previous batch's last plus one. A gap is drawn as a gap.

**Events: sequenced, replayed.** Events are sent in `events` messages, at most one message per
state period, in `seq` order without gaps. On `hello`:

| `instance_id` and `last_event_seq` | Server sends |
|---|---|
| same instance, and event `last_event_seq + 1` is still in the ring (or is the next to come) | `events_reset` false, then every event after `last_event_seq` |
| anything else, including nulls | `events_reset` true, then the newest 500 events |

A client may have at most 2000 events waiting. Beyond that the server sends `bye slow_client` and
closes with 4408; the client reconnects and resumes from its `last_event_seq`. Events are never
dropped silently. A send that has not completed in 5 s also closes the connection.

### 6.3 `/ws/control`

Phase 1 implements the handshake, `ping`, `selftest_report` and `control_state` (with
`available` false). The lock messages arrive with phase 2, the motion messages with phase 3.
Every client message carries `t_ms`, the tab's `performance.now()` (`session.md` 4).

```python
# client to server
class ControlHello(BaseModel):
    type: Literal["hello"]
    token: str
    build_id: str | None
    client_id: str
    t_ms: float

class Ping(BaseModel):                    # phase 1
    type: Literal["ping"]
    n: int
    t_ms: float

class SelfTestReport(BaseModel):          # phase 1; sent once a second while a self-test runs
    type: Literal["selftest_report"]
    t_ms: float
    document_visible: bool
    plots_visible: bool
    viewer_visible: bool

class LockRequest(BaseModel):             # phase 2
    type: Literal["lock_request"]
    robot_id: str
    t_ms: float

class TakeOver(BaseModel):                # phase 2
    type: Literal["take_over"]
    robot_id: str
    t_ms: float

class LockRelease(BaseModel):             # phase 2
    type: Literal["lock_release"]
    robot_id: str
    t_ms: float

class JointJog(BaseModel):
    kind: Literal["joint_jog"]
    joint: int                            # 1-based
    direction: Literal[-1, 1]

class RunPlan(BaseModel):
    kind: Literal["plan"]
    plan_id: str

class MotionStart(BaseModel):             # phase 3 (RunPlan of a go-to: phase 4)
    type: Literal["motion_start"]
    robot_id: str
    motion_id: str                        # a UUID chosen by the client, never reused
    t_ms: float
    motion: Annotated[JointJog | RunPlan, Field(discriminator="kind")]

class MotionHeartbeat(BaseModel):         # phase 3
    type: Literal["motion_heartbeat"]
    robot_id: str
    motion_id: str
    n: int
    t_ms: float

ReleaseReason = Literal["pointerup", "pointercancel", "lostpointercapture", "left-window", "blur",
                        "hidden", "contextmenu", "pagehide", "disabled", "unmount", "aborted",
                        "stalled", "callback-error"]   # the names the page gives its releases

class MotionStop(BaseModel):              # phase 3
    type: Literal["motion_stop"]
    robot_id: str
    motion_id: str
    t_ms: float
    reason: ReleaseReason                 # why the page let go

ControlClientMessage = Annotated[
    ControlHello | Ping | SelfTestReport | LockRequest | TakeOver | LockRelease
    | MotionStart | MotionHeartbeat | MotionStop, Field(discriminator="type")]

# server to client
class ControlWelcome(BaseModel):
    type: Literal["welcome"]
    instance_id: str
    client_id: str
    client_label: str
    settings: ControlSettings
    selftest_running: bool

class Pong(BaseModel):
    type: Literal["pong"]
    n: int
    t_ms: float                           # the ping's t_ms, echoed
    server_t_ms: float
    age_ms: float                         # the age the server computed for that ping
    time_synced: bool

class ControlState(BaseModel):            # sent after welcome and at every change, to every control client
    type: Literal["control_state"]
    robot_id: str
    lock: LockInfo
    you_hold: bool
    code: ErrorCode | None                # set when this answers a refused request of yours
    message: str

class MotionState(BaseModel):             # phase 3; sent to the motion's owner
    type: Literal["motion_state"]
    robot_id: str
    motion_id: str
    status: Literal["started", "refused", "stopping", "ended"]
    code: ErrorCode | None                # when refused
    end_reason: Literal["released", "arrived", "heartbeat_lost", "connection_closed", "lock_lost",
                        "stop", "fault", "halted"] | None
    message: str
    details: dict[str, JsonValue] | None = None   # {"reason": ...} when refused `plan_void`; null otherwise (BOARD.md rulings 120(c), 124(d))

ControlServerMessage = Annotated[
    ControlWelcome | Pong | ControlState | MotionState | Bye | ErrorMessage, Field(discriminator="type")]
```

- **Pings.** After `welcome` the client sends five pings 50 ms apart (time sync), then one every
  `ping_interval_ms`, and one every `selftest_ping_interval_ms` while a self-test runs (it learns
  this from `selftest_running` and the `selftest` events). Each is answered by `pong`.
- **Losing this connection** ends every motion the client owns and starts the lock's grace period
  (`session.md` 5, 6).
- **The UI never queues or retries a motion message** (`PLAN.md` item 22). A `motion_start` is
  answered by exactly one `motion_state` (`started` or `refused`), and a started motion by exactly
  one `ended`.
- At most one motion exists per robot; a `motion_start` while one exists is refused with
  `motion_active`.
- **The release reason** (BOARD.md rulings 99 and 103). The server validates `reason` (one of the names above, at most 32 ASCII
  characters; any other value makes the message malformed, section 1), passes it to the core with
  the release, and the core records the first one given for a motion as `release_reason` in the
  `motion` event and in the motion record (`motion.md` 18). It is recorded only when the motion
  ends with `end_reason` `released`; `end_reason` stays `released`. The reason is a note for the
  operator and the diagnostics; nothing the server decides depends on it.
- **A `motion_stop` is never discarded for its form** (BOARD.md rulings 115(f) and 116(e); this
  amends ruling 99). A stop from the owner of the motion is honoured first: any `motion_stop`,
  well-formed or not, whose `robot_id` and `motion_id` can be read and whose sender owns that
  motion ends it. A reason that is not in the list is recorded as null, and the message is then
  answered with `error` (`bad_message`).
- **Go-to (phase 4)** uses these messages unchanged: `motion_start` with `RunPlan` for a plan
  whose `run_mode` is `hold`, `motion_heartbeat` while the button is held, one `motion_stop` on
  release. A `motion_start` for a go-to plan is refused `plan_void` with the reasons of
  `session.md` 7, among them `point_changed` and `frames_changed`.

## 7. Events

One model, discriminated on `kind`. Every event has the common fields; the table gives each
kind's `data` object. In the schema each kind is its own model (`LinkEvent`, `StateEvent`, ...)
whose `data` is a model with exactly the listed fields.

```python
class EventBase(BaseModel):
    seq: int                              # 1, 2, 3 ... per server instance
    t_ms: float
    utc: str
    robot_id: str | None
    level: Literal["info", "warning", "error"]
    kind: str                             # the discriminator
    message: str                          # plain words for the log panel
```

| `kind` | Ph | `data` fields |
|---|---:|---|
| `server` | 1 | `what`: `started`, `stopping` |
| `notice` | 1 | `code`: str; free-standing messages (config problems, storage fallbacks, idle disable; `calibration_unusable` and `calibration_inconsistent`, `motion.md` 16; `motion_state_mismatch`, `motion.md` 12; `motion_late_reply`, `motion.md` 3; from phase 4 `drag_ended_limit`, `drag_ended_unattended`, `drag_ended_session`, `gripper.md` 11.3; and by the rulings on M6 as built: `stop_sequence_restarted` and `drag_on_under_stop`, `motion.md` 12 (ruling 134(b)); `end_effector_confirmation_set_aside` and `end_effector_confirmation_not_stored`, `gripper.md` 5 (rulings 120(a), 123(e)); `end_effector_write_rejected`, `gripper.md` 6 (ruling 134(f)); `points_file_unavailable`, `core.md` 9 (ruling 129(e))) |
| `link` | 1 | `port`: `dashboard`, `feedback`, `motion`; `state`; `reason` |
| `state` | 1 | `previous`, `current`: `RobotStateName`; `reason` |
| `alarms` | 1 | `items`: list[`Alarm`] (the full present list); `raised`, `cleared`: lists of `{source, joint, id}` |
| `exchange` | 1 | `port`; `origin`: `operator`, `server`, `poll`; `command`; `outcome`: `reply`, `timeout`, `closed`, `send_failed`; `reply`; `error_id`: int or null; `duration_ms` |
| `recording` | 1 | `what`: `started`, `stopped`, `dropping`, `interrupted`; `recording`: `RecordingInfo` |
| `diagnostics` | 1 | `file`: `StoredFile` |
| `selftest` | 1 | `what`: `started`, `finished`; `test_id`; `verdict` or null |
| `client` | 1 | `what`: `connected`, `disconnected`; `client_id`; `client_label`; `channel`: `telemetry`, `control` |
| `control_lock` | 2 | `holder_client_id`, `holder_label`, `previous_client_id` (each or null); `how`: `automatic`, `requested`, `take_over`, `released`, `expired` |
| `operation` | 2 | `operation_id`; `op` (`OperationInfo.kind`); `what`: `started`, `succeeded`, `failed`; `code`: `ErrorCode` or `timeout`, `rejected`, `link_lost`, `alarm`, or null; `client_id` or null; `origin`: `operator`, `idle_timer`, `shutdown`, and from phase 4 `server` (a `drag_stop` of a drag rule) |
| `stop` | 2 | `what`: `latched`, `escalated`, `at_rest`, `cleared`; `phase` (`StopInfo.phase`) or null; `cause` (`operator`, a fault's name, or from phase 4 `drag_speed`, `drag_stop_failed`); `client_id` or null; `fault`: on `escalated` the fault that took an operator Stop's planned stop to the reset rung at once (`motion.md` 12), else null; a restart of the sequence under the same latch is an `escalated` with phase `planned_stop` (BOARD.md rulings 137(e) and 140); `stale_feedback`: `StaleFeedbackInfo` when the cause (or `fault`) is `stale_feedback`, else null |
| `external` | 2 | `what`: `detected`, `acknowledged`; `reason` |
| `config` | 2 | `what`: `saved`; `section`: `payload`, `joint_limits`; `backup_path` |
| `plan` | 3 | `plan`: `Plan` (sent at every change of its `status`) |
| `motion` | 3 | `motion_id`; `motion_kind` (`MotionInfo.kind`); `what`: `started`, `ended`; `end_reason` or null; `client_id`; `stale_feedback`: on `ended`, `StaleFeedbackInfo` when the motion's fault is `stale_feedback`, else null; `release_reason`: on `ended` with `end_reason` `released` by the page, a `ReleaseReason` (section 6.3), else null; `arrival_error_deg` (phase 4): on `ended` with `end_reason` `arrived` of a planned motion, the largest joint difference between the settled arm and the path's end (`motion.md` 6), else null; `fault`: the motion record's fault when the motion had one, whatever its `end_reason` (BOARD.md ruling 125(e)); null otherwise |
| `point` | 4 | `what`: `saved`, `updated`, `deleted`; `point_id`; `name`; `revision` |
| `end_effector` | 4 | `what`: `homing`, `homed`, `home_failed`, `moved`, `object_caught`, `object_dropped`, `comms_failed`, `comms_restored`, and (M6) `connecting`, `disconnected`; `state`: `EndEffectorState`; `reason`: for `comms_failed` and `disconnected` the reason of `gripper.md` 4, for `home_failed` one of `direction_not_open`, `rejected`, `not_started`, `timeout`, `no_end`, `direction_mismatch`, `comms` (`gripper.md` 7), else null |

```python
class StaleFeedbackInfo(BaseModel):   # why the feedback was not fresh when a `stale_feedback` fault was raised
    rule: Literal["silent", "frozen_clock", "backlog", "no_sample"]
    age_ms: float | None              # since the newest packet was received
    lag_ms: float | None              # of that packet (core.md 4.3)
    controller_dt_ms: float | None    # the controller's time step of that packet
```

`rule`: `silent` (no packet for 100 ms, or the feedback link lost), `frozen_clock` (the
controller's timestamp did not advance), `backlog` (packets delivered late) or `no_sample` (no
feedback at all; the three figures are then null).

`Event` is the union of all nineteen (the table has nineteen rows; BOARD.md, rulings on M2). The log panel shows `utc`, `level` and `message` and may show
`data`; nothing in the UI's logic may depend on the wording of `message`.

## 8. Capability descriptors drive the UI

`Bootstrap.robots` is all the UI needs to lay itself out; no robot fact is compiled into it.

| The UI shows | When |
|---|---|
| the robot selector | more than one robot |
| the Stop button | at least one robot has `power` available; otherwise, in its place, the monitoring text of `ui.md` 6.2 (BOARD.md ruling 167(b)) |
| a robot's Stop status, Clear Stop and E-stop instruction | that robot's `power` is available (`ui.md` 6.2) |
| the 3D view | `ui_model` names a model the build contains |
| joint rows, plot series | `joint_count`, `joints` |
| the Simulator panel | `simulated` |
| the Gripper panel | `end_effector` is not null |
| the Points panel | `points` is implemented; its path and run controls need `goto`, its drag toggle `drag` |
| the joint limits form | always with the jog controls: for a joint whose `limits_configured` is false the boxes start empty and every number must be typed (the ceilings are never pre-filled); for a configured joint they show its limits; saving first shows the numbers back and asks for confirmation (BOARD.md ruling 98) |
| a function's controls | its capability is `implemented` (Stop and Clear Stop excepted: the two rows above) |
| those controls disabled, with `message` | the capability is implemented but not `available` |
| nothing at all for a function | its capability is not `implemented` |

Stop is the exception to "implemented means shown, disabled": a Stop button that did nothing for
a robot would look as if it did (BOARD.md ruling 167(d)), so a robot whose `power` is not
available is offered no Stop at all, and the physical E-stop is named for it.

Descriptors are fixed for the life of a server instance (the phase lock and the configuration are
read at start).

## 9. Version handshake

Two identifiers:

- `ui_build_id`: the `buildId` in `build-info.json` of the UI build the server serves, also
  compiled into that build's JavaScript.
- `api_schema_sha256`: the SHA-256 of the schema document of section 10. The server computes it
  from its own models at start; the UI build carries the hash of the schema its types were
  generated from, in `build-info.json` as `apiSchemaSha256` and compiled in.

| When | Check | On mismatch |
|---|---|---|
| server start | the served build's `apiSchemaSha256` equals the server's | the UI is not served: `GET /` answers 503 with a plain page, "The dashboard's user interface does not match this server. Close this window, run the update script, then start the dashboard again." The API still runs. (`start` refuses earlier, `tools.md` 4.) |
| page load | `GET /bootstrap` with `X-CR3-Build` | `409 build_mismatch`; the UI replaces itself with "This page is from an older version of the dashboard. Reload it." |
| page load | the UI compares `Bootstrap.api_schema_sha256` with its compiled-in hash | the UI shows "The user interface does not match the server. Run the update script." |
| every later request and both `hello`s | `X-CR3-Build` / `build_id`, when sent, equals `ui_build_id` | `409 build_mismatch` / close 4409; the same reload message |
| every request | the token | `401 token_invalid`; the UI shows "The dashboard server was restarted. Reload this page." |

A mismatch page is final for that tab: no retry, no partial operation.

## 10. One definition, generated types

`backend/api/models.py` and the route declarations are the single definition (`PLAN.md` item 29).

1. `python -m backend.api.export_schema` builds the OpenAPI 3.1 document of the application
   without starting a server or touching a robot, adds the WebSocket unions and `Event` to
   `components.schemas` under the names `TelemetryClientMessage`, `TelemetryServerMessage`,
   `ControlClientMessage`, `ControlServerMessage` and `Event`, and writes
   `backend/api/openapi.json` as `json.dumps(document, indent=2, sort_keys=True, ensure_ascii=True)`
   plus a final newline, with `\n` line ends. `api_schema_sha256` is the SHA-256 of exactly those
   bytes. The file is committed.
2. `python -m backend.api.export_schema --check` exits 1 if the committed file differs from a
   fresh export. A test runs it, so a model change without a regenerated schema fails CI.
3. In `frontend/`, `npm run gen:api` runs `openapi-typescript` on `../backend/api/openapi.json`
   and writes `src/api/generated/schema.ts`, and writes `src/api/generated/meta.ts` exporting
   `API_SCHEMA_SHA256`. Both are committed. `npm run gen:api -- --check` exits 1 if either differs
   from a fresh generation.
4. `npm run build` runs the check first, so **the build fails if the types have drifted**, and
   writes `apiSchemaSha256` into `build-info.json`.
5. UI code imports API types only from `src/api/generated/`. No hand-written copy of a model, a
   message or an error code exists in the UI.

## 11. Simulator routes

Registered only when the server runs with `--sim`; otherwise `404 not_found`. They exist for the
browser tests and for walking through a robot checklist against the fake robot. **They need the
token and no control lock:** any tab of a `--sim` server may change the fake robot while another
tab holds control, which is what the Simulator panel and a second person at a rehearsal do
(BOARD.md ruling 187(j)).

| Method and path | Body | Success |
|---|---|---|
| `POST /api/v1/sim/{id}/control` | `SimControl` | `200 SimResult` |

```python
class SimControl(BaseModel):
    op: str                               # an operation of the fake robot's control protocol
    args: dict[str, JsonValue] = {}

class SimResult(BaseModel):
    ok: bool
    result: JsonValue | None
    error: str | None
```

The request is passed to that robot's fake-robot process unchanged (the line protocol of
`docs/tasks/M2-phase1-server.md` section 9) and its reply returned. `unknown_robot` if the robot is
not simulated.
