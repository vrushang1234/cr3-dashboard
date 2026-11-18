"""T4.6 criterion 4: recovery from the physical E-stop from the dashboard alone."""

from __future__ import annotations

import time

import pytest

from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
    command,
    enable,
    snap,
    submit,
    to_enabled,
    wait_at_rest,
    wait_for_state,
    wait_no_operation,
    wait_operation_end,
    wait_state_is_derived,
)
from tests.support import wait_until


def alarm_ids(rig: CoreRig) -> set[int]:
    ids = snap(rig).alarms.error_ids
    assert ids is not None
    controller, *servos = ids.controller, *ids.servo
    return {*controller, *(i for joint in servos for i in joint)}


def recover(rig: CoreRig, *, latched: bool = False, external: bool = True) -> None:
    """clear_error, power_on, enable (and clear_stop if a latch is set) and nothing else."""
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_no_operation(rig)
    if latched and external:
        # the arm kept drifting while no stream of ours existed: core.md 6.2 latched that as
        # external control, which only an acknowledgement clears
        assert snap(rig).control.external_latched is True
        assert submit(rig, CommandKind.ACKNOWLEDGE_EXTERNAL).accepted
    elif latched:
        # ruling 59(c): motion during a Stop sequence is never external control
        assert snap(rig).control.external_latched is False
    wait_for_state(rig, RobotState.POWERED_OFF)
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.DISABLED, 10.0)
    wait_no_operation(rig)
    wait_at_rest(rig)
    assert enable(rig).accepted
    wait_no_operation(rig)
    if latched:
        wait_for_state(rig, RobotState.STOP_LATCHED)
        wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 3.0)
        assert submit(rig, CommandKind.CLEAR_STOP).accepted
        wait_no_operation(rig)
    wait_for_state(rig, RobotState.ENABLED_IDLE, 8.0)


def test_estop_gives_error_with_alarm_116_and_clear_error_fails_while_it_is_pressed(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    rig.fake.press_estop()
    wait_for_state(rig, RobotState.ERROR)
    wait_until(lambda: 116 in alarm_ids(rig), 3.0, "alarm 116 listed")
    assert snap(rig).control.session_enabled is False
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    end = wait_operation_end(rig, "clear_error", 8.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "alarm")
    assert snap(rig).state is RobotState.ERROR
    assert 116 in alarm_ids(rig)


def test_after_the_button_is_released_three_commands_recover_the_arm(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    rig.fake.press_estop()
    wait_for_state(rig, RobotState.ERROR)
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_operation_end(rig, "clear_error", 8.0)
    wait_no_operation(rig)
    rig.fake.release_estop()
    rig.fake.clear_received()
    recover(rig)
    sent = [r.name for r in rig.fake.received() if r.port == "dashboard"]
    commands = [n for n in sent if n not in ("robotmode", "geterrorid")]
    assert commands == ["clearerror", "poweron", "enablerobot"]  # no other command was needed
    assert snap(rig).control.session_enabled is True
    assert rig.fake.snapshot().enabled is True


def _enable_then_estop(rig: CoreRig, *, estop_after_command_reaches_robot: bool) -> None:
    """Both orders of the race between EnableRobot and the E-stop, forced explicitly."""
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    if not estop_after_command_reaches_robot:
        # the button is pressed first, but the server has not heard of it: feedback is silent
        # until the robot's error reply to EnableRobot has been handled
        rig.fake.faults.feedback_silent = True
        rig.fake.press_estop()
    assert enable(rig, rest=False).accepted
    if estop_after_command_reaches_robot:
        wait_until(
            lambda: any(r.name == "enablerobot" for r in rig.fake.received()), 3.0, "EnableRobot"
        )
        time.sleep(0.1)  # the 0.5 s enabling is under way
        rig.fake.press_estop()


def _finish_estop_enable(rig: CoreRig) -> None:
    wait_for_state(rig, RobotState.ERROR)
    assert snap(rig).control.session_enabled is False
    wait_no_operation(rig)
    rig.fake.release_estop()
    recover(rig)


def test_estop_after_enable_reached_the_robot_fails_the_enable_and_the_same_recovery_works(
    core_factory: CoreFactory,
) -> None:
    # core.md 7.4: an enable fails at its timeout, on link loss, or on a rejection; here the
    # command was accepted by the robot and the alarm (116) keeps the confirmation from coming
    rig = core_factory(robot_id="r0", fake_config=FakeRobotConfig(time_scale=2.0))
    _enable_then_estop(rig, estop_after_command_reaches_robot=True)
    end = wait_operation_end(rig, "enable", 12.0)
    assert end.data["what"] == "failed"
    assert end.data["code"] in ("alarm", "timeout")
    _finish_estop_enable(rig)


def test_estop_before_enable_reached_the_robot_fails_with_rejected_and_the_same_recovery_works(
    core_factory: CoreFactory,
) -> None:
    # core.md 7.4: the robot answers EnableRobot with an error (it is E-stopped), which ends the
    # operation as a rejection
    rig = core_factory(robot_id="r0", fake_config=FakeRobotConfig(time_scale=2.0))
    _enable_then_estop(rig, estop_after_command_reaches_robot=False)
    end = wait_operation_end(rig, "enable", 12.0)
    assert end.data["what"] == "failed"
    assert end.data["code"] == "rejected"
    rig.fake.faults.feedback_silent = False
    _finish_estop_enable(rig)


@pytest.mark.slow
def test_estop_during_a_stop_sequence_ends_it_and_recovery_clears_the_latch(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    rig.fake.faults.reset_ignored = True
    rig.fake.faults.disable_ignored = True
    rig.fake.set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm moving")
    assert submit(rig, CommandKind.STOP).accepted
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.DISABLE_ROBOT, 5.0, "disable rung")
    rig.fake.press_estop()  # the operator reaches for the real button
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 3.0, "at_rest")
    wait_for_state(rig, RobotState.ERROR)
    assert snap(rig).control.stop.latched is True
    rig.fake.release_estop()
    rig.fake.faults.reset_ignored = False
    rig.fake.faults.disable_ignored = False
    recover(rig, latched=True, external=False)  # ruling 59(c): no external-control latch to clear
    assert snap(rig).control.stop.latched is False


def test_estop_during_power_on_is_an_error_and_recovery_works(core_factory: CoreFactory) -> None:
    rig = core_factory(
        robot_id="r0", fake_config=FakeRobotConfig(time_scale=4.0, initial_powered=False)
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.POWERING_ON)
    rig.fake.press_estop()
    end = wait_operation_end(rig, "power_on", 8.0)
    assert end.data["what"] == "failed"
    wait_for_state(rig, RobotState.ERROR)
    rig.fake.release_estop()
    wait_no_operation(rig)
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_for_state(rig, RobotState.POWERED_OFF)
    wait_no_operation(rig)
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.DISABLED, 10.0)


def test_stop_is_accepted_while_the_estop_is_pressed(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    rig.fake.press_estop()
    wait_for_state(rig, RobotState.ERROR)
    assert rig.core.submit(command(CommandKind.STOP, "r0", reason="test")).accepted
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 3.0, "at_rest")
    time.sleep(0.2)
    wait_state_is_derived(rig)
