"""T6.20: how the Stop sequence's commands are carried when the controller does not answer one of
them (BOARD.md ruling 127; `core.md` 4.4 and 7.3, `motion.md` 12, M6 section 19.7 criteria 1 to
17), through the real core against the fake robot, black box.

What a test judges by: the fake robot's record of what arrived, on which connection and when
(`received()`), its `snapshot()`, the core's `stop` and `link` events and command results
(`tests/stopcarryutil.py` says how a connection number is told to be the main or the reserved
one). "One" is `reserve_stop_connection: false`; "two" is `true` with the reserved connection up
(it has answered a poll) before the scenario starts. Times are seconds from the latch.

**Sharing to save time.** Every scenario counts over 6.5 s after its latch (M6 19.7), so most of
this file's cost is waiting: 30 scenarios one after the other would take about 250 s. They are
therefore run in batches of up to four, each on its own fake robot and core, at the same time
(each latch is its own; nothing is shared between the scenarios of a batch but the process), and
each result is kept for every criterion that reads it: criterion 12, the invariant, reads the
runs of criteria 1 to 4, 7, 8 and 10 and of criterion 18 again instead of running them twice, and
criterion 17 reads them all. Two cores in one process is what the shutdown tests already do with
their two robots; the tolerances are those of the specification, and no failure was seen in the
runs made while writing this (each batch reports its own stalls). A batch is run by the first
test that needs one of its scenarios; the others read the kept result. Not shared: criterion 16
(it stops its core) and the owed reset at rest (a held-back arm on a jog).

Criteria 5 and 6 (shutdown) are the two cases of `tests/faults/test_shutdown_phase4.py::
test_a_stop_drag_that_is_never_answered_keeps_the_exit_inside_the_total`, and 14(a) is that
file's `test_a_stop_drag_the_controller_ignores_latches_drag_stop_failed_and_the_arm_ends_disabled`
(M6 19.8 names both); criterion 18 is also the existing Stop suites, which must pass unchanged.

The criterion-17 fixture checks every fake robot built during each test: a reserved connection
carries `RobotMode()` and the three Stop commands only, never a Modbus command.

Proven by breaking the product (M6 19.8): each break, one line of `backend/core/robot_core.py`,
made, run, seen to fail in the tests named in the docstrings below, and reverted.

Cost: about 80 s (eight batches of about 7.5 s; the 50 latches of criterion 7, 6.5 s; criterion
16 and the owed reset, about 10 s), all in the serial pass (BOARD.md ruling 82).

T6.28 (rulings 137 and 140) adds: ruling 137(d), the reviewer's case of a reserved connection
asleep in an order wait and its mirror (10 placed runs each against 10 with one connection,
about 13 s together); criterion 12's tolerance tightened from 0.1 s to `INVARIANT_ALLOW_S`;
ruling 137(f)(i), a log handler that raises in the flush right after a reply section claimed a
Stop job (one and two connections, about 2 s); 137(f)(iii), an operator's Disable from before
the latch and the sequence's disable rung (about 5 s); ruling 137(g), Clear Stop at the end of
criterion 8(b)'s case (inside its batch). About 20 s more in all.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import pytest

import backend.core.robot_core as robot_core_module
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind
from backend.robot.transport import TextChannel
from backend.sim import FakeRobotConfig
from tests.conftest import CoreFactory
from tests.dragutil import DragRig
from tests.motionrig import QUERIES, clear_stop_until_accepted
from tests.stopcarryutil import (
    ARRIVAL_TOL_S,
    BUILT,
    DRIFT,
    FAULT_DISABLE_DUE_S,
    FAULT_ESTOP_DUE_S,
    FENCE_ALLOW_S,
    INVARIANT_ALLOW_S,
    MODBUS,
    ONE_TOL_S,
    OPERATOR_DISABLE_DUE_S,
    OPERATOR_RESET_DUE_S,
    ORDER_WAIT_S,
    R_S,
    RUNG_TOL_S,
    STOP_CLASS,
    STOP_DISABLE_TIMEOUT_S,
    T_REPLY_S,
    TICK_S,
    WINDOW_S,
    Arrival,
    Run,
    collect,
    connection_kinds,
    hold_both,
    latched_after,
    main_conn,
    make_rig,
    prepare,
    reserved_conn,
    reserved_violations,
    server_stop,
    sleep_until_ns,
    submit_as,
    wait_arrival,
    wait_reserved_up,
    wait_window,
)
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: the rungs within 0.1 s of their times, arrivals within 0.005 s

SLOW_MAIN_S = 1.8  # a slow GetErrorID(), below the 2.0 s reply timeout
SLOW_POLL_S = 1.9  # criterion 10: RobotMode() answered after 1.9 s
# Ruling 143(b): a Stop command whose connection closed is written again "at once" on the first
# connection that is free; measured within 1.4 ms (62 runs), so 0.03 s is a wide margin.
REWRITE_AT_ONCE_S = 0.03
# Criterion 14(b): "the fake robot's disable taking 0.3 s", its real duration (the rigs of the
# other scenarios run the fake's slow operations 20 times faster: 15 ms).
REAL_TIME = FakeRobotConfig(time_scale=1.0)


# -- criterion 17, over every test of the file ----------------------------------------------------


@pytest.fixture(autouse=True)
def _reserved_carries_only_stop_commands() -> Iterator[None]:
    """Criterion 17: in every scenario, the reserved connection carries only `RobotMode()`,
    `StopDrag()`, `ResetRobot()` and `DisableRobot()`, and never a Modbus command."""
    BUILT.clear()
    yield
    found = [v for fake, two in BUILT for v in reserved_violations(fake.received(), two)]
    BUILT.clear()
    assert not found, f"criterion 17: the reserved connection carried {found}"


# -- scenarios ----------------------------------------------------------------------------------

Hook = Callable[[DragRig, int, dict[str, Any]], None]


def _set_faults(rig: DragRig, **faults: Any) -> None:
    for name, value in faults.items():
        setattr(rig.fake.faults, name, value)


def _fault_drift(
    label: str, *, before: Hook | None = None, during: Hook | None = None, **faults: Any
) -> Callable[[DragRig, bool], Run]:
    """A fault latch (`halt_failed`, origin `server`) on an arm that drifts (moved by something
    other than a stream of ours), with `faults` set just before it."""

    def scenario(rig: DragRig, two: bool) -> Run:
        prepare(rig, two)
        extra: dict[str, Any] = {}
        try:
            rig.hand(DRIFT)
            wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
            _set_faults(rig, **faults)
            if before is not None:
                before(rig, 0, extra)
            t0 = time.perf_counter_ns()
            assert server_stop(rig).accepted
            latch_ns = latched_after(rig, t0).t_ns
            if during is not None:
                during(rig, latch_ns, extra)
            wait_window(latch_ns)
            return collect(rig, label, two, t0, latch_ns, **extra)
        finally:
            rig.fake.faults.reset()
            rig.let_go()

    return scenario


def _op_stop_drift(
    label: str, *, during: Hook | None = None, **faults: Any
) -> Callable[[DragRig, bool], Run]:
    """The operator's Stop on an arm that drifts, with `faults` set just before it."""

    def scenario(rig: DragRig, two: bool) -> Run:
        prepare(rig, two)
        extra: dict[str, Any] = {}
        try:
            rig.hand(DRIFT)
            wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
            _set_faults(rig, **faults)
            t0 = time.perf_counter_ns()
            assert rig.stop().accepted
            latch_ns = latched_after(rig, t0).t_ns
            if during is not None:
                during(rig, latch_ns, extra)
            wait_window(max(latch_ns, extra.get("window_from_ns", latch_ns)))
            return collect(rig, label, two, t0, latch_ns, **extra)
        finally:
            rig.fake.faults.reset()
            rig.let_go()

    return scenario


def _op_stop_drag(
    label: str, *, during: Hook | None = None, idle_hold: bool = False, **faults: Any
) -> Callable[[DragRig, bool], Run]:
    """The operator's Stop in drag mode of ours, with `faults` set just before it. With
    `idle_hold`, the attendance clock is held from the Stop on (the idle timer falls due)."""

    def scenario(rig: DragRig, two: bool) -> Run:
        prepare(rig, two, drag=True)
        extra: dict[str, Any] = {}
        try:
            _set_faults(rig, **faults)
            t0 = time.perf_counter_ns()
            if idle_hold:
                rig.attendance.hold(t0)
            assert rig.stop().accepted
            latch_ns = latched_after(rig, t0).t_ns
            if during is not None:
                during(rig, latch_ns, extra)
            wait_window(latch_ns)
            return collect(rig, label, two, t0, latch_ns, **extra)
        finally:
            rig.attendance.touch_always()
            rig.fake.faults.reset()

    return scenario


def _fault_drag(label: str, **faults: Any) -> Callable[[DragRig, bool], Run]:
    """A fault latch (`halt_failed`) in drag mode of ours, with `faults` set just before it."""

    def scenario(rig: DragRig, two: bool) -> Run:
        prepare(rig, two, drag=True)
        try:
            _set_faults(rig, **faults)
            t0 = time.perf_counter_ns()
            assert server_stop(rig).accepted
            latch_ns = latched_after(rig, t0).t_ns
            wait_window(latch_ns)
            return collect(rig, label, two, t0, latch_ns)
        finally:
            rig.fake.faults.reset()

    return scenario


CLEAR_AFTER_WINDOW_S = 2.0  # ruling 137(g): Clear Stop accepted within this after the window


def _clear_stop_tries(rig: DragRig, bound_s: float) -> tuple[float | None, list[str | None]]:
    """Clear Stop every 10 ms until accepted or `bound_s`: (seconds to the acceptance or None,
    the refusal codes)."""
    t0 = time.perf_counter()
    codes: list[str | None] = []
    while time.perf_counter() - t0 < bound_s:
        result = rig.submit(CommandKind.CLEAR_STOP)
        if result.accepted:
            return time.perf_counter() - t0, codes
        codes.append(result.code)
        time.sleep(0.01)
    return None, codes


def _jog_fault(
    label: str, *, clear_after: bool = False, **faults: Any
) -> Callable[[DragRig, bool], Run]:
    """A fault latch (`halt_failed`) during a jog of J1, the arm moving on until a reset (or a
    disable) is carried out (`follower_ignores_stop_hold`), with `faults` set just before it.
    Records when the fake arm was still again; with `clear_after`, Clear Stop tried after the
    window (`extra["clear_stop"]`)."""

    def scenario(rig: DragRig, two: bool) -> Run:
        prepare(rig, two)
        faults_ = rig.fake.faults
        extra: dict[str, Any] = {}
        try:
            faults_.follower_ignores_stop_hold = True
            motion_id, result = rig.jog(1, 1)
            assert result.accepted, result
            rig.wait_fake_moving(1, 3.0)
            time.sleep(0.2)
            _set_faults(rig, **faults)
            t0 = time.perf_counter_ns()
            assert server_stop(rig).accepted
            latch_ns = latched_after(rig, t0).t_ns
            try:
                rig.wait_motion_end(motion_id, 3.0)
            finally:
                rig.stop_heartbeats()
            window_end_ns = latch_ns + int(WINDOW_S * 1e9)
            extra["still_s"] = None  # not still within the window
            while time.perf_counter_ns() < window_end_ns:
                if all(abs(v) < 1e-9 for v in rig.fake.snapshot().joint_speeds_deg_s):
                    extra["still_s"] = (time.perf_counter_ns() - latch_ns) / 1e9
                    break
                time.sleep(0.002)
            wait_window(latch_ns)
            if clear_after:
                extra["clear_stop"] = _clear_stop_tries(rig, CLEAR_AFTER_WINDOW_S)
            return collect(rig, label, two, t0, latch_ns, **extra)
        finally:
            rig.stop_heartbeats()
            rig.fake.faults.reset()
            rig.let_go()

    return scenario


# -- hooks ---------------------------------------------------------------------------------------


def _slow_main_query(delay_s: float) -> Hook:
    """A `GetErrorID()` written on the main connection now, answered `delay_s` later (the
    operator's `refresh_alarms`); waits until it has arrived. Records its arrival."""

    def hook(rig: DragRig, latch_ns: int, extra: dict[str, Any]) -> None:
        if latch_ns:
            sleep_until_ns(latch_ns + int(0.8e9))  # criterion 11: 0.2 s before the disable rung
        rig.fake.faults.reply_delay_by_command = {"geterrorid": delay_s}
        t = time.perf_counter_ns()
        result = rig.submit(CommandKind.REFRESH_ALARMS)
        assert result.accepted, result
        main = main_conn(rig, _is_two(rig))
        slow = wait_arrival(rig, "geterrorid", t, 1.0, lambda r: r.connection_id == main)
        extra["slow_ns"] = slow.time_ns
        extra["slow_reply_ns"] = slow.time_ns + int(delay_s * 1e9)

    return hook


def _is_two(rig: DragRig) -> bool:
    return any(rig.fake is fake and two for fake, two in BUILT)


def _slow_reserved_poll(rig: DragRig, _latch_ns: int, extra: dict[str, Any]) -> None:
    """Criterion 10: `RobotMode()` answered after 1.9 s, a poll in flight on the reserved
    connection; waits until such a poll has arrived."""
    conn = reserved_conn(rig)
    rig.fake.faults.reply_delay_by_command = {"robotmode": SLOW_POLL_S}
    t = time.perf_counter_ns()
    poll = wait_arrival(rig, "robotmode", t, 1.5, lambda r: r.connection_id == conn)
    extra["poll_ns"] = poll.time_ns


def _drop_reserved_now(rig: DragRig, _latch_ns: int, extra: dict[str, Any]) -> None:
    """The reserved connection dropped just before the latch (the core has not seen it yet)."""
    conn = reserved_conn(rig)
    rig.fake.drop_connection("dashboard", conn)
    extra["dropped_conn"] = conn


def _drop_reserved_between_rungs(rig: DragRig, latch_ns: int, extra: dict[str, Any]) -> None:
    """Criterion 9: the reserved connection dropped after the reset rung (0) and before the
    disable rung (1.0)."""
    conn = reserved_conn(rig)
    sleep_until_ns(latch_ns + int(0.9e9))
    rig.fake.drop_connection("dashboard", conn)
    extra["dropped_conn"] = conn
    extra["dropped_s"] = (time.perf_counter_ns() - latch_ns) / 1e9


def _clear_stop_while_unanswered(*, new_stop: bool) -> Hook:
    """Criterion 13: when the escalation's `ResetRobot()` has arrived the arm is brought to rest;
    `clear_stop` every 20 ms until accepted; with `new_stop`, a new fault latch at once."""

    def hook(rig: DragRig, latch_ns: int, extra: dict[str, Any]) -> None:
        reset = wait_arrival(rig, "resetrobot", latch_ns, 3.0)
        rig.let_go()
        extra["reset_ns"] = reset.time_ns
        refused: list[tuple[float, str | None]] = []
        deadline = time.perf_counter() + 5.0
        next_s = time.perf_counter()
        while True:
            assert time.perf_counter() < deadline, f"Clear Stop never accepted: {refused[-3:]}"
            before_ns = time.perf_counter_ns()
            result = rig.submit(CommandKind.CLEAR_STOP)
            if result.accepted:
                extra["accepted_ns"] = before_ns
                break
            refused.append(((before_ns - reset.time_ns) / 1e9, result.code))
            next_s += 0.02
            time.sleep(max(0.0, next_s - time.perf_counter()))
        extra["refused"] = refused
        if new_stop:
            t = time.perf_counter_ns()
            assert server_stop(rig).accepted
            extra["new_latch_ns"] = latched_after(rig, t).t_ns
        extra["window_from_ns"] = extra["accepted_ns"] + int(3.0e9) - int(WINDOW_S * 1e9)

    return hook


def _disable_attempts(rig: DragRig, latch_ns: int, extra: dict[str, Any]) -> None:
    """Criterion 14(b): from the `stop` event of the disable rung, `disable` (operator) and
    `auto_disable` (the idle timer's origin) every 5 ms for 1.0 s; each result with whether the
    fake arm read enabled just before it."""
    rig.wait_stop_event("escalated", latch_ns, "disable_robot", 4.0)
    tries: list[tuple[float, bool, str, bool, str | None]] = []
    end = time.perf_counter() + 1.0
    next_s = time.perf_counter()
    while time.perf_counter() < end:
        enabled = rig.fake.snapshot().enabled
        t = (time.perf_counter_ns() - latch_ns) / 1e9
        for kind, origin in (
            (CommandKind.DISABLE, "operator"),
            (CommandKind.AUTO_DISABLE, "idle_timer"),
        ):
            result = rig.submit(kind) if origin == "operator" else submit_as(rig, kind, origin)
            tries.append((t, enabled, kind.value, result.accepted, result.code))
        next_s += 0.005
        time.sleep(max(0.0, next_s - time.perf_counter()))
    extra["tries"] = tries


def _disable_and_clear_after_the_disable(
    rig: DragRig, latch_ns: int, extra: dict[str, Any]
) -> None:
    """Criterion 14(c): when `DisableRobot()` has arrived the arm is brought to rest; `clear_stop`
    and `disable` every 20 ms until each was accepted."""
    first = wait_arrival(rig, "disablerobot", latch_ns, 4.0)
    rig.let_go()
    extra["disable_ns"] = first.time_ns
    tries: list[tuple[float, str, bool, str | None]] = []
    accepted: dict[str, float] = {}
    deadline = time.perf_counter() + 4.0
    next_s = time.perf_counter()
    while len(accepted) < 2 and time.perf_counter() < deadline:
        for kind in (CommandKind.CLEAR_STOP, CommandKind.DISABLE):
            if kind.value in accepted:
                continue
            t = (time.perf_counter_ns() - first.time_ns) / 1e9
            result = rig.submit(kind)
            tries.append((t, kind.value, result.accepted, result.code))
            if result.accepted:
                accepted[kind.value] = t
        next_s += 0.02
        time.sleep(max(0.0, next_s - time.perf_counter()))
    extra["tries"] = tries
    extra["accepted"] = accepted


def _idle_after_disable(rig: DragRig, latch_ns: int, extra: dict[str, Any]) -> None:
    """Criterion 14(d), the other half: the attendance clock held from before the disable rung
    (the idle timer falls due during the Stop sequence); when `DisableRobot()` has arrived the
    arm is brought to rest (but stays enabled: `disable_ignored`)."""
    rig.attendance.hold(latch_ns)
    first = wait_arrival(rig, "disablerobot", latch_ns, 4.0)
    rig.let_go()
    extra["disable_ns"] = first.time_ns


# -- the catalogue ------------------------------------------------------------------------------


@dataclass(frozen=True)
class Spec:
    scenario: Callable[[DragRig, bool], Run]
    two: bool
    build: dict[str, Any] = field(default_factory=dict)


SPECS: dict[str, Spec] = {
    # criteria 1, 2 (and 12 (ii)): fault latch, ResetRobot() never answered, the arm kept moving
    "c1": Spec(
        _fault_drift(
            "c1 two: fault, reset unanswered",
            silent_commands=frozenset({"resetrobot"}),
            disable_ignored=True,
        ),
        True,
    ),
    "c2": Spec(
        _fault_drift(
            "c2 one: fault, reset unanswered",
            silent_commands=frozenset({"resetrobot"}),
            disable_ignored=True,
        ),
        False,
    ),
    # criteria 3, 4 (and 12 (iii)): operator's Stop in drag mode, StopDrag() never answered
    "c3": Spec(
        _op_stop_drag(
            "c3 two: Stop in drag, stopdrag unanswered", silent_commands=frozenset({"stopdrag"})
        ),
        True,
    ),
    "c4": Spec(
        _op_stop_drag(
            "c4 one: Stop in drag, stopdrag unanswered", silent_commands=frozenset({"stopdrag"})
        ),
        False,
    ),
    # criterion 7: a fault latch in drag mode
    "c7a": Spec(_fault_drag("c7a two: fault in drag, answered"), True),
    "c7b": Spec(
        _fault_drag(
            "c7b two: fault in drag, stopdrag reply 0.05 s",
            reply_delay_by_command={"stopdrag": 0.05},
        ),
        True,
    ),
    "c7c": Spec(
        _fault_drag(
            "c7c two: fault in drag, stopdrag unanswered", silent_commands=frozenset({"stopdrag"})
        ),
        True,
    ),
    "c7d": Spec(
        _fault_drag(
            "c7d one: fault in drag, stopdrag unanswered", silent_commands=frozenset({"stopdrag"})
        ),
        False,
    ),
    # criterion 8 (and 12 (iv)): ResetRobot() closed before the reply
    "c8a": Spec(
        _jog_fault(
            "c8a two: reset closed once",
            close_on_commands=frozenset({"resetrobot"}),
            close_on_commands_count=1,
        ),
        True,
    ),
    "c8b": Spec(
        _jog_fault(
            "c8b two: reset closed always",
            clear_after=True,
            close_on_commands=frozenset({"resetrobot"}),
        ),
        True,
    ),
    "c8c": Spec(
        _jog_fault(
            "c8c one: reset closed once",
            close_on_commands=frozenset({"resetrobot"}),
            close_on_commands_count=1,
        ),
        False,
    ),
    # criterion 9: never written (the reserved connection dropped between the rungs)
    "c9": Spec(
        _fault_drift(
            "c9 two: reserved dropped between rungs",
            during=_drop_reserved_between_rungs,
            reset_ignored=True,
        ),
        True,
    ),
    # criterion 10 (and 12 (vii)): a slow poll in flight on the reserved connection
    "c10": Spec(
        _fault_drift(
            "c10 two: slow reserved poll at the latch",
            before=_slow_reserved_poll,
            reset_ignored=True,
        ),
        True,
    ),
    # criterion 11: both waiting, the first to be free writes
    "c11a": Spec(
        _fault_drift(
            "c11a two: main slow 1.0 s from 0.8",
            during=_slow_main_query(1.0),
            silent_commands=frozenset({"resetrobot"}),
        ),
        True,
    ),
    "c11b": Spec(
        _fault_drift(
            "c11b two: main slow 1.9 s from 0.8",
            during=_slow_main_query(1.9),
            silent_commands=frozenset({"resetrobot"}),
        ),
        True,
    ),
    # criterion 12 (i), (v), (vi) and criterion 18: everything answered (the reset does nothing)
    "i1": Spec(_fault_drift("i one: fault, answered", reset_ignored=True), False),
    "i2": Spec(_fault_drift("i two: fault, answered", reset_ignored=True), True),
    "v1": Spec(
        _fault_drift(
            "v one: slow GetErrorID at the latch",
            before=_slow_main_query(SLOW_MAIN_S),
            reset_ignored=True,
        ),
        False,
    ),
    "v2": Spec(
        _fault_drift(
            "v two: slow GetErrorID at the latch",
            before=_slow_main_query(SLOW_MAIN_S),
            reset_ignored=True,
        ),
        True,
    ),
    "vi2": Spec(
        _fault_drift(
            "vi two: reserved dropped before the latch",
            before=_drop_reserved_now,
            reset_ignored=True,
        ),
        True,
    ),
    # criterion 18: the operator's Stop in drag mode with everything answered
    "n1": Spec(_op_stop_drag("n one: Stop in drag, answered"), False),
    "n2": Spec(_op_stop_drag("n two: Stop in drag, answered"), True),
    # criterion 13: Clear Stop while a claimed command is unanswered
    "c13": Spec(
        _op_stop_drift(
            "c13 two: clear stop",
            during=_clear_stop_while_unanswered(new_stop=False),
            silent_commands=frozenset({"resetrobot"}),
        ),
        True,
    ),
    "c13n": Spec(
        _op_stop_drift(
            "c13 two: clear stop, new Stop at once",
            during=_clear_stop_while_unanswered(new_stop=True),
            silent_commands=frozenset({"resetrobot"}),
        ),
        True,
    ),
    # criterion 14: one DisableRobot()
    "c14b": Spec(
        _op_stop_drag(
            "c14b two: disable attempts", during=_disable_attempts, stop_drag_ignored=True
        ),
        True,
        {"fake_config": REAL_TIME},
    ),
    "c14c": Spec(
        _op_stop_drift(
            "c14c two: disable and clear after the disable",
            during=_disable_and_clear_after_the_disable,
            reset_ignored=True,
            disable_ignored=True,
        ),
        True,
    ),
    "c14d": Spec(
        _op_stop_drag("c14d two: idle timer in the window", idle_hold=True, stop_drag_ignored=True),
        True,
        {"idle_disable_s": 1.0, "fake_config": REAL_TIME},
    ),
    "c14e": Spec(
        _op_stop_drift(
            "c14d' two: idle timer, disable ignored",
            during=_idle_after_disable,
            reset_ignored=True,
            disable_ignored=True,
        ),
        True,
        {"idle_disable_s": 1.0},
    ),
    # criterion 15: DisableRobot() closes the connection
    "c15two": Spec(
        _op_stop_drift(
            "c15 two: disable closes",
            reset_ignored=True,
            disable_closes_connection=True,
        ),
        True,
    ),
    "c15one": Spec(
        _op_stop_drift(
            "c15 one: disable closes",
            reset_ignored=True,
            disable_closes_connection=True,
        ),
        False,
    ),
}


BATCHES: list[list[str]] = [
    ["c1", "c2", "c3", "c4"],
    ["c7a", "c7b", "c7c", "c7d"],
    ["c8a", "c8b", "c8c"],
    ["i1", "i2", "v1", "v2"],
    ["vi2", "c10", "c9", "c11a"],
    ["c11b", "n1", "n2", "c14d"],
    ["c13", "c13n", "c14b", "c14c"],
    ["c15two", "c15one", "c14e"],
]
_RUNS: dict[str, Run | BaseException] = {}


def _run_batch(core_factory: CoreFactory, keys: list[str]) -> None:
    rigs = {key: make_rig(core_factory, SPECS[key].two, **SPECS[key].build) for key in keys}
    with ThreadPoolExecutor(max_workers=len(keys), thread_name_prefix="test-scenario") as pool:
        futures = {key: pool.submit(SPECS[key].scenario, rigs[key], SPECS[key].two) for key in keys}
        for key, future in futures.items():
            try:
                run = future.result(timeout=60.0)
            except BaseException as exc:  # noqa: BLE001 - kept and raised by the test that reads it
                _RUNS[key] = exc
            else:
                run.extra["link_ups_ns"] = [
                    e.t_ns
                    for e in rigs[key].events_of("link", run.t0_ns)
                    if e.data.get("port") == "dashboard" and e.data.get("state") == "up"
                ]
                _RUNS[key] = run


def run_of(core_factory: CoreFactory, key: str) -> Run:
    """The kept result of scenario `key`; its batch is run first when it has not been."""
    if key not in _RUNS:
        batch = next(b for b in BATCHES if key in b)
        _run_batch(core_factory, [k for k in batch if k not in _RUNS])
    result = _RUNS[key]
    if isinstance(result, BaseException):
        raise AssertionError(f"the scenario {key} failed: {result!r}") from result
    return result


# -- assertions shared by the criteria ------------------------------------------------------------


def _once(run: Run, name: str) -> Arrival:
    found = run.arrivals(name)
    assert len(found) == 1, f"{name} arrived {len(found)} times: {run.timeline()}"
    return found[0]


def _never(run: Run, name: str) -> None:
    assert not run.arrivals(name), f"{name} arrived: {run.timeline()}"


def _at(run: Run, arrival: Arrival, due_s: float, tol_s: float, late_allow_s: float = 0.0) -> None:
    assert due_s - tol_s <= arrival.at_s <= due_s + tol_s + late_allow_s, (
        f"{arrival.name} arrived at {arrival.at_s:.3f} s, due {due_s} ± {tol_s}: {run.timeline()}"
    )


def _by(run: Run, arrival: Arrival, bound_s: float) -> None:
    assert arrival.at_s <= bound_s, (
        f"{arrival.name} arrived at {arrival.at_s:.3f} s, due by {bound_s}: {run.timeline()}"
    )


def _fence(run: Run) -> None:
    """The fence (rulings 77, 83): no `ResetRobot()` before the last `ServoJ` plus one tick, and
    no `ServoJ` after the first `ResetRobot()`."""
    resets = run.arrivals("resetrobot")
    servojs = run.servojs()
    assert servojs, "precondition: a motion was running"
    for reset in resets:
        before = [s for s in servojs if s.time_ns <= reset.time_ns]
        if before:
            gap_s = (reset.time_ns - before[-1].time_ns) / 1e9
            assert gap_s >= TICK_S - ARRIVAL_TOL_S, (
                f"ResetRobot() {gap_s * 1000:.1f} ms after the last ServoJ: {run.timeline()}"
            )
    if resets:
        late = [s for s in servojs if s.time_ns > resets[0].time_ns]
        assert not late, f"{len(late)} ServoJ after the ResetRobot(): {run.timeline()}"


# -- criteria 1 and 2 -----------------------------------------------------------------------------


def test_c1_two_fault_latch_reset_never_answered(core_factory: CoreFactory) -> None:
    """Criterion 1. Two; a fault latch, `ResetRobot()` never answered, the arm kept moving:
    `resetrobot` once, on the reserved connection, by 0.1; `disablerobot` once at 1.0 ± 0.1, on
    the main connection; the `stop` event `estop_required` at 2.5 ± 0.1.

    Breaks that make it fail: a `timeout` treated like `closed` (the reset written again); the
    main worker never claiming while the reserved connection is up (the disable at 2.0); the
    order wait ended only by the end of the exchange (the disable at 2.0)."""
    run = run_of(core_factory, "c1")
    reset = _once(run, "resetrobot")
    assert reset.kind == "reserved", run.timeline()
    _by(run, reset, RUNG_TOL_S + FENCE_ALLOW_S)
    disable = _once(run, "disablerobot")
    assert disable.kind == "main", run.timeline()
    _at(run, disable, FAULT_DISABLE_DUE_S, RUNG_TOL_S)
    estop = run.event_s("escalated", "estop_required")
    assert estop is not None, run.timeline()
    assert abs(estop - FAULT_ESTOP_DUE_S) <= RUNG_TOL_S, run.timeline()


def test_c2_one_fault_latch_reset_never_answered(core_factory: CoreFactory) -> None:
    """Criterion 2. One; the same: `resetrobot` once by 0.1; `disablerobot` once at 2.2 ± 0.15,
    on a new connection (the known limit of `motion.md` 12, pinned)."""
    run = run_of(core_factory, "c2")
    reset = _once(run, "resetrobot")
    _by(run, reset, RUNG_TOL_S + FENCE_ALLOW_S)
    disable = _once(run, "disablerobot")
    _at(run, disable, T_REPLY_S + R_S, ONE_TOL_S)
    assert disable.conn != reset.conn, f"not on a new connection: {run.timeline()}"


# -- criteria 3 and 4 -----------------------------------------------------------------------------


def test_c3_two_operator_stop_in_drag_mode_stop_drag_never_answered(
    core_factory: CoreFactory,
) -> None:
    """Criterion 3. Two; the operator's Stop in drag mode, `StopDrag()` never answered:
    `stopdrag` once, on the reserved connection, by 0.1; `resetrobot` once at 1.5 ± 0.1, on the
    main connection; `disablerobot` once at 2.5 ± 0.1; the arm ends disabled and out of drag.

    Breaks that make it fail: a `timeout` treated like `closed` (`StopDrag()` written again); the
    order wait ended only by the end of the exchange (the reset at 2.0)."""
    run = run_of(core_factory, "c3")
    stop_drag = _once(run, "stopdrag")
    assert stop_drag.kind == "reserved", run.timeline()
    _by(run, stop_drag, RUNG_TOL_S)
    reset = _once(run, "resetrobot")
    assert reset.kind == "main", run.timeline()
    _at(run, reset, OPERATOR_RESET_DUE_S, RUNG_TOL_S, FENCE_ALLOW_S)
    disable = _once(run, "disablerobot")
    _at(run, disable, OPERATOR_DISABLE_DUE_S, RUNG_TOL_S)
    assert (run.enabled, run.dragging) == (False, False), run.timeline()


def test_c4_one_operator_stop_in_drag_mode_stop_drag_never_answered(
    core_factory: CoreFactory,
) -> None:
    """Criterion 4. One; the same: `stopdrag` once by 0.1; `resetrobot` once at 2.2 ± 0.15;
    `disablerobot` once at 2.5 ± 0.15."""
    run = run_of(core_factory, "c4")
    _by(run, _once(run, "stopdrag"), RUNG_TOL_S)
    _at(run, _once(run, "resetrobot"), T_REPLY_S + R_S, ONE_TOL_S, FENCE_ALLOW_S)
    _at(run, _once(run, "disablerobot"), OPERATOR_DISABLE_DUE_S, ONE_TOL_S)
    assert (run.enabled, run.dragging) == (False, False), run.timeline()


# Criteria 5 and 6 (shutdown in drag mode, `StopDrag()` never answered) are the two cases of
# tests/faults/test_shutdown_phase4.py::test_a_stop_drag_that_is_never_answered_keeps_the_exit_
# inside_the_total, which M6 19.8 names as their test; criterion 17 is checked there too.


# -- criterion 7 ----------------------------------------------------------------------------------


def test_c7a_two_fault_latch_in_drag_mode_answered_keeps_the_order(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7(a). Two, everything answered: `stopdrag` arrives before `resetrobot`, both by
    0.1."""
    run = run_of(core_factory, "c7a")
    stop_drag, reset = _once(run, "stopdrag"), _once(run, "resetrobot")
    assert stop_drag.time_ns < reset.time_ns, run.timeline()
    _by(run, stop_drag, RUNG_TOL_S)
    _by(run, reset, RUNG_TOL_S + FENCE_ALLOW_S)


def test_c7b_two_a_later_command_waits_for_an_answer_that_comes_within_the_order_wait(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7(b). Two, the `StopDrag()` reply delayed by 0.05 s: `resetrobot` arrives at
    least 0.05 s after `stopdrag`, on the reserved connection (it followed the answer, not the
    order wait)."""
    run = run_of(core_factory, "c7b")
    stop_drag, reset = _once(run, "stopdrag"), _once(run, "resetrobot")
    assert (reset.time_ns - stop_drag.time_ns) / 1e9 >= 0.05 - ARRIVAL_TOL_S, run.timeline()
    assert reset.kind == "reserved", run.timeline()


def test_c7c_two_a_later_command_passes_an_unanswered_one_after_the_order_wait(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7(c). Two, `StopDrag()` never answered: `resetrobot` arrives on the main
    connection between 0.1 s and 0.2 s after `stopdrag`; `disablerobot` at 1.0 ± 0.1.

    Break that makes it fail: `STOP_ORDER_WAIT_S` set to 0 (the reset at once after the
    `StopDrag()`)."""
    run = run_of(core_factory, "c7c")
    stop_drag, reset = _once(run, "stopdrag"), _once(run, "resetrobot")
    gap_s = (reset.time_ns - stop_drag.time_ns) / 1e9
    assert reset.kind == "main", run.timeline()
    assert ORDER_WAIT_S - ARRIVAL_TOL_S <= gap_s <= 2 * ORDER_WAIT_S, (gap_s, run.timeline())
    _at(run, _once(run, "disablerobot"), FAULT_DISABLE_DUE_S, RUNG_TOL_S)


def test_c7d_one_fault_latch_in_drag_mode_stop_drag_never_answered(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7(d). One, `StopDrag()` never answered: `resetrobot` and then `disablerobot`
    at 2.2 ± 0.15, in that order."""
    run = run_of(core_factory, "c7d")
    reset, disable = _once(run, "resetrobot"), _once(run, "disablerobot")
    assert reset.time_ns < disable.time_ns, run.timeline()
    _at(run, reset, T_REPLY_S + R_S, ONE_TOL_S, FENCE_ALLOW_S)
    _at(run, disable, T_REPLY_S + R_S, ONE_TOL_S, FENCE_ALLOW_S)


ORDER_RUNS = 50


def test_c7_the_first_writes_of_a_latch_keep_their_order_over_50_latches(
    core_factory: CoreFactory,
) -> None:
    """Criterion 7 and decision 2 of M6 19.2, repeated: two connections, a fault latch in drag
    mode issues `StopDrag()` and `ResetRobot()` together; over 50 latches (one rig: enter drag
    mode, latch, at rest, Clear Stop, again) `resetrobot` never arrives before `stopdrag`, and
    when it arrives on the other connection it is no sooner than the order wait after it unless
    the `StopDrag()` was answered first (here it always is: then on the same connection).

    Break that makes it fail: `STOP_ORDER_WAIT_S` set to 0 (the two written microseconds apart
    on two sockets, in either order)."""
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    seen: list[tuple[float, str, str]] = []
    for n in range(ORDER_RUNS):
        rig.start_drag()
        t0 = time.perf_counter_ns()
        assert server_stop(rig).accepted
        stop_drag = wait_arrival(rig, "stopdrag", t0, 2.0)
        reset = wait_arrival(rig, "resetrobot", t0, 2.0)
        kinds = connection_kinds(rig.fake.received(), True)
        gap_s = (reset.time_ns - stop_drag.time_ns) / 1e9
        seen.append((round(gap_s, 4), kinds[stop_drag.connection_id], kinds[reset.connection_id]))
        assert reset.time_ns > stop_drag.time_ns, f"latch {n}: reset first; {seen[-5:]}"
        if reset.connection_id != stop_drag.connection_id:
            assert gap_s >= ORDER_WAIT_S - ARRIVAL_TOL_S, f"latch {n}: {seen[-5:]}"
        rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
        rig.clear_stop()
        rig.wait_core_at_rest()


# -- criterion 8 ----------------------------------------------------------------------------------


def test_c8a_two_a_reset_closed_once_is_written_again_at_once_on_the_main_connection(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8(a). Two, `close_on_commands_count = 1`: `resetrobot` twice, first on the
    reserved connection, second on the main connection within 0.1 s of the first; the second is
    carried out (the arm is at rest within 1.0 s and no `disablerobot` arrives). The fence holds.

    Break that makes it fail: a `closed` job not put back (one reset, the arm moves on)."""
    run = run_of(core_factory, "c8a")
    resets = run.arrivals("resetrobot")
    assert len(resets) == 2, run.timeline()
    assert (resets[0].kind, resets[1].kind) == ("reserved", "main"), run.timeline()
    assert resets[1].at_s - resets[0].at_s <= RUNG_TOL_S, run.timeline()
    still_s = run.extra["still_s"]
    assert still_s is not None, f"the arm never still: {run.timeline()}"
    assert still_s <= 1.0, run.timeline()
    _never(run, "disablerobot")
    _fence(run)


def test_c8b_two_a_reset_closed_twice_is_never_written_a_third_time(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8(b). Two, every `ResetRobot()` closed: exactly twice (reserved, then main
    within 0.1 s), never a third; `disablerobot` at 1.0 ± 0.1. Ruling 137(g): the owed reset
    whose second write was closed is no longer owed, so Clear Stop, tried after the 6.5 s
    window (the sequence at rest), is accepted within 2.0 s.

    Breaks that make it fail: a `closed` job not put back (once only); a job put back without
    the limit of two writes (a third); `"closed"` removed from the outcomes that end the owed
    reset in `_end_stop_exchange_locked` (Clear Stop refused `stop_in_progress` for ever)."""
    run = run_of(core_factory, "c8b")
    resets = run.arrivals("resetrobot")
    assert len(resets) == 2, run.timeline()
    assert (resets[0].kind, resets[1].kind) == ("reserved", "main"), run.timeline()
    assert resets[1].at_s - resets[0].at_s <= RUNG_TOL_S, run.timeline()
    _at(run, _once(run, "disablerobot"), FAULT_DISABLE_DUE_S, RUNG_TOL_S)
    _fence(run)
    accepted_s, codes = run.extra["clear_stop"]
    assert accepted_s is not None, f"Clear Stop never accepted: {set(codes)}; {run.timeline()}"


def test_c8c_one_a_reset_closed_once_is_written_again_after_the_reconnect(
    core_factory: CoreFactory,
) -> None:
    """Criterion 8(c). One, count 1: `resetrobot` twice, the second on a new connection 0.2 s to
    0.45 s after the first, and carried out (no `disablerobot`). The fence holds."""
    run = run_of(core_factory, "c8c")
    resets = run.arrivals("resetrobot")
    assert len(resets) == 2, run.timeline()
    assert resets[1].conn != resets[0].conn, run.timeline()
    assert R_S <= resets[1].at_s - resets[0].at_s <= 0.45, run.timeline()
    _never(run, "disablerobot")
    _fence(run)


# -- criteria 9, 10 and 11 ------------------------------------------------------------------------


def test_c9_two_a_command_never_written_goes_back_and_the_main_connection_writes_it(
    core_factory: CoreFactory,
) -> None:
    """Criterion 9. Two; the reserved connection dropped by the fake robot after the reset rung
    and before the disable rung: `disablerobot` arrives once, on the main connection, within 0.1
    s of its due time."""
    run = run_of(core_factory, "c9")
    disable = _once(run, "disablerobot")
    assert disable.kind == "main", run.timeline()
    _at(run, disable, FAULT_DISABLE_DUE_S, RUNG_TOL_S)


def test_c10_two_a_poll_in_flight_on_the_reserved_connection_holds_no_stop_command(
    core_factory: CoreFactory,
) -> None:
    """Criterion 10. Two; `RobotMode()` answered after 1.9 s, a poll in flight on the reserved
    connection at the latch: the fault latch's `resetrobot` arrives on the main connection by
    0.1, not after the poll.

    Break that makes it fail: the main worker never claiming while the reserved connection is up
    (the reset after the poll's 1.9 s)."""
    run = run_of(core_factory, "c10")
    reset = _once(run, "resetrobot")
    assert reset.kind == "main", run.timeline()
    _by(run, reset, RUNG_TOL_S + FENCE_ALLOW_S)


def test_c11a_two_both_waiting_the_main_connection_free_first_writes(
    core_factory: CoreFactory,
) -> None:
    """Criterion 11(a). Two; a fault latch, `ResetRobot()` never answered on the reserved
    connection, the arm moving; a `GetErrorID()` in flight on the main connection from 0.2 s
    before the disable rung, answered after 1.0 s: `disablerobot` arrives once, on the main
    connection, within 0.1 s after that reply (about 1.8)."""
    run = run_of(core_factory, "c11a")
    disable = _once(run, "disablerobot")
    assert disable.kind == "main", run.timeline()
    reply_s = run.s(run.extra["slow_reply_ns"])
    assert reply_s - ARRIVAL_TOL_S <= disable.at_s <= reply_s + RUNG_TOL_S, (
        reply_s,
        run.timeline(),
    )


def test_c11b_two_both_waiting_the_reserved_connection_up_again_first_writes(
    core_factory: CoreFactory,
) -> None:
    """Criterion 11(b). The same with the `GetErrorID()` answered after 1.9 s: `disablerobot`
    arrives once, on the reserved connection, which is up again first, at 2.2 ± 0.15."""
    run = run_of(core_factory, "c11b")
    disable = _once(run, "disablerobot")
    assert disable.kind == "reserved", run.timeline()
    _at(run, disable, T_REPLY_S + R_S, ONE_TOL_S)


# -- criterion 12: the invariant ------------------------------------------------------------------

INVARIANT_PAIRS = {
    "everything answered": ("i1", "i2"),
    "ResetRobot() never answered": ("c2", "c1"),
    "StopDrag() never answered": ("c4", "c3"),
    "StopDrag() never answered, fault latch in drag mode": ("c7d", "c7c"),
    "ResetRobot() closed once": ("c8c", "c8a"),
    "a slow GetErrorID() in flight on the main connection at the latch": ("v1", "v2"),
    "the reserved connection dropped just before the latch": ("i1", "vi2"),
    "a slow poll in flight on the reserved connection": ("i1", "c10"),
}


@pytest.mark.parametrize("case", list(INVARIANT_PAIRS))
def test_c12_the_reserved_connection_never_makes_a_stop_command_later(
    core_factory: CoreFactory, case: str
) -> None:
    """Criterion 12, the invariant of `motion.md` 12: for each scenario run once with one
    connection and once with two, every Stop command's first arrival with two is no later than
    with one plus `INVARIANT_ALLOW_S` (0.1 s until ruling 137(d) tightened it to 0.025 s; a
    `ResetRobot()` after a jog also carries its fence, `FENCE_ALLOW_S`), and one that arrives
    with one arrives with two."""
    one_key, two_key = INVARIANT_PAIRS[case]
    one, two = run_of(core_factory, one_key), run_of(core_factory, two_key)
    for name in sorted(STOP_CLASS):
        first_one = one.first(name)
        if first_one is None:
            continue
        first_two = two.first(name)
        assert first_two is not None, f"{name}: with one at {first_one.at_s:.3f}, never with two"
        fenced = name == "resetrobot" and bool(one.servojs() or two.servojs())
        allow_s = INVARIANT_ALLOW_S + (FENCE_ALLOW_S if fenced else 0.0)
        assert first_two.at_s <= first_one.at_s + allow_s, (
            f"{name}: {first_two.at_s:.3f} s with two, {first_one.at_s:.3f} s with one; "
            f"{one.timeline()} || {two.timeline()}"
        )


# -- criterion 13 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["c13", "c13n"], ids=["then-quiet", "then-a-new-stop"])
def test_c13_clear_stop_waits_for_the_unanswered_command_and_nothing_of_the_latch_follows(
    core_factory: CoreFactory, key: str
) -> None:
    """Criterion 13. Two; the operator's Stop on a drifting arm; the escalation's `ResetRobot()`
    never answered; the arm brought to rest once it arrived, so the sequence is at rest before
    the disable rung. `clear_stop` every 20 ms is refused `stop_in_progress`, and no other code,
    until 2.0 ± 0.3 s after the reset arrived, then accepted; nothing Stop-class arrives in the
    3 s after the acceptance. With a new fault latch at once after the acceptance (latch N+1):
    only its own command arrives, one `resetrobot` at that latch.

    Break that makes it fail: Clear Stop not held by a claimed job (accepted at rest, about
    0.2 s after the reset)."""
    run = run_of(core_factory, key)
    extra = run.extra
    codes = {code for _, code in extra["refused"]}
    assert codes == {"stop_in_progress"}, extra["refused"][-5:]
    accepted_s = (extra["accepted_ns"] - extra["reset_ns"]) / 1e9
    assert abs(accepted_s - T_REPLY_S) <= 0.3, (accepted_s, run.timeline())
    assert run.event_s("at_rest") is not None
    assert run.event_s("at_rest") < OPERATOR_DISABLE_DUE_S
    after = run.stop_commands(extra["accepted_ns"])
    if key == "c13":
        assert not after, f"Stop-class after the acceptance: {run.timeline()}"
    else:
        new_latch_ns = extra["new_latch_ns"]
        assert [a.name for a in after] == ["resetrobot"], run.timeline()
        assert abs(after[0].time_ns - new_latch_ns) / 1e9 <= RUNG_TOL_S + FENCE_ALLOW_S
    _never_after(run, extra["accepted_ns"], "disablerobot")


def _never_after(run: Run, after_ns: int, name: str) -> None:
    late = list(run.arrivals(name, after_ns))
    assert not late, f"{name} after the acceptance: {run.timeline()}"


# -- criterion 14 ---------------------------------------------------------------------------------


def test_c14b_disable_and_auto_disable_are_refused_while_the_sequences_disable_is_outstanding(
    core_factory: CoreFactory,
) -> None:
    """Criterion 14(b). The operator's Stop in drag mode with `stop_drag_ignored`, the fake
    robot's disable taking 0.3 s: `disable` and `auto_disable` submitted every 5 ms from the
    `stop` event of the disable rung are never accepted while the arm reads enabled (refused
    `stop_in_progress`), and `disablerobot` arrives exactly once.

    Break that makes it fail: the outstanding `DisableRobot()` not kept."""
    run = run_of(core_factory, "c14b")
    tries = run.extra["tries"]
    accepted = [t for t in tries if t[3]]
    assert not accepted, f"accepted: {accepted[:4]}"
    while_enabled = {code for _, enabled, _, ok, code in tries if enabled and not ok}
    assert "stop_in_progress" in while_enabled, while_enabled
    assert while_enabled <= {"stop_in_progress", "busy"}, while_enabled
    _once(run, "disablerobot")
    assert not run.enabled, run.timeline()


def test_c14c_the_outstanding_disable_ends_after_1_5_s_and_a_disable_then_sends_a_second(
    core_factory: CoreFactory,
) -> None:
    """Criterion 14(c). The operator's Stop on a drifting arm with `reset_ignored` and
    `disable_ignored`, the arm brought to rest when `disablerobot` has arrived: `disable` and
    `clear_stop` are refused `stop_in_progress` until 1.5 ± 0.1 s after that arrival; a
    `disable` accepted then sends a second `disablerobot`.

    Break that makes it fail: the outstanding record never ended by time (never accepted)."""
    run = run_of(core_factory, "c14c")
    tries, accepted = run.extra["tries"], run.extra["accepted"]
    assert set(accepted) == {"clear_stop", "disable"}, (accepted, tries[-4:])
    for kind, at_s in accepted.items():
        assert abs(at_s - STOP_DISABLE_TIMEOUT_S) <= RUNG_TOL_S, (kind, at_s, run.timeline())
    early = {code for t, _, ok, code in tries if not ok and t < STOP_DISABLE_TIMEOUT_S - RUNG_TOL_S}
    assert early == {"stop_in_progress"}, early
    disables = run.arrivals("disablerobot")
    assert len(disables) == 2, run.timeline()
    second_s = (disables[1].time_ns - run.extra["disable_ns"]) / 1e9
    assert second_s >= accepted["disable"] - ARRIVAL_TOL_S, (second_s, run.timeline())


@pytest.mark.parametrize("key", ["c14d", "c14e"], ids=["arm-disabled", "disable-ignored"])
def test_c14d_the_idle_timer_sends_no_second_disable_while_the_first_is_outstanding(
    core_factory: CoreFactory, key: str
) -> None:
    """Criterion 14(d). The idle timer (`idle_disable_s` 1.0, the attendance clock held) falls
    due during the Stop sequence. `arm-disabled`: the window of 14(b) (`stop_drag_ignored`; the
    fake's disable takes 0.3 s): `disablerobot` arrives once. `disable-ignored`: the arm stays
    enabled after the sequence's disable (`disable_ignored`, brought to rest), so the timer's
    `auto_disable`, refused while the first is outstanding, is accepted 1.5 ± 0.1 s after it
    (one of the two places a second `DisableRobot()` is allowed, core.md 7.3): the timer was
    due inside the window and sent nothing there.

    Break that makes it fail: the outstanding `DisableRobot()` not kept (a second one inside the
    window)."""
    run = run_of(core_factory, key)
    disables = run.arrivals("disablerobot")
    if key == "c14d":
        assert len(disables) == 1, run.timeline()
        assert not run.enabled, run.timeline()
        return
    assert len(disables) == 2, run.timeline()
    gap_s = (disables[1].time_ns - disables[0].time_ns) / 1e9
    assert abs(gap_s - STOP_DISABLE_TIMEOUT_S) <= RUNG_TOL_S + 0.05, (gap_s, run.timeline())


# -- criterion 15 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["c15two", "c15one"], ids=["two", "one"])
def test_c15_a_disable_whose_connection_closes_is_written_once_more(
    core_factory: CoreFactory, key: str
) -> None:
    """Criterion 15. The operator's Stop on a drifting arm with `reset_ignored` and
    `disable_closes_connection`. Two: `disablerobot` twice, on the reserved and then, within
    0.1 s, on the main connection; never a third; the dashboard link is up again within 1.0 s;
    the arm is disabled. One: at most twice, the second, if any, on the new connection.

    Break that makes it fail: a `closed` job not put back (once only, with two)."""
    run = run_of(core_factory, key)
    disables = run.arrivals("disablerobot")
    assert not run.enabled, run.timeline()
    if key == "c15two":
        assert len(disables) == 2, run.timeline()
        assert (disables[0].kind, disables[1].kind) == ("reserved", "main"), run.timeline()
        assert disables[1].at_s - disables[0].at_s <= RUNG_TOL_S, run.timeline()
        ups = [t for t in run.extra["link_ups_ns"] if t > disables[1].time_ns]
        assert ups, run.timeline()
        assert (ups[0] - disables[1].time_ns) / 1e9 <= 1.0, run.timeline()
        return
    assert 1 <= len(disables) <= 2, run.timeline()
    if len(disables) == 2:
        assert disables[1].conn != disables[0].conn, run.timeline()


# -- criterion 16 ---------------------------------------------------------------------------------


class HeldConnect:
    """Stands in for the core's `TextChannel` (M6 19.8: a connect that is under way cannot be
    produced over localhost): once armed, the next `connect()` made by the thread named
    `thread_prefix...` connects and then does not return until the test releases it."""

    def __init__(self) -> None:
        self.thread_prefix: str | None = None
        self.entered = threading.Event()
        self.release = threading.Event()
        gate = self

        class Channel(TextChannel):
            def connect(self) -> None:
                super().connect()
                prefix = gate.thread_prefix
                if prefix is not None and threading.current_thread().name.startswith(prefix):
                    gate.thread_prefix = None
                    gate.entered.set()
                    gate.release.wait(5.0)  # a bound only; the test releases it

        self.channel = Channel


@pytest.fixture
def held_connect(monkeypatch: pytest.MonkeyPatch) -> Iterator[HeldConnect]:
    gate = HeldConnect()
    monkeypatch.setattr(robot_core_module, "TextChannel", gate.channel)
    try:
        yield gate
    finally:
        gate.release.set()


@pytest.mark.parametrize("which", ["main", "reserved"])
def test_c16_a_connection_whose_connect_returns_after_the_stop_request_carries_nothing(
    core_factory: CoreFactory, held_connect: HeldConnect, which: str
) -> None:
    """Criterion 16. A dashboard connection, main or reserved, whose `connect()` returns after
    the core's stop was requested carries no command at all; and after `stop()` has returned no
    command arrives on any port for 1.0 s.

    Reaches inside the core: its `TextChannel` is replaced by one whose `connect()` is held.

    Break that makes it fail (`main`): the stopping flag not read after `connect()`."""
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    fake = rig.fake
    conn = main_conn(rig, True) if which == "main" else wait_reserved_up(rig)
    held_connect.thread_prefix = "cr3-dash-" if which == "main" else "cr3-stop-"
    before_total = fake.snapshot().connections_total["dashboard"]
    fake.drop_connection("dashboard", conn)
    assert held_connect.entered.wait(5.0), "precondition: the reconnect is held in connect()"
    wait_until(
        lambda: fake.snapshot().connections_total["dashboard"] > before_total,
        2.0,
        "the held connection accepted by the fake robot",
    )
    new_conn = fake.snapshot().connections_total["dashboard"]
    stopper = threading.Thread(target=rig.core.stop, name="test-core-stop", daemon=True)
    stopper.start()
    wait_until(rig.core._stopping.is_set, 2.0, "the stop requested")
    held_connect.release.set()
    stopper.join(5.0)
    assert not stopper.is_alive(), "stop() did not return"
    stopped_ns = time.perf_counter_ns()
    on_new = [
        r.name for r in fake.received() if r.port == "dashboard" and r.connection_id == new_conn
    ]
    assert not on_new, f"the connection that connected after the stop request carried {on_new}"
    time.sleep(1.0)
    late = [(r.port, r.name) for r in fake.received() if r.time_ns > stopped_ns]
    assert not late, f"after stop() returned: {late}"


# -- criterion 17 ---------------------------------------------------------------------------------


def test_c17_the_reserved_connection_carried_only_stop_commands_in_every_scenario(
    core_factory: CoreFactory,
) -> None:
    """Criterion 17, over every scenario of this file (the autouse fixture checks each test's
    own rigs as well): the reserved connection carries only `robotmode`, `stopdrag`,
    `resetrobot` and `disablerobot`, never a Modbus command."""
    keys = [key for key, spec in SPECS.items() if spec.two]
    found: dict[str, list[str]] = {}
    for key in keys:
        run = run_of(core_factory, key)
        bad = reserved_violations(run.received, True)
        if bad:
            found[key] = bad
        assert not [r for r in run.received if r.name in MODBUS], key
    assert not found, found


# -- criterion 18 ---------------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["i1", "i2"], ids=["one", "two"])
def test_c18_a_fault_latch_with_everything_answered_is_as_before(
    core_factory: CoreFactory, key: str
) -> None:
    """Criterion 18. With everything answered (the reset does nothing to the drifting arm, the
    disable stops it), a fault latch is command for command and time for time as before the
    ruling: one `resetrobot` at the latch (rulings 74 and 76), one `disablerobot` at 1.0 ± 0.1,
    then at rest; nothing else."""
    run = run_of(core_factory, key)
    reset = _once(run, "resetrobot")
    assert abs(reset.at_s) <= RUNG_TOL_S + FENCE_ALLOW_S, run.timeline()
    _at(run, _once(run, "disablerobot"), FAULT_DISABLE_DUE_S, RUNG_TOL_S)
    _never(run, "stopdrag")
    assert run.event_s("at_rest") is not None, run.timeline()
    assert run.event_s("escalated", "estop_required") is None, run.timeline()
    if run.two:
        assert reset.kind == "reserved", run.timeline()


@pytest.mark.parametrize("key", ["n1", "n2"], ids=["one", "two"])
def test_c18_an_operator_stop_in_drag_mode_with_everything_answered_is_as_before(
    core_factory: CoreFactory, key: str
) -> None:
    """Criterion 18. The operator's Stop in drag mode, everything answered: one `stopdrag` at the
    latch, on the reserved connection with two; drag mode ends, the sequence is at rest, and
    nothing else is sent; the arm stays enabled."""
    run = run_of(core_factory, key)
    stop_drag = _once(run, "stopdrag")
    _by(run, stop_drag, RUNG_TOL_S)
    if run.two:
        assert stop_drag.kind == "reserved", run.timeline()
    _never(run, "resetrobot")
    _never(run, "disablerobot")
    assert run.event_s("at_rest") is not None, run.timeline()
    assert (run.enabled, run.dragging) == (True, False), run.timeline()


# -- the owed reset of a fault latch, whatever happens ---------------------------------------------


def _dashboard_record(rig: DragRig, after_ns: int, ref_ns: int) -> str:
    """Ruling 143(b): the fake robot's whole dashboard record from `after_ns`, for a failure's
    message: (connection, kind, command, seconds from `ref_ns`)."""
    kinds = connection_kinds(rig.fake.received(), True)
    rows = [
        (r.connection_id, kinds.get(r.connection_id), r.name, round((r.time_ns - ref_ns) / 1e9, 4))
        for r in rig.fake.received()
        if r.port == "dashboard" and r.time_ns >= after_ns
    ]
    return f"record from {(after_ns - ref_ns) / 1e9:.3f} s: {rows}"


def test_the_owed_reset_is_written_whatever_happens_both_held_and_closed_at_rest(
    core_factory: CoreFactory,
) -> None:
    """Rulings 114(a), 116(f) and 127: a fault latch during a jog, the arm held back (it reads
    at rest at once); both connections busy with slow exchanges, so the reset is not written
    before the sequence is at rest; its first write is then closed by the fake robot. The owed
    reset goes back to the queue at rest and is written once more, at once, on the first
    connection that is free (the other one once its own slow exchange is answered, or the closed
    one once it is up again), and carried out; Clear Stop is
    refused `stop_in_progress` until the first write, and is not accepted before the second;
    nothing is written a third time. (The reconnect: tests/faults/test_owed_reset.py, the
    `dashboard_down` cases.)

    Ruling 143(b), settled from a failing run's record (1 run in 56, no process stall): both held
    exchanges ended within 0.1 ms of each other; the main connection claimed the reset (closed
    by the fake), and the reserved connection, free with nothing it could claim, wrote its
    overdue poll, itself held 1.8 s, as was the main connection's reconnect `RobotMode()`: so no
    connection was free until 1.8 s later, and the re-write then was what the rule asks. The
    test's assumption ("the other connection stays free") was wrong, not the product. Only the
    two exchanges of `hold_both` are now held; every later poll is answered at once, and the
    second write is asserted no later than `REWRITE_AT_ONCE_S` after the first connection was
    free again (measured over 62 runs: 0.5 to 1.4 ms after the other connection's held exchange
    ended, or after the closed connection's reconnect when that came first). On failure the
    message carries the fake's dashboard record.

    Break that makes it fail: a `closed` job not put back (one reset only; Clear Stop accepted
    with the reset never carried out)."""
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    faults = rig.fake.faults
    reserved = reserved_conn(rig)
    try:
        t0 = time.perf_counter_ns()
        motion_id, result = rig.jog(1, 1)
        assert result.accepted, result
        rig.wait_fake_moving(1, 3.0)
        time.sleep(0.2)
        held = hold_both(rig, reserved, SLOW_MAIN_S)
        # Ruling 143(b): only these two exchanges are held (the fake fixed their delay when they
        # arrived); every later poll is answered at once, so that each connection is free from
        # the end of its held exchange on, whichever claims the reset first.
        faults.reply_delay_by_command = {}
        faults.close_on_commands = frozenset({"resetrobot"})
        faults.close_on_commands_count = 1
        faults.follower_frozen = True
        try:
            rig.wait_motion_end(motion_id, 3.0)
        finally:
            rig.stop_heartbeats()
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
        )
        at_rest_ns = time.perf_counter_ns()
        assert not rig.dashboard_named("resetrobot", t0), "precondition: the reset held at rest"
        refused: list[tuple[int, str | None]] = []
        deadline = time.perf_counter() + 6.0
        while True:
            assert time.perf_counter() < deadline, f"Clear Stop never accepted: {refused[-3:]}"
            before_ns = time.perf_counter_ns()
            cleared = rig.submit(CommandKind.CLEAR_STOP)
            if cleared.accepted:
                break
            refused.append((before_ns, cleared.code))
            time.sleep(0.01)
        time.sleep(1.0)
        resets = rig.dashboard_named("resetrobot", t0)
        where = [(r.connection_id, round((r.time_ns - at_rest_ns) / 1e9, 3)) for r in resets]
        where_s = f"{where}; {_dashboard_record(rig, held.reserved_ns - int(0.6e9), at_rest_ns)}"
        assert len(resets) == 2, where_s
        first, second = resets
        assert first.time_ns > at_rest_ns, where_s
        tol_ns = int(ARRIVAL_TOL_S * 1e9)
        assert held.first_free_ns - tol_ns <= first.time_ns, where_s
        assert first.time_ns <= held.first_free_ns + int(RUNG_TOL_S * 1e9), where_s
        reserved_free_ns = held.reserved_ns + int(SLOW_MAIN_S * 1e9)
        other_free_ns = held.main_free_ns if first.connection_id == reserved else reserved_free_ns
        assert second.connection_id != first.connection_id, where_s
        # Ruling 143(b): the first connection really free after the first write: the other one
        # when its held exchange was answered, or the closed one once it is up again (its new
        # connection's `RobotMode()`), whichever came first.
        before_conns = {
            r.connection_id
            for r in rig.fake.received()
            if r.port == "dashboard" and r.time_ns <= first.time_ns
        }
        reconnected = [
            r.time_ns
            for r in rig.dashboard_named("robotmode", first.time_ns)
            if r.connection_id not in before_conns
        ]
        free_ns = min([other_free_ns, *reconnected[:1]])
        due_ns = max(free_ns, first.time_ns)
        assert first.time_ns <= second.time_ns <= due_ns + int(REWRITE_AT_ONCE_S * 1e9), (
            f"written again {(second.time_ns - due_ns) / 1e9:.4f} s after a connection was free "
            f"({(free_ns - at_rest_ns) / 1e9:.4f} s): {where_s}"
        )
        assert second.time_ns < before_ns, f"Clear Stop accepted before the second write: {where_s}"
        # Until the first write the refusal is the owed reset's; the close of a write on the main
        # connection then takes the link down for a moment (refused for the state as well).
        early = {code for t, code in refused if t < first.time_ns}
        assert early == {"stop_in_progress"}, early
        assert len([t for t, _ in refused if t < first.time_ns]) >= 5, "precondition: tried at rest"
        assert not rig.servojs(first.time_ns), "a ServoJ after the reset"
        faults.follower_frozen = False
    finally:
        faults.reset()


# -- ruling 137(d): a reserved connection asleep in an order wait is not free ----------------------

POLL_REPLY_S = 0.06  # RobotMode() answered 60 ms late: the reserved connection's polls
STOP_DRAG_REPLY_S = 0.04  # StopDrag() answered 40 ms late
# The latch 40 ms into a reserved poll: the poll ends 20 ms after the latch, while the StopDrag()
# written on the main connection still waits for its answer (at 40 ms) and less than the order
# wait after it, so the reserved worker sleeps in an order wait when that answer comes.
INTO_POLL_S = 0.04
PLACED_RUNS = 10
PLACING_ATTEMPTS = 25
REVIEWER_ALLOW_S = 0.02  # ruling 137(d): with two, no later than with one plus 0.02 s
PLACING_SLACK_S = 0.005  # ARRIVAL_TOL_S: the two connections' arrivals stamped by two threads


@dataclass(frozen=True)
class DragFault:
    """One fault latch in drag mode of ours: when `ResetRobot()` arrived (s from the latch), on
    which kind of connection the two commands arrived, and whether the run was placed as the
    case needs (`why` says what was seen)."""

    reset_s: float
    stop_drag_kind: str
    reset_kind: str
    placed: bool
    why: str


def _drag_fault(rig: DragRig, two: bool, place: str) -> DragFault:
    """Drag mode of ours, then a fault latch (`halt_failed`) placed by `place`: `any` (one
    connection), `in_poll` (`INTO_POLL_S` into a poll of the reserved connection) or
    `reserved_free` (5 ms after a poll of the reserved connection was answered). Waits for the
    sequence at rest, clears Stop and returns what arrived."""
    rig.start_drag()
    poll = None
    if place != "any":
        conn = reserved_conn(rig)
        poll = wait_arrival(
            rig, "robotmode", time.perf_counter_ns(), 1.5, lambda r: r.connection_id == conn
        )
        after_s = INTO_POLL_S if place == "in_poll" else 0.005
        sleep_until_ns(poll.time_ns + int(after_s * 1e9))
    t0 = time.perf_counter_ns()
    assert server_stop(rig).accepted
    latch_ns = latched_after(rig, t0).t_ns
    stop_drag = wait_arrival(rig, "stopdrag", t0, 1.0)
    reset = wait_arrival(rig, "resetrobot", t0, 1.0)
    rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    rig.clear_stop()
    rig.wait_core_at_rest()
    kinds = connection_kinds(rig.fake.received(), two)
    sd_kind, reset_kind = kinds[stop_drag.connection_id], kinds[reset.connection_id]
    placed, why = True, f"stopdrag {sd_kind}, resetrobot {reset_kind}"
    if poll is not None and place == "in_poll":
        poll_end_ns = poll.time_ns + int(POLL_REPLY_S * 1e9)
        answer_ns = stop_drag.time_ns + int(STOP_DRAG_REPLY_S * 1e9)
        slack_ns = int(PLACING_SLACK_S * 1e9)
        placed = (
            sd_kind == "main"
            and poll.time_ns < stop_drag.time_ns < poll_end_ns
            and poll_end_ns < answer_ns - slack_ns
        )
        why += (
            f"; poll {(poll.time_ns - latch_ns) / 1e6:.1f} ms, its end "
            f"{(poll_end_ns - latch_ns) / 1e6:.1f} ms, StopDrag() answered "
            f"{(answer_ns - latch_ns) / 1e6:.1f} ms"
        )
    elif place == "reserved_free":
        main_busy = [
            r.name
            for r in rig.fake.received()
            if r.port == "dashboard"
            and kinds[r.connection_id] == "main"
            and latch_ns <= r.time_ns <= reset.time_ns
        ]
        placed = sd_kind == "reserved" and not main_busy
        why += f"; on the main connection meanwhile {main_busy}"
    return DragFault((reset.time_ns - latch_ns) / 1e9, sd_kind, reset_kind, placed, why)


_ONE_RESETS: list[float] = []


def _one_connection_resets(core_factory: CoreFactory) -> list[float]:
    """`ResetRobot()`'s arrival (s from the latch) over `PLACED_RUNS` fault latches in drag mode
    with one connection, `StopDrag()` answered 40 ms late (kept for both tests below)."""
    if not _ONE_RESETS:
        rig = make_rig(core_factory, False)
        prepare(rig, False)
        rig.fake.faults.reply_delay_by_command = {"stopdrag": STOP_DRAG_REPLY_S}
        _ONE_RESETS.extend(_drag_fault(rig, False, "any").reset_s for _ in range(PLACED_RUNS))
    return _ONE_RESETS


def _placed_runs(rig: DragRig, place: str) -> tuple[list[DragFault], list[DragFault]]:
    placed: list[DragFault] = []
    missed: list[DragFault] = []
    for _ in range(PLACING_ATTEMPTS):
        if len(placed) == PLACED_RUNS:
            break
        run = _drag_fault(rig, True, place)
        (placed if run.placed else missed).append(run)
    assert len(placed) == PLACED_RUNS, (
        f"only {len(placed)} of {PLACING_ATTEMPTS} runs placed as the case needs: {missed[:3]}"
    )
    return placed, missed


def test_d_a_reserved_connection_asleep_in_an_order_wait_does_not_make_the_reset_later(
    core_factory: CoreFactory,
) -> None:
    """Ruling 137(d) (RR-A-M4), the reviewer's case: a fault latch in drag mode of ours, the
    fake's `RobotMode()` replies 60 ms late and its `StopDrag()` replies 40 ms late; the latch is
    placed 40 ms into a poll of the reserved connection (the test waits for that poll's arrival
    on the fake and sleeps to 40 ms after it). `StopDrag()` then goes on the main connection;
    the poll ends 20 ms after the latch and the reserved worker sleeps out an order wait behind
    it; `StopDrag()` is answered at about 40 ms. A run counts as placed only when the fake's
    record shows exactly that (`StopDrag()` on the main connection, written while the poll was in
    flight, the poll answered at least 5 ms before `StopDrag()`); others are retried, and the
    test fails loudly if fewer than 10 of 25 are placed. Over 10 placed runs `ResetRobot()`
    arrives with two connections no later than the earliest of 10 runs with one connection plus
    0.02 s (it came 0.06 s later before the correction).

    Proven by breaking the product: the order-wait flag never set (`_stop_channel_order_wait =
    True` removed in `_claim_stop_locked`) made it fail (the reset about 0.1 s after the latch)."""
    one = _one_connection_resets(core_factory)
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    rig.fake.faults.reply_delay_by_command = {
        "robotmode": POLL_REPLY_S,
        "stopdrag": STOP_DRAG_REPLY_S,
    }
    placed, missed = _placed_runs(rig, "in_poll")
    two = [run.reset_s for run in placed]
    print(f"\n137(d) one: {sorted(one)}\n137(d) two: {sorted(two)}; missed {len(missed)}")
    assert max(two) <= min(one) + REVIEWER_ALLOW_S, (
        f"two {sorted(two)}, one {sorted(one)}",
        [r.why for r in placed],
    )


def test_d_the_mirror_main_worker_asleep_in_an_order_wait_costs_nothing(
    core_factory: CoreFactory,
) -> None:
    """Ruling 137(d), the mirror case the implementer argued cannot cost time: the reserved
    connection free at the latch (5 ms after one of its polls was answered), so it writes
    `StopDrag()` (answered 40 ms late) and the main worker, finding `ResetRobot()` behind a
    claimed and unanswered command written less than the order wait ago, sleeps in an order wait;
    nothing else is on the main connection until the reset (checked on the fake's record; a run
    that shows otherwise is retried). The reserved worker never gives way: `ResetRobot()` goes on
    the reserved connection at `StopDrag()`'s answer, over 10 runs no later than the earliest of
    the one-connection runs plus 0.02 s."""
    one = _one_connection_resets(core_factory)
    rig = make_rig(core_factory, True)
    prepare(rig, True)
    rig.fake.faults.reply_delay_by_command = {"stopdrag": STOP_DRAG_REPLY_S}
    placed, missed = _placed_runs(rig, "reserved_free")
    two = [run.reset_s for run in placed]
    print(f"\n137(d) mirror one: {sorted(one)}\n137(d) mirror two: {sorted(two)}")
    print(f"137(d) mirror runs not placed: {len(missed)}")
    assert {run.reset_kind for run in placed} == {"reserved"}, [r.why for r in placed]
    assert max(two) <= min(one) + REVIEWER_ALLOW_S, (
        f"two {sorted(two)}, one {sorted(one)}",
        [r.why for r in placed],
    )


# -- ruling 137(f)(i): a claim is released on every path ------------------------------------------

PROBE = "test: a log line whose handler raises (ruling 137(f))"


class RaisingHandler(logging.Handler):
    """A handler of the core's motion log (`cr3.control.motion`, the logger its `_flush_events`
    hands the queued lines to) that raises once, for the probe line, on the armed thread."""

    def __init__(self) -> None:
        super().__init__()
        self.armed_thread: int | None = None
        self.raised_in: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() == PROBE and threading.get_ident() == self.armed_thread:
            self.armed_thread = None
            self.raised_in.append(threading.current_thread().name)
            raise RuntimeError("a log handler raised (test)")


@pytest.mark.parametrize("two", [False, True], ids=["one", "two"])
def test_f_a_claim_is_released_when_the_flush_after_its_reply_section_raises(
    core_factory: CoreFactory, two: bool
) -> None:
    """Ruling 137(f)(i): a fault latch in drag mode of ours queues `StopDrag()` and `ResetRobot()`;
    the section that ends `StopDrag()`'s exchange claims `ResetRobot()` (the main worker with one
    connection; the reserved worker with two, the main one then sleeping in an order wait). The
    worker's flush right after that section hands a line to the core's motion log, whose handler
    raises. The claimed reset is still written, once, after that worker's reconnect (with two:
    by the main connection, the reserved one being down), and Clear Stop is accepted afterwards.

    Reaches inside the core (ruling 112(d)'s allowance): the instance's `_carry_stop_job` is
    wrapped to see the claim it returns (passed through unchanged), and its `_flush_events` to
    log the probe line on that worker's thread just before the real flush; the raise comes from
    a real handler of the real logger.

    Proven by breaking the product: the `finally` release removed (`self._release_unwritten(
    attempt)` in `_serve_dashboard` for `one`, in `_serve_stop_channel` for `two`) made it fail
    (the reset never written, Clear Stop refused `stop_in_progress` for ever)."""
    rig = make_rig(core_factory, two)
    prepare(rig, two, drag=True)
    core = rig.core
    log = logging.getLogger("cr3.control.motion")
    handler = RaisingHandler()
    log.addHandler(handler)
    real_carry = core._carry_stop_job
    real_flush = core._flush_events
    claimed: list[tuple[str, str]] = []

    def carry(client: Any, claim: Any, channel: str, *, claim_next: bool = True) -> Any:
        lost, attempt = real_carry(client, claim, channel, claim_next=claim_next)
        if attempt is not None and attempt[0] is not None and not claimed:
            claimed.append((channel, attempt[0].job.command))
            handler.armed_thread = threading.get_ident()
        return lost, attempt

    def flush() -> None:
        if handler.armed_thread == threading.get_ident():
            log.error(PROBE)
        real_flush()

    core._carry_stop_job = carry  # type: ignore[method-assign]
    core._flush_events = flush  # type: ignore[method-assign]
    try:
        t0 = time.perf_counter_ns()
        assert server_stop(rig).accepted
        latch_ns = latched_after(rig, t0).t_ns
        reset = wait_arrival(rig, "resetrobot", t0, 3.0)
        rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
        tries = clear_stop_until_accepted(rig, 3.0)
    finally:
        del core._carry_stop_job
        del core._flush_events
        log.removeHandler(handler)
    kinds = connection_kinds(rig.fake.received(), two)
    stop_drag = wait_arrival(rig, "stopdrag", t0, 0.1)
    where = [
        (r.name, kinds[r.connection_id], round((r.time_ns - latch_ns) / 1e9, 3))
        for r in rig.dashboard_received(t0)
        if r.name in STOP_CLASS
    ]
    assert claimed == [("stop" if two else "main", "ResetRobot()")], claimed
    assert len(handler.raised_in) == 1, handler.raised_in
    assert len(rig.dashboard_named("resetrobot", t0)) == 1, where
    assert reset.connection_id != stop_drag.connection_id, where
    assert kinds[reset.connection_id] == "main", where
    assert tries.accepted_ns > reset.time_ns, where
    assert tries.codes() <= {"stop_in_progress", "state_refused"}, tries.codes()


# -- ruling 137(f)(iii): an operator's Disable and the sequence's disable rung -------------------


def test_f_an_operators_disable_from_before_the_latch_and_the_sequences_disable_rung(
    core_factory: CoreFactory,
) -> None:
    """Ruling 137(f)(iii), `core.md` 7.3 as amended ("An operator's Disable that was already
    under way when Stop was latched is not counted"): one connection, the fake ignoring
    `ResetRobot()` and `DisableRobot()`; a `GetErrorID()` whose reply the fake holds 1.0 s on the
    main connection; Disable accepted at rest (its `DisableRobot()` waits behind the held reply);
    the arm then drifts, and once the core sees it moving the operator's Stop (an armed
    sequence, which escalates). Over 4.5 s from the latch exactly this is sent, and
    nothing else but the periodic queries: the operation's `DisableRobot()` after the held reply
    (ruling 134(c): a disable from before the latch is written), the sequence's `ResetRobot()` at
    1.5 s and its `DisableRobot()` at 2.5 s (two `DisableRobot()` of two requests)."""
    rig = make_rig(core_factory, False)
    prepare(rig, False)
    extra: dict[str, Any] = {}
    try:
        _set_faults(rig, reset_ignored=True, disable_ignored=True)
        _slow_main_query(1.0)(rig, 0, extra)
        t0 = time.perf_counter_ns()
        result = rig.submit(CommandKind.DISABLE)  # at rest: G4 admits it
        assert result.accepted, result
        rig.hand(DRIFT)  # then the arm moves: the Stop's sequence is armed and escalates
        wait_until(lambda: not rig.snap().control.at_rest, 3.0, "the arm seen moving")
        assert rig.stop().accepted
        latch_ns = latched_after(rig, t0).t_ns
        rig.fake.faults.reply_delay_by_command = {}
        wait_window(latch_ns, 4.5)
        run = collect(rig, "137(f)(iii) one: Disable before the latch", False, t0, latch_ns)
    finally:
        rig.fake.faults.reset()
        rig.let_go()
    sent = [
        (r.name, round(run.s(r.time_ns), 3))
        for r in run.received
        if r.port == "dashboard" and r.time_ns >= t0 and r.name not in QUERIES
    ]
    assert [name for name, _ in sent] == ["disablerobot", "resetrobot", "disablerobot"], sent
    reply_s = run.s(extra["slow_reply_ns"])
    assert reply_s - ARRIVAL_TOL_S <= sent[0][1] <= reply_s + RUNG_TOL_S, (reply_s, sent)
    _at(run, run.arrivals("resetrobot")[0], OPERATOR_RESET_DUE_S, RUNG_TOL_S, FENCE_ALLOW_S)
    _at(run, run.arrivals("disablerobot")[1], OPERATOR_DISABLE_DUE_S, RUNG_TOL_S)


def test_zz_timelines() -> None:
    """Not a check: prints what every kept scenario measured (run with -s)."""
    for key, result in _RUNS.items():
        print(f"\n{key}: {result.timeline() if isinstance(result, Run) else repr(result)}")
