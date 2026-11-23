"""T6.9: drag mode in the core (M6 section 8.2, criteria 1 to 5, 8, 10 and 11), through `RobotCore`
on the fake robot, black box.

The core is driven by its commands only; what is observed is the snapshot, the event bus and the
fake robot's record of what arrived and when. The "hand" is the fake robot's `set_joints` and
`set_joint_speeds`. The faults of drag mode, the links, alarms, the E-stop and the Stop schedule in
drag mode (criteria 6, 7 and 9) are in `tests/faults/test_drag_faults.py`.

Specifications: `gripper.md` 11, `core.md` 6.2, 7.2 to 7.6, `motion.md` 8.1 and 12, M6 sections 2,
6 and 8.2; BOARD.md rulings 59, 68, 114(b), 117, 118 and 121(b). Ruling 121(a) is not built yet
and nothing here depends on it.

Proven by breaking the product (M6 section 13.1; each change made in a scratch copy, run, seen to
fail and reverted, never committed): the docstrings of the tests concerned name the change.

Cost: about 73 s of test time, of which about 17 s in the serial pass (3 tests; the unattended rule
takes 10 s by specification and is tested once).
"""

from __future__ import annotations

import time

import pytest

from backend.core.capabilities import Capability
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.dragutil import (
    DRAG_SPEED_LIMIT_MM_S,
    DRAG_UNATTENDED_S,
    ELSEWHERE_MESSAGE,
    LIMIT_NOTICE,
    PHASE_3_GRANT,
    START_TOL_DEG,
    STEP_BOUND_DEG,
    UNATTENDED_NOTICE,
    DragRig,
    drag_rig,
    soft_lower,
    soft_upper,
)
from tests.motionrig import parse_servoj, stays
from tests.support import wait_until

# -- criterion 1: the start, the state DRAG, the stop ---------------------------------------------


def _assert_refused(rig: DragRig, code: str, after_ns: int) -> None:
    result = rig.drag_start()
    assert (result.accepted, result.code) == (False, code), result
    assert result.operation_id is None
    assert rig.drag_commands(after_ns) == [], "a refused drag_start sent a drag command"


def test_drag_start_is_refused_with_state_refused_in_every_state_but_enabled_idle(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.3: `drag_start` is allowed in ENABLED_IDLE only. Refused here in DISABLED,
    STREAMING, DRAG, STOP_LATCHED, ERROR and ENABLED_UNCLAIMED, each with nothing sent.

    Proven by breaking the product: the row of `drag_start` in the state table given `g` in
    DISABLED made it fail (accepted in DISABLED)."""
    rig = drag_rig(core_factory, enable=False)
    t0 = time.perf_counter_ns()
    rig.wait_state(RobotState.DISABLED)
    rig.wait_core_at_rest()
    _assert_refused(rig, "state_refused", t0)
    rig.enable()
    # STREAMING
    motion_id, result = rig.jog(2, 1)
    assert result.accepted, result
    rig.wait_state(RobotState.STREAMING)
    _assert_refused(rig, "state_refused", t0)
    rig.release(motion_id)
    rig.stop_heartbeats()
    rig.wait_motion_end(motion_id)
    rig.wait_state(RobotState.ENABLED_IDLE)
    # DRAG: a second start
    rig.start_drag()
    t1 = time.perf_counter_ns()
    result = rig.drag_start()
    assert (result.accepted, result.code) == (False, "state_refused"), result
    assert rig.drag_commands(t1) == []
    rig.end_drag()
    # STOP_LATCHED
    assert rig.stop().accepted
    rig.wait_state(RobotState.STOP_LATCHED)
    t2 = time.perf_counter_ns()
    _assert_refused(rig, "state_refused", t2)
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_IDLE)
    # ERROR, then ENABLED_UNCLAIMED after Clear Errors (the alarm reset the session)
    rig.fake.set_alarms(controller=[17])
    rig.wait_state(RobotState.ERROR)
    t3 = time.perf_counter_ns()
    _assert_refused(rig, "state_refused", t3)
    rig.operation(CommandKind.CLEAR_ERROR)
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    rig.wait_core_at_rest()
    _assert_refused(rig, "state_refused", t3)
    assert not rig.snap().control.drag_ours


def test_drag_start_needs_the_confirmation(core_factory: CoreFactory) -> None:
    """Guard G3: without a valid confirmation `confirmation_void`, nothing sent.

    Proven by breaking the product: the guards of `drag_start` set to G12 only (G3 dropped) made
    it fail (accepted)."""
    rig = drag_rig(core_factory)
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    result = rig.drag_start(confirmation_ok=False)
    assert (result.accepted, result.code) == (False, "confirmation_void"), result
    time.sleep(0.2)
    assert rig.drag_commands(t0) == []
    assert rig.snap().state is RobotState.ENABLED_IDLE
    assert not rig.snap().control.drag_ours


def test_drag_start_without_configured_limits_is_refused_limits_not_configured(
    core_factory: CoreFactory,
) -> None:
    """Guard G12: no joint limits configured, `limits_not_configured`; nothing sent.

    Proven by breaking the product: the guards of `drag_start` set to G3 only made it fail."""
    rig = drag_rig(core_factory, limits=None)
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    _assert_refused(rig, "limits_not_configured", t0)
    statuses = {s.capability: s for s in rig.core.capability_statuses()}
    assert statuses[Capability.DRAG].available is False
    assert statuses[Capability.DRAG].reason == "limits_not_configured"
    time.sleep(0.2)
    assert rig.drag_commands(t0) == []


@pytest.mark.parametrize(
    ("joints", "expected"),
    [
        # J2 exactly at its soft upper limit (strictly inside is required, ruling 121(b)); J4
        # beyond its limit too: the lowest joint is named.
        ({2: "upper", 4: "beyond_upper"}, 2),
        ({6: "lower"}, 6),
        ({3: "beyond_lower", 5: "beyond_upper"}, 3),
    ],
    ids=["j2-at-soft-upper", "j6-at-soft-lower", "j3-and-j5-beyond"],
)
def test_drag_start_at_or_beyond_a_soft_limit_is_refused_at_limit_naming_the_lowest_joint(
    core_factory: CoreFactory, joints: dict[int, str], expected: int
) -> None:
    """gripper.md 11.1, core.md 7.3: `at_limit` with `data` `{"joint": n}`, n the lowest joint at
    or beyond a soft limit; nothing sent.

    Proven by breaking the product: `_limit_joint_locked` with `<=` in place of `<` at both ends
    (a joint exactly at the soft limit counted as inside) made it fail (J4 named, not J2)."""
    rig = drag_rig(core_factory, enable=False)
    position = list(rig.fake.snapshot().joints_deg)
    for joint, where in joints.items():
        position[joint - 1] = {
            "upper": soft_upper(joint),
            "lower": soft_lower(joint),
            "beyond_upper": soft_upper(joint) + 1.0,
            "beyond_lower": soft_lower(joint) - 1.0,
        }[where]
    rig.fake.set_joints(position)
    rig.wait_state(RobotState.DISABLED)
    rig.enable()
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    result = rig.drag_start()
    assert (result.accepted, result.code) == (False, "at_limit"), result
    assert dict(result.data or {}) == {"joint": expected}, result.data
    time.sleep(0.2)
    assert rig.drag_commands(t0) == []
    assert rig.snap().state is RobotState.ENABLED_IDLE
    assert not rig.snap().control.drag_ours


def test_drag_start_without_drag_granted_is_phase_locked_and_nothing_reaches_the_robot(
    core_factory: CoreFactory,
) -> None:
    """The phase lock (M6 "What M6 must never do", criterion 10): with Phase 3 passed and Phase 4
    not, `drag_start` and `drag_stop` are `phase_locked`; drag mode turned on from elsewhere is
    `EXTERNAL_CONTROL` and Stop sends no `StopDrag()`; neither drag command ever reaches the
    fake robot.

    Proven by breaking the product: `self._drag` set from `self._power` alone (the `drag` grant
    ignored) made it fail: Stop sent `StopDrag()` and ended drag mode."""
    rig = drag_rig(core_factory, granted=PHASE_3_GRANT)
    rig.wait_core_at_rest()
    for kind in (CommandKind.DRAG_START, CommandKind.DRAG_STOP):
        result = rig.submit(kind, confirmation_ok=True)
        assert (result.accepted, result.code) == (False, "phase_locked"), (kind, result)
    # drag mode from elsewhere: the state, then Stop
    rig.fake.set_dragging(True)
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_stop_event("at_rest", t0)
    time.sleep(0.3)
    assert rig.fake.snapshot().dragging, "drag mode was ended without the drag grant"
    for kind in (CommandKind.DRAG_STOP, CommandKind.DRAG_START):
        result = rig.submit(kind, confirmation_ok=True)
        assert result.code == "phase_locked", (kind, result)
    assert rig.drag_commands() == [], rig.drag_commands()


def test_drag_start_succeeds_only_once_feedback_shows_drag_mode_and_a_start_pending_is_busy(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.3 step 3 and 7.4: with the controller taking 1 s to enter drag mode, the
    operation stays pending after the reply (state ENABLED_IDLE) and a second `drag_start` is
    `busy`; it succeeds once fresh feedback shows `drag_status == 1`, and the state is DRAG.

    Proven by breaking the product: the drag condition of `operations.py` reduced to the replies
    alone (the feedback ignored) made it fail: the operation ended at the reply."""
    rig = drag_rig(core_factory)
    rig.fake.faults.start_drag_delay_s = 1.0 * 20.0  # 1 s real at the rigs' time scale of 20
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    first = rig.drag_start()
    assert first.accepted, first
    sent = rig.wait_dashboard("startdrag", t0)
    time.sleep(0.4)  # the reply has come long since; drag mode has not begun
    assert not rig.fake.snapshot().dragging, "precondition: the start is still pending"
    snap = rig.snap()
    assert snap.control.operation is not None, "the operation ended before drag mode began"
    assert snap.state is RobotState.ENABLED_IDLE
    second = rig.drag_start()
    assert (second.accepted, second.code) == (False, "busy"), second
    end = rig.operation_end("drag_start", t0)
    assert end.data["what"] == "succeeded", end.data
    waited_s = (end.t_ns - sent.time_ns) / 1e9
    assert waited_s >= 0.9, f"succeeded {waited_s:.2f} s after StartDrag(), before drag mode"
    rig.wait_state(RobotState.DRAG)
    assert rig.snap().control.drag_ours
    assert rig.drag_commands(t0) == ["startdrag"]
    assert rig.snap().message == "Drag mode: the arm can be moved by hand."


# -- criterion 1: no motion in drag mode; the next motion after it -----------------------------


def test_in_drag_mode_jog_step_goto_and_plans_are_refused_and_no_servoj_is_sent(
    core_factory: CoreFactory,
) -> None:
    """Criterion 1: in DRAG `jog_start`, `plan_step`, `plan_goto` and `run_plan` are refused
    `state_refused` and the fake robot receives no `ServoJ` while drag mode is on.

    Proven by breaking the product: the DRAG column of `jog_start` in the state table set to `g`
    made it fail: the table let the jog through and the gate refused it (`not_ready`), so no
    `ServoJ` was sent even then."""
    rig = drag_rig(core_factory)
    plan_id = rig.plan_step("x", 1, 5.0)
    t0 = rig.start_drag()
    refusals = {
        "jog_start": rig.jog(1, 1, heartbeats=False)[1],
        "plan_step": rig.submit(
            CommandKind.PLAN_STEP,
            plan_id="p-in-drag",
            frame="base",
            axis="x",
            direction=1,
            step=5.0,
        ),
        "plan_goto": rig.submit(CommandKind.PLAN_GOTO, **rig.plan_goto_params()),
        "run_plan": rig.run_plan(plan_id)[1],
    }
    for name, result in refusals.items():
        assert (result.accepted, result.code) == (False, "state_refused"), (name, result)
    rig.hand([0.0, 4.0, 0.0, 0.0, 0.0, 0.0])
    time.sleep(0.5)
    rig.let_go()
    rig.wait_core_at_rest()
    assert rig.servojs(t0) == [], "ServoJ reached the robot in drag mode"
    assert rig.snap().state is RobotState.DRAG


def test_save_point_works_in_drag_mode_once_the_arm_is_at_rest(core_factory: CoreFactory) -> None:
    """gripper.md 11.4, core.md 7.3 (`save_point` allowed in DRAG, guard G9): refused
    `not_at_rest` while the hand moves the arm; once it is still, accepted with the fake robot's
    joints and pose."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.hand([0.0, 0.0, 0.0, 0.0, 0.0, 5.0])
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
    moving = rig.submit(CommandKind.SAVE_POINT)
    assert (moving.accepted, moving.code) == (False, "not_at_rest"), moving
    rig.let_go()
    rig.wait_core_at_rest()
    result = rig.submit(CommandKind.SAVE_POINT)
    assert result.accepted, result
    data = dict(result.data or {})
    fake = rig.fake.snapshot()
    assert max(abs(a - b) for a, b in zip(data["joints_deg"], fake.joints_deg, strict=True)) < 1e-6
    assert max(abs(a - b) for a, b in zip(data["pose"], fake.tool_pose, strict=True)) < 1e-6
    assert rig.snap().state is RobotState.DRAG


def test_after_drag_mode_the_next_jog_starts_where_the_hand_left_the_arm(
    core_factory: CoreFactory,
) -> None:
    """Criterion 1: `drag_stop` returns to ENABLED_IDLE; the hand moved J1 by about 10 deg; the
    next jog's first target is within `START_TOL_DEG` plus one step bound of where the arm is; a
    plan made before drag mode is void (`arm_moved`)."""
    rig = drag_rig(core_factory)
    plan_id = rig.plan_step("x", 1, 5.0)
    t0 = rig.start_drag()
    rig.hand([-10.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    time.sleep(1.0)
    rig.let_go()
    rig.wait_core_at_rest()
    stop_t = rig.end_drag()
    assert rig.drag_commands(t0) == ["startdrag", "stopdrag"]
    assert rig.operation_end("drag_stop", stop_t).data["what"] == "succeeded"
    rig.wait_core_at_rest()
    # a plan made before drag mode: the arm moved, so it is void
    _, run = rig.run_plan(plan_id)
    assert (run.accepted, run.code) == (False, "plan_void"), run
    assert dict(run.data or {}).get("reason") == "arm_moved", run.data
    # the next jog starts from where the hand left the arm
    left = rig.fake.snapshot().joints_deg
    t1 = time.perf_counter_ns()
    motion_id, result = rig.jog(2, 1)
    assert result.accepted, result
    rig.wait_servoj(1, t1)
    first = parse_servoj(rig.servojs(t1)[0].text)
    bound = START_TOL_DEG + STEP_BOUND_DEG
    off = max(abs(a - b) for a, b in zip(first, left, strict=True))
    assert off <= bound, f"the first target is {off:.3f} deg from the arm (bound {bound:.3f})"
    rig.release(motion_id)
    rig.stop_heartbeats()
    assert rig.wait_motion_end(motion_id).data["end_reason"] == "released"


def test_a_plan_made_before_drag_mode_still_runs_when_the_arm_was_not_moved(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.2: the plans made before drag mode are bound to the arm's position, and
    nothing else voids them."""
    rig = drag_rig(core_factory)
    plan_id = rig.plan_step("x", 1, 5.0)
    rig.start_drag()
    rig.end_drag()
    rig.wait_core_at_rest()
    motion_id, run = rig.run_plan(plan_id)
    assert run.accepted, run
    rig.release(motion_id)
    rig.wait_motion_end(motion_id)


# -- criterion 2: the hand's motion; the settle window after drag mode ---------------------------


def test_the_hand_moving_the_arm_in_drag_mode_latches_nothing_and_changes_no_state(
    core_factory: CoreFactory,
) -> None:
    """Criterion 2 and gripper.md 11.2: one joint moved by hand at 5 deg/s for 5 s: only DRAG is
    published, nothing latches, no notice. (The fake robot keeps `enable_status` 1 and reads
    mode 6 while dragging.)"""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    before = rig.fake.snapshot().joints_deg[0]
    rig.hand([-5.0, 0.0, 0.0, 0.0, 0.0, 0.0])

    def quiet() -> bool:
        snap = rig.snap()
        return (
            snap.state is RobotState.DRAG
            and not snap.control.stop.latched
            and not snap.control.external_latched
        )

    stays(quiet, 5.0, "drag mode under the hand stayed DRAG with nothing latched")
    rig.let_go()
    moved = before - rig.fake.snapshot().joints_deg[0]
    assert moved > 20.0, f"precondition: the hand moved J1 by {moved:.1f} deg"
    assert rig.states_after(t0) == [], rig.states_after(t0)
    assert rig.latches(t0) == []
    assert rig.drag_notices(t0) == []
    assert rig.servojs(t0) == []


def test_the_arm_coming_to_rest_within_the_settle_window_after_drag_mode_is_never_external(
    core_factory: CoreFactory,
) -> None:
    """Criterion 2, gripper.md 11.2 and rulings 59 and 68: after `drag_stop` the fake arm drifts
    for 0.3 s (mode 7) and is then still; the state is ENABLED_IDLE throughout, nothing latches.
    While it drifts `drag_start` is refused `not_at_rest` (guard G3).

    Proven by breaking the product: the line of `_supervise_drag_locked` that opens the settle
    window on `decision.ended` replaced by `pass` made it fail: the drifting arm was
    `external_control` and `drag_start` was refused `state_refused`."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = rig.end_drag()
    rig.hand([0.0, 0.0, 0.0, 0.0, 0.0, 3.0])
    wait_until(lambda: not rig.snap().control.at_rest, 0.5, "the drift seen")
    refused = rig.drag_start()
    assert (refused.accepted, refused.code) == (False, "not_at_rest"), refused
    time.sleep(0.3)
    rig.let_go()
    rig.wait_core_at_rest()
    time.sleep(1.2)  # past SETTLE_TIMEOUT_S
    snap = rig.snap()
    assert rig.states_after(t0) == ["enabled_idle"], rig.states_after(t0)
    assert snap.state is RobotState.ENABLED_IDLE
    assert not snap.control.stop.latched
    assert not snap.control.external_latched
    assert rig.drag_commands(t0) == ["stopdrag"]


@pytest.mark.serial  # a: not_settled 0.7 to 1.4 s after drag mode ended
def test_the_arm_still_moving_past_the_settle_time_after_drag_mode_latches_not_settled(
    core_factory: CoreFactory,
) -> None:
    """Criterion 2 and core.md 6.2: the fake arm drifting on after drag mode of ours ended is the
    fault `not_settled` (a fault latch: the reset rung, `ResetRobot()` at once), not external
    control; it latches about `SETTLE_TIMEOUT_S` (1.0 s) after drag mode was seen off."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = rig.end_drag()
    off_ns = time.perf_counter_ns()
    rig.hand([0.0, 0.0, 0.0, 0.0, 0.0, 3.0])
    latched = rig.wait_stop_event("latched", t0, timeout_s=4.0)
    rig.let_go()
    assert latched.data["cause"] == "not_settled", latched.data
    assert latched.data["phase"] == "reset_robot", latched.data
    after_s = (latched.t_ns - off_ns) / 1e9
    assert 0.7 <= after_s <= 1.4, f"not_settled {after_s:.2f} s after drag mode ended"
    rig.wait_dashboard("resetrobot", t0)
    assert not rig.snap().control.external_latched
    assert "external_control" not in rig.states_after(t0), rig.states_after(t0)


# -- criterion 3: the speed rule ----------------------------------------------------------------


def test_the_arm_moved_by_hand_too_fast_latches_drag_speed_at_the_planned_stop_rung(
    core_factory: CoreFactory,
) -> None:
    """Criterion 3 and gripper.md 11.3 rule 1: J1 turned by hand so that the tool moves at 1.15
    times the limit (1.2 x the 250 mm/s tool cap): Stop latches with cause `drag_speed` in the
    planned-stop phase, the message gives the limit, `StopDrag()` is sent, and with drag mode then
    off and the arm still no `ResetRobot()` follows; the sequence reaches `at_rest`.

    Proven by breaking the product: `fault=False` changed to `fault=True` in the `drag_speed`
    latch of `_supervise_drag_locked` made it fail (phase `reset_robot`)."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.hand([-rig.j1_speed_for(1.15 * DRAG_SPEED_LIMIT_MM_S), 0.0, 0.0, 0.0, 0.0, 0.0])
    latched = rig.wait_stop_event("latched", t0, timeout_s=2.0)
    assert latched.data["cause"] == "drag_speed", latched.data
    assert latched.data["phase"] == "planned_stop", latched.data
    assert "300 mm/s" in latched.message, latched.message
    assert "drag_speed" in latched.message, latched.message
    rig.wait_dashboard("stopdrag", t0)
    assert rig.commands_after(t0)[0] == "stopdrag", rig.commands_after(t0)
    rig.wait_stop_event("at_rest", t0, timeout_s=4.0)
    time.sleep(0.5)
    assert rig.dashboard_named("resetrobot", t0) == []
    assert len(rig.latches(t0)) == 1
    snap = rig.snap()
    assert snap.state is RobotState.STOP_LATCHED
    assert snap.control.stop.cause == "drag_speed"
    assert not snap.control.drag_ours
    assert not rig.fake.snapshot().dragging


def test_the_arm_moved_by_hand_just_under_the_drag_speed_limit_latches_nothing(
    core_factory: CoreFactory,
) -> None:
    """Criterion 3: at 0.9 times the limit for 1.5 s nothing latches and drag mode stays on.

    Proven by breaking the product: the tool cap given to `DragFacts` as 0.7 times its value (a
    limit below the hand's speed) made it fail: Stop latched."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.hand([-rig.j1_speed_for(0.9 * DRAG_SPEED_LIMIT_MM_S), 0.0, 0.0, 0.0, 0.0, 0.0])
    stays(
        lambda: not rig.snap().control.stop.latched and rig.snap().state is RobotState.DRAG,
        1.5,
        "drag mode at 0.9 x the limit stayed on with nothing latched",
    )
    rig.let_go()
    assert rig.latches(t0) == []
    assert rig.drag_commands(t0) == []


# -- criterion 4: the limit-margin rule ---------------------------------------------------------


def test_a_joint_dragged_to_its_soft_limit_ends_drag_mode_with_the_notice_and_no_latch(
    core_factory: CoreFactory,
) -> None:
    """Criterion 4 and gripper.md 11.3 rule 2: J1 dragged up to its soft limit (167 deg): the
    server sends `StopDrag()` by itself (a `drag_stop` of origin `server`), the notice
    `drag_ended_limit` names J1, nothing latches, the state is ENABLED_IDLE; then a jog outward and
    a new `drag_start` are refused `at_limit` and a jog inward is accepted.

    Proven by breaking the product: `limit_joint` fed None to `DragFacts` made it fail: no
    `StopDrag()`, drag mode stayed on past the limit."""
    rig = drag_rig(core_factory, enable=False)
    start = list(rig.fake.snapshot().joints_deg)
    start[0] = soft_upper(1) - 4.0
    rig.fake.set_joints(start)
    rig.wait_state(RobotState.DISABLED)
    rig.enable()
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.hand([4.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    rig.wait_dashboard("stopdrag", t0, timeout_s=3.0)
    rig.let_go()
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.wait_no_operation()
    j1 = rig.fake.snapshot().joints_deg[0]
    assert j1 >= soft_upper(1), f"precondition: J1 at {j1} deg reached its soft limit"
    notices = rig.notices("drag_ended_limit", t0)
    assert [n.message for n in notices] == [LIMIT_NOTICE.format(n=1)], [n.message for n in notices]
    ops = rig.operations("drag_stop", t0)
    assert ops, "no drag_stop operation"
    assert {e.data["origin"] for e in ops} == {"server"}, [e.data for e in ops]
    assert rig.operation_end("drag_stop", t0).data["what"] == "succeeded"
    assert rig.drag_commands(t0) == ["stopdrag"]
    assert rig.latches(t0) == []
    assert not rig.snap().control.drag_ours
    rig.wait_core_at_rest()
    result = rig.drag_start()
    assert (result.accepted, result.code) == (False, "at_limit"), result
    assert dict(result.data or {}) == {"joint": 1}
    assert rig.jog_refused(1, 1) == "at_limit"
    rig.short_jog(1, -1)


# -- criterion 5: the unattended rule (10 s, tested once) ----------------------------------------


@pytest.mark.serial  # a: drag mode ended within -0.05/+0.5 s of 10 s
def test_nobody_in_control_for_ten_seconds_ends_drag_mode_and_the_idle_timer_waits_for_it(
    core_factory: CoreFactory,
) -> None:
    """Criterion 5 and gripper.md 11.3 rule 3: the attendance clock untouched for
    `DRAG_UNATTENDED_S` ends drag mode with `drag_ended_unattended`, by a `drag_stop` of origin
    `server`, no latch; the idle timer (2 s here) never submits `auto_disable` from DRAG, and
    disables the arm once drag mode is over.

    Proven by breaking the product: `unattended_s` fed 0.0 to `DragFacts` made it fail: no
    `StopDrag()`."""
    rig = drag_rig(core_factory, idle_disable_s=2.0)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.attendance.hold(t0)
    stays(lambda: rig.snap().state is RobotState.DRAG, DRAG_UNATTENDED_S - 0.3, "drag kept on")
    assert rig.commands_after(t0) == [], "a command reached the robot before 10 s unattended"
    stop_drag = rig.wait_dashboard("stopdrag", t0, timeout_s=1.5)
    after_s = (stop_drag.time_ns - t0) / 1e9
    assert DRAG_UNATTENDED_S - 0.05 <= after_s <= DRAG_UNATTENDED_S + 0.5, after_s
    notices = rig.notices("drag_ended_unattended", t0)
    assert [n.message for n in notices] == [UNATTENDED_NOTICE]
    assert {e.data["origin"] for e in rig.operations("drag_stop", t0)} == {"server"}
    rig.wait_state(RobotState.DISABLED, timeout_s=6.0)
    assert rig.latches(t0) == []
    disables = rig.operations("disable", t0)
    assert disables, "the idle timer did not disable after drag mode"
    assert min(e.t_ns for e in disables) > stop_drag.time_ns, "auto_disable from DRAG"
    assert {e.data["origin"] for e in disables} == {"idle_timer"}


# -- criterion 8: a failed drag_start; a failed drag_stop from each source -----------------------


def test_a_drag_start_the_controller_ignores_leaves_enabled_idle_and_sends_no_stop_drag(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8: with `start_drag_ignored` the operation fails `timeout` (3 s); the state is
    ENABLED_IDLE with `drag_ours` false, and no `StopDrag()` is sent.

    `start_failed` called with 1 in place of the view's `drag_status` did NOT make it fail: the
    next supervisor cycle sees `drag_status == 0` "after drag mode was seen on" (ruling 118(b))
    and ends `drag_ours` at once, so nothing observable differs. The other half of that rule
    (`start_failed` with 0 when drag mode is on) is proven in the faults file."""
    rig = drag_rig(core_factory)
    rig.fake.faults.start_drag_ignored = True
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    end = rig.operation_end("drag_start", t0, timeout_s=5.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "timeout"), end.data
    time.sleep(0.3)
    snap = rig.snap()
    assert snap.state is RobotState.ENABLED_IDLE
    assert not snap.control.drag_ours
    assert not snap.control.stop.latched
    assert rig.drag_commands(t0) == ["startdrag"]


def _assert_drag_stop_failed(rig: DragRig, after_ns: int) -> None:
    """A `drag_stop` that the controller ignored: Stop latched with `drag_stop_failed` at the
    planned-stop rung; while drag mode is on the sequence is not at rest and `clear_stop` is
    `stop_in_progress`; the escalation's `ResetRobot()` and then `DisableRobot()` follow (the
    fake robot's disable ends drag mode), and only then is the sequence at rest."""
    latched = rig.wait_stop_event("latched", after_ns, timeout_s=5.0)
    assert latched.data["cause"] == "drag_stop_failed", latched.data
    assert latched.data["phase"] == "planned_stop", latched.data
    end = rig.operation_end("drag_stop", after_ns)
    assert end.data["what"] == "failed", end.data
    assert rig.fake.snapshot().dragging, "precondition: drag mode still on"
    clear = rig.submit(CommandKind.CLEAR_STOP)
    assert (clear.accepted, clear.code) == (False, "stop_in_progress"), clear
    reset = rig.wait_dashboard("resetrobot", latched.t_ns, timeout_s=3.0)
    assert rig.stop_event("at_rest", after_ns) is None, "at rest with drag mode still on"
    disable = rig.wait_dashboard("disablerobot", reset.time_ns, timeout_s=3.0)
    assert disable.time_ns > reset.time_ns
    rig.wait_stop_event("at_rest", after_ns, timeout_s=4.0)
    assert len(rig.latches(after_ns)) == 1


def test_a_drag_stop_from_the_toggle_that_the_controller_ignores_latches_drag_stop_failed(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8 from the operator's toggle (the times are checked in the faults file).

    Proven by breaking the product: the condition of the `drag_stop_failed` latch of
    `_finish_operation_locked` made false made it fail (no latch, the arm left compliant); the
    session-rule variant below failed too."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.drag_stop().accepted
    _assert_drag_stop_failed(rig, t0)


def test_a_drag_stop_of_the_limit_rule_that_the_controller_ignores_latches_drag_stop_failed(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8 from rule 2 (the limit margin)."""
    rig = drag_rig(core_factory, enable=False)
    start = list(rig.fake.snapshot().joints_deg)
    start[0] = soft_upper(1) - 2.0
    rig.fake.set_joints(start)
    rig.wait_state(RobotState.DISABLED)
    rig.enable()
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    rig.hand([4.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    rig.wait_dashboard("stopdrag", t0, timeout_s=3.0)
    rig.let_go()
    assert len(rig.notices("drag_ended_limit", t0)) == 1
    _assert_drag_stop_failed(rig, t0)


def test_a_drag_stop_of_the_unattended_rule_that_the_controller_ignores_latches_drag_stop_failed(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8 from rule 3: the attendance clock held 11 s in the past makes the rule apply at
    once (its 10 s are tested once, above)."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    rig.attendance.hold(t0 - int((DRAG_UNATTENDED_S + 1.0) * 1e9))
    rig.wait_dashboard("stopdrag", t0, timeout_s=2.0)
    assert len(rig.notices("drag_ended_unattended", t0)) == 1
    _assert_drag_stop_failed(rig, t0)


def test_a_drag_stop_of_the_session_rule_that_the_controller_ignores_latches_drag_stop_failed(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8 from rule 4: the dashboard link dropped in drag mode; when it is back the
    server's `drag_stop` is ignored."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    rig.fake.drop_connections("dashboard")
    rig.wait_dashboard("stopdrag", t0, timeout_s=6.0)
    assert len(rig.notices("drag_ended_session", t0)) == 1
    _assert_drag_stop_failed(rig, t0)


# -- criterion 10: drag mode that this session did not start --------------------------------------


def test_drag_mode_started_elsewhere_without_a_session_is_external_control_and_stop_ends_it(
    core_factory: CoreFactory,
) -> None:
    """Criterion 10 and core.md 7.6: drag mode turned on directly on the fake robot while the arm
    is enabled but not by this session: EXTERNAL_CONTROL with `drag_started_elsewhere` and its
    message; Stop sends `StopDrag()` as its first command; after Clear Stop the state follows the
    derivation (ENABLED_UNCLAIMED).

    Proven by breaking the product: the term `self._drag and drag_on` removed from the Stop
    sequencer's `drag_ours` input AND the drag supervisor of ruling 134
    (`_supervise_drag_under_stop_locked`) made to return at once made it fail: no `StopDrag()`.
    (Either change alone is covered by the other: the supervisor sends the `StopDrag()` anyway.)"""
    rig = drag_rig(core_factory, enable=False)
    rig.fake.set_power(powered=True, enabled=True)
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    rig.fake.set_dragging(True)
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    snap = rig.snap()
    assert snap.reason == "drag_started_elsewhere", snap.reason
    assert snap.message == ELSEWHERE_MESSAGE, snap.message
    assert not snap.control.drag_ours
    assert not snap.control.external_latched  # derived, not latched: no session
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_dashboard("stopdrag", t0)
    assert rig.commands_after(t0)[0] == "stopdrag", rig.commands_after(t0)
    rig.wait_stop_event("at_rest", t0)
    assert not rig.fake.snapshot().dragging
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    assert rig.drag_commands() == ["stopdrag"]


def test_drag_mode_started_elsewhere_in_an_enabled_session_latches_and_stop_ends_it(
    core_factory: CoreFactory,
) -> None:
    """Criterion 10 and core.md 6.2: with the session enabled, drag mode this server did not start
    is the latched `drag_started_during_session` (M4); Stop sends `StopDrag()` first; after Clear
    Stop the state follows the derivation (still EXTERNAL_CONTROL until acknowledged)."""
    rig = drag_rig(core_factory)
    rig.fake.set_dragging(True)
    wait_until(lambda: rig.snap().control.external_latched, 2.0, "the external latch")
    snap = rig.snap()
    assert snap.control.external_reason == "drag_started_during_session", snap.control
    assert snap.state is RobotState.EXTERNAL_CONTROL
    assert not snap.control.session_enabled
    assert not snap.control.drag_ours
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_dashboard("stopdrag", t0)
    assert rig.commands_after(t0)[0] == "stopdrag", rig.commands_after(t0)
    rig.wait_stop_event("at_rest", t0)
    rig.clear_stop()
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    assert rig.snap().control.external_reason == "drag_started_during_session"
    assert rig.submit(CommandKind.ACKNOWLEDGE_EXTERNAL).accepted
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    assert rig.drag_commands() == ["stopdrag"]


# -- criterion 11: drag mode not reported in the robot's mode -------------------------------------


def test_drag_mode_not_reported_in_the_mode_is_still_drag_and_admits_no_motion(
    core_factory: CoreFactory,
) -> None:
    """Criterion 11 and the gate's rule R10: the controller says mode 5 (7 while the hand moves it)
    while `drag_status` is 1: the state is DRAG, a jog is refused, no `ServoJ` is sent.

    Proven by breaking the product: D10 of `derive_state` reduced to `mode == 6` made it fail
    (the state never became DRAG). The gate's own R10 is proven by the stream test of the faults
    file."""
    rig = drag_rig(core_factory)
    rig.fake.faults.drag_mode_not_reported = True
    t0 = rig.start_drag()
    assert rig.snap().feedback is not None
    assert rig.snap().feedback.packet.robot_mode == 5  # type: ignore[union-attr]
    assert rig.snap().feedback.packet.drag_status == 1  # type: ignore[union-attr]
    assert rig.jog_refused(1, 1) == "state_refused"
    rig.hand([0.0, 0.0, 0.0, 0.0, 0.0, 4.0])
    stays(lambda: rig.snap().state is RobotState.DRAG, 0.6, "DRAG with mode 7")
    assert rig.jog_refused(2, 1) == "state_refused"
    rig.let_go()
    assert rig.latches(t0) == []
    assert rig.servojs(t0) == []


# -- ruling 118(a) ------------------------------------------------------------------------------


def test_the_arm_disabled_from_outside_during_drag_mode_is_disabled_elsewhere_after_it(
    core_factory: CoreFactory,
) -> None:
    """Ruling 118(a): while drag mode is ours the disabled-elsewhere row is suspended, and its
    comparison value is kept; the arm disabled from outside during drag mode (the fake robot's
    `set_power`, which leaves drag mode on) is reported as `disabled_elsewhere` once drag mode has
    ended, and the session does not stay "enabled" on a disabled arm.

    Proven by breaking the product: `ExternalFacts.drag_ours` fed false by the core made it fail
    (latched during drag mode); the kept comparison value of `external.py` made to update
    (`if False and facts.drag_ours ...`) made it fail too: nothing was ever latched."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.fake.set_power(powered=True, enabled=False)
    stays(
        lambda: rig.snap().state is RobotState.DRAG and not rig.snap().control.external_latched,
        0.5,
        "nothing latched while drag mode is ours",
    )
    assert rig.fake.snapshot().dragging, "precondition: drag mode still on after the disable"
    assert rig.drag_stop().accepted
    wait_until(lambda: rig.snap().control.external_latched, 3.0, "disabled_elsewhere latched")
    snap = rig.snap()
    assert snap.control.external_reason == "disabled_elsewhere", snap.control
    assert not snap.control.session_enabled
    assert snap.state is RobotState.EXTERNAL_CONTROL
    assert rig.drag_commands(t0) == ["stopdrag"]


def test_the_arm_disabled_and_enabled_again_from_outside_during_drag_mode_latches_nothing(
    core_factory: CoreFactory,
) -> None:
    """Ruling 118(a): a value that only read differently while drag mode was on and has returned
    latches nothing."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.fake.set_power(powered=True, enabled=False)
    time.sleep(0.3)
    rig.fake.set_power(powered=True, enabled=True)
    time.sleep(0.3)
    rig.end_drag()
    stays(
        lambda: (
            not rig.snap().control.external_latched and rig.snap().state is RobotState.ENABLED_IDLE
        ),
        0.5,
        "nothing latched",
    )
    assert rig.snap().control.session_enabled
    assert rig.latches(t0) == []


# -- two robots ---------------------------------------------------------------------------------


def test_drag_mode_on_one_robot_changes_nothing_on_the_other(core_factory: CoreFactory) -> None:
    """Drag mode, its hand motion, its end by the limit rule and a Stop on r0 change nothing on r1:
    r1 stays ENABLED_IDLE, receives no drag command and jogs meanwhile."""
    r0 = drag_rig(core_factory, robot_id="r0")
    r1 = drag_rig(core_factory, robot_id="r1")
    r0.start_drag()
    r0.hand([0.0, 0.0, 0.0, 0.0, 0.0, 5.0])
    assert r1.snap().state is RobotState.ENABLED_IDLE
    assert not r1.snap().control.drag_ours
    r1.short_jog(2, 1)
    r0.let_go()
    assert r0.stop().accepted
    r0.wait_stop_event("at_rest")
    r1.wait_core_at_rest()
    assert r1.snap().state is RobotState.ENABLED_IDLE
    assert not r1.snap().control.stop.latched
    assert r1.drag_commands() == []
    assert r0.drag_commands() == ["startdrag", "stopdrag"]
    assert r0.snap().state is RobotState.STOP_LATCHED
    assert r1.snap().control.drag_ours is False
    assert r0.snap().control.stop.phase is StopPhase.AT_REST
