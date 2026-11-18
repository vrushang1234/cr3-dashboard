"""Rulings 4, 5 and 6 of BOARD.md (Phase 1 and 2 review) through the real API server."""

from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import ServerFactory
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import WsClient, control, control_states, telemetry

HOLDER_ID = "aaaa1111-0000-4000-8000-holder-secret"
VIEWER_ID = "bbbb2222-0000-4000-8000-viewer-other"
STOP_REASON_MAX = 200


def state_of(rig: ServerRig) -> dict[str, Any]:
    body: dict[str, Any] = request(rig, "GET", "/robots/r0/state").json()
    return body


def message(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": kind, "robot_id": "r0", "t_ms": time.perf_counter() * 1000.0, **fields}


# -- ruling 4: take over and the enable guard use steady angles too -------------------------------


def test_take_over_and_enable_refuse_an_arm_whose_angles_change_with_zero_reported_speeds(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=1)
    a, _welcome, _ = control(rig, "tab-a")
    b, _welcome, _ = control(rig, "tab-b")
    try:
        wait_until(lambda: state_of(rig)["control"]["at_rest"], 5.0, "at rest")
        rig.fakes[0].faults.feedback_field_overrides = {
            "qd_actual_deg_s": (0.0,) * 6,
            "qd_target_deg_s": (0.0,) * 6,
        }
        rig.fakes[0].set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        wait_until(lambda: not state_of(rig)["control"]["at_rest"], 3.0, "not at rest")
        # the enable guard refuses (nothing reaches the robot)
        token = request(
            rig, "POST", "/robots/r0/confirmations", client_id="tab-a", json={"action": "enable"}
        ).json()["token"]
        rig.fakes[0].clear_received()
        refused = request(
            rig, "POST", "/robots/r0/enable", client_id="tab-a", json={"confirm_token": token}
        )
        assert refused.status_code != 202, refused.text
        assert "enablerobot" not in [r.name for r in rig.fakes[0].received()]
        assert state_of(rig)["control"]["at_rest"] is False
        # take over refuses: the halt cannot make the arm rest, so it fails and Stop latches
        b.send(message("take_over"))
        failed = b.wait_for(
            lambda m: m["type"] == "control_state" and m.get("code") == "halt_failed",
            8.0,
            "halt_failed",
        )
        assert failed["you_hold"] is False
        assert state_of(rig)["control"]["stop"]["latched"] is True
        # steady again: at rest within the specified window
        rig.fakes[0].set_joint_speeds([0.0] * 6)
        wait_until(lambda: state_of(rig)["control"]["at_rest"], 1.5, "at rest again")
    finally:
        a.close()
        b.close()


# -- ruling 5: client ids are secrets -------------------------------------------------------------


def drain(client: WsClient, into: list[str], seconds: float) -> None:
    into.extend(json.dumps(m) for m in client.collect(seconds))


def test_no_message_event_response_or_diagnostics_file_carries_another_clients_id(
    server_factory: ServerFactory,
) -> None:
    rig = server_factory(robots=1)
    holder, _w, holder_first = control(rig, HOLDER_ID)
    holder_tel, _w = telemetry(rig, client_id=HOLDER_ID)
    viewer, _w, viewer_first = control(rig, VIEWER_ID)
    viewer_tel, _w = telemetry(rig, client_id=VIEWER_ID)
    seen: list[str] = [json.dumps(m) for m in viewer_first]
    responses: list[str] = []
    own: list[str] = [json.dumps(m) for m in holder_first]
    try:
        wait_until(lambda: state_of(rig)["control"]["at_rest"], 5.0, "at rest")
        # the holder acts: confirmation, enable, disable, release and take again, Stop
        token = request(
            rig, "POST", "/robots/r0/confirmations", client_id=HOLDER_ID, json={"action": "enable"}
        ).json()["token"]
        enabled = request(
            rig, "POST", "/robots/r0/enable", client_id=HOLDER_ID, json={"confirm_token": token}
        )
        assert enabled.status_code == 202, enabled.text
        wait_until(lambda: state_of(rig)["state"] == "enabled_idle", 8.0, "enabled_idle")
        # the viewer asks for things it may not do, and for things it may
        for path, method, body in (
            ("/robots/r0/state", "GET", None),
            ("/robots", "GET", None),
            ("/robots/r0/disable", "POST", None),
            ("/robots/r0/confirmations", "POST", {"action": "enable"}),
        ):
            kwargs = {"json": body} if body is not None else {}
            response = request(rig, method, path, client_id=VIEWER_ID, **kwargs)
            responses.append(response.text)
        viewer.send(message("lock_request"))
        drain(viewer, seen, 0.8)
        drain(viewer_tel, seen, 0.5)
        own.extend(json.dumps(m) for m in holder.collect(0.3))
        disabled = request(rig, "POST", "/robots/r0/disable", client_id=HOLDER_ID)
        assert disabled.status_code == 202, disabled.text
        wait_until(lambda: state_of(rig)["state"] == "disabled", 8.0, "disabled")
        holder.send(message("lock_release"))
        drain(viewer, seen, 0.5)
        holder.send(message("lock_request"))
        responses.append(request(rig, "POST", "/stop", client_id=HOLDER_ID, json={}).text)
        drain(viewer, seen, 0.8)
        drain(viewer_tel, seen, 0.5)
        own.extend(json.dumps(m) for m in holder.collect(0.3))
        # events as a REST client or a late joiner gets them (a fresh telemetry hello replays)
        late, _w = telemetry(rig, client_id=VIEWER_ID)
        try:
            drain(late, seen, 1.0)
        finally:
            late.close()
        # the diagnostics bundle the viewer asks for
        stored = request(rig, "POST", "/diagnostics", client_id=VIEWER_ID, json={"note": "x"})
        assert stored.status_code == 201, stored.text
        responses.append(stored.text)
        responses.append(request(rig, "GET", "/diagnostics", client_id=VIEWER_ID).text)
        bundle = Path(stored.json()["path"])
        with zipfile.ZipFile(bundle) as archive:
            leaks = [n for n in archive.namelist() if HOLDER_ID.encode() in archive.read(n)]
        assert leaks == [], f"the holder's id is in the diagnostics bundle: {leaks}"
    finally:
        for client in (holder, holder_tel, viewer, viewer_tel):
            client.close()
    assert seen, "the viewer received nothing, so the check proves nothing"
    assert not [text for text in seen if HOLDER_ID in text]
    assert not [text for text in responses if HOLDER_ID in text]
    # the holder sees its own id
    assert any(f'"holder_client_id": "{HOLDER_ID}"' in text for text in own)
    states = control_states(json.loads(text) for text in own if '"control_state"' in text)  # type: ignore[arg-type]
    assert states["r0"]["you_hold"] is True


# -- ruling 6: Stop is lenient about its body -----------------------------------------------------

JSON_TYPE = {"Content-Type": "application/json"}
STOP_BODIES: dict[str, bytes] = {
    "invalid_bytes": b"\xff\xfe\x00{{{",
    "not_json": b"{not json",
    "empty_body": b"",
    "reason_too_long": json.dumps({"reason": "R" * STOP_REASON_MAX + "TAIL" * 50}).encode(),
    "unknown_fields": json.dumps({"reason": "ok", "extra": 1, "nested": {"a": [1]}}).encode(),
    "array_body": b"[1, 2, 3]",
    "string_body": b'"stop"',
    "number_body": b"7",
    "null_body": b"null",
    "reason_wrong_type": b'{"reason": 12}',
}


@pytest.mark.parametrize("name", list(STOP_BODIES))
def test_stop_latches_whatever_the_body_holds(server_factory: ServerFactory, name: str) -> None:
    rig = server_factory(robots=2)
    response = request(
        rig,
        "POST",
        "/stop",
        content=STOP_BODIES[name],
        headers={"Host": rig.host_header, "X-CR3-Token": rig.token, **JSON_TYPE},
    )
    assert response.status_code == 200, response.text
    assert [(r["robot_id"], r["latched"]) for r in response.json()["robots"]] == [
        ("r0", True),
        ("r1", True),
    ]
    for robot_id in rig.robot_ids:
        stop = request(rig, "GET", f"/robots/{robot_id}/state").json()["control"]["stop"]
        assert stop["latched"] is True
    events, _ = rig.runtime.registry.events.since(0, limit=5000)
    assert not [
        e for e in events if "TAIL" in json.dumps(dict(e.data), default=str) or "TAIL" in e.message
    ]


def test_stop_without_a_content_type_latches(server_factory: ServerFactory) -> None:
    rig = server_factory(robots=1)
    response = request(
        rig,
        "POST",
        "/stop",
        content=b"junk",
        headers={"Host": rig.host_header, "X-CR3-Token": rig.token},
    )
    assert response.status_code == 200, response.text
    assert state_of(rig)["control"]["stop"]["latched"] is True
