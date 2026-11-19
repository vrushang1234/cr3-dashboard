"""T6.18 A1, T6.1 acceptance 1 and 2: the drag and Modbus builders and the client's methods.

Section numbers are those of ``docs/tasks/M6-phase4-points-gripper.md``; the test names carry the
acceptance criterion ("c1", "c2").
"""

from __future__ import annotations

import inspect
import math
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

import pytest

from backend.robot import wire
from backend.robot.dashboard import (
    DRAG_COMMANDS,
    MODBUS_COMMANDS,
    REPLY_TIMEOUT_S,
    ControlDashboard,
)
from backend.robot.errors import (
    CommandNotAllowed,
    CommandRejected,
    EchoMismatch,
    MalformedReply,
    ReplyTimeout,
)
from backend.robot.transport import TextChannel
from backend.sim import FakeRobot

# -- c1: the builders -----------------------------------------------------------------------------


def test_c1_drag_builders_exact_text() -> None:
    assert wire.start_drag_command() == "StartDrag()"
    assert wire.stop_drag_command() == "StopDrag()"


@pytest.mark.parametrize(
    ("slave_id", "text"),
    [
        (1, "ModbusCreate(127.0.0.1,60000,1,1)"),
        (2, "ModbusCreate(127.0.0.1,60000,2,1)"),
        (246, "ModbusCreate(127.0.0.1,60000,246,1)"),
        (247, "ModbusCreate(127.0.0.1,60000,247,1)"),
    ],
)
def test_c1_modbus_create_exact_text(slave_id: int, text: str) -> None:
    assert wire.modbus_create_command(slave_id) == text


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4])
def test_c1_modbus_close_exact_text(index: int) -> None:
    assert wire.modbus_close_command(index) == f"ModbusClose({index})"


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ((0, 512, 3), "GetHoldRegs(0,512,3,U16)"),
        ((4, 65535, 1), "GetHoldRegs(4,65535,1,U16)"),
        ((0, 0, 4), "GetHoldRegs(0,0,4,U16)"),
        ((2, 259, 1), "GetHoldRegs(2,259,1,U16)"),
    ],
)
def test_c1_get_hold_regs_exact_text(args: tuple[int, int, int], text: str) -> None:
    assert wire.get_hold_regs_command(*args) == text


@pytest.mark.parametrize(
    ("args", "text"),
    [
        ((0, 259, [500]), "SetHoldRegs(0,259,1,{500},U16)"),
        ((0, 259, (0,)), "SetHoldRegs(0,259,1,{0},U16)"),
        ((4, 65535, [65535]), "SetHoldRegs(4,65535,1,{65535},U16)"),
        ((1, 256, [1, 2]), "SetHoldRegs(1,256,2,{1,2},U16)"),
        ((0, 0, [1, 2, 3, 4]), "SetHoldRegs(0,0,4,{1,2,3,4},U16)"),
    ],
)
def test_c1_set_hold_regs_exact_text(args: tuple[int, int, list[int]], text: str) -> None:
    assert wire.set_hold_regs_command(*args) == text


_BAD_INTS: list[object] = [True, False, 1.0, 0.5, math.nan, math.inf, -math.inf, "1", None]


@pytest.mark.parametrize("bad", [0, 248, 1000, -1, *_BAD_INTS])
def test_c1_modbus_create_refuses(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.modbus_create_command(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 5, 100, *_BAD_INTS])
def test_c1_modbus_close_refuses(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.modbus_close_command(bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 5, *_BAD_INTS])
def test_c1_get_hold_regs_refuses_bad_index(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.get_hold_regs_command(bad, 512, 3)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 65536, *_BAD_INTS])
def test_c1_get_hold_regs_refuses_bad_address(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.get_hold_regs_command(0, bad, 3)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [0, 5, -1, *_BAD_INTS])
def test_c1_get_hold_regs_refuses_bad_count(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.get_hold_regs_command(0, 512, bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 5, *_BAD_INTS])
def test_c1_set_hold_regs_refuses_bad_index(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.set_hold_regs_command(bad, 259, [1])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 65536, *_BAD_INTS])
def test_c1_set_hold_regs_refuses_bad_address(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.set_hold_regs_command(0, bad, [1])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-1, 65536, *_BAD_INTS])
def test_c1_set_hold_regs_refuses_bad_value(bad: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.set_hold_regs_command(0, 259, [bad])  # type: ignore[list-item]
    with pytest.raises(ValueError, match=r".*"):
        wire.set_hold_regs_command(0, 259, [1, bad])  # type: ignore[list-item]


@pytest.mark.parametrize("values", [[], [1, 2, 3, 4, 5], (), "12", b"12"])
def test_c1_set_hold_regs_refuses_wrong_count_or_type(values: object) -> None:
    with pytest.raises(ValueError, match=r".*"):
        wire.set_hold_regs_command(0, 259, values)  # type: ignore[arg-type]


def test_c1_builders_have_no_optional_argument() -> None:
    for fn in (
        wire.start_drag_command,
        wire.stop_drag_command,
        wire.modbus_create_command,
        wire.modbus_close_command,
        wire.get_hold_regs_command,
        wire.set_hold_regs_command,
    ):
        for p in inspect.signature(fn).parameters.values():
            assert p.default is inspect.Parameter.empty, (fn.__name__, p.name)


@pytest.mark.parametrize(
    ("body", "count", "expected"),
    [
        ("500", 1, (500,)),
        ("1,0,1000", 3, (1, 0, 1000)),
        (" 1 , 2 ", 2, (1, 2)),
        ("-3", 1, (-3,)),
    ],
)
def test_c1_parse_integers_accepts(body: str, count: int, expected: tuple[int, ...]) -> None:
    assert wire.parse_integers(body, count) == expected


@pytest.mark.parametrize(
    ("body", "count"),
    [
        ("", 1),
        ("1,2", 1),
        ("1", 2),
        ("1,2,3", 4),
        ("1.5", 1),
        ("1e3", 1),
        ("abc", 1),
        ("1,,2", 3),
        ("0x10", 1),
        ("nan", 1),
        ("1,x", 2),
    ],
)
def test_c1_parse_integers_refuses(body: str, count: int) -> None:
    with pytest.raises(MalformedReply):
        wire.parse_integers(body, count)


# -- c2: the client's methods ---------------------------------------------------------------------


class _Scripted:
    """A localhost server that answers each request on its one connection with ``reply(request)``.

    ``reply`` returns the bytes to send, or None to stay silent.
    """

    def __init__(self, reply: Callable[[str], bytes | None]) -> None:
        self._reply = reply
        self._server = socket.create_server(("127.0.0.1", 0))
        self.port: int = self._server.getsockname()[1]
        self.requests: list[str] = []
        self._conns: list[socket.socket] = []
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        try:
            conn, _ = self._server.accept()
        except OSError:
            return
        self._conns.append(conn)
        try:
            while True:
                data = conn.recv(4096)
                if not data:
                    return
                # A request carries no terminator; one request is sent at a time.
                request = data.decode("latin-1")
                self.requests.append(request)
                answer = self._reply(request)
                if answer is not None:
                    conn.sendall(answer)
        except OSError:
            return

    def close(self) -> None:
        for conn in self._conns:
            conn.close()
        self._server.close()


@contextmanager
def _scripted(
    reply: Callable[[str], bytes | None], extra: frozenset[str] = DRAG_COMMANDS | MODBUS_COMMANDS
) -> Iterator[tuple[ControlDashboard, TextChannel, _Scripted]]:
    server = _Scripted(reply)
    try:
        with TextChannel("127.0.0.1", server.port) as channel:
            yield ControlDashboard(channel, extra_commands=extra), channel, server
    finally:
        server.close()


def _frame(error_id: int, body: str) -> Callable[[str], bytes]:
    return lambda request: f"{error_id},{{{body}}},{request};".encode("latin-1")


def test_c2_timeouts_in_the_table() -> None:
    for name in DRAG_COMMANDS:
        assert REPLY_TIMEOUT_S[name] == 2.0
    for name in MODBUS_COMMANDS:
        assert REPLY_TIMEOUT_S[name] == 1.0


def test_c2_modbus_create_and_close_against_the_fake_robot(fake_robot: FakeRobot) -> None:
    with TextChannel(fake_robot.host, fake_robot.dashboard_port) as channel:
        dash = ControlDashboard(channel, extra_commands=MODBUS_COMMANDS)
        index = dash.modbus_create(1)
        assert 0 <= index <= 4
        dash.modbus_close(index)
    assert [r.text for r in fake_robot.received()] == [
        "ModbusCreate(127.0.0.1,60000,1,1)",
        f"ModbusClose({index})",
    ]


def test_c2_drag_methods_send_their_text() -> None:
    with _scripted(_frame(0, "")) as (dash, _, server):
        dash.start_drag()
        dash.stop_drag()
    assert server.requests == ["StartDrag()", "StopDrag()"]


def test_c2_register_methods_send_their_text_and_return_values() -> None:
    def reply(request: str) -> bytes:
        if request.startswith("GetHoldRegs"):
            return f"0,{{1,0,1000}},{request};".encode("latin-1")
        return f"0,{{}},{request};".encode("latin-1")

    with _scripted(reply) as (dash, _, server):
        assert dash.get_hold_regs(2, 512, 3) == (1, 0, 1000)
        dash.set_hold_regs(2, 259, [500])
    assert server.requests == ["GetHoldRegs(2,512,3,U16)", "SetHoldRegs(2,259,1,{500},U16)"]


@pytest.mark.parametrize("index", [0, 1, 2, 3, 4])
def test_c2_modbus_create_returns_the_index(index: int) -> None:
    with _scripted(_frame(0, str(index))) as (dash, channel, _):
        assert dash.modbus_create(1) == index
        assert channel.is_connected


@pytest.mark.parametrize("body", ["5", "-1", "7", "", "1,2", "x", "2.5"])
def test_c2_modbus_create_malformed_body_closes_the_channel(body: str) -> None:
    with _scripted(_frame(0, body)) as (dash, channel, _), pytest.raises(MalformedReply):
        dash.modbus_create(1)
    assert not channel.is_connected


@pytest.mark.parametrize("body", ["", "1,2", "1,2,3,4", "x,y,z", "1.5,2,3"])
def test_c2_get_hold_regs_wrong_body_closes_the_channel(body: str) -> None:
    with _scripted(_frame(0, body)) as (dash, channel, _), pytest.raises(MalformedReply):
        dash.get_hold_regs(0, 512, 3)
    assert not channel.is_connected


_CALLS: dict[str, Callable[[ControlDashboard], object]] = {
    "start_drag": lambda d: d.start_drag(),
    "stop_drag": lambda d: d.stop_drag(),
    "modbus_create": lambda d: d.modbus_create(1),
    "modbus_close": lambda d: d.modbus_close(0),
    "get_hold_regs": lambda d: d.get_hold_regs(0, 512, 3),
    "set_hold_regs": lambda d: d.set_hold_regs(0, 259, [1]),
}


@pytest.mark.parametrize("name", list(_CALLS))
@pytest.mark.parametrize("error_id", [-1, 1, -30001, 20000])
def test_c2_non_zero_error_id_is_rejected_and_channel_stays_open(name: str, error_id: int) -> None:
    with _scripted(_frame(error_id, "")) as (dash, channel, _):
        with pytest.raises(CommandRejected) as info:
            _CALLS[name](dash)
        assert info.value.error_id == error_id
        assert channel.is_connected


def test_c2_echo_mismatch_closes_the_channel() -> None:
    with (
        _scripted(lambda _r: b"0,{},StopDrag();") as (dash, channel, _),
        pytest.raises(EchoMismatch),
    ):
        dash.start_drag()
    assert not channel.is_connected


def test_c2_malformed_frame_closes_the_channel() -> None:
    with _scripted(lambda _r: b"garbage;") as (dash, channel, _), pytest.raises(MalformedReply):
        dash.modbus_close(0)
    assert not channel.is_connected


def _timeout_of(call: Callable[[ControlDashboard], object]) -> float:
    with _scripted(lambda _r: None) as (dash, _channel, _server):
        start_s = time.perf_counter()
        with pytest.raises(ReplyTimeout):
            call(dash)
        return time.perf_counter() - start_s


def test_c2_modbus_timeout_is_one_second() -> None:
    elapsed_s = _timeout_of(_CALLS["get_hold_regs"])
    assert 0.9 <= elapsed_s < 1.8


def test_c2_drag_timeout_is_two_seconds() -> None:
    elapsed_s = _timeout_of(_CALLS["start_drag"])
    assert 1.9 <= elapsed_s < 3.0


@pytest.mark.parametrize("name", list(_CALLS))
def test_c2_a_client_without_the_command_set_cannot_send(fake_robot: FakeRobot, name: str) -> None:
    for extra in (frozenset(), frozenset({"poweron"})):
        with TextChannel(fake_robot.host, fake_robot.dashboard_port) as channel:
            dash = ControlDashboard(channel, extra_commands=extra)
            with pytest.raises(CommandNotAllowed):
                _CALLS[name](dash)
    assert fake_robot.received() == ()


def test_c2_drag_only_set_cannot_send_modbus_and_the_reverse(fake_robot: FakeRobot) -> None:
    with TextChannel(fake_robot.host, fake_robot.dashboard_port) as channel:
        drag_only = ControlDashboard(channel, extra_commands=DRAG_COMMANDS)
        with pytest.raises(CommandNotAllowed):
            drag_only.modbus_close(0)
        modbus_only = ControlDashboard(channel, extra_commands=MODBUS_COMMANDS)
        with pytest.raises(CommandNotAllowed):
            modbus_only.start_drag()
    assert fake_robot.received() == ()
