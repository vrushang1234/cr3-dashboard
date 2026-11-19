"""T2.4: the OpenAPI document, `export_schema --check`, and a literal list of every route."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from backend.api import export_schema
from backend.api.schema import ROUTE_PHASE, build_openapi, schema_bytes, schema_sha256
from backend.api.schema import ROUTES as PRODUCT_ROUTES

ROOT = Path(__file__).resolve().parents[3]
P = "/api/v1"

# api.md 4 and 11, transcribed: (phase, method, path, success status, request model, lock)
ROUTES: list[tuple[int, str, str, int, str | None, bool]] = [
    (1, "GET", "/health", 200, None, False),
    (1, "GET", "/bootstrap", 200, None, False),
    (1, "GET", "/robots", 200, None, False),
    (1, "GET", "/robots/{id}", 200, None, False),
    (1, "GET", "/robots/{id}/state", 200, None, False),
    (1, "POST", "/robots/{id}/alarms/refresh", 202, None, False),
    (1, "GET", "/robots/{id}/recordings", 200, None, False),
    (1, "POST", "/robots/{id}/recordings", 201, "StartRecording", False),
    (1, "POST", "/robots/{id}/recordings/stop", 200, None, False),
    (1, "DELETE", "/robots/{id}/recordings/{name}", 204, None, False),
    (1, "GET", "/diagnostics", 200, None, False),
    (1, "POST", "/diagnostics", 201, "DiagnosticsRequest", False),
    (1, "GET", "/selftest", 200, None, False),
    (1, "POST", "/selftest", 202, "SelfTestRequest", False),
    (1, "GET", "/config", 200, None, False),
    (2, "POST", "/stop", 200, "StopRequest", False),
    (2, "POST", "/robots/{id}/clear-stop", 202, None, True),
    (2, "POST", "/robots/{id}/confirmations", 201, "ConfirmationRequest", True),
    (2, "POST", "/robots/{id}/power-on", 202, None, True),
    (2, "POST", "/robots/{id}/enable", 202, "Confirmed", True),
    (2, "POST", "/robots/{id}/disable", 202, None, True),
    (2, "POST", "/robots/{id}/clear-errors", 202, None, True),
    (2, "PUT", "/robots/{id}/speed", 200, "SpeedRequest", True),
    (2, "POST", "/robots/{id}/external-control/acknowledge", 202, None, True),
    (2, "PUT", "/robots/{id}/config/payload", 200, "PayloadInfo", True),
    (3, "POST", "/robots/{id}/plans", 202, "PlanRequest", True),
    (3, "GET", "/robots/{id}/plans/{plan_id}", 200, None, False),
    (3, "DELETE", "/robots/{id}/plans/{plan_id}", 204, None, True),
    (3, "PUT", "/robots/{id}/config/joint-limits", 200, "JointLimitsRequest", True),
    (4, "GET", "/robots/{id}/points", 200, None, False),
    (4, "POST", "/robots/{id}/points", 201, "PointCreate", True),
    (4, "PATCH", "/robots/{id}/points/{point_id}", 200, "PointUpdate", True),
    (4, "DELETE", "/robots/{id}/points/{point_id}", 204, None, True),
    (4, "POST", "/robots/{id}/drag/start", 202, "Confirmed", True),
    (4, "POST", "/robots/{id}/drag/stop", 202, None, True),
    (4, "POST", "/robots/{id}/end-effector/connect", 202, None, True),
    (4, "POST", "/robots/{id}/end-effector/home", 202, "Confirmed", True),
    (4, "POST", "/robots/{id}/end-effector/move", 202, "GripperMove", True),
    (4, "PUT", "/robots/{id}/end-effector/force", 202, "GripperForce", True),
]
SIM_ROUTE = ("POST", "/sim/{id}/control", 200, "SimControl")

ERROR_CODES = {
    "invalid_request",
    "token_missing",
    "token_invalid",
    "bad_host",
    "bad_origin",
    "build_mismatch",
    "not_found",
    "unknown_robot",
    "not_implemented",
    "shutting_down",
    "not_lock_holder",
    "lock_held",
    "halt_failed",
    "phase_locked",
    "state_refused",
    "busy",
    "dashboard_down",
    "feedback_not_fresh",
    "not_at_rest",
    "not_ready",
    "not_latched",
    "stop_in_progress",
    "not_external",
    "limits_not_configured",
    "no_end_effector",
    "end_effector_down",
    "not_homed",
    "confirmation_void",
    "plan_void",
    "late",
    "not_synced",
    "motion_active",
    "bad_message",
    "already_recording",
    "not_recording",
    "disk_low",
    "selftest_running",
    "storage_error",
    "internal",
}
UNIONS = [
    "TelemetryClientMessage",
    "TelemetryServerMessage",
    "ControlClientMessage",
    "ControlServerMessage",
]


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    return build_openapi()


def operation(document: dict[str, Any], method: str, path: str) -> dict[str, Any]:
    paths = document["paths"]
    for candidate in (f"{P}{path}", path):
        if candidate in paths and method.lower() in paths[candidate]:
            result: dict[str, Any] = paths[candidate][method.lower()]
            return result
    raise AssertionError(f"{method} {path} is not in the document")


def test_every_route_of_api_md_4_is_in_the_document(document: dict[str, Any]) -> None:
    for _phase, method, path, status, request, _lock in ROUTES:
        op = operation(document, method, path)
        assert str(status) in op["responses"], (method, path)
        if request is not None:
            body = json.dumps(op.get("requestBody", {}))
            assert request in body, (method, path, request)
        else:
            assert "requestBody" not in op, (method, path)


def test_the_route_table_is_exactly_the_literal_list() -> None:
    expected = {(m, f"{P}{path}"): phase for phase, m, path, *_ in ROUTES}
    expected[(SIM_ROUTE[0], f"{P}{SIM_ROUTE[1]}")] = 1  # the simulator route is Phase 1 (ruling)
    assert dict(ROUTE_PHASE) == expected
    assert len(ROUTE_PHASE) == 40


def test_nothing_else_is_in_the_document(document: dict[str, Any]) -> None:
    found = {
        (method.upper(), path)
        for path, item in document["paths"].items()
        for method in item
        if method in ("get", "post", "put", "patch", "delete")
    }
    assert found == set(ROUTE_PHASE)


@pytest.mark.parametrize("route", ROUTES, ids=[f"{r[1]} {r[2]}" for r in ROUTES])
def test_errors_use_error_response(document: dict[str, Any], route: tuple[Any, ...]) -> None:
    op = operation(document, route[1], route[2])
    error_statuses = [
        s for s in op["responses"] if s in ("4XX", "5XX") or (s.isdigit() and int(s) >= 400)
    ]
    assert {"4XX", "5XX"} <= set(error_statuses) or len(error_statuses) >= 2
    for status in error_statuses:
        assert "ErrorResponse" in json.dumps(op["responses"][status]), (route[1:3], status)


def test_success_responses_name_their_models(document: dict[str, Any]) -> None:
    for model, method, path in [
        ("Health", "GET", "/health"),
        ("Bootstrap", "GET", "/bootstrap"),
        ("RobotDescriptor", "GET", "/robots/{id}"),
        ("RobotState", "GET", "/robots/{id}/state"),
        ("RecordingList", "GET", "/robots/{id}/recordings"),
        ("RecordingInfo", "POST", "/robots/{id}/recordings"),
        ("SelfTestStatus", "GET", "/selftest"),
        ("StopResponse", "POST", "/stop"),
        ("Confirmation", "POST", "/robots/{id}/confirmations"),
        ("OperationAccepted", "POST", "/robots/{id}/enable"),
        ("SpeedSetting", "PUT", "/robots/{id}/speed"),
        ("ConfigChange", "PUT", "/robots/{id}/config/payload"),
        ("Point", "POST", "/robots/{id}/points"),
        ("Accepted", "POST", "/robots/{id}/end-effector/connect"),
    ]:
        assert model in json.dumps(operation(document, method, path)["responses"]), (method, path)


def test_t6_3_the_connect_gripper_route(document: dict[str, Any]) -> None:
    """M6 section 5: one route is added, phase 4, no body, 202 Accepted (ruling 117(a))."""
    path = f"{P}/robots/{{id}}/end-effector/connect"
    assert ROUTE_PHASE[("POST", path)] == 4
    op = operation(document, "POST", "/robots/{id}/end-effector/connect")
    assert "requestBody" not in op
    assert "202" in op["responses"]
    assert "Accepted" in json.dumps(op["responses"]["202"])
    assert "OperationAccepted" not in json.dumps(op["responses"]["202"])
    for status in ("4XX", "5XX"):
        assert "ErrorResponse" in json.dumps(op["responses"][status])
    for name, method in (("home", "POST"), ("move", "POST"), ("force", "PUT")):
        assert (method, f"{P}/robots/{{id}}/end-effector/{name}") in ROUTE_PHASE


def test_t6_3_the_lock_flag_of_every_route_is_as_api_md_4_says() -> None:
    declared = {(r.method, r.path): r for r in PRODUCT_ROUTES}
    for phase, method, path, status, request, lock in ROUTES:
        route = declared[(method, path)]
        assert (route.phase, route.status, route.lock, route.request) == (
            phase,
            status,
            lock,
            request,
        ), (method, path)


def test_the_simulator_route(document: dict[str, Any]) -> None:
    op = operation(document, "POST", SIM_ROUTE[1])
    assert "SimControl" in json.dumps(op["requestBody"])
    assert "SimResult" in json.dumps(op["responses"]["200"])


@pytest.mark.parametrize("union", UNIONS)
def test_the_websocket_unions_are_in_components(document: dict[str, Any], union: str) -> None:
    schemas = document["components"]["schemas"]
    assert union in schemas, sorted(schemas)
    body = schemas[union]
    variants = body.get("oneOf") or body.get("anyOf")
    assert variants
    assert len(variants) >= 2
    assert body["discriminator"]["propertyName"] == "type"


def test_event_is_discriminated_on_kind(document: dict[str, Any]) -> None:
    body = document["components"]["schemas"]["Event"]
    assert body["discriminator"]["propertyName"] == "kind"
    assert len(body.get("oneOf") or body.get("anyOf")) >= 19  # nineteen event kinds (ruling)


def test_error_code_is_exactly_the_codes_of_api_md_2(document: dict[str, Any]) -> None:
    codes = set(document["components"]["schemas"]["ErrorCode"]["enum"])
    # `at_limit` and `calibration_inconsistent` were added with Phase 3 (BOARD.md rulings 61 and
    # 69); api.md 2 lists them in the same row as the other guards.
    assert codes - {"at_limit", "calibration_inconsistent"} == ERROR_CODES, codes ^ ERROR_CODES
    assert {"at_limit", "calibration_inconsistent"} <= codes


def test_request_models_reject_unknown_fields(document: dict[str, Any]) -> None:
    schemas = document["components"]["schemas"]
    for name in (
        "StartRecording",
        "DiagnosticsRequest",
        "SelfTestRequest",
        "StopRequest",
        "SpeedRequest",
        "Confirmed",
    ):
        assert schemas[name].get("additionalProperties") is False, name


def test_schema_bytes_are_stable_and_json() -> None:
    first = schema_bytes()
    assert first == schema_bytes()
    assert json.loads(first)["paths"]
    assert schema_sha256() == hashlib.sha256(first).hexdigest()
    assert first.isascii()
    assert b"\r" not in first
    assert first.endswith(b"\n")


def test_schema_bytes_are_identical_across_runs_and_hash_seeds() -> None:
    code = "from backend.api.schema import schema_sha256; print(schema_sha256())"
    outputs = set()
    for seed in ("0", "1", "12345"):
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env={"PYTHONHASHSEED": seed, "PYTHONPATH": str(ROOT), "PATH": ""},
            capture_output=True,
            text=True,
            check=True,
        )
        outputs.add(result.stdout.strip())
    assert outputs == {schema_sha256()}


def test_the_committed_file_is_current() -> None:
    assert (ROOT / "backend/api/openapi.json").read_bytes() == schema_bytes()
    assert export_schema.main(["--check"]) == 0


def test_check_fails_after_a_change(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stale = tmp_path / "openapi.json"
    stale.write_bytes(schema_bytes() + b" ")
    monkeypatch.setattr(export_schema, "OPENAPI_PATH", stale)
    assert export_schema.main(["--check"]) == 1
    assert stale.read_bytes().endswith(b" ")  # --check never rewrites


def test_the_module_runs_as_a_command() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "backend.api.export_schema", "--check"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
