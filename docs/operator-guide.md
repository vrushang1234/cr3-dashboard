# Operator guide: the dashboard in Phase 1 (monitoring only)

This guide is for the person at the bench PC. In Phase 1 the dashboard **only watches** the
robot: it shows where the arm is, records what the robot reports and writes diagnostics files.
It cannot power on, enable or move the robot, and it has no Stop button. **The physical
emergency stop is the safety device.** Keep it within reach whenever the robot is powered.

Install the dashboard first: `docs/setup-guide.md`.

## 1. Before you start

1. The robot is powered on and has finished starting.
2. DobotStudio Pro has switched the robot to TCP/IP secondary development mode and is then
   **closed completely**.
3. No other program, on this PC or the laptop, is connected to the robot.
4. The preflight has passed on this robot and Phase 0 is marked as passed
   (`scripts\phase.bat status` shows it). If it is not, the dashboard will not connect to the
   robot; see `docs/robot-day.md`.

## 2. Start the dashboard

1. Double-click `scripts\start.bat` in the `cr3-dashboard` folder. A console window opens and
   stays open. **That window is the dashboard server.**
2. Wait for the line `Dashboard: http://localhost:8000`. The browser opens by itself the first
   time. Otherwise open that address in the browser.
3. The page says "Connecting to the dashboard server." and then shows the status screen.

To try the dashboard without a robot, run `scripts\start.bat --sim`. A badge "Simulated robot"
is then shown and no robot is contacted.

If the window closes at once, or prints an error, see `docs/troubleshooting.md`.

## 3. Read the top bar

| Item | Meaning |
|---|---|
| Server | Whether this page is connected to the dashboard server. |
| Robot state | One word with a colour: green means the robot reports a normal state; amber means something needs attention; red or orange means a problem. The sentence next to it says what is going on and what to do. |
| Robot mode | The controller's mode number and name. |
| Speed ratio | The controller's own speed setting. Read only. |
| Control holder | "Monitoring only": this dashboard does not control the robot. |
| Stop region | Reads "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." There is no button. |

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

## 8. Stop the dashboard

Close the console window, or press Ctrl+C in it. Both are normal. The window says it is
shutting down and closes. In Phase 1 nothing about the robot changes when the dashboard stops.
Closing only the browser tab does not stop the server; the console window stays open and the
page can be opened again.

Only one dashboard server can run on a PC. If you start a second one it refuses and names the
one that is running.

## 9. Pages that replace the dashboard

These full-page messages are final for that tab. Follow the instruction on the page.

| Page says | What to do |
|---|---|
| The dashboard server is not running. Start it; this page will reconnect by itself. | Double-click `scripts\start.bat`. |
| The dashboard server was restarted. Reload this page. | Press Reload (F5). |
| This page is from an older version of the dashboard. Reload it. | Press Reload (F5). |
| The user interface does not match the server. Run the update script. | Close the dashboard, run `scripts\update.bat`, start it again. |
| The dashboard server has stopped. This page will reconnect by itself. | Start it again with `scripts\start.bat`. |

More help: `docs/troubleshooting.md`.
