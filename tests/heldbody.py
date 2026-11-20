"""An HTTP request whose body is held back, on a raw socket to the real server (ruling 129(c)).

The request is sent with `Expect: 100-continue` and its `Content-Length`, without the body. The
server (uvicorn) answers `HTTP/1.1 100 Continue` exactly when the application first asks for the
body, so the interim response is a black-box sign that the route has passed every check it makes
before the body (robot, control lock, phase lock, ...) and is now waiting for the body. A route
that answers without asking for the body sends its final response instead, and a route that is
refused before the body (`403 phase_locked`, for example) never sends `100 Continue`. The body is
then sent when the test chooses, and the final response read (the request says
`Connection: close`, so the response ends with the connection).

Built as `tests/integration/test_take_over_drag.py` sends Stop with its body held back.
"""

from __future__ import annotations

import json
import socket
import time
from dataclasses import dataclass
from typing import Any

from tests.serverutil import BASE, ServerRig

CONTINUE = b"HTTP/1.1 100 Continue\r\n\r\n"


@dataclass(frozen=True)
class RawResponse:
    status: int
    headers: dict[str, str]
    body: bytes

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    @property
    def error(self) -> dict[str, Any]:
        error: dict[str, Any] = self.json()["error"]
        return error


class HeldRequest:
    """One request whose body the test sends when it chooses; close it (or use `with`)."""

    def __init__(
        self,
        rig: ServerRig,
        method: str,
        path: str,
        client_id: str,
        body: bytes | str | Any = b"",
        *,
        expect_continue: bool = True,
        api: bool = True,
    ) -> None:
        if isinstance(body, str):
            body = body.encode("utf-8")
        elif not isinstance(body, bytes):
            body = json.dumps(body).encode("utf-8")
        self.body: bytes = body
        self.continued = False
        self._buffer = bytearray()
        head = [
            f"{method} {BASE if api else ''}{path} HTTP/1.1",
            f"Host: {rig.host_header}",
            f"X-CR3-Token: {rig.token}",
            f"X-CR3-Client: {client_id}",
            "Content-Type: application/json",
            f"Content-Length: {len(body)}",
            "Connection: close",
        ]
        if expect_continue:
            head.append("Expect: 100-continue")
        self.sock = socket.create_connection(("127.0.0.1", rig.port), timeout=10.0)
        self.sock.sendall(("\r\n".join(head) + "\r\n\r\n").encode("ascii"))

    def __enter__(self) -> HeldRequest:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.sock.close()

    def _read_some(self, deadline: float) -> bool:
        remaining = deadline - time.perf_counter()
        if remaining <= 0.0:
            return False
        self.sock.settimeout(remaining)
        try:
            chunk = self.sock.recv(65536)
        except TimeoutError:
            return False
        if not chunk:
            return False
        self._buffer += chunk
        return True

    def wait_continue(self, timeout_s: float = 5.0) -> bool:
        """True once the server has sent `100 Continue` (the route is waiting for the body);
        False if it sent a final response instead (or nothing within `timeout_s`)."""
        deadline = time.perf_counter() + timeout_s
        while True:
            if self._buffer.startswith(CONTINUE):
                del self._buffer[: len(CONTINUE)]
                self.continued = True
                return True
            if len(self._buffer) >= len(CONTINUE) or (
                self._buffer and not CONTINUE.startswith(bytes(self._buffer))
            ):
                return False  # something other than the interim response
            if not self._read_some(deadline):
                return False

    def send_body(self) -> None:
        self.sock.sendall(self.body)

    def send_part(self, size: int) -> None:
        """Send only the first `size` bytes of the body."""
        self.sock.sendall(self.body[:size])

    def send_rest(self, size: int) -> None:
        self.sock.sendall(self.body[size:])

    def response(self, timeout_s: float = 10.0) -> RawResponse:
        """The final response (read to the end of the connection)."""
        deadline = time.perf_counter() + timeout_s
        while self._read_some(deadline):
            pass
        data = bytes(self._buffer)
        if data.startswith(CONTINUE):
            data = data[len(CONTINUE) :]
        head, sep, body = data.partition(b"\r\n\r\n")
        assert sep, f"no complete response within {timeout_s} s: {data[:200]!r}"
        lines = head.decode("latin-1").split("\r\n")
        status = int(lines[0].split(" ")[1])
        headers = {}
        for line in lines[1:]:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()
        return RawResponse(status, headers, body)

    def answered_before_the_body(self, timeout_s: float = 5.0) -> RawResponse:
        """The server's final response to a request whose body was never sent, with no
        `100 Continue` before it: the route answered without reading the body."""
        assert not self.wait_continue(timeout_s), "the route asked for the body (100 Continue)"
        return self.response(timeout_s)
