"""The device registry: one robot unit per configured robot (core.md 3.4).

The registry owns the units, the event bus and the attendance clock. Its methods are thread-safe
and never block on robot I/O.
"""

import ipaddress
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from types import MappingProxyType

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.config import Config
from backend.core.drivers import (
    Command,
    CommandResult,
    RobotUnit,
    end_effector_driver,
    robot_driver,
)
from backend.core.errors import UnknownRobot
from backend.core.events import EventBus
from backend.core.snapshot import RobotSnapshot

__all__ = ["DeviceRegistry", "is_loopback"]


def is_loopback(host: str) -> bool:
    """True when ``host`` is an IPv4 address in 127.0.0.0/8."""
    try:
        address = ipaddress.IPv4Address(host)
    except ValueError:
        return False
    return address in ipaddress.IPv4Network("127.0.0.0/8")


class DeviceRegistry:
    """Builds and owns the robot units of one server."""

    def __init__(
        self,
        config: Config,
        *,
        grants: Mapping[str, frozenset[Capability]],
        simulated: frozenset[str],
        data_dir: Path,
    ) -> None:
        """Build one unit per robot; opens no socket.

        A robot is simulated only when its id is in ``simulated`` and its host is in
        127.0.0.0/8 (core.md 3.5); a simulated robot gets every capability. Any other robot gets
        its entry in ``grants``, or nothing if it has none.
        """
        self.events: EventBus = EventBus()
        self.robot_ids: tuple[str, ...] = tuple(robot.id for robot in config.robots)
        self._attended_ns = time.perf_counter_ns()
        units: dict[str, RobotUnit] = {}
        for robot in config.robots:
            is_simulated = robot.id in simulated and is_loopback(robot.address.host)
            granted = ALL_CAPABILITIES if is_simulated else grants.get(robot.id, frozenset())
            end_effector = (
                None
                if robot.end_effector is None
                else end_effector_driver(robot.end_effector.driver)
            )
            units[robot.id] = robot_driver(robot.driver).create(
                robot,
                config=config,
                granted=frozenset(granted),
                simulated=is_simulated,
                events=self.events,
                data_dir=data_dir,
                end_effector=end_effector,
            )
        self._units: Mapping[str, RobotUnit] = MappingProxyType(units)

    def start(self) -> None:
        """Start every unit."""
        for unit in self._units.values():
            unit.start()

    def stop(self, *, timeout_s: float = 3.0) -> None:
        """Stop every unit in parallel; returns within ``timeout_s``."""
        deadline = time.perf_counter() + timeout_s
        stoppers = [
            threading.Thread(
                target=unit.stop,
                kwargs={"timeout_s": timeout_s * 0.95},
                name=f"cr3-stop-{robot_id}",
                daemon=True,
            )
            for robot_id, unit in self._units.items()
        ]
        for thread in stoppers:
            thread.start()
        for thread in stoppers:
            thread.join(max(deadline - time.perf_counter(), 0.0))

    def unit(self, robot_id: str) -> RobotUnit:
        """The unit of ``robot_id``; raises ``UnknownRobot``."""
        try:
            return self._units[robot_id]
        except KeyError:
            raise UnknownRobot(robot_id) from None

    def snapshot(self, robot_id: str) -> RobotSnapshot:
        """The newest snapshot of ``robot_id``; raises ``UnknownRobot``."""
        return self.unit(robot_id).snapshot()

    def submit(self, command: Command) -> CommandResult:
        """Hand ``command`` to its robot's unit; raises ``UnknownRobot``."""
        return self.unit(command.robot_id).submit(command)

    def touch_attendance(self) -> None:
        """Record that a browser is present now (session.md 9)."""
        self._attended_ns = time.perf_counter_ns()

    @property
    def attended_ns(self) -> int:
        """``time.perf_counter_ns()`` of the last ``touch_attendance`` (or of construction)."""
        return self._attended_ns
