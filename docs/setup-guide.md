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
4. Fetch the tested version and select it: `git fetch --tags` and then `git checkout phase-1`
   (use the tag you were told to use).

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
3. Leave `joint_limits_deg: null` until the controller's joint limits have been read in
   DobotStudio Pro and written down (see `docs/robot-day.md`).
4. Save the file.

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

Do not mark a phase as passed before its test has passed on the robot.

## 8. Start the dashboard

Double-click `scripts\start.bat`, or run it from a Command Prompt. See `docs/operator-guide.md`.

## Updating

1. Close the dashboard (close its window, or press Ctrl+C in it).
2. In the `cr3-dashboard` folder: `scripts\update.bat --to phase-1` (the tag you were told to
   use). The update refuses to run while the dashboard is open, and refuses if tracked files in
   the folder have been changed.
3. It prints where you were (`To come back: update --to ...`). Write it down: that is how you go
   back.
4. It runs setup for you. When it ends with `Setup finished.`, start the dashboard again.

To go back to an earlier version: `scripts\update.bat --to phase-0` (or the commit it printed).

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
