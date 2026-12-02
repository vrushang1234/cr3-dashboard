# CR3 Dashboard — Project Brief

Brief for a control dashboard for a **Dobot CR3** cobot. Near-term goal: watch the robot live and control it manually from a browser. Later goal: let a learned policy drive the robot through the same safety-checked server.

**Status (2026-11-16):** design settled (section 7) and reviewed (section 10). Phases 0–4 are being built and tested against the simulator by an agent team (section 11). Nothing has run on the real robot yet; the task board is `docs/tasks/BOARD.md`.

## Working rules (from the user)

- Plan before building; confirm with the user before writing code.
- Phases 0–4 are built and tested against the simulator first (decision 36). On the real robot the phases are tested in order, and the server keeps each phase's capabilities locked until the previous phase has passed on that robot (the phase lock, section 4).
- Never send commands that enable, move, or change the robot (`EnableRobot`, `DisableRobot`, motion, `DO`, `SpeedFactor`, `ModbusCreate`, gripper writes, drag mode, etc.) without the user's explicit go-ahead. Read-only queries are fine.
- Commit and push to `main` per phase, on the user's word. For the build of Phases 0–4 that word was given in advance (decision 37): work is pushed when its tests pass, and a phase is tagged when its whole gate is green.
- **Everything in this repo is written from scratch** against the public vendor sources in section 9. A separate reference codebase is kept locally (git-ignored). It may be read to understand how the robot behaves, and for nothing else: no code, text or data files are copied or adapted from it, and nothing here imports, links to or depends on it.

**Evidence tags** used below:

- **verified** — measured by us on this robot (2026-11-16, from the laptop).
- **vendor** — stated in Dobot's public guide or SDK (section 9).
- **reported** — learned from prior work on this arm and not yet checked by us; the phase that checks it is named.
- **user** — stated by the user.

---

## 1. Scope

**Now (Phases 0–4):** live monitoring with plots, a 3D view and telemetry recording; enable/disable, clear errors, speed, Stop; jogging; saved points with joint and linear moves; drag-mode teaching; gripper.

**Done means** (user): after switching the robot to TCP/IP mode, DobotStudio Pro is not needed for day-to-day work. Enabling, moving, teaching points and operating the gripper all happen in the dashboard. Alarm recovery beyond Clear Errors is the stated exception (decision 21).

**Later (not designed in detail yet):** cameras, demonstration recording, policy execution, sequences, workspace box. The architecture keeps room for them: the motion loop takes its target from any source, and the control lock already tells clients apart.

## 2. Hardware and network

| Device | Address | Role |
|---|---|---|
| Windows bench PC | `192.168.5.10` | **Runs the backend and the browser.** Chosen because it has the GPU that policy inference will need later (user). Also has DobotStudio Pro. The user can install software for their own account but cannot change firewall rules, so inbound connections stay blocked. |
| Laptop (Fedora, `enp2s0`) | `192.168.5.100/24` | **Not in the runtime path.** Used for Claude Code sessions during robot testing (edit, push to GitHub). It can reach the robot directly and may run the code against it when needed, never at the same time as the PC. NetworkManager profile `Dobot`: static, `never-default` (internet stays on Wi-Fi), IPv6 off. |
| CR3 controller | `192.168.5.11` | MAC `00:0e:c6:94:17:a7`. Ping < 1 ms. |
| Development machine (Arch) | not on the robot network | Code is written and tested here against the simulator only. |

- Flat 192.168.5.0/24 link with no DHCP server (verified).
- **Open ports on the robot** (verified): 22 (controller SSH — do not touch), 29999 (dashboard), 30003 (motion), 30004 (8 ms feedback), 30005 (200 ms feedback). 30006 is a third, configurable feedback port (vendor).
- **Controller:** version 3.5.8, protocol V3 (reported; read the version in DobotStudio Pro at Phase 0). The V3 guide needs controller 3.5.1.19 or later, the split feedback ports need 3.5.2, and the optional `ServoJ` parameters need 3.5.5 (vendor).
- **End effector:** DH Robotics AG-105-145 electric gripper on the flange RS485, not on digital outputs. The user has seen it operate from DobotStudio Pro and from other software on this bench.
- **Surroundings** (user): the physical E-stop is within reach at the PC; the arm is on an open bench with nothing much inside its reach.

**Session procedure:** power the robot; in DobotStudio Pro switch the controller to TCP/IP secondary development mode, then close DobotStudio Pro (it is used for nothing else; reported: it holds a feedback connection, and competing readers cause resets); start the server on the PC; open `http://localhost:8000` on the PC.

## 3. Protocol facts

### Dashboard (29999)

- Request is `Name(params)` in ASCII; a message is complete at its closing bracket and names are not case-sensitive (vendor). Reply is `ErrorID,{values},Name(params);`, so replies are framed on `;` (vendor, verified):
  ```
  RobotMode()   -> 0,{4},RobotMode();
  GetErrorID()  -> 0,{[[],[],[],[],[],[],[]]},GetErrorID();
  GetAngle()    -> 0,{106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039},GetAngle();
  GetPose()     -> 0,{209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051},GetPose();
  ```
- ErrorID 0 means the command was accepted, not that it finished. Negative values: −1 failed, −10000 unknown command, −2xxxx parameter count, −3xxxx parameter type, −4xxxx parameter range (vendor). Effects are confirmed from the feedback stream, never from the reply.
- Commands are either **immediate** (run at once) or **queue** (run in order with motion) (vendor).
- **Not in TCP mode:** we saw the controller accept the connection and close it at once (verified). A reply of `-2,{not tcp mode or system is starting}` with the connection kept open is the other form (verified on the robot, 2026-12-02: Phase 1, check 3). The UI must explain both.
- `EnableRobot(load,centerX,centerY,centerZ)`: parameters optional (kg, mm). Call it once each time TCP mode is entered, even if the arm is already enabled. Calling it during motion stops the motion. With no parameters it enables without setting a load, and the controller keeps whatever was set in DobotStudio Pro (vendor).
- `ClearError()`: some alarms cannot be cleared until their cause is fixed, and `EnableRobot` is needed again before motion (vendor).
- `GetErrorID()`: one list for the controller and one per servo. Collision is −2 and SafeSkin is −3; other IDs are looked up in the vendor's `alarm_controller.json` and `alarm_servo.json` (vendor).
- `ResetRobot()` stops the robot and clears the queue. `Pause()` / `Continue()` pause and resume queued motion. `EmergencyStop()` powers the arm off and raises an alarm, so it is not our ordinary Stop (vendor).
- `PowerOn()` powers the arm on and takes about 10 seconds; nothing may be commanded until it has finished. After an emergency stop the order is clear the alarm, `PowerOn()`, then `EnableRobot()` (vendor).
- `SpeedFactor(ratio)` sets the global speed ratio, but **the next `EnableRobot` puts it back** to the value set in DobotStudio Pro. A queue move's real speed is its own ratio × the Playback setting in DobotStudio Pro × the global ratio, and the Playback setting cannot be read over TCP (vendor).
- `PositiveSolution(J1..J6,User,Tool)` and `InverseSolution(X,Y,Z,Rx,Ry,Rz,User,Tool,isJointNear,JointNear)` make the controller compute forward and inverse kinematics without moving anything (vendor).
- `StartDrag()` / `StopDrag()` enter and leave drag mode; neither works while in an error state. `SetCollideDrag(status)` forces drag mode on or off even then (vendor).
- The buttons on the arm's end do not work in TCP/IP mode (vendor).
- `DisableRobot()` can make the controller drop the 29999 connection without replying (reported; Phase 2: the one `DisableRobot()` sent on 2026-12-02 was answered normally after 1 ms, which does not disprove it). Treat an empty reply as unknown, reconnect, and confirm from feedback.
- `EnableRobot(...)` to a disabled arm is answered late: no reply within 2.0 s and the enable flag 3.8 s after the command; to an arm already enabled, after 1.2 s (verified on the robot, 2026-12-02). The reply is awaited 8.0 s.

### Motion (30003)

- `ServoJ(J1..J6,t,lookahead_time,gain)`: joint-space dynamic following, meant to be called every 30 ms (33 Hz). `t` 0.02–3600 s (default 0.1), `lookahead_time` 20–100 (default 50), `gain` 200–1000 (default 500). From controller 3.5.5 it **ignores the global speed ratio**. A large jump with a small `t` can fault a servo or shut the arm down, so the host must rate-limit targets. The guide's own example sends `t=0.1` every 30 ms (vendor).
- **`ServoJ` reply is disputed:** the guide lists no reply for it, while prior work on this arm read one (reported). The motion client must work either way; Phase 3 records which is true.
- `MoveJog(axisID,CoordType=n)` starts a continuous jog and `MoveJog()` stops it (vendor). Not used: it keeps moving until a stop arrives (decision 9).
- Queue moves: `JointMovJ` (joint target), `MovJ` (Cartesian target, joint path), `MovL(X,Y,Z,Rx,Ry,Rz,User=,Tool=,SpeedL=,AccL=)`, `RelMovLUser(dX,dY,dZ,dRx,dRy,dRz,User,SpeedL=,AccL=,Tool=)` and `RelMovLTool(dX,dY,dZ,dRx,dRy,dRz,Tool,SpeedL=,AccL=,User=)` (relative linear; the frame index is a required positional parameter), `RelJointMovJ` (vendor).
- Reported, to check in Phase 3:
  - `t=0.10`, `lookahead_time=50`, `gain=500` at a 30 ms period is smooth on this arm.
  - Ending a stream abruptly while the target leads the arm makes the arm ring. Stop by holding the last target and continuing to send until the arm settles.
  - Jog by integrating the commanded target. Offsetting from the measured position gives the wrong speed and coasts on release.
  - Motion is ignored unless the queue is running (`RunQueuedCmd` = 1); `Continue()` restarts it.

### Feedback (30004)

1440-byte little-endian packets every 8 ms (vendor, verified). Offsets are from the vendor layout; ✓ marks the ones we cross-checked against dashboard replies.

| Offset | Type | Field |
|---|---|---|
| 0 | uint16 | message size (1440) ✓ |
| 8 | uint64 | digital input bits |
| 16 | uint64 | digital output bits |
| 24 | uint64 | robot mode ✓ |
| 32 | uint64 | controller timestamp, Unix ms |
| 48 | uint64 | test value, always `0x0123456789ABCDEF` |
| 64 | double | speed scaling (%) ✓ |
| 192 | 6×double | target joint angles (deg) |
| 432 | 6×double | actual joint angles (deg) ✓ |
| 480 | 6×double | actual joint speeds |
| 528 | 6×double | actual joint currents |
| 624 | 6×double | actual TCP pose (mm, deg) ✓ |
| 864 | 6×double | motor temperatures |
| 1012, 1013 | 2×int8 | active user and tool frame index |
| 1014 | int8 | `RunQueuedCmd` (queue running) |
| 1025–1030 | 6×int8 | brake (one bit per joint), enable, drag, running, error, jog status |
| 1031 | int8 | robot type (3 = CR3, 113 = CR3V2) |
| 1120 | 6×double | actual joint torques |
| 1168 | 4×double | payload mass and centre of mass |
| 1200, 1248 | 2×6×double | definitions of the active user and tool frames |

An earlier version of this brief listed 1026–1030 as enable, brake, drag, running, error. The vendor layout above replaces it; Phase 0 prints the raw bytes with the arm disabled and enabled to confirm.

### Robot modes (vendor; 4 and 5 verified)

1 initialising · 2 brake open · 3 powered off · 4 disabled · 5 enabled, idle · 6 drag · 7 running · 8 trajectory recording · 9 error · 10 paused · 11 jogging

### Limits and alarms (reported)

- The controller's own joint soft limits are tighter than the datasheet: J4 tripped its positive limit at +178.42°, where the datasheet says ±360°. The user reads the configured limits in DobotStudio Pro before Phase 3 (decision 12).
- A joint-limit alarm comes back on every enable until the joint is physically moved off the limit, so clear-then-enable can loop forever.

### Gripper (vendor: DH Robotics AG-145 manual v2.1, section 9)

- Modbus RTU, slave 1, 115200 8N1 by default. It is reached through the controller with `ModbusCreate(127.0.0.1,60000,1,1)`, which is Dobot's own example for the local RS485 port, then `GetHoldRegs` / `SetHoldRegs` (1–4 registers per call) on 29999. `ModbusCreate` returns a master index 0–4 or ErrorID −1; at most five masters exist (vendor).
- "The gripper needs to be initialized before control." Initialising drives the jaws to the end of their travel.
- Registers: initialise `0x0100` (write 1, or `0xA5` for a full initialise; reads 1 while in progress); force `0x0101` (20–100 %); position `0x0103` (0–1000 ‰); initialised flag `0x0200`; grip state `0x0201` (0 moving, 1 at position, 2 object caught, 3 object dropped); actual position `0x0202`; save to flash `0x0300` (takes 1–2 s, during which the gripper answers nothing).
- **Direction:** with the default initialise direction the jaws open to find their maximum, which implies 1000 ‰ is open and 0 is closed. The manual does not say so outright; Phase 4 confirms it before any grasp command is trusted.
- **Payload sent on enable:** 1.3 kg with centre of mass (0, 0, 60) mm, i.e. `EnableRobot(1.3,0,0,60)`. These are the values used in prior work on this arm (user). The mass is the gripper's datasheet weight; the 60 mm is an estimate there, not a measurement, so it stays editable in config.

### Last known state (verified)

Mode 4, no errors, speed scaling 50%. Going from enabled to disabled, Z dropped about 4.2 mm (J2 +0.36°, J3 +0.20°), probably brake settling; worth watching.

---

## 4. Architecture

One server process on the bench PC is the only thing that talks to the robot. The browser on the same PC and, later, scripts and policies are clients of it, so safety cannot be bypassed.

```
 Browser on the bench PC (React UI)     later: scripts / policies (Python SDK)
        │ REST + WebSocket on localhost
        ▼
 Server on the bench PC, 127.0.0.1:8000
 ┌─────────────────────────────────────────────────────────────┐
 │ api       REST + WebSocket endpoints, serves the built UI    │
 │ session   control lock, heartbeats, confirmations            │
 │ control   30 ms motion loop — the only sender of ServoJ      │
 │ safety    limits, readiness gate, rate limiter, stop latch   │
 │ robot     dashboard client, motion client, feedback decoder, │
 │           alarm lookup, gripper                              │
 └─────────────────────────────────────────────────────────────┘
   29999 dashboard     30003 motion     30004 feedback (125 Hz)
               CR3 controller 192.168.5.11
```

Calls go downward only. `robot` knows nothing about safety, and nothing above `control` can send motion.

### Robot layer

- Three sockets held open, each with its own lock or thread: dashboard (request/reply), motion, feedback (a reader thread that keeps the latest decoded packet).
- State comes from the feedback stream. The dashboard is queried only on demand (alarm IDs when the error flag changes, plus a slow refresh).
- Reconnects automatically and reports why it is disconnected in plain words.
- Until Phase 2 the dashboard client can only send an allow-list of read-only queries, and the motion port is never opened.
- Each server session requires Enable to be pressed in the dashboard before any motion, even if the robot is found enabled.

### Motion (Phases 3–4)

One thread per robot ticks every 30 ms and is the only code that sends motion. **Every motion goes through this one `ServoJ` stream** (decision 32), so every motion has the same stop and the same speed caps, and stops by itself if the server or PC freezes. Motion sources set the loop's target; they do not send commands.

| Motion | Behaviour |
|---|---|
| Joint jog | Hold-to-move toward that joint's limit at the jog speed. The UI sends "jog J3+" and then heartbeats about every 100 ms; when they stop (release, tab hidden, browser closed) the arm makes a planned stop. |
| Cartesian step jog | One bounded straight move per click (1, 5, 10 mm; 1, 5°). A toggle picks base axes (default) or gripper axes. A step completes on a single click because it is bounded; it still stops on Stop or if the tab disappears. |
| Go to point, joint path | Hold-to-run: the arm moves only while the button is held. All joints move together and arrive together. |
| Go to point, linear path | Hold-to-run, with the gripper travelling in a straight line. |

**Planning before moving.** A step or a go-to-point is planned first and only then offered to run:

1. The path is sampled finely: joint paths in joint space, straight lines every 2 mm.
2. For straight lines the controller computes the joint angles of each sample (`InverseSolution`, seeded with the previous sample so the arm's configuration cannot flip). Nothing moves.
3. The plan is refused, saying why and where, if any sample has no solution, breaks a joint limit, or jumps between neighbours (a singularity).
4. Samples are checked with the controller's own forward kinematics (`PositiveSolution`), which also gives the tool's travel, so tool speed is known before moving.
5. One speed is chosen for the whole path: the slowest of the limits found along it.
6. The plan is tied to the arm's current position. If the arm has moved, it must be planned again.

- A straight-line move that changes the tool's orientation needs the robot's angle convention. It is verified against the feedback, which reports orientation both as angles and as a quaternion. Until it is verified, such moves are refused and the joint path remains available.
- Each tick: read the latest feedback → readiness gate → next target from the trajectory generator → last-line guard (section 10, item 9) → send `ServoJ`.
- **Fallback:** if the Phase 0 probe shows the kinematics commands are too slow or inconsistent, straight-line motion uses the robot's queue commands (`MovL`, `RelMovLUser`, `RelMovLTool`) instead: always confirmed, one at a time, with the speed ratio verified first (section 10, item 14).
- The loop logs its real send intervals and all timing uses `time.perf_counter`. Python is pinned to 3.14 on every machine: on Windows, `time.sleep` is too coarse before 3.11 and `time.monotonic` only ticks every 15.6 ms before 3.13.

### Safety layer (server-side)

- The physical E-stop is the safety device; the software Stop is a convenience.
- **Readiness gate on every send:** feedback younger than 100 ms and not backlogged (section 10, item 1), enabled, no alarm, mode 5 or 7, queue running.
- **Joint limits:** the ranges configured in the controller, read by the user in DobotStudio Pro before Phase 3 and stored in config; the dashboard stops a few degrees inside them. Config can narrow a limit but never exceed the ceilings built into the code.
- **Speed:** two caps, both enforced on the host because `ServoJ` ignores the robot's speed ratio. Joint speed: 18 deg/s by default (ceiling 36). Tool speed: 250 mm/s, which config can lower but not raise. One slider scales both and resets to 25% at every server start. The tool speed measured from feedback is checked independently, and exceeding the cap by 20% is a fault.
- **Stop:** a planned stop on the stream, escalating if the arm keeps moving (section 10, item 12). The robot stays enabled, the gripper keeps its grip, and new motion is refused until the operator clicks Clear Stop. Stop is accepted from any client at any time and always stops every robot.
- **Automatic latch:** a tracking error, a stalled arm or stale feedback during motion latch the same stop.
- **Unattended robot:** closing the browser only stops motion. If no browser is connected for 10 minutes, or the server shuts down, the robot is disabled.
- **Control lock:** held per robot. The first tab gets control automatically; other tabs are read-only with a Take Over button.
- **Confirmations:** enabling, gripper homing, drag mode. Moves need none, because the arm only moves while a button is held; they are guarded by the plan check instead.
- No keyboard shortcuts; every action is a mouse action.

### Phase lock

Everything is built before any of it meets the robot, so the server itself enforces "one phase at a time" on real hardware:

- Each real robot has a locally stored "last phase passed on this robot". It starts at "none" and lives in an untracked file under `data/state/`.
- The server refuses any capability beyond the next phase. With nothing passed, only the preflight tool runs. After Phase 0: monitoring. After Phase 1: power, enable, disable, clear errors, Stop. After Phase 2: jog and steps. After Phase 3: points, go-to, drag mode and gripper.
- A phase is marked passed only by an explicit command typed at the PC, never from the UI and never automatically.
- Simulated robots are always fully unlocked.

### Gripper (Phase 4)

- Home only when the operator clicks Home and confirms; the panel shows "not homed" until then.
- Controls: Open, Close, a position slider, a force setting (20–100 %), and grasp status (moving, at target, holding an object, dropped) with the actual opening.
- Stop and disable never release the grip.

### Drag mode (Phase 4)

A toggle in the Points panel, behind a confirmation that reminds the operator to keep a hand on the arm. Its first robot test checks for drift, since the payload's centre of mass is an estimate.

### Alarms

Each alarm is shown with its meaning, cause and Dobot's suggested fix; joint-limit alarms name the joint. Clear Errors is offered. Recovery beyond that (dragging out of a limit, brake release) is done in DobotStudio Pro for now.

### Monitoring (Phase 1)

- **Status:** joints with travel against limits, TCP pose, robot mode, state flags, digital inputs and outputs (view only), decoded alarms.
- **Live plots:** joint angle, speed, current and temperature over the last minute.
- **3D view:** the arm rendered from Dobot's public CR3 model and meshes (MIT, kept under `third_party/`), driven by the reported joint angles. The gripper is a simple block. For display only; nothing is commanded from it.
- **Telemetry recording:** a Record button writes a CSV with one row per feedback packet (125 per second): time, mode, joints, speeds, currents, torques, pose, temperatures, flags. About 15 MB per 10 minutes.

### Diagnostics

The preflight tool and the dashboard each write one diagnostics file (state, alarms, recent commands and replies, loop timing, versions). The user uploads it by hand to cloud storage from the PC's browser and gives it to a Claude Code session, usually on the laptop, which fixes the code and pushes. Nothing is sent anywhere automatically.

### Server access

The server listens on `127.0.0.1:8000` only. Nothing else on the network can reach it, and no firewall change or login is needed.

### Setup on the bench PC

- Needs git, Python 3.14 and Node.js at pinned versions, all installable for the user's own account. The PC has internet access (user).
- Setup is `git clone`, a standard Python `venv`, `pip install --require-hashes -r requirements.lock`, and a UI build with Node. Updating is `git pull` followed by the same install-and-build script.
- Scripts for setup/update and for starting the server are part of Phase 1.

### API

- **REST** for discrete actions: power on, enable, disable, clear errors, speed, stop, points, plans, gripper, recording, config. Every route and message carries a robot id; Stop needs none and stops every robot the dashboard has command of (a robot whose `power` capability is still locked by the phase lock is sent nothing and is not latched: `docs/tasks/BOARD.md` ruling 167).
- **WebSocket `/ws/telemetry`:** state at about 30 Hz and log events, server to client.
- **WebSocket `/ws/control`:** control lock, heartbeats and jog. Losing this connection counts as releasing every held control.

### Frontend

React + Vite + TypeScript, built on the PC and served by the server. Live values are drawn from the telemetry stream without re-rendering the whole page 30 times a second. Jog buttons are hold-to-move and release on pointer-up, blur, tab hide or connection loss.

### Simulator

A fake robot, written from scratch, that speaks the real protocol on localhost: the three ports, 1440-byte packets, dashboard replies, mode changes, alarms, a configurable feedback lag, and failure cases (not in TCP mode, dropped connection, `DisableRobot` closing the socket). The real backend connects to it unchanged, so the socket code is tested too, and it doubles as a demo mode on any machine.

### Config and data

- `config.yaml`: a list of robots (id, address, model, joint limits, end effector and payload), server address, joint and tool speed caps, idle timeout, simulator options. One robot is listed today.
- `data/points.json`: named points, each with joint angles, the controller's reported pose, frame indices and a timestamp. Joint moves use the angles; linear moves use the pose.
- `data/recordings/`: telemetry CSV files. `data/diagnostics/`: diagnostics files.

### Layout

```
cr3-dashboard/
  backend/
    robot/      transport, dashboard, motion, feedback, alarms, gripper
    sim/        fake robot
    safety/     limits, gate, guard, speed caps, latch
    control/    motion loop, trajectory generator, path planner
    core/       config, device registry, per-robot core, state machine, storage, recording, logs
    session/    control lock, heartbeats, confirmations, phase lock, origin protection
    api/        REST + WebSocket, static UI
    tools/      preflight, setup, update, start, doctor, phase
  frontend/     React + Vite + TypeScript
  tests/
  docs/         architecture specs, task board, setup and operator guides, robot-day runbook
  scripts/      .bat and .sh wrappers for the tools
  third_party/  vendor alarm tables, SDK layout file, CR3 model and meshes, with MIT licenses and sources
  .github/workflows/   tests on Windows and Linux
  config.example.yaml  template; the real config.yaml is local and untracked
  data/         runtime data, untracked
  CLAUDE.md     hard rules, loaded by every Claude Code session
```

### Testing

- Unit tests: reply parsing, feedback decoding against packets built from the vendor layout, limiter, latch, lock, heartbeats.
- Integration tests against the fake robot, including lag and the failure cases.
- **The gate is local; CI runs only by hand:** the gate for merging and pushing is the suite on the development machine (`python scripts/run_tests.py`, the frontend checks and the browser tests in `tests/e2e`). The code is written on Linux and runs on Windows, so Windows is verified on the bench PC itself with `scripts\test.bat`. The GitHub Actions workflow runs the same checks on Windows and on Linux only when it is started by hand, never on a push (`docs/tasks/BOARD.md` ruling 70).
- A short robot checklist per phase (section 6). The simulator cannot show faults that depend on real servo behaviour, so the robot test is the gate.
- Robot test loop: the user tests on the PC and uploads the diagnostics file; a Claude Code session reads it, fixes and pushes; the PC pulls. The laptop connects to the robot directly only when needed.

## 5. UI

- **Top bar:** robot selector (hidden while there is one robot), connection status, robot mode, who holds control, Power On, Enable/Disable, Clear Errors, speed slider, big Stop (stops every robot the dashboard has command of; shown only when there is one) and Clear Stop.
- **Status:** joints (with travel against limits), TCP pose, DI/DO (view only), state flags, decoded alarm list with cause and remedy.
- **Plots / 3D view / Record:** as in "Monitoring" above.
- **Jog:** hold-to-move per joint; Cartesian X/Y/Z/Rx/Ry/Rz in steps, base or gripper axes; step selector.
- **Points:** save current pose (named), list, go to a point by joint or linear path (hold-to-run, with the plan check shown first), drag-mode toggle.
- **Gripper:** home, open/close, position, force, grasp status.
- **Log:** timestamped commands and replies; Save Diagnostics.
- Later: Recording of demonstrations, Policy, Sequences.

## 6. Phases

All five phases are built and tested against the simulator first. On the robot they are tested in this order, each unlocking the next (phase lock, section 4). The step-by-step procedure for the bench is `docs/robot-day.md`.

| # | Build | Robot test before the next phase |
|---|---|---|
| 0 | Read-only preflight tool (Python standard library only) that writes a diagnostics file with raw packet and reply captures; the read-only part of the fake robot, so the tool is tested before it reaches the bench; CI | Run on the PC. Dashboard reachable and in TCP mode; feedback near 125 Hz with valid size, test value and robot type; decoded joints and pose match `GetAngle()` / `GetPose()`; raw status bytes (in the disabled state; the enabled comparison is part of Phase 2), DI/DO words and alarms printed; whether a second dashboard connection is accepted; whether the feedback's quaternion is populated; `GetTerminal485()`. **Kinematics probe for decision 32:** `PositiveSolution` and `InverseSolution` are called only for the current pose and for poses computed from joint angles within a few degrees of the current ones, which are reachable by construction; the probe widens gradually and stops at the first error, so it cannot ask for an impossible pose. The pass mark is agreement with the reported pose within 0.05 mm and 0.01°, and a median call time under 10 ms. The user also reads the controller version, joint soft limits, and the Jog and Playback speed settings in DobotStudio Pro. |
| 1 | Monitor-only dashboard: robot layer (read-only), fake robot, API, status UI, live plots, 3D view, CSV recording, diagnostics export, CI, PC setup / update / start / doctor scripts, timing self-test | Values match the preflight report; the 3D arm matches the real pose; leaving TCP mode or unplugging the robot's cable shows a clear message and recovers; a recording holds about 125 rows per second; the timing self-test passes on the PC with plots, 3D view and recording all running. |
| 2 | Control lock, power on, enable (with payload) / disable, clear errors, speed slider, Stop and latch, disable on idle and on exit | Enable and disable are confirmed from feedback; the raw status bytes are compared between disabled and enabled; Take Over works; Stop latches; the robot is disabled when the server exits, including when its window is closed; the physical E-stop is pressed once and the robot is recovered from the dashboard alone. |
| 3 | Motion loop, trajectory generator, plan check, joint hold-to-move jog, Cartesian step jog | At the lowest speed: release stops the arm with no rebound; closing the tab mid-jog stops it; **killing the server process mid-jog stops it**; 30 s of continuous jog with no fault; loop timing holds on Windows; following lag and stop distance are measured against speed; whether `ServoJ` replies is recorded; steps move the right distance in both frames; the measured tool speed never exceeds 250 mm/s; a step requested beyond reach is refused cleanly, and whether the controller raised an alarm for it is recorded. |
| 4 | Saved points; hold-to-run go-to by joint and by linear path; drag-mode toggle; gripper | Move between two saved points both ways, by joint and by linear path; releasing the button mid-move stops the arm; the gripper's straight-line path stays straight within 1 mm; drag mode holds without drift; home the gripper and grasp an object; a normal work session needs DobotStudio Pro only for the mode switch. |
| later | 5 recording (cameras, demonstrations) · 6 policy (client SDK, streamed actions, take-over) · 7 sequences | — |

## 7. Decisions

All from the user, 2026-11-16.

| # | Decision | Choice |
|---|---|---|
| 1 | Reference codebase | Study only; all code written from scratch |
| 2 | Backend host | Windows bench PC, because it has the GPU for later policy work |
| 3 | Where the UI runs | Browser on the same PC; server on localhost only (no firewall rights, so the laptop cannot connect in) |
| 4 | Scope now | Monitoring and manual control; cameras, demonstrations and policy later |
| 5 | DobotStudio Pro | Used only to switch the robot into TCP/IP mode, then closed |
| 6 | Robot test loop | Test on the PC; diagnostics file uploaded by hand to cloud storage; a Claude Code session (usually on the laptop) fixes and pushes; laptop talks to the robot directly only if needed |
| 7 | Python environment | Standard `venv` + `pip` on every machine |
| 8 | UI build | Built on the PC with Node.js after each pull; build output is not committed |
| 9 | Joint jog | Our 30 ms `ServoJ` stream, not the robot's built-in jog |
| 10 | Cartesian jog | Steps only; frame switchable between base (default) and gripper axes |
| 11 | Speed | Joint speed capped at 18 deg/s (ceiling 36); one slider, reset to 25% at every start. Tool speed: see 34 |
| 12 | Joint limits | Read from DobotStudio Pro by the user before Phase 3 |
| 13 | Workspace box | Later; the bench is open |
| 14 | Go to point | Replaced by 33 (was: runs on its own, with a confirmation above 45°) |
| 15 | Linear moves | Included from Phase 4. Its "always confirmed" rule is replaced by 33 and now applies only to the fallback in 32 |
| 16 | Stop | Halt, stay enabled, lock until Clear Stop |
| 17 | Unattended robot | Disable on server exit and after 10 minutes with no browser |
| 18 | Control lock | Automatic for the first tab; Take Over for others |
| 19 | Gripper | Home only on click; open/close, position, force and grasp status |
| 20 | Drag mode | Toggle in Phase 4, behind a confirmation |
| 21 | Alarm recovery | Explain and Clear Errors only; deeper recovery in DobotStudio Pro |
| 22 | Digital I/O | View only |
| 23 | Monitoring extras | Live plots, 3D view (Dobot's real CR3 meshes, block gripper) and CSV recording at 125 rows/s, all in Phase 1 |
| 24 | Keyboard | No shortcuts |
| 25 | Payload | 1.3 kg at (0, 0, 60) mm sent with every enable |
| 26 | Simulator | Fake robot speaking the real protocol on localhost |
| 27 | CI | GitHub Actions on Windows and Linux |
| 28 | Git | Commit and push to `main` per phase, on the user's word (given in advance for this build: 37) |
| 29 | Build order | Replaced by 36 (was: Phase 0 first, Phase 1 after its report) |
| 30 | Session rules | `CLAUDE.md` in the repo carries the hard rules |
| 31 | Done means | DobotStudio Pro no longer needed day to day after the mode switch |
| 32 | Straight-line motion | Through our own 30 ms stream, planned with the robot's kinematics commands. The robot's queue commands are used only if the Phase 0 probe fails |
| 33 | Go to point | Hold-to-run for joint and linear paths; no confirmation dialogs for moves |
| 34 | Tool speed | Capped at 250 mm/s on top of the joint caps |
| 35 | Second arm | Later. Everything is built per robot id from the start, and Stop always stops every robot the dashboard has command of (ruling 167) |
| 36 | Build order | Phases 0–4 built and tested against the simulator first; robot tests follow in phase order |
| 37 | Pushing during this build | Each phase is pushed to `main` when its tests pass and tagged when its gate is green; the user's word is given in advance |
| 38 | Reference folder | Ignored through git's local exclude file, so the repo holds no trace of it |
| 39 | Straight-line fallback | Not built unless the Phase 0 probe fails on the robot |
| 40 | How it is built | An agent team: architect, implementer, tester, reviewer, led by an orchestrator (section 11) |
| 41 | Phase lock | Proposed by the orchestrator and not objected to: the server locks each phase's capabilities on a real robot until the previous phase has passed there |

Provisional for later phases: a policy runs as a separate process through the client SDK and sends absolute joint targets plus a gripper position at about 30 Hz.

## 8. Open questions

1. Does TCP/IP mode survive a controller restart, or is it set each session? (Phase 0 will show.)
2. The gripper's real centre of mass, if anyone measures it (decision 25 uses an estimate; it matters most for drag mode).
3. Decisions 21 and 31 pull against each other: a joint-limit alarm still needs DobotStudio Pro. Revisit guided recovery if limit alarms turn out to be common.
4. Later: cameras, how demonstrations are collected, policy type.
5. What the controller does when `InverseSolution` is asked for an impossible pose: a clean error, or an alarm that has to be cleared? Decision 32 needs a clean error. Phase 0 must not risk raising an alarm, so this is tested in Phase 3 with the user's go-ahead.
6. What `ResetRobot()` does on this controller, at rest and during a `ServoJ` stream. Since the Phase 3 build every motion fault sends it at once, so that the controller forgets the target it was following (`docs/tasks/BOARD.md`, rulings 74 and 80). The vendor documents say it stops the robot and clears the queue; nothing here has seen it on the real arm. Phase 3 checks it deliberately before the first jog (the `reset_check` tool, arm disabled, then enabled and at rest) and once during a jog at the lowest speed.
7. **Known limit: the order of `ServoJ` and `ResetRobot()` on the wire.** The two travel on separate connections (30003 and 29999). The server orders its own writes: after a fault nothing more is written to the motion connection, and the reset is written one tick (30 ms) after the last `ServoJ` (rulings 77 and 83). It cannot order what happens afterwards: a retransmitted `ServoJ` segment, or the controller reading its two ports in another order, could leave the controller holding a target after the reset. That target is at most the guard window away from the arm, and `DisableRobot()` follows 1.0 s after the fault if the arm is not at rest. The physical E-stop remains the safety device. Phase 3 measures the arm's angle before and after a provoked fault to see whether this ever happens on the bench.

## 9. Public sources

- **Dobot TCP/IP Remote Control Interface Guide (V3)**, CR/Nova: <https://github.com/Dobot-Arm/TCP-IP-Protocol-6AXis-V3>
- **Dobot TCP-IP-Python-V3** (MIT): <https://github.com/Dobot-Arm/TCP-IP-Python-V3> — feedback layout in `dobot_api.py`; alarm tables in `files/alarm_controller.json` and `files/alarm_servo.json`.
- **Dobot TCP-IP-ROS-6AXis** (MIT): <https://github.com/Dobot-Arm/TCP-IP-ROS-6AXis> — CR3 model in `dobot_description/urdf/cr3_robot.urdf` and meshes in `dobot_description/meshes/cr3/` (about 4.7 MB).
- **DH Robotics AG-145 Short Manual v2.1 (Modbus-RTU)**, distributor-hosted copy of the maker's manual: <https://uploads.unchainedrobotics.de/media/file_upload/AG-145-Short-Manual_v2.1Modbus-RTU_05a7fd2c.pdf> — the gripper register map in section 3.
- **Ruckig** (MIT), online trajectory generation: <https://github.com/pantor/ruckig> — section 10, item 8.

## 10. Design review (2026-11-16)

The plan was checked line by line against the vendor guide and for ways it can fail, to the bar the user set: no shortcuts, safe failure everywhere, easy to install, extensible to more devices. The requirements below add to section 4. The questions at the end are not adopted until the user answers them.

**No software can be promised flawless.** What this plan commits to instead: every unknown about the robot is measured before anything depends on it; the rules that protect the arm are enforced at the lowest layer, so a bug above them cannot break them; every failure ends in a stopped arm and a plain message; each phase passes numeric tests on the real robot.

### What the review found wrong in the brief (already corrected above)

- The Python rule was unsafe: on Windows, `time.monotonic` only ticks every 15.6 ms before Python 3.13. Python is now pinned to 3.14.
- `SpeedFactor` silently resets on every `EnableRobot`, and queue-move speed depends on a DobotStudio Pro setting that cannot be read over TCP. "Linear moves at 20%" was therefore not a real limit.
- The guide lists no reply for `ServoJ`, contradicting prior work. A client that waits for one could stall the loop.
- `PowerOn` and the E-stop recovery sequence were missing, so the dashboard could not have recovered from the physical E-stop the plan relies on.
- `RelMovLUser` / `RelMovLTool` take the frame index as a required parameter.
- The gripper document on hand was a two-page datasheet with no registers. The register map is now confirmed from the maker's manual; only the open/closed direction still needs a robot check.

### Requirements adopted

**Robot layer**

1. **Packet validation.** Every feedback packet must have size 1440 and the test value, or the stream is resynchronised. The reader always drains to the newest packet, and freshness requires both a recent receive time and an advancing controller timestamp, so a backlog cannot pass as live data.
2. **Robot identity.** The robot type in the feedback must match the configured model, or the server stays read-only.
3. **Dashboard client.** One request at a time; the command echoed in each reply must match the request, otherwise resynchronise or reconnect; every request has a timeout; Stop-class commands jump the queue. If Phase 0 shows a second dashboard connection is accepted, one is reserved for Stop-class commands.
4. **Motion client.** Sends never block the loop; replies are drained, not waited for; an error reply is a fault.
5. **One explicit state machine.** A single table defines every state (disconnected, not in TCP mode, powered off, disabled, enabled idle, streaming, queue move, drag, paused, error, stop-latched, externally controlled) and the commands each allows.
6. **External control.** A change the server did not cause (mode, enable, speed ratio) puts it into read-only with an explanation, since two controllers at once cannot be prevented, only detected.
7. **Reconnect resets the session:** Enable is required again and the motion state is re-anchored. The gripper's Modbus master is not re-created by the dashboard on its own: the operator presses Connect gripper again (`docs/tasks/BOARD.md`, ruling 117).

**Motion**

8. **Trajectory generation.** Targets come from a jerk-limited online generator (Ruckig) instead of hand-written step clamping. Joint moves are time-synchronised; jog is "move toward the limit at jog speed" with a planned stop on release.
9. **Last-line guard.** Independently of the generator, no `ServoJ` target may be farther from the measured position than the expected lag plus a margin. The commanded state is re-anchored to the measured position on every entry into streaming (enable, clear stop, after drag, after a queue move), so the arm can never jump back to an old target.
10. **Measured lag and stop distance.** Phase 3 measures following lag and stop distance against speed; the tracking threshold and the heartbeat timeout are derived from those measurements.
11. **Watchdog inside the motion thread.** A stalled web server cannot keep motion alive. A motion session ended by the watchdog never resumes on its own; it needs a new press. Motion commands carry a deadline and are refused when late.
12. **Stop escalation.** Planned stop, then `ResetRobot()`, then `DisableRobot()`, then a full-screen instruction to use the physical E-stop, each triggered if the arm is still moving after a fixed time.
13. **No lock-in at limits.** Motion that reduces a limit violation is always allowed.
14. **Queue moves, if the fallback in decision 32 is ever used:** one at a time, always confirmed, and the global speed ratio is verified from feedback before each one.
15. **Timing.** No file, JSON or network work on control threads; garbage-collector pauses bounded; a timing self-test runs on the PC in Phase 1 under full UI load. The robot core does not depend on the web layer and talks to it through commands and snapshots, so it can move into its own process if the timing gate fails.
16. **Freeze test.** Phase 3 kills the server mid-jog at the lowest speed to prove the arm stops by itself. This property is the reason the stream was chosen, so it is tested directly.

**Safety and session**

17. **Server-side confirmations and plans.** A confirmation, or a motion plan, is a short-lived token bound to the exact action, its parameters and the arm's position. It is void if the arm has moved, the point was edited, or it was already used.
18. **Browser-origin protection.** Any web page open in the PC's browser can send requests to `localhost`. The server checks `Host` and `Origin` on every request and WebSocket and requires a per-start token that only its own page receives.
19. **Take Over halts first.** Control changes hands only with the arm at rest.
20. **Automatic disable** happens only from "enabled, idle", never from drag, running, paused or error.
21. **Windows exit paths.** Closing the window and Ctrl+C run the full shutdown (halt, disable, release the Modbus master) inside Windows' few-second limit; the PC is kept awake while the robot is enabled; the start script restarts a crashed server. Known limit: a hard crash or power loss leaves the robot enabled and holding still until someone acts.
22. **UI rules.** Stop is never covered or disabled by a dialog; values turn visibly stale when data stops; the UI never queues or retries a motion command.

**Gripper**

23. **Modbus master cleanup.** If creating a master fails, stale masters are closed and creation retried, because a crash leaks one of only five.
24. **Writes are verified.** Every write is read back; the slider sends at most a few writes per second; the open/closed conversion lives in one function; gripper requests have short timeouts so they cannot delay a Stop; the save-to-flash register is never written.

**Data and config**

25. **Config is validated at start.** An invalid file stops the server with a message naming the field. Config, points and recordings carry a format version.
26. **Atomic writes with a backup** for points and config. A point stores the frame indices and the frame definitions it was taught in, and a move is refused if they have changed.
27. **Recording** runs on its own thread with a bounded queue, reports dropped rows, and stores host time and controller time per row.
28. **Structured, rotating logs;** every command and reply is logged.

**API and UI**

29. **One definition of every API and WebSocket message;** TypeScript types are generated from it and the build fails if they drift.
30. **Telemetry is latest-wins** with bounded per-client queues; events and log entries are sequenced and replayed after a reconnect.
31. **Plots get full-rate data in batches;** the 3D model is checked numerically against the controller's own forward kinematics.
32. **Version handshake.** UI and server compare build versions at page load, and a stale UI build is refused with instructions.
33. **Automated browser tests** for the hold-to-move edge cases (pointer capture loss, tab hide, connection drop, dialogs), and a rendering budget so plots and the 3D view cannot delay heartbeats.

**Install, update and extension**

34. **Everything pinned:** Python 3.14, Python packages with hashes, Node and its lockfile. CI uses the same versions.
35. **Four commands on the PC:** setup, update, start, doctor. Update refuses to run while the server is up, builds into a temporary folder, swaps atomically and keeps the last good build. Doctor checks versions, ports, the robot connection and TCP mode, and says what to fix.
36. **Single-instance lock,** so two servers on one machine cannot both connect.
37. **Devices behind interfaces:** robot driver, end-effector driver, later camera. Devices are declared in config, the server publishes each device's capabilities, the UI builds its panels from them, and every API route and message carries a robot id. A different gripper or a second arm is then configuration plus one driver, not a rewrite.
38. **Each phase is tagged** and the PC runs a tag, so rollback is one command.
39. **Setup guide, operator guide and troubleshooting table** ship with Phase 1.

**Testing**

40. **Real captures as fixtures.** Phase 0 saves raw feedback packets and dashboard transcripts from the robot. The decoder and parsers are tested against them, and against the vendor SDK's layout, rather than only against our own simulator.
41. **Simulator fidelity.** It models following lag, both `ServoJ` reply behaviours, the speed-ratio reset on enable, the five-master Modbus limit, gripper initialisation, and each failure case.
42. **Property-based tests** for the invariants (items 9, 13, 14, 17), fault-injection tests for every failure case, and a multi-hour soak test.
43. **Numeric phase gates** (timing, lag, stop distance), not only observations.

**Added with the review decisions below**

44. **Plan check.** No path is run unless every sample has a solution inside the joint limits, neighbouring samples do not jump, and the controller's forward kinematics agrees with the intended pose. One speed is used for a whole path, the slowest limit found along it, which is simple and provably inside every cap.
45. **Tool-speed enforcement.** Planned moves take the tool's travel from the controller's forward kinematics. Jog uses per-joint caps derived from the tool cap and each joint's longest lever arm. The tool speed measured from feedback is an independent monitor that faults at 120% of the cap.
46. **Orientation convention.** It is verified from feedback (reported angles against the reported quaternion) across varied poses before any straight-line move that changes orientation is allowed, and re-checked continuously afterwards.
47. **Two simulated robots in the local gate.** The test suite also runs with two fake robots at once, so "ready for a second arm" is proven at every run of the gate rather than assumed (the gate is local, and CI runs only by hand: `docs/tasks/BOARD.md` ruling 70).

### Review decisions (user, 2026-11-16)

The review ended with four questions. The user's answers are decisions 32–35 in section 7:

- **Straight-line motion through our own stream: yes.** Linear moves and Cartesian steps are planned with the robot's own kinematics commands and sent through the same 30 ms stream as everything else. The robot's queue commands would have been unstoppable by a frozen server, run at a speed that depends on a DobotStudio Pro setting we cannot read, and added a second motion mode with its own stop path. This stands only if the Phase 0 probe passes; the fallback is in section 4.
- **Hold-to-run for go-to-point: yes.** The arm moves only while a button is held, for joint and linear paths alike. Decisions 14 and 15 are replaced.
- **A cap on tool speed: yes.** 250 mm/s, the usual limit for manually operated industrial robots, on top of the joint caps. Joint caps alone do not bound tool speed: 36°/s on one joint is about 390 mm/s at full reach, and several joints moving together add up.
- **A second arm: yes, later.** Everything is built per robot id now; Stop always stops every robot the dashboard has command of.

Two consequences the user did not rule on and may want to change:

- **Cartesian steps complete on one click** rather than needing a held button, because a step is bounded at 10 mm or 5°. Making steps hold-to-run as well is a one-line rule change.
- **Cartesian hold-to-move is now possible** with the same mechanism, but it is not in scope; decision 10 (steps only) stands.

## 11. How the build is organised

Phases 0–4 are built by an agent team. The roles are separated on purpose, so that one agent's misunderstanding is caught by another instead of being built in twice.

| Role | Does | Owns |
|---|---|---|
| Orchestrator (lead) | Breaks the work into tasks, delegates, integrates, runs every test itself before accepting a task, commits, pushes and tags | `PLAN.md`, `CLAUDE.md`, `docs/tasks/BOARD.md`, git history |
| Architect | Writes exact specifications: wire formats, interfaces, behaviour in every failure case, acceptance criteria | `docs/architecture/`, `docs/tasks/M*.md` |
| Implementer | Builds the product code from the specifications | `backend/` except `backend/sim/`, `frontend/`, `scripts/` |
| Tester | Builds the fake robot and all tests, from the same specifications and without reading the implementer's code first | `backend/sim/`, `tests/` |
| Reviewer | Evaluates each integrated milestone against this brief, the specifications and the acceptance criteria; changes nothing | review reports |

**Models (user, 2026-11-16):** each task gets the cheapest model that can do it well.

| Model | Used for |
|---|---|
| Fable | Specifications only (architect) |
| Opus | The safety-critical code (motion loop, safety layer, state machine, concurrent robot core) and the reviewer |
| Sonnet | The default for everything else: protocol code, fake robot, server API, tools, frontend panels, tests |
| Haiku | Mechanical chores: renames, formatting, checklist conversions |

A task moves up a tier only after the cheaper model has failed its acceptance criteria.

The reviewer runs on a different model from the one that wrote the code under review where it can, so a blind spot is less likely to be shared.

Rules of the build:

- **The client and the fake robot are written by different agents from the same specification.** A test that passes therefore shows two independent readings of the protocol agree, not that one author was consistent with itself.
- **A task is complete only when** its acceptance criteria are met, its tests pass when the orchestrator runs them, and the reviewer's findings on it are resolved.
- **A phase is ready for the robot only when** its tests pass here in the local gate, `scripts\test.bat` has passed on the bench PC (Windows is verified there, not by a CI run: `docs/tasks/BOARD.md` ruling 70), its robot checklist has been walked through against the fake robot (in a real browser for UI phases), and its section of `docs/robot-day.md` is written.
- Agents work in separate git worktrees and never push; the orchestrator merges.
- The implementer, tester and reviewer never open the reference folder. Only the architect's specifications, this brief and the public vendor documents inform the code.
