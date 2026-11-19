"""T5.5 (9.1): the fake robot's ServoJ follower, over raw sockets.

Each rule and fault of `docs/tasks/M5-phase3-motion.md` section 9.1 is driven on the motion port;
what the follower did is read back from the snapshot and the feedback stream.
"""

from __future__ import annotations

import itertools
import json
import math
import socket
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from backend.sim import FakeRobot, FakeRobotConfig, ServoJReply
from backend.sim.control import ControlError, handle_request
from backend.sim.kinematics import ArmModel
from tests.conftest import FakeRobotFactory
from tests.support import (
    DEFAULT_JOINTS_DEG,
    connect,
    exchange,
    read_packets,
    unpack_packet,
    wait_until,
)

URDF = Path(__file__).resolve().parents[3] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
Q = DEFAULT_JOINTS_DEG
FEEDBACK_PERIOD_S = 0.008


def servoj(
    joints: Sequence[float],
    *,
    t: float | None = 0.1,
    lookahead: float | None = None,
    gain: float | None = None,
) -> str:
    parts = [f"{v:.6f}" for v in joints]
    if t is not None:
        parts.append(f"t={t:.3f}")
    if lookahead is not None:
        parts.append(f"lookahead_time={lookahead:.1f}")
    if gain is not None:
        parts.append(f"gain={gain:.1f}")
    return f"ServoJ({','.join(parts)})"


def shifted(joint: int, delta_deg: float) -> tuple[float, ...]:
    """The initial joints with joint `joint` (1 to 6) moved by `delta_deg`."""
    out = list(Q)
    out[joint - 1] += delta_deg
    return tuple(out)


@pytest.fixture
def make(fake_robot_factory: FakeRobotFactory) -> Callable[..., FakeRobot]:
    def build(**config: object) -> FakeRobot:
        config.setdefault("initial_enabled", True)
        return fake_robot_factory(FakeRobotConfig(**config))  # type: ignore[arg-type]

    return build


@pytest.fixture
def motion_of() -> Iterator[Callable[[FakeRobot], socket.socket]]:
    socks: list[socket.socket] = []

    def open_one(robot: FakeRobot) -> socket.socket:
        sock = connect(robot.host, robot.motion_port)
        socks.append(sock)
        return sock

    yield open_one
    for sock in socks:
        sock.close()


def dash_exchange(robot: FakeRobot, command: str) -> bytes:
    with connect(robot.host, robot.dashboard_port) as sock:
        return exchange(sock, command)


def send_and_wait(robot: FakeRobot, sock: socket.socket, command: str) -> None:
    """Send one ServoJ and wait until the robot has recorded it."""
    before = robot.snapshot().servoj_total
    sock.sendall(command.encode("ascii"))
    wait_until(lambda: robot.snapshot().servoj_total > before, 2.0, "ServoJ recorded")


def reply_of(sock: socket.socket, command: str) -> bytes:
    return exchange(sock, command)


def silent(sock: socket.socket, seconds: float = 0.25) -> bool:
    sock.settimeout(seconds)
    try:
        sock.recv(100)
    except TimeoutError:
        return True
    return False


# -- parsing (step 1) -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "error"),
    [
        ("ServoJ()", -20000),
        ("ServoJ(1,2,3,4,5)", -20000),
        ("ServoJ(1,2,3,4,5,6,0.1,50,500,1)", -20000),
        ("ServoJ(1,2,3,x,5,6)", -30004),
        ("ServoJ(1,2,3,4,5,6.5.5)", -30006),
        ("ServoJ(1,2,3,4,5,6,abc)", -30007),
        ("ServoJ(1,2,3,4,5,6,t=abc)", -30007),
        ("ServoJ(1,2,3,4,5,6,t=0.1,lookahead_time=x)", -30008),
        ("ServoJ(1,2,3,4,5,6,t=0.1,lookahead_time=50,gain=)", -30009),
        ("ServoJ(1,2,3,4,5,6,speed=0.1)", -30007),
        ("ServoJ(1,2,3,4,5,6,t=0.1,t=0.2)", -30008),
        ("ServoJ(1,2,3,4,5,6,0.1,t=0.2)", -30008),
        ("ServoJ(1,2,3,4,5,6,t=0.019)", -40007),
        ("ServoJ(1,2,3,4,5,6,t=3600.5)", -40007),
        ("ServoJ(1,2,3,4,5,6,0.1,19.9)", -40008),
        ("ServoJ(1,2,3,4,5,6,0.1,100.1)", -40008),
        ("ServoJ(1,2,3,4,5,6,0.1,50,199.9)", -40009),
        ("ServoJ(1,2,3,4,5,6,0.1,50,1000.1)", -40009),
        ("ServoJ(1,2,3,4,5,6,gain=1e999)", -40007),
    ],
)
def test_bad_commands_are_answered_with_their_error_and_change_nothing(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    command: str,
    error: int,
) -> None:
    robot = make()
    robot.faults.servoj_reply = ServoJReply.OK
    sock = motion_of(robot)
    assert reply_of(sock, command) == f"{error},{{}},{command};".encode("ascii")
    snap = robot.snapshot()
    assert snap.servo_target_deg is None
    assert snap.joints_deg == Q
    assert snap.servoj_total == 1
    assert snap.servoj_accepted_total == 0
    assert snap.last_servoj_outcome == "rejected"
    assert snap.controller_alarms == ()


def test_error_replies_of_the_parser_are_sent_only_with_reply_ok(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    sock.sendall(b"ServoJ(1,2,3)")
    wait_until(lambda: robot.snapshot().servoj_total == 1, 2.0, "recorded")
    assert silent(sock)
    assert robot.snapshot().servo_target_deg is None


@pytest.mark.parametrize(
    "command",
    [
        servoj(shifted(1, 0.5), t=None),
        servoj(shifted(1, 0.5), t=0.1, lookahead=50.0, gain=500.0),
        "ServoJ(106.575073,2.879166,68.326088,16.651398,-96.545937,78.707039,0.1,50.0,500.0)",
        "ServoJ(106.575073,2.879166,68.326088,16.651398,-96.545937,78.707039,0.1)",
        (
            "ServoJ(106.575073,2.879166,68.326088,16.651398,-96.545937,78.707039,"
            "gain=500.0,t=0.1,lookahead_time=50.0)"
        ),
        "ServoJ(106.575073,2.879166,68.326088,16.651398,-96.545937,78.707039,gain=1000)",
        "ServoJ( 106.575073 , 2.879166,68.326088,16.651398,-96.545937,78.707039 , t = 0.02 )",
        "servoj(106.575073,2.879166,68.326088,16.651398,-96.545937,78.707039)",
    ],
)
def test_positional_named_and_defaulted_parameters_are_accepted(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    command: str,
) -> None:
    robot = make()
    robot.faults.servoj_reply = ServoJReply.OK
    sock = motion_of(robot)
    assert reply_of(sock, command) == f"0,{{}},{command};".encode("ascii")
    snap = robot.snapshot()
    assert snap.servo_target_deg == pytest.approx(shifted(1, 0.5), abs=1e-9)
    assert snap.servoj_accepted_total == 1
    assert snap.last_servoj_outcome == "accepted"


# -- step 2: ignored ------------------------------------------------------------------------------


def _ignored_cases() -> list[tuple[str, Callable[[FakeRobot], None], dict[str, object]]]:
    def alarm(robot: FakeRobot) -> None:
        robot.set_alarms([99])

    def servo_alarm(robot: FakeRobot) -> None:
        robot.set_alarms([], {3: [1]})

    def clear_error(robot: FakeRobot) -> None:
        assert dash_exchange(robot, "ClearError()") == b"0,{},ClearError();"
        assert robot.snapshot().enabled is True  # still enabled, but not "since the ClearError"

    def queue_stopped(robot: FakeRobot) -> None:
        robot.set_queue(running=False, paused=False)

    def dragging(robot: FakeRobot) -> None:
        with robot._state.lock:
            robot._state.dragging = True

    def disabled(robot: FakeRobot) -> None:
        robot.set_power(powered=True, enabled=False)

    def powered_off(robot: FakeRobot) -> None:
        robot.set_power(powered=False, enabled=False)

    return [
        ("disabled", disabled, {}),
        ("powered_off", powered_off, {}),
        ("controller_alarm", alarm, {}),
        ("servo_alarm", servo_alarm, {}),
        ("after_clear_error", clear_error, {}),
        ("queue_stopped", queue_stopped, {}),
        ("dragging", dragging, {}),
    ]


@pytest.mark.parametrize(
    "arrange",
    [c[1] for c in _ignored_cases()],
    ids=[c[0] for c in _ignored_cases()],
)
@pytest.mark.parametrize("reply", [ServoJReply.NONE, ServoJReply.OK])
def test_servoj_is_ignored_unless_the_arm_may_move(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    arrange: Callable[[FakeRobot], None],
    reply: ServoJReply,
) -> None:
    robot = make()
    robot.faults.servoj_reply = reply
    arrange(robot)
    sock = motion_of(robot)
    command = servoj(shifted(1, 0.5))
    if reply is ServoJReply.OK:
        assert reply_of(sock, command) == f"0,{{}},{command};".encode("ascii")  # ignored: OK
    else:
        send_and_wait(robot, sock, command)
        assert silent(sock, 0.1)
    time.sleep(0.1)
    snap = robot.snapshot()
    assert snap.servo_target_deg is None
    assert snap.joints_deg == Q
    assert snap.servoj_ignored_total == 1
    assert snap.servoj_accepted_total == 0
    assert snap.last_servoj_outcome == "ignored"


def test_servoj_takes_effect_after_enable_robot_and_again_after_a_new_enable_following_clear_error(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make(initial_enabled=False, time_scale=50.0)
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, 0.5)))
    assert robot.snapshot().servoj_ignored_total == 1  # not enabled yet
    assert dash_exchange(robot, "EnableRobot()") == b"0,{},EnableRobot();"
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    send_and_wait(robot, sock, servoj(shifted(1, 0.5)))
    assert robot.snapshot().servo_target_deg is not None
    dash_exchange(robot, "ClearError()")
    robot.set_joints(Q)
    send_and_wait(robot, sock, servoj(shifted(1, 0.5)))
    snap = robot.snapshot()
    assert snap.servoj_ignored_total == 2  # enabled, but not since the ClearError
    assert dash_exchange(robot, "EnableRobot()") == b"0,{},EnableRobot();"
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled again")
    send_and_wait(robot, sock, servoj(shifted(1, 0.5)))
    assert robot.snapshot().servoj_accepted_total == 2


# -- step 3: overspeed ----------------------------------------------------------------------------


@pytest.mark.parametrize("joint", [1, 2, 3, 4, 5, 6])
def test_overspeed_raises_the_joint_alarm_and_stops_the_arm(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket], joint: int
) -> None:
    robot = make()
    robot.faults.servoj_reply = ServoJReply.OK
    sock = motion_of(robot)
    command = servoj(shifted(joint, 18.5), t=0.1)  # 185 deg/s against a limit of 180
    assert reply_of(sock, command) == f"0,{{}},{command};".encode("ascii")  # not an error reply
    snap = robot.snapshot()
    assert snap.controller_alarms == (48 + joint - 1,)
    assert snap.robot_mode == 9
    assert snap.servo_target_deg is None
    assert snap.joints_deg == Q
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.last_servoj_outcome == "overspeed"
    # with an alarm active, later commands are ignored
    reply_of(sock, servoj(shifted(joint, 0.5)))
    assert robot.snapshot().servo_target_deg is None


def test_overspeed_names_the_first_joint_over_the_limit_and_the_limit_is_exclusive(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(3, 17.9), t=0.1))  # 179 deg/s: fine
    assert robot.snapshot().servo_target_deg is not None
    assert robot.snapshot().controller_alarms == ()
    target = list(Q)
    target[4] += 9.0  # 90 deg/s at t=0.05... use t=0.04: 225 deg/s
    target[1] -= 9.5  # 237 deg/s: the lower joint number is named first
    send_and_wait(robot, sock, servoj(target, t=0.04))
    assert robot.snapshot().controller_alarms == (49,)


def test_servo_speed_limit_is_configurable(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make(servo_speed_limit_deg_s=50.0)
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(2, 6.0), t=0.1))  # 60 deg/s
    assert robot.snapshot().controller_alarms == (49,)


# -- step 5: replies ------------------------------------------------------------------------------


def test_no_reply_by_default_and_the_exact_echo_with_ok(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    command = servoj(shifted(1, 0.1))
    send_and_wait(robot, sock, command)
    assert silent(sock, 0.2)
    robot.faults.servoj_reply = ServoJReply.OK
    assert reply_of(sock, command) == f"0,{{}},{command};".encode("ascii")


def test_servoj_reply_can_be_set_over_the_control_line_names(
    make: Callable[..., FakeRobot],
) -> None:
    robot = make()
    handle_request(robot, "set_fault", {"name": "servoj_reply", "value": "ok"})
    assert robot.faults.servoj_reply is ServoJReply.OK
    with pytest.raises(ControlError):
        handle_request(robot, "set_fault", {"name": "servoj_reply", "value": "maybe"})


def test_servoj_error_after_answers_the_nth_and_every_later_one_with_minus_one(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    robot.faults.servoj_error_after = 3  # servoj_reply stays NONE
    for k in (1, 2):
        send_and_wait(robot, sock, servoj(shifted(1, 0.1 * k)))
    assert silent(sock, 0.1)
    third = servoj(shifted(1, 0.9))
    assert reply_of(sock, third) == f"-1,{{}},{third};".encode("ascii")
    fourth = servoj(shifted(1, 0.1))
    assert reply_of(sock, fourth) == f"-1,{{}},{fourth};".encode("ascii")
    snap = robot.snapshot()
    assert snap.servo_target_deg == pytest.approx(shifted(1, 0.2), abs=1e-9)  # ignored
    assert snap.last_servoj_outcome == "fault_error"
    assert snap.servoj_total == 4
    # setting it again restarts the count
    robot.faults.servoj_error_after = 2
    send_and_wait(robot, sock, servoj(shifted(1, 0.3)))
    fifth = servoj(shifted(1, 0.4))
    assert reply_of(sock, fifth) == f"-1,{{}},{fifth};".encode("ascii")
    robot.faults.servoj_error_after = None
    send_and_wait(robot, sock, servoj(shifted(1, 0.5)))
    assert robot.snapshot().servo_target_deg == pytest.approx(shifted(1, 0.5), abs=1e-9)


def test_servoj_error_count_limits_the_errors_to_that_many_in_a_row(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    """`servoj_error_count` (added for the fence tests): only that many ServoJ from
    `servoj_error_after` on get the error; the ones after are accepted again, so no error reply
    is left over for a later stream."""
    robot = make()
    sock = motion_of(robot)
    robot.faults.servoj_error_count = 1
    robot.faults.servoj_error_after = 1
    first = servoj(shifted(1, 0.2))
    assert reply_of(sock, first) == f"-1,{{}},{first};".encode("ascii")
    send_and_wait(robot, sock, servoj(shifted(1, 0.3)))
    assert silent(sock, 0.1)
    assert robot.snapshot().servo_target_deg == pytest.approx(shifted(1, 0.3), abs=1e-9)
    robot.faults.reset()
    assert robot.faults.servoj_error_count is None


# -- the follower ---------------------------------------------------------------------------------


@pytest.mark.parametrize("factor", [1.0, 2.5])
def test_each_tick_moves_a_fraction_of_the_way_and_q_target_is_the_servo_target(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    factor: float,
) -> None:
    robot = make()
    robot.faults.follower_tau_factor = factor
    target = shifted(1, 6.0)
    t_s = 0.5
    tau_s = factor * t_s
    gain = 1.0 - math.exp(-FEEDBACK_PERIOD_S / tau_s)
    with connect(robot.host, robot.feedback_port) as feedback:
        sock = motion_of(robot)
        send_and_wait(robot, sock, servoj(target, t=t_s))
        packets = [unpack_packet(p) for p in read_packets(feedback, 60)]
    checked = 0
    for a, b in itertools.pairwise(packets):
        if tuple(b["q_target_deg"]) != pytest.approx(target, abs=1e-5):  # type: ignore[arg-type]
            continue
        before = a["q_actual_deg"]
        after = b["q_actual_deg"]
        for j in range(6):
            want = before[j] + (target[j] - before[j]) * gain  # type: ignore[index]
            assert after[j] == pytest.approx(want, abs=1e-9)  # type: ignore[index]
            assert b["qd_actual_deg_s"][j] == pytest.approx(  # type: ignore[index]
                (after[j] - before[j]) / FEEDBACK_PERIOD_S,  # type: ignore[index]
                abs=1e-6,
            )
        assert b["qd_target_deg_s"] == b["qd_actual_deg_s"]
        assert b["robot_mode"] == 7
        checked += 1
    assert checked > 20


def test_a_joint_within_a_ten_thousandth_of_a_degree_snaps_to_the_target_with_speed_zero(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    target = shifted(2, 5e-5)
    send_and_wait(robot, sock, servoj(target, t=0.5))
    wait_until(lambda: robot.snapshot().joints_deg[1] == target[1], 1.0, "snapped")
    snap = robot.snapshot()
    assert snap.joints_deg[1] == target[1]
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.servo_target_deg is not None  # the target is kept: the arm holds it
    assert snap.robot_mode == 5


def test_the_arm_is_at_rest_by_itself_one_second_after_the_last_command(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    target = shifted(4, 0.8)
    send_and_wait(robot, sock, servoj(target, t=0.1))
    sent_s = time.perf_counter()
    wait_until(lambda: robot.snapshot().robot_mode == 7, 1.0, "moving")
    assert robot.snapshot().joints_deg != Q
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s == (0.0,) * 6, 2.0, "at rest")
    assert time.perf_counter() - sent_s < 1.05
    snap = robot.snapshot()
    assert snap.joints_deg == target
    assert snap.robot_mode == 5
    time.sleep(0.2)
    assert robot.snapshot().joints_deg == target  # and stays put


def test_a_ramp_of_targets_at_30_ms_lags_by_tau_times_speed_and_ends_at_rest(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    speed_deg_s = 20.0
    t_s = 0.1
    period_s = 0.03
    start = time.perf_counter()
    next_send = start
    next_sample = start
    lags: list[float] = []
    last: tuple[float, ...] = Q
    sent = 0
    while (now := time.perf_counter()) - start < 2.0:
        if now >= next_send:
            last = shifted(1, speed_deg_s * (next_send - start) + 0.5)
            sock.sendall(servoj(last, t=t_s).encode("ascii"))
            sent += 1
            next_send += period_s
        if now >= next_sample:
            next_sample += 0.002
            if now - start > 1.0:  # after ten time constants
                snap = robot.snapshot()
                assert snap.servo_target_deg is not None
                lags.append(snap.servo_target_deg[0] - snap.joints_deg[0])
        time.sleep(max(0.0, min(next_send, next_sample) - time.perf_counter()))
    mean_lag = sum(lags) / len(lags)
    assert len(lags) > 100
    assert mean_lag == pytest.approx(t_s * speed_deg_s, rel=0.05)
    assert robot.snapshot().servoj_total == sent
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s == (0.0,) * 6, 2.0, "at rest")
    snap = robot.snapshot()
    assert snap.joints_deg[0] == pytest.approx(last[0], abs=1e-6)  # sent with six decimals
    assert snap.joints_deg[1:] == Q[1:]


# -- limits ---------------------------------------------------------------------------------------


def _limits_around_initial(joint: int, low: float, high: float) -> tuple[tuple[float, float], ...]:
    limits = list(ArmModel.from_urdf(URDF).joint_limits_deg)
    limits[joint - 1] = (low, high)
    return tuple(limits)


@pytest.mark.parametrize(
    ("joint", "side", "alarm"),
    [(1, "upper", 64), (1, "lower", 65), (3, "upper", 68), (4, "lower", 71), (6, "upper", 74)],
)
def test_crossing_a_configured_limit_stops_at_it_and_raises_the_limit_alarm(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    joint: int,
    side: str,
    alarm: int,
) -> None:
    base = Q[joint - 1]
    robot = make(joint_limits_deg=_limits_around_initial(joint, base - 1.0, base + 1.0))
    sock = motion_of(robot)
    delta = 3.0 if side == "upper" else -3.0
    limit = base + (1.0 if side == "upper" else -1.0)
    send_and_wait(robot, sock, servoj(shifted(joint, delta), t=0.5))
    wait_until(lambda: robot.snapshot().controller_alarms != (), 2.0, "alarm")
    snap = robot.snapshot()
    assert snap.controller_alarms == (alarm,)
    assert snap.joints_deg[joint - 1] == limit
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.servo_target_deg is None
    assert snap.robot_mode == 9
    others = [v for i, v in enumerate(snap.joints_deg) if i != joint - 1]
    assert others == [v for i, v in enumerate(Q) if i != joint - 1]


def test_the_urdf_limits_apply_when_no_limits_are_configured(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    low, high = ArmModel.from_urdf(URDF).joint_limits_deg[1]
    robot = make()
    robot.set_joints((Q[0], high - 0.5, *Q[2:]))
    sock = motion_of(robot)
    target = list(robot.snapshot().joints_deg)
    target[1] = high + 0.5
    send_and_wait(robot, sock, servoj(target, t=1.0))
    wait_until(lambda: robot.snapshot().controller_alarms != (), 3.0, "alarm")
    snap = robot.snapshot()
    assert snap.controller_alarms == (66,)
    assert snap.joints_deg[1] == high
    assert low < high


def test_moving_back_inside_from_outside_a_limit_raises_no_alarm(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make(joint_limits_deg=_limits_around_initial(1, Q[0] - 3.0, Q[0] - 1.0))
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, -1.5), t=0.1))  # outside, going in
    wait_until(lambda: robot.snapshot().joints_deg[0] == Q[0] - 1.5, 2.0, "arrived")
    assert robot.snapshot().controller_alarms == ()
    send_and_wait(robot, sock, servoj(shifted(1, -0.5), t=0.1))  # now going out again
    wait_until(lambda: robot.snapshot().controller_alarms != (), 2.0, "alarm")
    assert robot.snapshot().controller_alarms == (64,)


@pytest.mark.parametrize(
    "limits",
    [
        tuple((0.0, 1.0) for _ in range(5)),
        tuple((1.0, 1.0) for _ in range(6)),
        tuple((2.0, 1.0) for _ in range(6)),
    ],
)
def test_configured_limits_must_be_six_ordered_pairs(
    limits: tuple[tuple[float, float], ...],
) -> None:
    with pytest.raises(ValueError, match="joint_limits_deg"):
        FakeRobot(FakeRobotConfig(joint_limits_deg=limits))


# -- discarding the target ------------------------------------------------------------------------


def _moving(robot: FakeRobot, sock: socket.socket) -> None:
    send_and_wait(robot, sock, servoj(shifted(1, 8.0), t=1.0))
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s[0] > 1.0, 2.0, "moving")


def _assert_stopped_where_it_is(robot: FakeRobot) -> None:
    wait_until(lambda: robot.snapshot().servo_target_deg is None, 1.0, "target discarded")
    snap = robot.snapshot()
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    time.sleep(0.15)
    assert robot.snapshot().joints_deg == snap.joints_deg
    assert Q[0] < snap.joints_deg[0] < Q[0] + 8.0


@pytest.mark.parametrize("cause", ["reset", "disable", "enable", "alarm", "estop", "set_power"])
def test_reset_disable_enable_alarm_and_estop_discard_the_target(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    cause: str,
) -> None:
    robot = make(time_scale=50.0)
    sock = motion_of(robot)
    _moving(robot, sock)
    if cause == "reset":
        assert dash_exchange(robot, "ResetRobot()") == b"0,{},ResetRobot();"
    elif cause == "disable":
        dash_exchange(robot, "DisableRobot()")
    elif cause == "enable":
        dash_exchange(robot, "EnableRobot()")
    elif cause == "alarm":
        robot.set_alarms([7])
    elif cause == "estop":
        robot.press_estop()
    else:
        robot.set_power(powered=True, enabled=False)
    _assert_stopped_where_it_is(robot)


@pytest.mark.parametrize(
    ("fault", "command"),
    [("reset_ignored", "ResetRobot()"), ("disable_ignored", "DisableRobot()")],
)
def test_an_ignored_reset_or_disable_does_not_discard_the_target(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    fault: str,
    command: str,
) -> None:
    robot = make()
    setattr(robot.faults, fault, True)
    sock = motion_of(robot)
    _moving(robot, sock)
    dash_exchange(robot, command)
    time.sleep(0.2)
    assert robot.snapshot().servo_target_deg is not None
    assert robot.snapshot().joint_speeds_deg_s[0] > 0.0


# -- the other faults -----------------------------------------------------------------------------


def test_follower_delay_defers_the_effect_of_a_command_but_not_its_record(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_delay_s = 0.4
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, 5.0), t=0.5))
    arrived_s = time.perf_counter()
    snap = robot.snapshot()
    assert snap.servoj_total == 1
    assert snap.servo_target_deg is None
    assert snap.servoj_accepted_total == 0
    time.sleep(0.2)
    assert robot.snapshot().joints_deg == Q
    wait_until(lambda: robot.snapshot().servo_target_deg is not None, 1.0, "took effect")
    assert 0.3 < time.perf_counter() - arrived_s < 0.9
    assert robot.snapshot().servoj_accepted_total == 1
    wait_until(lambda: robot.snapshot().joints_deg[0] > Q[0], 1.0, "moving")


def test_delayed_commands_keep_their_order(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_delay_s = 0.15
    sock = motion_of(robot)
    for delta in (1.0, 2.0, 3.0):
        send_and_wait(robot, sock, servoj(shifted(1, delta), t=0.5))
    wait_until(lambda: robot.snapshot().servoj_accepted_total == 3, 2.0, "all took effect")
    assert robot.snapshot().servo_target_deg == pytest.approx(shifted(1, 3.0), abs=1e-9)


def test_a_frozen_follower_accepts_commands_and_the_arm_does_not_move(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_frozen = True
    sock = motion_of(robot)
    target = shifted(1, 5.0)
    with connect(robot.host, robot.feedback_port) as feedback:
        send_and_wait(robot, sock, servoj(target, t=0.1))
        time.sleep(0.4)
        snap = robot.snapshot()
        assert snap.servo_target_deg == pytest.approx(target, abs=1e-9)
        assert snap.servoj_accepted_total == 1
        assert snap.joints_deg == Q
        assert snap.joint_speeds_deg_s == (0.0,) * 6
        last = unpack_packet(read_packets(feedback, 1)[0])
    assert tuple(last["q_target_deg"]) == pytest.approx(target, abs=1e-9)  # type: ignore[arg-type]
    assert tuple(last["q_actual_deg"]) == Q
    robot.faults.follower_frozen = False
    wait_until(lambda: robot.snapshot().joints_deg[0] > Q[0], 1.0, "moves once thawed")


def test_the_arm_drifts_at_its_last_speed_when_the_target_stops_changing_until_reset(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_ignores_stop_hold = True
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, 5.0), t=0.5))
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s[0] > 3.0, 1.0, "moving")
    time.sleep(0.3)  # silence: the target has stopped changing
    first = robot.snapshot()
    time.sleep(0.4)
    second = robot.snapshot()
    assert first.joint_speeds_deg_s[0] > 3.0
    assert second.joint_speeds_deg_s == first.joint_speeds_deg_s  # constant: no deceleration
    assert second.joints_deg[0] - first.joints_deg[0] > 1.0
    assert second.joints_deg[0] > Q[0] + 5.0  # past the target it was asked for
    assert second.servo_target_deg is not None
    dash_exchange(robot, "ResetRobot()")
    stopped = robot.snapshot()
    assert stopped.joint_speeds_deg_s == (0.0,) * 6
    time.sleep(0.15)
    assert robot.snapshot().joints_deg == stopped.joints_deg


@pytest.mark.parametrize(
    ("ignored_fault", "command"),
    [("reset_ignored", "ResetRobot()"), ("disable_ignored", "DisableRobot()")],
)
def test_drift_survives_an_ignored_reset_or_disable_and_ends_with_the_other_one(
    make: Callable[..., FakeRobot],
    motion_of: Callable[[FakeRobot], socket.socket],
    ignored_fault: str,
    command: str,
) -> None:
    robot = make(time_scale=50.0)
    robot.faults.follower_ignores_stop_hold = True
    setattr(robot.faults, ignored_fault, True)
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, 5.0), t=0.5))
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s[0] > 3.0, 1.0, "moving")
    time.sleep(0.3)
    dash_exchange(robot, command)
    time.sleep(0.2)
    assert robot.snapshot().joint_speeds_deg_s[0] > 3.0  # still drifting
    other = "DisableRobot()" if command == "ResetRobot()" else "ResetRobot()"
    other_fault = "disable_ignored" if other == "DisableRobot()" else "reset_ignored"
    setattr(robot.faults, other_fault, False)
    dash_exchange(robot, other)
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s == (0.0,) * 6, 1.0, "stopped")


def test_commands_that_keep_changing_do_not_trigger_the_drift(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_ignores_stop_hold = True
    sock = motion_of(robot)
    start = time.perf_counter()
    k = 0
    while time.perf_counter() - start < 0.5:
        k += 1
        sock.sendall(servoj(shifted(1, 0.5 + 0.2 * k), t=0.1).encode("ascii"))
        time.sleep(0.03)
    # the stream ends; with the fault the arm then drifts instead of settling
    wait_until(lambda: robot.snapshot().servoj_total == k, 1.0, "all recorded")
    time.sleep(0.3)
    first = robot.snapshot().joints_deg[0]
    time.sleep(0.2)
    assert robot.snapshot().joints_deg[0] > first


def test_motion_no_read_stops_the_port_reading_and_the_send_buffer_fills(
    make: Callable[..., FakeRobot],
) -> None:
    robot = make()
    robot.faults.motion_no_read = True
    sock = socket.create_connection((robot.host, robot.motion_port))
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
        sock.setblocking(False)
        command = servoj(shifted(1, 0.1)).encode("ascii")
        sent = 0
        deadline = time.perf_counter() + 20.0
        blocked = False
        while time.perf_counter() < deadline:
            try:
                sock.send(command)
            except BlockingIOError:
                blocked = True
                break
            sent += 1
        assert blocked, "the send buffer never filled"
        assert sent > 10
        time.sleep(0.2)
        assert robot.snapshot().servoj_total == 0
        assert robot.received() == ()
        robot.faults.motion_no_read = False  # reading resumes
        wait_until(lambda: robot.snapshot().servoj_total > 0, 3.0, "reading again")
    finally:
        sock.close()


def test_default_robot_never_moves_and_has_no_servo_state(fake_robot: FakeRobot) -> None:
    snap = fake_robot.snapshot()
    assert (snap.servo_target_deg, snap.servoj_total, snap.last_servoj_ns) == (None, 0, None)
    assert snap.last_servoj_outcome == ""
    fake_robot.set_power(powered=True, enabled=True)
    time.sleep(0.2)
    assert fake_robot.snapshot().joints_deg == Q
    assert fake_robot.snapshot().joint_speeds_deg_s == (0.0,) * 6


def test_servoj_is_not_unmodelled_but_other_motion_commands_still_are(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    send_and_wait(robot, sock, servoj(shifted(1, 0.1)))
    assert robot.snapshot().unmodelled_commands == ()
    sock.sendall(b"MovJ(1,2,3,4,5,6)")
    wait_until(lambda: len(robot.received()) == 2, 2.0, "recorded")
    assert robot.snapshot().unmodelled_commands == ("movj",)
    assert robot.snapshot().servoj_total == 1


def test_counters_and_records_are_consistent_while_commands_stream_in(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    stop = threading.Event()
    sent = [0]

    def hammer() -> None:
        k = 0
        while not stop.is_set():
            k += 1
            sock.sendall(servoj(shifted(1, 0.2 + 0.001 * (k % 50)), t=0.1).encode("ascii"))
            sent[0] = k
            time.sleep(0.001)

    thread = threading.Thread(target=hammer)
    thread.start()
    try:
        deadline = time.perf_counter() + 1.0
        while time.perf_counter() < deadline:
            records = [r for r in robot.received() if r.name == "servoj"]
            snap = robot.snapshot()
            assert snap.servoj_total >= len(records)
            if records:
                assert snap.last_servoj_ns is not None
                assert snap.last_servoj_ns >= records[-1].time_ns
            assert snap.servoj_accepted_total + snap.servoj_ignored_total <= snap.servoj_total
    finally:
        stop.set()
        thread.join()
    wait_until(lambda: robot.snapshot().servoj_total == sent[0], 2.0, "all recorded")
    final = robot.snapshot()
    records = [r for r in robot.received() if r.name == "servoj"]
    assert len(records) == final.servoj_total
    assert final.last_servoj_ns == records[-1].time_ns
    assert final.servoj_accepted_total == final.servoj_total
    assert all(a.time_ns <= b.time_ns for a, b in itertools.pairwise(records))


def test_servo_faults_are_reachable_through_set_fault_and_the_snapshot_is_json(
    make: Callable[..., FakeRobot],
) -> None:
    robot = make()
    values: dict[str, object] = {
        "servoj_reply": "ok",
        "servoj_error_after": 4,
        "follower_tau_factor": 2,
        "follower_delay_s": 0.5,
        "follower_frozen": True,
        "follower_ignores_stop_hold": True,
        "motion_no_read": True,
    }
    for name, value in values.items():
        handle_request(robot, "set_fault", {"name": name, "value": value})
    assert robot.faults.servoj_reply is ServoJReply.OK
    assert robot.faults.servoj_error_after == 4
    assert robot.faults.follower_tau_factor == 2.0
    assert robot.faults.follower_delay_s == 0.5
    assert robot.faults.follower_frozen is True
    assert robot.faults.follower_ignores_stop_hold is True
    assert robot.faults.motion_no_read is True
    handle_request(robot, "set_fault", {"name": "servoj_error_after", "value": None})
    assert robot.faults.servoj_error_after is None
    robot.faults.reset()
    assert robot.faults.servoj_reply is ServoJReply.NONE
    assert robot.faults.follower_tau_factor == 1.0
    assert robot.faults.motion_no_read is False
    data = handle_request(robot, "snapshot", {})
    json.dumps(data)
    assert data["servo_target_deg"] is None
    assert data["servoj_total"] == 0


def _hold_stream(sock: socket.socket, target: Sequence[float], t: float, duration_s: float) -> None:
    """Send the same target every 30 ms, as the core's holding stream does."""
    end = time.perf_counter() + duration_s
    while time.perf_counter() < end:
        sock.sendall(servoj(target, t=t).encode("ascii"))
        time.sleep(0.03)


def test_the_drift_starts_while_a_holding_stream_repeats_an_unchanged_target(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_ignores_stop_hold = True
    sock = motion_of(robot)
    target = shifted(1, 5.0)
    _hold_stream(sock, target, 0.2, 0.9)  # commands never stop arriving
    snap = robot.snapshot()
    assert snap.joints_deg[0] > Q[0] + 5.5  # carried past the held target
    assert snap.joint_speeds_deg_s[0] > 3.0  # and still moving at its last speed
    first = snap.joints_deg[0]
    _hold_stream(sock, target, 0.2, 0.2)
    assert robot.snapshot().joints_deg[0] > first


def test_without_the_fault_a_holding_stream_settles_on_the_target(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    sock = motion_of(robot)
    target = shifted(1, 5.0)
    _hold_stream(sock, target, 0.1, 1.5)
    snap = robot.snapshot()
    assert snap.joints_deg[0] == pytest.approx(Q[0] + 5.0, abs=1e-3)
    assert snap.joint_speeds_deg_s == (0.0,) * 6


def test_a_holding_stream_ends_the_drift_only_by_reset_or_disable(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_ignores_stop_hold = True
    sock = motion_of(robot)
    _hold_stream(sock, shifted(1, 5.0), 0.2, 0.7)
    assert robot.snapshot().joint_speeds_deg_s[0] > 3.0
    _hold_stream(sock, shifted(1, 5.0), 0.2, 0.2)  # more of the same target changes nothing
    assert robot.snapshot().joint_speeds_deg_s[0] > 3.0
    dash_exchange(robot, "DisableRobot()")
    wait_until(lambda: robot.snapshot().joint_speeds_deg_s == (0.0,) * 6, 1.0, "stopped")
    assert robot.snapshot().servo_target_deg is None


def test_a_hold_that_has_already_reached_its_target_does_not_drift(
    make: Callable[..., FakeRobot], motion_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = make()
    robot.faults.follower_ignores_stop_hold = True
    sock = motion_of(robot)
    _hold_stream(sock, shifted(1, 0.002), 0.02, 0.5)  # snaps in about 0.06 s, inside the 0.1 s
    snap = robot.snapshot()
    assert snap.joints_deg[0] == pytest.approx(Q[0] + 0.002, abs=1e-3)
    assert snap.joint_speeds_deg_s == (0.0,) * 6
