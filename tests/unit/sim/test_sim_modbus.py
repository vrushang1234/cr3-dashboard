"""T6.4a: the fake robot's Modbus masters (fake-robot.md 9.2), driven over raw sockets.

The registers themselves are tested in test_sim_gripper.py (T6.4b).
"""

from __future__ import annotations

import socket
from collections.abc import Callable, Iterator

import pytest

from backend.sim import EchoStyle, FakeRobot, Faults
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


def create(sock: socket.socket, command: str = CREATE) -> bytes:
    return exchange(sock, command)


def create_reply(index: int, command: str = CREATE) -> bytes:
    return f"0,{{{index}}},{command};".encode("ascii")


def allocated(fake: FakeRobot) -> tuple[bool, ...]:
    return fake.snapshot().modbus_masters


# -- ModbusCreate ---------------------------------------------------------------------------------


def test_create_answers_the_lowest_free_index_as_the_body(robot: FakeRobot, dash: Dial) -> None:
    sock = dash(robot)
    assert allocated(robot) == (False,) * 5
    for index in range(5):
        assert create(sock) == create_reply(index)
        assert allocated(robot) == tuple(i <= index for i in range(5))


def test_a_sixth_master_is_refused_with_minus_one(robot: FakeRobot, dash: Dial) -> None:
    sock = dash(robot)
    for _ in range(5):
        create(sock)
    assert create(sock) == f"-1,{{}},{CREATE};".encode("ascii")
    assert allocated(robot) == (True,) * 5


def test_three_or_four_arguments_are_well_formed_but_only_rtu_creates_a_master(
    robot: FakeRobot, dash: Dial
) -> None:
    """Ruling 129(j): without `isRTU` (TCP) or with 0 the command is well formed and answers
    -1, allocating nothing; `test_sim_modbus_create.py` has the whole rule."""
    sock = dash(robot)
    for command in ("ModbusCreate(127.0.0.1,60000,1)", "ModbusCreate(127.0.0.1,60000,1,0)"):
        assert create(sock, command) == f"-1,{{}},{command};".encode("ascii")
    assert allocated(robot) == (False,) * 5
    assert create(sock) == create_reply(0)


@pytest.mark.parametrize(
    ("command", "error_id"),
    [
        ("ModbusCreate()", -20000),
        ("ModbusCreate(127.0.0.1)", -20000),
        ("ModbusCreate(127.0.0.1,60000)", -20000),
        ("ModbusCreate(127.0.0.1,60000,1,1,1)", -20000),
        ("ModbusCreate(127.0.0.1,port,1,1)", -30002),
        ("ModbusCreate(127.0.0.1,60000,one,1)", -30003),
        ("ModbusCreate(127.0.0.1,60000,1,yes)", -30004),
        ("ModbusCreate(127.0.0.1,60000,1.5)", -30003),
    ],
)
def test_malformed_creates_are_answered_with_the_usual_errors_and_allocate_nothing(
    robot: FakeRobot, dash: Dial, command: str, error_id: int
) -> None:
    sock = dash(robot)
    assert exchange(sock, command) == f"{error_id},{{}},{command};".encode("ascii")
    assert allocated(robot) == (False,) * 5


def test_the_name_is_case_insensitive_and_follows_the_echo_style(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    assert create(sock, "modbuscreate(127.0.0.1,60000,1,1)") == create_reply(
        0, "modbuscreate(127.0.0.1,60000,1,1)"
    )
    robot.faults.echo_style = EchoStyle.NORMALISED
    assert create(sock) == create_reply(1)


# -- ModbusClose ----------------------------------------------------------------------------------


def test_close_frees_the_slot_and_the_lowest_free_index_is_used_again(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    for _ in range(3):
        create(sock)
    assert exchange(sock, "ModbusClose(1)") == b"0,{},ModbusClose(1);"
    assert allocated(robot) == (True, False, True, False, False)
    assert create(sock) == create_reply(1)
    assert exchange(sock, "ModbusClose(0)") == b"0,{},ModbusClose(0);"
    assert exchange(sock, "ModbusClose(2)") == b"0,{},ModbusClose(2);"
    assert create(sock) == create_reply(0)
    assert create(sock) == create_reply(2)


@pytest.mark.parametrize("index", ["3", "4", "5", "7", "-1", "99"])
def test_closing_a_free_or_out_of_range_index_answers_zero_and_changes_nothing(
    robot: FakeRobot, dash: Dial, index: str
) -> None:
    sock = dash(robot)
    create(sock)
    command = f"ModbusClose({index})"
    assert exchange(sock, command) == f"0,{{}},{command};".encode("ascii")
    assert allocated(robot) == (True, False, False, False, False)


def test_close_with_a_wrong_count_or_a_non_integer_is_a_usual_error(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    create(sock)
    assert exchange(sock, "ModbusClose()") == b"-20000,{},ModbusClose();"
    assert exchange(sock, "ModbusClose(0,1)") == b"-20000,{},ModbusClose(0,1);"
    assert exchange(sock, "ModbusClose(first)") == b"-30001,{},ModbusClose(first);"
    assert allocated(robot) == (True, False, False, False, False)


# -- the table belongs to the controller ----------------------------------------------------------


def test_masters_survive_a_dropped_connection_and_are_shared_between_connections(
    robot: FakeRobot, dash: Dial
) -> None:
    first = dash(robot)
    create(first)
    create(first)
    robot.drop_connections("dashboard")
    wait_until(lambda: robot.snapshot().connections_open["dashboard"] == 0, what="the drop")
    assert allocated(robot) == (True, True, False, False, False)
    second = dash(robot)
    assert create(second) == create_reply(2)  # the leftovers still hold 0 and 1
    assert exchange(second, "ModbusClose(0)") == b"0,{},ModbusClose(0);"
    third = dash(robot)
    assert create(third) == create_reply(0)  # a slot freed from another connection


def test_masters_survive_a_client_that_closes_its_socket(robot: FakeRobot) -> None:
    with connect(robot.host, robot.dashboard_port) as sock:
        for _ in range(5):
            create(sock)
    wait_until(lambda: robot.snapshot().connections_open["dashboard"] == 0, what="the close")
    assert allocated(robot) == (True,) * 5
    with connect(robot.host, robot.dashboard_port) as sock:
        assert create(sock) == f"-1,{{}},{CREATE};".encode("ascii")


def test_masters_survive_disable_estop_and_set_power(robot: FakeRobot, dash: Dial) -> None:
    sock = dash(robot)
    create(sock)
    robot.set_power(powered=True, enabled=True)
    robot.press_estop()
    robot.release_estop()
    robot.set_power(powered=False, enabled=False)
    robot.set_alarms()
    assert allocated(robot) == (True, False, False, False, False)


# -- register commands outside the gripper's registers ---------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "GetHoldRegs(0,0,4)",
        "GetHoldRegs(0,259,1,U32)",
        "SetHoldRegs(0,0,2,{1,2})",
        "SetHoldRegs(0,259,1,{500},U32)",
    ],
)
def test_register_commands_on_an_allocated_master_answer_minus_one_outside_the_gripper(
    robot: FakeRobot, dash: Dial, command: str
) -> None:
    sock = dash(robot)
    create(sock)
    assert exchange(sock, command) == f"-1,{{}},{command};".encode("ascii")


@pytest.mark.parametrize(
    "command",
    [
        "GetHoldRegs(0,256,1)",
        "GetHoldRegs(4,256,1)",
        "GetHoldRegs(9,256,1)",
        "GetHoldRegs(-1,256,1)",
        "SetHoldRegs(0,259,1,{500})",
        "SetHoldRegs(7,259,1,{500})",
    ],
)
def test_register_commands_on_a_free_or_out_of_range_master_answer_minus_one(
    robot: FakeRobot, dash: Dial, command: str
) -> None:
    sock = dash(robot)
    assert exchange(sock, command) == f"-1,{{}},{command};".encode("ascii")


@pytest.mark.parametrize(
    ("command", "error_id"),
    [
        ("GetHoldRegs(0,256,0)", -40003),
        ("GetHoldRegs(0,256,5)", -40003),
        ("GetHoldRegs(0,256,-1)", -40003),
        ("SetHoldRegs(0,259,0,{})", -40003),
        ("SetHoldRegs(0,259,5,{1,2,3,4,5})", -40003),
        ("SetHoldRegs(0,259,2,{500})", -40003),
        ("SetHoldRegs(0,259,1,{1,2})", -40003),
        ("GetHoldRegs()", -20000),
        ("GetHoldRegs(0,256)", -20000),
        ("GetHoldRegs(0,256,1,U16,x)", -20000),
        ("SetHoldRegs(0,259,1)", -20000),
        ("SetHoldRegs(0,259,1,{500},U16,x)", -20000),
        ("GetHoldRegs(a,256,1)", -30001),
        ("GetHoldRegs(0,b,1)", -30002),
        ("GetHoldRegs(0,256,c)", -30003),
        ("SetHoldRegs(a,259,1,{500})", -30001),
        ("SetHoldRegs(0,b,1,{500})", -30002),
        ("SetHoldRegs(0,259,c,{500})", -30003),
        ("SetHoldRegs(0,259,1,500)", -30004),
        ("SetHoldRegs(0,259,1,{five})", -30004),
    ],
)
def test_register_commands_with_bad_arguments_answer_the_usual_errors(
    robot: FakeRobot, dash: Dial, command: str, error_id: int
) -> None:
    sock = dash(robot)
    create(sock)
    assert exchange(sock, command) == f"{error_id},{{}},{command};".encode("ascii")


# -- received() -----------------------------------------------------------------------------------


def test_every_modbus_command_is_recorded_in_order_and_none_is_unmodelled(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    commands = [
        CREATE,
        "GetHoldRegs(0,256,1)",
        "SetHoldRegs(0,259,1,{500})",
        "ModbusClose(0)",
        "ModbusCreate(127.0.0.1,60000)",
        "ModbusClose(9)",
    ]
    for command in commands:
        exchange(sock, command)
    records = robot.received()
    assert [r.text for r in records] == commands
    assert [r.name for r in records] == [
        "modbuscreate",
        "getholdregs",
        "setholdregs",
        "modbusclose",
        "modbuscreate",
        "modbusclose",
    ]
    assert all(r.port == "dashboard" for r in records)
    assert [r.time_ns for r in records] == sorted(r.time_ns for r in records)
    assert robot.snapshot().unmodelled_commands == ()


# -- faults and controls --------------------------------------------------------------------------


def test_modbus_create_fails_answers_minus_one_and_allocates_nothing(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    robot.faults.modbus_create_fails = True
    assert create(sock) == f"-1,{{}},{CREATE};".encode("ascii")
    assert allocated(robot) == (False,) * 5
    robot.faults.modbus_create_fails = False
    assert create(sock) == create_reply(0)


def test_modbus_create_fails_does_not_touch_masters_already_allocated(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    create(sock)
    robot.faults.modbus_create_fails = True
    create(sock)
    assert allocated(robot) == (True, False, False, False, False)
    assert exchange(sock, "ModbusClose(0)") == b"0,{},ModbusClose(0);"
    assert allocated(robot) == (False,) * 5


def test_fault_default_and_reset() -> None:
    faults = Faults()
    assert faults.modbus_create_fails is False
    faults.modbus_create_fails = True
    faults.reset()
    assert faults.modbus_create_fails is False


def test_leak_modbus_masters_allocates_that_many_lowest_free_slots(
    robot: FakeRobot, dash: Dial
) -> None:
    sock = dash(robot)
    robot.leak_modbus_masters(0)
    assert allocated(robot) == (False,) * 5
    robot.leak_modbus_masters(2)
    assert allocated(robot) == (True, True, False, False, False)
    assert create(sock) == create_reply(2)  # a client finds them taken
    assert exchange(sock, "ModbusClose(0)") == b"0,{},ModbusClose(0);"
    robot.leak_modbus_masters(1)
    assert allocated(robot) == (True, True, True, False, False)
    robot.leak_modbus_masters(2)
    assert allocated(robot) == (True,) * 5
    assert create(sock) == f"-1,{{}},{CREATE};".encode("ascii")


@pytest.mark.parametrize("count", [-1, 6, 100])
def test_leak_modbus_masters_refuses_a_count_outside_zero_to_five(
    robot: FakeRobot, count: int
) -> None:
    with pytest.raises(ValueError, match="0 to 5"):
        robot.leak_modbus_masters(count)
    assert allocated(robot) == (False,) * 5


def test_leak_modbus_masters_refuses_more_than_the_free_slots_and_changes_nothing(
    robot: FakeRobot,
) -> None:
    robot.leak_modbus_masters(4)
    with pytest.raises(ValueError, match="free"):
        robot.leak_modbus_masters(2)
    assert allocated(robot) == (True, True, True, True, False)


def test_leak_modbus_masters_refuses_non_integers(robot: FakeRobot) -> None:
    with pytest.raises(ValueError, match="0 to 5"):
        robot.leak_modbus_masters(True)
    with pytest.raises(ValueError, match="0 to 5"):
        robot.leak_modbus_masters(1.5)  # type: ignore[arg-type]


def test_the_snapshot_field_is_a_tuple_of_five_booleans(robot: FakeRobot) -> None:
    masters = allocated(robot)
    assert masters == (False,) * 5
    assert isinstance(masters, tuple)
    assert all(isinstance(m, bool) for m in masters)


# -- the standalone process ------------------------------------------------------------


def test_the_control_line_accepts_the_modbus_controls_and_fault() -> None:
    sim = SimProcess()
    try:
        assert sim.ok("snapshot")["modbus_masters"] == [False] * 5
        sim.ok("leak_modbus_masters", count=3)
        assert sim.ok("snapshot")["modbus_masters"] == [True, True, True, False, False]
        assert sim.call("leak_modbus_masters", count=3)["ok"] is False  # only two are free
        assert sim.call("leak_modbus_masters", count=-1)["ok"] is False
        assert sim.call("leak_modbus_masters", count="2")["ok"] is False
        assert sim.call("leak_modbus_masters", count=True)["ok"] is False
        assert sim.call("leak_modbus_masters")["ok"] is False
        sim.ok("set_fault", name="modbus_create_fails", value=True)
        assert sim.call("set_fault", name="modbus_create_fails", value="yes")["ok"] is False
        with connect("127.0.0.1", sim.dashboard_port) as sock:
            assert create(sock) == f"-1,{{}},{CREATE};".encode("ascii")
            sim.ok("reset_faults")
            assert create(sock) == create_reply(3)
        received = sim.ok("received")
        assert [r["name"] for r in received] == ["modbuscreate", "modbuscreate"]
        assert sim.ok("snapshot")["modbus_masters"] == [True, True, True, True, False]
    finally:
        sim.kill()
