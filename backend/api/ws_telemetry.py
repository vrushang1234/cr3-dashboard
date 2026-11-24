"""``/ws/telemetry``: state at a fixed rate (latest wins), plots in batches, sequenced events.

Everything here runs on the event loop and never waits for a robot: it reads published
snapshots, the plot ring and the event ring.
"""

import asyncio
import contextlib
import json
import logging
import math
import time
from typing import TYPE_CHECKING, Any, Final

from pydantic import BaseModel, TypeAdapter, ValidationError
from starlette.websockets import WebSocket, WebSocketDisconnect

from backend import __version__
from backend.api import models
from backend.api.middleware import MAX_BODY_BYTES
from backend.api.routes_views import event_model
from backend.session.clients import Channel, valid_client_id
from backend.session.origin import token_matches

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = [
    "HELLO_TIMEOUT_S",
    "SEND_TIMEOUT_S",
    "ConnectionClosing",
    "TelemetryHub",
    "WsConn",
    "bad_frame_message",
    "handshake",
    "parse_frame",
    "telemetry_endpoint",
]

_log = logging.getLogger("cr3.api.telemetry")

HELLO_TIMEOUT_S: Final = 2.0
SEND_TIMEOUT_S: Final = 5.0
_CLOSE_TIMEOUT_S: Final = 1.0
_MAX_PLOT_WAITING: Final = 250
_PLOT_FETCH_LIMIT: Final = 1250
_MAX_EVENTS_WAITING: Final = 2000
_EVENTS_PER_MESSAGE: Final = 500
_RESET_EVENTS: Final = 500
_ATTENDANCE_PERIOD_S: Final = 1.0
_NS_PER_MS: Final = 1_000_000.0

_CLIENT_MESSAGE: Final[TypeAdapter[Any]] = TypeAdapter(models.TelemetryClientMessage)


def _refuse_constant(name: str) -> Any:
    raise ValueError(f"{name} is not a JSON number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("a number too large for a float is not accepted")
    return value


def _frame_too_large(text: str) -> bool:
    """True for a frame longer than ``MAX_BODY_BYTES`` in UTF-8 (``api.md`` 1, ruling 187(d))."""
    if len(text) > MAX_BODY_BYTES:
        return True  # every character is at least one byte
    if len(text) * 4 <= MAX_BODY_BYTES:
        return False  # and at most four
    return len(text.encode("utf-8", "surrogatepass")) > MAX_BODY_BYTES


def bad_frame_message(text: str | None) -> str:
    """The ``bye`` message of a frame ``parse_frame`` refused (the socket closes with 4400)."""
    if text is not None and _frame_too_large(text):
        return "A frame was longer than 64 KiB."
    return "A frame was not a JSON object."


def parse_frame(text: str | None) -> Any:
    """The JSON of a text frame, or ``None`` if there is none, it is longer than 64 KiB (not
    parsed) or it is not JSON. ``NaN``, ``Infinity`` and ``-Infinity`` are not JSON numbers and
    are refused (ruling 97), and neither is a number too large for a float (``1e400``; ruling
    115(f)): ``parse_float`` sees every float literal at any depth."""
    if text is None or _frame_too_large(text):
        return None
    try:
        return json.loads(text, parse_constant=_refuse_constant, parse_float=_finite_float)
    except ValueError:
        return None


class ConnectionClosing(Exception):
    """The connection is closing; stop what the task was doing."""


class WsConn:
    """One WebSocket connection: serialised sends with a timeout, and one deliberate close."""

    def __init__(self, ws: WebSocket, channel: Channel, client_id: str) -> None:
        self.ws = ws
        self.channel: Channel = channel
        self.client_id = client_id
        self.closing = asyncio.Event()
        self.finished = asyncio.Event()  # set once ``finish`` has sent the goodbye and closed
        self.gone = False
        self._code = 1000
        self._bye: tuple[str, str] | None = None
        self._send_lock = asyncio.Lock()

    def request_close(self, code: int, bye_code: str | None, message: str = "") -> None:
        """Ask for the connection to be closed with ``code``; the first request wins."""
        if self.closing.is_set():
            return
        self._code = code
        self._bye = None if bye_code is None else (bye_code, message)
        self.closing.set()

    async def send_text(self, text: str) -> None:
        """Send one frame; a send that takes over 5 s closes the connection (4408)."""
        if self.gone:
            raise ConnectionClosing
        try:
            async with self._send_lock:
                await asyncio.wait_for(self.ws.send_text(text), SEND_TIMEOUT_S)
        except TimeoutError:
            self.gone = True  # the peer is not reading; a goodbye would block as well
            self.request_close(4408, None)
            raise ConnectionClosing from None
        except WebSocketDisconnect, RuntimeError, OSError:
            self.gone = True
            self.request_close(1006, None)
            raise ConnectionClosing from None

    async def send_model(self, model: BaseModel) -> None:
        await self.send_text(model.model_dump_json())

    async def finish(self) -> None:
        """Send the goodbye and close, unless the peer is gone; then set ``finished``."""
        try:
            if self.gone:
                return
            with contextlib.suppress(Exception):
                if self._bye is not None:
                    bye = models.Bye.model_validate(
                        {"type": "bye", "code": self._bye[0], "message": self._bye[1]}
                    )
                    text = bye.model_dump_json()
                    await asyncio.wait_for(self.ws.send_text(text), _CLOSE_TIMEOUT_S)
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.ws.close(self._code), _CLOSE_TIMEOUT_S)
        finally:
            self.finished.set()


async def _refuse(ws: WebSocket, code: int, bye_code: str, message: str) -> None:
    conn = WsConn(ws, "control", "")
    conn.request_close(code, bye_code, message)
    await conn.finish()


async def handshake[T: BaseModel](ctx: WebContext, ws: WebSocket, hello_model: type[T]) -> T | None:
    """Accept, then read the client's ``hello`` within 2.0 s and check token and build id.

    The token is judged before the rest of the message (``session.md`` 2, BOARD.md ruling
    187(e)): a ``hello`` whose token is missing, not a string or wrong closes 4401; then the
    message itself (a malformed one, or a ``client_id`` outside the form of ``session.md`` 4,
    closes 4400); then the build id (4409). Returns the hello, or None after the close.
    """
    await ws.accept()
    runtime = ctx.runtime
    try:
        async with asyncio.timeout(HELLO_TIMEOUT_S):
            message = await ws.receive()
    except TimeoutError:
        await _refuse(ws, 4401, "token_missing", "No hello arrived in time. Reload the page.")
        return None
    if message["type"] == "websocket.disconnect":
        return None
    text = message.get("text")
    obj = parse_frame(text)
    if not isinstance(obj, dict):
        await _refuse(ws, 4400, "bad_message", bad_frame_message(text))
        return None
    if obj.get("type") != "hello":
        await _refuse(ws, 4401, "token_missing", "The first message must be hello.")
        return None
    offered = obj.get("token")
    if offered is None:
        await _refuse(ws, 4401, "token_missing", "The hello carries no session token. Reload.")
        return None
    if not token_matches(runtime.token, offered):
        await _refuse(ws, 4401, "token_invalid", "The session token is not valid. Reload the page.")
        return None
    try:
        hello = hello_model.model_validate(obj)
    except ValidationError:
        await _refuse(ws, 4400, "bad_message", "The hello message is malformed.")
        return None
    if not valid_client_id(getattr(hello, "client_id", None)):
        await _refuse(
            ws,
            4400,
            "bad_message",
            "The client_id must be 1 to 64 characters out of letters, digits, - and _.",
        )
        return None
    build = getattr(hello, "build_id", None)
    if build is not None and build != runtime.ui_build_id:
        await _refuse(ws, 4409, "build_mismatch", "This page is from an older version. Reload it.")
        return None
    return hello


class _Client:
    """Per telemetry connection: its subscription and its one slot per robot."""

    def __init__(self, conn: WsConn, robots: tuple[str, ...], plots: bool) -> None:
        self.conn = conn
        self.robots = robots
        self.plots = plots
        self.slots: dict[str, str] = {}
        self.wake = asyncio.Event()
        self.plot_cursor: dict[str, int] = {}
        self.plot_gap: dict[str, bool] = {}
        self.event_cursor = 0


class TelemetryHub:
    """Builds one ``state`` per robot per period and serves every telemetry connection."""

    def __init__(self, ctx: WebContext) -> None:
        self._ctx = ctx
        self._clients: set[_Client] = set()
        self._drops: dict[str, int] = {}
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ life cycle

    def ensure_started(self) -> None:
        """Start the period task on the running loop (again, if the loop has changed)."""
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._loop is not loop:
            self._loop = loop
            self._task = loop.create_task(self._run(), name="cr3-telemetry-hub")

    async def stop(self) -> None:
        """Stop the period task."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def plot_drops(self, robot_id: str) -> int:
        """Plot samples the web layer dropped for slow clients."""
        return self._drops.get(robot_id, 0)

    def plot_subscribers(self) -> int:
        """How many telemetry connections receive plot messages."""
        return sum(1 for client in self._clients if client.plots)

    # ------------------------------------------------------------------ period task

    async def _run(self) -> None:
        ctx = self._ctx
        runtime = ctx.runtime
        period_s = 1.0 / runtime.config.server.telemetry_hz
        due = time.perf_counter()
        last_touch = 0.0
        while True:
            now = time.perf_counter()
            if runtime.stopping:
                for conn in tuple(ctx.connections):
                    conn.request_close(1001, "shutdown", "The dashboard server is stopping.")
            if ctx.clients.attended and now - last_touch >= _ATTENDANCE_PERIOD_S:
                runtime.registry.touch_attendance()
                last_touch = now
            self._offer_states()
            due += period_s
            delay = due - time.perf_counter()
            if delay < -period_s:  # far behind: skip the missed periods instead of bursting
                due = time.perf_counter()
                delay = 0.0
            await asyncio.sleep(max(delay, 0.0))

    def _offer_states(self) -> None:
        if not self._clients:
            return
        runtime = self._ctx.runtime
        wanted = {robot_id for client in self._clients for robot_id in client.robots}
        now_ns = time.perf_counter_ns()
        texts: dict[str, str] = {}
        for robot_id in wanted:
            message = runtime.state_builder.state_message(
                runtime.registry.snapshot(robot_id),
                now_ns,
                extra_plot_drops=self._drops.get(robot_id, 0),
            )
            texts[robot_id] = message.model_dump_json()
        for client in self._clients:
            for robot_id in client.robots:
                client.slots[robot_id] = texts[robot_id]  # replaces an unsent one: latest wins
            client.wake.set()

    # ------------------------------------------------------------------ a connection

    def _select(self, requested: list[str] | None) -> tuple[tuple[str, ...], list[str]]:
        known = self._ctx.runtime.registry.robot_ids
        if requested is None:
            return known, []
        chosen = tuple(dict.fromkeys(robot_id for robot_id in requested if robot_id in known))
        unknown = [robot_id for robot_id in requested if robot_id not in known]
        return chosen, unknown

    def _start_plots(self, client: _Client) -> None:
        client.plot_cursor.clear()
        client.plot_gap.clear()
        if not client.plots:
            return
        registry = self._ctx.runtime.registry
        for robot_id in client.robots:
            feedback = registry.snapshot(robot_id).feedback
            client.plot_cursor[robot_id] = 0 if feedback is None else feedback.packet_seq

    def _note_plots(self) -> None:
        self._ctx.probes.note_plot_subscribers(self.plot_subscribers())

    async def serve(self, ws: WebSocket, hello: models.TelemetryHello) -> None:
        """Run one telemetry connection after its ``hello``."""
        ctx = self._ctx
        runtime = ctx.runtime
        bus = runtime.registry.events
        conn = WsConn(ws, "telemetry", hello.client_id)
        robots, unknown = self._select(hello.robots)
        client = _Client(conn, robots, hello.plots)
        previous = ctx.clients.connect(hello.client_id, "telemetry", client)
        if isinstance(previous, _Client):
            previous.conn.request_close(
                4410, "replaced", "A newer connection with the same client id replaced this one."
            )
        ctx.connections.add(conn)
        announced = False
        try:
            # What the client may continue from (api.md 6.2).
            last = hello.last_event_seq
            resume = (
                hello.instance_id == runtime.instance_id
                and last is not None
                and bus.first_seq <= last + 1
                and last <= bus.last_seq
            )
            cursor = last if resume and last is not None else max(bus.last_seq - _RESET_EVENTS, 0)
            await conn.send_model(
                models.TelemetryWelcome(
                    type="welcome",
                    instance_id=runtime.instance_id,
                    server_version=__version__,
                    ui_build_id=runtime.ui_build_id,
                    started_utc=runtime.started_utc,
                    t_ms=runtime.state_builder.server_ms(time.perf_counter_ns()),
                    events_reset=not resume,
                    next_event_seq=cursor + 1,
                    selftest_running=runtime.selftest.status().running,
                )
            )
            client.event_cursor = cursor
            for robot_id in unknown:
                await self._error(
                    conn, "unknown_robot", f"There is no robot called {robot_id}.", robot_id
                )
            await self._send_events(client, replay=True)
            self._start_plots(client)
            self._clients.add(client)
            self._note_plots()
            ctx.client_event("connected", hello.client_id, "telemetry")
            announced = True
            tasks = [
                asyncio.create_task(self._sender(client), name="cr3-telemetry-send"),
                asyncio.create_task(self._receiver(client), name="cr3-telemetry-recv"),
                asyncio.create_task(conn.closing.wait(), name="cr3-telemetry-close"),
            ]
            try:
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    if not task.cancelled() and task.exception() is not None:
                        _log.error("telemetry connection failed", exc_info=task.exception())
                        conn.request_close(1011, "internal", "The server met an unexpected error.")
                conn.request_close(1000, None)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except ConnectionClosing:
            pass
        finally:
            self._clients.discard(client)
            ctx.connections.discard(conn)
            was_current = ctx.clients.disconnect(hello.client_id, "telemetry", client)
            if announced and was_current:
                ctx.client_event("disconnected", hello.client_id, "telemetry")
            self._note_plots()
            await conn.finish()

    # ------------------------------------------------------------------ sending

    async def _sender(self, client: _Client) -> None:
        conn = client.conn
        plot_period_s = self._ctx.runtime.config.server.plot_batch_ms / 1000.0
        next_plot = time.perf_counter() + plot_period_s
        try:
            while True:
                timeout = max(next_plot - time.perf_counter(), 0.0) if client.plots else None
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(client.wake.wait(), timeout)
                client.wake.clear()
                await self._send_events(client, replay=False)
                slots, client.slots = client.slots, {}
                for text in slots.values():
                    await conn.send_text(text)
                if client.plots and time.perf_counter() >= next_plot:
                    await self._send_plots(client)
                    next_plot += plot_period_s
                    if next_plot < time.perf_counter():
                        next_plot = time.perf_counter() + plot_period_s
        except ConnectionClosing:
            return

    async def _send_events(self, client: _Client, *, replay: bool) -> None:
        bus = self._ctx.runtime.registry.events
        conn = client.conn
        waiting = bus.last_seq - client.event_cursor
        if not replay and (
            waiting > _MAX_EVENTS_WAITING or client.event_cursor + 1 < bus.first_seq
        ):
            conn.request_close(
                4408, "slow_client", "The client did not take its events fast enough."
            )
            raise ConnectionClosing
        start_ns = self._ctx.runtime.server_start_ns
        while True:
            events, _ = bus.since(client.event_cursor, limit=_EVENTS_PER_MESSAGE)
            if not events:
                return
            message = models.EventsMessage(
                type="events", events=[event_model(event, start_ns=start_ns) for event in events]
            )
            await conn.send_model(message)
            client.event_cursor = events[-1].seq
            if not replay:
                return  # at most one `events` message per period

    async def _send_plots(self, client: _Client) -> None:
        registry = self._ctx.runtime.registry
        start_ns = self._ctx.runtime.server_start_ns
        for robot_id in client.robots:
            cursor = client.plot_cursor.get(robot_id, 0)
            samples = registry.unit(robot_id).plot_samples(cursor, limit=_PLOT_FETCH_LIMIT)
            if not samples:
                continue
            gap = client.plot_gap.pop(robot_id, False)
            if samples[0].packet_seq != cursor + 1:
                gap = True  # the ring no longer held them
                self._drops[robot_id] = (
                    self._drops.get(robot_id, 0) + samples[0].packet_seq - cursor - 1
                )
            if len(samples) > _MAX_PLOT_WAITING:
                excess = len(samples) - _MAX_PLOT_WAITING
                samples = samples[excess:]
                gap = True
                self._drops[robot_id] = self._drops.get(robot_id, 0) + excess
            client.plot_cursor[robot_id] = samples[-1].packet_seq
            await client.conn.send_model(
                models.PlotMessage(
                    type="plot",
                    robot_id=robot_id,
                    first_packet_seq=samples[0].packet_seq,
                    gap_before=gap,
                    t_ms=[(s.t_rx_ns - start_ns) / _NS_PER_MS for s in samples],
                    joints_deg=[list(s.q_actual_deg) for s in samples],
                    joint_speeds_deg_s=[list(s.qd_actual_deg_s) for s in samples],
                    joint_currents=[list(s.i_actual) for s in samples],
                    joint_temperatures_c=[list(s.motor_temperatures) for s in samples],
                )
            )

    # ------------------------------------------------------------------ receiving

    async def _receiver(self, client: _Client) -> None:
        conn = client.conn
        try:
            while True:
                message = await conn.ws.receive()
                if message["type"] == "websocket.disconnect":
                    conn.gone = True
                    return
                text = message.get("text")
                obj = parse_frame(text)
                if not isinstance(obj, dict):
                    conn.request_close(4400, "bad_message", bad_frame_message(text))
                    return
                try:
                    parsed = _CLIENT_MESSAGE.validate_python(obj)
                except ValidationError:
                    await self._error(conn, "bad_message", "The message is malformed.")
                    continue
                if isinstance(parsed, models.TelemetrySubscribe):
                    await self._subscribe(client, parsed)
                else:
                    await self._error(conn, "bad_message", "The hello message was already sent.")
        except ConnectionClosing:
            return

    @staticmethod
    async def _error(conn: WsConn, code: str, message: str, robot_id: str | None = None) -> None:
        await conn.send_model(
            models.ErrorMessage.model_validate(
                {
                    "type": "error",
                    "code": code,
                    "message": message,
                    "robot_id": robot_id,
                    "details": {},
                }
            )
        )

    async def _subscribe(self, client: _Client, message: models.TelemetrySubscribe) -> None:
        robots, unknown = self._select(message.robots)
        for robot_id in unknown:
            await self._error(
                client.conn, "unknown_robot", f"There is no robot called {robot_id}.", robot_id
            )
        client.robots = robots
        client.plots = message.plots
        client.slots = {
            robot_id: text for robot_id, text in client.slots.items() if robot_id in robots
        }
        self._start_plots(client)
        self._note_plots()


async def telemetry_endpoint(ws: WebSocket) -> None:
    """The ``/ws/telemetry`` endpoint."""
    ctx: WebContext = ws.app.state.web
    ctx.telemetry.ensure_started()
    hello = await handshake(ctx, ws, models.TelemetryHello)
    if hello is not None:
        await ctx.telemetry.serve(ws, hello)
