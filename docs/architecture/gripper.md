# The gripper and drag mode

Covers the DH Robotics AG-105-145 driver (`dh_ag145`) over the controller's Modbus commands, the
payload sent on enable, and drag mode. All of it is Phase 4 (M6). It builds on `protocol.md` 4.3,
4.4 and 10 (commands and registers), `core.md` 3.3, 4.4 and 7 (driver interface, job priorities,
commands), `session.md` 7 and 10 (confirmations, shutdown) and `api.md` (routes and models, which
it does not change). Signatures, file ownership and tests are in
`docs/tasks/M6-phase4-points-gripper.md`.

Every number is a **decision** unless tagged; *provisional* ones are settled by the Phase 4 robot
test.

Contents: 1 structure · 2 parameters · 3 the Modbus master · 4 transactions and failures ·
5 polling and state · 6 verified writes · 7 home and the direction check · 8 move and force ·
9 what never happens · 10 payload · 11 drag mode

## 1. Structure

| Module | Holds |
|---|---|
| `backend/robot/modbus.py` | builders and parsers for the four Modbus commands; `ModbusPort`, which runs them on a dashboard client |
| `backend/robot/dh_ag145.py` | register addresses, value ranges, the opening conversion, the write allow-list, state decoding. Pure; no sockets |
| `backend/core/end_effector.py` | `EndEffectorManager`: master lifecycle, polling schedule, home and move procedures, the `EndEffectorView` |
| `backend/core/drivers.py` | registers `dh_ag145` with `implemented = true` |

Every Modbus exchange is a job on the dashboard worker (`core.md` 4.4): reads are `QUERY`, writes
and master create and close are `COMMAND`. The manager is advanced by the supervisor and never
touches a socket itself. The Modbus commands are on the dashboard allow-list only when `gripper`
is granted (`core.md` 3.1).

## 2. Parameters

| Name | Value | Unit | Meaning |
|---|---:|---|---|
| `MODBUS_REPLY_TIMEOUT_S` | 1.0 | s | per exchange (`protocol.md` 3.6) |
| `POLL_IDLE_S` | 0.5 | s | polling period |
| `POLL_ACTIVE_S` | 0.1 | s | polling period while homing, while `grasp` is `moving`, and for 5 s after any write |
| `FAILURES_TO_DOWN` | 3 | — | consecutive rejected transactions that mark the gripper `failed` |
| `REOPEN_AFTER_REJECT_S` | 2, 5, 10, 30, 30 ... | s | waits before opening again after rejections |
| `REOPEN_AFTER_TIMEOUT_S` | 30, 60, 300, 300 ... | s | waits before opening again after a timeout or a closed connection |
| `HOME_START_TIMEOUT_S` | 1.5 | s | register 256 must read 1 within this after the write |
| `HOME_TIMEOUT_S` | 15.0 | s | *provisional*; homing must finish within this |
| `END_BAND_PERMILLE` | 50 | per mille | "at an end of travel" means within this of 0 or 1000 |
| `MOVE_MIN_INTERVAL_S` | 0.25 | s | least time between two position writes (four a second, `PLAN.md` item 24) |
| `DRAG_SPEED_LIMIT_FACTOR` | 1.20 | — | drag mode ends when the tool moves faster than this times the tool cap |
| `DRAG_UNATTENDED_S` | 10.0 | s | drag mode ends when the web layer has not reported a connected browser for this long |

Config key added by M6 (optional): `robots[].end_effector.open_at_1000` (bool, default `true`):
whether register value 1000 is the fully open end. `robots[].end_effector.reach_mm` is defined in
`motion.md` 2.

## 3. The Modbus master

The controller keeps at most five masters, they outlive the connection that made them, and a
crashed client leaks one (vendor; `PLAN.md` item 23).

**A master is wanted** while: `gripper` is available, the dashboard link is up, and the robot is
powered (`robot_mode` not 1 or 3). When one is wanted and none is held, the **open procedure**
runs, as one job sequence:

| Step | Exchange | On failure |
|---:|---|---|
| 1 | for every index this server run remembers as stale: `ModbusClose(<index>)` | ignored |
| 2 | `ModbusCreate(127.0.0.1,60000,<slave_id>,1)`; the reply's one integer, 0 to 4, is the index | rejected: step 3. Any other value: failed transaction |
| 3 | cleanup, once: `ModbusClose(0)` to `ModbusClose(4)`, outcomes ignored; then step 2 again | rejected again: the gripper is `failed`, reason `no_master` |
| 4 | `GetHoldRegs(<index>,512,3,U16)` | `ModbusClose(<index>)`; `failed`, reason `no_answer` |
| 5 | `GetHoldRegs(<index>,257,1,U16)` (force), `GetHoldRegs(<index>,259,1,U16)` (reference position), `GetHoldRegs(<index>,769,1,U16)` (initialisation direction) | as step 4 |

After step 5 `comms` is `ok`. Step 3 closes masters this server did not make; that is intended,
because nothing else may be controlling the robot (`CLAUDE.md` rule 2).

**The master is released** (`ModbusClose`) in shutdown step 5 (`session.md` 10.1) and when it is no
longer wanted while the link is still up. **It becomes stale** at a session reset (`core.md` 7.5)
and when the dashboard link is lost: the index is remembered, the gripper is `not_connected`, and
the next open procedure closes it first, so reconnects do not leak masters.

## 4. Transactions and failures

A transaction is one exchange. Its outcomes:

| Outcome | Class | Effect |
|---|---|---|
| ErrorID 0 with the expected number of integer values in range | success | the failure count returns to 0 |
| any other ErrorID; a wrong number of values; a value outside its register's range | rejected | counted; at `FAILURES_TO_DOWN` in a row the gripper is `failed` (reason `rejected`), the master is closed and marked stale, and the open procedure runs again after `REOPEN_AFTER_REJECT_S` |
| `ReplyTimeout`, `ConnectionClosed`, a malformed reply | timeout | the dashboard connection is closed by the transport (M1), so the dashboard link drops and the session is reset as for any link loss; the gripper is `failed` (reason `timeout`) |

**After a timeout-class failure the open procedure runs again only after `REOPEN_AFTER_TIMEOUT_S`,
and only while `session_enabled` is false** (decision). What the controller does when the gripper
does not answer is not documented: if it takes longer than 1 s to say so, every attempt costs the
dashboard connection, and an attempt must never cost an enabled session twice. The waits are kept
across link losses and session resets and return to their start after a success. The Phase 4 robot
test records what the controller really does.

`comms` in `EndEffectorState`: `not_connected` (no master is wanted, or none has been opened yet),
`ok`, `failed`. Guard G10's "last transaction succeeded" means `comms == ok`. Changes publish
`end_effector` events `comms_failed` and `comms_restored`, with the reason in the message:

| Reason | Message |
|---|---|
| `no_master` | "The robot could not open a connection to the gripper (all its Modbus connections are in use)." |
| `no_answer`, `rejected` | "The gripper does not answer. Check its cable and that the arm is powered." |
| `timeout` | "The robot did not answer a gripper request in time. The dashboard reconnected to the robot. The gripper will be tried again while the arm is disabled." |
| `write_not_verified` | "The gripper did not accept a setting (register {addr}: wrote {v}, read {r})." |

## 5. Polling and state

While `comms` is `ok` the manager queues one poll, `GetHoldRegs(<index>,512,3,U16)`, every
`POLL_IDLE_S` or `POLL_ACTIVE_S`; a poll is skipped while the previous one is still queued. Polls
continue in every robot state in which a master is wanted, including `STOP_LATCHED` and `ERROR`:
they only read.

| Register | Value | `EndEffectorState` |
|---|---|---|
| 512 | 0, 1 | initialised; see `homed` below |
| 513 | 0, 1, 2, 3 | `grasp`: `moving`, `at_target`, `holding`, `dropped` |
| 514 | 0–1000 | `opening_permille`, through the conversion |
| 259 (after each write) | 0–1000 | `target_permille`, through the conversion |
| 257 (after each write) | 20–100 | `force_percent` |

`age_ms` is the time since the last successful poll. A change of `grasp` to `holding` publishes
`object_caught`; from `holding` to `dropped`, `object_dropped`.

**The conversion lives in one function** (`PLAN.md` item 24):

```
register = opening_permille           if open_at_1000 else 1000 - opening_permille
opening_permille = register           if open_at_1000 else 1000 - register
```

The API always means 0 closed and 1000 open. Nothing else in the code knows which way the register
runs.

**`homed`** is true when register 512 reads 1 **and** the direction check of section 7 has passed
in this server run (decision). It turns false when register 512 reads 0 (the gripper lost power).
A gripper found already initialised at server start therefore shows "not homed" until the operator
homes it once (`PLAN.md` section 4).

## 6. Verified writes

Only three registers are ever written, each through one function that refuses anything else with
`ValueError` before a job exists:

| Register | Allowed values | Read back as |
|---|---|---|
| 256 initialise | 1 only (never 165) | section 7 |
| 257 force | 20–100 | the same value from `GetHoldRegs(<index>,257,1,U16)` |
| 259 position | 0–1000 | the same value from `GetHoldRegs(<index>,259,1,U16)` |

A write is `SetHoldRegs(<index>,<addr>,1,{<value>},U16)` followed at once, in the same job, by its
read-back. A read-back that differs marks the gripper `failed` (reason `write_not_verified`), as if
`FAILURES_TO_DOWN` had been reached. A write is never repeated by the server; the operator repeats
the action.

## 7. Home and the direction check

`gripper_home` (`POST .../end-effector/home`; guards G10 and G3: a `gripper_home` confirmation, arm
at rest, no stream). While a home is in progress every `gripper_*` command is refused `busy`.

| Step | Action | Failure (`home_failed`, with this text) |
|---:|---|---|
| 1 | read register 769: the initialisation direction `d`, 0 (open) or 1 (close) | "The gripper reports an unknown initialisation direction ({d})." |
| 2 | write register 256 = 1; publish `homing`; poll registers 256 and 512 to 514 every `POLL_ACTIVE_S` | |
| 3 | register 256 reads 1 within `HOME_START_TIMEOUT_S` | "The gripper did not start homing." |
| 4 | register 256 reads 0 and register 512 reads 1 within `HOME_TIMEOUT_S` of the write | "Homing did not finish in {n} seconds." |
| 5 | **direction check:** the register position `r` (514) must be at the end the manual implies | below |

The manual says that with direction 0 the jaws "open and find the maximum position" (vendor), which
implies 1000 is fully open but does not say it outright (`protocol.md` 10). After homing the jaws
are at a known physical end (open for `d = 0`, closed for `d = 1`), so the register shows which way
it runs:

| `d` | `r >= 1000 - END_BAND` | `r <= END_BAND` | otherwise |
|---|---|---|---|
| 0 | register 1000 is open | register 0 is open | no end reached |
| 1 | register 1000 is closed | register 0 is closed | no end reached |

- The finding equals `open_at_1000`: the check passes; publish `homed`.
- The finding is the opposite: `home_failed`, "The gripper's position register runs the other way
  from the configuration (after homing {state} it reads {r}). Open and Close stay locked. Check
  the jaws by eye, then set end_effector.open_at_1000 in config.yaml." The server never flips the
  conversion by itself.
- No end reached: `home_failed`, "The gripper stopped at {r} per mille instead of an end of its
  travel. Remove anything between the jaws and home again."

The software check proves the register and the configuration agree. That the jaws are **visibly
open** after Home with `d = 0` is checked by eye in the Phase 4 robot test, before any grasp.

## 8. Move and force

`gripper_move` (guards G10, G11): `opening_permille` 0–1000, optional `force_percent` 20–100. Open
and Close are 1000 and 0.

1. If a force is given and differs from the last one read: verified write of register 257.
2. Verified write of register 259 with the converted opening. Publish `moved` (the command was
   accepted by the gripper; arrival is seen in `grasp`).

Position writes are at least `MOVE_MIN_INTERVAL_S` apart. A move that arrives sooner waits in a
single slot, where a newer one replaces it (latest wins), and is written when the interval has
passed. The route answers `202` in both cases.

`gripper_set_force` (guard G10): verified write of register 257. It takes effect at the next move.

Per `core.md` 7.3 no gripper command is accepted in `STREAMING`, `STOP_LATCHED`, `ERROR` or while
disconnected.

## 9. What never happens

- Stop, its escalation, `halt`, disable, the idle timer and shutdown send **no** gripper write. A
  gripper holding an object keeps holding it (`PLAN.md` section 4).
- Registers 768 (save to flash), 769 (direction) and 1026 (I/O mode) are never written; 256 is
  never written with 165. A test scans for it and the write function refuses it.
- A gripper request is never in flight for more than `MODBUS_REPLY_TIMEOUT_S`, so a `STOP` job
  waits at most that long behind one (`core.md` 4.4).

## 10. Payload

- Every `enable` sends `EnableRobot(<mass_kg>,<cx_mm>,<cy_mm>,<cz_mm>)` with
  `robots[].payload` (`PLAN.md` decision 25: 1.3 kg at (0, 0, 60) mm), whether or not an end
  effector is configured. The four numbers are in the confirmation text the operator accepts
  (`session.md` 7).
- The payload is the end effector alone. The mass of a held object is not added (decision; later
  work if drag mode or collision detection needs it).
- `PUT .../config/payload` validates against the model (`core.md` 2.1), saves `config.yaml` with a
  backup and takes effect at the next server start.
- When an enable succeeds, the feedback's `load_kg` and `center_*_mm` are compared with what was
  sent (0.01 kg, 0.1 mm). A difference publishes a warning `notice` (`code` `payload_mismatch`)
  and changes nothing else: whether those fields follow `EnableRobot` is not verified (Phase 2
  records it).

## 11. Drag mode

`PLAN.md` decision 20. Commands `drag_start` and `drag_stop` (`core.md` 7.3, 7.4); the dashboard
allow-list holds `StartDrag` and `StopDrag` only when `drag` is granted.

**Start.** Allowed in `ENABLED_IDLE` only, with a `drag_start` confirmation, the arm at rest and no
stream (guard G3). `StartDrag()` is sent, `drag_ours` becomes true, and the operation succeeds when
feedback shows `drag_status == 1` within 3 s; otherwise it fails and `drag_ours` is false again.
The motion loop cannot send while the arm is in drag mode: the readiness gate fails on the mode.

**Stop.** `StopDrag()`; succeeds when `drag_status == 0` within 3 s; `drag_ours` false. Nothing
needs re-anchoring, because no commanded position exists outside a stream (`motion.md` 8.3): the
next motion starts from wherever the hand left the arm.

**While in drag mode** three rules apply. Each ends drag mode by the server's own action and
publishes a `notice` saying why.

| Rule | Condition | Action |
|---|---|---|
| speed | the tool's speed, from two fresh views 40 ms apart (`motion.md` 9.4), is above `DRAG_SPEED_LIMIT_FACTOR` x the tool cap on two consecutive evaluations | `stop` with cause `drag_speed` (latch; `StopDrag()` as a `STOP` job; the sequence is armed) |
| limit margin | joint limits are configured and a joint has moved to or beyond a soft limit (`motion.md` 8.1), having been inside it when drag mode started or since | `drag_stop` (no latch): "Drag mode was turned off because J{n} reached its limit margin. Jog it back inward." |
| nobody in control | the control lock becomes free while drag mode of ours is on (its holder's grace period ran out, or it was released): the session layer submits the command. As a backstop the supervisor does the same when the attendance clock (`session.md` 4) has not been touched for `DRAG_UNATTENDED_S`, which also covers a stalled web layer | `drag_stop` with origin `server` (no latch): "Drag mode was turned off because no browser tab holds control." |

- The limit-margin rule exists because a joint dragged onto the controller's own limit raises an
  alarm that returns on every enable and needs DobotStudio Pro to recover (`PLAN.md` section 3).
  After it, jogging inward is allowed by the limit rule; jogging outward is not.
- The nobody-in-control rule (decision) keeps an unattended arm from staying compliant: drag mode
  is never left on with no operator, and the idle timer, which may not disable from drag
  (`PLAN.md` item 20), can then do its work.
- Take Over leaves drag mode on and passes it to the new holder (`session.md` 5).
- Stop in drag mode: latch, `StopDrag()`, armed sequence (`motion.md` 12).
- An alarm in drag mode is an ordinary alarm: `ERROR`, session reset, `drag_ours` false. `StopDrag`
  does not work in the error state (vendor); the arm is left to Clear Errors.
- Shutdown leaves drag mode before disabling (`session.md` 10.1, step 3).
- Drag mode started by something else is `EXTERNAL_CONTROL` (`core.md` 6.2, 7.2).
- Points may be saved in drag mode once the arm is at rest (guard G9). The orientation verifier
  (`motion.md` 15) keeps running, and hand-guided poses are a quick way to give it varied poses.

**Drift.** The payload's centre of mass is an estimate, so the first robot test checks that the
arm holds still when let go. Pass mark (*provisional*): with drag mode on and hands off for 10 s,
taken from a telemetry recording, the tool position moves by at most 2 mm and no joint by more than
0.2 deg.
