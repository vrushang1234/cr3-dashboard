# CLAUDE.md

Read `PLAN.md` before doing anything in this repo. It is the project brief and the record of every design decision. The exact specifications are in `docs/architecture/`, and the task board is `docs/tasks/BOARD.md`.

## Hard rules

1. **Never send a command that enables, disables, moves or changes the robot** without the user's explicit go-ahead in the current conversation. This covers `PowerOn`, `EnableRobot`, `DisableRobot`, `ClearError`, every motion command, `SpeedFactor`, digital outputs, `ModbusCreate`, gripper writes and drag mode. Read-only queries (`RobotMode()`, `GetAngle()`, `GetPose()`, `GetErrorID()`, reading the feedback ports) are fine.
2. **Only one machine talks to the robot at a time.** If the bench PC's server is running, do not connect from the laptop, and the other way round.
3. **The physical E-stop is the safety device.** Never describe the software Stop as a safety function.
4. **Everything here is written from scratch** against the public vendor sources listed in `PLAN.md` section 9. A separate reference codebase may exist locally, ignored by git. Do not open it, copy from it, import it, link to it or name it in any tracked file. Only the architect's specifications, `PLAN.md` and the public vendor documents inform the code.
5. **Phases 0–4 are built and tested against the simulator first.** On the real robot the phases are tested in order, and the server's phase lock keeps each phase's capabilities locked until the previous phase has passed on that robot. Never weaken or bypass the phase lock.
6. **Only the orchestrator commits to `main`, pushes and tags.** During the build of Phases 0–4 the user's word to push was given in advance: work is pushed when its tests pass, and a phase is tagged when its whole gate is green. Outside that build, push only when the user says so.

## Building as a team

The build is done by an agent team (`PLAN.md` section 11). If you are one of its agents:

- Stay inside the files your task names. The implementer owns `backend/` (except `backend/sim/`), `frontend/` and `scripts/`. The tester owns `backend/sim/` and `tests/`. The architect owns `docs/architecture/` and `docs/tasks/M*.md`. The reviewer changes nothing.
- Build from the specification. If it is wrong, ambiguous or incomplete, stop and report it; do not guess, and do not quietly work around it.
- Work in your own git worktree. Before anything else run `git merge --ff-only main`, because a new worktree can start behind the local `main`. Commit there; never push, never touch `main`.
- This machine is not on the robot network. Never open a connection to `192.168.5.x`; everything is tested against the fake robot on localhost.
- A task is finished only when its acceptance criteria are met and its tests pass. Report what you ran and the real output, including anything that failed or that you could not verify.

## Machines

| Machine | Role |
|---|---|
| Windows bench PC (`192.168.5.10`) | Runs the server and the browser. Inbound connections are blocked, so nothing reaches into it. |
| Laptop (`192.168.5.100`) | Claude Code sessions during robot testing. Can reach the robot at `192.168.5.11` directly. |
| Development machine | Not on the robot network. Simulator only. |

## Conventions

- Python 3.14 (pinned) in a standard `venv` with `pip`. The code must run on Windows and Linux.
- Use `time.perf_counter` / `time.perf_counter_ns` for all timing, never `time.monotonic` or `time.time` for intervals.
- Put units in names (`_deg`, `_mm`, `_s`, `_ms`). Type hints on everything public.
- Never pace periodic work with `Event.wait(timeout)`, `Condition.wait(timeout)`, `queue.get(timeout=...)` or socket timeouts: on Windows these round to about 15 ms. Sleep with `time.sleep` to an absolute `perf_counter` deadline. Connecting to a closed port on Windows can take about 2 s and surface as a timeout instead of a refusal; code and tests must accept both.
- Always pass `encoding="utf-8"` when opening or reading text files; the default differs on Windows.
- Tests never use `fastapi.testclient.TestClient` (it is deprecated with the pinned versions and warnings are errors). REST is tested through `httpx.AsyncClient` with `httpx.ASGITransport`; WebSockets are tested against a real server on localhost with the `websockets` client.
- Install only from the hashed lock files (`requirements.lock`, `requirements-dev.lock`); see `docs/development.md`.
- On this machine, run tools with the shared environment: `/home/vrushanganand/Desktop/cr3-dashboard/.venv/bin/python`, from the root of your own checkout.
- Public vendor documents for reading are in `/home/vrushanganand/Desktop/cr3-dashboard/.vendor_docs/` (untracked).
- Robot test results arrive as a diagnostics file the user uploads by hand; nothing is sent anywhere automatically.
- When a robot test confirms or disproves something tagged "reported" in `PLAN.md`, update its tag there.
