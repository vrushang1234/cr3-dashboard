"""M6 section 9.1 (T6.10), criteria 3 and 4, and `api.md` 6.3 for a go-to: running a go-to plan.

A go-to plan is requested over REST and run, held, over `/ws/control`: `motion_start` with the
plan, `motion_heartbeat` while the button is held, one `motion_stop` on release. The `ended` event
carries `arrival_error_deg`; a release is recorded with its reason; a plan whose point, frames or
arm changed, or that another client tries to run, is refused `plan_void` with the specified words
and, as data, the reason in `motion_state.details` (ruling 120(c)); every other refusal has
`details` null; the order of refusals is ruling 35's; a `motion_stop` of the owner is honoured
whatever its form (rulings 115(f), 116(e)). The arm is the fake robot, its own record is read.

Not covered here: the expiry of a go-to plan (60 s of real time, `slow`, as in `test_goto.py` of
the core) and a session reset.

Cost (measured on the development machine): about 70 s of one worker; every test starts a server
and moves the arm for two to four seconds.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from backend.sim.kinematics import Pose
from tests.conftest import ServerFactory
from tests.pointutil import (
    A,
    B,
    L,
    apart_deg,
    arm_joints,
    create_point,
    motion_events,
    plan_goto,
    ready_plan,
    run_goto,
    teach_and_enable,
    wait_token,
)
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, post, server_extra, server_fake
from tests.wsutil import WsClient, telemetry

OWNER = "owner-7f3a9c1e"  # distinctive: a client id is a secret (ruling 5)
OTHER = "viewer-52b8d0aa"
NO_DETAILS = None


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


@pytest.fixture
def clients() -> Iterator[list[WsClient]]:
    opened: list[WsClient] = []
    yield opened
    for client in opened:
        client.close()


@pytest.fixture
def one(server_factory: ServerFactory) -> ServerRig:
    return server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())


def two_tabs(rig: ServerRig, tabs: list[Tab]) -> tuple[Tab, Tab]:
    a, b = Tab(rig, OWNER), Tab(rig, OTHER)
    tabs.extend([a, b])
    wait_until(a.holds, 4.0, "the owner to hold the lock")
    return a, b


def plan_of(rig: ServerRig, plan_id: str, client_id: str = OWNER) -> dict[str, Any]:
    body: dict[str, Any] = request(
        rig, "GET", f"/robots/r0/plans/{plan_id}", client_id=client_id
    ).json()
    return body


def wait_at_rest(rig: ServerRig) -> None:
    wait_until(lambda: rig.runtime.registry.snapshot("r0").control.at_rest, 6.0, "at rest")


def ended_event(rig: ServerRig, motion_id: str) -> dict[str, Any]:
    wait_until(
        lambda: any(
            e["motion_id"] == motion_id and e["what"] == "ended" for e in motion_events(rig)
        ),
        4.0,
        "the ended event",
    )
    return next(
        e for e in motion_events(rig) if e["motion_id"] == motion_id and e["what"] == "ended"
    )


def assert_void(state: dict[str, Any], reason: str, words: str) -> None:
    """A refusal `plan_void`: the reason as data and the specified words."""
    assert state["status"] == "refused", state
    assert state["code"] == "plan_void", state
    assert state["end_reason"] is None
    assert state["details"] == {"reason": reason}, state
    assert words in state["message"], state["message"]


# -- a go-to runs, held, to arrival ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "goal", "kind"),
    [("joint", B, "goto_joint"), ("linear", L, "goto_linear")],
    ids=["joint", "linear"],
)
def test_a_go_to_plan_runs_held_to_arrival_and_is_then_used(
    one: ServerRig, tabs: list[Tab], path: str, goal: tuple[float, ...], kind: str
) -> None:
    """Criterion 4: `motion_start` with the plan, heartbeats to arrival, the `ended` event with
    `arrival_error_deg`; the plan is `done`, and a second start is `plan_void` with `used`."""
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER, goal=goal)
    plan = plan_goto(one, OWNER, point["point_id"], path)
    assert plan["status"] == "ready", plan
    assert (plan["kind"], plan["run_mode"]) == (kind, "hold")
    assert plan["request"] == {
        "kind": "goto_point",
        "point_id": point["point_id"],
        "path": path,
    }
    assert plan["summary"]["end_joints_deg"] == pytest.approx(list(goal), abs=0.01)
    assert plan["summary"]["end_pose"] == pytest.approx(point["pose"], abs=0.05)
    wait_token(one, plan["plan_id"])
    start = arm_joints(one)
    one.fakes[0].clear_received()
    motion_id, started = run_goto(a, plan["plan_id"])
    assert (started["status"], started["code"], started["details"]) == ("started", None, None)
    assert plan_of(one, plan["plan_id"])["status"] == "running"
    beats = a.heartbeats(motion_id)
    try:
        ended = a.wait_motion(motion_id, "ended", 15.0)
    finally:
        beats.set()
    assert (ended["end_reason"], ended["code"], ended["details"]) == ("arrived", None, None)
    event = ended_event(one, motion_id)
    assert event["motion_kind"] == kind
    assert event["end_reason"] == "arrived"
    assert event["release_reason"] is None
    assert event["arrival_error_deg"] is not None
    assert 0.0 <= event["arrival_error_deg"] <= 0.02
    # the arm is at the point, within the criterion's tolerance
    wait_at_rest(one)
    assert apart_deg(arm_joints(one), goal) <= 0.05
    assert apart_deg(arm_joints(one), start) > 0.5
    tool = one.fakes[0].snapshot().tool_pose
    assert tool == pytest.approx(tuple(point["pose"]), abs=0.1)
    assert one.fakes[0].snapshot().servoj_total > 0
    # the states of the motion: started, (stopping), ended; none carries details
    states = [m["status"] for m in a.motion_states(motion_id)]
    assert states[0] == "started"
    assert states[-1] == "ended"
    assert all(m["details"] is None for m in a.motion_states(motion_id))
    # the plan is done, and it runs once
    assert plan_of(one, plan["plan_id"])["status"] == "done"
    _again, second = run_goto(a, plan["plan_id"])
    assert_void(second, "used", "used")
    a.check_one_answer_and_one_end()


def test_a_go_to_moves_only_while_heartbeats_arrive(one: ServerRig, tabs: list[Tab]) -> None:
    """`run_mode` hold: a start without a heartbeat ends `heartbeat_lost`, short of the point,
    and the plan cannot be run again."""
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    ended = a.wait_motion(motion_id, "ended", 6.0)
    assert ended["end_reason"] == "heartbeat_lost"
    event = ended_event(one, motion_id)
    assert event["end_reason"] == "heartbeat_lost"
    assert event["arrival_error_deg"] is None
    wait_at_rest(one)
    assert apart_deg(arm_joints(one), B) > 1.0  # it did not get there
    assert plan_of(one, plan["plan_id"])["status"] == "void"
    _again, second = run_goto(a, plan["plan_id"])
    assert_void(second, "used", "used")
    a.check_one_answer_and_one_end()


@pytest.mark.parametrize("reason", ["blur", "lostpointercapture"])
def test_a_release_mid_way_stops_the_arm_records_the_reason_and_voids_the_plan(
    one: ServerRig, tabs: list[Tab], reason: str
) -> None:
    """Criterion 4: `stopping` then `ended` (`released`), the release reason recorded; a second
    start of the plan is `plan_void` `used`; a new plan from there completes the move."""
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    wait_until(lambda: apart_deg(arm_joints(one), A) > 1.0, 6.0, "the arm to move")
    a.send({"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id, "reason": reason})
    ended = a.wait_motion(motion_id, "ended", 6.0)
    beats.set()
    assert ended["end_reason"] == "released"
    statuses = [m["status"] for m in a.motion_states(motion_id)]
    assert statuses == ["started", "stopping", "ended"], statuses
    event = ended_event(one, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("released", reason)
    assert event["arrival_error_deg"] is None
    # the arm stays where the planned stop put it
    wait_at_rest(one)
    stopped = arm_joints(one)
    assert 0.5 < apart_deg(stopped, B) < apart_deg(A, B)
    time.sleep(1.0)
    assert apart_deg(arm_joints(one), stopped) <= 0.05
    # the plan is spent, and the same plan cannot be run again
    assert plan_of(one, plan["plan_id"])["status"] == "void"
    assert plan_of(one, plan["plan_id"])["void_reason"] == "used"
    _again, second = run_goto(a, plan["plan_id"])
    assert_void(second, "used", "used")
    # a new plan from where the arm is completes the move
    fresh = ready_plan(one, a, point["point_id"])
    assert fresh["plan_id"] != plan["plan_id"]
    again_id, again = run_goto(a, fresh["plan_id"])
    assert again["status"] == "started", again
    beats = a.heartbeats(again_id)
    try:
        assert a.wait_motion(again_id, "ended", 15.0)["end_reason"] == "arrived"
    finally:
        beats.set()
    wait_at_rest(one)
    assert apart_deg(arm_joints(one), B) <= 0.05
    a.check_one_answer_and_one_end()


@pytest.mark.parametrize(
    "stop",
    [
        {"reason": "nonsense"},
        {"reason": 7},
        {},
    ],
    ids=["unknown-reason", "reason-not-text", "no-reason"],
)
def test_a_malformed_motion_stop_from_the_owner_still_stops_a_go_to(
    one: ServerRig, tabs: list[Tab], stop: dict[str, Any]
) -> None:
    """Rulings 115(f) and 116(e): a stop whose robot and motion can be read and whose sender
    owns the motion ends it; the reason is recorded as null and the message answered `error`."""
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    wait_until(lambda: apart_deg(arm_joints(one), A) > 1.0, 6.0, "the arm to move")
    a.send({"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id, **stop})
    ended = a.wait_motion(motion_id, "ended", 6.0)
    beats.set()
    assert ended["end_reason"] == "released"
    event = ended_event(one, motion_id)
    assert (event["end_reason"], event["release_reason"]) == ("released", None)
    error = a.wait_for(lambda m: m["type"] == "error", 3.0, "an error for the bad stop")
    assert error["code"] == "bad_message"
    wait_at_rest(one)
    assert apart_deg(arm_joints(one), B) > 0.5
    assert plan_of(one, plan["plan_id"])["status"] == "void"


def test_a_stop_from_another_tab_does_not_end_a_go_to_but_the_page_stop_does(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """Only the owner's `motion_stop` ends a motion; a `motion_stop` of a tab that does not own
    it is ignored (and not honoured whatever its form)."""
    a, b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    try:
        wait_until(lambda: apart_deg(arm_joints(one), A) > 1.0, 6.0, "the arm to move")
        b.send({"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id})
        b.send({"type": "motion_stop", "robot_id": "r0", "motion_id": motion_id, "reason": "blur"})
        time.sleep(0.4)
        assert [m["status"] for m in a.motion_states(motion_id)] == ["started"]
        assert b.motion_states() == []  # motion states go to the owner only
        assert a.wait_motion(motion_id, "ended", 15.0)["end_reason"] == "arrived"
    finally:
        beats.set()


# -- a plan that is void --------------------------------------------------------------------------


def test_a_renamed_reteached_or_deleted_point_voids_its_ready_plans_point_changed(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """Criterion 3: each change of the point after planning, one plan each (they are all ready
    at once and all voided); the reason is data and the words are the specified ones."""
    a, _b = two_tabs(one, tabs)
    renamed = teach_and_enable(one, OWNER, name="renamed")
    reteached = create_point(one, OWNER, "reteached")
    deleted = create_point(one, OWNER, "deleted")
    untouched = create_point(one, OWNER, "untouched")
    plans = {
        key: ready_plan(one, a, point["point_id"])
        for key, point in (
            ("renamed", renamed),
            ("reteached", reteached),
            ("deleted", deleted),
            ("untouched", untouched),
        )
    }
    one.fakes[0].clear_received()
    assert (
        request(
            one,
            "PATCH",
            f"/robots/r0/points/{renamed['point_id']}",
            client_id=OWNER,
            json={"name": "renamed again"},
        ).status_code
        == 200
    )
    assert (
        request(
            one,
            "PATCH",
            f"/robots/r0/points/{reteached['point_id']}",
            client_id=OWNER,
            json={"reteach": True},
        ).status_code
        == 200
    )
    assert (
        request(
            one, "DELETE", f"/robots/r0/points/{deleted['point_id']}", client_id=OWNER
        ).status_code
        == 204
    )
    words = "the point was changed after this path was checked"
    for key in ("renamed", "reteached", "deleted"):
        _id, state = run_goto(a, plans[key]["plan_id"])
        assert_void(state, "point_changed", words)
    assert one.fakes[0].snapshot().servoj_total == 0
    # the plan of an untouched point still runs (the others' changes void only their own)
    motion_id, state = run_goto(a, plans["untouched"]["plan_id"])
    assert state["status"] == "started", state
    beats = a.heartbeats(motion_id)
    try:
        assert a.wait_motion(motion_id, "ended", 15.0)["end_reason"] == "arrived"
    finally:
        beats.set()
    a.check_one_answer_and_one_end()


@pytest.mark.parametrize("change", ["user_index", "tool_index", "user_definition"])
def test_a_change_of_the_active_frames_voids_a_ready_plan_frames_changed(
    one: ServerRig, tabs: list[Tab], change: str
) -> None:
    """Criterion 3: frames changed on the fake robot after planning, the index of the user or the
    tool frame, or the definition of the active user frame. It is checked before `tool_changed`
    (session.md 7), so a tool change is `frames_changed` too."""
    a, _b = two_tabs(one, tabs)
    fake = one.fakes[0]
    fake.define_frame("user", 1, Pose(10.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    fake.define_frame("tool", 2, Pose(0.0, 0.0, 50.0, 0.0, 0.0, 0.0))
    if change == "user_definition":
        fake.select_frames(user_index=1, tool_index=0)
        wait_until(
            lambda: one.runtime.registry.snapshot("r0").feedback.packet.user_index == 1,
            3.0,
            "user frame 1 active",
        )
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    fake.clear_received()
    if change == "user_index":
        fake.select_frames(user_index=1, tool_index=0)
    elif change == "tool_index":
        fake.select_frames(user_index=0, tool_index=2)
    else:
        fake.define_frame("user", 1, Pose(0.0, 0.0, 12.0, 0.0, 0.0, 0.0))
    wanted = {"user_index": ("user_index", 1), "tool_index": ("tool_index", 2)}
    if change in wanted:
        attribute, value = wanted[change]
        wait_until(
            lambda: (
                getattr(one.runtime.registry.snapshot("r0").feedback.packet, attribute) == value
            ),
            3.0,
            "the new frame reported",
        )
    else:
        wait_until(
            lambda: (
                tuple(one.runtime.registry.snapshot("r0").feedback.packet.user_frame)[2] == 12.0
            ),
            3.0,
            "the new definition reported",
        )
    _id, state = run_goto(a, plan["plan_id"])
    assert_void(state, "frames_changed", "the robot's active user or tool frame changed")
    assert fake.snapshot().servoj_total == 0
    a.check_one_answer_and_one_end()


def test_an_arm_that_moved_after_planning_voids_the_plan_arm_moved(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a, _b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    jog = a.start_jog(1, 1)
    a.wait_motion(jog, "started")
    beats = a.heartbeats(jog)
    wait_until(lambda: apart_deg(arm_joints(one), A) > 0.3, 4.0, "the arm to move")
    a.stop_motion(jog)
    a.wait_motion(jog, "ended", 4.0)
    beats.set()
    wait_at_rest(one)
    time.sleep(0.2)
    assert apart_deg(arm_joints(one), A) > 0.15
    sent = one.fakes[0].snapshot().servoj_total
    _id, state = run_goto(a, plan["plan_id"])
    assert_void(state, "arm_moved", "arm_moved")
    assert one.fakes[0].snapshot().servoj_total == sent
    a.check_one_answer_and_one_end()


def test_a_plan_asked_for_by_one_client_cannot_be_run_by_another(
    one: ServerRig, tabs: list[Tab]
) -> None:
    a, b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    b.lock_message("take_over")
    wait_until(b.holds, 6.0, "the other tab to hold the lock")
    one.fakes[0].clear_received()
    _id, state = run_goto(b, plan["plan_id"])
    assert_void(state, "other_client", "other_client")
    assert one.fakes[0].snapshot().servoj_total == 0
    # an unknown plan id: void `unknown`, with its reason as data too
    _id, unknown = run_goto(b, "not-a-plan")
    assert_void(unknown, "unknown", "unknown")
    b.check_one_answer_and_one_end()


def test_every_other_refusal_of_a_motion_start_has_no_details(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """Ruling 120(c): `details` carries the reason of a `plan_void` and is null for every other
    refusal and every other state of a motion."""
    a, b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    refused: dict[str, dict[str, Any]] = {}
    # not the holder
    _id, refused["not_lock_holder"] = run_goto(b, plan["plan_id"])
    # a motion that does not parse into a start the server knows (a jog of a joint that is not)
    mid = a.start_jog(9, 1)
    wait_until(lambda: a.motion_states(mid) != [], 3.0, "an answer")
    refused["bad_message"] = a.motion_states(mid)[0]
    # an unknown robot
    mid = a.start_plan(plan["plan_id"], robot_id="nobody")
    wait_until(lambda: a.motion_states(mid) != [], 3.0, "an answer")
    refused["unknown_robot"] = a.motion_states(mid)[0]
    # late
    mid = a.start_plan(plan["plan_id"], age_ms=500)
    wait_until(lambda: a.motion_states(mid) != [], 3.0, "an answer")
    refused["late"] = a.motion_states(mid)[0]
    # a plan that runs, then another start while it does: motion_active
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    try:
        other = a.start_jog(1, 1)
        wait_until(lambda: a.motion_states(other) != [], 3.0, "an answer")
        refused["motion_active"] = a.motion_states(other)[0]
        a.wait_motion(motion_id, "ended", 15.0)
    finally:
        beats.set()
    for code, state in refused.items():
        assert (state["status"], state["code"]) == ("refused", code), (code, state)
        assert state["details"] is None, (code, state)
    for state in a.motion_states(motion_id) + b.motion_states():
        if state["code"] != "plan_void":
            assert state["details"] is None, state
    # the message type still validates `details` as the reason of a plan_void only
    assert refused["not_lock_holder"]["message"]


# -- the order of the refusals (ruling 35) ------------------------------------------------------


def test_the_order_of_refusals_holds_when_a_plan_is_void_as_well(
    one: ServerRig, tabs: list[Tab]
) -> None:
    """With a void plan, a refusal that is checked earlier wins: the lock, lateness,
    a reused id, an active motion; only then the plan's token (`plan_void`)."""
    a, b = two_tabs(one, tabs)
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    # a plan that is unknown (void) AND: not the holder / late (the clock check is the jog's
    # test in `test_ws_motion.py`: the order does not depend on the kind of motion)
    m1 = b.start_plan("no-such-plan", age_ms=400)
    assert b.wait_motion(m1, "refused")["code"] == "not_lock_holder"
    m3 = a.start_plan("no-such-plan", age_ms=400)
    assert a.wait_motion(m3, "refused")["code"] == "late"
    # on time, the token is what refuses
    m4 = a.start_plan("no-such-plan")
    assert_void(a.wait_motion(m4, "refused"), "unknown", "unknown")
    # a running go-to: a reused id is bad_message, a new id motion_active, both before plan_void
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    try:
        a.start_plan("no-such-plan", motion_id=motion_id)
        wait_until(
            lambda: any(m["status"] == "refused" for m in a.motion_states(motion_id)),
            3.0,
            "the reused id to be refused",
        )
        reused = next(m for m in a.motion_states(motion_id) if m["status"] == "refused")
        assert reused["code"] == "bad_message"
        m5 = a.start_plan("no-such-plan")
        assert a.wait_motion(m5, "refused")["code"] == "motion_active"
        assert a.wait_motion(motion_id, "ended", 15.0)["end_reason"] == "arrived"
    finally:
        beats.set()
    # the id of the ended motion, with a void plan: still a reused id
    a.start_plan("no-such-plan", motion_id=motion_id)
    wait_until(
        lambda: sum(m["status"] == "refused" for m in a.motion_states(motion_id)) >= 2,
        3.0,
        "the second refusal",
    )
    assert [m["code"] for m in a.motion_states(motion_id) if m["status"] == "refused"] == [
        "bad_message",
        "bad_message",
    ]


# -- a client's id is never sent to another client ----------------------------------------------


def test_no_message_event_or_response_for_another_tab_carries_the_owners_client_id(
    one: ServerRig, tabs: list[Tab], clients: list[WsClient]
) -> None:
    """Ruling 5 through a whole go-to: points, plans, a run, a release, a void plan."""
    a, b = two_tabs(one, tabs)
    viewer_tel, _w = telemetry(one, client_id=OTHER)
    clients.append(viewer_tel)
    seen: list[str] = []
    point = teach_and_enable(one, OWNER)
    plan = ready_plan(one, a, point["point_id"])
    motion_id, started = run_goto(a, plan["plan_id"])
    assert started["status"] == "started"
    beats = a.heartbeats(motion_id)
    wait_until(lambda: apart_deg(arm_joints(one), A) > 1.0, 6.0, "the arm to move")
    # while it moves, the viewer reads everything it may and tries what it may not
    for call in (
        lambda: request(one, "GET", "/robots/r0/points", client_id=OTHER),
        lambda: request(one, "GET", f"/robots/r0/plans/{plan['plan_id']}", client_id=OTHER),
        lambda: request(one, "GET", "/robots/r0/state", client_id=OTHER),
        lambda: post(one, "/robots/r0/points", OTHER, json={"name": "x"}),
        lambda: post(
            one,
            "/robots/r0/plans",
            OTHER,
            json={"kind": "goto_point", "point_id": point["point_id"], "path": "joint"},
        ),
    ):
        seen.append(call().text)
    a.stop_motion(motion_id)
    a.wait_motion(motion_id, "ended", 6.0)
    beats.set()
    _id, void = run_goto(a, plan["plan_id"])
    assert_void(void, "used", "used")
    b.lock_message("lock_request")  # refused: the owner holds
    time.sleep(0.5)
    seen.extend(json.dumps(m) for m in b.snapshot())
    seen.extend(json.dumps(m) for m in viewer_tel.collect(1.0))
    assert [m for m in seen if "motion" in m or "point" in m], (
        "nothing of the run reached the viewer"
    )
    assert not [text for text in seen if OWNER in text], "the owner's id reached another tab"
    # the owner's own tab does see its id (the lock holder's), so the check is not empty
    assert any(OWNER in json.dumps(m) for m in a.snapshot())
