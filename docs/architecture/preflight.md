# The preflight tool (Phase 0)

`python -m backend.tools.preflight` is the first thing run against the real robot. It connects,
reads, compares, and writes one diagnostics file. It answers four questions:

1. Can this PC talk to the robot, and is the robot in TCP/IP mode?
2. Do we decode the robot's status packets correctly?
3. Are the robot's own kinematics commands fast and consistent enough for straight-line motion
   through our stream (`PLAN.md` decision 32)?
4. What does this controller do in the places the vendor guide leaves open?

It is owned by the implementer (`backend/tools/preflight.py` and the helper modules named in
`docs/tasks/M1-phase0.md`). It uses only the Python standard library and `backend.robot`.

## 1. What it must never do

- **It only reads.** It sends nothing but the seven commands of section 3.
- It never opens the motion port (30003) or any port other than the dashboard and feedback ports it
  was given.
- It never asks the robot for a pose that might be unreachable (section 5, check C12).
- It never clears an alarm, even one it may have caused. It reports it.
- It sends nothing anywhere except to the robot. The diagnostics file is written locally.
- **It never talks to a robot that a server on this PC holds** (M7, follow-up F1;
  `docs/tasks/M7-hardening.md` section 12.1; `CLAUDE.md` rule 2). Before it opens any socket it
  takes the robot lock (`session.md` 3: the lock a server takes when it has a robot that is not
  simulated), the way `reset_check` does.

  | | |
  |---|---|
  | The lock is held by another process | the tool prints the tools' common message for a running server (`tools.md` 1; `session.md` 3) and, on a second line, "Stop the dashboard first. The preflight did not connect to the robot.", opens no connection, writes no diagnostics file, and exits with code 5 |
  | The lock is free | the tool holds it until it has closed its last socket, on every way out: pass, fail, Ctrl+C, an internal error |
  | A server is started while the tool runs | the server is refused by the same lock, with its own "already running" refusal (exit 5) |
  | `--host` is a loopback address (`127.0.0.0/8`, `localhost`, `::1`) | the lock is not taken: a fake robot is not the robot |
  | The checkout lock | never taken: the tool changes nothing in the checkout, and it may be run from another clone |

  The lock is per machine. It cannot see a server on the other machine; rule 2 remains the
  operator's, and the runbook says so at Phase 0. The tool still imports the standard library
  only; for the lock the layering test allows it exactly the two imports of `backend` that it
  allows `setup` and `update` beyond the tools themselves: `backend.session.instance_lock` and
  `backend.core.platform_support`, both of which use the standard library only.

## 2. Command line

```
python -m backend.tools.preflight [options]

  --host HOST                 robot address (default 192.168.5.11)
  --dashboard-port N          default 29999
  --feedback-port N           default 30004
  --capture-seconds S         how long to record feedback, 0.5 to 30 (default 3.0)
  --expect-robot-type N       robot type the feedback must report (default 3, a CR3)
  --out DIR                   where to write the diagnostics file
                              (default: data/diagnostics under the repository root)
  --label TEXT                short name used in the file name; letters, digits, '-' and '_'
                              only, at most 32 characters (default "robot")
  --no-notes                  do not ask the operator questions at the end
  --skip-kinematics           do not run check C12
  --skip-multi-connection     do not run checks C10 and C11
```

- Invalid options exit with code 2 (the standard `argparse` behaviour).
- The first thing the tool does is check `sys.version_info[:2] == (3, 14)`. If not, it prints
  `This tool needs Python 3.14. Found <version>.` and exits with code 3 without connecting.
- The repository root is the directory that contains the `backend` package
  (`Path(backend.__file__).resolve().parent.parent`).

### Exit codes

| Code | Meaning |
|---:|---|
| 0 | No check failed (warnings are allowed). |
| 1 | At least one check failed. |
| 2 | Invalid command-line options. |
| 3 | Wrong Python version. |
| 4 | The checks ran but the diagnostics file could not be written. The report is still printed. |
| 5 | A dashboard server on this PC holds the robot lock (section 1). Nothing was opened and no diagnostics file was written. The exit code every tool uses for a running server (`tools.md` 1). |
| 70 | An unexpected internal error. The console shows one line; the traceback is in the diagnostics file if it could be written. |
| 130 | Interrupted with Ctrl+C. Sockets are closed; no diagnostics file is written. |

No failure mode may print a traceback to the console.

## 3. Allow-list

The tool sends only these commands, exactly as `protocol.md` section 4.1 formats them:

`RobotMode()`, `GetAngle()`, `GetPose()`, `GetErrorID()`, `PositiveSolution(...)`,
`InverseSolution(...)`, `GetTerminal485()`

The check is made on the command name, compared without regard to case, by
`ReadOnlyDashboard` in `backend/robot/dashboard.py`. A command whose name is not on the list raises
`CommandNotAllowed` **before the socket is touched**: nothing is sent, and the connection is left
exactly as it was. The preflight has no other way to send text to the robot.

## 4. Results

Each check produces one or more **findings**. A finding has a stable `code`, a `status`, and a
message for the operator. The check's status is the worst of its findings, in the order
`FAIL` > `WARN` > `PASS` > `INFO` > `SKIP`.

| Status | Meaning |
|---|---|
| `PASS` | The check ran and met its pass mark. |
| `WARN` | Usable, but something should be looked at. |
| `FAIL` | The pass mark was not met. |
| `INFO` | A recorded fact with no pass mark. |
| `SKIP` | Not run; the finding says why. |

Overall verdict: `FAIL` if any check failed; otherwise `PASS_WITH_WARNINGS` if any warned;
otherwise `PASS`. The exit code is 1 for `FAIL` and 0 otherwise.

Messages are ASCII, one or two sentences, and tell the operator what to do when there is something
to do. `{...}` below marks a value filled in at run time. Codes are binding; tests check them.
Message wording should be used as written.

Two skip codes are shared by all checks:

- `skipped.dependency` — "Skipped because {check id} did not pass."
- `skipped.no_dashboard` — "Skipped because the dashboard connection was lost."

## 5. The checks

The checks are numbered in report order. They run in the order of section 6, which is different,
because the feedback connection is closed before the long dashboard-only checks.

### C01 Environment

Always runs. `INFO env.ok`: "Preflight {version} on Python {python} ({platform})."

### C02 Dashboard connection

Open a TCP connection to `{host}:{dashboard_port}` with a 3.0 s timeout.

| Code | Status | When | Message |
|---|---|---|---|
| `dashboard.connected` | PASS | connected | "Connected to {host}:{port}." |
| `dashboard.refused` | FAIL | connection refused | "The robot at {host} refused a connection on port {port}. Check that the robot is powered on and has finished starting." |
| `dashboard.timeout` | FAIL | no answer in 3 s | "No answer from {host} on port {port} within 3 seconds. Check the network cable, that this PC has a 192.168.5.x address, and that the robot is powered on." |
| `dashboard.unreachable` | FAIL | any other connect error | "Could not connect to {host}:{port}: {reason}." |

If this fails, C03, C08, C09, C10, C12 and C14 are skipped (`skipped.dependency`). The feedback
checks still run.

### C03 TCP mode

Send `RobotMode()` with a 2.0 s timeout.

| Code | Status | When | Message |
|---|---|---|---|
| `tcp_mode.ok` | PASS | ErrorID 0 and a value from 1 to 11 | "The robot is in TCP/IP mode. Robot mode {mode} ({mode name})." |
| `tcp_mode.closed` | FAIL | `NotInTcpMode`, form A | "The robot accepted the connection and closed it without answering. It is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, close DobotStudio Pro, and run this again." |
| `tcp_mode.refused_by_controller` | FAIL | `NotInTcpMode`, form B | "The robot answered that it is not in TCP mode or is still starting. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, close DobotStudio Pro, and run this again." |
| `tcp_mode.no_reply` | FAIL | timeout with no bytes received | "The robot did not answer within 2 seconds." |
| `tcp_mode.bad_reply` | FAIL | malformed reply, echo mismatch, or another non-zero ErrorID | "The robot's answer could not be understood: {detail}." |
| `tcp_mode.unexpected_value` | FAIL | ErrorID 0 but the value is not 1 to 11 | "The robot reported mode {value}, which is not a known mode." |

If this fails, C08, C09, C10, C12 and C14 are skipped (`skipped.dependency`).

### C04 Feedback connection

Open a TCP connection to `{host}:{feedback_port}` with a 3.0 s timeout. Codes
`feedback.connected` (PASS), `feedback.refused`, `feedback.timeout`, `feedback.unreachable` (FAIL),
with the same messages as C02 for that port. If it fails, C05, C06, C07, C08, C11, C12 and C13 are
skipped.

### C05 Feedback stream

Wait up to 1.0 s for the first byte. From the first byte, read the feedback connection for
`capture_seconds`. Every byte received is kept for the diagnostics file, with the receive time and
size of each chunk. The bytes are fed to the resynchroniser of `protocol.md` section 6.5. Reading
stops early if the connection closes, or if no byte arrives for 0.25 s after the first one (the
nominal gap is 8 ms, so a quarter of a second without data is a stall).

Statistics (all go into `details`):

| Name | Definition |
|---|---|
| `bytes_received`, `chunks` | totals |
| `packets_valid` | valid packets emitted |
| `bytes_discarded_before_first_packet` | bytes dropped before the first valid packet |
| `bytes_discarded_later` | bytes dropped after it |
| `resync_events` | as defined in `protocol.md` 6.5 |
| `host_rate_hz` | `(packets_valid - 1) / (seconds between the receive times of the first and last packet)`; null with fewer than 2 packets or a zero interval |
| `controller_delta_ms` | min, median and max of the differences between consecutive `timestamp_ms`, and how many differ from 8 |
| `host_gap_ms_max` | the longest time between two chunks |
| `clock_drift_ms` | host time elapsed minus controller time elapsed between the first and last packet |

Every finding that applies is reported, with one exception: when there is no valid packet at all,
only the first matching row of the first four is reported.

| Code | Status | When | Message |
|---|---|---|---|
| `feedback.silent` | FAIL | no byte within 1.0 s of connecting | "Port {port} accepted the connection but sent nothing. Close DobotStudio Pro and any other program connected to the robot, then run this again." |
| `feedback.closed` | FAIL | the connection closed during the capture | "The robot closed the status connection after {packets} packets. Close DobotStudio Pro and any other program connected to the robot, then run this again." |
| `feedback.stalled` | FAIL | bytes arrived, then nothing for 0.25 s | "Status packets stopped after {packets} packets." |
| `feedback.no_valid_packet` | FAIL | bytes arrived but no valid packet | "Received {bytes} bytes but no valid status packet. The packet format is not the one this software expects." |
| `feedback.corrupt` | FAIL | `bytes_discarded_later` is more than 1% of `bytes_received` | "{bytes} bytes of the status stream were not valid packets." |
| `feedback.resynced` | WARN | `bytes_discarded_later` is above zero but at most 1% | "The status stream lost alignment {events} time(s) and recovered." |
| `feedback.misaligned_start` | WARN | `bytes_discarded_before_first_packet` is above zero | "The status stream started in the middle of a packet ({bytes} bytes skipped)." |
| `feedback.rate_off` | WARN | `host_rate_hz` is outside 112.5 to 137.5 | "Status packets arrive at {rate} per second; 125 was expected." |
| `feedback.period_off` | WARN | the median of `controller_delta_ms` is not 8 | "The robot's packet timestamps advance by {median} ms; 8 was expected." |
| `feedback.ok` | PASS | none of the above | "{packets} valid status packets at {rate} per second." |

If there is no valid packet, C06, C07, C08, C11, C12 and C13 are skipped.

### C06 Robot type

Uses the newest valid packet. `PASS robot_type.ok`: "Robot type {value} ({model})." when it equals
`--expect-robot-type`; otherwise `FAIL robot_type.unexpected`: "The robot reports type {value}
({model}); {expected} ({expected model}) was expected. This software is configured for a different
robot."

### C07 State

Uses the newest valid packet. Always reports `INFO state.snapshot`: "Mode {mode} ({name}), enabled
{0|1}, alarm {0|1}, speed ratio {speed}%." The check's `details` hold every decoded field of the
packet and the hex of packet bytes 1008 to 1039.

The printed report then lists, one per line: joint angles; tool pose; active user and tool index
and their definitions; payload; digital inputs and outputs as 16 hex digits each; brake byte as
hex; the status bytes; queue running and paused flags; joint temperatures; the quaternion.

Additional findings:

| Code | Status | When | Message |
|---|---|---|---|
| `state.alarm` | WARN | `error_status` is 1 or the mode is 9 | "The robot has an alarm. See check C09." |
| `state.moving` | WARN | the robot is moving (definition below) | "The robot is moving. Comparisons use loose tolerances and the kinematics probe is skipped. Run this again with the robot at rest." |
| `state.quaternion_missing` | INFO | `actual_quaternion` is all zeros | "This controller does not report the orientation quaternion." |
| `state.quaternion_invalid` | WARN | it is not all zeros and its length differs from 1 by more than 0.001 | "The reported orientation quaternion is not a unit quaternion." |
| `state.frames_nonzero` | INFO | `user_index` or `tool_index` is not 0 | "Active user frame {u}, tool frame {t}. Reported poses are in those frames." |

**Moving** means any of: `max(|qd_actual_deg_s|) > 0.5`; `robot_mode` is 7 or 11; `running_status`
is 1; `jog_status` is 1.

The speed limit is the rest speed of `core.md` (0.5 deg/s). It was 0.05 deg/s until the first
robot day (2026-12-02, BOARD.md ruling 208): this robot reports the speed of a joint that stands
still, enabled or disabled, in steps of 0.0544 deg/s, as 0, one step or two steps to either side
(742 packets, positions constant within 0.0003 deg), so a limit of 0.05 deg/s called a still
arm moving in about one packet of three and the kinematics probe never ran.

### C08 Decoding cross-check

Needs C03 passed and a valid packet. This is the check that proves the packet layout.

1. Read, without blocking, everything already waiting on the feedback connection
   (`PacketStream.drain`). This empties any backlog, so the packets read next are current.
2. Send `GetAngle()`. Then read feedback for 100 ms and take the newest valid packet received in
   that time. Compare the reply with that packet's `q_actual_deg`: the error is the largest
   absolute difference over the six joints.
3. Send `GetPose()`. Then read feedback for 100 ms and take the newest valid packet. Compare with
   its `tool_vector_actual`: the position error is the straight-line distance in mm; the angle error
   is the largest of the three wrapped differences, where the wrapped difference of `a` and `b` is
   `((a - b + 180) mod 360) - 180` in absolute value.

| Robot | Joint tolerance | Position tolerance | Angle tolerance |
|---|---|---|---|
| at rest | 0.01 deg | 0.05 mm | 0.01 deg |
| moving | 2.0 deg | 20.0 mm | 2.0 deg |

| Code | Status | When | Message |
|---|---|---|---|
| `cross_check.ok` | PASS | at rest and within tolerance | "The status packets decode correctly: joints agree within {j} deg, pose within {p} mm and {a} deg." |
| `cross_check.moving` | WARN | moving and within the loose tolerance | "The robot was moving, so the comparison is only approximate. Run this again with the robot at rest." |
| `cross_check.joints_differ` | FAIL | joint error above tolerance | "Decoded joint angles differ from the robot's own answer by {j} deg. The packet layout is not the one this software expects. Do not go on to the next phase." |
| `cross_check.pose_differs` | FAIL | position or angle error above tolerance | "The decoded tool pose differs from the robot's own answer by {p} mm and {a} deg. Do not go on to the next phase." |
| `cross_check.query_failed` | FAIL | either command failed | "The robot did not answer {command}: {detail}." |
| `cross_check.no_packet` | FAIL | no valid packet arrived in one of the 100 ms windows | "No status packet arrived to compare with the robot's answer." |

### C09 Alarms

Needs C03 passed. Send `GetErrorID()` and describe each id with the vendor tables
(`protocol.md` section 9).

| Code | Status | When | Message |
|---|---|---|---|
| `alarms.none` | PASS | all seven lists are empty | "No alarms." |
| `alarms.present` | WARN | any id is present | "The robot has {n} alarm(s):" followed by one line per alarm: "controller {id}: {description}" or "joint {j} servo {id}: {description}", and the vendor's suggested solution when it is not empty |
| `alarms.flag_mismatch` | WARN | the lists are non-empty but the newest packet has `error_status` 0, or the reverse | "The alarm list and the status packet disagree about whether there is an alarm." |
| `alarms.table_missing` | WARN | the vendor tables could not be read | "The alarm tables could not be read; alarms are shown as numbers only." |
| `alarms.query_failed` | FAIL | the command failed | "The robot did not answer GetErrorID(): {detail}." |

### C10 Second dashboard connection

Needs C03 passed. Skipped with `SKIP multi.skipped_by_flag` under `--skip-multi-connection`.
It records whether the controller serves two dashboard clients, which decides whether the server
can keep a separate connection for Stop.

1. With the first connection (A) still open, open a second (B) to the dashboard port.
2. Send `RobotMode()` on B, then `RobotMode()` on A.
3. Close B.

| Code | Status | When | Message |
|---|---|---|---|
| `multi.dashboard.both_work` | INFO | both answered | "The robot serves two dashboard connections at once." |
| `multi.dashboard.second_rejected` | INFO | B could not connect, was closed, or did not answer; A answered | "The robot serves only one dashboard connection; a second one is turned away." |
| `multi.dashboard.first_dropped` | WARN | A did not answer afterwards, and a fresh connection then works | "Opening a second dashboard connection made the robot drop the first." |
| `multi.dashboard.lost` | FAIL | A did not answer and a fresh connection does not work either | "The dashboard connection was lost and could not be reopened." |

After `first_dropped` the fresh connection replaces A. After `lost` every remaining dashboard check
is skipped with `skipped.no_dashboard`.

### C11 Second feedback connection

Needs at least one valid packet in C05. Skipped with `SKIP multi.skipped_by_flag` under
`--skip-multi-connection`. With the first
feedback connection (A) still open, open a second (B) and for 0.5 s read both in turn with a 50 ms
timeout each, counting valid packets on each.

| Code | Status | When | Message |
|---|---|---|---|
| `multi.feedback.both_work` | INFO | each delivered at least 10 valid packets | "The robot serves two status connections at once." |
| `multi.feedback.second_rejected` | INFO | B could not connect, closed, or delivered none; A delivered at least 10 | "The robot serves only one status connection; a second one gets nothing." |
| `multi.feedback.first_dropped` | WARN | A closed or delivered none while B was open | "Opening a second status connection interrupted the first." |

Both feedback connections are closed after this check.

### C12 Kinematics probe (decision 32)

This is the probe that decides whether straight-line motion can be planned with the robot's own
kinematics commands. **Every pose it asks about is computed from joint angles close to the arm's
current ones, so every pose is reachable by construction.** It widens gradually and stops at the
first error.

Skipped, with these codes, when it cannot be trusted or is not wanted:

| Code | When |
|---|---|
| `kinematics.skipped_by_flag` | `--skip-kinematics` |
| `skipped.dependency` | C03 did not pass, or C08 failed or was skipped |
| `kinematics.skipped_alarm` | C07 or C09 found an alarm |
| `kinematics.skipped_moving` | the robot is moving |
| `kinematics.skipped_frames` | `user_index` or `tool_index` is above 9 |

Inputs, all from the packet used in step 3 of C08: `q0` = `q_actual_deg`, `P_fb` =
`tool_vector_actual`, `u` = `user_index`, `t` = `tool_index`. Pose errors are measured as in C08.

Procedure:

1. Record `RobotMode()` and `GetErrorID()` as the state before the probe.
2. **Forward.** `P0 = PositiveSolution(q0, u, t)`. Compare `P0` with `P_fb`.
3. **Inverse.** `Q0 = InverseSolution(P0, u, t, seed = q0)`. Compare `Q0` with `q0` (largest
   absolute joint difference).
4. **Neighbours.** For each step `d` in 0.5, 1.0, 2.0, 5.0 deg, in that order; for each joint `j`
   from J1 to J6; for each sign `+`, then `-`:
   - `q'` is `q0` with joint `j` changed by `+d` or `-d`.
   - Skip this neighbour if it moves the joint outward near the end of its range: that is, if
     `|q'[j]| > |q0[j]|` and `|q'[j]|` is above 170 deg (150 deg for J3). Count it in
     `neighbours_skipped`.
   - `P' = PositiveSolution(q', u, t)`.
   - `Q' = InverseSolution(P', u, t, seed = q0)`.
   - `P'' = PositiveSolution(Q', u, t)`.
   - Record the round-trip error (`P''` against `P'`), the joint difference (`Q'` against `q'`),
     and the distance of `P'` from `P0`.
5. Record `RobotMode()` and `GetErrorID()` as the state after the probe.
6. From the transcript, compute the median, 95th percentile and maximum reply time in ms of all
   `PositiveSolution` calls and of all `InverseSolution` calls.

**Stop rule.** If any probe command (steps 2 to 4) is rejected, times out, or returns a malformed
reply, the probe sends no further kinematics command. It goes straight to step 5 (reconnecting once
if the connection was closed) and reports `kinematics.command_error`.

At most 146 kinematics commands are sent (2 + 4 x 12 x 3).

| Code | Status | When | Message |
|---|---|---|---|
| `kinematics.fk_mismatch` | WARN | step 2 error above 0.05 mm or 0.01 deg | "PositiveSolution for the current joint angles differs from the reported pose by {p} mm and {a} deg." |
| `kinematics.ik_mismatch` | WARN | step 3 difference above 0.01 deg | "InverseSolution for the current pose differs from the current joint angles by {j} deg." |
| `kinematics.roundtrip_mismatch` | WARN | any round-trip error above 0.05 mm or 0.01 deg | "Inverse then forward kinematics does not return to the same pose: worst error {p} mm and {a} deg over {n} poses." |
| `kinematics.other_branch` | WARN | a round trip was within tolerance but its joint difference was above 0.01 deg | "InverseSolution returned a different arm configuration from the one asked for in {n} of {total} cases." |
| `kinematics.too_slow` | WARN | the median reply time of either command is above 10.0 ms | "The kinematics commands are too slow for planning: median {fk} ms forward and {ik} ms inverse (10 ms allowed)." |
| `kinematics.command_error` | WARN | the stop rule fired | "The probe stopped at its first error: {command} gave {detail}. {n} commands had been sent." |
| `kinematics.alarm_raised` | FAIL | the state after the probe has an alarm id that the state before did not, or the mode became 9 | "The robot raised an alarm during the probe: {alarms}. It has not been cleared, because this tool never changes the robot." |
| `kinematics.ok` | PASS | none of the other C12 findings except `kinematics.other_branch` | "The robot's kinematics commands agree with its reported pose within {p} mm and {a} deg over {n} poses. Median reply time {fk} ms forward, {ik} ms inverse." |

The report also sets `decision_32`, by finding code rather than by status:

- `"not_usable"` if any of `kinematics.fk_mismatch`, `kinematics.ik_mismatch`,
  `kinematics.roundtrip_mismatch`, `kinematics.too_slow`, `kinematics.command_error` or
  `kinematics.alarm_raised` was reported;
- `"unknown"` if the check was skipped;
- `"usable"` otherwise (`kinematics.ok`, with or without `kinematics.other_branch`).

Orchestrator's decision: the five findings that only mean "straight-line motion cannot be planned
this way" are warnings, because nothing is wrong with the robot and Phases 1 to 3 do not need
them. Their messages must end with: "Straight-line motion will be unavailable." Only
`kinematics.alarm_raised` fails the run, because then the probe itself disturbed the robot.

### C13 Orientation convention

Information for the later planner. Uses the newest valid packet from C08, or from C05 if C08 did
not run. Skipped with `INFO orientation.quaternion_missing` if `actual_quaternion` is all zeros.

Compute a quaternion from the packet's `(rx, ry, rz)` under each hypothesis and compare with the
reported `actual_quaternion` (normalised). Two quaternions match when the smaller of `|a - b|` and
`|a + b|` (Euclidean length of the four-component difference) is at most 0.001.

| Hypothesis | Rotation matrix |
|---|---|
| `xyz_fixed` | `R = Rz(rz) · Ry(ry) · Rx(rx)` |
| `zyx_fixed` | `R = Rx(rx) · Ry(ry) · Rz(rz)` |

with the elementary rotations

```
Rx(a) = [[1, 0, 0], [0, cos a, -sin a], [0, sin a, cos a]]
Ry(a) = [[cos a, 0, sin a], [0, 1, 0], [-sin a, 0, cos a]]
Rz(a) = [[cos a, -sin a, 0], [sin a, cos a, 0], [0, 0, 1]]
```

| Code | Status | When | Message |
|---|---|---|---|
| `orientation.xyz_fixed` | INFO | only the first matches | "The reported angles are consistent with rotations about fixed X, then Y, then Z." |
| `orientation.zyx_fixed` | INFO | only the second matches | "The reported angles are consistent with rotations about fixed Z, then Y, then X." |
| `orientation.ambiguous` | INFO | both match | "This pose cannot tell the two angle conventions apart." |
| `orientation.none` | WARN | neither matches | "The reported angles match neither expected convention." |

One pose is an indication, not proof; the server verifies the convention continuously later.

### C14 Flange RS485 settings

Needs C03 passed. Send `GetTerminal485()`.

| Code | Status | When | Message |
|---|---|---|---|
| `terminal485.ok` | INFO | the reply is 115200, N, 1 | "Flange RS485: 115200 baud, no parity, 1 stop bit, as the gripper expects." |
| `terminal485.unexpected` | WARN | any other values | "Flange RS485 is set to {baud} baud, parity {parity}, {stop} stop bit(s). The gripper expects 115200, N, 1." |
| `terminal485.unsupported` | INFO | ErrorID -10000 | "This controller does not support GetTerminal485 (it needs version 3.5.7)." |
| `terminal485.query_failed` | WARN | any other failure | "The robot did not answer GetTerminal485(): {detail}." |

### C15 Operator notes

Runs unless `--no-notes` is given or standard input is not a terminal
(`sys.stdin.isatty()` is false); then `INFO notes.skipped`. Otherwise the tool prints the lead-in
"A few values only you can read. Press Enter to skip any of them." and asks, in this order:

| Key | Prompt |
|---|---|
| `controller_version` | "Controller version shown in DobotStudio Pro: " |
| `joint_limits` | "Joint limits J1 to J6 from DobotStudio Pro (for example: J1 -360..360, J2 -135..135, ...): " |
| `jog_settings` | "Jog speed settings in DobotStudio Pro: " |
| `playback_settings` | "Playback speed settings in DobotStudio Pro: " |
| `other` | "Anything else worth recording: " |

Answers are stored as given (trimmed). Then `INFO notes.recorded`.

## 6. Order of execution

The tool is single-threaded. The feedback connection is open only while it is being read, because
an unread feedback socket fills up and then delivers stale packets.

1. C01.
2. C02: connect the dashboard. C03.
3. C04: connect feedback. C05: capture.
4. C06 and C07, from the newest packet of the capture.
5. C08 (feedback is read around each query).
6. C11.
7. **Close every feedback connection.**
8. C09.
9. C10.
10. C12.
11. C13 (computed, no I/O).
12. C14.
13. Close the dashboard connection.
14. C15.
15. Print the summary and write the diagnostics file.

If a dashboard check fails with a transport or protocol error, the connection is closed (that is
the rule of `README.md` section 6) and the tool makes one attempt to open a new one before the next
dashboard check. If that attempt fails, every remaining dashboard check is skipped with
`skipped.no_dashboard`.

## 7. Console output

All output is ASCII. Vendor alarm text can contain other characters (the tables include a
full-width comma), so the console writer replaces every non-ASCII character with `?`
(`text.encode("ascii", "replace").decode("ascii")`). `report.txt` and `report.json` keep the
original text. Prompts are written to standard output and answers are read with
`sys.stdin.readline()`.

Layout:

```
cr3-dashboard preflight {version}
This tool only reads. It never enables, moves or changes the robot.
Target {host}  dashboard port {dp}  feedback port {fp}

[PASS] C02 Dashboard connection: Connected to 192.168.5.11:29999.
[PASS] C03 TCP mode: The robot is in TCP/IP mode. Robot mode 4 (disabled).
...
Result: PASS_WITH_WARNINGS  ({f} failed, {w} warning(s))
Straight-line motion through the stream (decision 32): usable
Diagnostics file: {absolute path}
Please upload this file so the results can be reviewed.
```

One line per finding: `[{STATUS}] {check id} {check title}: {message}`. Extra lines of a finding
(the alarm list, the C07 value listing) are indented by six spaces. Lines appear in check-id order
after all checks have run; while the checks run, the tool prints one progress line per check as it
starts (`... C05 Feedback stream`), so a long capture is not silent.

Check titles: C01 "Environment", C02 "Dashboard connection", C03 "TCP mode", C04 "Feedback
connection", C05 "Feedback stream", C06 "Robot type", C07 "State", C08 "Decoding cross-check",
C09 "Alarms", C10 "Second dashboard connection", C11 "Second feedback connection",
C12 "Kinematics probe", C13 "Orientation convention", C14 "Flange RS485 settings",
C15 "Operator notes".

## 8. Diagnostics zip

Written last, to `{out}/preflight-{YYYYMMDD}T{HHMMSS}Z-{label}.zip` (UTC time the tool started).
The directory is created if needed. The zip is written under a temporary name in the same directory
and then renamed with `os.replace`, so a half-written file is never left under the final name.
Compression is `ZIP_DEFLATED`.

| Member | Content |
|---|---|
| `report.txt` | The console summary block (section 7, without the progress lines), UTF-8, LF line endings. |
| `report.json` | Everything in machine-readable form (below). UTF-8, 2-space indent, keys in the order given. |
| `feedback_raw.bin` | Every byte received on the first feedback connection during C05, in order, unmodified. Empty if none. |
| `feedback_chunks.json` | `{"format_version": 1, "chunks": [[t_ns, n_bytes], ...]}`: for each `recv` during C05, its time and size. |
| `transcript.jsonl` | One JSON object per dashboard exchange, in the order sent (below). |
| `preflight.log` | The tool's log at DEBUG level. |
| `internal_error.txt` | Only after an unexpected error: the traceback. |

All times ending in `_ns` are `time.perf_counter_ns()` minus its value when the tool started.

`feedback_raw.bin` with `feedback_chunks.json` reproduces exactly what the resynchroniser saw, so a
capture from the real robot becomes a test fixture unchanged.

### `report.json` (format version 1)

```json
{
  "format_version": 1,
  "tool": {"name": "cr3-dashboard preflight", "version": "0.1.0"},
  "started_utc": "2026-11-17T18:15:00Z",
  "duration_s": 12.3,
  "environment": {"python": "3.14.10", "platform": "Windows-11-10.0.26100-SP0"},
  "target": {"host": "192.168.5.11", "dashboard_port": 29999, "feedback_port": 30004, "label": "robot"},
  "options": {"capture_seconds": 3.0, "expect_robot_type": 3, "notes": true,
              "skip_kinematics": false, "skip_multi_connection": false},
  "verdict": "PASS",
  "exit_code": 0,
  "decision_32": "usable",
  "checks": [
    {
      "id": "C03",
      "name": "tcp_mode",
      "title": "TCP mode",
      "status": "PASS",
      "findings": [
        {"code": "tcp_mode.ok", "status": "PASS",
         "message": "The robot is in TCP/IP mode. Robot mode 4 (disabled).", "lines": []}
      ],
      "details": {"robot_mode": 4}
    }
  ],
  "notes": {"controller_version": "", "joint_limits": "", "jog_settings": "",
            "playback_settings": "", "other": ""}
}
```

- `checks` has all fifteen checks in id order, including skipped ones.
- Check `name` values: `environment`, `dashboard_connect`, `tcp_mode`, `feedback_connect`,
  `feedback_stream`, `robot_type`, `state`, `cross_check`, `alarms`, `second_dashboard`,
  `second_feedback`, `kinematics_probe`, `orientation_convention`, `terminal485`, `notes`.
- A finding's `lines` are its extra indented lines (usually empty).
- `notes` is `null` when C15 did not ask.
- Numbers are finite JSON numbers; a value that cannot be computed is `null`.
- `details` keys:

| Check | `details` |
|---|---|
| C03 | `robot_mode` |
| C05 | the statistics of that section, with `controller_delta_ms` as `{"min", "median", "max", "count_not_8"}` |
| C06 | `robot_type`, `expected` |
| C07 | `packet`: every `FeedbackPacket` field by name (tuples as arrays); `status_bytes_hex`: bytes 1008–1039 as 64 hex digits; `moving`: boolean |
| C08 | `moving`, `get_angle`, `packet_joints`, `joint_error_deg`, `get_pose`, `packet_pose`, `position_error_mm`, `angle_error_deg` |
| C09 | `controller`: array of ids; `servo`: six arrays; `error_status` |
| C10 | `second_connected`, `second_answered`, `first_answered_after`, `reconnected` (booleans or null) |
| C11 | `first_packets`, `second_packets`, `second_connected` |
| C12 | `q0`, `reported_pose`, `user_index`, `tool_index`, `fk_position_error_mm`, `fk_angle_error_deg`, `ik_joint_error_deg`, `neighbours`: array of `{"step_deg", "joint", "sign", "roundtrip_position_error_mm", "roundtrip_angle_error_deg", "joint_error_deg", "distance_mm"}`, `neighbours_skipped`, `commands_sent`, `fk_ms` and `ik_ms` as `{"count", "median", "p95", "max"}`, `mode_before`, `mode_after`, `alarms_before`, `alarms_after`, `stopped_early` |
| C13 | `reported_angles`, `reported_quaternion`, `error_xyz_fixed`, `error_zyx_fixed` |
| C14 | `baud_rate`, `parity`, `stop_bits` (null when not available) |

### `transcript.jsonl`

One object per line:

```json
{"seq": 1, "connection": "dashboard-1", "t_send_ns": 1203400, "t_done_ns": 3120800,
 "command": "RobotMode()", "outcome": "reply", "reply": "0,{4},RobotMode()",
 "stale": "", "error_id": 0, "echo": "exact"}
```

| Key | Meaning |
|---|---|
| `seq` | 1, 2, 3 ... over the whole run |
| `connection` | `dashboard-1`, `dashboard-2`, ... numbered in the order the tool opened them |
| `command` | the request exactly as sent |
| `outcome` | `reply`, `timeout`, `closed` or `send_failed` |
| `reply` | the frame without its `;`, decoded as Latin-1; for `timeout` and `closed`, whatever had arrived |
| `stale` | bytes found waiting and discarded before the request was sent, decoded as Latin-1 |
| `error_id` | the parsed ErrorID, or null if the reply could not be parsed |
| `echo` | `exact`, `name_only`, `missing`, `mismatch`, or null |

A command refused by the allow-list never reaches the socket and does not appear in the transcript.

## Orchestrator's rulings (2026-11-17)

These settle points the implementer found open. They are binding for the tests.

- `kinematics.ok` is reported only when none of `fk_mismatch`, `ik_mismatch`, `roundtrip_mismatch`,
  `too_slow`, `command_error` or `alarm_raised` is. Where `docs/tasks/M1-phase0.md` lists the first
  five of these as FAIL, this document wins: they are WARN.
- The allow-list refuses anything that is not exactly one request: embedded `;`, whitespace, or
  more than one bracket pair raise `CommandNotAllowed` before the socket is touched.
- C11: fewer than 10 packets on the first connection is `first_dropped`; fewer than 10 on the
  second is `second_rejected`; if the first connection was already closed, C11 is skipped as a
  dependency.
- C03: a timeout or a close after partial bytes is `tcp_mode.bad_reply`.
- C12: a failed `RobotMode()` or `GetErrorID()` before the probe is `kinematics.command_error`,
  and no kinematics command is sent.
- `skipped.internal_error` marks checks never run after an internal error (exit 70).
- Result counts are counts of checks. Percentiles use the nearest-rank method.
- Number formatting with six decimals round-trips to within 5.1e-7 of the value, not exactly;
  tests use that tolerance.

## Rulings after the Milestone 1 review (2026-11-17)

Binding for the code and the tests.

- **C12 near a joint limit.** The controller's own limits can be tighter than the datasheet, so the
  probe uses a conservative table: J1 170, J2 125, J3 145, J4 170, J5 170, J6 170 deg. If any
  `|q0[j]| + 5` is above its entry, C12 is skipped with code `kinematics.skipped_near_limit`,
  status INFO, message "Skipped because joint {j} is within 5 deg of a conservative limit
  ({limit} deg). Straight-line motion stays unknown until the probe is run from a pose away from
  the limits." and `decision_32` is `"unknown"`. The edge rule of step 4 uses the same table in
  place of 170 and 150.
- **C12 state after the probe unknown.** If `RobotMode()` or `GetErrorID()` cannot be read after
  the probe, C12 adds `kinematics.state_unknown`, status WARN, message "The robot's state after the
  probe could not be read. Check DobotStudio Pro for alarms. Straight-line motion will be
  unavailable.", does not report `kinematics.ok`, and `decision_32` is `"not_usable"`.
- **Ports.** `--dashboard-port` and `--feedback-port` may not be 30003 and may not be equal;
  either is a usage error (exit 2) before any connection.
- **Transcript.** A request that was never written to the socket is recorded with outcome
  `send_failed`, never `closed`.
- **Comparing orientations.** C08, C12 and any other check that compares two orientations compares
  the rotations (the angle of the relative rotation), not the three angles one by one, so two
  descriptions of the same rotation near `ry = +/-90 deg` agree.
