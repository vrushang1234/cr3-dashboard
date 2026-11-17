"""T2.11 criterion 3 and session.md 2: browser-origin protection on REST and both WebSockets."""

from __future__ import annotations

import base64
import os
import socket
from typing import Any

import httpx
import pytest

from tests.serverutil import BASE, ServerRig
from tests.support import connect

SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "cross-origin-resource-policy": "same-origin",
    "x-frame-options": "DENY",
}


@pytest.fixture
def rig(server_factory: Any) -> ServerRig:
    return server_factory(robots=1)


def get(rig: ServerRig, path: str, headers: dict[str, str], method: str = "GET") -> httpx.Response:
    """A request over the real socket with exactly the given headers (plus the token)."""
    merged = {"X-CR3-Token": rig.token, **headers}
    with httpx.Client(base_url=rig.http_base, timeout=5.0) as client:
        return client.request(method, f"{BASE}{path}", headers=merged)


def handshake(rig: ServerRig, path: str, headers: dict[str, str]) -> int:
    """The HTTP status of a WebSocket upgrade request with exactly these headers."""
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        "Connection: Upgrade",
        "Upgrade: websocket",
        "Sec-WebSocket-Version: 13",
        f"Sec-WebSocket-Key: {key}",
        *[f"{k}: {v}" for k, v in headers.items()],
    ]
    with connect("127.0.0.1", rig.port, 5.0) as sock:
        sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        reply = b""
        while b"\r\n" not in reply:
            chunk = sock.recv(4096)
            if not chunk:
                break
            reply += chunk
    status = reply.split(b"\r\n", 1)[0].decode("ascii")
    return int(status.split()[1])


def host_ok(rig: ServerRig) -> str:
    return f"127.0.0.1:{rig.port}"


# -- Host ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "host",
    [
        "evil.example",
        "evil.example:{port}",
        "127.0.0.1",
        "127.0.0.1:1",
        "localhost",
        "127.0.0.2:{port}",
    ],
)
def test_a_foreign_or_wrong_port_host_is_refused_bad_host(rig: ServerRig, host: str) -> None:
    response = get(rig, "/robots", {"Host": host.format(port=rig.port)})
    assert (response.status_code, response.json()["error"]["code"]) == (403, "bad_host")


@pytest.mark.parametrize("host", ["127.0.0.1:{port}", "localhost:{port}", "LOCALHOST:{port}"])
def test_the_loopback_hosts_with_the_servers_port_pass(rig: ServerRig, host: str) -> None:
    response = get(rig, "/robots", {"Host": host.format(port=rig.port)})
    assert response.status_code == 200


# -- Origin and Sec-Fetch-Site -------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin", ["http://evil.example", "null", "https://127.0.0.1:{port}", "http://127.0.0.1:1"]
)
def test_a_foreign_or_null_origin_is_refused_bad_origin(rig: ServerRig, origin: str) -> None:
    response = get(rig, "/robots", {"Host": host_ok(rig), "Origin": origin.format(port=rig.port)})
    assert (response.status_code, response.json()["error"]["code"]) == (403, "bad_origin")


@pytest.mark.parametrize("origin", ["http://127.0.0.1:{port}", "http://localhost:{port}"])
def test_the_servers_own_origins_pass(rig: ServerRig, origin: str) -> None:
    response = get(rig, "/robots", {"Host": host_ok(rig), "Origin": origin.format(port=rig.port)})
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("site", "method", "expected"),
    [
        ("same-origin", "GET", 200),
        ("none", "GET", 200),
        ("cross-site", "GET", 403),
        ("same-site", "GET", 403),
        ("none", "POST", 403),
        ("same-origin", "POST", None),
    ],
)
def test_sec_fetch_site_rules(rig: ServerRig, site: str, method: str, expected: int | None) -> None:
    path = "/robots" if method == "GET" else "/stop"
    response = get(rig, path, {"Host": host_ok(rig), "Sec-Fetch-Site": site}, method)
    if expected is None:
        assert response.status_code != 403 or response.json()["error"]["code"] != "bad_origin"
    else:
        assert response.status_code == expected
        if expected == 403:
            assert response.json()["error"]["code"] == "bad_origin"


def test_a_request_without_origin_headers_still_needs_the_token(rig: ServerRig) -> None:
    with httpx.Client(base_url=rig.http_base) as client:
        response = client.get(f"{BASE}/robots")
    assert (response.status_code, response.json()["error"]["code"]) == (401, "token_missing")


# -- no cross-origin sharing --------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/robots", "/stop", "/robots/r0/state", "/nope"])
def test_options_is_always_refused_bad_origin(rig: ServerRig, path: str) -> None:
    response = get(
        rig, path, {"Host": host_ok(rig), "Origin": f"http://127.0.0.1:{rig.port}"}, "OPTIONS"
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "bad_origin")


def test_no_response_carries_an_access_control_header_and_all_carry_the_security_headers(
    rig: ServerRig,
) -> None:
    responses = [
        get(rig, "/robots", {"Host": host_ok(rig), "Origin": f"http://127.0.0.1:{rig.port}"}),
        get(rig, "/robots", {"Host": "evil.example", "Origin": "http://evil.example"}),
        get(rig, "/nope", {"Host": host_ok(rig)}),
        get(rig, "/robots", {"Host": host_ok(rig)}, "OPTIONS"),
        get(rig, "/health", {"Host": host_ok(rig)}),
    ]
    for response in responses:
        assert not [h for h in response.headers if h.lower().startswith("access-control-")]
        for name, value in SECURITY_HEADERS.items():
            assert response.headers.get(name) == value, (response.url, name)


# -- both WebSocket handshakes ---------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/ws/telemetry", "/ws/control"])
def test_the_websocket_handshake_passes_the_host_and_origin_barriers(
    rig: ServerRig, path: str
) -> None:
    good = {"Host": host_ok(rig), "Origin": f"http://127.0.0.1:{rig.port}"}
    assert handshake(rig, path, good) == 101
    assert handshake(rig, path, {"Host": host_ok(rig)}) == 101  # no Origin: a script, a test
    assert handshake(rig, path, {**good, "Host": "evil.example"}) == 403
    assert handshake(rig, path, {**good, "Host": f"localhost:{rig.port + 1}"}) == 403
    for origin in ("http://evil.example", "null", f"https://127.0.0.1:{rig.port}"):
        assert handshake(rig, path, {"Host": host_ok(rig), "Origin": origin}) == 403, origin
    assert handshake(rig, path, {**good, "Sec-Fetch-Site": "cross-site"}) == 403
    assert handshake(rig, path, {**good, "Sec-Fetch-Site": "same-origin"}) == 101


@pytest.mark.parametrize("path", ["/ws/telemetry", "/ws/control"])
def test_a_refused_handshake_opens_nothing_on_the_robot_side(rig: ServerRig, path: str) -> None:
    before = rig.fakes[0].snapshot().connections_total
    for _ in range(3):
        handshake(rig, path, {"Host": "evil.example"})
    assert rig.fakes[0].snapshot().connections_total == before


def test_the_token_is_not_in_any_url_event_or_log_of_the_server(rig: ServerRig) -> None:
    get(rig, "/robots", {"Host": host_ok(rig)})
    get(rig, "/nope", {"Host": host_ok(rig)})
    events, _ = rig.runtime.registry.events.since(0, limit=5000)
    for event in events:
        assert rig.token not in event.message
        assert rig.token not in repr(dict(event.data))
    for path in rig.data_dir.rglob("*"):
        if path.is_file() and path.suffix in (".json", ".log", ".txt", ".yaml"):
            assert rig.token not in path.read_text(encoding="utf-8", errors="replace"), path
    assert socket.getdefaulttimeout() is None
