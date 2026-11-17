"""T4.6 criterion 9: each row of core.md 6.2 latches EXTERNAL_CONTROL; the E-stop does not."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest

from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
    enable,
    snap,
    submit,
    to_enabled,
    wait_for_state,
    wait_no_operation,
)
from tests.support import wait_until

ROWS: dict[str, tuple[str, Callable[[CoreRig], None], Callable[[CoreRig], None]]] = {
    "disabled_elsewhere": (
        "disabled_elsewhere",
        lambda r: r.fake.set_power(powered=True, enabled=False),
        lambda _r: None,
    ),
    "speed_ratio_changed": (
        "speed_ratio_changed",
        lambda r: r.fake.set_speed_ratio(80.0),
        lambda r: r.fake.set_speed_ratio(50.0),
    ),
    "drag_started": (
        "drag_started_during_session",
        lambda r: r.fake.faults.__setattr__(
            "feedback_field_overrides", {"drag_status": 1, "robot_mode": 6}
        ),
        lambda r: r.fake.faults.__setattr__("feedback_field_overrides", {}),
    ),
    "moved": (
        "moved_during_session",
        lambda r: r.fake.set_joint_speeds([4.0, 0.0, 0.0, 0.0, 0.0, 0.0]),
        lambda r: r.fake.set_joint_speeds([0.0] * 6),
    ),
}


@pytest.fixture
def rig(core_factory: CoreFactory) -> CoreRig:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    to_enabled(rig)
    return rig


@pytest.mark.parametrize("row", list(ROWS))
def test_each_row_latches_resets_the_session_and_survives_until_acknowledged(
    rig: CoreRig, row: str
) -> None:
    reason, cause, restore = ROWS[row]
    epoch = snap(rig).control.session_epoch
    cause(rig)
    wait_until(lambda: snap(rig).control.external_latched, 3.0, "external control latched")
    wait_for_state(rig, RobotState.EXTERNAL_CONTROL)
    control = snap(rig).control
    assert control.external_latched is True
    assert control.external_reason == reason
    assert control.session_enabled is False
    assert control.session_epoch == epoch + 1
    events, _ = rig.events.since(0, limit=5000)
    detected = [e for e in events if e.kind == "external" and e.data["what"] == "detected"]
    assert [e.data["reason"] for e in detected] == [reason]
    # it survives the cause going away
    restore(rig)
    time.sleep(0.5)
    assert snap(rig).control.external_latched is True
    assert snap(rig).state is RobotState.EXTERNAL_CONTROL
    # commands are refused until acknowledged
    refused = enable(rig, rest=False)
    assert refused.accepted is False
    ack = submit(rig, CommandKind.ACKNOWLEDGE_EXTERNAL)
    assert (ack.accepted, ack.code) == (True, None)
    wait_until(lambda: not snap(rig).control.external_latched, 3.0, "acknowledged")
    wait_no_operation(rig)
    state = snap(rig).state
    assert state is not RobotState.EXTERNAL_CONTROL
    assert snap(rig).control.session_enabled is False  # Enable is needed again
    assert [e for e in rig.events.since(0, limit=5000)[0] if e.data.get("what") == "acknowledged"]


def test_acknowledge_without_a_latch_is_refused_not_external(rig: CoreRig) -> None:
    result = submit(rig, CommandKind.ACKNOWLEDGE_EXTERNAL)
    assert (result.accepted, result.code) == (False, "not_external")


def test_after_acknowledging_the_arm_can_be_enabled_again(rig: CoreRig) -> None:
    rig.fake.set_power(powered=True, enabled=False)
    wait_for_state(rig, RobotState.EXTERNAL_CONTROL)
    assert submit(rig, CommandKind.ACKNOWLEDGE_EXTERNAL).accepted
    wait_for_state(rig, RobotState.DISABLED)
    assert enable(rig).accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    assert snap(rig).control.session_enabled is True
    assert snap(rig).control.external_latched is False


def test_pressing_the_fake_estop_does_not_latch_external_control(rig: CoreRig) -> None:
    rig.fake.press_estop()
    wait_for_state(rig, RobotState.ERROR)
    time.sleep(0.6)  # well past the 100 ms confirmation
    control = snap(rig).control
    assert control.external_latched is False
    assert control.session_enabled is False
    assert snap(rig).state is RobotState.ERROR
    events, _ = rig.events.since(0, limit=5000)
    assert not [e for e in events if e.kind == "external" and e.data["what"] == "detected"]


def test_the_cores_own_disable_and_enable_do_not_latch(rig: CoreRig) -> None:
    assert submit(rig, CommandKind.DISABLE).accepted
    wait_for_state(rig, RobotState.DISABLED)
    wait_no_operation(rig)
    assert enable(rig).accepted
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    time.sleep(0.5)
    assert snap(rig).control.external_latched is False


def test_nothing_is_detected_while_the_session_is_not_enabled(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.set_power(powered=True, enabled=True)
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    rig.fake.set_speed_ratio(90.0)
    rig.fake.set_power(powered=True, enabled=False)
    time.sleep(0.6)
    assert snap(rig).control.external_latched is False
