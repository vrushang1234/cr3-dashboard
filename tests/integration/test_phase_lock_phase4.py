"""The phase lock and the Phase 4 capabilities on a robot that is NOT simulated (M6 section 13.2:
8.1 criterion 8, 8.2 criterion 10, 8.3 criterion 10, at "Phase 3 passed" 2 and 3).

The fake robot on localhost is passed to the registry as a real robot (`simulated` empty), with
joint limits and the DH gripper configured, so that nothing but the phase lock keeps `points`,
`goto`, `drag` and `gripper` from being available. At every level below "Phase 3 passed" (no
file, 0, 1, 2) each command of the four is refused `phase_locked`, no end-effector thread runs,
no confirmation file is written, nothing but the read-only polls reaches the fake robot, and a
Stop with the fake arm in drag mode (started elsewhere) sends no `StopDrag()` (core.md 3.1),
while at "Phase 3 passed" the same Stop does send it. At "Phase 3 passed" all four are unlocked: the
manager's thread runs and Connect gripper reaches the fake robot.

Specifications: `session.md` 8 (the phase lock), `core.md` 3.1 and 7.3, `gripper.md` 1 and 3,
M6 sections 1 ("What M6 must never do") and 8; BOARD.md ruling 117(a).

Proven by breaking the product: `Capability.GRIPPER: 3` in `CAPABILITY_PHASE`
(`backend/core/capabilities.py`) made the test of level 2 fail (the manager's thread ran and
`gripper_connect` was not refused `phase_locked`). The core keeps `StopDrag()` from a Stop without
the `drag` grant in two places: the Stop's input (`drag_ours=... or (self._drag and drag_on)`)
and the client's allow-list (`_control_commands`). Either change alone left the tests passing
(the allow-list refused the queued `StopDrag()`, or the core never queued it); both together
made the tests of levels 1 and 2 fail (`StopDrag()` reached the fake robot).

Cost (measured): about 6 s of test time in the parallel pass (5 tests).
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from backend.core.capabilities import Capability
from backend.core.drivers import Command
from backend.core.registry import DeviceRegistry
from backend.core.state_machine import CommandKind, RobotState
from backend.session.phase_lock import grant_for
from backend.sim import FakeRobot
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.gripperutil import FAKE, MODBUS, ee_threads
from tests.motionutil import WIDE_LIMITS
from tests.support import wait_until

READ_ONLY = frozenset({"robotmode", "geterrorid"})
PHASE_4 = (Capability.POINTS, Capability.GOTO, Capability.DRAG, Capability.GRIPPER)
A_POINT = {
    "joints_deg": [106.0, 2.9, 68.3, 16.7, -96.5, 78.7],
    "pose": [209.0, -305.0, 376.0, -173.0, 0.8, 117.3],
    "user_index": 0,
    "tool_index": 0,
    "user_frame": [0.0] * 6,
    "tool_frame": [0.0] * 6,
}
# Each command of the four capabilities, well formed.
PHASE_4_COMMANDS: tuple[tuple[CommandKind, dict[str, Any]], ...] = (
    (CommandKind.SAVE_POINT, {}),
    (
        CommandKind.PLAN_GOTO,
        {
            "plan_id": "p-joint",
            "path": "joint",
            "point_id": "point-1",
            "point_revision": 1,
            "point": A_POINT,
            "client_id": "tab-a",
        },
    ),
    (
        CommandKind.PLAN_GOTO,
        {
            "plan_id": "p-linear",
            "path": "linear",
            "point_id": "point-1",
            "point_revision": 1,
            "point": A_POINT,
            "client_id": "tab-a",
        },
    ),
    (CommandKind.DRAG_START, {"confirmation_ok": True}),
    (CommandKind.DRAG_STOP, {}),
    (CommandKind.GRIPPER_CONNECT, {}),
    (CommandKind.GRIPPER_HOME, {"confirmation_ok": True}),
    (CommandKind.GRIPPER_MOVE, {"opening_permille": 500, "force_percent": None}),
    (CommandKind.GRIPPER_SET_FORCE, {"force_percent": 50}),
)


def _registry(tmp_path: Path, fake: FakeRobot, level: int | None) -> DeviceRegistry:
    entry = robot_entry(
        "r0",
        "127.0.0.1",
        address={
            "dashboard_port": fake.dashboard_port,
            "motion_port": fake.motion_port,
            "feedback_port": fake.feedback_port,
        },
        alarm_refresh_s=0.5,
        joint_limits_deg=[list(pair) for pair in WIDE_LIMITS],
        end_effector={"driver": "dh_ag145"},
    )
    config = make_config(tmp_path / "cfg", config_document(robots=[entry]))
    return DeviceRegistry(
        config,
        grants={"r0": grant_for(level, simulated=False)},
        simulated=frozenset(),
        data_dir=tmp_path / "data",
    )


def _submit(registry: DeviceRegistry, kind: CommandKind, **params: Any) -> Any:
    return registry.submit(Command("r0", kind, params, "operator", "tab-a"))


def _end_effector_files(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "data" / "state" / "end-effector"
    return sorted(folder.rglob("*")) if folder.exists() else []


def _stop_in_drag_mode_from_elsewhere(registry: DeviceRegistry, fake: FakeRobot) -> list[str]:
    """The fake arm put in drag mode from outside, then Stop: the names of what reached the
    fake robot after the Stop (apart from the read-only polls), once the sequence had time."""
    fake.set_power(powered=True, enabled=True)
    fake.set_dragging(True)
    wait_until(lambda: registry.snapshot("r0").state is RobotState.EXTERNAL_CONTROL, 5.0)
    t0 = time.perf_counter_ns()
    result = _submit(registry, CommandKind.STOP, reason="test")
    assert result.accepted, result
    time.sleep(0.6)
    names = [r.name for r in fake.received() if r.time_ns > t0 and r.name not in READ_ONLY]
    fake.set_dragging(False)
    return names


@pytest.mark.parametrize("level", [None, 0, 1, 2], ids=["no-file", "0", "1", "2"])
def test_below_phase_3_passed_points_goto_drag_and_gripper_are_locked(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, level: int | None
) -> None:
    """At every level below "Phase 3 passed": each command of `points`, `goto`, `drag` and
    `gripper` is refused `phase_locked`; the four report `phase_locked`; no `cr3-ee-` thread
    runs; no plan is made; no confirmation file; nothing but the read-only polls reaches the fake
    robot (no Modbus command, no drag command, no kinematics query, no motion connection); and
    with `power` granted, a Stop with the arm in drag mode started elsewhere sends no
    `StopDrag()` (core.md 3.1)."""
    fake = fake_robot_factory(FAKE)
    registry = _registry(tmp_path, fake, level)
    try:
        registry.start()
        if level is None:
            time.sleep(0.4)
            assert fake.snapshot().connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
            assert registry.snapshot("r0").reason == "phase_locked"
        else:
            wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
            wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        assert ee_threads("r0") == [], "the end-effector thread runs without the grant"
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        for cap in PHASE_4:
            assert statuses[cap].implemented is True, cap
            assert statuses[cap].unlocked is False, cap
            assert statuses[cap].reason == "phase_locked", cap
        fake.clear_received()
        for kind, params in PHASE_4_COMMANDS:
            result = _submit(registry, kind, **params)
            assert (result.accepted, result.code) == (False, "phase_locked"), kind
        assert registry.unit("r0").plan("p-joint") is None
        assert registry.unit("r0").plan("p-linear") is None
        time.sleep(0.6)  # more than one poll period of the gripper, were it polled
        names = {r.name for r in fake.received()}
        assert names <= READ_ONLY, names
        assert fake.snapshot().connections_total["motion"] == 0
        assert fake.snapshot().modbus_masters == (False,) * 5
        if level is not None and Capability.POWER in grant_for(level, simulated=False):
            sent = _stop_in_drag_mode_from_elsewhere(registry, fake)
            assert "stopdrag" not in sent, sent
            assert not set(sent) & MODBUS, sent
        assert ee_threads("r0") == []
        assert _end_effector_files(tmp_path) == []
    finally:
        registry.stop()


def test_at_phase_3_passed_points_goto_drag_and_gripper_are_unlocked(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    """At "Phase 3 passed" the four are unlocked (not `phase_locked`), the manager's thread runs,
    `save_point` is accepted, `plan_goto` is not refused by the lock, Connect gripper reaches the
    fake robot (its `ModbusCreate`), and a Stop with the arm in drag mode started elsewhere sends
    `StopDrag()`: the drag commands are on the allow-list now."""
    fake = fake_robot_factory(FAKE)
    registry = _registry(tmp_path, fake, 3)
    try:
        registry.start()
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 5.0)
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        statuses = {s.capability: s for s in registry.unit("r0").capability_statuses()}
        for cap in PHASE_4:
            assert statuses[cap].unlocked is True, cap
            assert statuses[cap].reason != "phase_locked", cap
        assert ee_threads("r0") == ["cr3-ee-r0"]
        saved = _submit(registry, CommandKind.SAVE_POINT)
        assert saved.accepted, saved.code
        planned = _submit(registry, CommandKind.PLAN_GOTO, **PHASE_4_COMMANDS[1][1])
        assert planned.code not in ("phase_locked", "not_implemented"), planned.code
        t0 = time.perf_counter_ns()
        connect = _submit(registry, CommandKind.GRIPPER_CONNECT)
        assert connect.accepted, connect.code
        wait_until(lambda: registry.snapshot("r0").end_effector.comms == "ok", 5.0)
        modbus = [r.text for r in fake.received() if r.name in MODBUS and r.time_ns > t0]
        assert modbus[0] == "ModbusCreate(127.0.0.1,60000,1,1)", modbus
        sent = _stop_in_drag_mode_from_elsewhere(registry, fake)
        assert "stopdrag" in sent, sent
    finally:
        registry.stop()
