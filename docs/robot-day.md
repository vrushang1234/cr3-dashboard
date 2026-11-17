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
