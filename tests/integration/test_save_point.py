"""M6 section 8.1 criterion 6 (T6.8) through the core: `save_point`.

The capture equals the fake robot's joints, pose, frame indexes and frames at that moment, exactly
(numbers are stored as the controller reported them, M6 section 4); it is allowed in every state
its row of `core.md` 7.3 allows (`DISABLED`, `ENABLED_UNCLAIMED`, `ENABLED_IDLE`, `STOP_LATCHED`,
`POWERED_OFF`, `ERROR`, `EXTERNAL_CONTROL`, `PAUSED`; drag mode arrives with T6.9) and refused
`state_refused` in the others this fake robot can show (`DISCONNECTED`, `POWERING_ON`,
`STREAMING`); guard G9 refuses `not_at_rest` and `feedback_not_fresh`. The core writes nothing:
no points file, no `point` event, no robot-changing command (`core.md` 7.4: the caller writes the
file).

Cost (measured): about 9 s of one worker; nothing here is timed.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import pytest

from backend.core.state_machine import CommandKind, RobotState
from backend.sim.kinematics import Pose
from tests.conftest import CoreFactory, CoreRig
from tests.gotoutil import CAPTURE_FIELDS, save_point, wait_view_at
from tests.motionutil import (
    Heartbeats,
    jog_command,
    motion_rig,
    new_id,
    release,
    wait_motion_over,
)
from tests.phase2 import snap, submit, to_enabled, wait_for_state
from tests.support import wait_until

QUERIES = frozenset({"robotmode", "geterrorid", "getangle", "getpose"})
USER_1 = Pose(120.0, -40.0, 15.0, 0.0, 0.0, 30.0)
TOOL_2 = Pose(5.0, -3.0, 95.0, 10.0, 0.0, -20.0)


def assert_capture_is_the_fake(rig: CoreRig, data: Any) -> None:
    """The capture equals what the fake robot reports, number for number."""
    assert data is not None
    assert tuple(data) == CAPTURE_FIELDS
    fake = rig.fake.snapshot()
    assert tuple(data["joints_deg"]) == tuple(fake.joints_deg)
    assert tuple(data["pose"]) == tuple(fake.tool_pose)
    assert (data["user_index"], data["tool_index"]) == (fake.user_index, fake.tool_index)
    packet = snap(rig).feedback.packet
    assert tuple(data["user_frame"]) == tuple(packet.user_frame)
    assert tuple(data["tool_frame"]) == tuple(packet.tool_frame)


def assert_nothing_written(rig: CoreRig) -> None:
    assert not list(rig.data_dir.rglob("points*.json*")) if rig.data_dir.exists() else True
    events, _ = rig.events.since(0, limit=5000)
    assert not [e for e in events if e.kind == "point"], "the core published a point event"
    names = {r.name for r in rig.fake.received() if r.port == "dashboard"}
    assert names <= QUERIES, f"a command other than a query reached the robot: {names}"


def test_the_capture_is_the_fake_robots_position_and_frames_exactly(
    core_factory: CoreFactory,
) -> None:
    rig = motion_rig(core_factory, enable=False)
    rig.fake.define_frame("user", 1, USER_1)
    rig.fake.define_frame("tool", 2, TOOL_2)
    rig.fake.select_frames(user_index=1, tool_index=2)
    q = (96.5, 12.25, 55.125, 20.0, -80.75, 60.5)
    rig.fake.set_joints(q)
    wait_view_at(rig, q)
    wait_until(lambda: snap(rig).feedback.packet.tool_index == 2, 2.0, "tool 2 reported")
    rig.fake.clear_received()
    result = save_point(rig)
    assert result.accepted, result.code
    assert result.state is RobotState.DISABLED
    assert_capture_is_the_fake(rig, result.data)
    assert tuple(result.data["joints_deg"]) == q
    assert (result.data["user_index"], result.data["tool_index"]) == (1, 2)
    assert tuple(result.data["user_frame"]) == USER_1.as_tuple()
    assert tuple(result.data["tool_frame"]) == TOOL_2.as_tuple()
    # the pose is the controller's, in the active user frame with the active tool
    time.sleep(0.2)
    assert_nothing_written(rig)
    assert snap(rig).state is RobotState.DISABLED  # unchanged (core.md 7.4)


# -- the states of the table row ----------------------------------------------------------------


def _disabled(core_factory: CoreFactory) -> CoreRig:
    rig = motion_rig(core_factory, enable=False)
    wait_for_state(rig, RobotState.DISABLED)
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")  # fresh feedback seen
    return rig


def _unclaimed(core_factory: CoreFactory) -> CoreRig:
    rig = motion_rig(core_factory, enable=False, fake_overrides={"initial_enabled": True})
    wait_for_state(rig, RobotState.ENABLED_UNCLAIMED)
    return rig


def _idle(core_factory: CoreFactory) -> CoreRig:
    return motion_rig(core_factory)


def _latched(core_factory: CoreFactory) -> CoreRig:
    rig = motion_rig(core_factory)
    assert submit(rig, CommandKind.STOP, reason="test").accepted
    wait_for_state(rig, RobotState.STOP_LATCHED)
    return rig


def _powered_off(core_factory: CoreFactory) -> CoreRig:
    rig = motion_rig(core_factory, enable=False, fake_overrides={"initial_powered": False})
    wait_for_state(rig, RobotState.POWERED_OFF)
    return rig


def _error(core_factory: CoreFactory) -> CoreRig:
    rig = _disabled(core_factory)
    rig.fake.set_alarms(controller=[22])
    wait_for_state(rig, RobotState.ERROR)
    return rig


def _external(core_factory: CoreFactory) -> CoreRig:
    rig = motion_rig(core_factory)
    rig.fake.set_speed_ratio(30.0)  # changed from elsewhere during our session
    wait_for_state(rig, RobotState.EXTERNAL_CONTROL)
    return rig


def _paused(core_factory: CoreFactory) -> CoreRig:
    rig = _unclaimed(core_factory)
    rig.fake.set_queue(running=True, paused=True)
    wait_for_state(rig, RobotState.PAUSED)
    return rig


ALLOWED: dict[str, Callable[[CoreFactory], CoreRig]] = {
    "disabled": _disabled,
    "enabled_unclaimed": _unclaimed,
    "enabled_idle": _idle,
    "stop_latched": _latched,
    "powered_off": _powered_off,
    "error": _error,
    "external_control": _external,
    "paused": _paused,
}


@pytest.mark.parametrize("state", sorted(ALLOWED))
def test_save_point_is_allowed_in_every_state_of_its_row(
    core_factory: CoreFactory, state: str
) -> None:
    rig = ALLOWED[state](core_factory)
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    rig.fake.clear_received()
    result = save_point(rig)
    assert result.accepted, (state, result.code)
    assert result.state.value == state
    assert_capture_is_the_fake(rig, result.data)
    time.sleep(0.15)
    assert_nothing_written(rig)
    assert snap(rig).state.value == state


def test_save_point_is_refused_while_the_arm_streams(core_factory: CoreFactory) -> None:
    rig = motion_rig(core_factory)
    motion_id = new_id()
    assert jog_command(rig, 1, 1, motion_id).accepted
    beats = Heartbeats(rig, motion_id).start()
    try:
        wait_for_state(rig, RobotState.STREAMING)
        result = save_point(rig)
        assert (result.accepted, result.code) == (False, "state_refused")
        assert result.data is None
    finally:
        release(rig, motion_id)
        beats.stop()
    wait_motion_over(rig, motion_id)


def test_save_point_is_refused_while_powering_on(core_factory: CoreFactory) -> None:
    rig = motion_rig(
        core_factory,
        enable=False,
        fake_overrides={"time_scale": 4.0, "initial_powered": False},
    )
    wait_for_state(rig, RobotState.POWERED_OFF)
    assert submit(rig, CommandKind.POWER_ON).accepted
    wait_for_state(rig, RobotState.POWERING_ON)
    result = save_point(rig)
    assert (result.accepted, result.code) == (False, "state_refused")


def test_save_point_is_refused_with_the_robot_disconnected(core_factory: CoreFactory) -> None:
    rig = _disabled(core_factory)
    rig.fake.set_listening("dashboard", False)
    rig.fake.drop_connections("dashboard")
    wait_for_state(rig, RobotState.DISCONNECTED)
    result = save_point(rig)
    assert (result.accepted, result.code) == (False, "state_refused")


def test_save_point_is_refused_not_at_rest_while_the_arm_moves(core_factory: CoreFactory) -> None:
    rig = _disabled(core_factory)
    rig.fake.set_joint_speeds((2.0, 0.0, 0.0, 0.0, 0.0, 0.0))  # moved by something else
    try:
        wait_until(lambda: not snap(rig).control.at_rest, 3.0, "not at rest")
        result = save_point(rig)
        assert (result.accepted, result.code) == (False, "not_at_rest")
        assert result.data is None
    finally:
        rig.fake.set_joint_speeds((0.0,) * 6)


def test_save_point_is_refused_on_stale_feedback(core_factory: CoreFactory) -> None:
    rig = _disabled(core_factory)
    rig.fake.faults.feedback_timestamp_frozen = True  # packets arrive, the clock in them stops
    try:
        wait_until(lambda: save_point(rig).code == "feedback_not_fresh", 3.0, "feedback_not_fresh")
        assert snap(rig).state is RobotState.DISABLED
    finally:
        rig.fake.faults.feedback_timestamp_frozen = False
    wait_until(lambda: save_point(rig).accepted, 3.0, "accepted once fresh again")


def test_save_point_returns_a_new_capture_each_time(core_factory: CoreFactory) -> None:
    """A re-teach: the second capture is the arm's new position (the caller stores it as the
    point's next revision)."""
    rig = _disabled(core_factory)
    first = save_point(rig)
    q = tuple(v + 1.5 for v in rig.fake.snapshot().joints_deg)
    rig.fake.set_joints(q)
    wait_view_at(rig, q)
    second = save_point(rig)
    assert first.accepted
    assert second.accepted
    assert tuple(second.data["joints_deg"]) == q
    assert first.data["joints_deg"] != second.data["joints_deg"]
    assert_capture_is_the_fake(rig, second.data)


def test_save_point_needs_no_joint_limits(core_factory: CoreFactory) -> None:
    """`points` is not a motion capability: a robot without joint limits saves points, disabled
    and enabled."""
    rig = motion_rig(core_factory, limits=None, enable=False)
    wait_for_state(rig, RobotState.DISABLED)
    wait_until(lambda: snap(rig).control.at_rest, 3.0, "at rest")
    result = save_point(rig)
    assert result.accepted, result.code
    assert_capture_is_the_fake(rig, result.data)
    to_enabled(rig)
    again = save_point(rig)
    assert again.accepted, again.code
    assert_capture_is_the_fake(rig, again.data)
