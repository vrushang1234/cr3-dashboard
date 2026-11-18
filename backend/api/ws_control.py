"""``/ws/control``: the handshake, pings (time sync and the self-test probe), page reports,
and the control lock (``session.md`` 5, ``api.md`` 6.3).

``hello`` takes the lock of every robot whose lock is free; ``lock_request``, ``take_over`` and
``lock_release`` change it; every change is sent as ``control_state`` to every control
connection and published as a ``control_lock`` event. A connection that has sent nothing for
``CONTROL_SILENCE_S`` is closed (4408) so that a frozen tab cannot keep the lock. The motion
messages are answered ``not_implemented`` with phase 3.
"""

import asyncio
import contextlib
import json
import logging
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocket

from backend.api import models
from backend.api.routes_control import publish_lock_change
from backend.api.routes_server import CONTROL_SETTINGS
from backend.api.routes_views import lock_info
from backend.api.ws_telemetry import ConnectionClosing, WsConn, handshake
from backend.core.drivers import Command
from backend.core.selftest import WebProbeResults
from backend.core.state_machine import CommandKind, RobotState
from backend.session.clients import ClientRegistry, ClockOffset
from backend.session.control_lock import CONTROL_SILENCE_S, LockChange, LockResult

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

_LOCK_TICK_S: Final = 0.05
_REFUSAL_TEXT: Final[dict[str, str]] = {
    "lock_held": "Another tab holds control of this robot.",
    "not_lock_holder": "You do not hold control of this robot.",
    "halt_failed": "The arm did not come to rest in time.",
    "phase_locked": "This function is locked until the earlier phase has passed on this robot.",
    "not_implemented": "This function arrives with a later phase.",
}
_LATER_PHASE: Final[dict[str, int]] = {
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

    def __init__(self, conn: WsConn, clock: ClockOffset) -> None:
        self.conn = conn
        self.clock = clock
        self.last_rx_ns = time.perf_counter_ns()


class ControlHub:
    """Serves every control connection and keeps the control locks current."""

    def __init__(self, ctx: WebContext) -> None:
        self._ctx = ctx
        self._live: dict[str, _ControlClient] = {}  # client id -> its current connection
        self._take_overs: dict[str, str] = {}  # robot id -> requester client id
        self._task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ------------------------------------------------------------------ life cycle

    def ensure_started(self) -> None:
        """Start the lock tick (every 50 ms) on the running loop."""
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._loop is not loop:
            self._loop = loop
            self._task = loop.create_task(self._run(), name="cr3-control-lock-tick")

    async def stop(self) -> None:
        """Stop the lock tick."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

    def holds(self, robot_id: str, client_id: str) -> bool:
        """``session.md`` 5: the client holds the lock and has an open, time-synced connection."""
        client = self._live.get(client_id)
        return self._ctx.locks.holds(
            robot_id,
            client_id,
            connected=client is not None and not client.conn.closing.is_set(),
            synced=client is not None and client.clock.synced,
        )

    # ------------------------------------------------------------------ lock tick

    async def _run(self) -> None:
        while True:
            await asyncio.sleep(_LOCK_TICK_S)
            try:
                await self._tick()
            except Exception:  # noqa: BLE001 - the tick must keep running whatever fails
                _log.exception("control lock tick failed")

    async def _tick(self) -> None:
        ctx = self._ctx
        registry = ctx.runtime.registry
        now_ns = time.perf_counter_ns()
        for change in ctx.locks.tick(now_ns):
            await self._changed(change)
        for robot_id, requester in tuple(self._take_overs.items()):
            snapshot = registry.snapshot(robot_id)
            stream_active = (
                snapshot.control.motion is not None or snapshot.state is RobotState.STREAMING
            )
            try:
                result = ctx.locks.poll_take_over(
                    robot_id,
                    at_rest=snapshot.control.at_rest,
                    stream_active=stream_active,
                    now_ns=now_ns,
                )
            except RuntimeError:
                del self._take_overs[robot_id]
                continue
            if result is None:
                continue
            del self._take_overs[robot_id]
            if result.ok and result.change is not None:
                await self._changed(result.change)
                continue
            if result.code == "halt_failed":
                # The arm did not come to rest in time: Stop for that robot (latched).
                self._submit_for(
                    robot_id,
                    CommandKind.STOP,
                    {"reason": "take over: the arm did not stop"},
                    requester,
                )
            await self._send_to(
                requester,
                robot_id,
                code=result.code,
                message="The take over failed: the arm did not come to rest in time. "
                "Stop was applied. Control stays where it was.",
            )

    def _submit_for(
        self, robot_id: str, kind: CommandKind, params: dict[str, Any], client_id: str
    ) -> bool:
        try:
            result = self._ctx.runtime.registry.submit(
                Command(
                    robot_id=robot_id,
                    kind=kind,
                    params=params,
                    origin="operator",
                    client_id=client_id,
                )
            )
        except Exception:  # noqa: BLE001 - a failing submit must not end the tick
            _log.exception("could not submit %s for %s", kind.value, robot_id)
            return False
        return result.accepted

    # ------------------------------------------------------------------ control_state

    def _state(
        self,
        robot_id: str,
        viewer_id: str,
        *,
        code: str | None = None,
        message: str | None = None,
    ) -> models.ControlState:
        ctx = self._ctx
        view = ctx.locks.view(robot_id)
        if message is None:
            if not view.available:
                message = "The control lock is not available for this robot."
            elif view.holder_label is None:
                message = "Nobody holds control of this robot."
            elif view.holder_client_id == viewer_id:
                message = (
                    "You hold control of this robot."
                    if self.holds(robot_id, viewer_id)
                    else "Control is being set up for this tab."
                )
            else:
                message = f"{view.holder_label} holds control of this robot."
        return models.ControlState.model_validate(
            {
                "type": "control_state",
                "robot_id": robot_id,
                "lock": lock_info(ctx.runtime.state_builder, view, viewer_id),
                # "You hold" means a lock-requiring request is accepted (``session.md`` 5): the
                # lock is held AND the connection is time-synced, as ``holds`` requires.
                "you_hold": view.available and self.holds(robot_id, viewer_id),
                "code": code,
                "message": message,
            }
        )

    async def _send_to(
        self,
        client_id: str,
        robot_id: str,
        *,
        code: str | None = None,
        message: str | None = None,
    ) -> None:
        client = self._live.get(client_id)
        if client is None:
            return
        with contextlib.suppress(ConnectionClosing):
            await client.conn.send_model(
                self._state(robot_id, client_id, code=code, message=message)
            )

    async def _broadcast(self, robot_id: str, *, skip: str | None = None) -> None:
        targets = [cid for cid in tuple(self._live) if cid != skip]
        await asyncio.gather(*(self._send_to(cid, robot_id) for cid in targets))

    async def _changed(self, change: LockChange, *, skip: str | None = None) -> None:
        publish_lock_change(self._ctx, change)
        await self._broadcast(change.robot_id, skip=skip)

    # ------------------------------------------------------------------ a connection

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
        self.ensure_started()
        holder = _ControlClient(conn, clock)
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
            self._live[hello.client_id] = holder
            changes = ctx.locks.on_connect(
                hello.client_id, ClientRegistry.label(hello.client_id), time.perf_counter_ns()
            )
            for robot_id in runtime.registry.robot_ids:
                await conn.send_model(self._state(robot_id, hello.client_id))
            for change in changes:
                await self._changed(change, skip=hello.client_id)
            ctx.client_event("connected", hello.client_id, "control")
            announced = True
            receiver = asyncio.create_task(
                self._receiver(conn, clock, key, holder, hello.client_id),
                name="cr3-control-recv",
            )
            closer = asyncio.create_task(conn.closing.wait(), name="cr3-control-close")
            silence = asyncio.create_task(self._silence(conn, holder), name="cr3-control-silence")
            try:
                done, _ = await asyncio.wait(
                    {receiver, closer, silence}, return_when=asyncio.FIRST_COMPLETED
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
                for task in (receiver, closer, silence):
                    task.cancel()
                await asyncio.gather(receiver, closer, silence, return_exceptions=True)
        except ConnectionClosing:
            pass
        finally:
            ctx.connections.discard(conn)
            ctx.probes.connection_closed(key)
            was_current = ctx.clients.disconnect(hello.client_id, "control", holder)
            if was_current:
                # A connection that a newer one replaced does not start the grace period.
                if self._live.get(hello.client_id) is holder:
                    del self._live[hello.client_id]
                ctx.locks.on_disconnect(hello.client_id, time.perf_counter_ns())
            if announced and was_current:
                ctx.client_event("disconnected", hello.client_id, "control")
            await conn.finish()

    @staticmethod
    async def _silence(conn: WsConn, client: _ControlClient) -> None:
        """Close the connection once it has sent nothing for ``CONTROL_SILENCE_S``."""
        while True:
            quiet_s = (time.perf_counter_ns() - client.last_rx_ns) / 1e9
            remaining_s = CONTROL_SILENCE_S - quiet_s
            if remaining_s <= 0.0:
                conn.request_close(
                    4408, "slow_client", "Nothing was received from this tab for 5 seconds."
                )
                return
            await asyncio.sleep(remaining_s)

    async def _receiver(
        self, conn: WsConn, clock: ClockOffset, key: int, client: _ControlClient, client_id: str
    ) -> None:
        runtime = self._ctx.runtime
        try:
            while True:
                message = await conn.ws.receive()
                rx_ns = time.perf_counter_ns()
                client.last_rx_ns = rx_ns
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
                    was_synced = clock.synced
                    age_ms = clock.age_ms(parsed.t_ms, rx_ns)
                except ValidationError, ValueError:
                    await self._error(conn, "bad_message", "The message is malformed.")
                    continue
                if clock.synced and not was_synced:
                    # The connection just became time-synced: a holder's lock now works, so
                    # tell it (its earlier ``control_state`` said it did not hold yet).
                    for robot_id in runtime.registry.robot_ids:
                        await self._send_to(client_id, robot_id)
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
                elif isinstance(parsed, models.LockRequest | models.TakeOver | models.LockRelease):
                    await self._lock_message(conn, client_id, parsed)
                else:
                    await self._later_phase(conn, parsed)
        except ConnectionClosing:
            return

    async def _lock_message(
        self,
        conn: WsConn,  # noqa: ARG002 - kept so every handler has the same shape
        client_id: str,
        parsed: models.LockRequest | models.TakeOver | models.LockRelease,
    ) -> None:
        ctx = self._ctx
        robot_id = parsed.robot_id
        if robot_id not in ctx.runtime.registry.robot_ids:
            await self._send_error_to(client_id, "unknown_robot", robot_id)
            return
        now_ns = time.perf_counter_ns()
        locks = ctx.locks
        if isinstance(parsed, models.LockRequest):
            result = locks.request(robot_id, client_id, now_ns)
        elif isinstance(parsed, models.LockRelease):
            result = locks.release(robot_id, client_id, now_ns)
        else:
            result = locks.begin_take_over(robot_id, client_id, now_ns)
            if result.ok:
                # Halt first; the tick passes the lock on once the arm is at rest.
                self._submit_for(robot_id, CommandKind.HALT, {}, client_id)
                self._take_overs[robot_id] = client_id
                await self._send_to(
                    client_id,
                    robot_id,
                    message="Taking over: waiting for the arm to come to rest.",
                )
                return
        await self._lock_answer(client_id, robot_id, result)

    async def _send_error_to(self, client_id: str, code: str, robot_id: str) -> None:
        client = self._live.get(client_id)
        if client is not None:
            await self._error(client.conn, code, f"There is no robot called {robot_id}.", robot_id)

    async def _lock_answer(self, client_id: str, robot_id: str, result: LockResult) -> None:
        if result.ok and result.change is not None:
            await self._changed(result.change)
        elif result.ok:
            await self._send_to(client_id, robot_id)
        else:
            await self._send_to(
                client_id, robot_id, code=result.code, message=_REFUSAL_TEXT.get(result.code or "")
            )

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
