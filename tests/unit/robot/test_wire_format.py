"""Number formatting and command builders (protocol.md sections 3.4 and 4.1)."""

import math

import pytest

from backend.robot import wire

JOINTS = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
POSE = (209.441025, -304.900299, 382.443146, -172.807114, 0.721561, 117.323051)


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0, "0.000000"),
        (1, "1.000000"),
        (-0.5, "-0.500000"),
        (60.0, "60.000000"),
        (106.075073, "106.075073"),
        (-0.0, "0.000000"),
        (-1e-9, "0.000000"),
        (1e-7, "0.000000"),
        (1e-5, "0.000010"),
        (1e21, "1000000000000000000000.000000"),
        (-123456.789, "-123456.789000"),
    ],
)
def test_format_number(value: float, text: str) -> None:
    assert wire.format_number(value) == text


@pytest.mark.parametrize("value", [math.nan, math.inf, -math.inf])
def test_format_number_rejects_non_finite(value: float) -> None:
    with pytest.raises(ValueError, match=r"."):
        wire.format_number(value)


def test_format_int() -> None:
    assert wire.format_int(0) == "0"
    assert wire.format_int(259) == "259"
    assert wire.format_int(-3) == "-3"


@pytest.mark.parametrize("value", [True, False, 1.0, "1", None])
def test_format_int_rejects_non_integers(value: object) -> None:
    with pytest.raises(TypeError):
        wire.format_int(value)  # type: ignore[arg-type]


def test_build_command_and_name() -> None:
    assert wire.build_command("RobotMode") == "RobotMode()"
    assert wire.build_command("GetHoldRegs", "0", "512", "3", "U16") == "GetHoldRegs(0,512,3,U16)"
    assert wire.command_name("GetPose()") == "getpose"
    assert wire.command_name("ServoJ(1,2,3)") == "servoj"


@pytest.mark.parametrize("text", ["", "GetPose", "(1,2)", "  (x)"])
def test_command_name_rejects(text: str) -> None:
    with pytest.raises(ValueError, match=r"."):
        wire.command_name(text)


def test_fixed_commands() -> None:
    assert wire.robot_mode_command() == "RobotMode()"
    assert wire.get_angle_command() == "GetAngle()"
    assert wire.get_pose_command() == "GetPose()"
    assert wire.get_error_id_command() == "GetErrorID()"
    assert wire.get_terminal485_command() == "GetTerminal485()"


def test_positive_solution_command() -> None:
    assert wire.positive_solution_command(JOINTS, 0, 0) == (
        "PositiveSolution(106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039,0,0)"
    )
    assert wire.positive_solution_command(JOINTS, 9, 3).endswith(",9,3)")


def test_inverse_solution_command() -> None:
    assert wire.inverse_solution_command(POSE, 1, 2, JOINTS) == (
        "InverseSolution(209.441025,-304.900299,382.443146,-172.807114,0.721561,117.323051,"
        "1,2,1,{106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039})"
    )


def test_builders_pad_to_six_decimals_and_never_use_exponents() -> None:
    text = wire.positive_solution_command([0, 1, 2, 3, 4, 1e-9], 0, 0)
    assert text == "PositiveSolution(0.000000,1.000000,2.000000,3.000000,4.000000,0.000000,0,0)"
    assert "e" not in text.replace("PositiveSolution", "")


@pytest.mark.parametrize(
    "joints",
    [JOINTS[:5], (*JOINTS, 0.0), (*JOINTS[:5], math.nan), (*JOINTS[:5], math.inf)],
)
def test_builders_reject_bad_joint_vectors(joints: tuple[float, ...]) -> None:
    with pytest.raises(ValueError, match=r"."):
        wire.positive_solution_command(joints, 0, 0)
    with pytest.raises(ValueError, match=r"."):
        wire.inverse_solution_command(joints, 0, 0, JOINTS)
    with pytest.raises(ValueError, match=r"."):
        wire.inverse_solution_command(POSE, 0, 0, joints)


@pytest.mark.parametrize(("user", "tool"), [(-1, 0), (0, -1), (10, 0), (0, 10)])
def test_builders_reject_frame_indices_outside_0_to_9(user: int, tool: int) -> None:
    with pytest.raises(ValueError, match=r"."):
        wire.positive_solution_command(JOINTS, user, tool)
    with pytest.raises(ValueError, match=r"."):
        wire.inverse_solution_command(POSE, user, tool, JOINTS)
