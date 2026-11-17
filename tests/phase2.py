"""Helpers for the Phase 2 tests: commands, operation events and waiting for states.

Everything here uses public interfaces only: `RobotCore.submit`, `RobotCore.snapshot`, the event
bus and the fake robot's public API.
"""

from __future__ import annotations

from typing import Any

from backend.core.drivers import Command, CommandResult
from backend.core.events import Event
from backend.core.snapshot import RobotSnapshot
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig
from tests.conftest import CoreRig
from tests.support import wait_until

# Slow operations of the fake robot run 20 times faster; every timing assertion that depends on
# a duration in seconds uses the real ones (core.md 7.4) through the operation timeouts, not these.
FAST = FakeRobotConfig(time_scale=20.0)
ENABLE_TEXT = "EnableRobot(1.300000,0.000000,0.000000,60.000000)"


def command(
    kind: CommandKind,
    robot_id: str = "r0",
    *,
    origin: str = "operator",
    client_id: str | None = "client-1",
    **params: Any,
) -> Command:
    return Command(robot_id, kind, params, origin, client_id)  # type: ignore[arg-type]


def submit(rig: CoreRig, kind: CommandKind, robot_id: str = "r0", **params: Any) -> CommandResult:
    return rig.core.submit(command(kind, robot_id, **params))


def wait_at_rest(rig: CoreRig, timeout_s: float = 5.0) -> None:
    wait_until(lambda: snap(rig).control.at_rest, timeout_s, "arm at rest")


def enable(rig: CoreRig, robot_id: str = "r0", *, rest: bool = True) -> CommandResult:
    """Submit `enable` with a valid confirmation, once the arm has been seen at rest."""
    if rest:
        wait_at_rest(rig)
    return submit(rig, CommandKind.ENABLE, robot_id, confirmation_ok=True)


def snap(rig: CoreRig) -> RobotSnapshot:
    return rig.core.snapshot()


def wait_for_state(rig: CoreRig, state: RobotState, timeout_s: float = 5.0) -> RobotSnapshot:
    wait_until(lambda: snap(rig).state is state, timeout_s, f"state {state.value}")
    return snap(rig)


def operation_events(rig: CoreRig, kind: str | None = None) -> list[Event]:
    events, _ = rig.events.since(0, limit=5000)
    out = [e for e in events if e.kind == "operation"]
    if kind is not None:
        out = [e for e in out if e.data.get("op") == kind]
    return out


def wait_operation_end(rig: CoreRig, kind: str, timeout_s: float = 8.0) -> Event:
    """The `succeeded` or `failed` event of the first operation of `kind` that has ended."""

    def ended() -> bool:
        return any(e.data["what"] in ("succeeded", "failed") for e in operation_events(rig, kind))

    wait_until(ended, timeout_s, f"{kind} operation to end")
    return next(e for e in operation_events(rig, kind) if e.data["what"] in ("succeeded", "failed"))


def wait_no_operation(rig: CoreRig, timeout_s: float = 8.0) -> None:
    wait_until(lambda: snap(rig).control.operation is None, timeout_s, "no pending operation")


def to_enabled(rig: CoreRig, robot_id: str = "r0") -> None:
    """Take a disabled arm to ENABLED_IDLE through the ordinary command."""
    wait_for_state(rig, RobotState.DISABLED)
    result = enable(rig, robot_id)
    assert result.accepted, result.code
    wait_for_state(rig, RobotState.ENABLED_IDLE)
    wait_no_operation(rig)


def received_names(rig: CoreRig) -> list[str]:
    return [r.name for r in rig.fake.received()]


def sent_to_robot(rig: CoreRig, since: int = 0) -> list[str]:
    """Texts of the dashboard commands received (the fake robot's record), from index `since`."""
    return [r.text for r in rig.fake.received() if r.port == "dashboard"][since:]
