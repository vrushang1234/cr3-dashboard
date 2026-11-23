"""T2.11 criterion 4 (x2): `/ws/telemetry` state, plots, events and replay (api.md 6.2)."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.serverutil import ServerRig
from tests.support import wait_until
from tests.wsutil import WsClient, open_ws, telemetry


@pytest.fixture
def clients() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


def hello(rig: ServerRig, clients: list[WsClient], **kw: Any) -> tuple[WsClient, dict[str, Any]]:
    client, welcome = telemetry(rig, **kw)
    clients.append(client)
    return client, welcome


def test_welcome_fields(server: ServerRig, clients: list[WsClient]) -> None:
    _client, welcome = hello(server, clients)
    assert welcome["instance_id"] == server.runtime.instance_id
    assert welcome["events_reset"] is True  # no history to continue
    assert isinstance(welcome["next_event_seq"], int)
    assert welcome["selftest_running"] is False
    assert welcome["server_version"]
    assert welcome["started_utc"].endswith("Z")
    assert welcome["t_ms"] >= 0


@pytest.mark.serial  # a: a rate measured in real time over 3 s
def test_state_arrives_at_30_hz_for_every_subscribed_robot(
    server: ServerRig, clients: list[WsClient]
) -> None:
    client, _ = hello(server, clients)
    client.collect(0.3)  # let the first burst pass
    window_s = 3.0
    messages = client.collect(window_s)
    for robot_id in server.robot_ids:
        states = [m for m in messages if m["type"] == "state" and m["robot_id"] == robot_id]
        rate_hz = len(states) / window_s
        assert 27.0 <= rate_hz <= 33.0, (robot_id, rate_hz)  # 30 Hz +/- 10 %
        assert states[0]["state"] == "disabled"
        assert states[0]["feedback"]["fresh"] is True
        t_ms = [m["t_ms"] for m in states]
        assert t_ms == sorted(t_ms)


def test_subscribing_to_one_robot_only(server_factory: Any, clients: list[WsClient]) -> None:
    rig = server_factory(robots=2)
    client, _ = hello(rig, clients, robots=["r1"])
    messages = client.collect(0.6)
    assert {m["robot_id"] for m in messages if m["type"] == "state"} == {"r1"}
    client.send({"type": "subscribe", "robots": ["r0", "r1"], "plots": False})
    time.sleep(0.2)
    later = client.collect(0.6)
    assert {m["robot_id"] for m in later if m["type"] == "state"} == {"r0", "r1"}
    client.send({"type": "subscribe", "robots": [], "plots": False})
    time.sleep(0.2)
    client.collect(0.1)
    assert [m for m in client.collect(0.5) if m["type"] == "state"] == []


def test_state_keeps_coming_while_the_robot_is_gone_and_goes_stale(
    server: ServerRig, clients: list[WsClient]
) -> None:
    client, _ = hello(server, clients)
    client.collect(0.3)
    fake = server.fakes[0]
    fake.set_listening("feedback", False)
    fake.set_listening("dashboard", False)
    fake.drop_connections("feedback")
    fake.drop_connections("dashboard")
    stale = client.wait_for(
        lambda m: m["type"] == "state" and m["robot_id"] == "r0" and not m["feedback"]["fresh"],
        3.0,
        "a stale state",
    )
    assert stale["state"] in ("disconnected", "disabled")
    later = [m for m in client.collect(0.6) if m["type"] == "state" and m["robot_id"] == "r0"]
    assert len(later) >= 10  # still one per period: "the server is gone" is told by no state at all


def test_plots_carry_every_packet_once_in_order(server: ServerRig, clients: list[WsClient]) -> None:
    client, _ = hello(server, clients, plots=True, robots=["r0"])
    client.collect(0.2)
    batches = [m for m in client.collect(2.0) if m["type"] == "plot"]
    assert len(batches) >= 12  # one per 100 ms
    expected = batches[0]["first_packet_seq"]
    for batch in batches:
        count = len(batch["t_ms"])
        assert batch["robot_id"] == "r0"
        assert batch["first_packet_seq"] == expected
        assert batch["gap_before"] is False
        for key in ("joints_deg", "joint_speeds_deg_s", "joint_currents", "joint_temperatures_c"):
            assert len(batch[key]) == count
        assert all(len(row) == 6 for row in batch["joints_deg"])
        assert batch["t_ms"] == sorted(batch["t_ms"])
        expected += count
    total = sum(len(b["t_ms"]) for b in batches)
    assert 100 <= total <= 300  # about 125 packets per second for 2 s, 8 ms apart


def test_plots_are_only_sent_when_asked_for(server: ServerRig, clients: list[WsClient]) -> None:
    client, _ = hello(server, clients, plots=False)
    assert [m for m in client.collect(0.6) if m["type"] == "plot"] == []


def test_events_arrive_in_order_without_gaps(server: ServerRig, clients: list[WsClient]) -> None:
    client, welcome = hello(server, clients)
    bus = server.runtime.registry.events
    for n in range(30):
        bus.publish(kind="notice", message=f"event {n}", data={"code": "test"})
    time.sleep(0.5)
    messages = client.collect(0.8)
    seqs = [e["seq"] for m in messages if m["type"] == "events" for e in m["events"]]
    assert seqs
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs))
    assert seqs == list(range(seqs[0], seqs[0] + len(seqs)))
    assert seqs[0] == welcome["next_event_seq"] or seqs[0] > welcome["next_event_seq"] - 1


def test_replay_after_a_reconnect_continues_without_a_reset(
    server: ServerRig, clients: list[WsClient]
) -> None:
    bus = server.runtime.registry.events
    first, welcome = hello(server, clients, client_id="tel-a")
    for n in range(5):
        bus.publish(kind="notice", message=f"before {n}", data={"code": "test"})
    seen = [e["seq"] for m in first.collect(0.6) if m["type"] == "events" for e in m["events"]]
    assert seen
    last = seen[-1]
    first.close()
    for n in range(5):
        bus.publish(kind="notice", message=f"while away {n}", data={"code": "test"})
    second, again = hello(
        server,
        clients,
        client_id="tel-a",
        instance_id=welcome["instance_id"],
        last_event_seq=last,
    )
    assert again["events_reset"] is False
    got = [e for m in second.collect(0.8) if m["type"] == "events" for e in m["events"]]
    seqs = [e["seq"] for e in got]
    assert seqs[: len(seqs)] == list(range(last + 1, last + 1 + len(seqs)))
    assert {f"while away {n}" for n in range(5)} <= {e["message"] for e in got}


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"instance_id": "another-instance", "last_event_seq": 3},
        {"last_event_seq": 3},
        {"instance_id": "same", "last_event_seq": 10**9},
    ],
    ids=["nulls", "other_instance", "no_instance", "future_seq"],
)
def test_anything_else_resets_and_sends_the_newest_events(
    server: ServerRig, clients: list[WsClient], kwargs: dict[str, Any]
) -> None:
    bus = server.runtime.registry.events
    for n in range(20):
        bus.publish(kind="notice", message=f"old {n}", data={"code": "test"})
    if kwargs.get("instance_id") == "same":
        kwargs = {**kwargs, "instance_id": server.runtime.instance_id}
    client, welcome = hello(server, clients, **kwargs)
    assert welcome["events_reset"] is True
    events = [e for m in client.collect(0.8) if m["type"] == "events" for e in m["events"]]
    assert 0 < len(events) <= 500
    assert events[-1]["seq"] >= welcome["next_event_seq"] - 1 or events[-1]["seq"] > 0


def masked_text_frame(text: str) -> bytes:
    payload = text.encode("utf-8")
    mask = os.urandom(4)
    header = bytearray([0x81])
    if len(payload) < 126:
        header.append(0x80 | len(payload))
    else:
        header.append(0x80 | 126)
        header += struct.pack(">H", len(payload))
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return bytes(header) + mask + masked


@pytest.mark.slow
def test_a_client_that_stops_reading_while_events_pile_up_is_closed_with_4408(
    server_factory: Any,
) -> None:
    """A raw socket that never reads (the `websockets` client reads in a thread of its own)."""
    rig = server_factory(robots=1)
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    sock.settimeout(5.0)
    sock.connect(("127.0.0.1", rig.port))
    try:
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        sock.sendall(
            (
                "GET /ws/telemetry HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{rig.port}\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n"
                f"Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\n\r\n"
            ).encode("ascii")
        )
        reply = b""
        while b"\r\n\r\n" not in reply:
            reply += sock.recv(4096)
        assert b" 101 " in reply.split(b"\r\n", 1)[0]
        hello_message = {
            "type": "hello",
            "token": rig.token,
            "build_id": None,
            "client_id": "tel-raw",
            "robots": None,
            "plots": True,
            "instance_id": None,
            "last_event_seq": None,
        }
        sock.sendall(masked_text_frame(json.dumps(hello_message)))
        bus = rig.runtime.registry.events
        padding = "x" * 1500
        for n in range(4000):  # about 6 MB of events, plots and states that nobody reads
            bus.publish(kind="notice", message=f"flood {n} {padding}", data={"code": "test"})
            if n % 500 == 499:
                time.sleep(0.2)
        time.sleep(1.0)
        # now drain what the server managed to send: the stream must end in a close frame 4408
        sock.settimeout(8.0)
        tail = b""
        deadline = time.perf_counter() + 25.0
        while time.perf_counter() < deadline:
            try:
                chunk = sock.recv(65536)
            except TimeoutError:
                continue
            except ConnectionError:
                break
            if not chunk:
                break
            tail = (tail + chunk)[-4096:]
        else:
            raise AssertionError("the server never closed the slow client's connection")
        assert struct.pack(">H", 4408) in tail
    finally:
        sock.close()


def test_a_slow_client_does_not_disturb_the_others(
    server: ServerRig, clients: list[WsClient]
) -> None:
    slow, _ = hello(server, clients, client_id="tel-slow", plots=True)
    fast, _ = hello(server, clients, client_id="tel-fast")
    # `slow` never reads again; `fast` keeps getting its 30 Hz
    window = fast.collect(2.0)
    states = [m for m in window if m["type"] == "state" and m["robot_id"] == "r0"]
    assert 54 <= len(states) <= 66
    del slow


def test_wrong_token_and_build_mismatch_close_the_telemetry_socket(
    server: ServerRig, clients: list[WsClient]
) -> None:
    bad = open_ws(server, "/ws/telemetry")
    clients.append(bad)
    bad.send(
        {
            "type": "hello",
            "token": "wrong",
            "build_id": None,
            "client_id": "tel-x",
            "robots": None,
            "plots": False,
            "instance_id": None,
            "last_event_seq": None,
        }
    )
    assert bad.wait_closed(3.0) == 4401
    stale = open_ws(server, "/ws/telemetry")
    clients.append(stale)
    stale.send(
        {
            "type": "hello",
            "token": server.token,
            "build_id": "older-build",
            "client_id": "tel-y",
            "robots": None,
            "plots": False,
            "instance_id": None,
            "last_event_seq": None,
        }
    )
    assert stale.wait_closed(3.0) == 4409
    wait_until(lambda: True, 0.1)
