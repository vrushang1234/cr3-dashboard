"""T6.30 tests, BOARD.md rulings 143(a) and 144: what Clear Stop waits for after the latch, through
`RobotCore` on the fake robot, black box (the core's command results, its snapshot and events;
the fake robot's record of what arrived, on which connection and when, and its own state).

The rule (`core.md` 7.3, guard G2 as amended; `motion.md` 12): Clear Stop is refused
`stop_in_progress` while a `STOP` job of the current latch is queued or claimed, and while the
command of an operation that was in flight when the latch came (written, its exchange not ended)
has not ended, and after that until one fresh view newer than its end has been received; the
guard of ruling 137(i) and the restart of ruling 134(b) then deal with drag mode if that view
shows it. Included: every operation command; a command checked before the latch and written
after it counts as in flight (ruling 144). Not included: queries, and gripper writes (the latch
number refuses every later write of their procedure). Every refusal ends: a queued job is
claimed or dropped, an exchange always ends (a reply, its reply timeout, a closed connection),
and the next feedback packet is the newer view.

In every case Clear Stop is submitted every 2 ms from the latch (`Poller`, a thread started as
soon as the `stop` has returned, which latches before it returns), every answer kept with its
time and the core's newest view just after it. "The exchange has ended" is judged from the fake
robot: a held reply is sent `HELD_S` after the command arrived (fake-robot.md 6: the delay comes
before the command is carried out), so an acceptance that comes back before that, or whose newest
view is not newer than that, is early. The arm in drag mode is the fake's own state (drag mode on
with the arm enabled).

The window of ruling 130(f) (a command taken from the queue before the latch and checked after
it) cannot be produced from outside: the tests that need it hold the dashboard worker just
after it has taken the job (`TakeGate`, the allowance of ruling 112(d) as ruling 139 extends it
to that one wrapper; the job is passed through unchanged).

An autouse fixture requires that every case ends with Clear Stop accepted within
`CLEAR_STOP_BOUND_S` once the fake robot answers everything ("no refusal lasts for ever").

Proven by breaking the product (each change one line of `backend/core/robot_core.py`, made in the
working tree, run, seen to fail and reverted, never committed): the queued-job clause removed
from Clear Stop's guard (3 failed: the queued reset behind two held exchanges, the taken
`StartDrag()` on one connection, and `test_owed_reset.py`'s old-latch test); the
interrupted-command clause removed (11 failed here, 3 in `test_drag_under_stop.py`); the "view
newer than its end" clause removed (5 failed); the record of the interrupted command never taken
at the latch (10 failed); the exchange's end never stamped (14 failed, and the autouse fixture
reported an error for each: Clear Stop refused 800 times over 8 s).

Real time throughout: the serial pass (BOARD.md ruling 82). Cost: about 50 s (22 cases); the
never-answered `PowerOn()`, about 17 s, is marked `slow` and `soak` and left out of the gate.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from backend.core.operations import OPERATION_TIMEOUT_S, OperationKind
from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory, FakeRobotFactory
from tests.dragutil import DragRig, drag_rig
from tests.gripperutil import GripperRig, GripperRigs, write_target
from tests.motionrig import reserved_stop_rig, stays
from tests.stopcarryutil import ARRIVAL_TOL_S, DRIFT, STILL, hold_both, sleep_until_ns
from tests.support import wait_until

POLL_S = 0.002  # Clear Stop every 2 ms from the latch
HELD_S = 0.5  # the reply (and the effect) of the command in flight at the latch, held by the fake
NO_DRAG_AFTER_S = 1.5  # "never in drag mode without a latch", watched after Clear Stop
REPLY_TIMEOUT_S = 2.0  # the reply timeout of StartDrag() and ClearError()
ENABLE_TIMEOUT_S = 8.0  # the reply timeout of EnableRobot() (protocol.md 3.6, ruling 208)
POWER_ON_TIMEOUT_S = 15.0  # the reply timeout of PowerOn()
# After a reply timeout or a closed connection: the reconnect (R = 0.2 s), its RobotMode(), the
# next feedback packet, with margin (measured about 0.21 s).
RECONNECT_BOUND_S = 1.0
# Ruling 145(a): a `StartDrag()` written and not answered holds Clear Stop for the drag-start
# operation's own confirmation time, counted from its write. The fake stamps the command's
# arrival a little after the core stamps its write, so the hold may end up to `HOLD_EARLY_S`
# before 3.0 s from the arrival; it is over within `HOLD_LATE_S` after.
DRAG_START_HOLD_S = OPERATION_TIMEOUT_S[OperationKind.DRAG_START]
HOLD_EARLY_S = 0.01
HOLD_LATE_S = 0.5
# The common case: one supervisor cycle (20 ms) after rest, which comes one cycle after the latch
# at the latest on an arm at rest; 60 ms leaves a cycle of margin.
NOTHING_BOUND_S = 0.060
NOTHING_RUNS = 20
BEHIND_REPLY_S = 0.05  # one connection: the latch's StopDrag() written right behind the reply
RESERVED_AT_ONCE_S = 0.1  # with the reserved connection: the latch's StopDrag() at once
SLOW_S = 1.8  # both connections held (below the 2.0 s reply timeout)
QUEUED_RESET_REPLY_S = 0.3  # the queued reset's own reply, held once it is written
WRITE_HELD_S = 0.4  # a gripper write in flight at the latch
QUIET_S = 2.0  # "no later write of its procedure": a bounded wait by nature
DOWN_S = 0.5  # the dashboard port refuses connections this long
# Ruling 137(i), the autouse fixture: the longest a case can rightly hold Clear Stop once the fake
# answers everything: a restart run to its disable (1.5 + 1.0 s) and the outstanding disable
# (1.5 s), or a reply timeout (2.0 s) and a reconnect, with margin.
CLEAR_STOP_BOUND_S = 8.0
RACE_HELD_S = 0.15
RACE_OFFSETS_US = (0, 0, 20, 50, 80, 100, 130, 160, 200, 300, 500, 1000)


# -- every case ends with Clear Stop accepted ---------------------------------------------------

_BUILT: list[DragRig | GripperRig] = []


def _registered[R: (DragRig, GripperRig)](rig: R) -> R:
    _BUILT.append(rig)
    return rig


@pytest.fixture
def grigs(tmp_path: Path, fake_robot_factory: FakeRobotFactory) -> Iterator[GripperRigs]:
    """Gripper rigs; every core stopped afterwards, and no forbidden write on any fake."""
    made = GripperRigs(tmp_path / "gripper", fake_robot_factory)
    yield made
    made.close()
    forbidden = made.forbidden_writes()
    assert all(count == 0 for count in forbidden.values()), forbidden


@pytest.fixture(autouse=True)
def _every_case_ends_cleared(core_factory: CoreFactory, grigs: GripperRigs) -> Iterator[None]:  # noqa: ARG001
    """Ruling 143(a): no refusal of Clear Stop lasts for ever. Once the case is over, the fake
    robot answers everything (its faults reset, the dashboard port listening) and Clear Stop is
    accepted within `CLEAR_STOP_BOUND_S` on every rig whose latch is still set. Depends on the
    rig factories, so that it runs before their cores are stopped."""
    _BUILT.clear()
    yield
    rigs = list(_BUILT)
    _BUILT.clear()
    for rig in rigs:
        rig.fake.faults.reset()
        rig.fake.set_listening("dashboard", True)
    for rig in rigs:
        if rig.snap().control.stop.latched:
            with Poller(rig, CLEAR_STOP_BOUND_S, period_s=0.01) as poller:
                poller.result()


# -- Clear Stop every 2 ms --------------------------------------------------------------------


@dataclass(frozen=True)
class Try:
    """One Clear Stop."""

    t_ns: int  # just before the submit
    done_ns: int  # just after it returned
    accepted: bool
    code: str | None
    view_ns: int | None  # the core's newest view (its reception), read just after the submit


@dataclass
class Polled:
    start_ns: int
    tries: list[Try] = field(default_factory=list)

    @property
    def accepted(self) -> Try:
        found = [t for t in self.tries if t.accepted]
        assert found, f"Clear Stop never accepted: {self.show(self.start_ns)}"
        return found[0]

    def codes(self, before_ns: int | None = None) -> set[str | None]:
        return {
            t.code
            for t in self.tries
            if not t.accepted and (before_ns is None or t.t_ns < before_ns)
        }

    def refused_between(self, after_ns: int, before_ns: int) -> list[Try]:
        return [t for t in self.tries if not t.accepted and after_ns <= t.t_ns < before_ns]

    def show(self, ref_ns: int) -> str:
        """The answers as runs of one code: (code, first ms, last ms, count) from `ref_ns`."""
        runs: list[list[Any]] = []
        for t in self.tries:
            code = "accepted" if t.accepted else t.code
            at = round((t.t_ns - ref_ns) / 1e6, 1)
            if runs and runs[-1][0] == code:
                runs[-1][2] = at
                runs[-1][3] += 1
            else:
                runs.append([code, at, at, 1])
        return str([tuple(r) for r in runs])


class Poller:
    """A thread that submits Clear Stop every `period_s` (paced to absolute `perf_counter`
    deadlines) from its construction until one is accepted or `timeout_s` has passed. Used as a
    context manager: the thread is halted and joined on the way out."""

    def __init__(
        self, rig: DragRig | GripperRig, timeout_s: float, period_s: float = POLL_S
    ) -> None:
        self._rig = rig
        self._period_ns = int(period_s * 1e9)
        self._timeout_s = timeout_s
        self.polled = Polled(time.perf_counter_ns())
        self._deadline_ns = self.polled.start_ns + int(timeout_s * 1e9)
        self._halt = threading.Event()
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="test-clear-stop", daemon=True)
        self._thread.start()

    def __enter__(self) -> Poller:
        return self

    def __exit__(self, *_: object) -> None:
        self._halt.set()
        self._thread.join(5.0)

    def _run(self) -> None:
        try:
            next_ns = self.polled.start_ns
            while not self._halt.is_set() and time.perf_counter_ns() < self._deadline_ns:
                t_ns = time.perf_counter_ns()
                result = self._rig.submit(CommandKind.CLEAR_STOP)
                done_ns = time.perf_counter_ns()
                view = self._rig.snap().feedback
                self.polled.tries.append(
                    Try(
                        t_ns,
                        done_ns,
                        result.accepted,
                        result.code,
                        view.t_rx_ns if view is not None else None,
                    )
                )
                if result.accepted:
                    return
                next_ns += self._period_ns
                sleep_until_ns(next_ns)
        except BaseException as exc:  # noqa: BLE001 - raised again in the test's thread
            self.error = exc

    def result(self) -> Polled:
        """Once the thread has ended: what it saw; fails when no Clear Stop was accepted."""
        self._thread.join(self._timeout_s + 2.0)
        if self.error is not None:
            raise self.error
        assert not self._thread.is_alive(), "the Clear Stop poller did not end"
        _ = self.polled.accepted  # fails, with the answers, when none was accepted
        return self.polled


# -- rigs and helpers ---------------------------------------------------------------------------


def _drag(core_factory: CoreFactory, *, reserved: bool = False, **kwargs: Any) -> DragRig:
    """A drag rig (enabled unless `enable=False`); with `reserved`, the reserved Stop connection
    up and polled."""
    extra = {"reserve_stop_connection": True} if reserved else None
    rig = _registered(drag_rig(core_factory, robot_extra=extra, **kwargs))
    if reserved:
        wait_until(
            lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2,
            6.0,
            "the reserved Stop connection",
        )

        def polled() -> bool:
            main = {r.connection_id for r in rig.dashboard_named("geterrorid")}
            return bool({r.connection_id for r in rig.dashboard_named("robotmode")} - main)

        wait_until(polled, 4.0, "a poll on the reserved connection")
    return rig


def _fake_drag_on(rig: DragRig) -> bool:
    snap = rig.fake.snapshot()
    return snap.dragging and snap.enabled


def _never_in_drag_without_latch(
    rig: DragRig, ref_ns: int, seen: Any, seconds: float = NO_DRAG_AFTER_S
) -> None:
    """For `seconds` from now the fake robot is never in drag mode (the arm enabled) while the
    core's latch is clear; on failure, when (ms from `ref_ns`) and what the core showed."""
    deadline_ns = time.perf_counter_ns() + int(seconds * 1e9)
    while time.perf_counter_ns() < deadline_ns:
        if _fake_drag_on(rig) and not rig.snap().control.stop.latched:
            now_ns = time.perf_counter_ns()
            time.sleep(0.3)
            snap = rig.snap()
            raise AssertionError(
                f"the arm in drag mode with no latch set at {_ms(now_ns, ref_ns)} ms; 0.3 s "
                f"later the core: state {snap.state.value}, latched {snap.control.stop.latched}, "
                f"the fake dragging {rig.fake.snapshot().dragging}; {seen}; stop events "
                f"{[(e.data.get('what'), _ms(e.t_ns, ref_ns)) for e in rig.stop_events(ref_ns)]}"
                f"; commands {_commands(rig, ref_ns)}"
            )
        time.sleep(0.005)


def _ms(t_ns: int, ref_ns: int) -> float:
    return round((t_ns - ref_ns) / 1e6, 1)


def _commands(rig: DragRig, after_ns: int) -> list[tuple[str, int, float]]:
    """For messages: every dashboard command but the periodic queries, with its connection."""
    return [
        (r.name, r.connection_id, _ms(r.time_ns, after_ns))
        for r in rig.dashboard_received(after_ns)
        if r.name not in ("geterrorid", "robotmode")
    ]


def _assert_after_end(polled: Polled, ended_ns: int, seen: Any, *, view: bool = True) -> Try:
    """The accepted Clear Stop came back after `ended_ns`; with `view` (an interrupted operation
    command), the core's newest view just after it was received after `ended_ns` too."""
    accepted = polled.accepted
    assert accepted.done_ns > ended_ns, f"accepted before the exchange had ended: {seen}"
    if view:
        assert accepted.view_ns is not None, seen
        assert accepted.view_ns > ended_ns, f"accepted with no view newer than the end: {seen}"
    return accepted


def _new_robot_mode(rig: DragRig, after_ns: int, before: set[int]) -> ReceivedCommand | None:
    """The first `RobotMode()` after `after_ns` on a dashboard connection not in `before`."""
    for r in rig.dashboard_named("robotmode", after_ns):
        if r.connection_id not in before:
            return r
    return None


def _connections(rig: DragRig) -> set[int]:
    return {r.connection_id for r in rig.dashboard_received()}


def _hold_main_connection(rig: DragRig, held_s: float) -> ReceivedCommand:
    """A `GetErrorID()` written whose reply the fake holds `held_s`: the next job waits."""
    time.sleep(0.6)  # just after a periodic alarm refresh, so ours is written at once
    rig.fake.faults.reply_delay_by_command = {"geterrorid": held_s}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.REFRESH_ALARMS).accepted
    held = rig.wait_dashboard("geterrorid", t0)
    rig.fake.faults.reply_delay_by_command = {}  # that one only
    return held


class TakeGate:
    """The worker's take of an operation's command from the job queue, held once taken and
    before the worker's check under the state lock (ruling 112(d)'s allowance, extended by ruling
    139 to this one wrapper, as in `tests/faults/test_drag_under_stop.py`); the job is passed
    through unchanged. `remove` puts the queue's own `get` back."""

    def __init__(self, rig: DragRig, command_prefix: str) -> None:
        self._queue = rig.core.job_queue
        self._inner = self._queue.get
        self._prefix = command_prefix
        self.taken = threading.Event()
        self._gate = threading.Event()
        self._queue.get = self  # type: ignore[method-assign]
        self._queue.kick()  # a worker already waiting in the queue's own `get` comes back

    def __call__(self, timeout_s: float, *, skip_stop: bool = False) -> Any:
        job = self._inner(timeout_s, skip_stop=skip_stop)
        if job is not None and not self.taken.is_set() and job.command.startswith(self._prefix):
            self.taken.set()
            self._gate.wait(10.0)
        return job

    def release(self) -> None:
        self._gate.set()

    def remove(self) -> None:
        self._gate.set()
        self._queue.get = self._inner  # type: ignore[method-assign]


# -- a StartDrag() in flight at the latch ------------------------------------------------------


@pytest.mark.serial  # a: StopDrag() within RESERVED_AT_ONCE_S of the latch
@pytest.mark.parametrize("ignored", [False, True], ids=["stop-drag-obeyed", "stop-drag-ignored"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_a_start_drag_in_flight_holds_clear_stop_until_its_end_and_a_newer_view(
    core_factory: CoreFactory, reserved: bool, ignored: bool
) -> None:
    """Ruling 143(a), the case it was made for: `StartDrag()` written, its reply (and its effect)
    held `HELD_S` by the fake; Stop pressed with the arm at rest; Clear Stop every 2 ms from the
    latch. No Clear Stop is accepted before the `StartDrag()` exchange has ended and a view newer
    than its end has come, nor while the fake is in drag mode with the arm enabled; every refusal
    is `stop_in_progress`; Clear Stop IS accepted (within 7 s); the arm is never in drag mode
    without a latch for 1.5 s after. The latch's `StopDrag()` is written and not dropped: with
    one connection right behind `StartDrag()`'s reply on the same connection, with the reserved
    one at once on that one. Where `StopDrag()` is obeyed the arm ends enabled, drag mode off;
    where it is ignored, the sequence disables it (ruling 144: accepted at about 3.05 s).

    Proven by breaking the product: the interrupted-command clause removed, or its record never
    taken at the latch, made every variant fail (accepted 3 to 15 ms after the latch, the arm in
    drag mode with no latch half a second later, ruling 144's "before"); the "view newer than its
    end" clause removed made the reserved variants fail (see the report)."""
    rig = _drag(core_factory, reserved=reserved)
    rig.fake.faults.reply_delay_by_command = {"startdrag": HELD_S}
    rig.fake.faults.stop_drag_ignored = ignored
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    start_drag = rig.wait_dashboard("startdrag", t0)
    assert rig.stop().accepted
    with Poller(rig, 7.0) as poller:
        polled = poller.result()
    latched = rig.wait_stop_event("latched", t0)
    ended_ns = start_drag.time_ns + int(HELD_S * 1e9)
    seen = {
        "answers": polled.show(latched.t_ns),
        "startdrag_ms": _ms(start_drag.time_ns, latched.t_ns),
        "ended_ms": _ms(ended_ns, latched.t_ns),
        "commands": _commands(rig, latched.t_ns),
    }
    accepted = _assert_after_end(polled, ended_ns, seen)
    assert not _fake_drag_on(rig), f"accepted with the arm in drag mode: {seen}"
    view = rig.snap().feedback
    assert view is not None
    assert not (view.packet.drag_status == 1 and view.packet.enable_status == 1), seen
    assert polled.codes() == {"stop_in_progress"}, seen
    _never_in_drag_without_latch(rig, latched.t_ns, seen)
    stop_drags = rig.dashboard_named("stopdrag", latched.t_ns)
    assert stop_drags, f"the latch's StopDrag() was dropped: {seen}"
    first = stop_drags[0]
    if reserved:
        assert first.connection_id != start_drag.connection_id, seen
        assert (first.time_ns - latched.t_ns) / 1e9 <= RESERVED_AT_ONCE_S, seen
    else:
        assert first.connection_id == start_drag.connection_id, seen
        assert ended_ns <= first.time_ns <= ended_ns + int(BEHIND_REPLY_S * 1e9), seen
    assert first.time_ns < accepted.t_ns, seen
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < accepted.t_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats
    snap = rig.fake.snapshot()
    assert (snap.dragging, snap.enabled) == (False, not ignored), (snap.dragging, snap.enabled)


# -- the other operation commands in flight at the latch ---------------------------------------


@dataclass(frozen=True)
class Interrupted:
    """An operation whose command is in flight at the latch, and how the arm ends (core.md 7.4:
    the latch ends the pending operation, `failed`/`stopped`, and nothing more of it is sent;
    the command already written is carried out by the controller, so the arm ends as that
    command leaves it, the state by derivation)."""

    kind: CommandKind
    command: str  # its name on the wire, lower case
    op: str  # the operation's name in its events
    end_state: RobotState  # after Clear Stop

    def ends_as_specified(self, rig: DragRig) -> bool:
        snap = rig.fake.snapshot()
        if self.kind is CommandKind.ENABLE:  # EnableRobot() carried out: enabled, not ours
            return snap.enabled
        if self.kind is CommandKind.POWER_ON:  # PowerOn() carried out: powered, disabled
            return snap.powered and not snap.enabled
        if self.kind is CommandKind.CLEAR_ERROR:  # ClearError() carried out: no alarm
            return not snap.controller_alarms
        return snap.enabled and not snap.dragging  # StopDrag(): drag mode off, still enabled


INTERRUPTED = [
    Interrupted(CommandKind.ENABLE, "enablerobot", "enable", RobotState.ENABLED_UNCLAIMED),
    Interrupted(CommandKind.POWER_ON, "poweron", "power_on", RobotState.DISABLED),
    Interrupted(CommandKind.CLEAR_ERROR, "clearerror", "clear_error", RobotState.DISABLED),
    Interrupted(CommandKind.DRAG_STOP, "stopdrag", "drag_stop", RobotState.ENABLED_IDLE),
]


def _interrupted_rig(core_factory: CoreFactory, kind: CommandKind) -> DragRig:
    """The rig in the state where `kind` is allowed, with the arm at rest."""
    if kind is CommandKind.POWER_ON:
        rig = _drag(
            core_factory,
            enable=False,
            fake_config=FakeRobotConfig(time_scale=20.0, initial_powered=False),
        )
        rig.wait_state(RobotState.POWERED_OFF)
    elif kind is CommandKind.CLEAR_ERROR:
        rig = _drag(core_factory, enable=False)
        rig.fake.set_alarms(controller=[17])
        rig.wait_state(RobotState.ERROR)
    elif kind is CommandKind.ENABLE:
        rig = _drag(core_factory, enable=False)
        rig.wait_state(RobotState.DISABLED)
    else:
        rig = _drag(core_factory)
        rig.start_drag()
    rig.wait_core_at_rest()
    return rig


@pytest.mark.parametrize("case", INTERRUPTED, ids=[c.op for c in INTERRUPTED])
def test_an_operation_command_in_flight_holds_clear_stop_until_its_end_and_a_newer_view(
    core_factory: CoreFactory, case: Interrupted
) -> None:
    """Ruling 143(a) for the other operation commands: `EnableRobot()`, `PowerOn()`,
    `ClearError()` and the `StopDrag()` of an operator's `drag_stop`, each written and its reply
    held `HELD_S` (that one only); Stop pressed; Clear Stop every 2 ms from the latch is refused
    `stop_in_progress` until the exchange has ended and a newer view has come, and accepted after.
    The latch ends the operation (`failed`, `stopped`) and nothing more of it is sent (no
    `Continue()` after `EnableRobot()`); the command written is carried out, so the arm ends
    (`Interrupted.ends_as_specified`): enabled and `enabled_unclaimed` (not this session's:
    Enable must be pressed); powered and `disabled`; its alarm cleared and `disabled`; drag mode
    off, enabled, `enabled_idle` (the latch's own `StopDrag()` also goes, after the held one).

    Proven by breaking the product: the interrupted-command clause removed, or its record never
    taken at the latch, made every case fail (accepted one cycle after the latch)."""
    rig = _interrupted_rig(core_factory, case.kind)
    rig.fake.faults.reply_delay_by_command = {case.command: HELD_S}
    t0 = time.perf_counter_ns()
    assert rig.submit(case.kind, confirmation_ok=True).accepted
    sent = rig.wait_dashboard(case.command, t0)
    rig.fake.faults.reply_delay_by_command = {}  # that one only
    assert rig.stop().accepted
    with Poller(rig, 4.0) as poller:
        polled = poller.result()
    latched = rig.wait_stop_event("latched", t0)
    ended_ns = sent.time_ns + int(HELD_S * 1e9)
    seen = {
        "answers": polled.show(latched.t_ns),
        "sent_ms": _ms(sent.time_ns, latched.t_ns),
        "commands": _commands(rig, t0),
    }
    _assert_after_end(polled, ended_ns, seen)
    assert polled.codes() == {"stop_in_progress"}, seen
    end = rig.operation_end(case.op, t0, timeout_s=1.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "stopped"), end.data
    assert end.t_ns < ended_ns, "the latch did not end the operation at once"
    wait_until(lambda: case.ends_as_specified(rig), 2.0, f"the arm as {case.command} left it")
    rig.wait_state(case.end_state, 3.0)
    assert not rig.snap().control.stop.latched
    assert not rig.dashboard_named("continue", latched.t_ns), seen


# -- the window of ruling 130(f): taken before the latch, checked after it ---------------------


@pytest.mark.serial  # a: Clear Stop accepted within 0.060 s of the latch
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_a_command_taken_before_the_latch_and_checked_after_it_is_never_written(
    core_factory: CoreFactory, reserved: bool
) -> None:
    """Rulings 130(f), 134(c) and 144: `StartDrag()` taken from the queue by the worker and held
    there (`TakeGate`) until after the latch: the check under the state lock then refuses it (its
    operation ended at the latch, and the latch is newer than its queueing), so it is never
    written and the arm never goes into drag mode. Its fate is sealed by the latch, so Clear Stop
    may be accepted while the worker still holds it, and that is not an acceptance with its fate
    open: nothing can make that job wanted again. Shown as built: with the reserved connection
    the latch's `StopDrag()` is written there and Clear Stop is accepted while the job is held
    (about one supervisor cycle after the latch); with one connection the latch's `StopDrag()`
    waits for the held worker, so Clear Stop is refused `stop_in_progress` until the gate is
    released and that `StopDrag()` answered. Either way `StartDrag()` is never written (1 s after
    the release)."""
    rig = _drag(core_factory, reserved=reserved)
    rig.wait_core_at_rest()
    gate = TakeGate(rig, "StartDrag")
    try:
        t0 = time.perf_counter_ns()
        assert rig.drag_start().accepted
        assert gate.taken.wait(2.0), "the worker took StartDrag()"
        assert rig.stop().accepted
        with Poller(rig, 4.0) as poller:
            if reserved:
                polled = poller.result()
                held_ns = time.perf_counter_ns()
                time.sleep(0.2)  # held on after Clear Stop was accepted
            else:
                time.sleep(0.3)
                held_ns = time.perf_counter_ns()
            gate.release()
            released_ns = time.perf_counter_ns()
            polled = poller.result()
    finally:
        gate.remove()
    latched = rig.wait_stop_event("latched", t0)
    seen = {"answers": polled.show(latched.t_ns), "commands": _commands(rig, t0)}
    end = rig.operation_end("drag_start", t0, timeout_s=1.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "stopped"), end.data
    if reserved:
        assert polled.accepted.done_ns < held_ns, seen
        assert (polled.accepted.done_ns - latched.t_ns) / 1e9 <= NOTHING_BOUND_S, seen
    else:
        assert polled.codes() == {"stop_in_progress"}, seen
        assert polled.accepted.t_ns > released_ns, seen
        stop_drag = rig.dashboard_named("stopdrag", latched.t_ns)
        assert stop_drag, seen
        assert stop_drag[0].time_ns > released_ns, seen
    stays(lambda: not rig.dashboard_named("startdrag", t0), 1.0, f"StartDrag() written: {seen}")
    assert not rig.fake.snapshot().dragging


def test_a_command_released_around_the_latch_is_in_flight_or_never_written(
    core_factory: CoreFactory,
) -> None:
    """Ruling 144: "a command checked before the latch and written after it counts as in flight".
    `EnableRobot()` taken by the worker and held (`TakeGate`), then released and Stop pressed
    `RACE_OFFSETS_US` later, so that the worker's check and the latch race (the check and the
    record of the command in flight are one section of the state lock). Each run ends one of
    three ways: written before the latch, written after it (checked before it), or never
    written; each is allowed, and in each Clear Stop (every 2 ms from the latch) is never
    accepted with the command's fate open: when it was written, only after its held reply
    (`RACE_HELD_S`) and a newer view; when it was not, it stays unwritten 0.3 s after Clear Stop.
    The counts of each way are in the failure message (and the report of T6.30-tests)."""
    rig = _drag(core_factory, enable=False)
    rig.wait_state(RobotState.DISABLED)
    fates: list[tuple[int, str, float]] = []
    for offset_us in RACE_OFFSETS_US:
        rig.wait_core_at_rest()
        rig.wait_no_operation()
        rig.fake.faults.reply_delay_by_command = {"enablerobot": RACE_HELD_S}
        gate = TakeGate(rig, "EnableRobot")
        try:
            t0 = time.perf_counter_ns()
            assert rig.submit(CommandKind.ENABLE, confirmation_ok=True).accepted
            assert gate.taken.wait(2.0), "the worker took EnableRobot()"
            gate.release()
            until_ns = time.perf_counter_ns() + offset_us * 1000
            while time.perf_counter_ns() < until_ns:
                time.sleep(0)  # gives the interpreter lock to the released worker
            assert rig.stop().accepted
            with Poller(rig, 2.0) as poller:
                polled = poller.result()
        finally:
            gate.remove()
            rig.fake.faults.reply_delay_by_command = {}
        latched = rig.wait_stop_event("latched", t0)
        sent = rig.dashboard_named("enablerobot", t0)
        seen = {"offset_us": offset_us, "fates": fates, "answers": polled.show(latched.t_ns)}
        if sent:
            fate = "before the latch" if sent[0].time_ns < latched.t_ns else "after the latch"
            _assert_after_end(polled, sent[0].time_ns + int(RACE_HELD_S * 1e9), seen)
            wait_until(lambda: rig.fake.snapshot().enabled, 1.0, "the arm enabled")
        else:
            fate = "never written"
            stays(lambda t=t0: not rig.dashboard_named("enablerobot", t), 0.3, f"written: {seen}")
        fates.append((offset_us, fate, _ms(polled.accepted.done_ns, latched.t_ns)))
        wait_until(lambda: not rig.snap().control.stop.latched, 1.0, "the latch cleared")
        if rig.fake.snapshot().enabled:
            rig.wait_state(RobotState.ENABLED_UNCLAIMED, 3.0)
            rig.operation(CommandKind.DISABLE)
            rig.wait_state(RobotState.DISABLED)
    print(f"ruling 144 race, (offset us, fate, Clear Stop accepted ms after the latch): {fates}")
    assert len(fates) == len(RACE_OFFSETS_US), fates


# -- the command in flight never answered ------------------------------------------------------


SILENT = [
    (CommandKind.DRAG_START, "startdrag", REPLY_TIMEOUT_S),
    (CommandKind.ENABLE, "enablerobot", ENABLE_TIMEOUT_S),
    (CommandKind.CLEAR_ERROR, "clearerror", REPLY_TIMEOUT_S),
]


def _silent_case(rig: DragRig, kind: CommandKind, command: str, timeout_s: float) -> None:
    """The command written and never answered; Clear Stop every 2 ms from the latch."""
    rig.fake.faults.silent_commands = frozenset({command})
    before = _connections(rig)
    t0 = time.perf_counter_ns()
    assert rig.submit(kind, confirmation_ok=True).accepted
    sent = rig.wait_dashboard(command, t0)
    assert rig.stop().accepted
    with Poller(rig, timeout_s + 3.0) as poller:
        polled = poller.result()
    latched = rig.wait_stop_event("latched", t0)
    timeout_ns = sent.time_ns + int(timeout_s * 1e9)
    reconnect = _new_robot_mode(rig, timeout_ns, before)
    seen = {
        "answers": polled.show(latched.t_ns),
        "sent_ms": _ms(sent.time_ns, latched.t_ns),
        "reconnect_ms": None if reconnect is None else _ms(reconnect.time_ns, latched.t_ns),
        "commands": _commands(rig, t0),
    }
    accepted = _assert_after_end(polled, timeout_ns, seen)
    assert reconnect is not None, seen
    assert reconnect.time_ns < accepted.t_ns, seen
    if command == "startdrag":
        # Ruling 145(a): written and not answered: held 3.0 s from its write, then accepted.
        held_s = (accepted.t_ns - sent.time_ns) / 1e9
        assert DRAG_START_HOLD_S - HOLD_EARLY_S <= held_s <= DRAG_START_HOLD_S + HOLD_LATE_S, seen
    else:
        assert (accepted.t_ns - timeout_ns) / 1e9 <= RECONNECT_BOUND_S, seen
    assert polled.codes(before_ns=timeout_ns) == {"stop_in_progress"}, seen
    assert polled.codes() <= {"stop_in_progress", "state_refused"}, seen  # the link down
    assert not rig.fake.snapshot().dragging


@pytest.mark.serial  # a: accepted within RECONNECT_BOUND_S of the timeout
@pytest.mark.parametrize(("kind", "command", "timeout_s"), SILENT, ids=[c for _, c, _ in SILENT])
def test_an_in_flight_command_never_answered_holds_clear_stop_until_its_timeout_and_reconnect(
    core_factory: CoreFactory, kind: CommandKind, command: str, timeout_s: float
) -> None:
    """Ruling 144: "an interrupted command's exchange ends on every way out", here its reply
    timeout (2.0 s, and 8.0 s for `EnableRobot(...)`; `silent_commands`: read, never answered,
    not carried out). Clear Stop every
    2 ms from the latch is refused `stop_in_progress` until the timeout, then (the main connection
    closed, the link down) `state_refused`, and accepted once the core has reconnected and a
    view has come: never before the timeout, and within `RECONNECT_BOUND_S` of it (measured about
    0.2 s): the refusal ends. For `StartDrag()` ruling 145(a) adds its hold: the controller may
    still carry out a command it never answered, so Clear Stop stays refused until 3.0 s after
    the command was written, and is accepted then (measured 3.000 s)."""
    if kind is CommandKind.CLEAR_ERROR:
        rig = _drag(core_factory, enable=False)
        rig.fake.set_alarms(controller=[17])
        rig.wait_state(RobotState.ERROR)
    else:
        rig = _drag(core_factory, enable=kind is CommandKind.DRAG_START)
    rig.wait_core_at_rest()
    _silent_case(rig, kind, command, timeout_s)


@pytest.mark.slow
@pytest.mark.soak
def test_a_power_on_never_answered_holds_clear_stop_until_its_15_s_timeout_and_reconnect(
    core_factory: CoreFactory,
) -> None:
    """As above for `PowerOn()`, whose reply timeout is 15 s: Clear Stop refused until then,
    accepted within `RECONNECT_BOUND_S` after. About 17 s: marked `slow`, and `soak` so that the
    gate leaves it out (`slow` alone deselects nothing; run it with `-m soak`)."""
    rig = _drag(
        core_factory,
        enable=False,
        fake_config=FakeRobotConfig(time_scale=20.0, initial_powered=False),
    )
    rig.wait_state(RobotState.POWERED_OFF)
    _silent_case(rig, CommandKind.POWER_ON, "poweron", POWER_ON_TIMEOUT_S)


# -- the connection closed under it, and the link down with a Stop job queued ------------------


def _closed_case(rig: DragRig, reserved: bool) -> tuple[int, dict[str, Any]]:
    """`StartDrag()` held `HELD_S`, Stop pressed, its main connection closed by the fake 50 ms
    after the latch; the spec's assertions on Clear Stop (every 2 ms from the latch). Returns the
    latch's time and what was seen."""
    rig.fake.faults.reply_delay_by_command = {"startdrag": HELD_S}
    rig.wait_core_at_rest()
    before = _connections(rig)
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    sent = rig.wait_dashboard("startdrag", t0)
    assert rig.stop().accepted
    with Poller(rig, DRAG_START_HOLD_S + 2.0) as poller:
        latched = rig.wait_stop_event("latched", t0)
        sleep_until_ns(latched.t_ns + int(0.05e9))
        closed_ns = time.perf_counter_ns()
        rig.fake.drop_connection("dashboard", sent.connection_id)
        polled = poller.result()
    reconnect = _new_robot_mode(rig, closed_ns, before)
    seen = {
        "answers": polled.show(latched.t_ns),
        "closed_ms": _ms(closed_ns, latched.t_ns),
        "reconnect_ms": None if reconnect is None else _ms(reconnect.time_ns, latched.t_ns),
        "startdrag_acts_ms": _ms(sent.time_ns + int(HELD_S * 1e9), latched.t_ns),
        "commands": _commands(rig, t0),
    }
    accepted = _assert_after_end(polled, closed_ns, seen)
    assert reconnect is not None, seen
    assert reconnect.time_ns < accepted.t_ns, seen
    # Ruling 145(a): written and not answered (its connection closed): held 3.0 s from its write.
    held_s = (accepted.t_ns - sent.time_ns) / 1e9
    assert DRAG_START_HOLD_S - HOLD_EARLY_S <= held_s <= DRAG_START_HOLD_S + HOLD_LATE_S, seen
    assert polled.codes(before_ns=closed_ns) == {"stop_in_progress"}, seen
    assert polled.codes() <= {"stop_in_progress", "state_refused"}, seen
    acts_ns = sent.time_ns + int(HELD_S * 1e9)  # the fake carries the command out here
    stop_drags = rig.dashboard_named("stopdrag", latched.t_ns, accepted.t_ns)
    assert stop_drags, seen  # drag mode came on under the latch: the restart's StopDrag()
    if reserved:
        assert stop_drags[0].connection_id != sent.connection_id, seen
    else:
        # The latch's own StopDrag(), queued behind StartDrag(), was dropped at the reconnect at
        # rest (ruling 8): none is written before drag mode has come on.
        early = [r for r in stop_drags if r.time_ns < acts_ns]
        assert not early, f"the queued StopDrag() was written at rest: {seen}"
    assert not rig.fake.snapshot().dragging, seen
    return latched.t_ns, seen


@pytest.mark.serial  # a: held 3.0 s from the write within its tolerances
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_a_start_drag_whose_connection_closes_holds_clear_stop_for_the_drag_start_time(
    core_factory: CoreFactory, reserved: bool
) -> None:
    """Ruling 144: the exchange ends with a closed connection. `StartDrag()` held `HELD_S`; Stop
    pressed; 50 ms after the latch the fake closes the main connection under it. Clear Stop every
    2 ms from the latch is refused `stop_in_progress` until the close, then `state_refused`
    while the link is down, then `stop_in_progress` again: by ruling 145(a) a `StartDrag()` that
    was written and not answered holds Clear Stop until 3.0 s after its write, because the
    controller may still carry it out (the fake robot does, at the end of the hold: drag mode
    comes on under the latch at about 0.5 s and the restart ends it with a `StopDrag()`). With
    one connection the latch's own `StopDrag()`, queued behind `StartDrag()`, is dropped at the
    reconnect (the sequence is at rest: ruling 8); with the reserved connection it was written
    there at once. Clear Stop is accepted at 3.0 s, with drag mode off."""
    _closed_case(_drag(core_factory, reserved=reserved), reserved)


@pytest.mark.serial  # a: held 3.0 s from the write within its tolerances
def test_a_start_drag_carried_out_after_its_connection_closed_leaves_no_drag_mode_unlatched(
    core_factory: CoreFactory,
) -> None:
    """Ruling 145(a), the finding it closed: the case above, one connection. The fake robot
    reads `StartDrag()`, holds its reply 0.5 s and carries it out at the end of the hold although
    its connection was closed 50 ms after the latch (fake-robot.md 6 does not say a dropped
    connection cancels a command being processed; a real controller that has read a command is
    not known to drop it either). Before the ruling Clear Stop was accepted about 0.27 s after
    the latch and at 0.50 s the arm was in drag mode with no latch set. Now Clear Stop is held
    3.0 s from the write, drag mode comes on UNDER the latch and is ended by the restart, and the
    arm is never in drag mode without a latch."""
    rig = _drag(core_factory)
    latched_ns, seen = _closed_case(rig, False)
    _never_in_drag_without_latch(rig, latched_ns, seen, 1.0)


@pytest.mark.serial  # a: Clear Stop accepted within RECONNECT_BOUND_S plus 1 s of the link up
@pytest.mark.parametrize("job", ["stop-drag-dropped", "owed-reset-claimed"])
def test_the_link_down_just_after_the_latch_with_a_stop_job_queued(
    core_factory: CoreFactory, job: str
) -> None:
    """Ruling 143(a) with rulings 8, 19 and 114(a): one connection; a Stop job of the latch queued
    behind a held exchange; 20 ms after the latch the dashboard port stops listening and the
    connection is dropped; `DOWN_S` later it listens again. Clear Stop every 2 ms from the latch
    is refused while the link is down, and accepted once the core has reconnected and the job
    has been dealt with by the rules for a reconnect:
    `stop-drag-dropped`: Stop in drag mode of ours, its `StopDrag()` queued behind a held
    `GetErrorID()`; drag mode ends by itself while the link is down, so the sequence is at rest
    at the reconnect and the job is dropped (ruling 8) and never written;
    `owed-reset-claimed`: a fault latch's `ResetRobot()` queued behind a held `GetErrorID()`;
    owed, it is kept across the reconnect and written once on the new connection, and Clear Stop
    is accepted only after it."""
    rig = _drag(core_factory)
    if job == "stop-drag-dropped":
        rig.start_drag()
    rig.wait_core_at_rest()
    before = _connections(rig)
    t0 = time.perf_counter_ns()
    _hold_main_connection(rig, 1.0)
    if job == "stop-drag-dropped":
        assert rig.stop().accepted
    else:
        assert rig.server_command(CommandKind.STOP, reason="t", cause="halt_failed").accepted
    with Poller(rig, DOWN_S + 4.0) as poller:
        latched = rig.wait_stop_event("latched", t0)
        sleep_until_ns(latched.t_ns + int(0.02e9))
        assert not rig.dashboard_named("stopdrag", t0), "precondition: StopDrag() queued"
        assert not rig.dashboard_named("resetrobot", t0), "precondition: ResetRobot() queued"
        rig.fake.set_listening("dashboard", False)
        rig.fake.drop_connections("dashboard")
        down_ns = time.perf_counter_ns()
        wait_until(
            lambda: rig.snap().dashboard.state is not LinkState.UP, 1.0, "the dashboard link down"
        )
        if job == "stop-drag-dropped":
            rig.fake.set_dragging(False)  # drag mode ends by itself: at rest while down
            wait_until(lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 1.0, "rest")
        sleep_until_ns(down_ns + int(DOWN_S * 1e9))
        up_ns = time.perf_counter_ns()
        rig.fake.set_listening("dashboard", True)
        polled = poller.result()
    reconnect = _new_robot_mode(rig, down_ns, before)
    seen = {
        "answers": polled.show(latched.t_ns),
        "down_ms": _ms(down_ns, latched.t_ns),
        "up_ms": _ms(up_ns, latched.t_ns),
        "reconnect_ms": None if reconnect is None else _ms(reconnect.time_ns, latched.t_ns),
        "commands": _commands(rig, t0),
    }
    accepted = polled.accepted
    assert reconnect is not None, seen
    assert up_ns <= reconnect.time_ns < accepted.t_ns, seen
    assert polled.codes() <= {"stop_in_progress", "state_refused"}, seen
    assert len(polled.refused_between(down_ns, up_ns)) >= 50, f"tried while down: {seen}"
    assert (accepted.t_ns - up_ns) / 1e9 <= RECONNECT_BOUND_S + 1.0, seen  # the reconnect delay
    if job == "stop-drag-dropped":
        assert not rig.dashboard_named("stopdrag", t0), f"the dropped StopDrag() written: {seen}"
        assert not rig.fake.snapshot().dragging
    else:
        resets = rig.dashboard_named("resetrobot", t0)
        assert len(resets) == 1, seen
        assert resets[0].connection_id == reconnect.connection_id, seen
        assert resets[0].time_ns < accepted.t_ns, seen


# -- a STOP job queued, not claimed ------------------------------------------------------------


@pytest.mark.serial  # a: Clear Stop accepted within 0.1 s of the reset's answer
def test_a_stop_job_queued_behind_two_held_exchanges_holds_clear_stop_until_claimed_and_answered(
    core_factory: CoreFactory,
) -> None:
    """Ruling 143(a), the queued-job clause alone: an operator Stop on an arm moved from
    elsewhere reaches its reset rung (1.5 s) while both connections are held by slow exchanges
    (`SLOW_S`); its `ResetRobot()` (not owed: an operator's Stop) is queued; the arm comes to
    rest. Clear Stop every 2 ms from the latch is refused `stop_in_progress` all along: in the
    planned stop, and at rest while the reset is queued (at least 10 tries), until it has been
    claimed and written (when the first connection is free) and its own reply (held
    `QUEUED_RESET_REPLY_S`) has come; accepted then, within 0.1 s. The reset is written once.

    Proven by breaking the product: the queued-job clause removed made it fail (Clear Stop
    accepted at rest with the reset still queued)."""
    base, conn = reserved_stop_rig(core_factory)
    rig = _registered(DragRig(base.rig, base.robot_id))
    fake = rig.fake
    fake.set_joint_speeds(list(DRIFT))
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    with Poller(rig, 6.0) as poller:
        latched = rig.wait_stop_event("latched", t0)
        sleep_until_ns(t0 + int(0.85e9))  # the next polls of both connections come before 1.5 s
        held = hold_both(rig, conn, SLOW_S)
        fake.faults.reply_delay_by_command = {"resetrobot": QUEUED_RESET_REPLY_S}
        escalated = rig.wait_stop_event("escalated", t0, "reset_robot", 2.0)
        assert max(held.reserved_ns, held.main_ns) < escalated.t_ns, "precondition: both held"
        fake.set_joint_speeds(list(STILL))
        wait_until(lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "at rest")
        rest_ns = time.perf_counter_ns()
        assert not rig.dashboard_named("resetrobot", t0), "precondition: the reset still queued"
        polled = poller.result()
    resets = rig.dashboard_named("resetrobot", t0)
    seen = {
        "answers": polled.show(latched.t_ns),
        "rest_ms": _ms(rest_ns, latched.t_ns),
        "first_free_ms": _ms(held.first_free_ns, latched.t_ns),
        "resets": [(r.connection_id, _ms(r.time_ns, latched.t_ns)) for r in resets],
    }
    assert len(resets) == 1, seen
    reset = resets[0]
    assert reset.time_ns >= held.first_free_ns - int(ARRIVAL_TOL_S * 1e9), seen
    assert polled.codes() == {"stop_in_progress"}, seen
    assert len(polled.refused_between(rest_ns, reset.time_ns)) >= 10, seen
    answered_ns = reset.time_ns + int(QUEUED_RESET_REPLY_S * 1e9)
    accepted = _assert_after_end(polled, answered_ns, seen, view=False)
    assert (accepted.t_ns - answered_ns) / 1e9 <= 0.1, seen


# -- nothing in flight, nothing queued ----------------------------------------------------------


@pytest.mark.serial  # a: Clear Stop accepted within 0.060 s of the latch
def test_with_nothing_in_flight_clear_stop_from_the_latch_costs_nothing(
    core_factory: CoreFactory,
) -> None:
    """Ruling 144: "with nothing in flight Clear Stop is accepted as before, one supervisor cycle
    after rest, with no added delay". `NOTHING_RUNS` Stops on an enabled arm at rest, Clear Stop
    every 2 ms from each latch: accepted within `NOTHING_BOUND_S` of the latch every time, every
    refusal `stop_in_progress` (the sequence not yet at rest). The measured times are printed
    (and in the report of T6.30-tests)."""
    rig = _drag(core_factory)
    measured_ms: list[float] = []
    for _ in range(NOTHING_RUNS):
        rig.wait_core_at_rest()
        rig.wait_no_operation()
        rig.wait_state(RobotState.ENABLED_IDLE)
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
        with Poller(rig, 1.0) as poller:
            polled = poller.result()
        latched = rig.wait_stop_event("latched", t0)
        assert polled.codes() <= {"stop_in_progress"}, polled.show(latched.t_ns)
        measured_ms.append(_ms(polled.accepted.done_ns, latched.t_ns))
        wait_until(lambda: not rig.snap().control.stop.latched, 1.0, "the latch cleared")
    summary = (
        f"Clear Stop accepted after the latch, ms: min {min(measured_ms)}, median "
        f"{statistics.median(measured_ms)}, max {max(measured_ms)}; all {measured_ms}"
    )
    print(summary)
    assert max(measured_ms) <= NOTHING_BOUND_S * 1e3, summary


# -- not included: a query, a gripper write ------------------------------------------------------


@pytest.mark.serial  # a: Clear Stop accepted within 0.060 s of the latch
def test_a_query_in_flight_at_the_latch_does_not_hold_clear_stop(core_factory: CoreFactory) -> None:
    """Ruling 144, not included: a `GetErrorID()` of Refresh alarms (a query, no operation)
    written and its reply held `HELD_S`; Stop at rest: Clear Stop every 2 ms from the latch is
    accepted within `NOTHING_BOUND_S`, while the query is still in flight."""
    rig = _drag(core_factory)
    rig.wait_core_at_rest()
    query = _hold_main_connection(rig, HELD_S)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    with Poller(rig, 2.0) as poller:
        polled = poller.result()
    latched = rig.wait_stop_event("latched", t0)
    seen = {"answers": polled.show(latched.t_ns), "query_ms": _ms(query.time_ns, latched.t_ns)}
    accepted = polled.accepted
    assert (accepted.done_ns - latched.t_ns) / 1e9 <= NOTHING_BOUND_S, seen
    assert accepted.done_ns < query.time_ns + int(HELD_S * 1e9), f"after the query's end: {seen}"


@pytest.mark.serial  # a: Clear Stop accepted within 0.060 s of the latch
def test_a_gripper_write_in_flight_at_the_latch_does_not_hold_clear_stop_nor_write_again(
    grigs: GripperRigs,
) -> None:
    """Ruling 144, not included: a move with a new force; the force write in flight (its reply
    held `WRITE_HELD_S`) when Stop is pressed, the arm at rest: Clear Stop every 2 ms from the
    latch is accepted within `NOTHING_BOUND_S`, while that write is still in flight; no later
    write of the move's procedure is sent (the position write is refused by the latch number,
    ruling 134(a)), for `QUIET_S` after the force's reply."""
    rig = _registered(grigs.make())
    rig.connect()
    rig.home()
    rig.fake.faults.reply_delay_by_command = {"setholdregs": WRITE_HELD_S}
    t0 = time.perf_counter_ns()
    assert rig.move(600, 33).accepted
    force = rig.wait_modbus(lambda r: write_target(r.text) == (257, 33), t0, 2.0, "the force")
    assert rig.stop().accepted
    with Poller(rig, 2.0) as poller:
        polled = poller.result()
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    seen = {"answers": polled.show(latched.t_ns), "force_ms": _ms(force.time_ns, latched.t_ns)}
    accepted = polled.accepted
    assert (accepted.done_ns - latched.t_ns) / 1e9 <= NOTHING_BOUND_S, seen
    assert accepted.done_ns < force.time_ns + int(WRITE_HELD_S * 1e9), f"after its end: {seen}"
    replied_ns = force.time_ns + int(WRITE_HELD_S * 1e9)
    sleep_until_ns(replied_ns)
    stays(
        lambda: [write_target(t) for t in rig.writes(t0)] == [(257, 33)],
        QUIET_S,
        "a later write of the move's procedure",
    )
    assert rig.fake.snapshot().gripper_reference != 600
