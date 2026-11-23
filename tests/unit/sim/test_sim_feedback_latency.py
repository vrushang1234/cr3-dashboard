"""`feedback_delay_s` as a feedback latency, and the record `feedback_samples()` (T7.16g, BOARD.md
ruling 179): every packet is delivered the set time after its state was read, in order, with the
content and the controller timestamp of that moment; at 0 nothing changes."""

import itertools
import socket
import statistics
import time

from backend.sim import FakeRobot, FakeRobotConfig, FeedbackSample
from backend.sim.control import handle_request
from tests.conftest import FakeRobotFactory
from tests.support import PACKET_SIZE, connect, unpack_packet, wait_until

LATENCY_S = 0.012  # longer than one period: a packet sampled before a change is still on its way


def _packets(sock: socket.socket, until: float, data: bytearray) -> list[tuple[int, int, int]]:
    """Read packets until the perf_counter time `until`: (arrival ns, timestamp_ms,
    drag_status)."""
    out: list[tuple[int, int, int]] = []
    while (remaining := until - time.perf_counter()) > 0:
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            break
        arrived_ns = time.perf_counter_ns()
        assert chunk, "feedback connection closed"
        data += chunk
        while len(data) >= PACKET_SIZE:
            fields = unpack_packet(bytes(data[:PACKET_SIZE]))
            del data[:PACKET_SIZE]
            out.append((arrived_ns, int(fields["timestamp_ms"]), int(fields["drag_status"])))  # type: ignore[call-overload]
    return out


def _by_stamp(robot: FakeRobot) -> dict[int, FeedbackSample]:
    return {s.timestamp_ms: s for s in robot.feedback_samples()}


def test_the_record_has_every_tick_in_order_with_its_timestamp(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(clock_start_ms=1000))
    wait_until(lambda: len(robot.feedback_samples()) >= 20, what="20 ticks")
    samples = robot.feedback_samples()
    assert samples[0].tick == 0
    assert samples[0].timestamp_ms == 1000
    for a, b in itertools.pairwise(samples):
        assert b.tick == a.tick + 1
        assert b.timestamp_ms - a.timestamp_ms == 8
        assert b.sampled_ns > a.sampled_ns
    released = [s for s in samples if s.released_ns is not None]
    assert len(released) >= len(samples) - 1  # the newest may not be released yet
    assert all(s.released_ns >= s.sampled_ns for s in released)  # type: ignore[operator]
    newest = samples[-1]
    assert (newest.dragging, newest.enabled, newest.powered, newest.alarm) == (
        False,
        False,
        True,
        False,
    )


def test_the_record_keeps_the_newest_1024_ticks(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory(FakeRobotConfig(feedback_period_s=0.001))
    wait_until(
        lambda: robot.feedback_samples()[-1:] != () and robot.feedback_samples()[-1].tick >= 1100,
        5.0,
        "1100 ticks",
    )
    samples = robot.feedback_samples()
    assert len(samples) == 1024
    assert samples[0].tick > 0


def test_at_zero_each_packet_is_released_as_soon_as_it_is_built(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig())
    assert robot.faults.feedback_delay_s == 0.0
    with connect(robot.host, robot.feedback_port) as sock:
        got = _packets(sock, time.perf_counter() + 0.4, bytearray())
    samples = _by_stamp(robot)
    held_ms = [
        (samples[stamp].released_ns - samples[stamp].sampled_ns) / 1e6  # type: ignore[operator]
        for _, stamp, _ in got
    ]
    assert len(got) >= 30
    # The packet is built (forward kinematics) between the two: well under one period.
    assert statistics.median(held_ms) < 2.0, held_ms
    stamps = [stamp for _, stamp, _ in got]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)


def test_a_latency_delivers_each_packet_that_long_after_its_state_was_read_in_order(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    """Every packet is released no sooner than `LATENCY_S` after its state was read (exactly
    that, give or take the tick thread's own wake-up), arrives in order, keeps the controller
    timestamp of its tick, and carries the state of the moment it was read: drag mode switched
    on while packets are on their way shows only in packets read after the switch, which arrive
    `LATENCY_S` later."""
    robot = fake_robot_factory(FakeRobotConfig(initial_enabled=True))
    data = bytearray()
    with connect(robot.host, robot.feedback_port) as sock:
        robot.faults.feedback_delay_s = LATENCY_S
        _packets(sock, time.perf_counter() + 0.1, data)  # what was in flight at the change
        before = _packets(sock, time.perf_counter() + 0.2, data)
        switched_ns = time.perf_counter_ns()
        robot.set_dragging(True)
        switched_after_ns = time.perf_counter_ns()
        after = _packets(sock, time.perf_counter() + 0.2, data)
    samples = _by_stamp(robot)
    got = before + after
    stamps = [stamp for _, stamp, _ in got]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)
    held_ms: list[float] = []
    for arrived_ns, stamp, drag_status in got:
        sample = samples[stamp]
        assert sample.released_ns is not None
        held_ms.append((sample.released_ns - sample.sampled_ns) / 1e6)
        assert sample.released_ns - sample.sampled_ns >= LATENCY_S * 1e9 - 50_000, held_ms[-1]
        assert arrived_ns >= sample.released_ns
        if sample.sampled_ns < switched_ns:
            assert drag_status == 0, (stamp, "read before the switch")
        if sample.sampled_ns > switched_after_ns:
            assert drag_status == 1, (stamp, "read after the switch")
        assert sample.dragging == bool(drag_status)
    assert statistics.median(held_ms) < LATENCY_S * 1e3 + 8.0, held_ms
    # The first packet that shows drag mode arrives no sooner than the latency after the switch,
    # and a packet read before the switch arrives after it: old content, received late.
    first_on = next(a for a, _, d in after if d == 1)
    assert first_on - switched_ns >= LATENCY_S * 1e9 - 50_000
    assert any(d == 0 and a > switched_after_ns for a, _, d in after)


def test_the_control_interface_sets_the_latency_and_reads_the_record(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig())
    handle_request(robot, "set_fault", {"name": "feedback_delay_s", "value": 0.006})
    assert robot.faults.feedback_delay_s == 0.006
    wait_until(lambda: len(robot.feedback_samples()) >= 3, what="3 ticks")
    rows = handle_request(robot, "feedback_samples", {})
    assert isinstance(rows, list)
    assert set(rows[0]) == {
        "tick",
        "timestamp_ms",
        "sampled_ns",
        "released_ns",
        "dragging",
        "enabled",
        "powered",
        "alarm",
    }
    handle_request(robot, "reset_faults", {})
    assert robot.faults.feedback_delay_s == 0.0


JITTER_S = 0.030


def test_a_jitter_delays_each_packet_by_its_own_draw_and_keeps_the_order(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    """`feedback_jitter_s`: each packet waits a time drawn from 0 to `JITTER_S` after its state
    was read (on top of `feedback_delay_s`, here 0), and never overtakes an earlier packet: the
    packets arrive in tick order, each held between 0 and `JITTER_S` (give or take the tick
    thread's wake-up), the holds spread over that range."""
    robot = fake_robot_factory(FakeRobotConfig())
    assert robot.faults.feedback_jitter_s == 0.0
    data = bytearray()
    with connect(robot.host, robot.feedback_port) as sock:
        handle_request(robot, "set_fault", {"name": "feedback_jitter_s", "value": JITTER_S})
        _packets(sock, time.perf_counter() + 0.1, data)  # what was in flight at the change
        got = _packets(sock, time.perf_counter() + 1.0, data)
    samples = _by_stamp(robot)
    stamps = [stamp for _, stamp, _ in got]
    assert len(stamps) >= 100
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)
    released = [samples[stamp].released_ns or 0 for stamp in stamps]
    assert all(released)
    assert released == sorted(released)
    held_ms = [
        (r - samples[stamp].sampled_ns) / 1e6 for r, stamp in zip(released, stamps, strict=True)
    ]
    assert min(held_ms) >= -0.05, held_ms
    assert max(held_ms) <= JITTER_S * 1e3 + 8.0, held_ms
    assert min(held_ms) < 10.0, held_ms
    assert max(held_ms) > 20.0, held_ms
    assert statistics.pstdev(held_ms) > 3.0, held_ms
    handle_request(robot, "reset_faults", {})
    assert robot.faults.feedback_jitter_s == 0.0
