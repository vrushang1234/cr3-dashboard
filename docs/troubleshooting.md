# Troubleshooting

Find the message you see, read what it means, do the action. If it does not help, **save
diagnostics** (the Diagnostics panel, or the preflight's zip) and upload the file by hand. Do not
restart the robot or the PC first: a restart loses the evidence.

The physical emergency stop is the safety device. Nothing in this software replaces it.

## 1. Messages in the dashboard about the robot connection

| Message | What it means | What to do |
|---|---|---|
| Phase 0 has not been passed on this robot, so the dashboard will not connect to it. Run the preflight tool, then mark Phase 0 as passed with the phase command. | The dashboard is locked out of this robot on purpose. | Run `scripts\preflight.bat`. When it passes: `scripts\phase.bat pass 0 --robot cr3`. Start the dashboard again. |
| Connecting to the robot. | The first attempt is under way. | Wait a few seconds. |
| The robot at {host} refused a connection on port {port}. Check that the robot is powered on and has finished starting. | Nothing is listening on that port. | Power the robot on, wait for it to finish starting. The dashboard retries by itself. |
| No answer from {host} on port {port}. Check the network cable, that this PC has a 192.168.5.x address, and that the robot is powered on. | Nothing answered at all. | Check the cable and the robot's power. In a Command Prompt run `ipconfig` and look for `192.168.5.10`. Run `ping 192.168.5.11`. |
| Could not connect to {host}:{port}. Check the network cable and this PC's network settings. | The network reported an error. | As above. Check that the cable is in the right socket. |
| The robot is not in TCP/IP mode, or another program has control. In DobotStudio Pro switch the robot to TCP/IP secondary development mode, then close DobotStudio Pro. The dashboard will connect by itself. | The robot is in another mode, or DobotStudio Pro holds the connection. | Do exactly what the message says. Do not restart the dashboard. |
| The robot closed the connection on port {port}. Close DobotStudio Pro and any other program connected to the robot. Reconnecting. | Something else connected and the robot dropped this connection. | Close DobotStudio Pro, and check the laptop is not connected. |
| The robot stopped answering on port {port}. Reconnecting. | A reply did not arrive in time. | Wait. If it repeats, check the cable, then save diagnostics. |
| The robot sent an answer this software does not understand. Reconnecting. | A reply was in an unexpected format. | Save diagnostics and upload it. |
| Status packets from the robot stopped. Check the network cable. Reconnecting. | The live data stream stopped. | Check the cable. If it repeats, save diagnostics. |
| The robot's status packets are not in the expected format. Reconnecting. | Data arrives but cannot be read. | Save diagnostics and upload it. |
| The dashboard is shutting down. | The server is stopping. | Nothing. |

While a link is down the dashboard tries again after 0.2, 0.5, 1 and then every 2 seconds, so it
recovers by itself when the cause is removed.

## 2. State messages in the top bar

| Message | What it means | What to do |
|---|---|---|
| The robot has {n} alarm(s). See the alarm list. | The robot reports alarms. If the list shows numbers only, a notice (`alarm_tables_missing`) says "The alarm tables could not be read; alarms are shown as numbers only.": the dashboard's own alarm tables are damaged or missing, so look the numbers up in DobotStudio Pro, run `scripts\doctor.bat --no-robot` and report it. | Read the alarm list in the Status panel: it gives the cause and remedy. With the monitoring-only version nothing can be cleared from the dashboard; clear alarms in DobotStudio Pro, and save diagnostics first if the cause is unclear. From Phase 2 press **Clear Errors** (section 8); alarms that come back or that it cannot clear are cleared in DobotStudio Pro. |
| Something other than this dashboard is controlling the robot (robot mode: ...). The dashboard is read-only. | The robot is in a mode the dashboard did not cause (for example, DobotStudio Pro is moving it). | Finish what the other program is doing. The message goes away when the mode returns to normal. |
| Something other than this dashboard changed the robot ({what}). The dashboard is read-only until you acknowledge this and enable again. | While the arm was enabled by this dashboard, it was disabled elsewhere, its speed setting was changed, drag mode was switched on, the arm moved, or the robot went into a mode that is not normal operation (modes 2, 8 or 11). | Find out what did it (DobotStudio Pro open? someone at the controller?). Press **Acknowledge**, then Enable. The robot's own E-stop is not "something else": it shows as an alarm. |
| The arm is powered off. / The arm is disabled; its brakes are on. | Plain descriptions of the arm's state. | From Phase 2: Power On, then Enable, when you want to use it. |
| The arm is starting up. This takes about 10 seconds. | Power On is running. | Wait. If it is still starting after 30 seconds the Power On fails with a time-out (section 8). |
| The arm is enabled, but not by this dashboard session. Press Enable before moving it. | The arm was enabled by someone else, or the dashboard was restarted (or killed) while it was enabled. | Press Enable (and confirm), or Disable. The idle timer also disables it if no browser is connected for the idle time. |
| Ready. | The arm is enabled by this dashboard. | Nothing. |
| The robot's command queue is paused. Press Enable to resume it. | The robot's queue is paused or not running. | Press Enable. |
| Stopped. Press Clear Stop to allow motion again. | The Stop is set. | Press Clear Stop when the arm is at rest (section 8). |
| The robot reports type {value} ({name}), but the configuration says {model}. The dashboard stays read-only. Correct config.yaml and restart. | You are connected to a different robot model than the one configured. | Check the address in `config.yaml`. Close the dashboard, fix the file, start again. |
| {robot name}: {why} | A line with a warning sign next to the robot selector, only with more than one robot in `config.yaml`: a robot that is not the selected one needs attention. The why is its state (error, stop latched, external control or disconnected) or "The arm has not stopped: press the emergency stop button", several joined by semicolons. | Select that robot and deal with it as its own top bar says. For the emergency stop words, press the physical E-stop. |
| This window is smaller than 1280 by 720. Parts of the dashboard are off the screen. Make the window larger. | The browser window, or the display, is smaller than the page needs. Nothing is hidden or greyed out by it, and Stop stays reachable. | Maximise the browser window (`docs/setup-guide.md`, section 8). |

## 3. Full-page messages in the browser

| Page says | Meaning | What to do |
|---|---|---|
| The dashboard server is not running. Start it; this page will reconnect by itself. | The page cannot reach the server. | Double-click `scripts\start.bat`. |
| The dashboard server was restarted. Reload this page. | The page belongs to an earlier run of the server. | Press F5. |
| This page is from an older version of the dashboard. Reload it. | The page and the server differ. | Press F5. |
| The user interface does not match the server. Run the update script. | The web page was built for another version. | Close the dashboard, run `scripts\update.bat`, start again. |
| The dashboard server has stopped. This page will reconnect by itself. | The server was closed. | Start it again with `scripts\start.bat`. |
| The dashboard's user interface does not match this server. Close this window, run the update script, then start the dashboard again. | The same fault found when the server started. | Close the dashboard, run `scripts\update.bat`, start again. |
| Connection to the dashboard server lost. Reconnecting. (yellow banner) | The page lost its connection. | Wait. If it stays, check that the server window is still open. |
| Error "The Host header is not the address of this server" or "Requests from other web pages are not allowed" | The page was opened from an address other than `http://localhost:8000` or `http://127.0.0.1:8000`, or by another web page. | Open the address printed by `start.bat` exactly. |

## 4. `start.bat` messages and exit codes

| Message or code | What to do |
|---|---|
| Run scripts\setup.bat first. | The environment does not exist yet. Run `scripts\setup.bat`. |
| Python 3.14 was not found. Install it from python.org for your own account. (code 3) | Install Python 3.14 with the `py` launcher. |
| Code 4: the configuration is missing or invalid, ending with "Fix config.yaml, then start again." | The lines above it name the field in `config.yaml`. Fix the file. |
| Code 4 with a line for `robots[0].id` that ends "is a reserved Windows device name, and a robot id becomes file and folder names, which Windows would refuse; choose another id" | The robot's `id` is one of `con`, `prn`, `aux`, `nul`, `com1` to `com9` or `lpt1` to `lpt9`, which Windows keeps for itself. Choose another id (`docs/setup-guide.md`, section 4, step 2): a new id makes the robot a new one, with no phase passed on it. |
| Code 5: a server is already running | The message names its process. Use that window, or close it first. Only one dashboard can run, and only one program may talk to the robot. |
| Code 5: "Another dashboard on this PC is already connected to the robot. Close it before starting this one." | Another program of this project on this PC holds the robot: a dashboard of another folder, the preflight or `reset_check`. Close it, then start again. The laptop is not seen by this check: make sure nothing there is connected. |
| Port {port} is in use by another program. Close it, or set server.port in config.yaml. (code 6) | Close the other program, or change `server.port`. |
| The user interface is missing or out of date. Run scripts\update.bat (or scripts\setup.bat). (code 7) | Run `scripts\setup.bat`. |
| The dashboard server stopped unexpectedly (exit code {n}). Restarting (k of 5). | The server crashed, or was killed, and is restarting. A crashed or killed server does not disable the arm: if it was enabled it stays enabled, and the restarted dashboard says it was not enabled by this session; press Enable or Disable. If it happens again, save diagnostics, and upload `data\logs` files too. After five restarts in ten minutes it gives up with code 70. |
| Exit code 130 | You ended the dashboard with Ctrl+C. Normal. |
| The server did not stop in time; ending it. (code 130) | After Ctrl+C or a closed window the server did not finish stopping within its time, and `start.bat` ended it by force. The arm may still be enabled: see "The arm after an exit, a crash or the idle timer" in section 8, and press Disable when the dashboard is started again. Save diagnostics. |

## 5. Checks of `scripts\doctor.bat`

Run `scripts\doctor.bat --no-robot` to check the installation without touching the robot. Run
`scripts\doctor.bat` (only on the bench, with the dashboard closed and nothing else connected) to
include the robot checks. It changes nothing. It ends with exit code 0 when no line is `[FAIL]`,
and with exit code 1 when one is.

| Check | If it fails |
|---|---|
| D01 Python | The wrong Python is in use. Run `scripts\setup.bat`. |
| D02 Packages | Packages differ from the lock file. Run `scripts\setup.bat`. |
| D03 Version | Only information; a warning means tracked files were modified. Run `git status` and ask before changing anything. |
| D04 Node.js | Install the Node.js version named in `frontend\.nvmrc`. A warning only: Node.js is needed to build, not to run. |
| D05 User interface build | Run `scripts\update.bat` (or `scripts\setup.bat`). |
| D06 Configuration | The lines name the field in `config.yaml`. Fix the file. Later robot checks are skipped. |
| D07 Data directory | The `data` folder cannot be written, or less than 2 GB is free. Free disk space; check the folder's permissions. |
| D08 Server | A server holds the lock but does not answer. Close it (Task Manager if needed), then try again. |
| D09 Port | The port is used by another program. Close it, or change `server.port`. |
| D10 Phase lock | The phase-lock file cannot be read, so every robot stays locked. Run `scripts\phase.bat status`; it says what to move away. Then mark the phases again. A dashboard that starts with such a file shows the error notice `phase_lock_unreadable`: "The phase-lock file could not be read, so every robot is locked. Run the phase command to see why." |
| D11 Timer | A warning: this PC's timer is coarse or slow. Close other programs, run the self-test, upload the result. |
| D15 Process priority | A warning: the running server has a different priority than `server.process_priority` says. Restart the dashboard. If the dashboard log says the priority could not be set, the dashboard still works; run the self-test and upload the result. |
| D12 Robot connection | As the "refused", "no answer" and "could not connect" rows of section 1. |
| D13 TCP mode | As the "not in TCP/IP mode" row of section 1. |
| D14 Status packets | The status stream is not readable, or the robot type is not the configured one. Close DobotStudio Pro; check the model in `config.yaml`. |

D12 to D14 are skipped when the dashboard is running: only one program talks to the robot at a
time.

## 6. `phase.bat` refusals

Exit code 0 means done; every refusal below ends with exit code 1, except the one that says to
stop the dashboard first, which ends with exit code 5.

| Message | What to do |
|---|---|
| There is no robot "{id}" in config.yaml. | Use the id from `config.yaml` (`cr3`). |
| Phase {n} cannot be marked as passed on {id}: the last phase passed there is {level}. | Phases go in order. Mark the earlier one first. |
| {id} is at {level}. Revoking can only lower the level (to below {level}). | The phase tool's `revoke` was given a level that is not below the robot's present one. Run `scripts\phase.bat status` and give `--to` a lower level (`docs/setup-guide.md`, section 7). |
| Stop the dashboard first. The change takes effect when it is started again. (code 5) | Close the dashboard window. |
| This command must be typed at the PC. | Run it by hand in a Command Prompt, not from a script. |
| Not confirmed. Nothing was changed. | Type the confirmation exactly as shown. |

## 7. Preflight problems

The preflight's check codes and what to do about each are in `docs/robot-day.md`, Phase 0. What
`scripts\preflight.bat` ends with, in its exit code:

| Exit code | What it means | What to do |
|---|---|---|
| Exit code 0 | The result is `PASS` or `PASS_WITH_WARNINGS`. | Read the warnings; upload the zip. |
| Exit code 1 | The result is `FAIL`: a check failed. The zip is written. | Read the `[FAIL]` lines and `docs/robot-day.md`, Phase 0; upload the zip. |
| Exit code 3 | The wrong Python ran ("This tool needs Python 3.14. Found ..."). It connected to nothing. | Run it as `docs/robot-day.md` says, with `py -3.14`. |
| Exit code 4 | The diagnostics file could not be written; the report is still printed. | Check that the folder (`data\diagnostics`, or the one given with `--out`) can be written and has room. |
| Exit code 5 | A dashboard server on this PC holds the robot. It printed "Another dashboard server is already running (process {pid}, port {port})." and "Stop the dashboard first. The preflight did not connect to the robot." It sent nothing and wrote no file. When it does not know the holder the words say process 0, port 0. | Close the dashboard (and the `start.bat` window), or whichever program of this project holds the robot, and run it again. The laptop is not seen by this check: make sure nothing there is connected. |
| Exit code 70 | An internal error ("The preflight stopped because of an internal error."). The zip holds the details if it could be written. | Upload the zip, or the text on the screen, and report it. Do not run it again and again. |
| Exit code 130 | You pressed Ctrl+C ("Interrupted. No diagnostics file was written." if it was before the checks). | Run it again when you are ready. |

## 8. Control, Stop and the control lock (from Phase 2)

The physical emergency stop is the safety device. The dashboard's Stop is not a safety function.
If anything about the arm worries you, press the physical E-stop first and read this afterwards.

### Results of Enable, Power On, Disable, Clear Errors and Clear Stop

The Control panel shows the last result with a reason in words. Nothing is retried by the
dashboard.

| Reason shown | What it means | What to do |
|---|---|---|
| the robot did not confirm in time | The robot did not reach the expected state within the time limit (Power On 30 s, Enable 10 s, Disable 5 s, Clear Errors 3 s, Clear Stop 2 s). | Look at the top bar and the alarm list. Do not repeat the action more than once. Save diagnostics. |
| the robot rejected the command | The robot answered the command with an error. | Read the alarm list. Save diagnostics. Do not press it again until you know why. |
| the robot has an alarm | An alarm appeared or remains. After the physical E-stop this is expected while the button is still pressed. | Release the E-stop, then Clear Errors. If an alarm remains, read its cause in the alarm list. |
| the connection to the robot was lost | The link dropped during the action. | Wait for the dashboard to reconnect. The arm may be in a different state from what you asked: read the top bar before doing anything. |
| Stop was pressed (code `stopped`) | The Stop was pressed while this action was pending. The action was ended and nothing further was sent for it. | Press Clear Stop when the arm is at rest. The arm may or may not have been enabled already; the top bar says. |

While an operation is running the Control panel names it in the page's words: `power_on` "Powering
on", `enable` "Enabling", `disable` "Disabling", `clear_error` "Clearing errors", `clear_stop`
"Clearing Stop", `drag_start` "Starting drag mode" and `drag_stop` "Stopping drag mode", with a bar
that runs towards its time limit. Nothing was sent when the result says it was refused.

The sentence "Something other than this dashboard changed the robot ({what})" (section 2)
completes {what} with one of these, in the page's words:

| Code | {what} |
|---|---|
| `disabled_elsewhere` | it was disabled from somewhere else |
| `speed_ratio_changed` | its robot speed ratio was changed from somewhere else |
| `drag_started_during_session`, `drag_started_elsewhere` | drag mode was started from somewhere else |
| `moved_during_session`, `moved_elsewhere` | the arm was moved from somewhere else |
| `mode_brake_open_during_session` | a brake was opened from somewhere else |
| `mode_recording_during_session` | trajectory recording was started from somewhere else |
| `mode_jog_during_session` | the arm was jogged from somewhere else |

Find out what did it (DobotStudio Pro open? someone at the controller?), press **Acknowledge**,
then Enable.

### Refusals

A refusal is shown next to the control, and nothing was sent to the robot.

| Reason shown | What it means | What to do |
|---|---|---|
| this function is locked until the previous phase has passed on this robot | The phase has not been marked as passed. | `scripts\phase.bat status`; see `docs/robot-day.md`. |
| another tab has control | Only one tab at a time controls. | Press Take control (if nobody has it) or Take Over in this tab. |
| the arm did not stop for the take-over | The arm was not at rest within 3 seconds, so the dashboard set Stop for that robot. Control stayed with the old tab. | Wait for the arm to be at rest, press Clear Stop in the tab that holds control, try again. |
| the robot is in a state that does not allow it | The command does not apply in this state. | Read the top bar's sentence. |
| another operation is still running | | Wait for the result. |
| the dashboard link to the robot is down | | Wait for the dashboard to reconnect. Stop cannot reach the robot while it is down: use the physical E-stop if needed. |
| the robot is not reporting fresh data | No data, or old data, from the robot. Stale data never counts as at rest. | Check the cable; wait. |
| drag mode is on: end it in the tab that has control, or press Stop | Take Over was pressed while the arm is in drag mode (from Phase 4, and on a simulated robot: where Stop turns drag mode off). Nothing was sent and control did not move. | Section 10. |
| drag mode is on: turn it off at the robot | Take Over was pressed while the arm is in drag mode on a robot on which drag mode is still locked (Phases 2 and 3): drag mode was started outside the dashboard, and Stop does not turn it off. Nothing was sent and control did not move. | Turn drag mode off at the robot, with a hand on the arm, or press the physical E-stop. Then Take Over. |
| the arm is not at rest | Enable, Clear Stop, Take Over and others need every reported joint speed below 0.5 deg/s and no joint angle changed by more than 0.05 deg in 200 ms. | Wait a moment. If the arm is really still and this stays, save diagnostics. |
| the arm is still stopping (`stop_in_progress`) | The Stop sequence has not finished. **Clear Stop** is refused while a Stop command is still queued or on its way to the robot, while drag mode is still on (the dashboard turns it off first), and, after a command that the Stop interrupted, until fresh data from the robot has come in after it (after a `StartDrag()` that was interrupted and never answered: up to 3.0 s). **Disable** is refused for up to 1.5 s while the Stop sequence's own disable is still outstanding. **Enable** and **Power On** are refused while a Stop sequence is in progress (with the arm at rest under the latch, Enable is allowed). After a fault, the dashboard also keeps Clear Stop refused until it has sent its reset (`ResetRobot()`) to the robot. | Wait a moment and press again. If the red "Press the emergency stop button" message appears, press the physical E-stop. If Clear Stop stays refused with this message, the dashboard link to the robot is probably down, so the reset cannot be sent: see "the dashboard link to the robot is down" above, wait for the dashboard to reconnect, and press again. If it still stays refused, save diagnostics and report it. |
| Stop is not set | Clear Stop with nothing to clear. | Nothing. |
| nothing needs acknowledging | Acknowledge with no banner. | Nothing. |
| the dashboard server is stopping (`shutting_down`: "The dashboard server is stopping.") | A command reached the server while it was closing. Nothing was sent to the robot. | Nothing: the server is closing. Start it again with `scripts\start.bat` when you want it. |
| the confirmation is no longer valid | The Enable dialog was open more than 30 seconds, was already used, was opened in another tab, or the arm moved, or the robot's session was reset (link lost, alarm, disable) after it was opened. | Press Enable again and confirm within 30 seconds. The dialog does not close by itself: its confirm button is greyed out, the reason is written in it ("The confirmation has expired. Cancel and ask again." or "This tab no longer holds control.") and only Cancel closes it. |
| this tab has not synchronised its clock with the server yet | The tab has only just connected. | Wait a few seconds and press again. |

### Requests the server refuses

Each of these is shown as a message on the page and nothing was sent to the robot.

| Code | The page says | What to do |
|---|---|---|
| `token_missing` | The session token is missing. Reload the page. | Press F5. |
| `token_invalid` | The dashboard server was restarted. Reload this page. | Press F5. |
| `build_mismatch` | This page is from an older version of the dashboard. Reload it. | Press F5; if it stays, section 3. |
| `bad_host`, `bad_origin` | The Host header is not the address of this server. / Requests from other web pages are not allowed. | Open the address `start.bat` printed (section 3). |
| `shutting_down` | The dashboard server is stopping. | The server is closing. |
| `unknown_robot` | There is no robot called {id}. | Pick a robot of the selector; the ids are those of `config.yaml`. |
| `already_recording` | A recording is already running. | Press Stop in the Record panel first. |
| `not_recording` | No recording is running. | Nothing: it had ended already. |
| `disk_low` | Less than {n} MB of disk space is free, so recording was not started. | Free disk space (the `data` folder). |
| `selftest_running` | A self-test is already running. | Wait for it; it takes 60 seconds. |

### Stop

The Stop status in the top bar names the phase of the Stop sequence in the page's words:

| Phase (code) | The page says | What it means |
|---|---|---|
| `planned_stop` | Stopping the arm | The dashboard ended the motion with a planned stop and waits for the arm to come to rest. |
| `reset_robot` | Sent a reset to the robot | The arm was still moving when the planned-stop time had passed (1.5 s until a motion calibration is applied, 1.0 to 2.5 s after): `ResetRobot()` was sent. After a fault the dashboard detected, the reset is sent at once. |
| `disable_robot` | Sent a disable to the robot | The arm was still moving after another second: `DisableRobot()` was sent. |
| `estop_required` | The arm has not stopped: press the emergency stop button | The whole sequence has run and the arm still moves: 3.5 to 5.0 s after Stop was pressed (4 s until a motion calibration is applied), or 2.5 s after a fault the dashboard detected. The full-page message of the next table follows. **Press the physical E-stop.** |
| `at_rest` | The arm is at rest | The sequence has ended. Clear Stop is possible when nothing else is refusing it (see "the arm is still stopping"). |

| What you see | What it means | What to do |
|---|---|---|
| "The server did not confirm Stop. Use the emergency stop button." | No answer from the server within one second. | Press the physical E-stop. Then check the server window. |
| "Sent a reset to the robot", then "Sent a disable to the robot" | The arm was still moving after Stop, so the dashboard escalated. | Press the physical E-stop if the arm is still moving. Save diagnostics afterwards. |
| Full-page "Press the emergency stop button": "The arm has not stopped. Press the emergency stop button now. The dashboard's Stop did not stop it." | The arm kept moving through the whole Stop sequence. | **Press the physical E-stop now.** The Stop button stays usable on top of this page. Save diagnostics afterwards. |
| Clear Stop is not available | The arm is not yet at rest, this tab does not hold control, or data is stale. | Wait; check the top bar and the control holder. |

### Control lock

| What you see | What to do |
|---|---|
| "Controlled by tab-xxxx" and the controls are disabled | Another tab (maybe an old one) holds control. Close it, or press Take Over. |
| "Control is being set up for this tab." | The tab holds control but has not yet synchronised its clock with the server (it takes five messages). | Wait a moment. If it stays for more than a few seconds, reload the page. |
| "Nobody has control" | Press Take control. Control is never given out again by itself after a tab closes. |
| The page was frozen or the PC was busy for 5 seconds and control is gone | The server disconnects a silent tab and frees its control after a further 5 seconds. Reload the page and press Take control. |

### The arm after an exit, a crash or the idle timer

| What you see | What it means | What to do |
|---|---|---|
| Notice (`idle_disable`): "No browser has been connected for {n} minutes. The arm has been disabled." | The idle timer disabled the arm. | Enable it again when you need it. |
| The dashboard starts and says the arm is enabled but not by this session | The server was killed or crashed, or the PC lost power, so it could not disable the arm; or someone enabled it. | Press Enable (confirm) or Disable. |
| The arm is still enabled after you closed the window or pressed Ctrl+C | The shutdown did not finish within 4 seconds, or Windows ended the dashboard early. The server's log in `data\logs` of an orderly stop ends with the line `disconnected (shutdown)`; a log that ends earlier means the stop did not run to its end. | Start the dashboard and press Disable. Save diagnostics. Always press Disable before logging off or shutting Windows down. |
| The arm is not disabled when the arm was in error, paused, or in drag mode that this session did not start at exit | The dashboard never disables from those states, and it sends no `StopDrag()` at exit for drag mode it did not start (from Phase 4): that drag mode is left on. | Disable it when the state allows. For drag mode: put a hand on the arm or press the physical E-stop, start the dashboard and press Stop (section 10). On a robot on which drag mode is still locked (before "Phase 3 passed"), Stop does not turn drag mode off: turn it off at the robot. |
| The arm is still enabled and in drag mode after the dashboard was closed (from Phase 4) | The robot did not answer `StopDrag()` at the exit, and without the reserved Stop connection the disable could not be sent behind it (`docs/operator-guide.md`, section 13). | Keep a hand on the arm, or press the physical E-stop. Start the dashboard and press Stop (section 10). Use the reserved Stop connection where the preflight allows it (`docs/setup-guide.md`, section 4, step 6). |

### After the physical E-stop

1. Release the E-stop button as its label shows.
2. Press **Clear Errors**. If it fails with "the robot has an alarm" and the E-stop is still
   pressed, release it and press again. If another alarm remains, read it in the alarm list; some
   alarms are cleared in DobotStudio Pro (close the dashboard first).
3. Press **Power On** and wait (about 10 seconds).
4. Press **Enable** and confirm.

If Enable fails again with the same alarm, it will fail every time: do not keep pressing it.
Save diagnostics.

### Payload

| What you see | What to do |
|---|---|
| A warning in the Log (`payload_mismatch`) that the payload the robot reports differs from what was sent | Record it and save diagnostics. Nothing else changes. Whether the robot reports the payload at all after Enable is one of the things the Phase 2 test records. |
| Payload saved, but the robot uses the old values | Payload changes take effect when the dashboard is restarted. Close it (disable the arm first) and start it again. |

## 9. Jog, steps and motion faults (from Phase 3)

The physical emergency stop is the safety device. If the arm does something you did not expect,
let go of the mouse button, and if it is not at rest at once, or you have any doubt, press the
physical E-stop. Read this afterwards. Do not repeat the action that did it. Save diagnostics
before you restart anything.

### Why a jog or step button is greyed out

The reason is written under the buttons.

| What it says | What to do |
|---|---|
| Locked until phase 2 has passed on this robot (passed so far: ...). | Phase 2 is not marked on this robot. `scripts\phase.bat status`; see `docs/robot-day.md`. |
| This build does not implement this function. | The installed version is not the tested version (it is older than the one that has jog and steps). Update to the tested version: `docs/setup-guide.md`, "Updating". Do not update to `phase-0`, `phase-1` or `phase-2`. |
| The joint limits are not configured; set joint_limits_deg in config.yaml. / Joint limits are not configured. Enter them below and restart the dashboard. | Enter the six limits (Joint limits section, or `config.yaml`) and restart the dashboard (`docs/setup-guide.md`, section 4). |
| The motion calibration does not fit the configured joint speed cap; motion is unavailable until the calibration or the cap is changed and the dashboard is started again. | The applied calibration is inconsistent with `limits: joint_speed_cap_deg_s` in `config.yaml`. Put the cap back, or apply a calibration made for this cap, and restart. Save diagnostics. |
| Not connected to the dashboard server | Wait for the page to reconnect. |
| Another tab has control | Section 8. |
| The robot is not reporting fresh data. | Check the cable; wait. |
| Stop is set. Clear Stop before moving the arm. | Press Clear Stop when the arm is at rest. |
| The arm was not enabled by this dashboard session. Enable it here first. | Press Enable and confirm. |
| An operation is in progress. / A motion is running. / A step is being planned. | Wait for it to end. |
| The robot is {state}. Moving needs it enabled and idle. | Read the top bar's sentence. |
| The server reports a heartbeat timeout that is not longer than the heartbeat interval. Jogging is unavailable. | The held-button timing in the configuration or the calibration is inconsistent. Save diagnostics and report it. |

### Refusals of a jog or a step

Shown as the motion status ("The motion was refused." or the sentence below). Nothing moved.

| Sentence (code) | What it means | What to do |
|---|---|---|
| Joint N is at its limit in that direction. (`at_limit`) | The joint is within 0.05 degrees of room of its soft limit, which is 3 degrees inside the configured limit. | Jog the other way. If the limit is wrong, correct it (`docs/operator-guide.md`, section 17). |
| The joint limits are not configured for this robot. (`limits_not_configured`) | | Enter them and restart. |
| The motion calibration of this robot does not fit the configured joint speed cap; motion is unavailable. (`calibration_inconsistent`) | As above. | As above. |
| The arm is not ready to move. (`not_ready`) | A check before a move failed: the arm is not enabled, has an alarm, is in the wrong mode, its command queue is stopped, the motion connection is down, the data is stale or Stop is set. | Read the top bar and the Log. |
| The arm is not at rest. (`not_at_rest`) / The robot's feedback is not fresh. (`feedback_not_fresh`) | Planning a step needs a still arm and live data. | Wait; check the cable. |
| A Stop is in progress. (`stop_in_progress`) | | Wait a moment; press Clear Stop when it is at rest. After a fault it stays refused until the dashboard has sent its reset to the robot; if it stays refused, the dashboard link to the robot is down (section 8, Refusals). |
| The robot's present state does not allow this. (`state_refused`) | | Read the top bar. |
| The robot is busy with another request. (`busy`) / The robot already has a motion. (`motion_active`) | Only one motion or operation at a time. | Wait for the result. |
| The dashboard connection to the robot is down. (`dashboard_down`) | | Wait for reconnection. |
| The request was too old to start a motion. (`late`) | The press reached the server more than 150 ms after the tab sent it (a busy PC or tab). | Press again. If it repeats, close other programs and run the self-test. |
| This tab's clock is not synchronised yet. (`not_synced`) | The tab has just connected. | Wait a few seconds and press again. |
| You do not hold control of this robot. (`not_lock_holder`) / Another tab holds control of this robot. (`lock_held`) | Section 8. | |
| The motion message is malformed. / The motion id was used before. (`bad_message`) | A fault of the page. | Reload the page; save diagnostics. |
| The plan is no longer valid ({reason}). Ask for a new one. (`plan_void`) | Reasons: `expired` (60 seconds old), `used`, `other_client`, `other_action`, `session_reset`, `arm_moved` (a joint moved by more than 0.1 deg), `unknown`; for a path to a saved point also `point_changed` and `frames_changed` (section 10). When the robot's active tool changed after the plan was made (`tool_changed`) the sentence is "The plan is no longer valid: the robot's active tool changed after it was planned. Ask for a new one." | Click the step again. Check that nobody changed the tool frame. |
| This function is locked ... / This function arrives with a later phase. (`phase_locked`, `not_implemented`) | Section 1 above. | |
| The server met an unexpected error. (`internal`) | | Save diagnostics. |

### Refusals of a step (shown under the step buttons)

The page says "The step was refused." and the sentence below. The code is on the page for the
people who read it. Nothing moved.

| Code | What it means | What to do |
|---|---|---|
| `orientation_unverified` | The robot's angle convention has not been verified, so a step that turns the tool or follows the gripper's axes is refused. The sentence ends with how many more clearly different tool orientations are needed, or says that the controller has not reported a usable quaternion in this run, or that the quaternion matches neither convention, in which case such steps stay refused until the dashboard is restarted. | Jog the wrist joints into different orientations and click again (`docs/operator-guide.md`, section 15). Steps along the base axes still work. For the other two messages save diagnostics. |
| `no_solution` | "The robot has no joint solution for ... at pose ...; the move leaves its reach or needs another arm configuration." (or, for a turn, "The tool would have to turn more than 170 degrees; use the joint path."). | Choose another step or move the arm by joint jog. This can make the robot raise an alarm (the next row). |
| `joint_limit` | "Sample i of n would take joint J to ... deg, beyond its soft range ... to ... deg." | Jog that joint away from its limit, or choose another step. |
| `singularity` | "Joint J would jump ... deg between samples ...: the line passes near a singularity or changes the arm's configuration." | Move the arm by joint jog to a different pose, or take a smaller step. |
| `kinematics_mismatch` | The robot's own kinematics disagree with the reported position (the sentence gives the numbers), or: "Straight-line motion is switched off for this robot, because its kinematics commands did not pass the Phase 0 check. Joint jog and joint moves still work.", or "Straight-line motion was switched off for this robot because it raised an alarm for a pose it cannot reach. Joint jog still works." | Save diagnostics. The last two are switched on again only by changing `straight_line_motion` in `config.yaml` and restarting. Joint jog is unaffected. |
| `controller_error` | The robot did not answer a kinematics query, answered it badly, or planning took longer than 20 seconds ("Planning took longer than 20 s; the controller answered too slowly. Try again."). | Click once more. If it repeats, check the cable and save diagnostics. |
| `cancelled` | A newer request or a reset ended the planning. | Click again. |
| `frames_changed` | The active user or tool frame differs from the one a saved point was taught in (Phase 4). | Not shown for a step. See section 10. |

Also under the step buttons: "The step was not ready in time. Click the step button again." (the
plan took more than 2 seconds; it was dropped and nothing moved), "The step plan is no longer
valid. Click the step button again." (the arm or the session changed), "The step could not be
planned." with a reason (the request failed), and "Planning the step." (wait).

### How a motion ended

| The page says | What it means |
|---|---|
| Stopped: the button was released. | You let go, or the pointer left the window, the window lost focus, the tab was hidden, the right mouse button was pressed, or the page stalled. Normal. |
| Finished: the move reached its end. | A step finished or a jog reached its limit. Normal. |
| Stopped: the server stopped hearing from the held button. | The dashboard did not receive the held button's signal for about 0.3 s. Close other programs, run the self-test; save diagnostics if it repeats. |
| Stopped: the connection to the dashboard server closed. | The tab that started it lost its connection. A closing tab may instead end the motion as "Stopped: the button was released." (the page sends its own stop as it is hidden or unloaded). |
| Stopped: this tab lost control. | Another tab took over. |
| Stopped: Stop was pressed or set. | Section 8. |
| Stopped: the arm was halted. | A take-over or the shutdown halted it. |
| Stopped: the dashboard detected a fault. | A motion that ended with a fault never reads "Finished: the move reached its end." or "Stopped: the button was released.", and a go-to never reads "Arrived", even when you let go at the same moment. Stop is set with a cause (also when the cause was an alarm, the E-stop or a lost link); read the next table. `ResetRobot()` was sent as the first command of the Stop sequence; the Log shows it. |

### Causes of a Stop that a motion can set

The top bar's Stop status reads "Stop is set because {the page's words}." The Log names the cause in
one of three forms:

- "Stop latched by the motion loop: {name} ({measurements})." when the motion loop found the fault;
- "Stop latched: {words} ({name})." when the server ended the motion itself because of an event
  around it (the words are in the table below, for `alarm`, `dashboard_down`, `stale_feedback`
  and `gate_failed` when the link or the arm's state was lost during a stream, and for
  `not_settled`, `orientation_check` and `internal`);
- "Stop latched." or "Stop latched ({reason})." when Stop was pressed.

The line "Motion ended (...: {name})." names the same cause. A Stop set by a fault sends
`ResetRobot()` as its first command (a Log line that begins with `ResetRobot()`), and `DisableRobot()` follows
if the arm is not at rest about a second later. Press Clear Stop when the arm is at rest. **If the
arm is still moving, the physical E-stop.** The page's words are the same in
`docs/operator-guide.md`, section 19:

| Name in the Log | The page says "Stop is set because ..." | What to do |
|---|---|---|
| `operator` | Stop was pressed | Clear Stop when ready. |
| `tracking_error` | the arm did not follow its commanded path | Check that nothing touches the arm and the payload is right. Save diagnostics if it repeats. |
| `stalled` | the arm stalled | As above; read the top bar (a paused command queue). |
| `stale_feedback` | the robot stopped reporting during motion | Check the cable and the PC's load. Save diagnostics and report the rule and numbers (next paragraph). |
| `gate_failed` | the robot's state stopped allowing motion | A check before or during the move failed; the Log line names it (`not_enabled`, `mode`, `queue_stopped`, `wrong_robot`...), or says "the arm was disabled or changed during a motion". Read the top bar. |
| `guard_violation` | a limit was about to be crossed | A target would have crossed a limit, run too far ahead or jumped too far from the one before; it was held back. Check the joint limits; if it repeats with the limits right, save diagnostics. |
| `tool_speed` | the tool speed went above its cap | The measured tool speed was above 120 % of its cap for two checks. Save diagnostics. |
| `servoj_rejected` | the robot refused a motion command | Save diagnostics; do not repeat. |
| `loop_stalled` | the motion loop paused for too long | The motion loop was late by more than 0.15 s (a busy PC, or the server process frozen). Close other programs; run the self-test. |
| `not_settled` | the arm was still moving after the motion ended | The arm was still moving after the motion ended, longer than the settle time. Save diagnostics. |
| `stop_overrun` | the arm took too long to stop | A planned stop took too long; the Stop sequence (section 8) takes over. If the arm is moving, the physical E-stop. |
| `generator_error` | an internal error in the motion calculation | Save diagnostics. |
| `motion_link_lost` | the connection used for motion commands was lost | Wait for it to return. |
| `orientation_check` | the orientation the move relied on is no longer verified | The angle convention a running step relied on stopped being verified. Save diagnostics. |
| `alarm` | the robot has an alarm | The robot raised an alarm during the motion, or the physical E-stop was pressed (the Log says "the robot raised an alarm, or the emergency stop was pressed, during a motion"). Read the alarm list; after the E-stop see "After the physical E-stop" (section 8). |
| `dashboard_down` | the dashboard link to the robot was lost | The command connection dropped during the motion (the Log says "the dashboard link was lost during a motion"). Wait for the dashboard to reconnect; Enable again if the top bar asks. |
| `halt_failed` | the arm did not stop when the dashboard asked it to | A take-over or a shutdown asked the arm to stop and it did not come to rest in time. If it is moving, the physical E-stop. Save diagnostics. |
| `internal` | an internal error in the server ended the motion | The Log also shows an error notice (see "Notices in the Log"). Save diagnostics and report it. |

**A stale-feedback fault carries which rule failed and numbers.** `rule` is `silent` (no packet for
too long), `frozen_clock` (the controller kept repeating a packet whose clock did not advance),
`backlog` (packets arrived late, carrying old data) or `no_sample` (no data at all); `age_ms` is the
age of the last packet, `lag_ms` how late it was and `controller_dt_ms` the controller's own time
step. A Log line from the motion loop ("Stop latched by the motion loop: stale_feedback (...)")
lists them. In every case they are in the saved diagnostics: the Stop event in `events.jsonl` and
the motion record in `motion_records.jsonl` (field `fault_detail`). **Save diagnostics and report
them**; the name alone cannot tell a cable from a busy PC from a controller that holds its packets.

Other names, in a motion record's `fault` in the saved diagnostics only, never the cause of a Stop:
`arm_moved` (the arm was not where the move was planned to start), `motion_active` (another motion
was already running), `aborted` (the motion was cancelled), `session` (this dashboard session was no
longer enabled), `latched` (Stop was already set).

If the whole page stops responding while the arm moves, nothing the page does matters: let go of
the mouse, and if the arm does not stop at once press the physical E-stop.

### Notices in the Log

| Notice | What to do |
|---|---|
| Internal error: the server showed a motion that the motion loop was not running. The motion was ended and Stop was set. | The notice is `motion_state_mismatch`; the cause of the Stop is `internal`. Save diagnostics and report it. |
| The robot refused a motion command of a motion that had already ended; its reply arrived after that motion was over: ... | The notice is `motion_late_reply`. The robot answered a motion command with an error after the motion it belonged to had already ended (for example one ended by `servoj_rejected`, where several refusals can arrive together). Nothing was stopped for this notice. Write it down, with the time and the Log lines around it, save diagnostics and report it. |
| The robot's angle convention is verified: xyz_fixed. (or zyx_fixed) | (`orientation_convention`) Nothing; turning and gripper-frame steps now plan. |
| The robot's angle convention is unverified. ... / is unavailable. ... | See `orientation_unverified` above. |
| The robot's orientation quaternion contradicts the angle convention; steps that turn the tool or follow its axes are refused for this run. | Restart the dashboard; if it returns, save diagnostics. If a step was running it ends with `orientation_check`. |
| (`ik_failure_raises_alarm`) The robot raised an alarm when it was asked for a pose it cannot reach. Straight-line motion (Cartesian steps) is switched off for this robot until the dashboard is restarted; set straight_line_motion: false for it in config.yaml. Joint jog still works. | Save diagnostics before pressing Clear Errors. Then as after an alarm (section 8). |
| The robot's kinematics queries took ... ms each (median) while planning; above ... ms planning is slow. | (`kinematics_slow`) Save diagnostics; steps may be refused as too slow. |
| An event the server could not describe: a notice with the code `event_invalid` and no sentence. | The server could not put an event into its own format and sent the code only. Nothing was changed. Save diagnostics and report it, with the time. |
| The motion calibration cannot be used (...); the provisional values are in use. | (`calibration_unusable`) The calibration file of this robot is damaged or out of range, or (from Phase 4) was measured with another payload or tool reach than the configuration has, or does not record them. The assumed values are used. Read the cause in the brackets; section 10 lists the two Phase 4 causes and what to do. Otherwise save diagnostics, then apply a correct calibration again (`characterise apply`). |
| The motion calibration of robot {id} does not fit the configured joint speed cap of {n} deg/s (...). Motion is unavailable for this robot until the calibration or the cap in config.yaml is changed and the dashboard is started again. | As the greyed-out message above. |

### Joint limits entry

While no limits are configured the boxes are empty and every number must be typed. Save does not
write anything yet: it shows the twelve numbers back.

| What it says | What to do |
|---|---|
| Enter a number for both limits of J{n}. | Fill both boxes of every joint. |
| J{n}: the lower limit must be below the upper limit. | Correct them. |
| J{n}: limits must stay within {a} to {b} deg. | The model's ceiling; J3 is within -155 to 155, the others within -360 to 360. |
| These limits will be saved. Check every number against DobotStudio Pro. (and twelve lines "J{n}: {lower} to {upper} deg") | Read each line against your sheet. **Confirm and save** writes them; **Back** returns to the boxes. |
| Saved. Takes effect when the dashboard is restarted. | Disable the arm, close the dashboard, start it again. |
| Save and Confirm and save are greyed out | Control is needed, or the function is locked (see above). |
| A message from the server after Confirm and save, for example "joint_limits_deg[{n}]: [...] leaves no room to move inside the margin of 3 deg at each end (joint_limit_margin_deg); widen the limits to more than 6 deg apart or lower the margin" | The two limits of that joint are too close together for the margin. Correct them. The same refusal is made when the limits are written in `config.yaml`. |

### `characterise` messages

`scripts\characterise.bat report ZIP --robot cr3` never touches the robot and needs no server;
`... apply FILE --robot cr3` needs the dashboard closed and must be typed at the PC. Its exit codes:

| Exit code | What it means |
|---|---|
| Exit code 0 | Done. |
| Exit code 1 | Refused or failed; nothing was changed (and for `report`, no usable document was written). |
| Exit code 2 | Wrong options. |
| Exit code 3 | Wrong Python: use `scripts\characterise.bat`. |
| Exit code 4 | `config.yaml` is unusable. `report` says "Give --config PATH or fix config.yaml, then run report again." and `apply` says "Fix config.yaml (or run scripts\setup.bat), then try again." |
| Exit code 5 | A dashboard is running ("Stop the dashboard first. The change takes effect when it is started again."). Close it. |
| Exit code 70 | An unexpected error. Save the text on the screen and report it. |

| Message | What to do |
|---|---|
| {zip} has no robots/{id}/motion_records.jsonl. | The zip is not from a Phase 3 dashboard, or holds no records for that robot id. Check `--robot` and that diagnostics were saved after the jogs. |
| {zip} cannot be read as a diagnostics zip: ... | Use a zip written by Save diagnostics. |
| Coverage: INCOMPLETE, n cell(s) have no usable record: / J{n} + at {f}: needs a released joint jog with at least 1 s at cruise. | That jog is missing or was not usable (it ended at a limit, by a fault, by Stop, or before one second at full speed). A jog that was let go of too early can be repeated only during the run, before the diagnostics are saved (`docs/robot-day.md`, check 22). Otherwise write it down and report it; do not redo single jogs afterwards and mix them in. `report` uses the records of the newest run of the dashboard (the run of the last record in the file) by default, and with `--since` and a UTC time every record made at or after that time, which can span a restart. Nothing is applied. |
| config.yaml could not be used, so no calibration document was written. / Give --config PATH or fix config.yaml, then run report again. | Fix `config.yaml` or give `--config PATH` (exit code 4). |
| It cannot be applied: repeat the missing jogs, save diagnostics and run report again. | The coverage is incomplete (see the row "Coverage: INCOMPLETE" above): a document was written, but `apply` refuses it (exit code 1). |
| The dashboard reads them the next time it is started. This tool does not touch the robot. | Printed by `apply` before it asks you to type `cr3 calibration`: the new values take effect at the next start of the dashboard, and nothing is sent to the robot. |
| There is no robot "{id}" in the configuration; no document written. / There is no robot "{id}" in config.yaml. | Use the id from `config.yaml` (`cr3`). |
| No usable record at all; no calibration document was written. | None of the records was usable: they were made on the simulator, at another host, ended in a fault, or have no run or setup fields (an older record format). Read the "Left out:" lines above it. Repeat the run, or use `--since`. |
| error: argument --since: '{text}' is not a UTC time such as 2026-01-31T14:05:00Z | Give the time as year-month-day, `T`, hour:minute:second, `Z`, in UTC. |
| Used: {n} of {m} records, the newest server run that has any (server run(s) ..., {first} to {last}). / ... every record made at or after {time} ... | Not a problem. It says which records the report used. Check that the times are those of your 48 jogs; if the dashboard was restarted during the run, run `report` again with `--since` and the time you wrote down before the first jog. |
| Left out: {n} records {reason}. | Not a problem by itself. The reasons: made on the simulator; made at another host than the configuration's; that ended in a fault; made with another joint speed cap, tool reach or payload than the newest; of an older server run; made before `--since`; without the fields of the current record format. |
| Clamped: {NAME} ({raw} -> {used}), ... | A derived value was held to the end of its range. Write it down, report it, upload the text of the report. It is not a reason by itself to treat the calibration as wrong. |
| The 8-degree rule cannot be met at this cap: with the shortest heartbeat timeout the arm can travel {x} deg. | The heartbeat timeout is at its shortest and the arm can still travel more than 8 degrees after the held button's signal stops, at this joint speed cap. The 8 degrees is an aim, not something the dashboard enforces. Write it down and report it. |
| The records were measured at {a} deg/s, below the configured cap of {b} deg/s: apply will refuse this document. | The 48 jogs were made at a lower joint speed cap than the one in `config.yaml` now. Measure again at the configured cap, or report it. |
| The file was measured at a joint speed cap of {a} deg/s, below the configured {b} deg/s: the arm was not measured at the speed now allowed. Measure again at the configured cap. | The same, from `apply`: nothing was changed. |
| The file is not a motion calibration of format version 1. / The file has no measured or derived values. / The file has a missing or non-numeric value. / The file has an out-of-range measurement. / {name} is outside its bounds or does not follow from the measurements. | The file was edited or is damaged. Make it again with `report`. Never edit it. |
| The file is for robot {a} at {b}, not {c} at {d}. | A calibration belongs to one robot at one address. Use the file made for this one. |
| The file's coverage is incomplete. Repeat the missing jogs and run report again. | As above. |
| Stop the dashboard first. The change takes effect when it is started again. | Close the dashboard. |
| This command must be typed at the PC. | Type it in a Command Prompt. |
| Not confirmed. Nothing was changed. | Type `cr3 calibration` exactly as shown. |
| The calibration could not be written: ... Nothing was changed. | Check that `data\state` can be written. |

### `reset_check` messages

`scripts\reset_check.bat --robot cr3` sends `ResetRobot()` once to an arm at rest, with the
dashboard closed, after you type `cr3 reset` (`docs/robot-day.md`, "Before the first motion"). Before you type it, it
prints "This sends ResetRobot() to the robot once. Keep a hand at the emergency stop. Nobody is
near the arm." It refuses before it sends anything, or it checks five things after. Its exit codes:

| Exit code | What it means |
|---|---|
| Exit code 0 | Done: `Result: PASS`. |
| Exit code 1 | Refused or failed (`Result: FAIL`, or a refusal below). |
| Exit code 2 | Wrong options. |
| Exit code 3 | Wrong Python: use `scripts\reset_check.bat`. |
| Exit code 4 | `config.yaml` is unusable. |
| Exit code 5 | A dashboard is running, or another program of this project holds the robot ("Another dashboard server is already running (process {pid}, port {port}).", "Stop the dashboard first."). Nothing was sent. |
| Exit code 70 | An unexpected error. |
| Exit code 130 | Interrupted with Ctrl+C. |

Refusals (nothing was sent):

| Message | What to do |
|---|---|
| There is no robot "{id}" in config.yaml. | Use the id from `config.yaml` (`cr3`). |
| ResetRobot cannot be checked on {id} before Phase 2 has passed there. | Phase 2 is not marked on this robot: `scripts\phase.bat status`. |
| Another dashboard server is already running (process {pid}, port {port}). / Stop the dashboard first. | Close the dashboard (and the `start.bat` window), then run it again. |
| This command must be typed at the PC. | Type it in a Command Prompt, not from a script or a pipe. |
| Cannot reach the robot at {address}: {reason}. Nothing was sent. | The reason says which port (the dashboard port or the feedback port) refused, did not answer in time, or could not be reached. Check the cable, the robot's TCP/IP secondary development mode, and that DobotStudio Pro is closed. |
| The arm must be at rest, with no alarm, disabled or enabled and idle. Found: {list}. Nothing was sent. | The list says what was wrong: no feedback packets, feedback not fresh, a robot mode other than disabled or enabled and idle, the arm moving or not still for 200 ms, an alarm, or that `GetErrorID()` could not be read. Fix it (clear the alarm, wait for the arm to be still, Disable or Enable) and run it again. |
| Not confirmed. Nothing was sent. | Type `cr3 reset` exactly. |
| The command ResetRobot() could not be written. Nothing was sent. | The connection broke before the write. Check the cable and run it again. |

If it refuses ("Nothing was sent.") during part B of "Before the first motion", the arm is enabled
with no dashboard running. Start the dashboard, press **Enable** and confirm, press **Disable**,
deal with the cause the message names, and do part B again from its first step.

After the command is sent the tool prints five lines, then `Result file:` with the path under
`data\reset-check\` and a `Result:` line:

| Line | What a failure says | What to do |
|---|---|---|
| `R01` | "no reply within {n} s", "Unexpected reply: ..." or "The command may have been sent; no reply." (`[PASS]` is "The reply names ResetRobot with ErrorID 0") | `[FAIL]`: do not start Phase 3 (or stop it). Report the result file. "The command may have been sent; no reply." means the tool cannot know whether `ResetRobot()` left the PC: the result file then says `sent` `unknown`. Treat it as sent, never as "nothing was sent": check the arm and the top bar, and report the file. Do not run the tool a second time to find out. |
| `R02` | "J{n} moved {x} deg from its angle before the command." or "no feedback arrived after the command" (`[PASS]`: the arm held its position) | `[FAIL]`: the arm moved when the controller was told to forget its target. Press the physical E-stop if it is still moving. Stop; report the file. |
| `R03` | "The mode was {a} before the command and ends as {b}. Modes seen: ..." (`[FAIL]`), or "The mode changed and returned to {a}: ..." (`[WARN]`) (`[PASS]`: the mode stayed) | The robot's mode changed (for example the command disabled the arm). Stop; report the file, also for a `[WARN]`. |
| `R04` | "Alarms after the command: ..." or "GetErrorID() failed: ..." / "GetErrorID() was not read." (`[PASS]` is "GetErrorID() lists no error after the command.") | Read the alarm; stop; report the file. |
| `R05` | "Feedback stopped: {n} ms between packets received and/or {n} ms between the controller's timestamps (limit 100 ms)." or "Feedback could not be watched: ..." | The robot's reports were delayed or stopped after the command. Stop; report the file. |

`Result: PASS  (0 failed, {n} warning(s))` ends a good run. `Result: FAIL  ({n} failed, {n}
warning(s)). The fault paths of Phase 3 cannot be relied on as specified on this robot. Stop the
Phase 3 test and report the result file.` means do not go on. "Interrupted: the observation was
cut short." means Ctrl+C was pressed; the command was already sent and the file written: report
the file and run the tool again once the arm is at rest. "The result file could not be written:
..." means `data\reset-check` cannot be written; the command was sent, so write down what the
screen showed and fix the folder before going on.

### `suspend_server` messages

`scripts\suspend_server.bat --after SECONDS --for SECONDS` freezes the running dashboard server
for a few seconds and lets it run again (`docs/robot-day.md`, Phase 3 check 17). It sends nothing
to the robot and opens no connection to it. `--after` is from 0 to 60 and `--for` from 0.5 to 4;
both are required (a control socket that hears nothing for 5 seconds is closed, and the check
must not lose the tab's control). Exit codes: 0 done; 1 refused or failed; 2 wrong options; 3
wrong Python; 4 `config.yaml` unusable; 70 unexpected error; 130 interrupted.

It lets the server run again after the time, by a part of its own that prints nothing, and also
when you press Ctrl+C in its window or close its window. It cannot do that if it is killed outright
(End task, `taskkill /F`) or the PC loses power while the server is frozen: then see the paragraph
after the table, "`RUNNING AGAIN` does not appear".

| Message | What to do |
|---|---|
| No dashboard server is running. Start the dashboard first. | Start it with `scripts\start.bat`, open the page, then run the tool again. |
| The dashboard server named in data/state/server.json does not answer as that server. Nothing was changed. | The file names a process that is not the running dashboard server (for example a server that was killed, whose process number may now belong to another program). Nothing was frozen. Close the `start.bat` window, start the dashboard again, and run the tool again. |
| The server process cannot be frozen: its process id is not known (data/state/server.json cannot be read). Nothing was changed. | The tool cannot tell which process to freeze, so it froze none. Close the `start.bat` window, start the dashboard again, and run the tool again. If it repeats, write "not done" and report it. |
| The server process (pid {n}) cannot be frozen: {reason}. Nothing was changed. | The server was not frozen. The reason says why (the process is gone, or this user may not suspend it). Close the dashboard's window, start it again from `start.bat` as the same user, and run the tool again. |
| Freezing the dashboard server (pid {n}) in {a} s for {b} s. Ctrl+C cancels. | Not a problem: the countdown has begun. Do the jog the check asks for. |
| FROZEN | The server is stopped on purpose, so the page and the Log do not move. Wait. |
| RUNNING AGAIN after {n} s | The server runs again. Carry on with the check. |
| Interrupted. Nothing was changed. | Ctrl+C was pressed before the freeze. Run the tool again if the check is still wanted. |
| `RUNNING AGAIN after {n} s` followed by `Interrupted.` | Ctrl+C was pressed (or the window was closed) while the server was frozen. The server was let run again at once (exit code 130). Treat the check as cut short and write it down. |
| The server process (pid {n}) could not be let run again: {reason}. Close the dashboard's window and start it again. | The release failed for 3 seconds. The server is still frozen. If the arm moves, the physical E-stop. Close the dashboard's window (this ends the process), start `scripts\start.bat` again, press Enable and confirm if the top bar says the arm is enabled but not by this session, then Disable. Write down that the check was cut short. |
| error: argument --after: ... / error: argument --for: ... / the following arguments are required | Give both options, inside their ranges (`--for` at most 4). |

**`RUNNING AGAIN` does not appear within about 5 seconds of `FROZEN`, or the tool's window has
gone.** The server may still be frozen. If the arm moves, press the physical E-stop. Close the
`start.bat` window (or end the server's task in Task Manager). The arm is then enabled with no
dashboard running, the state of Phase 2 check 16. Start the dashboard again, press **Enable** and
confirm when it says the arm is enabled but not by this session, then press **Disable**. Save
diagnostics, write down what happened, and do not repeat the check before the person leading the
test has read it.

### `check_speeds` messages

`scripts\check_speeds.bat still FILE` and `scripts\check_speeds.bat moving FILE --joint N` read one
recording made with the Record panel (`data\recordings\NAME.csv`) and say whether the speeds the
robot reports agree with how its reported angles change. The tool reads one file only: it needs no
robot, no lock, and may run while the dashboard runs. Exit codes: 0 `PASS`; 1 `FAIL` or a file it
refused; 2 wrong options; 3 wrong Python; 70 unexpected error.

Refusals (no verdict is given, exit code 1):

| Message | What to do |
|---|---|
| {file} cannot be read: {reason}. | Check the path and that the file is not open in another program. |
| {file} is empty. | Use a file made with the Record panel. |
| {file} has no column {name}. Use a file made with the Record panel. | The file is not a recording, or was edited. Record again. |
| {file} line {n}: {column} is '{text}', not a number. / ... is not finite. | The file was edited or is damaged. Record again. |
| {file} has fewer than two rows. Record for longer. | Record for several seconds. |
| {file} covers only {t} s by the controller's clock: nothing can be measured. Record for at least 1 s. | The recording is too short. Record for the whole jog and the 3 seconds of stillness after it. |
| {file} has no stretch of 0.19 to 0.2 s between rows to measure over: nothing can be measured. Check the recording. | The rows are too far apart in the controller's time to compare any. Check that the file is a whole recording; record again. If it repeats, save diagnostics and report it. |
| error: argument --joint: ... | `--joint` is a whole number from 1 to 6 and is required with `moving`. |

The tool prints the number of rows and the length of the recording by the controller's clock and
by the host's, then one line per joint, then `Result: PASS` or `Result: FAIL`. A joint line is

`J{n}: reported up to {a} deg/s, measured up to {b} deg/s, largest difference {c} deg/s, typical
ratio {r}, opposite {k}, {delay}: {verdict}`

"Reported up to" is the largest speed the robot reported for the joint, and "measured up to" the
largest speed worked out from how its angle changed, each over windows of 0.2 s by the
controller's own clock. "Largest difference" is the largest gap between the two once the delay is
allowed for. "Typical ratio" is reported speed divided by measured speed (1.00 is a match).
"Opposite" is how many windows had a reported speed of at least 0.15 deg/s with the opposite sign
to the measured motion. The delay is `trails by {n} ms` (the reported speed is behind the motion)
or `leads by {n} ms` (it is ahead; a controller that reports its commanded speed looks like
this), or `delay not found`. A joint that did not move shows `n/a` for the ratio, the count and
the delay.

| Verdict | Mode | What it means and what to do |
|---|---|---|
| `ok` | both | This joint agrees. |
| `NOT STILL` | `still` | The joint reported a speed above 0.25 deg/s, or its angle changed faster than that, during a recording of an arm at rest. Check that nothing touched the arm and that the arm was not enabled and drifting, then record again. If it repeats, do not go on: the product's rest rule depends on this. Save diagnostics and report it. |
| `DIFFERENT` | `moving` | The joint named with `--joint` moved, but one of four things holds: the typical ratio is outside 0.8 to 1.25; `opposite` is not 0; the delay is more than 200 ms (`trails by` or `leads by`) or is `delay not found` (the best fit was at the edge of the 0.4 s that was searched, so the delay could not be measured); or the largest difference is above 0.25 deg/s plus a quarter of the joint's "measured up to". Do not go on to the next speed or joint. Save diagnostics and report it, with the whole output. |
| `DID NOT MOVE` | `moving` | The joint named with `--joint` did not move at 0.3 deg/s or more in any 0.2 s window. Check that the recording covers the jog and that `--joint` names the joint that was jogged. In the robot test this is written down; the check is not done for that joint. |
| `MOVED` | `moving` | A joint other than the one named moved. This fails the check. Check the joint number, or whether something else moved the arm. |
| `REPORTS SPEED` | `moving` | A joint other than the one named did not move but reported a speed above 0.25 deg/s. This fails the check: the product's rest rule reads all six reported speeds. Save diagnostics and report it. |
| `did not move` | `moving` | A joint other than the one named stayed still and reported no speed above 0.25 deg/s, as it should. |

## 10. Points, go-to, drag mode and the gripper (from Phase 4)

The physical emergency stop is the safety device. If the arm or the gripper does something you did
not expect, let go of the mouse button, and if the arm is not at rest at once, or you have any
doubt, press the physical E-stop (in a drag check the second person does). Read this afterwards.
Do not repeat the action that did it. Save diagnostics before you restart anything. Daily use is in
`docs/operator-guide.md`, sections 20 to 23.

### Why a Points or Gripper control is greyed out

The reason is written under the controls.

| What it says | What to do |
|---|---|
| Locked until phase 3 has passed on this robot (passed so far: ...). | Phase 3 is not marked on this robot. `scripts\phase.bat status`; see `docs/robot-day.md`. |
| The arm is not at rest. | Save, Re-teach, Home and Turn drag mode on need a still arm. Wait. |
| Drag mode needs the arm enabled and idle. / The robot is {state}. Drag mode needs the arm enabled and idle. | Enable the arm and wait for "Ready."; read the top bar. |
| Stop is set. Clear Stop before moving the arm. | Press Clear Stop when the arm is at rest. |
| The arm was not enabled by this dashboard session. Enable it here first. | Press Enable and confirm (go-to and drag mode). |
| Another tab has control / The robot is not reporting fresh data. / Not connected to the dashboard server | As in sections 8 and 9. |
| An operation is in progress. / A motion is running. | Wait for it to end. |
| The active user or tool frame is not the one this point was taught in. | The point's row shows "frames differ". Make the frame the one the point was taught in, or teach the point again. |
| The point is outside the joint limits. | The row shows "outside the joint limits". Re-teach the point inside them, or correct the limits (`docs/operator-guide.md`, section 17). |
| The gripper is not connected. Press Connect gripper. | Press **Connect gripper** (arm disabled, before Enable). |
| Connect the gripper while the arm is disabled, before Enable. | Connect gripper is accepted only while the arm is disabled or enabled but not claimed by this dashboard. Press Disable, then Connect. |
| Connecting to the gripper. / Homing. | Wait. Every other gripper control is greyed out meanwhile. |
| The gripper has not been homed. Home it first. | Open, Close and the slider need a homed gripper (nothing between the jaws). |
| The robot is {state}. The gripper cannot be used in this state of the robot. | Gripper commands are accepted only while the arm is disabled, enabled and idle, not claimed, in drag mode or paused; not during a motion, with Stop set, in error or in external control. |
| Enter a whole number from 20 to 100. | The Force box. |

### Refusals of a Phase 4 control

Shown next to the control (or as the motion status); nothing was sent to the robot.

| Reason shown (code) | What it means | What to do |
|---|---|---|
| Joint {n} is outside its limit margin. Jog it inward before turning on drag mode. (`at_limit`) | A joint is at or beyond its soft limit, so drag mode is not started. A joint that drag mode turned off at the limit is in this state. | Take your hand off the arm, step back out of its reach and put that hand at the E-stop; jog the joint inward (the other way); then, with a hand on the arm again, turn drag mode on. |
| the joint limits are not configured (`limits_not_configured`) | Drag mode and go-to need the limits. | Enter them and restart (`docs/setup-guide.md`, section 4). |
| the plan is no longer valid (`plan_void`) | The checked path no longer fits; the words after it say why (the table "Plan void" below). Nothing moved. | Check the path again. |
| this robot has no gripper configured (`no_end_effector`) | No `end_effector:` in `config.yaml`. | `docs/setup-guide.md`, section 4, step 3a2. |
| the gripper is not connected (`end_effector_down`) | `Connection` is "not connected" or "failed". | Press Connect gripper once the note's condition is met (below). |
| the gripper has not been homed (`not_homed`) | | Home the gripper. |
| the confirmation is no longer valid (`confirmation_void`) | The Home or drag-mode dialog was open more than 30 seconds, was used, was opened in another tab, the arm moved, or the robot's session was reset. | Press the button again and confirm within 30 seconds. |
| the arm is not at rest (`not_at_rest`) / the robot is not reporting fresh data (`feedback_not_fresh`) | Saving, re-teaching, drag mode and Home need a still arm and live data. | Wait; check the cable. |
| the arm is still stopping (`stop_in_progress`, from Clear Stop after a `StartDrag()`) | A Stop interrupted a `StartDrag()` that was written and never answered. Clear Stop is refused for up to 3.0 s after that command was written, and then until drag mode is off and fresh data has come in. Nothing was sent. | Wait up to 3 seconds and press again. Until the page says "Drag mode is off.", keep a hand on the arm, or have the second person at the physical E-stop. |
| the robot is in a state that does not allow it (`state_refused`) | The command does not apply in this state: for **Connect gripper**, any state but disabled and enabled-not-claimed, and also while Stop is set; for **Take Over**, drag mode. | Read the top bar's sentence. |
| drag mode is on: end it in the tab that has control, or press Stop (`state_refused`, from Take Over) | A second tab asked to take control while the arm is in drag mode, started here or not. Control did not move, nothing was sent, no Stop was set. These words are given where Stop turns drag mode off (from Phase 4, and on a simulated robot); on a robot on which drag mode is still locked the refusal is "drag mode is on: turn it off at the robot" (section 8). | End drag mode in the tab that holds control, or press Stop in any tab, or close the holding tab (drag mode ends by itself after its five seconds). Then Take control or Take Over. |
| another operation is still running (`busy`) | Also: a Connect or a Home is in progress. | Wait for the result. |
| this function is locked until the previous phase has passed on this robot (`phase_locked`) | | `scripts\phase.bat status`. |
| another tab has control (`not_lock_holder`) | | Section 8. |
| There is no such point. (`not_found`) | The point was deleted (maybe in another tab). | The list updates by itself; reload if not. |
| The request is malformed or a value is out of range. (`invalid_request`) with a name problem | A name must be 1 to 40 characters after the blanks around it are removed, without control characters, and not used by another point of the robot (capitals do not count): "A point needs a name.", "A point name is at most 40 characters.", "A point name must not contain control characters.", "Another point is already called '...'.". Also "A robot has room for 500 points." | Choose another name or delete a point. |
| `storage_error`: could not write points.json ... | The points file could not be written. Nothing was saved or changed. | Check that the `data` folder can be written and has room; try again. Save diagnostics if it repeats. |
| The points file {file} cannot be used: {reason} Saved points and go-to are unavailable; the file is left as it is. (`points_file_unavailable`: an error notice in the Log, and the same text under **Save**, which is greyed out like Rename, Re-teach, Delete and the path buttons; the list of points shows "{reason} Saved points and go-to are unavailable.") | The reason is either "points.json was written by a newer version of this software." (the installed version is older than the one that wrote the file) or that the file could not be read safely (for example "could not set aside the corrupt file points.json: ..."). The dashboard starts all the same: monitoring, power, jog and Stop work. The file is never renamed, rewritten or read further. | Newer version: close the dashboard and update to the tested version (`docs/setup-guide.md`, "Updating"); if the tested version is itself the older one, leave the file alone and report it. Otherwise: close the dashboard, check that the `data` folder can be read and written, save diagnostics and report it. Do not edit or delete the file. |
| `{file}` was corrupt and was set aside; the backup {name} was loaded. (`points_restored_from_backup`, a warning in the Log) | The points file could not be read; it was renamed and the dashboard's own backup was loaded. The points are those of the backup, which can be older. | Compare the list with your own notes before you go to a point. Save diagnostics. |
| `{file}` was corrupt and was set aside; no valid backup exists, so there are no saved points. (`points_file_corrupt`, a warning in the Log) | The points file and its backup could not be read. The list is empty. | Teach the points again; save diagnostics and report it. |
| The gripper is connecting. Try again when it has finished. (`busy`, from **Enable** or **Power On**) | The gripper is connecting (Connect gripper was pressed and Connection reads neither "ok" nor "failed" yet). An exchange of the connection that times out drops the dashboard's link to the robot, which would cost an enabled session, so Enable and Power On are refused meanwhile. Nothing was sent. | Wait until Connection reads "ok" or "failed" (at most 10 seconds), then press Enable again. |

### Refusals of a path to a point

Shown on the card in "Go to a point" with the server's sentence; the code is on the page. Nothing
moved. The codes `orientation_unverified`, `no_solution`, `singularity`, `controller_error` and
`cancelled` are those of Phase 3 (section 9, "Refusals of a step"); for a linear path the
`orientation_unverified` sentence reads "... a straight line that turns the tool, is refused. Jog
the arm through at least three clearly different tool orientations, then plan again. ...".

| Code | What it means | What to do |
|---|---|---|
| `frames_changed` | "The active user or tool frame differs from the one this point was taught in." | Restore the frame, or teach the point again. |
| `joint_limit` | "The point puts joint {n} at {a} deg, outside its soft range {b} to {c} deg." or, for a linear path, "Sample {i} of {n} would take joint {j} to ... deg, beyond its soft range ...". A point saved beyond a limit can be shown, renamed, re-taught and deleted, never gone to. | Re-teach the point inside the limits, or use a joint path. |
| `kinematics_mismatch` | For a linear path with straight-line motion off: "Straight-line motion is switched off for this robot, because its kinematics commands did not pass the Phase 0 check. Joint jog and joint moves still work." Or the robot's kinematics disagree with the reported position. | Use a joint path. Save diagnostics if the numbers disagree. |

### Plan void: at Hold to run

The status under "Hold to run" (and the card) says one of these; the arm did not move and no Stop is
set. Press **Check ... path** again.

| The words | Why |
|---|---|
| the point was changed after this path was checked (`point_changed`) | The point was renamed, re-taught or deleted after the path was checked. |
| the robot's active user or tool frame changed (`frames_changed`) | The user or tool frame in use changed. |
| the arm moved after this path was checked (`arm_moved`) | A joint was not where it was when the path was checked (by more than 0.1 deg), or the arm moved inward since a plan made from beyond a soft limit. |
| the robot's active tool changed after this path was checked (`tool_changed`) | |
| the plan ran out of time (`expired`) | A path is valid for 60 seconds. |
| the plan was already used (`used`) | A path can be run once, also when it was not run to the end. |
| another tab took control after the plan was made (`other_client`) / the plan was made for a different request (`other_action`) | |
| the robot session was reset after the plan was made (`session_reset`) | A lost link, an alarm or a disable. |
| the server no longer knows this plan (`unknown`) | |

### Drag mode: Stop causes, notices and refusals

| The page says "Stop is set because ..." | Name in the Log | What it means | What to do |
|---|---|---|---|
| the arm was moved by hand faster than drag mode allows | `drag_speed` | The tool moved faster than 1.2 times its speed cap (300 mm/s with a cap of 250 mm/s), on two checks in a row. The Log: "Stop latched: the arm was moved by hand faster than {v} mm/s (drag_speed)." `StopDrag()` is sent first. | Clear Stop when the arm is at rest. Move the arm more slowly. |
| drag mode did not turn off when the dashboard asked | `drag_stop_failed` | `StopDrag()` was not answered, was rejected, or the controller still reported drag mode 3 seconds later. The Log: "Stop latched: drag mode did not turn off when the dashboard asked (drag_stop_failed)." The Stop sequence goes on to `ResetRobot()` and `DisableRobot()`. | **Physical E-stop if the arm is still free.** Save diagnostics; do not use drag mode again until this is understood. |
| the arm was still moving after the motion ended (`not_settled`) | | After drag mode ended the arm was still moving for longer than the settle time. | Check that nothing pushes the arm; save diagnostics. |
| the robot's state stopped allowing motion (`gate_failed`, the Log names `drag`) | | The robot's feedback showed drag mode while a motion was running. | Save diagnostics and report it. |

| Notice in the Log (no Stop is set) | What to do |
|---|---|
| Drag mode was turned off because J{n} reached its limit margin. Jog it back inward. | (`drag_ended_limit`) Take your hand off the arm, step back out of its reach and put that hand at the E-stop; then jog that joint inward. Outward jogs and drag mode are refused until it is inside. |
| Drag mode was turned off because no browser tab holds control. | (`drag_ended_unattended`) Nobody held control (released, closed tab, or no browser for 10 seconds). Take control. |
| Drag mode was turned off because the connection to the robot was interrupted. Press Enable before moving the arm. | (`drag_ended_session`) Press Enable. |
| Drag mode came on while Stop was set; the Stop sequence runs again. | (`stop_sequence_restarted`) Drag mode turned on after Stop had already been set (a drag-mode command was still on its way to the robot, or drag mode was started from the pendant). The dashboard sends `StopDrag()` again and, if drag mode does not end, resets and disables the arm. Put a hand on the arm or press the physical E-stop, until the page says "Drag mode is off." |
| Drag mode is on although Stop is set and the dashboard could not turn it off. Use the physical E-stop. | (`drag_on_under_stop`) Three attempts did not end drag mode. Press the physical E-stop. Save diagnostics and report it. |
| The gripper refused the move to {n} per mille. Look at the jaws before you press again. / The gripper refused the force setting of {n} percent. Look at the jaws before you press again. | (`end_effector_write_rejected`) The gripper answered the write with an error. An error answer does not prove that the gripper did not act. Look at the jaws first, and compare them with Opening and Grip. Then press the control again; if it repeats, press Connect gripper, and check the gripper's cable. |

| The page says | What it means | What to do |
|---|---|---|
| The arm is in drag mode that this dashboard session did not start. Press Stop to turn drag mode off. | The arm is in drag mode and this session did not start it (the dashboard was killed in drag mode and restarted, an alarm was cleared with drag mode still on, or something else started it). | Press Stop (`StopDrag()` is sent). With a hand on the arm. This wording is shown only where Stop turns drag mode off: from Phase 4 (once Phase 3 is marked as passed) and on a simulated robot. |
| The arm is in drag mode that this dashboard session did not start. Turn drag mode off at the robot. | The same, on a robot on which drag mode is still locked (Phases 1 to 3): drag mode was started outside the dashboard, and the dashboard's Stop does not turn it off. | Turn drag mode off at the robot, with a hand on the arm, or press the physical E-stop. |
| drag mode was started from somewhere else (in the banner "Something other than this dashboard changed the robot (drag started during session). The dashboard is read-only until you acknowledge this and enable again.") | Drag mode was switched on at the robot while this dashboard had the arm enabled. The dashboard has gone read-only; it has not set Stop and has sent the robot nothing. | Keep clear of the arm: in drag mode it can be moved by hand and may sag. From Phase 4 (and on a simulated robot), press Stop: it turns drag mode off. Before that (drag mode is still locked), Stop does not turn drag mode off: turn it off at the robot, or press the physical E-stop. Then press **Acknowledge** (and **Clear Stop**, if you pressed Stop) and enable again. Find out what switched it on. |
| the arm sinks or drifts in drag mode | The payload (mass, centre) is probably wrong for the tool. | Save diagnostics; do not change the payload without the person who set it up: it makes the motion calibration unusable (below). |

### Gripper: Connection, reasons and notices

The note under the button, or the Log's event, gives one of these. The Log's event has the same
sentence with the numbers filled in; the page's note is shorter for two of them.

| Connection | Reason | The sentence | Cause and what to do |
|---|---|---|---|
| failed | `no_master` | The robot could not open a connection to the gripper (all its Modbus connections are in use). Press Connect gripper to try again. | The robot's five Modbus connections are all in use, and closing them did not free one. Other software is using them. Do not connect anything else to the robot; press Connect gripper again; if it repeats, power-cycle the robot's controller and save diagnostics. |
| failed | `no_answer`, `rejected` | The gripper does not answer. Check its cable and that the arm is powered, then press Connect gripper. | The gripper did not answer a read, or answered three requests in a row with an error. Check the cable, the gripper's power and its `slave_id`. The master was closed. |
| failed | `timeout` | The robot did not answer a gripper request in time, and the dashboard reconnected to the robot. Check the gripper's cable. Connect gripper can be pressed again while the arm is disabled or not yet enabled by this dashboard. | An exchange took longer than 1 second, which costs the dashboard's connection to the robot: the session is reset and **Enable is needed again**. Press Connect gripper only while the arm is disabled or not claimed. |
| failed | `write_not_verified` | The gripper did not accept a setting. (the Log adds: register {addr}: wrote {v}, read {r}) Press Connect gripper to try again. | A written value did not read back. The dashboard never repeats a write; press Connect gripper, then the action. Save diagnostics if it repeats. |
| failed | `connect_timeout` | The gripper was not connected in time. (the Log: within {n} seconds) Press Connect gripper again. | Connect did not finish within 10 seconds, for example because a Stop sequence or a motion was holding up the exchanges. Press it again when the arm is still and no Stop is in progress. |
| not connected | `link_lost` | The connection to the robot was interrupted, so the gripper is no longer connected. Press Connect gripper. | The dashboard's link to the robot dropped. Nothing is sent to the gripper after the reconnect until you press the button; its first step closes the old connection. |
| not connected | `powered_off` | The arm was powered off, so the gripper is no longer connected. Press Connect gripper when the arm is powered. | Power the arm on, then press Connect gripper. |
| not connected | (none) | The gripper is not connected. Nothing is sent to it until Connect gripper is pressed. | Normal before the first Connect of a run, and after every restart. |

A gripper failure never sets Stop and never changes the arm's state; it only refuses gripper
commands (`end_effector_down`). Nothing is tried again by the dashboard: you press Connect gripper.

**Home failed.** The page shows one of these under the buttons; `homed` stays "no", and Open and
Close stay greyed out.

| The page says | Cause and what to do |
|---|---|
| The gripper is set to home by closing. The dashboard homes only a gripper that opens to find its end. Change that setting with the maker's software. (`direction_not_open`; the Log adds that register 769 reads {d}) | The gripper's initialisation direction is "close". Homing by closing drives the jaws shut on whatever is between them, so the dashboard does not do it. Change the setting with the maker's software; the dashboard never writes it. |
| The gripper refused the homing command. (`rejected`) | The write of register 256 was refused. Press Home again once; save diagnostics if it repeats. |
| The gripper did not start homing. (`not_started`) | Register 256 did not read 1 within 1.5 seconds. Also when Stop was set, or a jog, a step or a go-to started, before the home's first write: nothing was written. Press Home again. |
| Homing did not finish in time. (`timeout`; the Log: in {n} seconds) | The gripper did not finish within 15 seconds. Look at the jaws; check the cable. |
| The gripper stopped away from an end of its travel. Remove anything between the jaws and home again. (`no_end`; the Log gives the register value) | The jaws did not reach an end: something is between them. Close the dashboard (then nothing can be sent to the gripper) with the arm disabled (press Disable first if it is enabled). Free the object with a tool, never with your fingers, standing clear of the path along which the jaws open: freeing them may let them spring open. Then start the dashboard, press Connect gripper and Home again, with nothing between the jaws. |
| The gripper's position register runs the other way from the configuration. Open and Close stay locked. (`direction_mismatch`; the page's sentence goes on: "Check the jaws by eye. Do not press anything else: stop the gripper checks, save diagnostics and report it.") | After homing, the register read the end the configuration calls closed. Look at the jaws, and do not press anything else. Stop the gripper checks, save diagnostics and report it, with what you saw. The setting is not a way to make the message go away: the one case in which it is changed, and who changes it, is in `docs/robot-day.md`, Phase 4, check 17. **Jaws closed:** the gripper homed by closing; nothing in the configuration changes that (see below). The dashboard never changes the setting by itself. |
| The gripper stopped answering while it was homing. (`comms`) | The gripper failed during the home: see the table above. |

**Homed "yes" but the jaws are visibly closed** (after a Home, or a direction mismatch with the
jaws closed): the gripper homed by closing although it reported opening. Do not press Home, Open,
Close or the slider again, stop using the gripper, save diagnostics and report it (the dashboard's
protection against homing by closing does not hold for this gripper). Changing `open_at_1000`
cannot change the direction in which the gripper homes.

**Reading the gripper.** Grip: "moving"; "at its target, holding nothing"; "holding an object" (the
jaws stopped before their target); "the object was lost" (it was held, then let go; kept by the
gripper until its next command; the Log says "The gripper dropped an object."). A drop that happens
while the arm moves is reported when polling resumes after the motion ("The gripper is not read
while the arm moves."); the arm's motion here is a jog, a step or a go-to: in drag mode the gripper
is still read. The readings are marked stale after two seconds without an answer.

**What Stop does to the gripper: nothing.** If the object must be released, press Open. A move
that was waiting when Stop was pressed is discarded; press Open or Close again after Clear Stop.
Without the reserved Stop connection a Stop pressed with the arm at rest or in drag mode can wait
up to 1.3 seconds behind one gripper exchange, and so can a fault in the first second of a motion
that began while an exchange was on its way; and a Stop command waits 2 seconds or more behind a `StopDrag()` the
robot does not answer (`docs/setup-guide.md`, section 4, step 6).

| Notice in the Log | What to do |
|---|---|
| The motion calibration cannot be used ({file} does not record the payload and the tool reach it was measured with (it was made before calibrations recorded them). Run characterise report again on the diagnostics file of the characterisation run, then characterise apply.); the provisional values are in use. | The applied calibration was made before calibrations recorded the payload and the reach. Close the dashboard; `scripts\characterise.bat report data\diagnostics\NAME.zip --robot cr3` on the zip of the Phase 3 characterisation run, then `apply` on the document it writes (nothing is sent to the robot). Until then the assumed values are used. |
| The motion calibration cannot be used ({file} was measured with payload {m} kg at ({x}, {y}, {z}) mm and tool reach {r} mm, but the configuration has payload {m'} kg at ({x'}, {y'}, {z'}) mm and tool reach {r'} mm: the arm was measured as another setup. Run the characterisation again.); the provisional values are in use. | The payload (mass or centre) or `reach_mm` in `config.yaml` is not the one the calibration was measured with, or a gripper was added or removed. Put the configuration back, or repeat the characterisation run (`docs/robot-day.md`, Phase 3, checks 22 and 23). Jog and go-to then run on assumed values. |
| The gripper caught an object. / The gripper dropped an object. | Information (`object_caught`, `object_dropped`). |
| The gripper is connected. | Information: Connect gripper succeeded. |
| The gripper is homed, but its direction confirmation could not be stored (...). Home will be needed again after a restart of the server. | (`end_effector_confirmation_not_stored`) The file `data\state\end-effector\cr3.json` could not be written. The gripper is homed for this run. Check that the folder can be written. |
| The gripper's direction confirmation {file} was written by a newer version of this software / could not be read; it was kept as {name} and a new confirmation was written to {file}. | (`end_effector_confirmation_set_aside`) Information: the old file was renamed, not deleted. |

### `characterise` messages added for Phase 4

`characterise report` prints a line `Setup: payload {m} kg at ({x}, {y}, {z}) mm, tool reach {r} mm.`
and, when it differs from `config.yaml`, "The records were made with another payload or tool reach
than the configuration has: apply will refuse this document." (the document is still written; or
"Setup: the records do not give a usable payload and tool reach."). `characterise apply` refuses
such a document, and one that does not record the setup, with the same words as the notice above,
then "Nothing was changed."; exit code 1. A calibration is accepted when the mass differs by at most
0.001 kg and each centre coordinate and the reach by at most 0.01 mm.

### `check_path` messages

`scripts\check_path.bat line FILE [--max-mm X]` and `scripts\check_path.bat drift FILE [--max-mm X]
[--max-deg X]` read one recording made with the Record panel (`data\recordings\NAME.csv`) and
nothing else: no robot, no server, no lock; it may run while the dashboard runs. The positions are the
controller's own report of the tool's pose, so the tool judges the path as the controller reports
it; it is not an independent measurement of the tool in space. Exit codes: 0 `PASS`; 1 `FAIL` or a
file it refused; 2 wrong options; 3 wrong Python; 70 unexpected error. **Every message names the
line of the file, counted as the file's own lines: the header is line 1 and the first row is line
2.**

`line` needs one move from rest to rest. It prints the number of rows and the length of the move,
"Largest deviation from the straight line: {d} mm at {p} % of the way (limit {x} mm).", and
`Result: PASS` or `Result: FAIL`. `--max-mm` is 0.1 to 10, default 1. `drift` needs drag mode on in
every row, for at least 10 seconds, with no gap longer than 0.1 s. It prints the rows and the
seconds recorded, "Tool position moved up to {d} mm (limit {x} mm).", "Joint angle changed up to
{a} deg, joint {n} (limit {y} deg)." and the result. `--max-mm` is 0.1 to 50, default 2;
`--max-deg` is 0.01 to 5, default 0.2. The figures are taken over the first 10 seconds and from the
first row of the recording.

| Message | What to do |
|---|---|
| {file} cannot be read: {reason}. / {file} is empty. / {file} has no column {name}. Use a file made with the Record panel. / {file} line {n}: {column} is '{text}', not a number. / ... is not finite. | Check the path; use a file made with the Record panel; record again. |
| {file} has fewer than two rows. Record for longer. / The recording has fewer than two rows. Record for longer. | Record for several seconds. |
| The controller's clock went back at line {n}. | The file was edited, or the controller's clock jumped. Record again; if it repeats, save diagnostics and report it. |
| The recording covers {t} s; at least 0.5 s are needed (rest at the start, the move, rest at the end): nothing can be measured. (`line`) | Record the whole move with rest before and after. |
| The recording has too few rows in its first or last 0.25 s to see whether the arm was at rest at its start (or end): nothing can be measured. (`line`) | Rows are missing at the start or the end: record again, with the arm still for a clear 3 seconds before the move and after it. |
| The recording must start before the move and end after it (the arm was moving at its start). / (... at its end). (`line`) | The first or the last 0.25 s was not at rest (no tool coordinate may change by more than 0.05 mm, which is about seven times stricter than the dashboard's own rest rule, so an arm the dashboard shows at rest can still be refused). **Record again.** Wait three seconds before you start the move and three seconds after "Arrived" before you press the recording's Stop. |
| The move is shorter than 20 mm ({d} mm); nothing can be measured. (`line`) | Use two points farther apart. |
| Drag mode was not on for the whole recording (line {n}). (`drift`) | `drag_status` must read exactly 1 in every row. Start the recording after drag mode is on and stop it before turning it off. Record again. |
| The recording covers {t} s; 10 s are needed. (`drift`) | Record for at least 12 seconds with your hands off. |
| The recording has a gap of {t} s at line {n}; record again. (`drift`) | Two rows in the first 10 seconds were more than 0.1 s apart. Record again; if it repeats, save diagnostics and report it. |
| error: argument --max-mm: ... / --max-deg: ... must be from ... to ... | Give a number within the range shown. |
| `Result: FAIL` | The figure is over its limit. Do not argue with it: keep the recording, save diagnostics and report it. For `drift` the payload is probably wrong for this gripper (see above). For `line` write down the figure and where it occurred. |

## 11. When asking for help

Keep: the text of the message, what you were doing, and the diagnostics zip. Upload the zip by
hand. Nothing is sent automatically.
