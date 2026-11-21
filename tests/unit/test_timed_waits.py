"""BOARD.md rulings 141(e), 142(b), 145(b) and 149(a); `M7-hardening.md` 11.1 row 2: no timed wait
paces periodic work anywhere in `backend/`. `CLAUDE.md`: on Windows an `Event.wait(timeout)`, a
`Condition.wait(timeout)`, a `queue.get(timeout=)` or a socket timeout rounds to about 15 ms, so
periodic work sleeps with `time.sleep` to an absolute `perf_counter` deadline. Read from the source
(`ast`), as `test_time_sources.py` reads it for the clocks.

What is counted, per function and per file (`path::Class.method`): a `.wait(...)` given a time (not
`asyncio.wait` without `timeout=`), `asyncio.wait_for(...)`, a `get(...)` with `timeout=`/`block=`
or a positional time on a queue-like receiver (`JobQueue`: `self._jobs`, `self._stop_jobs`, names
with `queue` or ending `_q`), and `.settimeout(...)`.

Every one found must be in `PINNED` (an allowed exception, with the reason it may stay) or in
`FINDINGS` (the place breaks the rule; a strict expected failure names it, so the gate is green
today, a new timed wait fails `test_every_timed_wait_in_backend_is_pinned_or_a_finding`, and a
finding that is corrected fails it too until its entry is removed). Ruling 149(a): the recording
figures' refresh every 0.25 s is periodic work, so it is a FINDING and not an exception.
"""

# ruff: noqa: E501  (long pinned texts and planted sources are kept on one line)

from __future__ import annotations

import ast
import subprocess
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CORE = "backend/core/robot_core.py"

R = "backend/core/robot_core.py::"
# Allowed exceptions: "path::Class.method" -> (number of timed waits in it, why each may stay).
PINNED: dict[str, tuple[int, str]] = {
    # Ruling 142(b): named.
    R + "_RegisterWaiter.wait": (1, "142(b): the gripper link's one-off wait for an outcome"),
    R + "RobotCore._register_exchange": (
        1,
        "142(b): the call of that wait (a deadline, not a pace)",
    ),
    # One-off waits for an outcome, like the gripper's.
    R + "QueryWaiter.wait": (1, "a planning query's one-off wait for its answer"),
    R + "RobotCore._kinematics_call": (1, "the call of that wait, on the planning thread"),
    # Wake-up waits: ended at once by set/notify/kick; the slice bounds seeing `_stopping`.
    R + "JobQueue.get": (1, "a worker's wait for a job, ended by a put or a kick"),
    R + "RobotCore._serve_dashboard": (1, "the main worker's wait for a job (JobQueue.get)"),
    R + "RobotCore._serve_stop_channel": (
        1,
        "the reserved worker's wait for a poll (JobQueue.get)",
    ),
    R + "RobotCore._record_writer_main": (1, "the record writer's wake-up, ended by a set"),
    R + "RobotCore._plan_main": (1, "the planning thread's wake-up, ended by a set"),
    R + "RobotCore._wait_go": (1, "a link worker waits for the supervisor's go (core.md 4.5)"),
    # One-off waits for an outcome or a bound on one call, in the rest of backend/.
    "backend/api/runtime.py::ServerRuntime.wait_shutdown": (
        1,
        "a caller's one-off wait, with its own deadline, for the shutdown to finish",
    ),
    "backend/api/ws_telemetry.py::WsConn.send_text": (1, "a bound on one send to a slow client"),
    "backend/api/ws_telemetry.py::WsConn.finish": (2, "a bound on the closing frame and the close"),
    "backend/core/sim_process.py::SimProcess._next_line": (
        1,
        "a one-off wait with a deadline for the simulator's next line",
    ),
    "backend/core/sim_process.py::SimProcess.stop": (
        2,
        "a one-off wait for a child process to exit, then to die after a kill",
    ),
    "backend/tools/start.py::_ChildProcess._wait_for_exit": (
        1,
        "a one-off wait for the child to exit after an interrupt",
    ),
    # Socket timeouts: a bound on one read or write, or 0.0 (non-blocking); nothing is paced.
    "backend/robot/motion.py::MotionClient.connect": (1, "settimeout(0.0): non-blocking"),
    "backend/robot/transport.py::TextChannel._read_stale": (1, "settimeout(0.0): non-blocking"),
    "backend/robot/transport.py::TextChannel.request": (
        2,
        "the bound of one request/reply exchange, a deadline",
    ),
    "backend/robot/transport.py::PacketStream.receive": (
        1,
        "the bound of one packet read; packets arrive when the robot sends them",
    ),
    "backend/robot/transport.py::PacketStream.drain": (1, "settimeout(0.0): non-blocking"),
    "backend/sim/server.py::_Listener.open": (
        1,
        "the fake robot's accept poll: only bounds how late the stop flag is seen",
    ),
    "backend/sim/server.py::RobotServer._serve_text": (
        1,
        "the fake robot's read poll: only bounds how late the stop flag is seen",
    ),
    "backend/sim/server.py::RobotServer._register_feedback": (
        1,
        "the bound of one write to a feedback client",
    ),
}
# Findings: places that break the rule. Each entry is a strict expected failure (below); the
# counts are exact, so a new one or a corrected one fails until the entry is updated.
FINDINGS: dict[str, tuple[int, str]] = {
    R + "RobotCore._recording_main": (
        1,
        (
            "ruling 149(a): the recording figures' refresh every 0.25 s is periodic work "
            "(RECORDING_REFRESH_S); sleep to a perf_counter deadline"
        ),
    ),
    "backend/core/recording.py::Recorder._writer_main": (
        1,
        "the recording file writer polls for a batch with Event.wait(_WRITER_POLL_S) in a loop",
    ),
    "backend/api/ws_telemetry.py::TelemetryHub._sender": (
        1,
        "the plot batches are paced by asyncio.wait_for(wake, time to the next plot)",
    ),
    "backend/tools/start.py::_HealthWatcher._run": (
        1,
        "the health poll of `start` waits HEALTH_POLL_PERIOD_S with Event.wait in a loop",
    ),
    "backend/sim/server.py::RobotServer._accept_loop": (
        2,
        "the fake robot's retry delays (0.02 s and 0.01 s) are Event.wait(timeout) in a loop",
    ),
}
# The reserved Stop worker (ruling 141(e)): its three waits go through `_sleep_unless_stopping`.
STOP_WORKER = "RobotCore._stop_worker_main"
SLEEPER = "RobotCore._sleep_unless_stopping"
_QUEUE_LIKE = ("queue", "_jobs", "_stop_jobs")


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    found: dict[str, ast.FunctionDef | ast.AsyncFunctionDef] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                found[f"{prefix}{child.name}"] = child
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return found


def _own_calls(function: ast.FunctionDef | ast.AsyncFunctionDef) -> list[ast.Call]:
    """The calls in `function`'s own body (not in functions defined inside it)."""
    calls: list[ast.Call] = []

    def visit(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
                continue
            if isinstance(child, ast.Call):
                calls.append(child)
            visit(child)

    visit(function)
    return calls


def _is_timed_wait(call: ast.Call) -> bool:
    """A timed `.wait`, `wait_for`, `.settimeout`, or a timed queue `.get` (see the module text)."""
    func = call.func
    if not isinstance(func, ast.Attribute) or not (call.args or call.keywords):
        return False
    receiver = ast.unparse(func.value)
    keywords = {k.arg for k in call.keywords}
    if func.attr == "wait":
        # `asyncio.wait(tasks, return_when=...)` has no time unless `timeout=` is given.
        return receiver != "asyncio" or "timeout" in keywords
    if func.attr in ("wait_for", "settimeout"):
        return True
    if func.attr == "get":
        if keywords & {"timeout", "block"}:
            return True
        return bool(call.args) and (
            any(part in receiver for part in _QUEUE_LIKE) or receiver.endswith("_q")
        )
    return False


def timed_waits(source: str) -> Counter[str]:
    tree = ast.parse(source)
    counts: Counter[str] = Counter()
    for name, function in _functions(tree).items():
        for call in _own_calls(function):
            if _is_timed_wait(call):
                counts[name] += 1
    return counts


def _tracked_backend_files() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "backend"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout
    return sorted(name for name in out.splitlines() if name.endswith(".py"))


def all_timed_waits() -> dict[str, int]:
    found: dict[str, int] = {}
    files = _tracked_backend_files()
    assert len(files) > 30, files
    for rel in files:
        counts = timed_waits((ROOT / rel).read_text(encoding="utf-8"))
        found.update({f"{rel}::{name}": n for name, n in counts.items()})
    return found


def test_every_pin_and_finding_has_a_reason_and_they_do_not_overlap() -> None:
    assert not set(PINNED) & set(FINDINGS)
    for table in (PINNED, FINDINGS):
        for name, (count, reason) in table.items():
            assert count >= 1, name
            assert len(reason) > 15, name


def test_every_timed_wait_in_backend_is_pinned_or_a_finding() -> None:
    found = all_timed_waits()
    expected = {name: n for name, (n, _) in {**PINNED, **FINDINGS}.items()}
    assert found == expected, (
        "a timed wait was added to, removed from or corrected in backend/; justify it in PINNED "
        "(an allowed exception with its reason), list it in FINDINGS, or replace it by a sleep to a "
        f"perf_counter deadline: {found}"
    )


@pytest.mark.xfail(
    strict=True,
    reason="findings (see FINDINGS): periodic work paced by a timed wait, rulings 142(b), 145(b), 149(a)",
)
def test_no_timed_wait_paces_periodic_work() -> None:
    """Fails while FINDINGS is not empty; T7.12 removes each entry (and this marker) as it fixes it."""
    found = all_timed_waits()
    unpinned = {name: n for name, n in found.items() if name not in PINNED}
    assert unpinned == {}


def test_the_reserved_workers_waits_sleep_to_a_deadline() -> None:
    functions = _functions(ast.parse((ROOT / CORE).read_text(encoding="utf-8")))
    worker = _own_calls(functions[STOP_WORKER])
    assert not [ast.unparse(c) for c in worker if _is_timed_wait(c)]
    assert not [
        ast.unparse(c)
        for c in worker
        if isinstance(c.func, ast.Attribute) and c.func.attr == "wait"
    ]
    sleeps = [c for c in worker if ast.unparse(c.func) == "self._sleep_unless_stopping"]
    assert len(sleeps) == 3, [ast.unparse(c) for c in sleeps]  # link down, connect, closed
    sleeper = _own_calls(functions[SLEEPER])
    names = [ast.unparse(c.func) for c in sleeper]
    assert "time.sleep" in names, names
    assert "_now_ns" in names, names  # the deadline is on perf_counter_ns (`_now_ns`)
    assert not [n for n in names if n.endswith(".wait")], names


def test_the_checker_finds_a_new_timed_wait() -> None:
    source = (
        "class RobotCore:\n"
        "    def _stop_worker_main(self):\n"
        "        self._stopping.wait(0.2)\n"
        "        self._stop_jobs.get(0.1)\n"
        "        self._stopping.wait()\n"
        "        x.get('key')\n"
    )
    assert timed_waits(source) == Counter({"RobotCore._stop_worker_main": 2})


@pytest.mark.parametrize(
    "line",
    [
        "self._event.wait(0.25)",
        "self._event.wait(timeout=1)",
        "await asyncio.wait_for(x.wait(), 0.1)",
        "await asyncio.wait({t}, timeout=1)",
        "q.get(timeout=0.5)",
        "self._lines.get(timeout=1)",
        "self._queue.get(0.5)",
        "sock.settimeout(0.5)",
    ],
)
def test_the_checker_finds_each_form(line: str) -> None:
    source = f"async def f():\n    {line}\n"
    assert timed_waits(source) == Counter({"f": 1}), line


@pytest.mark.parametrize(
    "line",
    ["await asyncio.wait({t}, return_when=1)", "self._event.wait()", "d.get('key')", "d.get(a, b)"],
)
def test_the_checker_leaves_the_untimed_alone(line: str) -> None:
    assert not timed_waits(f"async def f():\n    {line}\n"), line
