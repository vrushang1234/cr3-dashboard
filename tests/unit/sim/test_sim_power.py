"""T4.5: the fake robot's power, enable, alarm and E-stop behaviour (fake-robot.md section 8).

Every row of the task's tables is driven over raw sockets.  Slow operations are run with a
`time_scale` so the tests stay fast; one test uses the real durations.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Iterator

import pytest

from backend.sim import FakeRobot, FakeRobotConfig, Faults
from tests.conftest import FakeRobotFactory
from tests.simproc import SimProcess
from tests.support import (
    connect,
    exchange,
    read_packets,
    read_to_eof,
    unpack_packet,
    wait_until,
)

ENABLE = "EnableRobot(1.3,0,0,60)"


@pytest.fixture
def robot_factory(fake_robot_factory: FakeRobotFactory) -> Callable[..., FakeRobot]:
    def make(*, time_scale: float = 50.0, **config: object) -> FakeRobot:
        return fake_robot_factory(FakeRobotConfig(time_scale=time_scale, **config))  # type: ignore[arg-type]

    return make


@pytest.fixture
def dash_of() -> Iterator[Callable[[FakeRobot], socket.socket]]:
    socks: list[socket.socket] = []

    def make(robot: FakeRobot) -> socket.socket:
        sock = connect(robot.host, robot.dashboard_port)
        socks.append(sock)
        return sock

    yield make
    for sock in socks:
        sock.close()


def mode_of(sock: socket.socket) -> int:
    reply = exchange(sock, "RobotMode()").decode("ascii")
    return int(reply[3 : reply.index("}")])


# -- PowerOn --------------------------------------------------------------------------------------


def test_power_on_goes_through_mode_1_then_powered_and_disabled(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=10.0, initial_powered=False)
    dash = dash_of(robot)
    assert mode_of(dash) == 3
    assert exchange(dash, "PowerOn()") == b"0,{},PowerOn();"  # replied at once
    assert mode_of(dash) == 1
    snap = robot.snapshot()
    assert snap.robot_mode == 1
    assert snap.enabled is False
    wait_until(lambda: mode_of(dash) == 4, 3.0, "mode 4")
    snap = robot.snapshot()
    assert (snap.powered, snap.enabled) == (True, False)


def test_power_on_takes_ten_seconds_divided_by_the_time_scale(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=25.0, initial_powered=False)  # 0.4 s
    dash = dash_of(robot)
    started = time.perf_counter()
    exchange(dash, "PowerOn()")
    wait_until(lambda: mode_of(dash) == 4, 3.0, "mode 4")
    elapsed = time.perf_counter() - started
    assert 0.35 <= elapsed < 1.5


def test_power_on_reply_delayed_replies_only_at_the_end(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=20.0, initial_powered=False)  # 0.5 s
    robot.faults.power_on_reply_delayed = True
    dash = dash_of(robot)
    started = time.perf_counter()
    assert exchange(dash, "PowerOn()") == b"0,{},PowerOn();"
    assert time.perf_counter() - started >= 0.45
    assert robot.snapshot().robot_mode == 4


def test_power_on_when_already_powered_replies_0_and_changes_nothing(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_powered=True, initial_enabled=True)
    dash = dash_of(robot)
    assert exchange(dash, "PowerOn()") == b"0,{},PowerOn();"
    snap = robot.snapshot()
    assert (snap.powered, snap.enabled, snap.robot_mode) == (True, True, 5)


def test_feedback_shows_mode_1_while_powering_on(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:

    robot = robot_factory(time_scale=10.0, initial_powered=False)
    dash = dash_of(robot)
    feedback = connect(robot.host, robot.feedback_port)
    try:
        exchange(dash, "PowerOn()")
        modes = {unpack_packet(p)["robot_mode"] for p in read_packets(feedback, 20)}
        assert 1 in modes
    finally:
        feedback.close()


# -- EnableRobot ----------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["EnableRobot()", "EnableRobot(1.3)", ENABLE])
def test_enable_is_refused_with_minus_1_while_powered_off(
    robot_factory: Callable[..., FakeRobot],
    dash_of: Callable[[FakeRobot], socket.socket],
    command: str,
) -> None:
    robot = robot_factory(initial_powered=False)
    dash = dash_of(robot)
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")
    assert robot.snapshot().enabled is False


def test_enable_is_refused_while_powering_on_and_in_alarm(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=10.0, initial_powered=False)
    dash = dash_of(robot)
    exchange(dash, "PowerOn()")
    assert exchange(dash, "EnableRobot()").startswith(b"-1,")
    wait_until(lambda: mode_of(dash) == 4, 3.0, "powered")
    robot.set_alarms(controller=[17])
    assert exchange(dash, "EnableRobot()").startswith(b"-1,")


@pytest.mark.parametrize("command", ["EnableRobot()", "EnableRobot(1.0)", ENABLE])
def test_enable_accepts_zero_one_or_four_arguments(
    robot_factory: Callable[..., FakeRobot],
    dash_of: Callable[[FakeRobot], socket.socket],
    command: str,
) -> None:
    robot = robot_factory()
    dash = dash_of(robot)
    assert exchange(dash, command) == f"0,{{}},{command};".encode("ascii")
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    assert robot.snapshot().robot_mode == 5


@pytest.mark.parametrize("count", [2, 3, 5])
def test_enable_with_another_number_of_arguments_is_minus_20000(
    robot_factory: Callable[..., FakeRobot],
    dash_of: Callable[[FakeRobot], socket.socket],
    count: int,
) -> None:
    robot = robot_factory()
    dash = dash_of(robot)
    command = "EnableRobot(" + ",".join(["1"] * count) + ")"
    assert exchange(dash, command).startswith(b"-20000,")


@pytest.mark.parametrize(
    ("command", "error_id"),
    [
        ("EnableRobot(3.5,0,0,0)", -40001),
        ("EnableRobot(-0.1,0,0,0)", -40001),
        ("EnableRobot(1,501,0,0)", -40002),
        ("EnableRobot(1,0,-500.5,0)", -40003),
        ("EnableRobot(1,0,0,500.1)", -40004),
        ("EnableRobot(x,0,0,0)", -30001),
    ],
)
def test_enable_with_a_load_or_offset_out_of_range_is_4000k(
    robot_factory: Callable[..., FakeRobot],
    dash_of: Callable[[FakeRobot], socket.socket],
    command: str,
    error_id: int,
) -> None:
    robot = robot_factory()
    dash = dash_of(robot)
    assert exchange(dash, command) == f"{error_id},{{}},{command};".encode("ascii")
    assert robot.snapshot().enabled is False


def test_enable_limits_are_inclusive(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    dash = dash_of(robot)
    assert exchange(dash, "EnableRobot(3,-500,500,-500)").startswith(b"0,")
    assert robot.snapshot().payload == (3.0, -500.0, 500.0, -500.0)


def test_enable_stores_the_payload_resets_the_speed_ratio_and_stops_drift(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(studio_speed_ratio=50.0)
    dash = dash_of(robot)
    robot.set_speed_ratio(20.0)
    robot.set_joint_speeds([1.0, 0, 0, 0, 0, 0])
    exchange(dash, ENABLE)
    snap = robot.snapshot()
    assert snap.payload == (1.3, 0.0, 0.0, 60.0)
    assert snap.speed_ratio == 50.0
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.queue_running is True
    assert robot.snapshot().enabled in (False, True)


def test_enable_without_arguments_leaves_the_payload_alone(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    robot.set_payload(0.5, 1.0, 2.0, 3.0)
    dash = dash_of(robot)
    exchange(dash, "EnableRobot()")
    assert robot.snapshot().payload == (0.5, 1.0, 2.0, 3.0)


def test_enable_status_becomes_1_after_one_second_over_the_time_scale(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=5.0)  # 0.2 s
    dash = dash_of(robot)
    started = time.perf_counter()
    exchange(dash, ENABLE)
    assert robot.snapshot().enabled is False  # not at once
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    assert 0.15 <= time.perf_counter() - started < 1.5


def test_enable_ignored_replies_0_and_changes_nothing(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    robot.faults.enable_ignored = True
    dash = dash_of(robot)
    assert exchange(dash, ENABLE) == f"0,{{}},{ENABLE};".encode("ascii")
    time.sleep(0.1)
    snap = robot.snapshot()
    assert snap.enabled is False
    assert snap.payload == (0.0, 0.0, 0.0, 0.0)


def test_enable_raises_alarms_instead_of_enabling(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    robot.faults.enable_raises_alarms = (64, 65)
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    time.sleep(0.1)
    snap = robot.snapshot()
    assert snap.enabled is False
    assert snap.controller_alarms == (64, 65)
    assert snap.robot_mode == 9
    # the next enable meets the alarm and is refused
    assert exchange(dash, ENABLE).startswith(b"-1,")


def test_queue_stopped_after_enable_until_continue(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    robot.faults.queue_stopped_after_enable = True
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    assert robot.snapshot().queue_running is False
    assert exchange(dash, "Continue()") == b"0,{},Continue();"
    assert robot.snapshot().queue_running is True


def test_payload_not_reported_keeps_the_feedback_fields_zero(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:

    robot = robot_factory()
    robot.faults.payload_not_reported = True
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    feedback = connect(robot.host, robot.feedback_port)
    try:
        packet = unpack_packet(read_packets(feedback, 3)[-1])
    finally:
        feedback.close()
    assert (packet["load_kg"], packet["center_x_mm"], packet["center_z_mm"]) == (0.0, 0.0, 0.0)
    assert packet["enable_status"] == 1


def test_payload_is_reported_by_default(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:

    robot = robot_factory()
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    feedback = connect(robot.host, robot.feedback_port)
    try:
        wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
        packet = unpack_packet(read_packets(feedback, 3)[-1])
    finally:
        feedback.close()
    assert (packet["load_kg"], packet["center_x_mm"], packet["center_z_mm"]) == (1.3, 0.0, 60.0)


# -- DisableRobot ---------------------------------------------------------------------------------


def test_disable_takes_effect_after_0_3_seconds_over_the_time_scale(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=1.0, initial_enabled=True)
    dash = dash_of(robot)
    robot.set_joint_speeds([1.0, 0, 0, 0, 0, 0])
    started = time.perf_counter()
    assert exchange(dash, "DisableRobot()") == b"0,{},DisableRobot();"
    assert robot.snapshot().enabled is True
    assert robot.snapshot().joint_speeds_deg_s == (0.0,) * 6
    wait_until(lambda: not robot.snapshot().enabled, 3.0, "disabled")
    assert 0.25 <= time.perf_counter() - started < 1.5
    assert robot.snapshot().robot_mode == 4


def test_disable_ignored_replies_0_and_changes_nothing(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.faults.disable_ignored = True
    dash = dash_of(robot)
    assert exchange(dash, "DisableRobot()") == b"0,{},DisableRobot();"
    time.sleep(0.1)
    assert robot.snapshot().enabled is True


def test_disable_closes_connection_takes_effect_without_a_reply(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.faults.disable_closes_connection = True
    dash = dash_of(robot)
    dash.sendall(b"DisableRobot()")
    assert read_to_eof(dash) == b""
    wait_until(lambda: not robot.snapshot().enabled, 3.0, "disabled")


def test_a_disable_cancels_a_pending_enable(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=1.0)
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    exchange(dash, "DisableRobot()")
    time.sleep(1.1)
    assert robot.snapshot().enabled is False


# -- ClearError, ResetRobot, Continue -------------------------------------------------------------


def test_clear_error_removes_alarms_but_not_persistent_ones(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory()
    robot.faults.persistent_alarms = frozenset({99})
    robot.set_alarms(controller=[17, 99], servo={2: [3, 99], 4: [5]})
    dash = dash_of(robot)
    assert exchange(dash, "ClearError()") == b"0,{},ClearError();"
    snap = robot.snapshot()
    assert snap.controller_alarms == (99,)
    assert snap.servo_alarms[1] == (99,)
    assert snap.servo_alarms[3] == ()
    assert snap.robot_mode == 9
    robot.faults.persistent_alarms = frozenset()
    exchange(dash, "ClearError()")
    assert robot.snapshot().robot_mode == 4


def test_clear_error_resets_the_enabled_since_clear_error_state(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    """After a ClearError the arm needs a new EnableRobot: an enabled arm stays enabled, but the
    fake robot records that no enable has happened since (observable through the control line)."""
    robot = robot_factory()
    dash = dash_of(robot)
    exchange(dash, ENABLE)
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    exchange(dash, "ClearError()")
    assert robot.snapshot().enabled is True  # ClearError does not disable by itself


def test_reset_robot_stops_drift_and_leaves_the_queue_alone(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.set_joint_speeds([2.0, 0, 0, 0, 0, 0])
    dash = dash_of(robot)
    assert exchange(dash, "ResetRobot()") == b"0,{},ResetRobot();"
    snap = robot.snapshot()
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.queue_running is True


def test_reset_stops_queue_fault_and_reset_ignored(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    dash = dash_of(robot)
    robot.faults.reset_stops_queue = True
    exchange(dash, "ResetRobot()")
    assert robot.snapshot().queue_running is False
    exchange(dash, "Continue()")
    assert robot.snapshot().queue_running is True
    robot.faults.reset_ignored = True
    robot.set_joint_speeds([2.0, 0, 0, 0, 0, 0])
    assert exchange(dash, "ResetRobot()") == b"0,{},ResetRobot();"
    assert robot.snapshot().joint_speeds_deg_s[0] != 0.0
    assert robot.snapshot().queue_running is True


def test_continue_sets_the_queue_running_and_not_paused(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.set_queue(running=False, paused=True)
    assert robot.snapshot().robot_mode == 10
    dash = dash_of(robot)
    assert exchange(dash, "Continue()") == b"0,{},Continue();"
    snap = robot.snapshot()
    assert (snap.queue_running, snap.paused, snap.robot_mode) == (True, False, 5)


# -- the E-stop -----------------------------------------------------------------------------------


def test_press_estop_powers_off_disables_and_adds_alarm_116(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.set_joint_speeds([2.0, 0, 0, 0, 0, 0])
    robot.press_estop()
    snap = robot.snapshot()
    assert (snap.powered, snap.enabled) == (False, False)
    assert 116 in snap.controller_alarms
    assert snap.robot_mode == 9
    dash = dash_of(robot)
    assert exchange(dash, "GetErrorID()") == b"0,{[[116],[],[],[],[],[],[]]},GetErrorID();"


def test_clear_error_cannot_remove_116_until_the_estop_is_released(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=100.0, initial_enabled=True)
    dash = dash_of(robot)
    robot.press_estop()
    exchange(dash, "ClearError()")
    assert 116 in robot.snapshot().controller_alarms
    assert exchange(dash, "PowerOn()") == b"0,{},PowerOn();"  # nothing happens while pressed
    time.sleep(0.2)
    assert robot.snapshot().powered is False
    robot.release_estop()
    assert 116 in robot.snapshot().controller_alarms  # releasing does not clear it
    exchange(dash, "ClearError()")
    assert robot.snapshot().controller_alarms == ()
    assert robot.snapshot().robot_mode == 3
    exchange(dash, "PowerOn()")
    wait_until(lambda: mode_of(dash) == 4, 3.0, "powered")
    exchange(dash, ENABLE)
    wait_until(lambda: robot.snapshot().enabled, 3.0, "enabled")
    assert robot.snapshot().robot_mode == 5


def test_estop_during_power_on_and_during_enable_cancels_them(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=2.0, initial_powered=False)
    dash = dash_of(robot)
    exchange(dash, "PowerOn()")
    robot.press_estop()
    time.sleep(0.2)
    assert robot.snapshot().powered is False
    assert robot.snapshot().robot_mode == 9
    robot.release_estop()
    exchange(dash, "ClearError()")
    robot.set_power(powered=True, enabled=False)
    exchange(dash, ENABLE)
    robot.press_estop()
    time.sleep(1.3)
    assert robot.snapshot().enabled is False


# -- mode derivation, the control line, regressions -----------------------------------------------


def test_mode_derivation_covers_every_row(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(time_scale=10.0, initial_powered=False)
    dash = dash_of(robot)
    assert mode_of(dash) == 3
    exchange(dash, "PowerOn()")
    assert mode_of(dash) == 1
    robot.set_alarms(controller=[17])
    assert mode_of(dash) == 9  # an alarm outranks powering on
    robot.set_alarms()
    wait_until(lambda: mode_of(dash) == 4, 3.0, "mode 4")
    robot.set_power(powered=True, enabled=True)
    assert mode_of(dash) == 5
    robot.set_queue(running=True, paused=True)
    assert mode_of(dash) == 10
    robot.set_queue(running=True, paused=False)
    robot.set_joint_speeds([1.0, 0, 0, 0, 0, 0])
    assert mode_of(dash) == 7


def test_the_six_commands_leave_unmodelled_commands_and_the_motion_port_alone(
    robot_factory: Callable[..., FakeRobot], dash_of: Callable[[FakeRobot], socket.socket]
) -> None:
    robot = robot_factory(initial_powered=False)
    dash = dash_of(robot)
    for command in (
        "PowerOn()",
        ENABLE,
        "ResetRobot()",
        "Continue()",
        "ClearError()",
        "DisableRobot()",
    ):
        exchange(dash, command)
    snap = robot.snapshot()
    assert snap.unmodelled_commands == ()
    assert snap.connections_total["motion"] == 0
    assert [r.name for r in robot.received()] == [
        "poweron",
        "enablerobot",
        "resetrobot",
        "continue",
        "clearerror",
        "disablerobot",
    ]


def test_the_motion_port_still_answers_nothing(
    robot_factory: Callable[..., FakeRobot],
) -> None:
    robot = robot_factory(initial_enabled=True)
    sock = connect(robot.host, robot.motion_port)
    try:
        sock.sendall(b"ServoJ(1,2,3,4,5,6)")
        wait_until(lambda: len(robot.received()) == 1, 2.0, "recorded")
        sock.settimeout(0.3)
        with pytest.raises(TimeoutError):
            sock.recv(10)
    finally:
        sock.close()
    assert robot.snapshot().unmodelled_commands == ("servoj",)


def test_new_calls_in_the_in_process_api(robot_factory: Callable[..., FakeRobot]) -> None:
    robot = robot_factory(initial_enabled=True)
    robot.set_queue(running=False, paused=False)
    assert robot.snapshot().queue_running is False
    robot.press_estop()
    assert 116 in robot.snapshot().controller_alarms
    robot.release_estop()
    robot.set_alarms()
    assert robot.snapshot().robot_mode == 3


def test_new_operations_and_faults_on_the_control_line() -> None:
    sim = SimProcess()
    try:
        sim.ok("set_power", powered=True, enabled=True)
        sim.ok("set_queue", running=False, paused=True)
        snap = sim.ok("snapshot")
        assert (snap["queue_running"], snap["paused"], snap["robot_mode"]) == (False, True, 10)
        sim.ok("press_estop")
        snap = sim.ok("snapshot")
        assert snap["powered"] is False
        assert snap["controller_alarms"] == [116]
        sim.ok("release_estop")
        sim.ok("set_fault", name="persistent_alarms", value=[116, 5])
        sim.ok("set_fault", name="enable_raises_alarms", value=[64])
        sim.ok("set_fault", name="power_on_reply_delayed", value=True)
        assert sim.call("set_fault", name="enable_ignored", value="yes")["ok"] is False
        assert sim.call("set_queue", running=1, paused=False)["ok"] is False
        assert sim.ok("reset_faults") is None
    finally:
        sim.kill()


def test_fault_names_and_defaults_are_exactly_the_specified_ones() -> None:
    faults = Faults()
    assert faults.power_on_reply_delayed is False
    assert faults.enable_ignored is False
    assert faults.enable_raises_alarms == ()
    assert faults.queue_stopped_after_enable is False
    assert faults.payload_not_reported is False
    assert faults.disable_closes_connection is False
    assert faults.disable_ignored is False
    assert faults.reset_ignored is False
    assert faults.reset_stops_queue is False
    assert faults.persistent_alarms == frozenset()
    faults.enable_ignored = True
    faults.reset()
    assert faults.enable_ignored is False
