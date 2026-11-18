# Robot day: operator procedure

Step-by-step procedure for testing on the real robot. Each phase has its own section, and each
phase is run only after the previous one has passed on this robot.

General rules for every session:

- Only one machine talks to the robot at a time. While the bench PC runs anything from this
  project, the laptop does not connect to the robot, and the other way round.
- The physical emergency stop is the safety device. Keep it within reach.

## Phase 0: preflight (read-only)

The preflight tool only reads. It never enables, moves or changes the robot. It checks that the
bench PC can talk to the robot, that the robot's status packets are decoded correctly, and that
the robot's kinematics commands are usable, and it writes one diagnostics file.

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
5. Fetch the tested version: `git fetch --tags` and then `git checkout phase-0`.
6. Check Python: `py -3.14 --version` must print `Python 3.14.` followed by a number.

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
`py -3.14`), and with code 4 if it could not write the diagnostics file (the report is still
printed; check that the folder is writable).

### Useful options

| Option | Use |
|---|---|
| `--label NAME` | Adds a short name to the file name, for example `--label disabled-at-home`. |
| `--skip-multi-connection` | Skips the two checks that open a second connection. |
| `--no-notes` | Does not ask for the DobotStudio Pro values. |
| `--help` | Lists every option. |

## Phase 1: monitor-only dashboard (read-only)

Run this only after Phase 0 has passed on this robot and you have marked it
(`scripts\phase.bat pass 0 --robot cr3`). The dashboard only reads. It does not power on, enable
or move the robot, and it has no Stop button: **the physical emergency stop is the safety
device.** Keep it within reach. Installation is in `docs/setup-guide.md`, daily use in
`docs/operator-guide.md`, and every message in `docs/troubleshooting.md`.

### Prepare

1. Close the dashboard if it is running. Update to the tested version:
   `scripts\update.bat --to phase-1`. It ends with `Setup finished.`
2. Check the installation: `scripts\doctor.bat --no-robot`. It must not show `[FAIL]`.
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
| 1 | Values match the preflight | The joint angles and tool pose in the Status panel match the preflight report (and `GetAngle`/`GetPose` values in it) at the same pose. |
| 2 | The 3D arm matches | The picture matches the real arm at rest. "Model check" reads `ok`. |
| 3 | Leaving TCP mode | In DobotStudio Pro leave TCP/IP mode (do not close it for this check, or switch back after). The top bar shows a red banner with the TCP mode message. Switch back and close DobotStudio Pro: the dashboard reconnects by itself, with no restart. |
| 4 | Unplug the cable | Unplug the robot's network cable. A clear message appears within a few seconds, values go "stale", plots show a gap. Plug it back in: the dashboard recovers by itself. |
| 5 | Recording rate | Press Start in the Record panel, wait 60 seconds, press Stop. The file has about 7500 rows (125 per second) and "dropped" is 0. |
| 6 | Timing self-test | With the Plots and 3D view visible and the tab in front, run the self-test. The verdict must be a pass. |
| 7 | Diagnostics | A diagnostics zip is written and its path is shown. |

The checks that disturb the connection (3 and 4) also exercise recovery; the dashboard must not
need restarting. If any check does not behave as described, do not continue: save diagnostics,
upload it, and report the check number.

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
it: the motion port is never opened and nothing in this phase moves a joint. The dashboard's Stop
button is a convenience. **The physical emergency stop is the safety device.** Keep it within
reach for every check, with your hand near it for every step marked "Robot changes". Daily use is
in `docs/operator-guide.md`, every message in `docs/troubleshooting.md`.

You also need the go-ahead of the person leading the test, for exactly the commands listed next.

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

### Prepare

1. Close the dashboard if it is running. Update to the tested version:
   `scripts\update.bat --to phase-2`. It ends with `Setup finished.`
2. Check the installation: `scripts\doctor.bat --no-robot`. It must not show `[FAIL]`.
3. Check what is unlocked: `scripts\phase.bat status` must show Phase 1 passed on `cr3`.
4. Check the payload. The dashboard sends 1.3 kg at (0, 0, 60) mm with every Enable. That is the
   weight and centre of whatever is mounted on the arm's flange. If your tool is different, correct
   `robots[].payload` in `config.yaml` now (see `docs/setup-guide.md`, section 4), before the first
   Enable.
5. Clear the arm's reach: nothing in it, nobody close to it. Know where the physical E-stop is and
   that you can press it without leaving your place at the PC.
6. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
   development mode, and close DobotStudio Pro completely.
7. Make sure the laptop is not connected to the robot.
8. Have a sheet of paper or a text file ready. You will write down results marked **Write down**.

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

- **Do:** open the page. Look at the top bar and the Control panel.
- **You must see:** the robot state "disabled" with the sentence "The arm is disabled; its brakes
  are on." The top bar says "You have control". For a moment after the page loads (the tab sends five
  messages 50 ms apart to synchronise its clock, so normally well under a second, longer if the
  page is busy) it reads "Control is being set up for this tab." instead; wait for "You have
  control" before you go on. The Stop button is in the Stop region. Power On,
  Enable, Disable, Clear Errors and the speed slider are shown. Nothing is red.
- **If not:** if the controls are missing, or are greyed out with a message saying the function is
  locked until the previous phase has passed, Phase 1 is not marked on this robot. Close the
  dashboard and run `scripts\phase.bat status`. If the state is "enabled, but not by this dashboard
  session", someone enabled the arm earlier: press Disable (it is a Robot changes step), then
  carry on. Any other state: save diagnostics and stop.

#### 2. Save diagnostics with the arm disabled (read-only)

- **Do:** with the arm disabled, press **Save diagnostics**. Write the file name down as "disabled".
- **You must see:** the full path of a zip in `data\diagnostics`.
- **If not:** see check 7 of Phase 1.

#### 3. Enable

- **Robot changes.** Hand near the E-stop. Keep clear of the arm.
- **Do:** press **Enable**. A dialog appears. Read it: it must name the payload, "1.3 kg at (0, 0,
  60) mm" unless you changed it, and it tells you to keep clear and to keep the E-stop within reach.
  Press the confirm button within 30 seconds.
- **You must see:** the Control panel shows "Enabling" with a bar that fills towards 10 seconds, then
  the result succeeded. The top bar changes from "disabled" to the enabled state, and its sentence
  reads "Ready." The arm does not move. The Status panel shows the arm enabled.
- **Write down:** (a) whether the reported payload in the Payload section equals the configured one
  (1.3 kg, 0, 0, 60 mm), and whether a warning about a payload mismatch appeared in the Log;
  (b) whether `Continue()` appears in the Log after `EnableRobot(...)`.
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
- **If not:** if Take Over fails with "the arm did not stop for the take-over", the dashboard also
  set Stop: press the physical E-stop only if the full-screen message appears. Save diagnostics.
  If the Stop button in the tab without control does not work, that is a failure: save diagnostics
  and stop.

#### 8. Disable

- **Robot changes.** Hand near the E-stop.
- **Do:** press **Disable** once. There is no dialog.
- **You must see:** "Disabling", then the result succeeded within 5 seconds, and the top bar shows
  "disabled" ("The arm is disabled; its brakes are on."). The robot connection may drop for a moment
  and come back by itself. That is not a fault.
- **Write down:** whether the Log shows the connection to the robot closing right after
  `DisableRobot()` (an outcome of "closed" with no reply), or a normal reply.
- **If not:** do not press Disable more than once more. If the arm stays enabled, leave it as it is,
  keep clear of it, save diagnostics, and report. It can be disabled in DobotStudio Pro or by the
  E-stop.

#### 9. Stop pressed while an Enable is pending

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
- **Write down:** which of the two states you saw.
- **If you pressed Stop too late** (the Enable already succeeded and showed "Ready."), press
  Disable and try again. Try up to three times. If you cannot get Stop in time, write that down; do
  not tick the check.
- **If not:** "Ready." after Stop, a result other than "Stop was pressed", or any `Continue()`, `ResetRobot()` or `DisableRobot()` between Stop and Clear Stop,
  is a failure: press Disable, save diagnostics, stop.
- **Afterwards:** if the state is "enabled, but not by this dashboard session", press Disable.
  Finish with the arm disabled.

#### 10. Reported joint speeds read zero while the arm is still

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

  Save the script below as `data\check_speeds.py`, then in a Command Prompt in the `cr3-dashboard`
  folder run it on the recording (Phase 3 has its own script for a moving arm, in its check 3):

  ```
  py -3.14 data\check_speeds.py data\recordings\NAME.csv
  ```

  ```python
  import csv
  import sys

  with open(sys.argv[1], encoding="utf-8", newline="") as f:
      rows = list(csv.DictReader(f))
  t = [float(r["host_time_s"]) for r in rows]
  print(f"{len(rows)} rows")
  for j in range(1, 7):
      q = [float(r[f"q_actual_deg_j{j}"]) for r in rows]
      v = [abs(float(r[f"qd_actual_deg_s_j{j}"])) for r in rows]
      fastest = steepest = worst = 0.0
      start = 0
      for i in range(len(rows)):
          while t[i] - t[start] > 0.2:
              start += 1
          span = t[i] - t[start]
          if span < 0.19:
              continue
          mean_v = sum(v[start:i + 1]) / (i + 1 - start)
          rate = abs(q[i] - q[start]) / span
          fastest = max(fastest, mean_v)
          steepest = max(steepest, rate)
          worst = max(worst, abs(mean_v - rate))
      verdict = "ok" if worst <= 0.25 else "DIFFERENT"
      print(f"J{j}: reported speed up to {fastest:.3f} deg/s, measured up to {steepest:.3f} deg/s, "
            f"largest difference {worst:.3f} deg/s  {verdict}")
  ```

- **You must see:** about 125 rows per second, "dropped" 0, "The arm is at rest" shown while Stop
  was latched, and in all six script lines "reported speed up to" at most 0.25 deg/s. (Ignore the
  `ok`/`DIFFERENT` word in this phase.)
- **Write down:** the largest "reported speed up to" value over the six lines, and the largest
  "measured up to" value. With the arm still, "measured up to" directly measures the rule that no
  joint changes by more than 0.05 deg in 200 ms (0.25 deg/s).
- **If not:** a value above 0.25 deg/s with the arm still, or the arm not shown at rest, is a
  failure. Write down the joint and the value, keep the recording, save diagnostics and upload both.
  Do not mark Phase 2 as passed: the at-rest rule that Clear Stop, Take Over and shutdown depend on
  is then in doubt.

#### 11. The physical E-stop and recovery from the dashboard alone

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

- **Robot changes.** The arm is enabled and "Ready.". Hand near the E-stop.
- **Do:** close the console window of `start.bat` with its X button. Wait 10 seconds. Double-click
  `scripts\start.bat` again and open the page.
- **You must see:** the window closes by itself within about 5 seconds, and the restarted dashboard
  shows "disabled".
- **If not:** if it shows "enabled, but not by this dashboard session", the arm was not disabled.
  Press Disable, save diagnostics, mark the check as failed.

#### 14. Ctrl+C disables the arm

- **Robot changes.** Press Enable and confirm. Hand near the E-stop.
- **Do:** click in the console window and press **Ctrl+C**. If Windows asks "Terminate batch job
  (Y/N)?" press Y. Start the dashboard again.
- **You must see:** the window says it is shutting down, and ends, possibly with `Exit code 130.`,
  which is normal. The restarted dashboard shows "disabled".
- **If not:** as in check 13.

#### 15. The idle timeout disables the arm

- **Do:** with the dashboard closed, in `config.yaml` set `idle_disable_s: 60` (the smallest value)
  under `server:` and write down the value that was there. Start the dashboard. **Robot changes:**
  press Enable and confirm. Close the **browser tab** only. Do not touch the console window. Wait 2
  minutes. Open `http://localhost:8000` again.
- **You must see:** "disabled", and a notice in the Log that no browser had been connected and the
  arm was disabled.
- **If not:** if the arm is still enabled after 2 minutes with the tab closed, press Disable, save
  diagnostics, mark the check as failed.
- **Afterwards:** close the dashboard and put the old `idle_disable_s` value back.

#### 16. A killed server leaves the arm enabled, and Enable is needed again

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

Do not test this. **Always press Disable in the dashboard, and wait for "disabled", before you log
off or shut Windows down.** Windows may end the server without giving it time to disable the arm.
Only Ctrl+C, closing the window and a normal termination of the server are relied on to disable the
arm. A killed server, a crash or a power cut leave the arm as it was.

### The results sheet

Hand over, with the zips: the "Write down" items of checks 3, 8, 9, 10 (the largest reported and measured speeds), 11 and 12, the idle value
you restored in check 15, and for each of checks 13 to 16 whether the arm was disabled afterwards.

### Marking Phase 2 as passed

Only when every check above is done, none was marked failed, the zips and the recording have been
uploaded and their results have been reviewed:

```
scripts\phase.bat pass 2 --robot cr3
```

This runs `python -m backend.tools.phase pass 2 --robot cr3`. The dashboard must be closed first and
the command must be typed at the PC. Type the confirmation exactly as the tool shows it. Marking
Phase 2 as passed unlocks the jog and step capabilities on the robot; nothing moves until a later
version of the dashboard that implements them is installed.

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

### Rules for the whole phase

- **Your hands.** One hand on the mouse, the other on or at the physical E-stop. For every check
  that moves the arm, both are in place before you press anything. Use a mouse. Keys never move
  the arm.
- **Releasing the mouse button stops a jog.** The motion ends the moment the button is let go, and
  the dashboard also ends it if the pointer leaves the window, the window loses focus or the page
  stalls (check 9). If a jog button seems stuck, let go of it first.
- **The lowest speed.** Unless a check says otherwise, set **Dashboard move speed** to its lowest,
  5 %, before the first press of the day, and look at the readout under the slider (for example
  "5 %: joints up to 0.9 deg/s, tool up to 12.5 mm/s"). The slider goes back to 25 % every time
  the dashboard starts, so set it again after every start. The setting is read once when a motion
  begins; moving the slider during a motion changes nothing until the next one.
- **Nobody near the arm.** Clear the arm's whole reach before you start (below). Only you are at
  the PC. Everyone else stays outside the arm's reach and knows when the arm is about to move.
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
| everything in the Phase 2 table (`EnableRobot(...)`, `Continue()`, `DisableRobot()`, `ClearError()`, `GetErrorID()`, `PowerOn()`, `ResetRobot()`) | as in Phase 2. `ResetRobot()` is sent by the dashboard in two cases only: Stop finds the arm still moving after 1.5 seconds, or the dashboard itself ends a motion because of a fault (the Log then names the fault), and then at once. `DisableRobot()` follows only if the arm still does not come to rest. Checks 17 and 18 provoke the second case on purpose, and in those two checks the `ResetRobot()` is expected. In every other check below, either one in the Log is a failure, except the `DisableRobot()` that follows your own press of Disable |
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

1. Close the dashboard if it is running. Update to the tested version:
   `scripts\update.bat --to phase-3`. It ends with `Setup finished.`
2. Check the installation: `scripts\doctor.bat --no-robot`. It must not show `[FAIL]`.
3. Check what is unlocked: `scripts\phase.bat status` must show Phase 2 passed on `cr3`.
4. **The six joint limits.** The dashboard moves nothing until it knows the controller's own
   limits for every joint, and it stops 3 degrees inside each of them.
   1. In DobotStudio Pro read the lower and upper limit of J1 to J6 again, today. (You noted them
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
   same tool; correct both before the first Enable.
7. **Clear the arm's whole reach:** the table, the space above and behind the arm, and every
   direction in which a joint can swing, with the tool attached. Nothing loose, no cable that can
   catch, nobody close to the arm, nobody leaning into its reach. Know where the physical E-stop
   is and that your free hand can press it without you leaving your place at the PC.
8. Power the robot on, leave it **disabled** and at rest, switch it to TCP/IP secondary
   development mode, and close DobotStudio Pro completely. Make sure the laptop is not connected to
   the robot.
9. Have a sheet of paper or a text file ready. You will write down results marked **Write down**.
   For check 20 have a metal ruler or a tape measure. For check 17 you need the Python of the
   installation (`py -3.14`) and the PID of the server (check 17 explains).

### Before the first motion: what `ResetRobot()` does on this robot

Whenever the dashboard ends a motion because of a fault, it sends the robot `ResetRobot()` at once,
so that the controller forgets the target it was following. This robot has never received that
command from the dashboard. Send it twice on purpose now, with the arm at rest, before anything
moves: once with the arm disabled, then once with the arm enabled. The tool sends that one command
and nothing else, and only after you type a confirmation.

**A. With the arm disabled**

- **Robot changes.** The dashboard is closed. The arm is disabled and at rest. Hand near the
  E-stop.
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
  4. Save the script below as `data\check_speeds_moving.py` and run it on the recording:

     ```
     py -3.14 data\check_speeds_moving.py data\recordings\NAME.csv
     ```

     This script replaces the one in Phase 2 for every moving arm. The Phase 2 script measures
     time with `host_time_s`, the time this PC received a packet. The dashboard reads the robot's
     packets in bursts, and the packets of one burst share one host time, so on a moving arm the
     time between two rows is wrong. This script uses the controller's own time stamp on each
     packet (`controller_time_ms`) instead. For every window of 0.2 seconds it compares the mean of
     the reported joint speed with the change in the measured angle divided by the window's
     length.

     ```python
     import csv
     import sys

     WINDOW_S = 0.2

     with open(sys.argv[1], encoding="utf-8", newline="") as f:
         rows = list(csv.DictReader(f))
     if len(rows) < 2:
         sys.exit("The recording has fewer than 2 rows.")
     # The controller's own clock. Packets read in one burst share a host time, so host_time_s
     # cannot be used for a moving arm.
     t = [float(r["controller_time_ms"]) / 1000.0 for r in rows]
     host = float(rows[-1]["host_time_s"]) - float(rows[0]["host_time_s"])
     print(f"{len(rows)} rows, controller clock {t[-1] - t[0]:.2f} s, host clock {host:.2f} s")
     for j in range(1, 7):
         q = [float(r[f"q_actual_deg_j{j}"]) for r in rows]
         v = [float(r[f"qd_actual_deg_s_j{j}"]) for r in rows]
         fastest = steepest = worst = 0.0
         ratios = []
         wrong_sign = 0
         start = 0
         for i in range(len(rows)):
             if i > 0 and t[i] < t[i - 1]:
                 start = i  # the controller's clock went backwards: begin again
                 continue
             while t[i] - t[start] > WINDOW_S:
                 start += 1
             span = t[i] - t[start]
             if span < WINDOW_S - 0.01:
                 continue
             mean_v = sum(abs(x) for x in v[start:i + 1]) / (i + 1 - start)
             rate = abs(q[i] - q[start]) / span
             fastest = max(fastest, mean_v)
             steepest = max(steepest, rate)
             worst = max(worst, abs(mean_v - rate))
             if rate >= 0.3:
                 ratios.append(mean_v / rate)
                 signed = sum(v[start:i + 1]) / (i + 1 - start)
                 if signed * (q[i] - q[start]) < 0:
                     wrong_sign += 1
         if not ratios:
             print(f"J{j}: did not move (measured up to {steepest:.3f} deg/s, "
                   f"reported up to {fastest:.3f} deg/s)")
             continue
         ratios.sort()
         middle = ratios[len(ratios) // 2]
         verdict = "ok"
         if worst > 0.25 or not 0.8 <= middle <= 1.25 or wrong_sign:
             verdict = "DIFFERENT"
         print(f"J{j}: reported speed up to {fastest:.3f} deg/s, measured up to {steepest:.3f} deg/s, "
               f"reported/measured typically {middle:.2f}, largest difference {worst:.3f} deg/s, "
               f"opposite sign in {wrong_sign} windows  {verdict}")
     ```

     It prints the row count and the two clocks (they agree within a few percent), then one line
     for each joint. A joint that did not move says "did not move". A joint that moved prints the
     largest reported speed, the largest measured speed, the usual ratio of reported to measured
     speed, the largest difference in any window, and in how many windows the reported speed had
     the opposite sign to the measured motion. The word at the end is `ok` only if the largest
     difference is at most 0.25 deg/s, the usual ratio is between 0.8 and 1.25, and no window has
     the opposite sign. Those three limits are this guide's own; if the word is `DIFFERENT`, do not
     argue with it, report it.
- **You must see:** while you held the button, J6 moved and nothing else; it stopped when you let
  go; the Status panel's J6 angle rose; the Log shows "Motion started (joint jog)." and then
  "Motion ended (released)."; "Ready." returned; the motion status read "Stopped: the button was
  released." The script prints "did not move" for J1 to J5, and for J6 a line ending in `ok`, with
  reported and measured speeds both near 0.9 deg/s and a
  ratio near 1.00.
- **Write down:** the whole script output, and the file name of the recording.
- **If not:** a `DIFFERENT` line, a ratio outside 0.8 to 1.25, or opposite signs means the speeds
  the robot reports cannot be trusted for a moving arm. Do not continue. Keep the recording, save
  diagnostics, upload both, and do not mark Phase 3 as passed. Anything else in the list "You must
  see" that did not happen: the same.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 4. No key starts a motion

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

Check 3 compared the reported speed with the measured motion for J6 only. The dashboard's rule for
"the arm is at rest" reads all six reported joint speeds, so all six joints are compared here. Do
this check only after checks 1 to 6 have passed, and only with the go-ahead of the person leading
the test.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. Each joint needs about 10
  degrees of room in both directions; if a press is refused with "Joint N is at its limit in that
  direction.", jog the other way first.
- **Do:** save the script of check 3 as `data\check_speeds_moving.py` again if it is not there
  (the same script, with the same three limits of ruling 72; do not change it). Then, for each
  joint J6, J5, J4, J3, J2, J1 in that order, one recording for each joint:
  1. In the Record panel type the label `speed-jN` (for example `speed-j5`) and press **Start**.
  2. Press and hold **Jn +** for about 5 seconds, let go, and wait 3 seconds with the arm still.
  3. Press and hold **Jn −** for about 5 seconds, let go, and wait 3 seconds with the arm still.
  4. Press **Stop** in the Record panel (the recording's Stop, not the dashboard's Stop button)
     and copy the file's path.
  5. Run `py -3.14 data\check_speeds_moving.py data\recordings\NAME.csv` on that recording and
     read the line of joint N. Use the recording of joint N for joint N's line only; the lines
     of the other five joints in that recording are expected to say "did not move".

  For J6, check 3 recorded the plus direction only; record J6 again here, so that all six
  recordings are made the same way and both directions are covered.
- **You must see:** in each recording, the line of the joint you held ends in `ok`, with a
  reported and a measured speed that agree, a usual ratio between 0.8 and 1.25, and "opposite sign
  in 0 windows"; the other five lines say "did not move". J1 and J2, and a long tool, turn more
  slowly than the other joints at the same setting, so their speeds are lower than the joint
  figure in the readout under the slider; the line must still end in `ok`.
- **Write down:** the whole output of the script for each joint, and the six recording names.
- **If not:** a `DIFFERENT` line, a ratio outside 0.8 to 1.25, or opposite signs for any joint:
  do not continue. Keep all recordings, save diagnostics, upload them, and do not mark Phase 3 as
  passed. A line "did not move" for the joint you held means the joint was too slow to measure or
  the press did not move it: write that down; the check is not done for that joint, and the
  reviewer decides. Anything else in the list "You must see" that did not happen: the same.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 8. The time from letting go to "Ready." for each joint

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
     mouse. The arm stops at once. Come back to the browser: nothing restarts. (This takes your
     hand off the E-stop for about a second at a speed at which the joint moves less than a
     degree. Keep the E-stop within a hand's span of the keyboard. If you cannot, write "not
     done" here; the browser tests cover it.)
  4. **Hiding the tab.** Open a second tab beforehand. Hold the button, press Ctrl+Tab, and let go
     of the mouse. The arm stops at once. Return to the first tab and press **Take control** if it
     is offered. Nothing restarts. (Same remark as in 3.)
- **If not:** an arm that does not stop on one of these is a failure. Release, E-stop if it still
  moves, follow the list, and mark that path as failed.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 10. Closing the tab mid-jog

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

- **Do:** with the arm still, press **Stop**. Look at the jog buttons. Press **Clear Stop**.
- **You must see:** the top bar reads "Stopped. Press Clear Stop to allow motion again." The jog and
  step buttons are greyed out with the hint "Stop is set. Clear Stop before moving the arm." After
  Clear Stop the buttons are enabled again.
- **If not:** buttons that stay usable while Stop is set are a failure: save diagnostics, stop.

#### 12. Stop during a jog

This is the one check that needs a second person or a second pointing device. The Stop button
needs a mouse click, and your mouse is busy holding the jog button. Use a touchscreen (hold the jog
with a finger and press Stop with the mouse) or ask the person leading the test to stand at the PC
and press Stop when you say. Nobody goes near the arm. If neither is possible, write "not done"
and say so; the reviewer decides.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %.
- **Do:** hold **J6 +**. After about 3 seconds the Stop button is pressed once. Keep holding the jog
  button until the arm is at rest, then let go. Read the Log. Then press **Clear Stop**.
- **You must see:** the arm stops (the dashboard makes a planned stop); the top bar shows "Stopped.
  Press Clear Stop to allow motion again." and the Stop status "The arm is at rest"; the motion
  status reads "Stopped: Stop was pressed or set."; the jog buttons are greyed out until Clear
  Stop. The Log shows "Motion ended (stop)." No "Sent a reset to the robot" or "Sent a disable
  to the robot", and no `ResetRobot()` or `DisableRobot()` in the Log.
- **If not:** an arm that was still moving after 1.5 seconds: the dashboard will start sending a
  reset and a disable; the physical E-stop is the answer. The full-screen "Press the emergency stop
  button" message is for that case. Save diagnostics afterwards and report: Stop did not work.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 13. A second tab cannot jog

- **Do:** with the arm "Ready." in tab 1, open `http://localhost:8000` in a new tab (tab 2). Look at
  its jog and step buttons and try to press them. Close tab 2.
- **You must see:** in tab 2 the jog and step buttons are greyed out with the hint "Another tab
  has control"; pressing them does nothing, and the Log shows no "Motion started". Tab 1 is not
  affected.
- **If not:** a jog from tab 2 is a failure: release, E-stop if it moved, follow the list.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 14. A jog towards a soft limit stops there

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

This is the freeze test: a jog that is being held, and the dashboard process disappears. The arm
must come to rest by itself, because the stream of commands that was moving it has stopped. This
check does not test the watchdog that ends a jog when the dashboard keeps running but stops
hearing the held button (`heartbeat_lost`). That cannot be provoked safely at the robot: it needs
the page or the server to be frozen while the connection stays open, and it is covered by the
automated tests (the kill test, with the frozen-process variant on Linux, and the browser tests).
Your keyboard cannot be used while the mouse holds the button (Alt+Tab ends the jog), so the kill
is started on a timer.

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

The server is frozen by a small script on a timer, as check 16 kills it on a timer. Resource
Monitor is not used: clicking in another window takes the focus from the browser, and the page
ends a jog when its window loses focus (check 9), so the jog would be over before the server was
frozen. No second person is needed with the script. The browser keeps running while the server is
frozen.

- **Robot changes. The arm moves.** Hand near the E-stop. Speed 5 %. The arm is enabled and
  "Ready.". Use J6; it needs at least 10 degrees of room in the plus direction (the jog moves it
  about 5 degrees).
- **Do:**
  1. Save this script as `data\suspend_server.py`. It freezes the process whose PID you give it
     after a delay, for a number of seconds, and then lets it go on. It also lets it go on if you
     press Ctrl+C in its window.

     ```python
     import ctypes
     import sys
     import time
     from ctypes import wintypes

     PROCESS_SUSPEND_RESUME = 0x0800

     pid = int(sys.argv[1])
     delay_s = float(sys.argv[2])  # wait before the process is frozen
     hold_s = float(sys.argv[3])  # how long it stays frozen

     kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
     ntdll = ctypes.WinDLL("ntdll")
     kernel32.OpenProcess.restype = wintypes.HANDLE
     kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
     kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
     ntdll.NtSuspendProcess.argtypes = [wintypes.HANDLE]
     ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]

     handle = kernel32.OpenProcess(PROCESS_SUSPEND_RESUME, False, pid)
     if not handle:
         sys.exit(f"Cannot open process {pid} (Windows error {ctypes.get_last_error()}).")


     def wait_until(deadline_s):
         while time.perf_counter() < deadline_s:
             time.sleep(0.01)


     print(f"Freezing process {pid} in {delay_s:g} s for {hold_s:g} s.", flush=True)
     wait_until(time.perf_counter() + delay_s)
     status = ntdll.NtSuspendProcess(handle)
     frozen_at = time.perf_counter()
     try:
         if status != 0:
             sys.exit(f"The process could not be frozen (status {status:#x}). Nothing changed.")
         print("FROZEN", flush=True)
         wait_until(frozen_at + hold_s)
     finally:
         if status == 0:
             ntdll.NtResumeProcess(handle)
             print(f"RUNNING AGAIN after {time.perf_counter() - frozen_at:.2f} s", flush=True)
         kernel32.CloseHandle(handle)
     ```

  2. Open a second Command Prompt in the `cr3-dashboard` folder. Run `type data\state\server.json`
     and read the number after `"pid"`.
  3. In the browser, read J6's angle in the Status panel and **write it down** as "before".
  4. In the Command Prompt run `py -3.14 data\suspend_server.py` followed by the PID, then
     `10 3`, and press Enter: after 10 seconds it freezes the server for 3 seconds. Switch to the
     browser at once. When about 6 seconds have passed, press and hold **J6 +**. Keep holding
     through the freeze and after it, and watch the arm. The Command Prompt prints "FROZEN" and
     "RUNNING AGAIN". **Write down what the arm did while the server was frozen** (for example
     "kept turning for about 1 s, then stood still", or "stood still at once", or "kept turning
     the whole time"). Keep holding until the page shows that Stop is set and the arm is at rest,
     then let go. If the arm is still turning when the server runs again, or you have any doubt:
     physical E-stop.
  5. Read J6's angle in the Status panel at once and write it down as "after 1". Wait 10 seconds
     by the clock. Read it again and write it down as "after 2". Glance at the other five angles
     too.
  6. Read the top bar, the Stop status and the Log (below). Then press **Clear Stop**, and when
     the top bar reads "Ready." press and hold **J6 −** for about 2 seconds, and let go.
- **You must see:**
  - **While the server was frozen:** no new values on the page (the numbers may go faded, with the
    word "stale"); that is the server being frozen, not the robot. What the arm does is the result
    of the check, not something that must happen in one particular way.
  - **After the server ran again:** the top bar reads "Stopped. Press Clear Stop to allow motion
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
  - The script cannot open the process ("Cannot open process"): the PID is wrong or the server
    runs as another user. Do not freeze the server by other means. Write "not done" and why.
  - The page stays "not connected" after "RUNNING AGAIN": close the `start.bat` window, start the
    dashboard again, and report it.
- **If the arm does anything else:** the list in "Rules for the whole phase".

#### 18. The physical E-stop pressed during a jog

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

The robot reports its orientation as three angles, and the dashboard has to know which of two
possible conventions they follow before it can plan a step that turns the tool or moves along
the gripper's own axes. It learns it from the robot's quaternion (the same orientation in another
form) as the arm passes through at least three clearly different tool orientations in one run of
the dashboard. Nothing is remembered between runs: after every start the dashboard has to learn
it again.

- **Do:** with the arm "Ready." and a fresh start of the dashboard, set **Frame** to Gripper, and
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
  on the sheet below. After each joint press **Save diagnostics** and write the name down.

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

These two commands never connect to the robot and send it nothing.

- **Do:** with the last zip of check 22 (the one saved after J6, which holds all 48 records), in a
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
  Enable, set the speed to 5 %, then jog J6 + and J6 − once each at 5 % and once at 25 %.
  Save diagnostics: the reviewer reads in `robots\cr3\motion_health.json` that the calibration's
  source is the applied file and that the five values are the ones applied.
- **If not:** exit codes: 0 done; 1 refused or failed (nothing was changed); 4 `config.yaml`
  unusable; 5 a dashboard is running. Read the line before it.

#### 24. Diagnostics after, and what the review reads

- **Do:** press **Save diagnostics** with the arm enabled and still; write the name down as "after".
- **You must see:** a zip path. The zip holds, for each robot, `motion_tail.jsonl`,
  `motion_records.jsonl`, `motion_health.json` and `plans.jsonl`.
- **What the review reads:** in `motion_health.json` the longest interval between two loop ticks
  (at most 45 ms) and no skipped tick, `servoj_replies` (`seen` or `none_seen`), the calibration's
  source, the orientation status and the kinematics call statistics; in `motion_records.jsonl` the
  peak measured tool speed of every motion (never above 250 mm/s), any fault, and the lag and stop
  distance of every jog, which is the table of check 23. You only upload.

#### 25. A step beyond reach (only with the go-ahead of the person leading the test)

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

Hand over, with the zips and the recordings: the two files of "Before the first motion" and what
you saw or heard at the arm; the names "before" (check 2) and "after" (check 24); the script
output and the recording of check 3; the six script outputs and six recording names of check 7;
the time from letting go to "Ready." for each joint (check 8); the directions of check 5 for each
joint; the rebound of check 6; the end reason of check 10 (released, connection closed or
heartbeat lost); the angle at which check 14 stopped; the timing of check 16; for check 17: J6's
angle "before", "after 1" and "after 2", what the arm did while the server was frozen, the exact
words of the Stop status and the Log lines for the fault and the reset with the reset's reply,
the "FROZEN" and "RUNNING AGAIN" lines and how long the arm took to be at rest; for check 18: the
alarm text, the exact words of the Stop status, the Log lines for the fault and the reset with
the reset's reply, whether a `DisableRobot()` line appeared, how long Power On took, and anything
that moved or made a noise at the release; the poses and convention of check 19; the deviations
of check 20; the Log lines you did not expect in check 21; for check 22 the tally, the UTC time
you wrote down and whether the dashboard was restarted during the run; for check 23 the report's
whole text (the "Used" and "Left out" lines, any "Clamped" line and any "8-degree rule" line
included) and file, the calibration's five values and the time you applied them; the result of
check 25; for each check that says "not done", why; the joint limits and the reach in force (the
reach as the jog panel showed it); and anything the arm did that you did not expect.

### Marking Phase 3 as passed

Only when every check above is done, none was marked failed (a check marked "not done" needs the
reviewer's decision), check 3 was done and its script printed `ok`, check 7 was done for every
joint and the line of each held joint printed `ok`, checks 17 and 18 were done and their
results (the angle after the reset, the alarm path) have been read by the person leading the test,
the zips and recordings have been uploaded and their results have been reviewed:

```
scripts\phase.bat pass 3 --robot cr3
```

This runs `python -m backend.tools.phase pass 3 --robot cr3`. The dashboard must be closed first and
the command must be typed at the PC. Type the confirmation exactly as the tool shows it. Marking
Phase 3 as passed unlocks saved points, go-to, drag mode and the gripper on the robot; nothing
moves for those until a later version of the dashboard that implements them is installed.
