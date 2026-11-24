"""Phase 1 routes that act: recordings, diagnostics, the self-test and the simulator route.

Work that touches files, zips or robot threads runs on worker threads (``asyncio.to_thread``),
so the event loop is never blocked by it.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from fastapi import Request
from starlette.responses import Response

from backend.api import models
from backend.api.middleware import ApiError
from backend.api.routes_server import (
    context_of,
    empty_body,
    json_response,
    parse_body,
    phase_locked_error,
    read_no_body,
    require_robot,
)
from backend.api.routes_views import recording_model, selftest_status_model
from backend.core.diagnostics import export_diagnostics
from backend.core.errors import StorageError
from backend.core.recording import RecordingError
from backend.core.selftest import SelfTestError

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = ["SelfTestDriver"]

_log = logging.getLogger("cr3.api.ops")

_UTC_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
_LOOP_PROBE_PERIOD_S: Final = 0.02
_RUN_POLL_S: Final = 0.25


async def _work[T](call: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """Run a blocking call on a worker thread."""
    return await asyncio.to_thread(call, *args, **kwargs)


def _storage_error(exc: StorageError | OSError, robot_id: str | None = None) -> ApiError:
    path = exc.path if isinstance(exc, StorageError) else Path(str(exc.filename or ""))
    return ApiError(
        "storage_error",
        "A file could not be read or written.",
        robot_id=robot_id,
        details={"path": str(path)},
    )


def _require_capability(request: Request, robot_id: str, capability: str) -> None:
    """Refuse a request whose capability is locked or not built (``core.md`` 3.1)."""
    descriptor = context_of(request).runtime.descriptors[robot_id]
    for status in descriptor.capabilities:
        if status.name != capability or status.available:
            continue
        if status.reason == "phase_locked":
            raise phase_locked_error(request, robot_id, capability, status.phase)
        raise ApiError(
            "not_implemented",
            status.message,
            robot_id=robot_id,
            details={"phase": status.phase},
        )


# --------------------------------------------------------------------------- recordings


async def list_recordings(request: Request) -> Response:
    """``GET /robots/{id}/recordings``."""
    robot_id = require_robot(request)
    recorder = context_of(request).runtime.registry.unit(robot_id).recorder()
    try:
        items = await _work(recorder.list)
    except (StorageError, OSError) as exc:
        raise _storage_error(exc, robot_id) from exc
    active = recorder.active()
    return json_response(
        models.RecordingList(
            active=None if active is None else recording_model(active),
            items=[recording_model(item) for item in items],
        )
    )


async def start_recording(request: Request) -> Response:
    """``POST /robots/{id}/recordings``."""
    robot_id = require_robot(request)
    _require_capability(request, robot_id, "record")
    body = await parse_body(request, models.StartRecording, robot_id=robot_id)
    recorder = context_of(request).runtime.registry.unit(robot_id).recorder()
    try:
        info = await _work(recorder.start, label=body.label)
    except RecordingError as exc:
        raise ApiError(exc.code, str(exc), robot_id=robot_id) from exc
    except (StorageError, OSError) as exc:
        raise _storage_error(exc, robot_id) from exc
    return json_response(recording_model(info), 201)


async def stop_recording(request: Request) -> Response:
    """``POST /robots/{id}/recordings/stop``."""
    robot_id = require_robot(request)
    _require_capability(request, robot_id, "record")
    await read_no_body(request, robot_id=robot_id)
    recorder = context_of(request).runtime.registry.unit(robot_id).recorder()
    try:
        info = await _work(recorder.stop, reason="operator")
    except RecordingError as exc:
        raise ApiError(exc.code, str(exc), robot_id=robot_id) from exc
    except (StorageError, OSError) as exc:
        raise _storage_error(exc, robot_id) from exc
    return json_response(recording_model(info))


async def delete_recording(request: Request) -> Response:
    """``DELETE /robots/{id}/recordings/{name}``."""
    robot_id = require_robot(request)
    _require_capability(request, robot_id, "record")
    await read_no_body(request, robot_id=robot_id)
    name = str(request.path_params["name"])
    recorder = context_of(request).runtime.registry.unit(robot_id).recorder()
    try:
        await _work(recorder.delete, name)
    except RecordingError as exc:
        raise ApiError(exc.code, str(exc), robot_id=robot_id) from exc
    except (StorageError, OSError) as exc:
        raise _storage_error(exc, robot_id) from exc
    return empty_body()


# --------------------------------------------------------------------------- diagnostics


def _stored_file(path: Path) -> models.StoredFile:
    status = path.stat()
    return models.StoredFile(
        name=path.name,
        path=str(path.resolve()),
        size_bytes=status.st_size,
        created_utc=datetime.fromtimestamp(status.st_mtime, UTC).strftime(_UTC_FORMAT),
    )


def _list_diagnostics(data_dir: Path) -> list[models.StoredFile]:
    folder = data_dir / "diagnostics"
    if not folder.is_dir():
        return []
    return [_stored_file(path) for path in sorted(folder.glob("*.zip"), reverse=True)]


async def list_diagnostics(request: Request) -> Response:
    """``GET /diagnostics``."""
    runtime = context_of(request).runtime
    try:
        files = await _work(_list_diagnostics, runtime.options.data_dir)
    except OSError as exc:
        raise _storage_error(exc) from exc
    return json_response(files)


async def create_diagnostics(request: Request) -> Response:
    """``POST /diagnostics``."""
    runtime = context_of(request).runtime
    body = await parse_body(request, models.DiagnosticsRequest, robot_id=None)

    def export() -> models.StoredFile:
        # No diagnostics file is started once the shutdown has begun, also for a request that
        # passed the web layer before it (BOARD.md ruling 187(b)).
        if runtime.stopping:
            raise ApiError("shutting_down")
        path = export_diagnostics(
            runtime.registry,
            data_dir=runtime.options.data_dir,
            context=runtime.diagnostics_context(),
            note=body.note,
        )
        return _stored_file(path)

    try:
        stored = await _work(export)
    except (StorageError, OSError) as exc:
        raise _storage_error(exc) from exc
    return json_response(stored, 201)


# --------------------------------------------------------------------------- self-test


class SelfTestDriver:
    """Runs a self-test to its end: web probes while it runs, ``finish`` when the time is up."""

    def __init__(self, ctx: WebContext) -> None:
        self._ctx = ctx
        self._task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def start(self, duration_s: float) -> None:
        """Start a run; raises ``ApiError`` if one is running or cannot start."""
        runtime = self._ctx.runtime
        async with self._lock:
            if runtime.selftest.status().running:
                raise ApiError("selftest_running", "A self-test is already running.")
            self._ctx.telemetry.ensure_started()
            self._ctx.probes.begin(time.perf_counter_ns())
            try:
                await _work(runtime.selftest.start, duration_s)
            except SelfTestError as exc:
                self._ctx.probes.reset()
                raise ApiError(exc.code, str(exc)) from exc
            except (StorageError, OSError) as exc:
                self._ctx.probes.reset()
                raise _storage_error(exc) from exc
            self._task = asyncio.get_running_loop().create_task(
                self._run(), name="cr3-selftest-driver"
            )

    async def _run(self) -> None:
        runtime = self._ctx.runtime
        monitor = asyncio.create_task(self._watch_loop(), name="cr3-loop-delay")
        try:
            while True:
                progress = runtime.selftest.status()
                if not progress.running:
                    return
                if (
                    progress.elapsed_s is not None
                    and progress.duration_s is not None
                    and (progress.elapsed_s >= progress.duration_s)
                ):
                    break
                await asyncio.sleep(_RUN_POLL_S)
        finally:
            monitor.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await monitor
        web = self._ctx.probes.finish(time.perf_counter_ns())
        try:
            await _work(runtime.selftest.finish, web)
        except SelfTestError, StorageError, OSError:
            _log.exception("the self-test could not be finished")

    async def _watch_loop(self) -> None:
        """Measure how late a 20 ms sleep wakes: the event loop's delay."""
        while True:
            begin = time.perf_counter()
            await asyncio.sleep(_LOOP_PROBE_PERIOD_S)
            late_ms = (time.perf_counter() - begin - _LOOP_PROBE_PERIOD_S) * 1000.0
            self._ctx.probes.note_loop_delay(max(late_ms, 0.0))

    async def stop(self) -> None:
        """Cancel the driver task (server shutdown)."""
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def get_selftest(request: Request) -> Response:
    """``GET /selftest``."""
    runtime = context_of(request).runtime
    return json_response(
        selftest_status_model(runtime.selftest.status(), runtime.selftest.latest())
    )


async def start_selftest(request: Request) -> Response:
    """``POST /selftest``."""
    context = context_of(request)
    body = await parse_body(request, models.SelfTestRequest, robot_id=None)
    await context.selftest.start(body.duration_s)
    runtime = context.runtime
    return json_response(
        selftest_status_model(runtime.selftest.status(), runtime.selftest.latest()), 202
    )


# --------------------------------------------------------------------------- simulator


async def sim_control(request: Request) -> Response:
    """``POST /sim/{id}/control``: the request goes to the robot's fake-robot process."""
    robot_id = require_robot(request)
    runtime = context_of(request).runtime
    sim = runtime.options.sim_processes.get(robot_id)
    if sim is None:
        raise ApiError("unknown_robot", f"Robot {robot_id} is not simulated.", robot_id=robot_id)
    body = await parse_body(request, models.SimControl, robot_id=robot_id)
    reply = await _work(sim.control, body.op, body.args)
    return json_response(
        models.SimResult(ok=bool(reply["ok"]), result=reply.get("result"), error=reply.get("error"))
    )
