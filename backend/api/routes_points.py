"""Phase 4 routes (``api.md`` 4): the robot's saved points.

``GET`` lists them; ``POST``, ``PATCH`` and ``DELETE`` need the control lock. The arm's position
comes from the core (``save_point``: fresh feedback, at rest); the file is written by the points
store on a worker thread, never on the event loop and never by a thread of the core. The store
publishes the ``point`` events itself. Nothing here talks to the robot or holds robot state.
"""

import asyncio
import time
from types import MappingProxyType
from typing import Any, Final

from fastapi import Request
from pydantic import ValidationError
from starlette.responses import Response

from backend.api import models
from backend.api.middleware import ApiError, invalid_request
from backend.api.routes_control import require_lock
from backend.api.routes_motion import GOTO_PHASE, check_capability, refused_error
from backend.api.routes_server import (
    context_of,
    empty_body,
    json_response,
    read_body,
    read_no_body,
    require_robot,
)
from backend.core.drivers import Command
from backend.core.errors import StorageError
from backend.core.points import (
    PointCapture,
    PointError,
    StoredPoint,
    capture_from,
    check_name,
    frames_match,
)
from backend.core.snapshot import LinkState
from backend.core.state_machine import CommandKind
from backend.core.tracker import is_fresh

__all__ = ["create_point", "delete_point", "list_points", "update_point"]

# A pydantic length error on `name` is the problem the API names (api.md 4).
_NAME_PROBLEMS: Final[dict[str, str]] = {
    "string_too_short": "empty",
    "string_too_long": "too_long",
}


def _fields_error(robot_id: str, path: str, problem: str) -> ApiError:
    return ApiError(
        "invalid_request",
        "The request is malformed or a value is out of range.",
        robot_id=robot_id,
        details={"fields": [{"path": path, "problem": problem}]},
    )


def _point_error(robot_id: str, exc: PointError) -> ApiError:
    """The API's error for a points store refusal (M6 section 4)."""
    if exc.code == "not_found":
        return ApiError("not_found", "There is no such point.", robot_id=robot_id)
    if exc.code == "too_many":
        return _fields_error(robot_id, "points", "too_many")
    problem = "taken" if exc.code == "name_taken" else (exc.problem or "invalid")
    error = _fields_error(robot_id, "name", problem)
    error.message = str(exc)
    return error


def _storage_error(robot_id: str, exc: StorageError) -> ApiError:
    return ApiError("storage_error", str(exc), robot_id=robot_id, details={"path": str(exc.path)})


async def _body[T: models.PointCreate | models.PointUpdate](
    request: Request, model: type[T], robot_id: str
) -> T:
    """Validate the body strictly. A name too short or too long is reported with the problem
    words of ``api.md`` 4 rather than the validator's."""
    raw = await read_body(request, robot_id=robot_id)
    try:
        return model.model_validate_json(raw if raw.strip() else b"{}")
    except ValidationError as exc:
        errors = list(exc.errors(include_url=False, include_context=False, include_input=False))
        for item in errors:
            if tuple(item.get("loc", ())) == ("name",) and item.get("type") in _NAME_PROBLEMS:
                raise _fields_error(robot_id, "name", _NAME_PROBLEMS[item["type"]]) from None
        raise invalid_request(errors, robot_id=robot_id) from None


def _checked_name(robot_id: str, name: str) -> str:
    try:
        return check_name(name)
    except PointError as exc:
        raise _point_error(robot_id, exc) from None


def _capture(request: Request, robot_id: str, client_id: str) -> PointCapture:
    """Ask the core for the arm's present position; it refuses unless the feedback is fresh and
    the arm at rest (and, as for every command, while the capability is locked)."""
    ctx = context_of(request)
    result = ctx.runtime.registry.submit(
        Command(
            robot_id=robot_id,
            kind=CommandKind.SAVE_POINT,
            params=MappingProxyType({}),
            origin="operator",
            client_id=client_id,
        )
    )
    if not result.accepted:
        raise refused_error(request, robot_id, result, CommandKind.SAVE_POINT.value)
    try:
        return capture_from(result.data or {})
    except ValueError:
        raise ApiError("internal", "The robot's position could not be read.") from None


def _model(robot_id: str, point: StoredPoint, *, present: Any, limits: Any) -> models.Point:
    """The ``Point`` of a stored point: ``frames_match`` against the newest fresh view (null
    without one) and ``inside_limits`` against the soft limits (null when not configured)."""
    matches: bool | None = None
    if present is not None:
        matches = frames_match(
            point,
            user_index=present.user_index,
            tool_index=present.tool_index,
            user_frame=present.user_frame,
            tool_frame=present.tool_frame,
        )
    inside: bool | None = None
    if limits is not None:
        inside = all(
            lower <= joint <= upper
            for joint, (lower, upper) in zip(point.joints_deg, limits, strict=True)
        )
    return models.Point(
        point_id=point.point_id,
        robot_id=robot_id,
        name=point.name,
        revision=point.revision,
        joints_deg=list(point.joints_deg),
        pose=list(point.pose),
        user_index=point.user_index,
        tool_index=point.tool_index,
        user_frame=list(point.user_frame),
        tool_frame=list(point.tool_frame),
        created_utc=point.created_utc,
        updated_utc=point.updated_utc,
        frames_match=matches,
        inside_limits=inside,
    )


def _models_for(ctx: Any, robot_id: str, points: list[StoredPoint]) -> list[models.Point]:
    snapshot = ctx.runtime.registry.snapshot(robot_id)
    view = snapshot.feedback
    present = None
    if (
        view is not None
        and snapshot.feedback_link.state is LinkState.UP
        and is_fresh(view, time.perf_counter_ns())
    ):
        present = view.packet
    robot = next((r for r in ctx.runtime.config.robots if r.id == robot_id), None)
    limits = None if robot is None else robot.joint_limits_deg
    return [_model(robot_id, p, present=present, limits=limits) for p in points]


async def list_points(request: Request) -> Response:
    """``GET /robots/{id}/points``: the robot's points, in order of creation."""
    robot_id = require_robot(request)
    ctx = context_of(request)
    stored = list(ctx.point_store(robot_id).list(robot_id, ctx.robot_host(robot_id)))
    return json_response(_models_for(ctx, robot_id, stored))


async def create_point(request: Request) -> Response:
    """``POST /robots/{id}/points``: store the arm's present position; ``201`` with the point."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    ctx = context_of(request)
    check_capability(ctx, request, robot_id, "points", GOTO_PHASE)
    store = ctx.point_store(robot_id)  # storage_error when the file is unusable (ruling 129(e))
    body = await _body(request, models.PointCreate, robot_id)
    name = _checked_name(robot_id, body.name)
    # Ruling 129(c): the lock again after the body; nothing is awaited from here to the write.
    client_id = require_lock(request, robot_id)
    capture = _capture(request, robot_id, client_id)
    host = ctx.robot_host(robot_id)
    try:
        point = await asyncio.to_thread(store.create, robot_id, host, name, capture)
    except PointError as exc:
        raise _point_error(robot_id, exc) from None
    except StorageError as exc:
        raise _storage_error(robot_id, exc) from None
    return json_response(_models_for(ctx, robot_id, [point])[0], 201)


async def update_point(request: Request) -> Response:
    """``PATCH /robots/{id}/points/{point_id}``: rename and, with ``reteach``, replace the
    position. A body that changes nothing is ``422 invalid_request``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    ctx = context_of(request)
    check_capability(ctx, request, robot_id, "points", GOTO_PHASE)
    store = ctx.point_store(robot_id)  # storage_error when the file is unusable (ruling 129(e))
    point_id = str(request.path_params["point_id"])
    body = await _body(request, models.PointUpdate, robot_id)
    # Ruling 129(c): the lock again after the body; nothing is awaited from here to the write.
    client_id = require_lock(request, robot_id)
    name = None if body.name is None else _checked_name(robot_id, body.name)
    host = ctx.robot_host(robot_id)
    try:
        current = store.get(robot_id, host, point_id)
    except PointError as exc:
        raise _point_error(robot_id, exc) from None
    if name == current.name:
        name = None
    if name is None and not body.reteach:
        raise _fields_error(robot_id, "body", "nothing to change")
    capture = _capture(request, robot_id, client_id) if body.reteach else None
    try:
        point = await asyncio.to_thread(
            lambda: store.update(robot_id, host, point_id, name=name, capture=capture)
        )
    except PointError as exc:
        raise _point_error(robot_id, exc) from None
    except StorageError as exc:
        raise _storage_error(robot_id, exc) from None
    return json_response(_models_for(ctx, robot_id, [point])[0])


async def delete_point(request: Request) -> Response:
    """``DELETE /robots/{id}/points/{point_id}``: ``204``. A go-to plan made for the point is
    void at its ``motion_start`` (``point_changed``)."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    ctx = context_of(request)
    check_capability(ctx, request, robot_id, "points", GOTO_PHASE)
    await read_no_body(request, robot_id=robot_id)
    require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    point_id = str(request.path_params["point_id"])
    store = ctx.point_store(robot_id)  # storage_error when the file is unusable (ruling 129(e))
    try:
        await asyncio.to_thread(store.delete, robot_id, ctx.robot_host(robot_id), point_id)
    except PointError as exc:
        raise _point_error(robot_id, exc) from None
    except StorageError as exc:
        raise _storage_error(robot_id, exc) from None
    return empty_body(204)
