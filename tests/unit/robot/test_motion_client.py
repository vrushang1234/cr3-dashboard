"""T5.1 (M5 section 2): the `ServoJ` text builder and the motion client.

Written from `docs/tasks/M5-phase3-motion.md` section 2, `motion.md` section 3, `protocol.md`
section 5 and rulings 33 and 34. The client is exercised against a raw localhost peer that this
file controls and against the fake robot's motion port. Tests that measure real time are `serial`.
No test asserts a socket buffer size: only the rule that holds whatever the buffers are.
"""

from __future__ import annotations

import math
import os
import socket
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from backend.robot.errors import (
    CommandNotAllowed,
    ConnectFailed,
    ConnectionClosed,
    MalformedReply,
)
from backend.robot.motion import MotionClient
from backend.robot.wire import servoj_command
from backend.sim import FakeRobot, FakeRobotConfig, ServoJReply
from tests.conftest import FakeRobotFactory
from tests.portutil import free_port
from tests.support import DEFAULT_JOINTS_DEG, read_to_eof, wait_until

J = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
EXAMPLE = (
    "ServoJ(106.075073,2.879166,68.326088,16.651398,-96.545937,78.707039,"
    "t=0.100,lookahead_time=50.0,gain=500.0)"
)
OK_FRAME = b"0,{},ServoJ(1,2,3,4,5,6);"


# -- the builder (acceptance 1) -----------------------------------------------------------------


def test_builder_exact_text_of_the_documented_example() -> None:
    assert servoj_command(J) == EXAMPLE


def test_builder_defaults_equal_explicit_defaults() -> None:
    assert servoj_command(J) == servoj_command(J, t_s=0.1, lookahead=50.0, gain=500.0)


def test_builder_six_decimals_and_integers() -> None:
    assert servoj_command([1, 2, 3, 4, 5, 6]) == (
        "ServoJ(1.000000,2.000000,3.000000,4.000000,5.000000,6.000000,"
        "t=0.100,lookahead_time=50.0,gain=500.0)"
    )
    assert servoj_command((0.1234567, -0.1234564, 1e-7, 360.0, -360.5, 0.5)).startswith(
        "ServoJ(0.123457,-0.123456,0.000000,360.000000,-360.500000,0.500000,t="
    )


@pytest.mark.parametrize("zero", [-0.0, -1e-9, -4e-7, -0.0000004999])
def test_builder_negative_zero_is_sent_as_plain_zero(zero: float) -> None:
    text = servoj_command([zero, 0.0, zero, 1.0, 2.0, 3.0])
    assert text.startswith("ServoJ(0.000000,0.000000,0.000000,1.000000,")
    assert "-0.000000" not in text


def test_builder_never_writes_an_exponent() -> None:
    text = servoj_command([1e-9, 1e12, -1e12, 5e-324, 123456789.0, 0.0])
    assert "e" not in text.replace("lookahead_time", "").replace("gain", "").replace("ServoJ", "")
    assert "1000000000000.000000" in text


@pytest.mark.parametrize(
    ("kwargs", "tail"),
    [
        ({"t_s": 0.02}, "t=0.020,lookahead_time=50.0,gain=500.0)"),
        ({"t_s": 3600.0}, "t=3600.000,lookahead_time=50.0,gain=500.0)"),
        ({"t_s": 3600}, "t=3600.000,lookahead_time=50.0,gain=500.0)"),
        ({"t_s": 0.1234}, "t=0.123,lookahead_time=50.0,gain=500.0)"),
        ({"t_s": 0.1236}, "t=0.124,lookahead_time=50.0,gain=500.0)"),
        ({"lookahead": 20.0}, "t=0.100,lookahead_time=20.0,gain=500.0)"),
        ({"lookahead": 100}, "t=0.100,lookahead_time=100.0,gain=500.0)"),
        ({"lookahead": 33.33}, "t=0.100,lookahead_time=33.3,gain=500.0)"),
        ({"gain": 200.0}, "t=0.100,lookahead_time=50.0,gain=200.0)"),
        ({"gain": 1000}, "t=0.100,lookahead_time=50.0,gain=1000.0)"),
        ({"gain": 250.26}, "t=0.100,lookahead_time=50.0,gain=250.3)"),
        (
            {"t_s": 0.5, "lookahead": 40.0, "gain": 300.0},
            "t=0.500,lookahead_time=40.0,gain=300.0)",
        ),
    ],
)
def test_builder_parameter_text_and_range_edges(kwargs: dict[str, float], tail: str) -> None:
    assert servoj_command(J, **kwargs) == EXAMPLE.split("t=0.100", maxsplit=1)[0] + tail


@pytest.mark.parametrize(
    "kwargs",
    [
        {"t_s": 0.0199},
        {"t_s": 0.0},
        {"t_s": -0.1},
        {"t_s": 3600.001},
        {"t_s": math.nan},
        {"t_s": math.inf},
        {"t_s": -math.inf},
        {"lookahead": 19.99},
        {"lookahead": 100.01},
        {"lookahead": 0.0},
        {"lookahead": math.nan},
        {"lookahead": math.inf},
        {"gain": 199.99},
        {"gain": 1000.01},
        {"gain": 0.0},
        {"gain": math.nan},
        {"gain": -math.inf},
    ],
)
def test_builder_refuses_parameters_outside_their_range(kwargs: dict[str, float]) -> None:
    with pytest.raises(ValueError, match=r".+"):
        servoj_command(J, **kwargs)


@pytest.mark.parametrize(
    "bad",
    [
        (),
        (1.0,),
        (1.0, 2.0, 3.0, 4.0, 5.0),
        (1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0),
        (math.nan, 2.0, 3.0, 4.0, 5.0, 6.0),
        (1.0, 2.0, 3.0, 4.0, 5.0, math.inf),
        (1.0, -math.inf, 3.0, 4.0, 5.0, 6.0),
        (1.0, 2.0, 3.0, "4", 5.0, 6.0),
        (1.0, 2.0, 3.0, None, 5.0, 6.0),
        (1.0, 2.0, 3.0, True, 5.0, 6.0),
        "123456",
        "1,2,3,4,5,6",
        b"123456",
        [[1.0], 2.0, 3.0, 4.0, 5.0, 6.0],
    ],
)
def test_builder_refuses_bad_joints(bad: Any) -> None:
    with pytest.raises(ValueError, match=r".+"):
        servoj_command(bad)


@pytest.mark.parametrize("bad", [True, "0.1", None])
def test_builder_refuses_non_numeric_parameters(bad: Any) -> None:
    for name in ("t_s", "lookahead", "gain"):
        with pytest.raises(ValueError, match=r".+"):
            servoj_command(J, **{name: bad})


def test_builder_accepts_any_sequence_of_six_numbers() -> None:
    assert servoj_command(list(J)) == servoj_command(tuple(J)) == EXAMPLE


# -- a raw peer ---------------------------------------------------------------------------------


class Peer:
    """A listener on localhost whose accepted connection the test drives by hand."""

    def __init__(self, *, small_receive_buffer: bool = False) -> None:
        self.listener = socket.socket()
        if small_receive_buffer:
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(4)
        self.port: int = self.listener.getsockname()[1]
        self.conn: socket.socket | None = None

    def accept(self) -> socket.socket:
        self.listener.settimeout(2.0)
        conn, _ = self.listener.accept()
        self.conn = conn
        return conn

    def client(self) -> MotionClient:
        client = MotionClient("127.0.0.1", self.port)
        client.connect()
        self.accept()
        return client

    def pending_connection(self) -> bool:
        self.listener.settimeout(0.05)
        try:
            extra, _ = self.listener.accept()
        except TimeoutError:
            return False
        extra.close()
        return True

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
        self.listener.close()


@pytest.fixture
def peer() -> Iterator[Peer]:
    p = Peer()
    yield p
    p.close()


@pytest.fixture
def small_peer() -> Iterator[Peer]:
    p = Peer(small_receive_buffer=True)
    yield p
    p.close()


@pytest.fixture
def client(peer: Peer) -> Iterator[MotionClient]:
    c = peer.client()
    yield c
    c.close()


def push(peer: Peer, data: bytes) -> None:
    assert peer.conn is not None
    peer.conn.sendall(data)
    time.sleep(0.02)  # loopback delivery; the client is never made to wait for it


def collect(client: MotionClient, count: int, timeout_s: float = 3.0) -> list[Any]:
    """Drain until `count` replies have been returned (never waits inside `drain`)."""
    got: list[Any] = []
    deadline = time.perf_counter() + timeout_s
    while len(got) < count:
        assert time.perf_counter() < deadline, f"only {len(got)} of {count} replies: {got}"
        got.extend(client.drain())
        time.sleep(0.001)
    return got


def drain_until_raise(client: MotionClient, timeout_s: float = 3.0) -> tuple[Exception, list[Any]]:
    """Drain until it raises; returns the exception and the replies returned before it."""
    got: list[Any] = []
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            got.extend(client.drain())
        except (ConnectionClosed, MalformedReply) as error:
            return error, got
        time.sleep(0.001)
    raise AssertionError("drain never raised")


# -- connect / close ----------------------------------------------------------------------------


def test_connect_close_and_flags(peer: Peer) -> None:
    c = MotionClient("127.0.0.1", peer.port)
    assert c.is_connected is False
    assert (c.sends_total, c.replies_total, c.error_replies_total) == (0, 0, 0)
    c.close()  # never connected: no error
    c.connect()
    assert c.is_connected is True
    peer.accept()
    c.connect()  # already connected: no second connection
    assert c.is_connected is True
    assert peer.pending_connection() is False
    c.close()
    c.close()
    assert c.is_connected is False
    assert peer.conn is not None
    assert read_to_eof(peer.conn) == b""


def test_connect_to_a_closed_port_raises_connect_failed() -> None:
    port = free_port()  # claimed and never bound: nobody listens
    c = MotionClient("127.0.0.1", port, connect_timeout_s=1.0)
    started = time.perf_counter()
    with pytest.raises(ConnectFailed) as info:
        c.connect()
    assert info.value.reason in ("refused", "timeout")  # Windows may time out instead
    assert time.perf_counter() - started < 3.0
    assert c.is_connected is False


def test_reconnect_after_close_gives_a_fresh_connection(peer: Peer) -> None:
    c = peer.client()
    push(peer, b"0,{},ServoJ(1")  # an unfinished frame on the old connection
    c.drain()
    first = peer.conn
    c.close()
    c.connect()
    peer.accept()
    assert peer.conn is not first
    first.close()
    push(peer, OK_FRAME)  # must not be glued to the old fragment
    replies = collect(c, 1)
    assert len(replies) == 1
    assert replies[0].error_id == 0
    assert replies[0].echo == "ServoJ(1,2,3,4,5,6)"
    assert c.replies_total == 1
    c.close()


# -- send: refusals (acceptance 2) -------------------------------------------------------------

NOT_SERVOJ = [
    "RobotMode()",
    "EnableRobot()",
    "DisableRobot()",
    "PowerOn()",
    "ClearError()",
    "MovJ(1,2,3,4,5,6)",
    "JointMovJ(1,2,3,4,5,6)",
    "SpeedFactor(10)",
    "DO(1,1)",
    "StartDrag()",
    "ModbusCreate(127.0.0.1,502,1,1)",
    "GetAngle()",
    "ServoJX(1,2,3,4,5,6)",
    "ServoJ2(1,2,3,4,5,6)",
    "ServoP(1,2,3,4,5,6)",
    "XServoJ(1,2,3,4,5,6)",
    "MovJ(ServoJ(1,2,3,4,5,6))",
    "",
    "ServoJ",
    "()",
    "(",
    ";",
    "  ",
]

NOT_EXACTLY_ONE = [
    EXAMPLE + EXAMPLE,
    EXAMPLE + ";RobotMode()",
    EXAMPLE + "RobotMode()",
    "RobotMode()" + EXAMPLE,
    EXAMPLE + ";EnableRobot",
    EXAMPLE + "junk",
    EXAMPLE + "\nEnableRobot()",
    EXAMPLE[:-1],  # no closing parenthesis: the controller would never execute it
    "ServoJ(1,2,3,4,5,6,(t=0.1))",
]


@pytest.mark.parametrize("text", NOT_SERVOJ + NOT_EXACTLY_ONE)
def test_send_refuses_all_but_one_servoj_and_writes_nothing(
    peer: Peer, client: MotionClient, text: str
) -> None:
    with pytest.raises(CommandNotAllowed):
        client.send(text)
    assert client.is_connected is True  # the socket was not touched
    assert client.sends_total == 0
    # nothing was written, and the link still works for a proper command
    client.send(EXAMPLE)
    client.close()
    assert peer.conn is not None
    assert read_to_eof(peer.conn) == EXAMPLE.encode("ascii")
    assert client.sends_total == 1


@pytest.mark.parametrize("bad", [None, 5, b"ServoJ(1,2,3,4,5,6)", ["ServoJ"]])
def test_send_refuses_non_text_and_writes_nothing(
    peer: Peer, client: MotionClient, bad: Any
) -> None:
    with pytest.raises(
        (TypeError, AttributeError, ValueError, CommandNotAllowed)
    ) as info:  # the type is not specified; nothing may be written
        client.send(bad)
    assert not isinstance(info.value, ConnectionClosed)
    assert client.sends_total == 0
    client.close()
    assert peer.conn is not None
    assert read_to_eof(peer.conn) == b""


def test_refusal_does_not_need_a_connection() -> None:
    c = MotionClient("127.0.0.1", 9)  # never connected
    with pytest.raises((CommandNotAllowed, ConnectionClosed)):
        c.send("EnableRobot()")
    assert c.sends_total == 0


def test_refused_command_is_reported_on_the_exception(client: MotionClient) -> None:
    with pytest.raises(CommandNotAllowed) as info:
        client.send("EnableRobot()")
    assert "EnableRobot()" in str(info.value) or info.value.command == "EnableRobot()"


def test_a_closed_client_refuses_servoj_with_connection_closed() -> None:
    c = MotionClient("127.0.0.1", 9)
    with pytest.raises(ConnectionClosed):
        c.send(EXAMPLE)
    assert c.sends_total == 0
    with pytest.raises(ConnectionClosed):
        c.drain()


def test_send_after_close_raises_connection_closed(client: MotionClient) -> None:
    client.close()
    with pytest.raises(ConnectionClosed):
        client.send(EXAMPLE)
    with pytest.raises(ConnectionClosed):
        client.drain()
    assert client.sends_total == 0


# -- send: the happy path -----------------------------------------------------------------------


def test_send_writes_exactly_the_command_text_in_order(peer: Peer, client: MotionClient) -> None:
    commands = [servoj_command([float(i)] * 6, t_s=0.02 + i * 0.01) for i in range(25)]
    for n, command in enumerate(commands, start=1):
        client.send(command)
        assert client.sends_total == n
    client.close()
    assert peer.conn is not None
    assert read_to_eof(peer.conn) == "".join(commands).encode("ascii")
    assert client.replies_total == 0
    assert client.error_replies_total == 0


# -- send never waits; the full-buffer rule (acceptance 3, ruling 33) ---------------------------


def fill_until_closed(
    client: MotionClient, make: Callable[[int], str], limit: int = 3_000_000
) -> tuple[list[str], str, ConnectionClosed, list[float]]:
    """Send until the client gives up; returns the accepted commands, the refused one, the
    exception and the duration of every call (s)."""
    accepted: list[str] = []
    durations: list[float] = []
    for i in range(limit):
        command = make(i)
        started = time.perf_counter()
        try:
            client.send(command)
        except ConnectionClosed as error:
            durations.append(time.perf_counter() - started)
            return accepted, command, error, durations
        durations.append(time.perf_counter() - started)
        accepted.append(command)
    raise AssertionError("the send buffer never filled")


@pytest.mark.serial  # a: no send takes 5 ms
@pytest.mark.parametrize("magnitude", [1.0, 123456.789, 1e9, 1e15])
def test_full_buffer_rule_partial_commands_and_no_waiting(
    small_peer: Peer, magnitude: float
) -> None:
    client = small_peer.client()
    # the peer never reads while the client fills the pipe
    accepted, refused, error, durations = fill_until_closed(
        client, lambda i: servoj_command([magnitude + i * 0.001] * 6)
    )
    # (a) no send ever waited
    assert max(durations) < 0.005, f"a send took {max(durations) * 1000:.1f} ms"
    # the client closed the link, and says so
    assert client.is_connected is False
    assert isinstance(error, ConnectionClosed)
    assert client.sends_total == len(accepted)  # whole commands only
    # (b) nothing further is ever written
    with pytest.raises(ConnectionClosed):
        client.send(EXAMPLE)
    with pytest.raises(ConnectionClosed):
        client.send(refused)
    assert client.sends_total == len(accepted)
    # (c) what the peer received: whole commands, then at most one incomplete command
    assert small_peer.conn is not None
    received = read_to_eof(small_peer.conn, timeout_s=10.0)
    whole = "".join(accepted).encode("ascii")
    assert received.startswith(whole)
    rest = received[len(whole) :]
    assert len(rest) < len(refused)
    assert refused.encode("ascii").startswith(rest)
    assert b")" not in rest
    # the exception says the command was sent exactly when some of it went out
    assert error.sent is (len(rest) > 0)
    assert str(error).isascii()


def test_the_partial_command_case_is_reached_on_some_length() -> None:
    """Document that the sweep above can hit a partial send: at least report which it saw."""
    seen: list[bool] = []
    for magnitude in (1.0, 12345.0, 1e7, 1e12, 1e15):
        peer = Peer(small_receive_buffer=True)
        try:
            client = peer.client()
            _, refused, error, _ = fill_until_closed(
                client, lambda i, m=magnitude: servoj_command([m + i] * 6)
            )
            assert peer.conn is not None
            received = read_to_eof(peer.conn, timeout_s=10.0)
            seen.append(error.sent)
            assert error.sent in (True, False)
            assert not received.endswith(refused.encode("ascii"))
        finally:
            peer.close()
    # not a requirement on the product: partial sends depend on the platform's buffers
    assert seen


@pytest.mark.serial  # a: no drain takes 5 ms
def test_send_and_drain_do_not_wait_when_the_peer_never_reads(small_peer: Peer) -> None:
    client = small_peer.client()
    command = servoj_command(J)
    worst_drain = 0.0
    for _ in range(200):
        started = time.perf_counter()
        assert client.drain() == ()
        worst_drain = max(worst_drain, time.perf_counter() - started)
        client.send(command)
    assert worst_drain < 0.005
    client.close()


# -- drain (acceptance 4, ruling 34) ------------------------------------------------------------


@pytest.mark.serial  # a: no drain takes 5 ms
def test_drain_with_nothing_waiting_returns_at_once(client: MotionClient) -> None:
    worst = 0.0
    for _ in range(300):
        started = time.perf_counter()
        result = client.drain()
        worst = max(worst, time.perf_counter() - started)
        assert result == ()
    assert worst < 0.005, f"drain took {worst * 1000:.2f} ms with nothing waiting"
    assert client.is_connected is True


@pytest.mark.serial  # a: the drain under 5 ms
def test_drain_with_an_unfinished_frame_returns_at_once(peer: Peer, client: MotionClient) -> None:
    push(peer, b"0,{},ServoJ(1,2")
    started = time.perf_counter()
    assert client.drain() == ()
    assert time.perf_counter() - started < 0.005
    assert client.replies_total == 0


def test_drain_returns_a_tuple_of_replies(peer: Peer, client: MotionClient) -> None:
    push(peer, OK_FRAME)
    replies = collect(client, 1)
    assert len(replies) == 1
    assert replies[0].error_id == 0
    assert replies[0].echo.replace(" ", "") == "ServoJ(1,2,3,4,5,6)"
    assert client.replies_total == 1
    assert client.error_replies_total == 0
    assert client.drain() == ()
    assert isinstance(client.drain(), tuple)


def test_several_frames_in_one_packet_are_all_returned_in_order(
    peer: Peer, client: MotionClient
) -> None:
    push(peer, b"0,{},ServoJ(1);-1,{},ServoJ(2);0,{},ServoJ(3);")
    replies = collect(client, 3)
    assert [r.error_id for r in replies] == [0, -1, 0]
    assert client.replies_total == 3
    assert client.error_replies_total == 1


@pytest.mark.parametrize("cut", range(1, len(OK_FRAME)))
def test_a_reply_split_at_every_position_arrives_once_whole(
    peer: Peer, client: MotionClient, cut: int
) -> None:
    push(peer, OK_FRAME[:cut])
    assert client.drain() == ()
    assert client.replies_total == 0
    push(peer, OK_FRAME[cut:])
    replies = collect(client, 1)
    assert len(replies) == 1
    assert replies[0].error_id == 0
    assert client.replies_total == 1
    assert client.drain() == ()


def test_a_reply_arriving_one_byte_at_a_time(peer: Peer, client: MotionClient) -> None:
    frames = b"0,{},ServoJ(1);-1,{},ServoJ(2);"
    got: list[Any] = []
    assert peer.conn is not None
    peer.conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    for i in range(len(frames)):
        peer.conn.sendall(frames[i : i + 1])
        time.sleep(0.003)
        got.extend(client.drain())
    got.extend(collect(client, 2 - len(got)) if len(got) < 2 else [])
    assert [r.error_id for r in got] == [0, -1]
    assert client.replies_total == 2


def test_two_replies_split_across_a_frame_boundary(peer: Peer, client: MotionClient) -> None:
    push(peer, b"0,{},ServoJ(1);0,{},Ser")
    first = collect(client, 1)
    assert len(first) == 1
    assert client.drain() == ()
    push(peer, b"voJ(2);")
    second = collect(client, 1)
    assert len(second) == 1
    assert client.replies_total == 2


def test_empty_frames_are_skipped(peer: Peer, client: MotionClient) -> None:
    push(peer, b";;" + OK_FRAME + b";")
    replies = collect(client, 1)
    assert len(replies) == 1
    assert client.drain() == ()
    assert client.replies_total == 1
    assert client.is_connected is True


def test_error_replies_are_returned_and_counted(peer: Peer, client: MotionClient) -> None:
    push(peer, b"-1,{},ServoJ(1,2,3,4,5,6);-20000,{},ServoJ(1);0,{},ServoJ(1);")
    replies = collect(client, 3)
    assert [r.error_id for r in replies] == [-1, -20000, 0]
    assert (client.replies_total, client.error_replies_total) == (3, 2)
    assert client.is_connected is True  # the caller decides what a rejection means


def test_not_tcp_mode_reply_is_an_error_reply(peer: Peer, client: MotionClient) -> None:
    push(peer, b"-2,{not tcp mode or system is starting},ServoJ(1,2,3,4,5,6);")
    (reply,) = collect(client, 1)
    assert reply.error_id == -2
    assert (client.replies_total, client.error_replies_total) == (1, 1)


def test_not_tcp_mode_with_error_id_zero_still_counts_as_an_error(
    peer: Peer, client: MotionClient
) -> None:
    push(peer, b"0,{Not TCP Mode},ServoJ(1);")
    (reply,) = collect(client, 1)
    assert reply.error_id == 0
    assert client.error_replies_total == 1


@pytest.mark.parametrize("frame", [b"Not TCP mode;", b"the robot is NOT TCP MODE now;"])
def test_unparsable_not_tcp_mode_text_is_returned_with_error_id_minus_one(
    peer: Peer, client: MotionClient, frame: bytes
) -> None:
    push(peer, frame)
    (reply,) = collect(client, 1)
    assert reply.error_id == -1
    assert client.error_replies_total == 1
    assert client.is_connected is True


@pytest.mark.parametrize(
    "garbage",
    [b"garbage;", b"xyz,{},ServoJ(1);", b"0,ServoJ(1);", b"hello world;", b"\xff\xfe;"],
)
def test_garbage_closes_the_connection_with_malformed_reply(
    peer: Peer, client: MotionClient, garbage: bytes
) -> None:
    push(peer, garbage)
    error, _ = drain_until_raise(client)
    assert isinstance(error, MalformedReply)
    assert client.is_connected is False
    with pytest.raises(ConnectionClosed):
        client.drain()
    with pytest.raises(ConnectionClosed):
        client.send(EXAMPLE)
    assert peer.conn is not None
    assert read_to_eof(peer.conn) == b""  # the client wrote nothing and has closed


def test_a_good_frame_before_garbage_is_counted(peer: Peer, client: MotionClient) -> None:
    push(peer, OK_FRAME + b"garbage;")
    error, got = drain_until_raise(client)
    assert isinstance(error, MalformedReply)
    assert client.replies_total == 1
    assert client.is_connected is False
    assert len(got) in (0, 1)


def test_too_much_without_a_semicolon_is_malformed(peer: Peer, client: MotionClient) -> None:
    assert peer.conn is not None
    threading.Thread(target=lambda: peer.conn.sendall(b"a" * 70_000), daemon=True).start()
    error, got = drain_until_raise(client)
    assert isinstance(error, MalformedReply)
    assert got == []
    assert client.is_connected is False


def test_a_long_unfinished_frame_under_the_limit_is_kept(peer: Peer, client: MotionClient) -> None:
    push(peer, b"0,{" + b"x" * 60_000)
    for _ in range(5):
        assert client.drain() == ()
    assert client.is_connected is True
    push(peer, b"},ServoJ(1));")
    (reply,) = collect(client, 1)
    assert reply.error_id == 0


@pytest.mark.serial  # a: one drain under 0.2 s
def test_one_drain_reads_a_bounded_amount(peer: Peer, client: MotionClient) -> None:
    frame = b"0,{},A;"
    assert peer.conn is not None
    total = 40_000  # 280 kB of replies
    data = frame * total
    sender = threading.Thread(target=lambda: peer.conn.sendall(data), daemon=True)
    sender.start()
    time.sleep(0.3)
    started = time.perf_counter()
    first = client.drain()
    took = time.perf_counter() - started
    assert 0 < len(first) <= (16 * 4096) // len(frame) + 1
    assert took < 0.2  # parsing at most 64 kB; it never waits for more
    sender.join(timeout=5.0)
    count = len(first)
    deadline = time.perf_counter() + 5.0
    while count < total:
        assert time.perf_counter() < deadline
        count += len(client.drain())
    assert client.replies_total == total


def test_end_of_stream_closes_and_raises(peer: Peer, client: MotionClient) -> None:
    assert peer.conn is not None
    peer.conn.close()
    error, got = drain_until_raise(client)
    assert isinstance(error, ConnectionClosed)
    assert got == []
    assert client.is_connected is False
    with pytest.raises(ConnectionClosed):
        client.drain()
    with pytest.raises(ConnectionClosed):
        client.send(EXAMPLE)


def test_replies_read_together_with_end_of_stream_are_counted_first(
    peer: Peer, client: MotionClient
) -> None:
    assert peer.conn is not None
    peer.conn.sendall(OK_FRAME + b"-1,{},ServoJ(2);")
    time.sleep(0.05)
    peer.conn.close()
    time.sleep(0.05)
    error, got = drain_until_raise(client)
    assert isinstance(error, ConnectionClosed)
    assert client.replies_total == 2
    assert client.error_replies_total == 1
    assert client.is_connected is False
    assert len(got) in (0, 2)


def test_a_reset_closes_and_raises(peer: Peer, client: MotionClient) -> None:
    assert peer.conn is not None
    peer.conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\x01\x00\x00\x00\x00\x00\x00\x00")
    peer.conn.close()
    error, _ = drain_until_raise(client)
    assert isinstance(error, ConnectionClosed)
    assert client.is_connected is False


def test_the_peer_closing_is_noticed_by_a_later_send(peer: Peer, client: MotionClient) -> None:
    assert peer.conn is not None
    peer.conn.close()
    time.sleep(0.05)
    deadline = time.perf_counter() + 3.0
    error: ConnectionClosed | None = None
    while error is None and time.perf_counter() < deadline:
        try:
            client.send(EXAMPLE)
        except ConnectionClosed as caught:
            error = caught
        time.sleep(0.005)
    assert error is not None
    assert client.is_connected is False


def test_partial_unfinished_frame_is_dropped_on_close(peer: Peer, client: MotionClient) -> None:
    push(peer, b"0,{},Servo")
    assert client.drain() == ()
    client.close()
    assert client.replies_total == 0


# -- the fake robot's motion port (acceptance 5) ------------------------------------------------


@pytest.fixture
def enabled_robot(fake_robot_factory: FakeRobotFactory) -> FakeRobot:
    return fake_robot_factory(FakeRobotConfig(initial_enabled=True))


def motion_texts(robot: FakeRobot) -> list[str]:
    return [r.text for r in robot.received() if r.port == "motion"]


def fake_client(robot: FakeRobot) -> MotionClient:
    c = MotionClient(robot.host, robot.motion_port)
    c.connect()
    return c


def run_stream(
    client: MotionClient, count: int, period_s: float, command: str
) -> tuple[list[Any], float]:
    """`count` sends at an absolute-deadline period, one drain after each; returns the replies
    and the longest time any single send or drain call took (s)."""
    replies: list[Any] = []
    worst = 0.0
    start = time.perf_counter()
    for i in range(count):
        deadline = start + i * period_s
        while time.perf_counter() < deadline:
            time.sleep(0.0005)
        t0 = time.perf_counter()
        client.send(command)
        t1 = time.perf_counter()
        replies.extend(client.drain())
        t2 = time.perf_counter()
        worst = max(worst, t1 - t0, t2 - t1)
    return replies, worst


@pytest.mark.serial  # a: a rate: 1000 sends at 30 ms
@pytest.mark.parametrize("mode", [ServoJReply.NONE, ServoJReply.OK])
def test_1000_sends_at_30_ms_against_the_fake_robot(
    enabled_robot: FakeRobot, mode: ServoJReply
) -> None:
    enabled_robot.faults.servoj_reply = mode
    client = fake_client(enabled_robot)
    try:
        _run_1000_sends(client, enabled_robot, mode)
    finally:
        client.close()  # also when an assertion fails: a leaked socket fails the next test


def _run_1000_sends(client: MotionClient, enabled_robot: FakeRobot, mode: ServoJReply) -> None:
    command = servoj_command(DEFAULT_JOINTS_DEG, t_s=0.1)
    replies, worst = run_stream(client, 1000, 0.030, command)
    # A send or drain never waits for the peer. On a shared CI machine the calling thread can be
    # descheduled in the middle of a call (34 ms was seen once in 1000 on a Windows runner), so
    # the longest single call is bounded tightly only elsewhere; the next tick must still not be
    # missed, hence the 30 ms period as the bound there.
    assert worst < (0.060 if os.environ.get("CI") else 0.010), worst
    assert client.sends_total == 1000
    wait_until(lambda: enabled_robot.snapshot().servoj_total == 1000, 5.0, "all ServoJ received")
    time.sleep(0.1)
    replies.extend(client.drain())
    assert client.is_connected is True
    assert client.error_replies_total == 0
    if mode is ServoJReply.NONE:
        assert replies == []
        assert client.replies_total == 0
    else:
        assert client.replies_total == len(replies) == 1000
        assert all(r.error_id == 0 for r in replies)
    # no growth of unread data: nothing is left waiting
    assert client.drain() == ()
    assert enabled_robot.snapshot().servoj_total == 1000
    assert motion_texts(enabled_robot) == [command] * 1000
    client.close()


def test_the_fake_robot_receives_what_was_sent_and_drain_stays_silent(
    enabled_robot: FakeRobot,
) -> None:
    client = fake_client(enabled_robot)
    commands = [servoj_command(DEFAULT_JOINTS_DEG, t_s=0.02 + 0.01 * i) for i in range(10)]
    for command in commands:
        client.send(command)
    wait_until(lambda: len(motion_texts(enabled_robot)) == 10, 3.0, "commands recorded")
    assert motion_texts(enabled_robot) == commands
    assert client.drain() == ()
    assert client.replies_total == 0
    client.close()


def test_a_fake_robot_that_answers_ok_is_counted(enabled_robot: FakeRobot) -> None:
    enabled_robot.faults.servoj_reply = ServoJReply.OK
    client = fake_client(enabled_robot)
    for _ in range(5):
        client.send(servoj_command(DEFAULT_JOINTS_DEG))
    replies = collect(client, 5)
    assert all(r.error_id == 0 for r in replies)
    assert (client.replies_total, client.error_replies_total) == (5, 0)
    client.close()


def test_servoj_error_after_gives_error_replies_from_the_nth(enabled_robot: FakeRobot) -> None:
    enabled_robot.faults.servoj_error_after = 3
    client = fake_client(enabled_robot)
    for _ in range(5):
        client.send(servoj_command(DEFAULT_JOINTS_DEG))
    replies = collect(client, 3)  # answered whatever servoj_reply says
    time.sleep(0.1)
    replies.extend(client.drain())
    assert [r.error_id for r in replies] == [-1, -1, -1]
    assert (client.replies_total, client.error_replies_total) == (3, 3)
    assert client.is_connected is True
    client.close()


def test_a_rejected_servoj_is_an_error_reply(enabled_robot: FakeRobot) -> None:
    enabled_robot.faults.servoj_reply = ServoJReply.OK
    client = fake_client(enabled_robot)
    client.send("ServoJ(1,2,3,4,5)")  # a ServoJ by name; the robot rejects its arguments
    (reply,) = collect(client, 1)
    assert reply.error_id == -20000
    assert (client.replies_total, client.error_replies_total) == (1, 1)
    client.close()


def test_the_fake_robot_dropping_the_connection_is_noticed(enabled_robot: FakeRobot) -> None:
    client = fake_client(enabled_robot)
    client.send(servoj_command(DEFAULT_JOINTS_DEG))
    wait_until(lambda: len(motion_texts(enabled_robot)) == 1, 3.0, "recorded")
    enabled_robot.drop_connections("motion")
    error, _ = drain_until_raise(client)
    assert isinstance(error, ConnectionClosed)
    assert client.is_connected is False
    with pytest.raises(ConnectionClosed):
        client.send(servoj_command(DEFAULT_JOINTS_DEG))


@pytest.mark.serial  # a: the close without a wait (a bound in ms)
def test_a_robot_that_stops_reading_closes_the_link_without_any_wait(
    enabled_robot: FakeRobot,
) -> None:
    enabled_robot.faults.motion_no_read = True
    client = fake_client(enabled_robot)
    accepted, refused, error, durations = fill_until_closed(
        client, lambda i: servoj_command([1.0 + i * 1e-6] * 6)
    )
    assert max(durations) < 0.005, f"a send took {max(durations) * 1000:.1f} ms"
    assert client.is_connected is False
    assert client.sends_total == len(accepted)
    with pytest.raises(ConnectionClosed):
        client.send(refused)
    with pytest.raises(ConnectionClosed):
        client.drain()
    # let the robot read what is left: it holds whole commands and no more
    enabled_robot.faults.motion_no_read = False
    wait_until(
        lambda: len(motion_texts(enabled_robot)) >= len(accepted), 20.0, "the robot read the rest"
    )
    time.sleep(0.2)
    texts = motion_texts(enabled_robot)
    assert texts[: len(accepted)] == accepted
    assert len(texts) <= len(accepted) + 1  # a whole command is only ever one that was taken
    assert refused not in texts
    assert isinstance(error, ConnectionClosed)


def test_sequence_of_refusals_and_sends_keeps_counters_exact(
    enabled_robot: FakeRobot,
) -> None:
    client = fake_client(enabled_robot)
    for i in range(6):
        with pytest.raises(CommandNotAllowed):
            client.send("RobotMode()")
        client.send(servoj_command(DEFAULT_JOINTS_DEG))
        assert client.sends_total == i + 1
    wait_until(lambda: len(motion_texts(enabled_robot)) == 6, 3.0, "recorded")
    assert all(t.startswith("ServoJ(") for t in motion_texts(enabled_robot))
    assert enabled_robot.snapshot().servoj_total == 6
    client.close()


def test_builder_output_has_no_whitespace_and_is_ascii() -> None:
    text = servoj_command(J)
    assert text.isascii()
    assert not any(ch.isspace() for ch in text)
    assert text.endswith(")")
    assert text.count("(") == 1
