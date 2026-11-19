"""T2.6 items 1 and 2: feedback_pause_s, feedback_delay_s and feedback_timestamp_frozen."""

import itertools
import math
import socket
import time

from backend.sim import FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.support import PACKET_SIZE, connect, unpack_packet, wait_until


def timestamped_packets(
    sock: socket.socket, until: float, buffer: bytearray | None = None
) -> list[tuple[float, int]]:
    """Read packets until the perf_counter time `until`; returns (arrival time, timestamp_ms)."""
    data = buffer if buffer is not None else bytearray()
    out: list[tuple[float, int]] = []
    while True:
        remaining = until - time.perf_counter()
        if remaining <= 0:
            return out
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            return out
        arrived = time.perf_counter()
        assert chunk, "feedback connection closed"
        data += chunk
        while len(data) >= PACKET_SIZE:
            packet = bytes(data[:PACKET_SIZE])
            del data[:PACKET_SIZE]
            out.append((arrived, int(unpack_packet(packet)["timestamp_ms"])))  # type: ignore[arg-type]


def test_feedback_pause_sends_a_backlog_in_order_then_resumes(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory()
    pause_s = 0.4
    with connect(robot.host, robot.feedback_port) as sock:
        before = timestamped_packets(sock, time.perf_counter() + 0.2)
        assert len(before) > 5
        set_at = time.perf_counter()
        robot.faults.feedback_pause_s = pause_s
        packets = timestamped_packets(sock, time.perf_counter() + pause_s + 0.5)
    # Exactly one gap about as long as the pause, with nothing in it.
    marked = [(set_at, before[-1][1]), *packets]
    gaps = [b[0] - a[0] for a, b in itertools.pairwise(marked)]
    assert max(gaps) > pause_s * 0.7
    # Every packet of the series has its own timestamp: no loss, no repeat, in order, 8 ms apart.
    stamps = [t for _, t in [*before[-1:], *packets]]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)
    # The backlog arrives at once: a burst of at least 20 packets within 50 ms after the gap.
    gap_at = gaps.index(max(gaps))  # index into `packets` of the first packet after the gap
    burst = [p for p in packets[gap_at:] if p[0] - packets[gap_at][0] < 0.05]
    assert len(burst) >= 20
    # The attribute returned to its default.
    wait_until(lambda: robot.faults.feedback_pause_s == 0.0, what="pause attribute reset")


def test_feedback_pause_of_zero_changes_nothing(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    with connect(robot.host, robot.feedback_port) as sock:
        packets = timestamped_packets(sock, time.perf_counter() + 0.3)
    gaps = [b[0] - a[0] for a, b in itertools.pairwise(packets)]
    assert max(gaps) < 0.1
    assert robot.faults.feedback_pause_s == 0.0


def test_feedback_delay_delivers_old_data_late_and_keeps_timestamps(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(clock_start_ms=0))
    started = time.perf_counter()

    def latency_ms(item: tuple[float, int]) -> float:
        return (item[0] - started) * 1000 - item[1]

    with connect(robot.host, robot.feedback_port) as sock:
        normal = timestamped_packets(sock, time.perf_counter() + 0.3)
        robot.faults.feedback_delay_s = 0.25
        # Discard what was already in flight, then measure.
        timestamped_packets(sock, time.perf_counter() + 0.5)
        delayed = timestamped_packets(sock, time.perf_counter() + 0.3)
    assert min(latency_ms(p) for p in normal[-10:]) < 100
    assert min(latency_ms(p) for p in delayed) > 200
    stamps = [t for _, t in delayed]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)
    # Still a steady stream, not bunched into one burst.
    assert len(delayed) > 20


def test_feedback_timestamp_frozen_stops_the_clock_and_not_the_packets(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory()
    with connect(robot.host, robot.feedback_port) as sock:
        timestamped_packets(sock, time.perf_counter() + 0.1)
        robot.faults.feedback_timestamp_frozen = True
        timestamped_packets(sock, time.perf_counter() + 0.1)  # settle
        frozen = timestamped_packets(sock, time.perf_counter() + 0.3)
        assert len(frozen) > 20  # packets continue
        assert len({t for _, t in frozen}) == 1  # but the stamp does not
        robot.faults.feedback_timestamp_frozen = False
        timestamped_packets(sock, time.perf_counter() + 0.1)
        resumed = timestamped_packets(sock, time.perf_counter() + 0.2)
    stamps = [t for _, t in resumed]
    assert stamps[-1] > frozen[0][1]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)


def test_new_faults_default_to_off_and_reset(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    faults = robot.faults
    assert (faults.feedback_pause_s, faults.feedback_delay_s) == (0.0, 0.0)
    assert faults.feedback_timestamp_frozen is False
    faults.feedback_delay_s = 0.1
    faults.feedback_timestamp_frozen = True
    faults.reset()
    assert faults.feedback_delay_s == 0.0
    assert faults.feedback_timestamp_frozen is False
    assert math.isclose(faults.feedback_pause_s, 0.0)


def raw_packets(sock: socket.socket, until: float) -> list[bytes]:
    """The whole packets read until the perf_counter time `until`."""
    data = bytearray()
    out: list[bytes] = []
    while (remaining := until - time.perf_counter()) > 0:
        sock.settimeout(remaining)
        try:
            chunk = sock.recv(65536)
        except TimeoutError:
            break
        assert chunk, "feedback connection closed"
        data += chunk
        while len(data) >= PACKET_SIZE:
            out.append(bytes(data[:PACKET_SIZE]))
            del data[:PACKET_SIZE]
    return out


def test_feedback_repeat_sends_the_same_packet_on_time_while_the_arm_moves(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    """`feedback_repeat` (added for BOARD.md ruling 90): every packet is a byte-for-byte copy of
    the last one before it was set, still one per period, while the simulated arm moves on;
    unset, the packets are new again and show where the arm went."""
    robot = fake_robot_factory()
    robot.set_joint_speeds([5.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    with connect(robot.host, robot.feedback_port) as sock:
        raw_packets(sock, time.perf_counter() + 0.1)
        robot.faults.feedback_repeat = True
        raw_packets(sock, time.perf_counter() + 0.05)  # what was built before it took effect
        repeated = raw_packets(sock, time.perf_counter() + 0.3)
        joints_while = robot.snapshot().joints_deg[0]
        robot.faults.feedback_repeat = False
        raw_packets(sock, time.perf_counter() + 0.05)
        fresh = raw_packets(sock, time.perf_counter() + 0.2)
    robot.set_joint_speeds([0.0] * 6)
    assert len(repeated) > 20  # still a packet every period
    assert len(set(repeated)) == 1  # and every one the same bytes
    frozen_j1 = unpack_packet(repeated[0])["q_actual_deg"][0]  # type: ignore[index]
    assert joints_while - frozen_j1 > 0.5, "precondition: the arm moved meanwhile"
    stamps = [int(unpack_packet(p)["timestamp_ms"]) for p in fresh]  # type: ignore[arg-type]
    assert [b - a for a, b in itertools.pairwise(stamps)] == [8] * (len(stamps) - 1)
    assert unpack_packet(fresh[-1])["q_actual_deg"][0] > frozen_j1 + 0.5  # type: ignore[index]
    assert len(set(fresh)) == len(fresh)
    robot.faults.feedback_repeat = True
    robot.faults.reset()
    assert robot.faults.feedback_repeat is False
