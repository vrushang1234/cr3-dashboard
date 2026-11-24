"""Stop is never refused by the corrections of rulings 187 and 189 (T7.19c; the safety-relevant
part): `POST /stop` takes no body and reads none, so nothing about its body, its client header or
the state of the server can refuse or delay it. The software Stop is not the safety device (the
physical E-stop is); it is the thing these rules must not make less reachable.

Each case is judged the same way: the answer is `200`, every robot of the server is reported
`latched`, the robots' state says so (`control.stop.latched`), and the answer arrives while the
request's body is still missing (raw sockets: the response is read before the rest of the body
is sent), so the latch was not waiting for it.

- a body of 40 MiB (declared, the first part sent, the answer read, then the rest);
- junk bodies (not JSON, a list, `null`, bytes that are not UTF-8, a field of the wrong type, a
  body over the 64 KiB cap, a JSON that stops half way) with the content types a client may send;
- a body that never arrives: the headers, a `Content-Length`, and the connection held open;
- a malformed `X-CR3-Client` (a space, empty, 65 characters, non-ASCII, a path) and none at all;
- with the shutdown begun (the request that reached the server before the web server stopped
  listening; the runtime's `stopping` is what the web layer looks at).

Proven by breaking the product: `POST /stop` made to wait for its body before it latches (B213) or
to parse it as a route without one does (B214), a malformed `X-CR3-Client` made to refuse it
(B215), and the web layer's exemption of Stop from `shutting_down` removed (B216), each fail
these tests.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from tests.apiwalkutil import error_code, parse_response
from tests.conftest import ServerFactory
from tests.heldbody import RawResponse
from tests.serverutil import BASE, ServerRig, request
from tests.support import wait_until

MIB = 1024 * 1024
RESPONSE_WITHIN_S = 3.0


@contextmanager
def stop_exchange(
    rig: ServerRig,
    *,
    client: bytes | None = b"tab-stop",
    length: int = 0,
    sent: bytes = b"",
    content_type: bytes = b"application/json",
) -> Iterator[tuple[socket.socket, RawResponse, float]]:
    """`POST /stop` on a new connection: the headers declare `length` bytes, `sent` is the part of
    the body sent with them, and the answer is read as soon as it is complete (the rest of the
    body, if any, is still unsent). The connection stays open until the block ends."""
    head = [
        b"POST " + BASE.encode() + b"/stop HTTP/1.1",
        b"Host: " + rig.host_header.encode(),
        b"X-CR3-Token: " + rig.token.encode(),
        b"Content-Type: " + content_type,
        b"Content-Length: " + str(length).encode(),
    ]
    if client is not None:
        head.append(b"X-CR3-Client: " + client)
    started = time.perf_counter()
    sock = socket.create_connection(("127.0.0.1", rig.port), timeout=RESPONSE_WITHIN_S)
    try:
        sock.sendall(b"\r\n".join(head) + b"\r\n\r\n" + sent)
        data = b""
        while True:
            head_end = data.find(b"\r\n\r\n")
            if head_end >= 0:
                response = parse_response(data)
                need = int(response.headers.get("content-length", "0"))
                if len(data) - head_end - 4 >= need:
                    break
            chunk = sock.recv(65536)
            assert chunk, f"the server closed the connection with no answer: {data[:200]!r}"
            data += chunk
        elapsed_s = time.perf_counter() - started
        yield sock, parse_response(data), elapsed_s
    finally:
        sock.close()


def is_latched(rig: ServerRig, robot_id: str) -> bool:
    """The robot's own state says Stop is latched (`control.stop.latched`)."""
    state = request(rig, "GET", f"/robots/{robot_id}/state").json()
    return bool(state["control"]["stop"]["latched"])


def every_robot_is_latched(rig: ServerRig, answer: RawResponse) -> None:
    """`200`, every robot reported latched, and the robots' own state says so."""
    assert answer.status == 200, answer.text
    robots = answer.json()["robots"]
    assert sorted(r["robot_id"] for r in robots) == sorted(rig.robot_ids)
    assert all(r["latched"] is True for r in robots), robots
    assert all(r["sent_to_robot"] is True for r in robots), robots
    for robot_id in rig.robot_ids:
        wait_until(lambda rid=robot_id: is_latched(rig, rid), 3.0, f"{robot_id} latched")


def two_robots(server_factory: ServerFactory) -> ServerRig:
    """Two robots, both connected (a Stop sent to one that is not is not sent to it)."""
    rig: ServerRig = server_factory(robots=2)
    for robot_id in rig.robot_ids:
        wait_until(
            lambda rid=robot_id: (
                request(rig, "GET", f"/robots/{rid}/state").json()["state"] == "disabled"
            ),
            8.0,
            f"{robot_id} connected and disabled",
        )
    return rig


# -- a body that is huge -------------------------------------------------------------------------


def test_stop_with_a_body_of_tens_of_mib_is_answered_before_the_body_and_latches_every_robot(
    server_factory: ServerFactory,
) -> None:
    rig = two_robots(server_factory)
    size = 40 * MIB
    with stop_exchange(rig, length=size, sent=b"x" * (256 * 1024)) as (sock, answer, elapsed_s):
        # the answer is here with 40 MiB - 256 KiB of the body still to come
        assert elapsed_s < RESPONSE_WITHIN_S
        every_robot_is_latched(rig, answer)
        # and the rest of it, sent while the server is done with the request, changes nothing:
        # a send that fails because the server closed the connection is the server being done
        sock.settimeout(1.0)
        chunk = b"x" * MIB
        try:
            for _ in range(size // MIB - 1):
                sock.sendall(chunk)
        except OSError:
            pass
        again = request(rig, "POST", "/stop", client_id="tab-after")
        assert again.status_code == 200, again.text


def test_stop_with_a_whole_body_of_40_mib_through_the_application_latches_every_robot(
    server_factory: ServerFactory,
) -> None:
    """The same, with the body complete in the request (no transport between): the cap of 64 KiB
    that the middleware puts on every other route is not on this one."""
    rig = two_robots(server_factory)
    response = request(rig, "POST", "/stop", client_id="tab-big", content=b"x" * (40 * MIB))
    assert response.status_code == 200, response.text
    assert all(r["latched"] for r in response.json()["robots"])
    wait_until(lambda: all(is_latched(rig, rid) for rid in rig.robot_ids), 3.0, "all latched")


# -- a body that is junk -------------------------------------------------------------------------

JUNK = {
    "not JSON": b"garbage{{{",
    "a list": b"[1, 2, 3]",
    "null": b"null",
    "a string": b'"stop"',
    "bytes that are not UTF-8": b"\xff\xfe\x00\xc3\x28",
    "a reason of the wrong type": b'{"reason": 5}',
    "a field that is not known": b'{"unknown": true}',
    "JSON that stops": b'{"reason": ',
    "NaN": b'{"reason": NaN}',
    "over the 64 KiB cap": b'{"reason": "' + b"r" * 70_000 + b'"}',
    "a thousand blanks": b" " * 1000,
}


@pytest.mark.parametrize("name", sorted(JUNK))
def test_stop_with_a_junk_body_is_carried_out(server_factory: ServerFactory, name: str) -> None:
    rig = two_robots(server_factory)
    body = JUNK[name]
    with stop_exchange(rig, length=len(body), sent=body) as (_sock, answer, _elapsed_s):
        every_robot_is_latched(rig, answer)


@pytest.mark.parametrize(
    "content_type", [b"text/plain", b"application/octet-stream", b"multipart/form-data", b""]
)
def test_stop_is_carried_out_whatever_the_content_type_of_its_body(
    server_factory: ServerFactory, content_type: bytes
) -> None:
    rig = two_robots(server_factory)
    with stop_exchange(
        rig, length=14, sent=b"garbage{{{ \xff\xfe", content_type=content_type
    ) as got:
        every_robot_is_latched(rig, got[1])


# -- a body that never arrives ---------------------------------------------------------------------


def test_stop_whose_body_never_arrives_is_answered_and_latches_every_robot(
    server_factory: ServerFactory,
) -> None:
    """Headers and a `Content-Length` of 1000, no body, the connection held open: the answer comes
    at once (the latch does not wait for the body), and while the connection is still open the
    robots' state says latched."""
    rig = two_robots(server_factory)
    with stop_exchange(rig, length=1000, sent=b"") as (sock, answer, elapsed_s):
        assert elapsed_s < RESPONSE_WITHIN_S, f"the answer took {elapsed_s:.2f} s"
        every_robot_is_latched(rig, answer)
        assert sock.fileno() != -1  # held open by the test the whole time
    # the same with an `Expect: 100-continue` that asks for a body Stop will never ask for
    fresh = two_robots(server_factory)
    head = (
        f"POST {BASE}/stop HTTP/1.1\r\nHost: {fresh.host_header}\r\nX-CR3-Token: {fresh.token}\r\n"
        "Content-Length: 5000\r\nExpect: 100-continue\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", fresh.port), timeout=RESPONSE_WITHIN_S) as sock:
        sock.sendall(head)
        data = b""
        while b"\r\n\r\n" not in data.replace(b"HTTP/1.1 100 Continue\r\n\r\n", b"", 1):
            data += sock.recv(65536)
        data = data.replace(b"HTTP/1.1 100 Continue\r\n\r\n", b"", 1)
        response = parse_response(data)
        while len(data.partition(b"\r\n\r\n")[2]) < int(response.headers["content-length"]):
            data += sock.recv(65536)
        every_robot_is_latched(fresh, parse_response(data))


# -- Expect: 100-continue, and Stop on a connection with other requests (ruling 191(f)) --------


def request_bytes(
    rig: ServerRig, method: str, path: str, *, body: bytes = b"", close: bool = False
) -> bytes:
    """One request as bytes (token, host and a client id; `Content-Length` always)."""
    head = [
        f"{method} {BASE}{path} HTTP/1.1",
        f"Host: {rig.host_header}",
        f"X-CR3-Token: {rig.token}",
        "X-CR3-Client: tab-pipe",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
    ]
    if close:
        head.append("Connection: close")
    return ("\r\n".join(head) + "\r\n\r\n").encode("ascii") + body


def read_responses(sock: socket.socket, count: int) -> list[RawResponse]:
    """`count` responses read one after the other from one connection (each by its length)."""
    data = b""
    found: list[RawResponse] = []
    while len(found) < count:
        end = data.find(b"\r\n\r\n")
        if end >= 0:
            response = parse_response(data)
            need = int(response.headers.get("content-length", "0"))
            if len(data) - end - 4 >= need:
                found.append(RawResponse(response.status, response.headers, data[end + 4 :][:need]))
                data = data[end + 4 + need :]
                continue
        chunk = sock.recv(65536)
        assert chunk, f"the connection closed after {len(found)} of {count} responses"
        data += chunk
    return found


def test_stop_with_expect_100_continue_and_no_body_is_answered_and_latches_every_robot(
    server_factory: ServerFactory,
) -> None:
    """The headers ask `Expect: 100-continue` with a long `Content-Length`; the body is never sent
    and the connection is held open. Stop reads no body, so the answer comes without it."""
    rig = two_robots(server_factory)
    head = (
        f"POST {BASE}/stop HTTP/1.1\r\nHost: {rig.host_header}\r\nX-CR3-Token: {rig.token}\r\n"
        "Content-Type: application/json\r\nContent-Length: 70000\r\nExpect: 100-continue\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", rig.port), timeout=RESPONSE_WITHIN_S) as sock:
        sock.sendall(head)
        data = b""
        while b"\r\n\r\n" not in data.replace(b"HTTP/1.1 100 Continue\r\n\r\n", b"", 1):
            chunk = sock.recv(65536)
            assert chunk, "the server closed the connection with no answer"
            data += chunk
        data = data.replace(b"HTTP/1.1 100 Continue\r\n\r\n", b"", 1)
        response = parse_response(data)
        while len(data.partition(b"\r\n\r\n")[2]) < int(response.headers["content-length"]):
            data += sock.recv(65536)
        every_robot_is_latched(rig, parse_response(data))


@pytest.mark.parametrize("shape", ["behind-one", "between-two", "behind-a-body"])
def test_stop_pipelined_on_one_connection_is_answered_and_latches_every_robot(
    server_factory: ServerFactory, shape: str
) -> None:
    """Requests written back to back on one connection, Stop behind another request, between two,
    or behind a request with a body: Stop is answered `200` and every robot is latched."""
    rig = two_robots(server_factory)
    stop = request_bytes(rig, "POST", "/stop")
    health = request_bytes(rig, "GET", "/health")
    refresh = request_bytes(rig, "POST", "/robots/r0/alarms/refresh", body=b'{"x": 1}')
    sequence = {
        "behind-one": [health, stop],
        "between-two": [health, stop, health],
        "behind-a-body": [refresh, stop, health],
    }[shape]
    stop_at = sequence.index(stop)
    with socket.create_connection(("127.0.0.1", rig.port), timeout=RESPONSE_WITHIN_S) as sock:
        sock.sendall(b"".join(sequence))
        answers = read_responses(sock, len(sequence))
    assert answers[stop_at].status == 200, answers[stop_at].text
    every_robot_is_latched(rig, answers[stop_at])


# -- a malformed client header ---------------------------------------------------------------------

CLIENTS: dict[str, bytes | None] = {
    "a space": b"a b",
    "empty": b"",
    "65 characters": b"a" * 65,
    "non-ASCII": "café".encode(),
    "a path": b"../../x",
    "a very long one": b"z" * 8000,
    "none at all": None,
}


@pytest.mark.parametrize("name", sorted(CLIENTS))
def test_stop_with_a_malformed_client_id_is_carried_out_as_from_no_client(
    server_factory: ServerFactory, name: str
) -> None:
    rig = two_robots(server_factory)
    with stop_exchange(rig, client=CLIENTS[name]) as (_sock, answer, _elapsed_s):
        every_robot_is_latched(rig, answer)


# -- the shutdown has begun ------------------------------------------------------------------------


def test_stop_that_reaches_the_server_while_it_shuts_down_is_carried_out(
    server_factory: ServerFactory,
) -> None:
    """The web layer refuses every other changing request `503 shutting_down` from the shutdown's
    first act; Stop is the exception (`api.md` 4: a Stop that had reached the server is carried out;
    what the sequence does to the robots follows it). Here the listener is still open and the
    request arrives, as one that was in flight would: with a body that is junk, and with a body
    of 40 MiB, through the application and on a connection."""
    rig = two_robots(server_factory)
    rig.runtime.request_shutdown("test")
    wait_until(
        lambda: request(rig, "GET", "/health").json().get("status") == "stopping", 5.0, "stopping"
    )
    other = request(rig, "POST", "/robots/r0/alarms/refresh", client_id="tab-late", content=b"{}")
    assert (other.status_code, error_code(other)) == (503, "shutting_down"), "the control case"
    for content in (b"", b"garbage{{{", b"x" * (40 * MIB)):
        response = request(rig, "POST", "/stop", client_id="tab-late", content=content)
        assert response.status_code == 200, response.text
        robots: list[Any] = response.json()["robots"]
        assert sorted(r["robot_id"] for r in robots) == sorted(rig.robot_ids)
        assert all(r["latched"] is True for r in robots), robots
    # on a connection, with headers first and the body missing
    with stop_exchange(rig, client=b"a b", length=1000) as (_sock, answer, _elapsed_s):
        assert answer.status == 200, answer.text
        assert all(r["latched"] is True for r in answer.json()["robots"])
