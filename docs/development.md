# Development

How to set up a checkout, run the checks, and update the pinned dependencies.
Run every command from the repository root.

## Environment

Python **3.14** is required (`pyproject.toml` refuses any other minor version). The environment
is a standard `venv`, filled by `pip` from a lock file in which every package is pinned and
hashed. `pip` refuses any file whose hash is not in the lock.

Linux:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r requirements-dev.lock
source .venv/bin/activate
```

Windows (Command Prompt):

```bat
py -3.14 -m venv .venv
.venv\Scripts\python -m pip install --require-hashes -r requirements-dev.lock
.venv\Scripts\activate
```

| File | Contents | Used for |
|---|---|---|
| `requirements.lock` | runtime packages | running the server |
| `requirements-dev.lock` | runtime packages plus the test and lint tools | development and CI |

The project itself is not installed into the environment. The code runs from the checkout, and
pytest puts the repository root on the import path.

## Checks

```sh
ruff check .            # lint
ruff format --check .   # formatting; `ruff format .` rewrites the files
python scripts/run_tests.py   # tests: the parallel part, then the `serial` part alone
```

`python -m pytest` alone also works (parallel, and it includes the `serial` tests, which may then
time out under load). Use `scripts/run_tests.py` for the standard full run; it passes extra
arguments on to both pytest invocations and behaves the same on Windows and Linux.

- ruff and pytest are configured in `pyproject.toml`. `third_party/` is never linted or formatted,
  and the formatter leaves Markdown files alone.
- Every warning raised during a test is an error.
- Each test has a 60 second limit. Override it for one test with `@pytest.mark.timeout(seconds)`.
- Tests run in parallel with pytest-xdist: 8 workers and `--dist loadfile`, so every test file
  stays on one worker (module-level state and fixtures are never shared between workers). Override
  with `-n 0` (no workers, handy with `-x` or a debugger) or `-n auto`.
- Tests marked `serial` measure timing and must not share the machine with other tests. The
  parallel part runs `-m "not soak and not serial"`; the serial part runs
  `-n 0 -m "serial and not soak"` afterwards, in a second process. CI does the same in two steps.
- Markers: `slow` (takes more than a few seconds), `serial` (timing, runs alone), `soak` (long-running), `e2e` (needs a browser).
  Soak tests are deselected by default; run them with `python -m pytest -m soak`.
- CI (`.github/workflows/ci.yml`) runs the same checks on Linux and on Windows, only when started by hand (ruling 70).

## Testing on the bench PC

```sh
scripts\test.bat [--quick] [--browser] [--workers N] [--soak MINUTES] [--tests PATH...]   # Windows
scripts/test.sh  [--quick] [--browser] [--workers N] [--soak MINUTES] [--tests PATH...]   # elsewhere
```

A one-command run for the PC the dashboard really runs on (BOARD.md ruling 70: Windows is verified
there, not on CI). The entry point is `scripts/pc_tests.py`, in `scripts/` next to `run_tests.py`
because it is a developer tool, not part of the running product; `backend/tools/` is for the
operator tools of `docs/architecture/tools.md`, and nothing under `backend/` imports it. It runs
on the system's Python 3.14 with the standard library only.

- **Own environment.** It creates `.venv-test` (git-ignored) and installs `requirements-dev.lock`
  into it with `--require-hashes` and `pip check`, again only when the lock file changed. `.venv`,
  the dashboard's environment, is never touched. For the tool's own tests only, the variable
  `CR3_PC_TESTS_ONLY_FOR_ITS_OWN_TESTS_SKIP_SETUP_USE_ENV` set to the folder of an existing
  environment makes it skip that set-up (no `.venv-test`, nothing installed, the environment not
  checked against the lock file) and run with that environment's Python; the report then says
  "SET-UP SKIPPED" in its first line, its options and its notes, because such a run proves
  nothing about the lock file. Never set it for a real run (BOARD.md rulings 154(b) and 162(b)).
- **Default** is the Python suite as `scripts/run_tests.py` runs it: the parallel part, then the
  `serial` part alone in a second process. `--quick` is the parallel part only. Workers: half the
  logical cores, at least 1, at most 8 (the project's own setting); `--workers N` overrides it.
- **`--browser`** adds `npm ci` in `frontend/` and `tests/e2e` (skipped when `node_modules` matches
  the lock files), `npx playwright install chromium` (a no-op when present), the frontend
  typecheck, lint, format check and Vitest, and both Playwright suites. With a display (always on
  Windows) the `@gpu` tests run on the real GPU (`PW_HW_GPU=1`) and every other test with
  `PW_SKIP_GPU=1`. On Linux without `DISPLAY` or `WAYLAND_DISPLAY` they run on SwiftShader instead
  and the report says so.
- **Safety.** It refuses to start (exit 5) while the dashboard server is running here (the
  checkout lock, as `setup` and `update` check it) and checks again before the first test. The
  tests never reach the robot: `tests/conftest.py` installs `tests/netguard.py` in the pytest
  process and every xdist worker, and sets `CR3_NET_GUARD=1` and `PYTHONPATH` so that every Python
  process the tests start (servers, fake robots, the e2e servers) installs it through
  `tests/netguard_site/sitecustomize.py`. It refuses `connect`, `connect_ex`, `sendto` and name
  lookups for anything but loopback, with a `NetworkGuardError` (a `RuntimeError`) before any
  packet is sent, and appends the refusal to `CR3_NET_GUARD_LOG`; the tool fails the run if that
  file is not empty, even when the code under test swallowed the error. Not covered: programs that
  are not Python (Node, Chrome, npm, git) and Python started with `-S`, `-I` or a cleared
  environment. The npm and pip downloads are the only other network traffic, before the tests.
- **`--soak MINUTES`** adds soak S1 (`tests/soak/test_session.py`, `SOAK_MINUTES`) for that long
  and S3 (`tests/soak/test_start_exit.py`, 20 cycles), both with `SOAK_OUT` set to a folder of the
  run's own, `data/test-results/soak-<time>/`; the harness's result text files are copied into the
  report. A soak file missing from the checkout makes its step fail with that note.
- **`--tests PATH...`** runs only those files or test ids, still in the two parts the markers
  make (it is also how the report tells you to run one failed test again with the network guard).
  An empty run (no test passed or failed) is never a pass.
- **Results.** A plain summary, and `data/test-results/test-results-<time>.txt`, written also when
  the set-up failed or the tool crashed (then with the set-up output and the traceback), and a
  zip with the same stem beside it when anything failed. Exit code 0 only if everything that ran
  passed; 5 if the server is running; 130 after Ctrl+C. Python tests run through a small pytest
  plugin the tool writes to a temporary folder (nothing in the repository changes); it records,
  per test, the time, the failure text, every report section and every `record_property`. The
  file holds, in this order:
  - **Line 1**: the commit (`+dirty` if tracked files are modified), the options, the verdict and
    the counts: passed, failed, failed again alone, passed alone, skipped. Read this first.
  - A privacy line, then the **summary** (each step's counts and wall time; each failed test with
    its label).
  - **Failures**: for each failed test its step, duration, the command that runs it again alone
    (`.venv-test` python with `-n 0`, and the same through `--tests` with the network guard), its
    output, its **stall section** ("process stalls during this test", from `tests/conftest.py`;
    "(no section was recorded)" means the test ran without it), then whatever a fixture attached
    to the test's report, then the captured output (its end). Cut to 60,000 characters each; the
    whole file is kept under 14.5 MB by halving every failure's share. **Each failed Python test is
    run once more, alone, in a process of its own (`-n 0`)** after all steps (at most 25 tests, at
    most 20 minutes), and is labelled `failed again alone` or `passed alone`; the exit code stays
    non-zero either way. "Passed alone" is a finding for the stall section, not "load".
  - **Slowest tests**: each step's wall time and its 50 slowest tests (40 s or more is flagged
    as near the 60 s limit); **Measurements**: every `record_property` as `name = value` (a unit
    suffix of the name, `_ms`, `_s`, `_mb`, ..., is printed after the value).
  - **Machine**, measured before the first test: system, CPU, cores, Python, Node, priority,
    commit; the real duration of 1,000 `time.sleep(0.001)` and 1,000 `Event.wait(0.001)` (median,
    99th percentile, largest); `perf_counter`'s resolution; free disk, locale, the checkout
    path's length and whether it has a blank or a non-ASCII character. On Windows also: version
    and build, the timer resolution in force (`NtQueryTimerResolution`), the power plan and
    battery, memory total and free, the console host and code pages, the display's size and
    scale, the locale name. With `--browser`: the Chromium version and the GPU's renderer name.
    Every fact has its line on every system: one that cannot be read here says `unknown (why)`
    with the reason, never nothing (on Linux, for example, the Windows version and build, the
    timer resolution in force, the power plan and the battery; BOARD.md rulings 154(b) and
    162(b)).
  - Commands, soak tables, notes, skipped tests, the network guard, the zip.
- **The zip** (`test-results-<time>.zip`, only when something failed, at most 50 MB): the JUnit
  files, the plugin's records, the Playwright traces and screenshots of this run, the soak
  results, and any file a fixture wrote into the folder named by `CR3_REPORT_ATTACH_DIR`. Its
  text files are scrubbed like the report; screenshots and traces cannot be, so look at them
  before uploading.
- **What is never in the file.** The whole text of the report, and every text file in the zip,
  passes through one scrubber at the end: the checkout's path is removed (paths are relative to
  it), the home folder is written `~`, any other `C:\Users\<name>`, `/home/<name>` or
  `/Users/<name>` is `~user`, the account's name, and its short (8.3) Windows form such as
  `LONGNA~1` (ruling 155(f)), is `<user>` and the machine's name is `<host>`
  (whole words, three characters or more), every IPv4 address but `127.x` and `0.0.0.0` is
  `<ip>`, full or link-local IPv6 addresses are `<ip6>` and MAC addresses `<mac>`. A network guard
  refusal therefore says what was tried but not to which address.
- It runs no git command that changes anything and writes nothing in `data/` but `test-results/`
  (with `--soak`, a folder of the run's own inside it).

## The server's process figures

The server samples itself every 60 s on a thread of its own (`cr3-procstat`, `backend/core/procstat.py`)
and keeps the last 1,440 samples (24 h) in a ring that never grows. Every diagnostics export holds
them as `server/process.json` (`format_version` 1): resident memory (Windows: the working set),
its peak, private bytes (Windows), the operating system's thread count and the Python thread
count, open handles (Windows) or file descriptors (elsewhere), the collector's counts, the uptime
and what taking the sample cost. A figure the system cannot give, or that failed to read, is
`null` (a failure also logs one warning per figure). Nothing is published and the page shows
none of it. Linux reads `/proc/self/status` and `/proc/self/fd`; Windows calls
`K32GetProcessMemoryInfo`, `GetProcessHandleCount` and the Toolhelp thread snapshot through
`ctypes`, so nothing outside the hashed lock files is needed. The thread sleeps to an absolute
`perf_counter` deadline in slices of at most 0.25 s, ends on the flag that step 6 of the shutdown
sets first, and nobody waits for it.

## Changing dependencies

`pyproject.toml` lists the direct dependencies with lower bounds. The lock files carry the exact
versions and hashes, including builds for both Linux and Windows. They are generated, never edited
by hand.

[uv](https://docs.astral.sh/uv/) is used only to generate the lock files. Environments are always
installed with `pip`, as above.

After editing the dependencies in `pyproject.toml`, regenerate both files, the runtime lock first:

```sh
uv pip compile pyproject.toml --universal --python-version 3.14 --generate-hashes --default-index https://pypi.org/simple --emit-index-url -o requirements.lock
uv pip compile pyproject.toml --extra dev -c requirements.lock --universal --python-version 3.14 --generate-hashes --default-index https://pypi.org/simple --emit-index-url -o requirements-dev.lock
```

- `-c requirements.lock` makes the development lock use exactly the runtime lock's versions.
- uv keeps the versions already pinned in an existing lock file. To move to newer releases, add
  `--upgrade` to both commands, or `--upgrade-package <name>` for a single package.
- Afterwards rebuild the environment from the new lock in a fresh `venv`, run `pip check` and the
  three checks above, and commit `pyproject.toml` and both lock files together.
