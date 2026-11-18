# Task board

Maintained by the orchestrator. A task is **done** only when its acceptance criteria are met, its
tests pass when the orchestrator runs them, and the reviewer's findings on it are resolved.

Status values: `todo`, `in progress`, `in review`, `done`, `blocked`.

## Milestones

| Milestone | Delivers | Tag | Status |
|---|---|---|---|
| M0 | Foundations: rules, vendor data, packaging, lock files, CI | — | done |
| M1 | Phase 0: robot protocol layer (read-only), fake robot (read-only part), preflight tool | `phase-0` | done on the simulator; tagged `phase-0`; not yet run on the robot |
| M2 | Phase 1 server: core, state machine, API contract for all phases, recording, diagnostics, tools | — | done on the simulator; tagged `phase-1`; not yet run on the robot |
| M3 | Phase 1 UI: status, plots, 3D view, recording, log | `phase-1` | done on the simulator; tagged `phase-1`; browser tests E01-E19 green on Windows and Linux |
| M4 | Phase 2: power, enable/disable, errors, Stop, control lock, confirmations | `phase-2` | done on the simulator; tagged `phase-2` after four reviews (rulings 1-32); browser tests E20-E29 green on Windows and Linux; not yet run on the robot |
| M5 | Phase 3: motion loop, jog, plan check, Cartesian steps | `phase-3` | specified; starting; follow-ups F4, F5, F6 from the fourth review belong here |
| M6 | Phase 4: points, hold-to-run go-to, drag mode, gripper | `phase-4` | todo |
| M7 | Hardening: two-robot CI, soak test, guides, robot-day runbook, full review | — | todo |

## Tasks

| ID | Task | Owner | Depends on | Status |
|---|---|---|---|---|
| T0.1 | Record rule changes; git hygiene; vendor data with licences and checksums; shared environment | orchestrator | — | done |
| T0.2 | Packaging (`pyproject.toml`), hashed lock files, ruff and pytest config, CI on Windows and Linux | implementer | T0.1 | done: green on Windows and Linux |
| T0.3 | Specifications for M1: conventions, protocol, fake robot, preflight, M1 task specs (`docs/tasks/M1-phase0.md`) | architect | — | done |
| T1.1 | Robot protocol layer, read-only (`backend/robot/`) | implementer | T0.3 | done |
| T1.2a | Fake-robot kinematics from the CR3 URDF (`backend/sim/kinematics.py`); vendor-checksum test | tester | T0.1 | done |
| T1.2b | Fake robot, read-only part: dashboard, feedback, failure injection (`backend/sim/`) | tester | T0.3, T1.2a | done |
| T1.3 | Preflight tool and diagnostics zip (`backend/tools/preflight.py`); Phase 0 section of `docs/robot-day.md` | implementer | T1.1 | done |
| T1.4 | Tests for M1: unit, property-based, integration against the fake robot, fault injection | tester | T0.3 | done |
| T1.5 | Review of M1 | reviewer | T1.1–T1.4 integrated | done: findings closed |
| F2 | M1 review fixes in the product code (`preflight.md`, rulings after the review) | implementer | T1.5 | in progress |
| F3 | M1 review test gaps: edge-skip rule, sockets closed on every path, exit codes 70 and 130, allow-list on fault paths, the finding codes with no test, the new rulings | tester | F2 | todo |
| T2.0 | Specifications for M2 and M3: core, state machine, session, API contract for all phases, tools, UI wiring (`docs/tasks/M2-phase1-server.md`, `M3-phase1-ui.md`) | architect | T0.3 | done |
| T2.1-T2.5 | M2 wave A: config and storage, state machine and tracker, session basics, API models, ticker | implementer | T2.0 | done |
| T4.0 | Specifications for Phases 2-4 (`motion.md`, `gripper.md`, `M4`, `M5`, `M6` task files) | architect | T2.0 | done |
| F1 | Follow-up: preflight refuses to run while the server holds the robot lock | implementer | M2 | todo |
| T3.0 | Frontend foundation: project, design system, components, hold-to-run, live plot, 3D arm view, gallery (`docs/tasks/T3.0-frontend-foundation.md`) | implementer (UI) | T0.1 | merged and verified locally; done when CI is green |

Tasks for M2 onward are added when the architect delivers their specifications.

## Acceptance criteria written by the orchestrator

Tasks specified before the architect's documents exist. All other criteria are in `docs/tasks/M*.md`.

### T0.2 Packaging, lock files, CI

- `pyproject.toml` declares the project, `requires-python == 3.14.*`, the runtime and development dependencies, and the ruff and pytest configuration. No package is installed from anywhere but PyPI.
- `requirements.lock` (runtime) and `requirements-dev.lock` (runtime plus development) pin every package, including transitive ones, with `--hash` entries. `pip install --require-hashes -r requirements-dev.lock` succeeds in a fresh Python 3.14 environment on Linux.
- The locks contain builds for both Linux and Windows on Python 3.14 (hashes for both platforms' files).
- `ruff check .` and `ruff format --check .` pass. `python -m pytest` runs with the configured options (strict markers, strict config, warnings as errors, a default per-test timeout).
- `.github/workflows/ci.yml` runs on every push and pull request, on `ubuntu-latest` and `windows-latest`, with Python 3.14 and Node 26: install from the hashed lock, `ruff check`, `ruff format --check`, `pytest`. Third-party actions are pinned to full commit ids. The frontend job is present but skipped until `frontend/package.json` exists.
- Nothing in the change names or refers to the reference folder.

### T1.2a Fake-robot kinematics

- `backend/sim/kinematics.py` provides exactly the interface listed in `docs/tasks/kinematics-interface.md`.
- `ArmModel.from_urdf` reads `third_party/dobot/ros-6axis/cr3_robot.urdf` with the standard library's XML parser and finds six revolute joints in chain order with their limits; it raises a clear error for a file that is not a six-joint serial chain.
- Forward kinematics agrees, to 1e-9 mm and 1e-9 deg, with an independent calculation written in the tests (homogeneous transforms composed directly from the URDF's joint origins and axes, written without calling the module's own helpers).
- For 2,000 random joint vectors inside the limits (fixed seed), `ik(fk(q), seed=q + noise)` with noise up to 2 deg per joint returns a solution whose forward kinematics matches the pose within 1e-6 mm and 1e-6 deg.
- `ik` returns the solution nearest the seed: starting from a seed equal to the true joints it returns those joints within 1e-6 deg.
- `ik` raises `NoSolution` for a pose beyond reach (for example 2 m from the base) within its iteration limit, and never returns joints outside the limits.
- Rotation helpers: matrix ↔ Euler and matrix ↔ quaternion round trips hold to 1e-9 for 10,000 random rotations away from gimbal lock; at gimbal lock (`ry = ±90 deg`) the functions return finite values that reproduce the same matrix; quaternions are unit length with `w >= 0`.
- Tool and user frames: `fk(q, tool=T, user=U)` equals `U⁻¹ · fk(q) · T` computed independently in the tests.
- Every public function has type hints and a docstring stating units and frames. `ruff check` passes. No I/O other than reading the URDF. numpy is allowed.
- Median time over 1,000 calls: `fk` under 0.2 ms, `ik` under 10 ms, on this machine.
- `tests/unit/test_third_party_sources.py` recomputes the SHA-256 of every file listed in `third_party/SOURCES.md` and fails on any mismatch, any listed file that is missing, and any unlisted file under `third_party/dobot/`.

## Orchestrator's rulings on M2 (2026-11-17)

- On exit while in drag mode: `StopDrag`, then disable (as specified).
- The idle timer also disables an enabled arm this session did not enable, once the power phase is unlocked (as specified).
- The Phase 1 UI shows the Stop region with text and no button (as specified).
- Models follow `PLAN.md` section 11, not the per-package suggestions in the task files: Opus for the state machine, tracker, ticker and concurrent core; Sonnet for everything else.
- T2.4 as built is accepted: 19 event kinds (the "twenty" in `api.md` is a miscount); `ROUTE_PHASE` keys are full paths including `/api/v1`; the simulator route is Phase 1; the looser event field types and the added value ranges stand.
- T2.1 and T2.3 as built are accepted. Where the specification left names undefined, the built ones are binding and the tester may read those public signatures (not the bodies): `ServerInfo` (in `backend/session/instance_lock.py`), `PhaseRecord(robot_id, host, passed, history)`, and `ClientRegistry` with `connect`, `disconnect`, `count`, `client_count`, `labels`, `attended`, `label`. `InstanceLocks.acquire` returns `None` on success and the holder's `ServerInfo` on failure. File replacement makes one attempt plus five retries. Exit reasons are `ctrl_c`, `ctrl_break`, `console_close`, `logoff`, `shutdown` on Windows and `ctrl_c`, `sigterm` elsewhere.
- T2.2 and T2.5 as built are accepted, with these rulings. `stop`, `motion_heartbeat` and `motion_stop` are always allowed, in every milestone; T2.7 criterion 10 applies to every other Phase 2-4 command. The `not_needed` link reason has an empty message; no other message may be empty. Motion-starting and gripper commands are refused with `state_refused` while the Stop latch is set, checked after the table and before the guards. `run_plan` takes an optional `plan_capability` keyword. The ticker returns a late tick and schedules the next at least half a period later. `OperationView`, `MotionView` and `EndEffectorView` are defined by T2.7 in `backend/core/snapshot.py`, with the fields of the API models of the same names in `api.md`.
- Open for M4: `state_message` cannot tell the derived and the latched "external control" reasons apart for `drag_started_elsewhere` and `moved_elsewhere`; give the latched ones their own reason names.
- T2.10 as built is accepted, with these rulings. `backend.tools.setup` and `update` may import `backend.session.instance_lock` and `backend.core.platform_support` lazily (both are standard-library only); the layering test allows exactly that. The frontend build must honour `npm run build -- --outDir X` (fixed on the frontend side). The tools' runner prints the command's output to `sys.stdout`, and the tools capture it; a fake runner in tests must print what the real command would. Commands a fake runner must recognise: `git status --porcelain --untracked-files=no`, `git rev-parse HEAD`, `git symbolic-ref --short -q HEAD` (exit 1 means detached), `git describe --tags --exact-match HEAD`, `git tag --list phase-* --sort=version:refname`, `node --version`, `npm --version`. Tests patch `backend.tools._common.in_repository_venv` because this machine uses a shared environment. `setup` always uses `<root>/data` for its lock check. `--recreate-venv` always recreates. Disk space in `doctor` is 2 GiB.
- T2.8 and T2.9 as built are accepted; the types they had to define are binding: `RobotDiagnostics`, `RawPacketRecord` and `DiagnosticsContext` in `backend/core/diagnostics.py`; `RecordingInfo` and `RecordingError` in `recording.py`; `WebProbeResults`, `SelfTestProgress` and `SelfTestError` in `selftest.py`. The exporter, the self-test and the recorder publish their own events; the web layer does not publish them again. Packets of one read cycle share a receive time, so `host_time_s` is non-decreasing, not strictly increasing. A check that cannot be measured is null and makes the verdict `incomplete`. The self-test's probe thread calls `plot_samples()` and `recorder()` on the robot core, so those must be safe from another thread.

## Orchestrator's rulings on M4-M6 (2026-11-17)

These override `motion.md`, `gripper.md` and the M4-M6 task files where they differ.

- If the real controller raises an alarm when `InverseSolution` is asked for an unreachable pose, straight-line motion is switched off for that robot (`straight_line_motion: false`) and a notice says so; it is not left on.
- The gripper counts as homed when it reports itself initialised and its open/closed direction has been confirmed once. The confirmation is stored under `data/state/`, so a server restart does not force a new Home and does not release a held object.
- `ErrorCode` gains `at_limit`; the schema and the generated UI types are regenerated in M5.
- The three automatic drag-off rules and the five-second control-silence rule are accepted.
- `reach_mm` 200 and the acceleration and threshold defaults are provisional until the Phase 3 characterisation run on the robot.
- If the feedback quaternion is not populated on the real robot, orientation-changing straight-line moves stay refused until another verifier is specified.
- T2.7 as built is accepted. In Phase 1 an accepted `stop` sets the latch; because nothing can clear it before Phase 2, the Phase 1 server clears the latch itself once the arm is at rest. `snapshot()` must stay under 1 ms at the median, not at the maximum. Detection of the bare "not in TCP mode" reply may take up to 5 s mid-session.

## Orchestrator's rulings on M4 packages (2026-11-17)

- T4.1, T4.2, T4.3 and T4.4 as built are accepted, with the rulings below.
- **Stop sequence arming.** A sequence that was unarmed when the latch was set becomes armed as soon as fresh feedback shows the arm moving, and then escalates on the normal schedule counted from that moment. An arm that is seen moving after Stop is never left without escalation.
- **Latched external-control reasons** are named `drag_started_during_session` and `moved_during_session`; the derived-state reasons keep `drag_started_elsewhere` and `moved_elsewhere`.
- `disable_robot` that is the first request on a fresh channel and sees a clean close raises `NotInTcpMode`; the core treats that as "no reply" for a disable and confirms from feedback.
- Outside `disable`, a `no_reply` to an operation's own command fails the operation with `link_lost`. When the feedback link drops, the session reset fails the pending operation with `link_lost` (T4.6).
- `OperationKind` the Enum (operations) maps to the snapshot's literal through `.value` (T4.6).
- Control lock: while a take-over is pending, the current holder may still command (the halt is what stops it); a token used on a different robot is void with `other_action`; the web layer must not call `on_disconnect` for a client whose connection was replaced.
- T4.6 as built is accepted. A dashboard loss caused by a disable's own missing reply is the same session reset, not a second one (the epoch rises by one). A session reset caused by external control or by the Stop sequence's disable rung fails a pending operation with `link_lost`. `clear_stop` with no latch answers `state_refused` where the table refuses it and `not_latched` only where the guard applies. `OperationView.started_ms` is raw `perf_counter` milliseconds in the core; the API subtracts the server start (T4.8). The property "nothing but Stop-class commands while latched" is wrong as worded: `enable` and `disable` are allowed in `STOP_LATCHED`, per the table.
- T4.7, T4.8 and T4.9 as built are accepted. `frontend/src/api/types.ts` may hold pure aliases of generated types. `install_exit_handlers` returns the console handler, and `console_handler`, `CONSOLE_EVENTS` and the `CTRL_*_EVENT` names are public for tests. During the exit sequence a `busy` or `stop_in_progress` refusal of the automatic disable is retried every 20 ms inside its 1.5 s step; any other refusal ends the step for that robot. **Known limit:** Windows may not deliver log-off and system-shutdown events to this process, so only Ctrl+C, closing the window and a termination signal are relied on to disable the robot on exit; the operator guide must say to disable the robot before logging off or shutting Windows down. Stop is exempt from the "shutting down" refusal.
- **Stale data is never "at rest".** Feedback counts as fresh only while the feedback link is up; once the stream is lost nothing is treated as motionless (Stop sequence, clear stop, take over, idle disable, shutdown, external-control detection). `sent_to_robot` is true only with `power` and both links up.
- `clear_stop` while a Stop sequence is latched and not yet at rest answers `stop_in_progress` in every state, including states where the table refuses the command (`motion.md` 12 wins over the table's plain refusal).

## Orchestrator's rulings after the Phase 1 and 2 review (2026-11-17)

The reviewer found Phase 1 ready and Phase 2 not ready. These rulings resolve its findings and are binding.

1. **Stop ends a pending operation.** When the Stop latch is set, any pending operation fails at once with code `stopped`, its queued commands are dropped, and no `Continue()` or other non-Stop command it would have sent reaches the robot. While latched, the only commands sent are the Stop sequence's own and those of an operation the operator starts afterwards and the table allows.
2. **Enable needs the robot's acceptance.** An `enable` succeeds only after `EnableRobot` (and `Continue()`, if sent) was sent and answered with ErrorID 0, and then the feedback condition held for its hold time. A rejected or unsent `EnableRobot` fails the operation with `rejected`; its command job is never dropped unsent. The same applies to `power_on`, `disable` (apart from the specified no-reply case) and `clear_error`.
3. **Reserved Stop connection.** It is marked up only after a `RobotMode()` answer, is polled like the main link, and a Stop command that fails on it is re-queued at the front of the main worker.
4. **"At rest" needs steady angles too.** The arm is at rest only when the reported joint speeds are below the threshold AND no joint angle has changed by more than 0.05 deg over the last 200 ms. The Phase 2 robot checklist compares reported joint speeds with the measured change in angle.
5. **Client ids are secrets.** A client's full id is never sent to any other client: `control_state` and lock events carry the holder's label and `you_hold`, and the holder's id only to the holder itself (null for everyone else).
6. **Stop is lenient about its body.** The latch is set before the request body is validated; an over-long `reason` is truncated and unknown fields, or an unreadable body, are ignored.
7. **Any external mode during a session latches.** Modes 2, 8 and 11 seen while "enabled by this session" is true latch external control like the specified cases, so the session flag cannot survive them.
8. **Stop commands after a reconnect** are sent only if the Stop sequence has not reached `at_rest`.
9. **The command table governs a latched Stop.** `core.md` 7.3 allows `clear_stop`, `enable` and `disable` in `STOP_LATCHED` (under their guards), and the UI offers exactly those. Browser test E21 in `M4-phase2-control.md` is corrected to: Clear Stop, Enable and Disable follow the command table; every other lock control is disabled.
10. **Where the speed check is done.** Phase 2 never moves the arm, so its checklist only confirms that the reported joint speeds read zero (within 0.25 deg/s) while the arm is still, and that "at rest" is shown. The comparison of reported speed against the measured change in angle on a moving arm is the first check of Phase 3, at the lowest speed, and Phase 3 does not pass without it.
11. **Stop never cancels a pending disable** (amends ruling 1). On an accepted Stop, a pending operation of any kind other than `disable` fails with `stopped` and its queued commands are dropped. A pending `disable`, whether started by the operator, the idle timer or the exit path, continues and ends by its own rules, because disabling is the safe direction.
12. **Names chosen for ruling 7:** the latched reasons are `mode_brake_open_during_session` (mode 2), `mode_recording_during_session` (mode 8) and `mode_jog_during_session` (mode 11).
13. **Answered before success** (ruling 2) covers every command of every operation, including `GetErrorID` in `clear_error` and `Continue` in `clear_stop`. A command dropped at a link loss is reported as `unsent` and fails its operation with `rejected`, or `link_lost` when the dashboard link is down. An unanswered `DisableRobot` on the reserved Stop connection is not resent, since no reply is normal for a disable.
14. **Browser test E21, completed** (extends ruling 9). While Stop is latched the UI enables exactly what the command table allows: Clear Stop, Enable, Disable and the speed setting (`set_speed` is allowed in every state), and saving the payload, which sends nothing to the robot. Power On and Clear Errors are disabled.
15. **Browser tests, accepted as written by the tester:** E05 expects the link-loss text of `core.md` 4.2 (closed or refused), not the silent-stream text; E18 measures the 250 ms ping bound during a self-test, since pings are 1 s apart otherwise; E16 allows the Stop button in the Stop region from Phase 2; E27 accepts "no longer valid" for an expired confirmation; E28 runs the fake robot as its own process so it outlives the server.
16. **The page raises no console error on load**, which includes a missing icon: the UI ships its own icon file.

## Orchestrator's rulings after the second Phase 2 review (2026-11-17)

The second review found all eight original findings closed and Phase 2 still not ready, for two small reasons. These rulings are binding.

17. **Only a command that was sent can count as answered.** "No reply is normal for a disable" applies only to a `DisableRobot` that was actually written to the connection. A command whose send failed is `unsent`, for every kind of operation. An unsent `DisableRobot` is put back at the front of the queue and sent after the reconnect while its operation is still pending; on the reserved Stop connection it is handed to the main worker like any other failed Stop command. The idle timer starts a new disable while its condition still holds, and the exit path retries an unsent disable within its time budget; neither gives up after one unsent attempt.
18. **Failure code of an unsent command:** `link_lost` when the dashboard link is down, for every kind of operation including disable; `rejected` otherwise.
19. **Ruling 8 applies to every route onto the main queue:** a Stop command handed over from the reserved connection is dropped, not sent, if the Stop sequence has already reached at rest or the latch is clear.
20. **Stop latches before the request body is read,** not merely before it is validated. The reason is recorded afterwards if the body arrives.
21. **Staleness under a busy page.** After a tick that ran late, the page skips that one verdict instead of moving arrival times forward, so a real loss of data shows within the specified time plus one tick, and steady load cannot stretch detection.
22. **Clear Stop may send `Continue()`.** In the robot-day checklist a `Continue()` after Clear Stop is expected; only a `Continue()` between Stop and Clear Stop is a failure.
23. **Two speeds, two names.** The controller's own value is shown as "Robot speed ratio"; the dashboard's setting for the moves it commands is "Dashboard move speed". Neither is ever called just "Speed".
24. **Joint current has no stated unit** in the specification or the vendor guide, so it is shown as the controller's raw value until a robot test establishes the unit.
25. **Narrow windows.** The page's baseline is 1280 px wide. Below that it scrolls sideways and the fixed Stop region covers part of the top bar. This is a known limit; the bench PC's display is wider.
26. **The idle timer retries after every failure.** A failed idle disable, whatever its failure code (including `rejected`), is tried again while the idle condition still holds, no sooner than 30 s after the failed attempt. The notice to the operator is still given once per period of absence.
27. **Ruling 21, corrected bound:** with late ticks a real loss shows within the stale limit plus two actual tick intervals (not one).
28. **A stalled stream is declared only after a receive found nothing.** The feedback reader's limits ("no byte for 0.25 s", and the 1.0 s limit for the first byte) measure the robot's silence, not the reader's own delay. When a deadline has passed, the reader first makes one receive that does not wait; only if that returns nothing is the link declared `stream_stalled` (or the first-byte failure). Data that was already waiting is processed normally and the deadline starts again from that receive. The same principle applies to every other link limit in the core that is checked before a receive.
29. **Counters on a starved machine.** `backlog_events` counts every read cycle with three or more packets and plot gaps mark every return from stale, so a starved machine legitimately produces more of both. Browser tests assert "at least one" for an injected fault, and "exactly one" only when not on a shared CI runner.
30. **Ruling 28 as built** also covers dashboard reply timeouts (one receive that does not wait when the reply deadline has passed; a robot that keeps sending bytes cannot hold a request open). Known side effect, accepted: a reader delay over 1.0 s is counted as a controller clock step (`clock_steps`) and empties the 30 s base window; the newest packet restores the base.
31. **The server runs above normal priority on Windows.** The server and the browser share one PC, and a busy browser must not starve the threads that read the robot and pace commands; `core.md` 13 already names raising priority as the first remedy when the timing self-test fails. At start the server sets its own process priority class to the one configured in `server.process_priority` (`normal`, `above_normal` or `high`; default `above_normal`; never real-time). A simulator process that the server itself starts (`--sim`) is given the same class, because it stands in for the robot's controller. On other systems the setting is accepted and does nothing. A failure to set it is logged as a warning and is never fatal. The value in force is shown by `doctor`, recorded in the self-test result and in the diagnostics bundle.
32. **A reply that arrives after its limit is late** (clarifies ruling 28): the non-waiting receive rescues a reply that arrived in time while the requesting thread was delayed; a reply that arrived after the limit is a timeout even if it is waiting when the thread runs again.

## After the fourth review (2026-11-17)

The fourth review (changes since the third: idle retry, constant-time steady-angle check, reader and reply limits, process priority, the corrected Phase 2 checklist) found Phase 1 and Phase 2 ready for the real robot, with nothing blocking. Its low findings:

- L1 (checklist, check 9: a command's Log line is written when its reply arrives): fixed in `docs/robot-day.md`.
- F4 (follow-up, before Phase 3 is reviewed): the idle notice "The arm has been disabled." is published when the disable is accepted, not when it succeeds; publish it on success.
- F5 (follow-up, before Phase 3 is reviewed): after a reader delay over 1 s the tracker clears its base window, so the lag check cannot see staleness in that one cycle; when the host was late and not the controller's clock, keep the base window.
- F6 (follow-up, before the Phase 3 robot test): `check_speeds.py` in the checklist uses `host_time_s`; packets read in one burst share a host time, so the moving-arm comparison must use the controller's own timestamps.
- Ruling 32, restated: a reply that arrived after its limit is rejected when the requesting thread was already waiting for it; if the thread was delayed before it started waiting, a late reply found by the one non-waiting receive is accepted, which is harmless because it is that command's own reply.

## Orchestrator's rulings on M5 as built (2026-11-17)

33. **T5.1, acceptance (3), amended: a partial command may reach the wire before the close.** The motion client makes one send that does not wait; if the system takes only part of the command, the client closes the connection at once and raises `ConnectionClosed` (with `sent=True`). The requirement "whole commands plus nothing" is replaced by: (a) the send never blocks; (b) after a partial send no further byte is ever written on that connection; (c) what the peer has received is whole commands followed by at most one incomplete command that does NOT contain its closing parenthesis (the parenthesis is the command's last byte, so a partial send cannot include it, and the vendor's protocol executes a request only when it ends at `)`); (d) the caller treats the exception as the loss of the motion link. A full send buffer means the controller has not read tens of thousands of commands, which is itself a fault. No platform-specific buffer query is used.
34. **T5.1, names and choices accepted as built:** `drain` returns error replies and counts them (the motion loop decides what a rejected `ServoJ` means); a frame that says the robot is not in TCP mode is returned as an error reply with `error_id` -1; an empty frame is skipped; `send` and `drain` on a closed client raise `ConnectionClosed`; replies parsed in the same read as an end-of-stream are counted and then `ConnectionClosed` is raised.
35. **T5.4, refusal order of a motion start, amended:** the lock, sync and lateness checks come first; `MotionRegistry.begin` is called last and keeps its own order: a reused id answers `bad_message`, then `motion_active`. A reused id from a client that also fails an earlier check gets the earlier code.
36. **T5.4, remembered ids are bounded:** the registry remembers the ids of the most recent 4096 well-formed starts (accepted or refused, all robots), oldest forgotten first; an active motion's id is never forgotten while it is active. Nothing in the server grows without bound.
37. **T5.4, accepted as built:** malformed arguments to `begin` answer `bad_message`; `effective_ns(t_rx_ns, age_ms)` rounds the age up, so the result is never later than the receive time less the age.
38. **T5.3, stop during acceleration (criterion 3 amended):** after `begin_stop` the speed never exceeds the profile's own limit `v_s`; it may rise above the speed it had at `begin_stop` only as far as bringing the acceleration to zero within the jerk limit requires.
39. **T5.3, gimbal-lock threshold:** `motion.md` 14.1's `1 - 1e-9` is replaced by `1 - 1e-12`, so the band in which the simplified rule applies is about 0.00008 deg wide and its reproduction error is far below `FK_ANGLE_TOL_DEG`. Measured: at most 0.00016 deg inside the band, 1.3e-9 deg just outside. Near the lock the same orientation has more than one angle triple (the product and the fake robot may choose differently), so orientations are always compared as rotations (the angle between them), never angle by angle.
40. **T5.3, accepted as built:** `path_limits` raises `ValueError` for a path shorter than `MIN_PATH_DEG` and the caller ends the motion as `arrived`; `backend/control/rotation.py` is independent of the preflight's `backend/tools/rotation.py` (the control layer may not import the tools layer); the motion constants live in `backend/control/path.py`; a zero-length path is finished at once.
41. **T5.2, the guard never raises at run time.** When no angle can be both inside the guard window and allowed (the arm is measured further than the window beyond the previous target, outside the allowed range), or a measured position or previous target is not finite, `apply_guard` returns a `GuardResult` with `abort` true and no target; the motion loop stops the motion with the guard fault and sends nothing. `ValueError` is only for programming and configuration errors. A non-finite generated angle is replaced by the previous target, clamped and limited, and reported as violated.
42. **T5.2, tool-speed monitor:** its constructor takes the configured tool-speed cap (`cap_mm_s`) and applies the 1.20 factor itself.
43. **Imports inside a layer package are absolute** (`from backend.safety.limits import ...`), as everywhere else; the layering test allows a package to import itself.
44. **T5.2, thresholds must be consistent:** a `Thresholds` whose tracking window is not strictly smaller than the guard window at every speed up to the joint speed ceiling is refused.
45. **T5.2, accepted as built:** a latched Stop at a motion's start is a hard refusal; the tracking monitor counts consecutive ticks on which any joint is over; the stall monitor decides nothing before its 21st update and the settle detector needs 8 fresh samples; `excess_deg` is the largest difference over all joints; caps are clamped to their ceilings; `jog_goal` compares exactly.
46. **T5.5, the fake robot's `ServoJ` follower, accepted as built.** The choices the tester made where `fake-robot.md` was silent stand: an arm created enabled counts as enabled since `ClearError`; "queue running" means the queue flag only; `servoj_total` counts every `ServoJ` received; an overspeed command names the lowest joint over the limit and is answered OK; a parse error names the 1-based argument position; a limit alarm is raised only when a step moves outward past the limit; a discard by a command takes effect when the command is executed. New controls, faults and snapshot fields are listed in the tester's report and belong in `fake-robot.md` (follow-up F7).
47. **What the follower assumes about the real controller is unverified.** How the real controller follows `ServoJ` targets (its lag, its behaviour when commands stop arriving, its overspeed and limit alarms and their numbers, whether it answers `ServoJ` at all) is modelled from the public guide, not measured. The Phase 3 robot checklist and the characterisation tool (T5.8) exist to measure exactly these on the real arm, at the lowest speed, before anything else in Phase 3 is trusted.
48. **T5.9, no key ever starts motion, a Cartesian step included.** Jog buttons move only while a pointer holds them; a step button reacts to a real pointer press only. Enter, Space, any other key, and a click with no pointer press behind it start nothing and request no plan. Controls that move nothing keep normal keyboard behaviour. Accepted as built: the Show/Hide control for configured joint limits, plan polling every 100 ms with a 2 s deadline, exactly one `motion_stop` per press even when the motion was refused or had ended, and stale feedback and an operation in progress as further reasons to disable the panel.
49. **T5.8, the characterisation tool's two file formats are the contract for T5.10.** `motion.md` 16 names neither the fields of a motion record nor the calibration document. They are as built in `backend/tools/characterise.py` (its module docstring and its reader state them): a motion record carries `kind` ("joint_jog"), `joint` (1 to 6), `direction` (+1 or -1), `speed_fraction`, `end_reason` and `cruise_s` beside the measurements of `motion.md` 16 (the first four may sit under `request`); the calibration document has `format_version` 1, `robot_id`, `host`, `created_utc`, `source_zip`, `coverage`, `measured`, `values` and, once applied, `applied_utc`. T5.10 writes records with exactly these names into `robots/<id>/motion_records.jsonl` of the diagnostics bundle and reads the applied document at server start; if T5.10 needs a field changed, both sides change together. The tool never connects to the robot: it reads a diagnostics bundle and writes a file. `apply` has the phase tool's refusals and does not consult the phase lock, since it moves nothing.
50. **T5.7, the loop bounds its own stopping.** A `stopping` phase that has lasted longer than `STOP_PLANNED_TIMEOUT_S` ends the stream at once: nothing further is sent, the motion ends with the hard fault `stop_overrun`, and the host latches Stop so that the Stop sequence takes over. The time is measured from the tick on which stopping began; a skipped or late tick does not extend it.
51. **T5.7, accepted as built:** a gate failure at a stream's first tick is handled like the same failure mid-stream and a missing sample is a hard `stale_feedback`; a plan whose start is more than `START_TOL_DEG` from the measured position ends with `arm_moved`; a second start while a motion is active is refused with `motion_active`; the 300 ms start-age rule applies to click motions too; `PLAN_SPEED_FACTOR` lives in `backend/control/loop.py`; `run()` starts the ticker and the core decides how the motion link is connected while idle; an unexpected error inside a tick ends the stream with nothing sent; joints are numbered 1 to 6 in fault details; record times are `perf_counter` nanoseconds.
