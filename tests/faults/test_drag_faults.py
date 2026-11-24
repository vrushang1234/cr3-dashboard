"""T6.9: drag mode under faults (M6 section 8.2 criteria 6, 7 and 9; section 13.2), through
`RobotCore` on the fake robot, black box.

Each drag fault of the fake robot (`start_drag_ignored`, `stop_drag_ignored`, `start_drag_delay_s`,
`drag_mode_not_reported`); a link drop, an alarm and the E-stop in drag mode; Stop in drag mode,
ours and not ours, with its schedule when `StopDrag()` is ignored; a fault latch in drag mode;
the server stopped in drag mode and started again. `gripper.md` 11.1 and 11.4 tabulate what each
of these must do; `motion.md` 12 gives the Stop schedule; BOARD.md rulings 74, 76, 84 to 86 and
114 the order of the Stop commands.

Tests that measure the product's reaction against the Stop schedule or the drag rules' times are
`serial` (M6 section 13.1; ruling 82).

Proven by breaking the product (M6 section 13.1): the docstrings of the tests concerned name the
change that made them fail (made in a scratch copy, run and reverted, never committed).

Cost: about 30 s of test time, of which about 10 s in the serial pass (4 tests).
"""

from __future__ import annotations

import time

import pytest

from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.dragutil import (
    DRAG_OPERATION_TIMEOUT_S,
    ELSEWHERE_MESSAGE,
    SESSION_NOTICE,
    DragRig,
    drag_rig,
)
from tests.motionrig import (
    RUNG_TOLERANCE_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    stays,
)
from tests.support import wait_until

# A drag_start whose StartDrag() takes effect this long after it (real seconds); the fake robot's
# own delay is scaled by the rigs' time scale of 20.
TIME_SCALE = 20.0


def _start_delay(rig: DragRig, seconds: float) -> None:
    rig.fake.faults.start_drag_delay_s = seconds * TIME_SCALE


# -- criterion 6: a link dropped in drag mode -----------------------------------------------------


@pytest.mark.parametrize("port", ["dashboard", "feedback"])
def test_a_link_dropped_in_drag_mode_and_back_ends_drag_mode_by_the_session_rule(
    core_factory: CoreFactory, port: str
) -> None:
    """Criterion 6, gripper.md 11.4 and rule 4 of 11.3: the link dropped in drag mode resets the
    session but `drag_ours` survives; the state is DISCONNECTED, then DRAG when both links are
    up; the server sends `StopDrag()` exactly once (a `drag_stop` of origin `server`), the notice
    `drag_ended_session` is published, nothing latches, and the state is ENABLED_UNCLAIMED.

    Proven by breaking the product: a session reset that clears `drag_ours` (a new
    `DragSupervisor` made in `_session_reset_locked`) made it fail, and so did `session_enabled`
    fed true to `DragFacts`: the state never became ENABLED_UNCLAIMED."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.fake.drop_connections(port)  # type: ignore[arg-type]
    rig.wait_state(RobotState.DISCONNECTED, timeout_s=2.0)
    assert rig.snap().control.drag_ours, "drag_ours did not survive the session reset"
    assert not rig.snap().control.session_enabled
    rig.wait_state(RobotState.ENABLED_UNCLAIMED, timeout_s=8.0)
    rig.wait_no_operation()
    time.sleep(0.3)
    states = rig.states_after(t0)
    assert states == ["disconnected", "drag", "enabled_unclaimed"], states
    assert rig.drag_commands(t0) == ["stopdrag"]
    notices = rig.notices("drag_ended_session", t0)
    assert [n.message for n in notices] == [SESSION_NOTICE]
    ops = rig.operations("drag_stop", t0)
    assert {e.data["origin"] for e in ops} == {"server"}, [e.data for e in ops]
    assert rig.operation_end("drag_stop", t0).data["what"] == "succeeded"
    snap = rig.snap()
    assert not snap.control.drag_ours
    assert not snap.control.stop.latched
    assert not snap.control.external_latched
    assert not rig.fake.snapshot().dragging


# -- criterion 7: Stop in drag mode ---------------------------------------------------------------


def test_stop_in_drag_mode_of_ours_sends_stop_drag_first_and_reaches_rest(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7 and gripper.md 11.4: Stop pressed in drag mode of ours latches with cause
    `operator`; `StopDrag()` is the first command the fake robot receives after it; with drag mode
    then off and the arm still the sequence reaches `at_rest` without `ResetRobot()`; Clear Stop
    gives ENABLED_IDLE (the session was not reset).

    Proven by breaking the product: the `drag_ours` input of the Stop sequencer fed false AND
    the drag supervisor of ruling 134 (`_supervise_drag_under_stop_locked`) made to return at once
    made it fail: no `StopDrag()`. (Either change alone is covered by the other: the supervisor
    sends the `StopDrag()` anyway.)"""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    latched = rig.wait_stop_event("latched", t0)
    assert (latched.data["cause"], latched.data["phase"]) == ("operator", "planned_stop")
    rig.wait_dashboard("stopdrag", t0)
    assert rig.commands_after(t0)[0] == "stopdrag", rig.commands_after(t0)
    rig.wait_stop_event("at_rest", t0)
    time.sleep(0.3)
    assert rig.dashboard_named("resetrobot", t0) == []
    assert rig.drag_commands(t0) == ["stopdrag"]
    assert not rig.snap().control.drag_ours
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_IDLE)


def test_stop_in_drag_mode_sends_stop_drag_on_the_reserved_connection(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.4: `StopDrag()` at once as a `STOP` job, on the reserved connection when it
    is up (motion.md 12)."""
    rig = drag_rig(core_factory, robot_extra={"reserve_stop_connection": True})
    wait_until(
        lambda: rig.fake.snapshot().connections_open["dashboard"] >= 2,
        6.0,
        "the reserved Stop connection",
    )

    def reserved() -> int | None:
        main = {r.connection_id for r in rig.dashboard_named("geterrorid")}
        polled = {r.connection_id for r in rig.dashboard_named("robotmode")} - main
        return min(polled) if polled else None

    wait_until(lambda: reserved() is not None, 4.0, "a poll on the reserved connection")
    rig.start_drag()
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    stop_drag = rig.wait_dashboard("stopdrag", t0)
    assert stop_drag.connection_id == reserved(), "StopDrag() not on the reserved connection"
    rig.wait_stop_event("at_rest", t0)


@pytest.mark.serial  # a: ResetRobot() and DisableRobot() each within 0.1 s of its time
def test_stop_in_drag_mode_whose_stop_drag_is_ignored_escalates_on_the_ordinary_schedule(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7, gripper.md 11.4 and motion.md 12: with `stop_drag_ignored` and the arm still,
    the sequence does not reach `at_rest` while fresh feedback shows drag mode; `ResetRobot()`
    arrives `STOP_PLANNED_TIMEOUT_S` (1.5 s) after the latch (the fake robot's reset leaves drag
    mode on) and `DisableRobot()` `STOP_RESET_TIMEOUT_S` (1.0 s) after that; `clear_stop` answers
    `stop_in_progress` meanwhile; the disable ends drag mode and the sequence reaches `at_rest`.

    Proven by breaking the product: the override of `motionless` in `_stop_inputs_locked`
    disabled made it fail: the sequence left the planned stop with drag mode still on."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.stop().accepted
    latched = rig.wait_stop_event("latched", t0)
    rig.wait_dashboard("stopdrag", t0)

    def still_latched_not_at_rest() -> bool:
        snap = rig.snap()
        return snap.control.stop.phase is StopPhase.PLANNED_STOP and snap.control.at_rest

    stays(still_latched_not_at_rest, STOP_PLANNED_TIMEOUT_S - 0.2, "planned stop, arm still")
    clear = rig.submit(CommandKind.CLEAR_STOP)
    assert (clear.accepted, clear.code) == (False, "stop_in_progress"), clear
    reset = rig.wait_dashboard("resetrobot", t0, timeout_s=1.0)
    reset_after_s = (reset.time_ns - latched.t_ns) / 1e9
    assert abs(reset_after_s - STOP_PLANNED_TIMEOUT_S) <= RUNG_TOLERANCE_S, reset_after_s
    assert rig.fake.snapshot().dragging, "precondition: the reset left drag mode on"
    clear = rig.submit(CommandKind.CLEAR_STOP)
    assert (clear.accepted, clear.code) == (False, "stop_in_progress"), clear
    disable = rig.wait_dashboard("disablerobot", reset.time_ns, timeout_s=2.0)
    disable_after_s = (disable.time_ns - reset.time_ns) / 1e9
    assert abs(disable_after_s - STOP_RESET_TIMEOUT_S) <= RUNG_TOLERANCE_S, disable_after_s
    rig.wait_stop_event("at_rest", t0, timeout_s=2.0)
    assert not rig.fake.snapshot().dragging
    assert rig.stop_event("escalated", t0, "estop_required") is None
    rig.wait_state(RobotState.DISABLED)


@pytest.mark.serial  # a: fails at 3 s +- 0.15 s, the rungs within 0.1 s
def test_a_drag_stop_from_the_toggle_that_is_ignored_latches_after_three_s_and_escalates(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8 with its times (gripper.md 11.1, 11.4): the operator's `drag_stop` with
    `stop_drag_ignored` fails `timeout` after 3 s; Stop is latched at that moment with cause
    `drag_stop_failed`, at the planned-stop rung; `StopDrag()` is sent again by the sequence, then
    `ResetRobot()` 1.5 s and `DisableRobot()` 2.5 s after the latch.

    Proven by breaking the product: `fault=False` changed to `fault=True` in the
    `drag_stop_failed` latch made it fail (phase `reset_robot`, the reset at once)."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.drag_stop().accepted
    first = rig.wait_dashboard("stopdrag", t0)
    end = rig.operation_end("drag_stop", t0, timeout_s=5.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "timeout"), end.data
    failed_after_s = (end.t_ns - first.time_ns) / 1e9
    assert abs(failed_after_s - DRAG_OPERATION_TIMEOUT_S) <= 0.15, failed_after_s
    latched = rig.wait_stop_event("latched", t0)
    assert (latched.data["cause"], latched.data["phase"]) == ("drag_stop_failed", "planned_stop")
    assert abs(latched.t_ns - end.t_ns) / 1e9 <= 0.05
    assert "drag mode did not turn off" in latched.message, latched.message
    second = rig.wait_dashboard("stopdrag", first.time_ns + 1)
    assert (second.time_ns - latched.t_ns) / 1e9 <= 0.1
    reset = rig.wait_dashboard("resetrobot", t0, timeout_s=2.5)
    assert abs((reset.time_ns - latched.t_ns) / 1e9 - STOP_PLANNED_TIMEOUT_S) <= RUNG_TOLERANCE_S
    disable = rig.wait_dashboard("disablerobot", t0, timeout_s=2.5)
    assert abs((disable.time_ns - reset.time_ns) / 1e9 - STOP_RESET_TIMEOUT_S) <= RUNG_TOLERANCE_S
    rig.wait_stop_event("at_rest", t0, timeout_s=2.0)


def test_stop_pressed_while_a_drag_stop_is_pending_keeps_the_operator_cause(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.1: with Stop already latched, a pending `drag_stop` fails `stopped`, nothing
    changes and the first cause is kept (that Stop has already sent `StopDrag()`).

    The `StopDrag()` commands (the controller answers each and ignores it): the toggle's, the
    Stop's at the latch, and, by ruling 134(b) (`motion.md` 12), one more in this run of the
    sequence once fresh feedback shows drag mode still on after the Stop's was answered; no
    other until the sequence's own disable ends drag mode and the sequence is at rest."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    rig.fake.faults.stop_drag_ignored = True
    t0 = time.perf_counter_ns()
    assert rig.drag_stop().accepted
    rig.wait_dashboard("stopdrag", t0)
    assert rig.stop().accepted
    end = rig.operation_end("drag_stop", t0)
    assert (end.data["what"], end.data["code"]) == ("failed", "stopped"), end.data
    wait_until(lambda: len(rig.drag_commands(t0)) >= 3, 1.0, "one more StopDrag() in the run")
    rig.wait_stop_event("at_rest", t0, timeout_s=5.0)
    assert [e.data["cause"] for e in rig.latches(t0)] == ["operator"]
    assert rig.snap().control.stop.cause == "operator"
    assert rig.drag_commands(t0) == ["stopdrag"] * 3  # the toggle's, the Stop's, one more
    assert rig.notices("stop_sequence_restarted", t0) == []


# -- a fault latch in drag mode -------------------------------------------------------------------


def test_a_fault_latch_in_drag_mode_sends_stop_drag_then_reset_on_one_connection(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.4 and motion.md 12: a fault latch in drag mode (the only one that can arise
    without a stream is a `stop` the server builds with cause `halt_failed`) sends `StopDrag()`,
    then the fault latch's `ResetRobot()`, in that order on one connection.

    Proven by breaking the product: the `StopDrag()` job of the `SEND_STOP_DRAG` branch of
    `_carry_out_stop_locked` not queued made it fail."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    assert rig.server_command(CommandKind.STOP, cause="halt_failed").accepted
    latched = rig.wait_stop_event("latched", t0)
    assert (latched.data["cause"], latched.data["phase"]) == ("halt_failed", "reset_robot")
    reset = rig.wait_dashboard("resetrobot", t0)
    stop_drag = rig.wait_dashboard("stopdrag", t0)
    assert stop_drag.time_ns < reset.time_ns, "ResetRobot() before StopDrag()"
    assert stop_drag.connection_id == reset.connection_id
    names = rig.commands_after(t0)
    assert names[:2] == ["stopdrag", "resetrobot"], names


def test_a_server_stop_with_cause_drag_stop_failed_latches_at_the_planned_stop_rung(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.4 (`stop`): a `stop` of origin `server` with cause `drag_stop_failed` (the
    shutdown's) latches at the planned-stop rung and sends `StopDrag()`; the same cause from the
    operator is ignored (ruling 114(b))."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    assert rig.submit(CommandKind.STOP, cause="drag_stop_failed").accepted
    latched = rig.wait_stop_event("latched", t0)
    assert (latched.data["cause"], latched.data["phase"]) == ("operator", "planned_stop")
    rig.wait_stop_event("at_rest", t0)
    rig.clear_stop()
    rig.wait_state(RobotState.ENABLED_IDLE)
    rig.start_drag()
    t1 = time.perf_counter_ns()
    assert rig.server_command(CommandKind.STOP, cause="drag_stop_failed").accepted
    latched = rig.wait_stop_event("latched", t1)
    assert (latched.data["cause"], latched.data["phase"]) == ("drag_stop_failed", "planned_stop")
    rig.wait_dashboard("stopdrag", t1)
    rig.wait_stop_event("at_rest", t1)
    assert rig.dashboard_named("resetrobot", t0) == []


# -- criterion 9: an alarm and the E-stop in drag mode --------------------------------------------


def test_an_alarm_in_drag_mode_is_error_with_no_stop_drag_and_stop_ends_it_afterwards(
    core_factory: CoreFactory,
) -> None:
    """Criterion 9 and gripper.md 11.4: an alarm in drag mode: ERROR, the session reset,
    `drag_ours` false, no `StopDrag()`. After Clear Errors the fake robot is still in drag mode,
    so the state is EXTERNAL_CONTROL (`drag_started_elsewhere`), and Stop ends it.

    Proven by breaking the product: `alarm` fed false to `DragFacts` made it fail: `drag_ours`
    stayed true."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.fake.set_alarms(controller=[17])
    rig.wait_state(RobotState.ERROR)
    wait_until(lambda: not rig.snap().control.drag_ours, 1.0, "drag_ours false")
    assert not rig.snap().control.session_enabled
    time.sleep(0.5)
    assert rig.drag_commands(t0) == []
    assert rig.fake.snapshot().dragging, "precondition: the fake keeps the drag flag"
    rig.operation(CommandKind.CLEAR_ERROR)
    rig.wait_state(RobotState.EXTERNAL_CONTROL)
    snap = rig.snap()
    assert snap.reason == "drag_started_elsewhere", snap.reason
    assert snap.message == ELSEWHERE_MESSAGE
    time.sleep(0.3)
    assert rig.drag_commands(t0) == []
    t1 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_dashboard("stopdrag", t1)
    rig.wait_stop_event("at_rest", t1)
    assert not rig.fake.snapshot().dragging


def test_the_e_stop_in_drag_mode_is_error_with_no_stop_drag(core_factory: CoreFactory) -> None:
    """Criterion 9: the physical E-stop (the fake robot's `press_estop`) in drag mode: ERROR,
    `drag_ours` false, no `StopDrag()` sent."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.fake.press_estop()
    rig.wait_state(RobotState.ERROR)
    wait_until(lambda: not rig.snap().control.drag_ours, 1.0, "drag_ours false")
    time.sleep(0.5)
    assert rig.drag_commands(t0) == []
    assert rig.snap().state is RobotState.ERROR
    assert not rig.snap().control.stop.latched


# -- the drag_start faults ------------------------------------------------------------------------


def test_a_rejected_drag_start_leaves_enabled_idle_and_sends_no_stop_drag(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.4 and gripper.md 11.1: `StartDrag()` answered with an error: the operation fails
    `rejected`, `drag_ours` false, ENABLED_IDLE, no `StopDrag()`."""
    rig = drag_rig(core_factory)
    rig.fake.faults.error_id_by_command = {"startdrag": -1}
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    end = rig.operation_end("drag_start", t0)
    assert (end.data["what"], end.data["code"]) == ("failed", "rejected"), end.data
    time.sleep(0.3)
    snap = rig.snap()
    assert snap.state is RobotState.ENABLED_IDLE
    assert not snap.control.drag_ours
    assert not snap.control.stop.latched
    assert rig.drag_commands(t0) == ["startdrag"]


def test_a_drag_start_whose_connection_is_closed_fails_link_lost_and_sends_no_stop_drag(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.4: the dashboard connection closed at `StartDrag()` (nothing done): the operation
    fails `link_lost`, the session is reset, `drag_ours` false; after the reconnect the state is
    ENABLED_UNCLAIMED and no `StopDrag()` is sent."""
    rig = drag_rig(core_factory)
    rig.fake.faults.close_on_commands = frozenset({"startdrag"})
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    end = rig.operation_end("drag_start", t0)
    assert (end.data["what"], end.data["code"]) == ("failed", "link_lost"), end.data
    rig.fake.faults.close_on_commands = frozenset()
    rig.wait_state(RobotState.ENABLED_UNCLAIMED, timeout_s=6.0)
    time.sleep(0.5)
    assert not rig.snap().control.drag_ours
    assert rig.drag_commands(t0) == ["startdrag"]
    assert rig.drag_notices(t0) == []


def test_an_alarm_during_a_pending_drag_start_fails_it_alarm_and_sends_no_stop_drag(
    core_factory: CoreFactory,
) -> None:
    """core.md 7.4 and M6 section 6: an alarm while `drag_start` is pending fails it with `alarm`
    (as for `power_on` and `enable`); `drag_ours` false; no `StopDrag()`."""
    rig = drag_rig(core_factory)
    _start_delay(rig, 2.0)
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    rig.wait_dashboard("startdrag", t0)
    time.sleep(0.2)
    rig.fake.set_alarms(controller=[17])
    end = rig.operation_end("drag_start", t0)
    assert (end.data["what"], end.data["code"]) == ("failed", "alarm"), end.data
    rig.wait_state(RobotState.ERROR)
    time.sleep(0.3)
    assert not rig.snap().control.drag_ours
    assert rig.drag_commands(t0) == ["startdrag"]


def test_a_drag_start_whose_reply_is_lost_but_took_effect_stays_ours_and_the_session_rule_ends_it(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.1 and core.md 7.4: success needs the reply AND the feedback. `StartDrag()`
    gets no reply (`silent_commands`), drag mode begins all the same (`set_dragging`): the
    operation does not succeed; it fails, but since the newest view shows `drag_status == 1` drag
    mode stays ours, and rule 4 ends it when the links are up: exactly one `StopDrag()`, the
    notice `drag_ended_session`, state ENABLED_UNCLAIMED.

    Proven by breaking the product: `start_failed` called with 0 in place of the view's
    `drag_status` made it fail (never ENABLED_UNCLAIMED); the drag condition of `operations.py`
    without its "all answered" clause made it fail too (the operation succeeded)."""
    rig = drag_rig(core_factory)
    rig.fake.faults.silent_commands = frozenset({"startdrag"})
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    rig.wait_dashboard("startdrag", t0)
    rig.fake.set_dragging(True)
    end = rig.operation_end("drag_start", t0, timeout_s=5.0)
    assert end.data["what"] == "failed", end.data
    assert end.data["code"] in ("link_lost", "timeout"), end.data
    rig.fake.faults.silent_commands = frozenset()
    rig.wait_state(RobotState.ENABLED_UNCLAIMED, timeout_s=8.0)
    rig.wait_no_operation()
    time.sleep(0.3)
    assert rig.drag_commands(t0) == ["startdrag", "stopdrag"]
    assert len(rig.notices("drag_ended_session", t0)) == 1
    assert not rig.snap().control.drag_ours
    assert not rig.fake.snapshot().dragging
    assert rig.latches(t0) == []


def test_drag_mode_that_begins_after_its_start_timed_out_is_not_ours(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.1 and core.md 6.2: the controller enters drag mode 4 s after `StartDrag()`,
    after the 3 s operation failed `timeout` with drag mode off, so `drag_ours` is false; drag mode
    that then begins is not ours: the session being enabled, the latched
    `drag_started_during_session`; Stop ends it."""
    rig = drag_rig(core_factory)
    _start_delay(rig, 4.0)
    rig.wait_core_at_rest()
    t0 = time.perf_counter_ns()
    assert rig.drag_start().accepted
    end = rig.operation_end("drag_start", t0, timeout_s=5.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "timeout"), end.data
    assert not rig.snap().control.drag_ours
    wait_until(lambda: rig.fake.snapshot().dragging, 2.0, "drag mode begins late")
    wait_until(lambda: rig.snap().control.external_latched, 2.0, "the external latch")
    assert rig.snap().control.external_reason == "drag_started_during_session"
    t1 = time.perf_counter_ns()
    assert rig.stop().accepted
    rig.wait_dashboard("stopdrag", t1)
    rig.wait_stop_event("at_rest", t1)
    assert rig.drag_commands(t0) == ["startdrag", "stopdrag"]


# -- R10: drag mode during a stream ---------------------------------------------------------------


def test_drag_mode_appearing_during_a_stream_fails_the_gate_with_drag(
    core_factory: CoreFactory,
) -> None:
    """M6 section 2 (`drag` under `gate_failed`) and the gate's rule R10: drag mode turned on
    elsewhere during a jog, with the mode not reporting it (`drag_mode_not_reported`): the stream
    ends with the fault `gate_failed`, a fault latch (`ResetRobot()` at once), and no `ServoJ`
    reaches the robot after the reset.

    Proven by breaking the product: `GateInputs.drag_status` fed 0 in the stream's gate made it
    fail (the fault detail no longer names `drag`). Fed 0 in the admission gate alone it passes:
    in DRAG the table refuses first."""
    rig = drag_rig(core_factory)
    rig.fake.faults.drag_mode_not_reported = True
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(2, 1)
    assert result.accepted, result
    rig.wait_fake_moving(2, 1.0)
    rig.fake.set_dragging(True)
    end = rig.wait_motion_end(motion_id)
    rig.stop_heartbeats()
    record = rig.record(motion_id)
    assert record["fault"] == "gate_failed", record
    assert "drag" in str(record.get("fault_detail")), record.get("fault_detail")
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    assert latched.data["cause"] == "gate_failed", latched.data
    reset = rig.assert_reset_at_latch(latched)
    time.sleep(0.3)
    rig.assert_no_servoj_after(reset)
    assert end.data["end_reason"] == "fault", end.data


# -- the server stopped in drag mode and started again --------------------------------------------


def test_the_server_stopped_in_drag_mode_and_started_again_sees_drag_started_elsewhere(
    core_factory: CoreFactory,
) -> None:
    """gripper.md 11.4 (the server is killed): the core stopped while drag mode is ours sends
    nothing (the shutdown's steps are the runtime's, M6 T6.16); the arm stays in drag mode; a new
    core on the same robot sees EXTERNAL_CONTROL (`drag_started_elsewhere`), and Stop ends it."""
    rig = drag_rig(core_factory)
    rig.start_drag()
    t0 = time.perf_counter_ns()
    rig.core.stop()
    time.sleep(0.2)
    assert rig.drag_commands(t0) == []
    assert rig.fake.snapshot().dragging
    again = drag_rig(core_factory, robot_id="r0", enable=False, fake=rig.fake)
    again.wait_state(RobotState.EXTERNAL_CONTROL)
    snap = again.snap()
    assert snap.reason == "drag_started_elsewhere"
    assert snap.message == ELSEWHERE_MESSAGE
    assert not snap.control.drag_ours
    t1 = time.perf_counter_ns()
    assert again.stop().accepted
    again.wait_dashboard("stopdrag", t1)
    again.wait_stop_event("at_rest", t1)
    again.clear_stop()
    again.wait_state(RobotState.ENABLED_UNCLAIMED)
