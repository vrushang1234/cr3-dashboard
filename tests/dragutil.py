"""Drag mode through the real core against the fake robot, for the tests of M6 section 8.2 (T6.9).

Everything here uses public interfaces only: `RobotCore.submit`, `snapshot`, the event bus, and the
fake robot's public API (`received()`, `snapshot()`, its setters and faults). The "hand" that
moves the arm in drag mode is the fake robot's `set_joints` and `set_joint_speeds` (fake-robot.md
9.1). The attendance clock (`session.md` 4) is an input of the core: a test either keeps it
touched ("attended", the default here) or holds it at a time of its choosing.

Written from the specification only (`gripper.md` 11, `core.md` 6.2 and 7, `motion.md` 8.1 and
12, M6 sections 2, 6 and 8.2, `fake-robot.md` 9.1, BOARD.md rulings 59, 68, 74, 76, 83 to 86, 114,
117, 118 and 121).
"""

from __future__ import annotations

import math
import secrets
import time
from collections.abc import Mapping, Sequence
from typing import Any

from backend.core.capabilities import ALL_CAPABILITIES, CAPABILITY_PHASE, Capability
from backend.core.drivers import Command, CommandResult
from backend.core.events import Event
from backend.core.state_machine import CommandKind, RobotState
from tests.conftest import CoreFactory
from tests.motionrig import FAST, LIMITS_DEG, QUERIES, MotionRig, build
from tests.support import wait_until

# M6 section 6 and gripper.md 11 (the specified values).
DRAG_SPEED_LIMIT_FACTOR = 1.20
TOOL_SPEED_CAP_MM_S = 250.0  # the default tool cap (motion.md 2)
DRAG_SPEED_LIMIT_MM_S = DRAG_SPEED_LIMIT_FACTOR * TOOL_SPEED_CAP_MM_S  # 300 mm/s
DRAG_UNATTENDED_S = 10.0
DRAG_OPERATION_TIMEOUT_S = 3.0  # drag_start and drag_stop (core.md 7.4)
MARGIN_DEG = 3.0  # joint_limit_margin_deg, the default
START_TOL_DEG = 0.1  # motion.md 2
STEP_BOUND_DEG = 18.0 * 0.030 * 1.05  # the default joint cap x TICK_PERIOD_S x STEP_BOUND_FACTOR

# The Phase 3 grant: a robot whose Phase 3 has passed but not Phase 4 (session.md 8).
PHASE_3_GRANT: frozenset[Capability] = frozenset(
    c for c in ALL_CAPABILITIES if CAPABILITY_PHASE[c] <= 3
)
DRAG_COMMAND_NAMES = frozenset({"startdrag", "stopdrag"})

# gripper.md 11.3: the notices of the rules that end drag mode, and their texts.
LIMIT_NOTICE = "Drag mode was turned off because J{n} reached its limit margin. Jog it back inward."
UNATTENDED_NOTICE = "Drag mode was turned off because no browser tab holds control."
SESSION_NOTICE = (
    "Drag mode was turned off because the connection to the robot was interrupted. "
    "Press Enable before moving the arm."
)
# core.md 7.6, the derived reason drag_started_elsewhere.
ELSEWHERE_MESSAGE = (
    "The arm is in drag mode that this dashboard session did not start. "
    "Press Stop to turn drag mode off."
)
STILL = (0.0,) * 6


def soft_upper(joint: int) -> float:
    """motion.md 8.1: the soft upper limit of `joint` (1 to 6) with the rigs' limits."""
    return LIMITS_DEG[joint - 1][1] - MARGIN_DEG


def soft_lower(joint: int) -> float:
    return LIMITS_DEG[joint - 1][0] + MARGIN_DEG


class Attendance:
    """The attendance clock handed to the core: `None` means "touched just now" at every read;
    `hold(t_ns)` makes the last touch `t_ns` from then on."""

    def __init__(self) -> None:
        self.last_touch_ns: int | None = None

    def __call__(self) -> int:
        held = self.last_touch_ns
        return time.perf_counter_ns() if held is None else held

    def hold(self, t_ns: int) -> None:
        self.last_touch_ns = t_ns

    def touch_always(self) -> None:
        self.last_touch_ns = None


class DragRig(MotionRig):
    """A `MotionRig` with the helpers of the drag-mode tests."""

    attendance: Attendance

    # -- commands -------------------------------------------------------------------------------

    def drag_start(self, *, confirmation_ok: bool = True) -> CommandResult:
        result: CommandResult = self.submit(CommandKind.DRAG_START, confirmation_ok=confirmation_ok)
        return result

    def drag_stop(self) -> CommandResult:
        result: CommandResult = self.submit(CommandKind.DRAG_STOP)
        return result

    def server_command(self, kind: CommandKind, **params: Any) -> CommandResult:
        """A command the server built itself (origin `server`, ruling 114(b))."""
        result: CommandResult = self.core.submit(
            Command(self.robot_id, kind, params, "server", None)
        )
        return result

    def start_drag(self) -> int:
        """Turn on drag mode of ours from ENABLED_IDLE at rest; returns the time just before the
        command. Waits for the state DRAG and the operation's end."""
        self.wait_core_at_rest()
        t0 = time.perf_counter_ns()
        result = self.drag_start()
        assert result.accepted, result
        self.wait_state(RobotState.DRAG)
        self.wait_no_operation()
        assert self.snap().control.drag_ours
        return t0

    def end_drag(self) -> int:
        """`drag_stop` from the operator; waits for ENABLED_IDLE. Returns the time before it."""
        t0 = time.perf_counter_ns()
        result = self.drag_stop()
        assert result.accepted, result
        self.wait_no_operation()
        self.wait_state(RobotState.ENABLED_IDLE)
        assert not self.snap().control.drag_ours
        return t0

    def hand(self, speeds_deg_s: Sequence[float]) -> None:
        """The hand moves the arm at these joint speeds (until changed)."""
        self.fake.set_joint_speeds(list(speeds_deg_s))

    def let_go(self) -> None:
        self.fake.set_joint_speeds(list(STILL))

    def jog_refused(self, joint: int, direction: int) -> str | None:
        _, result = self.jog(joint, direction, heartbeats=False)
        assert not result.accepted, result
        return result.code

    def short_jog(self, joint: int, direction: int, hold_s: float = 0.2) -> str:
        """A jog that is accepted, held for `hold_s` and released; returns its motion id."""
        motion_id, result = self.jog(joint, direction)
        assert result.accepted, result
        time.sleep(hold_s)
        self.release(motion_id)
        self.stop_heartbeats()
        end = self.wait_motion_end(motion_id)
        assert end.data["end_reason"] == "released", end.data
        return motion_id

    def plan_goto_params(self) -> dict[str, Any]:
        """Parameters of a well-formed `plan_goto` to where the arm is now (M6 section 8.1)."""
        snap = self.fake.snapshot()
        return {
            "plan_id": secrets.token_urlsafe(24),
            "client_id": "tab-a",
            "path": "joint",
            "point_id": "6f1c0f0e-0000-4000-8000-000000000000",
            "point_revision": 1,
            "point": {
                "joints_deg": list(snap.joints_deg),
                "pose": list(snap.tool_pose),
                "user_index": 0,
                "tool_index": 0,
                "user_frame": [0.0] * 6,
                "tool_frame": [0.0] * 6,
            },
        }

    # -- observation ----------------------------------------------------------------------------

    def commands_after(self, after_ns: int) -> list[str]:
        """Names of the dashboard commands (not the periodic queries) received after `after_ns`."""
        return [r.name for r in self.dashboard_received(after_ns) if r.name not in QUERIES]

    def drag_commands(self, after_ns: int = 0) -> list[str]:
        return [n for n in self.commands_after(after_ns) if n in DRAG_COMMAND_NAMES]

    def notices(self, code: str, after_ns: int = 0) -> list[Event]:
        return [e for e in self.events_of("notice", after_ns) if e.data.get("code") == code]

    def drag_notices(self, after_ns: int = 0) -> list[Event]:
        return [
            e
            for e in self.events_of("notice", after_ns)
            if str(e.data.get("code", "")).startswith("drag_ended_")
        ]

    def operations(self, op: str, after_ns: int = 0) -> list[Event]:
        return [e for e in self.events_of("operation", after_ns) if e.data.get("op") == op]

    def operation_end(self, op: str, after_ns: int = 0, timeout_s: float = 6.0) -> Event:
        def ends() -> list[Event]:
            return [
                e
                for e in self.operations(op, after_ns)
                if e.data.get("what") in ("succeeded", "failed")
            ]

        wait_until(lambda: bool(ends()), timeout_s, f"the {op} operation to end")
        return ends()[0]

    def states_after(self, after_ns: int) -> list[str]:
        return [str(e.data["current"]) for e in self.state_events(after_ns)]

    def latches(self, after_ns: int = 0) -> list[Event]:
        return [e for e in self.stop_events(after_ns) if e.data.get("what") == "latched"]

    def tool_radius_mm(self) -> float:
        """The tool's distance from the J1 axis, from the fake robot's reported pose."""
        x, y = self.fake.snapshot().tool_pose[:2]
        return math.hypot(x, y)

    def j1_speed_for(self, tool_mm_s: float) -> float:
        """The J1 speed (deg/s) at which the tool moves at `tool_mm_s` (only J1 turning)."""
        return math.degrees(tool_mm_s / self.tool_radius_mm())


def drag_rig(
    core_factory: CoreFactory,
    *,
    robot_id: str = "r0",
    limits: Sequence[Sequence[float]] | None = LIMITS_DEG,
    granted: frozenset[Capability] = ALL_CAPABILITIES,
    robot_extra: Mapping[str, Any] | None = None,
    attendance: Attendance | None = None,
    enable: bool = True,
    **kwargs: Any,
) -> DragRig:
    """A core on a new fake robot (limits configured), attended, enabled unless `enable` is
    false."""
    clock = attendance if attendance is not None else Attendance()
    base = build(
        core_factory,
        robot_id=robot_id,
        limits=limits,
        fake_config=kwargs.pop("fake_config", FAST),
        robot_extra=robot_extra,
        granted=granted,
        attendance=clock,
        **kwargs,
    )
    rig = DragRig(base.rig, robot_id)
    rig.attendance = clock
    if enable and limits is None:  # no motion capability is available: no motion link to wait for
        rig.wait_core_at_rest()
        rig.operation(CommandKind.ENABLE, confirmation_ok=True)
        rig.wait_state(RobotState.ENABLED_IDLE)
    elif enable:
        rig.enable()
    return rig
