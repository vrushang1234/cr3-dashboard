"""T4.8: the lock messages of `/ws/control` (session.md 5, api.md 6.3), against a real server."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, control, control_states


@pytest.fixture
def one(server_factory: Any) -> ServerRig:
    return server_factory(robots=1)


@pytest.fixture
def tabs() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


def open_tab(rig: ServerRig, tabs: list[WsClient], client_id: str) -> tuple[WsClient, dict]:
    client, _welcome, states = control(rig, client_id)
    tabs.append(client)
    return client, control_states(states)


def request_message(kind: str, robot_id: str = "r0") -> dict[str, Any]:
    return {"type": kind, "robot_id": robot_id, "t_ms": time.perf_counter() * 1000.0}


def state_for(client: WsClient, robot_id: str, timeout_s: float = 3.0, **match: Any) -> dict:
    return client.wait_for(
        lambda m: (
            m["type"] == "control_state"
            and m["robot_id"] == robot_id
            and all(_get(m, k) == v for k, v in match.items())
        ),
        timeout_s,
        f"control_state {robot_id} {match}",
    )


def _get(message: dict[str, Any], dotted: str) -> Any:
    value: Any = message
    for part in dotted.split("."):
        value = value[part]
    return value


def test_the_first_hello_gets_the_lock_automatically_and_the_second_does_not(
    server: ServerRig, tabs: list[WsClient]
) -> None:
    _a, a_states = open_tab(server, tabs, "tab-a")
    _b, b_states = open_tab(server, tabs, "tab-b")
    for robot_id in server.robot_ids:
        assert a_states[robot_id]["you_hold"] is True
        assert a_states[robot_id]["lock"]["available"] is True
        assert a_states[robot_id]["lock"]["holder_client_id"] == "tab-a"
        assert a_states[robot_id]["code"] is None
        assert b_states[robot_id]["you_hold"] is False
        # ruling 5: another tab gets null for the holder's id, but the label and you_hold
        assert b_states[robot_id]["lock"]["holder_client_id"] is None
        assert isinstance(b_states[robot_id]["lock"]["holder_label"], str)
        assert b_states[robot_id]["lock"]["holder_label"]


def test_release_frees_the_lock_and_tells_every_tab_without_handing_it_over(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    a.send(request_message("lock_release"))
    for client, holds in ((a, False), (b, False)):
        message = state_for(client, "r0", **{"lock.holder_client_id": None})
        assert message["you_hold"] is holds
    time.sleep(0.5)  # it is not handed to the other tab by itself
    assert not [m for m in b.collect(0.2) if m["type"] == "control_state" and m["you_hold"]]
    b.send(request_message("lock_request"))
    message = state_for(b, "r0", you_hold=True)
    assert message["lock"]["holder_client_id"] == "tab-b"  # the holder sees its own id
    assert message["code"] is None
    other = state_for(a, "r0", you_hold=False, **{"lock.available": True})
    assert other["lock"]["holder_client_id"] is None  # ruling 5
    assert other["lock"]["holder_label"]


def test_a_refused_request_carries_the_code_for_the_requester_only(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    b.send(request_message("lock_request"))
    refused = state_for(b, "r0", code="lock_held")
    assert refused["you_hold"] is False
    assert refused["lock"]["holder_client_id"] is None  # ruling 5: not the holder's id
    assert refused["lock"]["holder_label"]
    others = [m for m in a.collect(0.4) if m["type"] == "control_state" and m.get("code")]
    assert others == []


def test_take_over_moves_the_lock_when_the_arm_is_at_rest(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    wait_until(
        lambda: request(one, "GET", "/robots/r0/state").json()["control"]["at_rest"], 5.0, "rest"
    )
    b.send(request_message("take_over"))
    message = state_for(b, "r0", timeout_s=5.0, you_hold=True)
    assert message["lock"]["holder_client_id"] == "tab-b"
    old = state_for(a, "r0", you_hold=False, **{"lock.available": True})
    assert old["lock"]["holder_client_id"] is None  # ruling 5
    # the old holder is now refused on lock routes, the new one is not
    refused = request(one, "POST", "/robots/r0/disable", client_id="tab-a")
    assert refused.json()["error"]["code"] == "not_lock_holder"


def test_take_over_when_the_arm_keeps_moving_fails_and_stops_the_robot(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    one.fakes[0].set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    wait_until(
        lambda: not request(one, "GET", "/robots/r0/state").json()["control"]["at_rest"],
        3.0,
        "moving",
    )
    b.send(request_message("take_over"))
    failed = state_for(b, "r0", timeout_s=6.0, code="halt_failed")
    assert failed["you_hold"] is False
    # the lock stays where it was; another tab gets the label, not the id (ruling 5)
    assert failed["lock"]["holder_client_id"] is None
    assert failed["lock"]["holder_label"]
    assert request(one, "GET", "/robots/r0/state").json()["control"]["stop"]["latched"] is True
    one.fakes[0].set_joint_speeds([0.0] * 6)
    del a


def test_a_holder_reconnecting_with_the_same_client_id_keeps_the_lock(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    a.close()
    time.sleep(0.4)
    _again, states = open_tab(one, tabs, "tab-a")
    assert states["r0"]["you_hold"] is True
    assert states["r0"]["lock"]["holder_client_id"] == "tab-a"
    del b


@pytest.mark.serial  # a: closed 4.0 to 6.5 s after the last message
@pytest.mark.slow
def test_a_silent_holder_is_closed_at_5_s_and_its_lock_is_freed_5_s_later(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    """CONTROL_SILENCE_S then LOCK_GRACE_S: a frozen tab cannot keep the lock."""
    a, _ = open_tab(one, tabs, "tab-a")
    b, _ = open_tab(one, tabs, "tab-b")
    started = time.perf_counter()
    bye = a.wait_for(lambda m: m["type"] == "bye", 7.0, "bye")
    closed_at = time.perf_counter() - started
    assert bye["code"] == "slow_client"
    assert a.wait_closed(2.0) == 4408
    assert 4.0 <= closed_at <= 6.5  # about 5 s after the last message (the sync pings)
    # in grace: still held; then free
    held = request(one, "GET", "/robots/r0/state")
    assert held.status_code == 200
    free = b.wait_for(
        lambda m: m["type"] == "control_state" and m["lock"]["holder_client_id"] is None,
        15.0,
        "lock freed",
        keepalive=True,
    )
    assert free["you_hold"] is False
    assert time.perf_counter() - started >= 9.0
    b.send(request_message("lock_request"))
    assert state_for(b, "r0", **{"lock.holder_client_id": "tab-b"})["you_hold"] is True


def test_a_pinging_connection_is_not_closed_for_silence(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    deadline = time.perf_counter() + 6.0
    n = 10
    while time.perf_counter() < deadline:
        a.send({"type": "ping", "n": n, "t_ms": 1000.0 + 500.0 * n})
        n += 1
        time.sleep(0.5)
    pongs = [m for m in a.collect(0.1) if m["type"] == "pong"]
    assert pongs
    assert all(m["type"] != "bye" for m in a.collect(0.1))


def test_lock_messages_for_an_unknown_robot_are_errors(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    a, _ = open_tab(one, tabs, "tab-a")
    a.send(request_message("lock_request", "zz"))
    error = a.wait_for(lambda m: m["type"] == "error", 3.0, "error")
    assert error["code"] == "unknown_robot"
    a.send(request_message("take_over", "zz"))
    assert a.wait_for(lambda m: m["type"] == "error", 3.0)["code"] == "unknown_robot"


def test_the_lock_is_not_available_without_power_on_a_locked_robot(
    server_factory: Any, tabs: list[WsClient]
) -> None:
    """A robot whose `power` capability is not available has no lock (session.md 5)."""
    rig = server_factory(robots=1, simulated=False, wait_links=False)
    client, _welcome, states = control(rig, "tab-a")
    tabs.append(client)
    state = control_states(states)["r0"]
    assert state["lock"]["available"] is False
    assert state["lock"]["holder_client_id"] is None
    assert state["you_hold"] is False
    client.send(request_message("lock_request"))
    refused = state_for(client, "r0", timeout_s=3.0, code="phase_locked")
    assert refused["you_hold"] is False
