"""The OpenAPI 3.1 document of ``api.md`` 10, built from the models without a runtime.

Nothing here starts a server, opens a socket or imports thread code. The output is a pure
function of ``backend.api.models`` and the route table below, so it is identical on every
platform and from run to run.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final, get_args

from pydantic import BaseModel, TypeAdapter
from pydantic.json_schema import models_json_schema

from backend.api import models

__all__ = [
    "ROUTES",
    "ROUTE_PHASE",
    "Route",
    "build_openapi",
    "schema_bytes",
    "schema_sha256",
]

API_PREFIX: Final = "/api/v1"
_REF: Final = "#/components/schemas/"
_REF_TEMPLATE: Final = _REF + "{model}"

# The WebSocket unions and Event (api.md 10) plus PlanRequest, which a route takes as its body.
_UNIONS: Final[Mapping[str, Any]] = {
    "ControlClientMessage": models.ControlClientMessage,
    "ControlServerMessage": models.ControlServerMessage,
    "Event": models.Event,
    "PlanRequest": models.PlanRequest,
    "TelemetryClientMessage": models.TelemetryClientMessage,
    "TelemetryServerMessage": models.TelemetryServerMessage,
}


@dataclass(frozen=True, slots=True)
class Route:
    """One REST route of ``api.md`` 4 or 11. Paths are relative to ``/api/v1``."""

    phase: int
    method: str
    path: str
    summary: str
    lock: bool = False
    request: str | None = None  # a component name
    status: int = 200
    response: str | None = None  # a component name
    response_list: bool = False  # the response is a list of `response`
    sim_only: bool = False
    public: bool = False  # no token needed


ROUTES: Final[tuple[Route, ...]] = (
    Route(1, "GET", "/health", "Server health", response="Health", public=True),
    Route(1, "GET", "/bootstrap", "Everything the UI needs at page load", response="Bootstrap"),
    Route(1, "GET", "/robots", "List robots", response="RobotDescriptor", response_list=True),
    Route(1, "GET", "/robots/{id}", "One robot", response="RobotDescriptor"),
    Route(1, "GET", "/robots/{id}/state", "Latest robot state", response="RobotState"),
    Route(
        1,
        "POST",
        "/robots/{id}/alarms/refresh",
        "Refresh the alarm list",
        status=202,
        response="Accepted",
    ),
    Route(1, "GET", "/robots/{id}/recordings", "List recordings", response="RecordingList"),
    Route(
        1,
        "POST",
        "/robots/{id}/recordings",
        "Start a recording",
        request="StartRecording",
        status=201,
        response="RecordingInfo",
    ),
    Route(
        1, "POST", "/robots/{id}/recordings/stop", "Stop the recording", response="RecordingInfo"
    ),
    Route(1, "DELETE", "/robots/{id}/recordings/{name}", "Delete a recording", status=204),
    Route(
        1,
        "GET",
        "/diagnostics",
        "List diagnostics files",
        response="StoredFile",
        response_list=True,
    ),
    Route(
        1,
        "POST",
        "/diagnostics",
        "Write a diagnostics file",
        request="DiagnosticsRequest",
        status=201,
        response="StoredFile",
    ),
    Route(1, "GET", "/selftest", "Self-test status", response="SelfTestStatus"),
    Route(
        1,
        "POST",
        "/selftest",
        "Start the self-test",
        request="SelfTestRequest",
        status=202,
        response="SelfTestStatus",
    ),
    Route(1, "GET", "/config", "The configuration in use", response="ConfigView"),
    Route(2, "POST", "/stop", "Stop every robot", request="StopRequest", response="StopResponse"),
    Route(
        2,
        "POST",
        "/robots/{id}/clear-stop",
        "Clear the stop latch",
        lock=True,
        status=202,
        response="Accepted",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/confirmations",
        "Ask for a confirmation token",
        lock=True,
        request="ConfirmationRequest",
        status=201,
        response="Confirmation",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/power-on",
        "Power on",
        lock=True,
        status=202,
        response="OperationAccepted",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/enable",
        "Enable",
        lock=True,
        request="Confirmed",
        status=202,
        response="OperationAccepted",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/disable",
        "Disable",
        lock=True,
        status=202,
        response="OperationAccepted",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/clear-errors",
        "Clear errors",
        lock=True,
        status=202,
        response="OperationAccepted",
    ),
    Route(
        2,
        "PUT",
        "/robots/{id}/speed",
        "Set the speed fraction",
        lock=True,
        request="SpeedRequest",
        response="SpeedSetting",
    ),
    Route(
        2,
        "POST",
        "/robots/{id}/external-control/acknowledge",
        "Acknowledge external control",
        lock=True,
        status=202,
        response="Accepted",
    ),
    Route(
        2,
        "PUT",
        "/robots/{id}/config/payload",
        "Store the payload",
        lock=True,
        request="PayloadInfo",
        response="ConfigChange",
    ),
    Route(
        3,
        "POST",
        "/robots/{id}/plans",
        "Plan a motion",
        lock=True,
        request="PlanRequest",
        status=202,
        response="Plan",
    ),
    Route(3, "GET", "/robots/{id}/plans/{plan_id}", "One plan", response="Plan"),
    Route(3, "DELETE", "/robots/{id}/plans/{plan_id}", "Discard a plan", lock=True, status=204),
    Route(
        3,
        "PUT",
        "/robots/{id}/config/joint-limits",
        "Store the joint limits",
        lock=True,
        request="JointLimitsRequest",
        response="ConfigChange",
    ),
    Route(4, "GET", "/robots/{id}/points", "List points", response="Point", response_list=True),
    Route(
        4,
        "POST",
        "/robots/{id}/points",
        "Teach a point",
        lock=True,
        request="PointCreate",
        status=201,
        response="Point",
    ),
    Route(
        4,
        "PATCH",
        "/robots/{id}/points/{point_id}",
        "Rename or reteach a point",
        lock=True,
        request="PointUpdate",
        response="Point",
    ),
    Route(4, "DELETE", "/robots/{id}/points/{point_id}", "Delete a point", lock=True, status=204),
    Route(
        4,
        "POST",
        "/robots/{id}/drag/start",
        "Start drag mode",
        lock=True,
        request="Confirmed",
        status=202,
        response="OperationAccepted",
    ),
    Route(
        4,
        "POST",
        "/robots/{id}/drag/stop",
        "Stop drag mode",
        lock=True,
        status=202,
        response="OperationAccepted",
    ),
    Route(
        4,
        "POST",
        "/robots/{id}/end-effector/connect",
        "Connect the gripper",
        lock=True,
        status=202,
        response="Accepted",
    ),
    Route(
        4,
        "POST",
        "/robots/{id}/end-effector/home",
        "Home the gripper",
        lock=True,
        request="Confirmed",
        status=202,
        response="Accepted",
    ),
    Route(
        4,
        "POST",
        "/robots/{id}/end-effector/move",
        "Move the gripper",
        lock=True,
        request="GripperMove",
        status=202,
        response="Accepted",
    ),
    Route(
        4,
        "PUT",
        "/robots/{id}/end-effector/force",
        "Set the gripper force",
        lock=True,
        request="GripperForce",
        status=202,
        response="Accepted",
    ),
    # api.md 11. The simulator route is declared with phase 1 (the phase it is first used in); the
    # specification gives it none.
    Route(
        1,
        "POST",
        "/sim/{id}/control",
        "Control the fake robot",
        request="SimControl",
        response="SimResult",
        sim_only=True,
    ),
)

ROUTE_PHASE: Final[Mapping[tuple[str, str], int]] = {
    (r.method, API_PREFIX + r.path): r.phase for r in ROUTES
}

_PATH_PARAMS: Final[Mapping[str, str]] = {
    "id": "Robot id.",
    "name": "Recording file name.",
    "plan_id": "Plan id.",
    "point_id": "Point id.",
}

_HEADERS: Final[Mapping[str, tuple[str, str]]] = {
    "CR3Token": ("X-CR3-Token", "The per-start token."),
    "CR3Client": ("X-CR3-Client", "The client_id of the tab; required on routes marked lock."),
    "CR3Build": ("X-CR3-Build", "The UI build id; optional for other clients."),
}


def _ref(name: str) -> dict[str, str]:
    return {"$ref": _REF + name}


def _component_schemas() -> dict[str, Any]:
    """Every model of ``models.__all__`` and the named unions, as JSON Schema components."""
    classes: dict[str, type[BaseModel]] = {}
    for name in models.__all__:
        obj = getattr(models, name)
        if isinstance(obj, type) and issubclass(obj, BaseModel) and obj is not models.EventBase:
            classes[name] = obj
    inputs: list[Any] = [(cls, "validation") for cls in classes.values()]
    _, definitions = models_json_schema(inputs, ref_template=_REF_TEMPLATE)
    schemas: dict[str, Any] = dict(definitions.get("$defs", {}))
    for name, tp in _UNIONS.items():
        union = TypeAdapter(tp).json_schema(ref_template=_REF_TEMPLATE, mode="validation")
        for def_name, def_schema in union.pop("$defs", {}).items():
            schemas.setdefault(def_name, def_schema)
        schemas[name] = union
    for name, cls in classes.items():
        # `models_json_schema` names a component after its class; keep that as the contract.
        if cls.__name__ not in schemas:  # pragma: no cover - a defect in the models
            raise RuntimeError(f"model {name} missing from the generated schema")
    # The ErrorCode literal lives in components too, so the UI can import it by name.
    schemas["ErrorCode"] = {"type": "string", "enum": list(get_args(models.ErrorCode))}
    return schemas


def _parameters(route: Route) -> list[dict[str, Any]]:
    params: list[dict[str, Any]] = []
    for part in route.path.split("/"):
        if part.startswith("{") and part.endswith("}"):
            key = part[1:-1]
            params.append(
                {
                    "name": key,
                    "in": "path",
                    "required": True,
                    "description": _PATH_PARAMS[key],
                    "schema": {"type": "string"},
                }
            )
    if not route.public:
        params.append({"$ref": "#/components/parameters/CR3Token"})
    if route.lock:
        params.append({"$ref": "#/components/parameters/CR3ClientRequired"})
    else:
        params.append({"$ref": "#/components/parameters/CR3Client"})
    params.append({"$ref": "#/components/parameters/CR3Build"})
    return params


def _operation_id(route: Route) -> str:
    parts = [route.method.lower()]
    for part in route.path.strip("/").split("/"):
        parts.append(part[1:-1] if part.startswith("{") else part.replace("-", "_"))
    return "_".join(parts)


def _operation(route: Route) -> dict[str, Any]:
    error = {
        "description": "An error; the body is an ErrorResponse.",
        "content": {"application/json": {"schema": _ref("ErrorResponse")}},
    }
    success: dict[str, Any] = {"description": "Success."}
    if route.response is not None:
        item = _ref(route.response)
        schema = {"type": "array", "items": item} if route.response_list else item
        success["content"] = {"application/json": {"schema": schema}}
    op: dict[str, Any] = {
        "operationId": _operation_id(route),
        "summary": route.summary,
        "description": f"Phase {route.phase}."
        + (" Requires the control lock." if route.lock else "")
        + (" Registered only with --sim." if route.sim_only else ""),
        "x-phase": route.phase,
        "x-lock": route.lock,
        "parameters": _parameters(route),
        "responses": {str(route.status): success, "4XX": error, "5XX": error},
    }
    if route.request is not None:
        op["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": _ref(route.request)}},
        }
    return op


def build_openapi() -> dict[str, Any]:
    """Return the OpenAPI 3.1 document of ``api.md`` 10 (WebSocket unions included)."""
    paths: dict[str, dict[str, Any]] = {}
    for route in ROUTES:
        paths.setdefault(API_PREFIX + route.path, {})[route.method.lower()] = _operation(route)
    parameters: dict[str, Any] = {}
    for key, (header, text) in _HEADERS.items():
        parameters[key] = {
            "name": header,
            "in": "header",
            "required": key == "CR3Token",
            "description": text,
            "schema": {"type": "string"},
        }
    parameters["CR3ClientRequired"] = {
        **parameters["CR3Client"],
        "required": True,
    }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "CR3 Dashboard API",
            "version": "1",
            "description": "REST and WebSocket contract of docs/architecture/api.md.",
        },
        "paths": paths,
        "components": {"schemas": _component_schemas(), "parameters": parameters},
    }


def schema_bytes() -> bytes:
    """The exact bytes written to ``openapi.json`` (``api.md`` 10)."""
    text = json.dumps(build_openapi(), indent=2, sort_keys=True, ensure_ascii=True) + "\n"
    return text.encode("utf-8")


def schema_sha256() -> str:
    """SHA-256 of :func:`schema_bytes`, as 64 lower-case hexadecimal digits."""
    return hashlib.sha256(schema_bytes()).hexdigest()
