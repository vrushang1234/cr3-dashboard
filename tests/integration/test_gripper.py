"""T6.11: the gripper in the core (M6 section 8.3, criteria 1 to 6, 11 and 12), through `RobotCore`
on the fake robot with its simulated DH gripper, black box.

The core is driven by its commands only; what is observed is the snapshot (its end-effector view),
the event bus and the fake robot's record of what arrived and when, its master slots and its
gripper (`gripper_*` of its snapshot). Criteria 7 to 9, the faults of the gripper and the Stop
command's delay behind a gripper exchange are in `tests/faults/test_gripper_faults.py`; criterion
10 on a robot that is not simulated in `test_phase_lock_phase4.py`. Section 9.3 (the routes) is
not built yet (T6.15) and is not tested here.

Specifications: `gripper.md` 1 to 10, `core.md` 4.4, 7.3 to 7.5 and 12, M6 sections 1, 2, 7, 8.3
and 13; BOARD.md rulings 3, 8, 19, 85, 86, 112(d), 114, 117, 120, 121, 123 and 124.

Every test ends with the fake robot's `gripper_forbidden_writes` at 0 (the `rigs` fixture checks
it after the cores are stopped).

Proven by breaking the product (M6 section 13.1; each change made in the working tree, run, seen
to fail and reverted, never committed): the docstrings of the tests concerned name the change.

Cost (measured): about 48 s of test time in the parallel pass (35 tests; the diagnostics test
alone 10 s, to fill the ring of 100 exchanges) and about 37 s in the serial pass (5 tests). The
T6.25 additions (ruling 134(f): Enable and Power on during a Connect, a Connect never in an
enabled session, the release with a create in flight, the rejected-write notice, a target
register outside its range) add six tests and about 8 s to the parallel pass.
"""

from __future__ import annotations

import json
import threading
import time
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.diagnostics import DiagnosticsContext, export_diagnostics
from backend.core.drivers import Command
from backend.core.points import points_path
from backend.core.registry import DeviceRegistry
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import FakeRobotFactory
from tests.coreutil import config_document, make_config, robot_entry
from tests.gotoutil import finished_plan, place, plan_goto, run_plan, teach, wait_view_at
from tests.gripperutil import (
    FAKE,
    GRIPPER_COMMANDS,
    GRIPPER_PARAMS,
    MODBUS,
    MOVE_MIN_INTERVAL_S,
    GripperRig,
    GripperRigs,
    confirmation_file,
    ee_threads,
    gripper_fake,
    read_target,
    stays,
    write_target,
)
from tests.motionutil import START, WIDE_LIMITS
from tests.support import wait_until

# The end of the rejected-write notices (BOARD.md ruling 136(f)).
_LOOK_FIRST = "Look at the jaws before you press again."


@pytest.fixture
def rigs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[GripperRigs]:
    made = GripperRigs(tmp_path, fake_robot_factory)
    yield made
    made.close()
    forbidden = made.forbidden_writes()
    assert all(count == 0 for count in forbidden.values()), (
        f"the fake gripper recorded forbidden writes: {forbidden}"
    )


def ready(rigs: GripperRigs, **kwargs: Any) -> GripperRig:
    """A rig whose gripper is connected and homed, the arm disabled."""
    rig = rigs.make(**kwargs)
    rig.connect()
    rig.home()
    return rig


def open_procedure(index: int = 0, slave_id: int = 1) -> list[str]:
    """gripper.md 3 steps 2, 4 and 5 with no stale index and a free slot."""
    return [
        f"ModbusCreate(127.0.0.1,60000,{slave_id},1)",
        f"GetHoldRegs({index},512,3,U16)",
        f"GetHoldRegs({index},257,1,U16)",
        f"GetHoldRegs({index},259,1,U16)",
        f"GetHoldRegs({index},769,1,U16)",
    ]


def cleanup() -> list[str]:
    return [f"ModbusClose({i})" for i in range(5)]


# -- criterion 11: nothing reaches the gripper before Connect gripper -----------------------------


def test_nothing_reaches_the_gripper_before_connect_gripper(rigs: GripperRigs) -> None:
    """Ruling 117(a), criterion 11: through a start with the arm powered off, Power on, Enable, a
    jog, a Cartesian step, drag mode on and off, Disable, three reconnects of the dashboard link,
    5 s of idling and a Stop with Clear Stop, the fake robot receives no Modbus command of any
    kind; the view says `not_connected` with no reason and no end-effector event is published.
    The first Modbus command the fake ever receives follows the accepted `gripper_connect` and is
    `ModbusCreate`.

    Proven by breaking the product: the manager built with a Connect already requested
    (`self._connect_requested_ns = clock_ns()` in `EndEffectorManager.__init__`) made it fail
    (the Connect ran at the start, with the link not yet up: the view said `link_lost`)."""
    rig = rigs.make(fake_config=gripper_fake(initial_powered=False), wait=RobotState.POWERED_OFF)
    assert ee_threads("r0") == ["cr3-ee-r0"], "the manager's thread runs with gripper granted"
    result = rig.submit(CommandKind.POWER_ON)
    assert result.accepted, result
    rig.wait_no_operation()
    rig.wait_state(RobotState.DISABLED)
    rig.enable()
    rig.jog_for(0.4, joint=1)
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.cartesian_step()
    rig.wait_at_rest()
    assert rig.submit(CommandKind.DRAG_START, confirmation_ok=True).accepted
    rig.wait_state(RobotState.DRAG)
    rig.wait_no_operation()
    assert rig.submit(CommandKind.DRAG_STOP).accepted
    rig.wait_no_operation()
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.disable()
    for _ in range(3):
        rig.reconnect_dashboard()
        rig.wait_state(RobotState.DISABLED)
    stays(lambda: not rig.modbus(), 5.0, "a Modbus command while idling before Connect")
    assert rig.stop().accepted
    rig.clear_stop()
    time.sleep(0.3)  # a moment for anything the Stop or the Clear Stop might have set off
    assert rig.modbus_texts() == [], "a Modbus command reached the robot before Connect gripper"
    view = rig.ee()
    assert (view.comms, view.reason, view.connecting, view.homed) == (
        "not_connected",
        None,
        False,
        None,
    ), view
    assert rig.ee_events() == []
    t_connect = rig.connect()
    received = rig.modbus()
    assert received[0].time_ns > t_connect
    assert received[0].text == "ModbusCreate(127.0.0.1,60000,1,1)", received[0].text


def test_without_the_gripper_grant_nothing_runs_and_every_gripper_command_is_phase_locked(
    rigs: GripperRigs,
) -> None:
    """Criterion 10 on a simulated robot whose grant lacks `gripper`: no manager thread, each
    gripper command refused `phase_locked`, no Modbus command at the fake robot through an Enable
    and a second, and no confirmation file. (A robot that is not simulated:
    `test_phase_lock_phase4.py`.)"""
    rig = rigs.make(granted=ALL_CAPABILITIES - {Capability.GRIPPER})
    assert ee_threads("r0") == []
    for kind in GRIPPER_COMMANDS:
        result = rig.submit(kind, **GRIPPER_PARAMS[kind])
        assert (result.accepted, result.code) == (False, "phase_locked"), kind
    rig.enable()
    for kind in GRIPPER_COMMANDS:
        result = rig.submit(kind, **GRIPPER_PARAMS[kind])
        assert (result.accepted, result.code) == (False, "phase_locked"), kind
    stays(lambda: not rig.modbus(), 1.0, "a Modbus command without the grant")
    assert not confirmation_file(rig.data_dir, "r0").exists()
    assert not (rig.data_dir / "state" / "end-effector").exists()
    assert ee_threads("r0") == []


# -- criterion 12 and criterion 1: Connect gripper ------------------------------------------------


@pytest.mark.parametrize("leaked", [0, 3, 5])
def test_connect_brings_the_gripper_up_whatever_masters_were_leaked(
    rigs: GripperRigs, leaked: int
) -> None:
    """Criterion 1: with 0, 3 and 5 masters leaked on the controller, Connect gripper ends `ok`;
    with 5 through the cleanup of gripper.md 3 step 3 (all five closed, then one create). The
    view shows `connecting` until it ends; the events are `connecting` then `comms_restored`;
    afterwards the server holds exactly one master and polls register 512 to 514 of it."""
    rig = rigs.make()
    rig.fake.leak_modbus_masters(leaked)
    t0 = time.perf_counter_ns()
    result = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert result.accepted, result
    assert rig.ee().connecting is True, "connecting is true from acceptance"
    rig.wait_ee(lambda v: v.comms == "ok", 5.0, "the gripper connected")
    view = rig.ee()
    assert (view.connecting, view.reason) == (False, None)
    index = 0 if leaked == 5 else leaked
    expected = open_procedure(index)
    if leaked == 5:
        expected = [expected[0], *cleanup(), *expected]
    assert rig.modbus_texts(t0)[: len(expected)] == expected
    assert rig.ee_whats(t0)[:2] == ["connecting", "comms_restored"]
    restored = rig.ee_events("comms_restored", t0)[0]
    assert restored.message == "The gripper is connected."
    assert restored.data["state"]["comms"] == "ok"
    assert rig.masters() == (1 if leaked == 5 else leaked + 1)
    assert rig.fake.snapshot().modbus_masters[index] is True
    poll = rig.wait_modbus(
        lambda r: r.text == f"GetHoldRegs({index},512,3,U16)",
        rig.modbus(t0)[-1].time_ns,
        2.0,
        "a poll",
    )
    assert poll.time_ns > t0
    assert view.t_poll_ns is not None or rig.ee().t_poll_ns is not None
    assert rig.writes(t0) == [], "connecting writes no register"


def test_connect_twice_sends_one_open_procedure_and_is_busy_while_connecting(
    rigs: GripperRigs,
) -> None:
    """gripper.md 3: a second Connect while the first is in progress is refused `busy`; once
    connected, Connect is accepted and sends nothing."""
    rig = rigs.make()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    second = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (second.accepted, second.code) == (False, "busy")
    rig.wait_ee(lambda v: v.comms == "ok", 5.0, "connected")
    t1 = time.perf_counter_ns()
    third = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (third.accepted, third.code) == (True, None)
    time.sleep(0.6)  # more than one idle poll period
    assert [t for t in rig.modbus_texts(t1) if not t.startswith("GetHoldRegs(0,512,3,")] == []
    assert [r.text for r in rig.modbus(t0)].count("ModbusCreate(127.0.0.1,60000,1,1)") == 1
    assert rig.ee_whats(t0).count("connecting") == 1


def test_connect_with_the_create_failing_once_cleans_up_and_connects(rigs: GripperRigs) -> None:
    """gripper.md 3 steps 2 and 3: a rejected create is followed by the cleanup (ModbusClose 0
    to 4, once) and a second create, which succeeds here."""
    rig = rigs.make()
    rig.fake.faults.modbus_create_fails = True
    # each close of the cleanup answered after 50 ms, so that the test clears the fault while
    # the cleanup goes on
    rig.fake.faults.reply_delay_by_command = {"modbusclose": 0.05}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    # the first close is written only after the rejected create was answered (one request at a
    # time on the connection): the second create then finds the fault cleared
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 3.0, "the cleanup")
    rig.fake.faults.modbus_create_fails = False
    rig.wait_ee(lambda v: v.comms == "ok", 5.0, "connected")
    rig.fake.faults.reply_delay_by_command = {}
    create = "ModbusCreate(127.0.0.1,60000,1,1)"
    assert rig.modbus_texts(t0)[:11] == [create, *cleanup(), *open_procedure(0)]
    assert rig.masters() == 1


def test_connect_with_the_create_failing_always_ends_failed_no_master(rigs: GripperRigs) -> None:
    """gripper.md 3 step 3: the create rejected again after the cleanup: `failed`, reason
    `no_master`, the `comms_failed` event with its words, and nothing more is sent."""
    rig = rigs.make()
    rig.fake.faults.modbus_create_fails = True
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    view = rig.ee()
    assert (view.reason, view.connecting) == ("no_master", False)
    create = "ModbusCreate(127.0.0.1,60000,1,1)"
    assert rig.modbus_texts(t0) == [create, *cleanup(), create]
    failed = rig.ee_events("comms_failed", t0)
    assert len(failed) == 1
    assert failed[0].data["reason"] == "no_master"
    assert "all its Modbus connections are in use" in failed[0].message
    rig.fake.faults.modbus_create_fails = False
    t1 = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t1), 1.5, "a Modbus command after the failure")
    move = rig.move(500)
    assert (move.accepted, move.code) == (False, "end_effector_down")


@pytest.mark.parametrize("fault", ["first_transaction", "silent_error"])
def test_connect_with_a_gripper_that_does_not_answer_ends_failed_no_answer(
    rigs: GripperRigs, fault: str
) -> None:
    """gripper.md 3 step 4: the first read rejected (`gripper_first_transaction_fails`, or the
    gripper silent in mode `error`): `ModbusClose` of the master just created, `failed` with
    reason `no_answer`, and nothing more. Connect again with the fault gone closes that index
    first (it is remembered as stale) and connects."""
    rig = rigs.make()
    if fault == "first_transaction":
        rig.fake.faults.gripper_first_transaction_fails = True
    else:
        rig.fake.faults.gripper_silent = "error"
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    assert rig.ee().reason == "no_answer"
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the master closed")
    assert rig.modbus_texts(t0) == [
        "ModbusCreate(127.0.0.1,60000,1,1)",
        "GetHoldRegs(0,512,3,U16)",
        "ModbusClose(0)",
    ]
    assert rig.masters() == 0
    assert rig.ee_events("comms_failed", t0)[0].data["reason"] == "no_answer"
    t1 = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t1), 1.0, "a Modbus command after the failure")
    rig.fake.faults.reset()
    rig.connect()
    assert rig.modbus_texts(t1)[:2] == ["ModbusClose(0)", "ModbusCreate(127.0.0.1,60000,1,1)"]
    assert rig.masters() == 1


def test_connect_refusals(rigs: GripperRigs) -> None:
    """M6 section 2, the refusals of `gripper_connect` with nothing sent: `no_end_effector` on a
    robot without one; `state_refused` in ENABLED_IDLE and while Stop is latched (also in
    DISABLED); `busy` while an operation is pending and while connecting; accepted in DISABLED
    and ENABLED_UNCLAIMED."""
    bare = rigs.make(robot_id="r9", end_effector=None)
    result = bare.submit(CommandKind.GRIPPER_CONNECT)
    assert (result.accepted, result.code) == (False, "no_end_effector")
    assert bare.snap().end_effector is None
    rig = rigs.make()
    t0 = time.perf_counter_ns()
    rig.enable()
    idle = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (idle.accepted, idle.code) == (False, "state_refused")
    rig.disable()
    assert rig.stop().accepted
    assert rig.snap().control.stop.latched
    assert rig.snap().state is RobotState.DISABLED  # D7 before D9: the latch is set
    latched = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (latched.accepted, latched.code) == (False, "state_refused")
    rig.clear_stop()
    rig.wait_state(RobotState.DISABLED)
    rig.wait_at_rest()
    assert rig.submit(CommandKind.ENABLE, confirmation_ok=True).accepted
    pending = rig.submit(CommandKind.GRIPPER_CONNECT)  # the enable operation is pending
    assert (pending.accepted, pending.code) == (False, "busy")
    rig.wait_no_operation()
    rig.disable()
    assert rig.modbus_texts(t0) == [], "a refused Connect sent something"
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    busy = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (busy.accepted, busy.code) == (False, "busy")
    rig.wait_ee(lambda v: v.comms == "ok", 5.0, "connected in DISABLED")
    unclaimed = rigs.make(robot_id="r1", fake_config=gripper_fake(initial_enabled=True), wait=None)
    unclaimed.wait_state(RobotState.ENABLED_UNCLAIMED)
    unclaimed.connect()


def test_link_lost_during_a_connect_ends_not_connected_and_nothing_follows(
    rigs: GripperRigs,
) -> None:
    """Criterion 12: the dashboard link dropped while the Connect's create waits behind a reply
    held by the fake robot: `not_connected`, reason `link_lost`, the `disconnected` event, and
    no Modbus command at all (the create was never written), also after the reconnect."""
    rig = rigs.make()
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 0.4}
    t_mark = time.perf_counter_ns()
    wait_until(
        lambda: any(r.name == "geterrorid" and r.time_ns > t_mark for r in rig.fake.received()),
        3.0,
        "a GetErrorID in flight",
    )
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    time.sleep(0.05)  # the create is queued behind the held reply
    rig.fake.faults.reply_delay_by_command = {}
    rig.reconnect_dashboard()
    rig.wait_ee(lambda v: not v.connecting, 5.0, "the Connect over")
    view = rig.ee()
    assert (view.comms, view.reason) == ("not_connected", "link_lost"), view
    assert rig.ee_events("disconnected", t0)[0].data["reason"] == "link_lost"
    stays(lambda: not rig.modbus(t0), 1.0, "a Modbus command after the lost link")
    assert rig.modbus_texts(t0) == []
    rig.connect()
    assert rig.modbus_texts(t0)[0] == "ModbusCreate(127.0.0.1,60000,1,1)"


@pytest.mark.serial  # a: connect_timeout 9.9 to 10.5 s after the Connect
def test_a_connect_held_up_by_a_stop_sequence_ends_connect_timeout(rigs: GripperRigs) -> None:
    """Criterion 12: Stop pressed just after the Connect was accepted, the disabled arm drifting
    (`set_joint_speeds`) so that the sequence never reaches `at_rest`: the Connect ends `failed`
    with `connect_timeout` 10 s after acceptance, and the fake robot received no Modbus command
    meanwhile. The create is held behind a GetErrorID whose reply the fake delays, so that it is
    still queued when Stop latches; the fake ignores `ResetRobot()` and `DisableRobot()`, which
    would otherwise stop its drift.

    Proven by breaking the product: the Stop-sequence condition removed from
    `_register_refusal_locked` made it fail (the Connect completed during the sequence)."""
    rig = rigs.make()
    rig.fake.faults.reply_delay_by_command = {"geterrorid": 0.3}
    t_mark = time.perf_counter_ns()
    wait_until(
        lambda: any(r.name == "geterrorid" and r.time_ns > t_mark for r in rig.fake.received()),
        3.0,
        "a GetErrorID in flight",
    )
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    # the controller does not stop the drift when the sequence resets or disables
    rig.fake.faults.reset_ignored = True
    rig.fake.faults.disable_ignored = True
    rig.fake.set_joint_speeds([2.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    assert rig.stop().accepted
    rig.fake.faults.reply_delay_by_command = {}
    try:
        rig.wait_ee(lambda v: v.comms == "failed", 12.0, "the Connect to time out")
        t_end = time.perf_counter_ns()
        view = rig.ee()
        assert (view.reason, view.connecting) == ("connect_timeout", False), view
        elapsed_s = (t_end - t0) / 1e9
        assert 9.9 <= elapsed_s <= 10.5, f"connect_timeout after {elapsed_s:.2f} s"
        assert rig.snap().control.stop.phase.value != "at_rest", "precondition: still in sequence"
        assert rig.modbus_texts(t0) == [], "a Modbus command during the Stop sequence"
        failed = rig.ee_events("comms_failed", t0)[0]
        assert failed.data["reason"] == "connect_timeout"
    finally:
        rig.fake.faults.reset()
        rig.fake.set_joint_speeds([0.0] * 6)


# -- criterion 1: Home, Open, Close, a position, an object caught and dropped, the force ----------


def test_home_open_close_catch_drop_and_force(rigs: GripperRigs) -> None:
    """Criterion 1 and gripper.md 5, 7 and 8: Home with its confirmation homes the simulated
    gripper (the events `homing` then `homed`, the view `homed`); Open, Close and a position move
    the simulated jaws to the value (`moved`, `target_permille`); closing on an object gives
    `holding` and `object_caught` once; removing it gives `dropped` and `object_dropped` once;
    Set force writes register 257 and the view shows it. Every write is one of 256 (with 1), 257
    and 259, and is followed by its read-back."""
    rig = rigs.make()
    t0 = rig.connect()
    view = rig.ee()
    assert (view.homed, view.homing) == (False, False)
    t_home = rig.home()
    whats = rig.ee_whats(t_home)
    assert whats[:2] == ["homing", "homed"], whats
    homed = rig.ee_events("homed", t_home)[0]
    assert homed.data["state"]["homed"] is True
    assert rig.fake.snapshot().gripper_initialised is True
    assert rig.fake.snapshot().gripper_opening_permille == 1000, "homing opens the jaws"

    def move_to(opening: int, force: int | None = None) -> None:
        t = time.perf_counter_ns()
        result = rig.move(opening, force)
        assert (result.accepted, result.code) == (True, None), result
        wait_until(
            lambda: abs(rig.fake.snapshot().gripper_opening_permille - opening) <= 1,
            5.0,
            f"the jaws at {opening}",
        )
        rig.wait_ee(
            lambda v: v.target_permille == opening and v.grasp == "at_target", 3.0, "at target"
        )
        assert rig.ee_events("moved", t), "the moved event"
        time.sleep(MOVE_MIN_INTERVAL_S)

    move_to(0)  # Close
    move_to(1000)  # Open
    move_to(400)
    opening_now = rig.ee().opening_permille
    assert opening_now is not None
    assert abs(opening_now - 400) <= 1
    t_obj = time.perf_counter_ns()
    rig.fake.set_gripper_object(300)
    closing = rig.move(0, 60)
    assert closing.accepted, closing
    rig.wait_ee(lambda v: v.grasp == "holding", 5.0, "holding")
    assert rig.fake.snapshot().gripper_state == 2
    assert rig.fake.snapshot().gripper_force == 60
    caught = rig.ee_events("object_caught", t_obj)
    assert len(caught) == 1
    assert caught[0].data["state"]["grasp"] == "holding"
    t_drop = time.perf_counter_ns()
    rig.fake.set_gripper_object(None)
    rig.wait_ee(lambda v: v.grasp == "dropped", 5.0, "dropped")
    dropped = rig.ee_events("object_dropped", t_drop)
    assert len(dropped) == 1
    assert dropped[0].level == "warning"
    assert dropped[0].data["state"]["grasp"] == "dropped"
    time.sleep(0.6)
    assert len(rig.ee_events("object_caught", t_obj)) == 1
    assert len(rig.ee_events("object_dropped", t_drop)) == 1
    t_force = time.perf_counter_ns()
    result = rig.set_force(80)
    assert result.accepted, result
    wait_until(lambda: rig.fake.snapshot().gripper_force == 80, 3.0, "force 80 on the gripper")
    rig.wait_ee(lambda v: v.force_percent == 80, 3.0, "force 80 in the view")
    assert rig.writes(t_force) == ["SetHoldRegs(0,257,1,{80},U16)"]
    # every write is an allowed one, followed by its read-back as the next exchange
    received = rig.modbus(t0)
    for i, r in enumerate(received):
        target = write_target(r.text)
        if target is None:
            continue
        register, value = target
        assert (register == 256 and value == 1) or register in (257, 259), r.text
        assert read_target(received[i + 1].text) == (0, register, 1), (r.text, received[i + 1].text)
    t_before = rig.ee().t_poll_ns
    assert t_before is not None
    rig.wait_ee(lambda v: v.t_poll_ns is not None and v.t_poll_ns > t_before, 2.0, "t_poll moves")


def test_refusals_of_home_move_and_set_force(rigs: GripperRigs) -> None:
    """core.md 7.3 and gripper.md 7 and 8: before Connect every gripper command but Connect is
    refused `end_effector_down`; after it a move is refused `not_homed` until Home; Home without
    its confirmation `confirmation_void`; values out of range or not integers `invalid_request`
    (for a move, once the guards pass: G11 comes first); during a home every gripper command
    `busy`. Nothing refused is written."""
    rig = rigs.make()
    for kind in (CommandKind.GRIPPER_HOME, CommandKind.GRIPPER_MOVE, CommandKind.GRIPPER_SET_FORCE):
        result = rig.submit(kind, **GRIPPER_PARAMS[kind])
        assert (result.accepted, result.code) == (False, "end_effector_down"), kind
    t0 = rig.connect()
    move = rig.move(500)
    assert (move.accepted, move.code) == (False, "not_homed")
    void = rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=False)
    assert (void.accepted, void.code) == (False, "confirmation_void")
    for force in (19, 101, 0, 50.0, None, "50", True):
        result = rig.set_force(force)
        assert (result.accepted, result.code) == (False, "invalid_request"), force
    assert rig.writes(t0) == []
    rig.wait_at_rest()
    t_home = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    for kind in (
        CommandKind.GRIPPER_CONNECT,
        CommandKind.GRIPPER_HOME,
        CommandKind.GRIPPER_SET_FORCE,
    ):
        result = rig.submit(kind, **GRIPPER_PARAMS[kind])
        assert (result.accepted, result.code) == (False, "busy"), kind
    move = rig.move(500)  # its code: the next test
    assert move.accepted is False
    rig.wait_ee(lambda v: v.homed is True and not v.homing, 5.0, "homed")
    assert [write_target(w) for w in rig.writes(t_home)] == [(256, 1)]
    # the guards first (core.md 7.3: G11 `not_homed` above), then the values
    t1 = time.perf_counter_ns()
    for opening, force in ((-1, None), (1001, None), (500, 19), (500, 101), (500.0, None),
                           ("500", None), (True, None), (None, None), (500, 50.5)):  # fmt: skip
        result = rig.move(opening, force)
        assert (result.accepted, result.code) == (False, "invalid_request"), (opening, force)
    time.sleep(0.3)
    assert rig.writes(t1) == []
    assert rig.move(500).accepted
    assert rig.set_force(50).accepted


def test_a_move_while_homing_is_refused_busy(rigs: GripperRigs) -> None:
    """Criterion 2: `gripper_move` is refused `busy` while homing (gripper.md 7: "While a home or
    a Connect is in progress every `gripper_*` command is refused `busy`"), for a first home and
    for a home of a gripper already homed. Nothing is written but the home's register 256."""
    rig = rigs.make()
    rig.connect()
    rig.wait_at_rest()
    for _ in range(2):  # a first home, then a home of a homed gripper
        t_home = time.perf_counter_ns()
        assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
        move = rig.move(500)
        assert (move.accepted, move.code) == (False, "busy"), move
        rig.wait_ee(lambda v: v.homed is True and not v.homing, 5.0, "homed")
        assert [write_target(w) for w in rig.writes(t_home)] == [(256, 1)]


def _move_accepted(rig: GripperRig, state: RobotState, opening: int) -> None:
    assert rig.snap().state is state, rig.snap().state
    result = rig.move(opening)
    assert (result.accepted, result.code) == (True, None), (state, result)
    wait_until(
        lambda: abs(rig.fake.snapshot().gripper_opening_permille - opening) <= 1,
        5.0,
        f"the jaws moved in {state.value}",
    )
    time.sleep(MOVE_MIN_INTERVAL_S)


def _move_refused(rig: GripperRig, state: RobotState) -> None:
    assert rig.snap().state is state, rig.snap().state
    before = rig.gripper_writes()
    for kind in (CommandKind.GRIPPER_MOVE, CommandKind.GRIPPER_HOME, CommandKind.GRIPPER_SET_FORCE):
        result = rig.submit(kind, **GRIPPER_PARAMS[kind])
        assert (result.accepted, result.code) == (False, "state_refused"), (state, kind)
    time.sleep(0.15)
    assert rig.gripper_writes() == before


def test_gripper_move_in_each_state_of_its_row(rigs: GripperRigs) -> None:
    """Criterion 2: `gripper_move` accepted in DISABLED, ENABLED_UNCLAIMED, ENABLED_IDLE, DRAG
    and PAUSED (the jaws move); refused `state_refused` in STREAMING, STOP_LATCHED, ERROR and
    EXTERNAL_CONTROL, as are Home and Set force, with nothing written."""
    rig = ready(rigs)
    _move_accepted(rig, RobotState.DISABLED, 600)
    rig.enable()
    _move_accepted(rig, RobotState.ENABLED_IDLE, 300)
    motion_id = rig.jog(1, 1)
    rig.wait_state(RobotState.STREAMING)
    _move_refused(rig, RobotState.STREAMING)
    rig.hold(motion_id, 0.1)
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.wait_at_rest()
    assert rig.submit(CommandKind.DRAG_START, confirmation_ok=True).accepted
    rig.wait_state(RobotState.DRAG)
    rig.wait_no_operation()
    _move_accepted(rig, RobotState.DRAG, 700)
    assert rig.submit(CommandKind.DRAG_STOP).accepted
    rig.wait_no_operation()
    rig.wait_state(RobotState.ENABLED_IDLE)
    assert rig.stop().accepted
    rig.wait_state(RobotState.STOP_LATCHED)
    _move_refused(rig, RobotState.STOP_LATCHED)
    rig.clear_stop()
    rig.fake.set_queue(running=True, paused=True)
    rig.wait_state(RobotState.PAUSED)
    _move_accepted(rig, RobotState.PAUSED, 200)
    rig.fake.set_queue(running=True, paused=False)
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.fake.set_speed_ratio(30.0)  # changed from elsewhere during our session
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    _move_refused(rig, RobotState.EXTERNAL_CONTROL)
    assert rig.submit(CommandKind.ACKNOWLEDGE_EXTERNAL).accepted
    rig.wait_no_operation()
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    _move_accepted(rig, RobotState.ENABLED_UNCLAIMED, 900)
    rig.fake.set_alarms(controller=[22])
    rig.wait_state(RobotState.ERROR)
    _move_refused(rig, RobotState.ERROR)
    rig.fake.set_alarms()


# -- criterion 6: the direction check --------------------------------------------------------------


def test_an_inverted_gripper_fails_home_then_passes_with_the_configuration_matching(
    rigs: GripperRigs,
) -> None:
    """Criterion 6: a fake gripper whose register runs 0 = open, configured `open_at_1000` true:
    Home fails `direction_mismatch` (no confirmation stored), Open and Close stay refused
    `not_homed`. A core started again with `open_at_1000` false over the same data directory:
    Home passes, the confirmation is stored with the fields of gripper.md 5, and Open really
    opens the simulated jaws (their physical opening reaches 1000)."""
    fake_cfg = gripper_fake(gripper_open_at_1000=False)
    rig = rigs.make(fake_config=fake_cfg)
    rig.connect()
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    rig.wait_ee(lambda v: not v.homing, 5.0, "the home over")
    failed = rig.ee_events("home_failed", t0)
    assert [e.data["reason"] for e in failed] == ["direction_mismatch"]
    assert "runs the other way" in failed[0].message
    assert rig.ee().homed is False
    assert rig.confirmation() is None
    for opening in (1000, 0):
        result = rig.move(opening)
        assert (result.accepted, result.code) == (False, "not_homed")
    fake = rig.fake
    rigs.stop_core(rig)
    matched = rigs.make(
        fake=fake,
        data_dir=rig.data_dir,
        end_effector={"driver": "dh_ag145", "open_at_1000": False},
    )
    matched.connect()
    matched.home()
    stored = matched.confirmation()
    assert stored is not None
    assert {
        k: stored[k]
        for k in ("format_version", "robot_id", "host", "driver", "slave_id", "open_at_1000")
    } == {
        "format_version": 1,
        "robot_id": "r0",
        "host": "127.0.0.1",
        "driver": "dh_ag145",
        "slave_id": 1,
        "open_at_1000": False,
    }
    assert {"register_after_home", "confirmed_utc", "server_version"} <= set(stored)
    assert stored["register_after_home"] <= 50
    assert matched.move(0).accepted
    wait_until(lambda: fake.snapshot().gripper_opening_permille <= 1, 5.0, "closed")
    time.sleep(MOVE_MIN_INTERVAL_S)
    assert matched.move(1000).accepted  # Open
    wait_until(lambda: fake.snapshot().gripper_opening_permille >= 999, 5.0, "really open")
    matched.wait_ee(lambda v: v.opening_permille == 1000, 3.0, "the view says open")


def test_a_mismatch_removes_a_stored_confirmation(rigs: GripperRigs) -> None:
    """gripper.md 5 and 7: with `open_at_1000` changed between two runs over the same data
    directory and gripper, the stored confirmation no longer counts (the gripper shows not
    homed), and the home that then finds the opposite direction removes it."""
    rig = ready(rigs)
    assert rig.confirmation() is not None
    fake = rig.fake
    rigs.stop_core(rig)
    flipped = rigs.make(
        fake=fake, data_dir=rig.data_dir, end_effector={"driver": "dh_ag145", "open_at_1000": False}
    )
    flipped.connect()
    assert flipped.ee().homed is False, "a confirmation for the other direction does not count"
    flipped.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert flipped.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    flipped.wait_ee(lambda v: not v.homing, 5.0, "the home over")
    assert [e.data["reason"] for e in flipped.ee_events("home_failed", t0)] == [
        "direction_mismatch"
    ]
    assert not confirmation_file(rig.data_dir, "r0").exists()


def test_initialisation_direction_1_fails_home_and_writes_nothing(rigs: GripperRigs) -> None:
    """Criterion 6: a gripper set to home by closing (register 769 reads 1) fails Home with
    `direction_not_open` and receives no write."""
    rig = rigs.make(fake_config=gripper_fake(gripper_init_direction=1))
    rig.connect()
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    rig.wait_ee(lambda v: not v.homing, 5.0, "the home over")
    failed = rig.ee_events("home_failed", t0)
    assert [e.data["reason"] for e in failed] == ["direction_not_open"]
    assert "register 769 reads 1" in failed[0].message
    time.sleep(0.3)
    assert rig.writes() == []
    assert rig.gripper_writes() == 0
    assert rig.ee().homed is False


# -- criterion 5: a restart over the same data directory -------------------------------------------


@pytest.mark.parametrize("gripper_reset", [False, True])
def test_a_restart_needs_connect_but_no_home(rigs: GripperRigs, gripper_reset: bool) -> None:
    """Criterion 5: a core started again over the same data directory, the fake gripper still
    initialised and holding an object: `not_connected` and no Modbus command until Connect;
    after it `homed` without a Home, the object still held, and no write. With `reset_gripper()`
    in between (the gripper lost power) it shows not homed."""
    rig = ready(rigs)
    rig.fake.set_gripper_object(500)
    assert rig.move(0).accepted
    rig.wait_ee(lambda v: v.grasp == "holding", 5.0, "holding")
    fake = rig.fake
    rigs.stop_core(rig)
    if gripper_reset:
        fake.reset_gripper()
    writes_before = fake.snapshot().gripper_writes_total
    t0 = time.perf_counter_ns()
    again = rigs.make(fake=fake, data_dir=rig.data_dir)
    view = again.ee()
    assert (view.comms, view.reason, view.homed) == ("not_connected", None, None)
    stays(lambda: not again.modbus(t0), 1.0, "a Modbus command before Connect after a restart")
    t1 = again.connect()
    assert again.modbus(t0)[0].time_ns > t1
    time.sleep(0.6)
    if gripper_reset:
        assert again.ee().homed is False
        move = again.move(1000)
        assert (move.accepted, move.code) == (False, "not_homed")
    else:
        assert again.ee().homed is True
        assert again.ee().grasp == "holding"
        assert fake.snapshot().gripper_state == 2
    assert again.writes(t0) == []
    assert fake.snapshot().gripper_writes_total == writes_before


# -- criterion 3: Stop, halt, disable, the idle timer and shutdown write nothing -------------------


def test_stop_halt_disable_idle_disable_and_shutdown_send_no_gripper_write(
    rigs: GripperRigs,
) -> None:
    """Criterion 3 and gripper.md 9: with the jaws holding an object, Stop (and Clear Stop),
    `halt`, Disable, the idle timer's disable and the core's part of shutdown (the disable with
    origin `shutdown`, `release_end_effector`, stopping the core) each leave the object held, and
    the fake gripper counts no write across any of them (no `SetHoldRegs` at all).

    Proven by breaking the product: `_discard_writes` (called by `_latched`) made to put the present
    opening in the move slot, `self._move_slot = (500, None)` in place of `None` (a "hold where you
    are" write, as gripper.md 9 forbids) made it fail after Stop and Clear
    Stop (the gripper counted one more write)."""
    rig = ready(rigs, idle_disable_s=2.0)
    rig.fake.set_gripper_object(500)
    assert rig.move(0).accepted
    rig.wait_ee(lambda v: v.grasp == "holding", 5.0, "holding")

    def unchanged(what: str, before: int, t: int) -> None:
        time.sleep(0.4)  # polls go on; any write would have been made by now
        assert rig.gripper_writes() == before, f"a gripper write after {what}"
        assert rig.writes(t) == [], what
        assert rig.fake.snapshot().gripper_state == 2, f"the object dropped after {what}"
        assert rig.fake.snapshot().gripper_object_permille == 500

    rig.enable()
    before, t = rig.gripper_writes(), time.perf_counter_ns()
    assert rig.stop().accepted
    rig.clear_stop()
    unchanged("Stop and Clear Stop", before, t)
    before, t = rig.gripper_writes(), time.perf_counter_ns()
    assert rig.submit(CommandKind.HALT).accepted
    rig.wait_no_operation()
    unchanged("halt", before, t)
    rig.wait_state(RobotState.ENABLED_IDLE)
    before, t = rig.gripper_writes(), time.perf_counter_ns()
    rig.disable()
    unchanged("Disable", before, t)
    rig.enable()
    before, t = rig.gripper_writes(), time.perf_counter_ns()
    rig.attendance.hold(time.perf_counter_ns() - 10_000_000_000)  # nobody attends
    rig.wait_state(RobotState.DISABLED, 8.0)
    rig.wait_no_operation()
    disables = [e for e in rig.events_of("operation", t) if e.data.get("op") == "disable"]
    assert disables
    assert {e.data["origin"] for e in disables} == {"idle_timer"}
    unchanged("the idle timer's disable", before, t)
    rig.attendance.touch_always()
    rig.enable()
    before, t = rig.gripper_writes(), time.perf_counter_ns()
    assert rig.submit(CommandKind.AUTO_DISABLE, origin="shutdown").accepted
    rig.wait_no_operation()
    rig.wait_state(RobotState.DISABLED)
    assert rig.core.release_end_effector(1.0) is True
    rig.core.stop()
    assert rig.gripper_writes() == before, "a gripper write at shutdown"
    assert rig.writes(t) == []
    assert rig.fake.snapshot().gripper_state == 2
    assert rig.modbus_texts(t)[-1] == "ModbusClose(0)"


def test_a_move_waiting_when_stop_is_pressed_is_never_written(rigs: GripperRigs) -> None:
    """Criterion 3 and gripper.md 9: a move waiting in the slot (within 0.25 s of the previous
    position write) when Stop is pressed is never written, neither during the sequence nor after
    Clear Stop. The next move after Clear Stop is written.

    Proven by breaking the product: `self._move_slot = None` removed from `_discard_writes`,
    which `_latched` calls (`backend/core/end_effector.py`), made it fail (the waiting 100 written
    after Clear Stop)."""
    rig = ready(rigs)
    rig.enable()
    t0 = time.perf_counter_ns()
    assert rig.move(600).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t0, 2.0, "the first write")
    assert rig.move(100).accepted  # waits in the slot: the interval has not passed
    assert rig.stop().accepted
    rig.clear_stop()
    time.sleep(1.0)  # several poll periods and four move intervals
    writes = [write_target(w) for w in rig.writes(t0)]
    assert writes == [(259, 600)], writes
    assert rig.fake.snapshot().gripper_reference == 600
    t1 = time.perf_counter_ns()
    assert rig.move(300).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t1, 2.0, "the next move written")
    assert [write_target(w) for w in rig.writes(t1)] == [(259, 300)]


def test_stop_and_clear_stop_inside_one_manager_cycle_still_discard_the_waiting_move(
    rigs: GripperRigs,
) -> None:
    """Ruling 123(c): a Stop latched and cleared between two of the manager's cycles must still
    discard the waiting move. To put both inside one cycle deterministically, the test holds the
    manager's thread in its read of the core's facts (the `facts` callable the core gave it)
    while the move is put in the slot, Stop is pressed, the sequence reaches rest and Clear Stop
    is accepted; then lets the read go on. Reaching inside the core here is allowed by ruling
    112(d) as the orchestrator extended it to this case (T6.18 C2): the latch's coming and going
    between two cycles cannot be produced from outside. The facts themselves are passed through
    unchanged. The waiting move is never written.

    Proven by breaking the product: the latch number left out of `_watch` (only
    `facts.stop_latched` tested) made it fail (the waiting 200 written after Clear Stop); the
    ordinary waiting-move test above still passed with that change."""
    rig = ready(rigs)
    rig.enable()
    manager = rig.core._ee_manager  # ruling 112(d): see the docstring
    assert manager is not None
    inner = manager._facts
    gate = threading.Event()
    gate.set()
    entered = threading.Event()

    def held() -> Any:
        if not gate.is_set():
            entered.set()
            gate.wait(10.0)
        return inner()

    manager._facts = held
    try:
        t0 = time.perf_counter_ns()
        assert rig.move(700).accepted
        rig.wait_ee(lambda v: v.target_permille == 700, 3.0, "the first move verified")
        time.sleep(MOVE_MIN_INTERVAL_S)  # the next move would be written at once
        gate.clear()
        assert entered.wait(3.0), "the manager's thread reached its facts"
        assert rig.move(200).accepted
        assert rig.snap().control.stop.latched is False
        assert rig.stop().accepted
        rig.clear_stop()
        assert rig.snap().control.stop.latched is False
    finally:
        gate.set()
    time.sleep(1.0)
    writes = [write_target(w) for w in rig.writes(t0)]
    assert writes == [(259, 700)], f"the waiting move was written after Clear Stop: {writes}"
    assert rig.fake.snapshot().gripper_reference == 700
    assert len([e for e in rig.events_of("stop", t0) if e.data.get("what") == "latched"]) == 1


def test_a_write_sent_before_stop_is_read_back_at_rest_with_the_latch_set(
    rigs: GripperRigs,
) -> None:
    """Ruling 123(b): a position write already on its way when Stop is pressed (its reply held
    0.3 s by the fake) is followed by its read-back once the sequence is at rest, with the latch
    still set; no Modbus command arrives during the sequence and no other write follows."""
    rig = ready(rigs)
    rig.enable()
    rig.fake.faults.reply_delay_by_command = {"setholdregs": 0.3}
    t0 = time.perf_counter_ns()
    assert rig.move(650).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t0, 2.0, "the write on its way")
    t_stop = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.fake.faults.reply_delay_by_command = {}
    readback = rig.wait_modbus(
        lambda r: r.text == "GetHoldRegs(0,259,1,U16)", t_stop, 5.0, "the read-back"
    )
    at_rest = rig.stop_event("at_rest", t_stop)
    assert at_rest is not None
    assert readback.time_ns > at_rest.t_ns, "the read-back was made during the Stop sequence"
    assert rig.modbus(t_stop, at_rest.t_ns) == [], "a Modbus command during the Stop sequence"
    assert rig.snap().control.stop.latched is True
    rig.wait_ee(lambda v: v.target_permille == 650, 2.0, "the verified target")
    assert rig.ee().comms == "ok"
    time.sleep(0.5)
    assert rig.writes(t_stop) == []
    rig.clear_stop()


# -- criterion 4: no Modbus exchange during a stream or a Stop sequence ----------------------------


def _streaming_window(rig: GripperRig, after_ns: int) -> tuple[int, int]:
    """(the first `streaming` state event after `after_ns`, the first state event after it)."""
    states = rig.events_of("state", after_ns)
    start = next(e.t_ns for e in states if e.data["current"] == "streaming")
    end = next(e.t_ns for e in states if e.t_ns > start and e.data["current"] != "streaming")
    return start, end


def _polls_resume(rig: GripperRig, after_ns: int, within_s: float) -> float:
    """The time (s) from `after_ns` to the first poll of register 512 after it."""
    poll = rig.wait_modbus(
        lambda r: r.text == "GetHoldRegs(0,512,3,U16)", after_ns, within_s, "polls resumed"
    )
    return (poll.time_ns - after_ns) / 1e9


@pytest.mark.serial  # a: polls resume within 1 s of the jog's end
def test_no_modbus_exchange_during_a_five_second_jog(rigs: GripperRigs) -> None:
    """Criterion 4: with the gripper connected and polling, during a 5 s jog the fake robot
    receives no Modbus command from the jog's admission until the stream has ended; polls resume
    within 1 s after it.

    Proven by breaking the product: the stream condition removed from
    `_register_refusal_locked` (`if control.motion is not None: return "stream"`) made it fail
    (polls arrived during the jog)."""
    rig = ready(rigs)
    rig.enable()
    t_mark = time.perf_counter_ns()
    rig.wait_modbus(lambda r: r.name == "getholdregs", t_mark, 2.0, "polling before the jog")
    t0, _ = rig.jog_for(5.0, joint=1)
    start, end = _streaming_window(rig, t0)
    assert (end - start) / 1e9 >= 4.9, "precondition: a jog of 5 s"
    during = rig.modbus_texts(t0, end)
    assert during == [], f"Modbus commands during the jog: {during}"
    resumed_s = _polls_resume(rig, end, 1.0)
    assert resumed_s <= 1.0, resumed_s


@pytest.mark.serial  # a: polls resume within 1 s of the go-to's end
def test_no_modbus_exchange_during_a_go_to(rigs: GripperRigs) -> None:
    """Criterion 4 for a go-to (a stream of the same loop, M6 section 8.1): a joint go-to of
    several seconds with the gripper connected; no Modbus command arrives while it streams, and
    polls resume within 1 s after it."""
    rig = rigs.make()
    rig.connect()
    target = (START[0] + 40.0, *START[1:])
    point = teach(rig.rig, target)
    place(rig.rig, START)
    wait_view_at(rig.rig, START)
    rig.enable()
    assert rig.submit(CommandKind.SET_SPEED, fraction=0.5).accepted
    plan_id = "g-" + str(time.perf_counter_ns())
    planned = plan_goto(rig.rig, point, "joint", plan_id=plan_id, client_id="tab-a", robot_id="r0")
    assert planned.accepted, planned
    plan = finished_plan(rig.rig, plan_id)
    assert plan["status"] == "ready", plan
    t_mark = time.perf_counter_ns()
    rig.wait_modbus(lambda r: r.name == "getholdregs", t_mark, 2.0, "polling before the go-to")
    t0 = time.perf_counter_ns()
    result, motion_id = run_plan(rig.rig, plan_id, client_id="tab-a")
    assert result.accepted, result
    rig.hold(motion_id, 15.0)
    start, end = _streaming_window(rig, t0)
    assert (end - start) / 1e9 >= 3.0, f"precondition: a go-to of several seconds, {end - start}"
    assert rig.modbus_texts(t0, end) == [], "a Modbus command during the go-to"
    assert _polls_resume(rig, end, 1.0) <= 1.0


def _modbus_started_from(
    rig: GripperRig, t0: int, admitted_ns: int, until_ns: int
) -> tuple[list[str], list[str]]:
    """The Modbus commands that arrived at the fake robot in (`t0`, `until_ns`], each with the
    time its exchange was written (`t_send_ns` of the core's own record of the exchange,
    `diagnostics_view().exchanges`): (those whose write began at or after `admitted_ns`, a
    description of every one, in ms from the admission)."""
    exchanges = rig.core.diagnostics_view().exchanges
    started: list[str] = []
    described: list[str] = []
    for r in rig.modbus(t0, until_ns):
        sends = [
            int(e["t_send_ns"])
            for e in exchanges
            if e["command"] == r.text and int(e["t_send_ns"]) <= r.time_ns
        ]
        send_ns = max(sends) if sends else None
        sent = "?" if send_ns is None else f"{(send_ns - admitted_ns) / 1e6:.2f}"
        arrived = (r.time_ns - admitted_ns) / 1e6
        described.append(f"{r.text} written at {sent} ms, arrived at {arrived:.2f} ms")
        if send_ns is None or send_ns >= admitted_ns:
            started.append(described[-1])
    return started, described


@pytest.mark.serial  # a: polls resume within 1 s of at rest; Clear Stop at 1.5 s
def test_no_modbus_exchange_during_a_stop_sequence_held_open(rigs: GripperRigs) -> None:
    """Criterion 4: a fault Stop during a jog (a `stop` built by the server, with a cause: the
    stream is fenced at once), the sequence held open by `follower_ignores_stop_hold` (the arm
    drifts on at its speed when the targets stop) while the fake ignores `ResetRobot()` and
    `DisableRobot()` (which would stop the drift) for 2 s: from the jog's admission until the
    sequence is at rest no Modbus exchange is started; polls resume within 1 s of `at_rest`
    (reads are allowed while latched at rest).

    "Started" is measured, not inferred from arrival. The admission's time is that of the
    `state` event `streaming`, which the core stamps in the admission's own state-lock section;
    the write's time is `t_send_ns` of the core's record of the exchange. A poll written before
    the admission may arrive at the fake robot a moment after it, and is allowed (at most one:
    one request is in flight at a time); a Modbus command whose write began at or after the
    admission is a failure, and the message gives every Modbus arrival from the submit on with
    its write and arrival times (T6.20: a `GetHoldRegs` arrival after the admission was seen once
    in nine runs before this was recorded, and in none of 60 runs since).

    Clear Stop then follows BOARD.md ruling 127(g): refused `stop_in_progress` while the
    sequence's `DisableRobot()` is outstanding (the arm still reads enabled: the fake ignored
    it), accepted 1.5 s after it was written.

    Proven by breaking the product: the Stop-sequence condition removed from
    `_register_refusal_locked` (`if self._stop_jobs_wanted_locked(): return "stop_sequence"`)
    made it fail (22 polls during the sequence), as it did the Connect timeout test above."""
    rig = ready(rigs)
    rig.enable()
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True
    faults.reset_ignored = True
    faults.disable_ignored = True
    t0 = time.perf_counter_ns()  # just before the jog is submitted
    motion_id = rig.jog(1, 1)
    try:
        wait_until(lambda: rig.snap().state is RobotState.STREAMING, 2.0, "streaming")
        time.sleep(0.5)
        t_stop = time.perf_counter_ns()
        assert rig.submit(CommandKind.STOP, origin="server", cause="halt_failed").accepted
        rig.hold(motion_id, 0.0)
        time.sleep(2.0)
        assert rig.snap().control.stop.phase.value != "at_rest", "precondition: the sequence held"
    finally:
        faults.reset()
        rig.fake.set_joint_speeds([0.0] * 6)
    wait_until(lambda: rig.stop_event("at_rest", t_stop) is not None, 8.0, "at rest")
    at_rest = rig.stop_event("at_rest", t_stop)
    assert at_rest is not None
    assert (at_rest.t_ns - t_stop) / 1e9 >= 2.0
    admitted_ns = next(
        e.t_ns for e in rig.events_of("state", t0) if e.data["current"] == "streaming"
    )
    started, described = _modbus_started_from(rig, t0, admitted_ns, at_rest.t_ns)
    assert not started, (
        f"Modbus exchanges started during the stream and the Stop sequence: {started}; every "
        f"Modbus arrival from the jog's submit to at rest (ms from the admission): {described}"
    )
    assert len(described) <= 1, described
    assert _polls_resume(rig, at_rest.t_ns, 1.0) <= 1.0
    assert rig.snap().control.stop.latched is True
    disable = next(
        r for r in rig.fake.received() if r.name == "disablerobot" and r.time_ns > t_stop
    )
    refused: set[str | None] = set()
    deadline = time.perf_counter() + 4.0
    while True:
        assert time.perf_counter() < deadline, f"Clear Stop never accepted: {refused}"
        tried_ns = time.perf_counter_ns()
        result = rig.submit(CommandKind.CLEAR_STOP)
        if result.accepted:
            break
        refused.add(result.code)
        time.sleep(0.02)
    assert refused <= {"stop_in_progress"}, refused
    accepted_s = (tried_ns - disable.time_ns) / 1e9
    assert accepted_s >= 1.5 - 0.1, f"Clear Stop accepted {accepted_s:.3f} s after the disable"
    rig.wait_no_operation()
    wait_until(lambda: not rig.snap().control.stop.latched, 3.0, "latch cleared")


# -- release_end_effector (shutdown step 5) --------------------------------------------------------


def test_release_closes_the_master_once_and_writes_nothing(rigs: GripperRigs) -> None:
    """M6 section 8.3 and gripper.md 9: `release_end_effector` sends exactly one `ModbusClose`
    of the server's master and no register write; the fake controller holds no master after it;
    it returns True. Afterwards the manager starts no exchange."""
    rig = ready(rigs)
    assert rig.masters() == 1
    writes = rig.gripper_writes()
    t0 = time.perf_counter_ns()
    assert rig.core.release_end_effector(1.0) is True
    assert rig.modbus_texts(t0) == ["ModbusClose(0)"] or rig.modbus_texts(t0)[-1:] == [
        "ModbusClose(0)"
    ]
    closes = [t for t in rig.modbus_texts(t0) if t.startswith("ModbusClose")]
    assert closes == ["ModbusClose(0)"]
    assert rig.masters() == 0
    t1 = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t1), 1.0, "an exchange after the release")
    assert rig.gripper_writes() == writes


def test_release_without_a_master_sends_nothing(rigs: GripperRigs) -> None:
    rig = rigs.make()
    t0 = time.perf_counter_ns()
    assert rig.core.release_end_effector(0.5) is True
    time.sleep(0.2)
    assert rig.modbus_texts(t0) == []


def test_release_returns_within_its_timeout_when_the_close_is_not_answered(
    rigs: GripperRigs,
) -> None:
    """`release_end_effector(timeout_s)` returns within its timeout also when the robot does not
    answer (here every reply held 2.5 s by the fake, the gripper silent too): False, and still
    one `ModbusClose` only."""
    rig = rigs.make()
    rig.connect()
    rig.fake.faults.gripper_silent = "timeout"
    rig.fake.faults.reply_delay_by_command = {"modbusclose": 2.5}
    t0 = time.perf_counter_ns()
    start = time.perf_counter()
    released = rig.core.release_end_effector(0.4)
    elapsed = time.perf_counter() - start
    assert released is False
    assert elapsed <= 0.45, f"release took {elapsed:.3f} s for a timeout of 0.4 s"
    time.sleep(0.3)
    assert [t for t in rig.modbus_texts(t0) if not t.startswith("GetHoldRegs")] == [
        "ModbusClose(0)"
    ]
    rig.fake.faults.reset()


# -- diagnostics -----------------------------------------------------------------------------------


def _gripper_registry(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory, count: int
) -> tuple[DeviceRegistry, list[Any]]:
    fakes = [fake_robot_factory(FAKE) for _ in range(count)]
    entries = [
        robot_entry(
            f"r{i}",
            "127.0.0.1",
            address={
                "dashboard_port": f.dashboard_port,
                "motion_port": f.motion_port,
                "feedback_port": f.feedback_port,
            },
            alarm_refresh_s=0.5,
            joint_limits_deg=[list(p) for p in WIDE_LIMITS],
            end_effector={"driver": "dh_ag145"},
        )
        for i, f in enumerate(fakes)
    ]
    config = make_config(tmp_path / "cfg-registry", config_document(robots=entries))
    ids = [f"r{i}" for i in range(count)]
    registry = DeviceRegistry(
        config,
        grants=dict.fromkeys(ids, ALL_CAPABILITIES),
        simulated=frozenset(ids),
        data_dir=tmp_path / "data",
    )
    return registry, fakes


def _registry_submit(
    registry: DeviceRegistry, robot_id: str, kind: CommandKind, **params: Any
) -> Any:
    return registry.submit(Command(robot_id, kind, params, "operator", "tab-a"))


def test_the_diagnostics_bundle_has_the_end_effector_and_the_points(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    """Section 8.3 and core.md 12: the zip has `robots/<id>/end_effector.json` with the view, the
    master index, the stale indices, the failure counts, whether Connect was pressed in this run,
    the stored confirmation and the last 100 gripper exchanges with their durations; and the
    top-level `points.json`, a byte copy of the points file in use (null without one)."""
    registry, fakes = _gripper_registry(tmp_path, fake_robot_factory, 1)
    try:
        registry.start()
        wait_until(lambda: registry.snapshot("r0").state is RobotState.DISABLED, 6.0)
        wait_until(lambda: registry.snapshot("r0").control.at_rest, 5.0)
        context = DiagnosticsContext(
            config={"config_version": 1},
            ui_build=None,
            instance_id="inst-1",
            sim=True,
            descriptors={"r0": {"id": "r0"}},
            server_start_ns=time.perf_counter_ns(),
            robot_state_json=lambda snap: {"robot_id": snap.robot_id},
        )
        first = export_diagnostics(registry, data_dir=tmp_path / "data", context=context, note=None)
        with zipfile.ZipFile(first) as archive:
            before = json.loads(archive.read("robots/r0/end_effector.json"))
            assert json.loads(archive.read("points.json")) is None
        assert before["connect_pressed"] is False
        assert before["view"]["comms"] == "not_connected"
        assert before["exchanges"] == []
        assert _registry_submit(registry, "r0", CommandKind.GRIPPER_CONNECT).accepted
        wait_until(lambda: registry.snapshot("r0").end_effector.comms == "ok", 5.0)
        assert _registry_submit(
            registry, "r0", CommandKind.GRIPPER_HOME, confirmation_ok=True
        ).accepted
        wait_until(lambda: registry.snapshot("r0").end_effector.homed is True, 5.0)
        # more than 100 exchanges, so that the ring shows its bound: a move every second keeps
        # the polls at POLL_ACTIVE_S (gripper.md 2: for 5 s after any write)
        deadline = time.perf_counter() + 20.0
        opening = 200
        while sum(1 for r in fakes[0].received() if r.name in MODBUS) <= 110:
            assert time.perf_counter() < deadline, "fewer than 110 exchanges in 20 s"
            move = _registry_submit(
                registry,
                "r0",
                CommandKind.GRIPPER_MOVE,
                opening_permille=opening,
                force_percent=None,
            )
            assert move.accepted, move
            opening = 1000 - opening
            time.sleep(1.0)
        points_file = points_path(tmp_path / "data", simulated=True)
        points_file.parent.mkdir(parents=True, exist_ok=True)
        points_file.write_text('{"format_version": 1, "points": []}', encoding="utf-8")
        time.sleep(1.0)
        path = export_diagnostics(registry, data_dir=tmp_path / "data", context=context, note=None)
        with zipfile.ZipFile(path) as archive:
            data = json.loads(archive.read("robots/r0/end_effector.json"))
            points = archive.read("points.json")
        assert points == points_file.read_bytes()
        for key in ("view", "master_index", "stale_indices", "connect_pressed", "confirmation",
                    "exchanges"):  # fmt: skip
            assert key in data, key
        assert any("fail" in key for key in data), sorted(data)
        assert data["connect_pressed"] is True
        assert data["master_index"] == 0
        assert data["stale_indices"] == []
        assert data["view"]["comms"] == "ok"
        assert data["view"]["homed"] is True
        assert data["confirmation"]["driver"] == "dh_ag145"
        exchanges = data["exchanges"]
        assert len(exchanges) == 100
        assert all("command" in e and "duration_ms" in e for e in exchanges)
        assert all(isinstance(e["duration_ms"], int | float) for e in exchanges)
        assert all(e["command"].startswith("GetHoldRegs(") for e in exchanges[-3:])
    finally:
        registry.stop()


# -- two robots ------------------------------------------------------------------------------------


def test_a_gripper_connected_on_one_robot_leaves_the_other_alone(
    tmp_path: Path, fake_robot_factory: FakeRobotFactory
) -> None:
    """Two robots with grippers in one registry: each has its own manager thread; Connect, Home
    and a move on r0 send nothing Modbus to r1, whose gripper stays `not_connected`."""
    registry, fakes = _gripper_registry(tmp_path, fake_robot_factory, 2)
    try:
        registry.start()
        for rid in ("r0", "r1"):
            wait_until(lambda rid=rid: registry.snapshot(rid).state is RobotState.DISABLED, 6.0)
            wait_until(lambda rid=rid: registry.snapshot(rid).control.at_rest, 5.0)
        assert sorted(ee_threads()) == ["cr3-ee-r0", "cr3-ee-r1"]
        assert _registry_submit(registry, "r0", CommandKind.GRIPPER_CONNECT).accepted
        wait_until(lambda: registry.snapshot("r0").end_effector.comms == "ok", 5.0)
        assert _registry_submit(
            registry, "r0", CommandKind.GRIPPER_HOME, confirmation_ok=True
        ).accepted
        wait_until(lambda: registry.snapshot("r0").end_effector.homed is True, 5.0)
        assert _registry_submit(
            registry, "r0", CommandKind.GRIPPER_MOVE, opening_permille=300, force_percent=None
        ).accepted
        wait_until(lambda: fakes[0].snapshot().gripper_opening_permille <= 301, 5.0)
        time.sleep(0.5)
        assert [r.text for r in fakes[1].received() if r.name in MODBUS] == []
        assert registry.snapshot("r1").end_effector.comms == "not_connected"
        assert fakes[1].snapshot().gripper_writes_total == 0
        assert not (tmp_path / "data" / "state" / "end-effector" / "sim" / "r1.json").exists()
        assert (tmp_path / "data" / "state" / "end-effector" / "sim" / "r0.json").exists()
    finally:
        registry.stop()
    for fake in fakes:
        assert fake.snapshot().gripper_forbidden_writes == 0


# -- ruling 121(a): the arm settling after drag mode of ours ended -------------------------------


def test_settling_after_our_drag_mode_ended_by_a_link_drop_is_not_external_control(
    rigs: GripperRigs,
) -> None:
    """Ruling 121(a): drag mode of ours, the arm moved by hand; the dashboard link drops (the
    session is reset), and after the reconnect the server ends drag mode (`StopDrag()`). While
    the arm is still coming to rest, its mode reading "running" (7: the fake reports 5 for an arm
    moved by `set_joint_speeds`, so the test makes every packet say 7 with
    `feedback_field_overrides` from the moment `StopDrag()` arrived until the arm has stopped),
    the state is `enabled_unclaimed`, never `external_control`.

    Proven by breaking the product: `drag_settle` passed to the derivation as `control.drag_ours`
    only (the settle window's part removed) made it fail (`external_control`, `moved_elsewhere`)."""
    rig = rigs.make()
    rig.enable()
    rig.wait_at_rest()
    assert rig.submit(CommandKind.DRAG_START, confirmation_ok=True).accepted
    rig.wait_state(RobotState.DRAG)
    rig.wait_no_operation()
    rig.fake.set_joint_speeds([2.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    time.sleep(0.3)
    t0 = rig.reconnect_dashboard()
    try:
        wait_until(
            lambda: any(r.name == "stopdrag" and r.time_ns > t0 for r in rig.fake.received()),
            8.0,
            "StopDrag after the reconnect",
        )
        rig.fake.faults.feedback_field_overrides = {"robot_mode": 7}
        seen: set[RobotState] = set()
        end = time.perf_counter() + 0.4
        while time.perf_counter() < end:
            seen.add(rig.snap().state)
            time.sleep(0.005)
        rig.fake.set_joint_speeds([0.0] * 6)
        end = time.perf_counter() + 0.3
        while time.perf_counter() < end:
            seen.add(rig.snap().state)
            time.sleep(0.005)
    finally:
        rig.fake.faults.feedback_field_overrides = {}
        rig.fake.set_joint_speeds([0.0] * 6)
    modes = {e.data.get("current") for e in rig.events_of("state", t0)}
    assert "external_control" not in modes, [
        (e.data["current"], e.data.get("reason")) for e in rig.events_of("state", t0)
    ]
    assert RobotState.EXTERNAL_CONTROL not in seen
    assert RobotState.ENABLED_UNCLAIMED in seen
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    assert rig.snap().control.external_latched is False


# -- ruling 134(f): Enable and Power on during a Connect; the release; a rejected write -----------

BUSY_CONNECTING = {"operation": "gripper_connect"}


@pytest.mark.parametrize("ends", ["ok", "failed"])
def test_enable_and_power_on_are_busy_while_the_gripper_connects(
    rigs: GripperRigs, ends: str
) -> None:
    """Rulings 130(b) and 134(f): while Connect gripper runs (its `ModbusCreate`, or its first
    read, held by the fake), Enable and Power on answer `busy` with `{"operation":
    "gripper_connect"}` and nothing is sent for them; once the Connect has ended, `ok` or
    `failed` (`no_answer`), Enable works."""
    rig = rigs.make()
    if ends == "ok":
        rig.fake.faults.reply_delay_by_command = {"modbuscreate": 0.6}
    else:
        rig.fake.faults.gripper_silent = "error"
        rig.fake.faults.reply_delay_by_command = {"getholdregs": 0.6}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_modbus(lambda r: r.name == "modbuscreate", t0, 2.0, "the Connect under way")
    assert rig.ee().connecting
    for kind in (CommandKind.ENABLE, CommandKind.POWER_ON):
        result = rig.submit(kind, confirmation_ok=True)
        assert (result.accepted, result.code) == (False, "busy"), (kind, result)
        assert dict(result.data or {}) == BUSY_CONNECTING, (kind, result.data)
    rig.wait_ee(lambda v: not v.connecting, 5.0, "the Connect ended")
    rig.fake.faults.reset()
    assert rig.ee().comms == ends, rig.ee()
    sent = [r.name for r in rig.fake.received() if r.port == "dashboard" and r.time_ns > t0]
    assert "enablerobot" not in sent
    assert "poweron" not in sent
    rig.wait_state(RobotState.DISABLED)
    rig.enable()


def test_a_connect_can_never_reset_an_enabled_session(rigs: GripperRigs) -> None:
    """Ruling 130(b): an exchange of the open procedure that times out drops the dashboard link,
    so a Connect must never run in an enabled session. The three orders in which the two could
    meet are all refused: Connect in ENABLED_IDLE is `state_refused`; Connect while an Enable is
    pending is `busy`; Enable while a Connect runs is `busy` (above). So the sequence cannot be
    produced through the commands; the session stays enabled throughout."""
    rig = rigs.make()
    rig.wait_at_rest()
    rig.fake.faults.reply_delay_by_command = {"enablerobot": 0.4}
    assert rig.submit(CommandKind.ENABLE, confirmation_ok=True).accepted
    pending = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (pending.accepted, pending.code) == (False, "busy"), pending
    rig.wait_no_operation()
    rig.fake.faults.reply_delay_by_command = {}
    rig.wait_state(RobotState.ENABLED_IDLE)
    t0 = time.perf_counter_ns()
    refused = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (refused.accepted, refused.code) == (False, "state_refused"), refused
    time.sleep(0.3)
    assert rig.modbus(0) == []
    assert rig.snap().control.session_enabled is True
    assert rig.ee_events(after_ns=t0) == []


def test_release_with_a_create_in_flight_closes_the_master_it_made(rigs: GripperRigs) -> None:
    """Ruling 130(d)/134(f): `release_end_effector` called while the Connect's `ModbusCreate` is
    in flight (its reply held 0.3 s) waits for it and closes the master it made: True, no master
    left on the fake, and nothing but the create and that close (no read, no write beside or
    after the close)."""
    rig = rigs.make()
    rig.fake.faults.reply_delay_by_command = {"modbuscreate": 0.3}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_modbus(lambda r: r.name == "modbuscreate", t0, 2.0, "the create in flight")
    rig.core.refuse_commands_for_shutdown()
    assert rig.core.release_end_effector(1.0) is True
    rig.fake.faults.reset()
    assert rig.masters() == 0, rig.fake.snapshot().modbus_masters
    time.sleep(0.5)
    assert rig.modbus_texts(t0) == ["ModbusCreate(127.0.0.1,60000,1,1)", "ModbusClose(0)"]
    assert rig.masters() == 0


def _rejected(rig: GripperRig, after_ns: int) -> list[Any]:
    return [
        e
        for e in rig.events_of("notice", after_ns)
        if e.data.get("code") == "end_effector_write_rejected"
    ]


def test_a_rejected_write_is_said_and_the_next_move_works(rigs: GripperRigs) -> None:
    """Ruling 130(e)/134(f): the gripper answering a write with an error: the `warning` notice
    `end_effector_write_rejected` with its words, for a move and for a force; nothing else
    fails (comms `ok`); the operator's next move is written and verified."""
    rig = ready(rigs)
    rig.fake.faults.error_id_by_command = {"setholdregs": -1}
    t0 = time.perf_counter_ns()
    assert rig.move(450).accepted
    wait_until(lambda: len(_rejected(rig, t0)) == 1, 2.0, "the move's notice")
    time.sleep(MOVE_MIN_INTERVAL_S)
    assert rig.set_force(40).accepted
    wait_until(lambda: len(_rejected(rig, t0)) == 2, 2.0, "the force's notice")
    rig.fake.faults.error_id_by_command = {}
    assert [(e.level, e.message) for e in _rejected(rig, t0)] == [
        (
            "warning",
            "The gripper refused the move to 450 per mille. " + _LOOK_FIRST,
        ),
        (
            "warning",
            "The gripper refused the force setting of 40 percent. " + _LOOK_FIRST,
        ),
    ]
    assert rig.ee().comms == "ok"
    t1 = time.perf_counter_ns()
    assert rig.move(300).accepted
    rig.wait_ee(lambda v: v.target_permille == 300, 2.0, "the next move verified")
    assert [write_target(w) for w in rig.writes(t1)] == [(259, 300)]


def test_a_target_register_outside_0_to_1000_is_no_value(rigs: GripperRigs) -> None:
    """Ruling 130(e) (R4A-N8)/134(f): register 259 reads 4000 at Connect (the fake's reply to
    that one read replaced): the Connect succeeds and the view's `target_permille` is None, not
    a converted number."""
    rig = rigs.make()
    faults = rig.fake.faults
    faults.reply_delay_by_command = {"getholdregs": 0.2}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_modbus(lambda r: r.text == "GetHoldRegs(0,259,1,U16)", t0, 3.0, "the 259 read")
    faults.raw_reply_by_command = {"getholdregs": b"0,{4000},GetHoldRegs(0,259,1,U16);"}
    rig.wait_modbus(lambda r: r.text == "GetHoldRegs(0,769,1,U16)", t0, 3.0, "the next read")
    faults.raw_reply_by_command = {}
    faults.reply_delay_by_command = {}
    rig.wait_ee(lambda v: not v.connecting, 3.0, "the Connect ended")
    view = rig.ee()
    assert (view.comms, view.target_permille) == ("ok", None), view
