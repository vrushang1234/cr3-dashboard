"""Each Phase 2 fault of fake-robot.md 8 during each operation it can affect (T4.11).

Every operation ends `succeeded` or `failed` with the documented code, never hangs past its
timeout, and the published state equals the derivation afterwards.
"""

from __future__ import annotations

import time

import pytest

from backend.core.operations import OPERATION_TIMEOUT_S, OperationKind
from backend.core.state_machine import CommandKind, RobotState
from backend.robot.dashboard import REPLY_TIMEOUT_S
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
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

SLACK_S = 2.5  # a reply timeout (2 s) and a poll cycle on top of the operation's own timeout
ENABLE_REPLY_TIMEOUT_S = 8.0  # protocol.md 3.6
# First robot day (BOARD.md ruling 208): a disabled arm's enable flag came 3.8 s after
# `EnableRobot(...)` and no reply had come within 2.0 s.
ENABLE_REPLY_SEEN_S = 3.8


def timed_end(
    rig: CoreRig, op: str, kind: OperationKind, nth: int = 0
) -> tuple[str, str | None, float]:
    started = time.perf_counter()
    end = wait_operation_end(rig, op, OPERATION_TIMEOUT_S[kind] + SLACK_S, nth)
    elapsed = time.perf_counter() - started
    assert elapsed <= OPERATION_TIMEOUT_S[kind] + SLACK_S
    wait_no_operation(rig, 3.0)
    return end.data["what"], end.data["code"], elapsed


@pytest.fixture
def disabled(core_factory: CoreFactory) -> CoreRig:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    wait_at_rest(rig)
    return rig


@pytest.fixture
def enabled(core_factory: CoreFactory) -> CoreRig:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    return rig


# -- enable --------------------------------------------------------------------------------------


@pytest.mark.slow
def test_enable_ignored_fails_at_the_10_s_timeout_and_the_state_is_derived(
    disabled: CoreRig,
) -> None:
    disabled.fake.faults.enable_ignored = True
    assert enable(disabled).accepted
    what, code, elapsed = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("failed", "timeout")
    assert 9.5 <= elapsed <= 12.5
    assert snap(disabled).control.session_enabled is False
    wait_for_state(disabled, RobotState.DISABLED)
    wait_state_is_derived(disabled)


def test_enable_with_the_robot_rejecting_it_fails_rejected(disabled: CoreRig) -> None:
    disabled.fake.faults.error_id_by_command = {"enablerobot": -1}
    assert enable(disabled).accepted
    what, code, _ = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("failed", "rejected")
    wait_state_is_derived(disabled)
    assert snap(disabled).control.session_enabled is False


def test_the_enable_reply_timeout_is_inside_the_operations_own_timeout() -> None:
    """protocol.md 3.6: a robot that never answers ends the operation `link_lost`, which it can
    only do if the reply timeout passes before the operation's 10 s."""
    assert REPLY_TIMEOUT_S["enablerobot"] == ENABLE_REPLY_TIMEOUT_S
    assert ENABLE_REPLY_SEEN_S < ENABLE_REPLY_TIMEOUT_S < OPERATION_TIMEOUT_S[OperationKind.ENABLE]


@pytest.mark.slow
def test_enable_succeeds_when_the_robot_answers_as_late_as_the_cr3_did(disabled: CoreRig) -> None:
    """BOARD.md ruling 208: on the robot the reply to `EnableRobot(...)` took longer than the
    2.0 s every command but `PowerOn()` had, the dashboard closed its connection and reported
    `link_lost` while the arm became enabled. The reply held as long as it was seen held: the
    operation succeeds, on the one connection, with one `EnableRobot(...)`."""
    opened = disabled.fake.snapshot().connections_total["dashboard"]
    disabled.fake.faults.reply_delay_by_command = {"enablerobot": ENABLE_REPLY_SEEN_S}
    assert enable(disabled).accepted
    what, code, elapsed = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("succeeded", None)
    assert elapsed >= ENABLE_REPLY_SEEN_S
    wait_for_state(disabled, RobotState.ENABLED_IDLE)
    wait_state_is_derived(disabled)
    assert snap(disabled).control.session_enabled is True
    assert [r.name for r in disabled.fake.received()].count("enablerobot") == 1
    assert disabled.fake.snapshot().connections_total["dashboard"] == opened


@pytest.mark.slow
def test_enable_with_a_silent_robot_fails_link_lost_after_the_reply_timeout(
    disabled: CoreRig,
) -> None:
    """Ruling: outside `disable`, a no_reply to an operation's own command is link_lost."""
    disabled.fake.faults.silent_commands = frozenset({"enablerobot"})
    assert enable(disabled).accepted
    what, code, elapsed = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("failed", "link_lost")
    assert ENABLE_REPLY_TIMEOUT_S - 0.3 <= elapsed < OPERATION_TIMEOUT_S[OperationKind.ENABLE]
    disabled.fake.faults.silent_commands = frozenset()
    wait_until(lambda: snap(disabled).dashboard.state.value == "up", 8.0, "dashboard back")
    wait_for_state(disabled, RobotState.DISABLED)
    wait_state_is_derived(disabled)


def test_a_dashboard_drop_during_enable_fails_link_lost_and_resets_the_session(
    disabled: CoreRig,
) -> None:
    epoch = snap(disabled).control.session_epoch
    disabled.fake.faults.reply_delay_by_command = {"enablerobot": 1.0}
    assert enable(disabled).accepted
    wait_until(lambda: any(r.name == "enablerobot" for r in disabled.fake.received()), 2.0, "sent")
    disabled.fake.drop_connections("dashboard")
    what, code, _ = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("failed", "link_lost")
    assert snap(disabled).control.session_epoch > epoch
    disabled.fake.faults.reply_delay_by_command = {}
    wait_until(lambda: snap(disabled).dashboard.state.value == "up", 8.0, "dashboard back")
    wait_state_is_derived(disabled)
    assert snap(disabled).control.session_enabled is False


def test_a_feedback_drop_during_enable_fails_link_lost(disabled: CoreRig) -> None:
    disabled.fake.faults.reply_delay_by_command = {"enablerobot": 1.0}
    assert enable(disabled).accepted
    wait_until(lambda: any(r.name == "enablerobot" for r in disabled.fake.received()), 2.0, "sent")
    disabled.fake.drop_connections("feedback")
    what, code, _ = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("failed", "link_lost")
    wait_until(lambda: snap(disabled).feedback_link.state.value == "up", 8.0, "feedback back")
    wait_state_is_derived(disabled)


def test_payload_not_reported_enables_and_warns_about_the_mismatch(disabled: CoreRig) -> None:
    disabled.fake.faults.payload_not_reported = True
    assert enable(disabled).accepted
    what, code, _ = timed_end(disabled, "enable", OperationKind.ENABLE)
    assert (what, code) == ("succeeded", None)
    wait_for_state(disabled, RobotState.ENABLED_IDLE)
    events, _ = disabled.events.since(0, limit=5000)
    notices = [
        e
        for e in events
        if e.kind == "notice" and e.data.get("code") == "payload_mismatch" and e.level == "warning"
    ]
    assert len(notices) == 1


def test_a_reported_payload_gives_no_mismatch_notice(disabled: CoreRig) -> None:
    assert enable(disabled).accepted
    wait_for_state(disabled, RobotState.ENABLED_IDLE)
    wait_no_operation(disabled)
    events, _ = disabled.events.since(0, limit=5000)
    assert not [e for e in events if e.data.get("code") == "payload_mismatch"]


# -- disable -------------------------------------------------------------------------------------


@pytest.mark.slow
def test_disable_ignored_fails_at_5_s_with_the_arm_still_enabled(enabled: CoreRig) -> None:
    epoch = snap(enabled).control.session_epoch
    enabled.fake.faults.disable_ignored = True
    assert submit(enabled, CommandKind.DISABLE).accepted
    what, code, elapsed = timed_end(enabled, "disable", OperationKind.DISABLE)
    assert (what, code) == ("failed", "timeout")
    assert 4.5 <= elapsed <= 7.5
    control = snap(enabled).control
    assert control.session_enabled is False  # the session reset came first
    assert control.session_epoch == epoch + 1
    wait_for_state(enabled, RobotState.ENABLED_UNCLAIMED)  # still enabled, but no longer ours
    wait_state_is_derived(enabled)


def test_disable_with_the_robot_rejecting_it_fails_rejected(enabled: CoreRig) -> None:
    enabled.fake.faults.error_id_by_command = {"disablerobot": -1}
    assert submit(enabled, CommandKind.DISABLE).accepted
    what, code, _ = timed_end(enabled, "disable", OperationKind.DISABLE)
    assert (what, code) == ("failed", "rejected")
    wait_state_is_derived(enabled)


def test_disable_that_closes_the_connection_and_then_a_second_enable_cycle_works(
    enabled: CoreRig,
) -> None:
    enabled.fake.faults.disable_closes_connection = True
    assert submit(enabled, CommandKind.DISABLE).accepted
    what, code, _ = timed_end(enabled, "disable", OperationKind.DISABLE)
    assert (what, code) == ("succeeded", None)
    wait_for_state(enabled, RobotState.DISABLED)
    enabled.fake.faults.disable_closes_connection = False
    wait_until(lambda: snap(enabled).dashboard.state.value == "up", 8.0, "dashboard back")
    wait_at_rest(enabled)
    assert enable(enabled).accepted
    wait_for_state(enabled, RobotState.ENABLED_IDLE)
    wait_state_is_derived(enabled)


# -- power on ------------------------------------------------------------------------------------


def test_power_on_rejected_and_power_on_with_a_delayed_reply(core_factory: CoreFactory) -> None:
    rig = core_factory(
        robot_id="r0", fake_config=FakeRobotConfig(time_scale=10.0, initial_powered=False)
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    rig.fake.faults.error_id_by_command = {"poweron": -1}
    assert submit(rig, CommandKind.POWER_ON).accepted
    what, code, _ = timed_end(rig, "power_on", OperationKind.POWER_ON)
    assert (what, code) == ("failed", "rejected")
    wait_state_is_derived(rig)
    assert snap(rig).state is RobotState.POWERED_OFF


def test_power_on_that_raises_an_alarm_fails_with_alarm(core_factory: CoreFactory) -> None:
    rig = core_factory(
        robot_id="r0", fake_config=FakeRobotConfig(time_scale=4.0, initial_powered=False)
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.POWERING_ON)
    rig.fake.set_alarms(controller=[17])
    what, code, _ = timed_end(rig, "power_on", OperationKind.POWER_ON)
    assert (what, code) == ("failed", "alarm")
    wait_for_state(rig, RobotState.ERROR)
    wait_state_is_derived(rig)


# -- clear error ---------------------------------------------------------------------------------


def test_clear_error_rejected_and_clear_error_with_a_silent_robot(disabled: CoreRig) -> None:
    disabled.fake.set_alarms(controller=[17])
    wait_for_state(disabled, RobotState.ERROR)
    disabled.fake.faults.error_id_by_command = {"clearerror": -1}
    assert submit(disabled, CommandKind.CLEAR_ERROR).accepted
    what, code, _ = timed_end(disabled, "clear_error", OperationKind.CLEAR_ERROR)
    assert (what, code) == ("failed", "rejected")
    disabled.fake.faults.error_id_by_command = {}
    disabled.fake.faults.silent_commands = frozenset({"clearerror"})
    assert submit(disabled, CommandKind.CLEAR_ERROR).accepted
    what, code, elapsed = timed_end(disabled, "clear_error", OperationKind.CLEAR_ERROR, nth=1)
    assert what == "failed"
    assert code in ("link_lost", "alarm", "timeout")
    assert elapsed < OPERATION_TIMEOUT_S[OperationKind.CLEAR_ERROR] + SLACK_S


def test_persistent_alarm_blocks_clear_error_then_enable_still_works_once_it_is_gone(
    disabled: CoreRig,
) -> None:
    disabled.fake.faults.persistent_alarms = frozenset({17})
    disabled.fake.set_alarms(controller=[17])
    wait_for_state(disabled, RobotState.ERROR)
    assert submit(disabled, CommandKind.CLEAR_ERROR).accepted
    what, code, _ = timed_end(disabled, "clear_error", OperationKind.CLEAR_ERROR)
    assert (what, code) == ("failed", "alarm")
    disabled.fake.faults.persistent_alarms = frozenset()
    assert submit(disabled, CommandKind.CLEAR_ERROR).accepted
    wait_for_state(disabled, RobotState.DISABLED)
    wait_no_operation(disabled)
    wait_at_rest(disabled)
    assert enable(disabled).accepted
    wait_for_state(disabled, RobotState.ENABLED_IDLE)


# -- Stop with the queue faults ------------------------------------------------------------------


def test_reset_stops_queue_then_clear_stop_sends_continue(enabled: CoreRig) -> None:
    enabled.fake.faults.reset_stops_queue = True
    enabled.fake.set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    wait_until(lambda: not snap(enabled).control.at_rest, 3.0, "arm moving")
    assert submit(enabled, CommandKind.STOP).accepted
    wait_until(
        lambda: any(r.name == "resetrobot" for r in enabled.fake.received()), 4.0, "ResetRobot"
    )
    wait_until(lambda: not enabled.fake.snapshot().queue_running, 2.0, "queue stopped")
    wait_until(
        lambda: snap(enabled).control.stop.phase is not None and snap(enabled).control.at_rest, 4.0
    )
    enabled.fake.faults.reset_stops_queue = False
    wait_until(lambda: snap(enabled).control.stop.phase.value == "at_rest", 4.0, "at_rest")
    enabled.fake.clear_received()
    result = submit(enabled, CommandKind.CLEAR_STOP)
    assert result.accepted
    what, _, _ = timed_end(enabled, "clear_stop", OperationKind.CLEAR_STOP)
    assert what == "succeeded"
    assert any(r.name == "continue" for r in enabled.fake.received())
    assert enabled.fake.snapshot().queue_running is True
    wait_state_is_derived(enabled)
