"""T6.25 tests, BOARD.md rulings 130(a), 130(c) and 134(a), 134(d): what reaches the gripper around
a Stop, a motion and the shutdown, through `RobotCore` on the fake robot with its gripper, black
box (the fake's record of what arrived, on which connection, and when).

- Ruling 134(a): a register job carries the numbers of the facts the manager built it on (the Stop
  latch, the dashboard connection, the stream); a WRITE whose latch or stream number is no longer
  the present one is never written, and no exchange goes out on another connection than the one
  its facts named. Shown with the write waiting in the queue behind a held reply (Stop set and
  Clear Stop accepted meanwhile), and with the manager's thread stalled between its facts and
  the put (across a Stop set and cleared, a dashboard reconnect and a whole short jog). A READ
  is not held back by a latch.
- Ruling 134(d): a stream admitted or the shutdown begun does to the gripper what a latch does: a
  waiting move or force is discarded, a move is cut between its force and position writes, a
  Home not yet written ends `home_failed`/`not_started` with nothing written; a write already
  sent is read back after the motion; a Home whose first write went out is followed to its end
  after the motion, its time limits standing still while the motion blocks the reads.

The stall between the facts and the put cannot be produced from outside: the tests that need it
wrap the manager's `facts` callable (the core's own, passed through unchanged) and hold the
manager's thread just after it returned, as `test_gripper.py`'s one-cycle test does; reaching
inside the core this way is allowed by ruling 112(d) as the orchestrator extended it (T6.18 C2,
and the T6.25 tests brief).

"Nothing is written for 3 s" is a bounded wait by nature; each test has one.

Proven by breaking the product (each change made in the working tree, run, seen to fail and
reverted, never committed; the report of T6.25-tests lists them): the numbers check before a
register write removed (`_register_numbers_hold_locked` in `_run_register_job`); the facts'
numbers replaced by the present ones when a job is put (`_register_exchange`); the discard at a
stream's admission removed (`_watch`).

Tests that measure real time are `serial` (ruling 82). Cost (measured): about 60 s in the serial
pass (12 tests). T6.28 adds ruling 137(a), a write queued before the shutdown's first act (about
6 s; the shutdown clause of the register refusal removed made it fail).
"""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from backend.core.end_effector import EndEffectorFacts
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import FakeRobotFactory
from tests.gotoutil import finished_plan, place, plan_goto, run_plan, teach, wait_view_at
from tests.gripperutil import (
    MOVE_MIN_INTERVAL_S,
    GripperRig,
    GripperRigs,
    gripper_fake,
    stays,
    write_target,
)
from tests.motionutil import START
from tests.support import wait_until

QUIET_S = 3.0  # "nothing is written then and for 3 s after"
HELD_S = 1.0  # a GetErrorID() reply the fake holds: the main dashboard connection is busy


@pytest.fixture
def rigs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[GripperRigs]:
    made = GripperRigs(tmp_path, fake_robot_factory)
    yield made
    made.close()
    forbidden = made.forbidden_writes()
    assert all(count == 0 for count in forbidden.values()), (
        f"the fake gripper recorded forbidden writes: {forbidden}"
    )


def ready(rigs: GripperRigs, *, enable: bool = False, **kwargs: Any) -> GripperRig:
    rig = rigs.make(**kwargs)
    rig.connect()
    rig.home()
    if enable:
        rig.enable()
    return rig


def written(rig: GripperRig, after_ns: int) -> list[tuple[int, int] | None]:
    return [write_target(text) for text in rig.writes(after_ns)]


def no_write_for(rig: GripperRig, after_ns: int, what: str, seconds: float = QUIET_S) -> None:
    stays(lambda: rig.writes(after_ns) == [], seconds, f"a gripper write {what}")


def queued_write(rig: GripperRig) -> bool:
    return any(j.command.startswith("SetHoldRegs") for j in rig.core.job_queue.pending())


def hold_main_connection(rig: GripperRig) -> int:
    """Just after a poll of the gripper has ended, a `GetErrorID()` whose reply the fake holds
    `HELD_S`: the next gripper exchange waits in the queue. Returns the time before it."""
    t = time.perf_counter_ns()
    rig.wait_modbus(lambda r: ",512,3," in r.text, t, 2.0, "a poll")
    time.sleep(0.03)  # its reply
    rig.fake.faults.reply_delay_by_command = {"geterrorid": HELD_S}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.REFRESH_ALARMS).accepted
    wait_until(
        lambda: any(r.name == "geterrorid" and r.time_ns > t0 for r in rig.fake.received()),
        1.0,
        "the held GetErrorID() written",
    )
    return t0


class FactsGate:
    """Ruling 112(d): the manager's `facts` callable wrapped so that, once armed, the manager's
    thread stops just after it has read the core's facts (the numbers its next job is built on)
    and before it puts that job, until released. The facts are passed through unchanged."""

    def __init__(self, rig: GripperRig) -> None:
        manager = rig.core._ee_manager  # ruling 112(d): see the module docstring
        assert manager is not None
        self._manager = manager
        self._inner = manager._facts
        self._armed = False
        self._gate = threading.Event()
        self._gate.set()
        self.entered = threading.Event()
        manager._facts = self

    def __call__(self) -> EndEffectorFacts:
        facts: EndEffectorFacts = self._inner()
        if self._armed:
            self._armed = False
            self.entered.set()
            self._gate.wait(10.0)
        return facts

    def arm(self) -> None:
        self.entered.clear()
        self._gate.clear()
        self._armed = True

    def release(self) -> None:
        self._gate.set()


@pytest.fixture
def gates() -> Iterator[list[FactsGate]]:
    made: list[FactsGate] = []
    yield made
    for gate in made:
        gate.release()


# -- ruling 134(a): a write queued before Stop is not written after Clear Stop --------------------


@pytest.mark.serial  # a: Stop and Clear Stop inside the 1.0 s of a held reply
def test_a_write_queued_behind_a_held_reply_is_not_written_after_stop_and_clear_stop(
    rigs: GripperRigs,
) -> None:
    """Ruling 130(a)/134(a): a position write queued while the main connection waits for a held
    reply; Stop latched (the arm at rest) and Clear Stop accepted while it waits: when the reply
    comes, the write is not written, then and for 3 s after. The next move is written.

    Proven by breaking the product: the numbers check removed from `_run_register_job` made it
    fail (the write went out after Clear Stop, about 1 s after the move)."""
    rig = ready(rigs)
    t0 = hold_main_connection(rig)
    assert rig.move(321).accepted
    wait_until(lambda: queued_write(rig), 0.5, "the write queued behind the held reply")
    assert rig.stop().accepted
    rig.clear_stop()
    t_clear = time.perf_counter_ns()
    assert queued_write(rig), "precondition: Clear Stop accepted while the write still waits"
    assert (t_clear - t0) / 1e9 < HELD_S
    rig.fake.faults.reply_delay_by_command = {}
    no_write_for(rig, t0, "after Clear Stop", HELD_S + QUIET_S)
    assert rig.fake.snapshot().gripper_reference != 321
    t1 = time.perf_counter_ns()
    assert rig.move(654).accepted
    rig.wait_modbus(lambda r: r.name == "setholdregs", t1, 2.0, "the next move written")
    assert written(rig, t1) == [(259, 654)]


def test_a_write_that_went_out_before_stop_and_clear_stop_is_read_back(
    rigs: GripperRigs,
) -> None:
    """Ruling 123(b) still holds with 134(a): a position write already written (its reply held
    0.4 s) when Stop is latched and cleared is followed by its read-back, verified, and by no
    other write; polls go on under the latch at rest (a read is not held back by a latch)."""
    rig = ready(rigs)
    rig.fake.faults.reply_delay_by_command = {"setholdregs": 0.4}
    t0 = time.perf_counter_ns()
    assert rig.move(650).accepted
    write = rig.wait_modbus(lambda r: r.name == "setholdregs", t0, 2.0, "the write on its way")
    t_stop = time.perf_counter_ns()
    assert rig.stop().accepted
    wait_until(lambda: rig.stop_event("at_rest", t_stop) is not None, 2.0, "at rest")
    t_rest = time.perf_counter_ns()
    rig.wait_modbus(lambda r: ",512,3," in r.text, t_rest, 2.0, "a poll under the latch at rest")
    assert rig.snap().control.stop.latched
    rig.clear_stop()
    rig.fake.faults.reply_delay_by_command = {}
    readback = rig.wait_modbus(
        lambda r: r.text == "GetHoldRegs(0,259,1,U16)", write.time_ns, 3.0, "the read-back"
    )
    assert readback.time_ns > write.time_ns
    rig.wait_ee(lambda v: v.target_permille == 650, 2.0, "the verified target")
    assert rig.ee().comms == "ok"
    no_write_for(rig, write.time_ns, "other than the one sent", 1.0)


# -- ruling 134(a): a stall of the manager between its facts and the put --------------------------


def test_a_stall_between_the_facts_and_the_put_across_stop_and_clear_stop_writes_nothing(
    rigs: GripperRigs, gates: list[FactsGate]
) -> None:
    """Ruling 134(a) (measured before it: the write out 519 ms after the move): the manager's
    thread holds the facts it read when the move arrived while Stop is latched and Clear Stop
    accepted; let go, it builds the write on those facts: never written, then and for 3 s.

    Proven by breaking the product: the facts' numbers replaced by the present ones in
    `_register_exchange` made it fail (the write went out on release)."""
    rig = ready(rigs)
    gate = FactsGate(rig)
    gates.append(gate)
    time.sleep(MOVE_MIN_INTERVAL_S)
    gate.arm()
    t0 = time.perf_counter_ns()
    assert rig.move(222).accepted
    assert gate.entered.wait(3.0), "the manager's thread reached its facts"
    assert rig.stop().accepted
    rig.clear_stop()
    assert not rig.snap().control.stop.latched
    gate.release()
    no_write_for(rig, t0, "built on the facts before Stop")
    assert rig.ee().comms == "ok"


def test_a_stall_between_the_facts_and_the_put_across_a_whole_jog_writes_nothing(
    rigs: GripperRigs, gates: list[FactsGate]
) -> None:
    """Ruling 134(a) and (d): the same stall across a whole short jog (admitted, held 0.2 s,
    ended): the write built on the facts before the jog is never written, then and for 3 s.

    Proven by breaking the product: the facts' numbers replaced by the present ones in
    `_register_exchange` made it fail."""
    rig = ready(rigs, enable=True)
    gate = FactsGate(rig)
    gates.append(gate)
    time.sleep(MOVE_MIN_INTERVAL_S)
    gate.arm()
    t0 = time.perf_counter_ns()
    assert rig.move(444).accepted
    assert gate.entered.wait(3.0), "the manager's thread reached its facts"
    rig.jog_for(0.2)
    gate.release()
    no_write_for(rig, t0, "built on the facts before the jog")


def test_a_stall_across_a_dashboard_reconnect_sends_nothing_on_the_new_connection(
    rigs: GripperRigs, gates: list[FactsGate]
) -> None:
    """Ruling 130(a) (R4A-N3) and 134(a): the manager's thread holds the facts it read when a
    move arrived while the dashboard link drops and comes back (a new connection); let go, the
    exchange it then makes (the move's write to index 0, a master of the old connection) is not
    written: no Modbus command of any kind reaches the fake after the drop; the gripper is
    `not_connected`, `link_lost`.

    Proven by breaking the product: the facts' numbers replaced by the present ones in
    `_register_exchange` made it fail (the write went out on the new connection)."""
    rig = ready(rigs)
    gate = FactsGate(rig)
    gates.append(gate)
    time.sleep(MOVE_MIN_INTERVAL_S)
    gate.arm()
    assert rig.move(222).accepted
    assert gate.entered.wait(3.0), "the manager's thread reached its facts"
    t_drop = rig.reconnect_dashboard()
    gate.release()
    rig.wait_ee(lambda v: v.comms != "ok", 2.0, "the lost link seen")
    assert (rig.ee().comms, rig.ee().reason) == ("not_connected", "link_lost")
    stays(lambda: rig.modbus(t_drop) == [], 1.5, "a Modbus command on the new connection")
    whats = [(e.data["what"], e.data.get("reason")) for e in rig.ee_events(after_ns=t_drop)]
    assert ("disconnected", "link_lost") in whats, whats


# -- ruling 134(d): a stream admitted does to the gripper what a latch does ----------------------


def _plan_step(rig: GripperRig) -> str:
    plan_id = secrets.token_urlsafe(24)
    result = rig.submit(
        CommandKind.PLAN_STEP,
        plan_id=plan_id,
        frame="base",
        axis="z",
        direction=1,
        step=10.0,
        client_id="tab-a",
    )
    assert result.accepted, result
    wait_until(
        lambda: (rig.core.plan(plan_id) or {}).get("status") in ("ready", "refused"), 10.0, "plan"
    )
    plan = rig.core.plan(plan_id)
    assert plan is not None
    assert plan["status"] == "ready", plan
    return plan_id


def _goto_plan(rig: GripperRig) -> str:
    point = teach(rig.rig, (START[0] + 10.0, *START[1:]))
    place(rig.rig, START)
    wait_view_at(rig.rig, START)
    rig.enable()
    plan_id = "g-" + secrets.token_hex(6)
    planned = plan_goto(rig.rig, point, "joint", plan_id=plan_id, client_id="tab-a", robot_id="r0")
    assert planned.accepted, planned
    assert finished_plan(rig.rig, plan_id)["status"] == "ready"
    return plan_id


def _start_motion(rig: GripperRig, kind: str, plan_id: str | None) -> str:
    if kind == "jog":
        return rig.jog(1, 1)
    assert plan_id is not None
    if kind == "step":
        motion_id = f"s-{secrets.token_hex(6)}"
        result = rig.submit(
            CommandKind.RUN_PLAN,
            motion_id=motion_id,
            plan_id=plan_id,
            effective_ns=time.perf_counter_ns(),
            late=False,
            plan_ok=True,
        )
        assert result.accepted, result
        return motion_id
    result, motion_id = run_plan(rig.rig, plan_id, client_id="tab-a")
    assert result.accepted, result
    return motion_id


@pytest.mark.parametrize("kind", ["jog", "step", "goto"])
def test_a_waiting_move_is_discarded_when_a_motion_is_admitted(
    rigs: GripperRigs, kind: str
) -> None:
    """Ruling 130(c)/134(d): move A written, move B waiting in the slot (inside the 0.25 s
    spacing) when a jog, a Cartesian step or a go-to is admitted: B is never written, neither
    when the motion ends nor for 3 s after; A was read back.

    Proven by breaking the product: the discard at a stream's admission removed (the
    `stream_number` branch of `_watch`) made it fail (B written when the motion ended)."""
    if kind == "goto":
        rig = rigs.make()
        rig.connect()
        rig.home()
        plan_id: str | None = _goto_plan(rig)
    else:
        rig = ready(rigs, enable=True)
        plan_id = _plan_step(rig) if kind == "step" else None
    t0 = time.perf_counter_ns()
    assert rig.move(300).accepted
    rig.wait_modbus(lambda r: write_target(r.text) == (259, 300), t0, 2.0, "A written")
    assert rig.move(800).accepted  # B waits for the spacing
    motion_id = _start_motion(rig, kind, plan_id)
    rig.hold(motion_id, 0.5 if kind == "jog" else 8.0)
    t_end = time.perf_counter_ns()
    no_write_for(rig, t_end, "after the motion")
    assert written(rig, t0) == [(259, 300)], written(rig, t0)
    assert any(r.text == "GetHoldRegs(0,259,1,U16)" for r in rig.modbus(t0))


def test_a_waiting_force_is_discarded_and_the_write_in_flight_is_read_back_after_the_jog(
    rigs: GripperRigs,
) -> None:
    """Ruling 134(d) and 123(b): a move's position write in flight (reply held 0.15 s), a force
    waiting behind it, a jog admitted: the force is never written (then and 3 s after the jog);
    the position write is read back after the jog has ended, verified."""
    rig = ready(rigs, enable=True)
    rig.fake.faults.reply_delay_by_command = {"setholdregs": 0.15}
    t0 = time.perf_counter_ns()
    assert rig.move(400).accepted
    rig.wait_modbus(lambda r: write_target(r.text) == (259, 400), t0, 2.0, "the move written")
    assert rig.set_force(77).accepted
    motion_id = rig.jog(1, 1)
    released = rig.hold(motion_id, 1.0)
    rig.fake.faults.reply_delay_by_command = {}
    t_end = time.perf_counter_ns()
    no_write_for(rig, t_end, "after the jog")
    assert written(rig, t0) == [(259, 400)], written(rig, t0)
    readbacks = [r for r in rig.modbus(t0) if r.text == "GetHoldRegs(0,259,1,U16)"]
    assert readbacks, "the write in flight was never read back"
    assert readbacks[0].time_ns > released
    assert rig.ee().target_permille == 400


def test_a_move_cut_between_its_force_and_its_position_write_by_a_jog(rigs: GripperRigs) -> None:
    """Ruling 134(d): a move with a new force: the force written (reply held 0.15 s), a jog
    admitted before the position write: the position is never written; the force is read back
    after the jog."""
    rig = ready(rigs, enable=True)
    rig.fake.faults.reply_delay_by_command = {"setholdregs": 0.15}
    t0 = time.perf_counter_ns()
    assert rig.move(600, 33).accepted
    rig.wait_modbus(lambda r: write_target(r.text) == (257, 33), t0, 2.0, "the force written")
    motion_id = rig.jog(1, 1)
    released = rig.hold(motion_id, 1.0)
    rig.fake.faults.reply_delay_by_command = {}
    t_end = time.perf_counter_ns()
    no_write_for(rig, t_end, "after the jog")
    assert written(rig, t0) == [(257, 33)], written(rig, t0)
    readbacks = [r for r in rig.modbus(t0) if r.text == "GetHoldRegs(0,257,1,U16)"]
    assert readbacks, "the force written was never read back"
    assert readbacks[0].time_ns > released
    assert rig.fake.snapshot().gripper_reference != 600


def test_a_waiting_move_is_discarded_when_the_shutdown_begins(rigs: GripperRigs) -> None:
    """Ruling 130(c)/134(d): move B waiting in the slot when the shutdown's first act tells the
    unit to refuse commands: B is never written (then and for 3 s)."""
    rig = ready(rigs)
    t0 = time.perf_counter_ns()
    assert rig.move(300).accepted
    first = rig.wait_modbus(lambda r: write_target(r.text) == (259, 300), t0, 2.0, "A written")
    assert rig.move(900).accepted
    rig.core.refuse_commands_for_shutdown()
    no_write_for(rig, first.time_ns, "after the shutdown began", QUIET_S)
    assert written(rig, t0) == [(259, 300)], written(rig, t0)


@pytest.mark.serial  # a: the first act inside the 1.0 s of a held reply
def test_a_write_queued_before_the_shutdowns_first_act_is_never_written(rigs: GripperRigs) -> None:
    """Ruling 137(a) (RR-A-M1): the gripper connected and homed, holding an object; the main
    dashboard connection held by a `GetErrorID()` whose reply the fake holds 1.0 s; a move to
    open (1000) accepted and its write waiting in the queue, the manager's thread blocked in
    that very exchange. Then the shutdown's first act, made by calling the unit's public
    `refuse_commands_for_shutdown()` directly, at an exact instant the whole runtime cannot
    give (ruling 112(d)'s allowance; the runtime's own shutdown is
    `test_shutdown_commands.py::test_a_gripper_write_queued_before_the_shutdown_is_never_written`).
    When the held reply comes, the write is not written, then or for 3 s after; reads still go
    (`GetHoldRegs` after the reply); the shutdown's own `ModbusClose` (step 5,
    `release_end_effector`) goes; the object stays held and `gripper_writes_total` is unchanged
    from the instant of the first act.

    Proven by breaking the product: the shutdown clause of `_register_refusal_locked` removed
    (`if write and self._shutting_down`) made it fail (the write went out when the held reply
    came, 1.0 s after the first act)."""
    rig = ready(rigs)
    rig.fake.set_gripper_object(500)
    assert rig.move(0).accepted
    wait_until(lambda: rig.fake.snapshot().gripper_state == 2, 5.0, "the object caught")
    rig.wait_ee(lambda v: v.grasp == "holding", 3.0, "the core sees the object held")
    t0 = hold_main_connection(rig)
    held = rig.fake.received()
    held_reply_ns = next(
        r.time_ns for r in held if r.name == "geterrorid" and r.time_ns > t0
    ) + int(HELD_S * 1e9)
    assert rig.move(1000).accepted
    wait_until(lambda: queued_write(rig), 0.5, "the write queued behind the held reply")
    writes_before = rig.gripper_writes()
    t_cut = time.perf_counter_ns()
    rig.core.refuse_commands_for_shutdown()
    assert queued_write(rig), "precondition: the write still waits at the first act"
    assert t_cut < held_reply_ns, "precondition: the reply still held at the first act"
    rig.fake.faults.reply_delay_by_command = {}
    rig.wait_modbus(lambda r: r.name == "getholdregs", held_reply_ns, 3.0, "a read after it")
    no_write_for(rig, t_cut, "after the shutdown's first act", HELD_S + QUIET_S)
    t_release = time.perf_counter_ns()
    assert rig.core.release_end_effector(2.0)
    rig.wait_modbus(lambda r: r.name == "modbusclose", t_release, 2.0, "the shutdown's ModbusClose")
    assert rig.writes(t_cut) == []
    assert rig.gripper_writes() == writes_before
    assert rig.fake.snapshot().gripper_state == 2, "the object was let go"


@pytest.mark.parametrize("what", ["jog", "shutdown"])
def test_a_home_not_yet_written_ends_not_started_at_a_motion_and_at_the_shutdown(
    rigs: GripperRigs, what: str
) -> None:
    """Ruling 134(d): Home accepted while a poll is in flight (its reply held 0.25 s), so its
    write of register 256 has not gone out, then a jog admitted (or the shutdown begun): the home
    ends `home_failed` with `not_started`, and register 256 is never written (3 s)."""
    rig = rigs.make()
    rig.connect()
    if what == "jog":
        rig.enable()
    rig.fake.faults.reply_delay_by_command = {"getholdregs": 0.25}
    t0 = time.perf_counter_ns()
    rig.wait_modbus(lambda r: r.name == "getholdregs", t0, 2.0, "a poll in flight")
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    if what == "jog":
        motion_id = rig.jog(1, 1)
        rig.hold(motion_id, 0.5)
    else:
        rig.core.refuse_commands_for_shutdown()
    rig.fake.faults.reply_delay_by_command = {}
    rig.wait_ee(lambda v: not v.homing, 3.0, "the home ended")
    ends = [
        (e.data["what"], e.data.get("reason"))
        for e in rig.ee_events(after_ns=t0)
        if e.data["what"] in ("homed", "home_failed")
    ]
    assert ends == [("home_failed", "not_started")], ends
    no_write_for(rig, t0, "of the home")


@pytest.mark.serial  # a: no read within 0.05 s before the jog's end
def test_a_home_whose_write_went_out_ends_homed_after_a_two_second_jog(rigs: GripperRigs) -> None:
    """Ruling 134(d) and (f), gripper.md 7: the home's write of register 256 out (reply held
    0.1 s), a 2 s jog admitted before its first read: the home is followed by reads after the
    jog and ends `homed`; its start limit (1.5 s) does not run while the jog blocks the reads.
    The fake homes in 3 s here (time scale 0.5), so it is still homing when the reads resume."""
    rig = rigs.make(fake_config=gripper_fake(time_scale=0.5))
    rig.connect(8.0)
    rig.enable()
    rig.fake.faults.reply_delay_by_command = {"setholdregs": 0.1}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True).accepted
    write = rig.wait_modbus(lambda r: write_target(r.text) == (256, 1), t0, 2.0, "home written")
    motion_id = rig.jog(1, 1)
    released = rig.hold(motion_id, 2.0)
    rig.fake.faults.reply_delay_by_command = {}
    assert (released - write.time_ns) / 1e9 >= 1.9, "precondition: the jog lasted 2 s"
    rig.wait_ee(lambda v: not v.homing, 10.0, "the home ended")
    ends = [
        (e.data["what"], e.data.get("reason"))
        for e in rig.ee_events(after_ns=t0)
        if e.data["what"] in ("homed", "home_failed")
    ]
    assert ends == [("homed", None)], ends
    first_read = next(r for r in rig.modbus(write.time_ns) if r.name == "getholdregs")
    assert first_read.time_ns > released - int(0.05e9), "a read during the jog"
    assert rig.snap().state is RobotState.ENABLED_IDLE
