"""T6.4a: drag mode of the fake robot (fake-robot.md 9.1), driven over raw sockets.

Slow operations run with a `time_scale`; every test waits on a condition, never on a fixed sleep.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from backend.sim import EchoStyle, FakeRobot, FakeRobotConfig, Faults
from tests.conftest import FakeRobotFactory
from tests.simproc import SimProcess
from tests.support import (
    DEFAULT_JOINTS_DEG,
    connect,
    exchange,
    read_packets,
    unpack_packet,
    wait_until,
)

ENABLE = "EnableRobot(1.3,0,0,60)"
OK_START = b"0,{},StartDrag();"
OK_STOP = b"0,{},StopDrag();"
REFUSED_START = b"-1,{},StartDrag();"
REFUSED_STOP = b"-1,{},StopDrag();"
SPEEDS = (1.0, 2.0, 3.0, 0.0, -1.0, -2.0)

Dial = Callable[[FakeRobot], socket.socket]


@pytest.fixture
def make(fake_robot_factory: FakeRobotFactory) -> Callable[..., FakeRobot]:
    def build(**config: object) -> FakeRobot:
        config.setdefault("time_scale", 50.0)
        return fake_robot_factory(FakeRobotConfig(**config))  # type: ignore[arg-type]

    return build


@pytest.fixture
def enabled(make: Callable[..., FakeRobot]) -> FakeRobot:
    return make(initial_enabled=True)


@pytest.fixture
def socks() -> Iterator[list[socket.socket]]:
    opened: list[socket.socket] = []
    yield opened
    for sock in opened:
        sock.close()


@pytest.fixture
def dash(socks: list[socket.socket]) -> Dial:
    def open_one(robot: FakeRobot) -> socket.socket:
        sock = connect(robot.host, robot.dashboard_port)
        socks.append(sock)
        return sock

    return open_one


@pytest.fixture
def motion(socks: list[socket.socket]) -> Dial:
    def open_one(robot: FakeRobot) -> socket.socket:
        sock = connect(robot.host, robot.motion_port)
        socks.append(sock)
        return sock

    return open_one


@pytest.fixture
def feedback(socks: list[socket.socket]) -> Dial:
    def open_one(robot: FakeRobot) -> socket.socket:
        sock = connect(robot.host, robot.feedback_port)
        socks.append(sock)
        return sock

    return open_one


def body_of(reply: bytes) -> int:
    text = reply.decode("ascii")
    return int(text[text.index("{") + 1 : text.index("}")])


def mode_of(sock: socket.socket) -> int:
    return body_of(exchange(sock, "RobotMode()"))


def packet_where(
    sock: socket.socket, predicate: Callable[[dict[str, Any]], bool], limit: int = 2000
) -> dict[str, Any]:
    """Read packets from an aligned stream until one satisfies `predicate`."""
    for _ in range(limit):
        values: dict[str, Any] = dict(unpack_packet(read_packets(sock, 1)[0]))
        if predicate(values):
            return values
    raise AssertionError("no packet satisfied the predicate")


def wait_real(seconds: float) -> None:
    """Wait until `seconds` of the real clock have passed (a deadline, not a guess)."""
    deadline = time.perf_counter() + seconds
    wait_until(lambda: time.perf_counter() >= deadline, seconds + 1.0, "the clock")


# -- StartDrag ------------------------------------------------------------------------------------


@pytest.mark.parametrize("setup", ["powered_off", "powering_on", "not_enabled", "alarm", "estop"])
def test_start_drag_is_refused_unless_powered_enabled_and_without_alarm(
    make: Callable[..., FakeRobot], dash: Dial, setup: str
) -> None:
    robot = make(initial_powered=setup != "powered_off", initial_enabled=False)
    sock = dash(robot)
    if setup == "powering_on":
        robot.set_power(powered=False, enabled=False)
        assert exchange(sock, "PowerOn()").startswith(b"0,")
        assert robot.snapshot().robot_mode == 1
    elif setup == "alarm":
        robot.set_power(powered=True, enabled=True)
        robot.set_alarms(controller=[17])
    elif setup == "estop":
        robot.set_power(powered=True, enabled=True)
        robot.press_estop()
    assert exchange(sock, "StartDrag()") == REFUSED_START
    assert robot.snapshot().dragging is False


def test_start_drag_while_enabled_enters_drag_at_once_with_zero_speeds(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    enabled.set_joint_speeds(SPEEDS)
    assert enabled.snapshot().robot_mode == 7
    assert exchange(sock, "StartDrag()") == OK_START
    snap = enabled.snapshot()
    assert snap.dragging is True
    assert snap.robot_mode == 6
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.enabled is True
    assert mode_of(sock) == 6


def test_start_drag_forgets_the_servo_target(enabled: FakeRobot, dash: Dial, motion: Dial) -> None:
    sock = dash(enabled)
    mot = motion(enabled)
    target = ",".join(f"{v + 1.0:.6f}" for v in DEFAULT_JOINTS_DEG)
    mot.sendall(f"ServoJ({target},t=0.5)".encode("ascii"))
    wait_until(lambda: enabled.snapshot().servo_target_deg is not None, what="a servo target")
    assert exchange(sock, "StartDrag()") == OK_START
    snap = enabled.snapshot()
    assert snap.servo_target_deg is None
    assert snap.joint_speeds_deg_s == (0.0,) * 6


def test_start_drag_twice_answers_zero_both_times(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert exchange(sock, "StartDrag()") == OK_START
    assert enabled.snapshot().dragging is True


def test_start_drag_with_arguments_is_a_wrong_count(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag(1)") == b"-20000,{},StartDrag(1);"
    assert enabled.snapshot().dragging is False


# -- StopDrag -------------------------------------------------------------------------------------


def test_stop_drag_ends_drag_and_stops_the_drift_so_the_arm_holds(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    enabled.set_joint_speeds(SPEEDS)
    wait_until(lambda: enabled.snapshot().joints_deg != DEFAULT_JOINTS_DEG, what="the hand moving")
    assert enabled.snapshot().robot_mode == 6
    assert exchange(sock, "StopDrag()") == OK_STOP
    snap = enabled.snapshot()
    assert snap.dragging is False
    assert snap.joint_speeds_deg_s == (0.0,) * 6
    assert snap.robot_mode == 5
    held = snap.joints_deg
    wait_real(0.05)  # several ticks later the arm is still where it was
    assert enabled.snapshot().joints_deg == held


def test_stop_drag_when_not_dragging_answers_zero_and_changes_nothing(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    enabled.set_joint_speeds(SPEEDS)
    assert exchange(sock, "StopDrag()") == OK_STOP
    snap = enabled.snapshot()
    assert snap.dragging is False
    assert snap.joint_speeds_deg_s == SPEEDS  # the drift of set_joint_speeds goes on
    assert snap.robot_mode == 7


def test_stop_drag_is_refused_while_there_is_an_alarm_and_drag_stays_on(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    enabled.set_alarms(controller=[17])
    assert exchange(sock, "StopDrag()") == REFUSED_STOP
    assert enabled.snapshot().dragging is True
    assert exchange(sock, "StopDrag()") == REFUSED_STOP


def test_stop_drag_with_arguments_is_a_wrong_count(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert exchange(sock, "StopDrag(0)") == b"-20000,{},StopDrag(0);"
    assert enabled.snapshot().dragging is True


# -- the rest of the controller while dragging ----------------------------------------------------


def test_reset_robot_while_dragging_changes_nothing_about_drag_mode(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert exchange(sock, "ResetRobot()") == b"0,{},ResetRobot();"
    snap = enabled.snapshot()
    assert (snap.dragging, snap.robot_mode, snap.enabled) == (True, 6, True)


def test_disable_robot_ends_drag_mode_and_disables(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert exchange(sock, "DisableRobot()") == b"0,{},DisableRobot();"
    assert enabled.snapshot().dragging is False
    wait_until(lambda: enabled.snapshot().enabled is False, what="disabled")
    assert enabled.snapshot().robot_mode == 4


def test_enable_robot_while_dragging_is_refused(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert exchange(sock, ENABLE) == b"-1,{},EnableRobot(1.3,0,0,60);"
    assert exchange(sock, "EnableRobot()") == b"-1,{},EnableRobot();"
    snap = enabled.snapshot()
    assert (snap.dragging, snap.enabled, snap.payload) == (True, True, (0.0,) * 4)


def test_press_estop_ends_drag_mode(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    enabled.press_estop()
    snap = enabled.snapshot()
    assert snap.dragging is False
    assert (snap.powered, snap.enabled) == (False, False)


def test_an_alarm_while_dragging_leaves_the_flag_and_mode_9_wins_until_stop_drag_after_clear(
    enabled: FakeRobot, dash: Dial, feedback: Dial
) -> None:
    sock = dash(enabled)
    stream = feedback(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    enabled.set_alarms(controller=[17])
    assert enabled.snapshot().robot_mode == 9
    assert enabled.snapshot().dragging is True
    values = packet_where(stream, lambda p: p["robot_mode"] == 9)
    assert values["drag_status"] == 1
    assert values["error_status"] == 1
    assert exchange(sock, "ClearError()") == b"0,{},ClearError();"
    assert enabled.snapshot().robot_mode == 6  # the flag was never cleared
    assert exchange(sock, "StopDrag()") == OK_STOP
    snap = enabled.snapshot()
    assert (snap.dragging, snap.robot_mode) == (False, 5)


def test_servoj_is_ignored_while_dragging(enabled: FakeRobot, dash: Dial, motion: Dial) -> None:
    sock = dash(enabled)
    mot = motion(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    target = ",".join(f"{v + 1.0:.6f}" for v in DEFAULT_JOINTS_DEG)
    mot.sendall(f"ServoJ({target},t=0.1)".encode("ascii"))
    wait_until(lambda: enabled.snapshot().servoj_total == 1, what="the ServoJ recorded")
    snap = enabled.snapshot()
    assert snap.last_servoj_outcome == "ignored"
    assert snap.servo_target_deg is None
    assert snap.joints_deg == DEFAULT_JOINTS_DEG


def test_commands_are_recorded_in_order(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    for command in ("StartDrag()", "StopDrag()"):
        exchange(sock, command)
    assert [r.name for r in enabled.received()] == ["startdrag", "stopdrag"]


# -- the feedback packet --------------------------------------------------------------------------


def test_feedback_in_drag_mode_reports_mode_6_the_flag_brakes_and_the_hand_speeds(
    enabled: FakeRobot, dash: Dial, feedback: Dial
) -> None:
    stream = feedback(enabled)
    sock = dash(enabled)
    before = packet_where(stream, lambda _: True)
    assert (before["robot_mode"], before["drag_status"], before["enable_status"]) == (5, 0, 1)
    assert exchange(sock, "StartDrag()") == OK_START
    values = packet_where(stream, lambda p: p["drag_status"] == 1)
    assert values["robot_mode"] == 6
    assert values["enable_status"] == 1
    assert values["brake_status"] == 0x3F
    assert values["qd_actual_deg_s"] == (0.0,) * 6
    enabled.set_joint_speeds(SPEEDS)
    values = packet_where(stream, lambda p: any(p["qd_actual_deg_s"]))
    assert values["robot_mode"] == 6  # drag wins over "moving"
    assert values["qd_actual_deg_s"] == SPEEDS
    assert values["drag_status"] == 1
    assert exchange(sock, "StopDrag()") == OK_STOP
    values = packet_where(stream, lambda p: p["drag_status"] == 0)
    assert values["robot_mode"] == 5
    assert values["qd_actual_deg_s"] == (0.0,) * 6


def test_set_dragging_switches_drag_mode_directly_and_forgets_the_servo_target(
    enabled: FakeRobot, motion: Dial, feedback: Dial
) -> None:
    stream = feedback(enabled)
    mot = motion(enabled)
    target = ",".join(f"{v + 1.0:.6f}" for v in DEFAULT_JOINTS_DEG)
    mot.sendall(f"ServoJ({target},t=0.5)".encode("ascii"))
    wait_until(lambda: enabled.snapshot().servo_target_deg is not None, what="a servo target")
    enabled.set_dragging(True)
    snap = enabled.snapshot()
    assert (snap.dragging, snap.robot_mode, snap.servo_target_deg) == (True, 6, None)
    packet_where(stream, lambda p: p["drag_status"] == 1 and p["robot_mode"] == 6)
    enabled.set_dragging(False)
    assert enabled.snapshot().dragging is False
    assert enabled.snapshot().robot_mode in (5, 7)
    packet_where(stream, lambda p: p["drag_status"] == 0)


# -- faults ---------------------------------------------------------------------------------------


def test_start_drag_ignored_answers_zero_and_changes_nothing(
    enabled: FakeRobot, dash: Dial
) -> None:
    enabled.faults.start_drag_ignored = True
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    assert enabled.snapshot().dragging is False
    assert enabled.snapshot().robot_mode == 5
    assert [r.name for r in enabled.received()] == ["startdrag"]


def test_start_drag_ignored_answers_zero_even_where_it_would_be_refused(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(initial_enabled=False)
    robot.faults.start_drag_ignored = True
    assert exchange(dash(robot), "StartDrag()") == OK_START
    assert robot.snapshot().dragging is False


def test_stop_drag_ignored_answers_zero_and_drag_goes_on(enabled: FakeRobot, dash: Dial) -> None:
    sock = dash(enabled)
    assert exchange(sock, "StartDrag()") == OK_START
    enabled.faults.stop_drag_ignored = True
    assert exchange(sock, "StopDrag()") == OK_STOP
    assert enabled.snapshot().dragging is True
    enabled.faults.stop_drag_ignored = False
    assert exchange(sock, "StopDrag()") == OK_STOP
    assert enabled.snapshot().dragging is False


def test_start_drag_delay_replies_at_once_and_drag_begins_later_scaled_by_time_scale(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(initial_enabled=True, time_scale=10.0)
    robot.faults.start_drag_delay_s = 3.0  # 0.3 s of real time
    sock = dash(robot)
    assert exchange(sock, "StartDrag()") == OK_START
    assert robot.snapshot().dragging is False  # the reply came first
    wait_until(lambda: robot.snapshot().dragging is True, what="drag mode beginning")
    snap = robot.snapshot()
    assert (snap.robot_mode, snap.joint_speeds_deg_s) == (6, (0.0,) * 6)


@pytest.mark.parametrize("cancel", ["stop_drag", "disable", "estop"])
def test_a_pending_drag_start_is_cancelled(
    make: Callable[..., FakeRobot], dash: Dial, cancel: str
) -> None:
    robot = make(initial_enabled=True, time_scale=10.0)
    robot.faults.start_drag_delay_s = 1.0  # 0.1 s of real time
    sock = dash(robot)
    assert exchange(sock, "StartDrag()") == OK_START
    if cancel == "stop_drag":
        assert exchange(sock, "StopDrag()") == OK_STOP
    elif cancel == "disable":
        assert exchange(sock, "DisableRobot()") == b"0,{},DisableRobot();"
    else:
        robot.press_estop()
    wait_real(0.3)  # well past the delay: a cancelled start must not begin
    assert robot.snapshot().dragging is False


def test_a_pending_drag_start_does_not_begin_if_the_arm_was_disabled_meanwhile(
    make: Callable[..., FakeRobot], dash: Dial
) -> None:
    robot = make(initial_enabled=True, time_scale=10.0)
    robot.faults.start_drag_delay_s = 1.0
    assert exchange(dash(robot), "StartDrag()") == OK_START
    robot.set_power(powered=True, enabled=False)
    wait_real(0.3)
    assert robot.snapshot().dragging is False


def test_drag_mode_not_reported_hides_mode_6_but_not_the_drag_flag(
    enabled: FakeRobot, dash: Dial, feedback: Dial
) -> None:
    stream = feedback(enabled)
    sock = dash(enabled)
    enabled.faults.drag_mode_not_reported = True
    assert exchange(sock, "StartDrag()") == OK_START
    values = packet_where(stream, lambda p: p["drag_status"] == 1)
    assert values["robot_mode"] == 5
    assert mode_of(sock) == 5
    assert enabled.snapshot().robot_mode == 5
    assert enabled.snapshot().dragging is True
    enabled.set_joint_speeds(SPEEDS)
    values = packet_where(stream, lambda p: any(p["qd_actual_deg_s"]))
    assert (values["robot_mode"], values["drag_status"]) == (7, 1)
    assert mode_of(sock) == 7
    enabled.faults.drag_mode_not_reported = False
    assert mode_of(sock) == 6


def test_fault_names_and_defaults_and_reset() -> None:
    faults = Faults()
    assert faults.start_drag_ignored is False
    assert faults.stop_drag_ignored is False
    assert faults.start_drag_delay_s == 0.0
    assert faults.drag_mode_not_reported is False
    faults.start_drag_ignored = True
    faults.stop_drag_ignored = True
    faults.start_drag_delay_s = 2.0
    faults.drag_mode_not_reported = True
    faults.reset()
    assert (
        faults.start_drag_ignored,
        faults.stop_drag_ignored,
        faults.start_drag_delay_s,
        faults.drag_mode_not_reported,
    ) == (False, False, 0.0, False)


# -- unmodelled and malformed ----------------------------------------------------------------------


def test_drag_commands_are_not_unmodelled_and_follow_the_echo_style(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    assert exchange(sock, "startdrag()") == b"0,{},startdrag();"  # names are case-insensitive
    assert exchange(sock, "StopDrag()") == OK_STOP
    assert enabled.snapshot().unmodelled_commands == ()
    enabled.faults.echo_style = EchoStyle.NORMALISED
    assert exchange(sock, "startdrag()") == b"0,{},StartDrag();"


def test_a_forced_error_id_and_silence_apply_to_the_drag_commands_as_to_any_other(
    enabled: FakeRobot, dash: Dial
) -> None:
    sock = dash(enabled)
    enabled.faults.error_id_by_command = {"startdrag": -7}
    assert exchange(sock, "StartDrag()") == b"-7,{},StartDrag();"
    assert enabled.snapshot().dragging is False
    enabled.faults.error_id_by_command = {}
    enabled.faults.silent_commands = frozenset({"stopdrag"})
    sock.sendall(b"StopDrag()")
    wait_until(lambda: len(enabled.received()) == 2, what="the command recorded")
    sock.settimeout(0.2)
    with pytest.raises(TimeoutError):
        sock.recv(10)


# -- the standalone process ------------------------------------------------------------


def test_the_control_line_drives_drag_mode_and_the_drag_faults() -> None:
    sim = SimProcess()
    try:
        sim.ok("set_power", powered=True, enabled=True)
        sim.ok("set_dragging", dragging=True)
        snap = sim.ok("snapshot")
        assert (snap["dragging"], snap["robot_mode"]) == (True, 6)
        sim.ok("set_dragging", dragging=False)
        assert sim.ok("snapshot")["dragging"] is False
        assert sim.call("set_dragging", dragging="yes")["ok"] is False
        assert sim.call("set_dragging")["ok"] is False
        sim.ok("set_fault", name="start_drag_ignored", value=True)
        sim.ok("set_fault", name="stop_drag_ignored", value=True)
        sim.ok("set_fault", name="start_drag_delay_s", value=0.5)
        sim.ok("set_fault", name="drag_mode_not_reported", value=True)
        assert sim.call("set_fault", name="start_drag_delay_s", value="soon")["ok"] is False
        assert sim.call("set_fault", name="start_drag_ignored", value=1)["ok"] is False
        sim.ok("set_dragging", dragging=True)
        assert sim.ok("snapshot")["robot_mode"] == 5  # drag_mode_not_reported took effect
        assert sim.ok("reset_faults") is None
        assert sim.ok("snapshot")["robot_mode"] == 6
    finally:
        sim.kill()
