"""T5.5 (9.2): the kinematics failure modes of the fake robot, over raw sockets."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from backend.sim import FakeRobot, FakeRobotConfig, IkFailureMode
from backend.sim.control import ControlError, handle_request
from backend.sim.kinematics import ArmModel, Pose, quaternion_to_matrix
from tests.conftest import FakeRobotFactory
from tests.support import DEFAULT_JOINTS_DEG, connect, exchange, read_packets, unpack_packet

URDF = Path(__file__).resolve().parents[3] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
Q = DEFAULT_JOINTS_DEG


@pytest.fixture(scope="module")
def model() -> ArmModel:
    return ArmModel.from_urdf(URDF)


@pytest.fixture
def dash(fake_robot: FakeRobot) -> Iterator[socket.socket]:
    sock = connect(fake_robot.host, fake_robot.dashboard_port)
    yield sock
    sock.close()


def fmt(values: tuple[float, ...]) -> str:
    return ",".join(f"{v:.6f}" for v in values)


def pose_of(model: ArmModel, joints: tuple[float, ...] = Q) -> Pose:
    return model.fk(joints)


def ik_command(pose: Pose) -> str:
    return f"InverseSolution({fmt(pose.as_tuple())},0,0)"


def solution(reply: bytes) -> list[float]:
    assert reply.startswith(b"0,{"), reply
    return [float(x) for x in reply[3 : reply.index(b"}")].decode("ascii").split(",")]


# -- fk_fail_always -------------------------------------------------------------------------------


def test_fk_fail_always_answers_minus_one(fake_robot: FakeRobot, dash: socket.socket) -> None:
    command = f"PositiveSolution({fmt(Q)},0,0)"
    assert exchange(dash, command).startswith(b"0,{")
    fake_robot.faults.fk_fail_always = True
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")
    # an invalid command is still rejected by the argument rules first
    assert exchange(dash, "PositiveSolution(1,2,3)") == b"-20000,{},PositiveSolution(1,2,3);"
    fake_robot.faults.fk_fail_always = False
    assert exchange(dash, command).startswith(b"0,{")
    # InverseSolution is not affected
    fake_robot.faults.fk_fail_always = True
    assert exchange(dash, "GetPose()").startswith(b"0,{")


# -- ik_jump_after_calls / ik_jump_deg ------------------------------------------------------------


def test_ik_jump_shifts_j4_from_the_nth_call_on(
    fake_robot: FakeRobot, dash: socket.socket, model: ArmModel
) -> None:
    command = ik_command(pose_of(model))
    baseline = solution(exchange(dash, command))
    fake_robot.faults.ik_jump_after_calls = 3
    results = [solution(exchange(dash, command)) for _ in range(5)]  # calls 1 to 5 since set
    for call, result in enumerate(results, 1):
        want = list(baseline)
        if call >= 3:
            want[3] += 20.0
        assert result == pytest.approx(want, abs=1e-5), f"call {call}"
    # a custom jump; setting the fault again restarts the count
    fake_robot.faults.ik_jump_deg = -35.0
    fake_robot.faults.ik_jump_after_calls = 1
    assert solution(exchange(dash, command))[3] == pytest.approx(baseline[3] - 35.0, abs=1e-5)
    fake_robot.faults.ik_jump_after_calls = None
    assert solution(exchange(dash, command)) == pytest.approx(baseline, abs=1e-5)


def test_ik_jump_counts_failed_calls_and_leaves_the_failure_alone(
    fake_robot: FakeRobot, dash: socket.socket, model: ArmModel
) -> None:
    command = ik_command(pose_of(model))
    fake_robot.faults.ik_jump_after_calls = 2
    fake_robot.faults.ik_fail_after_calls = 1  # restarts its own count
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")  # call 1 fails
    fake_robot.faults.ik_fail_after_calls = None
    assert solution(exchange(dash, command))[3] == pytest.approx(
        solution_baseline(model)[3] + 20.0, abs=1e-5
    )  # call 2 jumps


def solution_baseline(model: ArmModel) -> list[float]:
    return list(model.ik(pose_of(model), Q))


# -- ik_other_alarm -------------------------------------------------------------------------------


@pytest.mark.parametrize(("other", "alarms"), [(None, (17,)), (18, (18,)), (23, (23,)), (0, (0,))])
def test_ik_other_alarm_replaces_17_with_error_and_alarm(
    fake_robot: FakeRobot,
    dash: socket.socket,
    model: ArmModel,
    other: int | None,
    alarms: tuple[int, ...],
) -> None:
    fake_robot.faults.ik_fail_always = True
    fake_robot.faults.ik_failure = IkFailureMode.ERROR_AND_ALARM
    fake_robot.faults.ik_other_alarm = other
    command = ik_command(pose_of(model))
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")
    assert fake_robot.snapshot().controller_alarms == alarms
    assert fake_robot.snapshot().robot_mode == 9


def test_ik_other_alarm_is_unused_with_error_only(
    fake_robot: FakeRobot, dash: socket.socket, model: ArmModel
) -> None:
    fake_robot.faults.ik_fail_always = True
    fake_robot.faults.ik_other_alarm = 18
    exchange(dash, ik_command(pose_of(model)))
    assert fake_robot.snapshot().controller_alarms == ()


# -- quaternion_offset_deg ------------------------------------------------------------------------


def latest_packet(robot: FakeRobot) -> dict[str, object]:
    with connect(robot.host, robot.feedback_port) as feedback:
        return unpack_packet(read_packets(feedback, 3)[-1])  # type: ignore[return-value]


def rotation_z(angle_deg: float) -> np.ndarray:
    a = np.radians(angle_deg)
    return np.array([[np.cos(a), -np.sin(a), 0.0], [np.sin(a), np.cos(a), 0.0], [0.0, 0.0, 1.0]])


@pytest.mark.parametrize("offset", [0.0, 15.0, -40.0, 90.0, 180.0])
def test_quaternion_offset_turns_both_quaternions_about_the_tool_z_axis(
    fake_robot_factory: FakeRobotFactory, model: ArmModel, offset: float
) -> None:
    tool = Pose(10.0, -20.0, 95.0, 5.0, -7.0, 12.0)
    robot = fake_robot_factory()
    robot.define_frame("tool", 1, tool)
    robot.select_frames(user_index=0, tool_index=1)
    base = latest_packet(robot)
    robot.faults.quaternion_offset_deg = offset
    turned = latest_packet(robot)
    for name in ("target_quaternion", "actual_quaternion"):
        r_base = quaternion_to_matrix(base[name])  # type: ignore[arg-type]
        r_turned = quaternion_to_matrix(turned[name])  # type: ignore[arg-type]
        # R_turned = R_base * Rz: the turn is about the tool's own z axis
        assert r_base.T @ r_turned == pytest.approx(rotation_z(offset), abs=1e-9)
        q = np.array(turned[name])
        assert np.linalg.norm(q) == pytest.approx(1.0, abs=1e-9)
        assert q[0] >= 0.0
    # nothing else in the packet changes: poses are not touched
    assert turned["tool_vector_actual"] == base["tool_vector_actual"]
    assert robot.snapshot().tool_pose == pytest.approx(
        model.fk(Q, tool=tool).as_tuple(),
        abs=1e-6,  # type: ignore[arg-type]
    )


def test_quaternion_offset_leaves_an_unpopulated_quaternion_at_zero(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(quaternion_populated=False))
    robot.faults.quaternion_offset_deg = 30.0
    packet = latest_packet(robot)
    assert packet["target_quaternion"] == (0.0,) * 4
    assert packet["actual_quaternion"] == (0.0,) * 4


def test_the_offset_follows_the_arm_as_it_moves(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory()
    robot.faults.quaternion_offset_deg = 25.0
    moved = (*Q[:5], Q[5] + 10.0)
    robot.set_joints(moved)
    turned = latest_packet(robot)
    robot.faults.quaternion_offset_deg = 0.0
    plain = latest_packet(robot)
    assert quaternion_to_matrix(plain["actual_quaternion"]).T @ quaternion_to_matrix(  # type: ignore[arg-type]
        turned["actual_quaternion"]  # type: ignore[arg-type]
    ) == pytest.approx(rotation_z(25.0), abs=1e-9)


# -- reachable through set_fault ------------------------------------------------------------------


def test_every_kinematics_fault_is_reachable_through_set_fault(fake_robot: FakeRobot) -> None:
    values: dict[str, object] = {
        "fk_fail_always": True,
        "ik_jump_after_calls": 2,
        "ik_jump_deg": -12.5,
        "ik_other_alarm": 23,
        "quaternion_offset_deg": 7,
    }
    for name, value in values.items():
        handle_request(fake_robot, "set_fault", {"name": name, "value": value})
    faults = fake_robot.faults
    assert faults.fk_fail_always is True
    assert faults.ik_jump_after_calls == 2
    assert faults.ik_jump_deg == -12.5
    assert faults.ik_other_alarm == 23
    assert faults.quaternion_offset_deg == 7.0
    handle_request(fake_robot, "set_fault", {"name": "ik_other_alarm", "value": None})
    assert faults.ik_other_alarm is None
    with pytest.raises(ControlError):
        handle_request(fake_robot, "set_fault", {"name": "ik_jump_deg", "value": "big"})
    faults.reset()
    assert (faults.fk_fail_always, faults.ik_jump_after_calls, faults.ik_jump_deg) == (
        False,
        None,
        20.0,
    )
    assert (faults.ik_other_alarm, faults.quaternion_offset_deg) == (None, 0.0)
