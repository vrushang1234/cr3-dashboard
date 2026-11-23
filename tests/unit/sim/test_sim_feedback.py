"""T1.2b criteria 8 and 10: feedback packets and the setters, checked with raw sockets."""

import math
import socket
import time
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path

import pytest

from backend.sim import FakeRobot, FakeRobotConfig
from backend.sim.kinematics import ArmModel, EulerConvention, Pose
from tests.conftest import FakeRobotFactory
from tests.support import (
    DEFAULT_JOINTS_DEG,
    PACKET_SIZE,
    TEST_VALUE,
    connect,
    exchange,
    pack_packet,
    read_packets,
    unpack_packet,
    wait_until,
)

URDF = Path(__file__).resolve().parents[3] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
Packet = dict[str, int | float | tuple[int | float, ...]]


@pytest.fixture(scope="module")
def model() -> ArmModel:
    return ArmModel.from_urdf(URDF)


@pytest.fixture
def feed(fake_robot: FakeRobot) -> socket.socket:
    sock = connect(fake_robot.host, fake_robot.feedback_port)
    yield sock
    sock.close()


def next_packet_where(
    sock: socket.socket, predicate: Callable[[Packet], bool], limit: int = 400
) -> Packet:
    """Read packets until one satisfies `predicate` (the first built after a change)."""
    for _ in range(limit):
        packet = unpack_packet(read_packets(sock, 1)[0])
        if predicate(packet):
            return packet
    raise AssertionError("no packet showed the expected change")


def first_packet(sock: socket.socket) -> Packet:
    return unpack_packet(read_packets(sock, 1)[0])


# -- stream properties -------------------------------------------------------------------------


def test_packets_are_1440_bytes_valid_and_aligned(feed: socket.socket) -> None:
    for data in read_packets(feed, 50):
        assert len(data) == PACKET_SIZE
        packet = unpack_packet(data)
        assert packet["message_size"] == 1440
        assert packet["test_value"] == TEST_VALUE
        assert data[48:56] == bytes.fromhex("efcdab8967452301")


@pytest.mark.serial  # a: a rate: 125 packets a second within 3
def test_rate_is_125_per_second_within_3(feed: socket.socket) -> None:
    read_packets(feed, 1)
    start = time.perf_counter()
    count = 0
    while time.perf_counter() - start < 2.0:
        count += len(read_packets(feed, 1))
    elapsed = time.perf_counter() - start
    assert abs(count / elapsed - 125.0) <= 3.0


def test_consecutive_timestamps_differ_by_exactly_8(feed: socket.socket) -> None:
    stamps = [unpack_packet(p)["timestamp_ms"] for p in read_packets(feed, 200)]
    assert {b - a for a, b in pairwise(stamps)} == {8}  # type: ignore[operator]


def test_timestamp_starts_at_the_configured_clock(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory(FakeRobotConfig(clock_start_ms=1_700_000_000_000))
    with connect(robot.host, robot.feedback_port) as sock:
        stamps = [unpack_packet(p)["timestamp_ms"] for p in read_packets(sock, 20)]
    assert stamps[0] >= 1_700_000_000_000
    assert all(b - a == 8 for a, b in pairwise(stamps))  # type: ignore[operator]
    assert stamps[0] % 8 == 0


def test_default_clock_is_the_host_unix_time(feed: socket.socket) -> None:
    stamp = first_packet(feed)["timestamp_ms"]
    assert abs(stamp - time.time_ns() // 1_000_000) < 60_000  # type: ignore[operator]


def test_period_is_configurable(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory(FakeRobotConfig(feedback_period_s=0.016))
    with connect(robot.host, robot.feedback_port) as sock:
        stamps = [unpack_packet(p)["timestamp_ms"] for p in read_packets(sock, 10)]
    assert {b - a for a, b in pairwise(stamps)} == {16}  # type: ignore[operator]


def test_a_new_connection_does_not_get_a_backlog(fake_robot: FakeRobot) -> None:
    with connect(fake_robot.host, fake_robot.feedback_port) as first:
        seen = [unpack_packet(p)["timestamp_ms"] for p in read_packets(first, 60)]
        # the first connection has been served for about 0.5 s; a second one starts "now"
        with connect(fake_robot.host, fake_robot.feedback_port) as second:
            stamp_b = unpack_packet(read_packets(second, 1)[0])["timestamp_ms"]
    assert stamp_b >= seen[-1]  # type: ignore[operator]


# -- contents (section 5) ----------------------------------------------------------------------


def test_every_field_of_a_default_packet(feed: socket.socket, model: ArmModel) -> None:
    data = read_packets(feed, 3)[2]
    got = unpack_packet(data)
    pose = got["tool_vector_actual"]
    assert pose == pytest.approx(model.fk(DEFAULT_JOINTS_DEG).as_tuple(), abs=1e-9)
    quaternion = got["actual_quaternion"]
    assert quaternion == pytest.approx(model.fk_quaternion(DEFAULT_JOINTS_DEG), abs=1e-12)
    assert math.isclose(math.hypot(*quaternion), 1.0, abs_tol=1e-9)
    assert got["target_quaternion"] == quaternion
    assert got["tool_vector_target"] == pose
    expected = pack_packet(
        {
            "timestamp_ms": got["timestamp_ms"],
            "robot_mode": 4,
            "speed_scaling": 50.0,
            "v_main": 24.0,
            "v_robot": 48.0,
            "i_robot": 1.0,
            "q_target_deg": DEFAULT_JOINTS_DEG,
            "q_actual_deg": DEFAULT_JOINTS_DEG,
            "tool_vector_actual": pose,
            "tool_vector_target": pose,
            "motor_temperatures": (35.0,) * 6,
            "joint_modes": (8.0,) * 6,
            "v_actual": (48.0,) * 6,
            "hand_type": (1, 1, -1, 1),
            "run_queued_cmd": 1,
            "velocity_ratio": 51,
            "acceleration_ratio": 52,
            "jerk_ratio": 53,
            "xyz_velocity_ratio": 54,
            "r_velocity_ratio": 55,
            "xyz_acceleration_ratio": 56,
            "r_acceleration_ratio": 57,
            "xyz_jerk_ratio": 58,
            "r_jerk_ratio": 59,
            "robot_type": 3,
            "target_quaternion": quaternion,
            "actual_quaternion": quaternion,
        }
    )
    assert data == expected  # every other byte, padding included, is zero


def test_feedback_pose_equals_the_dashboard_pose(
    fake_robot: FakeRobot, feed: socket.socket
) -> None:
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        reply = exchange(sock, "GetPose()")
    dashboard = [float(x) for x in reply[3 : reply.index(b"}")].decode().split(",")]
    assert first_packet(feed)["tool_vector_actual"] == pytest.approx(dashboard, abs=5e-7)


def test_mode_and_status_bytes_follow_the_state(fake_robot: FakeRobot, feed: socket.socket) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    p = next_packet_where(feed, lambda p: p["enable_status"] == 1)
    assert (p["robot_mode"], p["brake_status"], p["error_status"], p["running_status"]) == (
        5,
        0x3F,
        0,
        0,
    )
    fake_robot.set_alarms(controller=[17])
    p = next_packet_where(feed, lambda p: p["error_status"] == 1)
    assert p["robot_mode"] == 9
    assert p["enable_status"] == 1
    fake_robot.set_alarms()
    fake_robot.set_power(powered=False, enabled=False)
    p = next_packet_where(feed, lambda p: p["robot_mode"] == 3)
    assert (p["enable_status"], p["brake_status"], p["error_status"]) == (0, 0, 0)
    fake_robot.set_power(powered=True, enabled=False)
    p = next_packet_where(feed, lambda p: p["robot_mode"] == 4)
    assert p["brake_status"] == 0


def test_servo_alarm_alone_gives_mode_9(fake_robot: FakeRobot, feed: socket.socket) -> None:
    fake_robot.set_alarms(servo={2: [5]})
    p = next_packet_where(feed, lambda p: p["robot_mode"] == 9)
    assert p["error_status"] == 1


def test_quaternion_can_be_unpopulated(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory(FakeRobotConfig(quaternion_populated=False))
    with connect(robot.host, robot.feedback_port) as sock:
        p = first_packet(sock)
    assert p["actual_quaternion"] == (0.0, 0.0, 0.0, 0.0)
    assert p["target_quaternion"] == (0.0, 0.0, 0.0, 0.0)
    assert p["tool_vector_actual"] != (0.0,) * 6


def test_robot_type_is_configurable(fake_robot_factory: FakeRobotFactory) -> None:
    robot = fake_robot_factory(FakeRobotConfig(robot_type=5, studio_speed_ratio=33.0))
    with connect(robot.host, robot.feedback_port) as sock:
        p = first_packet(sock)
    assert p["robot_type"] == 5
    assert p["speed_scaling"] == 33.0


def test_initial_power_flags_come_from_the_configuration(
    fake_robot_factory: FakeRobotFactory,
) -> None:
    robot = fake_robot_factory(FakeRobotConfig(initial_powered=True, initial_enabled=True))
    with connect(robot.host, robot.feedback_port) as sock:
        p = first_packet(sock)
    assert (p["robot_mode"], p["enable_status"], p["brake_status"]) == (5, 1, 0x3F)
    robot = fake_robot_factory(FakeRobotConfig(initial_powered=False))
    with connect(robot.host, robot.feedback_port) as sock:
        assert first_packet(sock)["robot_mode"] == 3


# -- setters (criterion 10) -------------------------------------------------------------------


def test_set_joints_shows_in_the_next_packet_and_on_the_dashboard(
    fake_robot: FakeRobot, feed: socket.socket, model: ArmModel
) -> None:
    joints = (10.0, 20.0, 30.0, 40.0, 50.0, 60.0)
    fake_robot.set_joints(joints)
    p = next_packet_where(feed, lambda p: p["q_actual_deg"][0] == 10.0)  # type: ignore[index]
    assert p["q_actual_deg"] == joints
    assert p["q_target_deg"] == joints
    assert p["tool_vector_actual"] == pytest.approx(model.fk(joints).as_tuple(), abs=1e-9)
    assert fake_robot.snapshot().joints_deg == joints
    assert fake_robot.snapshot().tool_pose == pytest.approx(model.fk(joints).as_tuple(), abs=1e-9)
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        assert exchange(sock, "GetAngle()").startswith(b"0,{10.000000,20.000000,30.000000,")


def test_joint_drift_moves_the_arm_and_reports_speeds(
    fake_robot: FakeRobot, feed: socket.socket
) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    fake_robot.set_joint_speeds((0, 0, 0, 0, 0, 10.0))
    p = next_packet_where(feed, lambda p: p["qd_actual_deg_s"][5] == 10.0)  # type: ignore[index]
    assert p["running_status"] == 1
    assert p["robot_mode"] == 7
    assert p["qd_target_deg_s"] == (0, 0, 0, 0, 0, 10.0)
    later = read_packets(feed, 26)  # 25 ticks of 8 ms = 0.2 s apart
    a = unpack_packet(later[0])["q_actual_deg"][5]  # type: ignore[index]
    b = unpack_packet(later[-1])["q_actual_deg"][5]  # type: ignore[index]
    assert b - a == pytest.approx(10.0 * 0.008 * 25, abs=1e-6)
    speed = unpack_packet(later[-1])["tcp_speed_actual"]
    assert any(abs(v) > 1e-6 for v in speed)  # type: ignore[union-attr]
    fake_robot.set_joint_speeds((0,) * 6)
    p = next_packet_where(feed, lambda p: p["qd_actual_deg_s"] == (0.0,) * 6)
    assert p["robot_mode"] == 5
    assert p["running_status"] == 0


def test_drift_stops_at_a_urdf_limit(fake_robot: FakeRobot, model: ArmModel) -> None:
    low, high = model.joint_limits_deg[0]
    fake_robot.set_joints((high - 0.5, 0, 0, 0, 0, 0))
    fake_robot.set_joint_speeds((200.0, 0, 0, 0, 0, 0))
    wait_until(lambda: fake_robot.snapshot().joint_speeds_deg_s[0] == 0.0, what="limit stop")
    assert fake_robot.snapshot().joints_deg[0] == pytest.approx(high, abs=1e-9)
    fake_robot.set_joints((low + 0.5, 0, 0, 0, 0, 0))
    fake_robot.set_joint_speeds((-200.0, 0, 0, 0, 0, 0))
    wait_until(lambda: fake_robot.snapshot().joint_speeds_deg_s[0] == 0.0, what="low limit stop")
    assert fake_robot.snapshot().joints_deg[0] == pytest.approx(low, abs=1e-9)


def test_digital_masks_payload_speed_ratio_and_frames(
    fake_robot: FakeRobot, feed: socket.socket, model: ArmModel
) -> None:
    fake_robot.set_digital_inputs(0x0201)
    fake_robot.set_digital_outputs(1 << 63)
    fake_robot.set_payload(1.5, 10.0, -20.0, 30.0)
    fake_robot.set_speed_ratio(77.0)
    tool = Pose(1.0, 2.0, 3.0, 4.0, 5.0, 6.0)
    user = Pose(100.0, 200.0, 300.0, 0.0, 0.0, 45.0)
    fake_robot.define_frame("tool", 3, tool)
    fake_robot.define_frame("user", 4, user)
    fake_robot.select_frames(user_index=4, tool_index=3)
    p = next_packet_where(feed, lambda p: p["user_index"] == 4 and p["digital_inputs"] == 0x0201)
    assert p["digital_outputs"] == 1 << 63
    assert (p["load_kg"], p["center_x_mm"], p["center_y_mm"], p["center_z_mm"]) == (
        1.5,
        10.0,
        -20.0,
        30.0,
    )
    assert p["speed_scaling"] == 77.0
    assert p["tool_index"] == 3
    assert p["user_frame"] == user.as_tuple()
    assert p["tool_frame"] == tool.as_tuple()
    expected = model.fk(DEFAULT_JOINTS_DEG, tool=tool, user=user)
    assert p["tool_vector_actual"] == pytest.approx(expected.as_tuple(), abs=1e-9)
    assert p["actual_quaternion"] == pytest.approx(
        model.fk_quaternion(DEFAULT_JOINTS_DEG, tool=tool, user=user), abs=1e-12
    )
    snap = fake_robot.snapshot()
    assert (snap.digital_inputs, snap.digital_outputs) == (0x0201, 1 << 63)
    assert snap.payload == (1.5, 10.0, -20.0, 30.0)
    assert snap.speed_ratio == 77.0
    assert (snap.user_index, snap.tool_index) == (4, 3)
    assert snap.tool_pose == pytest.approx(expected.as_tuple(), abs=1e-9)
    # the frame index 0 definition is all zeros
    fake_robot.select_frames(user_index=0, tool_index=0)
    p = next_packet_where(feed, lambda p: p["user_index"] == 0)
    assert p["user_frame"] == (0.0,) * 6
    assert p["tool_frame"] == (0.0,) * 6


def test_tcp_speed_is_zero_at_rest_and_follows_pose_changes(
    fake_robot: FakeRobot, feed: socket.socket
) -> None:
    first = unpack_packet(read_packets(feed, 1)[0])
    assert first["tcp_speed_actual"] == (0.0,) * 6
    assert first["tcp_speed_target"] == (0.0,) * 6
    fake_robot.set_joints((0.0, 0.0, 0.0, 0.0, 0.0, 0.0))
    spike = next_packet_where(feed, lambda p: any(abs(v) > 0 for v in p["tcp_speed_actual"]))  # type: ignore[union-attr]
    assert spike["tcp_speed_target"] == spike["tcp_speed_actual"]
    settled = unpack_packet(read_packets(feed, 5)[-1])
    assert settled["tcp_speed_actual"] == (0.0,) * 6


def test_snapshot_defaults(fake_robot: FakeRobot) -> None:
    snap = fake_robot.snapshot()
    assert snap.joints_deg == DEFAULT_JOINTS_DEG
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert (snap.powered, snap.enabled, snap.dragging) == (True, False, False)
    assert (snap.queue_running, snap.paused) == (True, False)
    assert snap.robot_mode == 4
    assert snap.controller_alarms == ()
    assert snap.servo_alarms == ((),) * 6
    assert snap.speed_ratio == 50.0
    assert snap.payload == (0.0, 0.0, 0.0, 0.0)
    assert (snap.digital_inputs, snap.digital_outputs) == (0, 0)
    assert (snap.user_index, snap.tool_index) == (0, 0)
    assert snap.unmodelled_commands == ()
    assert snap.packets_sent_total >= 0


def test_packets_sent_total_counts_what_connections_received(fake_robot: FakeRobot) -> None:
    before = fake_robot.snapshot().packets_sent_total
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        read_packets(sock, 10)
    assert fake_robot.snapshot().packets_sent_total >= before + 10


def test_set_alarms_replaces_and_clears(fake_robot: FakeRobot) -> None:
    fake_robot.set_alarms(controller=[1, 2], servo={1: [3], 6: [4]})
    snap = fake_robot.snapshot()
    assert snap.controller_alarms == (1, 2)
    assert snap.servo_alarms == ((3,), (), (), (), (), (4,))
    fake_robot.set_alarms(controller=[9])
    assert fake_robot.snapshot().controller_alarms == (9,)
    assert fake_robot.snapshot().servo_alarms == ((),) * 6
    fake_robot.set_alarms()
    assert fake_robot.snapshot().controller_alarms == ()
    assert fake_robot.snapshot().robot_mode == 4


def test_set_power_combinations(fake_robot: FakeRobot) -> None:
    fake_robot.set_power(powered=True, enabled=True)
    assert fake_robot.snapshot().robot_mode == 5
    fake_robot.set_power(powered=False, enabled=False)
    assert fake_robot.snapshot().robot_mode == 3


@pytest.mark.parametrize(
    "call",
    [
        lambda r: r.set_joints((0, 0, 0, 0, 0)),
        lambda r: r.set_joints((0, 0, 0, 0, 0, 0, 0)),
        lambda r: r.set_joints((400, 0, 0, 0, 0, 0)),
        lambda r: r.set_joints((0, 0, 170, 0, 0, 0)),
        lambda r: r.set_joints((0, 0, 0, 0, 0, math.nan)),
        lambda r: r.set_joints((0, 0, 0, 0, 0, math.inf)),
        lambda r: r.set_joint_speeds((1, 2, 3)),
        lambda r: r.set_joint_speeds((0, 0, 0, 0, 0, math.nan)),
        lambda r: r.set_power(powered=False, enabled=True),
        lambda r: r.set_alarms(servo={0: [1]}),
        lambda r: r.set_alarms(servo={7: [1]}),
        lambda r: r.set_digital_inputs(-1),
        lambda r: r.set_digital_inputs(2**64),
        lambda r: r.set_digital_outputs(-1),
        lambda r: r.define_frame("user", 0, Pose(0, 0, 0, 0, 0, 0)),
        lambda r: r.define_frame("tool", 0, Pose(0, 0, 0, 0, 0, 0)),
        lambda r: r.define_frame("user", 10, Pose(0, 0, 0, 0, 0, 0)),
        lambda r: r.define_frame("tool", -1, Pose(0, 0, 0, 0, 0, 0)),
        lambda r: r.select_frames(user_index=10, tool_index=0),
        lambda r: r.select_frames(user_index=0, tool_index=-1),
        lambda r: r.set_payload(math.nan, 0, 0, 0),
        lambda r: r.set_payload(-1.0, 0, 0, 0),
        lambda r: r.set_speed_ratio(-1.0),
        lambda r: r.set_speed_ratio(101.0),
        lambda r: r.set_speed_ratio(math.nan),
    ],
)
def test_invalid_setter_arguments_raise_value_error(
    fake_robot: FakeRobot, call: Callable[[FakeRobot], None]
) -> None:
    before = fake_robot.snapshot()
    with pytest.raises(ValueError, match=r"."):
        call(fake_robot)
    after = fake_robot.snapshot()
    assert after.joints_deg == before.joints_deg
    assert after.enabled == before.enabled
    assert after.speed_ratio == before.speed_ratio
    assert after.servo_alarms == before.servo_alarms


def test_zyx_convention_changes_reported_angles(fake_robot_factory: FakeRobotFactory) -> None:
    zyx = ArmModel.from_urdf(URDF, convention=EulerConvention.ZYX_FIXED)
    robot = fake_robot_factory(FakeRobotConfig(euler_convention=EulerConvention.ZYX_FIXED))
    with connect(robot.host, robot.feedback_port) as sock:
        p = first_packet(sock)
    assert p["tool_vector_actual"] == pytest.approx(zyx.fk(DEFAULT_JOINTS_DEG).as_tuple(), abs=1e-9)
