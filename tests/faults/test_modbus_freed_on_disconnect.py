"""BOARD.md ruling 129(j), the product's half: Connect gripper against a controller that frees a
dashboard connection's Modbus masters when that connection closes (the fake robot's fault
`modbus_masters_freed_on_disconnect`, the behaviour ruling 117(e) left open), and against one that
answers `ModbusClose` of a free index with -1 (what the vendor's guide leaves unwritten).

`gripper.md` 3: when the dashboard link is lost the view is `not_connected`, reason `link_lost`,
the index is remembered as stale, and nothing is sent after the reconnect; Connect gripper's step 1
closes every stale index ("on failure: ignored"), step 2 creates a master, steps 4 and 5 read.
With the fault the stale index no longer exists when step 1 closes it.

Through the real core on the fake robot (`tests/gripperutil.py`), judged by the fake robot's own
record and its five slots.

Cost (measured): about 22 s on `-n 2` (the twenty reconnect rounds take most of it).
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.state_machine import RobotState
from tests.conftest import FakeRobotFactory
from tests.gripperutil import GripperRig, GripperRigs, close_index, stays

CREATE = "ModbusCreate(127.0.0.1,60000,1,1)"
ROUNDS = 20


@pytest.fixture
def rigs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[GripperRigs]:
    made = GripperRigs(tmp_path, fake_robot_factory)
    yield made
    made.close()
    forbidden = made.forbidden_writes()
    assert all(count == 0 for count in forbidden.values()), forbidden


def connected_rig(rigs: GripperRigs, *, close_answers_minus_one: bool) -> GripperRig:
    rig = rigs.make()
    rig.fake.faults.modbus_masters_freed_on_disconnect = True
    if close_answers_minus_one:
        rig.fake.faults.error_id_by_command = {"modbusclose": -1}
    rig.connect()
    assert rig.masters() == 1, rig.fake.snapshot().modbus_masters
    return rig


def reconnect_and_check_not_connected(rig: GripperRig) -> int:
    """Drop the dashboard link; the master goes with it (the fault); the core reconnects and the
    gripper is `not_connected`, `link_lost`, with nothing sent after the reconnect."""
    t0 = rig.reconnect_dashboard()
    rig.wait_state(RobotState.DISABLED)
    rig.wait_ee(lambda v: v.comms == "not_connected", 5.0, "not_connected after the reconnect")
    view = rig.ee()
    assert (view.comms, view.reason, view.connecting) == ("not_connected", "link_lost", False)
    assert rig.masters() == 0, rig.fake.snapshot().modbus_masters  # freed with its connection
    stays(lambda: rig.modbus(t0) == [], 0.3, "a Modbus command after the reconnect")
    return t0


@pytest.mark.parametrize(
    "close_answers_minus_one", [False, True], ids=["close-of-free-is-0", "close-of-free-is-1"]
)
def test_after_a_reconnect_connect_gripper_succeeds_although_its_stale_index_is_gone(
    rigs: GripperRigs, close_answers_minus_one: bool
) -> None:
    """The stale index is closed first (step 1) although it is free; its answer (0 from the fake
    as `fake-robot.md` 9.2 says, or -1) is ignored; a new master is created and read; exactly one
    master is held afterwards."""
    rig = connected_rig(rigs, close_answers_minus_one=close_answers_minus_one)
    stale = 0
    reconnect_and_check_not_connected(rig)
    t1 = time.perf_counter_ns()
    rig.connect()
    texts = rig.modbus_texts(t1)
    assert texts[:2] == [f"ModbusClose({stale})", CREATE], texts
    assert texts[2].startswith("GetHoldRegs("), texts
    view = rig.ee()
    assert (view.comms, view.reason) == ("ok", None), view
    assert rig.masters() == 1, rig.fake.snapshot().modbus_masters
    assert not [t for t in texts if t.startswith("SetHoldRegs(")], texts


def test_twenty_reconnect_rounds_leak_no_master(rigs: GripperRigs) -> None:
    """Each round: the link dropped (the fault frees the master), Connect gripper again. After
    every round exactly one master is held, never a sixth create refused, every create answered
    with an index, and the index never climbs (nothing left behind)."""
    rig = connected_rig(rigs, close_answers_minus_one=False)
    for round_ in range(ROUNDS):
        reconnect_and_check_not_connected(rig)
        t1 = time.perf_counter_ns()
        rig.connect()
        texts = rig.modbus_texts(t1)
        creates = [t for t in texts if t.startswith("ModbusCreate(")]
        assert creates == [CREATE], (round_, texts)  # step 3 (the cleanup) never needed
        closes = [close_index(t) for t in texts if t.startswith("ModbusClose(")]
        assert closes == [0], (round_, texts)
        assert rig.masters() == 1, (round_, rig.fake.snapshot().modbus_masters)
        assert rig.fake.snapshot().modbus_masters[0] is True, round_
        assert rig.ee().comms == "ok"


def test_without_the_fault_the_same_rounds_also_hold_one_master(rigs: GripperRigs) -> None:
    """The default controller (masters survive their connection): the stale index is closed for
    real by step 1, and one master is held after each of five rounds (the comparison case)."""
    rig = rigs.make()
    rig.connect()
    for round_ in range(5):
        t0 = rig.reconnect_dashboard()
        rig.wait_state(RobotState.DISABLED)
        rig.wait_ee(lambda v: v.comms == "not_connected", 5.0, "not_connected")
        assert rig.masters() == 1  # the old one is still allocated: stale
        assert rig.modbus(t0) == []
        rig.connect()
        assert rig.masters() == 1, (round_, rig.fake.snapshot().modbus_masters)
