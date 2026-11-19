"""A `stop` carries a cause only when the server itself built it (BOARD.md ruling 114(b)).

Only the server's own `stop` (origin `server`: a take-over or the shutdown whose halt did not stop
the arm) may ask for a fault latch with cause `halt_failed` (rulings 100 N3, 101 N7, 105, 108(c)).
A `cause` from any other origin is ignored: the latch is the operator's Stop, cause `operator`,
with its planned stop first (no `ResetRobot()` at the latch, ruling 74). Checked through every
door a client has:

- `POST /stop` with a body that names a cause;
- the control socket: a frame shaped as a `stop` that names a cause, and a `motion_stop` that
  names one, from the owner of a running jog;
- a command handed to the core with origin `operator` (and the other origins that are not the
  server's: `idle_timer`, `shutdown`) and a `cause`. This reaches inside the core: no client can
  hand the core a `Command` of its own making, which is exactly what the rule guards against
  should a door ever pass a client's field through.

The take-over's and the shutdown's own `halt_failed` are covered by
`tests/faults/test_motion_stop_faults.py`.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest

from backend.core.drivers import Command, CommandOrigin
from backend.core.state_machine import CommandKind
from tests.conftest import CoreFactory, ServerFactory
from tests.motionrig import MotionRig, build, enabled_rig
from tests.serverutil import ServerRig, request
from tests.support import wait_until
from tests.wsmotion import Tab, enable_robot, server_extra, server_fake

QUIET_S = 0.3  # a fault latch writes ResetRobot() within about 35 ms (ruling 78)


def _stop_events(events: Any, after_ns: int) -> list[Any]:
    found, _ = events.since(0, limit=5000)
    return [e for e in found if e.kind == "stop" and e.t_ns >= after_ns]


def _assert_operator_latch(events: Any, after_ns: int) -> None:
    latched = [e for e in _stop_events(events, after_ns) if e.data.get("what") == "latched"]
    assert len(latched) == 1, [e.data for e in latched]
    data = latched[0].data
    assert data["cause"] == "operator", f"a client's cause was taken (ruling 114(b)): {data}"
    assert data["phase"] != "reset_robot", f"a fault latch from a client's stop: {data}"


# -- through the core --------------------------------------------------------------------------


@pytest.mark.parametrize("origin", ["operator", "idle_timer", "shutdown"])
def test_a_cause_from_any_origin_but_the_server_is_ignored_by_the_core(
    core_factory: CoreFactory, origin: CommandOrigin
) -> None:
    """Reaches inside the core: a `Command` with a client's origin and a `cause` is handed to
    `RobotCore.submit` directly, since no door of the server lets a client build one."""
    rig: MotionRig = build(core_factory)
    t0 = time.perf_counter_ns()
    params = {"reason": "a client", "cause": "halt_failed"}
    result = rig.core.submit(Command(rig.robot_id, CommandKind.STOP, params, origin, "tab-a"))
    assert result.accepted, result
    _assert_operator_latch(rig.events, t0)
    assert rig.snap().control.stop.cause == "operator"
    time.sleep(QUIET_S)
    assert not rig.dashboard_named("resetrobot", t0), "ResetRobot() at a client's stop"


def test_the_servers_own_stop_with_a_cause_is_a_fault_latch(core_factory: CoreFactory) -> None:
    """The control of the test above: the same command with origin `server` is a fault latch,
    cause `halt_failed`, at the reset rung, with `ResetRobot()` at once (rulings 74, 105)."""
    rig = build(core_factory)
    t0 = time.perf_counter_ns()
    params = {"reason": "take over", "cause": "halt_failed"}
    result = rig.core.submit(Command(rig.robot_id, CommandKind.STOP, params, "server", None))
    assert result.accepted, result
    latched = rig.wait_stop_event("latched", t0, timeout_s=1.0)
    assert (latched.data["cause"], latched.data["phase"]) == ("halt_failed", "reset_robot")
    rig.wait_dashboard("resetrobot", t0, 1.0)


@pytest.mark.serial
def test_a_client_cause_during_a_jog_gives_the_planned_stop_first(
    core_factory: CoreFactory,
) -> None:
    """During a jog, a `stop` with origin `operator` and cause `halt_failed` is the operator's
    Stop: the motion ends `stop` after its planned stop, with no fault and no `ResetRobot()`
    (the arm stops by its planned stop). Reaches inside the core as the tests above."""
    rig = enabled_rig(core_factory)
    motion_id, result = rig.jog(1, 1)
    assert result.accepted, result
    rig.wait_fake_moving(1, 3.0)
    t0 = time.perf_counter_ns()
    params = {"reason": "a client", "cause": "halt_failed"}
    try:
        stopped = rig.core.submit(
            Command(rig.robot_id, CommandKind.STOP, params, "operator", "tab-a")
        )
        assert stopped.accepted, stopped
        end = rig.wait_motion_end(motion_id, 3.0)
    finally:
        rig.stop_heartbeats()
    assert end.data["end_reason"] == "stop", end.data
    assert rig.record(motion_id)["fault"] is None
    _assert_operator_latch(rig.events, t0)
    rig.wait_stop_event("at_rest", t0, timeout_s=3.0)
    assert not rig.dashboard_named("resetrobot", t0), "ResetRobot(): not the planned stop first"


# -- through the server ------------------------------------------------------------------------


@pytest.fixture
def tabs() -> Iterator[list[Tab]]:
    opened: list[Tab] = []
    yield opened
    for tab in opened:
        tab.close()


def _resets(server: ServerRig, after_ns: int) -> list[Any]:
    return [
        r for r in server.fakes[0].received() if r.name == "resetrobot" and r.time_ns > after_ns
    ]


@pytest.mark.serial
def test_no_client_door_carries_a_cause_into_a_stop(
    server_factory: ServerFactory, tabs: list[Tab]
) -> None:
    """`POST /stop` with a body naming a cause latches the operator's Stop; on the control socket
    a `stop`-shaped frame naming a cause latches nothing, and the owner's `motion_stop` naming
    one ends the jog as a release (ruling 115(f)) with no latch and no `ResetRobot()`."""
    server = server_factory(robots=1, fake_config=server_fake(), robot_extra=server_extra())
    events = server.runtime.registry.events
    tab = Tab(server, "tab-a")
    tabs.append(tab)
    enable_robot(server, "tab-a")
    # the control socket, a frame shaped as a stop with a cause: refused, nothing latched
    t0 = time.perf_counter_ns()
    tab.send({"type": "stop", "robot_id": "r0", "reason": "x", "cause": "halt_failed"})
    tab.wait_for(lambda m: m["type"] == "error", 2.0, "the frame refused")
    # the owner's motion_stop with a cause: a release
    motion_id = tab.start_jog(1, 1)
    beats = tab.heartbeats(motion_id)
    tab.wait_motion(motion_id, "started")
    wait_until(
        lambda: server.fakes[0].snapshot().servoj_total > 3, 3.0, "the jog streaming on the fake"
    )
    tab.send(
        {
            "type": "motion_stop",
            "robot_id": "r0",
            "motion_id": motion_id,
            "reason": "pointerup",
            "cause": "halt_failed",
        }
    )
    ended = tab.wait_motion(motion_id, "ended", 4.0)
    beats.set()
    assert ended["end_reason"] == "released", ended
    time.sleep(QUIET_S)
    assert not _stop_events(events, t0), [e.data for e in _stop_events(events, t0)]
    assert not _resets(server, t0)
    # POST /stop with a body naming a cause: the operator's Stop
    t1 = time.perf_counter_ns()
    response = request(
        server,
        "POST",
        "/stop",
        client_id="tab-a",
        json={"reason": "a client", "cause": "halt_failed"},
    )
    assert response.status_code == 200, response.text
    _assert_operator_latch(events, t1)
    state = request(server, "GET", "/robots/r0/state").json()["control"]["stop"]
    assert (state["latched"], state["cause"]) == (True, "operator"), state
    time.sleep(QUIET_S)
    assert not _resets(server, t1), "ResetRobot() at a client's Stop"
