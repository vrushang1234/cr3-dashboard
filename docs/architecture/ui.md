# The web page

Covers `frontend/src/`: the one page the server serves, every control on it, what each control
sends, when it is disabled and with which words, and the rules that hold across panels. It builds
on `api.md` (routes, models, sockets, events, capability descriptors, the version handshake),
`session.md` 4 to 7 (clients, the control lock, heartbeats, confirmations and plans), `core.md` 7
(states and the command table), `motion.md` 12 (the Stop sequence) and `gripper.md`.

This document was written after Phases 0 to 4 were built (T7.1, follow-up F17 of
`docs/tasks/BOARD.md`). It gathers the page sections of the task files and the rulings up to 149,
and since T7.2c the rulings of wave B of M7 (150 to 167) as the page was built under them. It
agrees with the product at commit ca2c0ae except where section 12 says otherwise; ruling 167
(the Stop button only where the dashboard has command) is specified here before it is built
(section 12, F13).

Nothing on the page is a safety function. The software Stop, hold-to-run, the focus rule, the
limits, the speed caps and the drag rules are conveniences and checks. The physical E-stop is the
safety device.

Contents: 1 scope and sources · 2 the window · 3 data on the page · 4 rules every control
follows · 5 the table of every control · 6 the panels · 7 words · 8 two robots · 9 budgets ·
10 index of browser tests · 11 known limits · 12 open findings

## 1. Scope and sources

### 1.1 What this document replaces

Until now the page was specified by sections of six task files and by rulings (ruling 110(c)).
This document replaces those sections as the specification of the page. Where it and a task file
differ, this document stands. Where it and a ruling differ, the ruling stands and the difference
is a defect of this document: stop and report it.

| Task file | Sections moved to `ui.md` | Where here |
|---|---|---|
| `docs/tasks/T3.0-frontend-foundation.md` | the shell's layout rules; the section *Hold-to-run*; the parts of the section *Components* that fix a control's behaviour (`ConfirmDialog`, `StopButton`) | 2, 4 |
| `docs/tasks/M3-phase1-ui.md` | 3 (the live data layer), 4 (what the page shows), the rules at its head, 6 (the table of browser tests) | 3, 5, 6, 10 |
| `docs/tasks/M4-phase2-control.md` | 7.4 (user interface), 9.2 (browser tests) | 4, 5, 6.2, 6.3, 10 |
| `docs/tasks/M5-phase3-motion.md` | 8 (jog panel), 10.5 (browser tests) | 4.5, 5, 6.4, 10 |
| `docs/tasks/M6-phase4-points-gripper.md` | 10 (Points panel, go-to, drag toggle), 11 (Gripper panel and Simulator additions), 13.3 (browser tests) | 5, 6.6, 6.7, 6.14, 10 |

The gallery (`frontend/src/gallery/`) is a development page for the components. It is not served
with the dashboard and is not specified here.

### 1.2 The rulings this document is built from

| Ruling | What it decided for the page | Where here |
|---|---|---|
| ruling 9, ruling 14 | under a latched Stop the page offers exactly what the command table allows: Clear Stop, Enable, Disable, the speed, saving the payload | 6.3 |
| ruling 15 | the words the browser tests accept for a lost link and an expired confirmation | 4.7, 10 |
| ruling 16 | the page raises no console error on load; it ships its own icon | 3.1 |
| ruling 21, ruling 27 | how staleness is judged under a busy page, and its bound | 3.3 |
| ruling 23 | two speeds, two names | 6.1, 6.3 |
| ruling 24 | joint current is shown as the controller's raw value | 6.8, 6.9 |
| ruling 25 | the baseline is 1280 px (closed by ruling 131(c) and ruling 149(a)) | 2.3 |
| ruling 48 | no key ever starts motion; controls that move nothing keep normal keyboard behaviour | 4.3, 4.6 |
| ruling 98 | forms start empty; the limits are read back before saving | 6.4, 6.6, 6.7 |
| ruling 99, ruling 103(c) | the release reason travels with `motion_stop`; its names | 4.5 |
| ruling 100 | motion status cleared when the control socket closes; the stall limit; the words for `gate_failed` and `halt_failed`; the jog and viewer row; hold-to-run is never called a dead-man function | 2.2, 4.2, 4.5, 6.4, 7 |
| ruling 103(b) | the stall limit is the midpoint; no jog when the timeout is not above the interval | 4.5 |
| ruling 117(a), ruling 117(d) | Connect gripper is the operator's press; one automatic plan request after a short release | 4.11, 6.6, 6.7 |
| ruling 120(d) | a void plan's words; one re-plan; Connect hidden once the gripper answers; the slider's rate | 6.6, 6.7 |
| ruling 125(e) | a motion with a fault never reads as arrived or released | 6.6 |
| ruling 128 | drag mode not ours; when the list of points is read again; one formatting of a value; the dash for an unread gripper value | 6.6, 6.7 |
| ruling 131(b), 131(c), 131(d) | the drag sentence comes from the drag flag; the list scrolls in its own height; the minimum width; errors go when their cause goes; one wording for a void plan | 2.3, 4.10, 6.6, 6.7 |
| ruling 132(b) | the words of T6.24; the list is 24em high | 6.6, 6.7 |
| ruling 133(a) | the Points panel fits a window 720 px high | 2.4 |
| ruling 136(c), 136(d), 136(e) | the press that gives the window its focus starts nothing; a dialog whose action is no longer possible stays; drag mode on in another state | 4.4, 4.7, 6.6 |
| ruling 138 | the focus rule for every control, with its exempt list; the dialog's disabled confirm button and its words; the states that drop the automatic re-plan | 4.4, 4.7, 6.6 |
| ruling 149(a) | a window under 1280 px is not supported: Stop stays reachable and the page shows one notice line | 2.3 |
| ruling 152, ruling 162(a), ruling 162(c), ruling 166(b) | as built in T7.12a and T7.12d: the Enable dialog and the four Points dialogs under a latched Stop; an expired confirmation disables every dialog's confirm; three view-only controls exempt from the focus rule; one sentence for every void plan; the line `robot-other-state`; words under every disabled control; the notice line `window-too-small`; the two Points hints beside their buttons | 2.3, 4.4, 4.7, 5, 6.1, 6.3, 6.4, 6.6, 6.7, 7.6, 8 |
| ruling 160(d), ruling 162(a) | the list of recordings shows the newest 50 and a line counts the rest | 6.10 |
| ruling 157(b), ruling 163 | Stop pressed from the keyboard while the mouse holds a button: Stop is last in the tab order, the press that starts a hold does not take the focus | 4.3 |
| ruling 164 | the document itself never scrolls | 2.2 |
| ruling 167 | Stop, its status, Clear Stop and the E-stop instruction only for a robot whose `power` is available; the caption and the hidden description with robots mixed; the drag sentence without the `drag` grant | 4.1, 4.2, 5, 6.1, 6.2, 6.6, 8 |

### 1.3 How to read it

- The word *must* is binding. A sentence without it that describes the page is binding too: it
  describes what the product does and what a rebuild must do.
- Words in double quotes are the exact words on the page. `{name}` inside them stands for a value
  the page fills in.
- A name in code type that is listed as a test id is a `data-testid` value. Test ids are binding:
  the browser tests find elements by them. `N` stands for a joint number from 1.
- Every route is under `/api/v1` and is written without that prefix. `{id}` is the robot's id.
- *The lock* is the control lock of `session.md` 5. *This tab holds control* means the control
  socket is open, the `power` capability is available and the newest `control_state` says so.

## 2. The window

### 2.1 Supported size

The page is supported in a browser window at least 1280 px wide and 720 px high (ruling 131(c),
ruling 133(a), ruling 149(a)). The browser tests run at 1280 by 720 and at 1920 by 1080; the
review walks the page at both.

### 2.2 The shell

| Part | Rule |
|---|---|
| Shell | exactly one window tall and at least 1280 px wide. Only the panel area scrolls, so the top bar and the Stop region never scroll away. The shell and the panel area are positioned, and so is every list that scrolls inside a panel (the points list, the tables), so that every absolutely positioned part inside them, the visually hidden labels included, is contained and clipped there: the document itself never scrolls vertically, and at a supported size not sideways; bringing any element into view leaves the top bar where it is (BOARD.md ruling 164(a)) |
| Top bar | 64 px high: the title "CR3 Dashboard", the status strip (6.1), then the robot selector and the theme choice at the right. It keeps 176 px plus a gap free at its right end, so nothing is laid out under the Stop region |
| Stop region | fixed to the top right corner of the window, 176 px wide and 64 px high, above every other layer (4.1) |
| Banners | page-wide, above the panel grid, in this order: connection, robot state, external control, Stop status (6.1, 6.2) |
| Panel grid | 12 columns. The panels in the order and widths below |
| Dialog layer | covers the page, below the Stop region. While a dialog is open the top bar and the panel area take no pointer, focus or key (4.7) |
| E-stop instruction | covers the page above the dialog layer and below the Stop region (6.2) |

Layers from the bottom: the page; dialogs; the E-stop instruction; the Stop region.

| Row | Panels (columns) | Shown when |
|---|---|---|
| 1 | Control (12) | `power` is implemented |
| 2 | Jog and steps (8), 3D view (4) | `jog` or `step` is implemented; the robot's `ui_model` is one this build contains |
| 3 | Points (8, or 12 without an end effector), Gripper (4) | `points` is implemented; the robot has an end effector |
| 4 | Status (12) | `monitor` is implemented |
| 5 | Plots (12) | always |
| 6 | Recording (6), Log (6) | `record` is implemented; always |
| 7 | Diagnostics (6), Self-test (6) | always |
| 8 | Simulator (12) | the robot is simulated |

The 3D view sits beside the jog panel in one row, with the status panel below (ruling 100). The
Points and Gripper panels share the row directly below it (M6 section 10). A panel that is not
shown leaves its columns to the grid's flow; nothing is hard-coded for one robot (3.5).

### 2.3 Below the supported size

A window narrower than 1280 px or lower than 720 px is not supported (ruling 149(a); rulings 25
and 128(d) are closed by it). The page must still do two things there:

1. At every window size from 800 by 500 px up, the Stop button is wholly inside the window and
   can be pressed without scrolling.
2. In a window narrower than 1280 px or lower than 720 px the page shows one line at the top:
   "This window is smaller than 1280 by 720. Parts of the dashboard are off the screen. Make the
   window larger." It hides nothing and disables nothing (ruling 152(g), ruling 162(a)).

| The notice line | As built |
|---|---|
| test id | `window-too-small`, a paragraph with the role `status` |
| where | the first row of the shell, above the top bar and across the window; the top bar and the panel area move down by its height. Its right end is left free for the Stop region, which stays fixed at the top right corner over it (2.2) |
| when | while `window.innerWidth` is below `WINDOW_MIN_WIDTH_PX` (1280) or `window.innerHeight` is below `WINDOW_MIN_HEIGHT_PX` (720); judged at load and at every `resize` of the window, so it comes and goes with the window's size |
| words | `WINDOW_TOO_SMALL_NOTICE`, the sentence above |
| constants | `WINDOW_MIN_WIDTH_PX`, `WINDOW_MIN_HEIGHT_PX` and `WINDOW_TOO_SMALL_NOTICE`, exported by `frontend/src/shell/AppShell.tsx` |
| what it changes | nothing else: no control is hidden or disabled by it, and the Stop button stays wholly inside the window, on top and working (item 1; browser tests E67, E68) |

Below 1280 px the page scrolls sideways and the fixed Stop region covers part of the top bar.
That is accepted.

### 2.4 What must fit

| Window | What is inside the window together, without scrolling |
|---|---|
| 1280 by 720, the Points panel's top just below the top bar | the drag section, the save box, the plan card, the hold-to-run button and its status, with any number of points and with the drag notes showing (ruling 133(a)) |
| 1920 by 1080 | the 3D view and every jog button |
| every supported size | the Stop button, with nothing over it, with every dialog and with the E-stop instruction open |

The list of saved points is 24em high at most and scrolls inside that height; the row a plan was
made for is marked and scrolled into view (ruling 131(c), ruling 132(b)). At 1280 px nothing
overlaps and there is no sideways scroll.

## 3. Data on the page

### 3.1 Start

The page loads without a console error; the build ships its own icon file (ruling 16). The focus
rule's guard (4.4) is installed before anything is drawn. The data layer is started once.

1. `GET /bootstrap`.

| Outcome | Then |
|---|---|
| 200, and `api_schema_sha256` equals the hash compiled into the page | open both sockets |
| 200, hashes differ | refusal `schema_mismatch`, final |
| `409 build_mismatch` | refusal `build_mismatch`, final |
| `401` | refusal `server_restarted`, final; ask `GET /health` every 2 s and reload the page once when it answers |
| no answer, or another error | refusal `server_unreachable`; ask `GET /health` every 2 s and reload the page once when it answers |

2. Telemetry socket (`/ws/telemetry`): `hello` with `robots: null`, `plots` as wanted, and the
   `instance_id` and `last_event_seq` the page holds (null at first). Control socket
   (`/ws/control`): `hello`, then five pings 50 ms apart, then one every `ping_interval_ms`, or
   every `selftest_ping_interval_ms` while a self-test runs, when the page also sends
   `selftest_report` once a second (document visible, plots visible, 3D view visible).

Every request carries the three headers of `api.md` 1 (token, client id, build id). The version
handshake is `api.md` 9.

### 3.2 Sockets

| Close code | Then |
|---|---|
| 4401 | refusal `server_restarted`, final; `GET /health` every 2 s, and one reload when the server's `instance_id` has changed |
| 4409 | refusal `build_mismatch`, final |
| 4410 | draw a new client id and reconnect |
| 1001 | refusal `server_stopped`, not final: the page keeps reconnecting and the refusal goes when a socket opens |
| anything else | reconnect |

- Reconnect delays are 0.5, 1, 2, 2, ... s per socket.
- While either socket is closed after having been open, the connection phase is `reconnecting`.
- A final refusal closes both sockets and nothing reconnects. The automatic reload happens at
  most once in 30 s per tab.
- Events are appended in order; `events_reset` empties the list; an event whose `seq` is not the
  last plus one closes the telemetry socket and reconnects with `last_event_seq`. The page keeps
  the newest 5000 events.
- Plot batches are passed on as they arrive; the page stores none outside the plots.
- The control socket carries the lock messages, the motion messages, the pings and
  `motion_state`. A message is sent once; when the socket is not open nothing is sent and
  nothing is kept for later.

### 3.3 Stale data

A robot's data is stale when any of these holds:

| | Condition |
|---|---|
| S1 | the telemetry socket is not open |
| S2 | no `state` message for that robot for `telemetry.stale_after_ms` (300 ms), judged by a 100 ms timer on the arrival times |
| S3 | the newest state has no `feedback`, or `feedback.fresh` is false |

- After S2 the data stays stale until two `state` messages have arrived within the stale limit
  of each other: one loss is one stale period.
- After a tick of the timer that ran late, the page skips that one verdict and never moves
  arrival times forward (ruling 21). A real loss therefore shows within the stale limit plus two
  actual tick intervals (ruling 27), and steady load cannot stretch detection.
- Nothing on the page extrapolates or repeats a sample.

What a stale page shows:

| Part | When stale |
|---|---|
| Status: joint values, tool pose, digital inputs and outputs | the last number, drawn in the stale style with the word "stale"; `data-stale` is `true` |
| Top bar: mode and robot speed ratio | the last value; `data-stale` is `true` |
| 3D view | the last pose under a badge "stale" (`viewer-stale`); the pose follows only states with fresh feedback |
| Plots | receive nothing, so the line breaks; one more gap is counted when data returns |
| Status: alarms, links, feedback health | come from the server itself: stale only under S1 or S2 (the alarms then carry a badge "stale") |
| Jog, steps, go-to, drag, gripper, saving and editing points | disabled with "The robot is not reporting fresh data." (4.9) |
| Points: "arm is here" | not shown |
| Points: the drag sentence | "Drag mode is on." while the last feedback's drag flag is on, otherwise "Drag mode: unknown (no fresh data)." (6.6) |
| Gripper values | the gripper's own age decides: stale style when its newest poll is older than 2000 ms |
| Control panel: Power On, Enable, Disable, Clear Errors, speed, payload | not disabled by stale data alone; the server decides. With the control socket closed they are disabled (4.9, L2) |
| Stop | never disabled (4.1) |

### 3.4 The pages that replace the dashboard

| Page | Test id | When | Words | Button |
|---|---|---|---|---|
| Boot | `boot` | until the bootstrap has arrived, and while the connection phase is `booting` (both sockets have not yet been open together) | "Connecting to the dashboard server." | none |
| Refusal | `refusal`, `data-kind` = `server_unreachable` | the first `GET /bootstrap` got no answer | "The dashboard server is not running. Start it; this page will reconnect by itself." | none |
| Refusal | `data-kind` = `server_restarted` | a 401, or close code 4401 | "The dashboard server was restarted. Reload this page." | "Reload" (`refusal-reload`) |
| Refusal | `data-kind` = `build_mismatch` | a 409 `build_mismatch`, or close code 4409 | "This page is from an older version of the dashboard. Reload it." | "Reload" |
| Refusal | `data-kind` = `schema_mismatch` | the schema hashes differ | "The user interface does not match the server. Run the update script." | "Reload" |
| Refusal | `data-kind` = `server_stopped` | close code 1001 | "The dashboard server has stopped. This page will reconnect by itself." | "Reload" |

The root element `app` carries `data-phase`: `booting`, `live`, `reconnecting` or `refused`. A
refusal page replaces the whole dashboard, the Stop region included (11).

While the phase is `reconnecting` the dashboard stays, under the banner `banner-connection`:
"Connection to the dashboard server lost. Reconnecting."

### 3.5 Nothing about the robot is compiled in

Joint count, joint names, limits, capabilities, the 3D model, the end effector and the presence
of every panel come from `Bootstrap` (`api.md` 8). The page shows nothing for a capability that
is not `implemented`. A capability that is implemented and not `available` shows its controls
disabled with the capability's `message` (or "Not available" when it has none); Stop and Clear
Stop are the exception: they are not drawn at all for a robot whose `power` is not available
(4.1, 6.2; `api.md` 8; ruling 167). API types come
only from the generated files (`api.md` 10).

## 4. Rules every control follows

### 4.1 Stop is above everything

1. The Stop button is in the Stop region of every tab, whether or not the tab holds control,
   whenever at least one robot has the `power` capability available (implemented and unlocked;
   a simulated robot always). Otherwise the Stop region holds the monitoring text of 6.2 and no
   button (BOARD.md ruling 167(b): a robot without `power` has no Stop latch, `core.md` 3.1, and a
   button that does nothing would look as if it did). Nothing on the page offers Stop or Clear
   Stop for a robot whose `power` is not available, and the physical E-stop is named for it
   (6.2).
2. It is never disabled, never hidden and never covered: not by a dialog, not by the E-stop
   instruction, not by a banner. It is the element at its own centre at every supported window
   size.
3. It is never inert: while a dialog is open or the E-stop instruction is up, the Stop region
   still takes the pointer and the keyboard.
4. It acts when the pointer goes down, not when it comes up. One press sends one `POST /stop`;
   nothing is repeated.
5. It is exempt from the focus rule (4.4): it works at the very first press, also the press that
   gives the window its focus.
6. It stops every robot whose `power` is available; one `POST /stop` reaches every robot, and the
   server leaves the others alone (8; `api.md` 5.4).
7. If no answer arrives within 1 s, or the request fails, the region shows "The server did not
   confirm Stop. Use the emergency stop button." (`stop-unconfirmed`). A later answered press
   removes it.
8. It is the last element of the page's tab order (ruling 163(a), measured by SK3): the Stop
   region is the last part of the shell in the document, after the panel area and the dialog
   layer, and nothing after it takes the focus by Tab. Section 4.3 says how it is pressed from
   the keyboard while the mouse holds a button.

### 4.2 No control may call Stop a safety function

No word on the page, no label, title, hint or hidden description, may call the software Stop,
hold-to-run, the focus rule, a limit or a cap a safety function, or call hold-to-run a dead-man
function (ruling 100). The Stop button's title reads "Software stop. The physical E-stop is the
safety device.", and so does its hidden description, except with robots mixed, where the hidden
description names the robots and ends with the same sentence (6.2). Wherever the page tells the operator what to do when
Stop is not enough, it names the emergency stop button or the physical E-stop.

### 4.3 Keys

1. The page has no keyboard shortcut (`PLAN.md` decision 24). A key pressed with the focus on
   the page body sends no request and changes nothing.
2. **No key ever starts, keeps or stops a motion, turns drag mode on or off, or moves the
   gripper** (ruling 48). The controls for these are pointer-only (4.5, 4.6): Enter, Space and
   every other key do nothing on them, and so does a click with no pointer press behind it. The
   one exception is the Stop button, which is not one of these controls and takes the keyboard
   (item 7): a key on the focused Stop button stops every motion as a press of it does.
3. Controls that move nothing keep the browser's ordinary keyboard behaviour (ruling 48): Tab
   moves the focus; Enter or Space activates the focused button; the arrow keys change a focused
   slider, radio group or select. The column *Keyboard* of section 5 says which is which.
4. Enter in a text field sends nothing: the page has no form that submits.
5. Escape closes an open dialog as its Cancel does (4.7). No key confirms a dialog except
   activating its focused confirm button, where that button is not pointer-only.
6. Keys reach only a document that has focus, so the focus rule needs no rule for keys.
7. **Stop from the keyboard while the mouse holds a button** (rulings 157(b) and 163). Stop is a
   button that takes the keyboard like any other (item 3), and it is the last element of the tab
   order (4.1). The press that starts a hold does not take the focus: it stays where it was. Keys
   that move the focus do not end a hold and send nothing (no key ends a hold; an element's blur
   does not, only the window's does, 4.5). Space or Enter on the focused Stop button then stops
   the arm by the planned stop: one `POST /stop`, the motion ends `stop` ("Stopped: Stop was
   pressed or set."), no `ResetRobot()`, no `DisableRobot()`; the robot is latched and at rest and
   Clear Stop works. Measured on the built page by SK1 and SK2 (`phase7-stop-keys.spec.ts`) for a
   joint jog and for Hold to run. The number of key presses from a held button to Stop is not
   dependable (SK3, SK4: 11 to 27 with Shift+Tab by button; 1 to 91 with Tab by what had the
   focus before and by how many rows the Log shows), so the focus is put on Stop BEFORE the
   motion (ruling 163(b)): the second person presses Tab or Shift+Tab until the Stop button
   shows the focus outline and takes their hands off the keys; the operator then presses and
   holds the button with the mouse, and the focus stays on Stop; on the operator's word the
   second person presses Space once. A second pointer (a touchscreen) stays the other way.
   Nothing is added to the page for this (`PLAN.md` decision 24: no shortcut key). That exact
   order (Stop focused first, the pointer down on the button with the focus still on Stop, one
   Space) is still to be proven in the browser suite (T7.16c, ruling 163(b)); if it does not hold
   it is a finding against the page.

### 4.4 The focus rule

**The press that gives the browser window its focus never commands the robot, on any control**
(ruling 136(c), ruling 138).

1. One guard on the window covers every control that sends a request or a message which changes
   the robot, the gripper, the control lock, stored points or the configuration. A pointer press
   that arrives while the document does not have focus (`document.hasFocus()` is false) is
   swallowed when its target is a button, a switch, a slider, a checkbox, a radio button or a
   select; so are the pointer and mouse events and the click that follow it. Nothing is sent,
   nothing is shown, no dialog opens. The next press, with focus, works.
2. Hold-to-run controls and pointer-only press controls check the focus themselves as well (4.5,
   4.6).
3. Exempt, working at the very first press: Stop; Disable; every Cancel, Back and close button;
   and what only changes the view. An exempt control carries the attribute `data-press-free`
   (itself or an element around it).
4. Text fields are not guarded: typing sends nothing and needs focus anyway.

| Exempt control | Why |
|---|---|
| `stop-button` | Stop |
| `disable` | Disable |
| the Cancel button of every dialog; `limits-confirm-back` | cancel and close |
| `refusal-reload` | reloads the page; sends nothing to a robot |
| `limits-toggle`; `log-exchanges`; the log's "Jump to newest"; the 3D view's "Reset view"; each plot's legend buttons, "Table view" or "Chart view", and "Refresh" | change only the view |
| `robot-select`; `theme-toggle`; `log-filter` | change only the view (ruling 152(c), built by ruling 162(a): each carries `data-press-free` on the element around it; browser test E64) |

`step-frame`, `step-size-linear` and `step-size-angular` are guarded: they choose what the next
step sends.

Headless Chromium cannot lose focus, so the browser tests stub `document.hasFocus()`. Whether
Chrome on the bench PC passes the activating click to the page at all is a robot-day
observation.

### 4.5 Hold-to-run

The arm moves by a jog or a go-to only while a hold-to-run control is held. The controls are the
jog buttons (two per joint) and `goto-run`. The server stops the motion by itself when
heartbeats stop (`session.md` 6); the page must still be exact about when they stop. Each
control carries, for assistive technology, the description "Press and hold with the mouse;
motion stops on release. The keyboard does not operate this control."

**A hold starts** only when all of these are true: a `pointerdown` on the control from the
primary button of the primary pointer; the event is the user's (trusted); a mouse has no other
button down; the control is enabled and no hold of it is running; the document is visible; the
document has focus; the pointer could be captured. Otherwise nothing starts and nothing is
shown. A key never starts a hold: Space and Enter on the focused control do nothing, and a click
does nothing.

**While held:**

| Step | Rule |
|---|---|
| start | one `motion_start` with a new motion id. If it cannot be sent (the control socket is not open), the hold ends at once and nothing else is sent |
| heartbeat | one `motion_heartbeat` every `control.heartbeat_interval_ms` (100 ms) from the page's main thread, on one chained timer set a full interval after each beat, so a stalled page never sends a burst |
| stall limit | the midpoint between the heartbeat interval and `control.heartbeat_timeout_ms` (200 ms at 100 and 300; 150 ms at 100 and 200). A gap between two beats longer than this ends the hold with `stalled` (ruling 100, ruling 103(b)) |
| timeout not above the interval | the control is disabled, with "The server reports a heartbeat timeout that is not longer than the heartbeat interval. Jogging is unavailable." for the jog buttons and "The server reports a heartbeat timeout that is not longer than the heartbeat interval. Going to a point is unavailable." for `goto-run` |
| end | exactly one `motion_stop` with the release reason, for a hold whose `motion_start` was sent; none otherwise |

**Every way a hold ends.** The first of these ends it; the name is the `reason` sent with
`motion_stop` (ruling 99, ruling 103(c)).

| Reason | When |
|---|---|
| `pointerup` | the primary button or the finger is released, also while another mouse button stays down |
| `pointercancel` | the browser cancels the pointer |
| `lostpointercapture` | the control loses the pointer capture |
| `left-window` | the pointer leaves the window |
| `blur` | the window loses focus |
| `hidden` | the document becomes hidden |
| `contextmenu` | a context menu is asked for |
| `pagehide` | the page is being left |
| `disabled` | the control becomes disabled (Stop latched, control lost, stale data, a state that does not allow motion) |
| `unmount` | the control is removed from the page (the robot selector changed, the panel went) |
| `aborted` | a dialog opened; the motion was refused or ended (`motion_state` `refused` or `ended`); a heartbeat could not be sent; the `motion_start` could not be sent |
| `stalled` | the gap between two heartbeats exceeded the stall limit |
| `callback-error` | an error in the page's own code during the hold |

- A hold that ended never restarts by itself. A new hold needs a new press.
- A second pointer or another mouse button never starts a hold and never keeps one alive.
- The held control stays enabled through its own motion (states `enabled_idle` and
  `streaming`); every other motion control is disabled while it is held.
- The page never sends a second `motion_start` for one press and never re-sends anything.
- The motion status of a panel is cleared when the control socket closes (ruling 100): once the
  socket is closed "Moving." can no longer be known to be true.

### 4.6 Pointer-only press controls

These controls react to a real pointer press only. Enter, Space, every other key, a script's
click and a click with no pointer press behind it do nothing on them (ruling 48). A press that a
key follows before its click is forgotten.

| Controls | A real press is |
|---|---|
| the step buttons | a pointer press of the primary button of the primary pointer, followed by its click. The window's guard (4.4) keeps out a press without focus |
| `drag-toggle`, `gripper-connect`, `gripper-home`, `gripper-open`, `gripper-close`, `gripper-force-apply` | the same, and the press and the click must be the user's own (trusted) and the document must have focus at the press |
| the confirm buttons of `confirm-drag` and `confirm-gripper-home` | the same as the row above, with the press on the confirm button itself and no key pressed since |
| `gripper-slider` | a pointer drag that began with such a press. A key on the focused slider changes nothing and sends nothing |

### 4.7 Dialogs

All confirmations use one shared dialog (`confirm-dialog`).

1. While a dialog is open everything but the dialog and the Stop region is inert.
2. Opening a dialog ends every hold in progress with `aborted`, before the dialog is drawn.
3. The focus starts on Cancel. Escape cancels. Cancelling is always possible and sends nothing.
4. **A dialog never closes by itself** (ruling 136(d)). A dialog that closes by itself lets the
   next press fall on what is under it. When the dialog's action is no longer possible the
   dialog stays: its confirm button is disabled, the reason is shown in `confirm-unavailable`,
   and only Cancel or Escape closes it (ruling 138).
5. A dialog closes when the operator confirms or cancels, and when its panel is removed from the
   page.
6. A dialog with a server token (`session.md` 7) shows the server's `message` as its text and
   sends the token once on confirm. The token's lifetime is the server's (`expires_in_s`,
   30 s), counted from when the page received it.
7. The dialogs for saving and re-teaching a point do not judge rest themselves: the
   server's answer at confirm decides (ruling 136(d)).

| Dialog (test id of its body) | Opened by | Title | Confirm button | Tone | Token | Confirm sends | Confirm by key |
|---|---|---|---|---|---|---|---|
| `confirm-enable` | `enable` | "Enable the arm?" | "Enable" | warning | `enable` | `POST /robots/{id}/enable` | yes |
| `confirm-drag` | `drag-toggle` | "Turn on drag mode?" | "Turn on drag mode" | warning | `drag_start` | `POST /robots/{id}/drag/start` | no (4.6) |
| `confirm-gripper-home` | `gripper-home` | "Home the gripper?" | "Home the gripper" | warning | `gripper_home` | `POST /robots/{id}/end-effector/home` | no (4.6) |
| `confirm-point-save` | `point-save` | "Save this position?" | "Save point" | default | none | `POST /robots/{id}/points` | yes |
| `confirm-point-rename` | `point-rename` | "Rename the point" | "Rename" | default | none | `PATCH /robots/{id}/points/{point}` with the name | yes |
| `confirm-point-reteach` | `point-reteach` | "Replace the stored position?" | "Re-teach" | warning | none | `PATCH /robots/{id}/points/{point}` with `reteach` | yes |
| `confirm-point-delete` | `point-delete` | "Delete the point?" | "Delete point" | warning | none | `DELETE /robots/{id}/points/{point}` | yes |
| (no test id) | `record-delete` | "Delete this recording?" | "Delete" | warning | none | `DELETE /robots/{id}/recordings/{name}` | yes |

When the confirm button is disabled, and the words shown (rulings 136(d), 138, 152(a), 152(b);
built by ruling 162(a)). The first row that applies gives the words.

| Dialog | Disabled when | Words in `confirm-unavailable` |
|---|---|---|
| every dialog with a token (`confirm-enable`, `confirm-drag`, `confirm-gripper-home`) | the token's lifetime has run out | "The confirmation has expired. Cancel and ask again." One rule for every dialog, Enable's included (ruling 162(a); browser test E27) |
| `confirm-enable` | this tab no longer holds control | the L words of 4.9, or "This tab no longer holds control." where there are none (browser test E63) |
| `confirm-drag` | this tab no longer holds control | the L words of 4.9, or "This tab no longer holds control." where there are none |
| `confirm-drag` | the state is `drag`, or the drag flag is on in another state | "Drag mode is already on." |
| `confirm-drag` | the toggle itself would be disabled (Stop set, the state, a motion, not at rest) | the toggle's own words (6.6) |
| `confirm-gripper-home` | this tab no longer holds control | the G words of 4.9, or "This tab no longer holds control." |
| `confirm-gripper-home` | Home itself would be disabled (Stop set, the state, not connected, not at rest) | Home's own words (6.7) |
| the four point dialogs | this tab no longer holds control | the P words of 4.9, or "This tab no longer holds control." |

**A latched Stop does not disable the confirm button of `confirm-enable` or of the four point
dialogs** (`confirm-point-save`, `confirm-point-rename`, `confirm-point-reteach`,
`confirm-point-delete`; ruling 152(a) and (b)). Enable under a latched Stop that is at rest is
allowed (rulings 9, 14, 142(a)) and the page offers the Enable button there; while the Stop
sequence still runs the server refuses it (`stop_in_progress`, or `not_at_rest` while the arm still
creeps: ruling 166(e)) and the refusal is shown in `control-error` (browser tests E61, E62). The
four point dialogs send nothing to the robot and the core allows them under a latch; ruling
132(b)'s sentence that they close at a latch is withdrawn for these four. The drag and
gripper-home dialogs are still disabled by a latched Stop, through the toggle's and Home's own
words (the rows above). Under a latched Stop of a robot, the robot's `power` is always available
(`core.md` 3.1).

A confirm pressed after the server's token has expired, where the page did not disable it in
time, is refused by the server; the page shows the server's message as any refusal (ruling 15)
and sends nothing again.

The limits form's review (6.4) is not a dialog: it is part of the panel, and its "Back" button
closes it.

### 4.8 One request, never repeated, never queued

1. Every control sends each request or message once. A refused or unanswered request is shown
   and never sent again by the page (`PLAN.md` item 22).
2. The page never queues a motion command, a lock message or any other command for later.
3. `GET` requests and socket connections may be retried. Nothing else is.
4. A refusal shows the server's `message`, in the place the column *Refusal shown in* of section
   5 names. When a request got no answer at all the page shows "The request failed." Logic
   never depends on a message's wording.

### 4.9 Disabled, with the reason

Every control the server would refuse is disabled, and the reason is shown in words near it.
The server remains the authority. The first row that applies gives the words.

**L: control of the robot.** Shown in `control-hint`, and in the banners where they offer a
button.

| | Condition | Words |
|---|---|---|
| L1 | `power` is not available | the capability's message, or "Not available" |
| L2 | the control socket is not open | "Not connected to the dashboard server" |
| L3 | the lock is this tab's but the server does not accept its requests yet | "Control is being set up for this tab." |
| L4 | this tab does not hold control | "Nobody has control: take control first" when the lock is free; "Another tab has control" otherwise |

**M: motion, for one of the capabilities `jog`, `step`, `goto`, `drag`.**

| | Condition | Words |
|---|---|---|
| M1 | the capability is not available | the capability's message, or "Not available" |
| M2 | the control socket is not open | "Not connected to the dashboard server" |
| M3 | any of L1 to L4 | the L words |
| M4 | no state yet, or the data is stale | "The robot is not reporting fresh data." |
| M5 | Stop is latched | "Stop is set. Clear Stop before moving the arm." |
| M6 | the arm was not enabled by this server session | "The arm was not enabled by this dashboard session. Enable it here first." |
| M7 | a joint has no limits configured | in the jog panel "Joint limits are not configured. Enter them below and restart the dashboard."; in the Points panel "Joint limits are not configured. Enter them in the Joint limits section of the Jog and steps panel and restart the dashboard." |

**B: busy.** Applies to a control that is not itself running a motion.

| | Condition | Words |
|---|---|---|
| B1 | an operation is pending | "An operation is in progress." |
| B2 | a motion is running | "A motion is running." |
| B3 | the state is not `enabled_idle` | "The robot is {state}. Moving needs it enabled and idle." |

`{state}` is the state's name with spaces for underscores; `drag` reads "in drag mode" (ruling
128).

**P: points.**

| | Condition | Words |
|---|---|---|
| P1 | `points` is not available | the capability's message, or "Not available" |
| P2 | the control socket is not open | "Not connected to the dashboard server" |
| P3 | any of L1 to L4 | the L words |
| P4 | no state yet, the data is stale, or the feedback is not fresh | "The robot is not reporting fresh data." |
| P5 | (save and re-teach only) the arm is not at rest | "The arm is not at rest." |

**G: gripper.**

| | Condition | Words |
|---|---|---|
| G1 | `gripper` is not available | the capability's message, or "Not available" |
| G2 | the control socket is not open | "Not connected to the dashboard server" |
| G3 | any of L1 to L4 | the L words |
| G4 | no state yet, the data is stale, or the feedback is not fresh | "The robot is not reporting fresh data." |
| G5 | Stop is latched | "Stop is set. Clear Stop before moving the arm." |
| G6 | an operation is pending | "An operation is in progress." |
| G7 | a motion is running | "A motion is running." |
| G8 | the gripper is being connected | "Connecting to the gripper." |
| G9 | the gripper is homing | "Homing." |

A control is also disabled while a request of its own panel is on its way. That has no words.

### 4.10 Errors are shown, and go when their cause goes

A panel's error message is removed when what it was about has changed (ruling 131(d)): the next
request of that panel; for the Points panel a new read of the list, or a change of control,
fresh data or rest; for the drag section a change of the state, the drag flag or control; for
the Gripper panel a change of the gripper's connection, homing, the state, the Stop latch or
control.

### 4.11 What the page never does by itself

| The page never | Because |
|---|---|
| sends a command that enables, disables, powers, moves or changes the robot without a press of the operator on the control for it | `CLAUDE.md` rule 1 |
| starts or continues a motion without a held pointer | 4.5 |
| sends `motion_start` twice for one press, or re-sends any request or message | 4.8 |
| retries a refused or unanswered command, or queues one | 4.8 |
| presses Connect gripper: not at load, not after a reconnect, not after a failure | ruling 117(a) |
| takes control, takes over or releases control without a press, except that the server gives the first tab control (`session.md` 5) | 6.3 |
| clears Stop, acknowledges external control or clears errors | 6.2, 6.3 |
| confirms a dialog, or closes one | 4.7 |
| turns drag mode on or off | 6.6 |
| sends anything to the gripper because a value changed on the page | 6.7 |
| saves, renames, re-teaches or deletes a point | 6.6 |
| starts or stops a recording, saves diagnostics, starts a self-test | 6.10 to 6.13 |
| sends a diagnostics file, a recording or anything else off the PC | paths are shown as text; the page offers no download and no upload |
| contacts any host but the one that served it | 3.1 |
| reads a key as a command | 4.3 |

What the page does by itself, and all of it: reads (`GET`), the two sockets and their
reconnects, pings, `selftest_report`, the plot subscription, one reload after a server restart
(3.2), deleting a plan it asked for and did not start, one request for a new plan after a go-to
ended short of the point (6.6; a plan moves nothing), and reading the list of points and of
recordings again.

## 5. The table of every control

One row per control: everything on the page that a person can press, hold, drag, choose or type
into. Readouts, notes and banners are in section 6. A control that the built page renders and
this table lacks, or the other way round, is a defect.

How to read the columns:

| Column | Meaning |
|---|---|
| Test id | the `data-testid`, on the control or on the element around it. The word none where the control has no test id of its own; the column *Kind* then says how to find it |
| Kind | what the control is, with its label |
| Sends | the request or the message, each sent once (4.8). The word nothing means that nothing leaves the page |
| Confirmation | the dialog between the press and the request, if any (4.7) |
| Activation | **hold**: hold-to-run (4.5). **pointer press only**, **pointer drag only**: 4.6. **press**: a click by the pointer or by a key on the focused button. **choose**, **type**, **drag**: as the kind says |
| Focus rule | **guarded**: a press without document focus does nothing (4.4). **exempt**: works at the first press. **free**: a text field or a drawing, outside the rule |
| Keyboard | **none**: no key operates it. **focused**: the browser's ordinary keys on the focused control (4.3). **typing**: text entry |
| Disabled when | the conditions, with the words of 4.9 by their letters, or the words themselves. The word never means that the control is always enabled while it is shown |
| Refusal shown in | where the server's `message` appears when the request is refused |
| Browser tests | the tests of `tests/e2e` that operate the control through the page (section 10). The word none means that no browser test operates it |

Requests of the Simulator panel are `POST /sim/{id}/control` with the operation named in the
row.

| Test id | Panel | Kind | Sends | Confirmation | Activation | Focus rule | Keyboard | Disabled when | Refusal shown in | Browser tests |
|---|---|---|---|---|---|---|---|---|---|---|
| `stop-button` | Stop region | button "STOP" with its caption (6.2); shown when at least one robot has `power` available | `POST /stop`, once; the server latches every robot whose `power` is available (`api.md` 5.4) | none | press; acts when the pointer goes down | exempt | focused | never | `stop-unconfirmed` (4.1) | E21, E22, E23, E29, E36, E37, E52, D2, D8, F1, G2, K3, E53, E58, E67, SK1, SK2 |
| `robot-select` | top bar | select "Robot"; present only with more than one robot | nothing; chooses the robot whose panels are shown (8) | none | choose | exempt | focused | never | none | E17, E57, E59, E64 |
| `theme-toggle` | top bar | three radio buttons "Auto", "Light", "Dark" | nothing; the choice is kept in the browser | none | choose | exempt | focused | never | none | E64 |
| `refusal-reload` | refusal page | button "Reload" | nothing; reloads the page | none | press | exempt | focused | never | none | E11 |
| `clear-stop` | Stop status banner | button "Clear Stop"; drawn only for a robot whose `power` is available (6.2) | `POST /robots/{id}/clear-stop` | none | press | guarded | focused | the Stop phase is not `at_rest` ("Clear Stop is available when the arm is at rest."); L; an operation pending; its own request pending | `clear-stop-error` | E21, E23, E36, E52, D2, F1, K3, E53 |
| `external-acknowledge` | external-control banner | button "Acknowledge" | `POST /robots/{id}/external-control/acknowledge` | none | press | guarded | focused | L; its own request pending | `external-error` | E26 |
| `lock-request` | Control | button "Take control"; shown when nobody holds the lock | control socket: `lock_request` | none | press | guarded | focused | L1, L2, L3 | `lock-message` | E24, D3, D4 |
| `lock-take-over` | Control | button "Take Over"; shown when another tab holds the lock | control socket: `take_over` | none | press | guarded | focused | L1, L2, L3 | `lock-message` | E23, D2, F1 |
| `lock-release` | Control | button "Release control"; shown when this tab holds the lock | control socket: `lock_release` | none | press | guarded | focused | L1, L2, L3 | `lock-message` | D4, E53 |
| `power-on` | Control | button "Power On" | `POST /robots/{id}/power-on` | none | press | guarded | focused | L; a request of the panel or an operation pending; the state is not `powered_off` (`control-hint-power-on`, 6.3) | `control-error` | E21, E23, E25 |
| `enable` | Control | button "Enable" | `POST /robots/{id}/confirmations` with action `enable`; on confirm `POST /robots/{id}/enable` with the token | `confirm-enable` | press | guarded | focused | L; a request of the panel or an operation pending; the state is not one of `disabled`, `enabled_unclaimed`, `paused`, `stop_latched` (`control-hint-enable`, 6.3) | `control-error` | E20, E21, E23, E25 to E29, F1 |
| `disable` | Control | button "Disable" | `POST /robots/{id}/disable` | none | press | exempt | focused | L; a request of the panel or an operation pending; the state is not one of `error`, `external_control`, `enabled_unclaimed`, `enabled_idle`, `paused`, `stop_latched` (`control-hint-disable`, 6.3) | `control-error` | E20, E21, E23, E29, F1, E53 |
| `clear-errors` | Control | button "Clear Errors" | `POST /robots/{id}/clear-errors` | none | press | guarded | focused | L; a request of the panel or an operation pending; the state is not `error` (`control-hint-clear-errors`, 6.3) | `control-error` | E21, E23, E25 |
| `speed-slider` | Control | slider "Dashboard move speed", 5 to 100 % in steps of 1 | `PUT /robots/{id}/speed` with the fraction, once, when the pointer or the key is released and the value is not the one last sent | none | drag | guarded | focused: the arrow keys change it; sent when the key is released | L; a request of the panel pending | `control-error`; the slider returns to the server's value | E21, F1, G5 |
| `payload-mass`, `payload-cx`, `payload-cy`, `payload-cz` | Control | four number fields "Mass (kg)", "Centre x (mm)", "Centre y (mm)", "Centre z (mm)" | nothing | none | type | free | typing | L; a request of the panel pending | none | none |
| `payload-save` | Control | button "Save" | `PUT /robots/{id}/config/payload`; nothing goes to the robot | none | press | guarded | focused | L; a request of the panel pending | `control-error`; a field that is not a number: `payload-problem`, nothing sent | E21 |
| `jog-jN-minus`, `jog-jN-plus` | Jog and steps | hold-to-run buttons, two per joint | control socket: `motion_start` (`joint_jog`, the joint, the direction), `motion_heartbeat`, `motion_stop` with the reason | none | hold | guarded | none | M for `jog`; the timing rule of 4.5; "A step is being planned."; B; another jog button is held. The held button itself: M, the timing rule, or a state other than `enabled_idle` and `streaming` | `motion-status` | E30, E31, E32, E36 to E40, X1, X3, D1, F1, E53 |
| `step-frame` | Jog and steps | two radio buttons "Base" (the default), "Gripper" | nothing; the frame of the next step | none | choose | guarded | focused | a step is being planned | none | E34 |
| `step-size-linear` | Jog and steps | three radio buttons: 1, 5, 10 mm (1 is the default) | nothing; the size of the next linear step | none | choose | guarded | focused | a step is being planned | none | E33, E34, E35 |
| `step-size-angular` | Jog and steps | two radio buttons: 1, 5 deg (1 is the default) | nothing; the size of the next angular step | none | choose | guarded | focused | a step is being planned | none | none |
| `step-x-minus`, `step-x-plus`, `step-y-minus`, `step-y-plus`, `step-z-minus`, `step-z-plus`, `step-rx-minus`, `step-rx-plus`, `step-ry-minus`, `step-ry-plus`, `step-rz-minus`, `step-rz-plus` | Jog and steps | twelve buttons | `POST /robots/{id}/plans` (`cartesian_step`: frame, axis, direction, step); `GET /robots/{id}/plans/{plan}` every 100 ms for 2 s at most; when ready, control socket `motion_start` (`plan`); a plan that is not started is removed with `DELETE /robots/{id}/plans/{plan}` | none | pointer press only | guarded | none | M for `step`; B; "A step is being planned."; a jog button is held | `plan-refusal`, `plan-status`; a refused start in `motion-status` | E33, E34, E35, E37, E39, F1 |
| `limits-toggle` | Jog and steps | button "Show" or "Hide"; present only when every joint has limits | nothing; shows or hides the limits form | none | press | exempt | focused | never | none | F1 |
| `limits-jN-lower`, `limits-jN-upper` | Jog and steps | number fields "Lower (deg)", "Upper (deg)", two per joint | nothing | none | type | free | typing | never | none | the limits tests of `phase3-layout-limits.spec.ts` and `phase3-jog.spec.ts` |
| `limits-save` | Jog and steps | button "Save" | nothing; checks the fields and opens the review `limits-confirm` | none | press | guarded | focused | neither `jog` nor `step` can be reached in this phase (the capability's message); L; a save on its way; the review is open | a field problem in `limits-problem` | the limits test of `phase3-layout-limits.spec.ts` |
| `limits-confirm-save` | Jog and steps | button "Confirm and save", in the review | `PUT /robots/{id}/config/joint-limits` with two numbers per joint; nothing goes to the robot | it is the confirmation | press | guarded | focused | as `limits-save`, the open review apart | `limits-problem` | the limits test of `phase3-layout-limits.spec.ts` |
| `limits-confirm-back` | Jog and steps | button "Back", in the review | nothing; closes the review | none | press | exempt | focused | never | none | none |
| none | 3D view | button "Reset view" in `panel-viewer` | nothing; puts the camera back | none | press | exempt | focused | until the model is loaded | none | none |
| none | 3D view | the drawing in `panel-viewer`: drag to orbit, right-drag to pan, wheel to zoom | nothing | none | drag | free | none | never | none | none |
| `drag-toggle` | Points | button "Turn drag mode on", "Turn drag mode off" or "Drag mode is on"; shown when `drag` is implemented | on: `POST /robots/{id}/confirmations` with action `drag_start`; on confirm `POST /robots/{id}/drag/start` with the token. Off: `POST /robots/{id}/drag/stop` | `confirm-drag`, for turning on only | pointer press only | guarded | none | 6.6 | `drag-error` | D1 to D8, F1, L50, E53 |
| `point-name` | Points | text field "Point name" | nothing | none | type | free | typing | never | none | P1, P2, D1 |
| `point-save` | Points | button "Save" | nothing; opens the dialog, whose confirm sends `POST /robots/{id}/points` with the name | `confirm-point-save` | press | guarded | focused | P1 to P5; the name is empty (`point-name-hint`: "Type a name for the point.", beside the button, 6.6); a request of the panel pending | `point-error` | P1, P2, P3, D1, L50 |
| `point-plan-joint`, `point-plan-linear` | Points | buttons "Check joint path", "Check linear path" on each row; shown when `goto` is implemented | `POST /robots/{id}/plans` (`goto_point`: the point, the path); a plan shown before and not started is removed with `DELETE /robots/{id}/plans/{plan}`; while it is planned, `GET /robots/{id}/plans/{plan}` every 250 ms | none | press | guarded | focused | P1 to P4; M for `goto`; B; `goto-run` is held; a request of the panel pending; the row's frames differ or the point is outside the limits (`point-plan-hint`) | `goto-refusal` | D1, F1, F2, G1 to G7, L50, P3, P5, E53 |
| `point-rename` | Points | button "Rename" on each row | nothing; opens the dialog, whose confirm sends `PATCH /robots/{id}/points/{point}` with the name | `confirm-point-rename` | press | guarded | focused | P1 to P4; a request of the panel pending | `point-error` | G3, P3 |
| `point-rename-input` | Points | text field "New name", in the rename dialog | nothing | none | type | free | typing | never | a name the page refuses in `point-rename-problem` | G3, P3 |
| `point-reteach` | Points | button "Re-teach" on each row | nothing; opens the dialog, whose confirm sends `PATCH /robots/{id}/points/{point}` with `reteach` | `confirm-point-reteach` | press | guarded | focused | P1 to P5; a request of the panel pending | `point-error` | P3 |
| `point-delete` | Points | button "Delete" on each row | nothing; opens the dialog, whose confirm sends `DELETE /robots/{id}/points/{point}` | `confirm-point-delete` | press | guarded | focused | P1 to P4; a request of the panel pending | `point-error` | P3 |
| `goto-run` | Points | hold-to-run button "Hold to run" or "Hold to continue"; shown when `goto` is implemented | control socket: `motion_start` (`plan`, the plan of the card), `motion_heartbeat`, `motion_stop` with the reason | none | hold | guarded | none | there is no ready plan (with no plan card shown, `goto-hint` beside the button: "No path is ready. Check a path to a saved point first."; otherwise the card says why, 6.6); M for `goto`; the timing rule of 4.5; B. While held: M, the timing rule, or a state other than `enabled_idle` and `streaming` | `goto-status` | G1 to G5, G7, D1, F1, F2, L50, E53 |
| `gripper-connect` | Gripper | button "Connect gripper"; shown while the gripper's connection is not `ok` | `POST /robots/{id}/end-effector/connect` | none | pointer press only | guarded | none | G1 to G9; the state is not `disabled` or `enabled_unclaimed` (6.7); a request of the panel pending | `gripper-error` | K1, K4, K7, E52, F1, E53 |
| `gripper-home` | Gripper | button "Home" | `POST /robots/{id}/confirmations` with action `gripper_home`; on confirm `POST /robots/{id}/end-effector/home` with the token | `confirm-gripper-home` | pointer press only | guarded | none | G1 to G9; the command conditions of 6.7; "The arm is not at rest."; a request of the panel pending | `gripper-error`; a failed home in `gripper-home-result` | K1, K2, K5, K6, K8, F1, E53 |
| `gripper-open` | Gripper | button "Open" | `POST /robots/{id}/end-effector/move` with opening 1000 | none | pointer press only | guarded | none | G1 to G9; the command conditions of 6.7; "The gripper has not been homed. Home it first."; a request of the panel pending | `gripper-error` | K1, K2, K3, K5, K7, K8, E53 |
| `gripper-close` | Gripper | button "Close" | `POST /robots/{id}/end-effector/move` with opening 0 | none | pointer press only | guarded | none | as `gripper-open` | `gripper-error` | K1, K2, K3, K8, F1, E53 |
| `gripper-slider` | Gripper | slider "Position (0 closed, 1000 open)" | `POST /robots/{id}/end-effector/move` with the value: one every 250 ms at most while it is dragged (the newest value), and the last value once at the release unless it was the one last sent | none | pointer drag only | guarded | none | as `gripper-open`, the pending request apart | `gripper-error` | K1, K2, K3, K6, K7, K8 |
| `gripper-force` | Gripper | text field "Force (20 to 100 %)" | nothing | none | type | free | typing | G1 to G9; the command conditions of 6.7 | none | K1, K2 |
| `gripper-force-apply` | Gripper | button "Apply" | `PUT /robots/{id}/end-effector/force` with the percent | none | pointer press only | guarded | none | G1 to G9; the command conditions of 6.7; the box does not hold a whole number from 20 to 100, an empty box included (`gripper-force-hint`: "Enter a whole number from 20 to 100.", 6.7); a request of the panel pending | `gripper-error` | K2, K8 |
| `alarm-refresh` | Status | button "Refresh alarms" | `POST /robots/{id}/alarms/refresh` | none | press | guarded | focused | never | an alert beside the button | E07 |
| none | Plots | on each of the four plots: one legend button per joint, which shows or hides that series | nothing | none | press | exempt | focused | never | none | none |
| none | Plots | on each of the four plots: button "Table view" or "Chart view" | nothing | none | press | exempt | focused | never | none | none |
| none | Plots | on each plot in table view: button "Refresh" | nothing; takes a new snapshot of the values | none | press | exempt | focused | never | none | none |
| `record-label` | Recording | text field "Label (optional)", 32 characters at most | nothing | none | type | free | typing | a recording is running | "Use 1 to 32 letters, digits, - or _." under the field | E08, E17 |
| `record-start` | Recording | button "Start recording" | `POST /robots/{id}/recordings` with the label, or null | none | press | guarded | focused | a recording is running; its own request pending; the label is not valid; `record` is not available (the capability's message) | the banner "Recording request failed" | E08, E17, E18, E31 |
| `record-stop` | Recording | button "Stop recording" | `POST /robots/{id}/recordings/stop` | none | press | guarded | focused | no recording is running; its own request pending | the banner "Recording request failed" | E08, E17, E18, E31 |
| `record-delete` | Recording | button "Delete" on the row of each finished recording | nothing; opens the dialog, whose confirm sends `DELETE /robots/{id}/recordings/{name}` | the dialog "Delete this recording?" | press | guarded | focused | never | the banner "Recording request failed" | E08, X1 |
| `log-filter` | Log | two radio buttons "All", "Warnings and errors" | nothing | none | choose | exempt | focused | never | none | E64 |
| `log-exchanges` | Log | switch "Hide exchanges", reading "hidden" or "shown" | nothing | none | press | exempt | focused | never | none | F1 |
| none | Log | button "Jump to newest" in `panel-log`; shown when the list is not at its newest entry | nothing; scrolls to the newest entry | none | press | exempt | focused | never | none | none |
| `diagnostics-note` | Diagnostics | text field "Note (optional)", 500 characters at most | nothing | none | type | free | typing | never | none | E09 |
| `diagnostics-save` | Diagnostics | button "Save diagnostics" | `POST /diagnostics` with the note, or null | none | press | guarded | focused | its own request pending | the banner "Diagnostics could not be saved" | E09, E11, E40 |
| `selftest-run` | Self-test | button "Run 60 s self-test" | `POST /selftest` with a duration of 60 s | none | press | guarded | focused | a self-test is running or being started | the banner "The self-test could not start" | none (E10 starts its test through the API) |
| `sim-demo-motion` | Simulator | switch "Demo motion" | `demo_motion`, on or off | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-leave-tcp-mode` | Simulator | switch "Leave TCP mode" | `set_fault` `tcp_mode`: `error_reply`, or `none` | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-alarm` | Simulator | switch "Raise alarms" | `set_alarms`: controller 17 and servo joint 3 id 10, or none | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-unplug` | Simulator | switch "Unplug the cable" | `set_listening` for both ports, then `drop_connections` for both | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-pause-feedback` | Simulator | switch "Pause feedback 0.15 s" | `set_fault` `feedback_pause_s`: 0.15, or 0 | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-drop-dashboard` | Simulator | button "Drop dashboard connection" | `drop_connections` for the dashboard port | none | press | guarded | focused | never | the banner "Simulator request failed" | K1 |
| `sim-drop-feedback` | Simulator | button "Drop feedback connection" | `drop_connections` for the feedback port | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-estop-press` | Simulator | button "Press the E-stop"; shown when `power` is implemented | `press_estop` | none | press | guarded | focused | never | the banner "Simulator request failed" | E25 |
| `sim-estop-release` | Simulator | button "Release the E-stop"; shown when `power` is implemented | `release_estop` | none | press | guarded | focused | never | the banner "Simulator request failed" | E25 |
| `sim-external-disable` | Simulator | button "Disable from outside"; shown when `power` is implemented | `set_power`: powered, not enabled | none | press | guarded | focused | never | the banner "Simulator request failed" | E26 |
| `sim-external-speed` | Simulator | button "Change speed from outside"; shown when `power` is implemented | `set_speed_ratio` 77 | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-drift` | Simulator | switch "Arm drifts"; shown when `power` is implemented | `set_joint_speeds`: joint 1 at 5 deg/s, or all zero | none | press | guarded | focused | never | the banner "Simulator request failed" | E22, E29 |
| `sim-stop-ignored` | Simulator | switch "Robot ignores reset and disable"; shown when `power` is implemented | `set_fault` `reset_ignored` and `set_fault` `disable_ignored` | none | press | guarded | focused | never | the banner "Simulator request failed" | E22, E29 |
| `sim-gripper-width` | Simulator | text field "Object width (0 to 1000)", starting at 400; shown with an end effector | nothing | none | type | free | typing | never | none | none |
| `sim-gripper-object` | Simulator | button "Place an object between the jaws"; shown with an end effector | `set_gripper_object` with the width | none | press | guarded | focused | the width is not a whole number of four digits at most | the banner "Simulator request failed" | none |
| `sim-gripper-remove` | Simulator | button "Remove the object"; shown with an end effector | `set_gripper_object` with no width | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-gripper-reset` | Simulator | button "Power-cycle the gripper"; shown with an end effector | `reset_gripper` | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| `sim-gripper-silent` | Simulator | switch "Gripper does not answer"; shown with an end effector | `set_fault` `gripper_silent`: `error`, or `off` | none | press | guarded | focused | never | the banner "Simulator request failed" | K4 |
| `sim-hand-move` | Simulator | switch "Hand moves the arm slowly (drag mode)"; shown when `points` is implemented | `set_joint_speeds`: joint 1 at 3 deg/s, or all zero | none | press | guarded | focused | never | the banner "Simulator request failed" | D1, E53 |
| `sim-hand-fast` | Simulator | switch "Hand moves the arm fast (drag mode)"; shown when `points` is implemented | `set_joint_speeds`: joint 1 at 90 deg/s, or all zero | none | press | guarded | focused | never | the banner "Simulator request failed" | D7 |
| `sim-frame-change` | Simulator | switch "Change the active tool frame"; shown when `points` is implemented | `select_frames`: user 0 and tool 1, or tool 0 | none | press | guarded | focused | never | the banner "Simulator request failed" | none |
| none | every dialog | button "Cancel" in `confirm-dialog` | nothing; closes the dialog | none | press | exempt | focused; Escape does the same | never | none | E29, E52, F1 |
| none | every dialog | the confirm button in `confirm-dialog`, with the label of 4.7 | the request of 4.7 | it is the confirmation | press; pointer press only in `confirm-drag` and `confirm-gripper-home` | guarded | focused; none in `confirm-drag` and `confirm-gripper-home` | 4.7 | where the opening control's refusals are shown | E20, E27, E52, D1, D6, F1, K2, P1, P3 |

Two parts of the page scroll and take the keyboard focus for that, and send nothing: the list of
saved points (`point-list`) and the log's list.

## 6. The panels

Each panel is drawn for the robot the selector shows. Its state belongs to that robot and is
dropped when the selector changes (8).

### 6.1 Top bar and banners

| Element | Test id | Content |
|---|---|---|
| title | none | "CR3 Dashboard" |
| server link | `topbar-server` | a pill "Server connected" or "Server not connected"; `data-state` is `open` or `closed`, from the telemetry socket |
| robot state | `topbar-state` | a pill with an icon and the state's name with spaces for underscores; `data-state` is the state's name. Colour role: good for `enabled_idle`, `streaming`, `drag`, `queue_move`; warning for `disabled`, `powered_off`, `powering_on`, `enabled_unclaimed`, `paused`, `stop_latched`, `external_control`; critical for `error`, `wrong_robot`; serious for `disconnected`, `not_in_tcp_mode` |
| state message | `topbar-message` | the server's `message` for the state |
| robot mode | `topbar-mode` | "Mode {number} {name}"; `data-stale` |
| speed ratio | `topbar-speed-ratio` | "Robot speed ratio {n}%", the controller's own value (ruling 23); `data-stale` |
| control holder | `topbar-control` | "Monitoring only" when `power` is not implemented or not available; else "You have control", "Control is being set up for this tab.", "Controlled by {label}" (with "another tab" when the server gives no label) or "Nobody has control"; `data-you-hold` |
| simulated badge | `topbar-sim` | "Simulated robot", only for a simulated robot |
| robot selector | `robot-select` | section 5 |
| a robot that is not selected and needs attention | `robot-other-state`, `data-robot` the robot's id | one line per robot other than the selected one, next to the selector and before it, shown while that robot's state is `error`, `stop_latched`, `external_control` or `disconnected`, or its Stop phase is `estop_required` (ruling 152(e), built by ruling 162(a)): a warning icon, then "{name}: {words}", where `{words}` is the state's name with spaces for underscores when the state is one of those four, and the words of `STOP_PHASE_WORDS` for `estop_required` ("The arm has not stopped: press the emergency stop button") when that phase is up; when both hold, the two are joined by "; " (the state first). Nothing is shown for a robot for which neither holds, and nothing for the selected robot (its own top bar says it). Browser test E56 |
| theme | `theme-toggle` | section 5. "Auto" follows the operating system |

A status is never shown by colour alone: it always carries an icon and a word.

| Banner | Test id | Shown while | Words |
|---|---|---|---|
| connection | `banner-connection` | the phase is `reconnecting` | "Connection to the dashboard server lost. Reconnecting." |
| robot state | `banner-robot` | the state is `disconnected`, `not_in_tcp_mode`, `wrong_robot` or `external_control` | the server's `message` for the state |
| external control | `banner-external`, `data-reason` | the external latch is set (`power` implemented; the latch needs an Enable of this session, so `power` is then available) | "Something other than this dashboard changed the robot ({detail}). The dashboard is read-only until you acknowledge this and enable again."; `{detail}` from `EXTERNAL_REASON_WORDS` (7), or "something changed". Below it the L words when this tab does not hold control, and `external-error` |
| Stop status | `stop-status` | the Stop latch is set; drawn only for a robot whose `power` is available (6.2; ruling 167(b)) | 6.2 |

Neither of the two speed settings is ever labelled with the bare word speed (ruling 23): the
controller's value is "Robot speed ratio", the dashboard's setting is "Dashboard move speed".

### 6.2 Stop region, Stop status, the E-stop instruction

**Stop region** (`stop-region`). A robot is *stoppable* when its `power` capability is available
(implemented and unlocked; a simulated robot always is), and only a stoppable robot has a Stop
latch (`core.md` 3.1; BOARD.md ruling 167). `{n}` is the number of stoppable robots and `{m}`
the number of robots of the server; `{stoppable names}` and `{other names}` are the robots'
names, the stoppable ones and the others, each list in configuration order joined by ", ".

| When | Content |
|---|---|
| no robot is stoppable (`{n}` is 0) | no button; the text "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." |
| every robot is stoppable (`{n}` equals `{m}`, one robot included) | `stop-button`: the word "STOP" with the caption "all robots"; its accessible name "Stop all robots"; its hidden description "Software stop. The physical E-stop is the safety device." |
| some robots are stoppable and some are not (robots mixed) | `stop-button`: the word "STOP" with the caption "{n} of {m} robots" (for example "1 of 2 robots"); its accessible name "Stop {n} of {m} robots"; its hidden description "Software stop for {stoppable names} only; {other names} can be stopped only with the physical E-stop. The physical E-stop is the safety device." |
| whenever the button is shown | `stop-unconfirmed` when the server did not answer (4.1) |

The button's title is "Software stop. The physical E-stop is the safety device." in every case
(4.2). The caption never says "all robots" unless every robot is stoppable (ruling 167(b)).
Stoppable is read from the bootstrap's capability descriptors (`available` of `power`), which are
fixed for the life of the server (`api.md` 8); the caption and the description therefore do not
change while the page is open.

**For a robot that is not stoppable the page draws no Stop part at all**: no Stop status banner,
no Clear Stop, no E-stop instruction, and no Stop words in the Control panel (ruling 167(b)). Its
top bar reads "Monitoring only" (6.1), and the physical E-stop is named for it: by the Stop
region's text when no robot is stoppable, by the button's hidden description with robots mixed.
Since such a robot is never latched (`core.md` 3.1), none of these parts could be shown for it
anyway; the rule says the page does not draw them from a state it does not expect.

**Stop status** (`stop-status`, with `data-phase` and `data-cause`), a warning banner, drawn only
for a stoppable robot.

| Part | Words |
|---|---|
| title | "Stop is set because {cause}." with `{cause}` from `STOP_CAUSE_WORDS` (7); "Stop is set." when the server names no cause |
| phase | the words of `STOP_PHASE_WORDS` (7) for the phase; "Waiting for the arm." while the server names no phase |
| while the phase is not `at_rest` | "Clear Stop is available when the arm is at rest." |
| at rest, this tab not in control | the L words |
| button | `clear-stop` (section 5); its refusal in `clear-stop-error` |

**The E-stop instruction** (`estop-overlay`). While a robot's Stop phase is `estop_required` the
page is covered, except the Stop region, by: the title "Press the emergency stop button"; the
robot's name when the server has more than one robot; and "The arm has not stopped. Press the
emergency stop button now. The dashboard's Stop did not stop it." Everything under it is out of
reach of the pointer and the keyboard: the focus is moved off whatever is under it. It goes
when the phase moves on. It is drawn for every stoppable robot, not only the selected one, and
for no other robot (ruling 167(b)): a robot that is not stoppable has no Stop sequence and never
reaches `estop_required`, and the instruction never covers the page for it.

### 6.3 Control (`panel-control`, title "Control")

From the top: the lock button and `lock-message` (together `lock-row`); Power On, Enable,
Disable, Clear Errors;
`control-hint` (the L words); the four state hints `control-hint-power-on` to
`control-hint-clear-errors` (below); `control-error` (the last refusal of a request of this panel, a
warning banner); the operation status; the speed; the payload.

| Element | Test id | Content |
|---|---|---|
| lock refusal | `lock-message` | the server's message for this tab's last refused lock request |
| why a button of the row is disabled | `control-hint-power-on`, `control-hint-enable`, `control-hint-disable`, `control-hint-clear-errors` | shown only while `control-hint` shows nothing (none of L1 to L4 applies), one line for each of the four buttons that its state rule disables (ruling 152(f), built by ruling 162(a)), in the order Power On, Enable, Disable, Clear Errors, below the row, as one block with a gap of `--space-1` between its lines (class `control-hints`; BOARD.md ruling 170: with the panel's ordinary gap between them the Control panel was 103 px taller and pushed the 3D view out of a 1920 by 1080 window): "The robot is not reporting fresh data." while no state has arrived; else "An operation is in progress." while an operation is pending (on all four lines); else, for a button whose states do not include the present one, "The robot is {state}. {Button} needs the robot to be {states}.", with `{state}` the state's words (`stateWords`, 7.1), `{Button}` the button's label ("Power On", "Enable", "Disable", "Clear Errors") and `{states}` the words of the states the button allows (the lists of section 5), joined by ", " with " or " before the last. For example: "The robot is enabled idle. Enable needs the robot to be disabled, enabled unclaimed, paused or stop latched." A button disabled only because a request of the panel is on its way has no line |
| operation, pending | `operation-status` with `data-pending` `true` and `data-kind` | the words of `OPERATION_WORDS` (7), a bar of the time used against the operation's timeout (`operation-progress`), and "up to {n} s" |
| operation, last result | `operation-status` with `data-pending` `false`, `data-result`, `data-code` | "No operation yet."; or "{name} succeeded."; or "{name} failed: {code words}." with the name from `OPERATION_NAMES` and the code through `codeWords` (7) |
| speed read-back | `speed-readout`, `data-fraction` | "{p} %: joints up to {a} deg/s, tool up to {b} mm/s": the server's answer, or the caps of the bootstrap times the fraction while none has arrived |
| payload | `payload-section` | the title "Payload"; `payload-configured`: "Configured: {m} kg at ({x}, {y}, {z}) mm"; `payload-reported`: "Reported by the robot: " and the same form, or "not known yet"; the four fields and Save; `payload-note`: "Takes effect when the dashboard is restarted."; `payload-problem`: "Enter a number in every field."; `payload-saved`: "Saved." and the note |

Rules:

- Under a latched Stop the page offers exactly what the command table of `core.md` 7.3 allows:
  Clear Stop, Enable, Disable, the speed, and saving the payload, which sends nothing to the
  robot. Power On and Clear Errors are disabled (ruling 9, ruling 14), each with its state hint.
  The Enable dialog under a latch follows 4.7: its confirm button stays enabled.
- The Control panel is shown when `power` is implemented; when `power` is not available its
  controls are disabled with L1 and it shows no Stop part: Stop and Clear Stop exist only for a
  stoppable robot (6.2; ruling 167(b)).
- The speed slider follows the server's value except while this tab is moving it. A refused or
  unanswered change puts the server's value back and is not sent again.
- Enable asks the server for a confirmation and shows the server's text, which names the payload
  that will be sent with the command. The dialog follows 4.7.
- The server gives the first tab control by itself (`session.md` 5). The page never asks for it
  without a press.

### 6.4 Jog and steps (`panel-jog`, title "Jog and steps")

Shown when `jog` or `step` is implemented. Four sections: joint jog, Cartesian steps, the motion
status, the joint limits.

**Joint jog** (`jog-section`, title "Joint jog").

| Element | Test id | Content |
|---|---|---|
| note | none | "Hold a button to move a joint. The motion stops when you let go." |
| what is in force | `jog-in-force` | `jog-tool-reach`: "Tool reach in use: " and the reach in mm, or "unknown"; `jog-calibration` with `data-applied`: "Motion calibration: " and "applied", "provisional" or "unknown"; `jog-speed-basis`: "Jog speeds below are at Dashboard move speed" and the percent |
| per joint | `jog-jN-minus`, `jog-jN-plus`, `jog-speed-jN` | the joint's name; the two buttons, labelled with the joint and a minus or a plus sign; the joint's jog speed in deg/s at the present Dashboard move speed (`data-deg-s`), or "speed unknown" |
| reason | `jog-hint` | why the buttons are disabled (section 5) |

**Cartesian steps** (`step-section`, title "Cartesian steps").

| Element | Test id | Content |
|---|---|---|
| frame, sizes | `step-frame`, `step-size-linear`, `step-size-angular` | section 5; each carries its value in `data-value` |
| step buttons | `step-x-minus` to `step-rz-plus` | six rows X, Y, Z, Rx, Ry, Rz, a minus and a plus button each |
| note | `mouse-only-note` | "Steps and jogging need the mouse or touch. Keys do not move the arm." |
| reason | `step-hint` | why the buttons are disabled |
| plan | `plan-status` with `data-status` | the table below |
| refusal | `plan-refusal` with `data-code` | the server's message for a refused plan or a failed request |

One press of a step button is one plan and at most one motion: the page asks for the plan,
reads it every 100 ms, and starts it with one `motion_start` when it is ready within 2 s and
the panel still allows a motion. Otherwise it removes the plan and says so. A step needs no
held pointer once started; it is short by its size.

| `data-status` | Words |
|---|---|
| `none` | "No step planned yet." |
| `planning` | "Planning the step." |
| `ready` | "Plan {status}" and, when the plan has a summary, ": {d} s at {v} mm/s tool speed" |
| `refused` | "The step was refused." |
| `error` | "The step could not be planned." |
| `not_ready` | "The step was not ready in time. Click the step button again."; for a void plan the one sentence of every void plan, "The plan is no longer valid: {reason}. Ask for a new one." (7.6; ruling 152(d), built by ruling 162(a)) |

**Motion status** (`motion-status`, with `data-status`, `data-end-reason`, `data-code`).

| State of the last motion | Words |
|---|---|
| none yet, or the control socket closed since | "No motion yet." |
| `started` | "Moving." |
| `stopping` | "Stopping." |
| `refused` | the server's message, or "The motion was refused." |
| `ended` | the words of `END_REASON_WORDS` (7) for the end reason, or "Ended." |

**Joint limits** (`limits-section`, title "Joint limits"). The form is shown while any joint has
no limits configured, and otherwise on request (`limits-toggle`).

- A joint with no limits configured starts with empty fields: nothing is pre-filled from the
  model's ceilings, and every field must be typed (ruling 98). A configured joint shows its
  limits.
- The form reads "Enter the soft limits read in DobotStudio Pro, in degrees. No motion is
  possible until they are configured."
- Save checks the fields in the page. A problem is shown in `limits-problem` and nothing is
  sent: "Enter a number for both limits of {joint}."; "{joint}: the lower limit must be below
  the upper limit."; "{joint}: limits must stay within {low} to {high} deg." (the model's
  ceilings).
- Then the review (`limits-confirm`) shows every joint's two numbers back under "These limits
  will be saved. Check every number against DobotStudio Pro.", with "Confirm and save" and
  "Back". Editing a field closes the review.
- Only "Confirm and save" sends. It writes the configuration file; nothing goes to the robot.
  `limits-note` reads "Takes effect when the dashboard is restarted."; after a save
  `limits-saved` reads "Saved." and the note.
- `limits-hint` gives the reason Save is disabled.

### 6.5 3D view (`panel-viewer`, title "3D view")

Shown when the robot's `ui_model` is one the build contains. The arm is posed from every state
with fresh feedback and keeps its pose otherwise, under the badge `viewer-stale`. The drawing
is 300 px high.

| Element | Test id | Content |
|---|---|---|
| model check | `viewer-model-check` with `data-status`, `data-error-mm` | every 0.5 s, the distance between the model's flange and the reported tool position: "Model check: {e} mm ({status})" with `ok` up to 1.0 mm and `warning` above; "Model check: not comparable" when the active user or tool index is not 0 or there is no data |
| loading | none | "Loading robot model…" |
| no WebGL | none | a banner "3D view unavailable"; the joint values are still shown as numbers elsewhere |
| model error | none | a banner "Robot model failed to load" with the reason |
| help | none | "Drag: orbit · Right-drag: pan · Wheel: zoom" |

### 6.6 Points (`panel-points`, title "Points")

Shown when `points` is implemented. From the top, in the order of teaching: drag mode, save, go
to a point, the saved points. The list is the only part that grows and comes last (ruling
133(a)).

**Drag mode** (`drag-section`, title "Drag mode"; shown when `drag` is implemented).

| Condition | Toggle | Other |
|---|---|---|
| the state is `drag` | "Turn drag mode off", `data-on` `true`; disabled only by L or "An operation is in progress." | `drag-note`: "Drag mode is on: the arm moves freely under your hand. Stop turns it off." |
| drag mode this session did not start: the state is `external_control` with the reason `drag_started_elsewhere`, or with the latched reason `drag_started_during_session` while the drag flag is still on (ruling 128) | "Turn drag mode on", disabled, with its reason in `drag-hint` | `drag-foreign`, an alert with the two sentences of `core.md` 7.6 by the rule there (ruling 167(c)): "The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off." where the robot's `power` and `drag` capabilities are both implemented and unlocked (Stop then sends `StopDrag()`); otherwise "The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot." The page decides it from the bootstrap's capability descriptors, as the server decides its message; the two must be changed together. Once drag mode has ended only the external-control banner remains |
| the drag flag is on in any other state (ruling 136(e), ruling 138) | "Drag mode is on", disabled, shown as pressed; decided by the flag whether or not the feedback is fresh | `drag-other-state`, an alert in place of the hint: "Drag mode is on while the robot is {state}: keep a hand on the arm. If it does not turn off, use the physical E-stop." |
| otherwise | "Turn drag mode on"; disabled with the first of: M for `drag`; B1; B2; "The robot is {state}. " and "Drag mode needs the arm enabled and idle."; "The arm is not at rest." | the reason in `drag-hint` |

The toggle is also disabled while a request of the section is on its way.

`drag-state` always reads one of these, followed by "The mouse or touch operates this control.
Keys do not.":

| Sentence | When |
|---|---|
| "Drag mode is on." | the drag flag of the newest feedback is on, fresh or not |
| "Drag mode is off." | fresh feedback shows the flag off, and the page's own data is not stale |
| "Drag mode: unknown (no fresh data)." | otherwise |

The sentence comes from the drag flag, never from the state: `drag` is outranked in the
server's derivation by a disconnect, an alarm, the external latch, disabled and a latched Stop
(ruling 131(b), ruling 132(b), ruling 136(e)). The toggle's `data-on` follows the state.

Turning drag mode on shows the server's text in `confirm-drag` (4.7). A refusal is shown in
`drag-error`.

**Save** (`point-save-section`, title "Save the arm's position").

- The name box starts empty and nothing is pre-filled (ruling 98).
- Save opens `confirm-point-save`: "The arm's present position will be stored under the name"
  and the name (`confirm-point-name`), then the table `point-position` titled "Position as
  reported now": one row per joint with its angle (`point-present-jN`), the pose
  (`point-present-pose`) and "Active user frame {u}, active tool {t}." (`point-present-frames`),
  all to two decimals.
- Nothing is stored before the confirm. The row then shows the stored values from the server's
  answer, and the name box is emptied.
- A name longer than `POINT_NAME_MAX` (40) characters after trimming is refused by the page
  with the store's own words, "A point name is at most {n} characters."; the server's field
  problem `too_long` reads the same (ruling 128).
- `points-hint` under Save names only what prevents saving (the P words). `point-error` shows a
  refusal.
- `point-name-hint`, beside the Save button in its row, reads "Type a name for the point." while
  the name box is empty (after trimming) and `points-hint` names nothing (ruling 152(f); built
  by rulings 162(a) and 162(c): it sits beside its button, so the list of points keeps its place,
  ruling 133(a)).
- Under a latched Stop the four buttons Save, Rename, Re-teach and Delete stay enabled, and
  their dialogs open with the confirm button enabled: a latched Stop does not disable them; the
  server's answer at confirm decides (4.7; ruling 152(b)).

**Go to a point** (`goto-section`, title "Go to a point"; shown when `goto` is implemented). The
note reads "Check the path first, then hold the button to move. The arm moves only while you
hold it. Keys do not move the arm."

There is one plan card (`goto-plan`, with `data-status`, `data-point-id`, `data-path`). A new
check replaces it and removes the plan it showed, unless that plan was started (the server has
used it up). The page sets no deadline of its own for planning.

| `data-status` | Content |
|---|---|
| `planning` | `goto-progress`: "Checking the path: {p} %." from the `plan` events and one read every 250 ms |
| `ready` | `goto-summary`: "Path ready: {d} s, tool travel {t} mm, tool speed {v} mm/s, largest joint travel {j} deg" and ", valid for {n} s." The seconds count down on the page |
| `void` | `goto-refusal`, `data-code` the void reason: "The plan is no longer valid: {reason}. Ask for a new one." with `{reason}` from `VOID_REASON_WORDS` (7). One wording for a void plan wherever the page words one, the step plan's included (7.6; ruling 120(d), ruling 131(d), ruling 132(b), ruling 152(d)) |
| `refused`, `error` | `goto-refusal`, `data-code` the code: the server's message, or "The path was refused." |
| `running` | "The path is running." |
| `done` | "The path was run. Check it again to move again." |

- The card is cleared when the state becomes `drag`, `stop_latched`, `error` or `disconnected`.
- `goto-hint`, beside the button in its row (ruling 162(c)), gives the reason the button is
  disabled: the access words (M for `goto`), then the timing rule of 4.5, then, while the card's
  plan is ready, B; and while no card is shown and no hold runs, "No path is ready. Check a path
  to a saved point first." (ruling 152(f), built by ruling 162(a)). While a card is shown that
  is not ready (being checked, void, refused, running or run) and neither the access words nor
  the timing rule apply, the card says why and `goto-hint` shows nothing.
- The button reads "Hold to run". It reads "Hold to continue" only for the plan the page asked
  for after a short release, while that plan is ready or running; after an arrival it reads
  "Hold to run" again (ruling 128).
- A plan is marked started only when its `motion_start` was sent (ruling 131(d)).

**Go-to status** (`goto-status`, with `data-status`, `data-end-reason`, `data-code`).

| State of the last go-to | Words |
|---|---|
| none yet, or the control socket closed since | "No go-to motion yet." |
| `started` | "Moving." |
| `stopping` | "Stopping." |
| `refused` | the server's message, or "The motion was refused." |
| ended with a fault in the `motion` event, whatever the end reason | "Stopped: the dashboard detected a fault." Never the arrived or the released sentence for such a motion (ruling 125(e)) |
| ended `arrived` | "Arrived (within {x} deg)." from the `motion` event's `arrival_error_deg` |
| ended otherwise | the words of `END_REASON_WORDS` (7), or "Ended." |

**The one automatic plan request** (ruling 117(d), ruling 120(d)). After a go-to ended short of
the point with `released`, `heartbeat_lost` or `connection_closed` and without a fault, the page
asks once for a new plan for the same point and path, when all of these hold: this tab holds
control; the arm is at rest; the state is `enabled_idle`; nothing of M blocks. A plan moves
nothing; the motion still needs a new press with focus (4.4). The page asks once per ended
motion and never again by itself; a refusal is shown and left.

| The request is dropped when | Kept through |
|---|---|
| this tab loses control; the point no longer exists; the state becomes `disconnected`, `error`, `drag`, `stop_latched`, `disabled`, `external_control`, `paused` or `powered_off` (ruling 131(d), ruling 136(e), ruling 138) | `streaming`, `queue_move`, `enabled_unclaimed`, `powering_on`, `not_in_tcp_mode`, `wrong_robot`, in which no request can be made because a plan needs `enabled_idle` |

**Saved points** (`point-list-section`, title "Saved points").

| Element | Test id | Content |
|---|---|---|
| list | `point-list` | scrolls inside 24em |
| empty | `point-empty` | "No points are saved yet." |
| load error | `point-load-error` | the server's message |
| reason | `points-hint` | why a path cannot be checked (M for `goto`, or B), shown here when nothing prevents saving |
| row | `point-item` with `data-point-id`, `data-revision`, and `data-planned` on the row the plan card is for | |
| name | `point-item-name` | |
| badges | `point-here`, `point-frames`, `point-limits` | "arm is here" when every measured joint is within 0.1 deg of the point's, on fresh data; "frames differ" when the server's `frames_match` is false; "outside the joint limits" when `inside_limits` is false |
| values | `point-item-joints`, `point-item-pose` | "Joints (deg): " and the six angles; "Pose: " and the six values with the user and tool index; two decimals |
| actions | section 5 | |
| reason | `point-plan-hint` | "The active user or tool frame is not the one this point was taught in." or "The point is outside the joint limits." |

- One value is formatted from the unrounded number everywhere, so it reads the same in every
  place (ruling 128).
- The list is read at start, after every `point` event of the robot, and when an active frame's
  index changed or a component of its definition moved by more than 0.001 from the definition
  at the last read (ruling 128, ruling 138). The joint limits are not watched: they change only
  at a restart.
- Rename: the box starts with the present name. The page refuses, in `point-rename-problem` and
  with the dialog left open: "Type a name."; "The name is the same as before."; a name that is
  too long.
- Re-teach: the dialog shows "Stored and present joints" side by side (`point-stored-jN`,
  `point-present-jN`).
- Delete: the dialog names the point and says "This cannot be undone."
- The list of points can be read without control; every change needs it.

### 6.7 Gripper (`panel-gripper`, title "Gripper")

Shown only for a robot with an end effector.

**Connect** (`gripper-connect-section`; shown while the gripper's connection is not `ok`, hidden
once the gripper answers: ruling 120(d)). Until Connect gripper has been pressed in this server
run nothing is sent to the gripper, and the page never presses it (ruling 117(a)).

| Element | Test id | Content |
|---|---|---|
| note | `gripper-connect-note` | while connecting "Connecting to the gripper."; before the first Connect of a server run "The gripper is not connected. Nothing is sent to it until Connect gripper is pressed."; after a loss or a failure the words of `GRIPPER_COMMS_WORDS` (7) for the reason, or "The gripper is not connected. Press Connect gripper." |
| reason | `gripper-connect-hint` | why Connect is disabled, except while connecting: G1 to G9; "The arm is powered off. Power it on first, then connect the gripper." in `powered_off`; "Connect the gripper while the arm is disabled, before Enable." in every other state but `disabled` and `enabled_unclaimed` |

**Status** (`gripper-status`; `data-stale` is `true` when the newest poll is older than 2000 ms).

| Label | Test id | Content |
|---|---|---|
| "Connection" | `gripper-comms` with `data-comms`, `data-reason`, `data-connecting` | the connection's name with spaces for underscores |
| "Homed" | `gripper-homed`, `data-value` | "yes" or "no" |
| "Grip" | `gripper-grasp`, `data-value` | the words of `GRASP_WORDS` (7) |
| "Opening" | `gripper-opening`, `data-value` | 0 to 1000 |
| "Target" | `gripper-target`, `data-value` | 0 to 1000 |
| "Force (%)" | `gripper-force-now`, `data-value` | |

Every value reads "-" while the connection is not `ok` or the value was not read, and the
slider then shows no thumb (ruling 128). While a motion runs `gripper-paused` reads "The gripper
is not read while the arm moves." While homing `gripper-homing` reads "Homing."

**The command conditions.** After G1 to G9, the first of:

| Condition | Words |
|---|---|
| the gripper's connection is not `ok` | "The gripper is not connected. Press Connect gripper." |
| the state is not one of `disabled`, `enabled_unclaimed`, `enabled_idle`, `drag`, `paused` | "The robot is {state}. " and "The gripper cannot be used in this state of the robot." |

Home adds "The arm is not at rest."; Open, Close and the slider add "The gripper has not been
homed. Home it first." `gripper-hint` shows the first reason that applies of the command
conditions, Home's and Open's.

| Element | Test id | Content |
|---|---|---|
| home result | `gripper-home-result`, `data-reason` | after a `home_failed` event: the words of `HOME_FAILED_WORDS` (7), or "Homing failed."; removed when a home starts or succeeds |
| slider value | `gripper-slider-value` | the target, or the opening when there is no target; while dragged, the dragged value; "-" when nothing was read |
| force box | `gripper-force` | shows the value read from the gripper and is empty when none was read (ruling 98); what is typed stays until Apply is accepted |
| force reason | `gripper-force-hint` | below the force box and Apply, "Enter a whole number from 20 to 100." while the box does not hold a whole number from 20 to 100, an empty box included, and none of G1 to G9 and the command conditions applies (those are `gripper-hint`'s) (ruling 152(f), built by ruling 162(a)) |
| note | `gripper-stop-note` | "Stop does not open or stop the gripper. Jaws that are moving finish their stroke." |
| note | none | "The mouse or touch operates these controls. Keys do not." |
| refusal | `gripper-error` | the server's message |

- The slider sends nothing on a cancelled pointer, a lost focus or when it becomes disabled
  during a drag (ruling 131(d)).
- The page's word tables carry no number the page does not have (ruling 120(d)).
- Home shows the server's text in `confirm-gripper-home` (4.7).

### 6.8 Status (`panel-status`, title "Status")

Shown when `monitor` is implemented. View only, apart from `alarm-refresh`.

| Element | Test id | Content |
|---|---|---|
| joint angle | `joint-N-angle` | deg, 2 decimals; `data-value` the unformatted number; `data-stale` |
| joint travel | `joint-N-travel`, `data-limits-configured` | a meter from the lower to the upper limit with marks the margin inside; a badge "limits not set" on a joint without configured limits |
| joint speed | `joint-N-speed` | "Speed", deg/s, 2 decimals |
| joint current | `joint-N-current` | "Current", 2 decimals, the unit shown as "raw": the controller's raw value, until a robot test establishes the unit (ruling 24) |
| joint temperature | `joint-N-temperature` | "Temperature", "deg C", 1 decimal |
| tool pose | `tcp-x`, `tcp-y`, `tcp-z`, `tcp-rx`, `tcp-ry`, `tcp-rz` | mm and deg, 2 decimals; `data-value`; `data-stale` |
| frames | `frames` | the active user and tool index; "user -, tool -" before any feedback |
| flags | `flag-enabled`, `flag-error`, `flag-drag`, `flag-running`, `flag-queue-running` | pills "Enabled", "Error", "Drag", "Running", "Queue running", each with on or off; `data-on` |
| digital inputs, outputs | `di-grid`, `do-grid`, `data-mask` | "Digital inputs", "Digital outputs"; view only |
| alarms | `alarm-list` with `data-count`; rows `alarm-{source}-{id}` | under "Alarms": source, joint, id, description, cause, solution; a joint-limit alarm names its joint and side; "No alarms." when empty |
| links | `link-dashboard`, `link-feedback`, `data-state` | "Dashboard link" and "Feedback link" with the link's state and the server's message |
| feedback health | `health` with `data-packet-rate-hz`, `data-lag-ms`, `data-backlog-events`, `data-resync-events`, `data-reconnects` | "Packet rate", "Lag", "Backlog events", "Resync events", "Reconnects" |

### 6.9 Plots (`panel-plots`, title "Plots (last 60 s)")

Four plots over a 60 s window, one series per joint (six at most): `plot-angle` ("Joint
angles", deg), `plot-speed` ("Joint speeds", deg/s), `plot-current` ("Joint currents (raw
controller value, unit not stated)": ruling 24) and `plot-temperature` ("Joint temperatures").
Each carries `data-samples`, the samples appended since it was drawn, and `data-gaps`, the gaps
drawn.

- The x axis is server time. A gap is drawn when no sample arrived for 0.1 s, when the server
  marks a gap, when the packet sequence breaks, and on return from stale. Stale data is not
  drawn.
- The page subscribes to plot data only while the panel is on screen and the document is
  visible.
- The table view shows a snapshot of the window's values ("No samples in the window" when
  empty).

### 6.10 Recording (`panel-record`, title "Recording")

Shown when `record` is implemented. Recording needs no control of the robot.

| Element | Test id | Content |
|---|---|---|
| status | `record-status`, `data-status` `idle` or `recording` | "Not recording"; or "Recording" with `record-rows`, `record-duration`, `record-dropped` (`data-count`; the words "Dropped rows" and the count, in the critical style above 0) and the file's path in `record-path` |
| list | `record-list` with `data-count` (the rows listed) and `data-total` (the recordings the server has); rows `record-item` with `data-name` | the newest `RECORDINGS_SHOWN_MAX` (50) recordings, newest first as the server lists them (ruling 160(d), built by ruling 162(a)): name, started, duration, rows, dropped, size, status; "No recordings yet." when empty; a Delete button on every finished row |
| the rest | `recordings-more` with `data-count` (the recordings not listed) | shown only while the server has more than 50: "1 older recording is not listed here. It is a CSV file on the PC that runs the server." for one, "{n} older recordings are not listed here. They are CSV files on the PC that runs the server." for more. Nothing is deleted: the page only leaves them out of the list |
| note | none | "Recordings are CSV files on the PC that runs the server. The file path is shown so you can upload it by hand." |

Exactly one of Start and Stop is enabled. The list is read at start and whenever a recording
starts or stops. `RECORDINGS_SHOWN_MAX` is exported by `frontend/src/panels/record/RecordPanel.tsx`.
When `record` is not available the panel says why: the capability's message, or "Not available".

### 6.11 Log (`panel-log`, title "Log")

The server's events as they arrive, oldest first, each `log-entry` with `data-seq`, `data-kind`
and `data-level`: the time, the level as "CMD", "RPL", "INF", "WRN" or "ERR", and the message,
with the robot's id before it for an event of a robot. The filter shows all entries or only
warnings and errors; the switch hides `exchange` events. The list follows the newest entry
until the operator scrolls away, and then offers "Jump to newest" with the count of new entries.
Sequence numbers are contiguous with no duplicate across a reconnect (3.2).

### 6.12 Diagnostics (`panel-diagnostics`, title "Diagnostics")

Save diagnostics writes a file on the server's PC. The page then shows "Saved to", the file's
absolute path (`diagnostics-path`) and "Upload this file by hand." Paths are text that can be
selected; the page offers no download.

### 6.13 Self-test (`panel-selftest`, title "Self-test")

| Element | Test id | Content |
|---|---|---|
| progress | `selftest-progress`, `data-running` | while running: "Keep this tab in front with the plots and the 3D view visible." and a meter of the seconds; otherwise "Not running." |
| result | `selftest-result`, `data-verdict` | "Verdict: {verdict}"; the checks (`selftest-check`, `data-name`) with value, limit and "pass", "fail" or "not measured"; every unmet condition (`selftest-conditions`) as "Not met: " and its name and detail; "Result file: " and the path |

While a self-test runs the page pings faster and reports its visibility once a second (3.1).

### 6.14 Simulator (`panel-simulator`, title "Simulator")

Shown only for a simulated robot. It reads "These controls act on the simulated robot only."
Its controls are in section 5, in four groups: always; with `power` (`sim-phase2`); with an end
effector (`sim-gripper`); with `points` (`sim-phase4`). A switch shows the new position only
when the simulator accepted the request. A refusal reads the simulator's own error, or "The
simulator refused the request."

## 7. Words

Every sentence the page chooses by a code, a cause or a reason is in a table of the page.
Logic never depends on these words. An unknown key falls back as the last column says, so a
name the server adds later still reads as words.

### 7.1 The tables, the server lists they must equal, and the tests

| Table | File under `frontend/src/` | Keys must equal | Test | Unknown key |
|---|---|---|---|---|
| `STOP_PHASE_WORDS` | `panels/control/text.ts` | the Stop phases of `motion.md` 12 | none | the phase's name |
| `MOTION_FAULT_WORDS` | `panels/control/text.ts` | every fault the server can name for a motion (`backend/control/loop.py`, `backend/core/robot_core.py`) | `frontend/tests/unit/control/faultWords.test.ts`, against its own copy of the list | not looked up by key |
| `STOP_CAUSE_WORDS` (read through `causeWords`) | `panels/control/text.ts` | every cause of a Stop: `operator`, the fault names that latch, and `DRAG_STOP_CAUSES` of `backend/core/drag.py` | `frontend/tests/unit/control/faultWords.test.ts`, `frontend/tests/unit/points/wording.test.ts`, against their own copies | the name with spaces for underscores |
| `EXTERNAL_REASON_WORDS` | `panels/control/text.ts` | the external-control reasons of `core.md` 6 and 7 | none | the name with spaces |
| `OPERATION_WORDS`, `OPERATION_NAMES` | `panels/control/text.ts` | the kinds of `OperationInfo` | the type check against the generated API types | cannot occur |
| `CODE_WORDS` (read through `codeWords`) | `panels/control/text.ts` | the failure and refusal codes of `api.md` 2 that an operation's result can carry | `frontend/tests/unit/points/wording.test.ts`, for the six codes Phase 4 added | the code with spaces |
| `END_REASON_WORDS` | `panels/jog/text.ts` | the `end_reason` values of `MotionState` | the type check against the generated API types; `frontend/tests/unit/control/faultWords.test.ts` | cannot occur |
| `VOID_REASON_WORDS` (read through `voidWords`) | `panels/points/text.ts` | `VOID_REASONS` of `backend/session/tokens.py` and `tool_changed` | `frontend/tests/unit/points/wording.test.ts`, against its own copy; `tests/unit/test_guides_phase4.py` reads the keys for the guides | "it is no longer valid" |
| `GRIPPER_COMMS_WORDS` (read through `commsWords`) | `panels/gripper/text.ts` | `COMMS_REASONS` of `backend/core/end_effector.py` | `frontend/tests/unit/gripper/wording.test.ts`, against its own copy; `tests/unit/test_guides_phase4.py` | "The gripper is not connected. Press Connect gripper." |
| `HOME_FAILED_WORDS` (read through `homeFailedWords`) | `panels/gripper/text.ts` | `HOME_FAILURE_REASONS` of `backend/core/end_effector.py` | the same two | "Homing failed." |
| `GRASP_WORDS` (read through `graspWords`) | `panels/gripper/text.ts` | `GRASP_NAMES` of `backend/robot/dh_ag145.py` | `frontend/tests/unit/gripper/wording.test.ts` | the name with spaces |
| `REFUSAL_TEXT` | `app/App.tsx` | the five refusal kinds of 3.4 | the type check | cannot occur |
| `LEVEL_WORD` | `components/LogList.tsx` | the five log levels | the type check | cannot occur |

The other words of the page are constants of the four `text.ts` files and of the panels; they
are quoted where this document uses them. The helper `stateWords` gives a state's name with
spaces for underscores, and "in drag mode" for `drag`.

The frontend's tests named above compare the page's keys with copies of the server's lists that
the test files keep. `tests/unit/test_page_words.py` compares nine of the tables with the
server's own lists, in both directions (ruling 176(b)): `STOP_PHASE_WORDS`, `MOTION_FAULT_WORDS`,
`STOP_CAUSE_WORDS`, `EXTERNAL_REASON_WORDS`, `END_REASON_WORDS`, `VOID_REASON_WORDS`,
`GRIPPER_COMMS_WORDS`, `HOME_FAILED_WORDS` and `GRASP_WORDS`. `CODE_WORDS` is compared as far as
the server has a list: every code a guard of an operation command or a failure can carry has
words, and every key of the page is a code of the server. No table is keyed by a notice's code:
a notice carries the server's own text.

Each test file of the words also checks that no table calls anything a safety function (4.2).

### 7.2 Stop phases, operations, end reasons

| Stop phase | `STOP_PHASE_WORDS` |
|---|---|
| `planned_stop` | "Stopping the arm" |
| `reset_robot` | "Sent a reset to the robot" |
| `disable_robot` | "Sent a disable to the robot" |
| `estop_required` | "The arm has not stopped: press the emergency stop button" |
| `at_rest` | "The arm is at rest" |

| Operation | `OPERATION_WORDS` | `OPERATION_NAMES` |
|---|---|---|
| `power_on` | "Powering on" | "Power on" |
| `enable` | "Enabling" | "Enable" |
| `disable` | "Disabling" | "Disable" |
| `clear_error` | "Clearing errors" | "Clear errors" |
| `clear_stop` | "Clearing Stop" | "Clear Stop" |
| `drag_start` | "Starting drag mode" | "Drag start" |
| `drag_stop` | "Stopping drag mode" | "Drag stop" |

| End reason | `END_REASON_WORDS` |
|---|---|
| `released` | "Stopped: the button was released." |
| `arrived` | "Finished: the move reached its end." |
| `heartbeat_lost` | "Stopped: the server stopped hearing from the held button." |
| `connection_closed` | "Stopped: the connection to the dashboard server closed." |
| `lock_lost` | "Stopped: this tab lost control." |
| `stop` | "Stopped: Stop was pressed or set." |
| `fault` | "Stopped: the dashboard detected a fault." |
| `halted` | "Stopped: the arm was halted." |

### 7.3 Motion faults and Stop causes

The words follow "Stop is set because". The fault wording uses the server's names and has plain
words for every motion fault (ruling 71, F10).

| Name | Words | A motion fault | A Stop cause |
|---|---|---|---|
| `operator` | "Stop was pressed" | no | yes |
| `tracking_error` | "the arm did not follow its commanded path" | yes | yes |
| `stalled` | "the arm stalled" | yes | yes |
| `stale_feedback` | "the robot stopped reporting during motion" | yes | yes |
| `gate_failed` | "the robot's state stopped allowing motion" (ruling 100) | yes | yes |
| `guard_violation` | "a limit was about to be crossed" | yes | yes |
| `tool_speed` | "the tool speed went above its cap" | yes | yes |
| `servoj_rejected` | "the robot refused a motion command" | yes | yes |
| `loop_stalled` | "the motion loop paused for too long" | yes | yes |
| `not_settled` | "the arm was still moving after the motion ended" | yes | yes |
| `stop_overrun` | "the arm took too long to stop" | yes | yes |
| `generator_error` | "an internal error in the motion calculation" | yes | yes |
| `motion_link_lost` | "the connection used for motion commands was lost" | yes | yes |
| `orientation_check` | "the orientation the move relied on is no longer verified" | yes | yes |
| `alarm` | "the robot has an alarm" | yes | yes |
| `dashboard_down` | "the dashboard link to the robot was lost" | yes | yes |
| `halt_failed` | "the arm did not stop when the dashboard asked it to" | yes | yes |
| `internal` | "an internal error in the server ended the motion" | yes | yes |
| `arm_moved` | "the arm was not where the move was planned to start" | yes | no |
| `motion_active` | "another motion was already running" | yes | no |
| `aborted` | "the motion was cancelled" | yes | no |
| `session` | "this dashboard session was no longer enabled" | yes | no |
| `latched` | "Stop was already set" | yes | no |
| `drag_speed` | "the arm was moved by hand faster than drag mode allows" | no | yes |
| `drag_stop_failed` | "drag mode did not turn off when the dashboard asked" | no | yes |

### 7.4 External-control reasons

| Reason | `EXTERNAL_REASON_WORDS` |
|---|---|
| `disabled_elsewhere` | "it was disabled from somewhere else" |
| `speed_ratio_changed` | "its robot speed ratio was changed from somewhere else" |
| `drag_started_during_session`, `drag_started_elsewhere` | "drag mode was started from somewhere else" |
| `moved_during_session`, `moved_elsewhere` | "the arm was moved from somewhere else" |
| `mode_brake_open_during_session` | "a brake was opened from somewhere else" |
| `mode_recording_during_session` | "trajectory recording was started from somewhere else" |
| `mode_jog_during_session` | "the arm was jogged from somewhere else" |

### 7.5 Codes of a failed operation

| Code | `CODE_WORDS` |
|---|---|
| `timeout` | "the robot did not confirm in time" |
| `rejected` | "the robot rejected the command" |
| `link_lost` | "the connection to the robot was lost" |
| `alarm` | "the robot has an alarm" |
| `stopped` | "Stop was pressed" |
| `not_lock_holder`, `lock_held` | "another tab has control" |
| `halt_failed` | "the arm did not stop for the take-over" (ruling 100) |
| `phase_locked` | "this function is locked until the previous phase has passed on this robot" |
| `state_refused` | "the robot is in a state that does not allow it" |
| `busy` | "another operation is still running" |
| `dashboard_down` | "the dashboard link to the robot is down" |
| `feedback_not_fresh` | "the robot is not reporting fresh data" |
| `not_at_rest` | "the arm is not at rest" |
| `not_latched` | "Stop is not set" |
| `stop_in_progress` | "the arm is still stopping" |
| `not_external` | "nothing needs acknowledging" |
| `confirmation_void` | "the confirmation is no longer valid" |
| `not_synced` | "this tab has not synchronised its clock with the server yet" |
| `internal` | "an unexpected error in the server" |
| `at_limit` | "a joint is outside its limit margin" |
| `limits_not_configured` | "the joint limits are not configured" |
| `plan_void` | "the plan is no longer valid" |
| `no_end_effector` | "this robot has no gripper configured" |
| `end_effector_down` | "the gripper is not connected" |
| `not_homed` | "the gripper has not been homed" |

`halt_failed` has two wordings on purpose: as the code of a refused take-over it reads as in
this table; as the cause of a Stop, which a shutdown's halt can set too, it reads as in 7.3.

### 7.6 Void plans

Every void plan that the page words itself reads one sentence: on the go-to card
(`goto-refusal`) and in the step section's `plan-status` for a void step plan, "The plan is no
longer valid: {reason}. Ask for a new one.", with `{reason}` from the table
below, read through `voidWords` (`frontend/src/panels/points/text.ts`), and "it is no longer
valid" for a reason the table does not have (ruling 120(d), ruling 131(d), ruling 132(b); ruling
152(d) for the step plan, built by ruling 162(a), which removed the step panel's own sentence).
A refused `motion_start` or plan request shows the server's own `message` instead, as every
refusal does (4.8).

| Reason | `VOID_REASON_WORDS` |
|---|---|
| `unknown` | "the server no longer knows this plan" |
| `expired` | "the plan ran out of time" |
| `used` | "the plan was already used" |
| `other_client` | "another tab took control after the plan was made" |
| `other_action` | "the plan was made for a different request" |
| `session_reset` | "the robot session was reset after the plan was made" |
| `arm_moved` | "the arm moved after this path was checked" |
| `tool_changed` | "the robot's active tool changed after it was planned" |
| `point_changed` | "the point was changed after this path was checked" |
| `frames_changed` | "the robot's active user or tool frame changed" |

### 7.7 The gripper

| Reason | `GRIPPER_COMMS_WORDS` |
|---|---|
| `no_master` | "The robot could not open a connection to the gripper (all its Modbus connections are in use). Press Connect gripper to try again." |
| `no_answer` | "The gripper does not answer. Check its cable and that the arm is powered, then press Connect gripper." |
| `rejected` | "The gripper answered with an error instead of a value. Check its cable and that the arm is powered, then press Connect gripper." (ruling 131(d), ruling 132(b)) |
| `timeout` | "The robot did not answer a gripper request in time, and the dashboard reconnected to the robot. Check the gripper's cable. Connect gripper can be pressed again while the arm is disabled or not yet enabled by this dashboard." |
| `write_not_verified` | "The gripper did not accept a setting. Press Connect gripper to try again." |
| `connect_timeout` | "The gripper was not connected in time. Press Connect gripper again." |
| `link_lost` | "The connection to the robot was interrupted, so the gripper is no longer connected. Press Connect gripper." |
| `powered_off` | "The arm was powered off, so the gripper is no longer connected. Press Connect gripper when the arm is powered." |

| Reason | `HOME_FAILED_WORDS` |
|---|---|
| `direction_not_open` | "The gripper is set to home by closing. The dashboard homes only a gripper that opens to find its end. Change that setting with the maker's software." |
| `rejected` | "The gripper refused the homing command." |
| `not_started` | "The gripper did not start homing." |
| `timeout` | "Homing did not finish in time." |
| `no_end` | "The gripper stopped away from an end of its travel. Remove anything between the jaws and home again." |
| `direction_mismatch` | "The gripper's position register runs the other way from the configuration. Open and Close stay locked. Check the jaws by eye. Do not press anything else: stop the gripper checks, save diagnostics and report it." (ruling 131(e): the remedy that named the setting is withdrawn) |
| `comms` | "The gripper stopped answering while it was homing." |

| Grasp | `GRASP_WORDS` |
|---|---|
| `moving` | "moving" |
| `at_target` | "at its target, holding nothing" |
| `holding` | "holding an object" |
| `dropped` | "the object was lost" |

## 8. Two robots

1. The robot selector is present only when the server has more than one robot. It chooses the
   robot whose top bar, banners and panels are shown. Its options are the robots' names.
2. **Stop is for every robot the dashboard has command of.** `POST /stop` latches every robot
   whose `power` is available (`PLAN.md` decision 35; BOARD.md ruling 167: a robot without
   `power` has no latch and is left alone). The caption says "all robots" only when every robot
   is stoppable, one robot included; with robots mixed it says "{n} of {m} robots" and the
   hidden description names them (6.2). Everything else is per robot: Clear Stop, the lock,
   Enable, a fault latch, points, plans, the gripper, recordings.
3. Every panel belongs to the selected robot and is drawn anew when the selector changes. What
   the page held for the robot it leaves is dropped: a plan card, a typed name, an error
   message, an open review of the limits. A plan made for one robot can therefore not be run
   after switching to the other.
4. A hold in progress ends with `unmount` when the selector changes, so a motion never continues
   for a robot the page no longer shows. The selector cannot be reached by the pointer during a
   hold, because the hold has the pointer.
5. While a dialog is open the top bar is inert, so the selector cannot be changed under it.
6. Log, Diagnostics and Self-test are for the whole server. A Log entry of a robot starts with
   that robot's id.
7. The E-stop instruction is shown for every stoppable robot, selected or not, with the
   robot's name, and for no other robot (6.2; ruling 167(b)). With one robot stoppable and one
   not, a robot that is not stoppable and is moved from outside never puts the instruction over
   the page, so the page of the robot the dashboard does command stays reachable.

What the page shows of the robot that is not selected, and nothing else:

| Event on the other robot | Shown |
|---|---|
| any event the server publishes for it (an alarm, a fault, a Stop latch, a lost link) | a Log entry that starts with its id |
| its Stop sequence reaches `estop_required` | the E-stop instruction with its name; and the line `robot-other-state` (6.1) |
| its state is `error`, `stop_latched`, `external_control` or `disconnected` | the line `robot-other-state` next to the selector: "{name}: {words}" (6.1; ruling 152(e), built by ruling 162(a)) |
| anything else | nothing until the selector is changed; the selector's options carry no mark |

A fault latch belongs to its robot: one robot's fault does not disable any control of the other
(ruling 149).

## 9. Budgets

Plots and the 3D view must never delay a heartbeat or a ping (`PLAN.md` item 33).

| Budget | Bound | Proven by |
|---|---|---|
| rendering: demo motion, four plots, the 3D view and a recording for 20 s under 4 times CPU throttling | the largest gap between `ping` frames on the control socket is 250 ms at most; no plot batch arrives marked with a gap | E18 |
| heartbeats under load: a jog held for 10 s under 4 times CPU throttling with plots and the 3D view visible | no end by `heartbeat_lost`; heartbeat gaps of 250 ms at most | E38 |
| a long session: jogging back and forth for 10 minutes | no fault; the page's memory grows by 20 MB at most | E40 (run on request) |
| the list of 50 points, at 1280 by 720 and 1920 by 1080 | the drag section, the save box, the plan card and the hold-to-run button stay in the window; the list scrolls; the row of the plan is in view (ruling 131(c), ruling 133(a)) | L50 |
| stale detection under a busy page | the stale limit plus two actual tick intervals (3.3) | the unit tests of the live data layer |

How the page keeps them:

- A panel re-draws only when the part of the state it selects changed, and at most a fixed
  number of times a second (5 for the top bar, Status, Points and Gripper; 30 for the access
  rules of the motion controls), whatever the rate of the stream.
- Plot batches go straight to the plots, which draw one column per pixel; the plots are
  subscribed only while on screen.
- The log draws only the rows in view and keeps 5000 events at most.
- Heartbeats and pings are sent from the main thread on their own timers; a late heartbeat ends
  the hold instead of being caught up (4.5).

## 10. Index of browser tests

The tests are in `tests/e2e/`, run against the real server with the fake robot, in Chromium at
1280 by 720 unless a test sets another size. They find elements by test id only. E56 to E60 (two
robots, `phase7-two-robots.spec.ts`) are added by T7.7 and prove section 8; E61 to E69 and SK1 to
SK4 are added by T7.16a and T7.16b (rulings 162, 163 and 166).

| Id | File | Proves | Section |
|---|---|---|---|
| E01 | `phase1-basic.spec.ts` | the page opens live with no console error and no request to another host | 3.1 |
| E02 | `phase1-basic.spec.ts` | the readouts equal the fake robot's values | 6.8 |
| E03 | `phase1-basic.spec.ts` | demo motion: values, plots, 3D view, model check | 6.5, 6.8, 6.9 |
| E04 | `phase1-basic.spec.ts` | a feedback pause leaves nothing stale | 3.3 |
| E05 | `phase1-faults.spec.ts` | a dropped feedback link: stale readouts, the badge, recovery, one gap | 3.3 |
| E06 | `phase1-faults.spec.ts` | the robot leaves TCP mode: state and banner | 6.1 |
| E07 | `phase1-faults.spec.ts` | alarms listed and cleared | 6.8 |
| E08 | `phase1-files.spec.ts` | a recording with a label, its file, the list, delete | 6.10 |
| E09 | `phase1-files.spec.ts` | diagnostics with a note | 6.12 |
| E10 | `phase1-files.spec.ts` | a self-test's result and the faster pings | 6.13, 3.1 |
| E11 | `phase1-session.spec.ts` | the server killed and restarted: banner, refusal or reload, nothing re-sent | 3.2, 4.8 |
| E12 | `phase1-session.spec.ts` | a build mismatch refuses the page for good | 3.4 |
| E13 | `phase1-session.spec.ts` | the telemetry socket broken and restored: contiguous log | 3.2, 6.11 |
| E14 | `phase1-session.spec.ts` | a second tab | 3 |
| E15 | `phase1-ui.spec.ts` | keys do nothing | 4.3 |
| E16 | `phase1-ui.spec.ts` | the Stop region at both sizes; no safety wording | 4.1, 4.2 |
| E17 | `phase1-multi.spec.ts` | two robots: selector, values, recordings | 8 |
| E18 | `phase1-budget.spec.ts` | the rendering budget | 9 |
| E19 | `phase1-ui.spec.ts` | a page from another origin gets nothing | `session.md` 2 |
| E20 | `phase2-control.spec.ts` | Enable with its dialog, Disable | 6.3, 4.7 |
| E21 | `phase2-control.spec.ts` | Stop latches; what a latched Stop leaves enabled; Clear Stop | 6.2, 6.3 |
| E22 | `phase2-control.spec.ts` | the E-stop instruction; Stop still on top | 6.2, 4.1 |
| E23 | `phase2-control.spec.ts` | two tabs: control, Stop from the other tab, Take Over | 6.3, 4.1 |
| E24 | `phase2-control.spec.ts` | the holding tab closes: the lock is freed | 6.1 |
| E25 | `phase2-control.spec.ts` | E-stop recovery from the page alone | 6.3, 6.14 |
| E26 | `phase2-control.spec.ts` | external disable: banner, Acknowledge | 6.1 |
| E27 | `phase2-control.spec.ts` | an Enable confirmation left open for 31 s: its confirm button is disabled with the expiry words (ruling 15, ruling 162(a), ruling 166(b)) | 4.7 |
| E28 | `phase2-restart.spec.ts` | the server killed and restarted while enabled | 3.2 |
| E29 | `phase2-keys.spec.ts` | keys and overlays with the Phase 2 controls | 4.1, 4.3, 4.7 |
| (no id) | `phase2-lock-race.spec.ts` | the first lock-requiring action, the moment it is offered, is accepted | 4.9 (L3) |
| E30 | `phase3-jog.spec.ts` | a held jog: one start, heartbeats, one stop | 4.5 |
| E31 | `phase3-jog.spec.ts` | every way a hold ends, the closed control socket included | 4.5 |
| E32 | `phase3-jog.spec.ts` | a jog to the soft limit | 6.4 |
| E33, E34, E35 | `phase3-steps.spec.ts` | a step; the gripper frame; a step beyond reach | 6.4 |
| E36 | `phase3-jog.spec.ts` | Stop while jogging | 4.1, 4.9 |
| E37 | `phase3-jog.spec.ts` | a second tab cannot move the arm and can stop it; closing the holding tab stops it | 4.1, 4.9 |
| E38 | `phase3-load.spec.ts` | heartbeats under load | 9 |
| E39 | `phase3-jog.spec.ts` | no key starts, keeps or stops a motion | 4.3 |
| E40 | `phase3-load.spec.ts` | ten minutes of jogging (run on request) | 9 |
| X1, X3 | `phase3-jog.spec.ts` | every jog button moves its own joint the right way; a jog right after a release | 6.4 |
| (no id) | `phase3-jog.spec.ts` | limits not configured: every motion control disabled with the reason | 4.9 (M7) |
| (no id) | `phase3-layout-limits.spec.ts` | the jog and viewer row; the limits form starts empty and reads the numbers back | 2.2, 2.4, 6.4 |
| G1 to G7 (E41 to E44) | `phase4-goto.spec.ts` | check, hold, release, continue, arrive; every end of a hold; void plans; keys; frames | 6.6, 4.5 |
| D1 to D7 (E45 to E47, E55) | `phase4-drag.spec.ts` | drag mode on and off; Take Over refused; the holder leaves; drag not ours; keys; the hand too fast | 6.6 |
| D8 | `phase4-dialogs.spec.ts` | the drag sentence while the robot ignores the end of drag mode | 6.6 |
| K1 to K8 (E48 to E51, E54) | `phase4-gripper.spec.ts` | Connect, Home, Open, Close, slider, force; Stop; a silent gripper; a failed home; homing; a second tab; keys | 6.7 |
| P1 to P5 | `phase4-points.spec.ts` | save, name rules, rename, re-teach, delete, layout, limits not configured | 6.6, 2.2 |
| L50 | `phase4-list50.spec.ts` | 50 points at both sizes | 2.4, 9 |
| E52, E52b | `phase4-dialogs.spec.ts` | Stop above every Phase 4 dialog; a dialog stays with its reason | 4.1, 4.7 |
| E53 | `phase4-session.spec.ts` | a whole session through the page: only allowed commands reached the robot | 4.11 |
| F1, F2 | `phase4-focus.spec.ts` | the focus rule on every kind of control; the click that brings the window back never continues a go-to | 4.4 |
| E56 (three tests) | `phase7-two-robots.spec.ts` | the other robot's alarm leaves the shown robot unchanged and is in the Log; the E-stop instruction names its robot, selected or not; the line `robot-other-state` | 6.1, 8 |
| E57 to E60 | `phase7-two-robots.spec.ts` | a hold ends when the selector changes; Stop latches both robots; every Phase 4 panel follows the selector; two tabs, one robot each | 8 |
| E61, E62, E63 | `phase7-page-corrections.spec.ts` | Enable under a latched Stop at rest; Enable while the sequence runs is refused and shown; control lost with the Enable dialog open | 4.7 |
| E64 | `phase7-page-corrections.spec.ts` | the three view-only controls act on the activating press; Enable does not | 4.4 |
| E65, E66 | `phase7-page-corrections.spec.ts` | every disabled control of the Control, Jog, Points and Gripper panels has its reason in words | 4.9, 6.3, 6.6, 6.7 |
| E67, E68 | `phase7-page-corrections.spec.ts` | the notice line below 1280 by 720 at four sizes, with Stop inside the window, on top and working; absent at supported sizes | 2.3 |
| E69 | `phase7-page-corrections.spec.ts` | the bounded list of recordings at 50, 51, 52 and 53 | 6.10 |
| SK1, SK2 | `phase7-stop-keys.spec.ts` | a joint jog, and Hold to run, held by the mouse: keys that move the focus end nothing; Space or Enter on Stop stops by the planned stop | 4.3 |
| SK3, SK4 | `phase7-stop-keys.spec.ts` | measured: the key presses from each held button to Stop; Stop is the last element of the tab order | 4.1, 4.3 |

No browser test operates these controls through the page: the payload fields,
`step-size-angular`, `limits-confirm-back`, `selftest-run`, the plots' buttons,
"Reset view", "Jump to newest", and the Simulator controls whose last cell in section 5 says so
(the tests steer the fake robot through the API). The unit tests of `frontend/tests/unit/` cover
them against a fake store.

## 11. Known limits

| Limit | Source |
|---|---|
| A window narrower than 1280 px or lower than 720 px is not supported (2.3) | ruling 131(c), ruling 149(a) |
| The boot page and the refusal pages carry no Stop button: there is no server to send it to. The physical E-stop is the way to stop the arm | 3.4; ruling 152(i): the final review of the page weighs it |
| A robot whose `power` is not available (no phase passed, or only Phase 0, on that robot) cannot be stopped from the page at all: the page offers no Stop for it and names the physical E-stop | 6.2; ruling 167 |
| The page cannot know that a press reached the robot: it shows the server's answer. With no answer in 1 s it says so and names the emergency stop button | 4.1 |
| The page shows one robot at a time (8) | `PLAN.md` section 5 |
| No keyboard operation of motion, drag mode or the gripper; no keyboard shortcut at all | ruling 48 |
| No download and no upload: paths of recordings, diagnostics and self-test results are shown as text | `CLAUDE.md` |
| The plan card, a typed name and the limits form are lost on a reload or a change of robot. The server keeps a plan until it expires | 8 |
| A touchscreen works as a pointer; the focus rule and hold-to-run treat the first finger as the primary pointer | 4.5 |
| Whether the bench PC's browser passes the click that activates the window to the page is not known before the robot day | ruling 138 |
| Joint current has no unit | ruling 24 |
| Digital outputs are view only | `PLAN.md` |

## 12. Open findings

Where the page as built differs from this document at the commit named at its head, or where
the rulings leave a point of the page undecided. Each is for the orchestrator to rule. The
architect removes a row when its finding is closed.

**Closed in wave B of M7** (T7.2c; the rows are removed from the table below):

| # | The finding | Closed by |
|---|---|---|
| F1 | the Enable dialog closed by itself when Stop was latched or control was lost | ruling 152(a), built by ruling 162(a); tests E61, E63 (4.7) |
| F2 | the Enable dialog's confirm stayed enabled after the token's 30 s | ruling 152(a), built by ruling 162(a): one expiry rule for every dialog; test E27 follows it (ruling 166(b)) (4.7) |
| F3 | `robot-select`, `theme-toggle` and `log-filter` were guarded by the focus rule | ruling 152(c), built by ruling 162(a); test E64 (4.4) |
| F4 | the notice line of 2.3 was not built | ruling 152(g), built by ruling 162(a); tests E67, E68 (2.3) |
| F5 | a void step plan read a sentence of its own | ruling 152(d), built by ruling 162(a) (6.4, 7.6) |
| F6 | a comment in the hold-to-run controller described the stall limit wrongly | ruling 152(d): the comment is corrected (`frontend/src/hold/holdToRun.ts`) |
| F8 | nothing but the Log and the E-stop instruction told of the robot that is not selected | ruling 152(e), built by ruling 162(a): the line `robot-other-state`; tests E56 (6.1, 8) |
| F7 | `test_page_words.py` of M6 section 13.2 did not exist | rulings 152(h) and 176(b): `tests/unit/test_page_words.py` (7.1) |
| F9 | the force box's words were never shown | ruling 152(f), built by ruling 162(a): `gripper-force-hint`; test E66 (6.7) |
| F10 | the four Points dialogs were disabled by a latched Stop | ruling 152(b), built by ruling 162(a) (4.7, 6.6) |
| F11 | Enable could not be confirmed under a latched Stop | ruling 152(a), built by ruling 162(a); test E61 (4.7) |
| F12 | whether the controls that move nothing (Power On, Enable and its confirm, Clear Stop) should be pointer-only | ruling 152(i): stated as built and kept, they keep the browser's ordinary keys (4.3) |

**Open:**

| # | Where | As built | What stands |
|---|---|---|---|
| F13 | `frontend/src/app/App.tsx`, `frontend/src/shell/StopButton.tsx`, `frontend/src/panels/points/text.ts` (`DRAG_FOREIGN`), the server's Stop and its drag message | the Stop region shows the button when any robot has `power` IMPLEMENTED, the caption is always "all robots", the Stop status and the E-stop instruction are drawn for every robot with `power` implemented, and `drag-foreign` always says "Press Stop to turn drag mode off." | ruling 167: 4.1, 6.2, 6.6 and 8 as written here. Being built by T7.12g and tested by T7.16d; the row is removed when they are merged |
| F14 | `tests/e2e/` | the exact order of ruling 163(b) (Stop focused first, the pointer down on a jog button or on Hold to run with the focus still on Stop, one Space) is not yet a browser test; SK1 and SK2 move the focus to Stop after the press | ruling 163(b): T7.16c proves it, or it is a finding against the page (4.3) |
| F15 | `frontend/src/panels/points/` | at 1280 by 720 with a latched Stop the banner's row moves the list of points down so that its centre is below the window (764 px); without the banner it has 8 px to spare | undecided (ruling 164(c)): for the final review of the page (T7.18), whether the list's height follows the room that is left so that the panel fits in both states (2.4) |
| F16 | `tests/e2e/` | the browser test that the document never scrolls (document height equals the window's in every panel state the suite reaches; the top bar's box never leaves the window) is not yet written, and two robots, 53 recordings and the E-stop instruction were not reached by the measurement | ruling 162(c) and 164(a): T7.16c (2.2) |
