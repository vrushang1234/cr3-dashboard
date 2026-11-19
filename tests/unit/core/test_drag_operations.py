"""M6 section 6 criterion 1: ``drag_start`` and ``drag_stop`` as operations (core.md 7.4).

``drag_start`` sends ``StartDrag``, ``drag_stop`` sends ``StopDrag``. Each succeeds only once every
command it sent was answered with ErrorID 0 AND fresh feedback shows ``drag_status`` at its new
value (BOARD.md rulings 2 and 13); an unsent command fails it ``rejected``, or ``link_lost`` with
the dashboard link down (rulings 17 and 18); 3 s timeout; an alarm fails ``drag_start`` with
``alarm`` and not ``drag_stop`` (gripper.md 11.1). Driven with constructed facts.
"""

from __future__ import annotations

from typing import NamedTuple

import pytest

from backend.core.operations import (
    OPERATION_TIMEOUT_S,
    Operation,
    OperationFacts,
    OperationKind,
)

MS = 1_000_000
T0 = 1_000 * 1_000_000_000
K = OperationKind


class Case(NamedTuple):
    kind: OperationKind
    command: str  # the command it sends
    target: int  # the drag flag that confirms it
    before: int  # the drag flag before it


DRAG_KINDS = [
    pytest.param(Case(K.DRAG_START, "StartDrag", 1, 0), id="drag_start"),
    pytest.param(Case(K.DRAG_STOP, "StopDrag", 0, 1), id="drag_stop"),
]


def facts(at_ms: float, **kw: object) -> OperationFacts:
    """An enabled arm, fresh feedback, the dashboard link up."""
    values: dict[str, object] = {
        "fresh": True,
        "dashboard_up": True,
        "robot_mode": 5,
        "enable_status": 1,
        "error_status": 0,
        "run_queued_cmd": 1,
        "drag_status": 0,
        "replies": (),
    }
    values.update(kw)
    return OperationFacts(now_ns=T0 + round(at_ms * MS), **values)  # type: ignore[arg-type]


def begun(kind: OperationKind) -> Operation:
    op = Operation(kind, operation_id="op-drag", now_ns=T0)
    op.begin()
    return op


def test_the_two_kinds_are_built_and_time_out_after_3_s() -> None:
    """``Operation`` no longer raises ``NotImplementedError`` for either kind."""
    for kind in (K.DRAG_START, K.DRAG_STOP):
        op = Operation(kind, operation_id="x", now_ns=T0)
        assert op.timeout_s == OPERATION_TIMEOUT_S[kind] == 3.0
        step = op.begin()
        assert step.done is None
        assert step.code is None
        assert op.advance(facts(1)).done is None
    assert (K.DRAG_START.value, K.DRAG_STOP.value) == ("drag_start", "drag_stop")


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_begin_sends_exactly_the_one_command(case: Case) -> None:
    kind, command, _target, _before = case
    op = Operation(kind, operation_id="op-drag", now_ns=T0)
    step = op.begin()
    assert step.send == (command,)
    with pytest.raises(RuntimeError):
        op.begin()


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_success_needs_the_reply_and_then_fresh_feedback_with_the_new_flag(case: Case) -> None:
    kind, command, target, before = case
    """Proven by breaking the product: with ``self._all_answered() and`` removed from
    ``_advance_drag`` this fails at 100 ms (feedback alone would succeed)."""
    op = begun(kind)
    # Feedback shows the new value, but the command has not been answered: not done (ruling 2).
    for at_ms in range(20, 1_000, 20):
        assert op.advance(facts(at_ms, drag_status=target)).done is None, at_ms
    # The reply comes, but the newest view is stale: not done.
    step = op.advance(facts(1_000, drag_status=target, fresh=False, replies=((command, "ok"),)))
    assert step.done is None
    # Fresh, but the flag still reads its old value: not done.
    assert op.advance(facts(1_020, drag_status=before)).done is None
    # Fresh, the new value: done.
    step = op.advance(facts(1_040, drag_status=target))
    assert (step.done, step.code, step.send) == ("succeeded", None, ())


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_the_reply_and_the_feedback_on_one_cycle_succeed(case: Case) -> None:
    kind, command, target, before = case
    op = begun(kind)
    assert op.advance(facts(20, drag_status=before)).done is None
    step = op.advance(facts(40, drag_status=target, replies=((command, "ok"),)))
    assert (step.done, step.code) == ("succeeded", None)


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_a_reply_to_another_command_does_not_count(case: Case) -> None:
    kind, command, target, _before = case
    other = "StopDrag" if command == "StartDrag" else "StartDrag"
    op = begun(kind)
    replies = ((other, "ok"), ("GetErrorID", "ok"), ("EnableRobot", "ok"))
    for at_ms in range(20, 2_000, 20):
        step = op.advance(facts(at_ms, drag_status=target, replies=replies))
        assert step.done is None, at_ms
    # A rejection of a command this operation did not send does not fail it either.
    assert op.advance(facts(2_000, drag_status=target, replies=((other, "rejected"),))).done is None


@pytest.mark.parametrize("case", DRAG_KINDS)
@pytest.mark.parametrize(
    ("result", "up", "code"),
    [
        ("rejected", True, "rejected"),
        ("rejected", False, "rejected"),
        ("unsent", True, "rejected"),
        ("unsent", False, "link_lost"),
        ("no_reply", True, "link_lost"),
    ],
)
def test_each_failure_of_the_reply(
    case: Case,
    result: str,
    up: bool,
    code: str,
) -> None:
    """The feedback condition already holds: the reply's failure still decides."""
    kind, command, target, _ = case
    op = begun(kind)
    step = op.advance(facts(50, dashboard_up=up, drag_status=target, replies=((command, result),)))
    assert (step.done, step.code, step.send) == ("failed", code, ())


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_a_lost_dashboard_link_fails_with_link_lost(case: Case) -> None:
    kind, command, target, before = case
    op = begun(kind)
    assert op.advance(facts(20, drag_status=before)).done is None
    step = op.advance(facts(40, dashboard_up=False, drag_status=before))
    assert (step.done, step.code) == ("failed", "link_lost")
    # A lost link after the reply and with the new flag shown still fails: the link is checked.
    op = begun(kind)
    step = op.advance(
        facts(40, dashboard_up=False, drag_status=target, fresh=False, replies=((command, "ok"),))
    )
    assert (step.done, step.code) == ("failed", "link_lost")


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_the_3_s_timeout_at_its_boundary(case: Case) -> None:
    kind, command, _target, before = case
    op = begun(kind)
    assert op.advance(facts(20, drag_status=before, replies=((command, "ok"),))).done is None
    assert op.advance(facts(2_999, drag_status=before)).done is None
    assert op.advance(facts(2_999.999, drag_status=before)).done is None
    step = op.advance(facts(3_000, drag_status=before))
    assert (step.done, step.code, step.send) == ("failed", "timeout", ())


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_unanswered_until_the_timeout_fails_even_with_the_new_flag(case: Case) -> None:
    kind, _command, target, _before = case
    op = begun(kind)
    assert op.advance(facts(2_999, drag_status=target)).done is None
    step = op.advance(facts(3_000, drag_status=target))
    assert (step.done, step.code) == ("failed", "timeout")


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_success_just_before_the_timeout(case: Case) -> None:
    kind, command, target, _before = case
    op = begun(kind)
    step = op.advance(facts(2_999, drag_status=target, replies=((command, "ok"),)))
    assert (step.done, step.code) == ("succeeded", None)


@pytest.mark.parametrize("alarm", [{"error_status": 1}, {"robot_mode": 9}])
def test_an_alarm_fails_drag_start_with_alarm(alarm: dict[str, int]) -> None:
    """Proven by breaking the product: with ``OperationKind.DRAG_START`` removed from
    ``_FAILS_ON_ALARM`` this fails."""
    op = begun(K.DRAG_START)
    step = op.advance(facts(50, drag_status=0, **alarm))
    assert (step.done, step.code) == ("failed", "alarm")
    # Even after the reply, with drag mode shown on.
    op = begun(K.DRAG_START)
    step = op.advance(facts(50, drag_status=1, replies=(("StartDrag", "ok"),), **alarm))
    assert (step.done, step.code) == ("failed", "alarm")


@pytest.mark.parametrize("alarm", [{"error_status": 1}, {"robot_mode": 9}])
def test_an_alarm_does_not_fail_drag_stop(alarm: dict[str, int]) -> None:
    """``drag_stop`` keeps waiting through an alarm: it ends by its own condition or timeout."""
    op = begun(K.DRAG_STOP)
    for at_ms in range(20, 3_000, 20):
        step = op.advance(facts(at_ms, drag_status=1, **alarm))
        assert step.done is None, at_ms
    assert op.advance(facts(3_000, drag_status=1, **alarm)).code == "timeout"
    op = begun(K.DRAG_STOP)
    assert op.advance(facts(50, drag_status=1, replies=(("StopDrag", "ok"),), **alarm)).done is None
    step = op.advance(facts(100, drag_status=0, **alarm))
    assert (step.done, step.code) == ("succeeded", None)


@pytest.mark.parametrize("case", DRAG_KINDS)
@pytest.mark.parametrize("ending", ["succeeded", "rejected", "timeout", "link_lost"])
def test_nothing_is_sent_after_the_end_and_the_end_stays(case: Case, ending: str) -> None:
    kind, command, target, before = case
    op = begun(kind)
    if ending == "succeeded":
        last = op.advance(facts(50, drag_status=target, replies=((command, "ok"),)))
    elif ending == "rejected":
        last = op.advance(facts(50, replies=((command, "rejected"),)))
    elif ending == "timeout":
        last = op.advance(facts(3_000, drag_status=before))
    else:
        last = op.advance(facts(50, dashboard_up=False))
    assert last.done is not None
    assert op.result is not None
    assert (op.result.done, op.result.code) == (last.done, last.code)
    later = [
        facts(100, drag_status=before),
        facts(200, drag_status=target, replies=((command, "rejected"),)),
        facts(4_000, dashboard_up=False, error_status=1),
        facts(10_000, drag_status=target, replies=((command, "ok"),)),
    ]
    for f in later:
        step = op.advance(f)
        assert step.send == ()
        assert (step.done, step.code) == (last.done, last.code)


@pytest.mark.parametrize("case", DRAG_KINDS)
def test_nothing_but_the_one_command_is_ever_sent(case: Case) -> None:
    kind, _command, _target, before = case
    op = begun(kind)
    sent: list[str] = []
    for at_ms in range(20, 3_100, 20):
        sent.extend(op.advance(facts(at_ms, drag_status=before, run_queued_cmd=0)).send)
    assert sent == []
