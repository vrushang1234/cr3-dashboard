"""M6 section 8.1 (T6.8) criteria 4, 5 and 8 through the core: every refusal of a go-to's plan and
of its run, with nothing moving and no `ServoJ` sent, and the phase lock.

Plans (criterion 4; `motion.md` 13.3, 14.4, 17): `frames_changed` for the active frame index or
definition (0.4 times `FRAME_TOL` plans, 2 times is refused, ruling 52), `orientation_unverified`
for a line that turns the tool while the joint path to the same point is planned,
`joint_limit` for a point outside the soft limits and for a line that leaves them part-way,
`kinematics_mismatch` with `straight_line_motion: false` (the joint path then makes no kinematics
call), `no_solution` beyond reach and part-way, `invalid_request` for malformed parameters
(`core.md` 7.3).

Runs (criterion 5; `session.md` 7, `motion.md` 6): `plan_void` with `arm_moved`, `tool_changed`,
`session_reset`, `other_action`, `used` and `expired`; `state_refused` with Stop latched, with the
arm not enabled and with another motion active; the order of the checks.

Not reachable through the core, and so not here: an unknown point id, a point re-taught after
planning (`point_changed`) and a run by another client (`other_client`) are refused by the session
layer before the core is asked (`session.md` 7; T6.10, wave B); the refusal order of ruling 35
(lock, sync, lateness, then `MotionRegistry.begin`) is the WebSocket layer's.

Phase lock (criterion 8): on a robot that is not simulated, with Phase 3 not passed (grants of
`passed` 0, 1 and 2), `plan_goto` and `save_point` are refused `phase_locked` and nothing reaches
the fake robot; the run of a go-to plan cannot be asked for there, because no go-to plan can be
made without `goto` (`RobotCore` takes an unknown plan for a step).

Cost (measured): about 33 s of one worker, plus the expiry test (`slow`), which waits 61 s.
"""

from __future__ import annotations

import math
import time
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from backend.sim.kinematics import Pose
from tests.conftest import CoreFactory, CoreRig
from tests.gotoutil import (
    Point,
    dashboard_names,
    fake_still,
    kinematics_calls,
    make_goto,
    nothing_moves,
    plan_goto,
    ready_goto,
    run_goto,
    run_plan,
    servoj_count,
    shifted,
    taught,
    teach,
)
from tests.motionutil import (
    MARGIN_DEG,
    START,
    WIDE_LIMITS,
    Heartbeats,
    enable_and_link,
    jog_command,
    limits_for,
    motion_rig,
    new_id,
    release,
    run_jog,
    wait_idle,
    wait_motion_over,
)
from tests.phase2 import snap, submit, to_enabled, wait_for_state, wait_no_operation
from tests.stepsutil import orientation_status
from tests.support import wait_until

FRAME_TOL = 0.001  # motion.md 2
NEAR = tuple(q + d for q, d in zip(START, (3.0, -2.0, 2.5, 0.0, -1.5, 0.0), strict=True))
ALONG = shifted(START, (20.0, 0.0, 0.0))  # same orientation: a line needs no convention
TURNED = shifted(START, (100.0, 40.0, -30.0))  # J3 rises 0.31 deg on the line, then falls
TOOL_1 = Pose(0.0, 0.0, 80.0, 0.0, 0.0, 0.0)
USER_1 = Pose(50.0, -20.0, 0.0, 0.0, 0.0, 10.0)
QUERIES = frozenset({"robotmode", "geterrorid", "getangle", "getpose"})


def refused(plan: dict[str, Any], code: str) -> dict[str, Any]:
    assert plan["status"] == "refused", plan
    refusal = plan["refusal"]
    assert refusal["code"] == code, refusal
    assert refusal["message"]
    return dict(refusal)


def void(rig: CoreRig, plan_id: str, reason: str) -> None:
    """`run_plan` is refused `plan_void` with `reason`, and nothing moves."""
    before, joints = servoj_count(rig), fake_still(rig)
    result, motion_id = run_plan(rig, plan_id)
    assert (result.accepted, result.code) == (False, "plan_void"), result
    assert result.data is not None
    assert result.data["reason"] == reason, result.data
    nothing_moves(rig, before, joints)
    events, _ = rig.events.since(0, limit=5000)
    assert not [e for e in events if e.kind == "motion" and e.data["motion_id"] == motion_id]


def state_refused_run(rig: CoreRig, plan_id: str, code: str = "state_refused") -> None:
    before, joints = servoj_count(rig), fake_still(rig)
    result, _ = run_plan(rig, plan_id)
    assert (result.accepted, result.code) == (False, code), result
    nothing_moves(rig, before, joints)


def frames_rig(core_factory: CoreFactory) -> tuple[CoreRig, list[Point]]:
    def frames(rig: CoreRig) -> None:
        rig.fake.define_frame("tool", 1, TOOL_1)
        rig.fake.define_frame("tool", 2, TOOL_1)  # the same definition under another index
        rig.fake.define_frame("user", 1, USER_1)
        rig.fake.select_frames(user_index=1, tool_index=1)

    return taught(core_factory, NEAR, ALONG, before=frames)


# -- criterion 5, expiry: first in the file, so that its minute of waiting starts early in a
# parallel run ---------------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.timeout(120)
def test_a_ready_go_to_plan_expires_after_60_seconds(core_factory: CoreFactory) -> None:
    """Real time: no test control scales the plan's lifetime (`backend/core/plans.py` reads the
    clock; the unit test of `PlanRecord.expired` is in `tests/unit/core/`)."""
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    ready_at = time.perf_counter()
    assert 59.0 < plan["expires_in_s"] <= 60.0
    wait_until(lambda: rig.core.plan(plan["plan_id"])["status"] == "void", 63.0, "expiry")
    assert 59.5 <= time.perf_counter() - ready_at <= 63.0
    assert rig.core.plan(plan["plan_id"])["void_reason"] == "expired"
    void(rig, plan["plan_id"], "expired")


# -- criterion 4: refusals of a plan ---------------------------------------------------------


@pytest.mark.parametrize("change", ["tool_frame", "user_frame"])
def test_a_frame_definition_off_by_twice_the_tolerance_refuses_frames_changed(
    core_factory: CoreFactory, change: str
) -> None:
    """Proven by breaking the product: with the frames check of `Planner.plan_goto_joint`
    (`backend/control/planner.py`) made `if False:`, this test fails (the joint path is
    planned at 2 times the tolerance), as do the three others of the frames."""
    rig, (near, along) = frames_rig(core_factory)
    kind = "tool" if change == "tool_frame" else "user"
    base = TOOL_1 if kind == "tool" else USER_1
    for share, expected in ((0.4, "ready"), (2.0, "refused")):
        values = list(base.as_tuple())
        values[0] += share * FRAME_TOL
        rig.fake.define_frame(kind, 1, Pose(*values))
        wait_until(
            lambda x=values[0]: abs(getattr(snap(rig).feedback.packet, change)[0] - x) < 1e-12,
            2.0,
            "the new definition reported",
        )
        rig.fake.clear_received()
        before = servoj_count(rig)
        for point, path in ((near, "joint"), (along, "linear")):
            plan = make_goto(rig, point, path)
            assert plan["status"] == expected, (share, path, plan["refusal"])
            if expected == "refused":
                refused(plan, "frames_changed")
        assert servoj_count(rig) == before
        if expected == "refused":
            # refused before any kinematics call (motion.md 13.3 step 1)
            assert kinematics_calls(rig) == []


@pytest.mark.parametrize("change", ["tool_index", "user_index"])
def test_another_active_frame_index_refuses_frames_changed(
    core_factory: CoreFactory, change: str
) -> None:
    rig, (near, along) = frames_rig(core_factory)
    if change == "tool_index":
        rig.fake.select_frames(user_index=1, tool_index=2)  # same definition, other index
    else:
        rig.fake.select_frames(user_index=0, tool_index=1)
    wait_until(
        lambda: (
            (snap(rig).feedback.packet.user_index, snap(rig).feedback.packet.tool_index)
            == ((1, 2) if change == "tool_index" else (0, 1))
        ),
        2.0,
        "the new index reported",
    )
    before, joints = servoj_count(rig), fake_still(rig)
    for point, path in ((near, "joint"), (along, "linear")):
        refused(make_goto(rig, point, path), "frames_changed")
    nothing_moves(rig, before, joints)


def test_a_line_that_turns_the_tool_needs_the_convention_and_the_joint_path_does_not(
    core_factory: CoreFactory,
) -> None:
    # only two orientations seen (the point's and the start's): the convention is unverified
    rig, (near,) = taught(core_factory, NEAR)
    assert orientation_status(rig) != "verified"
    before, joints = servoj_count(rig), fake_still(rig)
    refused(make_goto(rig, near, "linear"), "orientation_unverified")
    ready = make_goto(rig, near, "joint")
    assert ready["status"] == "ready", ready["refusal"]
    nothing_moves(rig, before, joints)


def test_a_point_outside_the_soft_limits_is_refused_joint_limit_on_both_paths(
    core_factory: CoreFactory,
) -> None:
    """A point saved beyond a limit can be saved, never moved to (M6 section 2)."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[1][0] = START[1] - 4.0  # J2's soft lower limit is START - 1 deg
    outside = (START[0], START[1] - 2.0, *START[2:])
    rig, (point,) = taught(core_factory, outside, limits=limits)
    before, joints = servoj_count(rig), fake_still(rig)
    refusal = refused(make_goto(rig, point, "joint"), "joint_limit")
    assert refusal["joint"] == 2
    nothing_moves(rig, before, joints)
    # (the line to it is refused too, by the part-way rule below, once the convention is verified)


def test_a_line_that_leaves_the_soft_limits_part_way_is_refused_and_the_joint_path_planned(
    core_factory: CoreFactory,
) -> None:
    """Both ends inside the limits; on the line J3 rises 0.31 deg above the start before it
    falls, and its soft upper limit is 0.15 deg above the start (K2, motion.md 13.2).

    Proven by breaking the product: with the condition of `Planner._check_limits`
    (`backend/control/planner.py`) made `if False:`, this test fails (the line is planned)."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[2][1] = START[2] + 0.15 + MARGIN_DEG
    rig, (point,) = taught(core_factory, TURNED, limits=limits)
    before, joints = servoj_count(rig), fake_still(rig)
    plan = make_goto(rig, point, "linear")
    refusal = refused(plan, "joint_limit")
    assert refusal["joint"] == 3
    assert 1 <= refusal["sample_index"] < 50, refusal  # part-way, not at either end
    assert refusal["pose"] is not None
    joint = make_goto(rig, point, "joint")  # straight in joint space: J3 only falls
    assert joint["status"] == "ready", joint["refusal"]
    nothing_moves(rig, before, joints)


def test_with_straight_line_motion_off_a_line_is_refused_and_a_joint_path_makes_no_query(
    core_factory: CoreFactory,
) -> None:
    rig, (along,) = taught(core_factory, ALONG, robot_extra={"straight_line_motion": False})
    rig.fake.clear_received()
    before, joints = servoj_count(rig), fake_still(rig)
    refusal = refused(make_goto(rig, along, "linear"), "kinematics_mismatch")
    assert refusal["message"] == (
        "Straight-line motion is switched off for this robot, because its kinematics commands "
        "did not pass the Phase 0 check. Joint jog and joint moves still work."
    )
    plan = make_goto(rig, along, "joint")
    assert plan["status"] == "ready", plan["refusal"]
    nothing_moves(rig, before, joints)
    assert kinematics_calls(rig) == []
    run = run_goto(rig, plan)
    assert run.end_reason == "arrived"
    assert kinematics_calls(rig) == []


def test_a_point_beyond_reach_is_refused_no_solution(core_factory: CoreFactory) -> None:
    """The arm nearly stretched (J3 10.2 deg, as `test_plans.py` uses it); the point 10 mm above
    it, which the arm cannot reach: the line's first sample has no solution. The stored pose is
    edited by hand, since no arm can be taught there."""
    near_reach = (10.0, 0.0, 10.2, 10.0, 60.0, 0.0)
    rig, (here,) = taught(core_factory, near_reach, start=near_reach)
    pose = list(here.pose)
    pose[2] += 10.0
    beyond = here.with_capture(pose=pose)
    rig.fake.clear_received()
    before, joints = servoj_count(rig), fake_still(rig)
    refusal = refused(make_goto(rig, beyond, "linear"), "no_solution")
    assert refusal["sample_index"] == 1, refusal
    assert refusal["pose"] is not None
    # planning stops at the first failed call: one impossible pose asked for (motion.md 13.1)
    calls = [r for r in rig.fake.received() if r.name == "inversesolution"]
    assert len(calls) == 2  # the self-check, then sample 1
    nothing_moves(rig, before, joints)
    assert snap(rig).state is RobotState.ENABLED_IDLE


def test_a_line_with_no_solution_part_way_is_refused_at_that_sample(
    core_factory: CoreFactory,
) -> None:
    rig, (along,) = taught(core_factory, ALONG)
    rig.fake.faults.ik_fail_after_calls = 4  # the self-check, samples 1 and 2, then sample 3
    before, joints = servoj_count(rig), fake_still(rig)
    refusal = refused(make_goto(rig, along, "linear"), "no_solution")
    assert refusal["sample_index"] == 3, refusal
    assert refusal["pose"] is not None
    nothing_moves(rig, before, joints)


MALFORMED: dict[str, dict[str, Any]] = {
    "no path": {"path": None},
    "unknown path": {"path": "circle"},
    "no point id": {"point_id": ""},
    "revision 0": {"point_revision": 0},
    "revision bool": {"point_revision": True},
    "revision float": {"point_revision": 1.0},
    "point not a mapping": {"point": [1, 2, 3]},
    "five joints": {"point.joints_deg": [0.0] * 5},
    "joint NaN": {"point.joints_deg": [math.nan, 0, 0, 0, 0, 0]},
    "pose infinite": {"point.pose": [math.inf, 0, 0, 0, 0, 0]},
    "tool index 10": {"point.tool_index": 10},
    "user index bool": {"point.user_index": True},
    "no tool frame": {"point.tool_frame": None},
    "no plan id": {"plan_id": ""},
}


def test_malformed_plan_goto_parameters_are_invalid_request_and_no_plan_is_made(
    core_factory: CoreFactory,
) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    rig.fake.clear_received()
    good: dict[str, Any] = {
        "plan_id": "",
        "client_id": "client-1",
        "path": "joint",
        "point_id": near.point_id,
        "point_revision": 1,
        "point": dict(near.capture),
    }
    for name, change in MALFORMED.items():
        params = {**good, "point": dict(near.capture), "plan_id": new_id()}
        for key, value in change.items():
            if key.startswith("point."):
                field = key.split(".", 1)[1]
                if value is None:
                    del params["point"][field]
                else:
                    params["point"][field] = value
            elif value is None:
                del params[key]
            else:
                params[key] = value
        result = submit(rig, CommandKind.PLAN_GOTO, **params)
        assert (result.accepted, result.code) == (False, "invalid_request"), name
        if params.get("plan_id"):
            assert rig.core.plan(params["plan_id"]) is None, name
    # a plan id that is already in use
    taken = ready_goto(rig, near, "joint")["plan_id"]
    again = submit(rig, CommandKind.PLAN_GOTO, **{**good, "plan_id": taken})
    assert (again.accepted, again.code) == (False, "invalid_request")
    assert rig.core.plan(taken)["status"] == "ready"
    assert servoj_count(rig) == 0


# -- criterion 5: refusals of a run ----------------------------------------------------------


def test_a_plan_is_void_arm_moved_after_the_arm_moved_two_tenths_of_a_degree(
    core_factory: CoreFactory,
) -> None:
    """Proven by breaking the product: with `10 * START_TOL_DEG` in the comparison of
    `plan_start_refusal` (`backend/control/loop.py`, which `RobotCore._run_plan_locked` calls for
    `arm_moved`), this test fails (the plan runs)."""
    rig, (near,) = taught(core_factory, NEAR, limits=limits_for(5, 1, 0.2))
    plan = ready_goto(rig, near, "joint")
    moved = run_jog(rig, 5, 1, hold_s=None)  # J5 runs 0.2 deg to its soft limit
    assert moved.end_reason == "arrived"
    assert abs(moved.end_joints[4] - START[4]) >= 0.19
    time.sleep(0.25)
    void(rig, plan["plan_id"], "arm_moved")
    after = rig.core.plan(plan["plan_id"])
    assert (after["status"], after["void_reason"]) == ("void", "arm_moved")
    void(rig, plan["plan_id"], "arm_moved")  # and it stays void


@pytest.mark.parametrize("change", ["tool_index", "tool_frame"])
def test_a_plan_is_void_tool_changed_after_the_active_tool_changed(
    core_factory: CoreFactory, change: str
) -> None:
    rig, (near, _) = frames_rig(core_factory)
    plan = ready_goto(rig, near, "joint")
    if change == "tool_index":
        rig.fake.select_frames(user_index=1, tool_index=2)
    else:
        rig.fake.define_frame("tool", 1, Pose(0.0, 0.0, 95.0, 0.0, 0.0, 0.0))
    seq = snap(rig).health.packets_total
    wait_until(lambda: snap(rig).health.packets_total > seq + 3, 2.0, "new packets")
    void(rig, plan["plan_id"], "tool_changed")
    after = rig.core.plan(plan["plan_id"])
    assert (after["status"], after["void_reason"]) == ("void", "tool_changed")


def test_a_session_reset_voids_a_ready_go_to_plan(core_factory: CoreFactory) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    rig.fake.drop_connections("dashboard")  # the dashboard link drops: a session reset
    wait_until(lambda: snap(rig).control.session_enabled is False, 5.0, "the session reset")
    events, _ = rig.events.since(0, limit=5000)
    last = [e.data["plan"] for e in events if e.kind == "plan"][-1]
    assert (last["plan_id"], last["status"], last["void_reason"]) == (
        plan["plan_id"],
        "void",
        "session_reset",
    )
    kept = rig.core.plan(plan["plan_id"])
    assert kept is None or (kept["status"], kept["void_reason"]) == ("void", "session_reset")
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED, 8.0)
    to_enabled_again(rig)
    # the core forgot the plan at the reset: `unknown` from the core (the session layer, which
    # checks the epoch first, says `session_reset`; session.md 7)
    before, joints = servoj_count(rig), fake_still(rig)
    result, _ = run_plan(rig, plan["plan_id"])
    assert (result.accepted, result.code) == (False, "plan_void")
    assert result.data["reason"] in ("session_reset", "unknown")
    nothing_moves(rig, before, joints)


def to_enabled_again(rig: CoreRig) -> None:
    """Enable an arm the controller still holds enabled after a session reset (DISABLED or
    ENABLED_UNCLAIMED, core.md 7.3)."""
    wait_until(lambda: snap(rig).control.at_rest, 5.0, "at rest")
    assert submit(rig, CommandKind.ENABLE, confirmation_ok=True).accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    wait_no_operation(rig)
    wait_until(lambda: snap(rig).motion_link.state.value == "up", 5.0, "motion link up")


def test_a_deleted_go_to_plan_is_void_other_action(core_factory: CoreFactory) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    assert rig.core.delete_plan(plan["plan_id"]) is True
    void(rig, plan["plan_id"], "other_action")


def test_a_go_to_plan_runs_once_and_a_second_start_is_void_used(core_factory: CoreFactory) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    run = run_goto(rig, plan)
    assert run.end_reason == "arrived"
    time.sleep(0.25)  # the last ServoJ of the run may still be on its way
    void(rig, plan["plan_id"], "used")


def test_with_stop_latched_a_go_to_is_neither_planned_nor_run(core_factory: CoreFactory) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    assert submit(rig, CommandKind.STOP, reason="test").accepted
    wait_for_state(rig, RobotState.STOP_LATCHED)
    rig.fake.clear_received()
    state_refused_run(rig, plan["plan_id"])
    planned = plan_goto(rig, near, "joint")
    assert (planned.accepted, planned.code) == (False, "state_refused")
    # the refusal did not use the plan: it is still ready, and runs once Stop is cleared
    assert rig.core.plan(plan["plan_id"])["status"] == "ready"
    assert dashboard_names(rig) <= QUERIES | {"resetrobot"}
    assert kinematics_calls(rig) == []


def test_with_the_arm_not_enabled_a_go_to_is_neither_planned_nor_run(
    core_factory: CoreFactory,
) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    assert submit(rig, CommandKind.DISABLE).accepted
    wait_for_state(rig, RobotState.DISABLED)
    wait_no_operation(rig)
    rig.fake.clear_received()
    state_refused_run(rig, plan["plan_id"])
    planned = plan_goto(rig, near, "joint")
    assert (planned.accepted, planned.code) == (False, "state_refused")
    assert kinematics_calls(rig) == []


def test_while_another_motion_runs_a_go_to_is_neither_planned_nor_run(
    core_factory: CoreFactory,
) -> None:
    rig, (near,) = taught(core_factory, NEAR)
    plan = ready_goto(rig, near, "joint")
    motion_id = new_id()
    assert jog_command(rig, 2, 1, motion_id).accepted
    beats = Heartbeats(rig, motion_id).start()
    try:
        wait_for_state(rig, RobotState.STREAMING)
        result, _ = run_plan(rig, plan["plan_id"])
        assert (result.accepted, result.code) == (False, "state_refused"), result
        planned = plan_goto(rig, near, "joint")
        assert (planned.accepted, planned.code) == (False, "state_refused")
        assert snap(rig).control.motion.motion_id == motion_id
    finally:
        release(rig, motion_id)
        beats.stop()
    wait_motion_over(rig, motion_id)
    wait_idle(rig)


def test_the_order_of_the_refusals(core_factory: CoreFactory) -> None:
    """`core.md` 7.3 and `motion.md` 6: the table (and the Stop latch) before the plan's own
    checks; `arm_moved` before `tool_changed` (`session.md` 7); a refusal for the state leaves the
    plan as it was."""
    rig, (near, _) = frames_rig(core_factory)
    plan = ready_goto(rig, near, "joint")
    moved = run_jog(rig, 5, 1, hold_s=0.4)  # the arm moves (more than 0.1 deg)
    assert moved.end_reason == "released"
    rig.fake.select_frames(user_index=1, tool_index=2)  # and the tool changes
    seq = snap(rig).health.packets_total
    wait_until(lambda: snap(rig).health.packets_total > seq + 3, 2.0, "new packets")
    assert submit(rig, CommandKind.STOP, reason="test").accepted
    wait_for_state(rig, RobotState.STOP_LATCHED)
    state_refused_run(rig, plan["plan_id"])
    assert rig.core.plan(plan["plan_id"])["status"] == "ready"
    wait_until(lambda: submit(rig, CommandKind.CLEAR_STOP).accepted, 5.0, "Clear Stop accepted")
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    void(rig, plan["plan_id"], "arm_moved")


def test_without_joint_limits_plan_goto_is_refused_limits_not_configured(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, limits=None, enable=False)
    point = teach(rig)
    to_enabled(rig)
    rig.fake.clear_received()
    result = plan_goto(rig, point, "joint")
    assert (result.accepted, result.code) == (False, "limits_not_configured")
    assert kinematics_calls(rig) == []


# -- criterion 8: the phase lock -------------------------------------------------------------


def locked_rig(
    core_factory: CoreFactory, granted: frozenset[Capability], *, simulated: bool = False
) -> CoreRig:
    rig = motion_rig(core_factory, enable=False, granted=granted, simulated=simulated)
    wait_for_state(rig, RobotState.DISABLED)
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    return rig


@pytest.mark.parametrize("passed", [0, 1, 2])
def test_with_phase_3_not_passed_save_point_and_plan_goto_are_phase_locked_and_nothing_is_sent(
    core_factory: CoreFactory, passed: int
) -> None:
    """Proven by breaking the product: with `Capability.GOTO: 3` in `CAPABILITY_PHASE`
    (`backend/core/capabilities.py`), this test fails at `passed` 2."""
    rig = locked_rig(core_factory, grant_for(passed, simulated=False))
    point_capture = {
        "joints_deg": list(START),
        "pose": [0.0] * 6,
        "user_index": 0,
        "tool_index": 0,
        "user_frame": [0.0] * 6,
        "tool_frame": [0.0] * 6,
    }
    point = Point(new_id(), 1, point_capture)
    if passed == 2:
        enable_and_link(rig)  # Phase 3's capabilities are unlocked: the arm moves by jog
        wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    rig.fake.clear_received()
    before = servoj_count(rig)
    for _ in range(2):
        saved = submit(rig, CommandKind.SAVE_POINT)
        assert (saved.accepted, saved.code, saved.data) == (False, "phase_locked", None)
        for path in ("joint", "linear"):
            plan_id = new_id()
            planned = plan_goto(rig, point, path, plan_id=plan_id)
            assert (planned.accepted, planned.code) == (False, "phase_locked"), path
            assert rig.core.plan(plan_id) is None
    time.sleep(0.3)
    assert kinematics_calls(rig) == []
    assert dashboard_names(rig) <= QUERIES
    assert servoj_count(rig) == before
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    for cap in (Capability.GOTO, Capability.POINTS):
        assert statuses[cap].implemented is True
        assert statuses[cap].reason == "phase_locked"
    if passed == 2:
        run = run_jog(rig, 1, 1, hold_s=0.3)  # the motion port works for what is unlocked
        assert run.end_reason == "released"


def test_with_phase_3_passed_save_point_and_plan_goto_are_unlocked(
    core_factory: CoreFactory,
) -> None:
    rig = locked_rig(core_factory, grant_for(3, simulated=False))
    point = teach(rig)
    enable_and_link(rig)
    plan = make_goto(rig, point, "joint")
    assert plan["status"] == "ready", plan["refusal"]


@pytest.mark.parametrize("missing", [Capability.GOTO, Capability.POINTS])
def test_each_of_goto_and_points_is_locked_on_its_own(
    core_factory: CoreFactory, missing: Capability
) -> None:
    rig = locked_rig(core_factory, ALL_CAPABILITIES - {missing}, simulated=True)
    saved = submit(rig, CommandKind.SAVE_POINT)
    enable_and_link(rig)
    point = Point(new_id(), 1, dict(saved.data)) if saved.accepted else None
    if missing is Capability.POINTS:
        assert (saved.accepted, saved.code) == (False, "phase_locked")
        # a go-to needs only `goto`: a point stored earlier can still be moved to
        stored = Point(
            new_id(),
            1,
            {
                "joints_deg": list(rig.fake.snapshot().joints_deg),
                "pose": list(rig.fake.snapshot().tool_pose),
                "user_index": 0,
                "tool_index": 0,
                "user_frame": [0.0] * 6,
                "tool_frame": [0.0] * 6,
            },
        )
        assert make_goto(rig, stored, "joint")["status"] == "ready"
    else:
        assert saved.accepted, saved.code
        assert point is not None
        rig.fake.clear_received()
        planned = plan_goto(rig, point, "joint")
        assert (planned.accepted, planned.code) == (False, "phase_locked")
        time.sleep(0.2)
        assert kinematics_calls(rig) == []
        assert servoj_count(rig) == 0
