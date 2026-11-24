"""The ASGI application (``api.md``): routes, WebSockets, the checks and the user interface.

``create_app`` needs no lifespan: under ``httpx.ASGITransport`` the REST routes work as they are,
and the WebSocket machinery starts itself on the first connection.
"""

import asyncio
import contextlib
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Final

from fastapi import FastAPI, Request
from starlette.responses import Response

from backend.api import (
    routes_control,
    routes_end_effector,
    routes_motion,
    routes_ops,
    routes_points,
    routes_server,
)
from backend.api.middleware import ApiError, GuardMiddleware, install_exception_handlers
from backend.api.routes_later import not_implemented_handler
from backend.api.runtime import ServerRuntime
from backend.api.schema import API_PREFIX, ROUTES
from backend.api.static import serve_ui
from backend.api.ws_control import ControlHub, SelfTestProbes, control_endpoint
from backend.api.ws_telemetry import TelemetryHub, WsConn, telemetry_endpoint
from backend.core.points import PointsFileUnavailable, PointStore, points_path
from backend.session.clients import Channel, ClientRegistry
from backend.session.control_lock import ControlLocks
from backend.session.tokens import TokenStore

__all__ = ["SHUTDOWN_CLOSE_WAIT_S", "WebContext", "create_app"]

Handler = Callable[[Request], Awaitable[Response]]

_log = logging.getLogger("cr3.api.app")

SHUTDOWN_CLOSE_WAIT_S: Final = 1.0
"""At shutdown, the longest wait for the WebSockets' ``bye`` and 1001 before the web server is
asked to stop anyway (a peer that does not read cannot hold the server up)."""

_IMPLEMENTED: Final[dict[tuple[str, str], Handler]] = {
    ("GET", "/health"): routes_server.health,
    ("GET", "/bootstrap"): routes_server.bootstrap,
    ("GET", "/robots"): routes_server.list_robots,
    ("GET", "/robots/{id}"): routes_server.get_robot,
    ("GET", "/robots/{id}/state"): routes_server.get_state,
    ("POST", "/robots/{id}/alarms/refresh"): routes_server.refresh_alarms,
    ("GET", "/robots/{id}/recordings"): routes_ops.list_recordings,
    ("POST", "/robots/{id}/recordings"): routes_ops.start_recording,
    ("POST", "/robots/{id}/recordings/stop"): routes_ops.stop_recording,
    ("DELETE", "/robots/{id}/recordings/{name}"): routes_ops.delete_recording,
    ("GET", "/diagnostics"): routes_ops.list_diagnostics,
    ("POST", "/diagnostics"): routes_ops.create_diagnostics,
    ("GET", "/selftest"): routes_ops.get_selftest,
    ("POST", "/selftest"): routes_ops.start_selftest,
    ("GET", "/config"): routes_server.get_config,
    ("POST", "/stop"): routes_control.stop,
    ("POST", "/robots/{id}/clear-stop"): routes_control.clear_stop,
    ("POST", "/robots/{id}/confirmations"): routes_control.confirmations,
    ("POST", "/robots/{id}/power-on"): routes_control.power_on,
    ("POST", "/robots/{id}/enable"): routes_control.enable,
    ("POST", "/robots/{id}/disable"): routes_control.disable,
    ("POST", "/robots/{id}/clear-errors"): routes_control.clear_errors,
    ("PUT", "/robots/{id}/speed"): routes_control.set_speed,
    ("POST", "/robots/{id}/external-control/acknowledge"): routes_control.acknowledge_external,
    ("PUT", "/robots/{id}/config/payload"): routes_control.put_payload,
    ("POST", "/robots/{id}/plans"): routes_motion.create_plan,
    ("GET", "/robots/{id}/plans/{plan_id}"): routes_motion.get_plan,
    ("DELETE", "/robots/{id}/plans/{plan_id}"): routes_motion.delete_plan,
    ("PUT", "/robots/{id}/config/joint-limits"): routes_motion.put_joint_limits,
    ("GET", "/robots/{id}/points"): routes_points.list_points,
    ("POST", "/robots/{id}/points"): routes_points.create_point,
    ("PATCH", "/robots/{id}/points/{point_id}"): routes_points.update_point,
    ("DELETE", "/robots/{id}/points/{point_id}"): routes_points.delete_point,
    ("POST", "/robots/{id}/drag/start"): routes_control.drag_start,
    ("POST", "/robots/{id}/drag/stop"): routes_control.drag_stop,
    ("POST", "/robots/{id}/end-effector/connect"): routes_end_effector.connect,
    ("POST", "/robots/{id}/end-effector/home"): routes_end_effector.home,
    ("POST", "/robots/{id}/end-effector/move"): routes_end_effector.move,
    ("PUT", "/robots/{id}/end-effector/force"): routes_end_effector.force,
    ("POST", "/sim/{id}/control"): routes_ops.sim_control,
}


def _power_reason(runtime: ServerRuntime, robot_id: str) -> str | None:
    """None when the robot's ``power`` capability is available, else why it is not."""
    for item in runtime.descriptors[robot_id].capabilities:
        if item.name == "power":
            return None if item.available else (item.reason or "phase_locked")
    return "phase_locked"


class WebContext:
    """The web layer's shared objects, kept on ``app.state.web``."""

    def __init__(self, runtime: ServerRuntime) -> None:
        self.runtime = runtime
        self.clients = ClientRegistry()
        # The control lock exists for a robot whose `power` capability is available
        # (`session.md` 5); any other robot refuses every request with the capability's reason.
        self.locks = ControlLocks(
            {robot_id: _power_reason(runtime, robot_id) for robot_id in runtime.registry.robot_ids}
        )
        self.tokens = TokenStore()
        # plan id -> (robot id, client id) of the plans asked for through the API; bounded.
        self.plan_owners: OrderedDict[str, tuple[str, str]] = OrderedDict()
        # plan id -> the point (and its frames) a go-to plan was made for; bounded.
        self.plan_points: OrderedDict[str, routes_motion.PlanPoint] = OrderedDict()
        # One points store per points file: real robots share one, simulated robots another.
        events = runtime.registry.events
        data_dir = runtime.options.data_dir
        # A file that cannot be used (from a newer version, say) leaves its store out: the server
        # still starts, and every points route of the robots using that file answers
        # `storage_error`; the file is never renamed, rewritten or read further (ruling 129(e)).
        self._point_stores: dict[bool, PointStore] = {}
        self._points_unavailable: dict[bool, PointsFileUnavailable] = {}
        for robot in runtime.config.robots:
            simulated = robot.id in runtime.simulated_ids
            if simulated in self._point_stores or simulated in self._points_unavailable:
                continue
            path = points_path(data_dir, simulated=simulated)
            try:
                self._point_stores[simulated] = PointStore(path, events=events)
            except PointsFileUnavailable as exc:
                self._points_unavailable[simulated] = exc
                message = (
                    f"The points file {exc.path} cannot be used: {exc.reason} Saved points "
                    "and go-to are unavailable; the file is left as it is."
                )
                events.publish(
                    kind="notice",
                    level="error",
                    message=message,
                    data={"code": "points_file_unavailable"},
                )
                # Every robot that uses this file: `points` and `goto` unavailable with reason
                # `points_file_unavailable` in its descriptor.
                runtime.mark_points_file_unavailable(
                    frozenset(
                        r.id
                        for r in runtime.config.robots
                        if (r.id in runtime.simulated_ids) == simulated
                    ),
                    message,
                )
        self.config_lock = asyncio.Lock()
        # The state builder shows the lock and the operation's start as server time.
        runtime.state_builder.attach_locks(self.locks)
        self.connections: set[WsConn] = set()
        self.loop: asyncio.AbstractEventLoop | None = None  # the web server's, once it runs
        self.probes = SelfTestProbes()
        self.telemetry = TelemetryHub(self)
        self.control = ControlHub(self)
        self.selftest = routes_ops.SelfTestDriver(self)

    def point_store(self, robot_id: str) -> PointStore:
        """The store of the points file this robot uses. Raises ``ApiError`` ``storage_error``
        naming the file when that file could not be used at start (ruling 129(e))."""
        simulated = robot_id in self.runtime.simulated_ids
        unavailable = self._points_unavailable.get(simulated)
        if unavailable is not None:
            raise ApiError(
                "storage_error",
                f"{unavailable.reason} Saved points and go-to are unavailable.",
                robot_id=robot_id,
                details={"path": str(unavailable.path)},
            )
        return self._point_stores[simulated]

    def robot_host(self, robot_id: str) -> str:
        """The address the robot is configured at (a point belongs to an id at a host)."""
        for robot in self.runtime.config.robots:
            if robot.id == robot_id:
                return str(robot.address.host)
        raise KeyError(robot_id)

    def client_event(self, what: str, client_id: str, channel: Channel) -> None:
        """Publish the ``client`` event of a connection that came or went."""
        self.runtime.registry.events.publish(
            kind="client",
            message=f"Browser tab {ClientRegistry.label(client_id)} {what} ({channel}).",
            data={
                "what": what,
                "client_id": None,  # a client id is never sent to another client
                "client_label": ClientRegistry.label(client_id),
                "channel": channel,
            },
        )

    def close_sockets_then(self, after: Callable[[], None]) -> None:
        """Shutdown step 1 (``session.md`` 10.1, BOARD.md ruling 187(f)), from any thread: on the
        event loop, close every WebSocket with ``bye`` and 1001, then call ``after`` (which asks
        the web server to stop), so that no socket is closed by the web server itself first.

        Returns at once: the shutdown thread goes on to step 2 without waiting for the sockets.
        ``after`` is called once the goodbyes are sent, or after ``SHUTDOWN_CLOSE_WAIT_S``, or at
        once when there is no running event loop to close them on."""
        loop = self.loop
        if loop is None or loop.is_closed() or not loop.is_running():
            after()
            return
        try:
            asyncio.run_coroutine_threadsafe(self._close_sockets_then(after), loop)
        except RuntimeError:  # the loop closed in between
            after()

    async def _close_sockets_then(self, after: Callable[[], None]) -> None:
        try:
            conns = tuple(self.connections)
            for conn in conns:
                conn.request_close(1001, "shutdown", "The dashboard server is stopping.")
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(SHUTDOWN_CLOSE_WAIT_S):
                    await asyncio.gather(*(conn.finished.wait() for conn in conns))
        except Exception:  # noqa: BLE001 - the web server must be asked to stop whatever fails
            _log.exception("the WebSockets could not be closed for the shutdown")
        finally:
            after()

    async def shutdown(self) -> None:
        """Stop the background tasks."""
        await self.selftest.stop()
        await self.control.stop()
        await self.telemetry.stop()


async def _unknown_api_route(_request: Request) -> Response:
    raise ApiError("not_found", "There is no such route.")


def create_app(runtime: ServerRuntime) -> FastAPI:
    """Build the application for ``runtime``."""
    context = WebContext(runtime)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        context.loop = asyncio.get_running_loop()
        runtime.announce_started()
        context.telemetry.ensure_started()
        try:
            yield
        finally:
            await context.shutdown()

    # No schema document is served (`/openapi.json`, `/docs`, `/redoc` are `404 not_found`); the
    # export tool of `api.md` 10 builds it (BOARD.md ruling 187(g)).
    app = FastAPI(
        title="CR3 Dashboard API",
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.web = context
    install_exception_handlers(app)

    for route in ROUTES:
        if route.sim_only and not runtime.sim_route:
            continue
        handler = _IMPLEMENTED.get((route.method, route.path)) or not_implemented_handler(route)
        app.add_api_route(
            API_PREFIX + route.path,
            handler,
            methods=[route.method],
            include_in_schema=False,
            response_model=None,
        )
    app.add_api_route(
        "/api/{rest:path}",
        _unknown_api_route,
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"],
        include_in_schema=False,
        response_model=None,
    )
    app.add_api_websocket_route("/ws/telemetry", telemetry_endpoint)
    app.add_api_websocket_route("/ws/control", control_endpoint)
    for path in ("/", "/{path:path}"):
        app.add_api_route(
            path, serve_ui, methods=["GET", "HEAD"], include_in_schema=False, response_model=None
        )
    app.add_middleware(GuardMiddleware, runtime=runtime)
    return app
