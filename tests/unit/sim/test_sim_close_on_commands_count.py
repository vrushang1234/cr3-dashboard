"""T6.20: the fault `close_on_commands_count` of fake-robot.md section 6 (BOARD.md ruling 127).

With a number, only the first that many commands named in `close_on_commands`, counted over every
dashboard connection since the value was set, close their connection after the bytes were read
and before the reply, the command recorded and not carried out; later ones are carried out and
answered. `None` (the default) means every one. Assigning the attribute restarts the count.
"""

import socket

import pytest

from backend.sim import FakeRobot, Faults
from backend.sim.control import ControlError, handle_request
from tests.support import connect, exchange, read_to_eof


@pytest.fixture
def socks() -> list[socket.socket]:
    opened: list[socket.socket] = []
    yield opened
    for sock in opened:
        sock.close()


def _dial(robot: FakeRobot, socks: list[socket.socket]) -> socket.socket:
    sock = connect(robot.host, robot.dashboard_port)
    socks.append(sock)
    return sock


def _closes_unanswered(sock: socket.socket, command: str) -> bool:
    """Send `command`; True when the connection ends without a byte of reply."""
    sock.sendall(command.encode("ascii"))
    return read_to_eof(sock) == b""


def test_the_default_is_none_and_reset_restores_it() -> None:
    faults = Faults()
    assert faults.close_on_commands_count is None
    faults.close_on_commands_count = 2
    faults.reset()
    assert faults.close_on_commands_count is None


def test_none_closes_every_named_command(fake_robot: FakeRobot, socks: list[socket.socket]) -> None:
    fake_robot.set_alarms(controller=(22,))
    fake_robot.faults.close_on_commands = frozenset({"clearerror"})
    for _ in range(3):
        assert _closes_unanswered(_dial(fake_robot, socks), "ClearError()")
    assert fake_robot.snapshot().controller_alarms == (22,)  # never carried out
    assert [r.name for r in fake_robot.received()] == ["clearerror"] * 3


def test_a_count_of_one_closes_the_first_only_and_the_second_is_carried_out(
    fake_robot: FakeRobot, socks: list[socket.socket]
) -> None:
    fake_robot.set_alarms(controller=(22,))
    faults = fake_robot.faults
    faults.close_on_commands = frozenset({"clearerror"})
    faults.close_on_commands_count = 1
    first = _dial(fake_robot, socks)
    assert exchange(first, "RobotMode()").startswith(b"0,{")  # not named: never counted
    assert _closes_unanswered(first, "ClearError()")
    assert fake_robot.snapshot().controller_alarms == (22,)  # the closed one was not carried out
    second = _dial(fake_robot, socks)
    assert exchange(second, "ClearError()") == b"0,{},ClearError();"
    assert fake_robot.snapshot().controller_alarms == ()  # the second was carried out
    assert exchange(second, "ClearError()") == b"0,{},ClearError();"  # and later ones too
    records = [(r.name, r.connection_id) for r in fake_robot.received()]
    assert records == [
        ("robotmode", 1),
        ("clearerror", 1),
        ("clearerror", 2),
        ("clearerror", 2),
    ]


def test_the_count_is_over_every_named_command_and_every_connection(
    fake_robot: FakeRobot, socks: list[socket.socket]
) -> None:
    faults = fake_robot.faults
    faults.close_on_commands = frozenset({"getpose", "getangle"})
    faults.close_on_commands_count = 2
    assert _closes_unanswered(_dial(fake_robot, socks), "GetPose()")
    assert _closes_unanswered(_dial(fake_robot, socks), "GetAngle()")
    third = _dial(fake_robot, socks)
    assert exchange(third, "GetPose()").startswith(b"0,{")
    assert exchange(third, "GetAngle()").startswith(b"0,{")


def test_assigning_the_count_restarts_it(fake_robot: FakeRobot, socks: list[socket.socket]) -> None:
    faults = fake_robot.faults
    faults.close_on_commands = frozenset({"getpose"})
    faults.close_on_commands_count = 1
    assert _closes_unanswered(_dial(fake_robot, socks), "GetPose()")
    sock = _dial(fake_robot, socks)
    assert exchange(sock, "GetPose()").startswith(b"0,{")
    faults.close_on_commands_count = 1  # the same value again: a new count
    assert _closes_unanswered(sock, "GetPose()")
    assert exchange(_dial(fake_robot, socks), "GetPose()").startswith(b"0,{")


def test_a_count_of_zero_closes_nothing(fake_robot: FakeRobot, socks: list[socket.socket]) -> None:
    fake_robot.faults.close_on_commands = frozenset({"getpose"})
    fake_robot.faults.close_on_commands_count = 0
    assert exchange(_dial(fake_robot, socks), "GetPose()").startswith(b"0,{")


def test_silent_comes_before_the_close_and_is_not_counted(
    fake_robot: FakeRobot, socks: list[socket.socket]
) -> None:
    faults = fake_robot.faults
    faults.silent_commands = frozenset({"getpose"})
    faults.close_on_commands = frozenset({"getpose"})
    faults.close_on_commands_count = 1
    sock = _dial(fake_robot, socks)
    sock.sendall(b"GetPose()")
    sock.settimeout(0.3)
    with pytest.raises(TimeoutError):
        sock.recv(10)  # silent: no reply, connection open
    faults.silent_commands = frozenset()
    assert _closes_unanswered(_dial(fake_robot, socks), "GetPose()")  # the one close is unused


def test_settable_through_the_control_interface(fake_robot: FakeRobot) -> None:
    handle_request(fake_robot, "set_fault", {"name": "close_on_commands_count", "value": 3})
    assert fake_robot.faults.close_on_commands_count == 3
    handle_request(fake_robot, "set_fault", {"name": "close_on_commands_count", "value": None})
    assert fake_robot.faults.close_on_commands_count is None
    with pytest.raises(ControlError):
        handle_request(fake_robot, "set_fault", {"name": "_close_calls", "value": 0})
