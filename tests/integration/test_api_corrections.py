"""The corrections of BOARD.md ruling 187 (c), (d), (e), (g) and (h), at the level the reviewer of
R3 tried them (T7.19c; the others, (b) and (f), need a server that shuts down and are in
`tests/faults/test_api_shutdown_corrections.py`).

Black box: a real server on fake robots (`tests/serverutil.py`) with a stub page, raw request
lines where a client library would tidy the path, real WebSocket clients, bodies on a real socket.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed

from backend.api.schema import API_PREFIX, ROUTES
from tests.apiwalkutil import (
    TOKEN_META,
    api_url,
    body_of_size,
    error_code,
    raw_get,
    reads_a_body,
)
from tests.conftest import ServerFactory
from tests.integration.test_api_drag import Clients
from tests.integration.test_api_walk import BAD_IDS, JSON, walk_server
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, control, open_ws, telemetry

CAP = 65_536


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


# -- (c) the twelve routes that take no body -------------------------------------------------------

NO_BODY = {
    ("POST", "/robots/{id}/alarms/refresh"),
    ("POST", "/robots/{id}/recordings/stop"),
    ("DELETE", "/robots/{id}/recordings/{name}"),
    ("POST", "/robots/{id}/clear-stop"),
    ("POST", "/robots/{id}/power-on"),
    ("POST", "/robots/{id}/disable"),
    ("POST", "/robots/{id}/clear-errors"),
    ("POST", "/robots/{id}/external-control/acknowledge"),
    ("DELETE", "/robots/{id}/plans/{plan_id}"),
    ("DELETE", "/robots/{id}/points/{point_id}"),
    ("POST", "/robots/{id}/drag/stop"),
    ("POST", "/robots/{id}/end-effector/connect"),
}


def test_the_routes_that_take_no_body_are_the_twelve_of_api_md() -> None:
    """The twelve (ruling 187(c)), derived: every changing route but Stop that declares no
    request model. `POST /stop` is not among them: it reads no body at all, so the rule of
    this one does not apply to it."""
    derived = {(r.method, r.path) for r in ROUTES if reads_a_body(r) and r.request is None}
    assert derived == NO_BODY
    assert len(derived) == 12


@pytest.mark.parametrize(("method", "template"), sorted(NO_BODY))
def test_a_route_without_a_body_takes_none_or_an_empty_object_and_refuses_anything_else(
    server_factory: ServerFactory, clients: Clients, tmp_path: Path, method: str, template: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    route = next(r for r in ROUTES if (r.method, r.path) == (method, template))
    path = api_url(route).removeprefix(API_PREFIX)
    for junk in (b'{"unknown": 1}', b"garbage{{{", b"[]", b"[{}]", b"null", b"0", b'"{}"'):
        refused = request(rig, method, path, client_id=a.client_id, content=junk)
        assert (refused.status_code, error_code(refused)) == (422, "invalid_request"), junk
    for fine in (None, b"", b"{}", b"  {}\n"):
        answered = request(rig, method, path, client_id=a.client_id, content=fine)
        assert not (answered.status_code == 422 and error_code(answered) == "invalid_request"), (
            fine,
            answered.text,
        )


# -- (d) the cap -----------------------------------------------------------------------------------


def too_large(response: Any) -> bool:
    return (
        response.status_code == 422
        and error_code(response) == "invalid_request"
        and {"path": "body", "problem": "too_large"}
        in response.json()["error"]["details"]["fields"]
    )


def test_a_body_of_65536_bytes_is_read_and_one_of_65537_is_refused_too_large(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """On a route without a lock (so that no tab is needed): by the length header, and chunked
    without one, on a real connection. The refusal is the `422` of `api.md` 1, and the body is
    not parsed (a body that is not JSON is `too_large` all the same)."""
    rig = walk_server(server_factory, tmp_path)
    path = f"{API_PREFIX}/robots/r0/alarms/refresh"
    headers = {"X-CR3-Client": "tab-cap", **JSON}
    with rig.http_client() as client:
        ok = client.post(path, headers=headers, content=body_of_size(CAP))
        assert ok.status_code == 202, ok.text
        over = client.post(path, headers=headers, content=body_of_size(CAP + 1))
        assert too_large(over), (over.status_code, over.text)
        unparsed = client.post(path, headers=headers, content=b"x" * (CAP + 1))
        assert too_large(unparsed), "a body over the cap is refused before it is parsed"
        ok = client.post(path, headers=headers, content=iter([body_of_size(CAP)]))
        assert ok.status_code == 202, ok.text
        pieces = [body_of_size(CAP)[i : i + 1000] for i in range(0, CAP, 1000)]
        assert client.post(path, headers=headers, content=iter(pieces)).status_code == 202
        pieces = [body_of_size(CAP + 1)[i : i + 1000] for i in range(0, CAP + 1, 1000)]
        chunked = client.post(path, headers=headers, content=iter(pieces))
        assert too_large(chunked), (chunked.status_code, chunked.text)


def test_a_long_body_is_judged_after_the_robot_and_the_lock(
    server_factory: ServerFactory, clients: Clients, tmp_path: Path
) -> None:
    """`api.md` 1: the cap is judged where the route reads its body, so after the checks of
    `session.md` 1: from a tab that is not the holder, `403 not_lock_holder`; for an unknown robot,
    `404 unknown_robot`; and a `GET`'s body, which no route reads, is not judged."""
    rig = walk_server(server_factory, tmp_path)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    huge = body_of_size(CAP * 4)
    other = request(rig, "POST", "/robots/r0/clear-stop", client_id="tab-not-holder", content=huge)
    assert (other.status_code, error_code(other)) == (403, "not_lock_holder")
    unknown = request(rig, "POST", "/robots/nope/clear-stop", client_id=a.client_id, content=huge)
    assert (unknown.status_code, error_code(unknown)) == (404, "unknown_robot")
    unknown = request(rig, "PUT", "/robots/nope/speed", client_id=a.client_id, content=huge)
    assert (unknown.status_code, error_code(unknown)) == (404, "unknown_robot")
    read = request(rig, "GET", "/robots/r0", client_id=a.client_id, content=huge)
    assert read.status_code == 200, read.text
    holder = request(rig, "POST", "/robots/r0/clear-stop", client_id=a.client_id, content=huge)
    assert too_large(holder), holder.text


@pytest.mark.parametrize("path", ["/ws/telemetry", "/ws/control"])
def test_a_frame_of_64_kib_is_read_and_one_byte_more_closes_4400(
    server_factory: ServerFactory, tmp_path: Path, path: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    if path == "/ws/telemetry":
        client, _welcome = telemetry(rig)
        reply = "subscribe"

        def message(n: int, size: int) -> str:
            return json.dumps({"type": "subscribe", "robots": ["r0"], "plots": False}) + " " * (
                size - len(json.dumps({"type": "subscribe", "robots": ["r0"], "plots": False}))
            )
    else:
        client, _welcome, _states = control(rig)
        reply = "pong"

        def message(n: int, size: int) -> str:
            text = json.dumps({"type": "ping", "n": n, "t_ms": 1_000_000.0 + n})
            return text + " " * (size - len(text))

    try:
        for n in (1, 2):
            frame = message(n, CAP)
            assert len(frame.encode("utf-8")) == CAP
            client.send_raw(frame)
            if reply == "pong":
                client.wait_for(lambda m, n=n: m["type"] == "pong" and m["n"] == n, 3.0, "pong")
            else:
                client.wait_for(lambda m: m["type"] == "state", 3.0, "the socket still works")
        client.send_raw(message(3, CAP + 1))
        bye = client.wait_for(lambda m: m["type"] == "bye", 3.0, "bye")
        assert bye["code"] == "bad_message"
        assert bye["message"] == "A frame was longer than 64 KiB."
        assert client.wait_closed(3.0) == 4400
    finally:
        client.close()


def test_the_cap_of_a_frame_counts_bytes_not_characters(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """A frame of 65,536 bytes that holds fewer characters is read (it is a message with an
    unknown field, so it is answered `bad_message` and the socket stays open); one byte over closes."""
    rig = walk_server(server_factory, tmp_path)
    head = '{"type": "ping", "n": 1, "t_ms": 1000000.0, "x": "'
    tail = '"}'
    room = CAP - len((head + tail).encode("utf-8"))
    filler = "€" * (room // 3) + "a" * (room % 3)  # three bytes each
    frame = head + filler + tail
    assert len(frame.encode("utf-8")) == CAP
    assert len(frame) < CAP // 2
    client, _welcome, _states = control(rig)
    try:
        client.send_raw(frame)
        client.wait_for(lambda m: m["type"] == "error", 3.0, "an error, not a close")
        client.send_raw(frame + "a")
        assert client.wait_closed(3.0) == 4400
    finally:
        client.close()


# -- (e) and (h) the hello -------------------------------------------------------------------------


def hello(rig: ServerRig, socket_path: str, **changes: Any) -> dict[str, Any]:
    document: dict[str, Any] = {
        "type": "hello",
        "token": rig.token,
        "build_id": None,
        "client_id": "tab-hello",
    }
    if socket_path == "/ws/control":
        document["t_ms"] = 1.0
    else:
        document.update(robots=None, plots=False, instance_id=None, last_event_seq=None)
    for name, value in changes.items():
        if value is _ABSENT:
            document.pop(name, None)
        else:
            document[name] = value
    return document


_ABSENT = object()


def say_hello(rig: ServerRig, socket_path: str, document: Any) -> tuple[WsClient, int | None, Any]:
    """Open the socket, send `document` as the first message, and read to the close: the close
    code and the `bye` that came before it."""
    client = open_ws(rig, socket_path)
    client.send_raw(json.dumps(document))
    bye: Any = None
    deadline = time.perf_counter() + 5.0
    while time.perf_counter() < deadline:
        try:
            message = client.recv(max(0.01, deadline - time.perf_counter()))
        except TimeoutError:
            continue
        except ConnectionClosed:
            return client, client.closed_code, bye
        if message.get("type") == "bye":
            bye = message
    raise AssertionError("the server did not close the connection")


@pytest.mark.parametrize("socket_path", ["/ws/telemetry", "/ws/control"])
def test_a_hello_is_judged_token_first_then_form_then_build_id(
    server_factory: ServerFactory, tmp_path: Path, socket_path: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    wrong_build = "another-build"
    cases: list[tuple[str, dict[str, Any], int, str]] = [
        ("no token", {"token": _ABSENT}, 4401, "token_missing"),
        ("no token, a field too many", {"token": _ABSENT, "zzz": 1}, 4401, "token_missing"),
        ("a null token, a bad client id", {"token": None, "client_id": ""}, 4401, "token_missing"),
        ("a number", {"token": 5}, 4401, "token_invalid"),
        ("a boolean", {"token": True}, 4401, "token_invalid"),
        ("a list", {"token": [rig.token]}, 4401, "token_invalid"),
        (
            "a wrong token, a bad form, a wrong build",
            {"token": "nope", "zzz": 1, "build_id": wrong_build},
            4401,
            "token_invalid",
        ),
        (
            "the token, a bad form, a wrong build",
            {"zzz": 1, "build_id": wrong_build},
            4400,
            "bad_message",
        ),
        (
            "the token, a bad client id, a wrong build",
            {"client_id": "a b", "build_id": wrong_build},
            4400,
            "bad_message",
        ),
        (
            "the token, a form that is right, a wrong build",
            {"build_id": wrong_build},
            4409,
            "build_mismatch",
        ),
    ]
    for name, changes, code, bye_code in cases:
        client, closed, bye = say_hello(rig, socket_path, hello(rig, socket_path, **changes))
        try:
            assert (closed, bye and bye["code"]) == (code, bye_code), name
        finally:
            client.close()
    # the first message that is not a hello at all
    client, closed, bye = say_hello(rig, socket_path, {"type": "ping", "n": 1, "t_ms": 1.0})
    try:
        assert (closed, bye and bye["code"]) == (4401, "token_missing")
    finally:
        client.close()
    # and one that passes all three is welcomed
    client = open_ws(rig, socket_path)
    try:
        client.send(hello(rig, socket_path, build_id=rig.runtime.ui_build_id))
        client.wait_for(lambda m: m["type"] == "welcome", 3.0, "welcome")
    finally:
        client.close()


@pytest.mark.parametrize("socket_path", ["/ws/telemetry", "/ws/control"])
def test_the_form_of_the_client_id_in_a_hello(
    server_factory: ServerFactory, tmp_path: Path, socket_path: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    for name, bad in {**BAD_IDS, "a number": 7, "null": None, "absent": _ABSENT}.items():
        client, closed, bye = say_hello(rig, socket_path, hello(rig, socket_path, client_id=bad))
        try:
            assert (closed, bye and bye["code"]) == (4400, "bad_message"), name
        finally:
            client.close()
    for good in ("x", "a" * 64, "aZ09_-", "-_-", "3f2b8c1e-5a77-4c1d-9d0e-2b7a1c0de4f1"):
        client = open_ws(rig, socket_path, client_id=good)
        try:
            client.send(hello(rig, socket_path, client_id=good))
            welcome = client.wait_for(lambda m: m["type"] == "welcome", 3.0, "welcome")
            assert welcome["type"] == "welcome", good
        finally:
            client.close()


def test_the_form_of_the_client_id_on_the_header(
    server_factory: ServerFactory, clients: Clients, tmp_path: Path
) -> None:
    """A malformed `X-CR3-Client` is `422 invalid_request` naming the header, on a lock route and
    on the one other route that reads it; a form that passes is let through (here: to the lock,
    which a tab that holds nothing does not pass). Sent as bytes, so non-ASCII reaches the server."""
    rig = walk_server(server_factory, tmp_path)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    for path in ("/robots/r0/clear-stop", "/robots/r0/alarms/refresh", "/robots/r0/speed"):
        for name, bad in BAD_IDS.items():
            response = request(
                rig,
                "POST" if "speed" not in path else "PUT",
                path,
                content=b'{"fraction": 0.5}' if "speed" in path else b"{}",
                headers={
                    "Host": rig.host_header,
                    "X-CR3-Token": rig.token,
                    "X-CR3-Client": bad.encode("utf-8"),  # type: ignore[dict-item]
                    **JSON,
                },
            )
            assert (response.status_code, error_code(response)) == (422, "invalid_request"), (
                path,
                name,
            )
            fields = response.json()["error"]["details"]["fields"]
            assert [f["path"] for f in fields] == ["header.X-CR3-Client"]
    good = request(rig, "POST", "/robots/r0/clear-stop", client_id="a" * 64, content=b"{}")
    assert (good.status_code, error_code(good)) == (403, "not_lock_holder")


# -- (g) no schema document, one branch for the page -----------------------------------------------


@pytest.mark.parametrize("target", ["/openapi.json", "/docs", "/redoc", "/docs/oauth2-redirect"])
def test_the_application_serves_no_schema_document(
    server_factory: ServerFactory, tmp_path: Path, target: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    with_token = request(rig, "GET", target, api=False)
    assert (with_token.status_code, error_code(with_token)) == (404, "not_found")
    for headers in (None, {"Host": rig.host_header}):
        response = request(rig, "GET", target, api=False, headers=headers)
        assert (response.status_code, error_code(response)) == (404, "not_found")
        assert "openapi" not in response.text.lower() or "not_found" in response.text
    raw = raw_get(rig, target)
    assert raw.status == 404
    assert raw.error["code"] == "not_found"


@pytest.mark.parametrize("target", ["/", "/index.html"])
def test_the_page_is_served_with_the_token_the_policy_and_no_store(
    server_factory: ServerFactory, tmp_path: Path, target: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    response = raw_get(rig, target)
    assert response.status == 200
    found = TOKEN_META.search(response.text)
    assert found is not None and found.group(1) == rig.token
    assert "__CR3_SESSION_TOKEN__" not in response.text
    assert response.headers["cache-control"] == "no-store"
    policy = response.headers["content-security-policy"]
    for directive in (
        "default-src 'self'",
        "script-src 'self'",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'none'",
        f"connect-src 'self' ws://127.0.0.1:{rig.port} ws://localhost:{rig.port}",
    ):
        assert directive in policy, directive
    assert response.headers["x-frame-options"] == "DENY"


PAGE, GONE = "the page, with its headers", "404 not_found"
SPELLINGS = {
    "//index.html": GONE,
    "///index.html": GONE,
    "/./index.html": GONE,
    "/%2Findex.html": GONE,
    "/%2findex.html": GONE,
    "//": GONE,
    "/index.html/": GONE,
    "/assets/../index.html": GONE,
    "/assets/%2e%2e/index.html": GONE,
    "/INDEX.HTML": GONE,
    "/index.html%00": GONE,
    "//assets/app-1234.js": GONE,
    # the same path as the page once the server has parsed the request line: the page itself
    "/%69ndex.html": PAGE,
    "/index.html?x=1/../": PAGE,
    "/?index.html": PAGE,
}


@pytest.mark.parametrize(("target", "expected"), sorted(SPELLINGS.items()))
def test_the_page_leaves_the_server_by_its_one_branch_only(
    server_factory: ServerFactory, tmp_path: Path, target: str, expected: str
) -> None:
    """No other spelling of the page's path serves it (ruling 187(g)): the request line is sent
    as written, so that nothing normalises it on the way. A spelling that is the page's path
    after the server's own parsing gets the page with its headers; every other is `404`, and
    never the file without the policy and `no-store`."""
    rig = walk_server(server_factory, tmp_path)
    response = raw_get(rig, target)
    if expected == PAGE:
        assert response.status == 200, target
        assert response.headers["cache-control"] == "no-store"
        assert "content-security-policy" in response.headers
        found = TOKEN_META.search(response.text)
        assert found is not None
        assert found.group(1) == rig.token
    else:
        assert response.status == 404, (target, response.status)
        assert response.error["code"] == "not_found"
        assert "__CR3_SESSION_TOKEN__" not in response.text
        assert rig.token not in response.text


def test_the_raw_spellings_that_must_be_404_are_404(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """The ones the reviewer found (`//index.html`) and its relatives, flatly."""
    rig = walk_server(server_factory, tmp_path)
    for target in ("//index.html", "///index.html", "/./index.html", "/%2Findex.html", "//"):
        response = raw_get(rig, target)
        assert response.status == 404, (target, response.status, response.text[:120])
        assert response.error["code"] == "not_found", target
        assert not TOKEN_META.search(response.text), target
    # and the real page still comes out of its own branch
    assert raw_get(rig, "/index.html").status == 200
    assert raw_get(rig, "/assets/app-1234.js").status == 200
