"""T4.6 criteria 7 and 8: Stop, its latch and escalation, and the reserved connection (x2)."""

from __future__ import annotations

import time

import pytest

from backend.core.drivers import CommandResult
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
    command,
    snap,
    submit,
    to_enabled,
    wait_for_state,
    wait_no_operation,
    wait_operation_end,
)
from tests.support import wait_until

DRIFT = [5.0, 0.0, 0.0, 0.0, 0.0, 0.0]
TOLERANCE_S = 0.1


@pytest.fixture(params=[1, 2], ids=["one-robot", "two-robots"])
def rigs(request: pytest.FixtureRequest, core_factory: CoreFactory) -> list[CoreRig]:
    return [core_factory(robot_id=f"r{i}", fake_config=FAST) for i in range(request.param)]


def stop(rig: CoreRig, client_id: str | None = "client-9") -> CommandResult:
    return rig.core.submit(command(CommandKind.STOP, "r0", client_id=client_id, reason="test"))


def phase(rig: CoreRig) -> StopPhase | None:
    return snap(rig).control.stop.phase


def count(rig: CoreRig, name: str) -> int:
    return sum(1 for r in rig.fake.received() if r.name == name)


def times(rig: CoreRig, name: str) -> list[int]:
    return [r.time_ns for r in rig.fake.received() if r.name == name]


def start_drifting(rig: CoreRig) -> None:
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")


# -- accepted everywhere, latched at once ---------------------------------------------------------


def test_stop_latches_before_submit_returns_and_enabled_goes_to_stop_latched(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    result = stop(rig)
    assert (result.accepted, result.code) == (True, None)
    control = snap(rig).control
    assert control.stop.latched is True  # visible at once, no waiting
    assert control.stop.cause == "operator"
    wait_for_state(rig, RobotState.STOP_LATCHED)
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 2.0, "at_rest")
    for other in rigs[1:]:
        assert snap(other).control.stop.latched is False  # only the named robot


@pytest.mark.parametrize(
    ("scene", "expected"),
    [
        ("disabled", RobotState.DISABLED),
        ("powered_off", RobotState.POWERED_OFF),
        ("error", RobotState.ERROR),
        ("enabled_unclaimed", RobotState.ENABLED_UNCLAIMED),
    ],
)
def test_ruling_stop_is_accepted_from_any_client_in_every_state(
    core_factory: CoreFactory, scene: str, expected: RobotState
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    if scene == "powered_off":
        rig.fake.set_power(powered=False, enabled=False)
    elif scene == "error":
        rig.fake.set_alarms(controller=[17])
    elif scene == "enabled_unclaimed":
        rig.fake.set_power(powered=True, enabled=True)
    wait_for_state(rig, expected)
    for client in ("client-1", "some-other-tab", None):
        result = stop(rig, client)
        assert (result.accepted, result.code) == (True, None), client
    assert snap(rig).control.stop.latched is True


def test_stop_while_powering_on_and_while_disconnected_is_accepted(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0", fake_config=FakeRobotConfig(time_scale=4.0, initial_powered=False)
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    assert submit(rig, CommandKind.POWER_ON, "r0").accepted
    wait_for_state(rig, RobotState.POWERING_ON)
    assert stop(rig).accepted is True
    assert snap(rig).control.stop.latched is True
    rig.fake.set_listening("dashboard", False)
    rig.fake.set_listening("feedback", False)
    rig.fake.drop_connections("dashboard")
    rig.fake.drop_connections("feedback")
    wait_for_state(rig, RobotState.DISCONNECTED)
    assert stop(rig).accepted is True


def test_a_second_stop_while_latched_is_accepted_and_changes_nothing(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    to_enabled(rig)
    assert stop(rig).accepted
    first = snap(rig).control.stop
    assert stop(rig, "another").accepted
    assert snap(rig).control.stop.cause == first.cause


# -- clear_stop ---------------------------------------------------------------------------------


def test_clear_stop_is_refused_before_at_rest_and_not_latched_when_clear(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    result = submit(rig, CommandKind.CLEAR_STOP)
    assert result.accepted is False
    assert result.code in ("state_refused", "not_latched")
    start_drifting(rig)
    assert stop(rig).accepted
    refused = submit(rig, CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "stop_in_progress")
    assert snap(rig).control.stop.latched is True
    rig.fake.set_joint_speeds([0.0] * 6)
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 4.0, "at_rest")
    cleared = submit(rig, CommandKind.CLEAR_STOP)
    assert (cleared.accepted, cleared.code) == (True, None)
    wait_until(lambda: not snap(rig).control.stop.latched, 3.0, "latch cleared")
    wait_no_operation(rig)
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    again = submit(rig, CommandKind.CLEAR_STOP)
    assert again.accepted is False
    assert again.code in ("state_refused", "not_latched")
    end = wait_operation_end(rig, "clear_stop")
    assert end.data["what"] == "succeeded"


# -- the escalation ladder ----------------------------------------------------------------------


def latch_at(rig: CoreRig) -> int:
    started = time.perf_counter_ns()
    assert stop(rig).accepted
    return started


def test_arm_at_rest_at_latch_time_sends_nothing_and_reaches_at_rest_quickly(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    rig.fake.clear_received()
    started = time.perf_counter()
    assert stop(rig).accepted
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 1.0, "at_rest")
    assert time.perf_counter() - started < 0.3 + 0.2
    time.sleep(1.7)  # past every rung of the ladder
    names = {r.name for r in rig.fake.received()}
    assert names <= {"robotmode", "geterrorid"}
    assert phase(rig) is StopPhase.AT_REST


def test_a_drifting_arm_gets_reset_robot_1_5_s_after_the_latch_and_then_rests(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    start_drifting(rig)
    rig.fake.clear_received()
    t0 = latch_at(rig)
    wait_until(lambda: count(rig, "resetrobot") == 1, 3.0, "ResetRobot")
    delay_s = (times(rig, "resetrobot")[0] - t0) / 1e9
    assert abs(delay_s - 1.5) <= TOLERANCE_S, delay_s
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 3.0, "at_rest")
    time.sleep(1.2)
    assert count(rig, "resetrobot") == 1
    assert count(rig, "disablerobot") == 0
    assert phase(rig) is StopPhase.AT_REST


@pytest.mark.slow
def test_with_reset_ignored_disable_robot_follows_1_0_s_later(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    to_enabled(rig)
    rig.fake.faults.reset_ignored = True
    start_drifting(rig)
    rig.fake.clear_received()
    t0 = latch_at(rig)
    wait_until(lambda: count(rig, "disablerobot") == 1, 4.0, "DisableRobot")
    reset_s = (times(rig, "resetrobot")[0] - t0) / 1e9
    disable_s = (times(rig, "disablerobot")[0] - t0) / 1e9
    assert abs(reset_s - 1.5) <= TOLERANCE_S, reset_s
    assert abs(disable_s - 2.5) <= TOLERANCE_S, disable_s
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 3.0, "at_rest")
    time.sleep(1.8)
    assert count(rig, "resetrobot") == 1
    assert count(rig, "disablerobot") == 1


@pytest.mark.slow
def test_with_both_ignored_estop_required_comes_1_5_s_after_the_disable(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    rig.fake.faults.reset_ignored = True
    rig.fake.faults.disable_ignored = True
    start_drifting(rig)
    rig.fake.clear_received()
    t0 = latch_at(rig)
    wait_until(lambda: phase(rig) is StopPhase.ESTOP_REQUIRED, 6.0, "estop_required")
    reached_s = (time.perf_counter_ns() - t0) / 1e9
    assert 3.9 <= reached_s <= 4.4, reached_s
    assert abs((times(rig, "resetrobot")[0] - t0) / 1e9 - 1.5) <= TOLERANCE_S
    assert abs((times(rig, "disablerobot")[0] - t0) / 1e9 - 2.5) <= TOLERANCE_S
    time.sleep(1.5)
    assert phase(rig) is StopPhase.ESTOP_REQUIRED  # never leaves it while the arm moves
    assert count(rig, "resetrobot") == 1
    assert count(rig, "disablerobot") == 1
    refused = submit(rig, CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "stop_in_progress")
    rig.fake.set_joint_speeds([0.0] * 6)  # the operator pressed the E-stop
    wait_until(lambda: phase(rig) is StopPhase.AT_REST, 3.0, "at_rest")
    assert snap(rig).control.stop.latched is True


def test_the_stop_disable_is_a_session_reset_and_fails_a_pending_operation_with_link_lost(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    epoch = snap(rig).control.session_epoch
    rig.fake.faults.reset_ignored = True
    start_drifting(rig)
    assert stop(rig).accepted
    wait_until(lambda: count(rig, "disablerobot") == 1, 5.0, "DisableRobot")
    wait_until(lambda: snap(rig).control.session_epoch > epoch, 3.0, "session reset")
    assert snap(rig).control.session_enabled is False
    assert snap(rig).control.stop.latched is True


@pytest.mark.slow
def test_ruling_an_unarmed_sequence_arms_itself_when_the_arm_is_seen_moving(
    core_factory: CoreFactory,
) -> None:
    """Latch while feedback is down (unarmed); escalation counts from the first sight of motion."""
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    rig.fake.faults.reset_ignored = True
    rig.fake.set_listening("feedback", False)
    rig.fake.drop_connections("feedback")
    wait_until(lambda: snap(rig).feedback_link.state.value != "up", 3.0, "feedback down")
    assert stop(rig).accepted
    rig.fake.set_joint_speeds(DRIFT)  # the arm moves while the sequence is blind
    time.sleep(2.0)
    assert count(rig, "resetrobot") == 0  # unarmed: it waits, whatever the time
    # motion.md 12: unknown counts as not motionless, so a blind unarmed sequence stays in
    # planned_stop and clear_stop stays refused until the state is known.
    assert phase(rig) is StopPhase.PLANNED_STOP
    refused = submit(rig, CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "stop_in_progress")
    before = rig.fake.snapshot().connections_total["feedback"]
    rig.fake.set_listening("feedback", True)
    wait_until(lambda: rig.fake.snapshot().connections_total["feedback"] > before, 8.0, "reconnect")
    back = time.perf_counter_ns()
    wait_until(lambda: count(rig, "resetrobot") == 1, 5.0, "ResetRobot")
    delay_s = (times(rig, "resetrobot")[0] - back) / 1e9
    assert 1.3 <= delay_s <= 2.2, delay_s  # 1.5 s counted from the moment motion was seen
    rig.fake.set_joint_speeds([0.0] * 6)


# -- criterion 8: STOP jobs go first ------------------------------------------------------------


def test_a_stop_job_is_sent_while_a_slow_request_is_in_flight_with_the_reserved_connection(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0", fake_config=FAST, robot_extra={"reserve_stop_connection": True}
    )
    to_enabled(rig)
    wait_until(
        lambda: rig.fake.snapshot().connections_open["dashboard"] == 2, 5.0, "two connections"
    )
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 1.9}
    rig.fake.faults.reset_ignored = False
    start_drifting(rig)
    rig.fake.clear_received()
    assert submit(rig, CommandKind.REFRESH_ALARMS).accepted
    wait_until(lambda: count(rig, "geterrorid") >= 1, 2.0, "slow request in flight")
    t_slow = times(rig, "geterrorid")[0]
    t0 = latch_at(rig)
    wait_until(lambda: count(rig, "resetrobot") == 1, 4.0, "ResetRobot")
    reset_at = times(rig, "resetrobot")[0]
    assert (reset_at - t_slow) / 1e9 < 1.8  # while the slow request was still in flight
    assert abs((reset_at - t0) / 1e9 - 1.5) <= TOLERANCE_S
    conn = {r.name: r.connection_id for r in rig.fake.received()}
    assert conn["resetrobot"] != conn["geterrorid"]  # the reserved connection carried it


def test_a_stop_job_is_sent_before_queued_commands_queries_and_polls(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    start_drifting(rig)
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 1.9}  # the main worker is busy
    rig.fake.clear_received()
    assert submit(rig, CommandKind.REFRESH_ALARMS).accepted  # in flight
    wait_until(lambda: count(rig, "geterrorid") >= 1, 2.0, "request in flight")
    assert stop(rig).accepted
    for _ in range(3):
        submit(rig, CommandKind.REFRESH_ALARMS)  # queued behind it, before the Stop job exists
    wait_until(lambda: count(rig, "resetrobot") >= 1, 5.0, "ResetRobot")
    names = [r.name for r in rig.fake.received()]
    first_query = names.index("geterrorid")
    assert names[first_query + 1] == "resetrobot"  # next after the one in flight
