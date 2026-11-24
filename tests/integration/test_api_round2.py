"""Ruling 191 (a), (c) and (d) and ruling 192 (T7.19e), on a real server on fake robots: what R3's
second round found in the web layer.

(a) A `GET` of a static file, and of `/`, that declares a body over 64 KiB is served whole, the body
sent or not sent, with no line at ERROR in the server's log; a route of `/api/` still refuses the
long body `too_large` (`api.md` 1: a body no route reads is not judged).

(c) A WebSocket frame of 65,537 to 131,072 bytes closes 4400 with `bye` (the application judges
it), one of 131,073 bytes or more closes 1009 (the web server's `ws_max_size`), before the hello and
after it, on both sockets.

(d) A client that drops its connection while its body is read gives one line at INFO and none at
ERROR; another unexpected error is still logged at ERROR.
"""

from __future__ import annotations

import contextlib
import json
import logging
import socket
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed

from backend.api.middleware import MAX_BODY_BYTES, WS_MAX_FRAME_BYTES
from tests.apiwalkutil import (
    ProcessAsRig,
    body_of_size,
    error_code,
    errors_in,
    parse_response,
    server_log,
    stub_ui_build,
)
from tests.conftest import ServerFactory
from tests.heldbody import HeldRequest, RawResponse
from tests.integration.test_api_walk import walk_server
from tests.serverutil import ServerRig, request
from tests.soakutil import ServerProcess
from tests.support import wait_until
from tests.wsutil import WsClient, control, open_ws, telemetry

KIB = 1024
MIB = KIB * KIB


# -- (a) a static file's request is not judged ---------------------------------------------------


def get_with_declared_body(rig: ServerRig, target: str, declared: int, sent: int) -> RawResponse:
    """`GET target` that declares `declared` bytes of body and sends `sent` of them, read to the
    end of the connection (`Connection: close`)."""
    head = (
        f"GET {target} HTTP/1.1\r\nHost: {rig.host_header}\r\nConnection: close\r\n"
        f"Content-Length: {declared}\r\n\r\n"
    ).encode("ascii")
    chunks: list[bytes] = []
    with socket.create_connection(("127.0.0.1", rig.port), timeout=10.0) as sock:
        sock.sendall(head)
        with contextlib.suppress(
            OSError
        ):  # the server may answer and close before the body is all sent
            sock.sendall(b"x" * sent)
        while True:
            try:
                chunk = sock.recv(65536)
            except TimeoutError, ConnectionResetError:
                break
            if not chunk:
                break
            chunks.append(chunk)
    return parse_response(b"".join(chunks))


@pytest.mark.parametrize(
    ("target", "expected"),
    [("/", b"cr3-token"), ("/assets/app-1234.js", b"// stub\n")],
)
@pytest.mark.parametrize(
    ("declared", "sent"),
    [
        (MAX_BODY_BYTES + 1, 0),
        (70_000, 0),
        (70_000, 70_000),
        (MAX_BODY_BYTES + 1, MAX_BODY_BYTES + 1),
        (10 * MIB, 0),
    ],
    ids=["65537-not-sent", "70000-not-sent", "70000-sent", "65537-sent", "10MiB-not-sent"],
)
def test_a_get_of_a_static_file_with_a_long_declared_body_is_served_whole_and_logs_no_error(
    server_factory: ServerFactory,
    tmp_path: Path,
    target: str,
    expected: bytes,
    declared: int,
    sent: int,
) -> None:
    """The log is read at the end of each exchange, the connection having been closed by the server.

    Proven by breaking the product: the counting `receive` put back on static requests (B228) cuts
    the request short, and writes the traceback to the log.
    """
    rig = walk_server(server_factory, tmp_path)
    with server_log() as records:
        answer = get_with_declared_body(rig, target, declared, sent)
        # the connection is closed by the server once the application is done with the request
        control_answer = request(rig, "GET", "/health")
    assert control_answer.status_code == 200
    assert answer.status == 200, answer.text
    assert expected in answer.body, answer.text[:200]
    assert errors_in(records) == []


def test_an_api_route_still_refuses_a_long_body_too_large(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """The control case of (a): the same body on `/api/` is judged, by the route that reads it."""
    rig = walk_server(server_factory, tmp_path)
    response = request(
        rig,
        "POST",
        "/robots/r0/alarms/refresh",
        client_id="tab-long",
        content=body_of_size(MAX_BODY_BYTES + 1),
    )
    assert response.status_code == 422, response.text
    assert "too_large" in response.text, response.text
    assert error_code(response) == "invalid_request"


# -- (c) the frame, before the hello and after it ------------------------------------------------


def frame_of(size: int, kind: str) -> bytes:
    """A text frame of exactly `size` bytes: valid JSON of the kind that the socket expects."""
    document = json.dumps({"type": "ping", "n": 1, "t_ms": 1_000_000.0})
    if kind == "subscribe":
        document = json.dumps({"type": "subscribe", "robots": ["r0"], "plots": False})
    return body_of_size(size, document)


def send_and_read_close(client: WsClient, frame: bytes) -> tuple[int | None, list[str]]:
    """Send one frame and read to the server's close: the close code and the `bye` codes seen."""
    with contextlib.suppress(ConnectionClosed, OSError):  # closed while the frame goes out
        client.send_raw(frame.decode("ascii"))
    byes: list[str] = []
    codes: list[int | None] = []
    end = time.perf_counter() + 8.0
    while time.perf_counter() < end:
        try:
            message = client.recv(max(0.01, end - time.perf_counter()))
        except TimeoutError:
            continue
        except ConnectionClosed:
            codes.append(client.closed_code)
            break
        except OSError:
            codes.append(None)
            break
        if message.get("type") == "bye":
            byes.append(str(message.get("code")))
    else:
        raise AssertionError("the server did not close the connection")
    return codes[0], byes


@pytest.fixture(scope="module")
def process_rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[ProcessAsRig]:
    """The server as `scripts/start` runs it (`python -m backend.api --sim`): the web server's
    `ws_max_size` is set where the product configures it, which an in-process rig does not use."""
    work = tmp_path_factory.mktemp("frames")
    server = ServerProcess(work / "run", ui_dir=stub_ui_build(work / "ui"), robots=("cr3",))
    server.start()
    try:
        yield ProcessAsRig(server.port, server.token)
    finally:
        server.stop()


FRAMES = [
    (MAX_BODY_BYTES + 1, 4400),
    (WS_MAX_FRAME_BYTES, 4400),
    (WS_MAX_FRAME_BYTES + 1, 1009),
    (16 * MIB, 1009),
]


@pytest.mark.parametrize("after_hello", [False, True], ids=["before-hello", "after-hello"])
@pytest.mark.parametrize("socket_path", ["/ws/telemetry", "/ws/control"])
@pytest.mark.parametrize(("size", "code"), FRAMES, ids=[str(s) for s, _ in FRAMES])
def test_a_frame_longer_than_64_kib_closes_4400_up_to_128_kib_and_1009_beyond(
    process_rig: ProcessAsRig, socket_path: str, after_hello: bool, size: int, code: int
) -> None:
    """On the server as a process, the way `scripts/start` runs it.

    Proven by breaking the product: `ws_max_size` not passed to the web server (B231) leaves a
    frame of 131,073 bytes or 16 MiB to the application, which closes 4400, not 1009.
    """
    rig: Any = process_rig

    def attempt() -> tuple[int | None, list[str]]:
        if not after_hello:
            client = open_ws(rig, socket_path)
        elif socket_path == "/ws/telemetry":
            client, _welcome = telemetry(rig)
        else:
            client, _welcome, _states = control(rig)
        try:
            return send_and_read_close(client, frame_of(size, "ping"))
        finally:
            client.close()

    # A server that closes while 16 MiB of the frame are still arriving may reset the connection
    # before the client has read the close frame (no code is then seen: not a close code at all,
    # and never 4400 or a `bye`). Such an attempt is made again, and 1009 must be seen.
    attempts = 8 if size > 1_000_000 else 1
    for _ in range(attempts):
        got, byes = attempt()
        if got == code:
            break
        assert got is None, (size, got, byes)
        assert attempts > 1, "a close that was not seen is excused for the 16 MiB frame only"
        assert byes == [], byes
    else:
        raise AssertionError(f"no close {code} in {attempts} attempts")
    if code == 4400:
        assert byes == ["bad_message"], byes
    else:
        assert byes == [], "a frame the web server refuses is closed before the application"


# -- (d) a body that is dropped, and another error ------------------------------------------------

DROPPED = "client disconnected while its request body was read"


def test_a_connection_dropped_while_its_body_is_read_gives_one_info_line_and_no_error(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """The route has passed its checks and waits for the body (`100 Continue`); the client closes.

    Proven by breaking the product: `ClientDisconnect` no longer caught by the middleware
    leaves a line at ERROR with a traceback (B232).
    """
    rig = walk_server(server_factory, tmp_path)
    with server_log() as records:
        for n in range(3):
            held = HeldRequest(rig, "POST", "/robots/r0/alarms/refresh", f"tab-drop-{n}", b"{}")
            try:
                assert held.wait_continue()
            finally:
                held.close()
        wait_until(
            lambda: len([r for r in records if DROPPED in r.getMessage()]) >= 3,
            5.0,
            "three INFO lines for three dropped bodies",
        )
        # the server is still serving, and answered after the drops
        assert request(rig, "GET", "/health").status_code == 200
    dropped = [r for r in records if DROPPED in r.getMessage()]
    assert len(dropped) == 3, [r.getMessage() for r in dropped]
    assert {r.levelno for r in dropped} == {logging.INFO}
    assert all(r.exc_info is None for r in dropped)
    assert all("POST" in r.getMessage() and "/alarms/refresh" in r.getMessage() for r in dropped)
    assert errors_in(records) == []


def test_another_unexpected_error_is_still_logged_at_error(
    server_factory: ServerFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = walk_server(server_factory, tmp_path)
    registry: Any = rig.runtime.registry

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("a defect that is not a dropped client")

    monkeypatch.setattr(type(registry), "snapshot", boom)
    with server_log() as records:
        response = request(rig, "GET", "/robots/r0/state")
    assert response.status_code == 500, response.text
    errors = errors_in(records)
    assert any("unexpected error while serving GET" in line for line in errors), errors
    assert not [r for r in records if DROPPED in r.getMessage()]
