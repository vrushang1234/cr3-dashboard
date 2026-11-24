"""``/ws/control``: the handshake, pings (time sync and the self-test probe), page reports,
and the control lock (``session.md`` 5, ``api.md`` 6.3).

``hello`` takes the lock of every robot whose lock is free; ``lock_request``, ``take_over`` and
``lock_release`` change it; every change is sent as ``control_state`` to every control
connection and published as a ``control_lock`` event. A connection that has sent nothing for
``CONTROL_SILENCE_S`` is closed (4408) so that a frozen tab cannot keep the lock.

Phase 3: ``motion_start``, ``motion_heartbeat`` and ``motion_stop`` (``session.md`` 6). A motion
is owned by one control connection. A start is checked in the order of the M5 task file 5.1 and of
the orchestrator's ruling 35 (the lock, sync and lateness first, then ``MotionRegistry.begin``,
then the plan's token) and then handed to the core, which decides whether the robot may move; the
API never decides that. Heartbeats and Stop count only from the owner. When the owning
connection closes, is replaced or loses the lock, every motion it owns is stopped through the core
at once. ``motion_state`` goes to the owner only.

Phase 4 (M6 section 9.2, ``session.md`` 5): ``take_over`` is refused while the robot is in drag
mode, and when a robot's lock becomes free while drag mode of ours is on, ``drag_stop`` is
submitted with origin ``server`` (``gripper.md`` 11.3, rule 3).
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final, get_args

from pydantic import TypeAdapter, ValidationError
from starlette.websockets import WebSocket

from backend.api import models
from backend.api.routes_control import publish_lock_change
from backend.api.routes_motion import (
    PLAN_ARM_TOLERANCE_DEG,
    issue_plan_token,
    motion_refusal_text,
    plan_binding,
)
from backend.api.routes_server import control_settings
from backend.api.routes_views import lock_info
from backend.api.ws_telemetry import (
    ConnectionClosing,
    WsConn,
    bad_frame_message,
    handshake,
    parse_frame,
)
from backend.control.planner import FRAME_TOL
from backend.core.capabilities import Capability
from backend.core.drivers import Command, CommandOrigin
from backend.core.selftest import WebProbeResults
from backend.core.snapshot import RobotSnapshot
from backend.core.state_machine import CommandKind, RobotState
from backend.session.clients import ClientRegistry, ClockOffset
from backend.session.control_lock import (
    CONTROL_SILENCE_S,
    DRAG_TAKE_OVER_AT_ROBOT_MESSAGE,
    DRAG_TAKE_OVER_MESSAGE,
    LockChange,
    LockResult,
)
from backend.session.motions import MOTION_START_MAX_AGE_MS, MotionRegistry, effective_ns

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = ["ControlHub", "SelfTestProbes", "control_endpoint", "drag_on"]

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
    "shutting_down": "The dashboard server is stopping.",
    "halt_failed": "The arm did not come to rest in time.",
    "phase_locked": "This function is locked until the earlier phase has passed on this robot.",
    "not_implemented": "This function arrives with a later phase.",
}
_WATCH_S: Final = 0.02  # motion watcher period: events, lock ownership, stopping notices
_ORPHAN_S: Final = 0.5  # a motion the core no longer shows, whose end event never came
_END_REASONS: Final = frozenset(
    {
        "released",
        "arrived",
        "heartbeat_lost",
        "connection_closed",
        "lock_lost",
        "stop",
        "fault",
        "halted",
    }
)
_ERROR_CODES: Final[frozenset[str]] = frozenset(get_args(models.ErrorCode))
_DRAG_MODE: Final = 6  # robot_mode in drag mode (protocol.md 7)


def drag_on(snapshot: RobotSnapshot) -> bool:
    """``session.md`` 5: the robot is in drag mode, ours or not. The snapshot shows
    ``drag_ours``, or its newest feedback view, fresh or not, shows ``drag_status == 1`` or
    ``robot_mode == 6``. Whatever the robot's grant."""
    if snapshot.control.drag_ours:
        return True
    view = snapshot.feedback
    return view is not None and (
        view.packet.drag_status == 1 or view.packet.robot_mode == _DRAG_MODE
    )


@dataclass(slots=True)
class _Owned:
    """A started motion and the connection that owns it."""

    motion_id: str
    client_id: str
    holder: _ControlClient
    started_ns: int
    stop_sent: bool = False
    stopping_sent: bool = False
    orphan_since_ns: int | None = None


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


# holder, robot id, motion id, status, end reason, message: one motion_state for the owner
_Notice = tuple[_ControlClient, str, str, str, str | None, str]


class ControlHub:
    """Serves every control connection and keeps the control locks current."""

    def __init__(self, ctx: WebContext) -> None:
        self._ctx = ctx
        self._live: dict[str, _ControlClient] = {}  # client id -> its current connection
        self._take_overs: dict[str, str] = {}  # robot id -> requester client id
        self._task: asyncio.Task[None] | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self.motions = MotionRegistry()
        self._owned: dict[str, _Owned] = {}  # robot id -> its started motion
        # Robots owed a `drag_stop` by the rule "nobody holds control" (ruling 129(i)).
        self._drag_stop_owed: set[str] = set()
        self._event_cursor = ctx.runtime.registry.events.last_seq

    # ------------------------------------------------------------------ life cycle

    def ensure_started(self) -> None:
        """Start the lock tick (every 50 ms) on the running loop."""
        loop = asyncio.get_running_loop()
        if self._task is None or self._task.done() or self._loop is not loop:
            self._loop = loop
            self._task = loop.create_task(self._run(), name="cr3-control-lock-tick")
            self._watch_task = loop.create_task(self._watch(), name="cr3-motion-watch")

    async def stop(self) -> None:
        """Stop the lock tick and the motion watcher."""
        tasks = [self._task, self._watch_task]
        self._task = self._watch_task = None
        for task in tasks:
            if task is not None:
                task.cancel()
        for task in tasks:
            if task is not None:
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
        changes = ctx.locks.tick(now_ns)
        self._end_drag_when_free()  # before anything is awaited: nobody can take the lock first
        for change in changes:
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
                    drag_on=drag_on(snapshot),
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
            if result.code == "state_refused":
                # Drag mode began while the take-over waited (ruling 117(b)): it ends, with no
                # halt and no Stop; the lock stays where it was.
                await self._send_to(
                    requester,
                    robot_id,
                    code=result.code,
                    message=self._drag_take_over_message(robot_id),
                )
                continue
            if result.code == "halt_failed":
                # The arm did not come to rest in time: Stop for that robot, latched as a fault
                # with cause ``halt_failed`` (rulings 100 N3 and 105: the stream is aborted and
                # ``ResetRobot()`` sent at once).
                self._submit_for(
                    robot_id,
                    CommandKind.STOP,
                    {"reason": "take over", "cause": "halt_failed"},
                    requester,
                    origin="server",  # ruling 114(b): only the server's own stop has a cause
                )
            await self._send_to(
                requester,
                robot_id,
                code=result.code,
                message="The take over failed: the arm did not come to rest in time. "
                "Stop was applied. Control stays where it was.",
            )

    def _drag_take_over_message(self, robot_id: str) -> str:
        """The words of a take-over refused in drag mode (ruling 117(b)). The refusal is given
        for drag mode whatever the robot's grant, so they offer Stop only where Stop sends
        ``StopDrag()``: ``power`` and ``drag`` both implemented and unlocked (the rule of
        BOARD.md ruling 167(c), ``core.md`` 7.6); elsewhere they say to turn it off at the robot.
        """
        statuses = self._ctx.runtime.registry.unit(robot_id).capability_statuses()
        granted = {s.capability for s in statuses if s.implemented and s.unlocked}
        if Capability.POWER in granted and Capability.DRAG in granted:
            return DRAG_TAKE_OVER_MESSAGE
        return DRAG_TAKE_OVER_AT_ROBOT_MESSAGE

    def _end_drag_when_free(self) -> None:
        """``session.md`` 5, ``gripper.md`` 11.3 rule 3: a robot whose control lock is free while
        its snapshot shows ``drag_ours`` gets ``drag_stop`` with origin ``server`` and reason
        ``unattended``. Once owed it stays owed, and is tried again every tick (a ``busy``
        refusal included), until it has been accepted or drag mode is no longer ours, also when
        another tab takes the lock in the meantime (ruling 129(i)). Synchronous."""
        ctx = self._ctx
        registry = ctx.runtime.registry
        for robot_id in registry.robot_ids:
            if not registry.snapshot(robot_id).control.drag_ours:
                self._drag_stop_owed.discard(robot_id)  # drag mode of ours has ended
                continue
            view = ctx.locks.view(robot_id)
            if view.available and view.holder_client_id is None:
                self._drag_stop_owed.add(robot_id)
            if robot_id not in self._drag_stop_owed:
                continue
            if self._submit_for(
                robot_id,
                CommandKind.DRAG_STOP,
                {"reason": "unattended"},
                None,
                origin="server",
            ):
                self._drag_stop_owed.discard(robot_id)

    def _submit_for(
        self,
        robot_id: str,
        kind: CommandKind,
        params: dict[str, Any],
        client_id: str | None,
        *,
        origin: CommandOrigin = "operator",
    ) -> bool:
        try:
            result = self._ctx.runtime.registry.submit(
                Command(
                    robot_id=robot_id,
                    kind=kind,
                    params=params,
                    origin=origin,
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
        self._enforce_ownership()  # a client that lost the lock stops its motions first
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
            # The replaced connection's motions stop at once, whatever it does next.
            self._stop_motions(holder=previous, reason="connection_closed")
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
                    settings=control_settings(runtime.registry),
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
                self._stop_motions(holder=holder, reason="connection_closed")
                conn.request_close(1000, None)
            finally:
                self._stop_motions(holder=holder, reason="connection_closed")
                for task in (receiver, closer, silence):
                    task.cancel()
                await asyncio.gather(receiver, closer, silence, return_exceptions=True)
        except ConnectionClosing:
            pass
        finally:
            self._stop_motions(holder=holder, reason="connection_closed")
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
                obj = parse_frame(text)
                if not isinstance(obj, dict):
                    conn.request_close(4400, "bad_message", bad_frame_message(text))
                    return
                try:
                    parsed = _CLIENT_MESSAGE.validate_python(obj)
                    was_synced = clock.synced
                    age_ms = clock.age_ms(parsed.t_ms, rx_ns)
                except ValidationError, ValueError:
                    self._stop_for_malformed_stop(client, obj)
                    if not await self._refuse_malformed_start(conn, obj):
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
                elif isinstance(parsed, models.MotionHeartbeat):
                    self._motion_heartbeat(client, parsed, rx_ns, age_ms)
                elif isinstance(parsed, models.MotionStop):
                    self._motion_stop(client, parsed)
                elif isinstance(parsed, models.MotionStart):
                    await self._motion_start(conn, client, clock, parsed, rx_ns, age_ms)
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
        if isinstance(parsed, models.LockRelease):
            # Giving up the lock ends the client's motion on that robot before anything else.
            self._stop_motions(client_id=client_id, robot_id=robot_id, reason="lock_lost")
        if isinstance(parsed, models.LockRequest):
            result = locks.request(robot_id, client_id, now_ns)
        elif isinstance(parsed, models.LockRelease):
            result = locks.release(robot_id, client_id, now_ns)
            if result.ok:
                self._end_drag_when_free()  # before anything is awaited
        else:
            result = locks.begin_take_over(
                robot_id,
                client_id,
                now_ns,
                drag_on=drag_on(ctx.runtime.registry.snapshot(robot_id)),
            )
            if result.code == "state_refused":
                # Ruling 117(b): refused at once; no halt, nothing is sent to the robot.
                await self._send_to(
                    client_id,
                    robot_id,
                    code=result.code,
                    message=self._drag_take_over_message(robot_id),
                )
                return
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

    # ------------------------------------------------------------------ motion (session.md 6)

    async def _send_motion_state(
        self,
        conn: WsConn,
        robot_id: str,
        motion_id: str,
        status: str,
        *,
        code: str | None = None,
        end_reason: str | None = None,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        """One ``motion_state``, to ``conn`` only: it never names a client. ``details`` is set for
        a ``plan_void`` refusal only (its ``reason``, M6 section 2)."""
        with contextlib.suppress(ConnectionClosing):
            await conn.send_model(
                models.MotionState.model_validate(
                    {
                        "type": "motion_state",
                        "robot_id": robot_id,
                        "motion_id": motion_id,
                        "status": status,
                        "code": code,
                        "end_reason": end_reason,
                        "message": message,
                        "details": details,
                    }
                )
            )

    async def _refuse_malformed_start(self, conn: WsConn, obj: dict[str, Any]) -> bool:
        """A ``motion_start`` that does not parse is still answered by one ``refused`` when it
        names a robot and a motion. Returns whether it was one."""
        robot_id = obj.get("robot_id")
        motion_id = obj.get("motion_id")
        if (
            obj.get("type") != "motion_start"
            or not isinstance(robot_id, str)
            or not isinstance(motion_id, str)
            or not robot_id
            or not motion_id
            or len(robot_id) > 200
            or len(motion_id) > 200
        ):
            return False
        await self._send_motion_state(
            conn,
            robot_id,
            motion_id,
            "refused",
            code="bad_message",
            message="The motion message is malformed.",
        )
        return True

    def _submit_motion(
        self, robot_id: str, kind: CommandKind, params: dict[str, Any], client_id: str | None
    ) -> Any:
        """Submit a motion command to the core. Never raises; returns the result or None."""
        try:
            return self._ctx.runtime.registry.submit(
                Command(
                    robot_id=robot_id,
                    kind=kind,
                    params=MappingProxyType(params),
                    origin="operator",
                    client_id=client_id,
                )
            )
        except Exception:  # noqa: BLE001 - a failing submit must not end the connection
            _log.exception("could not submit %s for %s", kind.value, robot_id)
            return None

    def _owner_of(self, robot_id: str, motion_id: str, holder: _ControlClient) -> _Owned | None:
        """The motion, if ``holder`` (this connection) owns it and the registry agrees."""
        owned = self._owned.get(robot_id)
        if owned is None or owned.motion_id != motion_id or owned.holder is not holder:
            return None
        active = self.motions.active(robot_id)
        if active is None or active[0] != motion_id or active[1] != owned.client_id:
            return None
        return owned

    def _motion_heartbeat(
        self, holder: _ControlClient, parsed: models.MotionHeartbeat, rx_ns: int, age_ms: float
    ) -> None:
        """Pass the heartbeat's effective time to the core: at once, no await. A heartbeat for a
        motion this connection does not own is ignored."""
        owned = self._owner_of(parsed.robot_id, parsed.motion_id, holder)
        if owned is None:
            return
        self._submit_motion(
            parsed.robot_id,
            CommandKind.MOTION_HEARTBEAT,
            {"motion_id": parsed.motion_id, "effective_ns": effective_ns(rx_ns, age_ms)},
            owned.client_id,
        )

    def _motion_stop(self, holder: _ControlClient, parsed: models.MotionStop) -> None:
        """``motion_stop`` from the owner: a planned stop (reason ``released``). Anyone else's is
        ignored. The motion's ``ended`` follows from the core's event."""
        # ``parsed.reason`` is the page's release reason, already checked against the fixed list
        # (rulings 99, 103(c)); the core records it as ``release_reason``.
        self._stop_by_owner(holder, parsed.robot_id, parsed.motion_id, parsed.reason)

    def _stop_for_malformed_stop(self, holder: _ControlClient, obj: dict[str, Any]) -> None:
        """A ``motion_stop`` that does not parse (its reason is not in the list, say) is never
        discarded for that (ruling 115(f)): when it names a robot and a motion that this
        connection owns, the motion is stopped as a valid stop does, with no release reason. The
        caller then answers ``bad_message``. A message whose motion cannot be read stops nothing."""
        robot_id = obj.get("robot_id")
        motion_id = obj.get("motion_id")
        if (
            obj.get("type") == "motion_stop"
            and isinstance(robot_id, str)
            and isinstance(motion_id, str)
        ):
            self._stop_by_owner(holder, robot_id, motion_id, None)

    def _stop_by_owner(
        self, holder: _ControlClient, robot_id: str, motion_id: str, release_reason: str | None
    ) -> None:
        owned = self._owner_of(robot_id, motion_id, holder)
        if owned is None:
            return
        owned.stop_sent = True
        self._submit_motion(
            robot_id,
            CommandKind.MOTION_STOP,
            {"motion_id": motion_id, "reason": "released", "release_reason": release_reason},
            owned.client_id,
        )

    def _stop_motions(
        self,
        *,
        reason: str,
        holder: _ControlClient | None = None,
        client_id: str | None = None,
        robot_id: str | None = None,
    ) -> None:
        """Stop, through the core and at once, every motion owned by ``holder`` or ``client_id``
        (on ``robot_id`` if given). Synchronous: nothing is awaited before the stop is submitted."""
        for rid, owned in tuple(self._owned.items()):
            if robot_id is not None and rid != robot_id:
                continue
            if holder is not None and owned.holder is not holder:
                continue
            if client_id is not None and owned.client_id != client_id:
                continue
            owned.stop_sent = True
            self._submit_motion(
                rid,
                CommandKind.MOTION_STOP,
                {"motion_id": owned.motion_id, "reason": reason},
                owned.client_id,
            )

    def _enforce_ownership(self) -> None:
        """A motion whose connection is closing, replaced or no longer holds the lock is stopped
        now, not at the next heartbeat timeout."""
        for robot_id, owned in tuple(self._owned.items()):
            if owned.stop_sent:
                continue
            live = self._live.get(owned.client_id)
            if live is not owned.holder or owned.holder.conn.closing.is_set():
                self._stop_motions(
                    holder=owned.holder, robot_id=robot_id, reason="connection_closed"
                )
            elif not self.holds(robot_id, owned.client_id):
                self._stop_motions(holder=owned.holder, robot_id=robot_id, reason="lock_lost")

    def _holds_here(
        self, conn: WsConn, holder: _ControlClient, robot_id: str, client_id: str
    ) -> bool:
        """The lock check of ``motion_start``: this connection's client holds the robot's lock,
        out of its grace period, and this connection is open and the client's current one."""
        view = self._ctx.locks.view(robot_id)
        return (
            view.holder_client_id == client_id
            and not view.in_grace
            and not conn.closing.is_set()
            and self._live.get(client_id) is holder
        )

    async def _motion_start(
        self,
        conn: WsConn,
        holder: _ControlClient,
        clock: ClockOffset,
        parsed: models.MotionStart,
        rx_ns: int,
        age_ms: float,
    ) -> None:
        """Answer one ``motion_start`` with exactly one ``started`` or ``refused``.

        Order (M5 task file 5.1, ruling 35): malformed, robot, lock, sync, lateness, the
        registry, the plan's token, the core.
        """
        ctx = self._ctx
        runtime = ctx.runtime
        robot_id = parsed.robot_id
        motion_id = parsed.motion_id
        client_id = holder.conn.client_id

        async def refuse(code: str, message: str, details: dict[str, Any] | None = None) -> None:
            await self._send_motion_state(
                conn, robot_id, motion_id, "refused", code=code, message=message, details=details
            )

        if not parsed.robot_id or not parsed.motion_id:
            await refuse("bad_message", "The motion message is malformed.")
            return
        if robot_id not in runtime.registry.robot_ids:
            await refuse("unknown_robot", f"There is no robot called {robot_id}.")
            return
        if runtime.stopping:
            await refuse("shutting_down", "The dashboard server is stopping.")
            return
        spec = parsed.motion
        if (
            isinstance(spec, models.JointJog)
            and spec.joint > runtime.descriptors[robot_id].joint_count
        ):
            await refuse("bad_message", "That robot has no such joint.")
            return
        view = ctx.locks.view(robot_id)
        if not view.available:
            reason = next(
                (
                    item.reason
                    for item in runtime.descriptors[robot_id].capabilities
                    if item.name == "power" and item.reason is not None
                ),
                "phase_locked",
            )
            await refuse(reason, _REFUSAL_TEXT.get(reason, "The control lock is not available."))
            return
        if not self._holds_here(conn, holder, robot_id, client_id):
            await refuse("not_lock_holder", _REFUSAL_TEXT["not_lock_holder"])
            return
        if not clock.synced:
            await refuse("not_synced", "This tab's clock is not synchronised yet.")
            return
        if age_ms > MOTION_START_MAX_AGE_MS:
            await refuse("late", "The request was too old to start a motion.")
            return
        # A motion whose end the core has published is finished before the registry is asked.
        await self._send_notices(self._process_events())
        # Ruling 129(c): the lock again after the last await; nothing is awaited from here to
        # the submit.
        if not self._holds_here(conn, holder, robot_id, client_id):
            await refuse("not_lock_holder", _REFUSAL_TEXT["not_lock_holder"])
            return
        hold = True
        plan_id: str | None = None
        if isinstance(spec, models.RunPlan):
            plan_id = spec.plan_id
            data = runtime.registry.unit(robot_id).plan(plan_id)
            hold = isinstance(data, Mapping) and data.get("run_mode") == "hold"
        code = self.motions.begin(robot_id, motion_id, client_id, hold=hold)
        if code is not None:
            text = (
                "The motion id was used before."
                if code == "bad_message"
                else "The robot already has a motion."
            )
            await refuse(code, text)
            return
        started = False
        try:
            effective = effective_ns(rx_ns, age_ms)
            if plan_id is None:
                assert isinstance(spec, models.JointJog)
                result = self._submit_motion(
                    robot_id,
                    CommandKind.JOG_START,
                    {
                        "motion_id": motion_id,
                        "joint": spec.joint,
                        "direction": spec.direction,
                        "effective_ns": effective,
                        "late": False,
                    },
                    client_id,
                )
            else:
                void = ctx.tokens.redeem(
                    plan_id,
                    plan_binding(ctx, robot_id, client_id, plan_id),
                    arm_tolerance_deg=PLAN_ARM_TOLERANCE_DEG,
                    now_ns=time.perf_counter_ns(),
                    frames_tol=FRAME_TOL,  # as frames_match compares (ruling 129(f))
                )
                if void is not None:
                    await refuse(
                        "plan_void",
                        motion_refusal_text("plan_void", {"reason": void}),
                        {"reason": void},
                    )
                    return
                result = self._submit_motion(
                    robot_id,
                    CommandKind.RUN_PLAN,
                    {
                        "motion_id": motion_id,
                        "plan_id": plan_id,
                        "effective_ns": effective,
                        "late": False,
                        "plan_ok": True,
                    },
                    client_id,
                )
            if result is None:
                await refuse("internal", "The server met an unexpected error.")
                return
            if not result.accepted:
                code = result.code if result.code in _ERROR_CODES else "internal"
                details = dict(result.data or {})
                void_details = (
                    {"reason": str(details.get("reason", "unknown"))}
                    if code == "plan_void"
                    else None
                )
                await refuse(code, motion_refusal_text(code, details), void_details)
                return
            self._owned[robot_id] = _Owned(motion_id, client_id, holder, time.perf_counter_ns())
            started = True
            await self._send_motion_state(
                conn, robot_id, motion_id, "started", message="The motion started."
            )
        finally:
            if not started:
                self.motions.finish(robot_id, motion_id)

    # ------------------------------------------------------------------ motion watcher

    async def _watch(self) -> None:
        while True:
            await asyncio.sleep(_WATCH_S)
            try:
                self._enforce_ownership()
                notices = self._process_events()
                notices += self._reconcile()
                await self._send_notices(notices)
            except Exception:  # noqa: BLE001 - the watcher must keep running whatever fails
                _log.exception("motion watcher failed")

    def _process_events(self) -> list[_Notice]:
        """Read the core's new events: a ready plan gets its token; an ended motion is finished
        in the registry. Returns the ``motion_state`` messages to send. Synchronous."""
        bus = self._ctx.runtime.registry.events
        notices: list[_Notice] = []
        while True:
            events, _ = bus.since(self._event_cursor, limit=500)
            if not events:
                return notices
            self._event_cursor = events[-1].seq
            for event in events:
                if event.kind == "plan":
                    plan = event.data.get("plan")
                    if isinstance(plan, Mapping):
                        issue_plan_token(self._ctx, plan)
                elif event.kind == "motion" and event.data.get("what") == "ended":
                    robot_id = event.robot_id
                    owned = None if robot_id is None else self._owned.get(robot_id)
                    if (
                        robot_id is not None
                        and owned is not None
                        and owned.motion_id == event.data.get("motion_id")
                    ):
                        reason = (
                            "fault" if event.data.get("fault") else event.data.get("end_reason")
                        )
                        notices.append(self._end(robot_id, owned, reason))  # ruling 125(e)

    def _end(self, robot_id: str, owned: _Owned, reason: Any) -> _Notice:
        end_reason = reason if reason in _END_REASONS else "fault"
        del self._owned[robot_id]
        self.motions.finish(robot_id, owned.motion_id)
        return (
            owned.holder,
            robot_id,
            owned.motion_id,
            "ended",
            end_reason,
            f"The motion ended ({end_reason}).",
        )

    def _reconcile(self) -> list[_Notice]:
        """Compare the owned motions with the core's snapshot: announce ``stopping`` once, and
        finish a motion the core no longer shows whose end event never came (a bug elsewhere;
        the registry must not hold a finished motion)."""
        notices: list[_Notice] = []
        now_ns = time.perf_counter_ns()
        registry = self._ctx.runtime.registry
        for robot_id, owned in tuple(self._owned.items()):
            motion = registry.snapshot(robot_id).control.motion
            if motion is None or motion.motion_id != owned.motion_id:
                if owned.orphan_since_ns is None:
                    owned.orphan_since_ns = now_ns
                elif (now_ns - owned.orphan_since_ns) / 1e9 > _ORPHAN_S:
                    _log.error("motion %s ended without an event; finishing it", owned.motion_id)
                    notices.append(self._end(robot_id, owned, "fault"))
                continue
            owned.orphan_since_ns = None
            if motion.status == "stopping" and not owned.stopping_sent:
                owned.stopping_sent = True
                notices.append(
                    (
                        owned.holder,
                        robot_id,
                        owned.motion_id,
                        "stopping",
                        None,
                        "The motion is stopping.",
                    )
                )
        return notices

    async def _send_notices(self, notices: list[_Notice]) -> None:
        for holder, robot_id, motion_id, status, end_reason, message in notices:
            if holder.conn.closing.is_set():
                continue
            await self._send_motion_state(
                holder.conn,
                robot_id,
                motion_id,
                status,
                end_reason=end_reason,
                message=message,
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
