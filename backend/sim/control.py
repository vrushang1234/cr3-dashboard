"""The control line protocol of ``python -m backend.sim --control-stdin`` (fake-robot.md T2.6)."""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Callable, Mapping
from enum import Enum
from typing import Any

from backend.sim.fake_robot import FakeRobot
from backend.sim.faults import GRIPPER_SILENT_MODES, Faults
from backend.sim.kinematics import Pose

__all__ = ["ControlError", "handle_line", "handle_request"]


class ControlError(ValueError):
    """A request that cannot be carried out; nothing was changed."""


def _mask(args: Mapping[str, Any]) -> int:
    text = args.get("mask_hex")
    if not isinstance(text, str):
        raise ControlError("mask_hex must be a hexadecimal string")
    try:
        return int(text, 16)
    except ValueError as exc:
        raise ControlError("mask_hex is not hexadecimal") from exc


def _number(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ControlError(f"{what} must be a number")
    return float(value)


def _numbers(value: object, what: str, count: int | None = None) -> list[float]:
    if not isinstance(value, list | tuple):
        raise ControlError(f"{what} must be an array of numbers")
    out = [_number(v, what) for v in value]
    if count is not None and len(out) != count:
        raise ControlError(f"{what} needs exactly {count} numbers")
    return out


def _integer(value: object, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ControlError(f"{what} must be an integer")
    return value


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise ControlError(f"{what} must be true or false")
    return value


def _latin1(value: object) -> bytes:
    if not isinstance(value, str):
        raise ControlError("bytes are given as Latin-1 strings")
    try:
        return value.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise ControlError("bytes are given as Latin-1 strings") from exc


def _alarms(args: Mapping[str, Any]) -> tuple[list[int], dict[int, list[int]]]:
    controller = args.get("controller", [])
    servo = args.get("servo", {})
    if not isinstance(controller, list) or not isinstance(servo, dict):
        raise ControlError("controller is a list and servo an object keyed 1 to 6")
    servo_out: dict[int, list[int]] = {}
    for key, ids in servo.items():
        try:
            joint = int(key)
        except (TypeError, ValueError) as exc:
            raise ControlError("servo keys are '1' to '6'") from exc
        if not isinstance(ids, list):
            raise ControlError("servo values are lists of alarm ids")
        servo_out[joint] = [_integer(i, "alarm id") for i in ids]
    return [_integer(i, "alarm id") for i in controller], servo_out


def _snapshot(robot: FakeRobot) -> dict[str, Any]:
    snap = robot.snapshot()
    data = dataclasses.asdict(snap)
    data["digital_inputs"] = f"{snap.digital_inputs:016x}"
    data["digital_outputs"] = f"{snap.digital_outputs:016x}"
    return data


_DICT_VALUE: dict[str, Callable[[object], object]] = {
    "reply_delay_by_command": lambda v: _number(v, "delay"),
    "error_id_by_command": lambda v: _integer(v, "error id"),
    "raw_reply_by_command": _latin1,
}


def _convert_fault(name: str, default: object, value: object) -> object:
    """The value of fault `name` from its JSON form, checked against the type of its default."""
    if name in _DICT_VALUE:
        if not isinstance(value, dict):
            raise ControlError(f"{name} is an object")
        return {str(k).lower(): _DICT_VALUE[name](v) for k, v in value.items()}
    if isinstance(default, Enum):
        try:
            return type(default)(value)
        except ValueError as exc:
            raise ControlError(f"{value!r} is not a value of {type(default).__name__}") from exc
    if isinstance(default, bool):
        return _flag(value, name)
    if name in ("persistent_alarms", "enable_raises_alarms"):
        if not isinstance(value, list):
            raise ControlError(f"{name} is an array of alarm ids")
        ids = [_integer(v, "alarm id") for v in value]
        return frozenset(ids) if name == "persistent_alarms" else tuple(ids)
    if isinstance(default, frozenset):
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ControlError(f"{name} is an array of strings")
        return frozenset(v.lower() for v in value)
    if isinstance(default, str):  # gripper_silent
        if value not in GRIPPER_SILENT_MODES:
            raise ControlError(f"{name} is one of {', '.join(GRIPPER_SILENT_MODES)}")
        return value
    if isinstance(default, bytes):
        return _latin1(value)
    if isinstance(default, tuple):
        return tuple(_numbers(value, name, len(default)))
    if default is None:  # int | None
        return None if value is None else _integer(value, name)
    if isinstance(default, int):
        return _integer(value, name)
    if isinstance(default, float):
        number = _number(value, name)
        if not math.isfinite(number):
            raise ControlError(f"{name} must be finite")
        return number
    raise ControlError(f"{name} cannot be set")


def _set_fault(robot: FakeRobot, args: Mapping[str, Any]) -> None:
    name = args.get("name")
    defaults = Faults()
    if not isinstance(name, str) or name.startswith("_") or not hasattr(defaults, name):
        raise ControlError(f"unknown fault {name!r}")
    if callable(getattr(defaults, name)):
        raise ControlError(f"{name} is not a fault attribute")
    if "value" not in args:
        raise ControlError("value is required")
    converted = _convert_fault(name, getattr(defaults, name), args["value"])
    setattr(robot.faults, name, converted)


def _received(robot: FakeRobot) -> list[dict[str, Any]]:
    return [
        {
            "port": r.port,
            "connection_id": r.connection_id,
            "text": r.text,
            "name": r.name,
            "time_ns": r.time_ns,  # perf_counter_ns() of the fake robot's own process
        }
        for r in robot.received()
    ]


def handle_request(robot: FakeRobot, op: str, args: Mapping[str, Any]) -> Any:
    """Carry out one operation; raises `ControlError` or `ValueError` and changes nothing."""
    if op == "snapshot":
        return _snapshot(robot)
    if op == "set_joints":
        robot.set_joints(_numbers(args.get("joints_deg"), "joints_deg", 6))
    elif op == "set_joint_speeds":
        robot.set_joint_speeds(_numbers(args.get("speeds_deg_s"), "speeds_deg_s", 6))
    elif op == "set_power":
        robot.set_power(
            powered=_flag(args.get("powered"), "powered"),
            enabled=_flag(args.get("enabled"), "enabled"),
        )
    elif op == "set_alarms":
        controller, servo = _alarms(args)
        robot.set_alarms(controller, servo)
    elif op == "set_digital_inputs":
        robot.set_digital_inputs(_mask(args))
    elif op == "set_digital_outputs":
        robot.set_digital_outputs(_mask(args))
    elif op == "set_speed_ratio":
        robot.set_speed_ratio(_number(args.get("percent"), "percent"))
    elif op == "set_payload":
        robot.set_payload(
            *(
                _number(args.get(k), k)
                for k in ("load_kg", "center_x_mm", "center_y_mm", "center_z_mm")
            )
        )
    elif op == "select_frames":
        robot.select_frames(
            user_index=_integer(args.get("user_index"), "user_index"),
            tool_index=_integer(args.get("tool_index"), "tool_index"),
        )
    elif op == "define_frame":
        kind = args.get("kind")
        if kind not in ("user", "tool"):
            raise ControlError("kind is 'user' or 'tool'")
        pose = _numbers(args.get("pose"), "pose", 6)
        robot.define_frame(kind, _integer(args.get("index"), "index"), Pose(*pose))
    elif op == "press_estop":
        robot.press_estop()
    elif op == "release_estop":
        robot.release_estop()
    elif op == "set_queue":
        robot.set_queue(
            running=_flag(args.get("running"), "running"),
            paused=_flag(args.get("paused"), "paused"),
        )
    elif op == "set_dragging":
        robot.set_dragging(_flag(args.get("dragging"), "dragging"))
    elif op == "set_gripper_object":
        width = args.get("width_permille")
        robot.set_gripper_object(None if width is None else _integer(width, "width_permille"))
    elif op == "reset_gripper":
        robot.reset_gripper()
    elif op == "leak_modbus_masters":
        robot.leak_modbus_masters(_integer(args.get("count"), "count"))
    elif op in ("set_listening", "drop_connections"):
        port = args.get("port")
        if port not in ("dashboard", "motion", "feedback"):
            raise ControlError("port is 'dashboard', 'motion' or 'feedback'")
        if op == "set_listening":
            robot.set_listening(port, _flag(args.get("listening"), "listening"))
        else:
            robot.drop_connections(port)
    elif op == "set_fault":
        _set_fault(robot, args)
    elif op == "reset_faults":
        robot.faults.reset()
    elif op == "demo_motion":
        robot.set_demo_motion(_flag(args.get("enabled"), "enabled"))
    elif op == "received":
        return _received(robot)
    elif op == "feedback_samples":
        return [dataclasses.asdict(sample) for sample in robot.feedback_samples()]
    elif op == "clear_received":
        robot.clear_received()
    else:
        raise ControlError(f"unknown op {op!r}")
    return None


def handle_line(robot: FakeRobot, line: str) -> str:
    """One request line in, one reply line out (no newline)."""
    try:
        request = json.loads(line)
    except ValueError:
        return json.dumps({"id": None, "ok": False, "error": "the line is not JSON"})
    if (
        not isinstance(request, dict)
        or isinstance(request.get("id"), bool)
        or not isinstance(request.get("id"), int)
        or not isinstance(request.get("op"), str)
        or not isinstance(request.get("args", {}), dict)
    ):
        return json.dumps(
            {"id": None, "ok": False, "error": "a request is {id, op, args} with an integer id"}
        )
    try:
        result = handle_request(robot, request["op"], request.get("args", {}))
    except (ControlError, ValueError, TypeError) as exc:
        return json.dumps({"id": request["id"], "ok": False, "error": str(exc)})
    return json.dumps({"id": request["id"], "ok": True, "result": result})
