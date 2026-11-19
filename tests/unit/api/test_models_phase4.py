"""T6.18 A1, T6.3 (M6 section 5): the fields Phase 4 adds to the API models, with their defaults,
and the strictness of the Phase 4 request bodies."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import ValidationError

from backend.api import models
from backend.api.schema import build_openapi

V = ValidationError

COMMS_REASONS = [
    "no_master",
    "no_answer",
    "rejected",
    "timeout",
    "write_not_verified",
    "connect_timeout",
    "link_lost",
    "powered_off",
]
END_EFFECTOR_OLD_FIELDS: dict[str, Any] = {
    "comms": "not_connected",
    "homed": None,
    "grasp": None,
    "opening_permille": None,
    "target_permille": None,
    "force_percent": None,
    "age_ms": None,
}
POINT_FIELDS: dict[str, Any] = {
    "point_id": "p",
    "robot_id": "r",
    "name": "n",
    "revision": 1,
    "joints_deg": [0.0] * 6,
    "pose": [0.0] * 6,
    "user_index": 0,
    "tool_index": 0,
    "user_frame": [0.0] * 6,
    "tool_frame": [0.0] * 6,
    "created_utc": "2026-11-20T17:05:00Z",
    "updated_utc": "2026-11-20T17:05:00Z",
    "frames_match": None,
}
MOTION_EVENT_FIELDS: dict[str, Any] = {
    "motion_id": "m",
    "motion_kind": "goto_joint",
    "what": "ended",
    "end_reason": "arrived",
    "client_id": None,
    "stale_feedback": None,
    "release_reason": None,
}


def test_c2_end_effector_state_defaults() -> None:
    state = models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS)
    assert state.reason is None
    assert state.homing is False
    assert state.connecting is False


@pytest.mark.parametrize("reason", COMMS_REASONS)
def test_c2_end_effector_state_reason_takes_the_eight_comms_reasons(reason: str) -> None:
    assert models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS, reason=reason).reason == reason


@pytest.mark.parametrize(
    "reason", ["", "bogus", "no_end", "NO_MASTER", "not_connected", "ok", "failed", 3]
)
def test_c2_end_effector_state_reason_refuses_anything_else(reason: Any) -> None:
    with pytest.raises(V):
        models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS, reason=reason)


def test_c2_end_effector_state_flags() -> None:
    state = models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS, homing=True, connecting=True)
    assert (state.homing, state.connecting) == (True, True)
    with pytest.raises(V):
        models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS, homing=None)
    with pytest.raises(V):
        models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS, connecting=None)


@pytest.mark.parametrize(
    "what",
    [
        "homing",
        "homed",
        "home_failed",
        "moved",
        "object_caught",
        "object_dropped",
        "comms_failed",
        "comms_restored",
        "connecting",
        "disconnected",
    ],
)
def test_c2_end_effector_event_what_and_reason(what: str) -> None:
    state = models.EndEffectorState(**END_EFFECTOR_OLD_FIELDS)
    assert models.EndEffectorEventData(what=what, state=state).reason is None
    for reason in (*COMMS_REASONS, "direction_not_open", "no_end", "direction_mismatch", "comms"):
        assert models.EndEffectorEventData(what=what, state=state, reason=reason).reason == reason
    with pytest.raises(V):
        models.EndEffectorEventData(what="exploded", state=state)


def test_c2_point_inside_limits_defaults_to_null_and_takes_a_boolean() -> None:
    assert models.Point(**POINT_FIELDS).inside_limits is None
    assert models.Point(**POINT_FIELDS, inside_limits=True).inside_limits is True
    assert models.Point(**POINT_FIELDS, inside_limits=False).inside_limits is False
    assert models.Point(**POINT_FIELDS, inside_limits=None).inside_limits is None


def test_c2_point_frames_match_is_still_nullable_and_required() -> None:
    assert models.Point(**{**POINT_FIELDS, "frames_match": True}).frames_match is True
    without = {k: v for k, v in POINT_FIELDS.items() if k != "frames_match"}
    with pytest.raises(V):
        models.Point(**without)


def _operation(origin: Any) -> models.OperationEventData:
    return models.OperationEventData(
        operation_id="o", op="drag_stop", what="started", code=None, client_id=None, origin=origin
    )


@pytest.mark.parametrize("origin", ["operator", "idle_timer", "shutdown", "server"])
def test_c2_operation_event_origin(origin: str) -> None:
    assert _operation(origin).origin == origin


@pytest.mark.parametrize("origin", ["poll", "", "Server", "drag", None])
def test_c2_operation_event_origin_refuses_others(origin: Any) -> None:
    with pytest.raises(V):
        _operation(origin)


def test_c2_motion_event_arrival_error_deg() -> None:
    assert models.MotionEventData(**MOTION_EVENT_FIELDS).arrival_error_deg is None
    event = models.MotionEventData(**MOTION_EVENT_FIELDS, arrival_error_deg=0.0125)
    assert event.arrival_error_deg == 0.0125
    explicit_null = models.MotionEventData(**MOTION_EVENT_FIELDS, arrival_error_deg=None)
    assert explicit_null.arrival_error_deg is None
    with pytest.raises(V):
        models.MotionEventData(**MOTION_EVENT_FIELDS, arrival_error_deg="soon")


def test_c2_every_new_field_is_optional_in_the_schema() -> None:
    """Each new field has a default, so the packages of one wave merge in any order."""
    schemas = build_openapi()["components"]["schemas"]
    for model, fields in {
        "EndEffectorState": ("reason", "homing", "connecting"),
        "EndEffectorEventData": ("reason",),
        "Point": ("inside_limits",),
        "MotionEventData": ("arrival_error_deg",),
    }.items():
        for field in fields:
            assert field in schemas[model]["properties"], (model, field)
            assert field not in schemas[model].get("required", []), (model, field)
    assert "server" in json.dumps(schemas["OperationEventData"]["properties"]["origin"])
    state = schemas["EndEffectorState"]["properties"]
    assert state["homing"]["default"] is False
    assert state["connecting"]["default"] is False
    assert state["reason"]["default"] is None
    what = json.dumps(schemas["EndEffectorEventData"]["properties"]["what"])
    assert "connecting" in what
    assert "disconnected" in what


# -- the Phase 4 request bodies, parsed from JSON text as the server parses them ------------------

PHASE4_BODIES: dict[str, list[str]] = {
    "PointCreate": [
        '{"name": "a"}',
        '{"name": "' + "n" * 40 + '"}',
        '{"name": "' + "n" * 200 + '"}',  # ruling 120(c): the model bounds the raw name at 200
        '{"name": "' + " " * 11 + "n" * 38 + " " * 11 + '"}',  # 60 raw, 38 trimmed
    ],
    "PointUpdate": [
        "{}",
        '{"name": "a"}',
        '{"reteach": true}',
        '{"name": null, "reteach": false}',
        '{"name": "a", "reteach": true}',
    ],
    "GotoPointRequest": ['{"kind": "goto_point", "point_id": "p", "path": "joint"}'],
    "Confirmed": ['{"confirm_token": "t"}'],
    "GripperMove": [
        '{"opening_permille": 0}',
        '{"opening_permille": 1000}',
        '{"opening_permille": 500, "force_percent": null}',
        '{"opening_permille": 500, "force_percent": 20}',
        '{"opening_permille": 500, "force_percent": 100}',
    ],
    "GripperForce": ['{"force_percent": 20}', '{"force_percent": 100}'],
}
PHASE4_REFUSED: dict[str, list[str]] = {
    "PointCreate": ["{}", '{"name": ""}', '{"name": null}', '{"name": "' + "n" * 201 + '"}'],
    "PointUpdate": ['{"name": ""}', '{"name": 5}', '{"reteach": null}', '{"reteach": "true"}'],
    "GotoPointRequest": ['{"kind": "goto_point", "point_id": "p"}', "{}"],
    "Confirmed": ["{}", '{"confirm_token": null}'],
    "GripperMove": [
        "{}",
        '{"opening_permille": -1}',
        '{"opening_permille": 1001}',
        '{"opening_permille": 500, "force_percent": 19}',
        '{"opening_permille": 500, "force_percent": 101}',
        '{"opening_permille": 500, "force_percent": "50"}',
        '{"opening_permille": 500.0}',
        '{"opening_permille": 5e2}',
    ],
    "GripperForce": [
        "{}",
        '{"force_percent": null}',
        '{"force_percent": 19}',
        '{"force_percent": 101}',
        '{"force_percent": 50.0}',
        '{"force_percent": true}',
    ],
}


@pytest.mark.parametrize(
    ("name", "text"), [(n, t) for n, texts in PHASE4_BODIES.items() for t in texts]
)
def test_c2_phase4_bodies_that_are_valid(name: str, text: str) -> None:
    getattr(models, name).model_validate_json(text)


@pytest.mark.parametrize(
    ("name", "text"), [(n, t) for n, texts in PHASE4_REFUSED.items() for t in texts]
)
def test_c2_phase4_bodies_that_are_refused(name: str, text: str) -> None:
    with pytest.raises(V):
        getattr(models, name).model_validate_json(text)


@pytest.mark.parametrize("name", sorted(PHASE4_BODIES))
def test_c2_phase4_models_refuse_an_unknown_field(name: str) -> None:
    for text in PHASE4_BODIES[name]:
        body = json.loads(text)
        body["surprise"] = 1
        with pytest.raises(V):
            getattr(models, name).model_validate_json(json.dumps(body))


@pytest.mark.parametrize(
    "text",
    [
        '{"opening_permille": NaN}',
        '{"opening_permille": Infinity}',
        '{"opening_permille": 500, "force_percent": NaN}',
        '{"opening_permille": 500, "force_percent": -Infinity}',
    ],
)
def test_c2_gripper_move_refuses_nan_and_infinity(text: str) -> None:
    with pytest.raises(V):
        models.GripperMove.model_validate_json(text)


@pytest.mark.parametrize("text", ['{"force_percent": NaN}', '{"force_percent": Infinity}'])
def test_c2_gripper_force_refuses_nan_and_infinity(text: str) -> None:
    with pytest.raises(V):
        models.GripperForce.model_validate_json(text)
