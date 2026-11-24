"""Rulings 1, 2, 3, 4, 7, 8, 11, 12 and 13 of BOARD.md (Phase 1 and 2 review), at the core.

Each test would have failed before the fix. Everything goes through `RobotCore.submit`,
`RobotCore.snapshot`, the event bus and the fake robot's public API.
"""

from __future__ import annotations

import time

import pytest

from backend.core.drivers import Command
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig, MultiClientPolicy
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
    wait_operation_end,
)
from tests.support import wait_until

UNCLAIMED = FakeRobotConfig(time_scale=20.0, initial_enabled=True)
POWERED_OFF = FakeRobotConfig(time_scale=20.0, initial_powered=False)
DRIFT = [5.0, 0.0, 0.0, 0.0, 0.0, 0.0]
NOT_STOP_CLASS = {"continue", "enablerobot", "poweron", "clearerror", "disablerobot"}


def stop(rig: CoreRig) -> None:
    result = rig.core.submit(command(CommandKind.STOP, "r0", client_id="client-9", reason="test"))
    assert result.accepted


def names(rig: CoreRig) -> list[str]:
    return [r.name for r in rig.fake.received()]


def wait_received(rig: CoreRig, name: str, timeout_s: float = 3.0) -> None:
    wait_until(lambda: name in names(rig), timeout_s, f"{name} received")


def wait_pending(rig: CoreRig, kind: str) -> None:
    wait_until(
        lambda: (
            snap(rig).control.operation is not None and snap(rig).control.operation.kind == kind
        ),
        3.0,
        f"{kind} pending",
    )


def assert_ended(rig: CoreRig, kind: str, what: str, code: str | None) -> None:
    end = wait_operation_end(rig, kind, 8.0)
    assert (end.data["what"], end.data["code"]) == (what, code)


# -- ruling 1: Stop ends a pending operation (and its queued commands) ---------------------------


def test_stop_during_a_pending_enable_ends_it_stopped_and_no_continue_follows(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    rig.fake.faults.queue_stopped_after_enable = True  # the core would send Continue()
    rig.fake.faults.reply_delay_by_command = {"enablerobot": 1.0}
    assert enable(rig).accepted
    wait_received(rig, "enablerobot")
    stop(rig)
    assert_ended(rig, "enable", "failed", "stopped")
    sent_before = len(names(rig))
    time.sleep(1.5)  # past the reply and past CONTINUE_AFTER_MS: nothing may follow
    assert not NOT_STOP_CLASS & set(names(rig)[sent_before:])
    assert "continue" not in names(rig)
    assert snap(rig).control.session_enabled is False


def test_stop_during_a_pending_power_on_ends_it_stopped(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=POWERED_OFF)
    wait_for_state(rig, RobotState.POWERED_OFF)
    rig.fake.faults.power_on_reply_delayed = True
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_received(rig, "poweron")
    stop(rig)
    assert_ended(rig, "power_on", "failed", "stopped")
    wait_until(lambda: rig.fake.snapshot().robot_mode == 4, 5.0, "powered on by the robot")
    time.sleep(0.5)
    assert names(rig).count("poweron") == 1
    assert "enablerobot" not in names(rig)


def test_stop_during_a_pending_clear_error_ends_it_stopped_and_drops_its_queue(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    rig.fake.faults.reply_delay_by_command = {"clearerror": 1.0}
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_received(rig, "clearerror")
    stop(rig)
    assert_ended(rig, "clear_error", "failed", "stopped")
    sent_before = len(names(rig))
    time.sleep(1.5)
    assert not NOT_STOP_CLASS & set(names(rig)[sent_before:])
    assert "continue" not in names(rig)


# -- ruling 11: Stop never cancels a pending disable ---------------------------------------------


def start_slow_disable(rig: CoreRig, origin: str) -> None:
    """A disable of the given origin pending, queued behind a slow request in flight."""
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 1.5}
    assert submit(rig, CommandKind.REFRESH_ALARMS).accepted
    wait_received(rig, "geterrorid")
    if origin == "operator":
        assert submit(rig, CommandKind.DISABLE).accepted
    else:
        result = rig.core.submit(
            Command("r0", CommandKind.AUTO_DISABLE, {}, "shutdown", None)  # type: ignore[arg-type]
        )
        assert result.accepted, result.code
    wait_pending(rig, "disable")


@pytest.mark.parametrize("origin", ["operator", "exit"])
def test_stop_while_a_disable_is_pending_still_sends_it_and_the_arm_ends_disabled(
    core_factory: CoreFactory, origin: str
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    to_enabled(rig)
    start_slow_disable(rig, origin)
    assert "disablerobot" not in names(rig)  # still queued behind the slow request
    stop(rig)
    wait_until(lambda: not rig.fake.snapshot().enabled, 8.0, "arm disabled")
    assert "disablerobot" in names(rig)
    assert_ended(rig, "disable", "succeeded", None)


def test_stop_while_the_idle_timers_disable_is_pending_still_disables(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0, idle_disable_s=2.5)
    to_enabled(rig)
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 1.5}

    def keep_busy_until_the_timer_fires() -> bool:
        submit(rig, CommandKind.REFRESH_ALARMS)  # so that a slow request is always in flight
        return snap(rig).control.operation is not None

    wait_until(keep_busy_until_the_timer_fires, 6.0, "the idle timer's own disable")
    wait_pending(rig, "disable")
    stop(rig)
    wait_until(lambda: not rig.fake.snapshot().enabled, 8.0, "arm disabled")
    assert "disablerobot" in names(rig)
    events, _ = rig.events.since(0, limit=5000)
    origins = {
        e.data["origin"] for e in events if e.kind == "operation" and e.data.get("op") == "disable"
    }
    assert origins == {"idle_timer"}


# -- rulings 2 and 13: success needs every command answered with ErrorID 0 -----------------------


def sample_session_enabled(rig: CoreRig, seen: list[bool]) -> bool:
    seen.append(snap(rig).control.session_enabled)
    return snap(rig).control.operation is None


def test_enable_in_the_unclaimed_state_rejected_fails_rejected(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=UNCLAIMED)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    wait_at_rest(rig)
    rig.fake.faults.error_id_by_command = {"enablerobot": -1}
    assert enable(rig).accepted
    seen: list[bool] = []
    wait_until(lambda: sample_session_enabled(rig, seen), 5.0, "operation over")
    assert_ended(rig, "enable", "failed", "rejected")
    assert not any(seen)
    assert snap(rig).control.session_enabled is False
    assert "enablerobot" in names(rig)


def test_enable_in_the_unclaimed_state_rejected_after_the_hold_still_fails_rejected(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=UNCLAIMED)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    wait_at_rest(rig)
    rig.fake.faults.reply_delay_by_command = {"enablerobot": 0.6}  # past the 0.2 s hold
    rig.fake.faults.error_id_by_command = {"enablerobot": -1}
    assert enable(rig).accepted
    seen: list[bool] = []
    wait_until(lambda: sample_session_enabled(rig, seen), 5.0, "operation over")
    assert_ended(rig, "enable", "failed", "rejected")
    assert not any(seen)
    assert snap(rig).control.session_enabled is False


def test_enable_in_the_unclaimed_state_waits_for_the_answer_to_enablerobot(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=UNCLAIMED)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    wait_at_rest(rig)
    rig.fake.faults.reply_delay_by_command = {"enablerobot": 0.8}
    started = time.perf_counter()
    assert enable(rig).accepted
    wait_received(rig, "enablerobot")
    time.sleep(0.5)  # the feedback has shown "enabled" for far longer than 0.2 s
    assert snap(rig).control.operation is not None
    assert snap(rig).control.session_enabled is False
    assert_ended(rig, "enable", "succeeded", None)
    assert time.perf_counter() - started >= 0.8
    assert snap(rig).control.session_enabled is True


def test_a_command_lost_at_a_link_loss_fails_its_operation(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    rig.fake.set_alarms(controller=[17])
    wait_for_state(rig, RobotState.ERROR)
    rig.fake.faults.reply_delay_by_command = {"clearerror": 1.5}
    assert submit(rig, CommandKind.CLEAR_ERROR).accepted
    wait_received(rig, "clearerror")
    rig.fake.set_alarms()  # the flag clears while the reply is outstanding
    rig.fake.drop_connections("dashboard")
    end = wait_operation_end(rig, "clear_error", 8.0)
    assert end.data["what"] == "failed"
    assert end.data["code"] in ("link_lost", "rejected")


# -- ruling 3: the reserved Stop connection -------------------------------------------------------


def reserved_rig(core_factory: CoreFactory) -> CoreRig:
    rig = core_factory(
        robot_id="r0",
        fake_config=FAST,
        alarm_refresh_s=0.5,
        robot_extra={"reserve_stop_connection": True},
    )
    to_enabled(rig)
    return rig


def commands_on(rig: CoreRig, connection_id: int) -> list[str]:
    return [
        r.name
        for r in rig.fake.received()
        if r.port == "dashboard" and r.connection_id == connection_id
    ]


def main_link_id(rig: CoreRig) -> int:
    """The dashboard connection of the main worker: the one `EnableRobot()` arrived on.

    The numbering is the order of acceptance, which a loaded machine can change (the two
    first connects in either order, a reconnect), so no test assumes "main is 1".
    """
    wait_until(lambda: "enablerobot" in names(rig), 5.0, "EnableRobot received")
    return next(r.connection_id for r in rig.fake.received() if r.name == "enablerobot")


def reserved_link_id(rig: CoreRig, main_id: int) -> int:
    """The other dashboard connection: the reserved one (once it has sent its first command)."""

    def others() -> list[int]:
        return [
            r.connection_id
            for r in rig.fake.received()
            if r.port == "dashboard" and r.connection_id != main_id
        ]

    wait_until(lambda: bool(others()), 5.0, "the reserved connection's first command")
    return others()[0]


def start_drifting(rig: CoreRig) -> None:
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")


def test_the_reserved_connection_is_polled_and_first_answers_robot_mode(
    core_factory: CoreFactory,
) -> None:
    rig = reserved_rig(core_factory)
    wait_until(lambda: rig.fake.snapshot().connections_open["dashboard"] == 2, 5.0, "second")
    reserved = reserved_link_id(rig, main_link_id(rig))
    assert commands_on(rig, reserved)[0] == "robotmode"  # the up-check
    wait_until(lambda: len(commands_on(rig, reserved)) >= 3, 8.0, "polls on the reserved link")


def test_a_reserved_connection_that_never_answers_is_not_up_and_stop_goes_to_the_main_link(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=FAST,
        alarm_refresh_s=30.0,
        robot_extra={"reserve_stop_connection": True},
        start=False,
    )
    # set before the core connects: a policy set after the start can come after the reserved
    # connection was already accepted, and then it would be up and Stop would rightly use it
    rig.fake.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW
    rig.core.start()
    to_enabled(rig)
    main = main_link_id(rig)
    start_drifting(rig)
    rig.fake.clear_received()
    stop(rig)
    wait_until(lambda: "resetrobot" in names(rig), 6.0, "ResetRobot")
    sent = [r for r in rig.fake.received() if r.name == "resetrobot"]
    assert {r.connection_id for r in sent} == {main}


def test_when_the_fake_closes_the_reserved_connection_stop_still_reaches_the_robot(
    core_factory: CoreFactory,
) -> None:
    rig = reserved_rig(core_factory)
    main = main_link_id(rig)
    reserved = reserved_link_id(rig, main)
    rig.fake.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW  # no way back
    rig.fake.drop_connection("dashboard", reserved)
    start_drifting(rig)
    rig.fake.clear_received()
    stop(rig)
    wait_until(lambda: "resetrobot" in names(rig), 6.0, "ResetRobot")
    assert {r.connection_id for r in rig.fake.received() if r.name == "resetrobot"} == {main}


@pytest.mark.serial  # a: written again within 0.1 s
def test_a_stop_step_that_fails_in_flight_on_the_reserved_connection_is_sent_again_on_main(
    core_factory: CoreFactory,
) -> None:
    """Ruling 3 as BOARD.md ruling 127 reads it: a Stop command whose connection was closed
    before the reply goes back to the head of the one Stop queue and is written once more, at
    once, on the connection that is free; a job is written at most twice. Here every
    `ResetRobot()` closes its connection: exactly two, the first on the reserved connection, the
    second on the main one within 0.1 s; none more by the disable rung, 1.0 s later."""
    rig = reserved_rig(core_factory)
    main = main_link_id(rig)
    reserved = reserved_link_id(rig, main)
    rig.fake.faults.close_on_commands = frozenset({"resetrobot"})  # every attempt dies
    start_drifting(rig)
    rig.fake.clear_received()
    stop(rig)
    wait_until(lambda: names(rig).count("resetrobot") >= 2, 8.0, "ResetRobot sent again")
    wait_received(rig, "disablerobot", 3.0)  # the next rung: a third write would be before it
    resets = [r for r in rig.fake.received() if r.name == "resetrobot"]
    assert [r.connection_id for r in resets] == [reserved, main], resets
    gap_s = (resets[1].time_ns - resets[0].time_ns) / 1e9
    assert gap_s <= 0.1, f"written again {gap_s:.3f} s after the first write"
    rig.fake.faults.close_on_commands = frozenset()


# -- ruling 4: "at rest" needs steady angles too --------------------------------------------------

ZERO_SPEEDS = {"qd_actual_deg_s": (0.0,) * 6, "qd_target_deg_s": (0.0,) * 6}


def test_zero_reported_speeds_with_changing_angles_are_never_at_rest(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    rig.fake.faults.feedback_field_overrides = ZERO_SPEEDS
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "not at rest")
    seen: list[bool] = []
    deadline = time.perf_counter() + 1.0
    while time.perf_counter() < deadline:
        seen.append(snap(rig).control.at_rest)
        time.sleep(0.02)
    assert not any(seen)
    refused = enable(rig, rest=False)
    assert refused.accepted is False
    # steady again: at rest within the 200 ms window (plus a margin)
    rig.fake.set_joint_speeds([0.0] * 6)
    wait_until(lambda: snap(rig).control.at_rest, 1.0, "at rest again")
    assert enable(rig, rest=False).accepted


def test_stop_does_not_reach_at_rest_while_the_angles_change_with_zero_reported_speeds(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    to_enabled(rig)
    rig.fake.faults.feedback_field_overrides = ZERO_SPEEDS
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "not at rest")
    stop(rig)
    deadline = time.perf_counter() + 1.2  # ResetRobot at 1.5 s really stops the fake
    while time.perf_counter() < deadline:
        assert snap(rig).control.stop.phase is not StopPhase.AT_REST
        time.sleep(0.02)
    rig.fake.set_joint_speeds([0.0] * 6)
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 6.0, "at_rest")


# -- rulings 7 and 12: any external mode latches --------------------------------------------------


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        (2, "mode_brake_open_during_session"),
        (8, "mode_recording_during_session"),
        (11, "mode_jog_during_session"),
    ],
)
def test_modes_2_8_and_11_during_a_session_latch_external_control(
    core_factory: CoreFactory, mode: int, reason: str
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    assert snap(rig).control.session_enabled is True
    rig.fake.faults.feedback_field_overrides = {"robot_mode": mode}
    wait_until(lambda: snap(rig).control.external_latched, 4.0, "external control latched")
    control = snap(rig).control
    assert control.external_reason == reason
    assert control.session_enabled is False
    wait_for_state(rig, RobotState.EXTERNAL_CONTROL)
    events, _ = rig.events.since(0, limit=5000)
    detected = [e for e in events if e.kind == "external" and e.data["what"] == "detected"]
    assert [e.data["reason"] for e in detected] == [reason]
    rig.fake.faults.feedback_field_overrides = {}
    time.sleep(0.5)
    assert snap(rig).control.external_latched is True  # it stays until acknowledged
    assert snap(rig).control.session_enabled is False


# -- ruling 8: Stop commands after a reconnect ----------------------------------------------------


def reset_step_queued_behind_a_blocked_worker(rig: CoreRig) -> None:
    """Enabled and drifting; Stop pressed; its ResetRobot step queued behind a slow request."""
    to_enabled(rig)
    start_drifting(rig)
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 5.0}
    assert submit(rig, CommandKind.REFRESH_ALARMS).accepted
    wait_received(rig, "geterrorid")
    rig.fake.clear_received()
    stop(rig)
    wait_until(
        lambda: snap(rig).control.stop.phase is StopPhase.RESET_ROBOT, 4.0, "ResetRobot step"
    )
    assert "resetrobot" not in names(rig)  # the worker is blocked


def test_stop_steps_queued_across_a_reconnect_are_dropped_once_the_arm_is_at_rest(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    reset_step_queued_behind_a_blocked_worker(rig)
    rig.fake.set_joint_speeds([0.0] * 6)  # the arm comes to rest while the step waits
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 4.0, "at_rest")
    rig.fake.faults.reply_delay_by_command = {}
    rig.fake.drop_connections("dashboard")  # the dashboard link is rebuilt
    wait_until(lambda: snap(rig).dashboard.state.value != "up", 5.0, "dashboard down")
    wait_until(lambda: snap(rig).dashboard.state.value == "up", 15.0, "dashboard back")
    time.sleep(1.0)
    assert "resetrobot" not in names(rig)


def test_stop_steps_queued_across_a_reconnect_are_sent_when_the_arm_is_not_at_rest(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, alarm_refresh_s=30.0)
    reset_step_queued_behind_a_blocked_worker(rig)
    rig.fake.faults.reply_delay_by_command = {}
    rig.fake.drop_connections("dashboard")
    wait_until(lambda: "resetrobot" in names(rig), 15.0, "ResetRobot after the reconnect")
    assert snap(rig).control.stop.latched is True
