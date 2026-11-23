"""Rulings 74 and 76: a Stop latched by a motion fault starts at the reset rung, through the real
core against the fake robot.

- For each kind of fault latch (a fault the loop finds, a frozen follower's `tracking_error` or
  `stalled`; a stream the core ends for an event, ruling 73, an alarm; and `not_settled`, ruling
  59): the latch event names the reset rung, `ResetRobot()` reaches the fake robot within one
  supervisor cycle of it, and only once; the arm stops there and nothing else is sent; an arm that
  was held back and is then freed stays where it is (the controller's target was cleared); Clear
  Stop sends `Continue()` when the fake robot reports its queue as not running; the next jog
  works.
- The escalation from a fault latch, timed from the latch: `DisableRobot()` 1.0 s after it when
  the arm ignores the reset, the E-stop instruction 2.5 s after it when the arm ignores the
  disable too.
- Without the `power` grant no stream can run and, since ruling 167, there is no Stop latch: a Stop
  on an arm moved from elsewhere latches nothing, runs no sequence and sends nothing.

The operator's Stop during a jog (planned stop first, no `ResetRobot()`) is in
`test_motion_stop.py`; every injected stream fault checks its latch in `tests/faultcases.py`.
Every test measures real time, so the file runs in the serial pass.
"""

from __future__ import annotations

import time

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory
from tests.motionrig import (
    FAULT_DISABLE_AFTER_S,
    FAULT_ESTOP_AFTER_S,
    QUERIES,
    RUNG_TOLERANCE_S,
    SETTLE_TIMEOUT_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    TICK_S,
    MotionRig,
    build,
    enabled_rig,
    ms,
    parse_servoj,
    stays,
)
from tests.support import wait_until

# The expected Stop cause (and record fault) of each kind; the loop's first finding decides
# between tracking_error and stalled for a frozen follower (ruling 75).
KIND_CAUSES: dict[str, frozenset[str]] = {
    "frozen_follower": frozenset({"tracking_error", "stalled"}),
    "alarm": frozenset({"alarm"}),
    "not_settled": frozenset({"not_settled"}),
}


def _fault_during_a_jog(rig: MotionRig, kind: str) -> str:
    """Jog J1, make the fault of `kind`, wait for the motion's end; returns its id."""
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    if kind == "frozen_follower":
        rig.fake.faults.follower_frozen = True
    elif kind == "alarm":
        rig.fake.set_alarms(controller=[22])
    else:
        rig.fake.faults.follower_ignores_stop_hold = True
        rig.release(motion_id)
    try:
        rig.wait_motion_end(motion_id, 6.0)
    finally:
        rig.stop_heartbeats()
    return motion_id


@pytest.mark.serial  # a: the last ServoJ within a tick plus 0.02 s of the latch
@pytest.mark.parametrize("kind", list(KIND_CAUSES))
def test_a_fault_latch_resets_at_once_and_the_freed_arm_stays_where_it_is(
    core_factory: CoreFactory, kind: str
) -> None:
    rig = enabled_rig(core_factory)
    # the fake robot reports its queue as not running after the reset, so Clear Stop must send
    # Continue() (core.md 7.3)
    rig.fake.faults.reset_stops_queue = True
    t0 = time.perf_counter_ns()
    motion_id = _fault_during_a_jog(rig, kind)
    record = rig.record(motion_id)
    assert record["fault"] in KIND_CAUSES[kind], record["fault"]
    if kind == "not_settled":
        assert record["end_reason"] == "released", record["end_reason"]
        held_s = (record["ended_ns"] - record["profile_end_ns"]) / 1e9
        assert abs(held_s - SETTLE_TIMEOUT_S) <= TICK_S + 0.02, held_s
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == record["fault"], (stop, record["fault"])
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    assert latched.data["cause"] == stop.cause
    reset = rig.assert_reset_at_latch(latched)

    # the reset stopped the arm: the sequence ends at rest within the reset rung, sending nothing
    # more (no DisableRobot), and never sends the reset twice
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    # nothing streamed after the reset (ruling 74), nor later than one tick after the latch
    rig.assert_no_servoj_after(reset)
    last = rig.servojs(t0)[-1]
    assert ms(last.time_ns - latched.t_ns) <= (TICK_S + 0.02) * 1000
    assert at_rest.t_ns - latched.t_ns < STOP_RESET_TIMEOUT_S * 1e9, ms(at_rest.t_ns - latched.t_ns)
    held = rig.wait_fake_at_rest()
    time.sleep(0.3)
    rig.assert_one_reset(t0)
    commands = {r.name for r in rig.dashboard_received(t0)}
    assert commands - QUERIES == {"resetrobot"}, commands
    assert rig.snap().control.stop.phase is StopPhase.AT_REST

    # the arm that was held back is freed: it stays where it is (before ruling 74 a frozen
    # follower went on about 2.5 deg to its last target once freed, with the sequence at rest)
    if kind == "frozen_follower":
        target_j1 = parse_servoj(last.text)[0]
        assert target_j1 - held[0] > 1.0, "precondition: the arm was held back from its target"
        rig.fake.faults.follower_frozen = False
    elif kind == "not_settled":
        rig.fake.faults.follower_ignores_stop_hold = False
    time.sleep(0.5)
    freed = rig.wait_fake_at_rest()
    moved = max(abs(a - b) for a, b in zip(freed, held, strict=True))
    assert moved <= 0.01, f"the freed arm moved {moved:.3f} deg"

    if kind == "alarm":
        # the alarm reset the session: Clear Stop, Clear Errors and Enable, as the operator does
        rig.recover()
    else:
        # Clear Stop works and sends Continue() for the queue the reset left not running;
        # nothing but queries was sent between the latch and Clear Stop (ruling 22)
        assert not rig.fake.snapshot().queue_running, "precondition: the queue is not running"
        t_clear = time.perf_counter_ns()
        assert not rig.dashboard_named("continue", t0)
        rig.clear_stop()
        continues = rig.dashboard_named("continue", t_clear)
        assert len(continues) == 1, continues
        wait_until(lambda: rig.fake.snapshot().queue_running, 2.0, "the queue running")
        assert rig.snap().control.session_enabled
    rig.jog_works()


@pytest.mark.serial  # a: the rungs within 0.1 s of their times
@pytest.mark.parametrize("rung", ["disable_robot", "estop_required"])
def test_a_fault_latch_escalates_on_schedule_from_the_latch(
    core_factory: CoreFactory, rung: str
) -> None:
    """Ruling 76: from a fault latch the rungs are timed from the latch: `ResetRobot()` at once,
    `DisableRobot()` 1.0 s after it if the arm is not at rest, the E-stop instruction 2.5 s after
    it. The fault is a stopped queue during a jog (`gate_failed`); the fake arm keeps drifting
    after the stream ends (`follower_ignores_stop_hold`) and ignores the reset (and the disable)."""
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True
    faults.reset_ignored = True
    faults.disable_ignored = rung == "estop_required"
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.fake.set_queue(running=False, paused=False)
    rig.wait_motion_end(motion_id)
    rig.stop_heartbeats()
    assert rig.record(motion_id)["fault"] == "gate_failed"
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    assert latched.data["cause"] == "gate_failed"
    rig.assert_reset_at_latch(latched)
    time.sleep(0.2)
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: still drifting"
    disable = rig.wait_dashboard("disablerobot", latched.t_ns, 3.0)
    delay_s = (disable.time_ns - latched.t_ns) / 1e9
    assert abs(delay_s - FAULT_DISABLE_AFTER_S) <= RUNG_TOLERANCE_S, delay_s
    escalated = rig.stop_event("escalated", latched.t_ns, "disable_robot")
    assert escalated is not None
    assert abs(ms(escalated.t_ns - latched.t_ns) / 1000 - FAULT_DISABLE_AFTER_S) <= (
        RUNG_TOLERANCE_S
    )
    if rung == "estop_required":
        event = rig.wait_stop_event("escalated", latched.t_ns, "estop_required", 4.0)
        delay_s = (event.t_ns - latched.t_ns) / 1e9
        assert abs(delay_s - FAULT_ESTOP_AFTER_S) <= RUNG_TOLERANCE_S, delay_s
        assert rig.snap().control.stop.phase is StopPhase.ESTOP_REQUIRED
        assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: drifting"
        rig.fake.press_estop()  # the physical E-stop is the safety device
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    rig.wait_fake_at_rest()
    rig.assert_one_reset(t0)
    assert len(rig.dashboard_named("disablerobot", t0)) == 1
    commands = {r.name for r in rig.dashboard_received(t0) if r.time_ns <= at_rest.t_ns}
    assert commands - QUERIES == {"resetrobot", "disablerobot"}, commands
    assert rig.snap().control.stop.latched


def test_without_the_power_grant_stop_latches_nothing_and_sends_nothing(
    core_factory: CoreFactory,
) -> None:
    """Rulings 76 and 167 (`core.md` 3.1 and 7.3, `motion.md` 12): "without the `power` grant
    nothing is sent". Without `power` the motion thread does not exist (ruling 66), so a jog is
    refused, and since ruling 167 the robot has no Stop latch: a Stop on an arm moved from elsewhere
    is accepted with `latched` false and `sent_to_robot` false, sets no latch, runs no sequence (no
    rung, so no `ResetRobot()`, no `DisableRobot()`, no E-stop instruction), publishes no `stop`
    event and sends no command (only the queries of monitoring); Clear Stop is refused
    `phase_locked` (the capability's reason, never `not_latched`).

    Proven by breaking the product: the early return of `RobotCore._stop_locked` for a robot
    without `power` removed (the latch put back) fails this test, as it fails the cases of
    `test_stop_without_power.py` (B200)."""
    config = FakeRobotConfig(time_scale=20.0, initial_enabled=True)
    rig = build(core_factory, granted=ALL_CAPABILITIES - {Capability.POWER}, fake_config=config)
    t0 = time.perf_counter_ns()
    _, result = rig.jog(1, 1)
    assert not result.accepted, result
    rig.fake.set_joint_speeds([0.0, 2.0, 0.0, 0.0, 0.0, 0.0])
    time.sleep(0.3)
    t_stop = time.perf_counter_ns()
    stop = rig.stop()
    assert stop.accepted, stop
    assert stop.data["latched"] is False, stop.data
    assert stop.data["sent_to_robot"] is False, stop.data

    def nothing_came() -> bool:
        stop_state = rig.snap().control.stop
        no_command = {r.name for r in rig.dashboard_received(t0)} <= QUERIES
        return not (stop_state.latched or stop_state.phase or rig.events_of("stop", t_stop)) and (
            no_command
        )

    # past the E-stop rung of the old sequence (4.0 s from its latch): nothing of it comes
    stays(
        nothing_came,
        STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S + 1.6,
        "a latch, a Stop event or a command came for a robot without the power grant",
    )
    refused = rig.submit(CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "phase_locked"), refused
    rig.fake.set_joint_speeds([0.0] * 6)
    rig.wait_fake_at_rest()
    names = {r.name for r in rig.dashboard_received(t0)}
    assert names <= QUERIES, names
    assert rig.fake.snapshot().servoj_total == 0
    assert not rig.events_of("motion", t0)
    assert not rig.events_of("stop", t0)
