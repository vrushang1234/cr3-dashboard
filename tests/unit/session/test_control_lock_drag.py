"""T6.12 criterion 5 (M6 section 9.2; BOARD.md ruling 117(b)): `ControlLocks.begin_take_over` and
`poll_take_over` with `drag_on`, with an injected clock. The earlier lock tests
(`test_control_lock.py`) run unchanged at the default.

Cost: well under a second.
"""

from __future__ import annotations

import inspect

import pytest

from backend.session.control_lock import (
    DRAG_TAKE_OVER_MESSAGE,
    TAKE_OVER_TIMEOUT_S,
    ControlLocks,
)

NS = 1_000_000_000


def t(seconds: float) -> int:
    return round(seconds * NS)


@pytest.fixture
def locks() -> ControlLocks:
    """`a` holds both robots, `b` is connected too."""
    made = ControlLocks({"r0": None, "r1": None})
    made.on_connect("a", "tab-a", t(0))
    made.on_connect("b", "tab-b", t(1))
    return made


def held_by(locks: ControlLocks, robot_id: str = "r0") -> tuple[str | None, str | None, bool]:
    view = locks.view(robot_id)
    return view.holder_client_id, view.take_over_by, view.in_grace


def test_the_message_is_the_ruled_one() -> None:
    assert DRAG_TAKE_OVER_MESSAGE == (
        "drag mode is on: end it in the tab that has control, or press Stop"
    )


def test_drag_on_is_keyword_only_and_false_by_default() -> None:
    for method in (ControlLocks.begin_take_over, ControlLocks.poll_take_over):
        parameter = inspect.signature(method).parameters["drag_on"]
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
        assert parameter.default is False


# -- begin_take_over -------------------------------------------------------------------------------


def test_begin_in_drag_mode_is_refused_state_refused_and_nothing_changes(
    locks: ControlLocks,
) -> None:
    """Breaking the product: the `if drag_on` line of `begin_take_over` removed makes this fail
    (the take-over begins) (T6.18 C1)."""
    result = locks.begin_take_over("r0", "b", t(2), drag_on=True)
    assert (result.ok, result.code, result.change) == (False, "state_refused", None)
    assert held_by(locks) == ("a", None, False)  # no take-over pending, the lock where it was
    with pytest.raises(RuntimeError):
        locks.poll_take_over("r0", at_rest=True, stream_active=False, now_ns=t(2.05))
    assert locks.holds("r0", "a", connected=True, synced=True) is True


def test_begin_with_the_default_still_begins(locks: ControlLocks) -> None:
    assert locks.begin_take_over("r0", "b", t(2)).ok is True
    assert locks.begin_take_over("r1", "b", t(2), drag_on=False).ok is True
    assert held_by(locks) == ("a", "b", False)


def test_the_order_unavailable_first_then_drag_then_lock_held() -> None:
    """After the availability check and before `lock_held` (M6 9.2)."""
    locks = ControlLocks({"r0": "phase_locked", "r1": None})
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(1))
    assert locks.begin_take_over("r0", "b", t(2), drag_on=True).code == "phase_locked"
    # the holder itself would be lock_held; in drag mode it is state_refused
    assert locks.begin_take_over("r1", "a", t(2)).code == "lock_held"
    assert locks.begin_take_over("r1", "a", t(2), drag_on=True).code == "state_refused"
    # a take-over already pending would make another lock_held; in drag mode: state_refused
    assert locks.begin_take_over("r1", "b", t(3)).ok is True
    locks.on_connect("c", "tab-c", t(3))
    assert locks.begin_take_over("r1", "c", t(3)).code == "lock_held"
    assert locks.begin_take_over("r1", "c", t(3), drag_on=True).code == "state_refused"
    assert held_by(locks, "r1") == ("a", "b", False)  # the pending one is untouched


def test_begin_in_drag_mode_on_a_free_lock_and_on_a_lock_in_grace(locks: ControlLocks) -> None:
    locks.release("r0", "a", t(2))
    assert locks.begin_take_over("r0", "b", t(3), drag_on=True).code == "state_refused"
    assert held_by(locks) == (None, None, False)
    locks.on_disconnect("a", t(4))  # r1 is in its grace period
    assert locks.begin_take_over("r1", "b", t(5), drag_on=True).code == "state_refused"
    assert held_by(locks, "r1") == ("a", None, True)


def test_drag_mode_on_one_robot_does_not_refuse_the_other(locks: ControlLocks) -> None:
    assert locks.begin_take_over("r0", "b", t(2), drag_on=True).code == "state_refused"
    assert locks.begin_take_over("r1", "b", t(2), drag_on=False).ok is True
    done = locks.poll_take_over("r1", at_rest=True, stream_active=False, now_ns=t(2.05))
    assert done is not None
    assert done.ok is True
    assert held_by(locks, "r1") == ("b", None, False)
    assert held_by(locks, "r0") == ("a", None, False)


def test_after_drag_mode_the_requester_may_take_over(locks: ControlLocks) -> None:
    assert locks.begin_take_over("r0", "b", t(2), drag_on=True).code == "state_refused"
    assert locks.begin_take_over("r0", "b", t(3)).ok is True
    done = locks.poll_take_over("r0", at_rest=True, stream_active=False, now_ns=t(3.05))
    assert done is not None
    assert done.change is not None
    assert (done.ok, done.change.how, done.change.holder_client_id) == (True, "take_over", "b")


# -- poll_take_over -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("at_rest", "stream"), [(True, False), (False, False), (False, True)], ids=str
)
def test_a_pending_take_over_ends_refused_at_the_poll_that_sees_drag_mode(
    locks: ControlLocks, at_rest: bool, stream: bool
) -> None:
    """Even with the arm at rest and no stream (where it would pass the lock), the poll that
    sees drag mode ends it `state_refused`; the lock stays where it was. Breaking the product:
    the `if drag_on` line of `poll_take_over` removed makes this fail (T6.18 C1)."""
    assert locks.begin_take_over("r0", "b", t(10)).ok is True
    assert locks.poll_take_over("r0", at_rest=False, stream_active=True, now_ns=t(10.05)) is None
    result = locks.poll_take_over(
        "r0", at_rest=at_rest, stream_active=stream, now_ns=t(10.10), drag_on=True
    )
    assert result is not None
    assert (result.ok, result.code, result.change) == (False, "state_refused", None)
    assert held_by(locks) == ("a", None, False)
    with pytest.raises(RuntimeError):  # it has ended: no later halt_failed
        locks.poll_take_over("r0", at_rest=False, stream_active=True, now_ns=t(13.5))


def test_drag_mode_seen_at_the_timeout_is_state_refused_not_halt_failed(
    locks: ControlLocks,
) -> None:
    assert locks.begin_take_over("r0", "b", t(10)).ok is True
    at_timeout = t(10 + TAKE_OVER_TIMEOUT_S)
    result = locks.poll_take_over(
        "r0", at_rest=False, stream_active=True, now_ns=at_timeout, drag_on=True
    )
    assert result is not None
    assert (result.ok, result.code) == (False, "state_refused")
    assert held_by(locks) == ("a", None, False)


def test_poll_with_the_default_is_unchanged(locks: ControlLocks) -> None:
    assert locks.begin_take_over("r0", "b", t(10)).ok is True
    assert locks.poll_take_over("r0", at_rest=False, stream_active=False, now_ns=t(10.5)) is None
    late = locks.poll_take_over("r0", at_rest=False, stream_active=False, now_ns=t(13.0))
    assert late is not None
    assert (late.ok, late.code) == (False, "halt_failed")
    assert locks.begin_take_over("r0", "b", t(14)).ok is True
    done = locks.poll_take_over(
        "r0", at_rest=True, stream_active=False, now_ns=t(14.05), drag_on=False
    )
    assert done is not None
    assert done.ok is True
    assert held_by(locks) == ("b", None, False)


def test_a_refused_pending_take_over_lets_a_new_one_begin_later(locks: ControlLocks) -> None:
    assert locks.begin_take_over("r0", "b", t(10)).ok is True
    refused = locks.poll_take_over(
        "r0", at_rest=True, stream_active=False, now_ns=t(10.05), drag_on=True
    )
    assert refused is not None
    assert refused.code == "state_refused"
    locks.on_connect("c", "tab-c", t(11))
    assert locks.begin_take_over("r0", "c", t(11)).ok is True  # not lock_held: none is pending
    assert held_by(locks) == ("a", "c", False)
