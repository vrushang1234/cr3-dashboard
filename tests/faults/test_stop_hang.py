"""T6.29 tests, BOARD.md ruling 141(a) (FS-B1, the blocker): Clear Stop, Disable, the idle timer
and shutdown step 4 refused for ever after the record of the sequence's outstanding
`DisableRobot()` outlived its job.

The sequence is the final review's, step by step (`core.md` 7.3 "An outstanding `DisableRobot()`
of the Stop sequence", `motion.md` 12, BOARD.md rulings 8, 19, 127, 134, 141(a), 142): one
connection, `ResetRobot()` ignored, an arm drifting, the operator's Stop; the dashboard listener
closed; the sequence's `DisableRobot()` written once and closed by the fake (the arm still
enabled); the arm let go and at rest; drag mode on at the fake, so the sequence is started again
under the same latch; at the restart's disable rung the new `DisableRobot()` merges into the
pending one; drag mode off and at rest; the listener reopened, the link up, the jobs dropped at
rest. Then, by the rulings: a record with no claim exists only while a `DisableRobot()` of its
latch is queued or claimed, so Disable and Clear Stop are accepted at once (within 0.5 s of the
link coming up) and the arm ends disabled. Before the correction both were refused for ever
(ruling 142: 1547 and 1537 refusals over 8 s).

Variants: the reserved Stop connection with both connections down; the merged job's first write
answered by a reply timeout instead of a close; and the reconnect while the restarted sequence is
still in progress, where the job is NOT dropped (rulings 8 and 19) but written a second time
(ruling 127(b): a job whose connection closed is written once more), which disables the arm.

The randomised form of the invariant ("no record outlives its job") is
`test_no_record_outlives_its_job`, driven through the real core on the fake robot with fixed
seeds (`tests/stoprandutil.py`, profile `hang`); its long run is in `tests/soak/`.

Everything is judged from the core's public interface (`submit`, `snapshot`, events) and the fake
robot's record of what arrived and when. Measured real time: serial.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import pytest

from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.dragutil import DragRig
from tests.stopcarryutil import DRIFT, make_rig, prepare, reserved_conn
from tests.stoprandutil import run_and_check
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: Clear Stop accepted within ACCEPT_BOUND_S, the heal within 5 s

ACCEPT_BOUND_S = 0.5  # the task's bound from the link coming up
LINK_UP_WAIT_S = 15.0  # the reconnect back-off after several failed attempts


def _phase(rig: DragRig) -> StopPhase:
    return rig.snap().control.stop.phase


def _s(t0: int, t: int | None = None) -> float:
    return round(((time.perf_counter_ns() if t is None else t) - t0) / 1e9, 3)


@dataclass
class Hang:
    rig: DragRig
    t0_ns: int  # just before Stop
    first_disable_ns: int  # the sequence's DisableRobot() arrived at the fake
    restart_ns: int
    notes: list[str]

    def disables(self) -> list[float]:
        return [
            _s(self.t0_ns, r.time_ns)
            for r in self.rig.fake.received()
            if r.port == "dashboard" and r.name == "disablerobot" and r.time_ns >= self.t0_ns
        ]

    def timeline(self) -> str:
        names = [
            (_s(self.t0_ns, r.time_ns), r.name, r.connection_id)
            for r in self.rig.fake.received()
            if r.port == "dashboard"
            and r.time_ns >= self.t0_ns
            and r.name not in ("robotmode", "geterrorid")
        ]
        events = [
            (_s(self.t0_ns, e.t_ns), e.data.get("what"), e.data.get("phase"))
            for e in self.rig.stop_events(self.t0_ns)
        ]
        return f"notes {self.notes}; commands {names}; stop events {events}"


def _wait_link_up(rig: DragRig) -> int:
    """The moment the core's dashboard link reads up (polled every 1 ms)."""
    deadline = time.perf_counter() + LINK_UP_WAIT_S
    while rig.snap().dashboard.state is not LinkState.UP:
        assert time.perf_counter() < deadline, "the dashboard link never came back up"
        time.sleep(0.001)
    return time.perf_counter_ns()


def _hang_sequence(core_factory: CoreFactory, *, two: bool, first_write: str = "closed") -> Hang:
    """The review's sequence up to the restart's disable rung (the merge), the link down.

    ``first_write``: how the fake ends the sequence's first `DisableRobot()`: ``closed`` (the
    connection closed after the command, which is not carried out) or ``timeout`` (never
    answered, the connection left open; it is then dropped by the test so that the link is down
    as in the review's sequence)."""
    rig = make_rig(core_factory, two)
    prepare(rig, two)
    f = rig.fake.faults
    notes: list[str] = []
    f.reset_ignored = True
    if first_write == "closed":
        f.close_on_commands = frozenset({"disablerobot"})
        f.close_on_commands_count = 1
    else:
        f.silent_commands = frozenset({"disablerobot"})
    rig.hand(DRIFT)
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    # The listener closed before the disable rung (2.5 s): no new connection can be made.
    time.sleep(1.0)
    rig.fake.set_listening("dashboard", False)
    if two:
        # Both connections down at the disable rung: the main one now, the reserved one by the
        # fake's close of the DisableRobot() it carries.
        reserved = reserved_conn(rig)
        mains = {
            r.connection_id
            for r in rig.fake.received()
            if r.port == "dashboard" and r.name == "geterrorid"
        }
        for conn in mains - {reserved}:
            rig.fake.drop_connection("dashboard", conn)
        wait_until(lambda: rig.snap().dashboard.state is not LinkState.UP, 3.0, "main link down")
    first = rig.wait_dashboard("disablerobot", t0, timeout_s=4.0)
    notes.append(f"first DisableRobot() at {_s(t0, first.time_ns)} on {first.connection_id}")
    assert rig.fake.snapshot().enabled, "the fake carried out the DisableRobot() it closed on"
    if first_write == "timeout":
        # Its reply timeout (2.0 s) ends the exchange; then the link goes down.
        time.sleep(2.2)
        f.silent_commands = frozenset()
        rig.fake.drop_connections("dashboard")
    wait_until(lambda: rig.snap().dashboard.state is not LinkState.UP, 3.0, "the link down")
    rig.let_go()
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 4.0, "the sequence at rest")
    notes.append(f"at rest at {_s(t0)}")
    rig.fake.set_dragging(True)
    wait_until(lambda: bool(rig.notices("stop_sequence_restarted", t0)), 2.0, "a restart")
    restart_ns = rig.notices("stop_sequence_restarted", t0)[0].t_ns
    notes.append(f"restart at {_s(t0, restart_ns)}")
    rig.wait_stop_event("escalated", restart_ns, phase="disable_robot", timeout_s=4.0)
    notes.append(f"the restart's disable rung at {_s(t0)}")
    # The precondition, read inside the core (the one look inside in this file): one
    # `DisableRobot()` of the latch is queued; after a close it is the first run's job, written
    # once, into which the restart's merged; after a timeout that job is done and the restart's
    # is a new one, never written.
    with rig.core._state_lock:
        queued = [
            (j.stop_latch, j.stop_writes)
            for j in rig.core._jobs.pending()
            if j.command.startswith("DisableRobot")
        ]
    notes.append(f"queued DisableRobot() jobs (latch, writes): {queued}")
    assert len(queued) == 1, notes
    assert queued[0][1] == (1 if first_write == "closed" else 0), notes
    return Hang(rig, t0, first.time_ns, restart_ns, notes)


def _accepted_within(rig: DragRig, kind: CommandKind, since_ns: int, bound_s: float) -> float:
    """Submit `kind` every 5 ms until accepted; seconds from `since_ns`. Fails after `bound_s`
    with every refusal code counted."""
    codes: dict[str, int] = {}
    while True:
        result = rig.submit(kind)
        now = time.perf_counter_ns()
        if result.accepted:
            return (now - since_ns) / 1e9
        codes[str(result.code)] = codes.get(str(result.code), 0) + 1
        assert (now - since_ns) / 1e9 < bound_s, (
            f"{kind.value} refused for {bound_s} s after the link came up: {codes}"
        )
        time.sleep(0.005)


def _end_disabled(hang: Hang, t_up: int, *, disable_first: bool) -> None:
    rig = hang.rig
    if disable_first:
        # Disable under the latch (G4: the sequence at rest, nothing outstanding), then Clear
        # Stop once the disable has been confirmed (an operation pending answers `busy`).
        took = _accepted_within(rig, CommandKind.DISABLE, t_up, ACCEPT_BOUND_S)
        hang.notes.append(f"Disable accepted {took:.3f} s after the link came up")
        wait_until(lambda: not rig.fake.snapshot().enabled, 2.0, "the arm disabled")
        rig.wait_no_operation(3.0)
        took = _accepted_within(rig, CommandKind.CLEAR_STOP, t_up, ACCEPT_BOUND_S)
        hang.notes.append(f"Clear Stop accepted {took:.3f} s after the link came up")
    else:
        took = _accepted_within(rig, CommandKind.CLEAR_STOP, t_up, ACCEPT_BOUND_S)
        hang.notes.append(f"Clear Stop accepted {took:.3f} s after the link came up")
        rig.wait_no_operation(3.0)
        took = _accepted_within(rig, CommandKind.DISABLE, t_up, ACCEPT_BOUND_S + 0.5)
        hang.notes.append(f"Disable accepted {took:.3f} s after the link came up")
        wait_until(lambda: not rig.fake.snapshot().enabled, 2.0, "the arm disabled")
    rig.wait_no_operation(3.0)
    rig.wait_state(RobotState.DISABLED, 3.0)
    assert not rig.snap().control.stop.latched


@pytest.mark.parametrize(
    ("two", "first_write", "disable_first"),
    [(False, "closed", True), (True, "closed", False), (False, "timeout", True)],
    ids=["one-connection", "reserved-both-down", "first-write-timeout"],
)
def test_after_the_merge_and_the_drop_at_rest_disable_and_clear_stop_are_accepted(
    core_factory: CoreFactory, two: bool, first_write: str, disable_first: bool
) -> None:
    hang = _hang_sequence(core_factory, two=two, first_write=first_write)
    rig = hang.rig
    # Drag mode off, the arm still: at rest again, the link still down.
    rig.fake.set_dragging(False)
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 4.0, "at rest after the restart")
    hang.notes.append(f"at rest again at {_s(hang.t0_ns)}")
    assert rig.snap().dashboard.state is not LinkState.UP
    rig.fake.set_listening("dashboard", True)
    t_up = _wait_link_up(rig)
    hang.notes.append(f"link up at {_s(hang.t0_ns, t_up)}")
    try:
        _end_disabled(hang, t_up, disable_first=disable_first)
    except AssertionError as exc:
        raise AssertionError(f"{exc}\n{hang.timeline()}") from exc
    # The jobs were dropped at rest: no DisableRobot() of the sequence was written again, and
    # Disable's own one is the last.
    disables = hang.disables()
    written_by_disable = [t for t in disables if t >= _s(hang.t0_ns, t_up)]
    assert len(written_by_disable) == 1, hang.timeline()
    expected_before = 1  # the sequence's first, closed (or timed out); nothing re-written
    assert len(disables) - 1 == expected_before, hang.timeline()
    print(hang.timeline())


def test_a_reconnect_while_the_restarted_sequence_is_in_progress_writes_the_job_again(
    core_factory: CoreFactory,
) -> None:
    """Rulings 8 and 19: at a reconnect while the sequence is in progress the kept job is not
    dropped; ruling 127(b): a job whose connection closed is written once more (at most twice).
    The restart's `DisableRobot()` merged into it, so one more arrives, not two; it disables the
    arm, and with the arm disabled and still the sequence comes to rest and Clear Stop is
    accepted (ruling 141(b): the drag flag of a disabled arm does not hold the sequence)."""
    hang = _hang_sequence(core_factory, two=False)
    rig = hang.rig
    assert _phase(rig) is not StopPhase.AT_REST  # drag mode still on: in progress
    t_open = time.perf_counter_ns()
    rig.fake.set_listening("dashboard", True)
    t_up = _wait_link_up(rig)
    hang.notes.append(f"link up at {_s(hang.t0_ns, t_up)}, phase {_phase(rig).value}")
    try:
        second = rig.wait_dashboard("disablerobot", t_open, timeout_s=3.0)
        hang.notes.append(f"second DisableRobot() at {_s(hang.t0_ns, second.time_ns)}")
        wait_until(lambda: not rig.fake.snapshot().enabled, 2.0, "the arm disabled")
        rig.fake.set_dragging(False)
        wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 4.0, "at rest")
        t_rest = time.perf_counter_ns()
        took = _accepted_within(rig, CommandKind.CLEAR_STOP, t_rest, ACCEPT_BOUND_S)
        hang.notes.append(f"Clear Stop accepted {took:.3f} s after at rest")
    except AssertionError as exc:
        raise AssertionError(f"{exc}\n{hang.timeline()}") from exc
    rig.wait_no_operation(3.0)
    rig.wait_state(RobotState.DISABLED, 3.0)
    # The job of the first run written twice in all, the merged one with it; nothing else.
    assert len(hang.disables()) == 2, hang.timeline()
    print(hang.timeline())


# -- the invariant, randomised (ruling 141(a)) -----------------------------------------------------

HANG_GATE_SEEDS = (2, 6)  # both catch the hang when its correction is removed (see the report)


@pytest.mark.parametrize("seed", HANG_GATE_SEEDS)
def test_no_record_outlives_its_job(core_factory: CoreFactory, seed: int) -> None:
    """After any sequence drawn from ruling 141(a)'s set of events (profile ``hang`` of
    `tests/stoprandutil.py`), once the fake answers everything, both links are up and the arm
    reads disabled or at rest, Clear Stop is accepted within `HEAL_BOUND_S`; the other checks of
    the randomised runs hold too. The gate's seeds; `tests/soak/test_stop_random.py` runs more."""
    run_and_check(core_factory, seed, "hang")
