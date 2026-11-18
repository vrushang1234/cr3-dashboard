"""T5.10 criteria 1, 2 and 11 (M5 section 7.1): jogs through the core against the fake robot.

Every joint in both directions at a quarter of the speed, the arrival at a soft limit, the refusals
at a limit, and a jog inward from outside a limit. What the product reports (`MotionView`, the
`motion` events, the stop latch) and what the fake robot received and did (the `ServoJ` texts, the
arm's own joint angles) are both asserted.

Where the specification gives no window for "measured joint speed" (criterion 1), the speed is the
displacement over a sliding window of 0.5 s of the fake arm's true angles, the bound is 6 % over
the cap (instead of the 2 % of criterion 1, which holds over 1 s windows: see
`test_jog_speeds.py`), because a 0.5 s window of a 30 ms loop still shows tick jitter.
"""

from __future__ import annotations

import pytest

from backend.core.state_machine import RobotState
from tests.conftest import CoreFactory
from tests.motionutil import (
    JOG_CAP_DEG_S,
    MARGIN_DEG,
    START,
    jog_command,
    limits_for,
    motion_rig,
    new_id,
    parse_servoj,
    record_of,
    run_jog,
    servoj_texts,
    set_speed,
    tool_speeds,
    windowed_speeds,
)
from tests.phase2 import snap
from tests.support import wait_until

FRACTION = 0.25
SERVOJ_TAIL = "t=0.100,lookahead_time=50.0,gain=500.0"


def stop_distance_deg(v_deg_s: float, a: float = 180.0, j: float = 1800.0) -> float:
    """The upper bound of motion.md 5.4 for the travel of a planned stop from speed `v`."""
    return v_deg_s / 2.0 * (v_deg_s / a + a / j)


@pytest.mark.parametrize("joint", [1, 2, 3, 4, 5, 6])
def test_each_joint_moves_alone_both_ways_at_a_quarter_speed(
    core_factory: CoreFactory, joint: int
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, FRACTION)
    cap = FRACTION * JOG_CAP_DEG_S
    for direction in (1, -1):
        run = run_jog(rig, joint, direction, hold_s=1.2)
        assert run.result.accepted, run.result
        assert run.result.data is not None
        assert run.result.data["motion_id"] == run.motion_id
        assert run.end_reason == "released"
        start, end = run.start_joints, run.end_joints
        moved = (end[joint - 1] - start[joint - 1]) * direction
        assert moved > 1.0, f"J{joint} moved {moved} deg"
        for other in range(6):
            if other != joint - 1:
                assert max(abs(s.joints[other] - start[other]) for s in run.samples) <= 0.01
        # speed: within the cap over the window; the tool never faster than fraction x 250 mm/s
        assert max(abs(v) for v in windowed_speeds(run.samples, joint, 0.5)) <= cap * 1.06
        assert max(tool_speeds(run.samples, 0.5)) <= FRACTION * 250.0 * 1.06
        # no latch, no leftover motion, back to idle at rest
        control = snap(rig).control
        assert control.motion is None
        assert control.stop.latched is False
        assert snap(rig).state is RobotState.ENABLED_IDLE
        # what the fake robot received: only ServoJ on the motion port, text as protocol.md 5
        assert run.servoj_texts
        for text in run.servoj_texts:
            angles, tail = parse_servoj(text)
            assert tail == SERVOJ_TAIL
            for other in range(6):
                if other != joint - 1:
                    assert abs(angles[other] - start[other]) <= 0.01
        first, _ = parse_servoj(run.servoj_texts[0])
        assert abs(first[joint - 1] - start[joint - 1]) <= 0.1  # I5: starts where the arm is
        # the arm goes the way asked, and the commanded angle never reverses
        series = [parse_servoj(t)[0][joint - 1] for t in run.servoj_texts]
        assert all(b * direction >= a * direction - 1e-6 for a, b in zip(series, series[1:], strict=False))


def test_the_motion_view_and_events_while_a_jog_runs(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, FRACTION)
    from tests.motionutil import Heartbeats, motion_events, release, wait_motion_over

    motion_id = new_id()
    result = jog_command(rig, 3, -1, motion_id, client_id="client-9")
    assert result.accepted
    beats = Heartbeats(rig, motion_id).start()
    try:
        wait_until(lambda: snap(rig).state is RobotState.STREAMING, 3.0, "streaming")
        view = snap(rig).control.motion
        assert view is not None
        assert (view.motion_id, view.kind, view.status) == (motion_id, "joint_jog", "running")
        assert view.owner_client_id == "client-9"
        # a second start while one is active is refused (the core's command table answers
        # `state_refused` in STREAMING; `motion_active` is the session layer's code, tested there)
        again = jog_command(rig, 4, 1, new_id())
        assert again.accepted is False
        assert again.code in ("state_refused", "motion_active")
        release(rig, motion_id)
        end = wait_motion_over(rig, motion_id)
    finally:
        beats.stop()
    assert end.data["end_reason"] == "released"
    kinds = [e.data["what"] for e in motion_events(rig, motion_id)]
    assert kinds == ["started", "ended"]
    assert motion_events(rig, motion_id)[0].data["motion_kind"] == "joint_jog"


@pytest.mark.parametrize(
    ("joint", "direction"), [(1, 1), (2, -1), (3, 1), (4, -1), (5, 1), (6, -1)]
)
def test_a_jog_ends_by_itself_at_the_soft_limit_with_arrived(
    core_factory: CoreFactory, joint: int, direction: int
) -> None:
    travel = 4.0
    rig = motion_rig(core_factory, limits=limits_for(joint, direction, travel))
    set_speed(rig, 0.5)
    run = run_jog(rig, joint, direction, hold_s=None)  # never released
    assert run.result.accepted
    assert run.end_reason == "arrived"
    goal = START[joint - 1] + direction * travel  # soft limit = limit minus the margin
    final = run.end_joints[joint - 1]
    assert abs(final - goal) <= 0.05, (final, goal)
    # no overshoot: the arm never passes the goal
    assert max((s.joints[joint - 1] - goal) * direction for s in run.samples) <= 0.01
    # no ServoJ names an angle past the soft limit (wire text carries six decimals)
    for text in servoj_texts(rig):
        assert (parse_servoj(text)[0][joint - 1] - goal) * direction <= 1e-6
    assert snap(rig).control.stop.latched is False
    assert snap(rig).control.motion is None
    record = record_of(rig, run.motion_id)
    assert record["end_reason"] == "arrived"
    assert record["fault"] is None


def test_a_release_ends_with_released_and_the_arm_stops_without_rebound(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory)
    set_speed(rig, 0.5)
    run = run_jog(rig, 1, 1, hold_s=1.5)
    assert run.end_reason == "released"
    assert run.t_release_s is not None
    v = 0.5 * JOG_CAP_DEG_S
    after = [s for s in run.samples if s.t_s >= run.t_release_s]
    at_release = after[0].joints[0]
    final = after[-1].joints[0]
    # settled within 0.6 s plus the profile's stop time of the release (criterion 2)
    stop_time_s = v / 180.0 + 180.0 / 1800.0
    rest = next(
        s.t_s
        for i, s in enumerate(after)
        if all(abs(x.speeds[0]) < 0.1 for x in after[i:])
    )
    assert rest - run.t_release_s <= 0.6 + stop_time_s
    # no rebound: speed never changes sign after release; the angle never passes its final value
    assert all(s.speeds[0] >= -1e-9 for s in after)
    assert max(s.joints[0] for s in after) - final <= 0.01
    # the final angle is within the stop distance plus the follower's lag of the release angle
    assert 0.0 <= final - at_release <= stop_distance_deg(v) + v * 0.15


@pytest.mark.parametrize("joint", [1, 4])
def test_a_jog_at_a_soft_limit_is_refused_at_limit_and_nothing_is_sent(
    core_factory: CoreFactory, joint: int
) -> None:
    rig = motion_rig(core_factory, limits=limits_for(joint, 1, 0.02))  # room below 0.05 deg
    rig.fake.clear_received()
    result = jog_command(rig, joint, 1, new_id())
    assert (result.accepted, result.code) == (False, "at_limit")
    assert result.data is not None
    assert result.data["joint"] == joint
    assert snap(rig).control.motion is None
    assert snap(rig).state is RobotState.ENABLED_IDLE
    assert [r for r in rig.fake.received() if r.port == "motion"] == []
    # the other direction still has room
    ok = run_jog(rig, joint, -1, hold_s=0.5)
    assert ok.result.accepted


def test_a_jog_inward_from_outside_a_soft_limit_runs_and_never_goes_outward(
    core_factory: CoreFactory,
) -> None:
    limits = [list(pair) for pair in limits_for(1, 1, 5.0)]
    limits[0][1] = START[0] - 1.0  # the arm is now 4 deg beyond the soft upper limit
    rig = motion_rig(core_factory, limits=limits)
    outward = jog_command(rig, 1, 1, new_id())
    assert (outward.accepted, outward.code) == (False, "at_limit")
    set_speed(rig, 0.5)
    run = run_jog(rig, 1, -1, hold_s=1.0)
    assert run.result.accepted
    assert run.end_joints[0] < START[0] - 1.0
    soft_upper = limits[0][1] - MARGIN_DEG
    texts = servoj_texts(rig)
    assert texts
    angles = [parse_servoj(t)[0][0] for t in texts]
    previous = START[0]
    for angle in angles:
        # a target is allowed if inside the soft range, or no further out than the previous one
        assert angle <= soft_upper + 1e-6 or angle <= previous + 1e-6
        previous = angle
