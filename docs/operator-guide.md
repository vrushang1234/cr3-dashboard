# Operator guide: the dashboard

This guide is for the person at the bench PC. What the dashboard may do on a robot depends on
which phases have been marked as passed on it (`scripts\phase.bat status` shows it):

- **Phase 0 passed: Phase 1 features, monitoring only.** The dashboard **only watches** the
  robot: it shows where the arm is, records what the robot reports and writes diagnostics files. It
  cannot power on, enable or move the robot, and it has no Stop button. Sections 1 to 7 and 14
  apply.
- **Phase 1 passed: Phase 2 features, control.** The dashboard can also power the arm on, enable
  it, disable it and clear its errors, has a Stop button and a control lock, and disables the arm
  when it is left alone or closed. **These features cannot move the arm.** Sections 8 to 13 apply
  as well. In this guide "from Phase 2" means these features.
- **Phase 2 passed: Phase 3 features, jog and steps.** The dashboard can also **move the arm**:
  joints by holding a button, and the tool by small clicked steps. Sections 15 to 19 apply as
  well. In this guide "from Phase 3" means these features.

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
| Stop region | In monitoring only: the text "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." and no button. From Phase 2: the Stop button (section 10). |

The sentence next to the robot state is one of these, from Phase 2:

| Sentence | What it means |
|---|---|
| The arm is powered off. | Press Power On. |
| The arm is starting up. This takes about 10 seconds. | Wait. |
| The arm is disabled; its brakes are on. | Press Enable when you want to use it. |
| The arm is enabled, but not by this dashboard session. Press Enable before moving it. | Someone else enabled it, or the dashboard was restarted while it was enabled. |
| Ready. | The arm is enabled by this dashboard and waiting. |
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

## 5. Recording

1. Optionally type a short label.
2. Press **Start**. The panel shows the number of rows, the duration and "dropped".
3. Press **Stop** when done. A recording also stops by itself after one hour, or when free disk
   space is low.
4. The finished file is listed with its name, rows, size and status. Its full path is shown: it is
   in the `data\recordings` folder of the `cr3-dashboard` folder. Select the path text to copy it.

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
  rest, for up to 3 seconds. Then control passes to your tab and the other tab's controls are
  disabled. If the arm does not come to rest in 3 seconds the dashboard sets Stop for that robot and
  the take-over fails: the message says the arm did not stop for the take-over, and control stays
  where it was.
- When the holding tab is closed, control is kept for 5 seconds in case it comes back, and is then
  free. A tab whose page has been frozen for 5 seconds is disconnected by the server in the same
  way; reload it.
- The Stop button works in every tab, whoever holds control.
- Monitoring, recording, diagnostics, the self-test and Refresh alarms need no control.

A dialog or request that belongs to one tab stops being valid if control moves to another tab.

## 9. Power, enable, disable and clear errors (from Phase 2)

These are in the Control panel, and need control. Each press is sent once and never repeated by
the dashboard. The panel shows what is running ("Enabling", with a bar that runs towards the
time limit) and then the result in words.

| Control | When | What it does |
|---|---|---|
| **Power On** | the arm is powered off | Powers the arm on. It takes about 10 seconds. The time limit is 30 seconds. After it the arm is disabled. |
| **Enable** | the arm is disabled, or enabled but not by this session, or paused, and at rest | Shows a dialog. The dialog names the payload: "Payload 1.3 kg at (0, 0, 60) mm will be set." and says to keep clear of the arm and the E-stop within reach. Press the confirm button within 30 seconds. The arm then holds its position under power. The result is "succeeded" only when the robot has accepted the command and reports itself enabled for a moment; the time limit is 10 seconds. |
| **Disable** | the arm is enabled | One press, no dialog. The robot's brakes come on. The result is "succeeded" when the robot reports itself disabled; the time limit is 5 seconds. The connection to the robot may drop and return by itself while this happens. |
| **Clear Errors** | the robot has an alarm | Asks the robot to clear its alarms. If an alarm remains, the result says it failed and the alarm list shows which one. |

- The confirmation is void if more than 30 seconds pass, if the arm moves, if another tab takes
  control, or if the robot's link drops or it raises an alarm. Press Enable again.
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
  It needs no control and works from any tab. It is accepted in every state.
- Stop sets the **Stop latch**. The arm stays enabled. Control that would move the arm is refused
  until the latch is cleared. The top bar shows "Stopped. Press Clear Stop to allow motion
  again." and the Stop status says what the dashboard is doing.
- If the arm is not moving, Stop sends nothing to the robot. If it was moving (from Phase 3, a jog
  or a step), the dashboard ends the motion with a planned stop, which takes a fraction of a
  second and not an instant, and if it is still moving after 1.5 seconds it sends the robot a reset ("Sent a reset
  to the robot"), after another 1.0 second a disable ("Sent a disable to the robot"), and after
  another 1.5 seconds, at most 4 seconds in all, the page is covered by "Press the emergency stop
  button" with the text "The arm has not stopped. Press the emergency stop button now. The
  dashboard's Stop did not stop it." **Press the physical E-stop.** The Stop button stays visible
  and usable under that message.
- If the dashboard's connection to the robot is down, Stop cannot reach the robot at all. Use the
  physical E-stop.
- If no answer comes from the server within one second, the page says "The server did not confirm
  Stop. Use the emergency stop button." Do the same.
- **Clear Stop** needs control. It works only when the arm is at rest: every reported joint speed
  is below 0.5 deg/s and no joint angle has changed by more than 0.05 deg in the last 200 ms, with
  fresh data from the robot. Data that has gone stale never counts as at rest. Clear Stop may send
  the robot `Continue()` if its command queue is not running.
- Stop can be pressed with the arm disabled, powered off or in error; it stays set, and takes
  effect when the arm is enabled next. Clear it with Clear Stop.
- While Stop is set the dashboard offers Clear Stop, Enable and Disable (other controls that need
  control are disabled). **Disable is available while stopped.** Clear Stop is the normal way on.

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
  ready in time. Click the step button again." and "The step plan is no longer valid. Click the
  step button again." mean nothing moved; click once more, after you have looked at the top bar.
- Steps and jogs only start with a real mouse or touch press. Space, Enter or any other key on a
  focused button does nothing.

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

A line "Motion ended (...: {name})." names the same cause. **When the dashboard ends a motion
because of a fault it also sends the robot `ResetRobot()` at once**, so that the controller drops
the target it was following; the Log shows it as a line beginning with `ResetRobot()`. If the arm
is still not at rest about a second later, `DisableRobot()` follows. The Stop status then shows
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
the plan was made (`tool_changed`). The page then shows "The step plan is no longer valid. Click
the step button again." or "The plan is no longer valid: the robot's active tool changed after it
was planned. Ask for a new one." Nothing moved and no Stop is set; click the step again.

More help: `docs/troubleshooting.md`.
