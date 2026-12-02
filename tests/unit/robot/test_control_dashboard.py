"""T4.1 acceptance: the control dashboard client and the six new command builders."""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from backend.robot import wire
from backend.robot.dashboard import (
    DRAG_COMMANDS,
    MODBUS_COMMANDS,
    POWER_COMMANDS,
    READ_ONLY_COMMANDS,
    REPLY_TIMEOUT_S,
    ControlDashboard,
    ReadOnlyDashboard,
)
from backend.robot.errors import CommandNotAllowed, CommandRejected, NotInTcpMode
from backend.robot.transport import TextChannel
from backend.sim import FakeRobot, FakeRobotConfig, TcpModeFault
from tests.conftest import FakeRobotFactory
from tests.support import wait_until


@contextmanager
def control(
    robot: FakeRobot, extra: frozenset[str] = POWER_COMMANDS
) -> Iterator[tuple[ControlDashboard, TextChannel]]:
    with TextChannel(robot.host, robot.dashboard_port) as channel:
        yield ControlDashboard(channel, extra_commands=extra), channel


# -- (1) the builders -----------------------------------------------------------------------------


def test_the_builders_give_exactly_the_documented_text() -> None:
    assert wire.power_on_command() == "PowerOn()"
    assert (
        wire.enable_robot_command(1.3, 0.0, 0.0, 60.0)
        == "EnableRobot(1.300000,0.000000,0.000000,60.000000)"
    )
    assert wire.enable_robot_command(0.0, -12.5, 3, 500) == (
        "EnableRobot(0.000000,-12.500000,3.000000,500.000000)"
    )
    assert wire.disable_robot_command() == "DisableRobot()"
    assert wire.clear_error_command() == "ClearError()"
    assert wire.reset_robot_command() == "ResetRobot()"
    assert wire.continue_command() == "Continue()"


def test_the_command_sets() -> None:
    assert {
        "poweron",
        "enablerobot",
        "disablerobot",
        "clearerror",
        "resetrobot",
        "continue",
    } == POWER_COMMANDS
    assert {"startdrag", "stopdrag"} == DRAG_COMMANDS
    assert {"modbuscreate", "modbusclose", "getholdregs", "setholdregs"} == MODBUS_COMMANDS
    assert not (POWER_COMMANDS | DRAG_COMMANDS | MODBUS_COMMANDS) & READ_ONLY_COMMANDS


def test_reply_timeouts() -> None:
    assert REPLY_TIMEOUT_S["poweron"] == 15.0
    assert REPLY_TIMEOUT_S["enablerobot"] == 8.0  # protocol.md 3.6, BOARD.md ruling 208
    for name in MODBUS_COMMANDS:
        assert REPLY_TIMEOUT_S[name] == 1.0


# -- (2) the allow-list ---------------------------------------------------------------------------


def test_extra_commands_must_be_a_subset_of_the_three_sets(fake_robot: FakeRobot) -> None:
    with TextChannel(fake_robot.host, fake_robot.dashboard_port) as channel:
        for bad in ({"robotmode"}, {"servoj"}, {"poweron", "nonsense"}):
            with pytest.raises(ValueError, match=r".*"):
                ControlDashboard(channel, extra_commands=frozenset(bad))


def test_without_extras_it_behaves_as_the_read_only_client(fake_robot: FakeRobot) -> None:
    with control(fake_robot, frozenset()) as (dash, _):
        for method in ("power_on", "disable_robot", "clear_error", "reset_robot", "continue_queue"):
            with pytest.raises(CommandNotAllowed):
                getattr(dash, method)()
        with pytest.raises(CommandNotAllowed):
            dash.enable_robot(load_kg=1.0, center_mm=(0.0, 0.0, 0.0))
        assert fake_robot.received() == ()  # refused before the socket was touched
        assert isinstance(dash, ReadOnlyDashboard)
        assert dash.robot_mode() == 4


def test_a_command_outside_the_allow_list_is_refused_before_any_socket_use(
    fake_robot: FakeRobot,
) -> None:
    with control(fake_robot, frozenset({"poweron"})) as (dash, _):
        dash.power_on()
        with pytest.raises(CommandNotAllowed):
            dash.reset_robot()
    assert [r.name for r in fake_robot.received()] == ["poweron"]


# -- (3) each method sends one command ------------------------------------------------------------


def test_each_method_sends_exactly_one_command_with_the_documented_text(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(initial_powered=False, time_scale=100.0))
    with control(robot) as (dash, _):
        dash.power_on()
        wait_until(lambda: robot.snapshot().robot_mode == 4, 3.0, "powered")
        dash.enable_robot(load_kg=1.3, center_mm=(0.0, 0.0, 60.0))
        dash.continue_queue()
        dash.reset_robot()
        dash.clear_error()
        assert dash.disable_robot() == "replied"
    assert [r.text for r in robot.received()] == [
        "PowerOn()",
        "EnableRobot(1.300000,0.000000,0.000000,60.000000)",
        "Continue()",
        "ResetRobot()",
        "ClearError()",
        "DisableRobot()",
    ]


def test_enable_robot_always_sends_the_four_parameter_form(fake_robot: FakeRobot) -> None:
    with control(fake_robot) as (dash, _):
        dash.enable_robot(load_kg=0.0, center_mm=(0.0, 0.0, 0.0))
    assert fake_robot.received()[0].text == "EnableRobot(0.000000,0.000000,0.000000,0.000000)"


def test_a_rejected_command_raises_with_the_error_id(fake_robot: FakeRobot) -> None:
    fake_robot.set_power(powered=False, enabled=False)
    with control(fake_robot) as (dash, _), pytest.raises(CommandRejected) as info:
        dash.enable_robot(load_kg=1.3, center_mm=(0.0, 0.0, 60.0))
    assert getattr(info.value, "error_id", None) == -1


def test_not_in_tcp_mode_raises_not_in_tcp_mode(fake_robot: FakeRobot) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY
    with control(fake_robot) as (dash, _), pytest.raises(NotInTcpMode):
        dash.power_on()


# -- (4) disable_robot and a robot that closes the connection -------------------------------------


def test_disable_robot_against_a_robot_that_closes_returns_no_reply_and_leaves_it_closed(
    fake_robot: FakeRobot,
) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.faults.disable_closes_connection = True
    with control(fake_robot) as (dash, channel):
        assert dash.robot_mode() == 5  # a first exchange: the close is not the first request
        assert dash.disable_robot() == "no_reply"
        assert not channel.is_connected
    wait_until(lambda: not fake_robot.snapshot().enabled, 3.0, "disabled")


def test_ruling_a_disable_that_is_the_first_request_and_sees_a_clean_close_is_not_in_tcp_mode(
    fake_robot: FakeRobot,
) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.faults.disable_closes_connection = True
    with control(fake_robot) as (dash, _), pytest.raises(NotInTcpMode):
        dash.disable_robot()


def test_disable_robot_with_no_reply_at_all_returns_no_reply(fake_robot: FakeRobot) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.faults.silent_commands = frozenset({"disablerobot"})
    with control(fake_robot) as (dash, channel):
        assert dash.robot_mode() == 5
        assert dash.disable_robot() == "no_reply"
        assert not channel.is_connected


def test_the_client_never_touches_the_motion_port(fake_robot: FakeRobot) -> None:
    with control(fake_robot) as (dash, _):
        dash.power_on()
        dash.continue_queue()
    assert fake_robot.snapshot().connections_total["motion"] == 0


def test_backend_robot_still_imports_only_the_standard_library() -> None:
    standard = sys.stdlib_module_names
    for path in Path("backend/robot").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                root = name.split(".")[0]
                assert root in standard or name.startswith("backend.robot") or root == "__future__"
