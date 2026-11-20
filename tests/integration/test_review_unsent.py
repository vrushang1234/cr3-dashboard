"""Rulings 13 and 17 to 20 of BOARD.md, at the core and the API: commands that were never written.

An UNSENT command is one still queued behind a slow request when the connection goes: nothing
was written to the robot. The recipe throughout: `alarm_refresh_s=30` so that no poll notices a
dead connection first, a slow `GetErrorID` reply to occupy the worker, the command queued behind
it, then the connection dropped. Each test would have failed before its fix.
"""

from __future__ import annotations

import socket
import time
from typing import Any

import pytest

from backend.core.drivers import Command
from backend.core.snapshot import StopPhase
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobotConfig, MultiClientPolicy
from tests.conftest import CoreFactory, CoreRig
from tests.phase2 import (
    FAST,
    command,
    snap,
    submit,
    to_enabled,
    wait_at_rest,
    wait_for_state,
    wait_operation_end,
)
from tests.serverutil import ServerRig
from tests.support import wait_until

POWERED_OFF = FakeRobotConfig(time_scale=20.0, initial_powered=False)
DRIFT = [5.0, 0.0, 0.0, 0.0, 0.0, 0.0]
SLOW_S = 1.5


def names(rig: CoreRig) -> list[str]:
    return [r.name for r in rig.fake.received()]


def count(rig: CoreRig, name: str) -> int:
    return names(rig).count(name)


def wait_count(rig: CoreRig, name: str, at_least: int, timeout_s: float = 5.0) -> None:
    wait_until(lambda: count(rig, name) >= at_least, timeout_s, f"{at_least} x {name}")


def stop(rig: CoreRig) -> None:
    assert rig.core.submit(command(CommandKind.STOP, "r0", client_id="c9", reason="t")).accepted


def block_the_worker(rig: CoreRig) -> None:
    """A slow GetErrorID in flight on the main connection; nothing else received since."""
    rig.fake.faults.reply_delay_by_command = {"geterrorid": SLOW_S}
    rig.fake.clear_received()
    assert submit(rig, CommandKind.REFRESH_ALARMS).accepted
    wait_count(rig, "geterrorid", 1)


def pending_kind(rig: CoreRig) -> str | None:
    operation = snap(rig).control.operation
    return None if operation is None else operation.kind


def barrier(rig: CoreRig) -> None:
    """Once this returns, every job queued ahead of (or above) a new query has been handled."""
    before = count(rig, "geterrorid")
    wait_until(lambda: snap(rig).dashboard.state.value == "up", 15.0, "dashboard up")
    rig.fake.faults.reply_delay_by_command = {}
    wait_until(lambda: submit(rig, CommandKind.REFRESH_ALARMS).accepted, 5.0, "refresh accepted")
    wait_count(rig, "geterrorid", before + 1, 15.0)
    time.sleep(0.1)


# kind -> (fake config, the name the robot would receive, state to reach first)
KINDS: dict[str, tuple[FakeRobotConfig, str, RobotState]] = {
    "enable": (FAST, "enablerobot", RobotState.DISABLED),
    "clear_error": (FAST, "clearerror", RobotState.ERROR),
    "power_on": (POWERED_OFF, "poweron", RobotState.POWERED_OFF),
}


def start_queued_operation(rig: CoreRig, kind: str) -> str:
    """The operation of `kind` pending, its first command queued unsent. Returns its wire name."""
    _, wire, state = KINDS[kind]
    wait_for_state(rig, RobotState.DISABLED if kind != "power_on" else RobotState.POWERED_OFF)
    if kind == "clear_error":
        wait_at_rest(rig)
        rig.fake.set_alarms(controller=[17])
        wait_for_state(rig, state)
    else:
        wait_at_rest(rig)
    block_the_worker(rig)
    command_kind = CommandKind(kind)
    params: dict[str, Any] = {"confirmation_ok": True} if kind == "enable" else {}
    assert submit(rig, command_kind, **params).accepted
    wait_until(lambda: pending_kind(rig) == kind, 3.0, f"{kind} pending")
    assert wire not in names(rig)  # queued behind the slow request: not written
    return wire


# -- job 1 and ruling 18: a truly unsent command, link down ---------------------------------------


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_command_still_queued_when_the_connection_drops_fails_link_lost_and_is_never_sent(
    core_factory: CoreFactory, kind: str
) -> None:
    rig = core_factory(robot_id="r0", fake_config=KINDS[kind][0], alarm_refresh_s=30.0)
    wire = start_queued_operation(rig, kind)
    rig.fake.drop_connections("dashboard")
    end = wait_operation_end(rig, kind, 8.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "link_lost")
    barrier(rig)  # after the reconnect: it is not sent late either
    assert wire not in names(rig)


# -- job 1 and ruling 1: Stop drops a queued, unsent command of a pending operation ---------------


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_stop_drops_the_queued_unsent_command_of_a_pending_operation(
    core_factory: CoreFactory, kind: str
) -> None:
    rig = core_factory(robot_id="r0", fake_config=KINDS[kind][0], alarm_refresh_s=30.0)
    wire = start_queued_operation(rig, kind)
    stop(rig)
    end = wait_operation_end(rig, kind, 8.0)
    assert (end.data["what"], end.data["code"]) == ("failed", "stopped")
    barrier(rig)  # the slow request is over and the queue has been served
    assert wire not in names(rig)  # the poll never sends it, so only a drop explains this
    assert "continue" not in names(rig)


# -- ruling 17: a queued DisableRobot survives the link loss and is sent after the reconnect ------


def start_queued_disable(rig: CoreRig, origin: str) -> None:
    """A disable of `origin` pending with its DisableRobot not yet written."""
    if origin == "operator":
        block_the_worker(rig)
        assert submit(rig, CommandKind.DISABLE).accepted
    elif origin == "exit":
        block_the_worker(rig)
        result = rig.core.submit(
            Command("r0", CommandKind.AUTO_DISABLE, {}, "shutdown", None)  # type: ignore[arg-type]
        )
        assert result.accepted, result.code
    else:  # the idle timer fires by itself; keep a slow request in flight until it does

        def keep_busy_until_the_timer_fires() -> bool:
            if count(rig, "geterrorid") == 0 or snap(rig).control.operation is None:
                rig.fake.faults.reply_delay_by_command = {"geterrorid": SLOW_S}
                submit(rig, CommandKind.REFRESH_ALARMS)
            return snap(rig).control.operation is not None

        rig.fake.clear_received()
        wait_until(keep_busy_until_the_timer_fires, 8.0, "the idle timer's own disable")
    wait_until(lambda: pending_kind(rig) == "disable", 3.0, "disable pending")
    assert "disablerobot" not in names(rig)  # not written yet


@pytest.mark.parametrize("origin", ["operator", "idle_timer", "exit"])
def test_a_disable_queued_when_the_dashboard_drops_is_sent_after_the_reconnect(
    core_factory: CoreFactory, origin: str
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=FAST,
        alarm_refresh_s=30.0,
        idle_disable_s=2.5 if origin == "idle_timer" else None,
    )
    to_enabled(rig)
    start_queued_disable(rig, origin)
    rig.fake.faults.reply_delay_by_command = {}
    rig.fake.drop_connections("dashboard")
    wait_until(lambda: "disablerobot" in names(rig), 10.0, "DisableRobot after the reconnect")
    wait_until(lambda: not rig.fake.snapshot().enabled, 10.0, "arm disabled")
    if origin != "idle_timer":
        end = wait_operation_end(rig, "disable", 8.0)
        assert (end.data["what"], end.data["code"]) == ("succeeded", None)
    assert snap(rig).control.session_enabled is False


# -- ruling 17 with the reserved Stop connection --------------------------------------------------


def test_a_stop_disable_rung_that_cannot_be_written_on_the_reserved_connection_goes_to_main(
    core_factory: CoreFactory,
) -> None:
    rig = core_factory(
        robot_id="r0",
        fake_config=FAST,
        alarm_refresh_s=30.0,
        robot_extra={"reserve_stop_connection": True},
    )
    to_enabled(rig)
    wait_until(
        lambda: any(r.connection_id == 2 for r in rig.fake.received()), 5.0, "reserved answered"
    )
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")
    rig.fake.faults.error_id_by_command = {"resetrobot": -1}  # the reset does not stop the arm
    rig.fake.faults.dashboard_multi_client = MultiClientPolicy.CLOSE_NEW  # no way back
    rig.fake.clear_received()
    stop(rig)

    def reset_on_reserved() -> bool:
        return any(r.name == "resetrobot" and r.connection_id == 2 for r in rig.fake.received())

    wait_until(reset_on_reserved, 6.0, "ResetRobot on the reserved connection")
    rig.fake.drop_connection("dashboard", 2)  # dead, but not yet noticed: the next write fails
    wait_until(lambda: "disablerobot" in names(rig), 8.0, "DisableRobot sent")
    sent = [r for r in rig.fake.received() if r.name == "disablerobot"]
    assert {r.connection_id for r in sent} == {1}  # the main connection
    wait_until(lambda: not rig.fake.snapshot().enabled, 5.0, "arm disabled")


# -- ruling 19: a Stop command that goes back to the queue, from either connection, is sent only
# if the sequence is not at rest (as BOARD.md ruling 127 reads it) ---------------------------------


def stop_with_reset_in_flight_on_the_reserved_connection(rig: CoreRig) -> None:
    to_enabled(rig)
    wait_until(
        lambda: any(r.connection_id == 2 for r in rig.fake.received()), 5.0, "reserved answered"
    )
    rig.fake.set_joint_speeds(DRIFT)
    wait_until(lambda: not snap(rig).control.at_rest, 3.0, "arm seen moving")
    # the reset is answered with an error after 3 s, so it neither stops the arm nor returns
    rig.fake.faults.error_id_by_command = {"resetrobot": -1}
    rig.fake.faults.reply_delay_by_command = {"resetrobot": 3.0}
    rig.fake.clear_received()
    stop(rig)
    wait_until(
        lambda: any(r.name == "resetrobot" and r.connection_id == 2 for r in rig.fake.received()),
        6.0,
        "ResetRobot in flight on the reserved connection",
    )


def reserved_core(core_factory: CoreFactory) -> CoreRig:
    return core_factory(
        robot_id="r0",
        fake_config=FAST,
        alarm_refresh_s=30.0,
        robot_extra={"reserve_stop_connection": True},
    )


def test_a_stop_command_back_in_the_queue_from_the_reserved_connection_is_not_sent_at_rest(
    core_factory: CoreFactory,
) -> None:
    rig = reserved_core(core_factory)
    stop_with_reset_in_flight_on_the_reserved_connection(rig)
    rig.fake.set_joint_speeds([0.0] * 6)  # the arm comes to rest while the reset is in flight
    wait_until(lambda: snap(rig).control.stop.phase is StopPhase.AT_REST, 4.0, "at_rest")
    rig.fake.faults.reply_delay_by_command = {}
    rig.fake.drop_connection("dashboard", 2)
    barrier(rig)
    assert [r.connection_id for r in rig.fake.received() if r.name == "resetrobot"] == [2]
    assert "disablerobot" not in names(rig)


def test_a_stop_command_back_in_the_queue_from_the_reserved_connection_is_sent_when_not_at_rest(
    core_factory: CoreFactory,
) -> None:
    rig = reserved_core(core_factory)
    stop_with_reset_in_flight_on_the_reserved_connection(rig)
    assert snap(rig).control.stop.phase is not StopPhase.AT_REST
    rig.fake.drop_connection("dashboard", 2)
    wait_until(
        lambda: any(r.name == "resetrobot" and r.connection_id == 1 for r in rig.fake.received()),
        8.0,
        "ResetRobot written again on the main connection",
    )


# -- ruling 20: Stop latches before its body arrives ----------------------------------------------


def test_a_stop_request_whose_body_stalls_has_latched_before_the_body_and_then_answers_200(
    server_factory: Any,
) -> None:
    rig: ServerRig = server_factory(robots=1)
    body = b'{"reason": "a slow body"}'
    head = (
        "POST /api/v1/stop HTTP/1.1\r\n"
        f"Host: {rig.host_header}\r\n"
        f"X-CR3-Token: {rig.token}\r\n"
        "X-CR3-Client: slow-tab\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n"
        "Connection: close\r\n\r\n"
    ).encode("ascii")
    with socket.create_connection(("127.0.0.1", rig.port), timeout=10.0) as sock:
        sock.sendall(head)  # the headers only; the body is held back
        wait_until(
            lambda: rig.runtime.registry.snapshot("r0").control.stop.latched,
            5.0,
            "Stop latched while the body is still missing",
        )
        sock.sendall(body)
        response = bytearray()
        while b"\r\n\r\n" not in response:
            chunk = sock.recv(4096)
            if not chunk:
                break
            response += chunk
    assert response.startswith(b"HTTP/1.1 200"), bytes(response[:80])
