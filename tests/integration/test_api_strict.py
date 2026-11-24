"""Rulings 97 and 103(d) end to end: a wrong-typed value is refused, nothing reaches the robot.

REST: every route with a request body (enumerated from `backend/api/openapi.json`), every field of
every model it takes, each replaced by a value of the wrong type: `invalid_request` naming the
field; the fake robot received no command that writes, and no state changed.
WebSocket: the same for every message model; a frame that is not JSON (`NaN`, `Infinity`) closes
the socket with 4400.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from websockets.exceptions import ConnectionClosed

from tests.apistrict import (
    SAMPLES,
    WS_CONTROL,
    WS_TELEMETRY,
    cases,
    dotted,
)
from tests.conftest import ServerFactory
from tests.serverutil import ServerRig, request
from tests.wsutil import WsClient, control, open_ws, telemetry

OPENAPI = Path(__file__).resolve().parents[2] / "backend" / "api" / "openapi.json"
BASE = "/api/v1"
# Commands that only read; anything else the fake receives would be a write to the robot.
READS = ("get", "robotmode")
# Capabilities of a later phase: the route says so before it reads the body.
# Texts that are not a number a float can hold: a frame with one closes the socket (4400), like
# `NaN` and `Infinity` (ruling 103(d), extended by ruling 115(f) to `1e400`).
NOT_JSON = ("NaN", "Infinity", "-Infinity", "1e999", "-1e999")


def _models_of(schema: Any, components: dict[str, Any]) -> set[str]:
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str):
                name = ref.rsplit("/", 1)[-1]
                if name in SAMPLES:
                    found.add(name)
                else:
                    walk(components[name])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(schema)
    return found


def rest_routes() -> list[tuple[str, str, str]]:
    """(method, path, model name) for every body of every route in the schema."""
    document = json.loads(OPENAPI.read_text(encoding="utf-8"))
    out: list[tuple[str, str, str]] = []
    for path, operations in document["paths"].items():
        for method, operation in operations.items():
            body = operation.get("requestBody") if isinstance(operation, dict) else None
            if body:
                for name in sorted(_models_of(body, document["components"]["schemas"])):
                    out.append((method.upper(), path.removeprefix(BASE), name))
    return out


# `POST /stop` does not read its body at all (api.md: accepted in every state, from any client), so
# a wrong-typed `reason` is not refused there; ruling 97 does not say whether that is intended.
# Sending it here would latch Stop on the robot, so it is left to the report (see the unit test).
ROUTES = [r for r in rest_routes() if r[1] != "/stop"]


def writes(rig: ServerRig) -> list[str]:
    return [
        c.name
        for fake in rig.fakes
        for c in fake.received()
        if not c.name.lower().startswith(READS)
    ]


def state_of(rig: ServerRig) -> dict[str, Any]:
    out: dict[str, Any] = {"config": rig.runtime.options.config_path.read_bytes()}
    for robot_id in rig.robot_ids:
        snap = rig.runtime.registry.snapshot(robot_id)
        out[robot_id] = (snap.state, snap.control.speed_fraction, snap.control.motion)
    out["files"] = sorted(
        str(p.relative_to(rig.data_dir))
        for p in rig.data_dir.rglob("*")
        if p.is_file() and "log" not in p.parts[len(rig.data_dir.parts) :]
    )
    return out


def test_the_schema_lists_every_request_model_it_takes() -> None:
    assert len(ROUTES) >= 16
    assert {name for _m, _p, name in ROUTES} >= {
        "JointLimitsRequest",
        "SpeedRequest",
        "PayloadInfo",
        "GotoPointRequest",
        "CartesianStepRequest",
        "SimControl",
    }


@pytest.mark.parametrize(("method", "template", "name"), ROUTES, ids=str)
def test_a_rest_body_of_the_wrong_type_is_refused_and_changes_nothing(
    server_factory: ServerFactory, method: str, template: str, name: str
) -> None:
    rig = server_factory(robots=1)
    holder, _welcome, _states = control(rig, "tab-a")  # the first tab holds the lock of r0
    path = template.replace("{id}", "r0").replace("{point_id}", "p1")
    for fake in rig.fakes:
        fake.clear_received()
    before = state_of(rig)
    gated = 0
    tried = 0
    for field_path, what, _text, body in cases(name, only_first_of_lists=True):
        response = request(
            rig,
            method,
            path,
            content=body,
            headers={**rig.headers("tab-a"), "Content-Type": "application/json"},
        )
        tried += 1
        error = response.json()["error"]
        if template.startswith("/sim/") and error["code"] == "not_found":
            gated += 1  # the simulator's control route exists only for a server run by `sim`
            continue
        if error["code"] in ("phase_locked", "not_implemented"):
            gated += 1
            continue
        assert error["code"] == "invalid_request", (field_path, what, response.text)
        assert response.status_code in (400, 422), (field_path, what, response.status_code)
        named = [f["path"] for f in error["details"]["fields"]]
        if field_path == ("kind",):  # the tag of a union: the error is about the body as a whole
            named.append(str(field_path[0]))
        assert any(str(field_path[0]) in p.split(".") for p in named), (field_path, what, named)
    assert tried > 0
    # A route that answers "later phase" before it reads its body is only allowed for the
    # capabilities of Phase 4 (points, drag, end-effector); the model is covered in the unit test.
    assert gated in (0, tried), (template, gated, tried)
    if gated:
        assert any(word in template for word in ("points", "drag", "end-effector", "/sim/")), (
            template
        )
    holder.close()
    assert writes(rig) == []
    assert state_of(rig) == before


def test_the_speed_fraction_true_and_the_joint_limits_through_the_routes(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=1)
    holder, _welcome, _states = control(rig, "tab-a")
    rig.fakes[0].clear_received()
    before = state_of(rig)
    as_json = {**rig.headers("tab-a"), "Content-Type": "application/json"}
    speed = request(rig, "PUT", "/robots/r0/speed", content='{"fraction": true}', headers=as_json)
    assert speed.json()["error"]["code"] == "invalid_request"
    limits = request(
        rig,
        "PUT",
        "/robots/r0/config/joint-limits",
        content=json.dumps({"joint_limits_deg": [["-150", 150.0]] * 6}),
        headers=as_json,
    )
    assert limits.json()["error"]["code"] == "invalid_request"
    holder.close()
    assert writes(rig) == []
    assert state_of(rig) == before


# -- WebSocket -----------------------------------------------------------------------------------


def refusal_of(client: WsClient) -> tuple[str, Any]:
    """('error' | 'refused', code) for the answer to a malformed message, or ('closed', code)."""
    deadline_s = 4.0
    try:
        message = client.wait_for(
            lambda m: (
                m["type"] == "error"
                or (m["type"] == "motion_state" and m.get("status") == "refused")
            ),
            deadline_s,
            "a refusal",
        )
    except ConnectionClosed:
        return "closed", client.closed_code
    return str(message["type"]), message.get("code")


@pytest.mark.parametrize("name", [n for n in WS_CONTROL if n != "ControlHello"])
def test_a_control_message_of_the_wrong_type_is_refused_as_malformed(
    server_factory: ServerFactory, name: str
) -> None:
    rig = server_factory(robots=1)
    client, _welcome, _states = control(rig)
    try:
        rig.fakes[0].clear_received()
        before = state_of(rig)
        for field_path, what, text, body in cases(name):
            if text in NOT_JSON:
                continue  # not a number the server can read; the tests below
            client.send_raw(body)
            kind, code = refusal_of(client)
            assert (kind, code) in (("error", "bad_message"), ("motion_state", "bad_message")), (
                dotted(field_path),
                what,
                kind,
                code,
            )
        client.send({"type": "ping", "n": 99, "t_ms": 1000.0})
        client.wait_for(lambda m: m["type"] == "pong", 3.0, "the socket still works")
        assert writes(rig) == []
        assert state_of(rig) == before
    finally:
        client.close()


@pytest.mark.parametrize("name", ["ControlHello", "TelemetryHello"])
def test_a_hello_of_the_wrong_type_is_refused(server_factory: ServerFactory, name: str) -> None:
    rig = server_factory(robots=1)
    path = "/ws/control" if name == "ControlHello" else "/ws/telemetry"
    for field_path, what, text, body in cases(name):
        client = open_ws(rig, path)
        try:
            # the sample's token is the server's own, so that the token is not what is refused
            client.send_raw(body.replace('"token": "t"', json.dumps({"token": rig.token})[1:-1]))
            if text in ("NaN", "Infinity", "-Infinity"):
                assert client.wait_closed(4.0) == 4400, (dotted(field_path), what)
                continue
            kind, code = refusal_of(client)
            # The token is judged before the form of the message (ruling 189(f), 187(e)): a hello
            # whose token is missing or not a string, and a first message that is not a hello,
            # close 4401; any other wrong type is a malformed hello, 4400.
            expected = 4401 if field_path in (("token",), ("type",)) else 4400
            assert (kind, code) == ("closed", expected), (dotted(field_path), what, kind, code)
            # whatever the answer, the client was not welcomed
            assert not any(m["type"] == "welcome" for m in client.backlog)
        finally:
            client.close()
    assert writes(rig) == []


def test_a_telemetry_subscribe_of_the_wrong_type_is_refused(server_factory: ServerFactory) -> None:
    rig = server_factory(robots=1)
    client, _welcome = telemetry(rig)
    try:
        for field_path, what, text, body in cases("TelemetrySubscribe"):
            if text in ("NaN", "Infinity", "-Infinity"):
                continue
            client.send_raw(body)
            kind, code = refusal_of(client)
            assert (kind, code) == ("error", "bad_message"), (dotted(field_path), what)
    finally:
        client.close()


@pytest.mark.parametrize("name", [*WS_CONTROL, *WS_TELEMETRY])
def test_a_frame_with_nan_or_infinity_closes_the_socket_with_4400(
    server_factory: ServerFactory, name: str
) -> None:
    rig = server_factory(robots=1)
    path = "/ws/telemetry" if name in WS_TELEMETRY else "/ws/control"
    number_cases = [c for c in cases(name) if c[2] in ("NaN", "Infinity", "1e999")]
    if not number_cases:
        pytest.skip("the message has no number")
    for field_path, what, _text, body in number_cases[:3]:
        if name in ("ControlHello", "TelemetryHello"):
            client = open_ws(rig, path)
        elif name in WS_TELEMETRY:
            client, _w = telemetry(rig)
        else:
            client, _w, _s = control(rig, settle_s=0.0)
        try:
            client.send_raw(body)
            assert client.wait_closed(4.0) == 4400, (dotted(field_path), what)
        finally:
            client.close()
    assert writes(rig) == []


# A number too large for a float (ruling 115(f)): the frame is not JSON the server can read.
TOO_BIG_FRAMES = {
    "1e999": '{"type": "ping", "n": 1, "t_ms": 1e999}',
    "-1e999": '{"type": "ping", "n": 1, "t_ms": -1e999}',
    "nested in an object": '{"type": "ping", "n": 1, "t_ms": 1.5, "extra": {"deep": 1e999}}',
    "nested in an array": '{"type": "ping", "n": 1, "t_ms": 1.5, "extra": [1, 1e999]}',
    "nested in both": '{"type": "ping", "n": 1, "t_ms": 1.5, "x": [{"y": [-1e999]}]}',
    "a big exponent": '{"type": "ping", "n": 1, "t_ms": 1.5, "extra": 1E+400}',
    "in an array frame": "[1e999]",
}


@pytest.mark.parametrize("frame", list(TOO_BIG_FRAMES), ids=str)
def test_a_control_frame_with_a_number_too_big_for_a_float_closes_the_socket_with_4400(
    server_factory: ServerFactory, frame: str
) -> None:
    rig = server_factory(robots=1)
    client, _welcome, _states = control(rig, settle_s=0.0)
    try:
        rig.fakes[0].clear_received()
        client.send_raw(TOO_BIG_FRAMES[frame])
        assert client.wait_closed(4.0) == 4400, frame
    finally:
        client.close()
    assert writes(rig) == []


@pytest.mark.parametrize("frame", list(TOO_BIG_FRAMES)[:6], ids=str)
def test_a_telemetry_frame_with_a_number_too_big_for_a_float_closes_the_socket_with_4400(
    server_factory: ServerFactory, frame: str
) -> None:
    rig = server_factory(robots=1)
    client, _welcome = telemetry(rig)
    big = TOO_BIG_FRAMES[frame].replace('"type": "ping"', '"type": "subscribe"')
    try:
        client.send_raw(big)
        assert client.wait_closed(4.0) == 4400, frame
    finally:
        client.close()


@pytest.mark.parametrize("text", ["1.5e3", "2.5E+3", "1500e0", "15e2"])
def test_a_number_with_an_exponent_that_fits_still_parses(
    server_factory: ServerFactory, text: str
) -> None:
    """The control case: 1.5e3 is 1500, an ordinary `t_ms`; the socket stays open and answers."""
    rig = server_factory(robots=1)
    client, _welcome, _states = control(rig, settle_s=0.0)
    try:
        client.send_raw('{"type": "ping", "n": 77, "t_ms": ' + text + "}")
        pong = client.wait_for(lambda m: m["type"] == "pong" and m.get("n") == 77, 3.0, "a pong")
        assert pong["n"] == 77
    finally:
        client.close()
