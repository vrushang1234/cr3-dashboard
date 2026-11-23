"""Driver interfaces, commands and the driver registry (core.md section 3).

A robot driver is a factory registered under a name; it builds one robot unit per configured
robot. Nothing above the driver names a Dobot type. An end-effector driver describes the end
effector and builds the text of every exchange with it (core.md 3.3, gripper.md 3 to 8); the
``EndEffectorManager`` carries the exchanges out.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Final, Literal, Protocol

from backend.core.capabilities import Capability, CapabilityStatus
from backend.core.config import Config, EndEffectorConfig, RobotConfig
from backend.core.diagnostics import RobotDiagnostics, RobotDiagnosticsRows
from backend.core.events import EventBus
from backend.core.models import RobotModelSpec
from backend.core.recording import Recorder
from backend.core.snapshot import PlotSample, RobotSnapshot
from backend.core.state_machine import CommandKind, RobotState
from backend.robot import dh_ag145, wire
from backend.robot.errors import ProtocolError

__all__ = [
    "Command",
    "CommandOrigin",
    "CommandResult",
    "DhAg145Driver",
    "EndEffectorDescription",
    "EndEffectorDriver",
    "EndEffectorFeature",
    "RobotDriver",
    "RobotUnit",
    "end_effector_driver",
    "robot_driver",
]

# "server": a command the server built itself; only such a ``stop`` may carry a ``cause``
# (BOARD.md ruling 114(b)).
CommandOrigin = Literal["operator", "idle_timer", "shutdown", "server"]
EndEffectorFeature = Literal["home", "position", "force", "grasp_status"]


@dataclass(frozen=True, slots=True)
class Command:
    """A command for one robot, as the web layer or the server hands it to the core."""

    robot_id: str
    kind: CommandKind
    params: Mapping[str, Any]
    origin: CommandOrigin
    client_id: str | None


@dataclass(frozen=True, slots=True)
class CommandResult:
    """The outcome of admitting a command (core.md 7.3); not the robot's result.

    ``data`` carries plain values some commands return at once (M4 section 7.1): ``stop`` gives
    ``{"sent_to_robot": bool}``, ``set_speed`` gives ``{"fraction": float}``. A ``plan_void``
    refusal of ``run_plan`` by the core gives ``{"reason": str}`` (a session.md 7 reason); an
    ``at_limit`` refusal of ``jog_start`` gives ``{"joint": int}`` (1 to 6).
    """

    accepted: bool
    code: str | None  # the refusal code; None when accepted
    # the robot's state after the command was handled (an accepted one has taken effect)
    state: RobotState
    operation_id: str | None  # the operation it started, if any (M4)
    data: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class EndEffectorDescription:
    """What an end effector offers (core.md 3.3); the fields of the API's descriptor."""

    driver: str
    kind: Literal["gripper"]
    name: str
    features: tuple[EndEffectorFeature, ...]
    opening_min_permille: int  # 0 = fully closed
    opening_max_permille: int  # 1000 = fully open
    force_min_percent: int
    force_max_percent: int


class RobotUnit(Protocol):
    """One configured robot as the registry and the API see it (core.md 3.2)."""

    robot_id: str

    def start(self) -> None:
        """Start the unit's threads (none when ``monitor`` is not granted)."""
        ...

    def stop(self, *, timeout_s: float = 3.0) -> None:
        """Stop every thread and close every socket of the unit within ``timeout_s``."""
        ...

    def snapshot(self) -> RobotSnapshot:
        """The newest published snapshot; a plain reference read that never blocks."""
        ...

    def submit(self, command: Command) -> CommandResult:
        """Admit or refuse a command; never blocks on robot I/O."""
        ...

    def refuse_commands_for_shutdown(self) -> None:
        """Shutdown step 1 (session.md 10.1; BOARD.md ruling 129(a)): from the return of this
        call, every command is refused with ``shutting_down`` except ``stop`` and
        ``motion_stop`` (a command that only stops is always accepted: ruling 137(f)) and those
        of origin ``shutdown`` or ``server``. Decided under the same lock as a command's admission;
        never blocks on robot I/O; idempotent."""
        ...

    def plot_samples(self, after_seq: int, *, limit: int = 500) -> tuple[PlotSample, ...]:
        """The plot samples with a ``packet_seq`` above ``after_seq``, oldest first."""
        ...

    def capability_statuses(self) -> tuple[CapabilityStatus, ...]:
        """All nine capability statuses, in the order of core.md 3.1."""
        ...

    def recorder(self) -> Recorder:
        """The unit's telemetry recorder."""
        ...

    def diagnostics_view(self) -> RobotDiagnostics:
        """Copies of the diagnostic rings of core.md 12."""
        ...

    def diagnostics_rows(self) -> RobotDiagnosticsRows:
        """``diagnostics_view`` with its long fields made a row at a time as they are read."""
        ...

    def plan(self, plan_id: str) -> Mapping[str, Any] | None:
        """The plan ``plan_id`` as the api.md ``Plan`` in plain values, or None; never blocks."""
        ...

    def delete_plan(self, plan_id: str) -> bool:
        """Delete the plan ``plan_id``: it turns ``void`` with ``other_action`` (BOARD.md ruling
        65). False, and nothing changes, for an unknown or already void plan; never blocks."""
        ...

    def release_end_effector(self, timeout_s: float) -> bool:
        """Shutdown step 5 (session.md 10.1; M6 section 8.3): release the end effector's
        controller resources within ``timeout_s``. True when none is held afterwards. Writes no
        register."""
        ...


class EndEffectorDriver(Protocol):
    """An end-effector driver (core.md 3.3)."""

    name: str
    kind: Literal["gripper"]

    def implemented(self) -> bool:
        """True when this build implements the end effector's functions."""
        ...

    def describe(self, config: EndEffectorConfig) -> EndEffectorDescription:
        """The features and ranges of the configured end effector."""
        ...

    def create_master(self, slave_id: int) -> str:
        """The command that creates the controller's Modbus master for ``slave_id``."""
        ...

    def close_master(self, index: int) -> str:
        """The command that releases master ``index``."""
        ...

    def read_registers(self, index: int, address: int, count: int) -> str:
        """The command that reads ``count`` registers from ``address``; ``ValueError`` for a
        register the driver never reads."""
        ...

    def write_register(self, index: int, address: int, value: int) -> str:
        """The command that writes ``value`` to register ``address``; ``ValueError`` for a
        register or value the driver never writes."""
        ...

    def master_index(self, body: str) -> int | None:
        """The master index in the reply body of a create, or None when it holds none."""
        ...

    def register_values(self, body: str, address: int, count: int) -> tuple[int, ...] | None:
        """The values in the reply body of a read, or None unless there are exactly ``count``
        integers each in its register's range."""
        ...

    def is_register_read(self, command: str) -> bool:
        """True for a command this driver built that only reads registers (a ``QUERY`` job);
        False for a write, a create or a close (``COMMAND`` jobs, core.md 4.4)."""
        ...


class RobotDriver(Protocol):
    """A robot driver (core.md 3.2)."""

    name: str

    def models(self) -> Mapping[str, RobotModelSpec]:
        """The robot models this driver supports, by model name."""
        ...

    def implemented(self) -> frozenset[Capability]:
        """The capabilities this driver implements in this build."""
        ...

    def create(
        self,
        robot: RobotConfig,
        *,
        config: Config,
        granted: frozenset[Capability],
        simulated: bool,
        events: EventBus,
        data_dir: Path,
        end_effector: EndEffectorDriver | None,
        attendance: Callable[[], int] | None = None,
        server_instance_id: str | None = None,
    ) -> RobotUnit:
        """Build the robot unit of one configured robot. Opens no socket.

        ``attendance`` returns the ``time.perf_counter_ns()`` of the last attendance touch
        (session.md 9); without it the unit counts from its own construction.
        ``server_instance_id`` is the server run's instance id (BOARD.md ruling 94(a)).
        """
        ...


# The value each readable register may hold (gripper.md 4: a value outside it is a rejected
# exchange). The status registers keep their ranges, because the manager decides on them:
# 256, 512 and 769 read 0 or 1, 513 a grasp state, 514 a position (protocol.md 10). The two
# setting registers 257 and 259 are reported as read, any value a register can hold (BOARD.md
# ruling on T6.7 point 10).
_ANY_U16: Final = range(65536)
_READ_RANGES: Final[Mapping[int, range]] = MappingProxyType(
    {
        dh_ag145.REG_INITIALISE: range(2),
        dh_ag145.REG_FORCE: _ANY_U16,
        dh_ag145.REG_POSITION: _ANY_U16,
        dh_ag145.REG_INIT_STATE: range(2),
        dh_ag145.REG_GRIP_STATE: range(len(dh_ag145.GRASP_NAMES)),
        dh_ag145.REG_ACTUAL_POSITION: range(1001),
        dh_ag145.REG_INIT_DIRECTION: range(2),
    }
)
_MASTER_INDICES: Final = range(5)
# The name of the register read, taken from its builder (the layering test keeps command names
# out of backend/core).
_READ_NAME: Final = wire.command_name(wire.get_hold_regs_command(0, dh_ag145.REG_INIT_STATE, 1))


class DhAg145Driver:
    """The DH Robotics AG-105-145 gripper (core.md 3.3; gripper.md 3 to 8).

    Pure: the helpers only build and read the text of exchanges, from the register rules of
    ``backend.robot.dh_ag145`` and the builders of ``backend.robot.wire``. A register or value
    those rules refuse raises ``ValueError`` before any command text exists.
    """

    name: str = "dh_ag145"
    kind: Literal["gripper"] = "gripper"

    def implemented(self) -> bool:
        """Implemented from Phase 4 (M6)."""
        return True

    def describe(self, config: EndEffectorConfig) -> EndEffectorDescription:
        """Opening 0 (closed) to 1000 (fully open) per mille, force 20 to 100 percent."""
        return EndEffectorDescription(
            driver=self.name,
            kind=self.kind,
            name=config.name,
            features=("home", "position", "force", "grasp_status"),
            opening_min_permille=0,
            opening_max_permille=1000,
            force_min_percent=20,
            force_max_percent=100,
        )

    def create_master(self, slave_id: int) -> str:
        """``ModbusCreate`` of the controller's local master for ``slave_id`` (gripper.md 3)."""
        return wire.modbus_create_command(slave_id)

    def close_master(self, index: int) -> str:
        """``ModbusClose`` of master ``index``, 0 to 4."""
        return wire.modbus_close_command(index)

    def read_registers(self, index: int, address: int, count: int) -> str:
        """``GetHoldRegs`` of ``count`` registers from ``address``, each one the driver reads."""
        dh_ag145.check_read(address, count)
        return wire.get_hold_regs_command(index, address, count)

    def write_register(self, index: int, address: int, value: int) -> str:
        """``SetHoldRegs`` of one value; only 256 with 1, 257 with 20 to 100 and 259 with 0 to
        1000 are ever built (gripper.md 6)."""
        dh_ag145.check_write(address, value)
        return wire.set_hold_regs_command(index, address, (value,))

    def master_index(self, body: str) -> int | None:
        """The one integer 0 to 4 of a ``ModbusCreate`` reply; None for any other body."""
        try:
            (index,) = wire.parse_integers(body, 1)
        except ProtocolError:
            return None
        return index if index in _MASTER_INDICES else None

    def register_values(self, body: str, address: int, count: int) -> tuple[int, ...] | None:
        """Exactly ``count`` integers, each in its register's range; None otherwise."""
        dh_ag145.check_read(address, count)
        try:
            values = wire.parse_integers(body, count)
        except ProtocolError:
            return None
        for register, value in zip(range(address, address + count), values, strict=True):
            if value not in _READ_RANGES[register]:
                return None
        return values

    def is_register_read(self, command: str) -> bool:
        """True for a register read (a ``QUERY`` job); False for ``SetHoldRegs``,
        ``ModbusCreate`` and ``ModbusClose`` (``COMMAND`` jobs, core.md 4.4) and anything else."""
        try:
            return wire.command_name(command) == _READ_NAME
        except ValueError:
            return False


_END_EFFECTOR_DRIVERS: Final[Mapping[str, EndEffectorDriver]] = MappingProxyType(
    {"dh_ag145": DhAg145Driver()}
)


def robot_driver(name: str) -> RobotDriver:
    """The robot driver registered under ``name``; ``KeyError`` for an unknown name."""
    # Imported here: robot_core builds on the records of this module.
    from backend.core.robot_core import DOBOT_CR_V3_DRIVER  # noqa: PLC0415

    drivers: Mapping[str, RobotDriver] = {DOBOT_CR_V3_DRIVER.name: DOBOT_CR_V3_DRIVER}
    try:
        return drivers[name]
    except KeyError:
        raise KeyError(f"No robot driver is called {name!r}.") from None


def end_effector_driver(name: str) -> EndEffectorDriver:
    """The end-effector driver registered under ``name``; ``KeyError`` for an unknown name."""
    try:
        return _END_EFFECTOR_DRIVERS[name]
    except KeyError:
        raise KeyError(f"No end-effector driver is called {name!r}.") from None
