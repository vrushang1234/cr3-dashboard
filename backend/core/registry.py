"""The device registry: one robot unit per configured robot (core.md 3.4).

The registry owns the units, the event bus and the attendance clock. Its methods are thread-safe
and never block on robot I/O.
"""

import ipaddress
import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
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
from backend.core.state_machine import CommandKind, RobotState

__all__ = ["DeviceRegistry", "StopResult", "is_loopback"]

_log = logging.getLogger("cr3.core.registry")


@dataclass(frozen=True, slots=True)
class StopResult:
    """What ``stop_all`` did for one robot (the API's ``StopRobotResult``). Only a robot with
    ``power`` is latched (BOARD.md ruling 167); ``latched`` says whether this one is."""

    robot_id: str
    state: RobotState
    sent_to_robot: bool
    latched: bool  # BOARD.md ruling 167: false for a robot without ``power``, which has no latch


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
        instance_id: str | None = None,
    ) -> None:
        """Build one unit per robot; opens no socket.

        ``instance_id`` is the server run's instance id, which every motion record carries
        (BOARD.md ruling 94(a)); ``None`` outside a server.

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
                attendance=self._read_attendance,
                server_instance_id=instance_id,
            )
        self._units: Mapping[str, RobotUnit] = MappingProxyType(units)

    def _read_attendance(self) -> int:
        return self._attended_ns

    def start(self) -> None:
        """Start every unit."""
        for unit in self._units.values():
            unit.start()

    def stop(self, *, timeout_s: float = 3.0) -> tuple[str, ...]:
        """Stop every unit in parallel; returns within ``timeout_s``.

        One deadline for all units, ``timeout_s`` from now. A unit's thread that has not ended
        by its unit's share of it (still waiting for a reply, for example) is abandoned and
        logged by the unit; every thread is a daemon thread, so none keeps the process alive.
        Returns the ids of the units whose stop had not returned by the deadline (abandoned).
        """
        deadline = time.perf_counter() + max(timeout_s, 0.0)
        stoppers = [
            (
                robot_id,
                threading.Thread(
                    target=unit.stop,
                    kwargs={"timeout_s": max(timeout_s, 0.0) * 0.95},
                    name=f"cr3-close-{robot_id}",  # cr3-stop-<id> is the reserved Stop connection
                    daemon=True,
                ),
            )
            for robot_id, unit in self._units.items()
        ]
        for _robot_id, thread in stoppers:
            thread.start()
        for _robot_id, thread in stoppers:
            thread.join(max(deadline - time.perf_counter(), 0.0))
        return tuple(robot_id for robot_id, thread in stoppers if thread.is_alive())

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

    def refuse_commands_for_shutdown(self) -> None:
        """Tell every unit to refuse every command but ``stop`` and the shutdown's own (BOARD.md
        ruling 129(a)). One unit failing does not keep the others from it (logged)."""
        for robot_id, unit in self._units.items():
            try:
                unit.refuse_commands_for_shutdown()
            except Exception:  # noqa: BLE001 - every other unit must still be told
                _log.exception(
                    "robot %s could not be told to refuse commands for the shutdown",
                    robot_id,
                    extra={"robot_id": robot_id},
                )

    def stop_all(self, *, client_id: str | None, reason: str | None) -> tuple[StopResult, ...]:
        """Submit ``stop`` to every unit, in configuration order (``POST /stop``).

        Stop is accepted in every state and never waits for the robot. One unit failing does not
        keep Stop from the others.
        """
        results: list[StopResult] = []
        for robot_id, unit in self._units.items():
            command = Command(
                robot_id=robot_id,
                kind=CommandKind.STOP,
                params=MappingProxyType({"reason": reason}),
                origin="operator",
                client_id=client_id,
            )
            try:
                result = unit.submit(command)
            except Exception:  # noqa: BLE001 - Stop must still reach every other robot
                _log.exception(
                    "Stop could not be submitted to robot %s",
                    robot_id,
                    extra={"robot_id": robot_id},
                )
                snapshot = unit.snapshot()
                results.append(
                    StopResult(
                        robot_id,
                        snapshot.state,
                        sent_to_robot=False,
                        latched=snapshot.control.stop.latched,
                    )
                )
                continue
            data = result.data or {}
            results.append(
                StopResult(
                    robot_id=robot_id,
                    state=result.state,
                    sent_to_robot=data.get("sent_to_robot") is True,
                    latched=data.get("latched") is True,
                )
            )
        return tuple(results)

    def any_session_enabled(self) -> bool:
        """True while any robot is enabled by this server session (keep-awake, session.md 10.3)."""
        return any(unit.snapshot().control.session_enabled for unit in self._units.values())

    def touch_attendance(self) -> None:
        """Record that a browser is present now (session.md 9)."""
        self._attended_ns = time.perf_counter_ns()

    @property
    def attended_ns(self) -> int:
        """``time.perf_counter_ns()`` of the last ``touch_attendance`` (or of construction)."""
        return self._attended_ns
