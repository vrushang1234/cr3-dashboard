"""The motion thread watched from outside (BOARD.md ruling 114(e)), with ruling 114(d) through
the real core.

Ruling 114(e): the loop finds its own lateness only when it runs again. If the loop has an
active stream and nothing was written to the motion connection for longer than the loop's own
limit for a gap between sends (`MAX_SEND_GAP_S`, 150 ms) plus two supervisor cycles (40 ms), the
supervisor latches Stop as a fault with cause `loop_stalled` (the fence, then `ResetRobot()`) and
ends the motion in the core as the reconciliation of ruling 89 does; the loop's own report, when
it runs again, is the late record of that motion. As built it measures from the sink's stamp of
the last `ServoJ`, or from the admission for a stream that has not sent yet, and does not fire
while the sink is fenced (a Stop is already in hand).

How the hang is made: the motion loop's reference to its sink is replaced by a stand-in
(`tests/sinkrig.py`, `StallingSink`) that passes every call on to the core's real sink and, once
armed, stops the motion thread inside its tick right before the send, after the tick has read
its mailbox and computed its target: the moment ruling 83 is about. A hang inside the socket
write was not used: the real write is non-blocking and made under the sink's lock, so a hang
there would also hold the fence and is not a failure the product can have. Every test here
reaches inside the core for that reason (ruling 112(d), extended to this watch by ruling
114(e)): a motion thread that hangs with its stream active cannot be produced through the core's
commands, the API or the fake robot. The stalled thread is always let go in a `finally`.

A process-wide stall (the whole server frozen, as `suspend_server` does) cannot be made inside
the test process, which would freeze the test too. Instead the motion thread and the
supervisor's cycle are held together and let go with the supervisor first, the worst order for
a false alarm.

Real time against the watch's limit: the serial pass.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from backend.control.loop import MAX_SEND_GAP_S
from backend.core.drivers import Command
from backend.core.robot_core import SUPERVISOR_PERIOD_S, _StampedSink
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.motionrig import (
    SLACK_S,
    TICK_S,
    MotionRig,
    clear_stop_until_accepted,
    enabled_rig,
    ms,
)
from tests.sinkrig import Gate, StallingSink
from tests.support import wait_until

pytestmark = pytest.mark.serial  # a: the watch fires within its limit plus a cycle, not before

WATCH_S = MAX_SEND_GAP_S + 2 * SUPERVISOR_PERIOD_S  # ruling 114(e): 0.19 s
# The supervisor looks every 20 ms, so it sees the limit passed up to one cycle late; then this
# machine's scheduling.
WATCH_TOL_S = SUPERVISOR_PERIOD_S + SLACK_S
ARRIVAL_TOL_NS = 5_000_000  # two threads of the fake robot stamp arrivals (test_motion_fence.py)


@dataclass
class Watched:
    rig: MotionRig
    sink: _StampedSink  # the core's real sink
    stall: StallingSink


@pytest.fixture
def watched(core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch) -> Iterator[Watched]:
    """An enabled rig whose motion loop sends through a `StallingSink`; any stall is let go at
    the end, also when the test failed."""
    rig = enabled_rig(core_factory)
    loop = rig.core._loop
    sink = rig.core._servo_sink
    assert loop is not None
    assert sink is not None
    stall = StallingSink(loop._sink)
    monkeypatch.setattr(loop, "_sink", stall)
    try:
        yield Watched(rig, sink, stall)
    finally:
        stall.release.set()
        rig.stop_heartbeats()


def _stall_now(w: Watched) -> int:
    """Stall the motion thread at its next send; returns the stamp of the last `ServoJ` the core
    wrote before the stall."""
    w.stall.arm()
    assert w.stall.stalled.wait(1.0), "precondition: the motion thread reached its next send"
    last_ns = w.sink.last_send_ns
    assert last_ns is not None
    return last_ns


def _loop_stalled_latches(rig: MotionRig, after_ns: int) -> list[Any]:
    return [
        e
        for e in rig.stop_events(after_ns)
        if e.data.get("what") in ("latched", "escalated")
        and "loop_stalled" in (e.data.get("cause"), e.data.get("fault"))
    ]


def _ended(rig: MotionRig, motion_id: str) -> list[Any]:
    return [
        e
        for e in rig.events_of("motion")
        if e.data.get("motion_id") == motion_id and e.data.get("what") == "ended"
    ]


def test_a_hung_motion_thread_is_latched_loop_stalled_and_its_late_tick_writes_nothing(
    watched: Watched,
) -> None:
    """Ruling 114(e), and 114(d) through the real core: the motion thread hangs mid-tick with
    its jog streaming. Within the limit plus one supervisor cycle (and not before the limit),
    Stop is latched as a fault `loop_stalled`, the fence is up, `ResetRobot()` reaches the fake
    robot after the last `ServoJ` and nothing after it, and the motion is ended in the core with
    fault `loop_stalled`. The tick stays hung through the sequence at rest, Clear Stop and the
    admission of a new jog; when it is let go its `ServoJ` is never written, its late record is
    superseded, and the new jog streams and ends normally."""
    rig, sink, stall = watched.rig, watched.sink, watched.stall
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    second: str | None = None
    try:
        last_ns = _stall_now(watched)
        latched = rig.wait_stop_event("latched", t0, timeout_s=1.0)
        assert (latched.data["cause"], latched.data["phase"]) == ("loop_stalled", "reset_robot")
        gap_s = (latched.t_ns - last_ns) / 1e9
        assert WATCH_S <= gap_s <= WATCH_S + WATCH_TOL_S, (
            f"loop_stalled latched {gap_s * 1000:.1f} ms after the last ServoJ (ruling 114(e): "
            f"after {WATCH_S * 1000:.0f} ms, within {WATCH_TOL_S * 1000:.0f} ms of it)"
        )
        # the fence is set by the thread that writes the reset, just after the latch
        wait_until(lambda: sink.fenced, 0.2, "the fence after the watch latched")
        end = rig.wait_motion_end(motion_id, 1.0)
        assert end.data["end_reason"] == "fault", end.data
        record = rig.record(motion_id)
        assert (record["fault"], record["recorded_by"]) == ("loop_stalled", "core"), record
        assert rig.snap().control.motion is None
        reset = rig.wait_dashboard("resetrobot", t0, 1.0)
        servojs = rig.servojs(t0)
        assert servojs, "precondition: the jog streamed"
        assert reset.time_ns >= servojs[-1].time_ns + round(TICK_S * 1e9) - ARRIVAL_TOL_NS
        # the tick is still hung: the sequence comes to rest, Clear Stop, a new jog is admitted
        wait_until(
            lambda: rig.snap().control.stop.phase is StopPhase.AT_REST, 3.0, "the sequence at rest"
        )
        clear_stop_until_accepted(rig, 2.0)
        rig.wait_no_operation(3.0)
        rig.wait_state(RobotState.ENABLED_IDLE, 4.0)
        rig.wait_core_at_rest(4.0)
        assert not stall.release.is_set(), "precondition: the old tick is still hung"
        fenced_before = sink.fenced_sends
        second, result = rig.jog(1, -1)
        assert result.accepted, result
    finally:
        stall.release.set()
    released_ns = time.perf_counter_ns()
    rig.wait_servoj(3, released_ns)  # the new jog streams
    assert stall.command is not None
    written = [r for r in rig.servojs(t0) if r.text.strip() == stall.command.strip()]
    assert not written, (
        f"the hung tick's ServoJ was written {ms(written[0].time_ns - released_ns):.1f} ms after "
        "it was let go, into the new admission (rulings 83 and 114(d))"
    )
    assert sink.fenced_sends >= fenced_before + 1, "the hung tick's send was not counted"
    early = [r for r in rig.servojs(reset.time_ns) if r.time_ns < released_ns]
    assert not early, f"{len(early)} ServoJ after the reset while the loop was hung"
    # the loop's own report of the first jog is its late record

    def rows() -> list[Any]:
        found = rig.core.diagnostics_view().motion_records
        return [r for r in found if r.get("motion_id") == motion_id]

    wait_until(lambda: len(rows()) == 2, 2.0, "the loop's late record")
    assert rows()[1].get("superseded_by_core") is True, rows()[1]
    assert len(_ended(rig, motion_id)) == 1
    assert second is not None
    time.sleep(0.2)
    rig.release(second)
    rig.stop_heartbeats()
    end2 = rig.wait_motion_end(second)
    assert end2.data["end_reason"] == "released", end2.data
    assert rig.record(second)["fault"] is None
    assert len(_loop_stalled_latches(rig, t0)) == 1


def test_a_healthy_jog_of_10_s_and_its_holding_phase_never_fire_the_watch(
    watched: Watched,
) -> None:
    """Ruling 114(e): a jog of 10 s on a follower twice as slow (so that its holding phase after
    the release is long) never fires the watch: it ends `released` with no fault and Stop is
    never latched."""
    rig = watched.rig
    rig.fake.faults.follower_tau_factor = 2.0
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    deadline = time.perf_counter() + 10.0
    while time.perf_counter() < deadline:
        assert not rig.snap().control.stop.latched, rig.stop_events(t0)[:1]
        time.sleep(0.05)
    rig.release(motion_id)
    rig.stop_heartbeats()
    end = rig.wait_motion_end(motion_id, 3.0)
    assert end.data["end_reason"] == "released", end.data
    record = rig.record(motion_id)
    assert record["fault"] is None, record
    holding_s = (record["ended_ns"] - record["stop_begin_ns"]) / 1e9
    assert holding_s >= 0.3, f"precondition: a long stop and hold ({holding_s:.2f} s)"
    assert not rig.stop_events(t0), [e.data for e in rig.stop_events(t0)]


def test_the_watch_does_not_fire_while_the_sink_is_fenced(watched: Watched) -> None:
    """Ruling 114(e) as built: while the sink is fenced a Stop is already in hand and the watch
    stays quiet. The motion thread hangs mid-jog; at once the server's own fault latch
    (`halt_failed`, a `stop` of origin `server`) aborts the stream, which the hung loop has not
    taken yet, and its reset sets the fence before the watch's limit; the core still shows the
    motion (a fault latch, unlike a session reset, leaves its end to the loop). For half a
    second after the last send (well past the limit) no `loop_stalled` is latched and the core
    does not end the motion itself; once the thread is let go the motion ends with the fault of
    that latch."""
    rig, sink, stall = watched.rig, watched.sink, watched.stall
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    try:
        last_ns = _stall_now(watched)
        params = {"reason": "test", "cause": "halt_failed"}
        command = Command(rig.robot_id, CommandKind.STOP, params, "server", None)
        assert rig.core.submit(command).accepted
        latched = rig.wait_stop_event("latched", t0, timeout_s=1.0)
        assert latched.data["cause"] == "halt_failed", latched.data
        wait_until(lambda: sink.fenced, 1.0, "the fence")
        fenced_s = (time.perf_counter_ns() - last_ns) / 1e9
        assert fenced_s < WATCH_S - 0.02, f"precondition: fenced before the limit ({fenced_s:.3f})"
        assert rig.snap().control.motion is not None, "precondition: the core shows the motion"
        time.sleep(max(0.0, (last_ns + 0.5e9 - time.perf_counter_ns()) / 1e9))
        assert not _loop_stalled_latches(rig, t0), [e.data for e in rig.stop_events(t0)]
        assert not _ended(rig, motion_id), "the core ended the motion while the sink was fenced"
    finally:
        stall.release.set()
    end = rig.wait_motion_end(motion_id, 2.0)
    assert rig.record(motion_id)["fault"] == "halt_failed", (end.data, rig.record(motion_id))


@pytest.mark.parametrize("hold", ["short", "past_the_limit"])
def test_before_the_first_send_the_watch_measures_from_the_admission(
    watched: Watched, hold: str
) -> None:
    """Ruling 114(e) as built: a stream that has not sent yet is measured from its admission,
    not from the previous jog's last `ServoJ` (here more than half a second older). The first
    send of a new jog hangs: for 100 ms the watch stays quiet and the jog then runs and ends
    normally; held longer, `loop_stalled` is latched no earlier than the limit after the
    admission and within one supervisor cycle of it."""
    rig, stall = watched.rig, watched.stall
    rig.jog_works(joint=1, hold_s=0.1)
    time.sleep(0.6)
    stall.arm()
    t_before = time.perf_counter_ns()
    motion_id, result = rig.jog(1, -1)
    t_after = time.perf_counter_ns()
    assert result.accepted, result
    try:
        assert stall.stalled.wait(1.0), "precondition: the first send of the jog hung"
        if hold == "short":
            time.sleep(max(0.0, (t_after + 0.1e9 - time.perf_counter_ns()) / 1e9))
            assert not rig.stop_events(t_before), [e.data for e in rig.stop_events(t_before)]
            stall.release.set()
            rig.wait_servoj(3, t_after)
            time.sleep(0.2)
            rig.release(motion_id)
            rig.stop_heartbeats()
            end = rig.wait_motion_end(motion_id)
            assert end.data["end_reason"] == "released", end.data
            assert rig.record(motion_id)["fault"] is None
            assert not rig.stop_events(t_before)
            return
        latched = rig.wait_stop_event("latched", t_before, timeout_s=1.0)
        assert latched.data["cause"] == "loop_stalled", latched.data
        assert latched.t_ns - t_before >= WATCH_S * 1e9, (
            f"loop_stalled {ms(latched.t_ns - t_before):.1f} ms after the admission (ruling "
            f"114(e): not before {WATCH_S * 1000:.0f} ms)"
        )
        assert latched.t_ns - t_after <= (WATCH_S + WATCH_TOL_S) * 1e9, ms(latched.t_ns - t_after)
        assert rig.record(motion_id)["fault"] == "loop_stalled"
    finally:
        stall.release.set()
        rig.stop_heartbeats()


@pytest.mark.parametrize("held_s", [0.08, 0.4])
def test_the_motion_thread_and_the_supervisor_held_together_give_no_false_alarm(
    watched: Watched, monkeypatch: pytest.MonkeyPatch, held_s: float
) -> None:
    """In place of a process-wide stall (see the module docstring): the motion thread and the
    supervisor's cycle are held together for `held_s`, then the supervisor is let go first.
    Held for less than the loop's own limit, nothing fires and the jog ends normally. Held
    longer, the outcome is one fault latch `loop_stalled` and one end of the motion, whichever
    of the loop and the watch reports it first; never a second latch or an `internal` fault."""
    rig, stall = watched.rig, watched.stall
    gate = Gate(rig.core._supervise_stop)
    monkeypatch.setattr(rig.core, "_supervise_stop", gate)
    t0 = time.perf_counter_ns()
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    time.sleep(0.2)
    try:
        gate.arm()
        assert gate.entered.wait(1.0), "precondition: the supervisor held"
        stall.arm()
        assert stall.stalled.wait(1.0), "precondition: the motion thread held"
        assert stall.stalled_ns is not None
        time.sleep(max(0.0, (stall.stalled_ns + held_s * 1e9 - time.perf_counter_ns()) / 1e9))
        gate.release.set()
        time.sleep(0.005)
    finally:
        gate.release.set()
        stall.release.set()
    time.sleep(0.3)
    if held_s < MAX_SEND_GAP_S - TICK_S:
        assert not rig.stop_events(t0), [e.data for e in rig.stop_events(t0)]
        rig.release(motion_id)
        rig.stop_heartbeats()
        end = rig.wait_motion_end(motion_id)
        assert end.data["end_reason"] == "released", end.data
        assert rig.record(motion_id)["fault"] is None
        return
    rig.stop_heartbeats()
    rig.wait_motion_end(motion_id, 2.0)
    latched = [e for e in rig.stop_events(t0) if e.data.get("what") == "latched"]
    assert len(latched) == 1, [e.data for e in latched]
    assert latched[0].data["cause"] == "loop_stalled", latched[0].data
    assert len(_ended(rig, motion_id)) == 1
    assert rig.record(motion_id)["fault"] == "loop_stalled"
    rig.assert_one_reset(t0)
