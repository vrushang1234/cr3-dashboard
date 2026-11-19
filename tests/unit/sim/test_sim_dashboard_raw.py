"""T1.2b criteria 4, 5, 6 and 11: byte-exact dashboard replies, parsing, errors, motion port."""

import socket

import pytest

from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import FakeRobotFactory
from tests.support import DEFAULT_JOINTS_DEG, connect, exchange, read_to_eof, read_until, wait_until

JOINTS = "106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039"


@pytest.fixture
def dash(fake_robot: FakeRobot) -> socket.socket:
    sock = connect(fake_robot.host, fake_robot.dashboard_port)
    yield sock
    sock.close()


def test_robot_mode_reply_is_byte_exact(dash: socket.socket) -> None:
    assert exchange(dash, "RobotMode()") == b"0,{4},RobotMode();"


def test_get_error_id_reply_is_byte_exact(dash: socket.socket) -> None:
    assert exchange(dash, "GetErrorID()") == b"0,{[[],[],[],[],[],[],[]]},GetErrorID();"


def test_get_angle_reply_is_byte_exact(dash: socket.socket) -> None:
    assert exchange(dash, "GetAngle()") == f"0,{{{JOINTS}}},GetAngle();".encode("ascii")


def test_get_terminal485(dash: socket.socket) -> None:
    assert exchange(dash, "GetTerminal485()") == b"0,{115200,N,1},GetTerminal485();"


def test_get_pose_has_six_decimal_numbers(dash: socket.socket) -> None:
    reply = exchange(dash, "GetPose()").decode("ascii")
    assert reply.startswith("0,{")
    assert reply.endswith("},GetPose();")
    values = reply[3 : reply.index("}")].split(",")
    assert len(values) == 6
    assert all(len(v.split(".")[1]) == 6 for v in values)


def test_nothing_follows_the_semicolon(dash: socket.socket) -> None:
    dash.sendall(b"RobotMode()")
    assert read_until(dash) == b"0,{4},RobotMode();"
    dash.settimeout(0.2)
    with pytest.raises(TimeoutError):
        dash.recv(10)


def test_configured_joints_and_state_are_reported(fake_robot_factory: FakeRobotFactory) -> None:
    config = FakeRobotConfig(initial_joints_deg=(1.0, -2.5, 3.0, 0.0, 45.0, -90.0))
    robot = fake_robot_factory(config)
    with connect(robot.host, robot.dashboard_port) as sock:
        assert exchange(sock, "GetAngle()") == (
            b"0,{1.000000,-2.500000,3.000000,0.000000,45.000000,-90.000000},GetAngle();"
        )


@pytest.mark.parametrize(
    ("powered", "enabled", "alarms", "mode"),
    [
        (False, False, False, 3),
        (True, False, False, 4),
        (True, True, False, 5),
        (True, True, True, 9),
    ],
)
def test_mode_derivation_in_every_state(
    fake_robot: FakeRobot, powered: bool, enabled: bool, alarms: bool, mode: int
) -> None:
    fake_robot.set_power(powered=powered, enabled=enabled)
    if alarms:
        fake_robot.set_alarms(controller=[17])
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "RobotMode()") == f"0,{{{mode}}},RobotMode();".encode("ascii")
        # read-only queries answer in every state
        assert exchange(sock, "GetAngle()").startswith(b"0,{")
        assert exchange(sock, "GetPose()").startswith(b"0,{")
        assert exchange(sock, "GetErrorID()").startswith(b"0,{[[")
        assert exchange(sock, "GetTerminal485()").startswith(b"0,{")


def test_alarm_lists_in_get_error_id(fake_robot: FakeRobot) -> None:
    fake_robot.set_alarms(controller=[17, -2], servo={3: [10], 6: [1, 2]})
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "GetErrorID()") == (
            b"0,{[[17,-2],[],[],[10],[],[],[1,2]]},GetErrorID();"
        )


def test_mode_7_when_enabled_and_moving(fake_robot: FakeRobot) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.set_joint_speeds((0, 0, 0, 0, 0, 1.0))
    assert fake_robot.snapshot().robot_mode == 7
    fake_robot.set_joint_speeds((0,) * 6)
    assert fake_robot.snapshot().robot_mode == 5


# -- parsing (criterion 5) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        b"RobotMode()",
        b"  RobotMode()",
        b"RobotMode()\n",
        b"RobotMode()\r\n",
        b"\t\r\n RobotMode() \n",
    ],
)
def test_whitespace_around_a_command_is_ignored(dash: socket.socket, text: bytes) -> None:
    dash.sendall(text)
    assert read_until(dash) == b"0,{4},RobotMode();"


@pytest.mark.parametrize("name", ["robotmode", "ROBOTMODE", "rObOtMoDe"])
def test_command_names_ignore_case_and_echo_is_exact(dash: socket.socket, name: str) -> None:
    assert exchange(dash, f"{name}()") == f"0,{{4}},{name}();".encode("ascii")


def test_several_commands_in_one_segment_are_answered_in_order(dash: socket.socket) -> None:
    dash.sendall(b"RobotMode()GetErrorID()\nGetTerminal485() RobotMode()")
    expected = (
        b"0,{4},RobotMode();"
        b"0,{[[],[],[],[],[],[],[]]},GetErrorID();"
        b"0,{115200,N,1},GetTerminal485();"
        b"0,{4},RobotMode();"
    )
    data = b""
    while len(data) < len(expected):
        data += dash.recv(4096)
    assert data == expected


def test_a_command_split_over_several_segments(dash: socket.socket) -> None:
    for piece in (b"Robot", b"Mo", b"de(", b")"):
        dash.sendall(piece)
    assert read_until(dash) == b"0,{4},RobotMode();"


def test_get_pose_named_arguments_ignore_case_and_whitespace(dash: socket.socket) -> None:
    plain = exchange(dash, "GetPose()")
    named = exchange(dash, "GetPose(user=0, TOOL=0)")
    assert named.split(b"},")[0] == plain.split(b"},")[0]


# -- error replies (criterion 6) ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "error_id"),
    [
        ("Frobnicate()", -10000),
        ("SpeedFactor(50)", -10000),
        ("RobotMode(1)", -20000),
        ("GetAngle(1,2)", -20000),
        ("GetErrorID(x)", -20000),
        ("PositiveSolution(1,2,3)", -20000),
        ("PositiveSolution(1,2,3,4,5,6,0)", -20000),
        ("InverseSolution(1,2,3,4,5,6,0)", -20000),
        ("InverseSolution(1,2,3,4,5,6,0,0,0,{1,2,3,4,5,6},7)", -20000),
        ("InverseSolution(1,2,3,4,5,6,0,0,1)", -20000),
        ("PositiveSolution(a,2,3,4,5,6,0,0)", -30001),
        ("PositiveSolution(1,2,3,4,5,x,0,0)", -30006),
        ("PositiveSolution(1,2,3,4,5,6,u,0)", -30007),
        ("PositiveSolution(1,2,3,4,5,6,0,t)", -30008),
        ("PositiveSolution(1,2,3,4,5,6,1.5,0)", -30007),
        ("PositiveSolution(1,2,3,4,5,6,10,0)", -40007),
        ("PositiveSolution(1,2,3,4,5,6,0,10)", -40008),
        ("PositiveSolution(1,2,3,4,5,6,-1,0)", -40007),
        ("InverseSolution(1,2,3,4,5,6,0,11)", -40008),
        ("GetPose(User=10)", -40001),
        ("GetPose(Tool=10)", -40001),
        ("GetPose(User=0,Tool=12)", -40002),
        ("GetPose(User=x)", -30001),
    ],
)
def test_error_replies(dash: socket.socket, command: str, error_id: int) -> None:
    assert exchange(dash, command) == f"{error_id},{{}},{command};".encode("ascii")


def test_connection_survives_an_error_reply(dash: socket.socket) -> None:
    exchange(dash, "Nonsense()")
    assert exchange(dash, "RobotMode()") == b"0,{4},RobotMode();"


def test_oversized_junk_closes_the_connection(dash: socket.socket) -> None:
    dash.sendall(b"x" * 4096)
    assert read_to_eof(dash) == b""


def test_junk_without_a_command_end_below_the_limit_keeps_the_connection(
    dash: socket.socket,
) -> None:
    dash.sendall(b"x" * 100)
    assert exchange(dash, "RobotMode()").endswith(b"RobotMode();")


# -- received() ----------------------------------------------------------------------------------


def test_received_records_every_command(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        exchange(sock, "  RobotMode()\n")
        exchange(sock, "GETANGLE()")
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        exchange(sock, "GetPose()")
    wait_until(lambda: len(fake_robot.received()) == 3, what="3 commands")
    records = fake_robot.received()
    assert [(r.port, r.connection_id, r.text, r.name) for r in records] == [
        ("dashboard", 1, "RobotMode()", "robotmode"),
        ("dashboard", 1, "GETANGLE()", "getangle"),
        ("dashboard", 2, "GetPose()", "getpose"),
    ]
    assert records[0].time_ns <= records[1].time_ns <= records[2].time_ns
    fake_robot.clear_received()
    assert fake_robot.received() == ()


def test_received_is_recorded_even_for_unknown_commands(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        exchange(sock, "Nonsense()")
    assert [r.name for r in fake_robot.received()] == ["nonsense"]


def test_drag_and_modbus_commands_are_modelled_and_other_unknown_names_are_not_tracked(
    fake_robot: FakeRobot,
) -> None:
    """Since M6 (T6.4a) drag mode and the Modbus masters are modelled (test_sim_drag.py,
    test_sim_modbus.py); an unknown dashboard name is answered -10000 and is not tracked."""
    assert fake_robot.snapshot().unmodelled_commands == ()
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "StartDrag()") == b"-1,{},StartDrag();"  # not enabled
        assert exchange(sock, "ModbusClose(0)") == b"0,{},ModbusClose(0);"
        assert exchange(sock, "Frobnicate()") == b"-10000,{},Frobnicate();"
    assert fake_robot.snapshot().unmodelled_commands == ()


# -- motion port (criterion 11) ---------------------------------------------------------------


def test_motion_port_records_commands_and_never_replies(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.motion_port) as sock:
        sock.sendall(b"MovJ(1,2,3,4,5,6,t=0.100,lookahead_time=50.0,gain=500.0)")
        sock.sendall(b"MovJ(1,2,3,4,5,6)\n")
        wait_until(lambda: len(fake_robot.received()) == 2, what="two motion commands")
        sock.settimeout(0.3)
        with pytest.raises(TimeoutError):
            sock.recv(10)
    records = fake_robot.received()
    assert [r.port for r in records] == ["motion", "motion"]
    assert [r.name for r in records] == ["movj", "movj"]
    assert records[0].text.startswith("MovJ(1,2,3,4,5,6,t=0.100")
    # ServoJ is modelled since M5 (test_sim_servoj.py); any other name on 30003 is unmodelled
    assert fake_robot.snapshot().unmodelled_commands == ("movj",)
    assert fake_robot.snapshot().connections_total["motion"] == 1


def test_dashboard_use_never_touches_the_motion_port(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        exchange(sock, "RobotMode()")
    assert fake_robot.snapshot().connections_total["motion"] == 0


def test_default_joints_constant_matches_the_specification() -> None:
    assert FakeRobotConfig().initial_joints_deg == DEFAULT_JOINTS_DEG
