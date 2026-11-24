"""Phase 4 routes (``api.md`` 4): the end effector (the gripper).

``connect``, ``home``, ``move`` and ``force`` all need the control lock and answer ``202`` once
the core has admitted the command; the core decides everything else (the table and the guards of
``core.md`` 7.3) and the answer is its refusal code. Nothing here talks to the robot or the
gripper, and nothing here sends anything by itself: Connect is the operator's request, made here
and nowhere else (ruling 117(a)). ``home`` redeems the ``gripper_home`` confirmation as the drag
and enable routes redeem theirs.
"""

import time
from types import MappingProxyType
from typing import Any, Final

from fastapi import Request
from starlette.responses import Response

from backend.api import models
from backend.api.middleware import ApiError
from backend.api.routes_control import (
    CONFIRMATION_ARM_TOLERANCE_DEG,
    PHASE_4,
    _binding,
    check_capability,
    require_lock,
)
from backend.api.routes_server import (
    context_of,
    json_response,
    parse_body,
    phase_locked_error,
    read_no_body,
    refusal_error,
    require_robot,
)
from backend.core.drivers import Command, CommandResult
from backend.core.state_machine import CommandKind

__all__ = ["connect", "force", "home", "move"]

_CAPABILITY: Final = "gripper"


def _refused(request: Request, robot_id: str, result: CommandResult, command: str) -> ApiError:
    """The error for a command the core refused; ``phase_locked`` and ``not_implemented`` name
    the capability and the phase."""
    if result.code == "phase_locked":
        return phase_locked_error(request, robot_id, _CAPABILITY, PHASE_4)
    error = refusal_error(result.code, robot_id=robot_id, state=result.state.value, command=command)
    if result.code == "busy":
        operation = context_of(request).runtime.registry.snapshot(robot_id).control.operation
        error.details["operation"] = None if operation is None else operation.kind
    elif result.code == "not_implemented":
        error.message = f"This function arrives with Phase {PHASE_4}."
        error.details = {"phase": PHASE_4}
    return error


def _submit(
    request: Request, robot_id: str, kind: CommandKind, params: dict[str, Any], client_id: str
) -> Response:
    result = context_of(request).runtime.registry.submit(
        Command(
            robot_id=robot_id,
            kind=kind,
            params=MappingProxyType(params),
            origin="operator",
            client_id=client_id,
        )
    )
    if not result.accepted:
        raise _refused(request, robot_id, result, kind.value)
    return json_response(models.Accepted(accepted=True), 202)


def _checked(request: Request, robot_id: str) -> str:
    """The lock (check 6), then the capability's phase lock; returns the caller's client id."""
    client_id = require_lock(request, robot_id)
    check_capability(context_of(request), request, robot_id, _CAPABILITY, PHASE_4)
    return client_id


async def connect(request: Request) -> Response:
    """``POST /robots/{id}/end-effector/connect``: no body (or ``{}``); ``gripper_connect``."""
    robot_id = require_robot(request)
    client_id = _checked(request, robot_id)
    await read_no_body(request, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    return _submit(request, robot_id, CommandKind.GRIPPER_CONNECT, {}, client_id)


async def home(request: Request) -> Response:
    """``POST /robots/{id}/end-effector/home``: redeem the ``gripper_home`` confirmation, then
    submit."""
    robot_id = require_robot(request)
    client_id = _checked(request, robot_id)
    body = await parse_body(request, models.Confirmed, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    ctx = context_of(request)
    reason = ctx.tokens.redeem(
        body.confirm_token,
        _binding(ctx, robot_id, client_id, "gripper_home"),
        arm_tolerance_deg=CONFIRMATION_ARM_TOLERANCE_DEG,
        now_ns=time.perf_counter_ns(),
    )
    if reason is not None:
        raise ApiError(
            "confirmation_void",
            "The confirmation is no longer valid. Ask for a new one.",
            robot_id=robot_id,
            details={"reason": reason},
        )
    return _submit(
        request, robot_id, CommandKind.GRIPPER_HOME, {"confirmation_ok": True}, client_id
    )


async def move(request: Request) -> Response:
    """``POST /robots/{id}/end-effector/move``: the opening, and optionally the force."""
    robot_id = require_robot(request)
    client_id = _checked(request, robot_id)
    body = await parse_body(request, models.GripperMove, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    params = {"opening_permille": body.opening_permille, "force_percent": body.force_percent}
    return _submit(request, robot_id, CommandKind.GRIPPER_MOVE, params, client_id)


async def force(request: Request) -> Response:
    """``PUT /robots/{id}/end-effector/force``: the force of the next closing."""
    robot_id = require_robot(request)
    client_id = _checked(request, robot_id)
    body = await parse_body(request, models.GripperForce, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    return _submit(
        request,
        robot_id,
        CommandKind.GRIPPER_SET_FORCE,
        {"force_percent": body.force_percent},
        client_id,
    )
