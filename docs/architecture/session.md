# Session rules

Covers `backend/session/` and the server's start and exit behaviour: who may talk to the server,
which client may command a robot, how held controls stay alive, how confirmations and plans are
bound, what each phase unlocks, and what happens to an unattended robot.

Build milestones: **[M2]** sections 2, 3, 4, 8, and the M2 parts of 9 and 10. **[M4]** sections 5
and 7 (confirmations), and the rest of 9 and 10. **[M5]** sections 6 and 7 (plans). Everything is
specified now because the API contract (`api.md`) depends on it. Numbers marked *provisional* are
fixed by the milestone that builds them.

`backend/session` uses the standard library only and may import `backend/core`. Its objects are
used from the web layer's event loop only, unless a section says otherwise.

## 1. Order of checks

Every request passes these in order; the first failure answers it. Error codes are in `api.md` 2.

| # | Check | Section | Applies to |
|---:|---|---|---|
| 1 | `Host`, `Origin`, `Sec-Fetch-Site` | 2 | every HTTP request and WebSocket handshake |
| 2 | per-start token | 2 | every `/api/` route except `GET /api/v1/health`; every WebSocket `hello` |
| 3 | UI build id, if sent | `api.md` 9 | the same |
| 4 | the route and the robot id exist | | |
| 5 | the route is implemented in this build | `api.md` 3 | |
| 6 | control lock | 5 | routes and messages marked "lock" |
| 7 | confirmation or plan token | 7 | routes and messages that need one |
| 8 | admission by the core: capability, phase lock, state, guards | `core.md` 7.3 | every robot command |

Stop skips 6 to 8: it is accepted from any client that passes 1 to 3.

**The control lock is checked twice** (BOARD.md rulings 129(c) and 133(b)). Check 6 is made
before the request body is awaited, and a tab can lose control while its body is in flight
(shown: Connect gripper accepted from a tab that had lost the lock). Every changing route checks
the lock again after the body has been read and immediately before it submits, with no await
between that check and the submit; `motion_start` does the same after its last await. All
twenty-one routes that need the lock and `motion_start` do so: a route without a body reads it
too, to refuse one (`api.md` 1; BOARD.md ruling 189(a)).

**The phase lock is checked before the body is read** on the gripper routes and on the drag
routes (BOARD.md rulings 126(a) and 129(h)): in order, the robot, the control lock, the
capability's phase lock, the body, and then the confirmation (`gripper_home`, `drag_start`). A
robot whose grant lacks the capability is answered `phase_locked` whatever the body holds.

## 2. Browser-origin protection [M2]

Any web page open in the PC's browser can send requests to `localhost`. Four independent barriers:

**Host.** The `Host` header must be exactly `127.0.0.1:<port>` or `localhost:<port>` (compared
without regard to case), where `<port>` is the server's port. Otherwise `403 bad_host`. This stops
DNS rebinding.

**Origin.** If an `Origin` header is present it must be exactly `http://127.0.0.1:<port>` or
`http://localhost:<port>`; `null` is refused. If a `Sec-Fetch-Site` header is present it must be
`same-origin`, or `none` on a `GET`. Otherwise `403 bad_origin`. A request without either header
(a script, a test, a later SDK) passes this barrier and still needs the token.

**No cross-origin sharing.** The server never sends an `Access-Control-*` header. Every `OPTIONS`
request is answered `403 bad_origin`.

**Per-start token.** At each start the server draws `secrets.token_urlsafe(32)`. It exists only in
memory and is compared with `hmac.compare_digest`.

- The page receives it inside `index.html`: the build contains the literal text
  `__CR3_SESSION_TOKEN__` exactly once, in `<meta name="cr3-token" content="__CR3_SESSION_TOKEN__">`,
  and the server substitutes the token when it serves the file. A page from another origin cannot
  read that response.
- REST: header `X-CR3-Token`. Missing: `401 token_missing`. Wrong: `401 token_invalid`.
- WebSocket: the handshake passes the Host and Origin barriers, then the first client message must
  be `hello` carrying the token, within 2.0 s; otherwise the server closes with 4401 (`api.md` 6.1).
  A `hello` whose token is missing or not a string is closed with 4401 too, not as a malformed
  frame: the token is judged first (missing or `null`: `token_missing`; any other value that is
  not the token: `token_invalid`), then the message's form (4400), then the build id (4409).
  The token is never put in a URL.
- A tab left open across a server restart holds the old token; it is told to reload
  (`api.md` 9) and never retries a command by itself.

**Response headers** on every response: `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer`, `Cross-Origin-Resource-Policy: same-origin`,
`X-Frame-Options: DENY`. On `index.html` also `Cache-Control: no-store` and

```
Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline';
  img-src 'self' data: blob:; worker-src 'self' blob:;
  connect-src 'self' ws://127.0.0.1:<port> ws://localhost:<port>;
  frame-ancestors 'none'; base-uri 'none'; form-action 'none'
```

`frame-ancestors 'none'` and `X-Frame-Options` stop another page from framing the dashboard and
steering the operator's clicks. Files under `/assets/` have hashed names and are served with
`Cache-Control: public, max-age=31536000, immutable`; everything else static with `no-cache`.

**The page is served by one branch only.** `index.html` is sent with the token put in, the policy
above and `no-store`, for the paths `/` and `/index.html` and for no other spelling: a path with
more than one leading slash, or any other path that would reach the file through the static files,
is `404 not_found`, so the page never leaves the server without its headers (BOARD.md ruling
187(g)).

The barriers are pure functions of the request's method, path and headers (signatures in
`docs/tasks/M2-phase1-server.md`), applied by one middleware in `backend/api` that no route can
opt out of, and by both WebSocket endpoints before `accept`.

## 3. Single-instance locks [M2]

Two locks, both operating-system file locks on byte 0 of a lock file, taken without waiting and
held until the process ends (the system releases them even after a crash). The platform calls
(`msvcrt.locking`, `fcntl.flock`) live in `backend/core/platform_support.py`, the one module
allowed to use them.

| Lock | File | Taken by | Purpose |
|---|---|---|---|
| checkout lock | `<data dir>/state/server.lock` | every server process, simulated or not | one server per data directory; `update` and `setup` refuse while it is held |
| robot lock | `<user state dir>/cr3-dashboard/robot.lock` | every server that has at least one robot that is not simulated; and, while they run, the tools `reset_check` (`tools.md` 9), `characterise apply` (`motion.md` 16) and, since M7, `preflight` (below) | two servers on one machine cannot both connect to a robot (`PLAN.md` item 36), and no tool talks to the robot while a server on this machine holds it |

`<user state dir>` is `%LOCALAPPDATA%` on Windows, and `$XDG_STATE_HOME` or `~/.local/state`
elsewhere. The environment variable `CR3_ROBOT_LOCK_PATH`, if set, replaces the robot lock's path;
it exists for tests, and the server logs a warning when it is used.

A server that cannot take a lock exits with code 5 before opening any socket to a robot, with
"Another dashboard server is already running (process {pid}, port {port})." The pid and port come
from `<data dir>/state/server.json`, which the running server writes atomically after taking the
checkout lock and removes at exit:

```json
{"format_version": 1, "pid": 4242, "host": "127.0.0.1", "port": 8000, "sim": false,
 "server_version": "0.1.0", "instance_id": "b0c4...", "started_utc": "2026-11-17T18:15:00Z"}
```

`server.json` is information only; the file locks decide. It never contains the token.
Tools find out whether a server is running by trying to take the lock and releasing it at once.

**Preflight holds the robot lock** (M7, follow-up F1; `docs/tasks/M7-hardening.md` section 12.1;
`preflight.md` 1 and 2). Before it opens any socket, the preflight tool takes the robot lock, the way
`reset_check` does, and holds it until it has closed its last socket, on every way out. If the
lock is held it opens nothing and exits with code 5; a server started while preflight runs is
refused by the same lock. With `--host` on a loopback address (`127.0.0.0/8`, `localhost`,
`::1`) the lock is not taken: a fake robot is not the robot. Preflight does not take the checkout
lock: it changes nothing in the checkout, and it may be run from another clone.

**The lock is per machine.** It cannot see a server on the other machine. `CLAUDE.md` rule 2
(only one machine talks to the robot at a time) remains the operator's to keep, and the runbook
says so at Phase 0.

## 4. Clients [M2]

- A **client** is one browser tab (later: one script). It chooses a `client_id`, a UUID version 4
  kept in the tab's `sessionStorage`, and sends it in each WebSocket `hello` and in the header
  `X-CR3-Client` of every REST request. The server takes any id of 1 to 64 characters out of
  ASCII letters, digits, `-` and `_`; another is refused (`422 invalid_request` for the header, 4400 for
  a `hello`), BOARD.md ruling 187(h). The header is judged on the routes that read it: every
  route that needs the lock, and `alarms/refresh`. `POST /stop` is the exception: a malformed id there is
  read as no client and never refuses the Stop. The server's label for it is `tab-` plus the id's first
  four characters.
- A client has at most one telemetry and one control connection. A new connection with a
  `client_id` that already has one of that kind replaces it: the older one is closed with 4410. A
  tab closed with 4410 draws a new `client_id` before reconnecting (a duplicated tab copies
  `sessionStorage`).
- **Attendance.** While at least one WebSocket connection that has completed `hello` is open, the
  web layer calls the registry's attendance touch once a second. The core measures the time since
  the last touch (section 9). A stalled web layer therefore looks like an absent operator.
- **Clock offset.** Every client message on `/ws/control` carries `t_ms`, the tab's
  `performance.now()`. Per connection the server keeps, as `core.md` 4.3 does for packets,
  `off = receive time - t_ms` and `base = min(off)` over the last 30 s, and computes the message's
  `age_ms = off - base`. A message whose `t_ms` is missing, not finite, or lower than the previous
  one on that connection is answered with `error bad_message` and ignored. A connection is
  **time-synced** once five messages have been received on it.

## 5. Control lock [M4]

Held per robot by at most one client. A robot whose `power` capability is not available has no
lock: `available` is false and every request for it is refused with the capability's reason.

| Event | Result |
|---|---|
| a control connection completes `hello` | for every robot whose lock is free, this client gets it ("the first tab gets control automatically") |
| `lock_request`, lock free | granted |
| `lock_request`, held by another client | refused, `lock_held` |
| `take_over` | **halt first**: the core's `halt` command ends any motion with a planned stop. When the arm is at rest and no stream is active, the lock passes to the requester. If that has not happened within 3.0 s the server issues `stop` for that robot with cause `halt_failed` (BOARD.md rulings 100 and 105), which latches Stop as a fault (the stream is aborted and `ResetRobot()` is sent at once, `motion.md` 12), and the take-over fails with `halt_failed`; the lock stays where it was. |
| `take_over` while the robot is in drag mode, ours or not (M6; BOARD.md ruling 117(b)) | **refused at once** with `state_refused` and one of two messages, by the rule of the drag message (`core.md` 7.6; BOARD.md rulings 167(c), 168(a) and 168(b)): "drag mode is on: end it in the tab that has control, or press Stop" on a robot whose `power` and `drag` capabilities are both implemented and unlocked (there Stop sends `StopDrag()`), and "drag mode is on: turn it off at the robot" on every other robot. The condition is the grant, not "available". No halt is submitted and nothing is sent to the robot. A second tab must not take the arm out of the hands of the person guiding it. "In drag mode" means: the robot's snapshot shows `drag_ours`, or its newest feedback view (fresh or not) shows `drag_status == 1` or `robot_mode == 6`; the rule holds on every robot, whatever its grant (without `drag` granted such drag mode was started outside the dashboard, and Stop sends no `StopDrag()`, `gripper.md` 11.4). A take-over that is already pending when drag mode begins fails in the same way at its next poll, without a Stop, and never as `halt_failed`; a take-over can still be refused for about one supervisor cycle after drag mode has ended (BOARD.md ruling 124(d)). Stop stays available to every tab at all times, and ends drag mode where `drag` is granted (`gripper.md` 11.4); a holder that has gone away is covered by the next row but one, after which Take Over is possible |
| `lock_release` by the holder | free |
| the lock becomes free (released, or its grace period expired) while the robot's snapshot shows `drag_ours` (M6) | the web layer submits `drag_stop` with origin `server` and reason `unattended` for that robot: drag mode is never left on with nobody in control (`gripper.md` 11.3, rule 3). The rule is checked every 50 ms and at a release. **A `drag_stop` owed by this rule stays owed** until it has been accepted or drag mode has ended, also when another tab takes the lock first (BOARD.md rulings 124(d), 129(i) and 133(b)) |
| the holder's control connection closes | every motion it started ends at once with a planned stop; the lock is kept for 5.0 s (*provisional*) in case the same `client_id` reconnects, then freed |
| server start | all locks free |
| the robot's links drop and return | the lock is unchanged |

- A route or message marked "lock" is refused with `403 not_lock_holder` unless the caller's
  `client_id` holds that robot's lock **and** has an open, time-synced control connection.
- Stop needs no lock. Clear Stop needs the lock. Monitoring, recording, diagnostics, the self-test
  and alarm refresh need none. Stop latches only the robots whose `power` is available; a robot
  without it, which has no lock, has no latch either (section 8.2; BOARD.md ruling 167).
- Every change publishes a `control_lock` event and is sent as `control_state` to every control
  connection.

## 6. Heartbeats and the watchdog [M5]

A held control (joint jog, hold-to-run go-to) and a running step exist only as a **motion** owned
by one control connection.

| Parameter | Value | |
|---|---:|---|
| heartbeat interval | 100 ms | sent by the tab's main thread while the control is held |
| heartbeat timeout | per robot, 200 to 300 ms; 300 ms until a calibration is applied | derived from the Phase 3 measurements (`motion.md` 16); the page reads it from the bootstrap and never assumes 300 |
| greatest age of a `motion_start` | 150 ms | *provisional* |

- The path of a heartbeat: tab, `/ws/control`, the web layer computes `age_ms` (section 4), the
  session layer checks the lock and the motion id, the core hands the motion loop the heartbeat's
  **effective time** `receive time - age_ms`, that is, the server-clock time at which the tab sent
  it. The motion loop keeps the greatest effective time seen.
- **The watchdog lives in the motion thread** (`PLAN.md` item 11). Every 30 ms tick it compares
  its own clock with the greatest effective time; beyond the timeout it makes a planned stop and
  the motion is over with reason `heartbeat_lost`. Because the effective time is when the heartbeat
  was *sent*, heartbeats that a stalled web layer delivers late in a burst cannot keep a motion
  alive, and the web layer has no way to extend a motion other than passing on what the tab sent.
- The motion loop takes a heartbeat's effective time as no later than its own present time, so a
  time in the future cannot keep a motion alive beyond the timeout (`motion.md` 11; BOARD.md ruling 92).
- A `motion_start` whose `age_ms` exceeds the limit is refused with `late`. One from a connection
  that is not time-synced is refused with `not_synced`.
- A motion ends, with a planned stop and no latch, on the first of: `motion_stop`; heartbeat
  timeout; its control connection closing; loss of the lock; for a step or go-to, arrival. It never
  resumes; a new motion needs a new `motion_start` from a new press.
- A step (`run_mode` `click`) needs no heartbeats but is still owned by its connection and ends if
  that connection closes.
- The session layer never queues a motion command. One that cannot be acted on now is refused.

## 7. Confirmation and plan tokens [M4, M5]

A token is `secrets.token_urlsafe(24)`, held in server memory only, usable once.

It is **bound** when issued to: the robot id; the `client_id`; the action; a SHA-256 digest of the
action's parameters as canonical JSON; the robot's `session_epoch` (`core.md` 5); the arm's joint
angles at that moment; and, for a go-to plan, the point's `revision` and the active user and tool
frame indices and definitions as the feedback reported them when the plan became ready. A plan
also carries, in the core's own record of it, the active tool index and that tool frame's values
(`motion.md` 13.4), which the core compares at `motion_start`.

Redeeming compares each of these with the present. The token is void, and the request refused with
`confirmation_void` or `plan_void` carrying the reason, when:

| Reason | Condition |
|---|---|
| `unknown` | not a live token (never issued, server restarted, or pushed out: at most 64 live per client) |
| `expired` | older than its lifetime: confirmations 30 s, plans 60 s (*provisional*) |
| `used` | already redeemed |
| `other_client` | redeemed by a client other than the one it was issued to (so a take-over voids it) |
| `other_action` | the robot, the action or the parameters differ |
| `session_reset` | the robot's `session_epoch` has changed (link lost, alarm, disable, external control) |
| `arm_moved` | any joint differs from the bound angles by more than the tolerance: 0.5 deg for confirmations, 0.1 deg for plans (*provisional*) |
| `tool_changed` | a plan's active tool (index or frame values) is no longer the one recorded when the plan was made; checked by the core at `motion_start`, after its own `arm_moved` check. The frame values are compared within `FRAME_TOL` (`motion.md` 2), not bit for bit (BOARD.md ruling 134(f)) |
| `point_changed` | the point's `revision` differs (it was renamed or re-taught) or the point is gone |
| `frames_changed` | the active user or tool frame index differs from the one bound, or a definition differs from the bound one by more than `FRAME_TOL` in a component, the tolerance `frames_match` uses (`PLAN.md` item 26; BOARD.md rulings 129(f) and 133(b): as first built the definitions were compared bit for bit). The planner refuses a plan whose active frames differ from the point's with the plan refusal of the same name |

The session layer checks the reasons from `unknown` to `arm_moved`, then `point_changed` and
`frames_changed`, in that order, before the core is asked; the core then checks `expired`,
`session_reset`, `arm_moved` (at `START_TOL_DEG`), `tool_changed` and `other_action` (the
orientation convention) for its own record of the plan (`motion.md` 6).

Confirmations are needed for exactly `enable`, `drag_start` and `gripper_home`. Moves need none;
they are guarded by the plan (`PLAN.md` decision 33). The dialog text is supplied by the server
with the token so that what the operator confirms is what the server bound:

| Action | Text |
|---|---|
| `enable` | "Enable the arm? It will hold its position under power. Payload {mass} kg at ({x}, {y}, {z}) mm will be set. Keep clear of the arm and keep the E-stop within reach." |
| `drag_start` | "Turn on drag mode? The arm will move freely under your hand. Keep a hand on the arm before you confirm." |
| `gripper_home` | "Home the gripper? The jaws will open fully. Anything it is holding will be released." |

The confirmation tolerance of 0.5 deg applies to `drag_start` and `gripper_home` as to `enable`.
The `gripper_home` text describes a gripper that homes by opening; one set to home by closing is
refused by the home itself (`gripper.md` 7).

A plan token is the plan's id. It is issued only for a plan that passed its checks, and redeemed by
the `motion_start` that runs it. **A go-to token is not issued for a plan whose point binding is
no longer held** (BOARD.md rulings 129(f) and 133(b)): the request is refused `plan_void` with
reason `unknown`, never answered with a token bound to nothing.

## 8. Phase lock [M2]

### 8.1 File

`<data dir>/state/phase-lock.json`, untracked:

```json
{"format_version": 1,
 "robots": [
   {"robot_id": "cr3", "host": "192.168.5.11", "passed": 1,
    "history": [
      {"action": "pass", "phase": 0, "utc": "2026-11-17T18:40:00Z", "server_version": "0.1.0",
       "note": "preflight-20261117T181500Z-robot.zip"},
      {"action": "pass", "phase": 1, "utc": "2026-11-19T17:05:00Z", "server_version": "0.1.0", "note": ""}
    ]}
 ]}
```

- `passed` is the highest phase passed on that robot: an integer 0 to 4, or `null` for none.
- A record applies to a configured robot only if **both** `robot_id` and `host` equal the
  configuration's. Pointing an id at another address therefore starts again from none (decision).
- No file, or no matching record: none.
- **Fail closed.** If the file cannot be read, is not valid, or has a higher `format_version`, the
  level of every real robot is none and the server publishes an `error` notice: "The phase-lock
  file could not be read, so every robot is locked. Run the phase command to see why." The server
  never rewrites or renames this file.
- The server reads the file once, at start. A change takes effect at the next start.
- **Only `backend/tools/phase.py` writes this file** (`tools.md` 6). No API route, WebSocket
  message or automatic rule changes it. A test checks that the writing function has no other
  caller.

### 8.2 What each level unlocks

A capability introduced by phase *P* (`core.md` 3.1) is unlocked on a real robot when
`passed >= P - 1`.

| `passed` | Unlocked capabilities | What the operator can do | Stop for this robot |
|---|---|---|---|
| none | — | nothing; the server does not connect to the robot. Only the preflight tool runs | none: not offered (below) |
| 0 | `monitor`, `record` | watch, record, export diagnostics, run the self-test | none: not offered (below) |
| 1 | + `power` | power on, enable, disable, clear errors, speed, Stop and Clear Stop, control lock | the software Stop and its latch, Clear Stop, the Stop sequence (`core.md` 7.4, `motion.md` 12) |
| 2 | + `jog`, `step` | joint jog and Cartesian steps | as at 1 |
| 3 | + `points`, `goto`, `drag`, `gripper` | saved points, go-to, drag mode, gripper | as at 1; and Stop ends drag mode not ours with `StopDrag()` (`gripper.md` 11.4) |
| 4 | the same as 3 | Phase 4 is recorded as passed; nothing further to unlock | as at 3 |

**Stop belongs to `power`** (BOARD.md ruling 167; `core.md` 3.1). Below level 1 the dashboard has
no command of the robot, and Stop is not offered for it: `POST /stop` is still accepted and lists
the robot with `latched: false` and `sent_to_robot: false` (`api.md` 5.4), nothing is latched and
nothing is sent (hard rule 5: that level promises to send the robot nothing; a Stop sequence would
send `ResetRobot()` and `DisableRobot()`), and the page offers neither Stop nor Clear Stop for it
(`ui.md` 4.1, 6.2). Where no robot
of the server is at level 1 or above (a simulated robot always is), the Stop region shows instead
"Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical
E-stop." (`ui.md` 6.2). The physical E-stop is the safety device at every level (`CLAUDE.md` hard
rule 3).

The grant is enforced inside the core at the socket (`core.md` 3.1) as well as at admission
(`phase_locked`). A capability can be unlocked and still not implemented by the running build; the
two are reported separately.

### 8.3 Simulated robots

A simulated robot (`core.md` 3.5) has every capability unlocked and no record in the file. Its
descriptor reports `simulated: true` and `passed: null`.

## 9. The unattended robot

**Idle [M4].** The core's supervisor measures `unattended_s`, the time since the last attendance
touch (section 4), starting from server start. When it reaches `server.idle_disable_s` and the
robot's state allows `auto_disable` (`ENABLED_IDLE`, `ENABLED_UNCLAIMED`, or `STOP_LATCHED` with
the stop sequence at rest), the supervisor submits `auto_disable` once and publishes a `notice`:
"No browser has been connected for {n} minutes. The arm has been disabled." In any other state it
does nothing and checks again every cycle, so the arm is disabled as soon as its state allows.
It is never disabled from drag, running, paused or error (`PLAN.md` item 20). A robot without the
`power` capability is never sent anything. While a `DisableRobot()` of a Stop sequence is
outstanding (`core.md` 7.3) the `auto_disable` is refused with `stop_in_progress` and submitted
again in a later cycle, so the idle timer never sends a second `DisableRobot()` on top of the
sequence's own (BOARD.md ruling 127).

**Drag mode [M6].** An arm in drag mode is not left unattended: when its control lock becomes
free the web layer ends drag mode (section 5), and as a backstop the supervisor does the same when
`unattended_s` reaches `DRAG_UNATTENDED_S` (10 s), which also covers a stalled web layer
(`gripper.md` 11.3). The idle timer then finds the arm in `ENABLED_IDLE` and does its work.

Closing the browser by itself only ends motion (section 5, 6).

**Exit.** Section 10.

## 10. Start, exit, and keeping the PC awake

### 10.0 Start

Before any fake robot or robot link starts, the server sets the process priority class
(`server.process_priority`, Windows) and the interpreter's switch interval (0.5 ms, every system;
`core.md` 1), and logs each once. `doctor` has no line for the switch interval, because it cannot
be read from another process; the diagnostics export reports it (`core.md` 12).

### 10.1 Shutdown sequence

Requested by any of: Ctrl+C; `SIGTERM`; on Windows the console events for close, break, log-off and
shutdown; the end of the web server's own run; an unexpected error in the main thread. It runs
once, on its own thread, which exists from server start and does not depend on the event loop.
The whole sequence has **4.0 s**, because Windows ends a process about 5 s after its window is
closed. **The total is the cap on the steps** (BOARD.md ruling 117(f)): the budgets in the table
are the most each step may take when the time is there, and they add up to more than 4.0 s; every
step also ends at the deadline of the whole sequence, 4.0 s after the shutdown was requested, as
the code does. The one step that may run beyond its own budget is step 4 of a robot whose drag
mode did not end (below); it too ends at the deadline of the whole sequence.

| Step | Budget | From |
|---|---:|---|
| 1. Refuse new commands (`503 shutting_down`), in the web layer AND in every unit (below); publish a `server` event `stopping`; tell every recorder and the self-test to refuse a start, by a flag set without waiting for any lock that is held over a disk write (ruling 191(b)); close every WebSocket with `bye` and 1001 and wait at most 1.0 s for the goodbyes (the halt and disable of step 2 do not wait for this); then ask the web server to stop | — | M2; rulings 129(a), 133(b), 187(f) |
| 2. Per robot, in parallel: `halt` (planned stop of any motion). A motion that has not ended within the budget gets Stop latched as a fault with cause `halt_failed` (the stream is aborted and `ResetRobot()` is sent at once, `motion.md` 12) | 1.5 s | M5 |
| 3. Per robot whose snapshot shows `drag_ours`: `drag_stop` with origin `shutdown` (`StopDrag()`), and wait for `drag_status == 0`. Started together with step 2 (a robot is streaming or in drag mode, never both). A robot whose drag mode is still on at the end of the budget gets `stop` with cause `drag_stop_failed`, origin `server` (`gripper.md` 11.4) | 0.5 s | M6 |
| 4. Per robot, when steps 2 and 3 have both ended: **look again for drag mode that is ours** at that moment (a robot that has it gets step 3 and its treatment; rulings 129(a) and 133(b)); then, if the state now allows `auto_disable`, submit it with origin `shutdown` and wait for `enable_status == 0`. A refusal of `busy` or `stop_in_progress` is tried again every 20 ms; for a robot whose halt overran step 2, or whose drag mode did not end in step 3, a refusal of `state_refused` is tried again too | 1.5 s | M4 |
| 5. Per robot, in parallel: release the Modbus master (`ModbusClose` of the index held; nothing when none is held, and no Modbus command at all for a gripper that was never connected). The release first waits for an exchange in flight, so a master whose `ModbusCreate` was in flight is closed too (rulings 130(d), 134(f)). No gripper register is written: a held object stays held (`gripper.md` 9). One robot's release does not wait for another robot's lengthened step 4 (rulings 129(k), 133(b)) | 0.3 s | M6 |
| 6. Stop recordings (`stop_reason` `shutdown`); stop the robot threads and close their sockets; stop simulator children; flush logs; remove `server.json`; release keep-awake | 0.5 s | M2 |

**The first act of the sequence, before step 2** (BOARD.md rulings 129(a), 133(b) and 137(f)):
it tells every unit to refuse every command except `stop`, `motion_stop` and the commands the
sequence itself submits (origins `shutdown` and `server`), with `shutting_down`. The unit decides
this under the same state lock as it admits a command, so that once the call has returned no
operator command can be admitted. Refusing only in the web layer was not enough: a `drag/start`
(or a confirmed Enable, or Connect gripper) that had already passed the web layer's check
reached the core while the sequence ran, after step 3 had taken its one look at who is in drag
mode, and the arm could be left enabled and in drag mode. Tried since: a `drag_start` submitted
before step 2, between steps 3 and 4 and during step 4 was refused `shutting_down` each time,
nothing was sent, and the arm ended disabled. A command that only stops is never refused by the
flag (a `motion_stop` during the shutdown ends its jog `released` at 0.51 s instead of
`heartbeat_lost` at 0.81 s; ruling 140); a `motion_heartbeat` may be refused, and the motion then
ends as a lost heartbeat, which is a planned stop. Over HTTP a request that races the shutdown is
refused earlier, as `not_lock_holder`, because the shutdown closes the tabs: nothing is
sent either way. From the same first act on, the core refuses every gripper register WRITE; reads
and `ModbusClose` still go (ruling 137(a); `gripper.md` 4).

**An arm left enabled or in drag mode at exit is always logged at `ERROR`** (rulings 129(a) and
137(f)). One case is not prevented: an Enable admitted just before the shutdown's first act
whose arm is still enabled after step 4's time. It is a known limit of this section, and it is
logged at `ERROR` like every other.

A motion that is running at shutdown ends as `halted` or as `connection_closed` (BOARD.md ruling 81), whichever reaches the core first (step 1 asks the web server to stop, and the web server closing the owner's control socket can come before the halt of step 2); both are planned stops with no latch. A step that overruns its budget is abandoned and logged, and the sequence goes on. Step 4 never
sends `DisableRobot` from `ERROR`, `PAUSED`, `STREAMING` that could not be halted, or
`EXTERNAL_CONTROL`. Step 3 is a decision: `PLAN.md` item 20 forbids disabling from drag and item 21
requires exit to disable; leaving drag first satisfies both, and an arm left in drag mode with no
server could drift. In step 3 "drag mode ended" means that feedback newer than the `drag_stop`
shows `drag_status` 0 AND drag mode is no longer ours, so a `drag_start` still pending at the
request also ends in the latch `drag_stop_failed` and the arm is not left in drag mode; a refused
`drag_stop` is not tried again, the 0.5 s wait decides (BOARD.md ruling 126(b)). Measured on the
fake robot with drag mode ours: `StopDrag()` at 2 ms, `DisableRobot()` at 23 ms, exit at 0.06 s;
with `StopDrag()` answered and ignored: the latch at 0.50 s, the reset at 2.02 s, the disable at
3.02 s, exit at 3.5 s, and a second robot disabled at 0.50 s. If `StopDrag()` does not end drag mode, the Stop latched for it runs its
sequence: `ResetRobot()` `STOP_PLANNED_TIMEOUT_S` after the latch and `DisableRobot()`
`STOP_RESET_TIMEOUT_S` later, which with the provisional times is 2.0 s and 3.0 s after the
shutdown was requested. For such a robot step 4 therefore lasts until 3.5 s after the request
instead of its usual 1.5 s, so that the disable rung is carried out; the other robots are not
delayed. With a longer calibrated `STOP_PLANNED_TIMEOUT_S` the disable may not be reached before
the process ends. That is a known limit: the arm may then be left in drag mode, and the log says
so at `ERROR`.

Those times hold when `StopDrag()` is answered and does nothing. When it is **never answered**
(BOARD.md ruling 127; `motion.md` 12), the `StopDrag()` of step 3 holds the main connection until
its reply timeout, 2.0 s after the request, and that connection is up again at about 2.2 s:

| | `StopDrag()` of the Stop sequence | `ResetRobot()` (due 2.0 s) | `DisableRobot()` (due 3.0 s) | At exit |
|---|---|---|---|---|
| one connection | written at about 2.2 s, when the connection is up again; not answered either | not written before the exit | not written before the exit | the arm is left enabled and in drag mode; the log says so at `ERROR` (the known limit above) |
| with the reserved Stop connection | written at the latch, 0.5 s, on the reserved connection | written at about 2.2 s on the main connection, 0.2 s late: until then both connections wait for an answer to a `StopDrag()` | written at 3.0 s, on time | the arm is disabled |

No `StopDrag()` is written a third time: one that was not answered is not written again. Step 4's
`auto_disable` is refused with `stop_in_progress` while the sequence's own `DisableRobot()` is
outstanding (`core.md` 7.3), so the controller receives one `DisableRobot()`, not two; step 4 goes
on trying until its deadline for that robot, as before, and then reports from feedback that the
arm reads disabled.

From the moment step 6 tells a robot's threads to stop, nothing more is written to that robot,
not even a read-only query: a connection attempt that was under way and succeeds afterwards is
closed without a byte sent (`core.md` 4.4, BOARD.md ruling 127).

Known limit (`PLAN.md` item 21): a killed process, a crash of the interpreter or a power cut runs
none of this, and the arm stays as it was until someone acts.

### 10.2 Windows

- `SetConsoleCtrlHandler` registers a handler for `CTRL_C_EVENT`, `CTRL_BREAK_EVENT`,
  `CTRL_CLOSE_EVENT`, `CTRL_LOGOFF_EVENT` and `CTRL_SHUTDOWN_EVENT`. The handler requests the
  shutdown and then **blocks until the sequence has finished or 4.5 s have passed**, because
  Windows ends the process when the handler returns.
- On other systems `SIGINT` and `SIGTERM` request the shutdown.
- A second request while the sequence runs is ignored. The process exits with code 0 after an
  orderly shutdown, 130 if it was requested by Ctrl+C.
- The `start` tool restarts a server that ended any other way (`tools.md` 4).

### 10.3 Keeping the PC awake

While any robot is `session_enabled`, a recording is active, or a self-test is running, the server
holds `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` from a thread that lives as
long as the server, and releases it otherwise. Recording and the self-test are additions to
`PLAN.md` item 21 (decision: sleep would cut both short). On other systems this is a no-op that
logs one `INFO` line. M2 builds it with the recording and self-test conditions; M4 adds the first.
