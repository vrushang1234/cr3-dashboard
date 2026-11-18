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
from collections.abc import Iterator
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
pytestmark = pytest.mark.serial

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


def test_a_reader_held_up_for_400_ms_by_a_healthy_robot_loses_nothing(
    core_factory: CoreFactory, sim: SimProcess, hold_data: list[int]
) -> None:
    rig = core_factory(as_fake(sim))
    ready(rig)
    before = snap(rig)
    epoch = before.control.session_epoch
    connections = before.health.feedback_connections
    sent_before = sim.ok("snapshot")["packets_sent_total"]
    total_before = snap(rig).health.packets_total
    # The robot goes quiet for 0.22 s (under the 0.25 s limit) and then sends everything it
    # held back at once. The hold covers the reader's whole byte deadline and that burst, so the
    # reader's receive times out inside the hold while the burst is already waiting after it.
    t_set = set_fault(sim, "feedback_pause_s", 0.22)
    sleep_until(t_set + 0.13)
    hold = holdutil.hold_all_threads(hold_data)
    assert hold.start_ns / 1e9 > t_set + 0.1
    wait_until(lambda: fresh_now(rig), 3.0, "a fresh view after the hold")
    time.sleep(0.3)
    assert_nothing_was_lost(rig, feedback_connections=connections, epoch=epoch)
    # every packet the robot sent is accounted for in the core's counters (a few are in flight)
    sent_after = sim.ok("snapshot")["packets_sent_total"]
    expected = total_before + (sent_after - sent_before)
    wait_until(lambda: snap(rig).health.packets_total >= expected - 12, 3.0, "the packet count")
    assert snap(rig).health.packets_total - total_before >= 0.9 * hold.held_s / 0.008


def test_a_reader_held_up_before_the_first_packet_of_a_connection_loses_nothing(
    core_factory: CoreFactory, sim: SimProcess, hold_data: list[int]
) -> None:
    rig = core_factory(as_fake(sim), start=False)
    rig.core.start()
    wait_until(
        lambda: sim.ok("snapshot")["connections_open"]["feedback"] == 1, 5.0, "feedback connected"
    )
    # the first packet is held back for 0.95 s (the limit is 1.0 s from the connection); the
    # hold covers 0.85 s to 1.25 s, so the deadline passes inside it with the burst waiting
    t_set = set_fault(sim, "feedback_pause_s", 0.95)
    sleep_until(t_set + 0.85)
    holdutil.hold_all_threads(hold_data)
    wait_until(lambda: fresh_now(rig), 3.0, "a fresh view after the hold")
    time.sleep(0.3)
    assert_nothing_was_lost(rig, feedback_connections=1, epoch=snap(rig).control.session_epoch)
    wait_until(lambda: snap(rig).health.packets_total >= 100, 3.0, "packets")


# -- 3: a really silent robot is still detected in time -------------------------------------------


@pytest.mark.serial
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


@pytest.mark.serial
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
    # Packets read late are stamped with the late receive time, so the 200 ms of rest are
    # counted from the end of the hold at the earliest (nothing could be read before it).
    early = [now - hold.end_ns for now, _, rest, _ in samples if rest]
    assert early, "the arm never came to rest"
    assert min(early) >= 0.199e9, min(early) / 1e9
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


@pytest.mark.serial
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


@pytest.mark.serial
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
