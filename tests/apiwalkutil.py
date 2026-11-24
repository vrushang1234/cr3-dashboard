"""Helpers of the tests of the API corrections (T7.19c, BOARD.md rulings 187 and 189): a stub
user-interface build so that the page can be served, raw HTTP exchanges for what a client library
would normalise, the routes of `docs/architecture/api.md` 4 as the document states them, and a
real server process with its goodbyes read from the sockets.
"""

from __future__ import annotations

import contextlib
import json
import logging
import re
import socket
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed

from backend.api.schema import API_PREFIX, ROUTES, Route, schema_sha256
from tests.heldbody import RawResponse
from tests.serverutil import ServerRig

REPO_ROOT = Path(__file__).resolve().parents[1]
API_MD = REPO_ROOT / "docs" / "architecture" / "api.md"
SECURITY_HEADERS = (
    "x-content-type-options",
    "referrer-policy",
    "cross-origin-resource-policy",
    "x-frame-options",
)
TOKEN_META = re.compile(r'name="cr3-token" content="([^"]*)"')


def stub_ui_build(folder: Path) -> Path:
    """A minimal valid user-interface build (`backend/tools/ui_build.py`): an `index.html` with
    the token placeholder once, one hashed asset and the build record."""
    (folder / "assets").mkdir(parents=True, exist_ok=True)
    (folder / "index.html").write_text(
        '<!doctype html><meta name="cr3-token" content="__CR3_SESSION_TOKEN__">', encoding="utf-8"
    )
    (folder / "assets" / "app-1234.js").write_text("// stub\n", encoding="utf-8")
    info = {
        "buildId": "t719c-stub",
        "builtAt": "2026-01-01T00:00:00.000Z",
        "gitCommit": None,
        "apiSchemaSha256": schema_sha256(),
        "files": ["index.html", "assets/app-1234.js"],
    }
    (folder / "build-info.json").write_text(json.dumps(info), encoding="utf-8")
    return folder


def concrete(route: Route, robot_id: str = "r0") -> str:
    """The route's path with every parameter filled in (nothing that exists but the robot)."""
    return route.path.format(
        id=robot_id, plan_id="no-such-plan", point_id=str(uuid.uuid4()), name="no-such-recording"
    )


def routes_of(rig: ServerRig) -> list[Route]:
    """The table's routes that this application serves (the simulator route only with `--sim`)."""
    return [r for r in ROUTES if not r.sim_only or rig.runtime.sim_route]


def is_stop(route: Route) -> bool:
    """`POST /stop` is its own class, by name: never by what the table says about its body."""
    return route.method == "POST" and route.path == "/stop"


def reads_a_body(route: Route) -> bool:
    """A route that reads a request body: every changing route but Stop."""
    return route.method != "GET" and not is_stop(route)


def spec_lock_routes() -> set[tuple[str, str]]:
    """The routes `api.md` 4 marks "Lock", read from the document and not from the table."""
    text = API_MD.read_text(encoding="utf-8")
    section = text[text.index("## 4. Routes") : text.index("## 5. Models")]
    found: set[tuple[str, str]] = set()
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 3 and cells[0].isdigit():
            match = re.fullmatch(r"`(\w+) ([^`]+)`", cells[1])
            if match and cells[2] == "yes":
                found.add((match.group(1), match.group(2)))
    return found


def api_url(route: Route, robot_id: str = "r0") -> str:
    return API_PREFIX + concrete(route, robot_id)


# -- raw HTTP --------------------------------------------------------------------------------------


def parse_response(data: bytes) -> RawResponse:
    head, sep, body = data.partition(b"\r\n\r\n")
    assert sep, f"no complete response: {data[:200]!r}"
    lines = head.decode("latin-1").split("\r\n")
    headers: dict[str, str] = {}
    for line in lines[1:]:
        name, _, value = line.partition(":")
        headers[name.strip().lower()] = value.strip()
    return RawResponse(int(lines[0].split(" ")[1]), headers, body)


def raw_exchange(rig_port: int, payload: bytes, timeout_s: float = 10.0) -> RawResponse:
    """Send `payload` (a whole request) on a new connection and read to the end of the response
    (the request must say `Connection: close`)."""
    deadline = time.perf_counter() + timeout_s
    chunks: list[bytes] = []
    with socket.create_connection(("127.0.0.1", rig_port), timeout=timeout_s) as sock:
        sock.sendall(payload)
        while time.perf_counter() < deadline:
            sock.settimeout(max(0.01, deadline - time.perf_counter()))
            try:
                chunk = sock.recv(65536)
            except TimeoutError:
                break
            if not chunk:
                break
            chunks.append(chunk)
    return parse_response(b"".join(chunks))


def raw_get(rig: ServerRig, target: str, extra: list[str] | None = None) -> RawResponse:
    """`GET target` with `target` exactly as written (no client library normalises it)."""
    lines = [
        f"GET {target} HTTP/1.1",
        f"Host: {rig.host_header}",
        "Connection: close",
        *(extra or []),
    ]
    return raw_exchange(rig.port, ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))


@dataclass
class ProcessAsRig:
    """What `HeldRequest` and the helpers need of a server: a real server process seen as a rig."""

    port: int
    token: str

    @property
    def host_header(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def http_base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def ws_base(self) -> str:
        return f"ws://127.0.0.1:{self.port}"

    def headers(self, client_id: str | None = None, **extra: str) -> dict[str, str]:
        headers = {"X-CR3-Token": self.token, "Host": self.host_header}
        if client_id is not None:
            headers["X-CR3-Client"] = client_id
        headers.update(extra)
        return headers


def body_of_size(size: int, document: str = "{}") -> bytes:
    """`document` followed by spaces: valid JSON of exactly `size` bytes."""
    assert size >= len(document)
    return document.encode("ascii") + b" " * (size - len(document))


def error_code(response: Any) -> str | None:
    """The `error.code` of a JSON error response (httpx or raw), None when there is none."""
    try:
        body = response.json()
    except ValueError:
        return None
    error = body.get("error") if isinstance(body, dict) else None
    return error.get("code") if isinstance(error, dict) else None


def read_until_closed(
    client: Any, timeout_s: float = 8.0
) -> tuple[list[dict[str, Any]], int | None]:
    """Every message the socket delivers until the server closes it, and the close code."""
    messages: list[dict[str, Any]] = []
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            messages.append(client.recv(max(0.01, deadline - time.perf_counter())))
        except TimeoutError:
            continue
        except ConnectionClosed:
            return messages, client.closed_code
    raise AssertionError("the server did not close the connection")


# -- the server's log ----------------------------------------------------------------------------


class _Collect(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


@contextlib.contextmanager
def server_log() -> Iterator[list[logging.LogRecord]]:
    """Every record that a server of this process (in a thread) logs while the block runs, from
    the product's loggers and the web server's: attach it after the rig is built (building one
    configures the web server's loggers). A record is a line of the log: `levelno`, `getMessage()`
    and `exc_info` (a traceback)."""
    handler = _Collect()
    loggers = [logging.getLogger(n) for n in ("", "uvicorn", "uvicorn.error", "uvicorn.access")]
    saved = [(lg, lg.level) for lg in loggers]
    for lg in loggers:
        lg.addHandler(handler)
        if lg is logging.getLogger():  # INFO lines of `cr3.api` reach the handler through the root
            lg.setLevel(min(lg.level or logging.INFO, logging.INFO))
    try:
        yield handler.records
    finally:
        for lg, level in saved:
            lg.removeHandler(handler)
            lg.setLevel(level)


def errors_in(records: list[logging.LogRecord]) -> list[str]:
    """The lines at ERROR or above, as text (with `exc_info` marked)."""
    return [
        f"{r.levelname} {r.name}: {r.getMessage()}{' [traceback]' if r.exc_info else ''}"
        for r in records
        if r.levelno >= logging.ERROR
    ]
