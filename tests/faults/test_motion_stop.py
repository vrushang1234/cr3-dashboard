"""Stop during motion, the Stop sequence's escalation, and the attribution rules of rulings 59
and 68, through the real core against the fake robot.

- T5.10 criterion 4 and `motion.md` 12: Stop during a jog and during a step latches at once, the
  loop makes its planned stop, nothing is sent after at rest, and jog is refused until Clear Stop.
  With `follower_ignores_stop_hold` the rungs `ResetRobot` and `DisableRobot` arrive at their
  times; the loop's own stopping is bounded (`stop_overrun`, rulings 50 and 63), also with a
  calibrated `STOP_PLANNED_TIMEOUT_S` on a robot that is not simulated.
- Rulings 59 and 68: the arm's own settling after a released or aborted stream is never external
  control; an arm that never settles is `not_settled` with Stop latched; an arm at rest whose mode
  says running latches nothing; real external motion with no stream is latched when it is above
  the rest thresholds and not when it is below them; a second jog right after a release is
  accepted.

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
    ONE_TICK_S,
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

pytestmark = pytest.mark.serial

# the supervisor runs every 20 ms, and a STOP job waits for the request in flight
RUNG_TOLERANCE_S = 0.1
QUERIES = {"robotmode", "geterrorid", "getangle", "getpose"}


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


@pytest.mark.parametrize("rung", ["reset_robot", "disable_robot", "estop_required"])
def test_stop_escalates_on_schedule_when_the_arm_ignores_the_hold(
    core_factory: CoreFactory, rung: str
) -> None:
    """`motion.md` 12 with `follower_ignores_stop_hold`: `ResetRobot` 1.5 s after the latch,
    `DisableRobot` 1.0 s later, the E-stop instruction 1.5 s after that; the stream itself never
    outlives `STOP_PLANNED_TIMEOUT_S` (ruling 50)."""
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
    # rung 2, while the arm is still drifting (precondition from the fake robot's side)
    resets = _wait_command(rig, "resetrobot", t_stop)
    assert rig.stop_event("escalated", t_stop, "reset_robot") is not None
    assert abs(ms(resets[0].time_ns - t_stop) / 1000 - STOP_PLANNED_TIMEOUT_S) <= RUNG_TOLERANCE_S
    assert not rig.servojs(resets[0].time_ns), "a ServoJ arrived after ResetRobot"
    expected_names = {"resetrobot"}
    if rung in ("disable_robot", "estop_required"):
        disables = _wait_command(rig, "disablerobot", t_stop)
        assert rig.stop_event("escalated", t_stop, "disable_robot") is not None
        expected_s = STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S
        assert abs(ms(disables[0].time_ns - t_stop) / 1000 - expected_s) <= RUNG_TOLERANCE_S
        expected_names.add("disablerobot")
    if rung == "estop_required":
        expected_s = STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S
        event = rig.wait_stop_event("escalated", t_stop, "estop_required", 6.0)
        assert abs(ms(event.t_ns - t_stop) / 1000 - expected_s) <= RUNG_TOLERANCE_S
        assert rig.snap().control.stop.phase is StopPhase.ESTOP_REQUIRED
        assert any(abs(s) > 0 for s in rig.fake.snapshot().joint_speeds_deg_s), "precondition"
        rig.fake.press_estop()  # the physical E-stop is the safety device
    at_rest = rig.wait_stop_event("at_rest", t_stop, timeout_s=4.0)
    rig.wait_fake_at_rest()
    commands = {r.name for r in rig.dashboard_received(t_stop) if r.time_ns <= at_rest.t_ns}
    assert commands - QUERIES == expected_names, commands
    assert rig.snap().control.stop.latched
    assert not rig.servojs(at_rest.t_ns)


def _calibration(robot_id: str, **values: float) -> dict[str, Any]:
    return {
        "format_version": 1,
        "robot_id": robot_id,
        "host": "127.0.0.1",
        "created_utc": "2026-11-18T10:00:00Z",
        "source_zip": "test.zip",
        "coverage": {},
        "measured": {},
        "values": values,
        "applied_utc": "2026-11-18T10:05:00Z",
    }


CALIBRATED_SETTLE_S = 0.5
CALIBRATED_STOP_S = 1.0


def _calibrated_rig(core_factory: CoreFactory, tmp_path: Path) -> MotionRig:
    """A robot that is not simulated, with an applied calibration that differs from the
    provisional values: settle 0.5 s (1.0), stop timeout 1.0 s (1.5), consistent with motion.md 16
    (`STOP_PLANNED_TIMEOUT_S = 0.5 + SETTLE_TIMEOUT_S`)."""
    write_calibration(
        tmp_path / "data",
        _calibration(
            "r0",
            TRACK_LAG_S=0.2,
            GUARD_LAG_S=0.3,
            SETTLE_TIMEOUT_S=CALIBRATED_SETTLE_S,
            STOP_PLANNED_TIMEOUT_S=CALIBRATED_STOP_S,
            HEARTBEAT_TIMEOUT_MS=300.0,
        ),
    )
    rig = build(core_factory, simulated=False, granted=ALL_CAPABILITIES)
    rig.enable()
    assert rig.snap().control.calibration_applied, "precondition: the calibration is in use"
    rig.fake.faults.follower_ignores_stop_hold = True
    return rig


def test_a_halted_stream_the_arm_ignores_ends_at_the_calibrated_times(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    """`halt` is a planned stop with no latch, so only the loop can end a stop the arm ignores:
    `not_settled` at the calibrated settle time after the profile ended, well inside the
    calibrated stop timeout (rulings 50 and 63); Stop is latched (ruling 59) and the Stop
    sequence sends `ResetRobot` the calibrated 1.0 s after that latch."""
    rig = _calibrated_rig(core_factory, tmp_path)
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
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.1, "precondition: still drifting"
    reset = _wait_command(rig, "resetrobot", t_halt)[0]
    assert abs(ms(reset.time_ns - latched.t_ns) / 1000 - CALIBRATED_STOP_S) <= RUNG_TOLERANCE_S
    rig.wait_stop_event("at_rest", t_halt, timeout_s=4.0)
    assert not rig.servojs(last.time_ns)


def test_stop_with_a_calibrated_stop_timeout_escalates_and_bounds_the_stream_at_it(
    core_factory: CoreFactory, tmp_path: Path
) -> None:
    """Ruling 63: the loop and the Stop sequence use the same calibrated value: `ResetRobot` 1.0 s
    after the latch (not the provisional 1.5 s), and no `ServoJ` later than that plus one tick."""
    rig = _calibrated_rig(core_factory, tmp_path)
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
    rig.wait_stop_event("at_rest", t_stop, timeout_s=4.0)
    assert not rig.servojs(last.time_ns)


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


@pytest.mark.parametrize("tau_factor", [1.0, 2.0])
def test_an_aborted_streams_settling_is_never_external_control(
    core_factory: CoreFactory, tau_factor: float
) -> None:
    rig = enabled_rig(core_factory)
    rig.fake.faults.follower_tau_factor = tau_factor
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.3)
    rig.fake.set_queue(running=False, paused=False)  # a hard gate failure: abort
    end = rig.wait_motion_end(motion_id)
    rig.stop_heartbeats()
    assert abs(rig.fake.snapshot().joint_speeds_deg_s[0]) > 0.5, "precondition: still moving"
    stays(
        lambda: not rig.snap().control.external_latched,
        SETTLE_TIMEOUT_S + 0.8,
        "an aborted stream's settling was latched as external control",
    )
    _no_external(rig, t0)
    stop = rig.snap().control.stop
    assert stop.latched, stop
    assert stop.cause == "gate_failed", stop
    assert rig.record(motion_id)["end_reason"] == end.data["end_reason"] == "fault"
    rig.wait_fake_at_rest()
    rig.recover()
    rig.jog_works()


def test_an_arm_that_never_settles_is_not_settled_with_stop_latched(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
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
    # the Stop sequence takes over: ResetRobot 1.5 s after the latch stops the drift
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    reset = next(r for r in rig.dashboard_received(latched.t_ns) if r.name == "resetrobot")
    assert abs(ms(reset.time_ns - latched.t_ns) / 1000 - STOP_PLANNED_TIMEOUT_S) <= 0.1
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
        assert rig.events_of("external", t0)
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
