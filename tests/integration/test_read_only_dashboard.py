"""ReadOnlyDashboard against the fake robot."""

from pathlib import Path

import pytest

from backend.robot.dashboard import READ_ONLY_COMMANDS, ReadOnlyDashboard
from backend.robot.errors import (
    CommandNotAllowed,
    CommandRejected,
    ConnectionClosed,
    EchoMismatch,
    MalformedReply,
    NotInTcpMode,
    ReplyTimeout,
)
from backend.robot.transport import TextChannel
from backend.robot.wire import Terminal485
from backend.sim import (
    EchoStyle,
    FakeRobot,
    FakeRobotConfig,
    MultiClientPolicy,
    TcpModeFault,
)
from backend.sim.kinematics import ArmModel, Pose
from tests.conftest import FakeRobotFactory
from tests.support import DEFAULT_JOINTS_DEG

URDF = Path(__file__).resolve().parents[2] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
Q = DEFAULT_JOINTS_DEG


@pytest.fixture(scope="module")
def model() -> ArmModel:
    return ArmModel.from_urdf(URDF)


def make(robot: FakeRobot, **kwargs: float) -> tuple[ReadOnlyDashboard, TextChannel]:
    channel = TextChannel(robot.host, robot.dashboard_port)
    channel.connect()
    return ReadOnlyDashboard(channel, **kwargs), channel


@pytest.fixture
def dash(fake_robot: FakeRobot) -> ReadOnlyDashboard:
    dashboard, channel = make(fake_robot)
    yield dashboard
    channel.close()


def test_the_allow_list_is_the_seven_read_only_commands() -> None:
    assert frozenset(READ_ONLY_COMMANDS) == frozenset(
        {
            "robotmode",
            "getangle",
            "getpose",
            "geterrorid",
            "positivesolution",
            "inversesolution",
            "getterminal485",
        }
    )


def test_typed_methods_return_the_fake_robots_state(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    assert dash.robot_mode() == 4
    assert dash.get_angle() == pytest.approx(Q, abs=5e-7)
    assert dash.get_pose() == pytest.approx(fake_robot.snapshot().tool_pose, abs=5e-7)
    ids = dash.get_error_ids()
    assert ids.is_empty
    assert dash.get_terminal485() == Terminal485(baud_rate=115200, parity="N", stop_bits=1)
    assert dash.channel.is_connected


def test_typed_methods_follow_state_changes(fake_robot: FakeRobot, dash: ReadOnlyDashboard) -> None:
    fake_robot.set_joints((10.0, 20.0, 30.0, 40.0, 50.0, 60.0))
    fake_robot.set_power(powered=True, enabled=True)
    assert dash.get_angle() == pytest.approx((10, 20, 30, 40, 50, 60), abs=5e-7)
    assert dash.robot_mode() == 5
    fake_robot.set_alarms(controller=[17, -2], servo={3: [10], 6: [1, 2]})
    assert dash.robot_mode() == 9
    ids = dash.get_error_ids()
    assert ids.controller == (17, -2)
    assert ids.servo == ((), (), (10,), (), (), (1, 2))
    fake_robot.set_power(powered=False, enabled=False)
    fake_robot.set_alarms()
    assert dash.robot_mode() == 3


def test_kinematics_methods_match_the_model(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard, model: ArmModel
) -> None:
    tool = Pose(10.0, -20.0, 95.0, 5.0, -7.0, 12.0)
    user = Pose(300.0, 100.0, 50.0, 0.0, 0.0, 30.0)
    fake_robot.define_frame("tool", 1, tool)
    fake_robot.define_frame("user", 2, user)
    other = (20.0, 30.0, 40.0, 50.0, 60.0, 70.0)
    pose = dash.positive_solution(other, user=2, tool=1)
    assert pose == pytest.approx(model.fk(other, tool=tool, user=user).as_tuple(), abs=5e-7)
    near = tuple(q + 2.0 for q in other)
    solution = dash.inverse_solution(pose, user=2, tool=1, joint_near_deg=near)
    assert solution == pytest.approx(other, abs=1e-3)
    flange = dash.positive_solution(Q, user=0, tool=0)
    assert flange == pytest.approx(model.fk(Q).as_tuple(), abs=5e-7)


def test_inverse_solution_failure_is_command_rejected(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    with pytest.raises(CommandRejected) as info:
        dash.inverse_solution((2000.0, 0, 0, 0, 0, 0), user=0, tool=0, joint_near_deg=Q)
    assert info.value.error_id == -1
    assert info.value.body == ""
    assert info.value.command.startswith("InverseSolution(")
    assert dash.channel.is_connected
    assert dash.robot_mode() == 4  # still usable, and no alarm was raised
    assert fake_robot.snapshot().controller_alarms == ()


def test_send_returns_the_parsed_reply(dash: ReadOnlyDashboard) -> None:
    reply = dash.send("RobotMode()")
    assert (reply.error_id, reply.body, reply.echo) == (0, "4", "RobotMode()")
    assert reply.frame == "0,{4},RobotMode()"
    assert dash.send("ROBOTMODE()").echo == "ROBOTMODE()"


@pytest.mark.parametrize("error_id", [-1, -10000, -20000, -30002, -40001, 7])
def test_forced_error_ids_are_command_rejected_and_keep_the_channel(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard, error_id: int
) -> None:
    fake_robot.faults.error_id_by_command = {"getangle": error_id}
    with pytest.raises(CommandRejected) as info:
        dash.get_angle()
    assert info.value.error_id == error_id
    assert info.value.command == "GetAngle()"
    assert dash.channel.is_connected
    fake_robot.faults.error_id_by_command = {}
    assert dash.robot_mode() == 4


def test_a_rejection_from_the_fake_robot_itself(dash: ReadOnlyDashboard) -> None:
    with pytest.raises(CommandRejected) as info:
        dash.send("RobotMode(1)")
    assert info.value.error_id == -20000


def test_normalised_echo_is_accepted(fake_robot: FakeRobot, dash: ReadOnlyDashboard) -> None:
    fake_robot.faults.echo_style = EchoStyle.NORMALISED
    assert dash.robot_mode() == 4
    pose = dash.positive_solution((1.5, 2.5, 3.5, 4.5, 5.5, 6.5), user=0, tool=0)
    assert len(pose) == 6
    assert dash.send("robotmode()").echo == "RobotMode()"


def test_error_id_list_with_spaces_is_accepted(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    fake_robot.faults.error_id_list_spaces = True
    fake_robot.set_alarms(controller=[5, 6], servo={1: [2]})
    ids = dash.get_error_ids()
    assert ids.controller == (5, 6)
    assert ids.servo[0] == (2,)


def test_a_wrong_echo_raises_echo_mismatch_and_closes(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{4},GetAngle();"}
    with pytest.raises(EchoMismatch) as info:
        dash.robot_mode()
    assert info.value.sent == "RobotMode()"
    assert info.value.echo == "GetAngle()"
    assert not dash.channel.is_connected


def test_missing_echo_with_error_id_zero_is_malformed_and_closes(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{4};"}
    with pytest.raises(MalformedReply):
        dash.robot_mode()
    assert not dash.channel.is_connected


def test_missing_echo_with_a_non_zero_error_id_is_a_rejection(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"-1,{};"}
    with pytest.raises(CommandRejected) as info:
        dash.robot_mode()
    assert info.value.error_id == -1


@pytest.mark.parametrize(
    ("command", "raw"),
    [
        ("getangle", b"0,{1,2},GetAngle();"),
        ("getangle", b"0,{1,2,3,4,5,6,7},GetAngle();"),
        ("getangle", b"0,{nan,1,2,3,4,5},GetAngle();"),
        ("getangle", b"0,{a,1,2,3,4,5},GetAngle();"),
        ("getpose", b"0,{},GetPose();"),
        ("robotmode", b"0,{4,5},RobotMode();"),
        ("robotmode", b"0,{four},RobotMode();"),
        ("geterrorid", b"0,{[[],[]]},GetErrorID();"),
        ("getterminal485", b"0,{115200,N},GetTerminal485();"),
        ("robotmode", b"hello;"),
        ("robotmode", b"0,4,RobotMode();"),
    ],
)
def test_bodies_of_the_wrong_shape_close_the_channel_and_raise_malformed(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard, command: str, raw: bytes
) -> None:
    calls = {
        "robotmode": dash.robot_mode,
        "getangle": dash.get_angle,
        "getpose": dash.get_pose,
        "geterrorid": dash.get_error_ids,
        "getterminal485": dash.get_terminal485,
    }
    fake_robot.faults.raw_reply_by_command = {command: raw}
    with pytest.raises(MalformedReply):
        calls[command]()
    assert not dash.channel.is_connected


# -- the allow-list ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "EnableRobot()",
        "PowerOn()",
        "DisableRobot()",
        "ClearError()",
        "SpeedFactor(50)",
        "MovJ(1,2,3,4,5,6)",
        "ServoJ(1,2,3,4,5,6)",
        "StartDrag()",
        "ModbusCreate(127.0.0.1,60000,1,1)",
        "DO(1,1)",
        "Frobnicate()",
        "enablerobot()",
    ],
)
def test_commands_outside_the_list_are_refused_before_the_socket(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard, command: str
) -> None:
    with pytest.raises(CommandNotAllowed) as info:
        dash.send(command)
    assert info.value.command == command
    assert fake_robot.received() == ()
    assert dash.channel.is_connected
    assert dash.robot_mode() == 4  # the connection is exactly as it was
    assert [r.name for r in fake_robot.received()] == ["robotmode"]


@pytest.mark.parametrize(
    "command",
    [
        "RobotMode();EnableRobot()",
        "RobotMode()EnableRobot()",
        "RobotMode(); ",
        " RobotMode()",
        "RobotMode() ",
        "RobotMode()\n",
        "RobotMode( )",
        "Robot Mode()",
        "GetAngle()GetPose()",
        "GetPose(User=1);",
    ],
)
def test_anything_that_is_not_exactly_one_request_is_refused(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard, command: str
) -> None:
    with pytest.raises(CommandNotAllowed):
        dash.send(command)
    assert fake_robot.received() == ()


# -- timeouts and "not in TCP mode" ------------------------------------------------------------


def test_reply_timeout_uses_the_configured_value(fake_robot: FakeRobot) -> None:
    fake_robot.faults.silent_commands = frozenset({"robotmode"})
    dashboard, channel = make(fake_robot, reply_timeout_s=0.2)
    with pytest.raises(ReplyTimeout) as info:
        dashboard.robot_mode()
    assert info.value.timeout_s == 0.2
    assert not channel.is_connected


def test_not_in_tcp_mode_form_a_closed(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    robot.faults.tcp_mode = TcpModeFault.CLOSE_ON_CONNECT
    dashboard, channel = make(robot)
    with pytest.raises(NotInTcpMode) as info:
        dashboard.robot_mode()
    assert info.value.form == "closed"
    assert info.value.text == ""
    assert not channel.is_connected


def test_not_in_tcp_mode_form_b_error_reply_keeps_the_channel(fake_robot: FakeRobot) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY
    dashboard, channel = make(fake_robot)
    with pytest.raises(NotInTcpMode) as info:
        dashboard.robot_mode()
    assert info.value.form == "error_reply"
    assert "not tcp mode" in info.value.text.lower()
    assert channel.is_connected
    with pytest.raises(NotInTcpMode):
        dashboard.get_angle()
    channel.close()


def test_not_in_tcp_mode_form_b_bare_without_echo_or_terminator(fake_robot: FakeRobot) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY_BARE
    dashboard, channel = make(fake_robot, reply_timeout_s=0.3)
    with pytest.raises(NotInTcpMode) as info:
        dashboard.robot_mode()
    assert info.value.form == "error_reply"
    assert "not tcp mode" in info.value.text.lower()
    channel.close()


def test_a_close_on_a_later_request_is_an_ordinary_connection_closed(
    fake_robot: FakeRobot, dash: ReadOnlyDashboard
) -> None:
    assert dash.robot_mode() == 4
    fake_robot.faults.close_on_commands = frozenset({"getangle"})
    with pytest.raises(ConnectionClosed) as info:
        dash.get_angle()
    assert not isinstance(info.value, NotInTcpMode)
    assert not dash.channel.is_connected


def test_a_close_on_the_first_request_after_reconnecting_is_not_in_tcp_mode(
    fake_robot: FakeRobot,
) -> None:
    fake_robot.faults.close_on_commands = frozenset({"robotmode"})
    dashboard, channel = make(fake_robot)
    with pytest.raises(NotInTcpMode) as info:
        dashboard.robot_mode()
    assert info.value.form == "closed"
    assert not channel.is_connected


def test_a_second_client_policy_does_not_break_a_working_client(fake_robot: FakeRobot) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW
    first, channel_a = make(fake_robot)
    assert first.robot_mode() == 4
    second, channel_b = make(fake_robot)
    with pytest.raises(NotInTcpMode):  # accepted then closed with no bytes: form A
        second.robot_mode()
    assert first.robot_mode() == 4
    channel_a.close()
    channel_b.close()


def test_configuration_changes_between_instances_are_independent(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    a = fake_robot_factory(FakeRobotConfig(initial_joints_deg=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0)))
    b = fake_robot_factory()
    da, ca = make(a)
    db, cb = make(b)
    assert da.get_angle() == pytest.approx((1, 2, 3, 4, 5, 6), abs=5e-7)
    assert db.get_angle() == pytest.approx(Q, abs=5e-7)
    ca.close()
    cb.close()
