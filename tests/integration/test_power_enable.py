"""T4.6 criteria 1 to 3, 5, 6, 12, 13: power on, enable, disable, clear error, speed (x2)."""

from __future__ import annotations

import time

import pytest

from backend.core.state_machine import COMMAND_TABLE, CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    ENABLE_TEXT,
    FAST,
    command,
    enable,
    operation_events,
    sent_to_robot,
    snap,
    submit,
    to_enabled,
    wait_for_state,
    wait_no_operation,
    wait_operation_end,
)
from tests.support import wait_until

WATCHED = (CommandKind.ENABLE, CommandKind.DISABLE)


@pytest.fixture(params=[1, 2], ids=["one-robot", "two-robots"])
def rigs(request: pytest.FixtureRequest, core_factory: CoreFactory) -> list[CoreRig]:
    return [core_factory(robot_id=f"r{i}", fake_config=FAST) for i in range(request.param)]


# -- criterion 1: enable -------------------------------------------------------------------------


def test_enable_sends_the_four_parameter_form_and_reaches_enabled_idle(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    result = enable(rig)
    assert (result.accepted, result.code) == (True, None)
    assert result.operation_id is not None
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    wait_no_operation(rig)
    sent = sent_to_robot(rig)
    assert sent.count(ENABLE_TEXT) == 1
    assert [t for t in sent if t.startswith("EnableRobot")] == [ENABLE_TEXT]
    assert "Continue()" not in sent  # the queue was already running
    control = snap(rig).control
    assert control.session_enabled is True
    assert control.speed_fraction == 0.25
    assert rig.fake.snapshot().payload == (1.3, 0.0, 0.0, 60.0)
    end = wait_operation_end(rig, "enable")
    assert (end.data["what"], end.data["code"]) == ("succeeded", None)
    assert end.data["operation_id"] == result.operation_id
    for other in rigs[1:]:  # the second robot is untouched
        assert snap(other).state is RobotState.DISABLED
        assert other.fake.snapshot().enabled is False


def test_enable_sends_continue_only_when_the_queue_was_not_running(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.faults.queue_stopped_after_enable = True
    rig.fake.clear_received()
    assert enable(rig).accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    sent = sent_to_robot(rig)
    assert sent.count("Continue()") == 1
    assert sent.index(ENABLE_TEXT) < sent.index("Continue()")
    assert rig.fake.snapshot().queue_running is True


def test_enable_follows_the_configured_payload(core_factory: CoreFactory) -> None:
    rig = core_factory(
        fake_config=FAST,
        robot_extra={"payload": {"mass_kg": 0.5, "center_mm": [1.0, -2.0, 30.0]}},
    )
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    assert enable(rig, "cr3").accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    assert "EnableRobot(0.500000,1.000000,-2.000000,30.000000)" in sent_to_robot(rig)


def test_enable_without_a_valid_confirmation_is_refused_and_sends_nothing(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    for params in ({}, {"confirmation_ok": False}):
        result = submit(rig, CommandKind.ENABLE, **params)
        assert (result.accepted, result.code) == (False, "confirmation_void")
    assert [t for t in sent_to_robot(rig) if not t.startswith(("RobotMode", "GetErrorID"))] == []
    assert snap(rig).state is RobotState.DISABLED


def test_enable_with_the_arm_not_at_rest_is_refused(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.set_joint_speeds([5.0, 0, 0, 0, 0, 0])
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")
    result = enable(rig, rest=False)
    assert (result.accepted, result.code) == (False, "not_at_rest")
    rig.fake.set_joint_speeds([0.0] * 6)


def test_enable_while_enabled_is_refused_by_the_table(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    to_enabled(rig)
    result = enable(rig, rest=False)
    assert (result.accepted, result.code) == (False, "state_refused")


# -- criterion 2: disable ------------------------------------------------------------------------


@pytest.mark.parametrize("behaviour", ["replies", "closes", "slow"])
def test_disable_reaches_disabled_whatever_the_robot_does_with_the_reply(
    rigs: list[CoreRig], behaviour: str
) -> None:
    rig = rigs[0]
    to_enabled(rig)
    epoch = snap(rig).control.session_epoch
    if behaviour == "closes":
        rig.fake.faults.disable_closes_connection = True
    elif behaviour == "slow":
        rig.fake.faults.reply_delay_by_command = {"disablerobot": 1.5}
    result = submit(rig, CommandKind.DISABLE)
    assert (result.accepted, result.code) == (True, None)
    wait_for_state(rig, RobotState.DISABLED, 8.0)
    wait_no_operation(rig)
    control = snap(rig).control
    assert control.session_enabled is False
    assert control.session_epoch == epoch + 1
    end = wait_operation_end(rig, "disable")
    assert end.data["what"] == "succeeded"
    # the dashboard link recovers by itself and the robot can be enabled again
    rig.fake.faults.disable_closes_connection = False
    rig.fake.faults.reply_delay_by_command = {}
    wait_until(lambda: snap(rig).dashboard.state.value == "up", 6.0, "dashboard link up")
    assert enable(rig).accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)


def test_disable_sends_exactly_one_disable_robot(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    to_enabled(rig)
    rig.fake.clear_received()
    assert submit(rig, CommandKind.DISABLE).accepted
    wait_for_state(rig, RobotState.DISABLED)
    assert received_count(rig, "disablerobot") == 1


def received_count(rig: CoreRig, name: str) -> int:
    return sum(1 for r in rig.fake.received() if r.name == name)


def test_disable_is_refused_when_the_arm_is_not_at_rest(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    to_enabled(rig)
    rig.fake.set_joint_speeds([5.0, 0, 0, 0, 0, 0])
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")
    # an enabled, moving arm is not ENABLED_IDLE: the table or the guard refuses a plain disable
    result = submit(rig, CommandKind.AUTO_DISABLE)
    assert result.accepted is False
    rig.fake.set_joint_speeds([0.0] * 6)


# -- criterion 3: power on -----------------------------------------------------------------------


@pytest.mark.serial
@pytest.mark.parametrize("reply", ["at_once", "delayed"])
def test_power_on_passes_through_powering_on_to_disabled(
    core_factory: CoreFactory, reply: str
) -> None:
    rig = core_factory(
        fake_config=FakeRobotConfig(time_scale=5.0, initial_powered=False),
        robot_id="r0",
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    if reply == "delayed":
        rig.fake.faults.power_on_reply_delayed = True
    states: list[RobotState] = []
    result = submit(rig, CommandKind.POWER_ON)
    assert (result.accepted, result.code) == (True, None)
    deadline = time.perf_counter() + 8.0
    while time.perf_counter() < deadline:
        state = snap(rig).state
        if not states or states[-1] is not state:
            states.append(state)
        if state is RobotState.DISABLED:
            break
        time.sleep(0.005)
    assert RobotState.POWERING_ON in states
    assert states[-1] is RobotState.DISABLED
    assert states.index(RobotState.POWERING_ON) < states.index(RobotState.DISABLED)
    end = wait_operation_end(rig, "power_on")
    assert end.data["what"] == "succeeded"


@pytest.mark.parametrize("reply", ["at_once", "delayed"])
def test_while_powering_on_every_command_but_the_daggered_ones_is_busy(
    core_factory: CoreFactory, reply: str
) -> None:
    rig = core_factory(
        fake_config=FakeRobotConfig(time_scale=4.0, initial_powered=False), robot_id="r0"
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    if reply == "delayed":
        rig.fake.faults.power_on_reply_delayed = True
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.POWERING_ON)
    daggers = {
        CommandKind.REFRESH_ALARMS,
        CommandKind.STOP,
        CommandKind.SET_SPEED,
        CommandKind.ACKNOWLEDGE_EXTERNAL,
        CommandKind.HALT,
        CommandKind.MOTION_HEARTBEAT,
        CommandKind.MOTION_STOP,
        CommandKind.SAVE_POINT,
    }
    phase_2 = (
        CommandKind.CLEAR_STOP,
        CommandKind.POWER_ON,
        CommandKind.ENABLE,
        CommandKind.DISABLE,
        CommandKind.AUTO_DISABLE,
        CommandKind.CLEAR_ERROR,
    )
    assert snap(rig).control.operation is not None
    for kind in phase_2:
        assert kind not in daggers
        result = submit(rig, kind, confirmation_ok=True)
        assert (result.accepted, result.code) == (False, "busy"), kind
    for kind in (CommandKind.SET_SPEED, CommandKind.HALT):
        result = submit(rig, kind, fraction=0.5)
        assert result.code != "busy", kind
    wait_for_state(rig, RobotState.DISABLED, 8.0)


# -- criterion 5: clear error --------------------------------------------------------------------


def test_clear_error_succeeds_when_the_alarm_can_be_cleared(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    result = submit(rig, CommandKind.CLEAR_ERROR)
    assert (result.accepted, result.code) == (True, None)
    wait_for_state(rig, RobotState.DISABLED)
    end = wait_operation_end(rig, "clear_error")
    assert end.data["what"] == "succeeded"
    assert snap(rig).control.session_enabled is False


def test_clear_error_with_a_persistent_alarm_fails_and_lists_it(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.faults.persistent_alarms = frozenset({17})
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    end = wait_operation_end(rig, "clear_error", 8.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "alarm")
    assert snap(rig).state is RobotState.ERROR
    assert snap(rig).alarms.error_ids is not None
    assert any(a.info.alarm_id == 17 for a in snap(rig).alarms.described)
    assert "17" in end.message or "alarm" in end.message.lower()


def test_a_failed_enable_after_clear_error_is_reported_once_and_not_retried(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.faults.enable_raises_alarms = (64,)
    rig.fake.clear_received()
    assert enable(rig).accepted
    end = wait_operation_end(rig, "enable", 8.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "alarm")
    wait_for_state(rig, RobotState.ERROR)
    time.sleep(0.6)
    enables = [t for t in sent_to_robot(rig) if t.startswith("EnableRobot")]
    assert len(enables) == 1  # not retried by the server
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_for_state(rig, RobotState.DISABLED)
    wait_no_operation(rig)
    time.sleep(0.4)
    assert len([t for t in sent_to_robot(rig) if t.startswith("EnableRobot")]) == 1
    assert snap(rig).control.session_enabled is False


# -- criterion 6: the command table --------------------------------------------------------------


PHASE_2_KINDS = (
    CommandKind.CLEAR_STOP,
    CommandKind.POWER_ON,
    CommandKind.ENABLE,
    CommandKind.DISABLE,
    CommandKind.AUTO_DISABLE,
    CommandKind.CLEAR_ERROR,
    CommandKind.SET_SPEED,
    CommandKind.ACKNOWLEDGE_EXTERNAL,
    CommandKind.HALT,
)


def reach(rig: CoreRig, state: RobotState) -> None:
    """Put the fake robot (not the server) into the scene of `state`, then wait for the core."""
    if state is RobotState.POWERED_OFF:
        rig.fake.set_alarms()
        rig.fake.set_power(powered=False, enabled=False)
    elif state is RobotState.ERROR:
        rig.fake.set_alarms(controller=[17])
    elif state is RobotState.DISABLED:
        rig.fake.set_alarms()
        rig.fake.set_power(powered=True, enabled=False)
    elif state is RobotState.ENABLED_UNCLAIMED:
        rig.fake.set_alarms()
        rig.fake.set_power(powered=True, enabled=True)
    wait_for_state(rig, state, 8.0)
    wait_no_operation(rig, 8.0)


@pytest.mark.serial
@pytest.mark.parametrize(
    "state",
    [
        RobotState.DISABLED,
        RobotState.POWERED_OFF,
        RobotState.ERROR,
        RobotState.ENABLED_UNCLAIMED,
    ],
)
def test_the_core_verdict_follows_the_command_table_in_every_reachable_state(
    rigs: list[CoreRig], state: RobotState
) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    for kind in PHASE_2_KINDS:
        reach(rig, state)
        cell = COMMAND_TABLE[kind][state]
        result = submit(rig, kind, confirmation_ok=True, fraction=0.5)
        if cell == "-":
            assert (result.accepted, result.code) == (False, "state_refused"), (state, kind)
        elif cell == "Y":
            assert (result.accepted, result.code) == (True, None), (state, kind)
        else:
            assert result.accepted or result.code not in (
                "not_implemented",
                "phase_locked",
                "busy",
            ), (state, kind, result.code)
        wait_no_operation(rig, 8.0)


def test_phase_4_commands_are_refused_by_the_state_or_the_missing_end_effector_when_disabled(
    rigs: list[CoreRig],
) -> None:
    # M6: go-to and drag mode (T6.8, T6.9) are refused by the state table in a disabled arm; the
    # gripper commands (T6.11), allowed in DISABLED, are refused by guard G10 (G13 for Connect)
    # because these rigs configure no end effector (core.md 7.3).
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    for kind, code in (
        (CommandKind.PLAN_GOTO, "state_refused"),
        (CommandKind.DRAG_START, "state_refused"),
        (CommandKind.DRAG_STOP, "state_refused"),
        (CommandKind.GRIPPER_CONNECT, "no_end_effector"),
        (CommandKind.GRIPPER_HOME, "no_end_effector"),
    ):
        result = submit(rig, kind)
        assert (result.accepted, result.code) == (False, code), kind


def test_phase_3_commands_are_implemented_and_refused_by_the_state_when_disabled(
    rigs: list[CoreRig],
) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    for kind in (CommandKind.JOG_START, CommandKind.PLAN_STEP):
        result = submit(rig, kind)
        assert (result.accepted, result.code) == (False, "state_refused"), kind


# -- criterion 12: speed -------------------------------------------------------------------------


def test_set_speed_stores_the_fraction_and_sends_nothing(rigs: list[CoreRig]) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    assert snap(rig).control.speed_fraction == 0.25
    rig.fake.clear_received()
    for fraction in (0.05, 0.5, 1.0):
        result = submit(rig, CommandKind.SET_SPEED, fraction=fraction)
        assert (result.accepted, result.code) == (True, None)
        assert snap(rig).control.speed_fraction == fraction
    time.sleep(0.2)
    assert [t for t in sent_to_robot(rig) if not t.startswith(("RobotMode", "GetErrorID"))] == []
    assert rig.fake.snapshot().speed_ratio == 50.0
    rig.core.stop()


@pytest.mark.parametrize("fraction", [0.0, 0.04, 1.01, -1.0, float("nan")])
def test_set_speed_outside_the_range_is_refused(rigs: list[CoreRig], fraction: float) -> None:
    rig = rigs[0]
    wait_for_state(rig, RobotState.DISABLED)
    result = submit(rig, CommandKind.SET_SPEED, fraction=fraction)
    assert result.accepted is False
    assert snap(rig).control.speed_fraction == 0.25


def test_the_speed_is_0_25_after_every_start(core_factory: CoreFactory) -> None:
    rig = core_factory(fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    assert submit(rig, CommandKind.SET_SPEED, "cr3", fraction=0.9).accepted
    rig.core.stop()
    again = core_factory(fake_config=FAST, robot_id="cr3")
    wait_for_state(again, RobotState.DISABLED)
    assert snap(again).control.speed_fraction == 0.25


# -- criterion 13 --------------------------------------------------------------------------------


def test_the_motion_port_stays_closed_and_nothing_is_unmodelled(rigs: list[CoreRig]) -> None:
    for rig in rigs:
        to_enabled(rig, rig.core.snapshot().robot_id)
        assert submit(rig, CommandKind.DISABLE, rig.core.snapshot().robot_id).accepted
        wait_for_state(rig, RobotState.DISABLED)
    for rig in rigs:
        fake = rig.fake.snapshot()
        assert fake.connections_total["motion"] == 0
        assert fake.unmodelled_commands == ()
    assert command(CommandKind.STOP).kind is CommandKind.STOP
    assert operation_events(rigs[0])
