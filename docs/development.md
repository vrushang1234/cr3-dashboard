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
- CI (`.github/workflows/ci.yml`) runs the same checks (tests in the two parts above) on Linux and on Windows for every
  push and pull request, in an environment installed from `requirements-dev.lock`.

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
