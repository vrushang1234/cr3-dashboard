"""The planner: Cartesian steps, joint go-to and linear go-to (motion.md 13, 14, 17).

A plan is made from one feedback view taken at admission (``PlanStart``). Nothing moves: the
planner only asks the controller's own forward and inverse kinematics (``Kinematics``, one
dashboard ``QUERY`` job per call) and checks every answer. Wherever a check cannot be shown to
hold, the plan is refused (``PlanRefused``); the planner never guesses in favour of a plan.

- **Self-check** (kinematics in use): ``fk(q0, u, t)`` agrees with the view's pose; for straight
  lines ``ik(P_0, seed=q0)`` returns ``q0`` within ``IK_SELF_TOL_DEG``.
- **Samples** ``i = 1 ... N-1``, in order, the first failure refusing the plan:
  K1 ``ik`` succeeds (lines) · K2 the limit rule against the previous sample · K3 no joint jump
  (lines) · K4 ``fk`` agrees with the intended pose (``FK_POS_TOL_MM``, ``FK_ANGLE_TOL_DEG``).
- Planning stops at the first failed call, so at most one impossible pose is asked for per plan.

Orientations are always compared as rotations (the angle between them), never angle by angle
(BOARD.md ruling 39). Where the poses compared both carry the controller's own angles, they are
compared under **both** conventions and must agree under each; where the intended pose's angles
were computed here from the verified convention, they are compared under that convention.

Thread: the planning thread of one robot. A ``Planner`` keeps no state between plans.
"""

import itertools
import math
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final, Literal, Protocol, get_args

from backend.control.path import JointPath, Joints, PathMetrics, path_metrics
from backend.control.rotation import (
    Convention,
    Matrix,
    angle_between_deg,
    axis_rotation,
    euler_to_matrix,
    interpolate,
    matrix_to_euler,
    multiply,
    rotate,
)
from backend.safety.limits import JointLimits, step_allowed
from backend.safety.speed import tool_travel_bound_mm

__all__ = [
    "FK_ANGLE_TOL_DEG",
    "FK_POS_TOL_MM",
    "FRAME_TOL",
    "IK_SELF_TOL_DEG",
    "JOINT_SAMPLE_DEG",
    "LINE_JUMP_MAX_DEG",
    "LINE_JUMP_MIN_DEG",
    "LINE_MAX_ROTATION_DEG",
    "LINE_MIN_SEGMENTS",
    "LINE_SAMPLE_DEG",
    "LINE_SAMPLE_MM",
    "PATH_MAX_SAMPLES",
    "PLAN_REFUSAL_CODES",
    "PLAN_TIMEOUT_S",
    "STEP_MAX_DEG",
    "STEP_MAX_MM",
    "STRAIGHT_LINE_OFF_MESSAGE",
    "Kinematics",
    "KinematicsFailure",
    "PlanRefused",
    "PlanStart",
    "PlannedPath",
    "Planner",
    "PointTarget",
    "Pose6",
]

Pose6 = tuple[float, float, float, float, float, float]
"""A pose as the controller gives it: x, y, z in mm, then rx, ry, rz in deg."""

JOINT_SAMPLE_DEG: Final = 2.0
"""Sampling of joint paths: the largest joint change per sample, deg (motion.md 2)."""
LINE_SAMPLE_MM: Final = 2.0
"""Sampling of straight lines, mm."""
LINE_SAMPLE_DEG: Final = 0.5
"""Sampling of orientation change on a straight line, deg."""
LINE_MIN_SEGMENTS: Final = 4
"""A straight line has at least this many segments."""
LINE_JUMP_MAX_DEG: Final = 3.0
"""Largest joint change between neighbouring line samples at nominal spacing, deg."""
LINE_JUMP_MIN_DEG: Final = 0.3
"""K3's bound is never below this, deg (motion.md 13.2)."""
LINE_MAX_ROTATION_DEG: Final = 170.0
"""A straight line turning the tool further is refused, deg."""
PATH_MAX_SAMPLES: Final = 2000
"""A path with more samples is refused (``controller_error``)."""
FK_POS_TOL_MM: Final = 0.05
"""Position agreement required of the controller's kinematics, mm (straight-line distance)."""
FK_ANGLE_TOL_DEG: Final = 0.01
"""Orientation agreement required of the controller's kinematics, deg (angle between rotations)."""
IK_SELF_TOL_DEG: Final = 0.02
"""``ik`` of the present pose against the present joints, deg per joint."""
FRAME_TOL: Final = 0.001
"""Frame definitions are equal within this, per component (mm or deg)."""
PLAN_TIMEOUT_S: Final = 20.0
"""A plan not finished by then is refused (``controller_error``), s."""
STEP_MAX_MM: Final = 10.0
"""A translation step is at most this long, mm (motion.md 11: a click motion is bounded)."""
STEP_MAX_DEG: Final = 5.0
"""A rotation step turns at most this far, deg."""

PLAN_REFUSAL_CODES: Final = (
    "no_solution",
    "joint_limit",
    "singularity",
    "kinematics_mismatch",
    "orientation_unverified",
    "frames_changed",
    "controller_error",
    "cancelled",
)
"""The ``PlanRefusal`` codes of ``api.md`` 5.5."""

STRAIGHT_LINE_OFF_MESSAGE: Final = (
    "Straight-line motion is switched off for this robot, because its kinematics commands did "
    "not pass the Phase 0 check. Joint jog and joint moves still work."
)
"""The refusal message of motion.md 17."""

_ORIENTATION_UNVERIFIED_MESSAGE: Final = (
    "The robot's angle convention has not been verified, so a step that turns the tool or "
    "follows the gripper's axes, or a straight line that turns the tool, is refused. Jog the "
    "arm through at least three clearly different tool orientations, then plan again. Joint jog, "
    "joint moves and steps along the base axes still work."
)

type FailureKind = Literal["rejected", "error", "cancelled"]

_FAILURE_KINDS: Final = ("rejected", "error", "cancelled")
_CONVENTIONS: Final[tuple[Convention, ...]] = get_args(Convention)
_LINEAR_AXES: Final = {"x": 0, "y": 1, "z": 2}
_ROTATION_AXES: Final[dict[str, Literal["x", "y", "z"]]] = {"rx": "x", "ry": "y", "rz": "z"}
_JOINT_COUNT: Final = 6
_FRAME_INDEX_MAX: Final = 9


# --------------------------------------------------------------------------------------------
# Exceptions and the kinematics port
# --------------------------------------------------------------------------------------------


class KinematicsFailure(Exception):
    """A kinematics call did not give an answer (motion.md 13.1).

    ``kind``: ``rejected`` (the controller answered with a non-zero ErrorID), ``error`` (a
    timeout, a lost link, a malformed reply, ``busy``) or ``cancelled`` (the plan was cancelled or
    its session was reset).
    """

    kind: FailureKind
    message: str

    def __init__(self, kind: FailureKind, message: str = "") -> None:
        if kind not in _FAILURE_KINDS:
            raise ValueError(f"unknown kinematics failure kind {kind!r}")
        super().__init__(message or kind)
        self.kind = kind
        self.message = message


class Kinematics(Protocol):
    """The controller's kinematics (motion.md 13.1); each call is one dashboard ``QUERY`` job.

    Joints in deg; poses as ``Pose6`` in the user frame ``user`` with the tool frame ``tool``
    (indices 0 to 9). A call that gets no answer raises ``KinematicsFailure``.
    """

    def fk(self, joints_deg: Joints, *, user: int, tool: int) -> Pose6:
        """``PositiveSolution(j1..j6, user, tool)``."""
        ...

    def ik(self, pose: Pose6, *, user: int, tool: int, seed_deg: Joints) -> Joints:
        """``InverseSolution(x, y, z, rx, ry, rz, user, tool, 1, {seed})``."""
        ...


class PlanRefused(Exception):
    """A plan was refused: ``code`` is an ``api.md`` ``PlanRefusal`` code; ``message`` says why and
    where; ``sample_index`` is the failing sample (0 for the self-check); ``joint`` is 1 to 6;
    ``pose`` is the intended pose of the failing sample, where one exists."""

    code: str
    message: str
    sample_index: int | None
    joint: int | None
    pose: Pose6 | None

    def __init__(
        self,
        code: str,
        message: str,
        *,
        sample_index: int | None = None,
        joint: int | None = None,
        pose: Pose6 | None = None,
    ) -> None:
        if code not in PLAN_REFUSAL_CODES:
            raise ValueError(f"unknown plan refusal code {code!r}")
        if joint is not None and not 1 <= joint <= _JOINT_COUNT:
            raise ValueError(f"joint must be 1 to 6, got {joint!r}")
        super().__init__(message)
        self.code = code
        self.message = message
        self.sample_index = sample_index
        self.joint = joint
        self.pose = pose


# --------------------------------------------------------------------------------------------
# Inputs and the result
# --------------------------------------------------------------------------------------------


def _number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must hold numbers")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must hold finite numbers, got {number!r}")
    return number


def _six(values: Sequence[float], name: str) -> tuple[float, float, float, float, float, float]:
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{name} must be six numbers")
    try:
        items = list(values)
    except TypeError as exc:
        raise ValueError(f"{name} must be six numbers") from exc
    if len(items) != _JOINT_COUNT:
        raise ValueError(f"{name} must be six numbers, got {len(items)}")
    a, b, c, d, e, f = (_number(item, name) for item in items)
    return (a, b, c, d, e, f)


def _frame_index(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _FRAME_INDEX_MAX:
        raise ValueError(f"{name} must be an integer from 0 to {_FRAME_INDEX_MAX}, got {value!r}")
    return value


def _normalise_view(view: object) -> None:
    """Validate and normalise the six fields shared by ``PlanStart`` and ``PointTarget``."""
    for name in ("joints_deg", "pose", "user_frame", "tool_frame"):
        object.__setattr__(view, name, _six(getattr(view, name), name))
    for name in ("user_index", "tool_index"):
        _frame_index(getattr(view, name), name)


@dataclass(frozen=True, slots=True)
class PlanStart:
    """The view taken at admission: joints (deg), pose, active frame indices and definitions.

    Refuses (``ValueError``) anything but six finite numbers per vector and indices 0 to 9.
    """

    joints_deg: Joints
    pose: Pose6
    user_index: int
    tool_index: int
    user_frame: Pose6
    tool_frame: Pose6

    def __post_init__(self) -> None:
        _normalise_view(self)


@dataclass(frozen=True, slots=True)
class PointTarget:
    """A saved point (M6): its joints (deg), pose, and the frames it was taught in.

    Refuses (``ValueError``) anything but six finite numbers per vector and indices 0 to 9.
    """

    joints_deg: Joints
    pose: Pose6
    user_index: int
    tool_index: int
    user_frame: Pose6
    tool_frame: Pose6

    def __post_init__(self) -> None:
        _normalise_view(self)


@dataclass(frozen=True, slots=True)
class PlannedPath:
    """A plan that passed every check (motion.md 13.4).

    ``end_pose`` is the controller's pose of the last sample in the frames ``user_index`` and
    ``tool_index`` the kinematics calls used (for a step: user frame 0), or the point's stored
    pose without kinematics. ``tool_travel_mm`` is the sum of the segments' tool travel;
    ``joint_travel_deg[j]`` the sum of joint ``j``'s absolute changes. ``used_convention`` is the
    angle convention the plan relied on, or ``None``. ``call_ms_median`` is 0 when no call was
    made.
    """

    kind: Literal["cartesian_step", "goto_joint", "goto_linear"]
    run_mode: Literal["click", "hold"]
    path: JointPath
    metrics: PathMetrics
    start_joints_deg: Joints
    end_pose: Pose6
    user_index: int
    tool_index: int
    tool_travel_mm: float
    joint_travel_deg: Joints
    used_convention: Convention | None
    kinematics_calls: int
    call_ms_median: float


# --------------------------------------------------------------------------------------------
# Formatting for messages
# --------------------------------------------------------------------------------------------


def _fmt_pose(pose: Sequence[float]) -> str:
    return "(" + ", ".join(f"{value:.3f}" for value in pose) + ")"


def _no_progress(_fraction: float) -> None:
    """The default progress callback: does nothing."""


# --------------------------------------------------------------------------------------------
# One plan's calls, clock and checks
# --------------------------------------------------------------------------------------------


class _Run:
    """The state of one plan: its start time, its calls and their durations."""

    def __init__(self, kinematics: Kinematics | None) -> None:
        self._kinematics = kinematics
        self._started_s = time.perf_counter()
        self.durations_ms: list[float] = []

    def check_time(self) -> None:
        """Refuse ``controller_error`` once the plan has taken longer than ``PLAN_TIMEOUT_S``."""
        elapsed_s = time.perf_counter() - self._started_s
        if not elapsed_s <= PLAN_TIMEOUT_S:
            raise PlanRefused(
                "controller_error",
                f"Planning took longer than {PLAN_TIMEOUT_S:g} s; the controller answered too "
                "slowly. Try again.",
            )

    @property
    def calls(self) -> int:
        return len(self.durations_ms)

    @property
    def median_ms(self) -> float:
        return statistics.median(self.durations_ms) if self.durations_ms else 0.0

    def _port(self) -> Kinematics:
        if self._kinematics is None:  # never: callers check first
            raise PlanRefused("kinematics_mismatch", STRAIGHT_LINE_OFF_MESSAGE)
        return self._kinematics

    def fk(self, joints: Joints, *, user: int, tool: int, sample: int, where: str) -> Pose6:
        """``fk`` as one checked call; every failure becomes the refusal of motion.md 13.1."""
        port = self._port()
        self.check_time()
        began_s = time.perf_counter()
        try:
            raw = port.fk(joints, user=user, tool=tool)
        except KinematicsFailure as exc:
            self._record(began_s)
            raise self._failure(exc, "PositiveSolution", where, sample, None) from exc
        except Exception as exc:  # any other failure of the port refuses the plan
            self._record(began_s)
            raise PlanRefused(
                "controller_error",
                f"The forward kinematics query for {where} failed: {type(exc).__name__}.",
                sample_index=sample,
            ) from exc
        self._record(began_s)
        try:
            pose = _six(raw, "the pose")
        except ValueError as exc:
            raise PlanRefused(
                "controller_error",
                f"The forward kinematics answer for {where} is not six finite numbers.",
                sample_index=sample,
            ) from exc
        self.check_time()
        return pose

    def ik(
        self, pose: Pose6, *, user: int, tool: int, seed: Joints, sample: int, where: str
    ) -> Joints:
        """``ik`` as one checked call; a rejection is ``no_solution`` naming the sample's pose."""
        port = self._port()
        self.check_time()
        began_s = time.perf_counter()
        try:
            raw = port.ik(pose, user=user, tool=tool, seed_deg=seed)
        except KinematicsFailure as exc:
            self._record(began_s)
            raise self._failure(exc, "InverseSolution", where, sample, pose) from exc
        except Exception as exc:  # any other failure of the port refuses the plan
            self._record(began_s)
            raise PlanRefused(
                "controller_error",
                f"The inverse kinematics query for {where} failed: {type(exc).__name__}.",
                sample_index=sample,
                pose=pose,
            ) from exc
        self._record(began_s)
        try:
            joints = _six(raw, "the joints")
        except ValueError as exc:
            raise PlanRefused(
                "controller_error",
                f"The inverse kinematics answer for {where} is not six finite numbers.",
                sample_index=sample,
                pose=pose,
            ) from exc
        self.check_time()
        return joints

    def _record(self, began_s: float) -> None:
        self.durations_ms.append((time.perf_counter() - began_s) * 1000.0)

    @staticmethod
    def _failure(
        exc: KinematicsFailure, command: str, where: str, sample: int, pose: Pose6 | None
    ) -> PlanRefused:
        detail = f" ({exc.message})" if exc.message else ""
        if exc.kind == "cancelled":
            return PlanRefused(
                "cancelled",
                "Planning was cancelled by a newer request or a session reset.",
                sample_index=sample,
                pose=pose,
            )
        if exc.kind == "rejected" and command == "InverseSolution" and pose is not None:
            return PlanRefused(
                "no_solution",
                f"The robot has no joint solution for {where} at pose {_fmt_pose(pose)}; the "
                f"move leaves its reach or needs another arm configuration{detail}.",
                sample_index=sample,
                pose=pose,
            )
        return PlanRefused(
            "controller_error",
            f"The controller did not answer {command} for {where}{detail}.",
            sample_index=sample,
            pose=pose,
        )


def _orientation_error_deg(
    a: Sequence[float], b: Sequence[float], conventions: Sequence[Convention]
) -> float:
    """The largest angle between the rotations of two angle triples under ``conventions``."""
    worst = 0.0
    for convention in conventions:
        ra = euler_to_matrix(a[0], a[1], a[2], convention)
        rb = euler_to_matrix(b[0], b[1], b[2], convention)
        error = angle_between_deg(ra, rb)
        if not math.isfinite(error):
            return math.inf
        worst = max(worst, error)
    return worst


def _agrees(
    actual: Pose6, intended: Pose6, conventions: Sequence[Convention]
) -> tuple[bool, float, float]:
    """Whether two poses agree within the K4 tolerances, and the two errors (mm, deg)."""
    position_mm = math.dist(actual[:3], intended[:3])
    angle_deg = _orientation_error_deg(actual[3:], intended[3:], conventions)
    ok = position_mm <= FK_POS_TOL_MM and angle_deg <= FK_ANGLE_TOL_DEG
    return ok, position_mm, angle_deg


def _frames_equal(start: PlanStart, point: PointTarget) -> bool:
    if start.user_index != point.user_index or start.tool_index != point.tool_index:
        return False
    pairs = (
        *zip(start.user_frame, point.user_frame, strict=True),
        *zip(start.tool_frame, point.tool_frame, strict=True),
    )
    return all(abs(a - b) <= FRAME_TOL for a, b in pairs)


def _joint_travel(samples: Sequence[Joints]) -> Joints:
    travel = [0.0] * _JOINT_COUNT
    for previous, current in itertools.pairwise(samples):
        for j in range(_JOINT_COUNT):
            travel[j] += abs(current[j] - previous[j])
    a, b, c, d, e, f = travel
    return (a, b, c, d, e, f)


# --------------------------------------------------------------------------------------------
# The planner
# --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Line:
    """A straight line to plan: from ``start_pose`` (the controller's ``fk(q0)``) to a goal."""

    user: int
    tool: int
    start_pose: Pose6
    goal_mm: tuple[float, float, float]
    distance_mm: float
    # None: the orientation is unchanged and every sample carries the start's three angles.
    start_rotation: Matrix | None
    goal_rotation: Matrix | None
    theta_deg: float
    convention: Convention | None  # the convention relied on, if any


class Planner:
    """Plans Cartesian steps and point moves for one robot (motion.md 13, 14, 17).

    ``limits``: the soft joint limits. ``lever_mm``: the lever arms of motion.md 9.1 (for tool
    travel without kinematics). ``kinematics``: the controller's kinematics, or ``None`` when
    straight-line motion is switched off (motion.md 17). ``convention``: returns the verified
    angle convention, or ``None`` while it is not verified. ``progress``: called with the share of
    planning done, 0 to 1, after each sample.

    Every method raises ``PlanRefused`` for a plan that cannot be shown to be safe, and
    ``ValueError`` only for a malformed request (which the API layer never passes on).
    """

    def __init__(
        self,
        *,
        limits: JointLimits,
        lever_mm: Joints,
        kinematics: Kinematics | None,
        convention: Callable[[], Convention | None],
        progress: Callable[[float], None] = _no_progress,
    ) -> None:
        if not isinstance(limits, JointLimits):
            raise ValueError("limits must be a JointLimits")
        lever = _six(lever_mm, "lever_mm")
        if any(arm < 0.0 for arm in lever):
            raise ValueError("lever_mm must not be negative")
        if not callable(convention) or not callable(progress):
            raise ValueError("convention and progress must be callables")
        self._limits = limits
        self._lever_mm = lever
        self._kinematics = kinematics
        self._convention = convention
        self._progress = progress

    # ---- public --------------------------------------------------------------------------

    def plan_step(
        self, start: PlanStart, *, frame: str, axis: str, direction: int, step: float
    ) -> PlannedPath:
        """A Cartesian step (motion.md 14.3): ``step`` mm along, or deg about, ``axis`` of
        ``frame`` (``base`` or ``tool``), in ``direction`` +1 or -1. Calls use user frame 0 and
        the active tool index, so ``base`` is always the robot base."""
        if frame not in ("base", "tool"):
            raise ValueError(f"frame must be 'base' or 'tool', got {frame!r}")
        if axis not in _LINEAR_AXES and axis not in _ROTATION_AXES:
            raise ValueError(f"axis must be x, y, z, rx, ry or rz, got {axis!r}")
        if isinstance(direction, bool) or direction not in (1, -1):
            raise ValueError(f"direction must be +1 or -1, got {direction!r}")
        rotational = axis in _ROTATION_AXES
        size = _number(step, "step")
        bound = STEP_MAX_DEG if rotational else STEP_MAX_MM
        if not 0.0 < size <= bound:
            raise ValueError(f"step must be above 0 and at most {bound:g}, got {size!r}")

        if self._kinematics is None:
            raise PlanRefused("kinematics_mismatch", STRAIGHT_LINE_OFF_MESSAGE)
        convention: Convention | None = None
        if frame == "tool" or rotational:
            convention = self._verified_convention()
            if convention is None:
                raise PlanRefused("orientation_unverified", _ORIENTATION_UNVERIFIED_MESSAGE)

        run = _Run(self._kinematics)
        q0 = start.joints_deg
        tool = start.tool_index
        start_pose = self._self_check_fk(run, start)
        if start.user_index != 0:
            start_pose = run.fk(q0, user=0, tool=tool, sample=0, where="the present position")
        self._self_check_ik(run, start_pose, q0, user=0, tool=tool)

        d = direction * size
        p0 = start_pose[:3]
        if not rotational:
            unit = [0.0, 0.0, 0.0]
            unit[_LINEAR_AXES[axis]] = 1.0
            if frame == "base":
                offset = (d * unit[0], d * unit[1], d * unit[2])
            else:
                r0 = euler_to_matrix(*start_pose[3:], self._require(convention))
                ox, oy, oz = rotate(r0, unit)
                offset = (d * ox, d * oy, d * oz)
            line = _Line(
                user=0,
                tool=tool,
                start_pose=start_pose,
                goal_mm=(p0[0] + offset[0], p0[1] + offset[1], p0[2] + offset[2]),
                distance_mm=size,
                start_rotation=None,
                goal_rotation=None,
                theta_deg=0.0,
                convention=convention,
            )
        else:
            convention = self._require(convention)
            r0 = euler_to_matrix(*start_pose[3:], convention)
            turn = axis_rotation(_ROTATION_AXES[axis], d)
            goal_rotation = multiply(turn, r0) if frame == "base" else multiply(r0, turn)
            line = _Line(
                user=0,
                tool=tool,
                start_pose=start_pose,
                goal_mm=(p0[0], p0[1], p0[2]),
                distance_mm=0.0,
                start_rotation=r0,
                goal_rotation=goal_rotation,
                theta_deg=size,
                convention=convention,
            )
        return self._plan_line(run, q0, line, kind="cartesian_step", run_mode="click")

    def plan_goto_joint(self, start: PlanStart, point: PointTarget) -> PlannedPath:
        """A joint path to a saved point (motion.md 13.3), evenly sampled in joint space."""
        if not _frames_equal(start, point):
            raise PlanRefused(
                "frames_changed",
                "The active user or tool frame differs from the one this point was taught in.",
            )
        q0 = start.joints_deg
        goal = point.joints_deg
        limits = self._limits
        span_deg = max(abs(goal[j] - q0[j]) for j in range(_JOINT_COUNT))
        segments = max(1, math.ceil(span_deg / JOINT_SAMPLE_DEG))
        last = segments
        for j in range(_JOINT_COUNT):
            if limits.violation(j, goal[j]) != 0.0:
                raise PlanRefused(
                    "joint_limit",
                    f"The point puts joint {j + 1} at {goal[j]:.3f} deg, outside its soft range "
                    f"{limits.soft_lower(j):.3f} to {limits.soft_upper(j):.3f} deg.",
                    sample_index=last,
                    joint=j + 1,
                )
        if segments + 1 > PATH_MAX_SAMPLES:
            raise PlanRefused(
                "controller_error",
                f"The path would need {segments + 1} samples; at most {PATH_MAX_SAMPLES} are "
                "allowed.",
            )

        run = _Run(self._kinematics)
        samples: list[Joints] = [q0]
        for i in range(1, segments):
            fraction = i / segments
            a, b, c, d, e, f = (q0[j] + fraction * (goal[j] - q0[j]) for j in range(_JOINT_COUNT))
            samples.append((a, b, c, d, e, f))
        samples.append(goal)

        using_kinematics = self._kinematics is not None
        user, tool = start.user_index, start.tool_index
        previous_pose: Pose6 | None = None
        if using_kinematics:
            previous_pose = self._self_check_fk(run, start)
        travel: list[float] = []
        end_pose: Pose6 = point.pose
        for i in range(1, len(samples)):
            previous, current = samples[i - 1], samples[i]
            self._check_limits(previous, current, i, len(samples), None)
            if previous_pose is not None:
                where = f"sample {i} of {last}"
                pose = run.fk(current, user=user, tool=tool, sample=i, where=where)
                travel.append(math.dist(previous_pose[:3], pose[:3]))
                if i == last:
                    ok, error_mm, error_deg = _agrees(pose, point.pose, _CONVENTIONS)
                    if not ok:
                        raise PlanRefused(
                            "kinematics_mismatch",
                            f"The controller's forward kinematics for the point's joints gives "
                            f"{_fmt_pose(pose)}, which differs from the point's pose by "
                            f"{error_mm:.3f} mm and {error_deg:.4f} deg.",
                            sample_index=i,
                            pose=point.pose,
                        )
                    end_pose = pose
                previous_pose = pose
            else:
                delta = [current[j] - previous[j] for j in range(_JOINT_COUNT)]
                travel.append(tool_travel_bound_mm(delta, self._lever_mm))
            self._progress(i / last)
        if using_kinematics:
            run.check_time()
        return self._result(
            run,
            kind="goto_joint",
            run_mode="hold",
            samples=samples,
            travel=travel,
            end_pose=end_pose,
            user=user,
            tool=tool,
            convention=None,
        )

    def plan_goto_linear(self, start: PlanStart, point: PointTarget) -> PlannedPath:
        """A straight line to a saved point's pose (motion.md 14.2, 14.4), in the point's frames,
        which are the active ones."""
        if self._kinematics is None:
            raise PlanRefused("kinematics_mismatch", STRAIGHT_LINE_OFF_MESSAGE)
        if not _frames_equal(start, point):
            raise PlanRefused(
                "frames_changed",
                "The active user or tool frame differs from the one this point was taught in.",
            )
        run = _Run(self._kinematics)
        q0 = start.joints_deg
        user, tool = start.user_index, start.tool_index
        start_pose = self._self_check_fk(run, start)
        goal = point.pose

        unchanged = _orientation_error_deg(start_pose[3:], goal[3:], _CONVENTIONS) <= (
            FK_ANGLE_TOL_DEG
        )
        convention: Convention | None = None
        start_rotation: Matrix | None = None
        goal_rotation: Matrix | None = None
        theta_deg = 0.0
        if not unchanged:
            convention = self._verified_convention()
            if convention is None:
                raise PlanRefused("orientation_unverified", _ORIENTATION_UNVERIFIED_MESSAGE)
            start_rotation = euler_to_matrix(*start_pose[3:], convention)
            goal_rotation = euler_to_matrix(*goal[3:], convention)
            theta_deg = angle_between_deg(start_rotation, goal_rotation)
            if not theta_deg <= LINE_MAX_ROTATION_DEG:
                raise PlanRefused(
                    "no_solution",
                    f"The tool would have to turn more than {LINE_MAX_ROTATION_DEG:g} degrees "
                    f"({theta_deg:.1f}); use the joint path.",
                    pose=goal,
                )
        self._self_check_ik(run, start_pose, q0, user=user, tool=tool)
        line = _Line(
            user=user,
            tool=tool,
            start_pose=start_pose,
            goal_mm=(goal[0], goal[1], goal[2]),
            distance_mm=math.dist(start_pose[:3], goal[:3]),
            start_rotation=start_rotation,
            goal_rotation=goal_rotation,
            theta_deg=theta_deg,
            convention=convention,
        )
        return self._plan_line(run, q0, line, kind="goto_linear", run_mode="hold")

    # ---- internals -----------------------------------------------------------------------

    def _verified_convention(self) -> Convention | None:
        """The verified convention now, or ``None``; anything unexpected counts as ``None``."""
        try:
            value = self._convention()
        except Exception:  # noqa: BLE001 - a convention that cannot be read is not verified
            return None
        return value if value in _CONVENTIONS else None

    @staticmethod
    def _require(convention: Convention | None) -> Convention:
        """``convention``, which the caller has already checked; refuses if it is missing."""
        if convention is None:
            raise PlanRefused("orientation_unverified", _ORIENTATION_UNVERIFIED_MESSAGE)
        return convention

    def _self_check_fk(self, run: _Run, start: PlanStart) -> Pose6:
        """``fk(q0, u, t)`` must agree with the view's pose (motion.md 13.2); returns it."""
        pose = run.fk(
            start.joints_deg,
            user=start.user_index,
            tool=start.tool_index,
            sample=0,
            where="the present position",
        )
        ok, error_mm, error_deg = _agrees(pose, start.pose, _CONVENTIONS)
        if not ok:
            raise PlanRefused(
                "kinematics_mismatch",
                f"The controller's forward kinematics for the present joints gives "
                f"{_fmt_pose(pose)}, which differs from the reported pose {_fmt_pose(start.pose)} "
                f"by {error_mm:.3f} mm and {error_deg:.4f} deg.",
                sample_index=0,
                pose=start.pose,
            )
        return pose

    def _self_check_ik(
        self, run: _Run, start_pose: Pose6, q0: Joints, *, user: int, tool: int
    ) -> None:
        """``ik(P_0, seed=q0)`` must return ``q0`` within ``IK_SELF_TOL_DEG`` per joint."""
        joints = run.ik(
            start_pose, user=user, tool=tool, seed=q0, sample=0, where="the present pose"
        )
        errors = [abs(joints[j] - q0[j]) for j in range(_JOINT_COUNT)]
        worst = max(range(_JOINT_COUNT), key=lambda j: errors[j])
        if not all(error <= IK_SELF_TOL_DEG for error in errors):
            raise PlanRefused(
                "kinematics_mismatch",
                f"The controller's inverse kinematics for the present pose gives "
                f"{_fmt_pose(joints)}, which differs from the present joints by "
                f"{errors[worst]:.4f} deg at joint {worst + 1}.",
                sample_index=0,
                joint=worst + 1,
                pose=start_pose,
            )

    def _check_limits(
        self, previous: Joints, current: Joints, index: int, count: int, pose: Pose6 | None
    ) -> None:
        """K2: every joint obeys the limit rule against the previous sample."""
        limits = self._limits
        for j in range(_JOINT_COUNT):
            if not step_allowed(limits, j, previous[j], current[j]):
                raise PlanRefused(
                    "joint_limit",
                    f"Sample {index} of {count - 1} would take joint {j + 1} to "
                    f"{current[j]:.3f} deg, beyond its soft range {limits.soft_lower(j):.3f} to "
                    f"{limits.soft_upper(j):.3f} deg.",
                    sample_index=index,
                    joint=j + 1,
                    pose=pose,
                )

    def _plan_line(
        self,
        run: _Run,
        q0: Joints,
        line: _Line,
        *,
        kind: Literal["cartesian_step", "goto_linear"],
        run_mode: Literal["click", "hold"],
    ) -> PlannedPath:
        """Sample a straight line (motion.md 14.2) and apply K1 to K4 to every sample."""
        segments = max(
            LINE_MIN_SEGMENTS,
            math.ceil(line.distance_mm / LINE_SAMPLE_MM),
            math.ceil(line.theta_deg / LINE_SAMPLE_DEG),
        )
        if segments + 1 > PATH_MAX_SAMPLES:
            raise PlanRefused(
                "controller_error",
                f"The line would need {segments + 1} samples; at most {PATH_MAX_SAMPLES} are "
                "allowed.",
            )
        spacing = max(
            line.distance_mm / (segments * LINE_SAMPLE_MM),
            line.theta_deg / (segments * LINE_SAMPLE_DEG),
        )
        jump_deg = max(LINE_JUMP_MIN_DEG, LINE_JUMP_MAX_DEG * spacing)
        # Angles computed here are compared under the convention they were computed with; the
        # controller's own angles (orientation unchanged) under both conventions.
        conventions: tuple[Convention, ...] = (
            _CONVENTIONS
            if line.goal_rotation is None or line.convention is None
            else (line.convention,)
        )

        p0 = line.start_pose[:3]
        goal = line.goal_mm
        samples: list[Joints] = [q0]
        travel: list[float] = []
        previous_pose = line.start_pose
        end_pose = line.start_pose
        for i in range(1, segments + 1):
            fraction = i / segments
            if i == segments:
                position = goal
            else:
                position = (
                    p0[0] + fraction * (goal[0] - p0[0]),
                    p0[1] + fraction * (goal[1] - p0[1]),
                    p0[2] + fraction * (goal[2] - p0[2]),
                )
            if line.goal_rotation is None or line.start_rotation is None:
                angles = line.start_pose[3:]
            else:
                rotation = interpolate(line.start_rotation, line.goal_rotation, fraction)
                angles = matrix_to_euler(rotation, self._require(line.convention))
            intended: Pose6 = (
                position[0],
                position[1],
                position[2],
                angles[0],
                angles[1],
                angles[2],
            )
            where = f"sample {i} of {segments}"
            previous = samples[-1]
            # K1
            current = run.ik(
                intended, user=line.user, tool=line.tool, seed=previous, sample=i, where=where
            )
            # K2
            self._check_limits(previous, current, i, segments + 1, intended)
            # K3
            for j in range(_JOINT_COUNT):
                change_deg = abs(current[j] - previous[j])
                if not change_deg <= jump_deg:
                    raise PlanRefused(
                        "singularity",
                        f"Joint {j + 1} would jump {change_deg:.3f} deg between samples "
                        f"{i - 1} and {i} (at most {jump_deg:.3f} deg allowed): the line passes "
                        "near a singularity or changes the arm's configuration.",
                        sample_index=i,
                        joint=j + 1,
                        pose=intended,
                    )
            # K4
            actual = run.fk(current, user=line.user, tool=line.tool, sample=i, where=where)
            ok, error_mm, error_deg = _agrees(actual, intended, conventions)
            if not ok:
                raise PlanRefused(
                    "kinematics_mismatch",
                    f"At {where} the controller's forward kinematics gives {_fmt_pose(actual)}, "
                    f"which differs from the intended pose {_fmt_pose(intended)} by "
                    f"{error_mm:.3f} mm and {error_deg:.4f} deg.",
                    sample_index=i,
                    pose=intended,
                )
            samples.append(current)
            travel.append(math.dist(previous_pose[:3], actual[:3]))
            previous_pose = actual
            end_pose = actual
            self._progress(fraction)

        if line.convention is not None and self._verified_convention() != line.convention:
            raise PlanRefused(
                "orientation_unverified",
                "The robot's angle convention stopped being verified while this plan was made. "
                + _ORIENTATION_UNVERIFIED_MESSAGE,
            )
        run.check_time()
        return self._result(
            run,
            kind=kind,
            run_mode=run_mode,
            samples=samples,
            travel=travel,
            end_pose=end_pose,
            user=line.user,
            tool=line.tool,
            convention=line.convention,
        )

    def _result(
        self,
        run: _Run,
        *,
        kind: Literal["cartesian_step", "goto_joint", "goto_linear"],
        run_mode: Literal["click", "hold"],
        samples: list[Joints],
        travel: list[float],
        end_pose: Pose6,
        user: int,
        tool: int,
        convention: Convention | None,
    ) -> PlannedPath:
        try:
            path = JointPath(samples=tuple(samples))
            metrics = path_metrics(path, tool_travel_mm=travel)
        except ValueError as exc:  # never with checked samples; refuse rather than raise
            raise PlanRefused(
                "controller_error", f"The planned path is not usable: {exc}."
            ) from exc
        total_mm = math.fsum(travel)
        if not math.isfinite(total_mm):
            raise PlanRefused("controller_error", "The planned path's tool travel is not finite.")
        return PlannedPath(
            kind=kind,
            run_mode=run_mode,
            path=path,
            metrics=metrics,
            start_joints_deg=samples[0],
            end_pose=end_pose,
            user_index=user,
            tool_index=tool,
            tool_travel_mm=total_mm,
            joint_travel_deg=_joint_travel(samples),
            used_convention=convention,
            kinematics_calls=run.calls,
            call_ms_median=run.median_ms,
        )
