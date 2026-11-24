# Motion

Covers `backend/control/`, `backend/safety/` and `backend/robot/motion.py`: the 30 ms loop, the
motion client, paths and their profile, jog, the planner, Cartesian steps, the guard, the speed
caps, the monitors, the watchdog and the Stop sequence. It builds on `core.md` (state machine,
commands, snapshot), `session.md` (lock, heartbeats, tokens), `api.md` (routes and messages, to which
it adds one error code) and `protocol.md` section 5 (the `ServoJ` wire format).

Python signatures, file ownership and tests are in `docs/tasks/M5-phase3-motion.md`; the Stop
sequence is built in M4 (`docs/tasks/M4-phase2-control.md`) and used unchanged in M5. Phase 4
(`docs/tasks/M6-phase4-points-gripper.md`) adds the go-to motions of sections 6, 13 and 14 as
streams of the same loop and changes nothing else in it.

Every number here is a **decision** unless tagged otherwise. Numbers marked *provisional* are
replaced by the characterisation run (section 16) on the real robot; changing any other number is
a specification change.

Contents: 1 structure · 2 parameters · 3 motion client · 4 the loop · 5 paths and the profile ·
6 motions · 7 readiness gate · 8 guard and re-anchoring · 9 speed caps · 10 monitors ·
11 watchdog · 12 Stop sequence · 13 planner · 14 straight lines and steps · 15 orientation
convention · 16 characterisation · 17 when the kinematics commands are not usable ·
18 records and diagnostics · 19 invariants

## 1. Structure

| Module | Holds | May import |
|---|---|---|
| `backend/robot/motion.py` | `MotionClient` (port 30003) | standard library, `backend.robot.*` |
| `backend/safety/limits.py`, `gate.py`, `guard.py`, `speed.py`, `monitors.py`, `stop.py` | pure rules; no threads, no sockets, no clock reads (time is passed in) | standard library |
| `backend/control/path.py`, `profile.py`, `rotation.py` | joint paths, the Ruckig profile, rotation mathematics | standard library, `ruckig`, `backend.safety` |
| `backend/control/planner.py`, `orientation.py` | the planner, the convention verifier | the above, `backend.robot` |
| `backend/control/loop.py` | `MotionLoop`, the only caller of `MotionClient.send` | the above |

`backend/control` never imports `backend/core`. The core owns the threads and passes values in.

Threads added per robot, only when `jog`, `step` or `goto` is granted (`core.md` 3.1):

| Thread | Does | Kind |
|---|---|---|
| `cr3-motion-<id>` | runs `MotionLoop`; owns the 30003 socket | control thread (`core.md` 1) |
| `cr3-plan-<id>` | runs the planner; waits on `QUERY` jobs of the dashboard worker | ordinary thread; may be slow |

Joint vectors are six floats in degrees. "Measured" always means `q_actual_deg` of the newest
feedback view; "pose" is the controller's six numbers.

## 2. Parameters

| Name | Value | Unit | Meaning |
|---|---:|---|---|
| `TICK_PERIOD_S` | 0.030 | s | loop period (vendor: 33 Hz) |
| `SERVOJ_T_S` | 0.100 | s | `t` of every `ServoJ` (reported smooth; Phase 3) |
| `SERVOJ_LOOKAHEAD` | 50.0 | — | `lookahead_time` |
| `SERVOJ_GAIN` | 500.0 | — | `gain` |
| `MAX_SEND_GAP_S` | 0.150 | s | a longer gap between two sends of one stream is the fault `loop_stalled` |
| `JOINT_ACC_DEG_S2` | 90.0 | deg/s^2 | acceleration limit of the leading joint |
| `JOINT_JERK_DEG_S3` | 900.0 | deg/s^3 | jerk limit of the leading joint |
| `STOP_ACC_DEG_S2` | 180.0 | deg/s^2 | the same, during a planned stop |
| `STOP_JERK_DEG_S3` | 1800.0 | deg/s^3 | |
| `PLAN_SPEED_FACTOR` | 0.95 | — | planned paths use this share of every cap (covers interpolation between samples) |
| `SPEED_FRACTION_MIN`, `_AT_START` | 0.05, 0.25 | — | the slider (`core.md` 2.1) |
| `JOINT_SPEED_CEILING_DEG_S` | 36.0 | deg/s | built-in ceiling of the joint cap |
| `TOOL_SPEED_CEILING_MM_S` | 250.0 | mm/s | built-in ceiling of the tool cap |
| `TOOL_SPEED_FAULT_FACTOR` | 1.20 | — | measured tool speed above factor x configured cap is a fault |
| `TOOL_SPEED_FAULT_TICKS` | 2 | ticks | consecutive ticks needed |
| `START_TOL_DEG` | 0.1 | deg | a path must start this close to the measured position, per joint |
| `JOG_MIN_TRAVEL_DEG` | 0.05 | deg | a jog with less room than this is refused `at_limit` |
| `GUARD_MARGIN_DEG` | 2.0 | deg | *provisional* |
| `GUARD_LAG_S` | 0.30 | s | *provisional* |
| `GUARD_CEILING_DEG` | 10.0 | deg | the guard window never exceeds this |
| `STEP_BOUND_FACTOR` | 1.05 | — | the guard's step bound is the joint speed cap times `TICK_PERIOD_S` times this (section 8.2) |
| `TRACK_MARGIN_DEG` | 1.0 | deg | *provisional* |
| `TRACK_LAG_S` | 0.20 | s | *provisional* |
| `TRACK_TICKS` | 3 | ticks | consecutive ticks needed |
| `STALL_WINDOW_TICKS` | 20 | ticks | 0.6 s of commanded travel; the window is this plus the tracking lag in ticks (section 10) |
| `STALL_MIN_TRAVEL_DEG` | 0.3 | deg | commanded travel in the window that arms the monitor |
| `STALL_RATIO` | 0.2 | — | measured travel below this share of commanded travel is a stall |
| `REST_STEP_DEG` | 0.015 | deg | largest joint change between two ticks that counts as still (0.5 deg/s) |
| `REST_TICKS` | 7 | ticks | 210 ms of stillness means settled |
| `SETTLE_TIMEOUT_S` | 1.0 | s | *provisional*; holding longer than this without settling is the fault `not_settled` |
| `HEARTBEAT_TIMEOUT_MS` | 300 | ms | *provisional* (`session.md` 6) |
| `STOP_PLANNED_TIMEOUT_S` | 1.5 | s | *provisional*; Stop rung 1; also the longest the loop's own planned stop may take before the fault `stop_overrun` (section 4); it bounds the decelerating part of a stop, `SETTLE_TIMEOUT_S` the holding that follows |
| `STOP_RESET_TIMEOUT_S` | 1.0 | s | Stop rung 2 |
| `STOP_DISABLE_TIMEOUT_S` | 1.5 | s | Stop rung 3; also the longest a `DisableRobot()` of the sequence counts as outstanding after its claim (`core.md` 7.3, BOARD.md ruling 127) |
| `STOP_ORDER_WAIT_S` | 0.1 | s | *provisional*; a later Stop command of the same latch is written on the other connection no sooner than this after an earlier one that is still unanswered (`core.md` 4.4, BOARD.md ruling 127) |
| `JOINT_SAMPLE_DEG` | 2.0 | deg | sampling of joint paths (largest joint change per sample) |
| `LINE_SAMPLE_MM` | 2.0 | mm | sampling of straight lines (`PLAN.md` section 4) |
| `LINE_SAMPLE_DEG` | 0.5 | deg | sampling of orientation change on a straight line |
| `LINE_MIN_SEGMENTS` | 4 | — | a straight line has at least this many segments |
| `LINE_JUMP_MAX_DEG` | 3.0 | deg | largest joint change between neighbouring line samples at nominal spacing |
| `LINE_MAX_ROTATION_DEG` | 170.0 | deg | a straight line turning the tool further is refused |
| `PATH_MAX_SAMPLES` | 2000 | — | more is refused (`controller_error`) |
| `FK_POS_TOL_MM`, `FK_ANGLE_TOL_DEG` | 0.05, 0.01 | mm, deg | agreement required of the controller's kinematics (the Phase 0 pass mark) |
| `IK_SELF_TOL_DEG` | 0.02 | deg | inverse of the present pose against the present joints |
| `FRAME_TOL` | 0.001 | mm, deg | frame definitions equal within this, per component |
| `PLAN_TIMEOUT_S` | 20.0 | s | a plan not finished by then is refused (`controller_error`) |
| `PLANS_KEPT` | 8 | — | plans kept per robot; older ones are forgotten |
| `CONVENTION_MATCH` | 0.001 | — | quaternion distance that counts as a match (`preflight.md` C13) |
| `CONVENTION_BUCKET_DEG` | 5.0 | deg | poses in different buckets count as different |
| `CONVENTION_MIN_POSES` | 3 | — | discriminating poses needed |
| `CONVENTION_FAIL_COUNT` | 3 | — | consecutive contradicting evaluations that withdraw the verification |

Config keys added by M5, both optional so existing files stay valid:

| Field | Type | Default | Allowed | Meaning |
|---|---|---|---|---|
| `robots[].straight_line_motion` | bool | `true` | | `false` switches off every use of the controller's kinematics commands (section 17) |
| `robots[].end_effector.reach_mm` | float | `200.0` | 0–500 | distance from the flange centre to the farthest point of the end effector (an estimate, like the payload's 60 mm; used only for lever arms) |

`RobotModelSpec` gains `lever_base_mm`: for `CR3`, `(758.4, 758.4, 484.4, 221.0, 105.0, 0.0)`.
Entry *j* is the sum of the lengths of the URDF joint-origin offsets of joints *j*+1 to 6
(274.0, 263.4, 116.0, 105.0 mm for joints 3 to 6; joint 2 has none), an upper bound on the
distance from joint *j*'s axis to the flange centre in any configuration. A test recomputes it
from `third_party/dobot/ros-6axis/cr3_robot.urdf`.

## 3. The motion client (port 30003)

`MotionClient` is used by the motion thread only.

- `connect()` is the only blocking call (deadline 1.0 s). It is made only while no stream is
  active. Afterwards the socket is non-blocking with `TCP_NODELAY`.
- `send(command)` accepts only a command whose name is `servoj` (`CommandNotAllowed` otherwise,
  nothing sent). It makes one non-blocking `send` call. If the socket does not take **the whole
  command in that one call** (it would block, takes part of it, or fails), the client closes the
  connection at once and raises `ConnectionClosed` (with `sent` true after a partial send). A send
  therefore never blocks, and after a partial send no further byte is ever written on that
  connection: what the controller has received is whole commands followed by at most one
  incomplete command without its closing parenthesis, which the controller does not execute
  (vendor: a request is complete at `)`; BOARD.md ruling 33).
- `drain()` makes non-blocking `recv` calls until nothing is waiting (at most 16 calls of 4,096
  bytes), splits what has arrived into frames at `;` (`protocol.md` 3.2), keeps an unfinished
  frame for the next call, and returns the parsed replies. It never waits. End of stream or a
  reset closes the connection and raises `ConnectionClosed`; a frame that does not parse, or more
  than 65,536 bytes without a `;`, closes it and raises `MalformedReply`.
- **Either `ServoJ` reply behaviour is tolerated** (`protocol.md` 5, 11 row 1). Silence is normal.
  A reply with ErrorID 0 is counted. A reply with any other ErrorID, or one whose text mentions
  "not tcp mode", is the fault `servoj_rejected`. The echo is not compared (replies are not paired
  with requests). Counters `sends_total`, `replies_total`, `error_replies_total` are kept; "the
  controller answers `ServoJ`" is true once `replies_total > 0` (the Phase 3 record).
- The loop calls `drain()` once per tick after sending, and once per second while idle.
- **Late replies.** Because replies are not paired with requests, a reply can arrive after the
  stream whose command it answers has ended. Such a reply belongs to no stream. Before the first
  send of every stream the sink reads once, without waiting, whatever is waiting on the
  connection and discards it; the replies read by the idle drain are of the same kind. Both are
  counted (`late_replies`, and `late_error_replies` for those that are error replies), and a late
  error reply publishes a `notice` at level `warning` with code `motion_late_reply` and the
  reply's text (cut at 120 characters): the robot refused a command of a motion that has already
  ended. A late reply never faults or refuses the stream being admitted and never sets Stop
  (BOARD.md ruling 112(c)). A reply read during a stream, after its first send, is that stream's.
  *Known limit* (BOARD.md ruling 114(f)): replies carry no number, so a reply of the previous
  stream that arrives after the next stream's first send is taken for that stream's, and an error
  reply then faults it (`servoj_rejected`). The discard at admission covers what is waiting then,
  which is the common case. Pairing replies by their echo is follow-up F18, to be decided when the
  Phase 3 robot test has shown whether this controller answers `ServoJ` at all. The notice for
  late error replies that follow a motion ended by `servoj_rejected` does not say that no motion
  was stopped.
- **The sink and its fence.** The loop does not call `MotionClient.send` itself; it sends through
  a sink that the core owns. The sink has a lock and a `fenced` flag. A send checks the flag,
  writes and stamps the time of the write (`perf_counter_ns`, taken right after the write
  returned) all under the lock, and writes nothing while the flag is set; such a refused send is
  counted (`fenced_sends`, section 18). A send that raised, or was fenced, leaves no stamp. The
  core sets the fence before it writes a `ResetRobot()` and lifts it only when the next stream is
  admitted (section 12; BOARD.md ruling 83). When the fence is lifted the loop's count of streams
  is noted, and the sink writes nothing until the loop has begun a stream after that count; such
  a refused send is counted like a fenced one. A tick of an old stream that was stalled through a
  whole Stop and Clear Stop can therefore never write into the new admission (BOARD.md ruling
  114(d)). The socket never blocks, so the lock is held for one buffered write at most.

**Motion link** (`core.md` 4.2). It is `off`/`not_needed` unless a motion capability is granted and
`session_enabled` is true. While both hold the supervisor schedules attempts with the usual
back-off and the motion thread makes them while idle; the link is `up` when the connection is
open. A session reset closes it. Losing it during a stream is the fault `motion_link_lost`: the
loop can send nothing more, so the arm comes to rest by itself. It is not a session reset.

## 4. The loop

`MotionLoop.run` uses `PeriodicTicker(TICK_PERIOD_S)` (`core.md` 13.1). Missed ticks are skipped,
never sent in a burst, and **the profile advances exactly one period per tick that sends**, however
late the tick is: a late loop delays the motion and can never make it jump.

A **stream** is the unbroken series of `ServoJ` commands of one motion. Its states:

```
IDLE --start--> RUNNING --(release | watchdog | Stop | fault | halt)--> STOPPING
RUNNING --profile finished--> HOLDING        STOPPING --profile at rest--> HOLDING
HOLDING --settled, or SETTLE_TIMEOUT_S--> IDLE              any --abort--> IDLE (nothing sent)
```

`MotionView.status` is `RUNNING` in `RUNNING` and `STOPPING` in `STOPPING` and `HOLDING`;
`stream_active` (`core.md` 7.2, D13) is true in all three. In `IDLE` nothing is sent.

One tick with a stream active, in this order (`PLAN.md` section 4):

| Step | Action |
|---:|---|
| 1 | Take the tick; read the mailbox (start, heartbeat times, end requests, abort) and the newest feedback sample from the core (a reference read; never blocks). |
| 2 | **Loop stall:** if more than `MAX_SEND_GAP_S` has passed since the previous send of this stream: fault `loop_stalled`; the profile is frozen at its present position with zero speed and acceleration; state `HOLDING`. |
| 3 | **Watchdog** (section 11); an end request or a fault: `begin_stop` on the profile, state `STOPPING`. A planned stop (`STOPPING`) that has lasted more than `STOP_PLANNED_TIMEOUT_S` since the tick it began is the fault `stop_overrun`; the stream is aborted and nothing more is sent. In `HOLDING`, more than `SETTLE_TIMEOUT_S` since holding began is the fault `not_settled`. |
| 4 | **Readiness gate** (section 7). A hard failure aborts the stream: nothing is sent, now or later. |
| 5 | **Generator:** advance the profile one period, giving `s`; target `g = q(s)` (section 5). In `HOLDING` the target is the last one. |
| 6 | **Last-line guard** (section 8) turns `g` into the target that is sent. It may raise `guard_violation` by clamping, or end the stream with `guard_violation` (detail `step`, among others) and send nothing. |
| 7 | **Send** `ServoJ(target, t=0.100, lookahead_time=50.0, gain=500.0)`; then `drain()`. A raised error is `motion_link_lost`; an error reply is `servoj_rejected`. |
| 8 | **Monitors** (section 10) on the generator target and the measured position. |
| 9 | Append the tick to the tick ring; update the stream state; if it changed, hand the new status to the core (one short state-lock section). |

The loop does no file, JSON, logging-handler or DNS work. It formats one command per tick,
publishes events through the event bus, and appends to in-memory rings. Every fault is reported to
the core when the loop finds it. The core latches Stop as a fault and aborts the stream
(section 12); the loop takes the abort at step 1 of the next tick, and no `ServoJ` is sent on that
tick or later. A freshness failure at step 4 (section 7) is reported the same way, and the planned
stop it begins is still sent on that tick. The guard's clamp applies at once.

**Ending.** In `HOLDING` the loop repeats the last target until the arm is **settled**: for
`REST_TICKS` consecutive ticks the largest joint change between successive measured positions is
at most `REST_STEP_DEG`, on fresh feedback. Only a tick that sees a feedback packet the previous
tick did not see counts (the loop may tick faster than packets arrive): a tick that sees the same
packet again neither counts as another still tick nor restarts the count (BOARD.md ruling 90). The loop's threshold is
its own and looser than the core's rest rule (`core.md` 4.3). Then the stream ends (`IDLE`). Holding the last target
until the arm settles is what prevents the ringing reported for an abrupt end of the stream
(reported; Phase 3). If `SETTLE_TIMEOUT_S` passes first, the stream ends with the fault
`not_settled`. Settling uses position differences, not the packet's speed field, which has not
been verified on the robot (decision).

## 5. Paths and the profile

**Every motion is a joint path followed with a one-dimensional profile on path position**
(`PLAN.md` item 8, decision 32). There is no other kind of motion.

### 5.1 Path

A path is `N >= 2` samples `q_0 ... q_{N-1}`. Its parameter is `s` in `[0, S]`, `S = N - 1`, in
"samples". Between samples the path is linear in joint space:

```
i = min(floor(s), N - 2)        q(s) = q_i + (s - i) * (q_{i+1} - q_i)        q(s) = q_{N-1} for s >= S
```

### 5.2 Metrics

For segment `i` (from sample `i` to `i+1`) and joint `j`:

```
d[i][j] = |q_{i+1}[j] - q_i[j]|                       deg per sample
c[i][j] = |q_{i+2}[j] - 2 q_{i+1}[j] + q_i[j]|        deg per sample^2      (i <= N - 3)
p[i]    = tool travel of the segment, mm per sample   (section 9.3)

Dj[j] = max_i d[i][j]      D = max_j Dj[j]      P = max_i p[i]      C = max_{i,j} c[i][j]
```

### 5.3 One speed for the whole path

With speed fraction `f` (the slider), joint caps `Vj[j]` (deg/s) and tool cap `Vt` (mm/s), all
before the fraction is applied, and factor `k` (`PLAN_SPEED_FACTOR` for planned paths, 1.0 for jog):

```
v_s = k * min(  min_j  f * Vj[j] / Dj[j],        joint speed       (joints with Dj[j] = 0 are skipped)
                f * Vt / P,                      tool speed        (skipped if P = 0)
                sqrt(JOINT_ACC_DEG_S2 / C)  )    curvature         (skipped if C = 0)
a_s      = JOINT_ACC_DEG_S2  / D        j_s      = JOINT_JERK_DEG_S3 / D
a_stop_s = STOP_ACC_DEG_S2   / D        j_stop_s = STOP_JERK_DEG_S3  / D
v_lim[j] = v_s * Dj[j]                                             deg/s, the joint's top speed on this path
tool_speed_mm_s = v_s * P                                          the path's top tool speed
```

`v_s` is the slowest limit found anywhere on the path and is used for all of it (`PLAN.md` item
44). Consequences, which the property tests check: no joint exceeds `f * Vj[j]`; the tool's travel
per second between samples never exceeds `f * Vt`; the leading joint's acceleration from the
profile is at most `JOINT_ACC_DEG_S2`, and the part due to the path bending is at most the same
again.

The speed fraction is read once, when the motion starts. Moving the slider during a motion takes
effect at the next motion (decision). A path with `D < 1e-6` needs no motion: starting it ends at
once with `arrived` and no stream.

### 5.4 Profile

`PathProfile` wraps `ruckig.Ruckig(1, TICK_PERIOD_S)` with one degree of freedom, the position `s`.

- **Run:** position interface; current state `(s, v, a)`, starting at `(0, 0, 0)`; target
  `(S, 0, 0)`; limits `(v_s, a_s, j_s)`. Each tick: one `update`, then `pass_to_input`.
- **Planned stop** (`begin_stop`, idempotent): velocity interface; target velocity 0 and
  acceleration 0; limits `(a_stop_s, j_stop_s)`. The stop follows the same path, so a stopping arm
  never leaves the path it was on. It is finished when Ruckig reports `Finished`.
- **Freeze** (after a loop stall): the state becomes `(s, 0, 0)` and the profile is finished.
- `s` is clamped to `[0, S]` and never decreases. A Ruckig error result (`ErrorInvalidInput` and
  the like) is the fault `generator_error` with the profile frozen.
- `duration_s(S, limits)` is the duration of the run profile from Ruckig's offline calculation;
  it is `PlanSummary.duration_s`.

For reference, a stop from cruise speed `v` (deg/s of the leading joint) with limits `a`, `j`
takes `v/a + a/j` seconds and `v/2 * (v/a + a/j)` degrees when `v >= a^2/j`: 0.2 s and 1.8 deg
from 18 deg/s; 0.3 s and 5.4 deg from 36 deg/s. The arm adds its own following lag.

## 6. Motions

| `MotionInfo.kind` | Path | Run mode | Factor `k` | Ends by itself |
|---|---|---|---|---|
| `joint_jog` | two samples: the measured position, and the same with one joint at its soft limit in the jog direction (section 8.1) | hold | 1.0, with the jog caps of section 9.2 | at the limit (`arrived`) |
| `cartesian_step` | planned straight line (section 14) | click | `PLAN_SPEED_FACTOR` | at the end (`arrived`) |
| `goto_joint` | planned joint path (section 13.3) | hold | `PLAN_SPEED_FACTOR` | at the point (`arrived`) |
| `goto_linear` | planned straight line | hold | `PLAN_SPEED_FACTOR` | at the point (`arrived`) |

Jog is "move toward the limit at jog speed" (`PLAN.md` item 8): the target is integrated along
the path by the profile, never offset from the measured position (reported: offsetting coasts).

**Start** (`jog_start`, `run_plan`; `core.md` 7.3 guards G6, G8). Admission happens under the state
lock on the calling thread; the stream starts at the motion thread's next tick. Refusals, in order:

| Check | Code |
|---|---|
| the table and guards of `core.md` 7.3 (includes the gate of section 7) | as there |
| jog: room in the jog direction is below `JOG_MIN_TRAVEL_DEG` | `at_limit` |
| plan: its first sample differs from the measured position by more than `START_TOL_DEG` in any joint | `plan_void` (`arm_moved`) |
| plan: its first sample violates a soft limit by more than the measured position does (a plan made with the arm beyond a soft limit, run after the arm has moved back inward by up to the start tolerance; BOARD.md rulings 122(b) and 125(b)) | `plan_void` (`arm_moved`) |
| plan: the active tool (index and frame values, as the feedback reports them) is not the one recorded with the plan when it was made | `plan_void` (`tool_changed`) |
| plan: the orientation verification it relied on is no longer `verified` (section 15) | `plan_void` (`other_action`) |

The soft-limit row is ONE function, used twice on the same two values (the measured position and
the plan's first sample): by the core at admission, and by the loop at the stream's first tick,
because the arm can move between the two. Either refusal sends nothing and latches nothing, and
the plan is void with reason `arm_moved`, not `used`. Before the rule the guard ended such a
motion on its first tick with `guard_violation`, a fault latch for what is only an arm that moved
since the plan was made; and while only the loop applied it, the core had admitted the run and
the client saw the plan voided as `used` (BOARD.md rulings 122(b) and 125(b)).

`at_limit` is a new `ErrorCode` (HTTP 409), listed under "Changes to existing specifications" in
the M5 task file. An accepted start
publishes the `motion` event `started`. If the stream then cannot start at the motion thread's
tick (the start is already older than the heartbeat timeout, or the gate now fails), the motion
ends at once with `heartbeat_lost` or `fault` and nothing is sent.

**End.** Every end is a planned stop followed by holding, except abort.

| Cause | `end_reason` | Latch |
|---|---|---|
| `motion_stop` from the owner | `released` | no |
| the profile reached the end of the path | `arrived` | no |
| watchdog (section 11) | `heartbeat_lost` | no |
| the owner's control connection closed | `connection_closed` | no |
| the owner lost the control lock | `lock_lost` | no |
| `halt` (take over, shutdown) | `halted` | no |
| `stop` | `stop` | yes, cause `operator` |
| a fault (below) | `fault` | yes, with the fault's name as cause, as a fault latch (section 12) |
| the core ends the stream because of an event around it: the dashboard link lost, the feedback link lost, an alarm or the E-stop, a disable of the arm, a change from elsewhere (below) | the loop's own end reason, or `fault` | yes, as a fault latch, with the event's name as cause; the motion record's `fault` names it |

Faults the loop finds: `stale_feedback`, `gate_failed`, `guard_violation`, `tracking_error`,
`stalled`, `tool_speed`, `servoj_rejected`, `motion_link_lost`, `loop_stalled`, `not_settled`,
`stop_overrun`, `generator_error`, `orientation_check`. Each sets the Stop latch with its name as
the cause (`core.md` 7.5) and publishes a `stop` event whose message says what was measured.
A `stale_feedback` fault carries which freshness rule failed and the numbers (`fault_detail`,
section 18; `StaleFeedbackInfo` in `api.md`).

Every fault latches Stop as a **fault latch** (section 12; BOARD.md rulings 73, 74 and 76): the stream is aborted on the next
tick and `ResetRobot()` is sent at once, so a motion fault never makes a planned stop first.
Only the operator's release, an arrival, a lost heartbeat, the operator's Stop and a halt do.

When the core itself ends a stream, the cause is the event that did it, never a bare `aborted`:
the dashboard link lost: `dashboard_down`; the feedback link lost: `stale_feedback`; an alarm or
the physical E-stop: `alarm`; external control detected, or a disable of the arm during a
stream: `gate_failed`. A fault the loop found first is kept as the record's `fault`, except `session`
(the loop saw the session reset that the core made for the event), which the core's cause
replaces (ruling 88). The same names are recorded when the event comes during the planned stop that
followed a release: `end_reason` stays `released`, `fault` says what happened. The core has two
causes of its own: `internal` (the core's record of a running motion and the loop disagree,
section 12) and `halt_failed` (a take-over's halt, or the shutdown's halt, did not stop the arm
in time; only the server asks for it, section 12). Both are fault latches (rulings 89, 100, 101 and 105). `session.md` 5 and 10.1 say when.

A motion running at shutdown ends as `halted` or as `connection_closed`, whichever reaches the
core first (the web server closing the owner's control socket can come before the halt). Both are
planned stops with no latch.

A motion that has ended never resumes. Its plan, if any, becomes `done` (arrived) or `void`
(`used`); continuing a go-to needs a new plan from the new position.

**Go-to (Phase 4).** `goto_joint` and `goto_linear` are streams like any other: the same
admission, the same tick, the same guard, monitors, watchdog, ends, causes and latch kinds. They
add no rule to this section. Three things are worth stating:

- A go-to runs **only while its button is held**: it is a hold-mode motion, so the watchdog of
  section 11 applies, and a release is a planned stop along the path. The arm then stays where the
  stop left it, on the path, short of the point.
- **Arrived** means: the profile reached the last sample of the path and the arm settled
  (section 4). The motion record and the `motion` event then carry `arrival_error_deg`, the
  largest difference over the six joints between the measured position of the newest fresh view
  and the path's last sample (null when that view is not fresh). The server reports the figure and
  judges nothing by it; the tracking monitor has bounded the error throughout the motion.
  A fault can still come after the profile has reached the last sample, while the arm settles
  (an arm that stopped short is reported `stalled` there). The motion record then has
  `end_reason` `arrived` AND a `fault` (ruling 57(c)), and it is a faulted motion: the plan is
  void (`used`), never `done`; `arrival_error_deg` is null; the `motion` event is a warning; and
  the `motion_state` sent to its owner says `fault`, not `arrived` (BOARD.md ruling 125(e)).
- A go-to **from beyond a soft limit** (after drag mode) is planned and run when its path reduces
  the violation monotonically, by the limit rule of 8.1; the planner's check K2 and the guard
  apply that rule sample by sample and target by target (`PLAN.md` item 13).

## 7. Readiness gate

Evaluated on every tick with a stream active and at admission (`gate_ready`, guard G6).

| # | Condition | Failure | Class |
|---:|---|---|---|
| R1 | the feedback and dashboard links are up, the session has not been reset since the stream started, `session_enabled` | `session` | hard |
| R2 | `packet.robot_type` is the model's | `wrong_robot` | hard |
| R3 | `enable_status == 1` | `not_enabled` | hard |
| R4 | `error_status == 0` and `robot_mode != 9` | `alarm` | hard |
| R5 | `robot_mode` is 5 or 7 | `mode` | hard |
| R6 | `run_queued_cmd == 1` | `queue_stopped` | hard |
| R7 | the motion link is up | `motion_link` | hard |
| R8 | the Stop latch is not set | `latched` | start only |
| R9 | the view is fresh (`core.md` 4.3: F1, F2, F3) | `stale_feedback` | soft |
| R10 | `drag_status == 0` (Phase 4) | `drag` | hard |

- **Hard failure** during a stream: abort. No further `ServoJ` is sent. R4 leads to `ERROR`
  (session reset, cause `alarm`). R1 is a session reset already; the core's cause names the event
  (section 6). R2, R3, R5, R6 and R10 set the latch with cause `gate_failed` and the failing name
  in the event; R7 sets it with cause `motion_link_lost`. A latch set for a hard failure is a fault
  latch: `ResetRobot()` follows at once (section 12; BOARD.md ruling 74).
- **Soft failure** (only freshness fails): fault `stale_feedback`, with the rule that failed
  (`silent`, `frozen_clock` or `backlog`) and its figures in `fault_detail` (section 18); no
  sample at all is the rule `no_sample`, and aborts at once. The planned stop it begins is still
  sent on this tick, with the guard measured against the last fresh position, so the target stays
  within the guard window of the last position known to be true; the stream is aborted on the
  next tick (section 4).
- **Order of judgement:** R1 to R8, then R10, then R9. Freshness is the only soft row and is
  judged last, so a view that is stale and also fails a hard row is a hard failure: when the
  last view shows drag mode and is stale, the stream is aborted with `drag` and no `ServoJ` is
  sent on that tick (BOARD.md ruling 202; invariant I12).
- At admission all of R1 to R10 must hold; otherwise `not_ready`.
- R10 is independent of R5: the vendor documents give mode 6 for drag mode but do not say what the
  mode reads while a hand moves the arm, so the gate also reads the drag flag itself
  (`gripper.md` 11).

## 8. Limits, the last-line guard and re-anchoring

### 8.1 Soft limits and "no lock-in"

For joint `j` with configured limits `[lower, upper]` and margin `m`
(`joint_limit_margin_deg`): `soft_lower = lower + m`, `soft_upper = upper - m`. The **violation**
of an angle `x` is `max(0, soft_lower - x, x - soft_upper)`.

**Limit rule** (`PLAN.md` item 13). A target `y` following a previous target `x` is allowed for
joint `j` when `violation(y) == 0` or `violation(y) <= violation(x)`. The first target of a stream
follows the measured position. So an arm that starts beyond a soft limit (after drag mode, or
because the limits were narrowed) can always be moved inward and never further outward.

- Jog toward a limit targets `soft_upper` (direction +1) or `soft_lower` (direction -1) of that
  joint; every other joint keeps its measured value. A joint outside its soft range may be jogged
  inward, and its path then runs to the far soft limit like any other jog.
- The planner applies the same rule to neighbouring samples (section 13).

### 8.2 The guard

Independent of the generator: it knows only the measured position, the previous target sent, the
limits, two numbers per joint fixed when the motion started, and the step bound.

```
window[j]   = min(GUARD_CEILING_DEG, GUARD_MARGIN_DEG + GUARD_LAG_S * v_lim[j])
step_bound  = Vcap * TICK_PERIOD_S * STEP_BOUND_FACTOR                  deg, the same for every joint
```

`Vcap` is the configured joint speed cap (section 9).

For each joint, in this order:

1. `y = clamp(g[j], measured[j] - window[j], measured[j] + window[j])`
2. if `y` breaks the limit rule against the previous target sent, `y` is moved to the nearest
   allowed angle (the soft limit, or the previous target's own violation level).

If any joint was changed by step 1 or 2 the fault `guard_violation` is raised; **the changed
target is the one sent**. So no `ServoJ` ever names an angle farther than `window[j]` from the
measured position (`PLAN.md` item 9), whatever the generator, the planner or a bug above them
produced. With `t = 0.1 s` the largest joint speed a single command can ask for is
`GUARD_CEILING_DEG / 0.1 = 100 deg/s`.

**The step bound.** Independently of the clamp, the step from the last target sent to the target
that would be sent next may not exceed `step_bound` for any joint. A larger step is not sent: the
stream ends with the fault `guard_violation` (detail `reason` `step`, the `joint` (1-based), the
`excess_deg` over the bound and the `step_limit_deg` applied), as a fault latch, and nothing is
sent on that tick. The first target of a stream is compared with the anchor (the measured
position at the start, section 8.3), and for it the bound is `START_TOL_DEG` plus `step_bound`:
a planned path may start up to `START_TOL_DEG` from the measured position, and the first target
is that first sample moved on by one period of the profile; every later step keeps `step_bound`. If a legitimate path can exceed the bound (a Cartesian step near a
singularity, say), that is a defect of the planner to report, not a reason to loosen the bound
(BOARD.md rulings 91 and 104).

When no target can be sent at all the guard ends the stream in the same way, with the detail
`reason`: `step`, `measured_not_finite`, `previous_not_finite` (a measured angle or the previous
target is not a finite number) or `no_allowed_target` (no angle is both inside the window and
allowed by the limit rule).

"Measured" is the newest fresh position; while feedback is not fresh it is the last fresh one
(section 7).

### 8.3 Re-anchoring

No commanded position survives a stream. Entering streaming (after enable, Clear Stop, drag mode,
or anything else) always starts from the arm as it is now:

- a jog path is built from the measured position at the tick the stream starts;
- a planned path is run only if its first sample is within `START_TOL_DEG` of the measured position
  at that tick, and its token is void once the arm has moved (`session.md` 7);
- the profile starts at `s = 0` with zero speed, and the first target sent is one period along
  it, so it is the measured position within `START_TOL_DEG` plus one step bound (which is what
  the guard accepts for the first step, section 8.2);
- the monitors and the guard's "previous target" are reset to the measured position.

## 9. Speed caps

Both caps are enforced by the host, because `ServoJ` ignores the controller's speed ratio (vendor).
`Vcap = limits.joint_speed_cap_deg_s` (at most 36), `Vt = limits.tool_speed_cap_mm_s` (at most
250), `f` the speed fraction. "Tool speed" is the speed of the tool centre point, the origin of the
active tool frame.

### 9.1 Lever arms

```
extent      = max( |xyz of the active tool frame definition|, end_effector.reach_mm or 0 )     mm
lever[j]    = lever_base_mm[j] + extent                                                        mm
```

`lever[j]` bounds the distance from joint `j`'s axis to the tool centre point and to every point of
the end effector, in any pose.

### 9.2 Jog: per-joint caps

```
jog_cap[j] = min( Vcap, Vt / (lever[j] * pi / 180) )        deg/s
```

A jog of joint `j` uses `Vj = jog_cap` in section 5.3 with the tool term skipped. Only one joint
moves, so the tool speed is at most `f * jog_cap[j] * lever[j] * pi/180 <= f * Vt`. With the
defaults (18 deg/s, 250 mm/s, reach 200 mm): 14.9, 14.9, 18, 18, 18, 18 deg/s.

### 9.3 Planned paths: tool travel

- With the controller's kinematics in use, `p[i]` is the distance between the positions
  `PositiveSolution` returned for samples `i` and `i+1` (`PLAN.md` item 45).
- Without them (section 17), `p[i] = sum_j d[i][j] * lever[j] * pi/180`, an upper bound.

Planned paths use `Vj[j] = Vcap` for every joint.

### 9.4 The measured-speed monitor

Independent of everything above. On each tick with a stream active, from this tick's and the
previous tick's fresh views:

```
speed = |xyz_now - xyz_prev| / ((timestamp_ms_now - timestamp_ms_prev) / 1000)        mm/s
```

using `tool_vector_actual` and the controller's timestamps; a tick whose timestamp difference is
not positive is skipped. `speed > TOOL_SPEED_FAULT_FACTOR * Vt` on `TOOL_SPEED_FAULT_TICKS`
consecutive ticks is the fault `tool_speed`. The limit is the configured cap, not the cap times the
slider (decision). The packet's own `tcp_speed_actual` is recorded beside it for comparison and
decides nothing (it is unverified).

## 10. Tracking and stall monitors

Both compare the generator's target `g` (before the guard) with the measured position, on fresh
ticks only, starting at the stream's first tick.

**Tracking.** `e[j] = |g[j] - measured[j]|`. Threshold
`track[j] = TRACK_MARGIN_DEG + TRACK_LAG_S * v_lim[j]`. If any joint has `e[j] > track[j]` on
`TRACK_TICKS` consecutive ticks: fault `tracking_error`. A joint that is not meant to move has
`v_lim = 0` and a threshold of 1.0 deg. `track[j] < window[j]` for every allowed speed, so a
growing error trips this monitor before the guard clamps; an error that appears at once (a jump)
is caught by the guard on the same tick.

**Stall.** Let `L = ceil(track_lag_s / TICK_PERIOD_S)` (the robot's tracking lag in ticks: 7 with
the provisional 0.20 s, 2 to 14 over the allowed range) and `W = STALL_WINDOW_TICKS + L`. Over the
last `W` ticks of the stream, for each joint, two path lengths are compared: `cmd` is the sum of
`|g[k][j] - g[k-1][j]|` over the OLDEST `STALL_WINDOW_TICKS` of those ticks (how far the generated
target travelled, whatever its direction, leaving out the newest `L` ticks), and `moved` is the
same sum over the measured angle across ALL `W` ticks. If `cmd >= STALL_MIN_TRAVEL_DEG` and
`moved < STALL_RATIO * cmd`: fault `stalled`. Nothing is decided before `W + 1` updates.
This is the arm that ignores the stream (reported: motion is ignored unless the queue is running).

Why the newest `L` ticks of the target are left out (BOARD.md ruling 125): the arm trails its
target, and a healthy arm is by definition one that trails by no more than the tracking lag (the
tracking monitor above faults one that trails further at speed). Travel the target made in the
last `L` ticks is travel such an arm may not have begun: when a joint starts briskly, from rest at
the start of a motion or after resting in the middle of a path, the target can cover
`STALL_MIN_TRAVEL_DEG` before the arm has moved a fifth of it. For an arm that repeats its target
`d <= L` ticks late, its travel over the `W` ticks is the target's travel over a span that
contains the oldest `STALL_WINDOW_TICKS` of them, so `moved >= cmd` and the rule cannot fault it.
The price is that an arm that stops dead is reported `L` ticks later than it would be without the
allowance.

What the rule is for, and what it is not for: it catches the arm that does not move, or barely
moves, while its target travels. At a steady speed `moved` spans `W` changes and `cmd` spans
`STALL_WINDOW_TICKS`, so an arm that makes a constant share `f` of every commanded change is
reported when `f < STALL_RATIO * STALL_WINDOW_TICKS / W` (0.148 with `L = 7`, 0.118 with
`L = 14`), not when `f < STALL_RATIO`. An arm that follows at a larger share is the tracking
monitor's to fault: its error grows with every tick (BOARD.md ruling 125(d)).

Path lengths, not the net change over the window, are compared because a joint may turn back in
the middle of a path (a straight line of the tool often makes one do so): the arm trails its
target, so around the turn the two NET changes over a window can differ in size and even in sign
on a healthy arm, while the two path lengths stay close (BOARD.md ruling 122). An arm that moves
the wrong way is not this monitor's business: the tracking monitor above faults it.

| Speed of the joint | `track` | `window` |
|---:|---:|---:|
| 0 deg/s | 1.0 deg | 2.0 deg |
| 4.5 deg/s (25 % of 18) | 1.9 deg | 3.35 deg |
| 18 deg/s | 4.6 deg | 7.4 deg |
| 36 deg/s | 8.2 deg | 10.0 deg |

These thresholds are *provisional*. They assume the arm follows a moving target about 0.1 to
0.15 s behind. Section 16 replaces `TRACK_LAG_S`, `GUARD_LAG_S`, `SETTLE_TIMEOUT_S`,
`STOP_PLANNED_TIMEOUT_S` and `HEARTBEAT_TIMEOUT_MS` with measured values.

## 11. The watchdog inside the loop

`PLAN.md` item 11; `session.md` 6. The loop keeps, for the active motion, `t_alive_ns`: the
greatest **effective time** it has been given (the server-clock time at which the tab sent the
`motion_start` or a `motion_heartbeat`). On every tick of a hold-mode motion in `RUNNING`:

```
if now_ns - t_alive_ns > HEARTBEAT_TIMEOUT_MS:   planned stop, end_reason heartbeat_lost
```

- The check is made by the motion thread on its own clock. Nothing outside the thread can extend a
  motion except by delivering a heartbeat the tab really sent; heartbeats delivered late in a
  burst carry old effective times and extend nothing.
- The loop takes a heartbeat's effective time as no later than its own present time, so a time in
  the future (a tab clock that ran ahead) can never keep a motion alive beyond the timeout. The
  start's effective time is clamped in the same way (BOARD.md ruling 92).
- The start counts as the first heartbeat, so a start that reaches the loop older than the timeout
  never moves the arm. This is the deadline of `PLAN.md` item 11; the session layer refuses
  earlier, at 150 ms (`late`).
- A heartbeat for any motion but the active one, or after the stop began, is ignored.
- A click-mode motion (a step) has no heartbeats. It is bounded at 10 mm or 5 deg, ends on
  `motion_stop`, Stop, a fault, lock loss or the loss of its connection, and is covered by every
  monitor.
- A frozen web layer therefore stops a held motion within the timeout; a frozen motion thread
  stops sending, and the arm comes to rest by itself; a killed process likewise (`PLAN.md` item
  16).

## 12. The Stop sequence and its escalation

`PLAN.md` item 12; `core.md` 7.4 (`stop`), 5 (`StopView`). The sequence is a pure state machine,
`StopSequencer` in `backend/safety/stop.py`, advanced by the supervisor every 20 ms. It is the
first thing in each supervisor cycle and runs in a guarded step of its own, so that an exception
anywhere else in the cycle can never hold back the escalation (ruling 89). It is built in M4,
where no stream exists yet, and is unchanged by M5 except for the fault latch described below.

Inputs each cycle: the time; `stream_active`; `drag_ours`; and `motionless` (true, false, or
unknown when feedback is not fresh), which is the reader's rest rule of `core.md` 4.3 without its
"no stream" clause. Outputs: the phase, and the actions `send_stop_drag`, `abort_stream`,
`send_reset`, `send_disable`, each issued at most once per run of the sequence (BOARD.md ruling
141(e): "per sequence" was the wording before a sequence could be started again under one latch,
below; a restart is a new run and issues its actions again).

**Two kinds of latch.** `latch(cause, inputs, fault=False)` is the Stop the operator pressed, and
Take Over: the sequence starts in `PLANNED_STOP`. The two drag-mode causes of Phase 4,
`drag_speed` and `drag_stop_failed` (`gripper.md` 11), are latched in the same way, at the
planned-stop rung, by the server itself: there is no stream and no target to clear, and the first
thing to send is `StopDrag()`. `latch(cause, inputs, fault=True)` is a **fault
latch**: a motion fault of any kind (section 6), a stream that the core ended because of an event
around it (section 6), or a `stop` that the server asks for with cause `halt_failed`. It starts
the sequence at the `RESET_ROBOT` rung, armed, counted from the latch, and the latch call itself
returns `abort_stream` and `send_reset`, so that the controller's last target is cleared at once
(after `send_stop_drag` if drag mode of ours is on). The reset of a fault latch is not issued
again by the escalation. The reason (BOARD.md rulings 73 and 74): a motion fault found while the arm still follows a target
leaves the controller holding a target the arm has not reached, and the arm moves to it once it
is freed.

At the moment the latch is set the sequence is **armed** if it is a fault latch, a stream was
active, drag mode of ours was on, or fresh feedback showed the arm not motionless. Otherwise it is
**unarmed**.

| Phase | On entry | Leaves to `AT_REST` when | Escalates when |
|---|---|---|---|
| `PLANNED_STOP` | the loop makes its planned stop and holds (section 4); `StopDrag()` if drag mode of ours is on | `motionless` is true and no stream is active | armed, and `STOP_PLANNED_TIMEOUT_S` has passed |
| `RESET_ROBOT` | `abort_stream`; `ResetRobot()` as a `STOP` job; a fault latch enters here at the latch | `motionless` is true | `STOP_RESET_TIMEOUT_S` has passed |
| `DISABLE_ROBOT` | `DisableRobot()` as a `STOP` job (this is also a session reset) | `motionless` is true | `STOP_DISABLE_TIMEOUT_S` has passed |
| `ESTOP_REQUIRED` | the UI shows the full-screen instruction (below) | `motionless` is true | never |
| `AT_REST` | `stop` event `at_rest` | — | — |

- **Drag mode (Phase 4).** The core gives the sequencer `drag_ours` true when drag mode of ours
  is on, or when the newest view shows `drag_status == 1` and `drag` is granted, so that
  `StopDrag()` is issued for both. While a `StopDrag()` of the current latch has been issued and
  fresh feedback still shows `drag_status == 1` on an arm that reads ENABLED, the core gives
  `motionless` false: an enabled arm still in drag mode is never at rest for this sequence,
  however still it is, so a Stop whose `StopDrag()` was ignored escalates to `ResetRobot()` and
  `DisableRobot()` (`gripper.md` 11.4). Once the arm reads disabled the flag no longer counts (a
  disabled arm is on its brakes; a drag flag that stays on would otherwise keep the sequence, the
  E-stop instruction and Clear Stop's refusal for ever: BOARD.md ruling 141(b)).
- Unknown counts as not motionless. An **unarmed** sequence never escalates while the arm stays
  still: it waits in `PLANNED_STOP` until fresh feedback shows the arm motionless. If fresh
  feedback then shows the arm moving, or a stream becomes active, it becomes armed and the first
  rung is counted from that moment. A robot that is disconnected or powered off when Stop is
  pressed therefore shows no escalation, and `clear_stop` stays refused (`stop_in_progress`,
  guard G2) until its state is known.
- A rung whose command cannot be sent (dashboard link down) is entered and timed all the same.
  **Without the `power` capability there is no sequence at all**: a robot whose `power` is not
  available has no Stop latch, so nothing ever starts a sequence for it (`core.md` 3.1 and 7.3;
  BOARD.md ruling 167, which removed the words "or no `power` capability" from this sentence:
  such a sequence ran every rung with nothing sent and put the E-stop instruction over the page
  for a robot the dashboard never commanded).
- Each rung's deadline is computed once, from the deadline of the rung before it, so the worst
  case from the latch to `ESTOP_REQUIRED` is the sum of the rung timeouts passed through however
  the calls are spaced: for an operator latch 4.0 s (1.5 + 1.0 + 1.5); for a fault latch, whose
  reset rung is counted from the latch, 2.5 s (1.0 + 1.5). At most one phase change happens per
  call.
- Each change of phase publishes a `stop` event (`escalated`, or `at_rest`). A restart of the
  sequence from rest (below) is a change of phase like every other: it publishes `escalated` with
  phase `planned_stop` (BOARD.md rulings 137(e) and 140).
- A second operator latch while a sequence is running changes nothing, and the first cause is
  kept. A **fault** latch while the planned stop of an operator's Stop (or a Take Over's) is
  running does not restart the sequence but takes it to the `RESET_ROBOT` rung at once, armed:
  the stream is aborted, `ResetRobot()` is queued, and the disable and E-stop times count from
  that fault (1.0 s and 2.5 s). The cause shown stays the first one. The fault is named in the
  `fault` of the `stop` event `escalated` and in the aborted motion's record (ruling 84). In any later phase
  a latch changes nothing. `clear_stop` discards the sequence.
- When the arm ignores an operator Stop's planned stop, the loop's own fault `not_settled`
  (section 4) is such a fault: it sends the reset when it fires, which with the provisional
  values is earlier than the sequence's own `STOP_PLANNED_TIMEOUT_S`. The escalation times count
  from whichever came first (ruling 104).
- Full-screen text for `ESTOP_REQUIRED` (it never covers the Stop region): "The arm has not
  stopped. Press the emergency stop button now. The dashboard's Stop did not stop it."

**Stop commands.** The core carries out the actions as `STOP` jobs of the dashboard worker
(`core.md` 4.4): they wait in one queue and are written by the reserved connection when
`reserve_stop_connection` is on and that connection is up and has no request in flight, otherwise
by the main one (BOARD.md ruling 127).

- A `STOP` job is queued whenever the `power` capability is granted, also while the dashboard link
  is known to be down (BOARD.md ruling 85). Whether it is still written when the link returns is decided there: a job
  is dropped once the sequence has reached `AT_REST` (`core.md` 4.4). Without `power` there is no
  latch and no sequence, so nothing is queued (ruling 167).
- Each job carries the number of the latch that queued it (BOARD.md rulings 86 and 104). Just before the job is written, on
  whichever connection, the core checks that the sequence still wants it: the latch that queued
  it is still set (not cleared by Clear Stop, and no later latch since). A job the sequence no
  longer wants is dropped and a line is logged. Reaching `AT_REST` does not withdraw a job: a
  fault latch's `ResetRobot()` clears a target the controller may still hold for an arm that is
  held back, and an arm that is held back reads as at rest within one supervisor cycle. What the
  check prevents is a reset delayed behind a slow exchange being written into a stream started
  after Clear Stop, which needs the latch to be clear.
- **A Stop command that was written and not answered is not written again, and the next rung
  does not wait for it** (BOARD.md ruling 127, which replaces the hand-over of rulings 3 and 86;
  the rule is `core.md` 4.4). A reply timeout means the connection stayed open for 2.0 s and the
  controller had the command: writing it again on the other connection made that one wait 2.0 s
  too, with the next rung's command behind it, so that a fault's `DisableRobot()` arrived 3.2 s
  late with the reserved connection and 1.2 s late without it (measured, T6.16b). The remedy for
  a command that did nothing is the next rung, and after the last rung the E-stop instruction. A
  command whose connection was closed or reset before the reply is different: that connection
  failed and the command may not have arrived, so it is written once more, at once, on whichever
  connection is free; and one that was never written goes back to the head of the queue. All three
  commands are idempotent: a second `ResetRobot()`, `StopDrag()` or `DisableRobot()` asks for
  nothing new.
- **The reset of a fault latch is owed until it has been written** (BOARD.md rulings 114(a) and
  116(d), (f)). A held-back arm reads at rest at once while the controller still holds its target,
  so two paths must not drop that reset. While the `ResetRobot()` queued for the current fault
  latch has not been written: `clear_stop` is refused with `stop_in_progress`; and the job is kept
  across a reconnect and when it goes back to the queue (BOARD.md ruling 127), at rest or not,
  for as long as its latch is the current one. The same holds for the reset that a fault during an
  operator's or a Take Over's planned stop queues; the reset of an operator Stop's own escalation
  is not owed. A reset counts as written when its exchange has ended: with a reply, or when the
  wait for the reply (2 s) has run out; one that was never written (no exchange, or the write
  failed) stays owed, and one whose connection was closed before the reply stays owed until its
  one re-write has ended in any of these ways or was closed too (ruling 127). A reset that the
  controller never answers therefore holds Clear Stop for up to 2 s more. An owed reset whose
  exchange ends as not allowed on its connection is no longer owed either, and that is logged at
  `ERROR` (BOARD.md ruling 141(e): it cannot happen with today's allow-lists, and it must not hang
  the day they change). Rulings 8 and 19 are
  unchanged for an operator's Stop and for `DisableRobot()`. Without `power` there is no latch,
  so nothing is queued and nothing is owed (ruling 167).
- **Clear Stop waits for every Stop command of its latch, queued or in flight** (BOARD.md rulings
  127 and 143(a)). While a `STOP` job of the current latch is queued, or claimed with its exchange
  not ended, `clear_stop` is refused with `stop_in_progress`, whether the reset is owed or not,
  and so is it while a `DisableRobot()` of the sequence is outstanding (`core.md` 7.3). With the
  check made at the claim this is what keeps a command of a cleared latch from ever being
  written: no job is claimed for a latch that is gone, and the latch cannot go while a job of it
  is queued, unwritten or unanswered. ("Queued" was added by ruling 143(a): the guard looked only
  at claimed jobs, and with one connection a Clear Stop a few milliseconds after Stop dropped the
  latch's queued `StopDrag()` unwritten.) So the state "an old latch's reset still queued under a
  new latch" can no longer be reached (ruling 145(c)).
- **Clear Stop also waits for what the latch interrupted** (BOARD.md rulings 143(a), 144, 145(a)
  and 146): the command of an operation that was in flight when the latch came must have ended and
  a fresh view that the robot sent after its end (`core.md` 4.3, `sent_after`; rulings 179 and
  181) must have been received; and a `StartDrag()` that was written
  and not answered holds Clear Stop until 3.0 s after its write. The complete list of what refuses
  Clear Stop, with what ends each refusal and the longest each can last, is the table of
  `core.md` 7.3. Measured on the fake robot, Clear Stop pressed every 2 ms from the latch with a
  `StartDrag()` in flight: accepted only after that exchange had ended, a newer view had come and
  drag mode was off (0.50 s where `StopDrag()` is obeyed, 3.05 s where it is ignored and the
  sequence disables the arm; with the view judged by when it was sent, ruling 181: 0.515 s with
  one connection and 0.534 s with the reserved one where it is obeyed, 3.07 s and 3.05 s where
  it is ignored); with the `StartDrag()` closed unanswered 50 ms after the latch:
  accepted at 3.000 s from the write, drag mode on only under the latch (0.50 to 0.51 s) and ended
  by the restart; with nothing in flight: 19 to 23 ms after the latch, as before the rulings.
- **Only the server gives a `stop` a cause** (BOARD.md ruling 114(b)). A `stop` command carries a
  `cause` (`halt_failed`, `drag_stop_failed`) only when its origin is `server`; the core ignores a
  `cause` from any other origin, and the REST Stop never sends one.

**How late a rung's command can be (BOARD.md ruling 127).** The sequence's rungs are entered on
time whatever the commands do; this is about when a rung's command is written. With `T` = 2.0 s
(the reply timeout of `ResetRobot()`, `StopDrag()` and `DisableRobot()`), `R` = 0.2 s (the first
reconnect delay of either connection), `c` the time to connect and have `RobotMode()` answered
(about 0.02 s on the fake robot; not known for the controller) and `W` = `STOP_ORDER_WAIT_S`
= 0.1 s: a single connection that wrote an unanswered command can write again `T + R + c` after
it; a second connection can write `W` after it. Worst cases with the provisional rung times
(`STOP_PLANNED_TIMEOUT_S` 1.5 s, `STOP_RESET_TIMEOUT_S` 1.0 s), each command named being read and
never answered on whichever connection carries it, both connections up and free at the latch,
`c` at most 0.3 s; times in seconds from the latch; a reset is written up to one tick period
(0.03 s) later still, for its fence:

| Sequence | Never answered | Command | Due | One connection: written, late | Two connections: written, late |
|---|---|---|---:|---|---|
| operator's Stop, arm keeps moving | `ResetRobot()` | `DisableRobot()` | 2.5 | 3.7 + c, **1.2 + c** | 2.5, 0 |
| operator's Stop in drag mode | `StopDrag()` | `ResetRobot()` | 1.5 | 2.2 + c, **0.7 + c** | 1.5, 0 |
| | | `DisableRobot()` | 2.5 | 2.5, 0 | 2.5, 0 |
| operator's Stop in drag mode | `StopDrag()`, `ResetRobot()` | `ResetRobot()` | 1.5 | 2.2 + c, 0.7 + c | 1.5, 0 |
| | | `DisableRobot()` | 2.5 | 4.4 + 2c, **1.9 + 2c** | 2.5, 0 |
| fault latch | `ResetRobot()` | `DisableRobot()` | 1.0 | 2.2 + c, **1.2 + c** | 1.0, 0 |
| fault latch in drag mode | `StopDrag()` | `ResetRobot()` | 0 | 2.2 + c, **2.2 + c** | 0.1, **0.1** |
| | | `DisableRobot()` | 1.0 | 2.2 + c, 1.2 + c | 1.0, 0 |
| fault latch in drag mode | `StopDrag()`, `ResetRobot()` | `ResetRobot()` | 0 | 2.2 + c, 2.2 + c | 0.1, 0.1 |
| | | `DisableRobot()` | 1.0 | 4.4 + 2c, **3.4 + 2c** | 2.2 + c, **1.2 + c** |
| shutdown in drag mode (`session.md` 10.1; the latch is 0.5 s after the request, and the `drag_stop` operation's own `StopDrag()` is unanswered on the main connection since the request) | `StopDrag()` | `ResetRobot()` | 1.5 | never written before the exit | 1.7 + c, **0.2 + c** |
| | | `DisableRobot()` | 2.5 | never written before the exit | 2.5, 0 |

When the connection is instead closed `d` seconds after the write (0 <= `d` < 2.0), the command
not carried out and its re-write answered: with one connection the re-write is written
`d + R + c` after the first write and the next rung's command is late by
`max(0, d + R + c - spacing)` (nothing for a close at once: 0.2 + c is less than every spacing);
with two connections the re-write is written on the other connection as soon as the close is seen
and no later rung is late. A request in flight on the main connection that is not a Stop command
(at most 2.0 s; 1.0 s for Modbus; 15.0 s for `PowerOn`) delays a Stop command by its remaining
time with one connection, and by `R + c` more when that request was never answered, because its
reply timeout closes the connection: 1.3 s at most behind a Modbus exchange, measured 1.17 s
(BOARD.md ruling 124(b)); and with two only while the reserved connection is waiting for a reply
too.

**The reserved connection never makes a Stop command later (invariant, BOARD.md ruling 127).**
For every course of events in which the controller's answer to a command does not depend on which
of its two connections carries it, each Stop command is first written with the reserved
connection no later than it would be written with the main connection alone, apart from the time
for one worker to wake the other (a few ms; the test, which compares two runs, allows 0.025 s,
and the fence's 0.03 s more for a reset after a motion: BOARD.md ruling 143 tightened it from
0.1 s when the worst measured margin had fallen from +60 ms to +3.5 ms). Why
the rule keeps it:
(1) the main worker claims the head of the queue exactly when it would take a `STOP` job alone
(it is up and has no request in flight), with two exceptions that cannot cost time: it leaves the
head to the reserved connection only while that one is up and free, and then that one writes it
at once (a reserved worker that is sleeping out an order wait is not free for this until its next
claim, `core.md` 4.4, BOARD.md ruling 137(d): as first written the main connection gave the head
to a reserved worker that was asleep, and a `ResetRobot()` went out at 101 ms with two
connections against 41 ms with one); and it waits out the order wait only behind a command that, alone, would be in flight on
the main connection itself and would hold the next one back until its reply or for 2.0 s, not
0.1 s. (2) The reserved worker puts nothing on the main connection: there is no hand-over and no
second write of an unanswered command, so the main connection is never busy with work that it
would not have alone. (3) The only jobs that come back from the reserved connection are one that
could not be written and one whose connection closed; each goes back to the head at once, where
the main connection claims it as in (1). What the measurement of T6.16b showed, a disable 2.0 s
later than with one connection, came from the two things this rule removes: a job queued behind
an unanswered one on the reserved connection, and the unanswered one written again in front of
it on the main connection.

**Drag mode that comes on under a latched Stop** (BOARD.md ruling 134(b)). A `StartDrag()` of an
operation can be on its way to the controller when Stop is latched (the check before an
operation's command is written, ruling 130(f), leaves only the instant between the check and the
bytes leaving), and drag mode can be started from outside the dashboard at any time. On a robot
with the `drag` grant whose arm reads enabled, fresh feedback that shows drag mode on under the
latch is never left alone. Two records decide what is done (BOARD.md rulings 135(a) and
137(b)). **While the sequence is in progress**, one more `StopDrag()` is issued per run of the
sequence, and only when the latch's last `StopDrag()` was ANSWERED (or dropped unwritten, or the
latch sent none): one that was written and not answered is not followed by another (ruling
127(b)), because a second unanswered command would hold its connection for another reply timeout
and delay the rungs behind it; the escalation continues either way (drag mode on is not
motionless) and ends in the disable. **When the sequence is at rest**, the restart below is made
when the latch's last `StopDrag()` has ENDED in any way (answered, timed out, closed, or
dropped), or the latch sent none: at rest no rung waits behind anything. While a `StopDrag()` of
the latch is still queued or its exchange open, neither is done. Clear Stop is refused
`stop_in_progress` whenever the newest fresh view shows drag mode on with the arm enabled,
whatever the state of that `StopDrag()`, until the dashboard has given up for the latch (ruling
137(i)). Drag mode seen on after a `StopDrag()` of the latch means on a view the robot sent
after that `StopDrag()`'s end (`core.md` 4.3, `sent_after`; ruling 181): a packet sampled before
it took effect must not spend a restart. After a latch that sent none, a view received after the
latch is enough: the latch decided on a view received before it, and every view received later
was sampled later. Whether one `StopDrag()` was issued before or after another ended is decided by the
jobs' order of issue, never by two clocks read at different moments: with clocks, a restart could
be spent while its new `StopDrag()` was still queued (BOARD.md rulings 141(d) and 142(c)).
At rest the sequence is started again from its first rung under
the SAME latch (number, cause and origin kept; not a fault latch), `StopDrag()` first, then
`ResetRobot()` and `DisableRobot()` at the usual times from the restart if drag mode does not end;
a `warning` notice `stop_sequence_restarted` says "Drag mode came on while Stop was set; the Stop
sequence runs again."; Clear Stop is refused `stop_in_progress` while a restart is due or runs. At
most three restarts per latch: if drag mode is seen on after the third has come to rest, an
`error` notice `drag_on_under_stop` says "Drag mode is on although Stop is set and the dashboard
could not turn it off. Use the physical E-stop." and nothing more is sent for that latch. Measured
on the fake robot (Stop pressed at rest with `StartDrag()` in flight): drag mode on at 505 ms,
`StopDrag()` at 508 ms, off at 510 ms; with `StopDrag()` ignored: reset 1.5 s and disable 2.5 s
after the restart, the arm disabled. With `StopDrag()` never answered at rest: before ruling
137(b) nothing was sent and Clear Stop was accepted after 8 ms with drag mode on; since, a
restart at 12 ms, and Clear Stop accepted only after drag mode has ended (ruling 140).

Three more rules of the restart (BOARD.md rulings 137(e), 139 and 134(b)). (1) Under a FAULT
latch at rest the restart begins at the planned-stop rung like any other, with the cause kept:
the restart itself issues `StopDrag()` only and no second `ResetRobot()` (the reset that a fault
latch issues at the latch is not repeated; one follows only if the restarted sequence escalates
to its reset rung). (2) Under a
fault latch whose reset is still owed, the restart's `StopDrag()` follows that reset: the queue's
order of issue stands, and both commands stop. (3) A restart whose arm reads enabled again can
send a second `DisableRobot()` for one latch on its disable rung: the third allowed place of
`core.md` 7.3. A restart cannot go on for ever: at most three per latch, a disabled arm ends the
need for one (the drag flag does not count on an arm that reads disabled, above), and stale
feedback is guard G2's own refusal.

*Known limits* (BOARD.md ruling 127). (a) **One connection cannot write while it waits for a
reply**: the "one connection" column above, up to 1.2 s + c for a fault's `DisableRobot()`. The
reply timeout of the Stop commands stays 2.0 s and is not made shorter than the rung spacing:
how long this controller takes to answer them is not known, a timeout shorter than its real
answer would close the only connection in the middle of every Stop (a session reset; the
gripper's master forgotten), and nothing says that closing a connection on a `DisableRobot()`
still being carried out is harmless. Where the delay matters, the reserved connection removes it
(the guides recommend it wherever drag mode or a gripper is used). To be decided again when the
robot test has measured the answer times. (b) **Both connections waiting**: with two connections
a rung's command is late only when both wait for an answer at that moment, by at most the rest of
the earlier wait plus `R + c` (1.2 s + c in the table). (c) **A connection that stays open and
answers nothing** looks for 2.0 s like a controller that does not answer: a command written on it
is not written again, and the next rung goes out on time on a working connection; for
`DisableRobot()` nothing follows but the E-stop instruction. The reserved connection is polled
every `alarm_refresh_s`, so such a connection is found within that time plus 2.0 s. (d) The order
of two commands on two connections is the order of their writes on this PC (0.1 s apart, or after
the first one's reply); what the controller does with its two connections is its own, as for the
fence below. A re-write after a closed connection may reach the controller after a later rung's
command; none of the three commands enables the arm, releases a brake or starts a motion.

**The fence** (BOARD.md rulings 77, 78 and 83). `ResetRobot()` must reach the controller after the last `ServoJ`, not before it:
the two travel on separate connections, and a `ServoJ` that arrives after the reset makes the
controller hold a target again. Every `ResetRobot()` job is therefore written like this, on the
thread that writes it and never under the state lock:

1. Under one section of the state lock the core checks that the sequence still wants the job and
   sets the motion sink's fence (section 3). The sink returns the stamp of the last `ServoJ`
   written. From this point no `ServoJ` is written, however long the motion thread was stalled
   between reading its mailbox and sending.
2. The core sleeps (`time.sleep`, to an absolute `perf_counter_ns` deadline) until one tick period
   (`TICK_PERIOD_S`) after the stamp; at once if no `ServoJ` was written. The wait is at most one
   tick period.
3. The core checks once more that the sequence still wants the job, and writes it.

Step 1 is part of the claim of `core.md` 4.4 (BOARD.md ruling 127): from the claim to the end of
its exchange the job counts as claimed, also during the wait of step 2, so the next Stop command
is not written before it and Clear Stop is refused meanwhile.

A `ResetRobot()` job that is not a Stop command waits in the same way, without the checks of
steps 1 and 3. The fence is lifted when the next stream is admitted, never before. The latch itself, its event
and everything else are immediate; only the write of the reset waits.

*Known limit* (BOARD.md ruling 87). The fence orders the writes on this PC. It cannot order what the network or the
controller does afterwards (a retransmitted `ServoJ` segment, the controller reading its two
ports in another order). A late target is bounded by the guard window, and `DisableRobot()`
follows 1.0 s after the fault if the arm is not at rest. Aborting the motion socket at every
fault was considered and rejected for now: it costs a reconnect before every next motion and does
not help against the controller's own ordering.

**Reconciliation** (BOARD.md rulings 89 and 104). Each supervisor cycle the core compares its record of a running motion with
the loop. A cycle counts when the core shows a motion, the loop has no stream, and the motion was
admitted at least two tick periods ago (the loop takes a start at its next tick). After two
counted cycles in a row the core ends the motion with the fault `internal`: a `motion` event and a
motion record (`recorded_by` `core`) are made for it, a start still in the loop's mailbox is
refused, Stop is latched as a fault latch with cause `internal`, and an `error` notice with the
code `motion_state_mismatch` is published. A late record from the loop for the same motion is kept
with `superseded_by_core` true and changes nothing else. The record of a motion that the core
ended is kept also when a later step of the same supervisor cycle raises (BOARD.md ruling 114(c)).

**The motion thread is watched from outside** (BOARD.md rulings 114(e) and 116(d)). The loop finds
its own lateness only when it runs again. Each supervisor cycle, if the loop has an active stream,
the sink is not fenced, the core shows a motion, and nothing was written to the motion connection
for longer than `MAX_SEND_GAP_S` plus two supervisor cycles (190 ms), measured from the sink's
stamp of the last `ServoJ` or, before the first, from the admission, the core ends the motion as
the reconciliation does (a record made by the core) with the fault `loop_stalled` and latches Stop
as a fault latch with that cause: the fence, then `ResetRobot()`. It publishes no notice of its
own; the `stop` event says it. The loop's own report, when it runs again, is the late record of
that motion (`superseded_by_core`).

`halt` (take over, shutdown) is the planned stop alone, without a latch. If the motion has not
ended in time (3.0 s for a take-over; the budget of shutdown step 2, 1.5 s, at shutdown), the
server issues `stop` with cause `halt_failed`, a fault latch (`core.md` 7.4, `session.md` 5 and
10.1).

## 13. The planner

`PLAN.md` section 4 "Planning before moving", items 17 and 44. A plan is made on the planning
thread from one feedback view `V0` taken at admission (guard G7: limits configured, feedback
fresh, at rest): `q0` its joints, `P_fb` its pose, `u`, `t` its frame indices, and its two frame
definitions. Nothing moves. One plan per robot is being made at a time; a new request cancels the
one in progress (`cancelled`).

### 13.1 Kinematics calls

The planner calls the controller through a port with two operations, each one `QUERY` job
(`core.md` 4.4), so Stop-class and operator commands are never held up by more than one call:

```
fk(joints, user, tool) -> pose          PositiveSolution(j1..j6,user,tool)
ik(pose, user, tool, seed) -> joints    InverseSolution(x,y,z,rx,ry,rz,user,tool,1,{seed})
```

| Outcome of a call | Plan result |
|---|---|
| `ik` rejected (any non-zero ErrorID) | refused `no_solution`, naming the sample and its pose |
| `fk` rejected; a timeout; a lost link; a malformed reply; `busy` | refused `controller_error` |
| the plan was cancelled, or its session was reset | refused `cancelled` |

Planning stops at the first failed call, so at most one impossible pose is ever asked for per
plan. If an alarm appears within 0.5 s after a rejected `ik`, the core publishes a `notice`
(`code` `ik_failure_raises_alarm`), counts it in the motion health record (`PLAN.md` open
question 5), and **switches straight-line motion off for that robot until the server is
restarted** (BOARD.md, rulings on M4-M6, and ruling 66): from then on plans are made as with
`straight_line_motion: false` (section 17), so a linear go-to is refused `kinematics_mismatch`
and a joint go-to is still planned. The alarm itself is handled like any alarm.

### 13.2 Checks applied to every sample

For samples `i = 1 ... N-1`, in this order; the first failure refuses the plan with the sample
index, and the joint or pose where it applies:

| # | Check | Refusal |
|---:|---|---|
| K1 | (straight lines) `q_i = ik(P_i, seed = q_{i-1})` succeeds | `no_solution` |
| K2 | every joint of `q_i` satisfies the limit rule of 8.1 against `q_{i-1}` | `joint_limit` |
| K3 | (straight lines) no joint changes by more than `LINE_JUMP_MAX_DEG * spacing / nominal spacing` (never less than 0.3 deg) from `q_{i-1}` | `singularity` |
| K4 | (kinematics in use) `F_i = fk(q_i)` agrees with the intended pose `P_i` within `FK_POS_TOL_MM` and `FK_ANGLE_TOL_DEG`; for a joint path only the last sample has an intended pose (the point's) | `kinematics_mismatch` |

Orientation agreement is the angle between the two rotations when the convention is verified, and
otherwise the largest wrapped difference of the three angles.

Before the samples, with kinematics in use, the **self-check**: `fk(q0, u, t)` must agree with
`P_fb` (K4 tolerances), and for straight lines `ik(P_0, seed = q0)` must return `q0` within
`IK_SELF_TOL_DEG`; otherwise `kinematics_mismatch`. Every plan thereby repeats the Phase 0 probe at
the place the arm actually is.

### 13.3 Joint path (`goto_joint`)

1. The active frame indices and definitions must equal the point's (`FRAME_TOL`), else
   `frames_changed` (`PLAN.md` item 26 applies to joint moves too; decision).
2. The goal is the point's `joints_deg`; each must have zero violation, else `joint_limit`.
3. `N - 1 = max(1, ceil(max_j |goal[j] - q0[j]| / JOINT_SAMPLE_DEG))`; samples are evenly spaced on
   the straight line in joint space, so all joints start and arrive together.
4. Checks K2 and K4; tool travel by 9.3.

### 13.4 Result

A plan that passes is `ready`: its samples, metrics (5.2), frame indices, end pose (`F_{N-1}`, or
the point's pose without kinematics), whether it relied on the orientation convention, `q0`, and
the active tool index and that tool frame's six values as the feedback reported them when the
plan was made. A go-to plan also records the point's id and revision. Its token is bound to
`q0`, the session epoch, the client, and for a go-to the point's revision and the active frame
indices and definitions (`session.md` 7); it lives 60 s. At `motion_start` a plan whose active
tool (index or values) no longer matches the recorded one is void with the reason `tool_changed` (BOARD.md ruling 92). The summary's `duration_s` and `tool_speed_mm_s` are
computed for the speed fraction at that moment; the fraction in force when the motion starts is
the one used. The core keeps the last `PLANS_KEPT` plans per robot and forgets all of them at a
session reset.

## 14. Straight lines and Cartesian steps

### 14.1 Rotation mathematics

Rotation matrices and the two angle conventions are those of `preflight.md` C13:
`xyz_fixed` is `R = Rz(rz) Ry(ry) Rx(rx)`, `zyx_fixed` is `R = Rx(rx) Ry(ry) Rz(rz)`. Angles from
a matrix (`R[row][column]`, rows and columns from 0):

| Convention | `ry` | `rx` | `rz` | When `abs(sin ry) > 1 - 1e-12` |
|---|---|---|---|---|
| `xyz_fixed` | `asin(-R[2][0])` | `atan2(R[2][1], R[2][2])` | `atan2(R[1][0], R[0][0])` | `rx = 0`, `rz = atan2(-R[0][1], R[1][1])` |
| `zyx_fixed` | `asin(R[0][2])` | `atan2(-R[1][2], R[2][2])` | `atan2(-R[0][1], R[0][0])` | `rz = 0`, `rx = atan2(R[2][1], R[1][1])` |

The gimbal-lock threshold is `1 - 1e-12` (BOARD.md ruling 39; a band about 0.00008 deg wide).
Near the lock one orientation has more than one angle triple, so orientations are always compared
as rotations (the angle between them), never angle by angle.

`Rot(axis, a)` is `Rx(a)`, `Ry(a)` or `Rz(a)`. `Log` and `Exp` are the usual maps between a
rotation matrix and its rotation vector; the angle between `A` and `B` is the length of
`Log(A^T B)`.

### 14.2 Poses of a straight line

From start pose `P_0 = (p_0, R_0)` to goal `(p_G, R_G)`, with `theta` the angle between `R_0` and
`R_G` and `M = N - 1` segments:

```
M       = max(LINE_MIN_SEGMENTS, ceil(|p_G - p_0| / LINE_SAMPLE_MM), ceil(theta / LINE_SAMPLE_DEG))
lambda  = i / M
p_i     = p_0 + lambda * (p_G - p_0)
R_i     = R_0 * Exp(lambda * Log(R_0^T R_G))              angles of P_i from R_i by the verified convention
```

- If the goal's three angles equal the start's within `FK_ANGLE_TOL_DEG` (wrapped), the
  orientation is **unchanged**: every `P_i` carries the start's three angles as they are, no
  rotation mathematics is used, and the convention need not be verified.
- Otherwise the convention must be `verified` (section 15), else `orientation_unverified`; and
  `theta > LINE_MAX_ROTATION_DEG` is refused `no_solution` ("the tool would have to turn more than
  170 degrees; use the joint path").
- The spacing used by K3 is `max(|p_G - p_0| / (M * LINE_SAMPLE_MM), theta / (M * LINE_SAMPLE_DEG))`
  relative to nominal 1.

### 14.3 Cartesian step

Request: `frame`, `axis`, `direction`, `step` (`api.md` 5.5). The kinematics calls use **user frame
0 and the active tool index** `t` (decision), so "base" always means the robot's base axes whatever
user frame is active. `P_0 = fk(q0, 0, t)`; `e` is the unit vector of the axis; `d = direction *
step`.

| `frame` | Axis `x`, `y`, `z` (`d` in mm) | Axis `rx`, `ry`, `rz` (`d` in deg) |
|---|---|---|
| `base` | `p_G = p_0 + d e`; orientation unchanged | `p_G = p_0`; `R_G = Rot(axis, d) R_0` (about the base axis through the tool centre point) |
| `tool` | `p_G = p_0 + d R_0 e`; orientation unchanged | `p_G = p_0`; `R_G = R_0 Rot(axis, d)` (about the tool's own axis) |

- A translation along base axes needs no convention. The other three kinds use `R_0` and so need
  it verified.
- For a rotation step the intermediate rotations are `Rot(axis, lambda d) R_0` or
  `R_0 Rot(axis, lambda d)`, which is the same as 14.2.
- A step is `run_mode` `click` (`PLAN.md` section 10, "consequences"); the rule is one constant.

### 14.4 Linear go-to (`goto_linear`)

Frames must equal the point's (`frames_changed`). The calls use the point's `user_index` and
`tool_index`, which are the active ones. `P_0 = fk(q0, u, t)`; the goal is the point's `pose`. The
arm arrives at the pose; its joints may differ from the point's stored joints if the path leads to
another configuration (decision: the pose is what a linear move promises).

## 15. The orientation-convention verifier

`PLAN.md` item 46. One per robot, in `backend/control/orientation.py`, evaluated by the supervisor
five times a second on the newest fresh view, moving or not. It decides nothing but its own status.

For a view with `actual_quaternion` not all zeros and of length within 0.001 of 1, compute the
quaternion of `tool_vector_actual`'s angles under each convention and compare with the reported
one as `preflight.md` C13 does (`CONVENTION_MATCH`). The view's **bucket** is its three angles each
divided by `CONVENTION_BUCKET_DEG` and rounded.

| Evaluation | Effect |
|---|---|
| exactly one convention matches | that convention gains the view's bucket in its set of **discriminating poses**; the other convention is **excluded** |
| both match | nothing |
| neither matches | a contradiction for both |

| Status | When |
|---|---|
| `unavailable` | no view of this server run has had a usable quaternion |
| `unverified` | fewer than `CONVENTION_MIN_POSES` discriminating poses for any one convention |
| `verified` (`xyz_fixed` or `zyx_fixed`) | one convention has at least `CONVENTION_MIN_POSES` discriminating poses and has never been excluded |
| `contradicted` | both conventions are excluded; or, after `verified`, `CONVENTION_FAIL_COUNT` consecutive evaluations did not match the verified convention |

- The status lasts for the server run and starts again at the next (decision: nothing about the
  convention is stored). `contradicted` is final for the run.
- While not `verified`, every plan that needs the convention is refused `orientation_unverified`,
  with the message saying how many varied poses are still needed, or that the controller reports
  no quaternion. Joint jog, joint go-to and base-axis translation steps are unaffected.
- **Re-checked continuously:** if the status leaves `verified` while a stream runs a plan that
  relied on it, the fault `orientation_check` stops that motion; ready plans that relied on it
  become void.
- A status change publishes a `notice` (`code` `orientation_convention`).
- Known limit: if this controller never fills the quaternion (Phase 0, check C07), the status
  stays `unavailable` and those moves stay refused until a different verifier is specified.

## 16. The characterisation run

`PLAN.md` item 10. The provisional thresholds are guesses about how far the arm trails its target.
The Phase 3 robot test measures it and the result replaces them.

**What is measured.** Every motion produces a motion record (section 18) holding, among others:

| Field | Definition |
|---|---|
| `lag_s` | over the ticks at cruise (`v >= 0.9 v_s`), the 95th percentile of `e[lead] / v_lim[lead]` for the leading joint (the one with the largest `Dj`). It is how long the measured arm trails the commanded target, so it includes the delay of the command and of the measurement (up to one tick and one feedback period) on top of the arm's own response; it is not the follower's bare time constant (ruling 79) |
| `stop_time_s` | from the tick the planned stop began to the tick the arm was first settled |
| `stop_distance_deg` | travel of the leading joint's measured angle over that time |
| `settle_time_s` | from the profile's last moving tick to settled |
| `speed_deg_s` | `v_lim[lead]` |

**Procedure** (in `docs/robot-day.md`, Phase 3): for each joint, each direction, and each speed
fraction 0.05, 0.25, 0.5 and 1.0, hold the jog for at least 2 s and release: 48 motions. Then save
diagnostics.

**Which records are used** (BOARD.md ruling 94). A calibration is made only from records that the real robot produced
in one deliberate session. `characterise report` uses a record only if it is not simulated
(`simulated` false), its `host` is the configuration's host for that robot, it has no `fault`
(also when its `end_reason` is `released`), it is not marked `superseded_by_core` and is not the
record of an aborted motion (BOARD.md rulings 114(g) and 115(e); each is left out with its own
reason in the account), and its joint speed cap, tool reach and payload are those of the newest
such record. Of those, by default it uses the records of the newest server run that has any
(`server_instance_id`); the newest run is the run of the last record in the file, which is
appended in order, not the one with the latest clock time. With `--since UTC_TIME` it uses every
such record made at or after that time instead (a run of 48 jogs that a restart interrupted).
Only `joint_jog` records that ended `released` enter the measurements; a step or a go-to never
does. A record without the
fields that name the robot, the run and the setup (section 18) is left out. The tool prints which
run or time span it used, how many records it left out, and why.

**Tool.** `python -m backend.tools.characterise report ZIP --robot ID [--since UTC_TIME]
[--config PATH]` reads the motion records from a diagnostics zip, selects them as above, checks
coverage (every one of the 48 cells has a record with at least 1 s at cruise and `end_reason`
`released`), prints the table, and writes the calibration document beside the zip
(`{zip name}.motion-calibration.json`). The joint speed cap used in the derivation is the cap of
the records, which may be lower than the configured one. `... apply FILE --robot ID` stores it
as `data/state/motion-calibration/{id}.json` (`format_version` 1, atomic, with a backup), after
the same refusals as the `phase` tool: no server running, a terminal, and the typed confirmation
`{id} calibration`. While it works it holds the checkout lock and the robot lock, as the server
does, so a server cannot start meanwhile. It refuses a document whose coverage is incomplete,
whose values do not follow from its measurements, or that was measured at a joint speed cap lower
than the configured one: the arm was not measured at the speed now allowed.

**A calibration is bound to the payload and the tool reach it was measured with** (BOARD.md
ruling 117(c)). The records `report` selects were all made with one payload and one reach (above),
and the document records them in `measured`: `payload` (`mass_kg`, `center_mm`) and
`tool_reach_mm`, beside the joint speed cap. They equal the configuration's when the mass agrees
within 0.001 kg and each centre coordinate and the reach within 0.01 mm; a robot without an end
effector has reach 0. `report` prints both and says in a line of its own when they differ from
the present configuration ("apply will refuse this document"). `apply` refuses a document whose
payload or reach differs from the configuration's ("measured with payload {..} and tool reach
{..} mm, but the configuration has {..}: the arm was measured as another setup. Run the
characterisation again."), and a document without the two fields ("made before calibrations
recorded the payload and the tool reach. Run `characterise report` again on the diagnostics
file."). Otherwise a payload edited to cure drift in drag mode would silently keep thresholds
measured with another payload.

**Derived values**, with `tau` the largest `lag_s`, `settle` the largest `settle_time_s`, and
`d_cap` the largest `stop_distance_deg` among records at fraction 1.0, over the records the tool
selected, and `Vcap` the joint speed cap of those records:

| Parameter | Derived value | Bounds |
|---|---|---|
| `TRACK_LAG_S` | `2.0 * tau` | 0.05–0.40 |
| `GUARD_LAG_S` | `3.0 * tau` | `TRACK_LAG_S + 0.05`–0.50 |
| `SETTLE_TIMEOUT_S` | `2.0 * settle` | 0.5–2.0 |
| `STOP_PLANNED_TIMEOUT_S` | `0.5 + SETTLE_TIMEOUT_S` | 1.0–2.5 |
| `HEARTBEAT_TIMEOUT_MS` | `1000 * (8.0 - d_cap) / Vcap` | 200–300 |

The heartbeat rule **aims** at this: with the tab gone at full speed, the leading joint travels
at most 8 deg before it is at rest. It is not a guarantee (BOARD.md ruling 95). When the value the rule gives is below
the lower bound of 200 ms, the bound is used and the 8 deg cannot be met at this cap; `report`
says so.

When a derived value is clamped to its bound, `report` says so in a line of its own: `Clamped:
{NAME} ({raw} -> {used})`, and for the heartbeat, in a further line, the distance the arm can
travel with the shortest timeout.

**Loading.** The server reads the calibration of each real robot once, when it builds the robot's
core (`core.md` 3.2): only that robot's own file, `data/state/motion-calibration/{id}.json`. It
applies a document only if its `robot_id` and `host` equal the configuration's, the joint speed
cap it was measured at is not below the configured cap, and the payload and tool reach it was
measured with equal the configuration's (ruling 117(c); a document without those two fields is
unusable, and the notice says to run `characterise report` again); it clamps every value to the
bounds. A
file it cannot use gives the provisional values and an `error` notice with the code
`calibration_unusable`. A usable file whose thresholds are inconsistent at the configured joint
speed cap (the tracking window must stay below the guard window at every speed up to the cap) is
refused: motion is unavailable for that robot (`calibration_inconsistent`, `api.md` 2) and an
`error` notice with that code is published. A simulated robot always uses the provisional values.
`GUARD_CEILING_DEG` and the margins are never calibrated.

## 17. When the kinematics commands are not usable

`PLAN.md` decisions 32 and 39. Three things can say so:

| Source | Effect |
|---|---|
| the Phase 0 report says `decision_32: not_usable`; the operator sets `straight_line_motion: false` (robot-day procedure) | every `cartesian_step` and `goto_linear` plan is refused at once with `kinematics_mismatch` and the message "Straight-line motion is switched off for this robot, because its kinematics commands did not pass the Phase 0 check. Joint jog and joint moves still work." |
| the self-check or K4 of a plan fails | that plan is refused `kinematics_mismatch`; nothing is latched; the next plan checks again |
| a kinematics call is slow | a plan slower than `PLAN_TIMEOUT_S` is refused `controller_error`; a median call time above 10 ms in a plan publishes a warning `notice` |

With `straight_line_motion: false` the server sends **no** `PositiveSolution` or `InverseSolution`.
Joint jog is unchanged. A joint go-to is planned without them: checks K2 only, tool travel by the
lever-arm bound of 9.3, and the end pose reported is the point's stored pose.

The queue-command fallback (`MovL`, `RelMovLUser`, `RelMovLTool`) is **not built** (decision 39).
`QUEUE_MOVE` stays unreachable, the commands stay on the never-sent list of `protocol.md` 4.6, and
`PLAN.md` item 14 holds trivially. Building it needs a new specification.

## 18. Records, diagnostics and logs

- **Tick ring:** the last 2,000 ticks with a stream active (60 s): tick index, due and wake times,
  send time, state, `s`, `v`, generator target, sent target, measured position, packet sequence,
  freshness, tracking error, measured tool speed, flags (clamped, skipped ticks).
- **Motion record,** one per motion, the last 200 kept: ids, kind, request, speed fraction,
  `v_lim`, path metrics, start, stop-begin, profile-end and settled times, `end_reason`, fault and
  its measurements, the fields of section 16, peak tracking error per joint, peak measured tool
  speed, tick count, late ticks (woke more than 5 ms after due), skipped ticks, longest send
  interval, `ServoJ` replies seen, and the fields of the table below.

  | Field | Definition |
  |---|---|
  | `fault_detail` | the fault's measurements: for `guard_violation`, section 8.2; for `stale_feedback`, `rule` (`silent`, `frozen_clock`, `backlog` or `no_sample`), `age_ms` (since the newest packet was received), `lag_ms` and `controller_dt_ms` of that packet (`core.md` 4.3), null when there was no sample; when the core ended the stream, the core's figures |
  | `release_reason` | for `end_reason` `released` by the page, the page's reason for letting go (`api.md` 6.3, `motion_stop`); otherwise null. `end_reason` stays `released` |
  | `arrival_error_deg` | for a planned motion that ended `arrived`: the largest joint difference between the measured position of the newest fresh view and the path's last sample (section 6); otherwise null (Phase 4) |
  | `host` | the robot's configured host |
  | `simulated` | true for a robot the server started a fake robot for |
  | `server_instance_id` | the id of the server run that made the record |
  | `joint_speed_cap_deg_s` | the configured joint speed cap in force |
  | `tool_reach_mm` | the end effector's `reach_mm` in force (0 without an end effector) |
  | `payload` | `mass_kg` and `center_mm`: the configured payload, the one sent with every Enable |
  | `recorded_utc`, `robot_id` | when the record was made, and for which robot |

  A motion that the core ended itself (fault `internal`) has a record made by the core
  (`recorded_by` `core`); a late record from the loop for the same motion is kept with
  `superseded_by_core` true.
- **Motion records on disk** (BOARD.md rulings 94 and 101). Each record is also appended, as one JSON line, to
  `data/state/motion-records/{id}.jsonl`, so that a restart during a characterisation run loses
  nothing. A simulated robot's file is `data/state/motion-records/sim/{id}.jsonl`: a real robot
  never reads or writes it, and the other way round. The file is bounded at 4 MiB (about 2,000
  records): when it passes that, the oldest half of its lines is dropped by an atomic rewrite. Two
  things never go to disk: a client id (every `*client_id` is blanked) and a raw `perf_counter_ns`
  value (every `*_ns` is blanked). Records are appended by a thread of their own, never by the
  motion loop. When the file does not end with a newline (a kill cut the last line short), the
  next record starts on a new line, so a torn last line costs one record and not two; a line that
  is not a JSON object is skipped when the file is read. Copying the tick ring holds its lock only
  for three flat copies of its storage; the rows are made from the copies afterwards, one at a
  time. The records file is trimmed without any call over the whole file (`core.md` 1,
  "Interpreter").
- **Motion health:** loop interval statistics since start (count, late fraction, maximum, skips);
  `servoj_replies` (`none_seen` or `seen`); the calibration in use and its source; the verifier's
  status and counts; kinematics call statistics; `ik_failure_raises_alarm` count; and
  `motion_port`: `sends_total`, `replies_total`, `error_replies_total`, `fenced_sends` (the
  `ServoJ` commands that the fence of section 12 kept off the connection), `late_replies` and
  `late_error_replies` (section 3).
- The diagnostics zip (`core.md` 12) gains `robots/<id>/motion_tail.jsonl`,
  `motion_records.jsonl`, `motion_health.json` and `plans.jsonl` (the kept plans without their
  samples, plus the last refused plan with its refusal).
- **Log:** individual sends are not logged. Each motion's start and its record are logged by
  `cr3.control.motion` at `INFO`; each fault at `WARNING`; each planner call is an ordinary
  dashboard exchange and is logged as such.

## 19. Invariants

The property tests of M5 prove these over arbitrary inputs. They are the contract of this document.
The property tests of M6 prove I1, I3, I5, I8 and I10 again for go-to paths, and I12.

| # | Invariant |
|---|---|
| I1 | Every `ServoJ` sent is within `window[j]` of the measured position used on that tick, for every joint, and `window[j] <= GUARD_CEILING_DEG` (`PLAN.md` item 9). |
| I2 | Every `ServoJ` sent satisfies the limit rule against the one before it; motion that reduces a violation is never refused (item 13). |
| I3 | Between consecutive ticks no generator target moves a joint by more than `v_lim[j] * TICK_PERIOD_S`, and `v_lim[j] <= f * Vcap <= 36 deg/s`; for a jog, `v_lim[j] * lever[j] * pi/180 <= f * Vt`. |
| I4 | No `ServoJ` is sent while a hard gate condition fails, in `IDLE`, or after an abort. |
| I5 | The first target of every stream is within `START_TOL_DEG` plus `step_bound` of the measured position. |
| I6 | After a stop begins, `s` advances by no more than the stop distance given in section 5.4 for the speed at that moment, never decreases, and the motion never returns to `RUNNING`. |
| I7 | A motion in `RUNNING` in hold mode never outlives its newest effective heartbeat time by more than the timeout plus one tick. |
| I8 | A plan or confirmation token is honoured at most once, and only while everything it was bound to still holds (item 17). |
| I9 | No code path emits a queue-move command (item 14), and nothing but `MotionLoop` calls `MotionClient.send`. |
| I10 | No `ServoJ` moves any joint farther from the previous one sent than `step_bound`, except the first of a stream, which may move up to `START_TOL_DEG` plus `step_bound` from the anchor (section 8.2). |
| I11 | No `ServoJ` is written while the fence is set, and a `ResetRobot()` is written no earlier than one tick period after the last `ServoJ` written (section 12). |
| I12 | No `ServoJ` is sent while the feedback reports drag mode (`drag_status == 1` or mode 6): the table refuses the start, and the gate (R5, R10) ends a stream (Phase 4). |
