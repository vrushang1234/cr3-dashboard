"""T4.6 criterion 11 and the registry's Stop: Phase 2 commands under the phase lock."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from backend.core.capabilities import Capability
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


def test_without_power_stop_latches_and_reports_sent_to_robot_false(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST, granted=MONITOR_ONLY, simulated=False)
    wait_for_state(rig, RobotState.DISABLED)
    rig.fake.clear_received()
    result = rig.core.submit(command(CommandKind.STOP, "r0", reason="test"))
    assert result.accepted is True
    assert result.data is not None
    assert result.data["sent_to_robot"] is False
    assert snap(rig).control.stop.latched is True or snap(rig).control.stop.cause == "operator"
    time.sleep(0.3)
    assert {r.name for r in rig.fake.received()} <= READ_ONLY
    # the dashboard client is the read-only one: nothing but queries reaches the fake robot
    assert rig.fake.snapshot().connections_total["motion"] == 0


def test_with_power_stop_reports_sent_to_robot_true(core_factory: CoreFactory) -> None:
    rig = core_factory(robot_id="r0", fake_config=FAST)
    wait_for_state(rig, RobotState.DISABLED)
    result = rig.core.submit(command(CommandKind.STOP, "r0", reason="test"))
    assert result.data is not None
    assert result.data["sent_to_robot"] is True


@pytest.mark.parametrize("level", [None, 0, 1])
def test_registry_with_a_phase_lock_at_each_level(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, level: int | None
) -> None:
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
            # with only phases 0 to 2 passed, the motion capabilities are implemented but locked
            for cap in (Capability.JOG, Capability.STEP):
                assert statuses[cap].implemented is True
                assert statuses[cap].reason == "phase_locked"
            motion = registry.submit(command(CommandKind.JOG_START, "r0"))
            assert (motion.accepted, motion.code) == (False, "phase_locked")
            assert statuses[Capability.GOTO].reason == "not_implemented"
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
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        for cap in (Capability.JOG, Capability.STEP):
            assert statuses[cap].unlocked is True
            assert statuses[cap].reason == "limits_not_configured"  # none configured in this rig
        result = registry.submit(command(CommandKind.JOG_START, "r0"))
        assert result.code != "phase_locked"
        assert registry.submit(command(CommandKind.PLAN_GOTO, "r0")).code != "phase_locked"
        assert statuses[Capability.GOTO].reason == "not_implemented"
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
