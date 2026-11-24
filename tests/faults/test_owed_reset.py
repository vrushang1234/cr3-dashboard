"""The reset of a fault latch is owed until it has been written (BOARD.md ruling 114(a)), through
the real core against the fake robot.

Ruling 114(a): while the `ResetRobot()` of the current FAULT latch has not been written,
`clear_stop` is refused with `stop_in_progress`, and that reset is kept across a reconnect and a
return to the queue (BOARD.md ruling 127) for as long as its latch is the current one, at rest or
not. Rulings 8 and 19 (dropped once the sequence is at rest) stay as they
are for an operator's Stop and for `DisableRobot()`. Rulings 74, 84 and 86 say what a fault latch
is, that a fault during an operator's planned stop goes to the reset rung, and that a Stop
command is written only while the latch that queued it is still the current one.

- Every way a fault latch arises during a jog (a rejected `ServoJ`; a tracking error with the arm
  held back; a fault during an operator Stop's planned stop), with the reset held back (slow
  exchanges on both connections, the reserved Stop connection's poll and the main connection's
  `GetErrorID()`: since ruling 127 a slow exchange on one of them alone no longer holds a Stop
  command, the other writes it at once; or the dashboard link down): Clear Stop is refused
  `stop_in_progress` until the fake robot has received the reset, and accepted after it; the
  reset is written exactly once.
- The owed reset, held on both connections until the sequence is at rest, with the reserved
  connection lost meanwhile, is written once, by the first connection that is free, at rest.
- A reset written whose reply never came does not hold Clear Stop.
- Without the `power` grant nothing is queued and, since ruling 167, nothing is latched, so
  nothing is owed.
- A reset of an old latch is never written under a new latch. Since ruling 143(a) (T6.30) it
  cannot still be queued when a new latch is set: Clear Stop is refused while it is queued, and
  the queue holds no Stop job once Clear Stop is accepted; the check at the claim that drops
  such a job is tested at the level of the claim.
- Clear Stop arriving inside the wait of up to one tick period before the reset is written.
- Rulings 8 and 19 still drop an operator Stop's reset and `DisableRobot()`, and a fault latch's
  `DisableRobot()`, once the sequence is at rest.

- T6.28, ruling 137(g): Clear Stop is accepted after a reconnect at rest has dropped the
  sequence's unwritten `DisableRobot()` (the two tests of rulings 8 and 19 end with it); ruling
  137(e): a restart under a fault latch whose reset is owed and queued writes that reset first,
  and the restart's own reset is not owed (about 4 s more).

Real time throughout: the serial pass.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from typing import Literal

import pytest

import backend.core.robot_core as robot_core_module
from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.drivers import Command
from backend.core.events import Event
from backend.core.robot_core import Job, JobClass, RobotCore
from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind
from backend.robot.wire import reset_robot_command
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory
from tests.dragutil import drag_rig
from tests.motionrig import (
    MotionRig,
    build,
    clear_stop_until_accepted,
    enabled_rig,
    ms,
    reject_one,
    reserved_stop_rig,
    stays,
)
from tests.stopcarryutil import Held, hold_both, sleep_until_ns
from tests.support import wait_until

SLOW_S = 1.8  # below the 2.0 s reply timeout, so the connection with the slow exchange stays up
DRIFT = [3.0, 0.0, 0.0, 0.0, 0.0, 0.0]  # the arm moved by something other than a stream of ours
REFUSALS_BEFORE_UNDO = 5
# Ruling 137(g): after a reconnect at rest has dropped the sequence's unwritten commands (and
# written an owed reset), nothing holds Clear Stop; 1.0 s covers the reset's reply and a cycle.
CLEAR_AFTER_DROP_S = 1.0

FaultWay = Literal["servoj_rejected", "held_back", "during_operator_stop"]
Delay = Literal["reserved_slow", "dashboard_down"]
FAULT_WAYS: list[FaultWay] = ["servoj_rejected", "held_back", "during_operator_stop"]
DELAYS: list[Delay] = ["reserved_slow", "dashboard_down"]
RECORD_FAULTS: dict[FaultWay, frozenset[str]] = {
    "servoj_rejected": frozenset({"servoj_rejected"}),
    "held_back": frozenset({"tracking_error", "stalled"}),
    "during_operator_stop": frozenset({"servoj_rejected"}),
}


def _resets(rig: MotionRig, after_ns: int) -> list[ReceivedCommand]:
    return rig.dashboard_named("resetrobot", after_ns)


def _hold_dashboard_exchange(rig: MotionRig, name: str, conn: int | None) -> ReceivedCommand:
    """Make every `name` exchange slow and return the first one in flight from now on (on the
    connection `conn` if given): a job queued behind it waits until its reply."""
    rig.fake.faults.reply_delay_by_command = {name: SLOW_S}
    t_slow = time.perf_counter_ns()

    def in_flight() -> ReceivedCommand | None:
        for r in rig.dashboard_named(name, t_slow):
            if conn is None or r.connection_id == conn:
                return r
        return None

    wait_until(lambda: in_flight() is not None, 2.0, f"a slow {name} in flight")
    found = in_flight()
    assert found is not None
    return found


def _reset_rung_event(rig: MotionRig, way: FaultWay, t0: int) -> Event:
    """The `stop` event at which the sequence went to the reset rung for the fault."""
    if way == "during_operator_stop":
        escalated = rig.wait_stop_event("escalated", t0, "reset_robot", 3.0)
        assert escalated.data["fault"] == "servoj_rejected", escalated.data
        assert rig.snap().control.stop.cause == "operator", "ruling 84: the first cause stays"
        return escalated
    latched = rig.wait_stop_event("latched", t0, timeout_s=3.0)
    assert latched.data["phase"] == "reset_robot", latched.data
    return latched


def _jog_and_fault(
    rig: MotionRig, way: FaultWay, hold: Delay, conn: int | None
) -> tuple[int, int, Held | None]:
    """Jog J1, hold the dashboard exchanges back (with `reserved_slow` both connections, the
    reserved one `conn`), make the fault. Returns (t0, the moment the sequence went to the reset
    rung, what holds both connections)."""
    faults = rig.fake.faults
    if way == "during_operator_stop":
        faults.follower_tau_factor = 2.0  # the planned stop lasts long enough to fault inside it
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    held: Held | None = None
    if hold == "reserved_slow":
        assert conn is not None
        held = hold_both(rig, conn, SLOW_S)
    else:
        _hold_dashboard_exchange(rig, "geterrorid", None)
    try:
        if way == "servoj_rejected":
            reject_one(rig)
        elif way == "held_back":
            faults.follower_frozen = True
        else:
            assert rig.stop().accepted
            wait_until(
                lambda: (m := rig.snap().control.motion) is not None and m.status == "stopping",
                1.0,
                "the operator's planned stop",
            )
            reject_one(rig)
        end = rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    faults.servoj_error_after = None
    record = rig.record(motion_id)
    assert record["fault"] in RECORD_FAULTS[way], (way, record["fault"], end.data)
    rung = _reset_rung_event(rig, way, t0)
    if hold == "dashboard_down":
        # the link goes while the reset waits behind the slow exchange on the main connection
        rig.fake.set_listening("dashboard", False)
        rig.fake.drop_connections("dashboard")
        wait_until(
            lambda: rig.link_down_event("dashboard", rung.t_ns) is not None,
            2.0,
            "the dashboard link down",
        )
    return t0, rung.t_ns, held


@pytest.mark.parametrize("hold", DELAYS)
@pytest.mark.parametrize("way", FAULT_WAYS)
def test_clear_stop_is_refused_until_the_fault_latchs_reset_has_reached_the_robot(
    core_factory: CoreFactory, way: FaultWay, hold: Delay
) -> None:
    """Ruling 114(a), (1) and (2): the sequence comes to rest with the reset unwritten; Clear Stop
    is refused `stop_in_progress` (also while the robot is disconnected) until the reset has
    reached the fake robot, then accepted; the reset is written exactly once, after the
    reconnect when the link was down. An arm held back does not move once freed (ruling 74)."""
    if hold == "reserved_slow":
        rig, conn = reserved_stop_rig(core_factory)
    else:
        rig, conn = enabled_rig(core_factory), None
    try:
        t0, rung_ns, _ = _jog_and_fault(rig, way, hold, conn)
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 4.0, "the sequence at rest"
        )
        assert not _resets(rig, t0), "precondition: the reset was held back until at rest"
        dropped = {r.connection_id for r in rig.dashboard_received() if r.time_ns <= rung_ns}

        def undo(n: int) -> None:
            if hold == "dashboard_down" and n == REFUSALS_BEFORE_UNDO:
                rig.fake.set_listening("dashboard", True)  # the product reconnects

        tries = clear_stop_until_accepted(rig, SLOW_S + 6.0, while_refused=undo)
        assert tries.codes() == {"stop_in_progress"}, tries.refused
        resets = _resets(rig, t0)
        assert len(resets) == 1, [ms(r.time_ns - rung_ns) for r in resets]
        reset = resets[0]
        early = [t for t, _ in tries.refused if t < reset.time_ns]
        assert len(early) >= REFUSALS_BEFORE_UNDO, "precondition: refused at rest before the reset"
        assert reset.time_ns < tries.accepted_ns, (
            f"Clear Stop accepted {ms(reset.time_ns - tries.accepted_ns):.1f} ms before the "
            "fault latch's ResetRobot() reached the robot (ruling 114(a))"
        )
        if hold == "dashboard_down":
            assert reset.connection_id not in dropped, "the reset went on the lost connection"
        assert not rig.servojs(reset.time_ns), "a ServoJ after the reset"
        wait_until(lambda: not rig.snap().control.stop.latched, 2.0, "latch cleared")
        if way == "held_back":
            held = rig.wait_fake_at_rest(2.0)
            rig.fake.faults.follower_frozen = False
            time.sleep(0.3)
            freed = rig.wait_fake_at_rest(2.0)
            moved = max(abs(a - b) for a, b in zip(freed, held, strict=True))
            assert moved <= 0.01, f"the held-back arm moved {moved:.3f} deg once freed"
        time.sleep(0.3)
        assert len(_resets(rig, t0)) == 1, "the reset was written again"
    finally:
        rig.fake.faults.reply_delay_by_command = {}
        rig.fake.faults.follower_frozen = False
        rig.fake.set_listening("dashboard", True)


@pytest.mark.serial  # a: the reset within -5 to 100 ms of the connection coming free
def test_the_owed_reset_is_written_once_by_the_first_connection_free_at_rest(
    core_factory: CoreFactory,
) -> None:
    """Rulings 114(a) and 127: the reset waits while both connections are busy with slow
    exchanges; the sequence comes to rest; the reserved connection is then lost (its slow poll
    ends with the connection, and its reconnect waits for a slow `RobotMode()`). The reset is
    written once, by the first connection that is free, the main one, as soon as its slow
    exchange is answered (rulings 8 and 19 would have dropped an operator's reset at rest);
    Clear Stop is refused until then."""
    rig, conn = reserved_stop_rig(core_factory)
    try:
        t0, rung_ns, held = _jog_and_fault(rig, "servoj_rejected", "reserved_slow", conn)
        assert held is not None
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 4.0, "the sequence at rest"
        )
        assert not _resets(rig, t0), "precondition: the reset waits, both connections busy"

        def lose_reserved(n: int) -> None:
            if n == REFUSALS_BEFORE_UNDO:
                rig.fake.drop_connection("dashboard", conn)

        tries = clear_stop_until_accepted(rig, 4.0, while_refused=lose_reserved)
        assert tries.codes() == {"stop_in_progress"}, tries.refused
        resets = _resets(rig, t0)
        assert len(resets) == 1, [(r.connection_id, ms(r.time_ns - rung_ns)) for r in resets]
        assert resets[0].connection_id != conn, "written on the lost reserved connection"
        free_ms = ms(resets[0].time_ns - held.main_free_ns)
        assert -5.0 <= free_ms <= 100.0, (
            f"the reset arrived {free_ms:.1f} ms after the main connection was free"
        )
        assert resets[0].time_ns < tries.accepted_ns
        time.sleep(0.5)
        assert len(_resets(rig, t0)) == 1, "the reset was written again"
    finally:
        rig.fake.faults.reply_delay_by_command = {}


REPLY_TIMEOUT_S = 2.0  # the dashboard client's wait for a reply


@pytest.mark.serial  # a: Clear Stop accepted 2.0 +- 0.3 s after the reset
def test_a_reset_whose_reply_never_comes_holds_clear_stop_only_until_its_reply_timeout(
    core_factory: CoreFactory,
) -> None:
    """Rulings 114(a) and 116(f): the reset reaches the robot on the reserved connection and is
    never answered (the controller reads it and does nothing). A reset counts as written when its
    exchange has ended: with a reply, or when the wait for the reply ran out. So Clear Stop is
    held while the answer may still come, is accepted once the reply timeout has passed, and the
    reset is not written again at rest after that connection is given up."""
    rig, conn = reserved_stop_rig(core_factory)
    faults = rig.fake.faults
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    faults.silent_commands = frozenset({"resetrobot"})
    try:
        reject_one(rig)
        try:
            rig.wait_motion_end(motion_id, 3.0)
        finally:
            rig.stop_heartbeats()
        faults.servoj_error_after = None
        reset = rig.wait_dashboard("resetrobot", t0, 2.0)
        assert reset.connection_id == conn, "precondition: written on the reserved connection"
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
        )
        tries = clear_stop_until_accepted(rig, 4.0)
        after_reset_s = ms(tries.accepted_ns - reset.time_ns) / 1000.0
        # held only for the exchange: never refused for another reason, never longer than the wait
        assert tries.codes() <= {"stop_in_progress"}, sorted(tries.codes(), key=str)
        assert after_reset_s <= REPLY_TIMEOUT_S + 0.3, (
            f"Clear Stop was accepted {after_reset_s:.2f} s after the reset had reached the "
            f"robot: held beyond the reply timeout of {REPLY_TIMEOUT_S} s"
        )
        if tries.refused:
            assert after_reset_s >= REPLY_TIMEOUT_S - 0.3, (
                f"Clear Stop was held and then accepted {after_reset_s:.2f} s after the reset "
                "reached the robot, before its reply timeout: what ended the hold?"
            )
    finally:
        faults.silent_commands = frozenset()
    time.sleep(REPLY_TIMEOUT_S + 0.5)  # the reserved connection is given up
    resets = _resets(rig, t0)
    assert len(resets) == 1, [(r.connection_id, ms(r.time_ns - reset.time_ns)) for r in resets]


def test_without_power_nothing_is_owed_because_nothing_is_latched(
    core_factory: CoreFactory,
) -> None:
    """Ruling 114(a), (4) and ruling 167: without the `power` grant no Stop command is queued, so
    no reset is owed, and since ruling 167 there is no latch to owe one: the server's own Stop
    (`halt_failed`, the fault latch of the old test) is accepted with `latched` false and
    `sent_to_robot` false, sets no latch, runs no sequence, publishes no `stop` event and writes
    nothing; the server no longer clears anything itself. Clear Stop is refused `phase_locked`
    whatever is owed.

    Proven by breaking the product: the early return of `RobotCore._stop_locked` for a robot
    without `power` removed (the latch put back, with its reset rung) fails this test (B200)."""
    granted = ALL_CAPABILITIES - {Capability.POWER}
    rig = build(core_factory, limits=None, granted=granted)
    t0 = time.perf_counter_ns()
    result = rig.core.submit(
        Command(
            rig.robot_id, CommandKind.STOP, {"reason": "t", "cause": "halt_failed"}, "server", None
        )
    )
    assert result.accepted, result
    assert result.data["latched"] is False, result.data
    assert result.data["sent_to_robot"] is False, result.data

    def nothing_came() -> bool:
        stop_state = rig.snap().control.stop
        return not (stop_state.latched or stop_state.phase or rig.events_of("stop", t0))

    stays(nothing_came, 2.5, "a latch or a Stop event came for a robot without the power grant")
    refused = rig.submit(CommandKind.CLEAR_STOP)
    assert (refused.accepted, refused.code) == (False, "phase_locked"), refused
    assert not _resets(rig, t0), "a Stop command was written without the power grant"
    assert not _queued_stop_jobs(rig.core)


def _server_stop(rig: MotionRig) -> Event:
    """A fault latch the server itself asks for (`halt_failed`, ruling 114(b))."""
    t = time.perf_counter_ns()
    result = rig.core.submit(
        Command(
            rig.robot_id, CommandKind.STOP, {"reason": "t", "cause": "halt_failed"}, "server", None
        )
    )
    assert result.accepted, result
    latched = rig.wait_stop_event("latched", t, timeout_s=2.0)
    assert (latched.data["cause"], latched.data["phase"]) == ("halt_failed", "reset_robot")
    return latched


def _queued_stop_jobs(core: RobotCore) -> list[str]:
    """The `STOP` jobs in the core's job queue (`RobotCore.job_queue`, the inspection property)."""
    return [j.command for j in core.job_queue.pending() if j.job_class is JobClass.STOP]


@pytest.mark.serial  # a: the reset written within 0.05 s of the first free connection
def test_an_old_latchs_reset_cannot_still_be_queued_when_a_new_latch_is_set(
    core_factory: CoreFactory,
) -> None:
    """Rulings 86, 114(a) and 143(a) (T6.30): a reset of an old latch is never written under a
    new latch, because since ruling 143(a) it can no longer be in the queue when a new latch is
    set. A latch ends only by Clear Stop, and Clear Stop is refused `stop_in_progress` while a
    `STOP` job of its latch is queued or claimed; a job carries the latch that queued it and is
    queued, put back or merged only under that latch; one dropped at a reconnect leaves the queue.
    So the state "an old latch's reset queued under a new latch", which this test produced before
    ruling 143(a) (Clear Stop accepted with the operator latch's reset still queued behind two
    held exchanges), cannot be reached: what the claim does with such a job is shown at the level
    of the claim (`test_the_claim_drops_a_stop_job_whose_latch_is_gone`).

    Here, the same sequence: an operator Stop on an arm moved from elsewhere reaches its reset
    rung; that reset (not owed: the operator's Stop is no fault) waits behind slow exchanges on
    both connections; the arm comes to rest. Clear Stop is refused `stop_in_progress` while the
    reset is queued (at rest, at least 10 tries), and accepted only after it has been written;
    once it is accepted the queue holds no `STOP` job. A new FAULT latch set at once then writes
    its own reset, exactly one `ResetRobot()` under the new latch."""
    rig, conn = reserved_stop_rig(core_factory)
    fake = rig.fake
    try:
        fake.set_joint_speeds(DRIFT)
        wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
        first = rig.wait_stop_event("latched", t0, timeout_s=1.0)
        assert (first.data["cause"], first.data["phase"]) == ("operator", "planned_stop")
        # both connections are polled every 0.5 s: the first slow polls from 0.85 s on come
        # before the reset rung at 1.5 s, and the reset is queued while both are busy
        time.sleep(max(0.0, (t0 + 0.85e9 - time.perf_counter_ns()) / 1e9))
        held = hold_both(rig, conn, SLOW_S)
        fake.faults.reply_delay_by_command = {}  # only those two are held (ruling 143(b))
        escalated = rig.wait_stop_event("escalated", t0, "reset_robot", 2.0)
        assert max(held.reserved_ns, held.main_ns) < escalated.t_ns, (
            "precondition: both slow exchanges came first"
        )
        fake.set_joint_speeds([0.0] * 6)
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
        )
        rest_ns = time.perf_counter_ns()
        assert not _resets(rig, t0), "precondition: the old reset is still waiting"
        assert _queued_stop_jobs(rig.core) == ["ResetRobot()"], _queued_stop_jobs(rig.core)
        tries = clear_stop_until_accepted(rig, SLOW_S + 2.0)
        assert not _queued_stop_jobs(rig.core), "a Stop job queued when Clear Stop was accepted"
        resets = _resets(rig, t0)
        assert len(resets) == 1, [ms(r.time_ns - rest_ns) for r in resets]
        written = resets[0]
        assert written.time_ns < tries.accepted_ns, "Clear Stop accepted before the reset"
        assert written.time_ns >= held.first_free_ns - int(0.05e9), "precondition: it was held"
        assert tries.codes() == {"stop_in_progress"}, tries.refused
        queued = [t for t, _ in tries.refused if rest_ns <= t < written.time_ns]
        assert len(queued) >= 10, "precondition: Clear Stop tried at rest with the reset queued"
        wait_until(lambda: not rig.snap().control.stop.latched, 1.0, "the old latch cleared")
        second = _server_stop(rig)
        again = clear_stop_until_accepted(rig, SLOW_S + 2.0)
        time.sleep(0.3)
        under_new = _resets(rig, second.t_ns)
        assert len(under_new) == 1, [ms(r.time_ns - second.t_ns) for r in under_new]
        assert under_new[0].time_ns < again.accepted_ns
        assert not _queued_stop_jobs(rig.core)
    finally:
        fake.set_joint_speeds([0.0] * 6)
        fake.faults.reply_delay_by_command = {}


def test_the_claim_drops_a_stop_job_whose_latch_is_gone(core_factory: CoreFactory) -> None:
    """Rulings 86 and 143(a): the check at the claim. The state it guards against (a `STOP` job
    of an old latch in the queue while a newer latch is set) cannot be produced through the core
    since ruling 143(a) (see the test above), and no other test reaches it, so it is made here
    at the level of the claim, under the allowance of ruling 112(d) as extended by ruling 139:
    a core that was never started (no worker claims anything), its latch set by a `stop`, a
    `ResetRobot()` job carrying an older latch number put in the queue by hand, then
    `_claim_stop_locked` called as the main worker calls it. The old job is dropped (no claim,
    the queue empty); a job of the current latch put after it is claimed by the same call (so
    the drop is the check, not a claim that never works).

    Proven by breaking the product: `_stop_write_wanted_locked` made to return True (the claim's
    check removed) made it fail (the old latch's job claimed)."""
    rig = core_factory(start=False)
    core = rig.core
    assert core.submit(Command("cr3", CommandKind.STOP, {"reason": "t"}, "operator", None)).accepted
    assert core.snapshot().control.stop.latched
    latch = core._stop_latches  # ruling 112(d): see the docstring
    old = Job(JobClass.STOP, reset_robot_command(), "server", stop_latch=latch - 1, stop_seq=1)
    current = Job(JobClass.STOP, reset_robot_command(), "server", stop_latch=latch, stop_seq=2)
    assert core.job_queue.put(old) == "queued"
    with core._state_lock:
        attempt = core._claim_stop_locked("main", time.perf_counter_ns())
    assert attempt == (None, None), attempt
    assert not _queued_stop_jobs(core), "the old latch's job is still queued"
    assert core.job_queue.put(current) == "queued"
    with core._state_lock:
        claim, hold = core._claim_stop_locked("main", time.perf_counter_ns())
        assert claim is not None, "the current latch's job was not claimed"
        assert (claim.job.stop_latch, hold) == (latch, None)
        core._end_stop_exchange_locked(claim, "reply")  # its exchange ended: the claim released


class ResetWaitGate:
    """Stands in for the core's `_sleep_until_ns` (the wait of up to one tick period between
    the fence and the writing of a reset, rulings 77 and 83): once armed, the next call stops
    until the test releases it, then sleeps as the real one does."""

    def __init__(self) -> None:
        self.real = robot_core_module._sleep_until_ns
        self.armed = False
        self.entered = threading.Event()
        self.release = threading.Event()

    def __call__(self, deadline_ns: int) -> None:
        if self.armed:
            self.armed = False
            self.entered.set()
            self.release.wait(5.0)  # a bound only; the test releases it
        self.real(deadline_ns)


@pytest.fixture
def reset_wait_gate(monkeypatch: pytest.MonkeyPatch) -> Iterator[ResetWaitGate]:
    gate = ResetWaitGate()
    monkeypatch.setattr(robot_core_module, "_sleep_until_ns", gate)
    try:
        yield gate
    finally:
        gate.release.set()


def test_clear_stop_inside_the_wait_before_the_reset_is_refused_and_the_reset_is_written(
    core_factory: CoreFactory, reset_wait_gate: ResetWaitGate
) -> None:
    """Rulings 86 and 114(a), (6): Clear Stop arrives while the fault latch's reset is in its
    wait of up to one tick period after the fence (between the two checks that the sequence
    still wants it). The only consistent outcome under ruling 114(a) is: refused
    `stop_in_progress`, the reset written, Clear Stop accepted after it; never accepted with the
    reset then written into the cleared state.

    Reaches inside the core: the sequence can be at rest only after the rest rule's 200 ms of
    measured rest, which never fits inside a wait of at most 30 ms, so the core's sleep function
    for that wait is replaced by one that holds it until the test lets it go."""
    rig = enabled_rig(core_factory)
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    reset_wait_gate.armed = True
    reject_one(rig)
    try:
        rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    rig.fake.faults.servoj_error_after = None
    assert reset_wait_gate.entered.wait(2.0), "precondition: the reset is in its wait"
    wait_until(
        lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
    )
    sink = rig.core._servo_sink
    assert sink is not None
    assert sink.fenced
    inside = rig.submit(CommandKind.CLEAR_STOP)
    inside_ns = time.perf_counter_ns()
    assert not _resets(rig, t0), "precondition: Clear Stop came before the reset was written"
    reset_wait_gate.release.set()
    time.sleep(0.3)
    resets = _resets(rig, t0)
    if inside.accepted:
        assert not resets, (
            "Clear Stop was accepted inside the wait and the reset was then written "
            f"{ms(resets[0].time_ns - inside_ns):.1f} ms later into the cleared state"
        )
    assert (inside.accepted, inside.code) == (False, "stop_in_progress"), (
        f"Clear Stop inside the wait: {inside}; resets written after it: {len(resets)} "
        "(ruling 114(a): refused while the fault's reset is unwritten)"
    )
    assert len(resets) == 1, [ms(r.time_ns - inside_ns) for r in resets]
    tries = clear_stop_until_accepted(rig, 2.0)
    assert resets[0].time_ns < tries.accepted_ns


# -- rulings 8 and 19 are unchanged for an operator's Stop and for DisableRobot() ---------------


def _drop_dashboard(rig: MotionRig, after_ns: int) -> set[int]:
    """The robot stops listening on its dashboard port and its connections are dropped; waits
    until the product has seen the link go. Returns the ids of the dropped connections."""
    dropped = {r.connection_id for r in rig.dashboard_received()}
    rig.fake.set_listening("dashboard", False)
    rig.fake.drop_connections("dashboard")
    wait_until(
        lambda: rig.link_down_event("dashboard", after_ns) is not None,
        3.0,
        "the dashboard link down",
    )
    return dropped


def _reconnect(rig: MotionRig, dropped: set[int]) -> None:
    rig.fake.set_listening("dashboard", True)
    wait_until(
        lambda: (
            rig.snap().dashboard.state is LinkState.UP
            and any(r.connection_id not in dropped for r in rig.dashboard_received())
        ),
        8.0,
        "the dashboard reconnect",
    )
    time.sleep(0.5)  # a Stop command kept through the reconnect would have been written by now


@pytest.mark.serial  # a: Clear Stop accepted within 1.0 s of the reconnect
def test_an_operator_stops_reset_and_disable_are_still_dropped_once_at_rest(
    core_factory: CoreFactory,
) -> None:
    """Rulings 8, 19 and 85, unchanged by 114(a): an operator's Stop on an arm moved from
    elsewhere, with the dashboard link down, reaches its reset rung and then its disable rung;
    both commands are queued. The arm then comes to rest; at the reconnect neither is written.
    Ruling 137(g): the sequence's `DisableRobot()`, dropped unwritten, is no longer outstanding,
    so Clear Stop is accepted within `CLEAR_AFTER_DROP_S` of the reconnect.

    Proven by breaking the product: the line of `_drop_stop_job_locked` that ends the
    outstanding-disable record removed AND its copy in `_disable_outstanding_locked` (a record
    with no claim ends there, ruling 145(b)) removed made it fail (Clear Stop refused
    `stop_in_progress` for ever). (Either copy alone changes nothing observable.)"""
    rig = enabled_rig(core_factory)
    fake = rig.fake
    try:
        fake.set_joint_speeds(DRIFT)
        wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
        dropped = _drop_dashboard(rig, t0)
        rig.wait_stop_event("escalated", t0, "reset_robot", 3.0)
        rig.wait_stop_event("escalated", t0, "disable_robot", 3.0)
        fake.set_joint_speeds([0.0] * 6)
        rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
        _reconnect(rig, dropped)
        written = {r.name for r in rig.dashboard_received(t0)} & {"resetrobot", "disablerobot"}
        assert not written, f"{sorted(written)} written after the sequence was at rest (ruling 8)"
        tries = clear_stop_until_accepted(rig, CLEAR_AFTER_DROP_S)
        assert tries.codes() <= {"stop_in_progress"}, tries.codes()
    finally:
        fake.set_joint_speeds([0.0] * 6)
        fake.set_listening("dashboard", True)


@pytest.mark.serial  # a: Clear Stop accepted within 1.0 s of the reconnect
def test_a_fault_latchs_disable_is_dropped_at_rest_and_its_reset_written(
    core_factory: CoreFactory,
) -> None:
    """Rulings 8, 76 and 114(a): the dashboard link is lost during a jog whose arm then drifts
    on (`dashboard_down`, a fault latch); the reset and, 1.0 s later, the disable are queued.
    The arm comes to rest before the reconnect: the owed reset is written once, the disable is
    not (ruling 8 still drops it)."""
    rig = enabled_rig(core_factory)
    faults = rig.fake.faults
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    t0 = time.perf_counter_ns()
    try:
        faults.follower_ignores_stop_hold = True
        dropped = _drop_dashboard(rig, t0)
        try:
            rig.wait_motion_end(motion_id, 3.0)
        finally:
            rig.stop_heartbeats()
        latched = rig.wait_stop_event("latched", t0, timeout_s=2.0)
        assert (latched.data["cause"], latched.data["phase"]) == ("dashboard_down", "reset_robot")
        rig.wait_stop_event("escalated", t0, "disable_robot", 3.0)
        faults.follower_ignores_stop_hold = False
        rig.fake.set_joint_speeds([0.0] * 6)  # the drifting arm stops (nothing reached it)
        rig.wait_stop_event("at_rest", t0, timeout_s=4.0)
        _reconnect(rig, dropped)
        resets = _resets(rig, t0)
        assert len(resets) == 1, [ms(r.time_ns - latched.t_ns) for r in resets]
        assert resets[0].connection_id not in dropped
        assert not rig.dashboard_named("disablerobot", t0), "DisableRobot() written at rest"
        # Ruling 137(g): neither the dropped disable nor the reset, once written, holds it.
        tries = clear_stop_until_accepted(rig, CLEAR_AFTER_DROP_S)
        assert tries.codes() <= {"stop_in_progress"}, tries.codes()
    finally:
        faults.follower_ignores_stop_hold = False
        rig.fake.set_listening("dashboard", True)


# -- ruling 137(e): a restart under a fault latch whose reset is still owed -----------------------

RESTART_CODE = "stop_sequence_restarted"
STOP_COMMANDS = ("stopdrag", "resetrobot", "disablerobot")


@pytest.mark.serial  # a: Clear Stop accepted within 1.0 s of the reconnect
def test_a_restart_under_a_fault_latch_whose_reset_is_owed_writes_that_reset_first(
    core_factory: CoreFactory,
) -> None:
    """Ruling 137(e) (RR-A-N3): drag mode of ours; the dashboard link down; a fault latch
    (`halt_failed`, origin `server`): its `StopDrag()` and its owed `ResetRobot()` are queued.
    Drag mode ends by itself (the sequence at rest) and comes on again while the link is down:
    nothing yet (the latch's `StopDrag()` is still queued). At the reconnect, at rest, that
    `StopDrag()` is dropped unwritten, the owed reset is written first and the restart's
    `StopDrag()` after it (the queue's order of issue); the restart publishes its `stop` event
    `escalated`, phase `planned_stop`, cause `halt_failed`. The restart's own later
    `ResetRobot()` (its reset rung, `StopDrag()` ignored by the fake) is not owed: queued while
    the link is down a second time, it is dropped at the second reconnect at rest (not written)
    and Clear Stop is accepted within `CLEAR_AFTER_DROP_S`."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    try:
        dropped = _drop_dashboard(rig, t0)
        assert rig.server_command(CommandKind.STOP, cause="halt_failed").accepted
        latched = rig.wait_stop_event("latched", t0)
        assert latched.data["phase"] == "reset_robot", latched.data
        rig.fake.set_dragging(False)  # drag mode ends by itself while the link is down
        rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
        rig.fake.set_dragging(True)  # on again, the link still down
        wait_until(
            lambda: (v := rig.snap().feedback) is not None and v.packet.drag_status == 1,
            2.0,
            "the core sees drag mode on",
        )
        stays(lambda: not rig.notices(RESTART_CODE, t0), 0.3, "a restart before the reconnect")
        rig.fake.faults.stop_drag_ignored = True  # drag mode stays on: the restart escalates
        t_up = time.perf_counter_ns()
        _reconnect(rig, dropped)
        sent = [r.name for r in rig.dashboard_received(t_up) if r.name in STOP_COMMANDS]
        assert sent[:2] == ["resetrobot", "stopdrag"], sent
        assert len(rig.dashboard_named("resetrobot", t0)) == 1
        restarts = rig.notices(RESTART_CODE, t0)
        assert len(restarts) == 1, restarts
        restart_ns = restarts[0].t_ns
        escalated = [e for e in rig.stop_events(t_up) if e.data.get("what") == "escalated"]
        assert escalated, rig.stop_events(t_up)
        first = escalated[0].data
        assert (first["phase"], first["cause"]) == ("planned_stop", "halt_failed"), first
        # The link down again before the restart's reset rung (1.5 s after the restart).
        sleep_until_ns(restart_ns + int(0.8e9))
        t_down = time.perf_counter_ns()
        dropped_again = _drop_dashboard(rig, t_down)
        rig.wait_stop_event("escalated", restart_ns, "reset_robot", 2.0)
        rig.fake.set_dragging(False)
        rig.wait_stop_event("at_rest", restart_ns, timeout_s=3.0)
        t_up_again = time.perf_counter_ns()
        _reconnect(rig, dropped_again)
        assert not rig.dashboard_named("resetrobot", t_down), "the restart's reset was owed"
        tries = clear_stop_until_accepted(rig, CLEAR_AFTER_DROP_S)
        assert tries.codes() <= {"stop_in_progress"}, tries.codes()
        assert tries.accepted_ns > t_up_again
    finally:
        rig.fake.faults.stop_drag_ignored = False
        rig.fake.set_dragging(False)
        rig.fake.set_listening("dashboard", True)
