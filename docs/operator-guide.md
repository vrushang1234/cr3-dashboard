# Operator guide: the dashboard

This guide is for the person at the bench PC. What the dashboard may do on a robot depends on
which phases have been marked as passed on it (`scripts\phase.bat status` shows it):

- **Phase 0 passed: Phase 1 features, monitoring only.** The dashboard **only watches** the
  robot: it shows where the arm is, records what the robot reports and writes diagnostics files. It
  cannot power on, enable or move the robot, and it **cannot stop the robot**: use the physical
  E-stop. When no robot of the dashboard has passed Phase 1, the dashboard has no Stop button and
  the Stop region says "Monitoring only. This dashboard is not controlling the robot. To stop the
  robot use the physical E-stop." With two robots, one of them past Phase 1, the Stop button is
  there but does not stop this robot (section 10). Sections 1 to 7 and 14 apply.
- **Phase 1 passed: Phase 2 features, control.** The dashboard can also power the arm on, enable
  it, disable it and clear its errors, has a Stop button and a control lock, and disables the arm
  when it is left alone or closed. **These features cannot move the arm.** Sections 8 to 13 apply
  as well. In this guide "from Phase 2" means these features.
- **Phase 2 passed: Phase 3 features, jog and steps.** The dashboard can also **move the arm**:
  joints by holding a button, and the tool by small clicked steps. Sections 15 to 19 apply as
  well. In this guide "from Phase 3" means these features.
- **Phase 3 passed: Phase 4 features, points, go-to, drag mode and the gripper.** The dashboard can
  also save the arm's position as a named point, move the arm to a saved point while you hold a
  button, let you move the arm by hand (drag mode), and operate the DH gripper. Sections 20 to 23
  apply as well. In this guide "from Phase 4" means these features.

**The physical emergency stop is the safety device.** The dashboard's Stop button is a convenience
and is not a safety function. Keep the physical E-stop within reach whenever the robot is
powered.

Install the dashboard first: `docs/setup-guide.md`.

## 1. Before you start

1. The robot is powered on and has finished starting.
2. DobotStudio Pro has switched the robot to TCP/IP secondary development mode and is then
   **closed completely**.
3. No other program, on this PC or the laptop, is connected to the robot.
4. The preflight has passed on this robot and Phase 0 is marked as passed
   (`scripts\phase.bat status` shows it). If it is not, the dashboard will not connect to the
   robot; see `docs/robot-day.md`.
5. For the control functions (sections 8 to 13): Phase 1 is marked as passed on the robot, and the
   Phase 2 robot test in `docs/robot-day.md` has been done before the dashboard is used for
   control day to day. Without the mark, the controls are missing or are greyed out and say that the
   function is locked until the previous phase has passed.
6. For jog and steps (sections 15 to 19): Phase 2 is marked as passed on the robot, the Phase 3
   robot test in `docs/robot-day.md` has been done, the six joint limits are entered and in force
   (section 17), and the arm's whole reach is clear.

## 2. Start the dashboard

1. Double-click `scripts\start.bat` in the `cr3-dashboard` folder. A console window opens and
   stays open. **That window is the dashboard server.**
2. Wait for the line `Dashboard: http://localhost:8000`. The browser opens by itself the first
   time. Otherwise open that address in the browser.
3. The page says "Connecting to the dashboard server." and then shows the status screen.

A server that was started again always begins with the arm **not claimed**: if the arm is found
enabled, it says so and you must press Enable (section 9) before the dashboard treats it as ready.

To try the dashboard without a robot, run `scripts\start.bat --sim`. A badge "Simulated robot"
is then shown and no robot is contacted.

If the window closes at once, or prints an error, see `docs/troubleshooting.md`.

## 3. Read the top bar

| Item | Meaning |
|---|---|
| Server | Whether this page is connected to the dashboard server. |
| Robot state | One word with a colour: green means the robot reports a normal state; amber means something needs attention; red or orange means a problem. The sentence next to it says what is going on and what to do. |
| Robot mode | The controller's mode number and name. |
| Robot speed ratio | The controller's own speed setting. Read only. |
| Control holder | "Monitoring only" in Phase 1. From Phase 2: "You have control", "Controlled by tab-xxxx" or "Nobody has control" (section 8). |
| Stop region | When no robot of the dashboard has passed Phase 1: the text "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." and no button. Otherwise the Stop button (section 10), with the caption "all robots" when every robot has passed Phase 1, or "{n} of {m} robots" (for example "1 of 2 robots") when only some have. A press latches every robot that has passed Phase 1; a robot it does not cover is stopped only with the physical E-stop. |
| Other robots | Only when `config.yaml` has more than one robot. A robot that is not the selected one gets one line next to the robot selector when it needs attention: a warning sign, its name, a colon and why. The why is its state (error, stop latched, external control or disconnected) or the Stop sequence's words "The arm has not stopped: press the emergency stop button", several of them joined by semicolons. Select that robot to see it and act. Nothing is shown for a robot that needs nothing. |

The sentence next to the robot state is one of these, from Phase 2:

| Sentence | What it means |
|---|---|
| The arm is powered off. | Press Power On. |
| The arm is starting up. This takes about 10 seconds. | Wait. |
| The arm is disabled; its brakes are on. | Press Enable when you want to use it. |
| The arm is enabled, but not by this dashboard session. Press Enable before moving it. | Someone else enabled it, or the dashboard was restarted while it was enabled. |
| Ready. | The arm is enabled by this dashboard and waiting. |
| Moving. | A jog, a step or a go-to is running (from Phase 3). |
| Running a queued move. | The state for a move that runs from the robot's own command queue. This version of the dashboard sends no queued move, so it should never show this sentence. If it does, keep your hand at the E-stop, save diagnostics and report it. |
| Drag mode: the arm can be moved by hand. | Drag mode is on (from Phase 4, section 22). |
| The robot's command queue is paused. Press Enable to resume it. | |
| Stopped. Press Clear Stop to allow motion again. | The Stop is set (section 10). |
| The robot has {n} alarm(s). See the alarm list. | Section 9, Clear Errors. |

A wide red banner appears when the dashboard is disconnected from the robot, the robot is not in
TCP mode, the robot is the wrong model, or something else is controlling the robot. Its text
says what to do. When the cause is removed the dashboard reconnects by itself; do not restart it.

**Stale values.** If numbers stop updating they are drawn in a faded style with the word
"stale". They keep their last value but are no longer live. Never read a stale value as current.

## 4. The panels

- **Status.** Joint angles with their travel against the limits (a joint row marked "limits not
  set" is shown against the model's ceilings until the controller's limits are written into
  `config.yaml`), the tool position and orientation, the state flags, the digital inputs and
  outputs (view only), the alarm list with cause and remedy, and the health of the two robot
  connections. **Refresh alarms** asks the robot for its alarms now.
- **Control** (from Phase 2). Section 8 to 12.
- **Jog and steps** (from Phase 3). Sections 15 to 19.
- **Points** (from Phase 4). Saved points, go-to and the drag-mode toggle. Sections 20 to 22.
- **Gripper** (from Phase 4, only when the robot has a gripper in `config.yaml`). Section 23.
- **Plots.** Joint angle, speed, current and temperature for the last minute. A gap in a plot
  means data stopped arriving there.
- **3D view.** The arm, driven by the joint angles the robot reports. Nothing is commanded from
  it. The line "model check" compares the picture's tool position with the robot's own; "ok" is
  within 1 mm.
- **Record.** See section 5.
- **Log.** The events of this session. The filter shows warnings and errors only; the toggle
  hides the command and reply entries.
- **Diagnostics.** See section 6.
- **Self-test.** See section 7.

**The window.** The page needs a browser window at least 1280 pixels wide and 720 high: maximise
it. A smaller window is not supported. The Stop button stays reachable in it, the page shows one
line, "This window is smaller than 1280 by 720. Parts of the dashboard are off the screen. Make
the window larger.", and parts of the dashboard can be off the screen. The line hides nothing and
greys out nothing; it goes when the window is large enough. The
list of saved points scrolls inside its own height, so the go-to and drag mode controls are never
pushed off the screen by a long list.

**The first press after the window was away.** The press that brings the browser window to the
front, after Alt+Tab or after you worked in another window, commands nothing, on any control:
nothing is sent, nothing is shown and no dialog opens. Press again. **Stop**, **Disable**, every
Cancel, Back and close button, and the controls that only change what you see (the robot
selector, the theme switch, the Log's filter, the view and plot buttons) work at the very first
press.

**A greyed-out control says why.** Every control that is greyed out has words beside or under it
that give the reason, for example "Stop is set. Clear Stop before moving the arm." under the jog
buttons, or "Type a name for the point." beside **Save** in the Points panel: do what they say.

## 5. Recording

1. Optionally type a short label.
2. Press **Start**. The panel shows the number of rows, the duration and "dropped".
3. Press **Stop** when done. A recording also stops by itself after one hour, or when free disk
   space is low.
4. The finished file is listed with its name, rows, size and status. Its full path is shown: it is
   in the `data\recordings` folder of the `cr3-dashboard` folder. Select the path text to copy it.
   The list shows the newest 50 recordings. When there are more, a line under the list counts the
   others, for example "3 older recordings are not listed here. They are CSV files on the PC that
   runs the server." Nothing is deleted: every recording stays in `data\recordings`.

A healthy recording has about 125 rows per second and "dropped" stays 0. A non-zero "dropped" is
shown in red: note it and save diagnostics.

## 6. Diagnostics

Press **Save diagnostics**, optionally after typing a note about what you saw. The panel shows
the full path of a zip file in the `data\diagnostics` folder. **Nothing is sent anywhere
automatically. Upload the zip by hand** to the cloud storage you were told to use.

Save diagnostics whenever something looks wrong, before you restart anything.

## 7. The timing self-test

It checks that this PC keeps up while the plots, the 3D view and a recording are all running.

1. Bring the dashboard tab to the front. Make sure the Plots and 3D view panels are visible.
2. Press **Run** in the Self-test panel. It takes 60 seconds. **Keep the tab in front the whole
   time.**
3. The result shows a verdict and every check with its value and limit. Anything that failed or
   was not met is listed. Save diagnostics afterwards and upload the file.

## 8. Who controls the robot (from Phase 2)

Only one browser tab at a time may control a robot. The others only watch. The top bar tells you
which one you are.

- The first tab opened gets control by itself. Another tab shows "Controlled by tab-" and four
  characters, its controls are disabled, and the hint "Another tab has control" is shown.
- For a moment after a page loads (normally well under a second) the hint reads "Control is being
  set up for this tab." and the controls refuse requests; wait for "You have control".
- **Take control** appears when nobody has control. Control is never handed to another tab by
  itself: after the holding tab closes, the lock is free and you press Take control.
- **Release control** gives it up.
- **Take Over** (in a tab that does not hold control) first halts the arm and waits for it to be at
  rest, for up to 3 seconds; then control passes to your tab and the other tab's controls are
  disabled. If the arm does not come to rest in 3 seconds the dashboard sets Stop for that robot and
  the take-over fails: the message says the arm did not stop for the take-over, and control stays
  where it was. **While the arm is in drag mode Take Over is refused** (section 22).
- When the holding tab is closed, control is kept for 5 seconds in case it comes back, and is then
  free. A tab whose page has been frozen for 5 seconds is disconnected by the server in the same
  way; reload it.
- The Stop button is available in every tab, whoever holds control.
- Monitoring, recording, diagnostics, the self-test and Refresh alarms need no control.

A dialog or request that belongs to one tab stops being valid if control moves to another tab.

## 9. Power, enable, disable and clear errors (from Phase 2)

These are in the Control panel, and need control. Each press is sent once and never repeated by
the dashboard. The panel shows what is running ("Enabling", with a bar that runs towards the
time limit) and then the result in words.

| Control | When | What it does |
|---|---|---|
| **Power On** | the arm is powered off | Powers the arm on. It takes about 10 seconds. The time limit is 30 seconds. After it the arm is disabled. |
| **Enable** | the arm is disabled, or enabled but not by this session, or paused, and at rest | Shows a dialog. The dialog names the payload: "Payload 1.3 kg at (0, 0, 60) mm will be set." and says to keep clear of the arm and the E-stop within reach. Press the confirm button within 30 seconds. The arm then holds its position under power. The result is "succeeded" only when the robot has accepted the command and reports itself enabled for a moment; the time limit is 10 seconds. From Phase 4, Enable and Power On are refused, with nothing sent, while the gripper is connecting: "The gripper is connecting. Try again when it has finished." Enable and Power On are also refused, with nothing sent, while a Stop sequence is still running (section 10): the page says "the arm is still stopping". |
| **Disable** | the arm is enabled | One press, no dialog. The robot's brakes come on. The result is "succeeded" when the robot reports itself disabled; the time limit is 5 seconds. The connection to the robot may drop and return by itself while this happens; from Phase 4 the gripper is then no longer connected, and you press Connect gripper again (section 23). |
| **Clear Errors** | the robot has an alarm | Asks the robot to clear its alarms. If an alarm remains, the result says it failed and the alarm list shows which one. |

- The confirmation is void if more than 30 seconds pass, if the arm moves, if another tab takes
  control, or if the robot's link drops or it raises an alarm. The dialog does not close by
  itself: it stays on the screen with its confirm button greyed out and the reason written in it
  (for example "The confirmation has expired. Cancel and ask again." or "This tab no longer holds
  control."), and only Cancel closes it. Press Cancel, then press Enable again.
- **A failed Enable is never retried by the dashboard.** In particular, if Clear Errors works and
  Enable then raises the same alarm again, read the alarm list; a joint-limit alarm, for example,
  returns at every Enable and has to be dealt with in DobotStudio Pro.
- The **payload** section shows the configured payload and the one the robot reports. Change it only
  if the tool on the arm changes. Save writes it to `config.yaml`; it takes effect when the
  dashboard is restarted. The payload is the weight and centre of the tool alone.
- The **Dashboard move speed** slider (5 to 100 %, starts at 25 % every time the dashboard starts)
  shows two
  speed limits, joint and tool. It limits later motion and sends nothing to the robot. It is not
  the "Robot speed ratio" in the top bar (section 16).
- **Recovering from the physical E-stop.** After the physical E-stop is pressed the arm is in
  error and powered off. Release the button, then press Clear Errors, Power On and Enable in this
  order. While the E-stop is still pressed, Clear Errors fails with "the robot has an alarm":
  release it first.

## 10. Stop (from Phase 2)

**Stop is a convenience, not a safety function. The physical E-stop is the safety device.**

- Press the **Stop** button once. It is in the Stop region on every tab, and it is never disabled.
  It needs no control and can be pressed in any tab. It is accepted in every state.
- **With two robots in `config.yaml`, one press stops every robot that has passed Phase 1**, not
  only the selected one: a Stop meant for one robot also sets the latch on the other, and each
  needs its own Clear Stop. The caption under the word STOP says which: "all robots" when every
  robot has passed Phase 1, "{n} of {m} robots" (for example "1 of 2 robots") when only some
  have. **A robot the button does not cover, one still at "Phase 0 passed", is stopped only with
  the physical E-stop**; its page shows no Stop status, no Clear Stop and no E-stop instruction.
  The dashboard has no Stop button only when no robot has passed Phase 1.
- Stop sets the **Stop latch**. The arm stays enabled. Control that would move the arm is refused
  until the latch is cleared. The top bar shows "Stopped. Press Clear Stop to allow motion
  again." and the Stop status says what the dashboard is doing.
- If the arm is not moving, Stop sends nothing to the robot. If it was moving (from Phase 3, a jog
  or a step), the dashboard ends the motion with a planned stop, which takes a fraction of a
  second and not an instant. If the arm is still moving when the planned-stop time has passed, it
  sends the robot a reset ("Sent a reset to the robot"), after another 1.0 second a disable ("Sent
  a disable to the robot"), and after another 1.5 seconds the page is covered by "Press the
  emergency stop button" with the text "The arm has not stopped. Press the emergency stop button now. The
  dashboard's Stop did not stop it." **Press the physical E-stop.** The Stop button stays visible
  and usable under that message. The planned-stop time is 1.5 seconds until a motion calibration
  is applied, and 1.0 to 2.5 seconds after (Phase 3, check 23 writes the applied value down), so
  the message comes 3.5 to 5.0 seconds after the press. When the dashboard itself ends a motion
  because of a fault, the reset is sent at once and the message comes 2.5 seconds after the fault
  (section 19). Do not wait for the message: if the arm does not stop, press the physical E-stop.
- **Stop from the keyboard while the mouse holds a button.** Before the motion, while nothing
  moves, a second person presses Tab (or Shift+Tab) until the Stop button shows the focus outline
  and takes their hands off the keys; the press that then starts the jog or Hold to run leaves the
  focus on Stop, the keys do not end the hold, and on your word one press of Space on Stop stops
  the arm with the planned stop, as a click would. Give Stop the focus before the motion, never
  during it: once a button is held, the number of key presses needed to reach Stop is not
  dependable.
- If the dashboard's connection to the robot is down, Stop cannot reach the robot at all. Use the
  physical E-stop.
- If no answer comes from the server within one second, the page says "The server did not confirm
  Stop. Use the emergency stop button." Do the same.
- **Clear Stop** needs control. It works only when the arm is at rest: every reported joint speed
  is below 0.5 deg/s and no joint angle has changed by more than 0.05 deg in the last 200 ms, with
  fresh data from the robot. Data that has gone stale never counts as at rest. Clear Stop may send
  the robot `Continue()` if its command queue is not running. **Clear Stop is refused with "the
  arm is still stopping"** while a Stop command is still queued or on its way to the robot; while
  drag mode is still on (the dashboard turns it off first); and, after a command that the Stop
  interrupted, until fresh data from the robot has come in after it. After a `StartDrag()` that
  the Stop interrupted and the robot never answered, that wait lasts up to 3.0 seconds. Wait a
  moment and press again. If it stays refused, the link to the robot is probably down: see
  `docs/troubleshooting.md`, section 8.
- Stop can be pressed with the arm disabled, powered off or in error; it stays set, and takes
  effect when the arm is enabled next. Clear it with Clear Stop.
- While Stop is set the dashboard offers Clear Stop, Enable and Disable (other controls that need
  control are disabled). **Disable is available while stopped.** Clear Stop is the normal way on.
  Enable under the latch is allowed when the arm is at rest and no Stop sequence is running;
  while one is running, Enable and Power On are refused with "the arm is still stopping".
  Disable is refused with the same words for up to 1.5 seconds while the Stop sequence's own
  disable is still outstanding: press it again.
- **From Phase 4, in drag mode:** Stop sends `StopDrag()` as its first command (also for drag mode
  that this dashboard session did not start), and the Stop sequence is finished only when drag mode
  is off and the arm is at rest (section 22). If drag mode does not turn off, the sequence goes on
  to the reset, the disable and the E-stop instruction: use the physical E-stop.
- **From Phase 4, the gripper:** Stop, Clear Stop, Disable, the idle timer and closing the dashboard
  **never move or open the gripper**. A gripper that holds an object keeps holding it. Jaws that
  are already moving finish their stroke. A gripper move that is waiting to be sent when Stop is
  pressed is thrown away and is not sent after Clear Stop (section 23).
- **From Phase 4, a delay:** without the reserved Stop connection (`reserve_stop_connection:
  false`, `docs/setup-guide.md`, section 4) a Stop command waits behind any command the robot has
  not answered. A Stop pressed while the arm is at rest **or in drag mode** can wait **up to 1.3
  seconds** behind one gripper exchange that is already on its way (about 1 millisecond with it).
  The gripper's polls go on in drag mode, so there the `StopDrag()` that ends drag mode is the
  command that can wait. The dashboard starts no gripper exchange during a jog, a step or a go-to,
  or while a Stop sequence runs, but an exchange already on its way when such a motion begins is
  not cut short: a fault in the first second of that motion can meet the same delay. Behind a
  `StopDrag()` the robot does not answer, the Stop sequence's next command waits 2 seconds or more; and a dashboard closed while the robot does not answer
  `StopDrag()` leaves the arm enabled and in drag mode (section 13). **Where drag mode or a
  gripper is used, use the reserved Stop connection when the Phase 0 report allows it.** It is set
  in Phase 2, in the Prepare of its robot test (`docs/setup-guide.md`, section 4, step 6), so that
  every Stop check tests the setting the robot will keep when drag mode and the gripper come. The
  physical E-stop is the quick way in any case.

## 11. When something else controls the robot (from Phase 2)

While the arm is enabled by this dashboard it expects the robot to change only because of the
dashboard's own commands. If DobotStudio Pro, another program or a person at the controller changes
it (it is disabled elsewhere, its speed setting changes, drag mode is switched on, the arm is moved,
or the robot is put in some other mode), the dashboard stops treating the arm as its own. A banner
says "Something other than this dashboard changed the robot ({what}). The dashboard is read-only
until you acknowledge this and enable again." Finish whatever the other program is doing, press
**Acknowledge**, then Enable if you want to use the arm.

Pressing the physical E-stop is not "something else": it shows as an alarm.

## 12. When nobody is looking (from Phase 2)

- Closing the browser tab only ends what the tab started. It does not disable the arm.
- If no browser is connected for the idle time (10 minutes unless `config.yaml` says otherwise), the
  dashboard disables the arm and leaves the notice "No browser has been connected for {n}
  minutes. The arm has been disabled." It does this for an enabled arm that the dashboard did not
  claim, and for a stopped arm once it is at rest. It never disables an arm that is in error, paused
  or in drag mode, but does so as soon as the state allows.
- While the arm is enabled by this dashboard, a recording is running or the self-test is running,
  the PC is kept from going to sleep.

## 13. Stop the dashboard

Close the console window, or press Ctrl+C in it. Both are normal. The window says it is
shutting down and closes. If the arm is enabled by this dashboard it is **disabled first**, which
takes up to 4 seconds: **do not turn the PC off or end the window with Task Manager during that
time.** (If Windows asks "Terminate batch job (Y/N)?" after Ctrl+C, answer Y.) After Ctrl+C the
window may show `Exit code 130.`: that is normal.

**Before you log off or shut Windows down, press Disable and wait for "disabled".** Windows may
end the dashboard without giving it time to disable the arm.

Only an orderly stop disables the arm. If the dashboard is killed, crashes, or the PC loses power,
nothing is disabled and the arm stays as it was, for example enabled and holding its position. When
the dashboard is started again it will say "The arm is enabled, but not by this dashboard session.
Press Enable before moving it."; press Enable (or Disable).

Closing only the browser tab does not stop the server; the console window stays open and the
page can be opened again.

From Phase 4: if the arm is in drag mode when the dashboard is closed in an orderly way, it sends
`StopDrag()` first and then disables the arm. If the robot does not answer that `StopDrag()`, the
disable reaches the robot only over the reserved Stop connection (section 10): without it the
arm is left **enabled and in drag mode** when the window closes, and the server's log records it
as an error. If the gripper is connected it sends `ModbusClose` for its connection; it sends no
command that moves the gripper. If the dashboard is killed in drag mode, or leaves the arm in drag
mode as above, the arm stays in drag mode (compliant: it moves under any push and may sink if the
payload is wrong; not yet observed on this robot) until someone acts; keep a hand on it, or press
the E-stop. The next start says "The arm is in drag mode that this dashboard session did not
start. Press Stop to turn drag mode off." Press Stop with a hand on the arm; if drag mode does not
turn off, use the physical E-stop. (On a robot on which drag mode is still locked, the same
message ends "Turn drag mode off at the robot." instead: section 22.)

A command that reaches the dashboard while it is closing is refused with "The dashboard server is
stopping." and nothing is sent to the robot. After an orderly stop the server's log file in
`data\logs` ends with the line `disconnected (shutdown)`: it is the last thing the dashboard
writes. A log that ends earlier means the stop may not have run to its end: save diagnostics, and
look at the top bar before you trust the arm's state.

Only one dashboard server can run on a PC. If you start a second one it refuses and names the
one that is running.

With monitoring only, nothing about the robot changes when the dashboard stops.

## 14. Pages that replace the dashboard

These full-page messages are final for that tab. Follow the instruction on the page.

| Page says | What to do |
|---|---|
| The dashboard server is not running. Start it; this page will reconnect by itself. | Double-click `scripts\start.bat`. |
| The dashboard server was restarted. Reload this page. | Press Reload (F5). |
| This page is from an older version of the dashboard. Reload it. | Press Reload (F5). |
| The user interface does not match the server. Run the update script. | Close the dashboard, run `scripts\update.bat`, start it again. |
| The dashboard server has stopped. This page will reconnect by itself. | Start it again with `scripts\start.bat`. |

## 15. Jog and steps (from Phase 3)

**This moves the arm.** The physical E-stop is the safety device; the dashboard's Stop, its limits
and its checks are not safety functions. Before you move the arm: its whole reach is clear and
nobody is near it, you have one hand on the mouse and the other at the E-stop, and the page reads
"Ready." (the arm is enabled by this dashboard, you hold control, no Stop is set). Use a mouse or
a touchscreen. **No key ever moves the arm.**

The panel **Jog and steps** has two sections and the joint limits. The 3D view sits beside it, with
the Status panel below, so that you can watch the arm in the picture while you jog. A button is greyed out whenever the dashboard
would refuse it, and the reason is written under the buttons: "Stop is set. Clear Stop before
moving the arm.", "The arm was not enabled by this dashboard session. Enable it here first.",
"The robot is not reporting fresh data.", "Another tab has control", "An operation is in
progress.", "A motion is running.", "A step is being planned.", "The robot is {state}. Moving needs
it enabled and idle." or, until the joint limits are in force, the message that they are not
configured (section 17), or, if the server reports a heartbeat timeout that is not longer than
the heartbeat interval, "The server reports a heartbeat timeout that is not longer than the
heartbeat interval. Jogging is unavailable." Only one motion exists at a time.

**Joint jog.** "Hold a button to move a joint. The motion stops when you let go." Each joint has a
minus and a plus button, "J1 −" and "J1 +" and so on. Press and hold: the joint turns, and the
motion status reads "Moving." Let go: the arm slows down and stops, and the status reads "Stopped:
the button was released." Plus raises the joint's angle in the Status panel; minus lowers it. If
the arm turns the other way from the 3D view or the angle readout, stop and do not use the
dashboard to move it until it has been looked at. A jog goes towards the joint's limit and stops
there by itself, 3 degrees inside the configured limit ("Finished: the move reached its end."); the
same button is then refused with "Joint N is at its limit in that direction." until you jog the
other way. Under the buttons a line shows what the speeds are based on: "Tool reach in use: 200
mm. Motion calibration: provisional. Jog speeds below are at Dashboard move speed 25 %." The
reach is the one the dashboard started with (section 17), and "provisional" means the assumed
values are in use until a measured calibration has been applied ("applied"). A button that is held keeps the motion alive: the page sends a signal every 100 ms, and
the dashboard stops the arm when the signals stop (section 18).

**Cartesian steps.** A step moves the tool tip a small distance in a straight line, or turns it.
Choose the **Frame**: **Base** moves along or turns about the robot's own base axes (whatever user
frame is active), **Gripper** along or about the tool's own axes. Choose the size: 1, 5 or 10 mm
for X, Y and Z, and 1 or 5 deg for Rx, Ry and Rz. Then **click** one of the twelve buttons ("X −",
"X +" and so on). A step is one click: the dashboard first plans the whole step (the line
"Planning the step."), asks the robot's own kinematics about it, shows the plan ("Plan ready: 0.8 s
at 12.5 mm/s tool speed.") and, when it is ready within 2 seconds, runs it by itself. Letting go of
the mouse does not stop a step. Stop does, and so does the E-stop. The status then reads "Finished:
the move reached its end."

- A step needs the dashboard to know the robot's **angle convention** if it turns the tool or moves
  along the gripper's axes. The dashboard works it out while the arm is in at least three clearly
  different tool orientations in one run; it starts again at every start. Until then such a
  step is refused ("The step was refused.") with a message that says how many more different
  orientations are needed. Jog the wrist joints to different orientations and click again. Steps
  along the base axes need no convention.
- A step that cannot be made is refused and nothing moves; the reason is shown under the step
  buttons, with the problem in words (see `docs/troubleshooting.md`, section 9). "The step was not
  ready in time. Click the step button again." and a sentence that begins "The plan is no longer
  valid:" mean nothing moved; click once more, after you have looked at the top bar.
- Steps and jogs only start with a real mouse or touch press. Space, Enter or any other key on a
  focused button does nothing, and neither does the press that only brought the browser window
  to the front (section 4).

## 16. The two speeds

- **Dashboard move speed** (Control panel): the dashboard's own setting for the moves it
  commands, from 5 to 100 %. It starts at 25 % every time the dashboard starts, and the line under
  it says what it means: "25 %: joints up to 4.5 deg/s, tool up to 62.5 mm/s". 100 % is the
  dashboard's caps, 18 deg/s for a joint and 250 mm/s for the tool unless `limits:` in
  `config.yaml` lowers them (they can never be raised above 36 deg/s and 250 mm/s). The dashboard
  enforces both caps itself, because the robot ignores its own speed setting for this kind of
  move. A joint jog can be slower than the joint figure: the tool tip may not exceed the tool cap,
  so the joints that lift the whole arm (J1 and J2) and long tools turn more slowly (with the
  default 200 mm reach, 14.9 deg/s at 100 %). The setting is read when a motion begins; changing
  it during a motion changes the next one. Changing it sends nothing to the robot.
- **Robot speed ratio** (top bar): the controller's own percentage, read only. The dashboard never
  sets it. If it changes while the arm is enabled by this dashboard, someone else changed it
  (section 11).

Neither is ever called just "speed".

## 17. Joint limits and the tool's reach

- **Joint limits.** The dashboard moves nothing until it knows the controller's limit for every
  joint. Read them in DobotStudio Pro, and enter them in the panel **Jog and steps**, section
  **Joint limits**, or in `joint_limits_deg` in `config.yaml`. While no limits are configured the
  form is empty: nothing is pre-filled, and you type the **Lower (deg)** and **Upper (deg)** of
  all six joints. **Save** (it needs control and sends nothing to the robot) does not save yet: it
  shows the twelve numbers back ("These limits will be saved. Check every number against
  DobotStudio Pro."), and only **Confirm and save** writes them; **Back** returns to the boxes.
  When limits are already configured, the form shows them (press **Show**). **They take effect
  when the dashboard is restarted** ("Takes effect when the dashboard is restarted."). Check
  afterwards: no Status row says "limits not set", and **Show** lists the numbers. You can
  enter limits narrower than the controller's, never wider than the model's ceilings (J3 within
  -155 to 155 degrees, the others within -360 to 360). A number that is wider than the
  controller's own limit is a mistake.
- **The margin.** The dashboard stops each joint 3 degrees inside its limit
  (`joint_limit_margin_deg` in `config.yaml`, 0.5 to 20). A joint that is already outside its
  soft range, for example after the limits were narrowed or after drag mode, can be moved inward and
  never further out.
- **Reach.** `end_effector:` `reach_mm` in `config.yaml` is the distance from the centre of the
  flange to the farthest point of the tool, in millimetres (default 200). It is an estimate. A
  longer tool makes joint jogs slower; too small a number makes the tool tip faster than meant.
  It is read at start, and the jog panel shows the value in use ("Tool reach in use: ... mm.").
- **Calibration.** After the characterisation run of `docs/robot-day.md` (check 22) a calibration
  file for each robot, `data\state\motion-calibration\<robot id>.json`, holds measured values for how
  far the arm trails its target, how long it takes to stop and to settle, and how long the dashboard
  waits for a held button. It is read when the dashboard starts, and is only ever read for the
  robot it was made for. Without it the dashboard uses the assumed values; the jog panel says
  "Motion calibration: provisional." until one is applied, and "applied." after. The report that
  makes the calibration uses only the real robot's records of the newest run of the dashboard (or
  those since a time you give); the records are kept on disk between runs. A calibration that
  cannot be used, or does not fit the configured joint speed cap, is announced at the start in the
  Log, and in the second case motion is unavailable for that robot until it or the cap is changed.

## 18. What stops a motion

Every motion ends with a **planned stop**: the arm slows to rest in a fraction of a second. It is
not instant, and none of the following is a safety function. **The physical E-stop is.**

| What happens | What the page says | Sets Stop? |
|---|---|---|
| You let go of the button, the pointer leaves the window, the window loses focus, the tab is hidden, you press the right mouse button, or the page stalls | "Stopped: the button was released." | no |
| A jog or step reaches its end, or a jog reaches a limit | "Finished: the move reached its end." | no |
| The dashboard stops hearing the held button's signal (every 100 ms; it waits about 0.3 s, less after the characterisation run) | "Stopped: the server stopped hearing from the held button." | no |
| The tab that started the motion is closed or loses its connection (a closing tab may end the motion as a release, because the page sends its own stop as it is hidden or unloaded, or as a closed connection) | "Stopped: the button was released." or "Stopped: the connection to the dashboard server closed." | no |
| The tab loses control (another tab took over) | "Stopped: this tab lost control." | no |
| The arm is halted by a take-over or by shutting the dashboard down | "Stopped: the arm was halted." | no |
| You press **Stop** (any tab) | "Stopped: Stop was pressed or set." | yes |
| The dashboard detects a fault (section 19), or an alarm, the E-stop or a lost link ends the motion | "Stopped: the dashboard detected a fault." | yes |

If the dashboard itself stops sending, because the server is killed or frozen, the commands that
were driving the arm stop arriving, and the arm is expected to come to rest by itself; what the
real arm does is measured in `docs/robot-day.md` (checks 16 and 17), and the physical E-stop is
the answer if it does not. A killed server does not disable the arm (section 13). A server that
was frozen and runs again finds that its motion loop was held up and sets Stop
(`loop_stalled`, section 19). While the server is frozen the page cannot reach it: about a third
of a second into the freeze the page's data go stale, which greys out the jog button, and the page
sends its own stop, which the server reads when it runs again. If the server stays frozen or
gone, the physical E-stop is the answer if the arm moves.

A motion that ended with a fault never reads "Finished: the move reached its end." or "Stopped:
the button was released.", and a go-to never reads "Arrived": it reads "Stopped: the dashboard
detected a fault.", even when you let go of the button at the same moment.

A stop that the page sends for a motion it started is read first: the dashboard ends the motion
even when the reason the page gave is not one it knows. (The hold-to-run signal and these stops
are conveniences, not safety functions.)

After a Stop, press **Clear Stop** once the arm is at rest (section 10). A refused press (the arm
did not move) is not a fault. After a fault (section 19), Clear Stop can be refused with "the arm
is still stopping" until the dashboard has sent its reset (`ResetRobot()`) to the robot: wait a
moment and press again.

## 19. When a motion ends in a fault

The top bar reads "Stopped. Press Clear Stop to allow motion again." and the Stop status says
"Stop is set because ..." and a cause in words. The motion status under the jog buttons reads
"Stopped: the dashboard detected a fault." The Log names the cause in one of these forms:

- "Stop latched by the motion loop: {name} ({measurements})." when the motion loop found the
  fault (for example `loop_stalled (gap_s 3.012, limit_s 0.15)`).
- "Stop latched: {words} ({name})." when the server ended the motion itself because of something
  that happened around it (the alarm, the E-stop, a lost link, a disable during the motion, the
  arm not settling, the orientation check, an internal error). The words are those in the table
  below.
- "Stop latched." or "Stop latched ({reason})." when someone pressed Stop.

A line "Motion ended (...: {name})." names the same cause. A motion that ended with a fault is
never shown as finished, released or arrived. **When the dashboard ends a motion
because of a fault it also sends the robot `ResetRobot()` as the first command of the Stop
sequence**, so that the controller drops the target it was following; the Log shows it as a line beginning with `ResetRobot()`. If the arm
is still not at rest 1.0 second later, `DisableRobot()` follows, and 2.5 seconds after the fault
the page is covered by "Press the emergency stop button" (section 10). The Stop status then shows
"Sent a reset to the robot" and "Sent a disable to the robot" for as long as each step lasts, and
"The arm is at rest" at the end. The physical E-stop is the safety device; none of this replaces
it.

Press Clear Stop only when the arm is at rest and you know why it happened. If the cause is not
clear, or it happens again, save diagnostics first. Right after a fault, Clear Stop is refused with
"the arm is still stopping" until the dashboard has sent its reset to the robot (the Log line that
begins with `ResetRobot()`): wait a moment and press again. If it stays refused, the dashboard's
link to the robot is down: wait for the dashboard to reconnect (the top bar says so), and if it
does not, see `docs/troubleshooting.md`, section 8, "Refusals". The causes, as the page shows them after
"Stop is set because":

| The page says | Name in the Log | Plain meaning | What to do |
|---|---|---|---|
| Stop was pressed | `operator` | You or someone else pressed Stop. | Clear Stop when ready. |
| the arm did not follow its commanded path | `tracking_error` | The arm trailed the dashboard's targets by more than it is allowed to for three checks in a row (about 0.1 s). The arm may have been blocked, pushed or overloaded, or it follows more slowly than assumed. | Check that nothing touches the arm and the payload is right. Clear Stop. If it repeats, save diagnostics. |
| the arm stalled | `stalled` | The dashboard commanded movement and the arm barely moved. The arm may be blocked, or the robot is ignoring motion commands (for example because its command queue is paused). | As above. Read the top bar. |
| the robot stopped reporting during motion | `stale_feedback` | Fresh data from the robot stopped while the arm was moving. See "A stopped feed" below. | Check the cable and the PC's load. Save diagnostics, and report the rule and the numbers (below). |
| the robot's state stopped allowing motion | `gate_failed` | While moving, something was no longer true: the arm was not enabled or was disabled, the robot's mode changed, the command queue stopped, or something else took over the robot. The Log names the check (for example `not_enabled`, `mode`, `queue_stopped`, `wrong_robot`) or says "the arm was disabled or changed during a motion". | Read the top bar and the Log. |
| a limit was about to be crossed | `guard_violation` | A target would have taken a joint past its soft limit, too far ahead of the arm, or too far from the one before; the dashboard held it back and stopped. | Check the joint limits (section 17). If it repeats with the limits right, save diagnostics. |
| the tool speed went above its cap | `tool_speed` | The tool moved more than 20 % faster than its cap for two checks in a row. | Save diagnostics. |
| the robot refused a motion command | `servoj_rejected` | The robot refused a motion command. | Save diagnostics. Do not repeat. |
| the motion loop paused for too long | `loop_stalled` | The dashboard's motion loop was held up for more than 0.15 s (a very busy or frozen PC or process). | Close other programs; run the self-test (section 7). |
| the arm was still moving after the motion ended | `not_settled` | The arm was still moving after the motion had ended, for longer than the settle time. | Check that nothing is pushing the arm; save diagnostics. |
| the arm took too long to stop | `stop_overrun` | A planned stop took longer than allowed; the Stop sequence takes over (section 10): the E-stop instruction may follow. | If the arm is still moving, the physical E-stop. |
| an internal error in the motion calculation | `generator_error` | An internal fault in the motion calculation. | Save diagnostics. |
| the connection used for motion commands was lost | `motion_link_lost` | The connection that carries motion commands dropped. The arm comes to rest by itself. | Wait for reconnection; Enable again if the top bar asks. |
| the orientation the move relied on is no longer verified | `orientation_check` | While a step ran, the angle convention the plan relied on was no longer verified. | Save diagnostics. |
| the robot has an alarm | `alarm` | The robot raised an alarm during the motion, or the physical E-stop was pressed. The Log says "the robot raised an alarm, or the emergency stop was pressed, during a motion". | Read the alarm list. After the E-stop: release it, Clear Errors, Power On, Clear Stop, Enable (section 9). |
| the dashboard link to the robot was lost | `dashboard_down` | The connection the dashboard uses for commands dropped during the motion. | Wait for the dashboard to reconnect; Enable again if the top bar asks. |
| the arm did not stop when the dashboard asked it to | `halt_failed` | A take-over, or the shutdown of the dashboard, asked the arm to stop and it did not come to rest in time. | If the arm is still moving, the physical E-stop. Save diagnostics. |
| an internal error in the server ended the motion | `internal` | The server's own check found that its record of a motion and the motion loop disagreed, so it ended the motion. The Log also shows an error notice "Internal error: the server showed a motion that the motion loop was not running." | Save diagnostics and report it. |

**A stopped feed.** A stale-feedback fault says which freshness rule failed and the numbers it was
judged on: `rule` is `silent` (no packet for too long), `frozen_clock` (the controller kept
repeating a packet, its clock not advancing), `backlog` (packets arrived late, carrying old
data) or `no_sample` (no data at all); and `age_ms`, `lag_ms` and `controller_dt_ms` are the
age of the last packet, how late it was, and the controller's own time step. When the motion loop
found it, the Log line "Stop latched by the motion loop: stale_feedback (...)" lists them. In
every case they are in the saved diagnostics (the Stop event in `events.jsonl`, and the motion
record in `motion_records.jsonl`, whose field `fault_detail` holds them). **Save diagnostics and
report these numbers:** the name alone cannot tell a cable from a busy PC from a controller that
holds its packets.

Some names are in the saved diagnostics only, in a motion record's `fault`, and never become the
cause of a Stop: `arm_moved` (the arm was not where the move was planned to start), `motion_active`
(another motion was already running), `aborted` (the motion was cancelled), `session` (this
dashboard session was no longer enabled), `latched` (Stop was already set). If the page has no
words for a cause, it shows the name with spaces instead; the meaning is in this table.

A planned step can also be refused at the moment it starts because the tool frame changed after
the plan was made (`tool_changed`). The page then shows "The plan is no longer valid: the robot's
active tool changed after it was planned. Ask for a new one." Nothing moved and no Stop is set;
click the step again.

## 20. Saved points (from Phase 4)

**Saving a point sends nothing to the robot and moves nothing.** The panel **Points** keeps the
arm's position under a name. A point is the six joint angles, the tool's pose and the numbers of
the user frame and tool frame that were active when you saved it, as the robot reported them.

- **Save.** Type a name in **Point name** (1 to 40 characters after the blanks at both ends are
  removed; no control characters and no invisible formatting characters; unique among the
  robot's points, and capitals do not count, so Home and home are the same name; the box starts
  empty) and press **Save**. A dialog "Save
  this position?" shows the six angles, the pose and the active frames that will be stored.
  Compare them with the Status panel and press **Save point**. The arm must be **at rest**, the
  data fresh and your tab must hold control; the arm need not be enabled, so you can save a point
  with the arm disabled. Otherwise **Save** is greyed out and the reason is under it ("The arm
  is not at rest.", "Another tab has control", "The robot is not reporting fresh data."). A robot
  can hold 500 points. A refused name shows the server's message ("A point needs a name.", "A point
  name is at most 40 characters.", "Another point is already called '...'.").
- **Rename.** **Rename** on the point's row opens a box with the present name; type a new one and
  press **Rename**. The numbers do not change.
- **Re-teach.** Move the arm to the new position and press **Re-teach**. The dialog "Replace the
  stored position?" shows the stored and the present angles side by side. **Re-teach** replaces the
  stored position by the arm's present one. The arm must be at rest.
- **Delete.** **Delete** opens "Delete the point ...? This cannot be undone." and **Delete point**
  deletes it.
- **Flags on a row.** "arm is here" says that every measured joint is within 0.1 deg of the point;
  it is not a warning. **Two flags mean that the point cannot be gone to:** "frames differ" (the
  active user or tool frame of the robot is not the one the point was taught in) and "outside the
  joint limits" (a joint of the point lies outside the soft range the dashboard keeps inside the
  controller's limits). Such a point can still be shown, renamed, re-taught and deleted; the two
  **Check ... path** buttons are greyed out for it with the reason written under the row.
- Points are kept in the file `data\points.json` (a simulated robot's in `data\sim\points.json`,
  so that a position taught on the simulator is never offered to the real arm). A point belongs to
  a robot's id at its address: if you point the id at another address, its old points are not shown,
  and they stay in the file. Every tab sees the list; only the tab that holds control changes it.
  A rename, a re-teach or a delete makes a path that was already checked for that point no longer
  valid (section 21).
- **The four dialogs** (save, rename, re-teach, delete) send nothing to the robot. A latched Stop
  does not disable them; losing control does. A dialog whose action is no longer possible stays
  on the screen with its confirm button greyed out and the reason written in it ("This tab no
  longer holds control." or "The confirmation has expired. Cancel and ask again."), and only
  Cancel or Escape closes it.
- **A points file written by a newer version.** If `data\points.json` was written by a newer
  version of the dashboard than the one installed, the Points panel says so and saved points and
  go-to are unavailable; monitoring, power, jog and Stop work as before. The file is left as it
  is. Update to the version that wrote it (`docs/setup-guide.md`, "Updating").

## 21. Go to a point (from Phase 4)

**This moves the arm.** The physical E-stop is the safety device; the dashboard's Stop, its limits
and its checks are not safety functions. Before you move the arm: its whole reach is clear and
nobody is near it, you have one hand on the mouse and the other at the E-stop, and the page reads
"Ready." Use a mouse or a touchscreen. **No key ever moves the arm.** Set **Dashboard move
speed** low first (5 %), as in section 16.

1. **Check the path.** On the point's row press **Check joint path** (every joint turns at once and
   they arrive together) or **Check linear path** (the tool follows a straight line to the point's
   pose). Nothing moves. The card in "Go to a point" shows "Checking the path: N %." and then
   "Path ready: {n} s, tool travel {n} mm, tool speed {n} mm/s, largest joint travel {n} deg,
   valid for {n} s." The path is valid for 60 seconds, and only while the arm stays where it is.
2. **Hold to run.** Press and hold **Hold to run**. The arm moves only while you hold it. Let go
   and the arm slows to a stop in a fraction of a second; it is not instant. The status reads
   "Moving." and at the end "Arrived (within {x} deg)." where x is how far the joints were from the
   point when the arm settled. Letting go, the pointer leaving the window, the window losing focus,
   a closed tab and the other ways of section 18 end the motion in the same way. A path that was
   not run to its end leaves the arm where it stopped, and the path is used up. A press that
   only brought the browser window to the front does not start the motion (section 4). A go-to
   that ended with a fault never reads "Arrived": it reads "Stopped: the dashboard detected a
   fault." and Stop is set (section 19).
3. **Hold to continue.** After you let go short of the point, once the arm is at rest and your tab
   still holds control, the page asks **once** for a new path from where the arm now is, and the
   button reads **Hold to continue**. Asking moves nothing; the arm moves only when you hold the
   button. After Stop, a fault, a halt, a lost control, a Disable or an alarm, and while the robot
   is in external control, paused or powered off, the page asks for nothing: check the path
   again.
4. **A plan that is no longer valid.** The card or the status says "The plan is no longer valid:
   {reason}. Ask for a new one." when the path no longer fits: the point was changed (renamed,
   re-taught or deleted) after it was checked; the active user or tool frame changed; the arm moved
   after it was checked; the active tool changed; the path ran out of time; it was already used;
   another tab took control; or the robot session was reset (a lost link, an alarm, a disable).
   **Nothing moved and no Stop is set.** Look at the top bar, press **Check ... path** again and
   run the new one.
5. **A refusal** of the path (shown on the card) says why in words: the point or a part of the path
   is outside the joint limits, the frames differ, the straight line needs the angle convention to be
   verified (section 15), the robot has no joint solution for the point, the path passes a singular
   pose, or the controller refused. `docs/troubleshooting.md`, section 10, lists them. The arm does
   not move.

A go-to is a motion like a jog: one at a time, at the dashboard's speed setting, with the same
checks (section 18) and the same faults (section 19). From a pose beyond a soft limit a go-to to a
point inside the limits is planned and runs; a go-to to a point further outside is refused. If the
arm moved inward since the path was checked, the path is no longer valid ("the arm moved"): check
it again.
The check that finds a stalled arm compares how far the target and the arm have travelled along
their paths, so a joint that turns back on a straight line is not mistaken for a stall.

## 22. Drag mode (from Phase 4)

**What it is.** In drag mode the arm is free to move under your hand; the dashboard commands no
motion. Nothing keeps the arm where it is except your hand. **The physical E-stop is the safety
device.** Do not use drag mode alone: a second person stands at the E-stop, and you keep a hand on
the arm from the moment you confirm until drag mode has ended and the arm has been seen to hold
(the one exception is the drift test of `docs/robot-day.md`, Phase 4, check 11, which has its own
precautions). Hold the arm at the forearm or wrist, never at the gripper. **Before any jog, step
or go-to, take your hand off the arm, step back out of its reach, and put that hand at the
E-stop.**

- **Turn it on.** In the panel Points, section "Drag mode", press **Turn drag mode on**. The dialog
  "Turn on drag mode?" says "The arm will move freely under your hand. Keep a hand on the arm before
  you confirm." Put a hand on the arm, then press **Turn on drag mode**. If the dialog's action
  stops being possible while it is open (Stop is set, the arm is not at rest, drag mode is
  already on, or this tab lost control), the dialog stays, its confirm button is greyed out and
  the reason is written in it, for example "Drag mode is already on."; press Cancel. Both are mouse or touch
  presses; keys do nothing. It sends `StartDrag()`. It is refused, with nothing sent, unless the arm
  is "Ready.", at rest, the joint limits are configured and **every joint is inside its soft
  range** ("Joint {n} is outside its limit margin. Jog it inward before turning on drag mode.").
  While it is on, the top bar reads "Drag mode: the arm can be moved by hand.", the page says "Drag
  mode is on: the arm moves freely under your hand. Stop turns it off." and jog, steps and go-to are
  greyed out.
- **What the page says about drag mode.** Under the toggle one sentence: "Drag mode is on.",
  "Drag mode is off." or "Drag mode: unknown (no fresh data).". It says "off" only when fresh data
  from the robot shows drag mode off, and "on" whenever the data shows it on, in any state of the
  arm. **Unknown is not off:** keep your hand on the arm until the page says off. When drag mode
  is on while the top bar shows another state (for example Stop is set), an alert replaces the
  hint: "Drag mode is on while the robot is {state}: keep a hand on the arm. If it does not turn
  off, use the physical E-stop." The toggle then does not offer to turn drag mode on.
- **Turn it off.** **Turn drag mode off** (it sends `StopDrag()`), or one of the rules below, or
  Stop. The arm holds where you left it, and the next jog or go-to starts from there. Paths checked
  before drag mode are void ("the arm moved") unless the arm is back within 0.1 deg of where it was.
- **What ends it by itself.** Each of these puts a notice in the Log:
  - A joint reaches its soft limit (3 degrees inside the controller's limit unless set otherwise):
    "Drag mode was turned off because J{n} reached its limit margin. Jog it back inward." No Stop is
    set. You can then jog that joint inward, with your hand off the arm and at the E-stop; jogging
    it outward and turning drag mode on again are refused until it is back inside.
  - Nobody holds control (you released it, or the holding tab was closed and its five seconds ran
    out, or no browser has been connected for 10 seconds): "Drag mode was turned off because no
    browser tab holds control." No Stop is set. This is so that an arm is not left compliant and
    unattended.
  - The connection to the robot was lost and came back while drag mode was on: "Drag mode was
    turned off because the connection to the robot was interrupted. Press Enable before moving the
    arm." No Stop is set.
  - The arm is moved by hand **faster than 1.2 times the tool speed cap** (300 mm/s with the
    default cap of 250 mm/s) on two checks in a row: this **sets Stop** with the cause "the arm
    was moved by hand faster than drag mode allows" (`drag_speed`). Clear Stop once the arm is at
    rest.
  - If drag mode does not turn off when asked (by you or by one of these rules), Stop is set with
    the cause "drag mode did not turn off when the dashboard asked" (`drag_stop_failed`) and the
    Stop sequence goes on to the reset, the disable and the E-stop instruction. **Use the physical
    E-stop if the arm is still free.**
  An alarm or the physical E-stop in drag mode ends it as any alarm does; `StopDrag()` is not sent
  (the controller does not accept it in error). Clear Errors, as in section 9.
- **Why Take Over is refused.** A second tab must not take the arm out of the hands of the person
  guiding it. While the arm is in drag mode, started here or not, **Take Over** is refused with
  "drag mode is on: end it in the tab that has control, or press Stop". Control stays where it is
  and nothing is sent to the robot. End drag mode in the tab that holds control, or press Stop in
  any tab, or close the holding tab: drag mode then ends by itself after its five seconds, and Take
  control (or Take Over) is possible. On a robot on which drag mode is still locked (before
  "Phase 3 passed"), where Stop does not turn drag mode off, the refusal says "drag mode is on:
  turn it off at the robot" instead: drag mode was started outside the dashboard, and it is turned
  off there.
- **Stop is available in every tab**, whoever holds control. It sends `StopDrag()` first; when the
  controller accepts it, drag mode ends and the arm holds. Clear Stop is possible once drag mode
  is off and the arm is at rest. If drag mode does not turn off, the Stop sequence escalates
  (section 10): use the physical E-stop.
- **Drag mode that comes on while Stop is set.** A drag-mode command that was still on its way
  when Stop was pressed, or drag mode started at the pendant, can turn drag mode on under a latched
  Stop. The dashboard sends `StopDrag()` again, and the Stop sequence runs again, up to three
  times. If drag mode is still on, the page says "Drag mode is on although Stop is set and the
  dashboard could not turn it off. Use the physical E-stop." Keep a hand on the arm, and press the
  physical E-stop (the second person does).
- **Drag mode that this session did not start.** The page says "The arm is in drag mode that this
  dashboard session did not start. Press Stop to turn drag mode off." (for example after the
  dashboard was killed in drag mode and started again). Press Stop. That wording is shown only
  where Stop turns drag mode off: from Phase 4 (once Phase 3 is marked as passed) and on a
  simulated robot. On a robot on which drag mode is still locked (Phases 1 to 3), drag mode can
  only have been started outside the dashboard, Stop does not turn it off, and the page says "The
  arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot."
  Turn it off at the robot, with a hand on the arm, or press the physical E-stop.
- **Saving a point in drag mode** is allowed when the arm is at rest (section 20). In drag mode
  hold the arm at the forearm or wrist, never at the gripper; do not press Open, Close or the
  slider while your hand is on the arm (the gripper's controls work in drag mode, section 23).
- **Drift.** If the arm sinks or drifts when you let go, the payload (its mass or centre) is
  probably wrong for the tool: save diagnostics and tell the person who set it up. Changing the
  payload or the tool reach makes the motion calibration unusable until the characterisation run is
  repeated (`docs/setup-guide.md`, section 4).
- The idle timer never disables the arm in drag mode; the rule that ends drag mode when nobody
  holds control acts first.

## 23. The gripper (from Phase 4)

The panel **Gripper** is shown when the robot has an `end_effector:` in `config.yaml`. **The jaws
move with force. Keep fingers, hands and sleeves out of them.** Never put a hand between the jaws
or under an object the gripper holds. Before any jog, step or go-to, take your hand off the arm,
step back out of its reach and put that hand at the E-stop; in drag mode hold the arm at the
forearm or wrist, never at the gripper, and do not press Open, Close or the slider while a hand is
on the arm. Every control reacts to a mouse or touch press only; a key on a button or on the
slider changes nothing, and a press that only brought the browser window to the front does
nothing (section 4).

- **Connect gripper.** **Nothing is sent to the gripper until you press Connect gripper**: the note
  says "The gripper is not connected. Nothing is sent to it until Connect gripper is pressed." The
  dashboard never connects by itself. After every restart of the dashboard, lost connection to the
  robot, power-off or gripper failure you press it again. It needs your tab to hold control, no Stop
  set, and the arm **disabled** or enabled but not claimed by this dashboard ("Connect the gripper
  while the arm is disabled, before Enable."). It opens the robot's Modbus connection to the
  gripper (`ModbusCreate`) and reads its registers; the note reads "Connecting to the gripper.",
  then Connection reads "ok" and the button disappears. If the robot has no free Modbus connection
  because earlier software left them open, it closes all five and tries once more. If it fails the
  note says why (below, and `docs/troubleshooting.md`, section 10).
- **The readings.** Connection (ok, not connected, failed), Homed (yes or no), Grip, Opening and
  Target (0 is closed, 1000 is open; per mille of the stroke) and Force (%). They read "-" while the
  gripper is not connected. **Grip** reads "moving", "at its target, holding nothing", "holding an
  object" or "the object was lost". The jaws stopped on something before their target: "holding an
  object". It then let go: "the object was lost", which the gripper keeps until its next command.
  The Log notes "The gripper caught an object." and "The gripper dropped an object." The readings
  are shown as stale after two seconds without an answer, and **the gripper is not read while the
  arm moves** ("The gripper is not read while the arm moves."): a drop during a motion is reported
  when the motion has ended.
- **Home.** A gripper must be homed before it is used. Press **Home**, read "Home the gripper? The
  jaws will open fully. Anything it is holding will be released." and press **Home the gripper**.
  If the dialog's action stops being possible while it is open, it stays with its confirm button
  greyed out and the reason written in it; press Cancel.
  **Nothing may be between the jaws, and Home releases an object that is held.** It needs the arm at
  rest. The page reads "Homing." and the controls are greyed out until it ends. A gripper that is
  already initialised and was confirmed at an earlier Home (the confirmation is kept in
  `data\state\end-effector\`) shows Homed "yes" after Connect gripper without a new Home, also after
  the dashboard was restarted with an object held; changing `open_at_1000` in `config.yaml`
  needs a new Home. After Home **look at the jaws: they must be open.** If the page says Homed
  "yes" but the jaws are visibly closed, the gripper homed by closing although it reported
  opening: do not press Home, Open, Close or the slider again, stop using the gripper, save
  diagnostics and report it (the dashboard's protection against homing by closing does not hold
  for this gripper). Changing `open_at_1000` cannot change the direction in which it homes. If
  Home ends with "The gripper's position register runs the other way from the configuration. Open
  and Close stay locked.", look at the jaws and stop there. Do not change `open_at_1000` to make
  the message go away: save diagnostics and report it. The one case in which that setting is
  changed, and who changes it, is in `docs/robot-day.md`, Phase 4, check 17.
- **Open, Close and the slider.** **Open** moves to 1000, **Close** to 0, the slider to the value you
  choose (at most four moves a second while you drag, and the final value once when you let go).
  They are greyed out until the gripper is homed, and while a motion or an operation runs. They
  work with the arm disabled, enabled, in drag mode and paused, never while the arm is moving or
  Stop is set.
- **Force.** The box **Force (20 to 100 %)** shows the force read from the gripper; it starts empty
  when none was read. Type a whole number from 20 to 100 and press **Apply**. It takes effect at the
  next move. Grasp a first object that is soft and worthless, at the lowest force. **Never hold an
  object between the jaws:** stand it there on a box or a block so that it stays by itself, take
  both hands away from the gripper, one near the E-stop, and only then press Close.
- **A move waiting when a motion starts.** A move or a force that is still waiting to be sent when
  a jog, a step or a go-to starts, or when the dashboard is closed, is discarded as at Stop: press
  Open or Close again afterwards.
- **What Stop does to the gripper: nothing.** "Stop does not open or stop the gripper. Jaws that
  are moving finish their stroke." A held object stays held. Stop, Disable, the idle timer and
  closing the dashboard send no gripper command, and a move that is waiting to be sent when Stop is
  pressed is discarded and never sent later. The only way to let go is **Open** (or Home).
  Without the reserved Stop connection a Stop pressed with the arm at rest or in drag mode can
  wait up to 1.3 seconds behind one gripper exchange that is already on its way, and so can a
  fault in the first second of a motion that began while one was on its way (section 10).
- **What the failures mean.** Connection "failed" or "not connected" with a note: the gripper does
  not answer (check its cable and that the arm is powered), the robot had no free Modbus connection,
  the gripper did not accept a setting, the connection took too long, the connection to the robot
  was interrupted, or the arm was powered off. In each case press **Connect gripper** again once
  the note's condition is met. A failure never sets Stop and never changes the arm's state. The one
  way it reaches the arm: if the robot stops answering the dashboard for a gripper request, the
  dashboard's connection to the robot is lost once and returns, the arm's session is reset and Enable
  is needed again. This is why Connect gripper is accepted only while the arm is disabled or not
  claimed. Each message is in `docs/troubleshooting.md`, section 10.
- **Enable while the gripper connects, and Disable.** While Connect gripper runs, Enable and Power
  On are refused with "The gripper is connecting. Try again when it has finished.", and a Disable
  may drop the dashboard's connection to the robot, which leaves the gripper not connected ("The
  connection to the robot was interrupted, so the gripper is no longer connected. Press Connect
  gripper."): press Connect gripper again, with the arm disabled.
- The mass to configure for the gripper (1.3 kg in `PLAN.md`, 1.2 kg in the maker's manual) is for
  the owner to decide, and it is settled before Phase 2, because the payload goes out with every
  Enable from Phase 2 on; see `docs/setup-guide.md`, section 4.

More help: `docs/troubleshooting.md`.
