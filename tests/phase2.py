"""Helpers for the Phase 2 tests: commands, operation events and waiting for states.

Everything here uses public interfaces only: `RobotCore.submit`, `RobotCore.snapshot`, the event
bus and the fake robot's public API.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from backend.core.capabilities import ALL_CAPABILITIES, Capability
from backend.core.drivers import Command, CommandResult
from backend.core.events import Event
from backend.core.registry import DeviceRegistry
from backend.core.snapshot import RobotSnapshot
from backend.core.state_machine import CommandKind, RobotState, StateInputs, derive_state
from backend.sim import FakeRobot, FakeRobotConfig
from tests.conftest import CoreRig
from tests.coreutil import config_document, make_config, robot_entry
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


def derived_state(rig: CoreRig) -> RobotState:
    """The state the derivation of core.md 7.2 gives for the inputs readable from the snapshot."""
    s = snap(rig)
    packet = s.feedback.packet if s.feedback is not None else None
    assert packet is not None
    control = s.control
    return derive_state(
        StateInputs(
            dashboard=s.dashboard,
            feedback_link=s.feedback_link,
            robot_type_ok=packet.robot_type == 3,
            robot_mode=packet.robot_mode,
            error_status=packet.error_status,
            run_queued_cmd=packet.run_queued_cmd,
            session_enabled=control.session_enabled,
            stop_latched=control.stop.latched,
            stop_cause=control.stop.cause,
            external_latched=control.external_latched,
            external_reason=control.external_reason,
            drag_ours=control.drag_ours,
            stream_active=control.motion is not None,
            queue_move_active=False,
            in_settle_time=False,
        )
    )[0]


def wait_state_is_derived(rig: CoreRig, timeout_s: float = 5.0) -> None:
    """After a fault the published state equals the derivation from the published inputs."""
    wait_until(lambda: snap(rig).state is derived_state(rig), timeout_s, "state == derivation")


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


def wait_operation_end(rig: CoreRig, kind: str, timeout_s: float = 8.0, nth: int = 0) -> Event:
    """The `succeeded` or `failed` event of the `nth` (from 0) operation of `kind` that ended."""

    def ended_events() -> list[Event]:
        return [e for e in operation_events(rig, kind) if e.data["what"] in ("succeeded", "failed")]

    wait_until(lambda: len(ended_events()) > nth, timeout_s, f"{kind} operation to end")
    return ended_events()[nth]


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


def make_registry(
    tmp_path: Path,
    fakes: list[FakeRobot],
    *,
    grants: dict[str, frozenset[Capability]] | None = None,
    simulated: frozenset[str] | None = None,
) -> DeviceRegistry:
    """A device registry over fake robots r0, r1, ... (all granted and simulated by default)."""
    entries = [
        robot_entry(
            f"r{i}",
            "127.0.0.1",
            address={
                "dashboard_port": f.dashboard_port,
                "motion_port": f.motion_port,
                "feedback_port": f.feedback_port,
            },
            alarm_refresh_s=0.5,
        )
        for i, f in enumerate(fakes)
    ]
    config = make_config(tmp_path / "cfg", config_document(robots=entries))
    ids = [f"r{i}" for i in range(len(fakes))]
    return DeviceRegistry(
        config,
        grants=grants if grants is not None else dict.fromkeys(ids, ALL_CAPABILITIES),
        simulated=simulated if simulated is not None else frozenset(ids),
        data_dir=tmp_path / "data",
    )


def sent_to_robot(rig: CoreRig, since: int = 0) -> list[str]:
    """Texts of the dashboard commands received (the fake robot's record), from index `since`."""
    return [r.text for r in rig.fake.received() if r.port == "dashboard"][since:]
