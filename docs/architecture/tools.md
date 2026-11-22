# Command-line tools

Five tools the operator runs on the bench PC, and the server process they manage:
`setup`, `update`, `start`, `doctor`, `phase` (`PLAN.md` section 10, items 35 and 41). All are
built in M2. The preflight tool is specified in `preflight.md` and is unchanged.

Four more tools belong to the robot test of Phase 3 and are not part of daily use:
`reset_check` (section 9), `suspend_server` (section 10), `check_speeds` (section 11), and
`characterise`, which is specified with the measurement it serves in `motion.md` 16. They follow
the common rules of section 1 and its exit codes: 0 done or passed, 1 failed or refused, 2 invalid
options, 3 wrong Python, 4 configuration (where they read it), 5 a server is running (where they
need it stopped), 70 and 130 as for every tool.

One tool belongs to the robot test of Phase 4: `check_path` (section 12). Like `check_speeds` it
reads a recording and nothing else.

Contents: 1 common rules · 2 setup · 3 update · 4 start and the server process · 5 doctor ·
6 phase · 7 the UI build and its swap · 8 wrappers · 9 reset_check · 10 suspend_server ·
11 check_speeds · 12 check_path

## 1. Common rules

- Each tool is a module `backend/tools/<name>.py` with `main(argv: Sequence[str] | None = None) -> int`,
  run as `python -m backend.tools.<name>`. `main` returns the exit code and never calls `sys.exit`
  (except `argparse` for invalid options).
- **First check, before anything else:** `sys.version_info[:2] == (3, 14)`. Otherwise print
  `This tool needs Python 3.14. Found <version>.` and return 3.
- `setup` and `update` run **before the environment exists**, on the system's Python: they and
  everything they import use the standard library only. `start`, `doctor` and `phase` run on the
  environment's Python and may import `backend.core`, `backend.session` and `backend.robot`.
  No tool imports `backend.sim`.
- Console output is ASCII (`README.md` 5). One line per step or check, in the preflight's style:
  `[PASS] D04 Node.js: v26.3.0.` Every failure line says what to do. No tool prints a traceback;
  an unexpected error prints one line and returns 70, with the traceback appended to
  `data/logs/tools.log`.
- The repository root is `Path(backend.__file__).resolve().parent.parent`. Tools work from any
  current directory.
- External programs (`git`, `node`, `npm`, `pip`) are run through one function that tests can
  replace. Their output is shown as it arrives. A missing program is a failed step, not a crash.
- No tool sends anything to the robot except `doctor`, which sends `RobotMode()` only (section 5),
  and `reset_check`, which sends one `ResetRobot()` after a typed confirmation (section 9).
  `suspend_server` (section 10) opens no connection to the robot at all.
  **On a machine that is not on the robot network, and in every test, `doctor` runs with
  `--no-robot` or with a configuration that points at a fake robot.**

| Exit code | Meaning | Tools |
|---:|---|---|
| 0 | done; for `doctor`, no check failed | all |
| 1 | a step or check failed, or the tool refused | all |
| 2 | invalid options | all |
| 3 | wrong Python version | all |
| 4 | the configuration is missing or invalid | `start`, `doctor`, `phase`, server |
| 5 | a server is already running | `setup`, `update`, `start`, `phase`, server; since M7 also `preflight`, for the robot lock (`preflight.md` 1) |
| 6 | the server's port is in use by something else | `start`, server |
| 7 | the UI build is missing or does not match the server | `start` |
| 70 | unexpected internal error | all |
| 130 | interrupted with Ctrl+C | all |

"A server is running" means the checkout lock of the default data directory is held
(`session.md` 3); the message names the pid and port from `server.json`.

## 2. `setup`

```
python -m backend.tools.setup [--dev] [--skip-ui] [--recreate-venv]
```

Installs or repairs everything after a `git clone` or a pull. Safe to run again at any time.
Steps, in order; a failed step stops the run with exit code 1 unless noted:

| # | Step | Detail |
|---:|---|---|
| S1 | Python | the check of section 1. Also refuse (exit 1) when running from the repository's own `.venv`: "Run scripts\setup.bat (or scripts/setup.sh), which uses the system's Python." |
| S2 | server not running | else exit 5 |
| S3 | git | `git --version`; a missing git is a warning (only `update` needs it) |
| S4 | Node.js | `node --version` must have the major version in `frontend/.nvmrc`; `npm --version` must work. Skipped with `--skip-ui`. Failure: "Install Node.js {major} from nodejs.org for your own account, then run this again." |
| S5 | environment | create `.venv` with `python -m venv .venv` if it does not exist. If it exists with a Python other than 3.14: fail, unless `--recreate-venv`, which deletes and recreates it |
| S6 | packages | `<venv python> -m pip install --require-hashes -r requirements.lock` (`requirements-dev.lock` with `--dev`), then `pip check` |
| S7 | UI | `npm ci` in `frontend/`, then the build and swap of section 7. Skipped with `--skip-ui` |
| S8 | configuration | if `config.yaml` does not exist, copy `config.example.yaml` to it and say so. Then validate it with the environment's Python; an invalid file is reported with its field messages and makes the run fail at the end, after S9 |
| S9 | data directories | create `data/` and the folders of `core.md` 9 |
| S10 | doctor | run `<venv python> -m backend.tools.doctor --no-robot` and show its report; its failures make the run fail |

Last line: `Setup finished.` or `Setup did not finish: {n} step(s) failed.`

## 3. `update`

```
python -m backend.tools.update [--to REF] [--no-fetch]
```

| # | Step | Detail |
|---:|---|---|
| U1 | Python | section 1 |
| U2 | **server not running** | else exit 5: "Stop the dashboard before updating (close its window or press Ctrl+C in it)." Nothing has been changed |
| U3 | clean checkout | `git status --porcelain --untracked-files=no` must be empty; else exit 1 listing the changed files |
| U4 | record where we are | print `Now at {commit} ({tag or branch}). To come back: update --to {commit}` |
| U5 | fetch | `git fetch --tags origin`, unless `--no-fetch` |
| U6 | move | with `--to REF`: `git checkout --detach REF`. Without it, on a branch: `git pull --ff-only`. Without it, on a detached head: exit 1, "This checkout runs a fixed version. Say which one to move to: update --to COMMIT (the tested version) or a tag." followed by the available `phase-*` tags |
| U7 | install and build | run `<same python> -m backend.tools.setup` **as a new process**, so the code just checked out is what runs. Its exit code is the result |

The PC runs a fixed version (`PLAN.md` item 38): moving to it is `update --to REF`, and going back
is `update --to` the commit that step U4 printed. For a test on the robot `REF` is the tested
version, the commit the accepted bench run ran on, the same for every phase; the phase lock, not an
older checkout, keeps a later phase's capabilities locked (BOARD.md ruling 157(a)). The tags
`phase-0` to `phase-2` are history. If the UI build fails in U7 the previous build is still in place
(section 7), but it no longer matches the server, so `start` refuses with exit 7 until `update`
succeeds or is rolled back.

## 4. `start` and the server process

### 4.1 `start`

```
python -m backend.tools.start [--sim] [--config PATH] [--port N] [--data-dir DIR] [--ui-dir DIR]
                              [--no-browser] [--no-restart]
```

`start` checks, then runs the server as a child process and watches over it.

| # | Check | On failure |
|---:|---|---|
| T1 | Python; running from the repository's `.venv` | 3; or 1 "Run scripts\setup.bat first." |
| T2 | configuration loads (`core.md` 2.4). With `--sim` and no `config.yaml`, `config.example.yaml` is used | 4, with every field message |
| T3 | no server running on this data directory; without `--sim`, the robot lock is free | 5 |
| T4 | `127.0.0.1:<port>` can be bound | 6: "Port {port} is in use by another program. Close it, or set server.port in config.yaml." |
| T5 | the UI build (section 7): present, valid, and its `apiSchemaSha256` equals the server's; and, unless `--ui-dir` is given, its `gitCommit` equals the checkout's `HEAD` when both are known | 7: "The user interface is missing or out of date. Run scripts\update.bat (or scripts\setup.bat)." |
| T6 | the phase-lock file reads (`session.md` 8) | not fatal: a warning; the server will lock every robot |

Then:

1. Start the child: `<same python> -m backend.api` with the same `--sim`, `--config`, `--port`,
   `--data-dir`, `--ui-dir`.
2. Poll `GET /api/v1/health` every 0.25 s for up to 20 s. When it answers, print
   `Dashboard: http://localhost:{port}` and, on the first launch only and unless `--no-browser`,
   open that address in the default browser.
3. Wait for the child.

| The child ended with | `start` does |
|---|---|
| 0, 130, or after `start` itself was asked to stop | exits with the same code |
| 2, 3, 4, 5, 6 (a refusal to start) | exits with the same code; restarting would not help |
| anything else (a crash) | prints "The dashboard server stopped unexpectedly (exit code {n}). Restarting ({k} of 5)." waits 2 s, and starts it again. After five restarts within 600 s, or with `--no-restart`, exits 70 |

On Ctrl+C or a console close event `start` does not kill the child: the child receives the same
event and runs its own shutdown (`session.md` 10). `start` waits for it for up to 6 s and exits
with its code. On `SIGTERM` (not Windows) it forwards the signal to the child first.

`--ui-dir DIR` serves a build from another folder (for UI development with a watching build). It
changes nothing about origin protection.

### 4.2 The server process, `python -m backend.api`

```
python -m backend.api [--sim] [--config PATH] [--port N] [--data-dir DIR] [--ui-dir DIR]
```

It can be run directly (tests do) and therefore repeats every check that protects the robot.
Start-up order:

1. Python version (3). Load and validate the configuration (4).
2. Take the checkout lock; unless every robot is simulated, take the robot lock (5). Write
   `server.json`.
3. Configure logging (`core.md` 11).
4. With `--sim`: start the fake-robot processes (`core.md` 3.5).
5. Read the phase lock and compute each robot's grant (`session.md` 8).
6. Draw the token and the instance id. Read the UI build (section 7) and compare schema hashes
   (`api.md` 9).
7. Build the registry and start it. Install the exit handlers (`session.md` 10).
8. Bind `127.0.0.1:<port>` (6 if it cannot) and serve. `gc.freeze()`. Publish the `server`
   event `started`.

It listens on `127.0.0.1` only. It ends through the shutdown sequence of `session.md` 10.1 with
exit code 0, or 130 after Ctrl+C. Any other way of ending is a crash, which `start` answers by
restarting.

## 5. `doctor`

```
python -m backend.tools.doctor [--config PATH] [--no-robot] [--json]
```

Checks the installation and says what to fix. It changes nothing. Statuses and the verdict are
the preflight's (`preflight.md` 4): `PASS`, `WARN`, `FAIL`, `INFO`, `SKIP`. Exit code 1 if any
check failed, else 0. `--json` prints one JSON object (`format_version` 1, `verdict`, `checks`
with `id`, `title`, `status`, `message`) instead of the lines.

| Id | Title | Passes when | Otherwise |
|---|---|---|---|
| D01 | Python | exactly 3.14, and it is the repository's `.venv` | FAIL: run the setup script |
| D02 | Packages | every `name==version` in `requirements.lock` that applies to this platform is installed at that version | FAIL: run the setup script; names the first three that differ |
| D03 | Version | INFO: server version, commit, tag if `HEAD` is exactly a tag (one tag only: when the commit carries two, as the tested version carries `phase-3` and `phase-4`, `git describe` names one of them, so a check of the version compares the commit, never the tag; BOARD.md rulings 157(a) and 165(d)), and whether tracked files are modified (WARN if they are) | WARN if git is missing |
| D04 | Node.js | `node` has the major version of `frontend/.nvmrc` and `npm` runs | FAIL, or WARN if D05 passes (Node is only needed to build) |
| D05 | User interface build | the checks of T5 | FAIL: run the update script |
| D06 | Configuration | `config.yaml` exists and is valid; INFO line per robot | FAIL with the field messages; later robot checks are skipped |
| D07 | Data directory | it can be written, and at least 2 GB are free | FAIL if not writable; WARN below 2 GB |
| D08 | Server | INFO: "not running", or "running (process {pid}, port {port}, version {v})" when the checkout lock is held and `GET /api/v1/health` answers | FAIL if the lock is held but health does not answer within 2 s |
| D09 | Port | the server is running, or `127.0.0.1:<port>` can be bound | FAIL as T4 |
| D10 | Phase lock | the file is absent or valid; INFO line per robot: "cr3: Phase 1 passed; next to test: Phase 2" | FAIL if unreadable: every robot is locked until it is repaired |
| D11 | Timer | `time.get_clock_info("perf_counter").resolution <= 1e-6`, and of 200 sleeps of 10 ms none overshoots by more than 5 ms | WARN |
| D12 | Robot connection | for each robot: the dashboard and feedback ports accept a connection within 3.0 s | FAIL with the preflight's C02 message |
| D13 | TCP mode | `RobotMode()` is answered | FAIL with the preflight's C03 messages for either not-in-TCP-mode form |
| D14 | Status packets | a valid packet arrives within 1.0 s and its `robot_type` is the configured model's | FAIL with the preflight's C05 or C06 message |
| D15 | Process priority | the priority class in force equals `server.process_priority` (BOARD.md ruling 31) | INFO "not applicable" on systems other than Windows; PASS when in force; WARN on a mismatch, with both values; SKIP when D06 failed |

D12 to D14 are skipped with `--no-robot`; when D06 failed; and **when a server is running**
("The dashboard is connected to the robot; look at its status there."), because only one program
talks to the robot at a time. They use `ReadOnlyDashboard` and `PacketStream`, send nothing but
`RobotMode()`, never open the motion port, and close every socket before returning. They run
whatever the robot's phase level is: they are a subset of what the preflight does.

## 6. `phase`

```
python -m backend.tools.phase status [--config PATH]
python -m backend.tools.phase pass PHASE --robot ID [--note TEXT] [--config PATH]
python -m backend.tools.phase revoke --robot ID --to (none|0|1|2|3) [--note TEXT] [--config PATH]
```

The only writer of the phase-lock file (`session.md` 8).

**`status`** prints, per configured robot, the level, what it unlocks and what the next phase
would unlock, and the history. It also explains a file that cannot be read. Exit 0 (1 if the file
is unreadable).

**`pass PHASE`** marks phase 0 to 4 as passed on one robot. It refuses, with exit 1 and nothing
written, unless all of these hold:

| Rule | Message when broken |
|---|---|
| the robot id is in the configuration | "There is no robot \"{id}\" in config.yaml." |
| the phases go in order: the robot's level is exactly `PHASE - 1` (none for phase 0) | "Phase {n} cannot be marked as passed on {id}: the last phase passed there is {level}." |
| no server is running (exit 5) | "Stop the dashboard first. The change takes effect when it is started again." |
| standard input is a terminal (`sys.stdin.isatty()`) | "This command must be typed at the PC." |
| the operator types the confirmation exactly | "Not confirmed. Nothing was changed." |

Before asking, it prints what is about to be unlocked, for example:

```
Robot cr3 at 192.168.5.11
Marking Phase 1 as passed will unlock: power on, enable, disable, clear errors, speed, Stop, control lock.
Only do this after the Phase 1 robot test has passed on this robot.
Type "cr3 phase 1 passed" to confirm:
```

The confirmation is the robot id, the word `phase`, the number and the word `passed`, separated by
single spaces. On success it appends a history entry (`action` `pass`, the phase, the UTC time, the
server version, the note), writes the file atomically with a backup (`core.md` 9), and prints
`Phase {n} is now marked as passed on {id}. Start the dashboard to use it.`

**`revoke`** lowers a robot's level, with the same refusals and the confirmation
`{id} back to {level}`. It can only lower.

If the file exists but cannot be read, `pass` and `revoke` refuse and `status` says: "Move
{path} away (it is kept in data/backups/phase-lock/) and mark the phases again."; the tool itself
never discards it.

There is no option that skips the confirmation, the order or the terminal check.

## 7. The UI build and its swap

Built UIs live in the data directory, never in git:

```
data/ui/
  current.json                  {"format_version": 1, "build_id": "...", "previous_build_id": "..." | null}
  builds/<build id>/            index.html, build-info.json, assets/, ...
```

**The server serves `data/ui/builds/<build_id>/`** for the `build_id` in `current.json`, read
once at start (or the folder given by `--ui-dir`).

A build is **valid** when: `index.html` exists and contains `__CR3_SESSION_TOKEN__` exactly once;
`build-info.json` is JSON with a non-empty `buildId` and an `apiSchemaSha256`; and every name in
its `files` list exists.

`setup` step S7:

1. `npm ci` in `frontend/`.
2. Build into a fresh temporary folder: `npm run build -- --outDir <data>/ui/builds/.tmp-<random>`.
3. Check that the result is valid and that its `apiSchemaSha256` equals the hash of
   `backend/api/openapi.json` in the checkout.
4. Rename the temporary folder to `builds/<buildId>`.
5. **Swap:** write `current.json` atomically (`core.md` 9) with the new `build_id` and the old one
   as `previous_build_id`. This single file replacement is the swap.
6. Delete every folder under `builds/` except the current and the previous build, and any stale
   `.tmp-*` folder.

If any of 1 to 4 fails, `current.json` is untouched and the temporary folder is deleted: **the
last good build stays in place**. Because `setup` and `update` refuse to run while a server is
running, a build is never replaced under a running server.

## 8. Wrappers

`scripts/` holds one `.bat` and one `.sh` per tool, each a few lines with no logic beyond finding
Python. `.bat` files have CRLF line ends (`.gitattributes`); `.sh` files are executable and start
with `#!/bin/sh`.

| Wrapper | Runs | With |
|---|---|---|
| `setup`, `update`, `preflight` | `-m backend.tools.<name>` | the system's Python 3.14: `py -3.14` on Windows, `python3.14` elsewhere |
| `start`, `doctor`, `phase` | `-m backend.tools.<name>` | the environment's Python: `.venv\Scripts\python.exe`, `.venv/bin/python` |

Every wrapper: changes to the repository root (the parent of its own folder); passes all its
arguments through; exits with the tool's exit code.

- If the Python it needs is not found: the system wrappers print "Python 3.14 was not found.
  Install it from python.org for your own account." and exit 3; the environment wrappers print
  "Run scripts\setup.bat first." (`scripts/setup.sh`) and exit 1.
- A `.bat` wrapper whose tool returned a non-zero code prints `Exit code {n}.` and runs `pause`, so
  a window opened by double-click does not vanish with its message, unless the environment variable
  `CR3_NO_PAUSE` is `1`.
- `start.bat` is what the operator double-clicks. Closing its window is a normal way to stop the
  dashboard (`session.md` 10.2).

**`scripts\test.bat` and `scripts/test.sh`** run the bench run's test tool, `scripts/pc_tests.py`
(a developer tool on the system's Python, standard library only, not part of `backend/tools/`);
what it runs and the report it writes are `testing.md` 9.2 and `docs/development.md`. Two rules of
its report, from BOARD.md rulings 154(b) and 162(b): every fact of the machine has its line on
every system, and one that cannot be read says `unknown (why)` with the reason, never nothing;
and the variable `CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV`, for the tool's own
tests only, makes it skip its set-up and use an existing environment, which the report then
states in its first line, its options and its notes as not a real run.

## 9. `reset_check`

```
python -m backend.tools.reset_check --robot ID [--config PATH]
```

BOARD.md rulings 74 and 80. Every motion fault sends `ResetRobot()` at once, and nothing in the
dashboard sends that command to an arm at rest. This tool sends it once, to an arm that is at
rest, and records what the controller does, so that the first `ResetRobot()` this robot ever
receives is a deliberate one. It is run during the Phase 3 robot test (`docs/robot-day.md`),
first with the arm disabled, then with the arm enabled. It is not part of daily use.

**It sends exactly one command that changes the robot: `ResetRobot()`.** Apart from that it sends
`GetErrorID()` and reads the feedback port (the mode comes from the feedback packets). It never enables, disables, clears
an error or moves anything, and there is no option that makes it do so.

**Refusals**, checked in this order; each prints its message and sends nothing:

| Rule | Message when broken | Exit |
|---|---|---:|
| the robot id is in the configuration | "There is no robot \"{id}\" in config.yaml." | 1 |
| Phase 2 has passed on this robot (the phase-lock file, read only) | "ResetRobot cannot be checked on {id} before Phase 2 has passed there." | 1 |
| no server is running; the tool holds the checkout lock and the robot lock while it runs (the two locks a server takes), so no server can start | the running server's pid and port, then "Stop the dashboard first." | 5 |
| standard input is a terminal | "This command must be typed at the PC." | 1 |
| the dashboard port and the feedback port connect | "Cannot reach the robot at {host}: {reason}. Nothing was sent." | 1 |
| during 1.0 s of observation: feedback is fresh; the mode is 4 (disabled) or 5 (enabled, idle) throughout; `GetErrorID()` lists no error; the arm is at rest by the product's rest rule (ruling 4, the same code the core uses, not a copy) | "The arm must be at rest, with no alarm, disabled or enabled and idle. Found: {what}. Nothing was sent." | 1 |
| the operator types the confirmation `{id} reset` exactly | "Not confirmed. Nothing was sent." | 1 |

Before asking it prints the robot id and host, whether the arm is enabled or disabled, the six
joint angles, and: "This sends ResetRobot() to the robot once. Keep a hand at the emergency stop.
Nobody is near the arm."

After the confirmation it observes for another 1.0 s with the same rule and the same refusal,
because the operator may have taken a while to type. The "before" values of the result file are
those of the newest feedback packet received, taken right before the command is written, so the
tool's own waiting is never counted as silence.

**The feedback port is read by a thread of the tool** (BOARD.md rulings 96 and 103) that stamps each packet with
`perf_counter_ns` when it is received and does nothing else: it never waits on the dashboard
connection and does no file work, and the main thread never reads the port. A slow reply to
`GetErrorID()` or the time the operator takes to type therefore cannot show up as silence on the
port. If the reader fails (the connection closes, a socket error), that is reported as a failed
R05 and, before the command, as a refusal.

**The run.** It writes `ResetRobot()` once on the dashboard connection and waits for the reply
(the ordinary reply timeout of the dashboard client). It never sends it a second time, whatever
happens. It then observes for 3.0 s: every feedback packet's receive stamp, controller timestamp,
mode and joint angles, and one `GetErrorID()` at the end. Ctrl+C before the command is written
sends nothing (exit 130). **From the start of the write to the writing of the result file is one
guarded block**: a Ctrl+C in it is noted (`interrupted` true) and never skips a step, the
observation is cut short, the reader thread is stopped, the reply and `GetErrorID()` are still
collected where they can be, and the result file is written (up to three attempts), so once the
command has been written the file is, whatever interrupts. The exit code is then 130.

**Checks**, printed in the preflight's style:

| Id | Check | PASS | Otherwise |
|---|---|---|---|
| R01 | the reply | the reply names `ResetRobot` with ErrorID 0 | FAIL, with the raw reply, or "no reply within {t} s" |
| R02 | the arm held its position | no joint is more than 0.05 deg from its angle before the command at any time in the 3.0 s | FAIL, with the joint and the largest difference |
| R03 | the mode | the mode in the last 0.5 s equals the mode before | WARN when it differed in between and returned (the modes seen are listed); FAIL when it ends different, or when no packet arrived in the last 0.5 s |
| R04 | no alarm | `GetErrorID()` after the run lists no error | FAIL, with the ids, or because it could not be read |
| R05 | feedback kept arriving | on **both clocks**, no gap longer than 100 ms between the packets' receive stamps (including the silence from the last packet to the end of the observation) and none between the packets' controller timestamps, from the last packet before the write to the end of the observation | FAIL, with the longest gap of each clock and which exceeded the limit: "Feedback stopped: {n} ms between packets received and/or {n} ms between the controller's timestamps (limit 100 ms)."; "Feedback could not be watched: {reason}." when the reader failed |

R05 needs both clocks. A controller that holds its packets and delivers them late, with unbroken
timestamps, shows as a gap on the receive clock only; a controller whose own clock jumps while the
packets arrive on time shows as a gap on the controller clock only.

Exit 0 when no check failed, 1 otherwise. A FAIL means the fault paths of Phase 3 cannot be relied
on as specified on this robot: the operator stops the Phase 3 test and reports the file.

**The result file.** `data/reset-check/{id}-{UTC time, YYYYMMDDTHHMMSSZ}.json`, written
atomically, `format_version` 1: `robot_id`, `host`, `server_version`, `started_utc`,
`mode_before`, `enabled_before` (true for mode 5), `angles_before_deg`, `command`, `reply_raw`,
`reply_error_id`, `reply_time_ms`, `modes_seen` (the distinct modes after the command, in order of
first appearance, with the time each first appeared in ms after the write), `mode_after`,
`largest_move_deg` and `largest_move_joint`, `longest_feedback_gap_ms` (receive clock),
`longest_controller_gap_ms` (the controller's timestamps), `errors_after`, `observation_s`,
`interrupted`, and `checks` (id, status, text). It is written whenever the command
was written or may have been written, also when a check failed or the reply never came, and it
is written BEFORE the checks are printed, so that nothing that holds up the console can lose it.
If the write of the command had not returned when the wait for it ended, the tool cannot know
whether the command left: R01 fails with "The command may have been sent; no reply." and the file
says `sent` `unknown`. The diagnostics bundle includes
this robot's reset-check files (member `robots/{id}/reset-check/{file name}`), so they arrive with
the diagnostics the operator saves.

Timing follows the conventions: `perf_counter_ns`, sleeping to absolute deadlines, never paced by
a socket timeout.

## 10. `suspend_server`

```
python -m backend.tools.suspend_server --after SECONDS --for SECONDS [--config PATH]
```

BOARD.md rulings 102 and 106. Freezes the running dashboard server for a few seconds and lets it
run again. It exists for one check of the Phase 3 robot test: what the controller does when the
motion commands stop arriving while the connection stays open, and what the dashboard does when it
runs again (it finds that its motion loop was held up, sets Stop and sends `ResetRobot()`). The
operator cannot freeze the server by hand during a jog, because a click in any other window ends
the jog (the page ends a jog when its window loses focus). It is not part of daily use.

**It sends nothing to the robot and opens no connection to it.** It only stops and continues one
process of this PC: the server process (`python -m backend.api`) that holds the checkout lock of
the configured data directory. It never touches the `start` tool that watches over it.

| Rule | Message when broken | Exit |
|---|---|---:|
| `--after` is a number from 0 to 60, `--for` a number from 0.5 to 4; both are required. Four seconds is the most, because a control socket that is silent for 5 s is closed by the server (`session.md`), and the check must not lose the tab's control | `argparse` usage | 2 |
| the configuration loads | as the other tools | 4 |
| a server is running on this data directory | "No dashboard server is running. Start the dashboard first." | 1 |
| its process id is known and is not this tool's own | "The server process cannot be frozen: its process id is not known (data/state/server.json cannot be read). Nothing was changed." | 1 |
| the process named in `server.json` is the server: `GET /api/v1/health` on the port named there answers within 2 s with the same `instance_id`. (The lock alone does not prove it: after a server was killed, another tool can hold the lock while the file still names the dead server's process id, which the system may have given to another process.) | "The dashboard server named in data/state/server.json does not answer as that server. Nothing was changed." | 1 |
| the server process can be opened for suspending | "The server process (pid {pid}) cannot be frozen: {reason}. Nothing was changed." | 1 |

**The run.** It prints `Freezing the dashboard server (pid {pid}) in {after} s for {for} s. Ctrl+C
cancels.`, sleeps to an absolute `perf_counter` deadline, freezes the process, prints `FROZEN`,
sleeps to the second deadline, lets the process run again and prints
`RUNNING AGAIN after {seconds:.2f} s`. Exit 0.

**Letting the server run again must not depend on anything that can be held up.** A frozen server
with an enabled arm is the one state this tool must never leave behind, so:

- The release is made by a thread of its own, started BEFORE the freeze with the absolute time of
  the release. It does nothing else: it sleeps to that time and calls `resume_process`, again
  every 0.2 s for up to 3 s if the call fails. It never prints. The main thread only prints and
  waits for it.
- From the freeze until the release has been made, Ctrl+C does not interrupt the tool: it asks for
  the release at once (the release thread's time is brought forward to now), and the tool then
  ends with exit 130. A second Ctrl+C changes nothing. The tool's own handling of interrupts stays
  in place until its last line has been printed, and when the tool is the whole process an
  interrupt stays ignored until it has exited, so that a second Ctrl+C can neither cut off
  `RUNNING AGAIN` nor print a traceback (BOARD.md ruling 116(a)).
- The same is done when the tool is asked to end by other means while the server is frozen:
  `SIGTERM` and `SIGHUP` on POSIX; on Windows a console control handler for the close, log-off
  and shutdown events (`SetConsoleCtrlHandler`, as `platform_support` already installs for the
  server). The handler asks for the release and waits for it, up to 3 s, before the tool ends.
- Nothing is written to the console between the freeze and the release that the release waits
  for (a console window in which text is selected holds every write to it).
- A tool that is killed outright (`taskkill /F`, `kill -9`, loss of power) cannot release. The
  checklist says what to do when `RUNNING AGAIN` does not appear.

**A Ctrl+C before the freeze is answered with "Nothing was changed" from the first line on**
(BOARD.md ruling 147). The tool's own handling of an interrupt begins BEFORE the line
`Freezing the dashboard server ... Ctrl+C cancels.` is printed, not after the release thread has
been started. A Ctrl+C in the few hundred microseconds between that line and the start of the
handling used to be caught by the tools' common guard (section 1) and answered with a bare
`Interrupted.`, although nothing had been changed in either case (a test that presses Ctrl+C the
moment it sees the line failed 3 runs in 40; 0 in 40 since). So: from the moment the line that
offers Ctrl+C can be read, until the freeze, the answer is `Interrupted. Nothing was changed.`,
the release thread is cancelled, and the exit code is 130.

Messages: after a release `RUNNING AGAIN after {seconds:.2f} s`; after Ctrl+C before the freeze
`Interrupted. Nothing was changed.` (exit 130); after Ctrl+C or a request to end while frozen,
`RUNNING AGAIN after {seconds:.2f} s` and `Interrupted.` (exit 130). If the release fails for 3 s:
`The server process (pid {pid}) could not be let run again: {reason}. Close the dashboard's window
and start it again.` (exit 1).

**How.** Windows: `NtSuspendProcess` and `NtResumeProcess` of `ntdll` on a handle opened with
`PROCESS_SUSPEND_RESUME`, through `ctypes`. Other systems: `SIGSTOP` and `SIGCONT`. Both live in
`backend/core/platform_support.py` as `suspend_process(pid)` and `resume_process(pid)`, which raise
`OSError` with a plain reason; the tool has no platform code of its own. The same code path is
what the fault tests use to freeze a server during a jog on the fake robot, so the tool is tested
on every system the suite runs on.

Wrappers `scripts/suspend_server.bat` and `scripts/suspend_server.sh` (section 8).

## 11. `check_speeds`

```
python -m backend.tools.check_speeds still RECORDING.csv
python -m backend.tools.check_speeds moving RECORDING.csv --joint N
```

BOARD.md rulings 72 and 107. Reads a recording made with the Record panel and says whether the
joint speeds the robot reports agree with how its reported angles change. The product's rest rule
and its speed checks rely on those reported speeds, so the robot test checks them twice: with the
arm still (Phase 2) and with one joint moving (Phase 3). The tool replaces two scripts that the
checklist used to ask the operator to save and run. It reads one file and nothing else: no robot,
no server, no lock, and it may run while the dashboard runs.

**Input.** The CSV of a recording (`core.md`, the recorder): the columns `controller_time_ms`,
`host_time_s`, and for j = 1 to 6 `q_actual_deg_j{j}` and `qd_actual_deg_s_j{j}`. A file that
cannot be read, is empty, lacks a column, has a cell that is not a finite number, or has fewer than
two rows is refused with one line naming the problem (exit 1). So is a recording in which nothing
can be measured: one that covers less than 1.0 s by the controller's clock (the sum of the clock's
forward steps, so that a clock set back in the middle does not count against it), or that has no
window (below) at all. A check that passed because there was nothing to look at would be a wrong
pass.

**Windows**, the same for both modes. Time is the controller's own stamp
(`controller_time_ms / 1000`); the host's time is not used, because the dashboard reads packets in
bursts and the packets of one burst share a host time. Differences of time are compared after
rounding to the microsecond, so that a window of exactly 0.2 s is never lost to floating point.
For every row `i`, the window is the rows from the earliest row `s` with `t[i] - t[s] <= 0.2 s` up
to `i`; windows shorter than 0.19 s are skipped; where the controller's time goes backwards the
windows start again at that row. In each window, per joint: `speed[i]` is the mean of the reported
speeds (signed) and `rate[i]` is `(q[i] - q[s]) / (t[i] - t[s])` (signed). A window is a moving
window when `|rate[i]| >= 0.3 deg/s`; a joint with no moving window did not move.

**Plain figures per joint**, over all its windows: "reported up to" is the largest `|speed|`;
"measured up to" is the largest `|rate|`.

**How far the reported speed trails**, for a joint that moved. A controller may filter the speed
it reports, so that it trails the angle by some tens of milliseconds; that is not a disagreement,
and it is measured on its own. The search covers 0.4 s either way: for each shift `k` of whole
rows from `-K` to `+K`, with `K` the number of rows in 0.4 s (0.4 s divided by the median forward
step of the controller's clock, rounded; 50 at the robot's 8 ms), the pairs of that shift are the rows `i` for which the windows of
`i` and of `i + k` both exist in the same stretch of the controller's clock and at least one of the
two is a moving window; the cost of the shift is the mean of `|speed[i + k] - rate[i]|` over its
pairs (a shift with no pair is not considered). Of the shifts whose cost is within 1e-6 deg/s of
the smallest cost, the one nearest zero is taken, and of two equally near, the positive one. So a
recording in which no shift is better than another (a constant speed with no start or end in it)
gives shift 0. "Trails by" is the shift times the median forward step of the controller's clock,
in milliseconds (negative when the reported speed leads). If the shift taken is `-K` or `+K`,
the edge of the search, the delay could not be found: the line says so and the joint is
`DIFFERENT`. A reported speed that LEADS the angle is what a controller reporting its commanded
speed would show; within 200 ms it passes like a trailing one, and the line says `leads by`, so
that the reviewer of the robot test sees it.

**Figures at that shift**, for a joint that moved, over the pairs of the shift taken: "largest
difference" is the largest `|speed[i + k] - rate[i]|`; "typical ratio" is the median of
`|speed[i + k]| / |rate[i]|` over the pairs in which `i` is a moving window (for an even count, the
mean of the two middle values; if the shift taken has no such pair, the ratio cannot be given, the
line prints `n/a` for it and the joint is `DIFFERENT`); "opposite" is the number of pairs in which `i` is a moving window,
`|speed[i + k]| >= 0.15 deg/s`, and `speed[i + k]` and `rate[i]` have opposite signs. The floor of
0.15 deg/s keeps the noise of a reported speed that is still near zero from counting as a wrong
sign. For a joint that did not move, "largest difference" is taken at shift 0 over all windows,
and the ratio, the count and the delay are not given.

**`still`.** Every joint must have "reported up to" at most 0.25 deg/s and "measured up to" at
most 0.25 deg/s (the rest rule: no joint changes by more than 0.05 deg in 200 ms). One line per
joint ending in `ok` or `NOT STILL`.

**`moving --joint N`.** Joint N must have moved, and its line ends in `ok` only if all four hold:
the typical ratio is from 0.8 to 1.25 (the scale is right); "opposite" is 0 (the sign is right);
the delay was found and the reported speed trails or leads by at most 200 ms (the length of the
rest rule's own window); and the largest difference is at most 0.25 deg/s plus 25 % of that
joint's "measured up to" (the 25 % matches the scale that the ratio allows, so that this limit
catches a reported speed that is wrong in places, not one whose scale is within the allowance).
Otherwise the line ends in `DIFFERENT`, or in `DID NOT MOVE` if it did not move. Every other joint
must not have moved and must not report a speed: its line ends in `did not move`; in `MOVED` if
it has a moving window; in `REPORTS SPEED` if it did not move but its "reported up to" is above
0.25 deg/s (the rest rule reads all six reported speeds). `--joint` is required and
is 1 to 6. These limits are the checklist's own (BOARD.md rulings 109 and 111).

**Output.** First line: the number of rows and the length of the recording by the controller's
clock and by the host's. Then one line per joint with its figures to three decimals (the ratio to
two, the delay in whole milliseconds). Last line: `Result: PASS` or `Result: FAIL`. Exit 0 on
PASS, 1 on FAIL or a refused file, 2 for invalid options (the usage text of `argparse`). ASCII
only; no traceback (section 1).

The figures are computed by one pure function of the rows (no I/O), which the tests call directly;
every limit and constant above is a named constant in the module.

Wrappers `scripts/check_speeds.bat` and `scripts/check_speeds.sh` (section 8).

## 12. `check_path`

```
python -m backend.tools.check_path line RECORDING.csv [--max-mm X]
python -m backend.tools.check_path drift RECORDING.csv [--max-mm X] [--max-deg X]
```

Phase 4 (`docs/tasks/M6-phase4-points-gripper.md` section 14). Two checks of the Phase 4 robot
test are figures taken from a recording: that a linear go-to is straight (`PLAN.md` section 6:
within 1 mm) and that the arm holds still in drag mode with the hands off (`gripper.md` 11.5). By
BOARD.md rulings 106 and 107 nothing that decides a robot check is code pasted from the checklist,
so both are one tested tool. It reads one file and nothing else: no robot, no server, no lock, and
it may run while the dashboard runs. It sends nothing anywhere.

**Input.** The CSV of a recording (`core.md` 10.1): the columns `controller_time_ms`, `tcp_x_mm`,
`tcp_y_mm`, `tcp_z_mm`, `drag_status`, and for j = 1 to 6 `q_actual_deg_j{j}`. A file that cannot
be read, is empty, lacks a column, has a cell that is not a finite number, or has fewer than two
rows is refused with one line naming the problem (exit 1). Time is the controller's own stamp;
where it goes backwards the recording is refused ("The controller's clock went back at line {n}.").
Every message that names a place in the file names the FILE's line, the header being line 1 (the
first row is line 2), as `check_speeds` does; equal time stamps are accepted (BOARD.md ruling 119).

**What the positions are.** The `tcp_*` columns are the controller's own pose of the active tool
frame, computed by the controller from its measured joints. The tool therefore measures the path
as the controller reports it. It is not an independent measurement of the tool in space; the
checklist says so.

**`line`.** The recording must hold one move, from rest to rest:

| Step | Rule | Refusal (exit 1) |
|---|---|---|
| 1 | the first 0.25 s and the last 0.25 s (the rest windows; a window's end point is included) each hold at least two rows spanning at least 0.19 s, and are at rest: in each, the range of every `tcp` coordinate is at most 0.05 mm | "The recording must start before the move and end after it (the arm was moving at its {start or end})." |
| 2 | the start point `A` is the mean position of the first rest window, the end point `B` that of the last; `|B - A|` is at least 20.0 mm | "The move is shorter than 20 mm ({d} mm); nothing can be measured." |
| 3 | for every row with position `P`: `u = clamp(((P - A) . (B - A)) / |B - A|^2, 0, 1)` and the deviation is `|P - (A + u (B - A))|` | |

It prints the number of rows, the length of the move in mm, the largest deviation in mm to three
decimals, and where it occurred (the row's `u` as a percentage of the way from start to end).
`Result: PASS` when the largest deviation is at most `--max-mm` (default 1.0, range 0.1 to 10.0),
else `Result: FAIL`.

A `line` recording in which two consecutive rows are more than 0.1 s apart, anywhere, is refused
in the words of the drift rule ("The recording has a gap of {t} s at line {n}; record again."):
a move that was not recorded cannot be measured (BOARD.md ruling 129(d); the gap is compared in
whole microseconds). A row whose number of cells differs from the header's is refused naming its
line, and the file is read as `utf-8-sig`. A recording too short to hold two rest windows (under
0.5 s), or with too few rows in a rest window, is refused with a line saying so; with the gap rule
in force a rest window always holds at least two rows, so of that refusal only a window spanning
between 0.15 and 0.19 s can still occur (the two-row test is kept as a second line of defence). The rest rule here (0.05 mm per coordinate) is about
seven times stricter than the product's own rest rule at a 400 mm reach, so an arm the dashboard
already shows at rest can be refused as moving at its end: the checklist tells the operator to
wait three seconds before stopping the recording, and to record again when refused. Every limit
is compared with 1e-9 of slack (BOARD.md ruling 119).

As ruled when the tool was built and tested (BOARD.md rulings 118(c) and 119): a rest window is
judged by the range of each coordinate, not by a speed; a window's end point is included; the
rest windows are the first and the last 0.25 s (0.2 s as first written: two consecutive missing
rows at the edge left a window shorter than 0.19 s, and a good recording was refused).

**`drift`.** The recording must hold only hands-off time in drag mode:

| Step | Rule | Refusal (exit 1) |
|---|---|---|
| 1 | every row has `drag_status` exactly 1 | "Drag mode was not on for the whole recording (line {n})." |
| 2 | the recording covers at least 10.0 s by the controller's clock | "The recording covers {t} s; 10 s are needed." |
| 2a | within the first 10.0 s no two consecutive rows are more than 0.1 s apart | "The recording has a gap of {t} s at line {n}; record again." |
| 3 | over the first 10.0 s: the largest distance of the tool position from its first row, and for each joint the largest change of its angle from its first row | |

It prints both figures (mm to three decimals, deg to four, with the joint). `Result: PASS` when the
tool moved at most `--max-mm` (default 2.0, range 0.1 to 50.0) and no joint more than `--max-deg`
(default 0.2, range 0.01 to 5.0), else `Result: FAIL`.

As ruled (BOARD.md rulings 118(c) and 119): `drag_status` must read exactly 1 in every row; the
drift window is the first 10.0 s and drift is measured from the first row; a recording whose rows
are more than 0.1 s apart anywhere in those 10 s is refused (two rows 10 s apart, if equal, would
otherwise pass).

**Every refusal of `check_path`** (BOARD.md rulings 118(c), 119 and 129(d)). Each is one line and
exit 1; `{file}` is the file's name, `{n}` a line of the file (the header is line 1), `{t}`
seconds to three decimals. The file is read as `utf-8-sig`; an empty line is skipped.

| # | Mode | Refused when | Message |
|---:|---|---|---|
| 1 | both | the file cannot be opened, read or decoded | "{path} cannot be read: {reason}." |
| 2 | both | the file has no header row | "{file} is empty." |
| 3 | both | a needed column is not in the header | "{file} has no column {name}. Use a file made with the Record panel." |
| 4 | both | a row's number of cells differs from the header's (ruling 129(d), R4B-N4) | "{file} line {n}: the row has {cells} cells, the header has {columns}." |
| 5 | both | a needed cell is not a number | "{file} line {n}: {name} is {text}, not a number." |
| 6 | both | a needed cell is not finite | "{file} line {n}: {name} is not finite." |
| 7 | both | fewer than two rows | "{file} has fewer than two rows. Record for longer." (from the measuring function itself, when it is called with fewer: "The recording has fewer than two rows. Record for longer.") |
| 8 | both | the controller's time goes backwards between two rows (equal stamps are accepted) | "The controller's clock went back at line {n}." |
| 9 | `line` | the recording covers less than 0.5 s, twice the rest window (ruling 118(c) said 0.4 s for windows of 0.2 s; ruling 119(b) made the windows 0.25 s) | "The recording covers {t} s; at least 0.5 s are needed (rest at the start, the move, rest at the end): nothing can be measured." |
| 10 | `line` | two consecutive rows are more than 0.1 s apart, anywhere (ruling 129(d)) | "The recording has a gap of {t} s at line {n}; record again." |
| 11 | `line` | a rest window holds fewer than two rows or spans less than 0.19 s | "The recording has too few rows in its first or last 0.25 s to see whether the arm was at rest at its {start or end}: nothing can be measured." |
| 12 | `line` | in a rest window the range of a `tcp` coordinate is above 0.05 mm | "The recording must start before the move and end after it (the arm was moving at its {start or end})." |
| 13 | `line` | the move is shorter than 20.0 mm | "The move is shorter than 20 mm ({d} mm); nothing can be measured." |
| 14 | `drift` | a row's `drag_status` is not exactly 1 | "Drag mode was not on for the whole recording (line {n})." |
| 15 | `drift` | the recording covers less than 10.0 s | "The recording covers {t} s; 10 s are needed." |
| 16 | `drift` | within the first 10.0 s two consecutive rows are more than 0.1 s apart (ruling 119(a)) | "The recording has a gap of {t} s at line {n}; record again." |

Refusals 1 to 7 come from reading the file, row by row. Then `line` tries 8, 9, 10, 11, 12 and 13
in that order, and `drift` tries 8, 14, 15 and 16. Every limit is compared with 1e-9 of slack,
and every difference of two time stamps in whole microseconds.

**Output and exit codes** as `check_speeds`: ASCII, one line per figure, the last line the result;
exit 0 on PASS, 1 on FAIL or a refused file, 2 for invalid options, 3 for the wrong Python, 70 and
130 as every tool. The figures of each mode are computed by one pure function of the rows (no
I/O), which the tests call directly; every limit above is a named constant in the module.

Wrappers `scripts/check_path.bat` and `scripts/check_path.sh` (section 8).
