"""T6.12 criteria 2 to 4 (M6 section 9.2; BOARD.md ruling 117(b); session.md 5; gripper.md 11.3
rule 3 and 11.4): Take Over refused in drag mode, Stop from any tab, and drag mode ended when
nobody holds control.

Black box: a real server on fake robots, two tabs on `/ws/control`, a telemetry watcher for what
the other tab is sent, and what the fake robot received. Drag mode is started through the routes
("ours") or on the fake directly (`set_dragging`, "not ours").

Cost: about 45 s on `-n 2` (fifteen servers; two tests wait past `TAKE_OVER_TIMEOUT_S`), plus the
two serial tests (about 12 s).
"""

from __future__ import annotations

import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.session.control_lock import LOCK_GRACE_S, TAKE_OVER_TIMEOUT_S
from tests.integration.test_api_drag import (
    DRAG_COMMANDS,
    TAKE_OVER_TEXT,
    UNATTENDED_TEXT,
    Clients,
    LiveTab,
    commands,
    drag_server,
    drag_stop,
    drag_token,
    in_drag_mode,
    phase_locked_server,
    state_of,
    stop_drags,
    wait_state,
)
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import enable_robot

FORBIDDEN_ON_REFUSAL = frozenset({"stopdrag", "resetrobot", "disablerobot", "startdrag", "servoj"})
LOCK_FREE_BOUND_S = 0.5  # M6 9.2 criterion 2
# session.md 5 (BOARD.md rulings 167(c) and 168(b)): the refusal's words where Stop would not end
# drag mode (no `drag` grant)
TAKE_OVER_AT_ROBOT_TEXT = "drag mode is on: turn it off at the robot"


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


def is_refusal(message: dict[str, Any]) -> bool:
    return message["code"] == "state_refused"


def check_refused(
    tab: LiveTab,
    after: int,
    holder: LiveTab,
    robot_id: str = "r0",
    words: str = TAKE_OVER_TEXT,
) -> None:
    """The requester's answer: `state_refused` with exactly the ruled words, not holding, the
    holder's label but never the holder's id (ruling 5). The words are `TAKE_OVER_TEXT` where
    `power` and `drag` are granted, `TAKE_OVER_AT_ROBOT_TEXT` elsewhere (`session.md` 5)."""
    answer = tab.wait_state_after(after, is_refusal, 2.0, robot_id, "the take-over refused")
    assert answer["message"] == words
    assert answer["you_hold"] is False
    assert answer["lock"]["holder_client_id"] is None
    assert answer["lock"]["holder_label"] == holder.label


def check_lock_unmoved(rig: ServerRig, holder: LiveTab, robot_id: str = "r0") -> None:
    assert state_of(rig, robot_id)["control"]["lock"]["holder_label"] == holder.label
    assert holder.holds(robot_id)


def drag_off_on_the_feedback(rig: ServerRig, robot_id: str = "r0") -> None:
    """The newest view no longer shows drag mode (neither the flag nor mode 6): until then
    "in drag mode" still holds for Take Over (session.md 5)."""

    def off() -> bool:
        feedback = state_of(rig, robot_id)["feedback"]
        return bool(not feedback["flags"]["drag"] and feedback["robot_mode"] != 6)

    wait_until(off, 3.0, "drag mode off on the feedback")


def take_over_after_drag_mode(tab: LiveTab, robot_id: str = "r0") -> None:
    """Take Over once drag mode has ended: the lock passes to `tab`.

    `drag_ours` in the snapshot follows the feedback's `drag_status == 0` at the next
    supervisor cycle, so a take-over sent in that one cycle is still refused `state_refused`
    (the cautious side, and as session.md 5 defines "in drag mode"). It is sent again then,
    for at most 1 s; any other refusal fails at once."""
    deadline = time.perf_counter() + 1.0
    while True:
        after = tab.take_over(robot_id)
        answer = tab.wait_state_after(
            after,
            lambda m: m["you_hold"] or m["code"] is not None,
            5.0,
            robot_id,
            "the take-over answered",
        )
        if answer["you_hold"]:
            return
        assert answer["code"] == "state_refused", answer
        assert time.perf_counter() < deadline, "Take Over still refused 1 s after drag mode"
        wait_s(0.05)


def wait_s(seconds: float) -> None:
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        time.sleep(0.02)


def nothing_changing(rig: ServerRig, index: int = 0) -> list[str]:
    """Everything the fake robot received besides queries (expected empty)."""
    return commands(rig, index)


# -- Take Over refused in drag mode of ours ------------------------------------------------------


def test_take_over_in_drag_mode_of_ours_is_refused_at_once_and_nothing_is_sent(
    server_factory: Any, clients: Clients
) -> None:
    """Breaking the product (T6.18 C1): `drag_on()` in `ws_control.py` returning False at once
    makes this fail (no refusal); a `stop` submitted on the refusal makes the nothing-sent
    check fail (`['stopdrag'] == []`). `begin_take_over` alone ignoring `drag_on` is not caught
    here, because the next poll refuses the take-over the same way; the unit tests catch it."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    watcher = clients.watcher(rig, other.client_id)
    in_drag_mode(rig, holder)
    rig.fakes[0].clear_received()
    sent_at = time.perf_counter()
    after = other.take_over()
    check_refused(other, after, holder)
    assert time.perf_counter() - sent_at < 1.0  # at once: no halt, no wait for rest
    wait_s(0.5)  # ten polls of a take-over, had one begun
    assert [m for m in other.states_after(after) if m["you_hold"]] == []
    check_lock_unmoved(rig, holder)
    assert nothing_changing(rig) == []
    state = state_of(rig)
    assert state["control"]["stop"]["latched"] is False
    assert state["state"] == "drag"
    assert rig.fakes[0].snapshot().dragging is True
    # only the requester is told: the holder's tab got no refusal
    assert [m for m in holder.states_after(0) if m["code"] is not None] == []
    # ruling 5: the holder's id reaches no other tab, in the refusal or in any event
    assert holder.client_id not in watcher.everything()
    assert holder.client_id not in str(other.snapshot())
    # the holder still holds: it can end drag mode itself
    assert drag_stop(rig, holder.client_id).status_code == 202
    wait_state(rig, "enabled_idle")


def test_take_over_while_the_hand_moves_the_arm_in_drag_mode_never_halts_or_stops(
    server_factory: Any, clients: Clients
) -> None:
    """With the arm moving a take-over that had begun would wait and end `halt_failed` at
    `TAKE_OVER_TIMEOUT_S` with Stop latched and `StopDrag()` sent. Refused, nothing of that."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    in_drag_mode(rig, holder)
    rig.fakes[0].set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])  # the hand, 5 deg/s
    wait_until(lambda: not state_of(rig)["control"]["at_rest"], 3.0, "the arm moving")
    rig.fakes[0].clear_received()
    after = other.take_over()
    check_refused(other, after, holder)
    wait_s(TAKE_OVER_TIMEOUT_S + 0.5)
    assert [m["code"] for m in other.states_after(after)] == ["state_refused"]
    check_lock_unmoved(rig, holder)
    assert not set(nothing_changing(rig)) & FORBIDDEN_ON_REFUSAL
    assert nothing_changing(rig) == []
    state = state_of(rig)
    assert state["control"]["stop"]["latched"] is False
    assert state["state"] == "drag"
    assert rig.fakes[0].snapshot().dragging is True
    rig.fakes[0].set_joint_speeds([0.0] * 6)


# -- Take Over refused in drag mode that is not ours -----------------------------------------------


def _flag_and_mode(rig: ServerRig) -> None:
    rig.fakes[0].set_dragging(True)  # drag_status 1, mode 6


def _flag_only(rig: ServerRig) -> None:
    rig.fakes[0].faults.drag_mode_not_reported = True  # mode 5 (4 when disabled), drag_status 1
    rig.fakes[0].set_dragging(True)


def _mode_only(rig: ServerRig) -> None:
    rig.fakes[0].faults.feedback_field_overrides = {"robot_mode": 6}  # drag_status stays 0


NOT_OURS = {"flag-and-mode": _flag_and_mode, "flag-only": _flag_only, "mode-only": _mode_only}


def _shows(rig: ServerRig, case: str) -> bool:
    feedback = state_of(rig)["feedback"]
    if feedback is None:
        return False
    flag, mode = feedback["flags"]["drag"], feedback["robot_mode"]
    return {
        "flag-and-mode": flag and mode == 6,
        "flag-only": flag and mode != 6,
        "mode-only": (not flag) and mode == 6,
    }[case]


@pytest.mark.parametrize("stale", [False, True], ids=["fresh", "stale"])
@pytest.mark.parametrize("case", list(NOT_OURS))
def test_take_over_in_drag_mode_that_is_not_ours_is_refused_from_the_flag_or_the_mode(
    server_factory: Any, clients: Clients, case: str, stale: bool
) -> None:
    """ "In drag mode": the drag flag or mode 6 on the newest view, fresh or not (session.md 5).
    Breaking the product (T6.18 C1): `drag_on` in `ws_control.py` reading `drag_status` only
    makes the two mode-only cases fail."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    wait_state(rig, "disabled")
    NOT_OURS[case](rig)
    wait_until(lambda: _shows(rig, case), 3.0, f"the feedback showing {case}")
    if stale:
        rig.fakes[0].faults.feedback_silent = True
        wait_until(lambda: state_of(rig)["feedback"]["fresh"] is False, 3.0, "stale feedback")
        assert _shows(rig, case)  # the newest view is kept
    rig.fakes[0].clear_received()
    after = other.take_over()
    check_refused(other, after, holder)
    wait_s(0.5)
    check_lock_unmoved(rig, holder)
    assert nothing_changing(rig) == []
    assert state_of(rig)["control"]["stop"]["latched"] is False


def test_take_over_is_refused_in_drag_mode_whatever_the_grant(
    server_factory: Any, clients: Clients, tmp_path: Path
) -> None:
    """A robot that has not passed Phase 3 (no `drag` in its grant): drag mode started outside
    the dashboard still refuses Take Over, and nothing is sent (no `StopDrag()`: phase lock).
    The refusal does not depend on the grant; its words do (`session.md` 5, BOARD.md ruling
    168(b)): here Stop would not end drag mode, so they say to turn it off at the robot."""
    rig = phase_locked_server(server_factory, tmp_path, passed=2)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    wait_state(rig, "disabled")
    rig.fakes[0].set_dragging(True)
    wait_until(lambda: _shows(rig, "flag-and-mode"), 3.0, "drag mode on the feedback")
    rig.fakes[0].clear_received()
    after = other.take_over()
    check_refused(other, after, holder, words=TAKE_OVER_AT_ROBOT_TEXT)
    wait_s(0.5)
    check_lock_unmoved(rig, holder)
    assert nothing_changing(rig) == []
    assert rig.fakes[0].snapshot().dragging is True


def test_a_pending_take_over_ends_refused_when_drag_mode_begins_and_never_halt_failed(
    server_factory: Any, clients: Clients
) -> None:
    """The take-over waits for a moving arm; drag mode begins on the controller; the next poll
    ends it `state_refused`, without a Stop, and it never reaches `halt_failed`.

    Drag mode is begun on the fake here: started by the holder it cannot happen while a
    take-over waits, because `drag_start` needs the arm at rest with no stream, and that is the
    condition on which the waiting take-over passes the lock at its next poll."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    wait_state(rig, "disabled")
    rig.fakes[0].set_joint_speeds([2.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    wait_until(lambda: not state_of(rig)["control"]["at_rest"], 3.0, "the arm moving")
    requested_at = time.perf_counter()
    after = other.take_over()
    wait_s(0.6)  # pending: neither passed nor refused
    assert other.states_after(after) == [] or all(
        m["code"] is None and not m["you_hold"] for m in other.states_after(after)
    )
    rig.fakes[0].clear_received()
    began_at = time.perf_counter()
    rig.fakes[0].set_dragging(True)
    check_refused(other, after, holder)
    assert time.perf_counter() - began_at < 1.0
    remaining = requested_at + TAKE_OVER_TIMEOUT_S + 0.5 - time.perf_counter()
    wait_s(max(0.0, remaining))
    codes = [m["code"] for m in other.states_after(after) if m["code"] is not None]
    assert codes == ["state_refused"]  # and no halt_failed
    check_lock_unmoved(rig, holder)
    assert state_of(rig)["control"]["stop"]["latched"] is False
    assert nothing_changing(rig) == []
    rig.fakes[0].set_joint_speeds([0.0] * 6)


def test_drag_mode_on_one_robot_does_not_block_take_over_on_the_other(
    server_factory: Any, clients: Clients
) -> None:
    rig = drag_server(server_factory, robots=2)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    in_drag_mode(rig, holder, "r0")
    wait_until(lambda: state_of(rig, "r1")["control"]["at_rest"], 6.0, "r1 at rest")
    after = other.take_over("r1")
    other.wait_state_after(after, lambda m: m["you_hold"], 5.0, "r1", "r1 taken over")
    after = other.take_over("r0")
    check_refused(other, after, holder, "r0")
    check_lock_unmoved(rig, holder, "r0")
    assert state_of(rig, "r0")["state"] == "drag"
    assert not set(commands(rig, 1)) & DRAG_COMMANDS


# -- Stop from any tab in drag mode ----------------------------------------------------------------


def _stop_with_a_stalled_body(rig: ServerRig, client_id: str) -> None:
    """Rulings 6 and 20: Stop has latched, sent `StopDrag()` and ended drag mode while its body
    has not even arrived; then the body is sent and the answer is 200."""
    body = b'{"reason": "body held back"}'
    head = (
        "POST /api/v1/stop HTTP/1.1\r\n"
        f"Host: {rig.host_header}\r\n"
        f"X-CR3-Token: {rig.token}\r\n"
        f"X-CR3-Client: {client_id}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", rig.port), timeout=10.0) as sock:
        sock.sendall(head)
        wait_until(lambda: stop_drags(rig) != [], 3.0, "StopDrag() before the body")
        wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 3.0, "drag mode off")
        sock.sendall(body)
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk
    assert response.startswith(b"HTTP/1.1 200"), bytes(response[:80])


@pytest.mark.parametrize("who", ["other-tab-body-held-back", "holder-unreadable-body"])
def test_stop_from_any_tab_ends_drag_mode_at_once_and_then_take_over_works(
    server_factory: Any, clients: Clients, who: str
) -> None:
    """Breaking the product: `stop_drag_command` not issued by the Stop sequence in drag mode of
    ours (its `drag_ours` input false) makes this fail (T6.18 C1)."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    in_drag_mode(rig, holder)
    rig.fakes[0].clear_received()
    if who == "other-tab-body-held-back":
        _stop_with_a_stalled_body(rig, other.client_id)
    else:
        response = request(
            rig,
            "POST",
            "/stop",
            client_id=holder.client_id,
            content=b'{"reason": ',
        )
        assert response.status_code == 200, response.text
        wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 3.0, "drag mode off")
    assert commands(rig)[0] == "stopdrag"  # the first command after the latch
    stop = state_of(rig)["control"]["stop"]
    assert (stop["latched"], stop["cause"]) == (True, "operator")
    drag_off_on_the_feedback(rig)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    take_over_after_drag_mode(other)


# -- nobody in control -----------------------------------------------------------------------------


def _server_drag_stop(watcher: Any) -> dict[str, Any]:
    event: dict[str, Any] = watcher.wait_event(
        "operation",
        lambda e: e["data"]["op"] == "drag_stop" and e["data"]["what"] == "started",
    )
    assert event["data"]["origin"] == "server"
    assert event["data"]["client_id"] is None
    return event


def _unattended_notice(watcher: Any) -> dict[str, Any]:
    event: dict[str, Any] = watcher.wait_event(
        "notice", lambda e: e["data"]["code"] == "drag_ended_unattended"
    )
    assert event["message"] == UNATTENDED_TEXT
    assert event["robot_id"] == "r0"
    return event


@pytest.mark.serial  # a: StopDrag() within LOCK_FREE_BOUND_S of the release
def test_the_holder_releasing_the_lock_in_drag_mode_ends_drag_mode_at_once(
    server_factory: Any, clients: Clients
) -> None:
    """Breaking the product: `_end_drag_when_free` in `ws_control.py` returning at once makes
    this fail, and the two other tests of the rule too (T6.18 C1)."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    watcher = clients.watcher(rig, other.client_id)
    in_drag_mode(rig, holder)
    rig.fakes[0].clear_received()
    released_ns = time.perf_counter_ns()
    holder.lock_message("lock_release")
    wait_until(lambda: stop_drags(rig) != [], 2.0, "StopDrag()")
    assert (stop_drags(rig)[0] - released_ns) / 1e9 <= LOCK_FREE_BOUND_S
    wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 2.0, "drag mode off")
    _server_drag_stop(watcher)
    _unattended_notice(watcher)
    assert state_of(rig)["control"]["stop"]["latched"] is False  # rule 3 latches nothing
    assert commands(rig) == ["stopdrag"]
    assert holder.client_id not in watcher.everything()  # ruling 5
    drag_off_on_the_feedback(rig)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    take_over_after_drag_mode(other)


@pytest.mark.serial  # a: drag mode kept for the 5 s grace, ended after it
def test_the_holder_tab_closed_in_drag_mode_keeps_drag_mode_through_the_grace_then_ends_it(
    server_factory: Any, clients: Clients
) -> None:
    """Drag mode stays on while the lock is in its grace period (Take Over still refused), and
    ends within 0.5 s of the lock becoming free; then Take Over works."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    watcher = clients.watcher(rig, other.client_id)
    in_drag_mode(rig, holder)
    rig.fakes[0].clear_received()
    mark = other.mark()
    closed_ns = time.perf_counter_ns()
    holder.close()
    wait_s(1.0)
    after = other.take_over()
    check_refused(other, after, holder)
    wait_s(LOCK_GRACE_S - 0.4 - (time.perf_counter_ns() - closed_ns) / 1e9)
    # 4.6 s after the close: still in grace, drag mode still on, nothing sent
    assert (time.perf_counter_ns() - closed_ns) / 1e9 < LOCK_GRACE_S
    assert stop_drags(rig) == []
    assert rig.fakes[0].snapshot().dragging is True
    assert state_of(rig)["state"] == "drag"

    def freed() -> list[tuple[int, dict[str, Any]]]:
        return [
            (t, m)
            for t, m in other.arrivals[mark:]
            if m["type"] == "control_state"
            and m["robot_id"] == "r0"
            and m["lock"]["holder_label"] is None
        ]

    wait_until(lambda: freed() != [], 3.0, "the lock freed")
    wait_until(lambda: stop_drags(rig) != [], 2.0, "StopDrag()")
    freed_ns = freed()[0][0]
    stop_ns = stop_drags(rig)[0]
    assert (freed_ns - closed_ns) / 1e9 >= LOCK_GRACE_S
    assert (stop_ns - closed_ns) / 1e9 >= LOCK_GRACE_S
    assert (stop_ns - freed_ns) / 1e9 <= LOCK_FREE_BOUND_S
    assert (freed_ns - closed_ns) / 1e9 <= LOCK_GRACE_S + 1.0
    wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 2.0, "drag mode off")
    _server_drag_stop(watcher)
    _unattended_notice(watcher)
    assert state_of(rig)["control"]["stop"]["latched"] is False
    drag_off_on_the_feedback(rig)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    take_over_after_drag_mode(other)


def test_when_the_controller_ignores_the_first_stop_drag_the_rule_ends_in_drag_stop_failed(
    server_factory: Any, clients: Clients
) -> None:
    """The lock-free rule's `drag_stop` fails (its `StopDrag()` ignored): Stop latches with
    cause `drag_stop_failed` at the planned-stop rung, which sends `StopDrag()` again and ends
    drag mode; Take Over then works, and no `halt_failed` is ever given."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    watcher = clients.watcher(rig, other.client_id)
    in_drag_mode(rig, holder)
    rig.fakes[0].faults.stop_drag_ignored = True
    rig.fakes[0].clear_received()
    holder.lock_message("lock_release")
    wait_until(lambda: stop_drags(rig) != [], 2.0, "the first StopDrag()")
    rig.fakes[0].faults.stop_drag_ignored = False  # the controller answers the next one
    assert rig.fakes[0].snapshot().dragging is True
    _server_drag_stop(watcher)
    _unattended_notice(watcher)
    failed = watcher.wait_event(
        "operation",
        lambda e: e["data"]["op"] == "drag_stop" and e["data"]["what"] == "failed",
        timeout_s=6.0,
    )
    assert failed["data"]["origin"] == "server"
    latched = watcher.wait_event("stop", lambda e: e["data"]["what"] == "latched", 3.0)
    assert latched["data"]["cause"] == "drag_stop_failed"
    assert latched["data"]["phase"] == "planned_stop"
    wait_until(lambda: len(stop_drags(rig)) >= 2, 3.0, "StopDrag() again, from the Stop")
    wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 3.0, "drag mode off")
    drag_off_on_the_feedback(rig)
    assert "resetrobot" not in commands(rig)
    assert state_of(rig)["control"]["stop"]["cause"] == "drag_stop_failed"
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    take_over_after_drag_mode(other)
    assert "halt_failed" not in [
        m["code"] for m in other.snapshot() if m["type"] == "control_state"
    ]


def test_a_drag_stop_owed_while_drag_start_is_pending_survives_another_tab_taking_the_lock(
    server_factory: Any, clients: Clients
) -> None:
    """Ruling 129(i): the holder releases the lock while its `drag_start` is still pending (the
    controller starts drag mode 1 s after `StartDrag()`, `start_drag_delay_s`), and another tab
    takes the free lock before drag mode is on. The `drag_stop` owed by the rule "nobody holds
    control" stays owed (it is refused `busy` while the start is pending) and is carried out once
    drag mode is on: `StopDrag()` arrives after `StartDrag()`, drag mode ends, the notice is
    published, nothing latched, and the new holder sent nothing but its lock request.

    Breaking the product: `_end_drag_when_free` forgetting the owed `drag_stop` when the lock is
    held (the code before ruling 129(i)) made it fail: drag mode stayed on, no `StopDrag()`."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    watcher = clients.watcher(rig, other.client_id)
    enable_robot(rig, holder.client_id)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    rig.fakes[0].faults.start_drag_delay_s = 1.0 * 20.0  # 1 s at the fake's time scale of 20
    token = drag_token(rig, holder.client_id)
    rig.fakes[0].clear_received()
    accepted = request(
        rig, "POST", "/robots/r0/drag/start", client_id=holder.client_id,
        json={"confirm_token": token},
    )  # fmt: skip
    assert accepted.status_code == 202, accepted.text
    mark = other.mark()
    holder.lock_message("lock_release")
    other.wait_state_after(
        mark, lambda m: m["lock"]["holder_label"] is None, 3.0, "r0", "the lock free"
    )
    mark = other.mark()
    other.lock_message("lock_request")
    other.wait_state_after(mark, lambda m: m["you_hold"], 3.0, "r0", "the other tab holds")
    assert rig.fakes[0].snapshot().dragging is False, "precondition: drag mode is not on yet"
    assert commands(rig) == ["startdrag"]
    wait_until(lambda: stop_drags(rig) != [], 4.0, "StopDrag() once drag mode is on")
    wait_until(lambda: rig.fakes[0].snapshot().dragging is False, 3.0, "drag mode off")
    start_ns = next(r.time_ns for r in rig.fakes[0].received() if r.name == "startdrag")
    assert stop_drags(rig)[0] > start_ns
    assert commands(rig) == ["startdrag", "stopdrag"]
    _server_drag_stop(watcher)
    _unattended_notice(watcher)
    assert state_of(rig)["control"]["stop"]["latched"] is False
    assert other.holds()
    assert holder.client_id not in watcher.everything()  # ruling 5


def test_enable_then_take_over_without_drag_mode_still_passes_the_lock(
    server_factory: Any, clients: Clients
) -> None:
    """The default: with drag mode off a take-over at rest still passes the lock (session.md 5)."""
    rig = drag_server(server_factory)
    holder = clients.tab(rig)
    other = clients.tab(rig)
    enable_robot(rig, holder.client_id)
    wait_until(lambda: state_of(rig)["control"]["at_rest"], 6.0, "at rest")
    after = other.take_over()
    other.wait_state_after(after, lambda m: m["you_hold"], 5.0, "r0", "the lock taken over")
    assert other.states_after(after)[-1]["code"] is None
