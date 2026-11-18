# Operator guide: the dashboard

This guide is for the person at the bench PC. What the dashboard may do on a robot depends on
which phases have been marked as passed on it (`scripts\phase.bat status` shows it):

- **Phase 0 passed: Phase 1 features, monitoring only.** The dashboard **only watches** the
  robot: it shows where the arm is, records what the robot reports and writes diagnostics files. It
  cannot power on, enable or move the robot, and it has no Stop button. Sections 1 to 7 and 14
  apply.
- **Phase 1 passed: Phase 2 features, control.** The dashboard can also power the arm on, enable
  it, disable it and clear its errors, has a Stop button and a control lock, and disables the arm
  when it is left alone or closed. **It still cannot move the arm.** Sections 8 to 13 apply as
  well. In this guide "from Phase 2" means these features.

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
  speed limits, joint and tool. It limits later motion and sends nothing to the robot.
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
- If the arm is not moving, Stop sends nothing to the robot. If it was moving, the dashboard
  stops it, and if it is still moving after 1.5 seconds it sends the robot a reset ("Sent a reset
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

More help: `docs/troubleshooting.md`.
