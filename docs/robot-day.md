# Robot day: operator procedure

Step-by-step procedure for testing on the real robot. Each phase has its own section, and each
phase is run only after the previous one has passed on this robot.

The document is read in this order: the general rules; "Before the first day" (what must be
settled or measured before the robot is touched); "The order of the days" (three days, and where
each may end); Phase 0 to Phase 4, each with a head that says what must be true before it starts,
how long it takes, which checks need a second person and where the day may end, and each ending
with its results sheet; the summary sheet; and the questions only this robot can answer.

## General rules for every session

- Only one machine talks to the robot at a time. While the bench PC runs anything from this
  project, the laptop does not connect to the robot, and the other way round. The preflight and
  `reset_check` refuse to run while a dashboard server on the same PC holds the robot, but
  neither can see the laptop: that half of the rule is yours.
- The physical emergency stop is the safety device. Keep it within reach. The dashboard's Stop,
  its limits, its speed caps, hold-to-run and the rules that end drag mode are conveniences and
  are not safety functions.
- **Where everyone is.** Every check in which anything can move starts with one line, directly
  under its heading, in this form:

  **Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person:
  not needed; who is inside the arm's reach: nobody.

  "Anything can move" means the check sends, or can cause, `PowerOn()`, `EnableRobot(...)` (the
  arm settles a little when its brakes release), `DisableRobot()` (the arm drops a few
  millimetres when its brakes engage), a jog, a step, a go-to, drag mode, a gripper Home, Open,
  Close or move, or the release of the physical E-stop. The places in the line are always one of
  four: **on the E-stop** (the hand rests at the button, ready to press it, without pressing it);
  **on the arm at the forearm or wrist** (in drag mode only, never at the gripper); **away from
  the arm and the gripper**; **at the keyboard**. Your own place is at the PC, outside the arm's
  reach; in drag mode only the hand that holds the arm goes into its reach.
- **The hands rule.** Never put a hand between the jaws or under an enabled arm, and never under
  an object the gripper holds; no step of this document asks you to. Before any jog, step or go-to the
  hand comes off the arm, you step back out of its reach, and that hand goes to the E-stop. A
  check in which a hand is on the arm and a motion follows says in its own "Where everyone is"
  line when the hand comes off. The one exception is the 12 seconds of Phase 4, check 11, in
  which no hand is on the arm in drag mode; that check has its own precautions.
- **A mouse.** Every press of the page that is meant to act is a mouse press, with one exception:
  in Phase 3, check 12 and Phase 4, check 7, part 3, the second person presses Space on the page's
  Stop button, which they have given the focus with the keyboard before the motion. (Phase 3,
  check 4 and Phase 4, check 18 also press keys on the page, to see that they do nothing.) If the
  bench PC has a touchscreen and you use it in a check, the second person stands at the physical
  E-stop throughout that check, because then neither of your hands is free for it.
- **One version for every phase: the tested version.** Every phase on the robot runs the same
  commit, the one the accepted bench run W2 ran on ("Before the first day", row 1). Its commit id is
  on the summary sheet; you were given it by the project's orchestrator. Each phase's Prepare
  updates the PC to it and checks it. Do not update the PC to `phase-0`, `phase-1` or `phase-2`
  for a robot test: those tags are older commits, from before the Stop path was corrected, and a
  phase is not tested on the robot with code known to be wrong. The tested version has every
  function of Phases 1 to 4. **What the dashboard may do on this robot is decided by the phase
  lock**, which unlocks a phase's functions only when the phase before it has been marked as
  passed on this robot (`scripts\phase.bat status` shows how far it is). A control of a later
  phase is greyed out with "Locked until phase 2 has passed on this robot (passed so far: ...)."
  (with the number of the phase that has to pass first), and a request for it is refused with
  "this function is locked until the previous phase has passed on this robot". That is the lock
  working: do not try to get round it, and never edit the phase-lock file.
- **Diagnostics before anything is switched off.** Save diagnostics and upload every zip by hand.
  Nothing is sent anywhere automatically.

**The tools this document uses**, all run in a Command Prompt in the `cr3-dashboard` folder.
None of them sends anything to the robot unless this list says so.

| Tool | Used in | What it sends to the robot |
|---|---|---|
| `py -3.14 -m backend.tools.preflight` | Phase 0 | read-only queries, and a second dashboard and a second status connection for a moment (its checks C10 and C11); it changes nothing |
| `git fetch --tags`, `git checkout COMMIT`, `git rev-parse HEAD` | Phase 0, "Get the code" (COMMIT is the tested version's commit id) | nothing (git's own commands) |
| `scripts\update.bat --to COMMIT` | the Prepare of Phases 1 to 4 (COMMIT is the tested version's commit id) | nothing |
| `scripts\doctor.bat --no-robot` | the Prepare of Phases 1 to 4; its line `D03 Version` names the commit the PC runs | nothing; without `--no-robot` it sends `RobotMode()` only |
| `scripts\phase.bat status` and `scripts\phase.bat pass N --robot cr3` | every phase | nothing |
| `scripts\start.bat`, and `scripts\start.bat --no-restart` | Phases 1 to 4 | the dashboard itself: what each phase's table "Commands the robot receives in this phase" lists |
| `scripts\check_speeds.bat` | Phases 2 and 3 | nothing: it reads a recording |
| `scripts\reset_check.bat --robot cr3` | Phase 3, "Before the first motion" only | `ResetRobot()`, once per run, after you type the confirmation |
| `scripts\suspend_server.bat --after 10 --for 3` | Phase 3, check 17 only | nothing: it freezes the dashboard server for 3 seconds |
| `scripts\characterise.bat report` and `apply` | Phase 3, check 23; Phase 4, Prepare step 5 | nothing |
| `scripts\check_path.bat`, with `line` or `drift` | Phase 4, checks 9 and 11 | nothing: it reads a recording |
| `taskkill /F /PID`, `type data\state\server.json`, `timeout`, `powercfg /requests`, `powershell` | Phases 2 to 4, where a check names them, and "Before the first day", row 11 | nothing (Windows' own commands) |
| DobotStudio Pro | Phase 0 Prepare; Phase 1 check 3; the joint limits | it is closed before any tool of this project runs |

## Before the first day

Each row is settled, measured or checked before the phase in "Needed before", and written where
"Recorded" says. A row that is not done stops the phase it is needed for.

| # | What | Who | How | Needed before | Recorded |
|---|---|---|---|---|---|
| 1 | **The tested version.** The bench run W2 is accepted on the commit that will be tested. That commit is the tested version: every phase on the robot runs it (the general rules). The orchestrator gives the owner its commit id; it carries the tags `phase-3` and `phase-4`. If a correction is made between two days, the tested version becomes the commit of the bench run that accepted the correction, again given as a commit id (no tag is moved) | the owner runs it; the project's orchestrator accepts it and gives the commit id | `scripts\test.bat --browser --soak 30` on the bench PC; its report uploaded | everything | summary sheet: the tested version's commit id (and a correction's, with its date) |
| 2 | **The gripper's mass**: 1.3 kg (`PLAN.md`, decision 25, and the default in `config.yaml`) or 1.2 kg (the maker's manual for the AG-145). Which is right is not decided, and this document does not pick one | **the owner** | by the maker's manual, or by weighing the gripper with its fingers and cable | **Phase 2**, not Phase 4: the payload is sent with every Enable from Phase 2 on, and the motion calibration of Phase 3 is bound to it. A mass changed later makes the 48 jogs of Phase 3, check 22, a calibration of another setup, and they are repeated | summary sheet; Phase 2, Prepare step 4 |
| 3 | The tool's reach, `reach_mm` | the owner, with a ruler | Phase 3, Prepare step 5 | Phase 3, check 22 | Phase 3 results sheet |
| 4 | **The six joint limits** from DobotStudio Pro: twelve numbers, each read back against the screen a second time | the owner | Phase 0, "Prepare the robot", step 4; read again on the day of Phase 3 (its Prepare step 4 uses that day's values) | Phase 3 | Phase 0 and Phase 3 results sheets |
| 5 | The controller's version; the Jog and Playback speed settings | the owner | Phase 0, "Prepare the robot", step 4 | Phase 0 | Phase 0 results sheet |
| 6 | **The reserved Stop connection**: `reserve_stop_connection: true` if and only if the Phase 0 preflight reported `multi.dashboard.both_work` (its check C10) | Phase 0 decides it; the owner sets it | `config.yaml`; `docs/setup-guide.md`, section 4, step 6 | **Phase 2**, Prepare step 5, so that every Stop check of Phases 2 and 3 tests the setting the robot will keep | summary sheet |
| 7 | A second person for the checks that need one | the owner | the list in the head of each phase | the day of that phase | summary sheet |
| 8 | The bench PC: a display of at least 1280 by 720 px; a mouse (with a touchscreen, a second person is at the E-stop throughout every check in which it is used); Windows updates paused for the day (a forced restart is a power loss for the dashboard: the arm is left enabled, `PLAN.md` item 21); the laptop not connected to the robot | the owner | by eye | every day | summary sheet |
| 9 | The bench: the arm's whole reach clear; for Phase 4 a soft, worthless object, a box or a block it stands on, a soft pad, boxes to raise the pad, and a ruler; the physical E-stop within reach of the PC | the owner | by eye | Phase 2; the object, the pad and the ruler before Phase 4 | — |
| 10 | The data directory of the bench PC, if the dashboard is already installed there: no phase passed on `cr3`, no motion calibration applied, `joint_limits_deg: null` | the owner | `scripts\phase.bat status`; `scripts\doctor.bat --no-robot` | Phase 0 | Phase 0 results sheet |
| 11 | **Closing the console window.** The bench run's probes WP1 and WP2 close the window of the dashboard server as an operator does. A program cannot close a window that **Windows Terminal** shows (tabs along the top of the window, the usual one on Windows 11), so there the bench run skips them, and this row's check by hand is the test; under the older **console window** (a plain title bar, no tabs) they run. Write down which of the two shows the window of `scripts\start.bat` on the bench PC. If the bench run skipped WP1 or WP2: start `scripts\start.bat --sim`, enable the simulated arm and turn its drag mode on, and close the console window with its X button. The window must go by itself within a few seconds. Before you start anything again, read the end of the server's log: `powershell -NoProfile -Command "Get-Content data\logs\server.jsonl -Tail 40"`. Near the end it must show `StopDrag()` and then `DisableRobot()`, and its very last line must contain `disconnected (shutdown)`, the last line an orderly shutdown writes. A log that ends earlier means the shutdown did not run to its end. (Starting the dashboard again does not show it: a new simulated arm starts disabled, whatever the old one was.) | the owner | as described | Phase 2 | summary sheet |

## The order of the days

The five phases do not fit one day. Between two phases the results are uploaded and reviewed
before `phase pass N` is typed (each phase's last section says so), so a day also ends where a
review is waited for. The lengths are estimates; they do not count the time a review takes.

| Day | Phases | Estimate | The day may end | If it ends there, the next day begins with |
|---|---|---|---|---|
| 1 | Phase 0 (30 min); upload; review; `phase pass 0`; Phase 1 (1 h); upload; review; `phase pass 1`; then Phase 2 (2 h to 3 h) if the review came back | 4 h to 5 h | after Phase 1, or after Phase 2 | the head of the next phase |
| 2 | Phase 3: "Before the first motion", checks 1 to 21, then the characterisation run (check 22, 48 jogs), checks 23 to 25 | 5 h to 6 h | after check 21, or after check 25. Never between the two parts of "Before the first motion", never during check 22 (a restart during it is allowed for, but a night is not) | the version checked (Phase 3, Prepare step 2: the commit in `doctor`'s line `D03 Version` is the tested version on the summary sheet; if a correction has made a new tested version since the day before, Prepare step 1 first, and the person leading the test says which checks are done again); the joint limits read again in DobotStudio Pro and compared with the summary sheet; **whether the robot was still in TCP/IP mode after its power was cycled, written down**; the robot switched to TCP/IP mode; then Phase 3's Run and the next check |
| 3 | Phase 4: checks 1 to 9 (points and go-to), 10 to 14 (drag mode), 15 to 23 (gripper), 26; 24, 25 and the optional parts 13a and 22a only with their go-ahead | 5 h to 6 h | after check 9, after check 14, or at the end | as day 2 (the version checked with Phase 4, Prepare step 2); the payload and the reach checked against the summary sheet; the calibration notice read (Phase 4, Prepare step 5) |

At the end of every day, in this order:

1. The arm is disabled from the dashboard and seen "disabled" on the page before the dashboard is
   closed.
2. Nothing is left held in the gripper.
3. The diagnostics of the day are saved and uploaded before anything is switched off.

## Phase 0: preflight (read-only)

The preflight tool only reads. It never enables, moves or changes the robot. It checks that the
bench PC can talk to the robot, that the robot's status packets are decoded correctly, and that
the robot's kinematics commands are usable, and it writes one diagnostics file.

- **Before this phase starts:** rows 1, 5 and 10 of "Before the first day" are done; the robot is
  powered and has finished starting; nothing else is connected to it.
- **How long:** about 30 minutes.
- **A second person:** not needed. Nothing moves in this phase.
- **The day may end:** after this phase, once the diagnostics file is uploaded.

### What you need on the bench PC

Only two programs, both installed for your own account:

1. **git** (from <https://git-scm.com/download/win>).
2. **Python 3.14** (from <https://www.python.org/downloads/windows/>). Keep the option that
   installs the `py` launcher.

Nothing else is needed for Phase 0: no virtual environment, no packages, no Node.js.

### Get the code

1. Open a Command Prompt.
2. Go to the folder where the code should live, for example `cd %USERPROFILE%`.
3. The first time only: `git clone https://github.com/vrushang1234/cr3-dashboard.git`
4. `cd cr3-dashboard`
5. Fetch the tested version and select it: `git fetch --tags` and then `git checkout COMMIT`,
   where COMMIT is the commit id you were given (the summary sheet has it once; the general
   rules say why every phase runs this one version).
6. Check the version: `git rev-parse HEAD` prints the commit the checkout is on, as 40 letters and
   digits. It must begin with the commit id on the summary sheet. If it does not, do not run the
   tool: run step 5 again with the right commit id. (The dashboard's `doctor` names the commit in
   the later phases; it needs the installation, which Phase 0 does not.)
7. Check Python: `py -3.14 --version` must print `Python 3.14.` followed by a number.

### Prepare the robot

1. Power the robot on and wait until it has finished starting.
2. Open DobotStudio Pro on the bench PC and connect to the robot.
3. Leave the robot **disabled** and at rest. Do not enable it for Phase 0.
4. Write down these values from DobotStudio Pro; the tool asks for them at the end:
   - the controller version;
   - the joint limits of J1 to J6;
   - the Jog speed settings;
   - the Playback speed settings.
5. Switch the robot to **TCP/IP secondary development mode** in DobotStudio Pro.
6. **Close DobotStudio Pro completely.** It holds a connection to the robot, and the tool fails
   if anything else is connected.
7. Make sure nothing else on this PC or on the laptop is connected to the robot.

### Run the tool

From the `cr3-dashboard` folder:

```
py -3.14 -m backend.tools.preflight
```

It connects to the robot at `192.168.5.11`, prints one progress line per check, and takes about
ten seconds. At the end it asks for the values you wrote down; type each one and press Enter, or
press Enter to skip.

If the dashboard is installed on this PC and running, close it first (its console window). The
preflight refuses to run while a dashboard server on this PC holds the robot: it says "Another
dashboard server is already running (process ..., port ...)." and "Stop the dashboard first. The
preflight did not connect to the robot.", sends nothing, writes no file and ends with exit code 5.
Close the dashboard and run the tool again. This refusal sees only this PC: a program on the
laptop connected to the robot is not seen, so make sure yourself that nothing there is connected
(step 7 above).

### What a pass looks like

The last lines read:

```
Result: PASS  (0 failed, 0 warning(s))
Straight-line motion through the stream (decision 32): usable
Diagnostics file: C:\...\cr3-dashboard\data\diagnostics\preflight-...-robot.zip
Please upload this file so the results can be reviewed.
```

`PASS_WITH_WARNINGS` is also a pass; read the `[WARN]` lines and mention them when you upload.
`FAIL` is not a pass. Fix the cause named in the `[FAIL]` line and run the tool again.

### The diagnostics file

- It is written to `data\diagnostics` inside the `cr3-dashboard` folder, and the tool prints its
  full path. Every run writes a new file; nothing is overwritten.
- Nothing is sent anywhere automatically. **Upload the zip by hand** after every run, including
  failed runs.

### What each failure means

| Code shown in the report | Meaning, and what to do |
|---|---|
| `dashboard.refused` | The robot refused the connection: check it is powered on and has finished starting. |
| `dashboard.timeout` | No answer at all: check the cable, that the PC has a `192.168.5.x` address, and that the robot is on. |
| `dashboard.unreachable` | The network reported an error (shown in the line): check the cable and the PC's address. |
| `tcp_mode.closed` | The robot closed the connection: it is not in TCP/IP mode, or DobotStudio Pro is still open. |
| `tcp_mode.refused_by_controller` | The robot says it is not in TCP mode or is still starting: switch the mode in DobotStudio Pro, close it, retry. |
| `tcp_mode.no_reply` | The robot did not answer within 2 seconds: restart the robot and retry. |
| `tcp_mode.bad_reply`, `tcp_mode.unexpected_value` | The robot's answer was not understood: upload the file. |
| `feedback.refused`, `feedback.timeout`, `feedback.unreachable` | As for the dashboard lines, on the status port 30004. |
| `feedback.silent`, `feedback.closed` | Another program holds the status connection: close DobotStudio Pro and anything else, retry. |
| `feedback.stalled` | Status packets stopped arriving: retry; if it repeats, upload the file. |
| `feedback.no_valid_packet`, `feedback.corrupt` | The status packets are not in the expected format: upload the file. |
| `robot_type.unexpected` | The robot reports a model other than a CR3: check you are connected to the right robot. |
| `cross_check.joints_differ`, `cross_check.pose_differs` | Decoded values disagree with the robot's own answer: **stop here** and upload the file. |
| `cross_check.query_failed`, `cross_check.no_packet` | The comparison could not be made: retry with the robot at rest; if it repeats, upload the file. |
| `alarms.query_failed` | The robot did not answer the alarm query: retry. |
| `multi.dashboard.lost` | Opening a second connection lost the first and it could not be reopened: restart the robot, retry with `--skip-multi-connection`, upload both files. |
| `kinematics.alarm_raised` | The robot raised an alarm during the kinematics probe. The tool did not clear it. Upload the file before clearing it in DobotStudio Pro. |

Warnings worth knowing: `state.alarm` and `alarms.present` mean the robot already has an alarm
(the kinematics probe is then skipped); `state.moving` means the arm was moving, so run again with
it at rest. A `kinematics.*` warning ends with "Straight-line motion will be unavailable." That is
not a fault of the robot; upload the file so the plan can be adjusted.

The tool exits with code 3 and connects to nothing if the wrong Python is used (run it with
`py -3.14`), with code 4 if it could not write the diagnostics file (the report is still
printed; check that the folder is writable), and with code 5 if a dashboard server on this PC
holds the robot (see "Run the tool").

### Useful options

| Option | Use |
|---|---|
| `--label NAME` | Adds a short name to the file name, for example `--label disabled-at-home`. |
| `--skip-multi-connection` | Skips the two checks that open a second connection. |
| `--no-notes` | Does not ask for the DobotStudio Pro values. |
| `--help` | Lists every option. |

### The results sheet

Copy this table to your sheet and fill in the blanks. "Result" is pass, fail or not done.

| Item | What is written | Unit | Pass mark | Value | Result | File |
|---|---|---|---|---|---|---|
| Prepare the robot, 4 | the controller version (reported: 3.5.8, protocol V3) | — | — | | | |
| Prepare the robot, 4 | the lower and upper limit of J1 to J6 from DobotStudio Pro, each read back a second time | deg | twelve numbers | | | |
| Prepare the robot, 4 | the Jog speed settings and the Playback speed settings | as DobotStudio Pro shows them | — | | | |
| Before the first day, row 10 | the phase lock and the data directory of the bench PC, if the dashboard was already installed | — | no phase passed on `cr3`; no calibration; `joint_limits_deg: null` | | | |
| Result | the line `Result: ...` and every `[WARN]` and `[FAIL]` line | — | `PASS` or `PASS_WITH_WARNINGS` | | | the zip |
| C10 | whether the report has `multi.dashboard.both_work` ("The robot serves two dashboard connections at once."), `multi.dashboard.second_rejected`, or the checks were skipped | — | none: it decides `reserve_stop_connection` (Phase 2, Prepare step 5) | | | the zip |
| Straight line | the line "Straight-line motion through the stream (decision 32): ..." | — | — | | | the zip |

## Phase 1: monitor-only dashboard (read-only)

Run this only after Phase 0 has passed on this robot and you have marked it
(`scripts\phase.bat pass 0 --robot cr3`). The dashboard only reads. It does not power on, enable
or move the robot: the tested version has the controls of the later phases, and the phase lock
keeps them greyed out on this robot (the general rules). **In this phase the dashboard cannot stop
the robot.** The page has no Stop button: the Stop region shows instead "Monitoring only. This
dashboard is not controlling the robot. To stop the robot use the physical E-stop.", and nothing on
the page offers Stop or Clear Stop. **The physical emergency stop is the safety device**, in this
phase as in every phase. Keep it within reach. Installation is in `docs/setup-guide.md`, daily use in
`docs/operator-guide.md`, and every message in `docs/troubleshooting.md`.

- **Before this phase starts:** Phase 0's file has been reviewed and `phase pass 0` typed; the
  dashboard is installed (`docs/setup-guide.md`).
- **How long:** about 1 hour.
- **A second person:** not needed. Nothing moves in this phase; check 4 unplugs the robot's network
  cable, which is away from the arm.
- **The day may end:** after this phase. The dashboard is closed by its window.
- **Drag mode started at the robot.** Nobody turns drag mode on at the robot in this phase. If it
  comes on (the arm's own button or the controller), the dashboard cannot end it: end it at the
  robot, or press the physical E-stop. Write down what the controller did (row B65 of
  "Questions only this robot can answer").

### Prepare

1. Close the dashboard if it is running. Update to the tested version:
   `scripts\update.bat --to COMMIT`, where COMMIT is the commit id of the tested version on the
   summary sheet (`--to` takes any tag or commit). It first prints where the PC was, in a line
   that ends `To come back: update --to ...`: write that commit down, it is how you go back. It
   runs setup and ends with `Setup finished.` The update refuses to run while the dashboard is open
   ("Stop the dashboard before updating (close its window or press Ctrl+C in it).", exit code 5)
   and refuses if tracked files in the folder have been changed (exit code 1); a refusal, and a
   failed fetch or checkout, changes nothing (`docs/setup-guide.md`, "Updating").
2. Check the installation and the version: `scripts\doctor.bat --no-robot`. It must not show
   `[FAIL]`, and its version line, `[INFO] D03 Version: Server version ..., commit ...`, must name
   the tested version: the 12 letters and digits after `commit` are the first 12 of the commit id
   on the summary sheet (a tag may follow them). Write them on the summary sheet. If they differ,
   or the line is `[WARN]` with "Tracked files are modified.", do not start the phase: run step 1
   again, or ask the person leading the test.
3. In `config.yaml`, write the controller's joint limits you noted in Phase 0 into
   `joint_limits_deg` if you have not yet (or leave `null`; the rows then say "limits not set").
4. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
   development mode, and close DobotStudio Pro completely.
5. Make sure the laptop is not connected to the robot.
6. Optional: run `scripts\doctor.bat` once for the robot checks (D12 to D14), with the dashboard
   closed. It sends only `RobotMode()`.

### Run

1. Double-click `scripts\start.bat`. Wait for `Dashboard: http://localhost:8000`.
2. Open that address. The top bar must show the robot state "disabled" and no red banner.
3. Work through the checks below and tick each one off.
4. Press **Save diagnostics** in the Diagnostics panel at the end, and after any check that did
   not go as described. **Upload each zip by hand.**
5. Close the console window (or Ctrl+C) to stop the dashboard.

### Checks

| # | Check | What you should see |
|---|---|---|
| 1 | Values match the preflight | The joint angles and tool pose in the Status panel match the preflight report (and `GetAngle`/`GetPose` values in it) at the same pose. The Stop region shows "Monitoring only. This dashboard is not controlling the robot. To stop the robot use the physical E-stop." and no Stop button. A Stop button there means the phase lock is not what this runbook assumes: do not continue; save diagnostics, close the dashboard, run `scripts\phase.bat status` and report it. |
| 2 | The 3D arm matches | The picture matches the real arm at rest. "Model check" reads `ok`. |
| 3 | Leaving TCP mode | In DobotStudio Pro leave TCP/IP mode (do not close it for this check, or switch back after). The top bar shows a red banner with the TCP mode message. Switch back and close DobotStudio Pro: the dashboard reconnects by itself, with no restart. Write down which of the two the robot did: it closed the connection, or it answered with an error that says it is not in TCP mode (read the Log). |
| 4 | Unplug the cable | Unplug the robot's network cable. A clear message appears within a few seconds, values go "stale", plots show a gap. Plug it back in: the dashboard recovers by itself. Write down how long after you plugged the cable back the values were live again (your estimate; the reviewer reads the exact reconnect time from the zip of check 7). |
| 5 | Recording rate | Press Start in the Record panel, wait 60 seconds, press Stop. The file has about 7500 rows (125 per second) and "dropped" is 0. |
| 6 | Timing self-test | With the Plots and 3D view visible and the tab in front, run the self-test. The verdict must be a pass. |
| 7 | Diagnostics | A diagnostics zip is written and its path is shown. |

The checks that disturb the connection (3 and 4) also exercise recovery; the dashboard must not
need restarting. If any check does not behave as described, do not continue: save diagnostics,
upload it, and report the check number.

### The results sheet

| Check | What is written | Unit | Pass mark | Value | Result | File |
|---|---|---|---|---|---|---|
| 1 | whether the Status panel matched the preflight report; what the Stop region showed | — | the same values at the same pose; the text "Monitoring only. ..." and no Stop button | | | |
| 2 | what "Model check" read | — | `ok` | | | |
| 3 | which of the two the robot did out of TCP/IP mode: closed the connection, or answered with an error | — | the banner shown; reconnected with no restart | | | |
| 4 | how long after the cable was plugged back the values were live again | s | recovered with no restart | | | the zip of check 7 |
| 5 | the rows of the 60-second recording, and "dropped" | rows | about 7500; dropped 0 | | | the recording |
| 6 | the self-test's verdict | — | a pass | | | |
| 7 | the path of the diagnostics zip | — | written | | | the zip |

### Marking Phase 1 as passed

Only when every check above is done and the results have been reviewed:

```
scripts\phase.bat pass 1 --robot cr3
```

Type the confirmation exactly as the tool shows it. The dashboard must be closed first.


## Phase 2: power, enable, Stop and the control lock (changes the robot)

Run this only after Phase 1 has passed on this robot and you have marked it
(`scripts\phase.bat pass 1 --robot cr3`). **This is the first phase that changes the robot.** The
dashboard can power the arm on, enable it, disable it and clear its errors. It still cannot move
it: the motion port is never opened and nothing in this phase moves a joint. This is the first
phase in which the page has a Stop button: it appears after `phase pass 1`, at the next start of
the dashboard, where Phase 1 showed the text "Monitoring only. ...". The dashboard's Stop
button is a convenience. **The physical emergency stop is the safety device.** Keep it within
reach for every check, with your hand near it for every step marked "Robot changes". Daily use is
in `docs/operator-guide.md`, every message in `docs/troubleshooting.md`.

You also need the go-ahead of the person leading the test, for exactly the commands listed next.

- **Before this phase starts:** Phase 1's results have been reviewed and `phase pass 1` typed; the
  gripper's mass is settled by the owner ("Before the first day", row 2); the Phase 0 preflight's
  check C10 is known (row 6); the bench is as rows 8 and 9 say.
- **How long:** 2 to 3 hours.
- **A second person:** not needed. No check of this phase puts your E-stop hand anywhere else
  than at the E-stop while the robot is changed.
- **The day may end:** after this phase, with the arm disabled and the dashboard closed by its
  window.
- **Drag mode started at the robot** (not from the dashboard, which has no drag mode before Phase
  4) is ended at the robot or with the physical E-stop. The dashboard's Stop does not end it: in
  this phase Stop sends no `StopDrag()`. Nobody turns drag mode on at the robot in this phase; if
  it comes on, and Stop sent `ResetRobot()` or `DisableRobot()` to the arm in drag mode, write down
  what the controller answered and what the arm did (row B65 of "Questions only this robot can answer").

### Commands the robot receives in this phase

Nothing else is sent. If you see another command in the Log panel, stop and report it.

| Command | When |
|---|---|
| `EnableRobot(1.300000,0.000000,0.000000,60.000000)` | every time you press Enable (the payload from `config.yaml`) |
| `Continue()` | only if the robot reports its command queue as not running: after Enable, or when Clear Stop is pressed (so a `Continue()` after Clear Stop is normal). Never between a Stop and the Clear Stop that follows it |
| `DisableRobot()` | Disable (you pressing it); closing the server window, Ctrl+C or a termination of the server while the arm is enabled; the idle timeout |
| `ClearError()` and `GetErrorID()` | Clear Errors |
| `PowerOn()` | Power On, only in check 11 and only if the arm is powered off |
| `ResetRobot()`, then `DisableRobot()` | only if Stop finds the arm not at rest and it keeps moving. The arm is at rest in every check, so Stop sends neither. A `DisableRobot()` after you press Disable is the Disable row above |
| the read-only queries of Phase 1 | all the time |

The speed slider, Take Over and Stop on a still arm send nothing of their own to the robot. Clear
Stop sends nothing except the `Continue()` named above, and only when the queue is not running.
With `reserve_stop_connection: true` (Prepare step 5) the dashboard holds a second connection to
the robot, which carries only the read-only queries and the Stop sequence's commands of the table
above; it adds no command of its own.

### Prepare

1. Close the dashboard if it is running. Update to the tested version, as in Phase 1, Prepare
   step 1: `scripts\update.bat --to COMMIT` with the commit id on the summary sheet. It ends with
   `Setup finished.`
2. Check the installation and the version as in Phase 1, Prepare step 2:
   `scripts\doctor.bat --no-robot` shows no `[FAIL]`, and the commit in its line `D03 Version` is
   the tested version.
3. Check what is unlocked: `scripts\phase.bat status` must show Phase 1 passed on `cr3`.
4. Check the payload, and settle the gripper's mass before the first Enable. The dashboard sends
   the payload of `config.yaml` (`robots[].payload`: `mass_kg` and `center_mm`; by default 1.3 kg
   at (0, 0, 60) mm) with every Enable from this phase on. That is the weight and centre of
   whatever is mounted on the arm's flange. If your tool is different, correct `robots[].payload`
   in `config.yaml` now (see `docs/setup-guide.md`, section 4), before the first Enable. With the
   gripper mounted, its mass is the one the owner settled before the first day: `PLAN.md` says
   1.3 kg and the maker's manual for the AG-145 says 1.2 kg, which is right is not decided by this
   document, and you do not pick one yourself. If the owner has not settled it, do not start this
   phase. It is settled here and not in Phase 4 because the motion calibration of Phase 3 is made
   with this payload: a mass changed later costs a new characterisation run (Phase 4, Prepare
   step 5). Write the mass, the centre and who settled the mass on the summary sheet.
5. **The reserved Stop connection.** If the Phase 0 preflight reported `multi.dashboard.both_work`
   ("The robot serves two dashboard connections at once.", its check C10), set
   `reserve_stop_connection: true` under the robot in `config.yaml`; otherwise leave it `false`
   (`docs/setup-guide.md`, section 4, step 6). Set it now, so that every Stop of Phases 2 and 3 is
   tested with the setting the robot will keep in Phase 4, where the gripper and drag mode make it
   matter. It is read when the dashboard starts. Write the value on the summary sheet.
6. Clear the arm's reach: nothing in it, nobody close to it. Know where the physical E-stop is and
   that you can press it without leaving your place at the PC.
7. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
   development mode, and close DobotStudio Pro completely.
8. Make sure the laptop is not connected to the robot.
9. Have a sheet of paper or a text file ready. You will write down results marked **Write down**.

### Run

1. Double-click `scripts\start.bat`. Wait for `Dashboard: http://localhost:8000`.
2. Open that address. In the Log panel leave **Hide exchanges** off (it reads "shown") and the
   filter on **All**, for the whole phase. Only then does the Log list the commands sent to the
   robot with their replies; several checks pass on a command being absent, which means nothing
   if the Log is hiding commands. (A read-only query that is repeated and gets the same answer
   as before is listed once, not every time. A command's line is written when its reply
   arrives, so it can appear a moment after the thing you did next.)
3. Work through the checks below in order and tick each one off.
4. After any check that did not go as described: if the arm is enabled, press Disable once, then
   press **Save diagnostics** in the Diagnostics panel. Do not continue.
5. At the end, press **Save diagnostics** once more. **Upload each zip, and the recording of
   check 10, by hand.**

### Checks

Each check says what to do, what you must see, and what to do if you do not. A step marked
**Robot changes** sends a command to the robot. Before you do it, put your hand near the physical
E-stop.

#### 1. The controls appear (read-only)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop if you have to
press Disable (under "If not"); second person: not needed; who is inside the arm's reach: nobody.

- **Do:** open the page. Look at the top bar and the Control panel.
- **You must see:** the robot state "disabled" with the sentence "The arm is disabled; its brakes
  are on." The top bar says "You have control". For a moment after the page loads (the tab sends five
  messages 50 ms apart to synchronise its clock, so normally well under a second, longer if the
  page is busy) it reads "Control is being set up for this tab." instead; wait for "You have
  control" before you go on. The Stop button is in the Stop region (the first time you see it on
this robot: in Phase 1 the region had only the text "Monitoring only. ..."). Power On,
  Enable, Disable, Clear Errors and the speed slider are shown. Nothing is red.
- **If not:** if the controls are missing, or are greyed out with a message saying the function is
  locked until the previous phase has passed, or the Stop region still shows "Monitoring only. ..."
  instead of the Stop button, Phase 1 is not marked on this robot. Close the
  dashboard and run `scripts\phase.bat status`. If the state is "enabled, but not by this dashboard
  session", someone enabled the arm earlier: press Disable (it is a Robot changes step), then
  carry on. Any other state: save diagnostics and stop.

#### 2. Save diagnostics with the arm disabled (read-only)

- **Do:** with the arm disabled, press **Save diagnostics**. Write the file name down as "disabled".
- **You must see:** the full path of a zip in `data\diagnostics`.
- **If not:** see check 7 of Phase 1.

#### 3. Enable

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes.** Hand near the E-stop. Keep clear of the arm.
- **Do:** press **Enable**. A dialog appears. Read it: it must name the payload, "1.3 kg at (0, 0,
  60) mm" unless you changed it, and it tells you to keep clear and to keep the E-stop within reach.
  Press the confirm button within 30 seconds.
- **You must see:** the Control panel shows "Enabling" with a bar that fills towards 10 seconds, then
  the result succeeded. The top bar changes from "disabled" to the enabled state, and its sentence
  reads "Ready." The arm does not move. The Status panel shows the arm enabled.
- **Write down:** (a) whether the reported payload in the Payload section equals the configured one
  (the values of Prepare step 4), and whether a warning about a payload mismatch appeared in the
  Log; (b) whether `Continue()` appears in the Log after `EnableRobot(...)`; (c) how long the
  robot took to confirm the Enable: if you can open the zip of check 4, in
  `robots\cr3\operations.jsonl` the line whose `kind` is `enable`, `end_ns` minus `start_ns`
  divided by 1,000,000 (milliseconds). The reviewer reads it if you cannot.
- **If not:** the result shows a failure in words.
  - "the robot did not confirm in time": wait for the end of the bar, do not press Enable again,
    save diagnostics.
  - "the robot rejected the command" or "the robot has an alarm": do not press Enable again, read
    the alarm list, save diagnostics.
  - "the confirmation is no longer valid": the dialog was open too long, or the arm moved, or
    another tab acted. Press Enable again once.
  - Anything else: save diagnostics and stop. The dashboard never repeats a failed Enable by itself.

#### 4. Save diagnostics with the arm enabled (read-only)

- **Do:** with the arm enabled and "Ready.", press **Save diagnostics**. Write the file name down as
  "enabled".
- **You must see:** a zip path. The zip holds `robots\cr3\status_bytes.jsonl`. Its lines hold the
  time, the robot mode, the enable flag and the status bytes. It keeps the last 20 changes of the
  enable flag. The review compares the bytes seen disabled with those seen enabled.
- **If not:** save diagnostics again. If `status_bytes.jsonl` is missing, report it.

#### 5. The "Dashboard move speed" slider (changes nothing on the robot)

- **Do:** note the value the slider starts at. Drag it to about 50 % and let go, then to 5 %, then
  to 100 %, then back to 25 %.
- **You must see:** it starts at 25 %. The readout shows two speeds that follow the slider (at 25 %
  with the default limits: 4.5 deg/s and 62.5 mm/s). No new command appears in the Log. The
  "Robot speed ratio" in the top bar does not change.
- **If not:** a new command in the Log, or a changed ratio in the top bar, is a failure: save
  diagnostics and stop.

#### 6. Stop and Clear Stop

- The arm is enabled and at rest. Stop on a still arm sends no command to the robot: it only sets
  the Stop in the dashboard.
- **Do:** press the **Stop** button once. Watch the Stop region and the top bar. Then press **Clear
  Stop**.
- **You must see:** within a second the top bar shows the Stopped state and its sentence "Stopped.
  Press Clear Stop to allow motion again." The Stop status reads "The arm is at rest". Clear Stop
  becomes available. While stopped the dashboard also offers Enable and Disable; Clear Stop is the
  normal way on. After you press it the sentence returns to "Ready." and the arm is still
  enabled. No full-screen message appeared.
- **If not:**
  - A full-screen message "Press the emergency stop button" means the arm is not at rest. Press the
    **physical E-stop**. Save diagnostics afterwards.
  - "The server did not confirm Stop. Use the emergency stop button." means the server did not
    answer within one second. Treat Stop as not working. Save diagnostics, stop the check.
  - Clear Stop stays unavailable for more than a few seconds: save diagnostics and stop.

#### 7. Take Over between two tabs

- This sends nothing to the robot while the arm is at rest, except that Clear Stop may send
  `Continue()` as the command list says.
- **Do:** in the same browser open a new tab and type `http://localhost:8000` (do not duplicate the
  first tab). Then:
  1. Look at the new tab (tab 2).
  2. Press **Stop** in tab 2. Press **Clear Stop** in tab 1.
  3. Press **Take Over** in tab 2.
  4. Close tab 2 (the one that now holds control). Watch tab 1.
  5. In tab 1 press **Take control**.
- **You must see:** (1) tab 2 says "Controlled by tab-" and four characters, and its controls are
  disabled with the hint "Another tab has control". (2) Stop in tab 2 works. Both tabs show Stopped;
  Clear Stop works from tab 1 only. (3) within 3 seconds tab 2 shows "You have control" and tab 1's
  controls are disabled and say "Controlled by ...". (4) within about 6 seconds tab 1 shows "Nobody
  has control". (5) tab 1 shows "You have control".
- **If not:** if the arm moves, press the physical E-stop; do not wait for any message first. If
  Take Over fails with "the arm did not stop for the take-over", the dashboard also set Stop. If
  the arm is still and only the message says so (the noise of the joint readings at rest, row B46
  of "Questions only this robot can answer", can make a still arm look moving to the dashboard),
  keep your hand at the E-stop, and press it if the full-screen "Press the emergency stop button"
  message appears. Save diagnostics.
  If the Stop button in the tab without control does not work, that is a failure: save diagnostics
  and stop.

#### 8. Disable

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes.** Hand near the E-stop.
- **Do:** read the tool's Z in the Status panel and write it down. Press **Disable** once. There is
  no dialog. When the top bar reads "disabled", read the tool's Z again.
- **You must see:** "Disabling", then the result succeeded within 5 seconds, and the top bar shows
  "disabled" ("The arm is disabled; its brakes are on."). The robot connection may drop for a moment
  and come back by itself. That is not a fault.
- **Write down:** whether the Log shows the connection to the robot closing right after
  `DisableRobot()` (an outcome of "closed" with no reply), or a normal reply; and the tool's Z
  before and after Disable (the arm drops a little when its brakes engage).
- **If not:** do not press Disable more than once more. If the arm stays enabled, leave it as it is,
  keep clear of it, save diagnostics, and report. It can be disabled in DobotStudio Pro or by the
  E-stop.

#### 9. Stop pressed while an Enable is pending

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

This checks that Stop ends a pending operation and that nothing further is sent to the robot.

- **Robot changes.** Hand near the E-stop. The arm is disabled. In the Log, **Hide exchanges** is
  off and the filter is on **All** (see "Run", step 2).
- **Do:** press **Enable**, press the confirm button, and at once press **Stop**, while the Control
  panel still shows "Enabling". Look at the operation result, then **read the Log before you press
  Clear Stop**, then press **Clear Stop**.
- **You must see:** the operation ends at once with the result "Stop was pressed" (code `stopped`; not "the robot did not
  confirm in time" ten seconds later). In the Log, between pressing Stop and pressing Clear Stop,
  there is **no `Continue()`, no `ResetRobot()` and no `DisableRobot()`**, and no other command
  except the read-only queries of Phase 1 (the arm is at rest, so Stop sends nothing of its own).
  One `EnableRobot(...)` line may appear just below the Stop line: it was sent before you
  pressed Stop, and its line is written when the robot's reply arrives. `EnableRobot(...)` may already have been sent before you pressed Stop. After you press
  Clear Stop a `Continue()` may appear: that is normal. After Clear Stop the arm is either "disabled" or "enabled, but not by this
  dashboard session. Press Enable before moving it." It must not read "Ready."
- **Write down:** which of the two states you saw; and if a `ResetRobot()` came after Stop, how
  long after the press (the arm may still have been settling after its brakes released: row B62
  of "Questions only this robot can answer"; the reviewer reads the settling from the diagnostics
  files).
- **If you pressed Stop too late** (the Enable already succeeded and showed "Ready."), press
  Disable and try again. Try up to three times. If you cannot get Stop in time, write that down; do
  not tick the check.
- **If not:** "Ready." after Stop, a result other than "Stop was pressed", or any `Continue()`, `ResetRobot()` or `DisableRobot()` between Stop and Clear Stop,
  is a failure: press Disable, save diagnostics, stop.
- **Afterwards:** if the state is "enabled, but not by this dashboard session", press Disable.
  Finish with the arm disabled.

#### 10. Reported joint speeds read zero while the arm is still

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and both at the
keyboard only for the speed check after Disable; second person: not needed; who is inside the arm's
reach: nobody.

Phase 2 never moves the arm. This check only confirms that, with the arm still, the speeds the
robot reports are close to zero and the dashboard shows the arm at rest. (The dashboard treats the
arm as at rest only when the reported joint speeds are all below 0.5 deg/s **and** no joint angle
has changed by more than 0.05 deg in the last 200 ms.) The comparison of reported speed against the
measured change in angle on a moving arm is not done here: see the note at the end of this section.

- **Robot changes.** Hand near the E-stop. The arm is disabled.
- **Do**, in this order. The recording covers only the time the arm is enabled and still, so the
  small settling of the joints when the brakes release or engage is not in it.
  1. Press **Enable** and confirm. Wait for "Ready.", then 5 seconds more.
  2. In the Record panel type the label `speed-check` and press **Start**.
  3. Leave the arm alone for 20 seconds. During that time press the dashboard's **Stop** button
     once, see the Stop status read "The arm is at rest", then press **Clear Stop**. ("Ready." only
     means enabled and idle; the page shows that the arm is at rest only while Stop is set.)
  4. Press **Stop** in the Record panel (the recording's Stop, not the dashboard's Stop button)
     and copy the file's path.
  5. Press **Disable**.

  Then, in a Command Prompt in the `cr3-dashboard` folder, run the speed check on the recording:

  ```
  scripts\check_speeds.bat still data\recordings\NAME.csv
  ```

  It reads the recording and nothing else. It prints the number of rows, then one line for each
  joint with the largest speed the robot reported ("reported up to") and the largest speed worked
  out from how the reported angle changed ("measured up to"), and ends with `Result: PASS` or
  `Result: FAIL`.

- **You must see:** about 125 rows per second, "dropped" 0, "The arm is at rest" shown while Stop
  was latched, all six lines of the speed check ending in `ok` ("reported up to" and "measured up
  to" both at most 0.25 deg/s), and `Result: PASS`.
- **Write down:** the largest "reported up to" value over the six lines, and the largest
  "measured up to" value. With the arm still, "measured up to" directly measures the rule that no
  joint changes by more than 0.05 deg in 200 ms (0.25 deg/s).
- **If not:** `Result: FAIL` (a line ending in `NOT STILL`: a value above 0.25 deg/s with the arm
  still), or the arm not shown at rest, is a failure. If the tool refuses the file, read its one
  line and run it on the right file. Write down the joint and the value, keep the recording, save diagnostics and upload both.
  Do not mark Phase 2 as passed: the at-rest rule that Clear Stop, Take Over and shutdown depend on
  is then in doubt.

#### 11. The physical E-stop and recovery from the dashboard alone

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, which it presses
and later releases; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Press Enable and confirm so the arm is enabled and "Ready.". Keep clear of the
  arm.
- **Do:**
  1. Press the **physical E-stop**. The dashboard sends nothing when you do this.
  2. While the E-stop is still pressed, press **Clear Errors**.
  3. Release the physical E-stop as its label shows.
  4. Press **Clear Errors**. Then, hand near the E-stop, press **Power On** and wait. Then press
     **Enable** and confirm.
- **You must see:** (1) the top bar shows the error state and the alarm list names an alarm. There is
  no banner saying that something other than this dashboard changed the robot. (2) the Clear Errors
  result is a failure "the robot has an alarm". (4) Clear Errors succeeds and the top bar says "The
  arm is powered off."; Power On shows "Powering on" and after about 10 seconds the state is "disabled"
  ("The arm is starting up. This takes about 10 seconds." in between); Enable ends at "Ready." No other
  program was used.
- **Write down:** how long Power On took, and the alarm text shown in step 1.
- **If not:**
  - The banner "Something other than this dashboard changed the robot" appears: press
    **Acknowledge**, then carry on from step 3, and mark the check as failed.
  - Clear Errors fails after release with an alarm still listed: read the cause, save diagnostics,
    stop. Do not use DobotStudio Pro: if it is needed, the check has failed ("recovered from the
    dashboard alone").
  - Enable fails again after Clear Errors and Power On: the dashboard does not retry. Save
    diagnostics and stop.

Leave the arm enabled and "Ready." for check 12.

#### 12. The PC stays awake while the arm is enabled (Windows)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for Disable and
Enable, and both at the keyboard only while you type `powercfg /requests` (nothing is sent to the
robot then); second person: not needed; who is inside the arm's reach: nobody.

- **Do:** open a Command Prompt **as administrator** and run `powercfg /requests`. Look under
  `SYSTEM:` for a `python.exe` entry. Now, **Robot changes**, hand near the E-stop: press Disable, wait for "disabled", and run it
  again. Then, **Robot changes**, hand near the E-stop: press Enable and confirm so the arm is
  enabled for check 13.
- **You must see:** a `python.exe` entry under `SYSTEM:` while the arm is enabled, and none from the
  dashboard while it is disabled (and no recording or self-test is running).
- **If not:** if you cannot open an administrator prompt, write "not checked" and say so when you
  upload; the reviewer decides. If the entry is missing while enabled, or still there when disabled,
  save diagnostics.

#### 13. Closing the server window disables the arm

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop while the server
window closes and until the dashboard has started again; second person: not needed; who is inside
the arm's reach: nobody.

- **Robot changes.** The arm is enabled and "Ready.". Hand near the E-stop.
- **Do:** close the console window of `start.bat` with its X button. Wait 10 seconds. Double-click
  `scripts\start.bat` again and open the page.
- **You must see:** the window closes by itself within about 5 seconds, and the restarted dashboard
  shows "disabled".
- **If not:** if it shows "enabled, but not by this dashboard session", the arm was not disabled.
  Press Disable, save diagnostics, mark the check as failed.

#### 14. Ctrl+C disables the arm

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
presses Ctrl+C at the keyboard; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Press Enable and confirm. Hand near the E-stop.
- **Do:** click in the console window and press **Ctrl+C**. If Windows asks "Terminate batch job
  (Y/N)?" press Y. Start the dashboard again.
- **You must see:** the window says it is shutting down, and ends, possibly with `Exit code 130.`,
  which is normal. The restarted dashboard shows "disabled".
- **If not:** as in check 13.

#### 15. The idle timeout disables the arm

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop from Enable until
the dashboard has disabled the arm, and both at the keyboard only while the dashboard is closed and
you change `config.yaml`; second person: not needed; who is inside the arm's reach: nobody.

- **Do:** close the dashboard (check 14 started it again; the arm is disabled). With the dashboard
  closed, in `config.yaml` set `idle_disable_s: 60` (the smallest value)
  under `server:` and write down the value that was there. Start the dashboard. **Robot changes:**
  press Enable and confirm. Close the **browser tab** only. Do not touch the console window. Wait 2
  minutes. Open `http://localhost:8000` again.
- **You must see:** "disabled", and a notice in the Log that no browser had been connected and the
  arm was disabled.
- **If not:** if the arm is still enabled after 2 minutes with the tab closed, press Disable, save
  diagnostics, mark the check as failed.
- **Afterwards:** close the dashboard and put the old `idle_disable_s` value back.

#### 16. A killed server leaves the arm enabled, and Enable is needed again

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
types the commands at the keyboard; second person: not needed; who is inside the arm's reach:
nobody.

- **Robot changes.** Start the dashboard, press Enable and confirm. Hand near the E-stop.
- **Do:** open a second Command Prompt in the `cr3-dashboard` folder. Run `type data\state\server.json`
  and read the number after `"pid"`. Run `taskkill /F /PID` followed by that number. In the browser,
  reload the page when it says the server was restarted.
- **You must see:** the `start.bat` window says "The dashboard server stopped unexpectedly (exit
  code ...). Restarting (1 of 5)." and the dashboard comes back. The arm is **still enabled** (a
  killed server cannot disable it: this is a known limit). The dashboard says "The arm is enabled,
  but not by this dashboard session. Press Enable before moving it." It does **not** say "Ready."
  Press Enable and confirm: it reaches "Ready." Press Disable.
- **If not:** if it says "Ready." without you pressing Enable, press Disable, save diagnostics, mark
  the check as failed and stop.

#### 17. Logging off and shutting down Windows

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop when you press
Disable before you log off or shut down; second person: not needed; who is inside the arm's reach:
nobody.

Do not test this. **Always press Disable in the dashboard, and wait for "disabled", before you log
off or shut Windows down.** Windows may end the server without giving it time to disable the arm.
Only Ctrl+C, closing the window and a normal termination of the server are relied on to disable the
arm. A killed server, a crash or a power cut leave the arm as it was.

### The results sheet

Hand over this table, filled in, with the zips and the recording. One row for each "Write down";
"Result" is pass, fail or not done (with why).

| Check | What is written | Unit | Pass mark | Value | Result | File |
|---|---|---|---|---|---|---|
| Prepare 4 | the mass and the centre in `config.yaml`, and who settled the mass | kg, mm | the owner's value | | | |
| Prepare 5 | `reserve_stop_connection`, and the C10 line of Phase 0 it follows from | — | `true` if and only if `multi.dashboard.both_work` | | | |
| 2 | the name of the zip "disabled" | — | written | | | zip |
| 3 | (a) whether the payload shown equals Prepare step 4, and any payload warning in the Log | — | equal; no warning | | | |
| 3 | (b) whether `Continue()` appeared in the Log after `EnableRobot(...)` | — | either; it is a record | | | |
| 3 | (c) how long the robot took to confirm the Enable (`operations.jsonl`) | ms | under 10 s | | | zip of check 4 |
| 4 | the name of the zip "enabled" | — | `status_bytes.jsonl` in it | | | zip |
| 8 | whether the connection closed right after `DisableRobot()`, or a normal reply | — | either; it is a record | | | |
| 8 | the tool's Z before and after Disable | mm | none: it is a record | | | |
| 9 | which state after Clear Stop: "disabled", or enabled but not by this session; a `ResetRobot()` after Stop and its time, if one came | — | not "Ready." | | | |
| 10 | the largest "reported up to" and the largest "measured up to" of the six lines | deg/s | each at most 0.25; `Result: PASS` | | | the recording |
| 11 | how long Power On took, and the alarm text of step 1 | s | recovered from the dashboard alone | | | |
| 12 | a `python.exe` entry under `SYSTEM:` enabled, none disabled (or "not checked") | — | as stated | | | |
| 13 | whether the restarted dashboard showed "disabled" | — | "disabled" | | | |
| 14 | whether the restarted dashboard showed "disabled" | — | "disabled" | | | |
| 15 | the `idle_disable_s` value that was there and is put back; whether the arm was disabled | s | "disabled" and the notice | | | |
| 16 | whether the arm was still enabled after the kill and needed Enable again | — | not "Ready." without Enable | | | |

### Marking Phase 2 as passed

Only when every check above is done, none was marked failed, the zips and the recording have been
uploaded and their results have been reviewed:

```
scripts\phase.bat pass 2 --robot cr3
```

This runs `python -m backend.tools.phase pass 2 --robot cr3`. The dashboard must be closed first and
the command must be typed at the PC. Type the confirmation exactly as the tool shows it. Marking
Phase 2 as passed unlocks the jog and step capabilities on the robot the next time the dashboard
is started. The tested version has them: from then on the dashboard can move this arm.

> **Note for Phase 3.** The comparison of the joint speeds the robot reports against the measured
> change in joint angle on a **moving** arm is the first check of Phase 3, at the lowest speed.
> Phase 3 does not pass without it. (It is check 3 of the Phase 3 section below.)


## Phase 3: jog and Cartesian steps (the arm moves)

Run this only after Phase 2 has passed on this robot and you have marked it
(`scripts\phase.bat pass 2 --robot cr3`). **This is the first phase in which the dashboard moves
the arm.** You can hold a button to turn one joint, and click a button to move the tool by a small
step. **The physical emergency stop is the safety device.** The dashboard's Stop, its joint limits,
its speed caps and every other check in the software are conveniences and are not safety
functions; they do not replace the E-stop. Daily use is in `docs/operator-guide.md` (sections 15
to 19), every message in `docs/troubleshooting.md` (section 9).

You need the go-ahead of the person leading the test, for exactly the commands listed next, and a
separate go-ahead, asked for each one when you reach it, for checks 7 and 8 (the speed comparison
and the time to "Ready." for every joint), check 17 (the server process suspended during a jog),
check 18 (the physical E-stop pressed during a jog), check 22 (the characterisation run), which
moves the arm at the dashboard's full speed, and check 25 (a step beyond reach). Checks 17 and 18
are placed after the basic jog checks on purpose: do not do them earlier.

- **Before this phase starts:** Phase 2's results have been reviewed and `phase pass 2` typed; the
  payload and `reserve_stop_connection` are those of Phase 2, Prepare steps 4 and 5; the reach
  has been measured ("Before the first day", row 3); a metal ruler or a tape measure is at hand.
- **How long:** 5 to 6 hours (an estimate), not counting the review that check 23 waits for.
- **A second person:** for check 12 (at the keyboard, to press the page's Stop with the Space key
  while you hold a jog; with a touchscreen, at the physical E-stop instead). Without one, check 12
  is "not done" and the reviewer decides. No other check of this phase needs one.
- **The day may end:** after check 21, or after check 25. Never between part A and part B of
  "Before the first motion", and never during check 22. If the day ends after check 21, the next
  day begins with Prepare step 2 (the version: if a correction has made a new tested version since
  the day before, step 1 first, and the person leading the test says which checks are done
  again), then step 4.1 (the limits read again in DobotStudio Pro and compared with your sheet,
  and the TCP/IP mode written down), then step 8, then "Run", then check 22.

### Rules for the whole phase

- **Your hands.** One hand on the mouse, the other on or at the physical E-stop. For every check
  that moves the arm, both are in place before you press anything. Use a mouse. Keys never move
  the arm.
- **Drag mode started at the robot** (not from the dashboard, which has no drag mode before Phase
  4) is ended at the robot or with the physical E-stop. The dashboard's Stop does not end it: in
  this phase Stop sends no `StopDrag()`. Nobody turns drag mode on at the robot in this phase; if
  it comes on, and Stop sent `ResetRobot()` or `DisableRobot()` to the arm in drag mode, write down
  what the controller answered and what the arm did (row B65 of "Questions only this robot can answer").
- **Releasing the mouse button stops a jog.** The motion ends the moment the button is let go, and
  the dashboard also ends it if the pointer leaves the window, the window loses focus or the page
  stalls (check 9). If a jog button seems stuck, let go of it first.
- **The lowest speed.** Unless a check says otherwise, set **Dashboard move speed** to its lowest,
  5 %, before the first press of the day, and look at the readout under the slider (for example
  "5 %: joints up to 0.9 deg/s, tool up to 12.5 mm/s"). The slider goes back to 25 % every time
  the dashboard starts, so set it again after every start. The setting is read once when a motion
  begins; moving the slider during a motion changes nothing until the next one.
- **Nobody near the arm.** Clear the arm's whole reach before you start (below). Only you are at
  the PC (and, for check 12, the second person). Everyone else stays outside the arm's reach and
  knows when the arm is about to move.
- **If the arm does anything you did not expect** (it moves the wrong way, keeps moving after you
  let go, moves when nothing is held, makes a noise you do not know, or the page says something
  you do not understand), do the following, never anything else first:
  1. Let go of the mouse button. That is the quickest thing your hand can do.
  2. If the arm is not at rest at once, or you have any doubt: press the **physical E-stop**. Do
     not try the dashboard's Stop first when you are in doubt; it is the slower of the two.
  3. The dashboard's **Stop** button is the next thing to press when the arm is stopped and you
     want the dashboard to refuse motion (it sets the Stop; it does not make the arm safe).
  4. Do not continue with the checks and do not press the button again.
  5. Save diagnostics (the Diagnostics panel), write down what happened and what the page showed,
     and tell the person leading the test. If the arm is enabled, disable it first, if you can do
     that without going near the arm.

  Every check below ends with "If the arm does anything else", which means this list.

### Commands the robot receives in this phase

Nothing else is sent. If you see another command in the Log panel, stop and report it.

| Command | When |
|---|---|
| everything in the Phase 2 table (`EnableRobot(...)`, `Continue()`, `DisableRobot()`, `ClearError()`, `GetErrorID()`, `PowerOn()`, `ResetRobot()`) | as in Phase 2. `ResetRobot()` is sent by the dashboard in two cases only: Stop finds the arm still moving when the planned-stop time has passed (1.5 seconds until the calibration of check 23 is applied, 1.0 to 2.5 seconds after; the E-stop instruction then comes 3.5 to 5.0 seconds after the press), or the dashboard itself ends a motion because of a fault (the Log then names the fault), and then at once. `DisableRobot()` follows only if the arm still does not come to rest. Checks 17 and 18 provoke the second case on purpose, and in those two checks the `ResetRobot()` is expected. In every other check below, either one in the Log is a failure, except the `DisableRobot()` that follows your own press of Disable |
| `ResetRobot()`, once per run of the `reset_check` tool | only in "Before the first motion" below, typed by you at the Command Prompt, with the dashboard closed. It is not in the dashboard's Log |
| `ServoJ(j1,j2,j3,j4,j5,j6,t=0.100,lookahead_time=50.0,gain=500.0)`, six angles in degrees, on port 30003 | about every 30 ms while a jog or a step runs, and while the arm settles after it. **The Log never shows it** (individual sends are not logged), so an empty Log says nothing about whether the arm is being driven |
| `PositiveSolution(...)` and `InverseSolution(...)` | only when you click a Cartesian step: the dashboard asks the robot's own kinematics where each point of the planned step is. Several of each per step. Never for a joint jog. If the robot answers an `InverseSolution` for an unreachable pose with an alarm, see check 25 |
| the read-only queries of Phase 1 | all the time |

The dashboard never sends the robot's own jog or move commands (`MovJ`, `MovL`, `RelMov...`,
`MoveJog`, `StartDrag` and the like), never `SpeedFactor`, and never anything to port 30003 except
`ServoJ`. The dashboard's two speeds, "Dashboard move speed" and the controller's "Robot speed
ratio" (top bar), are separate: the robot ignores its own speed ratio for `ServoJ`, and the
dashboard's slider sends nothing to the robot. Whether the robot replies to `ServoJ` is one of the
things this phase records (`servoj_replies` in the diagnostics): either is acceptable.

### Prepare

1. Close the dashboard if it is running. Update to the tested version, as in Phase 1, Prepare
   step 1: `scripts\update.bat --to COMMIT` with the commit id on the summary sheet. It ends with
   `Setup finished.`
2. Check the installation and the version as in Phase 1, Prepare step 2:
   `scripts\doctor.bat --no-robot` shows no `[FAIL]`, and the commit in its line `D03 Version` is
   the tested version.
3. Check what is unlocked: `scripts\phase.bat status` must show Phase 2 passed on `cr3`.
4. **The six joint limits.** The dashboard moves nothing until it knows the controller's own
   limits for every joint, and it stops 3 degrees inside each of them.
   1. Power the robot on if it is off, and connect DobotStudio Pro. Before you change anything
      there, write down whether the robot is still in TCP/IP secondary development mode after its
      power was cycled since the last phase (or "not cycled" if it stayed on): `PLAN.md` open
      question 1, which only this robot can answer.
      In DobotStudio Pro read the lower and upper limit of J1 to J6 again, today. (You noted them
      in Phase 0; use today's values.) Write all twelve numbers on your sheet and read each back
      against the screen a second time. The controller's limits can be narrower than the
      datasheet's, and a number that is wider than the controller's is the dangerous mistake.
   2. Close DobotStudio Pro, switch the robot to TCP/IP secondary development mode as in Phase 2,
      and start the dashboard (`scripts\start.bat`, as in Run, step 1). Open the panel **Jog and
      steps**, section **Joint limits**. It is shown by itself while any limit is not set;
      otherwise press **Show**. While no limits are configured every box is empty: the page
      pre-fills nothing, so you must type all twelve numbers, **Lower (deg)** and **Upper (deg)**
      for each of J1 to J6, from your sheet. Press **Save**. The page refuses a missing number, a
      lower limit that is not below the upper one, and limits outside the model's ceilings (J3
      within -155 to 155 degrees, the others within -360 to 360), and says which joint. When
      every box is acceptable the page does not save yet: it shows your twelve numbers back, one
      line for each joint ("J1: ... to ... deg"), under the text "These limits will be saved.
      Check every number against DobotStudio Pro." Read each line against your sheet. If one is
      wrong, press **Back**, correct it and press **Save** again. If all are right, press
      **Confirm and save**. Saving needs control of the robot and sends nothing to it. The page
      then says "Saved. Takes effect when the dashboard is restarted." Instead of the panel you
      can close the dashboard and write the six pairs into `joint_limits_deg` in `config.yaml`
      (`[[lower, upper], [lower, upper], ...]`, J1 first). The configuration is refused if the
      range of a pair, after the 3-degree margin on each side, would be empty.
   3. **Restart.** The values are read only when the dashboard starts. Disable the arm if it is
      enabled and wait for "disabled", close the console window, and start the dashboard again.
   4. **Check that they took effect** (check 1): the rows of the Status panel no longer say "limits
      not set", **Show** in the Joint limits section lists your twelve numbers, and the jog panel
      no longer says "The joint limits are not configured; set joint_limits_deg in config.yaml."
      (or "Joint limits are not configured. Enter them below and restart the dashboard.").
5. **The reach of the tool.** In `config.yaml`, under `robots:` then `end_effector:`, `reach_mm` is
   the distance from the centre of the flange to the farthest point of whatever is mounted on the
   arm, in millimetres (0 to 500, default 200). It is an estimate, like the payload's 60 mm. The
   dashboard uses it only to work out how fast the tip of the tool may move when a joint turns: a
   longer tool means slower joint jogs at the same slider setting. Measure your tool; if it is
   longer than 200 mm, write the larger number. A value that is too small lets the tool tip move
   faster than intended. It is read when the dashboard starts. The jog panel shows the value in
   use, in the line under "Hold a button to move a joint. The motion stops when you let go.":
   "Tool reach in use: 200 mm." (your number instead of 200), and next to it "Motion
   calibration: provisional." or "Motion calibration: applied." (provisional means the assumed
   values of check 22 are in use). Compare the reach on that line with the number you wrote in
   `config.yaml` (check 1 asks for this). If the page says "unknown", it has no state from the
   robot yet: wait, then read the line again.
6. **Check the payload**, as in Phase 2, Prepare step 4. The reach and the payload describe the
   same tool; correct both before the first Enable. Check also that `reserve_stop_connection` is
   the value Phase 2, Prepare step 5 set (the summary sheet).
7. **Clear the arm's whole reach:** the table, the space above and behind the arm, and every
   direction in which a joint can swing, with the tool attached. Nothing loose, no cable that can
   catch, nobody close to the arm, nobody leaning into its reach. Know where the physical E-stop
   is and that your free hand can press it without you leaving your place at the PC.
8. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
   development mode, and close DobotStudio Pro completely. Make sure the laptop is not connected to
   the robot.
9. Have a sheet of paper or a text file ready. You will write down results marked **Write down**.
   For check 20 have a metal ruler or a tape measure.

### Before the first motion: what `ResetRobot()` does on this robot

Whenever the dashboard ends a motion because of a fault, it sends the robot `ResetRobot()` at once,
so that the controller forgets the target it was following. This robot has never received that
command from the dashboard. Send it twice on purpose now, with the arm at rest, before anything
moves: once with the arm disabled, then once with the arm enabled. The tool sends that one command
and nothing else, and only after you type a confirmation.

**A. With the arm disabled**

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
types at the keyboard; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Close the dashboard if it is running (Prepare step 4 started it; the arm is
  disabled). The dashboard is closed. The arm is disabled and at rest. Hand near the E-stop.
- **Do:** in a Command Prompt in the `cr3-dashboard` folder run
  `scripts\reset_check.bat --robot cr3`. Read what it prints. When it asks, type `cr3 reset` and
  press Enter.
- **You must see:** `[PASS]` on all five lines `R01` to `R05`: the robot answered without an error
  (R01), no joint moved (R02), the robot's mode did not change (R03), no alarm (R04), and the
  robot kept reporting, with no gap of more than 100 ms between its packets (R05). The last line
  is `Result: PASS`. The arm did not move and made no sound. **Write down** the name of the file
  it wrote (the line `Result file:`, under `data\reset-check\`).
- **If not:** if it refused ("Nothing was sent."), do what the message says and run it again
  (`docs/troubleshooting.md`, section 9, "`reset_check` messages", lists each message). If any
  line says `[FAIL]` or `[WARN]`: do not run part B, do not start Phase 3, and report the file.

**B. With the arm enabled**

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
types at the keyboard (the arm is enabled while you type: the E-stop hand stays where it is);
second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Hand near the E-stop. Nobody near the arm.
- **Do:**
  1. Run `scripts\start.bat --no-restart` and open the dashboard. Press **Enable** and confirm.
     Wait for "Ready." Do not touch the jog panel.
  2. Open a second Command Prompt in the `cr3-dashboard` folder. Run
     `type data\state\server.json`, read the number after `"pid"`, and run `taskkill /F /PID`
     followed by that number. The first window says the server stopped unexpectedly and was not
     restarted. The arm is now **enabled with no dashboard running**, as in Phase 2, check 16.
  3. Run `scripts\reset_check.bat --robot cr3`. It must say that the arm is enabled. Type
     `cr3 reset` and press Enter.
  4. Close the first window. Then start the dashboard (`scripts\start.bat`, as in "Run", step
     1). It says "The arm is enabled, but not by this dashboard session. Press Enable before
     moving it." Press **Enable** and confirm. Wait for "Ready." Do not touch the jog panel.
  5. Now put the arm back to the state that check 1 expects. Hand near the E-stop. Press
     **Disable** and wait for "disabled". The dashboard stays running. Check 1 is read-only and
     is done with the arm disabled, so that the jog buttons are greyed out for a reason you can
     read; the first Enable of the checks is check 2.
- **You must see:** `[PASS]` on all five lines; the arm did not move, did not sag and its brakes
  did not click; after step 4 the dashboard reaches "Ready."; after step 5 it reads "The arm is
  disabled; its brakes are on." **Write down** the file's name and anything you saw or heard at
  the arm when you pressed Enter.
- **If not:** if the arm moved, sagged or was disabled by the command, or any line says `[FAIL]`
  or `[WARN]`, or Enable no longer reaches "Ready.": press the physical E-stop if the arm is not
  at rest; otherwise start the dashboard, press Disable, save diagnostics, and stop. Phase 3 does
  not continue: what the dashboard does on a fault has to be changed first.
- **If `reset_check` refuses in step 3** (it prints "Nothing was sent."): nothing reached the
  robot, but the arm is still **enabled with no dashboard running**. Do not leave it like that.
  Start the dashboard (`scripts\start.bat`, as in step 4), press **Enable** and confirm when it
  says the arm is enabled but not by this session, and then press **Disable** and wait for
  "disabled". Then read the message (`docs/troubleshooting.md`, section 9, "`reset_check`
  messages"), deal with the cause it names, and do part B again from its first step.
- **If the arm does anything else:** the list in "Rules for the whole phase".

### Run

1. Double-click `scripts\start.bat`. Wait for `Dashboard: http://localhost:8000`. If you come from
   part B above, the dashboard is already running and the arm is disabled (step 5 of part B):
   skip this step.
2. Open that address (the same tab as in part B is fine). In the Log panel leave **Hide exchanges** off (it reads "shown") and the
   filter on **All**, for the whole phase. Only then does the Log list the commands sent to the
   robot, and several checks pass on a command being absent.
3. Work through the checks below in order and tick each one off. Do not skip checks 3 and 22.
4. After any check that did not go as described: handle the arm as in "Rules for the whole phase",
   save diagnostics, and do not continue.
5. At the end, press **Save diagnostics** once more. **Upload each zip and each recording by
   hand.**

### Checks

Each check says what to do, what you must see, and what to do if you do not. A step marked
**Robot changes** sends a command to the robot, and a step marked **The arm moves** moves it. Before
you do either, put your hand near the physical E-stop.

#### 1. The panel, the limits and the locks (read-only)

- **Do:** the arm is disabled (the end of "Before the first motion", part B). Look at the Jog and
  steps panel, at the 3D view beside it, and at the Status panel. Compare the tool reach in the
  line under "Hold a button..." with `reach_mm` in `config.yaml`.
- **You must see:** the panel "Jog and steps", with the 3D view beside it and the Status panel
  below, with the sections Joint jog (twelve buttons "J1 −" to "J6 +", the text "Hold a button
  to move a joint. The motion stops when you let go.", and under it a line of the form "Tool
  reach in use: 200 mm. Motion calibration: provisional. Jog speeds below are at Dashboard move
  speed 25 %." whose reach is the number in your `config.yaml`; the calibration reads
  "provisional" until check 23 has been done),
  Cartesian steps (a Frame control with Base and Gripper, step sizes 1, 5 and 10 mm and 1 and 5 deg,
  twelve step buttons, and the text "Steps and jogging need the mouse or touch. Keys do not move
  the arm."), the line "No motion yet." and the section Joint limits. The buttons are greyed out
  with the hint "The arm was not enabled by this dashboard session. Enable it here first." The
  limits are the ones you entered (Show), and no Status row says "limits not set".
- **If not:** a reach on the page that differs from `config.yaml`: the value is read when the
  dashboard starts, so it was probably changed after the start. Write both numbers down, close
  the dashboard, start it again (disable the arm first if it is enabled) and do not go on until
  they agree. Greyed out with the message "Locked until phase 2 has passed on this robot (passed
  so far: ...)": Phase 2 is not marked on this robot; `scripts\phase.bat status`. The message "The
  joint limits are not configured; set joint_limits_deg in config.yaml." (or the hint "Joint limits
  are not configured. Enter them below and restart the dashboard.") means the limits are not in
  force: repeat Prepare step 4, including the restart. Limits that differ from your sheet: correct
  them and restart before going on. A message that the motion calibration cannot be used, or does
  not fit the speed cap: save diagnostics and stop.

#### 2. Enable, lowest speed, diagnostics "before"

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes.** Hand near the E-stop. Keep clear of the arm.
- **Do:** press **Enable** and confirm, as in Phase 2 check 3. Wait for "Ready." Drag **Dashboard
  move speed** to its lowest, 5 %, and read the readout. Then press **Save diagnostics** and write
  the name down as "before".
- **You must see:** "Ready."; the slider at 5 %; the jog buttons no longer greyed out (they are
  enabled only while the arm is "Ready." with control, no Stop set and fresh data); no new command
  in the Log after the slider.
- **If not:** as in Phase 2 check 3. The jog buttons staying greyed out show the reason under the
  buttons: "Stop is set. Clear Stop before moving the arm.", "The robot is not reporting fresh
  data.", "Another tab has control", "An operation is in progress."; deal with that reason, do
  not work around it.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 3. The first check: reported speed against measured motion

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
also works the keyboard while the arm is still; second person: not needed; who is inside the arm's
reach: nobody.

This is the first time the arm moves, at the lowest speed, and it is the check on which the rest
depends. In Phase 2 the arm never moved, so the speeds the robot reports could only be compared
with a still arm. Here you compare the joint speed the robot reports with how fast the joint angle
really changes. **Phase 3 does not pass without this check.** Do not do anything else that moves
the arm first.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Keep clear of the arm.
- **Do**, in this order:
  1. In the Record panel type the label `speed-moving` and press **Start**.
  2. Press and hold **J6 +** for about 5 seconds (count "one thousand one" to five). At the lowest
     speed the joint turns only a few degrees. Let go.
  3. Wait 3 seconds with the arm still. Press **Stop** in the Record panel (the recording's Stop,
     not the dashboard's Stop button) and copy the file's path.
  4. In a Command Prompt in the `cr3-dashboard` folder, run the speed check on the recording,
     naming the joint you held:

     ```
     scripts\check_speeds.bat moving data\recordings\NAME.csv --joint 6
     ```

     It reads the recording and nothing else. Time is the controller's own time stamp on each
     packet, not the time this PC received it (the dashboard reads the robot's packets in bursts,
     and the packets of one burst share one receive time). For every window of 0.2 seconds it
     compares the mean of the reported joint speed with the change in the reported angle divided
     by the window's length.

     It prints the row count and the length of the recording by the two clocks (they agree within
     a few percent), then one line for each joint, then `Result: PASS` or `Result: FAIL`. The line
     of the joint you named gives the largest reported speed, the largest measured speed, the
     largest difference between them, the typical ratio of reported to measured speed, in how
     many windows the reported speed had the opposite sign to the measured motion (only windows
     in which the reported speed is at least 0.15 deg/s count), and `trails by N ms` or `leads by
     N ms`: by how many milliseconds the reported speed is behind the measured motion, or ahead
     of it (a controller may smooth the speed it reports, which makes it a little late; that is
     measured, not counted as a difference). It ends in `ok` only if the typical ratio is between
     0.8 and 1.25, no window has the opposite sign, the reported speed trails or leads by at most
     200 ms, and the largest difference is at most 0.25 deg/s plus a quarter of the joint's
     largest measured speed; otherwise in `DIFFERENT` (also when it says `delay not found`, which
     is a failure), or in `DID NOT MOVE`.
     Every other joint must end in `did not move`. `MOVED` (a joint you did not hold moved) or
     `REPORTS SPEED` (a joint you did not hold did not move but reported a speed above 0.25
     deg/s) on any of them fails the check. Those limits are this guide's own; if the result is
     FAIL, do not argue with it, report it.
- **You must see:** while you held the button, J6 moved and nothing else; it stopped when you let
  go; the Status panel's J6 angle rose; the Log shows "Motion started (joint jog)." and then
  "Motion ended (released)."; "Ready." returned; the motion status read "Stopped: the button was
  released." The speed check prints `did not move` for J1 to J5, for J6 a line ending in `ok` with
  reported and measured speeds both near 0.9 deg/s and a typical ratio near 1.00, and
  `Result: PASS`.
- **Write down:** the whole output of the speed check, the delay figure of J6 on its own line,
  and whether it says `trails by` or `leads by` (the review uses it), and the file name of the
  recording.
- **If not:** `Result: FAIL` (a `DIFFERENT` line: a ratio outside 0.8 to 1.25, opposite signs, a
  delay over 200 ms or `delay not found`, or too large a difference; or a `MOVED` or `REPORTS
  SPEED` line for a joint you did not hold) means the speeds
  the robot reports cannot be trusted for a moving arm. Do not continue. Keep the recording, save
  diagnostics, upload both, and do not mark Phase 3 as passed. Anything else in the list "You must
  see" that did not happen: the same.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 4. No key starts a motion

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
at the keyboard for the keys; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Hand near the E-stop. Speed 5 %. The arm is enabled and "Ready.".
- **Do:** press the Tab key until the focus ring is on a jog button. Press Space, then Enter.
  Do the same on one of the step buttons. Click
  nowhere. Then press a few other keys (arrow keys, `+`, `-`, Escape) anywhere on the page.
- **You must see:** nothing moves and the Log shows no "Motion started" line. The step
  buttons' status still reads "No step planned yet." or what it read before. The mouse note under
  the step buttons ("Steps and jogging need the mouse or touch. Keys do not move the arm.") stays
  on screen.
- **If not:** if any key starts a motion, let go of everything, press the physical E-stop if it
  moved, save diagnostics and stop. This is a failure of the whole phase.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 5. Each joint, each direction

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

This checks which way the page's plus and minus really move the arm, before you rely on them.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Start with the joint that
  moves the least, and finish with J1.
- **Do:** for each joint, J6, J5, J4, J3, J2, J1 in that order, one at a time:
  1. Look at the 3D view and at the real arm, and note the direction in which you expect the joint
     to turn.
  2. Press and hold **Jn +** for about 5 seconds, let go, watch the real arm, the 3D view and the
     joint's angle in the Status panel.
  3. Press and hold **Jn −** for about 5 seconds, let go, and watch the same three things.
     (The joint is back near where it started.)
- **You must see**, for every joint: holding plus makes the joint's angle in the Status panel
  rise and holding minus makes it fall; the 3D picture turns the same way as the real arm; the
  real arm turns the way the picture does; only that joint moves; it stops when you let go; the
  Log shows "Motion started (joint jog)." and "Motion ended (released)." for each press.
- **Write down:** for each joint, which way the real arm turned for plus (for example "J1 plus:
  counter-clockwise seen from above"), and whether it agreed with the picture.
- **If not:** **if the arm moves the other way from the picture or from the angle readout, stop
  at once.** Do not do any further jog. Do not "get used to" it. Save diagnostics and report the
  joint. A joint that does not move at all, or the wrong joint moving, is the same. A press
  refused with "Joint N is at its limit in that direction." means the joint is within 3 degrees of
  its configured limit; jog it the other way.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 6. Releasing stops the arm, with no rebound

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:** press and hold **J3 +** (or J5 +) for 5 seconds, then let go. Watch the arm and the
  joint's angle in the Status panel for 5 seconds.
- **You must see:** the arm stops when you let go (at the lowest speed it comes to rest within a
  fraction of a second); the angle does not come back (no rebound), and does not keep creeping
  forward; "Ready." returns; the motion status reads "Stopped: the button was released."
- **Write down:** how far the joint's angle went after you let go.
- **If not:** an arm that keeps moving for more than about a second, or comes back: press the
  physical E-stop if it is moving, and follow the list.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 7. Reported speed against measured motion, for every joint

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
also works the keyboard while the arm is still; second person: not needed; who is inside the arm's
reach: nobody.

Check 3 compared the reported speed with the measured motion for J6 only. The dashboard's rule for
"the arm is at rest" reads all six reported joint speeds, so all six joints are compared here. Do
this check only after checks 1 to 6 have passed, and only with the go-ahead of the person leading
the test.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Each joint needs about 10
  degrees of room in both directions; if a press is refused with "Joint N is at its limit in that
  direction.", jog the other way first.
- **Do:** for each joint J6, J5, J4, J3, J2, J1 in that order, one recording for each joint,
  judged by the same speed check as in check 3:
  1. In the Record panel type the label `speed-jN` (for example `speed-j5`) and press **Start**.
  2. Press and hold **Jn +** for about 5 seconds, let go, and wait 3 seconds with the arm still.
  3. Press and hold **Jn −** for about 5 seconds, let go, and wait 3 seconds with the arm still.
  4. Press **Stop** in the Record panel (the recording's Stop, not the dashboard's Stop button)
     and copy the file's path.
  5. Run `scripts\check_speeds.bat moving data\recordings\NAME.csv --joint N` on that
     recording, with N the joint you held. The lines of the other five joints in that recording
     must say `did not move`; `MOVED` or `REPORTS SPEED` on any of them fails the check.

  For J6, check 3 recorded the plus direction only; record J6 again here, so that all six
  recordings are made the same way and both directions are covered.
- **You must see:** for each recording `Result: PASS`: the line of the joint you held ends in
  `ok`, with a reported and a measured speed that agree, a typical ratio between 0.8 and 1.25,
  "opposite 0" and `trails by` or `leads by` at most 200 ms (never `delay not found`); the other
  five lines end in `did not move`. J1 and J2, and a long tool, turn more
  slowly than the other joints at the same setting, so their speeds are lower than the joint
  figure in the readout under the slider; the line must still end in `ok`.
- **Write down:** the whole output of the speed check for each joint, each joint's delay figure
  and whether it says `trails by` or `leads by`, and the six recording names.
- **If not:** `Result: FAIL` with a `DIFFERENT`, `MOVED` or `REPORTS SPEED` line for any joint
  (`delay not found` is a `DIFFERENT`): do not continue. Keep all recordings, save diagnostics, upload them, and do not mark Phase 3 as
  passed. A line ending in `DID NOT MOVE` for the joint you held means the joint was too slow to measure or
  the press did not move it: write that down; the check is not done for that joint, and the
  reviewer decides. Anything else in the list "You must see" that did not happen: the same.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 8. The time from letting go to "Ready." for each joint

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Use a stopwatch, or count
  seconds aloud; whether the time is under a second or several seconds is what matters.
- **Do:** for each joint J6, J5, J4, J3, J2, J1: press and hold **Jn +** for about 3 seconds. At
  the moment you let go, start counting. Stop counting when the top bar reads "Ready." again. Do
  not press anything meanwhile. Then press and hold **Jn −** for about 3 seconds to bring the
  joint back, and let it settle.
- **You must see:** after each release the top bar returns to "Ready." by itself, and the motion
  status reads "Stopped: the button was released."; no Stop is set.
- **Write down:** for each joint, the time from letting go to "Ready.", in seconds (for example
  "J4: under 1 s" or "J1: about 3 s").
- **If not:** the top bar does not read "Ready." within 10 seconds, or Stop is set (the top bar
  reads "Stopped. Press Clear Stop to allow motion again."): write down the joint, the times, and
  the cause in the Stop status, save diagnostics, and do not go on. A slow return to "Ready." is a
  result for the reviewer; do not work around it.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 9. Every other way a jog ends

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, except for the
moment in parts 3 and 4 when it presses Alt+Tab or Ctrl+Tab at the keyboard; second person: not
needed; who is inside the arm's reach: nobody.

The page ends a jog on the first of: the button released, the pointer leaving the window, the
window losing focus, the tab being hidden, the right mouse button (the context menu), the page
being closed, the control becoming disabled or the page stalling. The page never restarts a jog by
itself.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Do each of these as a
  separate press of **J6 +** (or **J5 +**).
- **Do and you must see:**
  1. **The pointer leaves the window.** Hold the button, move the pointer out of the browser
     window and keep the mouse button down. The arm stops as the pointer leaves, and the motion
     status reads "Stopped: the button was released." Let go, move back: the arm stays still.
  2. **The right mouse button.** Hold the button with the left mouse button and press the right
     one. The arm stops. Let go.
  3. **Switching window.** Hold the button, press Alt+Tab with the other hand, and let go of the
     mouse. The arm stops at once. Come back to the browser with Alt+Tab, not with a click (a
     click could land on a jog button): nothing restarts. (This takes your
     hand off the E-stop for about a second at a speed at which the joint moves less than a
     degree. Keep the E-stop within a hand's span of the keyboard. If you cannot, write "not
     done" here; the browser tests cover it.)
  4. **Hiding the tab.** Open a second tab beforehand. Hold the button, press Ctrl+Tab, and let go
     of the mouse. The arm stops at once. Return to the first tab and press **Take control** if it
     is offered. Nothing restarts. (Same remark as in 3.) Close the second tab afterwards; check 13
     opens its own.
- **If not:** an arm that does not stop on one of these is a failure. Release, E-stop if it still
  moves, follow the list, and mark that path as failed.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 10. Closing the tab mid-jog

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, except for the
moment it presses Ctrl+W at the keyboard; second person: not needed; who is inside the arm's reach:
nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:** hold **J6 +**, and while holding it press Ctrl+W with the other hand to close the tab. (This
  takes your hand off the E-stop for a moment at a speed at which the joint moves less than a
  degree. If you cannot do it, write "not done"; the browser tests cover it.) Open `http://localhost:8000` again
  after about 6 seconds and press **Take control** if it is offered.
- **You must see:** the arm stops as soon as the tab closes, and does not move again. The new tab
  shows the arm still enabled and "Ready." No Stop is set. The Log shows one of three lines, and
  each is acceptable; **write down which**:
  - "Motion ended (released)." The page sends its own stop when the page is hidden or unloaded, and
    the stop reached the server before the connection closed.
  - "Motion ended (connection closed)." The connection closed before the page's stop arrived (or
    the page sent none).
  - "Motion ended (heartbeat lost)." The server noticed neither, and the held button's signal
    stopped for about 0.3 seconds (less after the calibration of check 23 is applied).

  The reason the page gives for its own stop is not shown on any screen.
- **If not:** an arm that keeps moving after the tab is gone: E-stop, follow the list.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 11. Stop on a still arm refuses motion

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Do:** with the arm still, press **Stop**. Look at the jog buttons. Press **Clear Stop**.
- **You must see:** the top bar reads "Stopped. Press Clear Stop to allow motion again." The jog and
  step buttons are greyed out with the hint "Stop is set. Clear Stop before moving the arm." After
  Clear Stop the buttons are enabled again.
- **If not:** buttons that stay usable while Stop is set are a failure: save diagnostics, stop.

#### 12. Stop during a jog

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for the whole
check, also while the second person gives Stop the focus (with a touchscreen: a finger of one hand
holds the jog button and the other hand presses Stop with the mouse, so neither is at the E-stop);
second person: at the keyboard, with their hands off the keys from the moment the Stop button
shows the focus outline until you give the word, then one press of Space, or, if you use the
touchscreen, on the E-stop; who is inside the arm's reach: nobody.

This is the one check of this phase that needs a second person. It tests the page's Stop pressed
while a jog is held; the physical E-stop stays the answer to an arm that does not stop. Your mouse
is busy holding the jog button, so Stop is pressed another way:

- **With one mouse,** the second person presses Stop with the keyboard. The Stop button is given
  the focus **before** the jog, while nothing moves: how many key presses it takes to reach it once
  a button is held is not dependable, and there is no hurry before the motion. The press that
  starts the jog does not take the focus away from Stop.
- **With a touchscreen,** hold the jog with a finger and press Stop with the mouse. Then neither of
  your hands is at the E-stop, so the second person stands at the physical E-stop for this check.

Nobody goes near the arm. If neither is possible, write "not done" and say so; the reviewer
decides.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The arm is "Ready." and at
  rest.
- **Do, with one mouse:**
  1. While nothing moves, the second person presses Tab (or Shift+Tab) until the **Stop** button
     shows the focus outline (a ring drawn around the button), and then takes their hands off the
     keys. These keys send nothing to the robot.
  2. Look at the Stop button: the outline is on it. From now on click nothing else on the page: a
     click elsewhere takes the focus from Stop. **If the outline is not on Stop when you are about
     to press, the check does not start:** go back to step 1.
  3. Press and hold **J6 +** with the mouse. After about 3 seconds give the second person the word;
     they look that the outline is still on Stop and press Space once. If it is not on Stop, they
     press nothing and say so, and you let go of the mouse button: that ends the jog.
  4. Keep holding the jog button until the arm is at rest, then let go. Read the Log. Then press
     **Clear Stop**.
- **Do, with a touchscreen:** hold **J6 +** with a finger. After about 3 seconds press the Stop
  button once with the mouse. Keep holding the jog button until the arm is at rest, then let go.
  Read the Log. Then press **Clear Stop**.
- **If Space was pressed before the jog began:** the Stop is set with the arm at rest, and the jog
  buttons are greyed out with "Stop is set. Clear Stop before moving the arm." Nothing moved.
  Press **Clear Stop** and begin again at step 1 (Clear Stop is a mouse press, so the focus has to
  be brought back to Stop).
- **You must see:** the arm stops (the dashboard makes a planned stop); the top bar shows "Stopped.
  Press Clear Stop to allow motion again." and the Stop status "The arm is at rest"; the motion
  status reads "Stopped: Stop was pressed or set."; the jog buttons are greyed out until Clear
  Stop. The Log shows "Motion ended (stop)." No "Sent a reset to the robot" or "Sent a disable
  to the robot", and no `ResetRobot()` or `DisableRobot()` in the Log.
- **If not:** if the Space press changes nothing (the arm goes on moving and the top bar does not
  show the Stop), let go of the mouse button at once, as the list in "Rules for the whole phase"
  says; write down that Stop pressed with the keyboard did nothing, save diagnostics and report it.
  An arm that was still moving 1.5 seconds after the press (the planned-stop time; no calibration
  is applied yet): the dashboard will start sending a reset and a disable; the physical E-stop is the answer. The full-screen "Press the emergency stop button"
  message is for that case. Save diagnostics afterwards and report: Stop did not work.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 13. A second tab cannot jog

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Do:** with the arm "Ready." in tab 1, open `http://localhost:8000` in a new tab (tab 2). Look at
  its jog and step buttons and try to press them. Close tab 2.
- **You must see:** in tab 2 the jog and step buttons are greyed out with the hint "Another tab
  has control"; pressing them does nothing, and the Log shows no "Motion started". Tab 1 is not
  affected.
- **If not:** a jog from tab 2 is a failure: release, E-stop if it moved, follow the list.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 14. A jog towards a soft limit stops there

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

The dashboard stops each joint 3 degrees inside the limit you entered. To reach a limit in a few
seconds at the lowest speed you narrow one joint's limits for this check.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:**
  1. Choose a joint whose swing towards its limit is clear and harmless (a wrist joint, J4 or J6).
     Read its present angle in the Status panel. Write it down with its real limits.
  2. Disable the arm. Press **Show** in the Joint limits section. The boxes show the limits now in
     force. Set that joint's **Lower** to its present angle minus 10 and its **Upper** to its
     present angle plus 10 (leave the other five as they are), press **Save**, read the twelve
     numbers the page shows back (the other five must be the ones on your sheet), press
     **Confirm and save**, close the dashboard and start it again. Press **Enable**, set the
     speed to 5 %.
  3. Hold the plus button of that joint until the arm stops by itself. (About 8 seconds.) Do not
     let go. Then let go. Press the plus button again.
  4. Hold the minus button for a few seconds, then let go.
  5. **Put the real limits back.** Disable the arm, enter the real limits for that joint, press
     **Save**, check the twelve numbers the page shows back against your sheet, press **Confirm
     and save**, close the dashboard and start it again. Press **Show** and check that all twelve
     numbers are the ones on your sheet, then Enable and set the speed to 5 %.
- **You must see:** in 3 the joint stops by itself at 3 degrees short of its narrowed upper limit
  (the angle in the Status panel reads about the upper limit minus 3), while you are still
  holding; the motion status reads "Finished: the move reached its end."; pressing plus again is
  refused, with "Joint N is at its limit in that direction."; minus works.
- **Write down:** the angle at which the joint stopped.
- **If not:** an arm that goes past the narrowed limit or stops far short of it: release, E-stop if
  it moves, follow the list. **Whatever happened, put the real limits back before going on.**
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 15. A long hold

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The Plots and 3D view panels
  are visible and the tab is in front.
- **Do:** hold **J4 +** (a joint with at least 30 degrees of room) for 30 seconds, counting. Let
  go.
- **You must see:** the arm moves steadily for the whole time; the motion status reads "Moving."
  the whole time; it stops when you let go ("Stopped: the button was released.").
- **If not:** a stop before you let go ("Stopped: the server stopped hearing from the held
  button.", "Stopped: the dashboard detected a fault.", or any Stop) is a failure: write the text
  down, save diagnostics, follow the list.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 16. The server is killed mid-jog

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
types the timed kill at the keyboard before the jog; second person: not needed; who is inside the
arm's reach: nobody.

This is the kill test: a jog that is being held, and the dashboard process disappears. The arm
must come to rest by itself, because the stream of commands that was moving it has stopped. The
connections to the robot are closed when the process is killed. Check 17 is the other case: the
server frozen, not killed, so that its connections stay open. This check does not test the
watchdog that ends a jog when the dashboard keeps running but stops hearing the held button
(`heartbeat_lost`); it is covered by the automated tests. Your keyboard cannot be used while the
mouse holds the button (Alt+Tab ends the jog), so the kill is started on a timer.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:** open a second Command Prompt in the `cr3-dashboard` folder. Run `type
  data\state\server.json` and read the number after `"pid"`. Type
  `timeout /t 10 /nobreak && taskkill /F /PID` followed by that number, and press Enter: a
  10-second countdown starts. Switch to the browser at once, and when about 6 seconds have
  passed press and hold **J6 +**. Keep holding after the process is killed (the page goes quiet), until the arm has
  clearly stopped, and then let go.
- **You must see:** the `start.bat` window says "The dashboard server stopped unexpectedly (exit
  code ...). Restarting (1 of 5)."; the arm stops moving by itself within about a second of the
  kill; it does not drift on. Reload the page when it says the server was restarted. The arm is
  still enabled and the dashboard says "The arm is enabled, but not by this dashboard session.
  Press Enable before moving it." Press **Enable** and confirm, set 5 % again.
- **Write down:** how long after the kill the arm was at rest (your estimate), and whether it
  moved on after the kill.
- **If not:** an arm still moving 2 seconds after the kill: press the physical E-stop, and do not
  go on. Save diagnostics after the restart. A "Ready." without you pressing Enable is a failure
  (as in Phase 2 check 16).
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 17. The server process suspended during a jog, and resumed

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
types the tool's command at the keyboard before the jog; second person: not needed; who is inside
the arm's reach: nobody.

This check does two things, and it is the only check at the robot that does either. First, it
finds out what the arm does when the stream of commands that moves it stops arriving while the
connection to the robot stays open (check 16 killed the process, which closes the connection; here
the process is only frozen). The arm is expected to stop by itself, but that is what the check
finds out: **either outcome is written down**, and **the physical E-stop is the answer if the arm
does not stop**. Second, once the server runs again, the motion loop finds that it was held up,
sets Stop and sends `ResetRobot()`. This is the one check at the robot in which that reset reaches
a controller that was following a target, and the arm's angle read before and after is the
measurement for the known limit in `PLAN.md`, section 8, item 7. Do this check only after checks
1 to 16 have passed, and only with the go-ahead of the person leading the test.

The server is frozen by a tool on a timer, `scripts\suspend_server.bat`, as check 16 kills it on
a timer. Resource Monitor is not used: clicking in another window takes the focus from the
browser, and the page ends a jog when its window loses focus (check 9), so the jog would be over
before the server was frozen. The tool finds the server's process by itself and sends nothing to the
robot. It lets the server run again after the time, by a part of its own that does not depend on
what the window prints. Ctrl+C in its window lets the server run again at once, and so does
closing its window. What it cannot do: if the tool is killed outright (End task in Task Manager,
`taskkill /F`) or the PC loses power while the server is frozen, nothing lets the server run
again. The instructions for that are under "If not". No second person is needed. The browser
keeps running while the server is frozen.

The page does not wait for the server. About a third of a second into the freeze, its data go
stale, which disables the jog button, and the page then sends its own stop, which the frozen
server cannot read until it runs again. So you may see the jog button go grey while you are still
holding the mouse button. That is expected: keep the mouse button down until the page shows that
Stop is set, as the steps say. When the server runs again, it finds that its motion loop was held
up.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The arm is enabled and
  "Ready.". Use J6; it needs at least 10 degrees of room in the plus direction (the jog moves it
  about 5 degrees).
- **Do:**
  1. Open a second Command Prompt in the `cr3-dashboard` folder.
  2. In the browser, read J6's angle in the Status panel and **write it down** as "before".
  3. In the Command Prompt run `scripts\suspend_server.bat --after 10 --for 3` and press Enter. It
     prints "Freezing the dashboard server (pid ...) in 10 s for 3 s. Ctrl+C cancels.": after 10
     seconds it freezes the server for 3 seconds (`--for` can be at most 4 seconds; the check uses 3). If it prints
     anything else, it has changed nothing: read the message (`docs/troubleshooting.md`, section 9)
     and do not go on.
  4. Switch to the browser at once. When about 6 seconds have passed, press and hold **J6 +**.
     Keep holding through the freeze and after it, even if the button goes grey, and watch the arm.
     The Command Prompt prints "FROZEN" and "RUNNING AGAIN after ... s". **Write down what the arm did while the server was
     frozen** (for example "kept turning for about 1 s, then stood still", or "stood still at
     once", or "kept turning the whole time"). Keep holding until the page shows that Stop is set
     and the arm is at rest, then let go. If the arm is still turning when the server runs again,
     or you have any doubt: physical E-stop.
  5. Read J6's angle in the Status panel at once and write it down as "after 1". Wait 10 seconds
     by the clock. Read it again and write it down as "after 2". Glance at the other five angles
     too.
  6. Read the top bar, the Stop status and the Log (below). Then press **Clear Stop**, and when
     the top bar reads "Ready." press and hold **J6 −** for about 2 seconds, and let go.
- **You must see:**
  - **While the server was frozen:** no new values on the page (the numbers may go faded, with the
    word "stale"); that is the server being frozen, not the robot. What the arm does is the result
    of the check, not something that must happen in one particular way.
  - **After the server ran again:** `RUNNING AGAIN` appeared within about 5 seconds of `FROZEN`.
    The top bar reads "Stopped. Press Clear Stop to allow motion
    again." and the Stop status reads "Stop is set because the motion loop paused for too long."
    (the cause `loop_stalled`). The Log shows "Stop latched by the motion loop: loop_stalled
    (gap_s ..., limit_s 0.15)." with the length of the pause after `gap_s`, a line "Motion ended
    (...: loop_stalled)." (usually "Motion ended (fault: loop_stalled).") and a line that begins
    with `ResetRobot()`, which is the dashboard's reset (its reply is written down). The Stop
    status shows "The arm is at rest" (before that it may show "Sent a reset to the robot" for a
    moment too short to read). The jog buttons are greyed out with "Stop is set. Clear Stop before
    moving the arm." until Clear Stop.
  - **After the reset:** "after 1" and "after 2" are the same angle: the arm did not move once the
    reset had been sent. A difference of 0.1 degree or more is written down as "moved".
  - **Recovery:** Clear Stop succeeds, the top bar reads "Ready.", and the short jog of J6 −
    starts ("Motion started (joint jog)."), moves the joint, and ends ("Motion ended
    (released)."). Nothing moved by itself at any point after the server ran again.
- **Write down:** J6's angle "before", "after 1" and "after 2"; what the arm did while the server
  was frozen; the exact words of the Stop status and the Log lines for the fault and the reset,
  with the reply of the reset; the Command Prompt's "FROZEN" and "RUNNING AGAIN" lines; and how
  long after the server ran again the arm was at rest.
- **If not:**
  - Another cause than `loop_stalled` (for example `stale_feedback`, whose Log line names the rule
    and its numbers): that is a result, not a mistake. Write down the exact words, save
    diagnostics, and carry on with the rest of what you must see.
  - No Stop set, and the top bar reads "Ready." although the server was frozen for 3 seconds
    during the jog: write it down and save diagnostics. Do not go on to check 18 before the
    person leading the test has read it.
  - The arm moved after the reset ("after 2" differs from "after 1"), or moved on its own at any
    time after the server ran again: physical E-stop if it is moving, save diagnostics, and stop
    the phase. This is what the check exists to find, and it is reported as such.
  - A `DisableRobot()` line in the Log, or the top bar reading "The arm is disabled; its brakes
    are on.": write down the time, press Enable and confirm if the arm is needed again, and report
    it.
  - The tool refuses: nothing was changed. The refusals are "No dashboard server is running. Start
    the dashboard first.", "The dashboard server named in data/state/server.json does not answer
    as that server. Nothing was changed.", "The server process cannot be frozen: its process id
    is not known (data/state/server.json cannot be read). Nothing was changed." and "The server
    process (pid ...) cannot be frozen: ... Nothing was changed.". Do not freeze the server by
    other means. Write "not done" and why, and read `docs/troubleshooting.md`, section 9,
    "`suspend_server` messages".
  - **`RUNNING AGAIN` does not appear within about 5 seconds of `FROZEN`, or the tool's window has
    gone:** the server may still be frozen. If the arm moves: physical E-stop. Then close the
    `start.bat` window (or end the server's task in Task Manager). The arm is now enabled with no
    dashboard running, the state Phase 2 check 16 already met. Start the dashboard again
    (`scripts\start.bat`), press **Enable** and confirm when it says the arm is enabled but not
    by this session, and then press **Disable**. Save diagnostics and write down what happened.
    Do not repeat the check before the person leading the test has read it.
  - The tool says it could not let the server run again ("The server process (pid ...) could not
    be let run again: ... Close the dashboard's window and start it again."): do the same, close
    the `start.bat` window, start the dashboard again, press **Disable** if the arm is enabled
    and not needed, and report it.
  - The page stays "not connected" after "RUNNING AGAIN": close the `start.bat` window, start the
    dashboard again, and report it.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 18. The physical E-stop pressed during a jog

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, which it presses
during the jog and later releases; second person: not needed; who is inside the arm's reach:
nobody.

This is the physical E-stop pressed while the dashboard is moving the arm. The robot stops the arm
itself; the dashboard sends nothing to cause that. What is checked is what the dashboard then
shows and does. Do this check only after check 17 has passed, and only with the go-ahead of the
person leading the test. It is modelled on Phase 2 check 11, but with a jog running.

- **Robot changes. The arm moves.** One hand on the **physical E-stop**, the other on the mouse.
  Speed 5 %. The arm is enabled and "Ready.". Use J6 and hold it for about 3 seconds only; it
  needs about 5 degrees of room in the plus direction.
- **Do:**
  1. Press and hold **J6 +**. After about 3 seconds press the **physical E-stop** with your free
     hand. Then let go of the mouse button.
  2. Read the top bar, the Stop status and the Log (below). Do not press anything in the page yet.
  3. Release the physical E-stop as its label shows.
  4. Press **Clear Errors**. Then press **Power On** and wait for "disabled" (about 10 seconds).
     Then press **Clear Stop**. Then, hand near the E-stop, press **Enable** and confirm, and wait
     for "Ready." Read the speed slider; if it no longer reads 5 %, set it to 5 % again.
  5. Press and hold **J6 −** for about 2 seconds and let go.
- **You must see:**
  - **At the E-stop:** the arm stops at once. That is the robot's own doing, and it happens
    before the page shows anything.
  - **On the page:** the top bar shows the error state with "The robot has {n} alarm(s). See the
    alarm list." (as in Phase 2 check 11) and the alarm list names an alarm. The Stop status
    reads "Stop is set because the robot has an alarm." The jog buttons are greyed out. There is
    no banner saying that something other than this dashboard changed the robot.
  - **In the Log:** "Stop latched: the robot raised an alarm, or the emergency stop was pressed,
    during a motion (alarm)." and a line "Motion ended (...: alarm)." (usually "Motion ended
    (fault: alarm)."), and a line that begins with `ResetRobot()`. The robot may answer that reset
    with an error, because it has an alarm: write the reply down; it is not a failure by itself.
  - **After the release:** Clear Errors succeeds, Power On ends at "disabled", Clear Stop
    succeeds, Enable ends at "Ready.", and the short jog of J6 − moves the joint, with "Motion
    started (joint jog)." and "Motion ended (released)." Nothing moved by itself at any point:
    not at the E-stop, not at the release, not at Clear Stop or Enable.
- **Write down:** the alarm text; the exact words of the Stop status; the Log lines for the fault
  and the reset, with the reset's reply; whether a `DisableRobot()` line appeared (it is not
  expected, because the arm was at rest at once); how long Power On took; and anything that moved
  or made a noise at the release.
- **If not:**
  - The arm did not stop at the E-stop: that is the robot's behaviour, not the dashboard's. Tell
    the person leading the test at once and stop the phase.
  - No Stop was set, or no `ResetRobot()` line appeared, or another cause is shown: write down the
    exact words, save diagnostics, and carry on with the recovery.
  - The banner "Something other than this dashboard changed the robot" appears: press
    **Acknowledge**, carry on from step 3, and mark the check as failed.
  - Clear Errors fails after the release with an alarm still listed: read the alarm, save
    diagnostics, stop. Do not use DobotStudio Pro; if it is needed, the check has failed
    ("recovered from the dashboard alone", as in Phase 2).
  - Anything moved by itself after the release, or the arm moved at Enable: physical E-stop, save
    diagnostics, stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 19. Steps are refused while the orientation convention is not verified

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

The robot reports its orientation as three angles, and the dashboard has to know which of two
possible conventions they follow before it can plan a step that turns the tool or moves along
the gripper's own axes. It learns it from the robot's quaternion (the same orientation in another
form) as the arm passes through at least three clearly different tool orientations in one run of
the dashboard. Nothing is remembered between runs: after every start the dashboard has to learn
it again.

- **Do:** first give the dashboard a fresh start (this check needs a run of the dashboard in which
  the convention has not been learnt yet): press **Disable** and wait for "disabled", close the console window, start the dashboard again
  (`scripts\start.bat`), press **Enable** and confirm, and set the speed to 5 %. With the arm
  "Ready." and a fresh start of the dashboard, set **Frame** to Gripper, and
  click **X +** (a mouse click). Then set Frame to Base and click **Rz +** (the Rz button).
- **You must see:** nothing moves. Under the step buttons: "The step was refused." and a message
  that starts "The robot's angle convention has not been verified, so a step that turns the tool
  or follows the gripper's axes, or a straight line that turns the tool, is refused. Jog the arm
  through at least three clearly different tool orientations, then plan again. Joint jog, joint
  moves and steps along the base axes still work." and ends with how many more are needed, for
  example "2 more clearly different tool orientations are needed." (the orientation the arm
  is in counts, if it tells the two conventions apart). If the robot has sent no
  usable quaternion at all, the message instead says "The controller has not reported a usable
  orientation quaternion in this run, so the convention cannot be verified." (see "If not").
- **Do, then:** get the dashboard to verify it by joint jog at the lowest speed. Turn the tool
  into three different orientations, each at least 10 degrees away from the others and from
  where it started (jog J4 and J5 and J6 by 10 to 15 degrees each, in different combinations, so
  that more than one wrist joint is away from its starting angle in each pose; a pose that
  changes only one angle may not count). A pose counts only if it differs clearly from the poses
  already counted. After each new pose click one of the refused steps again: it is refused with a
  smaller number each time, and the count in the message is how many are still needed. When it
  is enough the Log shows "The robot's angle convention is verified: xyz_fixed." (or zyx_fixed),
  and the same step is planned.
- **Write down:** how many poses it took, and the convention named.
- **If not:** after six clearly different poses the message does not get shorter: write down the
  message, save diagnostics, and stop here: steps that turn the tool stay refused. A Log
  notice that the quaternion "contradicts the angle convention" means the same for the rest of
  this run: stop, save diagnostics. If the message says no usable quaternion was reported, the
  controller does not send one: write it down, save diagnostics; Cartesian steps in the gripper
  frame and rotation steps cannot pass this phase and the reviewer decides.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 20. One small step on each axis in each frame

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

Do this only after check 19 has ended with the convention verified.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Step sizes 1 mm and 1 deg (the
  defaults). A step is one mouse click; there is nothing to hold, so letting go of the mouse does
  not stop it. It runs to its end by itself, and the buttons are greyed out while it runs. What
  stops a step in progress is the dashboard's **Stop** and, quicker and surer, the physical
  E-stop, so your free hand stays at the E-stop until "Finished: the move reached its end."
  appears.
- **Do:** for Frame **Base** and then Frame **Gripper**, for each of X, Y, Z, Rx, Ry, Rz: write
  down the tool position and orientation shown in the Status panel, click the plus button once and
  wait for "Finished: the move reached its end.", write the pose down again, then click the minus
  button once and write the pose down again. That is 24 clicks.
  After the first click, read the plan line: "Plan ready: ... s at ... mm/s tool speed."
- **You must see:** for X, Y, Z: the tool moves about 1.0 mm (the distance between the two
  positions is 1.0 mm, within 0.2 mm); in the base frame along the base axis you pressed, in the
  gripper frame along the gripper's own axis (so the base x, y and z change by a mix); and the
  minus button brings the tool back to the first position (within 0.2 mm). For Rx, Ry, Rz: the
  position of the tool tip does not change (within 0.2 mm), the orientation changes by about 1
  degree (in the base frame about the base axis, in the gripper frame about the gripper's own
  axis), and the minus button brings the orientation back (each angle within 0.2 degrees). The
  motion status reads "Moving." and then "Finished: the move reached its end." One step per click;
  the Log shows one "Motion started (cartesian step)." and one "Motion ended (arrived)." for each
  click.
- **Optional, with a ruler:** select 10 mm and click **X +** once in the Base frame, with a ruler
  held beside the tool tip before and after: it moves 10 mm, within 1 mm.
- **Write down:** the poses before and after each click, or a sheet with the largest deviation for
  X/Y/Z and for Rx/Ry/Rz.
- **If not:** a refusal appears under the step buttons with a reason in words (section 9 of
  `docs/troubleshooting.md`): write down the code shown and the text, and do not click again for
  the same step. "The step was not ready in time. Click the step button again." means the plan took
  more than 2 seconds and was dropped: nothing moved; click once more. "The step plan is no longer
  valid. Click the step button again." means the arm or the session changed: look at the top bar
  first. A step that moves the wrong axis, by the wrong amount (more than 0.2 mm or 0.2 degrees
  off), or at all in the wrong frame is a failure.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 21. The Log after the checks so far (read-only)

- **Do:** read the Log from the top, with Hide exchanges off and the filter on All.
- **You must see:** for each jog "Motion started (joint jog)." followed by "Motion ended
  (released)." (or the other end reasons you provoked: "connection closed" or "heartbeat lost" in
  check 10, "stop" in check 12, "arrived" at a limit, "fault: loop_stalled" in check 17 and
  "fault: alarm" in check 18); for each step "Motion started (cartesian step)." and "Motion ended
  (arrived).". The commands of the table "Commands the robot receives in this phase" and nothing
  else.
- **You must not see:** a `ServoJ` line (never logged, so not seeing one is normal); any other
  command than the ones in that table; `MovJ`, `MovL`, `RelMov...`, `SpeedFactor`, `StartDrag`,
  `MoveJog`; any `DisableRobot()` except from the checks that pressed Disable, and any
  `ResetRobot()` except those of checks 17 and 18; a "Stop latched" line ("Stop latched by the
  motion loop: ..." or "Stop latched: ...") in any check where you did not press Stop, other than
  checks 17 and 18; the warning "The robot's kinematics queries took ... ms each (median) while planning";
  the notice about an alarm raised for an unreachable pose; a notice that the motion calibration
  cannot be used.
- **If not:** write down every line you were not expecting, with the time, save diagnostics, and
  do not go on.

#### 22. The characterisation run (48 jogs)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for every jog, and
the mouse hand also works the keyboard while the arm is still; second person: not needed; who is
inside the arm's reach: nobody.

**What it is for.** The dashboard's checks on the arm's movement have to assume how far behind its
target the real arm trails, how long it takes to stop, and how long it takes to settle. Those
numbers are assumed, from the vendor's guide; they have never been measured on this arm. The
run measures them. The dashboard then uses the measured values instead of the assumed ones for
how far behind is too far, how far ahead a target may be, how long it waits for the arm to settle,
how long a stop may take and how long it waits for the held button's signal. It also checks the
reach you set. Until the values are applied, the dashboard uses the assumed values (reach
200 mm, tracking lag 0.20 s, guard lag 0.30 s, settle time 1.0 s, stop time 1.5 s, held-button
timeout 300 ms).

**Which jogs.** For each of the six joints, in each of the two directions, at each of the four
dashboard speeds 5 %, 25 %, 50 % and 100 %: one jog held for 2.5 to 3 seconds and then released.
6 x 2 x 4 = 48 jogs. A jog counts only if it was released by you (it did not end at a limit, by a
fault or by any other cause) and it spent at least one second at its full speed. **These are the
fastest moves the dashboard makes. You need a separate go-ahead from the person leading the test
before you start, and the reach must be clear again.**

- **Robot changes. The arm moves.** Hand near the E-stop for every jog. The arm moves at up to
  250 mm/s at the tool at 100 %.
- **Prepare:** disable the arm, close the dashboard, start it again and press Enable. The
  dashboard keeps a record of every motion on disk, and a restart does not empty it: the records
  of checks 3 to 21 stay. The report of check 23 uses the records of the newest run of the
  dashboard that has any, or, with `--since`, every record made at or after a time you give. So
  that either works, **write down the time in UTC** now, after the restart and before the first
  of the 48 jogs: in a Command Prompt run
  `powershell -NoProfile -Command "(Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')"`
  and copy the line it prints. **Do not restart the dashboard during the run**, and do not change
  `reach_mm`, the payload or the joint speed cap in `config.yaml` meanwhile: records made with
  other values than the newest are left out of the report. If the dashboard does have to be
  restarted in the middle of the run, the report is run with `--since` and this time (check 23).
  Look at the Joint limits again (Show): they are the real ones from your sheet.
- **Do:** for each joint, move it to about the middle of its range first (at the lowest speed). The
  jogs at 50 % and 100 % travel about 25 and 50 degrees in 3 seconds, so the joint needs at
  least 60 degrees of room in the direction you jog; J1 and J2 are a little slower.
  Then, for each speed in turn, **5 %, 25 %, 50 %, 100 %, always in that order, never starting at
  a higher speed**: set the slider, press and hold the plus button for 2.5 to 3 seconds, let go,
  wait for "Ready." and "Stopped: the button was released.", press and hold the minus button for
  the same time, let go, wait. (The minus jog takes the joint back to where it was.) Tick each cell
  on the sheet below. After each joint press **Save diagnostics** and write the name down. Before
  you move the next joint to the middle of its range, and after the last jog of J6, set **Dashboard
  move speed** back to 5 %.

  | Joint | 5 % + | 5 % − | 25 % + | 25 % − | 50 % + | 50 % − | 100 % + | 100 % − |
  |---|---|---|---|---|---|---|---|---|
  | J1 | | | | | | | | |
  | J2 | | | | | | | | |
  | J3 | | | | | | | | |
  | J4 | | | | | | | | |
  | J5 | | | | | | | | |
  | J6 | | | | | | | | |

- **You must see:** every jog ends with "Stopped: the button was released." and "Ready."; the arm
  moves smoothly and stops when you let go; no Stop is set.
- **If not:** a jog that ends in any other way (a limit, "the dashboard detected a fault", Stop set)
  is not usable and means something was different at that speed from what the dashboard
  assumed. Do not go to a higher speed. Follow the list, save diagnostics, and stop the run. Do
  not redo the cell and carry on; report it. A jog that you let go of too early (the cell is later
  reported missing) can be repeated before you save: do it again at the same speed.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 23. `report` and `apply`, and the calibration taking effect (no robot involved)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop from Enable on, and
both at the keyboard only for `report` and `apply`, with the arm disabled; second person: not
needed; who is inside the arm's reach: nobody.

These two commands never connect to the robot and send it nothing.

- **Do:** press **Disable** and wait for "disabled": the report and its review take a while, and
  the arm is not left enabled meanwhile. Then, with the last zip of check 22 (the one saved after
  J6, which holds all 48 records), in a
  Command Prompt in the `cr3-dashboard` folder run:

  ```
  scripts\characterise.bat report data\diagnostics\NAME.zip --robot cr3
  ```

  (This is `python -m backend.tools.characterise report ZIP --robot ID`; add `--config PATH` for
  a configuration file elsewhere. It needs no server and may be run on any machine.)
  The report does not use every record in the zip. It uses only records of the real robot (not
  the simulator's, which are kept apart), made at the address in `config.yaml`, that did not end
  in a fault, and that were made with the same joint speed cap, tool reach and payload as the
  newest such record. Of those it uses the records of the newest run of the dashboard that has
  any. **If the dashboard was restarted during the 48 jogs**, that run holds only some of them:
  run the report again with the UTC time you wrote down in check 22, which uses every such
  record made at or after that time, whatever run made it:

  ```
  scripts\characterise.bat report data\diagnostics\NAME.zip --robot cr3 --since 2026-11-18T14:05:00Z
  ```

  (the example time is written as the tool wants it: year-month-day, `T`, hour:minute:second in
  UTC, `Z`).

  The first lines say what it used: "Used: N of M records, the newest server run that has any
  (server run(s) ..., first time to last time)." (or "every record made at or after ..." with
  `--since`) and one line "Left out: n records ..." for each reason a record was not used (for
  example "made on the simulator", "that ended in a fault", "of an older server run"). **Write
  these lines down.** N is at least 48, and the first and last times are those of your run; if N
  is smaller, or the times are not those of your run, the wrong records were used: run it again
  with `--since`. It then prints a table with one line for each of the 48 cells: the joint, the direction (`+` or `-`),
  the speed fraction (0.05, 0.25, 0.5, 1), the number of runs, and for the cell's runs the
  largest of each of `lag_s`, `stop_time_s`, `stop_dist_deg` and `settle_time_s`; a cell with no
  usable run says `missing`. Then it prints `Coverage: complete, all 48 cells.` or `Coverage:
  INCOMPLETE, n cell(s) have no usable record:` with a line for each (for example `J3 - at 0.5:
  needs a released joint jog with at least 1 s at cruise.`); then the measured numbers; then the
  five derived values; and it writes the file `NAME.motion-calibration.json` beside the zip.
  If a derived value was held to the end of its range, a line of its own follows the values,
  "Clamped: NAME (raw value -> value used), ...", and for the heartbeat timeout it can add "The
  8-degree rule cannot be met at this cap: with the shortest heartbeat timeout the arm can travel
  ... deg." (see the table below). A line "The records were measured at ... deg/s, below the
  configured cap of ... deg/s: apply will refuse this document." means the 48 jogs were made at a
  lower joint speed cap than the one in `config.yaml`. Upload the zip, that file and the text
  the report printed; do not apply them yet.
- **What the numbers mean.**

  | Printed | In words |
  |---|---|
  | `lag_s` | how far behind its target the arm trails, in seconds, at the fast part of a jog |
  | `stop_time_s`, `stop_dist_deg` | how long the arm took to come to rest after the dashboard began to stop it, and how far the joint turned meanwhile |
  | `settle_time_s` | how long after the commands ended the arm was still |
  | `tau` (Measured line) | the largest `lag_s` of all runs |
  | `settle` | the largest `settle_time_s` of all runs |
  | `stop distance at full speed` | the largest `stop_dist_deg` among the 100 % runs |
  | `TRACK_LAG_S` (2 x tau, 0.05 to 0.40) | how far behind the arm may trail before the dashboard stops the motion and sets Stop ("the arm did not follow its commanded path") |
  | `GUARD_LAG_S` (3 x tau, at least TRACK_LAG_S + 0.05, at most 0.50) | how far ahead of the arm the dashboard will let a target be |
  | `SETTLE_TIMEOUT_S` (2 x settle, 0.5 to 2.0) | how long the dashboard waits for the arm to be still after a motion before it treats it as a fault ("not settled") |
  | `STOP_PLANNED_TIMEOUT_S` (0.5 + settle timeout, 1.0 to 2.5) | how long a planned stop may take before the dashboard escalates |
  | `HEARTBEAT_TIMEOUT_MS` (200 to 300) | how long the dashboard waits without a signal from the held button before it stops the arm. It is chosen with the aim that, with the browser gone and the arm at full speed, the leading joint turns no more than 8 degrees before it is at rest. That is an aim within the bounds of 200 and 300 ms, not a promise: the report says so when it cannot be met |

  A value at the end of its range was limited to it, and the report prints the "Clamped:" line
  for it. **If you see a "Clamped:" line, or the line "The 8-degree rule cannot be met ...":**
  write the line down, upload the report's text with the zip, and report it to the person
  leading the test. Do not treat the calibration as wrong for that alone: a value at the end of
  its range is a result, and the reviewer decides whether the document is applied. These are the
  dashboard's own checks; none of them is a safety function, and the 8 degrees is not a limit
  that anything enforces.
- **Then, only after the files have been reviewed and the person leading the test says so:** close
  the dashboard, and run

  ```
  scripts\characterise.bat apply data\diagnostics\NAME.motion-calibration.json --robot cr3
  ```

  It refuses a document with incomplete coverage, one for another robot or address, one whose
  values do not follow from its measurements, a server that is running ("Stop the dashboard
  first. The change takes effect when it is started again."), and a command that is not typed at
  the PC; one measured at a lower joint speed cap than the one now in `config.yaml` (the arm was
  not measured at the speed that is now allowed). It shows the five values and asks you to type
  `cr3 calibration` exactly. It stores the
  calibration at `data\state\motion-calibration\cr3.json`, keeps the previous file as a backup
  and prints where. **The calibration takes effect the next time the dashboard starts**, not
  before. A calibration for another robot is never read.
- **Check it took effect:** start the dashboard. There must be no notice that the motion
  calibration cannot be used or does not fit the configured speed cap (either would mean the assumed
  values are still in use, or that motion is unavailable until `config.yaml` or the calibration is
  fixed). The jog panel now reads "Motion calibration: applied." (it read "provisional" before).
  Enable, set the speed to 5 %, then jog J6 + and J6 − once each at 5 % and once at 25 %, and
  set the speed back to 5 %. Save diagnostics: the reviewer reads in `robots\cr3\motion_health.json` that the calibration's
  source is the applied file and that the five values are the ones applied. **Write the applied
  `STOP_PLANNED_TIMEOUT_S` on the summary sheet** as well: from now on it is the planned-stop
  time, so a Stop on a moving arm sends its reset at that time, and the E-stop instruction comes
  3.5 to 5.0 seconds after the press instead of 4.
- **If not:** exit codes: 0 done; 1 refused or failed (nothing was changed); 4 `config.yaml`
  unusable; 5 a dashboard is running. Read the line before it.

#### 24. Diagnostics after, and what the review reads

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Do:** press **Save diagnostics** with the arm enabled and still; write the name down as "after".
- **You must see:** a zip path. The zip holds, for each robot, `motion_tail.jsonl`,
  `motion_records.jsonl`, `motion_health.json` and `plans.jsonl`.
- **What the review reads:** in `motion_health.json` the longest interval between two loop ticks
  (at most 45 ms) and no skipped tick, `servoj_replies` (`seen` or `none_seen`), the calibration's
  source, the orientation status and the kinematics call statistics; in `motion_records.jsonl` the
  peak measured tool speed of every motion (never above 250 mm/s), any fault, and the lag and stop
  distance of every jog, which is the table of check 23. You only upload.

#### 25. A step beyond reach (only with the go-ahead of the person leading the test)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

The robot may answer a request for an impossible pose with a clean error, or with an alarm. This
is open question 5 of `PLAN.md`, and this check settles it. **Do not do this check without that
go-ahead in the current session.** Do it last, after the calibration is applied.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:** with joint jog at the lowest speed, extend the arm until the tool is within 10 mm of the
  edge of its reach, in a pose that does not come near a joint limit or the table. Click a step
  of 10 mm in the Base frame that points away from the base. If you cannot get there safely, write
  "not done" and why.
- **You must see:** either the refusal "The step was refused." with the message "The robot has no
  joint solution for ... the move leaves its reach or needs another arm configuration" and the
  arm not moving (and the code `no_solution`), and nothing else; or an alarm. If an alarm appears,
  the Log shows the notice "The robot raised an alarm when it was asked for a pose it cannot
  reach. Straight-line motion (Cartesian steps) is switched off for this robot until the
  dashboard is restarted; set straight_line_motion: false for it in config.yaml. Joint jog still
  works." Cartesian steps are then refused until you restart.
- **Write down:** which of the two happened, and the exact texts.
- **If an alarm appears:** do not press Clear Errors yet. Save diagnostics first, then read the
  alarm list, then Clear Errors (and Power On and Enable if the arm needs them) as in Phase 2
  check 11. Write `straight_line_motion: false` under the robot in `config.yaml` and restart if
  the leader of the test tells you to.
- **If the arm does anything else:** the list in "Rules for the whole phase".

Finish with the arm disabled: press **Disable** and wait for "disabled".

### The results sheet

Hand over this table, filled in, with the zips and the recordings. One row for each "Write down";
"Result" is pass, fail or not done (with why). Add a row at the end for anything the arm did that
you did not expect.

| Check | What is written | Unit | Pass mark | Value | Result | File |
|---|---|---|---|---|---|---|
| Prepare 4 | whether the robot was still in TCP/IP mode after its power was cycled (or "not cycled") | — | none: it is a record | | | |
| Prepare 4 | the twelve joint limits of today, each read back a second time, and those the page showed after the restart | deg | the same twelve numbers | | | |
| Prepare 5 | `reach_mm` in `config.yaml`, and the reach the jog panel showed | mm | the same | | | |
| RC A | the result file of `reset_check` with the arm disabled | — | `[PASS]` on R01 to R05; `Result: PASS` | | | `data\reset-check\` |
| RC B | the result file with the arm enabled, and anything seen or heard at the arm at Enter | — | `[PASS]` on R01 to R05; nothing moved | | | `data\reset-check\` |
| 2 | the name of the zip "before" | — | written | | | zip |
| 3 | the whole output of the speed check; J6's delay figure, `trails by` or `leads by` | ms | `Result: PASS`; ratio 0.8 to 1.25; delay at most 200 ms | | | the recording |
| 5 | for each joint, which way the real arm turned for plus, and whether it agreed with the picture | — | the angle rises for plus; the picture agrees | | | |
| 6 | how far the joint's angle went after you let go | deg | no rebound, no creep | | | |
| 7 | the six outputs of the speed check, each joint's delay figure and `trails by` or `leads by` | ms | `Result: PASS` for each joint | | | six recordings |
| 8 | for each joint, the time from letting go to "Ready." | s | "Ready." within 10 s; no Stop set | | | |
| 9 | for each of the four parts, done or "not done" (and why) | — | the arm stops at once | | | |
| 10 | which of the three Log lines: released, connection closed, heartbeat lost | — | any of the three | | | |
| 12 | done, or "not done" and why; who pressed Stop, and how | — | a planned stop; no `ResetRobot()` | | | |
| 14 | the angle at which the joint stopped, and the narrowed upper limit | deg | about the upper limit minus 3 | | | |
| 16 | how long after the kill the arm was at rest, and whether it moved on | s | at rest within about a second | | | |
| 17 | J6's angle "before", "after 1" and "after 2" | deg | "after 1" and "after 2" within 0.1 | | | |
| 17 | what the arm did while the server was frozen; how long after it ran again the arm was at rest | — | either outcome is a record | | | |
| 17 | the Stop status, the Log lines for the fault and the reset with the reset's reply, the "FROZEN" and "RUNNING AGAIN" lines | — | the cause `loop_stalled`, or the cause shown | | | zip |
| 18 | the alarm text; the Stop status; the Log lines for the fault and the reset with its reply | — | Stop set for the alarm; `ResetRobot()` in the Log | | | zip |
| 18 | whether a `DisableRobot()` line appeared; how long Power On took; anything that moved or made a noise at the release | s | nothing moved | | | |
| 19 | how many poses it took, and the convention named | — | verified | | | |
| 20 | the poses before and after each click, or the largest deviation for X/Y/Z and for Rx/Ry/Rz | mm, deg | 1.0 mm within 0.2 mm; back within 0.2 mm and 0.2 deg | | | |
| 21 | every Log line you did not expect, with its time | — | none | | | |
| 22 | the tally of the 48 cells; the UTC time; whether the dashboard was restarted during the run; the six zip names | — | 48 cells, each released after at least 1 s at full speed | | | six zips |
| 23 | the report's whole text: the "Used" and "Left out" lines, any "Clamped" line, any "8-degree rule" line; the file | — | N at least 48; `Coverage: complete` | | | `NAME.motion-calibration.json` |
| 23 | the five values applied and the time you applied them; "Motion calibration: applied." on the jog panel; `STOP_PLANNED_TIMEOUT_S` also on the summary sheet | — | applied after the review | | | zip |
| 24 | the name of the zip "after" | — | written | | | zip |
| 25 | which of the two happened (a refusal or an alarm), and the exact texts | — | either is a record | | | zip |

### Marking Phase 3 as passed

Only when every check above is done, none was marked failed (a check marked "not done" needs the
reviewer's decision), check 3 was done and its speed check printed `Result: PASS`, check 7 was done for
every joint and each printed `Result: PASS`, checks 17 and 18 were done and their
results (the angle after the reset, the alarm path) have been read by the person leading the test,
the zips and recordings have been uploaded and their results have been reviewed:

```
scripts\phase.bat pass 3 --robot cr3
```

This runs `python -m backend.tools.phase pass 3 --robot cr3`. The dashboard must be closed first and
the command must be typed at the PC. Type the confirmation exactly as the tool shows it. Marking
Phase 3 as passed unlocks saved points, go-to, drag mode and the gripper on the robot the next
time the dashboard is started. The tested version has them: from then on the dashboard can move
the arm to saved points, put it in drag mode and move the gripper's jaws.

## Phase 4: points, go-to, drag mode and the gripper (the arm and the gripper move)

Run this only after Phase 3 has passed on this robot and you have marked it
(`scripts\phase.bat pass 3 --robot cr3`). **In this phase the dashboard moves the arm to saved
points while you hold a button, lets you move the arm by hand (drag mode), and moves the gripper's
jaws.** **The physical emergency stop is the safety device.** The dashboard's Stop, its joint
limits, its speed caps, the rules that end drag mode and every other check in the software are
conveniences and are not safety functions; they do not replace the E-stop. Daily use is in
`docs/operator-guide.md` (sections 20 to 23), every message in `docs/troubleshooting.md`
(section 10), the settings in `docs/setup-guide.md` (section 4).

You need the go-ahead of the person leading the test, for exactly the commands listed in "Commands
the robot receives in this phase", and a separate go-ahead, asked for each one when you reach it,
for check 15 (Connect gripper: the first Modbus command this robot ever receives from the
dashboard), check 10 (the first drag mode), check 24 (the server killed in drag mode) and check 25
(the gripper's cable unplugged). Checks 24 and 25 are placed last on purpose: do not do them
earlier. Two more parts are optional and are done only with the owner's go-ahead on the day:
part 13a (the arm's own drag button pressed under a latched Stop) and part 22a (the physical
E-stop pressed while the gripper holds an object). Each is a new action at the robot that no
other check makes; without that go-ahead, write "not done" for it.

- **Before this phase starts:** Phase 3's results have been reviewed and `phase pass 3` typed; the
  motion calibration is applied; the payload, the reach and `reserve_stop_connection` are those
  on the summary sheet; the second person is there for checks 10 to 14, 23 and 24; the soft
  object, the box, the pad, the boxes under it and the ruler are at hand ("Before the first day",
  row 9).
- **How long:** 5 to 6 hours (an estimate).
- **A second person:** at the physical E-stop for every drag check (10 to 14, the drag part of
  23, and 24); in check 7, part 3 (at the keyboard, to press the page's Stop with the Space key
  while you hold Hold to run), and in check 13, to press the dashboard's Stop. No gripper check
  needs one.
- **The day may end:** after check 9 (the arm disabled at `A`), after check 14 (the arm disabled
  in the pose for the gripper checks, nothing in the jaws), or at the end. The next day begins
  with Prepare steps 2, 4, 5, 8 and 10 again (the version, as in Phase 3's head; the payload, the
  reach and the calibration notice read against the summary sheet, the limits looked at, the
  TCP/IP mode written down), then "Run".

### Rules for the whole phase

- **Your hands, for a go-to.** One hand on the mouse, the other on or at the physical E-stop. Both
  are in place before you press anything. Use a mouse. Keys never move the arm or the gripper.
- **Your hands, for every drag check.** Drag mode needs three hands: yours on the arm and on the
  mouse, and **a second person who stands at the physical E-stop for the whole check** and does
  nothing else (in check 13 they also press the dashboard's Stop, with their other hand still at
  the E-stop). Do not do a drag check alone. One hand stays on the arm from the moment you press
  "Turn drag mode on" until the arm has been seen to hold after "Turn drag mode off" (or after
  Stop or one of the rules of check 12 has ended drag mode), except the 12 seconds of check 11,
  which has its own precautions. In drag mode hold the arm at the forearm or wrist, never at the
  gripper; do not press Open, Close or the slider while your hand is on the arm. **Before any jog,
  step or go-to, take your hand off the arm, step back out of its reach, and put that hand at the
  E-stop.**
- **Releasing the mouse button stops a go-to.** The motion ends the moment the button is let go,
  and also if the pointer leaves the window, the window loses focus or the page stalls (check 7).
  The arm slows to a stop in a fraction of a second; it is not instant.
- **The lowest speed.** Every go-to starts at **Dashboard move speed** 5 %. Set it before the first
  press of the day and read the readout under the slider. It goes back to 25 % every time the
  dashboard starts. The setting is read once when a motion begins. Checks 6 and 9 name the only
  runs at 25 %.
- **The gripper.** Nobody's fingers, hand or sleeve are between the jaws when you press Home, Open
  or Close or use the slider, and nobody puts a hand between them while the gripper is connected
  and the page may be told to move it. Nobody holds an object between the jaws: it is brought there
  on a box or a block and stands there by itself (check 19). The first object you grasp is soft
  and worthless (a block of foam, a rolled cloth). Home opens the jaws fully and **releases
  whatever they hold** (the confirmation says so).
- **The gripper is never connected by itself.** Until you press **Connect gripper**, the dashboard
  sends no Modbus command of any kind to the robot, also after Phase 3 was marked as passed, and
  after every restart, reconnect, power-off or gripper failure you press it again.
- **What Stop does not do.** Stop, Disable, the idle timeout and closing the dashboard never move
  the gripper: a gripper holding an object keeps holding it, and jaws that are moving finish their
  stroke. Only the physical E-stop cuts the arm's power.
- **Stop can be slow when a gripper or drag mode is used.** Without the reserved Stop connection
  (`reserve_stop_connection: false`), a Stop command waits behind any command the robot has not
  answered: a Stop pressed while the arm is at rest or in drag mode can wait up to 1.3 seconds
  behind one gripper exchange that is already on its way (with the reserved Stop connection about
  1 millisecond), and
  the Stop sequence's next command waits 2 seconds or more behind a `StopDrag()` the robot does not
  answer. Without it, a dashboard closed while the robot does not answer `StopDrag()` leaves the
  arm enabled and in drag mode. The dashboard starts no gripper exchange during a jog, a step or a
  go-to, or while a Stop sequence runs. The gripper's polls go on in drag mode, so the gripper's
  delay can meet a Stop pressed at rest or in drag mode (there it is the `StopDrag()` that waits),
  and a fault in the first second of a motion that began while an exchange was still on its way.
  **The E-stop is the quick way, not Stop.**
- **Nobody near the arm.** Clear the arm's whole reach, as in Phase 3, Prepare step 7. Only you,
  and for the drag checks the second person, are within reach of the arm.
- **If the arm or the gripper does anything you did not expect** (it moves the wrong way, keeps
  moving after you let go, moves when nothing is held, drags you, makes a noise you do not know,
  the jaws close or open when you did not press anything, or the page says something you do not
  understand), do the following, never anything else first:
  1. Let go of the mouse button. In a drag check the second person presses the **physical E-stop**
     at once.
  2. If the arm is not at rest at once, or you have any doubt: press the **physical E-stop**. Do
     not try the dashboard's Stop first when you are in doubt; it is the slower of the two.
  3. The dashboard's **Stop** button is the next thing to press when the arm is stopped and you
     want the dashboard to refuse motion (it sets the Stop; it does not make the arm safe).
  4. Do not continue with the checks and do not press the button again.
  5. Save diagnostics (the Diagnostics panel), write down what happened and what the page showed,
     and tell the person leading the test. If the arm is enabled, disable it first, if you can do
     that without going near the arm. An object held stays held; leave it, and release it with
     Open over the pad only when the person leading the test tells you to.

  Every check below ends with "If the arm does anything else", which means this list.

### Commands the robot receives in this phase

Nothing else is sent. If you see another command in the Log panel, stop and report it.

| Command | When |
|---|---|
| everything in the Phase 3 table (the Phase 2 commands, `ResetRobot()` on a fault, `ServoJ(...)` on port 30003, `PositiveSolution(...)`, `InverseSolution(...)`, the read-only queries) | as in Phase 3. `ServoJ(...)` is now also sent while a go-to runs (the Log never shows it). `ResetRobot()` is sent in the same two cases as in Phase 3 and in no check below on purpose: a `ResetRobot()` in the Log in any check of this phase is a failure |
| `PositiveSolution(...)` and, for a linear path, `InverseSolution(...)` | when you press **Check joint path** or **Check linear path** on a point: the dashboard asks the robot's own kinematics where each point of the path is. Several of each. Never for saving, renaming, re-teaching or deleting a point |
| `StartDrag()` | when you press **Turn drag mode on** and confirm (checks 10 to 14, 23, 24) |
| `StopDrag()` | when you press **Turn drag mode off**; when the dashboard ends drag mode by its own rules (checks 12 and 13); when you press Stop while the arm is in drag mode, also drag mode that this session did not start; when the dashboard is closed in drag mode. Never in any other case |
| `ModbusCreate(127.0.0.1,60000,1,1)` (the second number of the address is the port 60000; the third is `slave_id` from `config.yaml`, 1 by default) | **only after you press Connect gripper** (checks 15, 21, 23, 25 and 26). Until then the Log shows no Modbus command at all |
| `ModbusClose(n)` | at the start of a Connect for an index an earlier run left behind; `ModbusClose(0)` to `ModbusClose(4)` in a row if the robot has no free Modbus connection left (the cleanup, once per press); when the gripper fails, when the arm is powered off, and when the dashboard is closed |
| `GetHoldRegs(n,512,3,U16)` | about twice a second while the gripper is connected, without a click (not during a jog, a step or a go-to, nor while a Stop sequence runs; they go on in drag mode); about ten times a second while homing, while the jaws move and for 5 seconds after any write. A read that gets the same reply as before is listed once, not every time |
| `GetHoldRegs(n,257,1,U16)`, `GetHoldRegs(n,259,1,U16)`, `GetHoldRegs(n,769,1,U16)`, `GetHoldRegs(n,256,1,U16)` | the first three once during a Connect; the read-backs of 257 and 259 after a write; 256 while homing |
| `SetHoldRegs(n,256,1,{1},U16)` | Home |
| `SetHoldRegs(n,257,1,{f},U16)` | Apply in the Force box, with f from 20 to 100 |
| `SetHoldRegs(n,259,1,{p},U16)` | Open, Close and the slider, with p from 0 to 1000 (the opening, or 1000 minus it if `open_at_1000` is `false`) |

`n` is the index the robot returned for `ModbusCreate`, 0 to 4. **No other register is ever
written.** The gripper driver may read the registers 256, 257, 259, 512, 513, 514 and 769 and may
write only 256 (with the value 1), 257 (20 to 100) and 259 (0 to 1000). It never writes 256 with
165, 768 (save parameters), 769, 770 to 773, 1024, 1026 or 1029 to 1040, and none is ever
written by Stop, Disable, the idle timeout or the dashboard's shutdown. A `SetHoldRegs` with any
other register or any `SetHoldRegs` in a check that says there must be none is a failure.

The dashboard never sends the robot's own jog or move commands (`MovJ`, `MovL`, `RelMov...`,
`MoveJog` and the like), never `SpeedFactor`, never `DO`, and never anything to port 30003 except
`ServoJ`. Saving, renaming, re-teaching and deleting a point send nothing to the robot.

### Prepare

1. Close the dashboard if it is running. Update to the tested version, as in Phase 1, Prepare
   step 1: `scripts\update.bat --to COMMIT` with the commit id on the summary sheet. It ends with
   `Setup finished.`
2. Check the installation and the version as in Phase 1, Prepare step 2:
   `scripts\doctor.bat --no-robot` shows no `[FAIL]`, and the commit in its line `D03 Version` is
   the tested version.
3. Check what is unlocked: `scripts\phase.bat status` must show Phase 3 passed on `cr3`.
4. **Settle the gripper's mass before anything else.** The owner settled it before Phase 2, and
   it is on the summary sheet (Phase 2, Prepare step 4); Phase 3 was measured with it. `PLAN.md`
   and `config.yaml` say 1.3 kg; the maker's manual for the AG-145 says 1.2 kg. Which is right for
   this gripper is **not decided** by this document and is for the owner: if `config.yaml` does
   not hold the value on the summary sheet, or no value was settled, stop and ask the person
   leading the test, and do not pick one yourself. It is
   configured as `mass_kg` under `robots:` then `payload:` in `config.yaml`, together with
   `center_mm`, or in the Payload section of the Control panel (Mass (kg), Centre x, y, z (mm); the
   change takes effect when the dashboard is restarted). The dashboard sends it with every Enable.
   Write down the mass, the centre and the tool reach (`reach_mm` under `end_effector:`) that are
   to be used in this phase. **Settle all of it now, before step 5:** the motion calibration of
   Phase 3 is valid only for the payload and the tool reach it was measured with (step 5), and a
   mass changed now or later, for example because check 11 shows drift, costs a new
   characterisation run.
5. **The motion calibration and its setup.** A calibration applied before Phase 4 does not record
   the payload and the tool reach it was measured with. Start the dashboard once (`scripts\start.bat`,
   as in Run, step 1) with the arm as Phase 3 left it, disabled, and look at the Log.
   - **No notice about the motion calibration, and the jog panel reads "Motion calibration:
     applied."** Nothing to do. Go on to step 6.
   - **An error notice "The motion calibration cannot be used (... does not record the payload and
     the tool reach it was measured with (it was made before calibrations recorded them). Run
     characterise report again on the diagnostics file of the characterisation run, then
     characterise apply.); the provisional values are in use."** Close the dashboard. With the
     zip of Phase 3, check 22 (the one saved after J6, which holds all 48 records), run
     `scripts\characterise.bat report data\diagnostics\NAME.zip --robot cr3`. It never touches
     the robot. Read the new line `Setup: payload ... kg at (...) mm, tool reach ... mm.` and check that it
     is the payload and the reach you wrote down in step 4. If the report then says "The records
     were made with another payload or tool reach than the configuration has: apply will refuse this
     document.", go to the next bullet. Otherwise, only after the person leading the test says so,
     run `scripts\characterise.bat apply data\diagnostics\NAME.motion-calibration.json --robot cr3`
     (the dashboard closed; type `cr3 calibration` exactly), start the dashboard again and read
     the Log: the notice must be gone and the jog panel must read "Motion calibration: applied."
   - **An error notice "The motion calibration cannot be used (... was measured with payload ...
     kg at (...) mm and tool reach ... mm, but the configuration has payload ... : the arm was
     measured as another setup. Run the characterisation again.); the provisional values are in
     use."** The payload or the reach in `config.yaml` is not the one the 48 jogs of Phase 3 were
     made with. Either put the configuration back to what Phase 3 used (if that is right for this
     gripper), or repeat Phase 3, checks 22 and 23, with the present configuration, with their own
     go-ahead, before the checks of this phase begin. Neither the dashboard nor the tools do this by
     themselves. Until then the provisional values are in use: jogs and go-tos are checked with
     assumed values, and this phase does not pass on them.
   - A calibration made with a gripper in the configuration is unusable once the gripper is removed
     from the configuration, and the other way round. That is intended.
6. **The gripper's settings.** In `config.yaml`, under `robots:` then `end_effector:` must stand
   `driver: dh_ag145`; `slave_id` is the gripper's Modbus address (1 by default: the number set
   with the maker's software), `reach_mm` the reach of step 4, and `open_at_1000` (default `true`)
   says whether the register value 1000 is the fully open end. Leave `open_at_1000` as it is, and do
   not change it on your own: check 17 says in which one case it is changed, and who decides.
   Without an `end_effector:` block the Gripper panel is not shown. The gripper is on the flange's RS485 connector, not on digital outputs.
7. **The reserved Stop connection.** Where a gripper is configured or drag mode is used (always in
   this phase) it matters most (see "Stop can be slow when a gripper or drag mode is used" above).
   It was set in Phase 2, Prepare step 5: set `reserve_stop_connection: true` under the robot in
   `config.yaml` if the Phase 0 preflight reported `multi.dashboard.both_work`
   (`docs/setup-guide.md`, section 4, step 6), so that the Stops of Phases 2 and 3 were tested
   with it. Check that `config.yaml` still has the value on the summary sheet; if it does not,
   stop and ask the person leading the test. Write down which value is in use. It is read when
   the dashboard starts.
8. **Check the payload as in Phase 2, Prepare step 4** against what you wrote down in step 4, and
   the six joint limits as in Phase 3, Prepare step 4: the dashboard moves nothing, and starts no
   drag mode, until the limits are configured. Look at them again today (the Joint limits section
   of the Jog and steps panel, **Show**).
9. **Prepare the bench.** Clear the arm's whole reach as in Phase 3, Prepare step 7. Have the
   second person present for the drag checks (10 to 14, 23 and 24) and know where each of you stands: the
   second person at the physical E-stop, within arm's reach of it, not between you and the arm.
   Have a soft, worthless object about 20 to 50 mm wide for checks 19 to 23, a box or a block on
   which it stands between the open jaws by itself (check 19), a soft pad to catch it and boxes to
   raise the pad under it (check 22), a ruler to push it into place, and a sheet of paper or a
   text file for the results marked **Write down**.
10. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
    development mode, and close DobotStudio Pro completely. Make sure the laptop is not connected
    to the robot. If the robot's power was cycled since the last phase, write down first, before
    you switch the mode, whether it was still in TCP/IP mode (as in Phase 3, Prepare step 4).

### Run

1. Double-click `scripts\start.bat`. Wait for `Dashboard: http://localhost:8000`. (If the dashboard
   is already running from Prepare step 5 with the arm disabled, restart it only if you changed
   `config.yaml` or the payload since.)
2. Open that address. In the Log panel leave **Hide exchanges** off (it reads "shown") and the
   filter on **All**, for the whole phase. Only then does the Log list the commands sent to the
   robot, and several checks pass on a command being absent.
3. Work through the checks below in order and tick each one off. Do not skip checks 9, 11, 15, 17
   and 18.
4. After any check that did not go as described: handle the arm and the gripper as in "Rules for
   the whole phase", save diagnostics, and do not continue.
5. At the end, press **Save diagnostics** once more. **Upload each zip and each recording by
   hand.**

### Checks

Each check says what to do, what you must see, and what to do if you do not. A step marked
**Robot changes** sends a command to the robot, and a step marked **The arm moves** or **The jaws
move** moves it. Before you do either, put your hand near the physical E-stop (and for drag
checks, see that the second person is at it).

#### 1. The panels and the silence of the gripper (read-only)

- **Do:** the arm is disabled and the dashboard just started. Look at the Points panel and the
  Gripper panel, and the Log. Wait two minutes with the Log open.
- **You must see:** the panel **Points** with the sections, from the top, "Drag mode" (**Turn drag
  mode on**, and "Drag mode is off. The mouse or touch operates this control. Keys do not."),
  "Save the arm's position" (an empty **Point name** box and **Save**), "Go to a point" (the text
  "Check the path first, then hold the button to move. The arm moves only while you hold it. Keys
  do not move the arm." and the button **Hold to run**, greyed out) and "Saved points" ("No points
  are saved yet." or the points of an earlier run). The panel **Gripper** with the button **Connect
  gripper**, the note "The gripper is not connected. Nothing is sent to it until Connect gripper is
  pressed.", the rows Connection ("not connected"), Homed, Grip, Opening, Target and Force (%)
  all reading "-", the buttons **Home**, **Open** and **Close**, the slider and **Apply** greyed
  out, and the text "Stop does not open or stop the gripper. Jaws that are moving finish their
  stroke." The top bar reads "The arm is disabled; its brakes are on." **In two minutes the Log
  shows no `ModbusCreate`, `ModbusClose`, `GetHoldRegs`, `SetHoldRegs`, `StartDrag` or `StopDrag`.**
- **If not:** greyed out with "Locked until phase 3 has passed on this robot (passed so far:
  ...)": Phase 3 is not marked on this robot (`scripts\phase.bat status`). No Gripper panel: the
  robot has no `end_effector:` block in `config.yaml` (Prepare step 6). **Any Modbus command in the
  Log before you pressed Connect gripper is a failure of the whole phase:** close the dashboard,
  save diagnostics if you can, upload, and stop.

#### 2. Points saved, renamed, re-taught, deleted and kept (the arm is still)

Saving a point sends nothing to the robot. The arm is disabled and does not move in this check.

- **Do**, in this order:
  1. Type `test one` in **Point name** and press **Save**. Read the dialog "Save this position?":
     it names the point and shows "Position as reported now" with J1 to J6 in degrees, the pose
     and "Active user frame ..., active tool ...". Compare the angles with the Status panel. Press
     **Save point**.
  2. Press **Rename** on the new row, type `test two` and press **Rename** in the dialog.
  3. Press **Re-teach** on it. The dialog "Replace the stored position?" shows the stored and the
     present angles side by side. Press **Re-teach**.
  4. Type `TEST TWO` in **Point name** and press **Save**, then **Save point**.
  5. Press **Delete** on the first point (`test two`), read "Delete the point test two? This
     cannot be undone." and press **Delete point**.
  6. Type `test one` in **Point name** and press **Save**, then **Save point**.
  7. Close the dashboard (the arm is disabled; close the console window), start it again
     (`scripts\start.bat`) and open the page.
- **You must see:** in step 1 the angles in the dialog are those of the Status panel (to two
  decimals); after **Save point** the row shows the name, "Joints (deg): ..." and "Pose: X ...
  Rz ... (user 0, tool 0)" and the badge "arm is here". After step 2 the row has the new name and
  the same numbers; after step 3 the same numbers (the arm did not move). **Step 4 is refused**: a
  message "Another point is already called 'test two'." (it names the point that exists; a name is
  unique ignoring capitals) and
  no new row. After step 5 the row is gone; after step 6 there is one row, `test one`. After step
  7 the list shows exactly that point with the same numbers. The Log shows no command to the robot
  other than the read-only ones, and no Modbus or drag command.
- **If not:** a point that is missing or different after the restart is a failure: save
  diagnostics (the zip holds `points.json`, a copy of the points file) and stop. "Save" greyed
  out: read the hint under it ("The arm is not at rest.", "Another tab has control", "The robot is
  not reporting fresh data."). A refusal that says the points could not be written (storage error)
  names the file: check the `data` folder, save diagnostics and stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 3. Two points to go between (the arm moves, a little)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

You need two places the arm can go to and come back from, about 20 to 30 degrees apart in two
joints, clear of the table, the joint limits and everything else.

- **Robot changes. The arm moves.** Hand near the E-stop, the other on the mouse. Speed 5 %.
- **Do:**
  1. Press **Enable** and confirm, as in Phase 2 check 3. Wait for "Ready." Set **Dashboard move
     speed** to 5 % and read the readout.
  2. If you are not in a suitable place, jog to one with the jog buttons (as in Phase 3). Type `A`
     in **Point name**, press **Save**, read the dialog, press **Save point**.
  3. Jog two joints (for example J2 and J3) by 20 to 30 degrees each, away from the limits. Save the
     position as `B` in the same way.
  4. Delete the point `test one` (**Delete**, **Delete point**).
- **You must see:** "Ready."; two rows `A` and `B`; the badge "arm is here" on `B` only; the stored
  angles of `B` equal the Status panel's (to two decimals). In the Log "Motion started (joint
  jog)." and "Motion ended (released)." for the jogs, and nothing else.
- **If not:** as Phase 3 checks 2 and 5. A row with the badge "outside the joint limits" or "frames
  differ" means the point cannot be gone to: write down what the Status panel and the Jog and
  steps panel show for the limits and the frames, and do not use that point.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 4. Check a joint path, and Hold to run on a plan that is no longer valid (the arm must not move)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

Checking a path moves nothing. It asks the robot's kinematics and builds the whole path first.
Step 2 presses **Hold to run** with the arm enabled; the plan is no longer valid, so the arm must
not move.

- **Hand near the E-stop for step 2.**
- **Do:**
  1. With the arm at `B`, press **Check joint path** on `A`. Read the card.
  2. Press **Rename** on `A`, name it `A2`. Press **Hold to run** (a plain press and hold with the
     mouse, for about a second) with the old card still showing, and let go. Then press
     **Rename** on `A2` and put the name back to `A`.
- **You must see:** in step 1 the card "Checking the path: N %." and then "Path ready: ... s, tool
  travel ... mm, tool speed ... mm/s, largest joint travel ... deg, valid for ... s." The tool
  speed is plausible for 5 % (a few mm/s to about 12.5 mm/s, as the Jog readout) and the duration
  is at least a few seconds. In step 2 the arm does not move, and the go-to status shows "The plan
  is no longer valid: the point was changed after this path was checked. Ask for a new one."
  Step 1 sends `PositiveSolution(...)` commands and step 2 sends nothing; the Log shows no "Motion
  started" line.
- **If not:** if the arm moves in step 2, let go, E-stop, and treat it as a failure of the phase.
  A card that says "The point is outside the joint limits." or "The active user or tool frame is
  not the one this point was taught in." refuses the check: see check 3. Other refusals: write
  down the code and the text (`docs/troubleshooting.md`, section 10).
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 5. A joint go-to at the lowest speed, stopped and continued

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Keep clear of the arm. You
  press and hold the mouse button with one hand; the other hand is at the E-stop.
- **Do:**
  1. Press **Check joint path** on `A` (the arm is at `B`). Wait for "Path ready".
  2. Press and hold **Hold to run**. Watch the arm and the status line. After about 2 seconds
     let go.
  3. Wait until the arm has stopped and the card shows a new "Path ready", and the button reads
     **Hold to continue**. (It does by itself, once: a new plan from where the arm now is.)
  4. Press and hold **Hold to continue** until the status reads "Arrived (within x deg)." Let go.
  5. Write down x.
- **You must see:** while held, the arm moves smoothly towards `A` and nothing else moves; in
  step 2 it stops within a fraction of a second after you let go (within the stop distance of Phase
  3) and the status reads "Stopped: the button was released."; the arm stays where it stopped (it
  does not creep on), the badge "arm is here" is on neither point; after step 4 "Arrived (within x
  deg)." where x is at most 0.1 (**provisional**: the number is what this check records), the
  badge "arm is here" on `A`, "Ready." The Log shows "Motion started (goto joint)." for each hold,
  "Motion ended (released)." for the first and "Motion ended (arrived)." for the last, and no
  `ResetRobot()`.
- **Write down:** x, the plan's duration and tool speed, and how long the arm took from letting go
  to "Ready.".
- **If not:** the arm not stopping when you let go: E-stop. x above 0.1: write it down, the
  reviewer decides. The status ends in "Stopped: the dashboard detected a fault." and Stop is set:
  save diagnostics, read the cause (`docs/operator-guide.md`, section 19), do not press again. A
  second plan that is not asked for by itself after step 3: press **Check joint path** on `A`
  again yourself and go on; write that down.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 6. Back to `B`, and both ways at 25 %

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 % for the first run, then 25 %.
- **Do:** at the lowest speed check the joint path to `B` and hold **Hold to run** to the end
  ("Arrived (within x deg)."). Then set **Dashboard move speed** to 25 % and go `B` to `A` and `A`
  to `B` once each in the same way (check the path, hold to the end). Write down x for each. Then
  set **Dashboard move speed** back to 5 %.
- **You must see:** as in check 5, each go-to arrives, "Ready." returns, no fault, no `ResetRobot()`
  and no Stop in the Log. At 25 % the tool speed in the card is five times higher than at 5 %.
- **If not:** as check 5. Go back to 5 % before the next check.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 7. Every other way a go-to ends

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, except for the
moment in part 2 when it presses Alt+Tab at the keyboard, and in part 3 also while the second
person gives Stop the focus (with a touchscreen for part 3: a finger holds Hold to run and the
other hand presses Stop with the mouse, so neither is at the E-stop); second person: away from the
arm and the gripper in parts 1, 2 and 4, and at the keyboard for part 3, with their hands off the
keys from the moment the Stop button shows the focus outline until you give the word, then one
press of Space, or, if you use the touchscreen, on the E-stop for part 3; who is inside the arm's
reach: nobody.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Part 3 tests the page's Stop
  pressed while Hold to run is held; the physical E-stop stays the answer to an arm that does not
  stop. It needs a second person or a second pointing device, as in Phase 3, check 12: your mouse
  is busy holding the button. With one mouse, the second person presses Stop with the keyboard,
  on a Stop button they gave the focus before the run, while nothing moved (step by step in part 3
  below); your other hand stays at the E-stop. Or use a touchscreen (hold the button with a finger
  and press Stop with the mouse): then neither of your hands is at the E-stop, so with the
  touchscreen a second person stands at the E-stop for part 3. Nobody goes near the arm. If
  neither is possible, write "not done" for part 3 and say so.
- **Do**, each time starting a new go-to to the other point (check the path, hold **Hold to run**
  for about 2 seconds, then):
  1. move the pointer, with the button still held, out of the browser window;
  2. in a new run, with the button held, press Alt+Tab with the other hand, then let go of the
     mouse. The arm stops at once. (This takes your hand off the E-stop for about a second at 5 %.
     Keep the E-stop within a hand's span of the keyboard; if you cannot, write "not done" for
     part 2; the browser tests cover it.) Come back to the browser with Alt+Tab, not with a click
     (a click could land on **Hold to continue**): nothing restarts;
  3. in a new run, with the button held, the dashboard's **Stop** is pressed (once, as above).
     With one mouse, in this order: (a) check the path as above (**Check joint path**) and wait
     for "Path ready", with nothing moving; (b) the second person presses Tab (or Shift+Tab)
     until the **Stop** button shows the focus outline (a ring drawn around the button), and
     takes their hands off the keys; (c) look at the Stop button: from now on click nothing else
     on the page, because a click elsewhere takes the focus from Stop, and **if the outline is not
     on Stop when you are about to press, part 3 does not start:** go back to (b); (d) press and
     hold **Hold to run**; after about 2 seconds give the second person the word, and they look
     that the outline is still on Stop and press Space once (if it is not on Stop, they press
     nothing and say so, and you let go of the mouse button: that ends the run). With a
     touchscreen: hold **Hold to run** with a finger and, after about 2 seconds, press Stop with
     the mouse. Then, either way: keep holding until the arm is at rest, then let go, wait until
     "Stopped. Press Clear Stop to allow motion again.", and press **Clear Stop** when the arm is
     at rest. If Space was pressed before Hold to run (the Stop is set with the arm at rest):
     nothing moved; press **Clear Stop** and begin part 3 again at (a). If the Space press
     changes nothing (the arm goes on moving and the top bar does not show the Stop), let go of
     the mouse button at once, as the list in "Rules for the whole phase" says, and write down
     that Stop pressed with the keyboard did nothing.
  4. Finally check the joint path to `A` and hold **Hold to run** to the end ("Arrived (within x
     deg)."): check 8 starts at `A`.
- **You must see:** in 1 and 2 the arm stops and the status reads "Stopped: the button was
  released."; no Stop is set. In 3 the arm slows to a stop (the planned stop), the top bar reads
  "Stopped. Press Clear Stop to allow motion again.", the status "Stopped: Stop was pressed or
  set.", the Stop status names "Stop was pressed" and ends with "The arm is at rest"; the Log
  shows "Motion ended (stop)." and no `ResetRobot()` or `DisableRobot()`; **no new plan is asked for by itself after Stop**; Clear Stop returns
  "Ready." After 1 and 2 a new "Path ready" appears by itself, once.
- **If not:** an arm that does not stop: E-stop. A `ResetRobot()` in the Log in this check: write
  it down and stop (the planned stop did not bring the arm to rest in time).
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 8. A linear go-to, recorded

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop; second person: not
needed; who is inside the arm's reach: nobody.

The tool follows a straight line to the point's pose. The check after it (check 9) says how
straight the line was.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The arm is at `A`.
- **Do:**
  1. In the Record panel type the label `linear-A-B-5` and press **Start**. Wait 3 seconds with the
     arm still.
  2. Press **Check linear path** on `B`. Wait for "Path ready".
  3. Press and hold **Hold to run** **without letting go** until the status reads "Arrived
     (within x deg)." Let go.
  4. Wait 3 seconds with the arm still. Press **Stop** in the Record panel (the recording's Stop,
     not the dashboard's Stop button) and copy the file's path.
- **You must see:** either the card shows "Path ready: ..." and the run arrives, or the path is
  **refused** and nothing moves (**the arm does not move after a refusal**). The Log shows
  `PositiveSolution(...)` and `InverseSolution(...)` lines for step 2 and no `ResetRobot()`.
  - If the card says "The robot's angle convention has not been verified, so ... a straight line
    that turns the tool, is refused. Jog the arm through at least three clearly different tool
    orientations, then plan again. ..." with how many are still needed: stop the recording, go back
    to `A` or `B` by a joint go-to, and do as in Phase 3 check 19 (jog J4, J5 and J6 at 5 % into
    three different orientations until the Log says "The robot's angle convention is verified:
    xyz_fixed." or zyx_fixed), return to `A` by a joint go-to, and repeat this check. You may
    instead do check 10 first and come back (hand-guided poses count).
  - Another refusal (`no_solution`, `singularity`, `joint_limit`, `kinematics_mismatch`,
    `controller_error`): write down the code and the exact text, and do not press again for that
    path. Mark the check "not done" with the code; the reviewer decides.
- **Write down:** x, the path's duration and tool speed, the file name of the recording.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 9. How straight the line was: `check_path line`

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, and the mouse hand
also works the keyboard while the arm is still; second person: not needed; who is inside the arm's
reach: nobody.

- **Do:** in a Command Prompt in the `cr3-dashboard` folder:

  ```
  scripts\check_path.bat line data\recordings\NAME.csv
  ```

  It reads the recording and nothing else: no robot, no server. It needs a recording of **one
  move from rest to rest**: at rest for the first 0.25 seconds and for the last 0.25 seconds
  (no tool coordinate changing by more than 0.05 mm, which is stricter than "Ready."), and a move
  of at least 20 mm between the two. It prints the number of rows and the length of the move, the
  largest deviation from the straight line between the start and the end point to three decimals and
  where it occurred, and then `Result: PASS` (at most 1.0 mm, `PLAN.md` section 6) or
  `Result: FAIL`. The tool uses the controller's own report of the tool's pose, so it measures the
  path as the controller reports it; it is not an independent measurement of the tool in space.
  Then repeat checks 8 and 9 once at 25 % (set the slider first; a new label such as
  `linear-B-A-25`, go from `B` to `A`). Afterwards set **Dashboard move speed** back to 5 %.
- **You must see:** `Result: PASS` for the run at 5 % and for the run at 25 %.
- **Write down:** both whole outputs, in particular "Largest deviation from the straight line: ...
  mm".
- **If not:** `Result: FAIL`: do not argue with it. Keep the recording, save diagnostics, upload
  both, and do not mark Phase 4 as passed. A **refusal** gives no verdict and means the recording
  cannot be judged: record again (check 8), after waiting three seconds before and after the
  move. The messages name the line of the file (the header is line 1):
  - "The recording must start before the move and end after it (the arm was moving at its start)."
    or "... end)." Wait three seconds before you start the move and before you press Stop.
  - "The recording has too few rows in its first or last 0.25 s to see whether the arm was at rest
    at its start: nothing can be measured." (or "end") or "The recording covers ... s; at least 0.5
    s are needed ..." The recording is too short or has gaps: record again; if it repeats, save
    diagnostics and report it.
  - "The move is shorter than 20 mm (... mm); nothing can be measured." Use two points farther
    apart.
  - "The controller's clock went back at line N." or "{file} line N: ..." Save diagnostics and
    report it.
  The other messages are in `docs/troubleshooting.md`, section 10.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 10. The first drag mode

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for the jog into
the pose, then on the arm at the forearm or wrist from just before drag mode is turned on until the
arm has been seen to hold after it is turned off, when it comes off the arm and you step back out
of its reach; second person: on the E-stop for the whole check; who is inside the arm's reach: your
hand on the arm, only while it is there.

**Do this check only with the go-ahead of the person leading the test, in the current session,
and with the second person at the E-stop.** `StartDrag()` has never been sent to this robot by the
dashboard. What the feedback shows in drag mode is not known until this check: this is the one
that records it (`robot_mode`, `drag_status`, `enable_status`, the queue flag and the robot speed
ratio).

- **Robot changes. The arm becomes free to move under your hand.** The arm is in a compact pose
  (elbow folded, tool about 10 to 20 cm above a clear table), every joint at least 30 degrees from
  its limits, the tool clear of everything, the page reads "Ready.", you hold control. If it is
  not in such a pose, jog it there at 5 % first, one hand on the mouse and the other at the
  E-stop, before anyone touches the arm. Second person at the E-stop.
- **Do:**
  1. In the Record panel type `drag-first` and press **Start**. Wait 3 seconds, still.
  2. Put one hand on the arm (at the forearm or wrist). With the other press **Turn drag mode
     on**. Read the dialog "Turn on drag mode?" ("The arm will move freely under your hand. Keep a
     hand on the arm before you confirm.") and press **Turn on drag mode**.
  3. Keep still for 5 seconds. Then move the arm slowly by about 10 cm (take at least 3 seconds
     for it), and keep still again for 3 seconds.
  4. Press **Turn drag mode off** (the other hand). Keep your hand on the arm until you have
     seen it hold. Wait 3 seconds. Press **Stop** in the Record panel. Press **Save diagnostics**.
     Take your hand off the arm and step back out of its reach.
- **You must see:** the top bar reads "Drag mode: the arm can be moved by hand." from the toggle
  on until the toggle off, and nothing else (no "external control", no Stop, no error); the note
  "Drag mode is on: the arm moves freely under your hand. Stop turns it off."; the button reads
  **Turn drag mode off**; the arm does not jump at either toggle; after it, the arm holds where
  you left it and the top bar reads "Ready." The Log shows `StartDrag()` and `StopDrag()` and
  nothing else new. Jog and go-to are greyed out while drag mode is on.
- **Write down**, from the recording (open the CSV in a spreadsheet: the columns `robot_mode`,
  `drag_status`, `enable_status`, `run_queued_cmd`, `speed_scaling_percent`) and the top bar's
  "Robot speed ratio": the values before drag mode, during it (still, and while you moved the arm)
  and after it. The dashboard assumes: `robot_mode` 6, `drag_status` 1, `enable_status` 1, nothing
  else changed. Write down any difference. Also write down whether `drag_status` ever reads 0 for
  a single row while drag mode is on. If you can: the joint readings' noise at rest, from the
  first 3 seconds of the recording (the arm enabled and still, before drag mode): for each of the
  columns `q_actual_deg_j1` to `q_actual_deg_j6`, the largest change from one row to the next. And
  the `host_time_s` of the first row in which `drag_status` reads 1: the reviewer compares it with
  the reply to `StartDrag()` in the zip, to learn whether the flag shows in the first packet after
  the reply or later. The reviewer reads all three from the recording if you cannot.
- **If not:** if anything else is shown, press **Stop**, keep your hand on the arm until it holds,
  and report. A message under the toggle (for example "Joint 3 is outside its limit margin. Jog it
  inward before turning on drag mode.", "The arm is not at rest.", "The joint limits are not
  configured.") means drag mode was not started; deal with that reason, do not work around it. If
  the arm jumps or does not hold: the second person presses the **physical E-stop**.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 11. Drift in drag mode: `check_path drift`

**Where everyone is:** operator: one hand on the mouse, the other on the arm at the forearm or
wrist while drag mode is turned on and the arm is brought to rest, then off the arm, close beside
it but never under the arm or the gripper, for the 12 seconds of the recording, and on the arm
again until it holds after drag mode is turned off, when it comes off the arm and you step back out
of its reach; second person: on the E-stop for the whole check; who is inside the arm's reach: your
hand, on the arm or close beside it, while drag mode is on.

- **Robot changes. The arm is free to move.** Second person at the E-stop. Hands off the arm, but
  close to it, beside it and never under the arm or the gripper. These 12 seconds are the one time
  in the phase that no hand is on the arm in drag mode (the exception in "Rules for the whole
  phase").
- **Do:**
  1. Press **Turn drag mode on** and confirm, with a hand on the arm (at the forearm or wrist).
     Bring the arm to rest in a pose where nothing can be hit if it sinks or drifts, and take
     your hand off.
  2. **Now** type the label `drift` and press **Start** in the Record panel. Wait 12 seconds with
     your hands off.
  3. Press **Stop** in the Record panel (still with the hands off). Then take the arm again, press
     **Turn drag mode off**, and keep your hand on the arm until it holds. Then take your hand off
     the arm and step back out of its reach.
  4. In a Command Prompt: `scripts\check_path.bat drift data\recordings\NAME.csv`
- **You must see:** the tool moved at most 2 mm and no joint more than 0.2 deg in the first 10
  seconds (**provisional** marks), and `Result: PASS`. The tool prints the rows, the length of the
  recording, "Tool position moved up to ... mm (limit 2 mm)." and "Joint angle changed up to ...
  deg, joint N (limit 0.2 deg)." The recording must hold only time in drag mode: start it after the
  toggle is on and stop it before the toggle is off.
- **Write down:** the whole output.
- **If not:** `Result: FAIL`: the payload's centre or mass is probably wrong for this gripper (an
  open question of `PLAN.md`). Drag mode is already off (step 3): save diagnostics, upload. Do
  not change the payload on your own: it makes the motion calibration of Phase 3 a calibration of
  another setup; the dashboard then says at its next start that the calibration cannot be used, and
  Phase 3, checks 22 and 23, are repeated with the new values (Prepare, step 5). The person
  leading the test decides. A refusal gives no verdict: "Drag mode was not on for the whole
  recording (line N)." (start the recording after the toggle is on and stop it before it is off),
  "The recording covers ... s; 10 s are needed." (wait 12 seconds), "The recording has a gap of ...
  s at line N; record again." Record again, from step 1 (drag mode on with a hand on the arm);
  the other messages are in `docs/troubleshooting.md`, section 10.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 12. The rules that end drag mode by themselves, and Take Over

**Where everyone is:** operator: one hand on the mouse, the other on the arm at the forearm or
wrist from before drag mode is turned on until it has ended and the arm has been seen to hold, then
that hand comes off the arm, you step back out of its reach, and it goes to the E-stop before every
jog; second person: on the E-stop for the whole check; who is inside the arm's reach: your hand on
the arm while drag mode is on, nobody during a jog.

One at a time. Second person at the E-stop for all of it. A hand on the arm (at the forearm or
wrist) each time drag mode is on, put there before you confirm, and kept there until drag mode
has ended and the arm has been seen to hold. Then that hand comes off the arm, you step back out
of its reach, and the hand goes to the E-stop; only then is a jog of this check pressed.

- **Robot changes. The arm is free to move, and it moves by jog.** Open the second browser tab of
  steps 4 and 5 (`http://localhost:8000`) beforehand, before drag mode is first turned on, and
  come back to the first tab.
- **Do:**
  1. **The limit margin.** With the Status panel in view, choose a joint that has at least 30
     degrees to one of its limits: J1 or J6 if you can (neither carries the weight of the arm, so
     the joint does not fall towards its limit under your hand). If its limit is far away, jog it
     first at 5 % to about 30 to 40 degrees from the limit (hands as for a go-to: nobody touches
     the arm). Put a hand on the arm and turn drag mode on. Move that joint by hand towards the
     limit, **slowly** (at most a few degrees a second near the end), until drag mode ends by
     itself. Keep the hand on the arm until it has been seen to hold.
  2. After 1, with that joint still at its margin: take your hand off the arm, step back out of
     its reach, and put that hand at the E-stop. Press the joint's jog button in the outward
     direction (towards the limit) briefly. Then put a hand on the arm again, press **Turn drag
     mode on** and confirm (it must be refused; if drag mode starts after all, the arm is free:
     keep the hand on it, turn drag mode off, keep the hand on it until it holds, save
     diagnostics and stop). Take your hand off the arm again, step
     back, hand at the E-stop, and jog the joint inward with a short hold at 5 %. Then put a hand
     on the arm, press **Turn drag mode on** and confirm again, and turn it off; keep the hand on
     the arm until it holds.
  3. Take your hand off the arm, step back out of its reach, and put that hand at the E-stop. Jog
     the joint well inward. Put a hand on the arm, turn drag mode on, and press **Release
     control** (Control panel) while drag mode is on. Keep the hand on the arm until drag mode has
     ended and the arm holds. Then press **Take control**.
  4. Hand on the arm, turn drag mode on again. Go to the second browser tab (the one you opened
     beforehand) and press **Take Over** in it. Look at both tabs. Then, in the first tab, turn
     drag mode off; keep the hand on the arm until it holds.
  5. Hand on the arm, turn drag mode on again, and **close the first tab** (the one that holds
     control). Watch the second tab for about 10 seconds, the hand still on the arm, until drag
     mode has ended and the arm holds. Then press **Take control** in it. Take your hand off the
     arm and step back out of its reach. Checks 13 and 14 are done in this second tab.
- **You must see:** in 1 drag mode turns off at the limit margin (3 degrees inside the limit unless
  you changed `joint_limit_margin_deg`) with the Log notice "Drag mode was turned off because J{n}
  reached its limit margin. Jog it back inward." and no Stop; the arm holds. In 2 the outward jog is refused ("Joint N is at its limit in that direction."), **Turn drag mode
  on** is refused with "Joint {n} is outside its limit margin. Jog it inward before turning on drag
  mode.", the inward jog works, and drag mode then starts. In 3 drag mode turns off within about half a second of
  the release with the notice "Drag mode was turned off because no browser tab holds control."
  and "Take control" works. In 4 **Take Over is refused** in the second tab with "drag mode is on:
  end it in the tab that has control, or press Stop"; drag mode stays on, control stays with the
  first tab, the arm does not stop or jump, Stop is not set, and the Log shows no command because
  of it (no `StopDrag()`, no `ResetRobot()`, no `DisableRobot()`). In 5, after the five seconds the
  server waits for a tab that may come back, drag mode turns off with the same notice as in 3, and
  Take control (or Take Over) in the second tab then works.
- **If not:** an outward jog in 2 that moves the joint: let go at once; it is a failure: save
  diagnostics and stop. A Take Over that succeeds in drag mode, or that stops the arm, is a
  failure: save diagnostics and stop. Drag mode that does not end in 1, 3 or 5, or a Stop set by
  any of them: press Stop if you have not, save diagnostics and stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 13. Stop while drag mode is on

**Where everyone is:** operator: one hand on the mouse, which lets go of it once drag mode is on
and takes it again for Clear Stop, the other on the arm at the forearm or wrist from before drag
mode is turned on until drag mode has ended and the arm has been seen to hold, when it comes off
the arm and you step back out of its reach (in part 13a the same hand holds the wrist and presses
the arm's own button); second person: at the mouse to press Stop, the other hand on the E-stop; who
is inside the arm's reach: your hand on the arm, only while it is there.

- **Robot changes. The arm is free to move.** The second person presses the dashboard's Stop; you
  keep a hand on the arm; **the second person's other hand stays at the E-stop**.
- **Do:** put a hand on the arm (at the forearm or wrist), turn drag mode on, hold the arm still,
  and have the second person press **Stop**. Keep your hand on the arm until drag mode has ended
  and the arm has been seen to hold. Take your hand off the arm and step back out of its reach.
  Then press **Clear Stop**, and right after it **Save diagnostics**.
- **You must see:** drag mode ends and the arm holds where it is (the controller leaves drag
  mode), the top bar reads "Stopped. Press Clear Stop to allow motion again.", the Stop status
  names "Stop was pressed" and ends with "The arm is at rest". The Log shows `StopDrag()` as the first command after the Stop
  and **no `ResetRobot()`**. A second `StopDrag()` may follow the first: write it down. After
  Clear Stop the top bar reads "Ready." and the toggle reads **Turn drag mode on**. Stop can be
  pressed from a tab that does not hold control as well, if you try it.
- **Write down:** how long after the press the arm held. If you can open the zip: in
  `robots\cr3\exchanges.jsonl` the line whose `command` is `StopDrag()` (and `ResetRobot()` or
  `DisableRobot()`, if one was sent): its `connection` (`dashboard-stop-...` is the reserved Stop
  connection), its `outcome` (`reply`, `timeout`, `closed` or `send_failed`) and its reply time,
  `t_done_ns` minus `t_send_ns` divided by 1,000,000 (milliseconds). Also whether any line of
  that file has the outcome `timeout` while a later line, on the same or the other connection, has
  a `reply` (the controller silent on one command and answering the next). The reviewer reads
  them if you cannot.
- **If not:** if the Log shows `ResetRobot()` or `DisableRobot()`, or the red full-page message
  "Press the emergency stop button" appears, the controller did not leave drag mode when asked:
  the second person presses the **physical E-stop**; save diagnostics, stop the phase. The cause
  "drag mode did not turn off when the dashboard asked" is the same failure. The notice "Drag mode
  came on while Stop was set; the Stop sequence runs again.": write it down; keep your hand on the
  arm until the page says "Drag mode is off." (if your hand is already off the arm, the second
  person presses the physical E-stop instead). The notice "Drag mode is on although Stop is set
  and the dashboard could not turn it off. Use the physical E-stop.": the second person presses
  the physical E-stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

**13a. Optional, only with the owner's go-ahead today: the arm's own drag button under a latched
Stop.** The maker's guide says the buttons at the end of the arm do not work in TCP/IP mode. This
part finds out whether one of them can still turn drag mode on while the dashboard's Stop is set
on an enabled arm. The dashboard never sends this: it is a press of the arm's own button, a new
action at the robot. Without the go-ahead, write "not done" for 13a and go on to check 14. Do it
only if the drag button can be reached with the hand at the wrist without touching the gripper;
otherwise write "not done" and why.

- **Robot changes. The arm may become free to move.** The arm is enabled and "Ready." after check
  13, drag mode off. The second person at the E-stop, as for check 13.
- **Do:**
  1. Press the dashboard's **Stop** once. Wait until the top bar reads "Stopped. Press Clear Stop
     to allow motion again." and the Stop status ends with "The arm is at rest". The arm stays
     enabled (Stop does not disable an arm at rest).
  2. Put one hand on the arm at the wrist, beside the drag button. With that hand press the button
     once, briefly, and keep the hand on the arm. Watch the arm and the page for 10 seconds.
  3. When the arm holds and the page shows drag mode off, or it never came on, take your hand off
     the arm and step back out of its reach. Press **Save diagnostics**, then **Clear Stop**.
- **You must see:** one of two outcomes, and either is the result: (a) nothing changes: the arm
  stays stiff under your hand, and the Log shows no new command and no notice about drag mode; or
  (b) the arm gives under your hand (drag mode came on), the Log shows the notice "Drag mode came
  on while Stop was set; the Stop sequence runs again." and a `StopDrag()`, and the arm holds again
  within a second or two.
- **Write down:** which of the two happened; in (b), how long the arm was free and every notice
  shown.
- **If not:** the arm gives under your hand and does not hold again within a few seconds, or the
  notice "Drag mode is on although Stop is set and the dashboard could not turn it off. Use the
  physical E-stop." appears: the second person presses the **physical E-stop** at once; keep your
  hand on the arm until it holds; save diagnostics, and stop the phase.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 14. A point taught in drag mode

**Where everyone is:** operator: one hand on the mouse, the other on the arm at the forearm or
wrist while drag mode is on and until the arm holds after it is turned off, then it comes off the
arm, you step back out of its reach, and that hand is on the E-stop for the jogs and the go-to;
second person: on the E-stop while drag mode is on, not needed after; who is inside the arm's
reach: your hand on the arm while drag mode is on, nobody during the jogs and the go-to.

- **Robot changes. The arm is free to move, then it moves.** Second person at the E-stop during
  drag mode; during the jogs and the go-to your hand is at the E-stop and theirs may rest.
- **Do:**
  1. Put a hand on the arm (at the forearm or wrist), turn drag mode on and move the arm by hand
     to a new place `C`, away from `A` and `B`, clear of everything. Keep still. Type `C` in
     **Point name**, press **Save**, **Save point** (saving is allowed in drag mode when the arm is
     at rest). If saving is refused because the arm is not at rest, press **Cancel**, turn drag
     mode off (the arm holds where your hand left it) and save then.
  2. Turn drag mode off (if it is still on) and keep the hand on the arm until it holds.
  3. Take your hand off the arm, step back out of its reach, and put that hand at the E-stop.
     Then jog one joint by 10 degrees away at 5 %. Check the joint path to `C` and run it (**Hold
     to run** to the end).
  4. **The pose for the gripper checks** (checks 19 to 22 are done with the arm disabled there).
     Jog at 5 %, one hand on the mouse and the other at the E-stop, until the tool points straight
     down with the jaw tips about 5 cm above the table where the box will stand (or, if the
     object is to stand on the table, the jaw tips about 1 cm above it, so that the object will
     stand between the jaws once they are open), clear of everything else.
     Then press **Disable** and wait for "disabled".
- **You must see:** the row `C` with the badge "arm is here" when it was saved; its angles are
  where your hand left the arm (to 0.1 deg, from the Status panel); the go-to arrives at `C`
  ("Arrived (within x deg)."); at the end the top bar reads "The arm is disabled; its brakes are
  on."
- **If not:** a point that is not where the hand left the arm, or a go-to that does not arrive:
  save diagnostics and stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

The gripper checks that follow are done with the arm **disabled** (step 4 of check 14), because
Connect gripper is accepted only while the arm is disabled or enabled but not claimed by this
dashboard, and because nothing in checks 15 to 19 needs the arm to move. A disabled arm cannot be
moved: the pose of step 4 is the pose of the grasp in check 19.

#### 15. Connect gripper: the first Modbus command this robot receives from the dashboard

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

**Do this check only with the go-ahead of the person leading the test, in the current session.**
`ModbusCreate` changes the controller's state: it is the first command of this kind the dashboard
sends to this robot.

- **Robot changes.** The arm is disabled and at rest. Hand near the E-stop. Nothing between the
  jaws. The jaws do not move in this check.
- **Do:** press **Connect gripper** (a mouse click). Wait. Then press **Save diagnostics**.
- **You must see:** within 10 seconds the note "Connecting to the gripper." and then the button
  gone and Connection reading "ok". The Log shows `ModbusCreate(127.0.0.1,60000,1,1)` and its
  reply (an index from 0 to 4), then `GetHoldRegs(n,512,3,U16)`, `GetHoldRegs(n,257,1,U16)`,
  `GetHoldRegs(n,259,1,U16)` and `GetHoldRegs(n,769,1,U16)`, with the replies, and nothing else:
  no `SetHoldRegs`, no drag command. The rows Homed, Grip, Opening, Target and Force (%) show
  values; the jaws do not move; the arm's state is unchanged ("The arm is disabled; its brakes are
  on."). The poll `GetHoldRegs(n,512,3,U16)` then repeats on its own about twice a second without
  filling the Log (a repeated identical reply is listed once).
- **Write down:** the index returned; whether `ModbusClose(...)` lines came before it (a cleanup
  was needed: other software had left connections open); the value shown for Homed; the force
  shown. **The gripper's values as it was found, before the dashboard wrote anything:** from the
  Log, the value in braces in the reply to `GetHoldRegs(n,257,1,U16)` (register 257, the force),
  to `GetHoldRegs(n,259,1,U16)` (register 259, the target) and the third value in the reply to
  the first `GetHoldRegs(n,512,3,U16)` (register 514, the opening), and what the rows Force (%),
  Target and Opening show. If you can open the zip: in `robots\cr3\end_effector.json` the `duration_ms` of the
  `exchanges`: the median (pass mark, **provisional**: at most 50 ms) and the largest (at most
  200 ms). The reviewer reads them if you cannot.
- **If not:** Connection reading "failed" with one of the reasons: the note under the button says
  what to do (`docs/troubleshooting.md`, section 10). **Stop here for the gripper checks:** they
  cannot pass, the dashboard sends nothing more to the gripper by itself, and pressing Connect
  gripper again is another Modbus command that needs the go-ahead again. If the page says the
  dashboard reconnected to the robot, write that down. If the note reads "The gripper does not
  answer. Check its cable and that the arm is powered, then press Connect gripper.", write down
  exactly the Log line of the first `GetHoldRegs(...)` after the `ModbusCreate` and its reply (or
  that none came): the review needs to know whether only the first request after a
  `ModbusCreate` fails. Save diagnostics and upload.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 16. The first Modbus write, which moves nothing

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** The arm is disabled and at rest. Nothing between the jaws. Hand near the E-stop.
- **Do:** look at the **Force (20 to 100 %)** box: it shows the force the gripper reported. Press
  **Apply** without changing it. (If the box shows a number outside 20 to 100, or is empty, **write it down**
  and type 20 instead, then press **Apply**: it is still a setting that moves nothing.)
- **You must see:** the Log shows one `SetHoldRegs(n,257,1,{f},U16)` and then
  `GetHoldRegs(n,257,1,U16)` with the same value f. The jaws do not move; Force (%) reads f; no
  other `SetHoldRegs`.
- **If not:** the gripper says "The gripper did not accept a setting. Press Connect gripper to try
  again." (`write_not_verified`): it answered with another value than was written. Write down the
  Log lines; do not press Connect gripper again without the go-ahead. If the jaws move, press the
  physical E-stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 17. Home the gripper, and look at the jaws

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes. The jaws move.** Nothing between the jaws, hands and sleeves away. Hand near
  the E-stop.
- **Do:** press **Home**. Read the dialog: "Home the gripper? The jaws will open fully. Anything it
  is holding will be released." Press **Home the gripper**. Time it. **Look at the jaws.**
- **You must see:** "Homing." and Home, Open and Close greyed out meanwhile; the Log shows
  `SetHoldRegs(n,256,1,{1},U16)` and then `GetHoldRegs(n,256,1,U16)` and `GetHoldRegs(n,512,3,U16)`
  about ten times a second; the jaws open fully (the maker says a full stroke takes at most 0.7
  seconds); Homed reads "yes"; Opening reads 950 or more (the page shows the opening, whichever way
  the register runs); Grip reads "at its target, holding nothing". **Check by eye that the jaws
  are open** before you press anything else.
- **Write down:** how long Home took from the press until "Homing." went away; the Opening shown;
  whether the Log showed register 256 reading 1 at all (the reviewer reads it from the zip).
- **If not:** the page says "The gripper's position register runs the other way from the
  configuration. Open and Close stay locked. Check the jaws by eye. Do not press anything else:
  stop the gripper checks, save diagnostics and report it." Look at the jaws and press nothing
  else in the Gripper panel. Stop the gripper checks, save diagnostics and report it, with what you
  saw: the jaws **open** or **closed**. Do not change `open_at_1000` yourself. If the jaws were
  **open**, the register runs the other way from the configuration: that is the one case in which
  `open_at_1000` is changed, and the decision is not made at the bench. The review reads the
  diagnostics, and the person leading the test decides; if they decide to change it, you change it
  as they tell you, with the dashboard closed, and then press Connect gripper (with its go-ahead)
  and Home again, with nothing between the jaws, before check 18. If the jaws were **closed**, the gripper
  homed by closing: nothing in the configuration changes that; do as in the next sentence.
  **If the page says Homed "yes" but the
  jaws are visibly closed**, the gripper homed by closing although it reported opening: do not
  press Home, Open, Close or the slider again, stop the gripper checks, save diagnostics and
  report it (the dashboard's protection against homing by closing does not hold for this
  gripper). Changing `open_at_1000` cannot change the direction in which the gripper homes. Other
  home failures ("The gripper is
  set to home by closing ...", "The gripper refused the homing command.", "The gripper did not
  start homing.", "Homing did not finish in ... seconds.", "The gripper stopped ... instead of an
  end of its travel. Remove anything between the jaws and home again.", "The gripper stopped
  answering while it was homing."): write down the exact text and the Log lines; do not press Home
  more than once more; `docs/troubleshooting.md`, section 10.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 18. Open, Close and the slider, with nothing between the jaws

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes. The jaws move.** Nothing between the jaws. Hand near the E-stop.
- **Do:** press **Close**, wait until the jaws have stopped, press **Open**. Drag the slider to
  about half and let go. Press the Tab key until the focus is on **Close** and press Space and
  then Enter, and press an arrow key with the focus on the slider.
- **You must see:** the jaws follow: closed at 0, open at 1000. Opening and Target show the value
  and **match what you see** (closed when it reads about 0, open when it reads about 1000); Grip
  reads "moving" and then "at its target, holding nothing"; the Log shows
  `SetHoldRegs(n,259,1,{p},U16)` each followed by `GetHoldRegs(n,259,1,U16)`, with p equal to the
  opening (or 1000 minus it if `open_at_1000` is `false`); while the slider is dragged at most
  four moves a second are sent, and the last value once on release; keys do nothing and send
  nothing. No `SetHoldRegs` with any register but 259.
- **If not:** an opening that does not match the jaws: do not press Open, Close or the slider
  again, stop the gripper checks, save diagnostics and report it. Do not change `open_at_1000`:
  after a Home that passed with the jaws seen open, it already agrees with the register. Jaws that
  move without a press: E-stop. A message under the buttons (for example "The
  gripper has not been homed. Home it first.") says what the dashboard needs.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 19. Grasp an object, at the lowest force

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop whenever Open,
Close or Apply is pressed, and, while the jaws are still, your hands touch only the box and the
ruler, never between the jaws; second person: not needed; who is inside the arm's reach: nobody
while the jaws can move, and only your hands on the box or the ruler while they are still.

- **Robot changes. The jaws move.** The arm is disabled, in the pose of check 14, step 4: the
  tool points straight down, the jaw tips about 5 cm above the table (or about 1 cm above it, for
  an object that stands on the table). Nobody holds the object: it stands between the jaws by
  itself. Both hands away from the gripper and one near the E-stop before you press Open and
  Close. The soft, worthless object is ready, with the box or block and the ruler.
- **Do:** with both hands away from the gripper, press **Open** and wait until the jaws have
  stopped. Stand the object between the open jaws so that it stays there by itself: on a box or a
  block under the jaws, as high as the object needs to stand well up between the jaws (or on the
  table, if the jaw tips are about 1 cm above it). Push the object with the ruler until it stands
  centred between the jaws, so that the first jaw to touch it does not push it off the box. Your
  hands touch only the box, or push the object into place with the ruler; they never reach
  between the jaws. Take both hands away from the gripper, put one hand near the E-stop, type 20
  in the **Force** box, press **Apply**, then press **Close**.
- **You must see:** Force (%) reads 20; the jaws close on the object and stop; Grip reads "holding
  an object"; Opening reads the object's width (more than 0); the Log shows the notice "The
  gripper caught an object." and no other `SetHoldRegs` than the one for 257 and the one for 259.
- **Write down:** the Opening shown, and what you saw (check 20 shows whether the object stays
  held once the box is taken away).
- **If not:** Grip reading "at its target, holding nothing" with the object between the jaws, or
  "the object was lost" while the jaws hold it: write it down; the gripper's report is what this
  check records (open question). If the jaws crush the object or you see damage: E-stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 20. The object stays held through a go-to, Stop, Clear Stop, Disable and Enable

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop from the moment the
box is out, and while you slide the box out (the arm disabled) your hands touch only the box, never
under the object or between the jaws; second person: not needed; who is inside the arm's reach:
nobody once the box is out.

**Do this only with the object held and the soft, worthless object only.**

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The arm may carry the object
  a short way: the reach must be clear.
- **Do:**
  1. With the arm still disabled: if the object stands on a box or block, slide the box out from
     under it, sideways (touch only the box; your hands never go between the jaws or under the
     object); if it stands on the table, leave it there. Take both hands away from the arm and
     the gripper, one hand at the E-stop.
  2. Press **Enable** and confirm; wait for "Ready." Check that **Dashboard move speed** reads
     5 %. One hand on the mouse, the other at the E-stop: raise the object about 10 cm clear of
     the table with Cartesian steps upward or short jogs at 5 % (as in Phase 3).
  3. Check the joint path to `A` and hold **Hold to run** to the end, watching the Gripper panel.
  4. Press **Stop**, then **Clear Stop**. Press **Disable** and wait for "disabled". Press
     **Enable** and confirm, wait for "Ready.". Press **Save diagnostics**.
- **You must see:** the object stays held through all of it: Grip reads "holding an object" before and
  after each step. While the arm moves the Gripper panel says "The gripper is not read while the
  arm moves." and the Log shows no Modbus command during the move; after it the readings return
  within about a second. **The Log shows no `SetHoldRegs` at all in this check:** neither Stop,
  Clear Stop, Disable nor Enable ever moves or opens the gripper. Connection stays "ok" through
  Disable and Enable (unless the robot closes the connection at Disable: see "If not"), and no
  `ModbusCreate` or `ModbusClose` appears.
- **Write down:** the Log lines of Stop, Clear Stop, Disable and Enable, and whether the
  connection dropped at Disable. If you can open the zip: in `robots\cr3\exchanges.jsonl` the
  line whose `command` is `DisableRobot()`: its `connection` (`dashboard-1`, `dashboard-2` ...),
  its `outcome` (`reply`; `closed` if the robot closed the connection; otherwise `timeout` or
  `send_failed`) and its reply time, `t_done_ns` minus `t_send_ns` divided by 1,000,000
  (milliseconds); and whether the lines after it carry a higher connection number (a new
  connection). With the reserved Stop connection in use, write down the connection names of the
  last lines before `DisableRobot()` and of the first lines after it, for both `dashboard-N` and
  `dashboard-stop-N`: whether the robot closes every dashboard connection at Disable or only the
  one that sent it. Also whether any line has the outcome `timeout` while a later line, on the
  same or the other connection, has a `reply`. The reviewer reads them if you cannot.
- **If not:** if at Disable the Log shows the dashboard's link to the robot going down and coming
  back, and the Gripper panel's note reads "The connection to the robot was interrupted, so the
  gripper is no longer connected. Press Connect gripper.", that is the reported behaviour of
  `DisableRobot()` (the controller closes the connection): write it down and go on. The Gripper
  panel's rows then read "-" until the gripper is connected again; watch the object instead: it
  must stay held. In check 21, press **Connect gripper** (go-ahead) with the arm disabled before
  you close the dashboard; Homed must read "yes" without a Home. Otherwise: a `SetHoldRegs` in the
  Log, an object that drops, or Connection falling back to "not connected" without a power-off or
  a lost link: save diagnostics and stop. A gripper that fails (Connection "failed") while the arm
  is enabled can cost the session (the dashboard reconnects to the robot and Enable is needed
  again): write down what the page said.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 21. Close the dashboard with an object held, start it again

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

- **Robot changes.** Press **Disable** and wait for "disabled". The object is held. Hand near the
  E-stop. If the Gripper panel now reads that the connection to the robot was interrupted (as in
  check 20, "If not"), press **Connect gripper** (go-ahead) with the arm disabled; Homed must read
  "yes" without a Home. Press **Save diagnostics** (it holds the reply to this `DisableRobot()`:
  write down the same as in check 20). Write down the master index of the last Connect gripper
  (check 15, or the one just pressed).
- **Do:** close the dashboard (the console window). Start it again (`scripts\start.bat`) and open
  the page. Look at the Gripper panel and the Log for two minutes. Then press **Connect gripper**
  (the go-ahead of check 15 covers it for this check; if you are unsure, ask). Write down the
  index returned.
- **You must see:** the object stays held throughout. After the start the panel reads "The
  gripper is not connected. Nothing is sent to it until Connect gripper is pressed." and **the Log
  shows no Modbus command until you press it**. After the press Connection reads "ok", **Homed
  reads "yes" without a new Home** (the gripper reported itself initialised and the confirmation
  of check 17 in `data\state\end-effector\cr3.json` matches the configuration), and no
  `SetHoldRegs` appears. The object is still held.
- **Write down:** the index returned now and the one before the close. The same index means the
  dashboard released its connection when it was closed; a higher one means an old connection was
  left in the controller (the cleanup frees them once all five are taken).
- **If not:** Homed "no" after Connect: write it down (the gripper lost its initialisation or the
  confirmation file does not match); Home would release the object. Do not press Home with the
  object held unless you mean to drop it onto something soft.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 22. Open: the object is released

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for Open (and, in
part 22a, to press and release the E-stop), and, while the pad is slid in, your hands touch only
the box and the pad, never under the object or between the jaws; second person: not needed; who is
inside the arm's reach: nobody once the pad is in place.

- **Robot changes. The jaws move.** The arm is disabled at `A` (check 20), the object held in the
  jaws at that height. Put the soft pad on a box (or a stack of them) under the object, sliding
  it in from the side, so that the object falls only a short way onto it (touch only the box and
  the pad; never put a hand under the object or between the jaws). Then both hands away from the
  gripper, one near the E-stop.
- **Part 22a comes first, if the owner has given its go-ahead today** (below). Without it, write
  "not done" for 22a and go on with "Do".
- **Do:** press **Open**. (If part 22a left Homed reading "no", press **Home** instead and confirm:
  it opens the jaws fully and releases the object over the pad.)
- **You must see:** the jaws open and the object is free; Grip reads either "the object was lost"
  or "at its target, holding nothing", as the gripper reports; the Log may show the notice "The
  gripper dropped an object." **Write down which** of the two readings you saw.
- **If the arm does anything else:** the list in "Rules for the whole phase".

**22a. Optional, only with the owner's go-ahead today: the physical E-stop while the gripper holds
the object.** Whether the E-stop cuts the gripper's power, and whether a held object then stays
held, only this robot can show. The arm is already disabled; the new action at the robot is an
E-stop press with the gripper connected and holding.

1. Raise the pad until it is about 2 cm under the object: more boxes under it, slid in from the
   side; touch only the boxes and the pad, never under the object or between the jaws. Then both
   hands away from the gripper, one on the E-stop.
2. Press the **physical E-stop**. Watch the object and the jaws for 10 seconds. Read the Gripper
   panel (Connection, Grip) and the top bar.
3. Recover as in Phase 2, check 11, but without Enable: release the physical E-stop as its label
   shows, press **Clear Errors**, then, with your hands away from the gripper and one on the
   E-stop, press **Power On** and wait for "disabled". (What the gripper does when its power comes
   back is not known either: keep away from it.)
4. The Gripper panel then says "The arm was powered off, so the gripper is no longer connected.
   Press Connect gripper when the arm is powered." Press **Connect gripper** (the go-ahead of 22a
   covers it) with the arm disabled, and read Homed and Grip. Then go back to "Do" above.

- **You must see:** either the object stays held through all of it (Grip reads "holding an object"
  after Connect) or it falls onto the pad: either is the result. The arm does not move.
- **Write down:** whether the object stayed held or fell, and when; what the Gripper panel showed
  after the E-stop (Connection, Grip) and after Connect (Homed, Grip); whether the jaws moved at the
  E-stop, at the release or at Power On (row B61 of "Questions only this robot can answer").
- **If not:** Clear Errors fails after the release with an alarm still listed, or Power On does not
  end at "disabled": save diagnostics and stop, as in Phase 2, check 11. Jaws that move by
  themselves: keep away from them, save diagnostics and report.

#### 23. A normal work session without DobotStudio Pro

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop and away from the
arm and the gripper whenever the arm is enabled or the jaws can move, and on the arm at the forearm
or wrist only while drag mode is on in step 4, when it comes off the arm before any jog, step or
go-to; second person: on the E-stop for step 4, not needed for the rest; who is inside the arm's
reach: nobody, except your hand on the arm in step 4 while drag mode is on.

- **Robot changes. The arm moves. The jaws move.** One point is taught in drag mode, where the arm
  is free to move: **the second person stands at the physical E-stop for that point**, and you do
  not teach it without them. In drag mode hold the arm at the forearm or wrist, never at the
  gripper; do not press Open, Close or the slider while your hand is on the arm; and that hand
  comes off the arm, you step back out of its reach, and the hand goes to the E-stop before any
  jog, step or go-to (step 4 says when). Whenever the arm
  is enabled or the gripper may move and you are not in drag mode, your hands are away from the
  arm and the jaws, one on the mouse and the other at the E-stop. Every motion with the jaws near
  the table is a linear path or a jog, never a joint path: a joint path between two poses a few
  centimetres above the table can dip into the table or the object. Speed 5 %.
- **Do:** with DobotStudio Pro closed since the mode switch, a normal short session from start to
  finish in the dashboard alone, in this order:
  1. Close the dashboard (the arm is disabled at `A`, the jaws open over the object on its pad).
     Slide the box with the pad and the object out from under the gripper, sideways, without
     reaching between the jaws. Stand the soft object on the table where the first point will be,
     clear of the arm, so that it stays there by itself.
  2. Start the dashboard and open the page. Press **Connect gripper** (go-ahead) while the arm is
     still disabled: Connect gripper is accepted only while the arm is disabled (or enabled but
     not by this session). Homed reads "yes"; if it reads "no", press **Home** as in check 17,
     with nothing between the jaws. Both hands away from the gripper, one at the E-stop: press
     **Open**.
  3. Press **Enable** and confirm; set **Dashboard move speed** to 5 %. Jog the arm until the
     tool points straight down with the open jaws about 10 cm above the object. Save the point
     `above-pick`. Then lower the tool with Cartesian steps downward or short jogs at 5 % until the
     open jaws stand around the object without touching it or the table. Save the point `pick`.
     Raise the tool again by about 10 cm with steps upward or jogs.
  4. With the second person at the E-stop, put a hand on the arm (at the forearm or wrist), turn
     drag mode on, and move the arm by hand to a clear place over the table, the tool pointing
     down, the jaws about 10 cm above where the object is to be put down. Keep still and save the
     point `above-place` (if saving is refused because the arm is not at rest, press **Cancel**,
     turn drag mode off (the arm holds where your hand left it) and save then). Turn drag mode off
     if it is still on and keep your hand on the arm until it holds. Take your hand off the arm,
     step back out of its reach, and put that hand at the E-stop. Lower the tool with Cartesian
     steps downward or short jogs at 5 % until the jaws are a few centimetres above the table, and
     save the point `place`. Raise the tool again by about 10 cm with steps upward or jogs.
  5. Check the joint path to `above-pick` and hold **Hold to run** to the end. Check the linear
     path to `pick` and hold **Hold to run** to the end. Hands away, one at the E-stop: press
     **Close**. The jaws close on the object.
  6. Check the linear path to `above-pick` and hold **Hold to run** to the end. Check the joint
     path to `above-place` and hold it to the end. Check the linear path to `place` and hold it to
     the end. Hands away, one at the E-stop: press **Open**: the object is put down. Check the
     linear path to `above-place` and hold it to the end: the jaws rise clear of the object.
     If a linear path is refused, write down the code and use Cartesian steps or short jogs at 5 %
     instead, never a joint path.
  7. Press **Disable** and wait for "disabled". Press **Save diagnostics**. Close the dashboard.
     Take the object off the table.
- **You must see:** the session completes with every step done on the page, no step needing
  DobotStudio Pro, no fault, no Stop set that you did not press; the object is grasped at `pick`
  and put down at `place`. **Write down** anything that forced you to leave the dashboard. The
  reviewer reads from the zip of step 7 how long the gripper's polls took while drag mode was on in
  step 4 (row B63 of "Questions only this robot can answer"); nothing more is done at the arm for it.
- **If not:** a step that needs DobotStudio Pro: write down which and why; never open DobotStudio
  Pro while the dashboard runs (press Disable, close the dashboard first). A fault, a Stop you did
  not press, or a refusal you do not understand: save diagnostics and stop.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 24. The server killed while drag mode is on (only with the go-ahead of the person leading the test)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop for the jog into
the pose, then on the arm at the forearm or wrist from before drag mode is turned on until Stop has
ended drag mode after the restart and the arm has been seen to hold, when it comes off the arm and
you step back out of its reach; second person: on the E-stop for the whole check; who is inside the
arm's reach: your hand on the arm, only while it is there.

The dashboard cannot end drag mode if it is killed: this check records what the arm then does
(`PLAN.md` open question). Nobody knows yet what this arm does in drag mode with no server: it may
stay compliant (it moves under any push and may sink if the payload is wrong), or something else.
**Do not do it without the go-ahead in the current session.**

- **Robot changes. The arm is free to move.** The arm is enabled, "Ready.", in a pose where
  nothing can be hit if it sinks. **The second person stands at the physical E-stop for the whole
  check.** Nobody touches the arm before drag mode is turned on in step 2: the jog of step 0 is
  done with one hand on the mouse and the other at the E-stop. From the moment drag mode is on,
  your hand stays on the arm (at the forearm or wrist) until Stop has ended drag mode after you
  have started the dashboard again and the arm has been seen to hold; then it comes off the arm.
- **Do:**
  0. Close the dashboard if it is running (the arm disabled). Start it with
     `scripts\start.bat --no-restart` in a Command Prompt in the `cr3-dashboard` folder (as in
     Phase 3, "Before the first motion", part B, step 1): without
     `--no-restart` the launcher starts a killed server again by itself after 2 seconds, in the
     middle of this check. Open the page. Press **Enable** and confirm, and wait for "Ready.". Set
     **Dashboard move speed** to 5 %. If the arm is not in a pose where nothing can be hit if it
     sinks (the tool well above the table, nothing under the arm), jog it into one at 5 %, one
     hand on the mouse and the other at the E-stop.
  1. Before turning drag mode on: open a second Command Prompt in the `cr3-dashboard` folder,
     beside the browser, run `type data\state\server.json` and read the number after `"pid"`.
     Type `taskkill /F /PID` followed by that number, and **do not press Enter yet**.
  2. Then, hand on the arm, turn drag mode on and confirm with the other hand. Click in the second
     Command Prompt and press Enter.
  3. Keep the hand on the arm and watch it (the cases below). Wait about 10 seconds (the first
     window, the one you started the dashboard in, says "The dashboard server stopped
     unexpectedly (exit code ...). It was not restarted."), then close it and start the dashboard
     (`scripts\start.bat`), open the page and read the top bar.
  4. Press **Stop**. When drag mode has ended and the arm has been seen to hold, take your hand
     off the arm and step back out of its reach. Then **Clear Stop** and **Disable**.
- **What the arm may do while the server is dead, and what to do:**
  - It moves or sinks by itself, it pulls against your hand, or you are in any doubt: the second
    person presses the **physical E-stop** at once. Do not go on with the check; once you have
    started the dashboard again, save diagnostics and report.
  - It moves only where your hand pushes it (still in drag mode): keep the hand on it and go on
    with step 3.
  - It no longer moves under your push (the controller left drag mode by itself): write it down,
    keep the hand on it, and go on with step 3; the page then shows another state than the one
    below: write down what it says, take your hand off the arm and step back out of its reach,
    then press **Disable** (the arm drops a little when its brakes engage), and stop there.
- **You must see:** after the start, if the arm is still in drag mode, the page says "The arm is in
  drag mode that this dashboard session did not start. Press Stop to turn drag mode off." (the
  state is "external control" and the note in the Points panel is the same). Stop ends drag mode:
  the Log shows `StopDrag()` and no `ResetRobot()` (a second `StopDrag()` may follow the first:
  write it down); the arm holds; Clear Stop returns to the state the top bar then says; the arm is
  disabled at the end.
- **Write down:** what the arm did while the server was dead (moved only under your push, sank,
  drifted, stiffened, anything else), and how long you waited.
- **If not:** a Stop that does not end drag mode (the page still shows drag mode, or the Stop
  status shows "Sent a reset to the robot"): the second person presses the physical E-stop; save
  diagnostics; stop the phase. The notice "Drag mode is on although Stop is set and the dashboard
  could not turn it off. Use the physical E-stop.": the second person presses the physical E-stop.
  The notice "Drag mode came on while Stop was set; the Stop sequence runs again.": write it down;
  keep your hand on the arm until the page says "Drag mode is off." (if your hand is already off
  the arm, the second person presses the physical E-stop instead).
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 25. The gripper's cable unplugged (only with the go-ahead of the person leading the test, and only if the person leading the test chooses)

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, except while it
unplugs or plugs the gripper's cable at the flange, never between the jaws; second person: not
needed; who is inside the arm's reach: your hand at the cable, only while you unplug or plug it,
with the arm disabled.

This records what the controller does when the gripper does not answer. Do it with the arm
**disabled**, and only if the person leading the test agrees that the cable may be unplugged while
the arm is powered.

- **Robot changes.** Arm disabled, at rest. Hand near the E-stop. Nothing between the jaws.
- **Do:** if the dashboard is not running (check 24 was left out), start it (`scripts\start.bat`)
  and open the page. If Connection does not read "ok" (after check 24 it does not: the dashboard
  was started again), press **Connect gripper** (go-ahead, as in check 21) with the arm disabled
  and wait for "ok". Then unplug the gripper's cable. Wait 10 seconds and watch the Log and the
  Gripper panel. Press **Connect gripper** once with the cable still out and wait for the result.
  Put the cable back and press **Connect gripper** again. Press **Save diagnostics**.
- **You must see:** Connection "failed" with its reason, and the note under the button with what to
  do. **No Modbus command by itself afterwards**: the dashboard does not try again until you press
  the button. With the cable back, Connect gripper brings Connection "ok".
- **Write down:** the Log lines for the Modbus commands and how long each took; the reason shown;
  whether the dashboard reconnected to the robot (the top bar and the Log say so); whether the
  jaws moved when you put the cable back (row B61 of "Questions only this robot can answer").
- **If not:** Modbus commands in the Log that you did not cause: save diagnostics, stop. A
  dashboard that does not recover: close it, start it again, and press Connect gripper.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 26. Diagnostics after, and what the review reads

**Where everyone is:** operator: one hand on the mouse, the other on the E-stop, both away from the
arm and the gripper; second person: not needed; who is inside the arm's reach: nobody.

- **Do:** if the dashboard is not running (checks 24 and 25 were left out), start it
  (`scripts\start.bat`) and open the page. If Connection does not read "ok", press **Connect
  gripper** (go-ahead, as in check 21) with the arm disabled and wait for "ok". Then press **Save
  diagnostics** with the arm disabled, the gripper connected and nothing moving; write the name
  down as "after".
- **You must see:** a zip path. The zip holds, for each robot, `motion_records.jsonl`,
  `motion_health.json`, `plans.jsonl` and `end_effector.json`, and at the top `points.json`.
- **What the review reads:** in `motion_records.jsonl` the `arrival_error_deg` of every go-to, the
  peak tool speed (never above 250 mm/s) and any fault; in `plans.jsonl` the plans, their points and
  revisions; in `end_effector.json` the view, the master index, the stale indices, the failure
  counts, whether Connect was pressed in this run, the stored confirmation and the last 100
  exchanges with their durations; `points.json`; and the recordings of the drag checks. You only
  upload.

Finish with the arm disabled: press **Disable** and wait for "disabled".

### The results sheet

Hand over this table, filled in, with the zips and the recordings. One row for each "Write down";
"Result" is pass, fail or not done (with why). Add a row at the end for anything the arm or the
gripper did that you did not expect. The questions only this robot can answer are answered in
their own table at the end of this document, from these rows.

| Check | What is written | Unit | Pass mark | Value | Result | File |
|---|---|---|---|---|---|---|
| Prepare 4 | the mass, the centre of mass and the tool reach used, and who settled the mass | kg, mm | those on the summary sheet | | | |
| Prepare 5 | which case you met, and the `Setup:` line of the report if you ran it | — | "Motion calibration: applied." with no notice | | | |
| Prepare 7 | the value of `reserve_stop_connection` | — | the one on the summary sheet | | | |
| Prepare 10 | whether the robot was still in TCP/IP mode after its power was cycled (or "not cycled") | — | none: it is a record | | | |
| 1 | whether the Log was silent for two minutes | — | no Modbus or drag command | | | |
| 2 | the refusal text of step 4, and what the list showed after the restart | — | refused; `test one` kept | | | |
| 5 | x of "Arrived (within x deg).", the plan's duration and tool speed, the time from letting go to "Ready." | deg, s, mm/s | x at most 0.1 (provisional) | | | |
| 6 | x for each of the three go-tos | deg | x at most 0.1 (provisional) | | | |
| 7 | what happened in each of parts 1 to 3, or "not done" and why | — | the arm stops each time | | | |
| 8 | x, the path's duration and tool speed, the recording's name; any refusal and its code (5 % and 25 %) | deg, s, mm/s | arrived, or refused with nothing moving | | | two recordings |
| 9 | the two whole outputs of `check_path line`, with "Largest deviation from the straight line" | mm | `Result: PASS` at 5 % and at 25 % (at most 1.0 mm) | | | |
| 10 | `robot_mode`, `drag_status`, `enable_status`, `run_queued_cmd`, `speed_scaling_percent` and the robot speed ratio before, during and after drag mode | — | as the dashboard assumes, or the difference written | | | the recording |
| 10 | whether `drag_status` read 0 for a single row in drag mode; the joint noise at rest; the `host_time_s` of the first row with `drag_status` 1 | deg | none: records | | | the recording; zip |
| 11 | the whole output of `check_path drift` | mm, deg | `Result: PASS` (at most 2 mm, 0.2 deg; provisional) | | | the recording |
| 12 | the notices and refusals seen in parts 1 to 5, and the Take Over result | — | as "You must see" | | | |
| 13 | how long after Stop the arm held; the Log lines; whether a second `StopDrag()` followed | s | drag mode ended; no `ResetRobot()` | | | zip |
| 13 | each `StopDrag()`'s `connection`, `outcome` and reply time; any `timeout` followed by a later `reply` | ms | none: records | | | zip |
| 13 | part 13a: which of the two outcomes; how long the arm was free; the notices (or "not done") | s | either outcome is the result | | | zip |
| 14 | the angles of `C` against the Status panel; whether the go-to arrived | deg | within 0.1 | | | |
| 15 | the index returned; whether a cleanup was needed; Homed; the force shown | — | Connection "ok" | | | zip |
| 15 | the gripper's values as found: registers 257, 259 and 514, and what the panel showed | — | none: records | | | |
| 15 | the median and the largest exchange time (`end_effector.json`) | ms | median at most 50, largest at most 200 (provisional) | | | zip |
| 15 | at "The gripper does not answer", the Log line of the first `GetHoldRegs(...)` and its reply | — | none: a record | | | |
| 16 | the force shown (and the number typed instead, if it was outside 20 to 100) | % | one `SetHoldRegs` of 257 and its read-back | | | |
| 17 | how long Home took; the Opening shown; whether register 256 read 1; what the jaws looked like | s | the jaws seen open; Opening 950 or more | | | |
| 18 | whether the opening shown matched the jaws | — | matched | | | |
| 19 | the Opening shown, and what you saw | — | "holding an object" | | | |
| 20 | the Log lines of Stop, Clear Stop, Disable and Enable; whether the connection dropped at Disable | — | no `SetHoldRegs`; the object held | | | zip |
| 20 | `DisableRobot()`'s `connection`, `outcome` and reply time; the connection names before and after it, `dashboard-N` and `dashboard-stop-N`; any `timeout` followed by a later `reply` | ms | none: records | | | zip |
| 21 | the same for this `DisableRobot()`; the master index before the close and the one returned now | — | Homed "yes" without a Home; the object held | | | zip |
| 22 | which of the two readings the gripper gave at Open | — | the jaws open | | | |
| 22 | part 22a: whether the object stayed held or fell, and when; the Gripper panel after the E-stop and after Connect; whether the jaws moved (or "not done") | — | either outcome is the result | | | zip |
| 23 | anything that forced you to leave the dashboard | — | nothing | | | zip |
| 24 | what the arm did while the server was dead, and how long you waited (or "not done") | s | Stop ended drag mode after the restart | | | zip |
| 25 | the Log lines for the Modbus commands and how long each took; the reason shown; whether the dashboard reconnected to the robot; whether the jaws moved when the cable went back (or "not done") | ms | no Modbus command by itself | | | zip |
| 26 | the name of the zip "after" | — | written | | | zip |

### Marking Phase 4 as passed

Only when checks 1 to 23 are all done, none was marked failed (a check marked "not done" needs
the reviewer's decision), check 9 printed `Result: PASS` at both speeds (or checks 8 and 9 are
marked "not done" and the reviewer has accepted it), check 11 printed
`Result: PASS`, Connection reached "ok" in check 15, the jaws were seen open after Home in check 17
and the opening shown matched the jaws in check 18, the zips and recordings have been uploaded and
their results have been reviewed (checks 24 and 25, and the optional parts 13a and 22a, may be left
out):

```
scripts\phase.bat pass 4 --robot cr3
```

This runs `python -m backend.tools.phase pass 4 --robot cr3`. The dashboard must be closed first and
the command must be typed at the PC. Type the confirmation exactly as the tool shows it. Marking
Phase 4 as passed unlocks saved points, go-to, drag mode and the gripper on the robot. It is the
last phase: nothing further is unlocked.

## The summary sheet

One sheet for the whole robot test. Fill in a column at the end of each phase, and hand it over
with the last phase's files. "The configuration in force" is what `config.yaml` held while the
phase ran.

| | Phase 0 | Phase 1 | Phase 2 | Phase 3 | Phase 4 |
|---|---|---|---|---|---|
| Date | | | | | |
| The commit the PC ran: the 12 letters and digits after `commit` in `doctor`'s line `D03 Version` (Prepare step 2); for Phase 0, the first 12 that `git rev-parse HEAD` printed. Each must be the start of the tested version below | | | | | |
| The operator | | | | | |
| The second person (or "none") | | | | | |
| Joint limits J1 to J6, lower and upper | | | | | |
| Payload: mass and centre, and who settled the mass | | | | | |
| `reach_mm` | | | | | |
| `reserve_stop_connection` | | | | | |
| `process_priority` | | | | | |
| `STOP_PLANNED_TIMEOUT_S` applied (Phase 3, check 23; 1.5 s before any calibration) | | | | | |
| The verdict (pass, fail) | | | | | |
| When `phase pass N` was typed (date and time) | | | | | |
| What stayed open ("not done", and why) | | | | | |

And once for the bench (rows 1, 7, 8 and 11 of "Before the first day"):

| Item | Value |
|---|---|
| **The tested version**: the commit id the accepted bench run W2 ran on, as the orchestrator gave it (it carries the tags `phase-3` and `phase-4`) | |
| A correction between two days, if one was made: the commit id of the bench run that accepted it, and the date from which it is the tested version | |
| The second person for each day | |
| The display's size; a mouse; a touchscreen used (yes, no) | |
| Windows updates paused for each day (yes, no) | |
| The laptop not connected to the robot on each day (yes, no) | |
| The window that shows `scripts\start.bat` on the bench PC: Windows Terminal (tabs along its top) or the console window (no tabs) | |
| The check by hand of row 11, if the bench run skipped WP1 or WP2: whether the window went by itself, whether `StopDrag()` and `DisableRobot()` were near the end of the log, and whether its last line contained `disconnected (shutdown)` | |

## Questions only this robot can answer

Each row names the check that answers it ("P3.17" is Phase 3, check 17; "C10" is a check of the
preflight tool; "RC" is "Before the first motion" in Phase 3), or says "no check: write down if
seen". Write the answer from the results sheets, or "not observed" where no occasion came. Rows
B1 to B59 are appendix B of `docs/tasks/M7-hardening.md`; rows B60 to B70 are added from later
rulings.

| # | Question | Source | Answered by | Answer |
|---|---|---|---|---|
| B1 | The controller's version (reported: 3.5.8, protocol V3) | `PLAN.md` 2 | Phase 0 Prepare step 4; C15 | |
| B2 | Out of TCP/IP mode: does the controller close the connection or answer `-2,{not tcp mode…}` | `PLAN.md` 3 | P1.3 shows the banner; P1.3's sheet: which of the two the robot did | |
| B3 | Does DobotStudio Pro hold a feedback connection, and do two readers cause resets | `PLAN.md` 2 | C11 | |
| B4 | Does `DisableRobot()` drop the dashboard connection without a reply | `PLAN.md` 3; M6 19.9 (3) | P2.8; P4.20, P4.21 | |
| B5 | Does this controller answer `ServoJ` | `PLAN.md` 3; ruling 47 | P3.24 (`servoj_replies`) | |
| B6 | Are `t` 0.10, lookahead 50, gain 500 at 30 ms smooth on this arm | `PLAN.md` 3 | P3.5, P3.6, P3.15, P3.22 | |
| B7 | Does the arm ring when a stream ends abruptly | `PLAN.md` 3 | P3.6, P3.16, P3.17 | |
| B8 | Does the arm coast on release | `PLAN.md` 3 | P3.6, P3.8 | |
| B9 | Is motion ignored unless the queue is running, and does `Continue()` restart it | `PLAN.md` 3 | the queue flag in the diagnostics of P2.2 and P2.4; P2.3's sheet, (b): whether `Continue()` appeared in the Log at Enable (partly: no check stops the queue on purpose, and the gate refuses motion either way) | |
| B10 | The controller's own joint limits (reported: J4 at +178.42 deg) | `PLAN.md` 3; decision 12 | before the first day (13.3 row 4); P3.14 | |
| B11 | Does a joint-limit alarm come back at every Enable until the joint is moved | `PLAN.md` 3 | no check: write down if seen. By design no check provokes it: the dashboard stops 3 deg inside the limits | |
| B12 | The status bytes at offsets 1025 to 1030, disabled against enabled | `PLAN.md` 3 | C07; P2.2 against P2.4 | |
| B13 | Is 1000 the open end of the gripper | `PLAN.md` 3 | P4.17, P4.18 | |
| B14 | The payload's mass and centre of mass (drift in drag mode) | `PLAN.md` open question 2; decision 25 | before the first day (13.3 row 2); P4.11 | |
| B15 | How far the arm drops at Disable (verified once: 4.2 mm, "worth watching") | `PLAN.md` 3 | P2.8; P2.8's sheet: the tool's Z before and after Disable | |
| B16 | Does TCP/IP mode survive a restart of the controller | `PLAN.md` open question 1 | Phase 3, Prepare step 4, and Phase 4, Prepare step 10 (and the start of every day after the first): whether the robot was still in TCP/IP mode after its power was cycled | |
| B17 | `InverseSolution` for an impossible pose: an error or an alarm | `PLAN.md` open question 5 | P3.25 | |
| B18 | What `ResetRobot()` does at rest (disabled, then enabled) and during a stream | `PLAN.md` open question 6; rulings 74, 80 | RC parts A and B; P3.17 | |
| B19 | Does a target survive the reset (the order on the wire) | `PLAN.md` open question 7; ruling 87 | P3.17 (J6 before, after 1, after 2) | |
| B20 | Is a second dashboard connection accepted | `PLAN.md` item 3 | C10 | |
| B21 | Is the feedback's quaternion populated; does it verify the orientation convention | rulings on M4-M6; M6 17 (13) | C13; P3.19; P4.8 | |
| B22 | The flange's RS485 settings | `PLAN.md` 6 | C14 | |
| B23 | Do the kinematics commands agree with the feedback within 0.05 mm and 0.01 deg, median under 10 ms | `PLAN.md` 6; decision 32 | C12 | |
| B24 | The feedback: rate, packet size, test value, robot type | `PLAN.md` 6 | C05, C06; P1.5 | |
| B25 | Do the reported joint speeds agree with the measured motion; by how much do they trail | rulings 4, 10, 109 | P2.10; P3.3, P3.7 | |
| B26 | The unit of joint current | ruling 24 | no check, and none proposed: it stays the controller's raw value | |
| B27 | The following lag, the stop distance, the settle time: the calibration | `PLAN.md` item 10; rulings on M4-M6 | P3.22, P3.23 | |
| B28 | What the controller does when `ServoJ` stops arriving; its own overspeed and limit alarms and their numbers | ruling 47 | P3.16, P3.17 for the first (partly: no check provokes the controller's own alarms, by design) | |
| B29 | The time from release to "Ready." for each joint | ruling 102(d) | P3.8 | |
| B30 | The E-stop during a jog: the latch, the reset, nothing moving at release | ruling 102(b) | P3.18 | |
| B31 | Is `check_speeds`' difference limit right for a real controller | ruling 115(c) | the outputs of P3.3 and P3.7, read by the review of Phase 3 | |
| B32 | Late `ServoJ` replies: do they occur (decides F18) | ruling 114(f) | P3.24 (`motion_port.late_replies`) | |
| B33 | How long `StopDrag()`, `ResetRobot()` and `DisableRobot()` take to be answered | M6 19.9 (1); ruling 127(e) | P4.13, P4.20, P4.21; RC | |
| B34 | Can the controller stay silent on one command and answer the next, on the same and on a second connection | M6 19.9 (2) | P4.13's and P4.20's sheets: whether an outcome `timeout` stands beside a later `reply` | |
| B35 | How long after `DisableRobot()` `enable_status` reads 0 | M6 19.9 (3) | P2.8; P4.20 | |
| B36 | What the controller answers to `ResetRobot()` on a disabled arm; to `StopDrag()` on a disabled arm; to a second `DisableRobot()`; does any raise an alarm | M6 19.9 (4) | RC part A for the first (partly: no check for the other two; the dashboard never sends them in those states) | |
| B37 | How long a new dashboard connection takes until `RobotMode()` is answered | M6 19.9 (5) | the reconnects of P1.3 and P1.4; P1.4's sheet: the reconnect time (the reviewer reads it from the zip of P1.7) | |
| B38 | Can `StopDrag()` go unanswered while drag mode ends anyway | ruling 137(h) | the outcome field of P4.13 (partly: seen only if it happens) | |
| B39 | Can the arm's own button turn drag mode on under a latched Stop on an enabled arm | ruling 137(h) | P4.13, part 13a: optional, only with the owner's go-ahead on the day (ruling 149(c)) | |
| B40 | Does `DisableRobot()` close every dashboard connection or only its own | ruling 137(h) | P4.20's sheet: the connection names before and after Disable, `dashboard-N` and `dashboard-stop-N` | |
| B41 | What `StopDrag()` answers on an arm that is not in drag mode, and whether it raises an alarm | ruling 137(h) | no check: write down if seen. The dashboard sends `StopDrag()` only when the drag flag is on | |
| B42 | How long `EnableRobot()` takes to confirm | ruling 137(h) | the operation's times in the diagnostics of P2.3; P2.3's sheet, (c): the time from `operations.jsonl` | |
| B43 | Can `drag_status` read 1 with `enable_status` 0 | rulings 137(h), 141(b) | no check: write down if seen. Disable is refused in drag mode; write it down if a recording ever shows it | |
| B44 | The gripper's values at power-up: registers 257, 259, 514 | rulings 120(a), 131(f) | P4.15 | |
| B45 | The Log lines of a failed first exchange after `ModbusCreate` (decides F19) | F19 | P4.15 | |
| B46 | The joint readings' noise at rest, per packet (decides F20) | ruling 130(g) | P4.10; the still parts of the recording of P3.3 | |
| B47 | Does `drag_status` read 0 for a single packet in drag mode | ruling 130(g) | P4.10 | |
| B48 | Does the E-stop cut the gripper's power; does a held object stay held | ruling 131(f) | P4.22, part 22a: optional, only with the owner's go-ahead on the day (ruling 149(c)) | |
| B49 | Does `DisableRobot()` end drag mode | rulings 126(c), 131(f) | no check: write down if seen. Disable is refused in drag mode and no check sends it then | |
| B50 | Does `StartDrag()` need an enabled arm | ruling 131(f); M6 17 (9) | no check: write down if seen. The dashboard sends `StartDrag()` only to an enabled arm | |
| B51 | Does the drag flag show in the first packet after `StartDrag()` is answered, or later (decides `EFFECT_ALLOWANCE_MS`, `core.md` 4.3; the same for `StopDrag()`) | rulings 143(a) and 181 | the recording and the diagnostics of P4.10; P4.10's sheet: the `host_time_s` of the first row with `drag_status` 1, compared by the reviewer with the reply to `StartDrag()` | |
| B52 | Does Chrome on the bench PC pass the click that activates the window to the page | ruling 138(a) | P3.9; P4.7 (partly: both checks come back to the browser with Alt+Tab, never with a click, so neither provokes it, and no check does so on purpose: by ruling 136(c) the runbook never brings the window back with a click, which could land on a control that moves the arm; write down if a click that brought the window back was seen to act on the page) | |
| B53 | What the real gripper does with a write of several registers, and at addresses the dashboard never uses | ruling 120(e) | no check: write down if seen. By design the dashboard never does either | |
| B54 | Do a Modbus master, the gripper's initialisation and its grip survive a reconnect, Disable, the exit and a restart | ruling 117(e); M6 17 (1), (4) | P4.15, P4.20, P4.21 | |
| B55 | The gripper's times: an exchange; register 256 during homing; how long a home takes | M6 17 (2), (5) | P4.15, P4.17 | |
| B56 | `ResetRobot()` and `DisableRobot()` on an arm in drag mode; an alarm in drag mode; the reserved connection during a Modbus exchange | M6 17, last paragraph | no check, by decision: not provoked at the robot | |
| B57 | What the controller answers, and when, if the gripper does not respond | M6 17 (3); M6 decision 2 | P4.25 (optional) | |
| B58 | What the feedback reports in drag mode; whether the arm jumps at either toggle; what it does with no server | M6 17 (8), (9), (11) | P4.10, P4.24 | |
| B59 | Does Windows deliver log-off and shutdown to the server in time to disable the arm | rulings on M4 packages (T4.9) | P2.17 | |
| B60 | Can the controller carry out a `StartDrag()` whose exchange ended without a reply (the connection closed, or the reply timed out), or one it answers after the reply timeout | ruling 145(a); not in appendix B of the M7 task file | no check: write down if seen. It would show as drag mode coming on after a `StartDrag()` whose `outcome` in `exchanges.jsonl` is `closed` or `timeout` (P4.10 to P4.14, P4.23, P4.24) | |
| B61 | Does the DH AG-145 move its jaws when its power returns | ruling 186(g) Q1 | P4.22, part 22a (at Power On); P4.25 (the cable put back) | |
| B62 | How long does the arm settle after its brakes release at Enable, and is it ever "not at rest" by the dashboard's rule in that time (a Stop during "Enabling" would then send `ResetRobot()`) | ruling 186(g) Q2 | the diagnostics of P2.3 and P2.9; P2.9's sheet: whether a `ResetRobot()` came after Stop, and when | |
| B63 | How long do the gripper's polls take while drag mode is on, the exchange a Stop in drag mode waits behind without the reserved Stop connection | ruling 186(g) Q3 | P4.23 (the zip of step 7, read by the reviewer) | |
| B64 | The value of `STOP_PLANNED_TIMEOUT_S` the calibration applies on this robot, which sets when the E-stop instruction appears in Phase 4 | ruling 186(g) Q4 | P3.23; the summary sheet | |
| B65 | What the controller does with `ResetRobot()` and `DisableRobot()` sent to an arm in drag mode started at the robot, at "Phase 1 passed" or "Phase 2 passed" | rulings 186(g) Q5, 203(e) | no check: write down if seen. No check provokes it; Phases 1 to 3 say to end such drag mode at the robot or with the E-stop | |
| B66 | What `robot_mode` reads while a hand moves the arm in drag mode | ruling 202(e) | P4.10 (the recording, while you moved the arm) | |
| B67 | What the controller does with a `ServoJ` received in drag mode | ruling 202(e) | no check: write down if seen. The dashboard sends no `ServoJ` in drag mode | |
| B68 | Does `EnableRobot()` on an enabled arm release a target not yet reached | ruling 203(e) | no check: write down if seen. No check sends it with a target outstanding | |
| B69 | Does `Continue()` do anything in drag mode | ruling 203(e) | no check: write down if seen. No check sends it in drag mode | |
| B70 | Is the first feedback packet after a feedback reconnect current | rulings 203(b), 203(e) | no check: write down if seen. The arm is at rest at every reconnect a check makes (P1.3, P1.4), so a stale first packet would not show | |
