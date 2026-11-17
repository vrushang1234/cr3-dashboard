"""T4.4 criteria 1 to 4: the control lock (session.md section 5), with an injected clock."""

from __future__ import annotations

import pytest

from backend.session.control_lock import (
    CONTROL_SILENCE_S,
    LOCK_GRACE_S,
    TAKE_OVER_TIMEOUT_S,
    ControlLocks,
)

NS = 1_000_000_000


def t(seconds: float) -> int:
    return round(seconds * NS)


@pytest.fixture
def locks() -> ControlLocks:
    return ControlLocks({"r0": None, "r1": None})


def test_the_constants() -> None:
    assert (LOCK_GRACE_S, TAKE_OVER_TIMEOUT_S, CONTROL_SILENCE_S) == (5.0, 3.0, 5.0)


# -- automatic grant at hello -------------------------------------------------------------------


def test_the_first_client_gets_every_free_lock_at_hello(locks: ControlLocks) -> None:
    changes = locks.on_connect("a", "tab-a", t(0))
    assert {(c.robot_id, c.how, c.holder_client_id, c.previous_client_id) for c in changes} == {
        ("r0", "automatic", "a", None),
        ("r1", "automatic", "a", None),
    }
    view = locks.view("r0")
    assert (view.robot_id, view.available, view.holder_client_id, view.holder_label) == (
        "r0",
        True,
        "a",
        "tab-a",
    )
    assert view.since_ns == t(0)
    assert (view.in_grace, view.take_over_by) == (False, None)


def test_a_second_client_gets_nothing_while_the_lock_is_held(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    assert locks.on_connect("b", "tab-b", t(1)) == ()
    assert locks.view("r0").holder_client_id == "a"


def test_a_robot_with_a_free_lock_and_one_held(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.release("r1", "a", t(1))
    changes = locks.on_connect("b", "tab-b", t(2))
    assert [(c.robot_id, c.holder_client_id) for c in changes] == [("r1", "b")]


def test_a_free_lock_is_not_handed_to_a_connected_tab_by_itself(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(1))
    result = locks.release("r0", "a", t(2))
    assert result.ok is True
    assert result.change is not None
    assert result.change.how == "released"
    assert locks.view("r0").holder_client_id is None
    assert locks.tick(t(100)) == ()
    assert locks.view("r0").holder_client_id is None  # until someone requests it
    assert locks.request("r0", "b", t(101)).ok is True
    assert locks.view("r0").holder_client_id == "b"


# -- request, release ----------------------------------------------------------------------------


def test_request_of_a_free_lock_is_granted_and_of_a_held_lock_refused(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    refused = locks.request("r0", "b", t(1))
    assert (refused.ok, refused.code, refused.change) == (False, "lock_held", None)
    assert locks.view("r0").holder_client_id == "a"
    locks.release("r0", "a", t(2))
    granted = locks.request("r0", "b", t(3))
    assert granted.ok is True
    assert granted.code is None
    assert granted.change is not None
    assert (granted.change.how, granted.change.holder_client_id) == ("requested", "b")
    assert granted.change.previous_client_id is None


def test_the_holder_requesting_again_is_not_refused(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    assert locks.request("r0", "a", t(1)).ok is True
    assert locks.view("r0").holder_client_id == "a"


def test_release_by_a_non_holder_is_refused(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    result = locks.release("r0", "b", t(1))
    assert (result.ok, result.code) == (False, "not_lock_holder")
    assert locks.view("r0").holder_client_id == "a"
    free = locks.release("r1", "a", t(2))
    assert free.ok
    again = locks.release("r1", "a", t(3))
    assert (again.ok, again.code) == (False, "not_lock_holder")


def test_locks_are_per_robot(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.release("r1", "a", t(1))
    assert locks.request("r1", "b", t(2)).ok
    assert locks.view("r0").holder_client_id == "a"
    assert locks.view("r1").holder_client_id == "b"


# -- a robot with no lock ------------------------------------------------------------------------


def test_a_robot_without_a_lock_refuses_every_request_with_its_reason() -> None:
    locks = ControlLocks({"r0": "phase_locked", "r1": None})
    assert locks.on_connect("a", "tab-a", t(0)) != ()
    view = locks.view("r0")
    assert view.available is False
    assert view.holder_client_id is None
    for result in (
        locks.request("r0", "a", t(1)),
        locks.release("r0", "a", t(1)),
        locks.begin_take_over("r0", "a", t(1)),
    ):
        assert (result.ok, result.code) == (False, "phase_locked")
    assert locks.holds("r0", "a", connected=True, synced=True) is False
    assert locks.view("r1").holder_client_id == "a"


def test_hello_grants_nothing_for_a_robot_without_a_lock() -> None:
    locks = ControlLocks({"r0": "not_implemented"})
    assert locks.on_connect("a", "tab-a", t(0)) == ()


# -- the grace period ----------------------------------------------------------------------------


def test_grace_keeps_the_lock_at_4_9_s_and_frees_it_at_5_0_s(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_disconnect("a", t(10))
    view = locks.view("r0")
    assert (view.holder_client_id, view.in_grace) == ("a", True)
    assert locks.tick(t(14.9)) == ()
    assert locks.view("r0").holder_client_id == "a"
    changes = locks.tick(t(15.0))
    assert {(c.robot_id, c.how, c.holder_client_id, c.previous_client_id) for c in changes} == {
        ("r0", "expired", None, "a"),
        ("r1", "expired", None, "a"),
    }
    view = locks.view("r0")
    assert (view.holder_client_id, view.in_grace) == (None, False)
    assert locks.tick(t(16.0)) == ()  # expired once only


def test_the_holder_reconnecting_inside_the_grace_period_keeps_the_lock(
    locks: ControlLocks,
) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_disconnect("a", t(10))
    locks.on_connect("a", "tab-a", t(12))
    assert locks.view("r0").holder_client_id == "a"
    assert locks.view("r0").in_grace is False
    assert locks.tick(t(30)) == ()
    assert locks.view("r0").holder_client_id == "a"


def test_another_client_cannot_take_a_lock_that_is_in_grace(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(1))
    locks.on_disconnect("a", t(2))
    assert locks.request("r0", "b", t(3)).code == "lock_held"
    assert locks.on_connect("c", "tab-c", t(4)) == ()


def test_a_non_holder_disconnecting_changes_nothing(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(1))
    locks.on_disconnect("b", t(2))
    assert locks.view("r0").holder_client_id == "a"
    assert locks.view("r0").in_grace is False
    assert locks.tick(t(50)) == ()


# -- take over -----------------------------------------------------------------------------------


def start_take_over(locks: ControlLocks, at_s: float = 10.0) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(1))
    result = locks.begin_take_over("r0", "b", t(at_s))
    assert result.ok is True
    assert result.code is None


def test_take_over_passes_the_lock_when_the_arm_is_at_rest_with_no_stream(
    locks: ControlLocks,
) -> None:
    start_take_over(locks)
    assert locks.view("r0").take_over_by == "b"
    assert locks.view("r0").holder_client_id == "a"
    result = locks.poll_take_over("r0", at_rest=True, stream_active=False, now_ns=t(10.05))
    assert result is not None
    assert result.ok is True
    assert result.change is not None
    assert (
        result.change.how,
        result.change.holder_client_id,
        result.change.previous_client_id,
    ) == (
        "take_over",
        "b",
        "a",
    )
    view = locks.view("r0")
    assert (view.holder_client_id, view.holder_label, view.take_over_by) == ("b", "tab-b", None)


@pytest.mark.parametrize(
    ("at_rest", "stream"), [(False, False), (True, True), (False, True)], ids=str
)
def test_take_over_waits_while_the_arm_moves_or_a_stream_is_active(
    locks: ControlLocks, at_rest: bool, stream: bool
) -> None:
    start_take_over(locks)
    for step in range(1, 59):
        assert (
            locks.poll_take_over(
                "r0", at_rest=at_rest, stream_active=stream, now_ns=t(10 + step * 0.05)
            )
            is None
        )
    assert locks.view("r0").holder_client_id == "a"
    assert locks.view("r0").take_over_by == "b"
    done = locks.poll_take_over("r0", at_rest=True, stream_active=False, now_ns=t(12.95))
    assert done is not None
    assert done.ok


def test_take_over_fails_with_halt_failed_after_3_s_and_the_lock_stays(
    locks: ControlLocks,
) -> None:
    start_take_over(locks, 10.0)
    assert locks.poll_take_over("r0", at_rest=False, stream_active=True, now_ns=t(12.99)) is None
    result = locks.poll_take_over("r0", at_rest=False, stream_active=True, now_ns=t(13.0))
    assert result is not None
    assert (result.ok, result.code, result.change) == (False, "halt_failed", None)
    view = locks.view("r0")
    assert (view.holder_client_id, view.take_over_by) == ("a", None)
    # the requester may try again
    assert locks.begin_take_over("r0", "b", t(14)).ok is True


def test_take_over_by_the_holder_is_refused_lock_held(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    result = locks.begin_take_over("r0", "a", t(1))
    assert (result.ok, result.code) == (False, "lock_held")
    assert locks.view("r0").take_over_by is None


def test_a_second_take_over_while_one_is_pending_is_refused_lock_held(
    locks: ControlLocks,
) -> None:
    start_take_over(locks)
    for client in ("c", "b"):
        locks.on_connect(client, f"tab-{client}", t(11))
        result = locks.begin_take_over("r0", client, t(11))
        assert (result.ok, result.code) == (False, "lock_held")
    assert locks.view("r0").take_over_by == "b"


def test_ruling_the_holder_may_still_command_while_a_take_over_is_pending(
    locks: ControlLocks,
) -> None:
    start_take_over(locks)
    assert locks.holds("r0", "a", connected=True, synced=True) is True
    assert locks.holds("r0", "b", connected=True, synced=True) is False


def test_take_over_of_a_free_lock_is_a_plain_grant_or_refused_never_a_crash(
    locks: ControlLocks,
) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.release("r0", "a", t(1))
    result = locks.begin_take_over("r0", "b", t(2))
    assert isinstance(result.ok, bool)


def test_a_take_over_of_a_lock_in_grace_works_like_any_other(locks: ControlLocks) -> None:
    locks.on_connect("a", "tab-a", t(0))
    locks.on_connect("b", "tab-b", t(0.5))
    locks.on_disconnect("a", t(1))
    assert locks.begin_take_over("r0", "b", t(2)).ok is True
    result = locks.poll_take_over("r0", at_rest=True, stream_active=False, now_ns=t(2.05))
    assert result is not None
    assert result.ok
    assert locks.view("r0").holder_client_id == "b"
    assert locks.view("r0").in_grace is False  # the new holder is connected: no grace for it
    expired = [c for c in locks.tick(t(60)) if c.robot_id == "r0"]
    assert expired == []  # the old holder's grace period must not free the new holder's lock
    assert locks.view("r0").holder_client_id == "b"


# -- holds ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("client", "connected", "synced", "expected"),
    [
        ("a", True, True, True),
        ("a", False, True, False),
        ("a", True, False, False),
        ("a", False, False, False),
        ("b", True, True, False),
        ("nobody", True, True, False),
    ],
)
def test_holds_needs_the_lock_and_an_open_synced_connection(
    locks: ControlLocks, client: str, connected: bool, synced: bool, expected: bool
) -> None:
    locks.on_connect("a", "tab-a", t(0))
    assert locks.holds("r0", client, connected=connected, synced=synced) is expected
    assert locks.holds("r9-unknown", "a", connected=True, synced=True) is False


def test_server_start_has_every_lock_free(locks: ControlLocks) -> None:
    for robot in ("r0", "r1"):
        view = locks.view(robot)
        assert (view.available, view.holder_client_id, view.since_ns) == (True, None, None)
        assert (view.in_grace, view.take_over_by) == (False, None)
