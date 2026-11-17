"""T1.2b criterion 3 and fake-robot.md section 1: ports, threads, start and stop."""

import socket
import threading
import time

import pytest

from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.support import connect, exchange, wait_until


def fake_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("fake-robot-")]


def refused(host: str, port: int) -> bool:
    try:
        socket.create_connection((host, port), timeout=1.0).close()
    except ConnectionRefusedError:
        return True
    except OSError:
        return False
    return False


def test_ports_are_ephemeral_distinct_and_listening(fake_robot: FakeRobot) -> None:
    ports = {fake_robot.dashboard_port, fake_robot.motion_port, fake_robot.feedback_port}
    assert len(ports) == 3
    assert all(p > 0 for p in ports)
    assert fake_robot.host == "127.0.0.1"
    for port in ports:
        socket.create_connection((fake_robot.host, port), timeout=1.0).close()


def test_thread_names_include_the_dashboard_port(fake_robot: FakeRobot) -> None:
    threads = fake_threads()
    assert threads
    assert all(str(fake_robot.dashboard_port) in t.name for t in threads)
    assert all(t.daemon for t in threads)


def test_two_instances_serve_independently(fake_robot_factory: FakeRobotFactory) -> None:
    a = fake_robot_factory()
    b = fake_robot_factory()
    assert a.dashboard_port != b.dashboard_port
    a.set_joints((0, 0, 0, 0, 0, 0))
    b.set_joints((10, 0, 0, 0, 0, 0))
    with connect(a.host, a.dashboard_port) as sa, connect(b.host, b.dashboard_port) as sb:
        assert exchange(sa, "GetAngle()") == (
            b"0,{0.000000,0.000000,0.000000,0.000000,0.000000,0.000000},GetAngle();"
        )
        assert exchange(sb, "GetAngle()").startswith(b"0,{10.000000,")
    a.set_alarms(controller=[17])
    assert a.snapshot().robot_mode == 9
    assert b.snapshot().robot_mode == 4
    assert b.snapshot().controller_alarms == ()


def test_stop_releases_ports_and_threads() -> None:
    robot = FakeRobot()
    robot.start()
    ports = (robot.dashboard_port, robot.motion_port, robot.feedback_port)
    client = connect(robot.host, robot.dashboard_port)
    feedback = connect(robot.host, robot.feedback_port)
    robot.stop()
    assert fake_threads() == []
    for port in ports:
        assert refused("127.0.0.1", port), port
    client.close()
    feedback.close()


def test_stop_is_idempotent_and_context_manager_stops() -> None:
    with FakeRobot() as robot:
        port = robot.dashboard_port
    robot.stop()
    robot.stop()
    assert fake_threads() == []
    assert refused("127.0.0.1", port)


def test_stop_returns_within_two_seconds_with_clients_connected() -> None:
    robot = FakeRobot()
    robot.start()
    clients = [connect(robot.host, robot.dashboard_port) for _ in range(3)]
    clients.append(connect(robot.host, robot.feedback_port))
    clients.append(connect(robot.host, robot.motion_port))
    start = time.perf_counter()
    robot.stop()
    assert time.perf_counter() - start < 2.0
    assert fake_threads() == []
    for client in clients:
        client.close()


def test_start_and_stop_50_times_in_a_row() -> None:
    for _ in range(50):
        robot = FakeRobot()
        robot.start()
        with connect(robot.host, robot.dashboard_port) as sock:
            assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
        robot.stop()
        assert fake_threads() == []


def test_configured_ports_are_used(fake_robot_factory: FakeRobotFactory) -> None:
    probe = [socket.socket() for _ in range(3)]
    for sock in probe:
        sock.bind(("127.0.0.1", 0))
    wanted = [s.getsockname()[1] for s in probe]
    for sock in probe:
        sock.close()
    robot = fake_robot_factory(
        FakeRobotConfig(dashboard_port=wanted[0], motion_port=wanted[1], feedback_port=wanted[2])
    )
    assert (robot.dashboard_port, robot.motion_port, robot.feedback_port) == tuple(wanted)


@pytest.mark.parametrize("port", ["dashboard", "motion", "feedback"])
def test_set_listening_refuses_and_resumes_on_the_same_port(
    fake_robot: FakeRobot, port: str
) -> None:
    number = getattr(fake_robot, f"{port}_port")
    fake_robot.set_listening(port, False)  # type: ignore[arg-type]
    wait_until(lambda: refused(fake_robot.host, number), what="refusal")
    fake_robot.set_listening(port, True)  # type: ignore[arg-type]
    assert getattr(fake_robot, f"{port}_port") == number
    socket.create_connection((fake_robot.host, number), timeout=1.0).close()


def test_closing_the_listener_keeps_existing_connections(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
        fake_robot.set_listening("dashboard", False)
        assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"


def test_drop_connections_closes_every_open_connection(fake_robot: FakeRobot) -> None:
    a = connect(fake_robot.host, fake_robot.dashboard_port)
    b = connect(fake_robot.host, fake_robot.dashboard_port)
    exchange(a, "RobotMode()")
    exchange(b, "RobotMode()")
    assert fake_robot.snapshot().connections_open["dashboard"] == 2
    fake_robot.drop_connections("dashboard")
    for sock in (a, b):
        sock.settimeout(2.0)
        assert sock.recv(10) == b""
    wait_until(lambda: fake_robot.snapshot().connections_open["dashboard"] == 0, what="close")
    assert fake_robot.snapshot().connections_total["dashboard"] == 2
    # the robot still accepts new connections afterwards
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == b"0,{4},RobotMode();"
    a.close()
    b.close()


def test_connection_counters(fake_robot: FakeRobot) -> None:
    snap = fake_robot.snapshot()
    assert snap.connections_open == {"dashboard": 0, "motion": 0, "feedback": 0}
    assert snap.connections_total == {"dashboard": 0, "motion": 0, "feedback": 0}
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        exchange(sock, "RobotMode()")
        snap = fake_robot.snapshot()
        assert snap.connections_open["dashboard"] == 1
    wait_until(lambda: fake_robot.snapshot().connections_open["dashboard"] == 0, what="close")
    assert fake_robot.snapshot().connections_total["dashboard"] == 1
