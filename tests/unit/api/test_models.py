"""T2.4 criterion 6: request models reject unknown fields and out-of-range values (api.md 5)."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from backend.api import models

V = ValidationError


def ok(model: type[BaseModel], **fields: Any) -> BaseModel:
    return model(**fields)


def bad(model: type[BaseModel], **fields: Any) -> None:
    with pytest.raises(V):
        model(**fields)


REQUESTS: list[tuple[str, dict[str, Any]]] = [
    ("StartRecording", {"label": "run_1"}),
    ("DiagnosticsRequest", {"note": "x"}),
    ("SelfTestRequest", {"duration_s": 60}),
    ("StopRequest", {"reason": "x"}),
    ("ConfirmationRequest", {"action": "enable"}),
    ("Confirmed", {"confirm_token": "t"}),
    ("SpeedRequest", {"fraction": 0.5}),
    ("PayloadInfo", {"mass_kg": 1.0, "center_mm": [0, 0, 60]}),
    ("JointLimitsRequest", {"joint_limits_deg": [[-1, 1]] * 6}),
    ("PointCreate", {"name": "home"}),
    ("PointUpdate", {"name": "x"}),
    ("GripperMove", {"opening_permille": 500}),
    ("GripperForce", {"force_percent": 50}),
]


@pytest.mark.parametrize(("name", "fields"), REQUESTS, ids=[n for n, _ in REQUESTS])
def test_a_valid_request_is_accepted_and_an_unknown_field_refused(
    name: str, fields: dict[str, Any]
) -> None:
    model = getattr(models, name)
    ok(model, **fields)
    bad(model, **fields, surprise=1)


@pytest.mark.parametrize("label", ["a", "A-b_9", "x" * 32, None])
def test_recording_labels_that_are_fine(label: str | None) -> None:
    assert ok(models.StartRecording, label=label).label == label  # type: ignore[attr-defined]


@pytest.mark.parametrize("label", ["", "x" * 33, "a b", "café", "a/b", "a.b", "../x", "a\n"])
def test_recording_labels_that_are_not(label: str) -> None:
    bad(models.StartRecording, label=label)


def test_default_start_recording_has_no_label() -> None:
    assert models.StartRecording().label is None


def test_note_and_reason_lengths() -> None:
    ok(models.DiagnosticsRequest, note="n" * 500)
    bad(models.DiagnosticsRequest, note="n" * 501)
    ok(models.StopRequest, reason="r" * 200)
    bad(models.StopRequest, reason="r" * 201)
    assert models.DiagnosticsRequest().note is None
    assert models.StopRequest().reason is None


@pytest.mark.parametrize("value", [10, 10.0, 60, 600])
def test_selftest_duration_inside(value: float) -> None:
    assert ok(models.SelfTestRequest, duration_s=value).duration_s == value  # type: ignore[attr-defined]


@pytest.mark.parametrize("value", [9.99, 0, -1, 600.01, 3600, "ten", None])
def test_selftest_duration_outside(value: Any) -> None:
    bad(models.SelfTestRequest, duration_s=value)


def test_selftest_default_is_sixty_seconds() -> None:
    assert models.SelfTestRequest().duration_s == 60.0


@pytest.mark.parametrize("value", [0.05, 0.25, 1.0])
def test_speed_fraction_inside(value: float) -> None:
    ok(models.SpeedRequest, fraction=value)


@pytest.mark.parametrize("value", [0.049, 0, -0.5, 1.01, 2, "fast", None, float("nan")])
def test_speed_fraction_outside(value: Any) -> None:
    bad(models.SpeedRequest, fraction=value)


@pytest.mark.parametrize("action", ["enable", "drag_start", "gripper_home"])
def test_confirmation_actions(action: str) -> None:
    ok(models.ConfirmationRequest, action=action)


@pytest.mark.parametrize("action", ["disable", "power_on", "", "ENABLE"])
def test_confirmation_actions_refused(action: str) -> None:
    bad(models.ConfirmationRequest, action=action)


def test_confirmed_needs_a_token() -> None:
    bad(models.Confirmed)


def test_payload() -> None:
    bad(models.PayloadInfo, mass_kg=-0.1, center_mm=[0, 0, 0])
    bad(models.PayloadInfo, mass_kg=1, center_mm=[0, 0])
    bad(models.PayloadInfo, mass_kg=1, center_mm=[0, 0, 0, 0])
    ok(models.PayloadInfo, mass_kg=0, center_mm=[1, 2, 3])


def test_joint_limit_pairs_have_two_numbers() -> None:
    bad(models.JointLimitsRequest, joint_limits_deg=[[-1, 1, 2]])
    bad(models.JointLimitsRequest, joint_limits_deg=[[-1]])
    bad(models.JointLimitsRequest, joint_limits_deg=[["a", "b"]])
    bad(models.JointLimitsRequest)


@pytest.mark.parametrize("value", [0, 1, 500, 1000])
def test_gripper_opening_inside(value: int) -> None:
    ok(models.GripperMove, opening_permille=value)


@pytest.mark.parametrize("value", [-1, 1001, 5000, "open", None])
def test_gripper_opening_outside(value: Any) -> None:
    bad(models.GripperMove, opening_permille=value)


@pytest.mark.parametrize("value", [20, 50, 100, None])
def test_gripper_force_inside(value: int | None) -> None:
    ok(models.GripperMove, opening_permille=10, force_percent=value)
    if value is not None:
        ok(models.GripperForce, force_percent=value)


@pytest.mark.parametrize("value", [19, 101, 0, -5])
def test_gripper_force_outside(value: int) -> None:
    bad(models.GripperMove, opening_permille=10, force_percent=value)
    bad(models.GripperForce, force_percent=value)


def test_point_names() -> None:
    """Ruling 120(c): the model bounds the RAW name at 200 characters; the points store judges
    the trimmed one (40 allowed, 41 refused), by the route with 422 and the field."""
    ok(models.PointCreate, name="n")
    ok(models.PointCreate, name="n" * 40)
    ok(models.PointCreate, name="n" * 41)  # too long only after trimming: the store's judgement
    ok(models.PointCreate, name="n" * 200)
    ok(models.PointCreate, name="   " + "n" * 38 + " " * 19)  # 60 raw characters, 38 trimmed
    bad(models.PointCreate, name="")
    bad(models.PointCreate, name="n" * 201)
    bad(models.PointCreate, name=" " * 201)
    ok(models.PointUpdate)
    assert models.PointUpdate().reteach is False
    ok(models.PointUpdate, name="n" * 200)
    bad(models.PointUpdate, name="")
    bad(models.PointUpdate, name="n" * 201)


PLAN = TypeAdapter(models.PlanRequest)


@pytest.mark.parametrize(
    ("axis", "step"),
    [("x", 1), ("y", 5), ("z", 10), ("rx", 1), ("ry", 5), ("rz", 1)],
)
def test_cartesian_steps_allowed(axis: str, step: float) -> None:
    plan = PLAN.validate_python(
        {"kind": "cartesian_step", "frame": "base", "axis": axis, "direction": 1, "step": step}
    )
    assert plan.axis == axis  # type: ignore[union-attr]


@pytest.mark.parametrize(
    ("axis", "step"),
    [("x", 2), ("x", 0), ("x", 11), ("rx", 10), ("ry", 2), ("rz", 0.5), ("z", -1)],
)
def test_cartesian_steps_refused(axis: str, step: float) -> None:
    with pytest.raises(V):
        PLAN.validate_python(
            {"kind": "cartesian_step", "frame": "tool", "axis": axis, "direction": -1, "step": step}
        )


@pytest.mark.parametrize(
    "change",
    [
        {"frame": "world"},
        {"axis": "w"},
        {"direction": 0},
        {"direction": 2},
        {"extra": 1},
        {"kind": "other"},
    ],
)
def test_cartesian_step_other_fields(change: dict[str, Any]) -> None:
    body = {"kind": "cartesian_step", "frame": "base", "axis": "x", "direction": 1, "step": 1}
    body.update(change)
    with pytest.raises(V):
        PLAN.validate_python(body)


def test_goto_point_request_and_the_discriminator() -> None:
    plan = PLAN.validate_python({"kind": "goto_point", "point_id": "p1", "path": "linear"})
    assert isinstance(plan, models.GotoPointRequest)
    with pytest.raises(V):
        PLAN.validate_python({"kind": "goto_point", "point_id": "p1", "path": "curved"})
    with pytest.raises(V):
        PLAN.validate_python({"point_id": "p1", "path": "joint"})
