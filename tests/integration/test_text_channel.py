"""TextChannel against the fake robot and against a minimal raw server."""

import socket
import threading
import time

import pytest

from backend.robot.errors import (
    ConnectFailed,
    ConnectionClosed,
    MalformedReply,
    ReplyTimeout,
    TransportError,
)
from backend.robot.transport import Exchange, TextChannel
from backend.sim import FakeRobot
from tests.support import wait_until


def channel(robot: FakeRobot, **kwargs: object) -> TextChannel:
    return TextChannel(robot.host, robot.dashboard_port, **kwargs)  # type: ignore[arg-type]


def test_request_and_reply(fake_robot: FakeRobot) -> None:
    with channel(fake_robot) as ch:
        assert ch.is_connected
        assert ch.host == fake_robot.host
        assert ch.port == fake_robot.dashboard_port
        assert ch.requests_sent == 0
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
        assert ch.request("GetErrorID()") == "0,{[[],[],[],[],[],[],[]]},GetErrorID()"
        assert ch.requests_sent == 2
    assert not ch.is_connected


def test_the_command_is_sent_exactly_with_nothing_appended() -> None:
    received: list[bytes] = []
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        with conn:
            conn.settimeout(2.0)
            received.append(conn.recv(1024))
            conn.sendall(b"0,{4},RobotMode();")
            conn.settimeout(0.3)
            try:
                extra = conn.recv(1024)
            except TimeoutError:
                extra = b""
            if extra:  # an empty read is the client closing, which is fine
                received.append(extra)

    thread = threading.Thread(target=serve, name="raw-server-test")
    thread.start()
    with TextChannel("127.0.0.1", server.getsockname()[1]) as ch:
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
    thread.join(5.0)
    server.close()
    assert received == [b"RobotMode()"]


def test_connect_is_a_no_op_when_connected_and_close_is_idempotent(fake_robot: FakeRobot) -> None:
    ch = channel(fake_robot)
    ch.connect()
    ch.request("RobotMode()")
    ch.connect()
    assert ch.is_connected
    assert ch.requests_sent == 1
    ch.close()
    ch.close()
    assert not ch.is_connected
    ch.connect()  # reconnecting resets the counter
    assert ch.requests_sent == 0
    ch.close()
    wait_until(lambda: fake_robot.snapshot().connections_total["dashboard"] == 2, what="accept")


def test_connect_refused(fake_robot: FakeRobot) -> None:
    fake_robot.set_listening("dashboard", False)
    ch = channel(fake_robot, connect_timeout_s=5.0)
    with pytest.raises(ConnectFailed) as info:
        ch.connect()
    # Windows takes about 2 s to refuse a connection and may report it as a timeout.
    assert info.value.reason in ("refused", "timeout")
    assert info.value.port == fake_robot.dashboard_port
    assert not ch.is_connected


def test_request_without_a_connection_raises_connection_closed(fake_robot: FakeRobot) -> None:
    ch = channel(fake_robot)
    with pytest.raises(ConnectionClosed):
        ch.request("RobotMode()")
    assert fake_robot.received() == ()


def test_non_ascii_command_is_a_value_error_and_nothing_is_sent(fake_robot: FakeRobot) -> None:
    with channel(fake_robot) as ch:
        with pytest.raises(ValueError, match=r"."):
            ch.request("RobotMode(é)")
        assert ch.is_connected
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
    assert [r.text for r in fake_robot.received()] == ["RobotMode()"]


def test_reply_followed_by_crlf_does_not_confuse_the_next_request(fake_robot: FakeRobot) -> None:
    fake_robot.faults.reply_suffix = b"\r\n"
    seen: list[Exchange] = []
    with channel(fake_robot, observer=seen.append) as ch:
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
        assert ch.request("GetAngle()").startswith("0,{106.075073,")
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
    assert [e.outcome for e in seen] == ["reply", "reply", "reply"]
    assert all(e.stale.strip() == "" for e in seen)


def test_stale_bytes_are_discarded_and_recorded(fake_robot: FakeRobot) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{4},RobotMode();0,{99},Late();"}
    seen: list[Exchange] = []
    with channel(fake_robot, observer=seen.append) as ch:
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"
        fake_robot.faults.raw_reply_by_command = {}
        # the late reply must never be paired with this request
        assert ch.request("GetAngle()").startswith("0,{106.075073,")
    assert seen[0].stale == ""
    assert seen[1].stale == "0,{99},Late();"


def test_whitespace_before_a_reply_is_dropped(fake_robot: FakeRobot) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b" \r\n 0,{4},RobotMode();"}
    with channel(fake_robot) as ch:
        assert ch.request("RobotMode()") == "0,{4},RobotMode()"


def test_timeout_closes_the_channel_and_carries_the_partial_bytes(fake_robot: FakeRobot) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"0,{4"}
    seen: list[Exchange] = []
    ch = channel(fake_robot, observer=seen.append)
    ch.connect()
    start = time.perf_counter()
    with pytest.raises(ReplyTimeout) as info:
        ch.request("RobotMode()", timeout_s=0.3)
    elapsed = time.perf_counter() - start
    assert 0.25 <= elapsed < 1.0
    assert info.value.partial == b"0,{4"
    assert info.value.timeout_s == 0.3
    assert info.value.host == fake_robot.host
    assert info.value.port == fake_robot.dashboard_port
    assert str(fake_robot.dashboard_port) in str(info.value)
    assert str(info.value).isascii()
    assert not ch.is_connected
    assert [(e.outcome, e.reply) for e in seen] == [("timeout", "0,{4")]


def test_silent_robot_times_out_with_no_bytes(fake_robot: FakeRobot) -> None:
    fake_robot.faults.silent_commands = frozenset({"robotmode"})
    ch = channel(fake_robot)
    ch.connect()
    with pytest.raises(ReplyTimeout) as info:
        ch.request("RobotMode()", timeout_s=0.2)
    assert info.value.partial == b""
    assert not ch.is_connected


def test_the_deadline_is_measured_from_the_send_not_per_read(fake_robot: FakeRobot) -> None:
    fake_robot.faults.reply_delay_s = 1.0
    ch = channel(fake_robot)
    ch.connect()
    start = time.perf_counter()
    with pytest.raises(ReplyTimeout):
        ch.request("RobotMode()", timeout_s=0.3)
    assert time.perf_counter() - start < 0.8


def test_peer_close_is_connection_closed_and_closes_the_channel(fake_robot: FakeRobot) -> None:
    fake_robot.faults.close_on_commands = frozenset({"robotmode"})
    seen: list[Exchange] = []
    ch = channel(fake_robot, observer=seen.append)
    ch.connect()
    with pytest.raises(ConnectionClosed) as info:
        ch.request("RobotMode()")
    assert info.value.partial == b""
    assert isinstance(info.value, TransportError)
    assert not ch.is_connected
    assert [e.outcome for e in seen] == ["closed"]


def test_peer_close_with_partial_bytes() -> None:
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        conn.settimeout(2.0)
        conn.recv(1024)
        conn.sendall(b"0,{4")
        conn.close()

    thread = threading.Thread(target=serve, name="raw-server-test")
    thread.start()
    ch = TextChannel("127.0.0.1", server.getsockname()[1])
    ch.connect()
    with pytest.raises(ConnectionClosed) as info:
        ch.request("RobotMode()")
    thread.join(5.0)
    server.close()
    assert info.value.partial == b"0,{4"
    assert not ch.is_connected


def test_dropped_connection_on_the_next_request(fake_robot: FakeRobot) -> None:
    ch = channel(fake_robot)
    ch.connect()
    assert ch.request("RobotMode()") == "0,{4},RobotMode()"
    fake_robot.drop_connections("dashboard")
    wait_until(lambda: fake_robot.snapshot().connections_open["dashboard"] == 0, what="drop")
    with pytest.raises(ConnectionClosed):
        ch.request("RobotMode()")
    assert not ch.is_connected


def test_more_than_the_frame_limit_without_a_terminator_is_malformed(fake_robot: FakeRobot) -> None:
    fake_robot.faults.raw_reply_by_command = {"robotmode": b"x" * 70000}
    ch = channel(fake_robot)
    ch.connect()
    with pytest.raises(MalformedReply):
        ch.request("RobotMode()", timeout_s=2.0)
    assert not ch.is_connected


def test_observer_sees_every_exchange_exactly_once(fake_robot: FakeRobot) -> None:
    seen: list[Exchange] = []
    with channel(fake_robot, observer=seen.append) as ch:
        ch.request("RobotMode()")
        ch.request("GetAngle()")
        fake_robot.faults.silent_commands = frozenset({"getpose"})
        with pytest.raises(ReplyTimeout):
            ch.request("GetPose()", timeout_s=0.2)
    assert [e.seq for e in seen] == [1, 2, 3]
    assert [e.command for e in seen] == ["RobotMode()", "GetAngle()", "GetPose()"]
    assert [e.outcome for e in seen] == ["reply", "reply", "timeout"]
    assert seen[0].reply == "0,{4},RobotMode()"
    assert all(e.t_done_ns >= e.t_send_ns > 0 for e in seen)
    assert seen[0].t_done_ns <= seen[1].t_send_ns


def test_observer_is_not_called_for_a_request_that_was_never_sent(fake_robot: FakeRobot) -> None:
    seen: list[Exchange] = []
    with channel(fake_robot, observer=seen.append) as ch, pytest.raises(ValueError, match=r"."):
        ch.request("RobotMode(é)")
    assert seen == []
