"""The gripper simulator behind the Modbus masters (fake-robot.md 9.3).

A DH AG-105-145 as the product expects it (gripper.md 5 to 8). It has a lock of its own, never
takes the state lock, and moves from simulated time: `settle` integrates the jaws from the time
it was last called to now (the feedback tick calls it every period; a register access calls it
first), so no thread belongs to it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

from backend.sim.faults import Faults
from backend.sim.records import FakeRobotConfig

__all__ = ["Gripper", "GripperView", "NoReply"]

MODBUS_SLOTS = 5
# the gripper's register blocks (fake-robot.md 9.3), inclusive
_BLOCKS = ((256, 259), (512, 514), (768, 773), (1024, 1040))
_READ_ONLY = frozenset({512, 513, 514})
_SETTINGS = frozenset({*range(768, 774), 1024, 1026, *range(1029, 1041)})
_HOME_S = 1.5
_FULL_HOME_S = 3.0
_SILENT_REPLY_S = 0.2
_SAVE_SILENCE_S = 1.5


class NoReply(Exception):
    """The gripper (so the controller) never answers this command."""


@dataclass(frozen=True)
class GripperView:
    """A consistent copy of the gripper's state for the snapshot."""

    opening_permille: int
    initialised: bool
    state: int
    force: int
    reference: int
    object_permille: int | None
    writes_total: int
    forbidden_writes: int


@dataclass
class _Homing:
    start_s: float
    duration_s: float
    start_permille: float
    waypoints: tuple[float, ...]  # physical openings; the last is where it ends
    never_finishes: bool


def _in_block(address: int, count: int) -> bool:
    return any(low <= address and address + count - 1 <= high for low, high in _BLOCKS)


class Gripper:
    """State and register behaviour of the simulated gripper."""

    def __init__(self, config: FakeRobotConfig, faults: Faults) -> None:
        if config.gripper_init_direction not in (0, 1):
            raise ValueError("gripper_init_direction is 0 or 1")
        if not 1 <= config.gripper_slave_id <= 247:
            raise ValueError("gripper_slave_id is 1 to 247")
        self._lock = threading.RLock()
        self._faults = faults
        self._time_scale = config.time_scale
        self._open_at_1000 = config.gripper_open_at_1000
        self._direction = config.gripper_init_direction
        self.slave_id = config.gripper_slave_id
        self._t_s = time.perf_counter()
        self._initialised = config.gripper_initialised
        self._state = 1
        self._lost = False  # a caught object was removed: arrival is state 3
        self._force = 50
        self._object: int | None = None
        self._homing: _Homing | None = None
        self._writes_total = 0
        self._forbidden_writes = 0
        self._silent_until_s: float | None = None
        self._first_done = [False] * MODBUS_SLOTS
        if self._initialised:
            self._o = self._end_permille()
            self._reference = self._to_register(self._o)
        else:
            self._reference = 0
            self._o = self._to_physical(0)

    # -- conversion ---------------------------------------------------------------------------

    def _to_register(self, physical: float) -> int:
        value = round(physical)
        return value if self._open_at_1000 else 1000 - value

    def _to_physical(self, register: int) -> float:
        return float(register if self._open_at_1000 else 1000 - register)

    def _end_permille(self) -> float:
        """The physical opening of the end the initialisation direction runs to."""
        return 1000.0 if self._direction == 0 else 0.0

    # -- time -----------------------------------------------------------------------------------

    def settle(self) -> None:
        """Advance the jaws to now."""
        with self._lock:
            self._settle(time.perf_counter())

    def _settle(self, now_s: float) -> None:
        dt_s = max(0.0, now_s - self._t_s)
        self._t_s = now_s
        if self._homing is not None:
            self._advance_homing(now_s)
        else:
            self._move(dt_s)

    def _advance_homing(self, now_s: float) -> None:
        homing = self._homing
        assert homing is not None
        fraction = (now_s - homing.start_s) / homing.duration_s
        points = (homing.start_permille, *homing.waypoints)
        segments = len(points) - 1
        if fraction >= 1.0:
            self._o = points[-1]
            if not homing.never_finishes:
                self._homing = None
                self._initialised = True
                self._state = 1
                self._lost = False
            return
        position = max(0.0, fraction) * segments
        index = min(int(position), segments - 1)
        self._o = points[index] + (points[index + 1] - points[index]) * (position - index)

    def _move(self, dt_s: float) -> None:
        if not self._initialised or self._state != 0:
            return
        target = self._to_physical(self._reference)
        step = (400 + 8 * self._force) * self._time_scale * dt_s
        limit: float | None = None
        if self._object is not None and self._o >= self._object and target < self._object:
            limit = float(self._object)  # closing onto the object
        goal = target if limit is None else limit
        if abs(goal - self._o) <= step:
            self._o = goal
            if limit is not None:
                self._state = 2
            elif self._lost:
                self._state, self._lost = 3, False
            else:
                self._state = 1
        else:
            self._o += step if goal > self._o else -step

    # -- controls -----------------------------------------------------------------------------

    def set_object(self, width_permille: int | None) -> None:
        """An object of that width between the jaws; None removes it."""
        if width_permille is not None and (
            isinstance(width_permille, bool)
            or not isinstance(width_permille, int)
            or not 0 <= width_permille <= 1000
        ):
            raise ValueError("width_permille is an integer from 0 to 1000, or None")
        with self._lock:
            self._settle(time.perf_counter())
            was_caught = self._state == 2
            self._object = width_permille
            if was_caught:
                # the jaws go on to the reference; with the object gone they report 3 there
                self._state = 0
                self._lost = width_permille is None
                self._move(0.0)

    def reset(self) -> None:
        """A power cycle of the gripper: not initialised, nothing held, settings back."""
        with self._lock:
            self._settle(time.perf_counter())
            self._homing = None
            self._initialised = False
            self._state = 1
            self._lost = False
            self._force = 50
            self._reference = self._to_register(self._o)
            self._silent_until_s = None

    def view(self) -> GripperView:
        with self._lock:
            self._settle(time.perf_counter())
            return GripperView(
                opening_permille=round(self._o),
                initialised=self._initialised and self._homing is None,
                state=0 if self._homing is not None else self._state,
                force=self._force,
                reference=self._reference,
                object_permille=self._object,
                writes_total=self._writes_total,
                forbidden_writes=self._forbidden_writes,
            )

    # -- masters --------------------------------------------------------------------------------

    def master_created(self, index: int) -> None:
        with self._lock:
            self._first_done[index] = False

    def master_closed(self, index: int) -> None:
        if 0 <= index < MODBUS_SLOTS:
            with self._lock:
                self._first_done[index] = False

    # -- register access --------------------------------------------------------------------------

    def _gate(self, index: int, address: int, count: int, sleep: Callable[[float], None]) -> bool:
        """False: answer -1 at once (not a gripper range, or the first transaction of a
        master). True: the command is carried out. Raises `NoReply`; sleeps for a late -1,
        which is then also False."""
        with self._lock:
            if not _in_block(address, count):
                return False
            if self._faults.gripper_first_transaction_fails and not self._first_done[index]:
                self._first_done[index] = True
                return False
            self._first_done[index] = True
            mode = self._faults.gripper_silent
            if mode == "timeout":
                raise NoReply
            now_s = time.perf_counter()
            silent_window = self._silent_until_s is not None and now_s < self._silent_until_s
        if mode == "error" or silent_window:
            sleep(_SILENT_REPLY_S / self._time_scale)
            return False
        return True

    def read(
        self, index: int, address: int, count: int, sleep: Callable[[float], None]
    ) -> list[int] | None:
        """The values of `count` registers from `address`; None answers -1."""
        if not self._gate(index, address, count, sleep):
            return None
        with self._lock:
            self._settle(time.perf_counter())
            return [self._register(a) for a in range(address, address + count)]

    def _register(self, address: int) -> int:
        homing = self._homing is not None
        if address == 256:
            return int(homing)
        if address == 257:
            return self._force
        if address == 259:
            return self._reference
        if address == 512:
            return int(self._initialised and not homing)
        if address == 513:
            return 0 if homing else self._state
        if address == 514:
            return self._to_register(self._o)
        if address == 769:
            return self._direction
        return 0

    def write(
        self, index: int, address: int, values: list[int], sleep: Callable[[float], None]
    ) -> bool:
        """Write the values from `address`; False answers -1 (nothing is written then)."""
        if not self._gate(index, address, len(values), sleep):
            return False
        with self._lock:
            now_s = time.perf_counter()
            self._settle(now_s)
            self._writes_total += 1
            valid = True
            for register, value in zip(range(address, address + len(values)), values, strict=True):
                if not ((register == 256 and value == 1) or register in (257, 259)):
                    self._forbidden_writes += 1
                valid = valid and self._acceptable(register, value)
            if not valid:
                return False
            if self._faults.gripper_write_ignored:
                return True
            for register, value in zip(range(address, address + len(values)), values, strict=True):
                self._apply(register, value, now_s)
            return True

    @staticmethod
    def _acceptable(register: int, value: int) -> bool:
        if register == 256:
            return value in (1, 165)
        if register == 257:
            return 20 <= value <= 100
        if register == 259:
            return 0 <= value <= 1000
        return register in _SETTINGS

    def _apply(self, register: int, value: int, now_s: float) -> None:
        if register == 256:
            self._start_homing(full=value == 165, now_s=now_s)
        elif register == 257:
            self._force = value
        elif register == 259:
            self._reference = value
            if self._initialised and self._homing is None:
                self._state, self._lost = 0, False
                self._move(0.0)
        elif register == 768 and value == 1:
            self._silent_until_s = now_s + _SAVE_SILENCE_S / self._time_scale

    def _start_homing(self, *, full: bool, now_s: float) -> None:
        faults = self._faults
        end = self._end_permille()
        if faults.gripper_home_stops_at is not None:
            end = float(faults.gripper_home_stops_at)
        waypoints = (1000.0 - self._end_permille(), end) if full else (end,)
        self._object = None  # initialising drops whatever the jaws held
        self._lost = False
        if faults.gripper_home_instant:
            self._o = waypoints[-1]
            self._homing = None
            self._initialised = True
            self._state = 1
            return
        self._initialised = False
        self._state = 0
        self._homing = _Homing(
            start_s=now_s,
            duration_s=(_FULL_HOME_S if full else _HOME_S) / self._time_scale,
            start_permille=self._o,
            waypoints=waypoints,
            never_finishes=faults.gripper_home_never_finishes,
        )
