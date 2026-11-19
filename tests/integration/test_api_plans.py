"""T5.11 (M5 section 7.2): plan routes, plan tokens at `motion_start`, the joint-limits route.

`POST/GET/DELETE /robots/{id}/plans`, `PUT /robots/{id}/config/joint-limits` with every validation
error, and the reasons for which a plan is void when a `motion_start` redeems it (`session.md` 7).
REST goes through `httpx.AsyncClient` with `httpx.ASGITransport`; the sockets are real.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.config import load_config
from tests.conftest import ServerFactory
from tests.motionutil import START, limits_for
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import (
    Tab,
    enable_robot,
    plan_through_the_route,
    post,
    server_extra,
    server_fake,
)

STEP = {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 5}
CODE = "invalid_request"


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


@pytest.fixture
def one(server_factory: ServerFactory) -> ServerRig:
    return server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())


def two_tabs(rig: ServerRig, tabs: list[Tab]) -> tuple[Tab, Tab]:
    a, b = Tab(rig, "tab-a"), Tab(rig, "tab-b")
    tabs.extend([a, b])
    return a, b


def error_of(response: Any) -> dict[str, Any]:
    body: dict[str, Any] = response.json()["error"]
    return body


# -- POST /plans ---------------------------------------------------------------------------------


def test_a_step_is_planned_with_202_and_polled_until_ready(one: ServerRig, tabs: list[Tab]) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    response = post(one, "/robots/r0/plans", "tab-a", json=STEP)
    assert response.status_code == 202
    plan = response.json()
    assert set(plan) == {
        "plan_id", "robot_id", "kind", "request", "status", "run_mode", "progress",
        "expires_in_s", "summary", "refusal", "void_reason",
    }  # fmt: skip
    assert plan["status"] in ("planning", "ready")
    assert plan["kind"] == "cartesian_step"
    assert plan["robot_id"] == "r0"
    assert plan["run_mode"] == "click"
    assert plan["request"] == {**STEP, "step": 5.0}
    assert len(plan["plan_id"]) >= 24  # secrets.token_urlsafe(24)
    final = plan_through_the_route(one, "tab-a")
    assert final["status"] == "ready"
    assert final["progress"] == 1.0
    assert 0 < final["expires_in_s"] <= 60.0
    assert final["summary"]["tool_travel_mm"] == pytest.approx(5.0, abs=0.05)
    assert final["refusal"] is None
    # a second tab may read it (no lock needed) and gets the same plan
    again = request(one, "GET", f"/robots/r0/plans/{final['plan_id']}", client_id="tab-b")
    assert again.status_code == 200
    assert again.json()["plan_id"] == final["plan_id"]
    assert again.json()["status"] == "ready"
    a.check_one_answer_and_one_end()


@pytest.mark.parametrize(
    ("body", "path"),
    [
        ({**STEP, "step": 3}, "cartesian_step"),
        ({**STEP, "axis": "rx", "step": 10}, "cartesian_step"),
        ({**STEP, "axis": "rz", "step": 2}, "cartesian_step"),
        ({**STEP, "frame": "world"}, "cartesian_step.frame"),
        ({**STEP, "axis": "w"}, "cartesian_step.axis"),
        ({**STEP, "direction": 0}, "cartesian_step.direction"),
        ({**STEP, "direction": 2}, "cartesian_step.direction"),
        ({k: v for k, v in STEP.items() if k != "step"}, "cartesian_step.step"),
        ({**STEP, "extra": 1}, "cartesian_step.extra"),
        ({"kind": "nope"}, "body"),
        ({}, "body"),
        ({**STEP, "step": -5}, "cartesian_step"),
        ({**STEP, "step": 0}, "cartesian_step"),
    ],
    ids=[
        "step-3mm", "rx-10deg", "rz-2deg", "frame", "axis", "direction-0", "direction-2",
        "no-step", "extra-field", "kind", "empty", "negative", "zero",
    ],
)  # fmt: skip
def test_every_malformed_plan_request_is_invalid_request_with_the_field(
    one: ServerRig, tabs: list[Tab], body: dict[str, Any], path: str
) -> None:
    two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    response = post(one, "/robots/r0/plans", "tab-a", json=body)
    assert response.status_code == 422
    error = error_of(response)
    assert error["code"] == CODE
    assert error["robot_id"] == "r0"
    assert any(f["path"] == path for f in error["details"]["fields"]), error["details"]
    # nothing was planned and nothing was sent to the robot
    assert [
        r for r in one.fakes[0].received() if r.name in ("positivesolution", "inversesolution")
    ] == []


def test_a_body_that_is_not_json_or_is_missing_is_invalid_request(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    for kwargs in ({"content": b"not json"}, {"content": b""}, {"content": b"[1, 2]"}):
        response = post(one, "/robots/r0/plans", "tab-a", **kwargs)
        assert response.status_code == 422, kwargs
        assert error_of(response)["code"] == CODE


def test_a_goto_plan_for_an_unknown_point_is_not_found_and_sends_nothing(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """T6.10: the route plans a go-to now; a point that is not stored is `404 not_found`."""
    two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    one.fakes[0].clear_received()
    response = post(
        one,
        "/robots/r0/plans",
        "tab-a",
        json={"kind": "goto_point", "point_id": "p", "path": "joint"},
    )
    assert response.status_code == 404
    assert error_of(response)["code"] == "not_found"
    assert [
        r for r in one.fakes[0].received() if r.name in ("positivesolution", "inversesolution")
    ] == []


def test_planning_needs_the_lock_a_robot_and_a_state_that_allows_it(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    # the arm is disabled: the core's state table refuses
    refused = post(one, "/robots/r0/plans", "tab-a", json=STEP)
    assert refused.status_code == 409
    assert error_of(refused)["code"] == "state_refused"
    enable_robot(one, "tab-a")
    not_holder = post(one, "/robots/r0/plans", "tab-b", json=STEP)
    assert not_holder.status_code == 403
    assert error_of(not_holder)["code"] == "not_lock_holder"
    unknown = post(one, "/robots/nobody/plans", "tab-a", json=STEP)
    assert unknown.status_code == 404
    assert error_of(unknown)["code"] == "unknown_robot"
    no_client = request(one, "POST", "/robots/r0/plans", json=STEP)
    assert 400 <= no_client.status_code < 500  # no X-CR3-Client: nobody holds the lock
    no_token = request(one, "POST", "/robots/r0/plans", json=STEP, token=False)
    assert 400 <= no_token.status_code < 500


def test_planning_without_joint_limits_is_refused_limits_not_configured(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=1, fake_config=server_fake(None), robot_extra=server_extra(None))
    a = Tab(rig, "tab-a")
    tabs.append(a)
    wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 6.0, "at rest")
    token = post(rig, "/robots/r0/confirmations", "tab-a", json={"action": "enable"}).json()[
        "token"
    ]
    post(rig, "/robots/r0/enable", "tab-a", json={"confirm_token": token})
    wait_until(
        lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "enabled_idle", 8.0
    )
    response = post(rig, "/robots/r0/plans", "tab-a", json=STEP)
    assert response.status_code == 409
    assert error_of(response)["code"] == "limits_not_configured"


# -- GET and DELETE ------------------------------------------------------------------------------


def test_an_unknown_plan_is_not_found_and_a_deleted_one_is_void_other_action(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    missing = request(one, "GET", "/robots/r0/plans/nope", client_id="tab-a")
    assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")
    missing = request(one, "DELETE", "/robots/r0/plans/nope", client_id="tab-a")
    assert (missing.status_code, error_of(missing)["code"]) == (404, "not_found")
    plan = plan_through_the_route(one, "tab-a")
    pid = plan["plan_id"]
    # deleting needs the lock
    refused = request(one, "DELETE", f"/robots/r0/plans/{pid}", client_id="tab-b")
    assert (refused.status_code, error_of(refused)["code"]) == (403, "not_lock_holder")
    assert (
        request(one, "GET", f"/robots/r0/plans/{pid}", client_id="tab-a").json()["status"]
        == "ready"
    )
    deleted = request(one, "DELETE", f"/robots/r0/plans/{pid}", client_id="tab-a")
    assert deleted.status_code == 204
    assert deleted.content == b""
    after = request(one, "GET", f"/robots/r0/plans/{pid}", client_id="tab-a").json()
    assert (after["status"], after["void_reason"]) == ("void", "other_action")
    again = request(one, "DELETE", f"/robots/r0/plans/{pid}", client_id="tab-a")
    assert again.status_code == 404  # already void: nothing to delete
    unknown_robot = request(one, "GET", f"/robots/nobody/plans/{pid}", client_id="tab-a")
    assert unknown_robot.status_code == 404


def test_a_plan_of_one_robot_is_not_found_under_another(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    a = Tab(rig, "tab-a")
    tabs.append(a)
    enable_robot(rig, "tab-a", "r0")
    plan = plan_through_the_route(rig, "tab-a", robot_id="r0")
    other = request(rig, "GET", f"/robots/r1/plans/{plan['plan_id']}", client_id="tab-a")
    assert other.status_code == 404


# -- plan tokens at motion_start (session.md 7) --------------------------------------------------


def run_message(a: Tab, plan_id: str) -> tuple[str, dict[str, Any]]:
    motion_id = a.start_plan(plan_id)
    wait_until(lambda: a.motion_states(motion_id) != [], 4.0, "an answer")
    return motion_id, a.motion_states(motion_id)[0]


def test_a_ready_plan_runs_once_and_arrives_and_then_it_is_void_used(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    plan = plan_through_the_route(one, "tab-a")
    before = one.fakes[0].snapshot().tool_pose
    motion_id, answer = run_message(a, plan["plan_id"])
    assert answer["status"] == "started"
    ended = a.wait_motion(motion_id, "ended", 8.0)
    assert ended["end_reason"] == "arrived"
    wait_until(lambda: one.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
    assert one.fakes[0].snapshot().tool_pose[0] - before[0] == pytest.approx(5.0, abs=0.05)
    done = request(one, "GET", f"/robots/r0/plans/{plan['plan_id']}", client_id="tab-a").json()
    assert done["status"] == "done"
    _second_id, second = run_message(a, plan["plan_id"])
    assert (second["status"], second["code"]) == ("refused", "plan_void")
    assert "used" in second["message"]
    a.check_one_answer_and_one_end()


def test_a_plan_asked_for_by_another_client_is_void_other_client(
    one: ServerRig, tabs: list[Tab]
) -> None:
    _a, b = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    plan = plan_through_the_route(one, "tab-a")
    b.lock_message("take_over")
    wait_until(b.holds, 6.0, "tab-b to hold the lock")
    _motion_id, answer = run_message(b, plan["plan_id"])
    assert (answer["status"], answer["code"]) == ("refused", "plan_void")
    assert "other_client" in answer["message"]
    b.check_one_answer_and_one_end()


def test_a_plan_is_void_arm_moved_when_the_arm_moved_more_than_a_tenth_of_a_degree(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    limits = limits_for(5, 1, 0.3)
    rig = server_factory(
        robots=1, fake_config=server_fake(limits), robot_extra=server_extra(limits)
    )
    a = Tab(rig, "tab-a")
    tabs.append(a)
    enable_robot(rig, "tab-a")
    plan = plan_through_the_route(rig, "tab-a")
    jog = a.start_jog(5, 1)  # 0.3 deg of J5, ends by itself at the limit
    a.wait_motion(jog, "started")
    beats = a.heartbeats(jog)
    a.wait_motion(jog, "ended", 6.0)
    beats.set()
    assert rig.fakes[0].snapshot().joints_deg[4] - START[4] > 0.25
    wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 4.0, "at rest")
    time.sleep(0.2)
    _motion_id, answer = run_message(a, plan["plan_id"])
    assert (answer["status"], answer["code"]) == ("refused", "plan_void")
    assert "arm_moved" in answer["message"]
    a.check_one_answer_and_one_end()


def test_a_session_reset_makes_a_plan_void(one: ServerRig, tabs: list[Tab]) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    plan = plan_through_the_route(one, "tab-a")
    assert post(one, "/robots/r0/disable", "tab-a").status_code == 202
    wait_until(lambda: request(one, "GET", "/robots/r0/state").json()["state"] == "disabled", 6.0)
    wait_until(
        lambda: request(one, "GET", "/robots/r0/state").json()["control"]["operation"] is None, 6.0
    )
    enable_robot(one, "tab-a")
    _motion_id, answer = run_message(a, plan["plan_id"])
    assert (answer["status"], answer["code"]) == ("refused", "plan_void")
    assert "session_reset" in answer["message"] or "unknown" in answer["message"]
    a.check_one_answer_and_one_end()


def test_a_deleted_or_unknown_plan_is_void(one: ServerRig, tabs: list[Tab]) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    plan = plan_through_the_route(one, "tab-a")
    assert (
        request(one, "DELETE", f"/robots/r0/plans/{plan['plan_id']}", client_id="tab-a").status_code
        == 204
    )
    _, answer = run_message(a, plan["plan_id"])
    assert (answer["status"], answer["code"]) == ("refused", "plan_void")
    assert "other_action" in answer["message"]
    _, unknown = run_message(a, "not-a-plan")
    assert (unknown["status"], unknown["code"]) == ("refused", "plan_void")
    assert "unknown" in unknown["message"]
    # the arm never moved
    assert one.fakes[0].snapshot().servoj_total == 0


def test_a_refused_plan_has_no_token_and_cannot_be_run(one: ServerRig, tabs: list[Tab]) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    # the orientation convention is not verified: a tool-frame step is refused
    plan = plan_through_the_route(one, "tab-a", frame="tool", axis="x", step=5)
    assert plan["status"] == "refused"
    assert plan["refusal"]["code"] == "orientation_unverified"
    assert plan["expires_in_s"] is None
    _, answer = run_message(a, plan["plan_id"])
    assert (answer["status"], answer["code"]) == ("refused", "plan_void")
    assert one.fakes[0].snapshot().servoj_total == 0


# -- PUT /config/joint-limits --------------------------------------------------------------------

LIMITS = [
    [-120.0, 120.0],
    [-70.0, 70.0],
    [-130.0, 130.0],
    [-140.0, 140.0],
    [-100.0, 100.0],
    [-90.0, 90.0],
]


def put(rig: ServerRig, client_id: str, body: Any = None, **kwargs: Any) -> Any:
    if body is not None:
        kwargs["json"] = body
    return request(rig, "PUT", "/robots/r0/config/joint-limits", client_id=client_id, **kwargs)


def saved_limits(rig: ServerRig) -> Any:
    config = load_config(rig.runtime.options.config_path)
    return config.robots[0].joint_limits_deg


def test_valid_limits_are_validated_saved_with_a_backup_and_take_effect_at_the_next_start(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a, _ = two_tabs(one, tabs)
    enable_robot(one, "tab-a")
    config_path = one.runtime.options.config_path
    assert saved_limits(one) is not None
    response = put(one, "tab-a", {"joint_limits_deg": LIMITS})
    assert response.status_code == 200
    body = response.json()
    assert body["saved"] is True
    assert body["restart_required"] is True
    assert body["backup_path"] is not None
    assert one.data_dir in Path(body["backup_path"]).parents
    assert saved_limits(one) == tuple(tuple(pair) for pair in LIMITS)
    assert config_path.exists()
    # a second save backs up the first one
    second = put(one, "tab-a", {"joint_limits_deg": [[-110.0, 110.0], *LIMITS[1:]]})
    assert second.status_code == 200
    assert second.json()["backup_path"] != body["backup_path"]
    # the page learns of it: a `config` event, and the config view says a restart is pending
    events, _ = one.runtime.registry.events.since(0, limit=5000)
    saved = [e for e in events if e.kind == "config" and e.data.get("section") == "joint_limits"]
    assert len(saved) == 2
    assert saved[0].data["what"] == "saved"
    assert request(one, "GET", "/config", client_id="tab-a").json()["restart_pending"] is True
    # the running server still uses the limits it started with: a jog goes on as before
    motion_id = a.start_jog(1, 1)
    assert a.wait_motion(motion_id, "started")["code"] is None
    a.stop_motion(motion_id)
    a.wait_motion(motion_id, "ended")


@pytest.mark.parametrize(
    ("bad", "problem"),
    [
        (LIMITS[:5], "needs 6"),
        ([*LIMITS, [-1.0, 1.0]], "needs 6"),
        ([[-150.0, 150.0, 3.0], *LIMITS[1:]], "at most 2"),
        ([[-150.0], *LIMITS[1:]], "at least 2"),
        ([[10.0, 10.0], *LIMITS[1:]], "must be below"),
        ([[50.0, -50.0], *LIMITS[1:]], "must be below"),
        ([*LIMITS[:2], [-170.0, 170.0], *LIMITS[3:]], "outside the model's ceiling"),
        ([[-400.0, 400.0], *LIMITS[1:]], "outside the model's ceiling"),
        ([["a", "b"], *LIMITS[1:]], "valid number"),
        ([[None, 5.0], *LIMITS[1:]], "valid number"),
        ("limits", "valid array"),
        (None, "valid array"),
        ([], "needs 6"),
    ],
    ids=[
        "five-pairs", "seven-pairs", "three-numbers", "one-number", "equal", "reversed",
        "j3-ceiling", "j1-ceiling", "text", "null", "string", "null-list", "empty",
    ],
)  # fmt: skip
def test_every_invalid_limit_list_is_invalid_request_and_changes_nothing(
    one: ServerRig, tabs: list[Tab], bad: Any, problem: str
) -> None:
    two_tabs(one, tabs)
    before = one.runtime.options.config_path.read_text(encoding="utf-8")
    backups_before = (
        sorted((one.data_dir / "backups").rglob("*")) if (one.data_dir / "backups").exists() else []
    )
    response = put(one, "tab-a", {"joint_limits_deg": bad})
    assert response.status_code == 422, response.text
    error = error_of(response)
    assert error["code"] == CODE
    assert problem in str(error["details"]["fields"]), error["details"]
    assert one.runtime.options.config_path.read_text(encoding="utf-8") == before
    backups_after = (
        sorted((one.data_dir / "backups").rglob("*")) if (one.data_dir / "backups").exists() else []
    )
    assert backups_after == backups_before


def test_the_limits_route_needs_the_lock_a_body_and_a_robot(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    before = one.runtime.options.config_path.read_text(encoding="utf-8")
    refused = put(one, "tab-b", {"joint_limits_deg": LIMITS})
    assert (refused.status_code, error_of(refused)["code"]) == (403, "not_lock_holder")
    for kwargs in ({"json": {}}, {"content": b"{{"}, {"content": b""}):
        response = request(
            one, "PUT", "/robots/r0/config/joint-limits", client_id="tab-a", **kwargs
        )
        assert response.status_code == 422, kwargs
        assert error_of(response)["code"] == CODE
    unknown = request(
        one,
        "PUT",
        "/robots/nobody/config/joint-limits",
        client_id="tab-a",
        json={"joint_limits_deg": LIMITS},
    )
    assert (unknown.status_code, error_of(unknown)["code"]) == (404, "unknown_robot")
    assert one.runtime.options.config_path.read_text(encoding="utf-8") == before
