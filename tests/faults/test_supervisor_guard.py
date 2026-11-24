"""BOARD.md ruling 89 (A7): the Stop sequence is advanced first in each supervisor cycle, in its
own guarded step, so that an exception anywhere else in the cycle can never hold back its
escalation.

The test reaches inside the core (BOARD.md ruling 112(d)): no command, request or fault of the
fake robot makes the supervisor's cycle raise, so one step of the cycle that runs after the Stop
step (``_advance_operation_locked``, the pending operation) is replaced by one that raises, and
the Stop step (``_supervise_stop``) is wrapped by a spy that only records each call and then runs
it. Stop is then pressed during a jog on a fake arm that ignores the hold, the reset and the
disable (as in ``test_motion_stop.py``), and the escalation must keep its schedule (`motion.md`
12, rulings 74, 84 and 104(d)): ``ResetRobot()`` with the loop's fault, ``DisableRobot()`` 1.0 s
and the E-stop instruction 2.5 s after it, within ``RUNG_TOLERANCE_S``. Every exception is
logged, and the supervisor thread is alive and still cycling at the end.

Real time against the Stop schedule: the serial pass.
"""

from __future__ import annotations

import logging
import threading
import time

import pytest

from backend.core.snapshot import StopPhase
from tests.conftest import CoreFactory
from tests.motionrig import (
    QUERIES,
    RESET_AT_LATCH_S,
    RUNG_TOLERANCE_S,
    STOP_DISABLE_TIMEOUT_S,
    STOP_PLANNED_TIMEOUT_S,
    STOP_RESET_TIMEOUT_S,
    MotionRig,
    enabled_rig,
    ms,
)
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: the rungs within 0.1 s of their times

SLACK_MS = 2.0  # the reset is written by another thread than the one that publishes the event
LOGGER = "cr3.core.robot_core"


class InjectedFault(Exception):
    """The exception the replaced step raises."""


class Cycle:
    """The replaced operation step and the spy on the Stop step, with what each saw.

    ``calls`` holds "stop" and "step" in the order the supervisor made them.
    """

    def __init__(self, rig: MotionRig, every: int) -> None:
        self.core = rig.core
        self.every = every
        self.calls: list[str] = []
        self.step_calls = 0
        self.raised = 0
        self._real_stop = rig.core._supervise_stop
        self._real_step = rig.core._advance_operation_locked
        self._guard = threading.Lock()

    def supervise_stop(self) -> None:
        with self._guard:
            self.calls.append("stop")
        self._real_stop()

    def advance_operation_locked(self, now_ns: int) -> None:
        with self._guard:
            self.calls.append("step")
            self.step_calls += 1
            raise_now = self.step_calls % self.every == 0
            if raise_now:
                self.raised += 1
        if raise_now:
            raise InjectedFault(f"injected failure {self.step_calls}")
        self._real_step(now_ns)

    def snapshot(self) -> tuple[list[str], int, int]:
        with self._guard:
            return list(self.calls), self.step_calls, self.raised


def _supervisor_thread(robot_id: str) -> threading.Thread:
    found = [t for t in threading.enumerate() if t.name == f"cr3-sup-{robot_id}"]
    assert len(found) == 1, [t.name for t in threading.enumerate()]
    return found[0]


def _logged(caplog: pytest.LogCaptureFixture, robot_id: str) -> list[logging.LogRecord]:
    return [
        r
        for r in list(caplog.records)
        if r.name == LOGGER
        and r.levelno >= logging.ERROR
        and r.getMessage() == f"the supervisor of robot {robot_id} failed"
        and r.exc_info is not None
        and isinstance(r.exc_info[1], InjectedFault)
    ]


@pytest.mark.parametrize("every", [1, 2], ids=["raises-every-call", "raises-every-other-call"])
def test_an_exception_later_in_the_cycle_never_holds_back_the_stop_escalation(
    core_factory: CoreFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    every: int,
) -> None:
    """Ruling 89 (A7). Reaches inside the core (ruling 112(d)): no command or fault of the fake
    robot makes the supervisor's cycle raise, so a later step of it is replaced by one that
    raises."""
    caplog.set_level(logging.ERROR, logger=LOGGER)
    rig = enabled_rig(core_factory, robot_id="r0")
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True
    faults.reset_ignored = True
    faults.disable_ignored = True
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    cycle = Cycle(rig, every)
    monkeypatch.setattr(rig.core, "_supervise_stop", cycle.supervise_stop)
    monkeypatch.setattr(rig.core, "_advance_operation_locked", cycle.advance_operation_locked)
    wait_until(lambda: cycle.snapshot()[2] >= 3, 2.0, "precondition: the replaced step raising")
    t_stop = time.perf_counter_ns()
    stopped = rig.stop()
    assert stopped.accepted, stopped
    assert rig.snap().control.stop.latched
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id, 4.0)
    assert end.data["end_reason"] == "stop"
    record = rig.record(motion_id)
    assert record["fault"] in ("not_settled", "stop_overrun", "tracking_error"), record["fault"]
    # the reset rung: with the loop's fault (ruling 84), before the sequence's own 1.5 s
    escalated = rig.wait_stop_event("escalated", t_stop, "reset_robot", 3.0)
    fault_ns = escalated.t_ns
    assert ms(fault_ns - t_stop) < (STOP_PLANNED_TIMEOUT_S - RUNG_TOLERANCE_S) * 1000
    reset = rig.wait_dashboard("resetrobot", t_stop, 2.0)
    reset_delay_ms = ms(reset.time_ns - fault_ns)
    assert -SLACK_MS <= reset_delay_ms <= RESET_AT_LATCH_S * 1000, (
        f"ResetRobot() {reset_delay_ms:.1f} ms after the fault (ruling 84: at once)"
    )
    # the disable rung, 1.0 s after the fault
    disable = rig.wait_dashboard("disablerobot", t_stop, 3.0)
    disable_s = ms(disable.time_ns - fault_ns) / 1000
    assert abs(disable_s - STOP_RESET_TIMEOUT_S) <= RUNG_TOLERANCE_S, (
        f"DisableRobot() {disable_s:.3f} s after the fault (expected {STOP_RESET_TIMEOUT_S} s)"
    )
    assert rig.stop_event("escalated", t_stop, "disable_robot") is not None
    # the E-stop instruction, 2.5 s after the fault
    expected_s = STOP_RESET_TIMEOUT_S + STOP_DISABLE_TIMEOUT_S
    estop = rig.wait_stop_event("escalated", t_stop, "estop_required", 6.0)
    estop_s = ms(estop.t_ns - fault_ns) / 1000
    assert abs(estop_s - expected_s) <= RUNG_TOLERANCE_S, (
        f"the E-stop instruction {estop_s:.3f} s after the fault (expected {expected_s} s)"
    )
    assert rig.snap().control.stop.phase is StopPhase.ESTOP_REQUIRED
    assert any(abs(s) > 0 for s in rig.fake.snapshot().joint_speeds_deg_s), (
        "precondition: the arm still moved when the E-stop instruction came"
    )
    calls, steps, raised = cycle.snapshot()
    rig.fake.press_estop()  # the physical E-stop is the safety device
    at_rest = rig.wait_stop_event("at_rest", t_stop, timeout_s=4.0)
    commands = {r.name for r in rig.dashboard_received(t_stop) if r.time_ns <= at_rest.t_ns}
    assert commands - QUERIES == {"resetrobot", "disablerobot"}, commands
    # the replaced step really raised all along, and every cycle ran the Stop step first
    assert raised >= (steps // every) - 1, (steps, raised)
    assert raised > 100 // every, (steps, raised)
    out_of_order = [
        i for i, name in enumerate(calls) if i > 0 and name == "step" and calls[i - 1] != "stop"
    ]
    assert not out_of_order, (
        f"{len(out_of_order)} cycles ran the later step without running the Stop step first"
    )
    # every exception was logged with its traceback, none swallowed silently
    wait_until(lambda: len(_logged(caplog, "r0")) >= raised, 2.0, "every exception logged")
    # the supervisor thread is alive and still cycling
    assert _supervisor_thread("r0").is_alive()
    seen = cycle.snapshot()[1]
    wait_until(lambda: cycle.snapshot()[1] >= seen + 5, 2.0, "the supervisor still cycling")
    assert _supervisor_thread("r0").is_alive()
