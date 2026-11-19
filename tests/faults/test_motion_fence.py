"""The order of `ResetRobot()` and `ServoJ`, through the real core against the fake robot
(BOARD.md rulings 77, 83, 86 and 88, from the fake robot's own record of what arrived and when).

- Ruling 83 (the fence), over 50 runs of the faults that used to race (a `ServoJ` rejected by
  the controller, found after the send; a stopped queue, which the core ends from the next
  packet while the loop may be sending): after each fault latch no `ServoJ` arrives after the
  `ResetRobot()`; the reset arrives no earlier than one tick period after the last `ServoJ` and
  at most one tick period (plus scheduling slack) after the later of that `ServoJ` and the
  latch; after Clear Stop the next jog streams again (the fence is lifted by the next admitted
  stream only); `motion_port.fenced_sends` accounts for every send the loop made that never
  reached the connection.
- Ruling 86: a reset queued behind a slow exchange on the reserved Stop connection is not
  written once Clear Stop has cleared its latch, also while a new stream runs; a reset written on
  the reserved connection whose reply never came is written at most once more.
- Ruling 88: when the core ends a stream for a lost link and the loop sees the session reset
  too, the record's fault is the core's cause, never `session` (run many times: the race is the
  point).

Real time throughout: the serial pass.
"""

from __future__ import annotations

import random
import time

import pytest

from backend.core.events import Event
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory
from tests.motionrig import (
    SLACK_S,
    TICK_S,
    MotionRig,
    enabled_rig,
    ms,
)
from tests.support import wait_until

pytestmark = pytest.mark.serial

RUNS = 50
# The fake robot stamps an arrival when its connection thread has read it; the reset and the
# ServoJ are read by two threads of one Python process, and a thread that is ready can wait up to
# one interpreter switch interval (5 ms) for its turn. So the gap read here can be short of the
# written gap by up to that much (27.08 ms was seen once, with no stall of the process). The
# written gap itself, at least one tick after the stamp, is checked exactly in
# `tests/unit/core/test_motion_sink.py`; what this file adds is the order of arrival.
ARRIVAL_TOL_S = 0.005
FENCE_BOUND_S = TICK_S + SLACK_S  # ruling 83: the wait is at most one tick period


def _reject_one(rig: MotionRig) -> None:
    """The controller answers the next ServoJ with an error, and only that one: no error reply
    is left over to be read by the next stream (replies are not paired with requests,
    motion.md 3)."""
    rig.fake.faults.servoj_error_count = 1
    rig.fake.faults.servoj_error_after = 1


def _health(rig: MotionRig) -> dict:
    health = rig.core.diagnostics_view().motion_health
    assert health is not None
    return dict(health)


def _latch_after(rig: MotionRig, t0: int) -> Event:
    wait_until(lambda: rig.stop_event("latched", t0) is not None, 3.0, "the fault latch")
    latched = rig.stop_event("latched", t0)
    assert latched is not None
    return latched


def _one_run(rig: MotionRig, n: int, rng: random.Random) -> dict[str, float]:
    """One jog, one fault, the checks of ruling 83, Clear Stop. Returns the run's figures."""
    kind = ("servoj_rejected", "queue_stopped")[n % 2]
    direction = 1 if (n // 2) % 2 == 0 else -1
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, direction)
    assert result.accepted, (n, result)
    rig.wait_servoj(3, t0)  # ruling 83: the fence was lifted by this stream's admission
    time.sleep(rng.uniform(0.0, TICK_S))  # a different phase against the tick on every run
    if kind == "servoj_rejected":
        _reject_one(rig)
    else:
        rig.fake.set_queue(running=False, paused=False)
    try:
        rig.wait_motion_end(motion_id, 4.0)
    finally:
        rig.stop_heartbeats()
    rig.fake.faults.servoj_error_after = None
    record = rig.record(motion_id)
    assert record["fault"] == kind.replace("queue_stopped", "gate_failed"), (n, record["fault"])
    latched = _latch_after(rig, t0)
    assert latched.data["phase"] == "reset_robot", latched.data
    reset = rig.wait_dashboard("resetrobot", t0, 2.0)
    rig.wait_stop_event("at_rest", latched.t_ns, timeout_s=4.0)
    rig.wait_fake_at_rest(3.0, still_s=0.1)
    # -- ruling 83 on the fake robot's record ----------------------------------------------
    sent = rig.servojs(t0)
    late = [r for r in sent if r.time_ns > reset.time_ns]
    assert not late, (
        f"run {n} ({kind}): {len(late)} ServoJ after ResetRobot(), the first "
        f"{ms(late[0].time_ns - reset.time_ns):.2f} ms after it"
    )
    last: ReceivedCommand = sent[-1]
    gap_s = (reset.time_ns - last.time_ns) / 1e9
    assert gap_s >= TICK_S - ARRIVAL_TOL_S, (
        f"run {n} ({kind}): ResetRobot() {gap_s * 1000:.2f} ms after the last ServoJ "
        f"(ruling 77: no earlier than one tick period)"
    )
    later_ns = max(latched.t_ns, last.time_ns + int(TICK_S * 1e9))
    wait_s = (reset.time_ns - later_ns) / 1e9
    assert wait_s <= SLACK_S, (
        f"run {n} ({kind}): ResetRobot() {wait_s * 1000:.2f} ms after the later of the latch and "
        "one tick period after the last ServoJ (ruling 83: the wait is at most one tick period)"
    )
    assert len(rig.dashboard_named("resetrobot", t0)) == 1
    # -- recover: Clear Stop (and Continue for the stopped queue) -----------------------------
    if kind == "queue_stopped":
        rig.fake.set_queue(running=True, paused=False)
    rig.recover()
    return {"gap_ms": gap_s * 1000, "latch_to_reset_ms": ms(reset.time_ns - latched.t_ns)}


def test_the_reset_is_fenced_after_the_last_servoj_over_many_runs(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    rng = random.Random(83)
    figures = [_one_run(rig, n, rng) for n in range(RUNS)]
    gaps = [f["gap_ms"] for f in figures]
    assert min(gaps) >= (TICK_S - ARRIVAL_TOL_S) * 1000, min(gaps)
    # the fence is lifted by the next stream: the last jog moves the arm and ends cleanly
    rig.jog_works()
    # motion_port.fenced_sends: every send the loop made either reached the connection or was
    # refused by the fence, and every one that reached it arrived at the fake robot
    health = _health(rig)
    port = health["motion_port"]
    fenced = port["fenced_sends"]
    assert isinstance(fenced, int), port
    assert fenced >= 0
    assert health["loop"]["sends"] == port["sends_total"] + fenced, (health["loop"], port)
    assert rig.fake.snapshot().servoj_total == port["sends_total"]


# -- ruling 86 --------------------------------------------------------------------------------


SLOW_S = 1.8  # below the 2.0 s reply timeout, so the reserved connection stays up


def _reserved_rig(core_factory: CoreFactory) -> tuple[MotionRig, int]:
    """An enabled rig with the reserved Stop connection up; returns it and that connection's
    id on the fake robot (the one that is polled with RobotMode(), not GetErrorID())."""
    rig = enabled_rig(core_factory, robot_extra={"reserve_stop_connection": True})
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
    conn = reserved()
    assert conn is not None
    return rig, conn


def test_a_reset_held_behind_a_slow_exchange_is_not_written_after_clear_stop(
    core_factory: CoreFactory,
) -> None:
    rig, conn = _reserved_rig(core_factory)
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    rig.fake.faults.reply_delay_by_command = {"robotmode": SLOW_S}
    t_slow = time.perf_counter_ns()
    # the next poll on the reserved connection: its reply comes SLOW_S after it arrived
    wait_until(
        lambda: any(r.connection_id == conn for r in rig.dashboard_named("robotmode", t_slow)),
        2.0,
        "a slow poll in flight on the reserved connection",
    )
    in_flight = next(r for r in rig.dashboard_named("robotmode", t_slow) if r.connection_id == conn)
    replied_ns = in_flight.time_ns + int(SLOW_S * 1e9)
    _reject_one(rig)  # a fault latch: ResetRobot() queued at once
    try:
        rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    rig.fake.faults.servoj_error_after = None
    latched = _latch_after(rig, t0)
    assert latched.data["phase"] == "reset_robot"
    # the arm stops on its own; the sequence comes to rest; Clear Stop; a new jog
    wait_until(
        lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
    )
    result_clear = rig.submit(CommandKind.CLEAR_STOP)
    assert result_clear.accepted, result_clear
    wait_until(lambda: not rig.snap().control.stop.latched, 2.0, "latch cleared")
    rig.wait_no_operation()
    t_new = time.perf_counter_ns()
    second, result = rig.jog(1, -1)
    assert result.accepted, result
    rig.wait_servoj(3, t_new)
    assert time.perf_counter_ns() < replied_ns - int(0.2e9), (
        "precondition: Clear Stop and the new jog came before the slow reply "
        f"({ms(replied_ns - time.perf_counter_ns()):.0f} ms left)"
    )
    assert not rig.dashboard_named("resetrobot", t0), "precondition: the reset was held back"
    # the slow exchange ends while the new stream runs; the held reset must not be written
    wait_until(lambda: time.perf_counter_ns() > replied_ns + int(0.4e9), 3.0, "past the reply")
    assert rig.snap().control.motion is not None, "precondition: the new jog still runs"
    rig.release(second, "pointerup")
    rig.stop_heartbeats()
    end = rig.wait_motion_end(second)
    rig.fake.faults.reply_delay_by_command = {}
    assert end.data["end_reason"] == "released", end.data
    assert rig.record(second)["fault"] is None
    time.sleep(0.3)
    resets = rig.dashboard_named("resetrobot", t0)
    assert not resets, (
        f"ResetRobot() was written {[ms(r.time_ns - t_new) for r in resets]} ms after the new "
        "jog started (ruling 86: its latch was cleared)"
    )
    assert not rig.snap().control.stop.latched


def test_a_reset_unanswered_on_the_reserved_connection_is_written_at_most_once_more(
    core_factory: CoreFactory,
) -> None:
    rig, conn = _reserved_rig(core_factory)
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True  # the arm keeps moving: the sequence still wants it
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    faults.silent_commands = frozenset({"resetrobot"})  # read, never answered, not carried out
    _reject_one(rig)
    try:
        rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    faults.servoj_error_after = None
    first = rig.wait_dashboard("resetrobot", t0, 2.0)
    assert first.connection_id == conn, "precondition: the reset went on the reserved connection"
    faults.silent_commands = frozenset()  # a second write would be answered and carried out
    # the reply timeout (2.0 s) ends the reserved connection; the reset may go once more
    time.sleep(3.5)
    faults.follower_ignores_stop_hold = False
    resets = rig.dashboard_named("resetrobot", t0)
    assert 1 <= len(resets) <= 2, [(r.connection_id, ms(r.time_ns - first.time_ns)) for r in resets]
    if len(resets) == 2:
        assert resets[1].connection_id != conn, "written twice on the reserved connection"
    rig.wait_fake_at_rest(4.0)
    time.sleep(0.5)
    assert len(rig.dashboard_named("resetrobot", t0)) == len(resets), "written a third time"
    assert not rig.servojs(first.time_ns), "a ServoJ after the reset"


# -- ruling 88 --------------------------------------------------------------------------------

LINK_RUNS = 12
CORE_CAUSE = {"dashboard": "dashboard_down", "feedback": "stale_feedback"}


def test_a_lost_link_names_the_cores_cause_never_session_over_many_runs(
    core_factory: CoreFactory,
) -> None:
    rig = enabled_rig(core_factory)
    rng = random.Random(88)
    seen: list[str] = []
    for n in range(LINK_RUNS):
        port = ("dashboard", "feedback")[n % 2]
        t0 = time.perf_counter_ns()
        motion_id, result = rig.jog(1, 1 if (n // 2) % 2 == 0 else -1)
        assert result.accepted, (n, result)
        rig.wait_servoj(3, t0)
        time.sleep(rng.uniform(0.0, TICK_S))
        rig.fake.drop_connections(port)  # type: ignore[arg-type]
        try:
            rig.wait_motion_end(motion_id, 4.0)
        finally:
            rig.stop_heartbeats()
        record = rig.record(motion_id)
        assert record["fault"] != "session", (n, port, record["fault"])
        assert record["fault"] == CORE_CAUSE[port], (n, port, record["fault"])
        stop = rig.snap().control.stop
        assert stop.latched
        assert stop.cause == CORE_CAUSE[port], (n, port, stop)
        seen.append(record["fault"])
        rig.wait_core_at_rest(8.0)
        rig.recover()
    assert set(seen) == set(CORE_CAUSE.values())
