"""`feedback_first_packet_hold_s` and the snapshot's `feedback_silences`."""

import time

from backend.sim import FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.support import PACKET_SIZE, connect, wait_until


def test_the_first_write_of_a_connection_is_held_and_its_silence_is_listed(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig())
    robot.faults.feedback_first_packet_hold_s = 0.3
    began = time.perf_counter()
    with connect(robot.host, robot.feedback_port) as sock:
        sock.settimeout(2.0)
        first = sock.recv(65536)
        waited_s = time.perf_counter() - began
        assert waited_s >= 0.29, waited_s  # nothing arrives before the hold ends
        assert len(first) >= 20 * PACKET_SIZE  # then everything held back, at once
        wait_until(lambda: len(robot.snapshot().feedback_silences) == 1, what="the silence")
    conn, silence_s, writes_before, ended_by = robot.snapshot().feedback_silences[0]
    assert (conn, writes_before, ended_by) == (1, 0, "write")
    assert 0.29 <= silence_s <= 0.45, silence_s


def test_a_silence_that_ends_in_a_close_is_listed_and_short_ones_are_not(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig())
    robot.faults.feedback_silent = True
    with connect(robot.host, robot.feedback_port):
        time.sleep(0.15)
        robot.drop_connections("feedback")
    conn, silence_s, writes_before, ended_by = robot.snapshot().feedback_silences[-1]
    assert (conn, writes_before, ended_by) == (1, 0, "close")
    assert 0.1 <= silence_s <= 0.5, silence_s
