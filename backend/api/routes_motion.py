"""Phase 3 routes (``api.md`` 4): plans and the joint limits.

Motion itself is never started here: a jog and the running of a plan go through ``/ws/control``
(``ws_control.py``). This module plans a Cartesian step, reports and discards plans, and saves the
joint limits. The core decides everything about the robot; nothing here decides that a motion is
allowed. A request body is validated before the planner is called, so a malformed argument is an
``invalid_request``, never a 500.
"""

import asyncio
import secrets
import time
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

import yaml
from fastapi import Request
from pydantic import TypeAdapter, ValidationError
from starlette.responses import Response

from backend.api import models
from backend.api.middleware import ApiError, invalid_request
from backend.api.routes_control import _config_target, require_lock
from backend.api.routes_server import (
    context_of,
    empty_body,
    json_response,
    phase_locked_error,
    refusal_error,
    require_robot,
)
from backend.core.config import Config, config_to_json
from backend.core.drivers import Command, CommandResult
from backend.core.errors import StorageError
from backend.core.state_machine import CommandKind
from backend.core.storage import backup_file, write_atomic
from backend.session.tokens import Binding, params_digest

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = [
    "PLAN_ARM_TOLERANCE_DEG",
    "PLAN_LIFETIME_S",
    "create_plan",
    "delete_plan",
    "get_plan",
    "issue_plan_token",
    "motion_refusal_text",
    "plan_binding",
    "put_joint_limits",
    "remember_plan",
]

PLAN_LIFETIME_S: Final = 60.0  # session.md 7 (provisional)
PLAN_ARM_TOLERANCE_DEG: Final = 0.1  # session.md 7 (provisional)
PLAN_ACTION: Final = "run_plan"
STEP_PHASE: Final = 3
GOTO_PHASE: Final = 4
_PLANS_REMEMBERED: Final = 256
_PLAN_REQUEST: Final[TypeAdapter[Any]] = TypeAdapter(models.PlanRequest)

_REFUSAL_TEXT: Final[dict[str, str]] = {
    "at_limit": "That joint is at its limit in that direction.",
    "limits_not_configured": "The joint limits are not configured for this robot.",
    "calibration_inconsistent": (
        "The motion calibration of this robot does not fit the configured joint speed cap; "
        "motion is unavailable."
    ),
    "not_ready": "The arm is not ready to move.",
    "not_at_rest": "The arm is not at rest.",
    "feedback_not_fresh": "The robot's feedback is not fresh.",
    "stop_in_progress": "A Stop is in progress.",
    "state_refused": "The robot's present state does not allow this.",
    "busy": "The robot is busy with another request.",
    "dashboard_down": "The dashboard connection to the robot is down.",
    "phase_locked": "This function is locked until the earlier phase has passed on this robot.",
    "not_implemented": "This function arrives with a later phase.",
    "late": "The request was too old to start a motion.",
    "plan_void": "The plan is no longer valid. Ask for a new one.",
}


def motion_refusal_text(code: str | None, details: dict[str, Any] | None = None) -> str:
    """One sentence for a motion the core refused."""
    text = _REFUSAL_TEXT.get(code or "", "The motion was refused.")
    if code == "at_limit" and details and isinstance(details.get("joint"), int):
        return f"Joint {details['joint']} is at its limit in that direction."
    if code == "plan_void" and details and isinstance(details.get("reason"), str):
        reason = details["reason"]
        if reason == "tool_changed":  # BOARD.md ruling 92 (A14)
            return (
                "The plan is no longer valid: the robot's active tool changed after it was "
                "planned. Ask for a new one."
            )
        return f"The plan is no longer valid ({reason}). Ask for a new one."
    return text


def remember_plan(ctx: WebContext, plan_id: str, robot_id: str, client_id: str) -> None:
    """Record who asked for a plan (a plan's token is bound to that client). Bounded."""
    owners: OrderedDict[str, tuple[str, str]] = ctx.plan_owners
    owners[plan_id] = (robot_id, client_id)
    while len(owners) > _PLANS_REMEMBERED:
        owners.popitem(last=False)


def plan_binding(ctx: WebContext, robot_id: str, client_id: str, plan_id: str) -> Binding:
    """What a plan token is bound to, or compared with at ``motion_start`` (``session.md`` 7)."""
    snapshot = ctx.runtime.registry.snapshot(robot_id)
    feedback = snapshot.feedback
    joints = () if feedback is None else tuple(float(v) for v in feedback.packet.q_actual_deg)
    return Binding(
        robot_id=robot_id,
        client_id=client_id,
        action=PLAN_ACTION,
        params_digest=params_digest({"plan_id": plan_id}),
        session_epoch=snapshot.control.session_epoch,
        joints_deg=joints,
    )


def issue_plan_token(ctx: WebContext, plan: Any) -> None:
    """Issue the token of a plan that has just become ``ready`` (``api.md`` 7.2): the token is the
    plan id, bound to the client that asked for the plan. Idempotent; a plan this server did not
    plan for a client, or one that is not ready, gets none."""
    if plan.get("status") != "ready":
        return
    plan_id = plan.get("plan_id")
    owner = ctx.plan_owners.get(plan_id) if isinstance(plan_id, str) else None
    if owner is None:
        return
    robot_id, client_id = owner
    try:
        ctx.tokens.issue(
            plan_binding(ctx, robot_id, client_id, plan_id),
            lifetime_s=PLAN_LIFETIME_S,
            now_ns=time.perf_counter_ns(),
            token=plan_id,
        )
    except ValueError:
        return  # already issued


def _plan_model(data: Any) -> models.Plan:
    return models.Plan.model_validate(dict(data))


def _refused(request: Request, robot_id: str, result: CommandResult, command: str) -> ApiError:
    """The error for a command the core refused."""
    code = result.code or "internal"
    if code == "phase_locked":
        return phase_locked_error(request, robot_id, "step", STEP_PHASE)
    details: dict[str, Any] = dict(result.data or {})
    if code == "not_implemented":
        return ApiError(
            code,
            "This function arrives with Phase 3.",
            robot_id=robot_id,
            details={"phase": STEP_PHASE},
        )
    if code == "invalid_request":
        return ApiError(
            code,
            "The request is malformed or a value is out of range.",
            robot_id=robot_id,
            details={"fields": []},
        )
    error = refusal_error(code, robot_id=robot_id, state=result.state.value, command=command)
    error.message = motion_refusal_text(code, details)
    if code == "at_limit":
        error.details = {"joint": details.get("joint")}
    elif code == "plan_void":
        error.details = {"reason": details.get("reason", "unknown")}
    return error


# --------------------------------------------------------------------------- plans


async def create_plan(request: Request) -> Response:
    """``POST /robots/{id}/plans``: plan a Cartesian step; ``202`` with the plan."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    raw = await request.body()
    try:
        body = _PLAN_REQUEST.validate_json(raw if raw.strip() else b"{}")
    except ValidationError as exc:
        errors = list(exc.errors(include_url=False, include_context=False, include_input=False))
        raise invalid_request(errors, robot_id=robot_id) from None
    if not isinstance(body, models.CartesianStepRequest):
        raise ApiError(
            "not_implemented",
            f"This function arrives with Phase {GOTO_PHASE}.",
            robot_id=robot_id,
            details={"phase": GOTO_PHASE},
        )
    ctx = context_of(request)
    plan_id = secrets.token_urlsafe(24)
    # Remembered before the submit: the plan may be ready before the submit returns.
    remember_plan(ctx, plan_id, robot_id, client_id)
    result = ctx.runtime.registry.submit(
        Command(
            robot_id=robot_id,
            kind=CommandKind.PLAN_STEP,
            params=MappingProxyType(
                {
                    "plan_id": plan_id,
                    "frame": body.frame,
                    "axis": body.axis,
                    "direction": body.direction,
                    "step": body.step,
                    "client_id": client_id,
                }
            ),
            origin="operator",
            client_id=client_id,
        )
    )
    if not result.accepted:
        ctx.plan_owners.pop(plan_id, None)
        raise _refused(request, robot_id, result, CommandKind.PLAN_STEP.value)
    data = ctx.runtime.registry.unit(robot_id).plan(plan_id)
    if data is None:
        data = {
            "plan_id": plan_id,
            "robot_id": robot_id,
            "kind": "cartesian_step",
            "request": body.model_dump(),
            "status": "planning",
            "run_mode": "click",
            "progress": 0.0,
            "expires_in_s": None,
            "summary": None,
            "refusal": None,
            "void_reason": None,
        }
    issue_plan_token(ctx, data)
    return json_response(_plan_model(data), 202)


async def get_plan(request: Request) -> Response:
    """``GET /robots/{id}/plans/{plan_id}``."""
    robot_id = require_robot(request)
    plan_id = str(request.path_params["plan_id"])
    ctx = context_of(request)
    data = ctx.runtime.registry.unit(robot_id).plan(plan_id)
    if data is None:
        raise ApiError("not_found", "There is no such plan.", robot_id=robot_id)
    issue_plan_token(ctx, data)  # the poller may see "ready" before the event watcher does
    return json_response(_plan_model(data))


async def delete_plan(request: Request) -> Response:
    """``DELETE /robots/{id}/plans/{plan_id}``: the plan becomes void (``other_action``)."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    plan_id = str(request.path_params["plan_id"])
    ctx = context_of(request)
    if not ctx.runtime.registry.unit(robot_id).delete_plan(plan_id):  # type: ignore[attr-defined]
        raise ApiError("not_found", "There is no such plan.", robot_id=robot_id)
    return empty_body(204)


# --------------------------------------------------------------------------- joint limits


def _save_joint_limits(
    config_path: Path,
    data_dir: Path,
    robot_id: str,
    limits: list[list[float]],
) -> str | None:
    """Rewrite the configuration file with new joint limits (``core.md`` 2.1, 2.4 and 9). Runs on
    a worker thread. Raises ``ApiError`` for a value the configuration rejects, ``StorageError``
    for a file problem."""
    target = _config_target(config_path)
    source = target if target.exists() else config_path
    try:
        text = source.read_text(encoding="utf-8")
    except OSError as exc:
        raise StorageError(f"could not read {source.name}: {exc}", source) from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise StorageError(f"{source.name} is not valid YAML: {exc}", source) from exc
    robots = data.get("robots") if isinstance(data, dict) else None
    entry = None
    if isinstance(robots, list):
        entry = next((r for r in robots if isinstance(r, dict) and r.get("id") == robot_id), None)
    if entry is None:
        raise StorageError(f"{source.name} has no robot called {robot_id}.", source)
    entry["joint_limits_deg"] = [[lower, upper] for lower, upper in limits]
    try:
        validated = Config.model_validate(data)
    except ValidationError as exc:
        errors = list(exc.errors(include_url=False, include_context=False, include_input=False))
        raise invalid_request(errors, robot_id=robot_id) from None
    stamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    header = (
        f"# Written by the dashboard on {stamp}. Earlier versions are in data/backups/config/.\n"
    )
    body = yaml.safe_dump(config_to_json(validated), sort_keys=False, allow_unicode=False)
    backup = backup_file(target, kind="config", data_dir=data_dir) if target.exists() else None
    write_atomic(target, (header + body).encode("utf-8"))
    return None if backup is None else str(backup.resolve())


async def put_joint_limits(request: Request) -> Response:
    """``PUT /robots/{id}/config/joint-limits``: validate as ``core.md`` 2.1 and save; it takes
    effect at the next server start."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    raw = await request.body()
    try:
        body = models.JointLimitsRequest.model_validate_json(raw if raw.strip() else b"{}")
    except ValidationError as exc:
        errors = list(exc.errors(include_url=False, include_context=False, include_input=False))
        raise invalid_request(errors, robot_id=robot_id) from None
    ctx = context_of(request)
    options = ctx.runtime.options
    async with ctx.config_lock:
        try:
            backup_path = await asyncio.to_thread(
                _save_joint_limits,
                options.config_path,
                options.data_dir,
                robot_id,
                body.joint_limits_deg,
            )
        except StorageError as exc:
            raise ApiError(
                "storage_error", str(exc), robot_id=robot_id, details={"path": str(exc.path)}
            ) from None
    ctx.runtime.restart_pending = True
    ctx.runtime.registry.events.publish(
        kind="config",
        robot_id=robot_id,
        message="The joint limits were saved. They take effect at the next server start.",
        data={"what": "saved", "section": "joint_limits", "backup_path": backup_path},
    )
    return json_response(
        models.ConfigChange(saved=True, restart_required=True, backup_path=backup_path)
    )
