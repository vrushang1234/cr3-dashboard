"""Phase 1 routes about the server and the robots' state (``api.md`` 4)."""

import math
import time
from typing import TYPE_CHECKING, Any, Final

from fastapi import Request
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError
from starlette.responses import Response

from backend import __version__
from backend.api import models
from backend.api.middleware import ApiError, BodyTooLarge, invalid_request
from backend.api.routes_views import SPEED_FRACTION_AT_START, SPEED_FRACTION_MIN
from backend.core.drivers import Command
from backend.core.errors import UnknownRobot
from backend.core.registry import DeviceRegistry
from backend.core.state_machine import CommandKind
from backend.session.clients import valid_client_id

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = [
    "CLIENT_HEADER",
    "CONTROL_SETTINGS",
    "STALE_AFTER_MS",
    "NoBody",
    "client_header",
    "context_of",
    "control_settings",
    "empty_body",
    "json_response",
    "parse_body",
    "phase_locked_error",
    "read_body",
    "read_no_body",
    "refusal_error",
    "require_robot",
]

CLIENT_HEADER: Final = "x-cr3-client"

STALE_AFTER_MS: Final = 300
CONTROL_SETTINGS: Final = models.ControlSettings(
    ping_interval_ms=1000,
    selftest_ping_interval_ms=100,
    heartbeat_interval_ms=100,
    heartbeat_timeout_ms=300,
    lock_grace_s=5.0,
)
"""The defaults; ``control_settings`` puts in the robots' own heartbeat timeout."""


def control_settings(registry: DeviceRegistry) -> models.ControlSettings:
    """The control settings with each robot's ``ControlView.heartbeat_timeout_ms`` (ruling 69 F9).

    The settings are one for the whole server, so with several robots the shortest timeout is
    sent, rounded down: a page that beats often enough for it beats often enough for every robot.
    """
    timeouts = [
        registry.snapshot(robot_id).control.heartbeat_timeout_ms for robot_id in registry.robot_ids
    ]
    usable = [value for value in timeouts if math.isfinite(value) and value > 0]
    if not usable:
        return CONTROL_SETTINGS
    return CONTROL_SETTINGS.model_copy(
        update={"heartbeat_timeout_ms": max(1, math.floor(min(usable)))}
    )


_REFUSAL_TEXT: Final = {
    "phase_locked": "This function is locked until the earlier phase has passed on this robot.",
    "state_refused": "The robot's present state does not allow this.",
    "dashboard_down": "The dashboard connection to the robot is down.",
    "busy": "The robot is busy with another request.",
    "not_implemented": "This function arrives with a later phase.",
    "shutting_down": "The dashboard server is stopping.",
}


def context_of(request: Request) -> WebContext:
    """The web layer's shared objects."""
    context: WebContext = request.app.state.web
    return context


def json_response(model: BaseModel | list[Any], status: int = 200) -> Response:
    """A JSON response holding a model, or a list of models."""
    if isinstance(model, list):
        text = "[" + ",".join(item.model_dump_json() for item in model) + "]"
    else:
        text = model.model_dump_json()
    return Response(content=text, status_code=status, media_type="application/json")


def empty_body(status: int = 204) -> Response:
    """A response without a body."""
    return Response(status_code=status)


def require_robot(request: Request) -> str:
    """Check 4 of ``session.md`` 1: the robot named in the path exists."""
    robot_id = str(request.path_params["id"])
    try:
        context_of(request).runtime.registry.unit(robot_id)
    except UnknownRobot:
        raise ApiError(
            "unknown_robot", f"There is no robot called {robot_id}.", robot_id=robot_id
        ) from None
    return robot_id


def client_header(request: Request, *, robot_id: str | None) -> str | None:
    """The ``X-CR3-Client`` header, or None when it is not sent. A value outside the form of
    ``session.md`` 4 (1 to 64 letters, digits, ``-`` and ``_``) is ``422 invalid_request``
    (BOARD.md ruling 187(h)). ``POST /stop`` does not use this: it is never refused."""
    value = request.headers.get(CLIENT_HEADER)
    if value is None or valid_client_id(value):
        return value
    raise invalid_request(
        [
            {
                "loc": ("header", "X-CR3-Client"),
                "msg": "must be 1 to 64 characters out of letters, digits, - and _",
            }
        ],
        robot_id=robot_id,
    )


async def read_body(request: Request, *, robot_id: str | None) -> bytes:
    """The raw request body, at most ``MAX_BODY_BYTES`` (the middleware bounds the read; a longer
    body is ``422`` ``too_large`` without being parsed, ``api.md`` 1)."""
    try:
        return await request.body()
    except BodyTooLarge:
        raise BodyTooLarge(robot_id=robot_id) from None


async def parse_body[T: BaseModel](request: Request, model: type[T], *, robot_id: str | None) -> T:
    """Validate the JSON body. An empty body counts as ``{}`` (for models that allow it)."""
    raw = await read_body(request, robot_id=robot_id)
    try:
        return model.model_validate_json(raw if raw.strip() else b"{}")
    except ValidationError as exc:
        errors = list(exc.errors(include_url=False, include_context=False, include_input=False))
        raise invalid_request(errors, robot_id=robot_id) from None


class NoBody(BaseModel):
    """The body of a route that takes none: none, or ``{}``; anything else is ``422``."""

    model_config = ConfigDict(extra="forbid", strict=True)


async def read_no_body(request: Request, *, robot_id: str | None) -> None:
    """The one check of every route that takes no body (``api.md`` 1, BOARD.md ruling 187(c)):
    no body or ``{}``, else ``422 invalid_request``. It awaits the body, so a route that holds the
    control lock checks the lock again after it (ruling 129(c)). ``POST /stop`` never calls it."""
    await parse_body(request, NoBody, robot_id=robot_id)


def phase_locked_error(request: Request, robot_id: str, capability: str, phase: int) -> ApiError:
    """The ``phase_locked`` error for a capability of this robot."""
    descriptor = context_of(request).runtime.descriptors[robot_id]
    return ApiError(
        "phase_locked",
        _REFUSAL_TEXT["phase_locked"],
        robot_id=robot_id,
        details={
            "capability": capability,
            "passed": descriptor.phase.passed,
            "needs_passed": phase - 1,
        },
    )


def refusal_error(code: str | None, *, robot_id: str, state: str, command: str) -> ApiError:
    """An ``ApiError`` for a command the core refused."""
    text = code or "internal"
    details: dict[str, JsonValue] = {"state": state, "command": command}
    return ApiError(
        text,
        _REFUSAL_TEXT.get(text, "The command was refused."),
        robot_id=robot_id,
        details=details,
    )


async def health(request: Request) -> Response:
    """``GET /health``."""
    runtime = context_of(request).runtime
    return json_response(
        models.Health(
            status="stopping" if runtime.stopping else "ok",
            name="cr3-dashboard",
            server_version=__version__,
            instance_id=runtime.instance_id,
            sim=runtime.sim,
        )
    )


async def bootstrap(request: Request) -> Response:
    """``GET /bootstrap``."""
    runtime = context_of(request).runtime
    server = runtime.config.server
    return json_response(
        models.Bootstrap(
            server_version=__version__,
            instance_id=runtime.instance_id,
            started_utc=runtime.started_utc,
            ui_build_id=runtime.ui_build_id,
            api_schema_sha256=runtime.schema_sha256,
            sim=runtime.sim,
            telemetry=models.TelemetrySettings(
                state_hz=server.telemetry_hz,
                plot_batch_ms=server.plot_batch_ms,
                stale_after_ms=STALE_AFTER_MS,
            ),
            control=control_settings(runtime.registry),
            speed_fraction_min=SPEED_FRACTION_MIN,
            speed_fraction_at_start=SPEED_FRACTION_AT_START,
            robots=[runtime.descriptors[robot_id] for robot_id in runtime.registry.robot_ids],
        )
    )


async def list_robots(request: Request) -> Response:
    """``GET /robots``."""
    runtime = context_of(request).runtime
    return json_response([runtime.descriptors[robot_id] for robot_id in runtime.registry.robot_ids])


async def get_robot(request: Request) -> Response:
    """``GET /robots/{id}``."""
    robot_id = require_robot(request)
    return json_response(context_of(request).runtime.descriptors[robot_id])


async def get_state(request: Request) -> Response:
    """``GET /robots/{id}/state``."""
    robot_id = require_robot(request)
    context = context_of(request)
    runtime = context.runtime
    state = runtime.state_builder.state(
        runtime.registry.snapshot(robot_id),
        time.perf_counter_ns(),
        extra_plot_drops=context.telemetry.plot_drops(robot_id),
    )
    return json_response(state)


async def refresh_alarms(request: Request) -> Response:
    """``POST /robots/{id}/alarms/refresh``."""
    robot_id = require_robot(request)
    client_id = client_header(request, robot_id=robot_id)
    await read_no_body(request, robot_id=robot_id)
    runtime = context_of(request).runtime
    result = runtime.registry.submit(
        Command(
            robot_id=robot_id,
            kind=CommandKind.REFRESH_ALARMS,
            params={},
            origin="operator",
            client_id=client_id,
        )
    )
    if not result.accepted:
        if result.code == "phase_locked":
            raise phase_locked_error(request, robot_id, "monitor", 1)
        raise refusal_error(
            result.code, robot_id=robot_id, state=result.state.value, command="refresh_alarms"
        )
    return json_response(models.Accepted(accepted=True), 202)


async def get_config(request: Request) -> Response:
    """``GET /config``."""
    runtime = context_of(request).runtime
    return json_response(
        models.ConfigView(
            path=runtime.config_path_text,
            config=runtime.config_json,
            restart_pending=runtime.restart_pending,
        )
    )
