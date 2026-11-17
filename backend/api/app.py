"""The ASGI application (``api.md``): routes, WebSockets, the checks and the user interface.

``create_app`` needs no lifespan: under ``httpx.ASGITransport`` the REST routes work as they are,
and the WebSocket machinery starts itself on the first connection.
"""

import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any, Final

from fastapi import FastAPI, Request
from starlette.responses import Response

from backend.api import routes_ops, routes_server
from backend.api.middleware import ApiError, GuardMiddleware, install_exception_handlers
from backend.api.routes_later import not_implemented_handler
from backend.api.runtime import ServerRuntime
from backend.api.schema import API_PREFIX, ROUTES, build_openapi
from backend.api.static import serve_ui
from backend.api.ws_control import ControlHub, SelfTestProbes, control_endpoint
from backend.api.ws_telemetry import TelemetryHub, WsConn, telemetry_endpoint
from backend.session.clients import Channel, ClientRegistry

__all__ = ["WebContext", "create_app"]

Handler = Callable[[Request], Awaitable[Response]]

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
    ("POST", "/sim/{id}/control"): routes_ops.sim_control,
}


class WebContext:
    """The web layer's shared objects, kept on ``app.state.web``."""

    def __init__(self, runtime: ServerRuntime) -> None:
        self.runtime = runtime
        self.clients = ClientRegistry()
        self.connections: set[WsConn] = set()
        self.probes = SelfTestProbes()
        self.telemetry = TelemetryHub(self)
        self.control = ControlHub(self)
        self.selftest = routes_ops.SelfTestDriver(self)

    def client_event(self, what: str, client_id: str, channel: Channel) -> None:
        """Publish the ``client`` event of a connection that came or went."""
        self.runtime.registry.events.publish(
            kind="client",
            message=f"Browser tab {ClientRegistry.label(client_id)} {what} ({channel}).",
            data={
                "what": what,
                "client_id": client_id,
                "client_label": ClientRegistry.label(client_id),
                "channel": channel,
            },
        )

    async def shutdown(self) -> None:
        """Stop the background tasks."""
        await self.selftest.stop()
        await self.telemetry.stop()


async def _unknown_api_route(_request: Request) -> Response:
    raise ApiError("not_found", "There is no such route.")


def create_app(runtime: ServerRuntime) -> FastAPI:
    """Build the application for ``runtime``."""
    context = WebContext(runtime)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        runtime.announce_started()
        context.telemetry.ensure_started()
        try:
            yield
        finally:
            await context.shutdown()

    app = FastAPI(
        title="CR3 Dashboard API",
        openapi_url="/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    document: dict[str, Any] = build_openapi()
    app.openapi = lambda: document  # type: ignore[method-assign]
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
