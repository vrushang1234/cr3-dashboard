"""The fake robot's state object and the derivation of the robot mode."""

from __future__ import annotations

import math
import threading
import time
from collections.abc import Mapping, Sequence
from typing import Literal

from backend.sim.kinematics import Pose

__all__ = ["RobotState", "Six", "derive_mode"]

Six = tuple[float, float, float, float, float, float]
_ZERO_POSE = Pose(0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
# a joint this close (deg) to its servo target has reached it
SNAP_DEG = 1e-4
# with `follower_ignores_stop_hold`: an unchanged target for this long (s), whether or not
# ServoJ commands keep arriving, means the target stopped changing (a hold or a silence)
STOP_HOLD_SILENCE_S = 0.1
# a target that differs by no more than this (deg) from the previous one has not changed
TARGET_CHANGE_DEG = 1e-9
MODBUS_SLOTS = 5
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
        soft_limits_deg: Sequence[tuple[float, float]] | None = None,
    ) -> None:
        if enabled and not powered:
            raise ValueError("a robot cannot be enabled while powered off")
        self.lock = threading.RLock()
        self.limits_deg = tuple(limits_deg)
        # the controller's soft limits, used by the ServoJ follower
        self.soft_limits_deg: tuple[tuple[float, float], ...] = (
            self.limits_deg if soft_limits_deg is None else tuple(soft_limits_deg)
        )
        if len(self.soft_limits_deg) != 6 or any(lo >= hi for lo, hi in self.soft_limits_deg):
            raise ValueError("joint_limits_deg needs six (lower, upper) pairs with lower < upper")
        self.joints_deg: Six = self.checked_joints(joints_deg)
        self.speeds_deg_s: Six = (0.0,) * 6
        self.powered = powered
        self.enabled = enabled
        self.dragging = False
        # Phase 4 (fake-robot.md 9.2): the five Modbus master slots, each None (free) or the slave
        # id it remembers. They belong to the controller, not to a connection.
        self.modbus_slaves: list[int | None] = [None] * MODBUS_SLOTS
        # The dashboard connection that created each master (None: free, or leaked from outside);
        # used only by the fault `modbus_masters_freed_on_disconnect` (BOARD.md ruling 129(j)).
        self.modbus_owners: list[int | None] = [None] * MODBUS_SLOTS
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
        # Phase 2 (fake-robot.md 8): timed transitions, applied by `settle`.
        self.powering_on = False
        self.estop = False
        # an arm that starts enabled counts as enabled since the (nonexistent) last ClearError
        self.enabled_since_clear_error = enabled
        # ServoJ follower (M5)
        self.servo_target_deg: Six | None = None
        self.servo_t_s = 0.1
        self.servo_drifting = False
        self.servo_last_command_s = 0.0
        self.servo_changed_s = 0.0  # when the accepted target last took a different value
        self._power_on_done_at: float | None = None
        self._enable_done_at: float | None = None
        self._disable_done_at: float | None = None
        self._drag_start_at: float | None = None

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
            self._cancel_pending()
            self.powered = powered
            self.enabled = enabled
            self.discard_servo()
            if enabled:
                self.enabled_since_clear_error = True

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

    # -- power, enable, alarms and the E-stop (fake-robot.md section 8) ------------------------

    def _cancel_pending(self) -> None:
        self.powering_on = False
        self._power_on_done_at = None
        self._enable_done_at = None
        self._disable_done_at = None
        self._drag_start_at = None

    def settle(self) -> None:
        """Apply every transition whose time has come (perf_counter deadlines)."""
        with self.lock:
            now = time.perf_counter()
            if self._power_on_done_at is not None and now >= self._power_on_done_at:
                self.powering_on = False
                self._power_on_done_at = None
                self.powered = True
                self.enabled = False
            if self._enable_done_at is not None and now >= self._enable_done_at:
                self._enable_done_at = None
                if self.powered and not self.estop:
                    self.enabled = True
            if self._disable_done_at is not None and now >= self._disable_done_at:
                self._disable_done_at = None
                self.enabled = False
            if self._drag_start_at is not None and now >= self._drag_start_at:
                self._drag_start_at = None
                if self.powered and self.enabled and not self.estop:
                    self._enter_drag()

    def begin_power_on(self, duration_s: float) -> bool:
        """Start powering on; False (and nothing changes) if powered, powering on or E-stopped."""
        with self.lock:
            if self.powered or self.powering_on or self.estop:
                return False
            self.powering_on = True
            self._power_on_done_at = time.perf_counter() + duration_s
            return True

    def begin_enable(self, duration_s: float) -> None:
        with self.lock:
            self._disable_done_at = None
            self._enable_done_at = time.perf_counter() + duration_s
            self.enabled_since_clear_error = True
            self.discard_servo()

    def begin_disable(self, duration_s: float) -> None:
        with self.lock:
            self._enable_done_at = None
            self._disable_done_at = time.perf_counter() + duration_s
            self.speeds_deg_s = (0.0,) * 6
            self._drag_start_at = None
            self.dragging = False  # DisableRobot ends drag mode (fake-robot.md 9.1)
            self.discard_servo()

    # -- drag mode (fake-robot.md 9.1) ----------------------------------------------------------

    def _enter_drag(self) -> None:
        """Drag mode begins: the servo target is forgotten and the joint speeds are zero."""
        self.dragging = True
        self.speeds_deg_s = (0.0,) * 6
        self.discard_servo()

    def begin_drag(self, delay_s: float) -> bool:
        """StartDrag. False (nothing changes) while there is an alarm, powered off, powering on or
        not enabled; True otherwise, also when already dragging or a start is already pending."""
        with self.lock:
            self.settle()
            if (
                self.controller_alarms
                or any(self.servo_alarms)
                or not self.powered
                or self.powering_on
                or not self.enabled
            ):
                return False
            if self.dragging or self._drag_start_at is not None:
                return True
            if delay_s > 0.0:
                self._drag_start_at = time.perf_counter() + delay_s
            else:
                self._enter_drag()
            return True

    def end_drag(self) -> bool:
        """StopDrag. False (nothing changes) while there is an alarm. Otherwise not dragging, the
        joint drift stopped (a drag that was not on changes nothing but a pending start)."""
        with self.lock:
            self.settle()
            if self.controller_alarms or any(self.servo_alarms):
                return False
            self._drag_start_at = None
            if self.dragging:
                self.dragging = False
                self.speeds_deg_s = (0.0,) * 6
            return True

    def set_dragging(self, dragging: bool) -> None:
        """Switch drag mode directly, as something else would."""
        with self.lock:
            self._drag_start_at = None
            if dragging:
                self.dragging = True
                self.discard_servo()
            else:
                self.dragging = False

    # -- Modbus masters (fake-robot.md 9.2) -----------------------------------------------------

    def create_modbus_master(self, slave_id: int, owner: int | None = None) -> int | None:
        """The lowest free index, now holding `slave_id` and made by dashboard connection
        `owner`; None when all five are taken."""
        with self.lock:
            for index, held in enumerate(self.modbus_slaves):
                if held is None:
                    self.modbus_slaves[index] = slave_id
                    self.modbus_owners[index] = owner
                    return index
            return None

    def close_modbus_master(self, index: int) -> None:
        """Free a slot; a free or out-of-range index changes nothing."""
        with self.lock:
            if 0 <= index < MODBUS_SLOTS:
                self.modbus_slaves[index] = None
                self.modbus_owners[index] = None

    def free_masters_of(self, owner: int) -> list[int]:
        """Free every master made by dashboard connection `owner`; the indices freed."""
        with self.lock:
            freed = [i for i, held in enumerate(self.modbus_owners) if held == owner]
            for index in freed:
                self.modbus_slaves[index] = None
                self.modbus_owners[index] = None
            return freed

    def leak_modbus_masters(self, count: int, slave_id: int) -> None:
        """Allocate `count` more masters, lowest free indexes first, as a crashed client would."""
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= MODBUS_SLOTS:
            raise ValueError("count is an integer from 0 to 5")
        with self.lock:
            free = [i for i, held in enumerate(self.modbus_slaves) if held is None]
            if count > len(free):
                raise ValueError(f"only {len(free)} Modbus master slots are free")
            for index in free[:count]:
                self.modbus_slaves[index] = slave_id

    def clear_errors(self, persistent: frozenset[int]) -> None:
        """ClearError: remove every alarm not persistent and not held by the E-stop."""
        with self.lock:
            keep = persistent | ({116} if self.estop else frozenset())
            self.controller_alarms = tuple(a for a in self.controller_alarms if a in keep)
            self.servo_alarms = tuple(  # type: ignore[assignment]
                tuple(a for a in ids if a in keep) for ids in self.servo_alarms
            )
            self.enabled_since_clear_error = False

    def press_estop(self) -> None:
        with self.lock:
            self._cancel_pending()
            self.estop = True
            self.powered = False
            self.enabled = False
            self.dragging = False
            self.speeds_deg_s = (0.0,) * 6
            self.discard_servo()
            self.add_controller_alarm(116)

    def release_estop(self) -> None:
        with self.lock:
            self.estop = False

    def set_queue(self, *, running: bool, paused: bool) -> None:
        with self.lock:
            self.queue_running = running
            self.paused = paused

    # -- the ServoJ follower (fake-robot.md 7, motion port) -----------------------------------

    def discard_servo(self) -> None:
        """Forget the servo target: the arm stops where it is."""
        with self.lock:
            if self.servo_target_deg is not None:
                self.speeds_deg_s = (0.0,) * 6
            self.servo_target_deg = None
            self.servo_drifting = False

    def servo_accepts(self) -> bool:
        """True if a ServoJ takes effect: enabled, no alarm, enabled since the last ClearError,
        queue running, not dragging (the caller holds the lock or accepts a stale answer)."""
        with self.lock:
            self.settle()
            return (
                self.enabled
                and not (self.controller_alarms or any(self.servo_alarms))
                and self.enabled_since_clear_error
                and self.queue_running
                and not self.dragging
            )

    def apply_servo(
        self,
        target_deg: Six,
        t_s: float,
        *,
        speed_limit_deg_s: float,
        now_s: float,
    ) -> str:
        """A ServoJ takes effect. Returns "accepted", "ignored" or "overspeed"."""
        with self.lock:
            if not self.servo_accepts():
                return "ignored"
            for j, (target, position) in enumerate(zip(target_deg, self.joints_deg, strict=True)):
                if abs(target - position) / t_s > speed_limit_deg_s:
                    self.add_controller_alarm(48 + j)
                    self.discard_servo()
                    return "overspeed"
            previous = self.servo_target_deg
            if previous is None or any(
                abs(a - b) > TARGET_CHANGE_DEG for a, b in zip(previous, target_deg, strict=True)
            ):
                self.servo_changed_s = now_s
            self.servo_target_deg = target_deg
            self.servo_t_s = t_s
            self.servo_last_command_s = now_s
            return "accepted"

    def follow(
        self,
        dt_s: float,
        *,
        tau_factor: float,
        frozen: bool,
        ignores_stop_hold: bool,
        now_s: float,
    ) -> bool:
        """One feedback tick of the follower. Returns True if there is a servo target, in which
        case the caller must not apply drift for this tick."""
        with self.lock:
            target = self.servo_target_deg
            if target is None:
                return False
            if (
                not self.enabled
                or self.dragging
                or self.controller_alarms
                or any(self.servo_alarms)
            ):
                self.discard_servo()
                return True
            if frozen:
                self.speeds_deg_s = (0.0,) * 6
                return True
            if (
                ignores_stop_hold
                and not self.servo_drifting
                and now_s - self.servo_changed_s > STOP_HOLD_SILENCE_S
                and any(self.speeds_deg_s)
            ):
                self.servo_drifting = True  # the target stopped changing: keep drifting
            old = self.joints_deg
            new = list(old)
            speeds = [0.0] * 6
            if self.servo_drifting:
                for i in range(6):
                    new[i] = old[i] + self.speeds_deg_s[i] * dt_s
                    speeds[i] = self.speeds_deg_s[i]
            else:
                tau_s = max(tau_factor * self.servo_t_s, 1e-9)
                gain = 1.0 - math.exp(-dt_s / tau_s)
                for i in range(6):
                    new[i] = old[i] + (target[i] - old[i]) * gain
                    if abs(target[i] - new[i]) <= SNAP_DEG:
                        new[i] = target[i]
                    else:
                        speeds[i] = (new[i] - old[i]) / dt_s
            alarm_id: int | None = None
            for i, (low, high) in enumerate(self.soft_limits_deg):
                if new[i] > high and new[i] >= old[i]:
                    new[i], alarm_id = high, alarm_id or 64 + 2 * i
                elif new[i] < low and new[i] <= old[i]:
                    new[i], alarm_id = low, alarm_id or 65 + 2 * i
            self.joints_deg = tuple(new)  # type: ignore[assignment]
            self.speeds_deg_s = tuple(speeds)  # type: ignore[assignment]
            if alarm_id is not None:
                self.add_controller_alarm(alarm_id)
                self.discard_servo()
            return True

    # -- derived values ------------------------------------------------------------------------

    def is_moving(self) -> bool:
        with self.lock:
            return any(s != 0.0 for s in self.speeds_deg_s)

    def mode(self, *, drag_reported: bool = True) -> int:
        with self.lock:
            self.settle()
            return derive_mode(self, drag_reported=drag_reported)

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


def derive_mode(state: RobotState, *, drag_reported: bool = True) -> int:
    """The robot mode, first matching rule of fake-robot.md section 3 (caller holds the lock).

    With `drag_reported` false (the `drag_mode_not_reported` fault) rule 4 does not apply."""
    if state.controller_alarms or any(state.servo_alarms):
        return 9
    if state.powering_on:
        return 1
    if not state.powered:
        return 3
    if state.dragging and drag_reported:
        return 6
    if not state.enabled:
        return 4
    if state.paused:
        return 10
    if any(s != 0.0 for s in state.speeds_deg_s):
        return 7
    return 5
