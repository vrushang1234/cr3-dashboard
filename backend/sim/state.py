"""The fake robot's state object and the derivation of the robot mode."""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping, Sequence
from typing import Literal

from backend.sim.kinematics import Pose

__all__ = ["RobotState", "Six", "derive_mode"]

Six = tuple[float, float, float, float, float, float]
_ZERO_POSE = Pose(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
_NO_SERVO: tuple[tuple[int, ...], ...] = ((), (), (), (), (), ())


def _six(values: Sequence[float], what: str) -> Six:
    if isinstance(values, str | bytes) or len(values) != 6:
        raise ValueError(f"{what} needs exactly six numbers")
    out = tuple(float(v) for v in values)
    if not all(math.isfinite(v) for v in out):
        raise ValueError(f"{what} must be finite")
    return out  # type: ignore[return-value]


class RobotState:
    """All mutable robot state, guarded by one lock (fake-robot.md section 3)."""

    def __init__(
        self,
        *,
        joints_deg: Sequence[float],
        limits_deg: Sequence[tuple[float, float]],
        powered: bool,
        enabled: bool,
        speed_ratio: float,
    ) -> None:
        if enabled and not powered:
            raise ValueError("a robot cannot be enabled while powered off")
        self.lock = threading.RLock()
        self.limits_deg = tuple(limits_deg)
        self.joints_deg: Six = self.checked_joints(joints_deg)
        self.speeds_deg_s: Six = (0.0,) * 6
        self.powered = powered
        self.enabled = enabled
        self.dragging = False
        self.queue_running = True
        self.paused = False
        self.controller_alarms: tuple[int, ...] = ()
        self.servo_alarms: tuple[tuple[int, ...], ...] = _NO_SERVO
        self.speed_ratio = float(speed_ratio)
        self.payload: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self.digital_inputs = 0
        self.digital_outputs = 0
        self.user_frames: list[Pose] = [_ZERO_POSE] * 10
        self.tool_frames: list[Pose] = [_ZERO_POSE] * 10
        self.user_index = 0
        self.tool_index = 0
        self.tick = 0

    # -- validation -------------------------------------------------------------------------

    def checked_joints(self, joints_deg: Sequence[float]) -> Six:
        joints = _six(joints_deg, "joints")
        for j, (value, (low, high)) in enumerate(zip(joints, self.limits_deg, strict=True), 1):
            if not low <= value <= high:
                raise ValueError(f"joint {j} = {value} deg is outside its limits {low}..{high}")
        return joints

    # -- setters (each takes the lock) -------------------------------------------------------

    def set_joints(self, joints_deg: Sequence[float]) -> None:
        joints = self.checked_joints(joints_deg)
        with self.lock:
            self.joints_deg = joints

    def set_joint_speeds(self, speeds_deg_s: Sequence[float]) -> None:
        speeds = _six(speeds_deg_s, "joint speeds")
        with self.lock:
            self.speeds_deg_s = speeds

    def set_power(self, *, powered: bool, enabled: bool) -> None:
        if enabled and not powered:
            raise ValueError("a robot cannot be enabled while powered off")
        with self.lock:
            self.powered = powered
            self.enabled = enabled

    def set_alarms(
        self, controller: Sequence[int] = (), servo: Mapping[int, Sequence[int]] | None = None
    ) -> None:
        ctrl = tuple(self._alarm_id(a) for a in controller)
        servo_lists: list[tuple[int, ...]] = [()] * 6
        for joint, ids in (servo or {}).items():
            if isinstance(joint, bool) or not isinstance(joint, int) or not 1 <= joint <= 6:
                raise ValueError(f"servo alarms are keyed by joint number 1 to 6, not {joint!r}")
            servo_lists[joint - 1] = tuple(self._alarm_id(a) for a in ids)
        with self.lock:
            self.controller_alarms = ctrl
            self.servo_alarms = tuple(servo_lists)

    @staticmethod
    def _alarm_id(value: object) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"alarm ids are integers, not {value!r}")
        return value

    def add_controller_alarm(self, alarm_id: int) -> None:
        with self.lock:
            if alarm_id not in self.controller_alarms:
                self.controller_alarms = (*self.controller_alarms, alarm_id)

    def set_digital_inputs(self, mask: int) -> None:
        self._check_mask(mask)
        with self.lock:
            self.digital_inputs = mask

    def set_digital_outputs(self, mask: int) -> None:
        self._check_mask(mask)
        with self.lock:
            self.digital_outputs = mask

    @staticmethod
    def _check_mask(mask: int) -> None:
        if isinstance(mask, bool) or not isinstance(mask, int) or not 0 <= mask < 2**64:
            raise ValueError("a digital mask is an integer from 0 to 2**64 - 1")

    def define_frame(self, kind: Literal["user", "tool"], index: int, pose: Pose) -> None:
        if kind not in ("user", "tool"):
            raise ValueError("kind is 'user' or 'tool'")
        self._check_index(index)
        if index == 0:
            raise ValueError("frame index 0 may not be redefined")
        values = _six(pose.as_tuple(), "frame pose")
        stored = Pose(*values)
        with self.lock:
            (self.user_frames if kind == "user" else self.tool_frames)[index] = stored

    def select_frames(self, *, user_index: int, tool_index: int) -> None:
        self._check_index(user_index)
        self._check_index(tool_index)
        with self.lock:
            self.user_index = user_index
            self.tool_index = tool_index

    @staticmethod
    def _check_index(index: int) -> None:
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index <= 9:
            raise ValueError("frame indices are integers from 0 to 9")

    def set_payload(self, load_kg: float, cx_mm: float, cy_mm: float, cz_mm: float) -> None:
        values = tuple(float(v) for v in (load_kg, cx_mm, cy_mm, cz_mm))
        if not all(math.isfinite(v) for v in values) or values[0] < 0.0:
            raise ValueError("payload values must be finite and the load must not be negative")
        with self.lock:
            self.payload = values  # type: ignore[assignment]

    def set_speed_ratio(self, percent: float) -> None:
        value = float(percent)
        if not math.isfinite(value) or not 0.0 <= value <= 100.0:
            raise ValueError("the speed ratio is a percentage from 0 to 100")
        with self.lock:
            self.speed_ratio = value

    # -- derived values ------------------------------------------------------------------------

    def is_moving(self) -> bool:
        with self.lock:
            return any(s != 0.0 for s in self.speeds_deg_s)

    def mode(self) -> int:
        with self.lock:
            return derive_mode(self)

    def advance(self, period_s: float) -> None:
        """Apply joint drift for one tick; a joint at a URDF limit stops there."""
        with self.lock:
            if not any(self.speeds_deg_s):
                return
            joints = list(self.joints_deg)
            speeds = list(self.speeds_deg_s)
            for i, (low, high) in enumerate(self.limits_deg):
                if speeds[i] == 0.0:
                    continue
                value = joints[i] + speeds[i] * period_s
                if value >= high:
                    value, speeds[i] = high, 0.0
                elif value <= low:
                    value, speeds[i] = low, 0.0
                joints[i] = value
            self.joints_deg = tuple(joints)  # type: ignore[assignment]
            self.speeds_deg_s = tuple(speeds)  # type: ignore[assignment]


def derive_mode(state: RobotState) -> int:
    """The robot mode, first matching rule of fake-robot.md section 3 (caller holds the lock)."""
    if state.controller_alarms or any(state.servo_alarms):
        return 9
    if not state.powered:
        return 3
    if state.dragging:
        return 6
    if not state.enabled:
        return 4
    if state.paused:
        return 10
    if any(s != 0.0 for s in state.speeds_deg_s):
        return 7
    return 5
