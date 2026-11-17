"""T1.2b criteria 7 and 13: PositiveSolution and InverseSolution against kinematics.py."""

import socket
import statistics
import time
from pathlib import Path

import numpy as np
import pytest

from backend.sim import FakeRobot, FakeRobotConfig
from backend.sim.kinematics import ArmModel, EulerConvention, NoSolution, Pose
from tests.conftest import FakeRobotFactory
from tests.support import DEFAULT_JOINTS_DEG, connect, exchange

URDF = Path(__file__).resolve().parents[3] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
TOOL = Pose(10.0, -20.0, 95.0, 5.0, -7.0, 12.0)
USER = Pose(300.0, 100.0, 50.0, 0.0, 0.0, 30.0)
Q = DEFAULT_JOINTS_DEG


def fmt(values: tuple[float, ...]) -> str:
    return ",".join(("0.000000" if f"{v:.6f}" == "-0.000000" else f"{v:.6f}") for v in values)


def body(reply: bytes) -> list[float]:
    assert reply.startswith(b"0,{"), reply
    return [float(x) for x in reply[3 : reply.index(b"}")].decode("ascii").split(",")]


@pytest.fixture(scope="module")
def model() -> ArmModel:
    return ArmModel.from_urdf(URDF)


@pytest.fixture
def robot(fake_robot: FakeRobot) -> FakeRobot:
    fake_robot.define_frame("tool", 1, TOOL)
    fake_robot.define_frame("user", 2, USER)
    return fake_robot


@pytest.fixture
def dash(robot: FakeRobot) -> socket.socket:
    sock = connect(robot.host, robot.dashboard_port)
    yield sock
    sock.close()


def ps(q: tuple[float, ...], user: int, tool: int) -> str:
    return f"PositiveSolution({fmt(q)},{user},{tool})"


def is_cmd(pose: Pose, user: int, tool: int, near: tuple[float, ...] | None) -> str:
    base = f"InverseSolution({fmt(pose.as_tuple())},{user},{tool}"
    return base + (f",1,{{{fmt(near)}}})" if near is not None else ")")


def test_positive_solution_matches_the_model_for_every_frame_pair(
    dash: socket.socket, model: ArmModel
) -> None:
    other = (10.0, -20.0, 30.0, 40.0, 50.0, 60.0)
    for q in (Q, other):
        for user, tool, u, t in (
            (0, 0, None, None),
            (0, 1, None, TOOL),
            (2, 0, USER, None),
            (2, 1, USER, TOOL),
        ):
            expected = model.fk(q, tool=t, user=u).as_tuple()
            reply = exchange(dash, ps(q, user, tool))
            assert reply == f"0,{{{fmt(expected)}}},{ps(q, user, tool)};".encode("ascii")


def test_get_pose_uses_active_and_named_frames(
    robot: FakeRobot, dash: socket.socket, model: ArmModel
) -> None:
    flange = fmt(model.fk(Q).as_tuple())
    assert exchange(dash, "GetPose()") == f"0,{{{flange}}},GetPose();".encode("ascii")
    named = fmt(model.fk(Q, tool=TOOL, user=USER).as_tuple())
    assert exchange(dash, "GetPose(User=2,Tool=1)") == (
        f"0,{{{named}}},GetPose(User=2,Tool=1);".encode("ascii")
    )
    only_tool = fmt(model.fk(Q, tool=TOOL).as_tuple())
    assert exchange(dash, "GetPose(Tool=1)") == f"0,{{{only_tool}}},GetPose(Tool=1);".encode(
        "ascii"
    )
    robot.select_frames(user_index=2, tool_index=1)
    assert exchange(dash, "GetPose()") == f"0,{{{named}}},GetPose();".encode("ascii")
    assert exchange(dash, "GetPose(User=0)") == (
        f"0,{{{only_tool}}},GetPose(User=0);".encode("ascii")
    )


def test_undefined_frame_indices_are_identity(dash: socket.socket, model: ArmModel) -> None:
    flange = fmt(model.fk(Q).as_tuple())
    assert exchange(dash, ps(Q, 7, 9)).split(b"},")[0] == f"0,{{{flange}".encode("ascii")


def test_orientation_convention_comes_from_the_configuration(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    zyx = ArmModel.from_urdf(URDF, convention=EulerConvention.ZYX_FIXED)
    robot = fake_robot_factory(FakeRobotConfig(euler_convention=EulerConvention.ZYX_FIXED))
    with connect(robot.host, robot.dashboard_port) as sock:
        expected = fmt(zyx.fk(Q).as_tuple())
        assert exchange(sock, "GetPose()") == f"0,{{{expected}}},GetPose();".encode("ascii")


def test_inverse_solution_round_trips_in_every_frame(dash: socket.socket, model: ArmModel) -> None:
    near = tuple(q + 1.5 for q in Q)
    for user, tool, u, t in ((0, 0, None, None), (2, 1, USER, TOOL), (0, 1, None, TOOL)):
        pose = model.fk(Q, tool=t, user=u)
        reply = exchange(dash, is_cmd(pose, user, tool, near))
        solution = body(reply)
        assert max(abs(a - b) for a, b in zip(solution, Q, strict=True)) < 1e-4
        expected = model.ik(
            Pose(*[float(f"{v:.6f}") for v in pose.as_tuple()]), near, tool=t, user=u
        )
        assert solution == pytest.approx(expected, abs=2e-6)


def test_inverse_solution_with_eight_and_nine_arguments_seeds_from_the_current_joints(
    dash: socket.socket, model: ArmModel
) -> None:
    pose = model.fk(Q)
    for command in (
        f"InverseSolution({fmt(pose.as_tuple())},0,0)",
        f"InverseSolution({fmt(pose.as_tuple())},0,0,0)",
        f"InverseSolution({fmt(pose.as_tuple())},0,0,0,{{{fmt((9, 9, 9, 9, 9, 9))}}})",
    ):
        assert max(abs(a - b) for a, b in zip(body(exchange(dash, command)), Q, strict=True)) < 1e-4


def test_inverse_solution_uses_joint_near_as_its_seed(
    robot: FakeRobot, dash: socket.socket, model: ArmModel
) -> None:
    # From this seed the model finds no solution; from the true joints it does. So the reply
    # shows which seed the fake robot used.
    bad_seed = (106.0, 2.9, 68.0, 196.0, 96.0, -102.0)
    pose = Pose(*[float(f"{v:.6f}") for v in model.fk(Q).as_tuple()])
    with pytest.raises(NoSolution):
        model.ik(pose, bad_seed)
    robot.set_joints(bad_seed)
    # isJointNear absent: the seed is the (bad) current joints
    assert exchange(dash, is_cmd(pose, 0, 0, None)).startswith(b"-1,{},")
    # isJointNear = 0 with a JointNear: still the current joints
    zero = f"InverseSolution({fmt(pose.as_tuple())},0,0,0,{{{fmt(Q)}}})"
    assert exchange(dash, zero).startswith(b"-1,{},")
    # isJointNear = 1: JointNear is the seed
    assert (
        max(abs(a - b) for a, b in zip(body(exchange(dash, is_cmd(pose, 0, 0, Q))), Q, strict=True))
        < 1e-4
    )
    # and the other way round
    robot.set_joints(Q)
    assert exchange(dash, is_cmd(pose, 0, 0, bad_seed)).startswith(b"-1,{},")
    assert body(exchange(dash, is_cmd(pose, 0, 0, None)))


def test_unreachable_pose_is_error_minus_one_without_an_alarm(
    robot: FakeRobot, dash: socket.socket
) -> None:
    far = Pose(2000.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    command = is_cmd(far, 0, 0, Q)
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")
    assert robot.snapshot().controller_alarms == ()
    assert robot.snapshot().robot_mode == 4


def test_inverse_solution_for_small_moves_answers_in_under_5_ms_median(
    dash: socket.socket, model: ArmModel
) -> None:
    rng = np.random.default_rng(7)
    commands = []
    for _ in range(200):
        target = tuple(float(q + d) for q, d in zip(Q, rng.uniform(-4.0, 4.0, 6), strict=True))
        commands.append(is_cmd(model.fk(target), 0, 0, Q))
    exchange(dash, commands[0])  # warm up
    times = []
    for command in commands:
        start = time.perf_counter()
        reply = exchange(dash, command)
        times.append(time.perf_counter() - start)
        assert reply.startswith(b"0,{")
    assert statistics.median(times) < 0.005
