"""M6 section 9.1 (T6.10): `POST /robots/{id}/plans` with a `goto_point` request, and the phase lock
of the Phase 4 routes (ruling 117(f)).

A go-to plan is requested over REST and polled; what the plan says (kind, `hold`, summary, refusal)
is checked here, running it is `test_ws_goto.py`. The phase lock: on a robot that has not passed
Phase 3 every changing points route and the go-to plan route answer `403 phase_locked` naming the
capability and what must be passed, nothing reaches the fake robot, the list is readable; a
Cartesian step is still possible where Phase 2 has passed (the refusal names the capability that
is actually locked, not always `step`).

Cost (measured on the development machine): about 40 s of one worker.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import astuple
from pathlib import Path
from typing import Any

import pytest

from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim.kinematics import Pose
from tests.conftest import ServerFactory
from tests.motionutil import START
from tests.pointutil import (
    KINEMATICS,
    A,
    B,
    L,
    create_point,
    error_of,
    field_problems,
    kinematics_received,
    list_points,
    place,
    plan_goto,
    request_goto,
    teach_and_enable,
    wait_token,
)
from tests.serverutil import ServerRig, build_server, request, stop_server
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, post, server_extra, server_fake

OWNER = "owner-7f3a9c1e"
OTHER = "viewer-52b8d0aa"
STEP = {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 5}
# What a locked Phase 4 request may not cause: a kinematics query or a motion command.
NEVER_SENT = (*KINEMATICS, "servoj")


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
    a, b = Tab(rig, OWNER), Tab(rig, OTHER)
    tabs.extend([a, b])
    wait_until(a.holds, 4.0, "the owner to hold the lock")
    return a, b


def sent_to_robot(rig: ServerRig, robot_index: int = 0) -> list[str]:
    return [r.name for r in rig.fakes[robot_index].received() if r.name in NEVER_SENT]


# -- the plan --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "goal", "kind"),
    [("joint", B, "goto_joint"), ("linear", L, "goto_linear")],
    ids=["joint", "linear"],
)
def test_a_go_to_plan_is_made_for_a_saved_point_by_either_path(
    one: ServerRig, tabs: list[Tab], path: str, goal: tuple[float, ...], kind: str
) -> None:
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER, goal=goal)
    response = request_goto(one, OWNER, point["point_id"], path)
    assert response.status_code == 202, response.text
    first = response.json()
    assert set(first) == {
        "plan_id", "robot_id", "kind", "request", "status", "run_mode", "progress",
        "expires_in_s", "summary", "refusal", "void_reason",
    }  # fmt: skip
    assert (first["kind"], first["run_mode"], first["robot_id"]) == (kind, "hold", "r0")
    assert first["status"] in ("planning", "ready")
    final = plan_goto(one, OWNER, point["point_id"], path)
    assert final["status"] == "ready"
    assert final["progress"] == 1.0
    assert 0 < final["expires_in_s"] <= 60.0
    assert final["refusal"] is None
    assert final["void_reason"] is None
    summary = final["summary"]
    assert summary["start_joints_deg"] == pytest.approx(list(A), abs=0.01)
    assert summary["end_joints_deg"] == pytest.approx(list(goal), abs=0.01)
    assert summary["end_pose"] == pytest.approx(point["pose"], abs=0.05)
    assert summary["samples"] >= 2
    if path == "linear":
        assert summary["tool_travel_mm"] == pytest.approx(30.0, abs=0.5)
        assert kinematics_received(one), "a straight line is checked with the controller"
    # a second tab may read the plan; the plan does not name the owner
    got = request(one, "GET", f"/robots/r0/plans/{final['plan_id']}", client_id=OTHER)
    assert got.status_code == 200
    assert OWNER not in got.text
    # the point is left as it was
    assert [(p["revision"], p["name"]) for p in list_points(one)] == [(1, "target")]
    a.check_one_answer_and_one_end()


def test_a_linear_path_that_turns_the_tool_is_refused_while_the_joint_path_is_planned(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """The orientation convention is not verified: a straight line that turns the tool is
    refused `orientation_unverified`, the joint path to the same point is planned."""
    two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER, goal=B)
    linear = plan_goto(one, OWNER, point["point_id"], "linear")
    assert linear["status"] == "refused", linear
    assert linear["refusal"]["code"] == "orientation_unverified"
    assert linear["expires_in_s"] is None
    assert linear["summary"] is None
    joint = plan_goto(one, OWNER, point["point_id"], "joint")
    assert joint["status"] == "ready"
    assert "servoj" not in sent_to_robot(one)  # planning moves nothing


def test_a_plan_for_a_point_taught_in_other_frames_is_refused_frames_changed(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    fake = one.fakes[0]
    fake.define_frame("user", 1, Pose(10.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    fake.select_frames(user_index=1, tool_index=0)
    wait_until(
        lambda: one.runtime.registry.snapshot("r0").feedback.packet.user_index == 1, 3.0, "user 1"
    )
    point = teach_and_enable(one, OWNER)
    assert plan_goto(one, OWNER, point["point_id"])["status"] == "ready"
    fake.select_frames(user_index=0, tool_index=0)
    wait_until(
        lambda: one.runtime.registry.snapshot("r0").feedback.packet.user_index == 0, 3.0, "user 0"
    )
    plan = plan_goto(one, OWNER, point["point_id"])
    assert plan["status"] == "refused", plan
    assert plan["refusal"]["code"] == "frames_changed"
    assert plan["expires_in_s"] is None
    # the list shows it too
    assert list_points(one)[0]["frames_match"] is False


def test_a_point_outside_the_soft_limits_cannot_be_moved_to(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    """A point saved beyond a soft limit can be saved and shown, never moved to: `joint_limit`."""
    limits = [[-150.0, 103.0], *[list(pair) for pair in server_extra()["joint_limits_deg"][1:]]]
    rig = server_factory(
        robots=1, fake_config=server_fake(limits), robot_extra=server_extra(limits)
    )
    two_tabs(rig, tabs)
    outside = create_point(rig, OWNER, "outside", START)  # J1 106.08, beyond 103
    inside = teach_and_enable(rig, OWNER, name="inside", goal=B, start=B)
    assert outside["inside_limits"] is False
    refused = plan_goto(rig, OWNER, outside["point_id"])
    assert refused["status"] == "refused", refused
    assert refused["refusal"]["code"] == "joint_limit"
    assert refused["refusal"]["joint"] == 1
    # the point inside the limits is planned (from where the arm is: the same place, no travel)
    place_ok = request_goto(rig, OWNER, inside["point_id"])
    assert place_ok.status_code == 202


def test_an_unknown_point_is_not_found_and_a_bad_request_is_invalid_request(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    one.fakes[0].clear_received()
    unknown = request_goto(one, OWNER, "no-such-point")
    assert (unknown.status_code, error_of(unknown)["code"]) == (404, "not_found")
    assert error_of(unknown)["robot_id"] == "r0"
    # a deleted point is not found either
    gone = create_point(one, OWNER, "gone")
    assert (
        request(one, "DELETE", f"/robots/r0/points/{gone['point_id']}", client_id=OWNER).status_code
        == 204
    )
    assert request_goto(one, OWNER, gone["point_id"]).status_code == 404
    base = {"kind": "goto_point", "point_id": point["point_id"], "path": "joint"}
    for body, path in (
        ({**base, "path": "diagonal"}, "goto_point.path"),
        ({**base, "path": "JOINT"}, "goto_point.path"),
        ({**base, "path": None}, "goto_point.path"),
        ({**base, "path": 1}, "goto_point.path"),
        ({k: v for k, v in base.items() if k != "path"}, "goto_point.path"),
        ({k: v for k, v in base.items() if k != "point_id"}, "goto_point.point_id"),
        ({**base, "point_id": 5}, "goto_point.point_id"),
        ({**base, "point_id": None}, "goto_point.point_id"),
        ({**base, "extra": 1}, "goto_point.extra"),
    ):
        response = post(one, "/robots/r0/plans", OWNER, json=body)
        assert response.status_code == 422, (body, response.text)
        assert error_of(response)["code"] == "invalid_request"
        assert path in [p for p, _problem in field_problems(response)], (body, response.text)
    assert sent_to_robot(one) == []


def test_a_go_to_plan_needs_the_lock_and_an_arm_that_is_enabled(
    one: ServerRig, tabs: list[Tab]
) -> None:
    two_tabs(one, tabs)
    point = create_point(one, OWNER, "target", B)
    place(one, A)
    # the arm is disabled: the core's state table refuses
    refused = request_goto(one, OWNER, point["point_id"])
    assert (refused.status_code, error_of(refused)["code"]) == (409, "state_refused")
    enable_robot(one, OWNER)
    not_holder = request_goto(one, OTHER, point["point_id"])
    assert (not_holder.status_code, error_of(not_holder)["code"]) == (403, "not_lock_holder")
    assert OWNER not in not_holder.text
    unknown = request_goto(one, OWNER, point["point_id"], robot_id="nobody")
    assert (unknown.status_code, error_of(unknown)["code"]) == (404, "unknown_robot")
    assert sent_to_robot(one) == []


# -- two robots -----------------------------------------------------------------------------------


def test_points_and_go_to_on_one_robot_do_not_appear_on_or_disturb_the_other(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    two_tabs(rig, tabs)
    point = teach_and_enable(rig, OWNER, robot_id="r0")
    place(rig, A, "r1")
    rig.fakes[1].clear_received()
    before = rig.runtime.registry.snapshot("r1").state
    plan = plan_goto(rig, OWNER, point["point_id"], "joint", robot_id="r0")
    assert plan["status"] == "ready"
    assert plan["robot_id"] == "r0"
    # the point is r0's: not on r1, and a plan for it on r1 is not found
    assert list_points(rig, OTHER, "r1") == []
    other = request_goto(rig, OWNER, point["point_id"], robot_id="r1")
    assert (other.status_code, error_of(other)["code"]) == (404, "not_found")
    assert (
        request(rig, "GET", f"/robots/r1/plans/{plan['plan_id']}", client_id=OWNER).status_code
        == 404
    )
    time.sleep(0.3)
    assert sent_to_robot(rig, 1) == []
    assert rig.runtime.registry.snapshot("r1").state == before
    assert tuple(rig.fakes[1].snapshot().joints_deg) == tuple(A)


# -- the phase lock (ruling 117(f)) ----------------------------------------------------------------


def real_robot(tmp_path: Path, passed: int) -> ServerRig:
    """A robot that is not simulated (the fake on localhost passed as a real one) with `passed`."""
    write_phase_lock(tmp_path / "data", [PhaseRecord("r0", "127.0.0.1", passed)])
    return build_server(
        tmp_path,
        robots=1,
        fake_config=server_fake(),
        robot_extra=server_extra(),
        simulated=False,
    )


@pytest.fixture
def locked(tmp_path: Path) -> Iterator[ServerRig]:
    rig = real_robot(tmp_path, 2)
    yield rig
    stop_server(rig)


def test_without_phase_3_every_changing_points_route_and_the_go_to_plan_are_phase_locked(
    locked: ServerRig, tabs: list[Tab]
) -> None:
    """On a robot that has passed Phase 2 only: `403 phase_locked` naming the capability and
    what must be passed; nothing reaches the fake robot; the list is still readable."""
    two_tabs(locked, tabs)
    place(locked, A)
    enable_robot(locked, OWNER)
    locked.fakes[0].clear_received()
    calls = {
        "points": [
            lambda: post(locked, "/robots/r0/points", OWNER, json={"name": "x"}),
            lambda: request(
                locked, "PATCH", "/robots/r0/points/any", client_id=OWNER, json={"name": "y"}
            ),
            lambda: request(
                locked, "PATCH", "/robots/r0/points/any", client_id=OWNER, json={"reteach": True}
            ),
            lambda: request(locked, "DELETE", "/robots/r0/points/any", client_id=OWNER),
        ],
        "goto": [
            lambda: request_goto(locked, OWNER, "any", "joint"),
            lambda: request_goto(locked, OWNER, "any", "linear"),
        ],
    }
    for capability, group in calls.items():
        for call in group:
            response = call()
            assert response.status_code == 403, response.text
            error = error_of(response)
            assert error["code"] == "phase_locked"
            assert error["robot_id"] == "r0"
            assert error["details"] == {
                "capability": capability,
                "passed": 2,
                "needs_passed": 3,
            }
    # the list stays readable, by anyone
    for client_id in (OWNER, OTHER, None):
        assert list_points(locked, client_id) == []
    # nothing reached the fake robot: no kinematics query, no ServoJ
    time.sleep(0.3)
    assert sent_to_robot(locked) == []
    assert not locked.data_dir.joinpath("points.json").exists()
    assert not locked.data_dir.joinpath("sim", "points.json").exists()
    # the capabilities say the same
    robot = request(locked, "GET", "/robots/r0").json()
    named = {c["name"]: c for c in robot["capabilities"]}
    for capability in ("points", "goto"):
        assert named[capability]["available"] is False
        assert named[capability]["reason"] == "phase_locked"
    assert named["step"]["available"] is True


def test_a_cartesian_step_is_still_possible_where_phase_2_has_passed(
    locked: ServerRig, tabs: list[Tab]
) -> None:
    """The refusal names the capability that is actually locked, not always `step`."""
    two_tabs(locked, tabs)
    place(locked, A)
    enable_robot(locked, OWNER)
    response = post(locked, "/robots/r0/plans", OWNER, json=STEP)
    assert response.status_code == 202, response.text
    assert response.json()["kind"] == "cartesian_step"
    goto = request_goto(locked, OWNER, "any")
    assert error_of(goto)["details"]["capability"] == "goto"


def test_a_cartesian_step_is_phase_locked_naming_step_where_phase_2_has_not_passed(
    tmp_path: Path, tabs: list[Tab]
) -> None:
    rig = real_robot(tmp_path, 1)
    try:
        two_tabs(rig, tabs)
        place(rig, A)
        token = post(rig, "/robots/r0/confirmations", OWNER, json={"action": "enable"}).json()[
            "token"
        ]
        assert (
            post(rig, "/robots/r0/enable", OWNER, json={"confirm_token": token}).status_code == 202
        )
        wait_until(
            lambda: request(rig, "GET", "/robots/r0/state").json()["state"] == "enabled_idle",
            8.0,
            "enabled_idle",
        )
        rig.fakes[0].clear_received()
        step = post(rig, "/robots/r0/plans", OWNER, json=STEP)
        assert step.status_code == 403, step.text
        assert error_of(step)["code"] == "phase_locked"
        assert error_of(step)["details"] == {"capability": "step", "passed": 1, "needs_passed": 2}
        goto = request_goto(rig, OWNER, "any")
        assert error_of(goto)["code"] == "phase_locked"
        assert error_of(goto)["details"] == {"capability": "goto", "passed": 1, "needs_passed": 3}
        created: Any = post(rig, "/robots/r0/points", OWNER, json={"name": "x"})
        assert error_of(created)["details"] == {
            "capability": "points",
            "passed": 1,
            "needs_passed": 3,
        }
        time.sleep(0.2)
        assert sent_to_robot(rig) == []
    finally:
        stop_server(rig)


# -- ruling 129(f): a go-to token and its point binding --------------------------------------------

PLANS_REMEMBERED = 256  # go-to point bindings the server keeps (the reviewer's number)
FRAME_TOL = 0.001  # the tolerance `frames_match` uses (M6 section 4)
FRAME_WORDS = "the robot's active user or tool frame changed"
COMPONENTS = ("x", "y", "z", "rx", "ry", "rz")


def answer_to_start(tab: Tab, plan_id: str) -> tuple[str, dict[str, Any]]:
    """`motion_start` for the plan; the motion id and its first `motion_state`."""
    motion_id = tab.start_plan(plan_id)
    state = tab.wait_for(
        lambda m: m["type"] == "motion_state" and m["motion_id"] == motion_id,
        4.0,
        "an answer to the motion start",
    )
    return motion_id, state


def plan_state(rig: ServerRig, plan_id: str, robot_id: str = "r0") -> dict[str, Any]:
    body: dict[str, Any] = request(
        rig, "GET", f"/robots/{robot_id}/plans/{plan_id}", client_id=OWNER
    ).json()
    return body


@pytest.mark.parametrize("how", ["reviewers-256-plans", "binding-alone-dropped"])
def test_a_go_to_whose_point_binding_was_lost_while_planning_gets_no_token(
    server_factory: ServerFactory, tabs: list[Tab], how: str
) -> None:
    """Ruling 129(f) (R4B-N1): r0's go-to plan (a straight line, which asks the controller) is
    still being made, the fake robot holding each kinematics reply 0.3 s, when its point binding
    is lost. Its motion start is then refused `plan_void` with reason `unknown`, nothing sent.

    `reviewers-256-plans`, black box: 256 go-to plans asked for on r1 push r0's binding out. As
    built this also pushes out the record of who asked for r0's plan (both are kept for the last
    256 plans and filled together), so no token is issued for that reason already: this case
    passed with the check of ruling 129(f) removed, and does not reach it. No other black-box
    sequence separates the two records (each go-to adds to both, and a refused one removes from
    both). `binding-alone-dropped` therefore reaches inside (ruling 112(d)): it removes only
    r0's entry from the web context's `plan_points`, the state the reviewer's sequence was meant
    to produce.

    Proven by breaking the product: the check added to `issue_plan_token` removed made
    `binding-alone-dropped` fail (the motion started) (T6.21 tests)."""
    rig = server_factory(robots=2, fake_config=server_fake(), robot_extra=server_extra())
    a, _b = two_tabs(rig, tabs)
    point = teach_and_enable(rig, OWNER, goal=L, robot_id="r0")
    other = teach_and_enable(rig, OWNER, name="other", robot_id="r1")
    rig.fakes[0].faults.reply_delay_by_command = dict.fromkeys(KINEMATICS, 0.3)
    first = request_goto(rig, OWNER, point["point_id"], "linear")
    assert first.status_code == 202, first.text
    plan_id = first.json()["plan_id"]
    if how == "reviewers-256-plans":
        statuses = {
            request_goto(rig, OWNER, other["point_id"], robot_id="r1").status_code
            for _ in range(PLANS_REMEMBERED)
        }
        assert statuses == {202}, statuses
    else:
        web = rig.app.state.web
        assert plan_id in web.plan_owners, "precondition: the plan's owner is known"
        del web.plan_points[plan_id]
    assert plan_state(rig, plan_id)["status"] == "planning", "precondition: r0 still planning"
    rig.fakes[0].faults.reply_delay_by_command = {}
    wait_until(lambda: plan_state(rig, plan_id)["status"] != "planning", 20.0, "r0's plan made")
    assert plan_state(rig, plan_id)["status"] == "ready", plan_state(rig, plan_id)
    servoj = rig.fakes[0].snapshot().servoj_total
    time.sleep(0.2)  # the control socket's watcher would have issued a token by now
    _motion_id, answer = answer_to_start(a, plan_id)
    assert answer["status"] == "refused", answer
    assert (answer["code"], answer["details"]) == ("plan_void", {"reason": "unknown"}), answer
    time.sleep(0.2)
    assert rig.fakes[0].snapshot().servoj_total == servoj
    a.check_one_answer_and_one_end()


def _frames_rig(one: ServerRig, tabs: list[Tab]) -> tuple[Tab, Any, dict[str, Any]]:
    """User frame 1 and tool frame 2 defined and active (index 0 cannot be redefined), a point
    taught with them, the arm enabled at A."""
    a, _b = two_tabs(one, tabs)
    fake = one.fakes[0]
    fake.define_frame("user", 1, USER_1)
    fake.define_frame("tool", 2, TOOL_2)
    fake.select_frames(user_index=1, tool_index=2)
    reported(one, "user", USER_1, 1, 2)
    point = teach_and_enable(one, OWNER)
    return a, fake, point


USER_1 = Pose(10.0, -20.0, 5.0, 1.0, -2.0, 3.0)
TOOL_2 = Pose(1.0, 2.0, 50.0, 0.5, -0.5, 4.0)


def reported(one: ServerRig, kind: str, pose: Pose, user: int, tool: int) -> None:
    """Wait until the server's newest view shows `pose` as the active `kind` frame, and the
    indices `user` and `tool`."""
    want = tuple(float(v) for v in astuple(pose))

    def seen() -> bool:
        packet = one.runtime.registry.snapshot("r0").feedback.packet
        frame = packet.user_frame if kind == "user" else packet.tool_frame
        return (packet.user_index, packet.tool_index) == (user, tool) and tuple(
            float(v) for v in frame
        ) == want

    wait_until(seen, 3.0, f"the {kind} frame reported")


def moved(pose: Pose, component: int, delta: float) -> Pose:
    values = [float(v) for v in astuple(pose)]
    values[component] += delta
    return Pose(*values)


@pytest.mark.parametrize("kind", ["user", "tool"])
def test_a_frame_definition_within_frame_tol_does_not_void_the_token_and_beyond_it_does(
    one: ServerRig, tabs: list[Tab], kind: str
) -> None:
    """Ruling 129(f): the token's frame binding compares each definition component within
    `FRAME_TOL` (0.001), as `frames_match` does. For each of the six components of the active
    user (or tool) frame: moved by 0.0011 after the plan is ready, the motion start is refused
    `plan_void` `frames_changed`; moved by 0.0009, the token is not void for its frames.

    For the user frame that start is `started` (stopped at once by the test). For the tool frame
    the core's own check of the plan's tool (`tool_changed`, ruling 92 (A14), `session.md` 7)
    compares the definition exactly and voids it: the token's binding passed (the refusal is
    not `frames_changed`), the core refused. See the report: ruling 129(f) covers only the
    token's binding.

    Proven by breaking the product: `frames_tol` not passed to `redeem` (bit for bit again) made
    it fail on the first component (`frames_changed` at 0.0009) (T6.21 tests)."""
    a, fake, point = _frames_rig(one, tabs)
    base = USER_1 if kind == "user" else TOOL_2
    index = 1 if kind == "user" else 2
    for component, name in enumerate(COMPONENTS):
        for delta, voided in ((FRAME_TOL * 1.1, True), (FRAME_TOL * 0.9, False)):
            plan = plan_goto(one, OWNER, point["point_id"])
            assert plan["status"] == "ready", (name, delta, plan)
            wait_token(one, plan["plan_id"])
            fake.define_frame(kind, index, moved(base, component, delta))  # type: ignore[arg-type]
            reported(one, kind, moved(base, component, delta), 1, 2)
            servoj = fake.snapshot().servoj_total
            motion_id, state = answer_to_start(a, plan["plan_id"])
            if voided:
                assert state["status"] == "refused", (name, delta, state)
                assert (state["code"], state["details"]) == (
                    "plan_void",
                    {"reason": "frames_changed"},
                ), (name, delta, state)
                assert FRAME_WORDS in state["message"]
                assert fake.snapshot().servoj_total == servoj
            elif kind == "user":
                assert state["status"] == "started", (name, delta, state)
                a.stop_motion(motion_id)
                a.wait_motion(motion_id, "ended", 6.0)
            else:
                assert state["status"] == "refused", (name, delta, state)
                assert state["details"] != {"reason": "frames_changed"}, (name, delta, state)
                assert (state["code"], state["details"]) == (
                    "plan_void",
                    {"reason": "tool_changed"},
                ), (name, delta, state)
            fake.define_frame(kind, index, base)  # type: ignore[arg-type]
            reported(one, kind, base, 1, 2)
            wait_until(lambda: one.runtime.registry.snapshot("r0").control.at_rest, 6.0, "rest")
    a.check_one_answer_and_one_end()


@pytest.mark.parametrize("kind", ["user", "tool"])
def test_an_index_change_always_voids_even_to_an_identical_definition(
    one: ServerRig, tabs: list[Tab], kind: str
) -> None:
    """Ruling 129(f): the indices are compared exactly. Another index whose definition is the
    same as the planned one, bit for bit: `plan_void` `frames_changed`, nothing sent."""
    a, fake, point = _frames_rig(one, tabs)
    plan = plan_goto(one, OWNER, point["point_id"])
    assert plan["status"] == "ready", plan
    wait_token(one, plan["plan_id"])
    if kind == "user":
        fake.define_frame("user", 3, USER_1)
        fake.select_frames(user_index=3, tool_index=2)
        reported(one, "user", USER_1, 3, 2)
    else:
        fake.define_frame("tool", 4, TOOL_2)
        fake.select_frames(user_index=1, tool_index=4)
        reported(one, "tool", TOOL_2, 1, 4)
    servoj = fake.snapshot().servoj_total
    _motion_id, state = answer_to_start(a, plan["plan_id"])
    assert state["status"] == "refused", state
    assert (state["code"], state["details"]) == ("plan_void", {"reason": "frames_changed"}), state
    assert fake.snapshot().servoj_total == servoj
    a.check_one_answer_and_one_end()
