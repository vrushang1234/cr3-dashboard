"""T1.2b criterion 9: each [M1] fault of fake-robot.md section 6 does what its row says."""

import contextlib
import socket
import time

import pytest

from backend.sim import (
    EchoStyle,
    FakeRobot,
    Faults,
    IkFailureMode,
    MultiClientPolicy,
    TcpModeFault,
)
from tests.support import (
    DEFAULT_JOINTS_DEG,
    PACKET_SIZE,
    TEST_VALUE,
    connect,
    exchange,
    read_packets,
    read_to_eof,
    read_until,
    unpack_packet,
)

LOADED_S = 20.0
NOT_TCP = b"-2,{not tcp mode or system is starting}"
Q = ",".join(f"{v:.6f}" for v in DEFAULT_JOINTS_DEG)


def no_bytes(sock: socket.socket, wait_s: float = 0.3) -> bool:
    """True if nothing arrives within `wait_s` and the connection stays open."""
    sock.settimeout(wait_s)
    try:
        sock.recv(10)  # data or end of stream both mean "not quiet"
    except TimeoutError:
        return True
    return False


def is_eof(sock: socket.socket) -> bool:
    return read_to_eof(sock) == b""


def ps(user: int = 0, tool: int = 0) -> str:
    return f"PositiveSolution({Q},{user},{tool})"


def ik() -> str:
    pose = "209.059334,-305.371429,376.152870,-173.162660,0.823417,117.294183"
    return f"InverseSolution({pose},0,0,1,{{{Q}}})"


@pytest.fixture
def dash(fake_robot: FakeRobot) -> socket.socket:
    sock = connect(fake_robot.host, fake_robot.dashboard_port)
    yield sock
    sock.close()


def test_defaults_and_reset() -> None:
    faults = Faults()
    assert faults.tcp_mode is TcpModeFault.NONE
    assert faults.reply_delay_s == 0.0
    assert faults.reply_delay_by_command == {}
    assert faults.silent_commands == frozenset()
    assert faults.close_on_commands == frozenset()
    assert faults.raw_reply_by_command == {}
    assert faults.error_id_by_command == {}
    assert faults.echo_style is EchoStyle.EXACT
    assert faults.reply_suffix == b""
    assert faults.error_id_list_spaces is False
    assert faults.dashboard_multi_client is MultiClientPolicy.ALLOW
    assert faults.ik_failure is IkFailureMode.ERROR_ONLY
    assert faults.ik_fail_always is False
    assert faults.ik_fail_after_calls is None
    assert faults.fk_offset_mm == (0.0, 0.0, 0.0)
    assert faults.ik_joint_offset_deg == 0.0
    assert faults.kinematics_delay_s == 0.0
    assert faults.feedback_silent is False
    assert faults.feedback_stop_after_packets is None
    assert faults.feedback_junk_prefix_bytes == 0
    assert faults.feedback_corrupt_every is None
    assert faults.feedback_bad_size_every is None
    assert faults.feedback_multi_client is MultiClientPolicy.ALLOW
    faults.tcp_mode = TcpModeFault.ERROR_REPLY
    faults.reply_suffix = b"\r\n"
    faults.feedback_silent = True
    faults.silent_commands = frozenset({"x"})
    faults.reset()
    assert faults.tcp_mode is TcpModeFault.NONE
    assert faults.reply_suffix == b""
    assert faults.feedback_silent is False
    assert faults.silent_commands == frozenset()


# -- dashboard ---------------------------------------------------------------------------------


def test_close_on_connect(fake_robot: FakeRobot) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.CLOSE_ON_CONNECT
    with connect(fake_robot.host, fake_robot.dashboard_port) as sock:
        start = time.perf_counter()
        with contextlib.suppress(OSError):
            sock.sendall(b"RobotMode()")
        assert is_eof(sock)
        assert time.perf_counter() - start < 0.5
    assert fake_robot.received() == ()
    assert fake_robot.snapshot().connections_total["dashboard"] == 1
    assert fake_robot.snapshot().connections_open["dashboard"] == 0
    # feedback is unaffected
    with connect(fake_robot.host, fake_robot.feedback_port) as feed:
        assert len(read_packets(feed, 2)) == 2


def test_error_reply_has_echo_and_semicolon_and_keeps_the_connection(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY
    assert exchange(dash, "RobotMode()") == NOT_TCP + b",RobotMode();"
    assert exchange(dash, "GetPose()") == NOT_TCP + b",GetPose();"


def test_bare_error_reply_has_no_echo_and_no_semicolon(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY_BARE
    dash.sendall(b"RobotMode()")
    data = b""
    deadline = time.perf_counter() + 0.5
    dash.settimeout(0.5)
    while len(data) < len(NOT_TCP) and time.perf_counter() < deadline:
        data += dash.recv(100)
    assert data == NOT_TCP
    dash.settimeout(0.3)
    with pytest.raises(TimeoutError):  # nothing more, and the connection stays open
        dash.recv(10)


def test_reply_delay(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.reply_delay_s = 0.2
    start = time.perf_counter()
    exchange(dash, "RobotMode()")
    assert time.perf_counter() - start >= 0.19


def test_reply_delay_by_command_and_wildcard(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.reply_delay_by_command = {"getangle": 0.25}
    start = time.perf_counter()
    exchange(dash, "RobotMode()")
    assert time.perf_counter() - start < 0.2
    start = time.perf_counter()
    exchange(dash, "GetAngle()")
    assert time.perf_counter() - start >= 0.24
    fake_robot.faults.reply_delay_by_command = {"*": 0.2}
    start = time.perf_counter()
    exchange(dash, "RobotMode()")
    assert time.perf_counter() - start >= 0.19


def test_silent_commands_are_read_and_never_answered(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    fake_robot.faults.silent_commands = frozenset({"robotmode"})
    dash.sendall(b"RobotMode()")
    assert no_bytes(dash)
    assert [r.name for r in fake_robot.received()] == ["robotmode"]
    assert exchange(dash, "GetAngle()").startswith(b"0,{")  # others are still answered


def test_silent_wildcard(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.silent_commands = frozenset({"*"})
    dash.sendall(b"GetAngle()")
    assert no_bytes(dash)


def test_close_on_commands(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.close_on_commands = frozenset({"getpose"})
    assert exchange(dash, "RobotMode()") == b"0,{4},RobotMode();"
    dash.sendall(b"GetPose()")
    assert is_eof(dash)
    assert [r.name for r in fake_robot.received()] == ["robotmode", "getpose"]


def test_raw_reply(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"hello;"}
    assert exchange(dash, "RobotMode()") == b"hello;"
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{42},RobotMode();"}
    assert exchange(dash, "RobotMode()") == b"0,{42},RobotMode();"
    assert exchange(dash, "GetTerminal485()") == b"0,{115200,N,1},GetTerminal485();"


def test_error_id_by_command(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.error_id_by_command = {"getterminal485": -10000, "robotmode": -1}
    assert exchange(dash, "GetTerminal485()") == b"-10000,{},GetTerminal485();"
    assert exchange(dash, "RobotMode()") == b"-1,{},RobotMode();"
    assert exchange(dash, "GetErrorID()").startswith(b"0,{[[")


def test_evaluation_order(fake_robot: FakeRobot, dash: socket.socket) -> None:
    faults = fake_robot.faults
    faults.raw_reply_by_command = {"robotmode": b"raw;"}
    faults.error_id_by_command = {"robotmode": -1}
    assert exchange(dash, "RobotMode()") == b"raw;"  # raw before error id
    faults.silent_commands = frozenset({"robotmode"})
    faults.close_on_commands = frozenset({"robotmode"})
    dash.sendall(b"RobotMode()")
    assert no_bytes(dash)  # silent before close
    faults.tcp_mode = TcpModeFault.ERROR_REPLY
    assert exchange(dash, "RobotMode()") == NOT_TCP + b",RobotMode();"  # tcp mode first


def test_normalised_echo(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.echo_style = EchoStyle.NORMALISED
    assert exchange(dash, "robotmode()") == b"0,{4},RobotMode();"
    assert exchange(dash, "GETERRORID()") == b"0,{[[],[],[],[],[],[],[]]},GetErrorID();"
    assert exchange(dash, "GetPose(User=0,Tool=0)").endswith(b"},GetPose(User=0,Tool=0);")
    reply = exchange(dash, f"positivesolution({Q.replace('106.075073', '106.075')}, 0,0)")
    assert reply.endswith(
        b"},PositiveSolution(106.075000,2.879166,68.326088,16.651398,-96.545937,78.707039,0,0);"
    )
    reply = exchange(dash, "InverseSolution(1.5,2,3,4,5,6,0,0,1,{1.5,2,3,4,5,6})")
    assert reply == (b"-1,{},InverseSolution(1.500000,2,3,4,5,6,0,0,1,{1.5,2,3,4,5,6});")


def test_exact_echo_keeps_the_text(dash: socket.socket) -> None:
    command = "inversesolution(1.5,2,3,4,5,6,0,0,1,{1.5,2,3,4,5,6})"
    assert exchange(dash, command) == f"-1,{{}},{command};".encode("ascii")


def test_reply_suffix(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.reply_suffix = b"\r\n"
    dash.sendall(b"RobotMode()")
    assert read_until(dash, b"\n") == b"0,{4},RobotMode();\r\n"
    fake_robot.faults.tcp_mode = TcpModeFault.ERROR_REPLY
    dash.sendall(b"RobotMode()")
    assert read_until(dash, b"\n") == NOT_TCP + b",RobotMode();\r\n"


def test_error_id_list_with_spaces(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.error_id_list_spaces = True
    assert exchange(dash, "GetErrorID()") == (b"0,{[[], [], [], [], [], [], []]},GetErrorID();")
    fake_robot.set_alarms(controller=[17, -2], servo={3: [10, 11]})
    assert exchange(dash, "GetErrorID()") == (
        b"0,{[[17, -2], [], [], [10, 11], [], [], []]},GetErrorID();"
    )


def test_multi_client_allow(fake_robot: FakeRobot) -> None:
    with (
        connect(fake_robot.host, fake_robot.dashboard_port) as a,
        connect(fake_robot.host, fake_robot.dashboard_port) as b,
    ):
        assert exchange(a, "RobotMode()") == b"0,{4},RobotMode();"
        assert exchange(b, "RobotMode()") == b"0,{4},RobotMode();"
        assert exchange(a, "RobotMode()") == b"0,{4},RobotMode();"


def test_multi_client_close_new(fake_robot: FakeRobot) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW
    with connect(fake_robot.host, fake_robot.dashboard_port) as a:
        assert exchange(a, "RobotMode()") == b"0,{4},RobotMode();"
        with connect(fake_robot.host, fake_robot.dashboard_port) as b:
            assert is_eof(b)
        assert exchange(a, "RobotMode()") == b"0,{4},RobotMode();"
    assert fake_robot.snapshot().connections_total["dashboard"] == 2


def test_multi_client_drop_old(fake_robot: FakeRobot) -> None:
    fake_robot.faults.dashboard_multi_client = MultiClientPolicy.DROP_OLD
    with connect(fake_robot.host, fake_robot.dashboard_port) as a:
        assert exchange(a, "RobotMode()") == b"0,{4},RobotMode();"
        with connect(fake_robot.host, fake_robot.dashboard_port) as b:
            assert exchange(b, "RobotMode()") == b"0,{4},RobotMode();"
            assert is_eof(a)
            assert exchange(b, "RobotMode()") == b"0,{4},RobotMode();"


# -- kinematics faults -------------------------------------------------------------------------


def test_ik_fail_always_error_only(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.ik_fail_always = True
    assert exchange(dash, ik()) == f"-1,{{}},{ik()};".encode("ascii")
    assert fake_robot.snapshot().controller_alarms == ()
    assert fake_robot.snapshot().robot_mode == 4
    assert exchange(dash, ps()).startswith(b"0,{")  # forward kinematics is not affected


def test_ik_failure_with_alarm_raises_alarm_17(fake_robot: FakeRobot, dash: socket.socket) -> None:
    fake_robot.faults.ik_fail_always = True
    fake_robot.faults.ik_failure = IkFailureMode.ERROR_AND_ALARM
    assert exchange(dash, ik()).startswith(b"-1,{},")
    assert fake_robot.snapshot().controller_alarms == (17,)
    assert fake_robot.snapshot().robot_mode == 9
    assert exchange(dash, "RobotMode()") == b"0,{9},RobotMode();"
    assert exchange(dash, "GetErrorID()") == b"0,{[[17],[],[],[],[],[],[]]},GetErrorID();"


def test_ik_fail_after_calls_counts_from_when_it_was_set(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    assert exchange(dash, ik()).startswith(b"0,{")  # a call before the value is set
    fake_robot.faults.ik_fail_after_calls = 3
    assert exchange(dash, ik()).startswith(b"0,{")
    assert exchange(dash, ik()).startswith(b"0,{")
    assert exchange(dash, ik()).startswith(b"-1,{},")
    assert exchange(dash, ik()).startswith(b"-1,{},")
    assert exchange(dash, ps()).startswith(b"0,{")
    fake_robot.faults.ik_fail_after_calls = 2  # setting it again restarts the count
    assert exchange(dash, ik()).startswith(b"0,{")
    assert exchange(dash, ik()).startswith(b"-1,{},")
    fake_robot.faults.ik_fail_after_calls = None
    assert exchange(dash, ik()).startswith(b"0,{")


def test_fk_offset_only_changes_positive_solution(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    plain = [float(v) for v in exchange(dash, ps())[3:].split(b"}")[0].decode().split(",")]
    fake_robot.faults.fk_offset_mm = (1.0, -2.0, 3.5)
    shifted = [float(v) for v in exchange(dash, ps())[3:].split(b"}")[0].decode().split(",")]
    assert shifted[:3] == pytest.approx([plain[0] + 1.0, plain[1] - 2.0, plain[2] + 3.5], abs=2e-6)
    assert shifted[3:] == pytest.approx(plain[3:], abs=1e-9)
    get_pose = [
        float(v) for v in exchange(dash, "GetPose()")[3:].split(b"}")[0].decode().split(",")
    ]
    assert get_pose == pytest.approx(plain, abs=1e-9)


def test_ik_joint_offset_only_changes_j1(fake_robot: FakeRobot, dash: socket.socket) -> None:
    plain = [float(v) for v in exchange(dash, ik())[3:].split(b"}")[0].decode().split(",")]
    fake_robot.faults.ik_joint_offset_deg = 0.5
    shifted = [float(v) for v in exchange(dash, ik())[3:].split(b"}")[0].decode().split(",")]
    assert shifted[0] == pytest.approx(plain[0] + 0.5, abs=2e-6)
    assert shifted[1:] == pytest.approx(plain[1:], abs=1e-9)


def test_kinematics_delay_applies_to_both_solutions_only(
    fake_robot: FakeRobot, dash: socket.socket
) -> None:
    fake_robot.faults.kinematics_delay_s = 0.2
    for command in (ps(), ik()):
        start = time.perf_counter()
        exchange(dash, command)
        assert time.perf_counter() - start >= 0.19
    start = time.perf_counter()
    exchange(dash, "GetPose()")
    assert time.perf_counter() - start < 0.15


# -- feedback faults ---------------------------------------------------------------------------


def test_feedback_silent(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_silent = True
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        assert no_bytes(sock, 0.4)
        assert fake_robot.snapshot().connections_open["feedback"] == 1


def test_feedback_stop_after_packets_keeps_the_connection_open(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_stop_after_packets = 20
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        assert len(read_packets(sock, 20)) == 20
        assert no_bytes(sock, 0.4)  # nothing more, and no EOF


def test_feedback_stop_after_packets_applies_per_connection(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_stop_after_packets = 5
    for _ in range(2):
        with connect(fake_robot.host, fake_robot.feedback_port) as sock:
            assert len(read_packets(sock, 5)) == 5
            assert no_bytes(sock, 0.1)


def test_feedback_junk_prefix(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_junk_prefix_bytes = 100
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        data = b""
        while len(data) < 100 + 3 * PACKET_SIZE:
            data += sock.recv(65536)
    assert data[:100] == b"\x55" * 100
    for i in range(3):
        packet = data[100 + i * PACKET_SIZE : 100 + (i + 1) * PACKET_SIZE]
        assert unpack_packet(packet)["test_value"] == TEST_VALUE
        assert unpack_packet(packet)["message_size"] == 1440


def test_feedback_corrupt_every_third_packet(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_corrupt_every = 3
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        packets = [unpack_packet(p) for p in read_packets(sock, 12)]
    for number, packet in enumerate(packets, 1):
        assert packet["message_size"] == 1440
        assert packet["test_value"] == (0 if number % 3 == 0 else TEST_VALUE), number


def test_feedback_bad_size_every_second_packet(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_bad_size_every = 2
    with connect(fake_robot.host, fake_robot.feedback_port) as sock:
        packets = [unpack_packet(p) for p in read_packets(sock, 8)]
    for number, packet in enumerate(packets, 1):
        assert packet["message_size"] == (1441 if number % 2 == 0 else 1440), number
        assert packet["test_value"] == TEST_VALUE


def test_feedback_fault_counters_restart_on_each_connection(fake_robot: FakeRobot) -> None:
    fake_robot.faults.feedback_corrupt_every = 2
    for _ in range(2):
        with connect(fake_robot.host, fake_robot.feedback_port) as sock:
            packets = [unpack_packet(p) for p in read_packets(sock, 4)]
        assert [p["test_value"] == 0 for p in packets] == [False, True, False, True]


def test_feedback_multi_client_policies(fake_robot: FakeRobot) -> None:
    # Every wait here ends on an event (a packet, a close) and is only bounded by a deadline that
    # a machine running many test processes at once cannot exhaust.
    with (
        connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as a,
        connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as b,
    ):
        assert len(read_packets(a, 3, LOADED_S)) == 3
        assert len(read_packets(b, 3, LOADED_S)) == 3
    fake_robot.faults.feedback_multi_client = MultiClientPolicy.CLOSE_NEW
    with connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as a:
        assert len(read_packets(a, 3, LOADED_S)) == 3
        with connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as b:
            assert read_to_eof(b, LOADED_S) == b""
        assert len(read_packets(a, 3, LOADED_S)) == 3
    fake_robot.faults.feedback_multi_client = MultiClientPolicy.DROP_OLD
    with connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as a:
        assert len(read_packets(a, 3, LOADED_S)) == 3
        with connect(fake_robot.host, fake_robot.feedback_port, LOADED_S) as b:
            assert len(read_packets(b, 3, LOADED_S)) == 3
            # the old connection is closed: it can still hold buffered packets, then it ends
            assert len(read_to_eof(a, LOADED_S)) % PACKET_SIZE == 0


def test_reply_trickle_sends_bytes_without_ever_completing_a_reply(fake_robot: FakeRobot) -> None:
    fake_robot.faults.reply_trickle_interval_s = 0.01
    with socket.create_connection((fake_robot.host, fake_robot.dashboard_port), timeout=2.0) as s:
        s.sendall(b"RobotMode()")
        received = b""
        deadline = time.perf_counter() + 0.3
        while time.perf_counter() < deadline:
            s.settimeout(0.05)
            with contextlib.suppress(TimeoutError):
                received += s.recv(100)
        fake_robot.faults.reply_trickle_interval_s = 0.0  # ends the trickle
    assert len(received) >= 5
    assert set(received) == {ord("x")}  # never a ';'
