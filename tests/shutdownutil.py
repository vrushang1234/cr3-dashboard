"""The shutdown sequence of `session.md` 10.1 with Phase 4 on the robots (M6 section 9.4, T6.16).

A real `ServerRuntime` on fake robots (`tests/serverutil.py`, without the web server: the
shutdown thread does not depend on it, `session.md` 10.1), its robots driven through their
units' public `submit`/`snapshot` (the `DragRig` helpers of `tests/dragutil.py`), and the
shutdown requested and awaited the way the existing shutdown tests do it
(`ServerRuntime.request_shutdown`, `wait_shutdown`). What a test judges by: the fake robot's
own record of what arrived and when (`received()`, `snapshot()`), the events, the server's log
and the time the shutdown took.

Written from the specification only: `session.md` 10.1, `gripper.md` 3 and 11.4, `core.md`
7.4, M6 sections 1, 2, 8.2, 8.3, 9.4 and 13, BOARD.md rulings 101 (N7), 105, 114(b), 117, 121,
124.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from backend.api.app import create_app
from backend.api.runtime import RuntimeOptions, ServerRuntime
from backend.core.state_machine import CommandKind, RobotState
from backend.sim import FakeRobot
from backend.sim.records import ReceivedCommand
from tests.coreutil import config_document, make_config, robot_entry
from tests.dragutil import Attendance, DragRig
from tests.motionrig import LIMITS_DEG, QUERIES
from tests.serverutil import ServerRig
from tests.support import wait_until

# session.md 10.1 and M6 section 9.4 (the specified values, not the product's constants).
TOTAL_S = 4.0  # the whole sequence; the cap on every step
HALT_BUDGET_S = 1.5  # step 2
DRAG_STOP_BUDGET_S = 0.5  # step 3 (gripper.md 2)
DISABLE_BUDGET_S = 1.5  # step 4
DRAG_FAILED_STEP4_UNTIL_S = 3.5  # step 4 of a robot whose drag mode did not end, from the request
RELEASE_BUDGET_S = 0.3  # step 5
THREADS_BUDGET_S = 0.5  # step 6
DRAG_FAILED_EXIT_S = 4.5  # M6 9.4 criterion (2)
# The provisional Stop rungs (motion.md 12): ResetRobot() 1.5 s after the latch, DisableRobot()
# 1.0 s after that; with the latch 0.5 s after the request, 2.0 s and 3.0 s (session.md 10.1).
STOP_PLANNED_TIMEOUT_S = 1.5
STOP_RESET_TIMEOUT_S = 1.0
# What the existing shutdown tests allow above a specified time (tests/faults/
# test_motion_stop_faults.py: "4000.0 + 300.0"): the thread's own wake-ups, the fake robot's
# 8 ms packets and the supervisor's 20 ms cycle.
EXIT_SLACK_S = 0.3
# The tolerance on one arrival time against a rung of the Stop sequence (tests/motionrig.py).
RUNG_TOL_S = 0.1
# The tolerance on the end of a step against its budget: the step's own join slack, a wake-up
# and one supervisor cycle.
STEP_TOL_S = 0.1

LIMITS = {"joint_limits_deg": [list(pair) for pair in LIMITS_DEG]}
GRIPPER = {"end_effector": {"driver": "dh_ag145"}}
RESERVED = {"reserve_stop_connection": True}
MODBUS = frozenset({"modbuscreate", "modbusclose", "getholdregs", "setholdregs"})
DRAG = frozenset({"startdrag", "stopdrag"})


# -- building --------------------------------------------------------------------------------------


def robot_rigs(server: ServerRig) -> list[DragRig]:
    """One `DragRig` per robot of `server`, over its unit (public `submit`/`snapshot`), after its
    links are up."""
    rigs: list[DragRig] = []
    for index, robot_id in enumerate(server.robot_ids):
        unit = server.runtime.registry.unit(robot_id)
        base = SimpleNamespace(
            core=unit, fake=server.fakes[index], events=server.runtime.registry.events
        )
        rig = DragRig(base, robot_id)  # type: ignore[arg-type]
        rig.attendance = Attendance()
        wait_until(
            lambda u=unit: u.snapshot().state is not RobotState.DISCONNECTED, 8.0, "links up"
        )
        rigs.append(rig)
    return rigs


def runtime_on(
    tmp_path: Path, fakes: Sequence[FakeRobot], robot_extra: dict[str, Any] | None = None
) -> ServerRig:
    """A new server run (no web server) on fake robots that are already running: the "next
    start" of M6 9.4 criterion (3). As `tests/serverutil.build_server`, but the fakes are given
    (and stay owned by the caller: the returned rig lists none, so stopping it stops none)."""
    ids = [f"r{i}" for i in range(len(fakes))]
    entries = [
        robot_entry(
            robot_id,
            "127.0.0.1",
            address={
                "dashboard_port": fake.dashboard_port,
                "motion_port": fake.motion_port,
                "feedback_port": fake.feedback_port,
            },
            alarm_refresh_s=0.5,
            **(robot_extra or {}),
        )
        for robot_id, fake in zip(ids, fakes, strict=True)
    ]
    config_dir = tmp_path / "cfg"
    config = make_config(config_dir, config_document(robots=entries))
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    runtime = ServerRuntime(
        RuntimeOptions(
            config=config,
            config_path=config_dir / "config.yaml",
            data_dir=data_dir,
            port=port,
            simulated=frozenset(ids),
            sim_processes={},
            ui_dir=None,
        )
    )
    runtime.start()
    rig = ServerRig(runtime, create_app(runtime), port, [], data_dir, robot_ids=ids)
    for robot_id in ids:
        wait_until(
            lambda rid=robot_id: runtime.registry.snapshot(rid).dashboard.state.value == "up",
            10.0,
            f"{robot_id} dashboard up",
        )
    return rig


# -- the shutdown ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Exit:
    """One shutdown: when it was requested and when `wait_shutdown` came back."""

    t_request_ns: int
    t_done_ns: int

    @property
    def total_s(self) -> float:
        return (self.t_done_ns - self.t_request_ns) / 1e9

    def at_s(self, t_ns: int) -> float:
        """Seconds from the request to `t_ns`."""
        return (t_ns - self.t_request_ns) / 1e9


def shut_down(server: ServerRig, wait_s: float = 8.0) -> Exit:
    """Request the shutdown (as `test_review_exit.py` and `test_motion_stop_faults.py` do) and
    wait for the sequence to finish."""
    t_request_ns = time.perf_counter_ns()
    server.runtime.request_shutdown("test")
    assert server.runtime.wait_shutdown(wait_s), f"the shutdown did not finish within {wait_s} s"
    return Exit(t_request_ns, time.perf_counter_ns())


def assert_inside_total(exit_: Exit, bound_s: float = TOTAL_S) -> None:
    assert exit_.total_s <= bound_s + EXIT_SLACK_S, (
        f"the shutdown took {exit_.total_s:.3f} s (bound {bound_s} s + {EXIT_SLACK_S} s slack)"
    )


# -- what the fake robot received ------------------------------------------------------------------


def after(fake: FakeRobot, t_ns: int) -> list[ReceivedCommand]:
    """Every dashboard command the fake received at or after `t_ns`, oldest first."""
    return [r for r in fake.received() if r.port == "dashboard" and r.time_ns >= t_ns]


def commands(fake: FakeRobot, t_ns: int = 0) -> list[ReceivedCommand]:
    """As `after`, without the periodic queries."""
    return [r for r in after(fake, t_ns) if r.name not in QUERIES]


def names(records: Iterable[ReceivedCommand]) -> list[str]:
    return [r.name for r in records]


def timeline(fake: FakeRobot, exit_: Exit) -> list[tuple[str, float]]:
    """`(name, seconds after the request)` of every dashboard command after the request; for
    messages."""
    return [(r.name, round(exit_.at_s(r.time_ns), 3)) for r in after(fake, exit_.t_request_ns)]


def first(fake: FakeRobot, name: str, t_ns: int) -> ReceivedCommand:
    found = [r for r in after(fake, t_ns) if r.name == name]
    assert found, f"no {name} after the request: {names(after(fake, t_ns))}"
    return found[0]


def modbus(fake: FakeRobot, t_ns: int = 0) -> list[ReceivedCommand]:
    return [r for r in after(fake, t_ns) if r.name in MODBUS]


def masters_held(fake: FakeRobot) -> int:
    return sum(fake.snapshot().modbus_masters)


# -- the gripper -----------------------------------------------------------------------------------


def connect_gripper(rig: DragRig) -> None:
    """Connect gripper (M6 8.3; allowed in DISABLED and ENABLED_UNCLAIMED), until `comms` ok."""
    rig.wait_core_at_rest()
    result = rig.submit(CommandKind.GRIPPER_CONNECT)
    assert result.accepted, result
    wait_until(
        lambda: (view := rig.snap().end_effector) is not None and view.comms == "ok",
        8.0,
        "the gripper connected",
    )


def hold_object(rig: DragRig, width_permille: int = 500) -> None:
    """Home (with its confirmation), then close on an object of `width_permille`."""
    result = rig.submit(CommandKind.GRIPPER_HOME, confirmation_ok=True)
    assert result.accepted, result
    wait_until(
        lambda: (view := rig.snap().end_effector) is not None and view.homed and not view.homing,
        10.0,
        "the gripper homed",
    )
    rig.fake.set_gripper_object(width_permille)
    result = rig.submit(CommandKind.GRIPPER_MOVE, opening_permille=0, force_percent=None)
    assert result.accepted, result
    wait_until(lambda: rig.fake.snapshot().gripper_state == 2, 8.0, "the object caught")
