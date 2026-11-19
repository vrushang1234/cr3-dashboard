"""T5.10 criteria 5 and 6 through the real core: every fault of a stream, mid-jog, mid-step, on
the first tick and during the planned stop (`M5-phase3-motion.md` 7.1 and 10.1, `motion.md` 6, 7
and 11, rulings 57c, 60, 73, 74 and 76).

Each case asserts on the product (the motion's end reason and fault, its record, the Stop latch
and its exact cause, the Stop sequence starting at the reset rung) and on what the fake robot
received and did (no `ServoJ` later than one tick after the event that forbids it, `ResetRobot()`
at the latch and only once, `DisableRobot()` only where the arm cannot be shown at rest, by the
fake robot's own record of arrivals; the arm at rest, and still once the fault is undone), then
recovers as an operator would and checks that the next motion moves the arm. The checks are in
`tests/faultcases.py`. The feedback faults are in `test_feedback_during_motion.py`.

Every test measures real time (the one-tick bound), so the file runs in the serial pass.
"""

from __future__ import annotations

import itertools
import time

import pytest

from backend.core.state_machine import CommandKind
from tests.conftest import CoreFactory
from tests.faultcases import (
    ALARM,
    DASHBOARD,
    DASHBOARD_AT_REST,
    DISABLED,
    ESTOP,
    FEEDBACK_DROPPED,
    FEEDBACK_SILENT,
    FROZEN,
    JUMP,
    LAGGING,
    LOCK_LOST,
    MOTION_LINK,
    NOT_READ,
    QUEUE,
    RULING_76_CAUSE,
    SERVOJ_ERROR,
    FaultCase,
    run_case,
)
from tests.motionrig import (
    HEARTBEAT_TIMEOUT_S,
    ONE_TICK_S,
    TICK_S,
    enabled_rig,
    ms,
    parse_servoj,
)

pytestmark = pytest.mark.serial

MID_JOG = [
    FROZEN,
    LAGGING,
    JUMP,
    MOTION_LINK,
    SERVOJ_ERROR,
    NOT_READ,
    ALARM,
    ESTOP,
    DISABLED,
    QUEUE,
    DASHBOARD,
    DASHBOARD_AT_REST,
    LOCK_LOST,
]
MID_STEP = [FROZEN, MOTION_LINK, SERVOJ_ERROR, ALARM, ESTOP, DISABLED, QUEUE, DASHBOARD, LOCK_LOST]
FIRST_TICK = [FROZEN, MOTION_LINK, SERVOJ_ERROR, NOT_READ, ALARM, DISABLED, QUEUE]
STOPPING = [MOTION_LINK, SERVOJ_ERROR, ALARM, ESTOP, DISABLED, QUEUE, DASHBOARD]


def test_each_event_that_ends_a_stream_expects_one_exact_cause() -> None:
    """Ruling 76's names, one per case, so that a wrong name fails: the Stop cause and the
    record's fault are both exactly this name (an alarm and the E-stop are `alarm`)."""
    ended_by_the_core = [ALARM, ESTOP, DISABLED, QUEUE, DASHBOARD, DASHBOARD_AT_REST]
    ended_by_the_core += [FEEDBACK_DROPPED, FEEDBACK_SILENT]
    assert {case.name for case in ended_by_the_core} == set(RULING_76_CAUSE)
    for case in ended_by_the_core:
        assert case.faults == {RULING_76_CAUSE[case.name]}, case.name
        assert case.latch == "fault", case.name
    assert set(RULING_76_CAUSE.values()) == {
        "alarm",
        "gate_failed",
        "dashboard_down",
        "stale_feedback",
    }


@pytest.mark.parametrize("case", MID_JOG, ids=str)
def test_a_fault_mid_jog(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_jog")


@pytest.mark.parametrize("case", MID_STEP, ids=str)
def test_a_fault_mid_step(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_step")


@pytest.mark.parametrize("case", FIRST_TICK, ids=str)
def test_a_fault_on_the_first_tick(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "first_tick")


@pytest.mark.parametrize("case", STOPPING, ids=str)
def test_a_fault_during_the_planned_stop(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "stopping")


def test_heartbeats_that_stop_end_the_jog_after_the_timeout_with_no_latch(
    core_factory: CoreFactory,
) -> None:
    """T5.10 criterion 3, `motion.md` 11: the stop begins 300 to 360 ms after the newest effective
    heartbeat, `heartbeat_lost`, no latch; a later heartbeat restarts nothing."""
    rig = enabled_rig(core_factory)
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    last_ns = rig.stop_heartbeats()
    cruise_step = 4.5 * TICK_S
    # a heartbeat for this motion after the stop began, with a fresh effective time
    time.sleep(HEARTBEAT_TIMEOUT_S + 0.1)
    rig.submit(
        CommandKind.MOTION_HEARTBEAT, motion_id=motion_id, effective_ns=time.perf_counter_ns()
    )
    end = rig.wait_motion_end(motion_id)
    assert end.data["end_reason"] == "heartbeat_lost"
    record = rig.record(motion_id)
    assert record["end_reason"] == "heartbeat_lost"
    assert record["fault"] is None
    begun_ms = ms(record["stop_begin_ns"] - last_ns)
    assert 300.0 <= begun_ms <= 360.0, begun_ms
    # from the fake robot's side: the targets cruise until the timeout, then only slow down
    sent = rig.servojs(last_ns)
    steps = [
        (r.time_ns, parse_servoj(r.text)[0] - parse_servoj(p.text)[0])
        for p, r in itertools.pairwise(sent)
    ]
    slowing = [t for t, step in steps if step < 0.99 * cruise_step]
    assert slowing, "the targets never slowed down"
    first_slow_ms = ms(slowing[0] - last_ns)
    assert 300.0 <= first_slow_ms <= 360.0 + ONE_TICK_S * 1000, first_slow_ms
    after_slow = [step for t, step in steps if t >= slowing[0]]
    assert all(b <= a + 1e-6 for a, b in itertools.pairwise(after_slow)), (
        "the targets sped up again after the stop began"
    )
    assert all(step >= -1e-6 for step in after_slow), "a target went backwards"
    assert not rig.snap().control.stop.latched
    late = [r for r in rig.servojs(end.t_ns) if r.time_ns > end.t_ns + ONE_TICK_S * 1e9]
    assert not late
    rig.wait_fake_at_rest()
    rig.assert_quiet(0.15)
    rig.jog_works()


def test_a_step_needs_no_heartbeat_and_arrives(core_factory: CoreFactory) -> None:
    """`motion.md` 11: a click-mode motion has no heartbeats; the watchdog does not end it."""
    rig = enabled_rig(core_factory)
    rig.set_speed(0.1)
    plan_id = rig.plan_step("x", 1, 10.0)
    motion_id, result = rig.run_plan(plan_id)
    assert result.accepted, result
    end = rig.wait_motion_end(motion_id, 6.0)
    assert end.data["end_reason"] == "arrived"
    record = rig.record(motion_id)
    assert record["fault"] is None
    assert record["ended_ns"] - record["started_ns"] > 3 * HEARTBEAT_TIMEOUT_S * 1e9
