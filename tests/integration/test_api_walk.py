"""The route-walking test (T7.19c, BOARD.md rulings 187 and 189; the rows of section 6 of the
reviewer's report R3 that can be derived mechanically).

The routes are not typed by hand: they are the application's own route table (`app.routes`) and
`backend.api.schema.ROUTES`. A route that the application serves and these expectations do not
cover fails `test_every_route_of_the_application_is_covered` (it is not skipped), and so does a
table row the application does not serve; the routes that need the control lock are also read from
the document (`api.md` 4), so a route that loses its mark in the table is found. For every route:
the Host and Origin barriers, the token, the build id, the robot id, the lock where the table says
so and none where it does not, the rules of the body (no body or `{}`; at most 64 KiB; the form of
`X-CR3-Client`), and, at the end, the refusal of a changing request while the server shuts down
(`POST /stop` the one exception, by name).

The second check of the lock after the body (twenty-one routes) is the subject of
`tests/integration/test_lock_recheck.py`; this module checks that its list is the table's list.

Stop is its own class here: it takes no body and reads none, so the body rules are never applied
to it (`tests/faults/test_stop_never_refused.py` is where its reachability is tried).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.routing import Route as StarletteRoute

from backend.api.schema import API_PREFIX, ROUTES, Route
from tests.apiwalkutil import (
    SECURITY_HEADERS,
    api_url,
    body_of_size,
    error_code,
    is_stop,
    raw_exchange,
    reads_a_body,
    routes_of,
    spec_lock_routes,
    stub_ui_build,
)
from tests.conftest import ServerFactory
from tests.integration.test_api_drag import Clients
from tests.integration.test_lock_recheck import body_routes, lock_routes
from tests.motionutil import WIDE_LIMITS
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import server_extra, server_fake
from tests.wsutil import open_ws

JSON = {"Content-Type": "application/json"}
BAD_IDS = {
    "empty": "",
    "65 characters": "a" * 65,
    "a space": "a b",
    "a slash": "a/b",
    "a dot": "a.b",
    "non-ASCII letter": "café",
    "non-ASCII digit": "٣",
    "a colon": "a:b",
}


@pytest.fixture
def clients() -> Iterator[Clients]:
    opened = Clients()
    yield opened
    opened.close()


def walk_server(server_factory: ServerFactory, tmp_path: Path) -> ServerRig:
    """One server with the gripper and joint limits configured and a stub page to serve."""
    rig: ServerRig = server_factory(
        robots=1,
        robot_extra=server_extra(WIDE_LIMITS, end_effector={"driver": "dh_ag145"}),
        fake_config=server_fake(WIDE_LIMITS),
        ui_dir=stub_ui_build(tmp_path / "ui"),
    )
    return rig


def route_id(route: Route) -> str:
    return f"{route.method} {route.path}"


def sent(rig: ServerRig, route: Route, **kwargs: Any) -> Any:
    """The route through the application (headers replace the defaults when given)."""
    return request(rig, route.method, api_url(route).removeprefix(API_PREFIX), **kwargs)


def verdict(response: Any, method: str, assumed: str) -> tuple[int, str | None]:
    """Status and error code of a response; a response to HEAD has no body, so its code is the
    one the caller expects (only its status is judged)."""
    return response.status_code, assumed if method == "HEAD" else error_code(response)


def check_security_headers(response: Any, what: str) -> None:
    lowered = {name.lower() for name in response.headers}
    missing = [h for h in SECURITY_HEADERS if h not in lowered]
    assert missing == [], f"{what}: no {missing} in the response"
    assert not [n for n in lowered if n.startswith("access-control-")], what


# -- the route table -------------------------------------------------------------------------------


def test_every_route_of_the_application_is_covered(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """The application's own route table against the schema's table: nothing served that the
    expectations of this module do not know, nothing in the table that is not served. A route
    added to the application without a row in `ROUTES` fails here, so it cannot escape the walk."""
    rig = walk_server(server_factory, tmp_path)
    served: set[tuple[str, str]] = set()
    websockets: set[str] = set()
    catch_all: set[tuple[str, str]] = set()
    static: set[tuple[str, str]] = set()
    unknown: list[str] = []
    for item in rig.app.routes:
        if isinstance(item, APIWebSocketRoute):
            websockets.add(item.path)
        elif isinstance(item, APIRoute | StarletteRoute):
            methods = set(item.methods or ())
            if item.path.startswith(API_PREFIX + "/"):
                served |= {(m, item.path) for m in methods}
            elif item.path == "/api/{rest:path}":
                catch_all |= {(m, item.path) for m in methods}
            elif item.path in ("/", "/{path:path}"):
                static |= {(m, item.path) for m in methods}
            else:
                unknown.append(f"{sorted(methods)} {item.path}")
        else:
            unknown.append(repr(item))
    assert unknown == [], f"routes the application serves and this test does not know: {unknown}"
    expected = {(r.method, API_PREFIX + r.path) for r in routes_of(rig)}
    assert served - expected == set(), f"served without a row in ROUTES: {served - expected}"
    assert expected - served == set(), f"in ROUTES and not served: {expected - served}"
    assert websockets == {"/ws/telemetry", "/ws/control"}
    assert catch_all, "no catch-all for unknown /api/ paths"
    assert {m for m, _p in static} == {"GET", "HEAD"}
    # one row per route and method, none twice
    assert len({(r.method, r.path) for r in ROUTES}) == len(ROUTES)
    # the document and the table agree on who needs the lock, and there are twenty-one
    lock_in_table = {(r.method, r.path) for r in ROUTES if r.lock}
    assert lock_in_table == spec_lock_routes()
    assert len(lock_in_table) == 21
    # the one route without a token is the health check
    assert [route_id(r) for r in ROUTES if r.public] == ["GET /health"]
    # the second check of the lock after the body is tried for exactly these routes
    assert sorted(route_id(r) for r in body_routes()) == sorted(route_id(r) for r in lock_routes())
    # no schema document, whatever its path
    assert not any("openapi" in p or "docs" in p for _m, p in served | catch_all | static)


# -- the barriers, on every route ------------------------------------------------------------------


def test_the_host_and_origin_barriers_and_the_headers_on_every_route(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    rig = walk_server(server_factory, tmp_path)
    token = {"X-CR3-Token": rig.token}
    targets = [(r.method, api_url(r)) for r in routes_of(rig)]
    targets += [("GET", "/"), ("GET", "/index.html"), ("GET", "/assets/app-1234.js")]
    targets += [("GET", "/nothing-here"), ("POST", "/api/v1/nothing-here")]
    for method, path in targets:
        what = f"{method} {path}"
        good = {"Host": rig.host_header, **token}
        variants: dict[str, tuple[str, dict[str, str], str]] = {
            "a foreign Host": (method, {**good, "Host": "evil.example:1"}, "bad_host"),
            "a Host without the port": (method, {**good, "Host": "127.0.0.1"}, "bad_host"),
            "a foreign Origin": (method, {**good, "Origin": "http://evil.example"}, "bad_origin"),
            "Origin null": (method, {**good, "Origin": "null"}, "bad_origin"),
            "cross-site": (method, {**good, "Sec-Fetch-Site": "cross-site"}, "bad_origin"),
            "OPTIONS": ("OPTIONS", {**good, "Origin": f"http://{rig.host_header}"}, "bad_origin"),
        }
        for name, (verb, headers, code) in variants.items():
            response = request(rig, verb, path, headers=headers, api=False)
            assert response.status_code == 403, (what, name, response.status_code)
            assert error_code(response) == code, (what, name, response.text)
            check_security_headers(response, f"{what} {name}")
        # a request that passes is never answered with a cross-origin header either
        response = request(rig, method, path, headers=good, api=False)
        check_security_headers(response, what)


def test_the_token_on_every_api_route_and_the_build_id(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    rig = walk_server(server_factory, tmp_path)
    host = {"Host": rig.host_header}
    api_targets = [(r.method, api_url(r), r.public) for r in routes_of(rig)]
    api_targets += [
        ("GET", "/api/v1/nothing-here", False),
        ("POST", "/api/v1/nothing-here", False),
        ("DELETE", "/api/zzz", False),
        ("HEAD", "/api/v1/robots", False),
        ("HEAD", "/api/v1/health", False),  # the exemption is for GET only
    ]
    for method, path, public in api_targets:
        what = f"{method} {path}"
        # a response to HEAD has no body, so only its status is judged
        if not public:
            none = request(rig, method, path, headers=host, api=False)
            assert verdict(none, method, "token_missing") == (401, "token_missing"), what
            empty = request(rig, method, path, headers={**host, "X-CR3-Token": ""}, api=False)
            assert verdict(empty, method, "token_invalid") == (401, "token_invalid"), what
            wrong = request(rig, method, path, headers={**host, "X-CR3-Token": "x"}, api=False)
            assert verdict(wrong, method, "token_invalid") == (401, "token_invalid"), what
            check_security_headers(wrong, what)
            build = request(
                rig,
                method,
                path,
                headers={**host, "X-CR3-Token": rig.token, "X-CR3-Build": "another-build"},
                api=False,
            )
            assert verdict(build, method, "build_mismatch") == (409, "build_mismatch"), what
        else:
            # the health check answers without a token, and does not look at the build id
            health = request(rig, method, path, headers=host, api=False)
            assert health.status_code == 200, what
    # nothing outside /api/ is guarded by the token, and none of it carries the token but the
    # page itself
    for path in ("/nothing-here", "/assets/app-1234.js", "/robots", "/api"):
        response = request(rig, "GET", path, headers=host, api=False)
        assert rig.token not in response.text, path
        assert response.status_code in (200, 404), (path, response.status_code)


def test_an_unknown_robot_is_refused_before_the_lock_on_every_route_with_an_id(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """Check 4 (the robot exists) comes before check 6 (the lock): `404 unknown_robot` also for a
    lock route sent with no client at all."""
    rig = walk_server(server_factory, tmp_path)
    with_id = [r for r in routes_of(rig) if "{id}" in r.path]
    assert len(with_id) >= 30
    for route in with_id:
        for client in (None, "tab-nobody"):
            unknown = request(
                rig,
                route.method,
                api_url(route, "no-such-robot").removeprefix(API_PREFIX),
                client_id=client,
                content=b"{}",
            )
            assert (unknown.status_code, error_code(unknown)) == (404, "unknown_robot"), (
                route_id(route),
                client,
            )
            assert unknown.json()["error"]["robot_id"] == "no-such-robot"


# -- the lock --------------------------------------------------------------------------------------


def test_the_lock_is_required_where_the_table_says_so_and_nowhere_else(
    server_factory: ServerFactory, clients: Clients, tmp_path: Path
) -> None:
    rig = walk_server(server_factory, tmp_path)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    b = clients.tab(rig)  # connected, synced, and not the holder
    wait_until(lambda: not b.holds(), 2.0, "B does not hold it")
    for route in routes_of(rig):
        if is_stop(route) or (not reads_a_body(route) and not route.lock):
            continue
        path = api_url(route).removeprefix(API_PREFIX)
        junk = b'{"zzz": 1}'  # never valid, so that a route that is reached does nothing
        if route.lock:
            no_client = request(
                rig,
                route.method,
                path,
                headers={"Host": rig.host_header, "X-CR3-Token": rig.token},
                content=junk,
            )
            assert (no_client.status_code, error_code(no_client)) == (422, "invalid_request"), (
                route_id(route),
                no_client.text,
            )
            fields = [f["path"] for f in no_client.json()["error"]["details"]["fields"]]
            assert fields == ["header.X-CR3-Client"], route_id(route)
            unknown_client = request(rig, route.method, path, client_id="tab-unknown", content=junk)
            assert (unknown_client.status_code, error_code(unknown_client)) == (
                403,
                "not_lock_holder",
            ), route_id(route)
            other = request(rig, route.method, path, client_id=b.client_id, content=junk)
            assert (other.status_code, error_code(other)) == (403, "not_lock_holder"), route_id(
                route
            )
            details = other.json()["error"]["details"]
            assert details == {"holder_client_id": None, "holder_label": a.label}, details
            assert a.client_id not in other.text
        else:
            other = request(rig, route.method, path, client_id=b.client_id, content=junk)
            assert error_code(other) != "not_lock_holder", (route_id(route), other.text)
    # and the reads: no lock, no client
    for route in routes_of(rig):
        if route.method == "GET" and not route.lock:
            response = sent(rig, route, client_id=b.client_id)
            assert error_code(response) != "not_lock_holder", route_id(route)


# -- the rules of the body, per changing route -----------------------------------------------------


def body_rule_routes() -> list[Route]:
    return [r for r in ROUTES if reads_a_body(r)]


@pytest.mark.parametrize("route", body_rule_routes(), ids=route_id)
def test_the_body_rules_hold_on_every_changing_route_but_stop(
    server_factory: ServerFactory, clients: Clients, tmp_path: Path, route: Route
) -> None:
    """From the lock holder (so that the route reads its body): no body and `{}` reach the normal
    answer on a route without a request model, and anything else is `422`; every route reads at
    most 64 KiB (65,536 accepted, 65,537 `too_large`); the form of `X-CR3-Client`."""
    rig = walk_server(server_factory, tmp_path)
    a = clients.tab(rig)
    wait_until(a.holds, 4.0, "A holds the lock")
    path = api_url(route).removeprefix(API_PREFIX)
    if route.sim_only and not rig.runtime.sim_route:
        pytest.skip("the simulator route exists only with --sim")

    def call(content: bytes | None, client: str | None = a.client_id) -> Any:
        return request(
            rig,
            route.method,
            path,
            content=content,
            # as bytes, so that a value outside ASCII is sent as it is (UTF-8)
            headers={
                "Host": rig.host_header,
                "X-CR3-Token": rig.token,
                "X-CR3-Client": client.encode("utf-8"),  # type: ignore[dict-item]
                **JSON,
            },
        )

    def invalid(response: Any) -> bool:
        return response.status_code == 422 and error_code(response) == "invalid_request"

    def too_large(response: Any) -> bool:
        if not invalid(response):
            return False
        return {"path": "body", "problem": "too_large"} in response.json()["error"]["details"][
            "fields"
        ]

    # the form of the client id: a malformed one is refused before anything else (the lock)
    if route.lock:
        for name, bad in BAD_IDS.items():
            refused = call(b"{}", bad)
            assert invalid(refused), (name, refused.status_code, refused.text)
            assert [f["path"] for f in refused.json()["error"]["details"]["fields"]] == [
                "header.X-CR3-Client"
            ]
        # 64 characters of the allowed alphabet is a form that passes (and is not the holder)
        passed = call(b"{}", "aZ09_-" * 10 + "abcd")
        assert (passed.status_code, error_code(passed)) == (403, "not_lock_holder")
    # the rule of the body
    if route.request is None:
        for junk in (b'{"a": 1}', b"garbage{{{", b"[]", b"null", b'"x"', b"1"):
            refused = call(junk)
            assert invalid(refused), (junk, refused.status_code, refused.text)
    else:
        refused = call(b'{"zzz": 1, "also": 2}')
        assert invalid(refused), refused.text
    # the cap: one byte over is refused unparsed, also declared in a header and sent chunked
    assert too_large(call(body_of_size(65_537))), "65,537 bytes were not refused too_large"
    assert too_large(call(body_of_size(1_000_000)))
    # chunked on a real connection (no `Content-Length`): counted as the bytes arrive
    with rig.http_client() as client:
        chunked = client.request(
            route.method,
            API_PREFIX + path,
            headers={"X-CR3-Client": a.client_id, **JSON},
            content=_chunks(body_of_size(65_537)),
        )
        assert too_large(chunked), (chunked.status_code, chunked.text)
        under = client.request(
            route.method,
            API_PREFIX + path,
            headers={"X-CR3-Client": a.client_id, **JSON},
            content=_chunks(body_of_size(65_536)),
        )
        assert not too_large(under), under.text
    # exactly the cap is read (and judged as any body is: here, as `{}` padded with blanks)
    at_cap = call(body_of_size(65_536))
    assert not too_large(at_cap), at_cap.text
    if route.request is None:
        assert not invalid(at_cap), at_cap.text
        for ok in (None, b"", b"{}", b" {} "):
            answer = call(ok)
            assert not invalid(answer), (ok, answer.status_code, answer.text)


def _chunks(data: bytes) -> Iterator[bytes]:
    """The body in pieces, so that the request has no `Content-Length` (chunked)."""
    for start in range(0, len(data), 8192):
        yield data[start : start + 8192]


# -- the WebSocket handshakes ----------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/ws/telemetry", "/ws/control"])
def test_the_websocket_handshakes_pass_the_host_and_origin_barriers(
    server_factory: ServerFactory, tmp_path: Path, path: str
) -> None:
    rig = walk_server(server_factory, tmp_path)
    upgrade = [
        f"GET {path} HTTP/1.1",
        "Connection: Upgrade",
        "Upgrade: websocket",
        "Sec-WebSocket-Version: 13",
        "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==",
    ]
    for name, extra in {
        "a foreign Host": [f"Host: evil.example:{rig.port}"],
        "a foreign Origin": [f"Host: {rig.host_header}", "Origin: http://evil.example"],
        "Origin null": [f"Host: {rig.host_header}", "Origin: null"],
    }.items():
        payload = ("\r\n".join([*upgrade, *extra, "", ""])).encode("latin-1")
        response = raw_exchange(rig.port, payload)
        assert response.status == 403, (name, response.status)
        assert "access-control-allow-origin" not in response.headers


def test_no_hello_within_two_seconds_closes_4401_on_both_sockets(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    rig = walk_server(server_factory, tmp_path)
    sockets = [open_ws(rig, "/ws/telemetry"), open_ws(rig, "/ws/control")]
    try:
        for client in sockets:
            assert client.wait_closed(5.0) == 4401
    finally:
        for client in sockets:
            client.close()


# -- shutdown: the last step, because it ends the server -------------------------------------------


def test_while_the_server_shuts_down_every_changing_route_is_refused_but_stop(
    server_factory: ServerFactory, tmp_path: Path
) -> None:
    """With the shutdown begun (the health check says `stopping`): every changing `/api/` route
    answers `503 shutting_down` (the web layer, before any body is read), a read is not refused,
    and `POST /stop` is carried out (`api.md` 4)."""
    rig = walk_server(server_factory, tmp_path)
    rig.runtime.request_shutdown("test")
    health = "/health"

    def stopping() -> bool:
        return bool(request(rig, "GET", health).json().get("status") == "stopping")

    wait_until(stopping, 5.0, "the health check says stopping")
    for route in routes_of(rig):
        response = sent(rig, route, client_id="tab-nobody", content=b"{}")
        if route.method in ("POST", "PUT", "PATCH", "DELETE") and not is_stop(route):
            assert (response.status_code, error_code(response)) == (503, "shutting_down"), (
                route_id(route),
                response.status_code,
                response.text,
            )
        elif is_stop(route):
            assert response.status_code == 200, response.text
        else:
            assert error_code(response) != "shutting_down", route_id(route)
