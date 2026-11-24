"""T5.2 acceptance (1) and (3) for ``backend/safety/gate.py``: the readiness gate of motion.md 7.

``check_gate`` judges the rows R1 to R8, then R10, then R9 (motion.md 7 "Order of judgement",
BOARD.md ruling 202(a)) and returns the first failing row in that order, ``hard`` as classified (R1
to R7 hard, R8 a hard refusal at a start only, ruling 45; R9 soft; R10 hard, M6 section 6), and
``latched`` only when ``starting``. Every combination of failing rows is compared with a model of
the table written here.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from backend.safety.gate import (
    GATE_FAILURES,
    HARD_FAILURES,
    GateInputs,
    GateVerdict,
    check_gate,
)

GOOD = GateInputs(
    links_up=True,
    session_ok=True,
    robot_type_ok=True,
    enable_status=1,
    error_status=0,
    robot_mode=5,
    run_queued_cmd=1,
    motion_link_up=True,
    stop_latched=False,
    fresh=True,
)

# One failing value per row, in table order (R1 has two inputs; either fails it).
ROWS: list[tuple[str, dict[str, Any]]] = [
    ("session", {"links_up": False}),
    ("wrong_robot", {"robot_type_ok": False}),
    ("not_enabled", {"enable_status": 0}),
    ("alarm", {"error_status": 1}),
    ("mode", {"robot_mode": 3}),
    ("queue_stopped", {"run_queued_cmd": 0}),
    ("motion_link", {"motion_link_up": False}),
    ("latched", {"stop_latched": True}),
    ("stale_feedback", {"fresh": False}),
    ("drag", {"drag_status": 1}),  # R10 (M6 section 6): hard
]

# The order of judgement (motion.md 7, ruling 202(a)): R1 to R8, then R10, then R9. Freshness, the
# only soft row, is judged last, so any failing hard row wins over it.
JUDGEMENT_ORDER: tuple[str, ...] = (
    "session",  # R1
    "wrong_robot",  # R2
    "not_enabled",  # R3
    "alarm",  # R4
    "mode",  # R5
    "queue_stopped",  # R6
    "motion_link",  # R7
    "latched",  # R8
    "drag",  # R10
    "stale_feedback",  # R9
)


def model(failing: set[str], starting: bool) -> GateVerdict:
    assert sorted(JUDGEMENT_ORDER) == sorted(name for name, _ in ROWS)
    for name in JUDGEMENT_ORDER:
        if name == "latched" and not starting:
            continue
        if name in failing:
            return GateVerdict(ready=False, failure=name, hard=name != "stale_feedback")
    return GateVerdict(ready=True, failure=None, hard=False)


def test_the_failure_names_are_the_table_in_order() -> None:
    assert tuple(GATE_FAILURES) == tuple(name for name, _ in ROWS)
    assert frozenset(HARD_FAILURES) == frozenset(
        {
            "session",
            "wrong_robot",
            "not_enabled",
            "alarm",
            "mode",
            "queue_stopped",
            "motion_link",
            "drag",
        }
    )


@pytest.mark.parametrize("starting", [True, False])
def test_all_good_is_ready(starting: bool) -> None:
    verdict = check_gate(GOOD, starting=starting)
    assert verdict.ready is True
    assert verdict.failure is None
    assert verdict.hard is False


@pytest.mark.parametrize("mode", [5, 7])
def test_both_running_modes_are_ready(mode: int) -> None:
    assert check_gate(replace(GOOD, robot_mode=mode), starting=True).ready is True


@pytest.mark.parametrize("starting", [True, False])
def test_every_combination_of_failing_rows_gives_the_first(starting: bool) -> None:
    for subset in range(1 << len(ROWS)):
        failing = {ROWS[i][0] for i in range(len(ROWS)) if subset >> i & 1}
        changes: dict[str, Any] = {}
        for i, (_, change) in enumerate(ROWS):
            if subset >> i & 1:
                changes.update(change)
        verdict = check_gate(replace(GOOD, **changes), starting=starting)
        assert verdict == model(failing, starting), sorted(failing)


def test_session_not_ok_alone_fails_r1() -> None:
    verdict = check_gate(replace(GOOD, session_ok=False), starting=False)
    assert (verdict.ready, verdict.failure, verdict.hard) == (False, "session", True)


def test_latched_is_checked_only_when_starting_and_is_hard() -> None:
    latched = replace(GOOD, stop_latched=True)
    assert check_gate(latched, starting=True) == GateVerdict(False, "latched", True)
    assert check_gate(latched, starting=False) == GateVerdict(True, None, False)
    # During a stream a latch with stale data is only the soft failure.
    stale = replace(latched, fresh=False)
    assert check_gate(stale, starting=False) == GateVerdict(False, "stale_feedback", False)
    assert check_gate(stale, starting=True) == GateVerdict(False, "latched", True)


@pytest.mark.parametrize("enable_status", [0, 2, -1, 255])
def test_r3_needs_enable_status_exactly_one(enable_status: int) -> None:
    verdict = check_gate(replace(GOOD, enable_status=enable_status), starting=False)
    assert (verdict.failure, verdict.hard) == ("not_enabled", True)


@pytest.mark.parametrize("error_status", [1, 2, -1])
def test_r4_needs_error_status_exactly_zero(error_status: int) -> None:
    verdict = check_gate(replace(GOOD, error_status=error_status), starting=False)
    assert (verdict.failure, verdict.hard) == ("alarm", True)


@pytest.mark.parametrize("mode", range(-1, 13))
def test_r4_and_r5_over_every_robot_mode(mode: int) -> None:
    verdict = check_gate(replace(GOOD, robot_mode=mode), starting=False)
    if mode in (5, 7):
        assert verdict.ready
    elif mode == 9:
        assert (verdict.failure, verdict.hard) == ("alarm", True)  # R4 before R5
    else:
        assert (verdict.failure, verdict.hard) == ("mode", True)


@pytest.mark.parametrize("queued", [0, 2, -1])
def test_r6_needs_run_queued_cmd_exactly_one(queued: int) -> None:
    verdict = check_gate(replace(GOOD, run_queued_cmd=queued), starting=False)
    assert (verdict.failure, verdict.hard) == ("queue_stopped", True)


@pytest.mark.parametrize(
    ("field", "value", "failure"),
    [
        ("links_up", 1, "session"),
        ("session_ok", "yes", "session"),
        ("robot_type_ok", 1, "wrong_robot"),
        ("motion_link_up", 1, "motion_link"),
        ("fresh", 1, "stale_feedback"),
        ("links_up", None, "session"),
    ],
)
def test_a_flag_is_true_only_when_it_is_exactly_true(field: str, value: Any, failure: str) -> None:
    verdict = check_gate(replace(GOOD, **{field: value}), starting=False)
    assert verdict.failure == failure


@pytest.mark.parametrize(
    ("field", "value", "failure"),
    [
        ("enable_status", None, "not_enabled"),
        ("enable_status", "1", "not_enabled"),
        ("error_status", None, "alarm"),
        ("robot_mode", None, "mode"),
        ("run_queued_cmd", None, "queue_stopped"),
    ],
)
def test_a_status_that_is_not_the_named_value_fails(
    field: str, value: Any, failure: str | None
) -> None:
    verdict = check_gate(replace(GOOD, **{field: value}), starting=False)
    assert verdict.failure == failure


@pytest.mark.parametrize("starting", [True, False])
def test_check_gate_is_pure(starting: bool) -> None:
    inputs = replace(GOOD, fresh=False)
    first = check_gate(inputs, starting=starting)
    for _ in range(3):
        assert check_gate(inputs, starting=starting) == first
    assert inputs == replace(GOOD, fresh=False)


def test_gate_values_are_frozen() -> None:
    setter: Callable[[], None] = lambda: setattr(GOOD, "fresh", False)  # noqa: E731
    with pytest.raises(AttributeError):
        setter()
    # Every pair of failing rows in the order of judgement: the earlier one wins (a compact
    # restatement).
    changes = dict(ROWS)
    for a, b in itertools.combinations(JUDGEMENT_ORDER, 2):
        verdict = check_gate(replace(GOOD, **{**changes[a], **changes[b]}), starting=True)
        assert verdict.failure == a, (a, b)


# -- R10: the drag flag (M6 section 6, criterion 4; motion.md 7; gripper.md 11.1) ----------------


@pytest.mark.parametrize("starting", [True, False])
@pytest.mark.parametrize("mode", [5, 7])
def test_r10_fails_hard_with_drag_at_admission_and_during_a_stream(
    starting: bool, mode: int
) -> None:
    """Proven by breaking the product: with R10's check removed from ``check_gate`` this fails.

    At admission (``starting``) the core reports any gate failure as ``not_ready`` (guard G6,
    ``test_state_table.py``); during a stream a hard failure ends it with a fault latch.
    """
    verdict = check_gate(replace(GOOD, robot_mode=mode, drag_status=1), starting=starting)
    assert verdict == GateVerdict(ready=False, failure="drag", hard=True)


@pytest.mark.parametrize("drag_status", [1, 2, -1, 255, None, "0", True])
def test_r10_passes_only_on_drag_status_exactly_zero(drag_status: Any) -> None:
    verdict = check_gate(replace(GOOD, drag_status=drag_status), starting=False)
    assert (verdict.failure, verdict.hard) == ("drag", True)
    assert check_gate(replace(GOOD, drag_status=0), starting=False).ready is True


@pytest.mark.parametrize("starting", [True, False])
def test_r10_is_judged_before_r9_so_a_stale_view_in_drag_mode_fails_hard(starting: bool) -> None:
    """Ruling 202(a), motion.md 7 "Order of judgement", I12: stale and dragging is hard ``drag``."""
    dragging = replace(GOOD, drag_status=1)
    stale = replace(dragging, fresh=False)
    assert check_gate(stale, starting=starting) == GateVerdict(False, "drag", True)
    # The control: stale with no drag is still the soft failure.
    assert check_gate(replace(GOOD, fresh=False), starting=starting) == GateVerdict(
        False, "stale_feedback", False
    )


def test_r10_comes_after_r5_and_after_r8_at_a_start() -> None:
    dragging = replace(GOOD, drag_status=1)
    # Mode 6 is drag mode: R5 fails first; R10 reads the flag itself whatever the mode says.
    assert check_gate(replace(dragging, robot_mode=6), starting=True).failure == "mode"
    # R8 before R10 at a start; during a stream R8 is skipped and R10 decides.
    latched = replace(dragging, stop_latched=True)
    assert check_gate(latched, starting=True) == GateVerdict(False, "latched", True)
    assert check_gate(latched, starting=False) == GateVerdict(False, "drag", True)


def test_with_the_default_drag_status_nothing_changes() -> None:
    assert GOOD.drag_status == 0
    assert check_gate(GOOD, starting=True) == GateVerdict(True, None, False)
    assert GATE_FAILURES[-1] == "drag"
    assert GATE_FAILURES.index("drag") == GATE_FAILURES.index("stale_feedback") + 1
