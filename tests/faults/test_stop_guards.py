"""T6.29 tests through the core on the fake robot: BOARD.md rulings 141(b) to (e) and 142(a)
(`core.md` 7.3: G3, G4 and `power_on` as amended; `motion.md` 12: "motionless" and the drag flag
on an arm that reads enabled).

- 141(b): an arm that reports the drag flag on with `enable_status` 0 after a Stop in drag mode
  whose `StopDrag()` was ignored: the sequence reaches at rest once the arm reads disabled and
  still, the E-stop instruction is not shown, Clear Stop is accepted, the state is `DISABLED`
  (D7 comes before the drag flag's D10) and nothing is sent. (With the arm ENABLED and the flag
  on the sequence still escalates: `test_drag_faults.py::
  test_stop_in_drag_mode_whose_stop_drag_is_ignored_escalates_on_the_ordinary_schedule`.)
- 141(c), 142(a): under a latched Stop `enable` and `power_on` are refused `stop_in_progress`
  while the sequence is in progress, while its `DisableRobot()` is outstanding and while a
  restart is due, and nothing is sent; at rest with nothing outstanding Enable is accepted, the
  state stays `STOP_LATCHED`, no motion starts, and Clear Stop gives `ENABLED_IDLE`; Enable
  every 5 ms through a whole escalating sequence never writes `EnableRobot()` before the arm has
  read disabled and the sequence is at rest.
- 141(d): an operator's Disable in the external-control state inside the 1.5 s after the
  sequence's `DisableRobot()` sends no second one; whether a `StopDrag()` was issued before or
  after another ended is decided by the order of issue (the review's window, built by holding
  the supervisor's Stop step).
- 141(e): an owed reset refused by the client's allow-list is no longer owed and is logged at
  ERROR; `stop()` ends the core's threads within its bound while the reserved worker waits to
  reconnect or for the main link.

Measured real time: serial. Where a test reaches inside the core it says why in its docstring
(BOARD.md ruling 112(d)'s allowance).
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

from backend.core.snapshot import LinkState, StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.robot.dashboard import DRAG_COMMANDS, POWER_COMMANDS
from tests.conftest import CoreFactory
from tests.dragutil import DragRig
from tests.motionrig import FAST, LIMITS_DEG, MotionRig
from tests.stopcarryutil import (
    DRIFT,
    STOP_DISABLE_TIMEOUT_S,
    make_rig,
    prepare,
    server_stop,
    wait_reserved_up,
)
from tests.support import wait_until

QUERY_NAMES = frozenset({"robotmode", "geterrorid", "getangle", "getpose"})
STOP_BOUND_S = 3.0  # RobotCore.stop's budget, as the existing stop tests use it


def _phase(rig: MotionRig) -> StopPhase | None:
    return rig.snap().control.stop.phase


def _commands(rig: MotionRig, after_ns: int) -> list[tuple[str, int]]:
    return [
        (r.name, r.time_ns)
        for r in rig.fake.received()
        if r.port == "dashboard" and r.time_ns > after_ns and r.name not in QUERY_NAMES
    ]


def _enable(rig: MotionRig) -> Any:
    return rig.submit(CommandKind.ENABLE, confirmation_ok=True)


# -- 141(b): the drag flag on a disabled arm -----------------------------------------------------


def test_the_drag_flag_on_a_disabled_arm_does_not_hold_the_sequence(
    core_factory: CoreFactory,
) -> None:
    """Ruling 141(b), `motion.md` 12: once the arm reads disabled the drag flag no longer counts
    against "motionless". Proven by breaking the product (the `enable_status == 1` condition of
    the drag override removed): the sequence then never comes to rest."""
    rig = make_rig(core_factory, False)
    prepare(rig, False, drag=True)
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    disable = rig.wait_dashboard("disablerobot", t0, timeout_s=4.0)
    # A controller that keeps reporting drag_status 1 on the disabled arm (robot-day question).
    rig.fake.faults.feedback_field_overrides = {"drag_status": 1}
    try:
        wait_until(lambda: not rig.fake.snapshot().enabled, 2.0, "the fake arm disabled")

        def view_disabled() -> bool:
            feedback = rig.snap().feedback
            return (
                feedback is not None
                and feedback.packet.enable_status == 0
                and feedback.packet.drag_status == 1
            )

        wait_until(view_disabled, 2.0, "the view: disabled, drag flag on")
        t_view = time.perf_counter_ns()
        wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 1.0, "the sequence at rest")
        at_rest_s = (time.perf_counter_ns() - t_view) / 1e9
        # The E-stop instruction never shown: no escalation to estop_required, and none later.
        time.sleep(STOP_DISABLE_TIMEOUT_S + 0.2)  # past the E-stop rung's time from the disable
        assert rig.stop_event("escalated", t0, "estop_required") is None
        assert _phase(rig) is StopPhase.AT_REST
        t_clear = time.perf_counter_ns()
        result = rig.submit(CommandKind.CLEAR_STOP)
        assert result.accepted, result
        rig.wait_no_operation(3.0)
        # core.md 7.2: D7 (mode 4) comes before D10 (the drag flag): DISABLED.
        rig.wait_state(RobotState.DISABLED, 2.0)
        time.sleep(1.0)
        assert rig.snap().state is RobotState.DISABLED
        sent = [name for name, _ in _commands(rig, t_clear) if name != "continue"]
        assert sent == [], sent
        print(
            f"DisableRobot() at {(disable.time_ns - t0) / 1e9:.3f} s; at rest {at_rest_s:.3f} s "
            f"after the view read disabled; after Clear Stop: {_commands(rig, t_clear)}"
        )
    finally:
        rig.fake.faults.feedback_field_overrides = {}


# -- 141(c), 142(a): Enable and Power on under a latched Stop -------------------------------------


def _refused_in_progress(rig: MotionRig, kind: CommandKind, what: str) -> None:
    before = time.perf_counter_ns()
    result = rig.submit(kind, confirmation_ok=True)
    assert (result.accepted, result.code) == (False, "stop_in_progress"), (what, result)
    time.sleep(0.05)
    sent = [n for n, _ in _commands(rig, before) if n in ("enablerobot", "poweron")]
    assert sent == [], (what, sent)


def test_enable_is_refused_in_every_phase_of_an_escalating_sequence(
    core_factory: CoreFactory,
) -> None:
    """In the planned stop, the reset rung and the disable rung (drag mode on with its
    `StopDrag()` ignored: the arm is still, so only the new clause of G3 refuses)."""
    rig = make_rig(core_factory, False)
    prepare(rig, False, drag=True)
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_dashboard("stopdrag", t0)
    time.sleep(0.2)
    assert rig.snap().control.at_rest
    assert _phase(rig) is StopPhase.PLANNED_STOP
    _refused_in_progress(rig, CommandKind.ENABLE, "planned stop")
    reset = rig.wait_dashboard("resetrobot", t0, timeout_s=2.0)
    time.sleep(0.1)
    assert _phase(rig) is StopPhase.RESET_ROBOT
    _refused_in_progress(rig, CommandKind.ENABLE, "reset rung")
    time.sleep(0.4)
    _refused_in_progress(rig, CommandKind.ENABLE, "between the rungs")
    rig.wait_dashboard("disablerobot", reset.time_ns, timeout_s=2.0)
    rig.wait_stop_event("at_rest", t0, timeout_s=2.0)
    wait_until(lambda: _enable(rig).accepted, 2.0, "Enable accepted at rest")
    rig.wait_no_operation(3.0)
    assert rig.fake.snapshot().enabled


def test_power_on_is_refused_while_the_sequence_is_in_progress(core_factory: CoreFactory) -> None:
    """`core.md` 7.3: `power_on` under a latched Stop is refused as `enable` is by G3. The arm,
    disabled by the operator (so that powering it off from outside is no external-control
    observation, which needs an enabled session), drifts, Stop is pressed, and the arm is
    powered off from outside: state `POWERED_OFF`, the sequence armed and in progress. Once
    still and at rest, Power on is accepted."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    assert rig.submit(CommandKind.DISABLE).accepted
    rig.wait_no_operation(6.0)
    rig.wait_state(RobotState.DISABLED, 3.0)
    rig.fake.faults.reset_ignored = True
    rig.hand(DRIFT)
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.fake.set_power(powered=False, enabled=False)
    rig.wait_state(RobotState.POWERED_OFF, 2.0)
    assert rig.snap().control.stop.latched
    _refused_in_progress(rig, CommandKind.POWER_ON, "planned stop")
    rig.wait_dashboard("resetrobot", t0, timeout_s=2.0)
    _refused_in_progress(rig, CommandKind.POWER_ON, "reset rung")
    rig.let_go()
    rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    wait_until(lambda: rig.submit(CommandKind.POWER_ON).accepted, 2.0, "Power on accepted at rest")
    wait_until(lambda: rig.fake.snapshot().powered, 5.0, "the fake powered")


@pytest.mark.serial  # a: held 1.5 s -0.05/+0.1 from the disable's claim
def test_enable_is_refused_while_the_sequences_disable_is_outstanding(
    core_factory: CoreFactory,
) -> None:
    """The sequence at rest (the arm let go just after the disable rung's `DisableRobot()`,
    which the arm ignores), the `DisableRobot()` outstanding for 1.5 s from its claim: Enable is
    refused `stop_in_progress` and nothing is sent; after the 1.5 s it is accepted."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    f = rig.fake.faults
    f.reset_ignored = True
    f.disable_ignored = True
    rig.hand(DRIFT)
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    disable = rig.wait_dashboard("disablerobot", t0, timeout_s=4.0)
    rig.let_go()
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 1.0, "at rest")
    t_rest = time.perf_counter_ns()
    assert rig.fake.snapshot().enabled
    codes: list[str | None] = []
    accepted_ns = None
    while time.perf_counter_ns() - disable.time_ns < (STOP_DISABLE_TIMEOUT_S + 0.5) * 1e9:
        result = _enable(rig)
        if result.accepted:
            accepted_ns = time.perf_counter_ns()
            break
        codes.append(result.code)
        time.sleep(0.005)
    assert accepted_ns is not None, set(codes)
    assert set(codes) == {"stop_in_progress"}, set(codes)
    held_s = (accepted_ns - disable.time_ns) / 1e9
    # Outstanding until 1.5 s after its claim (a few ms before its arrival).
    assert STOP_DISABLE_TIMEOUT_S - 0.05 <= held_s <= STOP_DISABLE_TIMEOUT_S + 0.1, held_s
    # Nothing was sent while it was refused; the accepted one is written after its admission.
    enable = rig.wait_dashboard("enablerobot", t_rest, timeout_s=2.0)
    assert enable.time_ns > accepted_ns - 1_000_000, (enable.time_ns - accepted_ns) / 1e9
    print(f"Enable refused {len(codes)} times, accepted {held_s:.3f} s after DisableRobot()")


def test_enable_is_refused_while_a_restart_is_due(core_factory: CoreFactory) -> None:
    """At rest with nothing outstanding, but the newest view shows drag mode on with the arm
    enabled while the latch's `StopDrag()` is still in flight (so the restart waits for its end,
    ruling 137(b)): a restart is due, and Enable is refused `stop_in_progress`. The fake answers
    that `StopDrag()` 1.5 s late; drag mode is switched off and on again meanwhile. The session
    is not enabled (a lost link reset it, the arm still enabled), so that drag mode switched on
    from outside is no latched external-control observation (it needs an enabled session) and
    the state under the latch is `STOP_LATCHED`, where G3 guards Enable."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    rig.fake.drop_connections("dashboard")
    rig.wait_state(RobotState.ENABLED_UNCLAIMED, 5.0)
    rig.fake.set_dragging(True)
    wait_until(lambda: rig.snap().state is RobotState.EXTERNAL_CONTROL, 2.0, "drag elsewhere")
    assert not rig.snap().control.external_latched
    f = rig.fake.faults
    f.reply_delay_by_command = {"stopdrag": 1.5}
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    first = rig.wait_dashboard("stopdrag", t0)
    rig.fake.set_dragging(False)
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 1.0, "at rest")
    rig.fake.set_dragging(True)

    def drag_in_view() -> bool:
        feedback = rig.snap().feedback
        return feedback is not None and feedback.packet.drag_status == 1

    wait_until(drag_in_view, 1.0, "the view shows drag mode on")
    assert _phase(rig) is StopPhase.AT_REST, "precondition: no restart while StopDrag() is open"
    refused = 0
    while time.perf_counter_ns() - first.time_ns < 1.3e9:
        assert _phase(rig) is StopPhase.AT_REST
        _refused_in_progress(rig, CommandKind.ENABLE, "restart due")
        refused += 1
    assert refused >= 3
    # Its reply comes; the fake carried it out (drag mode off): no restart, and Enable accepted.
    f.reply_delay_by_command = {}
    wait_until(lambda: not rig.fake.snapshot().dragging, 2.0, "drag mode ended by StopDrag()")
    wait_until(lambda: _enable(rig).accepted, 2.0, "Enable accepted")


@pytest.mark.parametrize("how", ["stop_on_a_disabled_arm", "after_a_sequence_that_disabled_it"])
def test_enable_under_the_latch_at_rest_is_accepted_and_moves_nothing(
    core_factory: CoreFactory, how: str
) -> None:
    """Ruling 142(a): Enable under a latched Stop at rest with nothing outstanding is accepted;
    the arm is enabled, the state stays `STOP_LATCHED`, no motion can be started, and Clear Stop
    then gives `ENABLED_IDLE`."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    if how == "stop_on_a_disabled_arm":
        assert rig.submit(CommandKind.DISABLE).accepted
        wait_until(lambda: not rig.fake.snapshot().enabled, 3.0, "disabled")
        rig.wait_no_operation(6.0)
        rig.wait_core_at_rest()
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
    else:
        rig.fake.faults.reset_ignored = True
        rig.hand(DRIFT)
        wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
        t0 = time.perf_counter_ns()
        assert rig.stop().accepted
        rig.wait_dashboard("disablerobot", t0, timeout_s=4.0)
        wait_until(lambda: not rig.fake.snapshot().enabled, 2.0, "the sequence disabled it")
    rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    wait_until(lambda: _enable(rig).accepted, 1.0, "Enable accepted under the latch at rest")
    rig.wait_no_operation(6.0)
    assert rig.fake.snapshot().enabled
    snap = rig.snap()
    assert snap.state is RobotState.STOP_LATCHED, snap.state
    assert snap.control.stop.latched
    _, jog = rig.jog(1, 1, heartbeats=False)
    assert (jog.accepted, jog.code) == (False, "state_refused"), jog
    before = rig.fake.snapshot().servoj_total
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_IDLE, 3.0)
    assert rig.fake.snapshot().servoj_total == before


@pytest.mark.parametrize("how", ["stop_drag_ignored", "drifting_reset_ignored"])
def test_enable_every_5_ms_never_undoes_the_disable_rung(
    core_factory: CoreFactory, how: str
) -> None:
    """Enable (with a valid confirmation each time) every 5 ms from the latch through a whole
    escalating sequence: no `EnableRobot()` arrives before the sequence's `DisableRobot()` has
    arrived and the sequence's `at_rest` event; once at rest it is accepted."""
    rig = make_rig(core_factory, False)
    prepare(rig, False, drag=how == "stop_drag_ignored")
    if how == "stop_drag_ignored":
        rig.fake.faults.stop_drag_ignored = True
    else:
        rig.fake.faults.reset_ignored = True
        rig.hand(DRIFT)
        wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    codes: dict[str, int] = {}
    accepted_ns = None
    while time.perf_counter_ns() - t0 < 5e9:
        result = _enable(rig)
        if result.accepted:
            accepted_ns = time.perf_counter_ns()
            break
        codes[str(result.code)] = codes.get(str(result.code), 0) + 1
        time.sleep(0.005)
    assert accepted_ns is not None, codes
    rest = rig.wait_stop_event("at_rest", t0, timeout_s=1.0)
    disable = rig.wait_dashboard("disablerobot", t0, timeout_s=1.0)
    rig.wait_no_operation(6.0)
    enables = [t for n, t in _commands(rig, t0) if n == "enablerobot"]
    assert enables, "no EnableRobot() after Enable was accepted"
    first = enables[0]
    assert first > disable.time_ns, (first - t0, disable.time_ns - t0)
    assert first > rest.t_ns, (first - t0, rest.t_ns - t0)
    print(
        f"{how}: refusals {codes}; DisableRobot() {(disable.time_ns - t0) / 1e9:.3f} s, at rest "
        f"{(rest.t_ns - t0) / 1e9:.3f} s, Enable accepted {(accepted_ns - t0) / 1e9:.3f} s, "
        f"EnableRobot() {(first - t0) / 1e9:.3f} s"
    )


# -- 141(d) ----------------------------------------------------------------------------------------


def test_an_operators_disable_in_external_control_sends_no_second_disable(
    core_factory: CoreFactory,
) -> None:
    """Ruling 141(d), FS-N1: the outstanding `DisableRobot()` refuses `disable` in every state.
    The external latch is set during the planned stop (the speed ratio changed from outside), so
    the state after the disable rung is `EXTERNAL_CONTROL` with the arm enabled (it ignores the
    `DisableRobot()`) and at rest: G4's other clauses hold. Disable every 5 ms from the
    sequence's `DisableRobot()` for 1.3 s: refused `stop_in_progress`, no second one arrives.
    Proven by breaking the product (guard G4 of the state machine, `_g4` in
    `backend/core/state_machine.py`, refusing `stop_in_progress` only when the state is
    `STOP_LATCHED`)."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    f = rig.fake.faults
    f.reset_ignored = True
    f.disable_ignored = True
    rig.hand(DRIFT)
    wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm moving")
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.fake.set_speed_ratio(37.0)
    wait_until(lambda: rig.snap().control.external_latched, 2.0, "the external latch")
    first = rig.wait_dashboard("disablerobot", t0, timeout_s=4.0)
    rig.let_go()
    codes: dict[str, int] = {}
    states: set[str] = set()
    while time.perf_counter_ns() - first.time_ns < 1.3e9:
        result = rig.submit(CommandKind.DISABLE)
        assert not result.accepted, (result, (time.perf_counter_ns() - first.time_ns) / 1e9)
        codes[str(result.code)] = codes.get(str(result.code), 0) + 1
        states.add(result.state.value)
        time.sleep(0.005)
    assert rig.snap().state is RobotState.EXTERNAL_CONTROL
    assert rig.fake.snapshot().enabled
    assert codes.get("stop_in_progress", 0) > 50, codes
    disables = [t for n, t in _commands(rig, t0) if n == "disablerobot"]
    assert len(disables) == 1, disables
    print(f"Disable refused {codes} in states {states}")


def _hold_supervisor_stop_step(core: Any, hold: threading.Event, release: threading.Event) -> None:
    """Replace the core's Stop step with one that reads its clock, then, while `hold` is set,
    waits at the lock until `release` (the product's method body otherwise)."""

    def step() -> None:
        now_ns = time.perf_counter_ns()
        if hold.is_set():
            hold.clear()
            release.wait(3.0)  # test-only: bounded wait for the test thread's go-ahead
        with core._state_lock:
            control_before = core._control
            core._advance_stop_locked(now_ns)
            if core._control is not control_before or core._outbox:
                core._publish_locked(now_ns)
        core._flush_events()

    core._supervise_stop = step


def test_a_stop_drag_issued_after_another_ended_holds_the_restart_until_it_ends(
    core_factory: CoreFactory,
) -> None:
    """Ruling 141(d), FS-N2: the review's window. The supervisor reads its clock for a cycle,
    then is held at the lock while the latch's first `StopDrag()` (answered, drag mode left on)
    ends and a newer view arrives; in that same cycle it issues one more `StopDrag()`, so that
    the clock of the issue is EARLIER than the clock of the first one's end. That second one is
    answered 1.2 s late. Meanwhile drag mode is switched off (at rest) and on again: the restart
    must wait for the second `StopDrag()` to end, by the order of issue. Reaching inside: the
    supervisor's Stop step is replaced by a copy that can be held after reading its clock, which
    no input of the fake robot can do (BOARD.md ruling 112(d)'s allowance); the end of each
    exchange is observed by a wrapper. Proven by breaking the product (the order of issue
    replaced by the issue's clock): a restart is then spent while the second is in flight."""
    rig = make_rig(core_factory, False)
    prepare(rig, False, drag=True)
    core = rig.core
    f = rig.fake.faults
    f.stop_drag_ignored = True
    f.reply_delay_by_command = {"stopdrag": 0.3}
    hold, release = threading.Event(), threading.Event()
    _hold_supervisor_stop_step(core, hold, release)
    ends: list[tuple[str, str | None, int]] = []
    orig_end = core._end_stop_exchange_locked

    def end(claim: Any, ended: str | None) -> None:
        ends.append((claim.job.command, ended, time.perf_counter_ns()))
        orig_end(claim, ended)

    core._end_stop_exchange_locked = end
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    first = rig.wait_dashboard("stopdrag", t0)
    # Hold the next cycle once it has read its clock, before the first StopDrag() ends.
    hold.set()
    wait_until(lambda: not hold.is_set(), 1.0, "a supervisor cycle held")
    f.reply_delay_by_command = {"stopdrag": 1.2}  # the second one, answered late
    wait_until(lambda: any(e[0].startswith("StopDrag") for e in ends), 2.0, "the first's end")
    t_end = next(t for c, _, t in ends if c.startswith("StopDrag"))

    def view_after() -> bool:
        feedback = rig.snap().feedback
        return feedback is not None and feedback.t_rx_ns > t_end

    wait_until(view_after, 1.0, "a view newer than the first's end")
    release.set()
    second = rig.wait_dashboard("stopdrag", first.time_ns, timeout_s=1.0)
    # At rest while the second is in flight (drag mode off), then on again.
    rig.fake.set_dragging(False)
    wait_until(lambda: _phase(rig) is StopPhase.AT_REST, 1.0, "at rest")
    rig.fake.set_dragging(True)
    t_on = time.perf_counter_ns()
    wait_until(lambda: len([e for e in ends if e[0].startswith("StopDrag")]) >= 2, 3.0, "end")
    t_second_end = [t for c, _, t in ends if c.startswith("StopDrag")][1]
    restarts = rig.notices("stop_sequence_restarted", t0)
    early = [e.t_ns for e in restarts if e.t_ns < t_second_end]
    assert early == [], (
        f"a restart {(early[0] - t_on) / 1e9:.3f} s after drag mode came on, the second "
        f"StopDrag() (written {(second.time_ns - t0) / 1e9:.3f} s) still in flight until "
        f"{(t_second_end - t0) / 1e9:.3f} s"
    )
    # After its end the restart comes (drag mode is still on: it was ignored).
    wait_until(lambda: bool(rig.notices("stop_sequence_restarted", t0)), 1.0, "the restart")
    rig.fake.set_dragging(False)


# -- 141(e) ----------------------------------------------------------------------------------------


class _Lines(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.ERROR)
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


@pytest.fixture
def error_lines() -> Iterator[_Lines]:
    handler = _Lines()
    logger = logging.getLogger("cr3")
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)


def test_an_owed_reset_refused_by_the_allow_list_is_no_longer_owed(
    core_factory: CoreFactory, error_lines: _Lines
) -> None:
    """Ruling 141(e): today's allow-lists never refuse `ResetRobot()`; the day they do, an owed
    reset whose exchange ends `not_allowed` must not hold Clear Stop for ever. The core is built
    with an allow-list without `ResetRobot()`: its `_control_commands` is replaced before it
    starts (no configuration can make that list; BOARD.md ruling 112(d)'s allowance). A fault
    latch: nothing reaches the fake, an ERROR line says the owed reset was not sent, and Clear
    Stop is accepted once the arm is at rest. Proven by breaking the product (`not_allowed` no
    longer ending the owed reset): Clear Stop then refused for good."""
    base = core_factory(
        robot_id="r0",
        fake_config=FAST,
        robot_extra={"joint_limits_deg": [list(p) for p in LIMITS_DEG]},
        start=False,
    )
    base.core._control_commands = lambda: (POWER_COMMANDS - {"resetrobot"}) | DRAG_COMMANDS
    base.core.start()
    wait_until(lambda: base.core.snapshot().state is not RobotState.DISCONNECTED, 6.0, "links")
    rig = DragRig(base, "r0")
    rig.enable()
    t0 = time.perf_counter_ns()
    assert server_stop(rig).accepted
    rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    wait_until(
        lambda: rig.submit(CommandKind.CLEAR_STOP).accepted, 2.0, "Clear Stop accepted (not owed)"
    )
    assert "resetrobot" not in [n for n, _ in _commands(rig, t0)]
    assert any("ResetRobot()" in line and "no longer owed" in line for line in error_lines.lines), (
        error_lines.lines
    )


class _Failures(logging.Handler):
    """The times of the reserved worker's failed connects (its INFO line)."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.times_ns: list[int] = []

    def emit(self, record: logging.LogRecord) -> None:
        if "reserved Stop connection could not connect" in record.getMessage():
            self.times_ns.append(time.perf_counter_ns())


@pytest.fixture
def connect_failures() -> Iterator[_Failures]:
    handler = _Failures()
    logger = logging.getLogger("cr3.core.robot_core")
    level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    yield handler
    logger.removeHandler(handler)
    logger.setLevel(level)


@pytest.mark.serial  # a: stop() returns within 3 s, and within 0.5 s
@pytest.mark.parametrize("where", ["reconnect_back_off", "main_link_down"])
def test_stop_ends_every_thread_while_the_reserved_worker_waits(
    core_factory: CoreFactory, where: str, connect_failures: _Failures
) -> None:
    """Ruling 141(e): the reserved worker's waits sleep to a deadline in short slices and look at
    the stopping flag: `stop()` returns within the bound of the existing stop tests (3 s) with
    every thread of the core gone, while the reserved worker sleeps out a reconnect back-off
    (its connection dropped, the listener closed, its third connect failed: it now sleeps 2.0 s,
    `RETRY_DELAYS_S`) or waits for the main link (both connections down). Proven by breaking
    the product (the sliced sleep replaced by one `time.sleep` of the whole delay): `stop()`
    then took 2.0 s."""
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    conn = wait_reserved_up(rig)
    rig.fake.set_listening("dashboard", False)
    if where == "reconnect_back_off":
        rig.fake.drop_connection("dashboard", conn)
        wait_until(lambda: len(connect_failures.times_ns) >= 3, 5.0, "three failed connects")
        assert rig.snap().dashboard.state is LinkState.UP
    else:
        rig.fake.drop_connections("dashboard")
        wait_until(lambda: rig.snap().dashboard.state is not LinkState.UP, 3.0, "main down")
        time.sleep(0.5)
    rid = rig.robot_id
    t = time.perf_counter()
    rig.core.stop(timeout_s=STOP_BOUND_S)
    took_s = time.perf_counter() - t
    alive = [th.name for th in threading.enumerate() if th.name.startswith("cr3-")]
    alive = [name for name in alive if name.endswith(f"-{rid}")]
    assert alive == [], alive
    assert took_s < STOP_BOUND_S, took_s
    # The sliced sleep: well inside the 2.0 s back-off it would otherwise have slept out.
    assert took_s < 0.5, took_s
    print(f"{where}: stop() took {took_s:.3f} s")
