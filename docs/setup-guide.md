# Setup guide: the bench PC

How to install the dashboard on the Windows bench PC, starting from a fresh Windows account.
Do this once, and again after every update. Nothing here touches the robot.

Every command is typed in a **Command Prompt** (press the Windows key, type `cmd`, press Enter),
in the `cr3-dashboard` folder unless a step says otherwise.

## 1. Install three programs

Install each one for your own account. No administrator rights are needed.

1. **git**: <https://git-scm.com/download/win>. Accept the default choices.
2. **Python 3.14**: <https://www.python.org/downloads/windows/>. Keep the option that installs
   the `py` launcher.
3. **Node.js 26**: <https://nodejs.org/>. The major version must match the number written in the
   file `frontend\.nvmrc` in the code folder. Node.js is only used to build the web page, once
   per update.

Close the Command Prompt and open a new one, so that it finds the new programs. Check them:

```
git --version
py -3.14 --version
node --version
npm --version
```

`py -3.14 --version` must print `Python 3.14.` followed by a number. If one command is not
found, install that program again.

## 2. Get the code

1. Go to the folder where the code should live.
2. The first time only: `git clone https://github.com/vrushang1234/cr3-dashboard.git`
3. `cd cr3-dashboard`
4. Fetch the tested version and select it: `git fetch --tags` and then `git checkout phase-3`
   (use the tag you were told to use: `phase-1` is the monitoring-only dashboard, `phase-2` adds
   power, enable, disable, clear errors, Stop and the control lock, `phase-3` adds jog and
   Cartesian steps, which **move the arm**).

## 3. Run setup

```
scripts\setup.bat
```

Setup installs the packages, builds the web page and checks the result. It takes a few minutes
and is safe to run again at any time. Each step prints one line starting `[PASS]`, `[WARN]` or
`[FAIL]` or a plain progress line. A failed step says what to do.

The last line is one of:

- `Setup finished.` Go to section 4.
- `Setup did not finish: N step(s) failed.` Read the lines marked `[FAIL]`, do what they say and
  run `scripts\setup.bat` again. Section "If setup stops" below lists the usual causes.

Setup also creates a file `config.yaml` from `config.example.yaml` if there is none. This is your
local configuration; it is not part of the code and updates never overwrite it.

## 4. Check the configuration

1. Open `config.yaml` in Notepad.
2. Check that `address: host:` is the robot's address, `192.168.5.11`.
3. **Joint limits (Phase 3).** Leave `joint_limits_deg: null` until the controller's six joint
   limits have been read in DobotStudio Pro and written down (see `docs/robot-day.md`, Phase 3,
   Prepare step 4). Then write them as six pairs, J1 first: `joint_limits_deg: [[-178.0, 178.0],
   ...]` (lower, upper, in degrees; lower below upper; each inside the model's ceiling, J3 within
   -155 to 155 and the others within -360 to 360). Or enter them in the dashboard's Jog and steps
   panel, Joint limits section; it writes the same field. **They take effect when the dashboard is
   restarted.** Until all six are set no jog or step is possible. The dashboard stops each joint
   `joint_limit_margin_deg` (default 3.0, allowed 0.5 to 20) inside its limit.
3a. **Reach (Phase 3).** Under `robots:` then `end_effector:` the optional `reach_mm` (0 to 500,
   default 200) is the distance from the centre of the flange to the farthest point of the tool, in
   millimetres. It is an estimate and is used only to limit how fast the tool tip can move when a
   joint turns. Measure your tool; read at start.
3b. `limits:` holds the two speed caps, `joint_speed_cap_deg_s` (default 18, at most 36) and
   `tool_speed_cap_mm_s` (default 250, at most 250). Leave them. Lowering a cap is allowed; the
   applied motion calibration must still fit it, or motion is unavailable for that robot (the
   dashboard says so at start).
3c. `robots:` may also hold `straight_line_motion` (default `true`). Set it to `false` only if the
   Phase 0 report says the robot's kinematics commands are not usable, or after the dashboard
   told you that the robot raised an alarm for an unreachable pose. It switches off Cartesian steps
   and every kinematics query; joint jog is unaffected.
4. From Phase 2 on, check the **payload**: `robots:` then `payload:` holds `mass_kg` (default
   `1.3`) and `center_mm` (default `[0.0, 0.0, 60.0]`). The dashboard sends these numbers to the
   robot with every Enable. They describe the tool mounted on the arm's flange alone, not what it
   holds. If your tool is different, correct them before the first Enable. (They can also be
   changed in the dashboard's Payload section; the change takes effect at the next start.)
5. From Phase 2 on, `server:` has `idle_disable_s` (default `600`, allowed 60 to 3600): how many
   seconds with no browser connected before the dashboard disables an enabled arm. Leave it at the
   default except for the idle-timeout check in `docs/robot-day.md`, and put it back afterwards.
5a. `server:` also has `process_priority` (`normal`, `above_normal` or `high`; default
   `above_normal`). On Windows the dashboard runs at this priority so that a busy browser on the
   same PC cannot starve it. Leave it at the default; it is ignored on other systems.
6. Leave `reserve_stop_connection: false` unless the Phase 0 preflight reported
   `multi.dashboard.both_work`. When it is `true` the dashboard keeps a second connection to the
   robot that is used only for Stop commands.
7. Save the file. A changed `config.yaml` is read when the dashboard starts: close the dashboard
   first (disable the arm before closing it).

## 5. Check the installation

```
scripts\doctor.bat --no-robot
```

Every line should start with `[PASS]` or `[INFO]`. The last line reads `Result: PASS` or
`Result: PASS_WITH_WARNINGS`. A line that starts with `[FAIL]` says what to do; the same
causes are in `docs/troubleshooting.md`. Without `--no-robot`, the doctor also contacts the robot
and sends it `RobotMode()`, which only reads. Do that only on the bench, with nothing else
connected to the robot.

## 6. Check the network (bench only)

1. The PC's wired network address must start with `192.168.5.` (the PC is `192.168.5.10`).
2. In a Command Prompt: `ping 192.168.5.11`. Replies mean the cable and address are right.
3. Switch the robot to TCP/IP secondary development mode in DobotStudio Pro, then **close
   DobotStudio Pro completely**. It holds a connection to the robot, and the dashboard cannot
   connect while it is open.

## 7. Allow the dashboard to connect (Phase 0 gate)

The dashboard refuses to connect to a robot until the preflight has passed on it. Run the
preflight as `docs/robot-day.md` describes (`scripts\preflight.bat`). When it passes, mark Phase 0
as passed:

```
scripts\phase.bat pass 0 --robot cr3
```

The tool says what it unlocks and asks you to type a confirmation exactly as shown, for example
`cr3 phase 0 passed`. It must be typed at the PC. To see the current state of every robot:

```
scripts\phase.bat status
```

Do not mark a phase as passed before its test has passed on the robot. Each mark unlocks the
next phase's functions in the dashboard on that robot, and only for the robot and address named:

| Marked as passed | The dashboard on this robot may |
|---|---|
| nothing | nothing: it does not connect to the robot (only the preflight runs) |
| Phase 0 | watch, record, save diagnostics, run the self-test |
| Phase 1 | also power on, enable, disable, clear errors, set the speed, Stop and Clear Stop, use the control lock |
| Phase 2 | also joint jog and Cartesian steps (**these move the arm**; the `phase-3` version has them) |
| Phase 3 | also saved points, go-to, drag mode and the gripper (once a version that has them is installed) |

Phase 2's test is in `docs/robot-day.md`; mark it only after every check has passed:
`scripts\phase.bat pass 2 --robot cr3`. Phase 3's test is in the same file; mark it the same way
(`scripts\phase.bat pass 3 --robot cr3`) only after every check has passed and its results have
been reviewed. The server reads the marks when it starts, so a change
takes effect the next time the dashboard is started. Never edit the phase-lock file by hand. If the
server cannot read it, every robot stays locked and the doctor says why.

The dashboard asks for Enable to be pressed in every new server session before the arm is treated
as ready, even if the arm is found enabled.

## 8. Start the dashboard

Double-click `scripts\start.bat`, or run it from a Command Prompt. See `docs/operator-guide.md`.

## Updating

1. Press Disable in the dashboard if the arm is enabled and wait for "disabled". Then close the
   dashboard (close its window, or press Ctrl+C in it).
2. In the `cr3-dashboard` folder: `scripts\update.bat --to phase-3` (the tag you were told to
   use). The update refuses to run while the dashboard is open, and refuses if tracked files in
   the folder have been changed.
3. It prints where you were (`To come back: update --to ...`). Write it down: that is how you go
   back.
4. It runs setup for you. When it ends with `Setup finished.`, start the dashboard again.

To go back to an earlier version: `scripts\update.bat --to phase-2` (or the commit it printed).
Marks of passed phases are kept in `data\state` and are not changed by an update or a rollback.

**Calibration files.** The motion calibration made by the Phase 3 characterisation run
(`scripts\characterise.bat`, see `docs/robot-day.md`) is kept in `data\state\motion-calibration\`,
one file per robot (`cr3.json`; the tool prints where it keeps the backup of the previous one). It belongs to that robot at that address
only, is read when the dashboard starts, and is not changed or removed by an update or a rollback.
A version without Phase 3 ignores it. Marks of passed phases and calibration files are never part
of the tracked code and are not overwritten by an update.

## Checking a new version on this PC

Run the tests on this PC after every `update`, and before a robot session on a new version. They
take about 10 to 20 minutes; the PC stays usable but will be busy.

1. Press Disable in the dashboard if the arm is enabled and wait for "disabled". Close the
   dashboard. The test tool refuses to start while the dashboard is open.
2. Double-click `scripts\test.bat`, or run it from a Command Prompt in the `cr3-dashboard` folder.
   Add `--browser` to include the browser tests (they open a browser window and use the PC's
   graphics card; leave the mouse and keyboard alone while they run). `--quick` runs a shorter
   subset. The first run downloads the test tools and needs the internet; later runs only
   check them.
3. Leave the PC alone until it prints `RESULT: PASSED` or `RESULT: FAILED` and a line
   `Results file: ...`. Timing tests are sensitive to other programs: close everything else first.
4. Upload that file by hand, as you were told. Nothing is sent automatically. If the result is
   `FAILED`, do not start a robot session on this version until you have heard back.

The tests use only this PC: they never contact the robot, and they stop with an error if any
test tries to. They change nothing in `config.yaml`, the phase marks or your saved data; the only
thing they write there is the folder `data\test-results`.

## If setup stops

| Message | What to do |
|---|---|
| `This tool needs Python 3.14. Found ...` | The wrong Python ran. Use `scripts\setup.bat`, not `python` directly. |
| `Python 3.14 was not found. Install it from python.org for your own account.` | Install Python 3.14 with the `py` launcher, open a new Command Prompt. |
| `Install Node.js N from nodejs.org for your own account, then run this again.` | Install the Node.js major version named in the message. |
| `Stop the dashboard before ...` or exit code 5 | The dashboard is running. Close its window, then try again. |
| `Run scripts\setup.bat (or scripts/setup.sh), which uses the system's Python.` | Do not run setup from inside the `.venv` environment. |
| A step that downloads fails | The PC needs internet access for setup and updates. Check the connection and run it again. |
| `The configuration ...` lines | `config.yaml` has a mistake; the line names the field. Fix it and run setup again. |

If something else fails, run `scripts\doctor.bat --no-robot` and keep the text it prints.
