"""T6.25 tests, BOARD.md ruling 134(b) and (c): drag mode that comes on under a latched Stop, and
an operation's command queued before a Stop latch, through `RobotCore` on the fake robot, black
box.

The rule (`motion.md` 12, "Drag mode that comes on under a latched Stop"): on a robot with the
`drag` grant whose arm reads enabled, fresh feedback that shows drag mode on after the latch's
last `StopDrag()` was settled (or, when the latch sent none, after the latch) is never left
alone. While the sequence is in progress one more `StopDrag()` is issued per run; at rest the
sequence is started again from its first rung under the SAME latch (number, cause and origin
kept, not a fault latch), `StopDrag()` first, then `ResetRobot()` and `DisableRobot()` at the
usual times from the restart; the `warning` notice `stop_sequence_restarted`; Clear Stop refused
`stop_in_progress` while a restart is due or runs; at most three restarts per latch, then the
`error` notice `drag_on_under_stop` and nothing more for that latch.

The latch number is not published; that the latch is the same one is read from the events: no
second `latched` stop event, no `cleared` one, the cause unchanged and the latch set at every
sample until Clear Stop.

A fault latch at rest (decided from `motion.md` 12): the rule names no kind of latch, so drag
mode on under a fault latch at rest restarts the sequence too, from the planned-stop rung
("not a fault latch": `StopDrag()` first, no `ResetRobot()` at once), with the fault's cause kept.

Ruling 135(a): only an ANSWERED `StopDrag()` is followed by another; one never answered is
followed by none for its latch (ruling 127(b)).

Ruling 134(c) (`core.md` 4.4): an operation's command is checked under the state lock just
before it is written, and not written when its operation is no longer the pending one or Stop
has been latched since it was queued, unless it is a disable. Produced two ways: the job
waiting in the queue behind a `GetErrorID()` whose reply the fake holds (the latch drops it from
the queue), and the job taken from the queue by the worker and held there until after the latch
(`TakeGate`, reaching inside under the allowance of ruling 112(d), as the manager's stall of
`test_gripper_stop_window.py` does).

Proven by breaking the product (each change made in the working tree, run, seen to fail and
reverted, never committed; the report of T6.25-tests lists them): the restart from rest removed
from `_supervise_drag_under_stop_locked`; the bound of three restarts removed; the check of an
operation's command before it is written made to pass everything; the condition
`ended == "reply"` removed in `_end_stop_exchange_locked`.

Tests that measure the Stop rungs' times are `serial` (ruling 82). Cost (measured, one worker):
about 50 s in the serial pass (13 tests) and about 20 s in the parallel pass (12 tests).

T6.28 (rulings 137(b), 137(i) and 140) adds: the reviewer's sequence of RR-A-M2 (drag mode on at
rest after an unanswered `StopDrag()`, the arm enabled or disabled, one connection and two);
nothing more while the latch's `StopDrag()` is queued or its exchange open; Clear Stop every 2 ms
in the four variants of the case that failed 8 runs in 40; stale feedback; Clear Stop accepted
after the give-up; and an autouse check that every case of this file ends with Clear Stop
accepted within `CLEAR_STOP_BOUND_S` ("never refused for ever"). About 30 s more.

Proven by breaking the product (T6.28-tests): the restart keyed on the answered record again
(`answered=True` in `_supervise_drag_under_stop_locked`); Clear Stop's drag guard removed
(`_drag_restart_due_locked` not consulted for `clear_stop`). Each failed the tests named in its
docstring and was reverted.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.events import Event
from backend.core.snapshot import FeedbackView, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory
from tests.dragutil import DragRig, drag_rig
from tests.motionrig import (
    F1_STALE_S,
    RUNG_TOLERANCE_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    clear_stop_until_accepted,
    stays,
)
from tests.support import wait_until

RESTART_CODE = "stop_sequence_restarted"
RESTART_TEXT = "Drag mode came on while Stop was set; the Stop sequence runs again."
GIVE_UP_CODE = "drag_on_under_stop"
GIVE_UP_TEXT = (
    "Drag mode is on although Stop is set and the dashboard could not turn it off. "
    "Use the physical E-stop."
)
STOP_COMMANDS = frozenset({"stopdrag", "resetrobot", "disablerobot"})
QUIET_S = 3.0  # "nothing more is sent": a bounded wait by nature
NOTHING_S = 1.5  # nothing sent at all where the rule does not apply
START_DRAG_HELD_S = 0.5  # the fake holds the reply of StartDrag(); the command acts after it
SLOW_REPLY_S = 1.0  # a GetErrorID() whose reply holds the main dashboard connection
# Ruling 137(i): "never refused for ever". The longest a case of this file can rightly hold Clear
# Stop from its end: a restart run to its disable (1.5 + 1.0 s) and the outstanding disable
# (1.5 s), or a reply timeout (2.0 s) and a reconnect, with margin.
CLEAR_STOP_BOUND_S = 8.0
GIVEN_UP_CLEAR_S = 0.2  # after the give-up notice Clear Stop is accepted at once
REPLY_TIMEOUT_S = 2.0  # the reply timeout of StopDrag() (motion.md 12, T)
HELD_STOP_DRAG_S = 1.0  # a StopDrag() whose reply the fake holds
# T7.16j: the reply of every StopDrag() held so that the latch's ends after StartDrag()'s (held
# START_DRAG_HELD_S) and after the first view sent 10 ms after that end, on either connection
# set-up (on the reserved one the latch's is written at the latch, on one connection after
# StartDrag()'s reply)
STOP_DRAG_HELD_S = 0.6


# -- helpers --------------------------------------------------------------------------------------


_BUILT: list[DragRig] = []  # every rig of the running test, for `_every_case_ends_cleared`


def _registered(rig: DragRig) -> DragRig:
    _BUILT.append(rig)
    return rig


@pytest.fixture(autouse=True)
def _every_case_ends_cleared(core_factory: CoreFactory) -> Iterator[None]:  # noqa: ARG001
    """Ruling 137(i): the Clear Stop guard for drag mode is never a refusal for ever. Every case
    of this file ends with Clear Stop accepted within `CLEAR_STOP_BOUND_S` on each rig whose
    latch is still set (the fake robot left as the case left it). Depends on `core_factory`, so
    that it runs before the cores are stopped."""
    _BUILT.clear()
    yield
    rigs = list(_BUILT)
    _BUILT.clear()
    for rig in rigs:
        if not rig.snap().control.stop.latched:
            continue
        tries = clear_stop_until_accepted(rig, CLEAR_STOP_BOUND_S)
        assert not rig.snap().control.stop.latched, tries.codes()


def _rig(core_factory: CoreFactory, *, reserved: bool = False, **kwargs: Any) -> DragRig:
    """An enabled drag rig; with `reserved`, the reserved Stop connection up and polled."""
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


def _core_sees_drag(rig: DragRig) -> bool:
    feedback = rig.snap().feedback
    return feedback is not None and feedback.packet.drag_status == 1


def _phase(rig: DragRig) -> StopPhase | None:
    return rig.snap().control.stop.phase


def _wait_at_rest_latched(rig: DragRig, timeout_s: float = 4.0) -> None:
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, timeout_s, "the Stop sequence at rest")


def _stop_commands(rig: DragRig, after_ns: int) -> list[Any]:
    return [r for r in rig.dashboard_received(after_ns) if r.name in STOP_COMMANDS]


def _restarts(rig: DragRig, after_ns: int = 0) -> list[Event]:
    return rig.notices(RESTART_CODE, after_ns)


def _assert_same_latch(rig: DragRig, t0: int, cause: str) -> None:
    """One `latched` stop event since `t0`, no `cleared` one, the cause unchanged."""
    whats = [e.data.get("what") for e in rig.stop_events(t0)]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats
    assert {e.data.get("cause") for e in rig.stop_events(t0)} == {cause}
    stop = rig.snap().control.stop
    assert (stop.latched, stop.cause) == (True, cause), stop


def _restart_notice_ok(event: Event) -> None:
    assert (event.level, event.message) == ("warning", RESTART_TEXT), (event.level, event.message)


class ClearStopWatch:
    """From the moment the core's newest view shows drag mode, Clear Stop every 10 ms until it is
    accepted; the latch is checked at every try."""

    def __init__(self, rig: DragRig, timeout_s: float) -> None:
        wait_until(lambda: _core_sees_drag(rig), 3.0, "the core sees drag mode on")
        self.seen_ns = time.perf_counter_ns()
        self.refused: list[tuple[int, str | None]] = []
        deadline = time.perf_counter() + timeout_s
        while True:
            assert time.perf_counter() < deadline, f"Clear Stop never accepted: {self.refused[-3:]}"
            assert rig.snap().control.stop.latched, "the latch went away before Clear Stop"
            before = time.perf_counter_ns()
            result = rig.submit(CommandKind.CLEAR_STOP)
            if result.accepted:
                self.accepted_ns = before
                return
            self.refused.append((before, result.code))
            time.sleep(0.01)

    def codes(self) -> set[str | None]:
        return {code for _, code in self.refused}


def _view(rig: DragRig) -> FeedbackView | None:
    return rig.snap().feedback


def _on_with_arm_enabled(view: FeedbackView | None) -> bool:
    """`view` is fresh (core.md 4.3, F1) and shows drag mode on with the arm enabled."""
    return (
        view is not None
        and view.packet.drag_status == 1
        and view.packet.enable_status == 1
        and time.perf_counter_ns() - view.t_rx_ns < F1_STALE_S * 1e9
    )


@dataclass(frozen=True)
class Try:
    """One Clear Stop of a `ClearStopPoller`."""

    t_ns: int  # just before the submit
    accepted: bool
    code: str | None
    on_before: bool  # the core's newest view just before the submit: `_on_with_arm_enabled`
    on_after: bool  # the same, just after it
    fake_on: bool  # the fake robot in drag mode with the arm enabled, before and after it


class ClearStopPoller:
    """Ruling 137(i): a thread that submits Clear Stop every `period_s` (paced to absolute
    `perf_counter` deadlines) from the moment `start_when()` holds until one is accepted or
    `timeout_s` has passed since the poller was made. Every try is kept with the core's newest
    view (from the snapshot) just before and just after the submit, and the fake robot's own
    state. A try is a violation when it was accepted although the newest view showed drag mode on
    with the arm enabled both before and after it (so that it was the newest view at the
    acceptance), or the fake robot was in drag mode with the arm enabled before and after it.
    Used as a context manager: the thread is halted and joined on the way out."""

    def __init__(
        self,
        rig: DragRig,
        period_s: float,
        timeout_s: float,
        start_when: Callable[[], bool] | None = None,
    ) -> None:
        self._rig = rig
        self._period_ns = int(period_s * 1e9)
        self._deadline_ns = time.perf_counter_ns() + int(timeout_s * 1e9)
        self._start_when = start_when
        self._halt = threading.Event()
        self.started_ns: int | None = None
        self.tries: list[Try] = []
        self.error: BaseException | None = None
        self._thread = threading.Thread(target=self._run, name="test-clear-stop", daemon=True)
        self._thread.start()

    def __enter__(self) -> ClearStopPoller:
        return self

    def __exit__(self, *_: object) -> None:
        self._halt.set()
        self._thread.join(5.0)

    def _fake_on(self) -> bool:
        snap = self._rig.fake.snapshot()
        return snap.dragging and snap.enabled

    def _run(self) -> None:
        try:
            while self._start_when is not None and not self._start_when():
                if self._halt.is_set() or time.perf_counter_ns() > self._deadline_ns:
                    return
                time.sleep(0.0005)
            self.started_ns = next_ns = time.perf_counter_ns()
            while not self._halt.is_set() and time.perf_counter_ns() < self._deadline_ns:
                fake_before = self._fake_on()
                on_before = _on_with_arm_enabled(_view(self._rig))
                t_ns = time.perf_counter_ns()
                result = self._rig.submit(CommandKind.CLEAR_STOP)
                on_after = _on_with_arm_enabled(_view(self._rig))
                fake_on = fake_before and self._fake_on()
                self.tries.append(
                    Try(t_ns, result.accepted, result.code, on_before, on_after, fake_on)
                )
                if result.accepted:
                    return
                next_ns += self._period_ns
                delay_s = (next_ns - time.perf_counter_ns()) / 1e9
                if delay_s > 0:
                    time.sleep(delay_s)
        except BaseException as exc:  # noqa: BLE001 - raised again in the test's thread
            self.error = exc

    def wait_accepted(self) -> Try:
        """The accepted try, once the thread has ended; fails when none was."""
        self._thread.join(max(0.0, (self._deadline_ns - time.perf_counter_ns()) / 1e9) + 1.0)
        if self.error is not None:
            raise self.error
        assert not self._thread.is_alive(), "the Clear Stop poller did not end"
        accepted = [t for t in self.tries if t.accepted]
        assert accepted, f"Clear Stop never accepted: {self.codes()}, last {self.tries[-3:]}"
        return accepted[0]

    def violations(self) -> list[Try]:
        return [t for t in self.tries if t.accepted and ((t.on_before and t.on_after) or t.fake_on)]

    def codes(self) -> set[str | None]:
        return {t.code for t in self.tries if not t.accepted}

    def refused_while_on(self) -> int:
        return sum(1 for t in self.tries if not t.accepted and t.on_before and t.on_after)


def _wait_new_connection(rig: DragRig, before: frozenset[int], after_ns: int) -> int:
    """A dashboard connection the fake accepted after the reply timeout `after_ns` (none of
    `before`) whose `RobotMode()` arrived and had time to be answered; its number."""

    def new() -> int | None:
        for r in rig.fake.received():
            if (
                r.port == "dashboard"
                and r.name == "robotmode"
                and r.time_ns > after_ns
                and r.connection_id not in before
            ):
                return r.connection_id
        return None

    wait_until(lambda: new() is not None, 4.0, "a new dashboard connection after the timeout")
    time.sleep(0.05)
    conn = new()
    assert conn is not None
    return conn


def _dashboard_conns(rig: DragRig) -> frozenset[int]:
    return frozenset(r.connection_id for r in rig.fake.received() if r.port == "dashboard")


# -- ruling 134(b): a StartDrag() in flight when Stop is pressed with the arm at rest -------------


@pytest.mark.serial  # a: the rungs within 0.1 s; Clear Stop not before rest less 0.03 s
@pytest.mark.parametrize("ignored", [False, True], ids=["stop-drag-obeyed", "stop-drag-ignored"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_start_drag_in_flight_at_stop_restarts_the_sequence_under_the_same_latch(
    core_factory: CoreFactory, reserved: bool, ignored: bool
) -> None:
    """Ruling 134(b), `motion.md` 12: `StartDrag()` written, its reply (and its effect) held
    0.5 s by the fake; Stop pressed with the arm at rest. The sequence is at rest before drag mode
    comes on.

    With the reserved Stop connection the latch's `StopDrag()` is answered before `StartDrag()`
    acts, so drag mode comes on after it: the sequence runs again under the same latch (one
    `latched` event, cause `operator`), the `warning` notice with its exact text, `StopDrag()` the
    first Stop command after drag mode came on, drag mode off, the latch kept; Clear Stop refused
    `stop_in_progress` from the moment the core sees drag mode until the restarted sequence is at
    rest, accepted after.

    With one connection the latch's `StopDrag()` is written after `StartDrag()`'s reply on the same
    connection: that one ends drag mode, and nothing is restarted (the rule needs drag mode seen
    on after the latch's last `StopDrag()` was settled).

    With `stop_drag_ignored` (both connection set-ups) the latch's `StopDrag()` is answered and
    drag mode stays on: the restart, one more `StopDrag()` in its run, then `ResetRobot()`
    `STOP_PLANNED_TIMEOUT_S` after the restart and `DisableRobot()` `STOP_RESET_TIMEOUT_S` after
    the reset (within `RUNG_TOLERANCE_S`), the arm disabled and drag mode off.

    Proven by breaking the product: the restart from rest removed (`_supervise_drag_under_stop_
    locked` returning at rest) made the restarting cases fail (no notice; drag mode stayed on)."""
    rig = _rig(core_factory, reserved=reserved)
    rig.fake.faults.reply_delay_by_command = {"startdrag": START_DRAG_HELD_S}
    rig.fake.faults.stop_drag_ignored = ignored
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    rig.wait_dashboard("startdrag", t0)
    assert rig.stop().accepted
    latched = rig.wait_stop_event("latched", t0)
    assert latched.data["cause"] == "operator"
    first_rest = rig.wait_stop_event("at_rest", t0, timeout_s=START_DRAG_HELD_S)
    assert not rig.fake.snapshot().dragging, "precondition: at rest before drag mode came on"

    if not reserved and not ignored:
        # The latch's StopDrag() follows StartDrag() on the one connection and ends drag mode.
        stop_drag = rig.wait_dashboard("stopdrag", t0, timeout_s=2.0)
        start_drag = rig.dashboard_named("startdrag", t0)[0]
        assert stop_drag.time_ns > start_drag.time_ns
        wait_until(lambda: not rig.fake.snapshot().dragging, 2.0, "drag mode off")
        t_quiet = time.perf_counter_ns()
        stays(lambda: not rig.fake.snapshot().dragging, 0.5, "drag mode came on again")
        assert _restarts(rig, t0) == []
        assert [r.name for r in _stop_commands(rig, t0)] == ["stopdrag"]
        assert rig.drag_commands(t_quiet) == []
        _assert_same_latch(rig, t0, "operator")
        rig.clear_stop()
        return

    watch = ClearStopWatch(rig, timeout_s=6.0)
    notices = _restarts(rig, t0)
    seen = {
        "seen_drag_ms": (watch.seen_ns - t0) / 1e6,
        "accepted_ms": (watch.accepted_ns - t0) / 1e6,
        "refused": [((t - t0) / 1e6, c) for t, c in watch.refused[:3]],
        "stop_commands": [
            (r.name, r.connection_id, (r.time_ns - t0) / 1e6) for r in _stop_commands(rig, t0)
        ],
        "startdrag": [(r.time_ns - t0) / 1e6 for r in rig.dashboard_named("startdrag", t0)],
        "stops": [
            (e.data.get("what"), e.data.get("phase"), (e.t_ns - t0) / 1e6)
            for e in rig.stop_events(t0)
        ],
        "dragging": rig.fake.snapshot().dragging,
    }
    # Drag mode is on under the latch from the moment the core's view shows it: Clear Stop must
    # not clear the latch then (finding of T6.25-tests: about 1 run in 30 on one connection with
    # `stop_drag_ignored`, Clear Stop was accepted 0.01 ms after the view showed drag mode, in the
    # window between the latch's StopDrag() being answered and the next packet, and the latch
    # was cleared with drag mode on).
    assert watch.refused, f"Clear Stop accepted with drag mode on under the latch: {seen}"
    assert len(notices) == 1, seen
    restart = notices[0]
    _restart_notice_ok(restart)
    assert restart.t_ns > first_rest.t_ns
    assert watch.codes() == {"stop_in_progress"}, watch.codes()
    rests = [e for e in rig.stop_events(restart.t_ns) if e.data.get("what") == "at_rest"]
    assert rests, "the restarted sequence never reached at rest"
    assert watch.accepted_ns > rests[0].t_ns - int(0.03e9), "Clear Stop accepted before rest"
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < watch.accepted_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats
    assert {e.data.get("cause") for e in rig.stop_events(t0)} == {"operator"}
    assert not rig.fake.snapshot().dragging
    # Every Stop command of the latch, in order: the latch's own StopDrag() (before drag mode
    # came on, or just after StartDrag()'s reply on the one connection), then the restart's.
    sent = _stop_commands(rig, t0)
    names = [r.name for r in sent]
    if not ignored:
        assert names == ["stopdrag", "stopdrag"], names
    else:
        # the restart's StopDrag(), one more in its run (answered and ignored), the rungs
        assert names == ["stopdrag", "stopdrag", "stopdrag", "resetrobot", "disablerobot"], names
    assert sent[0].time_ns < restart.t_ns, "the latch's own StopDrag() came after the restart"
    assert sent[1].time_ns > restart.t_ns - int(5e6), "the restart's StopDrag() is not its first"
    if not ignored:
        return
    reset = rig.dashboard_named("resetrobot", restart.t_ns)[0]
    disable = rig.dashboard_named("disablerobot", restart.t_ns)[0]
    reset_s = (reset.time_ns - restart.t_ns) / 1e9
    disable_s = (disable.time_ns - reset.time_ns) / 1e9
    assert abs(reset_s - STOP_PLANNED_TIMEOUT_S) <= RUNG_TOLERANCE_S, reset_s
    assert abs(disable_s - STOP_RESET_TIMEOUT_S) <= RUNG_TOLERANCE_S, disable_s
    assert not rig.fake.snapshot().enabled, "the arm was not disabled"


@pytest.mark.parametrize("reply", ["answered-ignored", "never-answered"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_only_an_answered_stop_drag_is_followed_by_another(
    core_factory: CoreFactory, reserved: bool, reply: str
) -> None:
    """Ruling 135(a), `motion.md` 12 as amended: Stop pressed in drag mode of ours. A `StopDrag()`
    the controller ANSWERS and ignores (`stop_drag_ignored`) is followed by exactly one more in
    this run of the sequence; one it never answers (`silent_commands`) is followed by NO other
    `StopDrag()` for that latch (ruling 127(b): the next rung is the remedy), on one connection
    and on two. Either way the reset and disable rungs follow and end drag mode, the arm
    disabled; no restart (drag mode is off when the sequence is at rest). Only the count of
    `StopDrag()` is asserted here: the rungs' times are those of `test_stop_carrying.py`.

    Proven by breaking the product: the condition `ended == "reply"` removed in
    `_end_stop_exchange_locked` made the never-answered cases fail (a second `StopDrag()` after
    the reply timeout)."""
    rig = _rig(core_factory, reserved=reserved)
    rig.start_drag()
    if reply == "never-answered":
        rig.fake.faults.silent_commands = frozenset({"stopdrag"})
    else:
        rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_stop_event("at_rest", t0, timeout_s=8.0)
    t_rest = time.perf_counter_ns()
    rig.fake.faults.silent_commands = frozenset()
    stays(lambda: not rig.dashboard_named("stopdrag", t_rest), 0.5, "a StopDrag() after rest")
    expected = 1 if reply == "never-answered" else 2
    assert rig.drag_commands(t0) == ["stopdrag"] * expected, rig.drag_commands(t0)
    assert len(rig.dashboard_named("resetrobot", t0)) == 1
    assert len(rig.dashboard_named("disablerobot", t0)) == 1
    assert _restarts(rig, t0) == []
    snap = rig.fake.snapshot()
    assert (snap.enabled, snap.dragging) == (False, False), snap


@pytest.mark.serial  # a: StopDrag() within 0.1 s of drag mode coming on
def test_drag_mode_started_from_outside_under_a_latched_stop_at_rest_is_ended(
    core_factory: CoreFactory,
) -> None:
    """Ruling 134(b): drag mode turned on from outside (`set_dragging`) under a latched Stop at
    rest, the arm enabled: the same restart as above; `StopDrag()` within 0.1 s of drag mode
    coming on, drag mode off, the latch kept; Clear Stop refused `stop_in_progress` until the
    restarted sequence is at rest."""
    rig = _rig(core_factory)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    _wait_at_rest_latched(rig)
    time.sleep(0.1)
    t_on = time.perf_counter_ns()
    rig.fake.set_dragging(True)
    watch = ClearStopWatch(rig, timeout_s=4.0)
    assert watch.codes() == {"stop_in_progress"}, watch.codes()
    notices = _restarts(rig, t0)
    assert len(notices) == 1
    _restart_notice_ok(notices[0])
    commands = _stop_commands(rig, t_on)
    assert [r.name for r in commands] == ["stopdrag"], [r.name for r in commands]
    assert (commands[0].time_ns - t_on) / 1e9 <= 0.1
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < watch.accepted_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats
    assert not rig.fake.snapshot().dragging


@pytest.mark.parametrize("case", ["arm-disabled", "no-drag-grant"])
def test_drag_mode_under_stop_where_the_rule_does_not_apply_sends_nothing(
    core_factory: CoreFactory, case: str
) -> None:
    """Ruling 134(b): the rule needs an arm that reads enabled and the `drag` grant. Drag mode
    turned on from outside under a latched Stop at rest, with the arm disabled, or on a robot
    without `drag` in its grant (the arm enabled): no Stop command, no notice, for 1.5 s."""
    if case == "arm-disabled":
        rig = _rig(core_factory, enable=False)
        rig.wait_state(RobotState.DISABLED)
    else:
        granted = frozenset(c for c in ALL_CAPABILITIES if c is not Capability.DRAG)
        rig = _rig(core_factory, granted=granted)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    _wait_at_rest_latched(rig)
    rig.fake.set_dragging(True)
    wait_until(lambda: _core_sees_drag(rig), 2.0, "the core sees drag mode on")
    stays(lambda: not _stop_commands(rig, t0), NOTHING_S, "a Stop command was sent")
    codes = {e.data.get("code") for e in rig.events_of("notice", t0)}
    assert not codes & {RESTART_CODE, GIVE_UP_CODE}, codes
    assert rig.fake.snapshot().dragging
    rig.fake.set_dragging(False)


def test_at_most_three_restarts_per_latch_then_the_error_notice_and_nothing_more(
    core_factory: CoreFactory,
) -> None:
    """Ruling 134(b): the fake turning drag mode on again whenever the sequence is at rest after a
    `StopDrag()`: exactly three restarts (three `warning` notices), then the `error` notice
    `drag_on_under_stop` with its exact text, then no drag command for 3 s, and no other Stop
    command either.

    Proven by breaking the product: the bound removed (`record.restarts >= _DRAG_RESTARTS_MAX`
    never true) made it fail (a fourth restart)."""
    rig = _rig(core_factory)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    for round_ in range(4):
        _wait_at_rest_latched(rig)
        wait_until(lambda: not _core_sees_drag(rig), 2.0, "drag mode seen off")
        t_on = time.perf_counter_ns()
        rig.fake.set_dragging(True)
        if round_ < 3:
            wait_until(lambda n=round_: len(_restarts(rig, t0)) == n + 1, 2.0, "a restart")
            rig.wait_dashboard("stopdrag", t_on, timeout_s=2.0)
            wait_until(lambda: not rig.fake.snapshot().dragging, 2.0, "drag mode off")
    wait_until(lambda: bool(rig.notices(GIVE_UP_CODE, t0)), 2.0, "the error notice")
    t_given_up = time.perf_counter_ns()
    stays(lambda: not _stop_commands(rig, t_given_up), QUIET_S, "a Stop command after giving up")
    codes = [
        (e.level, e.data.get("code"))
        for e in rig.events_of("notice", t0)
        if e.data.get("code") in (RESTART_CODE, GIVE_UP_CODE)
    ]
    assert codes == [*[("warning", RESTART_CODE)] * 3, ("error", GIVE_UP_CODE)], codes
    assert rig.notices(GIVE_UP_CODE, t0)[0].message == GIVE_UP_TEXT
    assert rig.fake.snapshot().dragging
    _assert_same_latch(rig, t0, "operator")
    assert rig.drag_commands(t0) == ["stopdrag"] * 3
    # Ruling 137(i): the guard holds Clear Stop only until the dashboard has given up for the
    # latch; then Clear Stop IS accepted, with drag mode still on and the arm enabled.
    view = _view(rig)
    assert view is not None
    assert (view.packet.drag_status, view.packet.enable_status) == (1, 1)
    tries = clear_stop_until_accepted(rig, GIVEN_UP_CLEAR_S)
    assert tries.codes() <= {"stop_in_progress"}, tries.codes()
    assert rig.fake.snapshot().dragging
    rig.fake.set_dragging(False)


@pytest.mark.serial  # a: the reset rung within 0.1 s of its time
def test_drag_mode_on_while_the_sequence_is_in_progress_gets_one_more_stop_drag_per_run(
    core_factory: CoreFactory,
) -> None:
    """Ruling 130(f) and 134(b): the arm drifting (the fake's joint speeds), Stop pressed (no drag
    mode: the latch sends no `StopDrag()`); drag mode turned on during the planned stop: one
    `StopDrag()`; the drift and drag mode turned on again: no second one in this run, no restart;
    the escalation goes on from the latch (reset, then disable, which ends drag mode), and the
    sequence reaches rest with the arm disabled."""
    rig = _rig(core_factory)
    drift = [3.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    rig.fake.set_joint_speeds(drift)
    wait_until(lambda: not rig.snap().control.at_rest, 2.0, "the arm drifting")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    latched = rig.wait_stop_event("latched", t0)
    time.sleep(0.2)
    assert _phase(rig) is StopPhase.PLANNED_STOP, "precondition: the sequence in progress"
    assert _stop_commands(rig, t0) == []
    t_on = time.perf_counter_ns()
    rig.fake.set_dragging(True)
    rig.wait_dashboard("stopdrag", t_on, timeout_s=1.0)
    wait_until(lambda: not rig.fake.snapshot().dragging, 1.0, "drag mode off")
    rig.fake.set_joint_speeds(drift)  # the fake's StopDrag() stops the drift: drift again
    rig.fake.set_dragging(True)
    rig.wait_stop_event("at_rest", t0, timeout_s=5.0)
    assert rig.drag_commands(t0) == ["stopdrag"], rig.drag_commands(t0)
    assert _restarts(rig, t0) == []
    reset = rig.dashboard_named("resetrobot", t0)[0]
    assert abs((reset.time_ns - latched.t_ns) / 1e9 - STOP_PLANNED_TIMEOUT_S) <= RUNG_TOLERANCE_S
    assert rig.dashboard_named("disablerobot", t0)
    assert not rig.fake.snapshot().enabled
    assert not rig.fake.snapshot().dragging
    time.sleep(0.3)
    assert _restarts(rig, t0) == []


def test_drag_mode_under_a_fault_latch_at_rest_restarts_from_the_planned_stop_rung(
    core_factory: CoreFactory,
) -> None:
    """`motion.md` 12, decided for a fault latch: the rule names no kind of latch, and the restart
    is "not a fault latch". A fault latch (a `stop` the server builds with cause `halt_failed`:
    `ResetRobot()` at once) at rest, then drag mode on from outside: the restart notice,
    `StopDrag()` first and alone (no second `ResetRobot()` at once), drag mode off, the cause
    `halt_failed` kept, one latch."""
    rig = _rig(core_factory)
    t0 = time.perf_counter_ns()
    assert rig.server_command(CommandKind.STOP, cause="halt_failed").accepted
    latched = rig.wait_stop_event("latched", t0)
    assert latched.data["phase"] == "reset_robot"
    rig.wait_dashboard("resetrobot", t0)
    _wait_at_rest_latched(rig)
    time.sleep(0.1)
    t_on = time.perf_counter_ns()
    rig.fake.set_dragging(True)
    watch = ClearStopWatch(rig, timeout_s=4.0)
    assert watch.codes() == {"stop_in_progress"}, watch.codes()
    assert len(_restarts(rig, t0)) == 1
    assert [r.name for r in _stop_commands(rig, t_on)] == ["stopdrag"]
    assert len(rig.dashboard_named("resetrobot", t0)) == 1
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < watch.accepted_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats
    assert {e.data.get("cause") for e in rig.stop_events(t0)} == {"halt_failed"}
    assert not rig.fake.snapshot().dragging


def test_a_restart_keeps_the_fence_and_admits_no_servoj_until_clear_stop(
    core_factory: CoreFactory,
) -> None:
    """Ruling 134(b): a restart never weakens what the Stop already did. A fault latch during a
    jog (fenced, `ResetRobot()` at once); at rest, drag mode on from outside: the restart. A jog
    is refused during the restart and after it, until Clear Stop; no `ServoJ` reaches the robot
    after the reset; after Clear Stop a jog works."""
    rig = _rig(core_factory)
    _, result = rig.jog(2, 1)
    assert result.accepted, result
    rig.wait_fake_moving(2, 0.5)
    t0 = time.perf_counter_ns()
    assert rig.server_command(CommandKind.STOP, cause="halt_failed").accepted
    rig.stop_heartbeats()
    reset = rig.wait_dashboard("resetrobot", t0)
    _wait_at_rest_latched(rig)
    rig.wait_fake_at_rest()
    t_on = time.perf_counter_ns()
    rig.fake.set_dragging(True)
    wait_until(lambda: bool(_restarts(rig, t_on)), 2.0, "the restart")
    _, refused = rig.jog(2, 1, heartbeats=False)
    assert not refused.accepted, refused
    wait_until(lambda: not rig.fake.snapshot().dragging, 2.0, "drag mode off")
    _wait_at_rest_latched(rig)
    _, refused = rig.jog(2, 1, heartbeats=False)
    assert not refused.accepted, refused
    time.sleep(0.2)
    rig.assert_no_servoj_after(reset)
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.jog_works()


def test_a_restart_keeps_a_reset_that_is_still_owed(core_factory: CoreFactory) -> None:
    """Ruling 134(b) with ruling 114(a): a fault latch whose `ResetRobot()` waits behind a held
    reply on the one connection; the sequence at rest, drag mode on from outside: the restart,
    and the reset is still owed: Clear Stop refused `stop_in_progress` until it is written; it is
    written once, before the restart's `StopDrag()` (the one Stop queue, in order of issue)."""
    rig = _rig(core_factory)
    time.sleep(0.6)  # the alarm refresh just made: the slow one below is the next exchange
    rig.fake.faults.reply_delay_by_command = {"geterrorid": SLOW_REPLY_S}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.REFRESH_ALARMS).accepted
    rig.wait_dashboard("geterrorid", t0)
    assert rig.server_command(CommandKind.STOP, cause="halt_failed").accepted
    _wait_at_rest_latched(rig, timeout_s=0.5)
    rig.fake.set_dragging(True)
    wait_until(lambda: bool(_restarts(rig, t0)), 0.5, "the restart while the reset is owed")
    assert rig.dashboard_named("resetrobot", t0) == [], "precondition: the reset not yet written"
    clear = rig.submit(CommandKind.CLEAR_STOP)
    assert (clear.accepted, clear.code) == (False, "stop_in_progress"), clear
    rig.fake.faults.reply_delay_by_command = {}
    reset = rig.wait_dashboard("resetrobot", t0, timeout_s=3.0)
    stop_drag = rig.wait_dashboard("stopdrag", t0, timeout_s=3.0)
    assert reset.time_ns < stop_drag.time_ns
    wait_until(lambda: not rig.fake.snapshot().dragging, 2.0, "drag mode off")
    rig.clear_stop()
    assert len(rig.dashboard_named("resetrobot", t0)) == 1


# -- ruling 137(b): the two records ---------------------------------------------------------------


def _restart_stop_event_ok(rig: DragRig, after_ns: int, cause: str) -> Event:
    """Ruling 137(e), RR-A-N1: the restart's change of phase publishes a `stop` event
    `escalated`, phase `planned_stop`, with the latch's cause."""
    escalated = [e for e in rig.stop_events(after_ns) if e.data.get("what") == "escalated"]
    assert escalated, [(e.data.get("what"), e.data.get("phase")) for e in rig.stop_events(after_ns)]
    first = escalated[0]
    assert (first.data.get("phase"), first.data.get("cause")) == ("planned_stop", cause), first.data
    return first


@pytest.mark.serial  # a: StopDrag() within 0.1 s of drag mode seen on
@pytest.mark.parametrize("arm", ["arm-enabled", "arm-disabled"])
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_drag_mode_on_at_rest_after_an_unanswered_stop_drag_is_acted_on(
    core_factory: CoreFactory, reserved: bool, arm: str
) -> None:
    """Ruling 137(b) (RR-A-M2), the reviewer's sequence: drag mode of ours; `StopDrag()` never
    answered (`silent_commands`); Stop pressed; drag mode ended by the fake 0.3 s later (the
    sequence at rest, the `StopDrag()` still unanswered); then, after its reply timeout and the
    reconnect of the connection that wrote it, drag mode turned on again.

    `arm-enabled`: the sequence is started again under the same latch (the `warning` notice, the
    `stop` event `escalated` with phase `planned_stop` and cause `operator`), `StopDrag()` is
    sent (once, within 0.1 s of the view), drag mode ends; Clear Stop, submitted every 5 ms from
    the first view that shows drag mode on, is refused `stop_in_progress` and never accepted
    while that view (or the fake robot) shows drag mode on with the arm enabled; accepted once it
    has ended. `arm-disabled` (the arm disabled from outside before drag mode came on): nothing
    is sent for 0.5 s and Clear Stop is accepted at its first try.

    Proven by breaking the product: the restart keyed on the ANSWERED record again
    (`_drag_on_under_stop_locked(now_ns, answered=True)` at rest) made `arm-enabled` fail (no
    restart, no `StopDrag()`: drag mode left on under the latch)."""
    rig = _rig(core_factory, reserved=reserved)
    rig.start_drag()
    rig.fake.faults.silent_commands = frozenset({"stopdrag"})
    before = _dashboard_conns(rig)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_stop_event("latched", t0)
    first = rig.wait_dashboard("stopdrag", t0, timeout_s=1.0)
    time.sleep(0.3)
    rig.fake.set_dragging(False)  # drag mode ends by itself; StopDrag() still unanswered
    rig.wait_stop_event("at_rest", t0, timeout_s=1.0)
    _wait_new_connection(rig, before, first.time_ns + int(REPLY_TIMEOUT_S * 1e9))
    rig.fake.faults.silent_commands = frozenset()
    assert _phase(rig) is StopPhase.AT_REST
    assert rig.snap().control.stop.latched
    assert [r.name for r in _stop_commands(rig, t0)] == ["stopdrag"]
    if arm == "arm-disabled":
        rig.fake.set_power(powered=True, enabled=False)
        wait_until(
            lambda: (v := _view(rig)) is not None and v.packet.enable_status == 0,
            2.0,
            "the core sees the arm disabled",
        )
        t_on = time.perf_counter_ns()
        rig.fake.set_dragging(True)
        wait_until(lambda: _core_sees_drag(rig), 2.0, "the core sees drag mode on")
        stays(lambda: not _stop_commands(rig, t_on), 0.5, "a Stop command with the arm disabled")
        assert _restarts(rig, t_on) == []
        result = rig.submit(CommandKind.CLEAR_STOP)
        assert result.accepted, result
        rig.fake.set_dragging(False)
        return
    t_on = time.perf_counter_ns()

    def seen_on() -> bool:
        view = _view(rig)
        return view is not None and view.packet.drag_status == 1 and view.t_rx_ns > t_on

    with ClearStopPoller(rig, 0.005, 6.0, seen_on) as poller:
        rig.fake.set_dragging(True)
        accepted = poller.wait_accepted()
    assert poller.started_ns is not None
    sent = _stop_commands(rig, t_on)
    seen = {
        "sent": [(r.name, r.connection_id, (r.time_ns - t_on) / 1e6) for r in sent],
        "started_ms": (poller.started_ns - t_on) / 1e6,
        "accepted_ms": (accepted.t_ns - t_on) / 1e6,
        "codes": poller.codes(),
    }
    assert not poller.violations(), (poller.violations(), seen)
    assert poller.codes() == {"stop_in_progress"}, seen
    notices = _restarts(rig, t_on)
    assert len(notices) == 1, seen
    _restart_notice_ok(notices[0])
    _restart_stop_event_ok(rig, t_on, "operator")
    assert [r.name for r in sent] == ["stopdrag"], seen
    assert (sent[0].time_ns - poller.started_ns) / 1e9 <= 0.1, seen
    assert accepted.t_ns > sent[0].time_ns, seen
    assert not rig.fake.snapshot().dragging
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < accepted.t_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats


@pytest.mark.parametrize("where", ["queued", "exchange-open"])
def test_while_the_latchs_stop_drag_is_queued_or_open_drag_mode_on_at_rest_gets_nothing_more(
    core_factory: CoreFactory, where: str
) -> None:
    """Ruling 137(b), `motion.md` 12: "While a `StopDrag()` of the latch is still queued or its
    exchange open, neither is done." Stop pressed in drag mode of ours with the latch's
    `StopDrag()` held: `queued` behind a `GetErrorID()` whose reply the fake holds 1.0 s, or
    `exchange-open` (its own reply held 1.0 s; the fake acts on it at the reply). Drag mode ends
    by itself (the sequence at rest) and comes on again while it is held: no second `StopDrag()`
    and no restart until it is written and answered; it then ends drag mode, and that is the
    latch's only `StopDrag()`. Clear Stop every 5 ms from the first view that shows drag mode on
    is refused `stop_in_progress` meanwhile and accepted once drag mode is off."""
    rig = _rig(core_factory)
    rig.start_drag()
    if where == "queued":
        held_ns = _hold_main_connection(rig)
        free_ns = rig.dashboard_named("geterrorid", held_ns)[0].time_ns + int(SLOW_REPLY_S * 1e9)
    else:
        rig.fake.faults.reply_delay_by_command = {"stopdrag": HELD_STOP_DRAG_S}
    t0 = time.perf_counter_ns()
    try:
        assert rig.stop().accepted
        if where == "exchange-open":
            first = rig.wait_dashboard("stopdrag", t0, timeout_s=1.0)
            free_ns = first.time_ns + int(HELD_STOP_DRAG_S * 1e9)
        else:
            assert not rig.dashboard_named("stopdrag", t0), "precondition: StopDrag() queued"
        rig.fake.set_dragging(False)
        _wait_at_rest_latched(rig, timeout_s=0.5)
        t_on = time.perf_counter_ns()

        def seen_on() -> bool:
            view = _view(rig)
            return view is not None and view.packet.drag_status == 1 and view.t_rx_ns > t_on

        with ClearStopPoller(rig, 0.005, 4.0, seen_on) as poller:
            rig.fake.set_dragging(True)
            wait_until(seen_on, 1.0, "the core sees drag mode on")
            expected = 0 if where == "queued" else 1
            stays(
                lambda: (
                    len(rig.dashboard_named("stopdrag", t0)) == expected and not _restarts(rig, t0)
                ),
                (free_ns - time.perf_counter_ns()) / 1e9 - 0.03,
                "a second StopDrag() or a restart while the latch's StopDrag() is held",
            )
            accepted = poller.wait_accepted()
    finally:
        rig.fake.faults.reply_delay_by_command = {}
    seen = {
        "stopdrag_ms": [(r.time_ns - t_on) / 1e6 for r in rig.dashboard_named("stopdrag", t0)],
        "free_ms": (free_ns - t_on) / 1e6,
        "accepted_ms": (accepted.t_ns - t_on) / 1e6,
        "refused_while_on": poller.refused_while_on(),
    }
    assert not poller.violations(), (poller.violations(), seen)
    assert poller.codes() == {"stop_in_progress"}, seen
    assert len(rig.dashboard_named("stopdrag", t0)) == 1, seen
    assert _restarts(rig, t0) == [], seen
    assert not rig.fake.snapshot().dragging, seen


# -- ruling 137(i): Clear Stop's guard for drag mode ----------------------------------------------


@pytest.mark.serial  # a: Clear Stop every 2 ms, polled from within 0.05 s of the latch
@pytest.mark.parametrize(
    ("ignored", "stop_drag_held"),
    [(False, False), (True, False), (True, True)],
    ids=["stop-drag-obeyed", "stop-drag-ignored", "stop-drag-ignored-reply-held"],
)
@pytest.mark.parametrize("reserved", [False, True], ids=["one-connection", "reserved"])
def test_clear_stop_every_2_ms_is_never_accepted_while_the_newest_view_shows_drag_mode_on(
    core_factory: CoreFactory, reserved: bool, ignored: bool, stop_drag_held: bool
) -> None:
    """Ruling 137(i): the case of `test_start_drag_in_flight_at_stop_restarts_the_sequence_under_
    the_same_latch` (the one that let Clear Stop through 8 runs in 40 before the correction), in
    its four variants, with Clear Stop submitted every 2 ms: not one is accepted between the
    first view that shows drag mode on with the arm enabled and the first fresh view that shows
    it off or the arm disabled (a try counts when the newest view showed it both just before and
    just after the submit); every refusal is `stop_in_progress`; Clear Stop is accepted within
    7 s of the latch, with drag mode off.

    In those four the drag guard is the only guard that holds Clear Stop back for a window that
    may be empty (T7.16j, measured on the broken product of B024 with every G2 guard recorded at
    every try): the restart is due from the first view that shows drag mode on (about 505 ms
    after the latch), the guard of ruling 143(a) lifts at the first view sent more than 10 ms
    after `StartDrag()`'s end (about 513 ms), and the supervisor's cycle (20 ms) restarts the
    sequence, which refuses `stop_in_progress` by itself, before that lift in about one run of
    two with the reserved connection and one of ten with one connection. So two more variants,
    `stop-drag-ignored-reply-held`, hold the reply of every `StopDrag()` `STOP_DRAG_HELD_S`, so
    that the latch's own ends after `StartDrag()` has ended and been settled: from that end on
    drag mode is on, the sequence at rest and no other guard holds, and the restart is not yet
    due, for at least the allowance of ruling 179(b) (10 ms: no view the robot sent before then
    counts as showing drag mode on after that `StopDrag()`). Each asserts that it reached that
    window: a try refused there with the newest view showing drag mode on, between that end
    (`arrival + STOP_DRAG_HELD_S`, never later than the true end) and the restart's
    `StopDrag()`.

    The polling starts at the latch. Before ruling 143(a) it had to start at the first view that
    showed drag mode on: polled from the latch, Clear Stop was accepted 3 to 15 ms after it in
    all four variants, before `StartDrag()` had acted (the report of T6.28-tests), and the case
    never reached its drag mode under the latch. Ruling 143(a) closed that: Clear Stop now waits
    for the `StartDrag()` in flight at the latch and one view after its end
    (`tests/faults/test_clear_stop_window.py` tests that window itself); here every try from
    the latch on is kept, so the guard of ruling 137(i) is exercised in the same run.

    Proven by breaking the product: Clear Stop's drag guard removed (`_drag_restart_due_locked`
    not consulted for `clear_stop`) made it fail (accepted with the newest view showing drag
    mode on, between the view and the supervisor's restart). T7.16j: before the two variants
    with the reply held, the whole test passed on that break in 2 runs of 75; with them, each of
    the two fails on it in 50 runs of 50."""
    rig = _rig(core_factory, reserved=reserved)
    rig.fake.faults.reply_delay_by_command = {"startdrag": START_DRAG_HELD_S}
    if stop_drag_held:
        rig.fake.faults.reply_delay_by_command["stopdrag"] = STOP_DRAG_HELD_S
    rig.fake.faults.stop_drag_ignored = ignored
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    rig.wait_dashboard("startdrag", t0)
    assert rig.stop().accepted
    with ClearStopPoller(rig, 0.002, 7.0) as poller:  # from the latch (ruling 143(a))
        accepted = poller.wait_accepted()
    latched = rig.wait_stop_event("latched", t0)
    assert poller.started_ns is not None
    seen = {
        "started_ms": (poller.started_ns - latched.t_ns) / 1e6,
        "accepted_ms": (accepted.t_ns - latched.t_ns) / 1e6,
        "tries": len(poller.tries),
        "refused_while_on": poller.refused_while_on(),
        "codes": poller.codes(),
        "stop_commands": [
            (r.name, r.connection_id, (r.time_ns - latched.t_ns) / 1e6)
            for r in _stop_commands(rig, t0)
        ],
    }
    assert not poller.violations(), (poller.violations(), seen)
    assert (poller.started_ns - latched.t_ns) / 1e9 < 0.05, seen  # polled from the latch
    assert poller.codes() == {"stop_in_progress"}, seen  # refused from the latch on
    if reserved or ignored:
        # Drag mode comes on after the latch's StopDrag() was answered: the guard was exercised.
        assert poller.refused_while_on() > 0, seen
    if stop_drag_held:
        # The window where only the drag guard holds Clear Stop was reached (see the docstring).
        stop_drags = [r for r in _stop_commands(rig, t0) if r.name == "stopdrag"]
        assert len(stop_drags) >= 2, seen  # the latch's and the restart's
        ended_ns = stop_drags[0].time_ns + int(STOP_DRAG_HELD_S * 1e9)
        alone = [
            t
            for t in poller.tries
            if ended_ns < t.t_ns < stop_drags[1].time_ns and t.on_before and t.on_after
        ]
        assert alone, seen
    assert not rig.fake.snapshot().dragging, seen
    whats = [e.data.get("what") for e in rig.stop_events(t0) if e.t_ns < accepted.t_ns]
    assert whats.count("latched") == 1, whats
    assert "cleared" not in whats, whats


@pytest.mark.serial  # a: Clear Stop accepted within 2.0 s of the feedback's return
@pytest.mark.parametrize("back_with", ["drag-mode-off", "drag-mode-on"])
def test_with_feedback_stale_clear_stop_is_refused_feedback_not_fresh_until_it_returns(
    core_factory: CoreFactory, back_with: str
) -> None:
    """Ruling 137(i) and G2: the drag guard reads only a fresh view; stale feedback is G2's own
    refusal. Stop at rest, the sequence at rest; the fake's feedback silenced until the core's
    view is stale; drag mode turned on meanwhile (the core cannot see it). Clear Stop every 5 ms
    for 0.5 s is never accepted: refused `feedback_not_fresh` while the view is stale, and
    `state_refused` once the silent feedback link is down (0.25 s, `disconnected`). The
    feedback returns:
    `drag-mode-off` (drag mode ended before): Clear Stop accepted within 2.0 s, nothing sent;
    `drag-mode-on`: the restart, `StopDrag()`, Clear Stop refused `stop_in_progress` while drag
    mode is seen on, accepted once it has ended."""
    rig = _rig(core_factory)
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    _wait_at_rest_latched(rig)
    try:
        rig.fake.faults.feedback_silent = True
        wait_until(
            lambda: (
                (v := _view(rig)) is None
                or time.perf_counter_ns() - v.t_rx_ns > (F1_STALE_S + 0.02) * 1e9
            ),
            2.0,
            "the core's view stale",
        )
        rig.fake.set_dragging(True)
        codes: list[str | None] = []
        end = time.perf_counter() + 0.5
        while time.perf_counter() < end:
            result = rig.submit(CommandKind.CLEAR_STOP)
            assert not result.accepted, f"Clear Stop accepted with stale feedback: {codes}"
            codes.append(result.code)
            time.sleep(0.005)
        # Stale after 0.1 s: G2's own refusal. Silent for 0.25 s, the feedback link is down and
        # the state `disconnected` refuses first (the table of core.md 7.3).
        assert "feedback_not_fresh" in codes, set(codes)
        assert set(codes) <= {"feedback_not_fresh", "state_refused"}, set(codes)
        if back_with == "drag-mode-off":
            rig.fake.set_dragging(False)
        t_back = time.perf_counter_ns()
    finally:
        rig.fake.faults.feedback_silent = False
    with ClearStopPoller(rig, 0.005, 5.0) as poller:
        accepted = poller.wait_accepted()
    seen = {"accepted_ms": (accepted.t_ns - t_back) / 1e6, "codes": poller.codes()}
    assert not poller.violations(), (poller.violations(), seen)
    stale = {"feedback_not_fresh", "state_refused"}  # until the feedback link is up again
    if back_with == "drag-mode-off":
        assert poller.codes() <= stale, seen
        assert (accepted.t_ns - t_back) / 1e9 <= 2.0, seen
        assert _stop_commands(rig, t0) == []
        return
    assert poller.codes() <= stale | {"stop_in_progress"}, seen
    assert poller.refused_while_on() > 0, seen
    assert len(_restarts(rig, t_back)) == 1, seen
    assert [r.name for r in _stop_commands(rig, t0)] == ["stopdrag"], seen
    assert accepted.t_ns > rig.dashboard_named("stopdrag", t0)[0].time_ns
    assert not rig.fake.snapshot().dragging


# -- ruling 134(c): an operation's command queued before the latch --------------------------------


def _hold_main_connection(rig: DragRig) -> int:
    """A `GetErrorID()` written whose reply the fake holds `SLOW_REPLY_S`: the next job waits."""
    time.sleep(0.6)  # just after a periodic alarm refresh, so ours is written at once
    rig.fake.faults.reply_delay_by_command = {"geterrorid": SLOW_REPLY_S}
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.REFRESH_ALARMS).accepted
    rig.wait_dashboard("geterrorid", t0)
    return t0


class TakeGate:
    """The worker's take of an operation's command from the job queue, held once taken and
    before the worker's check under the state lock: the instant between "taken from the queue"
    and "written" that ruling 134(c) is about, which cannot be produced from outside. Reaching
    inside the core this way is the allowance of ruling 112(d) (the T6.25 tests brief, as for the
    manager's stall); the job is passed through unchanged."""

    def __init__(self, rig: DragRig, command_prefix: str) -> None:
        self._queue = rig.core.job_queue
        self._inner = self._queue.get
        self._prefix = command_prefix
        self.taken = threading.Event()
        self._gate = threading.Event()
        self._queue.get = self  # type: ignore[method-assign]
        # a worker already waiting inside the queue's own `get` comes back and calls this one
        self._queue.kick()

    def __call__(self, timeout_s: float, *, skip_stop: bool = False) -> Any:
        job = self._inner(timeout_s, skip_stop=skip_stop)
        if job is not None and not self.taken.is_set() and job.command.startswith(self._prefix):
            self.taken.set()
            self._gate.wait(10.0)
        return job

    def release(self) -> None:
        self._gate.set()


OPERATIONS = [
    (CommandKind.DRAG_START, "startdrag", "StartDrag"),
    (CommandKind.ENABLE, "enablerobot", "EnableRobot"),
    (CommandKind.POWER_ON, "poweron", "PowerOn"),
    (CommandKind.CLEAR_ERROR, "clearerror", "ClearError"),
]


@pytest.mark.parametrize("where", ["queued", "taken"])
@pytest.mark.parametrize(("kind", "command", "prefix"), OPERATIONS, ids=[o[1] for o in OPERATIONS])
def test_an_operation_command_from_before_a_stop_latch_is_never_written(
    core_factory: CoreFactory, kind: CommandKind, command: str, prefix: str, where: str
) -> None:
    """Ruling 134(c): an operation accepted, its command not yet written when Stop is pressed:
    `queued`, waiting in the queue behind a held `GetErrorID()` reply; `taken`, taken from the
    queue by the worker and held there (`TakeGate`) until after the latch. Either way the
    command is never written (1 s after the worker went on), and the operation ends as Stop
    ends it, `failed` with `stopped`.

    Proven by breaking the product: `_operation_job_wanted_locked` made to return True made the
    `taken` cases fail (the command written after the latch). Removing only its last clause (the
    latch number) changed nothing: the latch ends every pending operation but a disable, so the
    clause "its operation is still the pending one" already refuses the job (see the report).
    The `queued` cases are kept from being written by the latch's dropping of the operation's
    queued jobs; they pass with either break."""
    if kind is CommandKind.POWER_ON:
        rig = drag_rig(
            core_factory,
            enable=False,
            fake_config=FakeRobotConfig(time_scale=20.0, initial_powered=False),
        )
        rig.wait_state(RobotState.POWERED_OFF)
    elif kind is CommandKind.CLEAR_ERROR:
        rig = drag_rig(core_factory, enable=False)
        rig.fake.set_alarms(controller=[17])
        rig.wait_state(RobotState.ERROR)
    else:
        rig = drag_rig(core_factory, enable=kind is CommandKind.DRAG_START)
    _registered(rig)
    gate: TakeGate | None = None
    if where == "queued":
        t0 = _hold_main_connection(rig)
    else:
        rig.wait_core_at_rest()
        gate = TakeGate(rig, prefix)
        t0 = time.perf_counter_ns()
    try:
        result = rig.submit(kind, confirmation_ok=True)
        assert result.accepted, result
        if gate is not None:
            assert gate.taken.wait(2.0), "the worker took the command"
        assert rig.snap().control.operation is not None
        assert rig.stop().accepted
        end = rig.operation_end(kind.value, t0, timeout_s=3.0)
        assert (end.data["what"], end.data["code"]) == ("failed", "stopped"), end.data
    finally:
        rig.fake.faults.reply_delay_by_command = {}
        if gate is not None:
            gate.release()
    if where == "queued":
        wait_until(
            lambda: len(rig.dashboard_named("geterrorid", t0)) >= 2, 3.0, "the held reply over"
        )
    stays(lambda: not rig.dashboard_named(command, t0), 1.0, f"{command} written after Stop")


def test_a_disable_queued_before_the_latch_is_written_and_one_under_it_at_once(
    core_factory: CoreFactory,
) -> None:
    """Ruling 134(c): a disable is the exception. One accepted while the main connection waits
    for a held reply, then Stop: `DisableRobot()` is written after the reply and the operation
    succeeds. Then, enabled again, Stop at rest and Disable pressed under the latch:
    `DisableRobot()` written within 0.1 s."""
    rig = _rig(core_factory)
    t0 = _hold_main_connection(rig)
    assert rig.submit(CommandKind.DISABLE).accepted
    assert rig.stop().accepted
    held = rig.dashboard_named("geterrorid", t0)[0]
    rig.fake.faults.reply_delay_by_command = {}
    disable = rig.wait_dashboard("disablerobot", t0, timeout_s=3.0)
    assert (disable.time_ns - held.time_ns) / 1e9 >= SLOW_REPLY_S - 0.05
    end = rig.operation_end("disable", t0)
    assert end.data["what"] == "succeeded", end.data
    rig.clear_stop()
    rig.enable()
    assert rig.stop().accepted
    _wait_at_rest_latched(rig)
    t1 = time.perf_counter_ns()
    result = rig.submit(CommandKind.DISABLE)
    assert result.accepted, result
    disable = rig.wait_dashboard("disablerobot", t1, timeout_s=1.0)
    assert (disable.time_ns - t1) / 1e9 <= 0.1
    rig.wait_state(RobotState.DISABLED)
    assert rig.snap().control.stop.latched
