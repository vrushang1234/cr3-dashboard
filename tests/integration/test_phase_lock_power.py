"""T4.6 criterion 11 and the registry's Stop: Phase 2 commands under the phase lock."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.core.capabilities import Capability
from backend.core.registry import DeviceRegistry
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from backend.sim import FakeRobot
from tests.conftest import CoreFactory, FakeRobotFactory
from tests.phase2 import (
    FAST,
    command,
    make_registry,
    snap,
    submit,
    wait_for_state,
)
from tests.support import wait_until

READ_ONLY = {"robotmode", "geterrorid"}
PHASE_2 = (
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
MONITOR_ONLY = frozenset({Capability.MONITOR, Capability.RECORD})


def test_the_grants_of_the_levels() -> None:
    assert grant_for(None, simulated=False) == frozenset()
    assert grant_for(0, simulated=False) == MONITOR_ONLY
    assert grant_for(1, simulated=False) == MONITOR_ONLY | {Capability.POWER}
    assert Capability.POWER in grant_for(2, simulated=False)
    assert Capability.JOG not in grant_for(1, simulated=False)


def test_without_power_every_phase_2_command_is_phase_locked_and_nothing_is_sent(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=FAST,
        granted=MONITOR_ONLY,
        simulated=False,
    )
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    for kind in PHASE_2:
        result = submit(rig, kind, confirmation_ok=True, fraction=0.5)
        assert (result.accepted, result.code) == (False, "phase_locked"), kind
    time.sleep(0.3)
    assert {r.name for r in rig.fake.received()} <= READ_ONLY


def test_without_power_stop_is_accepted_never_latches_and_reports_sent_to_robot_false(
    core_factory: CoreFactory,
) -> None:
    """BOARD.md ruling 167(a), `core.md` 3.1, 7.3 and 7.4 (this test said the opposite before the
    ruling: "latches"): without `power` a `stop` is accepted and has no effect. The result says
    `latched: false` and `sent_to_robot: false`; the latch is never set, no Stop phase is
    entered, no `stop` event is published, the state stays `DISABLED`, and nothing but the
    read-only queries reaches the robot. The API's and the other scenes' tests are in
    `tests/faults/test_stop_without_power.py`."""
    rig = core_factory(robot_id="r0", fake_config=FAST, granted=MONITOR_ONLY, simulated=False)
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    after_ns = time.perf_counter_ns()
    result = rig.core.submit(command(CommandKind.STOP, "r0", reason="test"))
    assert result.accepted is True
    assert result.code is None
    assert result.data is not None
    assert result.data["sent_to_robot"] is False
    assert result.data["latched"] is False
    deadline = time.perf_counter() + 0.5
    while time.perf_counter() < deadline:
        stop = snap(rig).control.stop
        assert stop.latched is False, stop
        assert stop.phase is None, stop
        assert snap(rig).state is RobotState.DISABLED
        time.sleep(0.01)
    events, _ = rig.events.since(0, limit=10000)
    assert [e for e in events if e.kind == "stop" and e.t_ns >= after_ns] == []
    assert {r.name for r in rig.fake.received()} <= READ_ONLY
    # the dashboard client is the read-only one: nothing but queries reaches the fake robot
    assert rig.fake.snapshot().connections_total["motion"] == 0


def test_with_power_stop_reports_sent_to_robot_true(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    result = rig.core.submit(command(CommandKind.STOP, "r0", reason="test"))
    assert result.data is not None
    assert result.data["sent_to_robot"] is True


# The Phase 4 commands of T6.8 (M6 section 8.1). None may reach the robot while its capability is
# locked: no kinematics query, no ServoJ, no plan made.
KINEMATICS = {"positivesolution", "inversesolution"}
A_POINT = {
    "joints_deg": [106.0, 2.9, 68.3, 16.7, -96.5, 78.7],
    "pose": [209.0, -305.0, 376.0, -173.0, 0.8, 117.3],
    "user_index": 0,
    "tool_index": 0,
    "user_frame": [0.0] * 6,
    "tool_frame": [0.0] * 6,
}


def _phase_4_refused(registry: DeviceRegistry, fake: FakeRobot) -> None:
    """`plan_goto` (both paths) and `save_point` are refused `phase_locked`; nothing reaches the
    fake robot but the read-only queries; no plan is made."""
    fake.clear_received()
    for path in ("joint", "linear"):
        planned = registry.submit(
            command(
                CommandKind.PLAN_GOTO,
                "r0",
                plan_id=f"p-{path}",
                path=path,
                point_id="point-1",
                point_revision=1,
                point=dict(A_POINT),
            )
        )
        assert (planned.accepted, planned.code) == (False, "phase_locked"), path
        assert registry.unit("r0").plan(f"p-{path}") is None
    saved = registry.submit(command(CommandKind.SAVE_POINT, "r0"))
    assert (saved.accepted, saved.code, saved.data) == (False, "phase_locked", None)
    time.sleep(0.3)
    names = {r.name for r in fake.received()}
    assert not names & KINEMATICS
    assert names <= READ_ONLY, names
    assert fake.snapshot().connections_total["motion"] == 0
    assert fake.snapshot().servoj_total == 0


@pytest.mark.parametrize("level", [None, 0, 1, 2])
def test_registry_with_a_phase_lock_at_each_level(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, level: int | None
) -> None:
    """Every level below Phase 3 passed keeps `goto` and `points` locked on a real robot.

    Proven by breaking the product: with `Capability.GOTO: 3` in `CAPABILITY_PHASE`
    (`backend/core/capabilities.py`), this test fails at level 2, as does the next one."""
    fake = fake_robot_factory(FAST)
    grants = {"r0": grant_for(level, simulated=False)}
    registry = make_registry(tmp_path, [fake], grants=grants, simulated=frozenset())
    try:
        registry.start()
        if level is None:
            time.sleep(0.4)
            assert fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
            assert registry.snapshot("r0").reason == "phase_locked"
            return
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        # Phase 4's go-to and points are implemented, and locked at every level below 3
        for cap in (Capability.GOTO, Capability.POINTS):
            assert statuses[cap].implemented is True
            assert statuses[cap].unlocked is False
            assert statuses[cap].reason == "phase_locked"
        _phase_4_refused(registry, fake)
        if level == 2:
            return  # what level 2 unlocks: the next test
        result = registry.submit(command(CommandKind.POWER_ON, "r0"))
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        if level == 0:
            assert (result.accepted, result.code) == (False, "phase_locked")
            assert statuses[Capability.POWER].reason == "phase_locked"
            assert statuses[Capability.POWER].implemented is True
            assert statuses[Capability.MONITOR].available is True
        else:
            assert result.code != "phase_locked"
            assert statuses[Capability.POWER].available is True
            # with only phases 0 and 1 passed, the motion capabilities are implemented but locked
            for cap in (Capability.JOG, Capability.STEP):
                assert statuses[cap].implemented is True
                assert statuses[cap].reason == "phase_locked"
            motion = registry.submit(command(CommandKind.JOG_START, "r0"))
            assert (motion.accepted, motion.code) == (False, "phase_locked")
        assert fake.snapshot().connections_total["motion"] == 0
    finally:
        registry.stop()


def test_with_phases_0_to_2_passed_the_motion_capabilities_are_unlocked_not_phase_locked(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fake = fake_robot_factory(FAST)
    grants = {"r0": grant_for(2, simulated=False)}
    registry = make_registry(tmp_path, [fake], grants=grants, simulated=frozenset())
    try:
        registry.start()
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        for cap in (Capability.JOG, Capability.STEP):
            assert statuses[cap].unlocked is True
            assert statuses[cap].reason == "limits_not_configured"  # none configured in this rig
        result = registry.submit(command(CommandKind.JOG_START, "r0"))
        assert result.code != "phase_locked"
        # Phase 4's go-to and points stay locked until Phase 3 has passed on this robot
        for cap in (Capability.GOTO, Capability.POINTS):
            assert statuses[cap].implemented is True
            assert statuses[cap].unlocked is False
            assert statuses[cap].reason == "phase_locked"
        _phase_4_refused(registry, fake)
    finally:
        registry.stop()


def test_with_phase_3_passed_goto_and_points_are_unlocked(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fake = fake_robot_factory(FAST)
    grants = {"r0": grant_for(3, simulated=False)}
    registry = make_registry(tmp_path, [fake], grants=grants, simulated=frozenset())
    try:
        registry.start()
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        for cap in (Capability.GOTO, Capability.POINTS):
            assert statuses[cap].unlocked is True
            assert statuses[cap].reason != "phase_locked"
        saved = registry.submit(command(CommandKind.SAVE_POINT, "r0"))
        assert saved.accepted, saved.code  # allowed while disabled (core.md 7.3)
        planned = registry.submit(command(CommandKind.PLAN_GOTO, "r0", plan_id="p"))
        assert planned.code not in ("phase_locked", "not_implemented"), planned.code
    finally:
        registry.stop()


def test_stop_all_latches_every_robot_when_one_of_two_is_disconnected(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fakes: list[FakeRobot] = [fake_robot_factory(FAST), fake_robot_factory(FAST)]
    registry = make_registry(tmp_path, fakes)
    try:
        registry.start()
        for robot_id in ("r0", "r1"):
            wait_until(
                lambda rid=robot_id: registry.snapshot(rid).state is RobotState.DISABLED, 5.0
            )
        fakes[1].set_listening("dashboard", False)
        fakes[1].set_listening("feedback", False)
        fakes[1].drop_connections("dashboard")
        fakes[1].drop_connections("feedback")
        wait_until(lambda: registry.snapshot("r1").state is RobotState.DISCONNECTED, 5.0)
        results = registry.stop_all(client_id="client-1", reason="test")
        assert {r.robot_id for r in results} == {"r0", "r1"}
        assert {r.robot_id: r.sent_to_robot for r in results} == {"r0": True, "r1": False}
        for robot_id in ("r0", "r1"):
            assert registry.snapshot(robot_id).control.stop.latched is True
    finally:
        registry.stop()


def test_any_session_enabled_follows_the_enabled_arms(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    fakes = [fake_robot_factory(FAST)]
    registry = make_registry(tmp_path, fakes)
    try:
        registry.start()
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
        assert registry.any_session_enabled() is False
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        assert registry.submit(command(CommandKind.ENABLE, "r0", confirmation_ok=True)).accepted
        wait_until(registry.any_session_enabled, 5.0, "session enabled")
        assert registry.submit(command(CommandKind.DISABLE, "r0")).accepted
        wait_until(lambda: not registry.any_session_enabled(), 5.0, "session disabled")
    finally:
        registry.stop()
