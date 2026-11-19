"""Rulings 97 and 103(d): every request model parses strictly (no TestClient, no network).

A valid sample of every model is changed one field at a time to a value of the wrong type; the
parse of the JSON text must fail and name that field.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from backend.api import models
from tests.apistrict import SAMPLES, cases, dotted, every_request_model

MODELS = every_request_model()
ALL_CASES = [
    pytest.param(name, path, what, text, body, id=f"{name}.{dotted(path)}:{what}:{text}")
    for name in sorted(SAMPLES)
    for path, what, text, body in cases(name)
]


def test_every_request_model_has_a_sample_and_every_sample_a_model() -> None:
    assert set(SAMPLES) == set(MODELS), set(SAMPLES) ^ set(MODELS)


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_the_sample_is_valid(name: str) -> None:
    MODELS[name].model_validate_json(json.dumps(SAMPLES[name]))


@pytest.mark.parametrize(("name", "path", "what", "text", "body"), ALL_CASES)
def test_a_value_of_the_wrong_type_is_refused_and_the_field_is_named(
    name: str, path: tuple[Any, ...], what: str, text: str, body: str
) -> None:
    del what, text  # they are in the test id
    with pytest.raises(ValidationError) as caught:
        MODELS[name].model_validate_json(body)
    fields = {str(part) for error in caught.value.errors() for part in error["loc"]}
    assert str(path[0]) in fields, (path, fields)


@pytest.mark.parametrize(
    "name", ["ControlHello", "Ping", "MotionStart", "MotionHeartbeat", "MotionStop"]
)
def test_the_websocket_union_refuses_what_its_models_refuse(name: str) -> None:
    """The WebSocket parses a frame with `json.loads` and then validates Python objects."""
    adapter = TypeAdapter(models.ControlClientMessage)
    adapter.validate_python(SAMPLES[name])
    for _path, _what, text, body in cases(name):
        if text in ("NaN", "Infinity", "-Infinity"):
            continue  # not JSON: the frame is refused before it is parsed (4400)
        with pytest.raises(ValidationError):
            adapter.validate_python(json.loads(body))


def test_the_speed_fraction_true_is_not_100_percent() -> None:
    with pytest.raises(ValidationError):
        models.SpeedRequest.model_validate_json('{"fraction": true}')
    with pytest.raises(ValidationError):
        models.SpeedRequest.model_validate_json('{"fraction": "0.5"}')


def test_the_joint_limits_refuse_a_string_a_boolean_and_nan() -> None:
    for bad in ('"1"', "true", "NaN", "Infinity", "1e999"):
        text = '{"joint_limits_deg": [[-150.0, ' + bad + "], [-1.0, 1.0]]}"
        with pytest.raises(ValidationError):
            models.JointLimitsRequest.model_validate_json(text)


@pytest.mark.parametrize(
    "text",
    [
        "1e999",
        "-1e999",
        "1E+400",
        "[1, 1e999]",
        '{"a": 1e999}',
        '{"a": [{"b": [-1e999]}]}',
        "NaN",
        "Infinity",
        "-Infinity",
        '{"a": NaN}',
    ],
)
def test_a_frame_with_a_number_no_float_can_hold_is_not_json(text: str) -> None:
    """Ruling 115(f): `1e400` is refused like `NaN` and `Infinity`, at any depth."""
    from backend.api.ws_telemetry import parse_frame  # noqa: PLC0415

    assert parse_frame(text) is None


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1.5e3", 1500.0),
        ("-2.5E-3", -0.0025),
        ('{"a": [1.5e3]}', {"a": [1500.0]}),
        ("1e308", 1e308),
    ],
)
def test_a_frame_with_a_number_that_fits_parses(text: str, value: object) -> None:
    from backend.api.ws_telemetry import parse_frame  # noqa: PLC0415

    assert parse_frame(text) == value
