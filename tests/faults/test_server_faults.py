"""A fake robot that dies and returns while clients are connected (M2 section 10)."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, control, telemetry


@pytest.fixture
def clients() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


def state_messages(messages: list[dict[str, Any]], robot_id: str = "r0") -> list[dict[str, Any]]:
    return [m for m in messages if m["type"] == "state" and m["robot_id"] == robot_id]


def kill(rig: ServerRig, index: int = 0) -> None:
    fake = rig.fakes[index]
    fake.set_listening("dashboard", False)
    fake.set_listening("feedback", False)
    fake.drop_connections("dashboard")
    fake.drop_connections("feedback")


def revive(rig: ServerRig, index: int = 0) -> None:
    rig.fakes[index].set_listening("dashboard", True)
    rig.fakes[index].set_listening("feedback", True)


def test_state_never_stops_fresh_goes_false_quickly_and_everything_recovers(
    server: ServerRig, clients: list[WsClient]
) -> None:
    client, _ = telemetry(server, plots=True)
    clients.append(client)
    control_client, _welcome, _states = control(server, "tab-a")
    clients.append(control_client)
    client.collect(0.5)
    killed_at = time.perf_counter()
    kill(server)
    fresh_false_at: float | None = None
    last_state_at = killed_at
    max_gap_s = 0.0
    link_events: list[dict[str, Any]] = []
    deadline = killed_at + 2.5
    while time.perf_counter() < deadline:
        try:
            message = client.recv(0.3)
        except TimeoutError:
            continue
        now = time.perf_counter()
        if message["type"] == "events":
            link_events += [e for e in message["events"] if e["kind"] in ("link", "state")]
        if message["type"] == "state" and message["robot_id"] == "r0":
            max_gap_s = max(max_gap_s, now - last_state_at)
            last_state_at = now
            if fresh_false_at is None and not message["feedback"]["fresh"]:
                fresh_false_at = now
    assert fresh_false_at is not None, "fresh never went false"
    assert fresh_false_at - killed_at <= 0.15 + 0.25  # within 150 ms of the last packet
    assert max_gap_s < 0.25  # a state message for every period, dead robot or not
    messages = [m["message"] for m in link_events]
    assert any("dashboard" in text.lower() or "feedback" in text.lower() for text in messages)
    reasons = [e["data"].get("reason") for e in link_events if e["kind"] == "link"]
    assert any(reason in ("refused", "closed", "lost", "timeout") for reason in reasons if reason)
    # the other robot of a two-robot server is not affected
    if len(server.fakes) == 2:
        other = state_messages(client.collect(0.5), "r1")
        assert other
        assert all(m["feedback"]["fresh"] for m in other)
    revive(server)
    wait_until(
        lambda: request(server, "GET", "/robots/r0/state").json()["state"] == "disabled",
        20.0,
        "recovery without a restart",
    )
    later = state_messages(client.collect(0.8))
    assert later
    assert later[-1]["feedback"]["fresh"] is True
    batches = [m for m in client.collect(0.5) if m["type"] == "plot"]
    assert batches  # plots resume


def test_the_reason_is_named_in_the_state_message_while_down(
    server_factory: Any, clients: list[WsClient]
) -> None:
    rig = server_factory(robots=1)
    client, _ = telemetry(rig)
    clients.append(client)
    kill(rig)
    down = client.wait_for(
        lambda m: m["type"] == "state" and m["robot_id"] == "r0" and m["state"] == "disconnected",
        5.0,
        "disconnected",
    )
    assert down["reason"]
    assert down["message"]
    assert down["message"].isascii()
    revive(rig)
    up = client.wait_for(
        lambda m: m["type"] == "state" and m["robot_id"] == "r0" and m["state"] == "disabled",
        20.0,
        "back up",
    )
    assert up["reason"] is None


def test_the_robot_returning_does_not_disturb_the_control_connection_or_the_lock(
    server_factory: Any, clients: list[WsClient]
) -> None:
    rig = server_factory(robots=1)
    tab, _welcome, states = control(rig, "tab-a")
    clients.append(tab)
    assert [m for m in states if m["type"] == "control_state"][-1]["lock"][
        "holder_client_id"
    ] == "tab-a"
    kill(rig)
    time.sleep(0.8)
    revive(rig)
    wait_until(lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "disabled", 20.0)
    tab.send({"type": "ping", "n": 77, "t_ms": 1e7})
    assert tab.wait_for(lambda m: m["type"] == "pong", 3.0)["n"] == 77  # the socket survived
    # "the links drop and return: the lock is unchanged" (session.md 5)
    assert request(rig, "GET", "/robots/r0/state").status_code == 200
    refused = request(rig, "POST", "/robots/r0/disable", client_id="tab-b")
    assert refused.json()["error"]["details"]["holder_client_id"] is None  # ruling 5


def test_stop_still_answers_while_the_robot_is_down(
    server_factory: Any, clients: list[WsClient]
) -> None:
    rig = server_factory(robots=1)
    kill(rig)
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "disconnected", 5.0
    )
    response = request(rig, "POST", "/stop", json={})
    assert response.status_code == 200
    assert response.json()["robots"][0]["latched"] is True
    del clients


def test_rest_calls_do_not_block_while_a_robot_is_down(server_factory: Any) -> None:
    rig = server_factory(robots=1)
    kill(rig)
    for _ in range(5):
        started = time.perf_counter()
        assert request(rig, "GET", "/robots/r0/state").status_code == 200
        assert time.perf_counter() - started < 0.5
        assert request(rig, "POST", "/robots/r0/alarms/refresh").status_code in (202, 409)
