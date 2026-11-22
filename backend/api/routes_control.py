"""Phase 2 routes (``api.md`` 4): Stop, confirmations, power, enable, disable, errors, speed;
and the Phase 4 drag routes (M6 section 9.2), built as Enable and Disable are.

The order of checks is ``session.md`` 1. Checks 1 to 3 are the middleware's; each handler then
does 4 (the robot exists), 6 (the control lock), 7 (the confirmation token) and passes the
command to the core for 8. ``POST /stop`` skips 4 to 8: it is accepted from any client.

Nothing here blocks the event loop on robot or file work: a command is only admitted (never
waited for), and the one file write (the payload) runs on a worker thread.
"""

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Final

import yaml
from fastapi import Request
from pydantic import BaseModel, ConfigDict, ValidationError
from starlette.responses import Response

from backend.api import models
from backend.api.middleware import ApiError, invalid_request
from backend.api.routes_server import (
    context_of,
    json_response,
    parse_body,
    phase_locked_error,
    refusal_error,
    require_robot,
)
from backend.core.config import Config, RobotConfig, config_to_json
from backend.core.drivers import Command, CommandResult
from backend.core.errors import StorageError
from backend.core.state_machine import CommandKind
from backend.core.storage import backup_file, write_atomic
from backend.session.control_lock import LockChange
from backend.session.tokens import Binding, confirmation_message, params_digest

if TYPE_CHECKING:
    from backend.api.app import WebContext

__all__ = [
    "NoBody",
    "acknowledge_external",
    "check_capability",
    "clear_errors",
    "clear_stop",
    "confirmations",
    "disable",
    "drag_start",
    "drag_stop",
    "enable",
    "power_on",
    "publish_lock_change",
    "put_payload",
    "set_speed",
    "stop",
]

CONFIRMATION_LIFETIME_S: Final = 30.0
CONFIRMATION_ARM_TOLERANCE_DEG: Final = 0.5
POWER_PHASE: Final = 2
PHASE_4: Final = 4
# What each command of this module is locked behind, when not ``power``: capability and phase.
_COMMAND_PHASE: Final[dict[str, tuple[str, int]]] = {
    CommandKind.DRAG_START.value: ("drag", PHASE_4),
    CommandKind.DRAG_STOP.value: ("drag", PHASE_4),
}
# The capability a confirmation action needs (M6 section 9.2); ``enable`` is the Phase 2 one.
_CONFIRMATION_CAPABILITY: Final[dict[str, str]] = {"drag_start": "drag", "gripper_home": "gripper"}
_CLIENT_HEADER: Final = "x-cr3-client"
_EXAMPLE_NAME: Final = "config.example.yaml"
_NS_PER_MS: Final = 1_000_000.0


def publish_lock_change(ctx: WebContext, change: LockChange) -> None:
    """Publish the ``control_lock`` event of a change (``api.md`` 7)."""
    from backend.session.clients import ClientRegistry  # noqa: PLC0415 - avoids a cycle at import

    holder = change.holder_client_id
    holder_label = None if holder is None else ClientRegistry.label(holder)
    text = {
        "automatic": f"Control of {change.robot_id} went to {holder_label}.",
        "requested": f"Control of {change.robot_id} went to {holder_label}.",
        "take_over": f"{holder_label} took over control of {change.robot_id}.",
        "released": f"Control of {change.robot_id} was released.",
        "expired": f"Control of {change.robot_id} was freed after its holder left.",
    }[change.how]
    ctx.runtime.registry.events.publish(
        kind="control_lock",
        robot_id=change.robot_id,
        message=text,
        data={
            "holder_client_id": None,  # a client id is never sent to another client
            "holder_label": holder_label,
            "previous_client_id": None,
            "how": change.how,
        },
    )


# --------------------------------------------------------------------------- shared checks


def _client_id(request: Request) -> str | None:
    return request.headers.get(_CLIENT_HEADER)


def capability_error(code: str, robot_id: str, request: Request) -> ApiError:
    """The error for a lock request on a robot without the ``power`` capability."""
    if code == "phase_locked":
        return phase_locked_error(request, robot_id, "power", POWER_PHASE)
    if code == "not_implemented":
        return ApiError(
            "not_implemented",
            f"This function arrives with Phase {POWER_PHASE}.",
            robot_id=robot_id,
            details={"phase": POWER_PHASE},
        )
    return ApiError(code, "The control lock is not available for this robot.", robot_id=robot_id)


def require_lock(request: Request, robot_id: str) -> str:
    """Check 6 of ``session.md`` 1. Returns the caller's client id.

    A robot with no lock refuses with the capability's reason; otherwise the caller must hold
    the lock and have an open, time-synced control connection, else ``403 not_lock_holder``.
    """
    ctx = context_of(request)
    client_id = _client_id(request)
    if not client_id:
        raise invalid_request(
            [{"loc": ("header", "X-CR3-Client"), "msg": "this header is required on this route"}],
            robot_id=robot_id,
        )
    view = ctx.locks.view(robot_id)
    if not view.available:
        reason = ctx.runtime.descriptors[robot_id].capabilities
        code = next(
            (item.reason for item in reason if item.name == "power" and item.reason is not None),
            "phase_locked",
        )
        raise capability_error(code, robot_id, request)
    if not ctx.control.holds(robot_id, client_id):
        raise ApiError(
            "not_lock_holder",
            "Another browser tab holds control of this robot.",
            robot_id=robot_id,
            details={"holder_client_id": None, "holder_label": view.holder_label},
        )
    return client_id


def check_capability(
    ctx: WebContext, request: Request, robot_id: str, capability: str, phase: int
) -> None:
    """Refuse ``phase_locked`` before the body or the store is read, so that the answer for a
    locked robot depends on nothing else (rulings 117(f), 126(a), 129(h)). The core's admission
    decides everything else."""
    for item in ctx.runtime.descriptors[robot_id].capabilities:
        if item.name == capability and not item.available and item.reason == "phase_locked":
            raise phase_locked_error(request, robot_id, capability, phase)


class NoBody(BaseModel):
    """The body of a route that takes none: none, or ``{}``; anything else is ``422``."""

    model_config = ConfigDict(extra="forbid", strict=True)


def _refused(request: Request, robot_id: str, result: CommandResult, command: str) -> ApiError:
    """The error for a command the core refused (check 8). ``phase_locked`` and
    ``not_implemented`` name the capability and phase of the command that was refused."""
    capability, phase = _COMMAND_PHASE.get(command, ("power", POWER_PHASE))
    if result.code == "phase_locked":
        return phase_locked_error(request, robot_id, capability, phase)
    error = refusal_error(result.code, robot_id=robot_id, state=result.state.value, command=command)
    if result.code == "busy" and (result.data or {}).get("operation") == "gripper_connect":
        # BOARD.md rulings 130(b) and 134: busy because a Connect gripper is in progress.
        error.details["operation"] = "gripper_connect"
        error.message = "The gripper is connecting. Try again when it has finished."
    elif result.code == "busy":
        operation = context_of(request).runtime.registry.snapshot(robot_id).control.operation
        error.details["operation"] = None if operation is None else operation.kind
    elif result.code == "not_implemented":
        error.message = f"This function arrives with Phase {phase}."
        error.details = {"phase": phase}
    elif result.code == "at_limit" and command == CommandKind.DRAG_START.value:
        # gripper.md 11.1: the joint outside its soft range (api.md 2: ``details`` holds it).
        joint = (result.data or {}).get("joint")
        error.message = (
            f"Joint {joint} is outside its limit margin. Jog it inward before turning on drag mode."
        )
        error.details["joint"] = joint
    return error


def _submit(
    request: Request,
    robot_id: str,
    kind: CommandKind,
    params: dict[str, Any],
    client_id: str | None,
) -> CommandResult:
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
    return result


def _robot_config(ctx: WebContext, robot_id: str) -> RobotConfig:
    return next(robot for robot in ctx.runtime.config.robots if robot.id == robot_id)


def _binding(ctx: WebContext, robot_id: str, client_id: str, action: str) -> Binding:
    """What a confirmation is bound to, or compared with: ``session.md`` 7 and M4 section 6."""
    snapshot = ctx.runtime.registry.snapshot(robot_id)
    feedback = snapshot.feedback
    joints = () if feedback is None else tuple(float(v) for v in feedback.packet.q_actual_deg)
    params: dict[str, Any] = {}
    if action == "enable":
        payload = _robot_config(ctx, robot_id).payload
        params = {"mass_kg": payload.mass_kg, "center_mm": list(payload.center_mm)}
    return Binding(
        robot_id=robot_id,
        client_id=client_id,
        action=action,
        params_digest=params_digest(params),
        session_epoch=snapshot.control.session_epoch,
        joints_deg=joints,
    )


# --------------------------------------------------------------------------- Stop


_STOP_REASON_MAX: Final = 200

_log = logging.getLogger("cr3.api.control")


async def _lenient_reason(request: Request) -> str | None:
    """The ``reason`` of a Stop body, or None. Never fails: Stop does not validate its body."""
    try:
        data = json.loads(await request.body())
    except Exception:  # noqa: BLE001 - an unreadable body still stops
        return None
    reason = data.get("reason") if isinstance(data, dict) else None
    return reason[:_STOP_REASON_MAX] if isinstance(reason, str) else None


async def stop(request: Request) -> Response:
    """``POST /stop``: latch Stop on every robot with ``power``. Never refused: no lock, no state
    or capability check; a robot without ``power`` has no latch and is listed with ``latched``
    and ``sent_to_robot`` false (BOARD.md ruling 167).

    The latch is set before the body is read, so a body that is slow to arrive cannot delay it;
    the reason is recorded in the server log once the body has arrived (BOARD.md, rulings after
    the second Phase 2 review, ruling 20).
    """
    ctx = context_of(request)
    client_id = _client_id(request)
    results = ctx.runtime.registry.stop_all(client_id=client_id, reason=None)
    reason = await _lenient_reason(request)  # whatever the body holds, the latch is already set
    if reason:
        _log.info(
            "Stop reason given by the client: %s",
            ascii(reason),
            extra={"data": {"robot_ids": [item.robot_id for item in results]}},
        )
    return json_response(
        models.StopResponse(
            robots=[
                models.StopRobotResult(
                    robot_id=item.robot_id,
                    latched=item.latched,
                    state=item.state.value,
                    sent_to_robot=item.sent_to_robot,
                )
                for item in results
            ]
        )
    )


async def clear_stop(request: Request) -> Response:
    """``POST /robots/{id}/clear-stop``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    _submit(request, robot_id, CommandKind.CLEAR_STOP, {}, client_id)
    return json_response(models.Accepted(accepted=True), 202)


# --------------------------------------------------------------------------- confirmations


async def confirmations(request: Request) -> Response:
    """``POST /robots/{id}/confirmations``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    body = await parse_body(request, models.ConfirmationRequest, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    action = body.action
    ctx = context_of(request)
    capability = _CONFIRMATION_CAPABILITY.get(action)
    if capability is not None:
        _require_capability(request, robot_id, capability, action)
    token = ctx.tokens.issue(
        _binding(ctx, robot_id, client_id, action),
        lifetime_s=CONFIRMATION_LIFETIME_S,
        now_ns=time.perf_counter_ns(),
    )
    message = confirmation_message(action, payload=_robot_config(ctx, robot_id).payload)
    return json_response(
        models.Confirmation(
            token=token,
            action=action,
            message=message,
            expires_in_s=CONFIRMATION_LIFETIME_S,
        ),
        201,
    )


def _require_capability(request: Request, robot_id: str, capability: str, action: str) -> None:
    """Refuse a confirmation with the reason of its capability when that is not available
    (M6 section 9.2). Phase 4 capabilities only."""
    ctx = context_of(request)
    status = next(
        (
            item
            for item in ctx.runtime.descriptors[robot_id].capabilities
            if item.name == capability
        ),
        None,
    )
    if status is not None and status.available:
        return
    reason = "phase_locked" if status is None or status.reason is None else status.reason
    if reason == "phase_locked":
        raise phase_locked_error(request, robot_id, capability, PHASE_4)
    if reason == "not_implemented":
        raise ApiError(
            "not_implemented",
            f"This function arrives with Phase {PHASE_4}.",
            robot_id=robot_id,
            details={"phase": PHASE_4},
        )
    state = ctx.runtime.registry.snapshot(robot_id).state.value
    error = refusal_error(reason, robot_id=robot_id, state=state, command=action)
    error.message = status.message if status is not None and status.message else error.message
    raise error


# --------------------------------------------------------------------------- operations


def _accepted_operation(result: CommandResult, kind: str) -> Response:
    return json_response(
        models.OperationAccepted(operation_id=result.operation_id or "", kind=kind), 202
    )


async def power_on(request: Request) -> Response:
    """``POST /robots/{id}/power-on``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    result = _submit(request, robot_id, CommandKind.POWER_ON, {}, client_id)
    return _accepted_operation(result, "power_on")


async def enable(request: Request) -> Response:
    """``POST /robots/{id}/enable``: redeem the confirmation, then submit."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    body = await parse_body(request, models.Confirmed, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    ctx = context_of(request)
    reason = ctx.tokens.redeem(
        body.confirm_token,
        _binding(ctx, robot_id, client_id, "enable"),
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
    result = _submit(request, robot_id, CommandKind.ENABLE, {"confirmation_ok": True}, client_id)
    return _accepted_operation(result, "enable")


async def drag_start(request: Request) -> Response:
    """``POST /robots/{id}/drag/start``: redeem the ``drag_start`` confirmation, then submit.
    The phase lock is checked before the body (ruling 129(h)), the control lock again after it
    (ruling 129(c))."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    ctx = context_of(request)
    check_capability(ctx, request, robot_id, "drag", PHASE_4)
    body = await parse_body(request, models.Confirmed, robot_id=robot_id)
    client_id = require_lock(request, robot_id)
    reason = ctx.tokens.redeem(
        body.confirm_token,
        _binding(ctx, robot_id, client_id, "drag_start"),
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
    result = _submit(
        request, robot_id, CommandKind.DRAG_START, {"confirmation_ok": True}, client_id
    )
    return _accepted_operation(result, "drag_start")


async def drag_stop(request: Request) -> Response:
    """``POST /robots/{id}/drag/stop``: no body (or ``{}``). The phase lock is checked before the
    body (ruling 129(h)), the control lock again after it (ruling 129(c))."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    check_capability(context_of(request), request, robot_id, "drag", PHASE_4)
    await parse_body(request, NoBody, robot_id=robot_id)
    client_id = require_lock(request, robot_id)
    result = _submit(request, robot_id, CommandKind.DRAG_STOP, {}, client_id)
    return _accepted_operation(result, "drag_stop")


async def disable(request: Request) -> Response:
    """``POST /robots/{id}/disable``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    result = _submit(request, robot_id, CommandKind.DISABLE, {}, client_id)
    return _accepted_operation(result, "disable")


async def clear_errors(request: Request) -> Response:
    """``POST /robots/{id}/clear-errors``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    result = _submit(request, robot_id, CommandKind.CLEAR_ERROR, {}, client_id)
    return _accepted_operation(result, "clear_error")


async def acknowledge_external(request: Request) -> Response:
    """``POST /robots/{id}/external-control/acknowledge``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    _submit(request, robot_id, CommandKind.ACKNOWLEDGE_EXTERNAL, {}, client_id)
    return json_response(models.Accepted(accepted=True), 202)


async def set_speed(request: Request) -> Response:
    """``PUT /robots/{id}/speed``."""
    robot_id = require_robot(request)
    client_id = require_lock(request, robot_id)
    body = await parse_body(request, models.SpeedRequest, robot_id=robot_id)
    client_id = require_lock(request, robot_id)  # again, after the body (ruling 129(c))
    result = _submit(
        request, robot_id, CommandKind.SET_SPEED, {"fraction": body.fraction}, client_id
    )
    stored = (result.data or {}).get("fraction", body.fraction)
    fraction = float(stored)
    descriptor = context_of(request).runtime.descriptors[robot_id]
    return json_response(
        models.SpeedSetting(
            fraction=fraction,
            joint_speed_deg_s=fraction * descriptor.joint_speed_cap_deg_s,
            tool_speed_mm_s=fraction * descriptor.tool_speed_cap_mm_s,
        )
    )


# --------------------------------------------------------------------------- payload


def _config_target(config_path: Path) -> Path:
    """The file to write. The tracked example is never overwritten: a server started with
    ``--sim`` and no ``config.yaml`` reads the example; saves go to ``config.yaml`` beside it."""
    if config_path.name == _EXAMPLE_NAME:
        return config_path.with_name("config.yaml")
    return config_path


def _save_payload(
    config_path: Path, data_dir: Path, robot_id: str, payload: models.PayloadInfo
) -> str | None:
    """Rewrite the configuration file with a new payload (``core.md`` 2.4 and 9). Runs on a worker
    thread. Raises ``ApiError`` for a value the configuration rejects, ``StorageError`` for a
    file problem."""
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
    entry["payload"] = {"mass_kg": payload.mass_kg, "center_mm": list(payload.center_mm)}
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


async def put_payload(request: Request) -> Response:
    """``PUT /robots/{id}/config/payload``: save; it takes effect at the next start."""
    robot_id = require_robot(request)
    require_lock(request, robot_id)
    body = await parse_body(request, models.PayloadInfo, robot_id=robot_id)
    ctx = context_of(request)
    options = ctx.runtime.options
    async with ctx.config_lock:
        require_lock(request, robot_id)  # again, just before the write (ruling 129(c))
        try:
            backup_path = await asyncio.to_thread(
                _save_payload, options.config_path, options.data_dir, robot_id, body
            )
        except StorageError as exc:
            raise ApiError(
                "storage_error", str(exc), robot_id=robot_id, details={"path": str(exc.path)}
            ) from None
    ctx.runtime.restart_pending = True
    ctx.runtime.registry.events.publish(
        kind="config",
        robot_id=robot_id,
        message="The payload was saved. It takes effect at the next server start.",
        data={"what": "saved", "section": "payload", "backup_path": backup_path},
    )
    return json_response(
        models.ConfigChange(saved=True, restart_required=True, backup_path=backup_path)
    )
