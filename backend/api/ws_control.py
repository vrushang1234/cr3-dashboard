"""``/ws/control``: the handshake, pings (time sync and the self-test probe), page reports.

Phase 1 implements ``hello``, ``ping``, ``selftest_report`` and ``control_state`` (never
available). The lock messages are answered ``not_implemented`` with phase 2 and the motion
messages with phase 3 (``api.md`` 3 and 6.3).
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocket

from backend.api import models
from backend.api.routes_server import CONTROL_SETTINGS
from backend.api.ws_telemetry import ConnectionClosing, WsConn, handshake
from backend.core.selftest import WebProbeResults
from backend.session.clients import ClientRegistry, ClockOffset

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = ["ControlHub", "SelfTestProbes", "control_endpoint"]

_log = logging.getLogger("cr3.api.control")

_CLIENT_MESSAGE: Final[TypeAdapter[Any]] = TypeAdapter(models.ControlClientMessage)
_NS_PER_MS: Final = 1_000_000.0
# The page learns that a run began from the `selftest` event and then speeds its pings up, so
# the first part of a run is not measured (a decision; the specification is silent).
_GRACE_S: Final = 1.5
# A page counts as present "throughout" if it was connected at the start, first spoke within this
# long of the start and last spoke within this long of the end, with no longer silence between.
_PRESENCE_S: Final = 2.0
_REPORT_PRESENCE_S: Final = 2.5

_LATER_PHASE: Final[dict[str, int]] = {
    "lock_request": 2,
    "take_over": 2,
    "lock_release": 2,
    "motion_start": 3,
    "motion_heartbeat": 3,
    "motion_stop": 3,
}


@dataclass(slots=True)
class _ConnProbe:
    """What one control connection showed during a self-test run."""

    open_at_start: bool
    closed: bool = False
    pings: int = 0
    first_ping_ns: int | None = None
    last_ping_ns: int | None = None
    max_raw_gap_ms: float = 0.0
    max_gap_ms: float | None = None  # intervals after the grace period
    max_age_ms: float | None = None
    first_report_ns: int | None = None
    last_report_ns: int | None = None
    visible_ok: bool = True


class SelfTestProbes:
    """The web layer's measurements of one self-test run (``core.md`` 13.2)."""

    def __init__(self) -> None:
        self._known: set[int] = set()  # control connections that are open now
        self._probes: dict[int, _ConnProbe] = {}
        self._start_ns: int | None = None
        self._plots_ok = False
        self._plot_subscribers = 0
        self._loop_delay_max_ms: float | None = None

    # ------------------------------------------------------------------ connections

    def connection_opened(self, key: int) -> None:
        self._known.add(key)

    def connection_closed(self, key: int) -> None:
        self._known.discard(key)
        probe = self._probes.get(key)
        if probe is not None:
            probe.closed = True

    def note_plot_subscribers(self, count: int) -> None:
        self._plot_subscribers = count
        if count == 0:
            self._plots_ok = False

    # ------------------------------------------------------------------ run

    def begin(self, now_ns: int) -> None:
        """A run starts: forget the last one and record who is present."""
        self._start_ns = now_ns
        self._probes = {key: _ConnProbe(open_at_start=True) for key in self._known}
        self._plots_ok = self._plot_subscribers > 0
        self._loop_delay_max_ms = None

    def reset(self) -> None:
        """A run did not start."""
        self._start_ns = None
        self._probes = {}

    def note_loop_delay(self, delay_ms: float) -> None:
        if self._start_ns is not None and (
            self._loop_delay_max_ms is None or delay_ms > self._loop_delay_max_ms
        ):
            self._loop_delay_max_ms = delay_ms

    def note_ping(self, key: int, rx_ns: int, age_ms: float) -> None:
        start = self._start_ns
        if start is None:
            return
        probe = self._probes.setdefault(key, _ConnProbe(open_at_start=False))
        if probe.last_ping_ns is not None:
            gap_ms = (rx_ns - probe.last_ping_ns) / _NS_PER_MS
            probe.max_raw_gap_ms = max(probe.max_raw_gap_ms, gap_ms)
            if (rx_ns - start) / 1e9 >= _GRACE_S:
                probe.max_gap_ms = (
                    gap_ms if probe.max_gap_ms is None else max(probe.max_gap_ms, gap_ms)
                )
        if (rx_ns - start) / 1e9 >= _GRACE_S:
            probe.max_age_ms = age_ms if probe.max_age_ms is None else max(probe.max_age_ms, age_ms)
        if probe.first_ping_ns is None:
            probe.first_ping_ns = rx_ns
        probe.last_ping_ns = rx_ns
        probe.pings += 1

    def note_report(self, key: int, rx_ns: int, message: models.SelfTestReport) -> None:
        if self._start_ns is None:
            return
        probe = self._probes.setdefault(key, _ConnProbe(open_at_start=False))
        if probe.first_report_ns is None:
            probe.first_report_ns = rx_ns
        probe.last_report_ns = rx_ns
        if not (message.document_visible and message.plots_visible and message.viewer_visible):
            probe.visible_ok = False

    def finish(self, end_ns: int) -> WebProbeResults:
        """The measurements of the run that ends now."""
        start = self._start_ns or end_ns
        ranked: list[tuple[bool, bool, int, _ConnProbe]] = []
        for probe in self._probes.values():
            pinging = (
                probe.open_at_start
                and not probe.closed
                and probe.first_ping_ns is not None
                and probe.last_ping_ns is not None
                and (probe.first_ping_ns - start) / 1e9 <= _PRESENCE_S
                and (end_ns - probe.last_ping_ns) / 1e9 <= _PRESENCE_S
                and probe.max_raw_gap_ms / 1e3 <= _PRESENCE_S
            )
            visible = (
                probe.visible_ok
                and probe.first_report_ns is not None
                and probe.last_report_ns is not None
                and (probe.first_report_ns - start) / 1e9 <= _REPORT_PRESENCE_S
                and (end_ns - probe.last_report_ns) / 1e9 <= _REPORT_PRESENCE_S
            )
            ranked.append((pinging and visible, pinging, probe.pings, probe))
        best = max(ranked, key=lambda item: item[:3], default=None)
        result = WebProbeResults(
            event_loop_delay_max_ms=self._loop_delay_max_ms,
            ping_interval_max_ms=None if best is None else best[3].max_gap_ms,
            ping_age_max_ms=None if best is None else best[3].max_age_ms,
            telemetry_subscribed_throughout=self._plots_ok,
            control_pinging_throughout=best is not None and best[1],
            page_visible_throughout=best is not None and best[0],
        )
        self._start_ns = None
        return result


class _ControlClient:
    """What the client registry holds for a control connection."""

    def __init__(self, conn: WsConn) -> None:
        self.conn = conn


class ControlHub:
    """Serves every control connection."""

    def __init__(self, ctx: WebContext) -> None:
        self._ctx = ctx

    def _lock_state(self, robot_id: str) -> models.ControlState:
        return models.ControlState(
            type="control_state",
            robot_id=robot_id,
            lock=models.LockInfo(
                available=False, holder_client_id=None, holder_label=None, since_ms=None
            ),
            you_hold=False,
            code=None,
            message="The control lock is not available yet. It arrives with Phase 2.",
        )

    async def serve(self, ws: WebSocket, hello: models.ControlHello) -> None:
        """Run one control connection after its ``hello``."""
        ctx = self._ctx
        runtime = ctx.runtime
        conn = WsConn(ws, "control", hello.client_id)
        clock = ClockOffset()
        key = id(conn)
        try:
            clock.age_ms(hello.t_ms, time.perf_counter_ns())
        except ValueError:
            conn.request_close(4400, "bad_message", "The hello message has a bad t_ms.")
            await conn.finish()
            return
        holder = _ControlClient(conn)
        previous = ctx.clients.connect(hello.client_id, "control", holder)
        if isinstance(previous, _ControlClient):
            previous.conn.request_close(
                4410, "replaced", "A newer connection with the same client id replaced this one."
            )
        ctx.connections.add(conn)
        ctx.probes.connection_opened(key)
        announced = False
        try:
            await conn.send_model(
                models.ControlWelcome(
                    type="welcome",
                    instance_id=runtime.instance_id,
                    client_id=hello.client_id,
                    client_label=ClientRegistry.label(hello.client_id),
                    settings=CONTROL_SETTINGS,
                    selftest_running=runtime.selftest.status().running,
                )
            )
            for robot_id in runtime.registry.robot_ids:
                await conn.send_model(self._lock_state(robot_id))
            ctx.client_event("connected", hello.client_id, "control")
            announced = True
            receiver = asyncio.create_task(
                self._receiver(conn, clock, key), name="cr3-control-recv"
            )
            closer = asyncio.create_task(conn.closing.wait(), name="cr3-control-close")
            try:
                done, _ = await asyncio.wait(
                    {receiver, closer}, return_when=asyncio.FIRST_COMPLETED
                )
                if (
                    receiver in done
                    and not receiver.cancelled()
                    and receiver.exception() is not None
                ):
                    _log.error("control connection failed", exc_info=receiver.exception())
                    conn.request_close(1011, "internal", "The server met an unexpected error.")
                conn.request_close(1000, None)
            finally:
                for task in (receiver, closer):
                    task.cancel()
                await asyncio.gather(receiver, closer, return_exceptions=True)
        except ConnectionClosing:
            pass
        finally:
            ctx.connections.discard(conn)
            ctx.probes.connection_closed(key)
            was_current = ctx.clients.disconnect(hello.client_id, "control", holder)
            if announced and was_current:
                ctx.client_event("disconnected", hello.client_id, "control")
            await conn.finish()

    async def _receiver(self, conn: WsConn, clock: ClockOffset, key: int) -> None:
        runtime = self._ctx.runtime
        try:
            while True:
                message = await conn.ws.receive()
                rx_ns = time.perf_counter_ns()
                if message["type"] == "websocket.disconnect":
                    conn.gone = True
                    return
                text = message.get("text")
                try:
                    obj = json.loads(text) if text is not None else None
                except ValueError:
                    obj = None
                if not isinstance(obj, dict):
                    conn.request_close(4400, "bad_message", "A frame was not a JSON object.")
                    return
                try:
                    parsed = _CLIENT_MESSAGE.validate_python(obj)
                    age_ms = clock.age_ms(parsed.t_ms, rx_ns)
                except ValidationError, ValueError:
                    await self._error(conn, "bad_message", "The message is malformed.")
                    continue
                if isinstance(parsed, models.Ping):
                    self._ctx.probes.note_ping(key, rx_ns, age_ms)
                    await conn.send_model(
                        models.Pong(
                            type="pong",
                            n=parsed.n,
                            t_ms=parsed.t_ms,
                            server_t_ms=runtime.state_builder.server_ms(time.perf_counter_ns()),
                            age_ms=age_ms,
                            time_synced=clock.synced,
                        )
                    )
                elif isinstance(parsed, models.SelfTestReport):
                    self._ctx.probes.note_report(key, rx_ns, parsed)
                elif isinstance(parsed, models.ControlHello):
                    await self._error(conn, "bad_message", "The hello message was already sent.")
                else:
                    await self._later_phase(conn, parsed)
        except ConnectionClosing:
            return

    async def _later_phase(self, conn: WsConn, parsed: Any) -> None:
        robot_id: str = parsed.robot_id
        if robot_id not in self._ctx.runtime.registry.robot_ids:
            await self._error(
                conn, "unknown_robot", f"There is no robot called {robot_id}.", robot_id
            )
            return
        phase = _LATER_PHASE[parsed.type]
        await self._error(
            conn,
            "not_implemented",
            f"This function arrives with Phase {phase}.",
            robot_id,
            {"phase": phase},
        )

    @staticmethod
    async def _error(
        conn: WsConn,
        code: str,
        message: str,
        robot_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        await conn.send_model(
            models.ErrorMessage.model_validate(
                {
                    "type": "error",
                    "code": code,
                    "message": message,
                    "robot_id": robot_id,
                    "details": details or {},
                }
            )
        )


async def control_endpoint(ws: WebSocket) -> None:
    """The ``/ws/control`` endpoint."""
    ctx: WebContext = ws.app.state.web
    ctx.telemetry.ensure_started()
    hello = await handshake(ctx, ws, models.ControlHello)
    if hello is not None:
        await ctx.control.serve(ws, hello)
