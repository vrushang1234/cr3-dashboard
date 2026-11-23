"""Stop during motion, the Stop sequence's escalation, and the attribution rules of rulings 59
and 68, through the real core against the fake robot.

- T5.10 criterion 4 and `motion.md` 12: Stop during a jog and during a step latches at once, the
  loop makes its planned stop, nothing is sent after at rest, and jog is refused until Clear Stop.
  With `follower_ignores_stop_hold` the rungs `ResetRobot` and `DisableRobot` arrive at their
  times; the loop's own stopping is bounded (`stop_overrun`, rulings 50 and 63), also with a
  calibrated `STOP_PLANNED_TIMEOUT_S` on a robot that is not simulated. The operator's Stop keeps
  its planned stop first and sends no `ResetRobot` to an arm that stopped (ruling 74).
- Rulings 59 and 68: the arm's own settling after a released or aborted stream is never external
  control; an arm that never settles is `not_settled` with Stop latched; an arm at rest whose mode
  says running latches nothing; real external motion with no stream is latched when it is above
  the rest thresholds and not when it is below them; a second jog right after a release is
  accepted.
- Rulings 74 and 76 where a fault latch meets an arm that ignores the reset (`reset_ignored`):
  `ResetRobot` at the latch, `DisableRobot` 1.0 s after it. The fault latch's own tests are in
  `test_motion_fault_latch.py`.

Every test measures real time, so the file runs in the serial pass.
"""

from __future__ import annotations

import itertools
import time
from pathlib import Path
from typing import Any

import pytest

from backend.core.calibration import write_calibration
from backend.core.capabilities import ALL_CAPABILITIES
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.motionrig import (
    FAULT_DISABLE_AFTER_S,
    ONE_TICK_S,
    QUERIES,
    RESET_AT_LATCH_S,
    RUNG_TOLERANCE_S,
    SETTLE_TIMEOUT_S,
    STOP_DISABLE_TIMEOUT_S,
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

SLACK_MS = 2.0  # the reset is written by another thread than the one that publishes the event
FENCE_TOL_NS = 500_000  # the fake stamps arrivals on its own threads: 0.5 ms of scheduling


def _latched_at_once(rig: MotionRig) -> int:
    t_stop = time.perf_counter_ns()
    result = rig.stop()
    assert result.accepted, result
    stop = rig.snap().control.stop  # read straight after submit returned: no waiting
    assert stop.latched, stop
    assert stop.cause == "operator", stop
    return t_stop


def _wait_command(rig: MotionRig, name: str, after_ns: int, timeout_s: float = 4.0) -> list[Any]:
    """The dashboard commands `name` received after `after_ns`, once there is exactly one."""
    wait_until(
        lambda: any(r.name == name for r in rig.dashboard_received(after_ns)),
        timeout_s,
        f"{name} on the dashboard port",
    )
    found = [r for r in rig.dashboard_received(after_ns) if r.name == name]
    assert len(found) == 1, found
    return found


def _assert_planned_stop(rig: MotionRig, t_stop: int, joint: int, max_advance_deg: float) -> None:
    """From the fake robot's record: after Stop the targets only slow down and stop soon."""
    sent = rig.servojs(t_stop - int(TICK_S * 1e9))
    values = [parse_servoj(r.text)[joint - 1] for r in sent]
    steps = [b - a for a, b in itertools.pairwise(values)]
    assert steps, "no ServoJ around the Stop"
    assert all(s >= -1e-6 for s in steps), "a target went backwards: the stop rebounded"
    tail = steps[1:]
    assert all(b <= a + 1e-6 for a, b in itertools.pairwise(tail)), (
        "the targets sped up during the planned stop"
    )
    assert values[-1] - values[0] <= max_advance_deg, values[-1] - values[0]


@pytest.mark.serial  # a: latched at once; the planned stop's distance at 4.5 deg/s
def test_stop_during_a_jog_latches_at_once_stops_as_planned_and_refuses_jog_until_clear_stop(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    j1_at_stop = rig.joints()[0]
    t_stop = _latched_at_once(rig)
    end = rig.wait_motion_end(motion_id)
    rig.stop_heartbeats()
    assert end.data["end_reason"] == "stop"
    record = rig.record(motion_id)
    assert (record["end_reason"], record["fault"]) == ("stop", None)
    # ruling 74: the operator's Stop keeps the planned stop first; only a fault latch starts at
    # the reset rung
    latched = rig.stop_event("latched", t_stop)
    assert latched is not None
    assert latched.data["phase"] == "planned_stop", latched.data
    # 4.5 deg/s, stop limits 180 deg/s^2 and 1800 deg/s^3 (motion.md 5.4): 0.225 deg, plus the
    # one target already on its way
    _assert_planned_stop(rig, t_stop, 1, 0.225 + 4.5 * TICK_S + 0.05)
    at_rest = rig.wait_stop_event("at_rest", t_stop)
    assert not rig.servojs(at_rest.t_ns), "a ServoJ arrived after the Stop sequence was at rest"
    rig.assert_quiet(0.15)
    final = rig.wait_fake_at_rest()
    # T5.10 criterion 2's bound: stop distance plus v * 0.15
    assert final[0] - j1_at_stop <= 0.225 + 4.5 * 0.15
    assert rig.snap().state is RobotState.STOP_LATCHED
    # ruling 1: while latched only the Stop sequence's own commands are sent; this arm stopped
    # in the planned stop, so nothing but queries
    names = {r.name for r in rig.dashboard_received(t_stop)}
    assert "resetrobot" not in names, "the operator's Stop sent ResetRobot() to an arm that stopped"
    assert names <= QUERIES, f"something other than a query was sent while latched: {names}"
    # refused until Clear Stop, and nothing reaches the robot
    for kind in (CommandKind.JOG_START,):
        refused = rig.submit(
            kind,
            motion_id="m-refused",
            joint=1,
            direction=1,
            effective_ns=time.perf_counter_ns(),
            late=False,
        )
        assert (refused.accepted, refused.code) == (False, "state_refused"), refused
    rig.assert_quiet(0.1)
    rig.clear_stop()
    rig.jog_works()


@pytest.mark.serial  # a: latched at once
def test_stop_during_a_step_latches_at_once_and_voids_the_plan(core_factory: CoreFactory) -> None:
    rig = enabled_rig(core_factory)
    rig.set_speed(0.1)
    plan_id = rig.plan_step("x", 1, 10.0)
    motion_id, result = rig.run_plan(plan_id)
    assert result.accepted, result
    rig.wait_fake_moving(1, 0.2)
    time.sleep(0.25)
    before = rig.joints()
    t_stop = _latched_at_once(rig)
    end = rig.wait_motion_end(motion_id)
    assert end.data["end_reason"] == "stop"
    at_rest = rig.wait_stop_event("at_rest", t_stop)
    assert not rig.servojs(at_rest.t_ns)
    rig.assert_quiet(0.15)
    final = rig.wait_fake_at_rest()
    assert max(abs(a - b) for a, b in zip(final, before, strict=True)) < 0.3
    plan = rig.core.plan(plan_id)
    assert plan is not None
    assert plan["status"] == "void", plan
    again = rig.submit(
        CommandKind.RUN_PLAN,
        motion_id="s-again",
        plan_id=plan_id,
        effective_ns=time.perf_counter_ns(),
        late=False,
        plan_ok=True,
    )
    assert not again.accepted
    rig.clear_stop()
    rig.jog_works()


@pytest.mark.serial  # a: each rung within 0.1 s of its time
@pytest.mark.parametrize("rung", ["reset_robot", "disable_robot", "estop_required"])
def test_stop_escalates_on_schedule_when_the_arm_ignores_the_hold(
    core_factory: CoreFactory, rung: str
) -> None:
    """`motion.md` 12 with `follower_ignores_stop_hold`, as amended by rulings 84 and 104(d): the
    arm ignores the operator's planned stop, so the loop's own bound fires first (`not_settled`
    at the settle time after the stop profile ended, about 1.1 s after Stop, or `stop_overrun`):
    that is a fault during the planned stop, which takes the sequence to the reset rung at once.
    `ResetRobot()` goes with that fault (at most one tick period of fence wait later), which is
    before the sequence's own 1.5 s; `DisableRobot()` 1.0 s and the E-stop instruction 2.5 s
    after it. The cause shown stays `operator`; the fault is in the record and in the
    `escalated` event's data. The stream never outlives `STOP_PLANNED_TIMEOUT_S` (ruling 50)."""
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True
    faults.reset_ignored = rung != "reset_robot"
    faults.disable_ignored = rung == "estop_required"
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_stop = _latched_at_once(rig)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id, 4.0)
    assert end.data["end_reason"] == "stop"
    record = rig.record(motion_id)
    assert record["fault"] in ("not_settled", "stop_overrun", "tracking_error"), record["fault"]
    # rulings 50 and 63: nothing is sent after the stopping phase has lasted the timeout
    last = rig.servojs(t_stop)[-1]
    assert ms(last.time_ns - t_stop) <= (STOP_PLANNED_TIMEOUT_S + ONE_TICK_S) * 1000
    # ruling 84: the loop's fault took the sequence to the reset rung, at the stream's end
    escalated = rig.wait_stop_event("escalated", t_stop, "reset_robot", 3.0)
    assert escalated.data["cause"] == "operator", escalated.data
    assert escalated.data["fault"] == record["fault"], (escalated.data, record["fault"])
    assert rig.snap().control.stop.cause == "operator"
    fault_ns = escalated.t_ns
    assert abs(ms(fault_ns - record["ended_ns"])) <= (TICK_S + 0.02) * 1000, ms(
        fault_ns - record["ended_ns"]
    )
    assert ms(fault_ns - t_stop) < (STOP_PLANNED_TIMEOUT_S - RUNG_TOLERANCE_S) * 1000, (
        "precondition (ruling 104(d)): the loop's own bound fires before the sequence's 1.5 s"
    )
    resets = _wait_command(rig, "resetrobot", t_stop)
    reset_delay_ms = ms(resets[0].time_ns - fault_ns)
    assert -SLACK_MS <= reset_delay_ms <= RESET_AT_LATCH_S * 1000, (
        f"ResetRobot() {reset_delay_ms:.1f} ms after the fault (ruling 84: at once)"
    )
    # ruling 83: it reaches the robot at least one tick period after the last ServoJ
    assert resets[0].time_ns - last.time_ns >= TICK_S * 1e9 - FENCE_TOL_NS, ms(
        resets[0].time_ns - last.time_ns
    )
    assert not rig.servojs(resets[0].time_ns), "a ServoJ arrived after ResetRobot"
    expected_names = {"resetrobot"}
    if rung in ("disable_robot", "estop_required"):
        disables = _wait_command(rig, "disablerobot", t_stop)
        disable_rung = rig.stop_event("escalated", t_stop, "disable_robot")
        assert disable_rung is not None
        assert abs(ms(disables[0].time_ns - fault_ns) / 1000 - STOP_RESET_TIMEOUT_S) <= (
            RUNG_TOLERANCE_S
        ), ms(disables[0].time_ns - fault_ns)
        expected_names.add("disablerobot")
    if rung == "estop_required":
        expected_s = STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S
        event = rig.wait_stop_event("escalated", t_stop, "estop_required", 6.0)
        assert abs(ms(event.t_ns - fault_ns) / 1000 - expected_s) <= RUNG_TOLERANCE_S, ms(
            event.t_ns - fault_ns
        )
        assert rig.snap().control.stop.phase is StopPhase.ESTOP_REQUIRED
        assert any(abs(s) > 0 for s in rig.fake.snapshot().joint_speeds_deg_s), "precondition"
        rig.fake.press_estop()  # the physical E-stop is the safety device
    at_rest = rig.wait_stop_event("at_rest", t_stop, timeout_s=4.0)
    rig.wait_fake_at_rest()
    commands = {r.name for r in rig.dashboard_received(t_stop) if r.time_ns <= at_rest.t_ns}
    assert commands - QUERIES == expected_names, commands
    assert len(rig.dashboard_named("resetrobot", t_stop)) == 1
    assert rig.snap().control.stop.latched
    assert rig.snap().control.stop.cause == "operator"
    assert not rig.servojs(at_rest.t_ns)


def _calibration(robot_id: str, **values: float) -> dict[str, Any]:
    return {
        "format_version": 1,
        "robot_id": robot_id,
        "host": "127.0.0.1",
        "created_utc": "2026-11-18T10:00:00Z",
        "source_zip": "test.zip",
        "coverage": {},
        # ruling 95: measured at the configured joint speed cap (18 deg/s, the default)
        "measured": {
            "v_cap_deg_s": 18.0,
            "payload": {"mass_kg": 1.3, "center_mm": [0.0, 0.0, 60.0]},
            "tool_reach_mm": 0.0,
        },
        "values": values,
        "applied_utc": "2026-11-18T10:05:00Z",
    }


CALIBRATED_SETTLE_S = 0.5
CALIBRATED_STOP_S = 1.0


def _calibrated_rig(
    core_factory: CoreFactory, tmp_path: Path, settle_s: float = CALIBRATED_SETTLE_S
) -> MotionRig:
    """A robot that is not simulated, with an applied calibration that differs from the
    provisional values: settle 0.5 s (1.0), stop timeout 1.0 s (1.5), consistent with motion.md 16
    (`STOP_PLANNED_TIMEOUT_S = 0.5 + SETTLE_TIMEOUT_S`)."""
    write_calibration(
        tmp_path / "data",
        _calibration(
            "r0",
            TRACK_LAG_S=0.2,
            GUARD_LAG_S=0.3,
            SETTLE_TIMEOUT_S=settle_s,
            STOP_PLANNED_TIMEOUT_S=CALIBRATED_STOP_S,
            HEARTBEAT_TIMEOUT_MS=300.0,
        ),
    )
    rig = build(core_factory, simulated=False, granted=ALL_CAPABILITIES)
    rig.enable()
    assert rig.snap().control.calibration_applied, "precondition: the calibration is in use"
    rig.fake.faults.follower_ignores_stop_hold = True
    return rig


@pytest.mark.serial  # a: held for the settle time within a tick plus 0.02 s
def test_a_halted_stream_the_arm_ignores_ends_at_the_calibrated_times(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    """`halt` is a planned stop with no latch, so only the loop can end a stop the arm ignores:
    `not_settled` at the calibrated settle time after the profile ended, well inside the
    calibrated stop timeout (rulings 50, 63 and 75); Stop is latched (ruling 59).

    Before ruling 74 the Stop sequence then sent `ResetRobot` the calibrated stop timeout (1.0 s)
    after the latch. A `not_settled` latch is a fault latch now: `ResetRobot` goes with the latch,
    so the calibrated stop timeout no longer times it (it still bounds the stream, checked here,
    and the operator's Stop, in the next test). For the drift to outlast the reset, as on a
    controller that does not act on it, the fake robot ignores `ResetRobot`; the reset rung then
    lasts its own 1.0 s (`STOP_RESET_TIMEOUT_S`, not calibrated) and `DisableRobot` ends it."""
    rig = _calibrated_rig(core_factory, tmp_path)
    rig.fake.faults.reset_ignored = True
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_halt = time.perf_counter_ns()
    assert rig.submit(CommandKind.HALT).accepted
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id, 4.0)
    assert end.data["end_reason"] == "halted"
    record = rig.record(motion_id)
    assert record["fault"] == "not_settled", record["fault"]
    held_s = (record["ended_ns"] - record["profile_end_ns"]) / 1e9
    assert abs(held_s - CALIBRATED_SETTLE_S) <= TICK_S + 0.02, held_s
    last = rig.servojs(t_halt)[-1]
    assert ms(last.time_ns - record["stop_begin_ns"]) <= (CALIBRATED_STOP_S + ONE_TICK_S) * 1000
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == "not_settled", stop
    latched = rig.stop_event("latched", t_halt)
    assert latched is not None
    rig.assert_reset_at_latch(latched)
    time.sleep(0.1)
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.1, "precondition: still drifting"
    disable = _wait_command(rig, "disablerobot", latched.t_ns)[0]
    assert abs(ms(disable.time_ns - latched.t_ns) / 1000 - FAULT_DISABLE_AFTER_S) <= (
        RUNG_TOLERANCE_S
    )
    assert rig.stop_event("escalated", latched.t_ns, "disable_robot") is not None
    at_rest = rig.wait_stop_event("at_rest", t_halt, timeout_s=4.0)
    rig.assert_one_reset(t_halt)
    commands = {r.name for r in rig.dashboard_received(t_halt) if r.time_ns <= at_rest.t_ns}
    assert commands - QUERIES == {"resetrobot", "disablerobot"}, commands
    assert not rig.servojs(last.time_ns)


@pytest.mark.serial  # a: the reset within 0.1 s of the calibrated stop timeout
def test_stop_with_a_calibrated_stop_timeout_escalates_and_bounds_the_stream_at_it(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    """Ruling 63: the loop and the Stop sequence use the same calibrated value: `ResetRobot` 1.0 s
    after the latch (not the provisional 1.5 s), and no `ServoJ` later than that plus one tick.

    Since ruling 84 the loop's own `not_settled` would send the reset when it fires (ruling
    104(d)); with the settle time of the other calibrated tests (0.5 s) that is about 0.63 s after
    Stop and would hide which planned-stop timeout the sequence uses. Here the calibrated settle
    time is 1.2 s, so the loop's bound comes after the sequence's calibrated 1.0 s and the
    sequence's own rung is what sends the reset."""
    rig = _calibrated_rig(core_factory, tmp_path, settle_s=1.2)
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t_stop = _latched_at_once(rig)
    rig.stop_heartbeats()
    rig.wait_motion_end(motion_id, 4.0)
    last = rig.servojs(t_stop)[-1]
    assert ms(last.time_ns - t_stop) <= (CALIBRATED_STOP_S + ONE_TICK_S) * 1000
    reset = _wait_command(rig, "resetrobot", t_stop)[0]
    assert abs(ms(reset.time_ns - t_stop) / 1000 - CALIBRATED_STOP_S) <= RUNG_TOLERANCE_S
    escalated = rig.stop_event("escalated", t_stop, "reset_robot")
    assert escalated is not None
    assert abs(ms(escalated.t_ns - t_stop) / 1000 - CALIBRATED_STOP_S) <= RUNG_TOLERANCE_S
    rig.wait_stop_event("at_rest", t_stop, timeout_s=4.0)
    assert not rig.servojs(last.time_ns)
    assert len(rig.dashboard_named("resetrobot", t_stop)) == 1


# -- rulings 59 and 68 ----------------------------------------------------------------------------


def _no_external(rig: MotionRig, after_ns: int) -> None:
    control = rig.snap().control
    assert not control.external_latched, control
    assert control.external_reason is None
    assert not rig.events_of("external", after_ns), rig.events_of("external", after_ns)


def _no_external_state_inside_the_window(rig: MotionRig, end_ns: int) -> None:
    """Ruling 68a: no state called external control during the settle window; after it only the
    derived, unlatched one (68b)."""
    for event in rig.state_events(end_ns):
        if event.data["current"] == "external_control":
            assert ms(event.t_ns - end_ns) >= (SETTLE_TIMEOUT_S - TICK_S) * 1000, event.data
            assert event.data["reason"] == "moved_elsewhere", event.data


@pytest.mark.parametrize("tau_factor", [1.0, 2.0])
def test_a_released_jog_settling_is_never_external_control(
    core_factory: CoreFactory, tau_factor: float
) -> None:
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_tau_factor = tau_factor
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.release(motion_id)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id)
    # precondition, from the fake robot's side: its mode still says running at the end
    assert rig.fake.snapshot().robot_mode == 7, "precondition: the controller still reports running"
    stays(
        lambda: not rig.snap().control.external_latched and rig.snap().control.session_enabled,
        SETTLE_TIMEOUT_S + 0.8,
        "the arm's own settling was latched as external control",
    )
    _no_external(rig, t0)
    _no_external_state_inside_the_window(rig, end.t_ns)
    assert not rig.snap().control.stop.latched
    assert rig.record(motion_id)["fault"] is None
    wait_until(lambda: rig.snap().state is RobotState.ENABLED_IDLE, 3.0, "idle again")
    rig.jog_works()


@pytest.mark.serial  # a: at rest within 1.0 s of the latch
@pytest.mark.parametrize("tau_factor", [1.0, 2.0])
def test_an_aborted_streams_settling_is_never_external_control(
    core_factory: CoreFactory, tau_factor: float
) -> None:
    """Rulings 59 and 68: an arm that goes on to its last target after an abort is never taken
    for external control. Since ruling 74 the abort's latch sends `ResetRobot`, which stops the
    fake arm at once; a controller may not act on it at once, so here the fake robot ignores it
    and the arm settles on its own, as it did before the ruling."""
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_tau_factor = tau_factor
    rig.fake.faults.reset_ignored = True
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.fake.set_queue(running=False, paused=False)  # a hard gate failure: abort
    end = rig.wait_motion_end(motion_id)
    rig.stop_heartbeats()
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: still moving"
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    rig.assert_reset_at_latch(latched)
    stays(
        lambda: not rig.snap().control.external_latched,
        SETTLE_TIMEOUT_S + 0.8,
        "an aborted stream's settling was latched as external control",
    )
    _no_external(rig, t0)
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == "gate_failed", stop
    record = rig.record(motion_id)
    assert record["end_reason"] == end.data["end_reason"] == "fault"
    assert record["fault"] == "gate_failed", record["fault"]
    # the arm settled on its own well inside the reset rung: nothing more was sent
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns)
    assert at_rest.t_ns - latched.t_ns < FAULT_DISABLE_AFTER_S * 1e9
    rig.assert_one_reset(t0)
    assert not rig.dashboard_named("disablerobot", t0)
    rig.fake.faults.reset_ignored = False
    rig.wait_fake_at_rest()
    rig.recover()
    rig.jog_works()


@pytest.mark.serial  # a: not_settled at the settle time within a tick plus 0.02 s
def test_an_arm_that_never_settles_is_not_settled_with_stop_latched(
    core_factory: CoreFactory,
) -> None:
    """Rulings 59 and 68: a released jog whose arm never settles ends `not_settled` at the settle
    time, with Stop latched and no external control. Before ruling 74 the Stop sequence's reset
    came 1.5 s after the latch and stopped the drift; now the reset goes with the latch (the plain
    case is in `test_motion_fault_latch.py`). Here the fake robot ignores the reset, so the drift
    outlasts it and the sequence escalates: `DisableRobot` 1.0 s after the latch ends it."""
    rig = enabled_rig(core_factory)
    rig.fake.faults.reset_ignored = True
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.fake.faults.follower_ignores_stop_hold = True
    rig.release(motion_id)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id)
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: still moving"
    record = rig.record(motion_id)
    assert (end.data["end_reason"], record["fault"]) == ("released", "not_settled")
    held_s = (record["ended_ns"] - record["profile_end_ns"]) / 1e9
    assert abs(held_s - SETTLE_TIMEOUT_S) <= TICK_S + 0.02, held_s
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == "not_settled", stop
    _no_external(rig, t0)
    assert "external_control" not in [e.data["current"] for e in rig.state_events(t0)]
    # the Stop sequence takes over at the reset rung (rulings 74 and 76)
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    rig.assert_reset_at_latch(latched)
    time.sleep(0.1)
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: still drifting"
    disable = _wait_command(rig, "disablerobot", latched.t_ns)[0]
    assert abs(ms(disable.time_ns - latched.t_ns) / 1000 - FAULT_DISABLE_AFTER_S) <= (
        RUNG_TOLERANCE_S
    )
    at_rest = rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    assert at_rest.t_ns > disable.time_ns
    rig.assert_one_reset(t0)
    _no_external(rig, t0)
    rig.fake.faults.reset_ignored = False
    rig.fake.faults.follower_ignores_stop_hold = False
    rig.wait_fake_at_rest()
    rig.recover()
    rig.jog_works()


def test_an_arm_at_rest_whose_mode_says_running_latches_nothing(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.release(motion_id)
    rig.stop_heartbeats()
    rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}  # "running" from now on
    end = rig.wait_motion_end(motion_id)
    rig.wait_fake_at_rest()
    stays(
        lambda: not rig.snap().control.external_latched and not rig.snap().control.stop.latched,
        SETTLE_TIMEOUT_S + 0.8,
        "the mode alone latched something",
    )
    assert rig.record(motion_id)["fault"] is None
    assert rig.snap().control.session_enabled
    _no_external(rig, t0)
    _no_external_state_inside_the_window(rig, end.t_ns)
    rig.fake.faults.feedback_field_overrides = {}
    wait_until(lambda: rig.snap().state is RobotState.ENABLED_IDLE, 3.0, "idle again")
    rig.jog_works()


@pytest.mark.parametrize(
    ("speed_deg_s", "latched"), [(2.0, True), (0.4, True), (0.15, False)], ids=str
)
def test_external_motion_with_no_stream_is_latched_only_above_the_rest_thresholds(
    core_factory: CoreFactory, speed_deg_s: float, latched: bool
) -> None:
    """Ruling 68c: measured motion outside every attribution window latches `moved_during_session`;
    0.15 deg/s moves 0.03 deg in 200 ms (below the 0.05 deg of ruling 4), 0.4 deg/s moves 0.08.

    No stream has run on this fake robot: its follower would hold a servo target against the
    drift (`fake-robot.md` 9.1), so this is the case of an enabled arm moved from elsewhere."""
    rig = enabled_rig(core_factory)
    assert rig.fake.snapshot().servo_target_deg is None, "precondition: no servo target"
    time.sleep(0.6)
    t0 = time.perf_counter_ns()
    j2 = rig.joints()[1]
    rig.fake.set_joint_speeds([0.0, speed_deg_s, 0.0, 0.0, 0.0, 0.0])
    if latched:
        wait_until(lambda: rig.snap().control.external_latched, 2.0, "external motion latched")
        control = rig.snap().control
        assert control.external_reason == "moved_during_session", control
        assert not control.session_enabled
        # The snapshot is published under the state lock and the event reaches the bus after
        # it is released (`_event`), possibly by another thread a moment later: wait for it
        # (ruling 134(g): read at once, it was missed once). 0.4 deg/s is not at a threshold's
        # edge: below the 0.5 deg/s speed rule, 0.08 deg per 200 ms against the 0.05 deg rule.
        wait_until(lambda: bool(rig.events_of("external", t0)), 1.0, "the external event")
    else:
        stays(
            lambda: not rig.snap().control.external_latched and rig.snap().control.session_enabled,
            1.5,
            "motion below the rest thresholds was latched",
        )
    moved = rig.joints()[1] - j2
    elapsed_s = (time.perf_counter_ns() - t0) / 1e9
    assert moved >= 0.8 * speed_deg_s * elapsed_s * 0.8, "precondition: the arm really moved"
    rig.fake.set_joint_speeds([0.0] * 6)
    rig.wait_fake_at_rest()
    rig.recover()
    rig.jog_works()


def test_a_second_jog_right_after_a_release_is_accepted(core_factory: CoreFactory) -> None:
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_tau_factor = 2.0
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.release(motion_id)
    rig.stop_heartbeats()
    rig.wait_motion_end(motion_id)
    assert rig.fake.snapshot().robot_mode == 7, "precondition: inside the settle window"
    t1 = time.perf_counter_ns()
    j1 = rig.joints()[0]
    second, result = rig.jog(1, -1)
    assert result.accepted, result
    rig.wait_servoj(5, t1)
    time.sleep(0.3)
    rig.release(second)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(second)
    assert end.data["end_reason"] == "released"
    assert rig.joints()[0] < j1 - 0.1
    assert not rig.snap().control.external_latched
    assert not rig.snap().control.stop.latched
