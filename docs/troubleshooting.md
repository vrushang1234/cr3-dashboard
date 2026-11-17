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
| The robot has {n} alarm(s). See the alarm list. | The robot reports alarms. | Read the alarm list in the Status panel: it gives the cause and remedy. This version cannot clear alarms; clear them in DobotStudio Pro, and save diagnostics first if the cause is unclear. |
| Something other than this dashboard is controlling the robot (robot mode: ...). The dashboard is read-only. | The robot is in a mode the dashboard did not cause (for example, DobotStudio Pro is moving it). | Finish what the other program is doing. The message goes away when the mode returns to normal. |
| The arm is powered off. / The arm is starting up. / The arm is disabled; its brakes are on. | Plain descriptions of the arm's state. | Nothing to do in Phase 1. |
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
| The dashboard server stopped unexpectedly (exit code {n}). Restarting (k of 5). | The server crashed and is restarting. If it happens again, save diagnostics, and upload `data\logs` files too. After five restarts in ten minutes it gives up with code 70. |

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

## 8. When asking for help

Keep: the text of the message, what you were doing, and the diagnostics zip. Upload the zip by
hand. Nothing is sent automatically.
