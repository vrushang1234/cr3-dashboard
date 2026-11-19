"""T2.11 criteria 1, 2, 7 and 10 through `httpx.ASGITransport` (x2); Phase 2 route gates."""

from __future__ import annotations

import time
from collections.abc import Iterator

import pytest

from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsutil import control

# Every Phase 4 route is built; none answers 501 any more. The drag routes (T6.12): further down.
# The points routes and `goto_point` plans are built (T6.10): see the tests further down.
# The end-effector routes are built (T6.15): they answer by the specification (M6 section 9.3).
END_EFFECTOR_ROUTES = [
    ("POST", "/robots/{id}/end-effector/connect", None),
    ("POST", "/robots/{id}/end-effector/home", {"confirm_token": "x"}),
    ("POST", "/robots/{id}/end-effector/move", {"opening_permille": 500}),
    ("PUT", "/robots/{id}/end-effector/force", {"force_percent": 50}),
]


def error_of(response) -> dict:
    body = response.json()
    assert set(body) == {"error"}, body
    error = body["error"]
    assert set(error) == {"code", "message", "robot_id", "details"}, error
    assert isinstance(error["message"], str)
    assert error["message"].isascii()
    return error


# -- Phase 1 routes -----------------------------------------------------------------------------


def test_health_needs_no_token_and_names_the_instance(server: ServerRig) -> None:
    response = request(server, "GET", "/health", token=False)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["instance_id"] == server.runtime.instance_id
    assert body["sim"] is True


def test_bootstrap_lists_every_robot_with_its_descriptor(server: ServerRig) -> None:
    response = request(server, "GET", "/bootstrap")
    assert response.status_code == 200
    body = response.json()
    assert [r["id"] for r in body["robots"]] == server.robot_ids
    assert body["instance_id"] == server.runtime.instance_id
    assert body["speed_fraction_at_start"] == 0.25
    assert body["control"]["lock_grace_s"] == 5.0
    for descriptor in body["robots"]:
        assert descriptor["simulated"] is True
        assert descriptor["joint_count"] == 6
        by_name = {c["name"]: c for c in descriptor["capabilities"]}
        assert by_name["monitor"]["available"] is True
        assert by_name["power"]["implemented"] is True
        assert by_name["power"]["available"] is True
        # Phase 3 is implemented; these simulated robots have no joint limits configured, so the
        # motion capabilities are unlocked and implemented but unavailable (core.md 3.1).
        for name in ("jog", "step"):
            assert by_name[name]["implemented"] is True
            assert by_name[name]["unlocked"] is True
            assert by_name[name]["available"] is False
            assert by_name[name]["reason"] == "limits_not_configured"
        # Phase 4 (M6): points, go-to, drag mode and the gripper are implemented (T6.8, T6.9,
        # T6.11); go-to and drag need the joint limits too, the gripper an end effector, and
        # these robots configure neither (core.md 3.1).
        assert by_name["points"]["implemented"] is True
        assert by_name["points"]["available"] is True
        assert by_name["points"]["reason"] is None
        for name in ("goto", "drag"):
            assert by_name[name]["implemented"] is True
            assert by_name[name]["unlocked"] is True
            assert by_name[name]["available"] is False
            assert by_name[name]["reason"] == "limits_not_configured"
        assert by_name["gripper"]["available"] is False
        assert by_name["gripper"]["implemented"] is True
        assert by_name["gripper"]["unlocked"] is True
        assert by_name["gripper"]["reason"] == "no_end_effector"


def test_robots_and_one_robot(server: ServerRig) -> None:
    listed = request(server, "GET", "/robots").json()
    assert [r["id"] for r in listed] == server.robot_ids
    for robot_id in server.robot_ids:
        one = request(server, "GET", f"/robots/{robot_id}")
        assert one.status_code == 200
        assert one.json()["id"] == robot_id


def test_the_robots_have_independent_state(server: ServerRig) -> None:
    for robot_id in server.robot_ids:
        wait_until(
            lambda rid=robot_id: (
                request(server, "GET", f"/robots/{rid}/state").json()["state"] == "disabled"
            ),
            5.0,
        )
    # "fresh" is a verdict about the age of the last packet: on a loaded machine the first read
    # can land in a gap, so wait for the verdict (with a deadline) instead of sampling it once.
    wait_until(
        lambda: request(server, "GET", "/robots/r0/state").json()["feedback"]["fresh"] is True,
        10.0,
        "r0 feedback fresh",
    )
    body = request(server, "GET", "/robots/r0/state").json()
    assert body["robot_id"] == "r0"
    server.fakes[0].set_alarms(controller=[17])
    wait_until(
        lambda: request(server, "GET", "/robots/r0/state").json()["state"] == "error",
        5.0,
        "r0 error",
    )
    if len(server.fakes) == 2:
        assert request(server, "GET", "/robots/r1/state").json()["state"] == "disabled"
        assert request(server, "GET", "/robots/r1/state").json()["robot_id"] == "r1"


def test_alarm_refresh_is_accepted_and_asks_the_robot(server: ServerRig) -> None:
    server.fakes[0].clear_received()
    response = request(server, "POST", "/robots/r0/alarms/refresh")
    assert (response.status_code, response.json()) == (202, {"accepted": True})
    wait_until(
        lambda: any(r.name == "geterrorid" for r in server.fakes[0].received()), 2.0, "GetErrorID"
    )


def test_recording_lifecycle(server: ServerRig) -> None:
    started = request(server, "POST", "/robots/r0/recordings", json={"label": "unit"})
    assert started.status_code == 201
    name = started.json()["name"]
    again = request(server, "POST", "/robots/r0/recordings", json={})
    assert (again.status_code, error_of(again)["code"]) == (409, "already_recording")
    listing = request(server, "GET", "/robots/r0/recordings").json()
    assert listing["active"]["name"] == name
    assert name in [item["name"] for item in listing["items"]]
    busy = request(server, "DELETE", f"/robots/r0/recordings/{name}")
    assert (busy.status_code, error_of(busy)["code"]) == (409, "already_recording")
    time.sleep(0.3)
    stopped = request(server, "POST", "/robots/r0/recordings/stop")
    assert stopped.status_code == 200
    nothing = request(server, "POST", "/robots/r0/recordings/stop")
    assert (nothing.status_code, error_of(nothing)["code"]) == (409, "not_recording")
    assert request(server, "DELETE", f"/robots/r0/recordings/{name}").status_code == 204
    gone = request(server, "DELETE", f"/robots/r0/recordings/{name}")
    assert (gone.status_code, error_of(gone)["code"]) == (404, "not_found")


def test_bad_recording_label_is_a_validation_error(server: ServerRig) -> None:
    response = request(server, "POST", "/robots/r0/recordings", json={"label": "no spaces!"})
    assert response.status_code == 422
    error = error_of(response)
    assert error["code"] == "invalid_request"
    assert error["details"]["fields"]


def test_diagnostics_and_config(server: ServerRig) -> None:
    made = request(server, "POST", "/diagnostics", json={"note": "bench"})
    assert made.status_code == 201
    assert made.json()["name"].endswith(".zip")
    listing = request(server, "GET", "/diagnostics").json()
    assert made.json()["name"] in [item["name"] for item in listing]
    config = request(server, "GET", "/config")
    assert config.status_code == 200
    assert config.json()["restart_pending"] is False
    assert [r["id"] for r in config.json()["config"]["robots"]] == server.robot_ids


def test_selftest_status_and_a_run_is_refused_for_a_bad_duration(server: ServerRig) -> None:
    status = request(server, "GET", "/selftest").json()
    assert status["running"] is False
    bad = request(server, "POST", "/selftest", json={"duration_s": 5})
    assert (bad.status_code, error_of(bad)["code"]) == (422, "invalid_request")


# -- unknown things, errors ---------------------------------------------------------------------


def test_unknown_paths_and_robots_answer_with_an_error_response(server: ServerRig) -> None:
    for path in ("/nope", "/robots/r0/nope", "/robots/r0/state/extra"):
        response = request(server, "GET", path)
        assert (response.status_code, error_of(response)["code"]) == (404, "not_found"), path
    unknown = request(server, "GET", "/robots/zz/state")
    assert (unknown.status_code, error_of(unknown)["code"]) == (404, "unknown_robot")
    assert error_of(unknown)["robot_id"] == "zz"
    wrong_method = request(server, "DELETE", "/robots/r0/state")
    assert wrong_method.status_code in (404, 405)
    assert "error" in wrong_method.json()


def test_validation_errors_are_replaced_by_the_error_response_but_stop_is_lenient(
    server: ServerRig,
) -> None:
    for body in ({"fraction": "fast"}, {"fraction": 0.5, "extra": 1}, {}):
        response = request(server, "PUT", "/robots/r0/speed", json=body, client_id="c1")
        assert response.status_code in (403, 422), body  # the lock check may come first
        assert "error" in response.json()
    response = request(
        server,
        "POST",
        "/stop",
        content=b"{not json",
        headers={
            "Host": server.host_header,
            "X-CR3-Token": server.token,
            "Content-Type": "application/json",
        },
    )
    # Ruling 6: Stop is the one request that is lenient about its body; it latches regardless.
    assert response.status_code == 200
    assert all(robot["latched"] for robot in response.json()["robots"])


# -- the order of checks (session.md 1) ---------------------------------------------------------


def test_host_is_checked_before_everything(server: ServerRig) -> None:
    response = request(
        server,
        "GET",
        "/robots/zz/state",
        headers={"Host": "evil.example", "Origin": "http://evil.example", "X-CR3-Token": "bad"},
    )
    assert (response.status_code, error_of(response)["code"]) == (403, "bad_host")


def test_origin_before_token(server: ServerRig) -> None:
    response = request(
        server,
        "GET",
        "/robots/zz/state",
        headers={"Host": server.host_header, "Origin": "http://evil.example"},
    )
    assert (response.status_code, error_of(response)["code"]) == (403, "bad_origin")


def test_token_before_build_robot_and_route(server: ServerRig) -> None:
    missing = request(server, "GET", "/robots/zz/state", headers={"Host": server.host_header})
    assert (missing.status_code, error_of(missing)["code"]) == (401, "token_missing")
    wrong = request(
        server,
        "GET",
        "/robots/zz/state",
        headers={"Host": server.host_header, "X-CR3-Token": "wrong", "X-CR3-Build": "old"},
    )
    assert (wrong.status_code, error_of(wrong)["code"]) == (401, "token_invalid")


def test_build_before_robot(server: ServerRig) -> None:
    response = request(
        server,
        "GET",
        "/robots/zz/state",
        headers={"Host": server.host_header, "X-CR3-Token": server.token, "X-CR3-Build": "older"},
    )
    assert (response.status_code, error_of(response)["code"]) == (409, "build_mismatch")
    details = error_of(response)["details"]
    assert details["client_build_id"] == "older"
    assert "server_ui_build_id" in details


def test_robot_before_lock_before_body(server: ServerRig) -> None:
    """The points routes are implemented (T6.10): the robot is checked first, then the lock, and
    only the holder's body is read."""
    unknown = request(server, "POST", "/robots/zz/points", json={}, client_id="c1")
    assert (unknown.status_code, error_of(unknown)["code"]) == (404, "unknown_robot")
    not_holder = request(server, "POST", "/robots/r0/points", json={}, client_id="c1")
    assert (not_holder.status_code, error_of(not_holder)["code"]) == (403, "not_lock_holder")


def test_the_points_routes_are_built_and_change_points_only_for_the_lock_holder(
    server: ServerRig,
) -> None:
    """Phase 4 (api.md 4, M6 9.1): the points routes answer; a robot has no points at first;
    without the lock every change is refused and nothing reaches the robot."""
    server.fakes[0].clear_received()
    listed = request(server, "GET", "/robots/r0/points", client_id="c1")
    assert (listed.status_code, listed.json()) == (200, [])
    for method, path, body in (
        ("POST", "/robots/r0/points", {"name": "a"}),
        ("PATCH", "/robots/r0/points/pt1", {"name": "b"}),
        ("DELETE", "/robots/r0/points/pt1", None),
    ):
        response = request(server, method, path, json=body, client_id="nobody")
        assert (response.status_code, error_of(response)["code"]) == (403, "not_lock_holder"), (
            method,
            path,
        )
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


# -- Phase 3 and 4 routes -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "body"),
    [("/robots/{id}/drag/start", {"confirm_token": "x"}), ("/robots/{id}/drag/stop", None)],
)
def test_the_drag_routes_are_implemented_lock_routes_and_have_no_effect_without_the_lock(
    server: ServerRig, path: str, body: dict | None
) -> None:
    """Phase 4 (M6 9.2, T6.18 C1): no longer 501; check 6 refuses a client without the lock."""
    server.fakes[0].clear_received()
    response = request(server, "POST", path.format(id="r0"), json=body, client_id="c1")
    assert response.status_code == 403
    error = error_of(response)
    assert error["code"] == "not_lock_holder"
    assert error["robot_id"] == "r0"
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


@pytest.mark.parametrize(("method", "path", "body"), END_EFFECTOR_ROUTES)
def test_end_effector_routes_without_the_lock_are_403_and_have_no_effect(
    server: ServerRig, method: str, path: str, body: dict | None
) -> None:
    """A client that does not hold the lock is refused `not_lock_holder` before anything else."""
    holder_client, _welcome, _states = control(server, "holder-9d2e41c7")
    try:
        server.fakes[0].clear_received()
        response = request(server, method, path.format(id="r0"), json=body, client_id="c2")
        assert response.status_code == 403, response.text
        error = error_of(response)
        assert (error["code"], error["robot_id"]) == ("not_lock_holder", "r0")
        assert (
            "holder-9d2e41c7" not in response.text
        )  # ruling 5: the id is a secret (a label is not)
        time.sleep(0.05)
        assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}
    finally:
        holder_client.close()


@pytest.mark.parametrize(("method", "path", "body"), END_EFFECTOR_ROUTES)
def test_end_effector_routes_of_a_robot_without_one_are_409_no_end_effector(
    server: ServerRig, holder: str, method: str, path: str, body: dict | None
) -> None:
    """These robots have no end effector configured: the holder is refused `no_end_effector`
    and nothing is sent to the robot."""
    if path.endswith("/home"):  # the confirmation is redeemed before admission
        issued = request(
            server,
            "POST",
            "/robots/r0/confirmations",
            json={"action": "gripper_home"},
            client_id=holder,
        )
        # no confirmation is issued for a robot without a gripper: it is refused the same way
        assert issued.status_code == 409, issued.text
        assert error_of(issued)["code"] == "no_end_effector"
        return
    server.fakes[0].clear_received()
    response = request(server, method, path.format(id="r0"), json=body, client_id=holder)
    assert response.status_code == 409, response.text
    error = error_of(response)
    assert (error["code"], error["robot_id"]) == ("no_end_effector", "r0")
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


# -- Phase 3 routes (M5 7.2) -------------------------------------------------------------------


@pytest.fixture
def holder(server: ServerRig) -> Iterator[str]:
    """A control connection that holds the lock of every robot (the first hello gets it)."""
    client, _welcome, _states = control(server, "c1")
    try:
        yield "c1"
    finally:
        client.close()


def test_a_plan_request_with_a_malformed_body_is_422_and_has_no_effect(
    server: ServerRig, holder: str
) -> None:
    server.fakes[0].clear_received()
    response = request(
        server, "POST", "/robots/r0/plans", json={"kind": "joint_step"}, client_id=holder
    )
    assert response.status_code == 422
    assert error_of(response)["code"] == "invalid_request"
    assert error_of(response)["robot_id"] == "r0"
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


def test_a_goto_point_plan_request_for_an_unknown_point_is_404_and_has_no_effect(
    server: ServerRig, holder: str
) -> None:
    server.fakes[0].clear_received()
    body = {"kind": "goto_point", "point_id": "pt1", "path": "joint"}
    response = request(server, "POST", "/robots/r0/plans", json=body, client_id=holder)
    assert response.status_code == 404
    assert error_of(response)["code"] == "not_found"
    assert error_of(response)["robot_id"] == "r0"
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


def test_a_plan_request_without_the_lock_is_refused_by_the_lock(server: ServerRig) -> None:
    body = {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 1}
    response = request(server, "POST", "/robots/r0/plans", json=body, client_id="nobody")
    assert (response.status_code, error_of(response)["code"]) == (403, "not_lock_holder")


def test_an_unknown_plan_is_404_not_found(server: ServerRig) -> None:
    response = request(server, "GET", "/robots/r0/plans/p1", client_id="c1")
    assert (response.status_code, error_of(response)["code"]) == (404, "not_found")


def test_deleting_an_unknown_plan_is_404_not_found(server: ServerRig, holder: str) -> None:
    response = request(server, "DELETE", "/robots/r0/plans/p1", client_id=holder)
    assert (response.status_code, error_of(response)["code"]) == (404, "not_found")


def test_a_joint_limits_request_with_a_malformed_body_is_422(
    server: ServerRig, holder: str
) -> None:
    for body in ({}, {"joint_limits_deg": [[-1.0, 1.0]]}):
        response = request(
            server, "PUT", "/robots/r0/config/joint-limits", json=body, client_id=holder
        )
        assert response.status_code == 422, body
        assert error_of(response)["code"] == "invalid_request"


# -- Phase 2 routes without the lock ------------------------------------------------------------

LOCK_ROUTES = [
    ("POST", "/robots/{id}/clear-stop", None),
    ("POST", "/robots/{id}/confirmations", {"action": "enable"}),
    ("POST", "/robots/{id}/power-on", None),
    ("POST", "/robots/{id}/enable", {"confirm_token": "x"}),
    ("POST", "/robots/{id}/disable", None),
    ("POST", "/robots/{id}/clear-errors", None),
    ("PUT", "/robots/{id}/speed", {"fraction": 0.5}),
    ("POST", "/robots/{id}/external-control/acknowledge", None),
    ("PUT", "/robots/{id}/config/payload", {"mass_kg": 1.0, "center_mm": [0, 0, 0]}),
]


@pytest.mark.parametrize(("method", "path", "body"), LOCK_ROUTES)
def test_every_lock_route_is_refused_without_the_lock_and_sends_nothing(
    server: ServerRig, method: str, path: str, body: dict | None
) -> None:
    server.fakes[0].clear_received()
    response = request(server, method, path.format(id="r0"), json=body, client_id="nobody")
    assert (response.status_code, error_of(response)["code"]) == (403, "not_lock_holder")
    assert "holder_client_id" in error_of(response)["details"]
    time.sleep(0.05)
    assert {r.name for r in server.fakes[0].received()} <= {"robotmode", "geterrorid"}


def test_the_lock_routes_need_a_client_id(server: ServerRig) -> None:
    response = request(server, "POST", "/robots/r0/power-on")
    assert response.status_code in (403, 422)
    assert "error" in response.json()


def _links_up(server: ServerRig, robot_id: str) -> bool:
    state = request(server, "GET", f"/robots/{robot_id}/state").json()
    return bool(state["dashboard"]["state"] == "up" and state["feedback_link"]["state"] == "up")


def test_stop_needs_no_lock_no_client_id_and_answers_for_every_robot(server: ServerRig) -> None:
    # `sent_to_robot` is true only while both links are up (api.md 5.4); on a starved machine a
    # link may be down for a moment, so wait for the condition first. The latch is not eventual.
    for robot_id in server.robot_ids:
        wait_until(
            lambda robot_id=robot_id: _links_up(server, robot_id), 15.0, f"{robot_id} links up"
        )
    response = request(server, "POST", "/stop", json={"reason": "bench"})
    assert response.status_code == 200
    robots = response.json()["robots"]
    assert [r["robot_id"] for r in robots] == server.robot_ids
    for robot in robots:
        assert robot["latched"] is True
        assert robot["sent_to_robot"] is True
    for robot_id in server.robot_ids:
        state = request(server, "GET", f"/robots/{robot_id}/state").json()
        assert state["control"]["stop"]["latched"] is True


def test_stop_still_passes_origin_and_token(server: ServerRig) -> None:
    missing = request(server, "POST", "/stop", json={}, headers={"Host": server.host_header})
    assert (missing.status_code, error_of(missing)["code"]) == (401, "token_missing")
    bad_origin = request(
        server,
        "POST",
        "/stop",
        json={},
        headers={
            "Host": server.host_header,
            "X-CR3-Token": server.token,
            "Origin": "http://evil.example",
        },
    )
    assert (bad_origin.status_code, error_of(bad_origin)["code"]) == (403, "bad_origin")
