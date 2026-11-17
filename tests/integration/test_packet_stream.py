"""PacketStream against the fake robot's feedback port."""

import time
from itertools import pairwise

import pytest

from backend.robot import feedback
from backend.robot.errors import ConnectFailed, ConnectionClosed
from backend.robot.transport import PacketStream
from backend.sim import FakeRobot
from tests.support import PACKET_SIZE, wait_until


def stream(robot: FakeRobot) -> PacketStream:
    return PacketStream(robot.host, robot.feedback_port)


def receive_until_closed(ps: PacketStream) -> None:
    for _ in range(500):
        ps.receive(0.5)


def test_packets_arrive_valid_at_about_125_per_second(fake_robot: FakeRobot) -> None:
    packets: list[bytes] = []
    with stream(fake_robot) as ps:
        assert ps.is_connected
        first = ps.receive(2.0)
        assert first is not None
        packets.extend(first[1])
        start = time.perf_counter()
        while time.perf_counter() - start < 1.5:
            result = ps.receive(1.0)
            assert result is not None
            chunk, found = result
            assert chunk.data
            assert chunk.t_ns > 0
            packets.extend(found)
        elapsed = time.perf_counter() - start
    rate = len(packets) / (elapsed + 0.008)
    assert 112.5 <= rate <= 137.5
    assert all(len(p) == PACKET_SIZE and feedback.is_valid(p) for p in packets)
    stamps = [feedback.decode(p).timestamp_ms for p in packets]
    assert {b - a for a, b in pairwise(stamps)} == {8}
    decoded = feedback.decode(packets[-1])
    assert decoded.robot_mode == 4
    assert decoded.robot_type == 3
    assert decoded.q_actual_deg == pytest.approx(fake_robot.snapshot().joints_deg, abs=1e-9)


def test_receive_returns_none_when_nothing_arrives_and_keeps_the_connection(
    fake_robot: FakeRobot,
) -> None:
    fake_robot.faults.feedback_silent = True
    with stream(fake_robot) as ps:
        start = time.perf_counter()
        assert ps.receive(0.2) is None
        assert 0.15 <= time.perf_counter() - start < 0.8
        assert ps.is_connected
        assert ps.receive(0.05) is None
        assert ps.is_connected


def test_receive_works_again_after_a_quiet_interval(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_stop_after_packets = 3
    with stream(fake_robot) as ps:
        seen = 0
        while seen < 3:
            result = ps.receive(1.0)
            assert result is not None
            seen += len(result[1])
        assert ps.receive(0.1) is None
        assert ps.is_connected


def test_drain_empties_a_backlog_without_blocking(fake_robot: FakeRobot) -> None:
    with stream(fake_robot) as ps:
        assert ps.receive(1.0) is not None
        before = fake_robot.snapshot().packets_sent_total
        wait_until(
            lambda: fake_robot.snapshot().packets_sent_total >= before + 30, what="a backlog"
        )
        start = time.perf_counter()
        chunks, packets = ps.drain(max_s=0.5)
        assert time.perf_counter() - start < 0.5
        assert len(packets) >= 25
        assert b"".join(c.data for c in chunks).count(feedback.TEST_VALUE_BYTES) >= 25
        assert all(feedback.is_valid(p) for p in packets)
        assert [c.t_ns for c in chunks] == sorted(c.t_ns for c in chunks)
        # a second drain straight afterwards finds (almost) nothing
        start = time.perf_counter()
        _, more = ps.drain(max_s=0.5)
        assert time.perf_counter() - start < 0.5
        assert len(more) <= 6


def test_drain_on_a_silent_stream_is_empty_and_quick(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_silent = True
    with stream(fake_robot) as ps:
        start = time.perf_counter()
        assert ps.drain(max_s=0.5) == ([], [])
        assert time.perf_counter() - start < 0.3
        assert ps.is_connected


def test_drain_respects_its_time_bound_on_a_live_stream(fake_robot: FakeRobot) -> None:
    with stream(fake_robot) as ps:
        assert ps.receive(1.0) is not None
        start = time.perf_counter()
        ps.drain(max_s=0.05)
        assert time.perf_counter() - start < 0.3


def test_peer_close_raises_connection_closed(fake_robot: FakeRobot) -> None:
    ps = stream(fake_robot)
    ps.connect()
    assert ps.receive(1.0) is not None
    fake_robot.drop_connections("feedback")
    with pytest.raises(ConnectionClosed):
        receive_until_closed(ps)
    assert not ps.is_connected


def test_close_is_idempotent_and_never_raises(fake_robot: FakeRobot) -> None:
    ps = stream(fake_robot)
    ps.close()
    ps.connect()
    ps.close()
    ps.close()
    assert not ps.is_connected


def test_connect_refused(fake_robot: FakeRobot) -> None:
    fake_robot.set_listening("feedback", False)
    with pytest.raises(ConnectFailed) as info:
        stream(fake_robot).connect()
    assert info.value.reason in ("refused", "timeout")  # Windows may report a refusal as a timeout


def test_a_new_resynchroniser_after_every_connect(fake_robot: FakeRobot) -> None:
    ps = stream(fake_robot)
    ps.connect()
    first = ps.resynchroniser
    while first.packets_emitted < 3:
        assert ps.receive(1.0) is not None
    ps.close()
    ps.connect()
    second = ps.resynchroniser
    assert second is not first
    assert second.packets_emitted == 0
    assert second.bytes_received == 0
    ps.close()


def test_junk_prefix_is_skipped_and_counted(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_junk_prefix_bytes = 100
    with stream(fake_robot) as ps:
        count = 0
        while count < 5:
            result = ps.receive(1.0)
            assert result is not None
            count += len(result[1])
        sync = ps.resynchroniser
        assert sync.bytes_discarded_before_first_packet == 100
        assert sync.bytes_discarded_later == 0


def test_corrupt_packets_are_dropped_and_counted(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_corrupt_every = 3
    packets: list[bytes] = []
    with stream(fake_robot) as ps:
        while len(packets) < 10:
            result = ps.receive(1.0)
            assert result is not None
            packets.extend(result[1])
        sync = ps.resynchroniser
    assert all(feedback.is_valid(p) for p in packets)
    assert sync.bytes_discarded_later > 0
    assert sync.resync_events > 0
    assert sync.bytes_discarded_before_first_packet in (0, PACKET_SIZE)
