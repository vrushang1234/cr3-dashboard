"""Kinematics for the planner tests (M5 section 5.2): one on ``backend.sim.kinematics.ArmModel``
in the test process, with scripted failures, and one over the fake robot's dashboard port.

``ArmKinematics`` counts its calls and can be told to fail, offset or bend the answer of any
numbered call, so every check of motion.md 13.2 can be reached at every sample. ``WireKinematics``
asks the fake robot itself (``PositiveSolution``, ``InverseSolution``), so its failure modes
(``fk_fail_always``, ``ik_jump_after_calls`` ...) reach the planner exactly as the controller's
would.

Written from the specification only (``motion.md`` 13, 14; ``M5-phase3-motion.md`` 5.2).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from backend.control.planner import KinematicsFailure, PlanStart, PointTarget
from backend.robot.dashboard import ReadOnlyDashboard
from backend.robot.errors import CommandRejected, RobotError
from backend.safety.limits import JointLimits
from backend.sim.kinematics import (
    ArmModel,
    EulerConvention,
    NoSolution,
    Pose,
    euler_to_matrix,
    matrix_to_euler,
)

Joints = tuple[float, float, float, float, float, float]
Pose6 = tuple[float, float, float, float, float, float]

URDF = Path(__file__).resolve().parents[1] / "third_party/dobot/ros-6axis/cr3_robot.urdf"
Q0: Joints = (106.075073, 2.879166, 68.326088, 16.651398, -96.545937, 78.707039)
ZERO: Pose6 = (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
TOOL1: Pose6 = (10.0, -20.0, 80.0, 0.0, 0.0, 30.0)
USER1: Pose6 = (100.0, 50.0, -20.0, 0.0, 0.0, 25.0)
CONVENTIONS = {"xyz_fixed": EulerConvention.XYZ_FIXED, "zyx_fixed": EulerConvention.ZYX_FIXED}

_MODELS: dict[str, ArmModel] = {}


def model(convention: str = "xyz_fixed") -> ArmModel:
    if convention not in _MODELS:
        _MODELS[convention] = ArmModel.from_urdf(URDF, convention=CONVENTIONS[convention])
    return _MODELS[convention]


def urdf_limits(margin_deg: float = 2.0) -> JointLimits:
    pairs = model().joint_limits_deg
    return JointLimits(
        lower_deg=tuple(lo for lo, _ in pairs),  # type: ignore[arg-type]
        upper_deg=tuple(hi for _, hi in pairs),  # type: ignore[arg-type]
        margin_deg=margin_deg,
    )


@dataclass
class Call:
    kind: str  # "fk" or "ik"
    number: int  # 1, 2, 3 ... over both kinds
    joints: Joints | None
    pose: Pose6 | None
    user: int
    tool: int


@dataclass
class ArmKinematics:
    """The controller's kinematics, answered by ``ArmModel`` (the fake robot's own model).

    ``frames``: user and tool frame definitions by index. ``fail``: call number -> failure kind
    (``rejected``, ``error``, ``cancelled``). ``ik_bend``: call number -> joint offsets added to
    that ``ik`` answer. ``fk_bend``: call number -> (dx, dy, dz, extra rotation about the tool
    z axis in deg) added to that ``fk`` answer. ``fk_offset_mm`` / ``ik_offset_deg``: on every
    call (the fake robot's ``fk_offset_mm`` and ``ik_joint_offset_deg``, J1).
    """

    convention: str = "xyz_fixed"
    users: dict[int, Pose6] = field(default_factory=lambda: {0: ZERO, 1: USER1})
    tools: dict[int, Pose6] = field(default_factory=lambda: {0: ZERO, 1: TOOL1})
    fail: dict[int, str] = field(default_factory=dict)
    ik_bend: dict[int, tuple[float, ...]] = field(default_factory=dict)
    fk_bend: dict[int, tuple[float, float, float, float]] = field(default_factory=dict)
    fk_offset_mm: tuple[float, float, float] = (0.0, 0.0, 0.0)
    ik_offset_deg: float = 0.0
    on_call: Callable[[Call], None] | None = None
    calls: list[Call] = field(default_factory=list)

    @property
    def arm(self) -> ArmModel:
        return model(self.convention)

    def _record(self, call: Call) -> None:
        self.calls.append(call)
        if self.on_call is not None:
            self.on_call(call)
        kind = self.fail.get(call.number)
        if kind is not None:
            raise KinematicsFailure(kind, f"scripted failure of call {call.number}")  # type: ignore[arg-type]

    def fk(self, joints_deg: Joints, *, user: int, tool: int) -> Pose6:
        call = Call("fk", len(self.calls) + 1, tuple(joints_deg), None, user, tool)  # type: ignore[arg-type]
        self._record(call)
        pose = self.arm.fk(joints_deg, tool=Pose(*self.tools[tool]), user=Pose(*self.users[user]))
        x, y, z, rx, ry, rz = pose.as_tuple()
        x += self.fk_offset_mm[0]
        y += self.fk_offset_mm[1]
        z += self.fk_offset_mm[2]
        bend = self.fk_bend.get(call.number)
        if bend is not None:
            x, y, z = x + bend[0], y + bend[1], z + bend[2]
            rx, ry, rz = turned_about_tool_z((rx, ry, rz), bend[3], self.convention)
        return (x, y, z, rx, ry, rz)

    def ik(self, pose: Pose6, *, user: int, tool: int, seed_deg: Joints) -> Joints:
        call = Call("ik", len(self.calls) + 1, tuple(seed_deg), tuple(pose), user, tool)  # type: ignore[arg-type]
        self._record(call)
        try:
            q = list(
                self.arm.ik(
                    Pose(*pose),
                    seed_deg,
                    tool=Pose(*self.tools[tool]),
                    user=Pose(*self.users[user]),
                )
            )
        except NoSolution as exc:
            raise KinematicsFailure("rejected", "no solution") from exc
        q[0] += self.ik_offset_deg
        bend = self.ik_bend.get(call.number)
        if bend is not None:
            q = [a + b for a, b in zip(q, bend, strict=True)]
        return tuple(q)  # type: ignore[return-value]

    def count(self, kind: str) -> int:
        return sum(1 for c in self.calls if c.kind == kind)


def turned_about_tool_z(
    angles: tuple[float, float, float], deg: float, convention: str
) -> tuple[float, ...]:
    conv = CONVENTIONS[convention]
    r = euler_to_matrix(*angles, conv)
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    rz = np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
    return matrix_to_euler(r @ rz, conv)


class WireKinematics:
    """The planner's kinematics over the fake robot's dashboard port (one exchange per call)."""

    def __init__(self, dashboard: ReadOnlyDashboard) -> None:
        self.dashboard = dashboard
        self.calls = 0

    def fk(self, joints_deg: Joints, *, user: int, tool: int) -> Pose6:
        self.calls += 1
        try:
            return tuple(self.dashboard.positive_solution(joints_deg, user=user, tool=tool))  # type: ignore[return-value]
        except CommandRejected as exc:
            raise KinematicsFailure("rejected", str(exc)) from exc
        except RobotError as exc:
            raise KinematicsFailure("error", str(exc)) from exc

    def ik(self, pose: Pose6, *, user: int, tool: int, seed_deg: Joints) -> Joints:
        self.calls += 1
        try:
            return tuple(  # type: ignore[return-value]
                self.dashboard.inverse_solution(pose, user=user, tool=tool, joint_near_deg=seed_deg)
            )
        except CommandRejected as exc:
            raise KinematicsFailure("rejected", str(exc)) from exc
        except RobotError as exc:
            raise KinematicsFailure("error", str(exc)) from exc


def start_at(
    q0: Joints = Q0,
    *,
    user_index: int = 0,
    tool_index: int = 0,
    convention: str = "xyz_fixed",
    users: dict[int, Pose6] | None = None,
    tools: dict[int, Pose6] | None = None,
) -> PlanStart:
    """The view at admission: the arm at ``q0`` and the pose the controller reports for it."""
    users = users or {0: ZERO, 1: USER1}
    tools = tools or {0: ZERO, 1: TOOL1}
    pose = model(convention).fk(q0, tool=Pose(*tools[tool_index]), user=Pose(*users[user_index]))
    return PlanStart(
        joints_deg=q0,
        pose=pose.as_tuple(),
        user_index=user_index,
        tool_index=tool_index,
        user_frame=users[user_index],
        tool_frame=tools[tool_index],
    )


def point_at(
    q: Joints,
    *,
    user_index: int = 0,
    tool_index: int = 0,
    convention: str = "xyz_fixed",
    users: dict[int, Pose6] | None = None,
    tools: dict[int, Pose6] | None = None,
) -> PointTarget:
    users = users or {0: ZERO, 1: USER1}
    tools = tools or {0: ZERO, 1: TOOL1}
    pose = model(convention).fk(q, tool=Pose(*tools[tool_index]), user=Pose(*users[user_index]))
    return PointTarget(
        joints_deg=q,
        pose=pose.as_tuple(),
        user_index=user_index,
        tool_index=tool_index,
        user_frame=users[user_index],
        tool_frame=tools[tool_index],
    )


def tool_matrix(q: Joints, tool: Pose6, convention: str = "xyz_fixed") -> np.ndarray:
    """The 4x4 transform of the tool frame in the robot base (user frame 0)."""
    return model(convention).fk_matrix(q, tool=Pose(*tool))


def rotation_angle_deg(r: np.ndarray) -> float:
    c = (float(np.trace(r)) - 1.0) / 2.0
    return math.degrees(math.acos(max(-1.0, min(1.0, c))))


def axis_matrix(axis: str, deg: float) -> np.ndarray:
    c, s = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    if axis == "x":
        return np.array([[1.0, 0.0, 0.0], [0.0, c, -s], [0.0, s, c]])
    if axis == "y":
        return np.array([[c, 0.0, s], [0.0, 1.0, 0.0], [-s, 0.0, c]])
    return np.array([[c, -s, 0.0], [s, c, 0.0], [0.0, 0.0, 1.0]])
