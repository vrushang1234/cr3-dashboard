"""Ruling 28 and 30: a delayed server is not a silent robot.

The fake robot runs in its own process, so it keeps sending while every Python thread of the
server side is held (`tests/holdutil.py`: one `list.sort` that keeps the interpreter lock; it
works the same on Windows and Linux, so nothing here is skipped on either). The limits of the
feedback reader (no byte for 0.25 s, 1.0 s for the first) and of a dashboard reply measure the
robot's silence, never the reader's own delay.

A real silence is still detected: those tests measure real time and are marked `serial`.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from backend.core.events import Event
from backend.core.snapshot import LinkState, RobotSnapshot
from backend.core.tracker import is_fresh
from backend.robot.errors import ReplyTimeout
from backend.robot.transport import TextChannel
from backend.sim import FakeRobot
from tests import holdutil
from tests.conftest import CoreFactory, CoreRig
from tests.simproc import SimProcess
from tests.support import wait_until

# Every test here depends on real time (a deliberate hold, or a measured limit), so the whole
# file runs in the solo pass: in the parallel pass a starved machine adds delays of its own.
pytestmark = pytest.mark.serial  # d: holds every thread of the process (the interpreter) on purpose

HOLD_S = 0.4


@pytest.fixture
def sim() -> Iterator[SimProcess]:
    process = SimProcess()
    yield process
    process.kill()


@pytest.fixture(scope="module")
def hold_data() -> list[int]:
    return holdutil.prepare(HOLD_S)


def as_fake(sim: SimProcess) -> FakeRobot:
    """The ports of a fake robot in another process, in the shape `core_factory` reads."""
    return SimpleNamespace(  # type: ignore[return-value]
        dashboard_port=sim.dashboard_port,
        motion_port=int(sim.hello["motion_port"]),
        feedback_port=sim.feedback_port,
    )


def snap(rig: CoreRig) -> RobotSnapshot:
    return rig.core.snapshot()


def links_up(rig: CoreRig) -> bool:
    s = snap(rig)
    return s.dashboard.state is LinkState.UP and s.feedback_link.state is LinkState.UP


def ready(rig: CoreRig) -> None:
    wait_until(lambda: links_up(rig) and snap(rig).health.packets_total >= 100, 5.0, "ready")


def fresh_now(rig: CoreRig) -> bool:
    return is_fresh(snap(rig).feedback, time.perf_counter_ns())


def link_events(rig: CoreRig, after_seq: int = 0) -> list[Event]:
    events, _ = rig.events.since(after_seq, limit=5000)
    return [e for e in events if e.kind == "link"]


def sleep_until(deadline_s: float) -> None:
    while (left := deadline_s - time.perf_counter()) > 0:
        time.sleep(min(left, 0.002))


def set_fault(sim: SimProcess, name: str, value: Any) -> float:
    sim.ok("set_fault", name=name, value=value)
    return time.perf_counter()


def assert_nothing_was_lost(rig: CoreRig, *, feedback_connections: int, epoch: int) -> None:
    s = snap(rig)
    assert s.feedback_link.state is LinkState.UP
    assert s.health.feedback_connections == feedback_connections, "the feedback link reconnected"
    assert s.control.session_epoch == epoch, "the session was reset"
    bad = [e for e in link_events(rig) if e.data["state"] == "down"]
    assert not bad, [e.message for e in bad]
    everything, _ = rig.events.since(0, limit=5000)
    assert not [e for e in everything if "stalled" in e.message]


# -- 1 and 2: a delayed reader with a healthy robot ------------------------------------------------

# The two tests below make the fake robot pause for a little less than the limit under test. A
# slow machine can stretch that pause past the limit, and then the product is right to declare a
# stall and the attempt proves nothing. So each attempt checks, from the fake robot's own clock
# (its snapshot's `feedback_silences`), how long the robot was really silent on the connection.
# An attempt whose real silence was not in the window is discarded and repeated.
ATTEMPTS = 5

# Byte gap (0.25 s limit): intended pause 0.22 s. The silence must be at most 0.23 s: 20 ms
# below the limit, which covers the fake robot's clock read before the send, the delivery on
# localhost and the reader's own bookkeeping. It must be at least 0.20 s so that the hold
# (which ends 0.53 s after the fault) still contains the deadline and the burst.
BYTE_GAP_WINDOW_S = (0.20, 0.23)
# First byte (1.0 s limit): intended pause 0.92 s. At most 0.95 s: 50 ms below the limit, which
# also covers the gap between the client's connect and the fake robot's accept, where its clock
# starts. At least 0.88 s so that the burst still comes inside the hold (0.80 s to 1.20 s
# after the accept).
FIRST_BYTE_WINDOW_S = (0.88, 0.95)


def longest_silence(sim: SimProcess, writes_before: int | None) -> float | None:
    """The fake robot's longest silence on the first feedback connection, or None if it had none.

    From its own snapshot: silences of at least 0.1 s, so the stream's quiet start-up is not
    one. With `writes_before`, only a silence that began after that many writes on the
    connection. One that ended in the robot closing the connection counts like one that ended
    in a write: the product dropped the connection, so the silence it saw was at most this long.
    """
    entries = [e for e in sim.ok("snapshot")["feedback_silences"] if e[0] == 1]
    if writes_before is not None:
        entries = [e for e in entries if e[2] == writes_before]
    return max((e[1] for e in entries), default=None)


def conclude(
    silence_s: float | None,
    window_s: tuple[float, float],
    outcome: BaseException | Callable[[], None],
) -> float | None:
    """Make an attempt's assertions only if its real silence qualified.

    `outcome` is the exception the experiment hit, or the function that makes the assertions.
    Returns the silence; an attempt that did not qualify is discarded without a verdict.
    """
    if silence_s is not None and window_s[0] <= silence_s <= window_s[1]:
        if isinstance(outcome, BaseException):
            raise outcome
        outcome()
        raise Qualified(silence_s)
    return silence_s


class Qualified(Exception):
    """An attempt that qualified and passed (the exception only ends the attempts early)."""


def run_qualified_attempts(
    what: str, window_s: tuple[float, float], attempt: Callable[[], float | None]
) -> None:
    """Run `attempt` until one had a real robot silence inside `window_s`; it must then pass.

    `attempt` returns its measured silence (None if there was none) when it was discarded, and
    raises `Qualified` when it qualified and every assertion held; an assertion that failed in
    a qualified attempt propagates as the failure.
    """
    measured: list[float | None] = []
    for number in range(1, ATTEMPTS + 1):
        try:
            measured.append(attempt())
        except Qualified:
            return
        # shown with `pytest -s` and in a failure's captured output
        shown_s = "none" if measured[-1] is None else f"{measured[-1]:.3f} s"
        print(f"discarded attempt {number} ({what}): real silence {shown_s}")
    shown = ", ".join("none" if m is None else f"{m:.3f} s" for m in measured)
    pytest.fail(
        f"could not produce a pause under the limit on this machine in {ATTEMPTS} attempts "
        f"({what}: wanted {window_s[0]:.2f} to {window_s[1]:.2f} s of real silence; "
        f"measured {shown})"
    )


def test_a_reader_held_up_for_400_ms_by_a_healthy_robot_loses_nothing(
    core_factory: CoreFactory, hold_data: list[int]
) -> None:
    def experiment(sim: SimProcess) -> Callable[[], None]:
        rig = core_factory(as_fake(sim))
        ready(rig)
        before = snap(rig)
        epoch = before.control.session_epoch
        connections = before.health.feedback_connections
        sent_before = sim.ok("snapshot")["packets_sent_total"]
        total_before = snap(rig).health.packets_total
        # The robot goes quiet for 0.22 s (under the 0.25 s limit) and then sends everything it
        # held back at once. The hold covers the reader's whole byte deadline and that burst, so
        # the reader's receive times out inside the hold while the burst is already waiting
        # after it.
        t_set = set_fault(sim, "feedback_pause_s", 0.22)
        sleep_until(t_set + 0.13)
        hold = holdutil.hold_all_threads(hold_data)
        assert hold.start_ns / 1e9 > t_set + 0.1
        wait_until(lambda: fresh_now(rig), 3.0, "a fresh view after the hold")
        time.sleep(0.3)
        sent_after = sim.ok("snapshot")["packets_sent_total"]

        def verify() -> None:
            assert_nothing_was_lost(rig, feedback_connections=connections, epoch=epoch)
            # every packet the robot sent is accounted for in the core's counters (a few are in
            # flight)
            expected = total_before + (sent_after - sent_before)
            wait_until(
                lambda: snap(rig).health.packets_total >= expected - 12, 3.0, "the packet count"
            )
            counted = snap(rig).health.packets_total - total_before
            assert counted >= 0.9 * hold.held_s / 0.008

        return verify

    def attempt() -> float | None:
        sim = SimProcess()
        try:
            outcome: BaseException | Callable[[], None]
            try:
                outcome = experiment(sim)
            except Exception as exc:  # noqa: BLE001 - judged only if the attempt qualifies
                outcome = exc
            # the pause began on the core's first (and, if all is well, only) connection
            silence_s = longest_silence(sim, None)
            return conclude(silence_s, BYTE_GAP_WINDOW_S, outcome)
        finally:
            sim.kill()

    run_qualified_attempts("byte gap, limit 0.25 s", BYTE_GAP_WINDOW_S, attempt)


def test_a_reader_held_up_before_the_first_packet_of_a_connection_loses_nothing(
    core_factory: CoreFactory, hold_data: list[int]
) -> None:
    def experiment(sim: SimProcess) -> Callable[[], None]:
        # Every connection's first packet is held back for 0.92 s from its accept (the limit is
        # 1.0 s from the connection), and then sent with everything that followed, at once. The
        # fault is set before the core connects, so no packet can precede the pause.
        set_fault(sim, "feedback_first_packet_hold_s", 0.92)
        rig = core_factory(as_fake(sim), start=False)
        rig.core.start()
        wait_until(
            lambda: sim.ok("snapshot")["connections_open"]["feedback"] == 1,
            5.0,
            "feedback connected",
        )
        t_seen = time.perf_counter()
        # the hold covers 0.80 s to 1.20 s after the accept (seen a few ms late), so the 1.0 s
        # deadline passes inside it with the burst (at 0.92 s) waiting
        sleep_until(t_seen + 0.8)
        holdutil.hold_all_threads(hold_data)
        wait_until(lambda: fresh_now(rig), 3.0, "a fresh view after the hold")
        time.sleep(0.3)

        def verify() -> None:
            epoch = snap(rig).control.session_epoch
            assert_nothing_was_lost(rig, feedback_connections=1, epoch=epoch)
            wait_until(lambda: snap(rig).health.packets_total >= 100, 3.0, "packets")

        return verify

    def attempt() -> float | None:
        sim = SimProcess()
        try:
            outcome: BaseException | Callable[[], None]
            try:
                outcome = experiment(sim)
            except Exception as exc:  # noqa: BLE001 - judged only if the attempt qualifies
                outcome = exc
            # the silence that counts is the one before the first connection's first write
            silence_s = longest_silence(sim, 0)
            return conclude(silence_s, FIRST_BYTE_WINDOW_S, outcome)
        finally:
            sim.kill()

    run_qualified_attempts("first byte, limit 1.0 s", FIRST_BYTE_WINDOW_S, attempt)


# -- 3: a really silent robot is still detected in time -------------------------------------------


@pytest.mark.serial  # a: stalled 0.249 to 0.47 s after the silence began
def test_a_stream_that_goes_silent_is_declared_stalled_after_250_ms(
    core_factory: CoreFactory, sim: SimProcess
) -> None:
    rig = core_factory(as_fake(sim))
    ready(rig)
    seq = rig.events.last_seq
    set_fault(sim, "feedback_silent", True)
    wait_until(lambda: snap(rig).feedback_link.reason == "stream_stalled", 3.0, "stream_stalled")
    stalled = [e for e in link_events(rig, seq) if e.data["reason"] == "stream_stalled"]
    assert len(stalled) == 1
    view = snap(rig).feedback
    assert view is not None  # kept after the loss: its receive time is the last byte's
    silence_s = (stalled[0].t_ns - view.t_rx_ns) / 1e9
    # Lower bound: the limit is 0.25 s from the last byte, so it cannot fire earlier (1 ms for
    # the clock reads). Upper bound: 0.25 s plus one receive slice (0.1 s) and the supervisor
    # cycle (20 ms), with 0.1 s for a busy machine.
    assert 0.249 <= silence_s <= 0.47, silence_s


@pytest.mark.serial  # a: stalled 1.0 to 1.6 s after the connect
def test_a_connection_that_never_sends_a_byte_is_declared_stalled_after_1_s(
    core_factory: CoreFactory, sim: SimProcess
) -> None:
    set_fault(sim, "feedback_silent", True)
    rig = core_factory(as_fake(sim), start=False)
    started_ns = time.perf_counter_ns()
    rig.core.start()
    wait_until(lambda: snap(rig).feedback_link.reason == "stream_stalled", 4.0, "stream_stalled")
    stalled = [e for e in link_events(rig) if e.data["reason"] == "stream_stalled"]
    assert stalled
    first_s = (stalled[0].t_ns - started_ns) / 1e9
    # Lower bound: 1.0 s from the connection, which is made after core.start(). Upper bound:
    # the connect, one receive slice (0.1 s) and the supervisor cycle, with 0.5 s of slack.
    assert 1.0 <= first_s <= 1.6, first_s


# -- 4: old data is never presented as current ---------------------------------------------------


def test_after_a_hold_late_packets_do_not_make_the_arm_at_rest_on_their_own(
    core_factory: CoreFactory, sim: SimProcess, hold_data: list[int]
) -> None:
    rig = core_factory(as_fake(sim))
    ready(rig)
    sim.ok("set_joint_speeds", speeds_deg_s=[10.0, 0, 0, 0, 0, 0])
    wait_until(
        lambda: (v := snap(rig).feedback) is not None and abs(v.packet.qd_actual_deg_s[0]) > 1.0,
        3.0,
        "the arm to move",
    )
    assert snap(rig).control.at_rest is False
    # From now on the robot holds its packets back for 0.22 s, and the arm stops. Every packet
    # of the burst is a stopped arm, and all of them are read after the hold.
    t_set = set_fault(sim, "feedback_pause_s", 0.22)
    sim.ok("set_joint_speeds", speeds_deg_s=[0.0] * 6)
    sleep_until(t_set + 0.04)
    hold = holdutil.hold_all_threads(hold_data)
    # No thread can look while the hold lasts, so look at its end: if the newest view is still
    # the old one, it is not fresh at the time of use (F1), whatever the snapshot's flags say.
    after = snap(rig)
    if after.feedback is not None and after.feedback.t_rx_ns < hold.start_ns:
        assert not is_fresh(after.feedback, hold.end_ns)
    samples: list[tuple[int, bool, bool, int]] = []
    stop_at = time.perf_counter() + 1.0
    while time.perf_counter() < stop_at:
        s = snap(rig)
        view = s.feedback
        now_ns = time.perf_counter_ns()
        if view is not None:
            samples.append((now_ns, is_fresh(view, now_ns), s.control.at_rest, view.t_rx_ns))
        time.sleep(0.001)
    # Packets read late are stamped with the late receive time. The 200 ms of rest count from the
    # first packet read after the hold. `hold.end_ns` is taken by the holding thread after its
    # call returns, and the reader may run (and stamp its first packet) before that thread gets
    # the interpreter back, so the reference is the earlier of `hold.end_ns` and the earliest
    # receive time seen in a view after the hold began. What remains is that the sampler can
    # miss the very first stamp by up to one interpreter switch interval (5 ms) and the clock
    # reads cost a little: 10 ms of allowance, against the 200 ms being tested.
    reference_ns = min([hold.end_ns] + [t_rx for _, _, _, t_rx in samples if t_rx > hold.start_ns])
    early = [now - reference_ns for now, _, rest, _ in samples if rest]
    assert early, "the arm never came to rest"
    assert min(early) >= 0.190e9, min(early) / 1e9
    assert not any(rest for _, _, rest, t_rx in samples if t_rx < hold.end_ns)
    assert any(fresh for _, fresh, _, t_rx in samples if t_rx >= hold.end_ns)  # fresh again
    assert snap(rig).control.at_rest is True  # and then at rest, for real
    assert snap(rig).feedback_link.state is LinkState.UP


# -- 5: the dashboard link ------------------------------------------------------------------------


def request_in_thread(
    channel: TextChannel, timeout_s: float
) -> tuple[threading.Thread, dict[str, Any], threading.Event]:
    result: dict[str, Any] = {}
    started = threading.Event()

    def run() -> None:
        started.set()
        try:
            result["reply"] = channel.request("RobotMode()", timeout_s=timeout_s)
        except ReplyTimeout as exc:
            result["error"] = exc

    thread = threading.Thread(target=run, name="late-request")
    thread.start()
    return thread, result, started


def test_a_reply_in_time_is_returned_although_the_thread_was_held_past_the_deadline(
    sim: SimProcess, hold_data: list[int]
) -> None:
    # The limit measures the robot's silence, not the requesting thread's delay (ruling 28): the
    # robot answers after 0.2 s, inside the 0.3 s limit, while the thread is held from 0.12 s to
    # about 0.52 s, past the deadline. The reply was in time, so it is returned.
    set_fault(sim, "reply_delay_s", 0.2)
    with TextChannel("127.0.0.1", sim.dashboard_port) as channel:
        thread, result, started = request_in_thread(channel, 0.3)
        started.wait(2.0)
        t_start = time.perf_counter()
        sleep_until(t_start + 0.12)
        holdutil.hold_all_threads(hold_data)
        thread.join(5.0)
    assert result.get("reply") == "0,{4},RobotMode()", result


def test_a_reply_after_the_limit_is_a_timeout_even_if_it_waits_when_the_thread_runs(
    sim: SimProcess, hold_data: list[int]
) -> None:
    # The robot answers after 0.35 s, later than the 0.3 s limit. The thread is held until about
    # 0.52 s, so the late reply is waiting when it runs again; the robot was still silent for
    # longer than the limit, and the request times out.
    set_fault(sim, "reply_delay_s", 0.35)
    with TextChannel("127.0.0.1", sim.dashboard_port) as channel:
        thread, result, started = request_in_thread(channel, 0.3)
        started.wait(2.0)
        t_start = time.perf_counter()
        sleep_until(t_start + 0.12)
        holdutil.hold_all_threads(hold_data)
        thread.join(5.0)
    assert "reply" not in result, result


@pytest.mark.serial  # a: the timeout 0.299 to 0.55 s after the send
def test_a_command_the_robot_never_answers_times_out_at_the_specified_time(
    sim: SimProcess,
) -> None:
    set_fault(sim, "silent_commands", ["robotmode"])
    with TextChannel("127.0.0.1", sim.dashboard_port) as channel:
        began = time.perf_counter()
        with pytest.raises(ReplyTimeout):
            channel.request("RobotMode()", timeout_s=0.3)
        elapsed_s = time.perf_counter() - began
    # never early; late by no more than a scheduling delay (0.25 s of slack on a busy machine)
    assert 0.299 <= elapsed_s <= 0.55, elapsed_s


@pytest.mark.serial  # a: the timeout 0.299 to 0.55 s after the send
def test_a_robot_that_keeps_sending_bytes_without_a_reply_still_times_out(
    sim: SimProcess,
) -> None:
    # the fake robot's `reply_trickle_interval_s` (added for this test): one byte, never a ';'
    set_fault(sim, "reply_trickle_interval_s", 0.01)
    with TextChannel("127.0.0.1", sim.dashboard_port) as channel:
        began = time.perf_counter()
        with pytest.raises(ReplyTimeout):
            channel.request("RobotMode()", timeout_s=0.3)
        elapsed_s = time.perf_counter() - began
    assert 0.299 <= elapsed_s <= 0.55, elapsed_s
