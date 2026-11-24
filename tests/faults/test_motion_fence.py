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
- Rulings 86, 114(a) and 127: a fault latch's reset held back while both connections are busy
  with slow exchanges holds Clear Stop (`stop_in_progress`) until it has been written, and is
  never written into the stream that follows; a reset written on the reserved connection whose
  reply never came is never written again, and the disable rung's `DisableRobot()` goes on time
  on the main connection.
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
from backend.sim.records import ReceivedCommand
from tests.conftest import CoreFactory
from tests.motionrig import (
    FAULT_DISABLE_AFTER_S,
    RUNG_TOLERANCE_S,
    SLACK_S,
    TICK_S,
    MotionRig,
    clear_stop_until_accepted,
    enabled_rig,
    ms,
    reject_one,
    reserved_stop_rig,
)
from tests.stopcarryutil import hold_both
from tests.support import wait_until

RUNS = 50
# The fake robot stamps an arrival when its connection thread has read it; the reset and the
# ServoJ are read by two threads of one Python process, and a thread that is ready can wait up to
# one interpreter switch interval (5 ms) for its turn. So the gap read here can be short of the
# written gap by up to that much (27.08 ms was seen once, with no stall of the process). The
# written gap itself, at least one tick after the stamp, is checked exactly in
# `tests/unit/core/test_motion_sink.py`; what this file adds is the order of arrival.
ARRIVAL_TOL_S = 0.005
FENCE_BOUND_S = TICK_S + SLACK_S  # ruling 83: the wait is at most one tick period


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
        reject_one(rig)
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


@pytest.mark.serial  # a: the reset at least one tick (0.03 s) after the last ServoJ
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


SLOW_S = 1.8  # below the 2.0 s reply timeout, so both connections stay up


@pytest.mark.serial  # a: the reset within 0.05 s of the exchange's end
def test_a_reset_held_behind_a_slow_exchange_holds_clear_stop_until_it_is_written(
    core_factory: CoreFactory,
) -> None:
    """Rulings 86, 114(a) and 127: the fault latch's reset is held back while both connections
    are busy with slow exchanges (the reserved connection's poll and the main connection's
    `GetErrorID()`; one of them alone no longer holds a Stop command, ruling 127) and the arm
    comes to rest. Clear Stop is refused `stop_in_progress` all that time (the reset is owed);
    when the first exchange ends the reset is written; then Clear Stop is accepted and a new jog
    runs, and no `ResetRobot()` arrives during that new stream."""
    rig, conn = reserved_stop_rig(core_factory)
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    # both replies come SLOW_S after their commands arrived; the reset waits for the first
    replied_ns = hold_both(rig, conn, SLOW_S).first_free_ns
    reject_one(rig)  # a fault latch: ResetRobot() queued at once
    try:
        rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    rig.fake.faults.servoj_error_after = None
    latched = _latch_after(rig, t0)
    assert latched.data["phase"] == "reset_robot"
    # the arm stops on its own and the sequence comes to rest, with the reset still held back
    wait_until(
        lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
    )
    tries = clear_stop_until_accepted(rig, SLOW_S + 2.0)
    assert tries.codes() <= {"stop_in_progress"}, tries.refused
    before_reset = [t for t, _ in tries.refused if not rig.dashboard_named("resetrobot", t0, t)]
    assert len(before_reset) >= 10, "precondition: Clear Stop was tried at rest before the reset"
    accepted_ns = tries.accepted_ns
    resets = rig.dashboard_named("resetrobot", t0)
    assert len(resets) == 1, [ms(r.time_ns - t0) for r in resets]
    assert resets[0].time_ns < accepted_ns, (
        f"Clear Stop accepted {ms(resets[0].time_ns - accepted_ns):.1f} ms before the reset "
        "reached the robot (ruling 114(a))"
    )
    assert resets[0].time_ns >= replied_ns - int(0.05e9), "precondition: the reset was held back"
    wait_until(lambda: not rig.snap().control.stop.latched, 2.0, "latch cleared")
    rig.wait_no_operation()
    t_new = time.perf_counter_ns()
    second, result = rig.jog(1, -1)
    assert result.accepted, result
    rig.wait_servoj(3, t_new)
    time.sleep(0.4)
    assert rig.snap().control.motion is not None, "precondition: the new jog still runs"
    rig.release(second, "pointerup")
    rig.stop_heartbeats()
    end = rig.wait_motion_end(second)
    rig.fake.faults.reply_delay_by_command = {}
    assert end.data["end_reason"] == "released", end.data
    assert rig.record(second)["fault"] is None
    time.sleep(0.3)
    late = rig.dashboard_named("resetrobot", t_new)
    assert not late, (
        f"ResetRobot() was written {[ms(r.time_ns - t_new) for r in late]} ms after the new jog "
        "started"
    )
    assert not rig.snap().control.stop.latched


@pytest.mark.serial  # a: DisableRobot() within 0.1 s of its time
def test_a_reset_unanswered_on_the_reserved_connection_is_not_written_again(
    core_factory: CoreFactory,
) -> None:
    """Ruling 127 (it replaces ruling 86's second write): a fault latch's reset written on the
    reserved connection and never answered is done when its reply timeout runs out and is never
    written again, on either connection, although the arm keeps moving and a second write would
    now be answered and carried out; the disable rung's `DisableRobot()` arrives on time (1.0 s
    after the latch) on the main connection, and stops the arm."""
    rig, conn = reserved_stop_rig(core_factory)
    faults = rig.fake.faults
    faults.follower_ignores_stop_hold = True  # the arm keeps moving: the sequence still wants it
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    faults.silent_commands = frozenset({"resetrobot"})  # read, never answered, not carried out
    reject_one(rig)
    try:
        rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    faults.servoj_error_after = None
    latched = _latch_after(rig, t0)
    first = rig.wait_dashboard("resetrobot", t0, 2.0)
    assert first.connection_id == conn, "precondition: the reset went on the reserved connection"
    faults.silent_commands = frozenset()  # a second write would be answered and carried out
    disable = rig.wait_dashboard("disablerobot", t0, 3.0)
    disable_s = ms(disable.time_ns - latched.t_ns) / 1000.0
    assert abs(disable_s - FAULT_DISABLE_AFTER_S) <= RUNG_TOLERANCE_S, (
        f"DisableRobot() arrived {disable_s:.3f} s after the latch, due at {FAULT_DISABLE_AFTER_S}"
    )
    assert disable.connection_id != conn, "the disable waited for the reserved connection"
    # the reply timeout (2.0 s) ends the reserved connection; nothing is written again
    time.sleep(max(0.0, (first.time_ns + int(3.5e9) - time.perf_counter_ns()) / 1e9))
    faults.follower_ignores_stop_hold = False
    rig.wait_fake_at_rest(4.0)
    resets = rig.dashboard_named("resetrobot", t0)
    assert len(resets) == 1, [(r.connection_id, ms(r.time_ns - first.time_ns)) for r in resets]
    assert len(rig.dashboard_named("disablerobot", t0)) == 1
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
