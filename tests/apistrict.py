"""Strict parsing of requests (BOARD.md rulings 97 and 103(d)): a valid sample of every request
model, and the wrong-typed values to put in each of its fields.

`SAMPLES` holds one valid JSON document per request model (REST and WebSocket).
`every_request_model` finds the models from the code, so a model added later without a sample
fails the test that checks the two agree. `cases` turns a sample into (field path, kind, JSON
text of the whole body) with one field at a time replaced by a value of the wrong type.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from typing import Any

from backend.api import models

# One valid message or body for every class derived from `models._Request`. A number that is a
# float in the model is written as a float here; an integer, as an integer.
SAMPLES: dict[str, dict[str, Any]] = {
    "DiagnosticsRequest": {"note": "a note"},
    "PayloadInfo": {"mass_kg": 0.5, "center_mm": [0.0, 0.0, 10.0]},
    "StartRecording": {"label": "run1"},
    "SelfTestRequest": {"duration_s": 30.0},
    "StopRequest": {"reason": "because"},
    "ConfirmationRequest": {"action": "enable"},
    "Confirmed": {"confirm_token": "token"},
    "SpeedRequest": {"fraction": 0.5},
    "CartesianStepRequest": {
        "kind": "cartesian_step",
        "frame": "base",
        "axis": "x",
        "direction": 1,
        "step": 1.0,
    },
    "GotoPointRequest": {"kind": "goto_point", "point_id": "p1", "path": "joint"},
    "JointLimitsRequest": {"joint_limits_deg": [[-150.0, 150.0]] * 6},
    "PointCreate": {"name": "home"},
    "PointUpdate": {"name": "home", "reteach": False},
    "GripperMove": {"opening_permille": 500, "force_percent": 50},
    "GripperForce": {"force_percent": 50},
    "TelemetryHello": {
        "type": "hello",
        "token": "t",
        "build_id": "b",
        "client_id": "c",
        "robots": ["r0"],
        "plots": False,
        "instance_id": "i",
        "last_event_seq": 3,
    },
    "TelemetrySubscribe": {"type": "subscribe", "robots": ["r0"], "plots": False},
    "ControlHello": {"type": "hello", "token": "t", "build_id": "b", "client_id": "c", "t_ms": 1.5},
    "Ping": {"type": "ping", "n": 1, "t_ms": 1.5},
    "SelfTestReport": {
        "type": "selftest_report",
        "t_ms": 1.5,
        "document_visible": True,
        "plots_visible": True,
        "viewer_visible": True,
    },
    "LockRequest": {"type": "lock_request", "robot_id": "r0", "t_ms": 1.5},
    "TakeOver": {"type": "take_over", "robot_id": "r0", "t_ms": 1.5},
    "LockRelease": {"type": "lock_release", "robot_id": "r0", "t_ms": 1.5},
    "JointJog": {"kind": "joint_jog", "joint": 1, "direction": 1},
    "RunPlan": {"kind": "plan", "plan_id": "p1"},
    "MotionStart": {
        "type": "motion_start",
        "robot_id": "r0",
        "motion_id": "m1",
        "t_ms": 1.5,
        "motion": {"kind": "joint_jog", "joint": 1, "direction": 1},
    },
    "MotionHeartbeat": {
        "type": "motion_heartbeat",
        "robot_id": "r0",
        "motion_id": "m1",
        "n": 1,
        "t_ms": 1.5,
    },
    "MotionStop": {
        "type": "motion_stop",
        "robot_id": "r0",
        "motion_id": "m1",
        "t_ms": 1.5,
        "reason": "pointerup",
    },
    "SimControl": {"op": "snapshot", "args": {}},
}

# Which of them are WebSocket messages (the rest are REST bodies).
WS_CONTROL = (
    "ControlHello",
    "Ping",
    "SelfTestReport",
    "LockRequest",
    "TakeOver",
    "LockRelease",
    "MotionStart",
    "MotionHeartbeat",
    "MotionStop",
)
WS_TELEMETRY = ("TelemetryHello", "TelemetrySubscribe")
# Fields the model leaves free-form (any JSON value is a valid one).
FREE_FORM = {("SimControl", "args")}

NAN, INF, NEG_INF, HUGE = "NaN", "Infinity", "-Infinity", "1e999"


def every_request_model() -> dict[str, type[models.BaseModel]]:
    """Every class derived from the request base, found from the code."""
    found: dict[str, type[models.BaseModel]] = {}

    def walk(cls: type) -> None:
        for sub in cls.__subclasses__():
            if sub.__module__ == models.__name__:
                found[sub.__name__] = sub
            walk(sub)

    walk(models._Request)
    return found


def _leaves(value: Any, path: tuple[Any, ...]) -> Iterator[tuple[tuple[Any, ...], Any]]:
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _leaves(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, (*path, index))
    else:
        yield path, value


def _kind(path: tuple[Any, ...], value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "direction" if path[-1] == "direction" else "integer"
    if isinstance(value, float):
        return "number"
    return "string"


# JSON text to put where a field of that kind belongs, and a word for the failure message.
WRONG: dict[str, list[tuple[str, str]]] = {
    "number": [
        ("a string", '"1"'),
        ("a boolean", "true"),
        ("false", "false"),
        ("NaN", NAN),
        ("Infinity", INF),
        ("-Infinity", NEG_INF),
        ("1e999", HUGE),
    ],
    "integer": [
        ("a string", '"1"'),
        ("a boolean", "true"),
        ("a fraction", "1.5"),
        ("NaN", NAN),
        ("Infinity", INF),
        ("1e999", HUGE),
    ],
    "direction": [
        ("true", "true"),
        ("1.0", "1.0"),
        ("-1.0", "-1.0"),
        ("a string", '"1"'),
        ("a fraction", "0.5"),
    ],
    "boolean": [
        ("the number 1", "1"),
        ("the number 0", "0"),
        ("1.0", "1.0"),
        ("a string", '"true"'),
    ],
    "string": [("a number", "5"), ("a boolean", "true")],
}


def cases(
    name: str, *, only_first_of_lists: bool = False
) -> Iterator[tuple[tuple[Any, ...], str, str, str]]:
    """(path, what, wrong value as JSON text, the whole body with that one field replaced)."""
    sample = SAMPLES[name]
    for path, value in _leaves(sample, ()):
        if (name, path[0]) in FREE_FORM:
            continue
        if only_first_of_lists and any(isinstance(p, int) and p > 0 for p in path):
            continue
        kind = _kind(path, value)
        for what, text in WRONG[kind]:
            marker = "@@wrong@@"
            body = copy.deepcopy(sample)
            node: Any = body
            for part in path[:-1]:
                node = node[part]
            node[path[-1]] = marker
            yield path, f"{kind}: {what}", text, json.dumps(body).replace(f'"{marker}"', text)


def dotted(path: tuple[Any, ...]) -> str:
    return ".".join(str(part) for part in path)
