"""BOARD.md rulings 141(e) and 142(b): the Stop workers' reconnect and link-down waits sleep to an
absolute `perf_counter` deadline in short slices, never with `Event.wait(timeout)` (`CLAUDE.md`:
on Windows such a wait rounds to about 15 ms, and the reconnect delay is in the lateness table of
`motion.md` 12). Read from the source, as `test_time_sources.py` reads it for the clocks.

Every timed wait left in `backend/core/robot_core.py` (a `.wait(...)` or a `JobQueue.get(...)`
given a time) is pinned here by the function it is in, each with the reason it may stay. Ruling
142(b) names two: the recording figures' refresh and the gripper link's one-off wait for an
outcome. The source has more, of two other kinds: the kinematics query's one-off wait for an
outcome (the same kind as the gripper's), and wake-up waits that a `set`, `notify` or `kick` ends
at once, whose timeout only bounds how late the stopping flag is seen; none paces periodic work
or a specified time. A new timed wait fails `test_every_timed_wait_in_the_core_is_pinned` and
must be justified here (or replaced by a sleep to a deadline).
"""

from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "backend" / "core" / "robot_core.py"

# Function (Class.method) -> number of timed waits in it, and why each may stay.
PINNED: dict[str, tuple[int, str]] = {
    # Ruling 142(b): named.
    "RobotCore._recording_main": (1, "142(b): the recording figures' refresh every 0.25 s"),
    "_RegisterWaiter.wait": (1, "142(b): the gripper link's one-off wait for an outcome"),
    "RobotCore._register_exchange": (1, "142(b): the call of that wait (a deadline, not a pace)"),
    # One-off waits for an outcome, like the gripper's.
    "QueryWaiter.wait": (1, "a planning query's one-off wait for its answer"),
    "RobotCore._kinematics_call": (1, "the call of that wait, on the planning thread"),
    # Wake-up waits: ended at once by set/notify/kick; the slice bounds seeing `_stopping`.
    "JobQueue.get": (1, "a worker's wait for a job, ended by a put or a kick"),
    "RobotCore._serve_dashboard": (1, "the main worker's wait for a job (JobQueue.get)"),
    "RobotCore._serve_stop_channel": (1, "the reserved worker's wait for a poll (JobQueue.get)"),
    "RobotCore._record_writer_main": (1, "the record writer's wake-up"),
    "RobotCore._plan_main": (1, "the planning thread's wake-up"),
    "RobotCore._wait_go": (1, "a link worker waits for the supervisor's go (core.md 4.5)"),
}
# The reserved Stop worker (ruling 141(e)): its three waits go through `_sleep_unless_stopping`.
STOP_WORKER = "RobotCore._stop_worker_main"
SLEEPER = "RobotCore._sleep_unless_stopping"


def _functions(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    found: dict[str, ast.FunctionDef] = {}

    def visit(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.ClassDef):
                visit(child, f"{prefix}{child.name}.")
            elif isinstance(child, ast.FunctionDef):
                found[f"{prefix}{child.name}"] = child
                visit(child, f"{prefix}{child.name}.")

    visit(tree, "")
    return found


def _own_calls(function: ast.FunctionDef) -> list[ast.Call]:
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
    """`<anything>.wait(<a time>)`, or a `JobQueue.get(<a time>)` (`self._jobs`/`_stop_jobs`)."""
    func = call.func
    if not isinstance(func, ast.Attribute) or not (call.args or call.keywords):
        return False
    if func.attr == "wait":
        return True
    return func.attr == "get" and ast.unparse(func.value) in ("self._jobs", "self._stop_jobs")


def timed_waits(source: str) -> Counter[str]:
    tree = ast.parse(source)
    counts: Counter[str] = Counter()
    for name, function in _functions(tree).items():
        for call in _own_calls(function):
            if _is_timed_wait(call):
                counts[name] += 1
    return counts


def test_every_timed_wait_in_the_core_is_pinned() -> None:
    found = timed_waits(CORE.read_text(encoding="utf-8"))
    assert dict(found) == {name: n for name, (n, _) in PINNED.items()}, (
        "a timed wait was added to or removed from robot_core.py; justify it in PINNED: "
        f"{dict(found)}"
    )


def test_the_reserved_workers_waits_sleep_to_a_deadline() -> None:
    functions = _functions(ast.parse(CORE.read_text(encoding="utf-8")))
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
