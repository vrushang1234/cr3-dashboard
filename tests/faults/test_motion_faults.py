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

import dataclasses
import functools
import itertools
import time
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from backend.core.state_machine import CommandKind
from tests import faultcases
from tests.batchutil import Attach, Batches, chunked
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
    MotionRig,
    enabled_rig,
    ms,
    parse_servoj,
)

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
# The frozen follower mid-step has its own two tests below (rulings 125(a) and (e)).
MID_STEP = [MOTION_LINK, SERVOJ_ERROR, ALARM, ESTOP, DISABLED, QUEUE, DASHBOARD, LOCK_LOST]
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


def _mid_jog_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_jog")


def _mid_step_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "mid_step")


# A 10 mm step at 5 % of the speed caps takes about 2 s, at 10 % about 1 s (`faultcases.py`).
LONG_STEP_FRACTION = 0.05


def step_record(rig: MotionRig, after_ns: int) -> Mapping[str, Any]:
    """The motion record of the Cartesian step started after ``after_ns``."""
    return next(
        r
        for r in rig.core.diagnostics_view().motion_records
        if r.get("kind") == "cartesian_step" and (r.get("started_ns") or 0) >= after_ns
    )


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
def test_a_frozen_follower_early_in_a_long_step_is_faulted_before_the_profile_ends(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The frozen follower mid-step, as `test_a_fault_mid_step` meant it: the arm freezes as soon
    as it is seen moving, in a 10 mm step at 5 % (about 2 s), so the stall monitor's window
    (`W = 27` ticks, 0.81 s, at the provisional lag; ruling 125(a)) has room to report it well
    before the profile reaches its last sample. The record ends `fault` (`stalled`, or
    `tracking_error` if that monitor is first), Stop is latched with that cause and the full
    fault-latch sequence of `faultcases.run_case` follows. Only the step's speed and the moment
    of the freeze differ from the other mid-step cases."""
    monkeypatch.setattr(faultcases, "STEP_FRACTION", LONG_STEP_FRACTION)
    monkeypatch.setattr(faultcases, "INJECT_AFTER_S", 0.0)
    rig = enabled_rig(core_factory)
    t0 = time.perf_counter_ns()
    run_case(rig, FROZEN, "mid_step")
    step = step_record(rig, t0)
    assert step["end_reason"] == "fault", step
    assert step["fault"] in ("stalled", "tracking_error"), step


# Ruling 125(e) for this case: a fault reported after the profile has reached its last sample.
LATE_FROZEN = dataclasses.replace(
    FROZEN, name="frozen_follower_late", faults=frozenset({"stalled"}), end_reason="arrived"
)


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
def test_a_frozen_follower_late_in_a_short_step_is_stalled_after_the_last_sample(
    core_factory: CoreFactory,
) -> None:
    """The frozen follower of `test_a_fault_mid_step` as it now ends (rulings 57(c), 125(a) and
    (e)): the arm freezes about 0.3 s into a 10 mm step of about 1 s; with the lag allowance the
    stall monitor reports it 0.81 s after the freeze at the earliest, after the profile has
    reached its last sample, while the loop waits for the arm to settle. The record says
    `end_reason` `arrived` with `fault` `stalled`; Stop is latched with the stall's cause and the
    full fault-latch sequence follows (`faultcases.run_case`). Ruling 125(e): a motion with a
    fault is a faulted motion to everything that reads its end, so the plan is void (`used`),
    never `done`; `arrival_error_deg` is null in the record and in the `motion` event; and the
    `motion` event that ends it is a warning."""
    rig = enabled_rig(core_factory)
    t0 = time.perf_counter_ns()
    run_case(rig, LATE_FROZEN, "mid_step")
    step = step_record(rig, t0)
    assert (step["end_reason"], step["fault"]) == ("arrived", "stalled"), step
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    assert latched.data["cause"] == "stalled"
    ended = rig.motion_event(step["motion_id"], "ended")
    assert ended is not None
    assert ended.data["end_reason"] == "arrived"
    # -- ruling 125(e), all four checked before the test fails --
    problems = []
    plan = rig.core.plan(step["plan_id"]) if step.get("plan_id") else None
    state = None if plan is None else (plan["status"], plan.get("void_reason"))
    if state != ("void", "used"):
        problems.append(f"the plan is {state}, not ('void', 'used')")
    if step["arrival_error_deg"] is not None:
        problems.append(f"the record's arrival_error_deg is {step['arrival_error_deg']}")
    if ended.data.get("arrival_error_deg") is not None:
        problems.append(f"the event's arrival_error_deg is {ended.data['arrival_error_deg']}")
    if ended.level != "warning":
        problems.append(f"the motion event's level is {ended.level!r}")
    assert problems == [], f"ruling 125(e): {problems}"


def _first_tick_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "first_tick")


def _stopping_scene(core_factory: CoreFactory, case: FaultCase) -> None:
    run_case(enabled_rig(core_factory), case, "stopping")


@pytest.mark.serial  # a: the stop begins 300 to 360 ms after the newest heartbeat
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


# M7 6.3 method 1: the cases of the four tests above run four at a time, each on its own fake
# robot and core (`tests/batchutil.py`); each test reads its own case's outcome. The frozen
# follower early in a long step is not among them: it changes `faultcases`' module values.
_PHASES: dict[str, tuple[Callable[..., None], list[FaultCase]]] = {
    "mid_jog": (_mid_jog_scene, MID_JOG),
    "mid_step": (_mid_step_scene, MID_STEP),
    "first_tick": (_first_tick_scene, FIRST_TICK),
    "stopping": (_stopping_scene, STOPPING),
}


def _scene(key: Any) -> Callable[..., None]:
    scene, cases = _PHASES[key[0]]
    return functools.partial(scene, case=next(c for c in cases if str(c) == key[1]))


CASES = Batches(
    [g for phase, (_, cases) in _PHASES.items() for g in chunked([(phase, str(c)) for c in cases])],
    _scene,
)


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
@pytest.mark.parametrize("case", MID_JOG, ids=str)
def test_a_fault_mid_jog(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("mid_jog", str(case)), core_factory, attach=report_attachments)


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
@pytest.mark.parametrize("case", MID_STEP, ids=str)
def test_a_fault_mid_step(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("mid_step", str(case)), core_factory, attach=report_attachments)


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
@pytest.mark.parametrize("case", FIRST_TICK, ids=str)
def test_a_fault_on_the_first_tick(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("first_tick", str(case)), core_factory, attach=report_attachments)


@pytest.mark.serial  # a: no ServoJ a tick (0.05 s) after the event; rungs within 0.1 s
@pytest.mark.parametrize("case", STOPPING, ids=str)
def test_a_fault_during_the_planned_stop(
    core_factory: CoreFactory, case: FaultCase, report_attachments: Attach
) -> None:
    CASES.run(("stopping", str(case)), core_factory, attach=report_attachments)
