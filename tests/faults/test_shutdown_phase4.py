"""Shutdown steps 3 and 5 with a real arm possibly in a person's hands (M6 section 9.4, T6.16).

`session.md` 10.1: step 3 leaves drag mode THIS server started (`drag_stop`, origin `shutdown`,
then a wait of `DRAG_STOP_BUDGET_S` for `drag_status == 0`), started together with step 2's
halt; a robot whose drag mode is still on gets `stop` with cause `drag_stop_failed` (origin
`server`), and its step 4 lasts until 3.5 s after the request so that the Stop sequence's own
`DisableRobot()` (3.0 s with the provisional times) is carried out; the other robots are not
delayed. Step 5 releases the gripper's Modbus master (`ModbusClose` of the index held, nothing
when none is held), with no register write. The whole sequence has 4.0 s, the cap on every step.

Black box (M6 13.1): a real `ServerRuntime` on fake robots, shut down as the existing shutdown
tests do it, judged by the fake robot's own record of what arrived and when, its `snapshot()`,
the events, the server's log and the time the shutdown took (`tests/shutdownutil.py`). Real
time throughout: the serial pass (BOARD.md ruling 82).

M6 13.1 adds no case of reaching inside the core (ruling 112(d)), so "an exception in one
robot's step" is not provoked here; the black-box neighbour is tested instead: one robot that
answers nothing at all does not keep another from its steps 3, 4 and 5. One test only watches
the manager read its facts (`FactsReads`, T7.16j), passing them through unchanged, so that its
scene reaches the rule it proves.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from backend.core.end_effector import EndEffectorFacts
from backend.core.state_machine import RobotState
from backend.session.phase_lock import PhaseRecord, write_phase_lock
from backend.sim import FakeRobot
from tests.conftest import ServerFactory
from tests.dragutil import DragRig
from tests.serverutil import ServerRig, stop_server
from tests.shutdownutil import (
    DISABLE_BUDGET_S,
    DRAG,
    DRAG_FAILED_EXIT_S,
    DRAG_FAILED_STEP4_UNTIL_S,
    DRAG_STOP_BUDGET_S,
    GRIPPER,
    LIMITS,
    RELEASE_BUDGET_S,
    RESERVED,
    RUNG_TOL_S,
    STEP_TOL_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    THREADS_BUDGET_S,
    Exit,
    after,
    assert_inside_total,
    commands,
    connect_gripper,
    first,
    hold_object,
    masters_held,
    modbus,
    names,
    robot_rigs,
    runtime_on,
    shut_down,
    timeline,
)
from tests.stopcarryutil import STOP_CLASS, connection_kinds, reserved_violations
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: the exit inside the 4.0 s total, each step inside its budget

AT_ONCE_S = 0.1  # "at once": the shutdown thread's first pass plus one job on the dashboard
TIMES: list[str] = []  # measured times, printed with -s by the last test of the module


def note(text: str) -> None:
    TIMES.append(text)


@pytest.fixture
def logs(caplog: pytest.LogCaptureFixture) -> pytest.LogCaptureFixture:
    caplog.set_level(logging.INFO)
    return caplog


@pytest.fixture
def restarts() -> Iterator[list[ServerRig]]:
    started: list[ServerRig] = []
    yield started
    for rig in started:
        stop_server(rig)


def errors_about_drag(logs: pytest.LogCaptureFixture, robot_id: str) -> list[str]:
    return [
        r.getMessage()
        for r in logs.records
        if r.levelno >= logging.ERROR and robot_id in r.getMessage() and "drag" in r.getMessage()
    ]


def latches(rig: DragRig, exit_: Exit) -> list[tuple[str, str, float]]:
    """`(cause, phase, seconds after the request)` of every Stop latched after the request."""
    return [
        (str(e.data["cause"]), str(e.data["phase"]), round(exit_.at_s(e.t_ns), 3))
        for e in rig.latches(exit_.t_request_ns)
        if e.robot_id == rig.robot_id  # one event bus for every robot of the server
    ]


class FactsReads:
    """The end-effector manager's `facts` callable wrapped, passed through unchanged, so that the
    test can see the manager read the core's facts with the dashboard link up.

    Why it reaches inside (T7.16j; the allowance of ruling 112(d) as T6.18 C2 and the T6.25 tests
    brief extended it to this callable, as `test_gripper.py` and `test_gripper_stop_window.py`
    use it): every gripper exchange carries the dashboard connection number of the manager's last
    read of the facts and is refused `unsent` when that is no longer the present one (ruling
    130(a)). The manager's thread starts with the core's links, so its first read can come before
    the dashboard connection is made (connection number 0); with Connect gripper never pressed it
    then sleeps 1.0 s (`_IDLE_WAKE_S`) and nothing public wakes it without a Modbus command. A
    shutdown inside that second finds the manager's numbers older than the link. Measured on the
    broken product of B056 (T7.16j): every miss had the release's `ModbusClose(0)` refused for
    its connection number (numbers 0, present 1), every catch had numbers 1."""

    def __init__(self, rig: DragRig) -> None:
        manager = rig.core._ee_manager  # T7.16j: see the docstring
        assert manager is not None, "the robot has no end-effector manager"
        self._inner = manager._facts
        self.link_up_reads = 0
        manager._facts = self

    def __call__(self) -> EndEffectorFacts:
        facts: EndEffectorFacts = self._inner()
        if facts.link_up:
            self.link_up_reads += 1
        return facts

    def wait_link_up(self, timeout_s: float = 3.0) -> None:
        """Until the manager has read the facts with the link up (its idle wake is 1.0 s)."""
        wait_until(lambda: self.link_up_reads > 0, timeout_s, "the manager's read with the link up")


def start_drag_of_ours(server: ServerRig, rig: DragRig) -> None:
    rig.enable()
    server.runtime.registry.touch_attendance()  # the unattended rule is 10 s away
    rig.start_drag()
    assert rig.fake.snapshot().dragging, "precondition: the fake arm is in drag mode"


# -- step 3: drag mode of ours ---------------------------------------------------------------------


def test_drag_mode_of_ours_is_left_with_one_stop_drag_and_then_the_arm_is_disabled(
    server_factory: ServerFactory, logs: pytest.LogCaptureFixture
) -> None:
    """Criterion (1): `StopDrag()` then `DisableRobot()`, in that order, exactly one of each; the
    arm ends disabled and out of drag mode, nothing latched, inside the total.

    Proven by breaking the product: step 3 skipped (`_leave_drag_all` submitting nothing for
    any robot) AND step 4's second look (ruling 129(a): `again` in `_disable_all`) switched off
    made it fail: nothing at all was sent. (Step 3 skipped alone is covered by the second look,
    which sends the `StopDrag()` instead.)"""
    server = server_factory(robots=1, serve=False, robot_extra=LIMITS)
    (rig,) = robot_rigs(server)
    start_drag_of_ours(server, rig)
    exit_ = shut_down(server)
    sent = commands(rig.fake, exit_.t_request_ns)
    note(f"drag ours: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}")
    assert names(sent) == ["stopdrag", "disablerobot"], timeline(rig.fake, exit_)
    assert exit_.at_s(sent[0].time_ns) <= AT_ONCE_S, timeline(rig.fake, exit_)
    snap = rig.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), snap
    assert latches(rig, exit_) == [], "the shutdown latched Stop for a drag mode that ended"
    assert not errors_about_drag(logs, "r0")
    assert_inside_total(exit_)


@pytest.mark.parametrize("session_enabled", [False, True], ids=["disabled", "enabled"])
def test_drag_mode_not_ours_is_left_alone(
    server_factory: ServerFactory, session_enabled: bool
) -> None:
    """Drag mode begun on the controller (`set_dragging`), not by this server: step 3 is only
    for `drag_ours`, and step 4 never disables from EXTERNAL_CONTROL (`session.md` 10.1). So
    nothing is sent at all, no Stop is latched, and the arm stays as it was."""
    server = server_factory(robots=1, serve=False, robot_extra=LIMITS)
    (rig,) = robot_rigs(server)
    if session_enabled:
        rig.enable()
    else:
        rig.wait_core_at_rest()
    rig.fake.set_dragging(True)
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    assert not rig.snap().control.drag_ours, "precondition: drag mode is not ours"
    exit_ = shut_down(server)
    note(f"drag not ours ({session_enabled=}): exit {exit_.total_s:.3f} s")
    assert commands(rig.fake, exit_.t_request_ns) == [], timeline(rig.fake, exit_)
    assert latches(rig, exit_) == []
    snap = rig.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (session_enabled, True), snap
    assert_inside_total(exit_)


def test_without_the_drag_grant_nothing_drag_related_is_sent_at_exit(
    server_factory: ServerFactory, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A robot that is not simulated, Phase 2 passed (Phase 3's capabilities, not `drag`), shown
    in drag mode: neither drag command reaches it in the whole run, the shutdown included, and
    no Stop is latched for it (the phase lock, M6 section 1).

    Proven by breaking the product: step 3 latching Stop for every robot whose drag mode is not
    ours made it fail on the latch, nothing drag-related being sent (the core's grant held);
    with, in addition, `drag` taken as granted in the core (`self._drag` without the grant), it
    failed on `StopDrag()` received."""
    monkeypatch.setenv("CR3_ROBOT_LOCK_PATH", str(tmp_path / "robot.lock"))
    data_dir = tmp_path / "server0" / "data"
    data_dir.mkdir(parents=True)
    write_phase_lock(data_dir, [PhaseRecord("r0", "127.0.0.1", 2, ())])
    server = server_factory(robots=1, serve=False, simulated=False, robot_extra=LIMITS)
    (rig,) = robot_rigs(server)
    rig.enable()
    refused = rig.drag_start()
    assert (refused.accepted, refused.code) == (False, "phase_locked"), refused
    rig.fake.set_dragging(True)
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    exit_ = shut_down(server)
    note(f"no drag grant: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}")
    assert [n for n in names(after(rig.fake, 0)) if n in DRAG] == []
    assert latches(rig, exit_) == []
    assert commands(rig.fake, exit_.t_request_ns) == [], timeline(rig.fake, exit_)
    assert_inside_total(exit_)


# -- step 3: drag mode that does not end -----------------------------------------------------------


def test_a_stop_drag_the_controller_ignores_latches_drag_stop_failed_and_the_arm_ends_disabled(
    server_factory: ServerFactory,
) -> None:
    """Criterion (2), `stop_drag_ignored` on r0 (drag mode of ours), r1 enabled and idle.

    After step 3's 0.5 s, Stop is latched on r0 with cause `drag_stop_failed` at the planned-stop
    rung (only a stop the server built carries a cause, ruling 114(b); a failed `drag_stop`
    operation would latch only at its 3 s); its sequence sends `StopDrag()` at the latch,
    one more `StopDrag()` once that one was answered and drag mode is still on (rulings 134(b) and
    135(a)), `ResetRobot()` `STOP_PLANNED_TIMEOUT_S` later and `DisableRobot()`
    `STOP_RESET_TIMEOUT_S` after that (2.0 s and 3.0 s after the request), exactly one
    `DisableRobot()` (ruling 127(g)), all before the exit, which ends inside 4.5 s. r1 is not
    delayed: disabled within its own 1.5 s.

    Proven by breaking the product: the latch of step 3 removed (`_latch_server_stop(...,
    "drag_stop_failed")` not called) made it fail: the only latch came 3.0 s after the request,
    from the `drag_stop` operation's own timeout."""
    server = server_factory(robots=2, serve=False, robot_extra=LIMITS)
    r0, r1 = robot_rigs(server)
    r1.enable()
    start_drag_of_ours(server, r0)
    r0.fake.faults.stop_drag_ignored = True
    exit_ = shut_down(server)
    note(
        f"StopDrag ignored: exit {exit_.total_s:.3f} s; r0 {timeline(r0.fake, exit_)}; latches "
        f"{latches(r0, exit_)}; r1 {timeline(r1.fake, exit_)}"
    )
    found = latches(r0, exit_)
    assert len(found) == 1, found
    cause, phase, at_s = found[0]
    assert (cause, phase) == ("drag_stop_failed", "planned_stop"), found
    assert DRAG_STOP_BUDGET_S <= at_s <= DRAG_STOP_BUDGET_S + RUNG_TOL_S, found
    sent = commands(r0.fake, exit_.t_request_ns)
    # The StopDrag() commands specified (ruling 134(b), motion.md 12): step 3's at once; the
    # latch's at the latch; and, the controller having ANSWERED it and drag mode still on in
    # fresh feedback, one more in this run of the sequence (ruling 135(a)), within the rung
    # tolerance of the latch. No other: the reset and disable rungs end drag mode before rest.
    assert names(sent) == [
        "stopdrag",
        "stopdrag",
        "stopdrag",
        "resetrobot",
        "disablerobot",
    ], timeline(r0.fake, exit_)
    step3, sequence, again, reset, disable = (exit_.at_s(r.time_ns) for r in sent)
    assert step3 <= AT_ONCE_S, timeline(r0.fake, exit_)
    assert abs(sequence - at_s) <= RUNG_TOL_S, timeline(r0.fake, exit_)
    assert sequence < again <= at_s + RUNG_TOL_S, timeline(r0.fake, exit_)
    assert abs(reset - (at_s + STOP_PLANNED_TIMEOUT_S)) <= RUNG_TOL_S, timeline(r0.fake, exit_)
    expected_s = at_s + STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S
    assert abs(disable - expected_s) <= RUNG_TOL_S, timeline(r0.fake, exit_)
    snap = r0.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), snap
    disabled = first(r1.fake, "disablerobot", exit_.t_request_ns)
    assert exit_.at_s(disabled.time_ns) <= DISABLE_BUDGET_S, timeline(r1.fake, exit_)
    assert r1.fake.snapshot().enabled is False
    assert latches(r1, exit_) == []
    assert exit_.total_s <= DRAG_FAILED_EXIT_S, exit_.total_s
    assert_inside_total(exit_)


@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved-stop"])
def test_a_stop_drag_that_is_never_answered_keeps_the_exit_inside_the_total(
    server_factory: ServerFactory, logs: pytest.LogCaptureFixture, reserved: bool
) -> None:
    """Criterion (4) for step 3: `StopDrag()` never answered (`silent_commands`). The exit stays
    inside the total, and, as the arm may be left in drag mode, the log says so at ERROR
    (`session.md` 10.1).

    One connection (M6 19.7 criterion 6, unchanged from ruling 126(c)): the Stop sequence's
    commands wait behind the unanswered one; `StopDrag()` twice, no `ResetRobot()`, no
    `DisableRobot()`, the arm left enabled and in drag mode, the `ERROR` line.

    With the reserved Stop connection (M6 19.7 criterion 5, BOARD.md ruling 127; `session.md`
    10.1), from the request: the Stop-class and drag commands that arrive are exactly
    `stopdrag` (main, by 0.1), `stopdrag` (reserved, at the latch ± 0.1), `resetrobot` (main, at
    2.2 ± 0.15: both connections waited for a `StopDrag()` answer until then), `disablerobot`
    (at the latch + 2.5 ± 0.1); the arm is disabled and out of drag mode at exit; the reserved
    connection carried nothing but `RobotMode()` and Stop commands (criterion 17).

    Proven by breaking the product: the total raised to 6.0 s (`SHUTDOWN_BUDGET_S`) AND step 4's
    end for a robot whose drag mode did not end raised to 6.0 s (`DRAG_FAILED_DISABLE_UNTIL_S`)
    made it fail (the exit took longer than 4.3 s). (The total alone is missed: the exit then
    ends at step 4's own end, 3.5 s.)"""
    extra = {**LIMITS, **(RESERVED if reserved else {})}
    server = server_factory(robots=1, serve=False, robot_extra=extra)
    (rig,) = robot_rigs(server)
    if reserved:
        wait_until(lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2, 6.0, "reserved")
    start_drag_of_ours(server, rig)
    rig.fake.faults.silent_commands = frozenset({"stopdrag"})
    exit_ = shut_down(server)
    snap = rig.fake.snapshot()
    note(
        f"StopDrag never answered ({'reserved' if reserved else 'one connection'}): exit "
        f"{exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}; latches {latches(rig, exit_)}; "
        f"at exit enabled={snap.enabled} dragging={snap.dragging}"
    )
    assert_inside_total(exit_)
    assert exit_.at_s(first(rig.fake, "stopdrag", exit_.t_request_ns).time_ns) <= AT_ONCE_S
    assert [c for c, _, _ in latches(rig, exit_)][:1] == ["drag_stop_failed"]
    if snap.dragging:
        assert errors_about_drag(logs, "r0"), "the arm was left in drag mode without an ERROR"
    sent = commands(rig.fake, exit_.t_request_ns)
    if not reserved:
        # Pinned (measured): StopDrag() waits 2.0 s for its reply, the link is then lost and
        # reconnected (2.2 s), the Stop sequence's StopDrag() goes again on the new connection
        # and is not answered either; ResetRobot() and DisableRobot() are never sent. The arm
        # is left enabled and in drag mode.
        assert "resetrobot" not in names(sent)
        assert "disablerobot" not in names(sent)
        assert (snap.enabled, snap.dragging) == (True, True), snap
    else:
        # M6 19.7 criterion 5 (BOARD.md ruling 127): the drag_stop operation's StopDrag() holds
        # the main connection until its reply timeout (2.0 s; up again at 2.2 s), the Stop
        # sequence's StopDrag() goes on the reserved connection at the latch and is not answered
        # either; the reset rung's ResetRobot() is written on the main connection when it is up
        # again (0.2 s late), the disable rung's DisableRobot() on time.
        kinds = connection_kinds(rig.fake.received(), True)
        carried = [
            (r.name, kinds[r.connection_id], exit_.at_s(r.time_ns))
            for r in after(rig.fake, exit_.t_request_ns)
            if r.name in STOP_CLASS | DRAG
        ]
        latch_s = latches(rig, exit_)[0][2]
        assert [n for n, _, _ in carried] == [
            "stopdrag",
            "stopdrag",
            "resetrobot",
            "disablerobot",
        ], carried
        assert [k for _, k, _ in carried[:3]] == ["main", "reserved", "main"], carried
        step3_s, sequence_s, reset_s, disable_s = (at for _, _, at in carried)
        assert step3_s <= AT_ONCE_S, carried
        assert abs(sequence_s - latch_s) <= RUNG_TOL_S, (latch_s, carried)
        assert abs(reset_s - 2.2) <= 0.15, carried
        expected_s = latch_s + STOP_PLANNED_TIMEOUT_S + STOP_RESET_TIMEOUT_S
        assert abs(disable_s - expected_s) <= RUNG_TOL_S, (latch_s, carried)
        assert (snap.enabled, snap.dragging) == (False, False), snap
        assert not reserved_violations(rig.fake.received(), True)


@pytest.mark.parametrize("delay_s", [0.3, 1.0], ids=["starts-in-step-3", "starts-after-step-3"])
def test_a_drag_start_still_pending_at_the_request_does_not_leave_the_arm_in_drag_mode(
    server_factory: ServerFactory, delay_s: float
) -> None:
    """`drag_start` accepted (drag mode is ours from acceptance, `core.md` 7.4) and the
    controller still starting it (`start_drag_delay_s`) when the shutdown is requested, drag
    mode beginning inside step 3's 0.5 s or after it: the arm is not left in drag mode by the
    exit, it ends disabled, and the exit is inside the total."""
    server = server_factory(robots=1, serve=False, robot_extra=LIMITS)
    (rig,) = robot_rigs(server)
    rig.enable()
    server.runtime.registry.touch_attendance()
    rig.wait_core_at_rest()
    rig.fake.faults.start_drag_delay_s = delay_s * 20.0  # at the fake's time scale of 20
    result = rig.drag_start()
    assert result.accepted, result
    assert not rig.fake.snapshot().dragging, "precondition: the start is still pending"
    exit_ = shut_down(server)
    snap = rig.fake.snapshot()
    note(
        f"drag_start pending ({delay_s} s): exit {exit_.total_s:.3f} s; "
        f"{timeline(rig.fake, exit_)}; latches {latches(rig, exit_)}; at exit "
        f"enabled={snap.enabled} dragging={snap.dragging}"
    )
    time.sleep(delay_s)  # past the pending start's own time: it must not begin after the exit
    assert rig.fake.snapshot().dragging is False, timeline(rig.fake, exit_)
    assert snap.enabled is False, timeline(rig.fake, exit_)
    assert_inside_total(exit_)


def test_the_halt_of_step_2_and_the_drag_stop_of_step_3_run_together(
    server_factory: ServerFactory,
) -> None:
    """A jog on r0 (slow, so that its halt is short) and drag mode of ours on r1: r1's
    `StopDrag()` goes at once, before r0's halt has ended the motion, and both arms are disabled
    as soon as the later of the two has ended (step 4 follows steps 2 and 3), well before either
    step's budget: neither waits for the other's budget."""
    server = server_factory(robots=2, serve=False, robot_extra=LIMITS)
    r0, r1 = robot_rigs(server)
    r0.enable()
    r0.set_speed(0.1)
    start_drag_of_ours(server, r1)
    motion_id, result = r0.jog(1, 1)
    assert result.accepted, result
    try:
        r0.wait_fake_moving(1)
        time.sleep(0.2)
        exit_ = shut_down(server)
    finally:
        r0.stop_heartbeats()
    end = r0.wait_motion_end(motion_id, 1.0)
    stop_drag = first(r1.fake, "stopdrag", exit_.t_request_ns)
    disables = [first(f, "disablerobot", exit_.t_request_ns) for f in (r0.fake, r1.fake)]
    note(
        f"jog + drag: exit {exit_.total_s:.3f} s; r0 motion ended {exit_.at_s(end.t_ns):.3f} s "
        f"({end.data['end_reason']}); r0 {timeline(r0.fake, exit_)}; r1 {timeline(r1.fake, exit_)}"
    )
    assert end.data["end_reason"] in ("halted", "connection_closed"), end.data
    assert exit_.at_s(stop_drag.time_ns) <= AT_ONCE_S
    assert stop_drag.time_ns < end.t_ns, "r1's StopDrag() waited for r0's halt"
    for record in disables:
        assert record.time_ns <= end.t_ns + AT_ONCE_S * 1e9, timeline(r0.fake, exit_)
        assert exit_.at_s(record.time_ns) < DRAG_STOP_BUDGET_S, timeline(r0.fake, exit_)
    for rig in (r0, r1):
        snap = rig.fake.snapshot()
        assert (snap.enabled, snap.dragging) == (False, False), snap
    assert latches(r0, exit_) == []
    assert latches(r1, exit_) == []
    assert_inside_total(exit_)


# -- step 5: the gripper's Modbus master -----------------------------------------------------------


def test_a_connected_gripper_holding_an_object_gets_one_close_and_no_write(
    server_factory: ServerFactory,
) -> None:
    """Criteria (3) and (5): exactly one `ModbusClose`, of the index held, after the disable
    (step 5 follows step 4); no register write at exit (`gripper_writes_total` unchanged,
    `gripper_forbidden_writes` 0); no master left allocated; the object still held.

    Proven by breaking the product: `release_end_effector` returning True without the manager's
    release made it fail (no `ModbusClose`); the release sending `SetHoldRegs` of the open
    position instead of its close made it fail (`SetHoldRegs(0,259,1,{1000},U16)` at exit)."""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    connect_gripper(rig)
    hold_object(rig)
    rig.enable()
    before = rig.fake.snapshot()
    held = [i for i, taken in enumerate(before.modbus_masters) if taken]
    assert len(held) == 1, before.modbus_masters
    exit_ = shut_down(server)
    after_ = rig.fake.snapshot()
    sent = [r for r in modbus(rig.fake, exit_.t_request_ns) if r.name != "getholdregs"]
    note(f"gripper held: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}")
    assert [r.text for r in sent] == [f"ModbusClose({held[0]})"], timeline(rig.fake, exit_)
    disable = first(rig.fake, "disablerobot", exit_.t_request_ns)
    assert disable.time_ns < sent[0].time_ns, "the master was released before the disable"
    assert after_.gripper_writes_total == before.gripper_writes_total
    assert after_.gripper_forbidden_writes == 0
    assert masters_held(rig.fake) == 0, after_.modbus_masters
    assert after_.gripper_state == 2, after_.gripper_state  # still holding
    assert after_.gripper_object_permille == 500
    assert after_.gripper_opening_permille == before.gripper_opening_permille
    assert after_.enabled is False
    assert_inside_total(exit_)


def test_a_gripper_that_was_never_connected_receives_no_modbus_command_ever(
    server_factory: ServerFactory,
) -> None:
    """Ruling 117(a): configured, granted, the arm enabled and disabled at exit, Connect gripper
    never pressed: not one Modbus command of any kind in the whole run, the exit included.

    The shutdown is requested only once the manager has read the core's facts with the dashboard
    link up (`FactsReads`, see there for why): before that read, any close the release would
    send is refused unsent by the connection number of ruling 130(a), so the scene would not
    reach the rule it proves.

    Proven by breaking the product: the manager's release closing index 0 when it holds none
    (`self._pending_close or 0`) made it fail (`ModbusClose(0)` at exit). T7.16j: before the wait
    for that read the break was missed in about one run of four (the close refused `unsent` on
    the connection number of the manager's only read, made before the link was up)."""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    rig.enable()
    FactsReads(rig).wait_link_up()
    exit_ = shut_down(server)
    note(f"gripper never connected: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}")
    assert modbus(rig.fake, 0) == [], [r.text for r in modbus(rig.fake, 0)]
    assert rig.fake.snapshot().enabled is False
    assert_inside_total(exit_)


def test_a_close_that_is_never_answered_is_given_up_inside_its_budget(
    server_factory: ServerFactory, logs: pytest.LogCaptureFixture
) -> None:
    """Criterion (4) for step 5: `ModbusClose` never answered. Step 5 gives up within its 0.3 s
    and the exit is not delayed beyond the budgets of steps 5 and 6 after it: at most
    0.3 + 0.5 s after the close was sent, and inside the total.

    FAILS against T6.16 as merged (reported): step 5 gives up at 0.30 s as it should, but step 6
    then waits about 0.7 s more for the robot's dashboard thread, which is still waiting for the
    abandoned close's reply (its 1.0 s reply timeout); the exit takes 1.0 s, and step 6's
    overrun of its 0.5 s is not logged."""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    connect_gripper(rig)
    rig.fake.faults.silent_commands = frozenset({"modbusclose"})
    exit_ = shut_down(server)
    close = first(rig.fake, "modbusclose", exit_.t_request_ns)
    note(
        f"ModbusClose never answered: exit {exit_.total_s:.3f} s; close sent "
        f"{exit_.at_s(close.time_ns):.3f} s; log "
        f"{[(r.levelname, r.getMessage()) for r in logs.records if r.name.startswith('cr3.api')]}"
    )
    assert len(modbus(rig.fake, exit_.t_request_ns)) == 1, timeline(rig.fake, exit_)
    assert_inside_total(exit_)
    bound_s = exit_.at_s(close.time_ns) + RELEASE_BUDGET_S + THREADS_BUDGET_S
    assert exit_.total_s <= bound_s + STEP_TOL_S, (
        f"the exit took {exit_.total_s:.3f} s; the close went at {exit_.at_s(close.time_ns):.3f}"
        f" s, so steps 5 and 6 together took {exit_.total_s - exit_.at_s(close.time_ns):.3f} s "
        f"(budgets {RELEASE_BUDGET_S} + {THREADS_BUDGET_S} s)"
    )


@pytest.mark.parametrize("mode", ["error", "timeout"])
def test_a_silent_gripper_at_exit_costs_no_write_and_no_overrun(
    server_factory: ServerFactory, mode: str
) -> None:
    """The gripper stops answering (`gripper_silent`) just before the request, the arm enabled:
    no register write, the arm disabled, at most one `ModbusClose` (and when the master is
    freed, it was by that close), inside the total."""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    connect_gripper(rig)
    rig.enable()
    writes = rig.fake.snapshot().gripper_writes_total
    rig.fake.faults.gripper_silent = mode
    exit_ = shut_down(server)
    snap = rig.fake.snapshot()
    closes = [r for r in modbus(rig.fake, exit_.t_request_ns) if r.name == "modbusclose"]
    note(
        f"gripper silent ({mode}): exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}; "
        f"masters {snap.modbus_masters}"
    )
    assert snap.gripper_writes_total == writes
    assert "setholdregs" not in names(after(rig.fake, exit_.t_request_ns))
    assert snap.gripper_forbidden_writes == 0
    assert len(closes) <= 1, timeline(rig.fake, exit_)
    assert masters_held(rig.fake) == (0 if closes else 1), snap.modbus_masters
    assert snap.enabled is False
    assert_inside_total(exit_)


def test_a_poll_in_flight_at_the_request_does_not_stretch_the_exit(
    server_factory: ServerFactory,
) -> None:
    """A gripper poll that will never be answered is on the dashboard connection when the
    shutdown is requested (`gripper_silent` `timeout`): the disable still reaches the arm within
    step 4's budget, nothing is written, and the exit is inside the total. (No reserved Stop
    connection: the disable waits behind the poll, ruling 124(b).)"""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    connect_gripper(rig)
    rig.enable()
    writes = rig.fake.snapshot().gripper_writes_total
    t_fault = time.perf_counter_ns()
    rig.fake.faults.gripper_silent = "timeout"
    wait_until(lambda: "getholdregs" in names(after(rig.fake, t_fault)), 3.0, "a poll on the fake")
    exit_ = shut_down(server)
    snap = rig.fake.snapshot()
    note(
        f"poll in flight: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}; masters "
        f"{snap.modbus_masters}"
    )
    disable = first(rig.fake, "disablerobot", exit_.t_request_ns)
    assert exit_.at_s(disable.time_ns) <= DISABLE_BUDGET_S, timeline(rig.fake, exit_)
    assert snap.enabled is False
    assert snap.gripper_writes_total == writes
    assert masters_held(rig.fake) <= 1
    assert_inside_total(exit_)


def test_with_disable_closes_connection_at_most_one_master_stays_and_the_next_start_connects(
    server_factory: ServerFactory, tmp_path: Path, restarts: list[ServerRig]
) -> None:
    """Criterion (3), second half: the controller closes the dashboard connection on
    `DisableRobot()` (`disable_closes_connection`), so the release may not be sendable: at most
    one master stays allocated, and the next server run on the same controller still reaches
    `comms` ok with Connect gripper (whose cleanup frees what it must, `gripper.md` 3)."""
    server = server_factory(robots=1, serve=False, robot_extra={**LIMITS, **GRIPPER})
    (rig,) = robot_rigs(server)
    connect_gripper(rig)
    rig.enable()
    rig.fake.faults.disable_closes_connection = True
    exit_ = shut_down(server)
    left = masters_held(rig.fake)
    note(
        f"disable closes connection: exit {exit_.total_s:.3f} s; {timeline(rig.fake, exit_)}; "
        f"masters left {rig.fake.snapshot().modbus_masters}"
    )
    assert left <= 1, rig.fake.snapshot().modbus_masters
    assert rig.fake.snapshot().enabled is False
    assert_inside_total(exit_)
    rig.fake.faults.disable_closes_connection = False
    fake: FakeRobot = rig.fake
    second = runtime_on(tmp_path / "next", [fake], {**LIMITS, **GRIPPER})
    restarts.append(second)
    (again,) = robot_rigs_on(second, fake)
    connect_gripper(again)
    exit_ = shut_down(second)
    assert masters_held(fake) <= left, fake.snapshot().modbus_masters  # its own master freed


def robot_rigs_on(server: ServerRig, fake: FakeRobot) -> list[DragRig]:
    """`robot_rigs` for a run whose rig does not own its fake robot (`runtime_on`)."""
    server.fakes = [fake]
    try:
        return robot_rigs(server)
    finally:
        server.fakes = []  # the first run's fixture stops the fake robot


def test_a_gripper_release_does_not_wait_for_another_robots_lengthened_step_4(
    server_factory: ServerFactory,
) -> None:
    """Ruling 129(k): r0 in drag mode of ours whose `StopDrag()` the controller ignores (its
    step 4 lasts until 3.5 s after the request), r1 enabled with a connected gripper. r1's
    `ModbusClose` arrives within a second of the request, after r1's own disable, not when r0's
    step 4 ends; r0 still ends disabled, and the exit is inside its bound.

    Proven by breaking the product (T6.21 tests): step 5 run only after every robot's step 4
    (`_release_modbus_all` with every robot once all were joined) made it fail: r1's
    `ModbusClose` at about 3.5 s."""
    server = server_factory(robots=2, serve=False, robot_extra={**LIMITS, **GRIPPER})
    r0, r1 = robot_rigs(server)
    connect_gripper(r1)
    r1.enable()
    start_drag_of_ours(server, r0)
    r0.fake.faults.stop_drag_ignored = True
    exit_ = shut_down(server)
    note(
        f"release beside a lengthened step 4: exit {exit_.total_s:.3f} s; r0 "
        f"{timeline(r0.fake, exit_)}; r1 {timeline(r1.fake, exit_)}"
    )
    close = first(r1.fake, "modbusclose", exit_.t_request_ns)
    disable = first(r1.fake, "disablerobot", exit_.t_request_ns)
    assert disable.time_ns < close.time_ns, timeline(r1.fake, exit_)
    assert exit_.at_s(close.time_ns) <= 1.0, timeline(r1.fake, exit_)
    assert masters_held(r1.fake) == 0, r1.fake.snapshot().modbus_masters
    r0_disable = first(r0.fake, "disablerobot", exit_.t_request_ns)
    assert exit_.at_s(r0_disable.time_ns) >= DRAG_STOP_BUDGET_S + STOP_PLANNED_TIMEOUT_S
    for rig in (r0, r1):
        snap = rig.fake.snapshot()
        assert (snap.enabled, snap.dragging) == (False, False), snap
    assert exit_.total_s <= DRAG_FAILED_EXIT_S, exit_.total_s


# -- the whole sequence ----------------------------------------------------------------------------


def test_the_whole_sequence_in_the_order_of_session_md(server_factory: ServerFactory) -> None:
    """A jog on r0, drag mode of ours on r1, a connected gripper on r2 (all three configured with
    a gripper, only r2's connected), every arm enabled. `session.md` 10.1 orders: steps 2 and 3
    together (r0's halt, r1's `StopDrag()` at once), then step 4 (every disable), then step 5
    (r2's `ModbusClose`, after every disable), then step 6 (the robot threads stopped and their
    sockets closed). Nothing is latched; no Modbus command reaches r0 or r1; inside the total."""
    server = server_factory(robots=3, serve=False, robot_extra={**LIMITS, **GRIPPER})
    r0, r1, r2 = robot_rigs(server)
    connect_gripper(r2)
    r2.enable()
    r0.enable()
    start_drag_of_ours(server, r1)
    motion_id, result = r0.jog(1, 1)
    assert result.accepted, result
    try:
        r0.wait_fake_moving(1)
        time.sleep(0.2)
        exit_ = shut_down(server)
    finally:
        r0.stop_heartbeats()
    end = r0.wait_motion_end(motion_id, 1.0)
    note(
        f"everything at once: exit {exit_.total_s:.3f} s; r0 motion ended "
        f"{exit_.at_s(end.t_ns):.3f} s; r0 {timeline(r0.fake, exit_)}; r1 "
        f"{timeline(r1.fake, exit_)}; r2 {timeline(r2.fake, exit_)}"
    )
    stop_drag = first(r1.fake, "stopdrag", exit_.t_request_ns)
    disables = [first(r.fake, "disablerobot", exit_.t_request_ns) for r in (r0, r1, r2)]
    close = first(r2.fake, "modbusclose", exit_.t_request_ns)
    # steps 2 and 3 together
    assert end.data["end_reason"] in ("halted", "connection_closed"), end.data
    assert exit_.at_s(stop_drag.time_ns) <= AT_ONCE_S
    assert stop_drag.time_ns < end.t_ns, "step 3 waited for step 2"
    # then step 4
    assert end.t_ns < disables[0].time_ns
    assert stop_drag.time_ns < disables[1].time_ns
    # then step 5, after every disable
    assert all(d.time_ns < close.time_ns for d in disables), "step 5 began before step 4 ended"
    # then step 6: nothing more; the sockets closed
    late = [r for rig in (r0, r1, r2) for r in commands(rig.fake, close.time_ns + 1)]
    assert late == [], [(r.name, exit_.at_s(r.time_ns)) for r in late]
    for rig in (r0, r1, r2):
        wait_until(
            lambda f=rig.fake: f.snapshot().connections_open["dashboard"] == 0,
            1.0,
            "every dashboard connection closed",
        )
        snap = rig.fake.snapshot()
        assert (snap.enabled, snap.dragging) == (False, False), snap
        assert latches(rig, exit_) == []
    assert modbus(r0.fake, 0) == []
    assert modbus(r1.fake, 0) == []
    assert masters_held(r2.fake) == 0
    assert_inside_total(exit_)


def test_a_robot_that_answers_nothing_does_not_keep_another_from_its_steps(
    server_factory: ServerFactory,
) -> None:
    """r0 enabled and then silent on its dashboard port (every command unanswered); r1 in drag
    mode of ours with a connected gripper. r1 still gets its `StopDrag()` at once, its disable
    within step 4's budget, and its `ModbusClose` (step 5 after step 4, which r0 holds open for
    its whole 1.5 s); the exit is inside the total."""
    server = server_factory(robots=2, serve=False, robot_extra={**LIMITS, **GRIPPER})
    r0, r1 = robot_rigs(server)
    r0.enable()
    connect_gripper(r1)
    start_drag_of_ours(server, r1)
    r0.fake.faults.silent_commands = frozenset({"*"})
    exit_ = shut_down(server)
    note(
        f"r0 silent, r1 drag + gripper: exit {exit_.total_s:.3f} s; r0 "
        f"{timeline(r0.fake, exit_)}; r1 {timeline(r1.fake, exit_)}"
    )
    sent = commands(r1.fake, exit_.t_request_ns)
    assert [n for n in names(sent) if n != "getholdregs"] == [
        "stopdrag",
        "disablerobot",
        "modbusclose",
    ], timeline(r1.fake, exit_)
    assert exit_.at_s(sent[0].time_ns) <= AT_ONCE_S
    disable = first(r1.fake, "disablerobot", exit_.t_request_ns)
    assert exit_.at_s(disable.time_ns) <= DRAG_STOP_BUDGET_S, timeline(r1.fake, exit_)
    snap = r1.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), snap
    assert masters_held(r1.fake) == 0, snap.modbus_masters
    assert_inside_total(exit_)


def test_zz_measured_times() -> None:
    """Not a check: prints what the tests above measured (run with -s)."""
    print("\n" + "\n".join(TIMES))
    assert DRAG_FAILED_STEP4_UNTIL_S < DRAG_FAILED_EXIT_S
