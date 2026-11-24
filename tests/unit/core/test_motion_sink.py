"""The fence of BOARD.md ruling 83: the motion sink as a unit, and the wait before the reset.

Ruling 83: the motion sink has a lock and a ``fenced`` flag. A send checks the flag, writes and
stamps the time under the lock, and writes nothing while fenced. Before a ``ResetRobot()`` is
written, the core sets the fence and reads the stamp under the same lock, then sleeps to one tick
period after the stamp (at once if none, ruling 77). A tick that stalled between reading its
mailbox and sending therefore can never write after the reset, however long it stalled.

Every test here reaches inside the core (BOARD.md ruling 112(d)): a motion thread stalled in the
middle of a tick cannot be produced through the core's commands, the API or the fake robot, so
the sink is driven as a unit with a stand-in motion client (``tests/sinkrig.py``), and the wait
before the reset is measured on the core function that writes a reset job, with the core's sink
replaced by one on that stand-in.

The tests that measure the wait against the tick period run in the serial pass.
"""

from __future__ import annotations

import random
import threading
import time

import pytest

from backend.core.robot_core import Job, JobClass, RobotCore, _StampedSink
from backend.robot.wire import reset_robot_command
from tests.conftest import CoreFactory
from tests.motionrig import TICK_S, MotionRig, build, ms
from tests.sinkrig import (
    WAIT_S,
    GatedLock,
    StandInMotionClient,
    Worker,
    wait_event,
)
from tests.support import wait_until

TICK_NS = round(TICK_S * 1e9)
COMMAND = "ServoJ(1,2,3,4,5,6,t=0.03)"


def _sink(client: StandInMotionClient | None = None) -> tuple[_StampedSink, StandInMotionClient]:
    client = client or StandInMotionClient()
    # the second argument takes late error replies (ruling 112(c)); none arise in these tests
    return _StampedSink(client, lambda _reply, _count: None), client  # type: ignore[arg-type]


def _gated(sink: _StampedSink, *names: str) -> GatedLock:
    lock = GatedLock()
    for name in names:
        lock.gate(name)
    sink._lock = lock  # type: ignore[assignment]
    return lock


# -- the sink as a unit ---------------------------------------------------------------------------


def test_a_send_before_the_fence_writes_and_stamps() -> None:
    """Reaches inside the core (ruling 112(d)): the sink is driven as a unit."""
    sink, client = _sink()
    assert sink.last_send_ns is None
    assert sink.fenced is False
    before_ns = time.perf_counter_ns()
    sink.send(COMMAND)
    after_ns = time.perf_counter_ns()
    write = client.last()
    assert write is not None
    assert write.command == COMMAND
    assert sink.last_send_ns is not None
    assert write.end_ns <= sink.last_send_ns <= after_ns
    assert before_ns <= write.start_ns
    assert sink.fenced_sends == 0


def test_a_fenced_send_writes_nothing_is_counted_and_the_fence_returns_the_last_stamp() -> None:
    """Reaches inside the core (ruling 112(d)): the sink is driven as a unit."""
    sink, client = _sink()
    sink.send(COMMAND)
    stamp_of_last_write = sink.last_send_ns
    assert stamp_of_last_write is not None
    assert sink.fence() == stamp_of_last_write
    assert sink.fenced is True
    for n in range(3):
        assert sink.send(f"ServoJ({n})") is None  # a fenced send returns nothing, raises nothing
    assert client.count() == 1, client.writes
    assert sink.fenced_sends == 3
    assert sink.last_send_ns == stamp_of_last_write, "a fenced send moved the stamp"
    # fenced again: the same stamp; nothing was written in between
    assert sink.fence() == stamp_of_last_write


def test_the_fence_returns_none_when_nothing_was_ever_written() -> None:
    """Reaches inside the core (ruling 112(d)): the sink is driven as a unit."""
    sink, client = _sink()
    assert sink.fence() is None
    sink.send(COMMAND)
    assert client.count() == 0
    assert sink.fenced_sends == 1
    assert sink.last_send_ns is None


def test_lift_fence_lets_sends_through_again() -> None:
    """Reaches inside the core (ruling 112(d)): the sink is driven as a unit."""
    sink, client = _sink()
    sink.send(COMMAND)
    first = sink.last_send_ns
    sink.fence()
    sink.send(COMMAND)
    assert client.count() == 1
    sink.lift_fence()
    assert sink.fenced is False
    sink.send("ServoJ(after)")
    assert client.count() == 2
    last = client.last()
    assert last is not None
    assert last.command == "ServoJ(after)"
    assert sink.last_send_ns is not None
    assert first is not None
    assert sink.last_send_ns > first
    assert sink.fence() == sink.last_send_ns
    assert sink.fenced_sends == 1


@pytest.mark.parametrize("first", ["send", "fence"])
def test_a_send_and_a_fence_in_either_order_never_write_after_the_fence(first: str) -> None:
    """Ruling 83, the case the fence exists for, with the order chosen by the test. Thread A has
    read its mailbox and is in the sink's ``send``, at the lock; thread B is in ``fence``, at the
    lock. ``send`` first: A takes the lock and is held inside its write (as a slow socket write);
    B then comes to the lock, must find it held, and may return only after A's write ended, with
    A's stamp. ``fence`` first: B returns, then A writes nothing and is counted.

    Reaches inside the core (ruling 112(d)): a motion thread stalled in the middle of a tick
    cannot be produced through the core, the API or the fake robot."""
    sink, client = _sink()
    sink.send("ServoJ(earlier)")
    earlier_stamp = sink.last_send_ns
    lock = _gated(sink, "tick-A", "fence-B")
    client.hold_writes = first == "send"
    sender = Worker("tick-A", lambda: sink.send(COMMAND)).start()
    fencer = Worker("fence-B", sink.fence).start()
    wait_event(lock.arrived["tick-A"], "A at the sink's lock")
    wait_event(lock.arrived["fence-B"], "B at the sink's lock")
    assert client.count() == 1, "precondition: only the earlier write"
    if first == "send":
        lock.open("tick-A")
        wait_event(client.writing, "A inside its write")
        lock.open("fence-B")
        # B either finds the lock held (as it must) or, if the write were not under the lock,
        # gets through at once; wait for whichever happens.
        wait_until(
            lambda: lock.blocked["fence-B"].is_set() or fencer.done.is_set(),
            WAIT_S,
            "B at the held lock or back from fence()",
        )
        client.release.set()
    else:
        lock.open("fence-B")
        wait_event(fencer.done, "fence() to return")
        lock.open("tick-A")
    assert sender.join() is None
    stamp = fencer.join()
    fence_returned_ns = fencer.returned_ns
    assert fence_returned_ns is not None
    late = [w for w in client.writes if w.end_ns > fence_returned_ns]
    assert not late, (
        f"a ServoJ was written {ms(late[0].end_ns - fence_returned_ns):.3f} ms after fence() "
        "returned (ruling 83)"
    )
    if first == "send":
        assert client.count() == 2, client.writes
        write = client.last()
        assert write is not None
        assert write.thread == "tick-A"
        assert stamp == sink.last_send_ns, "the fence's stamp is not that of the write it let by"
        assert stamp is not None
        assert write.end_ns <= stamp <= fence_returned_ns
        assert sink.fenced_sends == 0
    else:
        assert client.count() == 1, f"A wrote after the fence: {client.writes[1:]}"
        assert stamp == earlier_stamp
        assert sink.last_send_ns == earlier_stamp
        assert sink.fenced_sends == 1


def test_a_send_stalled_for_a_second_after_the_fence_still_writes_nothing() -> None:
    """Ruling 83: "however long it stalled". Thread A has read its mailbox and is held right
    before the sink's ``send``; the fence is set; A is held for one more second and then let go:
    nothing is written, the send is counted, and the stamp is unchanged.

    Reaches inside the core (ruling 112(d)): a stalled motion thread cannot be produced through
    the core, the API or the fake robot."""
    sink, client = _sink()
    sink.send("ServoJ(earlier)")
    earlier_stamp = sink.last_send_ns
    at_send = threading.Event()
    go = threading.Event()

    def stalled_tick() -> None:
        at_send.set()  # the mailbox is read; the target is computed
        assert go.wait(WAIT_S)
        sink.send(COMMAND)

    sender = Worker("tick-A", stalled_tick).start()
    wait_event(at_send, "A right before send")
    stamp = sink.fence()
    fenced_ns = time.perf_counter_ns()
    time.sleep(1.0)  # the stall: one second after the fence
    go.set()
    sender.join()
    assert client.count() == 1, f"the stalled tick wrote after the fence: {client.writes[1:]}"
    assert stamp == earlier_stamp
    assert sink.last_send_ns == earlier_stamp
    assert sink.fenced_sends == 1
    assert sender.returned_ns is not None
    assert sender.returned_ns - fenced_ns >= 1e9


PAIRS = 2000


def test_racing_sends_and_fences_over_2000_pairs() -> None:
    """Ruling 83 under real threads: in each pair, thread A sends once and thread B fences once,
    released together by a barrier, with a small random head start to either side. The write
    yields the interpreter in the middle (as a socket write does), so a write that were not
    under the sink's lock could be overtaken by the fence. In every pair: no recorded write ends
    later than the moment ``fence()`` returned; the stamp ``fence()`` returned is the stamp of the
    last write that got through; a send that wrote nothing was counted. Both outcomes must occur.

    Reaches inside the core (ruling 112(d)): the race of a stalled tick and a fault latch cannot
    be produced through the core, the API or the fake robot."""
    client = StandInMotionClient(yield_in_write=True)
    sink, _ = _sink(client)
    rng = random.Random(83)
    spins = [(rng.randrange(0, 400), rng.randrange(0, 400)) for _ in range(PAIRS)]
    start = threading.Barrier(3)
    done = threading.Barrier(3)
    a_results: list[tuple[bool, int | None]] = [(False, None)] * PAIRS
    b_results: list[tuple[int | None, int]] = [(None, 0)] * PAIRS
    errors: list[BaseException] = []

    def spin(n: int) -> None:
        for _ in range(n):
            pass

    def run_a() -> None:
        try:
            for n in range(PAIRS):
                start.wait(WAIT_S)
                spin(spins[n][0])
                counted = sink.fenced_sends
                sink.send(f"ServoJ({n})")
                wrote = sink.fenced_sends == counted
                a_results[n] = (wrote, sink.last_send_ns if wrote else None)
                done.wait(WAIT_S)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            errors.append(exc)
            start.abort()
            done.abort()

    def run_b() -> None:
        try:
            for n in range(PAIRS):
                start.wait(WAIT_S)
                spin(spins[n][1])
                stamp = sink.fence()
                b_results[n] = (stamp, time.perf_counter_ns())
                done.wait(WAIT_S)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            errors.append(exc)
            start.abort()
            done.abort()

    threads = [
        threading.Thread(target=run_a, name="tick-A", daemon=True),
        threading.Thread(target=run_b, name="fence-B", daemon=True),
    ]
    for thread in threads:
        thread.start()
    wrote_count = fenced_count = 0
    violations: list[str] = []
    try:
        for n in range(PAIRS):
            sink.lift_fence()
            writes_before = client.count()
            stamp_before = sink.last_send_ns
            fenced_before = sink.fenced_sends
            start.wait(WAIT_S)
            done.wait(WAIT_S)
            wrote, a_stamp = a_results[n]
            stamp, fence_returned_ns = b_results[n]
            new = client.writes[writes_before:]
            late = [w for w in new if w.end_ns > fence_returned_ns]
            if late:
                violations.append(
                    f"pair {n}: a write ended {ms(late[0].end_ns - fence_returned_ns):.4f} ms "
                    "after fence() returned"
                )
            if wrote:
                wrote_count += 1
                if len(new) != 1 or stamp != a_stamp or new[0].end_ns > (stamp or 0):
                    violations.append(
                        f"pair {n}: the write got through but fence() returned {stamp}, "
                        f"not its stamp {a_stamp}"
                    )
            else:
                fenced_count += 1
                if new or stamp != stamp_before or sink.fenced_sends != fenced_before + 1:
                    violations.append(
                        f"pair {n}: the send was fenced but {len(new)} write(s) were recorded "
                        f"or the stamp moved ({stamp_before} -> {stamp})"
                    )
    except BaseException:
        start.abort()  # lets the two threads out of a test that failed half-way
        done.abort()
        raise
    finally:
        for thread in threads:
            thread.join(WAIT_S)
    assert not errors, errors
    assert not violations, f"{len(violations)} of {PAIRS} pairs broke ruling 83: {violations[:5]}"
    assert wrote_count + fenced_count == PAIRS
    both = f"precondition: both orders occurred (wrote {wrote_count}, fenced {fenced_count})"
    assert wrote_count > 0, both
    assert fenced_count > 0, both


# -- the wait before the reset, through the core ---------------------------------------------------

# The reset is written by the thread that runs the job, after a sleep to an absolute deadline;
# what may come after the deadline is scheduling on this machine (the serial pass).
WAIT_SLACK_NS = 10_000_000


class RecordingDashboard:
    """A stand-in for the dashboard client the core's worker writes a job with: it records the
    moment the request is written and answers as the controller does."""

    def __init__(self) -> None:
        self.written: list[tuple[str, int]] = []

    def send(self, command: str) -> object:
        self.written.append((command, time.perf_counter_ns()))
        return object()


def _core_with_stand_in_sink(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, job_class: str
) -> tuple[MotionRig, _StampedSink, StandInMotionClient]:
    """A core on a fake robot whose motion sink is one on the stand-in client. For a ``STOP``
    job, Stop is latched first (a Stop job is written only while its latch is set, ruling 86)."""
    rig = build(core_factory)
    assert rig.core._servo_sink is not None, "precondition: the robot has a motion sink"
    if job_class == "stop":
        result = rig.stop()
        assert result.accepted, result
        assert rig.snap().control.stop.latched
    sink, client = _sink()
    monkeypatch.setattr(rig.core, "_servo_sink", sink)
    return rig, sink, client


def _reset_job(core: RobotCore, job_class: str) -> Job:
    if job_class == "stop":
        return Job(JobClass.STOP, reset_robot_command(), "server", stop_latch=core._stop_latches)
    return Job(JobClass.COMMAND, reset_robot_command(), "operator")


def _write_reset(core: RobotCore, job_class: str) -> int:
    """Run one ``ResetRobot()`` job through the core's own worker function; returns the moment
    it was written."""
    dashboard = RecordingDashboard()
    assert core._run_job(dashboard, _reset_job(core, job_class), "main") is None  # type: ignore[arg-type]
    assert len(dashboard.written) == 1, dashboard.written
    command, written_ns = dashboard.written[0]
    assert command == reset_robot_command()
    return written_ns


JOB_CLASSES = ["stop", "command"]


@pytest.mark.serial  # a: the wait one tick period (0.03 s) after the last ServoJ
@pytest.mark.parametrize("job_class", JOB_CLASSES)
def test_the_reset_waits_one_tick_period_after_the_last_servoj(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, job_class: str
) -> None:
    """Rulings 77 and 83: a ``ServoJ`` written just before; the reset job is written no earlier
    than one tick period after that write's stamp, and not much later; the fence is up.

    Reaches inside the core (ruling 112(d)): the core's sink is replaced by one on a stand-in
    client, and the reset job is run through the core's worker function directly."""
    rig, sink, client = _core_with_stand_in_sink(core_factory, monkeypatch, job_class)
    sink.send(COMMAND)
    stamp = sink.last_send_ns
    assert stamp is not None
    written_ns = _write_reset(rig.core, job_class)
    assert written_ns - stamp >= TICK_NS, (
        f"ResetRobot() {ms(written_ns - stamp):.2f} ms after the last ServoJ (ruling 77: no "
        f"earlier than {TICK_S * 1000:.0f} ms)"
    )
    assert written_ns - stamp <= TICK_NS + WAIT_SLACK_NS, ms(written_ns - stamp)
    assert sink.fenced, "the fence is not up after the reset"
    sink.send(COMMAND)
    assert client.count() == 1


@pytest.mark.serial  # a: the reset at once (a bound in ms)
@pytest.mark.parametrize("job_class", JOB_CLASSES)
@pytest.mark.parametrize("last_servoj", ["never", "older_than_a_tick"])
def test_the_reset_goes_at_once_when_no_servoj_was_written_within_a_tick(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, job_class: str, last_servoj: str
) -> None:
    """Rule 77: "if no ``ServoJ`` was written in that time it goes at once".

    Reaches inside the core (ruling 112(d)): the core's sink is replaced by one on a stand-in
    client, and the reset job is run through the core's worker function directly."""
    rig, sink, _ = _core_with_stand_in_sink(core_factory, monkeypatch, job_class)
    if last_servoj == "older_than_a_tick":
        sink.send(COMMAND)
        stamp = sink.last_send_ns
        assert stamp is not None
        deadline_ns = stamp + TICK_NS + 15_000_000
        time.sleep(max(0.0, (deadline_ns - time.perf_counter_ns()) / 1e9))
    called_ns = time.perf_counter_ns()
    written_ns = _write_reset(rig.core, job_class)
    assert written_ns - called_ns <= WAIT_SLACK_NS, (
        f"ResetRobot() waited {ms(written_ns - called_ns):.2f} ms with no ServoJ in the last "
        "tick period (ruling 77: at once)"
    )
    assert sink.fenced


@pytest.mark.serial  # a: the wait at most one tick period
@pytest.mark.parametrize("job_class", JOB_CLASSES)
def test_the_wait_is_bounded_while_the_motion_thread_keeps_sending(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, job_class: str
) -> None:
    """Ruling 83: "the wait is at most one tick period". A motion thread that goes on calling
    ``send`` all through the wait does not push the reset back: it is written one tick period
    after the last write that got through before the fence, nothing is written after the fence,
    and every send after it is counted.

    Reaches inside the core (ruling 112(d)): the core's sink is replaced by one on a stand-in
    client, and the reset job is run through the core's worker function directly."""
    rig, sink, client = _core_with_stand_in_sink(core_factory, monkeypatch, job_class)
    stop = threading.Event()
    sending = threading.Event()

    def busy_motion_thread() -> None:
        while not stop.is_set():
            sink.send(COMMAND)
            sending.set()
            time.sleep(0.001)

    sender = Worker("tick-A", busy_motion_thread).start()
    try:
        wait_event(sending, "the motion thread sending")
        called_ns = time.perf_counter_ns()
        written_ns = _write_reset(rig.core, job_class)
    finally:
        stop.set()
        sender.join()
    stamp = sink.last_send_ns
    assert stamp is not None
    last = client.last()
    assert last is not None
    assert last.end_ns <= stamp, "a write after the stamp the fence took"
    assert written_ns - stamp >= TICK_NS, ms(written_ns - stamp)
    assert written_ns - called_ns <= TICK_NS + WAIT_SLACK_NS, (
        f"the reset waited {ms(written_ns - called_ns):.2f} ms (ruling 83: at most one tick)"
    )
    assert sink.fenced_sends > 0, "precondition: the motion thread sent during the wait"
    assert all(w.end_ns <= written_ns for w in client.writes)


@pytest.mark.serial  # a: the wait one tick period after the write
@pytest.mark.parametrize("job_class", JOB_CLASSES)
def test_a_servoj_being_written_when_the_reset_comes_is_waited_for(
    core_factory: CoreFactory, monkeypatch: pytest.MonkeyPatch, job_class: str
) -> None:
    """Ruling 83: the motion thread is inside its write (held 100 ms in the stand-in client) when
    the reset job sets the fence: the fence waits for that write, takes its stamp, and the reset
    is written one tick period after it, never before it.

    Reaches inside the core (ruling 112(d)): a write in flight at the moment of the fence cannot
    be produced through the core, the API or the fake robot."""
    rig, sink, client = _core_with_stand_in_sink(core_factory, monkeypatch, job_class)
    lock = _gated(sink, "reset-C")
    client.hold_writes = True
    sender = Worker("tick-A", lambda: sink.send(COMMAND)).start()
    wait_event(client.writing, "the ServoJ inside its write")
    resetter = Worker("reset-C", lambda: _write_reset(rig.core, job_class)).start()
    wait_event(lock.arrived["reset-C"], "the reset job at the sink's lock")
    lock.open("reset-C")
    wait_until(
        lambda: lock.blocked["reset-C"].is_set() or resetter.done.is_set(),
        WAIT_S,
        "the reset job at the held lock, or done",
    )
    time.sleep(0.1)  # the write takes 100 ms
    released_ns = time.perf_counter_ns()
    client.release.set()
    sender.join()
    written_ns = resetter.join()
    write = client.last()
    assert write is not None
    assert write.thread == "tick-A"
    assert written_ns > write.end_ns, (
        f"ResetRobot() was written {ms(write.end_ns - written_ns):.2f} ms BEFORE the ServoJ that "
        "was being written (ruling 83)"
    )
    stamp = sink.last_send_ns
    assert stamp is not None
    assert stamp >= released_ns
    assert written_ns - stamp >= TICK_NS, ms(written_ns - stamp)
    assert written_ns - stamp <= TICK_NS + WAIT_SLACK_NS, ms(written_ns - stamp)


# -- ruling 114(d): after a lift, nothing until the loop has begun a new stream -------------------


class StandInLoop:
    """What the sink reads of the loop it serves (``streams_total``, ``stream_active``)."""

    def __init__(self, streams_total: int = 1) -> None:
        self.streams_total = streams_total
        self.stream_active = True


def _served_sink() -> tuple[_StampedSink, StandInMotionClient, StandInLoop]:
    sink, client = _sink()
    loop = StandInLoop()
    sink.serve(loop)  # type: ignore[arg-type]
    return sink, client, loop


def test_after_a_lift_a_send_of_the_old_stream_writes_nothing_and_the_new_stream_sends() -> None:
    """Ruling 114(d): the fence is set and lifted (a new admission) while the loop is still on
    its old stream (its stream count has not advanced): a send of that old stream writes
    nothing and is counted in ``fenced_sends``; once the loop has begun the new stream its first
    send goes out.

    Reaches inside the core (ruling 112(d), extended by ruling 114(d) to the sink's stream
    count): the sink is driven as a unit with a stand-in loop."""
    sink, client, loop = _served_sink()
    sink.send("ServoJ(old-1)")
    stamp = sink.last_send_ns
    assert client.count() == 1
    sink.fence()
    sink.lift_fence()  # the next stream is admitted; the loop has not begun it yet
    assert sink.fenced is False
    sink.send("ServoJ(old-2)")
    assert client.count() == 1, f"a send of the old stream was written: {client.writes[1:]}"
    assert sink.fenced_sends == 1
    assert sink.last_send_ns == stamp
    loop.streams_total += 1  # the loop begins the new stream before its first send
    sink.send("ServoJ(new-1)")
    assert client.count() == 2
    last = client.last()
    assert last is not None
    assert last.command == "ServoJ(new-1)"
    sink.send("ServoJ(new-2)")
    assert client.count() == 3
    assert sink.fenced_sends == 1


def test_an_old_tick_stalled_through_fence_clear_stop_and_a_new_admission_never_writes() -> None:
    """Ruling 114(d) with real threads: the motion thread has read its mailbox for the old
    stream and stalls right before the sink's ``send``; meanwhile the fence is set (the fault's
    reset), the sequence comes to rest and Clear Stop is accepted (nothing at the sink), and the
    next stream is admitted (``lift_fence``). The stalled tick is let go: it writes nothing and
    is counted. The same thread then begins the new stream, whose first send is written.

    Reaches inside the core (rulings 112(d) and 114(d)): a motion thread stalled across a whole
    Stop cannot be produced through the core, the API or the fake robot."""
    sink, client, loop = _served_sink()
    sink.send("ServoJ(old-1)")
    at_send = threading.Event()
    go = threading.Event()

    def motion_thread() -> None:
        at_send.set()  # the old stream's target is computed
        assert go.wait(WAIT_S)
        sink.send("ServoJ(old-stalled)")
        loop.streams_total += 1  # the next tick takes the new start
        sink.send("ServoJ(new-1)")

    worker = Worker("cr3-motion-test", motion_thread).start()
    try:
        wait_event(at_send, "the motion thread right before send")
        sink.fence()
        time.sleep(0.05)  # the reset, the sequence at rest, Clear Stop: nothing at the sink
        sink.lift_fence()
    finally:
        go.set()
    worker.join()
    commands = [w.command for w in client.writes]
    assert "ServoJ(old-stalled)" not in commands, (
        "the stalled tick of the old stream wrote into the new admission (ruling 114(d))"
    )
    assert commands == ["ServoJ(old-1)", "ServoJ(new-1)"], commands
    assert sink.fenced_sends == 1


RACES = 1000


def test_racing_an_old_send_against_a_fence_and_a_lift_over_1000_pairs() -> None:
    """Ruling 114(d) under real threads: in each pair the motion thread sends once for the old
    stream while another thread fences and at once lifts the fence (a reset, then the next
    admission), released together with a small random head start to either side. A write may
    only have happened before the fence: none may end after ``fence()`` returned. Both
    outcomes (written before the fence, refused after it) must occur.

    Reaches inside the core (rulings 112(d) and 114(d)): the race cannot be produced through
    the core, the API or the fake robot."""
    client = StandInMotionClient(yield_in_write=True)
    sink, _ = _sink(client)
    loop = StandInLoop()
    sink.serve(loop)  # type: ignore[arg-type]
    rng = random.Random(114)
    spins = [(rng.randrange(0, 600), rng.randrange(0, 600)) for _ in range(RACES)]
    start = threading.Barrier(3)
    done = threading.Barrier(3)
    fenced_at: list[int] = [0] * RACES
    errors: list[BaseException] = []

    def spin(n: int) -> None:
        for _ in range(n):
            pass

    def run_motion() -> None:
        try:
            for n in range(RACES):
                start.wait(WAIT_S)
                spin(spins[n][0])
                sink.send(f"ServoJ({n})")
                done.wait(WAIT_S)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            errors.append(exc)
            start.abort()
            done.abort()

    def run_core() -> None:
        try:
            for n in range(RACES):
                start.wait(WAIT_S)
                spin(spins[n][1])
                sink.fence()
                fenced_at[n] = time.perf_counter_ns()
                sink.lift_fence()
                done.wait(WAIT_S)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            errors.append(exc)
            start.abort()
            done.abort()

    threads = [
        threading.Thread(target=run_motion, name="tick-A", daemon=True),
        threading.Thread(target=run_core, name="fence-B", daemon=True),
    ]
    for thread in threads:
        thread.start()
    wrote = refused = 0
    violations: list[str] = []
    try:
        for n in range(RACES):
            loop.streams_total += 1  # a stream begun before this pair, as after every admission
            sink.lift_fence()
            loop.streams_total += 1
            before = client.count()
            fenced_before = sink.fenced_sends
            start.wait(WAIT_S)
            done.wait(WAIT_S)
            new = client.writes[before:]
            if new:
                wrote += 1
                if new[-1].end_ns > fenced_at[n]:
                    violations.append(
                        f"pair {n}: written {ms(new[-1].end_ns - fenced_at[n]):.4f} ms after "
                        "the fence"
                    )
            elif sink.fenced_sends == fenced_before + 1:
                refused += 1
            else:
                violations.append(f"pair {n}: neither written nor counted")
    except BaseException:
        start.abort()
        done.abort()
        raise
    finally:
        for thread in threads:
            thread.join(WAIT_S)
    assert not errors, errors
    assert not violations, f"{len(violations)} of {RACES} pairs broke 114(d): {violations[:5]}"
    both = f"precondition: both outcomes occurred (wrote {wrote}, refused {refused})"
    assert wrote > 0, both
    assert refused > 0, both
