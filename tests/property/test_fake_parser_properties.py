"""The fake robot's command reader survives arbitrary bytes and answers every command once."""

import contextlib
import socket

from hypothesis import given, settings
from hypothesis import strategies as st

from backend.sim import FakeRobot
from tests.support import connect, exchange

GOOD = [
    (b"RobotMode()", b"0,{4},RobotMode();"),
    (b"GetErrorID()", b"0,{[[],[],[],[],[],[],[]]},GetErrorID();"),
    (b"GetTerminal485()", b"0,{115200,N,1},GetTerminal485();"),
    (b"  getangle()\r\n", None),
]
# Junk that cannot complete or contain a command by itself, and has no semicolon (so replies can
# be counted by their terminators).
JUNK = st.binary(max_size=2000).map(lambda b: b.translate(None, b"();"))


def read_n_replies(sock: socket.socket, count: int) -> bytes:
    data = b""
    sock.settimeout(5.0)
    while data.count(b";") < count:
        chunk = sock.recv(65536)
        assert chunk, f"connection closed after {data!r}"
        data += chunk
    return data


def test_junk_then_well_formed_commands_each_get_exactly_one_reply() -> None:
    with FakeRobot() as robot:

        @settings(derandomize=True, max_examples=80, deadline=None)
        @given(JUNK, st.lists(st.sampled_from(range(len(GOOD))), min_size=1, max_size=6))
        def check(junk: bytes, picks: list[int]) -> None:
            with connect(robot.host, robot.dashboard_port) as sock:
                # the junk plus "()" is one garbage command; then the well-formed ones
                sock.sendall(junk + b"()" + b"".join(GOOD[i][0] for i in picks))
                data = read_n_replies(sock, 1 + len(picks))
                first_end = data.index(b";") + 1
                assert data[:first_end].startswith(b"-10000,{},") or data[:2] == b"0,"
                rest = data[first_end:]
                for i in picks:
                    want = GOOD[i][1]
                    if want is None:
                        assert rest.startswith(b"0,{106.075073,"), rest
                        rest = rest[rest.index(b";") + 1 :]
                    else:
                        assert rest.startswith(want), rest
                        rest = rest[len(want) :]
                assert rest == b""
                sock.settimeout(0.05)
                try:
                    extra = sock.recv(10)
                except TimeoutError:
                    extra = b""
                assert extra == b""  # no second reply for any command

        check()


def test_arbitrary_bytes_never_break_the_server() -> None:
    with FakeRobot() as robot:

        @settings(derandomize=True, max_examples=80, deadline=None)
        @given(st.binary(max_size=6000), st.booleans())
        def check(data: bytes, read_back: bool) -> None:
            sock = connect(robot.host, robot.dashboard_port, timeout_s=1.0)
            try:
                with contextlib.suppress(OSError):  # it may close a connection that sent too much
                    sock.sendall(data)
                if read_back:
                    sock.settimeout(0.02)
                    with contextlib.suppress(OSError):
                        sock.recv(65536)
            finally:
                sock.close()
            # a fresh connection is served normally afterwards
            with connect(robot.host, robot.dashboard_port) as fresh:
                assert exchange(fresh, "RobotMode()") == b"0,{4},RobotMode();"

        check()
        assert robot.snapshot().robot_mode == 4
