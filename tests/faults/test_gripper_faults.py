"""T6.11 under faults (M6 section 8.3, criteria 7 to 9; section 13.2): the gripper silent during the
polls of an enabled session, the dashboard link lost or reset while the gripper is connected, the
arm powered off, the faults of the fake gripper during polling, homing and moving, and the delay a
Stop command meets behind a gripper exchange.

Black box: the core is driven by its commands only; what is observed is the snapshot, the event
bus and the fake robot's record of what arrived and when, its master slots and its gripper.

Specifications: `gripper.md` 3 to 9, `core.md` 4.4 and 7.3, M6 sections 2 and 8.3, `fake-robot.md`
9; BOARD.md rulings 3, 8, 19, 85, 86, 114(a), 117(a), 120(b), 123 and 124(b) (the bound of
criterion 9 revised: a Stop command waits at most 1.3 s behind a gripper exchange without the
reserved Stop connection, and not at all with it).

Every test ends with the fake robot's `gripper_forbidden_writes` at 0 (the `rigs` fixture).

Proven by breaking the product (M6 section 13.1; each change made in the working tree, run, seen
to fail and reverted, never committed): the docstrings of the tests concerned name the change.

Cost (measured): about 69 s of test time in the parallel pass (12 tests: the 20 rounds of
reconnect 27 s, the home that never finishes 15 s, the 10 s of quiet after a failure 11 s) and
about 22 s in the serial pass (11 tests). The T6.25 additions (ruling 134(e): a read in flight
when the dashboard link drops is a lost link, a reply timeout stays `failed`/`timeout`) add five
tests and about 12 s to the parallel pass.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.state_machine import CommandKind, RobotState
from backend.sim.records import ReceivedCommand
from tests.conftest import FakeRobotFactory
from tests.gripperutil import (
    GripperRig,
    GripperRigs,
    close_index,
    stays,
    write_target,
)
from tests.motionrig import clear_stop_until_accepted
from tests.support import wait_until


@pytest.fixture
def rigs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[GripperRigs]:
    made = GripperRigs(tmp_path, fake_robot_factory)
    yield made
    made.close()
    forbidden = made.forbidden_writes()
    assert all(count == 0 for count in forbidden.values()), (
        f"the fake gripper recorded forbidden writes: {forbidden}"
    )


def ready(rigs: GripperRigs, **kwargs: object) -> GripperRig:
    rig = rigs.make(**kwargs)  # type: ignore[arg-type]
    rig.connect()
    rig.home()
    return rig


def polling(rig: GripperRig) -> None:
    """Polls of register 512 are arriving (precondition)."""
    t = time.perf_counter_ns()
    rig.wait_modbus(lambda r: r.text.startswith("GetHoldRegs(") and ",512,3," in r.text, t, 2.0,
                    "a poll")  # fmt: skip


# -- criterion 7: the gripper silent during the polls of an enabled session ----------------------


def test_a_gripper_answering_errors_fails_after_three_polls_and_nothing_is_retried(
    rigs: GripperRigs,
) -> None:
    """Criterion 7, mode `error`: `failed` (`rejected`) after three rejected polls, one
    `ModbusClose`, the `comms_failed` event; then no Modbus command for 10 s although the fault
    was cleared at once; the session is not reset. `gripper_connect` is refused `state_refused`
    in ENABLED_IDLE and, after Disable, brings the gripper back to `ok`.

    Proven by breaking the product: the manager made to connect again by itself after a failure
    (`self._connect_requested_ns = self._clock_ns()` at the end of `_fail`) made it fail."""
    rig = ready(rigs)
    rig.enable()
    epoch = rig.snap().control.session_epoch
    polling(rig)
    t0 = time.perf_counter_ns()
    rig.fake.faults.gripper_silent = "error"
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    rig.fake.faults.gripper_silent = "off"
    t_failed = time.perf_counter_ns()
    view = rig.ee()
    assert view.reason == "rejected", view
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the master closed")
    texts = rig.modbus_texts(t0)
    polls = [t for t in texts if t == "GetHoldRegs(0,512,3,U16)"]
    assert len(polls) == 3, texts
    assert texts[-1] == "ModbusClose(0)", texts
    assert [e.data["reason"] for e in rig.ee_events("comms_failed", t0)] == ["rejected"]
    assert rig.masters() == 0
    stays(
        lambda: not rig.modbus(t_failed + 100_000_000), 10.0, "a Modbus command after the failure"
    )
    assert rig.snap().control.session_enabled is True
    assert rig.snap().control.session_epoch == epoch, "the session was reset"
    refused = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert (refused.accepted, refused.code) == (False, "state_refused")
    rig.disable()
    t1 = rig.connect()
    assert rig.modbus_texts(t1)[0] == "ModbusClose(0)", "the stale index is closed first"
    assert rig.ee().homed is True


def test_a_silent_gripper_during_the_polls_costs_the_link_once_and_the_session(
    rigs: GripperRigs,
) -> None:
    """Criterion 7, mode `timeout`: the poll never answered closes the dashboard connection after
    the reply timeout; the link drops once and recovers, the state is ENABLED_UNCLAIMED (the
    session was reset), the gripper `failed` with reason `timeout`, and no Modbus command follows
    the reconnect. A Connect with the fault still on costs the link again (the arm stays in
    ENABLED_UNCLAIMED, with no enabled session), and ends `failed` (`timeout`)."""
    rig = ready(rigs)
    rig.enable()
    polling(rig)
    connections = rig.snap().health.dashboard_connections
    t0 = time.perf_counter_ns()
    rig.fake.faults.gripper_silent = "timeout"
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    assert rig.ee().reason == "timeout"
    wait_until(
        lambda: (
            rig.snap().health.dashboard_connections == connections + 1
            and rig.snap().state is RobotState.ENABLED_UNCLAIMED
        ),
        8.0,
        "reconnected, the session reset",
    )
    t_back = time.perf_counter_ns()
    assert rig.snap().control.session_enabled is False
    assert [e.data["reason"] for e in rig.ee_events("comms_failed", t0)] == ["timeout"]
    stays(lambda: not rig.modbus(t_back), 1.5, "a Modbus command after the reconnect")
    assert rig.snap().health.dashboard_connections == connections + 1, "the link dropped again"
    t1 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
    rig.wait_ee(lambda v: not v.connecting, 8.0, "the Connect over")
    view = rig.ee()
    assert (view.comms, view.reason) == ("failed", "timeout"), view
    wait_until(
        lambda: (
            rig.snap().health.dashboard_connections == connections + 2
            and rig.snap().state is not RobotState.DISCONNECTED
        ),
        8.0,
        "the link lost and back again",
    )
    rig.wait_state(RobotState.ENABLED_UNCLAIMED)
    assert rig.snap().control.session_enabled is False
    texts = rig.modbus_texts(t1)
    assert texts[:2] == ["ModbusClose(0)", "ModbusCreate(127.0.0.1,60000,1,1)"], texts
    rig.fake.faults.gripper_silent = "off"


# -- criterion 8: reconnects, session resets, power ----------------------------------------------


def test_a_dashboard_reconnect_ends_the_connection_and_twenty_rounds_leak_no_master(
    rigs: GripperRigs,
) -> None:
    """Criterion 8 and ruling 117(a): a dashboard reconnect while connected gives
    `not_connected` (`link_lost`) and the `disconnected` event, and no Modbus command after the
    reconnect until `gripper_connect`, whose first exchange closes the old index. After 20 rounds
    of reconnect and Connect the fake controller holds exactly one master.

    Proven by breaking the product: the manager made to keep its master across a changed
    dashboard connection (the `link_lost` branch of `_watch` removed) made it fail (polls on the
    new connection with the old index)."""
    rig = rigs.make()
    rig.connect()
    for round_ in range(20):
        polling(rig)
        before = rig.ee()
        assert before.comms == "ok"
        t0 = rig.reconnect_dashboard()
        rig.wait_ee(lambda v: v.comms == "not_connected", 3.0, "not connected")
        assert rig.ee().reason == "link_lost"
        assert rig.ee_events("disconnected", t0)[0].data["reason"] == "link_lost"
        if round_ < 3:
            stays(lambda t=t0: not rig.modbus(t), 1.0, "a Modbus command after the reconnect")
        else:
            time.sleep(0.1)
            assert rig.modbus(t0) == [], rig.modbus_texts(t0)
        t1 = rig.connect()
        texts = rig.modbus_texts(t1)
        assert close_index(texts[0]) is not None, texts
        assert texts[1].startswith("ModbusCreate("), texts
        assert rig.masters() == 1, (round_, rig.fake.snapshot().modbus_masters)
    assert rig.masters() == 1


# -- ruling 134(e): an exchange whose connection closed under it is a lost link ------------------


def _drop_during_a_read(rig: GripperRig, after_ns: int, text: str) -> int:
    """Wait until the read `text` has reached the fake (its reply held), then drop the dashboard
    connection under it; returns the time just before the drop."""
    rig.wait_modbus(lambda r: r.text == text, after_ns, 3.0, f"{text} in flight")
    t_drop = time.perf_counter_ns()
    rig.fake.drop_connections("dashboard")
    return t_drop


def _assert_lost_not_failed(rig: GripperRig, t0: int) -> None:
    rig.wait_ee(lambda v: v.comms != "ok" and not v.connecting, 3.0, "the gripper link ended")
    view = rig.ee()
    assert (view.comms, view.reason) == ("not_connected", "link_lost"), view
    # the view is published before the manager's events are flushed: wait for the event
    wait_until(lambda: bool(rig.ee_events("disconnected", t0)), 2.0, "the disconnected event")
    whats = [(e.data["what"], e.data.get("reason")) for e in rig.ee_events(after_ns=t0)]
    assert ("disconnected", "link_lost") in whats, whats
    assert not any(what == "comms_failed" for what, _ in whats), whats


@pytest.mark.parametrize("during", ["poll", "connect", "home", "move"])
def test_a_read_in_flight_when_the_dashboard_link_drops_is_a_lost_link_never_a_timeout(
    rigs: GripperRigs, during: str
) -> None:
    """Ruling 134(e) (found 3 runs in 5 before it): a read whose reply the fake holds 0.3 s, the
    dashboard connection dropped under it: `not_connected` with `link_lost`, the `disconnected`
    event, never `failed`/`timeout`, in a poll, during a Connect (its first read), during a home
    (the home's first read; the home ends) and during a move (the write's read-back); nothing is
    sent after the reconnect, and the next Connect closes the old index first.

    Proven by breaking the product: `closed` mapped to `timeout` in `_classify` made every case
    fail (`failed`, `timeout`)."""
    rig = rigs.make()
    if during != "connect":
        rig.connect()
    if during == "move":
        rig.home()
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    rig.fake.faults.reply_delay_by_command = {"getholdregs": 0.3}
    if during == "poll":
        t_drop = _drop_during_a_read(rig, t0, "GetHoldRegs(0,512,3,U16)")
    elif during == "connect":
        assert rig.submit(CommandKind.GRIPPER_CONNECT).accepted
        t_drop = _drop_during_a_read(rig, t0, "GetHoldRegs(0,512,3,U16)")
    elif during == "home":
        assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
        rig.wait_modbus(lambda r: write_target(r.text) == (256, 1), t0, 3.0, "the home written")
        t_drop = _drop_during_a_read(rig, t0, "GetHoldRegs(0,256,1,U16)")
    else:
        assert rig.move(420).accepted
        rig.wait_modbus(lambda r: write_target(r.text) == (259, 420), t0, 3.0, "the move written")
        t_drop = _drop_during_a_read(rig, t0, "GetHoldRegs(0,259,1,U16)")
    rig.fake.faults.reply_delay_by_command = {}
    _assert_lost_not_failed(rig, t0)
    if during == "home":
        wait_until(lambda: bool(rig.ee_events("home_failed", t0)), 2.0, "the home's end")
        ends = [e.data.get("reason") for e in rig.ee_events("home_failed", t0)]
        assert ends == ["comms"], ends
        assert not rig.ee().homing
    wait_until(lambda: rig.snap().state is not RobotState.DISCONNECTED, 6.0, "links back")
    t_back = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t_back), 1.0, "a Modbus command after the reconnect")
    assert t_back > t_drop
    t1 = rig.connect()
    texts = rig.modbus_texts(t1)
    assert texts[0] == "ModbusClose(0)", texts
    assert texts[1].startswith("ModbusCreate("), texts


def test_a_reply_timeout_on_a_connection_that_stayed_open_is_still_failed_timeout(
    rigs: GripperRigs,
) -> None:
    """Ruling 134(e): the exchange's own failure stays its own: a poll never answered (the
    gripper silent, `timeout`) on a connection that stayed open until the reply timeout ends
    `failed` with `timeout`, never `link_lost`."""
    rig = rigs.make()
    rig.connect()
    polling(rig)
    t0 = time.perf_counter_ns()
    rig.fake.faults.gripper_silent = "timeout"
    rig.wait_ee(lambda v: v.comms != "ok", 4.0, "the gripper failed")
    rig.fake.faults.gripper_silent = "off"
    assert (rig.ee().comms, rig.ee().reason) == ("failed", "timeout")
    assert [e.data["reason"] for e in rig.ee_events("comms_failed", t0)] == ["timeout"]
    assert rig.ee_events("disconnected", t0) == []


def test_a_session_reset_with_the_link_up_keeps_the_master(rigs: GripperRigs) -> None:
    """Criterion 8: a session reset with the dashboard link up (an alarm; a Disable) sends no
    `ModbusClose` and no `ModbusCreate`; polling goes on with the same index."""
    rig = ready(rigs)
    rig.enable()
    t0 = time.perf_counter_ns()
    rig.fake.set_alarms(controller=[22])
    rig.wait_state(RobotState.ERROR)
    assert rig.snap().control.session_enabled is False
    polling(rig)
    rig.fake.set_alarms()
    assert rig.submit(CommandKind.CLEAR_ERROR).accepted
    rig.wait_no_operation()
    wait_until(lambda: rig.snap().state is not RobotState.ERROR, 5.0, "error cleared")
    if rig.snap().state is RobotState.ENABLED_UNCLAIMED or rig.snap().state is RobotState.DISABLED:
        pass
    rig.wait_at_rest()
    if rig.snap().state is RobotState.ENABLED_UNCLAIMED:
        rig.disable()
    rig.enable()
    rig.disable()
    polling(rig)
    names = {r.name for r in rig.modbus(t0)}
    assert names == {"getholdregs"}, names
    assert {t.split(",")[0] for t in rig.modbus_texts(t0)} == {"GetHoldRegs(0"}
    assert rig.ee().comms == "ok"
    assert rig.masters() == 1


def test_power_off_while_connected_closes_the_master_and_nothing_follows_power_on(
    rigs: GripperRigs,
) -> None:
    """Criterion 8: the arm powered off (fresh feedback shows mode 3) while connected: one
    `ModbusClose`, `not_connected` with reason `powered_off`, the `disconnected` event; nothing
    after Power on until `gripper_connect`."""
    rig = ready(rigs)
    t0 = time.perf_counter_ns()
    rig.fake.set_power(powered=False, enabled=False)
    rig.wait_state(RobotState.POWERED_OFF)
    rig.wait_ee(lambda v: v.comms == "not_connected", 3.0, "not connected")
    assert rig.ee().reason == "powered_off"
    assert rig.ee_events("disconnected", t0)[0].data["reason"] == "powered_off"
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the close")
    time.sleep(0.3)
    assert [r.text for r in rig.modbus(t0) if r.name != "getholdregs"] == ["ModbusClose(0)"]
    assert rig.masters() == 0
    t1 = time.perf_counter_ns()
    assert rig.submit(CommandKind.POWER_ON).accepted
    rig.wait_no_operation()
    rig.wait_state(RobotState.DISABLED)
    stays(lambda: not rig.modbus(t1), 1.5, "a Modbus command after Power on")
    t2 = rig.connect()
    assert rig.modbus_texts(t2)[0] in ("ModbusClose(0)", "ModbusCreate(127.0.0.1,60000,1,1)")


def test_power_off_seen_on_stale_feedback_keeps_the_master(rigs: GripperRigs) -> None:
    """Ruling 120(b): `powered` is false only on FRESH feedback. With the feedback silent (the
    feedback link lost, the controller's mode unknown) while the arm is powered off, no
    `ModbusClose` is sent and `comms` stays ok; once fresh feedback shows mode 3 the master is
    released (one `ModbusClose`, `powered_off`)."""
    rig = ready(rigs)
    polling(rig)
    t0 = time.perf_counter_ns()
    rig.fake.faults.feedback_silent = True
    rig.wait_state(RobotState.DISCONNECTED)
    rig.fake.set_power(powered=False, enabled=False)
    stays(
        lambda: (
            rig.ee().comms == "ok" and not [r for r in rig.modbus(t0) if r.name == "modbusclose"]
        ),
        1.0,
        "the master released on stale feedback",
    )
    rig.fake.faults.feedback_silent = False
    rig.wait_state(RobotState.POWERED_OFF, 8.0)
    rig.wait_ee(lambda v: v.comms == "not_connected", 3.0, "released on fresh feedback")
    assert rig.ee().reason == "powered_off"
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the close")
    assert [r.text for r in rig.modbus(t0) if r.name == "modbusclose"] == ["ModbusClose(0)"]


# -- the faults of the fake gripper during homing and moving --------------------------------------


@pytest.mark.parametrize(
    ("fault", "value", "reason"),
    [
        ("gripper_home_stops_at", 500, "no_end"),
        ("gripper_home_instant", True, "not_started"),
    ],
)
def test_a_home_fault_ends_the_home_with_its_reason(
    rigs: GripperRigs, fault: str, value: object, reason: str
) -> None:
    """gripper.md 7: a home that stops short of an end fails `no_end`; one that finishes before
    a read sees register 256 at 1 fails `not_started` (after 1.5 s). `comms` stays ok, `homed`
    false, no confirmation is stored and nothing but register 256 is written."""
    rig = rigs.make()
    rig.connect()
    setattr(rig.fake.faults, fault, value)
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    rig.wait_ee(lambda v: not v.homing, 5.0, "the home over")
    assert [e.data["reason"] for e in rig.ee_events("home_failed", t0)] == [reason]
    view = rig.ee()
    assert (view.comms, view.homed) == ("ok", False), view
    assert rig.confirmation() is None
    assert [write_target(w) for w in rig.writes(t0)] == [(256, 1)]
    rig.fake.faults.reset()


def test_a_home_that_never_finishes_ends_timeout(rigs: GripperRigs) -> None:
    """gripper.md 7 step 4: homing that never finishes fails `timeout` 15 s after the write (the
    provisional `HOME_TIMEOUT_S`); `comms` stays ok."""
    rig = rigs.make()
    rig.connect()
    rig.fake.faults.gripper_home_never_finishes = True
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    rig.wait_ee(lambda v: not v.homing, 17.0, "the home over")
    elapsed_s = (time.perf_counter_ns() - t0) / 1e9
    assert [e.data["reason"] for e in rig.ee_events("home_failed", t0)] == ["timeout"]
    assert 14.9 <= elapsed_s <= 16.0, elapsed_s
    assert rig.ee().comms == "ok"
    rig.fake.faults.reset()


def test_the_gripper_answering_errors_while_homing_ends_the_home_comms(rigs: GripperRigs) -> None:
    """gripper.md 7: `comms` turning `failed` during a home ends it with `home_failed`
    (`comms`); the master is closed and nothing is retried."""
    rig = rigs.make()
    rig.connect()
    rig.fake.faults.gripper_home_never_finishes = True
    rig.wait_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t0, 2.0, "the home's write")
    rig.fake.faults.gripper_silent = "error"
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    rig.fake.faults.reset()
    assert rig.ee().reason == "rejected"
    rig.wait_ee(lambda v: not v.homing, 2.0, "the home over")
    assert [e.data["reason"] for e in rig.ee_events("home_failed", t0)] == ["comms"]
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the close")
    t1 = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t1), 1.0, "a Modbus command after the failure")


def test_a_write_the_gripper_ignores_fails_write_not_verified_and_is_not_repeated(
    rigs: GripperRigs,
) -> None:
    """gripper.md 6: a write whose read-back differs (`gripper_write_ignored`) marks the gripper
    `failed` (`write_not_verified`, the message naming register, written and read values); the
    master is closed; the write is not repeated and nothing more is sent."""
    rig = ready(rigs)
    rig.fake.faults.gripper_write_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.move(300).accepted
    rig.wait_ee(lambda v: v.comms == "failed", 3.0, "failed")
    rig.fake.faults.reset()
    assert rig.ee().reason == "write_not_verified"
    failed = rig.ee_events("comms_failed", t0)[0]
    assert "register 259" in failed.message, failed.message
    assert "wrote 300" in failed.message, failed.message
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the close")
    assert [write_target(w) for w in rig.writes(t0)] == [(259, 300)]
    t1 = time.perf_counter_ns()
    stays(lambda: not rig.modbus(t1), 1.0, "a Modbus command after the failure")
    move = rig.move(300)
    assert (move.accepted, move.code) == (False, "end_effector_down")


def test_a_rejected_write_fails_after_three_rejections_and_is_not_repeated(
    rigs: GripperRigs,
) -> None:
    """gripper.md 4 and 6: the gripper answering errors when a move is written: the write is not
    repeated; after three rejected exchanges in a row the gripper is `failed` (`rejected`) and
    the master is closed."""
    rig = ready(rigs)
    rig.fake.faults.gripper_silent = "error"
    t0 = time.perf_counter_ns()
    assert rig.move(300).accepted
    rig.wait_ee(lambda v: v.comms == "failed", 5.0, "failed")
    rig.fake.faults.reset()
    assert rig.ee().reason == "rejected"
    rig.wait_modbus(lambda r: r.name == "modbusclose", t0, 2.0, "the close")
    assert len(rig.writes(t0)) == 1
    register_exchanges = [r for r in rig.modbus(t0) if r.name in ("getholdregs", "setholdregs")]
    assert len(register_exchanges) == 3, [r.text for r in register_exchanges]


# -- criterion 9 (ruling 124(b)): a Stop command behind a gripper exchange -----------------------


def _reserved_rig(rigs: GripperRigs) -> GripperRig:
    rig = rigs.make(robot_extra={"reserve_stop_connection": True})
    wait_until(
        lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2,
        6.0,
        "the reserved Stop connection",
    )
    return rig


def _reset_after(rig: GripperRig, after_ns: int, timeout_s: float = 4.0) -> ReceivedCommand:
    wait_until(
        lambda: any(r.name == "resetrobot" and r.time_ns > after_ns for r in rig.fake.received()),
        timeout_s,
        "ResetRobot()",
    )
    return next(r for r in rig.fake.received() if r.name == "resetrobot" and r.time_ns > after_ns)


def _servojs(rig: GripperRig, after_ns: int) -> list[ReceivedCommand]:
    return [
        r
        for r in rig.fake.received()
        if r.port == "motion" and r.name == "servoj" and r.time_ns > after_ns
    ]


@pytest.mark.serial  # a: ResetRobot() within 1.0 s (held 0.9 s) or 1.3 s of the latch
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
@pytest.mark.parametrize("held", ["reply_0.9s", "never"])
@pytest.mark.parametrize("moving", [False, True], ids=["at-rest", "jogging"])
def test_a_stop_command_behind_a_gripper_exchange(
    rigs: GripperRigs, reserved: bool, held: str, moving: bool
) -> None:
    """Criterion 9 as revised by ruling 124(b), measured on the fake robot's arrival times: a
    fault Stop (a `stop` built by the server, with a cause: its `ResetRobot()` is queued at the
    latch) while a poll is in flight whose reply the fake holds 0.9 s, or never gives (the
    gripper silent in mode `timeout`). Without the reserved Stop connection the `ResetRobot()`
    arrives within 1.0 s (held 0.9 s) or 1.3 s (never: the reply timeout of 1.0 s closes the
    connection and the command is written after the reconnect) of the latch; with it, within
    0.05 s. With a jog admitted while the poll was in flight, the fence still orders the reset
    after the last `ServoJ` (none after it), and with the reserved connection it arrives within
    one tick period plus 0.05 s.

    Proven by breaking the product: the reply timeout of the Modbus commands raised from 1.0 s
    to 2.0 s (`backend/robot/dashboard.py`, the per-command timeouts) made the cases "never"
    without the reserved connection fail (`ResetRobot()` 2.1 s after the latch)."""
    rig = _reserved_rig(rigs) if reserved else rigs.make()
    rig.connect()
    rig.enable()
    polling(rig)
    if held == "never":
        rig.fake.faults.gripper_silent = "timeout"
    else:
        rig.fake.faults.reply_delay_by_command = {"getholdregs": 0.9}
    t_mark = time.perf_counter_ns()
    poll = rig.wait_modbus(lambda r: r.name == "getholdregs", t_mark, 2.0, "a poll in flight")
    motion_id = None
    if moving:
        t_jog = time.perf_counter_ns()
        motion_id = rig.jog(1, 1)
        wait_until(lambda: len(_servojs(rig, t_jog)) >= 3, 2.0, "the jog streaming")
    else:
        time.sleep(0.05)
    t_stop = time.perf_counter_ns()
    assert poll.time_ns < t_stop
    assert rig.submit(CommandKind.STOP, origin="server", cause="halt_failed").accepted
    try:
        reset = _reset_after(rig, t_stop)
    finally:
        if motion_id is not None:
            rig.hold(motion_id, 0.0)
        rig.fake.faults.reply_delay_by_command = {}
        rig.fake.faults.gripper_silent = "off"
    delay_s = (reset.time_ns - t_stop) / 1e9
    if reserved:
        bound_s = 0.03 + 0.05 if moving else 0.05
    else:
        bound_s = 1.0 if held == "reply_0.9s" else 1.3
    print(f"STOP_DELAY reserved={reserved} held={held} moving={moving}: {delay_s * 1000:.1f} ms")
    assert delay_s <= bound_s, f"ResetRobot() {delay_s * 1000:.0f} ms after the latch"
    if moving:
        sent = _servojs(rig, t_mark)
        assert sent, "precondition: the jog streamed"
        assert sent[-1].time_ns < reset.time_ns
        time.sleep(0.3)
        assert _servojs(rig, reset.time_ns) == [], "a ServoJ after ResetRobot()"
    if held == "never":
        rig.wait_ee(lambda v: v.comms == "failed", 4.0, "the gripper failed")
        assert rig.ee().reason == "timeout"
        t_after = time.perf_counter_ns()
        stays(lambda: not rig.modbus(t_after), 1.0, "a Modbus command after the failure")


@pytest.mark.serial  # a: the Stop written within 1.3 s
@pytest.mark.parametrize(
    ("fault", "value"),
    [
        ("gripper_silent", "error"),
        ("gripper_write_ignored", True),
        ("gripper_home_never_finishes", True),
    ],
)
def test_a_stop_during_a_gripper_fault_is_written_promptly(
    rigs: GripperRigs, fault: str, value: object
) -> None:
    """Section 13.2: whatever the gripper fault during homing or a move, a Stop issued meanwhile
    is written within the bound of ruling 124(b) (1.3 s), nothing hangs, and the gripper ends
    `ok` or `failed` with a documented reason."""
    rig = ready(rigs)
    setattr(rig.fake.faults, fault, value)
    t0 = time.perf_counter_ns()
    if fault == "gripper_home_never_finishes":
        assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    else:
        assert rig.move(250).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t0, 2.0, "the write")
    t_stop = time.perf_counter_ns()
    assert rig.submit(CommandKind.STOP, origin="server", cause="halt_failed").accepted
    reset = _reset_after(rig, t_stop)
    delay_s = (reset.time_ns - t_stop) / 1e9
    assert delay_s <= 1.3, delay_s
    rig.fake.faults.reset()
    view = rig.ee()
    assert view.comms in ("ok", "failed")
    if view.comms == "failed":
        assert view.reason in ("rejected", "write_not_verified", "timeout"), view
    # Clear Stop once the sequence is at rest. It may be refused `stop_in_progress` for a while
    # (rulings 114(a) and 127(f), (g)): while the fault's `ResetRobot()` is owed or its exchange
    # has not ended (at most its 2.0 s reply timeout), and while a `DisableRobot()` of the
    # sequence is outstanding (at most 1.5 s after its claim); never for another reason.
    # Measured (ruling 134(g), 5 runs in 30 on `main`): one refusal a few ms after `at_rest`,
    # with `ResetRobot()` received by the fake and its reply not yet back; no `DisableRobot()`.
    wait_until(lambda: rig.stop_event("at_rest", t_stop) is not None, 8.0, "at rest")
    tries = clear_stop_until_accepted(rig, 2.0 + 1.5 + 0.5)  # type: ignore[arg-type]
    assert tries.codes() <= {"stop_in_progress"}, tries.refused
    rig.wait_no_operation()
    wait_until(lambda: not rig.snap().control.stop.latched, 3.0, "latch cleared")
