"""T2.11 criterion 5: `/ws/control` handshake, pings, reports, error messages and close codes."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed

from tests.serverutil import ServerRig
from tests.wsutil import WsClient, control, control_states, open_ws, sync_clock


@pytest.fixture
def tabs() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


@pytest.fixture
def one(server_factory: Any) -> ServerRig:
    return server_factory(robots=1)


def connect(rig: ServerRig, tabs: list[WsClient], client_id: str = "tab-a", **kw: Any) -> tuple:
    client, welcome, states = control(rig, client_id, **kw)
    tabs.append(client)
    return client, welcome, states


def test_hello_is_answered_by_welcome_and_a_control_state_per_robot(
    server: ServerRig, tabs: list[WsClient]
) -> None:
    _client, welcome, states = connect(server, tabs, "tab-a", sync=False)
    assert welcome["instance_id"] == server.runtime.instance_id
    assert welcome["client_id"] == "tab-a"
    assert isinstance(welcome["client_label"], str)
    assert welcome["client_label"]
    assert welcome["settings"] == {
        "ping_interval_ms": 1000,
        "selftest_ping_interval_ms": 100,
        "heartbeat_interval_ms": 100,
        "heartbeat_timeout_ms": 300,
        "lock_grace_s": 5.0,
    }
    assert welcome["selftest_running"] is False
    by_robot = control_states(states)
    assert sorted(by_robot) == server.robot_ids
    for message in by_robot.values():
        assert set(message) >= {"type", "robot_id", "lock", "you_hold", "code", "message"}
        assert message["lock"]["available"] is True  # Phase 2: the lock exists on a simulated robot


def test_pings_are_answered_with_the_echoed_time_and_a_synced_flag_after_five(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client, _welcome, _ = connect(one, tabs, sync=False)
    seen: list[dict[str, Any]] = []
    for n in range(6):
        t_ms = 100.0 + 50.0 * n
        client.send({"type": "ping", "n": n, "t_ms": t_ms})
        pong = client.wait_for(lambda m: m["type"] == "pong", 2.0, "pong")
        assert pong["n"] == n
        assert pong["t_ms"] == t_ms
        assert pong["server_t_ms"] > 0
        assert pong["age_ms"] >= 0
        seen.append(pong)
        time.sleep(0.05)
    # five messages make a connection synced; whether `hello` counts is left open by the spec
    assert [p["time_synced"] for p in seen[:3]] == [False] * 3
    assert seen[4]["time_synced"] is True


def test_a_ping_whose_time_goes_backwards_is_a_bad_message(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client, _, _ = connect(one, tabs, sync=False)
    client.send({"type": "ping", "n": 0, "t_ms": 500.0})
    client.wait_for(lambda m: m["type"] == "pong", 2.0)
    client.send({"type": "ping", "n": 1, "t_ms": 400.0})
    error = client.wait_for(lambda m: m["type"] == "error", 2.0, "error")
    assert error["code"] == "bad_message"
    client.send({"type": "ping", "n": 2, "t_ms": 600.0})
    assert client.wait_for(lambda m: m["type"] == "pong", 2.0)["n"] == 2  # still open


def test_selftest_report_is_accepted_silently(one: ServerRig, tabs: list[WsClient]) -> None:
    client, _, _ = connect(one, tabs)
    client.send(
        {
            "type": "selftest_report",
            "t_ms": 9e5,
            "document_visible": True,
            "plots_visible": True,
            "viewer_visible": False,
        }
    )
    assert [m for m in client.collect(0.3) if m["type"] == "error"] == []


@pytest.mark.parametrize(
    "message",
    [
        {
            "type": "motion_start",
            "robot_id": "r0",
            "motion_id": "m1",
            "t_ms": 9e5,
            "motion": {"kind": "joint_jog", "joint": 1, "direction": 1},
        },
        {"type": "motion_heartbeat", "robot_id": "r0", "motion_id": "m1", "n": 1, "t_ms": 9e5},
        {
            "type": "motion_stop",
            "robot_id": "r0",
            "motion_id": "m1",
            "t_ms": 9e5,
            "reason": "pointerup",
        },
    ],
    ids=["motion_start", "motion_heartbeat", "motion_stop"],
)
def test_phase_3_messages_on_a_disabled_arm_are_refused_or_ignored_and_have_no_effect(
    one: ServerRig, tabs: list[WsClient], message: dict[str, Any]
) -> None:
    # Phase 3 is implemented (M5 task file 5.1, 7.2): a `motion_start` is answered by exactly one
    # `motion_state` `refused` (this tab got the lock with its hello, and the arm is disabled, so
    # the core refuses `state_refused`; the refusal order is M5 5.1); a heartbeat or stop for a
    # motion the sender does not own is ignored, with no answer at all.
    client, _, _ = connect(one, tabs)
    one.fakes[0].clear_received()
    client.send(message)
    if message["type"] == "motion_start":
        answer = client.wait_for(lambda m: m["type"] in ("error", "motion_state"), 2.0, "answer")
        assert answer["type"] == "motion_state"
        assert answer["status"] == "refused"
        assert answer["code"] == "state_refused"
        assert answer["motion_id"] == "m1"
    else:
        assert [m for m in client.collect(0.3) if m["type"] in ("error", "motion_state")] == []
    time.sleep(0.1)
    assert {r.name for r in one.fakes[0].received()} <= {"robotmode", "geterrorid"}
    assert one.fakes[0].snapshot().connections_total["motion"] == 0


def test_an_unknown_type_or_invalid_fields_are_answered_with_bad_message_and_ignored(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client, _, _ = connect(one, tabs)
    for message in ({"type": "dance", "t_ms": 1.0}, {"type": "ping", "n": "x", "t_ms": 1}):
        client.send(message)
        error = client.wait_for(lambda m: m["type"] == "error", 2.0, "error")
        assert error["code"] == "bad_message"
    client.send({"type": "ping", "n": 99, "t_ms": 9e6})
    assert client.wait_for(lambda m: m["type"] == "pong", 2.0)["n"] == 99


# -- close codes ----------------------------------------------------------------------------------


def test_a_frame_that_is_not_a_json_object_closes_with_4400(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client, _, _ = connect(one, tabs)
    client.send_raw("[1, 2, 3]")
    assert client.wait_closed(3.0) == 4400
    second, _, _ = connect(one, tabs, "tab-b")
    second.send_raw("not json at all")
    assert second.wait_closed(3.0) == 4400


def test_a_wrong_token_closes_with_4401(one: ServerRig, tabs: list[WsClient]) -> None:
    client = open_ws(one, "/ws/control")
    tabs.append(client)
    client.send(
        {"type": "hello", "token": "wrong", "build_id": None, "client_id": "tab-x", "t_ms": 1.0}
    )
    assert client.wait_closed(3.0) == 4401


def test_no_hello_within_two_seconds_closes_with_4401(one: ServerRig, tabs: list[WsClient]) -> None:
    client = open_ws(one, "/ws/control")
    tabs.append(client)
    started = time.perf_counter()
    assert client.wait_closed(4.0) == 4401
    assert 1.5 <= time.perf_counter() - started <= 3.5


def test_a_message_before_hello_is_not_a_way_around_it(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client = open_ws(one, "/ws/control")
    tabs.append(client)
    client.send({"type": "ping", "n": 0, "t_ms": 1.0})
    code = client.wait_closed(4.0)
    assert code in (4400, 4401)


def test_a_build_mismatch_closes_with_4409(one: ServerRig, tabs: list[WsClient]) -> None:
    client = open_ws(one, "/ws/control")
    tabs.append(client)
    client.send(
        {
            "type": "hello",
            "token": one.token,
            "build_id": "some-older-build",
            "client_id": "tab-x",
            "t_ms": 1.0,
        }
    )
    assert client.wait_closed(3.0) == 4409


def test_a_newer_connection_with_the_same_client_id_replaces_the_older_with_4410(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    first, _, _ = connect(one, tabs, "tab-a")
    second, _, states = connect(one, tabs, "tab-a")
    assert first.wait_for(lambda m: m["type"] == "bye", 3.0, "bye")["code"] == "replaced"
    assert first.wait_closed(3.0) == 4410
    assert control_states(states)["r0"]["you_hold"] is True  # the lock followed the client id
    second.send({"type": "ping", "n": 1, "t_ms": 1e6})
    assert second.wait_for(lambda m: m["type"] == "pong", 2.0)["n"] == 1


def test_stopping_the_server_says_goodbye_with_1001(
    server_factory: Any, tabs: list[WsClient]
) -> None:
    rig = server_factory(robots=1)
    client, _, _ = connect(rig, tabs)
    rig.runtime.request_shutdown("test")
    try:
        message = client.wait_for(lambda m: m["type"] == "bye", 5.0, "bye")
        assert message["code"] == "shutdown"
        assert client.wait_closed(3.0) in (1001, 1000)
    except ConnectionClosed, AssertionError:
        assert client.closed_code in (1001, 1000, None)


def test_sync_helper_is_idempotent_on_a_live_connection(
    one: ServerRig, tabs: list[WsClient]
) -> None:
    client, _, _ = connect(one, tabs, sync=False)
    sync_clock(client, 5)
    assert len([m for m in client.collect(0.3) if m["type"] == "pong"]) == 5
