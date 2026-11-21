"""T6.25 tests, BOARD.md ruling 134(b): `StopSequencer.restart`, the one addition to
`backend/safety/stop.py` (`motion.md` 12, "Drag mode that comes on under a latched Stop").

- `restart` is allowed only from `at_rest` (`ValueError` otherwise, the state unchanged);
- the latch and its cause are kept, the sequence is in `planned_stop`, armed, and returns
  `SEND_STOP_DRAG` (also when the latch had sent one already: every action may be issued once
  more); a fault latch restarts at the planned-stop rung too ("not a fault latch");
- the rungs' times are counted from the restart: `ABORT_STREAM` and `SEND_RESET` exactly
  `STOP_PLANNED_TIMEOUT_S` after it, `SEND_DISABLE` `STOP_RESET_TIMEOUT_S` later, `estop_required`
  `STOP_DISABLE_TIMEOUT_S` after that;
- a property: for every sequence of inputs that never calls `restart`, the sequencer's outputs
  (actions, status, errors) are exactly those of the sequencer before ruling 134. The version
  before is read with `git show c531d7c:backend/safety/stop.py` and loaded as a module; the test
  checks first that its CODE differs from the present file's by the `restart` method only: both
  are parsed with `ast`, docstrings removed (comments are not in the tree), and the trees compared
  node for node (T6.29 tests: ruling 141(e) reworded two docstrings, which changes no behaviour;
  a changed line of code still fails, which a test below shows on altered copies). Without git or
  without that commit in the checkout (a shallow clone) the property test is skipped and says
  why; the other tests do not need it.
"""

from __future__ import annotations

import ast
import copy
import functools
import importlib.util
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from backend.safety import stop as present
from backend.safety.stop import (
    STOP_DISABLE_TIMEOUT_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    StopAction,
    StopInputs,
    StopSequencer,
)

NS = 1_000_000_000
A = StopAction
BEFORE_RULING_134 = "c531d7c"
REPO = Path(__file__).resolve().parents[3]


def inputs(
    t_ns: int, *, stream: bool = False, motionless: bool | None = True, drag: bool = False
) -> StopInputs:
    return StopInputs(now_ns=t_ns, stream_active=stream, motionless=motionless, drag_ours=drag)


def at_rest(*, fault: bool = False, cause: str = "operator", drag: bool = False) -> StopSequencer:
    """A sequencer latched at t = 1 s (the arm moving) that reached at_rest at t = 1.1 s."""
    seq = StopSequencer()
    seq.latch(cause, inputs(NS, motionless=False, drag=drag), fault=fault)
    seq.advance(inputs(NS + NS // 10))
    assert seq.status.phase == "at_rest"
    return seq


# -- only from at_rest ----------------------------------------------------------------------------


def _unlatched() -> StopSequencer:
    return StopSequencer()


def _in_phase(phase: str) -> Callable[[], StopSequencer]:
    def make() -> StopSequencer:
        seq = StopSequencer()
        seq.latch("operator", inputs(0, motionless=False))
        t = 0
        while seq.status.phase != phase:
            t += 20_000_000
            seq.advance(inputs(t, motionless=False))
            assert t < 10 * NS
        return seq

    return make


@pytest.mark.parametrize(
    "make",
    [
        _unlatched,
        _in_phase("planned_stop"),
        _in_phase("reset_robot"),
        _in_phase("disable_robot"),
        _in_phase("estop_required"),
    ],
    ids=["unlatched", "planned_stop", "reset_robot", "disable_robot", "estop_required"],
)
def test_restart_is_refused_unless_at_rest_and_changes_nothing(
    make: Callable[[], StopSequencer],
) -> None:
    seq = make()
    before = seq.status
    with pytest.raises(ValueError, match="at_rest"):
        seq.restart(20 * NS)
    assert seq.status == before


def test_a_fault_latch_still_in_its_reset_rung_cannot_be_restarted() -> None:
    seq = StopSequencer()
    seq.latch("stalled", inputs(0, motionless=False), fault=True)
    with pytest.raises(ValueError, match="at_rest"):
        seq.restart(NS)
    assert seq.status.phase == "reset_robot"


# -- the cause kept, the first rung, the actions issued again -------------------------------------


@pytest.mark.parametrize(
    ("cause", "fault", "drag"),
    [
        ("operator", False, False),
        ("operator", False, True),  # the latch had sent StopDrag() already
        ("drag_stop_failed", False, True),
        ("halt_failed", True, False),  # a fault latch: restarted at the planned-stop rung
        ("stalled", True, True),
    ],
)
def test_restart_keeps_the_cause_and_starts_at_the_planned_stop_rung(
    cause: str, fault: bool, drag: bool
) -> None:
    seq = at_rest(fault=fault, cause=cause, drag=drag)
    t = 5 * NS
    assert seq.restart(t) == (A.SEND_STOP_DRAG,)
    status = seq.status
    assert (status.latched, status.phase, status.cause, status.armed) == (
        True,
        "planned_stop",
        cause,
        True,
    )
    assert status.phase_since_ns == t


def test_the_rungs_are_counted_from_the_restart_not_from_the_latch() -> None:
    """Drag mode stays on (motionless false): the reset exactly 1.5 s after the restart, the
    disable 1.0 s after that, estop_required 1.5 s after that; nothing a nanosecond early; each
    action once (a fault latch's reset already issued is issued again after the restart)."""
    seq = at_rest(fault=True, cause="halt_failed")
    t = 7 * NS + 123
    assert seq.restart(t) == (A.SEND_STOP_DRAG,)
    moving = {"motionless": False}
    planned = round(STOP_PLANNED_TIMEOUT_S * NS)
    reset = round(STOP_RESET_TIMEOUT_S * NS)
    disable = round(STOP_DISABLE_TIMEOUT_S * NS)
    assert seq.advance(inputs(t + planned - 1, **moving)) == ()
    assert seq.status.phase == "planned_stop"
    assert seq.advance(inputs(t + planned, **moving)) == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.status.phase == "reset_robot"
    assert seq.status.phase_since_ns == t + planned
    assert seq.advance(inputs(t + planned + reset - 1, **moving)) == ()
    assert seq.advance(inputs(t + planned + reset, **moving)) == (A.SEND_DISABLE,)
    assert seq.status.phase_since_ns == t + planned + reset
    assert seq.advance(inputs(t + planned + reset + disable - 1, **moving)) == ()
    assert seq.advance(inputs(t + planned + reset + disable, **moving)) == ()
    assert seq.status.phase == "estop_required"
    assert seq.advance(inputs(t + 60 * NS, **moving)) == ()
    assert seq.advance(inputs(t + 61 * NS)) == ()
    assert seq.status.phase == "at_rest"
    assert seq.status.cause == "halt_failed"


def test_late_calls_after_a_restart_keep_the_deadlines_of_the_restart() -> None:
    """The deadline of each rung is computed from the one before, however late the calls come
    (the module's timing rule, now counted from the restart)."""
    seq = at_rest()
    t = 3 * NS
    seq.restart(t)
    late = t + 10 * NS
    assert seq.advance(inputs(late, motionless=False)) == (A.ABORT_STREAM, A.SEND_RESET)
    assert seq.status.phase_since_ns == t + round(STOP_PLANNED_TIMEOUT_S * NS)


def test_after_a_restart_the_arm_at_rest_ends_the_run_and_it_can_be_restarted_again() -> None:
    seq = at_rest()
    for k in range(1, 5):
        t = k * 10 * NS
        assert seq.restart(t) == (A.SEND_STOP_DRAG,)
        assert seq.advance(inputs(t + 20_000_000)) == ()
        assert seq.status.phase == "at_rest"
        assert seq.status.cause == "operator"
    seq.clear()
    assert seq.status.latched is False
    with pytest.raises(ValueError, match="at_rest"):
        seq.restart(100 * NS)


def test_a_restart_is_armed_even_when_the_arm_reads_unknown() -> None:
    """Armed from the restart: feedback not fresh (unknown) is not motionless, and the sequence
    escalates on the schedule from the restart."""
    seq = at_rest()
    t = 2 * NS
    seq.restart(t)
    planned = round(STOP_PLANNED_TIMEOUT_S * NS)
    assert seq.advance(inputs(t + planned, motionless=None)) == (A.ABORT_STREAM, A.SEND_RESET)


# -- the property: without restart, exactly the sequencer before ruling 134 ----------------------


def _source_before() -> str | None:
    try:
        done = subprocess.run(
            ["git", "show", f"{BEFORE_RULING_134}:backend/safety/stop.py"],
            cwd=REPO,
            capture_output=True,
            check=False,
            timeout=20,
        )
    except OSError, subprocess.SubprocessError:
        return None
    if done.returncode != 0:
        return None
    return done.stdout.decode("utf-8")


def _without_docstrings(tree: ast.Module) -> ast.Module:
    """A copy of `tree` with the docstring of the module and of every class and function removed
    (a body that held only its docstring keeps a `pass`)."""
    tree = copy.deepcopy(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                node.body = body[1:] or [ast.Pass()]
    return tree


def code_differences(before: str, now: str) -> list[str]:
    """What separates the CODE of `now` from that of `before`, apart from the `restart` method of
    `StopSequencer` (which `now` must have and `before` must not): an empty list when the two
    are the same program up to docstrings and comments. Every node is compared (`ast.dump`
    without positions), so a changed line of code anywhere is a difference."""
    old_tree = _without_docstrings(ast.parse(before))
    new_tree = _without_docstrings(ast.parse(now))
    problems: list[str] = []

    def sequencer(tree: ast.Module) -> ast.ClassDef | None:
        found = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "StopSequencer"]
        return found[0] if len(found) == 1 else None

    old_class, new_class = sequencer(old_tree), sequencer(new_tree)
    if old_class is None or new_class is None:
        return ["`StopSequencer` is not one class in both modules"]
    if any(isinstance(n, ast.FunctionDef) and n.name == "restart" for n in old_class.body):
        problems.append("the module before already has `restart`")
    restarts = [n for n in new_class.body if isinstance(n, ast.FunctionDef) and n.name == "restart"]
    if len(restarts) != 1:
        problems.append(f"the present `StopSequencer` has {len(restarts)} `restart` methods")
    new_class.body = [n for n in new_class.body if n not in restarts]
    old_nodes = [ast.dump(n) for n in old_tree.body]
    new_nodes = [ast.dump(n) for n in new_tree.body]
    if old_nodes != new_nodes:
        for i, (a, b) in enumerate(zip(old_nodes, new_nodes, strict=False)):
            if a != b:
                old_node, new_node = old_tree.body[i], new_tree.body[i]
                where = f"top-level statement {i} (line {new_node.lineno})"
                if isinstance(old_node, ast.ClassDef) and isinstance(new_node, ast.ClassDef):
                    for x, y in zip(old_node.body, new_node.body, strict=False):
                        if ast.dump(x) != ast.dump(y):
                            name = getattr(y, "name", type(y).__name__)
                            where = f"{new_node.name}.{name} (line {y.lineno})"
                            break
                problems.append(f"{where} differs")
                break
        else:
            problems.append(f"{len(old_nodes)} top-level statements before, {len(new_nodes)} now")
    return problems


@functools.cache
def _module_before() -> ModuleType:
    """The sequencer before ruling 134 as a module of its own (loaded once)."""
    source = _source_before()
    if source is None:
        pytest.skip(
            f"`git show {BEFORE_RULING_134}:backend/safety/stop.py` is not available here (no git "
            "or a shallow clone); the property needs the sequencer before ruling 134"
        )
    now = Path(present.__file__).read_text(encoding="utf-8")
    problems = code_differences(source, now)
    assert problems == [], f"the sequencer's code changed beyond `restart`: {problems}"
    name = "_stop_before_ruling_134"
    spec = importlib.util.spec_from_loader(name, loader=None)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is made
    try:
        code = compile(source, f"{BEFORE_RULING_134}:backend/safety/stop.py", "exec")
        exec(code, module.__dict__)
    finally:
        del sys.modules[name]
    return module


_STEPS = st.lists(
    st.one_of(
        st.tuples(
            st.just("latch"),
            st.sampled_from(["operator", "halt_failed", "stalled", "drag_stop_failed"]),
            st.booleans(),  # fault
            st.booleans(),  # stream
            st.sampled_from([True, False, None]),  # motionless
            st.booleans(),  # drag
            st.integers(0, 600_000_000),  # ns since the step before
        ),
        st.tuples(
            st.just("advance"),
            st.booleans(),
            st.sampled_from([True, False, None]),
            st.booleans(),
            st.integers(0, 2_000_000_000),
        ),
        st.tuples(st.just("clear"), st.integers(0, 100_000_000)),
    ),
    max_size=60,
)


def _outcome(call: Callable[[], Any]) -> tuple[str, Any]:
    try:
        result = call()
    except ValueError as exc:
        return ("ValueError", str(exc))
    if isinstance(result, tuple):
        return ("ok", tuple(action.value for action in result))
    return ("ok", result)


def _status(seq: Any) -> tuple[Any, ...]:
    s = seq.status
    return (s.latched, s.phase, s.cause, s.armed, s.phase_since_ns)


@settings(max_examples=400)
@given(steps=_STEPS)
def test_without_restart_the_sequencer_is_exactly_the_one_before_ruling_134(
    steps: list[tuple[Any, ...]],
) -> None:
    old_module = _module_before()
    old = old_module.StopSequencer()
    new = StopSequencer()
    t = 1_000_000_000
    for step in steps:
        kind = step[0]
        if kind == "latch":
            _, cause, fault, stream, motionless, drag, dt = step
            t += dt
            old_in = old_module.StopInputs(t, stream, motionless, drag)
            new_in = StopInputs(t, stream, motionless, drag)
            got_old = _outcome(functools.partial(old.latch, cause, old_in, fault=fault))
            got_new = _outcome(functools.partial(new.latch, cause, new_in, fault=fault))
        elif kind == "advance":
            _, stream, motionless, drag, dt = step
            t += dt
            got_old = _outcome(
                functools.partial(old.advance, old_module.StopInputs(t, stream, motionless, drag))
            )
            got_new = _outcome(
                functools.partial(new.advance, StopInputs(t, stream, motionless, drag))
            )
        else:
            t += step[1]
            got_old = _outcome(old.clear)
            got_new = _outcome(new.clear)
        assert got_old == got_new, (step, _status(old), _status(new))
        assert _status(old) == _status(new), step


def test_the_property_compares_two_different_modules() -> None:
    """The comparison is not of the present module with itself: the loaded one has no
    `restart`, and its classes are its own."""
    module = _module_before()
    assert not hasattr(module.StopSequencer, "restart")
    assert module.StopSequencer is not StopSequencer
    assert list(module.PHASES) == list(present.PHASES)


def test_the_code_comparison_fails_on_a_changed_line_of_code_and_not_on_a_docstring() -> None:
    """The comparison above lets docstrings and comments differ and nothing else (T6.29 tests,
    ruling 141(e)): each altered copy of the present file below changes one line of code of the
    stepper and must be a difference; a reworded docstring or an added comment must not."""
    source = _source_before()
    if source is None:
        pytest.skip(f"`git show {BEFORE_RULING_134}:backend/safety/stop.py` is not available")
    now = Path(present.__file__).read_text(encoding="utf-8")
    assert code_differences(source, now) == []
    lines = now.splitlines(keepends=True)

    def altered(old: str, new: str, *, occurrence: int = 0) -> str:
        hits = [i for i, line in enumerate(lines) if old in line]
        assert len(hits) > occurrence, (old, hits)
        copy_ = list(lines)
        i = hits[occurrence]
        copy_[i] = copy_[i].replace(old, new, 1)
        return "".join(copy_)

    # Lines of code of the stepper, each changed in a way that alters its behaviour.
    code_changes = [
        altered("return ()  # estop_required never escalates", "return (StopAction.SEND_DISABLE,)"),
        altered("phase=_PLANNED_STOP,", "phase=_RESET_ROBOT,", occurrence=0),
        altered("self._issued = set()", "self._issued = {StopAction.SEND_RESET}"),
    ]
    for changed in code_changes:
        assert changed != now
        assert code_differences(source, changed), "a changed line of code went unseen"
    # A second `restart`, or none, is a difference too.
    no_restart = now.replace("def restart(", "def restart_(", 1)
    assert code_differences(source, no_restart)
    # Docstrings and comments are not code.
    reworded = now.replace("Each action is returned at most once per run", "Each action: once", 1)
    assert reworded != now
    commented = now.replace("class StopSequencer", "# a comment\nclass StopSequencer", 1)
    assert code_differences(source, reworded) == []
    assert code_differences(source, commented) == []
    # And the module before compared with itself, docstrings reworded, is no difference either.
    assert code_differences(source, source.replace("once per sequence", "once", 1)) == [
        "the present `StopSequencer` has 0 `restart` methods"
    ]
