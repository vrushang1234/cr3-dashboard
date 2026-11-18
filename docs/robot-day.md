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
  folder run it on the recording (the same script is used for the Phase 3 comparison):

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
> Phase 3 does not pass without it. (The Phase 3 section is written later.)
