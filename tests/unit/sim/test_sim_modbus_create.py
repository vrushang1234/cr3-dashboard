"""BOARD.md ruling 129(j), the fake robot's half: `ModbusCreate` creates a master only with the
arguments the specification uses (`gripper.md` 3: `ModbusCreate(127.0.0.1,60000,<slave_id>,1)`),
and the fault `modbus_masters_freed_on_disconnect` frees a dashboard connection's masters when
that connection closes (the other plausible behaviour, ruling 117(e)). Raw sockets on the fake
robot; nothing of the product.

What the vendor's guide (`ModbusCreate`, `ModbusClose`) says and the fake follows: `ip` 127.0.0.1
or 0.0.0.1 is the controller's local slave (any other address is a remote slave: the fake has
none, so -1); `port` 60000 and `isRTU` 1 are the guide's example for the local RTU slave (the tool
flange's RS485, where the gripper is); `isRTU` absent or 0 is Modbus TCP, which does not reach an
RTU gripper (-1). "Not specified" for `ip` has no written form in the guide, so an empty `ip` is
refused too: the fake is not more forgiving than the document. The guide gives `ModbusClose` no
other outcome than success; what the real controller answers for a free index is not written
(the fake answers 0, `fake-robot.md` 9.2, and the product tests take -1 too).

Cost: about 2 s (one standalone fake robot process for the control line).
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator

import pytest

from backend.sim import FakeRobot, Faults
from tests.conftest import FakeRobotFactory
from tests.simproc import SimProcess
from tests.support import connect, exchange, wait_until

CREATE = "ModbusCreate(127.0.0.1,60000,1,1)"
Dial = Callable[[FakeRobot], socket.socket]


@pytest.fixture
def robot(fake_robot_factory: FakeRobotFactory) -> FakeRobot:
    return fake_robot_factory()


@pytest.fixture
def dash() -> Iterator[Dial]:
    socks: list[socket.socket] = []

    def open_one(fake: FakeRobot) -> socket.socket:
        sock = connect(fake.host, fake.dashboard_port)
        socks.append(sock)
        return sock

    yield open_one
    for sock in socks:
        sock.close()


def reply(error_id: int, body: str, command: str) -> bytes:
    return f"{error_id},{{{body}}},{command};".encode("ascii")


def allocated(fake: FakeRobot) -> tuple[bool, ...]:
    return fake.snapshot().modbus_masters


# -- the arguments ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "ModbusCreate(127.0.0.1,60000,1,1)",
        "ModbusCreate(0.0.0.1,60000,1,1)",  # the guide's other name for the local slave
        "ModbusCreate(127.0.0.1,60000,7,1)",  # any slave id: the master remembers it
        "ModbusCreate(127.0.0.1,60000,247,1)",
        "ModbusCreate(127.0.0.1, 60000, 1, 1)",  # arguments are stripped (protocol.md 4.1)
    ],
)
def test_the_specified_arguments_create_a_master(
    robot: FakeRobot, dash: Dial, command: str
) -> None:
    sock = dash(robot)
    assert exchange(sock, command) == reply(0, "0", command)
    assert allocated(robot) == (True, False, False, False, False)


@pytest.mark.parametrize(
    "command",
    [
        "ModbusCreate(192.168.5.20,60000,1,1)",  # a remote slave: the fake has none
        "ModbusCreate(localhost,60000,1,1)",  # not an address the guide names
        "ModbusCreate(127.0.0.2,60000,1,1)",
        "ModbusCreate(,60000,1,1)",  # "not specified" has no written form in the guide
        "ModbusCreate(127.0.0.1,502,1,1)",  # the usual Modbus TCP port: not the tool's slave
        "ModbusCreate(127.0.0.1,60001,1,1)",
        "ModbusCreate(127.0.0.1,0,1,1)",
        "ModbusCreate(127.0.0.1,60000,1,0)",  # Modbus TCP
        "ModbusCreate(127.0.0.1,60000,1)",  # isRTU absent: Modbus TCP
        "ModbusCreate(127.0.0.1,60000,1,2)",
        "ModbusCreate(127.0.0.1,60000,1,-1)",
    ],
)
def test_any_other_arguments_answer_minus_one_and_allocate_nothing(
    robot: FakeRobot, dash: Dial, command: str
) -> None:
    sock = dash(robot)
    assert exchange(sock, command) == reply(-1, "", command)
    assert allocated(robot) == (False,) * 5
    # the slots are untouched: the next well-formed create still gets index 0
    assert exchange(sock, CREATE) == reply(0, "0", CREATE)


def test_a_refused_create_does_not_count_against_the_five_slots(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    for _ in range(10):
        exchange(sock, "ModbusCreate(127.0.0.1,60000,1)")
    for index in range(5):
        assert exchange(sock, CREATE) == reply(0, str(index), CREATE)
    assert exchange(sock, CREATE) == reply(-1, "", CREATE)


# -- the fault: masters freed when their connection closes ----------------------------------------


def test_the_fault_is_off_by_default_and_reset_turns_it_off() -> None:
    faults = Faults()
    assert faults.modbus_masters_freed_on_disconnect is False
    faults.modbus_masters_freed_on_disconnect = True
    faults.reset()
    assert faults.modbus_masters_freed_on_disconnect is False


def test_without_the_fault_masters_survive_their_connection(robot: FakeRobot, dash: Dial) -> None:
    sock = dash(robot)
    exchange(sock, CREATE)
    exchange(sock, CREATE)
    robot.drop_connections("dashboard")
    other = dash(robot)
    assert exchange(other, "RobotMode()").startswith(b"0,")
    assert allocated(robot) == (True, True, False, False, False)


@pytest.mark.parametrize("how", ["dropped", "client-closed"])
def test_with_the_fault_a_closing_connection_frees_only_the_masters_it_created(
    robot: FakeRobot, dash: Dial, how: str
) -> None:
    """Connection 1 makes masters 0 and 2, connection 2 makes 1 and 3, one is leaked from outside
    (4: as by a crashed client, owned by no connection here). Closing connection 1 (dropped by
    the fake, or closed by its client) frees 0 and 2 only; the freed slots are given out again
    lowest first; a master made by connection 1 and closed with `ModbusClose` before is not
    affected by anything."""
    robot.faults.modbus_masters_freed_on_disconnect = True
    first, second = dash(robot), dash(robot)
    assert exchange(first, CREATE) == reply(0, "0", CREATE)
    assert exchange(second, CREATE) == reply(0, "1", CREATE)
    assert exchange(first, CREATE) == reply(0, "2", CREATE)
    assert exchange(second, CREATE) == reply(0, "3", CREATE)
    robot.leak_modbus_masters(1)
    assert allocated(robot) == (True,) * 5
    ids = sorted({r.connection_id for r in robot.received() if r.name == "modbuscreate"})
    assert len(ids) == 2, ids
    if how == "dropped":
        robot.drop_connection("dashboard", ids[0])
    else:
        first.close()
    wait_until(
        lambda: allocated(robot) == (False, True, False, True, True),
        2.0,
        "connection 1's masters freed",
    )
    assert exchange(second, CREATE) == reply(0, "0", CREATE)
    assert exchange(second, CREATE) == reply(0, "2", CREATE)


def test_with_the_fault_a_freed_master_reaches_nothing_and_its_close_answers_zero(
    robot: FakeRobot, dash: Dial
) -> None:
    """After the connection that made it is gone, the index is free: a register command on it
    answers -1, `ModbusClose` of it answers 0 and changes nothing (`fake-robot.md` 9.2)."""
    robot.faults.modbus_masters_freed_on_disconnect = True
    first = dash(robot)
    assert exchange(first, CREATE) == reply(0, "0", CREATE)
    assert exchange(first, "GetHoldRegs(0,512,3,U16)").startswith(b"0,")
    robot.drop_connections("dashboard")
    second = dash(robot)
    wait_until(lambda: allocated(robot) == (False,) * 5, 2.0, "the master freed")
    command = "GetHoldRegs(0,512,3,U16)"
    assert exchange(second, command) == reply(-1, "", command)
    assert exchange(second, "ModbusClose(0)") == reply(0, "", "ModbusClose(0)")
    assert allocated(robot) == (False,) * 5


def test_the_fault_set_after_the_create_still_frees_at_the_close(
    robot: FakeRobot, dash: Dial
) -> None:
    """The fault is read when the connection closes, as the other connection faults are."""
    first = dash(robot)
    exchange(first, CREATE)
    robot.faults.modbus_masters_freed_on_disconnect = True
    robot.drop_connections("dashboard")
    wait_until(lambda: allocated(robot) == (False,) * 5, 2.0, "the master freed")


def test_the_fault_frees_nothing_when_another_port_closes(robot: FakeRobot, dash: Dial) -> None:
    robot.faults.modbus_masters_freed_on_disconnect = True
    sock = dash(robot)
    exchange(sock, CREATE)
    robot.drop_connections("motion")
    robot.drop_connections("feedback")
    assert exchange(sock, "RobotMode()").startswith(b"0,")
    assert allocated(robot) == (True, False, False, False, False)


def test_the_control_line_knows_the_fault() -> None:
    """`fake-robot.md` 1: the standalone fake robot's control line sets the fault by name, with
    its type checked, and it takes effect (as `test_sim_modbus.py` does for the other)."""
    sim = SimProcess()
    try:
        assert sim.call("set_fault", name="modbus_masters_freed_on_disconnect", value=1)["ok"] is (
            False
        )
        sim.ok("set_fault", name="modbus_masters_freed_on_disconnect", value=True)
        with connect("127.0.0.1", sim.dashboard_port) as sock:
            assert exchange(sock, CREATE) == reply(0, "0", CREATE)
            assert sim.ok("snapshot")["modbus_masters"] == [True, False, False, False, False]
        wait_until(
            lambda: sim.ok("snapshot")["modbus_masters"] == [False] * 5, 3.0, "the master freed"
        )
    finally:
        sim.kill()
