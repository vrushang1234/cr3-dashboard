# The gripper and drag mode

Covers the DH Robotics AG-105-145 driver (`dh_ag145`) over the controller's Modbus commands, the
payload sent on enable, and drag mode. All of it is Phase 4 (M6). It builds on `protocol.md` 4.3,
4.4 and 10 (commands and registers), `core.md` 3.3, 4.4 and 7 (driver interface, job priorities,
commands), `session.md` 5, 7, 9 and 10 (lock, confirmations, the unattended robot, shutdown) and
`api.md` (routes and models). Signatures, file ownership and tests are in
`docs/tasks/M6-phase4-points-gripper.md`.

This document was revised after Phase 3 was built (T6.0b). It agrees with the product at commit
1fab81e and with the rulings of `docs/tasks/BOARD.md` up to 117.

Every number is a **decision** unless tagged; *provisional* ones are settled by the Phase 4 robot
test. Nothing here is a safety function: the physical E-stop is the safety device.

Contents: 1 structure · 2 parameters · 3 Connect gripper and the Modbus master · 4 exchanges and failures ·
5 polling and state · 6 verified writes · 7 home and the direction check · 8 move and force ·
9 what never happens, and what a Stop does to the gripper · 10 payload and reach · 11 drag mode

## 1. Structure

| Module | Holds |
|---|---|
| `backend/robot/wire.py`, `dashboard.py` | builders and parsers of `StartDrag`, `StopDrag` and the four Modbus commands; the allow-list sets `DRAG_COMMANDS` and `MODBUS_COMMANDS` |
| `backend/robot/dh_ag145.py` | register addresses, the read and write allow-lists, value ranges, the opening conversion, state decoding. Pure; no sockets |
| `backend/core/end_effector.py` | `EndEffectorManager` and its thread: master lifecycle, polling, home and move procedures, the `EndEffectorView`, the stored direction confirmation |
| `backend/core/drag.py` | `DragSupervisor`: the pure rules that end drag mode by the server's own action |
| `backend/core/drivers.py` | registers `dh_ag145` with `implemented = true` |

**One thread per robot with an end effector,** `cr3-ee-<id>`, runs the manager. It is an ordinary
thread, not a control thread (`core.md` 1), like the planning thread: it may wait and it writes
one small file (section 7). It owns no socket. **Every Modbus exchange is one job of the dashboard
worker** (`core.md` 4.4): the manager hands the core one command, the core queues it, and the
manager waits for its outcome. Reads are `QUERY` jobs; writes, `ModbusCreate` and `ModbusClose`
are `COMMAND` jobs. The thread sleeps with `time.sleep` to absolute `perf_counter` deadlines, in
steps of at most `EE_WAKE_SLICE_S`, and looks at its mailbox after each step.

The Modbus commands are on the dashboard client's allow-list only when `gripper` is granted and an
end effector is configured; `StartDrag` and `StopDrag` only when `drag` is granted (`core.md` 3.1).
On a robot whose grant lacks them the client refuses the command before a byte is written.

## 2. Parameters

| Name | Value | Unit | Meaning |
|---|---:|---|---|
| `MODBUS_REPLY_TIMEOUT_S` | 1.0 | s | per exchange (`protocol.md` 3.6; built into the dashboard client) |
| `EE_EXCHANGE_WAIT_S` | 3.5 | s | the manager gives up on an exchange it has queued after this (1.0 s of its own, 2.0 s for a request in flight before it, 0.5 s spare); a job given up on is not sent |
| `EE_WAKE_SLICE_S` | 0.02 | s | longest single sleep of the manager's thread |
| `POLL_IDLE_S` | 0.5 | s | time from the end of one poll to the start of the next |
| `POLL_ACTIVE_S` | 0.1 | s | the same while homing, while `grasp` is `moving`, and for 5 s after any write |
| `FAILURES_TO_DOWN` | 3 | — | consecutive rejected exchanges that mark the gripper `failed` |
| `CONNECT_TIMEOUT_S` | 10.0 | s | a Connect that has not ended in `ok` or `failed` by then ends as `failed`, reason `connect_timeout` |
| `HOME_START_TIMEOUT_S` | 1.5 | s | *provisional*; register 256 must read 1 within this after the write |
| `HOME_TIMEOUT_S` | 15.0 | s | *provisional*; homing must finish within this (vendor: a full stroke takes 0.7 s) |
| `END_BAND_PERMILLE` | 50 | per mille | "at an end of travel" means within this of 0 or 1000 |
| `MOVE_MIN_INTERVAL_S` | 0.25 | s | least time between two position writes (four a second, `PLAN.md` item 24) |
| `DRAG_SPEED_LIMIT_FACTOR` | 1.20 | — | drag mode is ended when the tool moves faster than this times the tool cap |
| `DRAG_SPEED_SPAN_MS` | 40 | ms | least controller time between the two views of one speed evaluation |
| `DRAG_UNATTENDED_S` | 10.0 | s | drag mode is ended when the web layer has not reported a connected browser for this long |
| `DRAG_STOP_BUDGET_S` | 0.5 | s | at shutdown: the wait for `drag_status == 0` after `StopDrag()` (`session.md` 10.1) |

Config key added by M6 (optional, so existing files stay valid):
`robots[].end_effector.open_at_1000` (bool, default `true`): whether register value 1000 is the
fully open end. `robots[].end_effector.reach_mm` is defined in `motion.md` 2.

## 3. Connect gripper and the Modbus master

The controller keeps at most five masters. A master is released only by `ModbusClose`, so one that
its maker never closed stays allocated, and a crashed client leaks one of five (vendor: the guide
describes no automatic release; `PLAN.md` item 23). Whether a master survives the dashboard
connection that made it is *assumed* (the guide ties it to nothing) and recorded by the Phase 4
robot test.

**The dashboard never creates the master by itself** (BOARD.md ruling 117(a)). `ModbusCreate`
changes the controller's state, and the dashboard changes the robot only when the operator asks.
Until **Connect gripper** has been pressed in this server run, no Modbus command of any kind is
sent to the robot, `comms` is `not_connected`, and the panel says so.

**`gripper_connect`** (`POST .../end-effector/connect`; `core.md` 7.3):

| | |
|---|---|
| Who | the tab that holds the control lock; capability `gripper` (`phase_locked` without it) |
| States | `DISABLED` and `ENABLED_UNCLAIMED` only; anywhere else `state_refused`. Decision: what the controller does when the gripper does not answer is not documented, and an exchange that times out costs the dashboard link (section 4); in these two states that costs no enabled session |
| Guards | an end effector is configured (`no_end_effector`); refused `state_refused` while the Stop latch is set; `busy` while an operation is pending, or while a connect or a home is already in progress |
| Already connected (`comms` is `ok`) | accepted; nothing is sent |
| Needs no confirmation | it moves nothing |
| At acceptance | `connecting` becomes true; the `end_effector` event `connecting`; the open procedure below runs on the manager's thread |
| Ends | `comms` `ok` (event `comms_restored`, "The gripper is connected."), or `failed` with the reason of the step that failed (event `comms_failed`). `connecting` is then false |
| Time limit | `CONNECT_TIMEOUT_S` from acceptance: if the procedure has not ended (its exchanges could not start, section 4), it ends as `failed` with reason `connect_timeout`, and a master it had created is closed |
| The dashboard link is lost during it | the procedure ends as a lost link ends a connection (the table below): `not_connected`, reason `link_lost`, an index already returned is remembered as stale, and nothing is sent after the reconnect. A loss caused by an exchange of the procedure itself that timed out is that exchange's failure instead: `failed`, reason `timeout` (section 4) |
| Refused while | the server is shutting down (`503 shutting_down`, `api.md` 2) |

It is not an operation of `core.md` 7.4 (those are confirmed from the feedback stream); its
progress is in `EndEffectorState` (`comms`, `connecting`, `reason`) and in the `end_effector`
events. The **open procedure**, one exchange per step:

| Step | Exchange | On failure |
|---:|---|---|
| 1 | for every index this server run remembers as stale: `ModbusClose(<index>)` | ignored |
| 2 | `ModbusCreate(127.0.0.1,60000,<slave_id>,1)`; the reply's one integer, 0 to 4, is the index | rejected: step 3. Any other value: a rejected exchange |
| 3 | cleanup, once per procedure: `ModbusClose(0)` to `ModbusClose(4)`, outcomes ignored; then step 2 again | rejected again: the gripper is `failed`, reason `no_master` |
| 4 | `GetHoldRegs(<index>,512,3,U16)` | `ModbusClose(<index>)`; `failed`, reason `no_answer` |
| 5 | `GetHoldRegs(<index>,257,1,U16)` (force), `GetHoldRegs(<index>,259,1,U16)` (reference position), `GetHoldRegs(<index>,769,1,U16)` (initialisation direction) | as step 4 |

After step 5 `comms` is `ok`. Step 3 closes masters this server did not make; that is intended,
because nothing else may be controlling the robot (`CLAUDE.md` rule 2).

**How long "connected" lasts.** Once `comms` is `ok` the manager polls by itself (reads only,
section 5) and the master is reused, until one of these:

| Event | Result | To use the gripper again |
|---|---|---|
| a session reset with the dashboard link still up (an alarm, a disable, external control, a lost feedback link) | nothing: the master and `comms` are kept (decision 4, confirmed by ruling 117(a); closing and creating a master at every Disable would be needless commands) | nothing to do |
| the dashboard link is lost | `comms` `not_connected`, reason `link_lost`, event `disconnected`; the index is remembered as stale. Nothing is sent after the reconnect | press Connect gripper; its step 1 closes the stale index first, so reconnects do not leak masters |
| fresh feedback shows the arm powered off or powering on (`robot_mode` 3 or 1) | the master is released (`ModbusClose`, the server's own master); `comms` `not_connected`, reason `powered_off`, event `disconnected` | press Connect gripper once the arm is powered |
| a failure of section 4 (`rejected`, `timeout`, `write_not_verified`) | `comms` `failed`; the master is closed if the link is up, and remembered as stale. **Nothing is tried again by the server** | press Connect gripper |
| the server shuts down | step 5 of `session.md` 10.1: `ModbusClose` | — |
| the server is started again | `comms` `not_connected`; no Modbus command is sent | press Connect gripper |

A release that cannot be sent (the link is down at that moment, as it may be right after
`DisableRobot()`, `protocol.md` 4.2), and the master of a server that was killed, stay allocated in
the controller. A later server run does not know their indices; the cleanup of step 3 frees them
once all five are taken. The Phase 4 robot test writes down the index returned after a restart.

## 4. Exchanges and failures

**When an exchange may start.** The manager starts no Modbus exchange while any of these holds
(decision):

| Condition | Why |
|---|---|
| a stream of ours is active (`control.motion` is set) | an exchange occupies the one dashboard connection for up to `MODBUS_REPLY_TIMEOUT_S`; a Stop command would wait behind it, and an exchange that times out costs the dashboard link, which ends the stream with the fault `dashboard_down`. A gripper cable flexes exactly while the arm moves |
| a Stop sequence is in progress (latched, not `at_rest`) | the same connection carries the Stop commands |
| the dashboard link is down, or the server is shutting down (except the release) | nothing can be sent |

Polling resumes by itself when the condition ends. An exchange already in flight when a motion is
admitted, or when Stop is pressed, is not cut short. A write is additionally never started while
the Stop latch is set (section 9).

**What a slow exchange may cost.** One request is outstanding per connection (`core.md` 4.4), so
the bounds are:

| Case | Bound |
|---|---|
| a `STOP` job behind a Modbus exchange in flight, without `reserve_stop_connection` | at most `MODBUS_REPLY_TIMEOUT_S` (1.0 s); the same kind of wait as behind any other request (2.0 s) |
| the same, with `reserve_stop_connection` | none on this PC: `STOP` jobs use the second connection. Whether the controller answers that connection while a Modbus exchange is in flight on the first is not known (Phase 4 records the exchange times; it is not provoked) |
| an operator command behind a poll | one exchange; `COMMAND` jobs go ahead of `QUERY` jobs |
| an exchange that times out | the transport closes the dashboard connection (M1), so the dashboard link drops and the session is reset as for any link loss: Enable is needed again. No stream can be running (above); drag mode of ours is ended by the server after the reconnect (section 11) |

The share of the connection that polling takes is bounded by measuring `POLL_*_S` from the end of
one poll to the start of the next. The Phase 4 robot test reads the exchange times of the Modbus
commands from the diagnostics (pass mark, *provisional*: median at most 50 ms, none above 200 ms).

**Outcomes.** One exchange ends in one of five ways:

| Outcome | Class | Effect |
|---|---|---|
| ErrorID 0 with the expected number of integer values, each in its register's range | success | the failure count returns to 0 |
| any other ErrorID; a wrong number of values; a value outside its register's range | rejected | counted; at `FAILURES_TO_DOWN` in a row the gripper is `failed` (reason `rejected`) and the master is closed and remembered as stale. During the open procedure a rejection ends the procedure at once as its table says |
| no reply within `MODBUS_REPLY_TIMEOUT_S` | timeout | the dashboard link drops (above); the gripper is `failed` (reason `timeout`) |
| the connection closed, or a malformed reply, during this exchange | timeout | the same |
| never written: the link was already down, the queue was full, the wait of `EE_EXCHANGE_WAIT_S` ran out, or the exchange may not start (above) | unsent | not a failure of the gripper; nothing is counted; tried again when it may |

**After any failure the server tries nothing again by itself** (ruling 117(a)): the operator
presses Connect gripper. What the controller does when the gripper does not answer is not
documented: if it takes longer than 1 s to say so, the attempt costs the dashboard connection.
Connect is therefore accepted only in `DISABLED` and `ENABLED_UNCLAIMED` (section 3), so an attempt
never costs an enabled session; a timeout during the polls of an enabled session costs it once.

`comms` in `EndEffectorState`: `not_connected` (Connect gripper has not been pressed in this
server run, or the connection was lost, section 3), `ok`, `failed`. Guard G10's "last transaction
succeeded" means `comms == ok`. Changes publish the `end_effector` events `connecting`,
`comms_restored`, `comms_failed` and `disconnected`. A gripper failure latches nothing on the arm
and changes no robot state; it only refuses gripper commands (`end_effector_down`) until Connect
gripper has made `comms` `ok` again.

| `reason` | With `comms` | Message of the event |
|---|---|---|
| `no_master` | `failed` | "The robot could not open a connection to the gripper (all its Modbus connections are in use). Press Connect gripper to try again." |
| `no_answer` | `failed` | "The gripper does not answer. Check its cable and that the arm is powered, then press Connect gripper." |
| `rejected` | `failed` | "The gripper answered with an error instead of a value. Check its cable and that the arm is powered, then press Connect gripper." (BOARD.md ruling 131(d): an error answer is not silence) |
| `timeout` | `failed` | "The robot did not answer a gripper request in time, and the dashboard reconnected to the robot. Check the gripper's cable. Connect gripper can be pressed again while the arm is disabled or not yet enabled by this dashboard." |
| `write_not_verified` | `failed` | "The gripper did not accept a setting (register {addr}: wrote {v}, read {r}). Press Connect gripper to try again." |
| `connect_timeout` | `failed` | "The gripper was not connected within {n} seconds. Press Connect gripper again." |
| `link_lost` | `not_connected` | "The connection to the robot was interrupted, so the gripper is no longer connected. Press Connect gripper." |
| `powered_off` | `not_connected` | "The arm was powered off, so the gripper is no longer connected. Press Connect gripper when the arm is powered." |

Before the first Connect of a server run `reason` is null and the panel reads "The gripper is not
connected. Nothing is sent to it until Connect gripper is pressed." 

## 5. Polling and state

While `comms` is `ok` and exchanges may start, the manager makes one poll,
`GetHoldRegs(<index>,512,3,U16)`, then waits `POLL_IDLE_S` or `POLL_ACTIVE_S`. Polls go on in every
robot state in which the arm is powered and the links are up, including `ERROR`, and in
`STOP_LATCHED` once the sequence is at rest: they only read. They begin only after a Connect
(section 3).

| Register | Value | `EndEffectorState` |
|---|---|---|
| 512 | 0, 1 | initialised; see `homed` below |
| 513 | 0, 1, 2, 3 | `grasp`: `moving`, `at_target`, `holding`, `dropped` |
| 514 | 0–1000 | `opening_permille`, through the conversion |
| 259 (after each write) | 0–1000 | `target_permille`, through the conversion |
| 257 (after each write) | 20–100 | `force_percent` |

`age_ms` is the time since the last successful poll, computed when the API message is built from
the view's `t_poll_ns`. While a stream is active it grows, and the page says that the gripper is
not read while the arm moves. A change of `grasp` to `holding` publishes `object_caught`; from
`holding` to `dropped`, `object_dropped`. Vendor: state 3 is kept by the gripper until its next
command, so a drop during a motion is reported when polling resumes.

**The conversion lives in one function** (`PLAN.md` item 24):

```
register = opening_permille           if open_at_1000 else 1000 - opening_permille
opening_permille = register           if open_at_1000 else 1000 - register
```

The API always means 0 closed and 1000 open. Nothing else in the code knows which way the register
runs.

**`homed`** is true when register 512 reads 1 **and** the direction has been confirmed for this
gripper (BOARD.md, rulings on M4-M6). The confirmation is the result of a passed direction check
(section 7), stored in `data/state/end-effector/<robot_id>.json` (a simulated robot:
`data/state/end-effector/sim/<robot_id>.json`), written atomically (`core.md` 9):

```json
{"format_version": 1, "robot_id": "cr3", "host": "192.168.5.11", "driver": "dh_ag145",
 "slave_id": 1, "open_at_1000": true, "register_after_home": 1000,
 "confirmed_utc": "2026-11-24T17:05:00Z", "server_version": "0.1.0"}
```

It counts only if `robot_id`, `host`, `driver`, `slave_id` and `open_at_1000` all equal the
configuration's; a file that cannot be read, or has a higher `format_version`, counts as no
confirmation (fail closed) and is replaced at the next passed check. So a server restart does not
force a new Home and does not release a held object, a changed `open_at_1000` does force one, and
a gripper that lost power (register 512 reads 0) shows "not homed" until the operator homes it.

## 6. Verified writes

The driver reads only registers 256, 257, 259, 512 to 514 and 769, and writes only three. One
function refuses anything else with `ValueError` before a job exists:

| Register | Allowed values | Read back as |
|---|---|---|
| 256 initialise | 1 only | section 7 |
| 257 force | 20–100 | the same value from `GetHoldRegs(<index>,257,1,U16)` |
| 259 position | 0–1000 | the same value from `GetHoldRegs(<index>,259,1,U16)` |

**Where the rule comes from.** The write list is an allow-list, a decision of this project; the
maker's manual forbids none of these writes. The registers left out, and why:

| Not written | Vendor says | Why it is left out |
|---|---|---|
| 256 with 165 (`0xA5`) | "fully initialize the gripper (find the minimal and maximum position)" | the jaws would travel to both ends, so they would close fully on whatever is between them; initialising in the configured direction is enough |
| 768 save parameters | "The Saving process will take 1-2 seconds, and the gripper won't response to other command during this process" | `PLAN.md` item 24; nothing this project sets needs saving, and two seconds of silence would cost the dashboard link |
| 769 initialisation direction, 770 to 773 (slave address, baud rate, stop bits, parity) | configuration registers | they change how the gripper homes or how it is reached; set once with the maker's software |
| 1024 (test I/O), 1026 (I/O mode switch), 1029 to 1040 (I/O parameters) | I/O mode; "I/O has priority" | this project controls the gripper over Modbus only |

A write is `SetHoldRegs(<index>,<addr>,1,{<value>},U16)` as one `COMMAND` job, followed by its
read-back as the next exchange. A read-back that differs marks the gripper `failed` (reason
`write_not_verified`), as if `FAILURES_TO_DOWN` had been reached. A write is never repeated by the
server; the operator repeats the action.

## 7. Home and the direction check

`gripper_home` (`POST .../end-effector/home`; guards G10 and G3: a `gripper_home` confirmation, arm
at rest, no stream). While a home or a Connect is in progress every `gripper_*` command is refused
`busy` (during a Connect `comms` is not `ok`, so G10 refuses the others first; during a home the
answer is `busy` and never `not_homed`: the core checks for a home in progress before guard G11,
BOARD.md ruling 125(c)).

| Step | Action | Failure (`home_failed`, `reason`, text) |
|---:|---|---|
| 1 | the initialisation direction read at the open procedure must be 0 (open) | `direction_not_open`: "The gripper is set to home by closing (its register 769 reads {d}). The dashboard homes only a gripper that opens to find its end. Change that setting with the maker's software." |
| 2 | write register 256 = 1; publish `homing`; read register 256 at once, then registers 256 and 512 to 514 every `POLL_ACTIVE_S` | a rejected write: `rejected`, "The gripper refused the homing command." |
| 3 | register 256 reads 1 at least once within `HOME_START_TIMEOUT_S` of the write | `not_started`: "The gripper did not start homing." |
| 4 | register 256 reads 0 and register 512 reads 1 within `HOME_TIMEOUT_S` of the write | `timeout`: "Homing did not finish in {n} seconds." |
| 5 | **direction check:** the register position `r` (514) must be at the end the configuration calls open | below |

If `comms` turns `failed` while a home is in progress, the home ends as `home_failed` with reason
`comms` ("The gripper stopped answering while it was homing."). A Stop latched during a home sends
nothing to the gripper; the home is followed to its end by reads once the sequence is at rest
(section 9), and its time limit of step 4 does not run while exchanges may not start.

Step 1 is a decision: homing by closing drives the jaws shut on whatever is between them, and the
maker's default is 0. Step 3 guards against a write that changed nothing; if the real gripper
finishes faster than one poll can see, the Phase 4 robot test will show it and the step is revised
(*provisional*).

The manual says that with direction 0 the jaws "open and find the maximum position" (vendor), which
implies 1000 is fully open but does not say it outright (`protocol.md` 10). After homing the jaws
are at the open end, so the register shows which way it runs:

| `r` | Finding | Result |
|---|---|---|
| `r >= 1000 - END_BAND_PERMILLE` | register 1000 is open | passes if `open_at_1000` is true |
| `r <= END_BAND_PERMILLE` | register 0 is open | passes if `open_at_1000` is false |
| otherwise | no end reached | `no_end`: "The gripper stopped at {r} per mille instead of an end of its travel. Remove anything between the jaws and home again." |

- The finding equals the configuration: the confirmation is stored (section 5); publish `homed`.
- The finding is the opposite: `direction_mismatch`, "The gripper's position register runs the
  other way from the configuration (after homing open it reads {r}). Open and Close stay locked.
  Check the jaws by eye, then set end_effector.open_at_1000 in config.yaml." The stored
  confirmation, if any, is removed. The server never flips the conversion by itself.

The software check proves the register and the configuration agree. That the jaws are **visibly
open** after Home is checked by eye in the Phase 4 robot test, before any grasp.

## 8. Move and force

`gripper_move` (guards G10, G11): `opening_permille` 0–1000, optional `force_percent` 20–100. Open
and Close are 1000 and 0.

1. If a force is given and differs from the last one read: verified write of register 257.
2. Verified write of register 259 with the converted opening. Publish `moved` (the gripper took
   the command; arrival is seen in `grasp`).

Position writes are at least `MOVE_MIN_INTERVAL_S` apart. A move that arrives sooner waits in a
single slot, where a newer one replaces it (latest wins), and is written when the interval has
passed. The route answers `202` in both cases.

`gripper_set_force` (guard G10): verified write of register 257. It takes effect at the next move.
Written with the value already set, it moves nothing: the Phase 4 robot test uses it as the first
Modbus write this robot receives from the dashboard (the first Modbus command of all is Connect
gripper's `ModbusCreate`).

Per `core.md` 7.3 no gripper command is accepted in `STREAMING`, `STOP_LATCHED`, `ERROR`,
`EXTERNAL_CONTROL`, while powered off or while disconnected.

## 9. What never happens, and what a Stop does to the gripper

- **Stop, its escalation, `halt`, disable, the idle timer and shutdown send no gripper write.** A
  gripper holding an object keeps holding it (`PLAN.md` section 4). Confirmed against the maker's
  manual: the only way to stop the jaws by command is to write a new reference position, and
  writing the present position to a gripper that has stopped on an object would take away the
  reference that keeps the grip, so it could drop the object; it would also put a second exchange
  on the connection that carries the Stop commands.
- **Jaws that are moving when Stop is pressed finish their stroke** (vendor: at most 0.7 s for the
  whole travel, at the force set). The software cannot stop them; the physical E-stop cuts the
  arm's power.
- **At a Stop latch the manager discards its waiting move** (the slot of section 8) and starts no
  write while the latch is set. A home whose write has gone out is followed to its end by reads
  once the sequence is at rest.
- Only registers 256 (with 1), 257 and 259 are ever written (section 6). A test scans for any
  other, and the write function refuses it.
- A gripper request is never in flight for more than `MODBUS_REPLY_TIMEOUT_S`, and none is started
  during a stream or a Stop sequence (section 4).
- `ModbusClose` at shutdown releases the controller's master; it is not a gripper write and does
  not change the grip.

## 10. Payload and reach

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
  and changes nothing else (built in M4).
- **A motion calibration is bound to the payload and the tool reach it was measured with**
  (BOARD.md rulings 94 and 117(c); `motion.md` 16). Every motion record carries both, the
  calibration document records those of its records, `characterise apply` refuses a document whose
  payload or reach differs from the configuration's, and the loader treats such a file as
  unusable: the provisional values and an `error` notice. So when the payload or `reach_mm` is
  changed for Phase 4 (for example a measured centre of mass, to cure drift in drag mode), the
  server says at its next start that the calibration no longer applies, and the characterisation
  run of Phase 3 is repeated with the new values.
- The maker's manual gives the AG-145 a weight of 1.2 kg (vendor); the 1.3 kg of decision 25 is
  the user's figure for the AG-105-145. The Phase 4 checklist notes which is right for this
  gripper; the value stays editable.

## 11. Drag mode

`PLAN.md` decision 20. Commands `drag_start` and `drag_stop` (`core.md` 7.3, 7.4). In drag mode a
person moves the arm by hand; the dashboard commands no motion.

**What is known about the controller** (vendor): `StartDrag()` and `StopDrag()` are immediate
commands that are refused in the error state; robot mode 6 is drag mode; the feedback has a
`drag_status` byte. **What is assumed until the first drag check has recorded it:** `StartDrag()`
needs an enabled arm; in drag mode `robot_mode` reads 6, `drag_status` reads 1 and `enable_status`
stays 1, also while the hand moves the arm; `StopDrag()` returns the arm to mode 5 holding where it
is; the speed ratio and the queue flag do not change. Every rule below ends in a stopped arm and a
plain message if an assumption is wrong.

### 11.1 Start and stop

**Start.** Allowed in `ENABLED_IDLE` only, with a `drag_start` confirmation, the arm at rest and no
stream (guard G3), the joint limits configured (`limits_not_configured`), and every joint inside
its soft range (`at_limit`, naming the joint: "Joint {n} is outside its limit margin. Jog it inward
before turning on drag mode."). `StartDrag()` is sent and `drag_ours` becomes true. The operation
succeeds when the command was answered with ErrorID 0 and fresh feedback shows `drag_status == 1`
within 3 s. If it fails, `drag_ours` becomes false, unless the newest feedback shows
`drag_status == 1` (the command took effect and only its reply was lost): then drag mode stays ours
and rule 4 below ends it.

**The state is `DRAG`** while `drag_ours` is true and feedback shows `robot_mode == 6` or
`drag_status == 1` (`core.md` 7.2, D10). **No `ServoJ` can be sent in drag mode:** `jog_start` and
`run_plan` are refused by the table, and the readiness gate fails on the mode and, independently,
on `drag_status` (`motion.md` 7, R10).

**Stop.** `drag_stop`, allowed in `DRAG` only: `StopDrag()`; succeeds when the command was answered
and fresh feedback shows `drag_status == 0` within 3 s. Nothing needs re-anchoring, because no
commanded position exists outside a stream (`motion.md` 8.3): the next motion starts from wherever
the hand left the arm.

**`drag_ours` becomes false** when fresh feedback shows `drag_status == 0` after drag mode had been
seen on, or when an alarm is present. A session reset does not clear it (this changes `core.md`
7.5 as first written): drag mode that this server started stays this server's to end.

**A `drag_stop` that fails** (not answered, rejected, or `drag_status` still 1 after 3 s) leaves a
compliant arm that the dashboard asked to hold. Stop is latched with cause `drag_stop_failed`,
starting at the planned-stop rung (below), whoever asked for the `drag_stop`. If Stop is already
latched (a pending `drag_stop` fails with `stopped` when Stop is pressed), nothing changes and the
first cause is kept: that Stop has already sent `StopDrag()`.

### 11.2 Whose motion it is

The arm's motion in drag mode is the operator's hand, never "external control" (the principle of
BOARD.md rulings 59 and 68):

- While `drag_ours` is true the external-control detector is given no observation of motion, mode
  7, `enable_status` or the speed ratio; its rows for modes 2, 8 and 11 (ruling 7) still apply.
- **After drag mode of ours has ended** (fresh feedback first shows `drag_status == 0`), the same
  settle window as after a stream of ours opens (`core.md` 6.2, window (b)): it lasts until the arm
  is at rest by measurement and the mode no longer reads 7, or until the calibrated
  `SETTLE_TIMEOUT_S`. If the arm is then still moving by measurement, that is the fault
  `not_settled`, a fault latch, as after a stream.
- The plans made before drag mode are bound to the arm's position (`session.md` 7): a `motion_start`
  for one is refused `plan_void` (`arm_moved`) unless every joint is back within 0.1 deg. Nothing
  else voids them.

### 11.3 Rules that end drag mode by the server's own action

Evaluated every supervisor cycle by `DragSupervisor` while drag mode of ours is on and no
`drag_stop` is pending. Each publishes a `notice` saying why.

| # | Rule | Condition | Action | Notice (`code`, text) |
|---:|---|---|---|---|
| 1 | speed | the tool's speed, from two fresh views at least `DRAG_SPEED_SPAN_MS` apart on the controller's clock (`motion.md` 9.4), is above `DRAG_SPEED_LIMIT_FACTOR` x the tool cap on two consecutive evaluations | Stop latched with cause `drag_speed`, at the planned-stop rung | the `stop` event: "Stop latched: the arm was moved by hand faster than {v} mm/s (drag_speed)." |
| 2 | limit margin | a joint is at or beyond a soft limit (`motion.md` 8.1) on fresh feedback | `drag_stop`, origin `server`, no latch | `drag_ended_limit`: "Drag mode was turned off because J{n} reached its limit margin. Jog it back inward." |
| 3 | nobody in control | the control lock of the robot becomes free while drag mode of ours is on (the web layer submits the command, `session.md` 5); as a backstop, the attendance clock (`session.md` 4) has not been touched for `DRAG_UNATTENDED_S` | `drag_stop`, origin `server`, no latch | `drag_ended_unattended`: "Drag mode was turned off because no browser tab holds control." |
| 4 | session reset | `session_enabled` is false while drag mode of ours is on and both links are up (a link dropped and returned, or the start's reply was lost) | `drag_stop`, origin `server`, no latch | `drag_ended_session`: "Drag mode was turned off because the connection to the robot was interrupted. Press Enable before moving the arm." |

- A `drag_stop` of rules 2 to 4 that is refused `busy` is submitted again in the next cycle while
  its condition holds. One that fails latches `drag_stop_failed` (11.1).
- The limit-margin rule exists because a joint dragged onto the controller's own limit raises an
  alarm that returns on every enable and needs DobotStudio Pro to recover (`PLAN.md` section 3).
  After it, jogging inward is allowed by the limit rule (`PLAN.md` item 13); jogging outward and
  starting drag mode again are not, until the joint is inside its soft range.
- The nobody-in-control rule keeps an unattended arm from staying compliant, and lets the idle
  timer, which may not disable from drag (`PLAN.md` item 20), do its work afterwards.

### 11.4 Stop, faults, link loss, exit

| Event while drag mode is on | What the server does |
|---|---|
| **Stop is pressed** | the latch (cause `operator`); `StopDrag()` at once as a `STOP` job (on the reserved connection when it is up and free); the sequence is armed. For the Stop sequence an arm whose `drag_status` still reads 1 is never "motionless", so the sequence reaches `at_rest` only when drag mode is off and the arm is at rest. Otherwise it escalates on the ordinary schedule: `ResetRobot()` after `STOP_PLANNED_TIMEOUT_S`, `DisableRobot()` after `STOP_RESET_TIMEOUT_S` more, then the E-stop instruction (`motion.md` 12). A `StopDrag()` that is never answered is not written again; with the reserved connection the two later commands are still written on time, and with one connection `ResetRobot()` is written about 2.2 s after the latch instead of 1.5 s and `DisableRobot()` on time (`motion.md` 12, BOARD.md ruling 127). `clear_stop` is refused `stop_in_progress` until `at_rest`, and while a Stop command is still waiting for its reply |
| **Stop is pressed and the arm is in drag mode that is not ours** (`drag_started_elsewhere`: the server was killed and started again, or an alarm was cleared with drag mode still on) | the same: `StopDrag()` is sent whenever the newest feedback shows `drag_status == 1` and `drag` is granted. This is the way out of that state from the dashboard; its message says "Press Stop to turn drag mode off." Without `drag` in the grant nothing is sent (the phase lock) |
| **the speed rule, or a failed `drag_stop`** | Stop latched with cause `drag_speed` or `drag_stop_failed`. These two latches start at the planned-stop rung like the operator's Stop, not at the reset rung: there is no stream and no `ServoJ` target to clear, and the first thing to send is `StopDrag()` |
| **a fault latch** (none is expected in drag mode: there is no stream; the row covers `internal` and whatever a later change adds) | `StopDrag()`, then the fault latch's `ResetRobot()`, in that order: the reset is written when the `StopDrag()` has been answered, or on the other connection `STOP_ORDER_WAIT_S` (0.1 s) after it if it has not been answered by then; with one connection and no answer, after the reconnect, about 2.2 s later (`core.md` 4.4, BOARD.md ruling 127) |
| **an alarm, or the physical E-stop** | an ordinary alarm: `ERROR`, session reset, `drag_ours` false. No `StopDrag()` is sent: it does not work in the error state (vendor). The arm is left to Clear Errors. If feedback still shows drag mode afterwards, the state is `EXTERNAL_CONTROL` (`drag_started_elsewhere`) and Stop ends it (above) |
| **the dashboard or the feedback link drops** | session reset; `drag_ours` stays true; nothing can be sent or seen while the link is down, and the arm stays compliant in the operator's hand. When both links are up again the state is `DRAG` and rule 4 ends drag mode. The operator presses Enable |
| **Take Over** | **refused while drag mode is on**, ours or not, with `state_refused` and the words "drag mode is on: end it in the tab that has control, or press Stop" (BOARD.md ruling 117(b); `session.md` 5): a second tab must not take the arm out of the hands of the person guiding it. Stop stays available to every tab and ends drag mode. A holder that has gone away is covered by rule 3, after which Take Over is possible |
| **the idle timer** | never disables from `DRAG`; rule 3 ends drag mode first |
| **the server shuts down** | step 3 of `session.md` 10.1: `drag_stop` with origin `shutdown`, then the disable of step 4. If `drag_status` still reads 1 after `DRAG_STOP_BUDGET_S`, Stop is latched with cause `drag_stop_failed` and its sequence runs for as long as the shutdown budget lasts; the times for a `StopDrag()` that is never answered, with one connection and with two, are in `session.md` 10.1 (BOARD.md ruling 127) |
| **the server is killed, or the PC loses power** | nothing runs. The arm stays in drag mode, held by the controller, until someone acts (known limit, `PLAN.md` item 21). At the next start the state is `EXTERNAL_CONTROL` (`drag_started_elsewhere`) and Stop ends drag mode |

Drag mode started by something else is `EXTERNAL_CONTROL` (`core.md` 6.2, 7.2). Points may be saved
in drag mode once the arm is at rest (guard G9). The orientation verifier (`motion.md` 15) keeps
running, and hand-guided poses are a quick way to give it varied poses. Gripper commands are
allowed in drag mode.

### 11.5 Drift

The payload's centre of mass is an estimate, so the first robot test checks that the arm holds
still when let go. Pass mark (*provisional*): with drag mode on and hands off for 10 s, taken from a
telemetry recording by the `check_path` tool (`tools.md` 12), the tool position moves by at most
2 mm and no joint by more than 0.2 deg.
