"""The four echo classes of protocol.md section 3.3."""

import pytest

from backend.robot.wire import EchoClass, classify_echo


@pytest.mark.parametrize(
    ("sent", "echo"),
    [
        ("RobotMode()", "RobotMode()"),
        ("GetPose(User=1,Tool=2)", "GetPose( User=1, Tool=2 )"),
        ("RobotMode()", "RobotMode()\r\n"),
        ("PositiveSolution(1.000000,2.000000)", " PositiveSolution(1.000000,2.000000)"),
    ],
)
def test_exact(sent: str, echo: str) -> None:
    assert classify_echo(sent, echo) is EchoClass.EXACT


@pytest.mark.parametrize(
    ("sent", "echo"),
    [
        ("RobotMode()", "robotmode()"),
        ("InverseSolution(1.0,2.0)", "InverseSolution(1.000000,2.000000)"),
        ("GetPose(User=1)", "GETPOSE(User=1)"),
    ],
)
def test_name_only(sent: str, echo: str) -> None:
    assert classify_echo(sent, echo) is EchoClass.NAME_ONLY


def test_missing() -> None:
    assert classify_echo("RobotMode()", "") is EchoClass.MISSING


@pytest.mark.parametrize(
    ("sent", "echo"),
    [
        ("RobotMode()", "GetAngle()"),
        ("GetAngle()", "RobotMode()"),
        ("GetPose()", "GetPos()"),
    ],
)
def test_mismatch(sent: str, echo: str) -> None:
    assert classify_echo(sent, echo) is EchoClass.MISMATCH
