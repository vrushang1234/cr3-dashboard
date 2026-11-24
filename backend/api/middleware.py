"""The checks every request passes before a route runs (``session.md`` 1 and 2).

One pure ASGI middleware applies, in order: Host / Origin / Sec-Fetch-Site (check 1), the
per-start token (2), the UI build id (3) and the shutdown refusal. It also adds the security
headers to every response and turns every failure into an ``ErrorResponse``. No route can opt out
of it, and both WebSocket endpoints pass through it before ``accept``.

It also bounds every request body to ``MAX_BODY_BYTES`` (``api.md`` 1, BOARD.md ruling 187(d)):
the body a route reads comes through a counting ``receive``, and the read that would pass the
bound fails with ``422 invalid_request`` (``body``, ``too_large``) before anything is parsed. The
bound therefore applies where the route reads its body, after the route's own checks. Only
requests to ``/api/`` get the counting ``receive``; a static file's request is given the server's
own, so a body no route reads is never judged (ruling 191(a)). ``POST /stop`` is given the
server's ``receive`` unwrapped too: nothing about its body can refuse or delay it, and it never
reads it. A client that drops its connection while its body is read ends the request quietly,
with one line at INFO (ruling 191(d)).
"""

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from pydantic import JsonValue
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from backend.api.models import ERROR_STATUS
from backend.session.origin import check_origin, needs_token, security_headers, token_matches

if TYPE_CHECKING:
    from backend.api.runtime import ServerRuntime

__all__ = [
    "INDEX_PATHS",
    "MAX_BODY_BYTES",
    "WS_MAX_FRAME_BYTES",
    "ApiError",
    "BodyTooLarge",
    "GuardMiddleware",
    "error_body",
    "error_response",
    "install_exception_handlers",
]

_log = logging.getLogger("cr3.api")

INDEX_PATHS: Final = frozenset({"/", "/index.html"})
_API_PREFIX: Final = "/api/"
_MUTATING: Final = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_STOP_PATH: Final = "/api/v1/stop"
_ONCE_ONLY: Final = ("host", "origin", "sec-fetch-site")
MAX_BODY_BYTES: Final = 65_536
"""The longest request body, and the longest client WebSocket frame (``api.md`` 1)."""
WS_MAX_FRAME_BYTES: Final = 131_072
"""The longest WebSocket frame the web server takes at all (uvicorn's ``ws_max_size``); a longer
one is closed 1009 before the application sees it, one between ``MAX_BODY_BYTES`` and this is
closed 4400 by the application (``api.md`` 1, BOARD.md ruling 191(c))."""

_MESSAGES: Final[Mapping[str, str]] = {
    "bad_host": "The Host header is not the address of this server.",
    "bad_origin": "Requests from other web pages are not allowed.",
    "token_missing": "The session token is missing. Reload the page.",
    "token_invalid": "The dashboard server was restarted. Reload this page.",
    "build_mismatch": "This page is from an older version of the dashboard. Reload it.",
    "shutting_down": "The dashboard server is stopping.",
    "not_found": "There is no such route.",
    "internal": "The server met an unexpected error. See the log.",
}


class ApiError(Exception):
    """An error with an API code (``api.md`` 2); a handler turns it into an ``ErrorResponse``."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        robot_id: str | None = None,
        details: Mapping[str, JsonValue] | None = None,
    ) -> None:
        text = message if message is not None else _MESSAGES.get(code, code)
        super().__init__(text)
        self.code = code
        self.message = text
        self.robot_id = robot_id
        self.details: dict[str, JsonValue] = dict(details) if details else {}


def error_body(error: ApiError) -> dict[str, Any]:
    """The JSON object of an ``ErrorResponse`` for ``error``."""
    return {
        "error": {
            "code": error.code,
            "message": error.message.encode("ascii", "replace").decode("ascii"),
            "robot_id": error.robot_id,
            "details": error.details,
        }
    }


def error_response(error: ApiError) -> JSONResponse:
    """The HTTP response for ``error``."""
    return JSONResponse(error_body(error), status_code=ERROR_STATUS.get(error.code, 500))


class BodyTooLarge(ApiError):
    """``422 invalid_request`` for a body longer than ``MAX_BODY_BYTES`` (``api.md`` 1)."""

    def __init__(self, *, robot_id: str | None = None) -> None:
        super().__init__(
            "invalid_request",
            "The request body is longer than 64 KiB.",
            robot_id=robot_id,
            details={"fields": [{"path": "body", "problem": "too_large"}]},
        )


class _BoundedReceive:
    """The ``receive`` of an HTTP request whose body may hold at most ``MAX_BODY_BYTES``.

    A declared ``Content-Length`` over the bound fails the first read, before a byte of the body
    is taken; otherwise the bytes are counted as they arrive and the read that passes the bound
    fails. The failure is an ``ApiError``, which the application's handler answers as ``422``.
    """

    def __init__(self, receive: Receive, declared_length: str | None) -> None:
        self._receive = receive
        self._declared = declared_length
        self._seen = 0

    async def __call__(self) -> Message:
        declared = self._declared
        if declared is not None:
            self._declared = None
            text = declared.strip()
            if text.isascii() and text.isdigit() and int(text) > MAX_BODY_BYTES:
                raise BodyTooLarge()
        message = await self._receive()
        if message["type"] == "http.request":
            self._seen += len(message.get("body", b""))
            if self._seen > MAX_BODY_BYTES:
                raise BodyTooLarge()
        return message


def _lower_headers(scope: Scope) -> tuple[dict[str, str], str | None]:
    """The request headers by lower-case name, and the first of Host, Origin and Sec-Fetch-Site
    that appears twice (such a request is refused)."""
    result: dict[str, str] = {}
    repeated: str | None = None
    for raw_name, raw_value in scope.get("headers", ()):
        name = raw_name.decode("latin-1").lower()
        if name in result and name in _ONCE_ONLY and repeated is None:
            repeated = name
        result[name] = raw_value.decode("latin-1")
    return result, repeated


class GuardMiddleware:
    """Checks 1 to 3 of ``session.md`` 1, the shutdown refusal and the response headers."""

    def __init__(self, app: ASGIApp, runtime: ServerRuntime) -> None:
        self._app = app
        self._runtime = runtime
        self._port = runtime.options.port

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        kind = scope["type"]
        if kind == "http":
            await self._http(scope, receive, send)
        elif kind == "websocket":
            await self._websocket(scope, receive, send)
        else:
            await self._app(scope, receive, send)

    # ------------------------------------------------------------------ checks

    def _origin_error(
        self, method: str, headers: dict[str, str], repeated: str | None
    ) -> ApiError | None:
        if repeated is not None:
            return ApiError("bad_host" if repeated == "host" else "bad_origin")
        verdict = check_origin(method=method, headers=headers, port=self._port)
        if not verdict.allowed:
            return ApiError(verdict.code or "bad_origin")
        return None

    def _http_error(
        self, method: str, path: str, headers: dict[str, str], repeated: str | None
    ) -> ApiError | None:
        error = self._origin_error(method, headers, repeated)
        if error is not None:
            return error
        if not path.startswith(_API_PREFIX):
            return None
        if needs_token(method=method, path=path):
            offered = headers.get("x-cr3-token")
            if offered is None:
                return ApiError("token_missing")
            if not token_matches(self._runtime.token, offered):
                return ApiError("token_invalid")
            build = headers.get("x-cr3-build")
            expected = self._runtime.ui_build_id
            if build is not None and build != expected:
                return ApiError(
                    "build_mismatch",
                    details={"server_ui_build_id": expected, "client_build_id": build},
                )
            if (
                method.upper() in _MUTATING
                and self._runtime.stopping
                and not (method.upper() == "POST" and path == _STOP_PATH)
            ):
                return ApiError("shutting_down")
        return None

    # ------------------------------------------------------------------ HTTP

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        method = scope["method"]
        path = scope["path"]
        extra = security_headers(
            port=self._port,
            is_index=path in INDEX_PATHS,
            is_hashed_asset=path.startswith("/assets/"),
        )
        started = False

        async def send_guarded(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name in [n for n in headers if n.lower().startswith("access-control-")]:
                    del headers[name]
                for name, value in extra.items():
                    headers[name] = value
            await send(message)

        headers, repeated = _lower_headers(scope)
        error = self._http_error(method, path, headers, repeated)
        try:
            if error is not None:
                await error_response(error)(scope, receive, send_guarded)
            elif (method.upper() == "POST" and path == _STOP_PATH) or not path.startswith(
                _API_PREFIX
            ):
                # Stop: the server's own receive, unbounded and never read (ruling 187(d)). A
                # static file: its body is read by no route, so not judged (ruling 191(a)).
                await self._app(scope, receive, send_guarded)
            else:
                bounded = _BoundedReceive(receive, headers.get("content-length"))
                await self._app(scope, bounded, send_guarded)
        except ClientDisconnect:
            # The client went away while its body was read: nothing to answer (ruling 191(d)).
            _log.info("client disconnected while its request body was read: %s %s", method, path)
        except Exception:
            _log.exception("unexpected error while serving %s %s", method, path)
            if started:
                raise
            await error_response(ApiError("internal"))(scope, receive, send_guarded)

    # ------------------------------------------------------------------ WebSocket

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers, repeated = _lower_headers(scope)
        error = self._origin_error("GET", headers, repeated)
        if error is None and self._runtime.stopping:
            error = ApiError("shutting_down")
        if error is not None:
            # Closing before accept makes the server answer the handshake with HTTP 403.
            await receive()  # websocket.connect
            await send({"type": "websocket.close", "code": 1008})
            return
        await self._app(scope, receive, send)


def _validation_fields(errors: list[Any]) -> list[JsonValue]:
    fields: list[JsonValue] = []
    for item in errors:
        path = ".".join(str(part) for part in item.get("loc", ()) if part != "body")
        problem = str(item.get("msg", "invalid"))
        fields.append({"path": path or "body", "problem": problem})
    return fields


def invalid_request(errors: list[Any], *, robot_id: str | None = None) -> ApiError:
    """An ``invalid_request`` error listing the fields of a pydantic validation error."""
    return ApiError(
        "invalid_request",
        "The request is malformed or a value is out of range.",
        robot_id=robot_id,
        details={"fields": _validation_fields(errors)},
    )


def install_exception_handlers(app: FastAPI) -> None:
    """Make every error the framework raises an ``ErrorResponse`` (``api.md`` 2)."""

    async def on_api_error(_request: Request, exc: Exception) -> Response:
        assert isinstance(exc, ApiError)
        return error_response(exc)

    async def on_validation(_request: Request, exc: Exception) -> Response:
        assert isinstance(exc, RequestValidationError)
        return error_response(invalid_request(list(exc.errors())))

    async def on_http(_request: Request, exc: Exception) -> Response:
        assert isinstance(exc, StarletteHTTPException)
        if exc.status_code in (404, 405):
            return error_response(ApiError("not_found"))
        return error_response(ApiError("internal"))

    app.add_exception_handler(ApiError, on_api_error)
    app.add_exception_handler(RequestValidationError, on_validation)
    app.add_exception_handler(StarletteHTTPException, on_http)
