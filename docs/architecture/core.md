# The server core

Covers `backend/core/`: configuration, the device registry and driver interfaces, the per-robot
core and its threads, the snapshot model, the single state machine, storage, telemetry recording,
logs, diagnostics export and the timing self-test. It builds on `backend/robot/` exactly as
`docs/tasks/M1-phase0.md` defines it and redefines none of it.

Python signatures, file ownership and acceptance criteria are in `docs/tasks/M2-phase1-server.md`.
Session rules (origin protection, locks, tokens, phase lock, shutdown) are in `session.md`; the
HTTP and WebSocket contract is in `api.md`; the command-line tools are in `tools.md`.

Each section is marked with the milestone that builds it: **[M2]** Phase 1 server, **[M4]** Phase 2,
**[M5]** Phase 3, **[M6]** Phase 4. Later-milestone parts are specified here as far as needed to
keep the design from changing; their numeric parameters are fixed in those milestones'
specifications and are marked *provisional*.

Contents: 1 rules · 2 configuration · 3 registry, drivers, capabilities · 4 per-robot core ·
5 snapshot · 6 identity and external control · 7 state machine · 8 events · 9 storage ·
10 recording · 11 logs · 12 diagnostics · 13 timing self-test

## 1. Rules that hold for all of `backend/core` [M2]

- **No dependence on the web layer** (`PLAN.md` section 10, item 15). Everything that crosses the
  boundary between the core and `backend/api` is an immutable record of plain values (numbers,
  strings, tuples, frozen dataclasses of those): commands in; snapshots, events, plot samples and
  results out. No callbacks from core threads into the web layer, no shared mutable objects, no
  asyncio in `backend/core`. The web layer **polls** (sections 5 and 8). This is what lets the core
  move into its own process later without a redesign.
- **Control threads** are the feedback reader, the dashboard worker, the supervisor and (M5) the
  motion loop. They do no file, JSON, YAML, DNS or logging-handler work. They may append to bounded
  in-memory queues, swap references, and take the state lock (section 4.6) for a few microseconds.
- **Third-party imports** (decision; `README.md` section 3 is silent): `backend/core/config.py` and
  `storage.py` may import `pydantic` and `yaml`. `backend/session` imports the standard library
  only. `backend/api` may import `fastapi`, `starlette`, `uvicorn`, `pydantic`, `websockets`.
  No other third-party import anywhere in `core`, `session`, `api`.
- **`backend/core` never imports `backend/session`**; `backend/session` may import `backend/core`
  (decision). What the core needs from the session layer (the capability grant, attendance) is
  passed in as values.
- **Garbage collector.** The server calls `gc.freeze()` once, after start-up has finished and
  before the first client is served. It never disables collection. A `gc.callbacks` hook measures
  every collection; the longest pause per generation is a health counter (section 13).
- **Interpreter.** Every thread of the server shares one interpreter with the motion threads. The
  server sets the switch interval to 0.5 ms at start (`platform_support.configure_interpreter`,
  beside the priority class), logs it once and reports it in the diagnostics manifest
  (`environment.interpreter`). Work on any thread may then be ordinary Python of any length, but
  no single call may work on a whole file, ring or large structure at once, and no task keeps
  thousands of new objects alive: such a call, or the collector traversing such objects, stops
  every thread (BOARD.md 174 and 175). Nothing paces such work by hand.
- All threads are named `cr3-<role>-<robot id>` and are daemon threads; `stop()` still joins each
  one with a timeout.

## 2. Configuration [M2]

`config.yaml` at the repository root is local and untracked. `config.example.yaml` is tracked and
is exactly the text of section 2.3. The file is UTF-8 YAML, read with a safe loader that also
**rejects duplicate keys**, and validated by pydantic models with unknown keys forbidden.

### 2.1 Schema, format version 1

| Field | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `config_version` | int | required | exactly `1` | format version |
| `server.host` | str | `127.0.0.1` | exactly `127.0.0.1` | listen address (`PLAN.md`: localhost only) |
| `server.port` | int | `8000` | 1024–65535 | listen port |
| `server.data_dir` | str | `data` | a path; relative means under the repository root | runtime data |
| `server.idle_disable_s` | float | `600` | 60–3600 | disable after this long with no browser (`session.md` 9) |
| `server.process_priority` | text | `above_normal` | `normal`, `above_normal`, `high` | Windows only: the process priority class of the server and of a simulator it starts (BOARD.md ruling 31); ignored elsewhere |
| `server.telemetry_hz` | int | `30` | 5–60 | rate of `state` messages |
| `server.plot_batch_ms` | int | `100` | 50–500 | period of `plot` messages |
| `server.console_log_level` | str | `info` | `debug`, `info`, `warning` | console only; the log file is always `debug` |
| `limits.joint_speed_cap_deg_s` | float | `18.0` | 1.0–36.0 | joint speed cap; 36 is the ceiling built into the code |
| `limits.tool_speed_cap_mm_s` | float | `250.0` | 10.0–250.0 | tool speed cap; config can lower it, never raise it |
| `recording.max_duration_s` | float | `3600` | 10–14400 | a recording stops by itself after this long |
| `recording.min_free_mb` | int | `500` | 100–100000 | a recording stops, or will not start, below this free disk space |
| `robots` | list | required | 1–4 entries | the robots |
| `robots[].id` | str | required | `^[a-z][a-z0-9_-]{0,31}$`, unique, and not a reserved Windows device name (`con`, `prn`, `aux`, `nul`, `com1` to `com9`, `lpt1` to `lpt9`), which is refused when the configuration is loaded with the message `config.yaml: robots[n].id: "{id}" is a reserved Windows device name, and a robot id becomes file and folder names, which Windows would refuse; choose another id` (BOARD.md rulings 150(c), 162(b)) | robot id used in every route and message; it names files and folders (the end effector's confirmation, the calibration, the motion records) |
| `robots[].name` | str | the id | 1–40 printable ASCII characters | display name |
| `robots[].driver` | str | required | `dobot_cr_v3` | robot driver (section 3) |
| `robots[].model` | str | required | a model of that driver: `CR3` | section 2.2 |
| `robots[].address.host` | str | required | an IPv4 literal (no host names: no DNS at run time) | controller address |
| `robots[].address.dashboard_port` | int | `29999` | 1–65535 | |
| `robots[].address.motion_port` | int | `30003` | 1–65535 | |
| `robots[].address.feedback_port` | int | `30004` | 1–65535 | the three ports of one robot are distinct |
| `robots[].joint_limits_deg` | list or null | `null` | six `[lower, upper]` pairs; `lower < upper`; each inside the model's ceiling; each must leave a soft range (`motion.md` 8.1): `lower + margin < upper - margin`, that is `upper - lower > 2 * joint_limit_margin_deg`, otherwise the configuration is refused (BOARD.md ruling 92) with a message naming `joint_limits_deg[n]` (n counted from 0), the pair, the margin and what to do | the controller's soft limits, read by the user in DobotStudio Pro (decision 12). `null` means not read yet: travel is shown against the ceilings and every motion capability is unavailable (`limits_not_configured`) |
| `robots[].joint_limit_margin_deg` | float | `3.0` | 0.5–20.0 | the dashboard stops this far inside each limit |
| `robots[].payload.mass_kg` | float | `1.3` | 0–the model's maximum | sent with every enable (decision 25) |
| `robots[].payload.center_mm` | list | `[0.0, 0.0, 60.0]` | three numbers, each within +/-500 | centre of mass |
| `robots[].end_effector` | map or null | `null` | see below | |
| `robots[].end_effector.driver` | str | required | `dh_ag145` | end-effector driver |
| `robots[].end_effector.name` | str | `DH AG-105-145` | 1–40 printable ASCII | |
| `robots[].end_effector.slave_id` | int | `1` | 1–247 | Modbus slave address |
| `robots[].end_effector.reach_mm` | float | `200.0` | 0–500 | `motion.md` 2 (added by M5) |
| `robots[].end_effector.open_at_1000` | bool | `true` | | whether the gripper's position register reads 1000 at the fully open end (`gripper.md` 2 and 7; added by M6) |
| `robots[].alarm_refresh_s` | float | `2.0` | 0.5–30.0 | slow refresh of `GetErrorID()` (section 4.4) |
| `robots[].reserve_stop_connection` | bool | `false` | | keep a second dashboard connection for Stop-class commands; set only after Phase 0 check C10 reports `multi.dashboard.both_work` |
| `simulator.time_scale` | float | `1.0` | 0.1–100 | passed to the fake robot |
| `simulator.feedback_period_s` | float | `0.008` | 0.002–0.2 | |
| `simulator.initial_powered` | bool | `true` | | |
| `simulator.initial_enabled` | bool | `false` | | |
| `simulator.studio_speed_ratio` | float | `50.0` | 1–100 | |
| `simulator.demo_motion` | bool | `false` | | joints move slowly by themselves from the start |

Every section except `config_version` and `robots` may be omitted. Cross-field rules: robot ids
are unique; no two robots share `(host, dashboard_port)`, `(host, feedback_port)` or
`(host, motion_port)`.

The speed slider's start value (25 %) and its range are constants in the code, not configuration.

### 2.2 Robot models

Constants in `backend/core/models.py`. A config naming any other model is invalid.

| Model | `robot_type` (`protocol.md` 8) | Joints | Limit ceilings, deg | Max payload | UI model |
|---|---:|---:|---|---:|---|
| `CR3` | 3 | 6 | J1, J2, J4, J5, J6: -360..360; J3: -155..155 | 3.0 kg | `cr3` |

The ceilings are the datasheet ranges (decision; the vendor URDF gives +/-6.28 rad and
+/-2.705 rad, which round to the same numbers).

### 2.3 `config.example.yaml`

```yaml
# cr3-dashboard configuration. Copy to config.yaml and edit; config.yaml is not tracked by git.
# Field reference: docs/architecture/core.md section 2.
config_version: 1

server:
  host: 127.0.0.1
  port: 8000
  idle_disable_s: 600
  # Windows only: the priority class of the server (and of the fake robot started by --sim), so
  # that a busy browser on the same PC cannot starve the threads that read the robot.
  # normal, above_normal or high. Never real-time. Ignored on other systems.
  process_priority: above_normal

limits:
  joint_speed_cap_deg_s: 18.0
  tool_speed_cap_mm_s: 250.0

robots:
  - id: cr3
    name: CR3
    driver: dobot_cr_v3
    model: CR3
    address:
      host: 192.168.5.11
    # The controller's joint limits, read in DobotStudio Pro. Leave null until they have been read.
    # Example: [[-178.0, 178.0], [-135.0, 135.0], [-150.0, 150.0], [-178.0, 178.0], [-178.0, 178.0], [-360.0, 360.0]]
    joint_limits_deg: null
    payload:
      mass_kg: 1.3
      center_mm: [0.0, 0.0, 60.0]
    end_effector:
      driver: dh_ag145
```

### 2.4 Loading, errors, saving

- `load_config(path)` returns a frozen `Config` or raises `ConfigError`. Every problem is reported,
  one line each, in the form `{file name}: {field path}: {what is wrong}`, for example
  `config.yaml: robots[0].address.host: "robot.local" is not an IPv4 address`. Field paths use the
  names of section 2.1. A `config_version` above 1 is reported as
  `config.yaml: config_version: 2 is newer than this software understands (1)`.
- An invalid or missing file stops the server before it opens any socket (`tools.md`, exit code 4).
- **With `--sim`** the config is loaded in the same way (from `config.example.yaml` if
  `config.yaml` does not exist), then each robot's address is replaced by the address of a fake
  robot the server itself started (section 3.5).
- **Saving** (M4 and M5: payload, joint limits; `api.md` section 4) rewrites the whole file through
  section 9 with a backup. The written file starts with the comment
  `# Written by the dashboard on {UTC time}. Earlier versions are in data/backups/config/.`
  Hand-written comments are not preserved (decision). A saved change takes effect at the next
  server start, never in the running server (decision).

## 3. Registry, drivers and capabilities [M2]

### 3.1 Capabilities

A capability is a named group of functions. The phase lock grants capabilities (`session.md` 8),
the drivers say which ones this build implements, and the UI builds its panels from the result.

| Capability | Introduced by phase | Covers |
|---|---:|---|
| `monitor` | 1 | connect, status, alarms, plots, 3D view, diagnostics |
| `record` | 1 | telemetry recording |
| `power` | 2 | power on, enable, disable, clear errors, speed, Stop and latch, control lock, automatic disable. A robot has a Stop latch only while its `power` is available (below; BOARD.md ruling 167) |
| `jog` | 3 | joint hold-to-move jog (opens the motion port) |
| `step` | 3 | Cartesian step jog |
| `points` | 4 | saved points |
| `goto` | 4 | hold-to-run go-to by joint and linear path |
| `drag` | 4 | drag-mode toggle |
| `gripper` | 4 | the end effector |

For each robot and capability the registry publishes a `CapabilityStatus`:

| Field | Meaning |
|---|---|
| `implemented` | the robot's driver (for `gripper`: the end-effector driver) implements it in this build |
| `unlocked` | the capability is in the robot's grant (`session.md` 8); always true for a simulated robot |
| `available` | `implemented and unlocked`, and for `gripper` an end effector is configured, and for `jog`, `step`, `goto` and `drag` the joint limits are configured (`drag` from M6: without limits the limit-margin rule of `gripper.md` 11.3 cannot work) |
| `reason` | when not available, the first that applies: `not_implemented`, `phase_locked`, `points_file_unavailable` (`points` and `goto` only: the points file cannot be used, BOARD.md ruling 129(e)), `no_end_effector`, `limits_not_configured`; for a motion capability also `calibration_inconsistent` (section 3.2) |

**The grant is enforced at the lowest layer**, not only checked on the way in:

| Not granted | The core |
|---|---|
| `monitor` | never starts the robot's threads and never opens a socket to it |
| `power` | builds its dashboard client with the read-only allow-list (`ReadOnlyDashboard`), so nothing else can reach the socket; and keeps no Stop latch (below) |
| `jog` and `step` and `goto` | never opens the motion port |
| `drag` | leaves `StartDrag` and `StopDrag` off the allow-list of every dashboard client, the reserved Stop connection's included; Stop then sends no `StopDrag()` |
| `gripper` | leaves the Modbus commands off the dashboard allow-list, never starts the end-effector thread, and writes no confirmation file. With it granted, no Modbus command is sent either until the operator has pressed Connect gripper in this server run (`gripper.md` 3; BOARD.md ruling 117(a)) |

In M2 the dashboard client is always `ReadOnlyDashboard` and the motion port is never opened,
whatever the grant.

**The Stop latch exists only where the dashboard has command** (BOARD.md ruling 167, which
supersedes the self-clear of the ruling on T2.7 and amends ruling 20). A robot has a Stop latch
only if its `power` capability is available: implemented and unlocked, which a simulated robot
always is (`power` has no other condition of availability). A robot without it has no latch: a
`stop` is accepted for it and does nothing (section 7.3), so nothing ever latches it, no Stop
sequence runs for it, no `stop` event is published for it, and its state and message are never
`STOP_LATCHED` or "Stopped. Press Clear Stop ...". **Invariant: a latched Stop implies `power`
available.** Nothing is lost by this: without `power` every command that a latch blocks is refused
`phase_locked` anyway, and a Stop sequence could send the robot nothing (hard rule 5); the physical
E-stop is the way to stop such a robot (`CLAUDE.md` hard rule 3). Before ruling 167 a `stop`
latched every robot: on a robot without `power` the latch could not be cleared (Clear Stop is
`phase_locked`), a moving arm ran the sequence through every rung with nothing sent and ended in
the E-stop instruction for a robot the dashboard never commanded, and the external-control state
was hidden under "Stopped. Press Clear Stop".

### 3.2 Robot driver

A robot driver is a factory registered under a name. `dobot_cr_v3` is the only one. Its interface
(`RobotDriver`, `RobotUnit` in `docs/tasks/M2-phase1-server.md`) is what the registry and the API
use; nothing above the driver names a Dobot type. A driver states its supported models, the
capabilities it implements, and builds one **robot unit** per configured robot. A robot unit offers
exactly: `start`, `stop`, `snapshot`, `submit`, `plot_samples`, its capability statuses, its
recorder and a diagnostics view. `RobotCore` (section 4) is the Dobot robot unit.

**Calibration** (BOARD.md rulings 62, 94 and 95). When the driver builds the unit of a real robot that is granted and implements a
motion capability, it reads that robot's motion calibration, `data/state/motion-calibration/{id}.json`
(`motion.md` 16, "Loading"); the file of another robot is never read, and a simulated robot always
uses the provisional values. A file it cannot use gives the provisional values and an `error`
`notice` with the code `calibration_unusable`; that includes a file measured with another payload
or tool reach than the configuration's, and a file made before the calibration document recorded
them (BOARD.md ruling 117(c)). A usable file whose thresholds are inconsistent at
the configured joint speed cap is refused: the unit's motion capabilities are unavailable with the
reason `calibration_inconsistent`, its motion commands are answered `calibration_inconsistent`,
and an `error` `notice` with that code is published. The driver also gives the unit the id of the
server run and the path of the robot's motion-records file (`motion.md` 18).

### 3.3 End-effector driver

Registered under a name; `dh_ag145` is the only one. In M2 a driver provides only its descriptor
(kind `gripper`, features, opening range 0–1000 per mille where **1000 is fully open**, force range
20–100 %) and reports `implemented = false`. From M6 it reports `implemented = true` and builds
the exchanges of `gripper.md` 3 to 8 (which registers to read and write, with which values) from
the register rules in `backend/robot/dh_ag145.py`. The exchanges are carried out by the
`EndEffectorManager` (`backend/core/end_effector.py`) on its own thread, one dashboard job each,
through a register link the robot core supplies (section 4.4). The open/closed conversion lives in
`dh_ag145.py` only.

### 3.4 Device registry

One `DeviceRegistry` per server. It is built from the `Config`, the per-robot grants, the set of
simulated robot ids and the data directory; it owns one robot unit per configured robot, the event
bus (section 8) and the attendance clock (`session.md` 9). Its methods are thread-safe and never
block on robot I/O. A robot whose grant lacks `monitor` gets a unit that never connects and whose
snapshot is `DISCONNECTED` with reason `phase_locked`.

### 3.5 Simulated robots

A robot is **simulated** only when both hold: the server started its fake robot itself (`--sim`),
and its address host is in `127.0.0.0/8`. Nothing in `config.yaml` and no other command-line
option can mark a robot simulated (decision; otherwise a config edit would bypass the phase lock).
Tests, which start fake robots in their own process, pass the set of simulated ids to the runtime
directly; the loopback rule still applies to them.

With `--sim` the server starts one child process per configured robot,
`python -m backend.sim --host 127.0.0.1 --dashboard-port 0 --motion-port 0 --feedback-port 0
--control-stdin` plus the options from the `simulator` section, reads the JSON line it prints, and
uses those ports. The child is controlled through its standard input (the line protocol in
`docs/tasks/M2-phase1-server.md` section 9) and exits when that pipe closes. `backend/core` never
imports `backend.sim`; the two only share a pipe and three sockets.

## 4. The per-robot core [M2]

### 4.1 Threads

| Thread | Owns | Does |
|---|---|---|
| feedback reader `cr3-fb-<id>` | the 30004 `PacketStream` | section 4.3 |
| dashboard worker `cr3-dash-<id>` | the 29999 `TextChannel` | section 4.4 |
| supervisor `cr3-sup-<id>` | no socket | section 4.5; runs every 20 ms |
| recorder `cr3-recorder-<id>` | the CSV file, only while recording | section 10 |
| recording figures `cr3-recinfo-<id>` | no socket | refreshes the active recording's figures (a file stat) |
| reserved Stop connection `cr3-stop-<id>` (M4) | a second 29999 `TextChannel`, only with `reserve_stop_connection` and `power` | `STOP` jobs only (section 4.4) |
| motion loop `cr3-motion-<id>` (M5) | the 30003 channel | `motion.md` |
| planner `cr3-plan-<id>` (M5) | no socket | makes plans; waits on `QUERY` jobs (`motion.md` 13) |
| motion records `cr3-mrec-<id>` (M5) | the motion-records file | appends records (`motion.md` 18) |
| end effector `cr3-ee-<id>` (M6) | no socket; the direction-confirmation file | the gripper's manager; waits on dashboard jobs (`gripper.md` 1). Only with `gripper` granted and an end effector configured |

A socket is connected, used and closed only by its owning thread. The planner, the two record
threads and the end-effector thread are ordinary threads, not control threads (section 1).

### 4.2 Links

Each port has a `LinkStatus`: `state` (`off`, `connecting`, `up`, `down`), `reason`, `since_ns`,
`attempts` (consecutive failures) and `next_attempt_ns`.

- The dashboard link is `up` when the connection is open **and** the first request on it,
  `RobotMode()`, has been answered with ErrorID 0. The feedback link is `up` when the connection is
  open **and** a valid packet has arrived on it. The motion link is `off` with reason `not_needed`
  until M5.
- Links connect and reconnect independently. After a failure the next attempt is made after
  0.2, 0.5, 1.0, 2.0, 2.0, ... seconds, counted from the end of the failed attempt; after a
  not-in-TCP-mode result always after 2.0 s. A link that reaches `up` resets the sequence.
- **Losing the dashboard or the feedback link resets the session** (`PLAN.md` section 10, item 7):
  section 7.5, "session reset".

| `reason` | When | Message shown (`{host}`, `{port}` filled in) |
|---|---|---|
| `phase_locked` | grant lacks `monitor` | "Phase 0 has not been passed on this robot, so the dashboard will not connect to it. Run the preflight tool, then mark Phase 0 as passed with the phase command." |
| `not_needed` | motion port before M5, or motion not granted | "" |
| `starting` | before the first attempt | "Connecting to the robot." |
| `refused` | `ConnectFailed("refused")` | "The robot at {host} refused a connection on port {port}. Check that the robot is powered on and has finished starting." |
| `timeout` | `ConnectFailed("timeout")` | "No answer from {host} on port {port}. Check the network cable, that this PC has a 192.168.5.x address, and that the robot is powered on." |
| `unreachable` | `ConnectFailed("unreachable")` | "Could not connect to {host}:{port}. Check the network cable and this PC's network settings." |
| `tcp_mode_closed` | `NotInTcpMode("closed")` | "The robot is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, then close DobotStudio Pro. The dashboard will connect by itself." |
| `tcp_mode_reply` | `NotInTcpMode("error_reply")` | the same text |
| `closed_by_robot` | `ConnectionClosed` on a link that was up | "The robot closed the connection on port {port}. Close DobotStudio Pro and any other program connected to the robot. Reconnecting." |
| `reply_timeout` | `ReplyTimeout` | "The robot stopped answering on port {port}. Reconnecting." |
| `protocol_error` | `MalformedReply`, `EchoMismatch` | "The robot sent an answer this software does not understand. Reconnecting." |
| `stream_stalled` | no byte for 0.25 s (1.0 s for the first) | "Status packets from the robot stopped. Check the network cable. Reconnecting." |
| `stream_invalid` | bytes arrive but no valid packet for 1.0 s | "The robot's status packets are not in the expected format. Reconnecting." |
| `shutdown` | the server is stopping | "The dashboard is shutting down." |

### 4.3 Feedback reader

One **read cycle**:

1. `receive(timeout_s)` with the time left until the byte deadline. `None` means the deadline
   passed: close, link `down` with `stream_stalled`.
2. `drain(max_s=0.02)`: read without blocking everything else that is already waiting.
3. The cycle's packets are those completed by step 1 followed by those of step 2, oldest first.
   **All packets of one cycle share one receive time** `t_rx_ns`: the `t_ns` of the last chunk read
   in the cycle. The byte deadline becomes that time plus 0.25 s.
4. No packet completed: if the last valid packet (or the connection, if there has been none) is
   more than 1.0 s old, close with `stream_invalid`; otherwise next cycle.
5. Every packet, oldest first, is decoded and given to the tracker (below), then offered to the
   recorder (section 10), appended to the plot buffer and appended, raw, to the diagnostics ring
   (the last 250 packets).
6. **Only the newest packet of the cycle is published** as the robot's state (section 4.6). A
   cycle with three or more packets counts one `backlog_event`; every packet that was not the
   newest of its cycle counts in `packets_superseded`.

**Tracker.** For packet *k* of a connection, with `rx_ms = t_rx_ns / 1e6`:

```
off(k)  = rx_ms(k) - timestamp_ms(k)
base(k) = min of off(j) over packets j of this connection received in the 30 s up to rx_ms(k)
lag_ms(k) = off(k) - base(k)                       # >= 0
controller_dt_ms(k) = timestamp_ms(k) - timestamp_ms(k-1)      # 0 for the first packet
```

- If `|controller_dt_ms(k) - (rx_ms(k) - rx_ms(k-1))| > 1000`, the controller's clock was set:
  the window is emptied before packet *k* is added, and `clock_steps` is counted.
- `controller_dt_ms <= 0` counts one `timestamp_regressions`.
- A new connection starts with an empty window.

**Freshness.** A packet's view is **fresh** at time `now_ns` when all three hold:

| | Condition | Guards against |
|---|---|---|
| F1 | `now_ns - t_rx_ns <= 100 ms` | a silent stream |
| F2 | `controller_dt_ms > 0` | a controller repeating a frozen packet |
| F3 | `lag_ms <= 50` | old packets delivered late (a backlog) |

Known limit: a delay that is constant from the first packet of a connection cannot be told from a
clock offset and is not detected. Freshness is a function of the view and the clock
(`is_fresh(view, now_ns)`), so every user of a snapshot evaluates it at its own time of use.

**Sent after** (BOARD.md rulings 179(b) and 181; `tracker.sent_after(view, t_ns)`). A view's
packet was sent by the robot after a host time *t* when `t_rx_ns - lag` (its `timestamp_ms` put
on the host clock with the window's least offset, `timestamp_ms + base`) is later than *t* by
more than `EFFECT_ALLOWANCE_MS` plus `LEAST_DELAY_ALLOWANCE_MS`:

| Constant | Value | Stands for |
|---|---|---|
| `EFFECT_ALLOWANCE_MS` | 8.0 | how long after answering a command the controller's feedback may still show the state before it: one nominal feedback period. Not measured on the robot (follow-up F21); the fake robot applies a command before it answers |
| `LEAST_DELAY_ALLOWANCE_MS` | 2.0 | the stream's least delay, from the robot's send to the reader's stamp, which cannot be told from the clock offset. About 0.1 ms on the bench's direct link; measured on the fake robot: -0.4 to +0.5 ms |

Receipt after *t* is not enough: a packet is older than its receipt, and all packets of a cycle
share one receive time. `t_rx_ns - lag` is never later than the receipt and exceeds the moment
the robot sent the packet by exactly the least delay over the window, so a delay seen as lag, of
any size, and the shared receive time of a cycle do not move it. With an empty window (the first
packet of a connection, after a clock step) the lag is 0 and the time is the receipt. Every
clause of the core that asks whether a view shows the robot AFTER a command of the dashboard's
uses this one function (section 7.3: guard G2's row 6, the outstanding `DisableRobot()`, drag
mode seen on after a `StopDrag()` of the latch); none compares a receive time with a command's
time. **Known limit, the same as freshness has:** a delay that is constant over the whole window
is taken as clock offset. Up to 2 ms it is covered by the allowance; beyond that the margin
shrinks by the excess, and a constant delay of 20 ms defeats it (measured on the fake robot: a
stale view settles the command in every run). The protocol has no round trip on the feedback
port that could close this; whether the dashboard port's can is a question of the final review
(ruling 181(c)).

**At rest.** The reader keeps `rest_since_ns`: the receive time of the oldest packet since which
every packet had `max(|qd_actual_deg_s|) <= 0.5` **and** no joint angle has changed by more than
0.05 deg over the last 200 ms (BOARD.md ruling 4: the reported speeds alone are not trusted). The
arm is **at rest** when the view is fresh, the feedback link is up (stale data is never at rest),
no stream is active, and `now_ns - rest_since_ns >= 200 ms` (decision; *provisional*). The same
rule without its "no stream" clause is the `motionless` input of the Stop sequence.

### 4.4 Dashboard worker

One request is outstanding at a time. Jobs wait in a priority queue; among equal priorities the
order is first in, first out.

| Priority | Class | Used for | From |
|---:|---|---|---|
| 0 | `STOP` | `ResetRobot`, `DisableRobot`, `StopDrag` issued by Stop, by its escalation or by shutdown | M4 |
| 1 | `COMMAND` | operator commands; end-effector writes, `ModbusCreate` and `ModbusClose` (M6) | M4 |
| 2 | `QUERY` | alarm fetch on demand, planning queries (one job per request), end-effector reads (M6) | M2 |
| 3 | `POLL` | the slow refresh | M2 |

- A `STOP` job is taken next, ahead of everything queued, but waits for the request in flight to
  finish or time out (at most 2.0 s; 1.0 s for Modbus; 15.0 s for `PowerOn`, during which the arm
  is unpowered). With `reserve_stop_connection` a second connection and worker serve `STOP` jobs
  only, so a `STOP` job waits only while both connections have a request in flight (M4; BOARD.md
  ruling 127: "they never wait" was wrong for a job behind an unanswered Stop command or behind
  that connection's own poll). Behind a Modbus exchange the bound with one connection is 1.3 s,
  not 1.0 s: an exchange that is never answered closes the connection at its reply timeout, and
  the Stop command is written after the reconnect, 0.2 s later (measured 1.17 s; 0.85 s behind a
  reply held 0.9 s; 1 to 2 ms with the reserved connection: BOARD.md ruling 124(b)).
- A `STOP` job is queued whenever the `power` capability is granted, also while the dashboard link
  is known to be down (BOARD.md rulings 85 and 86). When the link returns, the jobs kept through the reconnect are dropped if
  the Stop sequence has reached `AT_REST`. Each job carries the number of the latch that queued
  it and is checked once more just before it is written, on either connection; a `ResetRobot()`
  is also fenced against the motion connection (`motion.md` 12). The `ResetRobot()` of the
  current fault latch is the exception to the dropping at rest: it is owed until it has been
  written (`motion.md` 12; BOARD.md ruling 114(a)).
- **Carrying `STOP` jobs (BOARD.md ruling 127; it replaces the hand-over of rulings 3 and 86).**
  All `STOP` jobs of a robot wait in **one queue**, in the order the Stop sequence issued them
  (`StopDrag()`, `ResetRobot()`, `DisableRobot()`), with one connection or with two. A connection
  **claims** the head of that queue when it is up and has no request in flight, before any other
  job. The claim is one section of the state lock: it makes the check of ruling 86 (a job whose
  latch is gone is dropped there), removes the job from the queue and records it as claimed, so
  each job is written by one connection only. Which connection claims:

  | Reserved connection | Main connection | The head `STOP` job is written |
  |---|---|---|
  | up, no request in flight | any | on the reserved connection, at once |
  | up, waiting for a reply (to a Stop command or to its own poll) | up, no request in flight | on the main connection, at once |
  | up, waiting for a reply | up, waiting for a reply | on whichever of the two is free first |
  | not up (down, reconnecting, `RobotMode()` not yet answered, or not configured) | up, no request in flight | on the main connection, at once |
  | not up | up, waiting for a reply | on the main connection when that request has ended, as with one connection |
  | up, no request in flight | not up | on the reserved connection, at once |
  | not up | not up | when the main link is up again (rulings 85 and 8) |

  "Up" for the reserved connection is its own state (its `RobotMode()` answered, no failure since),
  kept under the state lock together with "has a request in flight"; it stays up while the main
  link is down. The main connection leaves the head to the reserved one only while that one is up
  and free. **A reserved worker that is sleeping out an order wait (below) is not free for this
  rule until its next claim** (BOARD.md ruling 137(d)): the main connection then claims the head
  itself. Without this the reserved connection made a `ResetRobot()` 0.1 s later than one
  connection alone would have written it (measured: 101 ms with two connections against 41 ms
  with one; 41 to 42 ms with two since the rule). The mirror case costs nothing: the reserved
  worker never gives way to the main one.

  **Order.** The head is not claimed while an earlier `STOP` job of the same latch is claimed and
  neither its exchange has ended nor `STOP_ORDER_WAIT_S` (0.1 s) has passed since it was written
  (a claimed `ResetRobot()` still in its fence wait counts as not yet written). So the commands of
  one latch are first written in the order issued, and a later one passes an unanswered one after
  0.1 s, on the other connection, never sooner.

  **What the end of the exchange does to the job**, decided by the transport's outcome alone:

  | The exchange ended | Outcome | The job |
  |---|---|---|
  | it was never written | none, or `send_failed` | goes back to the head of the queue at once; not counted as a write |
  | with a reply of any kind (ErrorID 0, a rejection, a malformed reply) | `reply` | is done |
  | no reply within the reply timeout (2.0 s), the connection open until then | `timeout` | is done: it is **never written again**, on either connection |
  | the peer closed or reset the connection after the write and before a reply | `closed` | goes back to the head of the queue once, at once: a job is written at most twice |
  | the client refused the command as not allowed on that connection (it cannot happen with today's allow-lists) | none | is done. An owed reset that ends so is no longer owed, and the refusal is logged at `ERROR`: it must not hold Clear Stop for ever the day an allow-list changes (BOARD.md ruling 141(e)) |

  A job that goes back is dropped instead of queued when the sequence has reached `AT_REST` or
  its latch is gone (rulings 8, 19 and 86), except the owed reset. Nothing else moves a job from
  one connection to the other. **A claim is released on every way out**: the release is in a
  `finally` of the exchange, and both workers' serve loops release any claim still held when they
  end, so that a log handler or the event bus raising between the claim and the end of the
  exchange cannot leave Clear Stop refused for ever (BOARD.md rulings 137(f) and 140). Every
  place that makes the head claimable wakes both workers. The reserved connection carries nothing but `STOP` jobs and its
  own `RobotMode()` (the up-check and the poll): never an operator's command, a query or a Modbus
  command.

  **What this guarantees.** (1) *The reserved connection never makes a Stop command later than
  the main connection alone would write it* (the proof, the worst-case times and the limits are in
  `motion.md` 12). (2) *No command of a latch is written after Clear Stop*: a job is claimed only
  for the latch that queued it, and `clear_stop` is refused with `stop_in_progress` while a job of
  the current latch is queued, or claimed with its exchange not ended (guard G2; "queued" was
  added by BOARD.md ruling 143(a): with one connection a queued `StopDrag()` was dropped unwritten
  by a Clear Stop pressed a few milliseconds after Stop). (3) The Stop sequence's rungs are
  entered and timed from the latch whatever happens to the commands (`motion.md` 12).
- **Nothing is written once the core has been told to stop (BOARD.md ruling 127).** Each worker
  reads the stopping flag after `connect()` has returned and immediately before every request:
  the `RobotMode()` of a new connection, every job, every poll. A connection whose `connect()`
  returns after the stop was requested is closed without a byte written, on the main and on the
  reserved connection alike. This covers `STOP` jobs too: the shutdown sequence has given them
  their time before it stops the cores (`session.md` 10.1). A request whose bytes were written
  before the flag was set is not withdrawn.
- **An operation's command is checked once more just before it is written** (BOARD.md rulings
  130(f) and 134(c)). Under the state lock, in the section that lets the command be written: it
  is written only if its operation is still the pending one and, unless it is a disable, Stop has
  not been latched since it was queued. A `StartDrag()` or an `EnableRobot()` taken from the queue
  just before a latch is therefore not written after it; what remains is the instant between the
  check and the bytes leaving, which `motion.md` 12 ("Drag mode that comes on under a latched
  Stop") and guard G2 cover. The latch clause is a second line: a latch already ends every pending
  operation but a disable, so no test can fail on that clause alone (ruling 139); it stays. The
  time of the write is taken in the same section (guard G2 measures from it, ruling 146).
- **How the workers wait** (BOARD.md rulings 141(e) and 142(b)). The main worker's reconnect is
  not paced by a timed wait: the supervisor schedules link attempts and sets an event (section
  4.5). The reserved worker's three waits (its reconnect and link-down waits among them) sleep to
  an absolute `perf_counter` deadline in slices of 20 ms, never `Event.wait(timeout)`, which on
  Windows rounds to about 15 ms: the reconnect delay is in the lateness table of `motion.md` 12 (measured
  unchanged: 0.2195 s and 0.2003 s).
- **Modbus jobs (M6).** Every exchange with the gripper is one job, queued by the core for the
  end-effector thread, which waits for its outcome (`gripper.md` 1 and 4). None exists before the
  operator has pressed Connect gripper in this server run (`gripper.md` 3). A register job is
  refused as unsent while the dashboard link is down, a stream is active, a Stop sequence is in
  progress, the core is stopping or its class is full; a register WRITE also while the Stop latch
  is set and while the server is shutting down (BOARD.md rulings 124(c) and 137(a)). A read is
  allowed while Stop is latched and the arm is at rest (the read-back of `gripper.md` 6), and
  reads and `ModbusClose` still go during the shutdown.

  **Every register job carries three numbers** (BOARD.md rulings 130(a) and 134(a)): the Stop
  latch number, the dashboard connection number and the stream number **of the facts the manager
  built the job on**. The core keeps the three numbers it last gave the manager with its facts
  and tags every job with those, not with the numbers of the moment the job is put (a manager's
  thread that stalls between reading its facts and the put would otherwise carry a newer number
  than the one it decided on). The conditions above and the three numbers are checked when the job
  is put and once more just before it is written, under the state lock:

  | Number | Rises | A job whose number is no longer the present one |
  |---|---|---|
  | Stop latch number | with every new latch; a latch that is set and cleared between two of the manager's cycles is seen by it too (ruling 123(c)) | a WRITE is refused as unsent; a read goes |
  | dashboard connection number | with every new connection of the main dashboard link | every exchange is refused as unsent: a master index is never used on another connection than the one that made it (R4A-N3) |
  | stream number | with every stream that is admitted | a WRITE is refused as unsent (ruling 134(d): a write waiting 1.8 s across a 0.2 s jog went out afterwards; now none) |

  So a `STOP` job waits behind a Modbus exchange only if that exchange was already in flight,
  and then at most 1.3 s with one connection (the first bullet of this section), and with the
  reserved connection only if that one is waiting for a reply too (BOARD.md ruling 127). The
  reserved Stop connection never carries a Modbus command: the four Modbus commands are on the
  main dashboard client's allow-list only.
- Bounds: one pending `POLL` job per command (a second is dropped); `QUERY` 64; `COMMAND` 16; a
  full class refuses the new job with `busy`. `STOP` jobs are never refused; a duplicate of a
  pending one is merged.
- In M2 the worker's only client is `ReadOnlyDashboard`. Its jobs are `GetErrorID()`: at once when
  the link comes up, when `error_status` or `robot_mode == 9` changes in either direction, on the
  `refresh_alarms` command (all `QUERY`), and every `alarm_refresh_s` (`POLL`). The slow refresh
  doubles as the liveness check of the dashboard connection.
- `NotInTcpMode` in either form: the worker closes the channel and marks the link `down`. Any other
  `TransportError` or `ProtocolError`: the channel is already closed; link `down`.
  `CommandRejected` leaves the link up and fails only that job.
- Every exchange produces an `ExchangeRecord` (the transport's `Exchange` plus robot id, port,
  connection number, origin `operator`, `server` or `poll`, the parsed ErrorID and the echo class).
  It goes to the diagnostics ring (the last 2000), to the log (section 11) and to the event bus as
  an `exchange` event, except that a `poll` exchange becomes an event only when it failed or its
  reply differs from the previous reply to the same command (decision: polls must not flood the
  operator's log).

### 4.5 Supervisor

Every 20 ms the supervisor first advances the Stop sequence (`motion.md` 12), in a guarded step of
its own, so that an exception anywhere else in the cycle never holds back the escalation. Then it:
schedules link attempts (section 4.2); schedules the slow refresh; advances the pending operation
(M4, section 7.4); reconciles the core's record of a running motion with the motion loop, and
watches the motion thread from outside (`motion.md` 12); supervises the settle window; applies the
drag rules (M6, `gripper.md` 11.3); detects external control (section 6.2); runs the idle timer
(M4, `session.md` 9); and republishes the snapshot if nothing else has in the last 100 ms, so link
changes and staleness are seen while no packets arrive. It never touches a socket.

### 4.6 Publication and the state lock

All inputs of the state machine other than the feedback packet live in one immutable
`ControlRecord`. One lock, the **state lock**, serialises: replacing the control record, command
admission (section 7.3), and publication. Publication, under the lock: derive the state
(section 7.2) from the newest view, the link statuses and the control record; apply the automatic
transitions that follow (section 7.5); build a new `RobotSnapshot`; swap the reference. No I/O,
logging or blocking call happens under the lock.

Consequences that tests rely on: every snapshot is self-consistent (its `state` is exactly the
derivation of its own other fields); `snapshot()` is a plain reference read that never blocks;
`seq` increases by one per publication.

## 5. Snapshot model [M2]

Frozen dataclasses with slots, in `backend/core/snapshot.py`. `FeedbackPacket` is the M1 record,
held by reference.

```python
@dataclass(frozen=True, slots=True)
class FeedbackView:
    packet: FeedbackPacket
    packet_seq: int            # valid packets of this robot since server start: 1, 2, 3 ...
    connection: int            # feedback connection number: 1, 2, 3 ...
    t_rx_ns: int               # section 4.3
    lag_ms: float
    controller_dt_ms: int

@dataclass(frozen=True, slots=True)
class AlarmView:
    error_ids: ErrorIds | None                 # None until the first GetErrorID() of this dashboard connection
    described: tuple[DescribedAlarm, ...]
    t_ns: int | None                           # when the reply arrived
    flag_mismatch: bool                        # the list and error_status disagree (preflight C09 rule)

@dataclass(frozen=True, slots=True)
class StopView:
    latched: bool
    phase: StopPhase | None                    # PLANNED_STOP, RESET_ROBOT, DISABLE_ROBOT, ESTOP_REQUIRED, AT_REST
    cause: str | None                          # "operator" or the name of the fault that set it (the full list: motion.md 12)

@dataclass(frozen=True, slots=True)
class ControlView:
    session_enabled: bool                      # this server session's Enable has succeeded on this connection
    session_epoch: int                         # +1 at every session reset; tokens are bound to it
    stop: StopView
    external_latched: bool
    external_reason: str | None
    speed_fraction: float                      # 0.25 at server start
    operation: OperationView | None            # kind, id, t_start_ns, timeout_s
    motion: MotionView | None                  # motion id, kind, RUNNING or STOPPING
    drag_ours: bool                            # drag mode this server started and has not seen end (gripper.md 11.1)
    at_rest: bool
    heartbeat_timeout_ms: float                # this robot's, calibrated or provisional (as built, ruling 65)
    jog_caps_deg_s: tuple[float, ...] | None   # per joint at the present tool frame (as built, ruling 71)
    tool_reach_mm: float                       # the end effector's reach in force (as built, ruling 71)
    calibration_applied: bool                  # the applied calibration is in use (as built, ruling 71)

@dataclass(frozen=True, slots=True)
class EndEffectorView:                         # M6; before it: comms "not_connected" and every value None
    comms: Literal["ok", "failed", "not_connected"]
    reason: str | None                         # why comms is failed or was lost (gripper.md 4)
    homed: bool | None
    homing: bool
    grasp: Literal["moving", "at_target", "holding", "dropped"] | None
    opening_permille: int | None               # 0 closed .. 1000 open
    target_permille: int | None
    force_percent: int | None
    t_poll_ns: int | None                      # the last successful poll; the API computes age_ms from it
    connecting: bool                           # a Connect gripper is in progress (gripper.md 3)

@dataclass(frozen=True, slots=True)
class HealthCounters:
    packets_total: int
    packet_rate_hz: float                      # valid packets in the last 1.0 s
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

@dataclass(frozen=True, slots=True)
class RobotSnapshot:
    robot_id: str
    seq: int
    t_ns: int                                  # time.perf_counter_ns() at publication
    state: RobotState
    reason: str | None                         # section 7.2
    message: str                               # plain words for the operator, ASCII, never empty
    dashboard: LinkStatus
    feedback_link: LinkStatus
    motion_link: LinkStatus
    feedback: FeedbackView | None              # the newest view; kept after a disconnect; None before the first packet
    alarms: AlarmView
    control: ControlView
    end_effector: EndEffectorView | None       # None when none is configured
    recording: RecordingInfo | None            # the active recording
    health: HealthCounters
```

`feedback` keeps the last view after the stream is lost so the operator still sees the last known
values; `is_fresh` is then false and the UI marks them stale. A reconnect does not clear it; the
first packet of the new connection replaces it.

**Plot samples.** Every valid packet also yields a `PlotSample(packet_seq, t_rx_ns, q_actual_deg,
qd_actual_deg_s, i_actual, motor_temperatures)` in a ring of 1250 (10 s). `plot_samples(after_seq)`
returns the samples with a higher `packet_seq`, oldest first.

## 6. Identity and external control

### 6.1 Robot identity [M2]

`packet.robot_type` is compared with the configured model's `robot_type` on every packet. While
they differ the state is `WRONG_ROBOT`: the core sends nothing but the read-only queries, every
command except `refresh_alarms`, `stop` and `set_speed` is refused, and the message is
"The robot reports type {value} ({name}), but the configuration says {model}. The dashboard stays
read-only. Correct config.yaml and restart."

### 6.2 External control

Two controllers at once cannot be prevented, only detected. Detection has two parts.

**Derived [M2].** Whenever the robot is in a mode this server cannot have caused, the state is
`EXTERNAL_CONTROL` for as long as that lasts (section 7.2, rules D8, D10, D12, D16). Nothing is
latched; when the mode returns to an ordinary one the state follows.

**Latched [M4].** While `session_enabled` is true the server expects the robot to change only as
its own commands cause. Any of the following without a pending operation that explains it sets
`external_latched` with the reason shown, ends any motion with a planned stop, and resets the
session:

| Observation | `external_reason` |
|---|---|
| `enable_status` 1 to 0, or mode 5/7 to 4 or 3, with no alarm | `disabled_elsewhere` |
| `speed_scaling` differs from the value recorded when the enable operation finished | `speed_ratio_changed` |
| `drag_status` 0 to 1 that this server did not start | `drag_started_during_session` |
| mode 7 **and measured motion** (not at rest by the rule of section 4.3), outside the three attribution windows below | `moved_during_session` |
| mode 2, 8 or 11 (BOARD.md rulings 7 and 12) | `mode_brake_open_during_session`, `mode_recording_during_session`, `mode_jog_during_session` |

The latched reasons have names of their own; the derived state keeps `drag_started_elsewhere` and
`moved_elsewhere` (BOARD.md, rulings on M4 packages). An observation latches only if it still
holds, with no alarm, 100 ms after it was first seen.

**The arm's own motion is never external control** (BOARD.md rulings 59 and 68). Motion is
attributed to the dashboard (a) while a stream of ours is active; (b) after a stream of ours has
ended, in the **settle window**: until the arm is at rest by measurement and the mode no longer
reads 7, or until the calibrated `SETTLE_TIMEOUT_S` after the last `ServoJ`, whichever comes
first; (c) while a Stop sequence is in progress (latched and not at rest). When the settle time
runs out with the arm still moving by measurement, that is the fault `not_settled`, a fault latch;
with the arm at rest and only the mode still reading 7, nothing is latched. The mode alone never
latches "moved".

**Drag mode of ours (M6)** is the fourth case (`gripper.md` 11.2): while `drag_ours` is true the
rows for `enable_status`, the speed ratio and motion do not apply (the mode row does), and when
drag mode of ours has ended the settle window of (b) opens from the moment fresh feedback first
shows `drag_status == 0`.

**The comparison values are kept while those rows are suspended** (BOARD.md ruling 118(a)). The
rows `disabled_elsewhere` and `speed_ratio_changed` compare the present view with a value kept
from before (the last `enable_status` and mode seen; the speed ratio recorded when the enable
operation finished). While `drag_ours` is true those kept values are not updated: they stay as
they were when the suspension began. When the suspension ends, the present values are compared
with them, and the ordinary confirmation time (100 ms) applies. So an arm that was disabled from
outside DURING our drag mode is noticed when drag mode ends (with values that went on updating
there would be no transition left to see, and the session would stay "enabled" on a disabled
arm); and a value that only read differently while drag mode was on and has returned latches
nothing.

An alarm is never external control: it leads to `ERROR`. The latch is cleared only by the
`acknowledge_external` command. The message is "Something other than this dashboard changed the
robot ({detail}). The dashboard is read-only until you acknowledge this and enable again."

## 7. The state machine

There is one state per robot. It is **derived**, never stored: a pure function of the link
statuses, the newest feedback packet and the control record (section 7.2). Commands do not set the
state; they are admitted or refused by the table of section 7.3, start operations (section 7.4),
and the state follows from what the robot then reports. The complete table and the derivation are
built and tested in M2; the effects of Phase 2–4 commands are built in their milestones, and until
then those commands are refused with `not_implemented`.

### 7.1 States

| State | Short | Meaning |
|---|---|---|
| `DISCONNECTED` | DISC | the dashboard or the feedback link is not up |
| `NOT_IN_TCP_MODE` | NTCP | the dashboard link is down because the controller refuses TCP control |
| `WRONG_ROBOT` | WRONG | section 6.1 |
| `ERROR` | ERR | the robot has an alarm |
| `EXTERNAL_CONTROL` | EXT | section 6.2 |
| `POWERED_OFF` | POFF | robot mode 3 |
| `POWERING_ON` | PON | robot mode 1 |
| `DISABLED` | DIS | robot mode 4 |
| `ENABLED_UNCLAIMED` | EUNC | enabled, but not by this server session; Enable must be pressed before any motion |
| `ENABLED_IDLE` | IDLE | enabled by this session, at the operator's disposal |
| `STREAMING` | STRM | the motion loop is sending targets |
| `QUEUE_MOVE` | QMOV | a queue move is running. Reserved for the fallback of decision 32; **nothing in this build enters it** |
| `DRAG` | DRAG | drag mode started by this server |
| `PAUSED` | PAUS | the controller's command queue is paused or not running |
| `STOP_LATCHED` | LATCH | the robot is enabled and the Stop latch is set |

`WRONG_ROBOT`, `POWERING_ON` and `ENABLED_UNCLAIMED` are additions to the list in `PLAN.md`
section 10, item 5 (decision): each has a different set of allowed commands from every listed state.

The Stop latch is a flag of its own (`control.stop.latched`). On a robot with `power` available
it can be set in any state. A robot without `power` has no latch: the flag is never set and D9
never applies to it (section 3.1; BOARD.md ruling 167). `STOP_LATCHED` is the state only when the
robot would otherwise be usable; in `ERROR`, `DISABLED` and the others the flag is set underneath
and takes effect when the robot is next enabled.

### 7.2 Derivation

The first rule that applies gives the state and the `reason`. `mode` is `packet.robot_mode`.

| Rule | Condition | State | `reason` |
|---|---|---|---|
| D1 | the dashboard link or the feedback link is not `up` | `NOT_IN_TCP_MODE` if the dashboard link's reason is `tcp_mode_closed` or `tcp_mode_reply`, else `DISCONNECTED` | the reason of the dashboard link if it is not up, else of the feedback link |
| D2 | `packet.robot_type` is not the model's | `WRONG_ROBOT` | — |
| D3 | `mode == 9` or `packet.error_status == 1` | `ERROR` | — |
| D4 | `external_latched` | `EXTERNAL_CONTROL` | `external_reason` |
| D5 | `mode == 3` | `POWERED_OFF` | — |
| D6 | `mode == 1` | `POWERING_ON` | — |
| D7 | `mode == 4` | `DISABLED` | — |
| D8 | `mode` not in 5, 6, 7, 10 | `EXTERNAL_CONTROL` | `mode_brake_open` (2), `mode_recording` (8), `mode_jog` (11), else `mode_unknown` |
| D9 | the Stop latch is set | `STOP_LATCHED` | the latch's cause |
| D10 | `mode == 6` or (M6) `packet.drag_status == 1` | `DRAG` if `drag_ours`, else `EXTERNAL_CONTROL` | — / `drag_started_elsewhere` |
| D11 | `mode == 10`, or `session_enabled` and `packet.run_queued_cmd == 0` | `PAUSED` | — |
| D12 | not `session_enabled` | `ENABLED_UNCLAIMED` if `mode == 5`, or `drag_settle` holds (below), or the mode is a lingering 7 of our own disable (below), else `EXTERNAL_CONTROL` | — / `moved_elsewhere` |
| D13 | a stream is active | `STREAMING` | — |
| D14 | a queue move is active | `QUEUE_MOVE` | — |
| D15 | `mode == 5` | `ENABLED_IDLE` | — |
| D16 | `mode == 7` (no stream) | `ENABLED_IDLE` while the settle window of section 6.2 is open (after a stream of ours, or after drag mode of ours) or for a lingering 7 of our own disable (below), else `EXTERNAL_CONTROL` | — / `moved_elsewhere` |

**A lingering 7 of our own disable** (BOARD.md ruling 93, F15): the controller's mode can still read 7 ("running") for a moment after the server has asked it to disable. It counts as ours when `mode == 7`, a disable of this server (the operator's, the idle timer's or the shutdown's) is pending, and either the settle window of a stream of ours is still open or the arm is at rest by measurement on fresh feedback (`core.md` 4.3). The state is then `ENABLED_UNCLAIMED` (D12) or `ENABLED_IDLE` (D16), and later `DISABLED`; no `external_control` state is derived, published or logged for it. A moving arm outside the settle window is still `EXTERNAL_CONTROL` (`moved_elsewhere`).

**`drag_settle`** (BOARD.md rulings 121(a) and 124(c)) is an input of the derivation: it is true
while the settle window that the end of OUR drag mode opened (section 6.2) is still running. The
server ends drag mode by its own rule also after the session was reset (nobody in control, a link
that dropped and returned: `gripper.md` 11.3), and the state is then not a session of ours: D12
applies, not D16, and D16's settle clause would not be reached. While the arm is still coming to
rest after our own `StopDrag()`, D12 therefore gives `ENABLED_UNCLAIMED`, never
`EXTERNAL_CONTROL` (`moved_elsewhere`): the arm's own settling after our drag mode is not
external control (ruling 59 in spirit). The clause covers only a window opened by the end of drag
mode of ours and only while its time runs; while drag mode is ours the window is held open, so
that the packet that first shows drag mode off is not taken for external motion (ruling 121(b)).
The window is supervised also when motion is unavailable (a refused calibration).

Notes: the state does not change merely because feedback is momentarily not fresh; after 0.25 s of
silence the link goes down and D1 applies. `mode` and `enable_status` disagreeing is counted in
health and decides nothing here; the readiness gate (M5) requires both.

### 7.3 Commands and the states that allow them

Admission of a command, in this order; the first failure is the refusal code:

1. capability implemented, else `not_implemented`;
2. capability granted, else `phase_locked`;
3. an operation is pending, else continue: `busy` (not applied to rows marked †);
4. the table: `Y` allowed, `g` allowed if the row's guard holds (else the guard's code),
   `-` refused with `state_refused`.

The control lock and tokens are checked by the session layer before admission (`session.md`).
A command carries its **origin**: `operator`, `idle_timer`, `shutdown`, or `server` for a command
the server built itself. Only a `server` command may carry a `cause` (for `stop`) and only a
`server` or `shutdown` command a `reason` (for `drag_stop`); the core ignores either from any
other origin (BOARD.md ruling 114(b)).

| Command | Ph | Capability | DISC | NTCP | WRONG | ERR | EXT | POFF | PON | DIS | EUNC | IDLE | STRM | QMOV | DRAG | PAUS | LATCH | Guard |
|---|---:|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| `refresh_alarms` † | 1 | monitor | g | - | g | g | g | g | g | g | g | g | g | g | g | g | g | G1 |
| `stop` † | 2 | none; has an effect only with `power` (below) | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | — |
| `clear_stop` | 2 | power | - | - | g | g | g | g | g | g | - | - | - | - | - | - | g | G2 |
| `power_on` | 2 | power | - | - | - | - | - | Y | - | - | - | - | - | - | - | - | - | — |
| `enable` | 2 | power | - | - | - | - | - | - | - | g | g | - | - | - | - | g | g | G3 |
| `disable` | 2 | power | - | - | - | g | g | - | - | - | Y | Y | - | - | - | Y | g | G4 |
| `auto_disable` | 2 | power | - | - | - | - | - | - | - | - | Y | Y | - | - | - | - | g | G4 |
| `clear_error` | 2 | power | - | - | - | Y | - | - | - | - | - | - | - | - | - | - | - | — |
| `set_speed` † | 2 | power | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | — |
| `acknowledge_external` † | 2 | power | g | g | g | g | g | g | g | g | g | g | g | g | g | g | g | G5 |
| `halt` † | 2 | power | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | — |
| `jog_start` | 3 | jog | - | - | - | - | - | - | - | - | - | g | - | - | - | - | - | G6 |
| `plan_step` | 3 | step | - | - | - | - | - | - | - | - | - | g | - | - | - | - | - | G7 |
| `run_plan` | 3 | step or goto | - | - | - | - | - | - | - | - | - | g | - | - | - | - | - | G6, G8 |
| `motion_heartbeat` † | 3 | none | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | — |
| `motion_stop` † | 3 | none | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | Y | — |
| `plan_goto` | 4 | goto | - | - | - | - | - | - | - | - | - | g | - | - | - | - | - | G7 |
| `save_point` † | 4 | points | - | - | - | g | g | g | - | g | g | g | - | - | g | g | g | G9 |
| `drag_start` | 4 | drag | - | - | - | - | - | - | - | - | - | g | - | - | - | - | - | G3, G12 |
| `drag_stop` | 4 | drag | - | - | - | - | - | - | - | - | - | - | - | - | Y | - | - | — |
| `gripper_connect` | 4 | gripper | - | - | - | - | - | - | - | g | g | - | - | - | - | - | - | G13 |
| `gripper_home` | 4 | gripper | - | - | - | - | - | - | - | g | g | g | - | - | g | g | - | G10, G3 |
| `gripper_move` | 4 | gripper | - | - | - | - | - | - | - | g | g | g | - | - | g | g | - | G10, G11 |
| `gripper_set_force` | 4 | gripper | - | - | - | - | - | - | - | g | g | g | - | - | g | g | - | G10 |

| Guard | Condition | Refusal code |
|---|---|---|
| G1 | the dashboard link is up | `dashboard_down` |
| G2 | the latch is set (`not_latched`); the stop sequence has reached `AT_REST`, no `ResetRobot()` of the current fault latch is still owed, no `STOP` job of the current latch is queued or claimed with its exchange not ended, the command of an operation that was in flight when the latch came has ended and a view that the robot sent after its end (section 4.3, `sent_after`) has been received (rulings 143(a) and 179(b)), a `StartDrag()` that the latch interrupted and that was written and not answered is at least 3.0 s old (rulings 145(a) and 146), no `DisableRobot()` of the sequence is outstanding, no restart of the sequence is due or running, and the newest fresh view does not show drag mode on with the arm enabled while the dashboard has not given up for the latch (`stop_in_progress`; `motion.md` 12, rulings 114(a), 127, 134(b) and 137(i)); feedback fresh (`feedback_not_fresh`). The table after the guards says what ends each of these refusals | as shown |
| G3 | a valid confirmation token for exactly this action (`confirmation_void`); arm at rest and no stream (`not_at_rest`); under a latched Stop also: the stop sequence has reached `AT_REST`, no `DisableRobot()` of the sequence is outstanding and no restart is due (`stop_in_progress`; ruling 141(c): an Enable must not undo the disable rung) | as shown |
| G4 | in `ERR` and `EXT`: `enable_status == 1` (`state_refused`) and at rest (`not_at_rest`); in `LATCH`: the stop sequence has reached `AT_REST` (`stop_in_progress`); in every state: no `DisableRobot()` of the sequence is outstanding (`stop_in_progress`; rulings 127 and 141(d)) | as shown |
| G5 | `external_latched` | `not_external` |
| G6 | joint limits configured (`limits_not_configured`); readiness gate passes (`not_ready`); the command is not late (`late`) | as shown |
| G7 | joint limits configured; feedback fresh; at rest | `limits_not_configured`, `feedback_not_fresh`, `not_at_rest` |
| G8 | a valid plan token (`plan_void`) | as shown |
| G9 | feedback fresh; at rest | `feedback_not_fresh`, `not_at_rest` |
| G10 | an end effector is configured and its last transaction succeeded | `no_end_effector`, `end_effector_down` |
| G11 | the gripper is homed | `not_homed` |
| G12 | joint limits configured (M6) | `limits_not_configured` |
| G13 | an end effector is configured (M6) | `no_end_effector` |

**`stop` is accepted, never refused, on every robot** (BOARD.md ruling 167(a); its capability
column reads "none" because its admission names no capability, so steps 1 and 2 never refuse
it; it is marked †, and the shutdown flag never refuses it, below). What an accepted `stop` does depends on the robot's
`power` capability (section 3.1):

| The robot's `power` | An accepted `stop` |
|---|---|
| available | does what section 7.4 says: the latch is set and the Stop sequence runs (`motion.md` 12) |
| not available (not implemented, or not unlocked) | **has no effect**: no latch, no Stop sequence, no `STOP` job, no `stop` event, nothing sent to the robot; the state and its message are unchanged. A `cause` it carries is ignored (none can arise: the take-over's and the shutdown's halt and the drag rules exist only with `power`) |

`power_on` has no guard in the table, and one refusal after it: under a latched Stop it is
refused `stop_in_progress` on the same three conditions as `enable` in G3 (BOARD.md rulings
141(c) and 142(c)). (This paragraph stood inside the guard table and cut it in two; it is moved
here, unchanged.)

**Enable under a latched Stop** (BOARD.md rulings 141(c) and 142(a)). While the Stop sequence is
in progress an Enable could undo its disable rung (measured before the rule: accepted 20 ms after
the rung's `DisableRobot()`, the arm enabled again 1.5 s later), so `enable` and `power_on` are
refused `stop_in_progress` until the sequence has reached `AT_REST`, no `DisableRobot()` of the
sequence is outstanding and no restart is due. **At rest under the latch Enable stays allowed**,
also when the sequence has just disabled the arm (the `g` of the table's `LATCH` and `DIS`
columns; section 7.4: Stop does not disable an arm at rest, and an operator may enable under the
latch): no motion is possible until Clear Stop.

**Other refusals after the table.** `enable` and `power_on` answer `busy`, with
`details.operation` `gripper_connect` and the words "The gripper is connecting. Try again when it
has finished.", while a Connect gripper is in progress: an exchange of the open procedure that
times out drops the dashboard link, and that would cost the enabled session (BOARD.md rulings
130(b) and 134(f)). And every command except `stop`, `motion_stop` and the commands the shutdown
sequence itself submits (origins `shutdown` and `server`) is refused `shutting_down` once the
shutdown has told the unit so: the unit decides it under the state lock that admits a command,
so that after that call has returned no operator command can be admitted (`session.md` 10.1;
BOARD.md rulings 129(a), 133(b) and 137(f)). A command that only stops is never refused by that
flag; a `motion_heartbeat` may be, and the motion then ends as a lost heartbeat, which is a
planned stop.

**What refuses Clear Stop, and what ends each refusal** (guard G2; BOARD.md rulings 143(a), 144,
145(a) and 146). Every refusal below answers `stop_in_progress` unless the row says otherwise.
None can last for ever: the last column is why.

| # | Clear Stop is refused while | Ruling | What ends it | Longest |
|---:|---|---|---|---|
| 1 | the Stop latch is not set (`not_latched`) | M4 | — | — |
| 2 | the sequence has not reached `AT_REST` | M4 | fresh feedback shows the arm motionless; else the rungs, and after the last the E-stop instruction stands until the arm is at rest (`motion.md` 12). A drag flag that still reads 1 counts against "motionless" only on an arm that reads enabled (ruling 141(b)) | until the arm is at rest |
| 3 | a `ResetRobot()` of the current fault latch is still owed | 114(a) | its exchange ends: a reply, its reply timeout, or its one re-write after a close ended or was closed too; or it ends as not allowed (ruling 141(e)) | 2.0 s after it could be written |
| 4 | a `STOP` job of the current latch is queued | 143(a) | it is claimed (the claim does not look at the phase), or dropped (its latch gone; a main reconnect at rest; going back at rest). It stays queued only while both connections are down, and then row 9 refuses anyway | while no connection is up |
| 5 | a `STOP` job of the current latch is claimed and its exchange has not ended | 127(f) | the exchange ends in any way; the claim is released on every way out (section 4.4) | its reply timeout, 2.0 s (plus one tick period of fence for a reset) |
| 6 | the command of an operation that was in flight when the latch came (written, its exchange not ended; a command checked before the latch and written after it counts) has not ended; and after its end until one fresh view that the robot sent after that end (section 4.3, `sent_after`) has been received | 143(a), 144, 179, 181 | the exchange ends on every way out (a reply, its reply timeout, a close, never written); the view is the first packet whose controller time is more than 10 ms past the end: in ordinary conditions it is received within about 18 ms of the end (10 ms, one feedback period, the read; measured 10.7 to 18.3 ms); a delay seen as lag adds itself; a reconnect or a clock step empties the window, and its first packet counts from its receipt. Queries and gripper writes are not included: no Stop action follows them that an early Clear Stop could skip, and the latch number refuses every later write of their procedure (section 4.4) | a `PowerOn()` never answered: 15 s plus the reconnect |
| 7 | that command was a `StartDrag()` whose exchange ended in any way other than a reply (a close, a reply timeout, anything raised) after it had been written, and less than the drag-start operation's own confirmation time (3.0 s, the constant the operation uses, imported and not copied) has passed since it was written | 145(a), 146 | the time. A `StartDrag()` that was answered, or never written, holds nothing. The write time is taken in the state-lock section that lets the command be written; the hold is set in the exchange's `finally`, only when the worker's outcome is neither a reply nor "never written" | 3.0 s from the write |
| 8 | a `DisableRobot()` of the sequence is outstanding (the record below) | 127(g), 141(a) | the record ends (below) | 1.5 s after its last claim |
| 9 | feedback is not fresh (`feedback_not_fresh`); after 0.1 to 0.25 s of silence the feedback link is declared down, the state is `DISCONNECTED` and the table answers `state_refused` (ruling 143) | M4 | fresh feedback | while the link is down |
| 10 | the newest fresh view shows drag mode on with the arm enabled, on a robot with the `drag` grant, whatever the state of the latch's `StopDrag()`, and the dashboard has not given up for the latch | 137(i) | drag mode ends; the arm reads disabled; or the give-up after the third restart (`motion.md` 12). It cannot refuse for ever: stale feedback is row 9's own refusal (ruling 140) | three restarts of the sequence |
| 11 | a restart of the sequence is due or running | 134(b), 137(b) | the restart comes to rest (row 2) | as row 2 |

Why rows 6 and 7 exist: a `StartDrag()` already on its way when Stop is latched can take effect
after the latch's own `StopDrag()` (ruling 143(a): Clear Stop was accepted 3 to 15 ms after the
latch, and half a second later the arm was in drag mode with no latch set), and one whose
exchange ended WITHOUT an answer can still be carried out by the controller afterwards (ruling
145(a): its connection closed 50 ms after the latch, the command carried out at 0.50 s). With
row 7 a drag mode that comes on in those 3.0 s comes on under the latch, where row 10 and the
restart deal with it; one that still comes on later is drag mode not ours (`gripper.md` 11:
external control, and the page says to press Stop). Only `StartDrag()` is held this way: it is
the one command whose late effect leaves the arm compliant; a late `EnableRobot()` or `PowerOn()`
leaves an arm that holds. With nothing in flight Clear Stop is accepted as before, one supervisor
cycle after rest (measured 19 to 23 ms after the latch), with no added delay. As first built
row 6 ended with the first view RECEIVED after the end (ruling 179): a packet sampled before the
command took effect and received just after its reply ended it, and Clear Stop was accepted 2.2
ms after the `StartDrag()` exchange ended with the arm in drag mode (once in a serial pass; on
the fake robot with feedback delayed by one period or more, in every run). `EFFECT_ALLOWANCE_MS`
(8 ms) allows for a controller that shows the drag flag up to one cycle after answering; F21
measures the real delay, and beyond the allowance the window that remains is the excess.

**An outstanding `DisableRobot()` of the Stop sequence (BOARD.md rulings 127(g), 141(a), 141(d)
and 142(c)).** The core does not send a second `DisableRobot()` while its own first one is on its
way or has not had time to show its effect. It knows from one record, kept under the state lock.

| The record | |
|---|---|
| Is set | when a disable rung of the current latch issues its `DisableRobot()` (the `STOP` job is queued). **A rung whose job merges into one already pending keeps the existing record** and does not replace it (ruling 141(a)) |
| Holds | the latch number and, once a job of it has been claimed, the times of its first and its last claim |
| Ends, with a claim | at the first of: a fresh view that the robot sent after the first claim (section 4.3, `sent_after`) shows `enable_status == 0`; `STOP_DISABLE_TIMEOUT_S` (1.5 s) has passed since the last claim |
| Ends, without a claim | **a record with no claim exists only while a `DisableRobot()` of its latch is queued or claimed**: when the last such job is dropped, whatever its write count (never written, or written once on a connection that then closed), the record ends. The code has two places that end it so; they are two copies of one rule and both stay (ruling 145(b)) |
| Ends, always | when its latch is cleared or replaced |
| Is read by | `disable` and `auto_disable` **in every state**, not only under the latch (ruling 141(d): an operator's Disable in `ERROR` or `EXTERNAL_CONTROL` sent a second one inside the 1.5 s); `clear_stop` (G2); `enable` and `power_on` under the latch (G3) |

Invariant: while the record is outstanding, `disable`, `auto_disable` (the idle timer's and the
shutdown's) and `clear_stop` are refused with `stop_in_progress`, and the refusal ends: at the
latest 1.5 s after the last claim, or when no `DisableRobot()` of the latch is queued or claimed
any more. Before ruling 141(a) the record was replaced on every disable rung, also when the new
job merged into an older one that had been written once; when that older job was dropped at a
reconnect at rest, the new record, which had no claim time, never ended, and Clear Stop, Disable,
the idle timer and shutdown step 4 were refused for ever (measured: 160 refusals of 160 over
8 s). The idle timer and shutdown step 4 try again
(`session.md` 9 and 10.1). A second `DisableRobot()` for one latch can therefore reach the
controller in three cases only, all allowed (the command is idempotent and asks for less, never
more): the one re-write after a `closed` exchange (section 4.4); a `disable` or `auto_disable`
accepted after the 1.5 s while the arm still reads enabled; and the disable rung of a Stop
sequence that was started again because drag mode came on under the latch (`motion.md` 12,
BOARD.md ruling 134(b)). An operator's Disable that was already under way when Stop was latched
is not counted: its own `DisableRobot()` and the sequence's are two commands of two requests.

After the table and the guards, three admissions add a refusal of their own, as `jog_start` does
with `at_limit`: `drag_start` answers `at_limit` (with the joint) when a joint is outside its soft
range (`gripper.md` 11.1); the `gripper_*` commands answer `busy` while a home or a connect is in
progress (`gripper.md` 3 and 7); `plan_goto` answers `invalid_request` for malformed parameters.
The motion-starting commands and the `gripper_*` commands, `gripper_connect` included, are refused
`state_refused` while the Stop latch is set, in every state, checked after the table and before
the guards (BOARD.md, rulings on M2).

`gripper_connect` is the twenty-fourth command (BOARD.md ruling 117(a)). It is allowed only in
`DISABLED` and `ENABLED_UNCLAIMED`: an exchange with a gripper that does not answer may cost the
dashboard link, and in these two states that costs no enabled session.

`motion_heartbeat` and `motion_stop` are always accepted and have an effect only if they name the
active motion. `auto_disable` is the same command as `disable` with origin `idle_timer` or
`shutdown`; it is refused from every state `PLAN.md` item 20 excludes.

### 7.4 What an accepted command does

An **operation** is the server's record of a command whose result must be confirmed from feedback.
At most one is pending per robot. It ends as `succeeded` when its confirmation is seen, or `failed`
at its timeout, when the link is lost, or when a reply is a rejection. Timeouts are *provisional*.

| Command | At acceptance | Confirmed when | State afterwards | Timeout |
|---|---|---|---|---:|
| `refresh_alarms` | queue `GetErrorID()` (`QUERY`) | — (no operation) | unchanged | — |
| `stop` | on a robot without `power` available: nothing (section 7.3; BOARD.md ruling 167). Otherwise: set the latch, cause `operator`; planned stop of any stream; `StopDrag()` if drag mode of ours is on, or (M6) the newest view shows `drag_status == 1` and `drag` is granted; start the escalation of `PLAN.md` item 12. A `cause` in its parameters is read only when the command's origin is `server` (BOARD.md ruling 114(b)): `halt_failed` (a take-over's halt or the shutdown's halt that did not stop the arm; rulings 105 and 108) makes the latch a fault latch with that cause, so the stream is aborted and `ResetRobot()` is sent at once (`motion.md` 12); `drag_stop_failed` (M6, the shutdown's `drag_stop` that did not end drag mode) latches at the planned-stop rung. The REST Stop never carries a cause | arm at rest | `STOP_LATCHED` if enabled; any other state keeps its name with the latch set | per rung |
| `clear_stop` | clear the latch; `Continue()` if the queue is not running | — | by derivation (`ENABLED_IDLE`, `ENABLED_UNCLAIMED`, `PAUSED`, ...) | 2 s |
| `power_on` | `PowerOn()` | mode 4 | `POWERED_OFF` to `POWERING_ON` to `DISABLED` | 30 s |
| `enable` | `EnableRobot(mass, cx, cy, cz)`; then `Continue()` if the queue is not running | `enable_status == 1`, mode 5 and `run_queued_cmd == 1` for 0.2 s; then `session_enabled` becomes true and `speed_scaling` is recorded | `ENABLED_IDLE`, or `STOP_LATCHED` while the latch is set | 10 s |
| `disable`, `auto_disable` | session reset; `DisableRobot()` (a closed connection or timeout is not a failure, `protocol.md` 4.2) | `enable_status == 0` | `DISABLED` | 5 s |
| `clear_error` | `ClearError()`, then `GetErrorID()` | `error_status == 0` and mode not 9; if alarms remain the operation fails and lists them | by derivation; never `ENABLED_IDLE`, because entering `ERROR` reset the session | 3 s |
| `set_speed` | store the fraction (0.05–1.0) | — | unchanged | — |
| `acknowledge_external` | clear `external_latched` | — | by derivation | — |
| `halt` | planned stop of any stream; no latch | no stream active | `ENABLED_IDLE` | 3 s, then `stop` with cause `halt_failed` (issued by the server, `session.md` 5 and 10.1) |
| `jog_start`, `run_plan` | re-anchor the commanded position to the measured one; start the stream | — | `STREAMING`; back to `ENABLED_IDLE` when the motion has ended and the arm has settled | — |
| `plan_step`, `plan_goto` | start planning (`QUERY` jobs); nothing moves. `plan_goto` carries the point's fields, id and revision; the core never reads the points file | — | unchanged | — |
| `save_point` | return the admitted view's joints, pose, frame indices and frame definitions in the result's `data`; the caller writes the file (section 9) | — | unchanged | — |
| `drag_start` | `StartDrag()`; `drag_ours` becomes true | answered, and `drag_status == 1` | `DRAG` | 3 s; on failure `drag_ours` is false unless the newest view shows `drag_status == 1` (`gripper.md` 11.1) |
| `drag_stop` | `StopDrag()`; with origin `server` or `shutdown` its `reason` names the drag rule, whose notice is published | answered, and `drag_status == 0`; `drag_ours` becomes false; the settle window opens (section 6.2) | `ENABLED_IDLE`, or `ENABLED_UNCLAIMED` after a session reset | 3 s; on failure Stop is latched with cause `drag_stop_failed` |
| `gripper_connect` | the end-effector manager starts the open procedure: `ModbusCreate` and the first reads (no operation of this section; `gripper.md` 3). With `comms` already `ok` nothing is sent | `EndEffectorView.comms` `ok` or `failed`; `end_effector` events | unchanged | `CONNECT_TIMEOUT_S` (10 s), then `failed` with reason `connect_timeout` |
| `gripper_home`, `gripper_move`, `gripper_set_force` | the request is handed to the end-effector manager (no operation; `gripper.md` 7 and 8) | `end_effector` events | unchanged | per `gripper.md` 2 |

**Who clears a latch.** Only an accepted `clear_stop` clears a Stop latch: the operator's press of
Clear Stop, which needs `power` and the control lock (section 7.3, `session.md` 5); a server start
begins with no latch. **The server never clears a latch by itself.** The ruling on T2.7 had a
server whose robot had no `power` clear the latch on its own once the arm was at rest, because
nothing else could clear it before Phase 2; that rule is removed with the latch it cleared
(BOARD.md ruling 167(a)): a robot without `power` is never latched, and a robot with `power` has
Clear Stop. The self-clear published a `stop` event `cleared` with no client; no `stop` event
`cleared` is published but for an accepted `clear_stop`.

The server never retries an operation by itself. In particular a failed `enable` after
`clear_error` is reported and left to the operator, because a joint-limit alarm returns on every
enable (`PLAN.md` section 3).

The commands of `stop` and of its escalation are `STOP` jobs, carried as section 4.4 says
(BOARD.md ruling 127): a rung's command that was written and not answered within its reply
timeout is not written again, and the next rung does not wait for it when a second connection is
free. "Arm at rest" (the phase `AT_REST`) is a statement about the arm, from fresh feedback; an
unanswered command does not hold the phase back. What it holds back is `clear_stop`
(`stop_in_progress`, guard G2) until that command's exchange has ended, at most its reply
timeout later (2.0 s; 8.0 s for `EnableRobot(...)` and 15.0 s for `PowerOn()`, `protocol.md`
3.6). It does not hold `disable` or `auto_disable`: beyond the phase those wait
only for an outstanding `DisableRobot()` (section 7.3).

### 7.5 Automatic transitions

| Trigger | Effect |
|---|---|
| the dashboard or feedback link is lost | **session reset**; state by D1 |
| an alarm appears (D3 becomes true) | session reset; alarm fetch; state `ERROR` |
| a latched external-control observation (section 6.2) | planned stop of any stream; session reset; `external_latched` |
| the motion's heartbeat is lost, its button is released, or its control connection closes (M5) | planned stop, no latch; the motion is over and never resumes |
| a motion fault of any kind: tracking error, stalled arm, stale feedback during motion, a guard violation (including a step over the guard's bound), tool speed above 120 % of the cap, an error reply to `ServoJ`, a stalled loop, a planned stop that took too long, an arm that did not settle (M5) | the latch is set with that cause, as a fault latch: the stream is aborted and `ResetRobot()` is sent at once (`motion.md` 12) |
| a stream of ours ends because of an event around it: the dashboard link or the feedback link lost, an alarm or the E-stop, external control detected, a disable of the arm | the latch is set as a fault latch with the event's name as cause (`dashboard_down`, `stale_feedback`, `alarm`, `gate_failed`, `motion.md` 6) |
| the core's record of a running motion and the motion loop disagree (two supervisor cycles) | the motion is ended with fault `internal`; the latch is set as a fault latch with cause `internal`; an `error` notice `motion_state_mismatch` (`motion.md` 12) |
| the motion thread wrote nothing for longer than its limit while a stream is active (`motion.md` 12, ruling 114(e)) | the motion is ended with fault `loop_stalled`; the latch is set as a fault latch |
| a drag rule applies (M6, `gripper.md` 11.3) | rule 1: the latch is set with cause `drag_speed`, at the planned-stop rung; rules 2 to 4: `drag_stop` is submitted with origin `server` |
| a `drag_stop` operation fails (M6) | the latch is set with cause `drag_stop_failed`, at the planned-stop rung |
| the idle timer expires (`session.md` 9) | `auto_disable` is submitted; refused `stop_in_progress` while a `DisableRobot()` of the Stop sequence is outstanding (section 7.3, BOARD.md ruling 127), and submitted again in a later cycle while its condition holds |

**Session reset** means, atomically under the state lock: `session_enabled` false;
`session_epoch` plus one (which voids every confirmation and plan token of the robot); the
pending operation fails with `link_lost` or `alarm` unless it is `disable`; any motion is over and
the motion loop sends nothing more; every plan is forgotten. The Stop latch and `external_latched`
survive a session reset. Two things changed with M6 (decisions, `gripper.md` 3 and 11.1):
**`drag_ours` survives** a session reset (it ends when feedback shows drag mode off, or at an
alarm), so that drag mode this server started is still this server's to end; and **the end
effector's Modbus master is forgotten only when the dashboard link was lost**, not at a session
reset with that link still up. After a lost link the server makes no new master by itself: the
operator presses Connect gripper again (`gripper.md` 3).

### 7.6 Messages

`RobotSnapshot.message` is the link message of section 4.2 in `DISCONNECTED` and
`NOT_IN_TCP_MODE`, the texts of section 6 in `WRONG_ROBOT` and `EXTERNAL_CONTROL`, and otherwise:

| State | Message |
|---|---|
| `ERROR` | "The robot has {n} alarm(s). See the alarm list." |
| `EXTERNAL_CONTROL` (derived) | "Something other than this dashboard is controlling the robot (robot mode: {mode name}). The dashboard is read-only." |
| `EXTERNAL_CONTROL` (derived, reason `drag_started_elsewhere`; M6) | on a robot where Stop sends `StopDrag()` (below): "The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off." On every other robot: "The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot." |
| `POWERED_OFF` | "The arm is powered off." |
| `POWERING_ON` | "The arm is starting up. This takes about 10 seconds." |
| `DISABLED` | "The arm is disabled; its brakes are on." |
| `ENABLED_UNCLAIMED` | "The arm is enabled, but not by this dashboard session. Press Enable before moving it." |
| `ENABLED_IDLE` | "Ready." |
| `STREAMING` | "Moving." |
| `QUEUE_MOVE` | "Running a queued move." |
| `DRAG` | "Drag mode: the arm can be moved by hand." |
| `PAUSED` | "The robot's command queue is paused. Press Enable to resume it." |
| `STOP_LATCHED` | "Stopped. Press Clear Stop to allow motion again." |

**Drag mode started elsewhere** (BOARD.md ruling 167(c)). The message tells the operator to press
Stop only where Stop would end drag mode: where the Stop sequence sends `StopDrag()` for drag mode
that is not ours, that is, where the robot's `power` and `drag` capabilities are both implemented
and unlocked (section 3.1, the `drag` row of the table of the grant; `motion.md` 12; `gripper.md`
11.4). Everywhere else (no phase passed, "Phase 0 passed", "Phase 1 passed", "Phase 2 passed", or
a build that does not implement `drag`) the second sentence is "Turn drag mode off at the robot."
That is one sentence, and this table is its one place: the page's alert `drag-foreign` shows the
same two sentences by the same rule (`ui.md` 6.6), and no other document gives either wording.
The ruling's own gloss names the condition "the `drag` capability available"; availability also
needs the joint limits configured (section 3.1), and without them Stop still sends `StopDrag()`
(the grant decides it, not the limits), so the condition here is the grant, the one under which
the instruction is true.

No message calls the software Stop a safety function.

## 8. Events [M2]

The event bus is one bounded, thread-safe ring of the last 5000 events for the whole server.
`publish` assigns the next `seq` (from 1 at server start, no gaps) and appends; it is cheap enough
for control threads (an append under a lock, no formatting beyond the message). Consumers poll
`since(after_seq)`, which returns the later events in order and whether the requested start has
already left the ring.

An event has: `seq`, `t_ns`, `utc`, `robot_id` (or none), `level` (`info`, `warning`, `error`),
`kind`, `message` (plain ASCII words) and `data` (an immutable mapping of plain values). The kinds
and their `data` fields are the API's `Event` union (`api.md` section 7); the core publishes
exactly those. M2 publishes `server`, `link`, `state`, `alarms`, `exchange`, `recording`,
`diagnostics`, `selftest` and `notice`.

## 9. Storage [M2]

Everything the server writes lives under the data directory, except `config.yaml`.

```
data/
  state/phase-lock.json      session.md 8          state/server.json, state/server.lock   session.md 3
  state/motion-calibration/  motion.md 16          state/motion-records/                  motion.md 18
  state/end-effector/        gripper.md 5 (M6)     reset-check/                           tools.md 9
  points.json                M6 (real robots)      sim/points.json                        M6 (simulated robots)
  recordings/<robot id>/     section 10            logs/                                  section 11
  diagnostics/               section 12            selftest/                              section 13
  ui/                        tools.md 7            backups/<kind>/                        this section
```

**Points (M6).** A saved point is written by the web layer's worker threads through
`backend/core/points.py`, never by a thread of the core. Real robots' points are in
`data/points.json`, simulated robots' in `data/sim/points.json`, and a point belongs to a robot id
at a host (`docs/tasks/M6-phase4-points-gripper.md` section 4): a position taught on the simulator
is never offered for the real arm. The end effector's direction confirmation
(`state/end-effector/`) is the one file a core thread writes besides the motion records; it is
written by the end-effector thread, which is not a control thread.

**Atomic write.** Write the new content to a temporary file in the same directory, flush,
`os.fsync`, then `os.replace` onto the final name. On Windows `os.replace` is retried up to five
times, 50 ms apart, if the target is briefly held by another program; then `StorageError`. A
half-written file never appears under the final name.

**Backup.** Files written with a backup (`config.yaml`, both `points.json`, `phase-lock.json`,
the motion calibration) are
first copied to `data/backups/<kind>/<file name>.<YYYYMMDD>T<HHMMSS>Z.bak`; the ten newest per kind
are kept.

**Format version.** Every stored JSON or YAML document has an integer `format_version` (for the
config, `config_version`) at its top level.

| On reading | Behaviour |
|---|---|
| version equals the current one | use it |
| version is lower | migrate in memory through the registered steps (none exist yet), keep the file until the next write |
| version is higher | refuse: `StorageError` "{file} was written by a newer version of this software."; the file is never overwritten |
| file missing | the kind's empty value |
| file unreadable or not valid | rename it to `<name>.corrupt-<time>`; load the newest backup that is valid and publish a `notice` warning naming it; if none, use the empty value and warn. The phase lock is the exception: it fails closed (`session.md` 8) |

Storage calls are made only from worker threads of the web layer or from tools, never from a
control thread and never on the event loop.

**Three exceptions to the table, ruled for Phase 4.**

- **A points file written by a newer version does not stop the server** (BOARD.md rulings 129(e),
  132(a) and 133(b); before the ruling the `StorageError` of the table ended the start). The
  store's constructor raises `PointsFileUnavailable` (a `StorageError` with the path and the
  reason) before anything is touched. The server starts; `points` and `goto` are unavailable on
  every robot that uses that file, with the capability reason `points_file_unavailable` (section
  3.1); every changing route of the points and the list of points itself answer `storage_error`
  (an empty list would be a false statement); an `error` notice `points_file_unavailable` names
  the file; and the file is never renamed, rewritten or read further. Monitoring, power, jog and
  Stop are unaffected.
- **Readers of the points store take no lock** (BOARD.md rulings 129(b) and 132(a)). The entries
  are an immutable snapshot that is replaced after a successful write; writers are serialised by a
  lock of their own. No route or socket handler on the event loop may wait for a lock that is held
  across file I/O: a write of the points file once held up the event loop, and `POST /stop` with
  it (measured 328 ms late; the longest `list()` beside a write held open for 0.4 s went from
  1.55 s to 127 microseconds).
- **The end effector's direction confirmation is never renamed on reading** (BOARD.md ruling
  120(a); `gripper.md` 5). A file that cannot be read, or that a newer version wrote, counts as no
  confirmation. Only when a passed home is about to store a new one is the old file set aside
  (`<name>.newer-<UTC>` or `<name>.corrupt-<UTC>`) with a `warning` notice
  `end_effector_confirmation_set_aside`.

**Point names** (BOARD.md rulings 124(d), 128(b) and 129(g)). The store trims the blanks around a
name, normalises it to NFC, and judges the result: empty (`empty`), longer than 40 characters
(`too_long`: the length is counted after trimming; the request model bounds the raw name at 200
characters), a control character or a format character (Unicode category Cf) in it
(`control_character`), or `taken`, which compares the normalised, case-folded names. A stored
name that is not NFC is kept by a re-teach and replaced by a rename.

## 10. Telemetry recording [M2]

One recording at a time per robot. Starting needs the `record` capability and nothing else: it
works in every robot state, and rows are written whenever packets arrive.

- **Files:** `data/recordings/<robot id>/rec-<YYYYMMDD>T<HHMMSS>Z-<robot id>[-<label>].csv` and,
  beside it, the same name with `.meta.json`. The label is optional, `[A-Za-z0-9_-]{1,32}`.
- **Hand-over:** the feedback reader calls `offer(view)` for every valid packet. `offer` puts the
  reference on a bounded queue of 2500 (20 s) without blocking; if the queue is full the row is
  dropped and `dropped_rows` is counted. Nothing else happens on the reader thread.
- **Writer thread:** takes rows from the queue, formats and writes them, flushes once a second, and
  every 5 s checks the duration and the free disk space. It stops the recording by itself with
  `stop_reason` `max_duration`, `disk_low` or `error`.
- While rows are being dropped, one `recording` event of level `warning` is published per second.
- **Shutdown** stops the recording with `stop_reason` `shutdown`. At start-up, any `.meta.json`
  still saying `recording` is rewritten as `interrupted` with `rows` null.

### 10.1 CSV, format version 1

ASCII, comma-separated, `\n` line ends, one header row, no quoting, no comment lines. One row per
valid packet, in arrival order. A gap in `packet_seq` is exactly the rows that were dropped.

| Columns | Name | Unit | Format |
|---|---|---|---|
| 1 | `packet_seq` | count | integer |
| 2 | `host_time_s` | s since the first row, from `t_rx_ns` | `.6f` |
| 3 | `controller_time_ms` | the packet's `timestamp_ms` | integer |
| 4 | `lag_ms` | ms | `.1f` |
| 5 | `robot_mode` | — | integer |
| 6–11 | `q_actual_deg_j1` … `_j6` | deg | `.4f` |
| 12–17 | `q_target_deg_j1` … `_j6` | deg | `.4f` |
| 18–23 | `qd_actual_deg_s_j1` … `_j6` | deg/s | `.4f` |
| 24–29 | `i_actual_j1` … `_j6` | not stated by the vendor | `.4f` |
| 30–35 | `m_actual_j1` … `_j6` | not stated by the vendor | `.4f` |
| 36–41 | `tcp_x_mm`, `tcp_y_mm`, `tcp_z_mm`, `tcp_rx_deg`, `tcp_ry_deg`, `tcp_rz_deg` | mm, deg | `.4f` |
| 42–47 | `temperature_c_j1` … `_j6` | deg C (assumed) | `.2f` |
| 48 | `speed_scaling_percent` | % | `.1f` |
| 49–53 | `enable_status`, `error_status`, `drag_status`, `running_status`, `run_queued_cmd` | 0 or 1 | integer |
| 54 | `brake_status` | bit mask | integer |
| 55, 56 | `digital_inputs`, `digital_outputs` | bit mask | 16 hexadecimal digits, lower case |

Both timestamps of `PLAN.md` item 27 are columns 2 and 3. A row is about 390 bytes, so ten minutes
is about 30 MB (`PLAN.md` estimated 15 MB for fewer columns).

### 10.2 `.meta.json`, format version 1

Written atomically at the start and again at the end.

```json
{"format_version": 1, "kind": "cr3-dashboard recording", "csv_format_version": 1,
 "name": "rec-20261117T181500Z-cr3.csv", "robot_id": "cr3", "model": "CR3", "label": null,
 "server_version": "0.1.0", "started_utc": "2026-11-17T18:15:00Z", "stopped_utc": null,
 "status": "recording", "stop_reason": null,
 "rows": null, "dropped_rows": 0, "first_packet_seq": null, "last_packet_seq": null,
 "columns": [{"name": "packet_seq", "unit": "count"}, {"name": "host_time_s", "unit": "s"}]}
```

`status` is `recording`, `complete` or `interrupted`. `stop_reason` is `operator`, `max_duration`,
`disk_low`, `shutdown` or `error`. `columns` lists all 56 in order; the unit of the vendor's
unstated ones is `"unspecified"`.

## 11. Logs [M2]

- **File:** `data/logs/server.jsonl`, one JSON object per line, ASCII (`ensure_ascii`), rotated at
  10 MB with five older files kept (`server.jsonl.1` … `.5`). Level `DEBUG` for `cr3.*`, `INFO` for
  everything else.
- **Console:** `HH:MM:SS LEVEL logger: message`, at `server.console_log_level`, ASCII with other
  characters replaced by `?`.
- **Threads:** loggers hand records to a queue; one listener thread formats and writes. The queue
  handler does not format on the calling thread. Control threads log only on events, never per
  packet.
- **Line fields:** `ts` (UTC, ISO 8601 with milliseconds and `Z`), `t_ns` (`perf_counter_ns` minus
  its value at server start), `level`, `logger`, `thread`, `msg`, and when given in `extra=`:
  `robot_id` and `data` (an object).
- **Every command and reply:** each `ExchangeRecord` is logged by `cr3.core.exchange` at `DEBUG`
  with `data` holding `port`, `connection`, `seq`, `origin`, `command`, `outcome`, `reply`,
  `stale`, `error_id`, `echo`, `duration_ms`. Polls are logged too. (Motion-port sends are covered
  by `motion.md`.)
- **Every event** of section 8 is logged by `cr3.core.event` at its own level.
- `uvicorn` loggers go to the same handlers; the access log is off.

## 12. Diagnostics export [M2]

One zip per export, for the whole server, written to
`data/diagnostics/dashboard-<YYYYMMDD>T<HHMMSS>Z.zip` exactly as the preflight writes its own
(temporary name, `os.replace`, `ZIP_DEFLATED`). It is built on a worker thread. Its members are
made one row at a time from references copied under the rings' lock (`diagnostics_rows`), and
every row is written and dropped before the next is made. The logs and the motion records are read
a line at a time, and a log line without `client_id` is copied unchanged. Each member is
collected independently: a member that fails is listed in `manifest.json` under `errors` and its
traceback goes to `internal_error.txt`; the others are still written.

| Member | Content |
|---|---|
| `manifest.json` | `format_version` 1; `tool` `{"name": "cr3-dashboard server", "version"}`; `created_utc`; `instance_id`; `environment` `{"python", "platform", "interpreter"}` (`interpreter` is `{"switch_interval_s"}`, section 1); `git_commit` or null; `ui_build` (the served `build-info.json`) or null; `sim`; `note` (the operator's text or null); `robots` (ids); `members`; `errors` |
| `config.json` | the validated configuration as JSON, as in use (with simulator addresses if `--sim`) |
| `phase_lock.json` | the phase-lock file as read, or null |
| `events.jsonl` | every event in the ring, one `Event` (`api.md`) per line |
| `selftest.json` | the latest self-test result, or null |
| `logs/server.jsonl`, `logs/server.jsonl.1` | the current and the previous log file |
| `robots/<id>/descriptor.json` | the `RobotDescriptor` (`api.md`) |
| `robots/<id>/snapshot.json` | the `RobotState` (`api.md`), plus `packet`: every `FeedbackPacket` field by name, and `status_bytes_hex`: packet bytes 1008–1039 |
| `robots/<id>/exchanges.jsonl` | the exchange ring; the keys of the preflight's `transcript.jsonl` plus `origin` and `port` |
| `robots/<id>/state_history.jsonl` | the last 500 state changes: `t_ns`, `from`, `to`, `reason` |
| `robots/<id>/feedback_tail.bin` | the raw packet ring (up to 250 packets), concatenated, oldest first |
| `robots/<id>/feedback_tail.json` | `{"format_version": 1, "packets": [[packet_seq, t_rx_ns, lag_ms], ...]}` |
| `robots/<id>/health.json` | `HealthCounters`, link statuses, and the timing statistics of section 13.3 since server start |
| `robots/<id>/recordings.json` | the `.meta.json` of every recording (no data) |
| `robots/<id>/motion_tail.jsonl`, `motion_records.jsonl`, `motion_health.json`, `plans.jsonl` | `motion.md` 18 (M5) |
| `robots/<id>/reset-check/<file name>` | `tools.md` 9 (M5) |
| `robots/<id>/end_effector.json` | M6: the end-effector view, the master index, the stale indices, the failure counts and back-off, the stored direction confirmation, and the last 100 gripper exchanges with their durations in ms |
| `points.json` | M6: a copy of the points file in use (real or simulated), or null |
| `server/process.json` | M7: the server's own process figures (below) |
| `internal_error.txt` | only if a member failed |

**`server/process.json`** (M7, `docs/tasks/M7-hardening.md` section 12.2; BOARD.md ruling 149(b),
decision D3). A robot day's only channel is the diagnostics file, and without this member it
cannot show that the server's memory, threads or handles grew during the day. The server samples
its own process every 60 s on a thread of its own, `cr3-procstat`, which sleeps to an absolute
`perf_counter` deadline, is never a control thread (section 1) and does no work when a sample is
not due. One sample costs under 1 ms.

| | |
|---|---|
| Module | `backend/core/procstat.py`; the thread is started and stopped by the server's runtime (`backend/api/runtime.py`) |
| A sample holds | resident memory; the thread count; open handles (Windows) or open file descriptors (elsewhere); the collector's counts; the uptime |
| A figure the system cannot give | null, and one warning in the log, once |
| Kept | the last 1,440 samples (24 h) in a preallocated ring, which never grows |
| Written | into every diagnostics export as `server/process.json`, `format_version` 1, with at least one sample |
| Not done | nothing is published as an event, nothing is shown on the page, no route is added |

Soak run S1 compares these figures with its own sampler's from outside the process: within 5 %
(`testing.md` 8).

All `_ns` times are `perf_counter_ns` minus its value at server start. `feedback_tail.bin` decodes
with the M1 resynchroniser unchanged, so a real capture becomes a test fixture.

## 13. Timing self-test [M2]

It answers one question before any motion code runs on the PC: with the browser drawing plots and
the 3D view and a recording running, can this machine hold a 30 ms loop and fresh feedback?

### 13.1 The periodic ticker

`backend/control/ticker.py` holds the scheduler the motion loop will use in M5, so the self-test
measures the real thing. Tick *k* is due at `t0 + k * period` (`perf_counter_ns`). `wait_next()`
sleeps until the next due time and returns the tick number, the due time, the time it actually
woke and how many ticks were skipped. It never busy-waits (decision; revisit only if the PC fails
the test). If it wakes after later ticks are already due, those are **skipped**, never sent in a
burst: the next tick is the first whose due time is still ahead.

### 13.2 What a run does

A run lasts `duration_s` (default and gate value 60; 10–600). One runs at a time.

- **Tick probe:** one thread per robot ticks every 30 ms. Each tick reads the robot's snapshot,
  evaluates `is_fresh`, and formats six joint values with `format_number`.
- **Feedback probe:** the reader's statistics over the run. `publish_gap_max_ms` covers the run's
  own publications: from the newest plot sample when the run starts to the newest one at or before
  its end.
- **Recording:** if the robot has no active recording the run starts one labelled `selftest` and
  deletes it afterwards unless the run failed.
- **Web-layer probes**, measured by `backend/api` and handed to the run when it ends: event-loop
  delay (a task sleeping 20 ms and measuring how late it wakes); and for each control connection
  the arrival intervals and ages of `ping` messages, which browsers send every 100 ms during a run
  (`api.md` 6.3). These pings travel the path motion heartbeats will.
- **Collector:** pauses from the `gc.callbacks` hook.

### 13.3 Checks and verdict

| Check | Limit |
|---|---|
| `tick_late_fraction`: ticks that woke more than 5 ms after due | <= 0.001 |
| `tick_interval_max_ms` | <= 45.0 |
| `ticks_skipped` | 0 |
| `ticks_not_fresh`: ticks at which the snapshot was not fresh | 0 |
| `publish_gap_max_ms`: longest time between two publications from packets | <= 50.0 |
| `feedback_lag_p99_ms` | <= 20.0 |
| `backlog_events` | 0 |
| `event_loop_delay_max_ms` | <= 50.0 |
| `ping_interval_max_ms` | <= 250.0 |
| `ping_age_max_ms` | <= 150.0 |
| `recording_dropped_rows` | 0 |
| `gc_pause_max_ms` | <= 10.0 |

These limits are decisions, *provisional* until the first run on the bench PC; changing one is a
specification change, not a code change.

Conditions for a run that counts for the Phase 1 gate: `duration_s >= 60`; every robot's state is
not `DISCONNECTED` or `NOT_IN_TCP_MODE` throughout; at least one telemetry client subscribed to
plots throughout; at least one control connection sending pings throughout, whose page reported
its plots and 3D view visible (`api.md` 6.3, `selftest_report`); a recording active throughout.

| Verdict | When |
|---|---|
| `PASS` | every check within its limit and every condition met |
| `FAIL` | any check outside its limit |
| `INCOMPLETE` | checks within limits but a condition not met; the result names it |

The result (`SelfTestResult`, `api.md`) is written to `data/selftest/selftest-<time>.json`
(`format_version` 1), kept as the latest, announced by a `selftest` event and included in the
diagnostics zip. If the PC fails: first the control threads' priority is raised, then the core
moves to its own process (section 1). Neither is built until a failure is seen.
