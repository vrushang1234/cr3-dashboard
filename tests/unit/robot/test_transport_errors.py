"""Connect failures map to ConnectFailed.reason without touching the network."""

import socket
from collections.abc import Callable
from typing import Any

import pytest

from backend.robot.errors import ConnectFailed, TransportError
from backend.robot.transport import PacketStream, TextChannel

CASES = [
    (ConnectionRefusedError(111, "refused"), "refused"),
    (TimeoutError("timed out"), "timeout"),
    (OSError(113, "no route to host"), "unreachable"),
    (socket.gaierror(-2, "name not known"), "unreachable"),
    (OSError(101, "network unreachable"), "unreachable"),
]

BUILDERS: list[Callable[[], Any]] = [
    lambda: TextChannel("192.0.2.1", 29999),
    lambda: PacketStream("192.0.2.1", 30004),
]


@pytest.mark.parametrize(("exc", "reason"), CASES)
@pytest.mark.parametrize("build", BUILDERS)
def test_connect_failure_reasons(
    monkeypatch: pytest.MonkeyPatch, exc: OSError, reason: str, build: Callable[[], Any]
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> socket.socket:
        raise exc

    monkeypatch.setattr(socket, "create_connection", refuse)
    target = build()
    with pytest.raises(ConnectFailed) as info:
        target.connect()
    error = info.value
    assert error.reason == reason
    assert error.host == "192.0.2.1"
    assert error.port in (29999, 30004)
    assert isinstance(error, TransportError)
    assert str(error).isascii()
    assert str(error)
    assert error.__cause__ is exc
    assert target.is_connected is False
