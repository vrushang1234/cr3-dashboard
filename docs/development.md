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
scripts\test.bat [--quick] [--browser] [--workers N]     # Windows
scripts/test.sh  [--quick] [--browser] [--workers N]     # elsewhere
```

A one-command run for the PC the dashboard really runs on (BOARD.md ruling 70: Windows is verified
there, not on CI). The entry point is `scripts/pc_tests.py`, in `scripts/` next to `run_tests.py`
because it is a developer tool, not part of the running product; `backend/tools/` is for the
operator tools of `docs/architecture/tools.md`, and nothing under `backend/` imports it. It runs
on the system's Python 3.14 with the standard library only.

- **Own environment.** It creates `.venv-test` (git-ignored) and installs `requirements-dev.lock`
  into it with `--require-hashes` and `pip check`, again only when the lock file changed. `.venv`,
  the dashboard's environment, is never touched.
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
- **Results.** A plain summary, and `data/test-results/test-results-<time>.txt` with the summary,
  each failure's full output, the machine (system, CPU, cores, Python, Node, process priority, git
  commit and whether the checkout is clean), the commands, notes and the skipped tests. Exit code
  0 only if everything that ran passed; 5 if the server is running; 130 after Ctrl+C.
- It runs no git command that changes anything and writes nothing in `data/` but `test-results/`.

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
