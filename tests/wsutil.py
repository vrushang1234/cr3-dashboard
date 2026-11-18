"""A small synchronous WebSocket client for the server's two sockets (real server, `websockets`)."""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Callable
from typing import Any

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from tests.serverutil import ServerRig


class WsClient:
    """One connection: `send`, `recv` with a deadline, and helpers that wait for a message."""

    def __init__(self, ws: ClientConnection, rig: ServerRig, client_id: str) -> None:
        self.ws = ws
        self.rig = rig
        self.client_id = client_id
        self.backlog: list[dict[str, Any]] = []
        self.closed_code: int | None = None
        self._pings = 0

    # -- sending --------------------------------------------------------------------------------

    def send(self, message: dict[str, Any]) -> None:
        self.ws.send(json.dumps(message))

    def send_raw(self, data: str | bytes) -> None:
        self.ws.send(data)

    # -- receiving ------------------------------------------------------------------------------

    def recv(self, timeout_s: float = 3.0) -> dict[str, Any]:
        """The next message; raises `TimeoutError`, or `ConnectionClosed` once closed."""
        if self.backlog:
            return self.backlog.pop(0)
        try:
            raw = self.ws.recv(timeout=timeout_s)
        except ConnectionClosed as exc:
            self.closed_code = exc.rcvd.code if exc.rcvd is not None else None
            raise
        message: dict[str, Any] = json.loads(raw)
        return message

    def wait_for(
        self,
        predicate: Callable[[dict[str, Any]], bool],
        timeout_s: float = 3.0,
        what: str = "message",
        *,
        keepalive: bool = False,
    ) -> dict[str, Any]:
        """The first message for which `predicate` holds; others are discarded.

        With `keepalive` a ping is sent every 0.5 s, so the server does not close a silent tab.
        """
        deadline = time.perf_counter() + timeout_s
        next_ping = 0.0
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                raise AssertionError(f"timed out waiting for {what}")
            if keepalive and time.perf_counter() >= next_ping:
                self._pings += 1
                self.send(
                    {"type": "ping", "n": 1000 + self._pings, "t_ms": time.perf_counter() * 1000.0}
                )
                next_ping = time.perf_counter() + 0.5
            try:
                message = self.recv(min(remaining, 0.25) if keepalive else remaining)
            except TimeoutError:
                continue
            if predicate(message):
                return message

    def collect(self, seconds: float) -> list[dict[str, Any]]:
        """Every message that arrives in `seconds`."""
        out: list[dict[str, Any]] = []
        deadline = time.perf_counter() + seconds
        while True:
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return out
            try:
                out.append(self.recv(remaining))
            except TimeoutError:
                return out

    def wait_closed(self, timeout_s: float = 3.0) -> int | None:
        """Read until the server closes the connection; returns the close code."""
        deadline = time.perf_counter() + timeout_s
        while time.perf_counter() < deadline:
            try:
                self.recv(max(0.01, deadline - time.perf_counter()))
            except TimeoutError:
                continue
            except ConnectionClosed:
                return self.closed_code
        raise AssertionError("the server did not close the connection")

    def close(self) -> None:
        with contextlib.suppress(OSError):
            self.ws.close()


def open_ws(
    rig: ServerRig,
    path: str,
    *,
    origin: str | None = None,
    headers: dict[str, str] | None = None,
    client_id: str = "tab-test",
) -> WsClient:
    """Open a connection without sending `hello`."""
    ws = connect(
        f"{rig.ws_base}{path}",
        origin=origin,
        additional_headers=headers,
        open_timeout=5.0,
        close_timeout=2.0,
        max_size=None,
        legacy=True,
    )
    return WsClient(ws, rig, client_id)


def telemetry(
    rig: ServerRig,
    *,
    client_id: str = "tel-1",
    robots: list[str] | None = None,
    plots: bool = False,
    instance_id: str | None = None,
    last_event_seq: int | None = None,
    token: str | None = None,
    build_id: str | None = None,
) -> tuple[WsClient, dict[str, Any]]:
    """Connect to `/ws/telemetry`, say `hello`, and return the client and the `welcome`."""
    client = open_ws(rig, "/ws/telemetry", client_id=client_id)
    client.send(
        {
            "type": "hello",
            "token": rig.token if token is None else token,
            "build_id": build_id,
            "client_id": client_id,
            "robots": robots,
            "plots": plots,
            "instance_id": instance_id,
            "last_event_seq": last_event_seq,
        }
    )
    welcome = client.wait_for(lambda m: m["type"] == "welcome", 3.0, "welcome")
    return client, welcome


def control(
    rig: ServerRig,
    client_id: str = "tab-a",
    *,
    token: str | None = None,
    build_id: str | None = None,
    settle_s: float = 0.3,
    sync: bool = True,
) -> tuple[WsClient, dict[str, Any], list[dict[str, Any]]]:
    """Connect to `/ws/control`, say `hello`; returns the client, `welcome` and the first states."""
    client = open_ws(rig, "/ws/control", client_id=client_id)
    client.send(
        {
            "type": "hello",
            "token": rig.token if token is None else token,
            "build_id": build_id,
            "client_id": client_id,
            "t_ms": 1.0,
        }
    )
    welcome = client.wait_for(lambda m: m["type"] == "welcome", 3.0, "welcome")
    if sync:
        sync_clock(client)
    states = client.collect(settle_s)
    return client, welcome, states


def sync_clock(client: WsClient, pings: int = 5) -> None:
    """The five pings of the time sync (session.md 4); a connection is synced after them."""
    for n in range(pings):
        client.send({"type": "ping", "n": n, "t_ms": 100.0 + 50.0 * n})
        time.sleep(0.05)


def control_states(messages: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The last `control_state` per robot among `messages`."""
    out: dict[str, dict[str, Any]] = {}
    for message in messages:
        if message.get("type") == "control_state":
            out[message["robot_id"]] = message
    return out
