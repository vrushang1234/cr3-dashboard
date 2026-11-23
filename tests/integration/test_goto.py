"""M6 section 8.1 (T6.8) criteria 1, 2, 3 and 7, the go-to's record and event, and two robots.

A go-to moves the arm to a saved point, by a joint path or a straight line, while its button is
held (heartbeats every 100 ms). Everything runs through `RobotCore` on the fake robot; what the
arm did is measured on the fake robot's own state (`tests/motionutil.Sampler`, polled every 4 ms)
and on its record of the `ServoJ` commands it received, never on the product's internals.

Points are taught as the operator does it: the arm is put at a position while it is disabled and
`save_point` returns the capture the web layer stores (`tests/gotoutil.py`). The positions:

- `A`, the fake robot's start position;
- `B`, a large joint move from `A` (40, 20, 30, 25, 15 and 50 deg);
- `L`, the flange 110 mm along x from `A` with the same orientation, so a straight line between
  them needs no verified angle convention; every joint moves one way only on that line;
- `T`, the flange (100, 40, -30) mm from `A` (112 mm), same orientation: on the line from `A` to
  `T`, J3 first rises 0.31 deg and then falls 2.4 deg (the fake's own kinematics).

Tolerances that are this tester's own, not the specification's: the fake arm's speed measured over
0.25 s windows may read up to 5 % above the commanded speed (its follower's lag jitters, as
`test_jog_speeds.py` found for jogs); a target is checked against the guard window around the
fake arm's own position when it arrived, plus a joint's travel in 20 ms (the core's view of the
arm is at most a packet older). Everything else is the specification's number.

Cost (measured on the development machine): the serial tests about 35 s, the others about 15 s
of one worker.
"""

from __future__ import annotations

import itertools
import math
import time
from typing import Any

import pytest

from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory, CoreRig
from tests.gotoutil import (
    Point,
    distance_to_segment_mm,
    largest_joint_difference,
    make_goto,
    plan_diagnostics,
    ready_goto,
    release_page,
    rotation_deg,
    run_goto,
    run_plan,
    servoj_targets,
    shifted,
    soft_range,
    stream_problems,
    taught,
)
from tests.motionrig import MotionRig
from tests.motionutil import (
    JOG_CAP_DEG_S,
    MARGIN_DEG,
    START,
    TOOL_CAP_MM_S,
    WIDE_LIMITS,
    Heartbeats,
    Sampler,
    commanded_speeds,
    fake_config,
    motion_events,
    motion_registry,
    new_id,
    record_of,
    tool_speeds,
    wait_idle,
    wait_motion_over,
    windowed_speeds,
)
from tests.phase2 import command, snap
from tests.support import wait_until

A = START
B = (
    START[0] - 40.0,
    START[1] + 20.0,
    START[2] - 30.0,
    START[3] + 25.0,
    START[4] + 15.0,
    START[5] - 50.0,
)
L = shifted(START, (110.0, 0.0, 0.0))
T = shifted(START, (100.0, 40.0, -30.0))
SOFT = soft_range(WIDE_LIMITS, MARGIN_DEG)
WINDOW_S = 0.25


def lead_fraction_problems(run: Any, goal: tuple[float, ...], tolerance: float) -> list[str]:
    """Criterion 1: every joint has covered the same share of its travel as the joint with the
    largest travel, at every sample of the fake arm (joints that travel at least 1 deg)."""
    start = run.start_joints
    travel = [goal[j] - start[j] for j in range(6)]
    lead = max(range(6), key=lambda j: abs(travel[j]))
    problems = []
    for s in run.samples:
        share = (s.joints[lead] - start[lead]) / travel[lead]
        for j in range(6):
            if abs(travel[j]) < 1.0:
                continue
            mine = (s.joints[j] - start[j]) / travel[j]
            if abs(mine - share) > tolerance:
                problems.append(f"t={s.t_s - start_t(run):.3f}s J{j + 1} {mine:.4f} vs {share:.4f}")
    return problems


def start_t(run: Any) -> float:
    return float(run.samples[0].t_s)


def check_speeds(run: Any, *, fraction: float, cap_deg_s: float) -> None:
    """Joint and tool speeds inside both caps times the speed fraction (motion.md 5.3, 9.3)."""
    joint_cap = fraction * cap_deg_s
    for joint in range(1, 7):
        sent = commanded_speeds(run.servoj_texts, run.servoj_times_ns, joint, WINDOW_S)
        assert max(sent, default=0.0) <= joint_cap * 1.02, (joint, max(sent), joint_cap)
        arm = max(abs(v) for v in windowed_speeds(run.samples, joint, WINDOW_S))
        assert arm <= joint_cap * 1.05, (joint, arm, joint_cap)
    tool = max(tool_speeds(run.samples, WINDOW_S))
    assert tool <= fraction * TOOL_CAP_MM_S * 1.05, (tool, fraction * TOOL_CAP_MM_S)


def check_arrival(run: Any, last_sample: tuple[float, ...]) -> float:
    """`arrived`, with `arrival_error_deg` in the event and the record, at most 0.02 deg, and
    plausible: the fake arm, measured afterwards, is no farther from the path's last sample than
    the error reported (it only settles further after the stream has ended)."""
    assert run.end_reason == "arrived", run.end
    reported = run.end["arrival_error_deg"]
    assert reported is not None
    assert run.record["arrival_error_deg"] == reported
    assert 0.0 <= reported <= 0.02, reported
    measured = largest_joint_difference(run.end_joints, last_sample)
    assert measured <= 0.02, measured
    assert measured <= reported + 1e-3, (measured, reported)
    assert run.record["fault"] is None
    assert run.record["guard_clamps"] == 0
    return float(reported)


# -- criterion 1: the joint go-to ------------------------------------------------------------------


@pytest.mark.serial  # a: a rate: every joint's speed inside both caps
def test_a_joint_go_to_both_ways_arrives_with_all_joints_together_inside_both_caps(
    core_factory: CoreFactory,
) -> None:
    rig, (b, a) = taught(core_factory, B, A)
    for point, back in ((b, a), (a, b)):
        plan = ready_goto(rig, point, "joint")
        assert plan["kind"] == "goto_joint"
        run = run_goto(rig, plan)
        check_arrival(run, point.joints)
        # every joint covers the same fraction of its travel at every recorded instant (2 %)
        assert lead_fraction_problems(run, point.joints, 0.02) == []
        # ... and so does every target the dashboard sent (the path is straight in joint space)
        problems = [
            (i, j)
            for i, target in enumerate(servoj_targets(run.servoj_texts))
            for j in range(6)
            if abs(
                (target[j] - back.joints[j]) / (point.joints[j] - back.joints[j])
                - (target[0] - back.joints[0]) / (point.joints[0] - back.joints[0])
            )
            > 0.02
        ]
        assert problems == []
        check_speeds(run, fraction=1.0, cap_deg_s=JOG_CAP_DEG_S)
        assert stream_problems(run, cap_deg_s=JOG_CAP_DEG_S, soft_limits=SOFT) == []
        assert rig.core.plan(plan["plan_id"])["status"] == "done"
        assert snap(rig).control.stop.latched is False


@pytest.mark.serial  # a: a rate: the joint speed at the cap trips no guard
@pytest.mark.parametrize("cap_deg_s", [1.0, 36.0])
def test_a_joint_go_to_at_the_lowest_and_highest_joint_cap_trips_no_guard(
    core_factory: CoreFactory, cap_deg_s: float
) -> None:
    # At 1 deg/s the step bound is 0.0315 deg and the first target may be 0.1 deg plus that from
    # the arm (ruling 112(a)); at 36 deg/s the guard window reaches its 10 deg ceiling.
    goal = (
        B
        if cap_deg_s == 36.0
        else tuple(q + d for q, d in zip(A, (0.8, -0.5, 0.6, 0.4, -0.7, 0.9), strict=True))
    )
    rig, (point,) = taught(
        core_factory, goal, document_extra={"limits": {"joint_speed_cap_deg_s": cap_deg_s}}
    )
    run = run_goto(rig, ready_goto(rig, point, "joint"))
    check_arrival(run, point.joints)
    events, _ = rig.events.since(0, limit=5000)
    assert not [e for e in events if e.kind == "stop"], "Stop was latched"
    assert run.record["joint_speed_cap_deg_s"] == cap_deg_s
    check_speeds(run, fraction=1.0, cap_deg_s=cap_deg_s)
    assert stream_problems(run, cap_deg_s=cap_deg_s, soft_limits=SOFT) == []


# -- criterion 2: the linear go-to -----------------------------------------------------------------


@pytest.mark.serial  # a: a rate: the tool's speed inside its cap
def test_a_linear_go_to_of_110_mm_both_ways_arrives_on_the_point_along_the_straight_line(
    core_factory: CoreFactory,
) -> None:
    check_linear_both_ways(core_factory, L)


@pytest.mark.serial  # a: a rate: the tool's speed inside its cap
def test_a_linear_go_to_on_which_a_joint_turns_back_arrives_on_the_point(
    core_factory: CoreFactory,
) -> None:
    """Criterion 2 for a line on which a joint changes direction: from `A` to `T` J3 rises
    0.31 deg in the first 0.6 s, then falls; the target leads the arm by the follower's lag.

    Found failing on the product at commit 51289d5 (reported in T6.18 A4): the stall monitor of
    `motion.md` 10 compares the net commanded travel over 20 ticks with the net measured travel;
    near J3's turning point the commanded net change passes 0.3 deg while the lagging arm's net
    change is still far below 20 % of it, so the healthy arm is faulted `stalled` (joint 3) part
    way along a path the planner accepted. The test is left failing, as the brief requires."""
    check_linear_both_ways(core_factory, T)


def check_linear_both_ways(core_factory: CoreFactory, goal: tuple[float, ...]) -> None:
    rig, (to_goal, to_a) = taught(core_factory, goal, A)
    for point in (to_goal, to_a):
        start_pose = rig.fake.snapshot().tool_pose
        assert math.dist(start_pose[:3], point.pose[:3]) >= 100.0
        plan = ready_goto(rig, point, "linear")
        assert plan["kind"] == "goto_linear"
        run = run_goto(rig, plan)
        assert run.end_reason == "arrived", (run.record["fault"], run.record["fault_detail"])
        end_pose = rig.fake.snapshot().tool_pose
        # the tool arrives within 0.05 mm and 0.02 deg of the point's pose
        error_mm = math.dist(end_pose[:3], point.pose[:3])
        error_deg = rotation_deg(end_pose, point.pose)
        print(f"linear arrival: {error_mm:.4f} mm, {error_deg:.5f} deg")
        assert error_mm <= 0.05, error_mm
        assert error_deg <= 0.02, error_deg
        # the path's last sample is the controller's inverse solution for the point's pose
        check_arrival(run, tuple(plan["summary"]["end_joints_deg"]))
        # every recorded tool position is within 0.2 mm of the straight line between the ends
        deviation = max(distance_to_segment_mm(s.pose, start_pose, point.pose) for s in run.samples)
        print(f"linear deviation: {deviation:.4f} mm")
        assert deviation <= 0.2, deviation
        # the tool speed is never above fraction * 250 mm/s; nor is any joint above its cap
        check_speeds(run, fraction=1.0, cap_deg_s=JOG_CAP_DEG_S)
        assert stream_problems(run, cap_deg_s=JOG_CAP_DEG_S, soft_limits=SOFT) == []


# -- criterion 3: hold-to-run ----------------------------------------------------------------------


def start_held(
    rig: CoreRig, point: Point, path: str = "joint"
) -> tuple[dict[str, Any], str, Heartbeats]:
    """Plan and start a go-to with heartbeats; return once the fake arm is moving."""
    plan = ready_goto(rig, point, path)
    result, motion_id = run_plan(rig, plan["plan_id"])
    assert result.accepted, result.code
    beats = Heartbeats(rig, motion_id).start()
    wait_until(lambda: max(abs(v) for v in rig.fake.snapshot().joint_speeds_deg_s) > 1.0, 3.0)
    time.sleep(0.4)
    return plan, motion_id, beats


def still_for(rig: CoreRig, seconds: float) -> float:
    """The largest joint change of the fake arm over `seconds`."""
    before = rig.fake.snapshot().joints_deg
    deadline = time.perf_counter() + seconds
    worst = 0.0
    while time.perf_counter() < deadline:
        time.sleep(0.02)
        worst = max(worst, largest_joint_difference(rig.fake.snapshot().joints_deg, before))
    return worst


@pytest.mark.serial  # a: settled within 0.6 s plus the stop's time
def test_a_release_mid_way_stops_the_arm_on_the_path_and_a_new_plan_from_there_arrives(
    core_factory: CoreFactory,
) -> None:
    """Hold-to-run (criterion 3; T5.10 criterion 2 for the stop itself).

    The rule this group proves (a go-to runs only while held) is proven by breaking the product in
    the next test."""
    rig, (b,) = taught(core_factory, B, fraction=0.5)
    sampler = Sampler(rig).start()
    plan, motion_id, beats = start_held(rig, b)
    rig_m = MotionRig(rig, "r0")
    t_release = time.perf_counter()
    at_release = rig.fake.snapshot().joints_deg
    # J6 leads this path; its speed is at most the fraction times the cap
    lead_v = 0.5 * JOG_CAP_DEG_S
    t_release_ns = time.perf_counter_ns()
    release_page(rig, motion_id, "pointerup")
    try:
        end = wait_motion_over(rig, motion_id, 5.0)
    finally:
        beats.stop()
    assert end.data["end_reason"] == "released"
    assert end.data["arrival_error_deg"] is None
    record = record_of(rig, motion_id)
    assert record["arrival_error_deg"] is None
    assert record["release_reason"] == "pointerup"
    # the plan is void (used) and can never run again
    wait_until(lambda: rig.core.plan(plan["plan_id"])["status"] == "void", 3.0, "the plan void")
    assert rig.core.plan(plan["plan_id"])["void_reason"] == "used"
    again, _ = run_plan(rig, plan["plan_id"])
    assert (again.accepted, again.code) == (False, "plan_void")
    # at rest (every joint below 0.1 deg/s from then on, as `test_jog.py` reads it) within 0.6 s
    # plus the profile's stop time
    stop_s = lead_v / 180.0 + 180.0 / 1800.0
    rest = rig_m.wait_fake_at_rest(0.6 + stop_s + 2.0, still_s=0.1)
    samples = sampler.stop()
    after = [s for s in samples if s.t_s >= t_release]
    settled = next(
        s.t_s for i, s in enumerate(after) if all(abs(v) < 0.1 for x in after[i:] for v in x.speeds)
    )
    assert settled - t_release <= 0.6 + stop_s, settled - t_release
    # no rebound: no joint's speed changes sign after the release, and none passes its final angle
    for j in range(6):
        direction = 1.0 if b.joints[j] > A[j] else -1.0
        assert all(s.speeds[j] * direction >= -1e-9 for s in after), f"J{j + 1} reversed"
        assert all((s.joints[j] - rest[j]) * direction <= 0.01 for s in after), f"J{j + 1} rebound"
    # the lead joint's final angle is within the stop distance plus v * 0.15 of its angle at
    # release (motion.md 5.4: v/2 * (v/a + a/j))
    stop_distance = lead_v / 2.0 * (lead_v / 180.0 + 180.0 / 1800.0)
    assert abs(rest[5] - at_release[5]) <= stop_distance + lead_v * 0.15
    # no ServoJ after the stream ended, and the arm stays where it stopped
    assert not [
        r for r in rig.fake.received() if r.name == "servoj" and r.time_ns > end.t_ns + 50_000_000
    ]
    assert still_for(rig, 2.0) <= 0.05
    assert t_release_ns < end.t_ns
    # the arm stopped short of the point, on the path
    assert largest_joint_difference(rest, b.joints) > 1.0
    share = (rest[5] - A[5]) / (b.joints[5] - A[5])
    for j in range(6):
        assert abs((rest[j] - A[j]) / (b.joints[j] - A[j]) - share) <= 0.02
    # a new plan from there completes the move
    wait_idle(rig)
    run = run_goto(rig, ready_goto(rig, b, "joint"))
    check_arrival(run, b.joints)
    assert snap(rig).control.stop.latched is False


def test_heartbeats_stopped_mid_way_end_the_go_to_heartbeat_lost_with_the_arm_stopped(
    core_factory: CoreFactory,
) -> None:
    """Hold-to-run: the go-to moves only while heartbeats arrive (criterion 3; motion.md 11).

    Proven by breaking the product: with `run_mode="click"` instead of `"hold"` in
    `RobotCore._plan_goto_locked`, the motion runs on to the point (`arrived`) and this test
    fails."""
    rig, (b,) = taught(core_factory, B, fraction=0.5)
    plan, motion_id, beats = start_held(rig, b)
    beats.stop()
    end = wait_motion_over(rig, motion_id, 5.0)
    assert end.data["end_reason"] == "heartbeat_lost", end.data
    assert end.data["arrival_error_deg"] is None
    rest = MotionRig(rig, "r0").wait_fake_at_rest(3.0, still_s=0.1)
    assert largest_joint_difference(rest, b.joints) > 1.0, "the arm went on to the point"
    assert still_for(rig, 0.5) <= 0.05
    wait_until(lambda: rig.core.plan(plan["plan_id"])["status"] == "void", 3.0, "the plan void")
    assert rig.core.plan(plan["plan_id"])["void_reason"] == "used"
    assert snap(rig).control.stop.latched is False
    record = record_of(rig, motion_id)
    assert (record["end_reason"], record["fault"], record["kind"]) == (
        "heartbeat_lost",
        None,
        "goto_joint",
    )


def test_stop_mid_way_latches_operator_and_makes_the_planned_stop_first(
    core_factory: CoreFactory,
) -> None:
    rig, (b,) = taught(core_factory, B, fraction=0.5)
    rig_m = MotionRig(rig, "r0")
    plan, motion_id, beats = start_held(rig, b)
    t_stop = time.perf_counter_ns()
    try:
        result = rig_m.stop()
        assert result.accepted, result
        assert snap(rig).control.stop.latched
        assert snap(rig).control.stop.cause == "operator"
        end = wait_motion_over(rig, motion_id, 5.0)
    finally:
        beats.stop()
    assert end.data["end_reason"] == "stop"
    latched = rig_m.stop_event("latched", t_stop)
    assert latched is not None
    # ruling 74: the operator's Stop keeps the planned stop first
    assert latched.data["phase"] == "planned_stop", latched.data
    # the targets after Stop keep going the same way and only slow down (J6 leads)
    sent = rig_m.servojs(t_stop - 30_000_000)
    values = [servoj_targets([r.text])[0][5] for r in sent]
    steps = [y - x for x, y in itertools.pairwise(values)]
    assert steps, "no ServoJ around the Stop"
    assert all(s <= 1e-6 for s in steps), "a J6 target went back (J6 moves down here)"
    assert all(abs(y) <= abs(x) + 1e-6 for x, y in itertools.pairwise(steps[1:])), "sped up"
    rig_m.wait_stop_event("at_rest", t_stop)
    rig_m.wait_fake_at_rest(3.0, still_s=0.1)
    assert "resetrobot" not in {r.name for r in rig_m.dashboard_received(t_stop)}
    assert snap(rig).state is RobotState.STOP_LATCHED
    plan_now = rig.core.plan(plan["plan_id"])
    assert plan_now is None or (plan_now["status"], plan_now["void_reason"]) == ("void", "used")
    record = record_of(rig, motion_id)
    assert (record["end_reason"], record["fault"], record["arrival_error_deg"]) == (
        "stop",
        None,
        None,
    )


def _reject_next_servoj(rig: MotionRig) -> None:
    rig.fake.faults.servoj_error_count = 1
    rig.fake.faults.servoj_error_after = 1


@pytest.mark.serial  # a: ResetRobot() at once, no ServoJ a tick after it
@pytest.mark.parametrize(
    ("fault", "causes"),
    [
        ("follower_frozen", {"tracking_error", "stalled"}),
        ("servoj_rejected", {"servoj_rejected"}),
        ("disabled_from_outside", {"gate_failed"}),
    ],
)
def test_a_fault_mid_way_is_a_fault_latch_with_the_reset_at_once(
    core_factory: CoreFactory, fault: str, causes: set[str]
) -> None:
    """Criterion 3: a fault during a go-to latches as a fault (motion.md 6, rulings 73, 74, 76):
    the stream is aborted, `ResetRobot()` reaches the robot at the latch and no `ServoJ` after
    it; a hard gate failure (the arm disabled from outside) stops the stream within one packet
    plus one tick."""
    rig, (b,) = taught(core_factory, B, fraction=0.5)
    rig_m = MotionRig(rig, "r0")
    plan, motion_id, beats = start_held(rig, b)
    t_inject = time.perf_counter_ns()
    if fault == "follower_frozen":
        rig.fake.faults.follower_frozen = True
    elif fault == "servoj_rejected":
        _reject_next_servoj(rig_m)
    else:
        rig.fake.set_power(powered=True, enabled=False)
    try:
        end = wait_motion_over(rig, motion_id, 6.0)
    finally:
        beats.stop()
    record = record_of(rig, motion_id)
    assert record["end_reason"] == end.data["end_reason"] == "fault", end.data
    assert record["fault"] in causes, record["fault"]
    assert end.data["arrival_error_deg"] is None
    stop = snap(rig).control.stop
    assert stop.latched, stop
    assert stop.cause == record["fault"], stop
    latched = rig_m.stop_event("latched", t_inject)
    assert latched is not None
    if fault == "disabled_from_outside":
        # a hard gate failure: no target later than one packet plus one tick after it was made
        late = [r for r in rig_m.servojs(t_inject) if r.time_ns > t_inject + 58_000_000]
        assert not late, f"{len(late)} ServoJ after the arm was disabled"
    reset = rig_m.assert_reset_at_latch(latched)
    time.sleep(0.3)
    rig_m.assert_no_servoj_after(reset)
    rig_m.assert_one_reset(t_inject - 500_000_000)
    rig.fake.faults.follower_frozen = False
    wait_until(
        lambda: (
            rig.core.plan(plan["plan_id"]) is None
            or rig.core.plan(plan["plan_id"])["status"] == "void"
        ),
        3.0,
    )


# -- criterion 7: from beyond a soft limit -----------------------------------------------------


def test_from_beyond_a_soft_limit_a_go_to_inward_runs_and_one_further_out_is_refused(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7 (`PLAN.md` item 13): J1's configured upper limit is START + 5 deg, so its soft
    limit (margin 3) is START + 2; the arm stands 1 deg beyond it.

    Breaking the product: removing either the goal check (`plan_goto_joint` step 2) or K2
    (`Planner._check_limits`) alone leaves this test passing, because the other one refuses
    the move outward; K2 alone is proven by the part-way test of
    `test_goto_refusals.py`."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[0][1] = A[0] + 5.0
    beyond = (A[0] + 3.0, *A[1:])
    further = (A[0] + 3.5, *A[1:])
    inside = (A[0] - 10.0, A[1] + 5.0, *A[2:])
    rig, (outside, inner) = taught(core_factory, further, inside, start=beyond, limits=limits)
    refused = make_goto(rig, outside, "joint")
    assert refused["status"] == "refused"
    assert refused["refusal"]["code"] == "joint_limit"
    assert refused["refusal"]["joint"] == 1
    run = run_goto(rig, ready_goto(rig, inner, "joint"))
    check_arrival(run, inner.joints)
    soft = soft_range(limits, MARGIN_DEG)
    assert stream_problems(run, cap_deg_s=JOG_CAP_DEG_S, soft_limits=soft) == []
    # J1 only ever went inward
    assert all(s.joints[0] <= beyond[0] + 1e-6 for s in run.samples)


def test_a_plan_from_beyond_a_soft_limit_run_after_the_arm_moved_inward_is_void_arm_moved(
    core_factory: CoreFactory,
) -> None:
    """Ruling 122(b) through the core: the go-to inward is planned with the arm 1 deg beyond J1's
    soft limit; the arm is then moved 0.05 deg inward (within the start tolerance of 0.1 deg).
    Running the plan is refused as the arm having moved: `plan_void` with `arm_moved`, no
    `ServoJ` reaches the fake robot, and Stop is not latched (before ruling 122, the guard ended
    it on its first tick with a `guard_violation` latch). Ruling 125(b): the refusal comes back on
    `run_plan` itself, at admission (the core applies the loop's own first-tick rule), no motion
    is started, and the plan is void with `arm_moved`, not `used`.

    Proven by breaking the product: with the core's admission skipping the limit rule (the
    tolerance check alone, as before ruling 125(b)) the run is admitted and this test fails.
    The arm moving between admission and the stream's first tick cannot be produced on purpose
    through the core (the two read the feedback about one tick apart, with no hook between
    them); the loop's first-tick refusal is tested in `tests/unit/control/test_loop_review.py`."""
    limits = [list(pair) for pair in WIDE_LIMITS]
    limits[0][1] = A[0] + 5.0  # soft limit A[0] + 2
    beyond = (A[0] + 3.0, *A[1:])
    inside = (A[0] - 10.0, A[1] + 5.0, *A[2:])
    rig, (inner,) = taught(core_factory, inside, start=beyond, limits=limits)
    plan = ready_goto(rig, inner, "joint")
    moved_in = (beyond[0] - 0.05, *beyond[1:])
    rig.fake.set_joints(moved_in)
    wait_until(
        lambda: snap(rig).feedback.packet.q_actual_deg[0] == pytest.approx(moved_in[0], abs=1e-9),
        3.0,
        "the core sees the arm 0.05 deg inward",
    )
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    before = int(rig.fake.snapshot().servoj_total)
    result, motion_id = run_plan(rig, plan["plan_id"])
    assert not result.accepted, f"admitted by the core (ruling 125(b)): {result}"
    assert result.code == "plan_void", result
    assert result.data is not None
    assert result.data["reason"] == "arm_moved", result.data
    time.sleep(0.2)
    assert int(rig.fake.snapshot().servoj_total) == before, "a ServoJ reached the robot"
    rows = rig.core.diagnostics_view().motion_records
    records = [r for r in rows if r.get("motion_id") == motion_id]
    assert records == [], "a motion was started"
    assert snap(rig).control.stop.latched is False
    assert snap(rig).control.motion is None
    after = rig.core.plan(plan["plan_id"])
    assert after is not None
    assert (after["status"], after["void_reason"]) == ("void", "arm_moved"), after


# -- the record and the event --------------------------------------------------------------------


def test_the_plan_the_motion_record_and_the_motion_event_of_a_go_to(
    core_factory: CoreFactory,
) -> None:
    goal = tuple(q + d for q, d in zip(A, (4.0, -2.0, 3.0, 0.0, 2.0, -3.0), strict=True))
    rig, (point,) = taught(core_factory, goal, robot_extra={"end_effector": {"driver": "dh_ag145"}})
    plan = ready_goto(rig, point, "joint")
    # the plan: kind, hold mode, the point's id and revision, the request, the recorded tool
    assert plan["kind"] == "goto_joint"
    assert plan["run_mode"] == "hold"
    assert plan["request"] == {"kind": "goto_point", "point_id": point.point_id, "path": "joint"}
    kept = plan_diagnostics(rig, plan["plan_id"])
    assert (kept["point_id"], kept["point_revision"]) == (point.point_id, 1)
    assert (kept["tool_index"], kept["tool_frame"]) == (0, [0.0] * 6)
    assert plan["summary"]["end_joints_deg"] == pytest.approx(list(point.joints), abs=1e-9)
    run = run_goto(rig, plan)
    check_arrival(run, point.joints)
    events = motion_events(rig, run.motion_id)
    started = [e for e in events if e.data["what"] == "started"]
    assert len(started) == 1
    assert started[0].data["motion_kind"] == "goto_joint"
    assert run.end["motion_kind"] == "goto_joint"
    record = run.record
    assert record["kind"] == "goto_joint"
    assert record["plan_id"] == plan["plan_id"]
    assert record["hold"] is True
    # ruling 94 (a): the six origin fields
    assert record["host"] == "127.0.0.1"
    assert record["simulated"] is True
    assert "server_instance_id" in record
    assert record["joint_speed_cap_deg_s"] == JOG_CAP_DEG_S
    assert record["tool_reach_mm"] == 200.0
    assert set(record["payload"]) == {"mass_kg", "center_mm"}
    assert rig.core.plan(plan["plan_id"])["status"] == "done"
    done = plan_diagnostics(rig, plan["plan_id"])
    assert (done["status"], done["point_id"], done["point_revision"]) == (
        "done",
        point.point_id,
        1,
    )


# -- two robots ----------------------------------------------------------------------------------


def test_a_go_to_on_one_robot_leaves_the_other_alone(
    tmp_path: Any, fake_robot_factory: Any
) -> None:
    fakes = [fake_robot_factory(fake_config()), fake_robot_factory(fake_config())]
    registry = motion_registry(tmp_path, fakes)
    try:
        registry.start()
        for rid in ("r0", "r1"):
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.DISABLED, 5.0)
        fakes[0].set_joints(B)
        wait_until(
            lambda: (
                tuple(registry.snapshot("r0").feedback.packet.q_actual_deg) == tuple(B)
                and registry.snapshot("r0").control.at_rest
            ),
            5.0,
        )
        saved = registry.submit(command(CommandKind.SAVE_POINT, "r0"))
        assert saved.accepted, saved.code
        fakes[0].set_joints(A)
        for rid in ("r0", "r1"):
            wait_until(lambda rid=rid: registry.snapshot(rid).control.at_rest, 5.0)
            assert registry.submit(command(CommandKind.ENABLE, rid, confirmation_ok=True)).accepted
            wait_until(
                lambda rid=rid: (
                    registry.snapshot(rid).state is RobotState.ENABLED_IDLE
                    and registry.snapshot(rid).motion_link.state.value == "up"
                ),
                8.0,
            )
        assert registry.submit(command(CommandKind.SET_SPEED, "r0", fraction=1.0)).accepted
        plan_id = new_id()
        planned = registry.submit(
            command(
                CommandKind.PLAN_GOTO,
                "r0",
                plan_id=plan_id,
                path="joint",
                point_id="p-1",
                point_revision=1,
                point=dict(saved.data),
            )
        )
        assert planned.accepted, planned.code
        unit = registry.unit("r0")
        wait_until(lambda: unit.plan(plan_id)["status"] == "ready", 10.0)
        other_before = fakes[1].snapshot()
        fakes[1].clear_received()
        motion_id = new_id()
        run = registry.submit(
            command(
                CommandKind.RUN_PLAN,
                "r0",
                motion_id=motion_id,
                plan_id=plan_id,
                effective_ns=time.perf_counter_ns(),
                late=False,
                plan_ok=True,
            )
        )
        assert run.accepted, run.code
        deadline = time.perf_counter() + 15.0
        while registry.snapshot("r0").control.motion is not None:
            assert time.perf_counter() < deadline
            registry.submit(
                command(
                    CommandKind.MOTION_HEARTBEAT,
                    "r0",
                    motion_id=motion_id,
                    effective_ns=time.perf_counter_ns(),
                )
            )
            # the other robot meanwhile: idle, nothing sent to its motion port, its arm still
            other = registry.snapshot("r1")
            assert other.state is RobotState.ENABLED_IDLE
            assert other.control.motion is None
            time.sleep(0.1)
        assert unit.plan(plan_id)["status"] == "done"
        assert largest_joint_difference(fakes[0].snapshot().joints_deg, B) <= 0.02
        assert [r.name for r in fakes[1].received() if r.port == "motion"] == []
        assert fakes[1].snapshot().joints_deg == other_before.joints_deg
        assert registry.snapshot("r1").control.stop.latched is False
        assert registry.unit("r1").plan(plan_id) is None
    finally:
        registry.stop()
