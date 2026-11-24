"""T5.10 criteria 7 to 10 (M5 section 7.1) and BOARD.md rulings 65 and 66: plans through the core.

States and events, single use, the void reasons (`used`, `session_reset`, `other_action` by
deletion, `arm_moved`), the plan book's bound, a step beyond reach (both `IkFailureMode`s),
`straight_line_motion: false`, and the refusals of a step that needs a verified convention.
The 60 s expiry is in `test_plan_expiry.py`.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from backend.core.state_machine import CommandKind, RobotState
from backend.sim.faults import IkFailureMode
from tests.conftest import CoreFactory, CoreRig
from tests.motionutil import (
    START,
    Heartbeats,
    enable_and_link,
    limits_for,
    motion_events,
    motion_rig,
    release,
    run_jog,
    servoj_texts,
    set_speed,
    wait_idle,
    wait_motion_over,
)
from tests.phase2 import snap, submit, wait_for_state, wait_no_operation
from tests.stepsutil import make_plan, orientation_status, start_plan
from tests.support import wait_until

KINEMATICS = ("positivesolution", "inversesolution")
STEP: dict[str, Any] = {"frame": "base", "axis": "x", "direction": 1, "step": 5.0}


def plan_events(rig: CoreRig, plan_id: str) -> list[dict[str, Any]]:
    events, _ = rig.events.since(0, limit=5000)
    return [
        e.data["plan"] for e in events if e.kind == "plan" and e.data["plan"]["plan_id"] == plan_id
    ]


def kinematics_calls(rig: CoreRig) -> list[str]:
    return [r.name for r in rig.fake.received() if r.name in KINEMATICS]


# -- the plan's life -----------------------------------------------------------------------------


def test_a_plan_goes_planning_ready_running_done_with_one_event_per_change(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 1.0)
    plan = make_plan(rig, **STEP)
    pid = plan["plan_id"]
    assert plan["status"] == "ready"
    assert plan["kind"] == "cartesian_step"
    assert plan["robot_id"] == "r0"
    assert plan["run_mode"] == "click"
    assert plan["request"] == {"kind": "cartesian_step", **STEP}
    assert plan["progress"] == 1.0
    assert plan["refusal"] is None
    assert plan["void_reason"] is None
    assert 0.0 < plan["expires_in_s"] <= 60.0
    summary = plan["summary"]
    assert summary["samples"] >= 5
    assert summary["duration_s"] > 0.0
    assert summary["tool_travel_mm"] == pytest.approx(5.0, abs=0.05)
    assert 0.0 < summary["tool_speed_mm_s"] <= 250.0
    assert len(summary["joint_travel_deg"]) == 6
    assert all(v >= 0.0 for v in summary["joint_travel_deg"])
    assert len(summary["start_joints_deg"]) == len(summary["end_joints_deg"]) == 6
    assert len(summary["end_pose"]) == 6
    result, motion_id = start_plan(rig, pid)
    assert result.accepted, result.code
    wait_motion_over(rig, motion_id)
    wait_until(lambda: rig.core.plan(pid)["status"] == "done", 3.0, "plan done")
    statuses = [p["status"] for p in plan_events(rig, pid)]
    assert [s for i, s in enumerate(statuses) if i == 0 or s != statuses[i - 1]] == [
        "planning",
        "ready",
        "running",
        "done",
    ]
    after = rig.core.plan(pid)
    assert after["void_reason"] is None
    assert after["expires_in_s"] is None
    # a plan the core does not know
    assert rig.core.plan("no-such-plan") is None


def test_a_plan_is_single_use_and_the_second_run_never_starts(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 1.0)
    pid = make_plan(rig, **STEP)["plan_id"]
    first, mid = start_plan(rig, pid)
    assert first.accepted
    wait_motion_over(rig, mid)
    wait_idle(rig)
    time.sleep(0.25)  # the last ServoJ of the run may still be read by the fake robot
    rig.fake.clear_received()
    again, mid2 = start_plan(rig, pid)
    assert again.accepted is False
    assert again.code == "plan_void"
    assert again.data is not None
    assert again.data["reason"] in ("used", "unknown", "other_action")
    time.sleep(0.3)
    assert motion_events(rig, mid2) == []
    assert servoj_texts(rig) == []
    # an unknown plan id is void too
    unknown, _ = start_plan(rig, "never-planned")
    assert (unknown.accepted, unknown.code) == (False, "plan_void")


def test_a_run_that_ends_short_of_the_end_voids_the_plan_used(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.05)  # slow: a 10 mm step takes seconds
    pid = make_plan(rig, frame="base", axis="x", direction=1, step=10.0)["plan_id"]
    result, mid = start_plan(rig, pid)
    assert result.accepted
    beats = Heartbeats(rig, mid).start()
    try:
        wait_until(lambda: max(abs(v) for v in rig.fake.snapshot().joint_speeds_deg_s) > 0.1, 3.0)
        release(rig, mid)
        end = wait_motion_over(rig, mid, 5.0)
    finally:
        beats.stop()
    assert end.data["end_reason"] == "released"
    wait_until(lambda: rig.core.plan(pid)["status"] == "void", 3.0, "plan void")
    assert rig.core.plan(pid)["void_reason"] == "used"
    assert snap(rig).control.stop.latched is False
    wait_idle(rig)
    again, _ = start_plan(rig, pid)
    assert (again.accepted, again.code) == (False, "plan_void")


def test_a_session_reset_voids_a_ready_plan(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    pid = make_plan(rig, **STEP)["plan_id"]
    assert submit(rig, CommandKind.DISABLE).accepted
    wait_for_state(rig, RobotState.DISABLED)
    wait_no_operation(rig)
    plan = rig.core.plan(pid)
    # "every plan is forgotten at a session reset" (plans.py) and a ready plan turns void with
    # `session_reset` (M5 7.1): either way it can never run
    assert plan is None or (plan["status"] == "void" and plan["void_reason"] == "session_reset")
    enable_and_link(rig)
    result, _ = start_plan(rig, pid)
    assert (result.accepted, result.code) == (False, "plan_void")


def test_deleting_a_plan_voids_it_other_action_and_does_not_stop_a_running_motion(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.05)
    ready = make_plan(rig, **STEP)["plan_id"]
    assert rig.core.delete_plan(ready) is True
    plan = rig.core.plan(ready)
    assert plan["status"] == "void"
    assert plan["void_reason"] == "other_action"
    assert rig.core.delete_plan(ready) is False  # already void: nothing changes
    assert rig.core.delete_plan("no-such-plan") is False
    result, _ = start_plan(rig, ready)
    assert (result.accepted, result.code) == (False, "plan_void")
    # ruling 69: deleting the plan of a running motion voids the record, not the motion
    running = make_plan(rig, frame="base", axis="x", direction=1, step=10.0)["plan_id"]
    result, mid = start_plan(rig, running)
    assert result.accepted
    beats = Heartbeats(rig, mid).start()
    try:
        wait_until(lambda: max(abs(v) for v in rig.fake.snapshot().joint_speeds_deg_s) > 0.1, 3.0)
        rig.core.delete_plan(running)
        time.sleep(0.4)
        assert snap(rig).control.motion is not None
        assert snap(rig).control.motion.motion_id == mid
        release(rig, mid)
        wait_motion_over(rig, mid, 5.0)
    finally:
        beats.stop()


def test_a_plan_is_void_arm_moved_when_the_arm_has_moved_more_than_a_tenth_of_a_degree(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, limits=limits_for(5, 1, 0.3))
    pid = make_plan(rig, **STEP)["plan_id"]
    moved = run_jog(rig, 5, 1, hold_s=None)  # 0.3 deg of J5, then at rest
    assert moved.end_reason == "arrived"
    assert abs(moved.end_joints[4] - START[4]) >= 0.25
    time.sleep(0.25)
    rig.fake.clear_received()
    result, mid = start_plan(rig, pid)
    assert (result.accepted, result.code) == (False, "plan_void")
    assert result.data is not None
    assert result.data["reason"] == "arm_moved"
    plan = rig.core.plan(pid)  # ruling 66: an arm-moved refusal voids the plan
    assert plan["status"] == "void"
    assert plan["void_reason"] == "arm_moved"
    time.sleep(0.2)
    assert servoj_texts(rig) == []
    assert motion_events(rig, mid) == []


def test_the_plan_book_keeps_the_last_eight_plans(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    ids = [make_plan(rig, **STEP)["plan_id"] for _ in range(10)]
    kept = [rig.core.plan(p) for p in ids]
    assert [p is not None for p in kept] == [False, False] + [True] * 8


def test_a_new_plan_while_one_is_ready_leaves_the_first_ready(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    a = make_plan(rig, **STEP)["plan_id"]
    b = make_plan(rig, frame="base", axis="y", direction=-1, step=1.0)["plan_id"]
    assert rig.core.plan(a)["status"] == "ready"
    assert rig.core.plan(b)["status"] == "ready"
    result, mid = start_plan(rig, a)
    assert result.accepted
    wait_motion_over(rig, mid)


# -- refusals of a plan ----------------------------------------------------------------------------


def test_a_step_that_needs_the_convention_is_refused_until_it_is_verified(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    assert orientation_status(rig) != "verified"
    for step in (
        {"frame": "tool", "axis": "x", "direction": 1, "step": 5.0},
        {"frame": "base", "axis": "rz", "direction": 1, "step": 5.0},
    ):
        plan = make_plan(rig, **step)
        assert plan["status"] == "refused"
        assert plan["refusal"]["code"] == "orientation_unverified"
        assert plan["refusal"]["message"]
    ok = make_plan(rig, **STEP)  # a base-frame translation needs no convention
    assert ok["status"] == "ready"


@pytest.mark.parametrize("mode", [IkFailureMode.ERROR_ONLY, IkFailureMode.ERROR_AND_ALARM])
def test_a_step_beyond_reach_is_refused_no_solution(
    core_factory: CoreFactory, mode: IkFailureMode
) -> None:
    # J3 = 10.2 deg: the arm is stretched so that the first sample (2 mm up) is out of reach
    near_reach = (10.0, 0.0, 10.2, 10.0, 60.0, 0.0)
    rig = motion_rig(core_factory, enable=False)
    rig.fake.set_joints(near_reach)
    time.sleep(0.4)
    enable_and_link(rig)
    rig.fake.faults.ik_failure = mode
    rig.fake.clear_received()
    plan = make_plan(rig, frame="base", axis="z", direction=1, step=10.0)
    assert plan["status"] == "refused"
    code = plan["refusal"]["code"]
    if mode is IkFailureMode.ERROR_ONLY:
        assert code == "no_solution"
    else:
        # Ruling 201: the reply `-1` and alarm 17 are raised together, and whichever of the
        # planning thread and the feedback thread's session reset takes the state lock first names
        # the refusal. `cancelled` is accepted only with the robot in error and alarm 17 shown.
        assert code in ("no_solution", "cancelled"), code
        if code == "cancelled":
            wait_for_state(rig, RobotState.ERROR, 5.0)
            wait_until(
                lambda: any(a.info.alarm_id == 17 for a in snap(rig).alarms.described),
                5.0,
                "alarm 17 shown",
            )
    assert plan["refusal"]["message"]
    assert not [r for r in rig.fake.received() if r.port == "motion"], "nothing on the motion port"
    if code == "no_solution":
        assert plan["refusal"]["sample_index"] is not None
        assert plan["refusal"]["pose"] is not None
        calls = [r for r in rig.fake.received() if r.name == "inversesolution"]
        # the self-check of the present pose, then exactly one failing InverseSolution (sample 1)
        assert plan["refusal"]["sample_index"] == 1
        assert len(calls) == 2
    if mode is IkFailureMode.ERROR_AND_ALARM:
        wait_for_state(rig, RobotState.ERROR, 5.0)

        def notice_codes() -> list[Any]:
            events, _ = rig.events.since(0, limit=5000)
            return [e.data.get("code") for e in events if e.kind == "notice"]

        wait_until(lambda: "ik_failure_raises_alarm" in notice_codes(), 5.0, "the notice")
        assert notice_codes().count("ik_failure_raises_alarm") == 1
        health = rig.core.diagnostics_view().motion_health
        assert health["ik_failure_raises_alarm"] == 1
        assert health["kinematics"]["straight_line_motion"] is False  # ruling 66
    else:
        assert snap(rig).state is RobotState.ENABLED_IDLE


# -- straight_line_motion: false -----------------------------------------------------------------


def test_with_straight_line_motion_off_no_kinematics_command_is_sent_and_jog_works(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, robot_extra={"straight_line_motion": False})
    rig.fake.clear_received()
    plan = make_plan(rig, **STEP)
    assert plan["status"] == "refused"
    assert plan["refusal"]["code"] == "kinematics_mismatch"
    assert plan["refusal"]["message"] == (
        "Straight-line motion is switched off for this robot, because its kinematics commands "
        "did not pass the Phase 0 check. Joint jog and joint moves still work."
    )
    plan2 = make_plan(rig, frame="tool", axis="rz", direction=1, step=5.0)
    assert plan2["refusal"]["code"] == "kinematics_mismatch"
    run = run_jog(rig, 1, 1, hold_s=0.8)
    assert run.end_reason == "released"
    time.sleep(0.5)
    assert kinematics_calls(rig) == []
    health = rig.core.diagnostics_view().motion_health
    assert health["kinematics"]["straight_line_motion_configured"] is False
    assert health["kinematics"]["calls"] == 0
