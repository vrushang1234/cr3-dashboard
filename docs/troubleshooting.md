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
| The robot has {n} alarm(s). See the alarm list. | The robot reports alarms. | Read the alarm list in the Status panel: it gives the cause and remedy. With the monitoring-only version nothing can be cleared from the dashboard; clear alarms in DobotStudio Pro, and save diagnostics first if the cause is unclear. From Phase 2 press **Clear Errors** (section 8); alarms that come back or that it cannot clear are cleared in DobotStudio Pro. |
| Something other than this dashboard is controlling the robot (robot mode: ...). The dashboard is read-only. | The robot is in a mode the dashboard did not cause (for example, DobotStudio Pro is moving it). | Finish what the other program is doing. The message goes away when the mode returns to normal. |
| Something other than this dashboard changed the robot ({what}). The dashboard is read-only until you acknowledge this and enable again. | While the arm was enabled by this dashboard, it was disabled elsewhere, its speed setting was changed, drag mode was switched on, the arm moved, or the robot went into a mode that is not normal operation (modes 2, 8 or 11). | Find out what did it (DobotStudio Pro open? someone at the controller?). Press **Acknowledge**, then Enable. The robot's own E-stop is not "something else": it shows as an alarm. |
| The arm is powered off. / The arm is disabled; its brakes are on. | Plain descriptions of the arm's state. | From Phase 2: Power On, then Enable, when you want to use it. |
| The arm is starting up. This takes about 10 seconds. | Power On is running. | Wait. If it is still starting after 30 seconds the Power On fails with a time-out (section 8). |
| The arm is enabled, but not by this dashboard session. Press Enable before moving it. | The arm was enabled by someone else, or the dashboard was restarted (or killed) while it was enabled. | Press Enable (and confirm), or Disable. The idle timer also disables it if no browser is connected for the idle time. |
| Ready. | The arm is enabled by this dashboard. | Nothing. |
| The robot's command queue is paused. Press Enable to resume it. | The robot's queue is paused or not running. | Press Enable. |
| Stopped. Press Clear Stop to allow motion again. | The Stop is set. | Press Clear Stop when the arm is at rest (section 8). |
| The robot reports type {value} ({name}), but the configuration says {model}. The dashboard stays read-only. Correct config.yaml and restart. | You are connected to a different robot model than the one configured. | Check the address in `config.yaml`. Close the dashboard, fix the file, start again. |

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
| Code 4: the configuration is missing or invalid | The lines above it name the field in `config.yaml`. Fix the file. |
| Code 5: a server is already running | The message names its process. Use that window, or close it first. Only one dashboard can run, and only one program may talk to the robot. |
| Port {port} is in use by another program. Close it, or set server.port in config.yaml. (code 6) | Close the other program, or change `server.port`. |
| The user interface is missing or out of date. Run scripts\update.bat (or scripts\setup.bat). (code 7) | Run `scripts\setup.bat`. |
| The dashboard server stopped unexpectedly (exit code {n}). Restarting (k of 5). | The server crashed, or was killed, and is restarting. A crashed or killed server does not disable the arm: if it was enabled it stays enabled, and the restarted dashboard says it was not enabled by this session; press Enable or Disable. If it happens again, save diagnostics, and upload `data\logs` files too. After five restarts in ten minutes it gives up with code 70. |
| Exit code 130 | You ended the dashboard with Ctrl+C. Normal. |

## 5. Checks of `scripts\doctor.bat`

Run `scripts\doctor.bat --no-robot` to check the installation without touching the robot. Run
`scripts\doctor.bat` (only on the bench, with the dashboard closed and nothing else connected) to
include the robot checks. It changes nothing.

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
| D10 Phase lock | The phase-lock file cannot be read, so every robot stays locked. Run `scripts\phase.bat status`; it says what to move away. Then mark the phases again. |
| D11 Timer | A warning: this PC's timer is coarse or slow. Close other programs, run the self-test, upload the result. |
| D15 Process priority | A warning: the running server has a different priority than `server.process_priority` says. Restart the dashboard. If the dashboard log says the priority could not be set, the dashboard still works; run the self-test and upload the result. |
| D12 Robot connection | As the "refused", "no answer" and "could not connect" rows of section 1. |
| D13 TCP mode | As the "not in TCP/IP mode" row of section 1. |
| D14 Status packets | The status stream is not readable, or the robot type is not the configured one. Close DobotStudio Pro; check the model in `config.yaml`. |

D12 to D14 are skipped when the dashboard is running: only one program talks to the robot at a
time.

## 6. `phase.bat` refusals

| Message | What to do |
|---|---|
| There is no robot "{id}" in config.yaml. | Use the id from `config.yaml` (`cr3`). |
| Phase {n} cannot be marked as passed on {id}: the last phase passed there is {level}. | Phases go in order. Mark the earlier one first. |
| Stop the dashboard first. The change takes effect when it is started again. | Close the dashboard window. |
| This command must be typed at the PC. | Run it by hand in a Command Prompt, not from a script. |
| Not confirmed. Nothing was changed. | Type the confirmation exactly as shown. |

## 7. Preflight problems

The preflight's codes and what to do about each are in `docs/robot-day.md`, Phase 0.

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
| the arm is not at rest | Enable, Clear Stop, Take Over and others need every reported joint speed below 0.5 deg/s and no joint angle changed by more than 0.05 deg in 200 ms. | Wait a moment. If the arm is really still and this stays, save diagnostics. |
| the arm is still stopping | The Stop sequence has not finished. | Wait. If the red "Press the emergency stop button" message appears, press the physical E-stop. |
| Stop is not set | Clear Stop with nothing to clear. | Nothing. |
| nothing needs acknowledging | Acknowledge with no banner. | Nothing. |
| the confirmation is no longer valid | The Enable dialog was open more than 30 seconds, was already used, was opened in another tab, or the arm moved, or the robot's session was reset (link lost, alarm, disable) after it was opened. | Press Enable again and confirm within 30 seconds. |
| this tab has not synchronised its clock with the server yet | The tab has only just connected. | Wait a few seconds and press again. |

### Stop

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
| Notice: "No browser has been connected for {n} minutes. The arm has been disabled." | The idle timer disabled the arm. | Enable it again when you need it. |
| The dashboard starts and says the arm is enabled but not by this session | The server was killed or crashed, or the PC lost power, so it could not disable the arm; or someone enabled it. | Press Enable (confirm) or Disable. |
| The arm is still enabled after you closed the window or pressed Ctrl+C | The shutdown did not finish within 4 seconds, or Windows ended the dashboard early. | Start the dashboard and press Disable. Save diagnostics. Always press Disable before logging off or shutting Windows down. |
| The arm is not disabled when the arm was in error, paused or in drag mode at exit | The dashboard never disables from those states. | Disable it when the state allows. |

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
| A warning in the Log that the payload the robot reports differs from what was sent | Record it and save diagnostics. Nothing else changes. Whether the robot reports the payload at all after Enable is one of the things the Phase 2 test records. |
| Payload saved, but the robot uses the old values | Payload changes take effect when the dashboard is restarted. Close it (disable the arm first) and start it again. |

## 9. When asking for help

Keep: the text of the message, what you were doing, and the diagnostics zip. Upload the zip by
hand. Nothing is sent automatically.
